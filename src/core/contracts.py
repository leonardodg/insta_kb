"""Contratos tipados compartilhados (audit F4: TypedDict/Protocol/draft).

Módulo folha: importa só `typing`, pode ser importado por `core`, `infra`,
`workers`, `api` e `mcp_server` sem ciclagem. Substitui o contrato
universal `dict[str, Any]` (F4a) e formaliza os callables já injetados
(F4b).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, NotRequired, Protocol, Required, TypedDict

# ── (a) TypedDicts para os retornos mais indexados por string ──────────────


class ErrResult(TypedDict):
    """Ramificacao de erro uniforme `{"ok": False, "error": str}`.

    TypedDict e fechado -- nao existe tipo generico de sucesso com chaves
    "extras", entao cada fronteira declara o proprio par Ok/Err (audit F4a
    aplicado nas fronteiras REST/MCP/RAG; ingest/llm permanecem
    `dict[str, Any]`, registrado no HANDOFF como escopo restante).
    """

    ok: Literal[False]
    error: str
    # Alguns produtores de erro (ex: core/knowledge/ingest.py) carregam um
    # terceiro campo `stage` -- FastAPI filtra chaves não declaradas no
    # response_model, então sem isso `stage` desaparece da resposta HTTP
    # sem erro nenhum assim que algum endpoint anotado como ErrResult puder
    # devolver esse shape (review da Task SOLID, 2026-10-07).
    stage: NotRequired[str]


class SearchOk(TypedDict):
    ok: Literal[True]
    query: str
    results: list[dict[str, Any]]
    # "hybrid" (palavra-chave + semântica) ou "fts" (embedder indisponível,
    # só palavra-chave). Opcional para não quebrar quem monta SearchOk à mão.
    mode: NotRequired[Literal["hybrid", "fts"]]


class AskOk(TypedDict):
    ok: Literal[True]
    query: str
    answer: str
    sources: list[dict[str, Any]]


class ReindexOk(TypedDict):
    ok: Literal[True]
    documents_reindexed: int


class QueueStatusOk(TypedDict):
    ok: Literal[True]
    queue: str
    ready: int
    dead: int
    consumers: int


class ControlCommandOk(TypedDict):
    ok: Literal[True]
    command: str


class ProgressOk(TypedDict):
    ok: Literal[True]
    last: list[dict[str, Any]]
    documents_with_ig_pk: int


class StatusReportOk(TypedDict):
    """Retorno de `services.ig_control.status_report` -- consolida as
    seções read-only de `scripts/ig_relatorio.sh` (fila, banco, disco) numa
    única chamada. Deixadas de fora: GPU (`nvidia-smi`, não alocada no
    container do MCP/API) e a série histórica em `disco.csv`/o grep do
    `worker.log` (ambos amarrados ao caminho de uma campanha específica de
    2026-08-10, não generalizáveis sem reprojetar)."""

    ok: Literal[True]
    queue: dict[str, Any]
    documents: dict[str, Any]
    disk: dict[str, Any]


class ImportPostOk(TypedDict):
    """Retorno de `services.ig_import.import_post` -- publicação assíncrona
    (não o documento pronto: ver `ImportStatusOk`/`ig_import_status`)."""

    ok: Literal[True]
    queued: bool
    reused: bool
    ig_pk: str
    document_id: NotRequired[int | None]
    title: NotRequired[str | None]
    tags: NotRequired[list[str] | None]
    source_url: NotRequired[str | None]


class ImportStatusOk(TypedDict):
    """Retorno de `services.ig_import.status` -- não distingue "na fila" de
    "processando"/"na DLQ", só "pronto" (`done`) vs "ainda não" (`pending`)."""

    ok: Literal[True]
    ig_pk: str
    status: str
    document_id: NotRequired[int | None]
    title: NotRequired[str | None]
    tags: NotRequired[list[str] | None]
    # Caminho do .md no VAULT_PATH, só quando status="done" E o arquivo
    # existe de verdade no disco (write_markdown_copy é best-effort -- pode
    # ter sido pulado por VAULT_PATH ausente, ou por gerar_markdown=False em
    # ig_import_post). Recalculado de forma determinística (ver
    # infra.vault.vault.markdown_path), não lido de uma coluna nova no
    # banco.
    md_path: NotRequired[str | None]


class ExportSearchOk(TypedDict):
    ok: Literal[True]
    total: int
    documents: list[dict[str, Any]]


class ListDocumentsOk(TypedDict):
    ok: Literal[True]
    total: int
    limit: int
    offset: int
    has_more: bool
    documents: list[dict[str, Any]]


class ExportDocumentsOk(TypedDict):
    ok: Literal[True]
    output_dir: str
    files: list[dict[str, Any]]


class ProcessResult(TypedDict, total=False):
    """Retorno de `workers.ig_worker.process_message` (`res["status"]`)."""

    status: Required[str]
    error: str
    document_id: int | None
    kind: str
    filepath: str
    filepaths: list[str]
    permanent: bool


class DocBuilt(TypedDict):
    """Retorno feliz dos builders `_build_video/_build_image_document`
    (`built["text"]`). Discriminante `ok: Literal` -- depois de
    `if not built["ok"]: return`, pyright afunila para cá.

    Sem `categoria`: a visão não decide mais categoria (nem vídeo nem
    imagem) -- quem decide é `core.knowledge.ingest._classificar`, uma vez
    só, sobre o texto já montado. Ver docs/ai-plans/2026-10-07-
    classificador-decisao-systemone.md."""

    ok: Literal[True]
    text: str
    lang: str
    doc_type: str
    # Caminho de capa.jpg (vídeo, via guardar_capa) -- None pra imagem/
    # carrossel, ou quando read_screen não devolveu capa nenhuma. Existe
    # pra process_message incluir no `filepaths` do ProcessResult, senão
    # `discard_media` nunca a apaga (bug real, 2026-10-08).
    capa: NotRequired[str | None]
    # Duração do(s) vídeo(s) transcritos, em segundos -- vem de
    # `Transcriber`/faster_whisper (`info.duration`), já calculada durante a
    # transcrição, sem custo extra. Presente quando `doc_type == "video"`
    # ou quando um carrossel misto tinha vídeo; ausente (None) pra
    # carrossel 100% imagem. Corrige `documents.duration_seconds` ficar
    # vazio pra quase todo vídeo (25 de 3136 antes do fix de 2026-10-10) --
    # o metadado de engajamento do Instagram (`media.video_duration`) só
    # vinha quando a mídia era baixada de verdade, nunca no caminho comum
    # de reaproveitar o disco.
    duration_seconds: NotRequired[float | None]


class DocBuiltErr(TypedDict, total=False):
    """Ramificação de erro dos builders (mesma chave `ok` como discriminante)."""

    ok: Required[Literal[False]]
    error: str
    permanent: bool
    filepaths: list[str]


class DocumentDraft(TypedDict):
    """Valor de entrada de `db.save_document` — derruba 16 params por
    coluna para ~4 (F4c)."""

    type: str
    source_url: str | None
    platform: str | None
    title: str | None
    language: str | None
    transcription_text: str | None
    summary: str | None
    tutorial: str | None
    objectives: str | None
    tags: list[str] | None
    raw_file_path: str | None
    llm_provider: str | None
    llm_model: str | None
    ig_pk: NotRequired[str | None]
    # Metadados de engajamento do post (Instagram) -- lidos do `Media` do
    # instagrapi, nenhum deles exige chamada nova à API. Ausentes quando o
    # documento não vem do Instagram (manual/markdown/etc) ou quando o
    # instagrapi não devolveu o campo.
    creator: NotRequired[str | None]
    views: NotRequired[int | None]
    likes: NotRequired[int | None]
    comment_count: NotRequired[int | None]
    duration_seconds: NotRequired[float | None]
    published_at: NotRequired[datetime | None]


class IngestMeta(TypedDict, total=False):
    """Metadados opcionais de `ingest_text`/`Ingester` — mesmo padrão de
    `DocumentDraft` (F4c): agrupa os campos de um documento num TypedDict
    em vez de kwargs soltos, derrubando `PLR0913` sem suprimir o aviso."""

    source_url: str | None
    title: str | None
    platform: str
    doc_type: str
    language: str
    ig_pk: str | None
    extra_tags: list[str] | None
    raw_file_path: str | None
    # True (default quando ausente) -- escreve a cópia .md em VAULT_PATH.
    # False pula a escrita por pedido explícito desta chamada (ex.
    # ig_import_post com gerar_markdown=False), não por falta de config.
    write_vault: bool
    # Metadados de engajamento do post -- ver DocumentDraft, mesmo
    # significado, só repassados por `process_message`/`ingest_text`.
    creator: str | None
    views: int | None
    likes: int | None
    comment_count: int | None
    duration_seconds: float | None
    published_at: datetime | None
    # "video" | "image" | "mixed" -- só pra distinguir no .md (frontmatter
    # `media_kind`) carrossel misto de vídeo puro, já que os dois salvam
    # `type: video`. Cai pra `doc_type` em `ingest_text` quando ausente
    # (ingest de texto/markdown manual nunca passa isto).
    media_kind: str


# ── (b) Protocol nos callables já injetados (F4b) ──────────────────────────


class Embedder(Protocol):
    def __call__(self, text: str) -> list[float]: ...


class Downloader(Protocol):
    # Parametros pos-only: nomes divergentes entre implementacoes
    # (ex.: `default_read_screen(video_path)`) continuam conformes.
    def __call__(self, message: dict[str, Any], /) -> dict[str, Any]: ...


class Transcriber(Protocol):
    def __call__(self, filepath: str, /) -> dict[str, Any]: ...


class Describer(Protocol):
    def __call__(self, filepath: str, /) -> dict[str, Any]: ...


class ScreenReader(Protocol):
    def __call__(self, filepath: str, /) -> dict[str, Any]: ...


class Ingester(Protocol):
    """Espelho da assinatura de `ingest_text`: `meta` agrupa os campos
    opcionais do documento (ver `IngestMeta`, mesmo padrão de
    `DocumentDraft`)."""

    def __call__(
        self, text: str, /, *, meta: IngestMeta | None = None
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ProcessDeps:
    """As 5 dependências de IO injetadas em `process_message` -- um
    `dataclass` em vez de 5 kwargs soltos (mesma motivação de
    `IngestMeta`/`DocumentDraft`: derrubar `PLR0913` sem suprimir).
    `TypedDict` não serve aqui -- os campos são *callables* tipados por
    `Protocol`, não dados serializáveis; um dataclass mantém cada um
    checado por tipo no ponto de uso (`deps.download`, não
    `deps["download"]`)."""

    download: Downloader
    ingest: Ingester
    transcribe: Transcriber | None = None
    describe: Describer | None = None
    read_screen: ScreenReader | None = None


@dataclass(frozen=True)
class CatalogFilters:
    """Filtros do catálogo, compartilhados por `list_documents`/
    `count_documents`/`_apply_catalog_filters` (`infra.db.repository`) --
    um objeto em vez de 3 kwargs repetidos em cada um dos três, e os
    chamadores (`api/main.py`, `core/knowledge/export.py`,
    `mcp_server/server.py`) constroem UM só e passam pros dois, em vez de
    arriscar os valores divergirem entre a contagem e a página."""

    platform: str | None = None
    doc_type: str | None = None
    tag: str | None = None
