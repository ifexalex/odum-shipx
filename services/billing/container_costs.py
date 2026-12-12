"""Container Costing, Vendor AP & Container P&L service (Finance Phase 4).

Provides:
  - Multi-currency container expense recording (`USD`, `NGN`, `RMB`) with FX conversion to NGN
  - Maker-checker vendor AP lifecycle (`draft -> approved -> paid`, or `cancelled`)
    with non-admin SoD (`created_by != approved_by` and `approved_by != paid_by`)
  - Presigned receipt upload strictly scoped to `{tenant_id}/container-costs/{container_id}/`
  - Single-container P&L (`GET /v1/containers/{id}/pnl`) and portfolio P&L (`GET /v1/finance/pnl`)
"""

import logging
import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from shared.audit import log_audit
from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import (
    BusinessRuleViolationError,
    IllegalTransitionError,
    ResourceNotFoundError,
    SelfApprovalForbiddenError,
)
from shared.period_lock import assert_period_open
from shared.providers import get_storage_provider
from shared.tenant_context import UserRole

logger = logging.getLogger(__name__)

CostCategory = Literal[
    "ocean_freight",
    "china_handling",
    "customs_duty",
    "clearing_agent",
    "port_charges",
    "haulage",
    "demurrage",
    "other",
]
CostCurrency = Literal["USD", "NGN", "RMB"]

_ALLOWED_RECEIPT_CONTENT_TYPES = frozenset(
    {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/webp",
    }
)


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class CreateContainerCostRequest(BaseModel):
    """Create a draft vendor cost item on a container."""

    category: CostCategory
    vendor_name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(..., min_length=1, max_length=1000)
    currency: CostCurrency = "NGN"
    amount_original: Decimal = Field(..., gt=Decimal("0"))
    fx_rate_to_ngn: Decimal = Field(default=Decimal("1.0000"), gt=Decimal("0"))
    is_pass_through_duty: bool = False
    wht_rate_pct: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), le=Decimal("100"))
    incurred_date: date | None = None
    receipt_file_key: str | None = Field(default=None, max_length=500)

    @field_validator("vendor_name", "description")
    @classmethod
    def strip_text(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned

    @model_validator(mode="after")
    def validate_currency_rate(self) -> "CreateContainerCostRequest":
        if self.currency == "NGN":
            self.fx_rate_to_ngn = Decimal("1.0000")
        elif self.fx_rate_to_ngn <= Decimal("0"):
            raise ValueError("fx_rate_to_ngn must be positive for foreign currency costs")
        return self


class UpdateContainerCostRequest(BaseModel):
    """Update a draft container cost item."""

    category: CostCategory | None = None
    vendor_name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, min_length=1, max_length=1000)
    currency: CostCurrency | None = None
    amount_original: Decimal | None = Field(default=None, gt=Decimal("0"))
    fx_rate_to_ngn: Decimal | None = Field(default=None, gt=Decimal("0"))
    is_pass_through_duty: bool | None = None
    wht_rate_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    incurred_date: date | None = None
    receipt_file_key: str | None = Field(default=None, max_length=500)


