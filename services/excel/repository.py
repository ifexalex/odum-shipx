"""Database access layer for the Excel import/export service.

Pure SQL — no business logic.
All queries use parameterized statements (%s / %(name)s) — never f-strings on
user-supplied values.
"""

import logging
from decimal import Decimal
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.list_filters import billing_filter, container_filter
from shared.pagination import build_paginated_query, extract_page
from shared.tenant_context import PLATFORM_TENANT_ID

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tenant / branding helpers
# ---------------------------------------------------------------------------


def get_tenant_display_name(tenant_id: str) -> str:
    """Return company_display_name from branding_config, else company_name."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT company_name, branding_config FROM tenant WHERE id = %s LIMIT 1",
        (tenant_id,),
    )
    if not rows:
        return ""
    row = rows[0]
    branding = row.get("branding_config") or {}
    if isinstance(branding, dict):
        display = branding.get("company_display_name")
        if display:
            return str(display)
    return str(row.get("company_name") or "")


def get_tenant_short(tenant_id: str) -> str:
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT company_name FROM tenant WHERE id = %s LIMIT 1",
        (tenant_id,),
    )
    if not rows:
        return "UNK"
    company_name = rows[0].get("company_name") or "UNK"
    short = "".join(c for c in company_name.upper() if c.isalpha())[:3]
    return short.ljust(3, "X")


def get_tenant_destination_country(tenant_id: str) -> str | None:
    """Return the tenant's destination_country, used to pick a phone dial code."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT destination_country FROM tenant WHERE id = %s LIMIT 1",
        (tenant_id,),
    )
    return rows[0].get("destination_country") if rows else None


# ---------------------------------------------------------------------------
# Packing list export data
# ---------------------------------------------------------------------------


def get_packing_list_for_export(tenant_id: str, pl_id: str) -> dict[str, Any] | None:
    """Return packing list row with customer, container, shipping, and warehouse metadata."""
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT pl.*,
               c.name                    AS customer_name,
               c.phone                   AS customer_phone,
               c.whatsapp                AS customer_whatsapp,
               co.container_number       AS container_number,
               co.parcel_number          AS container_parcel_number,
               co.status                 AS container_status,
               co.vessel_name            AS vessel_name,
               co.voyage_number          AS voyage_number,
               co.shipping_line          AS shipping_line,
               co.origin                 AS origin,
               co.destination            AS destination,
               co.ship_date              AS container_ship_date,
               co.estimated_arrival_date AS container_eta,
               w.name                    AS arrival_warehouse_name,
               w.country                 AS arrival_warehouse_country,
               w.state                   AS arrival_warehouse_state,
               w.city                    AS arrival_warehouse_city,
               w.address                 AS arrival_warehouse_address,
               w.phone                   AS arrival_warehouse_phone,
               tu_c.full_name            AS created_by_name,
               tu_a.full_name            AS approved_by_name
        FROM packing_list pl
        LEFT JOIN customer  c  ON c.id  = pl.customer_id  AND c.tenant_id  = pl.tenant_id
        LEFT JOIN container co ON co.id = pl.container_id AND co.tenant_id = pl.tenant_id
        LEFT JOIN warehouse w  ON w.id  = pl.arrival_warehouse_id AND w.tenant_id = pl.tenant_id
        LEFT JOIN tenant_user tu_c ON tu_c.id::text = pl.created_by::text  AND tu_c.tenant_id = pl.tenant_id
        LEFT JOIN tenant_user tu_a ON tu_a.id::text = pl.approved_by::text AND tu_a.tenant_id = pl.tenant_id
        WHERE pl.tenant_id = %s AND pl.id = %s
        LIMIT 1
        """,
        (tenant_id, pl_id),
    )
    return rows[0] if rows else None


def get_items_for_packing_list(tenant_id: str, pl_id: str) -> list[dict[str, Any]]:
    """Return all items for a packing list (join enforces tenant scope)."""
    return execute_with_tenant(
        tenant_id,
        """
        SELECT pli.*
        FROM packing_list_item pli
        JOIN packing_list pl ON pl.id = pli.packing_list_id
        WHERE pl.tenant_id = %s AND pl.id = %s
        ORDER BY pli.carton_tag ASC
        """,
        (tenant_id, pl_id),
    )


# ---------------------------------------------------------------------------
# Manifest export data
# ---------------------------------------------------------------------------


def get_manifest_for_export(tenant_id: str, manifest_id: str) -> dict[str, Any] | None:
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT m.*,
               co.container_number,
               co.vessel_name,
               co.voyage_number,
               co.shipping_line,
               co.origin,
               co.destination,
               co.ship_date,
               co.departure_date,
               co.estimated_arrival_date,
               co.actual_arrival_date,
               tu.full_name AS verified_by_name
        FROM manifest m
        LEFT JOIN container co ON co.id = m.container_id AND co.tenant_id = m.tenant_id
        LEFT JOIN tenant_user tu ON tu.id::text = m.verified_by::text AND tu.tenant_id = m.tenant_id
        WHERE m.tenant_id = %s AND m.id = %s
        LIMIT 1
        """,
        (tenant_id, manifest_id),
    )
    return rows[0] if rows else None


