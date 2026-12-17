"""Unit tests for workers.media_download.default_download -- cache em disco
e propagação dos metadados de engajamento (`ig_sync.engagement_fields`) pro
`dl` que `ig_worker.process_message` consome depois.

`media_info` é sempre mockado (`FakeClient`); nenhum teste aqui toca o
Instagram de verdade."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workers import media_download

PK = "123456789"
LIKES_COUNT = 10
COMMENTS_COUNT = 2
VIEWS_COUNT = 500
DURATION_SECONDS = 9.5


class FakeClient:
    """`ig_sync.make_client()` substituído -- só `media_info` e o método de
    download usado por `targets_from_info` pra uma imagem são chamados."""

    def __init__(self, info: SimpleNamespace) -> None:
        self._info = info
        self.delay_range: list[float] = []

    def media_info(self, pk: str) -> SimpleNamespace:
        return self._info

    def photo_download_by_url(self, url: str, folder: str) -> str:
        out = Path(folder) / "foto.jpg"
        out.write_bytes(b"fake")
        return str(out)


def _info(**overrides: Any) -> SimpleNamespace:
    defaults: dict[str, Any] = {
        "media_type": 1,  # imagem -- único download, sem precisar de ffmpeg
        "thumbnail_url": "https://example.com/foto.jpg",
        "caption_text": "legenda da imagem",
        "like_count": None,
        "comment_count": None,
        "play_count": None,
        "view_count": None,
        "video_duration": None,
        "taken_at": None,
        "user": SimpleNamespace(username="alguem"),
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _patch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, info: SimpleNamespace):
    monkeypatch.setattr(media_download, "IG_DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(media_download.settings, "IG_SESSIONID", "sessao-ficticia")
    monkeypatch.setattr(media_download.ig_sync, "make_client", lambda: FakeClient(info))


def test_default_download_includes_engagement_fields_when_media_info_has_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    taken_at = datetime(2026, 1, 2, 3, 4, 5)
    info = _info(
        like_count=LIKES_COUNT,
        comment_count=COMMENTS_COUNT,
        play_count=VIEWS_COUNT,
        video_duration=DURATION_SECONDS,
        taken_at=taken_at,
    )
    _patch(monkeypatch, tmp_path, info)

    dl = media_download.default_download({"ig_pk": PK, "url": "https://x/p/abc/"})

    assert dl["ok"] is True
    assert dl["likes"] == LIKES_COUNT
    assert dl["comment_count"] == COMMENTS_COUNT
    assert dl["views"] == VIEWS_COUNT
    assert dl["duration_seconds"] == DURATION_SECONDS
    # datetime puro, não string ISO -- mesmo processo, process_message decide
    # por isinstance.
    assert dl["published_at_raw"] == taken_at
    assert "published_at" not in dl
    assert dl["owner_username"] == "alguem"


def test_default_download_engagement_fields_absent_without_media_info(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """Fallback yt-dlp (sem media_info) não deve quebrar -- os campos de
    engajamento simplesmente ficam ausentes do `dl`."""
    monkeypatch.setattr(media_download, "IG_DOWNLOADS_DIR", tmp_path)

    def _make_client_boom() -> Any:
        raise RuntimeError("sem sessão")

    monkeypatch.setattr(media_download.ig_sync, "make_client", _make_client_boom)

    class FakeDownloader:
        def __init__(self, output_dir: Path, browser: str) -> None:
            pass

        def download(self, url: str) -> dict[str, Any]:
            out = tmp_path / str(PK) / "video.mp4"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"fake")
            return {"ok": True, "filepath": str(out)}

    monkeypatch.setattr(
        "infra.downloader.VideoDownloader", FakeDownloader, raising=False
    )

    dl = media_download.default_download({"ig_pk": PK, "url": "https://x/p/abc/"})

    assert dl["ok"] is True
    assert "likes" not in dl
    assert "views" not in dl


def test_sem_sessao_nao_constroi_cliente_do_instagram(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """Worker na nuvem sem IG_SESSIONID: nenhuma chamada via instagrapi."""
    monkeypatch.setattr(media_download, "IG_DOWNLOADS_DIR", tmp_path)
    monkeypatch.setattr(media_download.settings, "IG_SESSIONID", "")

    def _never() -> Any:
        raise AssertionError("make_client chamado sem sessão")

    monkeypatch.setattr(media_download.ig_sync, "make_client", _never)

    class FakeDownloader:
        def __init__(self, output_dir: Path, browser: str) -> None:
            pass

        def download(self, url: str) -> dict[str, Any]:
            return {"ok": False, "error": "sem rede no teste"}

    monkeypatch.setattr(
        "infra.downloader.VideoDownloader", FakeDownloader, raising=False
    )
    dl = media_download.default_download({"ig_pk": PK, "url": "https://x/p/abc/"})
    assert dl["ok"] is False
