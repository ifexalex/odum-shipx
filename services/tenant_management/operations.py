"""The platform console's Operations area (platform audit Phase 3a, C-17, C-18, C-19; decision D7).

* **Status** (``GET /v1/platform/ops/status``): the cloud's own numbers for the API, database, cache and queues, read
  through the ``MetricsReader`` port over the last 15 minutes, beside checks ShipX makes itself (a database round trip,
  a cache ping, scheduled jobs that failed or are late) and the messaging providers in use. Each check is ``ok``,
  ``warning``, ``critical`` or ``unknown`` (no data); the page's overall state is the worst of them.
* **Jobs** (``GET /v1/platform/ops/jobs``, ``…/{job}/runs``): every scheduled job in ``shared/job_catalog.py`` with
  its last run, last success, 7-day runs and failures, and whether it is late. ``data_cleanup`` can be re-run with a
  second admin's approval (``POST …/data_cleanup/run``): the approved run is queued in ``job_run`` and started through
  the ``JobTrigger`` port, so it runs in the job's own Lambda or Container App Job, not in this request.
* **Delivery** (``GET /v1/platform/ops/notifications``): sent, failed and suppressed counts by channel, provider and
  tenant, the commonest failure reasons and a daily series, from ``notification_delivery_daily`` (counts only, with
  contact details removed from reasons). Spend is estimated from the ``notification_unit_costs`` setting when set.

Counts and metadata only, never a tenant's records.
"""

import logging
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant
from shared.distributed_cache import DistributedCache
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError, ValidationError
from shared.job_catalog import JOBS, JobSpec, get_job
from shared.job_runs import fail_queued_run, queue_manual_run
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.providers import CLOUD_PROVIDER, get_job_trigger, get_metrics_reader
from shared.providers.base import MetricSignal, dead_letter_signal, queue_depth_signal
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

from . import approvals
from . import platform_repository as prepo
from . import repository as repo
from .gateway_test import provider_status

logger = logging.getLogger(__name__)

STATUS_WINDOW_MINUTES = 15
JOB_STATS_DAYS = 7
DELIVERY_WINDOWS = (1, 7, 30, 90)
_SENT = ("sent", "delivered", "read")
_RANK = {"ok": 0, "unknown": 1, "warning": 2, "critical": 3}
_cache_probe = DistributedCache(default_ttl=5, key_prefix="ops:")


@dataclass(frozen=True)
class Threshold:
    """Warn at ``warning`` and above, alert at ``critical`` and above (higher is worse)."""

    warning: float
    critical: float

    def grade(self, value: float | None) -> str:
        """``ok`` / ``warning`` / ``critical``, or ``unknown`` when there is no value."""
        if value is None:
            return "unknown"
        if value >= self.critical:
            return "critical"
        return "warning" if value >= self.warning else "ok"


# Thresholds. The API error rate matches the api-5xx alarm (1%), the connection warning the aurora-connections alarm
# (40), the DLQ thresholds the dlq-depth alarm (any message) in infrastructure/aws/modules/monitoring.
API_ERROR_RATE = Threshold(1.0, 5.0)  # percent
API_LATENCY_P95 = Threshold(1000.0, 3000.0)  # ms
DB_CONNECTIONS = Threshold(40.0, 80.0)
DB_CPU = Threshold(80.0, 95.0)  # percent
CACHE_MEMORY = Threshold(80.0, 95.0)  # percent
CACHE_EVICTIONS = Threshold(1.0, 1000.0)
QUEUE_DEPTH = Threshold(100.0, 1000.0)
DEAD_LETTERS = Threshold(1.0, 10.0)
DB_ROUND_TRIP = Threshold(250.0, 1000.0)  # ms


def _check(
    key: str, label: str, value: float | None, unit: str, threshold: Threshold | None, detail: str | None = None
) -> dict[str, Any]:
    status = threshold.grade(value) if threshold else ("unknown" if value is None else "ok")
    return {"key": key, "label": label, "value": value, "unit": unit, "status": status, "detail": detail}


