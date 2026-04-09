# TASK_AJUSTES.md — Correções pós-análise das planilhas reais

> **Contexto para agentes**: este arquivo contém **exclusivamente os ajustes** necessários
> sobre uma implementação já existente, gerada a partir do `TASK.md` original.
> Cada tarefa aqui descreve o que já existe, o que mudou e o que deve ser feito.
> Não reescreva o que já funciona — altere cirurgicamente.

---

## Origem das mudanças — resumo dos achados

A análise das planilhas reais do governo revelou **6 divergências** em relação ao contrato
original assumido no primeiro TASK.md:

| #   | Problema                                                                                                                                                                           | Impacto                                                                          |
| --- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------- |
| 1   | **PK simples `codigo` é inválida** — códigos `17302` e `4782` existem em CATMAT e CATSER com descrições distintas                                                                  | Quebra banco, ES e cache                                                         |
| 2   | **Campo `unidade` não existe** em nenhuma das planilhas                                                                                                                            | Remover do schema, model, schema Pydantic, response                              |
| 3   | **CATMAT não tem coluna `status`** — todos os registros são implicitamente ativos                                                                                                  | Parser e ingestão precisam setar `status='ativo'` por padrão                     |
| 4   | **CATSER tem estrutura de colunas irregular** — header na linha 3, colunas intercaladas código+nome, apostrofo em valores numéricos                                                | Parser precisa ser reescrito para CATSER                                         |
| 5   | **Encoding corrompido no CATSER** — caracteres `¿` em nomes de grupo (ex: `"SERVI¿S DE DESENVOLVIMENTO"`)                                                                          | Normalizer precisa corrigir                                                      |
| 6   | **Campos hierárquicos ausentes do schema** — `codigo_grupo`, `nome_grupo`, `codigo_classe`, `nome_classe`, `codigo_pdm`, `nome_pdm`, `codigo_ncm` não estavam no contrato original | Migration, model, ES mapping, schemas Pydantic, response precisam ser expandidos |

---

## AJUSTE-01 — Migration: adicionar campos e corrigir PK

**Agente:** Banco de Dados  
**Arquivos:** `alembic/versions/`  
**Prioridade:** 🔴 Crítica — bloqueia todos os outros ajustes

### O que existe hoje

Migration inicial criou a tabela com:

```sql
PRIMARY KEY (codigo)
-- campos: codigo, descricao, tipo, unidade, status, criado_em, atualizado_em
```

### O que precisa mudar

Criar **nova migration** (não alterar a inicial) que:

1. **Remove** a coluna `unidade` — não existe nas planilhas reais
2. **Adiciona** os campos hierárquicos ausentes:

```sql
ALTER TABLE catalogo ADD COLUMN codigo_grupo  VARCHAR(20);
ALTER TABLE catalogo ADD COLUMN nome_grupo    TEXT;
ALTER TABLE catalogo ADD COLUMN codigo_classe VARCHAR(20);
ALTER TABLE catalogo ADD COLUMN nome_classe   TEXT;
ALTER TABLE catalogo ADD COLUMN codigo_pdm    VARCHAR(20);  -- só CATMAT, NULL p/ CATSER
ALTER TABLE catalogo ADD COLUMN nome_pdm      TEXT;         -- só CATMAT, NULL p/ CATSER
ALTER TABLE catalogo ADD COLUMN codigo_ncm    VARCHAR(20);  -- só CATMAT, NULL p/ CATSER
```

3. **Recria a PK como composta**:

```sql
ALTER TABLE catalogo DROP CONSTRAINT catalogo_pkey;
ALTER TABLE catalogo ADD PRIMARY KEY (codigo, tipo);
```

4. Adiciona índices novos:

```sql
CREATE INDEX ix_catalogo_codigo_grupo ON catalogo (codigo_grupo);
```

### Critério de aceite

`alembic upgrade head` aplica a migration sem erros em banco já populado.
`alembic downgrade -1` reverte tudo (drop colunas, restaura PK simples).

---

## AJUSTE-02 — Model SQLAlchemy: PK composta e campos reais

**Agente:** Banco de Dados  
**Arquivo:** `app/models/catalogo.py`  
**Prioridade:** 🔴 Crítica

### O que existe hoje

```python
class Catalogo(Base):
    codigo: Mapped[str] = mapped_column(primary_key=True)
    descricao: Mapped[str]
    tipo: Mapped[str]
    unidade: Mapped[str | None]   # ← não existe na planilha
    status: Mapped[str]
    criado_em: Mapped[datetime]
    atualizado_em: Mapped[datetime]
```

