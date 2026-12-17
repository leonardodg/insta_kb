"""Insta Knowledge Base — MCP Server.

Exposes the Instagram-saved-posts pipeline (RabbitMQ queue + ig-worker) and
the knowledge base (Postgres + pgvector + local LLM) as MCP tools, for use
from an MCP client (OpenCode, Claude Desktop, etc.).

Ported from minimax-video-factory's `minimax_mcp/server.py` -- same
decorator/Field/`{"ok": bool, ...}` pattern -- but pared down to only the
tools whose underlying modules have been migrated to this project:
`ig_sync.py`/`queue.py`/`ig_worker.py` (Instagram) and `knowledge.py`/
`vault.py` (knowledge base). The video-generation tools (`submit_scene`,
`generate_video`, ...) stay in minimax-video-factory; they are out of scope
here.

LOCATION NOTE: this package is named `mcp_server`, not `mcp` -- `fastmcp`
itself depends on the `mcp` SDK package, and `src` is on `sys.path` for
this project (editable install), so a local `src/mcp/` package would shadow
the real `import mcp` fastmcp needs and break at import time. `mcp_server`
avoids that collision while still mirroring the existing `src/api/` /
`src/app/` sibling layout.

Run (stdio):
  uv run python src/mcp_server/server.py

Configuration: `core.settings.config.settings` (MCP_TRANSPORT, MCP_HOST,
MCP_PORT, and everything infra.queue/infra.instagram/core.knowledge read).
"""

from __future__ import annotations

import logging
import sys
from typing import Any

from fastmcp import FastMCP
from pydantic import Field

from core.contracts import (
    AskOk,
    ControlCommandOk,
    ErrResult,
    ExportDocumentsOk,
    ExportSearchOk,
    ImportPostOk,
    ImportStatusOk,
    ListDocumentsOk,
    ProgressOk,
    QueueStatusOk,
    ReindexOk,
    SearchOk,
    StatusReportOk,
)
from core.knowledge import knowledge
from core.settings.config import settings
from infra import db
from infra.instagram import ig_sync
from infra.queue import queue as ig_queue
from services import ig_control, ig_import

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
)
logger = logging.getLogger("mcp_server")

mcp = FastMCP("insta-knowledge-base")


# =============================================================================
# Instagram saved posts -> queue -> ig-worker
# =============================================================================


@mcp.tool()
def ig_sync_saved(
    reprocessar: bool = Field(
        default=False,
        description=(
            "Reenfileira TUDO, inclusive o que já está no banco "
            "(padrão: False -- publica só os ig_pk novos). "
            "Booleano: True ou False, não 1/0."
        ),
    ),
) -> dict[str, Any]:
    """Enfileira os posts salvos do Instagram (via IG_SESSIONID) na fila ig.saved.

    Não processa nada -- o daemon ig-worker consome a fila em background.
    Publica CONFORME enumera, uma coleção por vez, então o worker já começa a
    trabalhar antes de a varredura terminar.
    Retorna {ok, published, skipped_existing, descartados, total}.
    `descartados` são os posts que a listagem não conseguiu converter e pulou;
    o payload cru de cada um fica em `IG_DESCARTADOS_FILE`.
    """
    if not ig_sync.IG_SESSIONID:
        return {"ok": False, "error": ig_sync.SESSIONID_MISSING}
    conn = ig_queue.connect()
    try:
        channel = conn.channel()
        ig_queue.declare(channel)
        session = db.get_session()
        try:
            existing = db.list_ig_pks(session)
        finally:
            session.close()
        client = ig_sync.make_client()

        def progresso(ev: dict[str, Any]) -> None:
            logger.info(
                "ig_sync: %s -> %d na coleção, %d publicados, %d pulados "
                "(acumulado: %d)",
                ev["collection"],
                ev["in_collection"],
                ev["published"],
                ev["skipped"],
                ev["published_total"],
            )

        return ig_sync.sync_saved_posts(
            client,
            existing_pks=existing,
            publish_fn=lambda msg: ig_queue.publish(channel, msg),
            progress_fn=progresso,
            reprocessar=reprocessar,
        )
    except Exception as e:
        return {"ok": False, "error": f"ig_sync_saved failed: {e}"}
    finally:
        ig_queue.close(conn)


