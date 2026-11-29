"""Tenant team security, sign-in sessions, sign-out everywhere, and MFA policy (Phase 3, TC-12 & TC-13, D6).

Defaults (per decision D6):
  - ``require_mfa_admins``: ``True`` (MFA required for tenant admins)
  - ``require_mfa_staff``: ``False`` (each tenant chooses for other staff roles)
  - ``session_timeout_minutes``: ``480`` (8 hours, configurable 15..1440)
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from typing import Any

from shared.audit import log_audit
from shared.auth import evict_identity_cache
from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import LogisticsBaseError, ResourceNotFoundError
from shared.platform_identity import token_shows_mfa
from shared.providers import get_identity_provider
from shared.tenant_context import UserRole

from . import repository as repo
from .models import UpdateTenantSecurityRequest

logger = logging.getLogger(__name__)

SECURITY_CONFIG_KEY = "security_settings"

DEFAULT_SECURITY_SETTINGS: dict[str, Any] = {
    "require_mfa_admins": True,
    "require_mfa_staff": False,
    "session_timeout_minutes": 480,
}

_COGNITO_MFA_AMR = frozenset({"mfa", "software_token_mfa", "sms_mfa", "totp", "otp", "fido", "hwk"})


class TenantMfaRequiredError(LogisticsBaseError):
    """403 when the tenant's security policy requires MFA for the caller's role."""

    def __init__(self) -> None:
        super().__init__(
            message="Your company requires multi-factor authentication for your role. Enrol MFA at your next sign-in.",
            error_code="TENANT_MFA_REQUIRED",
            status_code=403,
        )


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def tenant_mfa_enforcement_enabled() -> bool:
    """True when server-side tenant MFA enforcement is active (off in local/test dev shims)."""
    return os.environ.get("TENANT_MFA_ENFORCEMENT", "").strip().lower() == "true"


def token_proves_tenant_mfa(claims: dict[str, Any], auth_provider: str) -> bool:
    """True when the verified ID token proves a second factor was used."""
    if auth_provider == "azure":
        return token_shows_mfa(claims, auth_provider)
    raw_amr = claims.get("cognito:amr") or claims.get("amr") or []
    if isinstance(raw_amr, str):
        raw_amr = [raw_amr]
    return bool(_COGNITO_MFA_AMR & {str(a).lower() for a in raw_amr})


def _read_raw_security_settings(tenant_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(
        tenant_id,
        "SELECT config_value, updated_at FROM tenant_config WHERE tenant_id = %s AND config_key = %s LIMIT 1",
        (tenant_id, SECURITY_CONFIG_KEY),
    )
    stored = rows[0]["config_value"] if rows and isinstance(rows[0].get("config_value"), dict) else {}
    updated_at = rows[0].get("updated_at") if rows else None
    return {
        "require_mfa_admins": bool(stored.get("require_mfa_admins", DEFAULT_SECURITY_SETTINGS["require_mfa_admins"])),
        "require_mfa_staff": bool(stored.get("require_mfa_staff", DEFAULT_SECURITY_SETTINGS["require_mfa_staff"])),
        "session_timeout_minutes": int(
            stored.get("session_timeout_minutes", DEFAULT_SECURITY_SETTINGS["session_timeout_minutes"])
        ),
        "updated_at": _iso(updated_at),
    }


def is_mfa_required_for_roles(settings: dict[str, Any], roles: Any) -> bool:
    """Return True if the tenant's security policy requires MFA for any role in ``roles``."""
    role_names = {r.value if hasattr(r, "value") else str(r) for r in roles}
    if "tenant_admin" in role_names and settings.get("require_mfa_admins", True):
        return True
    other_staff = role_names - {"customer", "tenant_admin"}
    return bool(other_staff and settings.get("require_mfa_staff", False))


def check_tenant_mfa_policy(
    tenant_id: str,
    roles: frozenset[UserRole] | set[UserRole],
    claims: dict[str, Any],
    auth_provider: str,
) -> None:
    """Enforce tenant MFA policy when ``TENANT_MFA_ENFORCEMENT=true``."""
    if not tenant_mfa_enforcement_enabled():
        return
    settings = _read_raw_security_settings(tenant_id)
    if is_mfa_required_for_roles(settings, roles) and not token_proves_tenant_mfa(claims, auth_provider):
        raise TenantMfaRequiredError()


def get_tenant_security_settings(tenant_id: str) -> dict[str, Any]:
    """Return tenant MFA & session policy plus current staff MFA coverage counts."""
    settings = _read_raw_security_settings(tenant_id)
    users = repo.list_users(tenant_id)
    admins_total = 0
    admins_with_mfa = 0
    staff_total = 0
    staff_with_mfa = 0

    for u in users:
        if u.get("status") != "active":
            continue
        u_roles = {str(r) for r in (u.get("roles") or [u.get("role")]) if r}
        if not (u_roles - {"customer"}):
            continue
        enrolled = bool(u.get("mfa_enrolled"))
        if "tenant_admin" in u_roles:
            admins_total += 1
            if enrolled:
                admins_with_mfa += 1
        else:
            staff_total += 1
            if enrolled:
                staff_with_mfa += 1

    return {
        **settings,
        "mfa_enforcement_active": tenant_mfa_enforcement_enabled(),
        "coverage": {
            "admins_total": admins_total,
            "admins_with_mfa": admins_with_mfa,
            "staff_total": staff_total,
            "staff_with_mfa": staff_with_mfa,
        },
    }


