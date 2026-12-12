# Task 05b — Database DDL: Claims, Refunds, Storage Fees, Release, Audit Tables

## Objective

Create the Alembic migration for remaining tables: CBM disputes, damage claims, claim evidence/resolution, missing items, seized items, release notes, pickup records, refund requests, storage fee logs, carryover ledger, charge types, and audit tables.

## Depends On

- Task 05a (core tables exist for foreign key references)

## Deliverables

### File: `migrations/versions/003_extended_operational_tables.py`

Create these tables (all DDL is copied verbatim from the backend engineering specification §1.2):

1. **`cbm_dispute`** — CBM dispute tracking with 7 status states
2. **`damage_claim`** — Damage claim with 6 status states, cartons_affected as TEXT[]
3. **`claim_evidence`** — Photos/docs linked to damage claims, S3 file_key
4. **`claim_resolution`** — Resolution records (refund/discount/no_action) with approval levels
5. **`missing_item`** — Missing item log linked to manifest, 5 status states
6. **`seized_item`** — Seized item log with recovery_status, 4 states
7. **`release_note`** — Release notes with reference_number, carton_tags TEXT[], partial release support
8. **`pickup_record`** — Warehouse pickup records with delegate details
9. **`refund_request`** — Full refund workflow with 7 status states, debt_check fields, customer_choice
10. **`storage_fee_log`** — Daily storage fee accrual records
11. **`carryover_ledger`** — Outstanding balance carryover tracking between shipments
12. **`charge_type`** — Tenant-configurable miscellaneous charge types

### File: `migrations/versions/004_audit_tables.py`

1. **`audit_log`** — Tenant-scoped operation audit trail
   - entity_type, entity_id, action (CREATE/UPDATE/DELETE/STATUS_CHANGE)
   - actor_id, actor_role, before_state JSONB, after_state JSONB, ip_address INET
   - Indexes: (tenant_id, entity_type, entity_id), (tenant_id, actor_id), (tenant_id, created_at)

