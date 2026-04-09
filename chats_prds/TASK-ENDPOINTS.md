# TASK_COMPATIBILIDADE_ENDPOINTS.md

> **Contexto para o agente**: A nova API (FastAPI + PostgreSQL + Elasticsearch) precisa
> ser compatível com os consumers da API antiga (Flask + SBERT + TinyDB) sem que eles
> precisem alterar uma linha de código. Esta task descreve exatamente o que implementar
> para garantir compatibilidade total de contrato.

---

## Mapeamento completo: API antiga → API nova

### Contrato da API antiga (o que os consumers esperam)

| Propriedade | Valor |
|---|---|
| Método | `POST` |
| Rota | `/search` |
| Porta | `5001` |
| Content-Type | `application/json` |
| Body | `{"query": "string"}` |

**Request:**
```json
{ "query": "peças de armamento" }
```

**Response de sucesso (200):**
```json
{
  "data": [
    {
      "codigo": "446820",
      "descricao_original": "PEÇAS / ACESSÓRIOS DE ARMAMENTO LEVE",
      "score": 95.53
    }
  ]
}
```

**Response de erro — query vazia (400):**
```json
{ "error": "Query vazia" }
```

**Response de erro interno (500):**
```json
{ "error": "Erro ao processar similaridade: <detalhes>" }
```

**Comportamento interno da API antiga:**
- Query numérica com >= 4 dígitos → busca por **prefixo de código**
- Query textual → busca por **similaridade semântica (SBERT)**
- Sempre retorna **top 10** resultados
- Score em escala **0–100** (float, 2 casas decimais)
- `descricao_original` é o nome do campo no response — **não `descricao`**

---

## Diferenças a resolver

| Ponto | API antiga | API nova (atual) | Ação necessária |
|---|---|---|---|
| Método HTTP | `POST` | `GET` | Adicionar `POST /search` |
| Rota | `/search` | `/api/v1/items` | Adicionar rota legacy `/search` |
| Porta | `5001` | `8000` | Configurável via env (não mudar código) |
| Body input | `{"query": "..."}` | query param `?q=` | Ler `query` do body JSON no endpoint legacy |
| Campo response | `descricao_original` | `descricao` | Renomear no response legacy |
| Wrapper response | `{"data": [...]}` | lista direta | Envolver em `{"data": [...]}` |
| Qtd resultados | sempre 10 | configurável | Fixar `limit=10` no endpoint legacy |
| Score | 0–100 float | 0–1 float do ES | Multiplicar por 100 e arredondar 2 casas |
| Erro query vazia | `400 {"error": "Query vazia"}` | `422 Pydantic` | Tratar manualmente e retornar 400 |
| Erro interno | `500 {"error": "Erro ao processar..."}` | `503/504 HTTPException` | Mapear para 500 com formato legado |
| Query numérica >= 4 dígitos | busca prefixo de código | busca normal ES | Implementar roteamento por tipo de query |

---

## O que implementar

### 1. Schema de entrada do endpoint legacy

```python
# app/schemas/catalogo.py — adicionar

class LegacySearchRequest(BaseModel):
    query: str

    @field_validator("query")
    @classmethod
    def query_nao_vazia(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Query vazia")
        return v.strip()


class LegacyResultItem(BaseModel):
    codigo: str
    descricao_original: str   # campo renomeado — obrigatório para compatibilidade
    score: float              # escala 0–100, 2 casas decimais


class LegacySearchResponse(BaseModel):
    data: list[LegacyResultItem]
```

---

### 2. Lógica de roteamento por tipo de query

A API antiga distingue dois comportamentos:

```
query numérica >= 4 dígitos  →  busca por prefixo de código
query textual                 →  busca por descrição (ES full-text)
```

Implementar função de detecção no service layer:

```python
import re

def _is_codigo_query(query: str) -> bool:
    """
    Retorna True se a query deve ser tratada como busca por código.
    Critério da API antiga: string numérica com 4 ou mais dígitos.
    Exemplos:
      "4468"     → True   (código numérico)
      "446820"   → True   (código completo)
      "papel"    → False  (texto)
      "123"      → False  (menos de 4 dígitos)
      "A4"       → False  (alfanumérico com letra)
    """
    return bool(re.fullmatch(r"\d{4,}", query.strip()))
```

