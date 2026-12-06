"""Tenant Plan page, upgrade requests, and full tenant data export (Phase 4, TC-20, TC-21, D7)."""

from __future__ import annotations

import logging
import re
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from typing import Any

from shared import tenant_export
from shared.audit import log_audit
from shared.db import execute_with_tenant
from shared.exceptions import BusinessRuleViolationError
from shared.providers import get_storage_provider
from shared.tenant_context import PLATFORM_TENANT_ID
from shared.tier_limits import (
    DEFAULT_PLAN_CATALOG,
    TIER_LIMITS,
    get_tier_features,
)

from . import platform as platform_service
from . import repository as repo
from .models import PlanUpgradeRequest
from .tenants import get_tenant

logger = logging.getLogger(__name__)

EXPORT_LINK_SECONDS = 300  # 5-minute presigned download link (D7)
EXPORT_COOLDOWN_HOURS = 24  # Once a day limit (D7)
_FILENAME_UNSAFE = re.compile(r"[^a-z0-9-]+")

_TIER_RANK = {"starter": 0, "business": 1, "enterprise": 2}


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def _next_renewal_date(created_at: Any, today: date) -> str:
    """Compute next monthly billing anniversary from tenant creation date."""
    if isinstance(created_at, datetime | date):
        anchor_day = created_at.day
    else:
        anchor_day = 1

    year, month = today.year, today.month
    day = min(anchor_day, monthrange(year, month)[1])
    candidate = date(year, month, day)
    if candidate <= today:
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
        day = min(anchor_day, monthrange(year, month)[1])
        candidate = date(year, month, day)
    return candidate.isoformat()


# ---------------------------------------------------------------------------
# TC-20: Plan page & upgrade requests
# ---------------------------------------------------------------------------


def _price_major(price_minor: int) -> float:
    return round(price_minor / 100, 2)


def _monthly_ngn(version: dict[str, Any]) -> float | None:
    """A plan version's naira price as a monthly amount in naira; None when it has none (migration 096)."""
    from . import subscriptions

    if version.get("price_ngn_minor") is None:
        return None
    return _price_major(subscriptions.monthly_minor(int(version["price_ngn_minor"]), version["billing_cycle"]))