def get_items_for_manifest(
    tenant_id: str,
    container_id: str,
    *,
    customer_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return approved packing list items for a container with customer and packing list metadata.

    Ordered alphabetically by customer name (case-insensitive), then by packing list creation
    time and carton tag so multi-packing-list customers are always collated together.
    """
    conditions = [
        "pl.tenant_id = %s",
        "pl.container_id = %s",
        "pl.status = 'approved'",
    ]
    params: list[Any] = [tenant_id, container_id]
    if customer_id:
        conditions.append("pl.customer_id = %s")
        params.append(customer_id)
    where_clause = " AND ".join(conditions)
    return execute_with_tenant(
        tenant_id,
        f"""
        SELECT pli.*,
               pl.id::text        AS packing_list_id,
               pl.reference       AS packing_list_reference,
               pl.supplier_name   AS supplier_name,
               pl.customer_id::text AS customer_id,
               c.name             AS customer_name,
               c.phone            AS customer_phone
        FROM packing_list_item pli
        JOIN packing_list pl ON pl.id = pli.packing_list_id
        JOIN customer c ON c.id = pl.customer_id AND c.tenant_id = pl.tenant_id
        WHERE {where_clause}
        ORDER BY LOWER(COALESCE(c.name, '')) ASC, pl.customer_id ASC, pl.created_at ASC, pli.carton_tag ASC
        """,
        tuple(params),
    )


# ---------------------------------------------------------------------------
# Billing export data
# ---------------------------------------------------------------------------


def get_misc_charges_for_export(tenant_id: str, billing_id: str) -> list[dict[str, Any]]:
    """misc_charge has no RLS (no tenant_id column) — scoped via billing_id,
    same posture as services/billing/repository.py::get_misc_charges().
    """
    return execute_with_tenant(
        tenant_id,
        "SELECT description, amount_ngn FROM misc_charge WHERE billing_id = %s ORDER BY created_at ASC",
        (billing_id,),
    )


def _credit_adjustment(billing: dict[str, Any]) -> Decimal:
    """Credit the customer held that the invoice absorbed when it was issued, as the negative it is on the invoice."""
    return -Decimal(str(billing.get("credits_applied_ngn") or 0))


def get_billing_for_export(tenant_id: str, billing_id: str) -> dict[str, Any] | None:
    """Return billing row with customer_name, container_number, and aggregated extras."""
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT b.*,
               cu.name              AS customer_name,
               cu.phone             AS customer_phone,
               co.container_number  AS container_number,
               COALESCE((
                   SELECT SUM(cl.carryover_amount_ngn)
                   FROM carryover_ledger cl
                   WHERE cl.tenant_id         = b.tenant_id
                     AND cl.target_billing_id = b.id
                     AND cl.status            = 'applied'
               ), 0) AS carryover_ngn,
               COALESCE((
                   SELECT SUM(sfl.amount_ngn)
                   FROM storage_fee_log sfl
                   WHERE sfl.tenant_id  = b.tenant_id
                     AND sfl.billing_id = b.id
                     AND sfl.waived_at IS NULL
               ), 0) AS storage_fees_ngn
        FROM billing b
        LEFT JOIN customer  cu ON cu.id = b.customer_id  AND cu.tenant_id = b.tenant_id
        LEFT JOIN container co ON co.id = b.container_id AND co.tenant_id = b.tenant_id
        WHERE b.tenant_id = %s AND b.id = %s
        LIMIT 1
        """,
        (tenant_id, billing_id),
    )
    if rows:
        row = dict(rows[0])
        row["adjustments_ngn"] = _credit_adjustment(row)
        return row
    return None


