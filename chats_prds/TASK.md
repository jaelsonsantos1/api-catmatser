# TASK.md — Agentes de IA: API CATMAT/CATSER

> **Convenção para agentes**: cada tarefa é autossuficiente. O agente recebe o contexto
> necessário no próprio bloco. Contratos entre módulos (schemas, nomes de tabelas,
> variáveis de ambiente) estão definidos na seção **Contratos Compartilhados** abaixo.
> Leia essa seção antes de iniciar qualquer tarefa.

---

## Contratos Compartilhados

### Variáveis de ambiente (`.env`)
```
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=catmat_catser
POSTGRES_USER=api_user
POSTGRES_PASSWORD=secret

ELASTICSEARCH_URL=http://localhost:9200
ELASTICSEARCH_INDEX=catalogo_gov

REDIS_URL=redis://localhost:6379/0

API_PORT=8000
API_ENV=development
```

### Schema principal — tabela `catalogo` (PostgreSQL)
```sql
codigo          VARCHAR(20)  PRIMARY KEY
descricao       TEXT         NOT NULL
tipo            VARCHAR(10)  NOT NULL  -- 'CATMAT' | 'CATSER'
unidade         VARCHAR(100)
status          VARCHAR(10)  NOT NULL DEFAULT 'ativo'  -- 'ativo' | 'inativo'
criado_em       TIMESTAMPTZ  NOT NULL DEFAULT now()
atualizado_em   TIMESTAMPTZ  NOT NULL DEFAULT now()
```

### Documento Elasticsearch (índice `catalogo_gov`)
```json
{
  "codigo":      "string (keyword)",
  "descricao":   "text (brazilian analyzer)",
  "tipo":        "keyword",
  "unidade":     "keyword",
  "status":      "keyword",
  "atualizado_em": "date"
}
```

### Estrutura de diretórios esperada
```
catmat-api/
├── docker-compose.yml
├── .env.example
├── alembic/
│   └── versions/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── database.py
│   ├── elastic.py
│   ├── cache.py
│   ├── models/
│   │   └── catalogo.py
│   ├── schemas/
│   │   └── catalogo.py
│   ├── repositories/
│   │   ├── postgres_repo.py
│   │   └── elastic_repo.py
│   ├── services/
│   │   └── catalogo_service.py
│   └── routers/
│       └── catalogo.py
├── ingestion/
│   ├── downloader.py
│   ├── parser.py
│   ├── normalizer.py
│   └── run_ingestion.py
└── tests/
    ├── conftest.py
    ├── unit/
    └── integration/
```

### Respostas padrão da API
```json
// Item único
{
  "codigo": "string",
  "descricao": "string",
  "tipo": "CATMAT | CATSER",
  "unidade": "string | null",
  "status": "ativo | inativo",
  "atualizado_em": "ISO8601"
}

// Lista paginada
{
  "total": 0,
  "page": 1,
  "limit": 20,
  "items": [ /* Item[] */ ],
  "query_time_ms": 12
}
```

---

## Módulo 1 — Infraestrutura e Docker

### TASK-101 — Docker Compose completo
**Agente:** Infraestrutura  
**Entrega:** `docker-compose.yml` + `.env.example` na raiz do projeto  
**Descrição:**  
Criar o `docker-compose.yml` com os seguintes serviços, todos na mesma rede `catmat-net`:

| Serviço       | Imagem                          | Porta  | Configurações relevantes                          |
|---------------|----------------------------------|--------|----------------------------------------------------|
| `postgres`    | postgres:16-alpine               | 5432   | env vars do contrato, volume persistente           |
| `elasticsearch` | elasticsearch:8.13.0           | 9200   | single-node, xpack.security.enabled=false, 512m heap |
| `redis`       | redis:7-alpine                   | 6379   | maxmemory 128mb, policy allkeys-lru                |
| `api`         | build: ./                        | 8000   | depends_on postgres, elasticsearch, redis          |

Incluir `healthcheck` em cada serviço. Criar `.env.example` com todas as variáveis do contrato (sem valores reais). Criar `Makefile` com os targets: `up`, `down`, `logs`, `shell-api`, `shell-db`.

