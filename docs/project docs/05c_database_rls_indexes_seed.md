# Task 05c — Database: Row-Level Security Policies, Indexes & Seed Data

## Objective

Apply PostgreSQL Row-Level Security (RLS) policies on all tenant-scoped tables (the 3rd layer of the 4-layer tenant isolation defense), and create seed data for development.

## Depends On

- Tasks 05a, 05b (all tables exist)

## Deliverables

### File: `migrations/versions/005_rls_policies.py`

Apply RLS to ALL tenant-scoped tables using a loop:

```sql
DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOR tbl IN
        SELECT unnest(ARRAY[
            'customer', 'container', 'manifest', 'packing_list',
            'shipment_tracking', 'billing', 'cbm_dispute', 'damage_claim',
            'missing_item', 'seized_item', 'release_note', 'pickup_record',
            'refund_request', 'storage_fee_log', 'carryover_ledger',
            'charge_type', 'tenant_user', 'tenant_config', 'usage_record',
            'audit_log', 'payment_record'
        ])
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
        -- SELECT/UPDATE/DELETE policy
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I USING (tenant_id = current_setting(''app.current_tenant_id'')::uuid)',
            tbl
        );
        -- INSERT policy
        EXECUTE format(
            'CREATE POLICY tenant_insert ON %I FOR INSERT WITH CHECK (tenant_id = current_setting(''app.current_tenant_id'')::uuid)',
            tbl
        );
    END LOOP;
END $$;
```

**Tables WITHOUT RLS (not tenant-scoped):**
- `tenant` — only accessible by Platform Admin
- `platform_audit_log` — only Platform Admin
- `platform_settings` — platform-wide config, not tenant-scoped (added migration 011)
- `packing_list_item`, `tracking_event`, `claim_evidence`, `claim_resolution`, `misc_charge` — inherit isolation through parent FK JOINs

**Create an application database role for Lambda connections:**
```sql
CREATE ROLE logistics_app LOGIN PASSWORD '...' ;
-- Grant usage on all tables but RLS will filter rows
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO logistics_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO logistics_app;

-- Ensure RLS applies to this role (NOT the table owner)
-- RLS does not apply to superusers or table owners by default
ALTER TABLE customer FORCE ROW LEVEL SECURITY;
-- ... repeat for all tenant-scoped tables
```

### File: `scripts/seed.py`

Create seed data for development with **two test tenants**:

**Tenant A: "Acme Shipping Ltd"**
- subscription_tier: starter
- Users: 1 tenant_admin, 1 china_office_staff, 1 nigeria_office_staff, 1 warehouse_attendant, 2 customers
- Config: dollar_rate=1550, cbm_rate=45, storage_fee enabled
- 2 containers with packing lists, manifests
- Billing records in various payment states — use status values: `unpaid`, `partially_paid`, `paid` (not `draft`/`sent` — changed in migration 006)

**Tenant B: "Global Cargo Co"**
- subscription_tier: business
- Users: 1 tenant_admin, 2 china_office_staff, 1 customer
- Config: dollar_rate=1580, cbm_rate=50, storage_fee disabled
- 1 container with packing lists

**Platform Admin user:** `custom:tenant_id = PLATFORM`

The seed script should:
1. Connect to the database
2. Create tenants (bypassing RLS as superuser)
3. Create tenant users
4. Create tenant configs with default values
5. Create customers, containers, packing lists with items
6. Create manifests and tracking records
7. Create billing records
8. Print summary of created data

### File: `scripts/onboard_tenant.py`

CLI script for manual tenant onboarding:
```bash
python scripts/onboard_tenant.py \
  --company-name "New Shipping Co" \
  --email "admin@newshipping.com" \
  --tier starter
```

Steps:
1. Insert tenant record in DB
2. Create Cognito user with `custom:tenant_id`
3. Create tenant_user record
4. Insert default tenant_config records
5. Print tenant_id and temporary password

## Acceptance Criteria

