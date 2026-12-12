"""Customers, their accounts, and their personal data.

The tenant's customer records, GDPR erasure and export, public self-registration, and account-creation invites.

Split out of ``service.py`` (audit BE-13); ``service`` re-exports every public function, so callers are unchanged.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from shared.app_urls import MissingBaseUrlError, invite_url, login_url
from shared.audit import log_audit
from shared.auth import evict_identity_cache
from shared.db import tenant_transaction
from shared.exceptions import (
    BusinessRuleViolationError,
    DuplicateResourceError,
    ResourceNotFoundError,
)
from shared.providers import get_identity_provider

from . import repository as repo
from .models import (
    AcceptCustomerInviteRequest,
    CustomerRegistrationRequest,
)

if TYPE_CHECKING:
    pass
from .users import _revoke_login

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Customer management
# ---------------------------------------------------------------------------


def _normalize_customer_phones(tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Canonicalise `phone`/`whatsapp` to E.164 before a customer write.

    Applied on every customer write path (staff create/update here; import
    and self-registration normalise inline where they resolve the tenant's
    dial code themselves) so imported, self-registered, and admin-created
    rows for the same person converge on one phone value instead of
    duplicating under `08012345678` vs `+2348012345678`.
    """
    from shared.phone import dial_code_for_country, normalize_phone

    if "phone" not in data and "whatsapp" not in data:
        return data
    tenant = repo.get_tenant_by_id(tenant_id)
    dial_code = dial_code_for_country(tenant.get("destination_country") if tenant else None)
    normalized = dict(data)
    if "phone" in data:
        normalized["phone"] = normalize_phone(data["phone"], dial_code)
    if "whatsapp" in data:
        normalized["whatsapp"] = normalize_phone(data["whatsapp"], dial_code)
    return normalized


def create_customer(
    tenant_id: str,
    data: dict[str, Any],
    actor_id: str,
    request_id: str = "",
    ip_address: str | None = None,
    actor_role: str = "staff",
) -> dict[str, Any]:
    # Accept both "full_name" and "name" — normalise to "name" for storage
    if "full_name" in data and "name" not in data:
        data = {**data, "name": data["full_name"]}
    # Never allow HTTP callers to arbitrarily link customer.user_id or spoof consent_given_at.
    sanitized = {k: v for k, v in data.items() if k not in ("user_id", "consent_given_at")}
    sanitized = _normalize_customer_phones(tenant_id, sanitized)
    customer = repo.create_customer(tenant_id, sanitized)
    if customer is None:
        raise RuntimeError("create_customer returned None unexpectedly")
    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=str(customer["id"]),
        action="CREATE",
        actor_id=actor_id,
        actor_role=actor_role,
        after_state=customer,
        ip_address=ip_address,
    )
    return customer


def get_customer_stats(tenant_id: str) -> dict[str, int]:
    """Tenant-wide customer aggregates for the list stats row (SQL-computed)."""
    return repo.get_customer_stats(tenant_id)


