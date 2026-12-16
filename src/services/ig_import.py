"""Import de um post do Instagram a partir de um link -- assíncrono, via a
mesma fila `ig.saved` que `ig_sync_saved` já usa, com prioridade alta.

**Nunca fala com o Instagram, autenticado ou não.** Resolve o `ig_pk`
localmente (decodificação pura do shortcode, zero rede), checa idempotência
(só consulta o Postgres) e publica uma mensagem "fina" na fila com
`priority=ig_queue.IMPORT_PRIORITY` -- o `ig-worker` já existente é quem
autentica (uma sessão, com `IG_WORKER_MIN_INTERVAL` entre posts) e
baixa/transcreve/classifica/grava, do mesmo jeito que já faz pra
`ig_sync_saved`.

Antes desta versão, `import_post` chamava `ig_sync.make_client()` +
`media_info` ANTES de publicar -- cada chamada autenticava uma sessão nova
no Instagram, sem nenhum pacing entre chamadas sucessivas (ao contrário do
worker, que autentica uma vez só). Chamar esta tool várias vezes em sequência
furava a disciplina de rate-limit que o worker respeita. Ver
`docs/superpowers/specs/2026-10-08-ig-import-sem-auth-design.md`.

`status()` existe porque o processamento roda fora do processo que chamou
`import_post` -- sem ela não haveria como saber se/quando terminou.
"""

from __future__ import annotations

from typing import Any, cast

from core.contracts import ErrResult, ImportPostOk, ImportStatusOk
from core.settings.config import settings
from infra import db
from infra.queue import queue as ig_queue
from infra.vault import vault

# Placeholder de `media_type` -- nunca lido em lugar algum do pipeline
# (`classify_file()` decide pela extensão do arquivo baixado, não por este
# campo). Existe só pra passar a validação de schema (REQUIRED_KEYS).
_MEDIA_TYPE_PLACEHOLDER = "unknown"


def _resolve_message(url: str) -> dict[str, Any]:
    """Resolve o `ig_pk` do link SEM autenticar: `Client().media_pk_from_url`
    do instagrapi é puro e local pra links normais (`/p/...`, `/reels/...`)
    -- decodifica o shortcode via `InstagramIdCodec.decode`, sem chamada de
    rede. Só pra links `/share/p/...` ele faz uma requisição, mas usa
    `self.public` (sessão HTTP pública do instagrapi, sem login).

    Devolve o dict de mensagem "fina" (`ig_pk`/`media_type`/`url`/.../
    `status`, metadados reais como `None`) em caso de sucesso, ou
    `{"error": ...}` em caso de falha -- sem `"ok"`, mesmo contrato de
    antes: checar `"error" in resultado` basta para distinguir.
    """
    # Lazy on purpose (PLC0415): instagrapi só é importado quando esta
    # função é chamada de verdade -- mantém os testes puros livres dele.
    from instagrapi import Client  # noqa: PLC0415

    try:
        client: Any = Client()
        pk = str(client.media_pk_from_url(url))
    except Exception as exc:
        return {"error": f"não foi possível resolver o link: {exc}"}
    if not pk:
        return {"error": "post sem os campos mínimos (pk/media_type)"}
    return {
        "ig_pk": pk,
        "media_type": _MEDIA_TYPE_PLACEHOLDER,
        "url": url,
        "title": None,
        "caption": None,
        "owner_username": None,
        "collection_name": None,
        "status": "queued",
    }


def import_post(
    url: str,
    *,
    forcar: bool = False,
    gerar_markdown: bool = True,
    manter_download: bool = True,
) -> ImportPostOk | ErrResult:
    """Publica o post na fila `ig.saved` com prioridade alta.

    Idempotente por padrão -- se já existe um documento com esse `ig_pk`,
    devolve os dados dele sem publicar nada (nem tocar o Instagram de
    novo). `forcar=True` publica mesmo já existindo, pulando essa checagem.
    `gerar_markdown`/`manter_download` viajam na mensagem (`write_vault`/
    `manter_download`) até o worker, que os aplica por mensagem.
    """
    base = _resolve_message(url)
    if "error" in base:
        return cast(ErrResult, {"ok": False, "error": base["error"]})
    pk = base["ig_pk"]

    try:
        if not forcar:
            session = db.get_session()
            try:
                existing = db.get_document_by_ig_pk(session, pk)
            finally:
                session.close()
            if existing is not None:
                return {
                    "ok": True,
                    "queued": False,
                    "reused": True,
                    "ig_pk": pk,
                    "document_id": existing.id,
                    "title": existing.title,
                    "tags": existing.tags,
                    "source_url": existing.source_url,
                }

        message = {
            **base,
            "force": forcar,
            "write_vault": gerar_markdown,
            "manter_download": manter_download,
        }
        conn = ig_queue.connect()
        try:
            channel = conn.channel()
            ig_queue.declare(channel)
            ig_queue.publish(channel, message, priority=ig_queue.IMPORT_PRIORITY)
        finally:
            ig_queue.close(conn)
    except Exception as exc:
        return {"ok": False, "error": f"import_post failed: {exc}"}
    return {"ok": True, "queued": True, "reused": False, "ig_pk": pk}


def status(ig_pk: str) -> ImportStatusOk | ErrResult:
    """`done` (com `document_id`/`title`/`tags`/`md_path`) se já processado,
    `pending` senão -- não distingue "na fila" de "processando" de "na DLQ"
    (ver limitação documentada no plano/spec desta feature).

    `md_path` só aparece se o arquivo existir de verdade no disco --
    recalculado (não lido de coluna nova) via `vault.markdown_path`, com o
    mesmo `title`/`created_at` que `write_markdown_copy` usou pra escrevê-lo
    na hora da ingestão."""
    try:
        session = db.get_session()
        try:
            doc = db.get_document_by_ig_pk(session, ig_pk)
        finally:
            session.close()
    except Exception as exc:
        return {"ok": False, "error": f"ig_import_status failed: {exc}"}
    if doc is not None:
        result: ImportStatusOk = {
            "ok": True,
            "ig_pk": ig_pk,
            "status": "done",
            "document_id": doc.id,
            "title": doc.title,
            "tags": doc.tags,
        }
        if settings.VAULT_PATH:
            expected = vault.markdown_path(
                settings.VAULT_PATH,
                title=doc.title,
                created_at=doc.created_at,
                document_id=doc.id,
            )
            if expected.is_file():
                result["md_path"] = str(expected)
        return result
    return {"ok": True, "ig_pk": ig_pk, "status": "pending"}
