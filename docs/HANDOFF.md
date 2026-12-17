# insta_kb — handoff, atualizado 2026-12-17

Este arquivo guarda o **estado**: o que já foi migrado/implementado, o que
está rodando, o que falta, os bugs já encontrados e corrigidos, e as decisões
tomadas com o usuário. As regras permanentes de projeto (quando existirem)
devem ir para um `CLAUDE.md` na raiz — ainda não criado.

Plano original desta migração (todas as fases e decisões):
`~/.claude/plans/task-notification-task-id-a46236a77511d-valiant-cray.md`.
Ver também `/home/leodg/tools-local/minimax-video-factory/docs/HANDOFF.md`,
seção "EM ANDAMENTO 2026-10-06", para o lado que ainda falta limpar no
projeto de origem.

## 🔄 2026-12-17: v2 (fase 1B) — worker na nuvem, branch `feat/v2-worker-cloud`

Criada a partir da v1. Não há merge nem deploy: a v2 espera o Leonardo
validar a v1 na VPS. O resumo está no plano (seção 4B), a arquitetura em
`ARQUITETURA.md` ("Deploy v2") e os comandos no RUNBOOK (seção v2).

- **Pontos de atenção:**
  - Os IDs dos modelos e as tarifas são preenchidos no `worker.env` a
    partir do catálogo da conta (RUNBOOK v2.1).
  - Os neurons do ledger são **estimativa**: compare com o painel da
    Cloudflare.
  - O RabbitMQ precisa de permissão de escrita em `amq.default`, porque o
    código publica pela exchange padrão.
  - O `/data` do worker é criado na imagem com dono `app` (sem isso, o
    volume nomeado nasceria root).
- **Correção de comportamento:** sem `IG_SESSIONID`, `default_download` não
  constrói mais o cliente instagrapi. Antes ele chamava `login("")` e
  fazia uma requisição inútil ao Instagram.
- **Não validado localmente:** a execução real do SQL das roles num
  Postgres descartável, porque o container de teste não foi autorizado. O
  SQL da migration foi conferido offline (`alembic upgrade --sql`).

## 🔄 2026-12-16: v1 na Oracle — fase 1A (código) pronta, branch `feat/v1-busca-publica`

Plano: `docs/ai-plans/2026-12-16-deploy-oracle-workers-ai-muse.md`.
Ordem: T0 → **1A** → 2A → 3 → 4 → 5A → IG-gate → 1B → 5B → 6.

- **T0 feita:** o dump do banco local foi restaurado em banco temporário e
  as contagens bateram com a origem (3998 documentos, 16207 chunks, 16207
  embeddings). Achado: 1271 embeddings rotulados `fake-embed-test-v2`. A
  causa era o `reindex` gravar o modelo passado como rótulo e calcular o
  vetor com o modelo padrão. Corrigido em `core.knowledge.query.reindex`,
  com teste de regressão.
- **1A.1 a 1A.5:** settings do perfil público e do Workers AI;
  `faster-whisper`/`av` movidos para o extra `local-gpu`; cliente
  `infra/llm/workers_ai.py`; busca que cai para FTS se o embedder falhar
  (`mode`) e filtra vetores por modelo; re-embedding retomável (dry-run
  por padrão); `src/mcp_server/public.py` (2 tools read-only, Bearer
  por hash, limite por token, erros genéricos).
- **1A.6 a 1A.9:** `Dockerfile.cloud` com contexto em allowlist
  (`Dockerfile.cloud.dockerignore`); smoke da imagem inline no workflow;
  `release.yml` (ARM64 nativo, smoke, limite de 800 MB, Trivy, SBOM,
  publicação só na `main`); `ci.yml` com actions fixadas por SHA,
  `persist-credentials: false`, scan de segredos e zizmor; `dependabot.yml`
  com cooldown; `deploy/oracle/` (compose, SQL de roles, Nginx em duas
  etapas, RUNBOOK).
- **CLI do projeto (`python -m app`, `src/app/cli.py`):** `embed-smoke` e
  `reembed`, com testes em `tests/test_app_cli.py`. O console script `app`
  (antes um stub "hello") aponta para ela.
- **Regra (Leonardo, 2026-12-17): nenhum script avulso novo.** O que é
  necessário vira comando da CLI, teste automatizado ou comando documentado
  no RUNBOOK. Script de teste só temporário fora do projeto (ex.: `/tmp`),
  descartado depois: nunca versionado, nunca na imagem, nunca na VPS. Smoke
  de CI = passos inline no workflow ou teste. A imagem da nuvem não leva
  `scripts/`.
- **CI da `main` estava vermelho desde `c32f5a2`:** um bandit B608 antigo em
  `scripts/snapshot_classificacao.py` falhava o job, e com isso pip-audit e
  pytest não rodavam no GitHub. Corrigido trocando o SQL montado com
  f-string por `select()` do ORM.
- **Armadilha de config:** `DATABASE_URL` é montado na definição da classe
  `Settings`, então `POSTGRES_*` no ambiente **não** alteram a URL. Na VPS,
  o `app.env` traz o `DATABASE_URL` completo.
- **Pendências:** `av==18.1.0` foi yanked (corrupção de memória; a correção
  está na 18.1.1); a DLQ real ainda precisa ser medida; o smoke real do
  bge-m3 depende do token de produção, que o Leonardo grava na VPS na 2A.

## ✅ 2026-12-16: atualização de dependências (pip-audit 111 → 0)

O hook `pip-audit` estava bloqueando qualquer commit (111 vulnerabilidades
em 9 pacotes no lock de 2026-10-07). Atualizado com `uv lock
--upgrade-package`:

- `fastmcp` 4.0.11 → 4.2.10 (+ `fastmcp-slim`); removeu transitivos
  `authlib`/`keyring`/`jaraco-*`/`jeepney`/`secretstorage`.
- `pillow` 12.3.0 → 13.0.0 (exigiu `instagrapi` 3.0.20 → 3.2.26, APIs
  usadas conferidas por import: `collections`/`collection_medias`/
  `media_info`/`extract_media_v1`).
- `certifi` 2026.7.22 → 2026.11.20, `dnspython` 2.8.0 → 2.9.2,
  `filelock` 4.0.12 → 4.6.1, `joserfc` 1.7.5 → 1.8.0,
  `opentelemetry-*` 1.45.x/0.66b1 → 1.46.x/0.67b1, `virtualenv`
  21.14.5 → 21.18.1.
- `requires-python` passou de `>=3.14` para `>=3.14,<3.15`: o re-lock
  falhava porque `onnxruntime` (via `faster-whisper`) não tem wheels para
  Python 3.15. O projeto roda 3.14.
- **Atenção:** `uv` avisa que `av==18.1.0` foi yanked (correção em
  18.1.1); o pin foi mantido nesta leva (18.1.1 ainda não validado com
  `faster-whisper`).

Gates após a atualização: `pip-audit` sem vulnerabilidades, `pytest`
289 passed, `ruff`/`ruff format --check`/`pyright` limpos.

## ✅ 2026-10-25: MCP com `restart: unless-stopped` no devcontainer

O serviço MCP em `.devcontainer/docker-compose.yml` ganhou
`restart: unless-stopped` — se o container cair (ex.: OOM ou reinício do
host), sobe de novo sozinho em vez de ficar parado.

## ✅ 2026-10-10: vault `.md` completo, duração real, carrossel misto, `md_path` e prioridade 20

Leva de correções na ingestão/worker/import, com testes de regressão:

- **Vault/Markdown** (`core/knowledge/ingest.py`, `infra/vault/vault.py`,
  `core/knowledge/export.py`, `core/contracts.py`): o dict passado a
  `write_markdown_copy` não levava `objectives`/`ig_pk`/`llm_model`/
  `created_at`/`duration_seconds`/`media_kind` — todo `.md` saía com
  "## Objetivos" vazio e frontmatter `ig_pk:`/`llm_model:` em branco.
  Corrigido nos dois caminhos (`ingest_text` e `_save_document_with`).
  O caminho do `.md` agora é determinístico (`vault.markdown_path`) a
  partir de `created_at` (não `now()`), então regenerar um documento
  antigo sobrescreve o arquivo original em vez de duplicar com a data de
  hoje. Removido o placeholder `## Prompt de geração de vídeo`; imagem pura
  usa `## Material de origem`, vídeo/misto usa `## Transcrição completa`;
  frontmatter ganhou `media_kind` (distingue carrossel misto de vídeo puro,
  ambos com `type: video`), `duration_seconds` e `created_at`.
- **Resumo de vídeo**: prefixo de duração gerado por código
  (`"Vídeo de 2m05s. <resumo>"` via `_formatar_duracao`), sem depender do
  LLM acertar.
- **Worker** (`workers/ig_worker.py`): extraído
  `_transcribe_video_section`; carrossel misto (vídeo + imagem) agora
  transcreve o vídeo **e** descreve as imagens (antes um descartava o
  outro por completo); `duration_seconds` da transcrição
  (`faster_whisper`/`info.duration`) tem prioridade sobre o metadado do
  Instagram, que só vinha no caminho autenticado.
- **`ig_import_status`** (`services/ig_import.py`, `mcp_server/server.py`):
  devolve `md_path` quando o `.md` existe de fato em `VAULT_PATH`
  (recalculado via `vault.markdown_path`, sem coluna nova no banco).
