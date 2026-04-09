"""Elasticsearch repository for catalog search and index maintenance."""

from __future__ import annotations

from time import perf_counter
from typing import Any, Mapping, Sequence

try:  # pragma: no cover - optional dependency during local setup
    from elasticsearch.helpers import async_bulk
except Exception:  # pragma: no cover - keep the module importable without ES installed
    async_bulk = None  # type: ignore[assignment]

from app.elastic import ELASTICSEARCH_INDEX, es_client


CatalogoItem = dict[str, Any]


def _response_body(response: Any) -> Any:
    """Return the plain body from an Elasticsearch client response."""

    return getattr(response, "body", response)


def _total_hits(value: Any) -> int:
    """Extract the total hit count from an Elasticsearch search response."""

    if isinstance(value, dict):
        total = value.get("value", 0)
    else:
        total = value
    try:
        return int(total)
    except (TypeError, ValueError):
        return 0


def _highlight_text(hit: Mapping[str, Any]) -> str | None:
    """Return a single highlight string for ``descricao`` when available."""

    highlight = hit.get("highlight") or {}
    descricao = highlight.get("descricao")
    if not descricao:
        return None
    if isinstance(descricao, list):
        return " ".join(str(part) for part in descricao if part)
    return str(descricao)


def _is_not_found(exc: Exception) -> bool:
    """Best-effort check for Elasticsearch ``404`` style errors."""

    status = getattr(exc, "status_code", None)
    if status == 404:
        return True

    meta = getattr(exc, "meta", None)
    if getattr(meta, "status", None) == 404:
        return True

    return "404" in str(exc) or "not found" in str(exc).lower()


def _count_bulk_response_items(response: Any) -> int:
    """Count successful operations in a bulk API response."""

    body = _response_body(response)
    if not isinstance(body, dict):
        return 0

    items = body.get("items") or []
    success_count = 0
    for entry in items:
        if not isinstance(entry, dict):
            continue
        op_result = next(iter(entry.values()), None)
        if not isinstance(op_result, dict):
            continue
        status = op_result.get("status")
        result = op_result.get("result")
        if status in {200, 201} or result in {"created", "updated"}:
            success_count += 1
    return success_count


def _document_id(codigo: Any, tipo: Any) -> str:
    """Build the Elasticsearch document id used by this repository."""

    return f"{str(codigo)}_{str(tipo)}"


