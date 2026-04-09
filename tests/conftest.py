from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import suppress
import importlib

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.database import DATABASE_URL, get_db
from app.elastic import ELASTICSEARCH_URL
from app.models.catalogo import Base

REDIS_TEST_DB_URL = "redis://localhost:6379/1"
ELASTICSEARCH_TEST_INDEX = "catalogo_gov_test"


def _load_fastapi_app():
    """Import the FastAPI app lazily so this file stays usable before app.main exists."""

    try:
        module = importlib.import_module("app.main")
    except ModuleNotFoundError as exc:
        if exc.name == "app.main":
            pytest.skip("app.main ainda nao existe; http_client sera habilitado quando a API estiver pronta.")
        raise

    fastapi_app = getattr(module, "app", None)
    if fastapi_app is None:
        pytest.skip("app.main nao expoe `app`; http_client aguardando integracao.")
    return fastapi_app


@pytest.fixture
def sample_items() -> list[dict[str, object]]:
    """Representative catalog items for unit/integration tests."""

    return [
        {
            "codigo": "1001",
            "descricao": "Cadeira ergonomica catalogo",
            "tipo": "CATMAT",
            "codigo_grupo": "10",
            "nome_grupo": "Mobiliario",
            "codigo_classe": "10.01",
            "nome_classe": "Cadeiras",
            "codigo_pdm": "10.01.001",
            "nome_pdm": "Cadeira ergonomica",
            "codigo_ncm": "9401.31.00",
            "status": "ativo",
        },
        {
            "codigo": "1002",
            "descricao": "Mesa de escritorio catalogo",
            "tipo": "CATMAT",
            "codigo_grupo": "10",
            "nome_grupo": "Mobiliario",
            "codigo_classe": "10.02",
            "nome_classe": "Mesas",
            "codigo_pdm": "10.02.001",
            "nome_pdm": "Mesa de escritorio",
            "codigo_ncm": "9403.30.00",
            "status": "ativo",
        },
        {
            "codigo": "1003",
            "descricao": "Notebook administrativo catalogo",
            "tipo": "CATMAT",
            "codigo_grupo": "20",
            "nome_grupo": "Informatica",
            "codigo_classe": "20.01",
            "nome_classe": "Computadores Portateis",
            "codigo_pdm": "20.01.001",
            "nome_pdm": "Notebook administrativo",
            "codigo_ncm": "8471.30.12",
            "status": "ativo",
        },
        {
            "codigo": "1004",
            "descricao": "Impressora multifuncional catalogo",
            "tipo": "CATMAT",
            "codigo_grupo": "20",
            "nome_grupo": "Informatica",
            "codigo_classe": "20.02",
            "nome_classe": "Impressoras",
            "codigo_pdm": "20.02.001",
            "nome_pdm": "Impressora multifuncional",
            "codigo_ncm": "8443.31.00",
            "status": "ativo",
        },
        {
            "codigo": "1005",
            "descricao": "Servicos de manutencao predial catalogo",
            "tipo": "CATSER",
            "codigo_grupo": "30",
            "nome_grupo": "Servicos Prediais",
            "codigo_classe": "30.01",
            "nome_classe": "Manutencao",
            "codigo_pdm": None,
            "nome_pdm": None,
            "codigo_ncm": None,
            "status": "ativo",
        },
        {
            "codigo": "1006",
            "descricao": "Limpeza e conservacao catalogo",
            "tipo": "CATSER",
            "codigo_grupo": "30",
            "nome_grupo": "Servicos Prediais",
            "codigo_classe": "30.02",
            "nome_classe": "Limpeza",
            "codigo_pdm": None,
            "nome_pdm": None,
            "codigo_ncm": None,
            "status": "ativo",
        },
        {
            "codigo": "1007",
            "descricao": "Agua mineral sem gas catalogo",
            "tipo": "CATMAT",
            "codigo_grupo": "40",
            "nome_grupo": "Alimentos e Bebidas",
            "codigo_classe": "40.01",
            "nome_classe": "Aguas",
            "codigo_pdm": "40.01.001",
            "nome_pdm": "Agua mineral",
            "codigo_ncm": "2201.10.00",
            "status": "ativo",
        },
        {
            "codigo": "1008",
            "descricao": "Papel sulfite A4 catalogo",
            "tipo": "CATMAT",
            "codigo_grupo": "50",
            "nome_grupo": "Papelaria",
            "codigo_classe": "50.01",
            "nome_classe": "Papeis",
            "codigo_pdm": "50.01.001",
            "nome_pdm": "Papel sulfite A4",
            "codigo_ncm": "4802.56.90",
            "status": "ativo",
        },
        {
            "codigo": "17302",
            "descricao": "Papel kraft reciclado catalogo",
            "tipo": "CATMAT",
            "codigo_grupo": "50",
            "nome_grupo": "Papelaria",
            "codigo_classe": "50.02",
            "nome_classe": "Papeis Especiais",
            "codigo_pdm": "50.02.001",
            "nome_pdm": "Papel kraft reciclado",
            "codigo_ncm": "4804.39.90",
            "status": "ativo",
        },
        {
            "codigo": "17302",
            "descricao": "Servico de fornecimento de papel catalogo",
            "tipo": "CATSER",
            "codigo_grupo": "60",
            "nome_grupo": "Suprimentos",
            "codigo_classe": "60.01",
            "nome_classe": "Fornecimento",
            "codigo_pdm": None,
            "nome_pdm": None,
            "codigo_ncm": None,
            "status": "ativo",
        },
        {
            "codigo": "1009",
            "descricao": "Transporte de encomendas catalogo",
            "tipo": "CATSER",
            "codigo_grupo": "70",
            "nome_grupo": "Logistica",
            "codigo_classe": "70.01",
            "nome_classe": "Transporte",
            "codigo_pdm": None,
            "nome_pdm": None,
            "codigo_ncm": None,
            "status": "ativo",
        },
        {
            "codigo": "1010",
            "descricao": "Suporte tecnico especializado catalogo",
            "tipo": "CATSER",
            "codigo_grupo": "80",
            "nome_grupo": "Tecnologia da Informacao",
            "codigo_classe": "80.01",
            "nome_classe": "Suporte",
            "codigo_pdm": None,
            "nome_pdm": None,
            "codigo_ncm": None,
            "status": "ativo",
        },
    ]


