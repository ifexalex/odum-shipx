"""Scheduled-job runner — the entry point for Azure Container App Jobs (cron).

On AWS each scheduled job is a Lambda invoked by an EventBridge rule. Azure
Container App Jobs run a container on a cron schedule instead, so this runner
invokes the matching job's ``lambda_handler`` once and exits with its status.
One mapping here mirrors the EventBridge rule → Lambda wiring.

Run as::

    python -m services.scheduled.run --job release_expiry

Exit code 0 on success, 1 if the job handler raises — so the Container App Job
is marked failed and alerting fires, exactly as a failed Lambda would.
"""

import argparse
import importlib
import logging
import os
import sys

from shared.job_catalog import JOB_NAMES
from shared.logging_config import bind_log_context, clear_log_context, setup_logging

setup_logging()
logger = logging.getLogger("shipx_scheduled")

# Job names are the ``services.scheduled`` modules exposing lambda_handler(event, context). The list lives in
# shared/job_catalog.py, which a unit test checks against the EventBridge rules and the Azure job schedules.
JOBS: tuple[str, ...] = JOB_NAMES


def run_job(job: str) -> int:
    """Invoke one scheduled job's handler. Returns a process exit code."""
    if job not in JOBS:
        raise ValueError(f"Unknown job '{job}'; expected one of {list(JOBS)}")

    module = importlib.import_module(f"services.scheduled.{job}")
    handler = module.lambda_handler

    clear_log_context()
    bind_log_context(request_id=f"cron:{job}")
    logger.info("Scheduled job starting: %s", job)
    event: dict[str, str] = {"source": "cron", "job": job}
    # A console re-run (platform audit Phase 3a) starts this job with its queued job_run id in the environment, so the
    # run claims that row and is recorded as manual (shared/providers/azure/container_jobs.py sets these).
    run_id = os.environ.get("JOB_RUN_ID", "").strip()
    if run_id:
        event.update({"trigger": "manual", "run_id": run_id})
    try:
        handler(event, {})
    except Exception:
        logger.exception("Scheduled job failed: %s", job)
        return 1
    logger.info("Scheduled job finished: %s", job)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ShipX scheduled-job runner")
    parser.add_argument("--job", required=True, choices=list(JOBS), help="Which scheduled job to run")
    args = parser.parse_args(argv)
    return run_job(args.job)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
