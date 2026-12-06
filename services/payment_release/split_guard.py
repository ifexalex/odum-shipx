"""Reporting a BYO-Paystack payment that arrived without ODUM's split (Option E1 guard).

Shared by the DVA transfer path (``service.process_dva_webhook_payment``) and card checkout
(``card_checkout.settle``): the tenant admin is told automatic release is paused, and the platform audit log gets an
alert. Each step is best-effort and logged on failure; the payment itself is still recorded by the caller.
"""

import logging
from decimal import Decimal

from shared.staff_notifications import notify_staff

from . import repository as repo

logger = logging.getLogger(__name__)


def report_split_tampering(
    *,
    tenant_id: str,
    gateway_transaction_id: str,
    billing_ids: list[str],
    expected_fee_ngn: Decimal,
    collected_fee_ngn: Decimal,
    expected_subaccount_code: str,
    channel: str,
) -> None:
    """Alert the tenant admin and the platform that a payment arrived without ODUM's expected split.

    Args:
        tenant_id: The tenant whose Paystack account took the payment.
        gateway_transaction_id: Paystack's transaction id.
        billing_ids: The invoices the payment was for.
        expected_fee_ngn: ODUM's fee the split should have settled.
        collected_fee_ngn: What the split actually settled to ODUM's subaccount.
        expected_subaccount_code: ODUM's subaccount in the tenant's Paystack account.
        channel: ``dva`` (bank transfer to the customer's virtual account) or ``card`` (checkout).
    """
    logger.error(
        "BYO-Paystack split tampered for tenant=%s gateway_tx=%s channel=%s expected=%s actual=%s",
        tenant_id,
        gateway_transaction_id,
        channel,
        expected_fee_ngn,
        collected_fee_ngn,
    )
    kind = "DVA payment" if channel == "dva" else "Card payment"
    try:
        notify_staff(
            tenant_id=tenant_id,
            event_type="byo_paystack_split_tampered",
            entity_type="billing",
            entity_id=billing_ids[0] if billing_ids else tenant_id,
            title="Paystack split verification failed",
            body=(
                f"{kind} {gateway_transaction_id} arrived without the expected ODUM platform split. "
                "Automatic QR release is paused; please contact ShipX support."
            ),
            target_role="tenant_admin",
        )
    except Exception:
        logger.exception("Failed to notify tenant_admin of split tampering")
    try:
        from shared.platform_audit import PlatformAuditAction

        repo.insert_platform_audit_alert(
            action=PlatformAuditAction.BYO_PAYSTACK_SPLIT_TAMPERED,
            target_tenant_id=tenant_id,
            details={
                "gateway_transaction_id": gateway_transaction_id,
                "billing_ids": billing_ids,
                "channel": channel,
                "expected_fee_ngn": str(expected_fee_ngn),
                "collected_fee_ngn": str(collected_fee_ngn),
                "expected_subaccount_code": expected_subaccount_code or None,
            },
        )
    except Exception:
        logger.exception("Failed to write platform_audit_log for split tampering")
