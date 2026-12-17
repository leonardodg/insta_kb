#!/usr/bin/env python3
"""Re-embedding retomável para o EMBEDDING_MODEL configurado (Workers AI).

Padrão é DRY-RUN: só mostra quantos chunks faltam e a estimativa de neurons.
  python scripts/reembed.py                       # dry-run
  python scripts/reembed.py --apply               # processa tudo
  python scripts/reembed.py --apply --max-batches 20   # um pedaço e para

Interromper é seguro (commit por lote); rodar de novo continua do que falta.
Exige EMBEDDING_PROVIDER=workers_ai. Nunca imprime texto, vetor ou token.
Saída: 0 ok; 2 configuração; 3 credencial recusada; 4 falha da API.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from core.knowledge import reembed
from core.settings.config import settings, workers_ai_config_errors
from infra import db
from infra.llm import workers_ai


def _embed(texts: Sequence[str]) -> list[list[float]]:
    return workers_ai.embed_batch(
        texts, model=settings.EMBEDDING_MODEL, dim=settings.EMBEDDING_DIM
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Re-embedding retomável para o EMBEDDING_MODEL configurado."
    )
    parser.add_argument("--apply", action="store_true", help="grava (sem: dry-run)")
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--max-batches", type=int, default=None)
    args = parser.parse_args()

    if settings.EMBEDDING_PROVIDER != "workers_ai":
        print("ERRO EMBEDDING_PROVIDER precisa ser workers_ai")
        return 2
    missing = workers_ai_config_errors(settings)
    if missing:
        print(f"ERRO configuração faltando: {', '.join(missing)}")
        return 2

    job = reembed.ReembedJob(
        model=settings.EMBEDDING_MODEL,
        embed_batch=_embed,
        batch_size=args.batch_size,
        max_batches=args.max_batches,
        apply=args.apply,
    )
    session = db.get_session()
    try:
        report = reembed.run(session, job)
    except workers_ai.WorkersAIAuthError as e:
        print(f"ERRO credencial: {e}")
        return 3
    except workers_ai.WorkersAIError as e:
        print(f"ERRO api (rode de novo para continuar): {e}")
        return 4
    finally:
        session.close()
    modo = "APLICADO" if args.apply else "DRY-RUN (nada gravado)"
    print(f"{modo}: feitos={report.embedded} faltam~{report.remaining}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