def _worst(checks: list[dict[str, Any]]) -> str:
    return max((c["status"] for c in checks), key=lambda s: _RANK[s], default="unknown")


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def _cloud_groups() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """``(cloud summary, groups)`` from the metrics port. No reader, or a failed read, gives an empty list."""
    reader = get_metrics_reader()
    cloud = {"provider": CLOUD_PROVIDER, "configured": reader is not None, "available": False}
    if reader is None:
        return cloud, []
    queues = reader.queues()
    signals = [s.value for s in MetricSignal] + [f(q) for q in queues for f in (queue_depth_signal, dead_letter_signal)]
    try:
        values = reader.read(signals, minutes=STATUS_WINDOW_MINUTES)
    except Exception as exc:
        logger.warning("Cloud metrics read failed: %s", type(exc).__name__)
        return cloud, []
    cloud["available"] = True

    requests = values.get(MetricSignal.API_REQUESTS)
    errors = values.get(MetricSignal.API_5XX)
    error_rate = round(errors / requests * 100, 2) if requests and errors is not None else (0.0 if requests == 0 else None)
    groups = [
        {
            "key": "api",
            "label": "API",
            "checks": [
                _check("api_error_rate", "Server errors", error_rate, "%", API_ERROR_RATE),
                _check(
                    "api_latency_p95", "Response time (p95)", values.get(MetricSignal.API_LATENCY_P95_MS), "ms", API_LATENCY_P95
                ),
                _check("api_requests", "Requests", requests, "count", None),
            ],
        },
        {
            "key": "database",
            "label": "Database",
            "checks": [
                _check("db_connections", "Connections (peak)", values.get(MetricSignal.DB_CONNECTIONS), "count", DB_CONNECTIONS),
                _check("db_cpu", "CPU", values.get(MetricSignal.DB_CPU_PERCENT), "%", DB_CPU),
            ],
        },
        {
            "key": "cache",
            "label": "Cache",
            "checks": [
                _check("cache_memory", "Memory used", values.get(MetricSignal.CACHE_MEMORY_PERCENT), "%", CACHE_MEMORY),
                _check("cache_evictions", "Keys evicted", values.get(MetricSignal.CACHE_EVICTIONS), "count", CACHE_EVICTIONS),
            ],
        },
        {
            "key": "queues",
            "label": "Queues",
            "checks": [
                check
                for queue in queues
                for check in (
                    _check(f"queue_{queue}", f"{queue} waiting", values.get(queue_depth_signal(queue)), "count", QUEUE_DEPTH),
                    _check(
                        f"dead_letter_{queue}",
                        f"{queue} dead letters",
                        values.get(dead_letter_signal(queue)),
                        "count",
                        DEAD_LETTERS,
                    ),
                )
            ],
        },
    ]
    return cloud, [g for g in groups if g["checks"]]


def _own_checks(jobs: list[dict[str, Any]]) -> dict[str, Any]:
    """What ShipX checks itself, cloud metrics or not."""
    try:
        started = time.monotonic()
        execute_with_tenant(PLATFORM_TENANT_ID, "SELECT 1 AS ok")
        db = _check("db_round_trip", "Database round trip", round((time.monotonic() - started) * 1000, 1), "ms", DB_ROUND_TRIP)
    except Exception as exc:
        logger.warning("Database round-trip check failed: %s", type(exc).__name__)
        db = {**_check("db_round_trip", "Database round trip", None, "ms", None), "status": "critical", "detail": "Unreachable"}
    ping = _cache_probe.ping()
    cache = _check(
        "cache_ping",
        "Cache round trip",
        ping,
        "ms",
        None,
        None if ping is not None else "Unreachable. Rate limits and caches fall back to the database.",
    )
    if ping is None:
        cache["status"] = "warning"
    failing = [j for j in jobs if j["state"] == "failed"]
    late = [j for j in jobs if j["state"] == "late"]
    jobs_check = _check(
        "jobs",
        "Scheduled jobs",
        float(len(failing) + len(late)),
        "count",
        None,
        ", ".join(f"{j['label']} ({j['state']})" for j in [*failing, *late]) or None,
    )
    jobs_check["status"] = "critical" if failing else "warning" if late else "ok"
    return {"key": "shipx", "label": "ShipX checks", "checks": [db, cache, jobs_check]}