def get_billing_for_container_export(tenant_id: str, container_id: str) -> list[dict[str, Any]]:
    """Return all billing rows for a container with per-row aggregated extras."""
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT b.*,
               cu.name              AS customer_name,
               co.container_number  AS container_number,
               COALESCE((
                   SELECT SUM(cl.carryover_amount_ngn)
                   FROM carryover_ledger cl
                   WHERE cl.tenant_id         = b.tenant_id
                     AND cl.target_billing_id = b.id
                     AND cl.status            = 'applied'
               ), 0) AS carryover_ngn,
               COALESCE((
                   SELECT SUM(sfl.amount_ngn)
                   FROM storage_fee_log sfl
                   WHERE sfl.tenant_id  = b.tenant_id
                     AND sfl.billing_id = b.id
                     AND sfl.waived_at IS NULL
               ), 0) AS storage_fees_ngn
        FROM billing b
        LEFT JOIN customer  cu ON cu.id = b.customer_id  AND cu.tenant_id = b.tenant_id
        LEFT JOIN container co ON co.id = b.container_id AND co.tenant_id = b.tenant_id
        WHERE b.tenant_id    = %s
          AND b.container_id = %s
        ORDER BY cu.name ASC
        """,
        (tenant_id, container_id),
    )
    result = []
    for row in rows:
        r = dict(row)
        r["adjustments_ngn"] = _credit_adjustment(r)
        result.append(r)
    return result


def list_billing_for_export(
    tenant_id: str,
    filters: dict[str, Any],
    limit: int,
    sort_field: str = "created_at",
    sort_direction: str = "DESC",
) -> tuple[list[dict[str, Any]], bool]:
    """Invoices matching the invoice list's filters, in its sort order, and whether more than `limit` matched.

    The filter is the list screen's own (`shared.list_filters.billing_filter`), so an export is exactly what the
    screen shows. Carryover and storage fees are the same aggregates the single-invoice export uses.
    """
    where_clause, params = billing_filter(tenant_id, filters)
    base = f"""
        SELECT b.*,
               cu.name              AS customer_name,
               c.container_number   AS container_number,
               COALESCE((
                   SELECT SUM(cl.carryover_amount_ngn)
                   FROM carryover_ledger cl
                   WHERE cl.tenant_id         = b.tenant_id
                     AND cl.target_billing_id = b.id
                     AND cl.status            = 'applied'
               ), 0) AS carryover_ngn,
               COALESCE((
                   SELECT SUM(sfl.amount_ngn)
                   FROM storage_fee_log sfl
                   WHERE sfl.tenant_id  = b.tenant_id
                     AND sfl.billing_id = b.id
                     AND sfl.waived_at IS NULL
               ), 0) AS storage_fees_ngn
        FROM billing b
        LEFT JOIN customer  cu ON cu.id = b.customer_id  AND cu.tenant_id = b.tenant_id
        LEFT JOIN container c  ON c.id  = b.container_id AND c.tenant_id  = b.tenant_id
        WHERE {where_clause}
    """
    query, page_params = build_paginated_query(base, None, limit, sort_field=f"b.{sort_field}", sort_direction=sort_direction)
    rows = execute_with_tenant(tenant_id, query, {**params, **page_params})
    page, _, has_more = extract_page(rows, limit)
    return page, has_more


def list_containers_for_export(
    tenant_id: str,
    filters: dict[str, Any],
    limit: int,
    sort_field: str = "created_at",
    sort_direction: str = "DESC",
) -> tuple[list[dict[str, Any]], bool]:
    """Containers matching the container list's filters, in its sort order, and whether more than `limit` matched."""
    where_clause, params = container_filter(tenant_id, filters)
    inner = f"""
        SELECT c.*,
               (SELECT COUNT(*) FROM packing_list pl
                WHERE pl.container_id = c.id AND pl.tenant_id = c.tenant_id) AS packing_list_count,
               (SELECT COUNT(*) FROM packing_list pl
                WHERE pl.container_id = c.id AND pl.tenant_id = c.tenant_id
                  AND pl.status = 'approved') AS approved_packing_list_count,
               (SELECT COALESCE(SUM(pli.cbm), 0)
                FROM packing_list_item pli
                JOIN packing_list pl2 ON pl2.id = pli.packing_list_id
                WHERE pl2.container_id = c.id AND pl2.tenant_id = c.tenant_id
                  AND pl2.status <> 'rejected') AS total_cbm_packed
        FROM container c
        WHERE {where_clause}
    """
    base = f"SELECT * FROM ({inner}) AS t WHERE 1=1"
    query, page_params = build_paginated_query(base, None, limit, sort_field=sort_field, sort_direction=sort_direction)
    rows = execute_with_tenant(tenant_id, query, {**params, **page_params})
    page, _, has_more = extract_page(rows, limit)
    return page, has_more


