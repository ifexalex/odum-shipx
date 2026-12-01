"""Platform approvals — runs every 15 minutes (platform audit Phase 1, decision D4; Phase 2b, C-05).

Runs the sole-admin offboardings whose 24-hour wait is over (unless cancelled meanwhile), expires two-person requests
that nobody approved or rejected within 24 hours, and applies scheduled tenant suspensions that are due. The decision
logic lives in ``services/tenant_management/approvals.py`` and ``suspensions.py``; this is the timer. Since Phase 3b it
also posts maintenance windows' advance notices and emails announcements that are due (``maintenance_windows.py``,
``announcements.py``); a window itself starts and ends by its times, not by this job. Since Phase 4c it records
limit overrides that have expired as lapsed, and audits each (``limit_overrides.lapse_due``); an expired override has
already stopped counting.
"""

import logging
from typing import Any

from shared.job_runs import tracked_job
from shared.logging_config import bind_log_context, clear_log_context, setup_logging
from shared.observability import init_tracing, record_failure

setup_logging()
init_tracing()

logger = logging.getLogger(__name__)


@tracked_job("platform_approvals")
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Run due scheduled approvals, expire stale pending ones and apply due suspensions; return the counts."""
    from services.tenant_management import announcements, approvals, limit_overrides, maintenance_windows, suspensions

    clear_log_context()
    bind_log_context(request_id=getattr(context, "aws_request_id", None) or "cron:platform_approvals")
    result = approvals.run_due()
    applied = suspensions.apply_due()
    result.update(
        {
            "suspensions_applied": applied["applied"],
            "suspensions_cancelled": applied["cancelled"],
            "suspensions_failed": applied["failed"],
        }
    )
    # Notices first, so a maintenance notice posted now is emailed in the same run.
    notices = _step(maintenance_windows.send_due_notices, {"notices_sent": 0, "notices_failed": 1})
    emails = _step(
        announcements.send_due_emails, {"announcements_emailed": 0, "announcement_emails": 0, "announcement_email_failures": 1}
    )
    lapses = _step(limit_overrides.lapse_due, {"overrides_lapsed": 0, "override_lapse_failures": 1})
    result.update({**notices, **emails, **lapses})
    if (
        result["failed"]
        or applied["failed"]
        or notices["notices_failed"]
        or emails["announcement_email_failures"]
        or lapses.get("override_lapse_failures")
    ):
        record_failure("scheduled_job_step")
    logger.info(
        "Platform approvals job done: executed=%d failed=%d expired=%d suspensions_applied=%d suspensions_failed=%d",
        result["executed"],
        result["failed"],
        result["expired"],
        applied["applied"],
        applied["failed"],
    )
    return result


def _step(run: Any, on_error: dict[str, int]) -> dict[str, int]:
    """Run one sweep; a failure is logged and counted, and the other sweeps still run."""
    try:
        return dict(run())
    except Exception:
        logger.exception("Platform sweep step %s failed", getattr(run, "__name__", "step"))
        return on_error
