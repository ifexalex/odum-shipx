"""The manifest PDFs (audit FD-39, FD-40, FD-41): summary and offload formats, built on ``pdf_theme``.

Two formats share the container header and verification block:
- **Summary** (``generate_manifest_pdf``): one row per customer (cartons, weight, CBM) with totals.
- **Offload** (``generate_manifest_offload_pdf``): every customer in alphabetical order (A-Z), with all items
  across all of that customer's approved packing lists collated into one itemized checklist per customer,
  plus container grand totals and warehouse sign-off lines. Also supports a single-customer offload sheet.
"""

from collections.abc import Sequence
from io import BytesIO
from typing import Any

from reportlab.lib.units import cm
from reportlab.platypus import Flowable, Spacer

from . import pdf_theme as t


def customer_rows(items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """One summary per customer, collated by customer_id (or name) in alphabetical order."""
    groups = group_customer_items(items)
    return [
        {
            "customer_id": g["customer_id"],
            "customer_name": g["customer_name"],
            "cartons": g["cartons"],
            "weight_kg": g["weight_kg"],
            "cbm": g["cbm"],
        }
        for g in groups
    ]


def group_customer_items(items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collate items across all packing lists per customer, sorted alphabetically A-Z by customer name.

    Each returned group holds:
      - ``customer_id``, ``customer_name``, ``customer_phone``
      - ``packing_list_references``: unique non-empty packing list references in order of appearance
      - ``items``: all packing-list items belonging to that customer in this container
      - ``cartons``, ``weight_kg``, ``cbm``: combined customer totals
    """
    by_key: dict[str, dict[str, Any]] = {}
    for item in items:
        name = str(item.get("customer_name") or t.MISSING)
        cid = str(item.get("customer_id") or "")
        key = cid or name
        group: dict[str, Any] | None = by_key.get(key)
        if group is None:
            group = {
                "customer_id": cid or None,
                "customer_name": name,
                "customer_phone": str(item.get("customer_phone") or "").strip() or None,
                "packing_list_references": [],
                "items": [],
                "cartons": 0,
                "weight_kg": 0.0,
                "cbm": 0.0,
            }
            by_key[key] = group
        elif not group["customer_phone"] and item.get("customer_phone"):
            group["customer_phone"] = str(item["customer_phone"]).strip() or None

        pl_refs: list[str] = group["packing_list_references"]
        pl_ref = str(item.get("packing_list_reference") or "").strip()
        if pl_ref and pl_ref not in pl_refs:
            pl_refs.append(pl_ref)

        group_items: list[dict[str, Any]] = group["items"]
        group_items.append(item)
        group["cartons"] = int(group["cartons"]) + int(item.get("quantity") or 1)
        group["weight_kg"] = float(group["weight_kg"]) + float(
            item.get("weight_actual_kg") or item.get("weight_dispatch_kg") or 0
        )
        group["cbm"] = float(group["cbm"]) + float(item.get("cbm") or 0)

    return sorted(
        by_key.values(),
        key=lambda g: (str(g["customer_name"]).casefold(), str(g["customer_id"] or "")),
    )


def _container_facts(manifest: dict[str, Any], container: str) -> list[tuple[str, str]]:
    arrived = manifest.get("actual_arrival_date")
    return [
        ("Container", container),
        ("Vessel", str(manifest.get("vessel_name") or t.MISSING)),
        ("Voyage", str(manifest.get("voyage_number") or t.MISSING)),
        ("Shipping line", str(manifest.get("shipping_line") or t.MISSING)),
        ("Route", " to ".join(str(manifest[k]) for k in ("origin", "destination") if manifest.get(k)) or t.MISSING),
        ("Departed", t.day(manifest.get("departure_date") or manifest.get("ship_date"))),
        ("Arrived" if arrived else "Expected", t.day(arrived or manifest.get("estimated_arrival_date"))),
    ]


def generate_manifest_pdf(brand: t.Brand, manifest: dict[str, Any], items: Sequence[dict[str, Any]]) -> BytesIO:
    """Render the summary manifest (one row per customer).

    Args:
        brand: The tenant's branding (``pdf_theme.Brand``).
        manifest: The manifest row as ``get_manifest_for_export`` returns it (with the container's details).
        items: Every packing-list item in the container, with ``customer_name``.
    """
    container = str(manifest.get("container_number") or t.MISSING)
    rows = customer_rows(items)
    body: list[Flowable] = [
        t.facts_grid(_container_facts(manifest, container)),
        *t.section(f"Customers ({t.count(len(rows))})"),
        t.DataTable(
            [
                t.Column("Customer", 4.0),
                t.Column("Cartons", 1.2, "right"),
                t.Column("Weight kg", 1.4, "right"),
                t.Column("CBM", 1.2, "right"),
            ],
            [[r["customer_name"], t.count(r["cartons"]), t.kg(r["weight_kg"]), t.cbm(r["cbm"])] for r in rows],
            totals=[
                "Total",
                t.count(sum(r["cartons"] for r in rows)),
                t.kg(sum(r["weight_kg"] for r in rows)),
                t.cbm(sum(r["cbm"] for r in rows)),
            ],
            brand=brand.color,
        ).build(),
        *t.section("Verification"),
        t.facts_grid(
            [
                ("Status", t.humanise(manifest.get("verification_status"))),
                ("Verified by", str(manifest.get("verified_by_name") or "Not verified yet")),
                ("Verified on", t.day(manifest.get("verified_at"))),
            ]
        ),
    ]
    return t.render(
        brand,
        "Manifest",
        container,
        body,
        facts=[("Printed", t.moment(t.now()))],
        subject=f"Manifest for container {container}",
    )


_OFFLOAD_COLUMNS = [
    t.Column("#", 0.5, "right"),
    t.Column("Tag", 1.4),
    t.Column("PL Ref", 1.3),
    t.Column("Description", 3.1),
    t.Column("Type", 0.9),
    t.Column("Qty", 0.7, "right"),
    t.Column("CBM", 1.0, "right"),
    t.Column("Wt kg", 1.1, "right"),
    t.Column("Check", 0.7, "right"),
]


def _offload_item_row(index: int, item: dict[str, Any]) -> list[str]:
    weight = item.get("weight_actual_kg") if item.get("weight_actual_kg") is not None else item.get("weight_dispatch_kg")
    unit = t.humanise(item.get("package_unit")) if item.get("package_unit") else "Carton"
    return [
        str(index),
        str(item.get("carton_tag") or t.MISSING),
        str(item.get("packing_list_reference") or t.MISSING),
        str(item.get("description") or t.MISSING),
        unit,
        t.count(int(item.get("quantity") or 1)),
        t.cbm(item.get("cbm")),
        t.kg(weight),
        "[  ]",
    ]


def generate_manifest_offload_pdf(
    brand: t.Brand,
    manifest: dict[str, Any],
    items: Sequence[dict[str, Any]],
    *,
    single_customer: bool = False,
) -> BytesIO:
    """Render the detailed container offload manifest with all items collated per customer (A-Z).

    Args:
        brand: The tenant's branding (``pdf_theme.Brand``).
        manifest: The manifest row as ``get_manifest_for_export`` returns it.
        items: Approved packing-list items across the container (or for one customer when
            ``single_customer=True``), carrying ``customer_id``, ``customer_name``,
            ``customer_phone``, and ``packing_list_reference``.
        single_customer: When True, titles the document for a single customer's combined items.
    """
    container = str(manifest.get("container_number") or t.MISSING)
    groups = group_customer_items(items)
    total_cartons = sum(g["cartons"] for g in groups)
    total_weight = sum(g["weight_kg"] for g in groups)
    total_cbm = sum(g["cbm"] for g in groups)

    facts = [
        *_container_facts(manifest, container),
        ("Customers", t.count(len(groups))),
        ("Total packages", f"{t.count(total_cartons)} ({t.cbm(total_cbm)} CBM · {t.kg(total_weight)} kg)"),
    ]
    body: list[Flowable] = [t.facts_grid(facts)]

    for customer_idx, group in enumerate(groups, start=1):
        heading = group["customer_name"] if single_customer else f"{customer_idx}. {group['customer_name']}"
        body.extend(t.section(heading))

        meta_parts: list[str] = []
        if group["customer_phone"]:
            meta_parts.append(f"Phone: {group['customer_phone']}")
        pl_refs = group["packing_list_references"]
        if pl_refs:
            pl_label = "Packing list" if len(pl_refs) == 1 else f"Packing lists ({len(pl_refs)})"
            meta_parts.append(f"{pl_label}: {', '.join(pl_refs)}")
        meta_parts.append(f"{t.count(group['cartons'])} packages · {t.cbm(group['cbm'])} CBM · {t.kg(group['weight_kg'])} kg")
        body.append(t.para(" · ".join(meta_parts), "small"))
        body.append(Spacer(1, 0.15 * cm))

        rows = [_offload_item_row(i, item) for i, item in enumerate(group["items"], start=1)]
        totals = [
            "",
            "Subtotal",
            "",
            f"{t.count(len(group['items']))} line{'s' if len(group['items']) != 1 else ''}",
            "",
            t.count(group["cartons"]),
            t.cbm(group["cbm"]),
            t.kg(group["weight_kg"]),
            "",
        ]
        body.append(t.DataTable(_OFFLOAD_COLUMNS, rows, totals=totals, brand=brand.color).build())

    if not groups:
        body.extend(t.section("Items"))
        body.append(t.para("No approved packing-list items on this manifest yet.", "small"))

    if not single_customer and groups:
        body.extend(t.section("Container totals"))
        body.append(
            t.DataTable(
                [
                    t.Column("Customers", 2.0, "right"),
                    t.Column("Total lines", 2.0, "right"),
                    t.Column("Total packages", 2.0, "right"),
                    t.Column("Total weight kg", 2.0, "right"),
                    t.Column("Total CBM", 2.0, "right"),
                ],
                [
                    [
                        t.count(len(groups)),
                        t.count(sum(len(g["items"]) for g in groups)),
                        t.count(total_cartons),
                        t.kg(total_weight),
                        t.cbm(total_cbm),
                    ]
                ],
                brand=brand.color,
                zebra=False,
            ).build()
        )

    body.extend(t.section("Offload & verification sign-off"))
    body.append(
        t.facts_grid(
            [
                ("Manifest status", t.humanise(manifest.get("verification_status"))),
                ("Verified by", str(manifest.get("verified_by_name") or "Not verified yet")),
                ("Verified on", t.day(manifest.get("verified_at"))),
            ]
        )
    )
    body.append(t.signature_lines(["Offloaded by (Warehouse)", "Checked by (Nigeria Office)"]))

    if single_customer and groups:
        title = "Customer offload list"
        subject = f"Combined offload list for {groups[0]['customer_name']} — container {container}"
    else:
        title = "Offload manifest"
        subject = f"Offload manifest for container {container}"

    return t.render(
        brand,
        title,
        container,
        body,
        facts=[("Printed", t.moment(t.now()))],
        subject=subject,
    )