### O que precisa mudar

```python
class Catalogo(Base):
    __tablename__ = "catalogo"
    __table_args__ = (
        PrimaryKeyConstraint("codigo", "tipo"),          # PK composta
        Index("ix_catalogo_tipo", "tipo"),
        Index("ix_catalogo_codigo_grupo", "codigo_grupo"),
    )

    codigo:        Mapped[str]           # PK parte 1
    tipo:          Mapped[str]           # PK parte 2
    descricao:     Mapped[str]
    status:        Mapped[str]           # default='ativo'
    # hierarquia — ambos
    codigo_grupo:  Mapped[str | None]
    nome_grupo:    Mapped[str | None]
    codigo_classe: Mapped[str | None]
    nome_classe:   Mapped[str | None]
    # exclusivo CATMAT
    codigo_pdm:    Mapped[str | None]
    nome_pdm:      Mapped[str | None]
    codigo_ncm:    Mapped[str | None]    # '-' da planilha → None
    criado_em:     Mapped[datetime]
    atualizado_em: Mapped[datetime]
```

Remover completamente o campo `unidade`.

### Critério de aceite

`from app.models.catalogo import Catalogo` importa sem erros.
`Catalogo.__table__.primary_key.columns.keys()` retorna `['codigo', 'tipo']`.

---

## AJUSTE-03 — Repository PostgreSQL: assinatura com PK composta

**Agente:** Banco de Dados  
**Arquivo:** `app/repositories/postgres_repo.py`  
**Prioridade:** 🔴 Crítica

### O que existe hoje

```python
async def get_by_codigo(codigo: str) -> Catalogo | None
async def upsert(items: list[dict]) -> int
async def list_all_codigos() -> list[str]
```

### O que precisa mudar

**`get_by_codigo`** — adicionar parâmetro `tipo`:

```python
# ANTES
async def get_by_codigo(codigo: str) -> Catalogo | None

# DEPOIS
async def get_by_codigo(codigo: str, tipo: str) -> Catalogo | None
# WHERE codigo = :codigo AND tipo = :tipo
```

**`upsert`** — conflito agora é na PK composta:

```sql
-- ANTES
INSERT ... ON CONFLICT (codigo) DO UPDATE ...

-- DEPOIS
INSERT ... ON CONFLICT (codigo, tipo) DO UPDATE ...
```

**`list_all_codigos`** — renomear e adicionar filtro por tipo:

```python
# ANTES
async def list_all_codigos() -> list[str]

# DEPOIS
async def list_codigos_por_tipo(tipo: str) -> list[str]
# SELECT codigo FROM catalogo WHERE tipo = :tipo AND status = 'ativo'
```

**Novo método** `marcar_inativo`:

```python
async def marcar_inativo(codigos: list[str], tipo: str) -> int:
    # UPDATE catalogo SET status='inativo'
    # WHERE codigo = ANY(:codigos) AND tipo = :tipo
    # retorna count de rows afetadas
```

### Critério de aceite

`get_by_codigo("17302", "CATMAT")` retorna o item CATMAT.
`get_by_codigo("17302", "CATSER")` retorna o item CATSER (descrição diferente).
Ambos coexistem sem conflito.

---

## AJUSTE-04 — Elasticsearch: recriar índice e atualizar repository

**Agente:** Elasticsearch  
**Arquivos:** `app/elastic.py`, `app/repositories/elastic_repo.py`  
**Prioridade:** 🔴 Crítica

### O que precisa mudar em `app/elastic.py`

O mapping do índice `catalogo_gov` precisa ser **recriado** com os campos hierárquicos.
Como o ES não permite alterar mapping de campos existentes, o fluxo é:

1. Deletar o índice existente (em ambiente de dev/staging)
2. Recriar com o novo mapping

Novo mapping (substituir o atual):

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
      "codigo": { "type": "keyword" },
      "tipo": { "type": "keyword" },
      "descricao": { "type": "text", "analyzer": "descricao_analyzer" },
      "status": { "type": "keyword" },
      "codigo_grupo": { "type": "keyword" },
      "nome_grupo": { "type": "text", "analyzer": "descricao_analyzer" },
      "codigo_classe": { "type": "keyword" },
      "nome_classe": { "type": "text", "analyzer": "descricao_analyzer" },
      "codigo_pdm": { "type": "keyword" },
      "nome_pdm": { "type": "text", "analyzer": "descricao_analyzer" },
      "codigo_ncm": { "type": "keyword" },
      "atualizado_em": { "type": "date" }
    }
  }
}
```

### O que precisa mudar em `app/repositories/elastic_repo.py`

**`bulk_index`** — o `_id` de cada documento deve ser `f"{item['codigo']}_{item['tipo']}"`:

```python
# ANTES — _id era apenas o codigo, causaria colisão
actions = [{"_index": index, "_id": item["codigo"], "_source": item} ...]

