# Task 19 — Excel Import/Export Service

## Objective

Implement all Excel export (packing list, manifest, billing) and import (packing list) functionality using `openpyxl` for .xlsx generation and parsing. Exports are generated as .xlsx files, stored in S3, and returned via presigned download URLs.

## Depends On

- Task 06 (shared layer), Task 08 (packing list), Task 09 (manifest), Task 11 (billing)

## Files

```
services/excel/
├── __init__.py
├── handler.py               # Lambda entry point for all export/import routes
├── service.py               # Orchestration: fetch data → generate → upload S3
├── export_packing_list.py        # Packing list .xlsx generator
├── pdf_theme.py             # The one PDF theme (FD-41): fonts, tokens, formats, brand block, pages, tables
├── export_invoice_pdf.py    # The invoice PDF (FD-39)
├── export_manifest_pdf.py   # The manifest PDF (FD-39)
├── export_packing_list_pdf.py    # The packing list PDF
├── export_release_note_pdf.py    # The release note PDF (QR holds the bare reference, FD-42)
├── export_receipt_pdf.py    # The payment receipt PDF
├── export_manifest.py       # Manifest .xlsx generator
├── export_billing.py        # Billing .xlsx generator
├── import_packing_list.py   # Packing list .xlsx parser + validator (exact header)
├── import_manifest.py       # Manifest .xlsx parser — flexible header-alias matching (Task 040)
├── _import_helpers.py       # Shared parse helpers (positive decimal, date, CBM) used by both importers
├── repository.py            # Queries to fetch export data (incl. release_note_for_pdf)
└── models.py                # Request/response models for import/export
```

## Routes

| Method | Path | Roles | Description |
|---|---|---|---|
| GET | `/v1/packing-lists/{id}/export` | china_office_staff, tenant_admin, nigeria_office_staff | Export single packing list (`?format=xlsx\|csv`) |
| GET | `/v1/packing-lists/{id}/pdf` | china_office_staff, tenant_admin, nigeria_office_staff, customer (own only, `pending_approval`/`approved` only; a draft or rejected list is 404, JD-6 A, 2026-12-09) | Branded A4 PDF; 5-min presigned URL; EXPORT audit |
| GET | `/v1/billing/{id}/pdf` | nigeria_office_staff, tenant_admin, customer (own only) | **The invoice** (FD-39, 2026-11-21): branded A4 PDF; 5-min link; EXPORT audit |
| GET | `/v1/manifests/{id}/pdf` | platform_admin, tenant_admin, china_office_staff, nigeria_office_staff | **The manifest** (FD-39): branded A4 PDF; 5-min link; EXPORT audit |
| GET | `/v1/release-notes/{id}/pdf` | nigeria_office_staff, tenant_admin, warehouse_attendant, customer (own only) | Branded A4 PDF with QR code; 5-min presigned URL; EXPORT audit |
| GET | `/v1/payments/{id}/receipt/pdf` | nigeria_office_staff, tenant_admin, customer (own only) | Branded A4 cash-receipt PDF with QR code; 5-min presigned URL; EXPORT audit |
| GET | `/v1/manifests/{id}/export` | china_office_staff, tenant_admin, nigeria_office_staff | Export manifest (`?format=xlsx\|csv`) |
| GET | `/v1/billing/{id}/export` | tenant_admin, nigeria_office_staff, customer (own only) | Export billing (`?format=xlsx\|csv`). ~~The `pdf` format doubled as the customer's downloadable invoice~~ — replaced by `/v1/billing/{id}/pdf` (FD-39) |
| GET | `/v1/containers/{id}/billing/export` | tenant_admin, nigeria_office_staff | Export all billing for a container (`?format=xlsx\|csv`) |
| GET | `/v1/billing/report/export` | tenant_admin | **Report export** (2026-11-20): the reports page's billing by container for its period, every container (`?created_after=&created_before=&format=xlsx\|csv`) |
| GET | `/v1/billing/export` | tenant_admin | **List export** (2026-11-16; tenant admin only since 2026-11-17, owner decision): every invoice matching the invoice list's filters and sort (`?format=xlsx\|csv`) |
| GET | `/v1/containers/export` | tenant_admin, nigeria_office_staff, china_office_staff | **List export** (2026-11-16): every container matching the container list's filters and sort (`?format=xlsx\|csv`) |
| POST | `/v1/packing-lists/import/presigned-url` | china_office_staff | Get a cloud-neutral **PUT** presigned URL for an import .xlsx (`content_type` must be the xlsx MIME type); returns `{ upload_url, upload_method, upload_headers, file_key }`. Reused unchanged by the manifest import flow below — there is no second presigned-url endpoint. |
| POST | `/v1/packing-lists/import` | china_office_staff | Import packing list from .xlsx (exact header, pre-existing container + customers required) |
| POST | `/v1/manifests/import` | china_office_staff | Import a China-side freight-forwarder manifest .xlsx (flexible header matching; auto-creates container/customers/packing lists) — see "Manifest Import" below |

### PDF documents (FD-39 to FD-42, 2026-11-21)

**One document per record, built on one theme.** `pdf_theme.py` holds everything about how a document looks; each `export_*_pdf.py` describes only its content. The server PDF is the single version of each document (owner decision, 2026-11-21): the browser print pages (`/packing-lists/:id/print`, `/release-notes/:id/print`) are retired and "Print" opens the PDF.