def list_customers(
    tenant_id: str,
    q: str | None = None,
    limit: int = 50,
    cursor: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    return repo.list_customers(tenant_id, q=q, limit=limit, cursor=cursor)


def get_customer_for_user(tenant_id: str, user_id: str) -> dict[str, Any] | None:
    """Return the customer record linked to a portal user's Cognito sub, or None."""
    return repo.get_customer_by_user_id(tenant_id, user_id)


def build_customer_credit_summary(tenant_id: str, customer: dict[str, Any]) -> dict[str, Any]:
    """Compute effective credit limit, payment terms, and current credit exposure (TC-04, D3)."""
    from decimal import Decimal

    from shared.tenant_policies import resolve_policy_for_date

    defaults = resolve_policy_for_date(tenant_id, "credit_defaults")
    default_limit = Decimal(str(defaults.get("default_credit_limit_ngn", 0)))
    default_terms = int(defaults.get("default_credit_terms_days", 14))

    raw_limit = customer.get("credit_limit_ngn")
    raw_terms = customer.get("credit_terms_days")
    effective_limit = Decimal(str(raw_limit)) if raw_limit is not None else default_limit
    effective_terms = int(raw_terms) if raw_terms is not None else default_terms

    exposure_data = repo.get_customer_credit_exposure(tenant_id, str(customer["id"]))
    unpaid_billing = Decimal(str(exposure_data.get("unpaid_billing_ngn") or "0"))
    active_carryover = Decimal(str(exposure_data.get("active_carryover_ngn") or "0"))
    current_exposure = unpaid_billing + active_carryover
    available = max(effective_limit - current_exposure, Decimal("0"))

    return {
        "credit_limit_ngn": str(raw_limit) if raw_limit is not None else None,
        "credit_terms_days": int(raw_terms) if raw_terms is not None else None,
        "effective_credit_limit_ngn": str(effective_limit),
        "effective_credit_terms_days": effective_terms,
        "using_tenant_default_limit": raw_limit is None,
        "using_tenant_default_terms": raw_terms is None,
        "unpaid_billing_ngn": str(unpaid_billing),
        "active_carryover_ngn": str(active_carryover),
        "current_exposure_ngn": str(current_exposure),
        "available_credit_ngn": str(available),
        "over_limit": current_exposure > effective_limit,
    }


def get_customer(
    tenant_id: str,
    customer_id: str,
    requesting_user_id: str | None = None,
    is_customer_role: bool = False,
    include_credit_summary: bool = True,
) -> dict[str, Any]:
    customer = repo.get_customer_by_id(tenant_id, customer_id)
    if not customer:
        raise ResourceNotFoundError("customer", customer_id)
    # Customer role users may only access their own record
    if is_customer_role and (not requesting_user_id or str(customer.get("user_id")) != requesting_user_id):
        raise ResourceNotFoundError("customer", customer_id)
    if not is_customer_role and include_credit_summary:
        try:
            return {**customer, "credit_summary": build_customer_credit_summary(tenant_id, customer)}
        except Exception:
            logger.debug("Skipping credit_summary enrichment for customer %s", customer_id)
    return customer


def update_customer_credit(
    tenant_id: str,
    customer_id: str,
    *,
    credit_limit_ngn: Any,
    credit_terms_days: int | None,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Set or reset a customer's credit limit and payment terms (tenant_admin only, TC-04, D3)."""
    existing = repo.get_customer_by_id(tenant_id, customer_id)
    if not existing:
        raise ResourceNotFoundError("customer", customer_id)

    updated = repo.update_customer_credit_terms(
        tenant_id,
        customer_id,
        credit_limit_ngn=credit_limit_ngn,
        credit_terms_days=credit_terms_days,
    )
    if updated is None:
        raise RuntimeError("update_customer_credit_terms returned None unexpectedly")

    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=customer_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role="tenant_admin",
        before_state={
            "credit_limit_ngn": str(existing["credit_limit_ngn"]) if existing.get("credit_limit_ngn") is not None else None,
            "credit_terms_days": existing.get("credit_terms_days"),
        },
        after_state={
            "credit_limit_ngn": str(updated["credit_limit_ngn"]) if updated.get("credit_limit_ngn") is not None else None,
            "credit_terms_days": updated.get("credit_terms_days"),
        },
        ip_address=ip_address,
    )
    try:
        return {**updated, "credit_summary": build_customer_credit_summary(tenant_id, updated)}
    except Exception:
        return updated


_ERASED_EMAIL_DOMAIN = "@erased.invalid"


def _erase_login_identity(tenant_id: str, login: dict[str, Any]) -> None:
    """Erase the personal data a portal login still holds: the identity provider's account, then our row.

    The provider's copy goes first, and strictly: it is keyed by the email the row is about to lose, and a
    failure here must leave the customer unerased so the whole erasure can be retried.
    """
    if login.get("email"):
        get_identity_provider().delete_user(login["email"])
    if repo.anonymise_tenant_user(tenant_id, str(login["id"])) is None:
        raise RuntimeError("anonymise_tenant_user returned None unexpectedly")
    evict_identity_cache(str(login["id"]))


def _open_item_phrases(open_items: dict[str, list[str]], unpaid: bool) -> list[str]:
    """The customer's words for each kind of open item, in the order they are listed."""
    phrases: list[str] = []
    if unpaid:
        phrases.append("an unpaid balance")
    if shipments := open_items.get("shipments"):
        noun = "container" if len(shipments) == 1 else "containers"
        phrases.append(f"goods not yet collected ({noun} {', '.join(shipments)})")
    if claims := open_items.get("claims"):
        lead = "an open damage claim" if len(claims) == 1 else "open damage claims"
        phrases.append(f"{lead} ({', '.join(claims)})")
    if refunds := open_items.get("refunds"):
        phrases.append("a refund still being processed" if len(refunds) == 1 else f"{len(refunds)} refunds still being processed")
    return phrases


def _refuse_self_erasure_while_open(tenant_id: str, customer_id: str) -> None:
    """Refuse a customer's own erasure while goods, money or claims are open (journey audit CU-15, JD-7 A).

    Erasure wipes the name, phone and email, so staff would be left holding goods or money for someone they can no
    longer contact or verify. The message names what is still open so the customer can try again once it closes.

    Raises:
        BusinessRuleViolationError: ``ACCOUNT_HAS_OPEN_ITEMS``.
    """
    phrases = _open_item_phrases(
        repo.customer_open_items(tenant_id, customer_id), repo.customer_has_unpaid_balance(tenant_id, customer_id)
    )
    if not phrases:
        return
    listed = phrases[0] if len(phrases) == 1 else f"{', '.join(phrases[:-1])} and {phrases[-1]}"
    raise BusinessRuleViolationError(
        f"Your account can't be deleted yet: you have {listed}. You can delete it once these are settled.",
        rule_id="ACCOUNT_HAS_OPEN_ITEMS",
    )


def anonymise_customer(
    tenant_id: str,
    customer_id: str,
    actor_id: str,
    ip_address: str | None = None,
    actor_role: str = "tenant_admin",
) -> dict[str, Any] | None:
    """Erase a customer's personal data (GDPR Art. 17 — right to erasure).

    Anonymises the record in-place to preserve FK integrity.
    """
    customer = repo.get_customer_by_id(tenant_id, customer_id)
    if not customer:
        raise ResourceNotFoundError("customer", customer_id)
    if customer.get("anonymised_at"):
        raise BusinessRuleViolationError(
            "Customer record has already been anonymised",
            rule_id="ALREADY_ANONYMISED",
        )
    if actor_role == "customer":
        _refuse_self_erasure_while_open(tenant_id, customer_id)
    _pii_fields = {"name", "email", "phone", "whatsapp", "address", "delivery_address", "contract_details"}
    before_masked = {k: ("***" if k in _pii_fields else v) for k, v in customer.items()}

    # The erased person must not keep a working login: the tenant_user row and the identity-provider
    # account are where their identity still lives. Never allow customer erasure to deactivate or
    # delete a staff/tenant_admin login (which would bypass SELF_DEACTIVATION_FORBIDDEN and LAST_TENANT_ADMIN).
    login = repo.get_user_by_id(tenant_id, str(customer["user_id"])) if customer.get("user_id") else None
    login_roles: set[str] = set()
    if login is not None:
        raw_roles = login.get("roles") or ([login.get("role")] if login.get("role") else [])
        login_roles = {str(r) for r in raw_roles if r}
    has_non_customer_role = bool(login_roles - {"customer"})
    if login is not None and not has_non_customer_role and login["status"] != "deactivated":
        _revoke_login(tenant_id, login)
        log_audit(
            tenant_id=tenant_id,
            entity_type="tenant_user",
            entity_id=str(login["id"]),
            action="STATUS_CHANGE",
            actor_id=actor_id,
            actor_role=actor_role,
            before_state={"status": "active"},
            after_state={"status": "deactivated", "reason": "customer_erasure"},
            ip_address=ip_address,
        )
    if login is not None and not has_non_customer_role and not str(login["email"]).endswith(_ERASED_EMAIL_DOMAIN):
        _erase_login_identity(tenant_id, login)

    repo.delete_unconsumed_invites_for_customer(tenant_id, customer_id)
    repo.delete_contact_changes_for_customer(tenant_id, customer_id)
    repo.anonymise_customer_record(tenant_id, customer_id)
    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=customer_id,
        action="DELETE",
        actor_id=actor_id,
        actor_role=actor_role,
        before_state=before_masked,
        after_state={"anonymised": True},
        ip_address=ip_address,
    )
    return repo.get_customer_by_id(tenant_id, customer_id)