# DEPOIS
actions = [{"_index": index, "_id": f"{item['codigo']}_{item['tipo']}", "_source": item} ...]
```

**`delete_by_id`** — renomear e usar ID composto:

```python
# ANTES
async def delete_by_codigo(codigo: str) -> bool

# DEPOIS
async def delete_by_id(codigo: str, tipo: str) -> bool:
    doc_id = f"{codigo}_{tipo}"
    # DELETE /catalogo_gov/_doc/{doc_id}
```

**`search`** — expandir os campos buscados para incluir hierarquia:

```python
# ANTES — buscava só em descricao e codigo
"fields": ["descricao", "codigo"]

# DEPOIS — inclui campos hierárquicos com boosts
"fields": ["descricao^3", "codigo^5", "nome_grupo^1", "nome_classe^1", "nome_pdm^1"]
```

### Critério de aceite

Busca por `"armamento"` retorna items cujo `nome_grupo` = 'ARMAMENTO'.
Busca por `"desenvolvimento software"` retorna items CATSER.
Dois itens com mesmo `codigo` mas `tipo` diferente coexistem no índice sem sobrescrever.

---

## AJUSTE-05 — Schemas Pydantic: remover `unidade`, adicionar hierarquia, corrigir busca por código

**Agente:** API  
**Arquivo:** `app/schemas/catalogo.py`  
**Prioridade:** 🟠 Alta

### O que precisa mudar em `CatalogoItem`

```python
# ANTES
class CatalogoItem(BaseModel):
    codigo: str
    descricao: str
    tipo: Literal["CATMAT", "CATSER"]
    unidade: str | None          # ← remover
    status: Literal["ativo", "inativo"]
    atualizado_em: datetime

# DEPOIS
class CatalogoItem(BaseModel):
    codigo: str
    descricao: str
    tipo: Literal["CATMAT", "CATSER"]
    status: Literal["ativo", "inativo"]
    codigo_grupo:  str | None = None
    nome_grupo:    str | None = None
    codigo_classe: str | None = None
    nome_classe:   str | None = None
    codigo_pdm:    str | None = None   # só CATMAT
    nome_pdm:      str | None = None   # só CATMAT
    codigo_ncm:    str | None = None   # só CATMAT
    atualizado_em: datetime
```

### O que precisa mudar em `CodigoQuery` (ou como estiver nomeado o schema de busca por código)

A busca por código agora exige `tipo` para resolver ambiguidade:

```python
# ANTES — bastava o código
GET /api/v1/items/{codigo}