@pytest_asyncio.fixture(scope="session")
async def postgres_engine() -> AsyncIterator[AsyncEngine]:
    """Create a dedicated async engine for the test database."""

    engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)

    try:
        async with engine.begin() as connection:
            await connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            await connection.run_sync(Base.metadata.create_all)
    except Exception as exc:  # pragma: no cover - depends on external PostgreSQL service
        with suppress(Exception):
            await engine.dispose()
        pytest.skip(f"PostgreSQL indisponivel para testes: {exc}")

    try:
        yield engine
    finally:
        with suppress(Exception):
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.drop_all)
        with suppress(Exception):
            await engine.dispose()


@pytest_asyncio.fixture
async def postgres_db(postgres_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Provide an async session isolated by transaction rollback after each test."""

    async with postgres_engine.connect() as connection:
        outer_transaction = await connection.begin()
        session = AsyncSession(bind=connection, expire_on_commit=False)
        await session.begin_nested()

        @event.listens_for(session.sync_session, "after_transaction_end")
        def _restart_savepoint(sync_session, transaction):  # type: ignore[no-untyped-def]
            if transaction.nested and not transaction._parent.nested:
                sync_session.begin_nested()

        try:
            yield session
        finally:
            with suppress(Exception):
                event.remove(session.sync_session, "after_transaction_end", _restart_savepoint)
            with suppress(Exception):
                await session.close()
            with suppress(Exception):
                await outer_transaction.rollback()


@pytest_asyncio.fixture
async def redis_client() -> AsyncIterator[Redis]:
    """Use Redis database 1 and flush it before and after each test."""

    client = Redis.from_url(REDIS_TEST_DB_URL, decode_responses=True)

    try:
        await client.ping()
    except Exception as exc:  # pragma: no cover - depends on external Redis service
        with suppress(Exception):
            await client.aclose()
        pytest.skip(f"Redis indisponivel para testes: {exc}")

    await client.flushdb()
    try:
        yield client
    finally:
        with suppress(Exception):
            await client.flushdb()
        with suppress(Exception):
            await client.aclose()


@pytest_asyncio.fixture
async def es_client() -> AsyncIterator[object]:
    """Create and isolate the test Elasticsearch index."""

    try:
        from elasticsearch import AsyncElasticsearch
    except ImportError as exc:  # pragma: no cover - optional local dependency
        pytest.skip(f"Dependencia Elasticsearch ausente: {exc}")

    client = AsyncElasticsearch(ELASTICSEARCH_URL)

    try:
        await client.ping()
    except Exception as exc:  # pragma: no cover - depends on external Elasticsearch service
        with suppress(Exception):
            await client.close()
        pytest.skip(f"Elasticsearch indisponivel para testes: {exc}")

    with suppress(Exception):
        await client.indices.delete(index=ELASTICSEARCH_TEST_INDEX, ignore_unavailable=True)

    from app.elastic import ensure_index_exists

    await ensure_index_exists(client=client, index_name=ELASTICSEARCH_TEST_INDEX)

    try:
        yield client
    finally:
        with suppress(Exception):
            await client.indices.delete(index=ELASTICSEARCH_TEST_INDEX, ignore_unavailable=True)
        with suppress(Exception):
            await client.close()


@pytest_asyncio.fixture
async def http_client(
    request: pytest.FixtureRequest,
) -> AsyncIterator[AsyncClient]:
    """Async HTTP client wired against the FastAPI app when it is available."""

    fastapi_app = _load_fastapi_app()

    postgres_db = request.getfixturevalue("postgres_db")
    es_client = request.getfixturevalue("es_client")
    redis_client = request.getfixturevalue("redis_client")
    sentinel = object()
    previous_es_client = sentinel
    previous_redis_client = sentinel
    elastic_module = None
    cache_module = None

    async def _override_get_db():
        yield postgres_db

    fastapi_app.dependency_overrides[get_db] = _override_get_db

    with suppress(Exception):
        elastic_module = importlib.import_module("app.elastic")
        previous_es_client = getattr(elastic_module, "es_client", sentinel)
        setattr(elastic_module, "es_client", es_client)

    with suppress(Exception):
        cache_module = importlib.import_module("app.cache")
        previous_redis_client = getattr(cache_module, "_redis_client", sentinel)
        setattr(cache_module, "_redis_client", redis_client)

    transport = ASGITransport(app=fastapi_app)
    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
    finally:
        fastapi_app.dependency_overrides.pop(get_db, None)
        if elastic_module is not None and previous_es_client is not sentinel:
            with suppress(Exception):
                setattr(elastic_module, "es_client", previous_es_client)
        if cache_module is not None and previous_redis_client is not sentinel:
            with suppress(Exception):
                setattr(cache_module, "_redis_client", previous_redis_client)
