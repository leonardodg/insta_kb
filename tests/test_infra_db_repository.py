"""Unit tests for infra.db.repository's pure helpers.

No Postgres required: chunk_text/strip_timestamps/_fuse_rankings are pure
functions. get_engine/get_session/save_document/save_document need a real
database; search_documents_mode is exercised below with a fake session that
replays canned rows (degraded FTS mode and the embedding-model filter).
"""

from types import SimpleNamespace
from typing import Any

import pytest

from infra.db.repository import (
    _fuse_rankings,  # pyright: ignore[reportPrivateUsage] -- pure helper, no public wrapper, tested directly on purpose
    chunk_text,
    search_documents_mode,
    strip_timestamps,
)


def test_strip_timestamps_removes_whisper_markers():
    text = "[0.00s - 2.30s] olá [2.30s - 5.00s] mundo"
    assert strip_timestamps(text) == "olá mundo"


def test_strip_timestamps_none_passthrough():
    assert strip_timestamps(None) is None
    assert strip_timestamps("") == ""


def test_chunk_text_short_text_single_chunk():
    assert chunk_text("hello world") == ["hello world"]


def test_chunk_text_empty_returns_empty_list():
    assert chunk_text("   ") == []


def test_chunk_text_splits_with_overlap():
    text = "a" * 1500
    chunks = chunk_text(text, max_chars=700, overlap=100)
    assert len(chunks) > 1
    # every char is covered
    assert sum(len(c) for c in chunks) >= len(text)
    # overlap: end of one chunk overlaps start of next
    assert chunks[0][-50:] in text


def test_fuse_rankings_boosts_docs_in_both_lists():
    doc_in_both_lists = 2
    keyword_rows = [(1, "k1"), (doc_in_both_lists, "k2")]
    semantic_rows = [(doc_in_both_lists, "s2"), (3, "s3")]
    fused = _fuse_rankings(keyword_rows, semantic_rows, top_k=5)
    # doc 2 appears in both lists, so it must rank first
    assert fused[0]["document_id"] == doc_in_both_lists
    ids = [r["document_id"] for r in fused]
    assert set(ids) == {1, doc_in_both_lists, 3}


def test_fuse_rankings_respects_top_k():
    top_k = 3
    keyword_rows = [(i, f"k{i}") for i in range(10)]
    fused = _fuse_rankings(keyword_rows, [], top_k=top_k)
    assert len(fused) == top_k


# ---------------------------------------------------------------------------
# search_documents_mode: fallback FTS e filtro por modelo, com sessão falsa
# (sem Postgres). Cada execute() devolve o próximo resultado enfileirado e
# guarda o SQL compilado para as asserções.
# ---------------------------------------------------------------------------


# FTS + carga dos documentos, sem consulta vetorial.
FTS_ONLY_QUERIES = 2


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows

    def scalars(self) -> list[Any]:
        return self._rows


class _FakeSession:
    def __init__(self, results: list[list[Any]]) -> None:
        self._results = results
        self.sql: list[str] = []

    def execute(self, stmt: Any) -> _Result:
        self.sql.append(str(stmt))
        return _Result(self._results.pop(0))


def _row(doc_id: int, text: str) -> SimpleNamespace:
    return SimpleNamespace(document_id=doc_id, chunk_text=text)


def _doc(doc_id: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=doc_id, title=f"t{doc_id}", source_url=f"u{doc_id}", summary="s"
    )


def test_embedder_falha_devolve_so_fts_sem_quebrar() -> None:
    session = _FakeSession([[_row(1, "pão")], [_doc(1)]])

    def broken_embed(text: str) -> list[float]:
        raise RuntimeError("Workers AI fora")

    results, mode = search_documents_mode(
        session,  # pyright: ignore[reportArgumentType] -- sessão falsa
        "pão",
        embed_fn=broken_embed,
        top_k=5,
        embedding_model="@modelo/novo",
    )
    assert mode == "fts"
    assert [r["document_id"] for r in results] == [1]
    assert results[0]["title"] == "t1"
    # Só FTS + carga dos documentos: nenhuma consulta vetorial.
    assert len(session.sql) == FTS_ONLY_QUERIES
    assert all("cosine" not in sql and "<=>" not in sql for sql in session.sql)


def test_hibrida_filtra_pelo_modelo_de_embedding() -> None:
    session = _FakeSession([[_row(1, "a")], [_row(2, "b")], [_doc(1), _doc(2)]])
    results, mode = search_documents_mode(
        session,  # pyright: ignore[reportArgumentType] -- sessão falsa
        "a",
        embed_fn=lambda text: [0.0, 1.0],
        top_k=5,
        embedding_model="@modelo/novo",
    )
    assert mode == "hybrid"
    assert {r["document_id"] for r in results} == {1, 2}
    semantic_sql = session.sql[1]
    assert "embeddings.model =" in semantic_sql


def test_hibrida_sem_modelo_nao_filtra() -> None:
    session = _FakeSession([[], [_row(2, "b")], [_doc(2)]])
    _, mode = search_documents_mode(
        session,  # pyright: ignore[reportArgumentType] -- sessão falsa
        "b",
        embed_fn=lambda text: [0.0, 1.0],
    )
    assert mode == "hybrid"
    assert "embeddings.model =" not in session.sql[1]


def test_erro_de_sql_nao_vira_modo_degradado() -> None:
    class _Boom(_FakeSession):
        def execute(self, stmt: Any) -> _Result:
            raise RuntimeError("banco fora")

    with pytest.raises(RuntimeError, match="banco fora"):
        search_documents_mode(
            _Boom([]),  # pyright: ignore[reportArgumentType] -- sessão falsa
            "x",
            embed_fn=lambda text: [0.0],
        )
