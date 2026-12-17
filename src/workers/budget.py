"""Budget diário de neurons do worker na nuvem (v2).

- Grava cada chamada paga ao Workers AI no ledger (`ai_usage`), com o
  `ig_pk` da mensagem em processamento.
- Antes de cada mensagem, compara o gasto desde 00:00 UTC com
  `WORKERS_AI_DAILY_NEURON_BUDGET`. Esgotado -> a mensagem volta à fila
  SEM contar tentativa e o worker pausa até o reset (nada vai para a DLQ
  por falta de quota).
- Rajada: com fila >= `LLM_BURST_QUEUE_THRESHOLD`, o modelo de fallback
  (mais barato) vira o primeiro.

Puro onde dá (decisões testáveis sem banco/fila); o IO fica nas funções
`db_*`, injetadas.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime

from core.settings.config import settings
from infra import db
from infra.llm import usage

logger = logging.getLogger(__name__)

_current_pk: ContextVar[str | None] = ContextVar("worker_current_pk", default=None)


def set_current_pk(pk: str | None) -> None:
    _current_pk.set(pk)


@dataclass(frozen=True)
class BudgetState:
    spent: float
    budget: float
    seconds_to_reset: float

    @property
    def exhausted(self) -> bool:
        return self.budget > 0 and self.spent >= self.budget

    @property
    def remaining(self) -> float:
        return max(0.0, self.budget - self.spent)


def check(
    spent_since: Callable[[datetime], float],
    *,
    budget: float,
    now: datetime | None = None,
) -> BudgetState:
    now = now or datetime.now(UTC)
    return BudgetState(
        spent=spent_since(usage.utc_day_start(now)),
        budget=budget,
        seconds_to_reset=usage.seconds_until_reset(now),
    )


def is_burst(queue_depth: int | None, threshold: int) -> bool:
    return threshold > 0 and queue_depth is not None and queue_depth >= threshold


def after_process_action(quota_hit: bool, status: str) -> str:
    """O que fazer com a entrega depois de `process_message`:
    `quota` (devolver à fila + pausar), `done` ou `failed`."""
    if quota_hit:
        return "quota"
    return "done" if status == "done" else "failed"


# ---------------------------------------------------------------- IO (banco)


def db_spent_since(since: datetime) -> float:
    session = db.get_session()
    try:
        return db.neurons_spent_since(session, since)
    finally:
        session.close()


def db_recorder(event: usage.UsageEvent) -> None:
    session = db.get_session()
    try:
        db.record_ai_usage(
            session,
            {
                "kind": event.kind,
                "model": event.model,
                "neurons": event.neurons,
                "input_tokens": event.input_tokens,
                "output_tokens": event.output_tokens,
                "audio_seconds": event.audio_seconds,
                "ig_pk": _current_pk.get(),
            },
        )
    finally:
        session.close()


def install_recorder() -> None:
    """Liga o ledger no banco (chamado na partida do worker)."""
    usage.set_recorder(db_recorder)


def today_state(now: datetime | None = None) -> BudgetState:
    return check(
        db_spent_since, budget=settings.WORKERS_AI_DAILY_NEURON_BUDGET, now=now
    )