def get_container_by_id(tenant_id: str, container_id: str) -> dict[str, Any] | None:
    rows = execute_with_tenant(
        tenant_id,
        "SELECT id, container_number, status FROM container WHERE tenant_id = %s AND id = %s LIMIT 1",
        (tenant_id, container_id),
    )
    return rows[0] if rows else None


def get_release_note_for_pdf(tenant_id: str, note_id: str) -> dict[str, Any] | None:
    """Return a release_note row joined with customer, container, billing, and
    warehouse for PDF export.

    Ground-truth fix: aliases total_cartons AS carton_count too — the PDF
    generator (export_release_note_pdf.py) reads note["carton_count"], but
    this query previously only returned total_cartons, so the Carton Count
    row on every printed release note always rendered empty.

    Ground-truth fix: selects b.invoice_number (not b.reference_number). The
    billing table has never had a reference_number column, so this query
    raised UndefinedColumn on every call — GET /v1/release-notes/{id}/pdf
    has never worked. Same bug class as the storage_fees_ngn defect in
    services/payment_release/repository.py: a raw-SQL column that no test
    catches because the unit suite mocks execute_with_tenant entirely.
    """
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT rn.*,
               rn.total_cartons     AS carton_count,
               cu.name              AS customer_name,
               cu.phone             AS customer_phone,
               cont.container_number,
               b.invoice_number     AS billing_reference,
               b.total_ngn          AS billing_total_ngn,
               b.amount_paid_ngn    AS billing_amount_paid_ngn,
               b.balance_ngn        AS billing_balance_ngn,
               b.status             AS payment_status,
               w.name               AS warehouse_name,
               w.address            AS warehouse_address,
               w.city               AS warehouse_city,
               w.state              AS warehouse_state,
               w.phone              AS warehouse_phone,
               pr.receipt_number    AS receipt_number,
               tu.full_name         AS issued_by_name,
               COALESCE((
                   SELECT SUM(pu.cartons_count)
                   FROM pickup_record pu
                   WHERE pu.tenant_id       = rn.tenant_id
                     AND pu.release_note_id = rn.id
               ), 0)::int           AS cartons_picked_up
        FROM release_note rn
        LEFT JOIN customer  cu   ON cu.id   = rn.customer_id  AND cu.tenant_id  = rn.tenant_id
        LEFT JOIN container cont ON cont.id  = rn.container_id AND cont.tenant_id = rn.tenant_id
        LEFT JOIN billing   b    ON b.id     = rn.billing_id
        LEFT JOIN warehouse w    ON w.id     = rn.warehouse_id
        LEFT JOIN payment_record pr ON pr.id = rn.payment_record_id
        LEFT JOIN tenant_user tu ON tu.id::text = rn.issued_by::text AND tu.tenant_id = rn.tenant_id
        WHERE rn.tenant_id = %s AND rn.id = %s
        LIMIT 1
        """,
        (tenant_id, note_id),
    )
    return rows[0] if rows else None


def get_payment_for_receipt_pdf(tenant_id: str, payment_id: str) -> dict[str, Any] | None:
    """Return a payment_record row joined with billing, customer, and
    warehouse for the cash receipt PDF export.
    """
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT p.*,
               b.invoice_number    AS billing_reference,
               b.customer_id       AS billing_customer_id,
               b.total_ngn         AS billing_total_ngn,
               tu.full_name        AS received_by_name,
               b.total_ngn - COALESCE((
                   SELECT SUM(p2.amount_ngn)
                   FROM payment_record p2
                   WHERE p2.tenant_id = p.tenant_id
                     AND p2.billing_id = p.billing_id
                     AND (p2.created_at, p2.id::text) <= (p.created_at, p.id::text)
               ), 0)               AS balance_after_ngn,
               cu.name             AS customer_name,
               cu.phone            AS customer_phone,
               cu.address          AS customer_address,
               w.name              AS warehouse_name,
               w.address           AS warehouse_address
        FROM payment_record p
        LEFT JOIN billing  b  ON b.id  = p.billing_id
        LEFT JOIN customer cu ON cu.id = b.customer_id AND cu.tenant_id = p.tenant_id
        LEFT JOIN warehouse w ON w.id  = p.warehouse_id
        LEFT JOIN tenant_user tu ON tu.id::text = p.recorded_by::text AND tu.tenant_id = p.tenant_id
        WHERE p.tenant_id = %s AND p.id = %s
        LIMIT 1
        """,
        (tenant_id, payment_id),
    )
    return rows[0] if rows else None


