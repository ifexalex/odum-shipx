"""Business logic for the Payment Release service.

Handles payment confirmation against billing records, release note generation
(full and partial), warehouse pickup recording with delegate support, and
carryover ledger creation when releasing with outstanding balances.
"""

import logging
import os
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from shared import pickup_code
from shared.audit import log_audit
from shared.customer_notifications import notify_customer_refund_awaiting_choice
from shared.db import tenant_transaction
from shared.events import publish_event
from shared.exceptions import (
    BusinessRuleViolationError,
    IllegalTransitionError,
    InsufficientPermissionsError,
    ResourceNotFoundError,
    ServiceUnavailableError,
)
from shared.notifications import enqueue_notification, enqueue_notifications
from shared.period_lock import assert_period_open
from shared.providers import get_storage_provider
from shared.staff_notifications import notify_staff
from shared.storage_terms import NO_STORAGE_RESPONSE, StorageTerms, storage_terms, unpaid_storage_ngn
from shared.tenant_context import UserRole
from shared.tenant_policies import release_note_valid_until
from shared.validation import safe_filename

from . import repository as repo
from .models import ConfirmPaymentRequest
from .split_guard import report_split_tampering

logger = logging.getLogger(__name__)

_TOLERANCE = Decimal("0.01")

# ---------------------------------------------------------------------------
# S3 configuration for payment-claim evidence
# ---------------------------------------------------------------------------

_URL_EXPIRY = 3600  # 1 hour


def _is_note_expired(note: dict[str, Any]) -> bool:
    """Return True if a release note's valid_until date is strictly in the past."""
    vu = note.get("valid_until")
    if vu is None:
        return False
    if isinstance(vu, datetime):
        vu_date = vu.date()
    elif isinstance(vu, date):
        vu_date = vu
    elif isinstance(vu, str) and vu.strip():
        try:
            vu_date = date.fromisoformat(vu.strip()[:10])
        except ValueError:
            return False
    else:
        return False
    return vu_date < date.today()


_PAYMENT_STAFF_ROLES = (UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER, UserRole.ACCOUNTING_STAFF)
_RELEASE_NOTE_STAFF_ROLES = (
    UserRole.TENANT_ADMIN,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.WAREHOUSE_ATTENDANT,
)


def _is_customer_only(ctx: Any, *staff_roles: UserRole) -> bool:
    roles_to_check = staff_roles or _RELEASE_NOTE_STAFF_ROLES
    must_scope = getattr(ctx, "must_scope_to_customer", None)
    if callable(must_scope):
        return bool(must_scope(*roles_to_check))
    return bool(getattr(ctx, "is_customer_only", ctx.role == UserRole.CUSTOMER))


# ---------------------------------------------------------------------------
# Payment confirmation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _SystemActor:
    """The actor for what the platform does on its own, e.g. a release note issued because a gateway payment settled.

    ``generate_release_note`` reads ``ctx.role`` for the audit row and ``ctx.has_role`` only to authorise a release on
    credit, which the system never does.
    """

    role: str = "system"
    user_id: str | None = None

    def has_role(self, *_roles: Any) -> bool:
        return False


SYSTEM_ACTOR = _SystemActor()

#: Why an auto-issue did not run, in words staff can act on. A reason not listed here needs no staff action: the goods
#: are not at the warehouse yet, or every carton already has a note.
_AUTO_ISSUE_STAFF_REASONS = {
    "failed": "the release note could not be issued automatically",
    "expired_note_needs_reissue": "an expired release note has uncollected cartons and needs to be re-issued",
}


def _auto_issue_release_note(
    tenant_id: str,
    billing_id: str,
    actor_id: str | None,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Issue a full release note for an invoice that became paid or overpaid while its goods are at the warehouse.

    Best effort: never rolls back or fails the payment that triggered it.

    Returns:
        ``(note, None)`` when a note was issued, else ``(None, reason)``: ``not_paid``, ``not_at_warehouse``,
        ``expired_note_needs_reissue``, ``nothing_to_release`` or ``failed``.
    """
    try:
        billing = repo.get_billing_by_id(tenant_id, billing_id)
        if not billing or str(billing.get("status") or "") not in {"paid", "overpaid"}:
            return None, "not_paid"
        if str(billing.get("container_status") or "") != "at_warehouse":
            return None, "not_at_warehouse"

        # If an expired credit/partial release note still holds uncollected cartons, staff must re-issue that note
        # rather than letting auto-issue create a second root note (which would over-release collected cartons and
        # break CU-02 storage-fee chain tracking).
        if repo.has_unreissued_expired_release_note(tenant_id, billing_id):
            return None, "expired_note_needs_reissue"

        total_cartons = int(billing.get("total_cartons") or 0)
        already_released = repo.get_active_release_note_total_cartons(tenant_id, billing_id) + repo.get_expired_picked_up_cartons(
            tenant_id, billing_id
        )
        remaining = total_cartons - already_released
        if remaining <= 0:
            return None, "nothing_to_release"

        approved_tags = repo.get_approved_carton_tags_for_billing(
            tenant_id, str(billing["customer_id"]), str(billing["container_id"])
        )
        released_tags = set(repo.get_active_release_note_carton_tags(tenant_id, billing_id))
        unreleased_tags = [t for t in approved_tags if t not in released_tags]

        from .models import GenerateReleaseNoteRequest

        if unreleased_tags and len(unreleased_tags) == remaining:
            rn_req = GenerateReleaseNoteRequest(billing_id=billing_id, carton_tags=unreleased_tags)
        else:
            rn_req = GenerateReleaseNoteRequest(
                billing_id=billing_id,
                packages_released=remaining,
                package_unit="carton",
                carton_tags=unreleased_tags,
            )

        note = generate_release_note(
            tenant_id=tenant_id,
            req=rn_req,
            actor_id=actor_id,
            ctx=ctx,
            request_id=request_id,
            ip_address=ip_address,
        )
        return {"id": note["id"], "release_note_number": note.get("release_note_number")}, None
    except Exception:
        logger.warning("Auto-issuance of release note skipped for billing %s", billing_id, exc_info=True)
        return None, "failed"


def auto_issue_release_notes_for_container(
    tenant_id: str,
    container_id: str,
    *,
    request_id: str = "",
) -> list[dict[str, Any]]:
    """Issue deferred release notes for invoices paid at ``cleared`` once the container reaches ``at_warehouse``.

    Best effort per invoice: a failure on one invoice alerts Nigeria staff and never fails the container's status
    transition. Invoices with a ``split_tampered`` fee ledger row are skipped so tampered BYO splits stay gated on
    staff review.
    """
    issued: list[dict[str, Any]] = []
    for billing in repo.list_paid_billings_for_container(tenant_id, container_id):
        billing_id = str(billing["id"])
        invoice_label = str(billing.get("invoice_number") or "the invoice")
        try:
            if repo.has_split_tampered_ledger_for_billing(tenant_id, billing_id):
                continue
            note, skipped = _auto_issue_release_note(tenant_id, billing_id, None, SYSTEM_ACTOR, request_id=request_id)
            if note is not None:
                issued.append(note)
            else:
                _report_auto_issue_skipped(tenant_id, billing_id, invoice_label, skipped)
        except Exception:
            logger.warning("Deferred auto-release failed for billing %s on container %s", billing_id, container_id, exc_info=True)
    return issued


def _try_auto_issue_release_note(
    tenant_id: str,
    billing_id: str,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any] | None:
    """Auto-issue a full release note after a staff-confirmed payment; the note, or None if none was issued."""
    note, _ = _auto_issue_release_note(tenant_id, billing_id, actor_id, ctx, request_id=request_id, ip_address=ip_address)
    return note


def confirm_payment(
    tenant_id: str,
    billing_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
    *,
    _tenant_short: str | None = None,
    _defer_side_effects: bool = False,
) -> dict[str, Any]:
    """Record a payment and update billing status."""
    assert_period_open(tenant_id)
    billing = repo.get_billing_by_id(tenant_id, billing_id)
    if not billing:
        raise ResourceNotFoundError("billing", billing_id)

    # Same rule as the gateway path (webhook.validate_billing_for_webhook): money
    # cannot be recorded against an invoice that was cancelled or waived. Without it
    # the status recompute below would flip a cancelled invoice to 'paid'.
    if billing["status"] in {"cancelled", "waived"}:
        raise BusinessRuleViolationError(
            f"Billing {billing_id} is '{billing['status']}' and cannot accept payments.",
            rule_id="BILLING_NOT_PAYABLE",
        )

    amount_ngn = Decimal(str(req.amount_ngn))

    # Receipt number — generated for every payment, mirroring the physical
    # cash receipt booklet (e.g. "ACM-RCT-20260822-0001"). Feeds the receipt
    # PDF generator (services/excel/export_receipt_pdf.py). The number itself is
    # allocated inside record_payment's transaction so two payments recorded at
    # the same moment cannot share one.
    tenant_short = _tenant_short if _tenant_short is not None else repo.get_tenant_short(tenant_id)

    # Payment record, invoice total + status, and any overpayment refund are
    # written in one transaction; the status is computed from the stored total.
    try:
        recorded = repo.record_payment(
            tenant_id,
            billing_id,
            amount_ngn,
            {
                "payment_method": req.payment_method,
                "reference_number": req.payment_reference,
                "payment_date": date.today(),
                "recorded_by": actor_id,
                "payer_name": getattr(req, "payer_name", None),
                "payer_address": getattr(req, "payer_address", None),
                "bank_name": getattr(req, "bank_name", None),
                "cheque_number": getattr(req, "cheque_number", None),
                "warehouse_id": getattr(req, "warehouse_id", None),
                "physical_receipt_number": getattr(req, "physical_receipt_number", None),
            },
            tolerance=_TOLERANCE,
            receipt_prefix=f"{tenant_short}-RCT-{date.today():%Y%m%d}",
        )
    except repo.BillingNotPayableError as exc:
        raise BusinessRuleViolationError(
            f"Billing {billing_id} cannot accept payments ({exc.reason}).",
            rule_id="BILLING_NOT_PAYABLE",
        ) from exc
    if recorded is None:
        raise RuntimeError("record_payment returned None for a manual payment")
    payment = recorded.payment
    updated_billing = recorded.billing
    new_status = str(updated_billing["status"])

    if not _defer_side_effects:
        publish_event(
            source="logistics.payment_release",
            detail_type="PaymentConfirmed",
            tenant_id=tenant_id,
            payload={
                "payment_id": str(payment["id"]),
                "billing_id": billing_id,
                "amount_ngn": str(amount_ngn),
                "new_status": new_status,
            },
            request_id=request_id,
        )

        log_audit(
            tenant_id=tenant_id,
            entity_type="payment_record",
            entity_id=str(payment["id"]),
            action="CREATE",
            actor_id=actor_id,
            actor_role=str(ctx.role),
            after_state={"billing_id": billing_id, "amount_ngn": str(amount_ngn), "billing_status": new_status},
            ip_address=ip_address,
        )

    confirmed_at = payment.get("created_at") or datetime.now(UTC)
    outstanding = Decimal(str(updated_billing["balance_ngn"]))
    auto_release_note = None
    if not _defer_side_effects and new_status in {"paid", "overpaid"}:
        auto_release_note = _try_auto_issue_release_note(
            tenant_id, billing_id, actor_id, ctx, request_id=request_id, ip_address=ip_address
        )
    overpayment_refund_id = getattr(recorded, "overpayment_refund_id", None)
    if not _defer_side_effects and overpayment_refund_id and recorded.overpayment_ngn > 0:
        notify_customer_refund_awaiting_choice(
            tenant_id,
            str(billing["customer_id"]),
            overpayment_refund_id,
            recorded.overpayment_ngn,
            about=f"invoice {billing.get('invoice_number')}" if billing.get("invoice_number") else None,
            request_id=request_id,
        )

    result: dict[str, Any] = {
        "payment_id": str(payment["id"]),
        "billing_id": billing_id,
        "amount_ngn": amount_ngn,
        "new_payment_status": new_status,
        "outstanding_ngn": outstanding,
        "release_note_available": new_status in {"paid", "overpaid"},
        "auto_release_note": auto_release_note,
        "confirmed_at": confirmed_at,
        "receipt_number": payment.get("receipt_number"),
    }
    if _defer_side_effects and overpayment_refund_id and recorded.overpayment_ngn > 0:
        result["_overpayment_refund_id"] = overpayment_refund_id
        result["_overpayment_ngn"] = recorded.overpayment_ngn
    return result


# ---------------------------------------------------------------------------
# Payment claims — customers' "I've made this payment" transfers to the tenant's own account
#
# Customers can no longer submit them (owner's decision 2026-12-06): a transfer to the tenant's own account carried
# no ODUM fee, so customers now pay by DVA or card only, and staff record cash and other offline payments with
# confirm_payment(). Claims already submitted are still listed, opened and confirmed or rejected here.
# ---------------------------------------------------------------------------


def _customer_owns_billing(tenant_id: str, ctx: Any, billing: dict[str, Any]) -> bool:
    if not _is_customer_only(ctx, *_PAYMENT_STAFF_ROLES):
        return True
    customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
    return customer is not None and str(billing["customer_id"]) == str(customer["id"])


def list_payment_claims(tenant_id: str, billing_id: str, ctx: Any) -> list[dict[str, Any]]:
    billing = repo.get_billing_by_id(tenant_id, billing_id)
    if not billing or not _customer_owns_billing(tenant_id, ctx, billing):
        raise ResourceNotFoundError("billing", billing_id)
    return [dict(c) for c in repo.list_payment_claims_for_billing(tenant_id, billing_id)]


def get_payment_claim_evidence_url(tenant_id: str, claim_id: str, ctx: Any) -> dict[str, Any]:
    """Presigned GET for a claim's evidence file — staff need to actually see
    the receipt before confirming a claim, not just its filename."""
    claim = repo.get_payment_claim_by_id(tenant_id, claim_id)
    if not claim:
        raise ResourceNotFoundError("payment_claim", claim_id)

    billing = repo.get_billing_by_id(tenant_id, str(claim["billing_id"]))
    if not billing or not _customer_owns_billing(tenant_id, ctx, billing):
        raise ResourceNotFoundError("payment_claim", claim_id)

    file_key: str = claim["evidence_file_key"]
    expected_prefix = f"{tenant_id}/payment-claims/{claim['billing_id']}/"
    if not file_key.startswith(expected_prefix) or ".." in file_key[len(expected_prefix) :]:
        raise ResourceNotFoundError("payment_claim", claim_id)

    disposition = f'attachment; filename="{safe_filename(claim["evidence_file_name"], default="evidence")}"'
    url = get_storage_provider().presigned_get_url(file_key, expires_in=300, response_content_disposition=disposition)
    return {"url": url}


def confirm_payment_claim(
    tenant_id: str,
    claim_id: str,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Staff confirms a claim: records the real payment via confirm_payment()
    (the same code path used for any other manually-recorded payment) and
    links the claim to it atomically inside one transaction.
    """
    claim = repo.get_payment_claim_by_id(tenant_id, claim_id)
    if not claim:
        raise ResourceNotFoundError("payment_claim", claim_id)
    if claim["status"] != "pending":
        raise BusinessRuleViolationError(
            f"Claim is already {claim['status']} — nothing to confirm.",
            rule_id="PAYMENT_CLAIM_NOT_PENDING",
        )

    # Resolve PLATFORM-scoped tenant_short BEFORE opening tenant_transaction.
    tenant_short = repo.get_tenant_short(tenant_id)
    billing_id_str = str(claim["billing_id"])
    amount_ngn = Decimal(str(claim["amount_ngn"]))
    confirm_req = ConfirmPaymentRequest(
        amount_ngn=amount_ngn,
        payment_method="bank_transfer",
        payment_reference=f"payment_claim:{claim_id}",
    )
    with tenant_transaction(tenant_id):
        locked = repo.lock_payment_claim(tenant_id, claim_id)
        if locked is not None and locked.get("status") != "pending":
            raise BusinessRuleViolationError(
                f"Claim is already {locked['status']} — nothing to confirm.",
                rule_id="PAYMENT_CLAIM_NOT_PENDING",
            )
        payment_result = confirm_payment(
            tenant_id,
            billing_id_str,
            confirm_req,
            actor_id=actor_id,
            ctx=ctx,
            request_id=request_id,
            ip_address=ip_address,
            _tenant_short=tenant_short,
            _defer_side_effects=True,
        )
        updated = repo.update_payment_claim_status(
            tenant_id,
            claim_id,
            status="confirmed",
            reviewed_by=actor_id,
            payment_record_id=payment_result["payment_id"],
        )
        if updated is None:
            raise BusinessRuleViolationError(
                "Claim is no longer pending — confirmation aborted.",
                rule_id="PAYMENT_CLAIM_NOT_PENDING",
            )

    publish_event(
        source="logistics.payment_release",
        detail_type="PaymentConfirmed",
        tenant_id=tenant_id,
        payload={
            "payment_id": payment_result["payment_id"],
            "billing_id": billing_id_str,
            "amount_ngn": str(amount_ngn),
            "new_status": payment_result["new_payment_status"],
        },
        request_id=request_id,
    )
    log_audit(
        tenant_id=tenant_id,
        entity_type="payment_record",
        entity_id=payment_result["payment_id"],
        action="CREATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        after_state={
            "billing_id": billing_id_str,
            "amount_ngn": str(amount_ngn),
            "billing_status": payment_result["new_payment_status"],
        },
        ip_address=ip_address,
    )
    log_audit(
        tenant_id=tenant_id,
        entity_type="payment_claim",
        entity_id=claim_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"status": "pending"},
        after_state={"status": "confirmed", "payment_record_id": payment_result["payment_id"]},
        ip_address=ip_address,
    )
    _notify_customer_payment_claim_reviewed(
        tenant_id,
        str(claim["customer_id"]),
        "payment_claim_confirmed",
        request_id,
        template_data={"amount_ngn": str(claim["amount_ngn"])},
    )
    overpayment_refund_id = payment_result.pop("_overpayment_refund_id", None)
    overpayment_ngn = payment_result.pop("_overpayment_ngn", None)
    if overpayment_refund_id and overpayment_ngn:
        notify_customer_refund_awaiting_choice(
            tenant_id,
            str(claim["customer_id"]),
            overpayment_refund_id,
            overpayment_ngn,
            request_id=request_id,
        )
    if payment_result.get("new_payment_status") in {"paid", "overpaid"}:
        auto_rn = _try_auto_issue_release_note(
            tenant_id, billing_id_str, actor_id, ctx, request_id=request_id, ip_address=ip_address
        )
        if auto_rn:
            payment_result = {**payment_result, "auto_release_note": auto_rn}
    return {**dict(updated), **payment_result}


def reject_payment_claim(
    tenant_id: str,
    claim_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    claim = repo.get_payment_claim_by_id(tenant_id, claim_id)
    if not claim:
        raise ResourceNotFoundError("payment_claim", claim_id)
    if claim["status"] != "pending":
        raise BusinessRuleViolationError(
            f"Claim is already {claim['status']} — nothing to reject.",
            rule_id="PAYMENT_CLAIM_NOT_PENDING",
        )

    updated = repo.update_payment_claim_status(
        tenant_id, claim_id, status="rejected", reviewed_by=actor_id, rejection_reason=req.reason
    )
    if updated is None:
        raise BusinessRuleViolationError(
            "Claim is no longer pending — nothing to reject.",
            rule_id="PAYMENT_CLAIM_NOT_PENDING",
        )

    publish_event(
        source="logistics.payment_release",
        detail_type="PaymentClaimRejected",
        tenant_id=tenant_id,
        payload={"claim_id": claim_id, "billing_id": str(claim["billing_id"]), "reason": req.reason},
        request_id=request_id,
    )
    log_audit(
        tenant_id=tenant_id,
        entity_type="payment_claim",
        entity_id=claim_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"status": "pending"},
        after_state={"status": "rejected", "rejection_reason": req.reason},
        ip_address=ip_address,
    )
    _notify_customer_payment_claim_reviewed(
        tenant_id,
        str(claim["customer_id"]),
        "payment_claim_rejected",
        request_id,
        template_data={"amount_ngn": str(claim["amount_ngn"]), "reason": req.reason},
    )
    return dict(updated)


