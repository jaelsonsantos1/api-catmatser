"""Parser das planilhas CATMAT e CATSER.

Este módulo lê os XLSX reais das duas bases e extrai somente os campos do
schema de ingestão, respeitando a estrutura específica de cada aba.
"""

from __future__ import annotations

import csv
import gc
import logging
import os
import unicodedata
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Awaitable, Callable

import pandas as pd
from lxml import etree

from openpyxl import load_workbook

__all__ = [
    "parse_xlsx",
    "parse_catmat",
    "xlsx_stream_to_csv",
    "process_csv_chunks",
    "_normalize_chunk",
]

logger = logging.getLogger(__name__)

_CATMAT_SHEET_NAME = "Materiais"
_CATSER_SHEET_NAME = "Lista CATSER"
_XLSX_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_CATMAT_HEADERS = [
    "codigo_grupo",
    "nome_grupo",
    "codigo_classe",
    "nome_classe",
    "codigo_pdm",
    "nome_pdm",
    "codigo",
    "descricao",
    "codigo_ncm",
]

_CATMAT_COLUMNS = {
    "codigo_grupo": "Código do Grupo",
    "nome_grupo": "Nome do Grupo",
    "codigo_classe": "Código da Classe",
    "nome_classe": "Nome da Classe",
    "codigo_pdm": "Código do PDM",
    "nome_pdm": "Nome do PDM",
    "codigo": "Código do Item",
    "descricao": "Descrição do Item",
    "codigo_ncm": "Código NCM",
}

_CATSER_COLUMNS = {
    "codigo_grupo": 0,
    "nome_grupo": 2,
    "codigo_classe": 3,
    "nome_classe": 4,
    "codigo": 5,
    "descricao": 6,
    "status": 7,
}

_CATSER_HEADER_HINTS = {
    "codigo_grupo": ("grupo servico", "grupo serviço"),
    "codigo_classe": ("classe material",),
    "codigo": ("codigo material servico", "codigo material serviço"),
    "descricao": ("descricao", "descrição"),
    "status": ("sit atual mat serv",),
}


async def parse_catmat(
    xlsx_path: Path,
    on_batch: Callable[[list[dict[str, Any]]], Awaitable[int]],
    batch_size: int = 2000,
) -> int:
    """Executa o pipeline otimizado de ingestao do CATMAT.

    A fase 1 converte o XLSX em CSV temporario sem carregar a planilha inteira
    em memoria. A fase 2 processa o CSV em chunks e delega a persistencia para
    ``on_batch``.
    """
    if batch_size <= 0:
        raise ValueError("batch_size deve ser maior que zero")
    if not xlsx_path.exists():
        raise FileNotFoundError(f"Arquivo CATMAT nao encontrado: {xlsx_path}")

    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".csv", prefix="catmat_")
    os.close(tmp_fd)
    csv_path = Path(tmp_path)

    try:
        logger.info("CATMAT fase 1: convertendo XLSX em CSV temporario: %s", csv_path)
        written = xlsx_stream_to_csv(xlsx_path, csv_path)
        logger.info("CATMAT fase 1 concluida: %d linhas escritas", written)

        logger.info("CATMAT fase 2: processando CSV em batches de %d linhas", batch_size)
        total = await process_csv_chunks(csv_path, batch_size, on_batch)
        logger.info("CATMAT fase 2 concluida: %d registros processados", total)
        return total
    finally:
        csv_path.unlink(missing_ok=True)
        logger.debug("CSV temporario do CATMAT removido: %s", csv_path)