**Critério de aceite:** `docker compose up` sobe todos os serviços saudáveis. `make up` funciona.

---

### TASK-102 — Dockerfile da API
**Agente:** Infraestrutura  
**Entrega:** `Dockerfile` na raiz + `requirements.txt`  
**Descrição:**  
Criar Dockerfile multi-stage:
- Stage `builder`: instala dependências Python em venv
- Stage `runtime`: imagem `python:3.12-slim`, copia venv, usuário não-root, expõe porta 8000

`requirements.txt` deve incluir: `fastapi`, `uvicorn[standard]`, `asyncpg`, `sqlalchemy[asyncio]`, `alembic`, `elasticsearch[async]`, `redis[hiredis]`, `openpyxl`, `pandas`, `httpx`, `pydantic-settings`, `python-dotenv`.

**Critério de aceite:** `docker build -t catmat-api .` conclui sem erros. Container inicia com `uvicorn app.main:app`.

---

## Módulo 2 — Banco de Dados (PostgreSQL)

### TASK-201 — Modelos SQLAlchemy e configuração de conexão
**Agente:** Banco de Dados  
**Entrega:** `app/models/catalogo.py`, `app/database.py`  
**Descrição:**  
Criar o modelo SQLAlchemy async para a tabela `catalogo` conforme o schema do contrato. Em `app/database.py`, configurar o engine async com `asyncpg`, pool de conexões (min 5, max 20), e expor `AsyncSessionLocal` e `get_db` (dependency FastAPI).

Atenção: usar `mapped_column` com tipagem moderna do SQLAlchemy 2.x. Adicionar índice no campo `tipo` e índice GIN no campo `descricao` para suporte a `pg_trgm` (busca de fallback).

**Critério de aceite:** `from app.models.catalogo import Catalogo` importa sem erros. Engine conecta no PostgreSQL do Docker.

---

### TASK-202 — Migrations com Alembic
**Agente:** Banco de Dados  
**Entrega:** `alembic/` configurado + migration inicial  
**Descrição:**  
Inicializar Alembic no projeto. Configurar `alembic.ini` para usar a variável `POSTGRES_*` do `.env`. Criar a migration inicial que:
1. Habilita a extensão `pg_trgm`
2. Cria a tabela `catalogo` conforme o schema do contrato
3. Cria os índices (tipo, GIN em descricao)
4. Cria função e trigger `updated_at` para atualizar `atualizado_em` automaticamente

**Critério de aceite:** `alembic upgrade head` roda do zero sem erros. `alembic downgrade base` reverte tudo limpo.

---

### TASK-203 — Repository PostgreSQL
**Agente:** Banco de Dados  
**Entrega:** `app/repositories/postgres_repo.py`  
**Descrição:**  
Implementar a classe `CatalogoPostgresRepository` com os métodos:

```python
async def get_by_codigo(codigo: str) -> Catalogo | None
async def upsert(items: list[dict]) -> int  # retorna count de linhas afetadas
async def count() -> int
async def list_all_codigos() -> list[str]  # usado pelo script de ingestão
```

O método `upsert` deve usar `INSERT ... ON CONFLICT (codigo) DO UPDATE` com atualização apenas se `atualizado_em` for diferente. Nunca deletar registros — se um código sumir da planilha, marcar `status = 'inativo'`.

**Critério de aceite:** Testes unitários com banco real (fixture `pytest` com rollback após cada teste) passam para todos os métodos.

---

## Módulo 3 — Elasticsearch

### TASK-301 — Configuração e criação de índice
**Agente:** Elasticsearch  
**Entrega:** `app/elastic.py`  
**Descrição:**  
Criar cliente Elasticsearch async em `app/elastic.py`. Implementar a função `ensure_index_exists()` que cria o índice `catalogo_gov` caso não exista, com o seguinte mapping:

```json
{
  "settings": {
    "analysis": {
      "analyzer": {
        "descricao_analyzer": {
          "type": "brazilian",
          "stopwords": "_brazilian_"
        }
      }
    },
    "number_of_shards": 1,
    "number_of_replicas": 0
  },
  "mappings": {
    "properties": {
      "codigo":       { "type": "keyword" },
      "descricao":    { "type": "text", "analyzer": "descricao_analyzer" },
      "tipo":         { "type": "keyword" },
      "unidade":      { "type": "keyword" },
      "status":       { "type": "keyword" },
      "atualizado_em":{ "type": "date" }
    }
  }
}
```

