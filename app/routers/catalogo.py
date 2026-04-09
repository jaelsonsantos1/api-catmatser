"""Catalog API router."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.cache import CacheService
from app.config import get_settings
from app.repositories.elastic_repo import CatalogoElasticRepository
from app.repositories.postgres_repo import CatalogoPostgresRepository
from app.schemas.catalogo import CatalogoItem, HealthResponse, PaginatedResponse, SearchQuery
from app.services.catalogo_service import CatalogoService

router = APIRouter(prefix="/api/v1", tags=["catalogo"])
catalogo_router = router


def _get_settings(request: Request):
    settings = getattr(request.app.state, "settings", None)
    return settings or get_settings()


async def _get_service(request: Request) -> AsyncGenerator[CatalogoService, None]:
    """Build a CatalogoService from application state for the current request."""

    settings = _get_settings(request)
    postgres_engine = getattr(request.app.state, "postgres_engine", None)
    redis_client = getattr(request.app.state, "redis_client", None)
    elasticsearch_client = getattr(request.app.state, "elasticsearch_client", None)

    if postgres_engine is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="PostgreSQL engine is not available.",
        )
    if redis_client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis client is not available.",
        )
    if elasticsearch_client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Elasticsearch client is not available.",
        )

    session_factory = async_sessionmaker(bind=postgres_engine, expire_on_commit=False)
    async with session_factory() as session:
        cache_service = CacheService(client=redis_client)
        elastic_repo = CatalogoElasticRepository(
            client=elasticsearch_client,
            index_name=getattr(settings, "elasticsearch_index", None),
        )
        postgres_repo = CatalogoPostgresRepository(session)
        yield CatalogoService(
            elastic_repo=elastic_repo,
            postgres_repo=postgres_repo,
            cache_service=cache_service,
        )


def _service_failure(exc: Exception, action: str) -> HTTPException:
    """Translate backend failures into API-ready HTTP errors."""

    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=f"{action} timed out.")
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"{action} is unavailable.")


async def _probe_postgres(engine) -> str:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    return "ok"


async def _probe_redis(client) -> str:
    return "ok" if bool(await client.ping()) else "down"


async def _probe_elasticsearch(client) -> str:
    return "ok" if bool(await client.ping()) else "down"


@router.get(
    "/items",
    response_model=PaginatedResponse,
    summary="List catalog items",
    description="Search catalog items by text query, optional tipo, and pagination parameters.",
)
async def list_items(
    q: Annotated[str, Query(min_length=2, max_length=200, description="Free text search query.")],
    tipo: Annotated[
        Literal["CATMAT", "CATSER"] | None,
        Query(description="Optional catalog type filter."),
    ] = None,
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    limit: Annotated[int, Query(ge=1, le=100, description="Maximum number of items per page.")] = 20,
    service: CatalogoService = Depends(_get_service),
) -> PaginatedResponse:
    """Return paginated catalog search results."""

    query = SearchQuery(q=q, tipo=tipo, page=page, limit=limit)
    try:
        return await service.buscar_por_descricao(query)
    except HTTPException:
        raise
    except Exception as exc:
        raise _service_failure(exc, "Catalog search") from exc


@router.get(
    "/items/{codigo}",
    response_model=CatalogoItem,
    summary="Get catalog item by code and type",
    description="Return a single catalog item identified by its codigo and required tipo query parameter.",
)
async def get_item_by_codigo(
    codigo: str,
    tipo: Annotated[
        Literal["CATMAT", "CATSER"],
        Query(description="Required catalog type. Use CATMAT or CATSER."),
    ],
    service: CatalogoService = Depends(_get_service),
) -> CatalogoItem:
    """Return a catalog item by codigo and tipo."""

    try:
        item = await service.buscar_por_codigo(codigo, tipo)
    except HTTPException:
        raise
    except Exception as exc:
        raise _service_failure(exc, "Catalog lookup") from exc

    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Catalog item '{codigo}' not found.",
        )
    return item


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Catalog health check",
    description="Check the health of PostgreSQL, Elasticsearch, and Redis used by the catalog API.",
)
async def health(request: Request) -> HealthResponse:
    """Return downstream dependency status for the catalog router."""

    settings = _get_settings(request)
    postgres_engine = getattr(request.app.state, "postgres_engine", None)
    redis_client = getattr(request.app.state, "redis_client", None)
    elasticsearch_client = getattr(request.app.state, "elasticsearch_client", None)

    postgres_status = "down"
    redis_status = "down"
    elasticsearch_status = "down"

    tasks: list[tuple[str, object]] = []
    if postgres_engine is not None:
        tasks.append(("postgres", _probe_postgres(postgres_engine)))
    if redis_client is not None:
        tasks.append(("redis", _probe_redis(redis_client)))
    if elasticsearch_client is not None:
        tasks.append(("elasticsearch", _probe_elasticsearch(elasticsearch_client)))

    if tasks:
        results = await asyncio.gather(*(task for _, task in tasks), return_exceptions=True)
        for (name, _task), result in zip(tasks, results, strict=False):
            status_value = "down" if isinstance(result, Exception) else str(result)
            if name == "postgres":
                postgres_status = status_value
            elif name == "redis":
                redis_status = status_value
            elif name == "elasticsearch":
                elasticsearch_status = status_value

    return HealthResponse(
        postgres=postgres_status,
        elasticsearch=elasticsearch_status,
        redis=redis_status,
        version=getattr(settings, "api_version", "unknown"),
    )


__all__ = ["catalogo_router", "router"]
