"""Tenant admin recovery from the platform console (platform audit Phase 2c, C-24, decision D6).

A tenant whose only admin is locked out has nobody inside it who can help, and impersonation is read-only by design.
These are the explicit, audited support routes D6 chose over a write-enabled impersonation:

* resend an admin's invite, send them a password reset, or sign them out of every device (a lost or stolen laptop);
* transfer admin rights to another staff member, which needs a second platform admin (decision D4).

Recovery acts on tenant admins only; the tenant's own admins look after the rest of their staff. Every action needs a
fresh re-authentication (the routes enforce it), carries a reason, and leaves two records: a ``platform_audit_log``
row naming the platform admin and the reason, and the usual ``audit_log`` row in the tenant (``actor_role``
``platform_admin``, no actor id: a platform admin has no ``tenant_user`` row), so the tenant can see that support acted.
"""

import logging
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from shared.exceptions import BusinessRuleViolationError, ValidationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import TenantContext

from . import approvals, security, users
from .models import TransferTenantAdminRequest
from .tenants import get_tenant

logger = logging.getLogger(__name__)

ADMIN_ROLE = "tenant_admin"
_ACTOR_ROLE = "platform_admin"
_NON_STAFF_ROLES = frozenset({"customer"})


class RecoveryAction(StrEnum):
    """The recovery route's last path segment."""

    RESEND_INVITE = "resend-invite"
    RESET_PASSWORD = "reset-password"  # noqa: S105 - a route name, not a password
    SIGN_OUT = "sign-out"


_RECOVERY_AUDIT: dict[RecoveryAction, PlatformAuditAction] = {
    RecoveryAction.RESEND_INVITE: PlatformAuditAction.TENANT_ADMIN_INVITE_RESENT,
    RecoveryAction.RESET_PASSWORD: PlatformAuditAction.TENANT_ADMIN_PASSWORD_RESET,
    RecoveryAction.SIGN_OUT: PlatformAuditAction.TENANT_ADMIN_SIGNED_OUT,
}

_RECOVERY_MESSAGES: dict[RecoveryAction, str] = {
    RecoveryAction.RESEND_INVITE: "The invitation email was sent again.",
    RecoveryAction.RESET_PASSWORD: "A password reset email was sent.",
    RecoveryAction.SIGN_OUT: "Signed out of every device.",
}


# ---------------------------------------------------------------------------
# Resend invite, reset password, sign out everywhere
# ---------------------------------------------------------------------------


