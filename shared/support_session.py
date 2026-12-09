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
row per request made in a session (method, route with ids replaced, status), called after the handler from
``shared.http_routing.invoke_handler``. It reads the session ``get_tenant_context`` verified (``mark_verified``), not
the log context, which the handler has already cleared by then.

**How a session is proven** (Phase 3, owner decisions IMD-4 (b) and IMD-5 (b), 2026-12-08): the console keeps the
platform admin's own sign-in and names the session in the ``X-Support-Session`` header. ``get_tenant_context`` checks
both together: the caller must be the active platform admin who started that live session. The request then reads the
tenant as ``SUPPORT_USER_ID``, a support identity with Tenant Admin read rights that is no tenant's user. There is no
support token and no signing secret any more, a disabled admin's session stops on their next request, and the real
admin is on every request. Sessions are offered only where every request passes through the shared dispatch, so each
one is recorded: not on AWS Lambda (``available``, IMD-6 (a)).
"""

import logging
import os
import re
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from shared.exceptions import BusinessRuleViolationError
from shared.logging_config import current_support_session

logger = logging.getLogger(__name__)

_MASK = "••••"

#: The request header naming the caller's support session (lower-cased as the dispatchers pass headers).
HEADER = "X-Support-Session"
#: The user a support session reads the tenant as: a support identity, never one of the tenant's users (IMD-5 (b)).
#: Handlers that look the caller up in ``tenant_user`` find nobody, as for any read the tenant's own users would not see.
SUPPORT_USER_ID = "00000000-0000-4000-8000-00000000c0de"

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


# The session ``get_tenant_context`` verified for this request, for ``record_access``. Kept apart from the log context:
# handlers clear that in ``finally``, before the dispatcher records the request. Reset by ``begin_request``.
_verified: ContextVar[SupportSession | None] = ContextVar("support_session_verified", default=None)


def available() -> bool:
    """Whether support sessions are offered here: not on AWS Lambda, which records no session's requests (IMD-6 (a))."""
    return not os.environ.get("AWS_LAMBDA_FUNCTION_NAME")


def requested_session_id(event: dict[str, Any]) -> str | None:
    """The session id the request names in ``X-Support-Session``, or None. Header names are matched in any case."""
    headers = event.get("headers") or {}
    wanted = HEADER.lower()
    for name, value in headers.items():
        if str(name).lower() == wanted and value:
            return str(value).strip() or None
    return None


def begin_request() -> None:
    """Forget the previous request's verified session (the dispatcher calls this before each handler)."""
    _verified.set(None)


def mark_verified(session: SupportSession) -> None:
    """Note that this request was verified as part of ``session`` (``get_tenant_context``), so it is recorded."""
    _verified.set(session)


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
    """Record one request made in a support session. Never raises: a lost record must not fail the response.

    Does nothing unless ``get_tenant_context`` verified the request as part of a session (``mark_verified``).
    """
    verified = _verified.get()
    if verified is None:
        return
    session_id = verified.session_id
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
