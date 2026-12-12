# Task 11 — API Service: Billing Calculation + CBM Disputes

## Objective

Implement the Billing Lambda service: auto-billing on customs clearance, CBM-based pricing, misc charges, carryover application, CBM dispute lifecycle.

## Depends On

- Task 06 (shared layer)

## Files: `services/billing/handler.py`, `service.py`, `repository.py`, `models.py`

## Routes

| Method | Path | Roles |
|---|---|---|
| GET | `/v1/billing` | tenant_admin, nigeria_office_staff, customer (own only, force-scoped server-side) — paginated list, filterable by `?status=` / `?customer_id=` (staff only — a customer's `customer_id` filter is always overridden to their own) / `?q=` (free-text over invoice_number, customer name, container_number) / `?created_after=&created_before=` (over `billed_at`); sortable via `?sort=&direction=` |
| GET | `/v1/billing/{customer-id}` | tenant_admin, nigeria_office_staff, customer (own only) |
| GET | `/v1/billing/{billing-id}/detail` | tenant_admin, nigeria_office_staff, customer (own only) — one record by its **own** id; response is byte-identical to the matching `GET /v1/billing` row. The `/detail` suffix is required because the bare `/v1/billing/{id}` shape above takes a *customer* id and both ids are UUIDs |
| POST | `/v1/billing/{id}/dispute` | customer |
| GET | `/v1/billing/{id}/disputes` | nigeria_office_staff, tenant_admin, customer (own) |
| GET | `/v1/billing/disputes/{id}` | nigeria_office_staff, tenant_admin, china_office_staff — **measurement data only** (audit UX-01) |
| PATCH | `/v1/billing/disputes/{id}/acknowledge` | nigeria_office_staff |
| PATCH | `/v1/billing/disputes/{id}/resolve` | nigeria_office_staff, china_office_staff, tenant_admin |
| POST | `/v1/billing/disputes` | nigeria_office_staff, tenant_admin (staff-created disputes) |
| PATCH | `/v1/billing/disputes/{id}/reject` | nigeria_office_staff, tenant_admin |
| PATCH | `/v1/billing/{id}/cancel` | tenant_admin, nigeria_office_staff |
| PATCH | `/v1/billing/{id}/apply-carryover` | tenant_admin, nigeria_office_staff |
| GET | `/v1/billing/summary` | tenant_admin, nigeria_office_staff (`?customer_id=` required, else `422`), customer (always their own; any `customer_id` is ignored) — one customer's totals over all their invoices: `{invoice_count, open_invoice_count, total_billed_ngn, total_paid_ngn, amount_due_ngn}` (journey audit CU-03, see notes below) |
| GET | `/v1/billing/payments` | tenant_admin, nigeria_office_staff — recent payments across all billings (`?limit=`, default 8, max 50); feeds the §6.1 dashboard "Recent payments" table (P2-5) |
| POST | `/v1/billing` | tenant_admin, nigeria_office_staff — generate invoices for a cleared container (see below) |
| POST | `/v1/billing/{id}/charges` | tenant_admin, nigeria_office_staff |
| GET | `/v1/billing/{id}/charges` | tenant_admin, nigeria_office_staff, customer (own) |
| DELETE | `/v1/billing/{id}/charges/{charge-id}` | tenant_admin, nigeria_office_staff |

**Generate invoices** — `POST /v1/billing` body `{ "container_id": "<uuid>", "customer_id": "<uuid, optional>" }` (2026-11-14):

- `container_id` must be a UUID of a container in this tenant that has reached `cleared` (or later), else `422 CONTAINER_NOT_CLEARED`.
- **With `customer_id`** it invoices that one customer → `201` with `{ container_id, results: [<row>] }`. Otherwise `422` with the rule id:
  `CUSTOMER_NOT_ON_CONTAINER`, `ALREADY_BILLED` (message carries the invoice number), `NO_CBM`, `RATE_CONFIG_MISSING`, `GENERATION_ERROR`.
- **Without `customer_id`** it invoices every customer on the container who has no invoice yet → `200` with `{ container_id, results: [<row>, …] }`. Safe to run again: customers already invoiced come back as `existing`.
- Each result row: `{ customer_id, customer_name, status: created | existing | skipped | failed, billing_id, invoice_number, reason, detail }`.
- Idempotent per (customer, container): a partial unique index (migration 062) allows one live invoice; an existing one is returned untouched and nothing is notified, published or audited again.
- Invoice number, the invoice row and the carryovers/credits it absorbed are written in one transaction; a carryover applied by a concurrent request raises and rolls the whole invoice back (that customer comes back `failed` and is picked up on the next run).
- When any customer comes back `skipped` or `failed`, tenant admins and Nigeria staff get an in-app `invoice_not_generated` notification with the reasons.

**Unbilled customers** — `GET /v1/billing/unbilled` (tenant_admin, nigeria_office_staff, 2026-11-14): customers on a cleared
container who have CBM to bill and no live invoice, `[ { container_id, container_number, container_status, customer_id,
customer_name, total_cbm } ]`, newest container first, max 200. Customers whose approved packing lists carry no CBM are
omitted (nothing to bill). Feeds the dashboard queue; complete it with `POST /v1/billing { container_id }`.

**Every change to what an invoice owes is one transaction, and keeps the status honest (2026-11-14).** Adding or removing a
misc charge, applying a carryover, re-pricing after a CBM dispute, accruing or waiving a storage fee, and approving an
immediate refund each commit as a unit (`shared/billing_money.py`, `shared.db.tenant_transaction`), change the total
*relatively* (`total_ngn + delta`, so a payment that lands meanwhile is kept), recompute `status` for the four money
statuses (`unpaid`/`partially_paid`/`paid`/`overpaid`; `waived`, `cancelled`, `released_with_outstanding` are left alone), and
open a `pending_review` refund request for any *new* overpayment (an invoice already overpaid is not refunded twice).
Consequences you can rely on: a `paid` invoice that gains a charge or carryover becomes `partially_paid`; deleting a charge
re-checks the invoice is still `unpaid` under its row lock (`BILLING_NOT_UNPAID`), so a payment between the check and the
delete cannot slip past; deleting the same charge twice reduces the total once; applying one carryover twice applies it once
(`BR-CARRYOVER-002`); resolving a dispute twice re-prices once (`409` illegal transition on the second).

**Add misc charge** — `POST /v1/billing/{id}/charges` body:
```json
{
  "description": "Customs examination",
  "amount_ngn": "15000",
  "charge_type": "service_charge",
  "charge_type_id": "uuid"
}
```
- `charge_type` is the enum category (`storage_fee`, `service_charge`, `other`, …) used for totals.
- `charge_type_id` (optional) attributes the charge back to a configured `charge_type` row so it
  counts toward that type's `usage_count` (migration 035, §4.4). Omit / NULL for free-form charges.

### GET /v1/billing — ground-truth security fix (2026-07-19)

`_BILLING_READ_ROLES` allows the `customer` role to call this endpoint, but `service.list_billing()` had **no ownership scoping at all** — any authenticated customer hitting `GET /v1/billing` with no filters got every billing record in the tenant (amounts, payment status, other customers' names), a cross-customer financial-data leak. Same bug class as the `GET /v1/customers` gap fixed 2026-07-09 (see `07_api_tenant_management.md`).

Fixed: `list_billing()` now takes an optional `ctx`; when `ctx.role == CUSTOMER`, it resolves the caller's own `customer_id` via `get_customer_by_user_id()` and **force-overrides** `filters["customer_id"]` to it — a customer's own `?customer_id=` query param is silently discarded rather than trusted, so there is no way to request someone else's records by passing a different ID. A customer with no linked `customer` row gets an empty page, not an error. Staff calls (`ctx.role != CUSTOMER`, or no `ctx` passed at all for internal callers) are completely unaffected.

Verified live: a customer (`Emeka Obi`) hitting `GET /v1/billing` now gets 0 results instead of another customer's (`Funmilayo Adeyemi`'s) `paid` billing record with full amounts. Tests: `TestListBilling` (5 cases) in `tests/unit/test_billing.py`.

### GET /v1/billing — `sort`/`direction` (row 7.37)

| Param | Type | Notes |
|---|---|---|
| `sort` | string | `invoice_number` or `billed_at` (default `created_at`) — must be a single identifier from `shared/pagination.py::ALLOWED_SORT_FIELDS`; anything else is `422`. (Until 2026-09-23 a payload ending in `.created_at` bypassed validation and reached `ORDER BY` — a CRITICAL SQL injection reachable by the customer role; see `00_CROSS_CUTTING_STANDARDS.md` §2.2) |
| `direction` | `asc` \| `desc` | default `desc` |

Wires up BillingList's 'Reference'/'Billed' columns, which declared `sortable: true` on the shared `Table` component but had no `onSort` handler and no backend support — the sort chevrons were purely decorative. `list_billing_all()` prefixes `sort_field` with the `b.` table alias before calling `build_paginated_query()` (it sorts the aliased `billing b` table directly, not a flattened subquery like `tracking/repository.py::list_containers` does). Note the 'Reference' column renders `invoice_number`, not `reference_number` — the latter belongs to `payment_record`/`release_note`, not `billing`; `billed_at` (migration 006) is the real column backing the 'Billed' column, not `created_at`.

### GET /v1/billing — `status` (multi-select), `created_after`/`created_before` (2026-09-07)

Ground-truth gap found live, reported by the user: "let's double check the billing details filters and date ranges search and other filters are correctly doing what they should do." `BillingList.tsx`'s "calendar" button and "Filters" button both rendered with no `onClick` handler at all — pure dead UI, indistinguishable from a working date-range picker and filters panel. Investigation found the backend had zero support to back them: `BillingListParams` had no date fields, `handler.py` parsed only a single `status` value, and `list_billing_all()` only ever compared `b.status = %(status)s`.

| Param | Type | Notes |
|---|---|---|
| `status` | comma-separated string | multi-select — `b.status = ANY(%(statuses)s)`, same idiom as `tracking/repository.py::list_containers`'s `status = ANY(...)`. A bare single value is a 1-element list. |
| `created_after` | ISO date (`YYYY-MM-DD`) | filters `b.billed_at >= %(created_after)s` — records with `billed_at IS NULL` (never billed) are correctly excluded by SQL NULL semantics, not a bug. |
| `created_before` | ISO date (`YYYY-MM-DD`) | filters `b.billed_at <= %(created_before)s` |

Fixed by wiring `BillingList.tsx`'s calendar button to the shared `DateRangeFilter` component (against `billed_at`, since that's the column the 'Billed' column and its sort already use — not `created_at`) and building a real Filters panel with a granular multi-select over `PaymentStatus`, following the exact `china/ContainerList.tsx` pattern (`filtersWrap`/`filtersPanel`/`toggleStatus`/`clearAllFilters`). The single-select status chips and the panel's multi-select share one `activeStatuses` array so the two entry points can never silently combine.

