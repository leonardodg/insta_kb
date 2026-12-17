#!/usr/bin/env python3
"""Verifica o MCP público de ponta a ponta, como o Muse faria.

Uso (o token é pedido SEM eco; nunca vai para argv, histórico ou log):
    python scripts/mcp_public_check.py https://insta-kb.leodg.dev/mcp
    python scripts/mcp_public_check.py http://insta-kb-mcp:8849/mcp --query "pão"

Também aceita o token por stdin (`--token-stdin`), para quando não há TTY.

Faz: (1) POST sem token -> espera 401; (2) initialize com token -> 200;
(3) tools/list -> espera EXATAMENTE knowledge_search e kb_list_documents;
(4) uma knowledge_search -> imprime ok, mode, nº de resultados e latência.
Imprime só nomes, contagens e tempos -- nunca o token nem o conteúdo.

Saída 0 = tudo certo; 1 = alguma checagem falhou; 2 = uso/conexão.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from typing import Any, cast

import httpx

EXPECTED_TOOLS = {"knowledge_search", "kb_list_documents"}
HTTP_OK = 200
HTTP_UNAUTHORIZED = 401
TIMEOUT = 30.0
ACCEPT = "application/json, text/event-stream"


def _payload(resp: httpx.Response) -> dict[str, Any]:
    """Corpo JSON-RPC, venha como JSON puro ou como SSE (`data: {...}`)."""
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return cast(dict[str, Any], json.loads(line[len("data:") :]))
        raise ValueError("resposta SSE sem linha data:")
    return cast(dict[str, Any], resp.json())


def _rpc(method: str, params: dict[str, Any], rid: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}


INIT_PARAMS: dict[str, Any] = {
    "protocolVersion": "2025-03-26",
    "capabilities": {},
    "clientInfo": {"name": "mcp_public_check", "version": "1"},
}


def _check(label: str, ok: bool, detail: str = "") -> bool:
    print(f"{'OK  ' if ok else 'FALHA'} {label}{(' -- ' + detail) if detail else ''}")
    return ok


def run(url: str, token: str, query: str) -> bool:
    base = {"Content-Type": "application/json", "Accept": ACCEPT}
    results: list[bool] = []
    with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as http:
        resp = http.post(url, json=_rpc("initialize", INIT_PARAMS, 1), headers=base)
        results.append(
            _check(
                "sem token -> 401",
                resp.status_code == HTTP_UNAUTHORIZED,
                f"status={resp.status_code}",
            )
        )

        auth = {**base, "Authorization": f"Bearer {token}"}
        resp = http.post(url, json=_rpc("initialize", INIT_PARAMS, 1), headers=auth)
        if not _check(
            "initialize com token -> 200",
            resp.status_code == HTTP_OK,
            f"status={resp.status_code}",
        ):
            return False
        sid = resp.headers.get("mcp-session-id")
        if sid:
            auth["mcp-session-id"] = sid
        http.post(
            url,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=auth,
        )

        body = _payload(http.post(url, json=_rpc("tools/list", {}, 2), headers=auth))
        names = {t["name"] for t in body.get("result", {}).get("tools", [])}
        results.append(
            _check(
                "tools/list = exatamente as 2 públicas",
                names == EXPECTED_TOOLS,
                ", ".join(sorted(names)),
            )
        )

        started = time.monotonic()
        body = _payload(
            http.post(
                url,
                json=_rpc(
                    "tools/call",
                    {
                        "name": "knowledge_search",
                        "arguments": {"query": query, "top_k": 3},
                    },
                    3,
                ),
                headers=auth,
            )
        )
        ms = int((time.monotonic() - started) * 1000)
        result = body.get("result", {})
        out = result.get("structuredContent")
        if out is None and result.get("content"):
            out = json.loads(result["content"][0]["text"])
        out = cast(dict[str, Any], out or {})
        results.append(
            _check(
                "knowledge_search",
                out.get("ok") is True,
                f"mode={out.get('mode')} resultados={len(out.get('results', []))} "
                f"latencia_ms={ms}",
            )
        )
    return all(results)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verifica o MCP público (401, tools/list, busca)."
    )
    parser.add_argument("url", help="URL do endpoint /mcp")
    parser.add_argument("--query", default="receita", help="consulta de teste")
    parser.add_argument(
        "--token-stdin", action="store_true", help="lê o token da 1a linha do stdin"
    )
    args = parser.parse_args()

    token = (
        sys.stdin.readline().strip()
        if args.token_stdin
        else getpass.getpass("Token do MCP (não aparece): ").strip()
    )
    if not token:
        print("token vazio", file=sys.stderr)
        return 2
    try:
        ok = run(args.url, token, args.query)
    except (httpx.HTTPError, ValueError) as exc:
        # Só o tipo: a mensagem de alguns erros inclui a URL/headers.
        print(f"erro de conexão/protocolo: {type(exc).__name__}", file=sys.stderr)
        return 2
    print("TUDO OK" if ok else "HÁ FALHAS")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