---

### 3. Busca por prefixo de código (comportamento legacy para queries numéricas)

Quando a query for numérica >= 4 dígitos, o endpoint legacy deve buscar no
**PostgreSQL** por prefixo de código e **não** no Elasticsearch:

```python
# app/repositories/postgres_repo.py — adicionar método

async def search_by_codigo_prefix(
    prefix: str,
    limit: int = 10,
) -> list[Catalogo]:
    """
    Busca registros cujo codigo começa com o prefixo informado.
    Replica o comportamento de busca por prefixo da API antiga.
    """
    stmt = (
        select(Catalogo)
        .where(Catalogo.codigo.like(f"{prefix}%"))
        .where(Catalogo.status == "ativo")
        .order_by(Catalogo.codigo.asc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())
```

Score para resultados de prefixo: itens com código que começa exatamente igual
à query recebem score `100.0`, demais recebem `90.0` (a API antiga não retorna
score real para busca por código, mas os consumers esperam um número).

```python
def _score_prefix(codigo: str, prefix: str) -> float:
    if codigo == prefix:
        return 100.0
    return round(90.0 - (len(codigo) - len(prefix)) * 2, 2)
    # quanto mais longe do prefixo exato, menor o score
    # ex: prefix="4468", codigo="446820" → 90.0 - 2*2 = 86.0
```

---

### 4. Conversão de score ES para escala 0–100

O Elasticsearch retorna `_score` em escala variável (não normalizada 0–1).
Para normalizar para 0–100 compatível com a API antiga:

```python
def _normalize_es_score(raw_score: float, max_score: float) -> float:
    """
    Normaliza o score do ES para escala 0-100.
    max_score vem de response["hits"]["max_score"].
    """
    if not max_score or max_score == 0:
        return 0.0
    normalized = (raw_score / max_score) * 100
    return round(normalized, 2)
```

O `max_score` deve ser extraído da resposta do ES e passado junto com os hits
no `CatalogoElasticRepository.search()`.

---

### 5. Endpoint legacy — `POST /search`

Criar o arquivo `app/routers/legacy.py`:

```python
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from app.schemas.catalogo import LegacySearchRequest, LegacyResultItem, LegacySearchResponse
from app.services.catalogo_service import CatalogoService
import re, logging

router = APIRouter(tags=["Legacy — compatibilidade v1"])
logger = logging.getLogger(__name__)


def _is_codigo_query(query: str) -> bool:
    return bool(re.fullmatch(r"\d{4,}", query.strip()))


def _normalize_es_score(raw: float, max_score: float) -> float:
    if not max_score:
        return 0.0
    return round((raw / max_score) * 100, 2)


@router.post(
    "/search",
    response_model=LegacySearchResponse,
    summary="[Legacy] Busca CATMAT/CATSER — compatível com API anterior",
    description=(
        "Endpoint de compatibilidade com a API Flask+SBERT anterior. "
        "Aceita POST com body JSON {query: string} e retorna {data: [...]} "
        "com os campos codigo, descricao_original e score (0-100). "
        "Queries numéricas >= 4 dígitos são tratadas como busca por prefixo de código. "
        "Queries textuais usam busca full-text no Elasticsearch."
    ),
)
async def legacy_search(
    body: LegacySearchRequest,
    service: CatalogoService = Depends(),
) -> JSONResponse:
    query = body.query.strip()

    try:
        if _is_codigo_query(query):
            # --- Busca por prefixo de código (replica comportamento da API antiga) ---
            items = await service.buscar_por_prefixo_codigo(query, limit=10)
            results = [
                LegacyResultItem(
                    codigo=item.codigo,
                    descricao_original=item.descricao,
                    score=_score_prefix(item.codigo, query),
                )
                for item in items
            ]
        else:
            # --- Busca full-text no Elasticsearch ---
            response = await service.buscar_por_descricao_legacy(query, limit=10)
            max_score = response.get("max_score", 1.0)
            results = [
                LegacyResultItem(
                    codigo=item["codigo"],
                    descricao_original=item["descricao"],
                    score=_normalize_es_score(item.get("_score", 0), max_score),
                )
                for item in response["items"]
            ]

        return JSONResponse(
            status_code=200,
            content={"data": [r.model_dump() for r in results]},
        )

    except Exception as exc:
        logger.exception("Erro no endpoint legacy /search")
        return JSONResponse(
            status_code=500,
            content={"error": f"Erro ao processar similaridade: {exc}"},
        )


def _score_prefix(codigo: str, prefix: str) -> float:
    if codigo == prefix:
        return 100.0
    return round(max(90.0 - (len(codigo) - len(prefix)) * 2, 50.0), 2)
```

