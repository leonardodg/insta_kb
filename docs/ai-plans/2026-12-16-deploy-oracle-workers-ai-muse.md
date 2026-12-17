# Plano revisado — insta_kb na Oracle com Workers AI e MCP para o Muse

- **Data:** 2026-12-16 (revisão do plano original gerado pelo OpenCode)
- **Status:** T0 aprovada; v1 (somente busca) aprovada para preparação. Cada tarefa só é executada após aprovação explícita.
- **Repo público:** este arquivo é publicado no GitHub. Ele **não** contém inventário da VPS (nomes de containers, portas internas, usuários admin, caminhos locais). Esses detalhes ficam numa nota privada fora do repositório. Comandos usam placeholders (`<PG_CONTAINER>`, `<PG_HOST_PORT>`, ...).
- `docs/ai-plans/` está em `exclude_docs` do `mkdocs.yml`: não vai para o GitHub Pages.

## 1. Regras que não mudam

1. Toda alteração na VPS é executada pelo Leonardo no terminal, incluindo envio de dumps/dados da máquina local.
2. Deploy 100% terminal. Proibidos: workflow de deploy, SSH da VPS no GitHub, cron/timer de deploy, Watchtower, self-update, `git pull`/`docker pull` automático.
3. GitHub Actions faz só CI, scans, build e publicação imutável da imagem no GHCR.
4. Segredos nunca em chat, Git, log ou imagem. Token de produção do Workers AI é gravado direto na VPS.
5. Modelo é configuração (env), nunca constante no código.
6. Kaggle, Colab e GCP não fazem parte do projeto.
7. Sem commit/push sem pedido explícito.
8. **Nenhum script avulso novo.** O que é necessário vira comando da CLI do projeto (`python -m app ...`, dentro da imagem), teste automatizado em `tests/` ou comando documentado no RUNBOOK. Um script de teste pode existir só temporariamente fora do projeto (ex.: `/tmp`), para validar algo, e depois é descartado: nunca é versionado, nunca entra na imagem e nunca vai para a VPS, para não deixar superfície vulnerável lá. Smoke de CI segue a mesma regra: comando inline no workflow ou teste automatizado. Os scripts antigos de `scripts/` (anteriores à 1A) ficam como estão, mas fora da imagem da nuvem.

## 2. Arquitetura da v1 (somente busca)

```text
Muse (nuvem da Meta, IP de origem variável)
  │ HTTPS + Authorization: Bearer <token>
  ▼
Nginx + Certbot  insta-kb.leodg.dev   (rate limit por IP = só anti-abuso)
  │ 127.0.0.1:8849
  ▼
insta-kb-mcp  (MCP_PROFILE=public: knowledge_search + kb_list_documents)
  │  auth: SHA-256 do token + compare_digest; limite por token na aplicação
  ├─► global_postgres existente: database/role insta_kb (FTS + pgvector)
  └─► Workers AI: bge-m3 só para embedding da consulta (falha → FTS)
```

- A **autenticação é o token**. O Muse não tem IP fixo: não há allowlist por IP. O rate limit do Nginx por IP é proteção contra abuso; o limite por token na aplicação protege contra uso excessivo de um token válido/vazado.
- A v1 **não** precisa de RabbitMQ, MinIO de mídia, worker, sync, mídia histórica, vault nem Instagram.

## 3. Fases, na ordem aprovada

| # | Fase | Executa | Esforço | Gate de aceite |
|---|---|---|---|---|
| T0 | Backup local verificado + higiene do repo público | Leonardo (local) + agente | 2–3 h | dump com SHA-256; restore em banco temporário com contagens iguais à origem; fila DLQ medida; plano sanitizado; `ai-plans/` fora do site |
| 1A | Código da v1 (detalhe na Seção 4) | agente | 3–4 d | gates verdes; testes HTTP de auth/allowlist; imagem ARM64 publicada e escaneada |
| 2A | Oracle só para busca: preflight, role/db, restore, MCP em loopback, re-embedding bge-m3 | Leonardo (VPS) | 0,5–1 d | `/healthz` 200 e `/mcp` 401 em loopback; contagens iguais; embeddings 100% bge-m3; nenhuma porta nova em `0.0.0.0` |
| 3 | Nginx + Certbot (cert primeiro, 443 depois) | Leonardo (VPS) | 0,5 d | HTTPS válido; 401 sem token; 404 fora de `/mcp` e `/healthz`; 429 por abuso |
| 4 | Conector no Muse + testes texto/áudio | Leonardo | 0,5 d | `tools/list` = exatamente as 2 tools; resposta < 15 s; funciona com o PC desligado |
| 5A | Backup noturno `pg_dump` → MinIO + teste de restore + Uptime Kuma | Leonardo + agente | 0,5 d | 2 backups + 1 restore verificado |
| IG-gate | Uma chamada autenticada ao Instagram a partir da Oracle | Leonardo | 1 h | decide se o worker pode rodar na Oracle |
| 1B | Código do worker: Qwen + Gemma (fallback/rajada), visão, Whisper remoto, ledger/budget, retry/backoff, sync incremental | agente | 3–4 d | gates verdes + smoke real Whisper (`python -m app models-smoke` na VPS) — **código pronto na branch `feat/v2-worker-cloud`, sem deploy** |
| 5B | vhost RabbitMQ, worker, timers de runtime (units de sistema), soak 3 dias | Leonardo | 1 d + 3 d | 3 syncs, posts novos processados, nada em DLQ por quota |
| 6 | Mídia (volume já expandido em 2026-12-16; ~102 GB livres), vault regenerado do banco, DLQ antiga, cutover e desligar Alienware | Leonardo + agente | 1–1,5 d + upload | runtime local desligado; tudo funcionando só na Oracle |