def update_tenant_security_settings(
    tenant_id: str,
    req: UpdateTenantSecurityRequest,
    *,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Persist tenant MFA & session timeout settings (tenant_admin only, audited)."""
    before = _read_raw_security_settings(tenant_id)
    new_val = {
        "require_mfa_admins": req.require_mfa_admins,
        "require_mfa_staff": req.require_mfa_staff,
        "session_timeout_minutes": req.session_timeout_minutes,
    }
    repo.upsert_config(tenant_id, SECURITY_CONFIG_KEY, new_val, updated_by=actor_id)
    log_audit(
        tenant_id=tenant_id,
        entity_type="tenant_config",
        entity_id=SECURITY_CONFIG_KEY,
        action="UPDATE",
        actor_id=actor_id,
        actor_role="tenant_admin",
        before_state={k: before[k] for k in new_val},
        after_state=new_val,
        ip_address=ip_address,
    )
    return get_tenant_security_settings(tenant_id)


def record_user_sign_in(tenant_id: str, user_id: str, *, mfa_used: bool = False) -> None:
    """Stamp ``last_sign_in_at`` (and ``mfa_enrolled`` when MFA was used) on ``tenant_user``."""
    try:
        execute_write_with_tenant(
            tenant_id,
            """
            UPDATE tenant_user
            SET last_sign_in_at = NOW(),
                mfa_enrolled = CASE WHEN %(mfa_used)s THEN TRUE ELSE mfa_enrolled END
            WHERE tenant_id = %(tenant_id)s
              AND (id::text = %(user_id)s OR cognito_sub = %(user_id)s)
            RETURNING id
            """,
            {"tenant_id": tenant_id, "user_id": user_id, "mfa_used": mfa_used},
        )
    except Exception as exc:
        logger.debug("Could not stamp last_sign_in_at for user %s: %s", user_id, exc)


def get_user_sessions(tenant_id: str, user_id: str) -> dict[str, Any]:
    """Return sign-in metadata, MFA compliance, and recent session audit events for a staff user (TC-12)."""
    user = repo.get_user_by_id(tenant_id, user_id)
    if not user:
        raise ResourceNotFoundError("user", user_id)

    settings = _read_raw_security_settings(tenant_id)
    u_roles = {str(r) for r in (user.get("roles") or [user.get("role")]) if r}
    mfa_required = is_mfa_required_for_roles(settings, u_roles)

    audit_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT id, action, actor_id, ip_address, created_at
        FROM audit_log
        WHERE tenant_id = %s
          AND entity_type = 'tenant_user'
          AND entity_id = %s
          AND action IN ('USER_SIGNED_OUT', 'STATUS_CHANGE', 'ACCESS_EMAIL_SENT')
        ORDER BY created_at DESC
        LIMIT 20
        """,
        (tenant_id, user_id),
    )
    last_sign_out = next((_iso(r.get("created_at")) for r in audit_rows if r.get("action") == "USER_SIGNED_OUT"), None)

    return {
        "user_id": str(user["id"]),
        "email": user.get("email"),
        "status": user.get("status"),
        "last_sign_in_at": _iso(user.get("last_sign_in_at")),
        "mfa_enrolled": bool(user.get("mfa_enrolled")),
        "mfa_required_for_user": mfa_required,
        "session_timeout_minutes": settings["session_timeout_minutes"],
        "last_sign_out_at": last_sign_out,
        "recent_events": [
            {
                "id": str(r["id"]),
                "action": r["action"],
                "actor_id": str(r["actor_id"]) if r.get("actor_id") else None,
                "ip_address": r.get("ip_address"),
                "created_at": _iso(r.get("created_at")),
            }
            for r in audit_rows
        ],
    }


def sign_out_user_everywhere(
    tenant_id: str,
    user_id: str,
    *,
    actor_id: str | None,
    ip_address: str | None = None,
    actor_role: str = "tenant_admin",
) -> dict[str, Any]:
    """Revoke all active sessions for a staff member across every device (TC-12).

    ``actor_id`` is the acting ``tenant_user`` id, or ``None`` for a platform admin (``actor_role="platform_admin"``),
    who has no row in the tenant (``audit_log.actor_id`` references ``tenant_user``).
    """
    user = repo.get_user_by_id(tenant_id, user_id)
    if not user:
        raise ResourceNotFoundError("user", user_id)

    email = user.get("email")
    if email:
        get_identity_provider().global_sign_out(email)
    evict_identity_cache(str(user["id"]))

    signed_out_at = datetime.now(UTC).isoformat()
    log_audit(
        tenant_id=tenant_id,
        entity_type="tenant_user",
        entity_id=str(user["id"]),
        action="USER_SIGNED_OUT",
        actor_id=actor_id,
        actor_role=actor_role,
        after_state={"signed_out_everywhere": True, "signed_out_at": signed_out_at},
        ip_address=ip_address,
    )
    return {
        "user_id": str(user["id"]),
        "signed_out_at": signed_out_at,
        "message": "User signed out of all active sessions.",
    }