@mcp.tool()
def ig_queue_status() -> QueueStatusOk | ErrResult:
    """Mostra o tamanho da fila ig.saved (ready/dead) e quantos consumidores ativos."""
    return ig_control.queue_status()


@mcp.tool()
def ig_worker_start() -> ControlCommandOk | ErrResult:
    """Envia o comando 'start' ao daemon ig-worker (retoma o consumo da fila)."""
    return ig_control.publish_control_command("start")


@mcp.tool()
def ig_worker_stop() -> ControlCommandOk | ErrResult:
    """Envia o comando 'stop' ao daemon ig-worker (pausa o consumo da fila)."""
    return ig_control.publish_control_command("stop")


@mcp.tool()
def ig_status_report() -> StatusReportOk | ErrResult:
    """Retrato read-only do pipeline de IG: fila (`ready`/`dead`/
    `consumers`), banco (documentos com `ig_pk`, distintos, com mídia em
    disco, criados na última hora) e disco (MB usado em `downloads/ig`,
    pastas de post, MB/post, espaço livre). Equivalente da seção read-only
    de `scripts/ig_relatorio.sh`, sem GPU nem histórico de disco."""
    return ig_control.status_report()


@mcp.tool()
def ig_get_progress(
    last_n: int = Field(
        default=10,
        description="Quantos últimos resultados processados mostrar (padrão: 10)",
    ),
) -> ProgressOk | ErrResult:
    """Mostra os últimos N posts do Instagram processados pelo ig-worker
    (state file)."""
    return ig_control.get_progress(last_n)


@mcp.tool()
def ig_import_post(
    url: str = Field(description="Link do post do Instagram a importar (obrigatório)"),
    forcar: bool = Field(
        default=False,
        description=(
            "Reimportar mesmo se já existir um documento com esse post "
            "(publica de novo, cria um novo documento). Padrão: False. "
            "Booleano: True ou False, não 1/0."
        ),
    ),
    gerar_markdown: bool = Field(
        default=True,
        description=(
            "Gravar também uma cópia .md legível em VAULT_PATH. Padrão: True. "
            "Booleano: True ou False, não 1/0."
        ),
    ),
    manter_download: bool = Field(
        default=True,
        description=(
            "Manter o arquivo de mídia baixado no disco após ingerir. "
            "Padrão: True. Booleano: True ou False, não 1/0."
        ),
    ),
) -> ImportPostOk | ErrResult:
    """Importa um post do Instagram a partir do link (não precisa estar em
    'salvos'/coleção): publica na fila `ig.saved` COM PRIORIDADE ALTA --
    processa antes do restante do backlog, mas pelo mesmo worker (sem
    disputar GPU). Devolve na hora `{queued: true, ig_pk}` (ou o documento já
    existente, se `reused`). Acompanhe com `ig_import_status(ig_pk)`."""
    return ig_import.import_post(
        url,
        forcar=forcar,
        gerar_markdown=gerar_markdown,
        manter_download=manter_download,
    )


@mcp.tool()
def ig_import_status(
    ig_pk: str = Field(description="ig_pk devolvido por ig_import_post (obrigatório)"),
) -> ImportStatusOk | ErrResult:
    """Consulta se um post publicado por `ig_import_post` já foi processado
    (`status='done'`, com `document_id`/`title`/`tags` e `md_path` se o
    .md já existir em VAULT_PATH) ou ainda não (`status='pending'` -- pode
    estar na fila, sendo processado, ou ter caído na DLQ por erro; nesse
    último caso use `ig_queue_status` pra conferir `dead`)."""
    return ig_import.status(ig_pk)


# =============================================================================
# Knowledge base
# =============================================================================


@mcp.tool()
def knowledge_ingest_text(
    text: str = Field(
        description="Texto/transcrição já pronta para processar (obrigatório)"
    ),
    source_url: str | None = Field(
        default=None, description="URL de origem, se houver (padrão: None)"
    ),
    title: str | None = Field(
        default=None, description="Título do documento (padrão: None)"
    ),
    platform: str = Field(
        default="manual",
        description=('Origem: manual, instagram, youtube, podcast (padrão: "manual")'),
    ),
) -> dict[str, Any]:
    """Gera resumo+tutorial via LLM local e salva um texto/transcrição já pronto
    na base de conhecimento."""
    return knowledge.ingest_text(
        text,
        meta={"source_url": source_url, "title": title, "platform": platform},
    )


