# Finance Team Handbook

This handbook covers both tiers of the ShipX Finance Team: **Accounting Staff** (`accounting_staff`) and **Finance Manager** (`finance_manager`). Both roles operate under **Tenant Admin** governance with built-in **maker-checker Segregation of Duties (SoD)**.

---

## 1. Authority Split: Accounting Staff vs. Finance Manager

| Capability | Accounting Staff | Finance Manager | Tenant Admin |
|---|---|---|---|
| Finance Workbench, Billing, Receivables, Daily Cashbook | Yes | Yes | Yes |
| Confirm payments & verify customer transfer claims | Yes | Yes | Yes |
| Allocate or refund unapplied DVA receipts | Yes | Yes | Yes |
| Dismiss unapplied DVA receipts | No | **Yes** | **Yes** |
| Request payment reversal | Yes | Yes | Yes |
| Approve / reject payment reversal | No | **Yes** *(not own)* | **Yes** |
| Storage waivers & CBM dispute repricing | Up to `staff_approval_limit_usd` | **Yes** *(no cap)* | **Yes** |
| Refunds: review & disburse payout batch | Yes | Yes *(not own approval)* | Yes |
| Refunds: approve / reject above staff cap | No | **Yes** *(not own review)* | **Yes** |
| Credit release requests (within customer limit) | View only | **Yes** *(not own)* | **Yes** |
| Credit release requests (exceeds credit limit) | View only | No *(locked)* | **Yes (Admin only)** |
| Container costs: create draft & mark paid | Yes | Yes *(approver ≠ payer)* | Yes |
| Container costs: approve vendor expense | No | **Yes** *(creator ≠ approver)* | **Yes** |
| Accounting period close (lock month) | View only | **Yes** | **Yes** |
| Accounting period reopen (unlock month) | No | No | **Yes (Admin only)** |
| Issue Credit/Debit Notes, VAT/WHT & ERP Export Pack | Yes | Yes | Yes |
| Change FX/CBM tariffs, Paystack keys, or policies | Read-only | Read-only | **Yes (Admin only)** |

---

## 2. Finance Workbench (`/finance`)

When you sign in, ShipX opens the **Finance workbench** (`/finance`):

- **Reconciliation Health Bar:** Shows live counts of pending transfer claims, open unapplied DVA receipts, and pending payment reversals. Click straight into **Reconciliation** when any queue is non-zero.
- **Billing KPIs & Unbilled Queue:** Monitor total billed, collected, outstanding balances, and approved packing lists still awaiting invoicing.
- **Recent Payments Feed & Daily Cashbook:** Review incoming receipts and export the **Daily Cashbook** (Excel/CSV) at any time.

---

## 3. Billing, Waivers & CBM Dispute Repricing

- **Billing (`/billing`):** Generate invoices from approved packing lists, add miscellaneous charges, apply customer carryovers, download Invoice PDFs, or export filtered billing lists.
- **Storage Fee Waivers:** Accounting Staff can waive storage fees up to your company's `staff_approval_limit_usd`. Higher waivers require a Finance Manager or Tenant Admin.
- **CBM Disputes (`/billing/disputes`):** Only Finance/Admin can execute a **`resolved_adjusted`** decision that re-prices an invoice and opens an overpayment refund if already paid. Non-admin staff cannot self-approve a dispute they submitted.
- **Receivables (`/admin/receivables`):** Track aging balances (0–30, 31–60, 61–90, 90+ days) and export the aging schedule.

---

## 4. Reconciliation & Payment Reversals (`/finance/reconciliation`)

The Reconciliation workspace has three queues:

1. **Transfer Claims:** Review customer bank transfer proofs across all invoices in one queue. Open the receipt image, confirm the credit on your bank statement, then **Confirm** (posts payment & updates invoice automatically) or **Reject** with a reason.
2. **Unapplied DVA Receipts:** Bank transfers arriving on a customer's Dedicated Virtual Account that could not auto-match an invoice land here. For each receipt:
   - **Allocate:** Assign the funds atomically to an open invoice belonging to the same customer.
   - **Refund:** Open a refund workflow so the customer can claim the money back or apply it as credit.
   - **Dismiss (Finance Manager / Admin only):** Close a verified duplicate or non-ledger alert with a written reason.
