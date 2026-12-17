"""Background daemon consumer for the Instagram saved-posts queue.

Migrated from minimax-video-factory's `minimax_mcp/ig_worker.py`.

ESTRUTURA (após o fatiamento do audit F1/SRP): este módulo é só a
ORQUESTRAÇÃO — montagem dos documentos, injeção dos defaults (GPU/LLM) e o
laço de consumo AMQP. A lógica de cada etapa mora nos irmãos:

- `workers.text`          — remoção de CTA e limpeza de título;
- `workers.media_download` — instagrapi/yt-dlp, cache em disco, classificação;
- `workers.screen`         — ffmpeg/ffprobe, OCR e fusão do texto de tela;
- `workers.consumer`       — comandos start/stop, ack, DLQ, progresso, ritmo.

Os nomes movidos são re-exportados aqui (ver `__all__`) para que os
scripts (`ig_reprocessar.py`, `ig_pendentes.py`), os testes e o
`python -m workers.ig_worker` continuem importando deste caminho.

Consumes ig.saved one message at a time (prefetch=1), downloads the media,
transcribes (video) or describes (image) it, ingests it into the knowledge
base, optionally deletes the downloaded file, and acks. Failures go through
infra.queue.queue.handle_failure (attempts -> DLQ).

The per-item logic (process_message/classify_file/apply_command) is pure and
injected with download/transcribe/describe/ingest callables so it can be unit
tested without RabbitMQ, GPU or network.

Config reads (IG_DOWNLOADS_DIR, IG_DELETE_AFTER_INGEST, WHISPER_MODEL,
IG_WORKER_MIN_INTERVAL, WHISPER_DEVICE, IG_SCREEN_FRAMES, IG_STATE_FILE) come
from `core.settings.config.settings` instead of `os.environ` directly.

`_default_download`'s final fallback path uses `infra.downloader.VideoDownloader`
(yt-dlp wrapper) inside `workers.media_download`. The instagrapi-authenticated
path (the primary one for saved/private posts) does not need it; the yt-dlp
fallback is only hit for public posts without IG_SESSIONID, and the import
stays lazy so importing this module never pulls yt-dlp in for the common case.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from core.contracts import (
    Describer,
    DocBuilt,
    DocBuiltErr,
    ProcessDeps,
    ProcessResult,
    ScreenReader,
    Transcriber,
)
from core.knowledge import knowledge
from core.settings.config import settings, worker_config_errors
from infra import db
from infra.instagram import ig_sync
from infra.llm import client as llm
from infra.llm import usage
from infra.queue import queue as ig_queue
from workers import budget
from workers.consumer import (
    apply_command,
    pace_after,
    pace_sleep_seconds,
    record_progress,
    requeue_or_dead_letter,
    safe_ack,
)
from workers.media_download import (
    VIDEO_EXTS,
    classify_file,
    default_download,
    download_targets,
    existing_media,
    post_media_dir,
)
from workers.media_download import (
    default_download as _default_download,
)
from workers.media_download import (
    targets_from_info as _targets_from_info,
)
from workers.screen import (
    default_read_screen,
    extract_frames,
    guardar_capa,
    merge_screen_text,
)
from workers.screen import (
    default_read_screen as _default_read_screen,
)
from workers.text import clean_title, strip_cta

# Re-exported surface kept stable for scripts/tests (see module docstring).
__all__ = [
    "VIDEO_EXTS",
    "_default_download",
    "_default_read_screen",
    "_targets_from_info",
    "apply_command",
    "clean_title",
    "classify_file",
    "default_download",
    "default_read_screen",
    "discard_media",
    "download_targets",
    "existing_media",
    "extract_frames",
    "guardar_capa",
    "merge_screen_text",
    "pace_sleep_seconds",
    "post_media_dir",
    "process_message",
    "run",
    "strip_cta",
]

logger = logging.getLogger(__name__)

# Guardar a mídia é o padrão: uma requisição ao Instagram é escassa e
# punível, enquanto reprocessar na GPU é lento mas local, repetível e sem
# consequência externa.
IG_DELETE_AFTER_INGEST = settings.IG_DELETE_AFTER_INGEST
WHISPER_MODEL = settings.WHISPER_MODEL
WHISPER_DEVICE = settings.WHISPER_DEVICE


def _transcribe_video_section(
    video_path: str,
    *,
    transcribe: Transcriber,
    read_screen: ScreenReader | None,
) -> dict[str, Any]:
    """Transcribe one video file + read its screen text/capa/duration.

    Extracted out of `_build_video_document` so `_build_mixed_carousel_
    document` (carrossel com vídeo no meio) reúsa exatamente a mesma lógica
    -- antes, carrossel misto simplesmente IGNORAVA o vídeo inteiro (fala,
    tela e duração), não só a duração.

    Returns {"ok": True, "fala", "tela", "descricao_video", "capa",
    "duration_seconds", "lang"} or {"ok": False, "error"}.
    """
    tr = transcribe(video_path)
    if not tr.get("ok"):
        return {"ok": False, "error": tr.get("error", "transcribe failed")}
    fala = (tr.get("text") or "").strip()
    lang = tr.get("language", "pt") if fala else "pt"
    # `info.duration` do faster_whisper -- já calculada durante a
    # transcrição, nenhuma chamada/arquivo extra. Mais confiável que
    # `media.video_duration` do Instagram, que só vem quando a mídia é
    # baixada de verdade (nunca no caminho comum de reaproveitar o disco).
    duration_seconds = tr.get("duration")

    tela = ""
    descricao_video = ""
    capa: str | None = None
    if read_screen is not None:
        rs = read_screen(video_path)
        if rs.get("ok"):
            tela = (rs.get("text") or "").strip()
            descricao_video = (rs.get("descricao") or "").strip()
            # `capa.jpg` é gravada ao lado do vídeo por `guardar_capa`
            # (workers/screen.py), fora da lista de `filepaths` baixados --
            # sem propagar o caminho aqui, `_discard_media`/`discard_media`
            # nunca a apagam, e ela sobra em disco pra sempre mesmo com
            # IG_DELETE_AFTER_INGEST=True (bug real, 2026-10-08).
            capa = rs.get("capa")
        else:
            logger.warning("leitura de tela falhou: %s", rs.get("error"))

    return {
        "ok": True,
        "fala": fala,
        "tela": tela,
        "descricao_video": descricao_video,
        "capa": capa,
        "duration_seconds": duration_seconds,
        "lang": lang,
    }


def _build_video_document(
    message: dict[str, Any],
    dl: dict[str, Any],
    filepaths: list[str],
    *,
    transcribe: Transcriber | None,
    read_screen: ScreenReader | None,
) -> DocBuilt | DocBuiltErr:
    """Transcribe+read the first video file and assemble the ingest text.

    Split out of `process_message` (which was tripping PLR0911/PLR0912/
    PLR0915) -- this is the whole "video" branch, pure and self-contained.

    Returns {"ok": True, "text", "lang", "doc_type": "video",
    "duration_seconds"} or {"ok": False, "error", "filepaths", ["permanent"]}.
    """
    if transcribe is None:
        return {
            "ok": False,
            "error": "no transcribe provided for video",
            "filepaths": filepaths,
        }
    section = _transcribe_video_section(
        filepaths[0], transcribe=transcribe, read_screen=read_screen
    )
    if not section["ok"]:
        return {"ok": False, "error": section["error"], "filepaths": filepaths}
    fala, tela, descricao_video = (
        section["fala"],
        section["tela"],
        section["descricao_video"],
    )
    lang = section["lang"]

    legenda = (
        dl.get("caption") or message.get("caption") or message.get("title") or ""
    ).strip()

    partes: list[str] = []
    if fala:
        partes.append(fala)
    if tela:
        partes.append(f"--- texto na tela ---\n{tela}")
    if descricao_video:
        partes.append(f"--- descrição do vídeo ---\n{descricao_video}")
    if legenda:
        partes.append(f"--- legenda ---\n{legenda}")
    text = "\n\n".join(partes)

    logger.info(
        "ig_pk=%s: fala=%d tela=%d descrição=%d legenda=%d caracteres",
        message.get("ig_pk"),
        len(fala),
        len(tela),
        len(descricao_video),
        len(legenda),
    )
    if not text.strip():
        return {
            "ok": False,
            "error": "sem fala, sem tela e sem legenda",
            "permanent": True,
            "filepaths": filepaths,
        }
    if not fala:
        logger.info(
            "ig_pk=%s sem fala; documento montado com %d caracteres de "
            "tela/descrição/legenda",
            message.get("ig_pk"),
            len(text),
        )
    return {
        "ok": True,
        "text": text,
        "lang": lang,
        "doc_type": "video",
        "capa": section["capa"],
        "duration_seconds": section["duration_seconds"],
    }


def _describe_one_image(
    fp: str,
    *,
    describe: Describer,
    read_screen: ScreenReader | None,
) -> dict[str, Any]:
    """Describe+read_screen for a single carousel image. Split out of
    `_build_image_document` to keep its branch count under control
    (PLR0912).

    Returns {"ok": True, "piece", "screen_text"} or {"ok": False, "error"}.
    """
    de = describe(fp)
    if not de.get("ok"):
        return {"ok": False, "error": str(de.get("error", "describe failed"))}
    screen_text = ""
    if read_screen is not None:
        rs = read_screen(fp)
        if rs.get("ok") and (rs.get("text") or "").strip():
            screen_text = rs["text"].strip()
        elif not rs.get("ok"):
            logger.warning("leitura de texto da imagem falhou: %s", rs.get("error"))
    return {
        "ok": True,
        "piece": de.get("conteudo_principal") or de.get("text") or "",
        "screen_text": screen_text,
    }


def _build_image_document(
    message: dict[str, Any],
    dl: dict[str, Any],
    filepaths: list[str],
    *,
    describe: Describer | None,
    read_screen: ScreenReader | None,
) -> DocBuilt | DocBuiltErr:
    """Describe each image file (carousels included) and assemble the
    ingest text. Same split rationale as `_build_video_document`.

    Returns {"ok": True, "text", "lang": "pt", "doc_type": "image"} or
    {"ok": False, "error", "filepaths"}.
    """
    if describe is None:
        return {
            "ok": False,
            "error": "no describe provided for image",
            "filepaths": filepaths,
        }
    pieces: list[str] = []
    escritos: list[str] = []
    imagens = [fp for fp in filepaths if classify_file(fp) == "image"]
    if not imagens:
        return {
            "ok": False,
            "error": "carrossel sem nenhuma imagem para descrever",
            "filepaths": filepaths,
        }
    if len(imagens) < len(filepaths):
        logger.info(
            "ig_pk=%s: carrossel misto, descrevendo %d imagem(ns) e "
            "ignorando %d vídeo(s)",
            message.get("ig_pk"),
            len(imagens),
            len(filepaths) - len(imagens),
        )
    falhas: list[str] = []
    for fp in imagens:
        r = _describe_one_image(fp, describe=describe, read_screen=read_screen)
        if not r["ok"]:
            falhas.append(r["error"])
            logger.warning("descrição falhou em %s: %s", Path(fp).name, r["error"])
            continue
        pieces.append(r["piece"])
        if r["screen_text"]:
            escritos.append(r["screen_text"])
    if falhas and not pieces:
        return {
            "ok": False,
            "error": (
                f"describe falhou em todas as {len(falhas)} imagem(ns): {falhas[0]}"
            ),
            "filepaths": filepaths,
        }
    descricao = "\n\n".join(p for p in pieces if p)
    lido = merge_screen_text(escritos)
    partes: list[str] = []
    if lido:
        partes.append(f"--- texto na imagem ---\n{lido}")
    if descricao:
        partes.append(f"--- descrição da imagem ---\n{descricao}")
    legenda = (
        dl.get("caption") or message.get("caption") or message.get("title") or ""
    ).strip()
    if legenda:
        partes.append(f"--- legenda ---\n{legenda}")
    text = "\n\n".join(partes)
    return {
        "ok": True,
        "text": text,
        "lang": "pt",
        "doc_type": "image",
    }


def _describe_images_section(
    imagens: list[str],
    *,
    describe: Describer | None,
    read_screen: ScreenReader | None,
) -> dict[str, Any]:
    """Describe each image + merge their screen text. Extracted out of
    `_build_mixed_carousel_document` só pra manter o branch count dela sob
    controle (PLR0912) -- mesmo laço que `_build_image_document` já tinha
    inline.

    Returns {"descricao", "tela", "falhas": [erro, ...]}.
    """
    if describe is None:
        return {"descricao": "", "tela": "", "falhas": []}
    pieces: list[str] = []
    escritos: list[str] = []
    falhas: list[str] = []
    for fp in imagens:
        r = _describe_one_image(fp, describe=describe, read_screen=read_screen)
        if not r["ok"]:
            falhas.append(r["error"])
            logger.warning("descrição falhou em %s: %s", Path(fp).name, r["error"])
            continue
        pieces.append(r["piece"])
        if r["screen_text"]:
            escritos.append(r["screen_text"])
    return {
        "descricao": "\n\n".join(p for p in pieces if p),
        "tela": merge_screen_text(escritos),
        "falhas": falhas,
        "n_descritas": len(pieces),
    }


def _build_mixed_carousel_document(  # noqa: PLR0913 -- mesma assinatura de deps injetadas que _build_video_document/_build_image_document, +1 por combinar as duas (transcribe e describe)
    message: dict[str, Any],
    dl: dict[str, Any],
    filepaths: list[str],
    *,
    transcribe: Transcriber | None,
    describe: Describer | None,
    read_screen: ScreenReader | None,
) -> DocBuilt | DocBuiltErr:
    """Carrossel com vídeo E imagem juntos -- transcreve o(s) vídeo(s) E
    descreve a(s) imagem(ns), em vez de um ignorar o outro.

    Antes desta função, `process_message` decidia o caminho inteiro pelo
    PRIMEIRO arquivo baixado: carrossel com imagem na frente ia pra
    `_build_image_document`, que descartava qualquer vídeo por completo
    (nem a fala entrava no texto); carrossel com vídeo na frente ia pra
    `_build_video_document`, que só olhava esse primeiro arquivo e
    descartava o resto das imagens. Bug real, pego 2026-10-10 investigando
    por que `duration_seconds` ficava vazio.

    Transcreve só o PRIMEIRO vídeo do carrossel (igual a `_build_video_
    document` fazia pro próprio vídeo) -- um carrossel do Instagram com
    mais de um vídeo é o caso raro, não o comum; se aparecer, o(s) extra(s)
    entra(m) como imagem seria errado, então por ora ficam de fora do
    texto (mas não impedem o resto do carrossel de ser processado).

    `doc_type` sai "video": há conteúdo falado pra classificar, e é o tipo
    que carrega `duration_seconds`.

    Returns {"ok": True, "text", "lang", "doc_type": "video",
    "duration_seconds"} or {"ok": False, "error", "filepaths"}.
    """
    videos = [fp for fp in filepaths if classify_file(fp) == "video"]
    imagens = [fp for fp in filepaths if classify_file(fp) == "image"]

    video_section: dict[str, Any] | None = None
    if videos and transcribe is not None:
        video_section = _transcribe_video_section(
            videos[0], transcribe=transcribe, read_screen=read_screen
        )
        if not video_section["ok"]:
            logger.warning(
                "ig_pk=%s: transcrição do vídeo do carrossel falhou: %s",
                message.get("ig_pk"),
                video_section["error"],
            )
            video_section = None

    img_section = _describe_images_section(
        imagens, describe=describe, read_screen=read_screen
    )

    if video_section is None and not img_section["descricao"]:
        falhas = img_section["falhas"]
        error = (
            f"describe falhou em todas as {len(falhas)} imagem(ns): {falhas[0]}"
            if falhas
            else "carrossel misto sem vídeo transcrito e sem imagem descrita"
        )
        return {"ok": False, "error": error, "filepaths": filepaths}

    fala = video_section["fala"] if video_section else ""
    tela_video = video_section["tela"] if video_section else ""
    descricao_video = video_section["descricao_video"] if video_section else ""
    descricao_imagem = img_section["descricao"]
    tela_imagem = img_section["tela"]
    legenda = (
        dl.get("caption") or message.get("caption") or message.get("title") or ""
    ).strip()

    partes: list[str] = []
    if fala:
        partes.append(fala)
    if tela_video:
        partes.append(f"--- texto na tela do vídeo ---\n{tela_video}")
    if descricao_video:
        partes.append(f"--- descrição do vídeo ---\n{descricao_video}")
    if tela_imagem:
        partes.append(f"--- texto na imagem ---\n{tela_imagem}")
    if descricao_imagem:
        partes.append(f"--- descrição da imagem ---\n{descricao_imagem}")
    if legenda:
        partes.append(f"--- legenda ---\n{legenda}")
    text = "\n\n".join(partes)

    logger.info(
        "ig_pk=%s: carrossel misto -- fala=%d tela_video=%d descrição_video=%d "
        "imagens_descritas=%d/%d legenda=%d caracteres",
        message.get("ig_pk"),
        len(fala),
        len(tela_video),
        len(descricao_video),
        img_section["n_descritas"],
        len(imagens),
        len(legenda),
    )
    if not text.strip():
        return {
            "ok": False,
            "error": "sem fala, sem descrição de imagem e sem legenda",
            "permanent": True,
            "filepaths": filepaths,
        }
    return {
        "ok": True,
        "text": text,
        "lang": (video_section["lang"] if video_section else "pt"),
        "doc_type": "video",
        "capa": video_section["capa"] if video_section else None,
        "duration_seconds": (
            video_section["duration_seconds"] if video_section else None
        ),
    }


def process_message(message: dict[str, Any], *, deps: ProcessDeps) -> ProcessResult:
    """Download -> transcribe/describe -> ingest. Pure; all IO injected via
    `deps` (ver `ProcessDeps`).

    Vídeo puro transcreve o primeiro arquivo baixado. Carrossel 100% imagem
    descreve cada arquivo e junta os `conteudo_principal` num texto só.
    Carrossel MISTO (vídeo + imagem) transcreve o vídeo E descreve as
    imagens, combinando os dois (ver `_build_mixed_carousel_document` --
    antes, um descartava o outro por completo, bug pego 2026-10-10).
    Categoria/tipo/tags são decididos por `deps.ingest` (via systemone,
    vocabulário fixo nosso) sobre o texto já montado -- não mais pela visão
    por imagem nem pelas coleções do Instagram, o que também corrige vídeo
    nunca ter recebido categoria antes.
    """
    if not message:
        return {"status": "error", "error": "empty message"}

    dl = deps.download(message)
    if not dl.get("ok"):
        return {"status": "error", "error": dl.get("error", "download failed")}
    filepaths = [f for f in (dl.get("filepaths") or [dl.get("filepath")]) if f]
    if not filepaths:
        return {"status": "error", "error": "no file downloaded"}

    tem_video = any(classify_file(fp) == "video" for fp in filepaths)
    tem_imagem = any(classify_file(fp) == "image" for fp in filepaths)
    # "mixed"/"video"/"image" -- só pro frontmatter `media_kind` do .md (ver
    # IngestMeta), distinguindo carrossel misto de vídeo puro (os dois
    # salvam doc_type/`type` "video" no banco).
    media_kind = (
        "mixed" if (tem_video and tem_imagem) else ("video" if tem_video else "image")
    )
    if tem_video and tem_imagem:
        built = _build_mixed_carousel_document(
            message,
            dl,
            filepaths,
            transcribe=deps.transcribe,
            describe=deps.describe,
            read_screen=deps.read_screen,
        )
    elif tem_video:
        built = _build_video_document(
            message,
            dl,
            filepaths,
            transcribe=deps.transcribe,
            read_screen=deps.read_screen,
        )
    else:
        built = _build_image_document(
            message, dl, filepaths, describe=deps.describe, read_screen=deps.read_screen
        )
    if built["ok"] is False:
        # Comprehension filtra `ok` dinamicamente; pyright nao fecha o
        # TypedDict a partir dele -- o cast documenta essa fronteira.
        return cast(
            ProcessResult,
            {"status": "error", **{k: v for k, v in built.items() if k != "ok"}},
        )

    text, lang, doc_type = built["text"], built["lang"], built["doc_type"]

    extra_tags = (
        [f"colecao:{message['collection_name']}"]
        if message.get("collection_name")
        else None
    )
    text = strip_cta(text)
    # Mensagem fina (ig_import_post, sem autenticar) chega com title=None --
    # a legenda real só existe depois do download (`dl["caption"]`). Backfill
    # só quando a mensagem não trouxe nada; posts de ig_sync_saved já têm
    # `message["title"]` (primeira linha da legenda) e não são afetados.
    title_raw = message.get("title")
    if not title_raw and dl.get("caption"):
        title_raw = dl["caption"].splitlines()[0][:80]
    title = clean_title(title_raw)

    # `published_at` pode vir de dois lugares com tipos diferentes: `dl`
    # (mesmo processo, `Media.taken_at` já é `datetime`) ou `message` (passou
    # por JSON na fila, é string ISO) -- `isinstance` decide sem reparsear o
    # que já é datetime.
    published_at_val = dl.get("published_at_raw") or message.get("published_at")
    published_at: datetime | None = None
    if isinstance(published_at_val, datetime):
        published_at = published_at_val
    elif published_at_val:
        try:
            published_at = datetime.fromisoformat(published_at_val)
        except ValueError:
            logger.warning(
                "ig_pk=%s: published_at inválido, ignorando: %r",
                message.get("ig_pk"),
                published_at_val,
            )
    ing = deps.ingest(
        text,
        meta={
            "source_url": ig_sync.post_url(message.get("ig_pk"))
            if message.get("ig_pk")
            else message.get("url"),
            "title": title,
            "platform": "instagram",
            "doc_type": doc_type,
            "language": lang,
            "ig_pk": message.get("ig_pk"),
            "extra_tags": extra_tags,
            "raw_file_path": filepaths[0],
            # Default True preserva o comportamento atual pra toda
            # mensagem que não especificar isso (as de ig_sync_saved) --
            # só ig_import_post manda este campo explicitamente.
            "write_vault": message.get("write_vault", True),
            # Metadados de engajamento: mensagem de lote (ig_sync_saved) já
            # os resolveu na listagem; mensagem fina (ig_import_post) chega
            # vazia e `dl` (acabou de vir do download autenticado) preenche --
            # `dl` tem prioridade porque é sempre mais recente/completo
            # quando presente.
            "creator": dl.get("owner_username") or message.get("owner_username"),
            "views": dl.get("views") or message.get("views"),
            "likes": dl.get("likes") or message.get("likes"),
            "comment_count": dl.get("comment_count") or message.get("comment_count"),
            # `built` (transcrição real, via faster_whisper) tem prioridade
            # sobre `dl`/`message` (metadado do Instagram): é calculada do
            # arquivo baixado de verdade, presente mesmo quando a mídia foi
            # reaproveitada do disco sem autenticar -- o caminho onde `dl`
            # nunca tem esse campo (ver `_transcribe_video_section`).
            "duration_seconds": built.get("duration_seconds")
            or dl.get("duration_seconds")
            or message.get("duration_seconds"),
            "published_at": published_at,
            "media_kind": media_kind,
        },
    )
    if not ing.get("ok"):
        return {
            "status": "error",
            "error": ing.get("error", "ingest failed"),
            "filepaths": filepaths,
        }

    # `capa.jpg` (vídeo) é gravada fora de `filepaths` -- some aqui, só no
    # retorno, pra discard_media/_discard_media a apagarem junto, sem
    # afetar `raw_file_path`/`filepaths[0]` usados acima pro ingest.
    capa = built.get("capa")
    result_filepaths = [*filepaths, capa] if capa else filepaths
    return {
        "status": "done",
        "document_id": ing.get("document_id"),
        "kind": built["doc_type"],
        "filepath": filepaths[0],
        "filepaths": result_filepaths,
    }


def discard_media(filepaths: Sequence[str | None]) -> None:
    """Apaga cada caminho em `filepaths` (`unlink missing_ok=True`).

    Não lê nenhuma config -- quem decide SE apaga é o chamador
    (`_discard_media` pro worker em lote, `services.ig_import` pra
    importação por link quando `manter_download=False`).
    """
    for fp in filepaths:
        if not fp:
            continue
        try:
            Path(fp).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("could not delete %s: %s", fp, exc)


def _discard_media(
    res: Mapping[str, Any], message: Mapping[str, Any] | None = None
) -> None:
    """Apaga a mídia baixada, tenha a ingestão dado certo ou não.

    Sem `manter_download` na mensagem (o caso de `ig_sync_saved`), decide
    só pela env var global `IG_DELETE_AFTER_INGEST`. Com `manter_download`
    explícito (mensagens de `ig_import_post`), ele PREVALECE sobre a env
    var global -- é o toggle por chamada.
    """
    manter = (message or {}).get("manter_download")
    apagar = (not manter) if manter is not None else IG_DELETE_AFTER_INGEST
    if not apagar:
        return
    discard_media(res.get("filepaths") or [res.get("filepath")])


def _default_describe(filepath: str) -> dict[str, Any]:
    """Describe an image. Categoria não entra mais aqui -- vision só
    descreve; quem classifica é `ingest` (via systemone), à parte."""
    return llm.describe_image(filepath)


def _default_transcribe(filepath: str) -> dict[str, Any]:
    if settings.TRANSCRIBER_PROVIDER == "workers_ai":
        # Nuvem (v2): Whisper remoto, sem GPU nem gpu_lock.
        from infra.transcriber import remote  # noqa: PLC0415

        return remote.from_settings().transcribe(filepath)
    # Deliberately lazy (PLC0415): faster-whisper is a heavy, GPU-touching
    # dependency; importing it only when a video actually needs transcribing
    # keeps unit tests (which inject fakes for this callable) free of it.
    from infra.gpu_lock import GpuLockTimeout, held  # noqa: PLC0415
    from infra.transcriber import AudioTranscriber  # noqa: PLC0415

    # This machine has one 12 GB GPU, shared with minimax-video-factory's
    # ComfyUI renders (same lock file, see infra/gpu_lock/gpu_lock.py).
    # Timeout is generous: a render can legitimately run for ~20 minutes
    # (see that repo's CLAUDE.md pixel-frame budget table).
    try:
        with held(f"ig-worker transcribe {filepath}", timeout=1800):
            transcriber = AudioTranscriber(
                model_size=WHISPER_MODEL, device=WHISPER_DEVICE
            )
            try:
                return transcriber.transcribe(filepath)
            finally:
                try:
                    transcriber.free()
                except Exception:
                    logger.warning("could not release Whisper VRAM", exc_info=True)
    except GpuLockTimeout as exc:
        return {"ok": False, "error": str(exc)}


def _on_work(ch: Any, method: Any, properties: Any, body: bytes) -> None:
    """pika on_message_callback for the ig.saved work queue.

    Top-level (not nested in `run()`) because it never needs `run()`'s
    `state` -- keeping it here is also what let `run()` itself drop under
    PLR0915's statement-count ceiling.
    """
    started = time.monotonic()
    parsed = ig_queue.parse_message(body)
    if not parsed["ok"]:
        logger.warning("corrupted message -> DLQ: %s", parsed["error"])
        try:
            ig_queue.dead_letter(ch, properties, body)
        except Exception as exc:
            logger.warning("dead_letter failed: %s", exc)
        safe_ack(ch, method)
        return

    message = parsed["message"]
    if _BUDGET_ON and _budget_blocks(ch, method):
        return
    force = bool(message.get("force"))
    session = db.get_session()
    try:
        already = db.document_exists(session, ig_pk=message.get("ig_pk"))
    finally:
        session.close()
    if already and not force:
        logger.info("duplicate ig_pk=%s -> ack without processing", message["ig_pk"])
        safe_ack(ch, method)
        return

    usage.reset_quota_flag()
    budget.set_current_pk(message.get("ig_pk"))
    llm.set_burst(budget.is_burst(_queue_depth(ch), settings.LLM_BURST_QUEUE_THRESHOLD))
    res = process_message(
        message,
        deps=ProcessDeps(
            download=_default_download,
            transcribe=_default_transcribe,
            describe=_default_describe,
            read_screen=_default_read_screen,
            ingest=knowledge.ingest_text,
        ),
    )
    _discard_media(res, message)
    budget.set_current_pk(None)

    if budget.after_process_action(usage.quota_exhausted(), res["status"]) == "quota":
        # Quota da conta acabou NO MEIO: a mensagem volta inteira à fila,
        # sem contar tentativa, e o worker pausa até 00:00 UTC.
        logger.warning(
            "quota do Workers AI esgotada em ig_pk=%s -> devolvida à fila",
            message["ig_pk"],
        )
        _requeue_and_pause(ch, method, usage.seconds_until_reset(_now()))
        return

    if res["status"] == "done":
        logger.info(
            "ingested ig_pk=%s document_id=%s", message["ig_pk"], res.get("document_id")
        )
        record_progress(message, res)
    else:
        permanente = bool(res.get("permanent"))
        logger.warning(
            "processing failed ig_pk=%s: %s%s",
            message["ig_pk"],
            res.get("error"),
            " (permanente)" if permanente else "",
        )
        requeue_or_dead_letter(ch, properties, body, permanente=permanente)
    pace_after(started, message.get("ig_pk"))
    safe_ack(ch, method)


# ---------------------------------------------------------------- budget (v2)

# Ledger/budget só fazem sentido quando algo é pago no Workers AI.
_BUDGET_ON = "workers_ai" in {
    settings.LLM_PROVIDER,
    settings.VISION_PROVIDER,
    settings.TRANSCRIBER_PROVIDER,
}
# Preenchido por run(): pausa o consumo por N segundos (None nos testes).
_pause_hook: list[Any] = [None]


def _now() -> datetime:
    return datetime.now(UTC)


def _queue_depth(ch: Any) -> int | None:
    if settings.LLM_BURST_QUEUE_THRESHOLD <= 0:
        return None
    try:
        return int(
            ch.queue_declare(queue=ig_queue.QUEUE, passive=True).method.message_count
        )
    except Exception as exc:
        logger.warning("não consegui medir a fila (%s)", type(exc).__name__)
        return None


def _requeue_and_pause(ch: Any, method: Any, seconds: float) -> None:
    """Devolve a entrega à fila SEM contar tentativa e pausa o consumo."""
    try:
        ch.basic_nack(method.delivery_tag, requeue=True)
    except Exception as exc:
        logger.warning("nack falhou (%s); a entrega volta ao reconectar", exc)
    hook = _pause_hook[0]
    if hook is not None:
        hook(seconds)


def _budget_blocks(ch: Any, method: Any) -> bool:
    """True = budget do dia esgotado: devolveu à fila e pausou."""
    try:
        state = budget.today_state(_now())
    except Exception as exc:
        # Sem conseguir ler o ledger, seguir sem limite seria arriscar a
        # quota; parar tudo por um erro de leitura também não. Segue, e alto.
        logger.error("budget ilegível (%s); seguindo", type(exc).__name__)
        return False
    if not state.exhausted:
        return False
    logger.warning(
        "budget diário esgotado (%.0f/%.0f neurons); pausa de %.0fs até 00:00 UTC",
        state.spent,
        state.budget,
        state.seconds_to_reset,
    )
    _requeue_and_pause(ch, method, state.seconds_to_reset)
    return True


def _check_config_or_exit() -> None:
    errors = worker_config_errors(settings)
    if errors:
        # Só NOMES de settings, nunca valores.
        logger.error("configuração do worker incompleta: %s", ", ".join(errors))
        sys.exit(2)


class _Control:
    """Estado do consumo + comandos start/stop + pausa automática do budget."""

    def __init__(self) -> None:
        self.state: dict[str, Any] = {
            "paused": False,
            "tag": None,
            "canal": None,
            "auto_paused": False,
        }

    def resume_after_budget(self) -> None:
        # Só retoma se a pausa ainda é a automática (um "stop"/"start" manual
        # no meio cancela a retomada agendada).
        if self.state["auto_paused"]:
            self.state["auto_paused"] = False
            logger.info(
                "retomando após o reset do budget: %s",
                apply_command(self.state, "start"),
            )

    def pause_for(self, seconds: float) -> None:
        self.state["auto_paused"] = True
        apply_command(self.state, "stop")
        canal = self.state.get("canal")
        if canal is not None:
            canal.connection.call_later(
                max(seconds, 1.0) + _RESUME_MARGIN_SECONDS, self.resume_after_budget
            )

    def on_control(self, ch: Any, method: Any, properties: Any, body: bytes) -> None:
        try:
            command = json.loads(body).get("command", "")
        except ValueError, TypeError:
            command = ""
        if command in {"stop", "start"}:
            self.state["auto_paused"] = False
        logger.info("control command: %s", apply_command(self.state, command))
        safe_ack(ch, method)


# Folga depois da meia-noite UTC antes de voltar a consumir.
_RESUME_MARGIN_SECONDS = 5.0


def run() -> None:
    """Daemon main: connect, declare, consume ig.saved + control queue."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )
    _check_config_or_exit()
    if _BUDGET_ON:
        budget.install_recorder()

    control = _Control()
    _pause_hook[0] = control.pause_for
    state = control.state
    on_control = control.on_control

    def consume_once() -> None:
        """Connect and consume until the connection dies; returns on error.

        `ig_queue.connect()` fica FORA do try abaixo de propósito nenhum --
        bug real (2026-10-08): uma falha de conexão (broker ainda não
        aceitando, rede fora) subia crua até o loop externo de `run()`, que
        só captura `KeyboardInterrupt` -- o worker inteiro morria em vez de
        esperar o backoff e tentar de novo.
        """
        try:
            connection = ig_queue.connect()
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            logger.warning("could not connect to RabbitMQ: %s", exc)
            return
        try:
            channel = connection.channel()
            ig_queue.declare(channel)
            channel.basic_qos(prefetch_count=1)
            state["canal"], state["on_work"] = channel, _on_work
            state["tag"] = (
                None
                if state["paused"]
                else channel.basic_consume(  # pyright: ignore[reportUnknownMemberType] -- pika's stub for basic_consume is incomplete on some pyright/typeshed pins
                    queue=ig_queue.QUEUE, on_message_callback=_on_work
                )
            )
            channel.basic_consume(  # pyright: ignore[reportUnknownMemberType]
                queue=ig_queue.CONTROL_QUEUE, on_message_callback=on_control
            )
            logger.info(
                "ig-worker consuming %s (paused=%s)", ig_queue.QUEUE, state["paused"]
            )
            channel.start_consuming()
        except KeyboardInterrupt:
            raise
        except KeyError as exc:
            logger.error(
                "variável de ambiente ausente: %s — o worker NÃO vai se recuperar "
                "sozinho, isto não é queda de conexão. Carregue o .env antes de "
                "subir o daemon: `set -a; . ./.env; set +a`",
                exc,
            )
        except Exception as exc:
            logger.warning("consumer connection dropped: %s", exc)
        finally:
            ig_queue.close(connection)

    backoff = 1
    while True:
        try:
            consume_once()
        except KeyboardInterrupt:
            break
        time.sleep(backoff)
        backoff = min(backoff * 2, 30)
        logger.info("reconnecting in %ss...", backoff)


if __name__ == "__main__":
    run()
