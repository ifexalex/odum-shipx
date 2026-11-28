"""Deeper tenant reports with previous-period deltas (TC-18) and scheduled report digests (TC-19)."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from shared.audit import log_audit
from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import ResourceNotFoundError, ValidationError
from shared.tenant_context import PLATFORM_TENANT_ID

from .models import CreateScheduledReportRequest, UpdateScheduledReportRequest

logger = logging.getLogger(__name__)

ALLOWED_REPORT_KINDS: frozenset[str] = frozenset({"receivables", "sla", "team", "claims_refunds", "storage_fees"})


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def _parse_period(created_after: str | None, created_before: str | None) -> tuple[datetime, datetime, datetime, datetime]:
    """Compute equal-length (current_start, current_end, prev_start, prev_end) windows in UTC."""
    now = datetime.now(UTC)
    if created_before:
        try:
            end_d = date.fromisoformat(created_before[:10])
            curr_end = datetime(end_d.year, end_d.month, end_d.day, 23, 59, 59, tzinfo=UTC)
        except ValueError as exc:
            raise ValidationError("Invalid created_before date; use YYYY-MM-DD.") from exc
    else:
        curr_end = now

    if created_after:
        try:
            start_d = date.fromisoformat(created_after[:10])
            curr_start = datetime(start_d.year, start_d.month, start_d.day, 0, 0, 0, tzinfo=UTC)
        except ValueError as exc:
            raise ValidationError("Invalid created_after date; use YYYY-MM-DD.") from exc
    else:
        curr_start = curr_end - timedelta(days=30)

    if curr_start > curr_end:
        curr_start, curr_end = curr_end - timedelta(days=30), curr_end

    span = max(curr_end - curr_start, timedelta(days=1))
    prev_end = curr_start
    prev_start = prev_end - span
    return curr_start, curr_end, prev_start, prev_end


def _metric(key: str, label: str, current: float | int | Decimal, previous: float | int | Decimal, unit: str) -> dict[str, Any]:
    curr_f = float(current or 0)
    prev_f = float(previous or 0)
    delta = curr_f - prev_f
    delta_pct: float | None = None
    if prev_f > 0:
        delta_pct = round((delta / prev_f) * 100.0, 1)
    elif curr_f == 0:
        delta_pct = 0.0
    return {
        "key": key,
        "label": label,
        "current": round(curr_f, 2) if unit in ("ngn", "pct", "hours") else int(round(curr_f)),
        "previous": round(prev_f, 2) if unit in ("ngn", "pct", "hours") else int(round(prev_f)),
        "delta": round(delta, 2) if unit in ("ngn", "pct", "hours") else int(round(delta)),
        "delta_pct": delta_pct,
        "unit": unit,
    }


def _receivables_report(
    tenant_id: str,
    curr_start: datetime,
    curr_end: datetime,
    prev_start: datetime,
    prev_end: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    def _window(start: datetime, end: datetime) -> dict[str, Decimal]:
        b_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT
                COALESCE(SUM(total_ngn), 0) AS billed,
                COALESCE(SUM(GREATEST(balance_ngn, 0)) FILTER (
                    WHERE status NOT IN ('cancelled', 'waived', 'paid', 'overpaid')
                ), 0) AS open_balance
            FROM billing
            WHERE tenant_id = %s
              AND status NOT IN ('cancelled', 'waived')
              AND created_at >= %s AND created_at <= %s
            """,
            (tenant_id, start, end),
        )
        p_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT COALESCE(SUM(amount_ngn), 0) AS collected
            FROM payment_record
            WHERE tenant_id = %s AND created_at >= %s AND created_at <= %s
            """,
            (tenant_id, start, end),
        )
        c_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT COALESCE(SUM(carryover_amount_ngn), 0) AS credit_issued
            FROM carryover_ledger
            WHERE tenant_id = %s AND created_at >= %s AND created_at <= %s
            """,
            (tenant_id, start, end),
        )
        billed = Decimal(str((b_rows[0] if b_rows else {}).get("billed") or "0"))
        open_bal = Decimal(str((b_rows[0] if b_rows else {}).get("open_balance") or "0"))
        collected = Decimal(str((p_rows[0] if p_rows else {}).get("collected") or "0"))
        credit_issued = Decimal(str((c_rows[0] if c_rows else {}).get("credit_issued") or "0"))
        rate = (collected / billed * Decimal("100")) if billed > 0 else Decimal("0")
        return {
            "billed": billed,
            "collected": collected,
            "open_balance": open_bal,
            "credit_issued": credit_issued,
            "collection_rate": rate,
        }

    curr = _window(curr_start, curr_end)
    prev = _window(prev_start, prev_end)
    metrics = [
        _metric("billed_ngn", "Billed", curr["billed"], prev["billed"], "ngn"),
        _metric("collected_ngn", "Collected", curr["collected"], prev["collected"], "ngn"),
        _metric("open_balance_ngn", "Unpaid from period", curr["open_balance"], prev["open_balance"], "ngn"),
        _metric("credit_issued_ngn", "Released on credit", curr["credit_issued"], prev["credit_issued"], "ngn"),
        _metric("collection_rate_pct", "Collection rate", curr["collection_rate"], prev["collection_rate"], "pct"),
    ]

    top_open = execute_with_tenant(
        tenant_id,
        """
        SELECT c.id AS customer_id,
               c.name AS customer_name,
               COUNT(b.id) AS invoice_count,
               COALESCE(SUM(GREATEST(b.balance_ngn, 0)), 0) AS open_ngn
        FROM billing b
        JOIN customer c ON c.id = b.customer_id AND c.tenant_id = b.tenant_id
        WHERE b.tenant_id = %s
          AND b.status NOT IN ('cancelled', 'waived', 'paid', 'overpaid')
          AND b.balance_ngn > 0.01
        GROUP BY c.id, c.name
        ORDER BY open_ngn DESC
        LIMIT 25
        """,
        (tenant_id,),
    )
    rows = [
        {
            "customer_id": str(r["customer_id"]),
            "customer_name": r.get("customer_name") or "Unknown",
            "invoice_count": int(r.get("invoice_count") or 0),
            "open_ngn": str(Decimal(str(r.get("open_ngn") or "0"))),
        }
        for r in top_open
    ]
    return metrics, rows