- [x] RLS enabled on all tenant-scoped tables (25 as of migration 041: +container_document migration 022, +notification_template migration 024, +rate_history migration 025, +warehouse migration 041)
- [x] Both SELECT and INSERT policies created
- [x] `FORCE ROW LEVEL SECURITY` applied so RLS works for table owner too — **true only of migration 005's 21 core tables until migration 058**; the four later tables were `ENABLE`-only, see the audit below
- [x] Application role `logistics_app` created with appropriate grants — and **the application connects as it** since migration 060 (2026-11-08); see the switchover section below
- [x] Seed data creates 2 tenants with realistic data
- [x] Seed data uses correct billing status values (`unpaid`, `partially_paid`, `paid` — not `draft`/`sent`)
- [x] Seed data includes data in various states (draft packing lists, approved ones, paid/unpaid billing)
- [x] Cross-tenant query test: connecting as a non-owner role with Tenant A's ID returns zero Tenant B rows — **added 2026-11-03** (`tests/tenant_isolation/test_rls_enforcement.py`); this box was previously ticked with no such test in the repo
- [x] `onboard_tenant.py` creates all required records


---

## RLS audit, 2026-11-03 — what was actually enforced

Prompted by noticing that four policies referenced a session variable nothing
sets. The audit found **three** separate defects, two of which were hiding each
other.

### 1. Four policies could never match a row

`container_document` (022), `notification_template` (024), `rate_history` (025)
and `warehouse` (041) were each written as:

```sql
USING (tenant_id::text = current_setting('app.tenant_id', TRUE))
```

`shared/db.py::_set_tenant` sets **`app.current_tenant_id`**. So
`current_setting('app.tenant_id', TRUE)` returns NULL, `tenant_id::text = NULL`
evaluates to NULL, and NULL is not TRUE — the policy denies every row.

### 2. …and none of the four was `FORCE`d, which hid defect 1

Migration 005 runs `FORCE ROW LEVEL SECURITY` on its 21 tables. The four later
migrations ran only `ENABLE`. Postgres exempts a table's **owner** from
non-forced RLS, and the application connects as the owner — so the broken
policies were simply never evaluated.

**The two defects masked each other**, which is why this survived four
migrations and a ticked acceptance criterion. Correcting only the setting name
would have changed nothing observable; adding only `FORCE` would have taken
those four tables offline (zero rows). Migration **058** fixes both together.

### 3. The `PLATFORM` sentinel is incompatible with the core policies

`_set_tenant` sets the literal string `'PLATFORM'`
(`shared/tenant_context.PLATFORM_TENANT_ID`) for deliberate cross-tenant reads —
public shipment tracking, `find_user_across_tenants`, activation lookups,
`resolve_identity_from_db`. Migration 005's policies read:

```sql
USING (tenant_id = current_setting('app.current_tenant_id')::uuid)
```

`'PLATFORM'::uuid` **raises** (`invalid input syntax for type uuid`) rather than
returning false. So those policies cannot coexist with the PLATFORM access
pattern as written.

Migration 058's replacements compare `tenant_id::text` against the raw setting
with an explicit PLATFORM branch, and `current_setting(..., TRUE)` so an
unscoped connection is denied rather than erroring.

### What this means for the four-layer model

> **Layer 3 is not currently providing isolation in the deployed environments,
> and migration 058 does not by itself change that.**

The evidence is defect 3 above: `resolve_identity_from_db` reads `tenant_user` —
one of migration 005's **FORCE'd** tables — under PLATFORM scope, and succeeds
in dev. Under enforced RLS that query would have raised on `'PLATFORM'::uuid`.
It does not, so the connecting role is bypassing RLS: on Azure Flexible Server
the provisioned administrator both owns the tables and carries elevated
attributes.

Tenant isolation today therefore rests on **layer 2** — every repository
function passing `tenant_id` — which is real but is a single layer, not the
documented defence in depth.

### Migration 059 — every prerequisite except the credential

Auditing beyond the four tables showed the problem was not confined to them.
**No table in the schema had a policy compatible with how the application
connects.** Three incompatible styles had accumulated:

