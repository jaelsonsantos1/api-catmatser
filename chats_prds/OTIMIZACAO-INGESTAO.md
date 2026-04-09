# TASK_INGESTAO_CATMAT_OTIMIZADO.md

> **Contexto para o agente**: esta tarefa substitui completamente a implementação
> atual de `ingestion/parser.py` e `ingestion/run_ingestion.py` no que se refere
> ao processamento do CATMAT. A implementação anterior carrega o arquivo inteiro
> em memória (162 MB de pico). A nova usa um pipeline de 2 fases que mantém
> o pico em ~46 MB e processa os registros em batches de 2.000 linhas.

---

## Contexto técnico — o que foi medido

| Abordagem                               | Tempo | Pico de memória | Risco OOM                    |
| --------------------------------------- | ----- | --------------- | ---------------------------- |
| `pandas.read_excel()` full load (atual) | ~56s  | **162 MB**      | Alto em containers <= 256 MB |
| `openpyxl read_only` iterando tudo      | ~46s  | **125 MB**      | Médio                        |
| **Pipeline 2 fases (nova)**             | ~70s  | **46 MB**       | Nenhum                       |

O arquivo CATMAT tem:

- **11,4 MB** no disco (xlsx comprimido)
- **162.919 registros** de dados
- **343.854 shared strings** descomprimidas em 32 MB de XML
- Sheet XML descomprimido: **69,9 MB**

O pico de **46 MB** na nova abordagem vem exclusivamente das shared strings, que
sao obrigatorias para decodificar o formato xlsx e sao **liberadas via `gc.collect()`**
logo apos a escrita do CSV temporario. A fase 2 (chunks) consome apenas **3 MB por batch**.

Envelope seguro de memoria em producao:

```
Shared strings (fase 1):  ~46 MB
Overhead Python/asyncio:  ~15 MB
1 batch x 2000 linhas:     ~3 MB
Total pico:               ~64 MB   <- seguro em containers de 128 MB
```

---

## TASK — Reescrever o parser e pipeline de ingestao do CATMAT

**Agente:** Ingestao
**Arquivos afetados:**

- `ingestion/parser.py` <- reescrever funcao `parse_catmat`
- `ingestion/run_ingestion.py` <- alterar chamada do CATMAT para pipeline 2 fases
  **Dependencias:** `lxml` (adicionar ao `requirements.txt`), `pandas`, `csv` (stdlib)

---

### Fase 1 — `xlsx_stream_to_csv(xlsx_path, csv_path) -> int`

Converte o arquivo CATMAT diretamente do formato xlsx para um CSV temporario usando
`lxml.etree.iterparse` (SAX-style). Nunca carrega o sheet inteiro em memoria.

```
Fluxo interno:
  1. Abre o xlsx como zipfile
  2. Parseia xl/sharedStrings.xml com iterparse -> lista shared[] (~46 MB, inevitavel)
  3. Parseia xl/worksheets/sheet1.xml com iterparse linha a linha
     - Cada celula: decodifica via shared[int(idx)] se type="s", senao usa valor literal
     - Emite linha pro CSV assim que a row fecha (elem.clear() imediato)
  4. Fecha o zipfile e deleta shared + chama gc.collect()
  5. Retorna contagem de linhas escritas
```

**Estrutura interna do xlsx CATMAT (confirmada pela analise):**

- Sheet XML: `xl/worksheets/sheet1.xml`
- Shared strings: `xl/sharedStrings.xml`
- Linha 1 do sheet: metadado de extracao ("Extracao realizada em...") -> ignorar
- Linha 2 do sheet: cabecalho das colunas -> ignorar
- Linha 3 em diante: dados

**Mapeamento de colunas por posicao** (indices 0-based confirmados):

| Indice | Campo planilha    | Campo CSV destino          |
| ------ | ----------------- | -------------------------- |
| 0      | Codigo do Grupo   | `codigo_grupo`             |
| 1      | Nome do Grupo     | `nome_grupo`               |
| 2      | Codigo da Classe  | `codigo_classe`            |
| 3      | Nome da Classe    | `nome_classe`              |
| 4      | Codigo do PDM     | `codigo_pdm`               |
| 5      | Nome do PDM       | `nome_pdm`                 |
| 6      | Codigo do Item    | `codigo` <- chave primaria |
| 7      | Descricao do Item | `descricao`                |
| 8      | Codigo NCM        | `codigo_ncm`               |

**Tratamentos durante a escrita do CSV:**

```python
# Codigo vazio -> pular linha inteira
if not current_row[6].strip():
    continue

# NCM: '-' ou vazio -> escrever string vazia (convertido pra None na fase 2)
ncm = "" if current_row[8].strip() in ("", "-") else current_row[8].strip()

# Garantir sempre 9 colunas (linhas truncadas no xlsx)
while len(current_row) < 9:
    current_row.append("")
```