class CatalogoElasticRepository:
    """Repository responsible for catalog search and indexing in Elasticsearch."""

    def __init__(
        self,
        client: Any | None = None,
        index_name: str | None = None,
    ) -> None:
        """Create a repository bound to the configured Elasticsearch index.

        Args:
            client: Optional Elasticsearch client. Defaults to ``app.elastic.es_client``.
            index_name: Optional index name. Defaults to ``app.elastic.ELASTICSEARCH_INDEX``.
        """

        self._client = client or es_client
        self._index_name = index_name or ELASTICSEARCH_INDEX

    @property
    def client(self) -> Any:
        """Return the Elasticsearch client used by the repository."""

        if self._client is None:
            raise RuntimeError("Elasticsearch client is not available.")
        return self._client

    @property
    def index_name(self) -> str:
        """Return the Elasticsearch index name used by the repository."""

        return self._index_name

    async def search(
        self,
        q: str,
        tipo: str | None,
        page: int,
        limit: int,
    ) -> dict[str, Any]:
        """Search catalog items by description or code with fuzzy matching.

        The query always filters to active records and optionally filters by ``tipo``.

        Args:
            q: Free-text query.
            tipo: Optional catalog type filter, such as ``CATMAT`` or ``CATSER``.
            page: 1-based page number.
            limit: Number of items per page.

        Returns:
            A dictionary containing ``total``, ``items`` and ``query_time_ms``.
        """

        client = self.client
        page = max(int(page), 1)
        limit = max(int(limit), 1)
        offset = (page - 1) * limit

        must_clauses: list[dict[str, Any]] = [
            {
                "multi_match": {
                    "query": q,
                    "fields": [
                        "descricao^3",
                        "codigo^5",
                        "nome_grupo^1",
                        "nome_classe^1",
                        "nome_pdm^1",
                    ],
                    "fuzziness": "AUTO",
                    "type": "best_fields",
                }
            }
        ]

        filters: list[dict[str, Any]] = [{"term": {"status": "ativo"}}]
        if tipo:
            filters.append({"term": {"tipo": tipo}})

        started_at = perf_counter()
        response = await client.search(
            index=self.index_name,
            query={"bool": {"must": must_clauses, "filter": filters}},
            from_=offset,
            size=limit,
            track_total_hits=True,
            highlight={"fields": {"descricao": {}}},
        )
        body = _response_body(response)
        elapsed_ms = int((perf_counter() - started_at) * 1000)
        query_time_ms = int(body.get("took", elapsed_ms)) if isinstance(body, dict) else elapsed_ms
        hits_section = body.get("hits", {}) if isinstance(body, dict) else {}
        hits = hits_section.get("hits", []) if isinstance(hits_section, dict) else []

        items: list[CatalogoItem] = []
        for hit in hits:
            source = dict(hit.get("_source") or {})
            source["codigo"] = source.get("codigo", hit.get("_id"))
            source["score"] = hit.get("_score")
            source["id"] = hit.get("_id")
            source["descricao_highlight"] = _highlight_text(hit)
            source["highlight"] = hit.get("highlight") or {}
            items.append(source)

        return {
            "total": _total_hits((hits_section or {}).get("total", 0)),
            "items": items,
            "query_time_ms": query_time_ms,
        }

    async def search_with_max_score(
        self,
        q: str,
        tipo: str | None,
        page: int,
        limit: int,
    ) -> dict[str, Any]:
        """Search catalog items and include the maximum hit score in the response."""

        client = self.client
        page = max(int(page), 1)
        limit = max(int(limit), 1)
        offset = (page - 1) * limit

        must_clauses: list[dict[str, Any]] = [
            {
                "multi_match": {
                    "query": q,
                    "fields": [
                        "descricao^3",
                        "codigo^5",
                        "nome_grupo^1",
                        "nome_classe^1",
                        "nome_pdm^1",
                    ],
                    "fuzziness": "AUTO",
                    "type": "best_fields",
                }
            }
        ]

        filters: list[dict[str, Any]] = [{"term": {"status": "ativo"}}]
        if tipo:
            filters.append({"term": {"tipo": tipo}})

        started_at = perf_counter()
        response = await client.search(
            index=self.index_name,
            query={"bool": {"must": must_clauses, "filter": filters}},
            from_=offset,
            size=limit,
            track_total_hits=True,
            highlight={"fields": {"descricao": {}}},
        )
        body = _response_body(response)
        elapsed_ms = int((perf_counter() - started_at) * 1000)
        query_time_ms = int(body.get("took", elapsed_ms)) if isinstance(body, dict) else elapsed_ms
        hits_section = body.get("hits", {}) if isinstance(body, dict) else {}
        hits = hits_section.get("hits", []) if isinstance(hits_section, dict) else []

        items: list[CatalogoItem] = []
        for hit in hits:
            source = dict(hit.get("_source") or {})
            source["codigo"] = source.get("codigo", hit.get("_id"))
            source["score"] = hit.get("_score")
            source["id"] = hit.get("_id")
            source["descricao_highlight"] = _highlight_text(hit)
            source["highlight"] = hit.get("highlight") or {}
            items.append(source)

        return {
            "total": _total_hits((hits_section or {}).get("total", 0)),
            "max_score": hits_section.get("max_score") or 1.0,
            "items": items,
            "query_time_ms": query_time_ms,
        }

    async def bulk_index(self, items: Sequence[Mapping[str, Any]]) -> int:
        """Index multiple catalog items using the Elasticsearch bulk API.

        Args:
            items: Catalog documents to index. Each item must contain ``codigo``.

        Returns:
            The number of documents successfully indexed.
        """

        if not items:
            return 0

        client = self.client
        actions: list[dict[str, Any]] = []
        for item in items:
            document = dict(item)
            codigo = document.get("codigo") or document.get("_id")
            tipo = document.get("tipo")
            if codigo is None:
                raise ValueError("Each item must contain a 'codigo' value.")
            if tipo is None:
                raise ValueError("Each item must contain a 'tipo' value.")
            document["codigo"] = str(codigo)
            document["tipo"] = str(tipo)
            actions.append(
                {
                    "_op_type": "index",
                    "_index": self.index_name,
                    "_id": _document_id(codigo, tipo),
                    "_source": document,
                }
            )

        if async_bulk is not None:
            indexed_count, _errors = await async_bulk(
                client,
                actions,
                raise_on_error=False,
                raise_on_exception=True,
            )
            return int(indexed_count)

        if not hasattr(client, "bulk"):
            raise RuntimeError("Elasticsearch bulk helper is not available.")

        response = await client.bulk(operations=actions, refresh="wait_for")
        success_count = _count_bulk_response_items(response)
        if success_count:
            return success_count
        return len(actions)

    async def delete_by_id(self, codigo: str, tipo: str) -> bool:
        """Delete a catalog item by its composed ``codigo`` and ``tipo`` id.

        Args:
            codigo: Catalog code.
            tipo: Catalog type.

        Returns:
            ``True`` when a document was deleted, otherwise ``False``.
        """

        client = self.client
        try:
            response = await client.delete(
                index=self.index_name,
                id=_document_id(codigo, tipo),
                refresh="wait_for",
            )
        except Exception as exc:
            if _is_not_found(exc):
                return False
            raise

        body = _response_body(response)
        if isinstance(body, dict):
            return body.get("result") == "deleted"

        return True
