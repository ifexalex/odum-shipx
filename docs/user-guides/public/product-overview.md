# Welcome to ShipX

ShipX is a multi-tenant logistics management platform built specifically for **China → Nigeria freight forwarding and groupage operations**. It connects your China warehouse, Nigeria clearing office, local pickup warehouse, Finance team, and importing customers in one shared system.

---

## End-to-End Cargo Lifecycle

Every shipment flows through six connected stages with a complete audit trail:

1. **Origin Intake (China Office)**
   - Create containers with vessel, voyage, and capacity tracking.
   - Record customer packing lists manually or import bulk Excel / manifest spreadsheets.
   - Generate bilingual (English & Chinese) Packing List and Loading Receipt PDFs.
2. **Transit & Arrival (China → Nigeria)**
   - Track container milestones from loading and departure through Lagos port arrival, customs clearance, and warehouse arrival.
   - Customers follow progress in real time via a public tracking link or their branded portal.
3. **Verification & Offloading (Nigeria Office)**
   - Verify container manifests on arrival, attach photo or document evidence, and print **Summary** or **Offload** PDFs (grouping all items alphabetically by customer for warehouse offloading teams).
4. **Invoicing & Payment Collection (Finance Team)**
   - Generate customer invoices using your live USD/NGN exchange rate and CBM tariffs (with automatic minimum-CBM floors and itemized miscellaneous or storage charges).
   - Collect payments via **Paystack card checkout**, **Dedicated Virtual Accounts (DVA)**, or **bank transfer proof verification**, with automatic receipt PDFs.
5. **Release & Warehouse Handover (Nigeria Office & Warehouse)**
   - Issue secure 6-digit / QR-coded release notes once invoices are settled (or on approved credit).
   - Warehouse attendants verify customer or delegate ID at pickup and record handover.
6. **Financial Control & Reporting (Finance Team & Admin)**
   - Reconcile bank transfers and unapplied DVA receipts, process maker-checker refunds and payment reversals, track multi-currency container costs and Container P&L, close monthly accounting periods, compute Nigeria VAT (7.5%) and WHT summaries, and export 1-click ERP journals for **QuickBooks, Xero, Sage, and Tally**.

---

## Roles & Responsibilities

ShipX enforces strict **role-based access control** and **segregation of duties** so every team member sees only what they need:

| Role | Primary Responsibility |
|---|---|
| **Tenant Admin** | Company setup, branding, FX & CBM tariffs, Paystack/payout setup, staff accounts & roles, policies, final approvals, over-limit credit overrides, period unlocks, and subscription management. |
| **China Office Staff** | Containers, packing lists, Excel/manifest imports, origin tracking updates, CBM dispute investigation, and missing-item loading checks. |
| **Nigeria Office Staff** | Destination container tracking, manifest verification & offload PDFs, release notes, credit-release requests, physical claim inspections, and customer announcements (read-only invoice status; no financial writes). |
| **Warehouse Attendant** | Pickup queue, QR/pickup-code verification, customer/delegate ID capture, and physical cargo handover. |
| **Accounting Staff** | Daily billing, payment confirmation, transfer claim & unapplied DVA reconciliation, refund preparation, bulk payout batch exports, draft container expenses, and Credit/Debit Notes. |
| **Finance Manager** | Everything Accounting Staff does plus Finance Approvals Inbox, higher-value waivers & refunds, maker-checker approval of payment reversals and container expenses, and monthly period close. |
| **Customer (Importer)** | Branded self-service portal to track shipments by container, view & pay invoices, download receipts/release notes, dispute CBM measurements, file damage claims, and choose refund methods. |

---

## Security & Compliance Highlights

- **Strict Tenant Isolation:** Every logistics company operates in an isolated workspace. Customer records, invoices, files, and bank details are strictly scoped to your company.
- **Encryption of Sensitive Data:** Customer pickup IDs and refund beneficiary bank account details are encrypted at rest and masked in audit logs.
- **Maker-Checker Controls:** Financial approvals (refunds, payment reversals, container vendor expenses, and credit releases) enforce dual-control checks to prevent self-approval.
- **Step-Up Verification:** High-risk changes—such as updating your company's payout bank account or Paystack credentials—require fresh password re-authentication.
- **Audit Trail & Data Portability:** Every status change and financial action is recorded in an append-only Activity Log. Admins can export company data or fulfil customer GDPR erasure requests cleanly.

---

## Getting Started Checklist (New Companies)

1. **Request Onboarding:** Submit your company details via the **Get started** page. Once approved, activate your Tenant Admin account from your invitation email.
2. **Brand Your Portal:** Upload your company logo, set your primary brand colour, and configure your portal subdomain in **Settings → Company**.
3. **Configure Rates & Warehouses:** Set your USD/NGN exchange rate, CBM tariff, charge types, and Nigeria pickup warehouse locations in **Settings**.
4. **Connect Payments:** Configure your Paystack keys and settlement bank account in **Settings → Payment gateway** to enable online card checkout and Dedicated Virtual Accounts.
5. **Invite Your Team:** Create accounts for China staff, Nigeria staff, Warehouse attendants, Accounting staff, and Finance Managers in **Staff**. Each role receives a tailored in-app handbook inside **Help & user guide**.
