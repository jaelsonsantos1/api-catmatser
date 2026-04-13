"""Application settings loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _normalize_cors_origins(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [origin.strip() for origin in value.split(",") if origin.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(origin).strip() for origin in value if str(origin).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _normalize_database_url(value: str | None) -> str | None:
    """Normalize database URLs to SQLAlchemy asyncpg format when possible."""

    if value is None:
        return None

    url = value.strip()
    if not url:
        return None

    if url.startswith("postgresql+asyncpg://"):
        return url
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    return url


class Settings(BaseSettings):
    """Validated application configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Contract variables
    postgres_host: str = Field(default="localhost", validation_alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5432, validation_alias="POSTGRES_PORT")
    postgres_db: str = Field(default="catmat_catser", validation_alias="POSTGRES_DB")
    postgres_user: str = Field(default="api_user", validation_alias="POSTGRES_USER")
    postgres_password: str = Field(default="secret", validation_alias="POSTGRES_PASSWORD")

    elasticsearch_url: str = Field(default="http://localhost:9200", validation_alias="ELASTICSEARCH_URL")
    elasticsearch_index: str = Field(default="catalogo_gov", validation_alias="ELASTICSEARCH_INDEX")
    elasticsearch_recreate_index_on_startup: bool = Field(
        default=False,
        validation_alias="ELASTICSEARCH_RECREATE_INDEX_ON_STARTUP",
    )

    redis_url: str = Field(default="redis://localhost:6379/0", validation_alias="REDIS_URL")

    api_port: int = Field(default=8000, validation_alias="API_PORT")
    api_env: str = Field(default="development", validation_alias="API_ENV")

    # App/runtime variables
    api_title: str = Field(default="CATMAT/CATSER API", validation_alias="API_TITLE")
    api_description: str = Field(
        default="API FastAPI para consulta de itens CATMAT e CATSER.",
        validation_alias="API_DESCRIPTION",
    )
    api_version: str = Field(default="0.1.0", validation_alias="API_VERSION")
    log_level: str = Field(default="INFO", validation_alias="LOG_LEVEL")
    cors_origins: str | list[str] | None = Field(default=None, validation_alias="CORS_ORIGINS")
    database_url: str | None = Field(default=None, validation_alias="DATABASE_URL")
    ingestion_data_dir: str = Field(default=".ingestion", validation_alias="INGESTION_DATA_DIR")
    cache_key_prefix: str = Field(default="", validation_alias="CACHE_KEY_PREFIX")
    cache_code_ttl_seconds: int = Field(default=21600, validation_alias="CACHE_CODE_TTL_SECONDS")
    cache_search_ttl_seconds: int = Field(default=1800, validation_alias="CACHE_SEARCH_TTL_SECONDS")
    table_name: str = Field(default="catalogo", validation_alias="TABLE_NAME")

    @model_validator(mode="after")
    def _derive_database_url(self) -> "Settings":
        normalized_database_url = _normalize_database_url(self.database_url)
        if normalized_database_url:
            self.database_url = normalized_database_url
        else:
            self.database_url = (
                f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
                f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
            )

        self.cors_origins = _normalize_cors_origins(self.cors_origins)
        self.table_name = (self.table_name or "catalogo").strip() or "catalogo"
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached settings instance."""

    return Settings()


settings = get_settings()
