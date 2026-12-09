"""A customer's own phone or WhatsApp change, confirmed by a code sent to the new number (journey audit CU-22).

A customer could change either number on the Account page with no confirmation, and nobody was told. Both matter: public
tracking checks the phone to prove ownership, pickup codes and invites go to it, and WhatsApp carries every update. So a
customer's change now takes two steps:

1. ``request_contact_change``: the new number is checked (well formed, different, not another customer's phone) and a
   code goes to it by SMS, for a phone or a WhatsApp number alike. Only the code's keyed
   hash is stored (``shared.pickup_code``, bound to ``contact_change:{row id}``), for ten minutes.
2. ``confirm_contact_change``: the right code applies the change, once, and the old number and the email on file are
   told, by SMS and email. Five wrong codes end the change; the customer asks again.

Staff edits are unchanged: staff are trusted to record what a customer tells them. Clearing the WhatsApp number (falling
back to the phone) needs no code either, since the phone it falls back to is already on file.

The plaintext code is never logged, audited, stored or returned. The notification layer masks it in the notification
log (``verification_code`` is in ``services/notification/service.py``'s ``_SECRET_TEMPLATE_KEYS``).
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from shared import pickup_code
from shared.audit import log_audit
from shared.db import tenant_transaction
from shared.exceptions import BusinessRuleViolationError, DuplicateResourceError, ValidationError
from shared.phone import dial_code_for_country, mask_phone, normalize_phone

from . import repository as repo

logger = logging.getLogger(__name__)

CODE_TTL = timedelta(minutes=10)
MAX_FAILED_ATTEMPTS = 5
# A new code for the same customer at most this often: each one is a paid SMS, and a fresh request replaces the last.
RESEND_INTERVAL = timedelta(seconds=60)

_FIELD_LABELS = {"phone": "phone number", "whatsapp": "WhatsApp number"}
_FIELD_LABELS_ZH = {"phone": "电话号码", "whatsapp": "WhatsApp 号码"}


def _binding(change_id: str) -> str:
    return f"contact_change:{change_id}"


def _as_aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def request_contact_change(
    tenant_id: str,
    customer_id: str,
    field: str,
    value: str,
    *,
    actor_id: str,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Send a code to the number the customer wants; nothing changes until they confirm it.

    Returns:
        ``{field, sent_to_masked, expires_at}``.

    Raises:
        ValidationError: the number is not a valid phone number.
        BusinessRuleViolationError: it is already theirs (``CONTACT_UNCHANGED``), a code went out in the last minute
            (``CODE_RECENTLY_SENT``), or codes cannot be issued here (``VERIFICATION_UNAVAILABLE``).
        DuplicateResourceError: another customer of this company has that phone number.
    """
    from shared.notifications import enqueue_notification

    customer = repo.get_customer_by_id(tenant_id, customer_id)
    tenant = repo.get_tenant_by_id(tenant_id)
    if not customer or not tenant:
        raise BusinessRuleViolationError("This account cannot change its contact details", rule_id="CUSTOMER_NOT_FOUND")

    new_value = normalize_phone(value, dial_code_for_country(tenant.get("destination_country")))
    if not new_value:
        raise ValidationError("Enter a valid phone number", field_errors={"value": "Enter a valid phone number"})
    if new_value == customer.get(field):
        raise BusinessRuleViolationError(f"That is already your {_FIELD_LABELS[field]}", rule_id="CONTACT_UNCHANGED")
    if field == "phone":
        holder = repo.get_customer_by_phone(tenant_id, new_value)
        if holder and str(holder["id"]) != customer_id:
            raise DuplicateResourceError("customer", "phone")
    if not pickup_code.is_configured():
        raise BusinessRuleViolationError(
            "Number changes cannot be confirmed right now. Please contact us to change it.",
            rule_id="VERIFICATION_UNAVAILABLE",
        )

    pending = repo.get_pending_contact_change(tenant_id, customer_id)
    now = datetime.now(UTC)
    if pending and now - _as_aware(pending["created_at"]) < RESEND_INTERVAL:
        raise BusinessRuleViolationError("A code was sent less than a minute ago. Please wait.", rule_id="CODE_RECENTLY_SENT")

    change_id = str(uuid.uuid4())
    code = pickup_code.new_code()
    expires_at = now + CODE_TTL
    with tenant_transaction(tenant_id):
        row = repo.replace_pending_contact_change(
            tenant_id, change_id, customer_id, field, new_value, pickup_code.hash_code(_binding(change_id), code), expires_at
        )
    if row is None:
        raise RuntimeError("replace_pending_contact_change returned None unexpectedly")

    # By SMS to the new number only, as pickup codes are: a code needs no Meta-approved WhatsApp template, and a
    # WhatsApp number in Nigeria is a mobile number that takes SMS. No customer_id, so the customer's message
    # preferences (and the WhatsApp-to-SMS fallback, which would look up the old number) do not apply.
    sent = False
    try:
        sent = enqueue_notification(
            tenant_id=tenant_id,
            channel="sms",
            recipient=new_value,
            template_id="contact_change_code",
            template_vars={"verification_code": code, "minutes": int(CODE_TTL.total_seconds() // 60)},
            locale=customer.get("locale") or "en",
            request_id=request_id,
        )
    except Exception as exc:
        logger.warning("Contact change code for customer %s could not be queued: %s", customer_id, type(exc).__name__)
    if not sent:
        # Retire the change, so the customer can ask again at once rather than wait out the resend interval.
        with tenant_transaction(tenant_id):
            repo.consume_contact_change(tenant_id, change_id)
        raise BusinessRuleViolationError(
            "We could not send a code to that number. Please try again later or contact us.", rule_id="CODE_NOT_SENT"
        )

    masked = mask_phone(new_value)
    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=customer_id,
        action="CONTACT_CHANGE_REQUESTED",
        actor_id=actor_id,
        actor_role="customer",
        after_state={"field": field, "new_value": masked},
        ip_address=ip_address,
    )
    return {"field": field, "sent_to_masked": masked, "expires_at": expires_at}


def confirm_contact_change(
    tenant_id: str,
    customer_id: str,
    code: str,
    *,
    actor_id: str,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Apply the pending change when the code matches, and tell the old number and the email.

    Raises:
        BusinessRuleViolationError: nothing is pending (``NO_PENDING_CHANGE``), the code expired (``CODE_EXPIRED``), or
            too many wrong codes were entered (``TOO_MANY_ATTEMPTS``); the customer asks for a new code.
        ValidationError: the code is wrong.
    """
    from shared.notifications import enqueue_notification

    pending = repo.get_pending_contact_change(tenant_id, customer_id)
    if pending is None:
        raise BusinessRuleViolationError("There is no number change waiting. Ask for a new code.", rule_id="NO_PENDING_CHANGE")
    if _as_aware(pending["expires_at"]) <= datetime.now(UTC):
        raise BusinessRuleViolationError("That code has expired. Ask for a new one.", rule_id="CODE_EXPIRED")
    if int(pending["failed_attempts"]) >= MAX_FAILED_ATTEMPTS:
        raise BusinessRuleViolationError("Too many wrong codes. Ask for a new one.", rule_id="TOO_MANY_ATTEMPTS")

    change_id = str(pending["id"])
    if not pickup_code.matches(_binding(change_id), code, str(pending["code_hash"])):
        attempts = repo.record_failed_contact_change_attempt(tenant_id, change_id) or MAX_FAILED_ATTEMPTS
        remaining = max(0, MAX_FAILED_ATTEMPTS - attempts)
        # In the message, not only field_errors: shared.responses.error_response sends ``detail`` and drops
        # field_errors, so the count would never reach the customer.
        message = "That code is not right. " + (f"{remaining} tries left." if remaining else "Ask for a new one.")
        raise ValidationError(message, field_errors={"code": message})

    field = str(pending["field"])
    new_value = str(pending["new_value"])
    if field == "phone":
        # Another customer may have taken the number since the code went out.
        holder = repo.get_customer_by_phone(tenant_id, new_value)
        if holder and str(holder["id"]) != customer_id:
            raise DuplicateResourceError("customer", "phone")
    before = repo.get_customer_by_id(tenant_id, customer_id) or {}
    with tenant_transaction(tenant_id):
        if repo.consume_contact_change(tenant_id, change_id) is None:
            raise BusinessRuleViolationError("This change was already applied.", rule_id="NO_PENDING_CHANGE")
        updated = repo.update_customer(tenant_id, customer_id, {field: new_value})
        if updated is None:
            raise RuntimeError("update_customer returned None unexpectedly")

    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=customer_id,
        action="CONTACT_CHANGED",
        actor_id=actor_id,
        actor_role="customer",
        # Masked: an audit snapshot is no place for a whole phone number.
        before_state={field: mask_phone(before.get(field) or "")},
        after_state={field: mask_phone(new_value)},
        ip_address=ip_address,
    )

    # Tell the contacts the customer had before, by SMS and email (not WhatsApp, which needs a Meta template per
    # message): the old phone, the old WhatsApp number when that is what changed, and the email.
    locale = before.get("locale") or "en"
    labels = _FIELD_LABELS_ZH if locale == "zh" else _FIELD_LABELS
    notice = {"field_label": labels[field], "new_number_masked": mask_phone(new_value) or ""}
    old_numbers = {before.get("phone") or "", before.get(field) or ""} - {"", new_value}
    targets = [("sms", number) for number in sorted(old_numbers)]
    if before.get("email"):
        targets.append(("email", str(before["email"])))
    for channel, address in targets:
        try:
            enqueue_notification(
                tenant_id=tenant_id,
                channel=channel,
                recipient=address,
                template_id="contact_changed",
                template_vars=notice,
                locale=locale,
                request_id=request_id,
            )
        except Exception as exc:
            logger.warning(
                "Contact change %s notice for customer %s could not be queued: %s", channel, customer_id, type(exc).__name__
            )
    return updated


def drop_unchanged_contact_fields(tenant_id: str, customer_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """A customer's own profile update, without phone or WhatsApp unless they are unchanged or WhatsApp is cleared.

    The Account page used to save a new number straight away (CU-22). A changed number now goes through
    ``request_contact_change``; sending one here is refused, so the page can never report a change it did not make.

    Raises:
        BusinessRuleViolationError: ``CONTACT_CHANGE_NEEDS_CODE`` for a new phone or WhatsApp number.
    """
    if "phone" not in body and "whatsapp" not in body:
        return body
    customer = repo.get_customer_by_id(tenant_id, customer_id) or {}
    tenant = repo.get_tenant_by_id(tenant_id) or {}
    dial_code = dial_code_for_country(tenant.get("destination_country"))
    kept = dict(body)
    for field in ("phone", "whatsapp"):
        if field not in kept:
            continue
        raw = kept[field]
        if field == "whatsapp" and not raw:
            continue  # cleared: messages fall back to the phone already on file
        if raw and normalize_phone(str(raw), dial_code) == customer.get(field):
            del kept[field]
            continue
        raise BusinessRuleViolationError(
            f"A new {_FIELD_LABELS[field]} is confirmed with a code sent to it.", rule_id="CONTACT_CHANGE_NEEDS_CODE"
        )
    return kept
