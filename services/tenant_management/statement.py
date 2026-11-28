"""Customer running-balance statement (TC-07) and internal notes (TC-10)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from shared.audit import log_audit
from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import InsufficientPermissionsError, ResourceNotFoundError, ValidationError
from shared.tenant_context import UserRole

from . import customers as cust_service
from . import repository as repo


def _iso(val: Any) -> str:
    if val is None:
        return ""
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


# ---------------------------------------------------------------------------
# TC-07: Customer running-balance statement
# ---------------------------------------------------------------------------


def get_customer_statement(
    tenant_id: str,
    customer_id: str,
    *,
    requesting_user_id: str | None = None,
    is_customer_role: bool = False,
) -> dict[str, Any]:
    """Build a chronological running-balance statement across invoices, payments, credits, and refunds."""
    customer = cust_service.get_customer(
        tenant_id,
        customer_id,
        requesting_user_id=requesting_user_id,
        is_customer_role=is_customer_role,
    )

    billings = execute_with_tenant(
        tenant_id,
        """
        SELECT b.id,
               b.invoice_number,
               b.total_ngn,
               b.amount_paid_ngn,
               b.credits_applied_ngn,
               b.balance_ngn,
               b.status,
               b.created_at,
               c.container_number
        FROM billing b
        LEFT JOIN container c ON c.id = b.container_id AND c.tenant_id = b.tenant_id
        WHERE b.tenant_id = %s
          AND b.customer_id = %s
          AND b.status NOT IN ('cancelled', 'waived')
        ORDER BY b.created_at ASC
        """,
        (tenant_id, customer_id),
    )

    payments = execute_with_tenant(
        tenant_id,
        """
        SELECT pr.id,
               pr.billing_id,
               pr.amount_ngn,
               pr.payment_method,
               pr.payment_reference,
               pr.receipt_number,
               pr.created_at,
               b.invoice_number
        FROM payment_record pr
        JOIN billing b ON b.id = pr.billing_id AND b.tenant_id = pr.tenant_id
        WHERE pr.tenant_id = %s
          AND b.customer_id = %s
          AND pr.status = 'confirmed'
          AND b.status NOT IN ('cancelled', 'waived')
        ORDER BY pr.created_at ASC
        """,
        (tenant_id, customer_id),
    )

    credits = execute_with_tenant(
        tenant_id,
        """
        SELECT bca.id,
               bca.billing_id,
               bca.amount_ngn,
               bca.created_at,
               b.invoice_number
        FROM billing_credit_application bca
        JOIN billing b ON b.id = bca.billing_id AND b.tenant_id = bca.tenant_id
        WHERE bca.tenant_id = %s
          AND b.customer_id = %s
          AND b.status NOT IN ('cancelled', 'waived')
        ORDER BY bca.created_at ASC
        """,
        (tenant_id, customer_id),
    )

    refunds = execute_with_tenant(
        tenant_id,
        """
        SELECT rr.id,
               rr.billing_id,
               rr.refund_type,
               rr.amount_approved_ngn,
               rr.amount_ngn,
               rr.status,
               rr.customer_choice,
               COALESCE(rr.approved_at, rr.created_at) AS effective_at,
               b.invoice_number
        FROM refund_request rr
        LEFT JOIN billing b ON b.id = rr.billing_id AND b.tenant_id = rr.tenant_id
        WHERE rr.tenant_id = %s
          AND rr.customer_id = %s
          AND rr.status IN ('processed', 'applied_as_credit')
        ORDER BY COALESCE(rr.approved_at, rr.created_at) ASC
        """,
        (tenant_id, customer_id),
    )

    events: list[dict[str, Any]] = []
    total_invoiced = Decimal("0")
    total_paid = Decimal("0")
    total_credits = Decimal("0")
    total_refunded = Decimal("0")

    for b in billings:
        amt = Decimal(str(b.get("total_ngn") or "0"))
        total_invoiced += amt
        cont = f" ({b['container_number']})" if b.get("container_number") else ""
        events.append(
            {
                "sort_at": _iso(b.get("created_at")),
                "sort_order": 0,
                "date": _iso(b.get("created_at")),
                "type": "invoice",
                "reference": b.get("invoice_number") or str(b["id"])[:8],
                "description": f"Invoice{cont}",
                "debit_ngn": amt,
                "credit_ngn": Decimal("0"),
                "entity_id": str(b["id"]),
            }
        )

    for p in payments:
        amt = Decimal(str(p.get("amount_ngn") or "0"))
        total_paid += amt
        method = str(p.get("payment_method") or "payment").replace("_", " ")
        ref = p.get("receipt_number") or p.get("payment_reference") or str(p["id"])[:8]
        inv_ref = f" for {p['invoice_number']}" if p.get("invoice_number") else ""
        events.append(
            {
                "sort_at": _iso(p.get("created_at")),
                "sort_order": 1,
                "date": _iso(p.get("created_at")),
                "type": "payment",
                "reference": str(ref),
                "description": f"Payment ({method}){inv_ref}",
                "debit_ngn": Decimal("0"),
                "credit_ngn": amt,
                "entity_id": str(p["billing_id"]),
            }
        )

    for cr in credits:
        amt = Decimal(str(cr.get("amount_ngn") or "0"))
        total_credits += amt
        inv_ref = f" to {cr['invoice_number']}" if cr.get("invoice_number") else ""
        events.append(
            {
                "sort_at": _iso(cr.get("created_at")),
                "sort_order": 2,
                "date": _iso(cr.get("created_at")),
                "type": "credit",
                "reference": cr.get("invoice_number") or str(cr["id"])[:8],
                "description": f"Credit applied{inv_ref}",
                "debit_ngn": Decimal("0"),
                "credit_ngn": amt,
                "entity_id": str(cr["billing_id"]),
            }
        )

    for rf in refunds:
        amt = Decimal(str(rf.get("amount_approved_ngn") or rf.get("amount_ngn") or "0"))
        total_refunded += amt
        rtype = str(rf.get("refund_type") or "refund")
        is_settlement = rtype in ("overpayment", "cbm_correction")
        events.append(
            {
                "sort_at": _iso(rf.get("effective_at")),
                "sort_order": 3,
                "date": _iso(rf.get("effective_at")),
                "type": "refund",
                "reference": rf.get("invoice_number") or str(rf["id"])[:8],
                "description": f"Refund ({rtype.replace('_', ' ')}, {str(rf.get('status') or '').replace('_', ' ')})",
                "debit_ngn": amt if is_settlement else Decimal("0"),
                "credit_ngn": Decimal("0"),
                "entity_id": str(rf["id"]),
            }
        )

    events.sort(key=lambda e: (e["sort_at"], e["sort_order"]))

    running = Decimal("0")
    entries: list[dict[str, Any]] = []
    for ev in events:
        running = running + ev["debit_ngn"] - ev["credit_ngn"]
        entries.append(
            {
                "date": ev["date"],
                "type": ev["type"],
                "reference": ev["reference"],
                "description": ev["description"],
                "debit_ngn": str(ev["debit_ngn"]),
                "credit_ngn": str(ev["credit_ngn"]),
                "running_balance_ngn": str(running),
                "entity_id": ev["entity_id"],
            }
        )

    open_invoice_balance = sum(
        (max(Decimal(str(b.get("balance_ngn") or "0")), Decimal("0")) for b in billings),
        Decimal("0"),
    )

    return {
        "customer": {
            "id": str(customer["id"]),
            "name": customer.get("name"),
            "email": customer.get("email"),
            "phone": customer.get("phone"),
            "credit_summary": customer.get("credit_summary"),
        },
        "summary": {
            "total_invoiced_ngn": str(total_invoiced),
            "total_paid_ngn": str(total_paid),
            "total_credits_ngn": str(total_credits),
            "total_refunded_ngn": str(total_refunded),
            "closing_balance_ngn": str(running),
            "open_invoice_balance_ngn": str(open_invoice_balance),
        },
        "entries": entries,
    }


# ---------------------------------------------------------------------------
# TC-10: Internal customer notes
# ---------------------------------------------------------------------------


def list_customer_notes(tenant_id: str, customer_id: str) -> list[dict[str, Any]]:
    if not repo.get_customer_by_id(tenant_id, customer_id):
        raise ResourceNotFoundError("customer", customer_id)
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT n.id,
               n.customer_id,
               n.author_id,
               tu.full_name AS author_name,
               n.body,
               n.created_at
        FROM customer_note n
        LEFT JOIN tenant_user tu ON tu.id = n.author_id AND tu.tenant_id = n.tenant_id
        WHERE n.tenant_id = %s AND n.customer_id = %s
        ORDER BY n.created_at DESC
        LIMIT 100
        """,
        (tenant_id, customer_id),
    )
    return [
        {
            "id": str(r["id"]),
            "customer_id": str(r["customer_id"]),
            "author_id": str(r["author_id"]) if r.get("author_id") else None,
            "author_name": r.get("author_name"),
            "body": r["body"],
            "created_at": _iso(r.get("created_at")),
        }
        for r in rows
    ]


