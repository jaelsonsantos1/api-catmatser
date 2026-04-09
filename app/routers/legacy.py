"""Legacy compatibility router for the old Flask-style `/search` endpoint."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.routers.catalogo import _get_service
from app.schemas.catalogo import LegacyResultItem, LegacySearchRequest, LegacySearchResponse
from app.services.catalogo_service import CatalogoService

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Legacy - compatibilidade v1"])
legacy_router = router


def _is_codigo_query(query: str) -> bool:
    """Return True when query should be treated as code-prefix search."""

    return bool(re.fullmatch(r"\d{4,}", query.strip()))


def _normalize_es_score(raw_score: Any, max_score: Any) -> float:
    """Normalize Elasticsearch raw score to a 0-100 scale."""

    try:
        raw = float(raw_score)
    except (TypeError, ValueError):
        raw = 0.0

    try:
        max_value = float(max_score)
    except (TypeError, ValueError):
        max_value = 0.0

    if max_value <= 0:
        return 0.0

    return round((raw / max_value) * 100, 2)


def _score_prefix(codigo: str, prefix: str) -> float:
    """Heuristic score for legacy prefix search responses."""

    codigo = str(codigo).strip()
    prefix = str(prefix).strip()
    if codigo == prefix:
        return 100.0
    return round(max(90.0 - (len(codigo) - len(prefix)) * 2, 50.0), 2)


def _mapping(item: Any) -> Mapping[str, Any]:
    if isinstance(item, Mapping):
        return item
    if hasattr(item, "model_dump"):
        dumped = item.model_dump()
        if isinstance(dumped, Mapping):
            return dumped
    if hasattr(item, "__dict__"):
        raw = vars(item)
        if isinstance(raw, Mapping):
            return raw
    return {}


@router.post(
    "/search",
    response_model=LegacySearchResponse,
    summary="[Legacy] Busca CATMAT/CATSER - compatível com API anterior",
    description=(
        "Endpoint de compatibilidade com a API Flask anterior. "
        "Aceita POST com body JSON {query: string} e retorna {data: [...]} "
        "com os campos codigo, descricao_original e score (0-100)."
    ),
)
async def legacy_search(
    body: LegacySearchRequest,
    service: CatalogoService = Depends(_get_service),
) -> JSONResponse:
    """Compatibility endpoint that preserves legacy request/response contract."""

    query = body.query

    try:
        if _is_codigo_query(query):
            prefix_items = await service.buscar_por_prefixo_codigo(query, limit=10)
            results = [
                LegacyResultItem(
                    codigo=str(item.get("codigo", "")),
                    descricao_original=str(item.get("descricao", "")),
                    score=_score_prefix(str(item.get("codigo", "")), query),
                )
                for item in prefix_items[:10]
            ]
        else:
            response = await service.buscar_por_descricao_legacy(query, limit=10)
            max_score = response.get("max_score", 0.0)
            results: list[LegacyResultItem] = []
            for item in response.get("items", [])[:10]:
                source = _mapping(item)
                raw_score = source.get("score", source.get("_score", 0.0))
                results.append(
                    LegacyResultItem(
                        codigo=str(source.get("codigo", "")),
                        descricao_original=str(source.get("descricao", "")),
                        score=_normalize_es_score(raw_score, max_score),
                    )
                )

        payload = LegacySearchResponse(data=results)
        return JSONResponse(status_code=200, content=payload.model_dump(mode="json"))
    except Exception as exc:
        logger.exception("Erro no endpoint legacy /search")
        return JSONResponse(
            status_code=500,
            content={"error": f"Erro ao processar similaridade: {exc}"},
        )


__all__ = ["legacy_router", "router"]