| Migrations | Predicate | Under enforced RLS |
|---|---|---|
| 005 (21 core), 027, 039 | `tenant_id = current_setting(...)::uuid` | **raises** — `'PLATFORM'::uuid` is invalid |
| 022, 024, 025, 041 | `current_setting('app.tenant_id', TRUE)` | denies every row (fixed in 058) |
| 042, 044, 046, 048, 051, 055 | correct name, no PLATFORM branch | denies every platform-scoped read |

Migration **059** normalises all of them onto one canonical predicate and sets
`FORCE` on each:

```sql
current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
OR tenant_id::text = current_setting('app.current_tenant_id', TRUE)
```

It is **catalog-driven** — every `public` table with RLS enabled *and* a
`tenant_id` column — rather than a hardcoded list, because a hardcoded list is
precisely how four tables drifted onto a broken predicate. Tables with no
`tenant_id` (`tenant`, `platform_settings`, `platform_audit_log`,
`tenant_onboarding_request`) are platform-scoped by design and left alone. The
migration raises if it matches zero tables, so it cannot report success after
silently doing nothing.

059 also closes two things that would have broken the switchover:

- **Stale grants.** 005's `GRANT ... ON ALL TABLES IN SCHEMA public` applied only
  to tables existing at that moment. Every table from 022 onward had **no grant**,
  so switching the app onto `logistics_app` would have failed with "permission
  denied" on whichever newer table it touched first. 059 re-grants and adds
  `ALTER DEFAULT PRIVILEGES`, so tables created by future migrations are covered
  without anyone remembering.
- **A login role with a committed password.** 005 created `logistics_app` with the
  literal `'CHANGE_ME_IN_SECRETS_MANAGER'` and nothing ever connected as it. 059
  strips `LOGIN`. Granting it back with a real credential belongs to the
  switchover, not to version control.

None of this changes observable behaviour while the application still connects on
a role that bypasses RLS. It makes enforcement *possible*.

### ~~What is left: the switchover~~ Done — migration 060, 2026-11-08

Both halves are in place:

1. **The credential** — migration `060_app_role_login.py` runs
   `ALTER ROLE logistics_app LOGIN PASSWORD …` from `APP_DB_PASSWORD`, and
   asserts `NOBYPASSRLS` while it is there. The password is bound as a
   parameter into a transaction-local `SET` and quoted inside the DO block with
   `format('%L', …)`, so it is never interpolated into SQL by Python.
   **Unset is not an error**: the migration logs a notice and leaves the role
   NOLOGIN, so an environment whose secret is not provisioned still migrates
   rather than blocking its own deploy.
2. **The cutover, in two phases.** Phase 1 (done) provisions the credential
   everywhere: the Secrets Manager secret and the RDS Proxy's second `auth`
   block on AWS, the Key Vault secret on Azure, and `APP_DB_PASSWORD` for both
   migrate jobs so 060 actually sets the role's password. **No environment is
   repointed yet** — `DATABASE_USER` still names the owner. Phase 2 flips it.

   The split is not caution for its own sake. Changing `DATABASE_USER` takes
   effect the moment infrastructure applies, but migrations run *later* in the
   deploy: Azure is `apply → build → migrate → roll`, and on AWS the env flip
   and the migration are in **separate pipelines** altogether (`terraform.yml`
   vs `deploy.yml`). Bundling the flip with the provisioning would therefore
   start the application on a role that has no password yet — an outage lasting
   as long as the build plus migration on Azure, and open-ended on AWS, where a
   Terraform apply alone contains no migration step at all.

   Without the proxy's second auth block the proxy rejects the user outright,
   and the failure looks like a bad password rather than a missing entry.

**Migrations keep running as the owner**, by design rather than omission: DDL
cannot be run by a role holding only DML. The migrate Lambda therefore stays on
`postgres` and additionally reads the app secret, because 060 is what sets the
app role's password. Locally and in CI the same split is expressed as
`DATABASE_ADMIN_USER` / `DATABASE_ADMIN_PASSWORD`, resolved by
`shared/db_credentials.py` with a fallback to `DATABASE_*` so an environment
that has not been cut over behaves exactly as before.

