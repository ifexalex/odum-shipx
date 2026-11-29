"""Run a scheduled job in a background thread of this process: the local-dev ``JobTrigger`` (platform audit Phase 3a).

Selected with ``JOB_TRIGGER=inline`` (``.env.local``). The Flask dev server has no job runner to start, so a console
re-run calls the job's ``lambda_handler`` here, in a daemon thread, with the same event the cloud triggers send.
Never use it in a deployed Lambda: the function would be frozen when the request returns, mid-job.
"""

import importlib
import logging
import threading

from shared.job_catalog import get_job

logger = logging.getLogger(__name__)


class InlineJobTrigger:
    """JobTrigger that runs the job's handler in a thread."""

    def start(self, job: str, run_id: str) -> None:
        """Start ``job`` in a daemon thread. Raises LookupError for an unknown job."""
        if get_job(job) is None:
            raise LookupError(f"Unknown job {job}")
        handler = importlib.import_module(f"services.scheduled.{job}").lambda_handler
        event = {"trigger": "manual", "run_id": run_id, "job": job}

        def run() -> None:
            try:
                handler(event, {})
            except Exception:
                logger.exception("Inline run of %s failed", job)

        threading.Thread(target=run, name=f"job-{job}", daemon=True).start()
