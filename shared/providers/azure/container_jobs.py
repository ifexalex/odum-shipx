"""Start a scheduled Container App Job now: the Azure adapter of the ``JobTrigger`` port (platform audit Phase 3a).

A console re-run starts one execution of the job's own Container App Job through Azure Resource Manager, signed in as
the app's managed identity (Terraform gives it a role allowing only ``Microsoft.App/jobs/read`` and
``Microsoft.App/jobs/start/action`` on those jobs). The execution runs the job's own template with ``JOB_RUN_ID`` added
to each container's environment; ``services/scheduled/run.py`` reads it so the run claims its queued row.
``SCHEDULED_JOB_RESOURCE_IDS`` (JSON, job → resource id) lists the jobs that may be started.
"""

import json
import os
import urllib.request
from typing import Any

_API_VERSION = "2024-03-01"
_SCOPE = "https://management.azure.com/.default"


class ContainerAppJobTrigger:
    """JobTrigger backed by the Container App Jobs ``start`` operation."""

    def __init__(self) -> None:
        self._jobs = _jobs()
        self._credential: Any = None

    @staticmethod
    def configured() -> bool:
        """True when Terraform named at least one job."""
        return bool(_jobs())

    def _token(self) -> str:
        if self._credential is None:
            from azure.identity import DefaultAzureCredential

            self._credential = DefaultAzureCredential()
        return str(self._credential.get_token(_SCOPE).token)

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"https://management.azure.com{path}?api-version={_API_VERSION}"
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
        request = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310 - fixed https host
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - fixed https host
            raw = response.read()
        return json.loads(raw) if raw else {}

    def start(self, job: str, run_id: str) -> None:
        """Start one execution of ``job`` with ``JOB_RUN_ID`` set. Raises LookupError for a job with no resource id."""
        resource_id = self._jobs.get(job)
        if not resource_id:
            raise LookupError(f"No Container App Job is configured for job {job}")
        template = (self._call("GET", resource_id).get("properties") or {}).get("template") or {}
        containers = []
        for container in template.get("containers") or []:
            env = [e for e in container.get("env") or [] if e.get("name") != "JOB_RUN_ID"]
            containers.append({**container, "env": [*env, {"name": "JOB_RUN_ID", "value": run_id}]})
        body: dict[str, Any] = {"containers": containers}
        if template.get("initContainers"):
            body["initContainers"] = template["initContainers"]
        self._call("POST", f"{resource_id}/start", body)


def _jobs() -> dict[str, str]:
    raw = os.environ.get("SCHEDULED_JOB_RESOURCE_IDS", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return {str(k): str(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {}
