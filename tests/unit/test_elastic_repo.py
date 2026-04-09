from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.repositories import elastic_repo as elastic_repo_module
from app.repositories.elastic_repo import CatalogoElasticRepository


@pytest.mark.unit
async def test_search_retorna_paginado_e_busca_por_nome_grupo() -> None:
    client = AsyncMock()
    client.search.return_value = {
        "took": 17,
        "hits": {
            "total": {"value": 1},
            "hits": [
                {
                    "_id": "1001",
                    "_score": 2.5,
                    "_source": {
                        "codigo": "1001",
                        "descricao": "Cadeira ergonomica",
                        "tipo": "CATMAT",
                        "nome_grupo": "Mobiliario",
                        "status": "ativo",
                    },
                    "highlight": {"descricao": ["<em>Cadeira</em>", " ergonomica"]},
                }
            ],
        },
    }
    repo = CatalogoElasticRepository(client=client, index_name="catalogo_gov_test")

    result = await repo.search("Mobiliario", None, page=2, limit=10)

    assert result["total"] == 1
    assert result["query_time_ms"] == 17
    assert len(result["items"]) == 1
    assert result["items"][0]["codigo"] == "1001"
    assert result["items"][0]["nome_grupo"] == "Mobiliario"
    assert result["items"][0]["descricao_highlight"] == "<em>Cadeira</em>  ergonomica"
    assert result["items"][0]["highlight"] == {"descricao": ["<em>Cadeira</em>", " ergonomica"]}

    client.search.assert_awaited_once()
    kwargs = client.search.await_args.kwargs
    assert kwargs["index"] == "catalogo_gov_test"
    assert kwargs["from_"] == 10
    assert kwargs["size"] == 10
    assert kwargs["track_total_hits"] is True
    assert kwargs["highlight"] == {"fields": {"descricao": {}}}
    assert kwargs["query"]["bool"]["filter"] == [{"term": {"status": "ativo"}}]
    multi_match = kwargs["query"]["bool"]["must"][0]["multi_match"]
    assert multi_match["query"] == "Mobiliario"
    assert multi_match["fields"] == [
        "descricao^3",
        "codigo^5",
        "nome_grupo^1",
        "nome_classe^1",
        "nome_pdm^1",
    ]


@pytest.mark.unit
async def test_bulk_index_usa_id_composto(monkeypatch: pytest.MonkeyPatch) -> None:
    client = AsyncMock()
    bulk_mock = AsyncMock(return_value=(2, []))
    monkeypatch.setattr(elastic_repo_module, "async_bulk", bulk_mock)

    repo = CatalogoElasticRepository(client=client, index_name="catalogo_gov_test")

    count = await repo.bulk_index(
        [
            {"codigo": "17302", "tipo": "CATMAT", "descricao": "Papel kraft reciclado"},
            {"codigo": "17302", "tipo": "CATSER", "descricao": "Servico de fornecimento de papel"},
        ]
    )

    assert count == 2
    actions = bulk_mock.await_args.args[1]
    assert actions[0]["_id"] == "17302_CATMAT"
    assert actions[1]["_id"] == "17302_CATSER"
    assert len({actions[0]["_id"], actions[1]["_id"]}) == 2
    assert actions[0]["_source"]["codigo"] == "17302"
    assert actions[0]["_source"]["tipo"] == "CATMAT"


@pytest.mark.unit
async def test_delete_by_id_usa_id_composto() -> None:
    client = AsyncMock()
    client.delete.return_value = {"result": "deleted"}
    repo = CatalogoElasticRepository(client=client, index_name="catalogo_gov_test")

    deleted = await repo.delete_by_id("1001", "CATMAT")

    assert deleted is True
    client.delete.assert_awaited_once()
    kwargs = client.delete.await_args.kwargs
    assert kwargs["index"] == "catalogo_gov_test"
    assert kwargs["id"] == "1001_CATMAT"


@pytest.mark.unit
async def test_search_filtra_por_tipo() -> None:
    client = AsyncMock()
    client.search.return_value = SimpleNamespace(
        body={
            "took": 9,
            "hits": {"total": {"value": 0}, "hits": []},
        }
    )
    repo = CatalogoElasticRepository(client=client, index_name="catalogo_gov_test")

    await repo.search("mesa", "CATMAT", page=1, limit=5)

    query = client.search.await_args.kwargs["query"]
    filters = query["bool"]["filter"]
    assert {"term": {"status": "ativo"}} in filters
    assert {"term": {"tipo": "CATMAT"}} in filters


@pytest.mark.unit
async def test_search_sem_resultados() -> None:
    client = AsyncMock()
    client.search.return_value = {
        "took": 3,
        "hits": {"total": 0, "hits": []},
    }
    repo = CatalogoElasticRepository(client=client, index_name="catalogo_gov_test")

    result = await repo.search("inexistente", None, page=1, limit=20)

    assert result == {"total": 0, "items": [], "query_time_ms": 3}