def system_status() -> dict[str, Any]:
    """The Operations status page: cloud metrics, ShipX's own checks and the providers that send."""
    cloud, groups = _cloud_groups()
    own = _own_checks(list_jobs()["jobs"])
    providers = provider_status()
    all_checks = [c for g in [own, *groups] for c in g["checks"]]
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "window_minutes": STATUS_WINDOW_MINUTES,
        "overall": _worst(all_checks),
        "cloud": cloud,
        "groups": [own, *groups],
        "providers": providers,
    }


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

_LAST_RUNS_SQL = """
    SELECT DISTINCT ON (job) job, id, status, trigger, started_at, finished_at, items_processed, failures, error_summary
    FROM job_run
    WHERE status IN ('succeeded', 'failed', 'running')
    ORDER BY job, started_at DESC
"""

_STATS_SQL = """
    SELECT job,
           COUNT(*) FILTER (WHERE status IN ('succeeded', 'failed')) AS runs,
           COUNT(*) FILTER (WHERE status = 'failed') AS failed,
           AVG(EXTRACT(EPOCH FROM finished_at - started_at)) FILTER (WHERE status = 'succeeded') AS avg_seconds
    FROM job_run
    WHERE started_at > NOW() - make_interval(days => %(days)s)
    GROUP BY job
"""

_LAST_SUCCESS_SQL = "SELECT job, MAX(started_at) AS at FROM job_run WHERE status = 'succeeded' GROUP BY job"

_OPEN_RUNS_SQL = """
    SELECT DISTINCT ON (jr.job) jr.job, jr.id, jr.status, jr.started_at, pu.name AS requested_by_name
    FROM job_run jr
    LEFT JOIN platform_user pu ON pu.id = jr.requested_by
    WHERE jr.status IN ('queued', 'running')
    ORDER BY jr.job, jr.started_at DESC
"""


def _seconds(started: datetime | None, finished: datetime | None) -> float | None:
    return round((finished - started).total_seconds(), 1) if started and finished else None


def _job_state(spec: JobSpec, last: dict[str, Any] | None, now: datetime) -> str:
    if last is None:
        return "never_run"
    if last["status"] == "running":
        return "running"
    if last["status"] == "failed":
        return "failed"
    if last["started_at"] < now - timedelta(minutes=2 * spec.expected_every_minutes):
        return "late"
    return "ok"


