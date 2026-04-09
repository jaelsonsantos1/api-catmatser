"""FastAPI application entrypoint."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from time import perf_counter
from typing import Any

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config import Settings, get_settings
from app.elastic import ensure_index_exists
from app.metrics import configure_metrics
from app.routers.catalogo import router as catalogo_router
from app.routers.legacy import router as legacy_router
from app.schemas.catalogo import HealthResponse

try:
    from elasticsearch import AsyncElasticsearch
except ImportError:  # pragma: no cover - dependency should exist in runtime image
    AsyncElasticsearch = None  # type: ignore[assignment]


logger = logging.getLogger(__name__)


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    logging.getLogger().setLevel(level)


def _create_postgres_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url or "",
        pool_size=5,
        max_overflow=15,
        pool_pre_ping=True,
    )


def _create_redis_client(settings: Settings) -> Redis:
    return Redis.from_url(settings.redis_url, decode_responses=True)


def _create_elasticsearch_client(settings: Settings) -> Any:
    if AsyncElasticsearch is None:
        raise RuntimeError("elasticsearch package is not available")
    return AsyncElasticsearch(settings.elasticsearch_url)


async def _check_postgres(engine: AsyncEngine) -> str:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    return "ok"


async def _check_elasticsearch(client: Any, settings: Settings) -> str:
    await client.ping()
    await ensure_index_exists(
        client=client,
        index_name=settings.elasticsearch_index,
        recreate_if_exists=settings.elasticsearch_recreate_index_on_startup,
    )
    return "ok"


async def _probe_elasticsearch(client: Any) -> str:
    await client.ping()
    return "ok"


async def _check_redis(client: Redis) -> str:
    await client.ping()
    return "ok"


async def _probe_dependencies(app: FastAPI, settings: Settings | None = None) -> HealthResponse:
    resolved_settings = settings or get_settings()

    engine = getattr(app.state, "postgres_engine", None)
    redis_client = getattr(app.state, "redis_client", None)
    es_client = getattr(app.state, "elasticsearch_client", None)

    temp_engine: AsyncEngine | None = None
    temp_redis: Redis | None = None
    temp_es: Any = None

    try:
        if engine is None:
            temp_engine = _create_postgres_engine(resolved_settings)
            engine = temp_engine

        if redis_client is None:
            temp_redis = _create_redis_client(resolved_settings)
            redis_client = temp_redis

        if es_client is None:
            temp_es = _create_elasticsearch_client(resolved_settings)
            es_client = temp_es

        probe_results = await asyncio.gather(
            _check_postgres(engine),
            _probe_elasticsearch(es_client),
            _check_redis(redis_client),
            return_exceptions=True,
        )
    finally:
        if temp_es is not None:
            with suppress(Exception):
                await temp_es.close()
        if temp_redis is not None:
            with suppress(Exception):
                await temp_redis.aclose()
        if temp_engine is not None:
            with suppress(Exception):
                await temp_engine.dispose()

    postgres_result, elasticsearch_result, redis_result = probe_results
    postgres_status = "ok" if postgres_result == "ok" else "down"
    elasticsearch_status = "ok" if elasticsearch_result == "ok" else "down"
    redis_status = "ok" if redis_result == "ok" else "down"

    return HealthResponse(
        postgres=postgres_status,
        elasticsearch=elasticsearch_status,
        redis=redis_status,
        version=resolved_settings.api_version,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    _configure_logging(settings.log_level)

    postgres_engine = _create_postgres_engine(settings)
    redis_client = _create_redis_client(settings)
    elasticsearch_client = _create_elasticsearch_client(settings)

    try:
        await asyncio.gather(
            _check_postgres(postgres_engine),
            _check_elasticsearch(elasticsearch_client, settings),
            _check_redis(redis_client),
        )
    except Exception:
        with suppress(Exception):
            await elasticsearch_client.close()
        with suppress(Exception):
            await redis_client.aclose()
        with suppress(Exception):
            await postgres_engine.dispose()
        raise

    app.state.settings = settings
    app.state.postgres_engine = postgres_engine
    app.state.redis_client = redis_client
    app.state.elasticsearch_client = elasticsearch_client

    try:
        yield
    finally:
        with suppress(Exception):
            await elasticsearch_client.close()
        with suppress(Exception):
            await redis_client.aclose()
        with suppress(Exception):
            await postgres_engine.dispose()


settings = get_settings()

app = FastAPI(
    title=settings.api_title,
    version=settings.api_version,
    description=settings.api_description,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins or ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

configure_metrics(app)
app.include_router(catalogo_router)
app.include_router(legacy_router)


@app.middleware("http")
async def log_request_time(request: Request, call_next: Callable[[Request], Awaitable[Any]]) -> Response:
    start = perf_counter()
    response = await call_next(request)
    duration_ms = (perf_counter() - start) * 1000
    response.headers["X-Process-Time-ms"] = f"{duration_ms:.2f}"
    logger.info(
        "%s %s -> %s in %.2f ms",
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


@app.exception_handler(RequestValidationError)
async def request_validation_exception_handler_override(
    request: Request,
    exc: RequestValidationError,
):
    if request.url.path == "/search":
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": "Query vazia"},
        )
    return await request_validation_exception_handler(request, exc)


@app.get(
    "/health",
    response_model=HealthResponse,
    summary="Health check",
    description="Retorna o estado das dependências da aplicação.",
)
async def health(request: Request) -> HealthResponse:
    """Compose-friendly health check endpoint."""

    return await _probe_dependencies(request.app, getattr(request.app.state, "settings", None))
