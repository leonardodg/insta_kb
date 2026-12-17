from pathlib import Path

from pydantic_core import MultiHostUrl
from pydantic_settings import BaseSettings, SettingsConfigDict

# Absolute, not "../../.env": a relative env_file is resolved against the
# process's CWD at startup, not against this file's location. Running from
# the repo root (the common case for `uv run python src/...`) made
# "../../.env" resolve two levels ABOVE the repo -- .env silently failed to
# load and every setting fell back to its field default (e.g. Postgres on
# 5432, the video-factory's port, instead of this project's 5433). Caught
# 2026-10-06 running `knowledge.list_documents()` against the real database.
_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    PROJECT_ROOT: str
    APP_NAME: str = "Insta Knowledge Base"
    LOG_LEVEL: str = "INFO"
    APP_ENV: str = "development"

    MCP_TRANSPORT: str = "stdio"
    # 0.0.0.0 on purpose: binds the container's interface, not the host's --
    # the port is only reachable from outside via the compose/devcontainer
    # port mapping, which already scopes it to 127.0.0.1 on the host side.
    MCP_HOST: str = "0.0.0.0"  # nosec B104
    MCP_PORT: int = 8099

    # -- Perfil do MCP --
    # "full": todas as tools (dev local, sem auth -- só escuta em loopback).
    # "public": servidor separado com SÓ knowledge_search e kb_list_documents,
    # Bearer obrigatório (mcp_server.public). É o perfil da Oracle/Muse.
    MCP_PROFILE: str = "full"
    # SHA-256 (hex minúsculo) dos tokens aceitos, separados por vírgula --
    # mais de um só durante rotação. Nunca o token em claro.
    MCP_AUTH_TOKEN_SHA256: str = ""
    MCP_PUBLIC_MAX_TOP_K: int = 10
    MCP_PUBLIC_MAX_QUERY_CHARS: int = 500
    MCP_PUBLIC_SNIPPET_CHARS: int = 700
    MCP_PUBLIC_LIST_MAX: int = 20
    # Chamadas de tool por minuto, por token (o Muse não tem IP fixo, então o
    # limite por IP do Nginx é só anti-abuso; este protege contra um token
    # válido -- ou vazado -- martelando a busca).
    MCP_PUBLIC_RATE_PER_MIN: int = 30

    API_HOST: str = "0.0.0.0"  # nosec B104 -- same reasoning as MCP_HOST above
    API_PORT: int = 8085

    POSTGRES_SCHEMA: str = "postgresql+psycopg"
    POSTGRES_USER: str = "kb"
    POSTGRES_PASSWORD: str = "kb"
    POSTGRES_DB: str = "knowledge"
    POSTGRES_PORT: int = 5432
    POSTGRES_CONTAINER: str = "insta-kb-postgres"
    POSTGRES_HOST: str = "127.0.0.1"

    DATABASE_URL: MultiHostUrl = MultiHostUrl.build(
        scheme=POSTGRES_SCHEMA,
        username=POSTGRES_USER,
        password=POSTGRES_PASSWORD,
        host=POSTGRES_HOST,
        port=POSTGRES_PORT,
        path=POSTGRES_DB,
    )

    RABBITMQ_SCHEMA: str = "amqp"
    RABBITMQ_USER: str = "guest"
    RABBITMQ_PASSWORD: str = "guest"
    RABBITMQ_PORT: int = 5672
    RABBITMQ_CONTAINER: str = "insta-kb-rabbitmq"
    RABBITMQ_HOST: str = "rabbitmq"

    RABBITMQ_URL: str = "{RABBITMQ_SCHEMA}://{RABBITMQ_USER}:{RABBITMQ_PASSWORD}@{RABBITMQ_HOST}:{RABBITMQ_PORT}/"
    RABBITMQ_QUEUE: str = "ig.saved"
    # Retry policy for ig.saved processing failures (ig_queue.handle_failure).
    IG_MAX_ATTEMPTS: int = 3
    # pika BlockingConnection: how long basic_publish may block on a broker
    # under memory pressure (connection.blocked) before raising.
    RABBITMQ_BLOCKED_TIMEOUT: int = 300

    # -- Ollama / LLM client (infra/llm) --
    OLLAMA_URL: str = "http://localhost:11434"
    LLM_PROVIDER: str = "ollama"
    LLM_MODEL: str = "lfm2:24b"
    EMBEDDING_MODEL: str = "mxbai-embed-large"
    EMBEDDING_DIM: int = 1024
    OPENAI_API_URL: str = ""
    OPENAI_API_KEY: str = ""
    LLM_TIMEOUT: float = 900.0
    # How long Ollama keeps a model resident after a call. "0" hands memory
    # back immediately; see infra/llm for why this matters on a shared GPU.
    OLLAMA_KEEP_ALIVE: str = "0"
    EMBED_TIMEOUT: float = 120.0
    LLM_NUM_CTX: int = 8192
    VISION_NUM_CTX: int = 4096
    OLLAMA_VISION_MODEL: str = "qwen2.5vl:7b"

    # -- Embeddings: provider --
    # "ollama" (dev local, EMBEDDING_MODEL = nome do modelo no Ollama) ou
    # "workers_ai" (Oracle, EMBEDDING_MODEL = id @cf/... vindo do ambiente).
    EMBEDDING_PROVIDER: str = "ollama"

    # -- Cloudflare Workers AI --
    # Sem default para conta/token: obrigatórios só quando algum provider é
    # "workers_ai" (ver workers_ai_config_errors). Token nunca é logado.
    WORKERS_AI_ACCOUNT_ID: str = ""
    WORKERS_AI_API_TOKEN: str = ""
    WORKERS_AI_BASE_URL: str = "https://api.cloudflare.com/client/v4"
    WORKERS_AI_EMBED_TIMEOUT: float = 15.0
    WORKERS_AI_MAX_RETRIES: int = 2
    # Chat/visão/Whisper demoram mais que um embedding.
    WORKERS_AI_CHAT_TIMEOUT: float = 120.0

    # -- v2: worker na nuvem (LLM_PROVIDER/VISION_PROVIDER/... = workers_ai) --
    # IDs dos modelos são SEMPRE configuração (env), nunca constante: vazio +
    # provider workers_ai = o worker não sobe (worker_config_errors).
    # LLM_MODEL (acima) é o principal; o fallback entra quando o principal
    # falha (erro/JSON inválido) e vira o primeiro da fila em rajada.
    LLM_FALLBACK_MODEL: str = ""
    # Raciocínio ("thinking") gasta tokens de SAÍDA, a parte cara. Desligado
    # por padrão nos dois; o fallback (Gemma) é decisão fechada: desligado.
    LLM_THINKING: bool = False
    LLM_FALLBACK_THINKING: bool = False
    # Rajada: com >= N mensagens na fila, o fallback (mais barato) vira o
    # primeiro modelo tentado. 0 desliga.
    LLM_BURST_QUEUE_THRESHOLD: int = 0
    LLM_MAX_OUTPUT_TOKENS: int = 3072
    # "ollama" (local, OLLAMA_VISION_MODEL) ou "workers_ai" (VISION_MODEL).
    VISION_PROVIDER: str = "ollama"
    VISION_MODEL: str = ""
    # "local" (faster-whisper na GPU) ou "workers_ai" (WHISPER_REMOTE_MODEL).
    TRANSCRIBER_PROVIDER: str = "local"
    WHISPER_REMOTE_MODEL: str = ""
    WHISPER_LANGUAGE: str = "pt"
    # Áudio é cortado em pedaços deste tamanho antes de ir ao Whisper remoto
    # (mp3 mono 16 kHz 32 kbps: 600 s ~ 2,4 MB por requisição).
    WHISPER_CHUNK_SECONDS: int = 600
    # "systemone" (Ollama local) ou "llm" (o mesmo LLM_PROVIDER, vocabulário
    # fechado num JSON).
    CLASSIFIER_PROVIDER: str = "systemone"

    # -- v2: ledger e budget de neurons (infra/llm/usage, workers.budget) --
    # Cota gratuita: 10.000 neurons/dia, zera 00:00 UTC. O budget deixa
    # margem para a busca do MCP e para erro de estimativa.
    WORKERS_AI_DAILY_NEURON_BUDGET: float = 9000.0
    # "modelo=entrada:saída;..." em neurons por milhão de tokens (preencher
    # com a página de preços da Cloudflare). Sem tarifa -> padrão abaixo.
    WORKERS_AI_NEURON_RATES: str = ""
    # Padrão conservador (alto) para modelo sem tarifa configurada.
    WORKERS_AI_DEFAULT_NEURONS_PER_M_IN: float = 60000.0
    WORKERS_AI_DEFAULT_NEURONS_PER_M_OUT: float = 600000.0
    # Preço publicado do whisper-large-v3-turbo (neurons por minuto de áudio).
    WORKERS_AI_WHISPER_NEURONS_PER_MIN: float = 46.63
    # bge-m3 (neurons por milhão de tokens de entrada).
    WORKERS_AI_EMBED_NEURONS_PER_M: float = 1075.0

    # -- Ollama systemone / decision models (infra/llm/systemone) --
    # Sem URL própria: é o MESMO servidor Ollama de OLLAMA_URL (endpoint
    # diferente, /v1/systemone em vez de /api/generate) -- uma settings
    # separada aqui já causou um "Connection refused" em produção
    # (2026-10-08): o compose sobrescreve OLLAMA_URL pra
    # http://ollama:11434 dentro do container, mas não existia o
    # equivalente pra SYSTEMONE_URL, que ficava no default
    # localhost:11434 (nada escutando ali de dentro do container).
    SYSTEMONE_TIMEOUT: float = 60.0
    # nimble:9b venceu tev1:4b na comparação de 2026-10-08 (70% acurácia de
    # categoria vs 63%, latência comparável depois da limpeza de vocabulário
    # -- ver docs/ai-plans/2026-10-07-classificador-decisao-systemone.md).
    SYSTEMONE_MODEL: str = "nimble:9b"
    # 0.8 veio do threshold sweep da mesma comparação: equilíbrio entre o
    # 0.9 de melhor F1 isolado e manter cobertura de 83% em vez de 78%.
    SYSTEMONE_TAGS_THRESHOLD: float = 0.8

    # -- Obsidian export (infra/vault / core/knowledge) --
    # Vazio não significa "sem exportar" -- significa "exportar pra dentro
    # do projeto". Antes o default era "" e todo chamador (ig-worker,
    # ingest_video/ingest_audio/ingest_markdown, e a importação por link)
    # pulava a escrita do .md silenciosamente quando ninguém configurava
    # VAULT_PATH. "output/vault" garante que sempre existe um destino --
    # relativo ao CWD do processo (igual a todo outro path relativo deste
    # Settings), e já coberto pela regra `output/` do .gitignore.
    VAULT_PATH: str = "output/vault"

    # -- Instagram enumeration (infra/instagram) --
    IG_SESSIONID: str = ""
    IG_DESCARTADOS_FILE: str = "output/ig-descartados.jsonl"
    # Sync incremental (python -m app sync-saved): cada coleção é lida do
    # mais novo para o mais antigo e PARA depois de N ig_pk já conhecidos em
    # sequência, ou no teto de páginas -- poucas requisições por dia.
    IG_SYNC_STOP_AFTER_KNOWN: int = 10
    IG_SYNC_MAX_PAGES: int = 20

    # -- ig-worker daemon --
    IG_DOWNLOADS_DIR: str = "downloads/ig"
    IG_DELETE_AFTER_INGEST: bool = False
    IG_STATE_FILE: str = "downloads/ig/state.json"
    IG_WORKER_MIN_INTERVAL: float = 0.0
    IG_SCREEN_FRAMES: int = 4
    WHISPER_MODEL: str = "small"
    WHISPER_DEVICE: str = "cuda"

    model_config = SettingsConfigDict(
        case_sensitive=True,
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        # .env is shared with docker-compose.yml (PG_UID, POSTGRES_DATA_DIR,
        # RABBITMQ_MANAGEMENT_PORT, ...) -- those are compose-only, not
        # Settings fields. Without "ignore", loading the real .env raises
        # `extra_forbidden` for every key this class doesn't declare.
        extra="ignore",
    )


