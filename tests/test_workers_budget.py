"""Budget diário de neurons no worker (v2): nada vai para a DLQ por quota.

Sem fila e sem banco: canal falso, ledger falso, process_message falso.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from infra.llm import usage
from workers import budget
from workers import ig_worker as mod

BUDGET = 9000.0
NOW = datetime(2026, 12, 17, 23, 0, tzinfo=UTC)
ONE_HOUR = 3600.0
BURST_AT = 50


# ---------------------------------------------------------------- puro


def test_check_soma_desde_meia_noite_utc() -> None:
    seen: list[datetime] = []

    def spent(since: datetime) -> float:
        seen.append(since)
        return BUDGET

    state = budget.check(spent, budget=BUDGET, now=NOW)
    assert seen == [datetime(2026, 12, 17, tzinfo=UTC)]
    assert state.exhausted is True
    assert state.remaining == 0
    assert state.seconds_to_reset == pytest.approx(ONE_HOUR)


def test_budget_zero_desliga_o_limite() -> None:
    assert budget.check(lambda _s: 1e9, budget=0, now=NOW).exhausted is False


@pytest.mark.parametrize(
    ("depth", "threshold", "expected"),
    [
        (BURST_AT, BURST_AT, True),
        (BURST_AT - 1, BURST_AT, False),
        (999, 0, False),
        (None, 1, False),
    ],
)
def test_rajada(depth: int | None, threshold: int, expected: bool) -> None:
    assert budget.is_burst(depth, threshold) is expected


@pytest.mark.parametrize(
    ("quota", "status", "action"),
    [
        (True, "done", "quota"),
        (True, "failed", "quota"),
        (False, "done", "done"),
        (False, "x", "failed"),
    ],
)
def test_acao_depois_do_processamento(quota: bool, status: str, action: str) -> None:
    assert budget.after_process_action(quota, status) == action


# ---------------------------------------------------------------- worker


class FakeChannel:
    def __init__(self) -> None:
        self.nacked: list[tuple[int, bool]] = []
        self.later: list[float] = []
        self.connection = SimpleNamespace(call_later=self._later)

    def _later(self, seconds: float, fn: Any) -> None:
        self.later.append(seconds)
        self.fn = fn

    def basic_nack(self, tag: int, requeue: bool) -> None:
        self.nacked.append((tag, requeue))

    def basic_cancel(self, tag: Any) -> None:
        pass

    def basic_consume(self, **kw: Any) -> str:
        return "tag-novo"


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """_on_work com o budget LIGADO e todas as dependências falsas."""
    calls: dict[str, Any] = {"process": 0, "dlq": [], "ack": 0, "paused": []}
    monkeypatch.setattr(mod, "_BUDGET_ON", True)
    monkeypatch.setattr(mod, "_now", lambda: NOW)

    def parse(body: bytes) -> dict[str, Any]:
        return {"ok": True, "message": {"ig_pk": "9"}}

    def session() -> SimpleNamespace:
        return SimpleNamespace(close=lambda: None)

    def exists(s: Any, ig_pk: Any) -> bool:
        return False

    def noop(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(mod.ig_queue, "parse_message", parse)
    monkeypatch.setattr(mod.db, "get_session", session)
    monkeypatch.setattr(mod.db, "document_exists", exists)
    monkeypatch.setattr(mod, "_discard_media", noop)
    monkeypatch.setattr(mod, "record_progress", noop)
    monkeypatch.setattr(mod, "pace_after", noop)

    def ack(ch: Any, method: Any) -> None:
        calls["ack"] += 1

    def dlq(ch: Any, props: Any, body: bytes, *, permanente: bool) -> None:
        calls["dlq"].append(permanente)

    monkeypatch.setattr(mod, "safe_ack", ack)
    monkeypatch.setattr(mod, "requeue_or_dead_letter", dlq)
    monkeypatch.setattr(mod, "_pause_hook", [calls["paused"].append])
    usage.reset_quota_flag()
    return calls


def _spent(monkeypatch: pytest.MonkeyPatch, value: float) -> None:
    def state(now: datetime | None = None) -> budget.BudgetState:
        return budget.check(lambda _s: value, budget=BUDGET, now=NOW)

    monkeypatch.setattr(budget, "today_state", state)


def _process(calls: dict[str, Any], *, quota: bool, status: str = "done") -> Any:
    def fake(msg: Any, *, deps: Any) -> dict[str, Any]:
        calls["process"] += 1
        if quota:
            usage.mark_quota_exhausted()
        return {"status": status, "document_id": 1, "error": "x"}

    return fake


def test_budget_esgotado_devolve_a_fila_e_pausa_sem_processar(
    monkeypatch: pytest.MonkeyPatch, worker: dict[str, Any]
) -> None:
    _spent(monkeypatch, BUDGET)
    monkeypatch.setattr(mod, "process_message", _process(worker, quota=False))
    ch = FakeChannel()
    mod._on_work(ch, SimpleNamespace(delivery_tag=7), None, b"{}")  # pyright: ignore[reportPrivateUsage]
    assert worker["process"] == 0
    assert ch.nacked == [(7, True)]
    assert worker["paused"] == [pytest.approx(ONE_HOUR)]
    assert worker["dlq"] == []
    assert worker["ack"] == 0  # nack, não ack


def test_quota_no_meio_devolve_a_fila_sem_dlq(
    monkeypatch: pytest.MonkeyPatch, worker: dict[str, Any]
) -> None:
    _spent(monkeypatch, 0.0)
    monkeypatch.setattr(
        mod, "process_message", _process(worker, quota=True, status="failed")
    )
    ch = FakeChannel()
    mod._on_work(ch, SimpleNamespace(delivery_tag=3), None, b"{}")  # pyright: ignore[reportPrivateUsage]
    assert worker["process"] == 1
    assert ch.nacked == [(3, True)]
    assert worker["dlq"] == []
    assert len(worker["paused"]) == 1


def test_falha_comum_continua_indo_para_retry(
    monkeypatch: pytest.MonkeyPatch, worker: dict[str, Any]
) -> None:
    _spent(monkeypatch, 0.0)
    monkeypatch.setattr(
        mod, "process_message", _process(worker, quota=False, status="failed")
    )
    ch = FakeChannel()
    mod._on_work(ch, SimpleNamespace(delivery_tag=1), None, b"{}")  # pyright: ignore[reportPrivateUsage]
    assert worker["dlq"] == [False]
    assert ch.nacked == []
    assert worker["ack"] == 1


def test_ledger_ilegivel_nao_trava_o_worker(
    monkeypatch: pytest.MonkeyPatch, worker: dict[str, Any]
) -> None:
    def boom(now: Any = None) -> Any:
        raise RuntimeError("db")

    monkeypatch.setattr(budget, "today_state", boom)
    monkeypatch.setattr(mod, "process_message", _process(worker, quota=False))
    mod._on_work(FakeChannel(), SimpleNamespace(delivery_tag=1), None, b"{}")  # pyright: ignore[reportPrivateUsage]
    assert worker["process"] == 1


# ---------------------------------------------------------------- pausa/retomada


def _noop_work(*a: Any) -> None:
    return None


def test_pausa_agenda_retomada_e_stop_manual_cancela() -> None:
    ctrl = mod._Control()  # pyright: ignore[reportPrivateUsage]
    ch = FakeChannel()
    ctrl.state.update({"canal": ch, "tag": "t", "on_work": _noop_work})
    ctrl.pause_for(ONE_HOUR)
    assert ctrl.state["paused"] is True
    assert ch.later and ch.later[0] > ONE_HOUR

    # "stop" manual durante a pausa automática: a retomada não acontece.
    ctrl.on_control(ch, SimpleNamespace(delivery_tag=1), None, b'{"command": "stop"}')
    ch.fn()
    assert ctrl.state["paused"] is True


def test_retomada_automatica_volta_a_consumir() -> None:
    ctrl = mod._Control()  # pyright: ignore[reportPrivateUsage]
    ch = FakeChannel()
    ctrl.state.update({"canal": ch, "tag": "t", "on_work": _noop_work})
    ctrl.pause_for(10.0)
    ch.fn()
    assert ctrl.state["paused"] is False
    assert ctrl.state["tag"] == "tag-novo"


def test_config_incompleta_impede_a_partida(monkeypatch: pytest.MonkeyPatch) -> None:
    def errors(cfg: Any) -> list[str]:
        return ["LLM_MODEL"]

    monkeypatch.setattr(mod, "worker_config_errors", errors)
    with pytest.raises(SystemExit):
        mod._check_config_or_exit()  # pyright: ignore[reportPrivateUsage]
