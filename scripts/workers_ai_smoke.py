#!/usr/bin/env python3
"""Smoke real do embedding no Workers AI (fase 2A, rodado NA VPS pelo Leonardo).

Lê WORKERS_AI_ACCOUNT_ID / WORKERS_AI_API_TOKEN / EMBEDDING_MODEL /
EMBEDDING_DIM do ambiente (env_file do compose), embeda 2 frases fixas e
imprime SÓ: status, modelo, nº de vetores, dimensão e latência. Nunca imprime
token, account id nem os vetores.

Uso (dentro da imagem):
  python scripts/workers_ai_smoke.py
Saída esperada: `OK model=@cf/baai/bge-m3 vetores=2 dim=1024 latencia_ms=...`
Código de saída: 0 ok; 2 configuração faltando; 3 credencial recusada;
4 outra falha da API.
"""

from __future__ import annotations

import sys
import time

from core.settings.config import settings
from infra.llm import workers_ai

FRASES = ["receita de pão de fermentação natural", "como treinar um cachorro"]


def main() -> int:
    faltando = [
        n
        for n in ("WORKERS_AI_ACCOUNT_ID", "WORKERS_AI_API_TOKEN")
        if not getattr(settings, n)
    ]
    if faltando:
        print(f"ERRO configuração faltando: {', '.join(faltando)}")
        return 2
    inicio = time.monotonic()
    try:
        vetores = workers_ai.embed_batch(
            FRASES, model=settings.EMBEDDING_MODEL, dim=settings.EMBEDDING_DIM
        )
    except workers_ai.WorkersAIAuthError as e:
        print(f"ERRO credencial: {e}")
        return 3
    except workers_ai.WorkersAIError as e:
        print(f"ERRO api: {e}")
        return 4
    ms = int((time.monotonic() - inicio) * 1000)
    print(
        f"OK model={settings.EMBEDDING_MODEL} vetores={len(vetores)} "
        f"dim={len(vetores[0])} latencia_ms={ms}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
