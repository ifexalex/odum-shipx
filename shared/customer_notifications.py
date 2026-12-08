"""Tell a customer something: on their own channels, and in their portal bell when they have an account.

The bell matters because SMS, WhatsApp and email can each fail for reasons outside the app (an unapproved WhatsApp
template, no SMS credits, an email outage), and the portal is where the customer looks next.

The first shared home for a lookup seven modules each keep a copy of (``get_customer_contact`` in billing, claims,
notification, packing_list and payment_release, and in the storage-reminder and release-expiry jobs). The refunds
service uses it (journey audit Phase 1c); moving the others onto it is a follow-up.
"""

import logging
from typing import Any

from shared.db import execute_with_tenant
from shared.notifications import enqueue_notifications
from shared.staff_notifications import notify_staff

logger = logging.getLogger(__name__)


def get_customer_contact(tenant_id: str, customer_id: str) -> dict[str, Any] | None:
    """A customer's contact details and language, or None for an unknown or erased (anonymised) customer.

    ``user_id`` is the customer's portal account (``tenant_user.id``), or None when they have none; ``locale`` is that
    account's language, ``en`` without one.
    """
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT c.id::text AS id, c.user_id, c.name, c.phone, c.email, c.whatsapp,
               COALESCE(tu.locale, 'en') AS locale
        FROM customer c
        LEFT JOIN tenant_user tu ON tu.id = c.user_id AND tu.tenant_id = c.tenant_id
        WHERE c.tenant_id = %s AND c.id = %s AND c.anonymised_at IS NULL
        LIMIT 1
        """,
        (tenant_id, customer_id),
    )
    return rows[0] if rows else None


def notify_customer(
    tenant_id: str,
    customer_id: str,
    event_type: str,
    request_id: str,
    template_data: dict[str, Any],
    *,
    bell_title: str,
    bell_body: str,
    entity_type: str,
    entity_id: str | None = None,
) -> None:
    """Send the customer ``event_type`` on their channels, and put it in their portal bell if they have an account.

    Never raises: a notification outage must not fail what triggered it. Logs ids only, never contact details.

    Args:
        tenant_id: The tenant.
        customer_id: Whom to tell.
        event_type: The notification event (its texts live in ``services/notification/service.py``).
        request_id: For tracing.
        template_data: The event's values.
        bell_title: The bell entry's title.
        bell_body: The bell entry's text.
        entity_type: What the bell entry opens.
        entity_id: Which one.
    """
    try:
        customer = get_customer_contact(tenant_id, customer_id)
        if not customer:
            return
        enqueue_notifications(
            tenant_id=tenant_id,
            event_type=event_type,
            recipient={
                "phone": customer.get("phone") or "",
                "email": customer.get("email") or "",
                "whatsapp": customer.get("whatsapp") or "",
                "name": customer.get("name") or "",
            },
            template_data=template_data,
            locale=customer.get("locale", "en"),
            request_id=request_id,
            customer_id=customer_id,
        )
        if customer.get("user_id"):
            notify_staff(
                tenant_id=tenant_id,
                event_type=event_type,
                entity_type=entity_type,
                entity_id=entity_id,
                title=bell_title,
                body=bell_body,
                target_user_id=str(customer["user_id"]),
            )
    except Exception:
        logger.exception("Failed to enqueue %s notification for customer %s", event_type, customer_id)
