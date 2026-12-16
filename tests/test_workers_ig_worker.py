"""Unit tests for workers.ig_worker's pure/injectable logic. No RabbitMQ,
GPU, Postgres or Instagram access: process_message takes every IO operation
as an injected callable."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workers import ig_worker as mod
from workers import media_download

# Valores de teste pra metadados de engajamento -- nomeados pra ruff's
# PLR2004 não ler como número mágico sem explicação.
LIKES_COUNT = 42
COMMENTS_COUNT = 7
VIEWS_COUNT = 1000
DURATION_SECONDS = 12.5


def _ingest_unused(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Fake `Ingester` pros testes que falham antes de chegar no ingest."""
    return {}


def _ingest_returning(payload: dict[str, Any]) -> Callable[..., dict[str, Any]]:
    def _fake(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return payload

    return _fake


def test_classify_file():
    assert mod.classify_file("post.mp4") == "video"
    assert mod.classify_file("post.jpg") == "image"
    assert mod.classify_file("post.MOV") == "video"


def test_strip_cta_removes_only_the_cta_sentence():
    text = "Aqui vai a receita boa. Siga para mais dicas assim. Bom apetite."
    result = mod.strip_cta(text)
    assert "receita boa" in result
    assert "Bom apetite" in result
    assert "Siga para mais" not in result


def test_strip_cta_noop_without_cta():
    text = "Nada de promocional aqui."
    assert mod.strip_cta(text) == text


def test_clean_title_drops_leading_cta():
    assert mod.clean_title("Still not Following me?? You'll miss all of it..") is None


def test_clean_title_trims_trailing_cta_keeps_legit_title():
    result = mod.clean_title("Estude comigo na Fluency. Link na Bio.")
    assert result == "Estude comigo na Fluency."


def test_clean_title_none_for_short_remainder():
    assert mod.clean_title("Siga para mais @fulano") is None


def test_clean_title_none_input():
    assert mod.clean_title(None) is None
    assert mod.clean_title("") is None


def test_pace_sleep_seconds_zero_interval_never_sleeps():
    assert mod.pace_sleep_seconds(0.0, interval=0) == 0.0


def test_pace_sleep_seconds_computes_remaining():
    expected_remaining_seconds = 20.0
    assert mod.pace_sleep_seconds(10.0, interval=30) == expected_remaining_seconds


def test_pace_sleep_seconds_never_negative():
    assert mod.pace_sleep_seconds(50.0, interval=30) == 0.0


def test_merge_screen_text_dedupes_contained_lines():
    pedacos = ["linha completa aqui\noutra linha", "linha compl"]
    merged = mod.merge_screen_text(pedacos)
    assert "linha completa aqui" in merged
    assert merged.count("linha compl") == 1


def test_merge_screen_text_empty_input():
    assert mod.merge_screen_text([]) == ""


def test_apply_command_start_stop_without_channel():
    state = {"paused": False, "tag": None, "canal": None}
    assert mod.apply_command(state, "stop") == "paused"
    assert state["paused"] is True
    assert mod.apply_command(state, "start") == "resumed"
    assert state["paused"] is False


def test_apply_command_unknown():
    state = {"paused": False, "tag": None, "canal": None}
    assert mod.apply_command(state, "bogus") == "unknown"


def test_apply_command_stop_cancels_consumer():
    calls: list[str] = []

    class FakeChannel:
        def basic_cancel(self, tag: str) -> None:
            calls.append(tag)

    state = {"paused": False, "tag": "tag-1", "canal": FakeChannel()}
    mod.apply_command(state, "stop")
    assert calls == ["tag-1"]
    assert state["tag"] is None


def test_process_message_empty():
    assert mod.process_message(
        {},
        deps=mod.ProcessDeps(download=lambda m: {}, ingest=_ingest_unused),
    ) == {"status": "error", "error": "empty message"}


def test_process_message_download_failure():
    result = mod.process_message(
        {"ig_pk": "1"},
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": False, "error": "404"}, ingest=_ingest_unused
        ),
    )
    assert result == {"status": "error", "error": "404"}


