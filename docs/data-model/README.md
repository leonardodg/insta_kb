# Data model — insta_kb

Fonte da verdade: `src/infra/db/models.py` (modelos declarativos) +
`migrations/versions/` (Alembic — configurado em 2026-10-08, ver
`docs/HANDOFF.md`). O schema real é gerido por migração desde então;
mudanças passam por `alembic revision --autogenerate` + `alembic upgrade
head`, nunca `ALTER TABLE` direto (ver README, seção "Database
migrations"). `alembic check` falha se `models.py` e o banco real
divergirem — é a garantia de que este diagrama não fica obsoleto sem
avisar. Atualizado em 2026-10-08 (colunas de engajamento + índices reais
que faltavam no diagrama).

## Diagrama (gerado do schema real acima)

```mermaid
erDiagram
    DOCUMENTS ||--o{ CHUNKS : "cascade delete"
    CHUNKS ||--o| EMBEDDINGS : "cascade delete"

    DOCUMENTS {
        int id PK
        string type
        text source_url
        string ig_pk "indexed"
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
        datetime created_at "NOT NULL"
        string creator
        int views
        int likes
        int comment_count
        float duration_seconds
        datetime published_at
    }
    CHUNKS {
        int id PK
        int document_id FK
        text chunk_text "GIN tsvector index"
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
| `ig_pk` | `string(64)`, null, **índice btree** (`ix_documents_ig_pk`) | PK do post no Instagram — usado pra dedup (`document_exists`/`get_document_by_ig_pk`), toda ingestão filtra por isso |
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
| `created_at` | `datetime`, **NOT NULL** | `server_default=func.now()` — data da INGESTÃO, não do post (ver `published_at`) |
| `creator` | `string(255)`, null | `username` de quem postou (Instagram) — capturado por `ig_sync.to_messages`, nunca exigiu chamada nova. Adicionado 2026-10-08. |
| `views` | `int`, null | `play_count` (padrão, reels/vídeo) ou `view_count` (fallback, IGTV) do instagrapi. Adicionado 2026-10-08. |
| `likes` | `int`, null | `like_count` do instagrapi. Adicionado 2026-10-08. |
| `comment_count` | `int`, null | `comment_count` do instagrapi. Adicionado 2026-10-08. |
| `duration_seconds` | `float`, null | `video_duration` do instagrapi — `None` pra imagem/carrossel sem vídeo. Adicionado 2026-10-08. |
| `published_at` | `datetime`, null | data em que o POST foi publicado (`taken_at` do instagrapi) — diferente de `created_at`. Adicionado 2026-10-08. |

Os seis campos de engajamento nunca são preenchidos retroativamente em
documentos já existentes antes de 2026-10-08 — `NULL` significa "não
capturado", não "zero".

**FK declarada**: nenhuma em `documents` (é a raiz).

### `chunks`

| Campo | Tipo | Nota |
|---|---|---|
| `id` | `int`, PK | |
| `document_id` | `int`, **FK declarada** `documents.id`, `ON DELETE CASCADE` | |
| `chunk_text` | `text`, **índice GIN funcional** (`ix_chunks_text_tsv`, `to_tsvector('portuguese', chunk_text)`) | pedaço do documento, ~700 chars com overlap (`chunk_text()` em `repository.py`) — o índice é o que faz a busca por palavra-chave (`repository.search_documents`) não ser full scan |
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
