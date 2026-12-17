"""Cliente HTTP mínimo do Cloudflare Workers AI.

- `/ai/run/{model}` (envelope `{success, result, errors}`): embeddings
  (bge-m3) e Whisper.
- `/ai/v1/chat/completions` (formato OpenAI, com `usage`): chat e visão.

Toda chamada bem-sucedida emite um `usage.UsageEvent` (neurons estimados)
para o ledger. Quota diária estourada vira `WorkersAIQuotaError`, sem
retentativa, e marca `usage.mark_quota_exhausted()` -- o worker devolve a
mensagem à fila e pausa até 00:00 UTC, em vez de mandá-la para a DLQ.

Regras de segurança deste módulo:
- O token só vai no header `Authorization`; nunca em log, exceção ou repr.
- Mensagens de erro carregam status HTTP e os `code`/`message` que a própria
  Cloudflare devolve -- nunca o token, o account id ou o corpo enviado.
- O modelo vem sempre do chamador (settings/env), nunca de constante aqui.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import httpx

from core.settings.config import settings
from infra.llm import usage

logger = logging.getLogger(__name__)

# Status que valem nova tentativa: limite de taxa e falhas do lado deles.
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
_AUTH_STATUS = frozenset({401, 403})
_MAX_RETRY_AFTER_SECONDS = 10.0
_HTTP_OK = 200


class WorkersAIError(RuntimeError):
    """Falha ao chamar o Workers AI (transitória esgotada ou permanente)."""


class WorkersAIAuthError(WorkersAIError):
    """401/403: credencial inválida/sem permissão. Nunca retentar nem
    mascarar com fallback -- é configuração errada, não instabilidade."""


class WorkersAIQuotaError(WorkersAIError):
    """Alocação diária de neurons esgotada. Retentar não adianta até 00:00
    UTC, e trocar de modelo também não (a quota é da conta)."""


# Marcas de "quota da conta acabou" nas mensagens da Cloudflare (o código
# exato pode mudar; o texto fala em neurons/alocação diária).
_QUOTA_MARKERS = ("neuron", "daily free allocation", "daily limit", "4006")


@dataclass(frozen=True)
class WorkersAIConfig:
    account_id: str
    api_token: str = field(repr=False)
    base_url: str
    timeout: float
    max_retries: int


@dataclass(frozen=True)
class HttpDeps:
    """Transporte injetável (testes usam httpx.MockTransport e sleep falso)."""

    client: httpx.Client | None = None
    sleep: Callable[[float], None] = time.sleep


def config_from_settings() -> WorkersAIConfig:
    return WorkersAIConfig(
        account_id=settings.WORKERS_AI_ACCOUNT_ID,
        api_token=settings.WORKERS_AI_API_TOKEN,
        base_url=settings.WORKERS_AI_BASE_URL.rstrip("/"),
        timeout=settings.WORKERS_AI_EMBED_TIMEOUT,
        max_retries=settings.WORKERS_AI_MAX_RETRIES,
    )


def _cf_errors(resp: httpx.Response) -> str:
    """Resumo `code:message` dos erros que a Cloudflare devolveu (sem corpo
    enviado, sem headers)."""
    try:
        body = resp.json()
    except ValueError:
        return "corpo não-JSON"
    if not isinstance(body, dict):
        return "sem detalhe"
    errors: Any = cast(dict[str, Any], body).get("errors")
    if not isinstance(errors, list):
        return "sem detalhe"
    parts: list[str] = []
    for item in cast(list[Any], errors):
        if isinstance(item, dict):
            err = cast(dict[str, Any], item)
            parts.append(f"{err.get('code', '?')}:{str(err.get('message', ''))[:200]}")
    return "; ".join(parts) or "sem detalhe"


def _retry_delay(resp: httpx.Response | None, attempt: int) -> float:
    if resp is not None:
        raw = resp.headers.get("retry-after")
        if raw:
            try:
                return min(float(raw), _MAX_RETRY_AFTER_SECONDS)
            except ValueError:
                pass
    return float(2**attempt)


def _is_quota(resp: httpx.Response) -> bool:
    detail = _cf_errors(resp).lower()
    return any(marker in detail for marker in _QUOTA_MARKERS)


def run_model(
    model: str,
    payload: dict[str, Any],
    *,
    cfg: WorkersAIConfig | None = None,
    deps: HttpDeps | None = None,
) -> Any:
    """POST no modelo e devolve `result` do envelope `{success, result, errors}`."""
    cfg = cfg or config_from_settings()
    body = _post(f"ai/run/{model}", payload, label=model, cfg=cfg, deps=deps)
    if body.get("success") is False:
        raise WorkersAIError("Workers AI success=false")
    return body.get("result")


def _handle_response(resp: httpx.Response) -> dict[str, Any] | str:
    """Corpo (sucesso) ou texto da falha RETENTÁVEL; o resto levanta."""
    if resp.status_code in _AUTH_STATUS:
        raise WorkersAIAuthError(
            f"Workers AI recusou a credencial (HTTP {resp.status_code}: "
            f"{_cf_errors(resp)})"
        )
    if resp.status_code == _HTTP_OK:
        body: Any = resp.json()
        if not isinstance(body, dict):
            raise WorkersAIError("Workers AI: resposta não é objeto JSON")
        parsed = cast(dict[str, Any], body)
        if parsed.get("success") is False:
            raise WorkersAIError(f"Workers AI success=false ({_cf_errors(resp)})")
        return parsed
    if _is_quota(resp):
        usage.mark_quota_exhausted()
        raise WorkersAIQuotaError(
            f"Workers AI: quota diária esgotada ({_cf_errors(resp)})"
        )
    if resp.status_code not in _RETRY_STATUS:
        raise WorkersAIError(f"Workers AI HTTP {resp.status_code} ({_cf_errors(resp)})")
    return f"HTTP {resp.status_code} ({_cf_errors(resp)})"


def _post(
    path: str,
    payload: dict[str, Any],
    *,
    label: str,
    cfg: WorkersAIConfig,
    deps: HttpDeps | None,
) -> dict[str, Any]:
    """POST com retentativa (429/5xx/rede), auth e quota tratados à parte.

    Devolve o corpo JSON (dict). `label` só aparece em log (nome do modelo).
    """
    deps = deps or HttpDeps()
    client = deps.client
    if not cfg.account_id or not cfg.api_token:
        raise WorkersAIError(
            "Workers AI não configurado (WORKERS_AI_ACCOUNT_ID/WORKERS_AI_API_TOKEN)"
        )
    url = f"{cfg.base_url}/accounts/{cfg.account_id}/{path}"
    headers = {"Authorization": f"Bearer {cfg.api_token}"}
    http = client or httpx.Client(timeout=cfg.timeout)
    try:
        attempt = 0
        while True:
            resp: httpx.Response | None = None
            try:
                resp = http.post(url, json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                failure = f"falha de rede ({type(e).__name__})"
            else:
                outcome = _handle_response(resp)
                if isinstance(outcome, dict):
                    return outcome
                failure = outcome
            if attempt >= cfg.max_retries:
                raise WorkersAIError(
                    f"Workers AI falhou após {attempt + 1} tentativa(s): {failure}"
                )
            delay = _retry_delay(resp, attempt)
            logger.warning(
                "Workers AI %s: %s; nova tentativa em %.1fs", label, failure, delay
            )
            deps.sleep(delay)
            attempt += 1
    finally:
        if client is None:
            http.close()


def embed_batch(
    texts: Sequence[str],
    *,
    model: str,
    dim: int,
    cfg: WorkersAIConfig | None = None,
    deps: HttpDeps | None = None,
) -> list[list[float]]:
    """Embeddings de vários textos numa chamada (bge-m3 aceita lista).

    Valida quantidade e dimensão: um vetor de dimensão errada gravado no
    pgvector só explodiria lá na frente, longe da causa."""
    if not texts:
        return []
    result = run_model(model, {"text": list(texts)}, cfg=cfg, deps=deps)
    vectors = _vectors_from_result(result, expected=len(texts), dim=dim)
    tokens = usage.estimate_tokens(sum(len(t) for t in texts))
    usage.emit(
        usage.UsageEvent(
            kind="embed",
            model=model,
            neurons=tokens
            * settings.WORKERS_AI_EMBED_NEURONS_PER_M
            / usage.TOKENS_PER_MILLION,
            input_tokens=tokens,
        )
    )
    return vectors


def _vectors_from_result(result: Any, *, expected: int, dim: int) -> list[list[float]]:
    data: Any = (
        cast(dict[str, Any], result).get("data") if isinstance(result, dict) else None
    )
    if not isinstance(data, list) or len(cast(list[Any], data)) != expected:
        raise WorkersAIError(
            f"resposta de embedding inesperada: esperava {expected} vetores"
        )
    vectors: list[list[float]] = []
    for vec in cast(list[Any], data):
        if not isinstance(vec, list) or len(cast(list[Any], vec)) != dim:
            raise WorkersAIError(f"embedding com dimensão diferente de {dim}")
        vectors.append([float(x) for x in cast(list[float], vec)])
    return vectors


# ---------------------------------------------------------------- chat/visão


@dataclass(frozen=True)
class ChatRequest:
    """Uma chamada de chat. `messages` no formato OpenAI (conteúdo pode ser
    texto ou lista de partes, com `image_url` em data URI para visão)."""

    model: str
    messages: list[dict[str, Any]]
    max_tokens: int = 3072
    temperature: float = 0.2
    json_mode: bool = False
    thinking: bool = False
    kind: str = "llm"


@dataclass(frozen=True)
class ChatResult:
    content: str
    model: str
    input_tokens: int
    output_tokens: int


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def chat_completion(
    req: ChatRequest,
    *,
    cfg: WorkersAIConfig | None = None,
    deps: HttpDeps | None = None,
) -> ChatResult:
    """`/ai/v1/chat/completions`. Com `thinking=False` pede o template sem
    raciocínio (`enable_thinking: false`) e, por garantia, remove qualquer
    bloco `<think>` que venha mesmo assim."""
    cfg = cfg or chat_config_from_settings()
    payload: dict[str, Any] = {
        "model": req.model,
        "messages": req.messages,
        "max_tokens": req.max_tokens,
        "temperature": req.temperature,
        "stream": False,
    }
    if req.json_mode:
        payload["response_format"] = {"type": "json_object"}
    if not req.thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    body = _post("ai/v1/chat/completions", payload, label=req.model, cfg=cfg, deps=deps)
    # Alguns modelos respondem dentro do envelope `result`.
    inner: Any = body.get("result") if "choices" not in body else body
    if not isinstance(inner, dict):
        raise WorkersAIError("resposta de chat sem 'choices'")
    data = cast(dict[str, Any], inner)
    content = _first_choice_text(data)
    usage_raw: Any = data.get("usage")
    usage_d = cast(dict[str, Any], usage_raw) if isinstance(usage_raw, dict) else {}
    in_tok = int(usage_d.get("prompt_tokens") or 0) or usage.estimate_tokens(
        len(json.dumps(req.messages))
    )
    out_tok = int(usage_d.get("completion_tokens") or 0) or usage.estimate_tokens(
        len(content)
    )
    usage.emit(
        usage.UsageEvent(
            kind=req.kind,
            model=req.model,
            neurons=usage.llm_neurons(req.model, in_tok, out_tok),
            input_tokens=in_tok,
            output_tokens=out_tok,
        )
    )
    return ChatResult(
        content=_THINK_RE.sub("", content).strip(),
        model=req.model,
        input_tokens=in_tok,
        output_tokens=out_tok,
    )


def _first_choice_text(data: dict[str, Any]) -> str:
    choices: Any = data.get("choices")
    if isinstance(choices, list) and choices:
        first: Any = cast(list[Any], choices)[0]
        if isinstance(first, dict):
            msg: Any = cast(dict[str, Any], first).get("message")
            if isinstance(msg, dict):
                content: Any = cast(dict[str, Any], msg).get("content")
                if isinstance(content, str):
                    return content
    response: Any = data.get("response")
    if isinstance(response, str):
        return response
    raise WorkersAIError("resposta de chat sem texto")


def chat_config_from_settings() -> WorkersAIConfig:
    base = config_from_settings()
    return WorkersAIConfig(
        account_id=base.account_id,
        api_token=base.api_token,
        base_url=base.base_url,
        timeout=settings.WORKERS_AI_CHAT_TIMEOUT,
        max_retries=base.max_retries,
    )


# ---------------------------------------------------------------- Whisper


@dataclass(frozen=True)
class AudioChunk:
    """Um pedaço de áudio já cortado pelo chamador. `seconds` vai para o
    ledger (o preço do Whisper é por minuto de áudio)."""

    data: bytes
    seconds: float


def transcribe_audio(
    chunk: AudioChunk,
    *,
    model: str,
    language: str,
    cfg: WorkersAIConfig | None = None,
    deps: HttpDeps | None = None,
) -> dict[str, Any]:
    """Um pedaço de áudio -> `result` do Whisper (`text`, `segments`...)."""
    cfg = cfg or chat_config_from_settings()
    payload = {
        "audio": base64.b64encode(chunk.data).decode("ascii"),
        "language": language,
        "vad_filter": True,
    }
    result = run_model(model, payload, cfg=cfg, deps=deps)
    if not isinstance(result, dict):
        raise WorkersAIError("resposta do Whisper sem objeto")
    usage.emit(
        usage.UsageEvent(
            kind="asr",
            model=model,
            neurons=usage.audio_neurons(chunk.seconds),
            audio_seconds=chunk.seconds,
        )
    )
    return cast(dict[str, Any], result)