def _sla_report(
    tenant_id: str,
    curr_start: datetime,
    curr_end: datetime,
    prev_start: datetime,
    prev_end: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    def _window(start: datetime, end: datetime) -> dict[str, float]:
        d_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT
                COUNT(*) AS filed,
                COUNT(*) FILTER (WHERE status IN ('resolved_adjusted', 'resolved_no_change', 'resolved', 'closed')) AS resolved,
                COUNT(*) FILTER (
                    WHERE status IN ('resolved_adjusted', 'resolved_no_change', 'resolved', 'closed')
                      AND EXTRACT(EPOCH FROM (updated_at - created_at)) <= 7 * 86400
                ) AS resolved_within_sla,
                COALESCE(AVG(
                    EXTRACT(EPOCH FROM (updated_at - created_at)) / 3600.0
                ) FILTER (WHERE status IN ('resolved_adjusted', 'resolved_no_change', 'resolved', 'closed')), 0) AS avg_hours
            FROM cbm_dispute
            WHERE tenant_id = %s AND created_at >= %s AND created_at <= %s
            """,
            (tenant_id, start, end),
        )
        r = d_rows[0] if d_rows else {}
        filed = int(r.get("filed") or 0)
        resolved = int(r.get("resolved") or 0)
        within = int(r.get("resolved_within_sla") or 0)
        sla_pct = (within / resolved * 100.0) if resolved > 0 else 100.0
        return {
            "filed": float(filed),
            "resolved": float(resolved),
            "sla_pct": sla_pct,
            "avg_hours": float(r.get("avg_hours") or 0.0),
        }

    curr = _window(curr_start, curr_end)
    prev = _window(prev_start, prev_end)
    metrics = [
        _metric("disputes_filed", "CBM disputes filed", curr["filed"], prev["filed"], "count"),
        _metric("disputes_resolved", "Disputes resolved", curr["resolved"], prev["resolved"], "count"),
        _metric("dispute_sla_pct", "Resolved within 7-day SLA", curr["sla_pct"], prev["sla_pct"], "pct"),
        _metric("avg_resolution_hours", "Avg resolution time", curr["avg_hours"], prev["avg_hours"], "hours"),
    ]

    recent = execute_with_tenant(
        tenant_id,
        """
        SELECT d.id,
               d.status,
               d.created_at,
               d.updated_at,
               ROUND(EXTRACT(EPOCH FROM (COALESCE(d.updated_at, NOW()) - d.created_at)) / 3600.0, 1) AS elapsed_hours,
               c.name AS customer_name
        FROM cbm_dispute d
        LEFT JOIN customer c ON c.id = d.customer_id AND c.tenant_id = d.tenant_id
        WHERE d.tenant_id = %s AND d.created_at >= %s AND d.created_at <= %s
        ORDER BY d.created_at DESC
        LIMIT 25
        """,
        (tenant_id, curr_start, curr_end),
    )
    rows = [
        {
            "id": str(r["id"]),
            "customer_name": r.get("customer_name") or "Unknown",
            "status": r.get("status"),
            "elapsed_hours": float(r.get("elapsed_hours") or 0),
            "created_at": _iso(r.get("created_at")),
        }
        for r in recent
    ]
    return metrics, rows


def _team_report(
    tenant_id: str,
    curr_start: datetime,
    curr_end: datetime,
    prev_start: datetime,
    prev_end: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    def _window(start: datetime, end: datetime) -> dict[str, int]:
        rows = execute_with_tenant(
            tenant_id,
            """
            SELECT
                COUNT(*) AS total_actions,
                COUNT(DISTINCT actor_id) FILTER (WHERE actor_id IS NOT NULL) AS active_actors
            FROM audit_log
            WHERE tenant_id = %s AND created_at >= %s AND created_at <= %s
            """,
            (tenant_id, start, end),
        )
        pl_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT COUNT(*) AS cnt
            FROM packing_list
            WHERE tenant_id = %s AND status = 'approved' AND updated_at >= %s AND updated_at <= %s
            """,
            (tenant_id, start, end),
        )
        rn_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT COUNT(*) AS cnt
            FROM release_note
            WHERE tenant_id = %s AND created_at >= %s AND created_at <= %s
            """,
            (tenant_id, start, end),
        )
        r = rows[0] if rows else {}
        return {
            "total_actions": int(r.get("total_actions") or 0),
            "active_actors": int(r.get("active_actors") or 0),
            "packing_lists_approved": int((pl_rows[0] if pl_rows else {}).get("cnt") or 0),
            "release_notes_issued": int((rn_rows[0] if rn_rows else {}).get("cnt") or 0),
        }

    curr = _window(curr_start, curr_end)
    prev = _window(prev_start, prev_end)
    metrics = [
        _metric("active_actors", "Active staff members", curr["active_actors"], prev["active_actors"], "count"),
        _metric("total_actions", "Audited actions", curr["total_actions"], prev["total_actions"], "count"),
        _metric(
            "packing_lists_approved",
            "Packing lists approved",
            curr["packing_lists_approved"],
            prev["packing_lists_approved"],
            "count",
        ),
        _metric(
            "release_notes_issued",
            "Release notes issued",
            curr["release_notes_issued"],
            prev["release_notes_issued"],
            "count",
        ),
    ]

    per_user = execute_with_tenant(
        tenant_id,
        """
        SELECT tu.id AS user_id,
               tu.full_name,
               tu.role,
               COUNT(al.id) AS actions_count,
               MAX(al.created_at) AS last_action_at
        FROM tenant_user tu
        LEFT JOIN audit_log al
               ON al.actor_id = tu.id
              AND al.tenant_id = tu.tenant_id
              AND al.created_at >= %s AND al.created_at <= %s
        WHERE tu.tenant_id = %s
          AND tu.role <> 'customer'
          AND tu.status = 'active'
        GROUP BY tu.id, tu.full_name, tu.role
        ORDER BY actions_count DESC, tu.full_name ASC
        LIMIT 50
        """,
        (curr_start, curr_end, tenant_id),
    )
    rows = [
        {
            "user_id": str(r["user_id"]),
            "full_name": r.get("full_name") or "Unknown",
            "role": r.get("role"),
            "actions_count": int(r.get("actions_count") or 0),
            "last_action_at": _iso(r.get("last_action_at")),
        }
        for r in per_user
    ]
    return metrics, rows


def _claims_refunds_report(
    tenant_id: str,
    curr_start: datetime,
    curr_end: datetime,
    prev_start: datetime,
    prev_end: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    def _window(start: datetime, end: datetime) -> dict[str, Decimal]:
        c_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT COUNT(*) AS filed,
                   COUNT(*) FILTER (WHERE status IN ('resolved', 'closed')) AS resolved
            FROM damage_claim
            WHERE tenant_id = %s AND created_at >= %s AND created_at <= %s
            """,
            (tenant_id, start, end),
        )
        r_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(COALESCE(amount_approved_ngn, amount_ngn)) FILTER (
                       WHERE status IN ('approved', 'processed', 'applied_as_credit')
                   ), 0) AS approved_ngn
            FROM refund_request
            WHERE tenant_id = %s AND created_at >= %s AND created_at <= %s
            """,
            (tenant_id, start, end),
        )
        c = c_rows[0] if c_rows else {}
        r = r_rows[0] if r_rows else {}
        return {
            "claims_filed": Decimal(str(c.get("filed") or 0)),
            "claims_resolved": Decimal(str(c.get("resolved") or 0)),
            "refunds_requested": Decimal(str(r.get("total") or 0)),
            "refunds_approved_ngn": Decimal(str(r.get("approved_ngn") or "0")),
        }

    curr = _window(curr_start, curr_end)
    prev = _window(prev_start, prev_end)
    metrics = [
        _metric("claims_filed", "Damage claims filed", curr["claims_filed"], prev["claims_filed"], "count"),
        _metric("claims_resolved", "Damage claims resolved", curr["claims_resolved"], prev["claims_resolved"], "count"),
        _metric("refunds_requested", "Refund requests", curr["refunds_requested"], prev["refunds_requested"], "count"),
        _metric("refunds_approved_ngn", "Approved refunds", curr["refunds_approved_ngn"], prev["refunds_approved_ngn"], "ngn"),
    ]

    breakdown = execute_with_tenant(
        tenant_id,
        """
        SELECT COALESCE(refund_type, 'other') AS category,
               COUNT(*) AS count,
               COALESCE(SUM(COALESCE(amount_approved_ngn, amount_ngn)), 0) AS total_ngn
        FROM refund_request
        WHERE tenant_id = %s AND created_at >= %s AND created_at <= %s
        GROUP BY 1
        ORDER BY total_ngn DESC
        """,
        (tenant_id, curr_start, curr_end),
    )
    rows = [
        {
            "category": str(r["category"]),
            "count": int(r.get("count") or 0),
            "total_ngn": str(Decimal(str(r.get("total_ngn") or "0"))),
        }
        for r in breakdown
    ]
    return metrics, rows


def _storage_fees_report(
    tenant_id: str,
    curr_start: datetime,
    curr_end: datetime,
    prev_start: datetime,
    prev_end: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    def _window(start: datetime, end: datetime) -> dict[str, Decimal]:
        s_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT
                COALESCE(SUM(amount_ngn), 0) AS accrued_ngn,
                COALESCE(SUM(amount_ngn) FILTER (WHERE waived_at IS NOT NULL), 0) AS waived_ngn,
                COALESCE(SUM(amount_ngn) FILTER (WHERE waived_at IS NULL), 0) AS net_ngn,
                COUNT(DISTINCT customer_id) AS customers_charged
            FROM storage_fee_log
            WHERE tenant_id = %s AND accrual_date >= %s AND accrual_date <= %s
            """,
            (tenant_id, start.date(), end.date()),
        )
        r = s_rows[0] if s_rows else {}
        return {
            "accrued_ngn": Decimal(str(r.get("accrued_ngn") or "0")),
            "waived_ngn": Decimal(str(r.get("waived_ngn") or "0")),
            "net_ngn": Decimal(str(r.get("net_ngn") or "0")),
            "customers_charged": Decimal(str(r.get("customers_charged") or 0)),
        }

    curr = _window(curr_start, curr_end)
    prev = _window(prev_start, prev_end)
    metrics = [
        _metric("accrued_ngn", "Storage fees accrued", curr["accrued_ngn"], prev["accrued_ngn"], "ngn"),
        _metric("waived_ngn", "Waived", curr["waived_ngn"], prev["waived_ngn"], "ngn"),
        _metric("net_ngn", "Net billable storage fees", curr["net_ngn"], prev["net_ngn"], "ngn"),
        _metric("customers_charged", "Customers charged", curr["customers_charged"], prev["customers_charged"], "count"),
    ]

    by_customer = execute_with_tenant(
        tenant_id,
        """
        SELECT c.id AS customer_id,
               c.name AS customer_name,
               COUNT(s.id) AS days_charged,
               COALESCE(SUM(s.amount_ngn) FILTER (WHERE s.waived_at IS NULL), 0) AS net_ngn,
               COALESCE(SUM(s.amount_ngn) FILTER (WHERE s.waived_at IS NOT NULL), 0) AS waived_ngn
        FROM storage_fee_log s
        JOIN customer c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
        WHERE s.tenant_id = %s AND s.accrual_date >= %s AND s.accrual_date <= %s
        GROUP BY c.id, c.name
        ORDER BY net_ngn DESC
        LIMIT 25
        """,
        (tenant_id, curr_start.date(), curr_end.date()),
    )
    rows = [
        {
            "customer_id": str(r["customer_id"]),
            "customer_name": r.get("customer_name") or "Unknown",
            "days_charged": int(r.get("days_charged") or 0),
            "net_ngn": str(Decimal(str(r.get("net_ngn") or "0"))),
            "waived_ngn": str(Decimal(str(r.get("waived_ngn") or "0"))),
        }
        for r in by_customer
    ]
    return metrics, rows