@mcp.tool()
def knowledge_ingest_markdown(
    path: str = Field(
        description=(
            "Arquivo .md ou diretório (ex.: caminho do Obsidian) a importar "
            "(obrigatório)"
        )
    ),
    recursive: bool = Field(
        default=False,
        description=(
            "Se path for diretório, incluir subdiretórios (padrão: False). "
            "Booleano: True ou False, não 1/0."
        ),
    ),
    doc_type: str = Field(
        default="document",
        description=(
            'Tipo do documento na base (ex.: document, tutorial). Padrão: "document"'
        ),
    ),
) -> dict[str, Any]:
    """Importa um ou mais arquivos markdown (ex.: tutoriais do Obsidian) para a
    base de conhecimento. Aproveita YAML frontmatter (title/tags/url) e reutiliza
    `## Summary` se houver; senão gera via LLM."""
    return knowledge.ingest_markdown(
        path, recursive=recursive, meta={"doc_type": doc_type}
    )


@mcp.tool()
def knowledge_ingest_video(
    url: str = Field(
        description="URL do vídeo (Instagram Reel, YouTube, etc.) (obrigatório)"
    ),
    browser: str = Field(
        default="chrome", description='Navegador para cookies (padrão: "chrome")'
    ),
    whisper_model: str = Field(
        default=settings.WHISPER_MODEL,
        description=f'Tamanho do modelo Whisper (padrão: "{settings.WHISPER_MODEL}")',
    ),
) -> dict[str, Any]:
    """Baixa, transcreve e documenta um vídeo na base de conhecimento (resumo +
    tutorial via LLM)."""
    return knowledge.ingest_video(
        url,
        browser=browser,
        downloads_dir=settings.IG_DOWNLOADS_DIR,
        whisper_model=whisper_model,
        whisper_device=settings.WHISPER_DEVICE,
    )


@mcp.tool()
def knowledge_ingest_audio(
    path_or_url: str = Field(
        description=(
            "Caminho local de um áudio/podcast, ou URL para baixar (obrigatório)"
        )
    ),
    browser: str = Field(
        default="chrome",
        description='Navegador para cookies, se for URL (padrão: "chrome")',
    ),
    whisper_model: str = Field(
        default=settings.WHISPER_MODEL,
        description=f'Tamanho do modelo Whisper (padrão: "{settings.WHISPER_MODEL}")',
    ),
) -> dict[str, Any]:
    """Transcreve e documenta um áudio/podcast na base de conhecimento (resumo +
    tutorial via LLM)."""
    return knowledge.ingest_audio(
        path_or_url,
        browser=browser,
        downloads_dir=settings.IG_DOWNLOADS_DIR,
        whisper_model=whisper_model,
        whisper_device=settings.WHISPER_DEVICE,
    )


@mcp.tool()
def knowledge_search(
    query: str = Field(
        description=(
            "Termo ou pergunta para buscar na base de conhecimento (obrigatório)"
        )
    ),
    top_k: int = Field(
        default=5, description="Número máximo de resultados (padrão: 5)"
    ),
) -> SearchOk | ErrResult:
    """Busca na base de conhecimento (palavra-chave + semântica) e retorna os
    documentos mais relevantes."""
    return knowledge.search(query, top_k=top_k)


@mcp.tool()
def knowledge_ask(
    query: str = Field(
        description=(
            "Pergunta em linguagem natural sobre o que já foi salvo (obrigatório)"
        )
    ),
    top_k: int = Field(
        default=3, description="Quantos documentos usar como contexto (padrão: 3)"
    ),
) -> AskOk | ErrResult:
    """Responde a uma pergunta usando RAG sobre a base de conhecimento (busca + LLM)."""
    return knowledge.ask(query, top_k=top_k)


@mcp.tool()
def knowledge_reindex(
    embedding_model: str | None = Field(
        default=None,
        description=(
            "Modelo de embedding a usar (padrão: None -- usa "
            f'settings.EMBEDDING_MODEL, hoje "{settings.EMBEDDING_MODEL}")'
        ),
    ),
) -> ReindexOk | ErrResult:
    """Recalcula chunks e embeddings de todos os documentos (use após trocar de
    modelo de embedding)."""
    return knowledge.reindex(embedding_model=embedding_model)


