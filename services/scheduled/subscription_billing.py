"""Scheduled job: trials, automatic subscription invoices and dunning, hourly (platform audit Phase 4b, C-04, C-14;
migration 099).

Trials: reminders 7 days and 1 day before the end, then expiry (``services/tenant_management/trials.py``).
Dunning: reminders on overdue subscription invoices, then a proposed non-payment suspension that waits for a platform
admin's approval (``services/tenant_management/dunning.py``). Every step is idempotent; a run that fails part-way is
finished by the next one.
"""

from __future__ import annotations

import logging
from typing import Any

from services.tenant_management import dunning, invoicing, trials
from shared.job_runs import tracked_job
from shared.logging_config import setup_logging

setup_logging()
logger = logging.getLogger(__name__)


@tracked_job("subscription_billing")
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    """Run the trial, invoicing and dunning steps that are due; return their counts.

    Trials first (a trial ending converts or expires), then this period's invoices (migration 099), then dunning on
    what is overdue.
    """
    counts = {**trials.run(), **invoicing.run(), **dunning.run()}
    logger.info("Subscription billing job completed: %s", counts)
    return counts
