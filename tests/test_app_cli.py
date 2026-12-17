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


# ---------------------------------------------------------------- v2


def test_usage_soma_e_mostra_o_budget() -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    seen: list[datetime] = []

    def rows(since: datetime) -> list[tuple[str, str, int, float]]:
        seen.append(since)
        return [("llm", "@cf/a", 3, 100.0), ("asr", "@cf/w", 1, 46.63)]

    lines: list[str] = []
    now = datetime(2026, 12, 17, 12, tzinfo=UTC)
    code = cli.cmd_usage(_cfg(), rows_since=rows, now=now, out=lines.append)
    assert code == cli.EXIT_OK
    assert seen == [datetime(2026, 12, 17, tzinfo=UTC)]
    assert "total 146.6 / budget 9000" in lines[-1]


class _FakeIG:
    def collections(self) -> list[Any]:
        from types import SimpleNamespace  # noqa: PLC0415

        return [SimpleNamespace(id="ALL", name="", type="ALL_MEDIA_AUTO_COLLECTION")]

    def collection_medias_v1_chunk(self, pk: str, max_id: str = "") -> Any:
        from types import SimpleNamespace  # noqa: PLC0415

        medias = [
            SimpleNamespace(pk=p, media_type=1, code="c", caption_text="", user=None)
            for p in (3, 2, 1)
        ]
        return medias, ""


def _sync_deps(published: list[str]) -> cli.SyncDeps:
    def opener() -> cli.Publisher:
        def pub(msg: dict[str, Any]) -> None:
            published.append(msg["ig_pk"])

        return pub, lambda: None

    return cli.SyncDeps(
        make_client=_FakeIG, existing_pks=lambda: {"1"}, open_publisher=opener
    )


def test_sync_saved_dry_run_nao_publica() -> None:
    published: list[str] = []
    lines: list[str] = []
    code = cli.cmd_sync_saved(
        _cfg(), apply=False, deps=_sync_deps(published), out=lines.append
    )
    assert code == cli.EXIT_OK
    assert published == []
    assert lines[-1] == "2 a publicar (dry-run)"


def test_sync_saved_apply_publica_so_os_novos() -> None:
    published: list[str] = []
    code = cli.cmd_sync_saved(
        _cfg(), apply=True, deps=_sync_deps(published), out=lambda _l: None
    )
    assert code == cli.EXIT_OK
    assert published == ["3", "2"]


def test_parser_tem_os_comandos_v2() -> None:
    parser = cli.build_parser()
    assert parser.parse_args(["sync-saved"]).apply is False
    assert parser.parse_args(["sync-saved", "--apply"]).apply is True
    assert parser.parse_args(["usage"]).command == "usage"


def _wai_cfg(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "LLM_PROVIDER": "workers_ai",
        "LLM_MODEL": "@cf/fake/principal",
        "LLM_FALLBACK_MODEL": "@cf/fake/fallback",
        "VISION_PROVIDER": "workers_ai",
        "VISION_MODEL": "@cf/fake/visao",
        "TRANSCRIBER_PROVIDER": "workers_ai",
        "WHISPER_REMOTE_MODEL": "@cf/fake/whisper",
    }
    base.update(overrides)
    return _cfg(**base)


def _smoke_deps(
    seen: list[str], *, fail: str | None = None, audio: bytes | None = b"mp3"
) -> cli.ModelsSmokeDeps:
    def chat(req: workers_ai.ChatRequest) -> workers_ai.ChatResult:
        seen.append(f"{req.kind}:{req.model}:{req.thinking}")
        if req.model == fail:
            raise workers_ai.WorkersAIError("HTTP 400")
        return workers_ai.ChatResult("OK", req.model, 5, 1)

    def transcribe(
        chunk: workers_ai.AudioChunk, model: str, language: str
    ) -> dict[str, Any]:
        seen.append(f"asr:{model}:{language}")
        return {"text": ""}

    return cli.ModelsSmokeDeps(
        chat=chat,
        transcribe=transcribe,
        make_audio=lambda: audio,
        make_image_b64=lambda: "iVBORw0KGgo=",
    )


def test_models_smoke_chama_cada_modelo_uma_vez() -> None:
    seen: list[str] = []
    lines: list[str] = []
    code = cli.cmd_models_smoke(_wai_cfg(), deps=_smoke_deps(seen), out=lines.append)
    assert code == cli.EXIT_OK
    assert seen == [
        "llm:@cf/fake/principal:False",
        "llm:@cf/fake/fallback:False",
        "vision:@cf/fake/visao:False",
        "asr:@cf/fake/whisper:pt",
    ]
    assert all(line.startswith("OK ") for line in lines)
    assert all(SECRET not in line for line in lines)


def test_models_smoke_falha_de_um_modelo_da_exit_api_e_segue() -> None:
    seen: list[str] = []
    lines: list[str] = []
    code = cli.cmd_models_smoke(
        _wai_cfg(), deps=_smoke_deps(seen, fail="@cf/fake/fallback"), out=lines.append
    )
    assert code == cli.EXIT_API
    assert any(line.startswith("ERRO fallback") for line in lines)
    assert len(seen) == len(lines)  # continuou testando os outros


def test_models_smoke_sem_ffmpeg() -> None:
    lines: list[str] = []
    code = cli.cmd_models_smoke(
        _wai_cfg(), deps=_smoke_deps([], audio=None), out=lines.append
    )
    assert code == cli.EXIT_CONFIG
    assert "ffmpeg" in lines[-1]


def test_models_smoke_config_faltando_nao_chama_nada() -> None:
    seen: list[str] = []
    lines: list[str] = []
    code = cli.cmd_models_smoke(
        _wai_cfg(LLM_FALLBACK_MODEL=""), deps=_smoke_deps(seen), out=lines.append
    )
    assert code == cli.EXIT_CONFIG
    assert seen == []
    assert "LLM_FALLBACK_MODEL" in lines[0]