class PayContainerCostRequest(BaseModel):
    """Mark an approved container cost as paid with a bank/transfer reference."""

    payment_reference: str = Field(..., min_length=2, max_length=120)

    @field_validator("payment_reference")
    @classmethod
    def strip_ref(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Payment reference must be at least 2 characters")
        return cleaned


class CostReceiptUploadUrlRequest(BaseModel):
    """Request a presigned S3 PUT URL for a vendor invoice/receipt attachment."""

    filename: str = Field(..., min_length=1, max_length=200)
    content_type: str = Field(..., min_length=1, max_length=100)

    @field_validator("content_type")
    @classmethod
    def check_content_type(cls, v: str) -> str:
        norm = v.strip().lower()
        if norm not in _ALLOWED_RECEIPT_CONTENT_TYPES:
            raise ValueError("Receipt must be PDF, JPEG, PNG, or WebP")
        return norm


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _validate_receipt_key(tenant_id: str, container_id: str, key: str | None) -> str | None:
    if key is None:
        return None
    cleaned = key.strip()
    if not cleaned:
        return None
    expected_prefix = f"{tenant_id}/container-costs/{container_id}/"
    if not cleaned.startswith(expected_prefix) or ".." in cleaned:
        raise BusinessRuleViolationError(
            "Invalid receipt file key for this tenant and container.",
            rule_id="INVALID_S3_KEY",
        )
    return cleaned


def _compute_ngn(currency: str, amount_original: Decimal, fx_rate: Decimal) -> tuple[Decimal, Decimal]:
    rate = Decimal("1.0000") if currency == "NGN" else fx_rate.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    ngn = (amount_original * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return rate, ngn


def _require_container(tenant_id: str, container_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(
        tenant_id,
        "SELECT id, container_number, status, created_at FROM container WHERE tenant_id = %s AND id = %s LIMIT 1",
        (tenant_id, container_id),
    )
    if not rows:
        raise ResourceNotFoundError("container", container_id)
    return rows[0]


def _get_cost_by_id(tenant_id: str, container_id: str, cost_id: str) -> dict[str, Any] | None:
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT cc.*,
               cu.full_name AS created_by_name,
               au.full_name AS approved_by_name,
               pu.full_name AS paid_by_name
        FROM container_cost cc
        LEFT JOIN tenant_user cu ON cu.id = cc.created_by AND cu.tenant_id = cc.tenant_id
        LEFT JOIN tenant_user au ON au.id = cc.approved_by AND au.tenant_id = cc.tenant_id
        LEFT JOIN tenant_user pu ON pu.id = cc.paid_by AND pu.tenant_id = cc.tenant_id
        WHERE cc.tenant_id = %s AND cc.container_id = %s AND cc.id = %s
        LIMIT 1
        """,
        (tenant_id, container_id, cost_id),
    )
    return rows[0] if rows else None


# ---------------------------------------------------------------------------
# Cost CRUD & AP Lifecycle
# ---------------------------------------------------------------------------


def list_container_costs(tenant_id: str, container_id: str) -> list[dict[str, Any]]:
    """List all cost entries recorded against a container."""
    _require_container(tenant_id, container_id)
    return execute_with_tenant(
        tenant_id,
        """
        SELECT cc.*,
               cu.full_name AS created_by_name,
               au.full_name AS approved_by_name,
               pu.full_name AS paid_by_name
        FROM container_cost cc
        LEFT JOIN tenant_user cu ON cu.id = cc.created_by AND cu.tenant_id = cc.tenant_id
        LEFT JOIN tenant_user au ON au.id = cc.approved_by AND au.tenant_id = cc.tenant_id
        LEFT JOIN tenant_user pu ON pu.id = cc.paid_by AND pu.tenant_id = cc.tenant_id
        WHERE cc.tenant_id = %s AND cc.container_id = %s
        ORDER BY cc.incurred_date DESC, cc.created_at DESC
        """,
        (tenant_id, container_id),
    )


def create_container_cost(
    tenant_id: str,
    container_id: str,
    req: CreateContainerCostRequest,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Create a new draft container cost item with FX-converted NGN amount."""
    assert_period_open(tenant_id, req.incurred_date)
    _require_container(tenant_id, container_id)
    receipt_key = _validate_receipt_key(tenant_id, container_id, req.receipt_file_key)
    fx_rate, amount_ngn = _compute_ngn(req.currency, req.amount_original, req.fx_rate_to_ngn)

    row = execute_write_with_tenant(
        tenant_id,
        """
        INSERT INTO container_cost (
            tenant_id, container_id, category, vendor_name, description,
            currency, amount_original, fx_rate_to_ngn, amount_ngn,
            is_pass_through_duty, wht_rate_pct, receipt_file_key,
            incurred_date, status, created_by
        ) VALUES (
            %(tenant_id)s, %(container_id)s, %(category)s, %(vendor_name)s, %(description)s,
            %(currency)s, %(amount_original)s, %(fx_rate_to_ngn)s, %(amount_ngn)s,
            %(is_pass_through_duty)s, %(wht_rate_pct)s, %(receipt_file_key)s,
            %(incurred_date)s, 'draft', %(created_by)s
        )
        RETURNING *
        """,
        {
            "tenant_id": tenant_id,
            "container_id": container_id,
            "category": req.category,
            "vendor_name": req.vendor_name,
            "description": req.description,
            "currency": req.currency,
            "amount_original": req.amount_original.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            "fx_rate_to_ngn": fx_rate,
            "amount_ngn": amount_ngn,
            "is_pass_through_duty": req.is_pass_through_duty,
            "wht_rate_pct": req.wht_rate_pct,
            "receipt_file_key": receipt_key,
            "incurred_date": req.incurred_date or date.today(),
            "created_by": ctx.user_id,
        },
    )
    if row is None:
        raise RuntimeError("Failed to insert container_cost")

    log_audit(
        tenant_id=tenant_id,
        entity_type="container_cost",
        entity_id=str(row["id"]),
        action="CREATE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        after_state={
            "container_id": container_id,
            "category": req.category,
            "currency": req.currency,
            "amount_ngn": str(amount_ngn),
            "is_pass_through_duty": req.is_pass_through_duty,
        },
        ip_address=ip_address,
    )
    return row


def update_container_cost(
    tenant_id: str,
    container_id: str,
    cost_id: str,
    req: UpdateContainerCostRequest,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Update fields on a draft container cost item."""
    existing = _get_cost_by_id(tenant_id, container_id, cost_id)
    if existing is None:
        raise ResourceNotFoundError("container_cost", cost_id)
    if existing["status"] != "draft":
        raise IllegalTransitionError("container_cost", str(existing["status"]), "draft", ["draft"])

    currency = req.currency or str(existing["currency"])
    amount_orig = req.amount_original if req.amount_original is not None else Decimal(str(existing["amount_original"]))
    raw_rate = req.fx_rate_to_ngn if req.fx_rate_to_ngn is not None else Decimal(str(existing["fx_rate_to_ngn"]))
    fx_rate, amount_ngn = _compute_ngn(currency, amount_orig, raw_rate)

    receipt_key = (
        _validate_receipt_key(tenant_id, container_id, req.receipt_file_key)
        if req.receipt_file_key is not None
        else existing.get("receipt_file_key")
    )

    updated = execute_write_with_tenant(
        tenant_id,
        """
        UPDATE container_cost
           SET category             = %(category)s,
               vendor_name          = %(vendor_name)s,
               description          = %(description)s,
               currency             = %(currency)s,
               amount_original      = %(amount_original)s,
               fx_rate_to_ngn       = %(fx_rate_to_ngn)s,
               amount_ngn           = %(amount_ngn)s,
               is_pass_through_duty = %(is_pass_through_duty)s,
               wht_rate_pct         = %(wht_rate_pct)s,
               receipt_file_key     = %(receipt_file_key)s,
               incurred_date        = %(incurred_date)s,
               updated_at           = NOW()
         WHERE tenant_id = %(tenant_id)s
           AND container_id = %(container_id)s
           AND id = %(id)s
           AND status = 'draft'
        RETURNING *
        """,
        {
            "tenant_id": tenant_id,
            "container_id": container_id,
            "id": cost_id,
            "category": req.category or existing["category"],
            "vendor_name": req.vendor_name.strip() if req.vendor_name else existing["vendor_name"],
            "description": req.description.strip() if req.description else existing["description"],
            "currency": currency,
            "amount_original": amount_orig.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            "fx_rate_to_ngn": fx_rate,
            "amount_ngn": amount_ngn,
            "is_pass_through_duty": (
                req.is_pass_through_duty if req.is_pass_through_duty is not None else bool(existing["is_pass_through_duty"])
            ),
            "wht_rate_pct": (req.wht_rate_pct if req.wht_rate_pct is not None else Decimal(str(existing["wht_rate_pct"]))),
            "receipt_file_key": receipt_key,
            "incurred_date": req.incurred_date or existing["incurred_date"],
        },
    )
    if updated is None:
        raise IllegalTransitionError("container_cost", str(existing["status"]), "draft", ["draft"])

    log_audit(
        tenant_id=tenant_id,
        entity_type="container_cost",
        entity_id=cost_id,
        action="UPDATE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"amount_ngn": str(existing["amount_ngn"]), "category": existing["category"]},
        after_state={"amount_ngn": str(amount_ngn), "category": updated["category"]},
        ip_address=ip_address,
    )
    return updated


def delete_container_cost(
    tenant_id: str,
    container_id: str,
    cost_id: str,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> None:
    """Delete a draft container cost entry."""
    existing = _get_cost_by_id(tenant_id, container_id, cost_id)
    if existing is None:
        raise ResourceNotFoundError("container_cost", cost_id)
    if existing["status"] != "draft":
        raise IllegalTransitionError("container_cost", str(existing["status"]), "deleted", ["draft"])

    deleted = execute_write_with_tenant(
        tenant_id,
        """
        DELETE FROM container_cost
         WHERE tenant_id = %s AND container_id = %s AND id = %s AND status = 'draft'
        RETURNING id
        """,
        (tenant_id, container_id, cost_id),
    )
    if deleted is None:
        raise IllegalTransitionError("container_cost", str(existing["status"]), "deleted", ["draft"])

    log_audit(
        tenant_id=tenant_id,
        entity_type="container_cost",
        entity_id=cost_id,
        action="DELETE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"container_id": container_id, "amount_ngn": str(existing["amount_ngn"])},
        ip_address=ip_address,
    )


def approve_container_cost(
    tenant_id: str,
    container_id: str,
    cost_id: str,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Approve a draft container cost (finance_manager / tenant_admin with maker-checker SoD)."""
    assert_period_open(tenant_id)
    existing = _get_cost_by_id(tenant_id, container_id, cost_id)
    if existing is None:
        raise ResourceNotFoundError("container_cost", cost_id)
    if existing["status"] != "draft":
        raise IllegalTransitionError("container_cost", str(existing["status"]), "approved", ["draft"])

    if not ctx.has_role(UserRole.TENANT_ADMIN) and str(existing["created_by"]) == str(ctx.user_id):
        raise SelfApprovalForbiddenError(
            "You cannot approve a container cost you created. Ask another finance manager or tenant admin to approve it."
        )

    updated = execute_write_with_tenant(
        tenant_id,
        """
        UPDATE container_cost
           SET status      = 'approved',
               approved_by = %(approver_id)s,
               approved_at = NOW(),
               updated_at  = NOW()
         WHERE tenant_id = %(tenant_id)s
           AND container_id = %(container_id)s
           AND id = %(id)s
           AND status = 'draft'
        RETURNING *
        """,
        {
            "tenant_id": tenant_id,
            "container_id": container_id,
            "id": cost_id,
            "approver_id": ctx.user_id,
        },
    )
    if updated is None:
        raise IllegalTransitionError("container_cost", str(existing["status"]), "approved", ["draft"])

    log_audit(
        tenant_id=tenant_id,
        entity_type="container_cost",
        entity_id=cost_id,
        action="STATUS_CHANGE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"status": "draft"},
        after_state={"status": "approved", "amount_ngn": str(existing["amount_ngn"])},
        ip_address=ip_address,
    )
    return updated


def pay_container_cost(
    tenant_id: str,
    container_id: str,
    cost_id: str,
    req: PayContainerCostRequest,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Mark an approved container cost as paid (non-admin approver != payer SoD)."""
    assert_period_open(tenant_id)
    existing = _get_cost_by_id(tenant_id, container_id, cost_id)
    if existing is None:
        raise ResourceNotFoundError("container_cost", cost_id)
    if existing["status"] != "approved":
        raise IllegalTransitionError("container_cost", str(existing["status"]), "paid", ["approved"])

    if (
        not ctx.has_role(UserRole.TENANT_ADMIN)
        and existing.get("approved_by")
        and str(existing["approved_by"]) == str(ctx.user_id)
    ):
        raise SelfApprovalForbiddenError(
            "You cannot record disbursement for a container cost you approved. "
            "Ask accounting staff or a tenant admin to mark it paid."
        )

    updated = execute_write_with_tenant(
        tenant_id,
        """
        UPDATE container_cost
           SET status            = 'paid',
               paid_by           = %(payer_id)s,
               paid_at           = NOW(),
               payment_reference = %(payment_reference)s,
               updated_at        = NOW()
         WHERE tenant_id = %(tenant_id)s
           AND container_id = %(container_id)s
           AND id = %(id)s
           AND status = 'approved'
        RETURNING *
        """,
        {
            "tenant_id": tenant_id,
            "container_id": container_id,
            "id": cost_id,
            "payer_id": ctx.user_id,
            "payment_reference": req.payment_reference,
        },
    )
    if updated is None:
        raise IllegalTransitionError("container_cost", str(existing["status"]), "paid", ["approved"])

    log_audit(
        tenant_id=tenant_id,
        entity_type="container_cost",
        entity_id=cost_id,
        action="STATUS_CHANGE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"status": "approved"},
        after_state={"status": "paid", "payment_reference": req.payment_reference},
        ip_address=ip_address,
    )
    return updated


def create_cost_receipt_upload_url(
    tenant_id: str,
    container_id: str,
    req: CostReceiptUploadUrlRequest,
) -> dict[str, Any]:
    """Generate a tenant-scoped presigned PUT URL for uploading a vendor cost receipt."""
    _require_container(tenant_id, container_id)
    ext = req.filename.rsplit(".", 1)[-1].lower() if "." in req.filename else "pdf"
    ext = "".join(ch for ch in ext if ch.isalnum())[:10] or "pdf"
    s3_key = f"{tenant_id}/container-costs/{container_id}/{uuid.uuid4()}.{ext}"
    storage = get_storage_provider()
    ticket = storage.presigned_upload(
        s3_key,
        content_type=req.content_type,
        expires_in=300,
    )
    return {
        "upload_url": ticket.url,
        "method": ticket.method,
        "headers": ticket.headers,
        "receipt_file_key": s3_key,
        "expires_in_seconds": 300,
    }


# ---------------------------------------------------------------------------
# Single-container & Portfolio P&L
# ---------------------------------------------------------------------------


def _margin_pct(net_revenue: Decimal, gross_margin: Decimal) -> str:
    if net_revenue <= Decimal("0"):
        return "0.00"
    pct = (gross_margin / net_revenue * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return str(pct)


def get_container_pnl(tenant_id: str, container_id: str) -> dict[str, Any]:
    """Compute full Profit & Loss breakdown for a single container."""
    container = _require_container(tenant_id, container_id)

    rev_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT
            COALESCE(
                SUM(CASE WHEN status NOT IN ('cancelled', 'waived') THEN total_ngn ELSE 0 END),
                0
            ) AS total_billed_ngn,
            COALESCE(
                SUM(CASE WHEN status NOT IN ('cancelled', 'waived') THEN amount_paid_ngn ELSE 0 END),
                0
            ) AS total_collected_ngn,
            COALESCE(
                SUM(CASE WHEN status NOT IN ('cancelled', 'waived') THEN GREATEST(balance_ngn, 0) ELSE 0 END),
                0
            ) AS total_outstanding_ngn,
            COUNT(*) FILTER (WHERE status NOT IN ('cancelled', 'waived')) AS invoice_count
        FROM billing
        WHERE tenant_id = %s AND container_id = %s
        """,
        (tenant_id, container_id),
    )
    rev = rev_rows[0] if rev_rows else {}

    refund_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT COALESCE(SUM(COALESCE(rr.amount_approved_ngn, rr.amount_ngn)), 0) AS refunds_deducted_ngn
        FROM refund_request rr
        JOIN billing b ON b.id = rr.billing_id AND b.tenant_id = rr.tenant_id
        WHERE rr.tenant_id = %s
          AND b.container_id = %s
          AND rr.status IN ('approved', 'processed', 'applied_as_credit')
        """,
        (tenant_id, container_id),
    )
    refunds_deducted = Decimal(str((refund_rows[0] if refund_rows else {}).get("refunds_deducted_ngn") or 0)).quantize(
        Decimal("0.01")
    )

    costs = list_container_costs(tenant_id, container_id)
    active_costs = [c for c in costs if c["status"] != "cancelled"]

    total_costs = sum((Decimal(str(c["amount_ngn"])) for c in active_costs), Decimal("0.00")).quantize(Decimal("0.01"))
    approved_or_paid_costs = sum(
        (Decimal(str(c["amount_ngn"])) for c in active_costs if c["status"] in ("approved", "paid")),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    draft_costs = (total_costs - approved_or_paid_costs).quantize(Decimal("0.01"))
    pass_through_duty = sum(
        (Decimal(str(c["amount_ngn"])) for c in active_costs if c.get("is_pass_through_duty")),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    operating_costs = (total_costs - pass_through_duty).quantize(Decimal("0.01"))

    by_category: dict[str, Decimal] = {}
    for c in active_costs:
        cat = str(c["category"])
        by_category[cat] = (by_category.get(cat, Decimal("0.00")) + Decimal(str(c["amount_ngn"]))).quantize(Decimal("0.01"))

    total_billed = Decimal(str(rev.get("total_billed_ngn") or 0)).quantize(Decimal("0.01"))
    total_collected = Decimal(str(rev.get("total_collected_ngn") or 0)).quantize(Decimal("0.01"))
    total_outstanding = Decimal(str(rev.get("total_outstanding_ngn") or 0)).quantize(Decimal("0.01"))
    net_revenue = (total_billed - refunds_deducted).quantize(Decimal("0.01"))
    gross_margin = (net_revenue - total_costs).quantize(Decimal("0.01"))
    cash_margin = (total_collected - refunds_deducted - approved_or_paid_costs).quantize(Decimal("0.01"))

    return {
        "container_id": str(container["id"]),
        "container_number": container["container_number"],
        "container_status": container["status"],
        "invoice_count": int(rev.get("invoice_count") or 0),
        "total_billed_ngn": str(total_billed),
        "total_collected_ngn": str(total_collected),
        "total_outstanding_ngn": str(total_outstanding),
        "refunds_deducted_ngn": str(refunds_deducted),
        "net_revenue_ngn": str(net_revenue),
        "total_costs_ngn": str(total_costs),
        "approved_or_paid_costs_ngn": str(approved_or_paid_costs),
        "draft_costs_ngn": str(draft_costs),
        "pass_through_duty_ngn": str(pass_through_duty),
        "operating_costs_ngn": str(operating_costs),
        "gross_margin_ngn": str(gross_margin),
        "gross_margin_pct": _margin_pct(net_revenue, gross_margin),
        "cash_margin_ngn": str(cash_margin),
        "costs_by_category": {k: str(v) for k, v in sorted(by_category.items())},
        "costs": costs,
    }


def get_portfolio_pnl(
    tenant_id: str,
    *,
    created_after: str | None = None,
    created_before: str | None = None,
) -> dict[str, Any]:
    """Compute portfolio P&L across containers within an optional date window."""
    conditions = ["co.tenant_id = %(tenant_id)s", "co.status <> 'cancelled'"]
    params: dict[str, Any] = {"tenant_id": tenant_id}
    if created_after:
        conditions.append("co.created_at >= %(created_after)s::timestamptz")
        params["created_after"] = created_after
    if created_before:
        conditions.append("co.created_at <= %(created_before)s::timestamptz")
        params["created_before"] = created_before

    where_sql = " AND ".join(conditions)
    rows = execute_with_tenant(
        tenant_id,
        f"""
        WITH rev AS (
            SELECT
                container_id,
                COALESCE(
                    SUM(CASE WHEN status NOT IN ('cancelled', 'waived') THEN total_ngn ELSE 0 END),
                    0
                ) AS total_billed_ngn,
                COALESCE(
                    SUM(CASE WHEN status NOT IN ('cancelled', 'waived') THEN amount_paid_ngn ELSE 0 END),
                    0
                ) AS total_collected_ngn
            FROM billing
            WHERE tenant_id = %(tenant_id)s
            GROUP BY container_id
        ),
        ref AS (
            SELECT
                b.container_id,
                COALESCE(SUM(COALESCE(rr.amount_approved_ngn, rr.amount_ngn)), 0) AS refunds_deducted_ngn
            FROM refund_request rr
            JOIN billing b ON b.id = rr.billing_id AND b.tenant_id = rr.tenant_id
            WHERE rr.tenant_id = %(tenant_id)s
              AND rr.status IN ('approved', 'processed', 'applied_as_credit')
            GROUP BY b.container_id
        ),
        cst AS (
            SELECT
                container_id,
                COALESCE(
                    SUM(CASE WHEN status <> 'cancelled' THEN amount_ngn ELSE 0 END),
                    0
                ) AS total_costs_ngn,
                COALESCE(
                    SUM(CASE WHEN status <> 'cancelled' AND is_pass_through_duty THEN amount_ngn ELSE 0 END),
                    0
                ) AS pass_through_duty_ngn
            FROM container_cost
            WHERE tenant_id = %(tenant_id)s
            GROUP BY container_id
        )
        SELECT co.id AS container_id,
               co.container_number,
               co.status AS container_status,
               co.created_at,
               COALESCE(rev.total_billed_ngn, 0) AS total_billed_ngn,
               COALESCE(rev.total_collected_ngn, 0) AS total_collected_ngn,
               COALESCE(ref.refunds_deducted_ngn, 0) AS refunds_deducted_ngn,
               COALESCE(cst.total_costs_ngn, 0) AS total_costs_ngn,
               COALESCE(cst.pass_through_duty_ngn, 0) AS pass_through_duty_ngn
        FROM container co
        LEFT JOIN rev ON rev.container_id = co.id
        LEFT JOIN ref ON ref.container_id = co.id
        LEFT JOIN cst ON cst.container_id = co.id
        WHERE {where_sql}
        ORDER BY co.created_at DESC
        LIMIT 200
        """,
        params,
    )

    items: list[dict[str, Any]] = []
    sum_billed = Decimal("0.00")
    sum_collected = Decimal("0.00")
    sum_refunds = Decimal("0.00")
    sum_costs = Decimal("0.00")
    sum_duty = Decimal("0.00")

    for r in rows:
        billed = Decimal(str(r["total_billed_ngn"])).quantize(Decimal("0.01"))
        collected = Decimal(str(r["total_collected_ngn"])).quantize(Decimal("0.01"))
        refunds = Decimal(str(r["refunds_deducted_ngn"])).quantize(Decimal("0.01"))
        costs = Decimal(str(r["total_costs_ngn"])).quantize(Decimal("0.01"))
        duty = Decimal(str(r["pass_through_duty_ngn"])).quantize(Decimal("0.01"))
        net_rev = (billed - refunds).quantize(Decimal("0.01"))
        margin = (net_rev - costs).quantize(Decimal("0.01"))

        sum_billed += billed
        sum_collected += collected
        sum_refunds += refunds
        sum_costs += costs
        sum_duty += duty

        items.append(
            {
                "container_id": str(r["container_id"]),
                "container_number": r["container_number"],
                "container_status": r["container_status"],
                "created_at": str(r["created_at"]),
                "total_billed_ngn": str(billed),
                "total_collected_ngn": str(collected),
                "refunds_deducted_ngn": str(refunds),
                "net_revenue_ngn": str(net_rev),
                "total_costs_ngn": str(costs),
                "pass_through_duty_ngn": str(duty),
                "gross_margin_ngn": str(margin),
                "gross_margin_pct": _margin_pct(net_rev, margin),
            }
        )

    total_net_rev = (sum_billed - sum_refunds).quantize(Decimal("0.01"))
    total_margin = (total_net_rev - sum_costs).quantize(Decimal("0.01"))
    return {
        "summary": {
            "container_count": len(items),
            "total_billed_ngn": str(sum_billed),
            "total_collected_ngn": str(sum_collected),
            "refunds_deducted_ngn": str(sum_refunds),
            "net_revenue_ngn": str(total_net_rev),
            "total_costs_ngn": str(sum_costs),
            "pass_through_duty_ngn": str(sum_duty),
            "gross_margin_ngn": str(total_margin),
            "gross_margin_pct": _margin_pct(total_net_rev, total_margin),
        },
        "containers": items,
    }
