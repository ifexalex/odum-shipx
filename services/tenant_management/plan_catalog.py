"""The plan catalogue: versioned plans (platform audit Phase 4a, C-12, PA-19; decisions D4 and D10).

Each tier has numbered plan versions: name, description, list price in minor units of ``currency`` (USD, D10), the naira
list price shown beside it (``price_ngn_minor``, kobo, same cycle; migration 096), billing cycle, limits and features.
The plan versions are the one source of plan prices: the tenant plan page, Settings → Plans and revenue all read them.
One version per tier is ``active``: new tenants and tenants moved to the tier get it. A tenant keeps the version it is
on, with its price and limits, until it is moved.

* **A new version** retires the previous active one. When the prices, currency and cycle are unchanged (only the
  name, description, limits or features move), the previous version's subscribers move with it: nothing commercial
  changed for them. That is what Settings → Plans (``PUT /v1/platform/plans/{tier}``, ``update_details``) does.
* **A price change** (USD or naira price, currency or cycle) needs a second admin: it is the ``plan_price_change``
  two-person action. The approved version becomes active for new tenants; existing subscribers stay on their version
  and price until moved (``move_subscribers``, or a tier change on the tenant).
"""

import logging
from datetime import UTC, datetime
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant, execute_write_with_tenant_many, tenant_transaction
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext
from shared.tier_limits import LIMIT_DIMENSIONS, TIER_LIMITS

from . import approvals

logger = logging.getLogger(__name__)

TIERS = tuple(TIER_LIMITS)
# The quarterly and annual naira prices (migration 102) are prices too: changing them needs a second admin.
_COMMERCIAL = (
    "price_minor",
    "price_ngn_minor",
    "price_ngn_quarterly_minor",
    "price_ngn_annual_minor",
    "currency",
    "billing_cycle",
)
_DETAILS = ("name", "description", *_COMMERCIAL, "features")

_VERSIONS_SQL = """
    SELECT pv.id, pv.tier, pv.version, pv.name, pv.description, pv.price_minor, pv.price_ngn_minor, pv.currency,
           pv.billing_cycle, pv.price_ngn_quarterly_minor, pv.price_ngn_annual_minor,
           pv.limits, pv.features, pv.status, pv.created_at, pv.retired_at, creator.name AS created_by_name,
           (SELECT COUNT(*) FROM tenant_subscription ts WHERE ts.plan_version_id = pv.id AND ts.status IN ('active', 'trialing'))
               AS subscribers
    FROM plan_version pv
    LEFT JOIN platform_user creator ON creator.id = pv.created_by
"""


def _view(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "id": str(row["id"]), "currency": str(row["currency"]).strip(), "subscribers": int(row["subscribers"])}


def list_catalog() -> dict[str, Any]:
    """Every tier's versions, newest first, with active subscriber counts; ``active`` is each tier's current version."""
    rows = [_view(r) for r in execute_with_tenant(PLATFORM_TENANT_ID, f"{_VERSIONS_SQL} ORDER BY pv.tier, pv.version DESC")]
    tiers = []
    for tier in TIERS:
        versions = [r for r in rows if r["tier"] == tier]
        tiers.append({"tier": tier, "active": next((v for v in versions if v["status"] == "active"), None), "versions": versions})
    return {"tiers": tiers}


def active_version(tier: str) -> dict[str, Any]:
    """The tier's active version. Raises ResourceNotFoundError for an unknown tier or one with no active version."""
    if tier not in TIERS:
        raise ResourceNotFoundError("plan", tier)
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID, f"{_VERSIONS_SQL} WHERE pv.tier = %(tier)s AND pv.status = 'active'", {"tier": tier}
    )
    if not rows:
        raise ResourceNotFoundError("plan version", tier)
    return _view(rows[0])