**Implementacao de referencia:**

```python
import zipfile, csv, gc
from lxml import etree
from pathlib import Path

def xlsx_stream_to_csv(xlsx_path: Path, csv_path: Path) -> int:
    NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    HEADERS = [
        "codigo_grupo", "nome_grupo", "codigo_classe", "nome_classe",
        "codigo_pdm", "nome_pdm", "codigo", "descricao", "codigo_ncm",
    ]

    shared: list[str] = []

    with zipfile.ZipFile(xlsx_path) as zf:
        # Carrega shared strings (inevitavel — 343k strings, ~46 MB)
        with zf.open("xl/sharedStrings.xml") as f:
            for _, elem in etree.iterparse(f, events=("end",), tag=f"{{{NS}}}si"):
                shared.append("".join(elem.itertext()).strip())
                elem.clear()

        written = 0
        row_num = 0
        current_row: list[str] = []
        cell_type: str | None = None
        cell_val: str = ""

        with zf.open("xl/worksheets/sheet1.xml") as sf, \
             open(csv_path, "w", newline="", encoding="utf-8") as out:

            writer = csv.writer(out)
            writer.writerow(HEADERS)

            for event, elem in etree.iterparse(sf, events=("start", "end")):
                local = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag

                if event == "start" and local == "row":
                    row_num += 1
                    current_row = []
                    cell_type = None
                    cell_val = ""

                elif event == "start" and local == "c":
                    cell_type = elem.get("t")
                    cell_val = ""

                elif event == "end" and local == "v":
                    cell_val = elem.text or ""

                elif event == "end" and local == "c":
                    if cell_type == "s" and cell_val:
                        val = shared[int(cell_val)]
                    else:
                        val = cell_val
                    current_row.append(val.strip())
                    elem.clear()

                elif event == "end" and local == "row":
                    if row_num > 2:
                        while len(current_row) < 9:
                            current_row.append("")
                        codigo = current_row[6].strip()
                        if codigo:
                            ncm_raw = current_row[8].strip()
                            ncm = "" if ncm_raw in ("", "-") else ncm_raw
                            writer.writerow([
                                current_row[0], current_row[1],
                                current_row[2], current_row[3],
                                current_row[4], current_row[5],
                                codigo,         current_row[7],
                                ncm,
                            ])
                            written += 1
                    elem.clear()

    # Libera os 46 MB de shared strings imediatamente
    del shared
    gc.collect()
    return written
```

---

### Fase 2 — `process_csv_chunks(csv_path, batch_size, on_batch) -> int`

Le o CSV temporario em chunks de `batch_size` linhas usando `pandas.read_csv(chunksize=)`,
normaliza cada chunk e invoca o callback `on_batch` para persistencia.

**Chunk size recomendado: 2.000 linhas**

- Memoria por batch: ~3 MB
- Numero de batches para 162k linhas: 82
- Tempo de processamento fase 2: ~7s

```python
import pandas as pd
from pathlib import Path
from typing import Callable, Awaitable

async def process_csv_chunks(
    csv_path: Path,
    batch_size: int,
    on_batch: Callable[[list[dict]], Awaitable[int]],
) -> int:
    """
    Le o CSV em chunks de batch_size linhas.
    Para cada chunk: normaliza e chama on_batch(records).
    Retorna total de registros processados.
    """
    total = 0
    for chunk in pd.read_csv(csv_path, dtype=str, chunksize=batch_size):
        records = _normalize_chunk(chunk)
        await on_batch(records)
        total += len(records)
    return total


def _normalize_chunk(df: pd.DataFrame) -> list[dict]:
    # Campos de texto -> strip + uppercase
    for col in ("descricao", "nome_grupo", "nome_classe", "nome_pdm"):
        if col in df.columns:
            df[col] = df[col].fillna("").str.strip().str.upper()
            df[col] = df[col].replace("", None)

    # NCM: string vazia -> None
    if "codigo_ncm" in df.columns:
        df["codigo_ncm"] = df["codigo_ncm"].replace({"": None})

    # Campos de codigo -> strip
    for col in ("codigo_grupo", "codigo_classe", "codigo_pdm"):
        if col in df.columns:
            df[col] = df[col].fillna("").str.strip().str.lstrip("'")
            df[col] = df[col].replace("", None)

    # Campos fixos
    df["tipo"] = "CATMAT"
    df["status"] = "ativo"

    return df.to_dict("records")
```

---

### Funcao publica — `parse_catmat(path, on_batch, batch_size=2000) -> int`

Orquestra as duas fases. Usa um arquivo temporario em `/tmp` que e deletado ao final,
mesmo em caso de erro.

