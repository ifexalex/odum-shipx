"""The onboarding pipeline: leads with an owner, notes, a next step and their age (platform audit Phase 5b, C-27, PA-21).

A lead (``tenant_onboarding_request``) moves ``new`` → ``contacted`` → ``approved`` → ``provisioned``, or ``rejected``.
Migration 094 gave it an owner (a platform admin), a one-line next step, notes (``onboarding_request_note``,
append-only) and a stage history (``onboarding_request_stage``, kept by a trigger however the status changes).

* ``list_requests``: every lead with its owner's name, note count and hours in its current stage.
* ``update``: status (the rules in ``tenants.update_onboarding_request_status``), owner and next step, audited with
  before and after.
* ``pipeline``: open leads per stage and their median age there, the median time leads spent in each stage, and, for
  leads received in the last ``WINDOW_DAYS``, how many were provisioned, rejected and still open, the conversion rate
  (provisioned over decided) and the median days from received to provisioned.

Writes need ``support``; reads ``read``.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import ResourceNotFoundError, ValidationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

logger = logging.getLogger(__name__)

WINDOW_DAYS = 90
OPEN_STAGES = ("new", "contacted", "approved")

_LIST_SQL = """
    SELECT r.*, owner.name AS owner_name,
           (SELECT COUNT(*) FROM onboarding_request_note n WHERE n.request_id = r.id) AS notes_count,
           (SELECT MAX(n.created_at) FROM onboarding_request_note n WHERE n.request_id = r.id) AS last_note_at,
           EXTRACT(EPOCH FROM (NOW() - r.stage_changed_at)) / 3600 AS hours_in_stage
    FROM tenant_onboarding_request r
    LEFT JOIN platform_user owner ON owner.id = r.owner_id