Decisões de produto continuam as mesmas (Qwen3.8 27B principal, Gemma 4 26B A4B com `enable_thinking=false` em rajada/fallback, Whisper large-v3-turbo, bge-m3, sync 1x/dia, mídia na VPS com cópia no HD). Só a ordem mudou: a v1 entrega busca pelo Muse sem depender de mídia, worker ou Instagram.

Removido da v1: staging separado (MCP é read-only e o rollback é trocar `IMAGE_TAG`), build amd64/QEMU (só ARM64 nativo), cadeia GLM/Llama, provenance OCI.

## 4. Fase 1A — tarefas

Todas com TDD, testes espelhando `tests/test_*.py`, mocks só na fronteira (HTTP/DB). Nenhum teste chama Cloudflare de verdade.

### 1A.1 Settings e dependências
- `src/core/settings/config.py`: `MCP_PROFILE` (`full` default | `public`), `MCP_AUTH_TOKEN_SHA256` (lista separada por vírgula, para rotação), `MCP_PUBLIC_MAX_TOP_K=10`, `MCP_PUBLIC_MAX_QUERY_CHARS=500`, `MCP_PUBLIC_SNIPPET_CHARS=700`, `MCP_PUBLIC_LIST_MAX=20`, `MCP_PUBLIC_RATE_PER_MIN=30` (por token); `EMBEDDING_PROVIDER` (`ollama` default | `workers_ai`), `WORKERS_AI_ACCOUNT_ID`, `WORKERS_AI_API_TOKEN`, `WORKERS_AI_BASE_URL`, `WORKERS_AI_EMBED_TIMEOUT`.
- Validação fail-closed: `public` sem hash válido (64 hex) → não sobe; `workers_ai` sem account/token → não sobe. Defaults locais inalterados.
- `pyproject.toml`: `faster-whisper` e `av` vão para o extra `local-gpu`; devcontainer passa a instalar com `--extra local-gpu`. Provar que `import mcp_server.server` funciona sem eles.
- `.dockerignore`: excluir `output/`, `downloads/`, `docs/`, `tests/`, `site/`, `.git`, `.env*`, `secrets/`, `*.dump`, `*.tar.gz`, `.pgdata*`, `.rabbitmq*`.

### 1A.2 Embeddings via Workers AI
- Novo `src/infra/llm/workers_ai.py`: `embed_batch(texts, model) -> list[list[float]]` (POST `/accounts/{id}/ai/run/{model}` com `{"text": [...]}`), httpx com timeout, retry curto só em 429/5xx/timeout, erros tipados (`WorkersAIAuthError` sem retry, `WorkersAIError`), validação de dimensão = `EMBEDDING_DIM`, nunca loga token.
- `client.embed` despacha por `EMBEDDING_PROVIDER`.
- Formato da resposta confirmado pelo smoke real da 2A (o teste usa fixture no formato documentado; ajustar se o smoke divergir).
- Smoke real: `python -m app embed-smoke` (CLI do projeto, `src/app/cli.py`): lê account/token só do ambiente, embeda 2 frases fixas e imprime apenas modelo, nº de vetores, dimensão e latência (nunca token, account id ou vetores). Roda **na VPS, na 2A**, no serviço `admin` com o token de produção que o Leonardo grava direto lá. O token temporário do bakeoff já foi apagado (2026-12-16).
- Token de produção recomendado: permissão só "Workers AI" da conta, com filtro de IP de cliente restrito ao IP público da VPS e data de expiração/rotação registrada.

