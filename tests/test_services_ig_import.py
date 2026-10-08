"""Unit tests for services.ig_import. Zero rede/RabbitMQ/Postgres reais:
ig_sync.make_client, db.get_session/get_document_by_ig_pk e
ig_queue.connect/declare/publish/close são todos monkeypatchados com fakes.
`to_messages` (infra.instagram.ig_sync) roda de verdade sobre um Media
duck-typed, igual ao padrão de tests/test_infra_instagram_ig_sync.py."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from services import ig_import

PK = "123456789"


def _fake_media(media_type: int = 2) -> SimpleNamespace:
    return SimpleNamespace(
        pk=PK,
        media_type=media_type,
        caption_text="uma legenda qualquer",
        user=SimpleNamespace(username="alguem"),
        code="ABC123",
    )


class FakeClient:
    def __init__(self, media: SimpleNamespace | None = None, fail: bool = False):
        self._media = media or _fake_media()
        self._fail = fail

    def media_pk_from_url(self, url: str) -> str:
        if self._fail:
            raise RuntimeError("sessão inválida")
        return self._media.pk

    def media_info(self, pk: str) -> SimpleNamespace:
        return self._media


class FakeDoc:
    def __init__(self, **kw: Any) -> None:
        self.id = kw.get("id", 1)
        self.title = kw.get("title", "título salvo")
        self.tags = kw.get("tags", ["categoria:tecnologia"])
        self.source_url = kw.get("source_url", "https://www.instagram.com/p/ABC123/")


class FakeSession:
    def close(self) -> None:
        pass


class FakeChannel:
    pass


class FakeConnection:
    def __init__(self) -> None:
        self.closed = False

    def channel(self) -> FakeChannel:
        return FakeChannel()


def _patch_client(monkeypatch: pytest.MonkeyPatch, client: FakeClient) -> None:
    monkeypatch.setattr(ig_import.ig_sync, "make_client", lambda: client)


def _patch_db(
    monkeypatch: pytest.MonkeyPatch, *, existing: FakeDoc | None
) -> list[tuple[Any, str]]:
    """Monkeypatcha db.get_session/get_document_by_ig_pk; devolve a lista de
    chamadas (session, ig_pk) recebidas por get_document_by_ig_pk."""
    calls: list[tuple[Any, str]] = []
    monkeypatch.setattr(ig_import.db, "get_session", FakeSession)

    def _get(session: Any, ig_pk: str) -> FakeDoc | None:
        calls.append((session, ig_pk))
        return existing

    monkeypatch.setattr(ig_import.db, "get_document_by_ig_pk", _get)
    return calls


def _patch_queue(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Monkeypatcha ig_queue.connect/declare/publish/close; devolve a lista
    de {"message", "priority"} publicados."""
    published: list[dict[str, Any]] = []
    monkeypatch.setattr(ig_import.ig_queue, "connect", FakeConnection)

    def _declare(channel: Any) -> None:
        pass

    def _close(conn: Any) -> None:
        pass

    monkeypatch.setattr(ig_import.ig_queue, "declare", _declare)
    monkeypatch.setattr(ig_import.ig_queue, "close", _close)

    def _publish(channel: Any, message: dict[str, Any], *, priority: int = 0) -> None:
        published.append({"message": message, "priority": priority})

    monkeypatch.setattr(ig_import.ig_queue, "publish", _publish)
    return published


def test_import_post_reusa_quando_ja_existe(monkeypatch: pytest.MonkeyPatch):
    _patch_client(monkeypatch, FakeClient())
    _patch_db(monkeypatch, existing=FakeDoc())
    published = _patch_queue(monkeypatch)

    result = ig_import.import_post("https://www.instagram.com/p/ABC123/")

    assert result == {
        "ok": True,
        "queued": False,
        "reused": True,
        "ig_pk": PK,
        "document_id": 1,
        "title": "título salvo",
        "tags": ["categoria:tecnologia"],
        "source_url": "https://www.instagram.com/p/ABC123/",
    }
    assert published == []


