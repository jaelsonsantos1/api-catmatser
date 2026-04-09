"""Prometheus metrics and FastAPI instrumentation helpers."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

try:  # pragma: no cover - dependency is provided by the runtime image
    from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
except ImportError:  # pragma: no cover - keep the app importable in stripped-down environments
    CONTENT_TYPE_LATEST = "text/plain; version=0.0.4; charset=utf-8"

    class _NoOpTimer:
        def __enter__(self) -> "_NoOpTimer":
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

    class _NoOpMetric:
        def labels(self, *_args: Any, **_kwargs: Any) -> "_NoOpMetric":
            return self

        def inc(self, _amount: float = 1.0) -> None:
            return None

        def set(self, _value: float) -> None:
            return None

        def time(self) -> _NoOpTimer:
            return _NoOpTimer()

    def generate_latest() -> bytes:
        return b""

    def Counter(*_args: Any, **_kwargs: Any) -> _NoOpMetric:  # type: ignore[misc]
        return _NoOpMetric()

    def Gauge(*_args: Any, **_kwargs: Any) -> _NoOpMetric:  # type: ignore[misc]
        return _NoOpMetric()

    def Histogram(*_args: Any, **_kwargs: Any) -> _NoOpMetric:  # type: ignore[misc]
        return _NoOpMetric()

try:  # pragma: no cover - dependency is provided by the runtime image
    from prometheus_fastapi_instrumentator import Instrumentator
except ImportError:  # pragma: no cover - keep the app importable in stripped-down environments
    Instrumentator = None  # type: ignore[assignment]

from fastapi import FastAPI, Response

SEARCH_REQUESTS_TOTAL = Counter(
    "search_requests_total",
    "Total catalog search requests.",
    ("tipo",),
)
CACHE_HITS_TOTAL = Counter(
    "cache_hits_total",
    "Total cache hits.",
    ("tipo",),
)
CACHE_MISSES_TOTAL = Counter(
    "cache_misses_total",
    "Total cache misses.",
    ("tipo",),
)
INGESTION_RUNS_TOTAL = Counter(
    "ingestion_runs_total",
    "Total ingestion runs.",
    ("status",),
)
INGESTION_RECORDS_PROCESSED = Gauge(
    "ingestion_records_processed",
    "Records processed during the most recent ingestion run.",
)
SEARCH_LATENCY_SECONDS = Histogram(
    "search_latency_seconds",
    "Catalog search latency in seconds.",
    ("tipo",),
)


def normalize_metric_label(value: Any) -> str:
    """Normalize a Prometheus label value for this application."""

    label = "unknown" if value is None else str(value).strip().lower()
    label = "_".join(part for part in label.split() if part)
    return label or "unknown"


def resolve_cache_tipo_from_key(key: str, *, key_prefix: str) -> str:
    """Map a cache key to the metric label used for cache hit/miss counters."""

    normalized_prefix = f"{key_prefix}:" if key_prefix else ""
    if key.startswith(f"{normalized_prefix}search:") or key.startswith(f"{normalized_prefix}busca:"):
        return "descricao"
    if key.startswith(f"{normalized_prefix}codigo:"):
        return "codigo"
    return "unknown"


def record_search_request(tipo: str) -> None:
    """Increment the search request counter for a search type."""

    SEARCH_REQUESTS_TOTAL.labels(tipo=normalize_metric_label(tipo)).inc()


def observe_search_latency(tipo: str):
    """Return a timing context manager for search latency observations."""

    label = normalize_metric_label(tipo)
    metric = SEARCH_LATENCY_SECONDS.labels(tipo=label)
    return metric.time() if hasattr(metric, "time") else nullcontext()


def record_cache_hit(tipo: str) -> None:
    """Increment the cache hit counter for a cache lookup type."""

    CACHE_HITS_TOTAL.labels(tipo=normalize_metric_label(tipo)).inc()


def record_cache_miss(tipo: str) -> None:
    """Increment the cache miss counter for a cache lookup type."""

    CACHE_MISSES_TOTAL.labels(tipo=normalize_metric_label(tipo)).inc()


def record_ingestion_run(status: str, records_processed: int | None = None) -> None:
    """Increment ingestion counters and optionally update the processed gauge."""

    INGESTION_RUNS_TOTAL.labels(status=normalize_metric_label(status)).inc()
    if records_processed is not None:
        INGESTION_RECORDS_PROCESSED.set(int(records_processed))


def set_ingestion_records_processed(records_processed: int) -> None:
    """Set the ingestion progress gauge."""

    INGESTION_RECORDS_PROCESSED.set(int(records_processed))


def configure_metrics(app: FastAPI) -> None:
    """Attach Prometheus instrumentation and expose the `/metrics` endpoint."""

    if Instrumentator is None:

        @app.get("/metrics", include_in_schema=False)
        async def metrics() -> Response:
            return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

        return

    instrumentator = Instrumentator()
    instrumentator.instrument(app).expose(app, include_in_schema=False, endpoint="/metrics")


__all__ = [
    "CACHE_HITS_TOTAL",
    "CACHE_MISSES_TOTAL",
    "CONTENT_TYPE_LATEST",
    "INGESTION_RECORDS_PROCESSED",
    "INGESTION_RUNS_TOTAL",
    "SEARCH_LATENCY_SECONDS",
    "SEARCH_REQUESTS_TOTAL",
    "configure_metrics",
    "normalize_metric_label",
    "observe_search_latency",
    "record_cache_hit",
    "record_cache_miss",
    "record_ingestion_run",
    "record_search_request",
    "resolve_cache_tipo_from_key",
    "set_ingestion_records_processed",
]
