"""Finance Reconciliation & Payment Reversals service logic (Phase 2).

Covers:
  - Cross-invoice customer payment claims queue (`GET /v1/payments/claims`)
  - Unapplied DVA receipt queue & resolution (`GET/POST/PATCH /v1/payments/unapplied-receipts*`)
  - Maker-checker audited payment reversals (`POST /v1/payments/{id}/reversal-requests`,
    `GET /v1/payments/reversal-requests`, `PATCH .../approve|reject`)
"""

import logging
from decimal import Decimal
from typing import Any

from shared.audit import log_audit
from shared.customer_notifications import notify_customer
from shared.db import tenant_transaction
from shared.events import publish_event
from shared.exceptions import (
    BusinessRuleViolationError,
    DuplicateResourceError,
    IllegalTransitionError,
    ResourceNotFoundError,
    SelfApprovalForbiddenError,
)
from shared.period_lock import assert_period_open
from shared.staff_notifications import notify_staff
from shared.tenant_context import UserRole

from . import repository as repo
from . import service as payment_service
from .models import (
    AllocateUnappliedReceiptRequest,
    ConfirmPaymentRequest,
    CreatePaymentReversalRequest,
    DismissUnappliedReceiptRequest,
    RefundUnappliedReceiptRequest,
    RejectPaymentReversalRequest,
)

logger = logging.getLogger(__name__)

_PAYMENT_TOLERANCE = Decimal("1.00")
_VALID_CLAIM_STATUSES = frozenset({"pending", "confirmed", "rejected"})
_VALID_UNAPPLIED_STATUSES = frozenset({"open", "allocated", "refunded", "dismissed", "resolved"})
_VALID_REVERSAL_STATUSES = frozenset({"pending_approval", "approved", "rejected"})


# ---------------------------------------------------------------------------
# Cross-invoice payment claims queue
# ---------------------------------------------------------------------------