def recover_tenant_admin(
    tenant_id: str,
    user_id: str,
    action: RecoveryAction,
    *,
    reason: str,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Run one recovery action on a tenant admin and record it.

    Returns:
        ``{"user_id", "action", "done_at", "message"}``.

    Raises:
        ResourceNotFoundError: No such tenant, or no such user in it.
        BusinessRuleViolationError: The tenant is offboarded, or the user is not one of its admins.
    """
    _assert_tenant_open(tenant_id)
    user = users.get_user(tenant_id, user_id)
    if ADMIN_ROLE not in _roles(user):
        raise BusinessRuleViolationError(
            "Platform recovery is for the tenant's admins; its admins manage the rest of their staff",
            rule_id="NOT_A_TENANT_ADMIN",
        )

    # Each tenant-side function checks the user's status, calls the identity provider and writes the tenant's own
    # audit row; nothing is recorded here when it fails.
    if action is RecoveryAction.RESEND_INVITE:
        users.resend_user_invite(tenant_id, user_id, actor_id=None, actor_role=_ACTOR_ROLE, ip_address=ip_address)
    elif action is RecoveryAction.RESET_PASSWORD:
        users.reset_user_password(tenant_id, user_id, actor_id=None, actor_role=_ACTOR_ROLE, ip_address=ip_address)
    else:
        security.sign_out_user_everywhere(tenant_id, user_id, actor_id=None, actor_role=_ACTOR_ROLE, ip_address=ip_address)

    _audit(_RECOVERY_AUDIT[action], actor_id, tenant_id, {"user_id": user_id, "reason": reason}, ip_address)
    return {
        "user_id": user_id,
        "action": action.value,
        "done_at": datetime.now(UTC).isoformat(),
        "message": _RECOVERY_MESSAGES[action],
    }


# ---------------------------------------------------------------------------
# Transfer admin rights (two-person approval)
# ---------------------------------------------------------------------------


def request_admin_transfer(
    ctx: TenantContext,
    tenant_id: str,
    req: TransferTenantAdminRequest,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Ask for an admin transfer; a second platform admin approves it (decision D4).

    Checks the two people now, so a request that could never run is refused at once; the executor checks again when it
    runs, as either of them may have changed in the meantime.

    Returns:
        The approval outcome: ``{"outcome", "approval", "result"?}`` (see ``approvals.request_protected_action``).

    Raises:
        ResourceNotFoundError: No such tenant or user.
        BusinessRuleViolationError: The tenant is offboarded, or a person cannot take part (see ``_check_transfer``).
        ValidationError: The previous admin would be left with no staff role and ``deactivate_previous`` is false.
    """
    tenant = _assert_tenant_open(tenant_id)
    to_user_id = str(req.to_user_id)
    from_user_id = str(req.from_user_id) if req.from_user_id else None
    new_admin, previous = _check_transfer(tenant_id, to_user_id, from_user_id, req.deactivate_previous)

    summary = f"Make {new_admin['full_name']} an admin of {tenant['company_name']}"
    if previous is not None:
        summary += f", {'deactivating' if req.deactivate_previous else 'replacing'} {previous['full_name']}"
    protected = approvals.ProtectedAction(
        action=approvals.ApprovalAction.ADMIN_TRANSFER,
        target_label=str(tenant["id"]),  # one open transfer per tenant
        target_tenant_id=str(tenant["id"]),
        summary=summary,
        confirm_text=str(tenant["slug"]),
        payload={
            "tenant_id": str(tenant["id"]),
            "to_user_id": to_user_id,
            "from_user_id": from_user_id,
            "deactivate_previous": req.deactivate_previous,
            "reason": req.reason,
        },
        reason=req.reason,
    )
    return approvals.request_protected_action(ctx, protected, confirm=req.confirm, ip_address=ip_address)


def execute_admin_transfer(payload: dict[str, Any], actor_id: str, ip_address: str | None) -> dict[str, Any]:
    """Run an approved transfer: the new admin gets the rights first, then the previous admin loses them.

    In that order a failure part-way leaves the tenant with one admin too many, never with none. The new admin's
    sessions are ended so their next sign-in carries the role (``users.update_user`` does this).

    Returns:
        ``{"tenant_id", "new_admin", "previous_admin"}``; each person as ``{"id", "full_name", "roles", "status"}``,
        ``previous_admin`` is ``None`` when nobody was replaced, and carries ``"outcome"``
        (``role_removed`` | ``deactivated``).
    """
    tenant_id = str(payload["tenant_id"])
    to_user_id = str(payload["to_user_id"])
    from_user_id = str(payload["from_user_id"]) if payload.get("from_user_id") else None
    deactivate_previous = bool(payload.get("deactivate_previous"))
    _assert_tenant_open(tenant_id)
    new_admin, previous = _check_transfer(tenant_id, to_user_id, from_user_id, deactivate_previous)

    before = {"new_admin_roles": _roles(new_admin), "previous_admin_roles": _roles(previous) if previous else None}
    granted = new_admin
    if ADMIN_ROLE not in _roles(new_admin):  # already an admin: only the previous admin changes (no needless sign-out)
        granted = users.update_user(
            tenant_id,
            to_user_id,
            {"roles": [ADMIN_ROLE, *_roles(new_admin)], "primary_role": ADMIN_ROLE},
            actor_id=None,
            ip_address=ip_address,
            actor_role=_ACTOR_ROLE,
        )

    previous_result: dict[str, Any] | None = None
    if previous is not None and from_user_id is not None:
        if deactivate_previous:
            demoted = users.deactivate_user(tenant_id, from_user_id, actor_id=None, ip_address=ip_address, actor_role=_ACTOR_ROLE)
            previous_result = {**_person(demoted, fallback=previous), "outcome": "deactivated"}
        else:
            remaining = _remaining_roles(previous)
            demoted = users.update_user(
                tenant_id,
                from_user_id,
                {"roles": remaining, "primary_role": _primary_after(previous, remaining)},
                actor_id=None,
                ip_address=ip_address,
                actor_role=_ACTOR_ROLE,
            )
            previous_result = {**_person(demoted, fallback=previous), "outcome": "role_removed"}

    new_admin_result = _person(granted, fallback=new_admin)
    _audit(
        PlatformAuditAction.TENANT_ADMIN_TRANSFERRED,
        actor_id,
        tenant_id,
        {
            "to_user_id": to_user_id,
            "from_user_id": from_user_id,
            "previous_admin": previous_result["outcome"] if previous_result else "kept",
            "reason": payload.get("reason"),
        },
        ip_address,
        before_state=before,
        after_state={
            "new_admin_roles": new_admin_result["roles"],
            "previous_admin_roles": previous_result["roles"] if previous_result else None,
            "previous_admin_status": previous_result["status"] if previous_result else None,
        },
    )
    return {"tenant_id": tenant_id, "new_admin": new_admin_result, "previous_admin": previous_result}


def _check_transfer(
    tenant_id: str, to_user_id: str, from_user_id: str | None, deactivate_previous: bool
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The two people in a transfer, checked. Both must belong to the tenant (their reads are tenant-scoped)."""
    new_admin = users.get_user(tenant_id, to_user_id)
    if new_admin.get("status") != "active":
        raise BusinessRuleViolationError("The new admin's account is deactivated", rule_id="TRANSFER_TARGET_INACTIVE")
    if not set(_roles(new_admin)) - _NON_STAFF_ROLES:
        raise BusinessRuleViolationError(
            "The new admin must be a staff member, not a customer account", rule_id="TRANSFER_TARGET_NOT_STAFF"
        )
    if ADMIN_ROLE in _roles(new_admin) and from_user_id is None:
        raise BusinessRuleViolationError(f"{new_admin['full_name']} is already an admin", rule_id="TRANSFER_TARGET_IS_ADMIN")

    if from_user_id is None:
        return new_admin, None
    previous = users.get_user(tenant_id, from_user_id)
    if ADMIN_ROLE not in _roles(previous):
        raise BusinessRuleViolationError(f"{previous['full_name']} is not an admin", rule_id="TRANSFER_SOURCE_NOT_ADMIN")
    if deactivate_previous and previous.get("status") != "active":
        raise BusinessRuleViolationError(
            f"{previous['full_name']}'s account is already deactivated", rule_id="TRANSFER_SOURCE_INACTIVE"
        )
    if not deactivate_previous and not _remaining_roles(previous):
        raise ValidationError(
            f"{previous['full_name']} has no other staff role. Deactivate their account, or keep them as an admin.",
            field_errors={"deactivate_previous": "Required: the previous admin has no other staff role"},
        )
    return new_admin, previous


def _remaining_roles(user: dict[str, Any]) -> list[str]:
    """The previous admin's staff roles once admin is removed, primary first."""
    return [r for r in _roles(user) if r != ADMIN_ROLE and r not in _NON_STAFF_ROLES]


def _primary_after(user: dict[str, Any], remaining: list[str]) -> str:
    primary = str(user.get("role") or "")
    return primary if primary in remaining else remaining[0]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _assert_tenant_open(tenant_id: str) -> dict[str, Any]:
    """The tenant, unless it is offboarded (its users are gone or going). A suspended tenant can still be recovered."""
    tenant = get_tenant(tenant_id)
    if tenant.get("status") == "offboarded":
        raise BusinessRuleViolationError("The tenant is offboarded", rule_id="TENANT_OFFBOARDED")
    return tenant


def _roles(user: dict[str, Any]) -> list[str]:
    """Every role the user holds, primary (``tenant_user.role``) first; the roles aggregate has no set order."""
    primary = str(user.get("role") or "")
    others = [str(r) for r in (user.get("roles") or []) if r and str(r) != primary]
    return [primary, *others] if primary else others


def _person(row: dict[str, Any] | None, *, fallback: dict[str, Any]) -> dict[str, Any]:
    """The fields the console shows for a person; no email or other contact details."""
    source = row or fallback
    return {
        "id": str(source["id"]),
        "full_name": source.get("full_name"),
        "roles": _roles(source),
        "status": source.get("status"),
    }


def _audit(
    action: PlatformAuditAction,
    actor_id: str,
    tenant_id: str,
    details: dict[str, Any],
    ip_address: str | None,
    *,
    before_state: dict[str, Any] | None = None,
    after_state: dict[str, Any] | None = None,
) -> None:
    """Record the platform side. The action has already happened, so a failed insert is logged, not raised."""
    try:
        insert_platform_audit(
            action=action,
            actor_id=actor_id,
            target_tenant_id=tenant_id,
            details=details,
            ip_address=ip_address,
            before_state=before_state,
            after_state=after_state,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for %s on tenant %s: %s", action, tenant_id, type(exc).__name__)
