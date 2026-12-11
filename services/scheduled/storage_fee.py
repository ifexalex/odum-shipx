"""Storage Fee Accrual — runs daily at 00:00 UTC.

BR-SF-001 / BR-SF-002 / BR-SF-003:
  For each tenant with storage_fee.enabled = true:
    For each live release_note past the grace period:
      Charge daily_fee_per_carton_ngn × unreleased carton count.
      The grace period runs from the first note of a split/reissue chain, so a
      reissue never restarts it, and an expired note that was reissued is not
      billed: its uncollected cartons are on the reissued note (journey audit CU-02).
      Insert storage_fee_log (idempotent via UNIQUE(billing_id, accrual_date)).
      Add fee to billing.total_ngn.
      Publish StorageFeeAccrued event.
      On an invoice's first storage charge, tell the customer the daily charge and their new balance
      (``storage_fees_started``, journey audit CU-14).
"""

import logging
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from shared.billing_money import adjust_billing
from shared.customer_notifications import notify_customer
from shared.db import execute_with_tenant, execute_write_with_tenant, tenant_transaction
from shared.events import publish_event
from shared.job_runs import tracked_job
from shared.logging_config import bind_log_context, clear_log_context, setup_logging
from shared.observability import init_tracing, record_failure
from shared.tenant_context import PLATFORM_TENANT_ID

setup_logging()
init_tracing()

logger = logging.getLogger(__name__)

_DEFAULT_GRACE_PERIOD = 14
_DEFAULT_DAILY_RATE_NGN = Decimal("500")


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


@tracked_job("storage_fee")
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    clear_log_context()
    bind_log_context(request_id=getattr(context, "aws_request_id", None))
    tenants = _get_active_tenants()
    processed = skipped = errors = 0

    for tenant in tenants:
        tenant_id = str(tenant["id"])
        bind_log_context(tenant_id=tenant_id)
        tier = tenant.get("subscription_tier")
        if tier:
            from shared.tier_limits import has_tier_feature

            if not has_tier_feature(str(tier), "automated_storage_fees"):
                skipped += 1
                continue
        try:
            fees_accrued = _process_tenant(tenant_id)
            processed += 1
            if fees_accrued:
                logger.info(
                    "Storage fee accrual complete",
                    extra={"tenant_id": tenant_id, "fees_accrued": fees_accrued},
                )
        except Exception:
            logger.exception("Storage fee accrual failed for tenant %s", tenant_id)
            record_failure("scheduled_job_step")
            errors += 1

    logger.info(
        "Storage fee job done: processed=%d skipped=%d errors=%d",
        processed,
        skipped,
        errors,
    )
    return {"processed": processed, "skipped": skipped, "errors": errors}


# ---------------------------------------------------------------------------
# Per-tenant processing
# ---------------------------------------------------------------------------


def _process_tenant(tenant_id: str) -> int:
    today = datetime.now(UTC).date()
    config = _get_storage_fee_config(tenant_id, as_of_date=today)
    if not config.get("enabled"):
        return 0

    grace_period = int(config.get("grace_period_days", _DEFAULT_GRACE_PERIOD))
    daily_rate = Decimal(str(config.get("daily_fee_per_carton_ngn", _DEFAULT_DAILY_RATE_NGN)))

    active_notes = _get_active_release_notes(tenant_id)
    fees_accrued = 0

    # Group notes by billing_id so split release notes on the same invoice do not
    # shadow each other under UNIQUE(billing_id, accrual_date).
    notes_by_billing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for note in active_notes:
        notes_by_billing[str(note["billing_id"])].append(note)

    for billing_id, billing_notes in notes_by_billing.items():
        if len(billing_notes) == 1:
            note = billing_notes[0]
            try:
                accrued = _accrue_for_note(tenant_id, note, grace_period, daily_rate, today)
                fees_accrued += 1 if accrued else 0
            except Exception:
                logger.exception(
                    "Storage fee error for release_note %s",
                    note["id"],
                    extra={"tenant_id": tenant_id},
                )
                record_failure("scheduled_job_step")
        else:
            try:
                overdue_notes = [n for n in billing_notes if (today - _storage_start(n)).days > grace_period]
                if not overdue_notes:
                    continue
                total_cartons = sum(int(n["total_cartons"]) for n in overdue_notes)
                total_picked = sum(_sum_cartons_picked(tenant_id, str(n["id"])) for n in overdue_notes)
                oldest = min(overdue_notes, key=_storage_start)
                combined_note = {
                    **oldest,
                    "total_cartons": total_cartons,
                    "_precomputed_picked": total_picked,
                }
                accrued = _accrue_for_note(tenant_id, combined_note, grace_period, daily_rate, today)
                fees_accrued += 1 if accrued else 0
            except Exception:
                logger.exception(
                    "Storage fee error for billing %s",
                    billing_id,
                    extra={"tenant_id": tenant_id},
                )
                record_failure("scheduled_job_step")

    return fees_accrued