**Tratamento de erro de validação (query vazia → 400, não 422):**

```python
# Adicionar no router OU em exception handler global no main.py
from fastapi.exceptions import RequestValidationError

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    # Apenas para o endpoint /search (legacy), retornar 400 no formato antigo
    if request.url.path == "/search":
        return JSONResponse(
            status_code=400,
            content={"error": "Query vazia"},
        )
    # Para os demais endpoints, manter comportamento padrão do FastAPI
    return await request_validation_exception_handler(request, exc)
```

---

### 6. Método adicional no service layer

Adicionar em `app/services/catalogo_service.py`:

```python
async def buscar_por_prefixo_codigo(self, prefix: str, limit: int = 10) -> list:
    """Busca por prefixo de código — usado pelo endpoint legacy."""
    cache_key = f"prefix:{prefix}:{limit}"
    cached = await self.cache.get(cache_key)
    if cached:
        return cached

    items = await self.postgres_repo.search_by_codigo_prefix(prefix, limit)
    await self.cache.set(cache_key, items, ttl_seconds=600)
    return items


async def buscar_por_descricao_legacy(self, query: str, limit: int = 10) -> dict:
    """
    Busca full-text — usada pelo endpoint legacy.
    Retorna dict com 'items' e 'max_score' para normalização do score.
    """
    cache_key = f"legacy:{hashlib.md5(query.encode()).hexdigest()}"
    cached = await self.cache.get(cache_key)
    if cached:
        return cached

    result = await self.elastic_repo.search_with_max_score(query, tipo=None, page=1, limit=limit)
    await self.cache.set(cache_key, result, ttl_seconds=600)
    return result
```

---

### 7. Método adicional no Elasticsearch repository

Adicionar em `app/repositories/elastic_repo.py`:

```python
async def search_with_max_score(
    self,
    q: str,
    tipo: str | None,
    page: int,
    limit: int,
) -> dict:
    """
    Igual ao search() existente, mas retorna também max_score
    para que o endpoint legacy possa normalizar os scores para 0-100.
    """
    # ... mesma query do search() atual ...
    response = await self.client.search(index=self.index, body=body)

    max_score = response["hits"].get("max_score") or 1.0
    items = [
        {
            **hit["_source"],
            "_score": hit["_score"],
            "highlight": hit.get("highlight", {}).get("descricao", []),
        }
        for hit in response["hits"]["hits"]
    ]
    return {
        "total": response["hits"]["total"]["value"],
        "max_score": max_score,
        "items": items,
        "query_time_ms": response.get("took", 0),
    }
```

---

### 8. Registrar o router legacy no `app/main.py`

```python
from app.routers import catalogo, legacy

# Router novo (versionado)
app.include_router(catalogo.router, prefix="/api/v1")

# Router legacy (sem prefixo — mantém /search na raiz)
app.include_router(legacy.router)
```

---

### 9. Porta: configuração via env

A API antiga roda na porta `5001`. A nova usa `8000` por padrão.

Para facilitar a migração dos consumers sem alterar hosts/portas, adicionar
variável ao `.env.example`:

```bash
# Porta da API (padrão 8000; usar 5001 para substituição drop-in da API antiga)
API_PORT=8000
```

Nos consumers, basta atualizar apenas a porta no host de destino se necessário.
O endpoint `/search` na raiz garante que a URL completa seja idêntica à antiga.

---

## Resumo dos arquivos a criar/modificar