### 1A.3 Busca resiliente
- `repository.search_documents(..., embedding_model)`: FTS sempre; perna vetorial em `try/except` (falha do embedder → só FTS, warning no log); perna vetorial filtrada por `Embedding.model == embedding_model` (impede misturar mxbai com bge-m3, que têm a mesma dimensão).
- Resultado informa `mode: "hybrid" | "fts"` (campo opcional em `SearchOk`).

### 1A.4 Re-embedding retomável
- `python -m app reembed` (CLI do projeto): dry-run por padrão ( mostra chunks pendentes, caracteres e estimativa de neurons), `--apply`, `--batch-size 50`, `--max-batches`. Atualiza só chunks cujo embedding não é do modelo alvo, uma transação por lote; retomável pela própria diferença de modelo; não apaga chunks.

### 1A.5 Perfil público do MCP
- Novo `src/mcp_server/auth.py`: `BearerHashVerifier(TokenVerifier)` — SHA-256 + `hmac.compare_digest` contra cada hash; `AccessToken` com `client_id` = prefixo do hash (nunca o token).
- **Implementado de forma mais forte que o planejado:** `src/mcp_server/public.py` é um `FastMCP` **separado** que só registra as 2 tools (allowlist por construção, não por tags) e roda com `python -m mcp_server.public`. O `server.py` (perfil full, sem auth) se recusa a subir com `MCP_PROFILE != full`.
- Em `public`: query vazia/longa rejeitada; `top_k` e `limit` clampados; snippets/summary truncados; **erros genéricos** (`"search unavailable"`) para o cliente, detalhe só no log (hoje `search failed: {e}` vaza texto de exceção); limite por token (janela deslizante em memória).
- `/healthz` (`custom_route`) sem auth, responde só `{"status":"ok"}`.
- Testes HTTP contra `mcp.http_app()`: `/healthz` 200 sem token; `/mcp` sem token e com token errado → 401; token certo → `tools/list` com **exatamente** as 2 tools; rotação com 2 hashes; clamps; erro genérico; limite por token → erro; `full` mantém comportamento atual.

### 1A.6 Imagem slim ARM64
- `Dockerfile.cloud` multi-stage (`python:3.14-slim`), `uv sync --frozen --no-dev` sem o extra `local-gpu`, só `src/`, `migrations/`, `alembic.ini` (sem `scripts/` nem pip); usuário não-root UID 10001; `HEALTHCHECK` em `/healthz`. Meta < 800 MB. Sem ffmpeg na v1 (entra na 1B).

### 1A.7 CI/CD
- `ci.yml`: `permissions: contents: read`, `timeout-minutes`, `persist-credentials: false`, actions fixadas por SHA, `uv sync --frozen`, gates atuais + scan de segredo no repositório.
- `release.yml` (push em `main` + manual): runner nativo `ubuntu-24.04-arm`; build; smoke `import mcp_server.server`; gate de tamanho; Trivy CRITICAL/HIGH (`ignore-unfixed`, `exit-code 1`); SBOM; push `ghcr.io/leonardodg/insta_kb:sha-<commit>` com `packages: write` só no job de publicação. Sem deploy, sem SSH.
- `zizmor` auditando os workflows; `dependabot.yml` para uv, actions e docker.

### 1A.8 Modelos de deploy versionados (sem segredos/IPs) — feito
- `deploy/oracle/compose.yml`: serviço `mcp` (`image: ...:${IMAGE_TAG:?}`, `127.0.0.1:8849`, `read_only`, `tmpfs /tmp`, `cap_drop: [ALL]`, `no-new-privileges`, `pids_limit`, limites de memória/CPU, rotação de log) e serviço `admin` (profile, só one-off, para re-embedding e `alembic current`).
- **Mudanças em relação ao rascunho:**
  - Postgres alcançado pela **rede Docker externa** do container compartilhado (`PG_NETWORK`), não por `host-gateway`: um Postgres publicado só em `127.0.0.1` do host não é alcançável via `host-gateway`.
  - **Duas roles:** `insta_kb_ro` (somente leitura, `default_transaction_read_only`, `statement_timeout 5s`), usada pelo MCP público; `insta_kb` (dona), usada só pelo `admin`.
  - Senhas definidas com `\password`: nada em texto puro em log ou histórico.