def _accrue_for_note(
    tenant_id: str,
    note: dict[str, Any],
    grace_period: int,
    daily_rate: Decimal,
    today: date,
) -> bool:
    """Accrue one day's storage fee for a release note, if applicable.

    Returns True if a fee was inserted, False otherwise.
    """
    days_since = (today - _storage_start(note)).days
    if days_since <= grace_period:
        return False

    note_id = str(note["id"])
    billing_id = str(note["billing_id"])

    cartons_picked = (
        int(note["_precomputed_picked"]) if "_precomputed_picked" in note else _sum_cartons_picked(tenant_id, note_id)
    )
    unreleased = note["total_cartons"] - cartons_picked
    if unreleased <= 0:
        return False

    fee = unreleased * daily_rate
    day_number = days_since - grace_period

    # The fee-log row and the invoice total move together: if the invoice update
    # fails the log row rolls back with it, so the unique (billing, date) key never
    # blocks a retry and a fee is never logged without being charged. The status is
    # recomputed, so a 'paid' invoice that takes a fee becomes 'partially_paid'.
    with tenant_transaction(tenant_id):
        inserted = execute_write_with_tenant(
            tenant_id,
            """
            INSERT INTO storage_fee_log (
                tenant_id, billing_id, customer_id, container_id,
                accrual_date, cartons_in_storage, daily_rate_ngn, amount_ngn,
                grace_period_days, days_in_storage
            ) VALUES (
                %(tenant_id)s, %(billing_id)s, %(customer_id)s, %(container_id)s,
                %(accrual_date)s, %(cartons_in_storage)s, %(daily_rate_ngn)s, %(amount_ngn)s,
                %(grace_period_days)s, %(days_in_storage)s
            )
            ON CONFLICT (billing_id, accrual_date) DO NOTHING
            RETURNING id
            """,
            {
                "tenant_id": tenant_id,
                "billing_id": billing_id,
                "customer_id": str(note["customer_id"]),
                "container_id": str(note["container_id"]),
                "accrual_date": today,
                "cartons_in_storage": unreleased,
                "daily_rate_ngn": daily_rate,
                "amount_ngn": fee,
                "grace_period_days": grace_period,
                "days_in_storage": day_number,
            },
        )
        if not inserted:
            # Conflict — fee already accrued today for this billing
            return False
        updated = adjust_billing(tenant_id, billing_id, fee)
        if updated is None:
            raise RuntimeError(f"billing {billing_id} not found in tenant while accruing a storage fee")
        first_charge = not _has_earlier_storage_charge(tenant_id, billing_id, today)

    publish_event(
        source="logistics.scheduled",
        detail_type="StorageFeeAccrued",
        tenant_id=tenant_id,
        payload={
            "release_note_id": str(note["id"]),
            "billing_id": billing_id,
            "customer_id": str(note["customer_id"]),
            "accrual_date": str(today),
            "cartons_in_storage": unreleased,
            "daily_rate_ngn": str(daily_rate),
            "amount_ngn": str(fee),
            "day_number": day_number,
        },
    )

    if first_charge:
        _notify_storage_fees_started(tenant_id, note, billing_id, unreleased, fee, updated.get("balance_ngn"))

    logger.info(
        "Storage fee accrued: billing=%s date=%s cartons=%d fee=%s",
        billing_id,
        today,
        unreleased,
        fee,
        extra={"tenant_id": tenant_id},
    )
    return True