- **Fonts**: Noto Sans (with ₦) and a Noto Sans SC subset (GB2312) embedded from `shared/fonts/` (OFL; see its README). `markup()` escapes `&`, `<`, `>` in every value (a description typed as `<b>` used to break the PDF) and sets Chinese runs in the Chinese font. `missing_glyphs()` names anything neither font can draw. No built-in Helvetica/Times anywhere, including reportlab's defaults for a page's first font, table cells and drawings.
- **Look**: token colours (ink, lines, the app's green `#1c7922` by default, never `#1a56db`), the type scale scaled for print. The tenant's brand colour rules the brand block and table headers.
- **Values**: as the app formats them: `₦174,375`, CBM to 3 decimals, kg to 1, half-up rounding, "21 Nov 2026" and "21 Nov 2026, 12:58 WAT" in Lagos time, statuses as words ("Released with outstanding"). No `utcnow`.
- **Pages**: the brand block opens page one (logo or initials tile, name, tagline, address, phone · email; the title, reference and key facts on the right). Later pages carry a running header. Every page ends with the tenant's document footer and "Page n of N". Tables wrap cells (long tags break) and repeat their header row. PDF title, author (the company), subject and creator are set.
- **Logo**: `service._brand()` reads `branding_config.logo_key` from storage only under `{tenant_id}/branding/logo/` (FD-29); an unreadable logo leaves the initials.
- **Links**: five minutes, `Content-Disposition: inline; filename="{Company}_{kind}_{reference}.pdf"` signed into the link (spreadsheets: `attachment`), EXPORT audit per download.

| Document | Route | Contents |
| --- | --- | --- |
| Invoice | `GET /v1/billing/{id}/pdf` | Number, issue date, status; bill-to and phone; container, cartons, total CBM, due date; lines: shipping (CBM × $rate per CBM × ₦exchange per $), each extra charge, storage fees, carryover, credit applied (negative); total due, paid, outstanding (red when owed); how to pay: instant bank transfer or card in the customer's account when the tenant is accepting payments (`card_checkout.accepting_payments`), else its contact details. The tenant's own bank account is never printed (retired 2026-12-06, owner's decision: customers pay by DVA or card only). A cancelled invoice shows its reason instead. |
| Packing list | `GET /v1/packing-lists/{id}/pdf` | Reference, status, printed time; customer and phone, container, arrival warehouse, delivery and loading dates; items: tag, description, type, qty, L × W × H, CBM, dispatch and actual kg, with totals; packed by / approved by with dates. The old "APPROVED" stamp drawn over its own border is gone (status is in the header). |
| Release note | `GET /v1/release-notes/{id}/pdf` | Reference, issued, valid until, status; customer, phone, container, invoice, cartons authorised ("(partial release)"), pick-up address and phone, document no., packing list invoices, cartons still to collect, payment status and amounts or "On credit, granted by"; every carton tag with a drawn "Collected" box; QR code holding the **bare reference** (FD-42; the warehouse scanner opens it; it held `RELEASE:{ref}`, which found nothing); four signature lines; terms. |
| Receipt | `GET /v1/payments/{id}/receipt/pdf` | Number and date; amount in figures and words; received from and phone, method, payment reference, bank, cheque, where received, paper receipt no.; invoice, invoice total, this payment, balance after this payment; received by (name) and signature lines. |
| Manifest | `GET /v1/manifests/{id}/pdf` | Container, vessel, voyage, shipping line, route, departed, arrived/expected; one row per customer (cartons, weight, CBM) with totals; verification status, verified by and on. |

**Data exports are spreadsheets only (FD-39).** `?format=pdf` on `/export` routes is 422 ("A record's PDF has its own /pdf link"); `_rows_to_pdf` (a landscape table of column names such as "Cbm Rate Usd", raw `released_with_outstanding`, `2.000000`) is deleted.

**Repository additions**: names for packed/approved/verified/issued/recorded by (`tenant_user.full_name`), the customer's phone on the packing list and invoice, the warehouse phone on the release note, `balance_after_ngn` on the receipt (invoice total less every payment up to and including this one), `get_bank_transfer_config`, `paystack_enabled`.

**Ground-truth gap fixed (2026-09-13):** `get_release_note_for_pdf`'s query already joined `customer_phone`, `warehouse_name/address/city/state`, `billing_total_ngn/amount_paid_ngn/balance_ngn`, `payment_status`, and `receipt_number`, plus `rn.*` already carried `is_on_credit`/`credit_granted_by_name`/`physical_document_number`/`packing_list_invoice_numbers`/`packages_balance` — but `generate_release_note_pdf` only ever read 7 of the ~20 available fields, silently dropping the rest from the printed document. Same class of bug as the `_fmt_release_note`/`create_split_release_note` gaps fixed the same day in `services/payment_release`. Fixed by reading every joined field, matching the print HTML view's field completeness.

**QR rendering bug fixed (2026-09-13):** `_qr_image()` in both `export_release_note_pdf.py` and `export_receipt_pdf.py` set `.transform` on the `QrCodeWidget` itself — reportlab's `AttrMap` validation rejects that (`AttributeError: Illegal attribute 'transform' in class QrCodeWidget`), so **every call to `generate_release_note_pdf` and `generate_receipt_pdf` has always raised, meaning both PDF exports have never worked in production**. Fixed by setting `.transform` on the enclosing `Drawing` instead (the correct reportlab pattern for scaling a widget within a Drawing). No unit test previously exercised the reportlab call path (mocks stopped at `repo.get_release_note_for_pdf`/`repo.get_payment_for_receipt_pdf`), so this was invisible to the suite; `tests/unit/test_export_release_note_pdf.py` and `tests/unit/test_export_receipt_pdf.py` now render a real PDF end-to-end and assert on the `%PDF` magic bytes. *(2026-11-21: both replaced by `tests/unit/test_pdf_documents.py`, which reads every document back with pypdf; the QR code is now drawn by `pdf_theme.QrCode`.)*

**Customer ownership**: when role is CUSTOMER, the endpoint fetches the customer_id from `customer.user_id` and returns 404 (never 403) if the record doesn't belong to them.

## Multi-Format Export

All four export endpoints accept an optional `?format=` query parameter:

| Value | Content-Type | Description |
|---|---|---|
| `xlsx` | `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` | Default. Full-featured workbook with summary sheet. |
| `csv` | `text/csv` | Flat CSV, UTF-8 BOM encoded for Excel compatibility. |
| ~~`pdf`~~ | — | Removed 2026-11-21 (FD-39): 422. A record's PDF is its own document under `/pdf`. |

Invalid `?format=` values return 422 with `VALIDATION_ERROR`. Dependencies: `openpyxl` (xlsx), stdlib `csv` (csv), `reportlab>=4.0` (pdf) — bundled in the shared Lambda layer (pyproject `layer` deps).

## Packing List Excel Export (Backend Spec §7.1)

**Filename:** `{tenant_name}_packing_list_{container_number}_{date}.{format}`

**Sheet 1: "Packing List"**

| Column | Header | Data Type | Source |
|---|---|---|---|
| A | Carton Tag | String | packing_list_item.carton_tag |
| B | Tracking Code | String | packing_list_item.tracking_code |
| C | Description | String | packing_list_item.description |
| D | Weight (Dispatch) kg | Decimal | packing_list_item.weight_dispatch_kg |
| E | Weight (Actual) kg | Decimal | packing_list_item.weight_actual_kg |
| F | Length (cm) | Decimal | packing_list_item.length_cm |
| G | Width (cm) | Decimal | packing_list_item.width_cm |
| H | Height (cm) | Decimal | packing_list_item.height_cm |
| I | CBM | Decimal (6dp) | packing_list_item.cbm |
| J | Received Date | Date (YYYY-MM-DD) | packing_list_item.received_date |

**Formatting:**
- Row 1: Bold headers with auto-filter enabled
- Last row: Totals for Weight (D, E), CBM (I), and Carton Count
- Column widths auto-sized

**Sheet 2: "Summary"**

| Row | Content | Source |
|---|---|---|
| 1 | Company Name | tenant.branding_config.company_display_name |
| 2 | Container Number | container.container_number |
| 3 | Customer Name | customer.name |
| 4 | Total Cartons | COUNT(items) |
| 5 | Total Weight (kg) | SUM(weight_actual_kg) |
| 6 | Total CBM | SUM(cbm) |
| 7 | Generated Date | NOW() |

### Implementation

```python
# services/excel/export_packing_list.py
import openpyxl
from openpyxl.styles import Font, Alignment
from openpyxl.utils import get_column_letter
from io import BytesIO

def generate_packing_list_xlsx(
    tenant_branding: dict,
    container_number: str,
    customer_name: str,
    items: list[dict],
) -> BytesIO:
    """Generate packing list .xlsx and return as BytesIO buffer."""
    wb = openpyxl.Workbook()
    
    # Sheet 1: Packing List
    ws = wb.active
    ws.title = "Packing List"
    
    headers = [
        "Carton Tag", "Tracking Code", "Description",
        "Weight (Dispatch) kg", "Weight (Actual) kg",
        "Length (cm)", "Width (cm)", "Height (cm)",
        "CBM", "Received Date"
    ]
    
    # Bold headers
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = Font(bold=True)
    
    # Data rows
    for row_idx, item in enumerate(items, 2):
        ws.cell(row=row_idx, column=1, value=item["carton_tag"])
        ws.cell(row=row_idx, column=2, value=item["tracking_code"])
        ws.cell(row=row_idx, column=3, value=item["description"])
        ws.cell(row=row_idx, column=4, value=float(item["weight_dispatch_kg"] or 0))
        ws.cell(row=row_idx, column=5, value=float(item["weight_actual_kg"] or 0))
        ws.cell(row=row_idx, column=6, value=float(item["length_cm"] or 0))
        ws.cell(row=row_idx, column=7, value=float(item["width_cm"] or 0))
        ws.cell(row=row_idx, column=8, value=float(item["height_cm"] or 0))
        ws.cell(row=row_idx, column=9, value=float(item["cbm"]))
        ws.cell(row=row_idx, column=10, value=str(item["received_date"]))
    
    # Totals row
    total_row = len(items) + 2
    ws.cell(row=total_row, column=3, value="TOTALS").font = Font(bold=True)
    ws.cell(row=total_row, column=4, value=sum(float(i["weight_dispatch_kg"] or 0) for i in items))
    ws.cell(row=total_row, column=5, value=sum(float(i["weight_actual_kg"] or 0) for i in items))
    ws.cell(row=total_row, column=9, value=sum(float(i["cbm"]) for i in items))
    
    # Auto-filter
    ws.auto_filter.ref = f"A1:J{len(items) + 1}"
    
    # Sheet 2: Summary
    ws_summary = wb.create_sheet("Summary")
    summary_data = [
        ("Company Name", tenant_branding.get("company_display_name", "")),
        ("Container Number", container_number),
        ("Customer Name", customer_name),
        ("Total Cartons", len(items)),
        ("Total Weight (kg)", sum(float(i["weight_actual_kg"] or 0) for i in items)),
        ("Total CBM", sum(float(i["cbm"]) for i in items)),
        ("Generated Date", datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")),
    ]
    for row_idx, (label, value) in enumerate(summary_data, 1):
        ws_summary.cell(row=row_idx, column=1, value=label).font = Font(bold=True)
        ws_summary.cell(row=row_idx, column=2, value=value)
    
    # Write to buffer
    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer
```

## Manifest Excel Export (Backend Spec §7.2)

**Filename:** `{tenant_name}_manifest_{container_number}_{date}.xlsx`

**Sheet 1: "Manifest Summary"**

| Column | Header | Data Type |
|---|---|---|
| A | # | Integer (row number) |
| B | Customer Name | String |
| C | Carton Count | Integer |
| D | Total Weight (kg) | Decimal |
| E | Total CBM | Decimal |
| F | Carton Tags | String (comma-separated) |

**Sheet 2: "All Items"** — flat list of all packing_list_items across all customers for this container, with columns matching the packing list export Sheet 1.

## List exports: the invoice list and the container list (2026-11-16, master plan 7.189)

The **Export** button on the invoice list and the container list downloads *what the screen shows*: every row matching the list's filters and sort, across all pages, not just the rows loaded.

**Query string** (`ListExportQuery` / `ContainerListExportQuery` in `services/excel/models.py`): the list's own names. `format` (`xlsx` default, or `csv`; `pdf` is 422, a list can run to thousands of rows), `status` (comma-separated), `q`, `created_after`, `created_before` (`YYYY-MM-DD`), `sort`, `direction`; the container export also takes `eta_after`, `eta_before`. Anything else is ignored. A malformed value is `422`.

**One filter for the list and its export.** The WHERE clause comes from `shared/list_filters.py` (`billing_filter`, `container_filter`), which `list_billing_all`, `list_containers` and the two export queries all call, so an export cannot disagree with the screen about which rows match. The extraction was verified byte-for-byte: the list SQL and parameters were captured for 14 filter combinations before and after, and are identical. `tests/unit/test_list_exports.py::TestExportsUseTheListsFilter` pins that each export query contains the shared clause; `tests/db/test_list_exports.py` compares the row ids and order of list and export on a real database.

| | Invoice list | Container list |
|---|---|---|
| Roles | `tenant_admin`, `nigeria_office_staff` (and `platform_admin`, who has no tenant data) | `tenant_admin`, `nigeria_office_staff`, `china_office_staff` |
| Columns | `export_lists.BILLING_LIST_COLUMNS`: invoice number, customer, container, billed at (UTC), status, CBM, rates, subtotals, misc fees, carryover, storage fees, total due, paid, outstanding (`balance_ngn`, the database's generated column) | `CONTAINER_LIST_COLUMNS`: container, status, vessel, voyage, shipping line, origin, destination, ship date, ETA, arrived, packing lists, approved packing lists, CBM packed, capacity, seal number, created at (UTC) |
| Carryover / storage fees | The same aggregates the single-invoice export uses; a waived storage fee is not counted | |

**Limit.** More than `EXPORT_ROW_LIMIT` (10,000) matching rows is refused with `422 EXPORT_TOO_LARGE` ("Narrow the filters (status, dates or search) and export again"), not cut short: a partial file that looks complete is worse than none. The query asks for one row more than the limit to know.

**Spreadsheet formula safety (CWE-1236).** Customers can type their own name (self-registration), and a cell starting with `=`, `+`, `-` or `@` runs as a formula when the file is opened in Excel. `services/excel/_tables.py` writes text columns as text (xlsx cell type forced to string; csv gets a leading `'`), and writes numbers and money as real numbers, so a negative amount is not mistaken for a formula. The older single-record exports were fixed the same day: they call `_tables.neutralise_formulas(workbook)` before saving, and `_rows_to_csv` passes values through `_tables.csv_safe` (`tests/unit/test_export_formula_safety.py`).

**Other behaviour.** Timestamps are written in UTC and the header says so (a spreadsheet has no time zones; Lagos time is a separate owner decision, FE-03). csv is UTF-8 with a byte-order mark and CRLF line ends. Money in csv is the exact decimal text; in xlsx it is a number with a `#,##0.00` format. Each export is audited (`EXPORT`, entity `billing` or `container`, a fresh id for the export itself): format, row count, filename and the filters, but **not** the search text, which can be a customer's name or phone number (only `text_search: true`). The response is the usual `{filename, download_url, expires_at, file_size_bytes, format}` plus `row_count`. No N+1: misc fees are a total column, not itemised.

**Credits on exports (2026-11-17, BE-07).** The credit an invoice absorbed (`billing.credits_applied_ngn`) is now exported: `credits_applied_ngn` in the single-invoice csv/pdf (it was left out because nothing filled it), a negative "Adjustments (NGN)" in the billing xlsx (was always 0), and a "Credits Applied (NGN)" column in the invoice list export. Without it the parts did not add up to the total.

**Who may export the invoice list (owner decision, 2026-11-17).** Only the tenant admin: the file is every customer's invoices in one download. `GET /v1/billing/export` asserts `_BILLING_LIST_EXPORT_ROLES = (tenant_admin,)`; Nigeria office staff, who were allowed for one day, now get 403 (they still export a single invoice or one container's billing), as do China staff, warehouse, customers and the platform admin (`tests/unit/test_list_exports.py`). The container list export is unchanged.

**Routes.** `GET /v1/billing/export` and `GET /v1/containers/export` are routed to the excel service by `resolve_service` (path ends in `/export`) and by two literal API Gateway routes, which win over the `{id}` routes on the same path.

**Report export (2026-11-20).** The reports page's two Export buttons had no handler. `GET /v1/billing/report/export` (`export_report_container_billing`) writes the "CBM & billing by container" table for the report's period: one row per container (Container, Customers, Volume (CBM), Average CBM Rate (USD), Average Dollar Rate (NGN per USD), Billed, Collected, Outstanding (NGN)), largest billed first. It has every container; the page lists the top 200 (`REPORT_CONTAINER_ROWS`). Page and export share one query, `services/billing/repository.py::get_container_billing`, so their figures cannot drift; the export asks for `EXPORT_ROW_LIMIT + 1` rows and refuses (422 `EXPORT_TOO_LARGE`, "Narrow the period") past 10,000. Tenant admin only, like the invoice list export (`_BILLING_LIST_EXPORT_ROLES`). Query: `ReportExportQuery` (`created_after` / `created_before` as `YYYY-MM-DD`, `format` xlsx or csv). File `{tenant}_billing_by_container_{date}`. Audited as `EXPORT` on `billing` with the period. `_list_export` gained `stem_noun` and `narrow_by` for the file name and the refusal wording. Routed by `resolve_service` (ends in `/export`) and a literal API Gateway route. Tests: `tests/unit/test_report_export.py` (19), `tests/db/test_list_exports.py::TestReportExportEndToEnd` (2, real Postgres).

~~Not run against a real database.~~ `tests/db/test_list_exports.py` (42 tests) ran on 2026-11-17 against local Postgres: all pass. With the report export, 44 tests pass (2026-11-20).

## Billing Excel Export (Backend Spec §7.4)

**Filename:** `{tenant_name}_billing_{container_number}_{date}.xlsx`

| Column | Header | Source |
|---|---|---|
| A | Customer Name | customer.name |
| B | Total CBM | billing.total_cbm |
| C | CBM Rate (USD) | billing.cbm_rate_usd |
| D | Dollar Rate (NGN) | billing.dollar_rate |
| E | Subtotal (USD) | billing.subtotal_usd |
| F | Subtotal (NGN) | billing.subtotal_ngn |
| G | Misc Fees (NGN) | billing.misc_fees_ngn |
| H | Carryover (NGN) | billing.carryover_ngn |
| I | Adjustments (NGN) | billing.adjustments_ngn |
| J | Storage Fees (NGN) | billing.storage_fees_ngn |
| K | Total Due (NGN) | billing.total_due_ngn |
| L | Total Paid (NGN) | billing.total_paid_ngn |
| M | Outstanding (NGN) | billing.outstanding_ngn |
| N | Payment Status | billing.payment_status |

When exporting for an entire container (`GET /containers/{id}/billing/export`), include one row per customer.

**Ground-truth fix (2026-07-19) — customer-facing invoice download.** `GET /v1/billing/{id}/export` was staff-only; the customer portal's post-payment "View invoice" flow (`PaymentSuccess.tsx` → `MyBillingDetail.tsx`) had nowhere to actually download an invoice from — no button existed on the billing-detail page at all. Fixed:
- `export_billing()` now accepts an optional `customer_user_id`; when set (CUSTOMER role), it resolves the caller's own `customer.id` via `get_customer_id_for_user()` and 404s (not 403 — same pattern as `export_packing_list_pdf`) on any mismatch, so a customer can never enumerate or download another customer's invoice.
- `_BILLING_EXPORT_ROLES` (staff-only) stayed as-is for the **container-level** export (`GET /containers/{id}/billing/export`) — that returns every customer sharing the container and must never be customer-facing. A separate `_BILLING_SINGLE_EXPORT_ROLES` adds `customer` only to the single-record route.
- Frontend: `MyBillingDetail.tsx` gained a "Download invoice" button (`?format=pdf`, opens in a new tab per `apiDownloadFile`'s existing PDF handling) in the Invoice breakdown section header. `billingApi.export()`'s type signature was widened from `Exclude<ExportFormat, 'pdf'>` to `ExportFormat` — pdf was already implemented service-side (`_rows_to_pdf`) but never exposed to any frontend caller.

Verified live: real PDF generated and downloaded via the presigned S3 URL (valid single-page PDF, confirmed with `file`); a second customer in the same tenant hitting the same billing ID gets `404 RESOURCE_NOT_FOUND`, not the invoice. Tests: `TestExportBilling` in `tests/unit/test_excel.py` (5 cases — staff export, own-record customer export, cross-customer 404, orphaned-customer-row 404, unknown-billing 404).

**Ground-truth gap found live (2026-09-06) — the downloadable invoice had no breakdown at all.** `_BILLING_COLUMNS` (used by the `csv` and `pdf` export formats — `pdf` being exactly what `MyBillingDetail.tsx`'s "Download invoice" button calls) was a bare 7 columns: `customer_name`, `container_number`, `total_ngn`, `balance_ngn`, `status`, `billed_at`, `created_at`. A customer's official invoice literally said "you owe ₦X, balance ₦Y" with zero itemization — no CBM, no rate, no fees, no total paid. (The `xlsx` format, via `generate_billing_xlsx()`'s separate `_HEADERS`, already had the full breakdown — only the csv/pdf path was stripped down, and pdf is the one customers actually get.) Fixed: widened `_BILLING_COLUMNS` to full parity — `total_cbm`, `cbm_rate_usd`, `exchange_rate_ngn`, `subtotal_ngn`, a new `misc_fees_itemized` computed column, `storage_fees_ngn`, `carryover_ngn`, `total_ngn`, `amount_paid_ngn`, `balance_ngn`, `status`, `billed_at`, `created_at`. `adjustments_ngn` was deliberately left out — it is never populated anywhere in this codebase (CBM dispute resolution rewrites `subtotal_ngn`/`total_ngn` directly instead of recording a delta), so including it would only ever show a misleading, permanently-zero column.

`misc_fees_itemized` (new `services/excel/repository.py::get_misc_charges_for_export()` + `service.py::_misc_fees_itemized()`) renders as `"Customs clearance fee: NGN 5,000.00; Documentation fee: NGN 2,000.00"` — a flat per-row export can't hold a variable-length fee table, but it can still name exactly what each charge is for instead of a bare total, matching the "misc fees" clarity fix across the customer-facing UI (see `frontend/07_domain_modules.md`).

Verified live: downloaded the real PDF via the presigned URL and extracted its text with `pdftotext` — confirmed it now shows `Total Cbm`, `Cbm Rate Usd`, `Exchange Rate Ngn`, `Subtotal Ngn`, the itemized fee string, `Total Ngn`, `Balance Ngn`. Tests: `TestExportBilling::test_invoice_names_each_fee_instead_of_a_bare_total` in `tests/unit/test_excel.py`.

## Packing List Excel Import (Backend Spec §7.3)

**Route:** `POST /v1/packing-lists/import`

### Expected Input Format

`.xlsx` file with a single sheet:

| Column | Header (Row 1) | Required | Validation |
|---|---|---|---|
| A | Customer Name | Yes | Must match existing customer in tenant |
| B | Description | Yes | Non-empty string |
| C | Weight Dispatch (kg) | No | Positive number or empty |
| D | Weight Actual (kg) | No | Positive number or empty |
| E | Length (cm) | No | Positive number or empty |
| F | Width (cm) | No | Positive number or empty |
| G | Height (cm) | No | Positive number or empty |
| H | Received Date | No | Valid date; defaults to today if empty |

### Import Processing Logic

```python
def process_import(tenant_id: str, container_id: str, file_buffer: BytesIO) -> ImportResult:
    """Parse and import packing list from .xlsx."""
    wb = openpyxl.load_workbook(file_buffer, data_only=True)
    ws = wb.active
    
    # 1. Validate header row (case-insensitive)
    expected_headers = ["customer name", "description", "weight dispatch (kg)", 
                        "weight actual (kg)", "length (cm)", "width (cm)", 
                        "height (cm)", "received date"]
    actual_headers = [str(ws.cell(row=1, column=c).value or "").strip().lower() 
                      for c in range(1, 9)]
    if actual_headers != expected_headers:
        raise ValidationError("Header row does not match expected format")
    
    # 2. Pre-fetch all customers for this tenant (for name lookup)
    customers = {c["name"].lower(): c["id"] for c in get_tenant_customers(tenant_id)}
    
    # 3. Process each data row
    errors = []
    items_by_customer_date = defaultdict(list)
    
    for row_idx in range(2, ws.max_row + 1):
        customer_name = str(ws.cell(row=row_idx, column=1).value or "").strip()
        
        # a. Look up customer
        customer_id = customers.get(customer_name.lower())
        if not customer_id:
            errors.append({"row": row_idx, "field": "Customer Name", 
                          "value": customer_name, "error": "Customer not found"})
            continue
        
        # b-c. Validate numeric fields
        # ... (validate positive numbers, parse dates)
        
        # d. Calculate CBM
        # e. Auto-generate carton_tag and tracking_code
        
        # Group by customer + received_date
        key = (customer_id, received_date)
        items_by_customer_date[key].append(item)
    
    # 4. Create packing lists in 'draft' status (one per customer+date group)
    packing_lists_created = 0
    for (customer_id, date), items in items_by_customer_date.items():
        create_packing_list(tenant_id, container_id, customer_id, items)
        packing_lists_created += 1
    
    return ImportResult(
        total_rows=ws.max_row - 1,
        imported=sum(len(items) for items in items_by_customer_date.values()),
        errors=len(errors),
        packing_lists_created=packing_lists_created,
        error_details=errors,
    )
```

### Import Request Flow

1. Client calls `POST /v1/packing-lists/import/presigned-url` with `{ "content_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" }`
2. Lambda validates the content type and returns a cloud-neutral PUT ticket: `{ "upload_url": "...", "upload_method": "PUT", "upload_headers": { "Content-Type": "..." }, "file_key": "{tenant_id}/imports/{uuid}.xlsx" }` (was an S3 POST-policy `{ upload_url, fields }` before 2026-10-05 — see the cloud-portability note in `09_api_manifest.md`)
3. Client **PUTs** the raw file to `upload_url` with the returned `upload_headers` (no multipart form)
4. Client calls `POST /v1/packing-lists/import` with `{ "container_id": "uuid", "file_key": "s3-key" }`
5. Lambda downloads the file from S3, processes it, returns the result

This route was added specifically for this flow — there is no generic `/v1/uploads/presigned-url` with a `purpose` parameter. `POST /v1/uploads/presigned-url` (`services/claims/handler.py`) is a separate, claims-evidence-specific endpoint and isn't usable here (wrong role, wrong S3 prefix, wrong side effect). The import upload is transient and unrecorded: no DB row is created for it, since the file is consumed once by step 4 and never referenced again.

### Import Response

```json
{
  "data": {
    "total_rows": 150,
    "imported": 142,
    "errors": 8,
    "packing_lists_created": 25,
    "error_details": [
      { "row": 15, "field": "Customer Name", "value": "Unknown Corp", "error": "Customer not found" },
      { "row": 47, "field": "Weight Dispatch (kg)", "value": "abc", "error": "Invalid number" }
    ]
  }
}
```

## Manifest Import (Task 040)

**Route:** `POST /v1/manifests/import` (`china_office_staff` — same role as the existing importer, since
manifests originate at the China-loading side). New, parallel sibling to `POST /v1/packing-lists/import`
— that route is unchanged and stays exact-header / pre-existing-records only, for staff filling in ShipX's
own template. This route exists to ingest exports from a China-side freight-forwarder platform as-is,
without requiring the container, customers, or packing lists to already exist in ShipX.

### Why a second importer

Real freight-forwarder manifest exports (e.g. a "PARTIAL NO: STL377" container manifest) don't match the
existing importer's assumptions:

- Container-level fields (PARTIAL NO, LOADING DATE, PORT, ARRIVAL DATE, DEPARTURE DATE) are label:value
  pairs in rows *above* the tabular data, not spreadsheet columns.
- The same source file uses two different column layouts across its own pages/blocks (bale-type goods vs.
  carton/bag goods) — an exact 8-column header check would reject one or both.
- Manifest rows are a bulk quantity under one delivery note ("17CTNS", "3BAGS"), not one row per physical
  carton.
- The container and customers usually don't exist in ShipX yet — the whole point is to bootstrap them.

### Request flow

Identical upload step to the existing importer — reuses `POST /v1/packing-lists/import/presigned-url`
unchanged (same `{tenant_id}/imports/{uuid}.xlsx` S3 prefix). Then:

```
POST /v1/manifests/import
{ "file_key": "s3-key" }
```

No `container_id` in the request — the container is resolved from the manifest's own header metadata
(see below), not passed by the client.

### Header-metadata scan

The parser (`services/excel/import_manifest.py::_scan_header_metadata`) scans the first ~10 rows for
known label:value pairs (case-insensitive), either `"LABEL: value"` in one cell or a label cell followed
by its value in the next cell on the same row:

| Label variants | Container field |
|---|---|
| `PARTIAL NO`, `PARTIAL NO.` | `container_number` (find-or-create key) |
| `LOADING DATE` | `ship_date` |
| `PORT` | `destination` |
| `ARRIVAL DATE` | `estimated_arrival_date` |
| `DEPARTURE DATE` | `departure_date` (new column, migration 040) |

The sheet is also scanned for a free-text caveat note containing the word "hold" (e.g. "goods on hold —
China phone number used") — stored as `hold_reason` and applied to any row detected as on-hold.

Not implemented: the manifest's unlabeled secondary numeric reference (e.g. a bare "4287252" line below
the header) is documented in the schema as mapping to the existing `container.parcel_number`, but there is
no reliable label to scan for it, so it is left null by the parser. Can be added if the tenant clarifies
its exact position/format.

### Flexible column-header resolution

Unlike the existing importer's exact 8-column check, this parser matches an alias table
(`_COLUMN_ALIASES` in `import_manifest.py`) against whatever header row it finds, and re-checks *every*
subsequent row against the same alias table — so a second header row further down the sheet (a layout
switch, as the real source file does) is detected and swapped in automatically instead of being
mis-parsed as data:

| Header aliases (case-insensitive) | Canonical field |
|---|---|
| `dlvy no.`, `dlvy no`, `delivery note no.`, `delivery note no` | `delivery_note_number` |
| `name` | `customer_name` |
| `contact` | `customer_phone` |
| `item`, `description` | `description` |
| `qty`, `ctns/pkg`, `qty ctns/pkg` | `quantity_raw` |
| `meas.`, `meas`, `cbm` | `cbm` |
| `kg`, `weight(kg)` | `weight_actual_kg` |
| `bale no.`, `bale no` | `bale_no` |
| `bale type` | `package_unit` |
| `port` | `delivery_zone` |
| `og no.`, `og no` | `original_receipt_number` |

Alias lookups are whitespace-normalised (lowercased, internal runs collapsed), because real
headers are hand-typed and inconsistently spaced — the genuine STL409 export writes
`DLVY  NO.` with a double space.

Unrecognized columns are ignored; recognized-but-absent columns are left null. A row is only accepted as
the header row if it contains at least one "strong signal" alias (`delivery_note_number`, `customer_name`,
`description`, or `quantity_raw`).

### Quantity / unit parsing

Bulk quantity cells like `"17CTNS"` or `"3BAGS"` are split via `^(\d+)\s*([A-Za-z]+)$` plus a
unit-normalization map:

| Raw unit | Normalized `package_unit` |
|---|---|
| `CTN`, `CTNS`, `CARTON`, `CARTONS` | `carton` |
| `BAG`, `BAGS` | `bag` |
| `BALE`, `BALES` | `bale` |
| `PKG`, `PKGS` | `package` |

Bale-layout rows with no `QTY`/`CTNS-PKG` column default to `quantity=1`, with `package_unit` taken
directly from the `BALE TYPE` column (also normalized against the same map).

Real quantity cells are not always a single clean pair, so the parser scans every `<count><unit>`
run in the cell rather than requiring the whole cell to match:

| Source cell | `quantity` | `package_unit` | `quantity_raw` |
|---|---|---|---|
| `17CTNS` | 17 | `carton` | `17CTNS` |
| `1PALLET(61items)` | 1 | `pallet` | `1PALLET(61items)` |
| `3bags2ctns1pallet` | 6 | `mixed` | `3bags2ctns1pallet` |
| `5` | 5 | *(null — unit comes from another column)* | `5` |

Parenthetical annotations describe what is *inside* a package (`(61items)`) and never the package
count, so they are stripped before matching. `quantity_raw` always keeps the verbatim cell so a
mixed parcel that normalises to `6 / mixed` does not lose what was actually written.

`BALE TYPE` values name a bale *type*, not a distinct unit: `BIG BALE` / `LONG BALE` normalise to
`package_unit = 'bale'` (so "count all bales" queries are correct) while the verbatim value is kept
in `bale_type` (so the big/long distinction, which the trade prices differently, survives).

### Multi-sheet workbooks

Every worksheet is parsed and the rows concatenated. Real exports split the two column layouts into
**separate sheets** for the same container (`Master-BALES` + `Master-CTN GOOD` under one `PARTIAL NO`)
rather than stacking them in one sheet. Each sheet repeats the container header block; metadata is
merged with the first non-empty value winning, and each parsed row is tagged with its `sheet_name`.
A sheet with no recognisable header row (a cover/notes tab) is skipped rather than failing the
import — but if *no* sheet parses, the error is raised so an unreadable file still fails loudly.

### Structural rows

Rows inside the tabular block that carry no customer are skipped silently, not reported as errors:
the second line of a two-row header (`CTNS/PKG` under `QTY`, `(CBM)` under `MEAS.`) and the sheet's
own footer rows (`TOTAL:`, `CLOSE CONTAINER ITEM:`). Counting them as failures told staff records
had been rejected when nothing was wrong.

### Container metadata dates

Header dates are read as the **native Excel date value**, not stringified. Excel stores these as real
date cells; `str()` renders them `2026-07-04 00:00:00`, which matched no accepted format and silently
imported every container date as NULL. String forms (`2026-07-04`, `21-May-2026`, `dd/mm/yyyy`) are
still accepted for exports that emit text.

### On-hold detection

`openpyxl` cell font color is checked per row (`_is_red_font`) — any mapped cell with red font
(`FFFF0000`/`00FF0000` ARGB) sets `on_hold=TRUE`; `hold_reason` is populated from the sheet's own caveat
note if one was found during the header-metadata scan.

### Auto-creation semantics

`services/excel/service.py::process_manifest_import`:

1. **Container**: find-or-create by `container_number` (= PARTIAL NO). Fields (`ship_date`,
   `departure_date`, `estimated_arrival_date`, `destination`, `parcel_number`) are set **only at
   creation** — re-importing against an existing container never overwrites hand-edited fields.
2. **Customer**: find-or-create per row, matched by normalized phone number first (digits only, `+`
   preserved if present), falling back to exact (case-insensitive) name match when phone is missing/blank.
   Name suffixes seen in source data (e.g. `"(GQL)"`, `"(JF)"`) are imported as-is, embedded in the name —
   not modeled as a separate field.
3. **Packing list**: find-or-create for `(customer, container)` — same one-per-customer-per-container
   semantics the schema already enforces. Lands in `status = 'draft'`, same as the existing importer.
4. **Item dedupe**: keyed on `(delivery_note_number, bale_no)` *within* a packing list. A row matching
   both is skipped and counted in `items_skipped_duplicate` rather than re-inserted — this is what makes
   re-uploading the same file idempotent. The bale number is part of the key, not decoration: one
   delivery note routinely covers several physical bales, each its own row with its own bale number and
   weight (in the real STL409 export, `HM(UNIQUEWEARS)` has bales 5, 4 and 3 all under delivery note
   `0079283`). Keying on the delivery note alone treated those as re-imports of a single parcel and
   dropped all but the first — losing real cargo on the very first import. Carton/bag rows carry no bale
   number, so there the delivery note alone is the key (matched with `IS NOT DISTINCT FROM`).
5. `carton_tag`/`tracking_code` are auto-generated using the exact same sequence pattern as the existing
   importer (`{tenant_short}-{container_number}-{seq}` / `{tenant_short}-TRK-{yyyymmdd}-{seq}`) — the
   source data has no natural per-carton tag to reuse.

### Response

```json
{
  "data": {
    "total_rows": 4,
    "imported": 4,
    "errors": 0,
    "containers_created": 1,
    "customers_created": 4,
    "packing_lists_created": 4,
    "items_created": 4,
    "items_skipped_duplicate": 0,
    "error_details": []
  }
}
```

Re-uploading the identical file returns `items_created: 0`, `items_skipped_duplicate` equal to the
original `items_created`, and zero `containers_created`/`customers_created`/`packing_lists_created`.

**Auto-issued account invites (migration 042, 2026-08-28):** manifest import creates customer rows with
only `name` + `phone` — no way to log in. After the row loop, `process_manifest_import` calls
`tenant_management.service.issue_customer_invite` for every customer id in `newly_created_customer_ids`
(populated only when `repo.create_customer` ran — never for a phone/name match against an existing
customer, who may already have a login). Best-effort, same posture as `record_usage`: a notification-side
failure is caught and logged, never fails the import response. See
`07_api_tenant_management.md` §"Customer Account-Creation Invites" for the invite lifecycle. Phone
normalisation (`shared/phone.py::normalize_phone`, replacing the old excel-only `_normalize_phone`) also
moved earlier in this same change — `dial_code_for_country(repo.get_tenant_destination_country(tenant_id))`
is resolved once per import and applied to every row's phone before the find-or-create lookup, so
`08012345678` and `+2348012345678` in the same manifest converge on one customer.

### New schema fields powering this (migration 040 — see `05a_database_schema_core.md`)

`container.departure_date`; `packing_list_item.delivery_note_number`, `.quantity`, `.package_unit`,
`.bale_no`, `.original_receipt_number`, `.delivery_zone`, `.on_hold`, `.hold_reason`. All
nullable/defaulted — no impact on the existing importer, manual packing-list flows, or any pre-existing
row.

**Naming note (2026-08-23):** the "OG NO." manifest column and its field were originally named
`supplier_reference` on the mistaken assumption it referred to the goods' supplier. The source
packing-list document spells this out as "ORIGINAL RECEIPT NUMBER" — a per-parcel receipt reference,
unrelated to any supplier. Renamed to `original_receipt_number` before this migration was committed, to
keep field names aligned with the actual freight/logistics terminology used in the source documents
(consistency was an explicit ask, not just a preference) and to avoid representing the wrong concept
under a misleading name. `package_unit` and `delivery_zone` were deliberately **not** renamed to the
source's literal `bale_type`/`port`: `package_unit` also holds non-bale values (`carton`, `bag`) parsed
from the other column layout's `QTY` cell, so `bale_type` would be inaccurate for most rows; `delivery_zone`
avoids colliding with `container.destination`, which the source also calls "port," at a coarser
granularity (LAGOS vs. LAGOS-ISLAND/LAGOS-TRADE FAIR).

## S3 Storage for Exports

Generated .xlsx files are stored at:
```
{tenant_id}/exports/{date}/{filename}.xlsx
```

The handler returns a presigned download URL (valid for 1 hour).

### Export Response

```json
{
  "data": {
    "filename": "AcmeShipping_packing_list_MSKU123_CustomerA_20260301.xlsx",
    "download_url": "https://logistics-assets.s3.eu-west-1.amazonaws.com/...",
    "expires_at": "2026-03-01T11:30:00Z",
    "file_size_bytes": 15234
  }
}
```

## Models (`services/excel/models.py`)

```python
from pydantic import BaseModel

class ExportResponse(BaseModel):
    filename: str
    download_url: str
    expires_at: str
    file_size_bytes: int

class ImportRequest(BaseModel):
    container_id: str
    file_key: str  # S3 key of uploaded .xlsx

class ImportResult(BaseModel):
    total_rows: int
    imported: int
    errors: int
    packing_lists_created: int
    error_details: list[dict]
```

## Lambda Configuration

- **Memory:** 512MB (openpyxl can be memory-intensive for large files)
- **Timeout:** 60s (import may process hundreds of rows)
- **VPC:** Yes (needs DB access for customer lookup + packing list creation)
- **Layer deps:** `openpyxl` (xlsx), `reportlab>=4.0` (pdf) in the shared Lambda layer; stdlib `csv` for csv output

## Acceptance Criteria

- [x] Packing list export generates correct 2-sheet .xlsx matching spec §7.1
- [x] Manifest export generates correct 2-sheet .xlsx matching spec §7.2
- [x] Billing export generates correct .xlsx matching spec §7.4 (14 columns)
- [x] Container-level billing export includes one row per customer
- [x] Headers are bold with auto-filter enabled
- [x] Summary/totals rows calculated correctly
- [x] Tenant branding (company name) included in summary sheet
- [x] Files uploaded to tenant-scoped S3 prefix
- [x] Presigned download URL returned (valid 1 hour)
- [x] Packing list import validates headers (case-insensitive)
- [x] Import looks up customers by name within tenant scope
- [x] Import rejects rows with unknown customers and invalid numbers
- [x] Import groups items by customer + date into separate packing lists
- [x] Import creates packing lists in 'draft' status
- [x] Import returns detailed error report with row numbers
- [x] openpyxl added to Lambda layer dependencies
- [x] Manifest import (Task 040): header-metadata scan, flexible column-alias matching across two
      observed layouts, quantity/unit parsing, delivery-note dedupe, auto-creation of container/customer/
      packing list without overwriting existing container fields on re-import — verified live end-to-end
      against the real local stack (see "Manifest Import" section above)
- [x] Manifest import auto-issues a customer account-creation invite for every newly created customer
      (never matched ones), best-effort — see "Manifest Import" section above and
      `07_api_tenant_management.md` §"Customer Account-Creation Invites"
- [x] Phone normalisation moved to `shared/phone.py` and applied before the customer find-or-create
      lookup, so local (`08012345678`) and international (`+2348012345678`) forms of the same number in
      one manifest converge on a single customer

## Implementation notes / ground-truth gaps found

**`packing_list.reference` was never set by `services/excel/repository.py::create_packing_list` (used by
both the existing packing-list importer and the new manifest importer).** Migration 031 added
`packing_list.reference` as `NOT NULL` with a per-tenant daily-counter format (`PL-YYYYMMDD-NNN`), but only
`services/packing_list/repository.py::create_packing_list` (the manual create-packing-list flow) was ever
updated to generate and supply it. `services/excel/repository.py::create_packing_list` still inserted
without a `reference` value, so **any real (non-mocked) run of `POST /v1/packing-lists/import` would have
hit a `NotNullViolation` and failed** — masked because the unit test suite mocks the repository layer.
Found live while verifying the new manifest importer end-to-end (Task 040's first live test run crashed on
this exact constraint). Fixed by adding `services/excel/repository.py::get_next_pl_reference` (mirrors the
`services/packing_list` implementation) and wiring it into both `import_packing_list()`'s and
`process_manifest_import()`'s `create_packing_list` calls. Confirmed fixed via a live run of the *existing*
importer post-fix (`ShipX_API.postman_collection.json` unaffected — no wire-format change, `reference` was
already a documented response field via `packing_list.*`).

**Ground-truth gap found while auditing log coverage (2026-09-07):** `import_packing_list` and `process_manifest_import` — both bulk-create containers/customers/packing lists/cartons in a single call — had no `log_audit()` call at all, so goods entering the system through either import path left zero trail in the tenant's audit log. Both now write **one summary entry per import** (not one per row — a single import can create dozens of records), `entity_type="packing_list"`/`"manifest"`, recording counts (containers/customers/packing lists/items created, errors, source file key). Full account in `07_api_tenant_management.md`'s "Tenant Activity Log" section.

## Upload size limit (2026-11-17)

**2026-11-17 — 5 MB upload limit:** the presign request must carry `size_bytes` (the file's size in bytes). Missing or not a positive whole number → 422 `VALIDATION_ERROR`; over 5 MB (5,242,880 bytes) → 422 `rule_id: FILE_TOO_LARGE`. On AWS the size is signed into the URL (SigV4 `content-length`), so S3 refuses a different-sized body. Rules in `shared/uploads.py`.

Both imports (`POST /v1/packing-lists/import`, the manifest import) check the stored file's size before reading it (`check_stored_size`), refusing over 5 MB.

## Container tracking events export (2026-11-19)

**New route:** `GET /v1/containers/{id}/events/export?format=xlsx|csv` (excel service) — tenant_admin, nigeria_office_staff, china_office_staff, warehouse_attendant (everyone who can read `GET /v1/containers/{id}/events`). The container's tracking events, oldest first: Time (UTC), From, To, Updated By, Role, Notes; statuses and roles in words ("In transit", "China office staff"). Notes are staff-typed, so formulas are neutralised (`_tables`). Response: `{filename, download_url, expires_at, file_size_bytes, format, row_count}`; filename `{tenant}_tracking_{container_number}_{yyyymmdd}`. PDF → 422. Audited as `EXPORT` on the container (`scope: tracking_events`). Another tenant's container → 404. Columns: `CONTAINER_EVENT_COLUMNS` in `export_lists.py`; service `export_container_events`, which reads `services.tracking.repository.get_container_events` (one query for both the tab and the file).

## Release note PDF — multi-unit quantity and pickup progress (2026-11-25, PR #174)

`services/excel/export_release_note_pdf.py` and `services/excel/repository.py` now reflect single-tag multi-quantity packing-list items:

- Summary header shows total authorised cartons (sum of `quantity`, not tag count) plus collected and remaining progress when partial pickups have been recorded.
- The authorised tags table adds a `Qty` column whenever any tag carries `quantity > 1`.

## Bilingual Packing List & Loading Receipt PDFs, Single-Page PNG Image Export, Multi-Page Guardrail & WhatsApp Sharing (ENG-2/4/5, 2026-11-27)

- **Bilingual Packing List (`services/excel/export_packing_list_pdf.py`):** `GET /v1/packing-lists/{id}/pdf?lang=en|zh` (default `en`; requires `status = 'approved'`, else `422 PACKING_LIST_NOT_APPROVED`) renders finalized post-shipment metadata (**Shipping Date**, dynamically calculated **ETA**, Container & Parcel No., Shipping Line / Vessel / Voyage, linked Loading Receipt No., delivery/loading dates including per-item date columns when items vary, item dimensions `L × W × H cm`, remarks, terms, and sign-off).
- **Modern Bilingual Loading Receipt (`services/excel/export_loading_receipt_pdf.py`):** `GET /v1/packing-lists/{id}/loading-receipt/pdf?lang=zh|en` (default `zh`; requires `status = 'approved'` and `loading_receipt_number`, else `422 LOADING_RECEIPT_NOT_READY`) renders the **Executive Brand-Banner Ticket** layout: a full-width tenant-branded top header with white logo tile and white `NO. LR-YYYYMMDD-NNN` pill, a spacious two-column Customer/Tracking & Destination Warehouse card (`Country · City — Warehouse` + street address & phone), a dedicated 4-column Load & Dates bar (Container/Parcel, Packing List Ref, Received Date, Loading Date), a zebra-striped cargo table retaining `L × W × H cm` dimensions with an inline Totals row, bottom remarks/verification alongside a brand-bordered QR summary ticket, compact terms box, and dual signatures. Both Packing List and Loading Receipt share `format_destination_warehouse()` so destination country, city/state, warehouse name, and street address appear consistently.
- **Dual-Format Export, Caching & Multi-Page Guardrail (`services/excel/pdf_image.py`, `pypdfium2` + `Pillow`):**
  - `GET /v1/packing-lists/{id}/documents?lang_lr=zh&lang_pl=en` returns page counts (cached in memory for 10 minutes by content fingerprint) and `image_eligible` / `image_disabled_reason` for both documents.
  - `GET /v1/packing-lists/{id}/image?lang=en|zh` and `GET /v1/packing-lists/{id}/loading-receipt/image?lang=zh|en` rasterize single-page documents at 200 DPI PNG with fast `compress_level=1` encoding; any document spanning `> 1` page skips rasterization and returns `422 MULTIPAGE_IMAGE_DISABLED`.
  - Packing List and Loading Receipt PDFs/PNGs are cached in object storage under `{tenant_id}/exports/cache/{pl_id}/{doc_type}_{lang}_{fingerprint}.{ext}` (keyed on a SHA-256 fingerprint of template version, branding, packing list, and items), and tenant logo bytes are cached in memory for 5 minutes keyed on `(tenant_id, logo_key)`. Repeat downloads and WhatsApp shares skip re-rendering and return a fresh presigned URL directly.
- **WhatsApp Media Sharing (`POST /v1/packing-lists/{id}/share-whatsapp`):** Staff can send either `loading_receipt` or `packing_list` in `zh` or `en` via Meta Cloud API. Single-page documents are sent with an `image` header; multi-page documents skip image generation and attach the `document` (PDF) header with an explanatory notice. All routes are registered in `services/excel/handler.py`, `shared/http_routing.py`, and `infrastructure/aws/modules/api-gateway/main.tf`.

## Customers get documents only for packing lists they may see (journey audit CU-12, 2026-12-09)

- [x] `_assert_customer_sees_packing_list` (`services/excel/service.py`) wraps the customer ownership check for
  every packing list document a customer can open: `GET /v1/packing-lists/{id}/pdf`, `/image`, `/documents`,
  `/loading-receipt/pdf` and `/loading-receipt/image`. A customer's own draft or rejected list answers 404, the
  same as one that does not exist (`shared/packing_list_visibility.py`, owner decision JD-6 A). Staff are
  unaffected. Tests: `tests/unit/test_packing_list_customer_view.py::TestDocumentsApplyTheRule`.

## Manifest Offload PDF — Summary vs. Offload format & single-customer offload sheet (2026-12-10)

- [x] `GET /v1/manifests/{id}/pdf` (`services/excel/handler.py`, `services/excel/service.py`, `services/excel/export_manifest_pdf.py`) now accepts:
  - `variant=summary` (default, 100% backwards-compatible): branded summary manifest with one row per customer (cartons, weight, CBM) and totals.
  - `variant=offload`: branded **Offload Manifest** (`generate_manifest_offload_pdf`) collating every customer in alphabetical order (`A–Z` case-insensitive) with all items across all of each customer's approved packing lists combined into one itemized checklist per customer (`#`, `Tag`, `PL Ref`, `Description`, `Type`, `Qty`, `CBM`, `Wt kg`, `Check [ ]`), per-customer subtotals, container grand totals, and warehouse offload/verification sign-off lines.
  - Optional `customer_id={uuid}`: renders a **Customer Offload List** PDF combining all approved packing lists' items for that single customer on the manifest.
- Validation & isolation: unknown `variant` → 422 `VALIDATION_ERROR`; malformed `customer_id` or a customer with no approved packing lists on the manifest → 404 `RESOURCE_NOT_FOUND`. `get_items_for_manifest` scopes strictly by `pl.tenant_id`, `pl.container_id`, `pl.status = 'approved'`, and optional `pl.customer_id`. Filename stem is `manifest_offload_{container}` (or `manifest_offload_{container}_{customer_short}` for single-customer exports).

## Release note PDF — free storage (journey audit Phase 3b, CU-14, 2026-12-10)

When the tenant charges storage, `build_meta_pairs` adds **"Free storage until"**, e.g. "15 Dec 2026, then ₦500.00 per carton per day". `export_release_note_pdf` gets the values from `_release_note_storage_terms`: the chain's start (`payment_release.repository.get_storage_started_at`) and `shared.storage_terms.storage_terms`. A tenant without storage fees prints no line. Tests: `tests/unit/test_storage_notices.py::TestPrintedReleaseNote`.

## Tier 2 Finance Roles — Financial Exports & WhatsApp Share Split (2026-12-12)

- **Clean cutover:** Financial exports (`GET /v1/billing/export`, `GET /v1/billing/receivables/export`, `GET /v1/billing/report/export`) are restricted to Finance (`accounting_staff`, `finance_manager`) and `tenant_admin` (`403` for `nigeria_office_staff`).
- **WhatsApp document sharing separated from financial exports (G8):** `POST /v1/packing-lists/{id}/share-whatsapp` uses its own `_WHATSAPP_SHARE_ROLES` tuple (keeping operational access for China/Nigeria ops and Admin) independent of `_BILLING_EXPORT_ROLES` / `_BILLING_LIST_EXPORT_ROLES`.

## Finance Phase 2 Exports — Daily Cashbook & Refund Payout Batch (2026-12-12)

- **`GET /v1/billing/payments/export?format=xlsx|csv&created_after=&created_before=&payment_method=`:** Finance/Admin only (`_BILLING_LIST_EXPORT_ROLES`). Formula-safe Daily Cashbook covering all recorded payments and negative reversing entries (`entry_type = Receipt|Reversal`), invoice/container/customer metadata, payment method, reference, and staff recorder.
- **`GET /v1/refunds/payout-batch/export?format=csv|xlsx`** (default `csv`): Finance/Admin only (`_BILLING_EXPORT_ROLES`, `/v1/refunds/` added to `_EXCEL_EXPORT_PREFIXES` in `shared/http_routing.py`). Formula-safe bulk bank transfer payout batch for `status='approved'` bank refunds with decrypted beneficiary details (`Refund ID`, `Customer Name`, `Bank Name`, `Account Number`, `Account Name`, `Amount (NGN)`, `Narration`, `Refund Type`, `Approved At`).

## Finance Phase 4 Export — Portfolio Container P&L (2026-12-12)

- **`GET /v1/finance/pnl/export?format=xlsx|csv&created_after=&created_before=`:** Finance/Admin only (`_BILLING_EXPORT_ROLES`, `/v1/finance/` added to `_EXCEL_EXPORT_PREFIXES` in `shared/http_routing.py`). Formula-safe export of portfolio container P&L (`Container`, `Status`, `Created At`, `Billed (NGN)`, `Collected (NGN)`, `Refunds (NGN)`, `Net Revenue (NGN)`, `Total Costs (NGN)`, `Pass-Through Duty (NGN)`, `Gross Margin (NGN)`, `Margin (%)`).

## Finance Phase 5 Exports — Credit/Debit Note PDF & 1-Click ERP Export Pack (2026-12-12)

- **`GET /v1/finance/notes/{id}/pdf`:** Finance/Admin only (`_BILLING_EXPORT_ROLES`). Branded sequential Credit Note / Debit Note PDF rendered via `services/excel/export_credit_debit_note_pdf.py` on `pdf_theme`.
- **`GET /v1/finance/erp-export?period=YYYY-MM&format=quickbooks|xero|sage|tally|csv`:** Finance/Admin only (`_BILLING_EXPORT_ROLES`). 1-click formula-safe double-entry ERP journal export pack covering sales invoices, customer receipts/reversals, Credit/Debit Notes, and approved/paid container vendor AP (separating statutory customs pass-through `2150` and WHT payable `2210`).
