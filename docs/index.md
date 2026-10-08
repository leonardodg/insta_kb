# Insta Knowledge Base

Everything you save on Instagram, turned into a searchable, local knowledge
base. No cloud, no manual steps: a durable queue picks the post up, a worker
transcribes/describes it, a local LLM documents it, and it lands in Postgres
+ pgvector — searchable by keyword, by meaning, or by asking a question in
plain language.

## Where to start

- **[Arquitetura](ARQUITETURA.md)** — structure, stack and data-flow diagrams
  (Mermaid).
- **[Data model](data-model/README.md)** — ER diagram and field-by-field
  reference for `documents`/`chunks`/`embeddings` (Alembic-managed).
- **[Repositório](https://github.com/leonardodg/insta_kb)** — README with the
  quick start, the 17 MCP tools and the 13 REST endpoints.

## Interfaces

| Surface | Port | What it is |
|---|---|---|
| MCP (streamable-http) | `:8849` | 17 tools for an AI agent — `.mcp.json` |
| REST (FastAPI) | `:8084` | 13 endpoints, Swagger at `/docs`, ReDoc at `/redoc` |

Both are thin wrappers over the same `core.knowledge` functions.