_SHA256_HEX_LEN = 64
_HEX = frozenset("0123456789abcdef")


def parse_token_hashes(raw: str) -> tuple[str, ...]:
    """Lista de hashes SHA-256 de `MCP_AUTH_TOKEN_SHA256`.

    Falha alto (ValueError) em qualquer entrada que não seja 64 hex
    minúsculos: um hash malformado silenciosamente ignorado deixaria o
    operador achando que rotacionou o token quando não rotacionou. A
    mensagem nunca ecoa o valor recebido -- pode ser um token colado por
    engano no lugar do hash.
    """
    hashes = tuple(h.strip() for h in raw.split(",") if h.strip())
    for position, h in enumerate(hashes, start=1):
        if len(h) != _SHA256_HEX_LEN or not set(h) <= _HEX:
            raise ValueError(
                f"MCP_AUTH_TOKEN_SHA256: entrada {position} não é um SHA-256 "
                "hex minúsculo de 64 caracteres"
            )
    return hashes


def workers_ai_config_errors(cfg: Settings) -> list[str]:
    """Nomes das settings que faltam para o provider workers_ai (vazio = ok).

    Só os NOMES -- nunca os valores."""
    if cfg.EMBEDDING_PROVIDER != "workers_ai":
        return []
    return [
        name
        for name in ("WORKERS_AI_ACCOUNT_ID", "WORKERS_AI_API_TOKEN")
        if not getattr(cfg, name)
    ]


