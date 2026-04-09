"""Normalização de registros da ingestão.

As funções deste módulo aplicam as regras de limpeza esperadas pelo catálogo
do governo e são idempotentes por construção.
"""

from __future__ import annotations

import math
import re
from typing import Any

import ftfy

__all__ = ["normalize"]

_WHITESPACE_RE = re.compile(r"\s+")
_EMPTY_MARKERS = {"", "-", "nan", "<na>", "none"}


def normalize(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normaliza os itens extraídos da planilha.

    Regras aplicadas:
    - remove a referência ao campo `unidade`
    - corrige encoding corrompido e converte `descricao`, `nome_grupo`,
      `nome_classe` e `nome_pdm` para uppercase
    - normaliza `codigo_grupo`, `codigo_classe`, `codigo_pdm` e `codigo_ncm`
      como strings limpas ou `None`
    - mantém a normalização de `codigo` e `status`

    Args:
        items: Lista de registros brutos ou parcialmente normalizados.

    Returns:
        Nova lista com os registros normalizados.
    """
    for index, item in enumerate(items):
        items[index] = _normalize_item(item)
    return items


def _normalize_item(item: dict[str, Any]) -> dict[str, Any]:
    """Aplica as regras de normalização em um único registro."""
    normalized = dict(item)

    normalized["codigo"] = _normalize_codigo(normalized.get("codigo"))
    normalized["descricao"] = _normalize_required_text_field(normalized.get("descricao"))
    normalized["nome_grupo"] = _normalize_optional_upper_text(normalized.get("nome_grupo"))
    normalized["nome_classe"] = _normalize_optional_upper_text(normalized.get("nome_classe"))
    normalized["nome_pdm"] = _normalize_optional_upper_text(normalized.get("nome_pdm"))
    normalized["codigo_grupo"] = _normalize_hierarchical_code(normalized.get("codigo_grupo"))
    normalized["codigo_classe"] = _normalize_hierarchical_code(normalized.get("codigo_classe"))
    normalized["codigo_pdm"] = _normalize_hierarchical_code(normalized.get("codigo_pdm"))
    normalized["codigo_ncm"] = _normalize_hierarchical_code(normalized.get("codigo_ncm"))
    normalized.pop("unidade", None)
    if "status" in normalized:
        normalized["status"] = _normalize_optional_text(normalized.get("status")) or "ativo"

    return normalized


def _normalize_codigo(value: Any) -> str:
    """Normaliza o código para string sem zeros à esquerda extras."""
    text = _normalize_text(value)
    if text is None:
        return ""
    text = "".join(text.split())
    if text == "":
        return text

    if text.isdigit():
        stripped = text.lstrip("0")
        return stripped or "0"

    return text


def _normalize_required_text_field(value: Any) -> str:
    """Normaliza textos obrigatórios com correção de encoding e uppercase."""
    text = _normalize_optional_text(value)
    if text is None:
        return ""
    return text.upper()


def _normalize_optional_upper_text(value: Any) -> str | None:
    """Normaliza textos opcionais com correção de encoding e uppercase."""
    text = _normalize_optional_text(value)
    if text is None:
        return None
    return text.upper()


def _normalize_optional_text(value: Any) -> str | None:
    """Normaliza textos opcionais preservando `None` quando vazio."""
    text = _normalize_text(value)
    if text is None:
        return None
    return text or None


def _normalize_hierarchical_code(value: Any) -> str | None:
    """Normaliza códigos hierárquicos para string limpa ou `None`."""
    text = _normalize_text(value)
    if text is None:
        return None

    text = text.lstrip("'").strip()
    if text.lower() in _EMPTY_MARKERS:
        return None

    return text


def _normalize_text(value: Any) -> str | None:
    """Converte valores em string estável para normalização."""
    if value is None:
        return None
    if isinstance(value, float):
        if math.isnan(value):
            return None
        if value.is_integer():
            value = int(value)

    text = ftfy.fix_text(str(value))
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text or None
