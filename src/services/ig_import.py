"""Import de um post do Instagram a partir de um link -- assíncrono, via a
mesma fila `ig.saved` que `ig_sync_saved` já usa, com prioridade alta.

Não processa nada aqui: resolve o `ig_pk` + metadados via instagrapi, checa
idempotência (devolve o documento já existente sem publicar nada), e publica
na fila com `priority=ig_queue.IMPORT_PRIORITY` -- o `ig-worker` já existente
é quem baixa/transcreve/classifica/grava, do mesmo jeito que já faz pra
`ig_sync_saved`, sem disputar GPU com uma chamada síncrona.

`status()` existe porque o processamento roda fora do processo que chamou
`import_post` -- sem ela não haveria como saber se/quando terminou.
"""

from __future__ import annotations

from typing import Any, cast

from core.contracts import ErrResult, ImportPostOk, ImportStatusOk
from infra import db
from infra.instagram import ig_sync
from infra.queue import queue as ig_queue


def _resolve_message(url: str) -> dict[str, Any]:
    """`client.media_pk_from_url` + `client.media_info` -- uma chamada
    autenticada pra ter media_type/caption/owner reais, reaproveitando
    `ig_sync.to_messages` (mesmo mapeamento usado pela varredura em lote).

    Devolve o dict de mensagem (chaves `ig_pk`/`media_type`/`url`/.../
    `status`) em caso de sucesso, ou `{"error": ...}` em caso de falha --
    sem `"ok"`, porque o mapeamento de `to_messages` nunca produz essa
    chave, então checar `"error" in resultado` basta para distinguir.
    """
    try:
        client = ig_sync.make_client()
        pk = str(client.media_pk_from_url(url))
        info = client.media_info(pk)
    except Exception as exc:
        return {"error": f"não foi possível resolver o link: {exc}"}
    msgs = ig_sync.to_messages([{"media": info, "collection_name": None}])
    if not msgs:
        return {"error": "post sem os campos mínimos (pk/media_type)"}
    return msgs[0]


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
    """`done` (com `document_id`/`title`/`tags`) se já processado, `pending`
    senão -- não distingue "na fila" de "processando" de "na DLQ" (ver
    limitação documentada no plano/spec desta feature)."""
    try:
        session = db.get_session()
        try:
            doc = db.get_document_by_ig_pk(session, ig_pk)
        finally:
            session.close()
    except Exception as exc:
        return {"ok": False, "error": f"ig_import_status failed: {exc}"}
    if doc is not None:
        return {
            "ok": True,
            "ig_pk": ig_pk,
            "status": "done",
            "document_id": doc.id,
            "title": doc.title,
            "tags": doc.tags,
        }
    return {"ok": True, "ig_pk": ig_pk, "status": "pending"}
