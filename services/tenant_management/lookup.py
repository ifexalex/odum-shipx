"""Platform lookup: which tenant does this belong to? (platform audit Phase 3c, C-25, PA-22.)

Support gets "my tracking code doesn't work" or an invoice number from someone who does not say which logistics company
they use. ``find`` matches the exact value against:

* an email address: staff and customer sign-ins (``tenant_user.email``) and customer records (``customer.email``);
* a tracking code (``shipment_tracking.tracking_code``);
* an invoice number (``billing.invoice_number``);
* a release-note reference (``release_note.reference_number``).

It answers with the tenant and the kind of record only (``{tenant_id, company_name, slug, status, record_type}``),
never the record: the platform may know a customer exists at a tenant, not read it. Matches are exact (emails ignore
case), so the route cannot be used to list a tenant's records by prefix. Each lookup is in the platform audit log with
the value masked, and each admin may make 60 an hour.
"""

import logging
import re
from typing import Any

from shared import rate_limit
from shared.db import execute_with_tenant
from shared.exceptions import ValidationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

logger = logging.getLogger(__name__)

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# record type → SQL returning the matching tenant ids. Every value is the parameter %(q)s.
_EMAIL_SOURCES = {
    "user": "SELECT DISTINCT tenant_id FROM tenant_user WHERE lower(email) = lower(%(q)s)",
    "customer": "SELECT DISTINCT tenant_id FROM customer WHERE lower(email) = lower(%(q)s) AND anonymised_at IS NULL",
}
_REFERENCE_SOURCES = {
    "shipment": "SELECT DISTINCT tenant_id FROM shipment_tracking WHERE tracking_code = %(q)s",
    "invoice": "SELECT DISTINCT tenant_id FROM billing WHERE invoice_number = %(q)s",
    "release_note": "SELECT DISTINCT tenant_id FROM release_note WHERE reference_number = %(q)s",
}


def _mask(value: str) -> str:
    if "@" in value:
        local, _, domain = value.partition("@")
        return f"{local[:2]}***@{domain}"
    return f"{value[:3]}***{value[-2:]}" if len(value) > 6 else "***"


def find(ctx: TenantContext, raw: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """Every tenant holding a record that matches ``raw`` exactly, with the record type. ``{query_kind, matches}``.

    Raises:
        ValidationError: Fewer than 3 characters, or more than 254.
        RateLimitExceededError: The admin made 60 lookups in the last hour.
    """
    q = raw.strip()
    if not 3 <= len(q) <= 254:
        raise ValidationError("Enter at least 3 characters", field_errors={"q": "3 to 254 characters"})
    rate_limit.hit(rate_limit.PLATFORM_LOOKUP, ctx.user_id)
    is_email = bool(_EMAIL.match(q))
    sources = _EMAIL_SOURCES if is_email else _REFERENCE_SOURCES

    found: dict[str, set[str]] = {}
    for record_type, sql in sources.items():
        for row in execute_with_tenant(PLATFORM_TENANT_ID, sql, {"q": q}):
            found.setdefault(str(row["tenant_id"]), set()).add(record_type)

    tenants = (
        execute_with_tenant(
            PLATFORM_TENANT_ID,
            "SELECT id, company_name, slug, status FROM tenant WHERE id = ANY(%(ids)s::uuid[]) ORDER BY company_name",
            {"ids": list(found)},
        )
        if found
        else []
    )
    matches = [
        {
            "tenant_id": str(t["id"]),
            "company_name": t["company_name"],
            "slug": t["slug"],
            "status": t["status"],
            "record_types": sorted(found[str(t["id"])]),
        }
        for t in tenants
    ]
    try:
        insert_platform_audit(
            action=PlatformAuditAction.PLATFORM_LOOKUP,
            actor_id=ctx.user_id,
            target_tenant_id=str(matches[0]["tenant_id"]) if len(matches) == 1 else None,
            details={"query": _mask(q), "kind": "email" if is_email else "reference", "matches": len(matches)},
            ip_address=ip_address,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for a lookup: %s", type(exc).__name__)
    return {"query_kind": "email" if is_email else "reference", "matches": matches}
