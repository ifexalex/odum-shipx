# Task 14 — API Service: Refund Requests + Approval Workflow

## Objective

Implement the Refund Lambda service: refund request creation (overpayment, CBM correction, damage/loss), accounts review with debt check, tiered approval, and credit application.

## Depends On

- Task 06, Task 11 (billing), Task 12 (claims create refund requests)

## Files: `services/refunds/handler.py`, `service.py`, `repository.py`, `models.py`

## Routes

| Method | Path | Roles |
|---|---|---|
| POST | `/v1/refunds` | system (auto), tenant_admin, nigeria_office_staff, customer (own billing only; the customer UI no longer uses it, see "The customer completes their refund") |
| GET | `/v1/refunds` | tenant_admin, nigeria_office_staff, customer (own refunds only, since 2026-12-08) |
| GET | `/v1/refunds/{id}` | tenant_admin, nigeria_office_staff, customer (own) |
| PATCH | `/v1/refunds/{id}/customer-choice` | customer (own; once, while the refund waits for them; 2026-12-08) |
| PATCH | `/v1/refunds/{id}/bank-details` | tenant_admin, nigeria_office_staff (audited pre-payout bank update; 2026-12-09) |
| PATCH | `/v1/refunds/{id}/review` | tenant_admin, nigeria_office_staff (accounts team) |
| PATCH | `/v1/refunds/{id}/approve` | tenant_admin, nigeria_office_staff |
| PATCH | `/v1/refunds/{id}/process` | tenant_admin, nigeria_office_staff |
| PATCH | `/v1/refunds/{id}/reject` | tenant_admin, nigeria_office_staff |

## State Machine

```
pending_review → accounts_reviewed → pending_approval → approved → processed (immediate)
                                                                → applied_as_credit (next shipment)
                                                      → rejected
               → rejected (debt check failed)
```

## Key Business Logic

### Refund Types (BR-RF-001)
Stored in `refund_request.refund_type` (migration 009):
1. **`overpayment`**: `billing.outstanding_ngn < 0`. Customer chooses immediate refund or credit.
2. **`cbm_correction`**: Auto-created when CBM dispute resolved with adjustment.
3. **`damage_or_loss`**: Created when claim resolved with `refund` resolution type, linked via `damage_claim_id`.

### Accounts Review (BR-RF-002)
1. Check customer debt records: query carryover_ledger (outstanding), billing (unpaid)
2. If debts exist:
   - Option: offset refund against outstanding debt
   - If debt > refund → apply refund to debt, set debt_check_passed = false
   - If debt < refund → clear debt, refund remainder
3. If no debts: debt_check_passed = true → auto-advance to pending_approval

### Approval Authority (BR-RF-003)
`approval_level` values (migration 009): `manager`, `head_of_finance` (nullable)
- Overpayment: `manager` approval
- CBM correction: `head_of_finance`
- Damage/loss ≤ $50: Already approved via claim resolution (auto-advance to approved)
- Damage/loss > $50: `head_of_finance`

`amount_approved_ngn` (migration 009) records the final approved payout amount.