def get_deeper_report(
    tenant_id: str,
    kind: str,
    *,
    created_after: str | None = None,
    created_before: str | None = None,
) -> dict[str, Any]:
    """Return one of the Phase 4 deeper reports with equal-length previous-period deltas (TC-18)."""
    if kind not in ALLOWED_REPORT_KINDS:
        raise ResourceNotFoundError("report", kind)

    curr_start, curr_end, prev_start, prev_end = _parse_period(created_after, created_before)
    builders = {
        "receivables": _receivables_report,
        "sla": _sla_report,
        "team": _team_report,
        "claims_refunds": _claims_refunds_report,
        "storage_fees": _storage_fees_report,
    }
    metrics, rows = builders[kind](tenant_id, curr_start, curr_end, prev_start, prev_end)
    return {
        "kind": kind,
        "period": {"start": curr_start.date().isoformat(), "end": curr_end.date().isoformat()},
        "previous_period": {"start": prev_start.date().isoformat(), "end": prev_end.date().isoformat()},
        "metrics": metrics,
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# TC-19: Scheduled reports CRUD & digest runner
# ---------------------------------------------------------------------------


def _serialize_schedule(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "report_kind": row["report_kind"],
        "frequency": row["frequency"],
        "recipient_user_ids": [str(uid) for uid in (row.get("recipient_user_ids") or [])],
        "enabled": bool(row.get("enabled", True)),
        "last_sent_at": _iso(row.get("last_sent_at")),
        "created_by": str(row["created_by"]) if row.get("created_by") else None,
        "created_at": _iso(row.get("created_at")),
    }


def list_scheduled_reports(tenant_id: str) -> list[dict[str, Any]]:
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT id, report_kind, frequency, recipient_user_ids, enabled, last_sent_at, created_by, created_at
        FROM scheduled_report
        WHERE tenant_id = %s
        ORDER BY created_at DESC
        """,
        (tenant_id,),
    )
    return [_serialize_schedule(r) for r in rows]


def create_scheduled_report(
    tenant_id: str,
    req: CreateScheduledReportRequest,
    *,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    row = execute_write_with_tenant(
        tenant_id,
        """
        INSERT INTO scheduled_report (tenant_id, report_kind, frequency, recipient_user_ids, enabled, created_by)
        VALUES (%(tenant_id)s, %(report_kind)s, %(frequency)s, %(recipients)s::uuid[], %(enabled)s, %(created_by)s)
        RETURNING id, report_kind, frequency, recipient_user_ids, enabled, last_sent_at, created_by, created_at
        """,
        {
            "tenant_id": tenant_id,
            "report_kind": req.report_kind.value,
            "frequency": req.frequency.value,
            "recipients": req.recipient_user_ids,
            "enabled": req.enabled,
            "created_by": actor_id,
        },
    )
    if row is None:
        raise RuntimeError("create_scheduled_report returned None unexpectedly")

    serialized = _serialize_schedule(row)
    log_audit(
        tenant_id=tenant_id,
        entity_type="scheduled_report",
        entity_id=serialized["id"],
        action="CREATE",
        actor_id=actor_id,
        actor_role="tenant_admin",
        after_state=serialized,
        ip_address=ip_address,
    )
    return serialized


def update_scheduled_report(
    tenant_id: str,
    schedule_id: str,
    req: UpdateScheduledReportRequest,
    *,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    existing_rows = execute_with_tenant(
        tenant_id,
        "SELECT * FROM scheduled_report WHERE tenant_id = %s AND id = %s LIMIT 1",
        (tenant_id, schedule_id),
    )
    if not existing_rows:
        raise ResourceNotFoundError("scheduled_report", schedule_id)
    before = _serialize_schedule(existing_rows[0])

    new_freq = req.frequency.value if req.frequency is not None else before["frequency"]
    new_recipients = req.recipient_user_ids if req.recipient_user_ids is not None else before["recipient_user_ids"]
    new_enabled = req.enabled if req.enabled is not None else before["enabled"]

    updated = execute_write_with_tenant(
        tenant_id,
        """
        UPDATE scheduled_report
        SET frequency = %(frequency)s,
            recipient_user_ids = %(recipients)s::uuid[],
            enabled = %(enabled)s,
            updated_at = NOW()
        WHERE tenant_id = %(tenant_id)s AND id = %(id)s
        RETURNING id, report_kind, frequency, recipient_user_ids, enabled, last_sent_at, created_by, created_at
        """,
        {
            "tenant_id": tenant_id,
            "id": schedule_id,
            "frequency": new_freq,
            "recipients": new_recipients,
            "enabled": new_enabled,
        },
    )
    if updated is None:
        raise ResourceNotFoundError("scheduled_report", schedule_id)
    after = _serialize_schedule(updated)
    log_audit(
        tenant_id=tenant_id,
        entity_type="scheduled_report",
        entity_id=schedule_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role="tenant_admin",
        before_state=before,
        after_state=after,
        ip_address=ip_address,
    )
    return after


def delete_scheduled_report(
    tenant_id: str,
    schedule_id: str,
    *,
    actor_id: str,
    ip_address: str | None = None,
) -> None:
    deleted = execute_write_with_tenant(
        tenant_id,
        "DELETE FROM scheduled_report WHERE tenant_id = %s AND id = %s RETURNING id, report_kind, frequency",
        (tenant_id, schedule_id),
    )
    if deleted is None:
        raise ResourceNotFoundError("scheduled_report", schedule_id)
    log_audit(
        tenant_id=tenant_id,
        entity_type="scheduled_report",
        entity_id=schedule_id,
        action="DELETE",
        actor_id=actor_id,
        actor_role="tenant_admin",
        before_state={"report_kind": deleted["report_kind"], "frequency": deleted["frequency"]},
        ip_address=ip_address,
    )


def run_due_scheduled_reports() -> dict[str, int]:
    """Send all due weekly/monthly scheduled report digests across active tenants."""
    from shared.notifications import enqueue_notifications

    due = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT sr.id, sr.tenant_id, sr.report_kind, sr.frequency, sr.recipient_user_ids, t.company_name
        FROM scheduled_report sr
        JOIN tenant t ON t.id = sr.tenant_id
        WHERE sr.enabled = TRUE
          AND t.status = 'active'
          AND (
              sr.last_sent_at IS NULL
              OR (sr.frequency = 'weekly'  AND sr.last_sent_at <= NOW() - INTERVAL '7 days')
              OR (sr.frequency = 'monthly' AND sr.last_sent_at <= NOW() - INTERVAL '30 days')
          )
        LIMIT 100
        """,
        (),
    )
    sent = 0
    errors = 0
    for sched in due:
        tid = str(sched["tenant_id"])
        kind = str(sched["report_kind"])
        try:
            report_kind = "receivables" if kind == "summary" else kind
            data = get_deeper_report(tid, report_kind)
            recipient_ids = [str(u) for u in (sched.get("recipient_user_ids") or [])]
            if recipient_ids:
                recipients = execute_with_tenant(
                    tid,
                    """
                    SELECT email, full_name FROM tenant_user
                    WHERE tenant_id = %s AND status = 'active' AND email IS NOT NULL AND id = ANY(%s::uuid[])
                    """,
                    (tid, recipient_ids),
                )
            else:
                recipients = execute_with_tenant(
                    tid,
                    """
                    SELECT DISTINCT tu.email, tu.full_name
                    FROM tenant_user tu
                    LEFT JOIN tenant_user_role tur ON tur.user_id = tu.id AND tur.tenant_id = tu.tenant_id
                    WHERE tu.tenant_id = %s AND tu.status = 'active' AND tu.email IS NOT NULL
                      AND (tu.role = 'tenant_admin' OR tur.role = 'tenant_admin')
                    """,
                    (tid,),
                )
            for rec in recipients:
                if not rec.get("email"):
                    continue
                enqueue_notifications(
                    tenant_id=tid,
                    event_type="scheduled_report_digest",
                    recipient={"email": rec["email"], "phone": "", "whatsapp": "", "name": rec.get("full_name") or ""},
                    template_data={
                        "company_name": sched.get("company_name") or "",
                        "report_kind": kind,
                        "frequency": sched.get("frequency"),
                        "period_start": data["period"]["start"],
                        "period_end": data["period"]["end"],
                        "metrics": data["metrics"],
                    },
                )
            execute_write_with_tenant(
                tid,
                "UPDATE scheduled_report SET last_sent_at = NOW(), updated_at = NOW() "
                "WHERE tenant_id = %s AND id = %s RETURNING id",
                (tid, str(sched["id"])),
            )
            sent += 1
        except Exception as exc:
            errors += 1
            logger.warning("Failed to send scheduled report %s for tenant %s: %s", sched.get("id"), tid, exc)
    return {"due": len(due), "sent": sent, "errors": errors}
