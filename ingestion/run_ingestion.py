"""Standalone ingestion pipeline for CATMAT and CATSER."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any, Iterable, Sequence

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import CacheService
from app.config import get_settings
from app.database import AsyncSessionLocal, engine
from app.elastic import ensure_index_exists
from app.metrics import record_ingestion_run, set_ingestion_records_processed
from app.models.catalogo import Base, Catalogo
from app.repositories.elastic_repo import CatalogoElasticRepository
from app.repositories.postgres_repo import CatalogoPostgresRepository
from ingestion.downloader import CATSER_URL, CATMAT_URL, CatmatDownloader
from ingestion.normalizer import normalize
from ingestion.parser import parse_catmat as parse_catmat_pipeline
from ingestion.parser import parse_xlsx

LOGGER_NAME = "ingestion.run_ingestion"
DEFAULT_BATCH_SIZE = 1000
CATMAT_BATCH_SIZE = 2000
UPSERT_BATCH_SIZE = 500


def _safe_table_name(value: str) -> str:
    """Validate table name used in raw SQL DDL statements."""

    name = (value or "").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"Invalid table name: {value!r}")
    return name


@dataclass(slots=True)
class SourceConfig:
    """Runtime configuration for one catalog source."""

    tipo: str
    url: str
    filename: str


@dataclass(slots=True)
class SourceResult:
    """Execution summary for a single catalog source."""

    tipo: str
    downloaded: bool = False
    skipped: bool = False
    parsed: int = 0
    upserted: int = 0
    removed: int = 0
    indexed: int = 0
    elapsed_ms: int = 0
    download_path: str | None = None
    errors: list[str] = field(default_factory=list)


class JsonFormatter(logging.Formatter):
    """Emit structured logs as JSON lines."""

    reserved = {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
    }

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        for key, value in record.__dict__.items():
            if key in self.reserved or key.startswith("_"):
                continue
            payload[key] = value
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging() -> None:
    """Configure root logging from ``LOG_LEVEL``."""
    level_name = get_settings().log_level.upper()
    level = getattr(logging, level_name, logging.INFO)

    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    root.addHandler(handler)


def _chunked(items: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    for index in range(0, len(items), size):
        yield items[index : index + size]


def _normalized_payload(items: list[dict[str, Any]], tipo: str) -> list[dict[str, Any]]:
    """Ensure the payload is ready for database persistence."""

    payload_by_codigo: dict[str, dict[str, Any]] = {}
    now = datetime.now(UTC)
    for item in items:
        codigo = str(item.get("codigo") or "").strip()
        descricao = str(item.get("descricao") or "").strip()
        if not codigo or not descricao:
            continue

        payload_by_codigo[codigo] = (
            {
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
                "status": item.get("status") or "ativo",
                # Necessário para compatibilidade com tabelas Django (auto_now/auto_now_add
                # não geram DEFAULT no banco quando inserido fora do ORM do Django).
                "criado_em": now,
                "atualizado_em": now,
            }
        )
    return list(payload_by_codigo.values())


def _prepare_batch_for_upsert(items: list[dict[str, Any]], tipo: str) -> list[dict[str, Any]]:
    """Normalize and enrich a batch with required fields for SQL upsert."""

    normalized = _normalized_payload(items, tipo)
    now = datetime.now(UTC)
    for item in normalized:
        item["criado_em"] = item.get("criado_em") or now
        item["atualizado_em"] = item.get("atualizado_em") or now
    return normalized


async def _ensure_database_schema() -> None:
    """Create the catalog table and supporting extension when needed."""

    table_name = _safe_table_name(str(Catalogo.__tablename__))
    unique_index_name = f"{table_name}_codigo_tipo_uq_idx"
    tipo_index_name = f"{table_name}_tipo_idx"
    grupo_index_name = f"{table_name}_codigo_grupo_idx"

    async with engine.begin() as connection:
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await connection.run_sync(Base.metadata.create_all)
        # Garante compatibilidade do upsert (ON CONFLICT codigo,tipo) com tabelas já existentes.
        await connection.execute(
            text(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {unique_index_name} "
                f"ON {table_name} (codigo, tipo)"
            )
        )
        await connection.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS {tipo_index_name} "
                f"ON {table_name} (tipo)"
            )
        )
        await connection.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS {grupo_index_name} "
                f"ON {table_name} (codigo_grupo)"
            )
        )


async def _download_source(
    downloader: CatmatDownloader,
    source: SourceConfig,
    download_dir: Path,
    logger: logging.Logger,
) -> tuple[Path, bool]:
    """Download the source file only when it changed."""

    download_dir.mkdir(parents=True, exist_ok=True)
    dest_path = download_dir / source.filename
    changed = await downloader.download_if_changed(source.url, dest_path)
    logger.info(
        "source_download_checked",
        extra={
            "event": "source_download_checked",
            "tipo": source.tipo,
            "downloaded": changed,
            "path": str(dest_path),
        },
    )
    return dest_path, changed


async def _parse_source(path: Path, tipo: str) -> list[dict[str, Any]]:
    """Parse and normalize a downloaded spreadsheet in a worker thread."""

    raw_items = await asyncio.to_thread(parse_xlsx, path, tipo)
    normalized = await asyncio.to_thread(normalize, raw_items)
    payload = _prepare_batch_for_upsert(normalized, tipo)
    # Libera referências intermediárias para reduzir pico de memória.
    del raw_items
    del normalized
    return payload


async def _upsert_items(
    session: AsyncSession,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Upsert items and return the rows actually inserted or updated."""

    if not items:
        return []

    updated_rows: list[dict[str, Any]] = []
    for chunk in _chunked(items, UPSERT_BATCH_SIZE):
        stmt = insert(Catalogo).values(list(chunk))
        excluded = stmt.excluded
        stmt = stmt.on_conflict_do_update(
            index_elements=[Catalogo.codigo, Catalogo.tipo],
            set_={
                "descricao": excluded.descricao,
                "tipo": excluded.tipo,
                "codigo_grupo": excluded.codigo_grupo,
                "nome_grupo": excluded.nome_grupo,
                "codigo_classe": excluded.codigo_classe,
                "nome_classe": excluded.nome_classe,
                "codigo_pdm": excluded.codigo_pdm,
                "nome_pdm": excluded.nome_pdm,
                "codigo_ncm": excluded.codigo_ncm,
                "status": excluded.status,
                "atualizado_em": func.now(),
            },
            where=or_(
                Catalogo.descricao.is_distinct_from(excluded.descricao),
                Catalogo.tipo.is_distinct_from(excluded.tipo),
                Catalogo.codigo_grupo.is_distinct_from(excluded.codigo_grupo),
                Catalogo.nome_grupo.is_distinct_from(excluded.nome_grupo),
                Catalogo.codigo_classe.is_distinct_from(excluded.codigo_classe),
                Catalogo.nome_classe.is_distinct_from(excluded.nome_classe),
                Catalogo.codigo_pdm.is_distinct_from(excluded.codigo_pdm),
                Catalogo.nome_pdm.is_distinct_from(excluded.nome_pdm),
                Catalogo.codigo_ncm.is_distinct_from(excluded.codigo_ncm),
                Catalogo.status.is_distinct_from(excluded.status),
            ),
        ).returning(
            Catalogo.codigo,
            Catalogo.descricao,
            Catalogo.tipo,
            Catalogo.codigo_grupo,
            Catalogo.nome_grupo,
            Catalogo.codigo_classe,
            Catalogo.nome_classe,
            Catalogo.codigo_pdm,
            Catalogo.nome_pdm,
            Catalogo.codigo_ncm,
            Catalogo.status,
            Catalogo.atualizado_em,
        )

        result = await session.execute(stmt)
        updated_rows.extend(dict(row) for row in result.mappings().all())
        await session.commit()

    return updated_rows


