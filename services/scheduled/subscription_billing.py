"""Scheduled job: trials and dunning, hourly (platform audit Phase 4b, C-04, C-14).

Trials: reminders 7 days and 1 day before the end, then expiry (``services/tenant_management/trials.py``).
Dunning: reminders on overdue subscription invoices, then a proposed non-payment suspension that waits for a platform
admin's approval (``services/tenant_management/dunning.py``). Every step is idempotent; a run that fails part-way is
finished by the next one.
"""

from __future__ import annotations

import logging
from typing import Any

from services.tenant_management import dunning, trials
from shared.job_runs import tracked_job
from shared.logging_config import setup_logging

setup_logging()
logger = logging.getLogger(__name__)


@tracked_job("subscription_billing")
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    """Run the trial and dunning steps that are due; return their counts."""
    counts = {**trials.run(), **dunning.run()}
    logger.info("Subscription billing job completed: %s", counts)
    return counts