def get_tenant_plan(tenant_id: str) -> dict[str, Any]:
    """The tenant's plan, price, renewal date, usage, plan comparison, ShipX invoices and upgrade request.

    Since platform audit Phase 4a the plans come from the plan catalogue (each tier's active version), the tenant's own
    plan and renewal from its subscription (it keeps its version, and price, until moved), the naira price beside the
    dollar one from the same version (migration 096; before, from a separate setting), and the invoices from the
    invoices the platform records (``subscription_invoice``). Before, the prices were constants and the invoice list
    read a setting nothing wrote, so it was always empty.
    """
    from . import plan_catalog, subscriptions

    tenant = get_tenant(tenant_id)
    quota = platform_service.get_tenant_quota(tenant_id)
    tier = str(tenant.get("subscription_tier") or "starter")
    catalog = {t["tier"]: t["active"] for t in plan_catalog.list_catalog()["tiers"] if t["active"]}
    subscription = subscriptions.get_subscription(tenant_id)

    available_plans: list[dict[str, Any]] = []
    for t_key in ("starter", "business", "enterprise"):
        version = catalog.get(t_key)
        if version is None:
            continue
        monthly = subscriptions.monthly_minor(int(version["price_minor"]), version["billing_cycle"])
        monthly_ngn = _monthly_ngn(version)
        available_plans.append(
            {
                "tier": t_key,
                "name": version["name"],
                "version": version["version"],
                "price_minor": int(version["price_minor"]),
                "currency": version["currency"],
                "billing_cycle": version["billing_cycle"],
                "price_ngn_minor": version.get("price_ngn_minor"),
                "monthly_price_usd": _price_major(monthly) if version["currency"] == "USD" else None,
                "monthly_price_ngn": monthly_ngn,
                "description": version["description"] or str(DEFAULT_PLAN_CATALOG[t_key]["description"]),
                "features": get_tier_features(t_key),
                "limits": {**TIER_LIMITS[t_key], **dict(version["limits"] or {})},
                "is_current": t_key == tier,
            }
        )

    if subscription:
        plan_name = subscription["plan_name"]
        monthly_minor = subscriptions.monthly_minor(int(subscription["price_minor"]), subscription["billing_cycle"])
        monthly_ngn_own = _monthly_ngn(subscription)
        currency = subscription["currency"]
        billing_cycle = subscription["billing_cycle"]
        renewal = subscription["renews_on"]
        if renewal is None and subscription["status"] != "trialing":  # a trial has no renewal: it ends (Phase 4b)
            renewal = _next_renewal_date(tenant.get("created_at"), datetime.now(UTC).date())
    else:
        current = next((p for p in available_plans if p["tier"] == tier), available_plans[0])
        plan_name = current["name"]
        monthly_minor = subscriptions.monthly_minor(current["price_minor"], current["billing_cycle"])
        monthly_ngn_own = current["monthly_price_ngn"]
        currency = current["currency"]
        billing_cycle = current["billing_cycle"]
        renewal = _next_renewal_date(tenant.get("created_at"), datetime.now(UTC).date())

    configs = {r["config_key"]: r["config_value"] for r in repo.get_all_configs(tenant_id)}
    pending_upgrade = configs.get("plan_upgrade_request")
    if not isinstance(pending_upgrade, dict):
        pending_upgrade = None
    invoices = [
        {
            "id": inv["number"],
            "period": f"{inv['period_start']:%d %b %Y} to {inv['period_end']:%d %b %Y}",
            "amount_minor": int(inv["amount_minor"]),
            "currency": inv["currency"],
            "amount_usd": _price_major(int(inv["amount_minor"])) if inv["currency"] == "USD" else None,
            "amount_ngn": _price_major(int(inv["amount_minor"])) if inv["currency"] == "NGN" else None,
            "status": inv["state"],
            "issued_at": _iso(inv["issued_at"]),
            "due_at": _iso(inv["due_at"]),
            "paid_at": _iso(inv["paid_at"]),
            # Migration 099: the invoice's own id (``id`` is its number, kept for compatibility), whether it can be paid
            # online now, and what it is made of.
            "invoice_id": inv["id"],
            "payable_online": bool(inv.get("payable_online")),
            "source": inv.get("source", "manual"),
            "line_items": inv.get("line_items") or [],
        }
        for inv in subscriptions.list_invoices(tenant_id, scope=tenant_id)
        if inv["status"] != "void"
    ]

    return {
        "tenant_id": tenant_id,
        "company_name": tenant.get("company_name"),
        "subscription_tier": tier,
        "plan_name": plan_name,
        "plan_version": subscription["version"] if subscription else None,
        "price_minor": monthly_minor,
        "currency": currency,
        "monthly_price_usd": _price_major(monthly_minor) if currency == "USD" else None,
        "monthly_price_ngn": monthly_ngn_own,
        "billing_cycle": billing_cycle,
        "renewal_date": renewal,
        # Phase 4b (C-04): "trialing" until trial_ends_at; "active" once paid. None for a tenant with no subscription yet.
        "subscription_status": subscription["status"] if subscription else None,
        "trial_ends_at": _iso(subscription["trial_ends_at"]) if subscription else None,
        "limits": quota["limits"],
        "features": get_tier_features(tier),
        "period": quota["period"],
        "api_calls": quota["api_calls"],
        "notifications": quota["notifications"],
        "available_plans": available_plans,
        "invoices": invoices,
        "pending_upgrade_request": pending_upgrade,
        # Migration 100: message credits, the pack offer, the overage rate and overage not yet invoiced.
        "message_credits": _message_credits(tenant_id, tier),
        # Migration 101: the add-ons this plan can buy and the tenant's pending or running ones.
        "addons": _addons(tenant_id, tier),
        # Migration 102: the cycle paid on, a pending switch, and the cycles offered with their savings.
        "billing": _billing(tenant_id),
    }


def _billing(tenant_id: str) -> dict[str, Any] | None:
    """The Plan page's billing block; None when it cannot be read (the page still loads)."""
    from . import invoicing

    try:
        return invoicing.billing_summary(tenant_id)
    except Exception as exc:
        logger.warning("Billing options unreadable for tenant %s: %s", tenant_id, type(exc).__name__)
        return None


def _addons(tenant_id: str, tier: str) -> dict[str, Any] | None:
    """The Plan page's add-ons block; None when it cannot be read (the page still loads)."""
    from . import addons

    try:
        return addons.summary(tenant_id, tier)
    except Exception as exc:
        logger.warning("Add-ons unreadable for tenant %s: %s", tenant_id, type(exc).__name__)
        return None