def xlsx_stream_to_csv(xlsx_path: Path, csv_path: Path) -> int:
    """Converte o CATMAT de XLSX para CSV usando iterparse sobre o XML interno."""
    if not xlsx_path.exists():
        raise FileNotFoundError(f"Arquivo CATMAT nao encontrado: {xlsx_path}")

    shared_strings: list[str] = []
    written = 0

    with zipfile.ZipFile(xlsx_path) as zf:
        try:
            if "xl/sharedStrings.xml" in zf.namelist():
                with zf.open("xl/sharedStrings.xml") as shared_file:
                    for _, elem in etree.iterparse(
                        shared_file,
                        events=("end",),
                        tag=f"{{{_XLSX_NS}}}si",
                    ):
                        shared_strings.append("".join(elem.itertext()).strip())
                        _clear_lxml_element(elem)

            with zf.open("xl/worksheets/sheet1.xml") as sheet_file, open(
                csv_path,
                "w",
                newline="",
                encoding="utf-8",
            ) as out:
                writer = csv.writer(out)
                writer.writerow(_CATMAT_HEADERS)

                for _, row_elem in etree.iterparse(
                    sheet_file,
                    events=("end",),
                    tag=f"{{{_XLSX_NS}}}row",
                ):
                    row_number = int(row_elem.get("r") or "0")
                    if row_number <= 2:
                        _clear_lxml_element(row_elem)
                        continue

                    current_row = [""] * len(_CATMAT_HEADERS)
                    for cell_elem in row_elem.findall(f"./{{{_XLSX_NS}}}c"):
                        cell_ref = cell_elem.get("r")
                        cell_index = _column_index_from_ref(cell_ref)
                        if cell_index is None or cell_index >= len(current_row):
                            continue

                        value = _read_xlsx_cell(cell_elem, shared_strings)
                        current_row[cell_index] = value.strip()

                    codigo = current_row[6].strip()
                    if codigo:
                        ncm_raw = current_row[8].strip()
                        current_row[8] = "" if ncm_raw in {"", "-"} else ncm_raw
                        writer.writerow(current_row)
                        written += 1

                    _clear_lxml_element(row_elem)
        finally:
            del shared_strings
            gc.collect()
    return written


async def process_csv_chunks(
    csv_path: Path,
    batch_size: int,
    on_batch: Callable[[list[dict[str, Any]]], Awaitable[int]],
) -> int:
    """Ler o CSV temporario em chunks e enviar cada lote ao callback."""
    total = 0
    for chunk in pd.read_csv(
        csv_path,
        dtype=str,
        keep_default_na=False,
        chunksize=batch_size,
    ):
        records = _normalize_chunk(chunk)
        await on_batch(records)
        total += len(records)
    return total


def _normalize_chunk(df: pd.DataFrame) -> list[dict[str, Any]]:
    """Normaliza um chunk do CSV intermediario no schema de ingestao."""
    frame = df.copy()

    for column in _CATMAT_HEADERS:
        if column not in frame.columns:
            frame[column] = ""

    for column in ("descricao", "nome_grupo", "nome_classe", "nome_pdm"):
        frame[column] = frame[column].fillna("").astype(str).str.strip().str.upper()
        frame.loc[frame[column] == "", column] = None

    for column in ("codigo_grupo", "codigo_classe", "codigo_pdm"):
        frame[column] = frame[column].fillna("").astype(str).str.strip().str.lstrip("'")
        frame.loc[frame[column] == "", column] = None

    frame["codigo"] = frame["codigo"].fillna("").astype(str).str.strip()
    frame.loc[frame["codigo"] == "", "codigo"] = None

    frame["descricao"] = frame["descricao"].fillna("").astype(str).str.strip().str.upper()
    frame.loc[frame["descricao"] == "", "descricao"] = None

    frame["codigo_ncm"] = frame["codigo_ncm"].fillna("").astype(str).str.strip()
    frame.loc[frame["codigo_ncm"].isin(["", "-"]), "codigo_ncm"] = None

    frame["tipo"] = "CATMAT"
    frame["status"] = "ativo"

    ordered_columns = [
        "codigo",
        "descricao",
        "tipo",
        "status",
        "codigo_grupo",
        "nome_grupo",
        "codigo_classe",
        "nome_classe",
        "codigo_pdm",
        "nome_pdm",
        "codigo_ncm",
    ]
    for column in ordered_columns:
        if column not in frame.columns:
            frame[column] = None

    records = frame[ordered_columns].to_dict("records")
    optional_fields = {
        "codigo_grupo",
        "nome_grupo",
        "codigo_classe",
        "nome_classe",
        "codigo_pdm",
        "nome_pdm",
        "codigo_ncm",
    }
    for record in records:
        for key, value in list(record.items()):
            if pd.isna(value):
                record[key] = None
                continue
            if key in optional_fields and isinstance(value, str) and value.strip().lower() in {"", "nan", "-", "<na>", "none"}:
                record[key] = None
    return records