async def _load_catalog_rows(
    session: AsyncSession,
    codes: Sequence[str],
    tipo: str,
) -> list[dict[str, Any]]:
    """Load catalog rows for a specific type and code list."""

    if not codes:
        return []

    rows: list[dict[str, Any]] = []
    for chunk in _chunked(list(codes), DEFAULT_BATCH_SIZE):
        select_stmt = (
            select(
                Catalogo.codigo,
                Catalogo.descricao,
                Catalogo.tipo,
                Catalogo.codigo_grupo,
                Catalogo.nome_grupo,
                Catalogo.codigo_classe,
                Catalogo.nome_classe,
                Catalogo.codigo_pdm,
                Catalogo.nome_pdm,
                Catalogo.codigo_ncm,
                Catalogo.status,
                Catalogo.atualizado_em,
            )
            .where(Catalogo.codigo.in_(chunk), Catalogo.tipo == tipo)
            .order_by(Catalogo.codigo)
        )
        result = await session.execute(select_stmt)
        rows.extend(dict(row) for row in result.mappings().all())

    return rows


async def _bulk_index_documents(
    repository: CatalogoElasticRepository,
    documents: Sequence[dict[str, Any]],
    logger: logging.Logger,
) -> int:
    """Bulk index documents in chunks."""

    if not documents:
        return 0

    total = 0
    for chunk in _chunked(list(documents), DEFAULT_BATCH_SIZE):
        indexed = await repository.bulk_index(chunk)
        total += indexed
        logger.info(
            "bulk_index_chunk",
            extra={
                "event": "bulk_index_chunk",
                "chunk_size": len(chunk),
                "indexed": indexed,
            },
        )
    return total


