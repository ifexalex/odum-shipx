"""Platform Admin impersonation service.

Platform admins may "impersonate" a tenant's Tenant Admin for support/debugging:
  - Read-only (GET/HEAD only)
  - Fully audited (IMPERSONATION_START / IMPERSONATION_END)
  - Auto-expiring after 30 minutes
  - Accountable (platform audit Phase 3c, C-23, decision D5): every session states a reason (and optionally a support
    ticket), every platform admin sees the live sessions and any of them can end one, and an ended session's token is
    refused on its next request (``shared.impersonation_sessions``, checked by ``shared.auth.get_tenant_context``).
    The tenant does not see sessions in its own activity log (decision 7.62, kept by D5); the terms of service say
    support may look.

Token format: HS256 JWT signed with the impersonation secret (``shared.signing_secrets.IMPERSONATION``:
``IMPERSONATION_SECRET``, generated per environment by Terraform, or a provider secret named by
``IMPERSONATION_SECRET_ARN``). Step-up and the sign-in cookie have secrets of their own.

The token carries:
  {
    "sub":            target_user_id,
    "tenant_id":      target_tenant_id,
    "role":           "tenant_admin",
    "impersonated_by": platform_admin_id,
    "session_id":     session_id,
    "read_only":      true,
    "exp":            unix_timestamp,
    "iat":            unix_timestamp,
  }

Authorizer: The Lambda authorizer at services/authorizer/handler.py
accepts both Cognito JWTs (validated against Cognito JWKS) and ShipX
impersonation tokens (validated by this module). If it detects an
impersonation token (header "X-Token-Type: impersonation"), it calls
verify_impersonation_token() and checks that the session is still active.

Terraform changes required (services/authorizer/ Lambda):
  1. Remove the native JWT authorizer from api-gateway/main.tf
  2. Add an aws_apigatewayv2_authorizer resource of type REQUEST pointing
     to the authorizer Lambda ARN
  3. Grant the authorizer Lambda IAM permission to call the DB (within VPC)
  4. Pass IMPERSONATION_SECRET_ARN and COGNITO_JWKS_URL to the authorizer Lambda
  5. All existing authenticated routes keep their authorizer_id pointing at
     the new REQUEST authorizer
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from shared import impersonation_sessions, signing_secrets
from shared.db import execute_with_tenant, execute_write_with_tenant, tenant_transaction
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError
from shared.tenant_context import PLATFORM_TENANT_ID

logger = logging.getLogger(__name__)

_SESSION_TTL_MINUTES = 30


# ---------------------------------------------------------------------------
# Token signing helpers
# ---------------------------------------------------------------------------


def _get_signing_secret() -> str:
    """Return the HS256 signing secret.

    Raises:
        SigningSecretNotConfiguredError: (503) on a deployed runtime without the secret.
    """
    return signing_secrets.get(signing_secrets.IMPERSONATION)


def _mint_token(payload: dict[str, Any], secret: str) -> str:
    """Produce a signed HS256 JWT."""
    import jwt

    return str(jwt.encode(payload, secret, algorithm="HS256"))


def verify_impersonation_token(token: str) -> dict[str, Any]:
    """Validate a ShipX impersonation JWT and return its claims.

    Raises:
        jwt.InvalidTokenError: when the token is malformed, signed with another key or algorithm, or expired.
        SigningSecretNotConfiguredError: (503) on a deployed runtime without the signing secret.
    """
    import jwt

    return dict(jwt.decode(token, _get_signing_secret(), algorithms=["HS256"]))


# ---------------------------------------------------------------------------
# DB helpers (platform-scoped — no RLS on impersonation_session)
# ---------------------------------------------------------------------------


def _get_tenant_admin(target_tenant_id: str) -> dict[str, Any] | None:
    """Return an active tenant_admin user (primary or secondary role) for a given tenant, or None."""
    rows = execute_with_tenant(
        target_tenant_id,
        """
        SELECT tu.id AS user_id, tu.full_name
        FROM tenant_user tu
        LEFT JOIN tenant_user_role tur ON tur.tenant_user_id = tu.id AND tur.tenant_id = tu.tenant_id
        WHERE tu.tenant_id = %s
          AND tu.status = 'active'
          AND (tu.role = 'tenant_admin' OR tur.role = 'tenant_admin')
        ORDER BY (tu.role = 'tenant_admin') DESC, tu.created_at ASC
        LIMIT 1
        """,
        (target_tenant_id,),
    )
    return rows[0] if rows else None


def end_all_sessions_for_tenant(
    target_tenant_id: str,
    reason: str = "tenant_suspended",
    *,
    end_reason: str | None = None,
    actor_id: str | None = None,
    ip_address: str | None = None,
) -> int:
    """End every live session in a tenant that is being suspended or offboarded. Returns how many ended.

    ``actor_id`` is the platform admin (token subject) behind the suspension, or ``None`` for a platform job.
    """
    return _end_matching(
        "target_tenant_id = %(match)s",
        target_tenant_id,
        end_reason=end_reason or reason,
        actor_id=actor_id,
        ip_address=ip_address,
    )


def end_all_sessions_by_admin(
    platform_user_id: str,
    subject: str | None,
    *,
    end_reason: str = "admin_disabled",
    actor_id: str | None = None,
    ended_by: str | None = None,
    ip_address: str | None = None,
) -> int:
    """End every live session a platform admin started, when that admin is disabled (impersonation audit IM-05).

    A session started before the platform directory existed (migration 076) has no ``platform_user_id``, only the
    starter's token subject, so both are matched. Returns how many ended.
    """
    clause = "platform_user_id = %(match)s"
    if subject:
        clause = "(platform_user_id = %(match)s OR platform_admin_id = %(subject)s)"
    return _end_matching(
        clause,
        platform_user_id,
        end_reason=end_reason,
        actor_id=actor_id,
        ended_by=ended_by,
        ip_address=ip_address,
        extra={"subject": subject},
    )


def _end_matching(
    clause: str,
    match: str,
    *,
    end_reason: str,
    actor_id: str | None,
    ip_address: str | None,
    ended_by: str | None = None,
    extra: dict[str, Any] | None = None,
) -> int:
    """End the live sessions matching ``clause``; one IMPERSONATION_END audit row and one eviction for each.

    The update and the audit rows share a transaction, so a session never ends without its record (IM-10). The
    eviction runs after the commit: an eviction that failed would only leave the token usable until the session cache
    entry expires, and the next lookup reads the ended row.
    """
    from shared.db import execute_write_with_tenant_many

    from .repository import insert_platform_audit

    with tenant_transaction(PLATFORM_TENANT_ID):
        ended = execute_write_with_tenant_many(
            PLATFORM_TENANT_ID,
            f"""
            UPDATE impersonation_session
            SET ended_at = NOW(), end_reason = %(reason)s, ended_by = %(ended_by)s
            WHERE {clause} AND ended_at IS NULL
            RETURNING id, target_tenant_id, platform_admin_id
            """,
            {"match": match, "reason": end_reason, "ended_by": ended_by, **(extra or {})},
        )
        for row in ended:
            insert_platform_audit(
                action="IMPERSONATION_END",
                actor_id=actor_id,
                target_tenant_id=str(row["target_tenant_id"]),
                details={
                    "session_id": str(row["id"]),
                    "end_reason": end_reason,
                    "started_by": str(row.get("platform_admin_id") or ""),
                },
                ip_address=ip_address,
            )
    for row in ended:
        impersonation_sessions.evict(str(row["id"]))
    return len(ended)


def _get_tenant_status(target_tenant_id: str) -> str | None:
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT status FROM tenant WHERE id = %s LIMIT 1",
        (target_tenant_id,),
    )
    return rows[0]["status"] if rows else None


def _create_session(data: dict[str, Any]) -> dict[str, Any] | None:
    return execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        INSERT INTO impersonation_session (
            id, platform_admin_id, target_tenant_id, target_user_id,
            target_role, read_only, started_at, expires_at, reason, ticket_ref, platform_user_id
        ) VALUES (
            %(id)s, %(platform_admin_id)s, %(target_tenant_id)s, %(target_user_id)s,
            %(target_role)s, %(read_only)s, %(started_at)s, %(expires_at)s, %(reason)s, %(ticket_ref)s,
            %(platform_user_id)s
        ) RETURNING *
        """,
        data,
    )