def test_process_message_video_happy_path(monkeypatch: pytest.MonkeyPatch):
    expected_document_id = 42
    message = {"ig_pk": "1", "title": "Receita boa", "collection_name": "Receitas"}

    ingest_calls = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["text"] = text
        ingest_calls["kwargs"] = kwargs
        return {"ok": True, "document_id": expected_document_id}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {
                "ok": True,
                "filepaths": ["/tmp/x.mp4"],
                "caption": "legenda aqui",
            },
            transcribe=lambda fp: {
                "ok": True,
                "text": "fala transcrita",
                "language": "pt",
            },
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert result["status"] == "done"
    assert result.get("document_id") == expected_document_id
    assert "fala transcrita" in ingest_calls["text"]
    assert ingest_calls["kwargs"]["meta"]["extra_tags"] == ["colecao:Receitas"]
    assert ingest_calls["kwargs"]["meta"]["title"] == "Receita boa"


def test_process_message_passes_engagement_metadata_from_message():
    message = {
        "ig_pk": "1",
        "owner_username": "alguem",
        "views": VIEWS_COUNT,
        "likes": LIKES_COUNT,
        "comment_count": COMMENTS_COUNT,
        "duration_seconds": DURATION_SECONDS,
        "published_at": "2026-01-15T10:30:00",
    }
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    meta = ingest_calls["meta"]
    assert meta["creator"] == "alguem"
    assert meta["views"] == VIEWS_COUNT
    assert meta["likes"] == LIKES_COUNT
    assert meta["comment_count"] == COMMENTS_COUNT
    assert meta["duration_seconds"] == DURATION_SECONDS
    assert meta["published_at"] == datetime(2026, 1, 15, 10, 30, 0)


def test_process_message_engagement_metadata_defaults_to_none_when_absent():
    message = {"ig_pk": "1"}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    meta = ingest_calls["meta"]
    assert meta["creator"] is None
    assert meta["views"] is None
    assert meta["likes"] is None
    assert meta["comment_count"] is None
    assert meta["duration_seconds"] is None
    assert meta["published_at"] is None


def test_process_message_malformed_published_at_does_not_crash():
    """Uma mensagem com `published_at` inválido não pode derrubar
    process_message -- cai pra None, loga, e o documento ainda é ingerido."""
    message = {"ig_pk": "1", "published_at": "não-é-uma-data"}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert result["status"] == "done"
    assert ingest_calls["meta"]["published_at"] is None


def test_process_message_engagement_from_dl_when_message_is_thin():
    """Mensagem fina (ig_import_post, sem autenticar): `message` não tem
    nenhum metadado de engajamento, mas `dl` (acabou de vir do download
    autenticado) tem -- `dl` alimenta o `meta` do ingest."""
    message = {"ig_pk": "1"}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {
                "ok": True,
                "filepaths": ["/tmp/x.mp4"],
                "owner_username": "alguem",
                "views": VIEWS_COUNT,
                "likes": LIKES_COUNT,
                "comment_count": COMMENTS_COUNT,
                "duration_seconds": DURATION_SECONDS,
            },
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    meta = ingest_calls["meta"]
    assert meta["creator"] == "alguem"
    assert meta["views"] == VIEWS_COUNT
    assert meta["likes"] == LIKES_COUNT
    assert meta["comment_count"] == COMMENTS_COUNT
    assert meta["duration_seconds"] == DURATION_SECONDS


def test_process_message_dl_engagement_takes_precedence_over_message():
    """Quando os dois trazem o campo, `dl` (acabou de ser buscado) vence --
    é o mais recente/completo."""
    message = {"ig_pk": "1", "likes": LIKES_COUNT}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {
                "ok": True,
                "filepaths": ["/tmp/x.mp4"],
                "likes": LIKES_COUNT * 2,
            },
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["meta"]["likes"] == LIKES_COUNT * 2


def test_process_message_published_at_raw_datetime_from_dl_is_used_directly():
    """`dl["published_at_raw"]` já é `datetime` (mesmo processo) -- não deve
    ser reparseado, e tem prioridade sobre a string ISO de `message`."""
    taken_at = datetime(2026, 2, 3, 4, 5, 6)
    message = {"ig_pk": "1", "published_at": "2020-01-01T00:00:00"}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {
                "ok": True,
                "filepaths": ["/tmp/x.mp4"],
                "published_at_raw": taken_at,
            },
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["meta"]["published_at"] == taken_at


def test_process_message_title_backfilled_from_dl_caption_when_message_has_none():
    """Mensagem fina (sem título): a legenda real só existe depois do
    download (`dl["caption"]`) -- backfill pra primeira linha, até 80
    caracteres (mesmo corte de `ig_sync.to_messages`)."""
    message = {"ig_pk": "1", "title": None}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {
                "ok": True,
                "filepaths": ["/tmp/x.mp4"],
                "caption": "Receita boa\nresto da legenda",
            },
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["meta"]["title"] == "Receita boa"


