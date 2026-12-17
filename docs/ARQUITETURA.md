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

## Deploy v1: busca pública na Oracle

A v1 na nuvem é **só busca**. O processamento (worker, Instagram, Whisper,
LLM) continua local até a fase 1B. Um agente externo (o Muse) chama o MCP
pela internet com um token Bearer.

```mermaid
flowchart LR
  muse["Agente externo<br/>(IP variável)"] -- "HTTPS 443 + Bearer<br/>(DNS only)" --> ngx["Nginx do host<br/>limite por IP (anti-abuso)<br/>só /mcp e /healthz"]
  ngx -- "127.0.0.1:8849" --> mcp["insta-kb-mcp<br/>MCP_PROFILE=public<br/>2 tools read-only"]
  mcp -- "role somente leitura" --> pg[("Postgres compartilhado<br/>database insta_kb + pgvector")]
  mcp -- "embedding da consulta" --> wai["Workers AI<br/>@cf/baai/bge-m3"]
  admin["admin (one-off)<br/>re-embedding"] -- "role dona" --> pg
  admin --> wai
  gha["GitHub Actions<br/>build ARM64 + scan"] -- "sha-&lt;commit&gt;" --> ghcr[("GHCR")]
  ghcr -. "pull MANUAL (RUNBOOK)" .-> mcp
```

- **Dois entrypoints e nenhuma mistura.** `mcp_server.server` é o perfil
  completo, sem auth, só para uso local, e se recusa a subir com
  `MCP_PROFILE` diferente de `full`. `mcp_server.public` é outro `FastMCP`,
  que registra **só** `knowledge_search` e `kb_list_documents`: a allowlist
  vem da construção, não de filtro por tag.
- **Auth.** O servidor guarda só o SHA-256 do token
  (`MCP_AUTH_TOKEN_SHA256`) e compara com `hmac.compare_digest` contra todos
  os hashes permitidos. Vários hashes separados por vírgula permitem
  rotacionar sem downtime. Sem hash válido, o processo não sobe.
- **Limites.** Por IP no Nginx (anti-abuso) e por token na aplicação
  (`MCP_PUBLIC_RATE_PER_MIN`). `top_k`, tamanho da consulta e da listagem são
  limitados, e os trechos são truncados. Erros internos viram mensagens
  genéricas; o detalhe fica só no log.
- **Embeddings.** `EMBEDDING_PROVIDER` (`ollama` ou `workers_ai`) e
  `EMBEDDING_MODEL` são configuração. A busca filtra os vetores pelo modelo
  configurado, porque mxbai e bge-m3 têm 1024 dimensões e se misturariam sem
  erro. Se o embedder falhar, a busca segue só com FTS e responde
  `mode: "fts"`.
- **Imagem.** `Dockerfile.cloud` gera uma imagem ARM64 slim (sem o extra
  `local-gpu`), com UID 10001 e sem segredos. O CI testa a imagem com
  filesystem read-only e sem capabilities, roda Trivy e gera SBOM. A
  publicação acontece só na `main`, com tag imutável.
- **Borda.** O insta-kb fica fora do proxy da Cloudflare (DNS only) e é
  atendido direto na 443: o Bot Fight Mode do plano Free bloqueava o cliente
  de API do Muse com 403 e não aceita exceção. Os outros sites da VPS seguem
  só via Cloudflare; como o ufw passou a abrir a 443 para todos, quem fecha
  a conexão direta neles é o Nginx (`origem-cloudflare.conf` +
  `snippets/somente-cloudflare.conf`, código 444, testado sobre o IP da
  conexão, imune a header falso). Compensações da exposição direta (Bearer
  por hash, limites por IP e por token, fail2ban opcional, logs sem
  `Authorization`, IP de origem visível) estão no RUNBOOK, Fase 3B.
- **Deploy.** Os modelos ficam em `deploy/oracle/` (compose, SQL, Nginx em
  etapas) e o passo a passo, com rollback, em `deploy/oracle/RUNBOOK.md`.
  Todo comando na VPS é manual.

## Deploy v2: worker de processamento na Oracle

A v2 leva o processamento para a nuvem **sem GPU**: o worker chama o Workers
AI para LLM, visão e Whisper. A v2 só é implantada depois que a v1 é validada.
O que autentica no Instagram depende do IG-gate (arquivo `ig.env` na VPS).

