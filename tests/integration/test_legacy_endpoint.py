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


def _skip_if_infra_unavailable(response, context: str) -> None:
    """Skip when the live Docker dependencies are not reachable."""

    if response.status_code in {502, 503, 504}:
        pytest.skip(f"Infra indisponivel para {context}: {response.status_code} {response.text}")


@pytest.mark.integration
async def test_legacy_search_textual_retains_legacy_contract(
    http_client: AsyncClient,
    seeded_catalog: list[dict[str, object]],
) -> None:
    response = await http_client.post("/search", json={"query": "papel"})
    _skip_if_infra_unavailable(response, "legacy search textual")

    assert response.status_code == 200
    payload = response.json()

    assert set(payload) == {"data"}
    assert isinstance(payload["data"], list)
    assert payload["data"]
    assert len(payload["data"]) <= 10
    assert all("codigo" in item for item in payload["data"])
    assert all("descricao_original" in item for item in payload["data"])
    assert all("score" in item for item in payload["data"])
    assert all(0 <= item["score"] <= 100 for item in payload["data"])
    assert any("papel" in item["descricao_original"].lower() for item in payload["data"])
    assert {item["codigo"] for item in payload["data"]}.issubset({str(item["codigo"]) for item in seeded_catalog})


@pytest.mark.integration
async def test_legacy_search_numeric_prefix_uses_codigo_prefix(
    http_client: AsyncClient,
    seeded_catalog: list[dict[str, object]],
) -> None:
    response = await http_client.post("/search", json={"query": "1730"})
    _skip_if_infra_unavailable(response, "legacy search numeric prefix")

    assert response.status_code == 200
    payload = response.json()

    assert set(payload) == {"data"}
    assert isinstance(payload["data"], list)
    assert payload["data"]
    assert len(payload["data"]) <= 10
    assert all(item["codigo"].startswith("1730") for item in payload["data"])
    assert all("descricao_original" in item for item in payload["data"])
    assert all("score" in item for item in payload["data"])
    assert {item["codigo"] for item in payload["data"]}.issubset({str(item["codigo"]) for item in seeded_catalog})


@pytest.mark.integration
async def test_legacy_search_query_vazia_retorna_400(
    http_client: AsyncClient,
    seeded_catalog: list[dict[str, object]],
) -> None:
    del seeded_catalog

    response = await http_client.post("/search", json={"query": "   "})

    assert response.status_code == 400
    assert response.json() == {"error": "Query vazia"}


@pytest.mark.integration
async def test_legacy_search_nao_interfere_com_api_nova(
    http_client: AsyncClient,
    seeded_catalog: list[dict[str, object]],
) -> None:
    legacy_response = await http_client.post("/search", json={"query": "catalogo"})
    _skip_if_infra_unavailable(legacy_response, "legacy search coexistencia")

    assert legacy_response.status_code == 200
    legacy_payload = legacy_response.json()
    assert "data" in legacy_payload
    assert "items" not in legacy_payload

    new_response = await http_client.get("/api/v1/items", params={"q": "catalogo"})
    _skip_if_infra_unavailable(new_response, "api nova coexistencia")

    assert new_response.status_code == 200
    new_payload = new_response.json()
    assert "items" in new_payload
    assert "data" not in new_payload
    assert new_payload["total"] == len(seeded_catalog)
    assert all("catalogo" in item["descricao"].lower() for item in new_payload["items"])