def _message_credits(tenant_id: str, tier: str) -> dict[str, Any] | None:
    """The Plan page's message credits block; None when it cannot be read (the page still loads)."""
    from . import usage_billing

    try:
        return usage_billing.summary(tenant_id, tier)
    except Exception as exc:
        logger.warning("Message credits unreadable for tenant %s: %s", tenant_id, type(exc).__name__)
        return None


def _notify_platform_team_upgrade(
    tenant: dict[str, Any],
    *,
    current_tier: str,
    requested_tier: str,
    notes: str | None,
    requester_email: str | None,
) -> None:
    """Best-effort email notification to ShipX platform admins / support inbox."""
    try:
        from shared.notifications import enqueue_notifications

        settings = repo.get_platform_settings()
        recipients: list[str] = []
        support_email = settings.get("support_email")
        if isinstance(support_email, str) and support_email.strip():
            recipients.append(support_email.strip())

        admin_rows = execute_with_tenant(
            PLATFORM_TENANT_ID,
            "SELECT email FROM platform_user WHERE status = 'active' AND email IS NOT NULL LIMIT 10",
            (),
        )
        for row in admin_rows:
            em = str(row.get("email") or "").strip()
            if em and em not in recipients:
                recipients.append(em)

        for email in recipients:
            enqueue_notifications(
                tenant_id=str(tenant["id"]),
                event_type="plan_upgrade_request",
                recipient={"email": email, "phone": "", "whatsapp": "", "name": "ShipX Platform Team"},
                template_data={
                    "company_name": tenant.get("company_name") or str(tenant["id"]),
                    "current_tier": current_tier,
                    "requested_tier": requested_tier,
                    "requester_email": requester_email or "",
                    "notes": notes or "",
                },
            )
    except Exception as exc:
        logger.warning("Could not email platform team about plan upgrade request: %s", exc)