def parse_xlsx(path: Path, tipo: str) -> list[dict[str, Any]]:
    """Extrai registros de um arquivo XLSX.

    Args:
        path: Caminho do arquivo `.xlsx`.
        tipo: Tipo do catálogo de origem, por exemplo `CATMAT` ou `CATSER`.

    Returns:
        Lista de dicts com as chaves:
        `codigo`, `descricao`, `tipo`, `status`, `codigo_grupo`, `nome_grupo`,
        `codigo_classe`, `nome_classe`, `codigo_pdm`, `nome_pdm`,
        `codigo_ncm`.
    """
    tipo_normalizado = str(tipo).strip().upper()
    workbook = load_workbook(filename=path, read_only=True, data_only=True)
    try:
        if tipo_normalizado == "CATMAT":
            worksheet = _get_worksheet(workbook, _CATMAT_SHEET_NAME)
            return _parse_catmat_worksheet(worksheet, tipo_normalizado) if worksheet else []
        if tipo_normalizado == "CATSER":
            worksheet = _get_worksheet(workbook, _CATSER_SHEET_NAME)
            return _parse_catser_worksheet(worksheet, tipo_normalizado) if worksheet else []
        return []
    finally:
        workbook.close()


def _get_worksheet(workbook: Any, sheet_name: str) -> Any | None:
    """Retorna a worksheet pedida, aceitando comparação case-insensitive."""
    for worksheet in workbook.worksheets:
        if str(worksheet.title).strip().casefold() == sheet_name.casefold():
            return worksheet
    return None


def _parse_catmat_worksheet(worksheet: Any, tipo: str) -> list[dict[str, Any]]:
    """Lê a aba `Materiais` do CATMAT.

    A linha 1 contém metadado de extração e é ignorada. A linha 2 contém o
    cabeçalho real.
    """
    rows = worksheet.iter_rows(values_only=True)
    try:
        next(rows)  # metadata da linha 1
        header_row = next(rows)
    except StopIteration:
        return []

    header_map = _build_header_map(header_row, _CATMAT_COLUMNS)
    if not header_map:
        return []

    items: list[dict[str, Any]] = []
    for row in rows:
        item = _build_catmat_item(row, header_map, tipo)
        if item is not None:
            items.append(item)
    return items


def _parse_catser_worksheet(worksheet: Any, tipo: str) -> list[dict[str, Any]]:
    """Lê a aba `Lista CATSER`.

    A linha 1 é o título, a linha 2 é metadado de extração e a linha 3 é o
    cabeçalho real.
    """
    rows = worksheet.iter_rows(values_only=True)
    try:
        next(rows)  # título da linha 1
        next(rows)  # metadado da linha 2
        header_row = next(rows)
    except StopIteration:
        return []

    header_map = _build_header_map(header_row, _CATSER_HEADER_HINTS)
    if not header_map:
        header_map = {}

    items: list[dict[str, Any]] = []
    for row in rows:
        item = _build_catser_item(row, header_map, tipo)
        if item is not None:
            items.append(item)
    return items


def _build_catmat_item(
    row: tuple[Any, ...],
    header_map: dict[str, int],
    tipo: str,
) -> dict[str, Any] | None:
    """Converte uma linha de CATMAT no schema de ingestão."""
    codigo = _clean_text(_cell_value(row, header_map.get("codigo")))
    descricao = _clean_text(_cell_value(row, header_map.get("descricao")))
    if not codigo or not descricao:
        return None

    codigo_ncm = _normalize_ncm(_cell_value(row, header_map.get("codigo_ncm")))

    return {
        "codigo": codigo,
        "descricao": descricao,
        "tipo": tipo,
        "status": "ativo",
        "codigo_grupo": _clean_text(_cell_value(row, header_map.get("codigo_grupo"))),
        "nome_grupo": _clean_text(_cell_value(row, header_map.get("nome_grupo"))),
        "codigo_classe": _clean_text(_cell_value(row, header_map.get("codigo_classe"))),
        "nome_classe": _clean_text(_cell_value(row, header_map.get("nome_classe"))),
        "codigo_pdm": _clean_text(_cell_value(row, header_map.get("codigo_pdm"))),
        "nome_pdm": _clean_text(_cell_value(row, header_map.get("nome_pdm"))),
        "codigo_ncm": codigo_ncm,
    }