### GET /v1/billing — `?q=` search was silently dropped + record-payment context (2026-10-03)

Reported live: "billing filters and search… not working properly." Two issues:

1. **Search did nothing.** `BillingList.tsx`'s search box sends `?q=`, and `list_billing_all()` already had the `ILIKE` predicate (`b.invoice_number`/`cu.name`/`c.container_number`), but **`handler.py` never read the `q` query param** into `filters` — so it was discarded before reaching the service. Fixed by parsing `q` in the `GET /v1/billing` branch (the one line between `created_before` and `limit`). Regression test: `TestBillingHandlerQueryParams::test_search_query_param_reaches_the_service`. Verified live: `?q=Amara` → 6 matches, `?q=INV-S-0309` → 1, container number → container-scoped, nonsense → 0.
2. **Record-payment modal lacked context.** The modal showed only Amount/Method/Reference — nothing about *who* is paying or *what* for. `list_billing_all()` now also selects `cu.phone AS customer_phone, cu.email AS customer_email` (and `_enrich_billing` passes them through), so the list/detail response carries the customer's contact. The `RecordPaymentModal` (`BillingDetail.tsx`) now leads with a context card: customer name + phone + email, invoice number, container, status badge, and a Total due / Already paid / Outstanding summary; the amount field pre-fills with the outstanding balance (editable for partials). New response keys: `customer_phone`, `customer_email` (nullable).

### PATCH /v1/billing/{id}/apply-carryover — 500 (uuid cast) + status recompute + detail context (2026-10-03)

Reported live: "carry over payment seems not to be working." Three issues:

1. **Apply always 500'd.** `repo.mark_carryovers_applied()` and `mark_credit_refunds_applied()` compared a `uuid` PK against a **bound Python-string array** — `AND id = ANY(%(ids)s)` → `psycopg2 UndefinedFunction: operator does not exist: uuid = text`. Every manual carryover application raised a 500 (and the same function on the billing-generation auto-apply path and the CBM-dispute credit-refund path shared the latent fault). Fixed with an explicit `::uuid[]` cast on the bound array. **Unit tests can't catch this** — they mock `execute_write_with_tenant`, so the SQL never runs; verified live instead (apply → 200, ledger row flips to `applied` with `target_billing_id`/`applied_at`, billing total/balance updated).
2. **Status not recomputed.** Applying carried-forward debt raises `total_ngn`, so the generated `balance_ngn` grows — but `status` was never recomputed, leaving a formerly-`paid` record `paid` while now owing. `apply_carryover` now recomputes the money status (`unpaid`/`partially_paid`/`paid`/`overpaid`) from the fresh balance via the new `repo.set_billing_status()`, for the four money statuses only (`released_with_outstanding` left untouched; `cancelled`/`waived` already blocked). New test `test_applying_to_a_paid_billing_recomputes_status_to_partially_paid`.
3. **Picker offered un-appliable credits + thin detail header.** The "Apply carryover" modal loaded **every customer's** outstanding carryovers, but `apply_carryover` rejects a customer mismatch (`BR-CARRYOVER-003`) — so most picks 422'd. `loadCarryovers()` now scopes to `customer_id: billing.customer_id`. Separately, the `BillingDetail` hero now leads with the **customer name** (was the container number) plus invoice number, container, and the customer's phone/email (same fields added in the 7.88 note above).

