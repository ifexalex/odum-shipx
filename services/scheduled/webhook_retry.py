"""Scheduled job: retry due outbound webhook deliveries (Tenant Admin Phase 3, TC-16).

Runs periodically to redeliver ``webhook_delivery`` rows whose ``status = 'retrying'``
and ``next_retry_at <= NOW()`` with exponential backoff (5m, 30m, 2h, 6h) up to
5 total attempts, alerting admins and auto-pausing after repeated failures.
"""

from __future__ import annotations

import logging
from typing import Any

from shared.job_runs import tracked_job
from shared.logging_config import setup_logging
from shared.webhook import process_due_webhook_retries

setup_logging()
logger = logging.getLogger(__name__)


@tracked_job("webhook_retry")
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Process due webhook retries and return summary counts."""
    counts = process_due_webhook_retries(limit=50)
    logger.info("Webhook retry job completed: %s", counts)
    return counts
