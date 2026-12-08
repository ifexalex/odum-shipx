"""Dedicated Tenant Admin Dashboard aggregation (Phase 2, TC-08 & TC-09).

Serves ``GET /v1/tenant/dashboard`` in a single round-trip:
  - Financial & operational KPI strip (billed/collected this month, outstanding,
    overdue >30 days, approvals waiting, active customers, open claims)
  - 12-week revenue vs collection trend
  - Approvals waiting counts (from ``tenant_approvals``)
  - Needs-attention rules (TC-09):
      1. Overdue invoices (> 30 days unpaid)
      2. Credit due dates passed (outstanding carryovers past due_date)
      3. CBM disputes near 7-day SLA (open >= 5 days)
      4. Stale live dollar base rate (rate_source != 'live')
      5. Plan limits near (>= 80% of user seats or monthly containers)
      6. Staff invites not accepted (> 24h unconsumed activation links)
      7. Open damage claims
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from shared.credit_exposure import debt_moved_sql
from shared.db import execute_with_tenant
from shared.fx_rate import get_effective_dollar_rate

from . import platform as platform_service
from . import tenant_approvals

logger = logging.getLogger(__name__)

# Debt an applied carryover moved onto another invoice is owed there, not on its source (CU-03).
_DEBT_MOVED = debt_moved_sql("")


def get_admin_dashboard(tenant_id: str, *, actor_id: str) -> dict[str, Any]:
    """Return the aggregated Tenant Admin dashboard payload."""
    now = datetime.now(UTC)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    twelve_weeks_ago = (now - timedelta(days=84)).date()
    today = now.date()

    # 1. Billing KPIs
    billing_rows = execute_with_tenant(
        tenant_id,
        f"""
        SELECT
            COALESCE(SUM(total_ngn) FILTER (
                WHERE status NOT IN ('cancelled', 'waived') AND created_at >= %s
            ), 0) AS billed_this_month_ngn,
            COALESCE(SUM(GREATEST(balance_ngn, 0)) FILTER (
                WHERE status NOT IN ('cancelled', 'waived', 'paid', 'overpaid') AND NOT {_DEBT_MOVED}
            ), 0) AS outstanding_ngn,
            COALESCE(SUM(GREATEST(balance_ngn, 0)) FILTER (
                WHERE status NOT IN ('cancelled', 'waived', 'paid', 'overpaid')
                  AND balance_ngn > 0.01
                  AND created_at < NOW() - INTERVAL '30 days'
                  AND NOT {_DEBT_MOVED}
            ), 0) AS overdue_30d_ngn,
            COUNT(*) FILTER (
                WHERE status NOT IN ('cancelled', 'waived', 'paid', 'overpaid')
                  AND balance_ngn > 0.01
                  AND created_at < NOW() - INTERVAL '30 days'
                  AND NOT {_DEBT_MOVED}
            ) AS overdue_30d_count
        FROM billing
        WHERE tenant_id = %s
        """,
        (month_start, tenant_id),
    )
    b_kpi = billing_rows[0] if billing_rows else {}

    collected_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT COALESCE(SUM(amount_ngn), 0) AS collected_this_month_ngn
        FROM payment_record
        WHERE tenant_id = %s
          AND created_at >= %s
        """,
        (tenant_id, month_start),
    )
    collected_month = Decimal(str((collected_rows[0] if collected_rows else {}).get("collected_this_month_ngn") or "0"))

    customer_rows = execute_with_tenant(
        tenant_id,
        "SELECT COUNT(*) FILTER (WHERE anonymised_at IS NULL) AS active FROM customer WHERE tenant_id = %s",
        (tenant_id,),
    )
    active_customers = int((customer_rows[0] if customer_rows else {}).get("active") or 0)

    claim_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT COUNT(*) FILTER (
            WHERE status IN ('filed', 'under_inspection', 'inspection_complete', 'pending_resolution')
        ) AS open_claims
        FROM damage_claim
        WHERE tenant_id = %s
        """,
        (tenant_id,),
    )
    open_claims = int((claim_rows[0] if claim_rows else {}).get("open_claims") or 0)

    # 2. 12-week revenue vs collection trend
    billed_weeks = execute_with_tenant(
        tenant_id,
        """
        SELECT date_trunc('week', created_at)::date AS week_start,
               COALESCE(SUM(total_ngn), 0) AS billed_ngn
        FROM billing
        WHERE tenant_id = %s
          AND status NOT IN ('cancelled', 'waived')
          AND created_at >= %s
        GROUP BY 1
        ORDER BY 1 ASC
        """,
        (tenant_id, twelve_weeks_ago),
    )
    collected_weeks = execute_with_tenant(
        tenant_id,
        """
        SELECT date_trunc('week', created_at)::date AS week_start,
               COALESCE(SUM(amount_ngn), 0) AS collected_ngn
        FROM payment_record
        WHERE tenant_id = %s
          AND created_at >= %s
        GROUP BY 1
        ORDER BY 1 ASC
        """,
        (tenant_id, twelve_weeks_ago),
    )
    billed_by_week = {str(r["week_start"]): Decimal(str(r["billed_ngn"] or "0")) for r in billed_weeks}
    collected_by_week = {str(r["week_start"]): Decimal(str(r["collected_ngn"] or "0")) for r in collected_weeks}

    # Build contiguous 12-week Monday series
    current_monday = today - timedelta(days=today.weekday())
    weekly_trend: list[dict[str, Any]] = []
    for i in range(11, -1, -1):
        wk = (current_monday - timedelta(weeks=i)).isoformat()
        weekly_trend.append(
            {
                "week_start": wk,
                "billed_ngn": str(billed_by_week.get(wk, Decimal("0"))),
                "collected_ngn": str(collected_by_week.get(wk, Decimal("0"))),
            }
        )

    # 3. Approvals waiting counts
    approvals_summary = tenant_approvals.get_tenant_approvals(tenant_id, actor_id=actor_id, counts_only=True)
    approvals_counts = approvals_summary["counts"]

    # 4. Attention rules (TC-09)
    attention: list[dict[str, Any]] = []

    overdue_count = int(b_kpi.get("overdue_30d_count") or 0)
    overdue_ngn = Decimal(str(b_kpi.get("overdue_30d_ngn") or "0"))
    if overdue_count > 0:
        attention.append(
            {
                "code": "overdue_invoices",
                "severity": "warning",
                "label": f"{overdue_count} overdue {'invoice' if overdue_count == 1 else 'invoices'} (> 30 days)",
                "detail": f"₦{overdue_ngn:,.0f} unpaid past 30 days",
                "to": "/admin/receivables",
                "count": overdue_count,
            }
        )

    # Credit due dates passed
    past_credit_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT COUNT(*) AS cnt, COALESCE(SUM(carryover_amount_ngn), 0) AS total_ngn
        FROM carryover_ledger
        WHERE tenant_id = %s
          AND status = 'outstanding'
          AND due_date IS NOT NULL
          AND due_date < %s
        """,
        (tenant_id, today),
    )
    past_credit_cnt = int((past_credit_rows[0] if past_credit_rows else {}).get("cnt") or 0)
    past_credit_ngn = Decimal(str((past_credit_rows[0] if past_credit_rows else {}).get("total_ngn") or "0"))
    if past_credit_cnt > 0:
        attention.append(
            {
                "code": "credit_due_passed",
                "severity": "error",
                "label": f"{past_credit_cnt} credit {'debt' if past_credit_cnt == 1 else 'debts'} past due date",
                "detail": f"₦{past_credit_ngn:,.0f} released on credit is overdue",
                "to": "/admin/receivables",
                "count": past_credit_cnt,
            }
        )

    # Disputes near 7-day SLA (>= 5 days open)
    dispute_sla_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT COUNT(*) AS cnt
        FROM cbm_dispute
        WHERE tenant_id = %s
          AND status IN ('submitted', 'under_review', 'investigating', 'escalated_china')
          AND created_at <= NOW() - INTERVAL '5 days'
        """,
        (tenant_id,),
    )
    dispute_sla_cnt = int((dispute_sla_rows[0] if dispute_sla_rows else {}).get("cnt") or 0)
    if dispute_sla_cnt > 0:
        attention.append(
            {
                "code": "disputes_near_sla",
                "severity": "warning",
                "label": f"{dispute_sla_cnt} CBM {'dispute' if dispute_sla_cnt == 1 else 'disputes'} near 7-day SLA",
                "detail": "Open for 5+ days — review before SLA breach",
                "to": "/billing/disputes",
                "count": dispute_sla_cnt,
            }
        )

    # Stale FX base rate
    try:
        fx = get_effective_dollar_rate(tenant_id)
        if fx.get("rate_source") != "live":
            attention.append(
                {
                    "code": "stale_fx_rate",
                    "severity": "warning",
                    "label": "Dollar base rate is not live",
                    "detail": f"Currently using {fx.get('rate_source', 'fallback')} rate — check FX settings",
                    "to": "/admin/config/dollar-rate",
                    "count": 1,
                }
            )
    except Exception:
        logger.debug("Skipping FX freshness attention check for tenant %s", tenant_id)

    # Plan limits near (>= 80%)
    try:
        quota = platform_service.get_tenant_quota(tenant_id)
        limits = quota.get("limits") or {}
        for dim, label in (("users", "staff seats"), ("containers_per_month", "monthly containers")):
            dim_data = limits.get(dim) or {}
            used = int(dim_data.get("used") or 0)
            mx = int(dim_data.get("max") or 0)
            if mx > 0 and (used / mx) >= 0.8:
                attention.append(
                    {
                        "code": f"plan_limit_{dim}",
                        "severity": "info",
                        "label": f"Approaching {label} limit ({used}/{mx})",
                        "detail": "Review plan usage or request an upgrade",
                        "to": "/admin/users" if dim == "users" else "/containers",
                        "count": used,
                    }
                )
    except Exception:
        logger.debug("Skipping quota attention check for tenant %s", tenant_id)

    # Unaccepted staff invites (> 24h)
    invite_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT COUNT(DISTINCT a.user_id) AS cnt
        FROM tenant_user_activation a
        JOIN tenant_user tu ON tu.id = a.user_id AND tu.tenant_id = a.tenant_id
        WHERE a.tenant_id = %s
          AND a.consumed_at IS NULL
          AND a.created_at < NOW() - INTERVAL '24 hours'
          AND tu.status = 'active'
        """,
        (tenant_id,),
    )
    stale_invites = int((invite_rows[0] if invite_rows else {}).get("cnt") or 0)
    if stale_invites > 0:
        attention.append(
            {
                "code": "pending_staff_invites",
                "severity": "info",
                "label": f"{stale_invites} staff {'invite' if stale_invites == 1 else 'invites'} not accepted",
                "detail": "Sent over 24 hours ago — resend activation if needed",
                "to": "/admin/users",
                "count": stale_invites,
            }
        )

    # Webhook delivery failures in the last 24h (Phase 3, TC-09 & TC-16)
    try:
        wh_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT COUNT(*) AS cnt
            FROM webhook_delivery
            WHERE tenant_id = %s
              AND status IN ('failed', 'retrying', 'exhausted')
              AND created_at >= NOW() - INTERVAL '24 hours'
            """,
            (tenant_id,),
        )
        wh_fail_cnt = int((wh_rows[0] if wh_rows else {}).get("cnt") or 0)
        if wh_fail_cnt > 0:
            attention.append(
                {
                    "code": "webhook_failures",
                    "severity": "warning",
                    "label": f"{wh_fail_cnt} failed webhook {'delivery' if wh_fail_cnt == 1 else 'deliveries'} (24h)",
                    "detail": "Check endpoint health and retry failed deliveries",
                    "to": "/admin/config/webhooks",
                    "count": wh_fail_cnt,
                }
            )
    except Exception:
        logger.debug("Skipping webhook failure attention check for tenant %s", tenant_id)

    if open_claims > 0:
        attention.append(
            {
                "code": "open_claims",
                "severity": "error",
                "label": f"{open_claims} open damage {'claim' if open_claims == 1 else 'claims'}",
                "detail": "Review inspection and resolution status",
                "to": "/claims",
                "count": open_claims,
            }
        )

    return {
        "kpis": {
            "billed_this_month_ngn": str(Decimal(str(b_kpi.get("billed_this_month_ngn") or "0"))),
            "collected_this_month_ngn": str(collected_month),
            "outstanding_ngn": str(Decimal(str(b_kpi.get("outstanding_ngn") or "0"))),
            "overdue_30d_ngn": str(overdue_ngn),
            "overdue_30d_count": overdue_count,
            "approvals_waiting": approvals_counts["total"],
            "active_customers": active_customers,
            "open_claims": open_claims,
        },
        "approvals": approvals_counts,
        "weekly_trend": weekly_trend,
        "attention": attention,
    }
