# API CATMAT/CATSER

API FastAPI para consulta do catalogo CATMAT/CATSER, com busca textual por descricao, lookup exato por codigo, cache em Redis, persistencia em PostgreSQL e indice de busca em Elasticsearch.

## Visao geral

A aplicacao foi desenhada para resolver dois tipos de acesso bem diferentes:

- Busca por descricao, que precisa de relevancia, tolerancia a erro e paginacao.
- Busca por codigo, que precisa ser rapida, exata e barata.

Para isso, a arquitetura separa responsabilidades:

- PostgreSQL como fonte de verdade.
- Elasticsearch para pesquisa textual.
- Redis para cache de consultas repetidas.
- FastAPI como camada HTTP.
- Um pipeline de ingestao para carregar e sincronizar as planilhas CATMAT e CATSER.

## Arquitetura

```text
                +----------------------+
                |   Cliente HTTP/API    |
                +----------+-----------+
                           |
                           v
                +----------------------+
                |     FastAPI app      |
                |  /health, /api/v1/*  |
                +----+-----------+-----+
                     |           |
          busca por  |           | lookup por codigo
          descricao   |           |
                     v           v
           +----------------+   +----------------+
           | Elasticsearch  |   |   PostgreSQL   |
           | texto + filtro  |   | fonte de dado  |
           +--------+-------+   +--------+-------+
                    |                    |
                    | cache miss/hit     | upsert/consulta
                    v                    v
               +-------------------------------+
               |            Redis               |
               | cache de resultados e codigos  |
               +-------------------------------+

                    ^                    ^
                    |                    |
                    | ingestao           | leitura/escrita
                    |                    |
            +-------+--------------------+-------+
            |        Ingestion pipeline          |
            | download -> parse -> normalize      |
            | -> upsert Postgres -> index ES      |
            +-------------------------------------+
```

## Pre-requisitos

- Docker e Docker Compose.
- `make`.
- Python 3.12+ se voce quiser rodar fora do container.
- Acesso aos servicos dependentes, ou seja, PostgreSQL, Redis e Elasticsearch.

## Como rodar

### 1. Clonar o repositorio

```bash
git clone <URL_DO_REPOSITORIO>
cd api-catmatser
```

### 2. Criar o arquivo `.env`

```bash
cp .env.example .env
```

### 3. Subir a stack local (build completo)

```bash
make build-run-local
```

Esse comando faz tudo em sequencia:

- build da imagem Docker,
- build do container da API,
- e sobe os servicos com Docker Compose.

Compatibilidade: `make up` continua funcionando e aponta para o mesmo fluxo local.

### 4. Rodar a ingestao inicial

```bash
make ingest
```

### 5. Subir em producao (build completo)

```bash
make build-run-prod
```

Para derrubar os ambientes:

- Local: `make down`
- Producao: `make down-prod`

Depois que os containers estiverem de pe, a API fica disponivel em:

- `http://localhost:8000`
- `http://localhost:8000/docs`
- `http://localhost:8000/redoc`

## Endpoints

| Metodo | Endpoint                 | Descricao                                                                                                | Exemplo                                                                                                             |
| ------ | ------------------------ | -------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `GET`  | `/health`                | Verifica PostgreSQL, Elasticsearch e Redis.                                                              | `curl http://localhost:8000/health`                                                                                 |
| `GET`  | `/api/v1/health`         | Health do modulo de catalogo quando o router estiver exposto.                                            | `curl http://localhost:8000/api/v1/health`                                                                          |
| `GET`  | `/api/v1/items`          | Busca itens por descricao com filtro opcional por tipo.                                                  | `curl "http://localhost:8000/api/v1/items?q=cadeira%20ergonomica&tipo=CATMAT&page=1&limit=20"`                      |
| `GET`  | `/api/v1/items/{codigo}` | Busca um item exato pelo codigo.                                                                         | `curl http://localhost:8000/api/v1/items/1001`                                                                      |
| `POST` | `/search`                | Endpoint legacy compativel com a API antiga (Flask): body `{"query":"..."}` e resposta `{"data":[...]}`. | `curl -X POST http://localhost:8000/search -H "Content-Type: application/json" -d '{"query":"pecas de armamento"}'` |

### Exemplos de resposta

#### `GET /api/v1/items?q=cadeira`

```json
{
  "total": 1,
  "page": 1,
  "limit": 20,
  "items": [
    {
      "codigo": "1001",
      "descricao": "Cadeira ergonomica com apoio lombar",
      "tipo": "CATMAT",
      "unidade": "UN",
      "status": "ativo",
      "atualizado_em": "2026-04-08T12:00:00Z"
    }
  ],
  "query_time_ms": 12
}
```

#### `GET /api/v1/items/1001`

```json
{
  "codigo": "1001",
  "descricao": "Cadeira ergonomica com apoio lombar",
  "tipo": "CATMAT",
  "unidade": "UN",
  "status": "ativo",
  "atualizado_em": "2026-04-08T12:00:00Z"
}
```

#### `POST /search` (legacy)

Request:

```json
{
  "query": "pecas de armamento"
}
```

Response 200:

```json
{
  "data": [
    {
      "codigo": "446820",
      "descricao_original": "PECAS / ACESSORIOS DE ARMAMENTO LEVE",
      "score": 95.53
    }
  ]
}
```

Response 400 (query vazia):

```json
{
  "error": "Query vazia"
}
```

Notas de compatibilidade do `/search`:

- Query numerica com 4 ou mais digitos faz busca por prefixo de `codigo`.
- Query textual usa busca full-text no Elasticsearch.
- Sempre retorna no maximo 10 resultados.
- `score` e retornado na escala 0-100.

