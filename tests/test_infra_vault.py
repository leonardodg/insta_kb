"""Unit tests for infra.vault.vault.write_markdown_copy."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from infra.vault.vault import write_markdown_copy


def test_write_markdown_copy_skips_without_vault_path():
    result = write_markdown_copy({"title": "x"}, None)
    assert result == {
        "ok": True,
        "skipped": True,
        "reason": "VAULT_PATH not configured",
    }


def test_write_markdown_copy_writes_file(tmp_path: Path):
    doc = {
        "id": 1,
        "title": "Minha Receita",
        "summary": "um resumo",
        "tutorial": "um tutorial",
        "objectives": ["objetivo 1", "objetivo 2"],
        "tags": ["receita", "dica"],
        "source_url": "https://example.com/p/1",
        "platform": "instagram",
        "type": "video",
        "transcription_text": "fala completa",
        "ig_pk": "123",
        "llm_model": "lfm2:24b",
    }
    result = write_markdown_copy(doc, tmp_path)
    assert result["ok"] is True
    assert result["skipped"] is False
    path = result["path"]
    assert path.endswith(".md")
    content = (tmp_path / "Knowledge").glob("*.md")
    files = list(content)
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "Minha Receita" in text
    assert "#receita #dica" in text
    assert "- objetivo 1" in text
    assert "fala completa" in text
    assert "Prompt de geração de vídeo" not in text


def test_write_markdown_copy_uses_documents_created_at_not_now(tmp_path: Path):
    """Regressão (2026-10-10): regenerar um documento antigo (ex.: a partir
    do Postgres, pra corrigir um .md escrito antes de um fix) tem que
    sobrescrever o arquivo original -- usar `now()` incondicionalmente
    criava um .md NOVO datado de hoje, duplicando o documento no vault em
    vez de corrigir o original."""
    doc = {
        "id": 1,
        "title": "Documento Antigo",
        "created_at": datetime(2026, 1, 15, tzinfo=timezone.utc),
    }
    result = write_markdown_copy(doc, tmp_path)
    assert result["ok"] is True
    assert result["path"].endswith("2026-01-15-documento-antigo.md")

    files = list((tmp_path / "Knowledge").glob("*.md"))
    assert len(files) == 1


def test_write_markdown_copy_video_frontmatter_and_heading(tmp_path: Path):
    doc = {
        "id": 1,
        "title": "Vídeo puro",
        "type": "video",
        "media_kind": "video",
        "duration_seconds": 125.4,
        "transcription_text": "fala completa",
    }
    result = write_markdown_copy(doc, tmp_path)
    text = Path(result["path"]).read_text(encoding="utf-8")
    assert "media_kind: video\n" in text
    assert "duration_seconds: 125.4\n" in text
    assert "## Transcrição completa" in text
    assert "## Material de origem" not in text


def test_write_markdown_copy_mixed_carousel_frontmatter(tmp_path: Path):
    doc = {
        "id": 2,
        "title": "Carrossel misto",
        "type": "video",
        "media_kind": "mixed",
        "duration_seconds": 30.0,
        "transcription_text": "fala + descrição",
    }
    result = write_markdown_copy(doc, tmp_path)
    text = Path(result["path"]).read_text(encoding="utf-8")
    # `type` (classificação da base) continua "video"; `media_kind`
    # é o único jeito de saber que foi carrossel misto, não vídeo puro.
    assert "type: video\n" in text
    assert "media_kind: mixed\n" in text
    assert "## Transcrição completa" in text


def test_write_markdown_copy_image_uses_material_de_origem_heading(tmp_path: Path):
    doc = {
        "id": 3,
        "title": "Imagem pura",
        "type": "image",
        "media_kind": "image",
        "transcription_text": "texto da imagem",
    }
    result = write_markdown_copy(doc, tmp_path)
    text = Path(result["path"]).read_text(encoding="utf-8")
    assert "## Material de origem" in text
    assert "## Transcrição completa" not in text
    assert "duration_seconds: \n" in text  # ausente pra imagem, campo vazio


def test_write_markdown_copy_media_kind_falls_back_to_type(tmp_path: Path):
    """Ingest manual/markdown nunca passa `media_kind` -- cai pro `type`."""
    doc = {"id": 4, "title": "Doc manual", "type": "document"}
    result = write_markdown_copy(doc, tmp_path)
    text = Path(result["path"]).read_text(encoding="utf-8")
    assert "media_kind: document\n" in text


def test_write_markdown_copy_slug_fallback_for_missing_title(tmp_path: Path):
    result = write_markdown_copy({"id": 42}, tmp_path)
    assert result["ok"] is True
    assert "documento-42" in result["path"]


def test_write_markdown_copy_never_raises_on_bad_path():
    # A path that cannot be created (nested under a filename that is not a
    # directory) must degrade to skipped=True, not raise.
    bad_path = "/dev/null/impossible"
    result = write_markdown_copy({"id": 1, "title": "x"}, bad_path)
    assert result["ok"] is True
    assert result["skipped"] is True
    assert "reason" in result
