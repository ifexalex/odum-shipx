"""Business logic for the Refunds service.

Handles refund request creation (overpayment, CBM correction, damage/loss),
accounts review with debt check, tiered approval with role-based authority,
and credit application to future billing.
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from shared.audit import log_audit
from shared.customer_notifications import notify_customer
from shared.events import publish_event
from shared.exceptions import (
    ApprovalThresholdExceededError,
    BusinessRuleViolationError,
    IllegalTransitionError,
    InsufficientPermissionsError,
    ResourceNotFoundError,
    SelfApprovalForbiddenError,
    ServiceUnavailableError,
)
from shared.fx_rate import get_effective_dollar_rate
from shared.period_lock import assert_period_open
from shared.staff_notifications import notify_staff
from shared.tenant_context import UserRole

from . import repository as repo

logger = logging.getLogger(__name__)

# Threshold for damage_or_loss / missing_item / seized_item: above this requires head_of_finance
# (finance_manager or tenant_admin)
_HOF_THRESHOLD_NGN = Decimal("30000")  # ~$50 USD at typical NGN/USD rates
_COMPENSATION_REFUND_TYPES = frozenset({"damage_or_loss", "missing_item", "seized_item"})
_OVERPAYMENT_SETTLEMENT_TYPES = frozenset({"overpayment", "cbm_correction"})
_REFUND_STAFF_ROLES = (
    UserRole.TENANT_ADMIN,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
)


def _with_joined_refs(source: dict[str, Any], updated: dict[str, Any]) -> dict[str, Any]:
    """Preserve joined display fields (customer_name, invoice_number, claim_reference) across RETURNING * updates."""
    merged = dict(updated)
    for key in (
        "customer_name",
        "invoice_number",
        "claim_reference",
        "missing_item_id",
        "missing_item_tag",
        "seized_item_id",
        "seized_item_tag",
    ):
        if merged.get(key) is None and source.get(key) is not None:
            merged[key] = source[key]
    return merged


# States from which a rejection is allowed
_REJECTABLE_STATES = {"pending_review", "pending_approval", "approved"}
# States in which staff may record or update bank details before disbursement
_BANK_UPDATABLE_STATES = {"pending_review", "pending_approval", "approved"}


def _check_staff_usd_threshold(tenant_id: str, amount_ngn: Decimal) -> None:
    """Enforce tenant_config refund_threshold_usd.staff_limit (fail-closed)."""
    try:
        threshold_cfg = repo.get_refund_threshold_config(tenant_id)
        staff_limit_usd = Decimal(str(threshold_cfg.get("staff_limit", 50)))
        dollar_rate = Decimal(str(get_effective_dollar_rate(tenant_id)["rate"]))
    except Exception as exc:
        logger.error("Could not load refund threshold config for tenant %s: %s", tenant_id, exc)
        raise ServiceUnavailableError("Unable to verify staff approval limit — please retry") from exc

    if (
        not staff_limit_usd.is_finite()
        or staff_limit_usd < Decimal("0")
        or not dollar_rate.is_finite()
        or dollar_rate <= Decimal("0")
    ):
        raise ServiceUnavailableError("Invalid refund approval threshold configuration")

    staff_limit_ngn = staff_limit_usd * dollar_rate
    if amount_ngn > staff_limit_ngn:
        raise ApprovalThresholdExceededError(
            f"Refund of {amount_ngn:.0f} NGN exceeds the staff approval limit "
            f"({staff_limit_usd} USD / {staff_limit_ngn:.0f} NGN). "
            "Escalate to finance_manager or tenant_admin for approval.",
            staff_limit_usd=float(staff_limit_usd),
            staff_limit_ngn=float(staff_limit_ngn),
            dollar_rate=float(dollar_rate),
            amount_ngn=float(amount_ngn),
        )


# ---------------------------------------------------------------------------
# Create refund request
# ---------------------------------------------------------------------------


def create_refund(
    tenant_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Create a new refund request.

    Ground-truth gap found live via e2e testing: this endpoint's own role
    check (_CREATE_ROLES in handler.py) never included CUSTOMER, so
    RefundRequest.tsx's self-service "Request a Refund" flow — reachable
    from every customer's billing page — always 403'd with "Insufficient
    permissions." Behind that, this function would have failed anyway: it
    used req.customer_id unconditionally, but the frontend deliberately
    sends customer_id="" with the comment "Server derives from JWT for
    customer role" — a derivation that never existed here. Both are fixed
    together: the role is now allowed, and a CUSTOMER caller's identity is
    derived from ctx.user_id and verified to actually own the billing
    record being refunded, the same pattern services/claims/service.py
    uses for filing a claim.
    """
    is_customer = ctx.must_scope_to_customer(*_REFUND_STAFF_ROLES)
    if is_customer:
        customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
        if not customer:
            raise ResourceNotFoundError("customer", ctx.user_id)
        customer_id = str(customer["id"])
    else:
        customer_id = req.customer_id

    refund_type = req.refund_type.value if hasattr(req.refund_type, "value") else str(req.refund_type)
    if is_customer:
        if refund_type != "overpayment":
            raise BusinessRuleViolationError(
                "Customers may only submit overpayment refund requests directly",
                rule_id="CUSTOMER_REFUND_TYPE_FORBIDDEN",
            )
        if not req.billing_id:
            raise BusinessRuleViolationError(
                "A billing_id is required for customer refund requests",
                rule_id="BILLING_ID_REQUIRED",
            )

    if req.billing_id:
        billing = repo.get_billing_by_id(tenant_id, req.billing_id)
        if not billing:
            raise ResourceNotFoundError("billing", req.billing_id)
        if str(billing["customer_id"]) != customer_id:
            if is_customer:
                # Without this, a customer could request a refund against any
                # billing record in the tenant by guessing/enumerating ids.
                raise ResourceNotFoundError("billing", req.billing_id)
            raise BusinessRuleViolationError(
                "Billing record does not belong to the specified customer",
                rule_id="BILLING_CUSTOMER_MISMATCH",
            )
        if billing.get("status") in ("cancelled", "waived"):
            raise BusinessRuleViolationError(
                f"Cannot request a refund for a {billing['status']} invoice",
                rule_id="INVALID_BILLING_STATUS",
            )
        # Enforce refundable ceiling when full invoice amounts are present.
        if refund_type == "overpayment" and billing.get("amount_paid_ngn") is not None and billing.get("total_ngn") is not None:
            paid = Decimal(str(billing["amount_paid_ngn"]))
            total = Decimal(str(billing["total_ngn"]))
            overpaid_cap = max(paid - total, Decimal("0"))
            existing_sum = repo.sum_active_refunds_for_billing(tenant_id, req.billing_id, refund_types=("overpayment",))
            if existing_sum + Decimal(str(req.amount_requested_ngn)) > overpaid_cap + Decimal("0.01"):
                raise BusinessRuleViolationError(
                    "Requested overpayment refund exceeds the invoice's refundable overpayment balance",
                    rule_id="REFUND_EXCEEDS_OVERPAYMENT",
                )
        elif refund_type == "cbm_correction" and billing.get("amount_paid_ngn") is not None:
            paid = Decimal(str(billing["amount_paid_ngn"]))
            existing_sum = repo.sum_active_refunds_for_billing(
                tenant_id, req.billing_id, refund_types=("overpayment", "cbm_correction")
            )
            if existing_sum + Decimal(str(req.amount_requested_ngn)) > paid + Decimal("0.01"):
                raise BusinessRuleViolationError(
                    "Requested CBM correction refund exceeds the amount paid on this invoice",
                    rule_id="REFUND_EXCEEDS_PAID_AMOUNT",
                )

    if req.damage_claim_id:
        claim = repo.get_damage_claim_by_id(tenant_id, req.damage_claim_id)
        if not claim:
            raise ResourceNotFoundError("damage_claim", req.damage_claim_id)
        if claim.get("customer_id") is not None and str(claim["customer_id"]) != customer_id:
            if is_customer:
                raise ResourceNotFoundError("damage_claim", req.damage_claim_id)
            raise BusinessRuleViolationError(
                "Damage claim does not belong to the specified customer",
                rule_id="CLAIM_CUSTOMER_MISMATCH",
            )

    customer_choice = None
    if req.customer_choice:
        customer_choice = req.customer_choice.value if hasattr(req.customer_choice, "value") else str(req.customer_choice)

    refund = repo.create_refund_request(
        tenant_id,
        {
            "tenant_id": tenant_id,
            "customer_id": customer_id,
            "billing_id": req.billing_id,
            "damage_claim_id": req.damage_claim_id,
            "refund_type": refund_type,
            "amount_ngn": req.amount_requested_ngn,
            "reason": req.notes or "",
            "status": "pending_review",
            "customer_choice": customer_choice,
            # The choice is recorded when the customer files their own refund, or when staff file one with the choice
            # (and, for a bank refund, the account) the customer gave them. Otherwise the refund waits for the customer's
            # answer (JD-3). Without this, a staff-entered account could be replaced by a later customer answer.
            "customer_choice_at": datetime.now(UTC) if is_customer or customer_choice is not None else None,
            "requested_by": actor_id,
            "bank_name": req.bank_name,
            "account_number": req.account_number,
            "account_name": req.account_name,
        },
    )

    log_audit(
        tenant_id=tenant_id,
        entity_type="refund_request",
        entity_id=str(refund["id"]),
        action="CREATE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        after_state={
            "refund_type": refund_type,
            "amount_ngn": str(req.amount_requested_ngn),
            "status": "pending_review",
            "customer_choice": customer_choice,
            # Masked: the audit log never holds bank details (CLAUDE.md).
            **({"bank_name": req.bank_name, "account_number": "***", "account_name": "***"} if req.account_number else {}),
        },
        ip_address=ip_address,
    )

    return _fmt_refund(refund)