def list_all_payment_claims(
    tenant_id: str,
    filters: dict[str, Any],
    limit: int = 50,
    cursor: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Return cursor-paginated customer payment claims across all invoices."""
    clean_filters: dict[str, Any] = {}
    status = filters.get("status")
    if status:
        if status not in _VALID_CLAIM_STATUSES:
            raise BusinessRuleViolationError(
                f"Invalid claim status filter '{status}'.",
                rule_id="INVALID_STATUS_FILTER",
            )
        clean_filters["status"] = status
    if filters.get("customer_id"):
        clean_filters["customer_id"] = filters["customer_id"]
    if filters.get("billing_id"):
        clean_filters["billing_id"] = filters["billing_id"]
    return repo.list_all_payment_claims(tenant_id, clean_filters, limit=limit, cursor=cursor)


# ---------------------------------------------------------------------------
# Unapplied DVA receipts
# ---------------------------------------------------------------------------


def list_unapplied_receipts(
    tenant_id: str,
    filters: dict[str, Any],
    limit: int = 50,
    cursor: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Return cursor-paginated DVA unapplied receipts for Finance triage."""
    clean_filters: dict[str, Any] = {}
    status = filters.get("status")
    if status:
        if status not in _VALID_UNAPPLIED_STATUSES:
            raise BusinessRuleViolationError(
                f"Invalid unapplied receipt status filter '{status}'.",
                rule_id="INVALID_STATUS_FILTER",
            )
        clean_filters["status"] = status
    if filters.get("customer_id"):
        clean_filters["customer_id"] = filters["customer_id"]
    return repo.list_dva_unapplied_receipts(tenant_id, clean_filters, limit=limit, cursor=cursor)


def allocate_unapplied_receipt(
    tenant_id: str,
    receipt_id: str,
    req: AllocateUnappliedReceiptRequest,
    *,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Atomically allocate an open unapplied DVA receipt to an invoice belonging to the same customer."""
    receipt = repo.get_dva_unapplied_receipt_by_id(tenant_id, receipt_id)
    if receipt is None:
        raise ResourceNotFoundError("dva_unapplied_receipt", receipt_id)
    if receipt["status"] != "open":
        raise IllegalTransitionError(
            "dva_unapplied_receipt",
            str(receipt["status"]),
            "allocated",
            ["allocated", "refunded", "dismissed"],
        )

    billing = repo.get_billing_by_id(tenant_id, req.billing_id)
    if billing is None:
        raise ResourceNotFoundError("billing", req.billing_id)
    if str(billing["customer_id"]) != str(receipt["customer_id"]):
        raise BusinessRuleViolationError(
            "Target invoice does not belong to the customer who made this transfer.",
            rule_id="CUSTOMER_MISMATCH",
        )

    # Resolve PLATFORM-scoped tenant_short before entering tenant_transaction.
    tenant_short = repo.get_tenant_short(tenant_id)
    amount_ngn = Decimal(str(receipt["amount_ngn"]))
    reference = str(receipt.get("payment_reference") or receipt["gateway_transaction_id"])[:100]
    confirm_req = ConfirmPaymentRequest(
        amount_ngn=amount_ngn,
        payment_method="paystack",
        payment_reference=reference,
    )

    with tenant_transaction(tenant_id):
        locked = repo.lock_dva_unapplied_receipt(tenant_id, receipt_id)
        if locked is None:
            raise ResourceNotFoundError("dva_unapplied_receipt", receipt_id)
        if locked["status"] != "open":
            raise IllegalTransitionError(
                "dva_unapplied_receipt",
                str(locked["status"]),
                "allocated",
                ["allocated", "refunded", "dismissed"],
            )

        payment_result = payment_service.confirm_payment(
            tenant_id,
            req.billing_id,
            confirm_req,
            actor_id=ctx.user_id,
            ctx=ctx,
            request_id=request_id,
            ip_address=ip_address,
            _tenant_short=tenant_short,
            _defer_side_effects=True,
        )

        resolved = repo.resolve_dva_unapplied_receipt(
            tenant_id,
            receipt_id,
            status="allocated",
            resolved_by=ctx.user_id,
            resolution_note=req.notes or f"Allocated to invoice {billing.get('invoice_number') or req.billing_id}",
            allocated_billing_id=req.billing_id,
            allocated_payment_id=payment_result["payment_id"],
        )
        if resolved is None:
            raise IllegalTransitionError(
                "dva_unapplied_receipt",
                str(locked["status"]),
                "allocated",
                ["allocated", "refunded", "dismissed"],
            )

    publish_event(
        source="logistics.payment_release",
        detail_type="PaymentConfirmed",
        tenant_id=tenant_id,
        payload={
            "payment_id": payment_result["payment_id"],
            "billing_id": req.billing_id,
            "amount_ngn": str(amount_ngn),
            "new_status": payment_result["new_payment_status"],
            "source": "dva_unapplied_receipt",
            "unapplied_receipt_id": receipt_id,
        },
        request_id=request_id,
    )
    log_audit(
        tenant_id=tenant_id,
        entity_type="dva_unapplied_receipt",
        entity_id=receipt_id,
        action="STATUS_CHANGE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"status": "open"},
        after_state={
            "status": "allocated",
            "allocated_billing_id": req.billing_id,
            "allocated_payment_id": payment_result["payment_id"],
            "amount_ngn": str(amount_ngn),
        },
        ip_address=ip_address,
    )
    try:
        invoice_num = str(billing.get("invoice_number") or req.billing_id)
        notify_customer(
            tenant_id=tenant_id,
            customer_id=str(receipt["customer_id"]),
            event_type="payment_claim_confirmed",
            request_id=request_id,
            template_data={
                "invoice_number": invoice_num,
                "amount_ngn": f"{amount_ngn:,.2f}",
                "new_status": payment_result["new_payment_status"],
            },
            bell_title=f"Payment applied to {invoice_num}",
            bell_body=f"Your transfer of NGN {amount_ngn:,.2f} has been applied to invoice {invoice_num}.",
            entity_type="billing",
            entity_id=req.billing_id,
        )
    except Exception:
        logger.warning("Failed to notify customer after allocating unapplied receipt %s", receipt_id, exc_info=True)

    return {"receipt": resolved, "payment": payment_result}


def refund_unapplied_receipt(
    tenant_id: str,
    receipt_id: str,
    req: RefundUnappliedReceiptRequest,
    *,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Convert an open unapplied DVA receipt into a customer-choice refund request."""
    receipt = repo.get_dva_unapplied_receipt_by_id(tenant_id, receipt_id)
    if receipt is None:
        raise ResourceNotFoundError("dva_unapplied_receipt", receipt_id)
    if receipt["status"] != "open":
        raise IllegalTransitionError(
            "dva_unapplied_receipt",
            str(receipt["status"]),
            "refunded",
            ["allocated", "refunded", "dismissed"],
        )

    amount_ngn = Decimal(str(receipt["amount_ngn"]))
    reason = (
        req.notes
        or f"Refund for unapplied bank transfer ({receipt.get('payment_reference') or receipt['gateway_transaction_id']})"
    )

    with tenant_transaction(tenant_id):
        locked = repo.lock_dva_unapplied_receipt(tenant_id, receipt_id)
        if locked is None:
            raise ResourceNotFoundError("dva_unapplied_receipt", receipt_id)
        if locked["status"] != "open":
            raise IllegalTransitionError(
                "dva_unapplied_receipt",
                str(locked["status"]),
                "refunded",
                ["allocated", "refunded", "dismissed"],
            )
        refund_row = repo.create_unapplied_refund_request(
            tenant_id,
            customer_id=str(locked["customer_id"]),
            amount_ngn=amount_ngn,
            reason=reason,
            requested_by=ctx.user_id,
        )
        resolved = repo.resolve_dva_unapplied_receipt(
            tenant_id,
            receipt_id,
            status="refunded",
            resolved_by=ctx.user_id,
            resolution_note=reason,
            refund_request_id=str(refund_row["id"]),
        )
        if resolved is None:
            raise IllegalTransitionError(
                "dva_unapplied_receipt",
                str(locked["status"]),
                "refunded",
                ["allocated", "refunded", "dismissed"],
            )

    log_audit(
        tenant_id=tenant_id,
        entity_type="dva_unapplied_receipt",
        entity_id=receipt_id,
        action="STATUS_CHANGE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"status": "open"},
        after_state={
            "status": "refunded",
            "refund_request_id": str(refund_row["id"]),
            "amount_ngn": str(amount_ngn),
        },
        ip_address=ip_address,
    )
    log_audit(
        tenant_id=tenant_id,
        entity_type="refund_request",
        entity_id=str(refund_row["id"]),
        action="CREATE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        after_state={
            "refund_type": "overpayment",
            "amount_ngn": str(amount_ngn),
            "source_unapplied_receipt_id": receipt_id,
        },
        ip_address=ip_address,
    )
    try:
        notify_customer(
            tenant_id=tenant_id,
            customer_id=str(receipt["customer_id"]),
            event_type="refund_awaiting_choice",
            request_id=request_id,
            template_data={
                "refund_id": str(refund_row["id"]),
                "amount_ngn": f"{amount_ngn:,.2f}",
            },
            bell_title="Action needed: choose how to receive your refund",
            bell_body=f"A refund of NGN {amount_ngn:,.2f} is ready. Choose account credit or bank transfer.",
            entity_type="refund_request",
            entity_id=str(refund_row["id"]),
        )
    except Exception:
        logger.warning("Failed to notify customer after refunding unapplied receipt %s", receipt_id, exc_info=True)

    return {"receipt": resolved, "refund_request": refund_row}


def dismiss_unapplied_receipt(
    tenant_id: str,
    receipt_id: str,
    req: DismissUnappliedReceiptRequest,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Dismiss an open unapplied DVA receipt with an audited reason (finance_manager / tenant_admin)."""
    existing = repo.get_dva_unapplied_receipt_by_id(tenant_id, receipt_id)
    if existing is None:
        raise ResourceNotFoundError("dva_unapplied_receipt", receipt_id)
    if existing["status"] != "open":
        raise IllegalTransitionError(
            "dva_unapplied_receipt",
            str(existing["status"]),
            "dismissed",
            ["allocated", "refunded", "dismissed"],
        )

    resolved = repo.resolve_dva_unapplied_receipt(
        tenant_id,
        receipt_id,
        status="dismissed",
        resolved_by=ctx.user_id,
        resolution_note=req.reason,
    )
    if resolved is None:
        raise IllegalTransitionError(
            "dva_unapplied_receipt",
            str(existing["status"]),
            "dismissed",
            ["allocated", "refunded", "dismissed"],
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="dva_unapplied_receipt",
        entity_id=receipt_id,
        action="STATUS_CHANGE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"status": "open"},
        after_state={"status": "dismissed", "resolution_note": req.reason},
        ip_address=ip_address,
    )
    return resolved


# ---------------------------------------------------------------------------
# Maker-checker audited payment reversals
# ---------------------------------------------------------------------------


def request_payment_reversal(
    tenant_id: str,
    payment_id: str,
    req: CreatePaymentReversalRequest,
    *,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Create a pending_approval reversal request for a positive payment_record."""
    payment = repo.get_payment_record_by_id(tenant_id, payment_id)
    if payment is None:
        raise ResourceNotFoundError("payment_record", payment_id)

    amount_ngn = Decimal(str(payment["amount_ngn"]))
    if amount_ngn <= Decimal("0") or payment.get("reversal_of_payment_id") is not None:
        raise BusinessRuleViolationError(
            "Reversal entries cannot be reversed again.",
            rule_id="PAYMENT_NOT_REVERSIBLE",
        )

    if repo.has_open_or_approved_reversal(tenant_id, payment_id):
        raise DuplicateResourceError(
            "payment_reversal_request",
            f"payment {payment_id} already has a pending or approved reversal",
        )

    created_req = repo.create_payment_reversal_request(
        tenant_id,
        {
            "payment_record_id": payment_id,
            "billing_id": str(payment["billing_id"]),
            "amount_ngn": amount_ngn,
            "reason": req.reason,
            "requested_by": ctx.user_id,
        },
    )

    log_audit(
        tenant_id=tenant_id,
        entity_type="payment_reversal_request",
        entity_id=str(created_req["id"]),
        action="CREATE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        after_state={
            "payment_record_id": payment_id,
            "billing_id": str(payment["billing_id"]),
            "amount_ngn": str(amount_ngn),
            "reason": req.reason,
        },
        ip_address=ip_address,
    )

    invoice_label = payment.get("invoice_number") or str(payment["billing_id"])
    for target_role in ("finance_manager", "tenant_admin"):
        try:
            notify_staff(
                tenant_id=tenant_id,
                target_role=target_role,
                event_type="payment_reversal_requested",
                title=f"Payment reversal requested ({invoice_label})",
                body=f"Reversal of NGN {amount_ngn:,.2f} requested for invoice {invoice_label}. Pending approval.",
                entity_type="payment_reversal_request",
                entity_id=str(created_req["id"]),
            )
        except Exception:
            logger.warning("Failed to notify %s of payment reversal request %s", target_role, created_req["id"], exc_info=True)

    return created_req


def list_payment_reversals(
    tenant_id: str,
    filters: dict[str, Any],
    limit: int = 50,
    cursor: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Return cursor-paginated payment reversal requests."""
    clean_filters: dict[str, Any] = {}
    status = filters.get("status")
    if status:
        if status not in _VALID_REVERSAL_STATUSES:
            raise BusinessRuleViolationError(
                f"Invalid reversal status filter '{status}'.",
                rule_id="INVALID_STATUS_FILTER",
            )
        clean_filters["status"] = status
    if filters.get("billing_id"):
        clean_filters["billing_id"] = filters["billing_id"]
    if filters.get("payment_record_id"):
        clean_filters["payment_record_id"] = filters["payment_record_id"]
    return repo.list_payment_reversal_requests(tenant_id, clean_filters, limit=limit, cursor=cursor)


def approve_payment_reversal(
    tenant_id: str,
    reversal_id: str,
    *,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Approve a pending payment reversal request with maker-checker SoD and atomic ledger adjustment."""
    assert_period_open(tenant_id)
    existing = repo.get_payment_reversal_request_by_id(tenant_id, reversal_id)
    if existing is None:
        raise ResourceNotFoundError("payment_reversal_request", reversal_id)
    if existing["status"] != "pending_approval":
        raise IllegalTransitionError(
            "payment_reversal_request",
            str(existing["status"]),
            "approved",
            ["approved", "rejected"],
        )

    # Maker-checker SoD: a non-admin Finance Manager cannot approve their own reversal request.
    if not ctx.has_role(UserRole.TENANT_ADMIN) and str(existing["requested_by"]) == str(ctx.user_id):
        raise SelfApprovalForbiddenError(
            "You cannot approve a payment reversal request you submitted. "
            "Ask another finance manager or tenant admin to approve it."
        )

    result = repo.approve_payment_reversal_atomic(
        tenant_id,
        reversal_id,
        approver_id=ctx.user_id,
        tolerance=_PAYMENT_TOLERANCE,
    )
    if result is None:
        raise IllegalTransitionError(
            "payment_reversal_request",
            str(existing["status"]),
            "approved",
            ["approved", "rejected"],
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="payment_reversal_request",
        entity_id=reversal_id,
        action="STATUS_CHANGE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"status": "pending_approval"},
        after_state={
            "status": "approved",
            "reversing_payment_id": str(result["reversing_payment"]["id"]),
            "billing_status": result["billing"]["status"],
            "billing_balance_ngn": result["billing"]["balance_ngn"],
        },
        ip_address=ip_address,
    )
    log_audit(
        tenant_id=tenant_id,
        entity_type="payment_record",
        entity_id=str(result["reversing_payment"]["id"]),
        action="CREATE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        after_state={
            "billing_id": str(existing["billing_id"]),
            "amount_ngn": str(result["reversing_payment"]["amount_ngn"]),
            "reversal_of_payment_id": str(existing["payment_record_id"]),
            "reversal_request_id": reversal_id,
        },
        ip_address=ip_address,
    )
    return result


def reject_payment_reversal(
    tenant_id: str,
    reversal_id: str,
    req: RejectPaymentReversalRequest,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Reject a pending payment reversal request with a mandatory reason."""
    existing = repo.get_payment_reversal_request_by_id(tenant_id, reversal_id)
    if existing is None:
        raise ResourceNotFoundError("payment_reversal_request", reversal_id)
    if existing["status"] != "pending_approval":
        raise IllegalTransitionError(
            "payment_reversal_request",
            str(existing["status"]),
            "rejected",
            ["approved", "rejected"],
        )

    updated = repo.reject_payment_reversal_request(
        tenant_id,
        reversal_id,
        approver_id=ctx.user_id,
        rejection_reason=req.rejection_reason,
    )
    if updated is None:
        raise IllegalTransitionError(
            "payment_reversal_request",
            str(existing["status"]),
            "rejected",
            ["approved", "rejected"],
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="payment_reversal_request",
        entity_id=reversal_id,
        action="STATUS_CHANGE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"status": "pending_approval"},
        after_state={"status": "rejected", "rejection_reason": req.rejection_reason},
        ip_address=ip_address,
    )
    return updated
