"""Knowledge base storage operations: session/engine, chunking, hybrid search.

Migrated from minimax-video-factory's `minimax_mcp/db.py`. The ORM schema
lives in `infra.db.models`; this module is the session factory plus the pure
text-chunking helpers and the CRUD/search functions that used to share the
file with the schema.

Config change vs. the original: `get_engine()` read `KB_DATABASE_URL` from
`os.environ` directly. Here it reads `settings.DATABASE_URL` (pydantic
Settings, `core/settings/config.py`) instead -- a mechanical swap, same value.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import cast, create_engine, delete, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from core.contracts import CatalogFilters, DocumentDraft, Embedder
from core.settings.config import settings
from infra.db.models import AiUsage, Chunk, Document, Embedding

logger = logging.getLogger(__name__)

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    # `global` (PLW0603) is the deliberate choice here, not an oversight: a
    # SQLAlchemy Engine owns a connection pool, and the whole point of this
    # function is to hand back the SAME one on every call rather than open a
    # fresh pool per call site. A class wrapper would just move the same
    # module-level mutable state one level down for no behavioural gain.
    global _engine  # noqa: PLW0603
    if _engine is None:
        _engine = create_engine(str(settings.DATABASE_URL), future=True)
    return _engine


def get_session() -> Session:
    # Same reasoning as get_engine(): caches the sessionmaker, not sessions
    # (each call still returns a fresh Session).
    global _SessionLocal  # noqa: PLW0603
    if _SessionLocal is None:
        _SessionLocal = sessionmaker[Session](bind=get_engine(), expire_on_commit=False)
    return _SessionLocal()


_TIMESTAMP_RE = re.compile(r"\[\s*\d+(?:\.\d+)?s\s*-\s*\d+(?:\.\d+)?s\s*\]\s*")


def strip_timestamps(text: str | None) -> str | None:
    """Drop `[12.34s - 56.78s]` markers from a Whisper transcription.

    The stored `transcription_text` keeps them -- they are how a claim is
    traced back to a moment in the video. But the chunks are what gets
    embedded, and there the markers are pure noise: they carry no meaning,
    they compete for room inside the 700-char budget, and they end up
    matching numeric queries.
    """
    if not text:
        return text
    return _TIMESTAMP_RE.sub("", text).strip()


def chunk_text(text: str, max_chars: int = 700, overlap: int = 100) -> list[str]:
    """Split text into overlapping chunks for embedding/search.

    max_chars defaults to 700 so dense content (code/JSON heavy) stays below
    the Ollama embedding batch limit (~512 tokens) even at ~0.75 tokens/char.
    """
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    overlap = max(0, min(overlap, max_chars - 1))
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        chunks.append(text[start:end])
        if end == len(text):
            break
        start = end - overlap
    return chunks


def save_document(
    session: Session,
    draft: DocumentDraft,
    *,
    embed_fn: Embedder,
    embedding_model: str,
) -> Document:
    """Insert a Document + its chunks + their embeddings in one transaction.

    The columns travel as a `DocumentDraft` TypedDict (audit F4c): the old
    16 per-column parameters collapse to 4, and pyright now checks the
    draft literal against the schema at every call site.
    """
    doc = Document(**draft)
    session.add(doc)
    session.flush()  # assigns doc.id

    text_for_chunks = "\n\n".join(
        filter(
            None,
            [
                draft["summary"],
                draft["tutorial"],
                strip_timestamps(draft["transcription_text"]),
            ],
        )
    )
    for idx, piece in enumerate(chunk_text(text_for_chunks)):
        chunk = Chunk(document_id=doc.id, chunk_text=piece, chunk_index=idx)
        session.add(chunk)
        session.flush()  # assigns chunk.id
        vector = embed_fn(piece)
        session.add(Embedding(chunk_id=chunk.id, model=embedding_model, vector=vector))

    session.commit()
    session.refresh(doc)
    return doc


def _fuse_rankings(
    keyword_rows: list[tuple[int, str]],
    semantic_rows: list[tuple[int, str]],
    top_k: int,
    rrf_k: float = 60.0,
) -> list[dict[str, Any]]:
    """Fuse keyword (ts_rank) and semantic (cosine) results with Reciprocal
    Rank Fusion (RRF).

    ts_rank scores live in ~0.01-0.1 while cosine similarity is ~0.6-0.9;
    summing them directly lets the semantic branch silently dominate. RRF is
    scale-free: each list contributes 1/(k + rank) per document, so a
    keyword-only match and a semantic-only match at the same rank weigh the
    same, and documents present in both lists get boosted. k=60 is the
    conventional RRF constant.

    Rows are (document_id, snippet) pairs, already ordered by relevance
    (keyword by ts_rank desc, semantic by distance asc). Returns merged docs
    sorted by the fused score, each with its accumulated snippets.
    """
    merged: dict[int, dict[str, Any]] = {}
    for rank, (doc_id, snippet) in enumerate(keyword_rows, start=1):
        entry = merged.setdefault(
            doc_id, {"document_id": doc_id, "snippets": [], "score": 0.0}
        )
        entry["snippets"].append(snippet)
        entry["score"] += 1.0 / (rrf_k + rank)
    for rank, (doc_id, snippet) in enumerate(semantic_rows, start=1):
        entry = merged.setdefault(
            doc_id, {"document_id": doc_id, "snippets": [], "score": 0.0}
        )
        entry["snippets"].append(snippet)
        entry["score"] += 1.0 / (rrf_k + rank)
    return sorted(merged.values(), key=lambda r: r["score"], reverse=True)[:top_k]


SearchMode = Literal["hybrid", "fts"]


def search_documents(
    session: Session,
    query: str,
    embed_fn: Embedder,
    top_k: int = 5,
    embedding_model: str | None = None,
) -> list[dict[str, Any]]:
    """Busca híbrida (só a lista de resultados). Ver `search_documents_mode`."""
    return search_documents_mode(
        session, query, embed_fn, top_k=top_k, embedding_model=embedding_model
    )[0]


def search_documents_mode(
    session: Session,
    query: str,
    embed_fn: Embedder,
    top_k: int = 5,
    embedding_model: str | None = None,
) -> tuple[list[dict[str, Any]], SearchMode]:
    """Combine Postgres full-text search with pgvector cosine similarity.

    A perna de palavra-chave (FTS) roda sempre. A perna semântica depende do
    embedder (Ollama local ou Workers AI) -- se ele falhar (rede, quota,
    credencial), a busca NÃO falha: devolve só o ranking FTS e o modo
    `"fts"`. Só a chamada ao embedder é protegida; erro de SQL continua
    subindo (banco fora é problema real, não modo degradado).

    `embedding_model` filtra a perna semântica pelos vetores daquele modelo.
    Sem o filtro, vetores de modelos diferentes com a MESMA dimensão (mxbai e
    bge-m3 são ambos 1024) seriam comparados entre si sem erro nenhum -- só
    com resultado ruim.
    """
    tsquery = func.plainto_tsquery("portuguese", query)
    keyword_rows = session.execute(
        select(
            Chunk.document_id,
            Chunk.chunk_text,
            func.ts_rank(
                func.to_tsvector("portuguese", Chunk.chunk_text), tsquery
            ).label("score"),
        )
        .where(func.to_tsvector("portuguese", Chunk.chunk_text).op("@@")(tsquery))
        .order_by(
            func.ts_rank(
                func.to_tsvector("portuguese", Chunk.chunk_text), tsquery
            ).desc()
        )
        .limit(top_k)
    ).all()

    mode: SearchMode = "hybrid"
    semantic: list[tuple[int, str]] = []
    try:
        query_vector = embed_fn(query)
    except Exception as e:  # qualquer falha do embedder degrada para FTS
        logger.warning(
            "embedding da consulta falhou (%s); busca só por palavra-chave",
            type(e).__name__,
        )
        mode = "fts"
    else:
        stmt = select(
            Chunk.document_id,
            Chunk.chunk_text,
            Embedding.vector.cosine_distance(query_vector).label("distance"),
        ).join(Embedding, Embedding.chunk_id == Chunk.id)
        if embedding_model is not None:
            stmt = stmt.where(Embedding.model == embedding_model)
        semantic_rows = session.execute(
            stmt.order_by(Embedding.vector.cosine_distance(query_vector)).limit(top_k)
        ).all()
        semantic = [(r.document_id, r.chunk_text) for r in semantic_rows]

    ranked = _fuse_rankings(
        keyword_rows=[(r.document_id, r.chunk_text) for r in keyword_rows],
        semantic_rows=semantic,
        top_k=top_k,
    )
    doc_ids = [r["document_id"] for r in ranked]
    if doc_ids:
        docs_by_id = {
            d.id: d
            for d in session.execute(
                select(Document).where(Document.id.in_(doc_ids))
            ).scalars()
        }
        for r in ranked:
            d = docs_by_id.get(r["document_id"])
            if d is not None:
                r["title"] = d.title
                r["source_url"] = d.source_url
                r["summary"] = d.summary
    return ranked, mode


def reindex_all(session: Session, embed_fn: Embedder, embedding_model: str) -> int:
    """Recompute chunks + embeddings for every document (e.g. after changing
    EMBEDDING_MODEL)."""
    docs = session.execute(select(Document)).scalars().all()
    for doc in docs:
        session.execute(delete(Chunk).where(Chunk.document_id == doc.id))
        session.flush()
        text_for_chunks = "\n\n".join(
            filter(None, [doc.summary, doc.tutorial, doc.transcription_text])
        )
        for idx, piece in enumerate(chunk_text(text_for_chunks)):
            chunk = Chunk(document_id=doc.id, chunk_text=piece, chunk_index=idx)
            session.add(chunk)
            session.flush()
            vector = embed_fn(piece)
            session.add(
                Embedding(chunk_id=chunk.id, model=embedding_model, vector=vector)
            )
    session.commit()
    return len(docs)


def embedding_backlog(session: Session, model: str) -> tuple[int, int]:
    """(chunks sem embedding do `model`, total de caracteres desses chunks)."""
    has_model = (
        select(Embedding.id)
        .where(Embedding.chunk_id == Chunk.id, Embedding.model == model)
        .exists()
    )
    row = session.execute(
        select(
            func.count(Chunk.id),
            func.coalesce(func.sum(func.length(Chunk.chunk_text)), 0),
        ).where(~has_model)
    ).one()
    return int(row[0]), int(row[1])


def chunks_missing_embedding(
    session: Session, model: str, limit: int
) -> list[tuple[int, str]]:
    """Próximo lote de chunks (id, texto) ainda sem vetor do `model`, por id."""
    has_model = (
        select(Embedding.id)
        .where(Embedding.chunk_id == Chunk.id, Embedding.model == model)
        .exists()
    )
    rows = session.execute(
        select(Chunk.id, Chunk.chunk_text)
        .where(~has_model)
        .order_by(Chunk.id)
        .limit(limit)
    ).all()
    return [(int(r.id), str(r.chunk_text)) for r in rows]


def replace_chunk_embeddings(
    session: Session, model: str, vectors: dict[int, list[float]]
) -> None:
    """Troca o vetor de cada chunk pelo do `model` (apaga os de outros
    modelos desse chunk) e faz commit -- uma transação por lote, então uma
    interrupção perde no máximo o lote corrente e a próxima execução retoma
    pelo que ainda falta. Chunks e FTS não são tocados."""
    if not vectors:
        return
    ids = list(vectors)
    session.execute(delete(Embedding).where(Embedding.chunk_id.in_(ids)))
    for chunk_id, vector in vectors.items():
        session.add(Embedding(chunk_id=chunk_id, model=model, vector=vector))
    session.commit()


def delete_documents(session: Session, *, source_url: str | None = None) -> int:
    """Delete documents (cascades chunks/embeddings via FK ondelete). Returns
    count.

    Optional source_url filter is useful for idempotent tests.
    """
    stmt = select(Document)
    if source_url is not None:
        stmt = stmt.where(Document.source_url == source_url)
    docs = session.execute(stmt).scalars().all()
    for doc in docs:
        session.delete(doc)
    session.commit()
    return len(docs)


def document_exists(
    session: Session,
    *,
    ig_pk: str | None = None,
    source_url: str | None = None,
) -> bool:
    """True if a document with that ig_pk (or source_url) already exists."""
    if ig_pk is not None:
        stmt = select(Document.id).where(Document.ig_pk == ig_pk)
    elif source_url is not None:
        stmt = select(Document.id).where(Document.source_url == source_url)
    else:
        return False
    return session.execute(stmt.limit(1)).first() is not None


def get_document_by_ig_pk(session: Session, ig_pk: str) -> Document | None:
    """O documento MAIS RECENTE já salvo para este ig_pk, se houver.

    Usado pelo caminho idempotente/status de `services.ig_import` -- precisa
    dos dados do documento (id/title/tags/...), não só do bool de
    `document_exists`. `order_by(Document.id.desc())` é obrigatório: um
    `ig_import_post(forcar=True)` cria um SEGUNDO documento com o mesmo
    `ig_pk` sem apagar o antigo (mesmo padrão de `scripts/ig_reprocessar.py`
    sem `--aplicar`), então sem ordenar, qual linha "ganha" fica a critério
    da ordem física do Postgres -- não necessariamente a mais nova.
    """
    return session.execute(
        select(Document)
        .where(Document.ig_pk == ig_pk)
        .order_by(Document.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def list_ig_pks(session: Session) -> set[str]:
    """Every non-null ig_pk currently stored (used to skip re-publishing)."""
    rows = session.execute(
        select(Document.ig_pk).where(Document.ig_pk.isnot(None))
    ).all()
    return {pk for (pk,) in rows if pk is not None}


def ig_stats(session: Session) -> dict[str, int]:
    """Counts behind `scripts/ig_relatorio.sh`'s "--- banco ---" section:
    how many documents came from Instagram, how many distinct posts that
    is (duplicates would mean something re-published without dedup), how
    many still have their media on disk, and how many landed in the last
    hour (recent-activity signal)."""
    has_ig_pk = Document.ig_pk.isnot(None)
    total = session.execute(
        select(func.count(Document.id)).where(has_ig_pk)
    ).scalar_one()
    distinct = session.execute(
        select(func.count(func.distinct(Document.ig_pk))).where(has_ig_pk)
    ).scalar_one()
    with_raw_file = session.execute(
        select(func.count(Document.id)).where(Document.raw_file_path.isnot(None))
    ).scalar_one()
    last_hour = session.execute(
        select(func.count(Document.id)).where(
            has_ig_pk, Document.created_at > func.now() - text("interval '1 hour'")
        )
    ).scalar_one()
    return {
        "total_with_ig_pk": total,
        "distinct_ig_pk": distinct,
        "with_raw_file_path": with_raw_file,
        "created_last_hour": last_hour,
    }


def _apply_catalog_filters(stmt: Any, filters: CatalogFilters):
    """Shared WHERE clauses for `count_documents`/`list_documents` -- kept
    in one place so the two can never drift (e.g. count matching more rows
    than the page actually returns).

    `tags` is stored as plain Postgres `json` (not `jsonb`), which has no
    containment operator -- `cast(..., JSONB)` is the standard way to query
    a `json` column as if it were `jsonb` without a migration.
    """
    if filters.platform:
        stmt = stmt.where(Document.platform == filters.platform)
    if filters.doc_type:
        stmt = stmt.where(Document.type == filters.doc_type)
    if filters.tag:
        stmt = stmt.where(cast(Document.tags, JSONB).contains([filters.tag]))
    return stmt


def count_documents(session: Session, filters: CatalogFilters | None = None) -> int:
    """Total documents matching the filters. Backs pagination for
    `list_documents` -- callers need the full count to compute `has_more`
    without loading every row."""
    stmt = _apply_catalog_filters(
        select(func.count(Document.id)), filters or CatalogFilters()
    )
    return session.execute(stmt).scalar_one()


def list_documents(
    session: Session,
    *,
    limit: int = 20,
    offset: int = 0,
    filters: CatalogFilters | None = None,
) -> list[Document]:
    """Paginated catalog of every document, newest first, optionally
    filtered by platform (instagram/youtube/manual/...), doc type
    (video/audio/text/markdown), and/or tag. Used to browse "what's in the
    knowledge base" (e.g. to pick ids for `export_documents`) without
    needing a search query -- `search_documents`/`export_search`'s
    "latest N" mode doesn't paginate past its `limit`."""
    stmt = _apply_catalog_filters(
        select(Document).order_by(Document.created_at.desc()),
        filters or CatalogFilters(),
    )
    stmt = stmt.limit(limit).offset(offset)
    return list(session.execute(stmt).scalars().all())