def export_customer_data(
    tenant_id: str,
    customer_id: str,
    requesting_user_id: str | None = None,
    is_customer_role: bool = False,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Return all data held for a customer (GDPR Art. 20 — right to portability).

    Audit-logs every export so there is an accountable record of who accessed
    personal data and when (GDPR Art. 5(2) — accountability principle).
    """
    from datetime import datetime

    customer = repo.get_customer_by_id(tenant_id, customer_id)
    if not customer:
        raise ResourceNotFoundError("customer", customer_id)
    if is_customer_role and (not requesting_user_id or str(customer.get("user_id")) != requesting_user_id):
        raise ResourceNotFoundError("customer", customer_id)
    data = repo.get_customer_full_export_data(tenant_id, customer_id)
    exported_at = datetime.now(UTC).isoformat()
    data["exported_at"] = exported_at

    # Audit trail — required by GDPR Art. 5(2) accountability principle.
    # Records who exported the data and when, without logging PII fields.
    actor_role = "customer" if is_customer_role else "tenant_admin"
    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=customer_id,
        action="EXPORT",
        actor_id=requesting_user_id or None,
        actor_role=actor_role,
        after_state={"exported_at": exported_at, "record_count": len(data.get("shipments", []))},
        ip_address=ip_address,
    )
    return data


def update_customer(
    tenant_id: str,
    customer_id: str,
    updates: dict[str, Any],
    actor_id: str,
    ip_address: str | None = None,
    actor_role: str = "staff",
) -> dict[str, Any]:
    from services.tenant_management.repository import _SUPPORTED_LOCALES

    if "locale" in updates and updates["locale"] not in _SUPPORTED_LOCALES:
        raise BusinessRuleViolationError(
            f"Unsupported locale '{updates['locale']}' — must be one of: {sorted(_SUPPORTED_LOCALES)}",
            rule_id="UNSUPPORTED_LOCALE",
        )
    existing = get_customer(tenant_id, customer_id)
    # Never allow HTTP API callers to arbitrarily re-link customer.user_id.
    updates = {k: v for k, v in updates.items() if k != "user_id"}
    if not updates:
        return existing
    updates = _normalize_customer_phones(tenant_id, updates)
    # Saving notification preferences is what records a choice (shared/notification_consent.py): a customer
    # with no choice on record is messaged on every channel, one with a choice is held to it. Stamped here
    # so it is true however the preferences arrive: the Account page, or staff recording what a customer said.
    if "notification_consent" in updates and "consent_given_at" not in updates:
        updates = {**updates, "consent_given_at": datetime.now(UTC).isoformat()}
    updated = repo.update_customer(tenant_id, customer_id, updates)
    if updated is None:
        raise RuntimeError("update_customer returned None unexpectedly")
    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=customer_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role=actor_role,
        before_state=existing,
        after_state=updated,
        ip_address=ip_address,
    )
    return updated


# ---------------------------------------------------------------------------
# Customer self-registration (public — no JWT)
# ---------------------------------------------------------------------------


def _notify_account_exists(tenant_id: str, email: str, name: str | None, request_id: str) -> None:
    """Tell the owner of an address that someone tried to register with it.

    Best effort: the sign-up answer must not depend on whether this succeeds or how long it takes.
    `name` is the existing account's, never what the registrant typed, which is attacker-controlled.
    """
    from shared.notifications import enqueue_notifications

    try:
        enqueue_notifications(
            tenant_id=tenant_id,
            event_type="registration_existing_account",
            recipient={"email": email, "phone": "", "whatsapp": "", "name": name or ""},
            template_data={"name": name or "", "login_link": login_url()},
            request_id=request_id,
        )
    except MissingBaseUrlError as exc:
        logger.error("registration_existing_account link could not be built — no email sent: %s", exc)
    except Exception as exc:
        logger.warning("registration_existing_account notification failed: %s", exc)


# A sign-up that finds a staff-created record re-sends its claim link at most this often (journey audit CU-10).
SIGNUP_INVITE_COOLDOWN = timedelta(minutes=15)


def _invite_to_claim_record(tenant_id: str, customer_id: str, request_id: str) -> None:
    """Send a staff-created customer with no login the link to claim their own record (journey audit CU-10).

    The link goes to the contacts already on the record (`issue_customer_invite`), never to what the registrant
    typed, so a stranger who types someone else's phone or email learns nothing and gains nothing. Skipped while a
    recent invite is still live (`SIGNUP_INVITE_COOLDOWN`), so the public form cannot flood a customer or keep
    breaking their link. Best effort: the sign-up answer does not depend on it.
    """
    from shared.invites import has_recent_invite

    try:
        if has_recent_invite(tenant_id, customer_id, SIGNUP_INVITE_COOLDOWN):
            return
        issue_customer_invite(tenant_id, customer_id, actor_id=None, request_id=request_id)
    except (BusinessRuleViolationError, ResourceNotFoundError) as exc:
        # Raced with an invite acceptance or an erasure: nothing left to claim.
        logger.info("No claim link for customer %s: %s", customer_id, exc)
    except Exception as exc:
        logger.warning("Claim link for customer %s could not be sent: %s", customer_id, exc)


SELF_REGISTRATION_CONFIG_KEY = "self_registration"


def _self_registration_enabled(tenant_id: str) -> bool:
    """Whether this tenant currently accepts public self-registration."""
    import json

    rows = repo.get_all_configs(tenant_id)
    row = next((r for r in rows if r["config_key"] == SELF_REGISTRATION_CONFIG_KEY), None)
    value = row["config_value"] if row else {}
    if isinstance(value, str):
        value = json.loads(value)
    return bool(value.get("enabled", True))


def get_self_registration_setting(tenant_id: str) -> dict[str, Any]:
    """Return whether customer self-signup is enabled for this tenant, plus its slug."""
    rows = repo.get_all_configs(tenant_id)
    row = next((r for r in rows if r["config_key"] == SELF_REGISTRATION_CONFIG_KEY), None)
    tenant = repo.get_tenant_by_id(tenant_id)
    return {
        "enabled": _self_registration_enabled(tenant_id),
        "slug": (tenant or {}).get("slug"),
        "updated_at": (row or {}).get("updated_at"),
    }


def set_self_registration_enabled(
    tenant_id: str,
    enabled: bool,
    actor_id: str | None = None,
    actor_role: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Turn customer self-signup on or off for this tenant (audited)."""
    before = get_self_registration_setting(tenant_id)
    repo.upsert_config(tenant_id, SELF_REGISTRATION_CONFIG_KEY, {"enabled": enabled}, updated_by=actor_id)
    after = get_self_registration_setting(tenant_id)

    log_audit(
        tenant_id=tenant_id,
        entity_type="tenant_config",
        entity_id=SELF_REGISTRATION_CONFIG_KEY,
        action="UPDATE_SELF_REGISTRATION",
        actor_id=actor_id,
        actor_role=actor_role,
        before_state={"enabled": before["enabled"]},
        after_state={"enabled": after["enabled"]},
        ip_address=ip_address,
    )
    return after


def self_register_customer(
    req: CustomerRegistrationRequest,
    slug: str | None = None,
    host: str = "",
    request_id: str = "",
    ip_address: str | None = None,
) -> None:
    """Register a customer against a tenant, provisioning both Cognito and the
    tenant_user row that Cognito login requires.

    Returns nothing, and returns the same way whether the email was new or already had an account:
    the endpoint is public, so any difference in the answer lets anyone test whether a person is a
    customer of a given shipping company, or has an account anywhere on the platform (the identity
    provider is shared by every tenant). An existing account's owner is told by email instead
    (`_notify_account_exists`). Residual: a new registration does more work than an existing one, so
    response time still differs slightly; rate limiting is what bounds probing through it.

    Tenant resolution order (first match wins):
      1. Explicit `slug` — the path param from POST /v1/register/{slug},
         the supported route going forward.
      2. `req.slug` — the body field, for callers still posting to the bare
         POST /v1/register endpoint.
      3. Host header (legacy fallback only — kept for any caller relying on
         the old behaviour, but never reachable in practice since the
         frontend calls a shared VITE_API_BASE_URL, so API Gateway's own
         host is all `host` ever carries here).

    Guards:
      - Tenant must be active
      - An email that already has an account (in this tenant's customer table, or in the identity
        provider) creates nothing and is answered like a new one
      - An email or phone matching a record staff created, with no login, creates nothing either: the
        record's own contacts get the link to claim it (`_invite_to_claim_record`, journey audit CU-10)
      - A phone matching a customer with a login creates nothing; their email on file is told

    Ground-truth fix: this previously wrote the Cognito sub directly into
    `customer.user_id`, a column with FOREIGN KEY REFERENCES tenant_user(id)
    — that write could never succeed against the real schema, so
    self-registration never actually worked. Fixed by creating the missing
    tenant_user row (role='customer') and linking *its* id.
    """
    from shared.notifications import enqueue_notifications
    from shared.phone import dial_code_for_country, normalize_phone

    resolved_slug = slug or req.slug
    if resolved_slug:
        tenant = repo.get_tenant_by_slug(resolved_slug)
    else:
        hostname = host.split(":")[0].lower()
        parts = hostname.split(".")
        fallback_slug = parts[0] if len(parts) >= 3 else hostname
        tenant = repo.get_tenant_by_slug(fallback_slug)
    if not tenant:
        raise ResourceNotFoundError("tenant", resolved_slug or host)

    if not _self_registration_enabled(str(tenant["id"])):
        raise BusinessRuleViolationError(
            "This tenant is not accepting new registrations",
            rule_id="SELF_REGISTRATION_DISABLED",
        )

    if tenant["status"] != "active":
        raise BusinessRuleViolationError(
            "This tenant is not accepting new registrations",
            rule_id="TENANT_NOT_ACTIVE",
        )

    tenant_id = str(tenant["id"])

    existing = repo.get_customer_by_email(tenant_id, req.email)
    if existing:
        if existing.get("user_id"):
            _notify_account_exists(tenant_id, req.email, existing.get("name"), request_id)
        else:
            # Staff created this customer and they have no login yet: send the claim link (CU-10). Telling them
            # to "sign in" was a dead end.
            _invite_to_claim_record(tenant_id, str(existing["id"]), request_id)
        return

    if repo.find_user_across_tenants(email=req.email):
        _notify_account_exists(tenant_id, req.email, None, request_id)
        return

    dial_code = dial_code_for_country(tenant.get("destination_country"))
    phone = normalize_phone(req.phone, dial_code)
    whatsapp = normalize_phone(req.whatsapp, dial_code) if req.whatsapp else None

    # A phone already on file answers like everything else (CU-10). It was a 409 from this public endpoint, which
    # blocked the sign-up and confirmed the number belongs to a customer.
    same_phone = repo.get_customer_by_phone(tenant_id, phone) if phone else None
    if same_phone:
        if not same_phone.get("user_id"):
            _invite_to_claim_record(tenant_id, str(same_phone["id"]), request_id)
        elif same_phone.get("email"):
            _notify_account_exists(tenant_id, str(same_phone["email"]), same_phone.get("name"), request_id)
        return

    # Provision Cognito user (sends temp-password email via Cognito)
    cognito = get_identity_provider()
    try:
        cognito_sub = cognito.create_user(
            email=req.email,
            full_name=req.name,
            tenant_id=tenant_id,
            role="customer",
        )
    except DuplicateResourceError:
        # The address has an account elsewhere on the platform: one identity belongs to exactly one
        # tenant. Nothing was created, and the caller is told nothing about it.
        _notify_account_exists(tenant_id, req.email, None, request_id)
        return
    if repo.find_user_across_tenants(user_id=cognito_sub):
        _notify_account_exists(tenant_id, req.email, None, request_id)
        return
    group_name = f"{tenant_id}:customer"
    cognito.create_group_if_not_exists(group_name)
    cognito.add_user_to_group(req.email, group_name)

    # Create the tenant_user row Cognito login actually requires — this is
    # the FK the old code silently skipped. id is set to cognito_sub by
    # repo.create_tenant_user, matching every other created-by/user chain.
    portal_user = repo.create_tenant_user(
        tenant_id,
        {
            "tenant_id": tenant_id,
            "cognito_sub": cognito_sub,
            "email": req.email,
            "full_name": req.name,
            "role": "customer",
            "created_by": None,
        },
    )
    if portal_user is None:
        raise RuntimeError("create_tenant_user returned None unexpectedly")
    repo.ensure_primary_user_role(tenant_id, str(portal_user["id"]), "customer")

    # Create customer row, linked to the tenant_user we just created —
    # customer.user_id's FK is tenant_user(id), never a bare Cognito sub.
    customer = repo.create_customer(
        tenant_id,
        {
            "name": req.name,
            "email": req.email,
            "phone": phone,
            "whatsapp": whatsapp,
            # An empty list is the registrant choosing nothing, not leaving it blank: only an omitted field
            # gets the default.
            "notification_consent": ["email"] if req.notification_consent is None else req.notification_consent,
            "consent_given_at": datetime.now(UTC).isoformat(),
            "user_id": str(portal_user["id"]),
        },
    )
    if customer is None:
        raise RuntimeError("create_customer returned None unexpectedly")

    # Welcome notification (best-effort)
    try:
        enqueue_notifications(
            tenant_id=tenant_id,
            event_type="customer_registered",
            recipient={
                "phone": phone or "",
                "email": req.email,
                "whatsapp": whatsapp or "",
                "name": req.name,
            },
            template_data={"name": req.name},
            request_id=request_id,
        )
    except Exception as exc:
        logger.warning("Welcome notification failed for new customer: %s", exc)

    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=str(customer["id"]),
        action="SELF_REGISTER",
        actor_id=cognito_sub,
        actor_role="customer",
        after_state={"id": str(customer["id"])},
        ip_address=ip_address,
    )