def _end_session(session_id: str, reason: str, ended_by: str | None = None) -> dict[str, Any] | None:
    return execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE impersonation_session
        SET ended_at = NOW(), end_reason = %(reason)s, ended_by = %(ended_by)s
        WHERE id = %(id)s AND ended_at IS NULL
        RETURNING *
        """,
        {"id": session_id, "reason": reason, "ended_by": ended_by},
    )


def get_active_session(session_id: str) -> dict[str, Any] | None:
    """Return an impersonation_session row if it's live: not ended, not expired, and its starter still active."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"SELECT s.* FROM impersonation_session s WHERE s.id = %s AND {impersonation_sessions.LIVE_CONDITION} LIMIT 1",
        (session_id,),
    )
    return rows[0] if rows else None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def start_impersonation(
    platform_admin_id: str,
    target_tenant_id: str,
    ip_address: str | None = None,
    *,
    reason: str,
    ticket_ref: str | None = None,
    platform_user_id: str | None = None,
) -> dict[str, Any]:
    """Create an impersonation session and mint a short-lived HS256 token.

    ``reason`` (required) and ``ticket_ref`` are stored on the session and in the platform audit row.

    Returns: {"session_id", "token", "expires_at", "target_user_id", "target_tenant_id", "read_only", and for the
    console's banner (impersonation audit IM-13) "tenant_name", "target_user_name" and "started_by_name"}.

    Raises:
        ResourceNotFoundError: if the tenant does not exist.
        BusinessRuleViolationError: if the tenant is not active, or has no active tenant_admin.
        SigningSecretNotConfiguredError: (503) if no signing secret is configured; nothing is written.
    """
    tenant_status = _get_tenant_status(target_tenant_id)
    if not tenant_status:
        raise ResourceNotFoundError("tenant", target_tenant_id)
    if tenant_status != "active":
        raise BusinessRuleViolationError(
            f"Cannot impersonate tenant in status '{tenant_status}' — must be active",
            rule_id="TENANT_NOT_ACTIVE",
        )

    target_user = _get_tenant_admin(target_tenant_id)
    if not target_user:
        raise BusinessRuleViolationError(
            "Target tenant has no active tenant_admin user",
            rule_id="NO_TENANT_ADMIN",
        )

    names = _banner_names(target_tenant_id, platform_user_id)

    session_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=_SESSION_TTL_MINUTES)
    target_user_id = str(target_user["user_id"])

    # Sign before anything is written (impersonation audit IM-02). Until 2026-12-07 the session row was inserted first,
    # so a missing secret left an "active" session with no audit row behind every failed attempt. A missing secret now
    # raises SigningSecretNotConfiguredError (503) here, with nothing written.
    payload: dict[str, Any] = {
        "sub": target_user_id,
        "tenant_id": target_tenant_id,
        "role": "tenant_admin",
        "impersonated_by": platform_admin_id,
        "session_id": session_id,
        "read_only": True,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = _mint_token(payload, _get_signing_secret())

    # Logged to platform_audit_log, not the tenant's own audit_log — this is
    # a platform-admin action performed *on* a tenant, not a tenant-side
    # business event, and reported directly by the user as something a
    # tenant admin should never see in their own activity log. Visible to
    # platform admins only, via PlatformAuditLog.tsx. Also fixes a real bug
    # found in the same pass: shared.audit.log_audit() writes to a table
    # whose `action` column used to be CHECK-constrained to
    # CREATE/UPDATE/DELETE/STATUS_CHANGE — "IMPERSONATION_START" isn't one
    # of those, so every call here silently failed the insert since this
    # code was written (see migration 045). platform_audit_log.action has
    # no such constraint.
    from .repository import insert_platform_audit

    # The session and its audit row commit together or not at all: a session never exists without its start record.
    with tenant_transaction(PLATFORM_TENANT_ID):
        session = _create_session(
            {
                "id": session_id,
                "platform_admin_id": platform_admin_id,
                "target_tenant_id": target_tenant_id,
                "target_user_id": target_user_id,
                "target_role": "tenant_admin",
                "read_only": True,
                "started_at": now.isoformat(),
                "expires_at": expires_at.isoformat(),
                "reason": reason,
                "ticket_ref": ticket_ref,
                "platform_user_id": platform_user_id,
            }
        )
        if not session:
            raise RuntimeError("Failed to create impersonation session")
        insert_platform_audit(
            action="IMPERSONATION_START",
            actor_id=platform_admin_id,
            target_tenant_id=target_tenant_id,
            details={
                "session_id": session_id,
                "target_user_id": target_user_id,
                "expires_at": expires_at.isoformat(),
                "reason": reason,
                "ticket_ref": ticket_ref,
            },
            ip_address=ip_address,
        )
    from shared import security_events

    security_events.record(
        "impersonation_started",
        tenant_id=target_tenant_id,
        actor_ref=platform_admin_id,
        ip_address=ip_address,
        detail={"session_id": session_id},
    )

    return {
        "session_id": session_id,
        "token": token,
        "expires_at": expires_at.isoformat(),
        "target_user_id": target_user_id,
        "target_tenant_id": target_tenant_id,
        "read_only": True,
        "tenant_name": names.get("tenant_name"),
        "target_user_name": target_user.get("full_name"),
        "started_by_name": names.get("started_by_name"),
    }


def _banner_names(target_tenant_id: str, platform_user_id: str | None) -> dict[str, Any]:
    """The tenant's name and the starting admin's, for the console's banner. Before 2026-12-07 the banner printed the
    starter's token subject, an id (IM-13)."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT t.company_name AS tenant_name, pu.name AS started_by_name
        FROM tenant t LEFT JOIN platform_user pu ON pu.id = %(platform_user_id)s
        WHERE t.id = %(tenant_id)s
        """,
        {"tenant_id": target_tenant_id, "platform_user_id": platform_user_id},
    )
    return rows[0] if rows else {}