def request_plan_upgrade(
    tenant_id: str,
    req: PlanUpgradeRequest,
    *,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Record a plan upgrade request and route it to the ShipX platform team (TC-20)."""
    tenant = get_tenant(tenant_id)
    current_tier = str(tenant.get("subscription_tier") or "starter")
    target_tier = req.requested_tier.value
    if target_tier == current_tier:
        raise BusinessRuleViolationError(
            f"Your company is already on the {current_tier} plan.",
            rule_id="ALREADY_ON_PLAN",
        )
    if _TIER_RANK.get(target_tier, 0) < _TIER_RANK.get(current_tier, 0):
        raise BusinessRuleViolationError(
            "Downgrades are handled by ShipX support — please contact support.",
            rule_id="PLAN_DOWNGRADE_UNSUPPORTED",
        )

    requester = repo.get_user_by_id(tenant_id, actor_id)
    now_iso = datetime.now(UTC).isoformat()
    payload = {
        "current_tier": current_tier,
        "requested_tier": target_tier,
        "notes": req.notes,
        "status": "requested",
        "requested_by": actor_id,
        "requested_by_name": requester.get("full_name") if requester else None,
        "requested_at": now_iso,
    }
    repo.upsert_config(tenant_id, "plan_upgrade_request", payload, updated_by=actor_id)

    log_audit(
        tenant_id=tenant_id,
        entity_type="tenant",
        entity_id=tenant_id,
        action="PLAN_UPGRADE_REQUESTED",
        actor_id=actor_id,
        actor_role="tenant_admin",
        before_state={"subscription_tier": current_tier},
        after_state={"requested_tier": target_tier, "notes": req.notes},
        ip_address=ip_address,
    )

    _notify_platform_team_upgrade(
        tenant,
        current_tier=current_tier,
        requested_tier=target_tier,
        notes=req.notes,
        requester_email=requester.get("email") if requester else None,
    )
    return payload


# ---------------------------------------------------------------------------
# TC-21 / D7: Full tenant data export (on request by tenant_admin)
# ---------------------------------------------------------------------------


def _next_allowed_export_at(latest: dict[str, Any] | None) -> datetime | None:
    if not latest or not latest.get("requested_at"):
        return None
    raw_req = latest["requested_at"]
    if isinstance(raw_req, datetime):
        req_at = raw_req
    elif isinstance(raw_req, str):
        req_at = datetime.fromisoformat(raw_req)
    else:
        return None
    if req_at.tzinfo is None:
        req_at = req_at.replace(tzinfo=UTC)
    return req_at + timedelta(hours=EXPORT_COOLDOWN_HOURS)


def get_tenant_data_export_status(tenant_id: str) -> dict[str, Any]:
    """Return latest full-tenant export status and once-a-day eligibility (TC-21, D7)."""
    latest = tenant_export.latest_export(tenant_id)
    now = datetime.now(UTC)
    next_allowed = _next_allowed_export_at(latest)
    in_flight = bool(latest and latest.get("status") in ("pending", "running"))
    can_request = not in_flight and (next_allowed is None or now >= next_allowed)
    row_counts = (latest or {}).get("row_counts") or {}

    return {
        "status": latest["status"] if latest else "none",
        "export_id": str(latest["id"]) if latest else None,
        "requested_at": _iso(latest.get("requested_at")) if latest else None,
        "completed_at": _iso(latest.get("completed_at")) if latest else None,
        "size_bytes": latest.get("size_bytes") if latest else None,
        "sha256": latest.get("sha256") if latest else None,
        "row_count": sum(int(n) for n in row_counts.values()) if latest and row_counts else None,
        "can_request": can_request,
        "next_allowed_at": _iso(next_allowed) if (next_allowed and now < next_allowed) else None,
        "link_expires_seconds": EXPORT_LINK_SECONDS,
    }


def request_tenant_data_export(
    tenant_id: str,
    *,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Queue a full tenant archive export (re-auth enforced by handler, once per 24h, audited)."""
    latest = tenant_export.latest_export(tenant_id)
    now = datetime.now(UTC)
    if latest and latest.get("status") in ("pending", "running"):
        raise BusinessRuleViolationError(
            "An export is already queued or being generated.",
            rule_id="EXPORT_ALREADY_IN_PROGRESS",
        )
    next_allowed = _next_allowed_export_at(latest)
    if next_allowed is not None and now < next_allowed:
        raise BusinessRuleViolationError(
            "Full tenant data exports are limited to once every 24 hours.",
            rule_id="EXPORT_DAILY_LIMIT",
        )

    queued = tenant_export.queue_export(tenant_id, requested_by=actor_id)
    if queued is None:
        raise BusinessRuleViolationError(
            "An export is already queued or being generated.",
            rule_id="EXPORT_ALREADY_IN_PROGRESS",
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="tenant_export",
        entity_id=str(queued["id"]),
        action="TENANT_DATA_EXPORT_REQUESTED",
        actor_id=actor_id,
        actor_role="tenant_admin",
        after_state={"export_id": str(queued["id"]), "status": "pending"},
        ip_address=ip_address,
    )
    return get_tenant_data_export_status(tenant_id)


def create_tenant_data_export_link(
    tenant_id: str,
    *,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Issue a 5-minute presigned download link for the latest completed tenant archive (TC-21, D7)."""
    tenant = get_tenant(tenant_id)
    latest = tenant_export.latest_export(tenant_id)
    if latest is None or latest.get("status") != "completed":
        raise BusinessRuleViolationError(
            "No completed data export is ready to download yet.",
            rule_id="TENANT_EXPORT_NOT_READY",
        )
    key = str(latest.get("object_key") or "")
    if not key.startswith(tenant_export.export_prefix(tenant_id)) or ".." in key:
        logger.error("Tenant export %s has key outside tenant prefix", latest.get("id"))
        raise BusinessRuleViolationError("Export archive is unavailable.", rule_id="TENANT_EXPORT_NOT_READY")

    slug = _FILENAME_UNSAFE.sub("-", str(tenant.get("slug") or "tenant").lower()).strip("-") or "tenant"
    completed = latest.get("completed_at") or datetime.now(UTC)
    if isinstance(completed, str):
        completed = datetime.fromisoformat(completed)
    filename = f"shipx-data-export-{slug}-{completed:%Y%m%d}.zip"
    url = get_storage_provider().presigned_get_url(
        key,
        expires_in=EXPORT_LINK_SECONDS,
        response_content_disposition=f'attachment; filename="{filename}"',
    )

    log_audit(
        tenant_id=tenant_id,
        entity_type="tenant_export",
        entity_id=str(latest["id"]),
        action="TENANT_DATA_EXPORT_LINK_ISSUED",
        actor_id=actor_id,
        actor_role="tenant_admin",
        after_state={"export_id": str(latest["id"]), "expires_in_seconds": EXPORT_LINK_SECONDS},
        ip_address=ip_address,
    )
    return {
        "download_url": url,
        "expires_at": (datetime.now(UTC) + timedelta(seconds=EXPORT_LINK_SECONDS)).isoformat(),
        "filename": filename,
        "size_bytes": latest.get("size_bytes"),
        "sha256": latest.get("sha256"),
    }
