"""Service Bus queue worker — the Azure analogue of AWS's SQS → Lambda
event-source mappings.

On AWS each notification/metering queue has its own Lambda wired as an SQS event
source (see ``infrastructure/aws/modules/lambda`` — ``notif_sms``,
``notif_whatsapp``, ``notif_email``, ``metering``). Azure Container Apps has no
event-source mapping, so this long-running worker plays that role: it receives
messages from one Service Bus queue and invokes the *same* handler with an
SQS-shaped event (``{"Records": [{"messageId", "body"}]}``), so the handler code
is byte-identical across clouds.

One worker consumes one queue (``--queue sms|whatsapp|email|metering``), mirroring
AWS's one-Lambda-per-queue model and letting each queue scale independently under
a KEDA Service Bus scaler.

Run as::

    python -m services.queue_worker.worker --queue sms

The worker receives until it is told to stop (SIGTERM, which Container Apps sends when KEDA scales it in), never
because the queue went quiet. Until 2026-12-07 it left its receive loop after 5 idle seconds and exited 0; Container
Apps restarted it with a back-off that grew to about 5 minutes, and a message that arrived during a back-off waited for
the next restart (staff invites and activation emails took 5-10 minutes). Scale to zero is KEDA's job, not the
worker's.

Environment:
  AZURE_SERVICE_BUS_CONNECTION_STRING  — namespace connection string.
  SQS_SMS_QUEUE_URL / SQS_WHATSAPP_QUEUE_URL / SQS_EMAIL_QUEUE_URL /
  SQS_METERING_QUEUE_URL                — hold the Service Bus *queue name* on Azure
                                          (the port's "opaque queue reference").
"""

import argparse
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, cast

from shared.logging_config import bind_log_context, clear_log_context, setup_logging

setup_logging()
logger = logging.getLogger("shipx_queue_worker")

# queue key → (handler import path, queue-name env var). Imported lazily so the
# worker for one queue never imports the others' handlers or the Azure SDK at
# module load (keeps unit tests SDK-free).
_QUEUE_CONFIG: dict[str, tuple[str, str]] = {
    "sms": ("services.notification.handler:sms_handler", "SQS_SMS_QUEUE_URL"),
    "whatsapp": ("services.notification.handler:whatsapp_handler", "SQS_WHATSAPP_QUEUE_URL"),
    "email": ("services.notification.handler:email_handler", "SQS_EMAIL_QUEUE_URL"),
    "metering": ("services.metering.handler:lambda_handler", "SQS_METERING_QUEUE_URL"),
}

#: Seconds one receive call waits for a message before the loop checks whether it should stop. Not an idle timeout.
RECEIVE_WAIT_SECONDS = 5
#: Messages taken per receive call.
RECEIVE_BATCH_SIZE = 10
#: Back-off after the connection to Service Bus fails: doubles from the first value up to the second.
RECONNECT_DELAY_SECONDS = (1.0, 30.0)
#: A connection that stayed up this long resets the back-off, so one blip much later starts again from the first value.
_HEALTHY_CONNECTION_SECONDS = 60.0

Handler = Callable[[dict[str, Any], Any], Any]


def _load_handler(ref: str) -> Callable[[dict[str, Any], Any], Any]:
    """Resolve a ``module.path:function`` reference to the callable."""
    module_path, _, func_name = ref.partition(":")
    import importlib

    module = importlib.import_module(module_path)
    return cast(Callable[[dict[str, Any], Any], Any], getattr(module, func_name))


def process_message(
    handler: Callable[[dict[str, Any], Any], Any],
    body: str,
    message_id: str,
) -> None:
    """Invoke ``handler`` with a single-record SQS-shaped event.

    Raises whatever the handler raises; the caller decides whether to complete or
    abandon the Service Bus message based on success/failure.
    """
    event = {
        "Records": [
            {
                "messageId": message_id,
                "eventSource": "aws:sqs",
                "body": body,
            }
        ]
    }
    result = handler(event, {})
    if isinstance(result, dict) and result.get("batchItemFailures"):
        raise RuntimeError(f"Handler reported batchItemFailures for message {message_id}: {result['batchItemFailures']}")


def handle_message(receiver: Any, handler: Handler, message: Any) -> None:
    """Run one message through ``handler``; complete it on success, abandon it (for redelivery) when it raises.

    Service Bus retry and dead-lettering then apply exactly as SQS redrive does on AWS.
    """
    message_id = str(getattr(message, "message_id", "") or "unknown")
    clear_log_context()
    bind_log_context(request_id=message_id)
    try:
        process_message(handler, str(message), message_id)
        receiver.complete_message(message)
    except Exception:
        logger.exception("Handler failed for message %s — abandoning for retry", message_id)
        receiver.abandon_message(message)