# DEPOIS — tipo obrigatório como query param para desambiguar
GET /api/v1/items/{codigo}?tipo=CATMAT
```

Adicionar ao schema de query ou validar no router (ver AJUSTE-07).

### Critério de aceite

`CatalogoItem(codigo="123", tipo="CATMAT", descricao="...", status="ativo", atualizado_em=...)` instancia sem erros.
`CatalogoItem(unidade="un")` levanta `ValidationError`.

---

## AJUSTE-06 — Parser: reescrever para estrutura real das planilhas

**Agente:** Ingestão  
**Arquivo:** `ingestion/parser.py`  
**Prioridade:** 🔴 Crítica

### O que existe hoje

O parser provavelmente assume estrutura genérica ou incorreta, porque o contrato original não descrevia a estrutura real. Deve ser reescrito com base nos achados:

### CATMAT — estrutura real

- Sheet: `Materiais`
- **Linha 1**: metadado de extração (`"Extração realizada em 21/11/2025"`) — **ignorar**
- **Linha 2**: cabeçalho real das colunas
- **Linha 3 em diante**: dados

Mapeamento de colunas:

```python
CATMAT_COLUMNS = {
    "Código do Grupo":   "codigo_grupo",
    "Nome do Grupo":     "nome_grupo",
    "Código da Classe":  "codigo_classe",
    "Nome da Classe":    "nome_classe",
    "Código do PDM":     "codigo_pdm",
    "Nome do PDM":       "nome_pdm",
    "Código do Item":    "codigo",
    "Descrição do Item": "descricao",
    "Código NCM":        "codigo_ncm",
}
# status não existe — setar 'ativo' para todos
# tipo = 'CATMAT'
```

Tratamento especial do NCM:

```python
# '-' → None
# nan → None
codigo_ncm = None if (val in ("-", None) or pd.isna(val)) else str(val).strip()
```

### CATSER — estrutura real

- Sheet: `Lista CATSER`
- **Linha 1**: título (`"Lista CATSER"`) — **ignorar**
- **Linha 2**: metadado de extração — **ignorar**
- **Linha 3**: cabeçalho (colunas com `Unnamed:X` para os nomes intercalados)
- **Linha 4 em diante**: dados

Mapeamento de colunas (após `header=2` no pandas/openpyxl):

```python
CATSER_COLUMNS = {
    # coluna bruta          campo destino
    "Grupo Serviço":        "codigo_grupo",   # lstrip("'") — tem apostrofo
    "Unnamed: 2":           "nome_grupo",
    "Classe Material":      "codigo_classe",  # lstrip("'") — tem apostrofo
    "Unnamed: 4":           "nome_classe",
    "Codigo Material Serviço": "codigo",
    "Unnamed: 6":           "descricao",
    "Sit Atual Mat Serv":   "status",         # 'Ativo' → 'ativo' (lowercase)
    # "Tipo Material Serviço" — ignorar, sempre 'Serviço'
}
# codigo_pdm, nome_pdm, codigo_ncm = None para todos os registros CATSER
# tipo = 'CATSER'
```

Limpeza de apostrofo em código_grupo e codigo_classe do CATSER:

```python
val = str(val).lstrip("'").strip()
```

### Interface pública do parser (manter a mesma)

```python
def parse_xlsx(path: Path, tipo: Literal["CATMAT", "CATSER"]) -> list[dict]:
    ...
    # retorna lista de dicts com TODOS os campos do schema:
    # codigo, descricao, tipo, status, codigo_grupo, nome_grupo,
    # codigo_classe, nome_classe, codigo_pdm, nome_pdm, codigo_ncm
```

### Critério de aceite

`parse_xlsx(catmat_path, "CATMAT")` retorna 162.919 registros, todos com `tipo="CATMAT"` e `status="ativo"`.
`parse_xlsx(catser_path, "CATSER")` retorna 2.905 registros, todos com `tipo="CATSER"`.
Nenhum registro tem `codigo_ncm="-"` — deve ser `None`.
Nenhum `codigo_grupo` do CATSER começa com apóstrofo.

---

## AJUSTE-07 — Normalizer: adicionar correção de encoding e novos campos

**Agente:** Ingestão  
**Arquivo:** `ingestion/normalizer.py`  
**Prioridade:** 🟠 Alta

### O que existe hoje

```python
def normalize(items: list[dict]) -> list[dict]:
    # strip espaços, uppercase em descricao, trata unidade nula
```

### O que precisa mudar

1. **Remover** qualquer referência ao campo `unidade`

2. **Adicionar** correção de encoding corrompido (`¿`) nos campos de texto do CATSER.
   O caractere `¿` aparece onde deveria haver `Ç`, `Ã`, `Õ` etc.:

```python
import ftfy  # pip install ftfy

def fix_encoding(val: str | None) -> str | None:
    if val is None:
        return None
    fixed = ftfy.fix_text(val)
    return fixed.strip()
```

Aplicar `fix_encoding` em: `descricao`, `nome_grupo`, `nome_classe`, `nome_pdm`.

3. **Adicionar** ao `requirements.txt`: `ftfy`

4. **Aplicar** strip e uppercase nos novos campos de texto:

```python
for field in ("descricao", "nome_grupo", "nome_classe", "nome_pdm"):
    if item.get(field):
        item[field] = fix_encoding(item[field]).upper()
```

5. **Garantir** que campos numéricos de hierarquia são strings limpas:

```python
for field in ("codigo_grupo", "codigo_classe", "codigo_pdm", "codigo_ncm"):
    val = item.get(field)
    item[field] = str(val).strip() if val not in (None, "", "nan") else None
```

### Critério de aceite

`normalize([{"nome_grupo": "SERVI¿S DE DESENVOLVIMENTO", ...}])` retorna `nome_grupo = "SERVIÇOS DE DESENVOLVIMENTO"`.
Normalizer é idempotente: rodar duas vezes no mesmo item não altera o resultado.

---

## AJUSTE-08 — Orchestrator: usar novos métodos do repository

**Agente:** Ingestão  
**Arquivo:** `ingestion/run_ingestion.py`  
**Prioridade:** 🟠 Alta

### O que precisa mudar

**Detecção de removidos** — agora filtra por tipo separadamente:

```python
# ANTES
codigos_no_banco = await repo.list_all_codigos()
removidos = set(codigos_no_banco) - set(codigos_novos)
await repo.marcar_inativo(list(removidos))

