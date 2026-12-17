"""v2: chat/visão/Whisper no Workers AI, ledger de neurons e quota.

Sem rede: httpx.MockTransport no lugar da Cloudflare. O formato de chat é o
OpenAI-compatível (`choices[0].message.content` + `usage`).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from core.settings.config import Settings, worker_config_errors
from infra.llm import client, usage, workers_ai
from infra.llm.workers_ai import (
    AudioChunk,
    ChatRequest,
    HttpDeps,
    WorkersAIConfig,
    WorkersAIError,
    WorkersAIQuotaError,
)

TOKEN = "token-ficticio-v2"
PRIMARY = "@cf/fake/principal"
FALLBACK = "@cf/fake/fallback"
IN_TOK = 1000
OUT_TOK = 200
RATE_IN = 10000.0
RATE_OUT = 50000.0
WHISPER_RATE = 46.63
HTTP_TOO_MANY = 429
HTTP_BAD_GATEWAY = 502


def _cfg() -> WorkersAIConfig:
    return WorkersAIConfig(
        account_id="conta",
        api_token=TOKEN,
        base_url="https://cf.invalid/client/v4",
        timeout=5.0,
        max_retries=0,
    )


def _settings(**overrides: Any) -> Settings:
    return Settings(PROJECT_ROOT="/app", _env_file=None, **overrides)  # type: ignore[call-arg]


def _deps(handler: Any) -> HttpDeps:
    return HttpDeps(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _s: None,
    )


def _chat_ok(content: str) -> dict[str, Any]:
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": IN_TOK, "completion_tokens": OUT_TOK},
    }


@pytest.fixture
def events() -> Iterator[list[usage.UsageEvent]]:
    got: list[usage.UsageEvent] = []
    usage.set_recorder(got.append)
    usage.reset_quota_flag()
    yield got
    usage.set_recorder(None)
    usage.reset_quota_flag()


# ---------------------------------------------------------------- tarifas


def test_parse_rates_e_padrao_conservador() -> None:
    cfg = _settings(WORKERS_AI_NEURON_RATES=f"{PRIMARY}={RATE_IN}:{RATE_OUT}")
    assert usage.rate_for(PRIMARY, cfg) == usage.Rate(RATE_IN, RATE_OUT)
    sem_tarifa = usage.rate_for("@cf/desconhecido", cfg)
    assert sem_tarifa.per_m_output >= RATE_OUT  # padrão é alto de propósito
    expected = (IN_TOK * RATE_IN + OUT_TOK * RATE_OUT) / 1_000_000
    assert usage.llm_neurons(PRIMARY, IN_TOK, OUT_TOK, cfg) == pytest.approx(expected)


@pytest.mark.parametrize("raw", ["semigual", "@cf/x=1", "@cf/x=a:b", "=1:2"])
def test_parse_rates_malformado_falha(raw: str) -> None:
    with pytest.raises(ValueError, match="WORKERS_AI_NEURON_RATES"):
        usage.parse_rates(raw)


def test_audio_neurons_por_minuto() -> None:
    cfg = _settings(WORKERS_AI_WHISPER_NEURONS_PER_MIN=WHISPER_RATE)
    assert usage.audio_neurons(120.0, cfg) == pytest.approx(2 * WHISPER_RATE)


def test_reset_da_quota_e_meia_noite_utc() -> None:
    now = datetime(2026, 12, 17, 22, 30, tzinfo=UTC)
    assert usage.next_reset(now) == datetime(2026, 12, 18, tzinfo=UTC)
    assert usage.seconds_until_reset(now) == pytest.approx(90 * 60)


# ---------------------------------------------------------------- chat


def test_chat_envia_formato_openai_sem_thinking_e_registra_uso(
    events: list[usage.UsageEvent],
) -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        seen["auth"] = req.headers["authorization"]
        return httpx.Response(200, json=_chat_ok('<think>x</think>{"a": 1}'))

    out = workers_ai.chat_completion(
        ChatRequest(
            model=PRIMARY,
            messages=[{"role": "user", "content": "oi"}],
            json_mode=True,
        ),
        cfg=_cfg(),
        deps=_deps(handler),
    )
    assert seen["url"].endswith("/accounts/conta/ai/v1/chat/completions")
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert seen["body"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert out.content == '{"a": 1}'  # bloco <think> removido
    assert (out.input_tokens, out.output_tokens) == (IN_TOK, OUT_TOK)
    assert len(events) == 1
    assert events[0].model == PRIMARY
    assert events[0].neurons > 0
    assert TOKEN not in repr(events[0])


def test_chat_com_thinking_nao_manda_desligar(events: list[usage.UsageEvent]) -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=_chat_ok("ok"))

    workers_ai.chat_completion(
        ChatRequest(model=PRIMARY, messages=[], thinking=True),
        cfg=_cfg(),
        deps=_deps(handler),
    )
    assert "chat_template_kwargs" not in seen["body"]


def test_quota_diaria_nao_retenta_e_sinaliza(events: list[usage.UsageEvent]) -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(
            HTTP_TOO_MANY,
            json={
                "success": False,
                "errors": [
                    {"code": 4006, "message": "daily free allocation of neurons used"}
                ],
            },
        )

    cfg = WorkersAIConfig("conta", TOKEN, "https://cf.invalid/client/v4", 5.0, 3)
    with pytest.raises(WorkersAIQuotaError):
        workers_ai.chat_completion(
            ChatRequest(model=PRIMARY, messages=[]), cfg=cfg, deps=_deps(handler)
        )
    assert calls["n"] == 1
    assert usage.quota_exhausted() is True
    assert events == []


def test_whisper_manda_base64_e_registra_minutos(
    events: list[usage.UsageEvent],
) -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"success": True, "result": {"text": "olá"}})

    out = workers_ai.transcribe_audio(
        AudioChunk(data=b"\x00\x01", seconds=90.0),
        model="@cf/fake/whisper",
        language="pt",
        cfg=_cfg(),
        deps=_deps(handler),
    )
    assert out["text"] == "olá"
    assert seen["url"].endswith("/ai/run/@cf/fake/whisper")
    assert seen["body"]["audio"] == "AAE="
    assert seen["body"]["language"] == "pt"
    assert events[0].kind == "asr"
    assert events[0].audio_seconds == pytest.approx(90.0)


def test_gravador_com_erro_nao_derruba_a_chamada() -> None:
    def boom(_e: usage.UsageEvent) -> None:
        raise RuntimeError("banco fora")

    usage.set_recorder(boom)
    try:
        usage.emit(usage.UsageEvent(kind="llm", model=PRIMARY, neurons=1.0))
    finally:
        usage.set_recorder(None)


# ---------------------------------------------------------------- fallback


@pytest.fixture
def wai_client(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """client.py configurado para workers_ai com principal/fallback; devolve
    a lista de modelos chamados, na ordem."""
    monkeypatch.setattr(client, "LLM_PROVIDER", "workers_ai")
    monkeypatch.setattr(client, "LLM_MODEL", PRIMARY)
    monkeypatch.setattr(client, "LLM_FALLBACK_MODEL", FALLBACK)
    monkeypatch.setattr(client, "LLM_FALLBACK_THINKING", False)
    return []


def _fake_chat(calls: list[str], fail: set[str], reply: str = '{"resumo": "r"}') -> Any:
    def chat(req: ChatRequest, **_: Any) -> workers_ai.ChatResult:
        calls.append(req.model)
        if req.model in fail:
            raise WorkersAIError("HTTP 502")
        return workers_ai.ChatResult(reply, req.model, 1, 1)

    return chat


def test_principal_falha_cai_no_fallback_e_registra_o_modelo_real(
    monkeypatch: pytest.MonkeyPatch, wai_client: list[str]
) -> None:
    monkeypatch.setattr(
        workers_ai, "chat_completion", _fake_chat(wai_client, {PRIMARY})
    )
    out = client.generate_structured("material")
    assert out["ok"] is True
    assert out["model"] == FALLBACK
    assert wai_client == [PRIMARY, FALLBACK]


def test_quota_nao_troca_de_modelo(
    monkeypatch: pytest.MonkeyPatch, wai_client: list[str]
) -> None:
    def chat(req: ChatRequest, **_: Any) -> workers_ai.ChatResult:
        wai_client.append(req.model)
        raise WorkersAIQuotaError("quota")

    monkeypatch.setattr(workers_ai, "chat_completion", chat)
    out = client.generate_structured("material")
    assert out["ok"] is False
    assert wai_client == [PRIMARY]


def test_json_invalido_segunda_tentativa_vai_ao_fallback(
    monkeypatch: pytest.MonkeyPatch, wai_client: list[str]
) -> None:
    def chat(req: ChatRequest, **_: Any) -> workers_ai.ChatResult:
        wai_client.append(req.model)
        reply = "não é json" if req.model == PRIMARY else '{"resumo": "r"}'
        return workers_ai.ChatResult(reply, req.model, 1, 1)

    monkeypatch.setattr(workers_ai, "chat_completion", chat)
    out = client.generate_structured("material")
    assert out["ok"] is True
    assert out["model"] == FALLBACK
    assert wai_client == [PRIMARY, FALLBACK]


def test_rajada_comeca_pelo_fallback(
    monkeypatch: pytest.MonkeyPatch, wai_client: list[str]
) -> None:
    monkeypatch.setattr(workers_ai, "chat_completion", _fake_chat(wai_client, set()))
    client.set_burst(True)
    try:
        out = client.generate_structured("material")
    finally:
        client.set_burst(False)
    assert out["model"] == FALLBACK
    assert wai_client == [FALLBACK]


def test_fallback_vai_sem_thinking(
    monkeypatch: pytest.MonkeyPatch, wai_client: list[str]
) -> None:
    monkeypatch.setattr(client, "LLM_THINKING", True)
    seen: list[tuple[str, bool]] = []

    def chat(req: ChatRequest, **_: Any) -> workers_ai.ChatResult:
        seen.append((req.model, req.thinking))
        if req.model == PRIMARY:
            raise WorkersAIError("x")
        return workers_ai.ChatResult('{"resumo": "r"}', req.model, 1, 1)

    monkeypatch.setattr(workers_ai, "chat_completion", chat)
    client.generate_structured("material")
    assert seen == [(PRIMARY, True), (FALLBACK, False)]


def test_visao_workers_ai_manda_imagem_em_data_uri(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from PIL import Image  # noqa: PLC0415

    img = tmp_path / "a.png"
    Image.new("RGB", (4, 4)).save(img)
    seen: list[ChatRequest] = []

    def chat(req: ChatRequest, **_: Any) -> workers_ai.ChatResult:
        seen.append(req)
        return workers_ai.ChatResult("texto na tela", req.model, 1, 1)

    monkeypatch.setattr(client, "VISION_PROVIDER", "workers_ai")
    monkeypatch.setattr(client, "WAI_VISION_MODEL", FALLBACK)
    monkeypatch.setattr(workers_ai, "chat_completion", chat)
    out = client.read_screen(str(img))
    assert out == {"ok": True, "text": "texto na tela"}
    parts = seen[0].messages[0]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert seen[0].kind == "vision"


# ---------------------------------------------------------------- config


def test_worker_config_exige_modelos_na_nuvem() -> None:
    cfg = _settings(
        LLM_PROVIDER="workers_ai",
        LLM_MODEL="",
        VISION_PROVIDER="workers_ai",
        TRANSCRIBER_PROVIDER="workers_ai",
    )
    errors = worker_config_errors(cfg)
    for name in (
        "WORKERS_AI_ACCOUNT_ID",
        "WORKERS_AI_API_TOKEN",
        "LLM_MODEL",
        "LLM_FALLBACK_MODEL",
        "VISION_MODEL",
        "WHISPER_REMOTE_MODEL",
    ):
        assert name in errors


def test_worker_config_local_continua_valido() -> None:
    assert worker_config_errors(_settings()) == []


def test_worker_config_tarifa_malformada() -> None:
    assert "WORKERS_AI_NEURON_RATES" in worker_config_errors(
        _settings(WORKERS_AI_NEURON_RATES="lixo")
    )


def test_status_502_sem_retentativa_vira_erro(events: list[usage.UsageEvent]) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTP_BAD_GATEWAY, json={"errors": []})

    with pytest.raises(WorkersAIError):
        workers_ai.chat_completion(
            ChatRequest(model=PRIMARY, messages=[]), cfg=_cfg(), deps=_deps(handler)
        )
    assert usage.quota_exhausted() is False