2. **`platform_audit_log`** — Cross-tenant admin actions (NOT tenant-scoped). Append-only for the app role since **migration 075** (`DELETE` revoked; 074 revoked `UPDATE`); the only permitted change is anonymisation through `anonymise_platform_audit_for_tenant(uuid)` (see `05c`). **Migration 037** drops the `actor_id → tenant_user(id)` FK: platform admins are Cognito-only identities with no `tenant_user` row (same rationale as migration 014's `tenant_config.updated_by` drop), and the FK silently blocked every platform audit insert.
   **Migration 076 (2026-11-28, platform audit Phase 1)** adds `before_state JSONB`, `after_state JSONB` (what changed, secrets masked by the caller) and `request_id TEXT` (from the bound log context).
   - action, actor_id, target_tenant_id, details JSONB, ip_address INET
   - Indexes: (actor_id), (target_tenant_id), (created_at)

3. **`platform_user`** (migration 076) — The platform admin directory. `id UUID PK`, `subject TEXT UNIQUE` (the IdP `sub`/`oid`; NULL until a seeded invite's first sign-in), `email TEXT NOT NULL` (unique on `lower(email)`), `name`, `role` (`owner|admin|support|finance`), `status` (`invited|active|disabled`; `active` requires a subject), `invited_by → platform_user(id)`, `last_seen_at` (written at most every 5 minutes), `disabled_at`, `created_at`, `updated_at`. Platform-only RLS; the app role has no `DELETE` (admins are disabled, never removed).
   **Migration 077 (platform audit Phase 1b)** adds `previous_subjects TEXT[] NOT NULL DEFAULT '{}'` (GIN index): the subjects an admin had before moving to the platform Cognito pool. The audit log matches `actor_id` against `subject` or any of them; sign-in matches `subject` only.

4. **`platform_approval`** (migration 076) — Two-person requests for dangerous platform actions (decision D4). `action` (`offboard_tenant|gateway_secret_change|maintenance_on|plan_price_change|data_cleanup_rerun|admin_transfer`), `target_tenant_id → tenant(id) ON DELETE SET NULL`, `target_label`, `payload JSONB` (secrets masked; includes a `summary`), `secret_payload TEXT` (Fernet-encrypted via `shared/encryption.py`), `payload_hash` (SHA-256 of the canonical payload, checked before running), `reason`, `status` (`pending|scheduled|approved|executed|failed|rejected|cancelled|expired`), `requested_by` / `decided_by → platform_user(id)` with `CHECK (decided_by IS NULL OR decided_by <> requested_by)`, `requested_at`, `decided_at`, `decision_note`, `expires_at` (24 h), `execute_after` (required when `scheduled`), `executed_at`, `error`. Unique partial index: one open (`pending`/`scheduled`) request per `(action, target_label)`. Platform-only RLS; no `DELETE` for the app role. The 90-day cleanup anonymises a deleted tenant's rows. Executors exist for `offboard_tenant`, `gateway_secret_change`, `maintenance_on` and, since Phase 2c (2026-11-29), `admin_transfer` (payload `{tenant_id, to_user_id, from_user_id, deactivate_previous, reason}`, `target_label` the tenant id, so one open transfer per tenant).

5. **`tenant_metrics_daily`** (migration 078, platform audit Phase 1c) — One row per tenant per UTC day, counts only: `customers_total`, `customers_new`, `containers_created`, `containers_processed`, `api_calls`, `storage_bytes`, `{sms,whatsapp,email}_{sent,failed}`, `staff_seats`, `last_activity_at`, `computed_at`; PK `(tenant_id, metric_date)`, FK `tenant ON DELETE CASCADE`. Definitions in `services/scheduled/tenant_metrics.py`. RLS `tenant_or_platform`.

6. **`job_run`** (migration 078) — One row per scheduled-job run: `job`, `started_at`, `finished_at`, `status` (`running|succeeded|failed`), `trigger` (`schedule|manual`), `items_processed`, `failures`, `result JSONB` (the handler's counts), `error_summary` (the exception class only), `request_id`. Index `(job, started_at DESC)`. Platform-only RLS; pruned after 180 days. **Migration 085 (platform audit Phase 3a)** adds status `queued` (a console re-run waiting to start; `started_at` is when it was asked for until the run claims the row), `requested_by UUID` (FK `platform_user`, `ON DELETE SET NULL`) and the partial index `idx_job_run_open (job) WHERE status IN ('queued','running')`.

7. **`tenant_health`** (migration 083, platform audit Phase 2a) — One row per tenant: `score` (0–100), `band` (`healthy|watch|at_risk`), `factors JSONB` (each `{key, label, impact, detail}`), `computed_at`. PK and FK `tenant_id` (`ON DELETE CASCADE`); index `(band, score)`. RLS `tenant_or_platform`. Recomputed hourly; definitions in `shared/tenant_health.py`.

8. **`tenant_suspension`** (migration 084, platform audit Phase 2b) — One row per suspension: `category` (`non_payment|abuse|security|tenant_request|other`), `reason` (1–2000, internal), `status` (`scheduled|active|ended|cancelled`), `effective_at`, `notify_tenant`, `requested_by` / `ended_by` (FK `platform_user`), `requested_at`, `started_at`, `ended_at`, `end_reason` (`lifted|cancelled|offboarded|tenant_not_active`). Checks: an `active` row has `started_at`; an `ended` or `cancelled` row has `ended_at`. Unique partial index `uq_tenant_suspension_open (tenant_id) WHERE status IN ('scheduled','active')`; `idx_tenant_suspension_due (effective_at) WHERE status = 'scheduled'`; `(tenant_id, requested_at DESC)`. Cascades with the tenant. Written by `services/tenant_management/suspensions.py`.

9. **`tenant_note`** (migration 084) — Internal notes on a tenant: `body` (1–5000), `pinned`, `author_id` (FK `platform_user`), `created_at`, `updated_at`. Index `(tenant_id, pinned DESC, created_at DESC)`. Cascades with the tenant.

10. **`tenant_contact`** (migration 084) — The platform's contacts at a tenant: `name` (1–200), `role` (`owner|billing|technical|operations|other`), `email` (≤ 320), `phone` (≤ 40), `is_primary`, `notes` (≤ 1000), `created_by` (FK `platform_user`), timestamps. Check `email IS NOT NULL OR phone IS NOT NULL`; unique partial index `uq_tenant_contact_primary (tenant_id) WHERE is_primary`. Cascades with the tenant. Not part of the tenant's data export (the platform's record about the tenant; `shared/tenant_data.NOT_TENANT_DATA`).

11. **`notification_delivery_daily`** (migration 085, platform audit Phase 3a) — Notification counts per tenant, UTC day, `channel` (`sms|email|whatsapp`), `provider` (`''` when none), `status` (as `notification_log`) and `reason` (`''` except for `failed`/`suppressed`; the provider's words with phone numbers and emails replaced, ≤ 160): `count INTEGER ≥ 0`, `computed_at`. PK `(tenant_id, metric_date, channel, provider, status, reason)`; index `(metric_date)`. Filled hourly by `services/scheduled/delivery_metrics.py` from `notification_log`, read in each tenant's own scope; a refresh replaces the tenant-day. Cascades with the tenant. Read by the platform Delivery view (`GET /v1/platform/ops/notifications`) instead of `notification_log`, whose rows hold message bodies and names.

12. **`maintenance_window`** (migration 086, platform audit Phase 3b) — `starts_at`, `ends_at` (check `ends_at > starts_at`), `mode` (`full|read_only`, default `read_only`), `message` (1–500), `status` (`scheduled|cancelled`), `notice_hours` (0–168, default 24), `notice_sent_at`, `created_by` / `ended_by` (FK `platform_user`), `created_at`, `ended_early_at`, `cancelled_at`. Exclusion constraint `maintenance_window_no_overlap`: no two `scheduled` rows' `tstzrange(starts_at, ends_at)` overlap. Index `(ends_at) WHERE status = 'scheduled'`. In force while `starts_at <= now < ends_at` (`shared/maintenance.py`); ending early sets `ends_at` to now.

13. **`platform_announcement`** (migration 086) — `title` (1–120), `body` (1–2000), `severity` (`info|warning|critical`), `audience` (`all|plans|tenants`) with `plans TEXT[]` / `tenant_ids UUID[]` (a check requires the list the audience names), `send_email`, `starts_at` (default now), `expires_at` (after `starts_at`), `status` (`published|withdrawn`), `maintenance_window_id` (FK, set for a window's notice), `emailed_at`, `emailed_count`, `created_by`, `created_at`, `withdrawn_at`. Index `(starts_at DESC) WHERE status = 'published'`.

14. **`platform_announcement_read`** (migration 086) — `(announcement_id, user_id)` PK, `tenant_id`, `read_at`; cascades with the announcement, the tenant and the user. Not tenant data (`shared/tenant_data.NOT_TENANT_DATA`).

**Migration 086** also adds `maintenance_window` to `platform_approval.action`'s allowed values.

**Migration 087 (platform audit Phase 3c)** adds to `impersonation_session`: `reason` (1–500; required by the API for new sessions, NULL on older rows), `ticket_ref` (≤ 100), `platform_user_id` and `ended_by` (FK `platform_user`, `ON DELETE SET NULL`), and the partial index `idx_impersonation_session_live (started_at DESC) WHERE ended_at IS NULL`.

15. **`plan_version`** (migration 088, platform audit Phase 4a) — `tier` (`starter|business|enterprise`), `version` (≥ 1; unique per tier), `name` (1–80), `description` (≤ 500), `price_minor BIGINT` (≥ 0), `currency CHAR(3)` (default USD, D10), `billing_cycle` (`monthly|annual`), `limits JSONB`, `features TEXT[]`, `status` (`active|retired`; unique partial index `uq_plan_version_active (tier) WHERE status = 'active'`), `created_by` (FK `platform_user`), `created_at`, `retired_at`. Seeded with version 1 of each tier at 99 / 299 / 799 USD a month, limits = static defaults ⊕ the old `plan_limits` setting. Migration 096 adds `price_ngn_minor BIGINT` (≥ 0, nullable; the naira price in kobo for the same cycle) and aligns version 1's seed price and description to the catalogue tenants were shown (52 / 138 / 345 USD, ₦75,000 / ₦200,000 / ₦500,000).

16. **`tenant_subscription`** (migration 088) — PK `tenant_id` (cascades), `plan_version_id` (FK), `status` (`active|cancelled`; cancelled needs `cancelled_at`), `started_at`, `cancelled_at`, `cancel_reason`, `updated_at`. Index `(plan_version_id)`. Backfilled for every tenant.

17. **`subscription_invoice`** (migration 088) — `tenant_id` (cascades), `number` (unique, `SX-YYYY-NNNNN` from `subscription_invoice_number_seq`), `period_start`/`period_end` (end ≥ start), `amount_minor BIGINT` (≥ 0), `currency CHAR(3)` (billed), `status` (`issued|paid|void`; paid needs `paid_at`), `issued_at`, `due_at` (≥ issued), `paid_at`, `payment_reference` (≤ 120), `notes` (≤ 1000), `created_by`, timestamps. Indexes `(tenant_id, issued_at DESC)`, `(due_at) WHERE status = 'issued'`.

**Migration 091 (platform audit Phase 4b: trials and dunning)**:
- `tenant_subscription.status` gains `trialing` and `expired` (`trialing|active|expired|cancelled`; `tenant_subscription_trial` CHECK: trialing needs `trial_ends_at`); new `trial_ends_at TIMESTAMPTZ`, `trial_reminders_sent SMALLINT` (0–2), `converted_at TIMESTAMPTZ`; partial index `idx_tenant_subscription_trial (trial_ends_at) WHERE status = 'trialing'`.
- `subscription_invoice` gains `dunning_stage SMALLINT` (0–4: none, the reminders at 1, 7 and 14 days overdue, suspension proposed), `dunning_last_at`, `dunning_approval_id` (FK `platform_approval`, `ON DELETE SET NULL`).
- `tenant_suspension.category` gains `trial_ended`.
- `platform_approval.action` gains `non_payment_suspension`; `requested_by` is now nullable (NULL = proposed by ShipX; `platform_approval_not_self_decided` still holds).
- No RLS change: the new columns sit on tables whose policies are unchanged.

**Migration 092 (platform audit Phase 4c: overrides register and feature flags)**:
18. **`tenant_limit_override`** — `tenant_id` (cascades), `dimension` (`users|containers_per_month|storage_gb|warehouses|messages_per_month`; the five limits since #221), `value NUMERIC` (≥ 0), `reason` (1–500), `expires_at` (required), `status` (`active|lapsed|removed|replaced`; ended ones need `ended_at`), `created_by` / `ended_by` (FK `platform_user`, set null), `created_at`, `ended_at`, `end_reason`. Unique partial index `uq_tenant_limit_override_active (tenant_id, dimension) WHERE status = 'active'`; `(expires_at) WHERE status = 'active'`; `(tenant_id, created_at DESC)`. Replaces the `quota_override:{tenant_id}` platform settings (moved in with a 90-day end, then deleted).
19. **`feature_flag`** — PK `key` (`^[a-z][a-z0-9_]{2,59}$`), `description` (1–300), `default_enabled`, `plan_values JSONB` (object, tier → bool), `created_by` / `updated_by`, timestamps.
20. **`feature_flag_tenant`** — PK `(flag_key, tenant_id)`; `flag_key` FK `feature_flag` (cascades), `tenant_id` (cascades), `enabled`, `reason` (1–500), `set_by`, `set_at`. Index `(tenant_id)`.

**Migration 093 (platform audit Phase 5a: security events)**:
21. **`security_event`** — `occurred_at`, `kind` (`rate_limited|step_up_failed|cross_tenant_refused|permission_refused|impersonation_started|ended_session_token`), `tenant_id` (FK, `ON DELETE SET NULL`), `actor_ref` (≤ 128: a Cognito subject or user id), `ip_address` (≤ 64), `request_id` (≤ 128), `detail JSONB` (object; ids, policy names and hashes only). Indexes `(occurred_at DESC)`, `(kind, occurred_at DESC)`, `(tenant_id, occurred_at DESC) WHERE tenant_id IS NOT NULL`. Function `purge_security_events(days)` (`SECURITY DEFINER`, at least 30 days) deletes older rows.
- Privileges: `UPDATE`, `DELETE`, `TRUNCATE` on `security_event`, and `DELETE`, `TRUNCATE` on `plan_version`, `tenant_subscription`, `subscription_invoice`, revoked from `logistics_app` (the default privileges of migration 059 had granted them).

**Migration 094 (platform audit Phase 5b: the onboarding pipeline)**:
- `tenant_onboarding_request` gains `owner_id` (FK `platform_user`, set null; partial index), `next_step` (≤ 300), `stage_changed_at` (NOT NULL, default now; backfilled from `reviewed_at`/`created_at`, never before `created_at`), `provisioned_at`.
22. **`onboarding_request_stage`** — `request_id` (cascades), `status` (the five lead statuses), `entered_at`, `left_at` (≥ `entered_at`); one open stage per lead (unique partial index `WHERE left_at IS NULL`); `(status, entered_at)`. Kept by the triggers `onboarding_request_stage_stamp` (BEFORE UPDATE OF status: `stage_changed_at`, `provisioned_at`) and `onboarding_request_stage_sync` (AFTER INSERT OR UPDATE OF status: close the open stage, open the new one). Backfilled: the `new` stage and the current one.
23. **`onboarding_request_note`** — `request_id` (cascades), `author_id` (FK `platform_user`, set null), `body` (1–2000), `created_at`; `(request_id, created_at DESC)`.

**Migration 095 (platform audit Phase 5c: default notification templates)**:
24. **`platform_notification_template`** — `event_type` (`^[a-z][a-z0-9_]{1,99}$`), `channel` (`sms|email|whatsapp`), `template_body` (1–20000; for WhatsApp a Meta template name), `subject` (≤ 500, email only), `updated_by` (FK `platform_user`, set null), timestamps; unique `(event_type, channel)`. ShipX's default wording; tenants inherit it until they write their own.

**Migration 096 (plan prices from one source, 2026-12-03)**: `plan_version.price_ngn_minor` (see item 15). Every version is backfilled with its tier's naira price from the `plan_pricing` setting where an admin set one, else the default catalogue (×12 for an annual version). Version 1 of a tier still holding 088's seed price (9900 / 29900 / 79900, USD, monthly) takes the catalogue USD price; one still holding the seed description takes the catalogue description. Versions changed since are left alone; limits are not touched. `plan_pricing` is no longer read (row kept for history). Downgrade drops the column; the aligned prices stay. Runs in the PLATFORM RLS scope (`plan_version` forces RLS).

**Migration 097 (version 1 limits aligned, 2026-12-06)**: no schema change. Version 1 of a tier whose `limits` still equal 088's seed takes the published limits, all five dimensions (starter 5 seats / 5 containers / 5 GB / 2 warehouses / 1,500 messages; business 20 / 15 / 25 / 5 / 6,000; enterprise 100 / 40 / 100 / 999999 / 18,000). For each tenant subscribed to an aligned version with usage above a lowered limit, a `tenant_limit_override` row at the old limit, expiring in 90 days. Usage is counted per tenant in that tenant's RLS scope; plan and override rows are written in the PLATFORM scope. Downgrade restores the seed where the limits are still the aligned ones and ends (`removed`) the overrides it recorded.

**Migration 098 (card checkout in the fee ledger, 2026-12-06)**: `platform_fee_ledger.channel` (`dva` | `card`, default `dva`; existing rows are DVA transfers) and `platform_fee_ledger.card_fee_ngn` (NUMERIC(14,2) ≥ 0, default 0): the card fee the payer was charged on top. A card row's `expected_fee_ngn`/`collected_fee_ngn` are ODUM's verification fee, as for a DVA row. Downgrade drops both columns.

**Migration 099 (automatic subscription invoices, 2026-12-06; ADR-013)**: `subscription_invoice.source` (`manual` | `auto`, default `manual`), `plan_version_id` (FK `plan_version`, set null), `line_items` (JSONB array, default `[]`), and the unique index `uq_subscription_invoice_auto_period (tenant_id, period_start) WHERE source = 'auto'` (void rows included, so a voided automatic invoice is not issued again). Downgrade drops the index and columns.

**Migration 100 (message overage and credit packs, 2026-12-06)**:

**Migration 101 (paid add-ons, 2026-12-06)**: `tenant_addon`:

**Migration 102 (paying ahead, 2026-12-06)**:
- `plan_version.price_ngn_quarterly_minor` and `price_ngn_annual_minor` (kobo, nullable). Monthly versions are backfilled to 3 × monthly × 0.9 and 10 × monthly.
- `tenant_subscription.billing_cycle` (`monthly` | `quarterly` | `annual`, default monthly, backfilled from the version), `pending_billing_cycle` and `cycle_anchor`.
- Runs in the PLATFORM RLS scope.
- `kind` (`extra_containers` | `extra_seats`), `quantity` (1 to 1,000), `unit_price_minor` (the price at purchase) and `recurring`.
- `status` (`pending_payment` → `active` → `ended`, or `void`), `starts_on`, `ends_on` (null while recurring) and `subscription_invoice_id`, unique when set.
- `tenant_or_platform` RLS; the app role has no DELETE. Registered in `shared/tenant_data.py`.
- `message_credit_ledger`: `entry` is `purchase` (+, needs `subscription_invoice_id`, unique per invoice), `usage` (−, needs `month`, unique per tenant and month) or `adjustment` (±). It also holds `credits`, `note` and `created_by`. The balance is the sum.
- `usage_charge`: `kind = 'message_overage'`, `month` (1st of the month), `quantity`, `unit_price_minor`, `amount_minor`, `currency` and `subscription_invoice_id` (set when invoiced); unique `(tenant_id, kind, month)`.
- Both are `tenant_or_platform` RLS. The tenant reads, the platform writes; the app role has no DELETE on either and no UPDATE on the ledger.
- `subscription_invoice.source` gains `purchase` and `usage`.
- Both tables are registered in `shared/tenant_data.py`.

**All table DDL should be copied exactly from the backend engineering specification.** Refer to sections 1.2 and 1.3 of that document.

## Additional Schema Changes (Migrations 010–014)

### Migration 010 — `usage_record` Unique Constraint
Adds `UNIQUE (tenant_id, metric_type, period_start)` on `usage_record` to support `ON CONFLICT DO UPDATE` upserts in the metering SQS consumer.

### Migration 011 — `platform_settings` Table
New table for platform-wide configuration:
```sql
CREATE TABLE platform_settings (
    key   VARCHAR(100) PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by UUID   -- platform admin Cognito sub (no FK — Cognito sub not in DB)
);
```
Seeded with: `default_subscription_tier`, `max_tenants`, `maintenance_mode`, `platform_email_from`.

**New key (2026-09-19, no migration needed — the table is a flexible key/value store):** `fx_bybit_ngn_rate` → `{ "rate": "1373.20", "fetched_at": "2026-09-19T12:27:57Z" }`. The last successfully-fetched Bybit P2P USDT/NGN rate, written by `shared/fx_rate.py` every time a live fetch succeeds — the platform-wide fallback used when Bybit is unreachable and the short-lived Redis cache has also expired. Not tenant data (the black market rate doesn't vary by tenant), which is why it lives here rather than in `tenant_config`. See `07_api_tenant_management.md`'s Dollar Rate section for the full fetch/cache/fallback chain.

Also: `carryover_ledger` gains `exempted` status, `exempted_by UUID`, `exempted_at TIMESTAMPTZ`. `misc_charge.charge_type` CHECK constraint dropped (allows free-form types). `misc_charge.amount_usd` added.

### Migration 035 — Charge-type usage attribution
```sql
ALTER TABLE misc_charge
  ADD COLUMN charge_type_id UUID REFERENCES charge_type(id) ON DELETE SET NULL;
CREATE INDEX idx_misc_charge_charge_type_id ON misc_charge(charge_type_id);
```
Nullable FK linking a misc charge to the configured `charge_type` it was added from.
Powers the `usage_count` on `GET /v1/tenant/charge-types` (§4.4 "Times used"). The
enum `misc_charge.charge_type` stays authoritative for totals; this FK is set only when
a charge originates from a configured type (`ON DELETE SET NULL` so deleting a charge
type never blocks/orphans billing). Pre-migration rows and free-form "other" charges
stay NULL — counts are accurate from this migration forward.

### Migration 036 — Manifest verification evidence
```sql
CREATE TABLE manifest_evidence (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    manifest_id UUID NOT NULL REFERENCES manifest(id) ON DELETE CASCADE,
    file_key VARCHAR(500) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    file_type VARCHAR(50) NOT NULL,
    file_size_bytes INTEGER,
    label VARCHAR(255),
    uploaded_by UUID REFERENCES tenant_user(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_manifest_evidence_manifest ON manifest_evidence(manifest_id);
```
S3-backed photos/docs for the manifest-verify workflow (§6.3, F-D3), mirroring
`claim_evidence`. **No RLS** — tenant isolation is enforced by the tenant-scoped
manifest lookup before insert and the `{tenant_id}/manifests/...` S3 key prefix;
reads scope via the `manifest_id` FK. `label` holds the optional discrepancy
descriptor (customer + type + carton tags). Uploaded via `POST /v1/manifests/{id}/evidence`.

### Migration 041 — `warehouse` table, release-note/receipt fields, credit-release tracking

Written off an audit against real paper documents (2x "Goods Release Note", a blank release note, a "Cash Receipt") from a Nigerian logistics company, checking the schema against every field the paper form captures that ShipX didn't yet.

```sql
CREATE TABLE warehouse (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenant(id) ON DELETE RESTRICT,
    name VARCHAR(120) NOT NULL,
    address TEXT, city VARCHAR(100), state VARCHAR(100), phone VARCHAR(50),
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by UUID REFERENCES tenant_user(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, name)
);
CREATE UNIQUE INDEX idx_warehouse_one_default ON warehouse(tenant_id) WHERE is_default;
```

> **Superseded by migration 056:** the `UNIQUE (tenant_id, name)` above spanned
> *every* row, including soft-deactivated ones, so a removed warehouse reserved
> its name permanently. It is replaced by a partial index scoped to active rows:
> ```sql
> ALTER TABLE warehouse DROP CONSTRAINT warehouse_tenant_id_name_key;
> CREATE UNIQUE INDEX idx_warehouse_active_name
>     ON warehouse(tenant_id, name) WHERE is_active;
> ```
> See "Migration 056" below.
RLS on, standard tenant-isolation policy. Per-tenant branches (the paper letterhead lists ~9 for one company) — replaces the single `tenant_config.warehouse_address` JSON blob that gave every release note the same one address regardless of which branch actually issued it. Migration backfills exactly one default warehouse per tenant from that blob (or a bare "Main Warehouse" placeholder).

Also adds, all nullable/defaulted (purely additive — the existing suite and 58 non-test `carton_tags` call sites are unaffected):
- **`release_note`**: `warehouse_id`, `payment_record_id` (the form's "Receipt No" — NULL means "ON CREDIT"), `is_on_credit`, `credit_granted_by`/`credit_granted_by_name`, count-based release fields `packages_released`/`package_unit`/`packages_balance` (for manifest-imported shipments with no per-carton tags — `carton_tags` made nullable to support this), `physical_document_number` (pre-printed booklet serial), `packing_list_invoice_numbers TEXT[]`.
- **`pickup_record`**: `warehouse_id` + the three additional paper-form signatories — `customer_service_officer_id`, `accounting_officer_id`, `warehouse_attendant_id`.
- **`payment_record`**: `receipt_number` (unique per tenant when set), `payer_name`/`payer_address`, `bank_name`, `cheque_number`, `warehouse_id`, `physical_receipt_number`; `payment_method` allowlist gains `'cheque'`.
- **`carryover_ledger`**: `due_date` (the form's "Debt Payment Date"), `granted_by`, `release_note_id` (links a carryover back to the release note that created the debt).

**Ground-truth gaps in application code closed 2026-09-13** (the schema above already supported all of this — the bugs were in code silently dropping these columns): repository queries not joining `warehouse.phone`/`carryover_ledger.due_date`; `create_split_release_note` dropping every one of these columns on every split and reissue; no warehouse CRUD existing at all so a warehouse, once backfilled, could never be added to or promoted; tenants onboarded after this migration ran getting zero warehouse rows (the backfill only ever runs once). Full account in `13_api_payment_release.md` and `19_excel_import_export.md` (PDF export had the identical drop bug).

### Migration 056 — warehouse name uniqueness scoped to active rows

Reported from live use: *"I deleted a warehouse and tried to recreate it with the
same name. I was not able to until I changed the name."*

Migration 041's `UNIQUE (tenant_id, name)` covered all rows, but removal only set
`is_active = FALSE` — so a deleted warehouse kept its name reserved forever, and
the collision surfaced as a raw unique violation rather than an actionable
message.

```sql
ALTER TABLE warehouse DROP CONSTRAINT IF EXISTS warehouse_tenant_id_name_key;
CREATE UNIQUE INDEX IF NOT EXISTS idx_warehouse_active_name
    ON warehouse(tenant_id, name) WHERE is_active;
```

An active tenant still cannot hold two warehouses with the same name. No data
cleanup is needed first: the old global constraint already guaranteed at most one
row per `(tenant_id, name)`, so every existing row satisfies the narrower index.

**The FKs are deliberately left alone.** `release_note.warehouse_id`,
`pickup_record.warehouse_id` and `payment_record.warehouse_id` carry **no
`ON DELETE` action**, so Postgres refuses to delete a referenced warehouse — a
handover document must never lose the warehouse that released the goods.
`packing_list.arrival_warehouse_id` is `ON DELETE SET NULL` (migration 053) but is
counted as a reference too, since a list silently losing its destination is just
as wrong. `DELETE /v1/warehouses/{id}` is now a genuine delete and checks these
references first, returning 422 `WAREHOUSE_IN_USE` with the counts; the FK is the
database-level backstop, not the error an operator sees.

### Migration 057 — `country` on `warehouse`

The warehouse form asked for a **State** while the table had no country, so the
field had no anchor: a picker could not know whose subdivisions to offer, and the
value was necessarily free text.

```sql
ALTER TABLE warehouse ADD COLUMN country VARCHAR(100);
UPDATE warehouse w SET country = COALESCE(NULLIF(TRIM(t.destination_country), ''), 'Nigeria')
  FROM tenant t WHERE t.id = w.tenant_id AND w.country IS NULL;
ALTER TABLE warehouse ALTER COLUMN country SET DEFAULT 'Nigeria';
ALTER TABLE warehouse ALTER COLUMN country SET NOT NULL;
```

Added **nullable first** so the backfill decides each row's value rather than the
column default stamping `'Nigeria'` onto every existing warehouse. Existing rows
inherit their own tenant's `destination_country`, since warehouses are the
destination-side branches — a tenant already configured for another market is not
silently mislabelled. `NOT NULL DEFAULT 'Nigeria'` applies from then on.

With a country on the row, `state` became a real dropdown (Nigeria's 36 states +
FCT today; the frontend carries lists for the markets ShipX operates in and falls
back to free text elsewhere). See `frontend/03_component_library.md` →
`CountrySelect` / `StateSelect`.

### Migration 044 — `payment_claim` table

```sql
CREATE TABLE payment_claim (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenant(id) ON DELETE RESTRICT,
    billing_id UUID NOT NULL REFERENCES billing(id) ON DELETE CASCADE,
    customer_id UUID NOT NULL REFERENCES customer(id) ON DELETE RESTRICT,
    amount_ngn NUMERIC(14, 2) NOT NULL CHECK (amount_ngn > 0),
    evidence_file_key TEXT NOT NULL,
    evidence_file_name VARCHAR(255) NOT NULL,
    customer_note TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'confirmed', 'rejected'
    )),
    rejection_reason TEXT,
    reviewed_by UUID REFERENCES tenant_user(id),
    reviewed_at TIMESTAMPTZ,
    payment_record_id UUID REFERENCES payment_record(id),
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_payment_claim_tenant_billing ON payment_claim(tenant_id, billing_id);
CREATE INDEX idx_payment_claim_tenant_status ON payment_claim(tenant_id, status);
CREATE UNIQUE INDEX idx_payment_claim_one_pending_per_billing
    ON payment_claim(billing_id) WHERE status = 'pending';
```
RLS on, standard tenant-isolation policy. The customer's "I've made this
payment" submission for a manual bank transfer — a real queue with mandatory
evidence, replacing what used to be nothing at all (a customer had no way to
tell the platform they'd paid). Full account, including why the partial
unique index needs `ON CONFLICT ... DO NOTHING` rather than a plain INSERT
(found live: the first version 500'd on a second submission instead of
returning a clean 422), in `13_api_payment_release.md`.

### Migration 046 — `staff_notification` + `staff_notification_read` tables

```sql
CREATE TABLE staff_notification (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
    target_role VARCHAR(30),
    target_user_id UUID REFERENCES tenant_user(id) ON DELETE CASCADE,
    event_type VARCHAR(50) NOT NULL,
    entity_type VARCHAR(30) NOT NULL,
    entity_id UUID,
    title VARCHAR(200) NOT NULL,
    body TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_staff_notification_tenant_created ON staff_notification(tenant_id, created_at DESC);
CREATE INDEX idx_staff_notification_tenant_role ON staff_notification(tenant_id, target_role);
CREATE INDEX idx_staff_notification_tenant_user ON staff_notification(tenant_id, target_user_id);

CREATE TABLE staff_notification_read (
    tenant_id UUID NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
    notification_id UUID NOT NULL REFERENCES staff_notification(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES tenant_user(id) ON DELETE CASCADE,
    read_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (notification_id, user_id)
);
CREATE INDEX idx_staff_notification_read_user ON staff_notification_read(tenant_id, user_id);
```

RLS on both, standard tenant-isolation policy. Backs the TopBar bell — ground-truth gap found live, reported by the user: "a staff rejected a payment marked as paid, but no notification was showing when I logged into the staff account," followed by "let's go through the whole notification including the frontend notification to resolve all." The bell icon and unread badge were fully built in the frontend but never fed any data at all — no backing table, no API.

One row per event (broadcast to a role via `target_role`, targeted at one person via `target_user_id`, or everyone in the tenant when both are `NULL`); read state is tracked per-viewer in the separate `staff_notification_read` table so a role-broadcast notification can be independently marked read by each recipient without affecting what any other recipient sees. `entity_id` is a single-row UUID column — bulk actions (e.g. bulk packing-list submit) pass `None`, not a comma-joined id list, which would silently fail the UUID cast (the same latent bug `log_audit`'s own `BULK_APPROVE` call already has for its `entity_id`).

Full API and trigger-site account in `15_api_notifications.md`'s "Staff notification bell" section.

**Extended to customers (2026-09-12), no schema change needed:** the same two tables also back the customer portal's bell, via `target_user_id` (never `target_role`, since a customer notification is always 1:1) pointing at `customer.user_id` when the customer has a portal account. Full account in `15_api_notifications.md`'s "Customer notification bell + local-dev delivery plumbing" section.

### Migration 047 — `staff_notification_read.dismissed_at`

```sql
ALTER TABLE staff_notification_read ADD COLUMN dismissed_at TIMESTAMPTZ;
```

Backs per-viewer "clear notification" / "clear all" — direct user follow-up: "the notification should allow clearing." Lives on the existing per-viewer read-state row rather than the shared `staff_notification` row, so clearing a role-broadcast notification for one recipient never removes it from any other recipient's list. Clearing always sets both `dismissed_at` and `read_at` together; `list_staff_notifications` excludes `dismissed_at IS NOT NULL` rows from its query entirely (both audiences — staff and customer share this table). Full account in `15_api_notifications.md`'s "Clearing notifications + manual announcements" section, which also covers the new `POST /v1/notifications/announce` route (no schema change of its own — announcements are plain `staff_notification` rows with `event_type="announcement"`).

### Migration 048 — `announcement_request` table

```sql
CREATE TABLE announcement_request (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
    title VARCHAR(200) NOT NULL,
    body TEXT,
    audience VARCHAR(20) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    requested_by UUID NOT NULL REFERENCES tenant_user(id),
    reviewed_by UUID REFERENCES tenant_user(id),
    reviewed_at TIMESTAMPTZ,
    rejection_reason VARCHAR(500),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_announcement_request_tenant_status ON announcement_request(tenant_id, status, created_at DESC);
```

RLS on, standard tenant-isolation policy. Direct user follow-up: "Tenant admin can send announcement to all staffs and all customers. But the staff can only send to customers, which should be approved by the tenant admins, this is to ensure that a compromised staff does not misinformation the customers." A `nigeria_office_staff` → `all_customers` announcement is held here as `pending` rather than written straight to `staff_notification` — approving it (tenant_admin only) is what actually creates the notification rows; rejecting it never does. `tenant_admin` sends (either audience) bypass this table entirely and go out immediately, as before. `status = 'pending'` doubles as the concurrency guard on approve/reject — see `repository.mark_announcement_request_reviewed()`. Full account in `15_api_notifications.md`'s "staff customer-announcements now require tenant_admin approval" section.

No further schema change was needed when this feature grew a dedicated Announcements page with full CRUD (edit/delete a request or a sent announcement, list a staff member's own submissions) — every new operation reads/writes columns that already existed here and on `staff_notification`, just through new repository functions layered on the same ownership (`requested_by`) and status (`'pending'`) guards. See `15_api_notifications.md`'s "Announcements page + full CRUD + Publish/Unpublish" section.

### Migration 049 — `staff_notification.announcement_group_id` + `banner_active`

```sql
ALTER TABLE staff_notification ADD COLUMN announcement_group_id UUID;
ALTER TABLE staff_notification ADD COLUMN banner_active BOOLEAN NOT NULL DEFAULT FALSE;
CREATE INDEX idx_staff_notification_banner_active ON staff_notification(tenant_id, target_role) WHERE banner_active = TRUE;
CREATE INDEX idx_staff_notification_announcement_group ON staff_notification(tenant_id, announcement_group_id);
```

Both columns are meaningful only for `entity_type = 'announcement'` rows. Direct user follow-up: "annoucement should be a banner on the target user's web page... It can be enabled or disabled, more can be created but only one can be visible per time." `announcement_group_id` ties an `all_staff` send's 4 fanned-out rows (one per staff role) back together so enabling/disabling/listing treats them as one announcement. `banner_active` is set true on insert (after first deactivating whatever was previously active for the same audience — staff and customer banners are independent, so this dedup never crosses between them) and can be flipped directly by a tenant_admin via `PATCH /v1/notifications/announcements/{group_id}/activate|deactivate`. Full account in `15_api_notifications.md`'s "announcement banner" section.

### Migration 050 — `billing.cbm_rate_currency` + `cbm_rate_mode` + `cbm_breakdown`

```sql
ALTER TABLE billing ADD COLUMN cbm_rate_currency VARCHAR(3) NOT NULL DEFAULT 'USD';
ALTER TABLE billing ADD COLUMN cbm_rate_mode VARCHAR(20) NOT NULL DEFAULT 'flat';
ALTER TABLE billing ADD COLUMN cbm_breakdown JSONB;
```

User: "For CMB rate, let's allow the tenant admin to have multiple options for the rate: 1. One Single rate with options of either Naira or Dollar. 2. Rates targeted to Bags, Cartons and Bales." The pre-existing `cbm_rate_usd` column stays as the single USD-equivalent rate other code (CBM dispute resolution, exports, staff/customer UI) already treats as ground truth (`total_cbm × cbm_rate_usd == subtotal_usd`); the three new columns record how it was actually derived: `cbm_rate_currency` ('USD'/'NGN', the tenant's configured currency at billing time — `cbm_rate_usd` is back-derived via the effective dollar rate when NGN), `cbm_rate_mode` ('flat'/'per_package_type', purely descriptive — billing computation never branches on it, since "flat" is just the case where the tenant's carton/bag/bale rates are all equal), and `cbm_breakdown` (JSONB, always populated, `{"carton": {"cbm", "rate", "subtotal"}, "bag": {...}, "bale": {...}}` in the tenant's configured currency — becomes historical record only, not reconciled, if a later CBM dispute adjusts `total_cbm`). No backfill needed for existing rows: `NOT NULL DEFAULT 'USD'`/`'flat'` exactly matches every pre-2026-09-20 invoice's actual (implicit) pricing basis, and `cbm_breakdown` stays `NULL` for them (never displayed — the frontend only renders it when `cbm_rate_mode = 'per_package_type'`). See `07_api_tenant_management.md`'s CBM Rate section and `11_api_billing.md`'s Billing Calculation section for the full design.

### Migration 038 — Widen `billing.status` to `VARCHAR(30)`

**Ground-truth gap:** `billing.status` was `VARCHAR(20)` since migration 002. Migration 006 added `'released_with_outstanding'` (26 chars) to the CHECK constraint without ever widening the column — so every write attempting that status, including the real `POST /v1/release-notes` "release with outstanding balance" code path (`payment_release/repository.py::mark_billing_released_with_outstanding()`), has always failed with `StringDataRightTruncation`. Discovered while running `scripts/seed_stress.py` (§14.1.1 of `LOCAL_TESTING.md`), which seeds every billing status to exercise the list views at volume.

```sql
ALTER TABLE billing ALTER COLUMN status TYPE VARCHAR(30);
```

No CHECK constraint change — all existing allowed values already fit within 30 chars.

### Migration 012 — GDPR Compliance Fields
```sql
-- customer table
ALTER TABLE customer ADD COLUMN anonymised_at TIMESTAMPTZ;
ALTER TABLE customer ADD COLUMN consent_given_at TIMESTAMPTZ;
ALTER TABLE customer ADD COLUMN notification_consent TEXT[] DEFAULT '{}';

-- tenant_user table
ALTER TABLE tenant_user ADD COLUMN consent_given_at TIMESTAMPTZ;
ALTER TABLE tenant_user ADD COLUMN marketing_consent BOOLEAN DEFAULT FALSE;
```

### Migration 013 — Field Encryption (Documentation)
No schema change. Records that the following columns are encrypted at rest using KMS + Fernet envelope encryption:
- `pickup_record.id_number` — passport / national ID at cargo collection
- `refund_request.account_number` — bank account for payout
- `refund_request.account_name`

Encryption scheme: KMS `GenerateDataKey` (AES-256) → Fernet encrypt → base64-encode(encrypted_key + ciphertext). No plaintext key material is stored in the database.

### Migration 014 — Drop `tenant_config.updated_by` FK
The `tenant_config.updated_by` column stores a Cognito sub UUID. Since Cognito subs are not stored in `tenant_user`, the FK constraint caused violations on every config update. The FK was dropped in migration 014 — the column is retained for auditing purposes.

### Migration 015 — `tenant.reactivated_at`

Added when re-onboarding support was implemented (`PATCH /v1/platform/tenants/{id}/reactivate`). Records the timestamp of re-activation. `deletion_scheduled_at` is cleared on reactivation.

```sql
ALTER TABLE tenant ADD COLUMN IF NOT EXISTS reactivated_at TIMESTAMPTZ;
```

GDPR note: `reactivated_at` provides an unambiguous audit boundary — data processed after this timestamp operates under the new subscription agreement.

### Migration 024 — `notification_template` Table

Tenant-customisable message copy per event type and channel. Falls back to hardcoded defaults in `services/notification/service.py` when no row exists.

```sql
CREATE TABLE notification_template (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
    event_type    VARCHAR(100) NOT NULL,
    channel       VARCHAR(20)  NOT NULL CHECK (channel IN ('sms', 'email', 'whatsapp')),
    template_body TEXT NOT NULL,
    subject       VARCHAR(500),   -- used for email channel only
    updated_by    VARCHAR(255),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, event_type, channel)
);
CREATE INDEX idx_notif_template_tenant ON notification_template(tenant_id);
```

RLS-enabled. Policy: `tenant_id::text = current_setting('app.tenant_id', TRUE)`.

For WhatsApp, `template_body` stores the pre-approved Meta template name. For SMS it is the message body text. For email, `template_body` is HTML and `subject` holds the email subject line.

### Migration 025 — `rate_history` Table

Append-only audit trail of dollar rate and CBM rate changes per tenant.

```sql
CREATE TABLE rate_history (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      UUID NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
    rate_type      VARCHAR(50)  NOT NULL,
    rate_value     JSONB        NOT NULL,
    previous_value JSONB,
    changed_by     VARCHAR(255),
    effective_from TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_rate_history_tenant_created ON rate_history(tenant_id, created_at DESC);
```

RLS-enabled. Policy: `tenant_id::text = current_setting('app.tenant_id', TRUE)`.

Records are inserted by `services/tenant_management/service.update_dollar_rate()` (best-effort — failures are logged but do not abort the rate update). Queried via `GET /v1/tenant/rate-history`.

**`rate_type='dollar_rate'` entries changed shape (2026-09-19):** since the base rate now comes from Bybit (not something an admin types in), what gets recorded is a **markup change**, not a raw rate — `rate_value`/`previous_value` are `{ "rate": <effective rate at the moment of the change>, "base_rate", "markup_type", "markup_value" }` (all plain `float`, never `Decimal` — `append_rate_history`'s `json.dumps()` has no `default=str` and raises on one, a real bug caught live the first time this feature's `PUT` was exercised end-to-end). `rate_value.rate` is still a single comparable number across every entry regardless of provenance, so `RateHistoryTable`/`RateTrendChart` on the frontend needed **no changes** — they've always just read `rate_value.rate` as a plain number.

### Migration 062 — `tenant_counter` and one live invoice per customer per container

```sql
CREATE TABLE tenant_counter (
    tenant_id  UUID NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
    name       VARCHAR(50) NOT NULL,          -- 'invoice' | 'receipt' | 'release_note'
    last_value BIGINT NOT NULL DEFAULT 0 CHECK (last_value >= 0),
    PRIMARY KEY (tenant_id, name)
);
CREATE UNIQUE INDEX idx_billing_one_live_per_customer_container
    ON billing (tenant_id, customer_id, container_id) WHERE status <> 'cancelled';
```

`tenant_counter` is RLS-enabled with the canonical predicate (migration 059) and `FORCE ROW LEVEL SECURITY`. It replaces
`SELECT COUNT(*) + 1` numbering, which handed the same number to two requests running at once. Seeded from the larger of
the row count and the highest trailing number already issued, so numbering continues unchanged.

The partial unique index makes a second live invoice for the same customer and container impossible, so invoice
generation is idempotent. Cancelled invoices are excluded: cancel-and-reissue stays possible. If duplicate live invoices
already exist the migration stops and lists them (see `docs/runbook.md`) — it never merges or cancels money records.

Invoice and receipt numbers now use the counter (receipts inside the atomic payment write). Release-note numbers still use
`COUNT(*) + 1`; the `release_note` counter is seeded for that follow-up (their unique index makes a collision loud, not silent).

### Migration 063 — storage-fee waivers and compensation refund types

```sql
ALTER TABLE storage_fee_log ADD COLUMN waived_at TIMESTAMPTZ, ADD COLUMN waive_reason TEXT;
CREATE INDEX idx_storage_fee_log_billing_unwaived ON storage_fee_log (billing_id) WHERE waived_at IS NULL;
ALTER TABLE refund_request DROP CONSTRAINT refund_request_refund_type_check;
ALTER TABLE refund_request ADD CONSTRAINT refund_request_refund_type_check
  CHECK (refund_type IN ('overpayment','cbm_correction','damage_or_loss','missing_item','seized_item'));
```

`waived_at` marks a fee as waived (the log row is kept as history); an invoice's storage fees are the un-waived rows.
`is_billed` stays as it was (default false, set by nothing). The widened CHECK is what lets seized/missing-item
compensation create its refund request. Downgrade fails if rows already use the two new types.

### Migration 016 — `cbm_dispute.status` — add `'rejected'`

The `reject_dispute()` service function sets `status = 'rejected'`, but migration 006's CHECK constraint omitted this value. Migration 016 drops and recreates the constraint with the full set of valid statuses.

```sql
ALTER TABLE cbm_dispute DROP CONSTRAINT cbm_dispute_status_check;
ALTER TABLE cbm_dispute ADD CONSTRAINT cbm_dispute_status_check
    CHECK (status IN (
        'submitted', 'acknowledged', 'investigating',
        'escalated_china', 'resolved_adjusted', 'resolved_no_change',
        'rejected', 'closed'
    ));
```

### Migration 051 — Container capacity presets

Adds a `container_capacity` table for tenant **custom** capacity presets (the ten well-known capacities are code constants in `services/tenant_management/service.py::DEFAULT_CONTAINER_CAPACITIES`, merged in on read — no per-tenant seed, no backfill), and snapshots the chosen capacity onto `container`. The display name stays in the existing `container.container_type` column (migration 030); `capacity_cbm`/`recommended_cbm` are denormalised so the utilization bar survives later edits/deletion of the preset. RLS on `container_capacity` matches the standard `current_setting('app.current_tenant_id')` policy.

```sql
CREATE TABLE container_capacity (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
    name            VARCHAR(100) NOT NULL,
    capacity_cbm    NUMERIC(8,2) NOT NULL CHECK (capacity_cbm > 0),
    recommended_cbm NUMERIC(8,2) CHECK (recommended_cbm IS NULL OR recommended_cbm > 0),
    created_by      UUID,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, name)
);
ALTER TABLE container
    ADD COLUMN capacity_cbm    NUMERIC(8,2),
    ADD COLUMN recommended_cbm NUMERIC(8,2);
```

### Migration 052 — Packing-list loading/delivery dates

Shipment-level dates captured in the create/edit packing-list wizard (per packing list, not per item — every item in a list loads/delivers together). Both nullable/optional.

```sql
ALTER TABLE packing_list
    ADD COLUMN loading_date  DATE,
    ADD COLUMN delivery_date DATE;
```

> **Semantics clarified 2026-11-03 (no schema change).** This migration and the
> original UI described `delivery_date` as the *expected customer delivery* —
> a destination-side, future estimate. That was wrong for how the field is used:
> it is the date the **supplier delivered the goods to the China warehouse**,
> i.e. when the cargo was received. Both dates are origin-side events, in order:
>
> | Column | Event | Rule |
> |---|---|---|
> | `delivery_date` | goods received at the China warehouse | cannot be in the future |
> | `loading_date` | goods loaded into the container | `>= delivery_date` (same day allowed) |
>
> Enforced on `CreatePackingListRequest` **and** `UpdatePackingListRequest` via a
> shared validator, so a PATCH cannot write an ordering the create path refuses.
> `loading_date` is deliberately unbounded above — a packing list is written
> against a container still in `loading` status, so a planned load date is
> legitimate. Both columns stay nullable.
>
> Destination delivery estimation already lives on `container.estimated_delivery_date`
> (migration 002), so nothing is lost by this field not meaning that.

The item-entry enhancements (package type, bale sizing, minimum-CBM floor) reuse existing `packing_list_item` columns — `package_unit` and `bale_type` (migration 040) and `cbm` — so they need no migration. `bale_type` is now computed for bale items (`BIG BALE` ≥ 0.3 CBM, else `SMALL BALE`), and `cbm` is floored at the tenant's `min_cbm_per_item` (a `tenant_config` key, default 0.1 — no schema).

### Migration 053 — Packing-list arrival warehouse

Records the destination warehouse (from the migration-041 `warehouse` table) a packing list's goods are bound for. Nullable — existing lists keep NULL. `ON DELETE SET NULL` is belt-and-braces; warehouses are soft-deactivated (`is_active = FALSE`), never hard-deleted, so the FK target normally survives and the name still resolves.

```sql
ALTER TABLE packing_list
    ADD COLUMN arrival_warehouse_id UUID REFERENCES warehouse(id) ON DELETE SET NULL;
CREATE INDEX idx_packing_list_arrival_warehouse ON packing_list(arrival_warehouse_id);
```

Resolution is server-side (`services/packing_list/service.py::_resolve_arrival_warehouse`): an explicit id is tenant-validated; when omitted it defaults to the tenant's `is_default` warehouse. Warehouse CRUD lives on `/v1/warehouses` (payment_release) — see `13_api_payment_release.md`.

### Migration 054 — `tenant_onboarding_request` Table

Platform-scoped lead table (no tenant RLS, like `platform_settings`/`impersonation_session`) backing the shipping-company onboarding queue — see `07_api_tenant_management.md`. A row is a *lead*, not a tenant: it exists before any account, and is linked to the provisioned tenant (and flipped to `provisioned`) only when a platform admin creates the tenant with `onboarding_request_id`.

```sql
CREATE TABLE tenant_onboarding_request (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    company_name        VARCHAR(200) NOT NULL,
    contact_name        VARCHAR(200) NOT NULL,
    contact_email       VARCHAR(320) NOT NULL,
    contact_phone       VARCHAR(40),
    origin_country      VARCHAR(100) NOT NULL DEFAULT 'China',
    destination_country VARCHAR(100) NOT NULL DEFAULT 'Nigeria',
    monthly_volume      VARCHAR(100),
    notes               TEXT,
    status              VARCHAR(20) NOT NULL DEFAULT 'new'
                        CHECK (status IN ('new','contacted','approved','rejected','provisioned')),
    rejection_reason    TEXT,
    reviewed_by         UUID,
    reviewed_at         TIMESTAMPTZ,
    tenant_id           UUID REFERENCES tenant(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_onboarding_request_status ON tenant_onboarding_request(status, created_at DESC);
CREATE INDEX idx_onboarding_request_email ON tenant_onboarding_request(lower(contact_email));
```

`reviewed_by` is a bare UUID (platform admins have no `tenant_user` row — same reasoning as migration 014/037, so no FK). `tenant_id` is `ON DELETE SET NULL` so offboarding a tenant doesn't delete its originating lead.

## Acceptance Criteria

- [x] All 14 tables created with correct schemas
- [x] TEXT[] array types used for carton_tags fields
- [x] CHECK constraints for all status/enum fields match the spec exactly
- [x] UNIQUE constraints: (tenant_id, reference_number) on release_note, (tenant_id, name) on charge_type
- [x] All foreign keys and indexes created
- [x] Migrations are sequentially numbered and run after 001/002
- [x] GDPR fields added to customer and tenant_user (migration 012)
- [x] platform_settings table created (migration 011)
- [x] Field encryption documented (migration 013)
- [x] tenant_config FK issue resolved (migration 014)
- [x] tenant.reactivated_at added for re-onboarding (migration 015)
- [x] tenant_onboarding_request table created (migration 054, platform-scoped, no RLS) — shipping-company onboarding leads; status new/contacted/approved/rejected/provisioned; nullable tenant_id FK (ON DELETE SET NULL); indexes on (status, created_at DESC) and lower(contact_email)
- [x] cbm_dispute.status CHECK includes 'rejected' (migration 016)
- [x] notification_template table created with RLS (migration 024) — per-tenant custom message copy for SMS, WhatsApp, and email
- [x] rate_history table created with RLS (migration 025) — append-only audit trail of rate changes
- [x] notification_log table created with RLS (migration 027) — persists every outbound notification; columns: id, tenant_id, event_type, channel (sms|email|whatsapp), recipient_masked, recipient_name, customer_id, status (queued|sent|delivered|read|failed|**suppressed** — added by migration 064), provider, provider_message_id, gateway_response JSONB, error_detail, retry_of (self-FK), template_data JSONB, created_at, updated_at; indexes on (tenant_id, created_at), status, channel, customer_id, provider_message_id
- [x] `notification_log.locale` VARCHAR(5) added (migration 043). `get_log_for_fallback` had always selected this column so a fallback SMS renders in the recipient's language, but it was never created — every WhatsApp→SMS fallback raised `UndefinedColumn` and no SMS was ever queued. Nullable: rows written before the migration have no recorded locale and `trigger_sms_fallback` coalesces to `en`.
- [x] impersonation_session table created (migration 028, platform-scoped, no RLS) — platform admin support sessions; columns: id, platform_admin_id, target_tenant_id FK, target_user_id (nullable since migration 106), target_role, read_only, started_at, expires_at, ended_at, end_reason; indexes for active session lookup and by admin/tenant
- [x] customer.locale added (migration 029, `VARCHAR(10) NOT NULL DEFAULT 'en'`) — BCP-47 locale forwarded by scheduled jobs (storage_reminders, release_expiry) to `enqueue_notification` so notification Lambdas select the correct template language

- [x] Migration 064 (2026-11-15): `notification_log_status_check` now also allows `suppressed`, recording a message held back by the customer's notification preferences (`shared/notification_consent.py`), with the reason in `error_detail`. The downgrade refuses while any `suppressed` row exists rather than rewrite history. No other schema change in audit Phase 2: `customer.consent_given_at` already existed and now also means "preferences recorded".

## Migration 065 — release note pickup code (2026-11-16)

`release_note` gains `pickup_code_hash VARCHAR(64)` (HMAC-SHA256 hex of the code, keyed by `PICKUP_CODE_PEPPER` and bound to the note id; NULL means the note needs no code), `pickup_code_issued_at TIMESTAMPTZ`, and `pickup_code_failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK (>= 0)`. The plaintext code is never stored. No RLS change (the table's policy covers the new columns). Downgrade drops the three columns. See ADR-008.

## Migration 066 — invoice total floor and partial credits (2026-11-17, audit BE-07)

- `refund_request.credit_applied_ngn DECIMAL(15,2) NOT NULL DEFAULT 0`, `CHECK (>= 0)`: how much of a credit (a refund approved as `credit_next_shipment`) invoices have used. The credit stays `applied_as_credit` until this reaches `COALESCE(amount_approved_ngn, amount_ngn)`, then `processed`. Backfill: credits already `processed` were spent whole under the old rule and are set to their full value.
- `billing.credits_applied_ngn DECIMAL(15,2) NOT NULL DEFAULT 0`, `CHECK (>= 0)`: the credit the invoice absorbed when issued. 0 for invoices issued before this migration (not recorded then).
- `billing` gets `ck_billing_total_not_negative CHECK (total_ngn >= 0)`. It is added `NOT VALID` (enforced at once for new and changed rows) and validated in the same migration **only if no existing invoice has a negative total**. If some do, the migration succeeds, logs how many, and leaves the constraint unvalidated: see `docs/runbook.md`, "Invoices with a negative total".
- The migration reads and backfills as `PLATFORM` (`app.current_tenant_id`), because both tables force row-level security, and restores the setting afterwards.
- No RLS change: no new table. Applied to the local dev database on 2026-11-17; the constraint validated (no negative invoices there).

## Migration 067 — `tenant_offboarding_export` (2026-11-17, audit BE-10)

One row per tenant data export. Columns: `id`, `tenant_id` (FK `tenant` ON DELETE CASCADE), `status` (`pending|running|completed|failed|cancelled`), `requested_by` (platform admin's id; VARCHAR, no FK: platform admins are not `tenant_user` rows), `requested_at`, `started_at`, `completed_at`, `attempts` (≥ 0), `object_key`, `size_bytes` (≥ 0), `sha256`, `row_counts` JSONB, `last_error` (exception type name only), `updated_at`. CHECK: a completed row has `object_key` and `completed_at`. Indexes: open work by `requested_at` (partial), `(tenant_id, requested_at DESC)`, and a partial UNIQUE on `tenant_id` WHERE status is pending or running (one export in flight per tenant; `queue_export` relies on it with `ON CONFLICT … DO NOTHING`). RLS: canonical predicate, ENABLE + FORCE (`05c`). Applied to the local dev database on 2026-11-17.

## Migration 068 — where an invoice's exchange rate came from (2026-11-17, audit BE-11)

- `billing.exchange_rate_source VARCHAR(20)`, `CHECK (IN ('live', 'last_known', 'hardcoded'))`: where `exchange_rate_ngn` came from (`shared.fx_rate.RATE_SOURCE_*`). Invoicing refuses `hardcoded`, so new rows carry `live` or `last_known`.
- `billing.exchange_rate_fetched_at TIMESTAMPTZ`: when that market rate was fetched.
- Both NULL for invoices issued before the migration (nothing recorded it). No backfill, no RLS change. Applied to the local dev database on 2026-11-17 (4 existing invoices, all NULL).

## Migration 069 — upload confirmation (2026-11-19)

- `confirmed_at TIMESTAMPTZ` on `claim_evidence`, `manifest_evidence` and `container_document`: when the client confirmed the upload and its stored size was checked. NULL means presigned but not confirmed; such a row is never listed or downloadable. Existing rows backfilled to `created_at`.
- `container_document.file_size_bytes INTEGER` (the other two already had it), set at confirmation.
- No RLS change: `container_document` keeps its tenant policy; the two evidence tables stay without RLS, scoped through their parent. Applied to the local dev database on 2026-11-19.

## Migration 070 — `billing_credit_application` (2026-11-19)

One row per credit an invoice used: `id`, `tenant_id`, `billing_id` → billing, `refund_request_id` → refund_request (both `ON DELETE RESTRICT`), `amount_ngn DECIMAL(15,2) CHECK (> 0)`, `created_at`, `reversed_at` (set when the invoice is cancelled and the amount returned). Written in `create_invoice`'s transaction; read by `get_credit_applications`; reversed by `cancel_billing`. Indexes on `(tenant_id, billing_id)` and `(tenant_id, refund_request_id)`. Invoices issued before the migration have no rows. In `shared/tenant_data.py` (export and offboarding cleanup). Applied to the local dev database on 2026-11-19.

## Migration 071 — encrypted columns are TEXT (2026-11-19)

`refund_request.account_number` (was VARCHAR(50)), `refund_request.account_name` (VARCHAR(255)) and `pickup_record.id_number` (VARCHAR(100)) are TEXT. `encrypt_field` output is `base64(wrapped key || Fernet token)`, about 264 characters for 10 digits against an in-memory KMS and more against real KMS / Key Vault, so every encrypted write would have failed with `StringDataRightTruncation` in any environment with encryption on (local dev stores plaintext, which hid it). No rewrite of rows. Applied to the local dev database on 2026-11-19.

## Migration 103 — failed support-session starts closed (2026-12-07)

Data only, no schema change. `impersonation_session` rows that have a `reason` (written by the migration-087 code), are still open (`ended_at IS NULL`) and have no `platform_audit_log` `IMPERSONATION_START` row naming them were left by starts that failed after inserting the row (impersonation audit IM-02). Each is closed at its own `started_at` with `end_reason = 'start_failed'`. Older rows without a reason are left alone (before migration 045 the start audit failed silently even for working sessions). Downgrade is a no-op. The start path now signs first and writes the session and its audit row in one transaction, so no new such row can appear.

## Migration 104 — `rate_limit_window` (2026-12-07)

Rate-limit counters for `shared/rate_limit.py` when `RATE_LIMIT_BACKEND=postgres` (impersonation audit IM-18, owner decision IMD-7, ADR-015). Azure runs without Redis, so until this table every limit failed open there.

| Column | Type | Notes |
|---|---|---|
| `key` | TEXT PRIMARY KEY | `{policy}:{first 32 hex of sha256(identifier)}`; 1–200 characters. No email, tracking code or address. |
| `count` | INTEGER NOT NULL | ≥ 0; events in the current window. |
| `window_ends_at` | TIMESTAMPTZ NOT NULL | Indexed (`idx_rate_limit_window_ends`) for the purge. |

One `INSERT … ON CONFLICT (key) DO UPDATE` counts an event and restarts a window that has ended. The daily `data_cleanup` job deletes ended rows (`_purge_rate_limit_windows`). Only the guessing policies are counted here (`RateLimit.postgres`). In `shared/tenant_data.NOT_TENANT_DATA` (no tenant column). RLS: `platform_only`, `FORCE`d; `logistics_app` has `SELECT, INSERT, UPDATE, DELETE`, `TRUNCATE` revoked (`05c`).

## Migration 105 — `support_session_access` (2026-12-07)

What a support (impersonation) session opened, one row per request (impersonation audit IM-09). Written by `shared/support_session.record_access` after each handler; read by `GET /v1/platform/impersonation/{id}/access`.

| Column | Type | Notes |
|---|---|---|
| `id` | BIGSERIAL PRIMARY KEY | Tie-break for rows in the same instant. |
| `session_id` | UUID NOT NULL | FK → `impersonation_session(id)` `ON DELETE CASCADE`. |
| `method` | TEXT NOT NULL | `CHECK` in `GET, HEAD, OPTIONS, POST, PUT, PATCH, DELETE`. |
| `route` | TEXT NOT NULL | 1–300 characters; ids replaced by `{id}`, no query string, so no tracking code, phone or email is stored. |
| `status` | SMALLINT NOT NULL | 100–599. |
| `created_at` | TIMESTAMPTZ NOT NULL | Default `now()`. |

Index `idx_support_session_access_session (session_id, created_at)`. In `shared/tenant_data.NOT_TENANT_DATA` (reached through the session, no tenant column). RLS: `platform_only`, `FORCE`d; `logistics_app` has `SELECT, INSERT` only (append-only: `UPDATE`, `DELETE`, `TRUNCATE` revoked) (`05c`).

## Migration 106 — support sessions borrow no tenant user (2026-12-08)

Impersonation audit Phase 3 (IMD-4 (b), IMD-5 (b), ADR-016). A session reads as a support identity, not one of the tenant's users, and has no token.

- `impersonation_session.target_user_id` drops `NOT NULL`. New sessions leave it NULL; older rows keep the user they borrowed. `target_role` stays `tenant_admin`.
- Data: every live session (`ended_at IS NULL AND expires_at > now()`) is ended with `end_reason = 'session_model_changed'`, and one `IMPERSONATION_END` row per session is written to `platform_audit_log` (`actor_id` NULL; `details` `{session_id, end_reason, started_by}`), because their tokens are no longer accepted.
- Downgrade sets `''` where NULL, then restores `NOT NULL`. Ended sessions stay ended.

## Migration 107 — `dva_unapplied_receipt` (2026-12-08)

Journey audit CU-01 (Phase 0). There is one row per inbound transfer to a customer's DVA that the webhook could not put on an invoice, or for the part of one it could not. Written by `services/payment_release/repository.insert_dva_unapplied_receipt` from `process_dva_webhook_payment` (`13_api_payment_release.md`).

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PRIMARY KEY | `gen_random_uuid()`. |
| `tenant_id` | UUID NOT NULL | FK → `tenant(id)` `ON DELETE CASCADE`. |
| `customer_id` | UUID NOT NULL | FK → `customer(id)` `ON DELETE CASCADE`. |
| `virtual_account_id` | UUID | FK → `customer_virtual_account(id)` `ON DELETE SET NULL`. |
| `gateway_transaction_id` | TEXT NOT NULL | 1–200 characters; the Paystack transaction id. |
| `payment_reference` | TEXT | Paystack reference. |
| `amount_ngn` | NUMERIC(14,2) NOT NULL | `> 0`; what was not applied. |
| `reason` | TEXT NOT NULL | `no_quote`, `invoices_settled` or `invoice_not_payable`. |
| `detail` | TEXT | Non-PII note (e.g. which invoice refused). |
| `status` | TEXT NOT NULL | `open` (default) or `resolved`; `CHECK (status = 'open' OR resolved_at IS NOT NULL)`. |
| `resolved_at`, `resolved_by`, `resolution_note` | | Set by whoever applied or returned the money. |
| `created_at`, `updated_at` | TIMESTAMPTZ NOT NULL | Default `now()`. |

`UNIQUE (tenant_id, gateway_transaction_id)`: a redelivered webhook holds nothing twice. Index `idx_dva_unapplied_receipt_open (tenant_id, status, created_at)`. In `shared/tenant_data.TENANT_TABLES` (exported and deleted with the tenant). RLS in `05c`.

## Migration 108 — unquoted DVA transfers (2026-12-08)

Journey audit Phase 1a, owner decision JD-1.
- `platform_fee_ledger.customer_credit_ngn NUMERIC(14,2)` (NULL or ≥ 0): what the transfer was worth to the customer's invoices, which is the transfer less the fee it carried. It is written at the first delivery, and a redelivery resumes from it. NULL on earlier rows.
- `usage_charge.kind` adds `dva_fee`: one row per tenant and month for that month's `billed_to_tenant` fees (`quantity` = transfers, `unit_price_minor` 0, `amount_minor` = the fees in kobo).
- `dva_unapplied_receipt.reason` adds `no_open_invoice` and `below_fee`. The Phase 0 reasons stay valid for existing rows.
- Downgrade: deletes `dva_fee` charges (invoices keep their line-item copy), maps the new reasons to `no_quote`, and drops the column.

## Migration 110 — the customer's refund choice and billing index (2026-12-08)

Journey audit Phase 1c, owner decision JD-3 (follows migration 109's carryover indexes from Phase 1b).
- `refund_request.customer_choice_at TIMESTAMPTZ NULL`: when the customer chose credit or a bank refund. While it is NULL and the refund is `pending_review`, the refund waits for the customer (`awaiting_customer` in the API). A customer can set it once: `repository.record_customer_choice` updates only `WHERE status = 'pending_review' AND customer_choice_at IS NULL`. A refund the customer files themselves, a staff refund with an explicit choice, or an unquoted DVA surplus credit (JD-1) is stamped at creation.
- `refund_request.settled_billing_ngn NUMERIC(12, 2) NULL`: exact overpayment deduction applied to `billing.amount_paid_ngn` on approval, reversed atomically if an `approved` refund is rejected before disbursement.
- Index `idx_refund_request_tenant_billing` on `refund_request (tenant_id, billing_id) WHERE billing_id IS NOT NULL` backing `GET /v1/refunds?billing_id=...` and overpayment cap queries.
- No RLS change: the table's tenant policy covers the columns.
- Downgrade drops the index and both columns.

## Migration 111 — `customer_contact_change` (2026-12-09)

Journey audit Phase 2d, CU-22: a customer's new phone or WhatsApp number waits for a code sent to it (API: `07_api_tenant_management.md`, "Customer phone / WhatsApp change by code").

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | Also the code's hash binding: `contact_change:{id}` |
| `tenant_id` | UUID NOT NULL → `tenant` ON DELETE CASCADE | |
| `customer_id` | UUID NOT NULL → `customer` ON DELETE CASCADE | |
| `field` | TEXT NOT NULL | CHECK `phone` \| `whatsapp` |
| `new_value` | TEXT NOT NULL | The normalised number (4–32 chars). A phone number, so erasure deletes the row |
| `code_hash` | TEXT NOT NULL | 64-char HMAC under `PICKUP_CODE_PEPPER` (`shared.pickup_code`); never the code |
| `expires_at` | TIMESTAMPTZ NOT NULL | Request + 10 minutes |
| `failed_attempts` | INTEGER NOT NULL DEFAULT 0 | Five wrong codes end the change |
| `consumed_at` | TIMESTAMPTZ NULL | Set when applied, or when the code could not be sent |
| `created_at` | TIMESTAMPTZ NOT NULL DEFAULT NOW() | Drives the 60-second resend limit |

- Partial unique index `uq_customer_contact_change_pending` on `(tenant_id, customer_id) WHERE consumed_at IS NULL`: one pending change per customer; a new request deletes the old one first.
- Registered in `shared.tenant_data.TENANT_TABLES` with `code_hash` omitted from tenant exports.
- Downgrade drops the table.

## Migration 112 — claim window and release note validity policies (journey audit Phase 3a, 2026-12-09)

- **`damage_claim.late_reason TEXT`**, `CHECK (late_reason IS NULL OR char_length(btrim(late_reason)) BETWEEN 1 AND 1000)`. Why staff accepted a claim after the tenant's claim window (CU-13, JD-5 A); `NULL` means the claim was on time. Customers never see it.
- **`tenant_policy_history.policy_key`** CHECK (`tenant_policy_history_policy_key_check`, from migration 079) also allows `claims` and `release_note`. Their defaults live in `shared.tenant_policies.POLICY_DEFAULTS`, so no rows are written.
- No RLS change: both tables keep their tenant policies.
- Downgrade deletes `claims` / `release_note` rows from `tenant_policy_history` and `tenant_config`, restores the five-key CHECK and drops the column.

## Migration 113 — storage allowance on the release note (journey audit Phase 3b, JD-4, 2026-12-10)

`release_note` gains the record of Nigeria office staff letting goods go with storage fees unpaid (`POST /v1/release-notes/{id}/storage-override`, `13_api_payment_release.md`):

- **`storage_override_amount_ngn NUMERIC(14,2)`**, `CHECK (> 0)`: the unpaid storage when the allowance was given. A pickup is allowed while the invoice's unpaid storage is at most this amount.
- **`storage_override_by UUID REFERENCES tenant_user(id)`** and **`storage_override_by_name TEXT`**: who allowed it, with the name kept as it was then (like `credit_granted_by` / `credit_granted_by_name`).
- **`storage_override_reason TEXT`**, `CHECK (char_length(btrim(...)) BETWEEN 1 AND 1000)`.
- **`storage_override_at TIMESTAMPTZ`**.
- **`release_note_storage_override_complete`** CHECK: the amount, reason and time are all set or all `NULL`.
- No RLS or grant change: the table keeps its tenant policy, and `logistics_app` already has `UPDATE` on it. Every allowance is also in `audit_log` (`allow_unpaid_storage_pickup`).
- Downgrade drops the constraint and the five columns.

## Migration 114 — CBM disputes after payment and their outcome (journey audit Phase 3d, 2026-12-11)

- **`cbm_dispute.total_before_ngn NUMERIC(14,2)`, `total_after_ngn NUMERIC(14,2)`**, set together (`CHECK cbm_dispute_totals_together`): the invoice total before and after a `resolved_adjusted` decision, written in the `resolve_dispute_with_adjustment` transaction so the customer's invoice can show what the correction changed (CU-16). `NULL` for disputes decided before this migration and for every other outcome.
- **`cbm_dispute.refund_request_id UUID REFERENCES refund_request(id) ON DELETE SET NULL`**: the `cbm_correction` refund the correction opened when it left the invoice overpaid; `NULL` when it opened none.
- **`tenant_policy_history.policy_key`** CHECK also allows `cbm_dispute` (`paid_window_days`, default 14 in `shared.tenant_policies.POLICY_DEFAULTS`; JD-8). No rows are written.
- No RLS change: `cbm_dispute` keeps its tenant policy.
- Downgrade deletes `cbm_dispute` rows from `tenant_policy_history` and `tenant_config`, restores the seven-key CHECK and drops the columns.

## Migration 116 — Finance Reconciliation, Unapplied DVA Links & Payment Reversals (2026-12-12)

- **`payment_record.reversal_of_payment_id`:** Nullable `UUID REFERENCES payment_record(id) ON DELETE SET NULL` with partial unique index `idx_payment_record_reversal_of (tenant_id, reversal_of_payment_id) WHERE reversal_of_payment_id IS NOT NULL` so reversing entries stay immutable double-entry ledger rows and a payment can never be reversed twice.
- **`payment_reversal_request`:** RLS-enabled (`FORCE ROW LEVEL SECURITY`, registered in `shared/tenant_data.py::TENANT_TABLES`), stores `payment_record_id`, `billing_id`, `amount_ngn > 0`, `reason` (3–1000 chars), `status IN ('pending_approval','approved','rejected')`, `requested_by`, `approved_by`, `approved_at`, `rejection_reason`, `reversing_payment_id`, with partial unique index `idx_payment_reversal_one_open_or_approved` blocking duplicate pending/approved requests for the same payment.
- **`dva_unapplied_receipt`:** Widens `status` CHECK to `('open','allocated','refunded','dismissed','resolved')` (keeping `'open'`/`'resolved'` backward-compatible) and adds `allocated_billing_id`, `allocated_payment_id`, and `refund_request_id` (`ON DELETE SET NULL`).

## Migration 117 — Container Costing (Vendor AP) & Container P&L (2026-12-12)

- **`container_cost`:** RLS-enabled (`FORCE ROW LEVEL SECURITY`, registered in `shared/tenant_data.py::TENANT_TABLES` and `tests/db/conftest.py`), storing per-container vendor expenses across multi-currency (`USD`, `NGN`, `RMB`) with `amount_original > 0`, `fx_rate_to_ngn > 0`, and `amount_ngn > 0`.
- **Columns:** `category` (`ocean_freight`, `china_handling`, `customs_duty`, `clearing_agent`, `port_charges`, `local_haulage`, `demurrage`, `insurance`, `other`), `vendor_name`, `description`, `is_pass_through_duty BOOLEAN DEFAULT FALSE` (statutory customs disbursements excluded from VAT base), `wht_rate_pct NUMERIC(5,2) CHECK (BETWEEN 0 AND 100)`, `status IN ('draft','approved','paid','cancelled')`, `receipt_file_key`, `payment_reference`, `incurred_on`, `paid_at`, and SoD actor columns (`created_by`, `approved_by`, `paid_by`).
- **Indexes:** `idx_container_cost_container (tenant_id, container_id, created_at DESC)` and `idx_container_cost_status (tenant_id, status, created_at DESC)`.

## Migration 118 — Accounting Periods & Credit/Debit Notes (2026-12-12)

- **`accounting_period`:** RLS-enabled (`FORCE ROW LEVEL SECURITY`, registered in `shared/tenant_data.py::TENANT_TABLES`), storing monthly period lock state per tenant with `UNIQUE (tenant_id, period_year, period_month)`, `status IN ('open','closed')`, `closed_by`/`closed_at`/`close_notes`, and admin-only reopen trail (`reopened_by`/`reopened_at`/`reopen_reason`).
- **`credit_debit_note`:** RLS-enabled (`FORCE ROW LEVEL SECURITY`, registered in `shared/tenant_data.py::TENANT_TABLES`), storing sequential Credit Notes and Debit Notes (`UNIQUE (tenant_id, note_number)`, `note_type IN ('credit_note','debit_note')`, `billing_id`, `customer_id`, `amount_ngn > 0`, `reason`, `source_entity_type`, `source_entity_id`, `issued_by`, `issued_at`).
