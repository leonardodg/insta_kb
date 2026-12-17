"""Sync incremental dos salvos (v2) -- cliente FALSO, nenhuma chamada ao
Instagram. Ordem do Instagram: mais recente primeiro."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from infra.instagram import ig_sync

PAGE = 3
STOP = 2
MAX_PAGES = 5
PAGES_UNTIL_STOP = 2  # o 2o conhecido seguido está na 2a página


def _media(pk: int) -> SimpleNamespace:
    return SimpleNamespace(
        pk=pk, media_type=1, code=f"c{pk}", caption_text="", user=None, taken_at=None
    )


class FakeClient:
    """Coleções -> lista de pks (mais recente primeiro), paginada de PAGE."""

    def __init__(self, cols: dict[str, list[int]], fail_on: str | None = None):
        self.cols = cols
        self.fail_on = fail_on
        self.calls: list[tuple[str, str]] = []

    def collections(self) -> list[SimpleNamespace]:
        out: list[SimpleNamespace] = []
        for name in self.cols:
            tipo = "ALL_MEDIA_AUTO_COLLECTION" if name == "ALL" else "MEDIA"
            out.append(SimpleNamespace(id=name, name=name, type=tipo))
        return out

    def collection_medias_v1_chunk(
        self, collection_pk: str, max_id: str = ""
    ) -> tuple[list[Any], str]:
        self.calls.append((collection_pk, max_id))
        if collection_pk == self.fail_on:
            raise RuntimeError("429")
        start = int(max_id or 0)
        pks = self.cols[collection_pk][start : start + PAGE]
        nxt = start + PAGE
        return [_media(p) for p in pks], (
            str(nxt) if nxt < len(self.cols[collection_pk]) else ""
        )


def _run(client: FakeClient, known: set[str]) -> tuple[dict[str, Any], list[str]]:
    published: list[str] = []

    def publish(msg: dict[str, Any]) -> None:
        published.append(msg["ig_pk"])

    out = ig_sync.sync_saved_incremental(
        client,
        existing_pks=known,
        publish_fn=publish,
        stop_after_known=STOP,
        max_pages=MAX_PAGES,
    )
    return out, published


def test_para_nos_conhecidos_sem_ler_o_resto() -> None:
    client = FakeClient({"ALL": [10, 9, 8, 7, 6, 5, 4, 3, 2, 1]})
    out, pub = _run(client, known={"8", "7", "6", "5"})
    assert pub == ["10", "9"]
    assert out["collections"][0]["stopped"] == "known"
    assert len(client.calls) == PAGES_UNTIL_STOP


def test_conhecido_isolado_nao_para() -> None:
    client = FakeClient({"ALL": [6, 5, 4, 3, 2, 1]})
    _, pub = _run(client, known={"5"})
    assert pub == ["6", "4", "3", "2", "1"]


def test_nomeadas_primeiro_e_publicado_na_rodada_e_neutro() -> None:
    # 4 posts novos salvos na coleção "receitas" aparecem também na
    # catch-all; não podem fazer a catch-all parar antes do 2 (solto).
    client = FakeClient({"ALL": [9, 8, 7, 6, 2, 1, 0], "receitas": [9, 8, 7, 6, 1]})
    out, pub = _run(client, known={"1", "0"})
    assert pub == ["9", "8", "7", "6", "2"]
    assert [c["collection"] for c in out["collections"]] == [
        "receitas",
        "(todos os salvos)",
    ]


def test_limite_de_paginas() -> None:
    client = FakeClient({"ALL": list(range(100, 0, -1))})
    out, pub = _run(client, known=set())
    assert len(pub) == PAGE * MAX_PAGES
    assert out["collections"][0]["stopped"] == "max_pages"


def test_erro_de_requisicao_para_tudo_e_mantem_o_publicado() -> None:
    client = FakeClient({"ALL": [3], "receitas": [5, 4]}, fail_on="ALL")
    out, pub = _run(client, known=set())
    assert out["ok"] is False
    assert pub == ["5", "4"]


@pytest.mark.parametrize(("stop", "pages"), [(0, 1), (1, 0)])
def test_limites_invalidos(stop: int, pages: int) -> None:
    with pytest.raises(ValueError, match="stop_after_known"):
        ig_sync.sync_saved_incremental(
            FakeClient({}),
            existing_pks=set(),
            publish_fn=print,
            stop_after_known=stop,
            max_pages=pages,
        )
