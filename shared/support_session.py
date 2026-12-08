"""What a support (impersonation) session may see and where its records go (impersonation audit Phase 1).

A platform admin in a support session reads the tenant's data as its Tenant Admin, read-only. Three limits apply on
top of read-only (owner decisions IMD-1 and IMD-2, 2026-12-07):

* **Masked secrets.** Refund bank details are shown masked (``mask``). Customer phone and email stay visible: support
  needs them to find the record a ticket is about.
* **No exports.** A file download takes the tenant's data out of the console, beyond the session's end and its audit
  trail, so every export and document download is refused (``refuse_export``).
* **Hidden from the tenant.** An audited action during a session is written to the platform audit log under the
  platform admin, never to the tenant's activity log (``shared.audit.log_audit``), so the tenant's log keeps showing
  only its own users (decision 7.62, kept by D5 and IMD-1).

The session is bound per request by ``shared.auth.get_tenant_context`` (``shared.logging_config.bind_support_session``)
and cleared with the rest of the request context, so these checks need nothing threaded through the services.

**What a session opened** (impersonation audit IM-09, Phase 2): ``record_access`` writes one ``support_session_access``
row per request made with a support token (method, route with ids replaced, status), called after the handler from
``shared.http_routing.invoke_handler``. It reads the session from the request's verified claims, not the request
context, which the handler has already cleared by then.
"""

import logging
import re
from dataclasses import dataclass
from typing import Any

from shared.exceptions import BusinessRuleViolationError
from shared.logging_config import current_support_session

logger = logging.getLogger(__name__)

_MASK = "••••"

# The final path segments that hand the caller a file.
_EXPORT_SEGMENTS = frozenset({"export", "download"})
# Exceptions: paths that end in one of those segments but only report on an export, without its data.
_EXPORT_STATUS_PATHS = frozenset({"/v1/tenant/export"})


@dataclass(frozen=True)
class SupportSession:
    """The support session behind the current request."""

    session_id: str
    impersonated_by: str


def current() -> SupportSession | None:
    """The support session behind the current request, or None outside one."""
    bound = current_support_session()
    return SupportSession(session_id=bound[0], impersonated_by=bound[1]) if bound else None


def mask(value: str | None, *, keep_last: int = 0) -> str | None:
    """``value`` as support may see it: masked during a support session, unchanged otherwise.

    Args:
        value: The plaintext. ``None`` and the empty string are returned unchanged.
        keep_last: How many trailing characters to leave readable (an account number's last four, so support can
            confirm which account a customer means). Never more than half the value.
    """
    if not value or current() is None:
        return value
    keep = min(keep_last, len(value) // 2)
    return f"{_MASK}{value[-keep:]}" if keep else _MASK


def is_export_path(path: str) -> bool:
    """Whether a request to ``path`` returns an export or a document download."""
    normalised = path.rstrip("/")
    if normalised in _EXPORT_STATUS_PATHS:
        return False
    return normalised.rsplit("/", 1)[-1] in _EXPORT_SEGMENTS


def refuse_export(path: str) -> None:
    """Refuse an export or a download during a support session.

    Raises:
        BusinessRuleViolationError: ``IMPERSONATION_EXPORT_BLOCKED`` when a session is in progress and ``path`` is an
            export.
    """
    if current() is not None and is_export_path(path):
        raise BusinessRuleViolationError(
            "Exports and downloads are not available in a support session.",
            rule_id="IMPERSONATION_EXPORT_BLOCKED",
        )


# A path segment kept as typed: a lowercase resource or action name (``customers``, ``packing-lists``, ``export``).
# Anything else (an id, a tracking code, an invoice number) becomes ``{id}``, so the record holds no reference a
# tenant's customer could be found by.
_STATIC_SEGMENT = re.compile(r"^[a-z][a-z-]{0,62}$")
_MAX_ROUTE = 300


def route_template(path: str) -> str:
    """``path`` with every segment that is not a resource name replaced by ``{id}``, and no query string.

    ``/v1/customers/3f0c…/export?x=1`` → ``/v1/customers/{id}/export``. The version segment is kept.
    """
    parts = path.split("?", 1)[0].strip("/").split("/")
    kept = [p if (i == 0 and p.startswith("v")) or _STATIC_SEGMENT.match(p) else "{id}" for i, p in enumerate(parts) if p]
    return ("/" + "/".join(kept))[:_MAX_ROUTE]


def record_access(event: dict[str, Any], response: dict[str, Any]) -> None:
    """Record one request made with a support token. Never raises: a lost record must not fail the response.

    Does nothing for a request without a support session's claims.
    """
    claims = (event.get("requestContext") or {}).get("authorizer", {}).get("claims") or {}
    session_id = claims.get("session_id") if claims.get("impersonated_by") else None
    if not session_id:
        return
    http = (event.get("requestContext") or {}).get("http") or {}
    try:
        from shared.db import execute_write_with_tenant
        from shared.tenant_context import PLATFORM_TENANT_ID

        execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            INSERT INTO support_session_access (session_id, method, route, status)
            VALUES (%(session_id)s, %(method)s, %(route)s, %(status)s)
            RETURNING id
            """,
            {
                "session_id": str(session_id),
                "method": str(http.get("method") or "GET").upper(),
                "route": route_template(str(http.get("path") or "/")),
                "status": int(response.get("statusCode") or 500),
            },
        )
    except Exception as exc:
        from shared.observability import record_failure

        record_failure("audit_write")
        logger.warning("Support session access record failed: %s", type(exc).__name__)


def list_access(session_id: str, *, limit: int = 500) -> list[dict[str, Any]]:
    """What a session opened, oldest first (at most ``limit`` requests)."""
    from shared.db import execute_with_tenant
    from shared.tenant_context import PLATFORM_TENANT_ID

    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT method, route, status, created_at FROM support_session_access
        WHERE session_id = %(session_id)s ORDER BY created_at, id LIMIT %(limit)s
        """,
        {"session_id": session_id, "limit": limit},
    )
    return [{**r, "created_at": r["created_at"].isoformat() if r.get("created_at") else None} for r in rows]