## Ingestao manual e cron

### Ingestao manual

O comando suportado pelo projeto e:

```bash
make ingest
```

Ele executa o pipeline em `ingestion.run_ingestion`, que:

- baixa as fontes CATMAT e CATSER,
- faz parse das planilhas,
- normaliza os registros,
- aplica upsert no PostgreSQL,
- sincroniza o indice no Elasticsearch,
- e atualiza o cache quando necessario.

### Ingestao agendada com cron

Se voce quiser automatizar a carga, um exemplo de cron semanal e:

```cron
0 3 * * 1 cd /caminho/absoluto/api-catmatser && /usr/bin/make ingest >> .ingestion/cron.log 2>&1
```

Esse agendamento roda toda segunda-feira as 03:00 e grava a saida em `.ingestion/cron.log`.

## Testes

### Rodar a suite

```bash
pytest
```

### Rodar apenas testes unitarios

```bash
pytest tests/unit -m unit
```

### Observacoes

- Os markers disponiveis estao em `pytest.ini`: `unit`, `integration` e `e2e`.
- Alguns testes dependem de PostgreSQL, Redis e Elasticsearch rodando localmente.
- Os testes unitarios usam mocks e validam repositores, cache e integracao basica.

## Variaveis de ambiente

| Variavel                   |                                                Padrao | Descricao                                        |
| -------------------------- | ----------------------------------------------------: | ------------------------------------------------ |
| `POSTGRES_HOST`            |                                           `localhost` | Host do PostgreSQL.                              |
| `POSTGRES_PORT`            |                                                `5432` | Porta do PostgreSQL.                             |
| `POSTGRES_DB`              |                                       `catmat_catser` | Nome do banco.                                   |
| `POSTGRES_USER`            |                                            `api_user` | Usuario do banco.                                |
| `POSTGRES_PASSWORD`        |                                              `secret` | Senha do banco.                                  |
| `ELASTICSEARCH_URL`        |                               `http://localhost:9200` | URL do Elasticsearch.                            |
| `ELASTICSEARCH_INDEX`      |                                        `catalogo_gov` | Nome do indice principal.                        |
| `REDIS_URL`                |                            `redis://localhost:6379/0` | URL do Redis.                                    |
| `API_PORT`                 |                                                `8000` | Porta da API.                                    |
| `API_ENV`                  |                                         `development` | Ambiente de execucao.                            |
| `LOG_LEVEL`                |                                                `INFO` | Nivel de log da aplicacao e da ingestao.         |
| `CORS_ORIGINS`             |                                                 vazio | Lista de origens liberadas para CORS.            |
| `DATABASE_URL`             |                              derivada de `POSTGRES_*` | Sobrescreve a URL async do PostgreSQL.           |
| `CACHE_KEY_PREFIX`         |                                                 vazio | Prefixo opcional dos keys do Redis.              |
| `CACHE_CODE_TTL_SECONDS`   |                                               `21600` | TTL do cache por codigo, em segundos.            |
| `CACHE_SEARCH_TTL_SECONDS` |                                                `1800` | TTL do cache de busca, em segundos.              |
| `INGESTION_DATA_DIR`       |                                          `.ingestion` | Diretorio local usado pelo pipeline de ingestao. |
| `API_TITLE`                |                                   `CATMAT/CATSER API` | Titulo exibido pelo FastAPI.                     |
| `API_DESCRIPTION`          | `API FastAPI para consulta de itens CATMAT e CATSER.` | Descricao exibida pelo FastAPI.                  |
| `API_VERSION`              |                                               `0.1.0` | Versao publicada pela API.                       |

## Estrutura de diretorios comentada

```text
.
├── Dockerfile                # Imagem da API
├── Makefile                  # Atalhos de operacao local
├── README.md                 # Esta documentacao
├── docker-compose.yml        # Stack local com Postgres, Redis, Elasticsearch e API
├── requirements.txt          # Dependencias Python
├── alembic/                  # Migrations e configuracao de schema
│   └── versions/             # Arquivos de migracao versionados
├── app/                      # Codigo principal da API
│   ├── main.py               # Entrypoint FastAPI e health checks
│   ├── config.py             # Settings carregados do ambiente
│   ├── database.py           # Engine async e dependency de sessao
│   ├── elastic.py            # Cliente Elasticsearch e bootstrap do indice
│   ├── cache.py              # Helpers e chaveamento do Redis
│   ├── metrics.py            # Instrumentacao e metricas
│   ├── models/               # Modelos SQLAlchemy
│   ├── schemas/              # Schemas Pydantic
│   ├── repositories/         # Acesso a dados Postgres e Elasticsearch
│   ├── services/             # Regras de orquestracao da aplicacao
│   └── routers/              # Rotas HTTP da API
├── ingestion/                # Pipeline de carga das planilhas
│   ├── downloader.py         # Download das fontes
│   ├── parser.py             # Leitura das planilhas XLSX
│   ├── normalizer.py         # Normalizacao dos dados
│   └── run_ingestion.py      # Execucao completa da ingestao
└── tests/                    # Suite de testes
    ├── conftest.py           # Fixtures compartilhadas
    └── unit/                 # Testes unitarios
```

## Notas rapidas

- A API expoe busca por descricao com paginação e busca por codigo com cache.
- A ingestao foi pensada para ser repetivel e segura, priorizando upsert e marcacao de inativos.
- Se voce alterar variaveis de ambiente, recrie os containers com `make down` e `make up`.
