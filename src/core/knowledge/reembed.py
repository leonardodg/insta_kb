"""Re-embedding retomável dos chunks para o modelo de embedding configurado.

Usado na migração para a Oracle (mxbai-embed-large local -> bge-m3 no
Workers AI), mas genérico: processa só chunks que ainda não têm vetor do
modelo alvo, em lotes com commit por lote. Interromper (Ctrl+C, quota,
rede) é seguro: a próxima execução continua do que falta.

Dry-run é o padrão: só conta e estima, não chama API nem grava.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from infra import db

# Só para a ESTIMATIVA impressa no dry-run (não controla nada): ~3 chars por
# token em português (mesma conta de infra.llm.client.CHARS_POR_TOKEN) e
# ~1.075 neurons por milhão de tokens no bge-m3 (tabela de preços consultada
# em 2026-12-16). Conferir o gasto real no painel da Cloudflare.
CHARS_PER_TOKEN = 3
NEURONS_PER_MILLION_TOKENS = 1075

BatchEmbedder = Callable[[Sequence[str]], list[list[float]]]


@dataclass(frozen=True)
class ReembedJob:
    model: str
    embed_batch: BatchEmbedder
    batch_size: int = 50
    max_batches: int | None = None
    apply: bool = False


@dataclass
class ReembedReport:
    pending_chunks: int
    pending_chars: int
    estimated_neurons: int
    embedded: int = 0
    batches: int = 0
    remaining: int = 0


def estimate_neurons(chars: int) -> int:
    tokens = chars / CHARS_PER_TOKEN
    return math.ceil(tokens / 1_000_000 * NEURONS_PER_MILLION_TOKENS)


def run(
    session: Any, job: ReembedJob, log: Callable[[str], None] = print
) -> ReembedReport:
    """Executa o job na sessão dada. `log` recebe só contagens (nunca texto
    de chunk, vetor ou credencial)."""
    pending, chars = db.embedding_backlog(session, job.model)
    report = ReembedReport(
        pending_chunks=pending,
        pending_chars=chars,
        estimated_neurons=estimate_neurons(chars),
        remaining=pending,
    )
    log(
        f"modelo alvo={job.model} pendentes={pending} chars={chars} "
        f"neurons_estimados~{report.estimated_neurons}"
    )
    if not job.apply or pending == 0:
        return report

    while job.max_batches is None or report.batches < job.max_batches:
        batch = db.chunks_missing_embedding(session, job.model, job.batch_size)
        if not batch:
            break
        vectors = job.embed_batch([text for _, text in batch])
        db.replace_chunk_embeddings(
            session,
            job.model,
            {chunk_id: vec for (chunk_id, _), vec in zip(batch, vectors, strict=True)},
        )
        report.batches += 1
        report.embedded += len(batch)
        report.remaining = max(pending - report.embedded, 0)
        log(
            f"lote {report.batches}: +{len(batch)} "
            f"(feitos={report.embedded} faltam~{report.remaining})"
        )
    return report