#### What this actually changed, stated precisely

Measured on the local stack before and after:

| connection | rows visible in `billing` | distinct tenants |
|---|---|---|
| `postgres`, scoped to tenant 1 | 4 | **2 — leaked** |
| `logistics_app`, scoped to tenant 1 | 3 | 1 |
| `logistics_app`, scoped to tenant 2 | 1 | 1 |
| `logistics_app`, no tenant set | 0 | — (fails closed) |
| `logistics_app`, `PLATFORM` | 4 | 2 (deliberate, still works) |

**The leak was local, not production.** `FORCE ROW LEVEL SECURITY` makes the
table *owner* subject to its policies; only `BYPASSRLS` defeats them. The local
Docker superuser has `BYPASSRLS`, so RLS was inert there and in CI. A managed
RDS master user does not get `BYPASSRLS`, so with 059's `FORCE` applied the
predicate should already have been engaging in AWS — that part is **documented
RDS behaviour, not verified against the live cluster**, so treat it as the
likely rather than the confirmed prior state.

What the switchover buys, then, is less "turning isolation on in production" and
more:

- **Local and CI now match production**, so layer 3 is finally exercisable at
  all — CI runs the isolation suite as the real app credential.
- **Least privilege that does not depend on a coincidence.** The app can no
  longer run DDL (asserted by a test), cannot read the master secret (IAM), and
  does not rely on "the master user happens not to have BYPASSRLS".

#### Not done: Azure — and Azure is the cloud that actually deploys

`infrastructure/azure` still points the container app at
`module.postgres.administrator_login`. Azure has its own `migrate` Container App
Job, so the same owner/app split applies cleanly.

**`vars.DEPLOY_CLOUD` is `azure`.** Every AWS deploy job is gated on
`DEPLOY_CLOUD != 'azure'`, and AWS also deploys only on a version tag, so the
AWS configuration is staged in `main` and not applied. Azure is the cloud that
actually runs — which is why phase 1 now covers both, and why phase 2 will need
to be done per cloud.

What this means in practice:

- **Local and CI** enforce RLS for real. That is the part of this work that is
  in effect, and it is the part that makes tenant-isolation bugs visible before
  they reach production.
- **Azure's live behaviour is unchanged.** Migration 060 runs there and
  correctly no-ops, because the Azure migrate job has no `APP_DB_SECRET_ARN`.
  That no-op path was built so an unprovisioned environment would not block its
  own deploy; it is doing exactly that.
- **Azure's outstanding gap is least privilege, not isolation.** An Azure
  Flexible Server admin login is not a superuser and so has no `BYPASSRLS`,
  which means 059's `FORCE` should already be enforcing tenant isolation there.
  Unverified against the live server — the same caveat as the AWS claim above.

Tracked as master plan 7.158.

Do **not** reorder any of this before 059 is applied: switching the role first
makes every platform-scoped read raise, which takes out public tracking,
activation and sign-in simultaneously.

**Verification already in place.** The RLS test suite is catalog-driven too: it
asserts every tenant-scoped table is `FORCE`d, that no policy casts to `::uuid`
or references `app.tenant_id`, that each carries a PLATFORM branch, and — as an
unprivileged probe role — that a tenant sees only its own rows, that PLATFORM
scope still crosses tenants, that an unscoped connection sees nothing, and that
`WITH CHECK` blocks a cross-tenant write. A future migration adding a table with
a non-canonical policy fails CI.

## `tenant_offboarding_export` (migration 067, 2026-11-17)