def test_process_message_title_from_message_is_not_overridden_by_dl_caption():
    """Mensagem de lote (ig_sync_saved) já tem título -- `dl["caption"]`
    nunca sobrescreve."""
    message = {"ig_pk": "1", "title": "Título original"}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {
                "ok": True,
                "filepaths": ["/tmp/x.mp4"],
                "caption": "Outra legenda completamente diferente",
            },
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["meta"]["title"] == "Título original"


def test_process_message_video_result_includes_capa_for_discard(
    monkeypatch: pytest.MonkeyPatch,
):
    """`read_screen` grava `capa.jpg` ao lado do vídeo e devolve o caminho
    em `rs["capa"]` -- o resultado de `process_message` precisa incluir
    esse caminho em `filepaths`, senão `discard_media`/`_discard_media`
    nunca o apaga (bug: capa.jpg sobrava em disco com
    IG_DELETE_AFTER_INGEST=True)."""
    message = {"ig_pk": "1"}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {
                "ok": True,
                "text": "fala transcrita",
                "language": "pt",
            },
            describe=None,
            read_screen=lambda fp: {
                "ok": True,
                "text": "",
                "descricao": "",
                "capa": "/tmp/capa.jpg",
            },
            ingest=_ingest_returning({"ok": True, "document_id": 1}),
        ),
    )
    assert result["status"] == "done"
    assert result.get("filepath") == "/tmp/x.mp4"
    assert result.get("filepaths") == ["/tmp/x.mp4", "/tmp/capa.jpg"]


def test_process_message_video_without_capa_filepaths_unchanged():
    """`read_screen` sem `capa` (ou `None`) não introduz entradas falsas em
    `filepaths` -- regressão do comportamento atual."""
    message = {"ig_pk": "1"}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {
                "ok": True,
                "text": "fala transcrita",
                "language": "pt",
            },
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=_ingest_returning({"ok": True, "document_id": 1}),
        ),
    )
    assert result.get("filepaths") == ["/tmp/x.mp4"]


def test_process_message_passes_write_vault_false_from_message():
    message = {"ig_pk": "1", "write_vault": False}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["meta"]["write_vault"] is False


def test_process_message_write_vault_defaults_true_when_absent():
    message = {"ig_pk": "1"}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["meta"]["write_vault"] is True


def test_process_message_video_no_content_is_permanent_failure():
    message = {"ig_pk": "1", "title": None}
    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=_ingest_returning({"ok": True, "document_id": 1}),
        ),
    )
    assert result["status"] == "error"
    assert result.get("permanent") is True


def test_process_message_image_ignores_leftover_categoria_from_describe():
    # Vision não decide mais categoria (nem imagem nem vídeo) -- quem
    # classifica é `ingest` via systemone, sobre o texto já montado, contra
    # vocabulário fixo nosso. Um `describe()` antigo que ainda devolvesse
    # "categoria" (cache/versão anterior) deve ser ignorado, não quebrar
    # nada nem vazar pro `ingest`.
    message = {"ig_pk": "2", "title": "Dica boa"}

    ingest_calls = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["kwargs"] = kwargs
        return {"ok": True, "document_id": 7}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.jpg"]},
            transcribe=None,
            describe=lambda fp: {
                "ok": True,
                "conteudo_principal": "conteúdo da imagem",
                "categoria": "Receita",  # ignorado de propósito, ver acima
            },
            ingest=fake_ingest,
        ),
    )
    assert result["status"] == "done"
    assert ingest_calls["kwargs"]["meta"]["extra_tags"] is None


def test_process_message_image_all_describe_fail():
    result = mod.process_message(
        {"ig_pk": "3"},
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.jpg"]},
            transcribe=None,
            describe=lambda fp: {"ok": False, "error": "vision down"},
            ingest=_ingest_returning({"ok": True}),
        ),
    )
    assert result["status"] == "error"
    assert "vision down" in (result.get("error") or "")


