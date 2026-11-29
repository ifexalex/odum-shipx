"""Real gateway tests and the providers that actually send (platform audit Phase 3a, C-20, PA-08).

Sending reads its credentials from the deployment's environment: Africa's Talking for SMS, Meta's WhatsApp Cloud API,
and Amazon SES or Azure Communication Services for email (``services/notification/service.py``). The keys stored under
Platform settings → Notification providers are not read by any send path yet, so a test of those would prove nothing.
The test therefore sends through the same functions the notification workers call, to a number or address the admin
types, and reports what the provider said. A wrong or revoked key fails the test.

Safeguards: the destination is typed, never picked from customer records; outside production the notification
allowlist still applies (nothing is sent to a recipient not on it, and the result says so); each admin may send 10
tests an hour (``rate_limit.GATEWAY_TEST``); every test is in the platform audit log with the destination masked.
Provider errors are shown with contact details removed, since providers echo the recipient.
"""

import logging
import os
import re
import urllib.error
from datetime import UTC, datetime
from typing import Any

from shared import rate_limit
from shared.exceptions import ResourceNotFoundError, ValidationError
from shared.notifications import is_recipient_allowed
from shared.phone import mask_phone, normalize_phone
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.redaction import redact_contacts
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

logger = logging.getLogger(__name__)

CHANNELS = ("sms", "whatsapp", "email")
# Meta creates this template on every WhatsApp Business account; a business-initiated message must use a template.
WHATSAPP_TEST_TEMPLATE = "hello_world"
WHATSAPP_TEST_LANGUAGE = "en_US"
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PRODUCTION = frozenset({"production", "prod"})


def _email_provider_name() -> str:
    return "Azure Communication Services" if os.environ.get("CLOUD_PROVIDER", "aws").lower() == "azure" else "Amazon SES"


def provider_status() -> list[dict[str, Any]]:
    """Which provider sends each channel in this deployment, and whether its credentials are set.

    Values are never returned, only whether they are present. ``warning`` flags a setting that sends nothing
    (the Africa's Talking sandbox username in production).
    """
    production = os.environ.get("ENVIRONMENT", "").strip().lower() in _PRODUCTION
    at_username = os.environ.get("AFRICASTALKING_USERNAME", "").strip() or "sandbox"
    azure = os.environ.get("CLOUD_PROVIDER", "aws").lower() == "azure"
    email_configured = (
        bool(os.environ.get("AZURE_COMMUNICATION_CONNECTION_STRING", "").strip())
        if azure
        else bool(os.environ.get("SES_FROM_ADDRESS", "").strip())
    )
    return [
        {
            "channel": "sms",
            "provider": "Africa's Talking",
            "configured": bool(os.environ.get("AFRICASTALKING_API_KEY", "").strip()),
            "warning": "The sandbox username accepts messages and delivers none."
            if production and at_username == "sandbox"
            else None,
        },
        {
            "channel": "whatsapp",
            "provider": "Meta WhatsApp Cloud API",
            "configured": bool(
                os.environ.get("META_WHATSAPP_PHONE_ID", "").strip() and os.environ.get("META_WHATSAPP_ACCESS_TOKEN", "").strip()
            ),
            "warning": None,
        },
        {"channel": "email", "provider": _email_provider_name(), "configured": email_configured, "warning": None},
    ]


def _destination(channel: str, raw: str) -> tuple[str, str]:
    """``(destination, masked)`` for a typed destination. Raises ValidationError when it is not one."""
    text = raw.strip()
    if channel == "email":
        if len(text) > 254 or not _EMAIL.match(text):
            raise ValidationError("Enter an email address", field_errors={"destination": "Not an email address"})
        local, _, domain = text.partition("@")
        return text, f"{local[:2]}***@{domain}"
    phone = normalize_phone(text)
    digits = len(phone or "") - 1
    if phone is None or not 8 <= digits <= 15:
        raise ValidationError("Enter a phone number", field_errors={"destination": "Not a phone number"})
    return phone, mask_phone(phone) or "****"