```mermaid
flowchart LR
  timer["systemd timer 1x/dia<br/>(só após IG-gate)"] --> sync["sync (one-off)<br/>python -m app sync-saved --apply"]
  sync -- "sessão (ig.env)" --> ig["Instagram"]
  sync -- "só ig_pk novos" --> mq[("RabbitMQ<br/>vhost /insta_kb")]
  mq --> wk["insta-kb-worker<br/>ffmpeg + Workers AI"]
  wk -- "LLM principal → fallback<br/>visão · Whisper · bge-m3" --> wai["Workers AI"]
  wk -- "role insta_kb_rw<br/>documentos + ledger ai_usage" --> pg[("Postgres<br/>insta_kb")]
  wk -. "budget esgotado / quota:<br/>nack(requeue) + pausa até 00:00 UTC" .-> mq
```

- **Modelos são configuração.** `LLM_MODEL` (principal), `LLM_FALLBACK_MODEL`,
  `VISION_MODEL` e `WHISPER_REMOTE_MODEL` vêm do `worker.env`; o código não
  fixa ID nenhum. `LLM_THINKING`/`LLM_FALLBACK_THINKING` (padrão `false`)
  viram `chat_template_kwargs.enable_thinking`, e blocos `<think>` são
  removidos da resposta.
- **Fallback e rajada.** O cliente tenta o principal e, se ele falhar (erro
  da API ou JSON inválido), tenta o fallback. Erro de credencial ou de quota
  **não** troca de modelo, porque ambos são da mesma conta. Com a fila em
  `LLM_BURST_QUEUE_THRESHOLD` ou mais mensagens, o fallback vira o primeiro.
  O modelo que de fato respondeu fica gravado no documento.
- **Ledger e budget.** Cada chamada paga emite um `UsageEvent` (tipo, modelo,
  tokens, segundos de áudio, neurons **estimados** pelas tarifas de
  `WORKERS_AI_NEURON_RATES`). O worker grava o evento na tabela `ai_usage`,
  junto com o `ig_pk` em processamento. Antes de cada mensagem, o worker
  soma o gasto desde 00:00 UTC. Se o gasto passou de
  `WORKERS_AI_DAILY_NEURON_BUDGET`, ou se a Cloudflare respondeu quota
  esgotada no meio do processamento, a entrega volta para a fila com
  `nack(requeue)`, sem contar tentativa e **sem DLQ**. O consumo pausa
  (`basic_cancel`) até o reset e é retomado por `call_later`. Um
  `stop`/`start` manual cancela a retomada agendada.
- **Whisper remoto.** `infra/transcriber/remote.py`: o `ffprobe` lê faixa de
  áudio e duração, e o `ffmpeg` corta o áudio em pedaços de
  `WHISPER_CHUNK_SECONDS` (mp3 mono 16 kHz, 32 kbps). Cada pedaço vai em
  base64, e os tempos dos segmentos são deslocados para o tempo absoluto.
  A saída tem o mesmo formato do faster-whisper local.
- **Classificação.** Com `CLASSIFIER_PROVIDER=llm`, o mesmo vocabulário
  fechado do systemone vai num prompt JSON. Valores fora da lista são
  descartados ou viram `outros`, e uma falha vira "sem classificação".
- **Sync incremental.** `ig_sync.sync_saved_incremental` lê cada coleção do
  mais novo para o mais antigo e **para** depois de `IG_SYNC_STOP_AFTER_KNOWN`
  `ig_pk` já conhecidos seguidos, ou no teto de `IG_SYNC_MAX_PAGES`. Um post
  publicado na mesma rodada por outra coleção não conta para a parada.
  Erro de requisição (429, sessão) para a rodada inteira.
- **Sem sessão, sem Instagram autenticado.** Sem `IG_SESSIONID`,
  `default_download` nem constrói o cliente instagrapi. O `ig.env` é
  opcional para o worker e obrigatório para o `sync`.
- **Imagem.** `Dockerfile.cloud --target worker` usa a mesma base do MCP,
  mais `ffmpeg`/`ffprobe` **estáticos** (o pacote do Debian traria LLVM,
  mesa e z3). `/data` é um volume com dono `app`. Sem configuração, o worker
  sai com código 2 (fail-closed) antes de tocar fila ou banco.