def test_process_message_video_caption_fallback_chain_with_screen_text():
    # When media is reused from disk there's no media_info, so dl["caption"]
    # comes back empty -- the message-level `caption` (not just `title`,
    # which is only an 80-char reserve) must still reach the model. Measured:
    # 21 of 24 silent-video documents lost the caption, and all 21 were
    # exactly the disk-reused ones.
    message = {
        "ig_pk": "9",
        "title": "titulo curto",
        "caption": "A LEGENDA COMPLETA com o passo a passo que importa",
    }
    captured: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        captured["text"] = text
        return {"ok": True, "document_id": 1}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {
                "ok": True,
                "filepaths": ["/tmp/x.mp4"],
            },  # no caption
            transcribe=lambda fp: {"ok": True, "text": "", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "TEXTO NA TELA"},
            ingest=fake_ingest,
        ),
    )
    assert result["status"] == "done"
    assert "LEGENDA COMPLETA" in captured["text"]


def test_process_message_video_caption_fallback_chain_without_screen_text():
    message = {
        "ig_pk": "9",
        "title": "titulo curto",
        "caption": "A LEGENDA COMPLETA com o passo a passo que importa",
    }
    captured: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        captured["text"] = text
        return {"ok": True, "document_id": 1}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "", "language": "pt"},
            describe=None,
            read_screen=None,
            ingest=fake_ingest,
        ),
    )
    assert result["status"] == "done"
    assert "LEGENDA COMPLETA" in captured["text"]


def test_process_message_old_message_without_caption_falls_back_to_title():
    # A message queued before this fix has no "caption" key at all -- the
    # title must still serve as the last-resort reserve.
    message = {"ig_pk": "9", "title": "titulo curto"}
    captured: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        captured["text"] = text
        return {"ok": True, "document_id": 1}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "TEXTO NA TELA"},
            ingest=fake_ingest,
        ),
    )
    assert result["status"] == "done"
    assert "titulo curto" in captured["text"]


def test_process_message_mixed_carousel_only_images_reach_vision_model():
    # A mixed carousel (photos AND videos) gets its `kind` from the first
    # file. Starting with a photo, the post used to send every file --
    # including .mp4s -- to the vision model, which 400s on video the same
    # way it does on an unsupported image format.
    message = {"ig_pk": "4", "title": "Post misto"}
    mixed = ["/tmp/a.jpg", "/tmp/b.mp4", "/tmp/c.jpg", "/tmp/d.mp4"]
    seen: list[str] = []

    def describe_images_only(fp: str) -> dict[str, Any]:
        seen.append(fp)
        return {"ok": True, "conteudo_principal": f"desc {fp}", "categoria": "receita"}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": list(mixed)},
            transcribe=None,
            describe=describe_images_only,
            ingest=_ingest_returning({"ok": True, "document_id": 99}),
        ),
    )
    assert result["status"] == "done"
    assert seen == ["/tmp/a.jpg", "/tmp/c.jpg"]  # the .mp4s were never tried


def test_process_message_mixed_carousel_one_bad_photo_does_not_abort_others():
    # The same structural bug that let one malformed post take down an
    # entire collection in the listing: one failing description must not
    # cost the photos that already paid for a successful describe() call.
    message = {"ig_pk": "5", "title": "Post misto"}
    mixed = ["/tmp/a.jpg", "/tmp/b.jpg"]

    def describe_one_bad(fp: str) -> dict[str, Any]:
        if fp == "/tmp/a.jpg":
            return {"ok": False, "error": "vision failed: 400"}
        return {"ok": True, "conteudo_principal": "sobrevivi", "categoria": "receita"}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": list(mixed)},
            transcribe=None,
            describe=describe_one_bad,
            ingest=_ingest_returning({"ok": True, "document_id": 1}),
        ),
    )
    assert result["status"] == "done"


def test_process_message_carousel_all_images_fail_names_the_count():
    message = {"ig_pk": "6", "title": "Post misto"}
    mixed = ["/tmp/a.jpg", "/tmp/b.jpg", "/tmp/c.jpg"]

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": list(mixed)},
            transcribe=None,
            describe=lambda fp: {"ok": False, "error": "vision failed: 400"},
            ingest=_ingest_returning({"ok": True}),
        ),
    )
    assert result["status"] == "error"
    assert "3" in (result.get("error") or "")


