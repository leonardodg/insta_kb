# Data model — insta_kb

Fonte da verdade: `src/infra/db/models.py` (modelos declarativos). Não há
Alembic/migrations neste projeto — o schema é criado direto do
`Base.metadata`, então o modelo declarativo É o schema, sem segunda fonte
pra cruzar. Lido em 2026-10-08.

## Diagrama (gerado do schema real acima)

```mermaid
erDiagram
    DOCUMENTS ||--o{ CHUNKS : "cascade delete"
    CHUNKS ||--o| EMBEDDINGS : "cascade delete"

    DOCUMENTS {
        int id PK
        string type
        text source_url
        string ig_pk
        string platform
        text title
        string language
        text transcription_text
        text summary
        text tutorial
        text objectives
        json tags
        text raw_file_path
        string llm_provider
        string llm_model
        datetime created_at
    }
    CHUNKS {
        int id PK
        int document_id FK
        text chunk_text
        int chunk_index
    }
    EMBEDDINGS {
        int id PK
        int chunk_id FK "unique"
        string model
        vector vector
    }
```

## Tabelas, campo a campo

### `documents`

| Campo | Tipo | Nota |
|---|---|---|
| `id` | `int`, PK | |
| `type` | `string(20)` | `"text"`/`"video"`/`"audio"`/`"image"`/`"document"` — não é enum de banco, é convenção de código |
| `source_url` | `text`, null | URL de origem (Instagram/YouTube/podcast); `None` para texto manual |
| `ig_pk` | `string(64)`, null | PK do post no Instagram — usado pra dedup (`document_exists`) |
| `platform` | `string(50)`, null | `"instagram"`/`"youtube"`/`"podcast"`/`"manual"`/`"obsidian"` |
| `title` | `text`, null | |
| `language` | `string(10)`, null | código de idioma (`"pt"`, etc.) |
| `transcription_text` | `text`, null | material bruto (transcrição/descrição/corpo markdown) — é o que vira `state` do systemone em `_classificar` |
| `summary` | `text`, null | gerado pelo `lfm2:24b` (`generate_structured`) |
| `tutorial` | `text`, null | idem |
| `objectives` | `text`, null | idem, `\n`-joined |
| `tags` | `json`, null | **lista de strings livre, SEM schema próprio** — é aqui que vivem 3 convenções de prefixo por código, não por coluna: `categoria:<valor>`, `tipo:<valor>` (`core/knowledge/ingest.py`, via systemone) e `colecao:<nome>` (`workers/ig_worker.py`, nome da coleção do Instagram). Ver "Convenções de tag" abaixo. |
| `raw_file_path` | `text`, null | arquivo de mídia preservado em disco, se houver |
| `llm_provider`/`llm_model` | `string`, null | proveniência do `summary`/`tutorial` (o modelo generativo) — **não registra qual modelo decidiu categoria/tipo/tags** (gap conhecido, ver nota) |
| `created_at` | `datetime` | `server_default=func.now()` |

**FK declarada**: nenhuma em `documents` (é a raiz).

### `chunks`

| Campo | Tipo | Nota |
|---|---|---|
| `id` | `int`, PK | |
| `document_id` | `int`, **FK declarada** `documents.id`, `ON DELETE CASCADE` | |
| `chunk_text` | `text` | pedaço do documento, ~700 chars com overlap (`chunk_text()` em `repository.py`) |
| `chunk_index` | `int` | posição do chunk dentro do documento |

### `embeddings`

| Campo | Tipo | Nota |
|---|---|---|
| `id` | `int`, PK | |
| `chunk_id` | `int`, **FK declarada** `chunks.id`, `ON DELETE CASCADE`, `unique` | 1:1 com `chunks` (um embedding por chunk) |
| `model` | `string(100)` | nome do modelo de embedding (`mxbai-embed-large`) |
| `vector` | `pgvector.Vector(EMBEDDING_DIM)` | `EMBEDDING_DIM` vem de `settings.EMBEDDING_DIM` |

## Convenções de tag (não são colunas, são prefixo de string dentro de `tags`)

Achado ao revisar a entrega do classificador systemone (2026-10-08): três
decisões diferentes compartilham a MESMA coluna JSON, cada uma com seu
prefixo, nenhuma com validação de schema:

| Prefixo | Quem escreve | Vocabulário |
|---|---|---|
| `categoria:<valor>` | `core/knowledge/ingest.py:_classificar` (systemone) | `CATEGORIA_CANDIDATAS`, fixo, 13 valores |
| `tipo:<valor>` | idem | `TIPO_CANDIDATAS`, fixo, 7 valores |
| `colecao:<nome>` | `workers/ig_worker.py:process_message` | livre — nome da coleção do Instagram do usuário, sem normalização |
| (sem prefixo) | `_classificar` (tags) ou frontmatter YAML (`ingest_markdown`) | `TAGS_CANDIDATAS` fixo (via systemone) OU livre (frontmatter) |

**Achado de qualidade de dado, histórico, não corrigido**: antes desta
entrega, categoria vinha do modelo generativo sem vocabulário sempre
fechado — o banco tem 38 valores distintos de `categoria:*` anteriores a
2026-10-08, com duplicata de acento/caixa (`"Receitas"`/`"receitas"`) e
subtipo usado como categoria (`"biscoitos"`). Ver
`docs/VOCABULARIO_CANDIDATO_2026-10-07.md` para a mineração completa.

**Gap conhecido**: não há coluna para registrar qual modelo decidiu
categoria/tipo/tags (`llm_provider`/`llm_model` só cobre o resumo/tutorial
generativo). Se isso vier a importar (ex.: comparar decisões de
`nimble:9b` vs. uma troca futura de modelo), precisa de coluna nova.
