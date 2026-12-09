"""Audit logging helper.

Writes immutable audit records to the `audit_log` table (defined in Task 05b).
Audit failures are swallowed and logged as WARNING so they never break primary
business operations.
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from shared import support_session
from shared.observability import record_failure

logger = logging.getLogger(__name__)

# Fields that must never appear in plaintext in audit JSONB snapshots.
# Redacted to "***" before storage (recursively across nested dicts/lists).
_AUDIT_SENSITIVE_FIELDS = frozenset(
    {
        "id_number",  # passport / national ID (pickup_record)
        "account_number",  # bank account (refund_request)
        "account_name",  # account holder name (refund_request)
        "bank_name",  # bank name (refund_request)
        "delegate_phone",  # delegate collector phone (pickup_record)
        "collected_by_phone",  # collector phone (pickup_record)
        "delivery_address",  # GDPR Art. 17 customer street/delivery PII
        "secret",
        "secret_key",
        "secret_key_encrypted",
        "api_key",
        "access_token",
        "server_token",
        "password",
        "refresh_token",
        "token",
    }
)


def _mask_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("***" if str(k).lower() in _AUDIT_SENSITIVE_FIELDS else _mask_value(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_value(item) for item in value]
    return value


def _mask_sensitive(state: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a copy of state with sensitive fields replaced by '***' recursively."""
    if not state:
        return state
    masked: dict[str, Any] = _mask_value(state)
    return masked


def log_audit(
    tenant_id: str,
    entity_type: str,
    entity_id: str,
    action: str,
    actor_id: str | None,
    actor_role: str,
    before_state: dict[str, Any] | None = None,
    after_state: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> None:
    """Insert an audit record into the audit_log table.

    This function is designed to be called after a successful write operation.
    It will NOT raise exceptions — any failure is logged as a warning.

    Args:
        tenant_id: Tenant that owns the entity.
        entity_type: e.g. "packing_list", "claim", "tenant".
        entity_id: UUID of the affected entity.
        action: One of CREATE, UPDATE, DELETE, STATUS_CHANGE.
        actor_id: Cognito sub of the user performing the action, or None for
            a system-triggered action with no human actor (e.g. a webhook or
            scheduled job) — audit_log.actor_id is a `UUID REFERENCES
            tenant_user(id)` column, so a placeholder string like "system"
            or "gateway" is not a valid value and silently fails the insert
            (caught by this function's own try/except, logged as a WARNING,
            never raised) rather than actually being recorded. Pass None,
            not a placeholder, and use actor_role to say who/what it was.
        actor_role: Role string of the actor (e.g. "system" for the case above).
        before_state: Dict snapshot of the entity before the change (optional).
        after_state: Dict snapshot of the entity after the change (optional).
        ip_address: Source IP address from the request (optional).

    During a support session the record goes to the platform audit log instead, under the platform admin who started
    the session (``_log_support_activity``): the tenant's log shows only its own users, and an action support took is
    never attributed to the Tenant Admin whose role the session borrowed (impersonation audit IM-08, IMD-1).
    """
    session = support_session.current()
    if session is not None:
        _log_support_activity(session, tenant_id, entity_type, entity_id, action, before_state, after_state, ip_address)
        return
    try:
        import json

        from shared.db import execute_write_with_tenant
        from shared.tenant_context import PLATFORM_TENANT_ID

        audit_id = str(uuid.uuid4())
        created_at = datetime.now(UTC).isoformat()

        query = """
            INSERT INTO audit_log (
                id, tenant_id, entity_type, entity_id, action,
                actor_id, actor_role, before_state, after_state,
                ip_address, created_at
            ) VALUES (
                %(id)s, %(tenant_id)s, %(entity_type)s, %(entity_id)s, %(action)s,
                %(actor_id)s, %(actor_role)s, %(before_state)s::jsonb, %(after_state)s::jsonb,
                %(ip_address)s, %(created_at)s
            )
        """
        params: dict[str, Any] = {
            "id": audit_id,
            "tenant_id": tenant_id,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action": action,
            "actor_id": actor_id,
            "actor_role": actor_role,
            "before_state": json.dumps(_mask_sensitive(before_state), default=str) if before_state else None,
            "after_state": json.dumps(_mask_sensitive(after_state), default=str) if after_state else None,
            "ip_address": ip_address,
            "created_at": created_at,
        }

        # Use PLATFORM scope so audit records are written regardless of tenant RLS
        execute_write_with_tenant(PLATFORM_TENANT_ID, query, params)

        logger.info(
            "Audit record written",
            extra={
                "audit_id": audit_id,
                "tenant_id": tenant_id,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "action": action,
                "actor_id": actor_id,
            },
        )

    except Exception as exc:
        # Audit must never break primary operations, but a lost audit record raises an alarm (audit OPS-04).
        record_failure("audit_write")
        logger.warning(
            "Failed to write audit record: %s",
            exc,
            extra={
                "tenant_id": tenant_id,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "action": action,
            },
        )


def _log_support_activity(
    session: support_session.SupportSession,
    tenant_id: str,
    entity_type: str,
    entity_id: str,
    action: str,
    before_state: dict[str, Any] | None,
    after_state: dict[str, Any] | None,
    ip_address: str | None,
) -> None:
    """Record a support session's tenant audit event in the platform audit log. Never raises, like ``log_audit``."""
    from shared.platform_audit import PlatformAuditAction, insert_platform_audit

    try:
        insert_platform_audit(
            action=PlatformAuditAction.SUPPORT_SESSION_ACTIVITY,
            actor_id=session.impersonated_by,
            target_tenant_id=tenant_id,
            details={
                "session_id": session.session_id,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "action": action,
            },
            ip_address=ip_address,
            before_state=_mask_sensitive(before_state),
            after_state=_mask_sensitive(after_state),
        )
    except Exception as exc:
        # insert_platform_audit has already counted the failure (audit_write); the caller's operation goes on.
        logger.warning("Failed to write support session audit record: %s", type(exc).__name__)
