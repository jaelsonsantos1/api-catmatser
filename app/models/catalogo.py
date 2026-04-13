"""SQLAlchemy model for the `catalogo` table."""

from __future__ import annotations

import os
from datetime import datetime

from sqlalchemy import DateTime, Index, String, Text, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models in the application."""


class Catalogo(Base):
    """Catalog item stored in PostgreSQL."""

    __tablename__ = (os.getenv("TABLE_NAME", "catalogo").strip() or "catalogo")

    codigo: Mapped[str] = mapped_column(String(20), primary_key=True)
    tipo: Mapped[str] = mapped_column(String(10), primary_key=True)
    descricao: Mapped[str] = mapped_column(Text, nullable=False)
    codigo_grupo: Mapped[str | None] = mapped_column(String(20), nullable=True)
    nome_grupo: Mapped[str | None] = mapped_column(Text, nullable=True)
    codigo_classe: Mapped[str | None] = mapped_column(String(20), nullable=True)
    nome_classe: Mapped[str | None] = mapped_column(Text, nullable=True)
    codigo_pdm: Mapped[str | None] = mapped_column(String(20), nullable=True)
    nome_pdm: Mapped[str | None] = mapped_column(Text, nullable=True)
    codigo_ncm: Mapped[str | None] = mapped_column(String(20), nullable=True)
    status: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
        server_default=text("'ativo'"),
    )
    criado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        Index("ix_catalogo_tipo", "tipo"),
        Index("ix_catalogo_codigo_grupo", "codigo_grupo"),
        Index(
            "ix_catalogo_descricao_trgm",
            "descricao",
            postgresql_using="gin",
            postgresql_ops={"descricao": "gin_trgm_ops"},
        ),
    )
