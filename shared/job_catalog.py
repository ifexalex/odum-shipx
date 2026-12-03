"""The scheduled jobs, in one list (platform audit Phase 3a, C-17).

Every scheduled job is named here once, with its cadence. Three things read the list:

* ``services/scheduled/run.py``, the Azure Container App Jobs entry point, accepts exactly these names.
* The Operations page (``services/tenant_management/operations.py``) shows each job, its schedule and whether its
  last run is overdue.
* ``tests/unit/test_job_catalog.py`` checks that the AWS EventBridge rules, the AWS Lambda configs and the Azure job
  schedules each name every job here, so a job can no longer exist in code with nothing to run it (``webhook_retry``
  and ``scheduled_reports`` had no schedule on either cloud until 2026-11-29).

``expected_every_minutes`` is the gap between scheduled runs. A job whose last run started more than twice that long
ago is reported late.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class JobSpec:
    """One scheduled job.

    Attributes:
        name: The job's id: the ``services.scheduled`` module name and the ``job_run.job`` value.
        label: What the console calls it.
        description: One line on what a run does.
        schedule: When it runs, in words (the clouds hold the cron expressions).
        expected_every_minutes: Minutes between scheduled runs.
        rerunnable: Whether a platform admin may start an extra run from the console (with a second admin's approval).
    """

    name: str
    label: str
    description: str
    schedule: str
    expected_every_minutes: int
    rerunnable: bool = False


JOBS: tuple[JobSpec, ...] = (
    JobSpec(
        "data_cleanup",
        "Data cleanup",
        "Deletes the data of tenants offboarded over 90 days ago (once exported) and security events over 180 days old.",
        "Daily at 02:00 UTC",
        24 * 60,
        rerunnable=True,
    ),
    JobSpec(
        "dispute_escalation",
        "Dispute escalation",
        "Escalates CBM disputes left under review past the tenant's escalation days.",
        "Every 6 hours",
        6 * 60,
    ),
    JobSpec(
        "offboarding_export",
        "Offboarding export",
        "Builds the data archive for each tenant that asked for one.",
        "Hourly",
        60,
    ),
    JobSpec(
        "platform_approvals",
        "Platform approvals",
        "Runs due scheduled approvals and suspensions, expires undecided requests and records lapsed limit overrides.",
        "Every 15 minutes",
        15,
    ),
    JobSpec(
        "release_expiry",
        "Release-note expiry",
        "Expires active release notes past their valid-until date.",
        "Daily at 00:00 UTC",
        24 * 60,
    ),
    JobSpec(
        "scheduled_reports",
        "Scheduled reports",
        "Emails the weekly and monthly report digests tenants have set up.",
        "Daily at 07:00 UTC",
        24 * 60,
    ),
    JobSpec(
        "sla_check",
        "SLA check",
        "Records CBM disputes left unacknowledged for over 24 hours as SLA breaches.",
        "Every 4 hours",
        4 * 60,
    ),
    JobSpec(
        "storage_fee",
        "Storage fees",
        "Charges daily storage fees on release notes past their grace period.",
        "Daily at 00:00 UTC",
        24 * 60,
    ),
    JobSpec(
        "storage_reminders",
        "Storage reminders",
        "Reminds customers whose release notes still have cartons in storage.",
        "Daily at 08:00 UTC",
        24 * 60,
    ),
    JobSpec(
        "subscription_billing",
        "Trials and dunning",
        "Sends trial and overdue-invoice reminders, ends expired trials and proposes non-payment suspensions.",
        "Hourly, at 50 minutes past",
        60,
    ),
    JobSpec(
        "usage_aggregation",
        "Usage aggregation",
        "Rolls up metered usage, daily tenant metrics, delivery counts and health scores.",
        "Hourly",
        60,
    ),
    JobSpec(
        "webhook_retry",
        "Webhook retry",
        "Redelivers tenant webhooks that failed, with backoff.",
        "Every 5 minutes",
        5,
    ),
)

JOB_NAMES: tuple[str, ...] = tuple(job.name for job in JOBS)
_BY_NAME = {job.name: job for job in JOBS}


def get_job(name: str) -> JobSpec | None:
    """Return the job called ``name``, or None."""
    return _BY_NAME.get(name)