def list_jobs() -> dict[str, Any]:
    """Every scheduled job with its last run, last success, recent stats, state and any open console re-run."""
    now = datetime.now(UTC)
    last = {r["job"]: r for r in execute_with_tenant(PLATFORM_TENANT_ID, _LAST_RUNS_SQL)}
    stats = {r["job"]: r for r in execute_with_tenant(PLATFORM_TENANT_ID, _STATS_SQL, {"days": JOB_STATS_DAYS})}
    success = {r["job"]: r["at"] for r in execute_with_tenant(PLATFORM_TENANT_ID, _LAST_SUCCESS_SQL)}
    open_runs = {r["job"]: r for r in execute_with_tenant(PLATFORM_TENANT_ID, _OPEN_RUNS_SQL)}
    trigger_available = get_job_trigger() is not None
    jobs = []
    for spec in JOBS:
        run = last.get(spec.name)
        stat = stats.get(spec.name) or {}
        pending = prepo.find_open_approval(approvals.ApprovalAction.DATA_CLEANUP_RERUN, spec.name) if spec.rerunnable else None
        jobs.append(
            {
                "name": spec.name,
                "label": spec.label,
                "description": spec.description,
                "schedule": spec.schedule,
                "rerunnable": spec.rerunnable and trigger_available,
                "state": _job_state(spec, run, now),
                "last_run": None
                if run is None
                else {
                    "id": str(run["id"]),
                    "status": run["status"],
                    "trigger": run["trigger"],
                    "started_at": run["started_at"],
                    "finished_at": run["finished_at"],
                    "duration_seconds": _seconds(run["started_at"], run["finished_at"]),
                    "items_processed": run["items_processed"],
                    "failures": run["failures"],
                    "error_summary": run["error_summary"],
                },
                "last_success_at": success.get(spec.name),
                "runs_7d": int(stat.get("runs") or 0),
                "failed_7d": int(stat.get("failed") or 0),
                "avg_duration_seconds": round(float(stat["avg_seconds"]), 1) if stat.get("avg_seconds") is not None else None,
                "open_run": None
                if spec.name not in open_runs
                else {
                    "id": str(open_runs[spec.name]["id"]),
                    "status": open_runs[spec.name]["status"],
                    "started_at": open_runs[spec.name]["started_at"],
                    "requested_by_name": open_runs[spec.name]["requested_by_name"],
                },
                "pending_approval_id": str(pending["id"]) if pending else None,
            }
        )
    return {"jobs": jobs, "trigger_available": trigger_available, "stats_days": JOB_STATS_DAYS}