### Staff Approval Threshold (BR-RF-005)
When the approver is `nigeria_office_staff`, `approve_refund` reads `refund_threshold_usd.staff_limit` (default 50, from `tenant_config` via `repo.get_refund_threshold_config`) and the dollar rate via `shared.fx_rate.get_effective_dollar_rate(tenant_id)["rate"]` — **not** `tenant_config['dollar_rate']` (2026-09-19; that key is no longer read anywhere — see `07_api_tenant_management.md`'s Dollar Rate section). If `amount_approved_ngn > staff_limit × rate`, an `ApprovalThresholdExceededError` (`APPROVAL_THRESHOLD_EXCEEDED`, **HTTP 403**) is raised — the staff member must escalate to `tenant_admin`.

The 403 body includes structured `threshold_details`:
```json
{
  "error_code": "APPROVAL_THRESHOLD_EXCEEDED",
  "threshold_details": {
    "staff_limit_usd": 50,
    "staff_limit_ngn": 77500,
    "dollar_rate": 1550,
    "amount_ngn": 120000
  }
}
```

`GET /v1/refunds/{id}` includes a `threshold` object in the response (populated from the same tenant config) so the frontend can pre-render the approval limit meter without waiting for a 403:
```json
{
  "threshold": {
    "staff_limit_usd": 50,
    "staff_limit_ngn": 77500,
    "dollar_rate": 1550,
    "exceeds_staff_limit": true
  }
}
```
`threshold` is `null` if the config read fails.

Falls back silently if the config read fails (infra error), so the threshold is enforced best-effort. This does not bypass the role-level authority checks in BR-RF-003 (both checks apply independently).

### Invoice Adjustment (BR-RF-004)
`customer_choice` values (migration 009): `immediate_refund`, `credit_next_shipment`

On approval with `customer_choice = 'immediate_refund'`:
1. Update `billing.adjustments_ngn` (subtract refund amount)
2. Recalculate billing totals
3. If customer already overpaid → create new overpayment refund_request
4. Status transitions to `processed`

On `customer_choice = 'credit_next_shipment'`:
1. Status transitions to `applied_as_credit`
2. When next billing is generated (Task 11), it reads approved credits and applies them

## Schema Notes (Migration 009)

| Column | Change |
|---|---|
| `refund_request.status` | New values: `pending_review/accounts_reviewed/pending_approval/approved/rejected/processed/applied_as_credit` |
| `refund_request.customer_choice` | New values: `immediate_refund/credit_next_shipment` |
| `refund_request.approval_level` | New values: `manager/head_of_finance` (nullable) |
| `refund_request.refund_type` | New: `overpayment/cbm_correction/damage_or_loss` |
| `refund_request.amount_approved_ngn` | New: `DECIMAL(15,2)` — approved payout |
| `refund_request.damage_claim_id` | New: UUID FK → `damage_claim` |
| `refund_request.debt_check_passed` | New: `BOOLEAN` |
| `refund_request.debt_check_notes` | New: `TEXT` |

## Ground-truth gap found (2026-09-06): customer self-service refund requests never worked at all

`RefundRequest.tsx` — a complete, self-contained frontend page reachable
from every customer's billing page ("Request a Refund") — has never
actually worked for any customer. Two stacked failures:

1. **The route's own role check excluded CUSTOMER entirely**
   (`_CREATE_ROLES = (UserRole.NIGERIA_OFFICE_STAFF,)` in
   `services/refunds/handler.py`). Every submission 403'd with
   "Insufficient permissions for this operation," before any of the logic
   below ever ran.
2. **Behind that, `create_refund()` would have failed anyway.** It used
   `req.customer_id` unconditionally — but `RefundRequest.tsx` deliberately
   sends `customer_id: ''` with the comment *"Server derives from JWT for
   customer role"*, a derivation that was never actually implemented
   anywhere in this function.

Found live running the real customer-facing form end to end, not from
reading this file. Fixed at both layers: `CUSTOMER` added to
`_CREATE_ROLES`; a `CUSTOMER` caller's identity is now derived from
`ctx.user_id` via `get_customer_by_user_id()` (the same pattern
`services/claims/service.py::file_claim` uses), with an added check that
the billing record being refunded actually belongs to that customer —
without it, a customer could request a refund against any billing record
in the tenant by guessing or enumerating ids. Confirmed live: a real
`refund_request` row correctly attributed to the submitting customer, not
an empty or mismatched `customer_id`. Covered by
`tests/unit/test_refunds.py::TestCreateRefundCustomerFlow`.

## Ground-truth gap found (2026-09-06): claim-triggered refunds had no refund_type

`services/claims/repository.py::create_refund_request_for_claim()` — the only
path that creates a `refund_request` from a resolved damage claim — never set
`refund_type`, though migration 009's CHECK constraint added `damage_or_loss`
specifically for this case. Every such refund had `refund_type` `NULL`, and
the frontend's `refundTypeLabel()` had no fallback for an unmapped value —
`RefundDetail.tsx`'s page `<h1>` silently rendered blank. Found live running
the real customer-claim → staff-resolve → refund chain end to end, not from
inspecting this file directly — see `12_api_claims.md`'s matching entry for
the full account. Fixed at the source (the INSERT now sets
`'damage_or_loss'`) and defensively in the frontend label function.

## Customer view of a refund (2026-11-17)

`GET /v1/refunds/{id}` read by the customer it belongs to returns `reason` only when they raised the request themselves, `rejection_reason` always, and `null` for `approval_level`, `debt_check_passed`, `debt_check_notes` and `threshold`. Reason: a refund raised from a claim decision carries what staff typed when deciding, and the owner decided that a decision in the customer's favour does not show its reason (see `12_api_claims.md`). Staff reads are unchanged. Tests: `TestGetRefund` in `tests/unit/test_refunds.py`.

## Acceptance Criteria

- [x] All 3 refund types handled (`overpayment`, `cbm_correction`, `damage_or_loss`)
- [x] Accounts review with debt offset logic (`debt_check_passed`, `debt_check_notes`)
- [x] Approval authority enforced by role and amount (`manager` / `head_of_finance`)
- [x] Staff approval threshold enforced: `nigeria_office_staff` capped at `refund_threshold_usd.staff_limit × dollar_rate` NGN (BR-RF-005); raises `ApprovalThresholdExceededError` (HTTP 403, `APPROVAL_THRESHOLD_EXCEEDED`) with structured `threshold_details` on breach
- [x] `GET /v1/refunds/{id}` includes `threshold` object for frontend pre-computation of approval limit meter
- [x] Billing adjustments recalculate correctly
- [x] Credit-next-shipment tracked (`applied_as_credit` status)
- [x] Events: RefundApproved

## Atomic, race-safe approval (2026-11-14)

`approve` moves the refund out of `pending_approval` with a **guarded** update (`WHERE status = 'pending_approval'`) and, for
an immediate refund, reduces the invoice total, recomputes its status and opens any new overpayment refund **in the same
transaction** (`repo.approve_refund_and_adjust_billing`). Two simultaneous approvals therefore reduce the invoice once; the
loser gets `409` (`changed by another request`). `accounts-review` and `reject` carry the same guard (`expected_status`).
Before, the reduction was committed first and the status update second, so a double click or two approvers reduced the
invoice twice. **New `refund_type` values `missing_item` and `seized_item`** are now allowed by the database (migration 063);
they are what compensation for a seized or missing item creates, and the UI labels them "Missing item compensation" /
"Seized item compensation".

## A credit is spent only as far as it is needed (2026-11-17, audit BE-07)

A refund approved as `credit_next_shipment` (`applied_as_credit`) used to be subtracted whole from the customer's next invoice and marked `completed`, even when it was larger than the invoice (which then went negative). `completed` is not a status `refund_request` allows, so on a real database every invoice that used a credit failed and rolled back: the customer was not invoiced at all (found by `tests/db/test_invoice_credits.py`, 2026-11-17). A used-up credit now becomes `processed`. It is now taken oldest first and only up to what the invoice comes to: `credit_applied_ngn` (new response field, migration 066) is how much has been used, the refund stays `applied_as_credit` while any is left, and becomes `processed` when it is used up. The credit is worth `amount_approved_ngn`, not the requested amount. Staff see "Credit used: ₦X of ₦Y" on the refund page. Detail and tests: `11_api_billing.md`.

**Ground-truth gap found 2026-11-17 (OPS-03 work, not changed):** the customer's refund form (`frontend/src/pages/customer/RefundRequest.tsx`) offers "Bank account refund" but sends no `account_number` / `account_name`, so a customer-raised immediate refund reaches staff with no payout details. See frontend `07_domain_modules.md`.

## A credit comes back when the invoice that used it is cancelled (2026-11-19)

Each use of a credit is recorded in `billing_credit_application` (migration 070). Cancelling the invoice subtracts that use from `credit_applied_ngn`, and a credit that had been used up (`processed`) is `applied_as_credit` again, so the customer's next invoice can use it. Previously the credit stayed spent.

## A bank refund carries its bank account (2026-11-19)

**Ground-truth gap closed:** the customer form offered "Bank account refund" but collected no account, and `POST /v1/refunds` had no field for one, so accounts had nowhere to pay.

- `POST /v1/refunds` body gains `bank_name` (2–100), `account_number` (10 digits, NUBAN), `account_name` (2–255); whitespace is stripped. With `customer_choice: immediate_refund` all three are required; with any other choice they are refused (not stored for no purpose). Either violation → 422.
- `account_number` and `account_name` are stored encrypted (`shared.encryption.encrypt_field`); the audit entry masks all three (`***`). Never logged.
- Responses carry `bank_details: {bank_name, account_number, account_name} | null`. Staff get it whole; a customer gets `account_number` masked (`******6789`). Since 2026-12-07 a platform admin in a support session (acting as the Tenant Admin) gets `account_number` as `••••6789` and `account_name` as `••••`: masked in `repository._decrypt_refund_row` through `shared/support_session.mask` (impersonation audit IM-06, owner decision IMD-2).
- Refunds created from a claim decision still carry no account (`customer_choice` null); staff arrange those directly.
- Migration 071 widened `account_number`/`account_name` to TEXT: an encrypted value is ~260+ characters and the old VARCHAR(50)/(255) would have refused every write once encryption was on.
- Verified live on :3010: missing details, 9 digits and a credit with details → 422; valid → 201; staff read the account; audit masked.

## The detail read names its customer, invoice and claim (2026-11-20, audit FD-17)

`GET /v1/refunds/{id}` adds three fields beside the ids it already returned: `customer_name` (the customer's name), `invoice_number` (of `billing_id`) and `claim_reference` (of `damage_claim_id`, e.g. `DC-20261113-001`), each `null` when the link is absent. `repository.get_refund_request_by_id` joins `customer`, `billing` and `damage_claim`, every join scoped to the refund's own tenant. ~~The list (`GET /v1/refunds`) does not join them and omits the fields.~~ The list joins them too (`repository.list_refund_requests`), so list rows carry the same three fields (corrected 2026-12-08). Customers reading their own refund get them too (it is their own name and invoice). Ground-truth gap closed: the staff refund page printed the customer, invoice and claim as three UUIDs. Tests: `tests/db/test_refund_read.py` (3, real Postgres: names joined, absent links read as null, another tenant cannot read the row).

## The customer completes their refund (journey audit Phase 1c, 2026-12-08)

Journey audit CU-05 and CU-09, owner decision JD-3 (A). Branch `fix/journey-audit-phase1c`, migration 110.

**Ground-truth gap closed (CU-05).** A customer could never complete a refund. Recording an overpayment opens an `overpayment` refund on its own (`payment_release.record_payment`), and that refund already holds the whole overpaid amount. So the customer's own `POST /v1/refunds` for the same invoice always failed with `REFUND_EXCEEDS_OVERPAYMENT`. Nothing asked the customer for credit or a bank account. Staff approved with the default choice (`immediate_refund`) and no account to pay.

**CU-09.** A customer could not list their refunds (`GET /v1/refunds` was staff-only), and no message told them when a refund was approved, paid or refused.

### The flow

1. A refund opens on its own as `pending_review`: an overpayment, a CBM correction (`shared/billing_money`) or a claim's compensation (claims repository). `customer_choice_at` is `NULL`, so the refund **waits for the customer**: `awaiting_customer = status = 'pending_review' AND customer_choice_at IS NULL`.
2. The customer answers once with `PATCH /v1/refunds/{id}/customer-choice`:
   ```json
   {"customer_choice": "credit_next_shipment"}
   {"customer_choice": "immediate_refund", "bank_name": "Zenith Bank", "account_number": "0123456789", "account_name": "Ngozi Okonkwo"}
   ```
   Validation is shared with `POST` (`models._BankDetails._check_bank_details`). A bank refund needs all three fields, with `account_number` as 10 digits (NUBAN). A credit refuses them. Either breach → 422.
3. `repository.record_customer_choice` stores the choice, the bank name, `account_number` and `account_name` encrypted (`shared.encryption.encrypt_field`), and `customer_choice_at = NOW()`. One `UPDATE … WHERE status = 'pending_review' AND customer_choice_at IS NULL RETURNING *` does it, so two answers cannot both land.
4. Staff review, approve, pay out or reject as before.

A refund the customer files themselves (`POST`) is stamped `customer_choice_at` at creation, because they gave their choice when filing. So is one staff file with an explicit `customer_choice` (and, for a bank refund, the account the customer gave them). Otherwise a later customer answer could replace an account staff entered. A staff `POST` with no choice waits for the customer like an automatic one.

### Who may answer, and when

| Case | Result |
|---|---|
| Staff caller | 403 (route allows `customer` only) |
| Another customer's refund, or none | 404 `RESOURCE_NOT_FOUND` |
| Already answered, already reviewed, or no longer `pending_review` | 409 `ILLEGAL_TRANSITION` |
| Lost the race to a concurrent answer or a staff review | 409 `ILLEGAL_TRANSITION` |

**One answer only.** Changing the account afterwards goes through staff via `PATCH /v1/refunds/{id}/bank-details` (mandatory `reason`, masked `UPDATE_BANK_DETAILS` audit entry, allowed pre-`processed` on non-credit refunds; see `docs/runbook.md`). Rejecting an `approved` overpayment or CBM-correction refund before disbursement also atomically restores `billing.amount_paid_ngn` (`restore_overpayment_refund`), so customer funds are never stranded. This defends against payout fraud: someone with brief access to a customer's session cannot redirect a payout that was already arranged. For the same reason both `customer-choice` and `bank-details` send the customer a confirmation naming the bank and the last four digits (`refund_bank_details_received`), so they can tell us at once if they did not authorize it.

Audit action `CUSTOMER_CHOICE` on `refund_request`, with `bank_name`, `account_number` and `account_name` masked (`***`). Nigeria office staff get a bell notice (`refund_choice_received`). Neither carries any bank detail.

### The customer's list

`GET /v1/refunds` now admits a customer. Their `customer_id` is forced from the token: any `customer_id` they pass is ignored, and a customer login with no customer record gets an empty list. A new filter, `billing_id`, returns one invoice's refunds (staff may use it too). Each row goes through the same customer view as the detail read: no `approval_level`, debt check or threshold, `reason` only when they wrote it, and no bank details on list rows (never decrypted in bulk).

Every refund row (list, detail, and the result of each action) now carries `customer_choice_at` (ISO timestamp or `null`) and `awaiting_customer` (bool).

### Messages to the customer

Each status change (and automatic refund creation awaiting choice) sends one SMS (or WhatsApp once its template is approved, see `whatsapp_templates.md`) or email in the customer's language, through `shared/customer_notifications.notify_customer`, plus a localized bell entry when the customer has a login. All six events are operational (`shared/notification_consent.py`):

| Event | When | Fields |
|---|---|---|
| `refund_awaiting_choice` | an automatic refund opens awaiting the customer's choice | `amount_ngn` |
| `refund_bank_details_received` | the customer chose a bank refund or staff updated bank details | `amount_ngn`, `bank_name`, `account_ending` (last 4) |
| `refund_approved` | approved as a bank refund | `amount_ngn` |
| `refund_credited` | approved as credit (`applied_as_credit`) | `amount_ngn` |
| `refund_paid` | `processed` | `amount_ngn`, `payout_reference` |
| `refund_rejected` | rejected by staff, or by the debt check at review | `amount_ngn`, `reason` |

A failure to notify never fails the refund action (`notify_customer` logs a warning and returns).

### Debt check

`repository.get_unpaid_billing_totals_for_customer` now returns `shared.credit_exposure.customer_credit_exposure(...)["unpaid_billing_ngn"]`, so the review's debt check counts each debt once. Before, a carried-over invoice was counted both as an unpaid invoice and as its carryover (journey audit NS-03, left for this phase by 1b).

### Not changed

Staff can still review or settle a refund that waits for the customer. The staff page says it is waiting, and settling uses the method staff pick. The customer `POST` stays for a refund no automatic path opens; the customer UI no longer offers it.

### Acceptance criteria

- [x] A customer chooses credit or bank, with bank details, once, on a refund opened for them (CU-05 / JD-3)
- [x] Bank details encrypted at rest and masked in the audit log and the customer view
- [x] A customer lists every refund opened for them, automatic and compensation ones included (CU-09)
- [x] One message per status change (approved, credited, paid with the payout reference, rejected with the reason) in the customer's language, plus a confirmation of bank details
- [x] The debt check counts each debt once
- [x] Tests: `tests/unit/test_refund_customer_choice.py` (29), `tests/db/test_refund_customer_choice.py` (4, real Postgres)

## Implementation Notes — Tier 2 Finance Roles & Maker-Checker SoD (2026-12-12)

- **Clean cutover:** All staff refund endpoints (`GET/POST /v1/refunds`, `review`, `approve`, `reject`, `process`, `bank-details`) are restricted to Finance (`accounting_staff`, `finance_manager`) and `tenant_admin`. `nigeria_office_staff` receives 403 on all refund routes.
- **Bank details lock & re-approval reset (G2):** Once a refund reaches `approved`, `accounting_staff` cannot edit bank details (`409 ILLEGAL_TRANSITION`). `finance_manager` and `tenant_admin` may update bank details on an `approved` refund, which atomically resets the refund to `pending_approval`, clears `approved_by`/`approved_at`, restores overpayment balance if needed, and logs an audit snapshot with masked account fields.
- **Maker-checker SoD & reject threshold (G5):**
  - Migration 115 adds `refund_request.reviewed_by`; `PATCH /v1/refunds/{id}/review` persists `reviewed_by = ctx.user_id`.
  - Non-admin approvers (`finance_manager` or `accounting_staff`) cannot approve a refund they reviewed (`reviewed_by == ctx.user_id` → `422 SELF_APPROVAL_FORBIDDEN`) or process a refund they approved (`approved_by == ctx.user_id` → `422 SELF_APPROVAL_FORBIDDEN`). `tenant_admin` retains override authority for small-team tenants.
  - `PATCH /v1/refunds/{id}/reject` enforces the `head_of_finance` / threshold check in **all** rejectable states (closing the prior gap where `accounting_staff` could reject a high-value refund before it reached `pending_approval`).

## Bulk Bank Transfer Payout Export (Finance Phase 2, 2026-12-12)

- **`GET /v1/refunds/payout-batch/export?format=csv|xlsx`** (default `csv`): Restricted to Finance (`accounting_staff`, `finance_manager`) and `tenant_admin` (routed to `excel` Lambda). Exports all `status='approved'` bank-transfer refunds (`customer_choice <> 'credit_next_shipment'`, `bank_name IS NOT NULL`) with decrypted `account_number` and `account_name`, formula-safe serialization, S3 presigned URL, and PII-free audit metadata (`row_count` only).