"""


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "id": str(row["id"]),
        "owner_id": str(row["owner_id"]) if row.get("owner_id") else None,
        "tenant_id": str(row["tenant_id"]) if row.get("tenant_id") else None,
        "notes_count": int(row.get("notes_count") or 0),
        "hours_in_stage": round(float(row.get("hours_in_stage") or 0), 1),
    }


def list_requests(status: str | None = None) -> list[dict[str, Any]]:
    """Every lead, newest first (optionally one status), with owner, note count and hours in its stage."""
    where, params = ("WHERE r.status = %(status)s", {"status": status}) if status else ("", {})
    rows = execute_with_tenant(PLATFORM_TENANT_ID, f"{_LIST_SQL} {where} ORDER BY r.created_at DESC", params)
    return [_public(r) for r in rows]


def get_request(request_id: str) -> dict[str, Any]:
    """One lead, with its team's notes (``team_notes``, newest first) and stage history (oldest first).

    Raises:
        ResourceNotFoundError: No such lead.
    """
    rows = execute_with_tenant(PLATFORM_TENANT_ID, f"{_LIST_SQL} WHERE r.id = %(id)s", {"id": request_id})
    if not rows:
        raise ResourceNotFoundError("onboarding_request", request_id)
    stages = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT status, entered_at, left_at FROM onboarding_request_stage WHERE request_id = %(id)s ORDER BY entered_at",
        {"id": request_id},
    )
    # ``team_notes``: the platform admins' notes. ``notes`` stays the lead's own message from the public form.
    return {**_public(rows[0]), "team_notes": list_notes(request_id), "stages": stages}


def list_notes(request_id: str) -> list[dict[str, Any]]:
    """A lead's notes, newest first, with their authors' names."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT n.id, n.body, n.created_at, author.name AS author_name
        FROM onboarding_request_note n LEFT JOIN platform_user author ON author.id = n.author_id
        WHERE n.request_id = %(id)s
        ORDER BY n.created_at DESC
        """,
        {"id": request_id},
    )
    return [{**r, "id": str(r["id"])} for r in rows]


def add_note(ctx: TenantContext, request_id: str, body: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """Add a note to a lead; return ``{"request_id", "team_notes"}`` (newest first).

    Raises:
        ResourceNotFoundError: No such lead.
    """
    _exists(request_id)
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        "INSERT INTO onboarding_request_note (request_id, author_id, body) VALUES (%(id)s, %(by)s, %(body)s) RETURNING id",
        {"id": request_id, "by": ctx.platform_user_id, "body": body},
    )
    if row is None:
        raise RuntimeError("onboarding_request_note insert returned no row")
    _audit(
        PlatformAuditAction.ONBOARDING_REQUEST_NOTE_ADDED,
        ctx.user_id,
        ip_address,
        {"request_id": request_id, "note_id": str(row["id"])},
    )
    return {"request_id": request_id, "team_notes": list_notes(request_id)}


def update(ctx: TenantContext, request_id: str, body: Any, *, ip_address: str | None = None) -> dict[str, Any]:
    """Change a lead's status, owner or next step (``body`` is an ``UpdateOnboardingRequest``; only what was sent).

    Raises:
        ResourceNotFoundError: No such lead.
        ValidationError: The owner is not an active platform admin.
        BusinessRuleViolationError: A status change the rules refuse (see ``update_onboarding_request_status``).
    """
    from .models import OnboardingRequestStatusUpdate
    from .tenants import update_onboarding_request_status

    before = _exists(request_id)
    changes = body.model_dump(exclude_unset=True)
    if "status" in changes:
        update_onboarding_request_status(
            request_id,
            OnboardingRequestStatusUpdate(status=body.status, rejection_reason=body.rejection_reason),
            actor_id=ctx.user_id,
            ip_address=ip_address,
        )
    assignment = {k: changes[k] for k in ("owner_id", "next_step") if k in changes}
    if assignment:
        owner = assignment.get("owner_id")
        if owner is not None:
            active = execute_with_tenant(
                PLATFORM_TENANT_ID,
                "SELECT 1 FROM platform_user WHERE id = %(id)s AND status = 'active'",
                {"id": str(owner)},
            )
            if not active:
                raise ValidationError("The owner must be an active platform admin", field_errors={"owner_id": "Not active"})
        sets = ", ".join(f"{column} = %({column})s" for column in assignment)
        execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            f"UPDATE tenant_onboarding_request SET {sets} WHERE id = %(id)s RETURNING id",
            {**{k: (str(v) if k == "owner_id" and v is not None else v) for k, v in assignment.items()}, "id": request_id},
        )
        _audit(
            PlatformAuditAction.ONBOARDING_REQUEST_UPDATED,
            ctx.user_id,
            ip_address,
            {"request_id": request_id, "changed": sorted(assignment)},
            before={k: (str(before[k]) if before.get(k) is not None else None) for k in assignment},
            after={k: (str(v) if v is not None else None) for k, v in assignment.items()},
        )
    return get_request(request_id)


def _exists(request_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT id, status, owner_id, next_step FROM tenant_onboarding_request WHERE id = %(id)s",
        {"id": request_id},
    )
    if not rows:
        raise ResourceNotFoundError("onboarding_request", request_id)
    return rows[0]


# ---------------------------------------------------------------------------
# Pipeline metrics
# ---------------------------------------------------------------------------


def pipeline(now: datetime | None = None) -> dict[str, Any]:
    """Open leads per stage with their median age, median days spent per stage, and conversion over ``WINDOW_DAYS``."""
    moment = now or datetime.now(UTC)
    since = moment - timedelta(days=WINDOW_DAYS)
    open_rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT status, COUNT(*) AS leads,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (%(now)s - stage_changed_at)) / 86400)
                   AS median_days_in_stage,
               COUNT(*) FILTER (WHERE owner_id IS NULL) AS unowned
        FROM tenant_onboarding_request
        WHERE status IN ('new', 'contacted', 'approved')
        GROUP BY status
        """,
        {"now": moment},
    )
    stage_rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT status,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (left_at - entered_at)) / 86400)
                   AS median_days
        FROM onboarding_request_stage
        WHERE left_at IS NOT NULL AND left_at >= %(since)s
        GROUP BY status
        """,
        {"since": since},
    )
    outcome = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT COUNT(*) AS received,
               COUNT(*) FILTER (WHERE status = 'provisioned') AS provisioned,
               COUNT(*) FILTER (WHERE status = 'rejected') AS rejected,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (provisioned_at - created_at)) / 86400)
                   FILTER (WHERE provisioned_at IS NOT NULL) AS median_days_to_provision
        FROM tenant_onboarding_request
        WHERE created_at >= %(since)s
        """,
        {"since": since},
    )[0]
    open_by = {r["status"]: r for r in open_rows}
    spent_by = {r["status"]: r for r in stage_rows}
    provisioned, rejected = int(outcome["provisioned"] or 0), int(outcome["rejected"] or 0)
    decided = provisioned + rejected

    def _days(value: Any) -> float | None:
        return None if value is None else round(float(value), 1)

    return {
        "window_days": WINDOW_DAYS,
        "stages": [
            {
                "status": stage,
                "open": int(open_by.get(stage, {}).get("leads") or 0),
                "unowned": int(open_by.get(stage, {}).get("unowned") or 0),
                "median_days_in_stage": _days(open_by.get(stage, {}).get("median_days_in_stage")),
                "median_days_spent": _days(spent_by.get(stage, {}).get("median_days")),
            }
            for stage in OPEN_STAGES
        ],
        "received": int(outcome["received"] or 0),
        "provisioned": provisioned,
        "rejected": rejected,
        "conversion_rate": round(provisioned / decided * 100, 1) if decided else None,
        "median_days_to_provision": _days(outcome["median_days_to_provision"]),
    }


def _audit(
    action: PlatformAuditAction,
    actor_id: str | None,
    ip_address: str | None,
    details: dict[str, Any],
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    try:
        insert_platform_audit(
            action=action,
            actor_id=actor_id,
            target_tenant_id=None,
            details=details,
            ip_address=ip_address,
            before_state=before,
            after_state=after,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for %s: %s", action, type(exc).__name__)