def get_customer_id_for_user(tenant_id: str, user_id: str) -> str | None:
    """Return the customer.id (as str) for the given user_id, or None."""
    rows = execute_with_tenant(
        tenant_id,
        "SELECT id FROM customer WHERE tenant_id = %s AND user_id = %s LIMIT 1",
        (tenant_id, user_id),
    )
    return str(rows[0]["id"]) if rows else None


def get_tenant_branding(tenant_id: str) -> dict[str, Any]:
    """Return branding_config JSONB for a tenant (PLATFORM scope)."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT company_name, branding_config FROM tenant WHERE id = %s LIMIT 1",
        (tenant_id,),
    )
    if not rows:
        return {}
    row = rows[0]
    branding: dict[str, Any] = row.get("branding_config") or {}
    branding.setdefault("company_name", row.get("company_name") or "")
    return branding


# ---------------------------------------------------------------------------
# Import helpers
# ---------------------------------------------------------------------------


def get_tenant_customers(tenant_id: str) -> list[dict[str, Any]]:
    """Return all customers for this tenant (id, name)."""
    return execute_with_tenant(
        tenant_id,
        "SELECT id, name FROM customer WHERE tenant_id = %s ORDER BY name ASC",
        (tenant_id,),
    )


def get_next_carton_sequence(tenant_id: str, container_id: str) -> int:
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT GREATEST(
            COUNT(*),
            COALESCE(
                MAX(
                    CASE
                        WHEN pli.carton_tag ~ '-[0-9]+$'
                        THEN substring(pli.carton_tag FROM '([0-9]+)$')::int
                        ELSE 0
                    END
                ),
                0
            )
        ) AS cnt
        FROM packing_list_item pli
        JOIN packing_list pl ON pl.id = pli.packing_list_id
        WHERE pl.tenant_id = %s AND pl.container_id = %s
        """,
        (tenant_id, container_id),
    )
    return int(rows[0]["cnt"]) + 1 if rows else 1


def get_existing_tracking_code(
    tenant_id: str,
    customer_id: str,
    received_date: Any,
    container_id: str | None = None,
) -> str | None:
    if container_id:
        rows = execute_with_tenant(
            tenant_id,
            """
            SELECT pli.tracking_code
            FROM packing_list_item pli
            JOIN packing_list pl ON pl.id = pli.packing_list_id
            WHERE pl.tenant_id = %s
              AND pl.container_id = %s
              AND pl.customer_id = %s
              AND pli.received_date = %s
              AND pl.status <> 'rejected'
            LIMIT 1
            """,
            (tenant_id, container_id, customer_id, received_date),
        )
    else:
        rows = execute_with_tenant(
            tenant_id,
            """
            SELECT pli.tracking_code
            FROM packing_list_item pli
            JOIN packing_list pl ON pl.id = pli.packing_list_id
            WHERE pl.tenant_id = %s
              AND pl.customer_id = %s
              AND pli.received_date = %s
              AND pl.status <> 'rejected'
            LIMIT 1
            """,
            (tenant_id, customer_id, received_date),
        )
    return rows[0]["tracking_code"] if rows else None