def test_import_post_forca_reimportacao_mesmo_existindo(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_client(monkeypatch, FakeClient())
    db_calls = _patch_db(monkeypatch, existing=FakeDoc())
    published = _patch_queue(monkeypatch)

    result = ig_import.import_post("https://www.instagram.com/p/ABC123/", forcar=True)

    assert result["ok"] is True
    assert result["queued"] is True
    assert result["reused"] is False
    assert len(published) == 1
    # forcar=True nunca consulta o banco -- idempotência não se aplica.
    assert db_calls == []
    assert published[0]["message"]["force"] is True


def test_import_post_fluxo_novo_publica_com_prioridade_e_toggles(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_client(monkeypatch, FakeClient())
    _patch_db(monkeypatch, existing=None)
    published = _patch_queue(monkeypatch)

    result = ig_import.import_post(
        "https://www.instagram.com/p/ABC123/",
        gerar_markdown=False,
        manter_download=False,
    )

    assert result == {"ok": True, "queued": True, "reused": False, "ig_pk": PK}
    assert len(published) == 1
    pub = published[0]
    assert pub["priority"] == ig_import.ig_queue.IMPORT_PRIORITY
    msg = pub["message"]
    assert msg["ig_pk"] == PK
    assert msg["force"] is False
    assert msg["write_vault"] is False
    assert msg["manter_download"] is False


def test_import_post_defaults_mantem_markdown_e_download(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_client(monkeypatch, FakeClient())
    _patch_db(monkeypatch, existing=None)
    published = _patch_queue(monkeypatch)

    ig_import.import_post("https://www.instagram.com/p/ABC123/")

    msg = published[0]["message"]
    assert msg["write_vault"] is True
    assert msg["manter_download"] is True


def test_import_post_falha_ao_resolver_link_nao_toca_db_nem_fila(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_client(monkeypatch, FakeClient(fail=True))
    db_calls = _patch_db(monkeypatch, existing=None)
    published = _patch_queue(monkeypatch)

    result = ig_import.import_post("https://www.instagram.com/p/invalido/")

    assert result["ok"] is False
    assert "error" in result
    assert db_calls == []
    assert published == []


def test_import_post_fila_indisponivel_devolve_err_result(
    monkeypatch: pytest.MonkeyPatch,
):
    """RabbitMQ fora do ar não pode subir como exceção crua -- toda tool
    MCP-facing devolve {"ok": False, "error": ...} (mesmo padrão de
    services.ig_control)."""
    _patch_client(monkeypatch, FakeClient())
    _patch_db(monkeypatch, existing=None)

    def _connect_boom() -> FakeConnection:
        raise RuntimeError("RabbitMQ unreachable")

    monkeypatch.setattr(ig_import.ig_queue, "connect", _connect_boom)

    result = ig_import.import_post("https://www.instagram.com/p/ABC123/")

    assert result["ok"] is False
    assert "error" in result


def test_import_post_banco_indisponivel_na_checagem_devolve_err_result(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_client(monkeypatch, FakeClient())

    def _get_session_boom() -> FakeSession:
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(ig_import.db, "get_session", _get_session_boom)

    result = ig_import.import_post("https://www.instagram.com/p/ABC123/")

    assert result["ok"] is False
    assert "error" in result


def test_status_banco_indisponivel_devolve_err_result(monkeypatch: pytest.MonkeyPatch):
    def _get_session_boom() -> FakeSession:
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(ig_import.db, "get_session", _get_session_boom)

    result = ig_import.status(PK)

    assert result["ok"] is False
    assert "error" in result


def test_status_done_quando_documento_existe(monkeypatch: pytest.MonkeyPatch):
    _patch_db(monkeypatch, existing=FakeDoc(id=7, title="x", tags=["a"]))

    result = ig_import.status(PK)

    assert result == {
        "ok": True,
        "ig_pk": PK,
        "status": "done",
        "document_id": 7,
        "title": "x",
        "tags": ["a"],
    }


def test_status_pending_quando_nao_existe(monkeypatch: pytest.MonkeyPatch):
    _patch_db(monkeypatch, existing=None)

    result = ig_import.status(PK)

    assert result == {"ok": True, "ig_pk": PK, "status": "pending"}
