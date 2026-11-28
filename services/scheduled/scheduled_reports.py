"""Scheduled job: send recurring report digest emails to tenant admins (Phase 4, TC-19).

Evaluates enabled ``scheduled_report`` rows across active tenants and sends a
weekly or monthly email digest containing key figures + period-over-period
changes to the configured recipients (or all active tenant admins if empty).
"""

from __future__ import annotations

import logging
from typing import Any

from services.tenant_management.reports import run_due_scheduled_reports
from shared.job_runs import tracked_job
from shared.logging_config import setup_logging

setup_logging()
logger = logging.getLogger(__name__)


@tracked_job("scheduled_reports")
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Send all due scheduled report digests and return summary counts."""
    counts = run_due_scheduled_reports()
    logger.info("Scheduled reports job completed: %s", counts)
    return counts
