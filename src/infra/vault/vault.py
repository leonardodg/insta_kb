"""Optional, best-effort markdown export of knowledge base documents to
Obsidian.

Migrated verbatim from minimax-video-factory's `minimax_mcp/vault.py` -- no
config reads here (the vault path is always passed in by the caller), so
nothing needed to change for the insta_kb namespace.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def slugify(title: str) -> str:
    slug = re.sub(r"[^\w\s-]", "", title.lower()).strip()
    slug = re.sub(r"[\s_]+", "-", slug)
    return slug[:60] or "sem-titulo"


def markdown_path(
    vault_path: str | Path,
    *,
    title: str | None,
    created_at: datetime,
    document_id: int | None = None,
) -> Path:
    """Where `write_markdown_copy` puts (or put) a document's .md copy.

    Pure/deterministic from the same inputs `write_markdown_copy` has right
    after `save_document` -- used there to build the path, and again by
    `services.ig_import.status` to report it later without needing a new DB
    column (`created_at` already matches, both reads happen moments apart
    in the same ingest call)."""
    folder = Path(vault_path) / "Knowledge"
    date_str = created_at.strftime("%Y-%m-%d")
    slug = slugify(title or f"documento-{document_id}")
    return folder / f"{date_str}-{slug}.md"


def write_markdown_copy(
    document: dict[str, Any], vault_path: str | Path | None
) -> dict[str, Any]:
    """Write a readable .md copy of `document` under `<vault_path>/Knowledge/`.

    Never raises and never returns ok=False: a broken/missing vault must not
    block ingestion, which already succeeded in Postgres by the time this
    runs.
    """
    if not vault_path:
        return {"ok": True, "skipped": True, "reason": "VAULT_PATH not configured"}
    try:
        folder = Path(vault_path) / "Knowledge"
        folder.mkdir(parents=True, exist_ok=True)

        # Prefere document["created_at"] (presente quando write_markdown_copy
        # é chamado para RE-escrever um documento já existente -- regenerar
        # o vault a partir do Postgres, por exemplo) sobre `now()`: usar
        # `now()` incondicionalmente aqui fazia a regeneração de um
        # documento antigo criar um .md NOVO datado de hoje em vez de
        # sobrescrever o original (bug introduzido 2026-10-10, pego ao
        # regenerar os primeiros documentos antigos e ver duplicados
        # aparecerem com a data errada).
        raw_created_at = document.get("created_at")
        if isinstance(raw_created_at, datetime):
            created_at = raw_created_at
        elif isinstance(raw_created_at, str) and raw_created_at:
            try:
                created_at = datetime.fromisoformat(raw_created_at)
            except ValueError:
                created_at = datetime.now(timezone.utc)
        else:
            created_at = datetime.now(timezone.utc)
        date_str = created_at.strftime("%Y-%m-%d")
        filepath = markdown_path(
            vault_path,
            title=document.get("title"),
            created_at=created_at,
            document_id=document.get("id"),
        )

        tags: list[Any] = document.get("tags") or []
        tags_line = " ".join(f"#{t}" for t in tags)

        objectives: Any = document.get("objectives") or []
        if isinstance(objectives, (list, tuple)):
            objectives_md = "\n".join(f"- {o}" for o in objectives)  # pyright: ignore[reportUnknownVariableType]
        else:
            objectives_md = str(objectives or "")

        # `media_kind` distingue carrossel misto (video+imagem) de vídeo
        # puro -- os dois salvam `type: video` (classificação da base de
        # conhecimento, inalterada), então sem este campo o `.md` não tem
        # como dizer qual dos dois foi. Cai pra `type` quando ausente
        # (ingest de texto/markdown manual, que nunca passa `media_kind`).
        media_kind = document.get("media_kind") or document.get("type") or ""
        # "Transcrição completa" só faz sentido quando há fala de verdade
        # (vídeo puro ou carrossel misto) -- imagem pura é OCR+descrição
        # por visão, nunca transcrição.
        secao_material = (
            "## Material de origem"
            if media_kind == "image"
            else "## Transcrição completa"
        )
        duration_seconds = document.get("duration_seconds")

        content = (
            "---\n"
            f"source_url: {document.get('source_url') or ''}\n"
            f"platform: {document.get('platform') or ''}\n"
            f"type: {document.get('type') or ''}\n"
            f"media_kind: {media_kind}\n"
            f"ig_pk: {document.get('ig_pk') or ''}\n"
            f"llm_model: {document.get('llm_model') or ''}\n"
            f"duration_seconds: {duration_seconds or ''}\n"
            f"created_at: {date_str}\n"
            "---\n\n"
            f"# {document.get('title') or filepath.stem}\n\n"
            f"{tags_line}\n\n"
            f"## Resumo\n\n{document.get('summary') or ''}\n\n"
            f"## Tutorial\n\n{document.get('tutorial') or ''}\n\n"
            f"## Objetivos\n\n{objectives_md}\n\n"
            f"{secao_material}\n\n"
            f"{document.get('transcription_text') or ''}\n"
        )
        filepath.write_text(content, encoding="utf-8")
        return {"ok": True, "skipped": False, "path": str(filepath)}
    except Exception as e:
        logger.warning("Vault markdown copy failed (non-blocking): %s", e)
        return {"ok": True, "skipped": True, "reason": str(e)}