# ---------------------------------------------------------------------------
# Customer account-creation invites
# ---------------------------------------------------------------------------


def issue_customer_invite(
    tenant_id: str,
    customer_id: str,
    actor_id: str | None = None,
    request_id: str = "",
) -> dict[str, Any]:
    """Issue (or resend) an account-creation invite for a customer with no login.

    Deletes any prior unconsumed invite first — a resend invalidates the old
    link. Never returns the raw token to staff; it is delivered to the
    customer by SMS/WhatsApp (the only contact a manifest import gives us).

    Raises:
        ResourceNotFoundError: if the customer does not exist.
        BusinessRuleViolationError: if the customer already has a portal login.
    """
    from shared.invites import (
        create_invite,
        delete_unconsumed_invites,
        hash_token,
        mint_token,
    )
    from shared.notifications import enqueue_notifications, is_recipient_allowed, primary_channel
    from shared.phone import mask_phone

    customer = repo.get_customer_by_id(tenant_id, customer_id)
    if not customer:
        raise ResourceNotFoundError("customer", customer_id)
    if customer.get("anonymised_at"):
        raise BusinessRuleViolationError("Cannot invite an anonymised customer", rule_id="CUSTOMER_ANONYMISED")
    if customer.get("user_id"):
        raise BusinessRuleViolationError("Customer already has an account", rule_id="CUSTOMER_ALREADY_HAS_ACCOUNT")

    delete_unconsumed_invites(tenant_id, customer_id)

    token = mint_token()
    token_hash = hash_token(token)
    # Ask the notification layer which channel it will actually use. This was
    # hardcoded to "sms", so after the switch to WhatsApp-first every invite was
    # reported to staff as sent by SMS while the message went out over WhatsApp.
    channel = primary_channel(tenant_id, "customer_invite", {"phone": customer.get("phone")})
    # Report what actually happened. Outside production the recipient guard
    # (shared/notifications.py) suppresses contacts that are not allowlisted,
    # and tenant preferences can mute a channel in production — in either case
    # telling staff the invite was "sent by sms" would be a lie, and they would
    # not know to deliver the link another way.
    recipient = {
        "phone": customer.get("phone"),
        "email": customer.get("email"),
        "name": customer.get("name"),
    }
    delivered = is_recipient_allowed(recipient)
    sent_to = customer.get("phone") or customer.get("email")

    # Built before the row is written, so `sent_channel` can record that nothing
    # was sent. Was f"{os.environ.get('CUSTOMER_PORTAL_BASE_URL', '')}/invite/{token}"
    # — and that variable is set in no environment, so every invite went out as
    # the relative path "/invite/<token>", which no mail or messaging client can
    # open. See shared/app_urls.py.
    invite_link = ""
    try:
        invite_link = invite_url(token)
    except MissingBaseUrlError as exc:
        # Two things must not happen: sending a dead link, and telling staff the
        # customer was invited when they were not. The row is still written —
        # it is the record a resend works from once the base URL is configured —
        # but with no channel, because nothing left the building.
        logger.error(
            "customer_invite link could not be built for customer %s — nothing sent: %s",
            customer_id,
            exc,
        )
        delivered = False

    invite = create_invite(
        tenant_id,
        customer_id,
        token_hash,
        sent_channel=channel if delivered else None,
        sent_to_masked=(mask_phone(sent_to) if channel in ("sms", "whatsapp") else sent_to) if delivered else None,
        created_by=actor_id,
    )
    if invite is None:
        raise RuntimeError("create_invite returned None unexpectedly")

    if invite_link:
        try:
            enqueue_notifications(
                tenant_id=tenant_id,
                event_type="customer_invite",
                recipient={
                    "phone": customer.get("phone") or "",
                    "email": customer.get("email") or "",
                    "whatsapp": customer.get("whatsapp") or "",
                    "name": customer.get("name") or "",
                },
                template_data={"name": customer.get("name") or "", "invite_link": invite_link},
                request_id=request_id,
                customer_id=customer_id,
            )
        except Exception as exc:
            logger.warning("Customer invite notification failed for customer_id=%s: %s", customer_id, exc)

    log_audit(
        tenant_id=tenant_id,
        entity_type="customer_invite",
        entity_id=str(invite["id"]),
        action="CREATE",
        actor_id=actor_id or None,
        actor_role="staff" if actor_id else "system",
        after_state={
            "customer_id": customer_id,
            "expires_at": str(invite["expires_at"]),
            "sent_channel": channel if delivered else None,
        },
    )
    return {
        "id": str(invite["id"]),
        "customer_id": customer_id,
        "expires_at": invite["expires_at"],
        "sent_channel": channel if delivered else None,
        "delivery_suppressed": not delivered,
        "sent_to_masked": invite["sent_to_masked"],
    }