def list_job_runs(job: str, *, limit: int = 25, before: datetime | None = None) -> dict[str, Any]:
    """One job's runs, newest first, ``limit`` at a time; ``next_before`` pages on.

    Raises:
        ResourceNotFoundError: No such job.
    """
    if get_job(job) is None:
        raise ResourceNotFoundError("job", job)
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT jr.id, jr.status, jr.trigger, jr.started_at, jr.finished_at, jr.items_processed, jr.failures,
               jr.error_summary, jr.result, jr.request_id, pu.name AS requested_by_name
        FROM job_run jr
        LEFT JOIN platform_user pu ON pu.id = jr.requested_by
        WHERE jr.job = %(job)s AND (%(before)s::timestamptz IS NULL OR jr.started_at < %(before)s::timestamptz)
        ORDER BY jr.started_at DESC
        LIMIT %(limit)s
        """,
        {"job": job, "before": before, "limit": limit + 1},
    )
    runs = [
        {
            **{k: v for k, v in r.items() if k != "id"},
            "id": str(r["id"]),
            "duration_seconds": _seconds(r["started_at"], r["finished_at"]),
        }
        for r in rows[:limit]
    ]
    next_before = runs[-1]["started_at"] if len(rows) > limit else None
    return {"job": job, "runs": runs, "next_before": next_before}


def request_job_rerun(
    ctx: TenantContext, job: str, *, reason: str, confirm: str | None, ip_address: str | None = None
) -> dict[str, Any]:
    """Ask for an extra run of ``job`` now; a second admin approves (decision D4). Returns the protected outcome.

    Raises:
        ResourceNotFoundError: No such job.
        BusinessRuleViolationError: The job cannot be re-run from the console (``JOB_NOT_RERUNNABLE``), nothing here
            can start jobs (``JOB_TRIGGER_UNAVAILABLE``), or a run is already queued or running (``JOB_ALREADY_RUNNING``).
    """
    spec = get_job(job)
    if spec is None:
        raise ResourceNotFoundError("job", job)
    if not spec.rerunnable:
        raise BusinessRuleViolationError(f"{spec.label} cannot be run from the console", rule_id="JOB_NOT_RERUNNABLE")
    _assert_can_start(spec)
    protected = approvals.ProtectedAction(
        action=approvals.ApprovalAction.DATA_CLEANUP_RERUN,
        target_label=job,
        summary=f"Run {spec.label} now",
        confirm_text=job,
        payload={"job": job, "reason": reason, "requested_by": ctx.platform_user_id},
        reason=reason,
    )
    return approvals.request_protected_action(ctx, protected, confirm=confirm, ip_address=ip_address)


def _assert_can_start(spec: JobSpec) -> None:
    if get_job_trigger() is None:
        raise BusinessRuleViolationError(
            "This deployment has no way to start jobs from the console", rule_id="JOB_TRIGGER_UNAVAILABLE"
        )
    open_run = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT id FROM job_run WHERE job = %(job)s AND status IN ('queued', 'running') LIMIT 1",
        {"job": spec.name},
    )
    if open_run:
        raise BusinessRuleViolationError(f"{spec.label} is already running", rule_id="JOB_ALREADY_RUNNING")


def start_job_run(job: str, *, requested_by: str | None, actor_id: str, ip_address: str | None = None) -> dict[str, Any]:
    """Queue a manual run and start it through the job trigger (the approved re-run's executor).

    Raises:
        BusinessRuleViolationError: Not startable now (see :func:`request_job_rerun`), or the trigger refused
            (``JOB_START_FAILED``; the queued run is closed as failed with the reason).
    """
    spec = get_job(job)
    if spec is None or not spec.rerunnable:
        raise BusinessRuleViolationError(f"{job} cannot be run from the console", rule_id="JOB_NOT_RERUNNABLE")
    _assert_can_start(spec)
    trigger = get_job_trigger()
    if trigger is None:  # pragma: no cover - _assert_can_start refused already
        raise BusinessRuleViolationError("No job trigger", rule_id="JOB_TRIGGER_UNAVAILABLE")
    run = queue_manual_run(job, requested_by=requested_by)
    run_id = str(run["id"])
    try:
        trigger.start(job, run_id)
    except Exception as exc:
        logger.warning("Could not start %s: %s", job, type(exc).__name__)
        fail_queued_run(run_id, f"Could not start the job ({type(exc).__name__})")
        raise BusinessRuleViolationError(f"{spec.label} could not be started", rule_id="JOB_START_FAILED") from exc
    try:
        insert_platform_audit(
            action=PlatformAuditAction.JOB_RUN_STARTED,
            actor_id=actor_id,
            target_tenant_id=None,
            details={"job": job, "run_id": run_id},
            ip_address=ip_address,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for a job run: %s", type(exc).__name__)
    return {"job": job, "run_id": run_id, "status": "queued"}


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------

_DELIVERY_SQL = {
    "channels": """
        SELECT channel, status, SUM(count) AS count FROM notification_delivery_daily
        WHERE metric_date >= %(since)s GROUP BY channel, status
    """,
    "providers": """
        SELECT channel, provider, status, SUM(count) AS count FROM notification_delivery_daily
        WHERE metric_date >= %(since)s GROUP BY channel, provider, status
    """,
    "tenants": """
        SELECT d.tenant_id, t.company_name, t.slug,
               SUM(d.count) FILTER (WHERE d.status IN ('sent', 'delivered', 'read')) AS sent,
               SUM(d.count) FILTER (WHERE d.status = 'failed') AS failed,
               SUM(d.count) FILTER (WHERE d.status = 'suppressed') AS suppressed,
               SUM(d.count) AS total
        FROM notification_delivery_daily d JOIN tenant t ON t.id = d.tenant_id
        WHERE d.metric_date >= %(since)s
        GROUP BY d.tenant_id, t.company_name, t.slug
        ORDER BY failed DESC NULLS LAST, total DESC
        LIMIT 20
    """,
    "reasons": """
        SELECT channel, reason, SUM(count) AS count FROM notification_delivery_daily
        WHERE metric_date >= %(since)s AND status = 'failed' AND reason <> ''
        GROUP BY channel, reason ORDER BY count DESC LIMIT 10
    """,
    "daily": """
        SELECT metric_date, channel,
               SUM(count) FILTER (WHERE status IN ('sent', 'delivered', 'read')) AS sent,
               SUM(count) FILTER (WHERE status = 'failed') AS failed
        FROM notification_delivery_daily
        WHERE metric_date >= %(since)s GROUP BY metric_date, channel
    """,
    "freshness": "SELECT MAX(computed_at) AS at FROM notification_delivery_daily",
}


def _bucket(status: str) -> str:
    return "sent" if status in _SENT else status


def _rate(failed: int, total: int) -> float | None:
    return round(failed / total * 100, 2) if total else None


def delivery_summary(days: int) -> dict[str, Any]:
    """Delivery counts over the last ``days`` (today included).

    Raises:
        ValidationError: ``days`` is not one of 1, 7, 30, 90.
    """
    if days not in DELIVERY_WINDOWS:
        raise ValidationError("days must be 1, 7, 30 or 90", field_errors={"days": "1, 7, 30 or 90"})
    today = datetime.now(UTC).date()
    since = today - timedelta(days=days - 1)
    rows = {key: execute_with_tenant(PLATFORM_TENANT_ID, sql, {"since": since}) for key, sql in _DELIVERY_SQL.items()}
    costs = repo.get_platform_settings().get("notification_unit_costs") or {}

    channels: dict[str, dict[str, Any]] = {}
    for row in rows["channels"]:
        entry = channels.setdefault(
            row["channel"], {"channel": row["channel"], "sent": 0, "failed": 0, "suppressed": 0, "queued": 0}
        )
        entry[_bucket(row["status"])] = entry.get(_bucket(row["status"]), 0) + int(row["count"])
    for entry in channels.values():
        entry["failure_rate"] = _rate(entry["failed"], entry["sent"] + entry["failed"])
        unit = costs.get(entry["channel"]) if isinstance(costs, dict) else None
        entry["unit_cost_usd"] = unit
        entry["estimated_cost_usd"] = round(entry["sent"] * float(unit), 2) if unit is not None else None

    providers: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows["providers"]:
        key = (row["channel"], row["provider"])
        entry = providers.setdefault(
            key, {"channel": key[0], "provider": key[1] or None, "sent": 0, "failed": 0, "suppressed": 0, "queued": 0}
        )
        entry[_bucket(row["status"])] = entry.get(_bucket(row["status"]), 0) + int(row["count"])

    series: dict[date, dict[str, Any]] = {
        since + timedelta(days=n): {"date": (since + timedelta(days=n)).isoformat(), "sent": 0, "failed": 0} for n in range(days)
    }
    for row in rows["daily"]:
        point = series.get(row["metric_date"])
        if point is not None:
            point["sent"] += int(row["sent"] or 0)
            point["failed"] += int(row["failed"] or 0)

    return {
        "days": days,
        "since": since.isoformat(),
        "computed_at": rows["freshness"][0]["at"] if rows["freshness"] else None,
        "channels": sorted(channels.values(), key=lambda e: e["channel"]),
        "providers": sorted(providers.values(), key=lambda e: (e["channel"], e["provider"] or "")),
        "tenants": [
            {
                "tenant_id": str(r["tenant_id"]),
                "company_name": r["company_name"],
                "slug": r["slug"],
                "sent": int(r["sent"] or 0),
                "failed": int(r["failed"] or 0),
                "suppressed": int(r["suppressed"] or 0),
                "failure_rate": _rate(int(r["failed"] or 0), int(r["sent"] or 0) + int(r["failed"] or 0)),
            }
            for r in rows["tenants"]
        ],
        "reasons": [{"channel": r["channel"], "reason": r["reason"], "count": int(r["count"])} for r in rows["reasons"]],
        "daily": list(series.values()),
    }
