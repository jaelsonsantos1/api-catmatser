"""Async Elasticsearch client and index bootstrap helpers."""

from __future__ import annotations

from typing import Any

from elasticsearch import AsyncElasticsearch, BadRequestError, RequestError

from app.config import get_settings

settings = get_settings()
ELASTICSEARCH_URL = settings.elasticsearch_url
ELASTICSEARCH_INDEX = settings.elasticsearch_index

CATALOGO_INDEX_SETTINGS: dict[str, Any] = {
    "analysis": {
        "analyzer": {
            "descricao_analyzer": {
                "type": "brazilian",
                "stopwords": "_brazilian_",
            }
        }
    },
    "number_of_shards": 1,
    "number_of_replicas": 0,
}

CATALOGO_INDEX_MAPPINGS: dict[str, Any] = {
    "properties": {
        "codigo": {"type": "keyword"},
        "descricao": {"type": "text", "analyzer": "descricao_analyzer"},
        "tipo": {"type": "keyword"},
        "codigo_grupo": {"type": "keyword"},
        "nome_grupo": {"type": "text", "analyzer": "descricao_analyzer"},
        "codigo_classe": {"type": "keyword"},
        "nome_classe": {"type": "text", "analyzer": "descricao_analyzer"},
        "codigo_pdm": {"type": "keyword"},
        "nome_pdm": {"type": "text", "analyzer": "descricao_analyzer"},
        "codigo_ncm": {"type": "keyword"},
        "status": {"type": "keyword"},
        "atualizado_em": {"type": "date"},
    }
}

def _build_es_client() -> AsyncElasticsearch:
    """Create an async Elasticsearch client with version-safe options."""
    try:
        return AsyncElasticsearch(
            ELASTICSEARCH_URL,
            api_versioning=True,
        )
    except TypeError:
        # Older client versions don't support `api_versioning`.
        return AsyncElasticsearch(ELASTICSEARCH_URL)


es_client = _build_es_client()


async def ensure_index_exists(
    client: AsyncElasticsearch | None = None,
    index_name: str | None = None,
    recreate_if_exists: bool = False,
) -> bool:
    """Create the catalog index when it does not already exist.

    When ``recreate_if_exists`` is enabled, a pre-existing index is deleted and
    recreated so development environments can pick up mapping changes safely.
    """
    target_client = client or es_client
    target_index = index_name or ELASTICSEARCH_INDEX

    try:
        exists = await target_client.indices.exists(index=target_index)
    except BadRequestError:
        # Some client/server version combinations can reject HEAD index checks.
        # Fallback to GET index metadata which is more broadly compatible.
        try:
            await target_client.indices.get(index=target_index)
            exists = True
        except Exception:
            exists = False

    index_exists = bool(getattr(exists, "body", exists))
    if index_exists and recreate_if_exists:
        await target_client.indices.delete(index=target_index, ignore_unavailable=True)
        index_exists = False

    if index_exists:
        return False

    try:
        await target_client.indices.create(
            index=target_index,
            settings=CATALOGO_INDEX_SETTINGS,
            mappings=CATALOGO_INDEX_MAPPINGS,
        )
    except RequestError as exc:
        if "resource_already_exists_exception" in str(exc):
            return False
        raise
    return True