3. **Payment Reversals:** ShipX uses immutable double-entry ledger rows—payments are never hard-deleted.
   - Any Finance user can request a reversal from an invoice's **Payments** table (**Request reversal**).
   - A **different** Finance Manager (or Tenant Admin) reviews and approves it in the **Payment reversals** tab. Approval atomically posts a negative reversing entry and recalculates the invoice balance and status.

---

## 5. Refunds, Payout Batches & Credit Requests

### Refunds (`/refunds`)
- Follow the two-step control flow: **Review → Approve → Disburse**.
- **Maker-Checker SoD:** A non-admin Finance Manager cannot approve a refund they reviewed, nor mark a refund disbursed that they approved.
- **Bank Details Lock:** Once a refund is approved, beneficiary bank details lock. Changing bank details requires Finance Manager or Admin authority and automatically resets approval to prevent payout diversion.
- **Bulk Bank Transfer Payout Batch:** Filter **Refunds** to **Approved** and click **Export** to download a formula-safe CSV/XLSX payout file with decrypted beneficiary account numbers ready for your Nigerian corporate banking portal.

### Credit Requests (`/finance/credit-requests`)
- Finance Managers approve or reject within-limit credit-release requests submitted by Nigeria Office Staff (non-admin staff cannot self-approve).
- Requests flagged **Exceeds limit (admin only)** are locked for Finance Managers and require a **Tenant Admin** override.

---

## 6. Container Costing (Vendor AP) & Container P&L

### Per-Container Expenses (`Containers → [Container] → Costs & P&L`)
- Record multi-currency vendor costs (`USD`, `NGN`, or `RMB`) across categories (`ocean_freight`, `china_handling`, `customs_duty`, `clearing_agent`, `port_charges`, `haulage`, `demurrage`, `other`) with FX conversion to NGN and receipt attachment upload.
- **Statutory Pass-Through Customs Duty:** Toggle **Pass-through customs duty** on statutory customs disbursements so they are tracked separately and **excluded from your 7.5% Nigeria VAT revenue base**.
- **Withholding Tax (WHT):** Enter the applicable WHT rate (%) on vendor services so WHT payable is calculated automatically.
- **Maker-Checker AP Lifecycle (`Draft → Approved → Paid`):** Accounting Staff records the draft cost; a Finance Manager (different user) approves it; Accounting Staff records the payment reference once disbursed.

### Portfolio Container P&L (`/finance/pnl`)
- Compare billed revenue, collected cash, refunds deducted, net revenue, vendor costs, pass-through duties, and **Gross Margin (₦ and %)** across containers for any date range, with 1-click Excel/CSV export.

---

## 7. Period Close, Credit/Debit Notes, Nigeria VAT/WHT & ERP Export (`/finance/close`)

- **Accounting Period Close:** At month-end, Finance Managers (or Admin) click **Close YYYY-MM**. Once closed, ShipX blocks new payments, reversals, refund approvals/disbursements, container costs, and Credit/Debit Notes posted to that month (`ACCOUNTING_PERIOD_CLOSED`). **Only a Tenant Admin** can reopen a closed month, with a mandatory audit reason.
- **Credit & Debit Notes:** Issue sequential Credit Notes (`{SLUG}-CN-YYYYMM-0001`) or Debit Notes (`{SLUG}-DN-YYYYMM-0001`) against any tenant invoice and download branded **PDF** documents for customers or auditors.
- **Nigeria VAT (7.5%) & WHT Summary:** Automatically summarizes monthly gross service revenue, Credit/Debit Note adjustments, statutory pass-through customs duties excluded from VAT, taxable revenue base, **7.5% Output VAT**, and **WHT payable**.
- **1-Click ERP Export Pack:** Select your accounting software—**QuickBooks Online**, **Xero**, **Sage Accounting**, **TallyPrime**, or **Generic Double-Entry CSV**—and download balanced journal entries covering sales invoices, customer receipts/reversals, Credit/Debit Notes, and approved/paid container AP bills (including WHT payable lines).

---

## 8. Rates & Policies Reference (`/finance/rates`)

Use **Rates and policies** to inspect your company's active USD/NGN exchange rate, CBM tariffs, charge types, storage fee rules, and approval caps at any time. Contact your **Tenant Admin** whenever a tariff or policy needs updating.
