"""Instagram worker control plane: queue status, control commands, progress.

Moved out of `mcp_server.server` (SOLID audit #2): the REST API and the MCP
server both expose these operations, so the logic lives in the application
layer and both adapters call it directly -- no adapter-to-adapter import.
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any

from core.contracts import (
    ControlCommandOk,
    ErrResult,
    ProgressOk,
    QueueStatusOk,
    StatusReportOk,
)
from core.settings.config import settings
from infra import db
from infra.queue import queue as ig_queue

logger = logging.getLogger(__name__)


def queue_status() -> QueueStatusOk | ErrResult:
    """Tamanho da fila ig.saved (ready/dead) e quantos consumidores ativos."""
    conn = None
    try:
        conn = ig_queue.connect()
        return ig_queue.queue_status(conn.channel())
    except Exception as e:
        return {"ok": False, "error": f"ig_queue_status failed: {e}"}
    finally:
        if conn is not None:
            ig_queue.close(conn)


def publish_control_command(command: str) -> ControlCommandOk | ErrResult:
    """Publish a start/stop command to CONTROL_QUEUE for the ig-worker."""
    conn = None
    try:
        conn = ig_queue.connect()
        channel = conn.channel()
        ig_queue.declare(channel)
        channel.basic_publish(
            exchange="",
            routing_key=ig_queue.CONTROL_QUEUE,
            body=json.dumps({"command": command}),
            properties=None,
        )
        return {"ok": True, "command": command}
    except Exception as e:
        return {"ok": False, "error": f"ig_worker_{command} failed: {e}"}
    finally:
        if conn is not None:
            ig_queue.close(conn)


def get_progress(last_n: int = 10) -> ProgressOk | ErrResult:
    """Últimos N posts processados pelo ig-worker (state file) + contagem."""
    entries: list[dict[str, Any]] = []
    try:
        state_path = Path(settings.IG_STATE_FILE)
        if state_path.exists():
            entries = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("could not read %s: %s", settings.IG_STATE_FILE, exc)
        entries = []
    try:
        session = db.get_session()
        try:
            total_ig = len(db.list_ig_pks(session))
        finally:
            session.close()
    except Exception as e:
        return {"ok": False, "error": f"ig_get_progress failed: {e}"}
    return {"ok": True, "last": entries[-last_n:], "documents_with_ig_pk": total_ig}


def _disk_usage(downloads_dir: str) -> dict[str, Any]:
    """Mídia baixada em MB, pastas de post, MB/post, e espaço livre no
    disco que hospeda `downloads_dir` -- a métrica que decide se a mídia
    acumulada ainda cabe (ver `scripts/ig_relatorio.sh`)."""
    root = Path(downloads_dir)
    if not root.is_dir():
        return {"dir": downloads_dir, "exists": False}
    media_mb = sum(f.stat().st_size for f in root.rglob("*") if f.is_file()) / 1_048_576
    post_folders = sum(1 for p in root.iterdir() if p.is_dir())
    free_mb = shutil.disk_usage(root).free / 1_048_576
    return {
        "dir": downloads_dir,
        "exists": True,
        "media_mb": round(media_mb, 1),
        "post_folders": post_folders,
        "mb_per_post": round(media_mb / post_folders, 1) if post_folders else None,
        "free_mb": round(free_mb, 1),
    }


def status_report() -> StatusReportOk | ErrResult:
    """Fila + banco + disco numa chamada só -- a parte read-only e
    genérica de `scripts/ig_relatorio.sh`. GPU e a série histórica de
    disco ficam fora (ver `StatusReportOk`)."""
    queue = queue_status()
    if queue["ok"] is False:
        return queue
    try:
        session = db.get_session()
        try:
            documents = db.ig_stats(session)
        finally:
            session.close()
    except Exception as e:
        return {"ok": False, "error": f"ig_status_report failed: {e}"}
    disk = _disk_usage(settings.IG_DOWNLOADS_DIR)
    result: StatusReportOk = {
        "ok": True,
        "queue": dict(queue),
        "documents": documents,
        "disk": disk,
    }
    return result