def create_customer_note(
    tenant_id: str,
    customer_id: str,
    body: str,
    *,
    actor_id: str,
    actor_role: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    clean = body.strip()
    if not clean or len(clean) > 2000:
        raise ValidationError(
            "Note body must be between 1 and 2,000 characters",
            field_errors={"body": "Required (1-2,000 characters)"},
        )
    if not repo.get_customer_by_id(tenant_id, customer_id):
        raise ResourceNotFoundError("customer", customer_id)

    row = execute_write_with_tenant(
        tenant_id,
        """
        INSERT INTO customer_note (tenant_id, customer_id, author_id, body)
        VALUES (%(tenant_id)s, %(customer_id)s, %(author_id)s, %(body)s)
        RETURNING id, customer_id, author_id, body, created_at
        """,
        {"tenant_id": tenant_id, "customer_id": customer_id, "author_id": actor_id, "body": clean},
    )
    if row is None:
        raise RuntimeError("insert customer_note returned None unexpectedly")

    log_audit(
        tenant_id=tenant_id,
        entity_type="customer_note",
        entity_id=str(row["id"]),
        action="CREATE",
        actor_id=actor_id,
        actor_role=actor_role,
        after_state={"customer_id": customer_id},
        ip_address=ip_address,
    )

    author_row = repo.get_user_by_id(tenant_id, actor_id)
    return {
        "id": str(row["id"]),
        "customer_id": str(row["customer_id"]),
        "author_id": str(row["author_id"]) if row.get("author_id") else None,
        "author_name": author_row.get("full_name") if author_row else None,
        "body": row["body"],
        "created_at": _iso(row.get("created_at")),
    }


def delete_customer_note(
    tenant_id: str,
    customer_id: str,
    note_id: str,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> None:
    rows = execute_with_tenant(
        tenant_id,
        "SELECT id, author_id FROM customer_note WHERE tenant_id = %s AND customer_id = %s AND id = %s LIMIT 1",
        (tenant_id, customer_id, note_id),
    )
    if not rows:
        raise ResourceNotFoundError("customer_note", note_id)
    existing = rows[0]
    is_admin = ctx.has_role(UserRole.TENANT_ADMIN)
    is_author = existing.get("author_id") and str(existing["author_id"]) == str(ctx.user_id)
    if not is_admin and not is_author:
        raise InsufficientPermissionsError(action="delete_customer_note", required_role="tenant_admin")

    deleted = execute_write_with_tenant(
        tenant_id,
        "DELETE FROM customer_note WHERE tenant_id = %s AND customer_id = %s AND id = %s RETURNING id",
        (tenant_id, customer_id, note_id),
    )
    if deleted is None:
        raise ResourceNotFoundError("customer_note", note_id)

    log_audit(
        tenant_id=tenant_id,
        entity_type="customer_note",
        entity_id=note_id,
        action="DELETE",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"customer_id": customer_id},
        ip_address=ip_address,
    )