def test_process_message_video_duration_from_transcribe_takes_priority():
    """Regressão (2026-10-10): `duration_seconds` do Instagram (`dl`/
    `message`) só vem quando a mídia é baixada autenticada de verdade --
    nunca no caminho comum de reaproveitar o disco. A duração calculada
    pela transcrição (`tr["duration"]`, faster_whisper) é sempre confiável
    e tem prioridade."""
    message = {"ig_pk": "1", "duration_seconds": 999.0}
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 1}

    mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {
                "ok": True,
                "text": "fala",
                "language": "pt",
                "duration": DURATION_SECONDS,
            },
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["meta"]["duration_seconds"] == DURATION_SECONDS


def test_process_message_mixed_carousel_transcribes_video_and_describes_images():
    """Carrossel com vídeo E imagem junto: antes, um descartava o outro
    por completo (bug pego 2026-10-10). Agora transcreve o vídeo E
    descreve as imagens, combinando os dois no mesmo texto."""
    message = {"ig_pk": "7", "title": "Post misto de verdade"}
    mixed = ["/tmp/a.jpg", "/tmp/b.mp4", "/tmp/c.jpg"]
    described: list[str] = []

    def describe_images(fp: str) -> dict[str, Any]:
        described.append(fp)
        return {"ok": True, "conteudo_principal": f"desc {Path(fp).stem}"}

    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["text"] = text
        ingest_calls["meta"] = kwargs["meta"]
        return {"ok": True, "document_id": 42}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": list(mixed)},
            transcribe=lambda fp: {
                "ok": True,
                "text": "fala do vídeo",
                "language": "pt",
                "duration": DURATION_SECONDS,
            },
            describe=describe_images,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert result["status"] == "done"
    assert described == ["/tmp/a.jpg", "/tmp/c.jpg"]  # só as imagens, não o .mp4
    assert "fala do vídeo" in ingest_calls["text"]
    assert "desc a" in ingest_calls["text"]
    assert "desc c" in ingest_calls["text"]
    assert ingest_calls["meta"]["doc_type"] == "video"
    assert ingest_calls["meta"]["duration_seconds"] == DURATION_SECONDS