def get_next_tracking_sequence(tenant_id: str, date_prefix: str) -> int:
    like_pattern = date_prefix + "%"
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT COUNT(DISTINCT pli.tracking_code) AS cnt
        FROM packing_list_item pli
        JOIN packing_list pl ON pl.id = pli.packing_list_id
        WHERE pl.tenant_id = %s AND pli.tracking_code LIKE %s
        """,
        (tenant_id, like_pattern),
    )
    return int(rows[0]["cnt"]) + 1 if rows else 1


def get_next_pl_reference(tenant_id: str) -> str:
    """Generate the next PL reference for this tenant in PL-YYYYMMDD-NNN format.

    `packing_list.reference` is NOT NULL (migration 031) — every INSERT must
    supply one. Mirrors `services/packing_list/repository.py`'s helper of
    the same name/format so references stay consistent regardless of which
    flow created the packing list.
    """
    from datetime import UTC, datetime

    date_str = datetime.now(tz=UTC).strftime("%Y%m%d")
    prefix = f"PL-{date_str}-"
    rows = execute_with_tenant(
        tenant_id,
        "SELECT COUNT(*) AS cnt FROM packing_list WHERE tenant_id = %s AND reference LIKE %s",
        (tenant_id, prefix + "%"),
    )
    seq = (int(rows[0]["cnt"]) + 1) if rows else 1
    return f"{prefix}{seq:03d}"


def create_packing_list(tenant_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Insert an imported packing list, ready for review.

    Imported lists land in `pending_approval`, not `draft`. `draft` means "still
    being typed up" — but an imported file is complete on arrival, so there is
    nothing to finish before submitting it. Landing in draft forced staff to
    submit every row one at a time (a real manifest creates 68+) before bulk
    approve would touch them, which is what `wrong_status:draft` was reporting.

    The review gate itself is unchanged: pending_approval -> approved still
    requires a second person (see bulk_approve_packing_lists' self-approval
    guard).
    """
    return execute_write_with_tenant(
        tenant_id,
        """
        INSERT INTO packing_list (tenant_id, container_id, customer_id, status, created_by, reference)
        VALUES (
            %(tenant_id)s, %(container_id)s, %(customer_id)s,
            'pending_approval', %(created_by)s, %(reference)s
        )
        RETURNING *
        """,
        data,
    )


def insert_packing_list_items(tenant_id: str, items: list[dict[str, Any]]) -> None:
    for item in items:
        execute_write_with_tenant(
            tenant_id,
            """
            INSERT INTO packing_list_item (
                packing_list_id, description, weight_dispatch_kg, weight_actual_kg,
                carton_tag, tracking_code, cbm, length_cm, width_cm, height_cm,
                received_date
            ) VALUES (
                %(packing_list_id)s, %(description)s, %(weight_dispatch_kg)s,
                %(weight_actual_kg)s, %(carton_tag)s, %(tracking_code)s, %(cbm)s,
                %(length_cm)s, %(width_cm)s, %(height_cm)s, %(received_date)s
            )
            RETURNING id
            """,
            item,
        )


# ---------------------------------------------------------------------------
# Manifest import — find-or-create helpers
# ---------------------------------------------------------------------------


def find_container_by_number(tenant_id: str, container_number: str) -> dict[str, Any] | None:
    """Return the container row matching container_number, or None."""
    rows = execute_with_tenant(
        tenant_id,
        "SELECT * FROM container WHERE tenant_id = %s AND container_number = %s LIMIT 1",
        (tenant_id, container_number),
    )
    return rows[0] if rows else None