# DEPOIS — separar por tipo para não confundir CATMAT com CATSER
for tipo in ("CATMAT", "CATSER"):
    codigos_no_banco = await repo.list_codigos_por_tipo(tipo)
    codigos_novos    = {item["codigo"] for item in items_parsed if item["tipo"] == tipo}
    removidos        = set(codigos_no_banco) - codigos_novos
    if removidos:
        await repo.marcar_inativo(list(removidos), tipo)
```

**Re-indexação no ES** — usar novo método `delete_by_id(codigo, tipo)` se necessário para remover inativados do índice.

### Critério de aceite

Após ingestão, `list_codigos_por_tipo("CATMAT")` retorna apenas códigos CATMAT.
Códigos removidos do CATMAT não afetam os status dos mesmos códigos no CATSER.

---

## AJUSTE-09 — Endpoint de busca por código: exigir `tipo` como parâmetro

**Agente:** API  
**Arquivo:** `app/routers/catalogo.py`  
**Prioridade:** 🟠 Alta

### O que existe hoje

```
GET /api/v1/items/{codigo}
```

Buscava apenas pelo código — agora há ambiguidade pois o mesmo código pode existir em CATMAT e CATSER.

### O que precisa mudar

**Opção A — `tipo` como query param obrigatório** (recomendada):

```python
@router.get("/items/{codigo}")
async def get_by_codigo(
    codigo: str,
    tipo: Literal["CATMAT", "CATSER"],   # query param obrigatório
    service: CatalogoService = Depends()
):
    item = await service.buscar_por_codigo(codigo, tipo)
    if not item:
        raise HTTPException(404)
    return item
```

Chamada: `GET /api/v1/items/17302?tipo=CATMAT`

**Opção B — retornar lista** (se quiser manter compatibilidade sem quebrar):

```python
@router.get("/items/{codigo}")
async def get_by_codigo(codigo: str, ...):
    # retorna lista com 1 ou 2 resultados (caso haja nas duas fontes)
```

Adotar a **Opção A**. Atualizar também a documentação OpenAPI (`summary`, `description`) para refletir a obrigatoriedade do `tipo`.

### Critério de aceite

`GET /api/v1/items/17302?tipo=CATMAT` → retorna "BANHA DE ORIGEM ANIMAL".
`GET /api/v1/items/17302?tipo=CATSER` → retorna "INSTALAÇÃO E MONTAGEM - MOVEIS METALICOS".
`GET /api/v1/items/17302` (sem tipo) → retorna 422 Unprocessable Entity.

---

## AJUSTE-10 — Service layer: atualizar assinaturas com tipo

**Agente:** API  
**Arquivo:** `app/services/catalogo_service.py`  
**Prioridade:** 🟠 Alta

### O que precisa mudar

```python
# ANTES
async def buscar_por_codigo(codigo: str) -> CatalogoItem | None:
    cache_key = f"codigo:{codigo}"
    ...
    item = await self.postgres_repo.get_by_codigo(codigo)

# DEPOIS
async def buscar_por_codigo(codigo: str, tipo: str) -> CatalogoItem | None:
    cache_key = f"codigo:{codigo}:{tipo}"   # chave inclui tipo
    ...
    item = await self.postgres_repo.get_by_codigo(codigo, tipo)
```

A cache key deve incluir o `tipo` para não haver colisão entre CATMAT e CATSER.

### Critério de aceite

`buscar_por_codigo("17302", "CATMAT")` e `buscar_por_codigo("17302", "CATSER")` retornam itens diferentes e são cacheados com chaves diferentes.

---

## AJUSTE-11 — Testes: atualizar fixtures e casos de teste

**Agente:** Testes  
**Arquivos:** `tests/conftest.py`, `tests/unit/test_postgres_repo.py`, `tests/unit/test_elastic_repo.py`, `tests/integration/test_endpoints.py`  
**Prioridade:** 🟡 Média

### O que precisa mudar

**`conftest.py` — fixture `sample_items`**:

```python
# ANTES — items sem campos hierárquicos, com unidade
{"codigo": "123", "descricao": "PAPEL A4", "tipo": "CATMAT", "unidade": "RM", "status": "ativo"}

