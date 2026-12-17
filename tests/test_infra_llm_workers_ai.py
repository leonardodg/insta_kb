"""Cliente Workers AI: sem rede -- httpx.MockTransport no lugar da Cloudflare.

O formato da resposta segue o documentado para `@cf/baai/bge-m3`
(`{"success", "result": {"shape", "data"}, "errors"}`); o smoke real da
fase 2A confirma contra a API de verdade.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from infra.llm import workers_ai
from infra.llm.workers_ai import (
    HttpDeps,
    WorkersAIAuthError,
    WorkersAIConfig,
    WorkersAIError,
    embed_batch,
)

TOKEN = "token-ficticio-de-teste"
ACCOUNT = "conta-ficticia"
MODEL = "@modelo/fake-embed"
DIM = 4
EXPECTED_CALLS_AFTER_ONE_RETRY = 2
EXPECTED_CALLS_EXHAUSTED = 3


def _cfg(max_retries: int = 2) -> WorkersAIConfig:
    return WorkersAIConfig(
        account_id=ACCOUNT,
        api_token=TOKEN,
        base_url="https://cf.invalid/client/v4",
        timeout=5.0,
        max_retries=max_retries,
    )


def _ok(vectors: list[list[float]]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "success": True,
            "result": {"shape": [len(vectors), DIM], "data": vectors},
            "errors": [],
            "messages": [],
        },
    )


Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _no_sleep(seconds: float) -> None:
    pass


def _deps(handler: Handler) -> HttpDeps:
    return HttpDeps(client=_client(handler), sleep=_no_sleep)


def test_embed_batch_monta_request_e_le_vetores() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return _ok([[0.1, 0.2, 0.3, 0.4], [1, 2, 3, 4]])

    out = embed_batch(["a", "b"], model=MODEL, dim=DIM, cfg=_cfg(), deps=_deps(handler))
    assert out == [[0.1, 0.2, 0.3, 0.4], [1.0, 2.0, 3.0, 4.0]]
    req = seen[0]
    assert req.url.path == f"/client/v4/accounts/{ACCOUNT}/ai/run/{MODEL}"
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    assert req.read() == b'{"text":["a","b"]}'


def test_lista_vazia_nao_chama_api() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise AssertionError("não deveria chamar a API")

    assert embed_batch([], model=MODEL, dim=DIM, cfg=_cfg(), deps=_deps(handler)) == []


def test_dimensao_errada_falha_alto() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return _ok([[0.1, 0.2]])

    with pytest.raises(WorkersAIError, match="dimensão"):
        embed_batch(["a"], model=MODEL, dim=DIM, cfg=_cfg(), deps=_deps(handler))


def test_quantidade_errada_falha_alto() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return _ok([[0.0] * DIM])

    with pytest.raises(WorkersAIError, match="esperava 2"):
        embed_batch(["a", "b"], model=MODEL, dim=DIM, cfg=_cfg(), deps=_deps(handler))


@pytest.mark.parametrize("status", [401, 403])
def test_auth_nao_retenta_e_nao_vaza_token(status: int) -> None:
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            status, json={"success": False, "errors": [{"code": 10000, "message": "x"}]}
        )

    with pytest.raises(WorkersAIAuthError) as exc:
        embed_batch(["a"], model=MODEL, dim=DIM, cfg=_cfg(), deps=_deps(handler))
    assert len(calls) == 1
    assert TOKEN not in str(exc.value)
    assert ACCOUNT not in str(exc.value)


def test_429_retenta_respeitando_retry_after() -> None:
    responses = [
        httpx.Response(429, headers={"retry-after": "3"}, json={"errors": []}),
        _ok([[0.0] * DIM]),
    ]
    sleeps: list[float] = []
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return responses.pop(0)

    out = embed_batch(
        ["a"],
        model=MODEL,
        dim=DIM,
        cfg=_cfg(),
        deps=HttpDeps(client=_client(handler), sleep=sleeps.append),
    )
    assert out == [[0.0] * DIM]
    assert len(calls) == EXPECTED_CALLS_AFTER_ONE_RETRY
    assert sleeps == [3.0]


def test_5xx_esgota_tentativas_com_mensagem_sem_segredo() -> None:
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, json={"errors": [{"code": 3040, "message": "busy"}]})

    with pytest.raises(WorkersAIError) as exc:
        embed_batch(
            ["a"],
            model=MODEL,
            dim=DIM,
            cfg=_cfg(max_retries=2),
            deps=_deps(handler),
        )
    assert len(calls) == EXPECTED_CALLS_EXHAUSTED
    assert "3040:busy" in str(exc.value)
    assert TOKEN not in str(exc.value)


def test_timeout_retenta() -> None:
    state = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ReadTimeout("lento", request=req)
        return _ok([[0.0] * DIM])

    out = embed_batch(
        ["a"],
        model=MODEL,
        dim=DIM,
        cfg=_cfg(),
        deps=_deps(handler),
    )
    assert out == [[0.0] * DIM]


def test_4xx_permanente_nao_retenta() -> None:
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, json={"errors": [{"code": 5006, "message": "bad"}]})

    with pytest.raises(WorkersAIError, match="HTTP 400"):
        embed_batch(["a"], model=MODEL, dim=DIM, cfg=_cfg(), deps=_deps(handler))
    assert len(calls) == 1


def test_sem_credencial_falha_antes_de_chamar() -> None:
    cfg = WorkersAIConfig(
        account_id="", api_token="", base_url="https://x", timeout=1, max_retries=0
    )
    with pytest.raises(WorkersAIError, match="não configurado"):
        workers_ai.run_model(MODEL, {"text": ["a"]}, cfg=cfg)


def test_repr_da_config_nao_mostra_token() -> None:
    assert TOKEN not in repr(_cfg())