Note on semantics: a carryover is **outstanding debt carried forward** to the next shipment (migration 003's `carryover_ledger` — "outstanding balance carried forward"), so applying one *increases* the target invoice. Overpayments are a separate path (`create_overpayment_refund_request`), not carryovers.

Verified live against the real local stack: `GET /v1/billing?status=unpaid,released_with_outstanding` returned exactly the 3 matching records out of 4 total; `created_after=2099-01-01` returned 0; `created_after=2020-01-01` returned only the 1 record with a non-null `billed_at`. Tests: `TestListBillingAllRepositoryFilters` (5 cases) and `TestBillingListHandlerQueryParams` (3 cases) in `tests/unit/test_billing.py`; `BillingList.test.tsx` gained 3 cases covering the date filter, the multi-select panel, and Clear all filters.

**Follow-up (2026-09-07):** the user asked to check every page with a "calendar" filter, not just billing. Added an exact custom From/To date pair next to `BillingList.tsx`'s preset button (the backend already accepted `created_before` from the fix above, but the frontend never sent it) — same shared `useDateRangeFilter` hook now used by ContainerList, ClaimList, NotificationLog, and TenantReports. Tests: `BillingList.test.tsx` gained 1 more case.

### GET /v1/billing/{billing-id}/detail — billing had no by-id read at all (2026-11-07)

Ground-truth gap: the API had **no endpoint that reads one billing record by its own id**. The bare
`GET /v1/billing/{resource-id}` route takes a *customer* id, and since both are UUIDs the two shapes
cannot be told apart, so the single-record read needed its own path.

Both detail pages worked around it the same way — `BillingDetail.tsx` and
`MyBillingDetail.tsx` called `billingApi.list()` and searched the result client-side:

```ts
const result = await billingApi.list()
const found = result.data.find((b) => b.id === id) ?? null
if (!found) { setError('Billing record not found.') }
```

`billingApi.list()` passes no `limit`, so it got the server default of **50 rows**. Consequences:

1. **Any record past the first page was unreachable.** Record 51+ opened as "Billing record not
   found." on a direct link or a page refresh — the record exists, the customer is entitled to it,
   and the page says it does not exist.
2. **Worse after a mutation, not just on arrival.** `load()` is the refresh after recording a
   payment, confirming a payment claim, waiving storage fees and removing a charge (6 call sites).
   Arriving from the list seeded `billing` from router state, so an off-page record *displayed*
   correctly — then the first payment recorded against it replaced the open record with "not found."
3. **50 enriched rows fetched to display one.** `_enrich_billing()` issues 4 queries per row, so each
   refresh of one invoice cost ~200 queries.

Fixed by adding `GET /v1/billing/{billing-id}/detail` (`service.get_billing`), which returns the
**byte-identical** shape to the matching `GET /v1/billing` row — verified by diffing both responses
key-for-key against the live stack (no missing keys, no extra keys, no differing values). This
required adding the `customer` join to `repo.get_billing_by_id()`, which previously selected only
`b.* , c.container_number`; without it `_enrich_billing` would have returned a record whose
`customer_name` / `customer_phone` / `customer_email` were all null while the same record carried
them when listed.

**Authorization.** A by-id read is addressable by guessing, so the ownership check lives in the
service, not the caller: `CUSTOMER` role is resolved to its own `customer_id` and compared to the
record's, the same force-scoping `list_billing()` and `get_billing_for_customer()` already use, and
it **fails closed** — a customer-role token with no `customer` row is denied, not served. Verified
live: owner → 200; a different customer → 403; `china_office_staff` (not a billing read role) → 403;
another tenant's staff reading this id → 404, not a leak; unknown id → 404.

Tests: 5 cases in `tests/unit/test_billing.py::TestBillingService` (enriched shape, 404, another
customer refused, own record allowed, unmapped customer fails closed). `BillingDetail.test.tsx`
asserts the page calls `billingApi.get(id)` and **never** `billingApi.list()`.

## Billing Calculation (Rule BR-BL-001)

Triggered when container status → `cleared`. For **each customer** in the container:

**Ground-truth fix (2026-07-18):** `services/billing/handler.py`'s EventBridge branch (`source=logistics.tracking, detail-type=PaymentDue → auto-create billing`) was correctly implemented but **never actually invoked** — `infrastructure/aws/modules/eventbridge/main.tf`'s routing rules only fan `PaymentDue` out to the SMS/WhatsApp notification queues; there was no rule/target wiring EventBridge to invoke the billing Lambda itself. A container could sail through `cleared` → `at_warehouse` ("ready for pickup") with **zero billing records ever created**, in both local dev and production — the customer would see no bill at all. Fixed by having `services/tracking/service.py`'s `cleared`-transition handler call `services/billing/service.py`'s `handle_payment_due()` directly (synchronous cross-service call — same precedent as `check_container_limit` in the same file). The `PaymentDue` event publish is unchanged and still fires (it's what the SMS/WhatsApp routing rules key off for the customer notification); billing generation no longer depends on it. Verified live end-to-end: fresh container walked through the full state machine via the real API → billing row appeared the instant `cleared` fired, visible to the customer via their own `GET /v1/billing/{customer-id}` call. Tests: `test_cleared_publishes_payment_due_per_customer` (updated) + `test_cleared_still_publishes_events_when_billing_generation_fails` (new) in `tests/unit/test_tracking.py`.

1. Sum CBM from all `packing_list_item` rows (via approved packing lists for this customer+container), **grouped by package type** (`repo.get_cbm_by_package_type`, `GROUP BY package_unit`) — `repo.get_cbm_and_carton_totals` (flat sum) is still called too, for `total_cartons` and the overall `total_cbm` used in the skip-guard.
2. Fetch the CBM rate config via `shared.cbm_rate.get_cbm_rate_config(tenant_id)` — **not** a raw `tenant_config` read (2026-09-20). Returns `{currency: "usd"|"ngn", rate_mode: "flat"|"per_package_type", carton_rate, bag_rate, bale_rate}`, backward-compatible with the pre-2026-09-20 single-rate shape at read time (no migration needed). See `07_api_tenant_management.md`'s CBM Rate section for the full config shape and the `rate_mode`/currency semantics.
3. Fetch `dollar_rate` via `shared.fx_rate.get_effective_dollar_rate(tenant_id)["rate"]` — **not** `tenant_config` directly (2026-09-19). The base rate is Bybit's live P2P black-market rate plus this tenant's markup; see `07_api_tenant_management.md`'s Dollar Rate section for the fetch/cache/fallback chain. The resolved rate is frozen into `billing.exchange_rate_ngn` at creation time exactly as before — only where the number comes from changed, not the freeze-at-creation behavior.
4. Price each package-type bucket at its own rate (`shared.cbm_rate.compute_cbm_charge`) — a normalized bucket, `carton`/`bag`/`bale`, with any other `package_unit` (pallet, item, mixed, unspecified, or any other free-text value) folded into the `carton` bucket. Each bucket's subtotal is rounded to 2dp independently, then summed — so the stored `cbm_breakdown` always sums exactly to the total charged, never off by a cent from rounding a combined figure. "Flat" mode is not a separate branch here — it's simply the case where `carton_rate == bag_rate == bale_rate`, so a flat-rate tenant's math is identical to today's pre-2026-09-20 behavior.
   ```
   charge = Σ bucket_cbm × bucket_rate   (in the tenant's configured currency)
   if currency == usd:  subtotal_usd = charge;  subtotal_ngn = subtotal_usd × dollar_rate
   if currency == ngn:  subtotal_ngn = charge;  subtotal_usd = subtotal_ngn / dollar_rate   (back-derived, for the columns/exports/UI that already expect a USD figure)
   ```
   `billing.cbm_rate_usd` (the pre-existing single-scalar column, still read by CBM dispute resolution, exports, and staff/customer UI) is set **exactly** to the tenant's one effective rate (in USD terms) whenever `carton_rate == bag_rate == bale_rate` — no rounding drift introduced for the common case — and only falls back to the blended average (`subtotal_usd / total_cbm`) when the three rates genuinely differ, since no single "the rate" exists to report exactly in that case.
   `billing` gains three new columns (migration 050) recording *how* the invoice was actually priced: `cbm_rate_currency` ('USD'/'NGN'), `cbm_rate_mode` ('flat'/'per_package_type', purely descriptive), and `cbm_breakdown` (JSONB, always populated — `{"carton": {"cbm", "rate", "subtotal"}, "bag": {...}, "bale": {...}}`, in the tenant's configured currency). `cbm_breakdown` becomes historical record only, not reconciled, if a later CBM dispute adjusts `total_cbm` — disputes are whole-invoice corrections with no notion of *which* package type's count was wrong (see CBM Dispute section below).
5. Check `carryover_ledger` for outstanding entries for this customer → sum as `carryover_ngn`
6. Read the customer's unspent credits: `refund_request` with status `applied_as_credit` and customer_choice `credit_next_shipment`, oldest first. A credit is worth its **approved** amount minus `credit_applied_ngn` (what earlier invoices used).
7. Calculate totals (changed 2026-11-17, audit BE-07; see "Implementation notes — an invoice never goes below zero" below):
   ```
   due_ngn       = subtotal_ngn + carryover_ngn
   credits_ngn   = credits taken oldest first, never more than due_ngn
   total_ngn     = due_ngn - credits_ngn            (never negative)
   status        = 'paid' if total_ngn == 0 else 'unpaid'
   ```
   Misc charges and storage fees are added to the total later, through `shared.billing_money.adjust_billing`.
8. Insert `billing` record with `credits_applied_ngn = credits_ngn`
9. Mark applied carryovers as 'applied' with `target_billing_id`
10. Add what was taken to each credit's `credit_applied_ngn`; a credit becomes `processed` only when it is used up, otherwise it stays `applied_as_credit` with the rest
11. Publish `PaymentDue` event per customer

## CBM Dispute State Machine

```
submitted → acknowledged → investigating → escalated_china → resolved_adjusted → closed
                                         → resolved_no_change → closed
```

**Staff bell (2026-09-12):** filing a dispute (`file_cbm_dispute`) now also writes a `staff_notification` row for `nigeria_office_staff`/`tenant_admin`; the SLA-breach and auto-escalation cron jobs (`scheduled/sla_check.py`, `scheduled/dispute_escalation.py`) each gained a matching in-app notification alongside their pre-existing email. Full account in `15_api_notifications.md`.

**Key rules:**
- Acknowledgement must happen within 24h (SLA tracked)
- `investigating → escalated_china`: auto after N days (tenant_config `dispute_escalation.auto_escalate_days`) or manual
- `resolved_adjusted`: corrected_cbm must differ from original; recalculates billing — always as `corrected_cbm × billing.cbm_rate_usd` (the invoice's own frozen per-invoice rate), unchanged by the 2026-09-20 per-package-type work above; no code changes were needed there since that rate is already exact (or the correct blended average) regardless of how many package types went into the original invoice — live-verified against a real per-package-type invoice.
- `resolved_no_change`: must provide resolution_notes

### CBMDispute Wire Format — SLA Fields

`_fmt_dispute` computes and returns these SLA fields (all ISO datetime strings or null):

| Field | Source | SLA window |
|---|---|---|
| `submitted_at` | `created_at` | — |
| `acknowledged_at` | `acknowledged_at` column | — |
| `acknowledge_due_by` | `submitted_at + 24h` | Match `sla_check.py._SLA_WINDOW` |
| `investigate_due_by` | `acknowledged_at + 5d` | Match `dispute_escalation._DEFAULT_ESCALATE_DAYS` |
| `resolve_due_by` | `acknowledged_at + 7d` | — |
| `auto_escalated_at` | `updated_at` proxy when `status ∈ {escalated, escalated_china}` | — |

These fields are present on all dispute objects (embedded in billing response `_active_disputes`, list endpoint, and detail endpoint).

### Billing Recalculation on Dispute Resolution
When `resolved_adjusted`:
1. Update `billing.total_cbm` = dispute.corrected_cbm
2. Recalculate: subtotal_usd, subtotal_ngn, total_due_usd, total_due_ngn, outstanding_ngn
3. Publish `CBMDisputeResolved` event
4. If customer already paid and new total < paid → create overpayment refund_request

## GET /billing/{customer-id} Response

Include nested data: payments list, carryovers list, misc_fees list, active disputes. Filter by `?container_id=`.

## Billing Void / Cancel (PATCH /billing/{id}/cancel)

Request body: `{ "cancel_reason": "string" }` (required, max 500 chars).

Guards (all must pass; any violation → 422 `BUSINESS_RULE_VIOLATION`):
1. Billing status must be `unpaid` — billing with any payment cannot be cancelled.
2. No confirmed `payment_record` rows linked to this billing.
3. No active (non-terminal) `release_note` rows linked to this billing.
4. (2026-11-19) If the invoice used customer credit (`credits_applied_ngn > 0`) but that use is not fully recorded in `billing_credit_application` (an invoice issued before migration 070) → 422 `rule_id: CREDIT_NOT_TRACEABLE`. Restore the credit by hand first (runbook).

On success, in one transaction (2026-11-19):
- Sets `billing.status = 'cancelled'`; records `cancel_reason`, `cancelled_by`, `cancelled_at`.
- Gives back every credit the invoice used: `refund_request.credit_applied_ngn` falls by what this invoice took, a used-up (`processed`) credit is `applied_as_credit` again, and each `billing_credit_application` row is stamped `reversed_at`.
- Reopens the earlier balances it carried over: `carryover_ledger` rows `applied` to it become `outstanding` (target and `applied_at` cleared), so the customer's next invoice picks them up.
- Writes an audit log entry; `after_state` lists `credits_restored` (`refund_request_id`, `amount_ngn`) and `carryovers_reopened`.
- Returns the updated billing row plus `credits_restored_ngn` and `carryovers_reopened` (a count).

~~Before 2026-11-19 the credit an invoice used stayed spent when it was cancelled, and its carried-over balance was lost.~~ An invoice paid in full by credit is issued `paid` and cannot be cancelled (guard 1).

Billing status values (migration 017 adds `cancelled` to existing CHECK constraint):
`unpaid | partially_paid | paid | overpaid | waived | released_with_outstanding | cancelled`

## Acceptance Criteria

- [x] Billing auto-calculated on `cleared` container status
- [x] CBM summed correctly from packing list items
- [x] Carryover balances applied from carryover_ledger
- [x] Credits from approved refunds applied
- [x] CBM dispute full lifecycle with 8 states (including `rejected`)
- [x] Billing recalculated on dispute adjustment
- [x] `PaymentDue` and `CBMDisputeResolved` events published
- [x] Customer sees only own billing records
- [x] Billing cancel endpoint guards: unpaid status, no payments, no active release notes (migration 017)
- [x] Apply carryover endpoint: PATCH /billing/{id}/apply-carryover links an outstanding carryover to a billing and adds its amount to the total (guards: billing not cancelled/waived; carryover must be outstanding and same customer)
- [x] `GET /v1/billing?sort=&direction=` — `invoice_number`/`billed_at`, wired to BillingList's `sortable: true` columns (previously dead UI)
- [x] `GET /v1/billing/summary` — a customer's totals over all invoices; cancelled, waived and carried-over invoices owe nothing; every invoice carries `amount_due_ngn` (journey audit CU-03)

**Ground-truth gap found while auditing log coverage (2026-09-07):** two money-affecting writes had no `log_audit()` call. `handle_payment_due` (the EventBridge-triggered function that creates the invoice itself) was completely unaudited — the one real billing-money write with zero trail. `reject_dispute` was the one CBM-dispute status transition not logged (acknowledge/escalate/resolve all were). Both now log (`entity_type="billing"`/`"cbm_dispute"`). Fixing `handle_payment_due` also surfaced a separate, more serious bug — see `02_shared_utilities.md`'s `log_audit` write-up: passing a non-UUID `actor_id` placeholder for a system-triggered action silently fails the insert entirely (caught here, and in the pre-existing `payment_release/service.py::process_webhook_payment`, which had the same bug). Full account in `07_api_tenant_management.md`'s "Tenant Activity Log" section.

**Correction (2026-09-09) to the "it's what the SMS/WhatsApp routing rules key off for" claim above:** that was wrong — the routed EventBridge envelope never actually reaches `shared/notifications.py`'s SQS pipeline at all (confirmed while investigating a separate reported bug: a rejected payment claim sent no notification to anyone). `handle_payment_due` never called `enqueue_notifications`, so a fresh invoice generated **zero customer notification**, same silent gap as everywhere else the EventBridge-only pattern was used. Fixed by calling `enqueue_notifications(event_type="payment_due", ...)` directly at the end of `handle_payment_due` — best-effort, wrapped in try/except so a notification failure can never fail billing generation. Full account, including the other 5 events found in the same state, in `15_api_notifications.md`. Tests: `TestHandlePaymentDueNotification` in `tests/unit/test_billing.py`.

**Customer bell (2026-09-12):** `handle_payment_due` now also writes an in-app customer notification when the invoiced customer has a portal account, reusing the same `staff_notification` table as the staff bell (see this doc's earlier "Correction" entry). Full account in `15_api_notifications.md`.

## Implementation notes — dispute detail for China staff (audit UX-01, 2026-11-16)

`GET /v1/billing/disputes/{id}` returns one dispute with the measurement facts around it: the dispute fields of the list endpoint plus `customer_name`, `container_number`, `reason`,
`customer_measured_cbm`, `billed_cbm`, `resolution_notes` and `lines[]` (the approved packing-list lines the customer's CBM on that container is summed from: `reference`, `carton_tag`,
`description`, `quantity`, `package_unit`, `cbm`, `length_cm`, `width_cm`, `height_cm`, `weight_kg`). **It carries no amount, rate or payment**, which is the point: `china_office_staff` may resolve
disputes (`_RESOLVE_ROLES`) but is denied the invoice routes, so until this existed they were handed disputes they had no screen to open. `404` for an unknown dispute or another tenant's. Two queries,
`repo.get_dispute_measurements` and `repo.list_measurement_lines`, both tenant-scoped; the second uses the same set as invoice generation (`pl.status = 'approved'`, same customer and container).
Nigeria staff and admins keep the inline view on the invoice page (a deliberate choice recorded in `AUDIT_GAPS.md`). Tests: `TestDisputeDetailForChinaStaff` (`tests/unit/test_billing.py`),
`tests/db/test_dispute_detail.py`. API Gateway route added (`GET /v1/billing/disputes/{id}`); Postman has "Get Dispute (measurements only)".

## Implementation notes — invoice list export (2026-11-16)

`GET /v1/billing/report?created_after=&created_before=` (billing service; tenant admin and Nigeria staff) returns the reports page's aggregates: `overview`, `claims`, `container_pipeline` (8 fixed weeks), `top_customers` (top 20) and `container_billing` (top 200 containers by amount billed, from `get_container_billing`, shared with the export). Its export, `GET /v1/billing/report/export` (excel service, tenant admin only, 2026-11-20), has every container in the period; see `19_excel_import_export.md` "Report export". Ground-truth gap closed 2026-11-20: the reports page showed two Export buttons with no handler.

`GET /v1/billing/export` (excel service; **tenant admin only** since 2026-11-17) exports the invoice list's filters and sort as xlsx or csv; see `19_excel_import_export.md`. The invoice list's WHERE clause moved to `shared/list_filters.py::billing_filter`, shared by the list and the export; the generated SQL is unchanged (checked for 7 filter combinations). Not changed: the list's `q` search treats `%` and `_` as LIKE wildcards (bound, so not an injection, but `50%` matches more than it says); global search (`21_missing_endpoints.md` Part 12) escapes them.

## Implementation notes — dispute list names its customer, invoice and container (2026-11-16, audit UX-06)

`GET /v1/billing/disputes` rows gain **`customer_name`**, **`invoice_number`** and **`container_number`** (joined from `customer`, `billing` and `container`, every join tenant-scoped; each is null if the record is gone). Names and references only, no amounts: China staff read this list and may not read invoice money. Before, the list showed eight characters of the billing UUID and staff could not tell disputes apart without opening each one. The detail endpoint (`GET /v1/billing/disputes/{id}`) already carried customer and container. The frontend `CBMDispute` type has the three fields as optional.

**Wire note (2026-11-17):** `GET /v1/billing/disputes` now returns `meta.pagination.total_count`, counted with the same filters as the page (`status`, `customer_id`; `repository.count_all_disputes` and `list_all_disputes` share `_dispute_predicates`). It returned only `has_more` before.

**Ground-truth gap found while adding the joins: page 2 of every aliased, joined list failed.** `build_paginated_query` put a bare `id` in the cursor condition and in `ORDER BY`. The condition sits in WHERE, where an output column name cannot stand in, so as soon as a list joins another table (they all have an `id`) Postgres answers "column reference "id" is ambiguous". The first page worked, which is why nothing caught it; every later page failed. Affected: invoices, damage claims, release notes, staff notifications and the carryover ledger, and the dispute list would have been the sixth. The tracking container list had been wrapped in a subquery to dodge exactly this. Fixed in `shared/pagination.py`: the id tiebreaker is qualified with the sort field's alias (`b.id`).

**Second defect, same helper: the cursor was always built from `created_at`.** `extract_page` defaults to it, so a list sorted by another column (invoices by invoice number or billed date, claims, containers) built its page-2 cursor from `created_at` and compared that against the sort column. `extract_page` now takes the sort column, and the three lists a user can sort (`list_billing_all`, the claims list, `list_containers`) pass it. **Still open:** a sort column that can be NULL (`billed_at` on an unbilled invoice) gives a cursor with no sort value, which the helper treats as "first page".

Verified by running the generated SQL page by page in SQLite (`tests/unit/test_pagination_walk.py`, 17 tests; both defects reproduced by mutation), and by `tests/db/test_paginated_lists.py` (7 tests) for Postgres, **which has not been run** (no Docker): run `make test-db`.

## Implementation notes — an invoice never goes below zero (audit BE-07, 2026-11-17)

**What was wrong.** Invoice generation subtracted every credit the customer held, whole: `total = subtotal + carryover − credits`. A customer holding ₦50,000 of credit on a ₦20,000 charge got an invoice of **−₦30,000**, and all ₦50,000 was marked used, so the ₦30,000 was owed to nobody and kept for nobody. Confirming the sign conventions first (the brief asked for that) found a second defect: the credit was valued at the **requested** amount (`refund_request.amount_ngn`), not the approved one, so a credit approved for less than was asked reduced the invoice by too much.

**Sign conventions (confirmed in code).** Carryovers are always positive (debt carried from a release with outstanding balance) and add to what is due. Credits are positive amounts that reduce it. `total_ngn`, `amount_paid_ngn` and the generated `balance_ngn = total_ngn − amount_paid_ngn` are what the customer owes, paid, and still owes.

**What it does now.**
- Credits are taken oldest first and only up to what is due (`services/billing/service.py::_credits_to_apply`). The rest of a credit stays the customer's: `refund_request.credit_applied_ngn` records how much invoices have used, the row stays `applied_as_credit` until that reaches the approved amount, then becomes `processed`.
- A credit is worth its approved amount.
- An invoice with nothing left to pay is issued as `paid` (it was `unpaid` with a zero or negative total).
- The invoice records the credit it absorbed in `billing.credits_applied_ngn`, returned as **`adjustments_ngn`** (negative) on the invoice responses. Both invoice pages already had an "Adjustments" row that this field was never filled for, so the parts of an invoice now add up to its total on screen and in the exports (single invoice csv/pdf: `credits_applied_ngn`; xlsx: "Adjustments (NGN)"; invoice list export: "Credits Applied (NGN)").
- The write is guarded: a credit is updated only if `credit_applied_ngn` is still what the sum was based on and the new value does not exceed the approved amount; otherwise `LedgerConflictError` rolls the invoice back and the generate-missing-invoices action retries it with fresh numbers. Two invoices cannot spend the same credit.
- `shared.billing_money.adjust_billing` floors the total at zero (`GREATEST(total + delta, 0)`) and returns `total_before_ngn`. A reduction that would go past zero can now happen legitimately (a credit paid for part of an invoice and a CBM dispute or waiver then reduces the charge); `new_overpayment` counts the part below zero as owed to the customer, so `adjust_billing_and_refund_overpayment` opens a `pending_review` refund for it, the same way it does for cash paid above the total.
- Migration 066 adds `CHECK (total_ngn >= 0)` on `billing` (see `05b_database_schema_extended.md`).
- Audit: the invoice `CREATE` entry now carries `status`, and `credits_applied` (each refund id and the amount taken).

**Wire format.** `adjustments_ngn` on invoice responses is now the negative of the credit applied (was always `0`). `GET /v1/refunds/{id}` and the refund list gain `credit_applied_ngn`.

**Known gaps (not changed).**
- **Cancelling an invoice does not give back the carryovers or credit it absorbed.** `PATCH /billing/{id}/cancel` only flips the status; an `unpaid` invoice that took ₦5,000 of credit and is then cancelled leaves that ₦5,000 spent, and its carryovers `applied` to a cancelled invoice. This predates this change. A fully credit-covered invoice is `paid` and cannot be cancelled, which limits it to part-covered ones. Fixing it properly needs a per-invoice record of which credit gave what (today only the audit entry has it).
- **A zero-total invoice still sends the fixed "payment due" message** with amount 0.00, because that is the only approved template that tells the customer the shipment has arrived. The in-app notification says "nothing to pay. Your credit covered this invoice." A separate "covered by credit" template is an owner call.
- Invoices issued before migration 066 have `credits_applied_ngn = 0`: the old rule did not record it.

**Tests.** `tests/unit/test_invoice_credits.py` (31; nine protections mutation-checked, each caught). `tests/db/test_invoice_credits.py` (10) runs the statements against a real database: run 2026-11-17, all pass. **It found a bug the unit tests could not:** a used-up credit was set to `completed`, a status `refund_request` does not allow, so any invoice that used a credit failed and rolled back (the customer was not invoiced). That predates BE-07. A used-up credit now becomes `processed`.

## Implementation notes — the invoice records where its exchange rate came from (audit BE-11, 2026-11-17)

- `shared/fx_rate.get_base_market_rate()` / `get_effective_dollar_rate()` now return `rate_source`: `live` (fetched within the 10-minute cache), `last_known` (Bybit unreachable; the last fetched rate, however old) or `hardcoded` (no rate ever fetched; the built-in 1600). **Ground-truth gap fixed:** the hard-coded value was stamped `fetched_at = now`, so it looked freshly fetched; its `fetched_at` is now `null`.
- `handle_payment_due` (every invoice, automatic on clearance and manual `POST /v1/billing/generate`) stores `exchange_rate_source` and `exchange_rate_fetched_at` on the invoice (migration 068).
- **It refuses the hard-coded rate:** no invoice is written; the outcome is `skipped` with reason `RATE_UNAVAILABLE` ("No market dollar rate could be fetched. Generate the invoice again once the rate is available."), which the container run reports and sends to tenant admins and Nigeria staff in-app (`invoice_not_generated`), like `RATE_CONFIG_MISSING`. A manual single-customer generate fails 422 with `rule_id: RATE_UNAVAILABLE`. Applies to manual invoicing too (the brief said automatic; both share the one path, and a manual invoice at a made-up rate is no better).
- **An old rate tells tenant admins:** when the invoice used `last_known` older than `FX_RATE_MAX_AGE_MINUTES` (env, default 120; invalid or < 1 falls back to 120 / 1) — or of unknown age — a staff notification `invoice_old_exchange_rate` goes to `tenant_admin` on that invoice. Never fails the invoice.
- **Staff see it:** `GET /v1/billing/{id}/detail` adds `exchange_rate_source` and `exchange_rate_fetched_at` (ISO) for staff roles only; a customer's read omits both. `BillingDetail` shows "Last known market rate, fetched …" under the exchange-rate line when the source is `last_known`.
- Verified against the dev database (`tests/db/test_invoice_rate_source.py`): with the feed cut and the cache empty, a real invoice is written with `last_known` and the true fetch time, the tenant-admin notice row exists, and the staff detail read shows both; with no stored rate, no invoice is written; the CHECK refuses an unknown source.

## No "payment due" message for an invoice the credit covered (2026-11-19)

**Ground-truth gap closed:** an invoice whose total the customer's credit brought to ₦0 (issued `paid`) still sent the `payment_due` SMS, WhatsApp and email, reading "NGN 0.00 due". `_notify_customer_payment_due` now sends them only when `total_ngn > 0`; the in-app bell still goes out ("nothing to pay. Your credit covered this invoice."). The `PaymentDue` event and tenant webhook are unchanged. A dedicated "covered by credit" message would need its own WhatsApp template approved by Meta; not built.

## Invoice list sorted by billed date pages correctly (2026-11-19)

Unbilled invoices (no `billed_at`) now sort last in both directions, and paging through them no longer restarts at page one. See `02_shared_utilities.md`, "Paging past empty sort values".

## Overdue filter on the invoice list (2026-11-20, audit FD-18)

`GET /v1/billing?overdue=true` (also `1`) returns only overdue invoices: status not paid, waived or cancelled, a balance still owed, billed more than 30 days ago. It is the definition the list's "Overdue (30+ days)" stat counts with (`GET /v1/billing/stats` `overdue`), shared as `shared/list_filters.py::overdue_condition` so the stat and the list it opens cannot disagree. `GET /v1/billing/export` accepts the same parameter. Tests: `tests/db/test_overdue_filter.py` (real Postgres: the list is exactly what the stat counts), `tests/unit/test_list_exports.py`, `tests/unit/test_billing.py`.

### Invoice PDF (FD-39, 2026-11-21)

`GET /v1/billing/{id}/pdf` (excel service; nigeria_office_staff, tenant_admin, customer own only → 404 otherwise) returns `{filename, download_url, expires_in_seconds: 300, ...}`: the branded invoice (line items, totals, how to pay). It replaces `GET /v1/billing/{id}/export?format=pdf`, a landscape table of column names; `?format=pdf` on the export is now 422. See `19_excel_import_export.md` "PDF documents".

## Implementation notes — an invoice says where its carried-over debt went (journey audit CU-08, 2026-12-08)

**Wire format.** `GET /v1/billing/{billing-id}/detail`, `GET /v1/billing` and `GET /v1/billing/{customer-id}` gain `carried_over_to: {billing_id, invoice_number} | null`. It names the invoice an applied carryover moved this one's debt to; when several apply, the newest wins. `services/billing/repository._BILLING_ROW_SELECT` reads it with a `LEFT JOIN LATERAL` on `carryover_ledger`. `get_billing_by_id`, `list_billing_all` and `list_billing_for_customer` all use that select. `GET /v1/billing/{customer-id}` used to have its own query. It now also fills `customer_name`, `customer_phone`, `customer_email` and `pending_payment_claims_count`, which that route returned as null or 0, so it matches the single read.

**Ground-truth gap.** `balance_ngn` is generated, so the source invoice of a carryover keeps showing its balance after the debt moves. It looked payable, but `record_payment` refuses it (`carryover_already_applied`). Online payment and DVA quotes now refuse it up front (`BR-PAY-INIT-006`, `13_api_payment_release.md`). The frontend hides payment on it and links to the target (`frontend/07_domain_modules.md`).

~~**Still open (Phase 1, CU-03):** customer totals still count the source invoice's balance.~~ Closed by Phase 1b, below.

## Implementation notes — what a customer owes, counted once (journey audit CU-03, Phase 1b, 2026-12-08)

**Ground-truth gap.** The customer pages added up `outstanding_ngn` (the raw `balance_ngn`) over the first page of `GET /v1/billing`. That counted a cancelled invoice, a waived one and a carried-over one as owed, missed every invoice past the 50th, and on My shipments took the *oldest* invoice per container (a `Map.set` over a newest-first list), often the cancelled one a reissue replaced. Staff figures had the narrower version of the same bug: `GET /v1/billing/stats` `outstanding_ngn`, the overdue count and filter, receivables ageing, the admin dashboard's outstanding and overdue KPIs, and the receivables report counted a carried-over debt on both invoices.

**One definition of "owed"** (`shared/credit_exposure.py`): `OWED_STATUSES_SQL` (`unpaid`, `partially_paid`, `released_with_outstanding`), `debt_moved_sql(alias)` (an applied carryover moved the debt to another invoice) and `OWED_INVOICE_SQL` (owed status, balance > 0, debt not moved). The customer summary, the DVA allocation (`list_payable_invoices_oldest_first`), billing stats, `overdue_condition`, receivables, the admin dashboard and the receivables report all use it.

**Wire format.**

- Every billing read (`GET /v1/billing`, `/{customer-id}`, `/{billing-id}/detail`) gains `amount_due_ngn`: what can still be paid on the invoice. It is the balance while the invoice is owed, else `0` (cancelled, waived, paid, overpaid, or `carried_over_to` set). `outstanding_ngn` is unchanged (the raw balance) so staff screens and the overpayment note keep it.
- New `GET /v1/billing/summary`, SQL-computed over all the customer's invoices:
  - `invoice_count`: invoices not cancelled.
  - `open_invoice_count`: invoices with something due.
  - `total_billed_ngn`: totals of invoices not cancelled or waived, less any carried-over amount added to them (the moved debt is in both the source and the target total, so it is counted once).
  - `total_paid_ngn`: paid on invoices not cancelled (a waived invoice's payment counts).
  - `amount_due_ngn`: the sum of every invoice's `amount_due_ngn`.
- `GET /v1/billing/stats` `outstanding_ngn` and `overdue`, and the `overdue=true` list filter, leave out an invoice whose debt moved.
- `GET /v1/billing/receivables` leaves such invoices out of the buckets and debtors. A debtor's `over_limit` counts a released-on-credit invoice once (its balance is the same debt as its outstanding carryover), as `shared/credit_exposure` does.

**Code.** `services/billing/repository.get_customer_billing_summary`, `service.get_customer_billing_summary` (customer force-scoped like `list_billing`) and `service._amount_due`, the `summary` route in `handler._dispatch`, `GET /v1/billing/summary` in the API Gateway route map. `services/tenant_management/dashboard.py` and `reports.py` got the moved-debt exclusion.

**Not changed:** the tenant report's billing totals (`tenant_management/repository.get_tenant_report_data`) still sum every invoice's balance. The refund debt check (`refunds/repository.get_unpaid_billing_totals_for_customer`) still counts only `unpaid`/`partially_paid`; Phase 1c reviews it with the refund flow.

**Tests.** `tests/unit/test_customer_billing_summary.py`, `tests/db/test_customer_billing_summary.py` (one customer with every case, all figures agree on ₦21,000), and `tests/unit/test_list_exports.py` (overdue fragment).

## Implementation notes — CBM disputes after payment, and the outcome on the invoice (journey audit Phase 3d, CU-16, JD-8, 2026-12-11)

**Ground-truth gaps found.** `file_cbm_dispute` refused `paid` and `overpaid` invoices outright, so a customer who paid by DVA or card the day the invoice arrived (most of them) could never dispute. Acknowledging, resolving and rejecting a dispute notified nobody, although the invoice banner promised "You'll be notified of the outcome", and once a dispute was decided the banner disappeared: a correction changed the total with no explanation.

**When a dispute can be filed (JD-8 A).** `service._cbm_dispute_refusal`, used by `file_cbm_dispute` and by every invoice read:
- `cancelled` / `waived`: never (`422 INVALID_BILLING_STATUS`).
- Unpaid (`unpaid`, `partially_paid`, `released_with_outstanding`): any time, as before.
- `paid` / `overpaid`: until `cbm_dispute_closes_on` = invoice date (`billed_at`, else `created_at`) + the tenant policy `cbm_dispute.paid_window_days` (default 14, 1–365), inclusive. After it, `422 DISPUTE_WINDOW_CLOSED`: "The CBM on a paid invoice can be disputed for 14 days after the invoice date. The time for this invoice ended on 15 Dec 2026." The window binds staff filing for a customer too.
- One open dispute at a time (`DISPUTE_ALREADY_OPEN`); none after one was resolved (`DISPUTE_ALREADY_RESOLVED`). A rejected dispute can be filed again.

A correction on a paid invoice already re-priced it and opened a `cbm_correction` refund for the overpayment (`repo.resolve_dispute_with_adjustment`); the customer chooses credit or bank on that refund (JD-3, Phase 1c). No change was needed there.

**New fields on every billing read** (`GET /v1/billing`, `/{customer-id}`, `/{billing-id}/detail`):

| Field | Meaning |
|---|---|
| `can_dispute_cbm` | Whether a dispute can be filed now (the rule above). The customer page shows "Dispute CBM" only when true. |
| `cbm_dispute_closes_on` | ISO date: the last day the invoice can be disputed once paid. Null when it has no date. |
| `dispute_outcome` | The latest decided dispute (`resolved_adjusted`, `resolved_no_change`, `rejected`, legacy `closed`), or null; null while another dispute is open. `{dispute_id, status, original_cbm, corrected_cbm, total_before_ngn, total_after_ngn, decided_at, refund: {id, amount_ngn, status} \| null}`. The CBM and totals are set only for `resolved_adjusted`; the totals are null for disputes decided before migration 114. `resolution_notes` is **not** included: staff wrote those notes for each other. |

`has_resolved_dispute` is unchanged; it is now derived from the same read (`repo.get_latest_decided_dispute`), so the invoice read costs no extra query. Lists resolve the tenant's window once per page.

**Migration 114.** `cbm_dispute.total_before_ngn`, `total_after_ngn` (set together) and `refund_request_id` (FK, `ON DELETE SET NULL`), written inside the `resolve_dispute_with_adjustment` transaction; `tenant_policy_history.policy_key` allows `cbm_dispute`.

**Customer notices (CU-16).** After the change is saved, through `shared/customer_notifications.notify_customer` (SMS / WhatsApp / email + the portal bell, which opens the invoice):

| Event | When | Values |
|---|---|---|
| `cbm_dispute_acknowledged` | `PATCH …/acknowledge` | `invoice_number` |
| `cbm_dispute_adjusted` | `PATCH …/resolve` to `resolved_adjusted` | `invoice_number`, `original_cbm`, `corrected_cbm`, `total_ngn` (the new total) |
| `cbm_dispute_upheld` | `resolved_no_change`, or `PATCH …/reject` | `invoice_number`, `cbm` |

`investigating` and `escalated_china` are internal steps and send nothing. A correction that leaves the invoice overpaid also sends `refund_awaiting_choice`, as before.

**Code.** `services/billing/service.py` (`_paid_dispute_window_days`, `_invoice_issued_on`, `_cbm_dispute_closes_on`, `_cbm_dispute_refusal`, `_fmt_dispute_outcome`, `_notify_dispute_customer`; `acknowledge_dispute` / `reject_dispute` take `request_id`), `repository.get_latest_decided_dispute`, `shared/tenant_policies.py` and `services/tenant_management/policies.py` (`cbm_dispute`).

**Tests.** `tests/unit/test_cbm_dispute_window.py`, `tests/db/test_cbm_dispute_outcome.py`.

### Tier 2 Finance Roles & Clean Nigeria Cutover (2026-12-12)

- **Clean cutover:** All billing write routes (`POST /v1/billing`, `POST /v1/billing/{id}/charges`, `DELETE /v1/billing/{id}/charges/{charge_id}`, `PATCH /v1/billing/{id}/waive`, `PATCH /v1/billing/{id}/adjust-cbm`, `POST /v1/billing/{id}/apply-carryover`, `PATCH /v1/billing/carryovers/{id}/exempt`) and aggregate financial read endpoints (`GET /v1/billing/stats`, `GET /v1/billing/unbilled`, `GET /v1/billing/receivables`, `GET /v1/billing/report`, `GET /v1/billing/carryovers`) are restricted to Finance (`accounting_staff`, `finance_manager`) and `tenant_admin`. `nigeria_office_staff` receives 403 on all financial writes and aggregate views, while retaining read-only `GET /v1/billing` and `GET /v1/billing/{id}` to check invoice settlement status before releasing goods.
- **Approval caps:** `accounting_staff` can waive storage fees and adjust CBM within the tenant's configured `staff_approval_limit_usd`; amounts above the limit require `finance_manager` or `tenant_admin` (`403 APPROVAL_THRESHOLD_EXCEEDED`). Carryover exemption (`PATCH /v1/billing/carryovers/{id}/exempt`) requires `finance_manager` or `tenant_admin`.
- **CBM dispute repricing SoD (G6):** `PATCH /v1/billing/disputes/{id}/resolve` with `resolution_type="resolved_adjusted"` (which re-prices an invoice and can trigger an overpayment refund) is restricted to Finance/Admin (`accounting_staff` within cap, `finance_manager`, `tenant_admin`). Non-admin staff cannot self-approve a dispute they submitted (`422 SELF_APPROVAL_FORBIDDEN`), and `china_office_staff` remains limited to operational `resolved_no_change` / `escalated_china` investigation.

### Finance Phase 4 — Container Costing (Vendor AP) & Container P&L (2026-12-12)

All container costing and P&L endpoints are strictly Finance/Admin only (`accounting_staff`, `finance_manager`, `tenant_admin`; ops roles and customers receive `403`):

- **`GET /v1/containers/{id}/costs`:** Lists vendor costs for a container.
- **`POST /v1/containers/{id}/costs`:** Records a draft multi-currency expense (`USD`/`NGN`/`RMB`, computing `amount_ngn` via `fx_rate_to_ngn`; validates any `receipt_file_key` starts with `{tenant_id}/container-costs/{container_id}/`). Supports `is_pass_through_duty` (statutory customs disbursements) and `wht_rate_pct`.
- **`PATCH /v1/containers/{id}/costs/{cost_id}` & `DELETE /v1/containers/{id}/costs/{cost_id}`:** Edits or cancels a `draft` cost (`422 ILLEGAL_TRANSITION` once approved or paid).
- **`POST /v1/containers/{id}/costs/{cost_id}/approve`:** `finance_manager` / `tenant_admin` only. Moves `draft → approved`. Non-admin maker-checker SoD rejects self-approval (`created_by == ctx.user_id` → `422 SELF_APPROVAL_FORBIDDEN`).
- **`POST /v1/containers/{id}/costs/{cost_id}/pay`:** Moves `approved → paid` with `payment_reference` and optional `paid_at`. Non-admin maker-checker SoD rejects self-disbursement (`approved_by == ctx.user_id` → `422 SELF_APPROVAL_FORBIDDEN`).
- **`POST /v1/containers/{id}/costs/receipt-upload-url`:** Generates a cloud-agnostic presigned PUT upload ticket scoped to `{tenant_id}/container-costs/{container_id}/{uuid}.{ext}` (5-minute TTL).
- **`GET /v1/containers/{id}/pnl`:** Returns single-container P&L (`total_billed_ngn`, `total_collected_ngn`, `total_outstanding_ngn`, `refunds_deducted_ngn`, `net_revenue_ngn`, `total_costs_ngn`, `approved_or_paid_costs_ngn`, `draft_costs_ngn`, `pass_through_duty_ngn`, `operating_costs_ngn`, `gross_margin_ngn`, `gross_margin_pct`, `cash_margin_ngn`, `costs_by_category`, and `costs`).
- **`GET /v1/finance/pnl?created_after=&created_before=`:** Returns portfolio-wide P&L summary and per-container breakdown across non-cancelled containers.

### Finance Phase 5 — Period Close, Credit/Debit Notes & Nigeria VAT/WHT (2026-12-12)

All endpoints are strictly Finance/Admin only (`403` for ops roles and customers):

- **`GET /v1/finance/periods?year=`:** Lists monthly `accounting_period` statuses (`open`/`closed`) with close and reopen audit metadata.
- **`POST /v1/finance/periods/{yyyy-mm}/close`:** `finance_manager` / `tenant_admin` only. Captures a close-readiness snapshot (pending claims, open unapplied receipts, pending reversals, draft container costs), locks the month (`status='closed'`), and logs `close_accounting_period`. Subsequent financial writes targeting that month return `422 ACCOUNTING_PERIOD_CLOSED`.
- **`POST /v1/finance/periods/{yyyy-mm}/reopen`:** **`tenant_admin` ONLY** (governance boundary — Finance Managers cannot unlock closed books). Requires mandatory `reason` (5–1000 chars) and logs `reopen_accounting_period`.
- **`GET /v1/finance/notes?period=&billing_id=&note_type=` & `POST /v1/finance/notes`:** Lists and issues sequential Credit Notes (`{SLUG}-CN-YYYYMM-0001`) and Debit Notes (`{SLUG}-DN-YYYYMM-0001`) against tenant invoices (respecting period lock).
- **`GET /v1/finance/tax-summary?period=YYYY-MM`:** Computes Nigerian 7.5% Output VAT and Withholding Tax (WHT) summary for the month, explicitly separating and excluding statutory pass-through customs duties (`container_cost.is_pass_through_duty = TRUE`) from the taxable VAT base.