def record_ai_usage(session: Session, row: dict[str, Any]) -> None:
    """Uma linha do ledger (`ai_usage`). `row` traz kind/model/neurons e as
    contagens; nunca texto ou token. Commita na hora: o consumo já foi
    pago, não pode se perder num rollback posterior do documento."""
    session.add(AiUsage(**row))
    session.commit()


def neurons_spent_since(session: Session, since: datetime) -> float:
    """Soma dos neurons registrados desde `since` (início do dia UTC)."""
    total = session.execute(
        select(func.coalesce(func.sum(AiUsage.neurons), 0.0)).where(
            AiUsage.created_at >= since
        )
    ).scalar_one()
    return float(total)


def usage_by_model_since(
    session: Session, since: datetime
) -> list[tuple[str, str, int, float]]:
    """(kind, model, chamadas, neurons) desde `since`, para o relatório."""
    rows = session.execute(
        select(
            AiUsage.kind,
            AiUsage.model,
            func.count(AiUsage.id),
            func.coalesce(func.sum(AiUsage.neurons), 0.0),
        )
        .where(AiUsage.created_at >= since)
        .group_by(AiUsage.kind, AiUsage.model)
        .order_by(AiUsage.kind, AiUsage.model)
    ).all()
    return [(str(k), str(m), int(n), float(t)) for k, m, n, t in rows]
