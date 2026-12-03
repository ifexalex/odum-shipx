"""Security events: refusals and support sessions the backend sees (platform audit Phase 5a, C-32, migration 093).

``record(kind, ...)`` writes one ``security_event`` row for the platform console's Security events view. It is called
where the refusal happens (``shared/rate_limit``, ``shared/tenant_context``, ``shared/auth``, the step-up and
impersonation services). It never raises and never blocks the request it describes:

* the same event (kind, tenant, actor, address, detail) is written at most once a minute per process, so a flood of
  refusals costs one row a minute, not one per request;
* it writes nothing where ``SECURITY_EVENTS=off``: the AWS auth Lambda, which runs outside the VPC and cannot reach
  the database (a connection attempt there would only time out);
* a failed write is logged at WARNING and dropped.

The request id, tenant and user come from the log context (``shared/logging_config``); callers pass only what is
specific to the event. ``detail`` carries ids, policy names and short hashes only: never a name, email, phone number
or raw identifier.
"""

import hashlib
import json
import logging
import os
import time
from typing import Any

logger = logging.getLogger(__name__)

KINDS = frozenset(
    {
        "rate_limited",
        "step_up_failed",
        "cross_tenant_refused",
        "permission_refused",
        "impersonation_started",
        "ended_session_token",
    }
)
#: Seconds during which the same event is not written again by this process.
DEDUPE_SECONDS = 60
_recent: dict[str, float] = {}
_MAX_RECENT = 2000


def enabled() -> bool:
    """False where this process must not write security events (``SECURITY_EVENTS=off``)."""
    return os.environ.get("SECURITY_EVENTS", "on").strip().lower() not in {"off", "false", "0", "no"}


def fingerprint(value: str) -> str:
    """A short, stable hash of an identifier, so events about the same one can be grouped without storing it."""
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()[:12]


def _is_uuid(value: str | None) -> bool:
    if not value:
        return False
    try:
        import uuid

        uuid.UUID(value)
        return True
    except ValueError:
        return False


def record(
    kind: str,
    *,
    tenant_id: str | None = None,
    actor_ref: str | None = None,
    ip_address: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Write one security event; never raises.

    Args:
        kind: One of ``KINDS``.
        tenant_id: The tenant involved; defaults to the one bound in the log context. Ignored unless a UUID.
        actor_ref: Who (a Cognito ``sub`` or user id); defaults to the bound user.
        ip_address: The client address, when known.
        detail: Ids, policy names and hashes only.
    """
    if kind not in KINDS:
        logger.warning("Unknown security event kind %s dropped", kind)
        return
    if not enabled():
        return
    try:
        from shared.logging_config import current_request_id, current_tenant_id, current_user_id

        tenant = tenant_id or current_tenant_id()
        actor = actor_ref or current_user_id()
        body = detail or {}
        key = json.dumps([kind, tenant, actor, ip_address, body], sort_keys=True, default=str)
        now = time.monotonic()
        if _recent.get(key, 0.0) > now:
            return
        if len(_recent) >= _MAX_RECENT:
            _recent.clear()
        _recent[key] = now + DEDUPE_SECONDS

        from shared.db import execute_write_with_tenant
        from shared.tenant_context import PLATFORM_TENANT_ID

        execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            INSERT INTO security_event (kind, tenant_id, actor_ref, ip_address, request_id, detail)
            VALUES (%(kind)s, %(tenant_id)s, %(actor_ref)s, %(ip)s, %(request_id)s, %(detail)s::jsonb)
            RETURNING id
            """,
            {
                "kind": kind,
                "tenant_id": tenant if _is_uuid(tenant) else None,
                "actor_ref": (actor or None) and str(actor)[:128],
                "ip": (ip_address or None) and ip_address[:64],
                "request_id": (current_request_id() or None) and str(current_request_id())[:128],
                "detail": json.dumps(body, default=str),
            },
        )
    except Exception as exc:
        logger.warning("Security event %s not recorded: %s", kind, type(exc).__name__)


def reset() -> None:
    """Forget what was recently written (tests)."""
    _recent.clear()