```python
import tempfile, os, logging
from pathlib import Path
from typing import Callable, Awaitable

logger = logging.getLogger(__name__)

async def parse_catmat(
    xlsx_path: Path,
    on_batch: Callable[[list[dict]], Awaitable[int]],
    batch_size: int = 2000,
) -> int:
    """
    Pipeline otimizado de ingestao do CATMAT.

    Fase 1: xlsx -> CSV temporario via lxml iterparse  (pico ~46 MB)
    Fase 2: CSV -> chunks -> normalize -> on_batch()   (pico ~3 MB/batch)

    Args:
        xlsx_path:  caminho para o arquivo catmat.xlsx
        on_batch:   corrotina async chamada com list[dict] de cada batch
        batch_size: linhas por batch (padrao 2000)

    Returns:
        Total de registros processados
    """
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".csv", prefix="catmat_")
    os.close(tmp_fd)
    tmp = Path(tmp_path)

    try:
        logger.info("Fase 1: xlsx -> CSV temporario (%s)", tmp)
        written = xlsx_stream_to_csv(xlsx_path, tmp)
        logger.info("Fase 1 concluida: %d linhas", written)

        logger.info("Fase 2: processando CSV em batches de %d", batch_size)
        total = await process_csv_chunks(tmp, batch_size, on_batch)
        logger.info("Fase 2 concluida: %d registros", total)

        return total

    finally:
        tmp.unlink(missing_ok=True)
        logger.debug("CSV temporario removido")
```

---

### Integracao no orchestrator (`ingestion/run_ingestion.py`)

Substituir o bloco de processamento do CATMAT:

```python
# ANTES — carrega tudo em memoria de uma vez
items_catmat = parse_xlsx(catmat_path, "CATMAT")
items_norm   = normalize(items_catmat)
await repo.upsert(items_norm)

# DEPOIS — pipeline em batches, memoria controlada
codigos_novos: set[str] = set()

async def handle_catmat_batch(records: list[dict]) -> int:
    codigos_novos.update(r["codigo"] for r in records)
    return await repo.upsert(records)

total = await parse_catmat(catmat_path, on_batch=handle_catmat_batch)
logger.info("CATMAT: %d registros ingeridos", total)

# Detectar removidos (apenas acumulou strings, nao dicts completos)
codigos_ativos = set(await repo.list_codigos_por_tipo("CATMAT"))
removidos = codigos_ativos - codigos_novos
if removidos:
    n = await repo.marcar_inativo(list(removidos), "CATMAT")
    logger.info("CATMAT: %d registros marcados inativos", n)
```

---

### Dependencias a adicionar em `requirements.txt`

```
lxml>=5.0.0
```

`pandas`, `csv`, `zipfile`, `gc`, `tempfile` ja estao disponiveis.

---

### Criterios de aceite

- [ ] `parse_catmat(catmat_path, on_batch)` processa **162.919 registros** sem erro
- [ ] Pico de memoria **<= 64 MB** medido com `tracemalloc`
- [ ] Nenhum registro tem `codigo_ncm = "-"` — deve ser `None`
- [ ] Todos os registros tem `tipo = "CATMAT"` e `status = "ativo"`
- [ ] O CSV temporario em `/tmp` e **deletado ao final**, mesmo em excecao
- [ ] Arquivo inexistente levanta `FileNotFoundError` com mensagem clara
- [ ] `on_batch` e chamado **82 vezes** com `batch_size=2000`

### Teste de regressao de memoria

```python
import tracemalloc, asyncio
from pathlib import Path

async def test_memory_peak():
    tracemalloc.start()
    batches = []

    async def dummy_batch(records):
        batches.append(len(records))

    await parse_catmat(Path("catmat.xlsx"), on_batch=dummy_batch)

    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert peak / 1024 / 1024 < 64, f"Pico {peak/1024/1024:.1f} MB excede 64 MB"
    assert sum(batches) == 162919
    assert max(batches) == 2000
```

---

### Por que nao usar pandas.read_excel diretamente

`pandas.read_excel` nao suporta `chunksize` para arquivos xlsx. Ele carrega a planilha
inteira em memoria antes de retornar qualquer dado. Com 162k registros e strings longas
(media 80 chars por descricao), o pico chega a **162 MB** — inaceitavel em containers
de 128-256 MB.

### Por que CSV intermediario e nao processar direto do xlsx

O iterparse do xlsx precisa das shared strings carregadas em RAM para decodificar cada
celula. Com 343k strings unicas, isso ocupa 46 MB durante toda a fase 1. Converter para
CSV primeiro permite liberar esses 46 MB via `gc.collect()` antes de iniciar os batches.
Sem o CSV intermediario, a memoria maxima seria `46 MB + N MB por batch` sem a liberacao
limpa entre fases.

### O CATSER nao precisa dessa otimizacao

Com apenas **2.905 registros**, o CATSER pode usar `openpyxl` normalmente.
Esta task se aplica **exclusivamente ao CATMAT**.