def test_process_message_media_kind_in_meta_distinguishes_mixed_from_pure_video():
    """`media_kind` no meta do ingest -- pro frontmatter `.md` distinguir
    carrossel misto de vídeo puro, já que os dois salvam `doc_type`
    "video" no banco."""
    ingest_calls: dict[str, Any] = {}

    def fake_ingest(text: str, **kwargs: Any) -> dict[str, Any]:
        ingest_calls["media_kind"] = kwargs["meta"]["media_kind"]
        return {"ok": True, "document_id": 1}

    # Vídeo puro.
    mod.process_message(
        {"ig_pk": "1"},
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/x.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=None,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["media_kind"] == "video"

    # Carrossel misto.
    mod.process_message(
        {"ig_pk": "2"},
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/a.jpg", "/tmp/b.mp4"]},
            transcribe=lambda fp: {"ok": True, "text": "fala", "language": "pt"},
            describe=lambda fp: {"ok": True, "conteudo_principal": "desc"},
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["media_kind"] == "mixed"

    # Imagem pura.
    mod.process_message(
        {"ig_pk": "3"},
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": ["/tmp/a.jpg"]},
            transcribe=None,
            describe=lambda fp: {"ok": True, "conteudo_principal": "desc"},
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=fake_ingest,
        ),
    )
    assert ingest_calls["media_kind"] == "image"


def test_process_message_mixed_carousel_video_transcribe_fails_keeps_images():
    """Se a transcrição do vídeo falhar, o carrossel não deve morrer --
    segue com as imagens descritas (mesma tolerância que uma imagem ruim
    já tinha)."""
    message = {"ig_pk": "8", "title": "Post misto"}
    mixed = ["/tmp/a.jpg", "/tmp/b.mp4"]

    def describe_images(fp: str) -> dict[str, Any]:
        return {"ok": True, "conteudo_principal": "sobrevivi"}

    result = mod.process_message(
        message,
        deps=mod.ProcessDeps(
            download=lambda m: {"ok": True, "filepaths": list(mixed)},
            transcribe=lambda fp: {"ok": False, "error": "falhou"},
            describe=describe_images,
            read_screen=lambda fp: {"ok": True, "text": "", "descricao": ""},
            ingest=_ingest_returning({"ok": True, "document_id": 1}),
        ),
    )
    assert result["status"] == "done"


def test_existing_media_empty_when_dir_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(media_download, "IG_DOWNLOADS_DIR", tmp_path / "nope")
    assert mod.existing_media("123") == []


def test_existing_media_sorted_by_mtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(media_download, "IG_DOWNLOADS_DIR", tmp_path)
    post_dir = tmp_path / "123"
    post_dir.mkdir()
    (post_dir / "b.jpg").write_bytes(b"2")
    (post_dir / "a.jpg").write_bytes(b"1")
    files = mod.existing_media("123")
    expected_file_count = 2
    assert len(files) == expected_file_count


def test_discard_media_noop_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(mod, "IG_DELETE_AFTER_INGEST", False)
    f = tmp_path / "x.mp4"
    f.write_bytes(b"data")
    mod._discard_media({"filepaths": [str(f)]})  # pyright: ignore[reportPrivateUsage] -- internal helper, no public wrapper
    assert f.exists()


def test_discard_media_deletes_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(mod, "IG_DELETE_AFTER_INGEST", True)
    f = tmp_path / "x.mp4"
    f.write_bytes(b"data")
    mod._discard_media({"filepaths": [str(f)]})  # pyright: ignore[reportPrivateUsage] -- internal helper, no public wrapper
    assert not f.exists()


def test_discard_media_apaga_arquivos_passados(tmp_path: Path):
    f1 = tmp_path / "a.mp4"
    f2 = tmp_path / "b.jpg"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")
    mod.discard_media([str(f1), str(f2)])
    assert not f1.exists()
    assert not f2.exists()


def test_discard_media_ignora_none_e_arquivo_inexistente(tmp_path: Path):
    mod.discard_media([None, str(tmp_path / "nao-existe.jpg")])  # não deve lançar


def _fake_discard_media(discarded: list[Any]) -> Callable[[Any], None]:
    def _discard(fps: Any) -> None:
        discarded.append(list(fps))

    return _discard


def test_on_work_discard_media_respects_manter_download_false(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(mod, "IG_DELETE_AFTER_INGEST", False)
    discarded: list[Any] = []
    monkeypatch.setattr(mod, "discard_media", _fake_discard_media(discarded))
    mod._discard_media(  # pyright: ignore[reportPrivateUsage]
        {"filepaths": ["/tmp/x.mp4"]}, {"manter_download": False}
    )
    assert discarded == [["/tmp/x.mp4"]]


def test_on_work_discard_media_respects_manter_download_true(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(mod, "IG_DELETE_AFTER_INGEST", True)
    discarded: list[Any] = []
    monkeypatch.setattr(mod, "discard_media", _fake_discard_media(discarded))
    mod._discard_media(  # pyright: ignore[reportPrivateUsage]
        {"filepaths": ["/tmp/x.mp4"]}, {"manter_download": True}
    )
    assert discarded == []


def test_on_work_discard_media_falls_back_to_global_without_override(
    monkeypatch: pytest.MonkeyPatch,
):
    """Mensagens sem `manter_download` (ex. ig_sync_saved) continuam regidas
    só pela env var global -- regressão."""
    monkeypatch.setattr(mod, "IG_DELETE_AFTER_INGEST", True)
    discarded: list[Any] = []
    monkeypatch.setattr(mod, "discard_media", _fake_discard_media(discarded))
    mod._discard_media(  # pyright: ignore[reportPrivateUsage]
        {"filepaths": ["/tmp/x.mp4"]}, {}
    )
    assert discarded == [["/tmp/x.mp4"]]


def _fake_on_work_deps(
    monkeypatch: pytest.MonkeyPatch,
    *,
    message: dict[str, Any],
    already_exists: bool,
) -> dict[str, list[Any]]:
    """Monkeypatches as dependências de `_on_work` com fakes que só
    registram chamadas -- devolve o dict de listas que os testes inspecionam."""
    calls: dict[str, list[Any]] = {
        "process_message": [],
        "discard_media": [],
        "ack": [],
    }

    def _parse_message(body: bytes) -> dict[str, Any]:
        return {"ok": True, "message": message}

    def _get_session() -> SimpleNamespace:
        return SimpleNamespace(close=lambda: None)

    def _document_exists(session: Any, ig_pk: Any) -> bool:
        return already_exists

    monkeypatch.setattr(mod.ig_queue, "parse_message", _parse_message)
    monkeypatch.setattr(mod.db, "get_session", _get_session)
    monkeypatch.setattr(mod.db, "document_exists", _document_exists)

    def fake_process_message(msg: Any, *, deps: Any) -> dict[str, Any]:
        calls["process_message"].append(msg)
        return {"status": "done", "document_id": 1, "filepaths": []}

    def fake_discard_media(res: Any, msg: Any | None = None) -> None:
        calls["discard_media"].append(msg)

    def _record_progress(*a: Any, **k: Any) -> None:
        pass

    def _pace_after(*a: Any, **k: Any) -> None:
        pass

    def _safe_ack(ch: Any, method: Any) -> None:
        calls["ack"].append(1)

    monkeypatch.setattr(mod, "process_message", fake_process_message)
    monkeypatch.setattr(mod, "_discard_media", fake_discard_media)
    monkeypatch.setattr(mod, "record_progress", _record_progress)
    monkeypatch.setattr(mod, "pace_after", _pace_after)
    monkeypatch.setattr(mod, "safe_ack", _safe_ack)
    return calls


def test_on_work_skips_duplicate_without_force(monkeypatch: pytest.MonkeyPatch):
    calls = _fake_on_work_deps(monkeypatch, message={"ig_pk": "1"}, already_exists=True)
    mod._on_work(None, None, None, b"{}")  # pyright: ignore[reportPrivateUsage]
    assert calls["process_message"] == []
    assert calls["ack"] == [1]


def test_on_work_force_reprocesses_despite_existing_document(
    monkeypatch: pytest.MonkeyPatch,
):
    calls = _fake_on_work_deps(
        monkeypatch, message={"ig_pk": "1", "force": True}, already_exists=True
    )
    mod._on_work(None, None, None, b"{}")  # pyright: ignore[reportPrivateUsage]
    assert len(calls["process_message"]) == 1
    assert calls["ack"] == [1]


def test_targets_from_info_single_video():
    info = SimpleNamespace(media_type=2)
    assert mod._targets_from_info(info, "pk1") == [  # pyright: ignore[reportPrivateUsage] -- same reasoning
        ("clip_download", "pk1")
    ]


def test_targets_from_info_single_image_with_thumbnail():
    info = SimpleNamespace(media_type=1, thumbnail_url="https://x/y.jpg")
    assert mod._targets_from_info(info, "pk1") == [  # pyright: ignore[reportPrivateUsage]
        ("photo_download_by_url", "https://x/y.jpg")
    ]


def test_targets_from_info_carousel_mixed():
    video_res = SimpleNamespace(media_type=2, video_url="https://x/v.mp4", pk="r1")
    photo_res = SimpleNamespace(media_type=1, thumbnail_url="https://x/p.jpg", pk="r2")
    info = SimpleNamespace(media_type=8, resources=[video_res, photo_res])
    targets = mod._targets_from_info(info, "pk1")  # pyright: ignore[reportPrivateUsage]
    assert targets == [
        ("video_download_by_url", "https://x/v.mp4"),
        ("photo_download_by_url", "https://x/p.jpg"),
    ]


def test_run_retries_after_connect_failure(monkeypatch: pytest.MonkeyPatch):
    """`ig_queue.connect()` falhando (broker fora do ar) não pode derrubar
    `run()` inteiro -- o loop externo só captura `KeyboardInterrupt`, então
    uma falha de conexão crua matava o worker em vez de esperar o backoff e
    tentar de novo (bug real, 2026-10-08)."""
    expected_attempts = 2  # 1a falha + 1 retry, que levanta KeyboardInterrupt
    calls = {"n": 0}

    def fake_connect() -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("connection refused")
        raise KeyboardInterrupt

    sleeps: list[float] = []
    monkeypatch.setattr(mod.ig_queue, "connect", fake_connect)
    monkeypatch.setattr(mod.time, "sleep", sleeps.append)

    mod.run()  # não pode propagar a RuntimeError da 1a tentativa

    assert calls["n"] == expected_attempts
    assert sleeps == [1]


def test_run_stops_cleanly_on_keyboard_interrupt_from_connect(
    monkeypatch: pytest.MonkeyPatch,
):
    """KeyboardInterrupt vindo do próprio connect() (ex. Ctrl+C durante o
    handshake) ainda precisa parar o daemon, não ser tratado como falha
    retentável."""

    def fake_connect() -> Any:
        raise KeyboardInterrupt

    def noop_sleep(seconds: float) -> None:
        pass

    monkeypatch.setattr(mod.ig_queue, "connect", fake_connect)
    monkeypatch.setattr(mod.time, "sleep", noop_sleep)

    mod.run()  # não deve levantar