def _notify_storage_fees_started(
    tenant_id: str,
    note: dict[str, Any],
    billing_id: str,
    cartons: int,
    daily_charge: Decimal,
    balance_ngn: Any,
) -> None:
    """Tell the customer their free storage ended: the daily charge and the invoice's new balance (CU-14). Never raises."""
    amount = f"{daily_charge:,.2f}"
    balance = f"{Decimal(str(balance_ngn or 0)):,.2f}"
    reference = str(note.get("reference_number") or "")
    notify_customer(
        tenant_id,
        str(note["customer_id"]),
        "storage_fees_started",
        "",
        {"reference_number": reference, "carton_count": cartons, "amount_ngn": amount, "balance_ngn": balance},
        bell_title="Storage fees have started",
        bell_body=(
            f"Free storage for release note {reference} has ended. Your {cartons} uncollected cartons now cost "
            f"NGN {amount} a day. Balance due: NGN {balance}."
        ),
        bell_title_zh="仓储费已开始计收",
        bell_body_zh=(
            f"提货单 {reference} 的免费仓储已结束。您未提取的 {cartons} 件货物现每天收费 NGN {amount}。应付余额：NGN {balance}。"
        ),
        entity_type="billing",
        entity_id=billing_id,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _has_earlier_storage_charge(tenant_id: str, billing_id: str, today: date) -> bool:
    """Whether the invoice was charged storage before ``today`` (waived charges count: the customer was told then)."""
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT 1 FROM storage_fee_log
        WHERE tenant_id = %s AND billing_id = %s AND accrual_date < %s
        LIMIT 1
        """,
        (tenant_id, billing_id, today),
    )
    return bool(rows)


def _get_active_tenants() -> list[dict[str, Any]]:
    return execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT id, subscription_tier FROM tenant WHERE status = 'active'",
    )


def _get_storage_fee_config(tenant_id: str, as_of_date: date | None = None) -> dict[str, Any]:
    from shared.tenant_policies import resolve_policy_for_date

    return resolve_policy_for_date(tenant_id, "storage_fee", as_of_date=as_of_date)


def _storage_start(note: dict[str, Any]) -> date:
    """The day a note's cartons started their free-storage period.

    ``storage_started_at`` is the first note of the note's split/reissue chain; a row
    without it (older callers, tests) falls back to the note's own ``created_at``.
    """
    started = note.get("storage_started_at") or note["created_at"]
    return started.date() if isinstance(started, datetime) else started


def _get_active_release_notes(tenant_id: str) -> list[dict[str, Any]]:
    """The notes whose uncollected cartons are still in the warehouse, with their chain's start.

    An expired note that has been reissued is left out: the reissue carries its
    uncollected cartons, and pickups are recorded against the reissue, so billing
    both charged those cartons twice and then kept charging the parent after the
    goods were collected (journey audit CU-02). A reissue is told apart from a split
    child by date: a split needs an unexpired parent, so it is created on or before
    the parent's ``valid_until``; a reissue needs an expired one, so it comes after.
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
        SELECT rn.id, rn.billing_id, rn.customer_id, rn.container_id, rn.reference_number,
               rn.total_cartons, rn.created_at,
               COALESCE(chain.storage_started_at, rn.created_at) AS storage_started_at
        FROM release_note rn
        JOIN billing b
          ON b.id = rn.billing_id AND b.tenant_id = rn.tenant_id
        LEFT JOIN chain ON chain.id = rn.id
        WHERE rn.tenant_id = %(tenant_id)s
          AND rn.status IN ('active', 'expired')
          AND b.status NOT IN ('cancelled', 'waived')
          AND NOT EXISTS (
              SELECT 1 FROM carryover_ledger co
              WHERE co.tenant_id = b.tenant_id
                AND co.source_billing_id = b.id
                AND co.status = 'applied'
          )
          AND NOT (
              rn.status = 'expired'
              AND EXISTS (
                  SELECT 1 FROM release_note reissue
                  WHERE reissue.tenant_id = rn.tenant_id
                    AND reissue.parent_release_note_id = rn.id
                    AND reissue.status <> 'cancelled'
                    AND (
                        rn.valid_until IS NULL
                        OR (reissue.created_at AT TIME ZONE 'UTC')::date > rn.valid_until
                    )
              )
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
