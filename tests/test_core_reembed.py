"""Re-embedding retomável: repositório substituído por fakes em memória."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from core.knowledge import reembed

MODEL = "@modelo/novo"
# Valores esperados com nome (estilo do projeto para o PLR2004).
TOTAL_CHUNKS = 7
BATCHES_OF_3 = 3
FIRST_RUN_DONE = 4
SECOND_RUN_PENDING = 3
DONE_BEFORE_FAILURE = 3
FAILING_CALL = 2
T0_MEASURED_CHARS = 10_145_608
T0_ESTIMATED_NEURONS = 3636


class FakeStore:
    """Chunks em memória com o modelo do vetor atual de cada um."""

    def __init__(self, chunks: dict[int, str]) -> None:
        self.text = chunks
        self.model_of: dict[int, str] = dict.fromkeys(chunks, "antigo")
        self.commits = 0

    def backlog(self, session: Any, model: str) -> tuple[int, int]:
        pend = [i for i, m in self.model_of.items() if m != model]
        return len(pend), sum(len(self.text[i]) for i in pend)

    def missing(self, session: Any, model: str, limit: int) -> list[tuple[int, str]]:
        pend = sorted(i for i, m in self.model_of.items() if m != model)
        return [(i, self.text[i]) for i in pend[:limit]]

    def replace(
        self, session: Any, model: str, vectors: dict[int, list[float]]
    ) -> None:
        for chunk_id in vectors:
            self.model_of[chunk_id] = model
        self.commits += 1


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    s = FakeStore({i: f"texto {i}" for i in range(1, 8)})
    monkeypatch.setattr(reembed.db, "embedding_backlog", s.backlog)
    monkeypatch.setattr(reembed.db, "chunks_missing_embedding", s.missing)
    monkeypatch.setattr(reembed.db, "replace_chunk_embeddings", s.replace)
    return s


def _embed(texts: Sequence[str]) -> list[list[float]]:
    return [[0.0] for _ in texts]


def test_dry_run_so_conta_e_nao_chama_api(store: FakeStore) -> None:
    def no_api(texts: Sequence[str]) -> list[list[float]]:
        raise AssertionError("dry-run não chama a API")

    report = reembed.run(None, reembed.ReembedJob(model=MODEL, embed_batch=no_api))
    assert report.pending_chunks == TOTAL_CHUNKS
    assert report.embedded == 0
    assert store.commits == 0


def test_apply_processa_em_lotes_ate_acabar(store: FakeStore) -> None:
    job = reembed.ReembedJob(model=MODEL, embed_batch=_embed, batch_size=3, apply=True)
    report = reembed.run(None, job)
    assert report.embedded == TOTAL_CHUNKS
    assert report.batches == BATCHES_OF_3
    assert report.remaining == 0
    assert set(store.model_of.values()) == {MODEL}


def test_max_batches_para_e_retoma_do_que_falta(store: FakeStore) -> None:
    job = reembed.ReembedJob(
        model=MODEL, embed_batch=_embed, batch_size=2, max_batches=2, apply=True
    )
    first = reembed.run(None, job)
    assert first.embedded == FIRST_RUN_DONE
    second = reembed.run(None, job)
    assert second.pending_chunks == SECOND_RUN_PENDING
    assert second.embedded == SECOND_RUN_PENDING
    assert set(store.model_of.values()) == {MODEL}


def test_falha_da_api_preserva_lotes_ja_gravados(store: FakeStore) -> None:
    calls = {"n": 0}

    def flaky(texts: Sequence[str]) -> list[list[float]]:
        calls["n"] += 1
        if calls["n"] == FAILING_CALL:
            raise RuntimeError("quota")
        return _embed(texts)

    job = reembed.ReembedJob(model=MODEL, embed_batch=flaky, batch_size=3, apply=True)
    with pytest.raises(RuntimeError):
        reembed.run(None, job)
    assert sum(m == MODEL for m in store.model_of.values()) == DONE_BEFORE_FAILURE


def test_log_nao_contem_texto_de_chunk(store: FakeStore) -> None:
    lines: list[str] = []
    job = reembed.ReembedJob(model=MODEL, embed_batch=_embed, apply=True)
    reembed.run(None, job, log=lines.append)
    assert lines
    assert not any("texto" in line for line in lines)


def test_estimativa_de_neurons() -> None:
    # 10.145.608 chars medidos na T0 -> ~3.4M tokens -> ~3.6k neurons.
    assert reembed.estimate_neurons(T0_MEASURED_CHARS) == T0_ESTIMATED_NEURONS
