"""Unit tests for services/queue_worker/worker.py — the Service Bus consumer
that replaces AWS's SQS → Lambda event sources. No Azure SDK, no network: the
message→event wrapping and config are tested directly."""

import json
import threading
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from services.queue_worker import worker


class TestProcessMessage:
    def test_wraps_body_in_sqs_shaped_event(self):
        handler = MagicMock()
        body = json.dumps({"tenant_id": "t1", "event_type": "test"})

        worker.process_message(handler, body, "msg-1")

        handler.assert_called_once()
        event = handler.call_args.args[0]
        assert event["Records"][0]["body"] == body
        assert event["Records"][0]["messageId"] == "msg-1"
        assert event["Records"][0]["eventSource"] == "aws:sqs"

    def test_handler_exception_propagates(self):
        handler = MagicMock(side_effect=RuntimeError("boom"))
        with pytest.raises(RuntimeError):
            worker.process_message(handler, "{}", "msg-1")


class TestConfig:
    def test_all_queue_keys_map_to_a_handler_and_env(self):
        assert set(worker._QUEUE_CONFIG) == {"sms", "whatsapp", "email", "metering"}
        for handler_ref, env_var in worker._QUEUE_CONFIG.values():
            assert ":" in handler_ref  # module:function
            assert env_var.startswith("SQS_") and env_var.endswith("_QUEUE_URL")


class TestRunWorkerGuards:
    def test_unknown_queue_key_raises(self):
        with pytest.raises(ValueError, match="Unknown queue key"):
            worker.run_worker("not-a-queue")

    def test_missing_queue_name_env_raises(self, monkeypatch):
        monkeypatch.delenv("SQS_SMS_QUEUE_URL", raising=False)
        monkeypatch.setenv("AZURE_SERVICE_BUS_CONNECTION_STRING", "conn")
        with pytest.raises(RuntimeError, match="SQS_SMS_QUEUE_URL"):
            worker.run_worker("sms")

    def test_missing_connection_string_raises(self, monkeypatch):
        monkeypatch.setenv("SQS_SMS_QUEUE_URL", "sms-queue")
        monkeypatch.delenv("AZURE_SERVICE_BUS_CONNECTION_STRING", raising=False)
        with pytest.raises(RuntimeError, match="AZURE_SERVICE_BUS_CONNECTION_STRING"):
            worker.run_worker("sms")


class TestMainArgparse:
    def test_rejects_unknown_queue(self):
        with pytest.raises(SystemExit):
            worker.main(["--queue", "bogus"])


class _Message:
    def __init__(self, message_id: str, body: str = "{}") -> None:
        self.message_id = message_id
        self._body = body

    def __str__(self) -> str:
        return self._body


class _Receiver:
    """A receiver that answers each receive call with the next scripted batch, then sets ``stop`` when they run out."""

    def __init__(self, batches: list[list[_Message]], stop: threading.Event, on_receive=None) -> None:
        self._batches = list(batches)
        self._stop = stop
        self._on_receive = on_receive
        self.receive_calls = 0
        self.completed: list[str] = []
        self.abandoned: list[str] = []

    def receive_messages(self, max_message_count: int, max_wait_time: float) -> list[_Message]:
        self.receive_calls += 1
        if self._on_receive:
            self._on_receive(self.receive_calls)
        if not self._batches:
            self._stop.set()
            return []
        return self._batches.pop(0)

    def complete_message(self, message: _Message) -> None:
        self.completed.append(message.message_id)

    def abandon_message(self, message: _Message) -> None:
        self.abandoned.append(message.message_id)


class TestConsume:
    def test_keeps_receiving_through_a_quiet_queue(self):
        # Regression (2026-12-07): the worker left its loop after 5 idle seconds and exited; Container Apps restarted it
        # with a growing back-off, so an invite email waited up to ~5 minutes. Quiet periods must not end the loop.
        stop = threading.Event()
        receiver = _Receiver([[], [], [], [_Message("invite")]], stop)
        handler = MagicMock(return_value={"batchItemFailures": []})

        assert worker.consume(receiver, handler, stop, wait_seconds=0) == 1
        assert receiver.receive_calls == 5  # three empty receives, the message, then the scripted stop
        assert receiver.completed == ["invite"]

    def test_completes_good_messages_and_abandons_failing_ones(self):
        stop = threading.Event()
        receiver = _Receiver([[_Message("ok"), _Message("bad")]], stop)

        def handler(event, _ctx):
            if event["Records"][0]["messageId"] == "bad":
                raise RuntimeError("provider down")

        worker.consume(receiver, handler, stop, wait_seconds=0)
        assert receiver.completed == ["ok"]
        assert receiver.abandoned == ["bad"]

    def test_a_stop_mid_batch_hands_the_rest_back(self):
        stop = threading.Event()
        receiver = _Receiver([[_Message("a"), _Message("b"), _Message("c")]], stop)

        def handler(event, _ctx):
            stop.set()  # SIGTERM arrives while the first message is being handled

        assert worker.consume(receiver, handler, stop, wait_seconds=0) == 1
        assert receiver.completed == ["a"]
        assert receiver.abandoned == ["b", "c"]


class TestServe:
    def test_reconnects_with_back_off_after_the_connection_fails(self, monkeypatch):
        stop = threading.Event()
        monkeypatch.setattr(worker, "RECONNECT_DELAY_SECONDS", (0.0, 0.0))
        attempts: list[int] = []

        @contextmanager
        def connect():
            attempts.append(1)
            if len(attempts) < 3:
                raise ConnectionError("namespace unreachable")
            yield _Receiver([[_Message("m")]], stop)

        handler = MagicMock(return_value=None)
        worker.serve(connect, handler, stop)
        assert len(attempts) == 3
        handler.assert_called_once()

    def test_the_back_off_doubles_up_to_its_cap(self, monkeypatch):
        stop = threading.Event()
        monkeypatch.setattr(worker, "RECONNECT_DELAY_SECONDS", (1.0, 4.0))
        waits: list[float] = []

        def fake_wait(seconds):
            waits.append(seconds)
            if len(waits) == 5:
                stop.set()
            return stop.is_set()

        monkeypatch.setattr(stop, "wait", fake_wait)

        @contextmanager
        def connect():
            raise ConnectionError("down")
            yield  # pragma: no cover

        worker.serve(connect, MagicMock(), stop)
        assert waits == [1.0, 2.0, 4.0, 4.0, 4.0]

    def test_a_stop_ends_it_without_another_connection(self):
        stop = threading.Event()
        stop.set()
        connect = MagicMock()
        worker.serve(connect, MagicMock(), stop)
        connect.assert_not_called()


class TestMainSignals:
    def test_sigterm_stops_the_worker_instead_of_killing_it(self):
        import signal

        installed = {}
        with (
            patch.object(worker.signal, "signal", side_effect=lambda sig, fn: installed.__setitem__(sig, fn)),
            patch.object(worker, "run_worker") as run,
        ):
            worker.main(["--queue", "email"])
        stop = run.call_args.args[1]
        assert not stop.is_set()
        installed[signal.SIGTERM](signal.SIGTERM, None)
        assert stop.is_set()
