"""CLI operacional do projeto: `python -m app <comando>` (ou `uv run app`).

Comandos (todos leem a configuração do ambiente; nenhum imprime token,
account id, texto ou vetor -- só status, contagens e tempos):

  embed-smoke   embeda 2 frases fixas no provider configurado e mostra
                modelo, nº de vetores, dimensão e latência
  reembed       re-embedding retomável para o EMBEDDING_MODEL configurado;
                DRY-RUN por padrão (--apply grava, um commit por lote)

Códigos de saída: 0 ok; 2 configuração; 3 credencial recusada; 4 falha da API.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Sequence

from core.knowledge import reembed as reembed_core
from core.settings.config import Settings, settings, workers_ai_config_errors
from infra import db
from infra.llm import workers_ai

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_AUTH = 3
EXIT_API = 4

SMOKE_SENTENCES = ("receita de pão de fermentação natural", "como treinar um cachorro")

Out = Callable[[str], None]


def _config_errors(cfg: Settings) -> list[str]:
    if cfg.EMBEDDING_PROVIDER != "workers_ai":
        return ["EMBEDDING_PROVIDER=workers_ai"]
    return workers_ai_config_errors(cfg)


def _embed(cfg: Settings) -> Callable[[Sequence[str]], list[list[float]]]:
    def embed(texts: Sequence[str]) -> list[list[float]]:
        return workers_ai.embed_batch(
            texts, model=cfg.EMBEDDING_MODEL, dim=cfg.EMBEDDING_DIM
        )

    return embed


def cmd_embed_smoke(cfg: Settings, out: Out = print) -> int:
    missing = _config_errors(cfg)
    if missing:
        out(f"ERRO configuração faltando: {', '.join(missing)}")
        return EXIT_CONFIG
    started = time.monotonic()
    try:
        vectors = _embed(cfg)(list(SMOKE_SENTENCES))
    except workers_ai.WorkersAIAuthError as exc:
        out(f"ERRO credencial: {exc}")
        return EXIT_AUTH
    except workers_ai.WorkersAIError as exc:
        out(f"ERRO api: {exc}")
        return EXIT_API
    ms = int((time.monotonic() - started) * 1000)
    out(
        f"OK model={cfg.EMBEDDING_MODEL} vetores={len(vectors)} "
        f"dim={len(vectors[0])} latencia_ms={ms}"
    )
    return EXIT_OK


def cmd_reembed(
    cfg: Settings,
    *,
    apply: bool = False,
    batch_size: int = 50,
    max_batches: int | None = None,
    out: Out = print,
) -> int:
    missing = _config_errors(cfg)
    if missing:
        out(f"ERRO configuração faltando: {', '.join(missing)}")
        return EXIT_CONFIG
    job = reembed_core.ReembedJob(
        model=cfg.EMBEDDING_MODEL,
        embed_batch=_embed(cfg),
        batch_size=batch_size,
        max_batches=max_batches,
        apply=apply,
    )
    session = db.get_session()
    try:
        report = reembed_core.run(session, job, log=out)
    except workers_ai.WorkersAIAuthError as exc:
        out(f"ERRO credencial: {exc}")
        return EXIT_AUTH
    except workers_ai.WorkersAIError as exc:
        out(f"ERRO api (rode de novo para continuar): {exc}")
        return EXIT_API
    finally:
        session.close()
    mode = "APLICADO" if job.apply else "DRY-RUN (nada gravado)"
    out(f"{mode}: feitos={report.embedded} faltam~{report.remaining}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="app", description="CLI do insta_kb.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("embed-smoke", help="smoke real do embedding configurado")
    rp = sub.add_parser("reembed", help="re-embedding retomável (dry-run padrão)")
    rp.add_argument("--apply", action="store_true", help="grava (sem: dry-run)")
    rp.add_argument("--batch-size", type=int, default=50)
    rp.add_argument("--max-batches", type=int, default=None)
    return parser


def main(argv: Sequence[str] | None = None, cfg: Settings = settings) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "embed-smoke":
        return cmd_embed_smoke(cfg)
    return cmd_reembed(
        cfg,
        apply=args.apply,
        batch_size=args.batch_size,
        max_batches=args.max_batches,
    )


if __name__ == "__main__":
    sys.exit(main())
