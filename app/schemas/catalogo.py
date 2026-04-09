"""Pydantic schemas for catalog search and health responses."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CatalogoItem(BaseModel):
    """Representation of a catalog item returned by the API."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    codigo: str
    descricao: str
    tipo: Literal["CATMAT", "CATSER"]
    codigo_grupo: str | None = None
    nome_grupo: str | None = None
    codigo_classe: str | None = None
    nome_classe: str | None = None
    codigo_pdm: str | None = None
    nome_pdm: str | None = None
    codigo_ncm: str | None = None
    status: Literal["ativo", "inativo"]
    atualizado_em: datetime


class SearchQuery(BaseModel):
    """Validated query parameters used to search the catalog."""

    q: str = Field(min_length=2, max_length=200)
    tipo: Literal["CATMAT", "CATSER"] | None = None
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=20, ge=1, le=100)


class LegacySearchRequest(BaseModel):
    """Validated request body for legacy POST /search."""

    query: str = Field(min_length=1, max_length=200)

    @field_validator("query")
    @classmethod
    def query_nao_vazia(cls, value: str) -> str:
        query = value.strip()
        if not query:
            raise ValueError("Query vazia")
        return query


class LegacyResultItem(BaseModel):
    """Legacy response item shape expected by old consumers."""

    model_config = ConfigDict(extra="forbid")

    codigo: str
    descricao_original: str
    score: float


class LegacySearchResponse(BaseModel):
    """Legacy response envelope for POST /search."""

    data: list[LegacyResultItem]


class PaginatedResponse(BaseModel):
    """Paginated catalog search response."""

    total: int
    page: int
    limit: int
    items: list[CatalogoItem]
    query_time_ms: int


class HealthResponse(BaseModel):
    """Service health status for downstream dependencies."""

    postgres: str
    elasticsearch: str
    redis: str
    version: str
