from __future__ import annotations

from contextlib import suppress
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.elastic import ensure_index_exists
from app.main import app as fastapi_app
from app.models.catalogo import Catalogo
from app.repositories.postgres_repo import CatalogoPostgresRepository


def _seedable_items(sample_items: list[dict[str, object]]) -> list[dict[str, object]]:
    """Return a stable copy of the sample items for integration seeding."""

    return [dict(item) for item in sample_items]


def _catalog_key(item: dict[str, object]) -> tuple[str, str]:
    return (str(item["codigo"]), str(item["tipo"]))


def _find_catalog_item(
    seeded_catalog: list[dict[str, object]],
    codigo: str,
    tipo: str,
) -> dict[str, object]:
    for item in seeded_catalog:
        if str(item["codigo"]) == codigo and str(item["tipo"]) == tipo:
            return item
    raise AssertionError(f"Catalog item {codigo}/{tipo} not found in seeded data.")


def _skip_if_infra_unavailable(response, context: str) -> None:
    """Skip when the live Docker dependencies are not reachable."""

    if response.status_code in {502, 503, 504}:
        pytest.skip(f"Infra indisponivel para {context}: {response.status_code} {response.text}")


@pytest_asyncio.fixture
async def seeded_catalog(http_client: AsyncClient, sample_items: list[dict[str, object]]) -> list[dict[str, object]]:
    """Seed PostgreSQL and Elasticsearch with the sample catalog items."""

    del http_client

    settings = getattr(fastapi_app.state, "settings", None)
    postgres_engine = getattr(fastapi_app.state, "postgres_engine", None)
    elasticsearch_client = getattr(fastapi_app.state, "elasticsearch_client", None)
    redis_client = getattr(fastapi_app.state, "redis_client", None)

    if postgres_engine is None or elasticsearch_client is None or redis_client is None:
        pytest.skip("Infra de integracao indisponivel: app.state ainda nao exposto.")

    index_name = getattr(settings, "elasticsearch_index", None)
    if not index_name:
        pytest.skip("Infra de integracao indisponivel: indice Elasticsearch nao resolvido.")

    items = _seedable_items(sample_items)

    try:
        session_factory = async_sessionmaker(bind=postgres_engine, expire_on_commit=False)
        async with session_factory() as session:
            await session.execute(delete(Catalogo))
            repository = CatalogoPostgresRepository(session)
            await repository.upsert(items)
            await session.commit()

        await redis_client.flushdb()

        with suppress(Exception):
            await elasticsearch_client.indices.delete(index=index_name, ignore_unavailable=True)

        await ensure_index_exists(client=elasticsearch_client, index_name=index_name)

        refreshed_at = datetime.now(timezone.utc).isoformat()
        for item in items:
            document = {
                **item,
                "atualizado_em": refreshed_at,
            }
            await elasticsearch_client.index(
                index=index_name,
                id=f"{item['codigo']}_{item['tipo']}",
                document=document,
            )
        await elasticsearch_client.indices.refresh(index=index_name)
    except Exception as exc:
        pytest.skip(f"Infra de integracao indisponivel durante o seed: {exc}")

    return items