# DEPOIS — sem unidade, com hierarquia, garantindo os 2 códigos colisores
[
  {"codigo": "17302", "tipo": "CATMAT", "descricao": "BANHA DE ORIGEM ANIMAL",
   "status": "ativo", "codigo_grupo": "20", "nome_grupo": "ALIMENTOS",
   "codigo_classe": "2005", "nome_classe": "GORDURAS ANIMAIS",
   "codigo_pdm": "9999", "nome_pdm": "BANHA", "codigo_ncm": "15010000"},

  {"codigo": "17302", "tipo": "CATSER", "descricao": "INSTALACAO E MONTAGEM MOVEIS METALICOS",
   "status": "ativo", "codigo_grupo": "300", "nome_grupo": "SERVICOS DE INSTALACAO",
   "codigo_classe": "3001", "nome_classe": "MONTAGEM",
   "codigo_pdm": None, "nome_pdm": None, "codigo_ncm": None},
  # ... mais 8 items variados
]
```

**`test_postgres_repo.py`** — atualizar chamadas:

```python
# ANTES
await repo.get_by_codigo("17302")

# DEPOIS
await repo.get_by_codigo("17302", "CATMAT")
await repo.get_by_codigo("17302", "CATSER")

# Novo teste obrigatório:
async def test_codigos_identicos_em_tipos_diferentes_coexistem():
    # insere os dois, verifica que ambos existem sem conflito
```

**`test_elastic_repo.py`** — adicionar testes de hierarquia:

```python
async def test_search_por_nome_grupo():
    # busca "ARMAMENTO" retorna items com nome_grupo contendo a palavra

async def test_doc_id_composto_evita_colisao():
    # indexa item CATMAT e CATSER com mesmo codigo
    # verifica que existem dois documentos distintos no índice
```

**`test_endpoints.py`** — corrigir e adicionar:

```python
# Atualizar chamada de busca por código
# ANTES
response = await client.get("/api/v1/items/17302")

# DEPOIS
response = await client.get("/api/v1/items/17302?tipo=CATMAT")
assert response.json()["descricao"] == "BANHA DE ORIGEM ANIMAL"

response = await client.get("/api/v1/items/17302?tipo=CATSER")
assert response.json()["descricao"] != response_catmat.json()["descricao"]

# Novo: sem tipo → 422
response = await client.get("/api/v1/items/17302")
assert response.status_code == 422

# Novo: verificar que unidade não está no response
assert "unidade" not in response.json()
```

### Critério de aceite

`pytest tests/` — 100% passa.
Nenhum teste referencia o campo `unidade`.

---

## Ordem de execução dos ajustes

```
Rodada 1 — infraestrutura de dados (sem dependência entre si):
  AJUSTE-01 (migration)
  AJUSTE-02 (model)
  AJUSTE-06 (parser)
  AJUSTE-07 (normalizer)

Rodada 2 — depende da Rodada 1:
  AJUSTE-03 (postgres repo)
  AJUSTE-04 (elasticsearch)
  AJUSTE-05 (schemas pydantic)

Rodada 3 — depende da Rodada 2:
  AJUSTE-08 (orchestrator ingestão)
  AJUSTE-09 (endpoint busca por código)
  AJUSTE-10 (service layer)

Rodada 4 — depende de tudo:
  AJUSTE-11 (testes)
```

---

## Checklist de validação final

Após todos os ajustes, validar manualmente:

- [ ] `alembic upgrade head` em banco limpo cria tabela com PK `(codigo, tipo)`
- [ ] `alembic upgrade head` em banco com dados da implementação anterior aplica sem erro
- [ ] `python -m ingestion.run_ingestion` processa as duas planilhas sem erro
- [ ] Banco tem ~162.919 registros CATMAT + ~2.905 CATSER = ~165.824 total
- [ ] `SELECT * FROM catalogo WHERE codigo = '17302'` retorna 2 linhas (CATMAT e CATSER)
- [ ] `GET /api/v1/items/17302?tipo=CATMAT` retorna descrição de material
- [ ] `GET /api/v1/items/17302?tipo=CATSER` retorna descrição de serviço
- [ ] `GET /api/v1/items/17302` (sem tipo) retorna 422
- [ ] `GET /api/v1/items?q=armamento` retorna items CATMAT via nome_grupo
- [ ] Nenhum campo `unidade` aparece em nenhuma resposta da API
- [ ] `pytest tests/` — 100% passa
