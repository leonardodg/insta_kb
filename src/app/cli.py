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
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from core.knowledge import reembed as reembed_core
from core.settings.config import Settings, settings, workers_ai_config_errors
from infra import db
from infra.llm import usage, workers_ai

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


# ---------------------------------------------------------------- v2

SMOKE_PROMPT = "Responda apenas a palavra OK."
SMOKE_MAX_TOKENS = 16
SMOKE_AUDIO_SECONDS = 2
SMOKE_IMAGE_PX = 32


@dataclass
class ModelsSmokeDeps:
    """Chamadas reais ao Workers AI (injetáveis nos testes)."""

    chat: Callable[[workers_ai.ChatRequest], workers_ai.ChatResult]
    transcribe: Callable[[workers_ai.AudioChunk, str, str], dict[str, Any]]
    make_audio: Callable[[], bytes | None]
    make_image_b64: Callable[[], str]


def _smoke_audio() -> bytes | None:
    """2 s de tom em mp3 mono 16 kHz, gerado pelo ffmpeg. None sem ffmpeg."""
    import shutil  # noqa: PLC0415
    import subprocess  # noqa: PLC0415  # nosec B404 -- argv fixo, sem shell
    import tempfile  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    if shutil.which("ffmpeg") is None:
        return None
    with tempfile.TemporaryDirectory(prefix="smoke_") as tmp:
        out = Path(tmp) / "tom.mp3"
        subprocess.run(  # nosec B603 B607 -- argv fixo, sem shell
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                f"sine=d={SMOKE_AUDIO_SECONDS}",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-b:a",
                "32k",
                str(out),
            ],
            check=True,
            timeout=60,
        )
        return out.read_bytes()


def _smoke_image_b64() -> str:
    import base64  # noqa: PLC0415
    import io  # noqa: PLC0415

    from PIL import Image  # noqa: PLC0415

    buf = io.BytesIO()
    Image.new("RGB", (SMOKE_IMAGE_PX, SMOKE_IMAGE_PX), (200, 30, 30)).save(
        buf, format="PNG"
    )
    return base64.b64encode(buf.getvalue()).decode()


def _prod_models_smoke_deps() -> ModelsSmokeDeps:
    def chat(req: workers_ai.ChatRequest) -> workers_ai.ChatResult:
        return workers_ai.chat_completion(req)

    def transcribe(
        chunk: workers_ai.AudioChunk, model: str, language: str
    ) -> dict[str, Any]:
        return workers_ai.transcribe_audio(chunk, model=model, language=language)

    return ModelsSmokeDeps(chat, transcribe, _smoke_audio, _smoke_image_b64)


def _smoke_one(label: str, fn: Callable[[], str], out: Out) -> int:
    started = time.monotonic()
    try:
        detail = fn()
    except workers_ai.WorkersAIAuthError as exc:
        out(f"ERRO {label} credencial: {exc}")
        return EXIT_AUTH
    except workers_ai.WorkersAIError as exc:
        out(f"ERRO {label} api: {exc}")
        return EXIT_API
    ms = int((time.monotonic() - started) * 1000)
    out(f"OK {label} {detail} latencia_ms={ms}")
    return EXIT_OK


def cmd_models_smoke(
    cfg: Settings, *, deps: ModelsSmokeDeps | None = None, out: Out = print
) -> int:
    """Uma chamada mínima a cada modelo configurado do worker (LLM principal,
    fallback, visão, Whisper). Gasta poucos neurons. Rodar na imagem do
    WORKER (tem ffmpeg para gerar o áudio de teste)."""
    from core.settings.config import worker_config_errors  # noqa: PLC0415

    missing = worker_config_errors(cfg)
    if missing:
        out(f"ERRO configuração faltando: {', '.join(missing)}")
        return EXIT_CONFIG
    deps = deps or _prod_models_smoke_deps()
    worst = EXIT_OK

    def chat_check(model: str, thinking: bool) -> Callable[[], str]:
        def run() -> str:
            r = deps.chat(
                workers_ai.ChatRequest(
                    model=model,
                    messages=[{"role": "user", "content": SMOKE_PROMPT}],
                    max_tokens=SMOKE_MAX_TOKENS,
                    thinking=thinking,
                )
            )
            return (
                f"model={r.model} tokens={r.input_tokens}/{r.output_tokens} "
                f"resposta={r.content.strip()[:20]!r}"
            )

        return run

    checks: list[tuple[str, Callable[[], str]]] = [
        ("llm", chat_check(cfg.LLM_MODEL, cfg.LLM_THINKING)),
        ("fallback", chat_check(cfg.LLM_FALLBACK_MODEL, cfg.LLM_FALLBACK_THINKING)),
    ]
    if cfg.VISION_PROVIDER == "workers_ai":

        def vision() -> str:
            b64 = deps.make_image_b64()
            r = deps.chat(
                workers_ai.ChatRequest(
                    model=cfg.VISION_MODEL,
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "Qual a cor da imagem?"},
                                {
                                    "type": "image_url",
                                    "image_url": {
                                        "url": f"data:image/png;base64,{b64}"
                                    },
                                },
                            ],
                        }
                    ],
                    max_tokens=SMOKE_MAX_TOKENS,
                    kind="vision",
                )
            )
            return f"model={r.model} resposta={r.content.strip()[:30]!r}"

        checks.append(("visao", vision))
    for label, fn in checks:
        worst = max(worst, _smoke_one(label, fn, out))

    if cfg.TRANSCRIBER_PROVIDER == "workers_ai":
        audio = deps.make_audio()
        if audio is None:
            out("ERRO whisper: ffmpeg ausente (rode na imagem do worker)")
            return max(worst, EXIT_CONFIG)

        def whisper() -> str:
            res = deps.transcribe(
                workers_ai.AudioChunk(data=audio, seconds=SMOKE_AUDIO_SECONDS),
                cfg.WHISPER_REMOTE_MODEL,
                cfg.WHISPER_LANGUAGE,
            )
            return f"model={cfg.WHISPER_REMOTE_MODEL} chaves={sorted(res)}"

        worst = max(worst, _smoke_one("whisper", whisper, out))
    return worst


