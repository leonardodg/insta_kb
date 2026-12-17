"""RabbitMQ abstraction for the Instagram saved-posts sync.

Migrated from minimax-video-factory's `minimax_mcp/ig_queue.py`. Declares the
durable work queue (ig.saved) with a dead-letter queue (ig.saved.dead),
publishes messages, parses+validates them, and implements the attempts/DLQ
retry policy. No business logic here — unit-tested with a fake channel.

Config reads (RABBITMQ_URL, RABBITMQ_QUEUE, IG_MAX_ATTEMPTS,
RABBITMQ_BLOCKED_TIMEOUT) now come from `core.settings.config.settings`
instead of `os.environ` directly.

NOTE: `settings.RABBITMQ_URL`'s *default* (when no env var is set) is a
pre-existing bug in `core/settings/config.py` -- it is a literal
unformatted template string ("{RABBITMQ_SCHEMA}://..."), not interpolated.
This module reproduces that behaviour unchanged (out of this migration's
scope); in practice the repo's `.env`/`.env-example` always set
RABBITMQ_URL explicitly, so the broken default is never hit today. See the
migration report for the flag.
"""

from __future__ import annotations

import json
import logging
from typing import Any, cast

import pika

from core.contracts import QueueStatusOk
from core.settings.config import settings

logger = logging.getLogger(__name__)

RABBITMQ_URL = settings.RABBITMQ_URL
QUEUE = settings.RABBITMQ_QUEUE
DLQ = f"{QUEUE}.dead"
# Durável: o RabbitMQ 4 recusa fila transitória não exclusiva
# (`transient_nonexcl_queues`). Nome novo porque `ig.worker.command` já existe
# como transitória em brokers em uso (redeclarar daria PRECONDITION_FAILED).
CONTROL_QUEUE = "ig.worker.control"
MAX_ATTEMPTS = settings.IG_MAX_ATTEMPTS

# Teto de níveis de prioridade do RabbitMQ pra esta fila -- a documentação do
# RabbitMQ recomenda manter baixo (poucas filas internas por nível), não usar
# a faixa completa (até 255). IMPORT_PRIORITY é o nível usado só por
# `services.ig_import.import_post` pra furar a fila; publicações normais
# (`ig_sync_saved`) ficam no default 0.
#
# Subiu de 10 para 20 em 2026-10-10: com IMPORT_PRIORITY == MAX_PRIORITY, uma
# chamada "ao vivo" de import_post só furava publicações em 0 -- mas depois
# de várias chamadas de import_post ao longo do tempo (cada uma prioridade
# 10, sem nenhuma acima), a fila acumulou ~283 mensagens TODAS em 10, e
# dentro do mesmo nível a ordem é FIFO: uma chamada nova ficava atrás de
# todo o backlog antigo, não "furando" nada -- o próprio comportamento que
# ig_import_post promete evitar. Com o teto maior, cada chamada nova de
# import_post sai acima de qualquer coisa já publicada nos níveis antigos
# (até 10), furando o backlog de verdade. Mudar MAX_PRIORITY exige recriar a
# fila (x-max-priority é imutável em fila existente) -- ver
# docs/HANDOFF.md, migração de 2026-10-10 (dreno + republish do conteúdo).
MAX_PRIORITY = 20
IMPORT_PRIORITY = 20

REQUIRED_KEYS = {
    "ig_pk",
    "media_type",
    "url",
    "title",
    "owner_username",
    "collection_name",
    "status",
}


# Sem heartbeat. NAO e negligencia -- e o unico valor que funciona aqui.
#
# O pika negocia ~60 s por padrao, e uma BlockingConnection so responde ao
# heartbeat quando o processo devolve o controle ao seu laco de eventos. Este
# projeto e feito de trabalho bloqueante mais longo que isso:
#
#   enumerar uma colecao grande do Instagram   392 s (medido 2026-08-12)
#   transcrever um video de 75 s com Whisper   ~120 s
#   uma leitura de tela no modelo de visao     ~135 s
#
# O resultado media era o broker derrubar a conexao no meio do trabalho:
#
#   - a sincronizacao morria com `StreamLostError: Transport indicated EOF`
#     aos 392 s, depois de publicar 79 de ~3600 posts
#   - o ig-worker ficava `Up`, transcrevendo, com ZERO conexoes AMQP: a fila
#     acumulava 79 mensagens com 0 consumidores, e o ack no fim do processamento
#     falhava, devolvendo a mensagem para a fila
#
# Isso era anterior aos consertos do RABBITMQ_URL e da publicacao incremental,
# e por baixo deles: mesmo com tudo certo, a conexao caia sozinha.
#
# A alternativa seria chamar `process_data_events()` periodicamente durante o
# trabalho, o que exigiria enfiar o laco do pika dentro do Whisper e do Ollama.
# heartbeat=0 e o que a propria documentacao do RabbitMQ recomenda para
# consumidores de tarefa longa. A queda de conexao morta passa a ser detectada
# pelo TCP keepalive, mais lento e suficiente: o worker ja reconecta sozinho.
#
# O valor pode ser sobrescrito pela URL (`?heartbeat=30`), para quem quiser.
HEARTBEAT_PADRAO = 0
BLOCKED_TIMEOUT = settings.RABBITMQ_BLOCKED_TIMEOUT


