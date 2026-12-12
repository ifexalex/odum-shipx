# Tenant Admin Handbook

As a **Tenant Admin**, you own your company's configuration, team access, financial governance limits, and subscription. You also have visibility into every operational and financial handbook so you can train and audit your team.

---

## 1. Initial Company Setup

Open **Settings** from the sidebar to configure your workspace before going live:

- **Company & Branding (`Settings → Company`):** Set your company display name, support phone/email, office address, primary brand colour, and company logo. Your branding automatically appears on customer portals, invoices, receipts, packing lists, manifests, release notes, and Credit/Debit Notes.
- **Dollar Rate (`Settings → Dollar rate`):** Configure your USD → NGN exchange rate (either live market feed with flat/percentage markup or a manual rate). Every change is recorded in the rate history log.
- **CBM Tariff (`Settings → CBM rate`):** Set flat or tiered CBM rates (by carton, bag, or bale) and your minimum billable CBM floor.
- **Charge Types (`Settings → Charge types`):** Define reusable miscellaneous charges (e.g., forklift handling, documentation fee, palletizing) with default NGN amounts.
- **Warehouses & Container Capacities (`Settings → Warehouses`, `Settings → Capacities`):** Register your Lagos/Nigeria pickup warehouses and standard 20ft/40ft container CBM capacities.
- **Payment Gateway & Payout Account (`Settings → Payment gateway`):**
  - Connect your Paystack keys to enable customer card payments and Dedicated Virtual Accounts (DVAs).
  - Configure your settlement payout bank account.
  - **Step-up verification:** Saving Paystack keys or changing payout bank details requires re-entering your password to confirm your identity.

---

## 2. Policies & Governance Controls

Under **Settings → Policies**, set the rules that govern staff authority and customer deadlines:

- **Storage Fees:** Enable or disable automated daily storage charges, set the free grace period (days after arrival/notice), and set the daily fee per carton.
- **Approval Thresholds:** Set the USD threshold (`staff_approval_limit_usd`) up to which Accounting Staff may approve waivers, CBM adjustments, or refunds. Amounts above this limit automatically escalate to a Finance Manager or Tenant Admin.
- **Credit Defaults:** Set default customer credit limits and payment terms (days) for credit-release requests.
- **Claim Window:** Set how many days after pickup a customer can file a damage claim.
- **Release Note Validity:** Set how many days an issued release note remains valid before expiring.
- **CBM Dispute Window:** Set how many days after payment an invoice remains eligible for a post-payment CBM dispute.

> **Tip:** Policy changes can be scheduled to take effect on a future date so active containers are not disrupted mid-clearance.

---

## 3. Managing Staff & Multi-Role Access

Open **Staff** from the sidebar to invite, update, or deactivate team members:

- **Assigning Roles:** Every staff member can hold one or more roles (for example, `nigeria_office_staff` + `warehouse_attendant` in smaller offices) with one role chosen as their primary landing view.
- **Finance Separation:** Assign financial personnel to **Accounting Staff** (daily execution) or **Finance Manager** (approvals, reversals, period close). Keep **Nigeria Office Staff** focused on destination operations and customer service—ShipX automatically blocks financial writes for Nigeria Office Staff.
- **Small-Team Flexibility:** When a Tenant Admin acts directly (e.g., approving a refund, reversal, or container expense), ShipX permits small-team single-admin execution while recording full audit entries.
- **Account Security:** From any staff member's profile, you can resend activation invites, trigger password resets, inspect active sessions, force sign-out, or deactivate access immediately.

---

## 4. Approvals Inbox & Admin-Only Overrides

Open **Approvals** from the sidebar to review items escalated to leadership:

- **Over-Limit Credit Releases:** If a customer's outstanding balance exceeds their configured credit limit, only a **Tenant Admin** can approve the credit release override (Finance Managers see it locked as *Admin only*).
- **Customer Announcements:** Review and approve or reject broadcast announcements drafted by Nigeria Office Staff before they go live.
- **Accounting Period Unlock:** Finance Managers and Admins can close a reconciled month in **Period close** (`/finance/close`), but **only a Tenant Admin** can reopen a closed period—and every unlock requires a written audit reason.
- **High-Value Refunds & Carryover Exemptions:** Approve refunds above staff caps and review carryover debt exemptions.

---

## 5. Customers, GDPR & Data Portability

- **Customer Directory (`Customers`):** Create customer profiles, update individual credit limits, send portal invitations, or merge duplicate customer records.
- **GDPR & Erasure:** Anonymise customer PII upon verified erasure requests once all active shipments, open invoices, and pending refunds are settled.
- **Company Data Export (`Settings → Data export`):** Generate a full, encrypted-safe export archive of your tenant data at any time.
- **Notification Log & Templates (`Notification log`, `Settings → Notification templates`):** Inspect SMS, WhatsApp, and email delivery statuses, retry failed deliveries, and customize message copy.
- **Activity Log (`Activity log`):** Filter every action across operations, money, and admin settings by date, category, or user.

---

## 6. Plan & Subscription Billing

Open **Plan & billing** from the sidebar to monitor your monthly container volume, active staff seats, message usage, and subscription invoices. You can pay ShipX invoices directly in Naira, purchase extra message credit packs or container/seat add-ons, switch billing cycles (monthly, quarterly, annual), or request a plan upgrade.