async def _invalidate_cache(cache: CacheService, logger: logging.Logger) -> dict[str, int]:
    """Invalidate code and search caches using ticket and project namespaces."""

    patterns = (
        "codigo:*",
        "search:*",
        "catmat:catalogo:codigo:*",
        "catmat:catalogo:busca:*",
    )

    deleted: dict[str, int] = {}
    for pattern in patterns:
        deleted[pattern] = await cache.delete_pattern(pattern)

    logger.info(
        "cache_invalidated",
        extra={
            "event": "cache_invalidated",
            "patterns": deleted,
            "deleted_total": sum(deleted.values()),
        },
    )
    return deleted


async def _process_source(
    downloader: CatmatDownloader,
    repository: CatalogoElasticRepository,
    source: SourceConfig,
    download_dir: Path,
    logger: logging.Logger,
) -> SourceResult:
    """Run the full ingestion flow for one source."""

    started = perf_counter()
    result = SourceResult(tipo=source.tipo)

    try:
        path, changed = await _download_source(downloader, source, download_dir, logger)
        result.downloaded = changed
        result.download_path = str(path)

        if not changed:
            result.skipped = True
            result.elapsed_ms = int((perf_counter() - started) * 1000)
            logger.info(
                "source_skipped",
                extra={
                    "event": "source_skipped",
                    "tipo": source.tipo,
                    "path": str(path),
                    "elapsed_ms": result.elapsed_ms,
                },
            )
            return result

        upserted_rows: list[dict[str, Any]] = []
        removed_rows: list[dict[str, Any]] = []
        removed_count = 0

        if source.tipo == "CATMAT":
            codigos_novos: set[str] = set()
            async with AsyncSessionLocal() as session:
                postgres_repo = CatalogoPostgresRepository(session)
                existing_codes = set(await postgres_repo.list_codigos_por_tipo(source.tipo))

                async def on_batch(batch: list[dict[str, Any]]) -> int:
                    prepared_batch = _prepare_batch_for_upsert(batch, source.tipo)
                    codigos_novos.update(
                        str(item["codigo"]) for item in prepared_batch if item.get("codigo")
                    )
                    upserted_batch = await _upsert_items(session, prepared_batch)
                    upserted_rows.extend(upserted_batch)
                    return len(upserted_batch)

                result.parsed = await parse_catmat_pipeline(
                    path,
                    on_batch=on_batch,
                    batch_size=CATMAT_BATCH_SIZE,
                )
                if result.parsed == 0:
                    raise RuntimeError(f"No usable rows were parsed for {source.tipo}.")

                removed_codes = sorted(existing_codes - codigos_novos)
                removed_count = await postgres_repo.marcar_inativo(removed_codes, source.tipo)
                await session.commit()
                if removed_codes:
                    removed_rows = await _load_catalog_rows(session, removed_codes, source.tipo)
        else:
            parsed_items = await _parse_source(path, source.tipo)
            result.parsed = len(parsed_items)
            if not parsed_items:
                raise RuntimeError(f"No usable rows were parsed for {source.tipo}.")

            async with AsyncSessionLocal() as session:
                postgres_repo = CatalogoPostgresRepository(session)
                existing_codes = set(await postgres_repo.list_codigos_por_tipo(source.tipo))
                current_codes = {str(item["codigo"]) for item in parsed_items}
                removed_codes = sorted(existing_codes - current_codes)

                upserted_rows = await _upsert_items(session, parsed_items)
                removed_count = await postgres_repo.marcar_inativo(removed_codes, source.tipo)
                await session.commit()
                if removed_codes:
                    removed_rows = await _load_catalog_rows(session, removed_codes, source.tipo)

        index_payload = upserted_rows + removed_rows
        indexed_count = await _bulk_index_documents(repository, index_payload, logger)

        result.upserted = len(upserted_rows)
        result.removed = removed_count
        result.indexed = indexed_count
        result.elapsed_ms = int((perf_counter() - started) * 1000)

        logger.info(
            "source_processed",
            extra={
                "event": "source_processed",
                "tipo": source.tipo,
                "downloaded": changed,
                "parsed": result.parsed,
                "upserted": result.upserted,
                "removed": result.removed,
                "indexed": result.indexed,
                "elapsed_ms": result.elapsed_ms,
                "download_path": result.download_path,
            },
        )
        return result
    except Exception as exc:
        result.errors.append(str(exc))
        result.elapsed_ms = int((perf_counter() - started) * 1000)
        logger.exception(
            "source_failed",
            extra={
                "event": "source_failed",
                "tipo": source.tipo,
                "elapsed_ms": result.elapsed_ms,
                "download_path": result.download_path,
            },
        )
        raise