def consume(receiver: Any, handler: Handler, stop: threading.Event, wait_seconds: float = RECEIVE_WAIT_SECONDS) -> int:
    """Receive and handle messages until ``stop`` is set, however long the queue stays empty.

    Args:
        receiver: An open Service Bus queue receiver.
        handler: The queue's handler.
        stop: Set on SIGTERM / SIGINT.
        wait_seconds: How long one receive call waits; bounds how long a stop takes to be noticed.

    Returns:
        How many messages were handled.
    """
    handled = 0
    while not stop.is_set():
        batch = receiver.receive_messages(max_message_count=RECEIVE_BATCH_SIZE, max_wait_time=wait_seconds)
        for position, message in enumerate(batch):
            if stop.is_set():
                # Shutting down: hand the rest of the batch back now rather than leave it locked until it times out.
                for unhandled in batch[position:]:
                    receiver.abandon_message(unhandled)
                break
            handle_message(receiver, handler, message)
            handled += 1
    return handled


def serve(connect: Callable[[], AbstractContextManager[Any]], handler: Handler, stop: threading.Event) -> None:
    """Consume until ``stop`` is set, reconnecting with back-off when the connection fails.

    A Service Bus outage is retried here instead of ending the process, which Container Apps would answer with its own
    growing restart back-off (the delay this module exists to avoid).

    Args:
        connect: Opens a receiver, as a context manager.
        handler: The queue's handler.
        stop: Set on SIGTERM / SIGINT.
    """
    first_delay, max_delay = RECONNECT_DELAY_SECONDS
    delay = first_delay
    while not stop.is_set():
        opened_at = time.monotonic()
        try:
            with connect() as receiver:
                consume(receiver, handler, stop)
        except Exception as exc:
            # The worker's top level: anything that ends the connection is retried, never allowed to end the process.
            if time.monotonic() - opened_at >= _HEALTHY_CONNECTION_SECONDS:
                delay = first_delay
            logger.warning("Queue connection failed (%s: %s); reconnecting in %.0f s", type(exc).__name__, exc, delay)
            stop.wait(delay)
            delay = min(delay * 2, max_delay)


def run_worker(queue_key: str, stop: threading.Event | None = None) -> None:
    """Receive from the Service Bus queue for ``queue_key`` until ``stop`` is set (SIGTERM / SIGINT from :func:`main`).

    Args:
        queue_key: Which queue (``sms``, ``whatsapp``, ``email``, ``metering``).
        stop: Ends the loop when set; a fresh, never-set event when omitted.

    Raises:
        ValueError: Unknown queue key.
        RuntimeError: The queue name or connection string is not configured.
    """
    if queue_key not in _QUEUE_CONFIG:
        raise ValueError(f"Unknown queue key '{queue_key}'; expected one of {sorted(_QUEUE_CONFIG)}")

    handler_ref, queue_env = _QUEUE_CONFIG[queue_key]
    queue_name = os.environ.get(queue_env, "")
    conn_str = os.environ.get("AZURE_SERVICE_BUS_CONNECTION_STRING", "")
    if not queue_name:
        raise RuntimeError(f"{queue_env} is not set — cannot determine Service Bus queue name")
    if not conn_str:
        raise RuntimeError("AZURE_SERVICE_BUS_CONNECTION_STRING is not set")

    handler = _load_handler(handler_ref)
    stop = stop or threading.Event()

    from azure.servicebus import ServiceBusClient

    @contextmanager
    def connect() -> Generator[Any]:
        with (
            ServiceBusClient.from_connection_string(conn_str) as client,
            client.get_queue_receiver(queue_name=queue_name) as receiver,
        ):
            yield receiver

    logger.info("Queue worker starting: queue_key=%s queue_name=%s", queue_key, queue_name)
    serve(connect, handler, stop)
    logger.info("Queue worker stopped: queue_key=%s", queue_key)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ShipX Service Bus queue worker")
    parser.add_argument(
        "--queue",
        required=True,
        choices=sorted(_QUEUE_CONFIG),
        help="Which queue this worker consumes",
    )
    args = parser.parse_args(argv)
    stop = threading.Event()
    # Container Apps sends SIGTERM when KEDA scales the worker in: finish the message in hand, then leave.
    signal.signal(signal.SIGTERM, lambda _signum, _frame: stop.set())
    signal.signal(signal.SIGINT, lambda _signum, _frame: stop.set())
    run_worker(args.queue, stop)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