def worker_config_errors(cfg: Settings) -> list[str]:
    """O que falta para o worker rodar com os providers configurados.

    Só NOMES de settings (nunca valores). Vazio = pode subir. Cobre o
    caminho da nuvem (workers_ai); o caminho local (ollama/faster-whisper)
    segue como sempre foi."""
    errors: list[str] = []
    uses_wai = "workers_ai" in {
        cfg.LLM_PROVIDER,
        cfg.VISION_PROVIDER,
        cfg.TRANSCRIBER_PROVIDER,
        cfg.EMBEDDING_PROVIDER,
    }
    if uses_wai:
        errors += [
            n
            for n in ("WORKERS_AI_ACCOUNT_ID", "WORKERS_AI_API_TOKEN")
            if not getattr(cfg, n)
        ]
    if cfg.LLM_PROVIDER == "workers_ai":
        errors += [
            n for n in ("LLM_MODEL", "LLM_FALLBACK_MODEL") if not getattr(cfg, n)
        ]
    if cfg.VISION_PROVIDER == "workers_ai" and not cfg.VISION_MODEL:
        errors.append("VISION_MODEL")
    if cfg.TRANSCRIBER_PROVIDER == "workers_ai" and not cfg.WHISPER_REMOTE_MODEL:
        errors.append("WHISPER_REMOTE_MODEL")
    if cfg.CLASSIFIER_PROVIDER not in {"systemone", "llm"}:
        errors.append("CLASSIFIER_PROVIDER")
    try:
        from infra.llm.usage import parse_rates  # noqa: PLC0415 -- evita ciclo

        parse_rates(cfg.WORKERS_AI_NEURON_RATES)
    except ValueError:
        errors.append("WORKERS_AI_NEURON_RATES")
    return list(dict.fromkeys(errors))


settings = Settings(PROJECT_ROOT="/app")
