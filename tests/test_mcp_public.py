"""Perfil público do MCP, testado pelo HTTP de verdade (ASGI em memória).

Cobre o que importa para expor na internet: 401 sem token/token errado,
`/healthz` sem token, allowlist EXATA de tools, rotação de hash, limites,
erros genéricos (sem vazar exceção) e limite por token. Banco e embedder
nunca são tocados: `knowledge.search`/`list_documents` são substituídos.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from core.settings.config import Settings
from mcp_server import public, server

TOKEN = "token-ficticio-de-teste-publico"
OTHER_TOKEN = "outro-token-ficticio"
H = hashlib.sha256(TOKEN.encode()).hexdigest()
H_OTHER = hashlib.sha256(OTHER_TOKEN.encode()).hexdigest()
HTTP_OK = 200
HTTP_UNAUTHORIZED = 401
MAX_TOP_K = 3
MAX_QUERY = 20
SNIPPET = 10
LIST_MAX = 4
RATE = 3
MAX_SNIPPETS = 2

ACCEPT = {"Accept": "application/json, text/event-stream"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}


def _cfg(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "MCP_PROFILE": "public",
        "MCP_AUTH_TOKEN_SHA256": H,
        "MCP_PUBLIC_MAX_TOP_K": MAX_TOP_K,
        "MCP_PUBLIC_MAX_QUERY_CHARS": MAX_QUERY,
        "MCP_PUBLIC_SNIPPET_CHARS": SNIPPET,
        "MCP_PUBLIC_LIST_MAX": LIST_MAX,
        "MCP_PUBLIC_RATE_PER_MIN": 100,
    }
    base.update(overrides)
    return Settings(PROJECT_ROOT="/app", _env_file=None, **base)  # type: ignore[call-arg]


def _payload(resp: httpx.Response) -> dict[str, Any]:
    """Corpo JSON-RPC, venha como JSON ou como SSE (`data: {...}`)."""
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[len("data:") :])
        raise AssertionError("SSE sem data")
    return resp.json()


class Session:
    def __init__(self, http: httpx.AsyncClient, token: str | None) -> None:
        self.http = http
        self.headers = dict(ACCEPT)
        if token is not None:
            self.headers["Authorization"] = f"Bearer {token}"
        self._id = 1

    async def initialize(self) -> httpx.Response:
        resp = await self.http.post("/mcp", json=INIT, headers=self.headers)
        if resp.status_code == HTTP_OK:
            sid = resp.headers.get("mcp-session-id")
            if sid:
                self.headers["mcp-session-id"] = sid
            await self.http.post(
                "/mcp",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=self.headers,
            )
        return resp

    async def rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        resp = await self.http.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": self._id, "method": method, "params": params},
            headers=self.headers,
        )
        assert resp.status_code == HTTP_OK, resp.text
        return _payload(resp)

    async def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        body = await self.rpc("tools/call", {"name": tool, "arguments": args})
        result = body["result"]
        if result.get("structuredContent") is not None:
            return result["structuredContent"]
        return json.loads(result["content"][0]["text"])


Scenario = Callable[[httpx.AsyncClient], Awaitable[None]]


def run_http(cfg: Settings, scenario: Scenario) -> None:
    mcp = public.create_public_server(cfg)
    app = mcp.http_app(path="/mcp")

    async def go() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as http:
                await scenario(http)

    asyncio.run(go())


@pytest.fixture
def fake_kb(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {}

    def search(query: str, top_k: int = 5) -> dict[str, Any]:
        calls["search"] = {"query": query, "top_k": top_k}
        return {
            "ok": True,
            "query": query,
            "mode": "fts",
            "results": [
                {
                    "document_id": i,
                    "title": f"t{i}",
                    "source_url": f"https://www.instagram.com/p/{i}/",
                    "summary": "resumo bem comprido que passa do limite",
                    "snippets": ["trecho bem comprido também", "b", "c"],
                    "score": 0.5,
                }
                for i in range(1, 10)
            ],
        }

    def list_documents(**kwargs: Any) -> dict[str, Any]:
        calls["list"] = kwargs
        return {
            "ok": True,
            "total": 0,
            "limit": kwargs["limit"],
            "offset": kwargs["offset"],
            "has_more": False,
            "documents": [],
        }

    monkeypatch.setattr(public.knowledge, "search", search)
    monkeypatch.setattr(public.knowledge, "list_documents", list_documents)
    return calls


# ---------------------------------------------------------------- config


def test_sem_hash_nao_sobe() -> None:
    with pytest.raises(public.PublicConfigError):
        public.create_public_server(_cfg(MCP_AUTH_TOKEN_SHA256=""))


def test_hash_malformado_nao_sobe_e_nao_ecoa() -> None:
    with pytest.raises(public.PublicConfigError) as exc:
        public.create_public_server(_cfg(MCP_AUTH_TOKEN_SHA256=TOKEN))
    assert TOKEN not in str(exc.value)


def test_workers_ai_sem_credencial_nao_sobe() -> None:
    with pytest.raises(public.PublicConfigError, match="WORKERS_AI_API_TOKEN"):
        public.create_public_server(_cfg(EMBEDDING_PROVIDER="workers_ai"))


def test_servidor_full_recusa_perfil_publico(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server.settings, "MCP_PROFILE", "public")
    with pytest.raises(SystemExit):
        server.main()


# ---------------------------------------------------------------- HTTP/auth


def test_healthz_sem_token_e_sem_detalhes() -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        resp = await http.get("/healthz")
        assert resp.status_code == HTTP_OK
        assert resp.json() == {"status": "ok"}

    run_http(_cfg(), scenario)


@pytest.mark.parametrize("token", [None, "token-errado"])
def test_mcp_sem_token_ou_token_errado_401(token: str | None) -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        resp = await Session(http, token).initialize()
        assert resp.status_code == HTTP_UNAUTHORIZED

    run_http(_cfg(), scenario)


def test_tools_list_exatamente_as_duas_publicas() -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        s = Session(http, TOKEN)
        assert (await s.initialize()).status_code == HTTP_OK
        tools = (await s.rpc("tools/list", {}))["result"]["tools"]
        assert {t["name"] for t in tools} == set(public.PUBLIC_TOOLS)
        for t in tools:
            assert t["annotations"]["readOnlyHint"] is True
            assert t["annotations"]["destructiveHint"] is False

    run_http(_cfg(), scenario)


def test_tool_admin_nao_existe_no_publico() -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        s = Session(http, TOKEN)
        await s.initialize()
        # Argumentos VÁLIDOS para a tool do perfil full: se ela existisse aqui,
        # a chamada funcionaria -- o erro tem de vir de "tool inexistente".
        body = await s.rpc(
            "tools/call",
            {
                "name": "ig_import_post",
                "arguments": {"url": "https://www.instagram.com/p/x/"},
            },
        )
        assert body.get("error") or body["result"].get("isError") is True
        text = json.dumps(body)
        assert "ig_import_post" in text
        assert "unknown" in text.lower() or "not found" in text.lower()

    run_http(_cfg(), scenario)


def test_rotacao_aceita_os_dois_hashes() -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        for tok in (TOKEN, OTHER_TOKEN):
            assert (await Session(http, tok).initialize()).status_code == HTTP_OK

    run_http(_cfg(MCP_AUTH_TOKEN_SHA256=f"{H},{H_OTHER}"), scenario)


def test_hash_removido_deixa_de_valer() -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        resp = await Session(http, TOKEN).initialize()
        assert resp.status_code == HTTP_UNAUTHORIZED

    run_http(_cfg(MCP_AUTH_TOKEN_SHA256=H_OTHER), scenario)


# ---------------------------------------------------------------- limites


def test_search_clampa_trunca_e_enxuga_campos(fake_kb: dict[str, Any]) -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        s = Session(http, TOKEN)
        await s.initialize()
        out = await s.call("knowledge_search", {"query": "  pão  ", "top_k": 999})
        assert out["ok"] is True
        assert out["mode"] == "fts"
        assert fake_kb["search"] == {"query": "pão", "top_k": MAX_TOP_K}
        assert len(out["results"]) == MAX_TOP_K
        first = out["results"][0]
        assert set(first) == {
            "document_id",
            "title",
            "source_url",
            "summary",
            "snippets",
        }
        assert len(first["summary"]) <= SNIPPET + 1
        assert len(first["snippets"]) <= MAX_SNIPPETS
        assert all(len(sn) <= SNIPPET + 1 for sn in first["snippets"])

    run_http(_cfg(), scenario)


@pytest.mark.parametrize("query", ["", "   ", "x" * (MAX_QUERY + 1)])
def test_search_rejeita_query_vazia_ou_longa(
    fake_kb: dict[str, Any], query: str
) -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        s = Session(http, TOKEN)
        await s.initialize()
        out = await s.call("knowledge_search", {"query": query})
        assert out["ok"] is False
        assert "search" not in fake_kb

    run_http(_cfg(), scenario)


def test_search_erro_interno_vira_mensagem_generica(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing(query: str, top_k: int = 5) -> dict[str, Any]:
        return {
            "ok": False,
            "error": "search failed: connection to 10.0.0.5:5432 user=insta_kb",
        }

    monkeypatch.setattr(public.knowledge, "search", failing)

    async def scenario(http: httpx.AsyncClient) -> None:
        s = Session(http, TOKEN)
        await s.initialize()
        out = await s.call("knowledge_search", {"query": "x"})
        assert out == {"ok": False, "error": "search unavailable"}

    run_http(_cfg(), scenario)


def test_list_documents_clampa(fake_kb: dict[str, Any]) -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        s = Session(http, TOKEN)
        await s.initialize()
        out = await s.call("kb_list_documents", {"limit": 999, "offset": -5})
        assert out["ok"] is True
        assert fake_kb["list"]["limit"] == LIST_MAX
        assert fake_kb["list"]["offset"] == 0

    run_http(_cfg(), scenario)


def test_limite_por_token(fake_kb: dict[str, Any]) -> None:
    async def scenario(http: httpx.AsyncClient) -> None:
        s = Session(http, TOKEN)
        await s.initialize()
        outs = [
            await s.call("knowledge_search", {"query": "x"}) for _ in range(RATE + 1)
        ]
        assert all(o["ok"] is True for o in outs[:RATE])
        assert outs[RATE]["ok"] is False
        assert "rate limit" in outs[RATE]["error"]

    run_http(_cfg(MCP_PUBLIC_RATE_PER_MIN=RATE), scenario)


# ---------------------------------------------------------------- unidades


def test_rate_limiter_janela_desliza() -> None:
    now = {"t": 0.0}
    limiter = public.RateLimiter(2, clock=lambda: now["t"])
    assert limiter.allow("a")
    assert limiter.allow("a")
    assert not limiter.allow("a")
    assert limiter.allow("b")
    now["t"] = 60.0
    assert limiter.allow("a")


def test_verifier_nao_guarda_token() -> None:
    verifier = public.BearerHashVerifier((H,))
    token = asyncio.run(verifier.verify_token(TOKEN))
    assert token is not None
    assert TOKEN not in token.model_dump_json()
    assert token.client_id == f"token-{H[:8]}"
    assert asyncio.run(verifier.verify_token("errado")) is None
