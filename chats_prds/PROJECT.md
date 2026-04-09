## Análise do problema

As planilhas CATMAT e CATSER chegam a centenas de milhares de registros. O desafio técnico principal é duplo: **busca textual fuzzy** (por descrição) e **lookup exato** (por código). Essas são naturezas de acesso completamente diferentes, por isso a arquitetura precisa de dois motores de dados.

---

## Stack recomendada

**PostgreSQL + Elasticsearch + Redis + FastAPI** — sua intuição estava correta. Veja a justificativa de cada peça:

**PostgreSQL** como *source of truth*. Todo registro vive aqui com todos seus campos: código, descrição, unidade de fornecimento, status ativo/inativo, tipo (CATMAT ou CATSER), timestamps de versão. É a base que o script de ingestão popula. A busca por código exato bate direto aqui com índice `UNIQUE` — resposta em sub-milissegundo. Se o Elasticsearch cair, o Postgres ainda entrega consultas simples.

**Elasticsearch** para busca por descrição. É onde essa arquitetura se diferencia de um `LIKE '%texto%'` no Postgres. O ES oferece análise linguística do português (stemming, remoção de stopwords), busca por relevância com scoring, tolerância a erros de digitação (`fuzziness`), e busca parcial por prefixo. Para descrições como "cadeira giratória ergonômica" ele vai retornar resultados relevantes mesmo com termos fora de ordem ou abreviados. Configure o index com o `brazilian` analyzer nativo do ES.

**Redis** como cache na frente da API. As buscas por código são altamente repetíveis (poucas dezenas de milhares de códigos, consultados repetidamente). Cachear o resultado com TTL de 1-6 horas elimina praticamente todo tráfego de leitura nos bancos para os lookups mais comuns.

**FastAPI** para a API. Rápido, tipado, geração automática de documentação OpenAPI, suporte nativo a async. Perfeito para esse volume.

---

## Os dois endpoints principais

```
GET /api/v1/items?q=cadeira+ergonomica&tipo=CATMAT&limit=20&page=1
```
→ Roteia para Elasticsearch, retorna lista rankeada por relevância com score, paginada.

```
GET /api/v1/items/{codigo}
```
→ Verifica Redis primeiro, se miss vai ao PostgreSQL com busca exata. Retorna 404 claro se não existir.

Campos de resposta sugeridos por item: `codigo`, `descricao`, `tipo` (CATMAT/CATSER), `unidade_fornecimento`, `status`, `score` (só na busca por descrição), `ultima_atualizacao`.

---

## Script de ingestão

O ponto mais sensível da arquitetura. Sugestão de fluxo:

1. **Detecção de mudança**: antes de baixar, verificar o `Last-Modified` via HTTP HEAD nas URLs das planilhas. Só processa se mudou.
2. **Download e parse**: `openpyxl` ou `pandas` para ler os `.xlsx`.
3. **Upsert no Postgres**: usando `INSERT ... ON CONFLICT (codigo) DO UPDATE` — preserva histórico, não duplica.
4. **Re-index no Elasticsearch**: após o upsert, sincroniza os registros alterados/adicionados via bulk API do ES. Registros removidos do governo devem ser marcados como `status=inativo`, não deletados — mantém integridade histórica.
5. **Invalidação do cache**: limpa Redis para os códigos alterados.
6. Rodar via **cron job semanal** (ou com checagem diária do `Last-Modified`).

---

## Conteineização e escalabilidade

Docker Compose para desenvolvimento local com todos os serviços. Em produção, cada componente escala independentemente: múltiplas instâncias FastAPI atrás do Nginx, Elasticsearch em cluster de 3 nós para resiliência, Postgres com réplica de leitura se o volume crescer.

---

## O que não precisa

Você não precisa de Kafka, filas assíncronas, ou GraphQL para esse caso de uso. O volume de dados é bem definido e o padrão de acesso é read-heavy com writes raros (só na ingestão). Manter simples é a escolha certa aqui.
