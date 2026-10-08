# Arquitetura — insta_kb

Três leituras do mesmo sistema: o que existe (estrutura), com que é feito
(stack) e como os dados correm (fluxo). Visão geral na
[home](index.md); detalhes operacionais no `HANDOFF.md` do repositório.

## Estrutura

```mermaid
graph TD
  subgraph interfaces[Interfaces — mesma função por baixo]
    mcp["mcp_server/server.py — 17 tools · streamable-http :8849"]
    api["api/main.py — 13 endpoints FastAPI · :8084"]
  end

  subgraph services[src/services]
    igctl["ig_control.py — start/stop do worker"]
    igimport["ig_import.py — import por link, prioridade alta na fila"]
  end

  subgraph core[src/core]
    facade["knowledge/knowledge.py — fachada"]
    ingest["knowledge/ingest.py — resumo+tutorial via LLM"]
    query["knowledge/query.py — busca híbrida + RAG"]
    export["knowledge/export.py — export .md"]
    contracts["contracts.py — pares *Ok | ErrResult"]
    config["settings/config.py — .env tipado"]
  end

  subgraph workers[src/workers]
    consumer["consumer.py — loop RabbitMQ"]
    igworker["ig_worker.py — orquestração"]
    media["media_download.py — baixa mídia"]
    text["text.py — documento de texto"]
    screen["screen.py — estado/progresso"]
  end

  subgraph infra[src/infra]
    db[("db — Postgres 16 + pgvector")]
    queue["queue — RabbitMQ (ig.saved + DLQ)"]
    ig["instagram — instagrapi"]
    llm["llm/client.py — Ollama (chat/embed/vision)"]
    systemone["llm/systemone.py — /v1/systemone (nimble:9b, decisão)"]
    trans["transcriber — faster-whisper"]
    dl["downloader — yt-dlp"]
    gpu["gpu_lock — 1 job por vez"]
    vault["vault — export Obsidian"]
  end

  mcp --> facade
  api --> facade
  mcp --> igctl
  mcp --> igimport
  igctl --> queue
  igimport -->|"priority=10, mesma fila"| queue
  queue --> consumer
  consumer --> igworker
  igworker --> media
  igworker --> text
  igworker --> screen
  igworker --> facade
  media --> trans
  media --> dl
  media --> ig
  text --> llm
  facade --> query
  facade --> ingest
  facade --> export
  query --> db
  ingest --> db
  ingest --> llm
  ingest -->|"_classificar: categoria/tipo/tags"| systemone
  trans --> gpu
  systemone --> gpu
  export --> vault
```

## Stack

```mermaid
graph LR
  subgraph docker["Docker — rede insta-kb-net"]
    pg["Postgres 16 + pgvector :5433"]
    rmq["RabbitMQ :5673 (mgmt :15673)"]
    oll["Ollama 0.40.0 — lfm2:24b · mxbai-embed-large · qwen2.5vl:7b · nimble:9b (/v1/systemone)"]
    api_c["api · uvicorn :8084"]
    mcp_c["mcp · streamable-http :8849"]
    wrk["worker · ig-worker"]
  end

  subgraph host[Host]
    uv["Python ≥ 3.14 + uv"]
    fm["fastmcp 4.0.11"]
    fa["FastAPI"]
    av["av==18.1.0 + faster-whisper 1.2.1"]
    ig["instagrapi + yt-dlp (fallback)"]
    pq["pre-commit: ruff · pyright strict · bandit · pip-audit"]
  end

  uv --> fm
  uv --> fa
  uv --> av
  uv --> ig
  uv --> pq
  fm --> mcp_c
  fa --> api_c
  mcp_c --> pg
  mcp_c --> rmq
  mcp_c --> oll
  api_c --> pg
  wrk --> rmq
  wrk --> oll
  wrk --> av
  wrk --> ig
```

## Fluxo

```mermaid
sequenceDiagram
  participant IG as Instagram
  participant S as ig_sync_saved
  participant L as ig_import_post (link)
  participant Q as RabbitMQ ig.saved
  participant W as ig-worker (GPU)
  participant K as core.knowledge
  participant DB as Postgres + pgvector
  participant U as MCP (17) / REST (13)

  IG->>S: posts salvos (instagrapi, dedup ig_pk)
  S->>Q: publica 1 msg por post (durable, priority=0)
  U->>L: ig_import_post(url) -- qualquer post, não só "salvos"
  L->>L: resolve ig_pk + idempotência (document_exists)
  L->>Q: publica 1 msg (priority=10 -- fura o backlog)
  L-->>U: {queued: true, ig_pk} -- não espera o processamento
  Note over Q: retry ×3 → ig.saved.dead (DLQ)
  Q->>W: consome um por vez (prioridade decide a ordem)
  W->>W: vídeo → faster-whisper / imagem → vision LLM (só descreve)
  W->>K: ingest_text (resumo + tutorial via lfm2:24b)
  K->>K: _classificar: categoria/tipo/tags via systemone (nimble:9b)
  K->>DB: chunks + embeddings (mxbai-embed-large)
  U->>DB: knowledge_search (RRF) / knowledge_ask (RAG)
  DB-->>U: resultados / resposta com fontes
  U->>DB: ig_import_status(ig_pk) -- poll até status="done"
```