def end_impersonation(
    session_id: str,
    platform_admin_id: str,
    end_reason: str = "manual",
    ip_address: str | None = None,
    *,
    ended_by: str | None = None,
) -> dict[str, Any]:
    """End an active impersonation session by session_id. Any platform admin may end anyone's (Phase 3c).

    ``ended_by`` is the ending admin's directory id. The session's token is refused from the next request.

    Raises ResourceNotFoundError if the session doesn't exist or is already ended.
    """
    active = get_active_session(session_id)
    if not active:
        raise ResourceNotFoundError("impersonation_session", session_id)

    ended = _end_session(session_id, end_reason, ended_by)
    if not ended:
        raise ResourceNotFoundError("impersonation_session", session_id)
    impersonation_sessions.evict(session_id)

    target_tenant_id = str(active["target_tenant_id"])
    from .repository import insert_platform_audit

    insert_platform_audit(
        action="IMPERSONATION_END",
        actor_id=platform_admin_id,
        target_tenant_id=target_tenant_id,
        details={
            "session_id": session_id,
            "end_reason": end_reason,
            "started_by": str(active.get("platform_admin_id") or ""),
        },
        ip_address=ip_address,
    )

    return {"session_id": session_id, "ended_at": str(ended.get("ended_at")), "end_reason": end_reason}


