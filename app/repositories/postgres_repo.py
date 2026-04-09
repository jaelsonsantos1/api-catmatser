"""Async PostgreSQL repository for the catalog table."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.catalogo import Catalogo

CatalogoRecord = Mapping[str, Any]


def _normalize_codigo(value: object) -> str:
    """Convert a catalog code to the canonical string form."""

    codigo = str(value).strip()
    if not codigo:
        raise ValueError("Each item must contain a non-empty 'codigo' value.")
    return codigo


def _normalize_tipo(value: object) -> str:
    """Convert a catalog type to the canonical string form."""

    tipo = str(value).strip().upper()
    if not tipo:
        raise ValueError("Each item must contain a non-empty 'tipo' value.")
    return tipo


def _normalize_item(item: CatalogoRecord) -> dict[str, Any]:
    """Normalize an incoming catalog record for persistence."""

    if "codigo" not in item:
        raise ValueError("Each item must contain a 'codigo' value.")
    if "descricao" not in item:
        raise ValueError("Each item must contain a 'descricao' value.")
    if "tipo" not in item:
        raise ValueError("Each item must contain a 'tipo' value.")

    codigo = _normalize_codigo(item["codigo"])
    descricao = str(item["descricao"]).strip()
    tipo = _normalize_tipo(item["tipo"])
    status = str(item.get("status") or "ativo").strip().lower() or "ativo"

    if not descricao:
        raise ValueError(f"Item '{codigo}' must contain a non-empty 'descricao' value.")

    return {
        "codigo": codigo,
        "descricao": descricao,
        "tipo": tipo,
        "codigo_grupo": item.get("codigo_grupo"),
        "nome_grupo": item.get("nome_grupo"),
        "codigo_classe": item.get("codigo_classe"),
        "nome_classe": item.get("nome_classe"),
        "codigo_pdm": item.get("codigo_pdm"),
        "nome_pdm": item.get("nome_pdm"),
        "codigo_ncm": item.get("codigo_ncm"),
        "status": status,
    }


def _deduplicate_by_codigo_tipo(items: Sequence[CatalogoRecord]) -> list[dict[str, Any]]:
    """Normalize items and keep only the latest occurrence for each code/type pair."""

    deduplicated: dict[tuple[str, str], dict[str, Any]] = {}
    for item in items:
        normalized = _normalize_item(item)
        deduplicated[(normalized["codigo"], normalized["tipo"])] = normalized
    return list(deduplicated.values())


def _unique_codigos(codigos: Sequence[object]) -> list[str]:
    """Normalize codes and keep stable first-seen order."""

    seen: set[str] = set()
    unique: list[str] = []
    for codigo in codigos:
        normalized = _normalize_codigo(codigo)
        if normalized in seen:
            continue
        seen.add(normalized)
        unique.append(normalized)
    return unique


class CatalogoPostgresRepository:
    """Repository responsible for catalog persistence in PostgreSQL."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind the repository to an async SQLAlchemy session."""

        self._session = session

    @property
    def session(self) -> AsyncSession:
        """Return the SQLAlchemy async session used by the repository."""

        return self._session

    async def get_by_codigo(self, codigo: str, tipo: str) -> Catalogo | None:
        """Return a catalog row by its primary key.

        Args:
            codigo: Catalog code.
            tipo: Catalog type.
        """

        normalized_codigo = _normalize_codigo(codigo)
        statement = select(Catalogo).where(
            Catalogo.codigo == normalized_codigo,
            Catalogo.tipo == _normalize_tipo(tipo),
        )

        result = await self.session.execute(statement)
        return result.scalars().first()

    async def count(self) -> int:
        """Return the total number of catalog rows stored in PostgreSQL."""

        statement = select(func.count()).select_from(Catalogo)
        result = await self.session.execute(statement)
        return int(result.scalar_one())

    async def list_all_codigos(self) -> list[str]:
        """Return all catalog codes ordered by code."""

        statement = select(Catalogo.codigo).order_by(Catalogo.codigo)
        result = await self.session.execute(statement)
        return list(result.scalars().all())

    async def list_codigos_por_tipo(self, tipo: str) -> list[str]:
        """Return active catalog codes for a given type ordered by code."""

        statement = (
            select(Catalogo.codigo)
            .where(Catalogo.tipo == _normalize_tipo(tipo), Catalogo.status == "ativo")
            .order_by(Catalogo.codigo)
        )
        result = await self.session.execute(statement)
        return list(result.scalars().all())

    async def search_by_codigo_prefix(self, prefix: str, limit: int = 10) -> list[Catalogo]:
        """Return active catalog rows whose code starts with the given prefix."""

        normalized_prefix = _normalize_codigo(prefix)
        limit = max(int(limit), 1)
        statement = (
            select(Catalogo)
            .where(
                Catalogo.codigo.like(f"{normalized_prefix}%"),
                Catalogo.status == "ativo",
            )
            .order_by(Catalogo.codigo.asc())
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return list(result.scalars().all())

    async def upsert(self, items: Sequence[CatalogoRecord]) -> int:
        """Insert or update catalog rows in bulk.

        Rows are updated only when at least one mutable field changes. This
        avoids unnecessary writes and keeps ``atualizado_em`` stable for
        unchanged records.

        Args:
            items: Sequence of catalog records with at least ``codigo``,
                ``descricao`` and ``tipo``.

        Returns:
            Number of rows inserted or updated.
        """

        rows = _deduplicate_by_codigo_tipo(items)
        if not rows:
            return 0

        statement = insert(Catalogo).values(rows)
        excluded = statement.excluded
        changed = or_(
            Catalogo.descricao.is_distinct_from(excluded.descricao),
            Catalogo.codigo_grupo.is_distinct_from(excluded.codigo_grupo),
            Catalogo.nome_grupo.is_distinct_from(excluded.nome_grupo),
            Catalogo.codigo_classe.is_distinct_from(excluded.codigo_classe),
            Catalogo.nome_classe.is_distinct_from(excluded.nome_classe),
            Catalogo.codigo_pdm.is_distinct_from(excluded.codigo_pdm),
            Catalogo.nome_pdm.is_distinct_from(excluded.nome_pdm),
            Catalogo.codigo_ncm.is_distinct_from(excluded.codigo_ncm),
            Catalogo.status.is_distinct_from(excluded.status),
        )
        statement = statement.on_conflict_do_update(
            index_elements=[Catalogo.codigo, Catalogo.tipo],
            set_={
                "descricao": excluded.descricao,
                "codigo_grupo": excluded.codigo_grupo,
                "nome_grupo": excluded.nome_grupo,
                "codigo_classe": excluded.codigo_classe,
                "nome_classe": excluded.nome_classe,
                "codigo_pdm": excluded.codigo_pdm,
                "nome_pdm": excluded.nome_pdm,
                "codigo_ncm": excluded.codigo_ncm,
                "status": excluded.status,
            },
            where=changed,
        ).returning(Catalogo.codigo)

        result = await self.session.execute(statement)
        return len(result.scalars().all())

    async def marcar_inativo(self, codigos: Sequence[object], tipo: str) -> int:
        """Mark the given catalog codes as inactive for a given type.

        This helper is useful during ingestion when a source snapshot no
        longer contains some records. It performs an update only for rows that
        are not already inactive.

        Args:
            codigos: Codes that should be marked as inactive.
            tipo: Catalog type that constrains the update.

        Returns:
            Number of rows updated.
        """

        unique_codigos = _unique_codigos(codigos)
        if not unique_codigos:
            return 0

        statement = (
            update(Catalogo)
            .where(
                Catalogo.codigo.in_(unique_codigos),
                Catalogo.tipo == _normalize_tipo(tipo),
                Catalogo.status.is_distinct_from("inativo"),
            )
            .values(status="inativo")
            .returning(Catalogo.codigo)
        )
        result = await self.session.execute(statement)
        return len(result.scalars().all())

    async def mark_inactive(self, codigos: Sequence[object], tipo: str | None = None) -> int:
        """Backward-compatible wrapper for :meth:`marcar_inativo`."""

        if tipo is None:
            unique_codigos = _unique_codigos(codigos)
            if not unique_codigos:
                return 0

            statement = (
                update(Catalogo)
                .where(
                    Catalogo.codigo.in_(unique_codigos),
                    Catalogo.status.is_distinct_from("inativo"),
                )
                .values(status="inativo")
                .returning(Catalogo.codigo)
            )
            result = await self.session.execute(statement)
            return len(result.scalars().all())

        return await self.marcar_inativo(codigos, tipo)