def _get(version_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(PLATFORM_TENANT_ID, f"{_VERSIONS_SQL} WHERE pv.id = %(id)s", {"id": version_id})
    if not rows:
        raise ResourceNotFoundError("plan version", version_id)
    return _view(rows[0])


def _clean_limits(limits: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in limits.items()
        if k in LIMIT_DIMENSIONS and isinstance(v, int | float) and not isinstance(v, bool) and v >= 0
    }


def _create_version(
    tier: str, fields: dict[str, Any], *, created_by: str | None, carry_subscribers: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Retire the tier's active version and insert the next one, atomically; return ``(previous, new)``.

    With ``carry_subscribers``, the previous version's active subscribers move to the new one.
    """
    import json

    previous = active_version(tier)
    with tenant_transaction(PLATFORM_TENANT_ID):
        retired = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            "UPDATE plan_version SET status = 'retired', retired_at = NOW() WHERE id = %(id)s AND status = 'active' RETURNING id",
            {"id": previous["id"]},
        )
        if not retired:
            raise BusinessRuleViolationError("The plan changed meanwhile; reload and try again", rule_id="PLAN_VERSION_CHANGED")
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            INSERT INTO plan_version
                (tier, version, name, description, price_minor, price_ngn_minor, price_ngn_quarterly_minor,
                 price_ngn_annual_minor, currency, billing_cycle, limits, features, created_by)
            VALUES (%(tier)s, %(version)s, %(name)s, %(description)s, %(price_minor)s, %(price_ngn_minor)s,
                    %(price_ngn_quarterly_minor)s, %(price_ngn_annual_minor)s, %(currency)s,
                    %(billing_cycle)s, %(limits)s::jsonb, %(features)s, %(created_by)s)
            RETURNING id
            """,
            {
                "tier": tier,
                "version": int(previous["version"]) + 1,
                "name": fields["name"],
                "description": fields["description"],
                "price_minor": fields["price_minor"],
                "price_ngn_minor": fields.get("price_ngn_minor"),
                "price_ngn_quarterly_minor": fields.get("price_ngn_quarterly_minor"),
                "price_ngn_annual_minor": fields.get("price_ngn_annual_minor"),
                "currency": fields["currency"],
                "billing_cycle": fields["billing_cycle"],
                "limits": json.dumps(fields["limits"]),
                "features": list(fields["features"]),
                "created_by": created_by,
            },
        )
        if not row:
            raise RuntimeError("plan_version insert returned no row")
        if carry_subscribers:
            execute_write_with_tenant(
                PLATFORM_TENANT_ID,
                """
                UPDATE tenant_subscription SET plan_version_id = %(new)s, updated_at = NOW()
                WHERE plan_version_id = %(old)s AND status IN ('active', 'trialing')
                RETURNING tenant_id
                """,
                {"new": str(row["id"]), "old": previous["id"]},
            )
    return previous, _get(str(row["id"]))


def _fields(previous: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {k: previous.get(k) for k in _DETAILS}
    fields["limits"] = dict(previous["limits"] or {})
    for key, value in changes.items():
        if value is None:
            continue
        if key == "limits":
            fields["limits"] = {**fields["limits"], **_clean_limits(value)}
        elif key in fields:
            fields[key] = value
    return fields


def _audit(
    action: PlatformAuditAction, actor_id: str | None, previous: dict[str, Any], new: dict[str, Any], ip: str | None
) -> None:
    keys = (
        "version",
        "name",
        "price_minor",
        "price_ngn_minor",
        "price_ngn_quarterly_minor",
        "price_ngn_annual_minor",
        "currency",
        "billing_cycle",
        "limits",
        "features",
    )
    try:
        insert_platform_audit(
            action=action,
            actor_id=actor_id,
            target_tenant_id=None,
            details={"tier": new["tier"], "version": new["version"]},
            ip_address=ip,
            before_state={k: previous.get(k) for k in keys},
            after_state={k: new.get(k) for k in keys},
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for a plan version: %s", type(exc).__name__)


def update_details(
    tier: str,
    *,
    limits: dict[str, Any] | None = None,
    name: str | None = None,
    description: str | None = None,
    actor_id: str,
    platform_user_id: str | None,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Settings → Plans: a new version with these limits, name or description, made now; the previous version's
    subscribers move with it. Nothing commercial changes, so no second admin is needed (a price change goes through
    ``request_version``).

    Raises:
        BusinessRuleViolationError: Nothing valid to change (``INVALID_PLAN_LIMITS``), or nothing would change
            (``PLAN_VERSION_UNCHANGED``).
    """
    clean = _clean_limits(limits or {})
    if not clean and name is None and description is None:
        raise BusinessRuleViolationError(
            f"No valid limit dimensions in body. Allowed: {', '.join(sorted(LIMIT_DIMENSIONS))}", rule_id="INVALID_PLAN_LIMITS"
        )
    previous = active_version(tier)
    fields = _fields(previous, {"limits": clean, "name": name, "description": description})
    if all(fields[k] == previous.get(k) for k in _DETAILS) and fields["limits"] == dict(previous["limits"] or {}):
        raise BusinessRuleViolationError("That is the current version", rule_id="PLAN_VERSION_UNCHANGED")
    previous, new = _create_version(tier, fields, created_by=platform_user_id, carry_subscribers=True)
    _audit(PlatformAuditAction.PLAN_VERSION_CREATED, actor_id, previous, new, ip_address)
    return new


def request_version(
    ctx: TenantContext, tier: str, changes: dict[str, Any], *, confirm: str | None, ip_address: str | None = None
) -> dict[str, Any]:
    """A new version of ``tier``. Without a price change it is created now (``{"outcome": "executed", "result"}``);
    with one, a second admin approves (decision D4) and existing subscribers keep their version.

    Raises:
        BusinessRuleViolationError: Nothing would change (``PLAN_VERSION_UNCHANGED``).
    """
    previous = active_version(tier)
    fields = _fields(previous, changes)
    if all(fields[k] == previous.get(k) for k in _DETAILS) and fields["limits"] == dict(previous["limits"] or {}):
        raise BusinessRuleViolationError("That is the current version", rule_id="PLAN_VERSION_UNCHANGED")
    commercial = any(fields[k] != previous.get(k) for k in _COMMERCIAL)
    if not commercial:
        previous, new = _create_version(tier, fields, created_by=ctx.platform_user_id, carry_subscribers=True)
        _audit(PlatformAuditAction.PLAN_VERSION_CREATED, ctx.user_id, previous, new, ip_address)
        return {"outcome": "executed", "result": new}
    cycle = "month" if fields["billing_cycle"] == "monthly" else "year"
    price = f"{fields['price_minor'] / 100:,.2f} {fields['currency']}/{cycle}"
    if fields.get("price_ngn_minor") is not None:
        price += f" (NGN {fields['price_ngn_minor'] / 100:,.0f})"
    for key, label in (("price_ngn_quarterly_minor", "quarter"), ("price_ngn_annual_minor", "year")):
        if fields.get(key) is not None:
            price += f", NGN {fields[key] / 100:,.0f}/{label} paid ahead"
    protected = approvals.ProtectedAction(
        action=approvals.ApprovalAction.PLAN_PRICE_CHANGE,
        target_label=tier,
        summary=f"New {previous['name']} price: {price} (version {int(previous['version']) + 1})",
        confirm_text=tier,
        payload={"tier": tier, "from_version": int(previous["version"]), "fields": fields, "requested_by": ctx.platform_user_id},
    )
    return approvals.request_protected_action(ctx, protected, confirm=confirm, ip_address=ip_address)


def execute_price_change(payload: dict[str, Any], actor_id: str, ip_address: str | None) -> dict[str, Any]:
    """The approved price change (the executor): a new active version; subscribers keep theirs until moved.

    Raises:
        BusinessRuleViolationError: Another version was made since the request (``PLAN_VERSION_CHANGED``).
    """
    tier = str(payload["tier"])
    current = active_version(tier)
    if int(current["version"]) != int(payload["from_version"]):
        raise BusinessRuleViolationError("The plan changed after this was requested", rule_id="PLAN_VERSION_CHANGED")
    fields = dict(payload["fields"])
    # A request made before migration 096 has no naira price: the version keeps the current one.
    fields.setdefault("price_ngn_minor", current.get("price_ngn_minor"))
    # One made before migration 102 keeps the current prices for paying ahead.
    fields.setdefault("price_ngn_quarterly_minor", current.get("price_ngn_quarterly_minor"))
    fields.setdefault("price_ngn_annual_minor", current.get("price_ngn_annual_minor"))
    previous, new = _create_version(tier, fields, created_by=payload.get("requested_by"), carry_subscribers=False)
    _audit(PlatformAuditAction.PLAN_PRICE_CHANGED, actor_id, previous, new, ip_address)
    return new


def move_subscribers(tier: str, *, actor_id: str, ip_address: str | None = None) -> dict[str, Any]:
    """Move every active subscriber on an older version of ``tier`` to its active version; return how many moved."""
    target = active_version(tier)
    moved = execute_write_with_tenant_many(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_subscription ts SET plan_version_id = %(target)s, updated_at = NOW()
        FROM plan_version pv
        WHERE pv.id = ts.plan_version_id AND pv.tier = %(tier)s AND ts.plan_version_id <> %(target)s
          AND ts.status IN ('active', 'trialing')
        RETURNING ts.tenant_id
        """,
        {"target": target["id"], "tier": tier},
    )
    try:
        insert_platform_audit(
            action=PlatformAuditAction.PLAN_SUBSCRIBERS_MOVED,
            actor_id=actor_id,
            target_tenant_id=None,
            details={"tier": tier, "to_version": target["version"], "tenants": len(moved)},
            ip_address=ip_address,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for moving subscribers: %s", type(exc).__name__)
    return {"tier": tier, "version": target["version"], "moved": len(moved), "moved_at": datetime.now(UTC).isoformat()}
