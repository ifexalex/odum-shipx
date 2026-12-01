"""Start a scheduled job's Lambda now: the AWS adapter of the ``JobTrigger`` port (platform audit Phase 3a, C-17).

A console re-run invokes the job's own Lambda asynchronously (``InvocationType=Event``), so the run gets that Lambda's
timeout and memory and the request returns at once. The event is ``{"trigger": "manual", "run_id": ..., "job": ...}``;
``shared.job_runs.tracked_job`` claims the queued row. ``SCHEDULED_JOB_FUNCTIONS`` (JSON, job → function name) lists
the jobs that may be started this way; Terraform sets it, and the IAM policy allows ``lambda:InvokeFunction`` on those
functions only.
"""

import json
import os
from typing import Any


class LambdaJobTrigger:
    """JobTrigger backed by an asynchronous Lambda invoke."""

    def __init__(self, region: str | None = None) -> None:
        self._region = region or os.environ.get("AWS_REGION", "eu-west-1")
        self._functions = _functions()
        self._client: Any = None

    @staticmethod
    def configured() -> bool:
        """True when Terraform named at least one job function."""
        return bool(_functions())

    def _lambda(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("lambda", region_name=self._region)
        return self._client

    def start(self, job: str, run_id: str) -> None:
        """Invoke ``job``'s Lambda once, without waiting. Raises LookupError for a job with no function."""
        function = self._functions.get(job)
        if not function:
            raise LookupError(f"No function is configured for job {job}")
        payload = json.dumps({"trigger": "manual", "run_id": run_id, "job": job}).encode()
        self._lambda().invoke(FunctionName=function, InvocationType="Event", Payload=payload)


def _functions() -> dict[str, str]:
    raw = os.environ.get("SCHEDULED_JOB_FUNCTIONS", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return {str(k): str(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {}
