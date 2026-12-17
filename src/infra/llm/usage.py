"""Medição de consumo do Workers AI em neurons (ledger + budget diário).

Este módulo NÃO fala com o banco: calcula neurons, emite um `UsageEvent`
para um gravador injetável e guarda a sinalização de "quota estourada" da
mensagem corrente. Quem grava no banco é o worker (`workers.budget`), que
instala o gravador com `set_recorder`. Sem gravador (MCP público, testes),
o evento só vai para o log.

Tarifas: o preço dos modelos muda e os IDs dos modelos são configuração,
então nada de tabela fixa aqui. `WORKERS_AI_NEURON_RATES` traz
`modelo=entrada:saída` (neurons por milhão de tokens), separado por `;`.
Modelo sem tarifa configurada usa a tarifa PADRÃO, propositalmente alta:
errar para cima só faz o worker pausar antes; errar para baixo estoura a
quota gratuita.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from core.settings.config import Settings, settings

logger = logging.getLogger(__name__)

TOKENS_PER_MILLION = 1_000_000
SECONDS_PER_MINUTE = 60.0
# Mesma aproximação de core.knowledge.reembed (pt-BR ~3 caracteres/token).
CHARS_PER_TOKEN = 3


@dataclass(frozen=True)
class Rate:
    per_m_input: float
    per_m_output: float


@dataclass(frozen=True)
class UsageEvent:
    """Uma chamada paga ao Workers AI. Sem texto, sem token, sem vetor."""

    kind: str  # llm | vision | classify | asr | embed
    model: str
    neurons: float
    input_tokens: int = 0
    output_tokens: int = 0
    audio_seconds: float = 0.0


Recorder = Callable[[UsageEvent], None]


def _log_only(event: UsageEvent) -> None:
    logger.info(
        "workers_ai uso: %s %s neurons=%.1f in=%d out=%d audio_s=%.1f",
        event.kind,
        event.model,
        event.neurons,
        event.input_tokens,
        event.output_tokens,
        event.audio_seconds,
    )


_recorder: Recorder = _log_only
# Por contexto (o worker processa uma mensagem por vez, mas ContextVar não
# vaza entre threads/testes).
_quota_hit: ContextVar[bool] = ContextVar("workers_ai_quota_hit", default=False)


def set_recorder(recorder: Recorder | None) -> None:
    global _recorder  # noqa: PLW0603 -- ponto único de injeção, de propósito
    _recorder = recorder or _log_only


def emit(event: UsageEvent) -> None:
    """Entrega o evento ao gravador. Falha ao gravar NÃO derruba a chamada
    que já foi paga -- só fica no log (o budget fica subestimado nesse
    caso, por isso o padrão do budget já deixa margem)."""
    try:
        _recorder(event)
    except Exception:
        logger.exception("falha ao registrar uso do Workers AI (%s)", event.model)


def mark_quota_exhausted() -> None:
    _quota_hit.set(True)


def quota_exhausted() -> bool:
    return _quota_hit.get()


def reset_quota_flag() -> None:
    _quota_hit.set(False)


def parse_rates(raw: str) -> dict[str, Rate]:
    """`@cf/a/b=26668:204805; @cf/c/d=4119:34868` -> {modelo: Rate}.

    Entrada malformada levanta ValueError (fail-closed na partida do worker,
    em vez de contar errado em silêncio)."""
    rates: dict[str, Rate] = {}
    for chunk in raw.split(";"):
        item = chunk.strip()
        if not item:
            continue
        model, sep, values = item.rpartition("=")
        inp, sep2, out = values.partition(":")
        if not sep or not sep2 or not model.strip():
            raise ValueError(f"tarifa malformada em WORKERS_AI_NEURON_RATES: {item!r}")
        try:
            rates[model.strip()] = Rate(float(inp), float(out))
        except ValueError as exc:
            raise ValueError(
                f"tarifa não numérica em WORKERS_AI_NEURON_RATES: {item!r}"
            ) from exc
    return rates


def rate_for(model: str, cfg: Settings = settings) -> Rate:
    rates = parse_rates(cfg.WORKERS_AI_NEURON_RATES)
    rate = rates.get(model)
    if rate is None:
        return Rate(
            cfg.WORKERS_AI_DEFAULT_NEURONS_PER_M_IN,
            cfg.WORKERS_AI_DEFAULT_NEURONS_PER_M_OUT,
        )
    return rate


def llm_neurons(
    model: str, input_tokens: int, output_tokens: int, cfg: Settings = settings
) -> float:
    rate = rate_for(model, cfg)
    return (
        input_tokens * rate.per_m_input + output_tokens * rate.per_m_output
    ) / TOKENS_PER_MILLION


def audio_neurons(seconds: float, cfg: Settings = settings) -> float:
    return seconds / SECONDS_PER_MINUTE * cfg.WORKERS_AI_WHISPER_NEURONS_PER_MIN


def estimate_tokens(chars: int) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


def utc_day_start(now: datetime) -> datetime:
    """A quota do Workers AI zera às 00:00 UTC."""
    now = now.astimezone(UTC)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def next_reset(now: datetime) -> datetime:
    return utc_day_start(now) + timedelta(days=1)


def seconds_until_reset(now: datetime) -> float:
    return max(0.0, (next_reset(now) - now.astimezone(UTC)).total_seconds())