@pytest.mark.integration
async def test_health_retorna_200(http_client: AsyncClient, seeded_catalog: list[dict[str, object]]) -> None:
    del seeded_catalog

    response = await http_client.get("/health")
    _skip_if_infra_unavailable(response, "health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["postgres"] == "ok"
    assert payload["elasticsearch"] == "ok"
    assert payload["redis"] == "ok"
    assert payload["version"]


@pytest.mark.integration
async def test_search_por_descricao(http_client: AsyncClient, seeded_catalog: list[dict[str, object]]) -> None:
    response = await http_client.get("/api/v1/items", params={"q": "catalogo"})
    _skip_if_infra_unavailable(response, "search por descricao")

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == len(seeded_catalog)
    assert payload["page"] == 1
    assert payload["limit"] == 20
    assert payload["query_time_ms"] >= 0
    assert len(payload["items"]) == len(seeded_catalog)
    assert all("catalogo" in item["descricao"].lower() for item in payload["items"])


@pytest.mark.integration
async def test_search_retorna_paginacao_correta(
    http_client: AsyncClient,
    seeded_catalog: list[dict[str, object]],
) -> None:
    first_page = await http_client.get("/api/v1/items", params={"q": "catalogo", "page": 1, "limit": 6})
    _skip_if_infra_unavailable(first_page, "paginacao page 1")
    second_page = await http_client.get("/api/v1/items", params={"q": "catalogo", "page": 2, "limit": 6})
    _skip_if_infra_unavailable(second_page, "paginacao page 2")

    assert first_page.status_code == 200
    assert second_page.status_code == 200

    page_1 = first_page.json()
    page_2 = second_page.json()

    assert page_1["page"] == 1
    assert page_1["limit"] == 6
    assert page_2["page"] == 2
    assert page_2["limit"] == 6
    assert page_1["total"] == len(seeded_catalog)
    assert page_2["total"] == len(seeded_catalog)
    assert len(page_1["items"]) == 6
    assert len(page_2["items"]) == 6

    keys_page_1 = {_catalog_key(item) for item in page_1["items"]}
    keys_page_2 = {_catalog_key(item) for item in page_2["items"]}
    seeded_keys = {_catalog_key(item) for item in seeded_catalog}

    assert keys_page_1
    assert keys_page_2
    assert keys_page_1.isdisjoint(keys_page_2)
    assert keys_page_1 | keys_page_2 == seeded_keys


@pytest.mark.integration
async def test_busca_codigo_existente(http_client: AsyncClient, seeded_catalog: list[dict[str, object]]) -> None:
    catmat = _find_catalog_item(seeded_catalog, "17302", "CATMAT")
    catser = _find_catalog_item(seeded_catalog, "17302", "CATSER")

    response_catmat = await http_client.get("/api/v1/items/17302", params={"tipo": "CATMAT"})
    _skip_if_infra_unavailable(response_catmat, "busca por codigo existente CATMAT")
    response_catser = await http_client.get("/api/v1/items/17302", params={"tipo": "CATSER"})
    _skip_if_infra_unavailable(response_catser, "busca por codigo existente CATSER")

    assert response_catmat.status_code == 200
    assert response_catser.status_code == 200

    payload_catmat = response_catmat.json()
    payload_catser = response_catser.json()

    assert payload_catmat["codigo"] == "17302"
    assert payload_catmat["tipo"] == "CATMAT"
    assert payload_catmat["status"] == catmat["status"]
    assert payload_catmat["descricao"] == catmat["descricao"]

    assert payload_catser["codigo"] == "17302"
    assert payload_catser["tipo"] == "CATSER"
    assert payload_catser["status"] == catser["status"]
    assert payload_catser["descricao"] == catser["descricao"]
    assert payload_catmat["descricao"] != payload_catser["descricao"]


@pytest.mark.integration
async def test_busca_codigo_sem_tipo_retorna_422(http_client: AsyncClient, seeded_catalog: list[dict[str, object]]) -> None:
    del seeded_catalog

    response = await http_client.get("/api/v1/items/17302")

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert any(err.get("loc", [])[-1] == "tipo" for err in detail)


@pytest.mark.integration
async def test_busca_codigo_inexistente(http_client: AsyncClient, seeded_catalog: list[dict[str, object]]) -> None:
    del seeded_catalog

    response = await http_client.get("/api/v1/items/999999", params={"tipo": "CATMAT"})
    _skip_if_infra_unavailable(response, "busca por codigo inexistente")

    assert response.status_code == 404
    assert response.json()["detail"] == "Catalog item '999999' not found."


@pytest.mark.integration
async def test_search_q_muito_curto(http_client: AsyncClient, seeded_catalog: list[dict[str, object]]) -> None:
    del seeded_catalog

    response = await http_client.get("/api/v1/items", params={"q": "a"})

    assert response.status_code == 422
    payload = response.json()
    assert payload["detail"]


@pytest.mark.integration
async def test_cache_hit_em_segunda_chamada(http_client: AsyncClient, seeded_catalog: list[dict[str, object]]) -> None:
    del seeded_catalog

    first_response = await http_client.get("/api/v1/items", params={"q": "catalogo", "limit": 5})
    _skip_if_infra_unavailable(first_response, "cache miss inicial")
    second_response = await http_client.get("/api/v1/items", params={"q": "catalogo", "limit": 5})
    _skip_if_infra_unavailable(second_response, "cache hit")

    assert first_response.status_code == 200
    assert second_response.status_code == 200

    first_payload = first_response.json()
    second_payload = second_response.json()

    assert first_payload["items"] == second_payload["items"]
    assert first_payload["total"] == second_payload["total"]
    assert first_payload["page"] == second_payload["page"] == 1
    assert first_payload["limit"] == second_payload["limit"] == 5
    assert second_payload["query_time_ms"] <= first_payload["query_time_ms"]


@pytest.mark.integration
async def test_filtro_tipo_catmat(http_client: AsyncClient, seeded_catalog: list[dict[str, object]]) -> None:
    response = await http_client.get("/api/v1/items", params={"q": "catalogo", "tipo": "CATMAT"})
    _skip_if_infra_unavailable(response, "filtro CATMAT")

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] > 0
    assert payload["items"]
    assert all(item["tipo"] == "CATMAT" for item in payload["items"])
    assert {_catalog_key(item) for item in payload["items"]}.issubset(
        {_catalog_key(item) for item in seeded_catalog if item["tipo"] == "CATMAT"}
    )


@pytest.mark.integration
async def test_filtro_tipo_catser(http_client: AsyncClient, seeded_catalog: list[dict[str, object]]) -> None:
    response = await http_client.get("/api/v1/items", params={"q": "catalogo", "tipo": "CATSER"})
    _skip_if_infra_unavailable(response, "filtro CATSER")

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] > 0
    assert payload["items"]
    assert all(item["tipo"] == "CATSER" for item in payload["items"])
    assert {_catalog_key(item) for item in payload["items"]}.issubset(
        {_catalog_key(item) for item in seeded_catalog if item["tipo"] == "CATSER"}
    )
