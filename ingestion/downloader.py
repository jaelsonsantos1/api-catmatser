"""Downloader assíncrono para as planilhas CATMAT e CATSER.

Este módulo encapsula a lógica de detecção de mudanças via `Last-Modified`
e evita re-download quando a versão remota ainda é a mesma da cópia local.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

CATMAT_URL = (
    "https://www.gov.br/compras/pt-br/acesso-a-informacao/consulta-detalhada/"
    "planilha-catmat-catser/catmat.xlsx/@@download/file"
)
"""URL pública da planilha CATMAT."""

CATSER_URL = (
    "https://www.gov.br/compras/pt-br/acesso-a-informacao/consulta-detalhada/"
    "planilha-catmat-catser/catser.xlsx/@@download/file"
)
"""URL pública da planilha CATSER."""

__all__ = ["CATMAT_URL", "CATSER_URL", "CatmatDownloader"]

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.gov.br/compras/",
}


@dataclass(frozen=True)
class _Meta:
    """Metadados persistidos ao lado do arquivo baixado."""

    last_modified: datetime | None

    def to_json(self) -> dict[str, Any]:
        """Serializa os metadados para JSON."""
        return {
            "last_modified": self.last_modified.isoformat() if self.last_modified else None,
        }

    @classmethod
    def from_json(cls, payload: dict[str, Any]) -> "_Meta":
        """Cria a estrutura de metadados a partir de JSON."""
        raw_last_modified = payload.get("last_modified")
        if not raw_last_modified:
            return cls(last_modified=None)

        parsed = datetime.fromisoformat(str(raw_last_modified))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return cls(last_modified=parsed.astimezone(UTC))


class CatmatDownloader:
    """Baixa planilhas CATMAT e CATSER somente quando o conteúdo mudou."""

    CATMAT_URL = CATMAT_URL
    CATSER_URL = CATSER_URL

    def __init__(self, timeout: float = 60.0) -> None:
        """Inicializa o downloader com timeout HTTP configurável.

        Args:
            timeout: Timeout total em segundos para cada requisição HTTP.
        """
        self._timeout = httpx.Timeout(timeout)
        self._headers = dict(DEFAULT_HEADERS)

    async def check_last_modified(self, url: str) -> datetime | None:
        """Consulta o cabeçalho `Last-Modified` da URL remota.

        Args:
            url: URL da planilha.

        Returns:
            `datetime` em UTC quando o servidor informar `Last-Modified`,
            ou `None` quando o cabeçalho não estiver presente.
        """
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=True) as client:
            response = await client.head(url, headers=self._headers)
            if response.status_code in {403, 405, 501}:
                # Alguns servidores bloqueiam HEAD. Tentamos GET parcial para
                # obter os headers sem depender do método HEAD.
                response = await client.get(
                    url,
                    headers={**self._headers, "Range": "bytes=0-0"},
                )
            response.raise_for_status()

        header = response.headers.get("Last-Modified")
        if not header:
            return None

        try:
            parsed = parsedate_to_datetime(header)
        except (TypeError, ValueError):
            return None
        if parsed is None:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    async def download_if_changed(self, url: str, dest_path: Path) -> bool:
        """Baixa a planilha apenas quando a versão remota foi alterada.

        O método compara o `Last-Modified` remoto com o valor armazenado no
        arquivo `*.meta.json` ao lado de `dest_path`. Quando não houver mudança,
        retorna `False` sem refazer o download.

        Args:
            url: URL da planilha.
            dest_path: Caminho do arquivo `.xlsx` de destino.

        Returns:
            `True` quando houve download de uma nova versão; `False` caso a
            cópia local já estivesse atualizada.
        """
        remote_last_modified = await self.check_last_modified(url)
        local_meta = self._read_meta(dest_path)

        if (
            remote_last_modified is not None
            and local_meta is not None
            and local_meta.last_modified is not None
            and self._is_same_instant(remote_last_modified, local_meta.last_modified)
            and dest_path.exists()
        ):
            return False

        dest_path.parent.mkdir(parents=True, exist_ok=True)

        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=True) as client:
            async with client.stream("GET", url, headers=self._headers) as response:
                response.raise_for_status()

                response_last_modified = self._parse_last_modified_header(
                    response.headers.get("Last-Modified")
                )

                tmp_path = self._make_temp_path(dest_path)
                try:
                    with tmp_path.open("wb") as file_handle:
                        async for chunk in response.aiter_bytes():
                            file_handle.write(chunk)
                    tmp_path.replace(dest_path)
                except Exception:
                    if tmp_path.exists():
                        tmp_path.unlink(missing_ok=True)
                    raise

        meta = _Meta(last_modified=response_last_modified or remote_last_modified)
        self._write_meta(dest_path, meta)
        return True

    def _meta_path(self, dest_path: Path) -> Path:
        """Retorna o caminho do arquivo `.meta.json` correspondente."""
        return dest_path.with_name(f"{dest_path.name}.meta.json")

    def _make_temp_path(self, dest_path: Path) -> Path:
        """Cria um caminho temporário no mesmo diretório do arquivo final."""
        with tempfile.NamedTemporaryFile(
            mode="wb",
            delete=False,
            dir=str(dest_path.parent),
            prefix=f".{dest_path.name}.",
            suffix=".tmp",
        ) as handle:
            temp_name = handle.name
        return Path(temp_name)

    def _read_meta(self, dest_path: Path) -> _Meta | None:
        """Lê os metadados persistidos ao lado do arquivo baixado."""
        meta_path = self._meta_path(dest_path)
        if not meta_path.exists():
            return None

        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return None

        if not isinstance(payload, dict):
            return None

        try:
            return _Meta.from_json(payload)
        except (TypeError, ValueError):
            return None

    def _write_meta(self, dest_path: Path, meta: _Meta) -> None:
        """Persiste os metadados `Last-Modified` ao lado do arquivo."""
        meta_path = self._meta_path(dest_path)
        serialized = json.dumps(meta.to_json(), ensure_ascii=False, indent=2) + "\n"
        tmp_meta_path = meta_path.with_name(f".{meta_path.name}.tmp")
        tmp_meta_path.write_text(serialized, encoding="utf-8")
        tmp_meta_path.replace(meta_path)

    def _parse_last_modified_header(self, header: str | None) -> datetime | None:
        """Converte o valor do cabeçalho `Last-Modified` para `datetime`."""
        if not header:
            return None

        try:
            parsed = parsedate_to_datetime(header)
        except (TypeError, ValueError):
            return None
        if parsed is None:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    def _is_same_instant(self, first: datetime, second: datetime) -> bool:
        """Compara instantes truncando a precisão para segundos."""
        first_normalized = first.astimezone(UTC).replace(microsecond=0)
        second_normalized = second.astimezone(UTC).replace(microsecond=0)
        return first_normalized == second_normalized