- `deploy/oracle/sql/` (roles, grants, rollback, contagens), `app.env.example`/`admin.env.example` (`DATABASE_URL` completo, ver armadilha no HANDOFF), `nginx/` (zonas `ikb_*` em `conf.d`, etapa 80, etapa 443; ambas validadas com `nginx -t`), `RUNBOOK.md` (2A, 3, release/rollback, rotação de token, emergência).
- Checagem ponta a ponta (401, `tools/list`, uma busca): comandos `curl` documentados no RUNBOOK, com o token lido por `read -s` e passado pelo stdin (`-H @-`). Sem script versionado.
- Smoke da imagem no CI: passos inline no `release.yml` (imports, CLI, não-root, nada proibido em `/app`, fail-closed, `/healthz` 200 e `/mcp` 401).

### 1A.9 Documentação
- `docs/HANDOFF.md` e `docs/ARQUITETURA.md`: perfil público, rotação de token, provider de embeddings.

## 4B. Fase 1B (v2) — o que foi feito

Branch `feat/v2-worker-cloud`, criada a partir da v1. Só entra depois que o
Leonardo validar a v1. Os comandos estão em `deploy/oracle/RUNBOOK.md`,
seção v2.

- **LLM:** `chat_completion` (endpoint OpenAI-compatível) com principal e
  fallback, rajada por tamanho de fila e thinking desligável por modelo.
  Os IDs vêm de settings.
- **Visão** (`VISION_PROVIDER=workers_ai`), **Whisper remoto**
  (`TRANSCRIBER_PROVIDER=workers_ai`, ffmpeg em pedaços) e **classificação
  por LLM** (`CLASSIFIER_PROVIDER=llm`).
- **Ledger e budget:** tabela `ai_usage` (migration `b7c2e4a91f03`) e
  budget diário. Quota esgotada devolve a mensagem para a fila, sem DLQ, e
  pausa o consumo até 00:00 UTC.
- **Sync incremental** com parada em `ig_pk` conhecidos, e CLI
  `sync-saved` (dry-run por padrão), `usage` e `models-smoke`.
- **Imagem e deploy:** `Dockerfile.cloud --target worker` (ffmpeg estático);
  job `worker-build-scan` no `release.yml` (smoke, gate < 1200 MB, Trivy,
  SBOM; publica `worker-sha-<commit>` só na `main`); `compose.yml` com os
  serviços `worker` (profile `worker`) e `sync` (profile `ig`);
  `worker.env.example`, `ig.env.example`; `sql/03_worker_role.sql`
  (`insta_kb_rw`) e `98_rollback_worker.sql`; `systemd/insta-kb-sync.*`.
- **A confirmar com o Leonardo:** o thinking do Qwen (o padrão no código é
  desligado nos dois modelos, e cada modelo tem sua flag) e se o timer
  diário de sync é aceito como job de **execução** (ele não faz deploy).

## 5. Correções ao tutorial original (já incorporadas ao RUNBOOK da 1A.8)

- Nginx: emitir certificado com `certbot certonly --webroot` usando só o bloco :80; adicionar o bloco :443 depois (antes o `nginx -t` falhava). `limit_req_status` dentro do `location /mcp`, nunca no contexto `http` (mudaria o comportamento dos outros sites). Conferir `nginx -v` (`http2 on;` exige ≥ 1.25.1).
- Senhas: `openssl rand -hex 32` (sem `+`, `/` ou `=` em URLs).
- Release/rollback: `state/current.env` e `state/previous.env` com `IMAGE_TAG`, `docker compose --env-file ...`; confirmação digitada sem `exit` (que derrubaria a sessão SSH).
- Preflight: testar se um container alcança o Postgres do host (`pg_isready` via `host-gateway`) antes de montar a stack.
- Timers da 5B: units de sistema com `User=` (ou `loginctl enable-linger`), porque `systemctl --user` não roda sem sessão.
- GHCR: o primeiro push cria o pacote privado; tornar público uma vez na UI para a VPS puxar sem token.

## 6. Riscos residuais

| Risco | Tratamento |
|---|---|
| Instagram bloquear a conta/IP da Oracle (já houve 429 persistente) | IG-gate antes da 1B; sessão usada só na Oracle; sync incremental; sem paralelismo |
| Token do Muse vazar | hash na VPS, rotação por 2 hashes, limite por token, só leitura |
| Quota Workers AI por conta | confirmar plano Free/Paid; busca cai para FTS se embedding falhar |
| Wheels cp314/aarch64 | build ARM nativo no CI pega antes da VPS |
| Co-tenancy no Postgres compartilhado | role sem superuser, `CONNECTION LIMIT`, `statement_timeout` |
| Disco da VPS para mídia | volume expandido (~102 GB livres vs ~38,7 GB de mídia); reconferir `df` antes do `rsync` na Fase 6 |
| Smoke real do bge-m3 sem token de teste | smoke roda na VPS na 2A com o token de produção; até lá a 1A usa fixture no formato documentado |