| Arquivo | Ação | O que muda |
|---|---|---|
| `app/routers/legacy.py` | **Criar** | Endpoint `POST /search` com response no formato antigo |
| `app/schemas/catalogo.py` | **Modificar** | Adicionar `LegacySearchRequest`, `LegacyResultItem`, `LegacySearchResponse` |
| `app/services/catalogo_service.py` | **Modificar** | Adicionar `buscar_por_prefixo_codigo()` e `buscar_por_descricao_legacy()` |
| `app/repositories/postgres_repo.py` | **Modificar** | Adicionar `search_by_codigo_prefix()` |
| `app/repositories/elastic_repo.py` | **Modificar** | Adicionar `search_with_max_score()` |
| `app/main.py` | **Modificar** | Registrar `legacy.router` sem prefixo + exception handler para `/search` |
| `.env.example` | **Modificar** | Documentar `API_PORT` |

---

## Critérios de aceite

### Compatibilidade exata com API antiga

```bash
# Deve funcionar identicamente à chamada que os consumers já fazem hoje

# 1. Busca textual — retorna {"data": [...]} com descricao_original e score 0-100
curl -X POST http://localhost:8000/search \
  -H "Content-Type: application/json" \
  -d '{"query": "peças de armamento"}'
# Esperado: 200 {"data": [{"codigo": "...", "descricao_original": "...", "score": 95.53}]}

# 2. Busca por código numérico >= 4 dígitos — prefixo
curl -X POST http://localhost:8000/search \
  -H "Content-Type: application/json" \
  -d '{"query": "4468"}'
# Esperado: 200 {"data": [{"codigo": "446820", ...}, ...]}

# 3. Query vazia — 400 no formato antigo (não 422)
curl -X POST http://localhost:8000/search \
  -H "Content-Type: application/json" \
  -d '{"query": ""}'
# Esperado: 400 {"error": "Query vazia"}

# 4. Campo descricao_original presente (não "descricao")
# Esperado: cada item do data[] tem "descricao_original", nunca "descricao"

# 5. Score entre 0 e 100 (não 0 a 1)
# Esperado: score como 95.53, não 0.9553
```

### Não quebrar os novos endpoints

```bash
# Endpoints novos continuam funcionando normalmente
curl "http://localhost:8000/api/v1/items?q=papel&tipo=CATMAT"
curl "http://localhost:8000/api/v1/items/446820?tipo=CATMAT"
curl "http://localhost:8000/health"
```

### Testes a adicionar em `tests/integration/test_legacy_endpoint.py`

```python
async def test_legacy_post_search_textual():
    r = await client.post("/search", json={"query": "peças de armamento"})
    assert r.status_code == 200
    body = r.json()
    assert "data" in body
    assert len(body["data"]) <= 10
    assert "descricao_original" in body["data"][0]
    assert "descricao" not in body["data"][0]       # campo renomeado
    assert 0 <= body["data"][0]["score"] <= 100      # escala correta

async def test_legacy_post_search_codigo_numerico():
    r = await client.post("/search", json={"query": "4468"})
    assert r.status_code == 200
    body = r.json()
    assert all(item["codigo"].startswith("4468") for item in body["data"])

async def test_legacy_post_search_query_vazia_retorna_400():
    r = await client.post("/search", json={"query": ""})
    assert r.status_code == 400
    assert r.json() == {"error": "Query vazia"}

async def test_legacy_nao_interfere_com_endpoint_novo():
    r = await client.get("/api/v1/items?q=papel")
    assert r.status_code == 200
    assert "items" in r.json()    # formato novo, não {"data": [...]}
```

---

## Notas para o agente

**O que NÃO fazer:**
- Não alterar o comportamento ou contrato dos endpoints `/api/v1/*`
- Não remover nem renomear o campo `descricao` nos schemas internos — o campo
  `descricao_original` existe apenas no response do endpoint legacy
- Não colocar o router legacy sob o prefixo `/api/v1` — ele deve estar na raiz

**Diferença semântica importante:**
A API antiga usava SBERT (similaridade semântica por embeddings neurais). A nova
usa Elasticsearch com `brazilian` analyzer + fuzzy matching. Os resultados não serão
100% idênticos, mas o **contrato de interface** (campos, status codes, formato JSON)
será idêntico. Os consumers não perceberão a diferença.

**Cache do endpoint legacy:**
Usar TTL de 600s (10 minutos) para as chaves do endpoint legacy — mesmo TTL
da API antiga — para não surpreender consumers que dependem desse comportamento.
Prefixar as chaves com `legacy:` para distinguir do cache dos endpoints novos.