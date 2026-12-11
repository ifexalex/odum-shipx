"""Storage Reminders — runs daily at 08:00 UTC.

For each tenant with storage_fee.enabled = true:
  For each active release_note with unreleased cartons:
    days_since = (today - storage start).days
    if days_since == the first reminder day:
      Send "goods ready for pickup, X days free storage remaining"
    if days_since == grace_period_days (the last free day; fees accrue from the next day):
      Send "free storage ends today, fees begin tomorrow"

The reminder days follow the grace period (journey audit CU-18): see ``reminder_schedule``.
"""

import logging
from datetime import UTC, date, datetime
from typing import Any

from shared.db import execute_with_tenant
from shared.job_runs import tracked_job
from shared.logging_config import bind_log_context, clear_log_context, setup_logging
from shared.notifications import enqueue_notification
from shared.observability import init_tracing, record_failure
from shared.tenant_context import PLATFORM_TENANT_ID

setup_logging()
init_tracing()

logger = logging.getLogger(__name__)

_DEFAULT_FIRST_REMINDER = 7
_DEFAULT_GRACE_PERIOD = 14


def reminder_schedule(grace_period: int, first_configured: int) -> tuple[int | None, int | None]:
    """The days after storage starts on which the first and final reminders go, or ``None`` for one not sent.

    Storage fees accrue once more than ``grace_period`` days have passed (``storage_fee._accrue_for_note``), so the
    last free day is ``grace_period`` and the final reminder ("fees begin tomorrow") goes that day. The first reminder
    is the tenant's configured day when it falls before the final one, otherwise halfway through the grace period.
    With no grace period there is no free storage to remind about, and with one day there is room only for the final.

    Args:
        grace_period: Free storage days (``storage_fee.grace_period_days``).
        first_configured: The tenant's ``reminder_days.storage_first_reminder``.

    Returns:
        ``(first_day, final_day)``.
    """
    if grace_period < 1:
        return None, None
    first = first_configured if 1 <= first_configured < grace_period else grace_period // 2
    return (first if 1 <= first < grace_period else None), grace_period


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


@tracked_job("storage_reminders")
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    clear_log_context()
    bind_log_context(request_id=getattr(context, "aws_request_id", None))
    tenants = _get_active_tenants()
    sent = errors = 0

    for tenant in tenants:
        tenant_id = str(tenant["id"])
        bind_log_context(tenant_id=tenant_id)
        tier = tenant.get("subscription_tier")
        if tier:
            from shared.tier_limits import has_tier_feature

            if not has_tier_feature(str(tier), "automated_storage_fees"):
                continue
        try:
            count = _process_tenant(tenant_id)
            sent += count
        except Exception:
            logger.exception("Storage reminders failed for tenant %s", tenant_id)
            record_failure("scheduled_job_step")
            errors += 1

    logger.info(
        "Storage reminders job done: sent=%d errors=%d",
        sent,
        errors,
    )
    return {"sent": sent, "errors": errors}


# ---------------------------------------------------------------------------
# Per-tenant processing
# ---------------------------------------------------------------------------


def _process_tenant(tenant_id: str) -> int:
    storage_config = _get_storage_fee_config(tenant_id)
    if not storage_config.get("enabled"):
        return 0

    reminder_config = _get_reminder_config(tenant_id)
    grace_period = int(storage_config.get("grace_period_days", _DEFAULT_GRACE_PERIOD))
    first_reminder_day, final_reminder_day = reminder_schedule(
        grace_period, int(reminder_config.get("storage_first_reminder", _DEFAULT_FIRST_REMINDER))
    )
    if final_reminder_day is None:
        return 0
    today = datetime.now(UTC).date()

    active_notes = _get_active_release_notes(tenant_id)
    sent = 0

    for note in active_notes:
        try:
            sent += _maybe_send_reminder(
                tenant_id,
                note,
                today,
                first_reminder_day,
                final_reminder_day,
                grace_period,
            )
        except Exception:
            logger.exception(
                "Reminder error for release_note %s",
                note["id"],
                extra={"tenant_id": tenant_id},
            )
            record_failure("scheduled_job_step")

    return sent