def _notify_customer_payment_claim_reviewed(
    tenant_id: str,
    customer_id: str,
    event_type: str,
    request_id: str,
    template_data: dict[str, Any],
) -> None:
    """Best-effort customer notification for a confirmed or rejected payment claim.

    A claim review with no notification left the customer (and every staff member who checked "did the customer hear
    back") with no signal the review had even happened.
    """
    if event_type == "payment_claim_confirmed":
        title = "Payment confirmed"
        body = f"Your payment of NGN {template_data.get('amount_ngn')} has been confirmed."
    else:
        title = "Payment claim rejected"
        body = (
            f"Your payment claim of NGN {template_data.get('amount_ngn')} was not confirmed. "
            f"Reason: {template_data.get('reason')}"
        )
    _notify_customer(
        tenant_id,
        customer_id,
        event_type,
        request_id,
        template_data,
        bell_title=title,
        bell_body=body,
        entity_type="payment_claim",
    )


def _notify_customer(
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
    """Send a customer a message on their channels, and put it in their portal bell if they have an account.

    The bell matters because SMS, WhatsApp and email can fail for reasons outside the app (an unregistered WhatsApp
    template, no SMS credits, an email outage). Never raises: a notification outage must not fail what triggered it.
    """
    try:
        customer = repo.get_customer_contact(tenant_id, customer_id)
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


def _send_payment_receipt(
    tenant_id: str,
    customer_id: str,
    *,
    amount_ngn: Decimal,
    invoices: list[str],
    billing_id: str,
    request_id: str = "",
    fee_ngn: Decimal | None = None,
    is_partial: bool = False,
    awaiting_warehouse: bool = False,
) -> None:
    """Tell the customer an online payment was received, and Nigeria staff that it was (journey audit CU-04).

    The customer's message reuses ``payment_claim_confirmed`` ("Your payment of NGN … has been confirmed"), whose
    WhatsApp template is already approved; the invoices and any verification fee go in the email's details.
    """
    amount = f"{amount_ngn:,.2f}"
    data: dict[str, Any] = {"amount_ngn": amount, "invoices": ", ".join(invoices)}
    if fee_ngn:
        data["verification_fee_ngn"] = f"{fee_ngn:,.2f}"
    if is_partial:
        bell_title = "Part payment received"
        bell_body = f"Your part payment of NGN {amount} was applied to {data['invoices']}. A balance remains."
    elif awaiting_warehouse:
        bell_title = "Payment received"
        bell_body = (
            f"Your payment of NGN {amount} was applied to {data['invoices']}. "
            "Your QR release note will be issued automatically once your shipment reaches our warehouse."
        )
    else:
        bell_title = "Payment received"
        bell_body = f"Your payment of NGN {amount} was received and applied to {data['invoices']}."
    _notify_customer(
        tenant_id,
        customer_id,
        "payment_claim_confirmed",
        request_id,
        data,
        bell_title=bell_title,
        bell_body=bell_body,
        entity_type="billing",
        entity_id=billing_id,
    )
    for role in ("accounting_staff", "finance_manager"):
        notify_staff(
            tenant_id=tenant_id,
            event_type="online_payment_received",
            entity_type="billing",
            entity_id=billing_id,
            title="Payment received online",
            body=f"NGN {amount} was paid online and applied to {data['invoices']}.",
            target_role=role,
        )


def _report_auto_issue_skipped(tenant_id: str, billing_id: str, invoice_label: str, reason: str | None) -> None:
    """Ask Nigeria staff and Accounting to issue a release note the payment should have issued."""
    words = _AUTO_ISSUE_STAFF_REASONS.get(reason or "")
    if words is None:
        return
    for role in ("nigeria_office_staff", "accounting_staff"):
        notify_staff(
            tenant_id=tenant_id,
            event_type="release_note_needs_staff",
            entity_type="billing",
            entity_id=billing_id,
            title=f"Paid online: issue the release note for {invoice_label}",
            body=f"{invoice_label} is paid, but {words}. Issue the release note from the invoice.",
            target_role=role,
        )


def process_webhook_payment(
    tenant_id: str,
    billing_id: str,
    amount_ngn: Decimal,
    payment_method: str,
    payment_reference: str,
    gateway_transaction_id: str,
    request_id: str = "",
    *,
    suppress_auto_release: bool = False,
    notify: bool = True,
    overpayment_choice: str | None = None,
) -> dict[str, Any] | None:
    """Confirm a payment received via gateway webhook.

    Returns the payment confirmation dict, or None if the payment was already
    recorded (duplicate webhook delivery).

    A payment that leaves the invoice paid issues its release note the way a staff-confirmed payment does (owner
    decision JD-2); when only a person can now issue it, Nigeria staff are asked to. With ``notify`` (the default; a
    DVA transfer spread over several invoices sends one receipt for all of them instead) the customer gets a receipt
    and Nigeria staff are told.

    Duplicate detection: ON CONFLICT DO NOTHING on gateway_transaction_id means
    create_webhook_payment_record returns None on a duplicate — we surface that as
    a no-op rather than an error.
    """
    from . import webhook as wh

    billing = repo.get_billing_by_id(tenant_id, billing_id)
    if not billing:
        raise ResourceNotFoundError("billing", billing_id)

    wh.validate_billing_for_webhook(billing, billing_id)

    amount_ngn = Decimal(str(amount_ngn))

    try:
        recorded = repo.record_payment(
            tenant_id,
            billing_id,
            amount_ngn,
            {
                "payment_method": payment_method,
                "reference_number": payment_reference,
                "payment_date": datetime.now(UTC).date(),
                "recorded_by": None,
            },
            tolerance=_TOLERANCE,
            gateway_transaction_id=gateway_transaction_id,
            overpayment_choice=overpayment_choice,
        )
    except repo.BillingNotPayableError as exc:
        raise BusinessRuleViolationError(
            f"Billing {billing_id} cannot accept payments ({exc.reason}).",
            rule_id="BR-WEBHOOK-001",
        ) from exc

    if recorded is None:
        logger.info(
            "Duplicate webhook payment skipped: billing=%s gateway_tx=%s",
            billing_id,
            gateway_transaction_id,
        )
        return None

    payment = recorded.payment
    updated_billing = recorded.billing
    new_status = str(updated_billing["status"])

    publish_event(
        source="logistics.payment_release",
        detail_type="PaymentConfirmed",
        tenant_id=tenant_id,
        payload={
            "payment_id": str(payment["id"]),
            "billing_id": billing_id,
            "amount_ngn": str(amount_ngn),
            "new_status": new_status,
            "source": "gateway_webhook",
            "gateway": payment_method,
            "suppress_auto_release": suppress_auto_release,
        },
        request_id=request_id,
    )

    # Ground-truth gap found live: actor_id="gateway" is not a UUID, but
    # audit_log.actor_id is a `UUID REFERENCES tenant_user(id)` column —
    # every webhook-confirmed payment has silently failed to write an audit
    # record since this code was written (log_audit swallows the resulting
    # exception and only logs a WARNING, so nothing here ever surfaced it).
    # Confirmed live: the raw insert raises "invalid input syntax for type
    # uuid: gateway". None is a valid, intentional "no human actor" value —
    # actor_role="system" already says why.
    log_audit(
        tenant_id=tenant_id,
        entity_type="payment_record",
        entity_id=str(payment["id"]),
        action="CREATE",
        actor_id=None,
        actor_role="system",
        after_state={
            "billing_id": billing_id,
            "amount_ngn": str(amount_ngn),
            "billing_status": new_status,
            "gateway": payment_method,
            "suppress_auto_release": suppress_auto_release,
        },
    )

    outstanding = Decimal(str(updated_billing["balance_ngn"]))
    invoice_label = str(billing.get("invoice_number") or "the invoice")
    auto_release_note = None
    skipped: str | None = None
    if new_status in {"paid", "overpaid"} and not suppress_auto_release:
        auto_release_note, skipped = _auto_issue_release_note(tenant_id, billing_id, None, SYSTEM_ACTOR, request_id=request_id)
        if auto_release_note is None:
            _report_auto_issue_skipped(tenant_id, billing_id, invoice_label, skipped)
    if notify:
        _send_payment_receipt(
            tenant_id,
            str(billing["customer_id"]),
            amount_ngn=amount_ngn,
            invoices=[invoice_label],
            billing_id=billing_id,
            request_id=request_id,
            is_partial=new_status not in {"paid", "overpaid"},
            awaiting_warehouse=(auto_release_note is None and skipped == "not_at_warehouse"),
        )
    overpayment_refund_id = getattr(recorded, "overpayment_refund_id", None)
    if overpayment_refund_id and recorded.overpayment_ngn > 0 and overpayment_choice is None:
        notify_customer_refund_awaiting_choice(
            tenant_id,
            str(billing["customer_id"]),
            overpayment_refund_id,
            recorded.overpayment_ngn,
            about=f"invoice {billing.get('invoice_number')}" if billing.get("invoice_number") else None,
            request_id=request_id,
        )
    return {
        "payment_id": str(payment["id"]),
        "billing_id": billing_id,
        "invoice_number": billing.get("invoice_number"),
        "amount_ngn": amount_ngn,
        "new_payment_status": new_status,
        "outstanding_ngn": outstanding,
        "overpayment_ngn": recorded.overpayment_ngn,
        "release_note_available": (new_status in {"paid", "overpaid"}) and not suppress_auto_release,
        "auto_release_note": auto_release_note,
        "auto_release_skipped_reason": skipped,
        "confirmed_at": payment.get("created_at") or datetime.now(UTC),
    }


# ---------------------------------------------------------------------------
# Release note generation
# ---------------------------------------------------------------------------


def generate_release_note(
    tenant_id: str,
    req: Any,
    actor_id: str | None,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Generate a release note for a customer's cartons.

    Enforces payment rules (BR-BL-002, BR-BL-003, BR-BL-004).

    Supports two release-quantity models (additive — see 13_api_payment_release.md):
      - carton_tags: the existing per-carton-tag flow (claims/manifest tags).
      - packages_released + package_unit: count-based ("5 of 8 CTNS"), matching
        both the physical paper form and bulk-quantity manifest import (7.41)
        data that carries no per-carton tags at all.
    """
    billing = repo.get_billing_by_id(tenant_id, req.billing_id)
    if not billing:
        raise ResourceNotFoundError("billing", req.billing_id)

    carton_tags = list(dict.fromkeys(req.carton_tags))
    is_count_based = not carton_tags and req.packages_released is not None
    packages_released = req.packages_released if is_count_based else None
    count_released = int(packages_released) if packages_released is not None else 0

    if req.release_with_outstanding:
        if ctx is not None and not ctx.has_role(UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER):
            raise InsufficientPermissionsError(
                action="release_with_outstanding",
                required_role="finance_manager",
            )
        if not req.approval_notes:
            raise BusinessRuleViolationError(
                "approval_notes is required when releasing with outstanding balance",
                rule_id="APPROVAL_NOTES_REQUIRED",
            )
        if ctx is not None and not ctx.has_role(UserRole.TENANT_ADMIN):
            from shared.tenant_policies import resolve_policy_for_date

            snap = repo.get_customer_credit_snapshot(tenant_id, str(billing["customer_id"]))
            defaults = resolve_policy_for_date(tenant_id, "credit_defaults")
            default_limit = Decimal(str(defaults.get("default_credit_limit_ngn", 0)))
            effective_limit = (
                Decimal(str(snap["credit_limit_ngn"])) if snap.get("credit_limit_ngn") is not None else default_limit
            )
            current_exposure = Decimal(str(snap.get("unpaid_billing_ngn") or "0")) + Decimal(
                str(snap.get("active_carryover_ngn") or "0")
            )
            if current_exposure > effective_limit:
                raise InsufficientPermissionsError(
                    "Customer exposure exceeds their credit limit; tenant_admin approval is required "
                    "for over-limit credit release."
                )

    requested_warehouse_id = getattr(req, "warehouse_id", None)
    warehouse_row = repo.get_warehouse_by_id(tenant_id, requested_warehouse_id) if requested_warehouse_id else None
    if requested_warehouse_id and warehouse_row is not None and not warehouse_row.get("is_active", True):
        raise BusinessRuleViolationError(
            "Selected warehouse is inactive and cannot be used for new release notes.",
            rule_id="WAREHOUSE_INACTIVE",
        )
    warehouse_id = requested_warehouse_id
    if warehouse_row is None:
        warehouse_row = repo.get_default_warehouse(tenant_id)
        warehouse_id = str(warehouse_row["id"]) if warehouse_row else None

    if not is_count_based:
        approved_tags = repo.get_approved_carton_tags_for_billing(
            tenant_id, str(billing["customer_id"]), str(billing["container_id"])
        )
        if approved_tags:
            unknown_tags = set(carton_tags) - set(approved_tags)
            if unknown_tags:
                raise BusinessRuleViolationError(
                    f"Carton tags not found on approved packing lists for this invoice: {', '.join(sorted(unknown_tags))}",
                    rule_id="INVALID_CARTON_TAGS",
                )

    is_on_credit = bool(req.release_with_outstanding)
    credit_granted_by = actor_id if is_on_credit else None
    # Derive approver display name from the authenticated admin record — never trust a typed name (TA-02 / TC-03).
    credit_granted_by_name = (repo.get_tenant_user_name(tenant_id, actor_id) or actor_id) if is_on_credit and actor_id else None

    tenant_short = repo.get_tenant_short(tenant_id)

    with tenant_transaction(tenant_id):
        locked_billing = repo.lock_billing(tenant_id, req.billing_id)
        if locked_billing is not None:
            billing = {**billing, **locked_billing}

        payment_status = billing["status"]
        if payment_status == "cancelled":
            raise BusinessRuleViolationError(
                "Cannot generate a release note for a cancelled invoice.",
                rule_id="BILLING_CANCELLED",
            )

        amount_paid = Decimal(str(billing["amount_paid_ngn"]))
        total_due = Decimal(str(billing["total_ngn"]))
        total_cbm = Decimal(str(billing["total_cbm"] or "0"))
        total_cartons_for_customer = int(billing["total_cartons"] or 0)

        already_total_cartons = repo.get_active_release_note_total_cartons(tenant_id, req.billing_id)
        already_released_tags: set[str] = set()
        already_released_count = 0
        selected_tag_count = len(carton_tags)

        if is_count_based:
            already_released_count = max(
                repo.get_active_release_note_packages_released(tenant_id, req.billing_id),
                already_total_cartons,
            )
            if already_released_count + count_released > total_cartons_for_customer:
                remaining = max(0, total_cartons_for_customer - already_released_count)
                raise BusinessRuleViolationError(
                    f"Requested {count_released} {req.package_unit} exceeds the {remaining} "
                    f"remaining unreleased (of {total_cartons_for_customer} total; "
                    f"{already_released_count} already on an active or picked-up release note).",
                    rule_id="BR-RN-OVERRELEASE-001",
                )
        else:
            already_released_tags = set(repo.get_active_release_note_carton_tags(tenant_id, req.billing_id))
            duplicate_tags = already_released_tags & set(carton_tags)
            if duplicate_tags:
                raise BusinessRuleViolationError(
                    f"These carton tags are already on an active or picked-up release note: {', '.join(sorted(duplicate_tags))}",
                    rule_id="BR-RN-DUPLICATE-001",
                )
            tag_quantities = repo.get_carton_tag_quantities(
                tenant_id,
                str(billing["customer_id"]),
                str(billing["container_id"]),
                carton_tags,
            )
            selected_tag_count = sum(tag_quantities.get(tag, 1) for tag in carton_tags)
            already_released_count = max(len(already_released_tags), already_total_cartons)
            if total_cartons_for_customer > 0 and already_released_count + selected_tag_count > total_cartons_for_customer:
                remaining = max(0, total_cartons_for_customer - already_released_count)
                raise BusinessRuleViolationError(
                    f"Requested {selected_tag_count} cartons exceeds the {remaining} "
                    f"remaining unreleased (of {total_cartons_for_customer} total).",
                    rule_id="BR-RN-OVERRELEASE-001",
                )

        # Payment check (cumulative across already-released + newly-requested cartons)
        if payment_status in {"paid", "overpaid"}:
            pass  # fully paid — always allow
        elif payment_status == "partially_paid":
            if not req.release_with_outstanding:
                if is_count_based:
                    cumulative_count = already_released_count + count_released
                    required_payment = (
                        Decimal(cumulative_count) / total_cartons_for_customer * total_due
                        if total_cartons_for_customer > 0
                        else total_due
                    )
                else:
                    tags_for_cbm = (
                        list(dict.fromkeys([*sorted(already_released_tags), *carton_tags]))
                        if already_released_tags
                        else carton_tags
                    )
                    selected_cbm = repo.get_cbm_for_carton_tags(
                        tenant_id,
                        str(billing["customer_id"]),
                        str(billing["container_id"]),
                        tags_for_cbm,
                    )
                    required_payment = selected_cbm / total_cbm * total_due if total_cbm > Decimal("0") else total_due
                if amount_paid < required_payment - _TOLERANCE:
                    raise BusinessRuleViolationError(
                        f"Insufficient payment for requested cartons. "
                        f"Required: {required_payment:.2f} NGN, Paid: {amount_paid:.2f} NGN",
                        rule_id="PAYMENT_REQUIRED",
                    )
        elif payment_status == "unpaid" and not req.release_with_outstanding:
            raise BusinessRuleViolationError(
                "Payment is required before generating a release note",
                rule_id="PAYMENT_REQUIRED",
            )
        # released_with_outstanding, waived — pass through

        seq = repo.get_next_release_note_seq(tenant_id)
        reference_number = f"{tenant_short}-RN-{date.today():%Y%m%d}-{seq:04d}"

        if is_count_based:
            total_cartons = count_released
            packages_balance = max(0, total_cartons_for_customer - (already_released_count + total_cartons))
            is_partial = total_cartons < total_cartons_for_customer
        else:
            total_cartons = selected_tag_count
            packages_balance = max(0, total_cartons_for_customer - (already_released_count + total_cartons))
            is_partial = total_cartons < total_cartons_for_customer

        note = repo.create_release_note(
            tenant_id,
            {
                "tenant_id": tenant_id,
                "billing_id": req.billing_id,
                "customer_id": str(billing["customer_id"]),
                "container_id": str(billing["container_id"]),
                "reference_number": reference_number,
                "carton_tags": carton_tags,
                "total_cartons": total_cartons,
                "is_partial": is_partial,
                "status": "active",
                "issued_by": actor_id,
                "notes": getattr(req, "approval_notes", None),
                "valid_until": release_note_valid_until(tenant_id, date.today()),
                "warehouse_id": warehouse_id,
                "payment_record_id": None,  # ON CREDIT until a payment is confirmed and linked
                "is_on_credit": is_on_credit,
                "credit_granted_by": credit_granted_by,
                "credit_granted_by_name": credit_granted_by_name,
                "packages_released": packages_released,
                "package_unit": req.package_unit if is_count_based else None,
                "packages_balance": packages_balance,
                "physical_document_number": getattr(req, "physical_document_number", None),
                "packing_list_invoice_numbers": list(getattr(req, "packing_list_invoice_numbers", None) or []),
            },
        )
        if note is None:
            raise RuntimeError("create_release_note returned None unexpectedly")

        # Carryover ledger — written AFTER the release note inside the same transaction
        # so release_note_id can be linked; guarded so a second credit note on the same
        # invoice does not duplicate customer debt.
        if req.release_with_outstanding:
            balance = Decimal(str(billing["balance_ngn"]))
            repo.mark_billing_released_with_outstanding(tenant_id, req.billing_id)
            if balance > Decimal("0") and not repo.has_active_carryover_for_billing(tenant_id, req.billing_id):
                repo.create_carryover_entry(
                    tenant_id,
                    {
                        "tenant_id": tenant_id,
                        "customer_id": str(billing["customer_id"]),
                        "source_billing_id": req.billing_id,
                        "carryover_amount_ngn": balance,
                        "notes": req.approval_notes,
                        "created_by": actor_id,
                        "due_date": getattr(req, "due_date", None),
                        "granted_by": actor_id,
                        "release_note_id": str(note["id"]),
                    },
                )
                note["debt_due_date"] = getattr(req, "due_date", None)

    note["customer_name"] = billing.get("customer_name")
    note["container_number"] = billing.get("container_number")
    if warehouse_row:
        note["warehouse_name"] = warehouse_row.get("name")
        note["warehouse_address"] = warehouse_row.get("address")
        note["warehouse_phone"] = warehouse_row.get("phone")

    sent_pickup = _issue_pickup_code(tenant_id, note, request_id)
    storage = _storage_view(tenant_id, note)
    if not sent_pickup and not pickup_code.is_configured():
        terms = _note_storage_terms(tenant_id, note)
        _notify_customer(
            tenant_id,
            str(billing["customer_id"]),
            "release_note_generated",
            request_id,
            {
                "reference_number": reference_number,
                "carton_count": str(total_cartons),
                **(terms.message_vars() if terms else {}),
            },
            bell_title="Release note ready",
            bell_body=f"Release note {reference_number} is ready for collection ({total_cartons} cartons).",
            entity_type="release_note",
            entity_id=str(note["id"]),
        )

    from shared.webhook import fire_tenant_webhook

    fire_tenant_webhook(
        tenant_id=tenant_id,
        event_type="release_note.generated",
        payload={
            "release_note_id": str(note["id"]),
            "reference_number": reference_number,
            "billing_id": req.billing_id,
            "customer_id": str(billing["customer_id"]),
            "container_id": str(billing["container_id"]),
            "total_cartons": total_cartons,
            "is_on_credit": is_on_credit,
            "status": "active",
        },
        request_id=request_id,
    )

    publish_event(
        source="logistics.payment_release",
        detail_type="ReleaseNoteGenerated",
        tenant_id=tenant_id,
        payload={
            "release_note_id": str(note["id"]),
            "reference_number": reference_number,
            "billing_id": req.billing_id,
            "customer_id": str(billing["customer_id"]),
            "is_partial": is_partial,
        },
        request_id=request_id,
    )

    log_audit(
        tenant_id=tenant_id,
        entity_type="release_note",
        entity_id=str(note["id"]),
        action="CREATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        after_state={"reference_number": reference_number, "billing_id": req.billing_id, "is_partial": is_partial},
        ip_address=ip_address,
    )

    return _fmt_release_note(note, billing, total_cartons_for_customer, storage=storage)


# ---------------------------------------------------------------------------
# Free storage and unpaid storage at pickup (journey audit CU-14, JD-4)
# ---------------------------------------------------------------------------

# Invoices whose balance staff already agreed to let go with the goods (a credit release), or that owe nothing: unpaid
# storage on them does not stop a pickup.
_STORAGE_CHECK_EXEMPT_STATUSES = frozenset({"released_with_outstanding", "waived", "cancelled"})


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def _note_storage_terms(tenant_id: str, note: dict[str, Any]) -> StorageTerms | None:
    """The tenant's storage terms for a release note's chain, or None when the tenant charges no storage."""
    started_on = _as_date(repo.get_storage_started_at(tenant_id, str(note["id"])) or note.get("created_at"))
    return storage_terms(tenant_id, started_on) if started_on else None


def _unpaid_storage(tenant_id: str, note: dict[str, Any]) -> tuple[Decimal, str | None]:
    """The unpaid storage on a release note's invoice and the invoice's status, read fresh."""
    position = repo.get_billing_storage_position(tenant_id, str(note["billing_id"]))
    if not position:
        return Decimal("0"), None
    return unpaid_storage_ngn(position.get("storage_fees_ngn"), position.get("balance_ngn")), position.get("status")


def _storage_blocks_pickup(billing_status: str | None, unpaid: Decimal, allowed_ngn: Any) -> bool:
    """Whether unpaid storage stops a pickup: it does unless staff allowed at least that much to go unpaid (JD-4)."""
    if unpaid <= 0 or billing_status in _STORAGE_CHECK_EXEMPT_STATUSES:
        return False
    return allowed_ngn is None or Decimal(str(allowed_ngn)) < unpaid


def _fmt_storage_override(note: dict[str, Any]) -> dict[str, Any] | None:
    amount = note.get("storage_override_amount_ngn")
    if amount is None:
        return None
    at = note.get("storage_override_at")
    return {
        "amount_ngn": f"{Decimal(str(amount)):.2f}",
        "by_name": note.get("storage_override_by_name"),
        "reason": note.get("storage_override_reason"),
        "at": at.isoformat() if isinstance(at, (datetime, date)) else (str(at) if at else None),
    }


def _storage_view(tenant_id: str, note: dict[str, Any]) -> dict[str, Any]:
    """A release note's free-storage terms, unpaid storage and any staff allowance, for its response."""
    terms = _note_storage_terms(tenant_id, note)
    unpaid, billing_status = _unpaid_storage(tenant_id, note)
    blocked = note.get("status") == "active" and _storage_blocks_pickup(
        billing_status, unpaid, note.get("storage_override_amount_ngn")
    )
    return {
        **(terms.as_response() if terms else NO_STORAGE_RESPONSE),
        "unpaid_storage_ngn": f"{unpaid:.2f}",
        "storage_override": _fmt_storage_override(note),
        "pickup_blocked_by_storage": blocked,
    }


def allow_pickup_with_unpaid_storage(
    tenant_id: str,
    note_id: str,
    reason: str,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Let a release note's goods go although storage fees on its invoice are unpaid (journey audit JD-4).

    Nigeria office staff or a tenant admin give a reason. The allowance covers the storage unpaid now: a fee that
    accrues afterwards stops the pickup again until it is paid or allowed anew. Audited.

    Raises:
        ResourceNotFoundError: No such release note in this tenant.
        BusinessRuleViolationError: ``RELEASE_NOTE_NOT_ACTIVE`` or ``NO_UNPAID_STORAGE``.
    """
    note = repo.get_release_note_by_id(tenant_id, note_id)
    if not note:
        raise ResourceNotFoundError("release_note", note_id)
    not_active = BusinessRuleViolationError(
        "Only an active release note's pickup can be allowed.",
        rule_id="RELEASE_NOTE_NOT_ACTIVE",
    )
    if note["status"] != "active":
        raise not_active
    unpaid, billing_status = _unpaid_storage(tenant_id, note)
    if not _storage_blocks_pickup(billing_status, unpaid, None):
        raise BusinessRuleViolationError(
            "No storage fees are unpaid on this invoice, so the pickup needs no allowance.",
            rule_id="NO_UNPAID_STORAGE",
        )

    actor_name = repo.get_tenant_user_name(tenant_id, actor_id)
    row = repo.set_storage_override(
        tenant_id,
        note_id,
        amount_ngn=unpaid,
        # The column references tenant_user: an actor without a row there (none today) is kept by name only.
        actor_id=actor_id if actor_name else None,
        actor_name=actor_name,
        reason=reason,
    )
    if row is None:
        raise not_active

    previous = note.get("storage_override_amount_ngn")
    log_audit(
        tenant_id=tenant_id,
        entity_type="release_note",
        entity_id=note_id,
        action="allow_unpaid_storage_pickup",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"storage_override_amount_ngn": f"{Decimal(str(previous)):.2f}" if previous is not None else None},
        after_state={"storage_override_amount_ngn": f"{unpaid:.2f}", "billing_id": str(note["billing_id"]), "reason": reason},
        ip_address=ip_address,
    )
    return get_release_note(tenant_id, note_id, ctx)


# ---------------------------------------------------------------------------
# Pickup code (audit UX-09)
# ---------------------------------------------------------------------------


def _issue_pickup_code(
    tenant_id: str,
    note: dict[str, Any],
    request_id: str = "",
    *,
    restore_previous_on_failure: bool = False,
) -> list[str]:
    """Give a release note a pickup code and send it to its customer; return the channels it went out on.

    Best effort: the release note exists and is valid whatever happens here, so this never raises. If it cannot issue a
    code on initial generation the note is left without one; on explicit reissue (`restore_previous_on_failure=True`),
    the previously valid hash is restored rather than stripping pickup-code protection.
    """
    note_id = str(note["id"])
    previous_hash = note.get("pickup_code_hash")
    if not pickup_code.is_configured():
        return []
    try:
        contact = repo.get_customer_contact(tenant_id, str(note["customer_id"]))
        addresses = (("sms", (contact or {}).get("phone")), ("email", (contact or {}).get("email")))
        if not contact or not any(address for _, address in addresses):
            logger.warning("No phone or email to send a pickup code to for release note %s: it has no code", note_id)
            return []

        code = pickup_code.new_code()
        code_hash = pickup_code.hash_code(note_id, code)
        if repo.set_pickup_code(tenant_id, note_id, code_hash) is None:
            return []

        # The free-storage end and daily rate go with the code (journey audit CU-14).
        terms = _note_storage_terms(tenant_id, note)
        template_vars = {
            "reference_number": note.get("reference_number", ""),
            "pickup_code": code,
            **(terms.message_vars() if terms else {}),
        }
        sent: list[str] = []
        for channel, address in addresses:
            if not address:
                continue
            try:
                if enqueue_notification(
                    tenant_id=tenant_id,
                    channel=channel,
                    recipient=str(address),
                    template_id="pickup_code_issued",
                    template_vars=template_vars,
                    locale=str(contact.get("locale") or "en"),
                    request_id=request_id,
                    customer_id=str(note["customer_id"]),
                ):
                    sent.append(channel)
            except Exception:
                logger.warning("Could not enqueue a pickup code %s for release note %s", channel, note_id, exc_info=True)

        if not sent:
            fallback_hash = previous_hash if restore_previous_on_failure else None
            repo.set_pickup_code(tenant_id, note_id, fallback_hash)
            logger.warning(
                "A pickup code for release note %s could not be sent on any channel (restored_previous=%s)",
                note_id,
                restore_previous_on_failure,
            )
            return []
        note["pickup_code_hash"] = code_hash
        note["pickup_code_failed_attempts"] = 0
        return sent
    except Exception:
        logger.warning("Could not issue a pickup code for release note %s", note_id, exc_info=True)
        return []


def reissue_pickup_code(
    tenant_id: str,
    note_id: str,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Issue a fresh pickup code for an active, unexpired release note and send it to the customer (staff action)."""
    if not pickup_code.is_configured():
        raise BusinessRuleViolationError("Pickup codes are not set up for this system", rule_id="PICKUP_CODES_NOT_CONFIGURED")
    note = repo.get_release_note_by_id(tenant_id, note_id)
    if not note:
        raise ResourceNotFoundError("release_note", note_id)
    if note["status"] != "active":
        raise BusinessRuleViolationError(
            f"A pickup code can only be issued for an active release note: this one is '{note['status']}'",
            rule_id="RELEASE_NOTE_NOT_ACTIVE",
        )
    if _is_note_expired(note):
        raise BusinessRuleViolationError(
            "This release note has expired — reissue the release note instead of its pickup code.",
            rule_id="RELEASE_NOTE_EXPIRED",
        )

    channels = _issue_pickup_code(tenant_id, note, request_id, restore_previous_on_failure=True)
    if not channels:
        raise BusinessRuleViolationError(
            "The new pickup code could not be sent: the customer has no phone or email on file, "
            "or those channels are switched off",
            rule_id="PICKUP_CODE_NOT_DELIVERABLE",
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="release_note",
        entity_id=note_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        after_state={"pickup_code_reissued": True, "sent_via": channels},
        ip_address=ip_address,
    )
    return {"release_note_id": note_id, "sent_via": channels}


def _verify_pickup_code(tenant_id: str, note: dict[str, Any], entered: str | None, actor_id: str, ctx: Any) -> None:
    """Check the code the collector gave, or refuse the pickup. Called only for a note that carries a code.

    A wrong code is counted; after `MAX_FAILED_ATTEMPTS` the note takes no more codes until staff reissue one, so a
    six digit code cannot be guessed at the counter. Nothing here ever includes the code, right or wrong.
    """
    note_id = str(note["id"])
    if not pickup_code.is_configured():
        # The note has a code but this system cannot check it. Letting the pickup through would defeat the point.
        raise ServiceUnavailableError("Pickup codes cannot be checked right now. Try again shortly.")

    failed = int(note.get("pickup_code_failed_attempts") or 0)
    if failed >= pickup_code.MAX_FAILED_ATTEMPTS:
        raise BusinessRuleViolationError(
            "This release note is locked after too many wrong pickup codes. Ask the shipping company to issue a new code.",
            rule_id="PICKUP_CODE_LOCKED",
        )
    if not pickup_code.normalise(entered):
        raise BusinessRuleViolationError(
            "Ask the collector for the pickup code that was sent to the customer.", rule_id="PICKUP_CODE_REQUIRED"
        )

    if pickup_code.matches(note_id, entered, str(note["pickup_code_hash"])):
        if failed:
            repo.reset_pickup_code_attempts(tenant_id, note_id)
        return

    total = repo.record_failed_pickup_code(tenant_id, note_id) or failed + 1
    log_audit(
        tenant_id=tenant_id,
        entity_type="release_note",
        entity_id=note_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        after_state={"pickup_code_failed_attempts": total},
    )
    if total >= pickup_code.MAX_FAILED_ATTEMPTS:
        logger.warning("Release note %s locked after %d wrong pickup codes", note_id, total)
        for role in ("nigeria_office_staff", "tenant_admin"):
            notify_staff(
                tenant_id=tenant_id,
                event_type="pickup_code_locked",
                entity_type="release_note",
                entity_id=note_id,
                title="Pickup code locked",
                body=f"Release note {note.get('reference_number', '')} is locked after wrong pickup codes. Issue a new code.",
                target_role=role,
            )
        raise BusinessRuleViolationError(
            "That pickup code is not right, and this release note is now locked. Ask the shipping company to issue a new code.",
            rule_id="PICKUP_CODE_LOCKED",
        )
    remaining = pickup_code.MAX_FAILED_ATTEMPTS - total
    tries = "try" if remaining == 1 else "tries"
    raise BusinessRuleViolationError(
        f"That pickup code is not right. {remaining} {tries} left before this release note is locked.",
        rule_id="PICKUP_CODE_INVALID",
    )


# ---------------------------------------------------------------------------
# Release note list
# ---------------------------------------------------------------------------


def list_release_notes(
    tenant_id: str,
    filters: dict[str, Any],
    limit: int,
    cursor: dict[str, Any] | None,
    ctx: Any,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Return a paginated list of release notes with optional filters.

    Customers are restricted to their own records.
    """
    if _is_customer_only(ctx):
        customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
        if customer:
            filters = {**filters, "customer_id": str(customer["id"])}
        else:
            return [], None, False

    rows, next_cursor, has_more = repo.list_release_notes(tenant_id, filters, limit, cursor)
    # Same wire shape as the detail response (raw rows leaked carton_count /
    # authorized_at / is_partial_release mismatches before — P2 audit fix).
    page = [_fmt_release_note(row, row, int(row.get("billing_total_cartons") or 0)) for row in rows]
    return page, next_cursor, has_more


def get_release_note_stats(tenant_id: str) -> dict[str, int]:
    """Per-status counts for the release-notes stats row (§9.1, P2-3)."""
    return repo.get_release_note_stats(tenant_id)


# ---------------------------------------------------------------------------
# Warehouses (branch/office letterheads — migration 041)
# ---------------------------------------------------------------------------


def list_warehouses(tenant_id: str) -> list[dict[str, Any]]:
    return [dict(w) for w in repo.list_warehouses(tenant_id)]


def create_warehouse(tenant_id: str, req: Any, actor_id: str, actor_role: str) -> dict[str, Any]:
    from services.metering.service import check_warehouse_limit

    check_warehouse_limit(tenant_id)

    # A tenant's very first warehouse must become the default — otherwise
    # get_default_warehouse() keeps returning None (nothing else ever sets
    # is_default), and every release note this tenant generates silently
    # resolves no warehouse at all, exactly the gap found live when this
    # tenant's own warehouse list came back empty.
    is_first_warehouse = len(repo.list_warehouses(tenant_id)) == 0

    # Reject a name already taken by an ACTIVE warehouse up front, so the caller
    # gets "that name is in use" instead of a raw unique-index violation
    # surfacing as a 500. Only active rows collide (migration 056 scoped the
    # index), so reusing a retired warehouse's name is deliberately allowed.
    from shared.exceptions import DuplicateResourceError

    clash = repo.find_warehouse_by_name(tenant_id, req.name, active_only=True)
    if clash:
        raise DuplicateResourceError("warehouse", req.name)

    # The first warehouse must become the default — nothing else ever sets
    # is_default, so without this get_default_warehouse() stays None and every
    # release note silently resolves no warehouse. Beyond the first, the caller
    # can ask for it explicitly: creating a warehouse and *then* hunting for a
    # "Set default" action was the only route before, which is not discoverable.
    # `is True` rather than a truthiness test: only an explicit boolean promotes.
    # Anything else (a missing attribute, a stub, a stray string) must not
    # silently reassign a tenant's default warehouse as a side effect of create.
    wants_default = is_first_warehouse or getattr(req, "is_default", False) is True

    row = repo.create_warehouse(
        tenant_id,
        {
            "tenant_id": tenant_id,
            "name": req.name,
            "address": req.address,
            "city": req.city,
            "state": req.state,
            "country": req.country,
            "phone": req.phone,
            # Created unflagged when promoting, then promoted below in one
            # transaction: setting is_default here while another row still holds
            # it would violate idx_warehouse_one_default mid-INSERT.
            "is_default": is_first_warehouse,
            "created_by": actor_id,
        },
    )
    if row is None:
        raise RuntimeError("create_warehouse returned None unexpectedly")

    # Promote only when the caller asked for a default that the INSERT did not
    # already set. The first warehouse was inserted with is_default = TRUE
    # directly, so re-promoting it would be a redundant transaction.
    if wants_default and not is_first_warehouse:
        promoted = repo.set_default_warehouse(tenant_id, str(row["id"]))
        if promoted is not None:
            row = promoted

    log_audit(
        tenant_id=tenant_id,
        entity_type="warehouse",
        entity_id=str(row["id"]),
        action="CREATE",
        actor_id=actor_id,
        actor_role=actor_role,
        after_state={"name": req.name, "is_default": bool(row.get("is_default"))},
    )
    return dict(row)


def set_default_warehouse(tenant_id: str, warehouse_id: str, actor_id: str, actor_role: str) -> dict[str, Any]:
    warehouse = repo.get_warehouse_by_id(tenant_id, warehouse_id)
    if not warehouse:
        from shared.exceptions import ResourceNotFoundError

        raise ResourceNotFoundError("warehouse", warehouse_id)
    if not warehouse.get("is_active", True):
        raise BusinessRuleViolationError(
            "An inactive warehouse cannot be set as the default warehouse — reactivate it first.",
            rule_id="WAREHOUSE_INACTIVE",
        )

    updated = repo.set_default_warehouse(tenant_id, warehouse_id)
    if updated is None:
        raise RuntimeError("set_default_warehouse returned None unexpectedly")

    log_audit(
        tenant_id=tenant_id,
        entity_type="warehouse",
        entity_id=warehouse_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role=actor_role,
        after_state={"is_default": True},
    )
    return dict(updated)


def update_warehouse(tenant_id: str, warehouse_id: str, req: Any, actor_id: str, actor_role: str) -> dict[str, Any]:
    from shared.exceptions import ResourceNotFoundError

    existing = repo.get_warehouse_by_id(tenant_id, warehouse_id)
    if not existing:
        raise ResourceNotFoundError("warehouse", warehouse_id)

    # Only the fields the caller actually sent (exclude_unset) are patched, so a
    # PATCH that omits a field leaves it untouched rather than nulling it.
    updates = req.model_dump(exclude_unset=True) if hasattr(req, "model_dump") else dict(req)

    # Deactivating must not be reachable here: the default-warehouse and
    # last-active guards live on the delete/deactivate path, and a bare PATCH
    # would walk straight past them and leave a tenant with no usable warehouse.
    # Reactivating (is_active = True) is fine and stays allowed.
    if updates.get("is_active") is False:
        from shared.exceptions import BusinessRuleViolationError

        raise BusinessRuleViolationError(
            "Use DELETE /v1/warehouses/{id} to remove a warehouse — it checks that "
            "this is not the default or the last active warehouse.",
            rule_id="WAREHOUSE_DEACTIVATE_VIA_DELETE",
        )

    # Renaming onto a name another ACTIVE warehouse holds would hit the partial
    # unique index as a 500; reject it as a 409 the caller can act on. Comparing
    # against a different id lets a no-op rename of the row itself through.
    new_name = updates.get("name")
    if new_name:
        clash = repo.find_warehouse_by_name(tenant_id, new_name, active_only=True)
        if clash and str(clash["id"]) != str(warehouse_id):
            from shared.exceptions import DuplicateResourceError

            raise DuplicateResourceError("warehouse", new_name)

    row = repo.update_warehouse(tenant_id, warehouse_id, updates)
    if row is None:
        raise RuntimeError("update_warehouse returned None unexpectedly")

    log_audit(
        tenant_id=tenant_id,
        entity_type="warehouse",
        entity_id=warehouse_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role=actor_role,
        after_state=updates,
    )
    return dict(row)


def _assert_warehouse_removable(tenant_id: str, existing: dict[str, Any], warehouse_id: str) -> None:
    """Guards shared by delete and deactivate.

    The default warehouse can't be removed (reassign the default first) and the
    last active one can't be removed — release-note generation must always
    resolve a warehouse, so a tenant left with none is a broken tenant.
    """
    from shared.exceptions import BusinessRuleViolationError

    if existing.get("is_default"):
        raise BusinessRuleViolationError(
            "The default warehouse cannot be removed — set another warehouse as default first.",
            rule_id="WAREHOUSE_DEFAULT_IMMUTABLE",
        )
    if existing.get("is_active") and repo.count_active_warehouses(tenant_id) <= 1:
        raise BusinessRuleViolationError(
            "At least one active warehouse is required.",
            rule_id="WAREHOUSE_LAST_ACTIVE",
        )


def delete_warehouse(tenant_id: str, warehouse_id: str, actor_id: str, actor_role: str) -> dict[str, Any]:
    """Permanently delete a warehouse when nothing references it.

    Removing a warehouse used to only flip `is_active`, which produced two
    surprises reported from live use: the warehouse appeared gone but still
    reserved its name, so it could not be recreated; and there was no way to
    actually get rid of a mistyped entry.

    A warehouse is therefore really deleted — *unless* a handover document points
    at it. `release_note` / `pickup_record` / `payment_record` are the record of
    whose goods were released from where; `packing_list` records where cargo is
    bound. Those must not lose their warehouse, so when any of them reference it
    the delete is refused with the counts, and deactivating is offered instead.
    The FKs would refuse regardless, but a foreign-key error is not an answer an
    operator can act on.
    """
    from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError

    existing = repo.get_warehouse_by_id(tenant_id, warehouse_id)
    if not existing:
        raise ResourceNotFoundError("warehouse", warehouse_id)
    _assert_warehouse_removable(tenant_id, existing, warehouse_id)

    references = repo.count_warehouse_references(tenant_id, warehouse_id)
    if references:
        detail = ", ".join(f"{count} {label}{'s' if count != 1 else ''}" for label, count in sorted(references.items()))
        raise BusinessRuleViolationError(
            f"This warehouse is referenced by {detail}, so deleting it would leave those "
            "records without a warehouse. Deactivate it instead — it will stop appearing "
            "in pickers while those records keep their history.",
            rule_id="WAREHOUSE_IN_USE",
        )

    row = repo.delete_warehouse(tenant_id, warehouse_id)
    if row is None:
        # Deleted between the read above and here; the caller's intent is already
        # satisfied, so report the row it asked about rather than failing.
        return dict(existing)

    # Audited before returning: a hard delete is unrecoverable, so the trail is
    # the only remaining record that this warehouse ever existed. before_state
    # carries enough to recreate it by hand.
    log_audit(
        tenant_id=tenant_id,
        entity_type="warehouse",
        entity_id=warehouse_id,
        action="DELETE",
        actor_id=actor_id,
        actor_role=actor_role,
        before_state={
            "name": existing.get("name"),
            "address": existing.get("address"),
            "city": existing.get("city"),
            "state": existing.get("state"),
            "phone": existing.get("phone"),
        },
    )
    return dict(row)


def deactivate_warehouse(tenant_id: str, warehouse_id: str, actor_id: str, actor_role: str) -> dict[str, Any]:
    """Retire a warehouse without deleting it (`is_active = FALSE`).

    The path for a warehouse that handover documents reference: it stops
    appearing in pickers, those records keep their history, and — since migration
    056 scoped name uniqueness to active rows — its name becomes reusable.
    """
    from shared.exceptions import ResourceNotFoundError

    existing = repo.get_warehouse_by_id(tenant_id, warehouse_id)
    if not existing:
        raise ResourceNotFoundError("warehouse", warehouse_id)
    _assert_warehouse_removable(tenant_id, existing, warehouse_id)

    row = repo.update_warehouse(tenant_id, warehouse_id, {"is_active": False})
    if row is None:
        raise RuntimeError("deactivate_warehouse returned None unexpectedly")

    log_audit(
        tenant_id=tenant_id,
        entity_type="warehouse",
        entity_id=warehouse_id,
        action="UPDATE",
        actor_id=actor_id,
        actor_role=actor_role,
        after_state={"is_active": False},
    )
    return dict(row)


# ---------------------------------------------------------------------------
# Release note read
# ---------------------------------------------------------------------------


def get_release_note(tenant_id: str, note_id: str, ctx: Any) -> dict[str, Any]:
    note = repo.get_release_note_by_id(tenant_id, note_id)
    if not note:
        raise ResourceNotFoundError("release_note", note_id)

    if _is_customer_only(ctx):
        customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
        if not customer or str(customer["id"]) != str(note["customer_id"]):
            # 404, not 403: a 403 would confirm to a customer that another customer's note id exists.
            raise ResourceNotFoundError("release_note", note_id)

    total_cartons_for_customer = int(note.get("billing_total_cartons") or 0)
    formatted = _fmt_release_note(note, note, total_cartons_for_customer, storage=_storage_view(tenant_id, note))
    if _is_customer_only(ctx):
        # Who allowed unpaid storage, and why, is the office's own record.
        formatted["storage_override"] = None
    pickup_rows = repo.list_pickup_records_for_release_note(tenant_id, note_id)
    formatted["pickup_records"] = [
        {
            "id": str(p["id"]),
            "collected_by_name": p.get("collected_by_name"),
            "collected_by_phone": p.get("collected_by_phone"),
            "is_delegate": bool(p.get("is_delegate", False)),
            "delegate_name": p.get("delegate_name"),
            "delegate_phone": p.get("delegate_phone"),
            "id_type": p.get("id_type"),
            "cartons_count": int(p.get("cartons_count") or 0),
            "carton_tags": list(p.get("carton_tags") or []),
            "pickup_date": str(p["pickup_date"]) if p.get("pickup_date") else None,
            "picked_up_at": str(p["created_at"]) if p.get("created_at") else None,
            "attendant_name": p.get("attendant_name"),
            "customer_service_officer_name": p.get("customer_service_officer_name"),
            "accounting_officer_name": p.get("accounting_officer_name"),
            "notes": p.get("notes"),
        }
        for p in pickup_rows
    ]
    return formatted


# ---------------------------------------------------------------------------
# Release note split
# ---------------------------------------------------------------------------


def split_release_note(
    tenant_id: str,
    note_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Create a child release note for un-collected carton tags and shrink the parent atomically.

    Guards:
    - Parent must be active and unexpired.
    - Requested tags must be a subset of the parent's carton_tags.
    - Tags must not have already been picked up.
    """
    note = repo.get_release_note_by_id(tenant_id, note_id)
    if not note:
        raise ResourceNotFoundError("release_note", note_id)

    if note["status"] != "active":
        raise BusinessRuleViolationError(
            f"Release note status is '{note['status']}' — only active notes can be split",
            rule_id="RELEASE_NOTE_NOT_ACTIVE",
        )
    if _is_note_expired(note):
        raise BusinessRuleViolationError(
            "This release note has expired — reissue it before splitting.",
            rule_id="RELEASE_NOTE_EXPIRED",
        )

    requested_tags: list[str] = list(dict.fromkeys(req.carton_tags))
    requested_set = set(requested_tags)
    billing = repo.get_billing_by_id(tenant_id, str(note.get("billing_id", "")))
    tenant_short = repo.get_tenant_short(tenant_id)

    with tenant_transaction(tenant_id):
        locked = repo.lock_release_note(tenant_id, note_id)
        if locked is not None:
            if locked["status"] != "active":
                raise BusinessRuleViolationError(
                    f"Release note status is '{locked['status']}' — only active notes can be split",
                    rule_id="RELEASE_NOTE_NOT_ACTIVE",
                )
            note = {**note, **locked}

        parent_tag_list: list[str] = list(note.get("carton_tags") or [])
        parent_tags: set[str] = set(parent_tag_list)

        invalid = requested_set - parent_tags
        if invalid:
            raise BusinessRuleViolationError(
                f"Tags not in parent release note: {', '.join(sorted(invalid))}",
                rule_id="INVALID_CARTON_TAGS",
            )

        already_picked = set(repo.get_picked_carton_tags(tenant_id, note_id))
        already_requested = requested_set & already_picked
        if already_requested:
            raise BusinessRuleViolationError(
                f"Tags already picked up: {', '.join(sorted(already_requested))}",
                rule_id="TAGS_ALREADY_PICKED",
            )

        seq = repo.get_next_release_note_seq(tenant_id)
        reference_number = f"{tenant_short}-RN-{date.today():%Y%m%d}-{seq:04d}"

        child_note = repo.create_split_release_note(
            tenant_id,
            {
                "tenant_id": tenant_id,
                "billing_id": str(note.get("billing_id")),
                "customer_id": str(note.get("customer_id")),
                "container_id": str(note.get("container_id")),
                "reference_number": reference_number,
                "carton_tags": requested_tags,
                "total_cartons": len(requested_tags),
                "is_partial": len(requested_tags) < len(parent_tags),
                "parent_release_note_id": note_id,
                "status": "active",
                "issued_by": actor_id,
                "notes": req.notes,
                "valid_until": release_note_valid_until(tenant_id, date.today()),
                "warehouse_id": note.get("warehouse_id"),
                "packing_list_invoice_numbers": list(note.get("packing_list_invoice_numbers") or []),
                "is_on_credit": bool(note.get("is_on_credit", False)),
                "credit_granted_by": note.get("credit_granted_by"),
                "credit_granted_by_name": note.get("credit_granted_by_name"),
            },
        )
        if child_note is None:
            raise RuntimeError("create_split_release_note returned None unexpectedly")

        remaining_tags = [t for t in parent_tag_list if t not in requested_set]
        remaining_unpicked = set(remaining_tags) - already_picked
        new_parent_status = "picked_up" if not remaining_unpicked else "active"
        repo.update_parent_release_note_after_split(
            tenant_id,
            note_id,
            remaining_tags,
            len(remaining_tags),
            new_parent_status,
        )

    _issue_pickup_code(tenant_id, child_note, request_id)

    publish_event(
        source="logistics.payment_release",
        detail_type="ReleaseNoteSplit",
        tenant_id=tenant_id,
        payload={
            "child_release_note_id": str(child_note["id"]),
            "parent_release_note_id": note_id,
            "carton_tags": requested_tags,
        },
        request_id=request_id,
    )

    log_audit(
        tenant_id=tenant_id,
        entity_type="release_note",
        entity_id=str(child_note["id"]),
        action="CREATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        after_state={"parent_release_note_id": note_id, "carton_tags": requested_tags},
        ip_address=ip_address,
    )

    total_cartons_for_customer = int((billing or {}).get("total_cartons") or 0)
    return _fmt_release_note(
        child_note, billing or note, total_cartons_for_customer, storage=_storage_view(tenant_id, child_note)
    )


# ---------------------------------------------------------------------------
# Release note reissue
# ---------------------------------------------------------------------------


def reissue_release_note(
    tenant_id: str,
    note_id: str,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Re-issue an expired release note with a fresh 14-day validity window.

    Guards:
    - Original note must be 'expired' and not already reissued to an active/picked-up child.
    - Linked billing must not be cancelled and must still be eligible for release.
    - Only un-collected cartons/tags are carried onto the reissued note.
    """
    note = repo.get_release_note_by_id(tenant_id, note_id)
    if not note:
        raise ResourceNotFoundError("release_note", note_id)

    if note["status"] != "expired":
        raise BusinessRuleViolationError(
            f"Only expired release notes can be re-issued — current status is '{note['status']}'",
            rule_id="RELEASE_NOTE_NOT_EXPIRED",
        )

    billing_id = str(note.get("billing_id", ""))
    billing = repo.get_billing_by_id(tenant_id, billing_id)
    tenant_short = repo.get_tenant_short(tenant_id)

    with tenant_transaction(tenant_id):
        locked = repo.lock_release_note(tenant_id, note_id)
        if locked is not None:
            if locked["status"] != "expired":
                raise BusinessRuleViolationError(
                    f"Only expired release notes can be re-issued — current status is '{locked['status']}'",
                    rule_id="RELEASE_NOTE_NOT_EXPIRED",
                )
            note = {**note, **locked}

        locked_billing = repo.lock_billing(tenant_id, billing_id) if billing_id else None
        if locked_billing is not None:
            billing = {**(billing or {}), **locked_billing}

        if billing is not None:
            b_status = billing.get("status")
            if b_status == "cancelled":
                raise BusinessRuleViolationError(
                    "Cannot re-issue a release note for a cancelled invoice.",
                    rule_id="BILLING_CANCELLED",
                )
            b_balance = Decimal(str(billing.get("balance_ngn") or "0"))
            if (
                b_balance > _TOLERANCE
                and not bool(note.get("is_on_credit"))
                and b_status not in {"paid", "overpaid", "waived", "released_with_outstanding", "partially_paid"}
            ):
                raise BusinessRuleViolationError(
                    "Invoice has an unpaid balance — settle payment before re-issuing this release note.",
                    rule_id="PAYMENT_REQUIRED",
                )

        if repo.has_reissue_child(tenant_id, note_id):
            raise BusinessRuleViolationError(
                "This expired release note has already been re-issued. Re-issue the newer note instead.",
                rule_id="RELEASE_NOTE_ALREADY_REISSUED",
            )

        orig_tags = list(note.get("carton_tags") or [])
        if orig_tags:
            picked_tags = set(repo.get_picked_carton_tags(tenant_id, note_id))
            reissue_tags = [t for t in orig_tags if t not in picked_tags]
            if not reissue_tags:
                raise BusinessRuleViolationError(
                    "All cartons on this release note have already been picked up.",
                    rule_id="NOTHING_REMAINING_TO_REISSUE",
                )
            reissue_cartons = len(reissue_tags)
            reissue_packages = note.get("packages_released")
        else:
            reissue_tags = []
            already_picked_count = repo.sum_cartons_picked_for_release_note(tenant_id, note_id)
            orig_total = int(note.get("total_cartons") or 0)
            reissue_cartons = max(0, orig_total - already_picked_count)
            if orig_total > 0 and reissue_cartons <= 0:
                raise BusinessRuleViolationError(
                    "All cartons on this release note have already been picked up.",
                    rule_id="NOTHING_REMAINING_TO_REISSUE",
                )
            reissue_packages = reissue_cartons if note.get("packages_released") is not None else None

        seq = repo.get_next_release_note_seq(tenant_id)
        reference_number = f"{tenant_short}-RN-{date.today():%Y%m%d}-{seq:04d}"

        new_note = repo.create_split_release_note(
            tenant_id,
            {
                "tenant_id": tenant_id,
                "billing_id": billing_id,
                "customer_id": str(note.get("customer_id")),
                "container_id": str(note.get("container_id")),
                "reference_number": reference_number,
                "carton_tags": reissue_tags,
                "total_cartons": reissue_cartons,
                "is_partial": bool(note.get("is_partial", False)),
                "parent_release_note_id": note_id,
                "status": "active",
                "issued_by": actor_id,
                "notes": note.get("notes"),
                "valid_until": release_note_valid_until(tenant_id, date.today()),
                "warehouse_id": note.get("warehouse_id"),
                "is_on_credit": bool(note.get("is_on_credit", False)),
                "credit_granted_by": note.get("credit_granted_by"),
                "credit_granted_by_name": note.get("credit_granted_by_name"),
                "packages_released": reissue_packages,
                "package_unit": note.get("package_unit"),
                "packages_balance": note.get("packages_balance"),
                "physical_document_number": note.get("physical_document_number"),
                "packing_list_invoice_numbers": list(note.get("packing_list_invoice_numbers") or []),
            },
        )
        if new_note is None:
            raise RuntimeError("create_split_release_note returned None unexpectedly during reissue")

    _issue_pickup_code(tenant_id, new_note, request_id)

    publish_event(
        source="logistics.payment_release",
        detail_type="ReleaseNoteReissued",
        tenant_id=tenant_id,
        payload={
            "new_release_note_id": str(new_note["id"]),
            "original_release_note_id": note_id,
            "reference_number": reference_number,
        },
        request_id=request_id,
    )

    log_audit(
        tenant_id=tenant_id,
        entity_type="release_note",
        entity_id=str(new_note["id"]),
        action="CREATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        after_state={
            "reference_number": reference_number,
            "parent_release_note_id": note_id,
            "valid_until": str(new_note.get("valid_until")),
        },
        ip_address=ip_address,
    )

    total_cartons_for_customer = int((billing or {}).get("total_cartons") or int(note.get("billing_total_cartons") or 0))
    return _fmt_release_note(new_note, billing or note, total_cartons_for_customer, storage=_storage_view(tenant_id, new_note))


# ---------------------------------------------------------------------------
# Pickup recording
# ---------------------------------------------------------------------------


def record_pickup(
    tenant_id: str,
    note_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Record warehouse pickup for a release note."""
    note = repo.get_release_note_by_id(tenant_id, note_id)
    if not note:
        raise ResourceNotFoundError("release_note", note_id)

    if note["status"] != "active":
        raise IllegalTransitionError(
            entity="release_note",
            current_state=note["status"],
            requested_state="picked_up",
            allowed=["active"],
        )

    if _is_note_expired(note):
        raise BusinessRuleViolationError(
            "This release note has expired and cannot be used for pickup — ask staff to reissue it.",
            rule_id="RELEASE_NOTE_EXPIRED",
        )

    # Unpaid storage stops the goods unless Nigeria staff allowed it (journey audit JD-4). Checked before the pickup
    # code, so a refused pickup does not count against the code.
    unpaid_storage, billing_status = _unpaid_storage(tenant_id, note)
    storage_allowed_ngn = note.get("storage_override_amount_ngn")
    if _storage_blocks_pickup(billing_status, unpaid_storage, storage_allowed_ngn):
        raise BusinessRuleViolationError(
            f"NGN {unpaid_storage:,.2f} of storage fees on this invoice are unpaid. The customer must pay them, or "
            "Nigeria office staff must allow this pickup, before the goods can go.",
            rule_id="STORAGE_FEES_OUTSTANDING",
        )
    storage_released_unpaid = unpaid_storage > 0 and billing_status not in _STORAGE_CHECK_EXEMPT_STATUSES

    if req.is_delegate:
        missing = [
            field
            for field, val in [
                ("delegate_name", req.delegate_name),
                ("delegate_phone", req.delegate_phone),
                ("delegate_id_type", req.delegate_id_type),
                ("delegate_id_number", req.delegate_id_number),
            ]
            if not val
        ]
        if missing:
            raise BusinessRuleViolationError(
                f"Delegate details required: {', '.join(missing)}",
                rule_id="DELEGATE_DETAILS_REQUIRED",
            )

    raw_tags_picked = list(getattr(req, "carton_tags_picked", None) or [])
    carton_tags_picked = list(dict.fromkeys(raw_tags_picked))
    note_tags_initial = list(note.get("carton_tags") or [])
    note_total_initial = int(note.get("total_cartons") or 0)
    # A line item with quantity > 1 carries a single carton_tag (e.g. 1 tag for 10 units),
    # so total_cartons > len(carton_tags). Only require 1:1 tag-to-count matching when
    # every tag on the note represents a single unit.
    has_multi_unit_tags = bool(note_tags_initial) and note_total_initial > len(note_tags_initial)
    if carton_tags_picked and not has_multi_unit_tags and len(carton_tags_picked) != req.cartons_released:
        raise BusinessRuleViolationError(
            f"Number of carton_tags_picked ({len(carton_tags_picked)}) must match cartons_released ({req.cartons_released}).",
            rule_id="CARTON_TAG_COUNT_MISMATCH",
        )

    # Verify pickup code outside the pickup transaction so failed-attempt increments persist.
    code_checked = False
    if note.get("pickup_code_hash"):
        _verify_pickup_code(tenant_id, note, getattr(req, "pickup_code", None), actor_id, ctx)
        code_checked = True

    delegate_id_type_val = None
    if req.delegate_id_type:
        delegate_id_type_val = req.delegate_id_type.value if hasattr(req.delegate_id_type, "value") else str(req.delegate_id_type)

    collected_by_name = req.delegate_name if req.is_delegate else req.collected_by_name

    with tenant_transaction(tenant_id):
        locked = repo.lock_release_note(tenant_id, note_id)
        if locked is not None:
            if locked["status"] != "active":
                raise IllegalTransitionError(
                    entity="release_note",
                    current_state=locked["status"],
                    requested_state="picked_up",
                    allowed=["active"],
                )
            note = {**note, **locked}

        note_tags = set(note.get("carton_tags") or [])
        if carton_tags_picked and note_tags:
            invalid_tags = set(carton_tags_picked) - note_tags
            if invalid_tags:
                raise BusinessRuleViolationError(
                    f"Picked carton tags not on this release note: {', '.join(sorted(invalid_tags))}",
                    rule_id="INVALID_CARTON_TAGS",
                )
            # For single-unit tags (1 tag = 1 carton), forbid picking the same tag twice.
            # For multi-unit tags (e.g. 1 tag representing qty 10), partial pickups reuse
            # the same tag and are bounded below by sum_cartons_picked <= note_total.
            if not has_multi_unit_tags:
                already_picked_tags = set(repo.get_picked_carton_tags(tenant_id, note_id))
                dup_picked = set(carton_tags_picked) & already_picked_tags
                if dup_picked:
                    raise BusinessRuleViolationError(
                        f"Carton tags already picked up: {', '.join(sorted(dup_picked))}",
                        rule_id="TAGS_ALREADY_PICKED",
                    )

        pickup = repo.create_pickup_record(
            tenant_id,
            {
                "tenant_id": tenant_id,
                "release_note_id": note_id,
                "customer_id": str(note["customer_id"]),
                "carton_tags_picked": carton_tags_picked,
                "cartons_count": req.cartons_released,
                "pickup_date": date.today(),
                "collected_by_name": collected_by_name,
                "is_delegate": req.is_delegate,
                "delegate_name": req.delegate_name,
                "delegate_phone": req.delegate_phone,
                "id_type": delegate_id_type_val,
                "id_number": req.delegate_id_number,
                "received_by": actor_id,
                "notes": req.notes,
                "warehouse_id": getattr(req, "warehouse_id", None),
                "customer_service_officer_id": getattr(req, "customer_service_officer_id", None),
                "accounting_officer_id": getattr(req, "accounting_officer_id", None),
                "warehouse_attendant_id": getattr(req, "warehouse_attendant_id", None),
            },
        )

        # Enforce carton conservation atomically — raising here rolls back create_pickup_record.
        total_picked = repo.sum_cartons_picked_for_release_note(tenant_id, note_id)
        note_total = int(note["total_cartons"] or 0)
        if note_total > 0 and total_picked > note_total:
            raise BusinessRuleViolationError(
                f"Cannot pick up {req.cartons_released} cartons: total picked ({total_picked}) "
                f"exceeds release note total ({note_total}).",
                rule_id="PICKUP_EXCEEDS_RELEASE_NOTE",
            )

        if total_picked >= note_total:
            repo.update_release_note_status(tenant_id, note_id, "picked_up")
            note_status = "picked_up"
        else:
            note_status = "active"

        # Update shipment_tracking if all customer cartons released
        customer_total = int(note.get("billing_total_cartons") or 0)
        customer_released = repo.sum_cartons_released_for_customer(tenant_id, str(note["customer_id"]), str(note["container_id"]))
        shipment_status = None
        if customer_total > 0 and customer_released >= customer_total:
            repo.insert_pickup_tracking_events(tenant_id, str(note["customer_id"]), str(note["container_id"]), actor_id)
            repo.update_shipment_tracking_for_customer(
                tenant_id, str(note["customer_id"]), str(note["container_id"]), "picked_up"
            )
            shipment_status = "picked_up"

        # Update container to fully_released iff every customer on the container has collected all billed cartons
        all_done = repo.all_container_customers_fully_released(tenant_id, str(note["container_id"]))
        if all_done is None:
            container_total = repo.sum_total_cartons_from_billing(tenant_id, str(note["container_id"]))
            container_released = repo.sum_cartons_released_for_container(tenant_id, str(note["container_id"]))
            all_done = container_total > 0 and container_released >= container_total
        if all_done:
            repo.update_container_status(tenant_id, str(note["container_id"]), "fully_released")
            try:
                repo.insert_container_event(
                    tenant_id,
                    str(note["container_id"]),
                    "at_warehouse",
                    "fully_released",
                    actor_id,
                    "All customer cargo collected at warehouse",
                )
            except Exception:
                logger.warning("Could not write container_event for auto-release of %s", note["container_id"], exc_info=True)

    remaining = max(0, note_total - total_picked)

    pickup_time = None
    created_at = pickup.get("created_at")
    if created_at and hasattr(created_at, "strftime"):
        pickup_time = created_at.strftime("%H:%M")

    attendant_id = getattr(req, "warehouse_attendant_id", None) or actor_id
    attendant_name = repo.get_tenant_user_name(tenant_id, attendant_id)

    cso_id = getattr(req, "customer_service_officer_id", None)
    accounting_officer_id = getattr(req, "accounting_officer_id", None)
    customer_service_officer_name = repo.get_tenant_user_name(tenant_id, cso_id) if cso_id else None
    accounting_officer_name = repo.get_tenant_user_name(tenant_id, accounting_officer_id) if accounting_officer_id else None

    log_audit(
        tenant_id=tenant_id,
        entity_type="pickup_record",
        entity_id=str(pickup["id"]),
        action="CREATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        after_state={
            "release_note_id": note_id,
            "release_note_status": note_status,
            "cartons_count": req.cartons_released,
            "pickup_code_verified": code_checked,
            # Goods that left with storage unpaid, on a staff allowance (JD-4).
            "unpaid_storage_ngn": f"{unpaid_storage:.2f}" if storage_released_unpaid else None,
            "storage_override_amount_ngn": str(storage_allowed_ngn) if storage_released_unpaid else None,
        },
        ip_address=ip_address,
    )

    return {
        "release_note_id": note_id,
        "release_note_status": note_status,
        "pickup_record_id": str(pickup["id"]),
        "pickup_date": pickup["pickup_date"],
        "pickup_time": pickup_time,
        "attendant_name": attendant_name,
        "customer_service_officer_name": customer_service_officer_name,
        "accounting_officer_name": accounting_officer_name,
        "collected_by_name": pickup.get("collected_by_name"),
        "delegate_phone": pickup.get("delegate_phone"),
        "remaining_cartons": remaining,
        "shipment_status": shipment_status,
    }


# ---------------------------------------------------------------------------
# Internal formatters
# ---------------------------------------------------------------------------


def _first_present(*sources_and_keys: tuple[dict[str, Any], str]) -> Any:
    """First non-None value across a priority list of (dict, key) pairs.

    Needed because `note`/`billing` carry the same figures under different
    key names depending on which call site built them: `get_release_note_by_id`
    aliases them `billing_amount_paid_ngn` etc. (prefixed, to avoid clashing
    with `rn.*`'s own columns), while `get_billing_by_id` (the `billing`
    param on the generate/split/reissue paths) returns them unprefixed.
    """
    for source, key in sources_and_keys:
        val = source.get(key)
        if val is not None:
            return val
    return None


def _fmt_release_note(
    note: dict[str, Any],
    billing: dict[str, Any],
    total_cartons_for_customer: int,
    *,
    storage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A release note's response. ``storage`` (from `_storage_view`) adds its storage fields; the list leaves them out."""
    tags = note.get("carton_tags") or []
    status = note["status"]
    # `or "0"` would be wrong here — Decimal("0.00") is falsy, so a genuinely
    # zero balance would incorrectly fall through to the "missing" default
    # and print as "0" instead of "0.00". Check for None explicitly.
    amount_paid_ngn = _first_present((note, "billing_amount_paid_ngn"), (billing, "amount_paid_ngn"))
    balance_ngn = _first_present((note, "billing_balance_ngn"), (billing, "balance_ngn"))
    total_ngn = _first_present((note, "billing_total_ngn"), (billing, "total_ngn"))
    total_cartons = int(note.get("total_cartons") or 0)
    cartons_picked_up = int(note.get("cartons_picked_up") or 0)
    if status == "picked_up" and cartons_picked_up == 0:
        cartons_picked_up = total_cartons
    cartons_remaining = max(0, total_cartons - cartons_picked_up)
    formatted = {
        "id": str(note["id"]),
        "reference_number": note["reference_number"],
        "customer_name": note.get("customer_name"),
        "container_number": note.get("container_number"),
        "carton_count": total_cartons,
        "cartons_picked_up": cartons_picked_up,
        "cartons_remaining": cartons_remaining,
        "total_cartons_for_customer": total_cartons_for_customer,
        "is_partial_release": bool(note.get("is_partial", False)),
        "carton_tags": list(tags),
        "packages_released": note.get("packages_released"),
        "package_unit": note.get("package_unit"),
        "packages_balance": note.get("packages_balance"),
        "payment_status": note.get("payment_status") or billing.get("status", ""),
        "status": status,
        "authorized_at": note["created_at"],
        # Bug fix (ground-truth audit): this was hardcoded None — now the
        # real address/name from the linked warehouse row (join added in
        # repository.get_release_note_by_id / list_release_notes).
        "warehouse_address": note.get("warehouse_address"),
        "warehouse_name": note.get("warehouse_name"),
        "warehouse_phone": note.get("warehouse_phone"),
        "is_on_credit": bool(note.get("is_on_credit", False)),
        "credit_granted_by_name": note.get("credit_granted_by_name"),
        "receipt_number": note.get("receipt_number"),
        # Ground-truth gap found live, reported by the user against a real
        # paper "Goods Release Note" reference: physical_document_number and
        # packing_list_invoice_numbers were captured on create but dropped
        # here before ever reaching the API response; amount paid / balance
        # owed / debt payment date were already joined by the repository
        # layer and dropped the same way.
        "physical_document_number": note.get("physical_document_number"),
        "packing_list_invoice_numbers": list(note.get("packing_list_invoice_numbers") or []),
        "amount_paid_ngn": str(amount_paid_ngn) if amount_paid_ngn is not None else "0",
        "balance_ngn": str(balance_ngn) if balance_ngn is not None else "0",
        "total_ngn": str(total_ngn) if total_ngn is not None else "0",
        "debt_due_date": str(note["debt_due_date"]) if note.get("debt_due_date") else None,
        # Expiry fields — valid_until is set when the note is issued (release_note policy, NS-04).
        # expired_at is the updated_at timestamp when status transitioned to expired.
        "valid_until": str(note["valid_until"]) if note.get("valid_until") else None,
        "expired_at": str(note.get("updated_at")) if status == "expired" else None,
        # picked_up_at — updated_at when the status flipped (same proxy as expired_at).
        # Feeds the warehouse "completed today" count (P2-2).
        "picked_up_at": str(note.get("updated_at")) if status == "picked_up" else None,
        # Outstanding storage balance on the linked billing record — shown in expired state UI.
        "storage_fees_ngn": str(billing.get("storage_fees_ngn", "0")),
        # parent_release_note_id — set on re-issued notes to link back to the original.
        "parent_release_note_id": str(note["parent_release_note_id"]) if note.get("parent_release_note_id") else None,
        # Pickup code (audit UX-09). Whether the warehouse must ask for one, and whether wrong guesses have locked the
        # note. The code is never in a response: it exists only in the message sent to the customer.
        "pickup_code_required": bool(note.get("pickup_code_hash")) and status == "active",
        "pickup_code_locked": bool(note.get("pickup_code_hash"))
        and int(note.get("pickup_code_failed_attempts") or 0) >= pickup_code.MAX_FAILED_ATTEMPTS,
        "pickup_code_configured": pickup_code.is_configured(),
    }
    if storage:
        formatted.update(storage)
    return formatted


# ---------------------------------------------------------------------------
# Online payment initialization (audit gap B12 — Paystack checkout)
# ---------------------------------------------------------------------------


def _refuse_unpayable_invoice(tenant_id: str, billing: dict[str, Any]) -> None:
    """Refuse to start a card checkout or a transfer quote on an invoice that cannot take the payment.

    Checked before any money moves: once the gateway has the customer's money, a refusal
    in `record_payment` only leaves staff a manual refund. Messages name the invoice
    number, never its id.

    Raises:
        BusinessRuleViolationError: The invoice is cancelled or waived (BR-PAY-INIT-001), or a
            carryover moved its debt onto another invoice (BR-PAY-INIT-006, journey audit CU-08).
    """
    label = billing.get("invoice_number") or "This invoice"
    if billing["status"] in {"cancelled", "waived"}:
        raise BusinessRuleViolationError(
            f"{label} is {billing['status']} and cannot take a payment.",
            rule_id="BR-PAY-INIT-001",
        )
    moved_to = repo.get_carryover_target(tenant_id, str(billing["id"]))
    if moved_to is not None:
        target = moved_to.get("invoice_number") or "a newer invoice"
        raise BusinessRuleViolationError(
            f"The balance on {label} was moved to {target}. Pay that invoice instead.",
            rule_id="BR-PAY-INIT-006",
        )


def initialize_online_payment(
    tenant_id: str,
    billing_id: str,
    ctx: Any,
    callback_url: str | None,
    request_id: str = "",
) -> dict[str, Any]:
    """Create a Paystack checkout session for the customer's own billing record.

    Ownership is enforced here (customer role only reaches this route): the
    caller's user_id must resolve to the customer on the billing record. The
    payment itself is recorded by the HMAC-verified gateway webhook, never by
    this call or the browser redirect.

    Returns:
        Paystack's ``authorization_url``, ``access_code`` and ``reference``, the charged ``amount_ngn``, and
        ``breakdown``: the invoice, ODUM's verification fee, the card fee and the total.
    """
    from . import card_checkout, paystack

    billing = repo.get_billing_by_id(tenant_id, billing_id)
    if not billing:
        raise ResourceNotFoundError("billing", billing_id)

    customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
    if not customer or str(customer["id"]) != str(billing["customer_id"]):
        raise InsufficientPermissionsError(action="initialize_online_payment", required_role="owner")

    _refuse_unpayable_invoice(tenant_id, billing)

    outstanding = Decimal(str(billing["balance_ngn"]))
    if outstanding <= 0:
        raise BusinessRuleViolationError(
            "Nothing is outstanding on this billing record.",
            rule_id="BR-PAY-INIT-002",
        )

    email = (billing.get("customer_email") or "").strip()
    if not email:
        raise BusinessRuleViolationError(
            "Add an email address to your profile to pay online — the payment gateway requires one.",
            rule_id="BR-PAY-INIT-003",
        )

    if callback_url:
        if not callback_url.startswith(("https://", "http://")):
            raise BusinessRuleViolationError(
                "callback_url must be an http(s) URL.",
                rule_id="BR-PAY-INIT-004",
            )
        from shared.origin_guard import callback_url_allowed

        if not callback_url_allowed(callback_url):
            raise BusinessRuleViolationError(
                "callback_url origin is not allowed.",
                rule_id="BR-PAY-INIT-005",
            )

    # The checkout goes the way the tenant's DVA transfers go (card_checkout.py): ODUM's account with the tenant's
    # subaccount (S1), or the tenant's own account with ODUM's split (E1, plan permitting). The payer pays ODUM's
    # verification fee and Paystack's card fee on top; the tenant receives the outstanding balance. Bank transfer
    # remains available regardless.
    route = card_checkout.resolve_route(tenant_id, new_checkout=True)
    if route is None:
        raise BusinessRuleViolationError(
            "Online payment isn't set up for this shipping company yet — please contact them to pay.",
            rule_id="PAYMENT_GATEWAY_NOT_CONFIGURED",
        )
    card_quote = card_checkout.quote(route, outstanding)

    session = paystack.initialize_transaction(
        secret_key=route.secret_key,
        email=email,
        amount_ngn=card_quote.total_ngn,
        billing_id=billing_id,
        callback_url=callback_url,
        tenant_id=tenant_id,
        request_id=request_id,
        subaccount=route.subaccount_code,
        transaction_charge_ngn=card_quote.odum_keeps_ngn if route.subaccount_code else None,
        split_code=route.split_code,
        metadata=card_quote.metadata(),
    )
    return {**session, "breakdown": card_quote.as_response()}


def confirm_online_payment(
    tenant_id: str,
    billing_id: str,
    reference: str,
    ctx: Any,
    request_id: str = "",
) -> dict[str, Any]:
    """Reconcile a Paystack payment directly, without waiting on the webhook.

    Ground-truth gap found live: the webhook (services/payment_release/
    webhook.py) is the only thing that ever updated billing.status after an
    online payment — but Paystack's servers cannot reach a local dev
    `localhost` URL at all, and even in production a webhook can be delayed
    or lost. A customer would see Paystack's own "successful" page, click
    "View invoice", and find the bill still unpaid with "Pay" still live.
    Called from the customer's `callback_url` redirect (PaymentSuccess.tsx)
    with the `reference` Paystack appends to that URL — verifies the
    transaction directly against Paystack's own API rather than trusting the
    redirect, then reuses process_webhook_payment() so both this path and a
    webhook that arrives later (or first) share one confirmation code path;
    `gateway_transaction_id`'s unique constraint makes running both harmless.

    Returns:
        {"payment_status": "success" | "pending" | "failed", "billing": {...}}
        — "pending"/"failed" mean Paystack itself hasn't confirmed the charge
        yet (or it didn't succeed); this is not an error, just not-yet-paid.
    """
    from . import card_checkout, paystack

    billing = repo.get_billing_by_id(tenant_id, billing_id)
    if not billing:
        raise ResourceNotFoundError("billing", billing_id)

    customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
    if not customer or str(customer["id"]) != str(billing["customer_id"]):
        raise ResourceNotFoundError("billing", billing_id)

    # The reference must actually belong to this billing record — paystack.py
    # mints it as "{billing_id}.{nonce}" precisely so this can be checked;
    # otherwise a customer could try to apply someone else's reference (or a
    # stale one of their own) to a bill it was never issued for.
    if reference.split(".", 1)[0] != billing_id:
        raise BusinessRuleViolationError(
            "This payment reference does not belong to this billing record.",
            rule_id="BR-PAY-VERIFY-001",
        )

    # Verify in the account the checkout was opened in; no plan check, since the payment has already been made.
    route = card_checkout.resolve_route(tenant_id, new_checkout=False)
    if route is None:
        raise BusinessRuleViolationError(
            "Online payment isn't set up for this shipping company yet — please contact them to pay.",
            rule_id="PAYMENT_GATEWAY_NOT_CONFIGURED",
        )

    data = paystack.verify_transaction(route.secret_key, reference)

    if data.get("status") != "success":
        # Not our error — the charge itself didn't succeed (or hasn't yet).
        # Report Paystack's own status rather than raising, so the frontend
        # can show "still pending" instead of a scary error.
        return {
            "gateway_status": data.get("status", "pending"),
            "new_payment_status": billing["status"],
            "outstanding_ngn": Decimal(str(billing["balance_ngn"])),
        }

    amount_ngn = paystack.charge_amount_ngn(data)
    if amount_ngn is None:
        # A successful charge that is not a positive naira amount is not applied (the same rule as the webhook).
        raise BusinessRuleViolationError(
            "This payment was not made in naira, so it has not been applied to your invoice. Please contact the office.",
            rule_id="BR-PAY-VERIFY-002",
        )
    gateway_transaction_id = str(data.get("id", "")).strip()
    if not gateway_transaction_id:
        raise BusinessRuleViolationError(
            "Payment gateway did not return a transaction identifier.",
            rule_id="BR-PAY-VERIFY-003",
        )

    settlement = card_checkout.settle(
        route,
        tenant_id=tenant_id,
        billing_id=billing_id,
        data=data,
        amount_ngn=amount_ngn,
        gateway_transaction_id=gateway_transaction_id,
    )
    result = process_webhook_payment(
        tenant_id=tenant_id,
        billing_id=billing_id,
        amount_ngn=settlement.credit_ngn,
        payment_method="paystack",
        payment_reference=reference,
        gateway_transaction_id=gateway_transaction_id,
        suppress_auto_release=settlement.suppress_auto_release,
        request_id=request_id,
    )
    if result is None:
        # Already recorded — the webhook (or an earlier call to this same
        # endpoint, e.g. the customer refreshing the success page) beat us
        # to it. Not an error: re-fetch so the response still reflects the
        # (already correct) current billing state.
        current = repo.get_billing_by_id(tenant_id, billing_id)
        if current is None:
            raise ResourceNotFoundError("billing", billing_id)
        result = {
            "billing_id": billing_id,
            "amount_ngn": amount_ngn,
            "new_payment_status": current["status"],
            "outstanding_ngn": Decimal(str(current["balance_ngn"])),
            "release_note_available": current["status"] in {"paid", "overpaid"},
        }

    return {"gateway_status": "success", **result}


_LEGAL_SUFFIX_RE = re.compile(r"\b(LIMITED|LTD|NIGERIA|NIG|INC|LLC|PLC|CORP)\b", re.IGNORECASE)


def _split_customer_name(full_name: str) -> tuple[str, str]:
    parts = [p for p in full_name.strip().split() if p]
    if not parts:
        return "ShipX", "Customer"
    if len(parts) == 1:
        return parts[0], "Customer"
    return parts[0], " ".join(parts[1:])


def _build_dva_customer_identity(
    mode: str,
    tenant_id: str,
    customer: dict[str, Any],
    tenant_company_name: str | None,
) -> tuple[str, str, str]:
    """Return ``(email, first_name, last_name)`` for Paystack DVA customer provisioning.

    - ``byo_paystack`` (Option E1): uses the customer's real email & name so Paystack
      renders ``[Tenant Business Name] / [Customer First] [Customer Last]``.
    - ``odum_managed`` (Option S1): co-brands the DVA as
      ``SHIPX / <SHORT COMPANY NAME> <CUSTOMER FIRST>`` (within the ~35–40 char
      NIBSS limit) and namespaces the Paystack customer email per ``(tenant_id, customer_id)``
      so the same importer shipping with two tenants never collides on ODUM's account.
    """
    if mode == "byo_paystack":
        email = (customer.get("email") or "").strip()
        if not email:
            raise BusinessRuleViolationError(
                "Add an email address to your profile to generate a dedicated transfer account.",
                rule_id="BR-PAY-INIT-003",
            )
        first_name, last_name = _split_customer_name(str(customer.get("name") or "ShipX Customer"))
        return email, first_name, last_name

    raw_company = _LEGAL_SUFFIX_RE.sub("", tenant_company_name or "")
    cleaned_company = re.sub(r"[^A-Za-z0-9 ]+", " ", raw_company)
    cleaned_company = re.sub(r"\s+", " ", cleaned_company).strip().upper()
    short_company = cleaned_company[:18].strip() or "SHIPX AGENCY"

    raw_cust_tokens = re.sub(r"[^A-Za-z0-9 ]+", " ", str(customer.get("name") or "")).split()
    short_customer = (raw_cust_tokens[0].upper()[:10] if raw_cust_tokens else "") or "CLIENT"

    domain = os.environ.get("PAYSTACK_DVA_EMAIL_DOMAIN", "pay.shipx.ng").strip() or "pay.shipx.ng"
    tid_part = tenant_id.replace("-", "")[:8]
    cid_part = str(customer.get("id") or "cust").replace("-", "")[:8]
    scoped_email = f"dva+{tid_part}.{cid_part}@{domain}"
    return scoped_email, short_company, short_customer


def create_dva_quote(
    tenant_id: str,
    billing_ids: list[str],
    ctx: Any,
    request_id: str = "",
) -> dict[str, Any]:
    """Provision/reuse a permanent Paystack DVA and quote an exact transfer (Options S1 & E1)."""
    from . import paystack

    customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
    if not customer:
        raise InsufficientPermissionsError(action="create_dva_quote", required_role="owner")
    customer_id = str(customer["id"])

    subtotal_ngn = Decimal("0.00")
    for b_id in billing_ids:
        billing = repo.get_billing_by_id(tenant_id, b_id)
        if not billing:
            raise ResourceNotFoundError("billing", b_id)
        if str(billing["customer_id"]) != customer_id:
            raise InsufficientPermissionsError(action="create_dva_quote", required_role="owner")
        _refuse_unpayable_invoice(tenant_id, billing)
        bal = Decimal(str(billing["balance_ngn"]))
        if bal <= 0:
            raise BusinessRuleViolationError(
                f"Nothing is outstanding on billing {b_id}.",
                rule_id="BR-PAY-INIT-002",
            )
        subtotal_ngn += bal

    ps_cfg = repo.get_tenant_paystack_config(tenant_id)
    if not ps_cfg or not ps_cfg.get("enabled"):
        raise BusinessRuleViolationError(
            "Instant transfer isn't set up for this shipping company yet — please contact them to pay.",
            rule_id="PAYMENT_GATEWAY_NOT_CONFIGURED",
        )

    mode = str(ps_cfg.get("mode") or "byo_paystack")
    if mode == "odum_managed":
        secret_key = paystack.get_platform_paystack_secret()
        if not secret_key:
            raise BusinessRuleViolationError(
                "Platform Paystack is not configured yet.",
                rule_id="PLATFORM_PAYSTACK_NOT_CONFIGURED",
            )
        subaccount_code = str(ps_cfg.get("subaccount_code") or "")
        if not subaccount_code:
            raise BusinessRuleViolationError(
                "Payout bank account is not configured yet.",
                rule_id="PAYMENT_GATEWAY_NOT_CONFIGURED",
            )
    else:
        from .card_checkout import byo_key_allowed

        # A key saved on Enterprise stops issuing DVAs when the tenant leaves it (owner's decision 2026-12-06): the
        # tenant admin connects a payout account and ODUM's DVA takes over. Card checkout refuses the same case.
        if not byo_key_allowed(tenant_id):
            logger.warning("DVA refused for tenant=%s: BYO Paystack key without the byo_paystack feature", tenant_id)
            raise BusinessRuleViolationError(
                "Instant transfer isn't available for this shipping company right now — please contact them to pay.",
                rule_id="BYO_PAYSTACK_NOT_IN_PLAN",
            )
        secret_key = repo.get_tenant_paystack_secret(tenant_id)
        if not secret_key:
            raise BusinessRuleViolationError(
                "Instant transfer isn't set up for this shipping company yet — please contact them to pay.",
                rule_id="PAYMENT_GATEWAY_NOT_CONFIGURED",
            )
        if paystack.get_odum_settlement_bank() and not ps_cfg.get("odum_split_code"):
            raise BusinessRuleViolationError(
                "Reconnect your Paystack key so ODUM split settlement is configured before issuing DVAs.",
                rule_id="BYO_PAYSTACK_SPLIT_NOT_CONFIGURED",
            )

    flat_override: Decimal | None = None
    if mode == "byo_paystack" and ps_cfg.get("odum_flat_fee_ngn"):
        flat_override = Decimal(str(ps_cfg["odum_flat_fee_ngn"]))

    fee_ngn = paystack.calculate_verification_fee_ngn(
        subtotal_ngn,
        mode=mode,
        flat_fee_override=flat_override,
    )
    total_ngn = (subtotal_ngn + fee_ngn).quantize(Decimal("0.01"))

    dva = repo.get_active_customer_dva(tenant_id, customer_id, mode)
    if not dva:
        tenant_company_name = repo.get_tenant_company_name(tenant_id) if mode == "odum_managed" else None
        ps_email, first_name, last_name = _build_dva_customer_identity(
            mode,
            tenant_id,
            customer,
            tenant_company_name,
        )
        ps_cust = paystack.create_customer(
            secret_key,
            email=ps_email,
            first_name=first_name,
            last_name=last_name,
            phone=str(customer.get("phone") or ""),
        )
        cust_code = str(ps_cust["customer_code"])
        dva_resp = paystack.create_dedicated_account(
            secret_key,
            customer_code=cust_code,
            preferred_bank="wema-bank",
            split_code=str(ps_cfg.get("odum_split_code") or "") if mode == "byo_paystack" else None,
        )
        raw_bank = dva_resp.get("bank")
        bank_info: dict[str, Any] = raw_bank if isinstance(raw_bank, dict) else {}
        dva = repo.upsert_customer_dva(
            tenant_id,
            {
                "customer_id": customer_id,
                "provider_mode": mode,
                "paystack_customer_code": cust_code,
                "account_number": str(dva_resp["account_number"]),
                "account_name": str(dva_resp.get("account_name") or f"{first_name} {last_name}"),
                "bank_name": str(bank_info.get("name") or "Wema Bank"),
                "bank_slug": str(bank_info.get("slug") or "wema-bank"),
                "paystack_dva_id": dva_resp.get("id"),
                "active_split_code": ps_cfg.get("odum_split_code") if mode == "byo_paystack" else None,
            },
        )

    active_split_code = dva.get("active_split_code")
    if mode == "odum_managed":
        # Option S1: reuse active split when the exact same quote is already attached;
        # otherwise create a fresh dynamic per-invoice / bundled flat split.
        existing_bids = [str(b) for b in (dva.get("pending_billing_ids") or [])]
        existing_sub = (
            Decimal(str(dva["pending_invoice_subtotal_ngn"])) if dva.get("pending_invoice_subtotal_ngn") is not None else None
        )
        existing_fee = (
            Decimal(str(dva["pending_verification_fee_ngn"])) if dva.get("pending_verification_fee_ngn") is not None else None
        )
        quote_unchanged = (
            bool(active_split_code) and existing_bids == billing_ids and existing_sub == subtotal_ngn and existing_fee == fee_ngn
        )
        if not quote_unchanged:
            split = paystack.create_flat_split(
                secret_key,
                name=f"ShipX {billing_ids[0][:8]}",
                subaccount_code=str(ps_cfg["subaccount_code"]),
                share_kobo=int(subtotal_ngn * 100),
                bearer_type="account",
            )
            active_split_code = str(split["split_code"])
            paystack.attach_dva_split(
                secret_key,
                account_number=str(dva["account_number"]),
                split_code=active_split_code,
            )
    elif mode == "byo_paystack" and ps_cfg.get("odum_split_code"):
        active_split_code = str(ps_cfg["odum_split_code"])
        if dva.get("active_split_code") != active_split_code:
            paystack.attach_dva_split(
                secret_key,
                account_number=str(dva["account_number"]),
                split_code=active_split_code,
            )

    repo.update_customer_dva_quote(
        tenant_id,
        str(dva["id"]),
        active_split_code=active_split_code,
        pending_billing_ids=billing_ids,
        subtotal_ngn=subtotal_ngn,
        fee_ngn=fee_ngn,
        total_ngn=total_ngn,
    )

    return {
        "provider_mode": mode,
        "account_number": dva["account_number"],
        "account_name": dva["account_name"],
        "bank_name": dva["bank_name"],
        "billing_ids": billing_ids,
        "invoice_subtotal_ngn": str(subtotal_ngn),
        "verification_fee_ngn": str(fee_ngn),
        "total_to_transfer_ngn": str(total_ngn),
    }


#: Naira left on a DVA transfer that is not worth a payment or a held receipt of its own: it rides on the last quoted
#: invoice, and a transfer whose unrecorded part is this small counts as fully handled.
_DVA_DUST_NGN = Decimal("1.00")


@dataclass(frozen=True)
class _DvaCredit:
    """What a DVA transfer is worth to the customer's invoices, settled at its first delivery."""

    credit_ngn: Decimal
    unquoted_fee_ngn: Decimal = Decimal("0.00")  # the fee taken from an unquoted transfer; 0 for a quoted one
    hold_reason: str | None = None  # ``below_fee`` / ``no_open_invoice``: an unquoted transfer held whole
    suppress_auto_release: bool = False  # ODUM's split did not settle (BYO): no release note until staff look
    collected_fee_ngn: Decimal = Decimal("0.00")  # fee settled to ODUM at Paystack on this transfer
    billed_fee_ngn: Decimal = Decimal("0.00")  # fee billed to tenant on next ShipX invoice


def _restore_dva_credit_from_ledger(prior: dict[str, Any]) -> _DvaCredit:
    """Reconstruct ``_DvaCredit`` from an existing ``platform_fee_ledger`` row during crash redelivery."""
    notes = str(prior.get("notes") or "")
    hold_reason: str | None = None
    prefix = "Unquoted DVA transfer held: "
    if notes.startswith(prefix):
        candidate = notes[len(prefix) :].split(";", 1)[0].strip()
        if candidate in {"below_fee", "no_open_invoice"}:
            hold_reason = candidate
    expected = Decimal(str(prior.get("expected_fee_ngn") or "0.00"))
    collected = Decimal(str(prior.get("collected_fee_ngn") or "0.00"))
    status = str(prior.get("status") or "")
    unquoted_fee = expected if (status == "billed_to_tenant" or notes.startswith("Unquoted DVA transfer;")) else Decimal("0.00")
    return _DvaCredit(
        credit_ngn=Decimal(str(prior["customer_credit_ngn"])),
        unquoted_fee_ngn=unquoted_fee,
        hold_reason=hold_reason,
        suppress_auto_release=status == "split_tampered",
        collected_fee_ngn=collected,
        billed_fee_ngn=expected if status == "billed_to_tenant" else Decimal("0.00"),
    )


def process_dva_webhook_payment(
    dva_row: dict[str, Any],
    extracted: dict[str, Any],
    *,
    tenant_paystack_cfg: dict[str, Any] | None,
    request_id: str = "",
) -> dict[str, Any] | None:
    """Put an inbound Paystack DVA transfer on the customer's invoices; every transfer ends applied or held.

    * **Quoted:** the quote's invoices are paid, net of the quote's verification fee (a partial transfer is credited
      in full on ODUM-managed and net of the standing split on BYO-Paystack). On ODUM-managed, ``split_data`` (and
      any active flat-split subtotal) caps customer credit to what Paystack actually settled to the tenant subaccount.
      On a BYO-Paystack account ODUM's split is verified (Option E1 split guard).
    * **Unquoted** (owner decision JD-1): the standard fee is taken as if the transfer had been quoted
      (``paystack.split_unquoted_transfer``). An ODUM-managed account settled the whole transfer to the tenant, so the
      fee is billed to the tenant (ledger ``billed_to_tenant``, then a monthly ``dva_fee`` usage charge); a BYO account's
      standing split took it, and that is verified.
    * **What a quote cannot use**, and every unquoted credit, pays the customer's oldest unpaid invoices; what is left
      after them becomes credit (an overpayment refund that defaults to ``credit_next_shipment``). With nothing to pay,
      or a transfer no larger than the fee, the money is held for staff with an alert.
    * **Redelivery:** the credit is stored on the fee ledger row at the first delivery, and each delivery applies only
      what is not yet recorded against the transfer, so a redelivery after a crash finishes the job and one after
      success does nothing.

    Returns:
        The last payment's confirmation, or None when nothing new was applied.
    """
    tenant_id = str(dva_row["tenant_id"])
    customer_id = str(dva_row["customer_id"])
    mode = str(dva_row["provider_mode"])
    amount_ngn = Decimal(str(extracted["amount_ngn"]))
    gateway_tx_id = str(extracted.get("gateway_transaction_id") or "")
    payment_reference = str(extracted.get("payment_reference") or gateway_tx_id)
    raw_bids = dva_row.get("pending_billing_ids") or []
    billing_ids = [str(b) for b in raw_bids] if isinstance(raw_bids, list) else []

    prior = repo.get_fee_ledger_for_transfer(gateway_tx_id)
    # Recorded before migration 108 stored the credit: the Phase 0 rule, a transfer already seen is done.
    if prior is not None and prior.get("customer_credit_ngn") is None and repo.dva_transfer_seen(tenant_id, gateway_tx_id):
        logger.info("DVA payment %s already handled; redelivery ignored", gateway_tx_id)
        return None
    if prior is not None and prior.get("customer_credit_ngn") is not None:
        worth = _restore_dva_credit_from_ledger(prior)
    else:
        worth = _record_dva_fee(dva_row, amount_ngn, gateway_tx_id, billing_ids, tenant_paystack_cfg, extracted.get("split_data"))
    credit_total, hold_reason = worth.credit_ngn, worth.hold_reason

    already_recorded = repo.dva_transfer_recorded_ngn(tenant_id, gateway_tx_id)
    if already_recorded > Decimal("0.00") and credit_total - already_recorded <= _DVA_DUST_NGN:
        logger.info("DVA payment %s already applied; redelivery ignored", gateway_tx_id)
        return None

    applied: list[dict[str, Any]] = []
    refusals: list[str] = []
    transfer = _DvaTransfer(dva_row, gateway_tx_id, payment_reference, credit_total, worth.suppress_auto_release, request_id)
    if billing_ids and hold_reason is None:
        _pay_quoted_invoices(transfer, billing_ids, applied, refusals)
    if hold_reason is None:
        _pay_oldest_invoices(transfer, applied, refusals)

    unapplied = credit_total - repo.dva_transfer_recorded_ngn(tenant_id, gateway_tx_id)
    if unapplied > _DVA_DUST_NGN or (hold_reason is not None and unapplied > Decimal("0.00")):
        reason = hold_reason or ("invoice_not_payable" if refusals else "no_open_invoice")
        detail = {
            "below_fee": "The transfer is no larger than the verification fee, so it pays no invoice.",
            "no_open_invoice": "The customer has no unpaid invoice to put it on.",
        }.get(reason) or "; ".join(refusals)
        _hold_unapplied_dva_receipt(
            dva_row,
            gateway_tx_id=gateway_tx_id,
            payment_reference=payment_reference,
            amount_ngn=unapplied,
            reason=reason,
            detail=detail,
            billing_id=billing_ids[0] if billing_ids else None,
        )

    # Always settle the pending quote (and detach a stale Paystack flat split) whenever a quoted transfer arrives, even
    # if all quoted invoices were already settled elsewhere or refused; otherwise the stale quote and flat split stay
    # pinned on the DVA forever.
    if billing_ids and dva_row.get("id"):
        expected_fee = Decimal(str(dva_row.get("pending_verification_fee_ngn") or "0.00"))
        fee_taken = worth.collected_fee_ngn > Decimal("0.00") or worth.billed_fee_ngn > Decimal("0.00")
        remaining_fee = expected_fee if (mode == "byo_paystack" or not fee_taken) else Decimal("0.00")
        _settle_dva_quote(
            tenant_id,
            dva_row,
            billing_ids,
            fully_paid=_quote_paid_in_full(dva_row, amount_ngn),
            remaining_fee_ngn=remaining_fee,
        )

    if applied:
        total = sum((Decimal(str(r["amount_ngn"])) for r in applied), Decimal("0.00"))
        labels = list(dict.fromkeys(str(r.get("invoice_number") or "your invoice") for r in applied))
        all_settled = all(str(r.get("new_payment_status") or "") in {"paid", "overpaid"} for r in applied)
        awaiting_wh = all_settled and any(r.get("auto_release_skipped_reason") == "not_at_warehouse" for r in applied)
        _send_payment_receipt(
            tenant_id,
            customer_id,
            amount_ngn=total,
            invoices=labels,
            billing_id=str(applied[0]["billing_id"]),
            request_id=request_id,
            fee_ngn=worth.unquoted_fee_ngn or None,
            is_partial=not all_settled,
            awaiting_warehouse=awaiting_wh,
        )
        credit = sum((Decimal(str(r.get("overpayment_ngn") or 0)) for r in applied), Decimal("0.00"))
        if credit > 0:
            _report_dva_credit(tenant_id, applied[-1], credit, payment_reference)
    return applied[-1] if applied else None


def _quote_paid_in_full(dva_row: dict[str, Any], amount_ngn: Decimal) -> bool:
    """Whether a transfer covers the account's pending quote, fee included (a partial one is credited in full)."""
    expected_fee = Decimal(str(dva_row.get("pending_verification_fee_ngn") or "0.00"))
    pending_total = Decimal(str(dva_row.get("pending_total_ngn") or "0.00"))
    return expected_fee > 0 and pending_total > 0 and amount_ngn >= pending_total - _DVA_DUST_NGN


def _report_s1_split_overflow(
    *,
    tenant_id: str,
    gateway_tx_id: str,
    billing_ids: list[str],
    amount_ngn: Decimal,
    tenant_settled_ngn: Decimal,
    overflow_ngn: Decimal,
    subaccount_code: str,
) -> None:
    """Alert platform ops and tenant staff when an S1 flat split sent excess funds to ODUM's main account."""
    logger.warning(
        "ODUM-managed DVA split overflow: tx=%s tenant=%s amount=%s tenant_settled=%s overflow=%s",
        gateway_tx_id,
        tenant_id,
        amount_ngn,
        tenant_settled_ngn,
        overflow_ngn,
    )
    try:
        repo.insert_platform_audit_alert(
            action="ODUM_MANAGED_DVA_SPLIT_OVERFLOW",
            target_tenant_id=tenant_id,
            details={
                "gateway_transaction_id": gateway_tx_id,
                "billing_ids": billing_ids,
                "amount_ngn": str(amount_ngn),
                "tenant_settled_ngn": str(tenant_settled_ngn),
                "overflow_ngn": str(overflow_ngn),
                "subaccount_code": subaccount_code,
            },
        )
    except Exception:
        logger.exception("Failed to write ODUM_MANAGED_DVA_SPLIT_OVERFLOW platform alert for %s", gateway_tx_id)
    for role in ("tenant_admin", "finance_manager", "accounting_staff"):
        try:
            notify_staff(
                tenant_id=tenant_id,
                event_type="dva_split_overflow",
                entity_type="billing" if billing_ids else "tenant",
                entity_id=billing_ids[0] if billing_ids else tenant_id,
                title="Bank transfer exceeded quote — excess held by ODUM for settlement",
                body=(
                    f"Transfer {gateway_tx_id} of NGN {amount_ngn:,.2f} exceeded the active flat split: "
                    f"NGN {tenant_settled_ngn:,.2f} settled to your account and NGN {overflow_ngn:,.2f} settled to ODUM "
                    "for reconciliation. Only the amount settled to your account was credited to invoices."
                ),
                target_role=role,
            )
        except Exception:
            logger.exception("Failed to notify %s of S1 split overflow on %s", role, gateway_tx_id)


def _record_dva_fee(
    dva_row: dict[str, Any],
    amount_ngn: Decimal,
    gateway_tx_id: str,
    billing_ids: list[str],
    tenant_paystack_cfg: dict[str, Any] | None,
    split_data: Any,
) -> _DvaCredit:
    """Work out the fee and the customer's credit at a transfer's first delivery, and write the fee ledger row."""
    from . import paystack
    from . import webhook as wh

    tenant_id = str(dva_row["tenant_id"])
    mode = str(dva_row["provider_mode"])
    ps_cfg = tenant_paystack_cfg or {}
    odum_sub = str(ps_cfg.get("odum_subaccount_code") or "")
    tenant_sub = str(ps_cfg.get("subaccount_code") or "")
    hold_reason: str | None = None
    unquoted_fee = Decimal("0.00")
    s1_overflow_ngn = Decimal("0.00")
    s1_tenant_settled: Decimal | None = None
    flat_override = (
        Decimal(str(ps_cfg["odum_flat_fee_ngn"])) if mode == "byo_paystack" and ps_cfg.get("odum_flat_fee_ngn") else None
    )

    if billing_ids:
        expected_fee = Decimal(str(dva_row.get("pending_verification_fee_ngn") or "0.00"))
        full = _quote_paid_in_full(dva_row, amount_ngn)
        if mode == "odum_managed" and not dva_row.get("active_split_code") and expected_fee > 0:
            # Follow-up transfer after a partial already detached the flat split: Paystack sent 100% to the tenant's
            # subaccount, so bill the remaining verification fee to the tenant instead of letting it bypass fees.
            if amount_ngn <= expected_fee + _DVA_DUST_NGN:
                hold_reason = "below_fee"
                credit, expected_fee = amount_ngn, Decimal("0.00")
                status, collected = "collected", Decimal("0.00")
                notes: str | None = "Unquoted DVA transfer held: below_fee"
            else:
                credit = (amount_ngn - expected_fee).quantize(Decimal("0.01"))
                unquoted_fee = expected_fee
                status, collected = "billed_to_tenant", Decimal("0.00")
                notes = "Remaining quoted DVA transfer (unsplit); fee billed to the tenant"
        else:
            credit = max(Decimal("0.00"), amount_ngn - expected_fee) if full else amount_ngn
            status, collected = "collected", (expected_fee if full else Decimal("0.00"))
            notes = None if full else "Partial DVA transfer against a quote; credited in full, no fee taken"
    else:
        split = paystack.split_unquoted_transfer(amount_ngn, mode=mode, flat_fee_override=flat_override)
        if split is None:
            hold_reason = "below_fee"
        elif not repo.list_payable_invoices_oldest_first(tenant_id, str(dva_row["customer_id"])):
            hold_reason = "no_open_invoice"
        if hold_reason or split is None:
            credit, expected_fee = amount_ngn, Decimal("0.00")
            status, collected, notes = "collected", Decimal("0.00"), f"Unquoted DVA transfer held: {hold_reason}"
        else:
            credit, expected_fee = split
            unquoted_fee = expected_fee
            if mode == "odum_managed":
                # The whole transfer settled to the tenant's subaccount: the fee goes on the tenant's ShipX invoice.
                status, collected, notes = "billed_to_tenant", Decimal("0.00"), "Unquoted DVA transfer; fee billed to the tenant"
            else:
                status, collected, notes = "collected", expected_fee, "Unquoted DVA transfer; fee by ODUM's standing split"

    if mode == "byo_paystack" and (odum_sub or paystack.get_odum_settlement_bank()):
        if expected_fee > 0:
            is_valid, collected = wh.verify_enterprise_split_settlement(
                split_data, expected_subaccount_code=odum_sub, expected_fee_ngn=expected_fee
            )
            if not is_valid:
                status, notes = "split_tampered", "Enterprise BYO-Paystack split mismatch"
            elif billing_ids and not _quote_paid_in_full(dva_row, amount_ngn) and collected > 0:
                credit = max(Decimal("0.00"), amount_ngn - collected)
                notes = "Partial BYO-Paystack DVA transfer; standing split fee stripped from invoice credit"
        elif hold_reason == "no_open_invoice":
            # Paystack's permanent BYO standing split still takes ODUM's flat fee on held unquoted transfers;
            # hold only what actually settled to the tenant when split_data confirms the fee was deducted.
            standing_fee = paystack.calculate_verification_fee_ngn(
                amount_ngn, mode="byo_paystack", flat_fee_override=flat_override
            )
            _, actual_fee = wh.verify_enterprise_split_settlement(
                split_data, expected_subaccount_code=odum_sub, expected_fee_ngn=standing_fee
            )
            if actual_fee > 0 and amount_ngn > actual_fee:
                collected = actual_fee
                credit = (amount_ngn - actual_fee).quantize(Decimal("0.01"))
                notes = f"Unquoted DVA transfer held: {hold_reason}; standing split fee deducted"
    elif mode == "odum_managed":
        # Guard against S1 flat-split over-transfers or stale splits where Paystack caps the tenant's subaccount
        # share and settles the excess into ODUM's main account: never credit or release goods on ODUM-held funds.
        settled_sub = wh.extract_subaccount_settlement_ngn(split_data, subaccount_code=tenant_sub)
        if settled_sub is None and dva_row.get("active_split_code") and billing_ids:
            raw_sub = dva_row.get("pending_invoice_subtotal_ngn")
            if raw_sub is None and dva_row.get("pending_total_ngn") is not None:
                raw_sub = Decimal(str(dva_row["pending_total_ngn"])) - Decimal(
                    str(dva_row.get("pending_verification_fee_ngn") or "0.00")
                )
            if (
                raw_sub is not None
                and Decimal(str(raw_sub)) > 0
                and amount_ngn > Decimal(str(dva_row.get("pending_total_ngn") or "0.00")) + _DVA_DUST_NGN
            ):
                settled_sub = Decimal(str(raw_sub)).quantize(Decimal("0.01"))
        if settled_sub is not None and credit > settled_sub + _DVA_DUST_NGN:
            s1_overflow_ngn = (credit - settled_sub).quantize(Decimal("0.01"))
            s1_tenant_settled = settled_sub
            credit = max(Decimal("0.00"), settled_sub)
            collected = max(Decimal("0.00"), (amount_ngn - settled_sub).quantize(Decimal("0.01")))
            if status == "billed_to_tenant":
                status = "collected"
            notes = (
                f"ODUM-managed flat-split overflow: NGN {s1_overflow_ngn:,.2f} above tenant share settled to ODUM "
                "and excluded from customer credit"
            )

    recorded = repo.record_platform_fee_ledger(
        {
            "tenant_id": tenant_id,
            "billing_id": billing_ids[0] if billing_ids else None,
            "gateway_transaction_id": gateway_tx_id,
            "provider_mode": mode,
            "invoice_amount_ngn": amount_ngn,
            "expected_fee_ngn": expected_fee,
            "collected_fee_ngn": collected,
            "paystack_subaccount_code": odum_sub or tenant_sub or None,
            "status": status,
            "notes": notes,
            "customer_credit_ngn": credit,
        }
    )
    # Alert once: a concurrent delivery that lost the insert race finds the row already there.
    if status == "split_tampered" and recorded:
        report_split_tampering(
            tenant_id=tenant_id,
            gateway_transaction_id=gateway_tx_id,
            billing_ids=billing_ids,
            expected_fee_ngn=expected_fee,
            collected_fee_ngn=collected,
            expected_subaccount_code=odum_sub,
            channel="dva",
        )
    if s1_overflow_ngn > Decimal("0.00") and s1_tenant_settled is not None and recorded:
        _report_s1_split_overflow(
            tenant_id=tenant_id,
            gateway_tx_id=gateway_tx_id,
            billing_ids=billing_ids,
            amount_ngn=amount_ngn,
            tenant_settled_ngn=s1_tenant_settled,
            overflow_ngn=s1_overflow_ngn,
            subaccount_code=tenant_sub,
        )
    if recorded is None:
        stored = repo.get_fee_ledger_for_transfer(gateway_tx_id)
        if stored and stored.get("customer_credit_ngn") is not None:
            return _restore_dva_credit_from_ledger(stored)
    return _DvaCredit(
        credit_ngn=credit,
        unquoted_fee_ngn=unquoted_fee,
        hold_reason=hold_reason,
        suppress_auto_release=status == "split_tampered",
        collected_fee_ngn=collected,
        billed_fee_ngn=expected_fee if status == "billed_to_tenant" else Decimal("0.00"),
    )


@dataclass(frozen=True)
class _DvaTransfer:
    """One delivery of a DVA transfer, as the payment loops need it."""

    dva_row: dict[str, Any]
    gateway_tx_id: str
    payment_reference: str
    credit_ngn: Decimal
    suppress_auto_release: bool
    request_id: str

    @property
    def tenant_id(self) -> str:
        return str(self.dva_row["tenant_id"])

    def unrecorded_ngn(self) -> Decimal:
        """The part of the credit not yet paid onto an invoice or held."""
        return self.credit_ngn - repo.dva_transfer_recorded_ngn(self.tenant_id, self.gateway_tx_id)

    def pay(self, billing_id: str, amount_ngn: Decimal, tx_suffix: str, *, overpayment_choice: str | None = None) -> Any:
        """Pay ``amount_ngn`` of the transfer onto one invoice; None when this part was already recorded."""
        return process_webhook_payment(
            tenant_id=self.tenant_id,
            billing_id=billing_id,
            amount_ngn=amount_ngn,
            payment_method="paystack",
            payment_reference=self.payment_reference,
            gateway_transaction_id=f"{self.gateway_tx_id}{tx_suffix}",
            request_id=self.request_id,
            suppress_auto_release=self.suppress_auto_release,
            notify=False,
            overpayment_choice=overpayment_choice,
        )


def _pay_quoted_invoices(
    transfer: _DvaTransfer, billing_ids: list[str], applied: list[dict[str, Any]], refusals: list[str]
) -> bool:
    """Pay a quote's invoices in order, each up to its balance; return whether any of them took part of the transfer.

    Payment ids are ``<tx>`` then ``<tx>:<n>`` by position, so a redelivery meets the same ids. An invoice that refuses
    (cancelled meanwhile, or its debt carried over) is skipped; what the quote cannot use goes on to the oldest
    invoices. Change under ``_DVA_DUST_NGN`` rides on the last quoted invoice rather than paying another.
    """
    touched = False
    for idx, b_id in enumerate(billing_ids):
        remaining = transfer.unrecorded_ngn()
        if remaining <= 0:
            break
        billing = repo.get_billing_by_id(transfer.tenant_id, b_id)
        if not billing:
            continue
        bal = Decimal(str(billing["balance_ngn"]))
        if bal <= 0:
            continue
        last = idx == len(billing_ids) - 1
        amount = remaining if last and remaining - bal <= _DVA_DUST_NGN else min(remaining, bal)
        try:
            res = transfer.pay(b_id, amount, "" if idx == 0 else f":{idx}")
        except BusinessRuleViolationError as exc:
            logger.warning("DVA payment %s refused by billing %s: %s", transfer.gateway_tx_id, b_id, exc.message)
            refusals.append(exc.message)
            continue
        touched = True
        if res is not None:
            applied.append(res)
    return touched


def _pay_oldest_invoices(transfer: _DvaTransfer, applied: list[dict[str, Any]], refusals: list[str]) -> None:
    """Pay what is left of the transfer onto the customer's oldest unpaid invoices (owner decision JD-1).

    Each takes up to its balance; the last takes whatever remains, so a surplus becomes an overpayment refund that
    defaults to credit on the next invoice. Payment ids are ``<tx>:<billing id>``: one per invoice per transfer, so a
    redelivery cannot pay an invoice twice from the same transfer.
    """
    invoices = repo.list_payable_invoices_oldest_first(transfer.tenant_id, str(transfer.dva_row["customer_id"]))
    for idx, invoice in enumerate(invoices):
        remaining = transfer.unrecorded_ngn()
        if remaining <= _DVA_DUST_NGN:
            return
        last = idx == len(invoices) - 1
        amount = remaining if last else min(remaining, Decimal(str(invoice["balance_ngn"])))
        try:
            res = transfer.pay(invoice["id"], amount, f":{invoice['id']}", overpayment_choice="credit_next_shipment")
        except BusinessRuleViolationError as exc:
            logger.warning("DVA payment %s refused by billing %s: %s", transfer.gateway_tx_id, invoice["id"], exc.message)
            refusals.append(exc.message)
            continue
        if res is not None:
            applied.append(res)


def _report_dva_credit(tenant_id: str, payment: dict[str, Any], credit_ngn: Decimal, payment_reference: str) -> None:
    """Tell Finance staff that part of a bank transfer became customer credit (an overpayment refund to review)."""
    invoice = str(payment.get("invoice_number") or "the last invoice")
    for role in ("accounting_staff", "finance_manager"):
        notify_staff(
            tenant_id=tenant_id,
            event_type="dva_transfer_credit",
            entity_type="billing",
            entity_id=str(payment["billing_id"]),
            title=f"NGN {credit_ngn:,.2f} of a bank transfer became credit",
            body=(
                f"A transfer (ref {payment_reference}) paid every unpaid invoice; NGN {credit_ngn:,.2f} over {invoice} is "
                "an overpayment refund set to credit the customer's next invoice. Review it under Refunds."
            ),
            target_role=role,
        )


def _settle_dva_quote(
    tenant_id: str,
    dva_row: dict[str, Any],
    billing_ids: list[str],
    *,
    fully_paid: bool,
    remaining_fee_ngn: Decimal = Decimal("0.00"),
) -> None:
    """After a quoted transfer: close the quote, or keep it open for what is still owed, and route the account home.

    A full transfer closes the quote. A partial one keeps the quote open for whichever quoted invoices are still
    payable (skipping settled, cancelled, waived, or carried-over invoices), carrying forward ``remaining_fee_ngn``
    when the verification fee was not yet collected (S1) or applies to every transfer (E1 standing split). Either way
    an ODUM-managed quote's flat split comes off.
    """
    dva_id = str(dva_row["id"])
    try:
        remaining: list[tuple[str, Decimal]] = []
        if not fully_paid:
            for b_id in billing_ids:
                billing = repo.get_billing_by_id(tenant_id, b_id)
                if not billing:
                    continue
                if str(billing.get("status") or "") in {"cancelled", "waived"}:
                    continue
                if repo.get_carryover_target(tenant_id, b_id) is not None:
                    continue
                bal = Decimal(str(billing["balance_ngn"]))
                if bal > 0:
                    remaining.append((b_id, bal))
        left = sum((bal for _, bal in remaining), Decimal("0.00"))
        if fully_paid or left <= Decimal("1.00"):
            repo.clear_customer_dva_quote(tenant_id, dva_id)
        else:
            repo.keep_customer_dva_quote_remaining(tenant_id, dva_id, [b for b, _ in remaining], left, fee_ngn=remaining_fee_ngn)
    except Exception:
        logger.exception("Failed to settle the pending quote on DVA %s", dva_id)
    _route_dva_to_tenant(tenant_id, dva_row)


def _route_dva_to_tenant(tenant_id: str, dva_row: dict[str, Any]) -> None:
    """Point an ODUM-managed DVA back at the tenant's subaccount once its quote's split has done its job.

    A quote attaches a flat split that pays the tenant the quoted invoice subtotal and keeps the rest for ODUM. Left
    attached, every later transfer was split the same way: the tenant got the old subtotal and ODUM the remainder,
    while the fee ledger recorded no fee (journey audit CU-01). An ODUM-managed DVA is created with no split, so simply
    removing it would settle everything to ODUM; it is routed to the tenant's subaccount instead. The next quote
    attaches a fresh split. Enterprise (BYO Paystack) accounts keep ODUM's standing split, so they are left alone.
    """
    if str(dva_row.get("provider_mode")) != "odum_managed" or not dva_row.get("active_split_code"):
        return
    from shared.observability import record_failure

    from . import paystack

    dva_id = str(dva_row["id"])
    try:
        ps_cfg = repo.get_tenant_paystack_config(tenant_id) or {}
        subaccount = str(ps_cfg.get("subaccount_code") or "")
        secret_key = paystack.get_platform_paystack_secret()
        if not subaccount or not secret_key:
            logger.warning("DVA %s keeps its quote split: no tenant subaccount or platform key to route it to", dva_id)
            record_failure("dva_split_detach")
            return
        paystack.attach_dva_split(secret_key, account_number=str(dva_row["account_number"]), subaccount=subaccount)
        repo.clear_customer_dva_split(tenant_id, dva_id)
    except Exception:
        # The money already arrived; a failed re-route only matters for the next unquoted transfer, which is held and
        # alerted on anyway. The next quote attaches a fresh split regardless.
        logger.exception("Failed to route DVA %s back to the tenant subaccount", dva_id)
        record_failure("dva_split_detach")


def _hold_unapplied_dva_receipt(
    dva_row: dict[str, Any],
    *,
    gateway_tx_id: str,
    payment_reference: str,
    amount_ngn: Decimal,
    reason: str,
    detail: str,
    billing_id: str | None = None,
) -> None:
    """Keep a DVA transfer that could not go on an invoice, and tell Nigeria staff and the tenant admin.

    A redelivered webhook neither holds the money twice (unique per transfer) nor alerts twice.
    """
    tenant_id = str(dva_row["tenant_id"])
    held = repo.insert_dva_unapplied_receipt(
        tenant_id,
        {
            "customer_id": str(dva_row["customer_id"]),
            "virtual_account_id": str(dva_row["id"]) if dva_row.get("id") else None,
            "gateway_transaction_id": gateway_tx_id,
            "payment_reference": payment_reference,
            "amount_ngn": amount_ngn,
            "reason": reason,
            "detail": detail,
        },
    )
    if held is None:
        return
    logger.warning("DVA payment %s held unapplied for tenant=%s: reason=%s", gateway_tx_id, tenant_id, reason)
    from shared.staff_notifications import notify_staff

    entity_type, entity_id = ("billing", billing_id) if billing_id else ("customer", str(dva_row["customer_id"]))
    for role in ("accounting_staff", "finance_manager", "tenant_admin"):
        try:
            notify_staff(
                tenant_id=tenant_id,
                event_type="webhook_payment_unapplied",
                entity_type=entity_type,
                entity_id=entity_id,
                title="Bank transfer received but not applied",
                body=(
                    f"A DVA transfer of NGN {amount_ngn:,.2f} (ref {payment_reference}) could not be put on an invoice: "
                    f"{detail} Apply it by recording the payment on the right invoice, or return it."
                ),
                target_role=role,
            )
        except Exception:
            logger.exception("Failed to notify %s of unapplied DVA payment %s", role, gateway_tx_id)


# ---------------------------------------------------------------------------
# Credit release requests (Phase 1, TC-03, D2 / D3)
# ---------------------------------------------------------------------------


def _fmt_credit_request(row: dict[str, Any]) -> dict[str, Any]:
    def _iso(v: Any) -> str | None:
        if v is None:
            return None
        return v.isoformat() if hasattr(v, "isoformat") else str(v)

    return {
        "id": str(row["id"]),
        "billing_id": str(row["billing_id"]),
        "customer_id": str(row["customer_id"]),
        "customer_name": row.get("customer_name"),
        "invoice_number": row.get("invoice_number"),
        "carton_tags": list(row.get("carton_tags") or []),
        "packages_released": row.get("packages_released"),
        "package_unit": row.get("package_unit"),
        "warehouse_id": str(row["warehouse_id"]) if row.get("warehouse_id") else None,
        "physical_document_number": row.get("physical_document_number"),
        "packing_list_invoice_numbers": list(row.get("packing_list_invoice_numbers") or []),
        "due_date": _iso(row.get("due_date")),
        "amount_ngn": str(row.get("amount_ngn") or "0"),
        "customer_credit_limit_ngn": (
            str(row["customer_credit_limit_ngn"]) if row.get("customer_credit_limit_ngn") is not None else None
        ),
        "customer_current_exposure_ngn": str(row.get("customer_current_exposure_ngn") or "0"),
        "exceeds_credit_limit": bool(row.get("exceeds_credit_limit")),
        "reason": row.get("reason") or "",
        "requested_by": str(row["requested_by"]) if row.get("requested_by") else None,
        "requested_by_name": row.get("requested_by_name"),
        "status": row.get("status"),
        "decided_by": str(row["decided_by"]) if row.get("decided_by") else None,
        "decided_by_name": row.get("decided_by_name"),
        "decided_at": _iso(row.get("decided_at")),
        "decision_notes": row.get("decision_notes"),
        "release_note_id": str(row["release_note_id"]) if row.get("release_note_id") else None,
        "created_at": _iso(row.get("created_at")),
        "updated_at": _iso(row.get("updated_at")),
    }


def create_credit_release_request(
    tenant_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Staff request to release goods on credit; waits in the tenant admin Approvals inbox."""
    from datetime import timedelta

    from shared.staff_notifications import notify_staff
    from shared.tenant_policies import resolve_policy_for_date

    billing = repo.get_billing_by_id(tenant_id, req.billing_id)
    if not billing:
        raise ResourceNotFoundError("billing", req.billing_id)
    if billing.get("status") == "cancelled":
        raise BusinessRuleViolationError(
            "Cannot request a credit release for a cancelled invoice.",
            rule_id="BILLING_CANCELLED",
        )

    outstanding = Decimal(str(billing.get("balance_ngn") or "0"))
    if outstanding <= Decimal("0.01"):
        raise BusinessRuleViolationError(
            "Invoice has no unpaid balance — generate a standard release note instead.",
            rule_id="NO_OUTSTANDING_BALANCE",
        )

    carton_tags = list(dict.fromkeys(req.carton_tags))
    is_count_based = not carton_tags and req.packages_released is not None
    if not is_count_based:
        approved_tags = repo.get_approved_carton_tags_for_billing(
            tenant_id, str(billing["customer_id"]), str(billing["container_id"])
        )
        if approved_tags:
            unknown_tags = set(carton_tags) - set(approved_tags)
            if unknown_tags:
                raise BusinessRuleViolationError(
                    f"Carton tags not found on approved packing lists for this invoice: {', '.join(sorted(unknown_tags))}",
                    rule_id="INVALID_CARTON_TAGS",
                )

    customer_id = str(billing["customer_id"])
    snap = repo.get_customer_credit_snapshot(tenant_id, customer_id)
    defaults = resolve_policy_for_date(tenant_id, "credit_defaults")
    default_limit = Decimal(str(defaults.get("default_credit_limit_ngn", 0)))
    default_terms = int(defaults.get("default_credit_terms_days", 14))

    effective_limit = Decimal(str(snap["credit_limit_ngn"])) if snap.get("credit_limit_ngn") is not None else default_limit
    effective_terms = int(snap["credit_terms_days"]) if snap.get("credit_terms_days") is not None else default_terms
    current_exposure = Decimal(str(snap.get("unpaid_billing_ngn") or "0")) + Decimal(str(snap.get("active_carryover_ngn") or "0"))
    exceeds_limit = current_exposure > effective_limit

    due_date = req.due_date
    if due_date is None and effective_terms > 0:
        due_date = datetime.now(UTC).date() + timedelta(days=effective_terms)

    created_row = repo.create_credit_release_request(
        tenant_id,
        {
            "tenant_id": tenant_id,
            "billing_id": req.billing_id,
            "customer_id": customer_id,
            "carton_tags": carton_tags,
            "packages_released": req.packages_released if is_count_based else None,
            "package_unit": req.package_unit if is_count_based else None,
            "warehouse_id": req.warehouse_id,
            "physical_document_number": req.physical_document_number,
            "packing_list_invoice_numbers": list(req.packing_list_invoice_numbers or []),
            "due_date": due_date,
            "amount_ngn": outstanding,
            "customer_credit_limit_ngn": effective_limit,
            "customer_current_exposure_ngn": current_exposure,
            "exceeds_credit_limit": exceeds_limit,
            "reason": req.reason.strip(),
            "requested_by": actor_id,
        },
    )
    if created_row is None:
        raise RuntimeError("create_credit_release_request returned None unexpectedly")

    log_audit(
        tenant_id=tenant_id,
        entity_type="credit_release_request",
        entity_id=str(created_row["id"]),
        action="CREATE",
        actor_id=actor_id,
        actor_role=str(ctx.role) if ctx else "nigeria_office_staff",
        after_state={
            "billing_id": req.billing_id,
            "customer_id": customer_id,
            "amount_ngn": str(outstanding),
            "customer_credit_limit_ngn": str(effective_limit),
            "customer_current_exposure_ngn": str(current_exposure),
            "exceeds_credit_limit": exceeds_limit,
            "reason": req.reason.strip(),
        },
        ip_address=ip_address,
    )

    for role in ("tenant_admin", "finance_manager"):
        try:
            notify_staff(
                tenant_id=tenant_id,
                event_type="credit_release_requested",
                entity_type="credit_release_request",
                entity_id=str(created_row["id"]),
                title="Credit release approval requested",
                body=(
                    f"{snap.get('customer_name') or 'Customer'} — ₦{outstanding:,.2f} unpaid"
                    + (" (exceeds credit limit — tenant admin required)" if exceeds_limit else "")
                ),
                target_role=role,
            )
        except Exception as exc:
            logger.warning("Failed to notify %s of credit release request %s: %s", role, created_row["id"], exc)

    hydrated = repo.get_credit_release_request_by_id(tenant_id, str(created_row["id"])) or created_row
    return _fmt_credit_request(hydrated)


def list_credit_release_requests(
    tenant_id: str,
    *,
    status: str | None = None,
    billing_id: str | None = None,
) -> list[dict[str, Any]]:
    rows = repo.list_credit_release_requests(tenant_id, status=status, billing_id=billing_id)
    return [_fmt_credit_request(r) for r in rows]


def approve_credit_release_request(
    tenant_id: str,
    credit_request_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Approve a pending credit release request and create the release note.

    ``finance_manager`` may approve requests within the customer's admin-set credit
    limit and may not self-approve. Over-limit requests always require ``tenant_admin``.
    """
    from shared.exceptions import SelfApprovalForbiddenError
    from shared.staff_notifications import notify_staff

    from .models import GenerateReleaseNoteRequest

    if ctx is not None and not ctx.has_role(UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER):
        raise InsufficientPermissionsError(action="approve_credit_release", required_role="finance_manager")

    existing = repo.get_credit_release_request_by_id(tenant_id, credit_request_id)
    if not existing:
        raise ResourceNotFoundError("credit_release_request", credit_request_id)
    if existing.get("status") != "pending":
        raise IllegalTransitionError(
            entity="credit_release_request",
            current_state=str(existing.get("status")),
            requested_state="approved",
            allowed=["pending"],
        )

    notes = (req.decision_notes or "").strip() or existing.get("reason") or "Approved via Approvals inbox"
    is_admin = ctx is None or ctx.has_role(UserRole.TENANT_ADMIN)
    self_approved = bool(existing.get("requested_by") and str(existing["requested_by"]) == str(actor_id))
    if self_approved and not is_admin:
        raise SelfApprovalForbiddenError()
    if bool(existing.get("exceeds_credit_limit")) and not is_admin:
        raise InsufficientPermissionsError("Over-limit credit release request requires tenant_admin approval.")

    gen_req = GenerateReleaseNoteRequest(
        billing_id=str(existing["billing_id"]),
        carton_tags=list(existing.get("carton_tags") or []),
        packages_released=existing.get("packages_released"),
        package_unit=existing.get("package_unit"),
        release_with_outstanding=True,
        approval_notes=notes,
        warehouse_id=str(existing["warehouse_id"]) if existing.get("warehouse_id") else None,
        physical_document_number=existing.get("physical_document_number"),
        due_date=existing.get("due_date"),
        packing_list_invoice_numbers=list(existing.get("packing_list_invoice_numbers") or []),
    )

    # Run generate_release_note first: it does PLATFORM-scoped tenant lookup before
    # opening its own tenant_transaction and locks the billing row FOR UPDATE,
    # preventing duplicate tags or over-release if two approvers click concurrently.
    release_note = generate_release_note(
        tenant_id,
        gen_req,
        actor_id=actor_id,
        ctx=ctx,
        request_id=request_id,
        ip_address=ip_address,
    )
    decided = repo.decide_credit_release_request(
        tenant_id,
        credit_request_id,
        new_status="approved",
        decided_by=actor_id,
        decision_notes=notes,
        release_note_id=str(release_note["id"]),
    )
    if decided is None:
        raise IllegalTransitionError(
            entity="credit_release_request",
            current_state="already decided",
            requested_state="approved",
            allowed=["pending"],
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="credit_release_request",
        entity_id=credit_request_id,
        action="STATUS_CHANGE",
        actor_id=actor_id,
        actor_role=str(ctx.role) if ctx else "tenant_admin",
        before_state={"status": "pending"},
        after_state={
            "status": "approved",
            "release_note_id": str(release_note["id"]),
            "decision_notes": notes,
            "self_approved": self_approved,
            "exceeds_credit_limit": bool(existing.get("exceeds_credit_limit")),
        },
        ip_address=ip_address,
    )

    for role in ("nigeria_office_staff", "accounting_staff"):
        try:
            notify_staff(
                tenant_id=tenant_id,
                event_type="credit_release_approved",
                entity_type="release_note",
                entity_id=str(release_note["id"]),
                title="Credit release approved",
                body=f"Release note {release_note.get('reference_number') or release_note['id']} has been issued.",
                target_role=role,
            )
        except Exception as exc:
            logger.warning("Failed to notify %s of credit release approval %s: %s", role, credit_request_id, exc)

    hydrated = repo.get_credit_release_request_by_id(tenant_id, credit_request_id) or decided
    return {
        "credit_request": _fmt_credit_request(hydrated),
        "release_note": release_note,
    }


def reject_credit_release_request(
    tenant_id: str,
    credit_request_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Reject a pending credit release request (tenant_admin or finance_manager) with a required reason."""
    from shared.staff_notifications import notify_staff

    if ctx is not None and not ctx.has_role(UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER):
        raise InsufficientPermissionsError(action="reject_credit_release", required_role="finance_manager")

    notes = (req.decision_notes or "").strip()
    if not notes:
        raise BusinessRuleViolationError(
            "A rejection reason (decision_notes) is required.",
            rule_id="REJECTION_REASON_REQUIRED",
        )

    existing = repo.get_credit_release_request_by_id(tenant_id, credit_request_id)
    if not existing:
        raise ResourceNotFoundError("credit_release_request", credit_request_id)
    if existing.get("status") != "pending":
        raise IllegalTransitionError(
            entity="credit_release_request",
            current_state=str(existing.get("status")),
            requested_state="rejected",
            allowed=["pending"],
        )

    decided = repo.decide_credit_release_request(
        tenant_id,
        credit_request_id,
        new_status="rejected",
        decided_by=actor_id,
        decision_notes=notes,
    )
    if decided is None:
        raise IllegalTransitionError(
            entity="credit_release_request",
            current_state="already decided",
            requested_state="rejected",
            allowed=["pending"],
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="credit_release_request",
        entity_id=credit_request_id,
        action="STATUS_CHANGE",
        actor_id=actor_id,
        actor_role=str(ctx.role) if ctx else "tenant_admin",
        before_state={"status": "pending"},
        after_state={"status": "rejected", "decision_notes": notes},
        ip_address=ip_address,
    )

    for role in ("nigeria_office_staff", "accounting_staff"):
        try:
            notify_staff(
                tenant_id=tenant_id,
                event_type="credit_release_rejected",
                entity_type="credit_release_request",
                entity_id=credit_request_id,
                title="Credit release request rejected",
                body=f"Reason: {notes}",
                target_role=role,
            )
        except Exception as exc:
            logger.warning("Failed to notify %s of credit release rejection %s: %s", role, credit_request_id, exc)

    hydrated = repo.get_credit_release_request_by_id(tenant_id, credit_request_id) or decided
    return _fmt_credit_request(hydrated)
