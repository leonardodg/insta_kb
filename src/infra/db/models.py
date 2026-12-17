"""ORM models for the knowledge base: documents, their chunks, and embeddings.

Migrated from minimax-video-factory's `minimax_mcp/db.py`. Split out of that
module because it mixed two different things: the schema (this file) and the
session/query operations (repository.py).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from core.settings.config import settings

EMBEDDING_DIM = settings.EMBEDDING_DIM  # mxbai-embed-large


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(20))
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # index=True -- document_exists/get_document_by_ig_pk filtram por isso
    # em toda ingestão/dedup; sem o índice (ix_documents_ig_pk, já existia
    # no banco real antes deste model refletir) seria full scan.
    ig_pk: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    platform: Mapped[str | None] = mapped_column(String(50), nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str | None] = mapped_column(String(10), nullable=True)
    transcription_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    tutorial: Mapped[str | None] = mapped_column(Text, nullable=True)
    objectives: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    raw_file_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_provider: Mapped[str | None] = mapped_column(String(50), nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # Metadados de engajamento do post (Instagram) -- lidos do `Media` do
    # instagrapi (já buscado hoje pra outros fins, nenhuma chamada nova),
    # nunca preenchidos retroativamente em documentos antigos (NULL = não
    # capturado, não "zero"). `published_at` é a data do POST (`taken_at`
    # do instagrapi), diferente de `created_at` (data da ingestão aqui).
    creator: Mapped[str | None] = mapped_column(String(255), nullable=True)
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comment_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        # Busca por palavra-chave (repository.search_documents) roda
        # `to_tsvector('portuguese', chunk_text) @@ tsquery` -- sem este
        # índice GIN funcional seria full scan em toda busca. Já existia
        # no banco real antes deste model refletir (criado fora do ORM).
        Index(
            "ix_chunks_text_tsv",
            text("to_tsvector('portuguese'::regconfig, chunk_text)"),
            postgresql_using="gin",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE")
    )
    chunk_text: Mapped[str] = mapped_column(Text)
    chunk_index: Mapped[int] = mapped_column(Integer)

    document: Mapped[Document] = relationship(back_populates="chunks")
    embedding: Mapped[Embedding | None] = relationship(
        back_populates="chunk", uselist=False, cascade="all, delete-orphan"
    )


class Embedding(Base):
    __tablename__ = "embeddings"

    id: Mapped[int] = mapped_column(primary_key=True)
    chunk_id: Mapped[int] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), unique=True
    )
    model: Mapped[str] = mapped_column(String(100))
    vector: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM))

    chunk: Mapped[Chunk] = relationship(back_populates="embedding")


class AiUsage(Base):
    """Ledger de consumo do Workers AI (v2): uma linha por chamada paga.

    Sem texto, sem token, sem vetor -- só modelo, tipo, contagens e neurons
    ESTIMADOS (tokens x tarifa configurada). O budget diário soma `neurons`
    desde 00:00 UTC (quando a quota da Cloudflare zera)."""

    __tablename__ = "ai_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    kind: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(100))
    neurons: Mapped[float] = mapped_column(Float)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    audio_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    ig_pk: Mapped[str | None] = mapped_column(String(64), nullable=True)