A função deve ser idempotente — chamar duas vezes não causa erro.

**Critério de aceite:** `ensure_index_exists()` cria o índice. Rodar novamente não lança exceção.

---

### TASK-302 — Repository Elasticsearch (busca por descrição)
**Agente:** Elasticsearch  
**Entrega:** `app/repositories/elastic_repo.py`  
**Descrição:**  
Implementar `CatalogoElasticRepository` com os métodos:

```python
async def search(
    q: str,
    tipo: str | None,     # filtrar por 'CATMAT' ou 'CATSER'
    page: int,
    limit: int
) -> dict   # {"total": int, "items": list, "query_time_ms": int}

async def bulk_index(items: list[dict]) -> int  # retorna count indexado
async def delete_by_codigo(codigo: str) -> bool
```

A query de busca deve combinar:
- `multi_match` com `fuzziness: AUTO` nos campos `descricao` e `codigo`
- Filtro `term` em `status: ativo`
- Filtro `term` em `tipo` (quando fornecido)
- `highlight` no campo `descricao`

O método `bulk_index` usa a bulk API do ES para performance.

**Critério de aceite:** Busca por "cadeira escritorio" retorna resultados relevantes. Busca com erro de digitação "cadeora" retorna resultados por fuzzy match.

---

## Módulo 4 — Cache (Redis)

### TASK-401 — Camada de cache Redis
**Agente:** Cache  
**Entrega:** `app/cache.py`  
**Descrição:**  
Implementar cliente Redis async com `redis[hiredis]`. Criar a classe `CacheService` com:

```python
async def get(key: str) -> dict | None
async def set(key: str, value: dict, ttl_seconds: int = 3600) -> None
async def delete(key: str) -> None
async def delete_pattern(pattern: str) -> int  # ex: "codigo:*"
async def health_check() -> bool
```

Convenção de chaves:
- Lookup por código: `codigo:{codigo}`
- Busca por descrição: `search:{hash_da_query}`  ← usar `hashlib.md5` da string `q+tipo+page+limit`
- TTL para código: 6 horas
- TTL para busca: 30 minutos

Serialização: JSON com `orjson`.

**Critério de aceite:** `set` → `get` retorna o mesmo objeto. `delete_pattern("codigo:*")` limpa todas as chaves de código.

---

## Módulo 5 — API (FastAPI)

### TASK-501 — Setup da aplicação e config
**Agente:** API  
**Entrega:** `app/main.py`, `app/config.py`  
**Descrição:**  
Criar `app/config.py` usando `pydantic-settings` para ler todas as variáveis de ambiente do contrato com validação de tipos.

Criar `app/main.py` com:
- Instância `FastAPI` com título, versão e descrição
- Lifespan: na inicialização, testar conexão com Postgres, ES e Redis; chamar `ensure_index_exists()`
- Middleware CORS (origens configuráveis via env)
- Middleware de logging de requisições com tempo de resposta
- Inclusão do router de catálogo
- Endpoint `GET /health` retornando status de cada dependência

**Critério de aceite:** `GET /health` retorna 200 com `{"postgres": "ok", "elasticsearch": "ok", "redis": "ok"}`.

---

### TASK-502 — Schemas Pydantic
**Agente:** API  
**Entrega:** `app/schemas/catalogo.py`  
**Descrição:**  
Criar todos os schemas de request/response usando Pydantic v2:

```python
class CatalogoItem(BaseModel):
    codigo: str
    descricao: str
    tipo: Literal["CATMAT", "CATSER"]
    unidade: str | None
    status: Literal["ativo", "inativo"]
    atualizado_em: datetime

class SearchQuery(BaseModel):
    q: str = Field(min_length=2, max_length=200)
    tipo: Literal["CATMAT", "CATSER"] | None = None
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=20, ge=1, le=100)

class PaginatedResponse(BaseModel):
    total: int
    page: int
    limit: int
    items: list[CatalogoItem]
    query_time_ms: int

class HealthResponse(BaseModel):
    postgres: str
    elasticsearch: str
    redis: str
    version: str
```

