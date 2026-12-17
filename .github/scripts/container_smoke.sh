#!/usr/bin/env bash
# Smoke da imagem do MCP público, SEM rede e com as mesmas travas do compose
# da Oracle (read-only, sem capabilities, no-new-privileges, limites).
# Usado pelo release.yml e reproduzível localmente:
#   .github/scripts/container_smoke.sh insta-kb:ci
# Prova: imports da v1 ok; faster_whisper/av ausentes; roda como UID 10001;
# nenhum arquivo proibido; sem hash o processo SAI com erro (fail-closed);
# com hash de teste sobe, /healthz=200 e /mcp sem token=401.
set -euo pipefail

IMAGE="${1:?uso: container_smoke.sh <imagem>}"
HARDEN=(--rm --network none --read-only --tmpfs /tmp:size=64m
        --cap-drop ALL --security-opt no-new-privileges:true
        --memory 512m --pids-limit 128)

echo "== imports da v1 e ausência do extra local-gpu"
docker run "${HARDEN[@]}" --entrypoint python "$IMAGE" -c '
import importlib.util as u
import mcp_server.public, core.knowledge.reembed, infra.llm.workers_ai
assert u.find_spec("faster_whisper") is None, "faster_whisper na imagem"
assert u.find_spec("av") is None, "av na imagem"
print("ok")'

echo "== usuário não-root"
uid="$(docker run "${HARDEN[@]}" --entrypoint id "$IMAGE" -u)"
test "$uid" = "10001" || { echo "UID inesperado: $uid"; exit 1; }

echo "== nenhum arquivo proibido em /app"
docker run "${HARDEN[@]}" --entrypoint sh "$IMAGE" -c '
for p in /app/.env /app/secrets /app/tests /app/docs /app/output /app/downloads /app/.git /app/.pgdata; do
  if [ -e "$p" ]; then echo "PROIBIDO: $p"; exit 1; fi
done
echo ok'

echo "== fail-closed: sem MCP_AUTH_TOKEN_SHA256 não sobe"
set +e
out="$(docker run "${HARDEN[@]}" "$IMAGE" 2>&1)"
code=$?
set -e
echo "$out"
test "$code" -ne 0 || { echo "subiu sem hash!"; exit 1; }
grep -q "MCP_AUTH_TOKEN_SHA256" <<<"$out"

echo "== sobe com hash de teste: /healthz=200 e /mcp sem token=401"
# Hash de um valor fictício (não é credencial de lugar nenhum).
test_hash="$(printf 'smoke-ci-sem-valor' | sha256sum | cut -d' ' -f1)"
docker run "${HARDEN[@]}" -e MCP_AUTH_TOKEN_SHA256="$test_hash" \
  -e EMBEDDING_PROVIDER=ollama --entrypoint sh "$IMAGE" -c '
python -m mcp_server.public >/tmp/srv.log 2>&1 &
python - <<EOF
import json, sys, time, urllib.error, urllib.request
base = "http://127.0.0.1:8849"
for _ in range(60):
    try:
        r = urllib.request.urlopen(base + "/healthz", timeout=2)
        break
    except Exception:
        time.sleep(0.5)
else:
    print(open("/tmp/srv.log").read()); sys.exit("servidor não respondeu")
assert r.status == 200 and json.loads(r.read()) == {"status": "ok"}
body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-03-26", "capabilities": {},
    "clientInfo": {"name": "smoke", "version": "0"}}}).encode()
req = urllib.request.Request(base + "/mcp", data=body, headers={
    "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
try:
    urllib.request.urlopen(req, timeout=5)
    sys.exit("/mcp respondeu SEM token")
except urllib.error.HTTPError as e:
    assert e.code == 401, e.code
print("healthz=200 mcp_sem_token=401")
EOF'

echo "SMOKE OK: $IMAGE"
