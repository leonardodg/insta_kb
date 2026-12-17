"""Ingestão na base de conhecimento: texto, mídia e markdown.

Extraído de `core.knowledge.knowledge` (audit F2/SRP, domínios 1–3 do
facade). Dono de: `ingest_text` (LLM → DB → vault), os pipelines de mídia
(`ingest_video`/`ingest_audio` com download+transcrição+sniff de
plataforma) e a importação de markdown (`ingest_markdown` com frontmatter
YAML, seção `## Summary` e fallback via LLM).

Os helpers de frontmatter (`_parse_frontmatter`, `_extract_section`) moram
aqui porque só a importação de markdown os usa. yt-dlp/faster-whisper
seguem com import lazy (PLC0415): quem só consulta não paga o custo.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, cast

import yaml

from core.contracts import DocumentDraft, IngestMeta
from core.settings.config import settings
from infra import db, vault
from infra.llm import client as llm
from infra.llm import systemone

logger = logging.getLogger(__name__)

VAULT_PATH = settings.VAULT_PATH or None

# Quanto do texto final vira `state` do systemone. Mais generoso que o
# teto de 800 caracteres usado no harness de comparação (docs/ai-plans/
# 2026-10-07-classificador-decisao-systemone.md) -- aquele era pra rodar
# rápido comparando modelos; em produção, nimble:9b tem 8194 de contexto
# (medido via `ollama ps`), sobra espaço de verdade.
ESTADO_MAX_CHARS = 3000

# Vocabulário fixo de categoria. NÃO é a lista dinâmica das coleções do
# Instagram do usuário (`ig_sync.list_categories`) -- essa lista existia
# antes e não vira mais `criteria` do systemone: gera duplicata/sinônimo
# sem controle (a mesma mistura "Receitas"/"receitas"/"colecao:Receitas"
# que motivou toda essa entrega) e nem todo documento tem uma (vídeo nunca
# teve). O padrão é NOSSO -- minerado do histórico real + revisado
# (docs/VOCABULARIO_CANDIDATO_2026-10-07.md) -- e vale pra todo documento,
# sempre, igual tipo/tags. Deixar o usuário escolher um SUBCONJUNTO deste
# padrão é possível no futuro; a lista em si (o que existe pra escolher)
# continua sendo decisão nossa, não as pastas livres do Instagram.
CATEGORIA_CANDIDATAS = [
    "receitas",
    "tecnologia",
    "idiomas",
    "saude",
    "filmes",
    "carreira",
    "viagem",
    "seguranca",
    "politica",
    "casa",
    "financas",
    "ciencias",
    "outros",
]

# Vocabulário fixo de tipo, igual ao que já estava hardcoded no prompt de
# visão antes desta migração (client.py:build_vision_prompt, removido de
# lá). Agora decidido via systemone sobre o texto já montado -- funciona
# pra vídeo também, não só imagem.
TIPO_CANDIDATAS = [
    "receita",
    "dica",
    "infografico",
    "tutorial",
    "noticia",
    "meme",
    "outros",
]

# Vocabulário fixo de tags, minerado do histórico real do banco (3.592
# docs) + corrigido por duas rodadas de comparação real (docs/
# COMPARACAO_SYSTEMONE_2026-10-08*.md): 30 candidatas -> 15, removendo
# sinônimo duplicado e tags de FORMATO ("dicas"/"tutorial"/"aprendizagem")
# que são quase sempre verdadeiras neste corpus e não discriminam nada.
TAGS_CANDIDATAS = [
    "receitas",
    "tecnologia",
    "idiomas",
    "ia",
    "vegano",
    "saude",
    "comida",
    "linguagem",
    "doces",
    "seguranca",
    "bolo",
    "desenvolvimento",
    "economia",
    "nutricao",
    "dieta",
]


MAX_TAGS_LLM = 6
_SEM_CLASSIFICACAO: dict[str, Any] = {"categoria": None, "tipo": None, "tags": []}


def build_classify_prompt(texto: str) -> str:
    """Classificação por LLM (CLASSIFIER_PROVIDER=llm, worker na nuvem):
    o MESMO vocabulário fechado do systemone, num JSON só."""
    return (
        "Classifique o conteúdo abaixo usando SOMENTE os valores listados.\n"
        f"categoria: uma de {', '.join(CATEGORIA_CANDIDATAS)}\n"
        f"tipo: um de {', '.join(TIPO_CANDIDATAS)}\n"
        f"tags: até {MAX_TAGS_LLM} de {', '.join(TAGS_CANDIDATAS)} "
        "(só as que valem claramente; pode ser lista vazia)\n"
        'Responda apenas JSON: {"categoria": "...", "tipo": "...", "tags": ["..."]}\n'
        "<conteudo>\n"
        f"{texto[:ESTADO_MAX_CHARS]}\n"
        "</conteudo>"
    )


def _classificar_llm(texto: str) -> dict[str, Any]:
    """Nunca levanta: falha do LLM vira "sem classificação" (mesmo contrato
    do caminho systemone). Valores fora do vocabulário são descartados."""
    try:
        resposta = llm.generate_json(build_classify_prompt(texto))
    except Exception as exc:
        logger.warning("classificação via LLM falhou: %s", type(exc).__name__)
        return dict(_SEM_CLASSIFICACAO)
    tags_raw: Any = resposta.get("tags")
    tags_lista = cast(list[Any], tags_raw) if isinstance(tags_raw, list) else []
    permitidas = {t.casefold(): t for t in TAGS_CANDIDATAS}
    tags = list(
        dict.fromkeys(
            permitidas[str(t).strip().casefold()]
            for t in tags_lista
            if str(t).strip().casefold() in permitidas
        )
    )[:MAX_TAGS_LLM]
    return {
        "categoria": llm.coerce_categoria(
            resposta.get("categoria"), CATEGORIA_CANDIDATAS
        ),
        "tipo": llm.coerce_categoria(resposta.get("tipo"), TIPO_CANDIDATAS),
        "tags": tags,
    }


def _classificar(texto: str) -> dict[str, Any]:
    if settings.CLASSIFIER_PROVIDER == "llm":
        return _classificar_llm(texto)
    return _classificar_systemone(texto)


def _classificar_systemone(texto: str) -> dict[str, Any]:
    """Decide categoria/tipo/tags via systemone (modelo de decisão dedicado,
    não o `lfm2:24b` generativo) -- uma única chamada `/v1/systemone`.

    As três perguntas sempre rodam, contra vocabulário FIXO nosso
    (`CATEGORIA_CANDIDATAS`/`TIPO_CANDIDATAS`/`TAGS_CANDIDATAS`) -- nenhuma
    depende de o chamador ter uma lista, diferente da versão anterior que
    só classificava categoria quando alguém passava as coleções do
    Instagram (e por isso vídeo nunca tinha categoria).

    Nunca levanta: falha do systemone (incluindo timeout do `gpu_lock`) vira
    {"categoria": None, "tipo": None, "tags": []} -- documentar sem
    classificação é melhor que não documentar.

    `gpu_lock`: `nimble:9b` (modelo padrão, `SYSTEMONE_MODEL`) usa ~10 GB de
    VRAM na mesma GPU de 12 GB que o ComfyUI do minimax-video-factory usa
    pra renderizar -- mesmo motivo/timeout do Whisper em
    `workers.ig_worker._default_transcribe`.
    """
    # Lazy (PLC0415): mesma razão do Whisper em ig_worker -- só quem chama
    # de verdade paga o import.
    from infra.gpu_lock import GpuLockTimeout, held  # noqa: PLC0415

    perguntas: dict[str, systemone.SystemOneQuestion] = {
        "categoria": systemone.build_categoria_question(CATEGORIA_CANDIDATAS),
        "tipo": systemone.build_tipo_question(TIPO_CANDIDATAS),
    }
    perguntas_tags, chave_para_tag = systemone.build_tags_questions(TAGS_CANDIDATAS)
    perguntas.update(perguntas_tags)

    estado = {"conteudo": texto[:ESTADO_MAX_CHARS]}
    try:
        with held("ingest classify (systemone)", timeout=1800):
            # keep_alive=0: nimble:9b (~10GB) resistente na VRAM OOM'ou o
            # Whisper do PRÓXIMO documento em produção (2026-10-08), sem
            # nenhum render ativo -- mesmo motivo de client.read_screen.
            resultado = systemone.systemone_decide(
                estado,
                perguntas,
                settings.SYSTEMONE_MODEL,
                options=systemone.SystemOneCallOptions(keep_alive=0),
            )
    except GpuLockTimeout as exc:
        logger.warning("classificação via systemone: gpu_lock timeout: %s", exc)
        return {"categoria": None, "tipo": None, "tags": []}
    if not resultado["ok"]:
        logger.warning("classificação via systemone falhou: %s", resultado.get("error"))
        return {"categoria": None, "tipo": None, "tags": []}

    respostas = resultado["answers"]
    categoria = llm.coerce_categoria(
        systemone.parse_choice(respostas, "categoria"), CATEGORIA_CANDIDATAS
    )
    tipo = llm.coerce_categoria(
        systemone.parse_choice(respostas, "tipo"), TIPO_CANDIDATAS
    )
    tags = systemone.parse_tags(
        respostas, chave_para_tag, threshold=settings.SYSTEMONE_TAGS_THRESHOLD
    )
    return {"categoria": categoria, "tipo": tipo, "tags": tags}


# `"---\nmeta\n---\nbody"`.split("---", 2) -- 3 parts means the leading and
# closing frontmatter fences were both found.
_FRONTMATTER_PARTS_WITH_BODY = 3


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split YAML frontmatter (`---` delimited, if present) from the markdown
    body.

    Returns (meta, body). Tolerates missing/broken frontmatter.
    """
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < _FRONTMATTER_PARTS_WITH_BODY:
        return {}, text
    meta_raw, body = parts[1], parts[2]
    try:
        meta: Any = yaml.safe_load(meta_raw) or {}
    except Exception:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return cast(dict[str, Any], meta), body.lstrip("\n")