**Critério de aceite:** Schemas importam sem erros. Validação do `SearchQuery` rejeita `q=""` e `limit=200`.

---

### TASK-503 — Service layer
**Agente:** API  
**Entrega:** `app/services/catalogo_service.py`  
**Descrição:**  
Implementar `CatalogoService` que orquestra os repositories e o cache:

```python
async def buscar_por_descricao(query: SearchQuery) -> PaginatedResponse:
    # 1. Monta cache key
    # 2. Tenta Redis → se hit, retorna
    # 3. Chama CatalogoElasticRepository.search()
    # 4. Salva no Redis com TTL 30min
    # 5. Retorna resultado

async def buscar_por_codigo(codigo: str) -> CatalogoItem | None:
    # 1. Tenta Redis → se hit, retorna
    # 2. Tenta PostgreSQL
    # 3. Se encontrado, salva Redis TTL 6h
    # 4. Retorna item ou None
```

O service recebe os repositories por injeção de dependência (não instancia diretamente).

**Critério de aceite:** Testes unitários com mocks dos repositories. Segunda chamada idêntica não bate nos repositories (vem do cache mockado).

---

### TASK-504 — Router e endpoints
**Agente:** API  
**Entrega:** `app/routers/catalogo.py`  
**Descrição:**  
Criar router FastAPI com prefixo `/api/v1` e os endpoints:

```
GET  /api/v1/items
     Query params: q (obrigatório), tipo?, page?, limit?
     → PaginatedResponse

GET  /api/v1/items/{codigo}
     Path param: codigo
     → CatalogoItem ou 404

GET  /api/v1/health
     → HealthResponse
```

Tratar erros:
- `codigo` não encontrado → `HTTPException(404)`
- `q` vazio ou curto → `HTTPException(422)` (já tratado pelo Pydantic)
- Falha de conexão com ES → `HTTPException(503, "Search service unavailable")`
- Timeout → `HTTPException(504)`

Adicionar `response_model`, `summary` e `description` em cada endpoint para a documentação OpenAPI ser clara.

**Critério de aceite:** `GET /api/v1/items?q=papel` retorna `PaginatedResponse`. `GET /api/v1/items/99999999` retorna 404.

---

## Módulo 6 — Ingestão de Dados

### TASK-601 — Downloader com detecção de mudança
**Agente:** Ingestão  
**Entrega:** `ingestion/downloader.py`  
**Descrição:**  
Implementar `CatmatDownloader` com os métodos:

```python
async def check_last_modified(url: str) -> datetime | None
    # faz HTTP HEAD, retorna Last-Modified header

async def download_if_changed(url: str, dest_path: Path) -> bool
    # retorna True se baixou arquivo novo, False se não mudou
    # compara Last-Modified com timestamp do arquivo local
    # salva arquivo em dest_path
```

URLs das planilhas:
- CATMAT: `https://www.gov.br/compras/pt-br/acesso-a-informacao/consulta-detalhada/planilha-catmat-catser/catmat.xlsx`
- CATSER: `https://www.gov.br/compras/pt-br/acesso-a-informacao/consulta-detalhada/planilha-catmat-catser/catser.xlsx`

Usar `httpx` com timeout de 60s. Salvar metadado de `Last-Modified` em arquivo `.meta.json` ao lado do `.xlsx`.

**Critério de aceite:** Primeira execução baixa o arquivo. Segunda execução sem mudança no servidor retorna `False` sem baixar novamente.

---

### TASK-602 — Parser e normalizador das planilhas
**Agente:** Ingestão  
**Entrega:** `ingestion/parser.py`, `ingestion/normalizer.py`  
**Descrição:**  
`parser.py` — implementar `parse_xlsx(path: Path, tipo: str) -> list[dict]`:
- Lê o arquivo `.xlsx` com `openpyxl` (sem carregar em memória — usar `read_only=True`)
- Identifica automaticamente as colunas de código e descrição (pode variar entre CATMAT e CATSER)
- Retorna lista de dicts com as chaves do schema: `codigo`, `descricao`, `tipo`, `unidade`, `status`
- Ignora linhas de cabeçalho e linhas com código vazio