SECONDS_PER_HOUR = 3600
UsageRows = list[tuple[str, str, int, float]]


def _db_usage_rows(since: datetime) -> UsageRows:
    session = db.get_session()
    try:
        return db.usage_by_model_since(session, since)
    finally:
        session.close()


def cmd_usage(
    cfg: Settings,
    *,
    rows_since: Callable[[datetime], UsageRows] = _db_usage_rows,
    now: datetime | None = None,
    out: Out = print,
) -> int:
    """Gasto estimado de neurons desde 00:00 UTC, por tipo/modelo, contra o
    budget. Só leitura no banco."""
    now = now or datetime.now(UTC)
    since = usage.utc_day_start(now)
    rows = rows_since(since)
    total = sum(r[3] for r in rows)
    horas = usage.seconds_until_reset(now) / SECONDS_PER_HOUR
    out(f"desde {since.isoformat()} (reset em {horas:.1f} h)")
    for kind, model, calls, neurons in rows:
        out(f"  {kind:<7} {model:<50} {calls:>6} chamadas {neurons:>10.1f} neurons")
    budget = cfg.WORKERS_AI_DAILY_NEURON_BUDGET
    out(f"total {total:.1f} / budget {budget:.0f} neurons (estimado)")
    return EXIT_OK


Publisher = tuple[Callable[[dict[str, Any]], None], Callable[[], None]]


@dataclass
class SyncDeps:
    """IO do sync, injetável. Produção: instagrapi + RabbitMQ + banco."""

    make_client: Callable[[], Any]
    existing_pks: Callable[[], set[str]]
    open_publisher: Callable[[], Publisher]


def _prod_sync_deps() -> SyncDeps:
    from infra.instagram import ig_sync  # noqa: PLC0415 -- instagrapi é pesado
    from infra.queue import queue as ig_queue  # noqa: PLC0415

    def existing() -> set[str]:
        session = db.get_session()
        try:
            return db.list_ig_pks(session)
        finally:
            session.close()

    def open_publisher() -> Publisher:
        conn = ig_queue.connect()
        channel = conn.channel()
        ig_queue.declare(channel)

        def publish(msg: dict[str, Any]) -> None:
            ig_queue.publish(channel, msg)

        return publish, lambda: ig_queue.close(conn)

    return SyncDeps(ig_sync.make_client, existing, open_publisher)


def _dry_run_publisher(planned: list[str]) -> Publisher:
    def record(msg: dict[str, Any]) -> None:
        planned.append(msg["ig_pk"])

    def close() -> None:
        return None

    return record, close


def cmd_sync_saved(
    cfg: Settings, *, apply: bool, deps: SyncDeps | None = None, out: Out = print
) -> int:
    """Sync incremental dos salvos: para nos ig_pk já conhecidos.

    Dry-run por padrão (lista o que publicaria, não publica). Faz chamada
    AUTENTICADA ao Instagram: só roda onde o IG-gate liberou."""
    from infra.instagram import ig_sync  # noqa: PLC0415

    deps = deps or _prod_sync_deps()
    known = deps.existing_pks()
    client = deps.make_client()
    planned: list[str] = []
    if apply:
        publish, close = deps.open_publisher()
    else:
        publish, close = _dry_run_publisher(planned)
    try:
        res = ig_sync.sync_saved_incremental(
            client,
            existing_pks=known,
            publish_fn=publish,
            stop_after_known=cfg.IG_SYNC_STOP_AFTER_KNOWN,
            max_pages=cfg.IG_SYNC_MAX_PAGES,
        )
    finally:
        close()
    for col in res["collections"]:
        out(
            f"  {col['collection']}: {col['published']} novo(s), "
            f"{col['pages']} página(s), parou por {col['stopped']}"
        )
    verbo = "publicados" if apply else "a publicar (dry-run)"
    out(f"{res['published']} {verbo}")
    if not res["ok"]:
        out(f"interrompido: {res['error']}")
        return EXIT_API
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="app", description="CLI do insta_kb.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("embed-smoke", help="smoke real do embedding configurado")
    rp = sub.add_parser("reembed", help="re-embedding retomável (dry-run padrão)")
    rp.add_argument("--apply", action="store_true", help="grava (sem: dry-run)")
    rp.add_argument("--batch-size", type=int, default=50)
    rp.add_argument("--max-batches", type=int, default=None)
    sub.add_parser("usage", help="neurons gastos hoje (UTC) contra o budget")
    sub.add_parser(
        "models-smoke", help="1 chamada a cada modelo do worker (LLM/visão/Whisper)"
    )
    sp = sub.add_parser(
        "sync-saved", help="sync incremental dos salvos (dry-run padrão)"
    )
    sp.add_argument("--apply", action="store_true", help="publica na fila")
    return parser


def main(argv: Sequence[str] | None = None, cfg: Settings = settings) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "embed-smoke":
        return cmd_embed_smoke(cfg)
    if args.command == "usage":
        return cmd_usage(cfg)
    if args.command == "models-smoke":
        return cmd_models_smoke(cfg)
    if args.command == "sync-saved":
        return cmd_sync_saved(cfg, apply=args.apply)
    return cmd_reembed(
        cfg,
        apply=args.apply,
        batch_size=args.batch_size,
        max_batches=args.max_batches,
    )


if __name__ == "__main__":
    sys.exit(main())