def get_customer_invite_public(token: str) -> dict[str, Any]:
    """Return the public, no-auth preview for GET /v1/invites/{token}.

    Only ever exposes company name, customer name, and expiry — never any
    other customer PII, since this endpoint requires no authentication.

    Raises ResourceNotFoundError if the token is unknown, expired, or consumed.
    """
    from shared.invites import get_invite_by_token, is_invite_valid

    invite = get_invite_by_token(token)
    if not is_invite_valid(invite):
        raise ResourceNotFoundError("customer_invite", token)
    assert invite is not None  # is_invite_valid(None) is False, so invite is set here

    tenant_id = str(invite["tenant_id"])
    customer = repo.get_customer_by_id(tenant_id, str(invite["customer_id"]))
    tenant = repo.get_tenant_by_id(tenant_id)
    if not customer or not tenant or tenant.get("status") != "active" or customer.get("anonymised_at") or customer.get("user_id"):
        raise ResourceNotFoundError("customer_invite", token)

    return {
        "company_name": tenant.get("company_name"),
        "customer_name": customer.get("name"),
        "expires_at": invite["expires_at"],
    }


def accept_customer_invite(
    token: str,
    req: AcceptCustomerInviteRequest,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Claim an invite: create the Cognito login + tenant_user row, link the
    customer, and stamp the invite consumed.

    Wrapped so a failed Cognito call leaves the invite unconsumed (the
    customer can retry the same link) and a lost concurrent race cleans up
    the created IdP account without linking a second login.

    Raises:
        ResourceNotFoundError: if the token is unknown, expired, or consumed.
        DuplicateResourceError: if the chosen email is already registered.
    """
    from shared.invites import consume_invite, get_invite_by_token, is_invite_valid

    invite = get_invite_by_token(token)
    if not is_invite_valid(invite):
        raise ResourceNotFoundError("customer_invite", token)
    assert invite is not None

    tenant_id = str(invite["tenant_id"])
    customer_id = str(invite["customer_id"])
    tenant = repo.get_tenant_by_id(tenant_id)
    if tenant is not None and tenant.get("status") != "active":
        raise ResourceNotFoundError("customer_invite", token)
    customer = repo.get_customer_by_id(tenant_id, customer_id)
    if not customer:
        raise ResourceNotFoundError("customer", customer_id)
    if customer.get("anonymised_at"):
        raise ResourceNotFoundError("customer_invite", token)
    if customer.get("user_id"):
        raise BusinessRuleViolationError("Customer already has an account", rule_id="CUSTOMER_ALREADY_HAS_ACCOUNT")
    # The invited record usually already carries this email (staff entered it), so a match on the invited customer
    # is expected. Only another customer's email, or one with a login anywhere, is taken (journey audit CU-06).
    same_email = repo.get_customer_by_email(tenant_id, req.email)
    if same_email and str(same_email["id"]) != customer_id:
        raise DuplicateResourceError("customer", req.email)
    if repo.find_user_across_tenants(email=req.email):
        raise DuplicateResourceError("customer", req.email)

    cognito = get_identity_provider()
    cognito_sub = cognito.create_user_with_password(
        email=req.email,
        full_name=str(customer.get("name") or ""),
        tenant_id=tenant_id,
        role="customer",
        password=req.password,
    )
    if repo.find_user_across_tenants(user_id=cognito_sub):
        raise DuplicateResourceError("customer", req.email)
    group_name = f"{tenant_id}:customer"
    cognito.create_group_if_not_exists(group_name)
    cognito.add_user_to_group(req.email, group_name)

    try:
        with tenant_transaction(tenant_id):
            consumed = consume_invite(tenant_id, str(invite["id"]))
            if consumed is None:
                raise ResourceNotFoundError("customer_invite", token)

            portal_user = repo.create_tenant_user(
                tenant_id,
                {
                    "tenant_id": tenant_id,
                    "cognito_sub": cognito_sub,
                    "email": req.email,
                    "full_name": str(customer.get("name") or ""),
                    "role": "customer",
                    "created_by": None,
                },
            )
            if portal_user is None:
                raise RuntimeError("create_tenant_user returned None unexpectedly")
            repo.ensure_primary_user_role(tenant_id, str(portal_user["id"]), "customer")

            updated_customer = repo.update_customer(
                tenant_id,
                customer_id,
                {"email": req.email, "user_id": str(portal_user["id"])},
                allow_internal=True,
            )
            if updated_customer is None:
                raise RuntimeError("update_customer returned None unexpectedly")
    except ResourceNotFoundError:
        logger.warning("Invite %s was already consumed by a concurrent request", invite["id"])
        try:
            cognito.delete_user(req.email)
        except Exception as cleanup_exc:
            logger.warning("Could not clean up IdP user after lost invite race: %s", cleanup_exc)
        raise

    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=customer_id,
        action="INVITE_ACCEPTED",
        actor_id=cognito_sub,
        actor_role="customer",
        after_state={"id": customer_id, "user_id": str(portal_user["id"])},
        ip_address=ip_address,
    )
    return updated_customer