@mcp.tool()
def kb_list_documents(
    limit: int = Field(
        default=20, description="Quantos documentos por página (padrão: 20)"
    ),
    offset: int = Field(default=0, description="Quantos documentos pular (padrão: 0)"),
    platform: str | None = Field(
        default=None,
        description=(
            "Filtra por origem (ex.: instagram, youtube, manual). "
            "Padrão: None (sem filtro)"
        ),
    ),
    doc_type: str | None = Field(
        default=None,
        description=(
            "Filtra por categoria (video, audio, text, markdown). "
            "Padrão: None (sem filtro)"
        ),
    ),
    tag: str | None = Field(
        default=None,
        description="Filtra por uma tag exata. Padrão: None (sem filtro)",
    ),
) -> ListDocumentsOk | ErrResult:
    """Lista o catálogo completo de documentos (paginado, mais recente
    primeiro), com filtros por categoria/origem/tag -- navegue por tudo que
    já está documentado, sem precisar de uma busca, para decidir o que
    exportar com kb_export."""
    return knowledge.list_documents(
        limit=limit, offset=offset, platform=platform, doc_type=doc_type, tag=tag
    )


@mcp.tool()
def kb_export_search(
    query: str | None = Field(
        default=None,
        description=(
            "Texto para buscar em título/resumo/conteúdo. "
            "Padrão: None (sem busca por texto)"
        ),
    ),
    ids: list[int] | None = Field(
        default=None,
        description="IDs diretos dos documentos. Padrão: None (não filtra por id)",
    ),
    limit: int = Field(
        default=20, description="Número máximo de resultados (padrão: 20)"
    ),
) -> ExportSearchOk | ErrResult:
    """Lista documentos para export -- por IDs, por busca, ou os mais recentes.
    Não grava nada; use a lista para confirmar e depois chamar kb_export."""
    return knowledge.export_search(query=query, ids=ids, limit=limit)


@mcp.tool()
def kb_export(
    ids: list[int] = Field(
        description=(
            "IDs dos documentos a exportar (confirme antes com kb_export_search). "
            "Obrigatório."
        )
    ),
    output_dir: str = Field(
        default="output/kb-export/",
        description=(
            "Diretório de destino dos .md (os arquivos caem em "
            '<output_dir>/Knowledge/). Padrão: "output/kb-export/"'
        ),
    ),
) -> ExportDocumentsOk | ErrResult:
    """Exporta os documentos selecionados como arquivos .md legíveis."""
    return knowledge.export_documents(ids=ids, output_dir=output_dir)


# ---------------- entrypoint ----------------
def main() -> None:
    # Fail-closed: este servidor expõe TODAS as tools e não tem auth. Se o
    # ambiente pede o perfil público, subir este aqui seria abrir a admin
    # sem token -- o público é outro entrypoint (mcp_server.public).
    if settings.MCP_PROFILE != "full":
        sys.exit(
            f"MCP_PROFILE={settings.MCP_PROFILE!r}: este servidor é só o perfil "
            "'full'; para o público use `python -m mcp_server.public`"
        )
    transport = settings.MCP_TRANSPORT
    if transport in ("stdio", "http", "streamable-http", "sse"):
        logger.info(
            "Starting Insta Knowledge Base MCP server (transport=%s)", transport
        )
        if transport == "stdio":
            mcp.run(transport="stdio")
        else:
            kwargs: dict[str, Any] = {
                "host": settings.MCP_HOST,
                "port": settings.MCP_PORT,
            }
            # "http" is accepted above as an alias but FastMCP's actual
            # transport name is "streamable-http" -- both need /mcp, or
            # .mcp.json's http://.../mcp 404s (review finding, 2026-10-07).
            if transport in ("streamable-http", "http"):
                kwargs["path"] = "/mcp"
            mcp.run(transport=transport, **kwargs)
    else:
        sys.exit(
            f"Unknown MCP_TRANSPORT={transport!r} "
            "(use stdio, http, streamable-http or sse)"
        )


if __name__ == "__main__":
    main()