`normalizer.py` — implementar `normalize(items: list[dict]) -> list[dict]`:
- Remove espaços extras em `descricao` e `codigo`
- Converte `descricao` para uppercase (padrão do catálogo do governo)
- Trata valores nulos em `unidade` → `None`
- Garante que `codigo` seja string sem zeros à esquerda extras

**Critério de aceite:** Parser processa os dois tipos de arquivo sem erro. Normalizer não altera dados já normalizados (idempotente).

---

### TASK-603 — Orchestrator do pipeline de ingestão
**Agente:** Ingestão  
**Entrega:** `ingestion/run_ingestion.py`  
**Descrição:**  
Script principal que orquestra toda a ingestão. Deve:

1. Para cada planilha (CATMAT e CATSER):
   - Chamar `CatmatDownloader.download_if_changed()`
   - Se não mudou, pular
   - Se mudou: `parse_xlsx()` → `normalize()` → `CatalogoPostgresRepository.upsert()`
2. Após upsert, identificar códigos removidos da planilha:
   - Buscar todos os códigos ativos no Postgres
   - Comparar com os códigos da planilha nova
   - Marcar como `status='inativo'` os que sumiram
3. Re-indexar no Elasticsearch os itens alterados/adicionados/inativados via `bulk_index()`
4. Invalidar cache Redis: `delete_pattern("codigo:*")` e `delete_pattern("search:*")`
5. Logar resumo: `{total_processados}, {novos}, {atualizados}, {inativados}, {tempo_total}`

O script deve funcionar standalone: `python -m ingestion.run_ingestion`. Configurar logging estruturado com nível configurável via env `LOG_LEVEL`.

**Critério de aceite:** Executar duas vezes seguidas sem mudança nas planilhas: segunda execução termina em segundos (sem re-processar). Executar com planilha alterada: registros são atualizados nos três stores.

---

## Módulo 7 — Testes

### TASK-701 — Fixtures e configuração de testes
**Agente:** Testes  
**Entrega:** `tests/conftest.py`  
**Descrição:**  
Configurar infraestrutura de testes com `pytest` + `pytest-asyncio`:

- Fixture `postgres_db`: cria banco de teste isolado, roda migrations, faz rollback após cada teste
- Fixture `es_client`: cliente ES apontando para índice de teste `catalogo_gov_test`
- Fixture `redis_client`: Redis com banco de número 1 (isolado do banco 0 de produção), flush após cada teste
- Fixture `http_client`: `AsyncClient` do FastAPI para testes de integração
- Fixture `sample_items`: lista de 10 dicts com dados fictícios de CATMAT e CATSER válidos

Criar `pytest.ini` com configuração de markers: `unit`, `integration`, `e2e`.

**Critério de aceite:** `pytest tests/ --co` lista todos os testes sem erros de importação.

---

### TASK-702 — Testes unitários dos repositories
**Agente:** Testes  
**Entrega:** `tests/unit/test_postgres_repo.py`, `tests/unit/test_elastic_repo.py`, `tests/unit/test_cache.py`  
**Descrição:**  
Testes unitários usando mocks (`unittest.mock` / `pytest-mock`), sem dependência de infraestrutura real:

`test_postgres_repo.py`:
- `test_get_by_codigo_existente` — retorna item
- `test_get_by_codigo_inexistente` — retorna None
- `test_upsert_insere_novos` — conta inserções
- `test_upsert_atualiza_existentes` — não duplica

`test_elastic_repo.py`:
- `test_search_retorna_paginado` — estrutura da resposta correta
- `test_search_filtra_por_tipo` — query contém filtro de tipo
- `test_search_sem_resultados` — retorna total=0 e items=[]

`test_cache.py`:
- `test_set_e_get` — round-trip
- `test_get_inexistente` — retorna None
- `test_delete_pattern` — remove chaves corretas

**Critério de aceite:** `pytest tests/unit/ -m unit` — 100% passa sem infraestrutura de Docker.

---