- **Fila** (`infra/queue/queue.py`): `MAX_PRIORITY`/`IMPORT_PRIORITY`
  subiram de 10 para 20 — com ambos em 10, depois de vários imports a fila
  acumulou ~283 mensagens todas no nível 10 e um import novo ficava atrás
  do backlog (FIFO no mesmo nível). Fila local `ig.saved` já recriada com
  `x-max-priority: 20`.

→ **Plano de deploy Oracle/Workers AI/Muse (2026-12-16):**
`docs/ai-plans/2026-12-16-deploy-oracle-workers-ai-muse.md` (somente
planejamento; Fases 0–6 ainda não executadas).

## ⚠️ 2026-10-08: auditoria minimax→insta_kb -- 2 regressões de config achadas

Comparando `.env`/`.env.example` reais dos dois projetos (pedido do
usuário, depois de já termos achado o Alembic nunca inicializado):
**`IG_DELETE_AFTER_INGEST`** era `false` no minimax original (decisão
documentada lá: "mídia preservada... `existing_media()` responde 'já está
no disco?' antes de qualquer requisição") mas a extração pro insta_kb
semeou o `.env`/`.env-example` a partir do `.env.example` do minimax (que
tinha `=true` desatualizado), não do `.env` real — revertendo a decisão
silenciosamente. **Corrigido só no `.env` real (não versionado) de
`/home/leodg/localhost/insta_kb` e do worktree da feature** — `false`
agora. `.env-example` (template, versionado) deixado como estava a pedido
do usuário.

**`IG_WORKER_MIN_INTERVAL`** estava `0` aqui vs. `90` no minimax original
-- o próprio comentário no `.env` (preservado da migração) recomenda `90`
("duas varreduras completas numa hora já geraram 429"). Corrigido pra
`90`, mesmo padrão (só `.env` real, não commitado).

**Achado lateral durante a investigação**: a DLQ (`ig.saved.dead`) tinha 18
mensagens (`attempts: 3` cada) -- causa raiz real, confirmada no traceback
do worker: `instagrapi.exceptions.LoginRequired` — **`IG_SESSIONID` está
expirado**, não rate-limit. Afeta também `ig_import_post` (mesmo client
autenticado). Dump das 18 mensagens (sem removê-las da fila, só
`basic_get`+`nack requeue=True`) em
`output/dlq-investigacao-2026-10-08/dlq_dump.json`. Usuário decidiu seguir
sem renovar a sessão por agora; renovação (pegar `sessionid` novo do
navegador logado) fica pendente.

**Mudanças de `.env` só têm efeito depois de reiniciar o worker** —
não reiniciado ainda (container + processo no host rodando com o `.env`
antigo em memória).

## ✅ 2026-10-08: metadados de engajamento do post (views/likes/comments/
## duration/creator/data de publicação)

Colunas novas em `documents` (migração `86ae1c999810`, ver seção Alembic
abaixo): `creator`, `views`, `likes`, `comment_count`, `duration_seconds`,
`published_at`. Populadas a partir do `Media` do instagrapi -- zero
chamadas novas à API, já vinha tudo em mãos (`ig_sync.to_messages` extrai;
`process_message` repassa `message[...]` pro `meta` de `ingest_text`, que
grava no `DocumentDraft`). Vale pros dois caminhos (`ig_sync_saved` em
lote e `ig_import_post` por link), já que ambos passam por
`process_message`. Documentos antigos ficam `NULL` (sem backfill
retroativo). `published_at` é a data do POST (`taken_at`), diferente de
`created_at` (data da ingestão).

## ✅ 2026-10-08: `ig_import_post`/`ig_import_status` -- import por link

Branch `feature/ig-import-post`. 2 tools novas (15→17): importa 1 post por
link, publicando com prioridade na MESMA fila `ig.saved` (assíncrono, sem
disputar GPU com o worker); `ig_import_status` consulta o progresso.
`VAULT_PATH` ganhou default não-vazio (`output/vault`) -- vale pro sistema
inteiro, não só esta feature. Detalhe completo: `docs/superpowers/specs/
2026-10-08-ig-import-post-design.md` e `~/.claude/plans/
humble-crunching-lightning.md`. **Migração da fila (`x-max-priority`):**
feita localmente em 2026-10-10 junto com a subida de 10→20
(`MAX_PRIORITY`/`IMPORT_PRIORITY`); a fila local `ig.saved` já está com
`x-max-priority: 20` e em ambiente novo a fila já nasce com 20.
**Bugfix incluído nesta entrega:** `capa.jpg` (frame extraído por
`guardar_capa`, `workers/screen.py`) nunca entrava em `filepaths` do
`ProcessResult` -- `discard_media`/`IG_DELETE_AFTER_INGEST` apagavam o
vídeo mas nunca a capa, que sobrava em disco. `_build_video_document`
agora propaga `capa` até o `filepaths` do retorno de `process_message`.

**Tarefa futura registrada (não implementada):** persistir engajamento do
post (views/likes/comments/duration/creator/data de publicação) -- hoje só
`source_url`/`transcription_text` chegam ao banco.

## 🔄 2026-10-08: Alembic configurado (branch `feature/ig-import-post`)

`alembic>=1.13.0` estava no `pyproject.toml` desde a separação do projeto
(commit `49f7f68` ou antes) mas nunca foi inicializado -- sem `migrations/`,
sem baseline, schema real gerido só por `ALTER TABLE`/scripts manuais.
Agora: `migrations/env.py` lê `settings.DATABASE_URL`; baseline
(`86ae1c999810`) gerada contra um banco vazio e validada (`alembic check` →
"No new upgrade operations"), banco real marcado via `alembic stamp
--purge head` (sem rodar DDL nele, tabelas já existiam). **Achado no
processo:** dois índices reais (`ix_documents_ig_pk`, `ix_chunks_text_tsv`
GIN full-text, usado por `repository.search_documents`) e `documents.
created_at NOT NULL` nunca estavam refletidos em `infra/db/models.py` --
corrigido (índices viraram `index=True`/`Index(...)` nos models;
`created_at` alinhado via `ALTER TABLE ... SET NOT NULL`, sem risco, já era
sempre preenchido). Havia também uma `alembic_version` órfã (revisão
`'0002'`, provavelmente resto do Alembic do minimax-video-factory
original) -- removida pelo `--purge`. **Daqui pra frente: mudança de schema
sempre via `alembic revision --autogenerate` + `alembic upgrade head`,
nunca `ALTER TABLE` direto** (ver README, seção "Database migrations").

## 🔄 EM ANDAMENTO 2026-10-07: atualização completa (deps/Docker/MCPs/testes)

Plano mestre: `~/.claude/plans/vamos-atualizar-a-lista-groovy-sun.md` — cópias
versionadas em `docs/PLANO_ATUALIZACAO.md` (este repo) e no minimax-video-factory.
**Branch: `update/deps-2026-10`** (PR no fim). Execução inline, 10 tasks
(0-9), status da tabela no próprio plano.

| Task | Descrição | Status | Evidência |
|---|---|---|---|
| 0 | Commits pendentes + baseline + cópias do plano | ✅ | baseline `168 passed` (+9 no minimax); commits `e2095eb` (fail-soft+export), `9aaa257` (plano) |
| 1 | Deps insta_kb | ✅ | `av==18.1.0`, `instagrapi>=3.0.20`, `fastmcp>=4.0.11`, `fastapi[standard]>=0.142.2`; lock: uvicorn 0.54.0, ruff 0.16.10, pyright 1.1.414, pydantic 2.13.5; suíte 168 passed + smoke `decode_audio` OK; review "with fixes" aplicado (telemetry verificado, floor fastapi ajustado); commit `58e8093` |
| 2 | Deps minimax | ✅ | `fastmcp>=4.0.11`+`av==18.1.0` (pin novo); commits `715216e`+`83c8354` |
| 3 | ComfyUI v0.39.1 + nodes + pesos | ✅ | v0.39.1 + nodes atualizados + 3 pesos novos; render turbo validado; commit `ae944c1` (minimax) |
| 4 | Docker insta_kb (Parte B) | ✅ | venv isolado em `/opt/venv` (bf824e5+02140f1, achado real: `/app/.venv` quebrava o `.venv` do host); rede `insta-kb-net` + serviços `api`/`worker`/`mcp` (`984e03c`); Ollama fica no HOST (processo, não container) via `host.docker.internal`, coexistindo por ora com o que seria containerizado depois (decisão do usuário); `DATABASE_URL`/`RABBITMQ_URL` completas (não só `*_HOST` -- `Settings` não reflow a partir de env); comandos via venv direto, não `uv run`; `.mcp.json` → HTTP; worker containerizado validado com post real da fila (pausado/retomado por controle do usuário) |
| 5 | MCPs do OpenCode | ✅ | inventário + `.mcp.json`→HTTP (`streamable-http :8849`); testes reais desta sessão: **7 tools insta-kb** verdes com shapes exatos Ok/Err (skip documentado: `ig_worker_start/stop` com worker ativo, `knowledge_reindex` custosa — cobertas por unit); `MODELS_DIR` stale corrigido no `opencode.json` (restart do OpenCode pendente, ação do usuário) |
| 6 | Matriz de testes | ✅ | baselines 168+9 → **206+11**; suítes ×2 (pytest/ruff/pyright/bandit/pip-audit + `unit_privacy`); tools MCP exercitadas de verdade: insta-kb 7 + minimax remote 3 + uv stdio 2; `_uv_health` ok:false = MODELS_DIR stale (corrigido); incidente de render documentado no HANDOFF do minimax |
| 7 | Fila do insta_kb (329 msgs) | ✅ (drenando) | drenagem inicial 329→322 (7 ingests e2e, docs 3713→3719, 0 errors/0 dead); após o fix do Ollama containerizado a fila real drenou sozinha **322→193 ready** (snapshot da MCP `ig_queue_status`: 193 ready, 0 dead, 1 consumer ativo); pausável/retomável via `ig_worker_start`/`POST /ig/worker/start` |
| 8 | Documentação | ✅ | README sweep (136→206, FastMCP 4.x, portas 8085→8084, transporte HTTP do `.mcp.json`, seção Claude Code, av 18.1.0); `.env-example` limpo de restos do minimax; `mkdocs build --strict` verdes ×2; commits `53a92ae` (insta_kb) + `fe4fc82` (minimax) |
| 9 | Diagramas | ✅ | `docs/ARQUITETURA.md` (3 Mermaid: estrutura/stack/fluxo) + `docs/index.md` + `mkdocs.yml` + `.github/workflows/docs.yml` (build --strict + deploy Pages + assert sem fontes no artefato); link "Arquitetura" no README; render `<pre class="mermaid">` ×3 verificado; graphify não solicitado |
| 10 | Auditoria SOLID (avaliação) | ✅ | relatório `docs/SOLID_AUDIT.md` (314 l., 0 crítico); veredito **ciclo futura**; ver seção abaixo |

Regra de GPU durante toda a execução: 1 job (render/transcrição/Ollama) por
vez; `av==18.1.0` fixo nos 2 repos; nenhum download de peso sem OK.

### Task 7 (fila ig.saved) — drenagem proposital parcial, 2026-10-07

Decisão do usuário (pergunta do plano, Step 3): **parar após validar**, não
drenar tudo de uma vez — a fila pode ser retomada depois. A Task 7 consumia
"stack Docker (Task 4)/API (Task 4)", mas o caminho provado do HANDOFF
(`uv run python -m workers.ig_worker`, verificado em "Verificação
end-to-end" abaixo) funcionou sem a API 8084: **worker no host**, desvio
registrado. A outra sessão da Task 4 já adicionou `ffmpeg + cuda libs pro
worker` no devcontainer (`02140f1`) — na próxima rodada subir em container.

- **Pré-check de GPU:** ComfyUI segurava ~10 GB ociosos com modelos em
  cache; liberados via `POST :8188/free {"unload_models":true,...}`
  (VRAM 10668→908 MiB). Whisper `small` em cuda+fp16 coube de boa.
- **Execução 12:56:11→13:05:36** (~9 min): 7 posts e2e completos
  (download IG → whisper cuda ~11s → 2× Ollama → ingest KB), cadência
  ~70s/post, **0 erros, 0 dead**. Docs 3713→3719; total KB **3411**;
  doc mais recente com summary+tutorial+transcription (pipeline inteiro).
- **Parada:** `SIGTERM` no pid — graceful; unacked voltou p/ ready.
  Fila final: **322 ready, 0 unacked, 0 consumers, 0 dead.**
- **Retomar:** `cd ~/localhost/insta_kb && nohup uv run python -m
  workers.ig_worker > /tmp/opencode/ig_worker.log 2>&1 &` (GPU livre
  primeiro: conferir `nvidia-smi`; regra de 1 job GPU/vez — a fila drena
  ~6h30 e nesse período renders do minimax ficam em espera).
- Monitorar sem API: `rabbitmqctl list_queues name messages consumers`
  + `grep ingested /tmp/opencode/ig_worker.log` + MCP `ig_queue_status`.



- **`[tool.uv] environments = ["sys_platform != 'android'"]`** (desvio do
  plano, obrigatório): `instagrapi>=3.0.20` trava `pydantic==2.12.5` no
  marker Android, conflitando com `pydantic>=2.13.4` do projeto — o lock
  falhava para todo ambiente. Servidor Linux only; Android nunca é alvo de
  deploy. É a solução sugerida pelo próprio uv. Efeito: tentativa de
  resolver em Android falha alto em vez de silenciosamente.
- **Telemetry do FastAPI 0.142 (default-on) — decisão: manter o default.**
  Verificado em runtime nesta sessão: sem `OTEL_*` no ambiente,
  `app._native_telemetry.enabled()` → **False** (middleware nem cria spans,
  zero overhead por request) — `.env`/`.env.example`/shell não têm
  `OTEL_*`. Se alguém definir `OTEL_EXPORTER_OTLP_ENDPOINT` depois, é
  exatamente a intenção (exportar) que o auto_configure atende. Nenhuma
  mudança de código.
- **`fastapi[standard]>=0.142.2`** (floor ajustado após code review): o
  floor antigo `>=0.141.1` permitiria re-lock voltar para 0.141.1.
- **`uv.lock` revision 3→5** (novo campo `supported-markers`): qualquer
  imagem Docker/venv que consuma este lock precisa de **uv ≥ 0.12.x** —
  checar nos builds das Tasks 3/4.
- **`agent-detector`** entrou no venv via `fastapi-cloud-cli` (extra
  `fastapi[standard]`), não é importado pelo app, pip-audit limpo — se o
  next reviewer de supply-chain estranhar, é daí. Escape hatch:
  `fastapi[standard-no-fastapi-cloud-cli]`.

## ✅ Commit real em 2026-10-06: `a773f2c` em `migrate/instagram-kb-from-video-factory`

Primeiro commit de código de verdade do projeto (antes só tinha `app/main.py`
stub). Passou pelos 6 hooks do `pre-commit` de verdade pela primeira vez —
`ruff check`, `ruff format`, `pyright` (strict), `bandit`, `pip-audit` — porque
o hook estava **quebrado** até esta sessão: `.git/hooks/pre-commit` tinha um
path Python hardcoded de outro ambiente (`/home/appuser/.cache/uv/...`, de
dentro do devcontainer), então todo commit antes deste silenciosamente nunca
rodou os checks. `uv run pre-commit install` corrigiu o path para este host.

Isso revelou **497 erros de `pyright` strict**, 100% em testes/scripts (zero
em `src/`) — faltavam anotações de tipo em funções fake/mock usadas com
`monkeypatch.setattr` e em lambdas inline (que não aceitam anotação de
parâmetro em Python, por isso viraram funções nomeadas tipadas). Corrigidos
de verdade, não suprimidos — só 11 `reportPrivateUsage` (testes acessando
helpers internos do `ig_worker`/`repository` sem equivalente público) e 2
casos de lacuna do stub do `pika` levaram `# pyright: ignore` documentado.
`pip-audit` também pegou CVEs reais em `urllib3`/`virtualenv` — nenhum dos
dois é dependência direta do app (vêm do próprio `pre-commit`/`sentry-sdk`
transitivamente); `uv lock --upgrade-package urllib3 --upgrade-package
virtualenv` resolveu sem tocar em nada do app.

Estado final verificado: `uv run pytest -q` → 136 passed; `pyright` → 0
erros; `ruff`/`bandit`/`pip-audit` → limpos.

⚠️ **O commit está na branch `migrate/instagram-kb-from-video-factory`, não
`main`.** Decidir/confirmar quando mergear.

---

## O que é este projeto

Nasceu dentro do `minimax-video-factory` por acidente — um servidor MCP de
geração de vídeo foi acumulando um segundo domínio inteiro: uma base de
conhecimento com RAG sobre posts salvos do Instagram (resumo, transcrição,
tutorial, busca semântica) alimentada por um pipeline de sincronização
assíncrono. Este repo é esse domínio, **extraído e implementado de verdade**
(os esqueletos antigos de `insta_kb`/`insta_brain` eram só stubs, nunca
tinham código funcional).

**Diferencial declarado** (pedido explícito do usuário, comparando com
`paperfoot/clinstagram` e `SamurAIGPT/ai-knowledge-base`): este projeto usa
fila (RabbitMQ) + worker dedicado (`ig-worker`) + banco real
(Postgres+pgvector), não um script de raspagem de passo único.

## Stack

- **Postgres + pgvector** (`insta-kb-postgres`, porta externa 5433) —
  documentos, chunks, embeddings.
- **RabbitMQ** (`insta-kb-rabbitmq`, porta AMQP 5673, management 15673) —
  fila `ig.saved` (trabalho) + `ig.saved.dead` (DLQ) + `ig.worker.control` (antes `ig.worker.command`, transitória)
  (start/stop do worker).
- **Ollama** (host, fora deste repo) — LLM (`lfm2:24b`) para
  resumo/tutorial/RAG, visão (`qwen2.5vl:7b`) para descrever vídeo.
- **`ig-worker`** — processo Python que consome `ig.saved`, baixa o post
  (`instagrapi`), transcreve (`faster-whisper`), descreve visualmente e
  ingere no banco.
- **MCP server** (`src/mcp_server/server.py`, `fastmcp`) — 15 tools.
- **REST API** (`src/api/main.py`, FastAPI) — subconjunto das tools, com
  Swagger UI (`/docs`) e ReDoc (`/redoc`) automáticos.

## Estrutura (`src/`)

```
core/
  settings/config.py   # Settings (pydantic-settings), .env central
  knowledge/knowledge.py  # use cases: search, ask, ingest_*, list_documents,
                          #   export_search, export_documents, reindex_all
infra/
  db/            # models (Document/Chunk/Embedding) + repository (SQLAlchemy)
  llm/           # cliente Ollama (chat, embedding)
  queue/         # publisher/consumer RabbitMQ (ig.saved, control queue)
  instagram/     # cliente instagrapi (enumerar saved posts)
  downloader/    # baixar mídia de um post
  transcriber/   # faster-whisper (cópia própria, não compartilhada com o
                 #   video-factory, decisão explícita do usuário)
  vault/         # export para Obsidian (.md)
  log/
workers/         # ig-worker: consome ig.saved, orquestra download→transcrição→
                 #   descrição visual→ingestão
mcp_server/server.py   # as 15 tools MCP (nome "mcp_server", não "mcp", para
                        #   não colidir com o pacote fastmcp)
api/main.py            # REST wrapper fino sobre as mesmas funções do MCP
app/                   # stub antigo, pré-migração — candidato a remoção
```

## MCP tools expostas (15)

`ig_sync_saved`, `ig_queue_status`, `ig_worker_start`, `ig_worker_stop`,
`ig_get_progress`, `knowledge_ingest_text`, `knowledge_ingest_markdown`,
`knowledge_ingest_video`, `knowledge_ingest_audio`, `knowledge_search`,
`knowledge_ask`, `knowledge_reindex`, `kb_list_documents`, `kb_export_search`,
`kb_export`.

Registrado em `.mcp.json` (raiz deste repo) como servidor `insta-kb`
(`uv run python src/mcp_server/server.py`, `MCP_TRANSPORT=stdio`) —
**aprovado e testado** pelo usuário nesta sessão (`kb_list_documents` e
`ig_queue_status` responderam corretamente contra o banco real).

## REST API (10 endpoints, FastAPI, `src/api/main.py`)

Todo endpoint delega para a mesma função que a tool MCP equivalente chama —
zero lógica duplicada. Documentação automática em `/docs` (Swagger) e
`/redoc`.

| Endpoint | Espelha a tool MCP |
|---|---|
| `GET /healthcheck` | — (liveness só do processo API) |
| `GET /ig/queue-status` | `ig_queue_status` |
| `GET /ig/progress` | `ig_get_progress` |
| `POST /ig/worker/start` | `ig_worker_start` |
| `POST /ig/worker/stop` | `ig_worker_stop` |
| `GET /knowledge/search` | `knowledge_search` |
| `POST /knowledge/ask` | `knowledge_ask` |
| `GET /knowledge/documents` | `kb_list_documents` (paginado, filtros `platform`/`doc_type`/`tag`) |
| `GET /knowledge/export/search` | `kb_export_search` |
| `POST /knowledge/export` | `kb_export` |

**Deliberadamente fora da REST** (só MCP, decisão registrada no docstring do
módulo): `ig_sync_saved` (scan longo, sensível a rate-limit do Instagram),
`knowledge_ingest_*` (síncrono, pode levar minutos — precisa de desenho de
job em background antes de ser um bom endpoint REST), `knowledge_reindex`
(pesado, reconstrói todo embedding — fácil demais de disparar por acidente
via HTTP).

## Testes

**136 testes passando** (`uv run pytest -q`, verificado nesta sessão).
Padrão: monkeypatch direto nas funções de `mcp_server.server`/
`mcp_server.knowledge` — nenhum teste toca Postgres/RabbitMQ de verdade.

## Qualidade de código

Convenção adotada (seguindo o pedido do usuário de "fazer certo"): ruff
(E, F, I, W, PL), pyright estrito, bandit, pip-audit — todos devem passar ou
ter exceção documentada inline (não lint-ignore mudo). `pre-commit` já
configurado (`e859249`, `d653fda`).

---

## Dados reais migrados (não é um banco vazio)

Migração feita **parando os containers antigos, movendo os volumes de
dados reais, e subindo o compose novo sobre eles** — não criando containers
vazios e re-sincronizando do zero. Verificado em dois checkpoints (antes e
depois do fix de hostname do RabbitMQ, ver bug abaixo), ambos batendo:

```
documents | chunks | embeddings
-----------+--------+------------
      3403 |  12755 |      12755
```

Filas RabbitMQ (`ig.saved`, `ig.saved.dead`) migradas via **export/import de
definições pela API HTTP de management** do RabbitMQ (não via `mv` direto do
diretório de dados — ver bug de permissão abaixo). Confirmado: ambas
duráveis, 0 mensagens perdidas.

**Estado atual da fila:** `ig_queue_status` reporta `ig.saved` vazia — 0
prontos, 0 mortos, **0 consumidores ativos**. O `ig-worker` ainda não foi
colocado para rodar de verdade neste projeto; o código está migrado e
testado, mas nada está consumindo a fila agora.

---

## Bugs encontrados e corrigidos nesta migração

### 1. RabbitMQ: identidade do nó Mnesia depende do hostname

Depois de um `docker compose up` (nome de projeto/container diferente do
`docker run` antigo), as filas voltaram vazias (`[]`) — o nó Mnesia é
`rabbit@<hostname>`, e sem um hostname fixo no compose, cada recreate do
container cria um nó Mnesia **novo e vazio**, órfão do anterior.

**Fix:** `hostname: insta-kb-rabbitmq` fixo em
`.devcontainer/docker-compose.yml`, força-recriado, definições
reimportadas do backup. Comentário explicando o bug deixado no compose.

**Risco se isso se repetir:** qualquer `docker compose up` futuro sem esse
`hostname:` fixo (ex. editar o compose e esquecer a linha) volta a criar
nó vazio. Checar essa linha sempre que o compose for tocado.

### 2. `config.py`: `env_file` relativo resolve contra o CWD do processo, não o arquivo

`env_file="../../.env"` (caminho relativo) funcionava só se o processo fosse
iniciado do diretório exato esperado. Rodando `uv run python src/...` da raiz
do repo (o caso comum), `../../.env` resolvia **duas pastas acima do repo** —
`.env` falhava em carregar **silenciosamente**, e todo setting caía no
default do campo (Postgres porta 5432 — a porta do *video-factory*, não
desta).

**Sintoma:** `psycopg.OperationalError: ... port 5432 ... Connection
refused` ao chamar `knowledge.list_documents()`.

**Fix:** `_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"`
(absoluto, âncorado no arquivo, não no CWD). Ver
`src/core/settings/config.py:13`.

**Por que isso importava mais que um bug comum:** se não notado, poderia ter
causado um projeto escrevendo dados do `insta_kb` no Postgres de **outro**
projeto que por acaso estivesse ouvindo na 5432 — corrupção cruzada
silenciosa entre projetos, não só uma falha óbvia de conexão.

### 3. `extra="forbid"` (default do pydantic-settings) rejeitava `.env` compartilhado com o compose

Depois do fix #2, `.env` carregou de verdade e expôs chaves que só o
`docker-compose.yml` usa (`PG_UID`, `PG_GID`, `POSTGRES_DATA_DIR`,
`IG_WORKER_CONCURRENCY`, `RABBITMQ_DATA_DIR`, `RABBITMQ_MANAGEMENT_PORT`) —
`pydantic_core.ValidationError: Extra inputs are not permitted`.

**Fix:** `extra="ignore"` em `model_config` (`config.py`), com comentário
explicando que `.env` é intencionalmente compartilhado com o compose.

### 4. `infra/db/__init__.py` não reexportava `count_documents`/`list_documents`

Ao implementar a paginação do catálogo (`kb_list_documents`/
`GET /knowledge/documents`), as duas funções novas em `repository.py` não
estavam na lista de reexport do `__init__.py` do pacote →
`AttributeError: module 'infra.db' has no attribute 'count_documents'`.

**Fix:** adicionadas ao import e ao `__all__` de `src/infra/db/__init__.py`.

### 5. Permissão: diretório de dados do RabbitMQ antigo não podia ser `mv`ido

`.rabbitmq`/dados do volume antigo pertenciam a uid 999 (usuário do
container) — `mv` direto deu "Permission denied", e `sudo mv` foi
deliberadamente evitado (pediria auth interativa, e o pedido do usuário era
para fazer a coisa "certa", não a mais rápida). Resolvido via export/import
de definições pela API HTTP do RabbitMQ (ver seção de dados acima) em vez de
mover arquivos de dados brutos.

### 6. `rm -rf` em diretórios Mnesia órfãos ainda pendente

Dois diretórios de nó Mnesia ficaram como lixo inofensivo depois do fix de
hostname: `rabbit@4445f292f27f*` e `rabbit@b83ab13f8ee3*`. Bloqueado para
remoção automática pelo classificador de permissão desta sessão —
**o usuário pode `rm -rf` manualmente se quiser**, não afeta o funcionamento.

---

## Scripts operacionais migrados (2026-10-06)

4 scripts da campanha de reprocessamento do Instagram (2026-08-10/11), antes
em `minimax-video-factory/scripts/`, agora em `scripts/` aqui — ficariam
quebrados no video-factory de qualquer jeito, pois importavam de módulos já
deletados lá (`minimax_mcp.{db,ig_sync,ig_worker,knowledge,llm}`):

| Script | Para quê |
|---|---|
| `ig_pendentes.py` | lista os `document_id` de IG ainda não reprocessados pelo pipeline atual |
| `ig_reprocessar.py` | reprocessa uma lista de ids a partir da mídia em disco; sem `--aplicar` só compara |
| `ig_rodar_tudo.sh` | encadeia reprocessamento → sincronização, para não disputar GPU junto |
| `ig_relatorio.sh` | relatório só-leitura do sync (fila, banco, disco, GB/post) |

Portados trocando só os imports (`minimax_mcp.X` → o módulo real daqui:
`workers.ig_worker`, `core.knowledge.knowledge`, `infra.db`,
`infra.instagram.ig_sync`, `infra.llm.client`) e a env var do banco
(`KB_DATABASE_URL` → `DATABASE_URL`, o nome usado neste projeto) e a porta de
management do RabbitMQ (`15672` → `15673`, a porta real daqui). **Verificado
por import de verdade** (`uv run python -c "from workers import ig_worker;
..."`, sem erro) e sintaxe (`py_compile`/`bash -n`), não só lidos. São
scripts de uma campanha pontual, sem teste automatizado — rodam contra dados
reais sob `--aplicar`, de propósito, com backup antes de qualquer escrita.
Não foram **executados** nesta sessão (não havia nada pendente para
reprocessar), só portados e verificados estaticamente.

**Mais 3 migrados em 2026-10-07**: `ig_catchall_check.py` (enumera só a
coleção "All posts", a única que lista tudo), `ig_replay_dlq.py` (devolve
mensagens da DLQ para a fila de trabalho, dedup por `ig_pk`),
`ig_sync_bg.py` (sincronização completa em processo de background, para
varreduras que passam do corte de 1800 s de uma tool MCP). Mesmo padrão de
verificação dos 4 anteriores.

**Checado nesta sessão: o `main` do minimax-video-factory recebeu ~8
commits de correção no domínio IG/KB depois que o ponto de partida do
worktree de separação divergiu** (heartbeat AMQP, carrossel misto, mídia
degradada — webp/áudio ausente/schema errado do LLM, post malformado na
listagem da catch-all, num_ctx/legenda/tetos de saída cortando conteúdo em
silêncio, publicação incremental por coleção). Conferido cada um contra o
código real aqui: **as 8 já estavam presentes** — a migração original já
tinha partido de um checkout tardio do `main`, não da base antiga do
worktree. Backfill de cobertura de teste para esse comportamento (28 testes
novos) em `tests/test_infra_{queue,llm_client,instagram_ig_sync}.py` e
`test_workers_ig_worker.py`.

## ✅ Security review em 2026-10-07 (PR #1, merged `2794806`)

Dois achados reais, ambos corrigidos:

1. **`kb_export` aceitava `output_dir` sem validar** — alcançável sem
   autenticação via `POST /knowledge/export`. Um caller podia escrever
   fora da árvore do projeto (`../../etc`, caminho absoluto). Corrigido:
   `export_documents` resolve e confere contra `{PROJECT_ROOT}/output`
   antes de qualquer escrita.
2. **Porta do serviço `python` no devcontainer compose em todas as
   interfaces** — diferente de postgres/rabbitmq, que já ficavam em
   `127.0.0.1`. Corrigido para `127.0.0.1`, mesmo padrão dos outros dois.

**Não encontrado:** segredos em log, SQL injection fora do `nosec` já
documentado, container rodando como root.

**Pendência que a review não resolveu, registrada e aceita por agora:** a
API REST não tem autenticação nenhuma — nenhum endpoint, incluindo os de
escrita (`kb_export`) e controle (`ig_worker_start/stop`). Aceitável para
uso local-only (é o que é hoje, atrás de `127.0.0.1` depois do fix acima);
precisa de uma camada de auth antes de qualquer exposição alem disso.

## ✅ Verificação end-to-end em 2026-10-07 (PR #2, merged `7b6d2fe`)

Subi o `ig-worker` de verdade (`uv run python -m workers.ig_worker`) contra
a fila real — 329 mensagens, conta do Instagram autenticada
(`IG_SESSIONID` real, não um mock). Confirmado: conecta no RabbitMQ real
(1 consumidor), lista coleções reais, baixa um post real
(`media/.../info/` → 200), e **toda transcrição de vídeo falhava**:

```
TypeError: open() got an unexpected keyword argument 'metadata_errors'
```

`faster-whisper` 1.2.1 chama `av.open(..., metadata_errors="ignore")` — um
kwarg que o PyAV removeu numa versão major posterior. `av>=12.0.0` deixava
o `uv` resolver a mais nova (19.0.1), sem o parâmetro. O worker **não
quebrou** (capturou a exceção, logou, seguiu) — mas isso ia bater em cada
vídeo da fila. Corrigido: `av==15.1.0` (a mais antiga com wheel para
Python 3.14, que ainda tem o parâmetro). Testado de verdade com
`faster-whisper` transcrevendo um `.mp4` sintético (CPU, para não disputar
a GPU que um render real do video-factory ocupava nesse instante).

> **Atualização 2026-10-07 (sessão do plano de atualização):** o pin subiu
> para **`av==18.1.0`** — a mais recente que funciona. Teste real em venv
> py3.14 com decode de wav: 15.1.0/17.1.0/18.0.0/18.1.0 ✅ ·
> 19.0.0/19.0.1 ❌ (`TypeError: metadata_errors` removido). `faster-whisper`
> latest continua 1.2.1 sem fix (declara `av>=11` sem teto — o pin é o que
> protege). Mesmo pin aplicado no minimax-video-factory (ele nem declarava
> `av`).

**Worker parado depois da verificação** — processar as 329 mensagens reais
seria uma rodada de produção, não uma verificação; fica para quando o
usuário decidir rodar de propósito. Fila confirmada intacta (329 ready, 0
unacked, 0 consumers) depois de parar.

## Pendências abertas (nenhuma delas é um bug — são próximos passos)

1. **Rodar o `ig-worker` de propósito, não só verificar.** O código
   funciona de ponta a ponta agora (confirmado acima); falta decidir
   quando processar as 329 mensagens reais da fila.
2. **Verificação end-to-end cruzando os dois projetos** (video-factory
   renderizando + insta_kb consumindo a fila ao mesmo tempo, de propósito,
   para confirmar que a regra de "um de cada vez" é respeitada) — cada
   lado foi verificado funcionando isoladamente, não ainda simultaneamente.
3. **`app/` (stub antigo pré-migração)** ainda presente em `src/app/` —
   provavelmente lixo, não revisado para remoção nesta sessão.
4. **`.pgdata_empty_devcontainer_bak/`** e **`.rabbitmq_empty_devcontainer_bak/`**
   na raiz — backups dos volumes vazios do devcontainer antigo, mantidos por
   segurança durante a migração. Avaliar se ainda são necessários; o
   primeiro já apresentou erro de permissão ao listar (dono não é o usuário
   atual).
5. **Autenticação na API REST** — nenhuma hoje (ver security review acima).

**Já concluído, não repetir:** repositório no GitHub (`main`+`dev`, CI),
security review formal (PR #1), code review (as correções de av/bandit
vieram de verificação real, não de leitura de relatório).

## Decisões tomadas com o usuário (para não re-perguntar)

- Nome definitivo do projeto: `insta_kb` (não `knowledge-mcp`, que foi
  arquivado — ver `minimax-video-factory` handoff).
- Escopo por agora: **só Instagram** (ingestão genérica de markdown/texto
  avulso fica de fora por ora, embora as tools `knowledge_ingest_text/
  markdown` já existam).
- `transcriber.py` **não é compartilhado** entre os dois repos — cópia
  própria aqui, para não criar acoplamento cruzado.
- Containers próprios por domínio: nada deste stack roda dentro do container
  do ComfyUI.
- Dados reais migrados por `stop → mover volume → recriar → verificar →
  limpar vazio`, não por re-sync do zero.
- API REST: paginação por página normal (`limit`/`offset`), separável por
  `platform`/`doc_type`/`tag` — pedido explícito do usuário ("Paginado
  separados por categorias, tags estas coisas").

## 2026-10-07 — revalidação pós-paralelo (av==18.1.0, teste faltante, database.db*)

Sessão retomada depois do usuário ter iniciado, em paralelo (outro terminal,
mesma working directory, branch `update/deps-2026-10`), a atualização de
deps documentada em `docs/PLANO_ATUALIZACAO.md`. Reconciliação feita:

- **`av==18.1.0`** (trocado de `15.1.0` pela atualização paralela) verificado
  de novo, independentemente: `av.open(..., metadata_errors="ignore")` ainda
  aceita o parâmetro (erro foi `InvalidDataError` de arquivo inválido, não
  `TypeError`), e uma transcrição real via `faster_whisper` (CPU, para não
  disputar GPU com o render do video-factory em andamento) terminou sem erro.
  Não reintroduz o bug que a mudança para 15.1.0 tinha corrigido.
- Faltava o teste `test_search_db_failure_returns_ok_false_not_raise` (cobre
  `search()` no fail-soft do commit `e2095eb`) — commitado agora
  (`766384a`, na branch `update/deps-2026-10`, que já era a branch
  checked-out).
- `database.db`/`-shm`/`-wal` (sqlite vazio, sem schema, não referenciado em
  código) — adicionados ao `.gitignore` (regra já estava em
  `docs/PLANO_ATUALIZACAO.md`: "nunca é commitado", mas o `.gitignore` não
  cumpria). Arquivos continuam no disco — remoção bloqueada pelo classificador
  de permissões desta sessão; não são segredo nem dado real, é lixo de alguma
  conexão sqlite default.
- Suíte completa no HEAD atual (`766384a`): `pytest` 169→170 passed, `ruff`/
  `pyright`/`bandit`/`pip-audit` limpos.

**Não toquei** no restante do WIP de `update/deps-2026-10` (bump fastmcp,
instagrapi, fastapi, lock --upgrade) — é o plano do usuário em andamento,
fora do escopo desta reconciliação.

## 2026-10-07 — Task 4 (docs/PLANO_ATUALIZACAO.md): venv do devcontainer quebrava o `.venv` do host

Ao preparar os novos serviços `api`/`worker`/`mcp` (isolamento em Docker,
Task 4), achado um bug real no devcontainer interativo que já existia antes
desta sessão: `.devcontainer/Dockerfile` colocava o venv em `/app/.venv`,
e `/app` é bind-mount do host em runtime (`volumes: [../:/app]`). Dois
problemas independentes:

1. Rodar `uv run`/`uv sync` **dentro** do container reescrevia o symlink
   `/app/.venv` (que no namespace do container apontava pra um cache
   inexistente) para um caminho que só existe dentro do container —
   quebrando silenciosamente o `.venv` do HOST na próxima vez que o usuário
   rodasse `uv`/`pytest` fora do container. Reproduzido e corrigido na hora
   com `uv sync` no host (169 testes voltaram a passar).
2. Mesmo tentando compartilhar via bind-mount do cache do host no mesmo path
   absoluto, o `pyvenv.cfg` do venv grava o caminho do interpretador do HOST
   (`/usr/bin/python3`), que não existe em nenhuma imagem de container — e
   o venv carrega extensões compiladas (psycopg, av/PyAV, ctranslate2,
   pydantic-core) contra libs do host, não portáveis entre bases Debian
   diferentes. Um venv genuinamente compartilhado host↔container não é
   seguro de montar assim.

**Fix** (`bf824e5` + follow-up do review): venv isolado em `/opt/venv`,
inteiramente dentro da imagem, nunca no bind-mount. Decisão consciente:
isso duplica os pacotes Python em disco dentro da imagem (não duplica
*download*, já que `uv` usa o cache de wheels normalmente) em troca de
nunca mais quebrar o ambiente do host — compartilhar não era seguro.
`UV_PYTHON_PREFERENCE` mudou de `only-managed` pra `only-system` (a imagem
já tem Python 3.14; o Python gerenciado pelo `uv` ficava em
`/root/.local/share/uv/python/...`, inacessível pro `appuser` não-root).
Adicionado também: `ffmpeg` (faltava no apt-get) e `nvidia-cublas-cu12`/
`nvidia-cudnn-cu12` + `LD_LIBRARY_PATH` pro `ctranslate2`/`faster-whisper`
rodar com GPU dentro do container (mesmo padrão já usado em
`minimax-video-factory/docker/Dockerfile` e `Dockerfile.python` — conferido,
já estava correto lá, nada a replicar). `uv sync --no-install-project
--no-dev` trocado pra `--frozen` (usa o lock commitado, não re-resolve), e
`COPY . /app` movido pra depois do `uv sync` (a cópia do repo inteiro antes
invalidava a camada de cache de deps a cada mudança de qualquer arquivo).

Também achado nesta janela: `.pgdata_empty_devcontainer_bak` (diretório
root-owned, 0700, resquício de um backup antigo de dados do Postgres)
bloqueava o `docker build` inteiro com "permission denied" ao ler o
contexto — resolvido com entrada no `.dockerignore` (não apagado: a
remoção foi bloqueada pelo classificador de permissões desta sessão; não
é segredo nem dado real, é lixo de disco).

Validado: `docker compose -f .devcontainer/docker-compose.yml run --rm
--no-deps python sh -c 'python -c "import fastapi, sqlalchemy, psycopg,
pydantic, ctranslate2"'` funciona sem precisar de `uv run`; `.venv` do
host comparado antes/depois do rebuild, idêntico; `uv run pytest -q` no
host: 169 passed (mesmo baseline). Devcontainer interativo (VS Code) ainda
não reaberto pelo usuário para confirmação final — pendência.

---

## 2026-10-07 — Mutex de GPU compartilhado com minimax-video-factory ✅

`infra/gpu_lock/gpu_lock.py` (`fcntl.flock`, duplicado do mesmo módulo no
minimax-video-factory, mesmo `~/.gpu-lock`) + `GET/POST /gpu/*` na API.
Validado ponta a ponta (minimax acquire → insta_kb status → release) e sob
carga real (worker transcrevendo). Commit `a2d391f`. Limitação aceita: sem
detector de lock órfão (crash exige apagar `gpu.lock`/`gpu.holder` à mão).

---

## 2026-10-07 — Ollama containerizado (host.docker.internal não funcionava) ✅

`host.docker.internal` não atravessa o firewall na rede custom
`insta-kb-net` (só a bridge padrão). Fix: serviço `ollama` próprio nessa
rede, montando (read-only) os modelos que já existem no host — sem
duplicar nada. Exigiu pinar `ollama/ollama:0.32.9` (o `latest` quebra o
mount `:ro`). Validado 2026-10-07 ~18:02, worker drenando com ingests
reais, 0 falhas.

---

## 2026-10-07 — Task 10 ✅: auditoria SOLID (só avaliação)

Entregável: **`docs/SOLID_AUDIT.md`** (314 linhas) — nenhum código
alterado (design: `docs/superpowers/specs/2026-10-07-solid-audit-task-design.md`).

Método: radon cc/mi + vulture (0 dead code) + grafo AST (35 módulos,
**0 ciclos**) + checklist S/O/L/I/D manual. Métricas: 38 funções cc≥6;
piores `ig_worker._build_image_document` cc=**20**, `vault.write_markdown_copy`
cc=19, `process_message` cc=18; MI pior `ig_worker.py`=**19**. Nota de
tooling: `except ValueError, TypeError:` (ig_worker:978, llm/client:671,
queue:133) é sintaxe **PEP 758 do Python 3.14** — válida aqui, mas quebra
radon/vulture via `uvx` (Python <3.14); contornado com `uv run --with`.

Achados: **0 crítico**; 5 importantes (SRP: `ig_worker` ~12
responsabilidades / `knowledge.py` 5 domínios; OCP: dupla
`if provider == "ollama"/"openai-compatible"` em 2 pontos sem registry;
ISP: 0 Protocol, contrato `dict[str,Any]` universal, `save_document` com
16 params; DIP: REST delega 9 endpoints ao mcp_server por re-export
acidental) + 7 menores; backlog de 12 itens ordenado por severidade ×
esforço (§5).

**Veredito go/no-go: `ciclo futura`** — nada crítico; itens 1–5 do
backlog entram no próximo ciclo **antes** de novos tipos de mídia ou
provedores LLM (`ig_worker` + `knowledge` concentram 53% das funções
cc≥6).

## 2026-10-07 — backlog SOLID em execução: itens #1 e #2 concluídos

Escopo aprovado: executar o backlog §5 do `docs/SOLID_AUDIT.md` com TDD
(Red → Green → verificação) — item por item, commit por item.

**#1 — registry de provedores LLM (`1140949`)** · esforço S
- `PROVIDERS = {"ollama": _ollama_generate, "openai-compatible": ...}` em
  `infra/llm/client.py` vira a única fonte de verdade; tanto
  `_generate_raw_with_retries` (generator resolvido **antes** do laço de
  retry) quanto `chat` resolvem pelo mesmo dicionário. Novo provedor =
  1 linha, 0 pontos de edição duplicados (antes: 4).
- +2 testes: escopo do registry; dispatch de provedor novo em ambas as
  cadeias (force_json=False no chat, True no estruturado, via API pública
  `generate_structured`).

**#2 — desacoplar api→mcp_server (`c3cfe93`)** · esforço S
- Novo pacote `src/services/` com `ig_control.py`
  (`queue_status`/`publish_control_command`/`get_progress`) extraído do
  `mcp_server.server` — lógica na camada de aplicação.
- `api/main.py`: 9 endpoints delegam p/ `services.ig_control` +
  `core.knowledge`; o import de `mcp_server` **sumiu** (teste AST em
  `test_api_main.py` impede regressão). Ferramentas MCP ig_* viram
  delegações finas — REST e MCP são irmãos, nunca se importam (F5).
- Melhora embutida: `connect()` movido para dentro do `try` — falha de
  broker agora responde `{"ok": false, ...}` em vez de estourar exceção
  no endpoint/ferramenta.
- +7 testes (1 AST + 6 do serviço, portados dos testes MCP); suíte de
  start/stop agora **valida o comando enviado** (antes o fake ignorava).

**Verificação (ambos itens):** pytest 184→**191 passed**; `ruff check`,
`ruff format`, `pyright` (0 erros), `bandit`, `pip-audit` — todos verdes
nos pre-commit hooks.

**Próximos:** ver seção abaixo (itens #3–#5 concluídos).


## 2026-10-07 — backlog SOLID: itens #3, #4 e #5 concluídos + code review

- **#3 (`9315f33`)** `ig_worker.py` (1031 l.) fatiado em
  `workers/{text,media_download,screen,consumer}.py` + orquestração no
  `ig_worker.py`; `__all__`/import público preservado (Nada quebrado em
  api/mcp/scripts). +6 testes de contrato → **197 passed**.
- **#4 (`35499a5`)** `knowledge.py` (732 l.) fatiado em
  `core/knowledge/{ingest,query,export}.py` + fachada `knowledge`
  (inclui `settings` no `__all__`, regressão que o review pegaria). Teste
  de `ask` passa a patchar `query.search` (dono real). +5 contrato →
  **202 passed**.
- **#5 (`1010bcf` + follow-up `e8fe940`)** `core/contracts.py`:
  TypedDicts (`ProcessResult`, `DocBuilt`/`DocBuiltErr`,
  `DocumentDraft`), Protocols (`Embedder`, pipeline de mídia,
  `Ingester` com keywords explícitas), `save_document` com
  `DocumentDraft` (16→4 params). `PLR0913` **reabilitado** no pyproject
  com 6 `# noqa` documentados. Follow-up do review: `OkResult` morto →
  **`ErrResult` (`ok: Literal[False]`) compartilhado + pares Ok/Err por
  fronteira** (`SearchOk`, `AskOk`, `ReindexOk`, `QueueStatusOk`,
  `ControlCommandOk`, `ProgressOk`, `ExportSearchOk`, `ListDocumentsOk`,
  `ExportDocumentsOk`) propagados até `api/main.py` e
  `mcp_server/server.py` — TypedDict é fechado, então não existe "Ok
  genérico com extras"; a validação de resposta nova pegou 3 fixtures de
  teste com shape incompleto (`query`/`sources`/`total`). Escopo F4
  restante (registrado): `ingest`/`llm`/scripts ainda `dict[str, Any]`.
  → **206 passed**; hooks (ruff/pyright/bandit/pip-audit) verdes.

**Code review (2 subagentes, template `code-reviewer.md`):**

- insta_kb `fd99996..1010bcf` → **"With fixes"**. Importante: (i)
  `OkResult` morto → **corrigido em `e8fe940`**; (ii) este HANDOFF com
  #3–#5 desatualizado → **corrigido nesta seção**. Nenhum bug de
  runtime; AST/`__all__`/imports verificados byte a byte.
- minimax `631bbaf..7fb3c21` → **"Yes, but fast-follow"**. Importante:
  erros de **transporte** (`httpx`/`TimeoutError`/`OSError`) no poll de
  `/history`/`/prompt` escapam de `ComfyUITimeout` → `core.py` solta o
  lock de GPU com payload sem `prompt_id`/`timed_out`. **Resolvido no
  fast-follow `cc17351`** (guard no `_poll` + fallback HTTP-only +
  `prompt_id` no payload; TDD, 11 passed). Menores: poll triplo de
  `/history`, docstring, `COMMANDS.md` stale 240s, reset de teste.

## ✅ 2026-10-07 — fechamento: MCPs testados + docs/diagramas (Tasks 5/6/8/9)

**Testes MCP (retomados do Step 3 da Task 5/6):** insta-kb — 7 tools
chamadas de verdade (`kb_list_documents`, `kb_export_search`,
`knowledge_search`, `knowledge_ask`, `ig_queue_status`, `ig_get_progress`,
`kb_export`), cada uma conferida contra o shape Ok/Err do par em
`core/contracts.py`; skip documentado: `ig_worker_start/stop` (worker
ativo na sessão) e `knowledge_reindex` (recalcula 13k embeddings — unit
test cobre). minimax remote (8848): `health_check`, `queue_status`,
`list_outputs`; uv stdio: 2 tools. `_uv_health` ok:false **não é bug do
repo**: `MODELS_DIR` apontava pro caminho antigo do modelo — corrigido em
`opencode.json`, **restart do OpenCode pendente (ação sua)**.

**Docs/diagramas (Tasks 8/9):** README sweep (testes 136→**206**,
FastMCP **4.x**, portas **8084** — a API real vive em 8084, `.env:86`,
8085 era stale —, registro MCP = streamable-http `:8849` como o
`.mcp.json` manda, seção Claude Code reescrita, `av 18.1.0` na tabela);
`.env-example` limpo de resquícios do minimax (`mcp_http_runner.sh`,
`src/minimax_mcp/server.py` não existem aqui); site MkDocs novo
(`mkdocs.yml` + `docs/index.md` + `docs/ARQUITETURA.md` com 3 Mermaid)
com **GitHub Pages via workflow** (`docs.yml`: `uv sync --only-group
docs`, `mkdocs build --strict`, assert de que só HTML/CSS/JS sobe);
`check-yaml` isenta `mkdocs.yml` (tags `!!python/name`). No minimax:
`docs/ARQUITETURA.md` + `MCP_TOOLS.md` regenerado + sweep v0.39.1.

**Suíte final antes do PR:** `206 passed` + `ruff` 0 + `pyright` 0
(re-rodar no passo de commits/PR).

**Pendências restantes (nenhuma bloqueante):**
1. **Reiniciar o OpenCode** (ação sua) — `MODELS_DIR` novo vale a partir
   do restart; instâncias MCP recarregam junto.
2. Fila do insta_kb drenando sozinha (snapshot: 193 ready, 0 dead,
   1 consumer) — pausar/retomar com `ig_worker_start`/`ig_worker_stop`.
3. **Último passo do plano (pedido seu): testes reais de criação de
   vídeo**, após os commits/PR desta branch.
4. graphify (Task 9 Step 4, opcional) — não solicitado; Mermaid cobre.

---

## 2026-10-07 (fim de sessão) — review do refactor SOLID + fechamento

Review de código dos 9 commits do refactor SOLID (fatiar `ig_worker.py`/
`knowledge.py`, contratos tipados, decoupling api↔mcp, registry LLM):
**aprovado**. Os dois splits grandes foram confirmados como moves puros
(comparação de AST função por função — zero lógica perdida, duplicada ou
alterada), o mutex de GPU (`infra/gpu_lock/`) saiu intocado, e o worker em
produção já estava rodando o código novo havia ~2,5h sem erro nenhum
enquanto drenava a fila real.

Fixes aplicados a partir das ressalvas do review (commit `419059a`):
- `core/contracts.py`: `ErrResult` ganha `stage: NotRequired[str]` — sem
  isso, o dia em que algum endpoint devolver um erro com esse campo
  (`core/knowledge/ingest.py` já produz esse shape), o FastAPI filtra a
  chave da resposta sem avisar ninguém.
- `mcp_server/server.py`: `MCP_TRANSPORT=http` (aceito como alias) não
  setava o path `/mcp` — só `streamable-http` setava. `.mcp.json`
  apontando pra `.../mcp` daria 404 nesse transporte específico.
- `.github/workflows/docs.yml`: o step de build usava `uv run mkdocs
  build` sem `--only-group docs`, anulando o isolamento do step anterior
  (nunca rodou de verdade — só dispara em push pra main).
- Contagem de endpoints corrigida (10→13) em README/ARQUITETURA.

Ambiente: `uv sync` precisa de `--extra dev` agora pra trazer
pytest/ruff/pyright/mkdocs de volta (o grupo `dev` virou optional-dependency,
não dependency-group default) — achado ao tentar rodar a suíte do
minimax-video-factory nesta mesma sessão, registrado aqui porque o
padrão pode se repetir.

**Pendência real, única:** reiniciar a sessão do OpenCode (ação sua) pra
`insta-kb` (agora HTTP, `:8849/mcp`) e a instância host do minimax
reconectarem — sem isso, o mutex de GPU não protege chamadas feitas por
essa sessão específica (já causou um incidente real documentado no
HANDOFF do minimax-video-factory: render + transcrição simultâneos, um
post falhou por timeout no Ollama).

### Achado adicional (teste final de endpoints): `/knowledge/ask` pode travar a API inteira

Testando todos os endpoints REST manualmente: um `POST /knowledge/ask`
deixou `/healthcheck` e qualquer outro endpoint **sem resposta nenhuma**
(`curl` com timeout, connection refused) por alguns minutos, mesmo
`/healthcheck` sendo um handler `async def` sem relação com a pergunta.
Suspeita: `knowledge.ask` chama o LLM de forma síncrona dentro de um
endpoint `async def`, e o uvicorn roda **1 processo, sem `--workers`**
(ver `.devcontainer/docker-compose.yml`) — uma chamada síncrona longa
trava a única thread do event loop, e NADA mais responde até ela
terminar. Depois de alguns minutos o processo voltou sozinho (CPU 0%,
Ollama sem modelo carregado — a chamada tinha terminado). Não travou de
vez, mas qualquer outra coisa que dependa da API (incluindo
`/gpu/status`, usado pelo mutex!) fica bloqueada enquanto isso. Não
corrigido nesta sessão — registrar como item real pro backlog do
`docs/SOLID_AUDIT.md` ou equivalente: handlers que chamam LLM síncrono
deveriam usar `run_in_threadpool`/`asyncio.to_thread`, ou o uvicorn
precisa de mais de 1 worker.

---

## 2026-10-08 — classificador de decisão (systemone): categoria/tipo/tags saem do `lfm2:24b`

Entrega completa (plano em `docs/ai-plans/2026-10-07-classificador-
decisao-systemone.md`, commits `767a684`, `700397f` + o desta sessão):
categoria, tipo e tags deixam de ser decididos pelo modelo generativo
grande (`lfm2:24b`) e passam a ser decididos por um modelo de decisão
dedicado via `/v1/systemone` do Ollama (**nimble:9b**, escolhido depois de
comparar com `tev1:4b` em dados reais — 70% de acurácia de categoria vs
63%, latência comparável depois de limpar o vocabulário de tags).

**Causa raiz de uma precisão de tags inicialmente ruim (15-18%)**: não era
threshold — eram sinônimo duplicado no vocabulário (`tech`/`tecnologia`
etc.) e três tags de FORMATO (`dicas`/`tutorial`/`aprendizagem`) quase
sempre verdadeiras neste corpus, que não discriminam nada. Corrigido:
precisão real subiu pra 31-33%.

**Mudança de arquitetura real**: categoria passa a ser decidida UMA VEZ,
sobre o texto final já montado (`core.knowledge.ingest._classificar`), não
mais pela visão por imagem — isso também conserta um bug que já existia:
vídeo nunca recebia categoria antes (só imagem passava pela visão).
`tipo` (receita/dica/meme/...) também ganhou persistência pela primeira
vez, como tag `tipo:<valor>` — antes era gerado pela visão e descartado
sem nenhum call site gravar o valor.

`categories` continua sendo as coleções do Instagram do próprio usuário
(`ig_sync.list_categories`, dinâmico) — não um vocabulário fixo meu. Tags
usam vocabulário fixo novo, 15 candidatas (`core/knowledge/ingest.py:
TAGS_CANDIDATAS`), minerado do histórico real do banco.

**`gpu_lock`**: `_classificar` entra no lock compartilhado com o Whisper
(mesmo timeout, 1800s) — nimble:9b usa ~10GB de VRAM na mesma GPU de 12GB
do render do minimax-video-factory.

**Regressão conhecida e aceita**: importação de markdown (Obsidian,
`ingest_markdown`) perdeu o enriquecimento de tags livres do modelo
grande — esse pipeline não tem vocabulário de categorias pra plugar o
systemone, e criar um seria feature nova fora do pedido original. Só tags
de frontmatter YAML sobrevivem lá agora.

**Settings novos**: `SYSTEMONE_URL`, `SYSTEMONE_TIMEOUT`,
`SYSTEMONE_MODEL` (default `nimble:9b`), `SYSTEMONE_TAGS_THRESHOLD`
(default `0.8`).

**Achado operacional à parte**: o update automático em background do
driver Nvidia (595.91.07 → 595.99.02, enquanto o sistema rodava) quebrou
`nvidia-smi`/`nvidia-persistenced` e bloqueou `docker start` de container
novo que precisasse do device GPU — módulo do kernel em memória ficou
desencontrado das bibliotecas em disco. Resolvido com reboot da máquina.

Gates: `ruff check`/`ruff format --check` limpos, `pyright` 0 erros,
`pytest -q` 220 passed. Teste real (sem gravar no banco) confirmou a
classificação funcionando fim a fim contra o Ollama local.

**Pendência**: nada bloqueante. Em aberto de verdade: o pedido do usuário
de atualizar a skill `python-quality-standards` (`~/.agents/skills/`)
segue sem conteúdo definido.

---

## 2026-10-08 (continuação) — correções apontadas pelo usuário + stack real validado

Três correções de fundo nesta continuação, todas a partir de feedback
direto do usuário ou de rodar o stack real (não só os scripts de
comparação):

1. **Vocabulário de categoria estava errado**: eu tinha deixado
   `categories` apontando pras coleções dinâmicas do Instagram do
   usuário (`ig_sync.list_categories`). Usuário corrigiu: vídeo nunca tem
   coleção, e nome de pasta livre reintroduz a mesma bagunça de
   sinônimo/duplicata que motivou a entrega inteira. Categoria agora é
   vocabulário FIXO nosso (`CATEGORIA_CANDIDATAS`), roda sempre, pra todo
   documento. `_category_vocabulary()`/`_categories_cache` removidos de
   `ig_worker.py`.
2. **PLR0913 suprimido com `noqa` em vez de corrigido** (3 funções, achado
   pelo usuário): `ingest_text`/`Ingester`/`ingest_markdown` (→
   `IngestMeta`), `process_message` (→ `ProcessDeps`),
   `list_documents`/`count_documents` (→ `CatalogFilters`),
   `systemone_decide` (→ `SystemOneCallOptions`) -- todos agrupados em
   `TypedDict`/`dataclass`, mesmo padrão de `DocumentDraft` (F4c) que já
   era a convenção da casa. Zero `noqa: PLR0913` no projeto agora;
   comentário do `pyproject.toml` corrigido pra não prometer isso mais.
3. **Subi o stack completo de verdade** (`docker compose up api worker
   mcp`) e o worker, processando a fila real, achou DOIS bugs que nenhum
   teste unitário pegaria:
   - `nimble:9b` (~10GB) ficava residente na VRAM entre chamadas e
     derrubava o Whisper do PRÓXIMO documento por OOM, sem nenhum render
     ativo. Faltava `keep_alive=0` no `systemone_decide` (mesmo motivo já
     resolvido pra visão em `client.read_screen`).
   - `SYSTEMONE_URL` tinha setting própria, default `localhost:11434` --
     dentro do container isso não existe (só `OLLAMA_URL`, sobrescrita
     pra `http://ollama:11434`, tinha o override certo). Eliminada a
     settings duplicada; `systemone.py` reusa `OLLAMA_URL` direto.
   - **Terceiro achado, mais sério**: o container `ollama` estava preso em
     `0.32.9` (antes do `/v1/systemone` existir) -- TODO teste anterior
     desta entrega rodou contra o Ollama do HOST (0.40.0), não o do
     container. Subido pra 0.40.0 (de-risked: mesmo diretório de modelos
     que o host já usa e já migrou).

Confirmado funcionando fim a fim depois das três correções:
`document_id=3907` saiu com `categoria:tecnologia`, `tipo:tutorial` e
tags via `nimble:9b`, processando a fila real (134 mensagens na fila no
momento do teste).

**Achado à parte, registrado como pendência**: REST tem doc completa
auto-gerada (`/docs`, `/redoc` -- Swagger/ReDoc, sempre em dia). MCP não
tem equivalente estático pra desenvolvedor humano (só o manifesto vivo,
que serve um agente/cliente MCP, não alguém lendo o repo). Usuário pediu
pra registrar como débito, não construir agora: um gerador tipo
`scripts/generate_commands.py` do minimax-video-factory, lendo os
`Field(description=...)` de `mcp_server/server.py` e escrevendo
`docs/mcp-tools.md` (+ entrada no mkdocs nav).

Tabela de endpoints REST do README também estava desatualizada (10 de 13
listados, faltavam os 3 de `/gpu/*`) -- corrigida.

### Fechamento: checklist completo pedido pelo usuário (mesma sessão)

- **6 documentos reclassificados**: `3901`-`3906` foram ingeridos NA
  JANELA dos três bugs (antes do fix de `keep_alive`/URL/versão do
  Ollama) e ficaram sem `categoria`/`tipo`/tags do systemone. Corrigido
  com `scripts/reclassificar_janela_bug.py` (reusa `_classificar` de
  produção) -- confirmado no banco, todos com `categoria:`/`tipo:` agora.
- **`sys.path.insert` morto em 9 scripts**: usuário achou mais um
  `noqa` (E402/PLC2701) num script novo e pediu pra auditar o resto.
  `uv run python <script>.py` já tem `src/` no path sem nenhum hack —
  testado vazio. Removido dos 9 scripts que tinham; 3 deles
  (`ig_catchall_check.py`/`ig_sync_bg.py`/`ig_replay_dlq.py`) também
  tinham `logging.basicConfig()` antes dos imports, motivo real e
  independente de E402 — reordenado.
- **Diagrama de arquitetura corrigido**: faltava o módulo `systemone.py`
  inteiro, contagem de endpoints desatualizada (10→13), edges de
  `gpu_lock` nunca desenhadas (nem a do Whisper, que já existia antes
  desta entrega).
- **`docs/data-model/README.md` criado** (não existia neste projeto):
  schema real de `documents`/`chunks`/`embeddings` + as 3 convenções de
  prefixo de tag (`categoria:`/`tipo:`/`colecao:`) que vivem todas na
  mesma coluna JSON sem schema próprio — achado ao documentar, registrado
  como gap conhecido (sem coluna pra saber qual modelo decidiu
  categoria/tipo/tags, só o generativo tem `llm_provider`/`llm_model`).
- **Achado e removido**: `core/knowledge/ingest.py:_ingest_markdown_file`
  parseava `aliases` do frontmatter YAML e nunca usava a variável.
  Rastreado com `git log -S` até o commit original (`ac70e34`,
  minimax-video-factory, 2026-08-07, antes do insta_kb existir) — a
  própria mensagem do commit só menciona "title/url/tags", `aliases`
  nunca fez parte da feature, nasceu morto. Zero outra referência no
  projeto inteiro. Usuário confirmou remover; removido.

Gates finais: `ruff`/`ruff format --check`/`pyright` limpos, `pytest -q`
222 passed, `mkdocs build --strict` sem erro (só avisos de doc solta,
pré-existentes). Git limpo, nada pendente de commit.