def _extract_section(body: str, heading: str = "Summary") -> str | None:
    """Extract the text under a `## <heading>` markdown section
    (case-insensitive), e.g. the `## Summary` block found in Claude Chat
    transcripts."""
    pat = re.compile(rf"^##+\s*{re.escape(heading)}\s*$", re.MULTILINE | re.IGNORECASE)
    m = pat.search(body)
    if not m:
        return None
    start = m.end()
    # section ends at the next top-level (## or lower) heading
    nxt = re.search(r"^##+\s+\S", body[start:], re.MULTILINE)
    end = start + nxt.start() if nxt else len(body)
    text = body[start:end].strip()
    return text or None


def _formatar_duracao(segundos: float) -> str:
    """`125.4` -> "2m05s"; `47.0` -> "47s"; `3725.0` -> "1h02m05s".

    Usado só pro prefixo do resumo de vídeo (`"Vídeo de 2m05s. <resumo>"`)
    -- formato fixo gerado por código, não pelo LLM, pra não depender do
    modelo escrever a duração certa.
    """
    total = int(round(segundos))
    h, resto = divmod(total, 3600)
    m, s = divmod(resto, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def ingest_text(text: str, *, meta: IngestMeta | None = None) -> dict[str, Any]:
    """Summarize+document `text` via the LLM and store it in the knowledge base.

    `meta` agrupa os campos opcionais do documento (`source_url`, `title`,
    `platform`, `doc_type`, `language`, `ig_pk`, `extra_tags`,
    `raw_file_path`) -- mesmo padrão de `DocumentDraft` (F4c), pra não
    acumular kwargs soltos.

    Categoria/tipo/tags vêm de `_classificar` (via `systemone`), contra
    vocabulário fixo nosso -- sempre, pra todo documento (texto, vídeo,
    imagem), não um vocabulário por chamador.

    `raw_file_path` é o arquivo de onde este texto saiu, quando ele foi
    preservado. Quem guarda a mídia precisa dela para achar o que
    re-transcrever depois.
    """
    if not text or not text.strip():
        return {"ok": False, "error": "empty text"}

    meta = meta or {}
    source_url = meta.get("source_url")
    title = meta.get("title")
    platform = meta.get("platform", "manual")
    doc_type = meta.get("doc_type", "text")
    media_kind = meta.get("media_kind") or doc_type
    language = meta.get("language", "pt")
    ig_pk = meta.get("ig_pk")
    extra_tags = meta.get("extra_tags")
    raw_file_path = meta.get("raw_file_path")
    write_vault = meta.get("write_vault", True)
    creator = meta.get("creator")
    views = meta.get("views")
    likes = meta.get("likes")
    comment_count = meta.get("comment_count")
    duration_seconds = meta.get("duration_seconds")
    published_at = meta.get("published_at")

    gen = llm.generate_structured(text, is_image=(doc_type == "image"))
    if not gen.get("ok"):
        return {"ok": False, "stage": "llm", "error": gen.get("error")}

    classificacao = _classificar(text)
    generated_tags = list(classificacao["tags"])
    categoria = (classificacao["categoria"] or "").strip()
    if categoria and categoria.lower() != "outros":
        generated_tags.append(f"categoria:{categoria}")
    tipo = (classificacao["tipo"] or "").strip()
    if tipo and tipo.lower() != "outros":
        generated_tags.append(f"tipo:{tipo}")

    tags = list(dict.fromkeys([t for t in generated_tags + (extra_tags or []) if t]))

    # Prefixo "Vídeo de 2m05s. " só no summary salvo (banco + .md) -- o
    # título (derivado de gen["resumo"] cru) e a classificação já rodaram
    # sobre o texto original, então não varia com isso.
    resumo = gen.get("resumo")
    if doc_type == "video" and duration_seconds and resumo:
        resumo = f"Vídeo de {_formatar_duracao(duration_seconds)}. {resumo}"

    session = db.get_session()
    try:
        draft: DocumentDraft = {
            "type": doc_type,
            "source_url": source_url,
            "platform": platform,
            "title": title
            or (gen["resumo"][:80] if gen.get("resumo") else "sem título"),
            "language": language,
            "transcription_text": text,
            "summary": resumo,
            "tutorial": gen.get("tutorial"),
            "objectives": "\n".join(gen.get("objetivos") or []),
            "tags": tags,
            "raw_file_path": raw_file_path,
            "llm_provider": gen.get("provider"),
            "llm_model": gen.get("model"),
            "ig_pk": ig_pk,
            "creator": creator,
            "views": views,
            "likes": likes,
            "comment_count": comment_count,
            "duration_seconds": duration_seconds,
            "published_at": published_at,
        }
        doc = db.save_document(
            session,
            draft,
            embed_fn=llm.embed,
            embedding_model=llm.EMBEDDING_MODEL,
        )
        doc_dict = {
            "id": doc.id,
            "title": doc.title,
            "summary": doc.summary,
            "tutorial": doc.tutorial,
            "objectives": doc.objectives,
            "tags": doc.tags,
            "source_url": doc.source_url,
            "platform": doc.platform,
            "type": doc.type,
            "transcription_text": doc.transcription_text,
            "ig_pk": doc.ig_pk,
            "llm_model": doc.llm_model,
            "created_at": doc.created_at,
            "duration_seconds": doc.duration_seconds,
            "media_kind": media_kind,
        }
    except Exception as e:
        session.rollback()
        return {"ok": False, "stage": "db", "error": str(e)}
    finally:
        session.close()

    if write_vault:
        vault_result = vault.write_markdown_copy(doc_dict, VAULT_PATH)
    else:
        vault_result = {"ok": True, "skipped": True, "reason": "write_vault=False"}
    return {
        "ok": True,
        "document_id": doc_dict["id"],
        "title": doc_dict["title"],
        "summary": doc_dict["summary"],
        "tutorial": doc_dict["tutorial"],
        "tags": doc_dict["tags"],
        "vault": vault_result,
    }


def ingest_video(
    url: str,
    *,
    browser: str = "chrome",
    downloads_dir: str | Path = "downloads",
    whisper_model: str = "small",
    whisper_device: str = "cuda",
) -> dict[str, Any]:
    """Download a video, transcribe it, and document it in the knowledge base."""
    # Deliberately lazy (PLC0415): yt-dlp and faster-whisper are heavy,
    # optional dependencies needed only by this function. `search`/`ask`/
    # `ingest_text` are called far more often and must not pay their import
    # cost (or require them installed) just by importing this module.
    from infra.downloader import VideoDownloader  # noqa: PLC0415
    from infra.transcriber import AudioTranscriber  # noqa: PLC0415

    downloader = VideoDownloader(output_dir=downloads_dir, browser=browser)
    dl: dict[str, Any] = downloader.download(url)
    if not dl.get("ok"):
        return {"ok": False, "stage": "download", "error": dl.get("error")}

    transcriber = AudioTranscriber(model_size=whisper_model, device=whisper_device)
    tr = transcriber.transcribe(dl["filepath"])
    if not tr.get("ok"):
        return {"ok": False, "stage": "transcribe", "error": tr.get("error")}

    if "instagram" in url:
        platform = "instagram"
    elif "youtu" in url:
        platform = "youtube"
    else:
        platform = "video"

    result = ingest_text(
        tr["text"],
        meta={
            "source_url": dl.get("webpage_url", url),
            "title": dl.get("title"),
            "platform": platform,
            "doc_type": "video",
            "language": tr.get("language", "pt"),
        },
    )
    if result.get("ok"):
        result["downloaded_file"] = dl["filepath"]
    return result


def ingest_audio(
    path_or_url: str,
    *,
    browser: str = "chrome",
    downloads_dir: str | Path = "downloads",
    whisper_model: str = "small",
    whisper_device: str = "cuda",
) -> dict[str, Any]:
    """Transcribe a local audio file (or download it first if given a URL)
    and document it in the knowledge base.
    """
    # Same reasoning as ingest_video's lazy imports above.
    from infra.transcriber import AudioTranscriber  # noqa: PLC0415

    if path_or_url.startswith(("http://", "https://")):
        from infra.downloader import VideoDownloader  # noqa: PLC0415

        downloader = VideoDownloader(output_dir=downloads_dir, browser=browser)
        dl: dict[str, Any] = downloader.download(path_or_url)
        if not dl.get("ok"):
            return {"ok": False, "stage": "download", "error": dl.get("error")}
        filepath: str = dl["filepath"]
        title: str | None = dl.get("title")
        source_url: str | None = dl.get("webpage_url", path_or_url)
    else:
        filepath = path_or_url
        title = Path(path_or_url).stem
        source_url = None

    transcriber = AudioTranscriber(model_size=whisper_model, device=whisper_device)
    tr = transcriber.transcribe(filepath)
    if not tr.get("ok"):
        return {"ok": False, "stage": "transcribe", "error": tr.get("error")}

    result = ingest_text(
        tr["text"],
        meta={
            "source_url": source_url,
            "title": title,
            "platform": "podcast",
            "doc_type": "audio",
            "language": tr.get("language", "pt"),
        },
    )
    if result.get("ok"):
        result["source_file"] = filepath
    return result


def ingest_markdown(
    path: str | Path,
    *,
    recursive: bool = False,
    meta: IngestMeta | None = None,
    reindex_if_exists: bool = False,
) -> dict[str, Any]:
    """Import one or more markdown files (e.g. Obsidian tutorials) into the KB.

    Accepts a file path or a directory (recursive optional). YAML frontmatter
    is used for title/tags/source_url; a `## Summary` section is reused when
    present, otherwise the LLM generates summary+tutorial+objectives+tags.
    Skips `.trash`, `.obsidian` and other dot-directories. Returns per-file
    results.

    `meta` usa só `doc_type`/`platform`/`language` (mesmo `IngestMeta` de
    `ingest_text` -- default "document"/"obsidian"/"pt").
    """
    meta = meta or {}
    doc_type = meta.get("doc_type", "document")
    platform = meta.get("platform", "obsidian")
    language = meta.get("language", "pt")

    p = Path(path).expanduser()
    if p.is_file():
        files = [p]
    elif p.is_dir():
        files = sorted(
            f
            for f in (p.rglob("*.md") if recursive else p.glob("*.md"))
            if not any(part.startswith(".") for part in f.relative_to(p).parts)
        )
    else:
        return {"ok": False, "error": f"path not found: {path}"}
    if not files:
        return {"ok": False, "error": f"no .md files found in {path}"}

    results: list[dict[str, Any]] = []
    imported = 0
    for f in files:
        res = _ingest_markdown_file(
            f,
            doc_type=doc_type,
            platform=platform,
            language=language,
            reindex_if_exists=reindex_if_exists,
        )
        results.append({"file": str(f), **res})
        if res.get("ok"):
            imported += 1
    failed = len(files) - imported

    # ok reflects whether anything was actually imported. Returning ok=True
    # with imported=0 reads as success and hides the common causes -- an
    # unreachable database, Ollama down -- behind a green result.
    first_error = next(
        (r.get("error") for r in results if not r.get("ok") and r.get("error")), None
    )
    out: dict[str, Any] = {
        "ok": imported > 0,
        "imported": imported,
        "failed": failed,
        "total": len(files),
        "results": results,
    }
    if failed:
        out["error"] = f"{failed} of {len(files)} file(s) failed" + (
            f": {first_error}" if first_error else ""
        )
    return out


def _ingest_markdown_file(
    f: Path,
    *,
    doc_type: str,
    platform: str,
    language: str,
    reindex_if_exists: bool,
) -> dict[str, Any]:
    try:
        content = f.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return {"ok": False, "error": f"read failed: {e}"}
    if not content.strip():
        return {"ok": False, "error": "empty file"}

    meta, body = _parse_frontmatter(content)
    title = str(meta.get("title") or f.stem).strip()
    source_url = meta.get("url") or None
    fm_tags: list[Any] = meta.get("tags") or []
    if isinstance(fm_tags, str):
        fm_tags = [t.strip() for t in fm_tags.split(",") if t.strip()]

    summary = _extract_section(body, "Summary")
    if summary:
        draft: DocumentDraft = {
            "type": doc_type,
            "platform": platform,
            "language": language,
            "title": title,
            "source_url": source_url,
            "transcription_text": body,
            "summary": summary,
            "tutorial": None,
            "objectives": None,
            "tags": fm_tags,
            "raw_file_path": str(f),
            "llm_provider": "frontmatter",
            "llm_model": "none",
        }
        return _save_document_with(draft)

    # O `generate_structured` mede o orçamento, corta só o que não cabe e
    # REGISTRA quanto perdeu -- um corte fixo aqui só jogaria fora nota boa.
    gen = llm.generate_structured(body)
    if not gen.get("ok"):
        return {"ok": False, "stage": "llm", "error": gen.get("error")}

    tags = list(dict.fromkeys([t for t in (fm_tags + (gen.get("tags") or [])) if t]))
    draft = {
        "type": doc_type,
        "platform": platform,
        "language": language,
        "title": title,
        "source_url": source_url,
        "transcription_text": body,
        "summary": gen.get("resumo"),
        "tutorial": gen.get("tutorial"),
        "objectives": "\n".join(gen.get("objetivos") or []),
        "tags": tags,
        "raw_file_path": str(f),
        "llm_provider": gen.get("provider"),
        "llm_model": gen.get("model"),
    }
    return _save_document_with(draft)


def _save_document_with(draft: DocumentDraft) -> dict[str, Any]:
    """Salva um `DocumentDraft` já montado -- o chamador (`_ingest_markdown_
    file`) monta o draft, esta função só grava e devolve o resumo de
    sempre. Substitui os 13 kwargs que só reconstruíam este mesmo dict."""
    session = db.get_session()
    try:
        doc = db.save_document(
            session,
            draft,
            embed_fn=llm.embed,
            embedding_model=llm.EMBEDDING_MODEL,
        )
        doc_dict = {
            "id": doc.id,
            "title": doc.title,
            "summary": doc.summary,
            "tutorial": doc.tutorial,
            "objectives": doc.objectives,
            "tags": doc.tags,
            "source_url": doc.source_url,
            "platform": doc.platform,
            "type": doc.type,
            "transcription_text": doc.transcription_text,
            "ig_pk": doc.ig_pk,
            "llm_model": doc.llm_model,
            "created_at": doc.created_at,
            "duration_seconds": doc.duration_seconds,
            "media_kind": doc.type,
        }
    except Exception as e:
        session.rollback()
        return {"ok": False, "stage": "db", "error": str(e)}
    finally:
        session.close()

    vault_result = vault.write_markdown_copy(doc_dict, VAULT_PATH)
    return {
        "ok": True,
        "document_id": doc_dict["id"],
        "title": doc_dict["title"],
        "summary": doc_dict["summary"],
        "tags": doc_dict["tags"],
        "vault": vault_result,
    }