def create_container(tenant_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Create a new container. Fields are set only at creation — never called on re-import."""
    return execute_write_with_tenant(
        tenant_id,
        """
        INSERT INTO container (
            tenant_id, container_number, parcel_number, destination,
            ship_date, departure_date, estimated_arrival_date, created_by
        ) VALUES (
            %(tenant_id)s, %(container_number)s, %(parcel_number)s, %(destination)s,
            %(ship_date)s, %(departure_date)s, %(estimated_arrival_date)s, %(created_by)s
        )
        RETURNING *
        """,
        data,
    )


def find_customer_by_phone(tenant_id: str, phone: str) -> dict[str, Any] | None:
    """Return a customer matching the given phone (already normalized), or None."""
    rows = execute_with_tenant(
        tenant_id,
        "SELECT id, name, phone FROM customer WHERE tenant_id = %s AND phone = %s LIMIT 1",
        (tenant_id, phone),
    )
    return rows[0] if rows else None


def find_customer_by_name(tenant_id: str, name: str) -> dict[str, Any] | None:
    """Return a customer matching the given name exactly (case-insensitive), or None."""
    rows = execute_with_tenant(
        tenant_id,
        "SELECT id, name, phone FROM customer WHERE tenant_id = %s AND LOWER(name) = LOWER(%s) LIMIT 1",
        (tenant_id, name),
    )
    return rows[0] if rows else None


def create_customer(tenant_id: str, name: str, phone: str | None) -> dict[str, Any] | None:
    """Create a new customer with just name + phone (manifest import auto-creation)."""
    return execute_write_with_tenant(
        tenant_id,
        """
        INSERT INTO customer (tenant_id, name, phone)
        VALUES (%s, %s, %s)
        RETURNING id, name, phone
        """,
        (tenant_id, name, phone),
    )


def find_packing_list(tenant_id: str, container_id: str, customer_id: str) -> dict[str, Any] | None:
    """Return an editable packing list for (container, customer), or the latest one if none is editable."""
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT * FROM packing_list
        WHERE tenant_id = %s AND container_id = %s AND customer_id = %s
        ORDER BY CASE WHEN status IN ('draft', 'pending_approval') THEN 0 ELSE 1 END,
                 created_at DESC
        LIMIT 1
        """,
        (tenant_id, container_id, customer_id),
    )
    return rows[0] if rows else None