Created with the canonical policy (`app.current_tenant_id` = `PLATFORM` or the row's `tenant_id`), ENABLE and FORCE, like `tenant_counter` (062). Only platform code touches it (PLATFORM scope); a tenant-scoped connection sees only its own rows. DML grants come from 059's default privileges.

## `billing_credit_application` (migration 070, 2026-11-19)

Canonical `tenant_isolation` policy (`FOR ALL`, PLATFORM-aware, USING and WITH CHECK) and `FORCE ROW LEVEL SECURITY`, as in 059. Covered by the default privileges from 059. DB test: another tenant reads no rows.

## `claim_resolution` RLS & Ledger/Banner Invariants (migration 072, 2026-11-23)

- `claim_resolution`: enabled and forced RLS with the canonical PLATFORM-aware `tenant_isolation` policy (`FOR ALL`, USING and WITH CHECK). Migration 059's catalog loop (`WHERE c.relrowsecurity`) had skipped `claim_resolution` because RLS was not enabled when the table was created.
- `cbm_dispute.sla_breached_at`: nullable `TIMESTAMPTZ` stamped atomically by `services/scheduled/sla_check.py` so 24h unacknowledged SLA breaches are logged and notified once per dispute.
- `misc_charge.ck_misc_charge_amount_positive`: `CHECK (amount_ngn > 0) NOT VALID`.
- `uq_staff_notification_active_banner_per_role`: partial unique index on `staff_notification (tenant_id, target_role) WHERE banner_active = TRUE AND target_role IS NOT NULL`.
- `uq_carryover_active_per_source_billing`: partial unique index on `carryover_ledger (tenant_id, source_billing_id) WHERE status IN ('outstanding', 'applied')`.

## `platform_audit_log` is append-only for the app role (migration 075, 2026-11-28)

`logistics_app` may `SELECT` and `INSERT` on `platform_audit_log`, nothing more: `UPDATE` was revoked in migration 074 and `DELETE` in 075. The only change it can make is through `anonymise_platform_audit_for_tenant(uuid)`, a `SECURITY DEFINER` function owned by the migrating role. The function blanks `target_tenant_id` and `details` on one tenant's rows when the 90-day cleanup deletes that tenant, refuses to run unless `app.current_tenant_id` is `PLATFORM`, and cannot be executed by `PUBLIC`. Owner-run scripts such as `scripts/purge_tenant.py` are unaffected.

## `platform_user` and `platform_approval` (migration 076, 2026-11-28)

Both are `ENABLE` + `FORCE ROW LEVEL SECURITY` with the `platform_only` policy (`app.current_tenant_id = 'PLATFORM'` for `USING` and `WITH CHECK`), like `platform_audit_log`. `logistics_app` has `SELECT, INSERT, UPDATE`; `DELETE` is revoked explicitly, since the default privileges from 059 would otherwise grant it. A tenant-scoped request can neither read the directory nor see an approval. The seed (`scripts/seed.py`) inserts the local owner and a second admin.

## `tenant_metrics_daily` and `job_run` (migration 078, 2026-11-28)

`tenant_metrics_daily` has the `tenant_or_platform` policy (the tenant's own rows, or every row in the `PLATFORM` scope); `job_run` has `platform_only`. Both are `FORCE`d. `logistics_app` has full DML on both: the metrics are upserted hourly and `job_run` is pruned after 180 days. Neither holds a name, email or phone number.

## `tenant_health` (migration 083, 2026-11-28)

`tenant_or_platform` policy, `FORCE`d, like `tenant_metrics_daily`; `logistics_app` has full DML (upserted hourly). Scores and factor labels only.

## `tenant_suspension`, `tenant_note`, `tenant_contact` (migration 084, 2026-11-29)

`platform_only` policy on all three, `FORCE`d: a tenant scope reads nothing (checked in `tests/db/test_tenant_support_tables.py`). `logistics_app` gets `SELECT, INSERT, UPDATE` on `tenant_suspension` with **`DELETE` revoked** (suspension history is closed, never removed) and full DML on `tenant_note` and `tenant_contact`. Rows go with the tenant by `ON DELETE CASCADE`.

## `notification_delivery_daily` and `job_run` (migration 085, 2026-11-29)

`notification_delivery_daily`: `platform_only` policy, `FORCE`d; `logistics_app` has full DML (a refresh upserts and deletes). The counts are read from `notification_log` in each tenant's own scope and written in the `PLATFORM` scope, so the platform never reads message rows; a tenant scope reads nothing from the new table (`tests/db/test_operations.py`). Index `(metric_date)` serves the Delivery view's window. `job_run` keeps its `platform_only` policy; the new partial index `idx_job_run_open (job) WHERE status IN ('queued','running')` serves the "already running" check.

## Maintenance windows and announcements (migration 086, 2026-11-29)

`maintenance_window` and `platform_announcement`: `platform_only`, `FORCE`d; `logistics_app` gets `SELECT, INSERT, UPDATE` (no `DELETE`: windows are cancelled and announcements withdrawn, never removed). A tenant reads its notices through the platform scope, filtered in SQL to its own tenant id and plan, so the targeting of other tenants never reaches it. `platform_announcement_read`: the canonical `tenant_or_platform` predicate (migration 059's, which `tests/tenant_isolation/test_rls_enforcement.py` requires of every tenant-scoped table) for reads and writes; the code writes a read only in the reading admin's own tenant scope, and another tenant's scope cannot write it (`tests/db/test_maintenance_announcements.py`); `logistics_app` gets `SELECT, INSERT`. The exclusion constraint on `maintenance_window` uses the built-in range GiST operator class (no extension).

## `impersonation_session` (migration 087, 2026-11-29)

No policy change: still `platform_only` (migration 074). The new partial index `idx_impersonation_session_live` serves the console's live-sessions list; the per-request live check reads by primary key. The lookup (Phase 3c) reads `tenant_user`, `customer`, `shipment_tracking`, `billing` and `release_note` in the `PLATFORM` scope through their canonical `tenant_or_platform` policies and returns only tenant ids.

## Plans, subscriptions and invoices (migration 088, 2026-12-01)

`plan_version`: `platform_only`, `FORCE`d (the tenant Plan page reads the catalogue in the `PLATFORM` scope). `tenant_subscription` and `subscription_invoice`: the canonical `tenant_or_platform` predicate in `USING` and `WITH CHECK`, `FORCE`d; the tenant reads its own invoices in its own scope, and only the platform writes. `logistics_app` gets `SELECT, INSERT, UPDATE` on all three (no `DELETE`: versions are retired, subscriptions cancelled, invoices voided. ~~Correct as written~~ **Ground-truth gap, fixed in migration 093:** the default privileges of migration 059 had granted `DELETE` anyway; 093 revokes it) and `USAGE` on `subscription_invoice_number_seq`. Rows of the two tenant tables cascade with the tenant.


## Overrides register and feature flags (migration 092, 2026-12-01)

`feature_flag`: `platform_only`, `FORCE`d (flags are evaluated in the `PLATFORM` scope by `shared/feature_flags`; tenants get only the keys that are on, through `GET /v1/tenants/me/features`). `tenant_limit_override` and `feature_flag_tenant`: the canonical `tenant_or_platform` predicate in `USING` and `WITH CHECK`, `FORCE`d; only the platform writes. `logistics_app` gets `SELECT, INSERT, UPDATE` on `tenant_limit_override`, and `DELETE`/`TRUNCATE` are **revoked** (the schema's default privileges from migration 059 would otherwise give them; overrides lapse, are removed or replaced, and stay as history; tenant deletion still removes them by foreign-key cascade, which runs as the table owner) and `SELECT, INSERT, UPDATE, DELETE` on the two flag tables (a flag can be deleted; a tenant's own value is cleared by deleting its row). Checked by `tests/tenant_isolation/test_rls_enforcement.py`.

## Security events (migration 093, 2026-12-01)

`security_event`: `platform_only`, `FORCE`d; written only in the `PLATFORM` scope by `shared/security_events`. `logistics_app` may `SELECT` and `INSERT`; `UPDATE`, `DELETE` and `TRUNCATE` are revoked, so the app cannot rewrite or erase its own security log. Old rows go only through `purge_security_events(days)`, a `SECURITY DEFINER` function that refuses fewer than 30 days (the daily cleanup keeps 180). **Default privileges:** migration 059's `ALTER DEFAULT PRIVILEGES` give `logistics_app` every privilege on each new table, so a migration that means to withhold one must `REVOKE` it; a `GRANT` of fewer privileges does nothing. 093 applies this to `security_event` and to 088's three commercial tables, and 092 to `tenant_limit_override`.

## The onboarding pipeline (migration 094, 2026-12-01)

`onboarding_request_stage` and `onboarding_request_note` have no tenant column: `platform_only`, `FORCE`d. `logistics_app`: `SELECT, INSERT, UPDATE` on stages (the trigger closes the open one) with `DELETE`/`TRUNCATE` revoked; `SELECT, INSERT` on notes with `UPDATE`/`DELETE`/`TRUNCATE` revoked (append-only). Both go with their lead by cascade.

## Default notification templates (migration 095, 2026-12-01)

`platform_notification_template` has no tenant column: `platform_only`, `FORCE`d; read in the `PLATFORM` scope by the sender (`shared/notifications`) and the editors. `logistics_app`: `SELECT, INSERT, UPDATE, DELETE` (deleting a row resets a default to the built-in text), `TRUNCATE` revoked.

## Rate-limit counters (migration 104, 2026-12-07)

`rate_limit_window` has no tenant column: `platform_only`, `FORCE`d; read and written in the `PLATFORM` scope by `shared/rate_limit._PostgresWindows` only. `logistics_app`: `SELECT, INSERT, UPDATE, DELETE` (a success clears its counter; the daily cleanup deletes ended windows), `TRUNCATE` revoked. Index `idx_rate_limit_window_ends (window_ends_at)` serves the purge; lookups use the primary key.

## Support session access (migration 105, 2026-12-07)

`support_session_access` has no tenant column: `platform_only`, `FORCE`d; written and read in the `PLATFORM` scope by `shared/support_session.record_access` / `list_access` only. `logistics_app`: `SELECT, INSERT` and the sequence's `USAGE`; `UPDATE`, `DELETE` and `TRUNCATE` revoked, so the record is append-only for the app (rows go only with their session, `ON DELETE CASCADE`). Index `idx_support_session_access_session (session_id, created_at)` serves the per-session list.

## Support sessions borrow no tenant user (migration 106, 2026-12-08)

No policy change: `impersonation_session` stays `platform_only`. A session's tenant requests run under the tenant's RLS scope as before, with user `00000000-0000-4000-8000-00000000c0de` (`shared/support_session.SUPPORT_USER_ID`), which has no `tenant_user` row; nothing in RLS keys on the user.

## DVA unapplied receipts (migration 107, 2026-12-08)

`dva_unapplied_receipt`: tenant isolation, `FORCE`d, the same `tenant_isolation` policy as `customer_virtual_account` (the tenant's own rows, or the `PLATFORM` scope). `logistics_app`: `SELECT, INSERT, UPDATE, DELETE` (`DELETE` is required by 90-day tenant offboarding cleanup in `data_cleanup._delete_tenant`, which deletes every table in `TENANT_TABLES` as `logistics_app`); `TRUNCATE` revoked.

## Unquoted DVA transfers (migration 108, 2026-12-08)

No policy change. `platform_fee_ledger` stays `platform_only`, and `usage_charge` and `dva_unapplied_receipt` keep their policies; only columns and CHECK constraints change. `close_dva_fees` writes `usage_charge` in the `PLATFORM` scope, as the overage close does.

## Customer contact changes (migration 111, 2026-12-09)

`customer_contact_change`: tenant isolation, `FORCE`d, the same `tenant_isolation` policy as `dva_unapplied_receipt` (the tenant's own rows, or the `PLATFORM` scope). `logistics_app`: `SELECT, INSERT, UPDATE, DELETE` (`DELETE` for the replace-on-request, GDPR erasure, customer merge and 90-day offboarding cleanup); `TRUNCATE` revoked. `tests/db/test_customer_contact_change.py` checks another tenant reads no rows.