async def main() -> int:
    """Execute the CATMAT/CATSER ingestion pipeline."""

    configure_logging()
    settings = get_settings()
    logger = logging.getLogger(LOGGER_NAME)
    started = perf_counter()
    downloader = CatmatDownloader()
    repository = CatalogoElasticRepository()
    cache = CacheService()
    download_dir = Path(settings.ingestion_data_dir) / "downloads"

    sources = (
        SourceConfig(tipo="CATMAT", url=CATMAT_URL, filename="catmat.xlsx"),
        SourceConfig(tipo="CATSER", url=CATSER_URL, filename="catser.xlsx"),
    )

    logger.info(
        "ingestion_started",
        extra={
            "event": "ingestion_started",
            "log_level": settings.log_level.upper(),
            "table_name": Catalogo.__tablename__,
            "download_dir": str(download_dir),
            "sources": [source.tipo for source in sources],
        },
    )

    await _ensure_database_schema()
    await ensure_index_exists()

    # Processa em sequência para reduzir uso de memória (CATMAT é volumoso).
    results: list[SourceResult] = []
    for source in sources:
        results.append(await _process_source(downloader, repository, source, download_dir, logger))

    total_downloaded = sum(1 for result in results if result.downloaded)
    total_skipped = sum(1 for result in results if result.skipped)
    total_parsed = sum(result.parsed for result in results)
    total_upserted = sum(result.upserted for result in results)
    total_removed = sum(result.removed for result in results)
    total_indexed = sum(result.indexed for result in results)
    total_processed = total_parsed

    cache_deleted: dict[str, int] = {}
    if total_upserted or total_removed:
        cache_deleted = await _invalidate_cache(cache, logger)

    total_elapsed_ms = int((perf_counter() - started) * 1000)
    set_ingestion_records_processed(total_processed)
    record_ingestion_run("success", records_processed=total_processed)
    summary = {
        "event": "ingestion_summary",
        "elapsed_ms": total_elapsed_ms,
        "downloaded_sources": total_downloaded,
        "skipped_sources": total_skipped,
        "parsed_rows": total_parsed,
        "upserted_rows": total_upserted,
        "removed_rows": total_removed,
        "indexed_docs": total_indexed,
        "cache_deleted": cache_deleted,
        "sources": [
            {
                "tipo": result.tipo,
                "downloaded": result.downloaded,
                "skipped": result.skipped,
                "parsed": result.parsed,
                "upserted": result.upserted,
                "removed": result.removed,
                "indexed": result.indexed,
                "elapsed_ms": result.elapsed_ms,
                "path": result.download_path,
            }
            for result in results
        ],
    }
    logger.info("ingestion_summary", extra=summary)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception:
        record_ingestion_run("error")
        raise
