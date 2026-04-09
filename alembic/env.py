from __future__ import annotations

import asyncio
import sys
from logging.config import fileConfig
from pathlib import Path
from typing import Any

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

from app.models.catalogo import Base  # noqa: E402

target_metadata = Base.metadata


def _get_setting(source: Any, *names: str) -> Any:
    if source is None:
        return None

    if isinstance(source, dict):
        for name in names:
            candidates = (name, name.lower(), name.upper())
            for candidate in candidates:
                if candidate in source and source[candidate] is not None:
                    return source[candidate]
        return None

    for name in names:
        candidates = (name, name.lower(), name.upper())
        for candidate in candidates:
            if hasattr(source, candidate):
                value = getattr(source, candidate)
                if value is not None:
                    return value
    return None


def _load_settings() -> Any | None:
    try:
        from app.config import get_settings
    except Exception:
        return None

    if not callable(get_settings):
        return None

    try:
        return get_settings()
    except Exception:
        return None


def _resolve_database_url() -> str:
    settings = _load_settings()

    if settings is not None:
        direct_url = _get_setting(
            settings,
            "database_url",
            "DATABASE_URL",
            "postgres_url",
            "POSTGRES_URL",
            "sqlalchemy_url",
            "SQLALCHEMY_URL",
        )
        if direct_url:
            return str(direct_url)

        host = _get_setting(settings, "postgres_host", "POSTGRES_HOST") or "localhost"
        port = _get_setting(settings, "postgres_port", "POSTGRES_PORT") or 5432
        database = _get_setting(settings, "postgres_db", "POSTGRES_DB") or "catmat_catser"
        user = _get_setting(settings, "postgres_user", "POSTGRES_USER") or "api_user"
        password = _get_setting(settings, "postgres_password", "POSTGRES_PASSWORD") or "secret"

        return str(
            URL.create(
                "postgresql+asyncpg",
                username=str(user),
                password=str(password),
                host=str(host),
                port=int(port),
                database=str(database),
            )
        )

    try:
        from app.database import DATABASE_URL
    except Exception as exc:  # pragma: no cover - defensive fallback
        raise RuntimeError("Could not resolve a database URL for Alembic.") from exc

    return DATABASE_URL


database_url = _resolve_database_url()
config.set_main_option("sqlalchemy.url", database_url)


def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = create_async_engine(database_url, poolclass=pool.NullPool)

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