def _build_catser_item(
    row: tuple[Any, ...],
    header_map: dict[str, int],
    tipo: str,
) -> dict[str, Any] | None:
    """Converte uma linha de CATSER no schema de ingestão."""
    codigo_index = header_map.get("codigo", _CATSER_COLUMNS["codigo"])
    descricao_index = header_map.get("descricao", _CATSER_COLUMNS["descricao"])
    status_index = header_map.get("status", _CATSER_COLUMNS["status"])

    codigo = _clean_text(_cell_value(row, codigo_index))
    descricao = _clean_text(_cell_value(row, descricao_index))
    if not codigo or not descricao:
        return None

    return {
        "codigo": codigo,
        "descricao": descricao,
        "tipo": tipo,
        "status": _normalize_status(_cell_value(row, status_index)),
        "codigo_grupo": _clean_apostrophe(_cell_value(row, header_map.get("codigo_grupo", _CATSER_COLUMNS["codigo_grupo"]))),
        "nome_grupo": _clean_text(_cell_value(row, header_map.get("nome_grupo", _CATSER_COLUMNS["nome_grupo"]))),
        "codigo_classe": _clean_apostrophe(_cell_value(row, header_map.get("codigo_classe", _CATSER_COLUMNS["codigo_classe"]))),
        "nome_classe": _clean_text(_cell_value(row, header_map.get("nome_classe", _CATSER_COLUMNS["nome_classe"]))),
        "codigo_pdm": None,
        "nome_pdm": None,
        "codigo_ncm": None,
    }


def _build_header_map(
    row: tuple[Any, ...],
    expected: dict[str, str] | dict[str, tuple[str, ...]],
) -> dict[str, int]:
    """Resolve os índices de colunas a partir do cabeçalho real."""
    header_map: dict[str, int] = {}
    normalized_row = [_fold_text(cell) for cell in row]

    if all(isinstance(value, str) for value in expected.values()):
        for field, label in expected.items():
            label_normalized = _fold_text(label)
            for index, cell_text in enumerate(normalized_row):
                if cell_text == label_normalized:
                    header_map[field] = index
                    break
        return header_map

    for field, hints in expected.items():
        if field not in _CATSER_COLUMNS:
            continue
        for index, cell_text in enumerate(normalized_row):
            if not cell_text:
                continue
            if _matches_any(cell_text, hints):
                header_map[field] = index
                break
    return header_map


def _cell_value(row: tuple[Any, ...], index: int | None) -> Any:
    """Retorna o valor da célula ou `None` quando a coluna não existir."""
    if index is None or index >= len(row):
        return None
    return row[index]


def _clean_text(value: Any) -> str | None:
    """Normaliza valores textuais para `str` preservando zeros à esquerda."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, bool):
        return str(value).strip()
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value).strip()
    text = str(value).strip()
    return text or None


def _clean_apostrophe(value: Any) -> str | None:
    """Remove o apóstrofo inicial usado como marca textual no CATSER."""
    text = _clean_text(value)
    if text is None:
        return None
    return text.lstrip("'").strip() or None


def _normalize_status(value: Any) -> str:
    """Normaliza o status do CATSER para minúsculas."""
    text = _clean_text(value)
    if text is None:
        return "ativo"
    return text.lower()


def _normalize_ncm(value: Any) -> str | None:
    """Normaliza o NCM, convertendo vazio e hífen para `None`."""
    text = _clean_text(value)
    if text is None or text == "-":
        return None
    return text


def _fold_text(value: Any) -> str:
    """Normaliza texto para comparação de cabeçalhos."""
    text = _clean_text(value)
    if text is None:
        return ""
    normalized = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _matches_any(text: str, hints: tuple[str, ...]) -> bool:
    """Verifica se o texto contém algum dos termos esperados."""
    return any(_fold_text(hint) in text for hint in hints)


def _column_index_from_ref(reference: str | None) -> int | None:
    """Converte a referencia da celula no indice 0-based da coluna."""
    if not reference:
        return None

    index = 0
    has_letter = False
    for char in reference:
        if not char.isalpha():
            break
        has_letter = True
        index = index * 26 + (ord(char.upper()) - ord("A") + 1)

    if not has_letter:
        return None
    return index - 1


def _read_xlsx_cell(cell_elem: Any, shared_strings: list[str]) -> str:
    """Lê o valor textual de uma celula do XLSX."""
    cell_type = cell_elem.get("t")

    if cell_type == "s":
        value = cell_elem.findtext(f"{{{_XLSX_NS}}}v") or ""
        if value:
            try:
                return shared_strings[int(value)]
            except (ValueError, IndexError):
                return ""
        return ""

    if cell_type == "inlineStr":
        return "".join(cell_elem.itertext()).strip()

    return (cell_elem.findtext(f"{{{_XLSX_NS}}}v") or "").strip()


def _clear_lxml_element(elem: Any) -> None:
    """Libera o elemento e os irmaos anteriores para manter o uso de memoria baixo."""
    elem.clear()
    parent = elem.getparent()
    if parent is None:
        return
    while elem.getprevious() is not None:
        del parent[0]
