"""Unit tests for services.ig_import. Zero rede/RabbitMQ/Postgres reais:
`instagrapi.Client` (resolução do pk, SEM login), db.get_session/
get_document_by_ig_pk e ig_queue.connect/declare/publish/close são todos
monkeypatchados com fakes.

`_resolve_message` não autentica mais -- não há `media_info`/`to_messages`
aqui, só decodificação do link. A mensagem publicada é "fina": metadados
reais (`title`/`caption`/`owner_username`) ficam `None`, o worker é quem
resolve isso depois de baixar."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from services import ig_import

PK = "123456789"
URL = "https://www.instagram.com/p/ABC123/"


class FakeClient:
    """Substitui `instagrapi.Client` -- `Client()` sem argumentos, só
    `media_pk_from_url` é chamado (nunca `media_info`/login)."""

    def __init__(self) -> None:
        pass

    def media_pk_from_url(self, url: str) -> str:
        return PK


class FailingClient:
    def __init__(self) -> None:
        pass

    def media_pk_from_url(self, url: str) -> str:
        raise RuntimeError("link inválido")


class FakeDoc:
    def __init__(self, **kw: Any) -> None:
        self.id = kw.get("id", 1)
        self.title = kw.get("title", "título salvo")
        self.tags = kw.get("tags", ["categoria:tecnologia"])
        self.source_url = kw.get("source_url", URL)
        self.created_at = kw.get(
            "created_at", datetime(2026, 10, 10, tzinfo=timezone.utc)
        )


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


def _patch_client(monkeypatch: pytest.MonkeyPatch, cls: type = FakeClient) -> None:
    """`_resolve_message` importa `instagrapi.Client` lazy, de dentro da
    função -- patcha o atributo no módulo real `instagrapi`, não em
    `services.ig_import` (que não guarda mais essa referência)."""
    import instagrapi  # noqa: PLC0415 -- só pra monkeypatchar Client, sem custo de import de topo nos outros testes do repo

    monkeypatch.setattr(instagrapi, "Client", cls)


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
    _patch_client(monkeypatch)
    _patch_db(monkeypatch, existing=FakeDoc())
    published = _patch_queue(monkeypatch)

    result = ig_import.import_post(URL)

    assert result == {
        "ok": True,
        "queued": False,
        "reused": True,
        "ig_pk": PK,
        "document_id": 1,
        "title": "título salvo",
        "tags": ["categoria:tecnologia"],
        "source_url": URL,
    }
    assert published == []


def test_import_post_forca_reimportacao_mesmo_existindo(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_client(monkeypatch)
    db_calls = _patch_db(monkeypatch, existing=FakeDoc())
    published = _patch_queue(monkeypatch)

    result = ig_import.import_post(URL, forcar=True)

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
    _patch_client(monkeypatch)
    _patch_db(monkeypatch, existing=None)
    published = _patch_queue(monkeypatch)

    result = ig_import.import_post(
        URL,
        gerar_markdown=False,
        manter_download=False,
    )

    assert result == {"ok": True, "queued": True, "reused": False, "ig_pk": PK}
    assert len(published) == 1
    pub = published[0]
    assert pub["priority"] == ig_import.ig_queue.IMPORT_PRIORITY
    msg = pub["message"]
    assert msg["ig_pk"] == PK
    # Mensagem fina: nenhum metadado real resolvido aqui -- o worker resolve
    # depois de baixar.
    assert msg["media_type"] == "unknown"
    assert msg["title"] is None
    assert msg["caption"] is None
    assert msg["owner_username"] is None
    assert msg["url"] == URL
    assert msg["force"] is False
    assert msg["write_vault"] is False
    assert msg["manter_download"] is False


def test_import_post_defaults_mantem_markdown_e_download(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_client(monkeypatch)
    _patch_db(monkeypatch, existing=None)
    published = _patch_queue(monkeypatch)

    ig_import.import_post(URL)

    msg = published[0]["message"]
    assert msg["write_vault"] is True
    assert msg["manter_download"] is True


def test_import_post_falha_ao_resolver_link_nao_toca_db_nem_fila(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_client(monkeypatch, FailingClient)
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
    _patch_client(monkeypatch)
    _patch_db(monkeypatch, existing=None)

    def _connect_boom() -> FakeConnection:
        raise RuntimeError("RabbitMQ unreachable")

    monkeypatch.setattr(ig_import.ig_queue, "connect", _connect_boom)

    result = ig_import.import_post(URL)

    assert result["ok"] is False
    assert "error" in result


def test_import_post_banco_indisponivel_na_checagem_devolve_err_result(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_client(monkeypatch)

    def _get_session_boom() -> FakeSession:
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(ig_import.db, "get_session", _get_session_boom)

    result = ig_import.import_post(URL)

    assert result["ok"] is False
    assert "error" in result


def test_status_banco_indisponivel_devolve_err_result(monkeypatch: pytest.MonkeyPatch):
    def _get_session_boom() -> FakeSession:
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(ig_import.db, "get_session", _get_session_boom)

    result = ig_import.status(PK)

    assert result["ok"] is False
    assert "error" in result


def test_status_done_sem_md_path_quando_arquivo_nao_existe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(ig_import.settings, "VAULT_PATH", str(tmp_path))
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
    assert "md_path" not in result


def test_status_done_com_md_path_quando_arquivo_existe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(ig_import.settings, "VAULT_PATH", str(tmp_path))
    doc = FakeDoc(id=7, title="x", tags=["a"])
    _patch_db(monkeypatch, existing=doc)

    expected = ig_import.vault.markdown_path(
        str(tmp_path), title=doc.title, created_at=doc.created_at, document_id=doc.id
    )
    expected.parent.mkdir(parents=True, exist_ok=True)
    expected.write_text("conteúdo", encoding="utf-8")

    result = ig_import.status(PK)

    assert result.get("md_path") == str(expected)


def test_status_pending_quando_nao_existe(monkeypatch: pytest.MonkeyPatch):
    _patch_db(monkeypatch, existing=None)

    result = ig_import.status(PK)

    assert result == {"ok": True, "ig_pk": PK, "status": "pending"}