def find_existing_item_by_delivery_note(
    tenant_id: str, packing_list_id: str, delivery_note_number: str, bale_no: str | None = None
) -> dict[str, Any] | None:
    """Return an existing packing_list_item matching this parcel, or None.

    Dedupe key for manifest re-imports: (delivery_note_number, bale_no) within
    a packing list.

    The bale number is part of the key, not decoration. One delivery note
    routinely covers several physical bales, each its own manifest row with its
    own bale number and weight — in the real STL409 export, customer
    HM(UNIQUEWEARS) has three bales (5, 4, 3) under delivery note 0079283.
    Keying on the delivery note alone treated those as re-imports of one parcel
    and dropped all but the first, losing real cargo on the very first import.

    Carton/bag rows carry no bale number; there the delivery note alone is the
    key, matched with IS NULL so those rows still dedupe correctly.
    """
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT pli.id
        FROM packing_list_item pli
        JOIN packing_list pl ON pl.id = pli.packing_list_id
        WHERE pl.tenant_id = %(tenant_id)s
          AND pli.packing_list_id = %(packing_list_id)s
          AND pli.delivery_note_number = %(delivery_note_number)s
          AND pli.bale_no IS NOT DISTINCT FROM %(bale_no)s
        LIMIT 1
        """,
        {
            "tenant_id": tenant_id,
            "packing_list_id": packing_list_id,
            "delivery_note_number": delivery_note_number,
            "bale_no": bale_no,
        },
    )
    return rows[0] if rows else None


def insert_manifest_items(tenant_id: str, items: list[dict[str, Any]]) -> None:
    """Insert manifest-import packing_list_item rows (bulk-quantity model)."""
    for item in items:
        execute_write_with_tenant(
            tenant_id,
            """
            INSERT INTO packing_list_item (
                packing_list_id, description, weight_actual_kg,
                carton_tag, tracking_code, cbm, received_date,
                delivery_note_number, quantity, quantity_raw, package_unit,
                bale_type, bale_no,
                original_receipt_number, delivery_zone, on_hold, hold_reason
            ) VALUES (
                %(packing_list_id)s, %(description)s, %(weight_actual_kg)s,
                %(carton_tag)s, %(tracking_code)s, %(cbm)s, %(received_date)s,
                %(delivery_note_number)s, %(quantity)s, %(quantity_raw)s, %(package_unit)s,
                %(bale_type)s, %(bale_no)s,
                %(original_receipt_number)s, %(delivery_zone)s, %(on_hold)s, %(hold_reason)s
            )
            RETURNING id
            """,
            item,
        )


def get_cashbook_payments(
    tenant_id: str,
    filters: dict[str, Any],
    limit: int = 10_000,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch recorded payments (including negative reversals) for the Daily Cashbook export."""
    conditions = ["pr.tenant_id = %(tenant_id)s"]
    params: dict[str, Any] = {"tenant_id": tenant_id, "limit": limit + 1}

    if filters.get("created_after"):
        conditions.append("pr.created_at >= %(created_after)s::timestamptz")
        params["created_after"] = filters["created_after"]
    if filters.get("created_before"):
        conditions.append("pr.created_at <= %(created_before)s::timestamptz")
        params["created_before"] = filters["created_before"]
    if filters.get("payment_method"):
        conditions.append("pr.payment_method = %(payment_method)s")
        params["payment_method"] = filters["payment_method"]

    where_sql = " AND ".join(conditions)
    rows = execute_with_tenant(
        tenant_id,
        f"""
        SELECT pr.id,
               pr.payment_date,
               pr.created_at,
               pr.receipt_number,
               pr.payment_method,
               pr.reference_number,
               pr.amount_ngn,
               CASE WHEN pr.reversal_of_payment_id IS NOT NULL THEN 'Reversal' ELSE 'Receipt' END AS entry_type,
               pr.notes,
               b.invoice_number,
               c.name AS customer_name,
               c.phone AS customer_phone,
               co.container_number,
               u.full_name AS recorded_by_name
        FROM payment_record pr
        LEFT JOIN billing b ON b.id = pr.billing_id AND b.tenant_id = pr.tenant_id
        LEFT JOIN customer c ON c.id = b.customer_id AND c.tenant_id = b.tenant_id
        LEFT JOIN container co ON co.id = b.container_id AND co.tenant_id = b.tenant_id
        LEFT JOIN tenant_user u ON u.id = pr.recorded_by AND u.tenant_id = pr.tenant_id
        WHERE {where_sql}
        ORDER BY pr.payment_date DESC, pr.created_at DESC
        LIMIT %(limit)s
        """,
        params,
    )
    truncated = len(rows) > limit
    return rows[:limit], truncated


def get_approved_bank_refunds_for_payout(
    tenant_id: str,
    limit: int = 5_000,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch approved bank-transfer refunds with decrypted beneficiary details for bulk bank payout."""
    from shared.encryption import decrypt_field

    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT rr.id,
               rr.refund_type,
               COALESCE(rr.amount_approved_ngn, rr.amount_ngn) AS payout_amount_ngn,
               rr.bank_name,
               rr.account_number,
               rr.account_name,
               rr.approved_at,
               c.name AS customer_name,
               b.invoice_number
        FROM refund_request rr
        LEFT JOIN customer c ON c.id = rr.customer_id AND c.tenant_id = rr.tenant_id
        LEFT JOIN billing b ON b.id = rr.billing_id AND b.tenant_id = rr.tenant_id
        WHERE rr.tenant_id = %s
          AND rr.status = 'approved'
          AND COALESCE(rr.customer_choice, 'immediate_refund') <> 'credit_next_shipment'
          AND rr.bank_name IS NOT NULL
        ORDER BY rr.approved_at ASC NULLS LAST, rr.created_at ASC
        LIMIT %s
        """,
        (tenant_id, limit + 1),
    )
    truncated = len(rows) > limit
    decrypted: list[dict[str, Any]] = []
    for row in rows[:limit]:
        item = dict(row)
        item["account_number"] = decrypt_field(item.get("account_number")) or ""
        item["account_name"] = decrypt_field(item.get("account_name")) or ""
        short_id = str(item["id"])[:8].upper()
        inv = item.get("invoice_number") or short_id
        item["narration"] = f"ShipX Refund {inv}"
        decrypted.append(item)
    return decrypted, truncated