def connect() -> pika.BlockingConnection:
    params = pika.URLParameters(RABBITMQ_URL)
    if params.heartbeat is None:
        params.heartbeat = HEARTBEAT_PADRAO
    # Sem isto, um broker sob pressao de memoria (connection.blocked) deixa o
    # publisher pendurado para sempre em vez de levantar.
    if params.blocked_connection_timeout is None:
        params.blocked_connection_timeout = BLOCKED_TIMEOUT
    return pika.BlockingConnection(params)


def close(connection: pika.BlockingConnection | None) -> None:
    if connection is not None:
        try:
            connection.close()
        except Exception as exc:
            # Closing a connection the broker already dropped raises, and there
            # is nothing left to do about it -- but swallowing it silently hid
            # exactly the transport drops the worker was reconnecting around.
            logger.debug("ignoring error while closing connection: %s", exc)


def declare(channel: Any) -> None:
    """Declare work queue (durable, dead-letters to DLQ), DLQ, control queue."""
    channel.queue_declare(
        queue=QUEUE,
        durable=True,
        arguments={
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": DLQ,
            "x-max-priority": MAX_PRIORITY,
        },
    )
    channel.queue_declare(queue=DLQ, durable=True)
    channel.queue_declare(queue=CONTROL_QUEUE, durable=True)


def publish(channel: Any, message: dict[str, Any], *, priority: int = 0) -> None:
    """Publish a durable message to ig.saved with attempts=0.

    `priority` (0-`MAX_PRIORITY`) só importa pra fila entregar fora de ordem
    -- publicações normais (`ig_sync_saved`) usam o default 0; só
    `services.ig_import.import_post` publica com `IMPORT_PRIORITY`.
    """
    body = json.dumps(message, ensure_ascii=False).encode("utf-8")
    channel.basic_publish(
        exchange="",
        routing_key=QUEUE,
        body=body,
        properties=pika.BasicProperties(
            delivery_mode=2, headers={"attempts": 0}, priority=priority
        ),
    )


def parse_message(body: bytes) -> dict[str, Any]:
    """Validate a queue body against the message contract.

    Returns {"ok": True, "message": {...}} or {"ok": False, "error": ...}.
    """
    try:
        msg = json.loads(body)
    except ValueError, TypeError:
        return {"ok": False, "error": "invalid json"}
    if not isinstance(msg, dict):
        return {"ok": False, "error": "message is not an object"}
    msg = cast(dict[str, Any], msg)
    missing = sorted(REQUIRED_KEYS - set(msg.keys()))
    if missing:
        return {"ok": False, "error": f"missing keys {missing}"}
    return {"ok": True, "message": msg}


def attempts_of(properties: Any) -> int:
    """Read the attempts header, defaulting to 0."""
    headers: dict[str, Any] = getattr(properties, "headers", None) or {}
    try:
        return int(headers.get("attempts", 0))
    except TypeError, ValueError:
        return 0


def handle_failure(channel: Any, properties: Any, body: bytes) -> str:
    """Retry policy for a processing failure.

    Re-publishes to ig.saved with attempts+1 while under MAX_ATTEMPTS, else
    re-publishes to the DLQ. Returns "requeue" or "dead". The caller acks the
    original delivery after this (the copy is the retry).
    """
    attempts = attempts_of(properties)
    if attempts + 1 >= MAX_ATTEMPTS:
        channel.basic_publish(
            exchange="",
            routing_key=DLQ,
            body=body,
            properties=pika.BasicProperties(
                delivery_mode=2, headers={"attempts": attempts + 1}
            ),
        )
        return "dead"
    channel.basic_publish(
        exchange="",
        routing_key=QUEUE,
        body=body,
        properties=pika.BasicProperties(
            delivery_mode=2, headers={"attempts": attempts + 1}
        ),
    )
    return "requeue"


def dead_letter(channel: Any, properties: Any, body: bytes) -> None:
    """Publish a message straight to the DLQ (corrupted bodies only).

    Unlike handle_failure this never bumps attempts and never requeues —
    a corrupted message goes to the DLQ exactly once.
    """
    channel.basic_publish(
        exchange="",
        routing_key=DLQ,
        body=body,
        properties=pika.BasicProperties(
            delivery_mode=2, headers={"attempts": attempts_of(properties) + 1}
        ),
    )


def queue_status(channel: Any) -> QueueStatusOk:
    """Passive-declare ig.saved + DLQ and report message/consumer counts."""
    work = channel.queue_declare(queue=QUEUE, durable=True, passive=True)
    dead = channel.queue_declare(queue=DLQ, durable=True, passive=True)
    return {
        "ok": True,
        "queue": QUEUE,
        "ready": int(work.method.message_count),
        "dead": int(dead.method.message_count),
        "consumers": int(work.method.consumer_count),
    }