### TASK-703 — Testes de integração dos endpoints
**Agente:** Testes  
**Entrega:** `tests/integration/test_endpoints.py`  
**Descrição:**  
Testes de integração usando o `http_client` fixture (FastAPI `AsyncClient`), com infrastructure real do Docker.

Cobrir:
- `test_health_retorna_200` — todos os serviços ok
- `test_search_por_descricao` — `GET /api/v1/items?q=papel` retorna `PaginatedResponse` válido
- `test_search_retorna_paginacao_correta` — `page=2&limit=5` retorna slice correto
- `test_busca_codigo_existente` — `GET /api/v1/items/{codigo}` retorna `CatalogoItem`
- `test_busca_codigo_inexistente` — retorna 404
- `test_search_q_muito_curto` — retorna 422
- `test_cache_hit_em_segunda_chamada` — segunda chamada é mais rápida (medir `query_time_ms`)
- `test_filtro_tipo_catmat` — todos os items retornados têm `tipo=CATMAT`
- `test_filtro_tipo_catser` — todos os items retornados têm `tipo=CATSER`

**Critério de aceite:** `pytest tests/integration/ -m integration` — 100% passa com `docker compose up`.

---

## Módulo 8 — Documentação e Observabilidade

### TASK-801 — README completo do projeto
**Agente:** Documentação  
**Entrega:** `README.md`  
**Descrição:**  
Criar README com as seções:

1. **Visão geral** — o que é o projeto, para que serve
2. **Arquitetura** — diagrama em ASCII art com os componentes e fluxos (busca por descrição e busca por código)
3. **Pré-requisitos** — Docker, Docker Compose, Make
4. **Como rodar** — passo a passo: `git clone` → `cp .env.example .env` → `make up` → `make ingest`
5. **Endpoints da API** — tabela com método, path, parâmetros e exemplo de resposta
6. **Script de ingestão** — como rodar manualmente e como agendar via cron
7. **Testes** — como rodar unitários e de integração
8. **Variáveis de ambiente** — tabela com nome, descrição e valor padrão
9. **Estrutura de diretórios** — árvore comentada

**Critério de aceite:** Um desenvolvedor sem contexto prévio consegue subir o projeto e fazer uma busca seguindo apenas o README.

---

### TASK-802 — Métricas Prometheus
**Agente:** Observabilidade  
**Entrega:** `app/metrics.py` + integração em `app/main.py`  
**Descrição:**  
Adicionar instrumentação com `prometheus-fastapi-instrumentator`. Criar métricas customizadas em `app/metrics.py`:

```python
search_requests_total     # Counter: label tipo ("descricao" | "codigo")
cache_hits_total          # Counter: label tipo
cache_misses_total        # Counter: label tipo
ingestion_runs_total      # Counter: label status ("success" | "error")
ingestion_records_processed # Gauge: total de registros no banco
search_latency_seconds    # Histogram: latência das buscas
```

Expor endpoint `GET /metrics` no formato Prometheus. Integrar os counters de cache no `CacheService` e no `CatalogoService`.

**Critério de aceite:** `curl http://localhost:8000/metrics` retorna texto Prometheus com as métricas customizadas após algumas requisições.

---

## Ordem de execução sugerida para os agentes

```
Rodada 1 (paralela — sem dependências):
  TASK-101  TASK-102  TASK-201  TASK-301  TASK-401  TASK-601

Rodada 2 (paralela — depende da Rodada 1):
  TASK-202  TASK-302  TASK-502  TASK-602  TASK-701

Rodada 3 (paralela — depende da Rodada 2):
  TASK-203  TASK-501  TASK-503  TASK-603

Rodada 4 (paralela — depende da Rodada 3):
  TASK-504  TASK-702  TASK-802

Rodada 5 (final):
  TASK-703  TASK-801
```

---

## Checklist de entrega por agente

Cada agente deve, ao finalizar sua tarefa, confirmar:

- [ ] Código passa `ruff check` sem erros (linter)
- [ ] Código passa `mypy` sem erros de tipo
- [ ] Todos os métodos públicos têm docstring
- [ ] Variáveis de ambiente são lidas via `app/config.py`, nunca com `os.getenv` direto
- [ ] Nenhuma credencial hardcoded no código
- [ ] Critério de aceite da tarefa foi verificado manualmente