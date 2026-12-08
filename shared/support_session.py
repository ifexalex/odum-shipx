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
"""

from dataclasses import dataclass

from shared.exceptions import BusinessRuleViolationError
from shared.logging_config import current_support_session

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