def _provider_error(exc: Exception, provider: str) -> str:
    """What the provider said, fit to show: an HTTP status, an SES error code, or Meta's code and reason."""
    from services.notification.service import WhatsAppSendError

    if isinstance(exc, WhatsAppSendError):
        return redact_contacts(str(exc), 300)
    if isinstance(exc, urllib.error.HTTPError):
        hint = " (check the API key and username)" if exc.code in (401, 403) else ""
        return f"{provider} refused the request: HTTP {exc.code}{hint}"
    if isinstance(exc, urllib.error.URLError):
        return f"Could not reach {provider} ({type(exc.reason).__name__})"
    code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code")
    if code:
        return f"{provider} refused the message: {code}"
    return f"{provider} send failed ({type(exc).__name__})"


def _send(channel: str, destination: str) -> tuple[bool, str | None]:
    """Send one test message; return ``(accepted, provider message id)``. Raises when the provider refuses.

    ``accepted`` is False when the send function declined without raising (it found the provider unconfigured, or the
    provider did not take the message). Only WhatsApp returns a message id.
    """
    from services.notification import service as notify

    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    text = f"ShipX gateway test, {stamp}. No reply needed."
    if channel == "sms":
        return notify.send_sms(destination, text, PLATFORM_TENANT_ID), None
    if channel == "whatsapp":
        message_id = notify.send_whatsapp(destination, WHATSAPP_TEST_TEMPLATE, [], PLATFORM_TENANT_ID, WHATSAPP_TEST_LANGUAGE)
        return bool(message_id), message_id or None
    sent = notify.send_email(destination, None, "ShipX gateway test", f"<p>{text}</p>", text, PLATFORM_TENANT_ID)
    return sent, None


def send_test(ctx: TenantContext, kind: str, raw_destination: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """Send a real test message through ``kind``'s provider to a destination the admin typed.

    Returns ``{channel, provider, success, destination, message_id, error, tested_at}``; a provider refusal is a
    result (``success: false``), not an error.

    Raises:
        ResourceNotFoundError: Unknown gateway kind.
        ValidationError: The destination is not a phone number (SMS, WhatsApp) or an email address.
        RateLimitExceededError: The admin sent 10 tests in the last hour.
    """
    if kind not in CHANNELS:
        raise ResourceNotFoundError("gateway", kind)
    destination, masked = _destination(kind, raw_destination)
    rate_limit.hit(rate_limit.GATEWAY_TEST, ctx.user_id)
    status = next(p for p in provider_status() if p["channel"] == kind)
    provider = str(status["provider"])

    message_id: str | None = None
    error: str | None = None
    field = "email" if kind == "email" else "phone"
    if not is_recipient_allowed({field: destination}):
        error = "This environment only sends to recipients on its notification allowlist. Nothing was sent."
    elif not status["configured"]:
        error = f"{provider} is not configured in this deployment. Nothing was sent."
    else:
        try:
            accepted, message_id = _send(kind, destination)
            if not accepted:
                error = f"{provider} did not accept the message."
        except Exception as exc:
            logger.warning("Gateway test failed for %s: %s", kind, type(exc).__name__)
            error = _provider_error(exc, provider)

    result = {
        "channel": kind,
        "provider": provider,
        "success": error is None,
        "destination": masked,
        "message_id": message_id,
        "error": error,
        "tested_at": datetime.now(UTC).isoformat(),
    }
    try:
        insert_platform_audit(
            action=PlatformAuditAction.GATEWAY_TESTED,
            actor_id=ctx.user_id,
            target_tenant_id=None,
            details={"gateway": kind, "provider": provider, "success": error is None, "destination": masked, "error": error},
            ip_address=ip_address,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for a gateway test: %s", type(exc).__name__)
    return result
