"""Catalog service orchestration for cached search and code lookups."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol, cast

from app.cache import CacheService
from app.metrics import observe_search_latency, record_search_request
from app.schemas.catalogo import CatalogoItem, PaginatedResponse, SearchQuery


class _CatalogoSearchRepository(Protocol):
    """Protocol describing the catalog search repository dependency."""

    async def search(
        self,
        q: str,
        tipo: str | None,
        page: int,
        limit: int,
    ) -> Mapping[str, Any] | PaginatedResponse: ...


class _CatalogoLegacySearchRepository(_CatalogoSearchRepository, Protocol):
    """Protocol describing additional Elasticsearch access used by legacy search."""

    async def search_with_max_score(
        self,
        q: str,
        tipo: str | None,
        page: int,
        limit: int,
    ) -> Mapping[str, Any]: ...


class _CatalogoCodigoRepository(Protocol):
    """Protocol describing the catalog lookup-by-code repository dependency."""

    async def get_by_codigo(self, codigo: str, tipo: str) -> Any | None: ...

    async def search_by_codigo_prefix(self, prefix: str, limit: int = 10) -> list[Any]: ...


def _as_mapping(value: Any) -> Mapping[str, Any] | None:
    """Return `value` as a mapping when possible."""

    if isinstance(value, Mapping):
        return value
    return None


def _dump_item(item: Any) -> dict[str, Any]:
    """Convert a repository item into a JSON-friendly catalog payload."""

    allowed_fields = (
        "codigo",
        "descricao",
        "tipo",
        "status",
        "codigo_grupo",
        "nome_grupo",
        "codigo_classe",
        "nome_classe",
        "codigo_pdm",
        "nome_pdm",
        "codigo_ncm",
        "atualizado_em",
    )
    if isinstance(item, Mapping):
        payload = {field: item.get(field) for field in allowed_fields}
    elif hasattr(item, "model_dump"):
        dumped = cast(dict[str, Any], item.model_dump())
        payload = {field: dumped.get(field) for field in allowed_fields}
    elif hasattr(item, "__dict__"):
        raw = vars(item)
        payload = {field: raw.get(field) for field in allowed_fields}
    else:
        payload = {
            "codigo": getattr(item, "codigo", None),
            "descricao": getattr(item, "descricao", None),
            "tipo": getattr(item, "tipo", None),
            "codigo_grupo": getattr(item, "codigo_grupo", None),
            "nome_grupo": getattr(item, "nome_grupo", None),
            "codigo_classe": getattr(item, "codigo_classe", None),
            "nome_classe": getattr(item, "nome_classe", None),
            "codigo_pdm": getattr(item, "codigo_pdm", None),
            "nome_pdm": getattr(item, "nome_pdm", None),
            "codigo_ncm": getattr(item, "codigo_ncm", None),
            "status": getattr(item, "status", None),
            "atualizado_em": getattr(item, "atualizado_em", None),
        }
    if not payload.get("atualizado_em"):
        payload["atualizado_em"] = datetime.now(UTC)
    return cast(dict[str, Any], CatalogoItem.model_validate(payload).model_dump(mode="json"))


def _dump_paginated_response(
    result: Mapping[str, Any] | PaginatedResponse | Any,
    query: SearchQuery,
) -> dict[str, Any]:
    """Normalize a search result into a JSON-friendly paginated payload."""

    if isinstance(result, PaginatedResponse):
        payload = result.model_dump(mode="json")
    else:
        mapping = _as_mapping(result)
        if mapping is None:
            raise TypeError("Search repository must return a mapping or PaginatedResponse.")
        payload = dict(mapping)

    payload["page"] = query.page
    payload["limit"] = query.limit
    payload["items"] = [_dump_item(item) for item in payload.get("items", []) or []]
    return payload


class CatalogoService:
    """Service layer that coordinates repository access and Redis caching."""

    def __init__(
        self,
        *,
        elastic_repo: _CatalogoLegacySearchRepository,
        postgres_repo: _CatalogoCodigoRepository,
        cache_service: CacheService,
    ) -> None:
        """Initialize the service with injected repository and cache dependencies."""

        self._elastic_repo = elastic_repo
        self._postgres_repo = postgres_repo
        self._cache = cache_service

    @property
    def cache_service(self) -> CacheService:
        """Return the injected cache service."""

        return self._cache

    async def buscar_por_descricao(self, query: SearchQuery) -> PaginatedResponse:
        """Search catalog items by description using a cache-first strategy."""

        record_search_request("descricao")
        with observe_search_latency("descricao"):
            cache_key = self.cache_service.search_key(
                query.q,
                tipo=query.tipo,
                page=query.page,
                limit=query.limit,
            )

            try:
                cached = await self.cache_service.get(cache_key)
            except Exception:
                cached = None

            if cached is not None:
                return PaginatedResponse.model_validate(cached)

            result = await self._elastic_repo.search(query.q, query.tipo, query.page, query.limit)
            payload = _dump_paginated_response(result, query)

            try:
                await self.cache_service.set(
                    cache_key,
                    payload,
                    ttl_seconds=self.cache_service.search_ttl_seconds,
                )
            except Exception:
                pass

            return PaginatedResponse.model_validate(payload)

    async def buscar_por_codigo(self, codigo: str, tipo: str) -> CatalogoItem | None:
        """Retrieve a catalog item by code using a cache-first strategy."""

        record_search_request("codigo")
        with observe_search_latency("codigo"):
            cache_key = self.cache_service.code_key(f"{codigo}:{tipo}")

            try:
                cached = await self.cache_service.get(cache_key)
            except Exception:
                cached = None

            if cached is not None:
                return CatalogoItem.model_validate(cached)

            item = await self._postgres_repo.get_by_codigo(codigo, tipo)
            if item is None:
                return None

            payload = _dump_item(item)

            try:
                await self.cache_service.set(
                    cache_key,
                    payload,
                    ttl_seconds=self.cache_service.code_ttl_seconds,
                )
            except Exception:
                pass

            return CatalogoItem.model_validate(payload)

    async def buscar_por_prefixo_codigo(self, prefix: str, limit: int = 10) -> list[dict[str, Any]]:
        """Search active catalog items by code prefix (legacy /search behavior)."""

        normalized_prefix = str(prefix).strip()
        normalized_limit = max(1, min(int(limit), 100))

        record_search_request("legacy_codigo")
        with observe_search_latency("legacy_codigo"):
            cache_key = f"legacy:prefix:{normalized_prefix}:{normalized_limit}"

            try:
                cached = await self.cache_service.get(cache_key)
            except Exception:
                cached = None

            if cached is not None:
                cached_items = cached.get("items", []) if isinstance(cached, Mapping) else []
                return [dict(item) for item in cached_items]

            items = await self._postgres_repo.search_by_codigo_prefix(
                normalized_prefix,
                normalized_limit,
            )
            payload_items = [_dump_item(item) for item in items]

            try:
                await self.cache_service.set(
                    cache_key,
                    {"items": payload_items},
                    ttl_seconds=600,
                )
            except Exception:
                pass

            return payload_items

    async def buscar_por_descricao_legacy(self, query: str, limit: int = 10) -> dict[str, Any]:
        """Search full text for legacy /search, returning max_score metadata."""

        normalized_query = str(query).strip()
        normalized_limit = max(1, min(int(limit), 100))

        record_search_request("legacy_descricao")
        with observe_search_latency("legacy_descricao"):
            digest = hashlib.md5(normalized_query.encode("utf-8")).hexdigest()
            cache_key = f"legacy:descricao:{digest}:{normalized_limit}"

            try:
                cached = await self.cache_service.get(cache_key)
            except Exception:
                cached = None

            if cached is not None:
                return dict(cached)

            result = await self._elastic_repo.search_with_max_score(
                normalized_query,
                tipo=None,
                page=1,
                limit=normalized_limit,
            )
            payload = dict(result)
            legacy_items: list[dict[str, Any]] = []
            for item in payload.get("items", []) or []:
                normalized_item = _dump_item(item)
                if isinstance(item, Mapping):
                    if "score" in item:
                        normalized_item["score"] = item["score"]
                    elif "_score" in item:
                        normalized_item["score"] = item["_score"]
                legacy_items.append(normalized_item)
            payload["items"] = legacy_items
            payload["total"] = int(payload.get("total") or len(payload["items"]))
            payload["max_score"] = float(payload.get("max_score") or 0.0)
            payload["query_time_ms"] = int(payload.get("query_time_ms") or 0)

            try:
                await self.cache_service.set(cache_key, payload, ttl_seconds=600)
            except Exception:
                pass

            return payload


__all__ = ["CatalogoService"]