def _maybe_send_reminder(
    tenant_id: str,
    note: dict[str, Any],
    today: date,
    first_reminder_day: int | None,
    final_reminder_day: int,
    grace_period: int,
) -> int:
    started = note.get("storage_started_at") or note["created_at"]
    created_date = started.date() if hasattr(started, "date") else started
    days_since = (today - created_date).days

    if days_since not in (first_reminder_day, final_reminder_day):
        return 0

    note_id = str(note["id"])
    cartons_picked = _sum_cartons_picked(tenant_id, note_id)
    unreleased = note["total_cartons"] - cartons_picked
    if unreleased <= 0:
        return 0

    days_remaining = grace_period - days_since
    customer = _get_customer_contact(tenant_id, str(note["customer_id"]))
    if not customer:
        return 0

    if days_since == first_reminder_day:
        template_id = "storage_first_reminder"
        template_vars = {
            "reference_number": note.get("reference_number", ""),
            "carton_count": unreleased,
            "days_remaining": max(days_remaining, 0),
        }
    else:  # final reminder
        template_id = "storage_final_reminder"
        template_vars = {
            "reference_number": note.get("reference_number", ""),
            "carton_count": unreleased,
        }

    sent = 0
    locale = customer.get("locale", "en")

    if customer.get("phone"):
        try:
            enqueue_notification(
                tenant_id=tenant_id,
                channel="sms",
                recipient=customer["phone"],
                template_id=template_id,
                template_vars=template_vars,
                locale=locale,
                customer_id=str(note["customer_id"]),
            )
            sent += 1
        except Exception:
            logger.warning(
                "Failed to enqueue SMS reminder for note %s",
                note_id,
                extra={"tenant_id": tenant_id},
            )

    if customer.get("email"):
        try:
            enqueue_notification(
                tenant_id=tenant_id,
                channel="email",
                recipient=customer["email"],
                template_id=template_id,
                template_vars=template_vars,
                locale=locale,
                customer_id=str(note["customer_id"]),
            )
            sent += 1
        except Exception:
            logger.warning(
                "Failed to enqueue email reminder for note %s",
                note_id,
                extra={"tenant_id": tenant_id},
            )

    if sent:
        logger.info(
            "Storage reminder sent: note=%s days=%d type=%s",
            note_id,
            days_since,
            template_id,
            extra={"tenant_id": tenant_id},
        )

    return sent


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_active_tenants() -> list[dict[str, Any]]:
    return execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT id, subscription_tier FROM tenant WHERE status = 'active'",
    )


def _get_storage_fee_config(tenant_id: str, as_of_date: date | None = None) -> dict[str, Any]:
    from shared.tenant_policies import resolve_policy_for_date

    return resolve_policy_for_date(tenant_id, "storage_fee", as_of_date=as_of_date)


def _get_reminder_config(tenant_id: str, as_of_date: date | None = None) -> dict[str, Any]:
    from shared.tenant_policies import resolve_policy_for_date

    return resolve_policy_for_date(tenant_id, "reminder_days", as_of_date=as_of_date)


def _get_active_release_notes(tenant_id: str) -> list[dict[str, Any]]:
    """Active release notes eligible for free-storage reminders, carrying their chain's start date.

    Matches ``storage_fee._get_active_release_notes`` so a reissued note never restarts the free-storage countdown
    (journey audit CU-02), and invoices whose debt was carried over are excluded.
    """
    return execute_with_tenant(
        tenant_id,
        """
        WITH RECURSIVE chain AS (
            SELECT id, created_at AS storage_started_at
            FROM release_note
            WHERE tenant_id = %(tenant_id)s AND parent_release_note_id IS NULL
            UNION ALL
            SELECT child.id, chain.storage_started_at
            FROM release_note child
            JOIN chain ON child.parent_release_note_id = chain.id
            WHERE child.tenant_id = %(tenant_id)s
        )
        SELECT rn.id, rn.customer_id, rn.reference_number, rn.total_cartons, rn.created_at,
               COALESCE(chain.storage_started_at, rn.created_at) AS storage_started_at
        FROM release_note rn
        JOIN billing b
          ON b.id = rn.billing_id AND b.tenant_id = rn.tenant_id
        LEFT JOIN chain ON chain.id = rn.id
        WHERE rn.tenant_id = %(tenant_id)s
          AND rn.status = 'active'
          AND b.status NOT IN ('cancelled', 'waived')
          AND NOT EXISTS (
              SELECT 1 FROM carryover_ledger co
              WHERE co.tenant_id = b.tenant_id
                AND co.source_billing_id = b.id
                AND co.status = 'applied'
          )
        """,
        {"tenant_id": tenant_id},
    )


def _sum_cartons_picked(tenant_id: str, release_note_id: str) -> int:
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT COALESCE(SUM(cartons_count), 0) AS total_picked
        FROM pickup_record
        WHERE tenant_id = %s AND release_note_id = %s
        """,
        (tenant_id, release_note_id),
    )
    return int(rows[0]["total_picked"]) if rows else 0


def _get_customer_contact(tenant_id: str, customer_id: str) -> dict[str, Any] | None:
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT id, email, phone, locale
        FROM customer
        WHERE tenant_id = %s AND id = %s AND anonymised_at IS NULL
        LIMIT 1
        """,
        (tenant_id, customer_id),
    )
    return rows[0] if rows else None
