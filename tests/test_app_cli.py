"""CLI operacional (`python -m app`): smoke de embedding e re-embedding.

Fronteiras mockadas: workers_ai.embed_batch, db.get_session e
reembed_core.run. Nada fala com Cloudflare nem com Postgres.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from app import cli
from core.knowledge.reembed import ReembedJob, ReembedReport
from core.settings.config import Settings
from infra.llm import workers_ai

ACCOUNT = "conta-ficticia"
SECRET = "segredo-ficticio-nao-pode-vazar"
DIM = 4
BATCH = 7
MAX_BATCHES = 3


def _cfg(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "EMBEDDING_PROVIDER": "workers_ai",
        "EMBEDDING_MODEL": "@cf/baai/bge-m3",
        "EMBEDDING_DIM": DIM,
        "WORKERS_AI_ACCOUNT_ID": ACCOUNT,
        "WORKERS_AI_API_TOKEN": SECRET,
    }
    base.update(overrides)
    return Settings(PROJECT_ROOT="/app", _env_file=None, **base)  # type: ignore[call-arg]


class Capture:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, line: str) -> None:
        self.lines.append(line)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


class FakeSession:
    closed = False

    def close(self) -> None:
        self.closed = True


def _vectors(texts: Sequence[str], **_: Any) -> list[list[float]]:
    return [[0.0] * DIM for _ in texts]


# ---------------------------------------------------------------- embed-smoke


def test_smoke_ok_imprime_so_metadados(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workers_ai, "embed_batch", _vectors)
    out = Capture()
    assert cli.cmd_embed_smoke(_cfg(), out) == cli.EXIT_OK
    assert out.text.startswith("OK model=@cf/baai/bge-m3 vetores=2 dim=4 ")
    assert SECRET not in out.text
    assert ACCOUNT not in out.text


@pytest.mark.parametrize(
    ("overrides", "missing"),
    [
        ({"EMBEDDING_PROVIDER": "ollama"}, "EMBEDDING_PROVIDER"),
        ({"WORKERS_AI_API_TOKEN": ""}, "WORKERS_AI_API_TOKEN"),
        ({"WORKERS_AI_ACCOUNT_ID": ""}, "WORKERS_AI_ACCOUNT_ID"),
    ],
)
def test_smoke_config_faltando(overrides: dict[str, Any], missing: str) -> None:
    out = Capture()
    assert cli.cmd_embed_smoke(_cfg(**overrides), out) == cli.EXIT_CONFIG
    assert missing in out.text


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (workers_ai.WorkersAIAuthError("401"), cli.EXIT_AUTH),
        (workers_ai.WorkersAIError("500"), cli.EXIT_API),
    ],
)
def test_smoke_erros_viram_codigo(
    monkeypatch: pytest.MonkeyPatch, exc: Exception, code: int
) -> None:
    def boom(texts: Sequence[str], **_: Any) -> list[list[float]]:
        raise exc

    monkeypatch.setattr(workers_ai, "embed_batch", boom)
    out = Capture()
    assert cli.cmd_embed_smoke(_cfg(), out) == code
    assert SECRET not in out.text


# ---------------------------------------------------------------- reembed


@pytest.fixture
def fake_run(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"session": FakeSession()}

    def run(session: Any, job: ReembedJob, log: Any = print) -> ReembedReport:
        seen["job"] = job
        return ReembedReport(
            pending_chunks=10, pending_chars=100, estimated_neurons=1, remaining=10
        )

    monkeypatch.setattr(cli.db, "get_session", lambda: seen["session"])
    monkeypatch.setattr(cli.reembed_core, "run", run)
    return seen


def test_reembed_padrao_e_dry_run(fake_run: dict[str, Any]) -> None:
    assert cli.main(["reembed"], cfg=_cfg()) == cli.EXIT_OK
    job: ReembedJob = fake_run["job"]
    assert job.apply is False
    assert job.model == "@cf/baai/bge-m3"
    assert fake_run["session"].closed is True


def test_reembed_repassa_opcoes(fake_run: dict[str, Any]) -> None:
    argv = ["reembed", "--apply", "--batch-size", str(BATCH)]
    argv += ["--max-batches", str(MAX_BATCHES)]
    assert cli.main(argv, cfg=_cfg()) == cli.EXIT_OK
    job: ReembedJob = fake_run["job"]
    assert (job.apply, job.batch_size, job.max_batches) == (True, BATCH, MAX_BATCHES)


def test_reembed_config_faltando_nao_abre_sessao(fake_run: dict[str, Any]) -> None:
    out = Capture()
    code = cli.cmd_reembed(_cfg(EMBEDDING_PROVIDER="ollama"), out=out)
    assert code == cli.EXIT_CONFIG
    assert "job" not in fake_run
    assert fake_run["session"].closed is False


def test_reembed_auth_fecha_sessao(monkeypatch: pytest.MonkeyPatch) -> None:
    session = FakeSession()

    def run(session_: Any, job: ReembedJob, log: Any = print) -> ReembedReport:
        raise workers_ai.WorkersAIAuthError("403")

    monkeypatch.setattr(cli.db, "get_session", lambda: session)
    monkeypatch.setattr(cli.reembed_core, "run", run)
    out = Capture()
    assert cli.cmd_reembed(_cfg(), apply=True, out=out) == cli.EXIT_AUTH
    assert session.closed is True
    assert SECRET not in out.text


def test_comando_obrigatorio() -> None:
    with pytest.raises(SystemExit):
        cli.main([], cfg=_cfg())
