"""Unit tests for infra.queue.queue. A fake pika channel/properties stand in
for RabbitMQ so no broker is needed."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pika

from infra.queue import queue

# pika's BasicProperties.delivery_mode: 2 means "persistent" (survives a
# broker restart). Named here so the assertion below reads as "persistent",
# not an unexplained 2.
PIKA_PERSISTENT_DELIVERY_MODE = 2


class FakeChannel:
    """Records basic_publish calls; queue_declare returns canned counts."""

    def __init__(self):
        self.published: list[dict[str, Any]] = []
        self._queue_counts: dict[str, tuple[int, int]] = {}
        self.declared_arguments: dict[str, dict[str, Any] | None] = {}
        self.declared_durable: dict[str, bool] = {}

    def basic_publish(
        self, *, exchange: str, routing_key: str, body: bytes, properties: Any
    ) -> None:
        self.published.append(
            {
                "exchange": exchange,
                "routing_key": routing_key,
                "body": body,
                "properties": properties,
            }
        )

    def set_queue_counts(
        self, queue_name: str, message_count: int, consumer_count: int
    ) -> None:
        self._queue_counts[queue_name] = (message_count, consumer_count)

    def queue_declare(
        self,
        *,
        queue: str,
        durable: bool,
        passive: bool = False,
        arguments: dict[str, Any] | None = None,
    ) -> SimpleNamespace:
        self.declared_arguments[queue] = arguments
        self.declared_durable[queue] = durable
        message_count, consumer_count = self._queue_counts.get(queue, (0, 0))
        method = SimpleNamespace(
            message_count=message_count, consumer_count=consumer_count
        )
        return SimpleNamespace(method=method)


def _props(attempts: int = 0) -> SimpleNamespace:
    return SimpleNamespace(headers={"attempts": attempts})


def test_parse_message_valid():
    msg = {
        "ig_pk": "1",
        "media_type": "video",
        "url": "https://x",
        "title": "t",
        "owner_username": "u",
        "collection_name": None,
        "status": "queued",
    }
    body = json.dumps(msg).encode("utf-8")
    result = queue.parse_message(body)
    assert result["ok"] is True
    assert result["message"] == msg


def test_parse_message_invalid_json():
    result = queue.parse_message(b"not json")
    assert result["ok"] is False
    assert result["error"] == "invalid json"


def test_parse_message_missing_keys():
    body = json.dumps({"ig_pk": "1"}).encode("utf-8")
    result = queue.parse_message(body)
    assert result["ok"] is False
    assert "missing keys" in result["error"]


def test_parse_message_not_an_object():
    body = json.dumps([1, 2, 3]).encode("utf-8")
    result = queue.parse_message(body)
    assert result["ok"] is False
    assert result["error"] == "message is not an object"


def test_attempts_of_defaults_to_zero():
    some_attempts = 2
    assert queue.attempts_of(SimpleNamespace(headers=None)) == 0
    assert queue.attempts_of(_props(some_attempts)) == some_attempts


def test_publish_sets_delivery_mode_and_zero_attempts():
    ch = FakeChannel()
    queue.publish(ch, {"ig_pk": "1"})
    assert len(ch.published) == 1
    pub = ch.published[0]
    assert pub["routing_key"] == queue.QUEUE
    assert pub["properties"].headers == {"attempts": 0}
    assert pub["properties"].delivery_mode == PIKA_PERSISTENT_DELIVERY_MODE
    assert json.loads(pub["body"]) == {"ig_pk": "1"}


def test_declare_sets_max_priority_on_work_queue():
    ch = FakeChannel()
    queue.declare(ch)
    args = ch.declared_arguments[queue.QUEUE]
    assert args is not None
    assert args["x-max-priority"] == queue.MAX_PRIORITY


def test_declare_all_queues_durable():
    # RabbitMQ 4 recusa fila transitória não exclusiva
    # (`transient_nonexcl_queues`): a conexão cai com 541.
    ch = FakeChannel()
    queue.declare(ch)
    assert set(ch.declared_durable) == {queue.QUEUE, queue.DLQ, queue.CONTROL_QUEUE}
    assert all(ch.declared_durable.values())


def test_control_queue_name_differs_from_legacy_transient():
    # O nome antigo existe como fila transitória em brokers já em uso;
    # redeclará-la como durável daria PRECONDITION_FAILED.
    assert queue.CONTROL_QUEUE != "ig.worker.command"
    assert queue.CONTROL_QUEUE.startswith("ig.")


def test_publish_default_priority_is_zero():
    ch = FakeChannel()
    queue.publish(ch, {"ig_pk": "1"})
    assert ch.published[0]["properties"].priority == 0


def test_publish_propagates_custom_priority():
    ch = FakeChannel()
    queue.publish(ch, {"ig_pk": "1"}, priority=queue.IMPORT_PRIORITY)
    assert ch.published[0]["properties"].priority == queue.IMPORT_PRIORITY


def test_handle_failure_requeues_under_max_attempts():
    ch = FakeChannel()
    result = queue.handle_failure(ch, _props(0), b"{}")
    assert result == "requeue"
    assert ch.published[0]["routing_key"] == queue.QUEUE
    assert ch.published[0]["properties"].headers == {"attempts": 1}


def test_handle_failure_dead_letters_at_max_attempts():
    ch = FakeChannel()
    result = queue.handle_failure(ch, _props(queue.MAX_ATTEMPTS - 1), b"{}")
    assert result == "dead"
    assert ch.published[0]["routing_key"] == queue.DLQ


def test_dead_letter_bumps_attempts_but_always_to_dlq():
    ch = FakeChannel()
    queue.dead_letter(ch, _props(0), b"{}")
    assert ch.published[0]["routing_key"] == queue.DLQ
    assert ch.published[0]["properties"].headers == {"attempts": 1}


def test_queue_status_reports_counts():
    ch = FakeChannel()
    ch.set_queue_counts(queue.QUEUE, message_count=5, consumer_count=1)
    ch.set_queue_counts(queue.DLQ, message_count=2, consumer_count=0)
    status = queue.queue_status(ch)
    assert status == {
        "ok": True,
        "queue": queue.QUEUE,
        "ready": 5,
        "dead": 2,
        "consumers": 1,
    }


def test_close_swallows_errors():
    class BrokenConnection:
        def close(self) -> None:
            raise RuntimeError("already closed")

    # must not raise. cast(): a duck-typed fake standing in for
    # pika.BlockingConnection, not a real one.
    queue.close(cast(pika.BlockingConnection, BrokenConnection()))
    queue.close(None)


def _params_used(monkeypatch: Any, url: str) -> pika.URLParameters:
    """Swaps pika.BlockingConnection for a spy and returns the URLParameters
    connect() built, without opening a real connection."""
    monkeypatch.setattr(queue, "RABBITMQ_URL", url)
    captured: dict[str, pika.URLParameters] = {}

    def spy(params: pika.URLParameters) -> None:
        captured["params"] = params
        raise RuntimeError("not actually connecting")

    monkeypatch.setattr(pika, "BlockingConnection", spy)
    try:
        queue.connect()
    except RuntimeError:
        pass
    return captured["params"]


def test_connect_defaults_to_no_heartbeat(monkeypatch: Any):
    # A BlockingConnection only answers a heartbeat when control returns to
    # its event loop -- and this project's work (enumerating a big Instagram
    # collection, transcribing, vision-model reads) blocks far longer than
    # pika's ~60s default negotiation. heartbeat=0 is what RabbitMQ's own
    # docs recommend for a long-task consumer; dead-connection detection
    # falls back to TCP keepalive instead.
    params = _params_used(monkeypatch, "amqp://guest:guest@localhost:5672/")
    assert params.heartbeat == 0


def test_connect_sets_blocked_connection_timeout(monkeypatch: Any):
    # Without this, a broker under memory pressure (connection.blocked)
    # hangs the publisher forever instead of raising.
    params = _params_used(monkeypatch, "amqp://guest:guest@localhost:5672/")
    assert params.blocked_connection_timeout == queue.BLOCKED_TIMEOUT


EXPECTED_CUSTOM_HEARTBEAT = 30
DEFAULT_AMQP_PORT = 5672


def test_connect_respects_heartbeat_from_url(monkeypatch: Any):
    params = _params_used(
        monkeypatch, "amqp://guest:guest@localhost:5672/?heartbeat=30"
    )
    assert params.heartbeat == EXPECTED_CUSTOM_HEARTBEAT


def test_connect_preserves_host_and_port_from_url(monkeypatch: Any):
    params = _params_used(monkeypatch, "amqp://guest:guest@rabbitmq:5672/")
    assert params.host == "rabbitmq"
    assert params.port == DEFAULT_AMQP_PORT
