"""Cliente HTTP mínimo do Cloudflare Workers AI (REST `/ai/run/{model}`).

Fase 1A: só embeddings (bge-m3 para a consulta da busca e para o
re-embedding). Chat/visão/Whisper entram na fase 1B, reusando `run_model`.

Regras de segurança deste módulo:
- O token só vai no header `Authorization`; nunca em log, exceção ou repr.
- Mensagens de erro carregam status HTTP e os `code`/`message` que a própria
  Cloudflare devolve -- nunca o token, o account id ou o corpo enviado.
- O modelo vem sempre do chamador (settings/env), nunca de constante aqui.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import httpx

from core.settings.config import settings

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


def run_model(
    model: str,
    payload: dict[str, Any],
    *,
    cfg: WorkersAIConfig | None = None,
    deps: HttpDeps | None = None,
) -> Any:
    """POST no modelo e devolve `result` do envelope `{success, result, errors}`."""
    cfg = cfg or config_from_settings()
    deps = deps or HttpDeps()
    client = deps.client
    if not cfg.account_id or not cfg.api_token:
        raise WorkersAIError(
            "Workers AI não configurado (WORKERS_AI_ACCOUNT_ID/WORKERS_AI_API_TOKEN)"
        )
    url = f"{cfg.base_url}/accounts/{cfg.account_id}/ai/run/{model}"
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
                if resp.status_code in _AUTH_STATUS:
                    raise WorkersAIAuthError(
                        f"Workers AI recusou a credencial (HTTP {resp.status_code}: "
                        f"{_cf_errors(resp)})"
                    )
                if resp.status_code == _HTTP_OK:
                    body = resp.json()
                    if body.get("success") is False:
                        raise WorkersAIError(
                            f"Workers AI success=false ({_cf_errors(resp)})"
                        )
                    return body.get("result")
                if resp.status_code not in _RETRY_STATUS:
                    raise WorkersAIError(
                        f"Workers AI HTTP {resp.status_code} ({_cf_errors(resp)})"
                    )
                failure = f"HTTP {resp.status_code} ({_cf_errors(resp)})"
            if attempt >= cfg.max_retries:
                raise WorkersAIError(
                    f"Workers AI falhou após {attempt + 1} tentativa(s): {failure}"
                )
            delay = _retry_delay(resp, attempt)
            logger.warning(
                "Workers AI %s: %s; nova tentativa em %.1fs", model, failure, delay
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
    return _vectors_from_result(result, expected=len(texts), dim=dim)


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