def assert_read_only(method: str) -> None:
    """Raise BusinessRuleViolationError if the HTTP method is mutating.

    Call this in any handler that has detected an impersonation context.
    """
    if method not in ("GET", "HEAD", "OPTIONS"):
        raise BusinessRuleViolationError(
            "Impersonation sessions are read-only — mutating requests are not allowed",
            rule_id="IMPERSONATION_READ_ONLY",
        )


_LIST_SQL = """
    SELECT s.id, s.target_tenant_id, t.company_name AS tenant_name, t.slug AS tenant_slug, s.started_at, s.expires_at,
           s.ended_at, s.end_reason, s.reason, s.ticket_ref, s.read_only,
           COALESCE(starter.name, legacy.name) AS admin_name, ender.name AS ended_by_name
    FROM impersonation_session s
    JOIN tenant t ON t.id = s.target_tenant_id
    LEFT JOIN platform_user starter ON starter.id = s.platform_user_id
    LEFT JOIN platform_user legacy
        ON s.platform_user_id IS NULL
       AND (legacy.subject = s.platform_admin_id OR s.platform_admin_id = ANY(legacy.previous_subjects))
    LEFT JOIN platform_user ender ON ender.id = s.ended_by
"""


def list_sessions(*, active_only: bool, limit: int = 100) -> list[dict[str, Any]]:
    """Sessions across every tenant, newest first: the live ones, or the latest ``limit`` of all (Phase 3c, C-23)."""
    where = "WHERE s.ended_at IS NULL AND s.expires_at > NOW()" if active_only else ""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID, f"{_LIST_SQL} {where} ORDER BY s.started_at DESC LIMIT %(limit)s", {"limit": limit}
    )
    moment = datetime.now(UTC)
    return [
        {
            **{k: v for k, v in r.items() if k not in ("id", "target_tenant_id")},
            "id": str(r["id"]),
            "target_tenant_id": str(r["target_tenant_id"]),
            "active": r.get("ended_at") is None and r["expires_at"] > moment,
        }
        for r in rows
    ]