# ---------------------------------------------------------------------------
# List / get
# ---------------------------------------------------------------------------


def list_refunds(
    tenant_id: str,
    ctx: Any,
    filters: dict[str, Any],
    limit: int,
    cursor: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """List refunds, newest first. A customer sees only their own, as a customer may read them (CU-09).

    A customer's ``customer_id`` filter is overridden with their own, never merely checked, so no value they pass reaches
    another customer's refunds. Includes every refund opened for them: automatic overpayment and CBM-correction ones,
    and compensation from a claim, a missing item or a seized item.
    """
    customer_view = ctx.must_scope_to_customer(*_REFUND_STAFF_ROLES)
    if customer_view:
        customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
        if not customer:
            return [], None, False
        filters = {**filters, "customer_id": str(customer["id"])}
    rows, next_cursor, has_more = repo.list_refund_requests(tenant_id, filters, limit, cursor)
    if customer_view:
        return (
            [_customer_view(_fmt_refund(r), wrote_the_reason=str(r.get("requested_by") or "") == ctx.user_id) for r in rows],
            next_cursor,
            has_more,
        )
    return [_fmt_refund(r) for r in rows], next_cursor, has_more


def get_refund(tenant_id: str, refund_id: str, ctx: Any) -> dict[str, Any]:
    refund = repo.get_refund_request_by_id(tenant_id, refund_id)
    if not refund:
        raise ResourceNotFoundError("refund_request", refund_id)

    if ctx.must_scope_to_customer(*_REFUND_STAFF_ROLES):
        customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
        if not customer or str(customer["id"]) != str(refund["customer_id"]):
            # 404 (not 403) so customers cannot enumerate whether another customer's refund ID exists.
            raise ResourceNotFoundError("refund_request", refund_id)
        return _customer_view(_fmt_refund(refund), wrote_the_reason=str(refund.get("requested_by") or "") == ctx.user_id)

    result = _fmt_refund(refund)
    try:
        threshold_cfg = repo.get_refund_threshold_config(tenant_id)
        staff_limit_usd = Decimal(str(threshold_cfg.get("staff_limit", 50)))
        dollar_rate = get_effective_dollar_rate(tenant_id)["rate"]
        staff_limit_ngn = staff_limit_usd * dollar_rate
        amount = Decimal(str(refund["amount_ngn"]))
        result["threshold"] = {
            "staff_limit_usd": float(staff_limit_usd),
            "staff_limit_ngn": float(staff_limit_ngn),
            "dollar_rate": float(dollar_rate),
            "exceeds_staff_limit": amount > staff_limit_ngn,
        }
    except Exception as exc:
        logger.warning("Could not load threshold config for refund %s: %s", refund_id, exc)
        result["threshold"] = None

    customer_id = refund.get("customer_id")
    if customer_id:
        try:
            carryovers = repo.get_outstanding_carryovers_for_customer(tenant_id, str(customer_id))
            unpaid_total = repo.get_unpaid_billing_totals_for_customer(tenant_id, str(customer_id))
            carryover_total = sum((Decimal(str(c["carryover_amount_ngn"])) for c in carryovers), Decimal("0"))
            total_debt = carryover_total + unpaid_total
            result["debt_summary"] = {
                "carryover_total_ngn": str(carryover_total),
                "carryover_count": len(carryovers),
                "unpaid_billing_total_ngn": str(unpaid_total),
                "total_debt_ngn": str(total_debt),
                "has_debt": total_debt > Decimal("0"),
            }
        except Exception as exc:
            logger.warning("Could not load debt summary for refund %s: %s", refund_id, exc)
            result["debt_summary"] = None
    return result


# ---------------------------------------------------------------------------
# The customer completes a refund opened for them (owner decision JD-3)
# ---------------------------------------------------------------------------


def choose_refund(
    tenant_id: str,
    refund_id: str,
    req: Any,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Record how the customer wants a refund opened for them: credit on the next invoice, or their bank account.

    Journey audit CU-05: every refund opens on its own (an overpayment, a CBM correction, a claim's compensation) with
    no way to pay it out, and the customer's own refund form always failed because the automatic refund already used
    the whole overpayment. The customer now answers the refund that exists, once, while staff have not reviewed it.
    Changing it afterwards goes through staff, so a hijacked session cannot redirect a payout unnoticed; the customer
    is also told on their own channels which account was named.

    Raises:
        ResourceNotFoundError: The refund is not this customer's (404, so ids cannot be probed).
        IllegalTransitionError: The refund no longer waits for the customer (chosen already, or reviewed).
    """
    customer = repo.get_customer_by_user_id(tenant_id, ctx.user_id)
    refund = repo.get_refund_request_by_id(tenant_id, refund_id)
    if not customer or not refund or str(refund["customer_id"]) != str(customer["id"]):
        raise ResourceNotFoundError("refund_request", refund_id)
    if not _awaits_customer(refund):
        raise IllegalTransitionError(
            entity="refund_request",
            current_state=refund["status"] if refund["status"] != "pending_review" else "choice_made",
            requested_state="choice_made",
            allowed=["pending_review"],
        )

    choice = req.customer_choice.value if hasattr(req.customer_choice, "value") else str(req.customer_choice)
    to_bank = choice == "immediate_refund"
    updated = repo.record_customer_choice(
        tenant_id,
        refund_id,
        {
            "customer_choice": choice,
            "bank_name": req.bank_name if to_bank else None,
            "account_number": req.account_number if to_bank else None,
            "account_name": req.account_name if to_bank else None,
        },
    )
    if not updated:
        raise IllegalTransitionError(
            entity="refund_request",
            current_state="changed by another request",
            requested_state="choice_made",
            allowed=["pending_review"],
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="refund_request",
        entity_id=refund_id,
        action="CUSTOMER_CHOICE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"customer_choice": refund.get("customer_choice")},
        after_state={
            "customer_choice": choice,
            # Masked: the audit log never holds bank details (CLAUDE.md).
            **({"bank_name": req.bank_name, "account_number": "***", "account_name": "***"} if to_bank else {}),
        },
        ip_address=ip_address,
    )

    amount = _naira(refund["amount_ngn"])
    reference = _refund_label(refund)
    if to_bank:
        ending = str(req.account_number)[-4:]
        notify_customer(
            tenant_id,
            str(customer["id"]),
            "refund_bank_details_received",
            request_id,
            {"amount_ngn": amount, "bank_name": req.bank_name, "account_ending": ending},
            bell_title="Refund details received",
            bell_body=(
                f"NGN {amount} will be paid to your {req.bank_name} account ending {ending} once approved. "
                "If you did not give these details, contact us now."
            ),
            bell_title_zh="已收到退款账户信息",
            bell_body_zh=(
                f"您的退款 NGN {amount} 获批后将转入尾号 {ending} 的 {req.bank_name} 账户。如非您本人提供，请立即联系我们。"
            ),
            entity_type="refund_request",
            entity_id=refund_id,
        )
    for role in ("accounting_staff", "finance_manager"):
        notify_staff(
            tenant_id=tenant_id,
            event_type="refund_choice_received",
            entity_type="refund_request",
            entity_id=refund_id,
            title="Refund ready for review",
            body=(
                f"The customer chose {'a bank transfer' if to_bank else 'credit on their next invoice'} "
                f"for the NGN {amount} refund on {reference}."
            ),
            target_role=role,
        )
    return _customer_view(
        _fmt_refund(_with_joined_refs(refund, updated)),
        wrote_the_reason=str(refund.get("requested_by") or "") == ctx.user_id,
    )


def _awaits_customer(refund: dict[str, Any]) -> bool:
    """Whether the refund still waits for the customer's choice: not reviewed yet, and not chosen yet."""
    return refund.get("status") == "pending_review" and refund.get("customer_choice_at") is None


def _naira(value: Any) -> str:
    return f"{Decimal(str(value or 0)):,.2f}"


def _refund_label(refund: dict[str, Any]) -> str:
    """What the refund is about, in words a customer recognises: its invoice, its claim, or just "your refund"."""
    if refund.get("invoice_number"):
        return f"invoice {refund['invoice_number']}"
    if refund.get("claim_reference"):
        return f"claim {refund['claim_reference']}"
    return "your refund"


def _notify_refund_outcome(tenant_id: str, refund: dict[str, Any], updated: dict[str, Any], request_id: str = "") -> None:
    """Tell the customer what happened to their refund (journey audit CU-09): one message per decision.

    ``refund_approved`` (to be paid to the bank), ``refund_credited`` (credit on the next invoice), ``refund_paid``
    (with the payout reference) and ``refund_rejected`` (with the reason). Never raises.
    """
    status = updated.get("status")
    customer_id = str(refund.get("customer_id") or "")
    if not customer_id:
        return
    amount = _naira(updated.get("amount_approved_ngn") or refund.get("amount_ngn"))
    about = _refund_label(refund)
    if status == "approved":
        event, data, title, body, title_zh, body_zh = (
            "refund_approved",
            {"amount_ngn": amount},
            "Refund approved",
            f"Your refund of NGN {amount} ({about}) was approved. We will tell you when it is paid.",
            "退款已获批准",
            f"您的退款 NGN {amount} 已获批准，转账完成后我们会通知您。",
        )
    elif status == "applied_as_credit":
        event, data, title, body, title_zh, body_zh = (
            "refund_credited",
            {"amount_ngn": amount},
            "Refund added as credit",
            f"NGN {amount} ({about}) is now credit on your account and will come off your next invoice.",
            "退款已存为账户余额",
            f"NGN {amount} 已作为余额存入您的账户，将从您的下一张账单中扣除。",
        )
    elif status == "processed":
        payout = str(updated.get("payout_reference") or "")
        event, data, title, body, title_zh, body_zh = (
            "refund_paid",
            {"amount_ngn": amount, "payout_reference": payout},
            "Refund paid",
            f"Your refund of NGN {amount} ({about}) was paid. Transfer reference: {payout}.",
            "退款已支付",
            f"您的退款 NGN {amount} 已转出。转账参考号：{payout}。",
        )
    elif status == "rejected":
        reason = str(updated.get("rejection_reason") or refund.get("rejection_reason") or "")
        amount = _naira(refund.get("amount_ngn"))
        event, data, title, body, title_zh, body_zh = (
            "refund_rejected",
            {"amount_ngn": amount, "reason": reason},
            "Refund not approved",
            f"Your refund of NGN {amount} ({about}) was not approved. Reason: {reason}",
            "退款未获批准",
            f"您的退款 NGN {amount} 未获批准。原因：{reason}",
        )
    else:
        return
    notify_customer(
        tenant_id,
        customer_id,
        event,
        request_id,
        data,
        bell_title=title,
        bell_body=body,
        bell_title_zh=title_zh,
        bell_body_zh=body_zh,
        entity_type="refund_request",
        entity_id=str(refund["id"]),
    )


def update_bank_details(
    tenant_id: str,
    refund_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Staff-audited update of payout bank details on a pre-processed, non-credit refund.

    Customers answer once via ``choose_refund``; subsequent bank-account changes (or phone-collected
    details before approval) go through this staff endpoint with a mandatory reason, masked audit
    logging, and an out-of-band confirmation to the customer naming the bank and last 4 digits.
    """
    refund = repo.get_refund_request_by_id(tenant_id, refund_id)
    if not refund:
        raise ResourceNotFoundError("refund_request", refund_id)

    if refund["status"] not in _BANK_UPDATABLE_STATES:
        raise IllegalTransitionError(
            entity="refund_request",
            current_state=refund["status"],
            requested_state="bank_details_updated",
            allowed=sorted(_BANK_UPDATABLE_STATES),
        )

    if refund.get("customer_choice") == "credit_next_shipment":
        raise BusinessRuleViolationError(
            "Bank details cannot be set on a refund chosen as customer account credit.",
            rule_id="REFUND_IS_CREDIT",
        )

    was_approved = refund["status"] == "approved"
    if was_approved and not ctx.has_role(UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER):
        raise InsufficientPermissionsError(
            "Bank details are locked after approval; finance_manager or tenant_admin is required to amend and re-approve."
        )

    restore_billing_id: str | None = None
    restore_ngn = Decimal("0")
    refund_type = refund.get("refund_type") or ""
    if was_approved and refund_type in _OVERPAYMENT_SETTLEMENT_TYPES and refund.get("billing_id"):
        restore_billing_id = str(refund["billing_id"])
        if refund.get("settled_billing_ngn") is not None:
            restore_ngn = Decimal(str(refund["settled_billing_ngn"]))
        else:
            restore_ngn = Decimal(str(refund.get("amount_approved_ngn") or refund["amount_ngn"]))

    updated = repo.update_refund_bank_details(
        tenant_id,
        refund_id,
        bank_name=req.bank_name,
        account_number=req.account_number,
        account_name=req.account_name,
        reset_approval=was_approved,
        billing_id=restore_billing_id,
        restore_ngn=restore_ngn if restore_ngn > Decimal("0") else None,
    )
    if not updated:
        raise IllegalTransitionError(
            entity="refund_request",
            current_state="changed by another request",
            requested_state="bank_details_updated",
            allowed=sorted(_BANK_UPDATABLE_STATES),
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="refund_request",
        entity_id=refund_id,
        action="UPDATE_BANK_DETAILS",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={
            "status": refund["status"],
            "bank_name": refund.get("bank_name"),
            "has_bank_details": bool(refund.get("account_number")),
        },
        after_state={
            "status": updated.get("status", refund["status"]),
            "bank_name": req.bank_name,
            "account_number": "***",
            "account_name": "***",
            "reason": req.reason,
            **({"re_approval_required": True} if was_approved else {}),
        },
        ip_address=ip_address,
    )

    if was_approved:
        amount = _naira(refund.get("amount_approved_ngn") or refund.get("amount_ngn"))
        for role in ("tenant_admin", "finance_manager"):
            notify_staff(
                tenant_id=tenant_id,
                event_type="refund_bank_details_changed_post_approval",
                entity_type="refund_request",
                entity_id=refund_id,
                title="Approved refund bank details changed — re-approval required",
                body=(
                    f"Bank details on approved refund of NGN {amount} were changed to {req.bank_name}. "
                    "Approval has been reset to pending_approval."
                ),
                target_role=role,
            )

    customer_id = str(refund.get("customer_id") or "")
    if customer_id:
        amount = _naira(refund.get("amount_approved_ngn") or refund.get("amount_ngn"))
        ending = str(req.account_number)[-4:]
        notify_customer(
            tenant_id,
            customer_id,
            "refund_bank_details_received",
            request_id,
            {"amount_ngn": amount, "bank_name": req.bank_name, "account_ending": ending},
            bell_title="Refund bank details updated",
            bell_body=(
                f"NGN {amount} will be paid to your {req.bank_name} account ending {ending}. "
                "If you did not request this change, contact us now."
            ),
            bell_title_zh="退款收款账户已更新",
            bell_body_zh=(f"您的退款 NGN {amount} 将转入尾号 {ending} 的 {req.bank_name} 账户。如非您本人申请，请立即联系我们。"),
            entity_type="refund_request",
            entity_id=refund_id,
        )

    return _fmt_refund(_with_joined_refs(refund, updated))


# ---------------------------------------------------------------------------
# Accounts review
# ---------------------------------------------------------------------------


def accounts_review(
    tenant_id: str,
    refund_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Accounts team reviews debt and decides whether to advance the refund."""
    refund = repo.get_refund_request_by_id(tenant_id, refund_id)
    if not refund:
        raise ResourceNotFoundError("refund_request", refund_id)

    if refund["status"] != "pending_review":
        raise IllegalTransitionError(
            entity="refund_request",
            current_state=refund["status"],
            requested_state="pending_approval",
            allowed=["pending_review"],
        )

    # Query customer's current debt
    customer_id = str(refund["customer_id"])
    carryovers = repo.get_outstanding_carryovers_for_customer(tenant_id, customer_id)
    unpaid_total = repo.get_unpaid_billing_totals_for_customer(tenant_id, customer_id)
    carryover_total = sum(Decimal(str(c["carryover_amount_ngn"])) for c in carryovers)
    total_debt = carryover_total + unpaid_total
    has_debt = total_debt > Decimal("0")

    if req.debt_check_passed:
        if (
            has_debt
            and (refund.get("customer_choice") or "") != "credit_next_shipment"
            and not ctx.has_role(UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER)
        ):
            raise BusinessRuleViolationError(
                f"Customer has {total_debt:.2f} NGN in outstanding debt; cash refund cannot pass debt check",
                rule_id="CUSTOMER_HAS_OUTSTANDING_DEBT",
            )
        new_status = "pending_approval"
        extra = {
            "has_outstanding_debt": has_debt,
            "outstanding_debt_ngn": total_debt,
            "debt_check_passed": True,
            "debt_check_notes": req.debt_check_notes,
            "reviewed_by": actor_id,
        }
    else:
        new_status = "rejected"
        extra = {
            "has_outstanding_debt": has_debt,
            "outstanding_debt_ngn": total_debt,
            "debt_check_passed": False,
            "debt_check_notes": req.debt_check_notes,
            "reviewed_by": actor_id,
            "rejected_by": actor_id,
            "rejection_reason": req.debt_check_notes,
        }

    updated = repo.update_refund_status(tenant_id, refund_id, new_status, extra=extra, expected_status="pending_review")
    if not updated:
        raise IllegalTransitionError(
            entity="refund_request",
            current_state="changed by another request",
            requested_state=new_status,
            allowed=["pending_review"],
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="refund_request",
        entity_id=refund_id,
        action="STATUS_CHANGE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"status": "pending_review"},
        after_state={"status": new_status, "debt_check_passed": req.debt_check_passed},
        ip_address=ip_address,
    )
    if new_status == "rejected":
        _notify_refund_outcome(tenant_id, refund, updated, request_id)
    elif new_status == "pending_approval":
        amount = _naira(refund.get("amount_ngn"))
        for role in ("finance_manager", "tenant_admin"):
            notify_staff(
                tenant_id=tenant_id,
                event_type="refund_pending_approval",
                entity_type="refund_request",
                entity_id=refund_id,
                title="Refund awaiting approval",
                body=f"Refund of NGN {amount} ({_refund_label(refund)}) passed accounts review and awaits approval.",
                target_role=role,
            )

    return _fmt_refund(_with_joined_refs(refund, updated))


# ---------------------------------------------------------------------------
# Approve
# ---------------------------------------------------------------------------


def approve_refund(
    tenant_id: str,
    refund_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Approve a refund request with role-based authority enforcement."""
    assert_period_open(tenant_id)
    refund = repo.get_refund_request_by_id(tenant_id, refund_id)
    if not refund:
        raise ResourceNotFoundError("refund_request", refund_id)

    if refund["status"] != "pending_approval":
        raise IllegalTransitionError(
            entity="refund_request",
            current_state=refund["status"],
            requested_state="approved",
            allowed=["pending_approval"],
        )

    refund_type = refund.get("refund_type") or ""
    amount_ngn = Decimal(str(refund["amount_ngn"]))
    amount_approved = Decimal(str(req.amount_approved_ngn))

    if amount_approved > amount_ngn:
        raise BusinessRuleViolationError(
            f"Approved amount ({amount_approved:.2f} NGN) cannot exceed requested amount ({amount_ngn:.2f} NGN)",
            rule_id="APPROVED_EXCEEDS_REQUESTED",
        )

    is_admin = ctx.has_role(UserRole.TENANT_ADMIN)
    is_hof = ctx.has_role(UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER)

    # Segregation of duties: non-admin staff cannot approve a refund they raised or reviewed themselves.
    if not is_admin:
        if refund.get("requested_by") and str(refund["requested_by"]) == str(actor_id):
            raise SelfApprovalForbiddenError()
        if refund.get("reviewed_by") and str(refund["reviewed_by"]) == str(actor_id):
            raise SelfApprovalForbiddenError("Reviewer cannot approve the same refund request")

    # Determine required approval level and enforce role
    if refund_type == "cbm_correction":
        required_level = "head_of_finance"
        if not is_hof:
            raise InsufficientPermissionsError(
                "CBM correction refunds require head_of_finance (finance_manager or tenant_admin) approval"
            )
    elif refund_type in _COMPENSATION_REFUND_TYPES and max(amount_ngn, amount_approved) > _HOF_THRESHOLD_NGN:
        required_level = "head_of_finance"
        if not is_hof:
            raise InsufficientPermissionsError(
                f"Compensation refunds above {_HOF_THRESHOLD_NGN} NGN require head_of_finance "
                "(finance_manager or tenant_admin) approval"
            )
    else:
        # overpayment or small compensation — manager level, subject to USD threshold
        required_level = "manager"

    # Enforce refund_threshold_usd.staff_limit for callers below Head of Finance (fail-closed)
    # against max(requested, approved) so splitting/reducing cannot bypass the limit.
    if not is_hof:
        _check_staff_usd_threshold(tenant_id, max(amount_ngn, amount_approved))

    # Resolve settlement mode: explicit approval choice overrides default; credit moves
    # straight to applied_as_credit (immediately usable on future invoices), whereas
    # bank payouts move to approved so finance records the transfer reference on disbursement.
    req_choice = getattr(req, "customer_choice", None)
    if isinstance(req_choice, str) and req_choice in ("immediate_refund", "credit_next_shipment"):
        customer_choice = req_choice
    else:
        customer_choice = refund.get("customer_choice") or "immediate_refund"
    final_status = "applied_as_credit" if customer_choice == "credit_next_shipment" else "approved"

    # A bank payout cannot be approved without bank details — approval immediately settles any linked
    # overpaid invoice and notifies the customer that funds will go to the account they provided.
    if customer_choice == "immediate_refund" and not (
        refund.get("bank_name") and refund.get("account_number") and refund.get("account_name")
    ):
        raise BusinessRuleViolationError(
            "Bank details (bank name, 10-digit account number, and account name) are required before approving "
            "a bank transfer refund. Record the customer's bank details first, or approve as customer account credit.",
            rule_id="MISSING_BANK_DETAILS",
        )

    # Only overpayment / cbm_correction refunds settle excess cash on the linked invoice
    # (for BOTH cash payouts and credits, flipping `overpaid` -> `paid` without touching `total_ngn`).
    # Compensation payouts (damage_or_loss, missing_item, seized_item) never reduce invoice totals.
    settle_billing_id = (
        str(refund["billing_id"]) if refund_type in _OVERPAYMENT_SETTLEMENT_TYPES and refund.get("billing_id") else None
    )
    now = datetime.now(UTC)
    extra_fields: dict[str, Any] = {
        "customer_choice": customer_choice,
        "amount_approved_ngn": amount_approved,
        "approval_level": required_level,
        "approved_by": actor_id,
        "approved_at": now,
    }

    updated = repo.approve_refund_and_adjust_billing(
        tenant_id,
        refund_id,
        final_status,
        extra=extra_fields,
        billing_id=settle_billing_id,
        reduction_ngn=amount_approved if settle_billing_id else None,
    )
    if not updated:
        raise IllegalTransitionError(
            entity="refund_request",
            current_state="changed by another request",
            requested_state="approved",
            allowed=["pending_approval"],
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="refund_request",
        entity_id=refund_id,
        action="STATUS_CHANGE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"status": "pending_approval"},
        after_state={
            "status": final_status,
            "amount_approved_ngn": str(amount_approved),
            "approval_level": required_level,
            "customer_choice": customer_choice,
        },
        ip_address=ip_address,
    )

    publish_event(
        source="logistics.refunds",
        detail_type="RefundApproved",
        tenant_id=tenant_id,
        payload={
            "refund_id": refund_id,
            "refund_type": refund_type,
            "amount_approved": str(amount_approved),
            "final_status": final_status,
            "customer_choice": customer_choice,
            "customer_id": str(refund["customer_id"]),
        },
        request_id=request_id,
    )
    _notify_refund_outcome(tenant_id, refund, updated, request_id)

    return _fmt_refund(_with_joined_refs(refund, updated))


# ---------------------------------------------------------------------------
# Process / record bank payout disbursement
# ---------------------------------------------------------------------------


def process_refund(
    tenant_id: str,
    refund_id: str,
    req: Any,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Record bank transfer disbursement for an approved refund (approved -> processed)."""
    assert_period_open(tenant_id)
    refund = repo.get_refund_request_by_id(tenant_id, refund_id)
    if not refund:
        raise ResourceNotFoundError("refund_request", refund_id)

    if refund["status"] != "approved":
        raise IllegalTransitionError(
            entity="refund_request",
            current_state=refund["status"],
            requested_state="processed",
            allowed=["approved"],
        )

    # Maker-checker payout SoD: non-admin approver cannot also mark the same refund disbursed.
    if not ctx.has_role(UserRole.TENANT_ADMIN) and refund.get("approved_by") and str(refund["approved_by"]) == str(actor_id):
        raise SelfApprovalForbiddenError("Approver cannot disburse the same refund request")

    now = datetime.now(UTC)
    extra: dict[str, Any] = {
        "processed_by": actor_id,
        "processed_at": now,
        "payout_reference": req.payout_reference,
    }
    if getattr(req, "notes", None):
        extra["payout_notes"] = req.notes

    updated = repo.update_refund_status(
        tenant_id,
        refund_id,
        "processed",
        extra=extra,
        expected_status="approved",
    )
    if not updated:
        raise IllegalTransitionError(
            entity="refund_request",
            current_state="changed by another request",
            requested_state="processed",
            allowed=["approved"],
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="refund_request",
        entity_id=refund_id,
        action="STATUS_CHANGE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"status": "approved"},
        after_state={"status": "processed", "payout_reference": req.payout_reference},
        ip_address=ip_address,
    )

    publish_event(
        source="logistics.refunds",
        detail_type="RefundProcessed",
        tenant_id=tenant_id,
        payload={
            "refund_id": refund_id,
            "payout_reference": req.payout_reference,
            "amount_approved": str(updated.get("amount_approved_ngn") or updated.get("amount_ngn") or "0"),
            "customer_id": str(refund["customer_id"]),
        },
        request_id=request_id,
    )
    _notify_refund_outcome(tenant_id, refund, updated, request_id)

    return _fmt_refund(_with_joined_refs(refund, updated))


# ---------------------------------------------------------------------------
# Reject
# ---------------------------------------------------------------------------


def reject_refund(
    tenant_id: str,
    refund_id: str,
    rejection_reason: str,
    actor_id: str,
    ctx: Any,
    request_id: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    refund = repo.get_refund_request_by_id(tenant_id, refund_id)
    if not refund:
        raise ResourceNotFoundError("refund_request", refund_id)

    if refund["status"] not in _REJECTABLE_STATES:
        raise IllegalTransitionError(
            entity="refund_request",
            current_state=refund["status"],
            requested_state="rejected",
            allowed=list(_REJECTABLE_STATES),
        )

    # Enforce HoF and staff_limit authority for rejecting high-value/HoF refunds in any state
    # (including pending_review) so low-limit staff cannot unilaterally dismiss HoF refunds.
    is_hof = ctx.has_role(UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER)
    refund_type = refund.get("refund_type") or ""
    if not is_hof:
        amount_ngn = Decimal(str(refund["amount_ngn"]))
        if refund_type == "cbm_correction" or (refund_type in _COMPENSATION_REFUND_TYPES and amount_ngn > _HOF_THRESHOLD_NGN):
            raise InsufficientPermissionsError("Head-of-finance approval/rejection is required for this refund")
        _check_staff_usd_threshold(tenant_id, amount_ngn)

    prev_status = refund["status"]
    reject_extra = {
        "rejected_by": actor_id,
        "rejection_reason": rejection_reason,
    }
    restore_billing_id: str | None = None
    restore_ngn = Decimal("0")
    if prev_status == "approved" and refund_type in _OVERPAYMENT_SETTLEMENT_TYPES and refund.get("billing_id"):
        restore_billing_id = str(refund["billing_id"])
        if refund.get("settled_billing_ngn") is not None:
            restore_ngn = Decimal(str(refund["settled_billing_ngn"]))
        else:
            restore_ngn = Decimal(str(refund.get("amount_approved_ngn") or refund["amount_ngn"]))

    if restore_billing_id and restore_ngn > Decimal("0"):
        updated = repo.reject_refund_and_restore_billing(
            tenant_id,
            refund_id,
            extra=reject_extra,
            expected_status=prev_status,
            billing_id=restore_billing_id,
            restore_ngn=restore_ngn,
        )
    else:
        updated = repo.update_refund_status(
            tenant_id,
            refund_id,
            "rejected",
            extra=reject_extra,
            expected_status=prev_status,
        )
    if not updated:
        raise IllegalTransitionError(
            entity="refund_request",
            current_state="changed by another request",
            requested_state="rejected",
            allowed=list(_REJECTABLE_STATES),
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="refund_request",
        entity_id=refund_id,
        action="STATUS_CHANGE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"status": prev_status},
        after_state={
            "status": "rejected",
            **({"restored_billing_ngn": str(restore_ngn)} if restore_billing_id and restore_ngn > Decimal("0") else {}),
        },
        ip_address=ip_address,
    )
    _notify_refund_outcome(tenant_id, refund, updated, request_id)

    return _fmt_refund(_with_joined_refs(refund, updated))


# ---------------------------------------------------------------------------
# Internal formatter
# ---------------------------------------------------------------------------

# Staff's working record of a refund: who signed it off, debt check, and internal payout notes. Not the customer's to read.
_STAFF_ONLY_FIELDS = (
    "approval_level",
    "reviewed_by",
    "approved_by",
    "debt_check_passed",
    "debt_check_notes",
    "has_outstanding_debt",
    "outstanding_debt_ngn",
    "payout_notes",
)


def _customer_view(refund: dict[str, Any], *, wrote_the_reason: bool) -> dict[str, Any]:
    """Returns a refund as its customer may read it.

    A refund raised from a claim decision carries what staff typed when deciding. That decision was in the
    customer's favour, so its reason stays internal (owner decision, 2026-11-17): the customer gets a reason back only
    when it is the one they wrote. A rejection is against them, so `rejection_reason` is always theirs to read.

    Args:
        refund: The formatted refund.
        wrote_the_reason: Whether this customer raised the request themselves.

    Returns:
        The refund without staff's working record, and with no approval threshold.
    """
    view = {**refund, **dict.fromkeys(_STAFF_ONLY_FIELDS), "threshold": None}
    if refund.get("bank_details"):
        number = str(refund["bank_details"].get("account_number") or "")
        view["bank_details"] = {**refund["bank_details"], "account_number": f"******{number[-4:]}" if number else None}
    if not wrote_the_reason:
        view["reason"] = None
    return view


def _fmt_refund(row: dict[str, Any]) -> dict[str, Any]:
    amount_approved = None
    if row.get("amount_approved_ngn") is not None:
        amount_approved = Decimal(str(row["amount_approved_ngn"]))

    return {
        "id": str(row["id"]),
        "status": row["status"],
        "refund_type": row.get("refund_type") or "",
        "amount_requested_ngn": Decimal(str(row["amount_ngn"])),
        "amount_approved_ngn": amount_approved,
        # For a refund taken as credit: how much of it invoices have used so far (the rest is still the customer's).
        "credit_applied_ngn": Decimal(str(row.get("credit_applied_ngn") or 0)),
        "customer_choice": row.get("customer_choice"),
        # When the customer chose credit or bank (JD-3); null while the refund still waits for them, or staff decided.
        "customer_choice_at": row.get("customer_choice_at"),
        "awaiting_customer": _awaits_customer(row),
        "customer_id": str(row["customer_id"]) if row.get("customer_id") else None,
        "billing_id": str(row["billing_id"]) if row.get("billing_id") else None,
        "damage_claim_id": str(row["damage_claim_id"]) if row.get("damage_claim_id") else None,
        # What the ids above are called, for the detail page (FD-17); absent on list rows, which do not join them.
        "customer_name": row.get("customer_name"),
        "invoice_number": row.get("invoice_number"),
        "claim_reference": row.get("claim_reference"),
        "missing_item_id": str(row["missing_item_id"]) if row.get("missing_item_id") else None,
        "missing_item_reference": row.get("missing_item_tag"),
        "seized_item_id": str(row["seized_item_id"]) if row.get("seized_item_id") else None,
        "seized_item_reference": row.get("seized_item_tag"),
        "reason": row.get("reason"),
        "rejection_reason": row.get("rejection_reason"),
        "approval_level": row.get("approval_level"),
        "reviewed_by": str(row["reviewed_by"]) if row.get("reviewed_by") else None,
        "approved_by": str(row["approved_by"]) if row.get("approved_by") else None,
        "has_outstanding_debt": row.get("has_outstanding_debt"),
        "outstanding_debt_ngn": (
            Decimal(str(row["outstanding_debt_ngn"])) if row.get("outstanding_debt_ngn") is not None else None
        ),
        "debt_check_passed": row.get("debt_check_passed"),
        "debt_check_notes": row.get("debt_check_notes"),
        # Where a bank refund is paid: what accounts need to make the transfer. Customers see the number masked.
        "bank_details": (
            {
                "bank_name": row.get("bank_name"),
                "account_number": row.get("account_number"),
                "account_name": row.get("account_name"),
            }
            if row.get("account_number")
            else None
        ),
        "payout_reference": row.get("payout_reference"),
        "payout_notes": row.get("payout_notes"),
        "approved_at": row.get("approved_at"),
        "processed_at": row.get("processed_at"),
        "created_at": row["created_at"],
    }
