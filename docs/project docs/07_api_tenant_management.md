# Task 07 — API Service: Tenant Management + User Provisioning

## Objective

Implement the Tenant Management Lambda service: tenant CRUD, suspension/activation, tenant config, user management (Cognito provisioning), customer CRUD, charge types, dollar rate, and platform dashboard.

## Depends On

- Task 06 (shared layer), Task 03 (models), Task 04b (Cognito)

## Files to Create

```
services/tenant_management/
├── handler.py        # Lambda entry, route dispatch
├── service.py        # Business logic
├── repository.py     # All SQL queries
└── models.py         # Already defined in Task 03
```
(`cognito_client.py` was removed — see the portability note below.)

**Cloud-portability (2026-10-05, ADR-004 Phase 1 done):** the former `cognito_client.py`
is now the AWS adapter `shared/providers/aws/cognito.py` (`CognitoIdentityProvider`,
byte-identical) behind the `IdentityProvider` port; `service.py` calls
`get_identity_provider()` instead of `get_cognito_client()`. This is the **management**
side of identity only. The **authN** side (the authorizer's JWT/JWKS verification + the
`custom:tenant_id`/`cognito:groups`/`custom:role` claim shape, plus token refresh and the
GDPR user-purge) is still Cognito-specific — that's ADR-004 phases 2–5 (claim mapping +
Entra adapter + user migration), scoped in `docs/adr/004-cognito-to-entra-portability.md`.

## API Routes Handled

### Platform Admin Endpoints
| Method | Path | Handler | Roles |
|---|---|---|---|
| POST | `/v1/platform/tenants` | Create tenant + initial admin. Optional `trial_days` (1–365, Phase 4b) starts the subscription as a trial ending that many days from now; omitted, it is paid from the start | platform_admin |
| GET | `/v1/platform/tenants` | List tenants, one page at a time: `?status=&tier=&q=&cursor=&limit=` (max 100), paginated envelope with `total_count` (2026-11-28, PA-02). Since Phase 4b `?billing=trial\|past_due` (a running trial, an overdue subscription invoice) and each row has `subscription_status`, `trial_ends_at`, `overdue_invoices`; the CSV export has the same three columns | platform_admin |
| GET | `/v1/platform/tenants/{id}` | Get tenant detail | platform_admin |
| PATCH | `/v1/platform/tenants/{id}` | Update tenant | platform_admin |
| DELETE | `/v1/platform/tenants/{id}` | Offboard tenant; body `{"reason": "…", "confirm"?: "<slug>"}` (reason 1–2000 chars, stored on the `TENANT_OFFBOARDED` audit row, PA-04). **Since Phase 1:** step-up required, and the answer is a protected-action outcome, not the tenant: 202 `pending_approval` / `scheduled`, or 200 `executed` (sole admin). The offboarding itself (status, queued data export, audit BE-10) runs when approved | tenant_lifecycle + step-up |
| GET | `/v1/platform/tenants/{id}/offboarding-export` | The offboarded tenant's data export: status, size, checksum, rows, attempts, deletion date (2026-11-17) | platform_admin |
| POST | `/v1/platform/tenants/{id}/offboarding-export` | Queue an export when there is none or it gave up (2026-11-17) | platform_admin |
| POST | `/v1/platform/tenants/{id}/offboarding-export/link` | Five-minute download link to the archive; audited (2026-11-17) | platform_admin |
| PATCH | `/v1/platform/tenants/{id}/suspend` | Suspend now, or schedule it. Body `{category, reason, effective_at?, notify_tenant?}` (Phase 2b): `category` `non_payment\|abuse\|security\|tenant_request\|other` (default `other`), `reason` 1–2000 chars (internal), `effective_at` ISO 8601 with a timezone, at most 90 days ahead (a time within a minute of now counts as now), `notify_tenant` default `true`. **Returns `{tenant, suspension}`** (was the tenant row before 2026-11-29). 422 when a suspension is already scheduled | tenant_lifecycle + step-up |
| DELETE | `/v1/platform/tenants/{id}/suspension` | Cancel the scheduled suspension before it starts; returns the cancelled suspension; 404 when none is scheduled (Phase 2b) | tenant_lifecycle |
| GET | `/v1/platform/tenants/{id}/suspensions` | The tenant's suspensions, newest first (up to 20), with requester and ender names (Phase 2b) | read |
| PATCH | `/v1/platform/tenants/{id}/activate` | Lift suspension (suspended→active); ends the open suspension as `lifted` | tenant_lifecycle |
| PATCH | `/v1/platform/tenants/{id}/reactivate` | Re-onboard offboarded tenant (offboarded→active) | platform_admin |
| GET | `/v1/platform/dashboard` | Cross-tenant metrics | platform_admin |
| GET | `/v1/platform/audit-log` | Platform audit log; each row carries `target_tenant_name`. Since Phase 5a: `?tenant_id=&action=&actor=<platform_user id>&date_from=&date_to=` (inclusive) `&q=` (2–100 chars; searches action, details, tenant name and request id); rows carry `actor_name`, `actor_role`, `before_state`, `after_state`, `request_id` | read |
| GET | `/v1/platform/audit-log/export` | The audit log for the same filters as CSV (up to 10,000 rows, newest first; formula cells neutralised). The export is itself audited (`PLATFORM_AUDIT_EXPORTED`) (Phase 5a) | read |
| GET | `/v1/platform/security-events` | Security events, newest first, paginated: `?kind=&tenant_id=&date_from=&date_to=&ip=`. Each `{id, occurred_at, kind, tenant_id, tenant_name, actor_ref, actor_name, ip_address, request_id, detail}` (Phase 5a) | read |
| GET | `/v1/platform/security-events/summary` | `{kinds: [{kind, last_24h, last_7d}], top_rate_limited_addresses: [{ip_address, events}]}` (Phase 5a) | read |
| POST | `/v1/platform/tenants/{id}/impersonate` | Start 30-min read-only impersonation session. Since Phase 3c the body is **required**: `{reason, ticket_ref?}` (`reason` 1–500, `ticket_ref` ≤ 100); 422 without a reason (wire change). Since 2026-12-07 also needs header `X-Step-Up-Token` (403 `STEP_UP_REQUIRED` without it; impersonation audit IM-04), and its response is never kept for idempotent replay (IM-14). Since 2026-12-07 (Phase 2, IM-13) the response also carries `tenant_name` and `started_by_name` for the banner. **Since 2026-12-08 (Phase 3, wire change):** no token; the response is `{session_id, expires_at, target_tenant_id, read_only, tenant_name, started_by_name}` (`token`, `target_user_id`, `target_user_name` gone). The admin then sends their own token plus `X-Support-Session: {session_id}` on tenant requests. 422 `SUPPORT_SESSIONS_UNAVAILABLE` on AWS (IMD-6), 422 `NO_PLATFORM_DIRECTORY_ENTRY` for a caller missing from the platform directory, 422 `TENANT_NOT_ACTIVE`; `NO_TENANT_ADMIN` is gone (IMD-5) | support |
| DELETE | `/v1/platform/impersonation/{session_id}` | End impersonation session. Since Phase 3c **any** platform admin may end anyone's (`ended_by` recorded), and the session is refused from its next request (401 `SUPPORT_SESSION_ENDED` since Phase 3). Since 2026-12-07 (Phase 2, IM-13) optional query `reason=manual|abandoned` (default `manual`; anything else 422): the SPA sends `abandoned` for a session a reload left open. A non-UUID id is 404 | read (every role) |
| GET | `/v1/platform/impersonation` | Support sessions across every tenant. Query `active` (default `true`: live only; `false`: the latest `limit`, default 100, max 200). Each `{id, target_tenant_id, tenant_name, tenant_slug, admin_name, reason, ticket_ref, started_at, expires_at, ended_at, end_reason, ended_by_name, read_only, active}` (Phase 3c) | read |
| GET | `/v1/platform/impersonation/{session_id}/access` | What a support session opened, oldest first (500 at most): `[{method, route, status, created_at}]`; `route` is templated (ids become `{id}`, no query string). Empty for a session with no requests; non-UUID id 404 (impersonation audit Phase 2, IM-09, 2026-12-07) | read |
| GET | `/v1/platform/lookup` | Which tenant holds an exact email (sign-in or customer record), tracking code, invoice number or release-note reference. Query `q` (3–254). `{query_kind: email\|reference, matches: [{tenant_id, company_name, slug, status, record_types}]}`; never the record. 60 per admin per hour; audited masked (Phase 3c) | support |
| GET | `/v1/platform/onboarding-requests` | List shipping-company onboarding leads; `?status=` filters (`new\|contacted\|approved\|rejected\|provisioned`; anything else 422 since Phase 5b). Since Phase 5b each lead carries `owner_id`, `owner_name`, `next_step`, `stage_changed_at`, `hours_in_stage`, `provisioned_at`, `notes_count`, `last_note_at` | read |
| GET | `/v1/platform/onboarding-requests/{id}` | One lead; since Phase 5b with `team_notes` (newest first; `notes` stays the lead's own message) and `stages` (`{status, entered_at, left_at}`, oldest first). A non-UUID id is 404 | read |
| GET | `/v1/platform/onboarding-requests/pipeline` | Open leads per stage (`open`, `unowned`, `median_days_in_stage`, `median_days_spent`), and for leads received in 90 days `received`, `provisioned`, `rejected`, `conversion_rate` (provisioned over decided), `median_days_to_provision` (Phase 5b) | read |
| GET/POST | `/v1/platform/onboarding-requests/{id}/notes` | The team's notes; POST `{body}` (1–2000) adds one (append-only), returns `{request_id, team_notes}` 201 (Phase 5b) | read / support |
| PATCH | `/v1/platform/onboarding-requests/{id}` | Update lead status (`{status, rejection_reason?}`) — mark contacted / approve / reject. Since Phase 5b (`UpdateOnboardingRequest`) also `owner_id` (an active platform admin, or null) and `next_step` (≤ 300, null clears); only what is sent changes; returns the lead in full | support |
| GET | `/v1/platform/data-requests` | Customer exports and erasures, tenant exports and tenant deletions across tenants, newest first (500 at most): `?kind=customer_export\|customer_erasure\|tenant_export\|tenant_deletion&tenant_id=&date_from=&date_to=`. Returns `{requests, counts (per kind, ignoring the kind filter), limit}` (Phase 5b) | read |
| GET | `/v1/platform/me` | The caller's directory row and `permissions` (Phase 1). Since 2026-12-08 (impersonation audit Phase 3, IMD-6) also `support_sessions_available` (false on AWS; the console hides "Impersonate") | read |
| GET | `/v1/platform/overview` | The Overview in one call: `kpis`, `attention` (every rule with `count` and the console `link` behind it; `failed_jobs` lists the jobs), 90 days of `trends` (Phase 2a) | read |
| GET | `/v1/platform/metrics` | `?metric=&days=&tenant_id=`: one `tenant_metrics_daily` column per day, summed or for one tenant; `days` 1–365 (default 90); unknown metric 422 (Phase 2a) | read |
| GET | `/v1/platform/tenants/export` | The tenant list's rows for the same filters as CSV (up to 5,000; `text/csv`, `Content-Disposition: attachment`; spreadsheet formulas neutralised by `shared/csv_safety.py`) (Phase 2a) | read |
| GET | `/v1/platform/tenants/{id}/summary` | Tenant 360 header and Overview in one call: `tenant`, `health` (score, band, factors), `usage`, `primary_contact`, open `suspension`, `open_issues`, lifecycle `timeline` (25), `counts` (Phase 2b) | read |
| GET | `/v1/platform/tenants/{id}/impersonation-sessions` | The tenant's support sessions, newest first (50), with the admin's name and `active` (Phase 2b) | read |
| GET | `/v1/platform/tenants/{id}/notes` | Internal notes, pinned first then newest (Phase 2b) | read |
| POST | `/v1/platform/tenants/{id}/notes` | `{body (1–5000), pinned?}` → 201 + `Location` (Phase 2b) | support |
| PATCH | `/v1/platform/tenants/{id}/notes/{note_id}` | `{body?, pinned?}`; changing `body` needs the author or an owner (else 403) (Phase 2b) | support |
| DELETE | `/v1/platform/tenants/{id}/notes/{note_id}` | Author or owner only (Phase 2b) | support |
| GET | `/v1/platform/tenants/{id}/contacts` | Contacts, primary first then by name (Phase 2b) | read |
| POST | `/v1/platform/tenants/{id}/contacts` | `{name, role (owner\|billing\|technical\|operations\|other), email?, phone?, is_primary?, notes?}`; an email or a phone is required; `is_primary` unmarks the previous primary (Phase 2b) | support |
| PATCH | `/v1/platform/tenants/{id}/contacts/{contact_id}` | Only the fields sent change; `""` clears `email` / `phone` (422 if neither would remain) (Phase 2b) | support |
| DELETE | `/v1/platform/tenants/{id}/contacts/{contact_id}` | Remove a contact (Phase 2b) | support |
| POST | `/v1/platform/tenants/{id}/users/{user_id}/resend-invite` | Resend a tenant admin's invite. Body `{reason}` (1–500). Tenant admins only (else 422 `NOT_A_TENANT_ADMIN`); active account only. Returns `{user_id, action, done_at, message}` (Phase 2c) | support + step-up |
| POST | `/v1/platform/tenants/{id}/users/{user_id}/reset-password` | Send a tenant admin a password-reset email. Same body, rules and response (Phase 2c) | support + step-up |
| POST | `/v1/platform/tenants/{id}/users/{user_id}/sign-out` | End every session of a tenant admin on every device. Same body and response (Phase 2c) | support + step-up |
| POST | `/v1/platform/tenants/{id}/transfer-admin` | Give a staff member admin rights. Body `{to_user_id, from_user_id?, deactivate_previous?, reason, confirm?}`. Two-person approval (D4): **202** `{outcome: "pending_approval", approval}` while it waits, **200** `{outcome: "executed", approval, result}` for a sole admin who typed the slug in `confirm`. `result` is `{tenant_id, new_admin, previous_admin}`, each `{id, full_name, roles, status}` (no email), `previous_admin.outcome` `role_removed\|deactivated`, or `null`. 422 when the previous admin has no other staff role and `deactivate_previous` is false (Phase 2c) | tenant_lifecycle + step-up + approval |
| GET | `/v1/platform/ops/status` | System status: `{generated_at, window_minutes, overall, cloud: {provider, configured, available}, groups: [{key, label, checks: [{key, label, value, unit, status, detail}]}], providers}`. `status` is `ok\|warning\|critical\|unknown`; ShipX's own checks always, cloud metrics when configured (Phase 3a) | read |
| GET | `/v1/platform/ops/providers` | The provider that sends each channel and whether its keys are set: `[{channel, provider, configured, warning}]`, never a key (Phase 3a) | read |
| GET | `/v1/platform/ops/jobs` | Every scheduled job (`shared/job_catalog.py`): `{jobs: [{name, label, description, schedule, rerunnable, state, last_run, last_success_at, runs_7d, failed_7d, avg_duration_seconds, open_run, pending_approval_id}], trigger_available, stats_days}`; `state` `ok\|failed\|late\|running\|never_run` (Phase 3a) | read |
| GET | `/v1/platform/ops/jobs/{job}/runs` | One job's runs, newest first. Query `limit` (1–100, default 25), `before` (ISO time). `{job, runs, next_before}`; 404 for an unknown job (Phase 3a) | read |
| POST | `/v1/platform/ops/jobs/{job}/run` | An extra run now (`data_cleanup` only). Body `{reason, confirm?}`. Two-person approval (D4): **202** while it waits, **200** `{outcome: "executed", result: {job, run_id, status: "queued"}}` for a sole admin who typed the job name. 422 `JOB_NOT_RERUNNABLE`, `JOB_TRIGGER_UNAVAILABLE`, `JOB_ALREADY_RUNNING`, `JOB_START_FAILED` (Phase 3a) | settings + step-up + approval |
| GET | `/v1/platform/ops/notifications` | Delivery counts. Query `days` (1, 7, 30 or 90; default 7). `{days, since, computed_at, channels, providers, tenants (top 20), reasons (top 10), daily}`; counts only (Phase 3a) | read |
| GET | `/v1/platform/maintenance-windows` | `{windows, past}`: live windows (upcoming, in progress) and the last 20 finished or cancelled; each `{id, starts_at, ends_at, mode, message, status, state, notice_hours, notice_sent_at, created_by_name, ended_by_name, …}`, `state` `upcoming\|in_progress\|finished\|cancelled` (Phase 3b) | read |
| POST | `/v1/platform/maintenance-windows` | Schedule a window. Body `{starts_at, ends_at, mode?, message, notice_hours?, confirm?}` (times with a timezone; `mode` `read_only` default or `full`; at most 72 h; `notice_hours` 0–168, default 24). Two-person approval (D4): **202** while it waits, **200** `{outcome: "executed", result: window}` for a sole admin who typed `maintenance`. 422 `MAINTENANCE_WINDOW_OVERLAP`, `MAINTENANCE_WINDOW_OVER` (Phase 3b) | settings + step-up + approval |
| POST | `/v1/platform/maintenance-windows/{id}/cancel` | Call off a window that has not started; its notice is withdrawn. 422 `MAINTENANCE_WINDOW_NOT_UPCOMING` (Phase 3b) | settings |
| POST | `/v1/platform/maintenance-windows/{id}/end` | End a window in progress now; its notice expires. 422 `MAINTENANCE_WINDOW_NOT_IN_PROGRESS` (Phase 3b) | settings |
| GET | `/v1/platform/announcements` | The newest 50 announcements with `state` (`scheduled\|live\|expired\|withdrawn`), `tenants_targeted`, `admins_targeted`, `reads`, `tenants_read`, `emailed_at`, `emailed_count` (Phase 3b) | read |
| POST | `/v1/platform/announcements` | Publish. Body `{title, body, severity?, audience?, plans?, tenant_ids?, send_email?, starts_at?, expires_at?}`; `audience` `all\|plans\|tenants`. 201 with the announcement; 422 for unknown tenants or a past expiry (Phase 3b) | settings |
| POST | `/v1/platform/announcements/{id}/withdraw` | Take it down. 422 `ANNOUNCEMENT_NOT_PUBLISHED` (Phase 3b) | settings |
| GET | `/v1/tenant/platform-notices` | The tenant admin's live notices from ShipX: `[{id, title, body, severity, starts_at, expires_at, read}]` (never the targeting) (Phase 3b) | tenant_admin |
| POST | `/v1/tenant/platform-notices/{id}/read` | Record that this admin read it (idempotent); 404 when it is not live for this tenant (Phase 3b) | tenant_admin |
| GET | `/v1/status/maintenance` | **Public.** `{current, upcoming}`, each `{mode, message, starts_at, ends_at}` or null: the switch or window in force, and the next window within 7 days. No ids, no tenant data. 120 per address per minute (Phase 3b) | none |
| POST | `/v1/platform/auth/step-up` | Re-authenticate: `{password, mfa_code?}` (Cognito) or `{id_token}` (Entra). Returns `{step_up_token, expires_at}`, good for 5 minutes, sent back as `X-Step-Up-Token` | read |
| GET | `/v1/platform/admins` | The platform admin directory | read |
| POST | `/v1/platform/admins` | Invite `{email, name, role}`: creates the identity-provider account in the `platform_admin` group and an `invited` row | admins + step-up |
| PATCH | `/v1/platform/admins/{id}` | `{role?, disabled?}`; never your own row, never the last active owner | admins + step-up |
| GET | `/v1/platform/approvals` | Two-person requests, newest first; `?status=open\|pending\|scheduled\|executed\|failed\|rejected\|cancelled\|expired`, `?limit=` (max 200) | read |
| GET | `/v1/platform/approvals/{id}` | One request | read |
| POST | `/v1/platform/approvals/{id}/approve` | A second admin approves; the action runs now, as the requester (as the approver for a request ShipX proposed: `requested_by` null, Phase 4b) | approve + step-up |
| POST | `/v1/platform/approvals/{id}/reject` | A second admin turns it down | approve + step-up |
| POST | `/v1/platform/approvals/{id}/cancel` | The requester, or an owner, withdraws a pending or scheduled request | requester or admins |

**Roles column (Phase 1, 2026-11-28):** every platform route needs `platform_admin` *and* the named permission of the caller's directory role (`shared/platform_roles.py`). Reads need `read`; the table's other rows map as: create/edit/suspend/activate/reactivate/offboard/exports → `tenant_lifecycle`; impersonate, end a session, onboarding leads, tenant notes and contacts (Phase 2b) → `support`; plans, quota overrides → `plans`; settings, gateways → `settings`. Suspend also needs a step-up.

### Public Endpoints (no JWT)
| Method | Path | Handler | Roles |
|---|---|---|---|
| POST | `/v1/onboarding-requests` | Submit a shipping-company onboarding request (lead). Creates **no** account/tenant; records a lead and emits `OnboardingRequested` to platform ops | public |

### Tenant Admin Endpoints
| Method | Path | Handler | Roles |
|---|---|---|---|
| GET | `/v1/tenant/activity` | Tenant-scoped audit feed; `?actor_id=` narrows to one staff member, `?entity_type=` narrows to one kind of record; cursor-paginated; response includes `before_state`/`after_state` | tenant_admin |
| GET | `/v1/tenant/config` | Get tenant config (webhook_config.secret masked to `****`; paystack_config.secret_key_encrypted stripped entirely) | all staff roles + customer (read widened 2026-07-11 for staff — printable documents render `branding_config` for whoever prints them; widened again 2026-09-06 for customer — `MyBillingDetail.tsx`'s bank-transfer panel needs `bank_transfer_config`) |
| PUT | `/v1/tenant/config` | Update branding, notifications and/or webhook_config (~~bank_transfer_config~~ retired 2026-12-06: ignored, never saved or returned). `branding.logo_key` / `branding.logo_url` sent by a client are ignored; the stored logo is kept (FD-29) | tenant_admin |
| POST | `/v1/tenant/config/logo/upload-url` | Presign the tenant logo upload (FD-29): `{filename, content_type, size_bytes}`; PNG, JPEG or WebP, at most 5 MB; key under `{tenant_id}/branding/logo/`. 201 | tenant_admin |
| PUT | `/v1/tenant/config/logo` | Use an uploaded file as the logo: `{file_key}`, which must be this tenant's logo upload (422 otherwise). Confirms the stored size, replaces and deletes the previous logo, audits `logo_set`. Returns `branding_config` with `logo_url` | tenant_admin |
| DELETE | `/v1/tenant/config/logo` | Stop using a logo; deletes the file, audits `logo_removed` | tenant_admin |
| POST | `/v1/tenant/config/webhook/rotate-secret` | Generate new HMAC signing secret; returns it once in plaintext | tenant_admin |
| POST | `/v1/tenant/config/webhook/test` | Send a signed test event to the configured webhook URL; returns delivery result | tenant_admin |
| PUT | `/v1/tenant/config/paystack` | Connect/replace this tenant's own Paystack secret key (encrypted at rest; always a full replace, never a partial merge) | tenant_admin |
| ~~DELETE~~ | ~~`/v1/tenant/config/paystack`~~ | **Removed 2026-12-06:** customers can pay only by DVA or card, so a tenant replaces its setup (payout account or, on Enterprise, its own key) but never removes it | — |
| POST | `/v1/tenant/config/paystack/test` | Live connectivity check against the stored key (real Paystack API call, not shape-only) | tenant_admin |
| POST | `/v1/tenant/users` | Create user (+ Cognito). **Breaking change (2026-07-20, migration 039):** body is `{email, full_name, roles, primary_role?}` — `role` (singular) removed | tenant_admin |
| GET | `/v1/tenant/users` | List tenant users. Each row now also carries `roles: TenantUserRole[]` alongside the existing primary `role` | tenant_admin |
| GET | `/v1/tenant/users/{id}` | Get user detail. Response adds `roles: TenantUserRole[]` (primary role always included) | tenant_admin |
| PATCH | `/v1/tenant/users/{id}` | Update user (full_name, locale, and/or roles/primary_role). **Breaking change:** `role` (singular) removed, replaced by `roles`/`primary_role` | tenant_admin |
| PATCH | `/v1/tenant/me` | Self-service locale update — any authenticated role | all authenticated |
| DELETE | `/v1/tenant/users/{id}` | Deactivate user | tenant_admin |
| POST | `/v1/tenant/users/{id}/reactivate` | Reactivate a deactivated user — re-enables the identity and sets `status = 'active'`. Returns the updated row. 422 if the user is not deactivated, 429 if the tenant is at its tier seat limit | tenant_admin |
| POST | `/v1/tenant/users/{id}/resend-invite` | Resend Cognito temp-password email | tenant_admin |
| POST | `/v1/tenant/users/{id}/reset-password` | Trigger Cognito password-reset email | tenant_admin |
| GET | `/v1/tenant/dollar-rate` | Get effective rate (Bybit base + this tenant's markup) | tenant_admin, china_office_staff, nigeria_office_staff |
| PUT | `/v1/tenant/dollar-rate` | Update this tenant's markup | tenant_admin |
| GET | `/v1/tenant/cbm-rate` | Get current CBM rate (currency + carton/bag/bale rates) | tenant_admin, china_office_staff, nigeria_office_staff |
| PUT | `/v1/tenant/cbm-rate` | Update CBM rate (currency + flat/per-package-type) | tenant_admin |
| GET | `/v1/tenant/rate-history` | Paginated rate change audit (`?rate_type=dollar_rate\|cbm_rate`) | tenant_admin |
| POST | `/v1/tenant/charge-types` | Create charge type | tenant_admin |
| GET | `/v1/tenant/charge-types` | List charge types | tenant_admin |
| PUT | `/v1/tenant/charge-types/{id}` | Update charge type | tenant_admin |
| DELETE | `/v1/tenant/charge-types/{id}` | Deactivate charge type | tenant_admin |
| GET | `/v1/tenant/container-capacities` | List capacity presets (10 defaults + custom, merged, sorted by capacity desc) | all staff roles (`_STAFF_ROLES`) — the create-container form + packing-list wizard need it |
| POST | `/v1/tenant/container-capacities` | Add a custom capacity preset | tenant_admin |
| PATCH | `/v1/tenant/container-capacities/{id}` | Edit recommended load (defaults: recommended only; custom: name/capacity/recommended) | tenant_admin |
| DELETE | `/v1/tenant/container-capacities/{id}` | Remove a custom preset (`default:*` ids 422) | tenant_admin |

**Charge type wire shape** (all four endpoints):
```json
{
  "id": "uuid",
  "name": "Customs examination",
  "description": "Port examination fee",
  "amount_ngn": "15000.00",
  "is_active": true,
  "usage_count": 7
}
```
- `amount_ngn` is the wire field; it maps to the `charge_type.default_amount_ngn`
  column (the service translates in both directions — send/read `amount_ngn`, never
  `default_amount_ngn`). Create/update accept `{name, amount_ngn, description}`.
- `usage_count` (list only) = count of `misc_charge` rows attributed to this type via
  `misc_charge.charge_type_id` (migration 035). Set when a charge is added from a
  configured type; free-form "other" charges are NULL/uncounted. Accurate from
  migration 035 onward — older rows have NULL `charge_type_id`. Powers the §4.4
  "Times used" column.

### Customer Endpoints
| Method | Path | Handler | Roles |
|---|---|---|---|
| POST | `/v1/customers` | Create customer | tenant_admin, china_office_staff, nigeria_office_staff |
| GET | `/v1/customers` | List customers (supports `?q=` search) | staff roles; **customer role gets exactly `[own record]`** (doubles as the portal's "who am I" lookup) |
| GET | `/v1/customers/stats` | Tenant-wide customer aggregates for stat cards | staff roles (`_STAFF_ROLES`) |
| GET | `/v1/customers/{id}` | Get customer | all staff + customer (own only) |
| PATCH | `/v1/customers/{id}` | Update customer | staff roles (full field set); **customer (own record — restricted to `phone`, `whatsapp`, `delivery_address`, `notification_consent`, `locale`; never name/email/contract/user_id)**. `locale` (`en`\|`zh`, else 422 `UNSUPPORTED_LOCALE`) selects the notification template language (P2-1). **Since 2026-12-09 (CU-22) a customer's `phone`/`whatsapp` here may only repeat the number on file (dropped) or clear `whatsapp`; a new number is 422 `CONTACT_CHANGE_NEEDS_CODE` and goes through `.../contact-change`.** Staff edits are unchanged |
| POST | `/v1/customers/{id}/contact-change` | Customer asks to change their own phone or WhatsApp number; a code goes by SMS to the new number | customer (own record only; staff 403) |
| POST | `/v1/customers/{id}/contact-change/confirm` | Apply the pending change with the code; the old number and the email are told | customer (own record only; staff 403) |
| DELETE | `/v1/customers/{id}` | GDPR anonymisation (Art. 17 — right to erasure) | tenant_admin, **customer (own record — the data subject's own right)** |
| GET | `/v1/customers/{id}/export` | GDPR data portability export (Art. 20) | tenant_admin, customer (own) |

### Customer phone / WhatsApp change by code (journey audit CU-22, 2026-12-09)

A customer could change their phone or WhatsApp number on the Account page with no confirmation, and nobody was told. The phone is what public tracking checks to prove ownership, and where pickup codes and invites go, so a hijacked session could quietly move all of them. A customer's change now takes two steps (`services/tenant_management/contact_change.py`, table `customer_contact_change`, migration 111):

| Step | Body | Answer |
|---|---|---|
| `POST /v1/customers/{id}/contact-change` | `{field: "phone"\|"whatsapp", value}` (`extra=forbid`) | 200 `{field, sent_to_masked, expires_at}`. The number is normalised with the tenant's dial code. 422 `CONTACT_UNCHANGED` (already theirs), 409 (another customer's phone), 422 `CODE_RECENTLY_SENT` (under 60 s since the last code), 422 `VERIFICATION_UNAVAILABLE` (no `PICKUP_CODE_PEPPER`), 422 `CODE_NOT_SENT` (the SMS could not be queued, e.g. the tenant turned SMS off; nothing stays pending) |
| `POST /v1/customers/{id}/contact-change/confirm` | `{code}` | 200 the updated customer. 422 `NO_PENDING_CHANGE`, `CODE_EXPIRED` (10 minutes), `TOO_MANY_ATTEMPTS` (5 wrong codes); 422 `VALIDATION_ERROR` "That code is not right. N tries left." for a wrong code; 409 if another customer took the number meanwhile |

- **The code** is six digits from `shared.pickup_code`, stored only as its keyed hash bound to `contact_change:{row id}`, and sent **by SMS only** to the new number (for a WhatsApp number too), like pickup codes: an OTP needs no Meta-approved WhatsApp template. It is never logged, audited or returned; `verification_code` joined `_SECRET_TEMPLATE_KEYS`, so the notification log masks it, and `contact_change_code` cannot be retried from the log.
- **One pending change per customer** (partial unique index): a new request replaces the last, so its code stops working.
- **On confirm** the change is consumed and the customer row updated in one transaction; the audit (`CONTACT_CHANGED`) holds masked numbers only. `contact_changed` goes by SMS to the old phone (and the old WhatsApp number, if that changed) and by email, in the customer's language. Both events are in `ACCOUNT_EVENTS`: sent whatever the customer's message preferences.
- **Staff** still edit any number through `PATCH`: they record what a customer tells them. Clearing WhatsApp (messages fall back to the phone on file) needs no code.
- **Erasure and merge:** `DELETE /v1/customers/{id}` deletes the customer's `customer_contact_change` rows (each holds a phone number); a merge deletes the duplicate's rather than moving them.

**Implementation notes / ground-truth gaps found (2026-12-09).** `shared.responses.error_response` sends `detail` and drops `ValidationError.field_errors`, so a per-field message never reaches the client; the "tries left" count is therefore in the message itself. Covered by `tests/unit/test_customer_contact_change.py` and `tests/db/test_customer_contact_change.py`.

**Implementation notes (2026-07-11 — audit gap A1):** `branding_config` now has a canonical shape the frontend writes via `PUT /v1/tenant/config {branding}` and every consumer reads: `display_name`, `tagline`, `primary_color`, `warehouse_address`, `pickup_hours`, `pickup_phone`, `support_email`, `support_whatsapp`, `document_footer` (all optional; JSONB is free-form so no backend model change was needed — see `frontend/src/api/tenantManagement.ts` `BrandingConfig`). `GET /v1/tenant/config` (exact path, GET only) was widened to all staff roles so the printable packing list / release note can render the tenant's branding for whoever prints them; writes and the webhook sub-routes stay tenant_admin-only, and the guard is covered by `TestTenantConfigReadAccess` in `tests/unit/test_tenant_management.py`.

**Implementation notes / ground-truth gaps found (2026-11-13 — deactivating a staff user was a one-way door):** a tenant admin who deactivated a user had no way to undo it, and no control appeared offering to. Three separate gaps, each of which alone would have been enough: (1) **no endpoint** — `deactivate_user` existed, nothing reversed it, even though `enable_user` had been on every identity provider (Cognito, Entra, the base class) since they were written and was called from nowhere; (2) the frontend's `TenantUser.status` type was `'active' | 'inactive'`, but the database CHECK constraint is `('active','deactivated')` — the type named a value the column cannot hold, and the deactivate handler optimistically wrote exactly that value, so any status-based branch would have compared against a status that never occurs; (3) `StaffUserDetail.tsx` rendered the Deactivate button under `user.status === 'active' && …`, so on deactivation the button simply vanished with nothing in its place. Fixed: `POST /v1/tenant/users/{id}/reactivate` (`service.reactivate_user`, audited as a `STATUS_CHANGE`), the status union corrected to `'active' | 'deactivated'`, and the button turned into a ternary whose else-branch is "Reactivate user". Reactivation re-checks the tier seat limit — deactivation frees a seat, so without it a tenant at its ceiling could cycle users past the plan. Also fixed in passing: `usersApi.deactivate` was typed `apiRequest<TenantUser>` although the endpoint returns 204 with no body, so its result was `undefined` at runtime while the type promised a row. Verified live (local stack, `tenant_admin`): deactivate → 204 / `deactivated`, reactivate → 200 / `active`, reactivating an already-active user → 422, non-admin → 403, and on a starter tenant over its ceiling the UI shows `Usage limit exceeded for users: 14/10` with the Reactivate control still present.

**Implementation notes / ground-truth gaps found (2026-11-28 — platform admin audit Phase 0, PA-01 … PA-10):** the platform console told the operator several things the backend did not do. Fixed together:
- **PA-01, maintenance mode.** The settings page said maintenance "blocks tenant onboarding … existing sessions keep working". In fact `shared/auth._check_maintenance_mode` answers *every* authenticated tenant request with 503, and the SPA rendered that as "We couldn't reach the server. Check your connection". The 503 now carries its own code, `MAINTENANCE_MODE` (`shared.exceptions.MaintenanceModeError`, a `ServiceUnavailableError` subclass). The SPA's tenant gate shows a full-page maintenance screen with a Try again button, and the settings text and confirmation state the real effect. Platform admins and impersonation sessions are still let through.
- **PA-02, the 50-tenant cap.** See the tenant list section above. The audit log joins `target_tenant_name` for the same reason.
- **PA-03, seat counts.** `repository.list_tenants`, `get_dashboard_stats` and metering's `count_active_tenant_users` counted every active `tenant_user`, customers included, while the quota check (`count_active_users`) left them out. All four now use `shared.seats.staff_seat_condition()`.
- **PA-04, offboarding reason.** The console required a reason, but `DELETE /v1/platform/tenants/{id}` never read its body. It now validates `OffboardTenantRequest` (422 without a non-blank reason), and the reason is stored on the audit row.
- **PA-05 and PA-06, the audit log.** The filter offered `IMPERSONATION_STARTED`, `IMPERSONATION_ENDED` and `PLAN_UPDATED`, which are never written. It now offers the one shared list, and the table shows the actor.
- **PA-07, append-only audit, and a broken 90-day cleanup.** Migration 074 revoked `UPDATE` on `platform_audit_log`, but `services/scheduled/data_cleanup.py` anonymised a deleted tenant's rows with a plain `UPDATE`. Since the app connects as `logistics_app`, that is refused, so the cleanup could not delete offboarded tenants. Migration 075 adds a `SECURITY DEFINER` function, `anonymise_platform_audit_for_tenant(uuid)`, which refuses to run outside the `PLATFORM` context, makes it the only write path, and revokes `DELETE` too. Verified against Postgres 15 as `logistics_app`: the plain `UPDATE` is denied under 074's grants, the function anonymises the rows, and `DELETE` is denied.
- **PA-08.** The provider "Test configuration" button only checks that the required fields are filled. It is now labelled "Check fields" and says it sends nothing.
- **PA-09.** The console now uses the existing `PATCH /v1/platform/tenants/{id}` (name, contact, plan) and `PATCH …/reactivate` (showing the notices to relay), and General settings edits `platform_name`, `support_email` and `default_trial_days`.
- **PA-10.** Metering's unreachable `/v1/platform/dashboard` placeholder was deleted; tenant_management serves that path on both clouds.

Covered by `tests/unit/test_platform_admin_phase0.py`, `test_platform_audit_actions.py` and `test_data_cleanup.py`, plus the platform page tests in `frontend/src/pages/platform/`.

### Platform admin directory, step-up and approvals (platform audit Phase 1a, 2026-11-28)

Decisions D2 (four roles) and D4 (all six dangerous actions need a second admin; the sole-admin fallback) from the platform audit, accepted 2026-11-28. MFA enforcement (D3) is Phase 1b; the metrics and job tables (D7) are Phase 1c.

**Roles** (`platform_user.role`, `shared/platform_roles.py`):

| Role | Permissions |
|---|---|
| owner | everything, including `admins` |
| admin | `read`, `tenant_lifecycle`, `support`, `plans`, `settings`, `approve` |
| support | `read`, `support` |
| finance | `read` |

A support or finance admin is also refused any write outside `/v1/platform` and `/v1/tenants` (`shared.auth._assert_platform_write_outside_console`), since a few tenant routes accept a platform admin. A write route with no entry in `handler._required_platform_permission` needs `admins` (fail-closed).

**Who gets into the directory.** A console invite creates the identity-provider account (in the `platform_admin` group) and an `invited` row bound to its subject; the first request activates it. `scripts/platform_admins.py add` seeds an `invited` row by email, bound on first sign-in. While the directory holds no active or invited owner, the first platform admin to sign in becomes the owner (an advisory lock stops two). Before Phase 1 every group member had full power, so bootstrap grants nothing new; seed an owner before deploying to skip it.

**Step-up.** The dangerous routes (offboard, suspend, a new gateway key, maintenance on, admin invite and change, approve, reject) need header `X-Step-Up-Token`, else 403 `STEP_UP_REQUIRED`. `POST /v1/platform/auth/step-up` checks the proof on the server: on Cognito it signs in as the caller (username from the directory, never the body) with `USER_PASSWORD_AUTH`, then the TOTP code if the pool asks (403 `STEP_UP_MFA_REQUIRED`), revokes the tokens that sign-in returned, and checks the subject matches. On Entra it verifies an ID token from a fresh sign-in (`auth_time` within 5 minutes). Wrong attempts count toward the sign-in lockout (`rate_limit.LOGIN_FAILURES`, key `step_up:{subject}`); a bad proof is 403 `STEP_UP_FAILED`. The token is an HS256 JWT (`typ=platform_step_up`, 5 minutes) keyed off the impersonation secret with a separate derivation. The request body is validated before the step-up check, so a bad request never prompts.

**Protected actions answer with an outcome.** Wire change: `DELETE /v1/platform/tenants/{id}`, `PUT /v1/platform/settings` turning `maintenance_mode` on, and `PUT /v1/platform/settings/{kind}-gateway` changing a secret field now answer

```json
{"data": {"outcome": "pending_approval | scheduled | executed", "approval": {…}, "result": {…}}}
```

with HTTP 202 for `pending_approval` and `scheduled`, 200 for `executed` (`result` is what the route used to return). Maintenance must be turned on by itself (422 otherwise); turning it off, and a gateway edit that keeps the stored key (`****` or the same value), are applied directly as before.

**The approval flow** (`services/tenant_management/approvals.py`, table `platform_approval`, migration 076): with another active owner or admin, the request is `pending` for 24 hours and they are emailed; any of them except the requester approves (`SelfApprovalForbiddenError` 422, and a CHECK in the table) or rejects; approving runs the action at once **as the requester**, moving `pending → approved → executed | failed`. The status guard on each UPDATE means two approvers cannot both run it. A sole admin must send `confirm` (the tenant slug, the gateway kind, or `maintenance`; 422 `VALIDATION_ERROR` on `confirm` otherwise) and every active owner is emailed; an offboarding is then `scheduled` for 24 hours (cancellable; `services/scheduled/platform_approvals.py` runs it every 15 minutes once due), and the other actions run at once. A request's payload is hashed when made and checked before it runs (`APPROVAL_TAMPERED`); a gateway key is held encrypted in `secret_payload` (`shared/encryption.py`) and is never in `payload` or any response. One open request per action and target (409 `DUPLICATE_RESOURCE`). ~~Plan price changes, a manual `data_cleanup` re-run and a tenant admin transfer are in the schema for Phases 2–4 and refused until their executors exist.~~ The tenant admin transfer has an executor since Phase 2c and the `data_cleanup` re-run since Phase 3a; plan price changes are refused (422 `APPROVAL_ACTION_UNAVAILABLE`) until Phase 4.

**Audit.** `platform_audit_log` gains `before_state`, `after_state` (secrets masked) and `request_id` (from the bound log context). Tenant edits and status changes, settings, plan limits, quota overrides, gateways and directory changes fill them. `GET /v1/platform/audit-log` rows carry `actor_name` and `actor_role` from the directory. New actions: `PLATFORM_ADMIN_ENROLLED`, `_INVITED`, `_ROLE_CHANGED`, `_DISABLED`, `_ENABLED`, `STEP_UP_VERIFIED`, `APPROVAL_REQUESTED`, `_APPROVED`, `_REJECTED`, `_CANCELLED`, `_SCHEDULED`, `_EXECUTED`, `_FAILED`, `_EXPIRED`.

**Ground-truth gaps found:** `platform_audit_log.actor_id` is a UUID; an Entra `oid` and a Cognito `sub` both are, so the `actor_name` join (`pu.subject = pal.actor_id::text`) holds on both clouds. The 90-day cleanup now also anonymises a deleted tenant's approvals (payload, reason, secret and target cleared, open ones cancelled) before deleting the tenant.

~~**Known gap:** the console's step-up dialog handles Cognito only.~~ Closed in Phase 1b: on Entra the dialog runs a fresh Microsoft sign-in in a small window (below).

### Multi-factor sign-in for platform admins (platform audit Phase 1b, 2026-11-28, decision D3)

**AWS: a separate pool.** Platform admins sign in to their own Cognito pool (`infrastructure/aws/modules/cognito`, `aws_cognito_user_pool.platform`): MFA `ON` for every user, TOTP only (no SMS), passwords of 14+ characters with a symbol, 15-minute ID tokens and an 8-hour refresh token. API Gateway's `/v1/platform/*` routes use a second JWT authorizer that accepts only that pool; every other route keeps the tenant pool's. A platform-pool token carries no tenant or group claims: `CognitoClaimsMapper` reads a token whose verified `iss` is `PLATFORM_COGNITO_ISSUER` as `tenant_id = PLATFORM`, group `platform_admin` (`shared/platform_identity.py`), and the directory then applies the role as in Phase 1a. `shared/auth_verify.verify_oidc_jwt` (the Lambda authorizer and the Azure in-process path) tries the platform pool's keys when the tenant pool's refuse a token.

**Enforcement.** With `PLATFORM_MFA_REQUIRED=true`, `get_tenant_context` refuses a platform caller whose token does not show MFA: 403 `PLATFORM_MFA_REQUIRED` ("Use the platform admin sign-in"). AWS: the token must come from the platform pool. Entra: `amr` must name a second factor, or `acrs` must hold `ENTRA_PLATFORM_MFA_ACR`. Terraform sets it `true` on AWS (variable `platform_mfa_required`, default `true`; set `false` only while admins are being moved) and `false` on Azure until the Conditional Access policy exists (`infrastructure/azure/SETUP.md` §6). `TenantContext.platform_pool` records which pool the caller used.

**Moving admins.** `scripts/platform_admins.py move-to-platform-pool [--dry-run] [--disable-old]` gives each active or invited admin a platform-pool account (Cognito emails a temporary password; the first sign-in sets a new password and an authenticator) and rebinds their directory row to the new `sub`, keeping the old one in `platform_user.previous_subjects` (migration 077) so `actor_name` still resolves on older audit rows. Invites go straight to the platform pool (`shared.providers.get_platform_identity_provider`); disabling and re-enabling try both pools, best effort, since the directory status is what denies a token.

**Sessions and step-up.** `POST /v1/auth/session` takes `pool: "tenant" | "platform"` (default `tenant`) and sets an httpOnly `shipx_rt_pool=platform` cookie beside `shipx_rt`; refresh and logout then use the platform pool's client (`COGNITO_PLATFORM_CLIENT_ID`), and logout clears both cookies. A refreshed platform-pool token returns `tenant_id: PLATFORM, role: platform_admin`. The Cognito step-up signs in through the caller's own pool's client. On Entra, `POST /v1/auth/authorize-url` takes `{purpose: "step_up"}`: the URL forces a fresh sign-in (`prompt=login`, `max_age=0`), `state` starts `su.`, and the purpose rides in the signed transaction cookie; `POST /v1/auth/callback` for that flow returns `{id_token, purpose: "step_up"}` and **sets no session cookie**, so a different account signed in there can never replace the admin's session. The console sends that token to `POST /v1/platform/auth/step-up`, which checks it is the same person and under 5 minutes old.

Covered by `tests/unit/test_platform_admin_phase1b.py` (32 tests) and the frontend tests `auth/CognitoClient.mfa.test.ts`, `pages/auth/LoginScreen.platform.test.tsx`, `pages/auth/AuthCallback.stepup.test.tsx`, `shell/StepUpHost.entra.test.tsx`.

### Overview, tenant health and the richer tenant list (platform audit Phase 2a, 2026-11-28)

**Tenant health (C-08).** `shared/tenant_health.py` scores each tenant 0–100 from visible factors: inactivity (−20 after 7 days, −40 after 30 or never), API calls down 25–50% / over 50% on the previous fortnight (−10 / −20, tenants over 28 days old), over 5% / 20% of messages failing in 14 days with at least 10 sent (−10 / −20), and a plan limit at 90% / reached (−10 / −20). Bands: 80+ `healthy`, 50–79 `watch`, under 50 `at_risk`. The hourly usage job stores the score, band and factors in `tenant_health` (migration 083) for every active or suspended tenant. An overdue invoice joins the score with billing in Phase 4.

**Tenant list (C-01, C-06).** `GET /v1/platform/tenants` also takes `health` (`healthy|watch|at_risk`), `factor` (`inactivity|usage_drop|delivery_failures|limit_pressure`), `sort` (`created_at|company_name|health_score|last_activity_at|deletion_scheduled_at`) and `direction` (`asc|desc`); anything else is 422. Each row adds `health_score`, `health_band`, `health_factors`, `last_activity_at`, `containers_this_month`, `storage_bytes` and `export_status` (the latest offboarding export). `users_limit` now resolves for the whole page in two settings reads (`shared.tier_limits.effective_limits_for`) instead of two per row. The console's saved views (All, Active, At risk, Suspended, Offboarding) are presets of these parameters; Offboarding is `status=offboarded&sort=deletion_scheduled_at&direction=asc`.

**Overview (C-07, C-09).** `GET /v1/platform/overview` (`services/tenant_management/overview.py`): KPIs (active, suspended, offboarded, at-risk tenants, open leads, open approvals, staff seats, containers and API calls in 30 days, failed jobs); attention rules (at risk, near a plan limit, failing messages, deletions due within 14 days, suspended over 30 days, approvals waiting, new leads, jobs whose last run failed), each with its count and link; 90 daily trend points (API calls, containers created, messages failed, tenants with API activity), zero-filled. Counts and metadata only. ~~Revenue, overdue invoices and trials (Phase 4) and gateway incidents (Phase 3) are not listed yet rather than shown as zero.~~ Since Phase 4b the queue also has `overdue_invoices` (tenants with one, link `?view=past_due`) and `trials_ending` (within 7 days, link `?view=trial`).

Covered by `tests/unit/test_platform_admin_phase2a.py` and the frontend tests `pages/platform/PlatformDashboard.test.tsx`, `PlatformTenantList.views.test.tsx`, `shell/TrendChart.test.tsx`.

### Tenant 360, structured suspension, notes and contacts (platform audit Phase 2b, 2026-11-29)

**Structured suspension (C-05, PA-18).** `services/tenant_management/suspensions.py`. A suspension is a `tenant_suspension` row (migration 084) with a category, an internal reason, `effective_at`, `notify_tenant`, who asked, and how it ended: `scheduled` → `active` → `ended` (`end_reason` `lifted` or `offboarded`), or `scheduled` → `cancelled` (`cancelled`, `offboarded`, or `tenant_not_active` when the tenant had already left `active`). At most one open (scheduled or active) suspension per tenant (`uq_tenant_suspension_open`); a second request is 422. A future `effective_at` leaves the tenant working; the 15-minute `platform_approvals` job applies it when due (`apply_due`), each one in its own transaction, claimed with `UPDATE … WHERE status = 'scheduled' RETURNING` so two runs never apply the same one. Suspending now inserts the row and sets the tenant status in one transaction, then evicts the status cache, ends support sessions, publishes `TenantSuspended` (payload now `{tenant_id, category, suspension_id}`, no reason), writes `TENANT_SUSPENDED` and notifies. Offboarding closes whatever is open inside its own transaction. Audit actions added: `TENANT_SUSPENSION_SCHEDULED`, `TENANT_SUSPENSION_CANCELLED`.

**Notices.** With `notify_tenant` on, the tenant's active admins (primary or extra role) are emailed through `shared/platform_mail.py` when a suspension is scheduled (with the date), when it takes effect, and when a scheduled one is cancelled; the address on the tenant record is skipped there because it already gets the `tenant_suspended` template. **Behaviour change:** that template's `{reason}` is now the category label ("Non-payment"), never the reason text, which stays internal (it is in the platform audit row and on Tenant 360). Off for, e.g., a security case where telling the tenant would cause harm.

**Tenant 360 summary (C-10, PA-17).** `services/tenant_management/tenant360.py`. `GET …/summary` returns the tenant's list row (seats, health, usage, export status, the seat limit), `primary_contact` (the contact marked primary, else the address on the tenant record with `source: "tenant"`), the open suspension, `open_issues` (suspended, suspension scheduled, deletion scheduled and whether the export is ready, approvals waiting, every seat in use; health factors are listed with the score, not repeated here), a lifecycle `timeline` from the platform audit log (created, edited, suspension scheduled / cancelled, suspended, lifted, offboarded, reactivated, quota overrides) with actor names, and `counts` (notes, contacts, support sessions, open approvals). Six queries, no customer records. Subscription, MRR and renewal date join it in Phase 4.

**Notes and contacts (C-10).** `services/tenant_management/tenant_support.py`; tables `tenant_note` and `tenant_contact` (migration 084), RLS `platform_only`: the tenant never reads them. A note's text can be changed or deleted only by its author or a platform owner; anyone with `support` can pin. Marking a contact primary unmarks the other in the same transaction (`uq_tenant_contact_primary`). Each write is audited inside its transaction (`TENANT_NOTE_ADDED|UPDATED|DELETED`, `TENANT_CONTACT_ADDED|UPDATED|REMOVED`) with ids, roles, the note's length and the names of the fields changed, never a note's text or a contact's name, email or phone. Ids that are not UUIDs are 404 before any query.

**Implementation notes / ground-truth gaps found (2026-11-29).** Two copies of the "this tenant's active admins" query, in `shared/webhook.py` (the email to admins when a webhook keeps failing, #205) and `services/tenant_management/reports.py` (scheduled report digests with no named recipients, #206), joined `tenant_user_role` on `user_id`; the column is `tenant_user_id` (migration 039). Both raised at run time and their callers swallowed the error with a warning, so no admin ever received either email. Both now call `shared/tenant_admins.active_tenant_admins`, which the suspension notices also use; `tests/db/test_tenant_support_tables.py` runs it against a real database.

Covered by `tests/unit/test_platform_admin_phase2b.py` (58 tests), `tests/db/test_tenant_support_tables.py` (RLS, revoked DELETE, one open suspension, schedule → apply → lift, cancel, primary contact, the admin lookup) and the frontend tests `pages/platform/PlatformTenantDetail.test.tsx` and `pages/platform/tenant360/{SuspendTenantModal,OverviewTab,SupportTab}.test.tsx`.

### Tenant admin recovery and admin transfer (platform audit Phase 2c, 2026-11-29)

**Why (PA-14, C-24, decision D6).** A tenant whose only admin is locked out had no support path: impersonation is read-only by design, and the tenant staff routes no longer accept `platform_admin`. These are the explicit, audited support routes D6 chose over a write-enabled impersonation. `services/tenant_management/admin_recovery.py`.

**Recovery (resend invite, reset password, sign out everywhere).** For tenant admins only (`tenant_admin` as primary or extra role); the tenant's admins look after their other staff. Each needs `support`, a fresh re-authentication (`X-Step-Up-Token`) and a reason, and reuses the tenant-side function (`users.resend_user_invite`, `users.reset_user_password`, `security.sign_out_user_everywhere`), so the status checks and identity-provider calls are the ones the tenant's own admins use. An offboarded tenant is refused; a suspended one can still be recovered. Two records: the tenant's `audit_log` row (`INVITE_RESENT` / `PASSWORD_RESET_SENT` / `USER_SIGNED_OUT`, `actor_role = 'platform_admin'`, `actor_id` NULL because `audit_log.actor_id` references `tenant_user` and a platform admin has none), so the tenant sees that support acted; and a `platform_audit_log` row (`TENANT_ADMIN_INVITE_RESENT`, `TENANT_ADMIN_PASSWORD_RESET`, `TENANT_ADMIN_SIGNED_OUT`) with the user id and the reason. Nothing is recorded when the identity provider call fails.

**Transfer admin rights.** Needs `tenant_lifecycle`, step-up and a second platform admin: it is the `admin_transfer` action of two-person approval (migration 076 already allowed it; the executor `approvals._admin_transfer` lands here), one open request per tenant. The request checks both people at once (the new admin must be an active staff member who is not an admin yet, unless an admin is being replaced; the previous admin must hold `tenant_admin`; both are read inside the tenant, so another tenant's user is 404) and the executor checks them again when it runs. It grants first — `tenant_admin` becomes the new admin's primary role, their other roles stay — then takes the rights from the previous admin: their other staff roles stay, or with none left the account is deactivated (`deactivate_previous` must then be true). In that order a failure part-way leaves one admin too many, never none, and the tenant-side `LAST_TENANT_ADMIN` guard still applies. Role changes go through `users.update_user`, which syncs identity-provider groups and signs the person out so their next token carries the change. `platform_audit_log` gets `TENANT_ADMIN_TRANSFERRED` with roles before and after and no contact details; the tenant's log gets the `UPDATE` / `STATUS_CHANGE` rows as `platform_admin`.

**Implementation notes / ground-truth gaps found (2026-11-29).** `users.update_user`, `users.deactivate_user` and `security.sign_out_user_everywhere` took a required `actor_id`, and `update_user` passed it to `tenant_user_role.assigned_by` — both that column and `audit_log.actor_id` reference `tenant_user`, so a platform admin's id would have failed the role write and silently dropped the audit row. They now accept `None` with `actor_role="platform_admin"`; `sign_out_user_everywhere` also takes `actor_role` (it always wrote `tenant_admin`). The user roles aggregate has no set order, so the transfer reads the primary role from `tenant_user.role`.

Covered by `tests/unit/test_platform_admin_phase2c.py` (43 tests), `tests/db/test_admin_transfer.py` (the transfer against the real schema as the app role, both audit trails, the last-admin guard under a platform actor) and `frontend/src/pages/platform/tenant360/UsersTab.test.tsx`.

Covered by `tests/unit/test_platform_admin_phase1.py` (roles, route permissions, directory lookup, step-up tokens and verification, approvals, protected settings routes, the directory service, audit rows) and the frontend tests `auth/stepUp.test.ts`, `shell/StepUpHost.test.tsx`, `pages/platform/PlatformApprovals.test.tsx`, `PlatformAdmins.test.tsx`.

**Implementation notes / ground-truth gaps found (2026-07-18 — platform admin impersonation was broken at four layers):** (1) `impersonation.py`'s `_get_tenant_admin()` selected non-existent columns `tu.user_id` / `tu.is_active` (real schema: `id` PK, `status` enum) — every `POST /v1/platform/tenants/{id}/impersonate` 500'd against the real DB; (2) `platform_audit_log.actor_id` had an FK to `tenant_user(id)`, but platform admins have no `tenant_user` row by design, so **every platform audit insert silently failed** (swallowed with a warning) and the platform audit-log page was permanently empty — FK dropped in migration 037 (same class as migration 014); (3) the frontend read `result.id_token` where the wire field is `token`; (4) `buildSession()` required `custom:tenant_id`/`cognito:groups` claims, but the raw impersonation token carries bare `tenant_id`/`role` — now accepted as a fallback shape. Also: `scripts/local_server.py` now maps impersonation-token claims the same way the production REQUEST authorizer does, and `LocalAuthProvider` implements `startImpersonation`/`exitImpersonation` (was a hard throw), so "Impersonate" works in both local auth modes. Full loop verified live: start → tenant-scoped read → write blocked 422 → end session.

**Implementation notes / ground-truth gaps found (2026-07-09):** `GET /v1/customers` previously had **no role scoping** — any logged-in customer could list every customer's PII in the tenant (cross-customer data leak within a tenant). Fixed: customer role now receives only their own record, resolved via `customer.user_id = ctx.user_id` (`get_customer_for_user`). At the same time PATCH/DELETE were widened to support customer self-service (Account page 10.7): ownership is verified via the same `user_id` linkage, and PATCH's body is filtered to a safe self-service allowlist before hitting `update_customer`.

### Operations: system status, scheduled jobs, delivery and gateway tests (platform audit Phase 3a, 2026-11-29)

**Why (PA-08, PA-13, C-17 to C-20, decision D7).** The console had no view of whether ShipX was working: no job history, no delivery figures, no cloud numbers, and a gateway "test" that only checked a form's fields. `services/tenant_management/operations.py` and `gateway_test.py`. Every read needs `read`; starting a job run needs `settings`.

**Status.** ShipX's own checks are always shown: a `SELECT 1` round trip (warning at 250 ms, critical at 1 s or unreachable), a Redis ping (`DistributedCache.ping`; unreachable is a warning, since caches and rate limits fall back to the database), and scheduled jobs whose last run failed (critical) or is late (warning). Cloud numbers come through the `MetricsReader` port (`shared/providers/base.py`): CloudWatch on AWS, Azure Monitor on Azure, both read-only and configured with this deployment's resource names; none locally, where the page says so. Window 15 minutes. Thresholds: API server-error rate 1% / 5% (the 1% matches the `api-5xx` alarm), p95 latency 1 s / 3 s, database connections 40 / 80 (40 matches the `aurora-connections` alarm), database CPU and cache memory 80% / 95%, any cache eviction, queue depth 100 / 1000, any dead letter (10 is critical). A failed cloud read leaves `cloud.available` false and the own checks current. Container Apps publish no latency percentile, so p95 is "No data" on Azure.

**Jobs.** `shared/job_catalog.py` lists every scheduled job once, with its cadence. A job is **late** when its last run started more than twice its interval ago. Only `data_cleanup` can be run from the console, as the `data_cleanup_rerun` two-person action (migration 076 already allowed it; the executor lands here); the request needs `settings`, step-up and a reason (1–500), and is refused while a run is queued or running or when the deployment has no job trigger. Once approved, `start_job_run` writes a `queued` `job_run` row (`requested_by` = the platform admin) and starts it through the `JobTrigger` port: an asynchronous invoke of the job's own Lambda on AWS, a start of its Container App Job on Azure (with `JOB_RUN_ID` in its environment), a thread in local dev (`JOB_TRIGGER=inline`). The run claims its queued row (`shared/job_runs.tracked_job`), so it is recorded as `manual`, with its own timeout. If the trigger refuses, the row is closed as `failed` with the reason and the route answers 422 `JOB_START_FAILED`. `platform_audit_log` gets `JOB_RUN_STARTED` beside the approval's own rows.

**Delivery.** From `notification_delivery_daily` (migration 085), which the hourly usage job fills per tenant from `notification_log`, read in that tenant's own RLS scope (`services/scheduled/delivery_metrics.py`); the platform never reads message rows. Sent counts `sent`, `delivered` and `read`; `suppressed` is shown as "held back". Failure reasons keep the provider's words with phone numbers and email addresses replaced (`shared/redaction.py`). `providers[].provider` is null for messages that failed before reaching one. Spend: sent × the `notification_unit_costs` setting (USD per message per channel, `PUT /v1/platform/settings`, each 0–10 or null); null means no estimate.

**Gateway test (C-20).** See the gateway rows below. It calls the same `send_sms` / `send_whatsapp` / `send_email` the workers call, so the test proves what sends. WhatsApp uses Meta's `hello_world` template (`en_US`), which every WhatsApp Business account has. Outside production the notification allowlist still applies: a destination not on it is not sent to and the result says so. Destination validation happens before the rate limit, so a typo does not use up a test. `platform_audit_log` gets `GATEWAY_TESTED` with the masked destination and the outcome.

**Implementation notes / ground-truth gaps found (2026-11-29).** (1) `webhook_retry` and `scheduled_reports` (tenant admin Phases 3 and 4) existed in code and in `16_scheduled_jobs.md` but had no Lambda, no EventBridge rule and no Azure schedule, so tenant webhooks were never retried and report digests never sent on either cloud. Both now run (every 5 minutes; daily 07:00 UTC), and `tests/unit/test_platform_admin_phase3a.py::TestJobCatalog` fails when a job in the catalogue is missing from either cloud or the deploy workflow. (2) The `api-5xx` CloudWatch alarm watched `5XXError`, the REST API metric; this HTTP API publishes `5xx`, so the alarm never had data and could not fire. (3) The stored gateway keys are unused (see the gateway section). (4) VPC Lambdas had no internet egress, so a real gateway test, CloudWatch reads and the delivery log could not have worked on AWS; fixed separately by the NAT gateway ([ADR-011](../adr/011-nat-gateway-for-vpc-egress.md), master plan 7.290).

Covered by `tests/unit/test_platform_admin_phase3a.py`, `tests/db/test_operations.py` (delivery counts as the app role, the platform-only RLS, a queued run claimed by its job) and the frontend tests in `pages/platform/operations/` and `PlatformSettings.test.tsx`.

### Maintenance windows, read-only mode and announcements (platform audit Phase 3b, 2026-11-29)

**Why (PA-01, PA-16, C-21, C-22, decisions D4 and D9).** Maintenance was one switch that stopped every tenant until someone turned it off, and the platform had no way to tell tenant admins anything. `shared/maintenance.py`, `services/tenant_management/maintenance_windows.py`, `announcements.py`; migration 086.

**What is enforced.** `shared/auth.get_tenant_context` calls `shared.maintenance.check_request(method)` for every tenant request (not platform admins, not read-only impersonation). The emergency switch (`maintenance_mode`) or a `full` window → 503 `MAINTENANCE_MODE`. A `read_only` window → `GET`, `HEAD` and `OPTIONS` are served; anything else is 503 `MAINTENANCE_READ_ONLY`. Both answers carry `maintenance: {mode, message, ends_at}` (wire addition to the error envelope). A window is in force while `starts_at <= now < ends_at`, read from the table on each check and cached in Redis for at most 5 seconds and never past the next start or end, so windows start and end on time with no job. A failed lookup lets the request through, as before. Public routes (sign-in, tracking, registration) are not affected. A POST that only reads (search, exports) is refused during a read-only window.

**Scheduling.** The `maintenance_window` two-person action (migration 086 adds it to `platform_approval.action`); `request_window` refuses times in the past (5 minutes' grace), out of order or over 72 hours, and a window overlapping another live one; the executor inserts the row, and the table's exclusion constraint refuses an overlap that appeared meanwhile. `notice_hours` before the start, the 15-minute `platform_approvals` job posts the notice as an announcement to every tenant admin (`warning`, `critical` for a full stop), emailed, expiring with the window. Cancelling withdraws the notice; ending early expires it. Audit: `MAINTENANCE_WINDOW_SCHEDULED|CANCELLED|ENDED`.

**Announcements.** To the admins of every active tenant, of tenants on chosen plans, or of chosen tenants; live from `starts_at` until `expires_at` or withdrawal. Tenant admins see them through `GET /v1/tenant/platform-notices`, read in the platform scope but filtered to their tenant and plan; the response never includes the targeting lists. Reads are written in the tenant's own scope (`platform_announcement_read`, the canonical `tenant_or_platform` RLS). `send_email`: the sweep claims the row (`emailed_at`) and emails each targeted admin once through `send_platform_email` (non-production allowlist applies), recording `emailed_count`. Audit: `ANNOUNCEMENT_PUBLISHED|WITHDRAWN`.

**Implementation notes / ground-truth gaps found (2026-11-29).** (1) Once an app showed the maintenance screen it stayed there until the user signed out or in again (`auth/tenantGate` is cleared only on a session change), so even a short stop meant everyone signing in again. The screen now re-reads `GET /v1/status/maintenance` every 30 seconds and lets the app back in when maintenance ends. (2) The settings page's emergency switch is unchanged: still a full stop needing approval, now alongside scheduled windows.

Covered by `tests/unit/test_platform_admin_phase3b.py`, `tests/db/test_maintenance_announcements.py` and the frontend tests in `pages/platform/operations/`, `shell/MaintenanceBanner.test.tsx` and `shell/TenantBlockedScreen.test.tsx`.

### Accountable impersonation and the platform lookup (platform audit Phase 3c, 2026-11-29)

**Why (PA-14, PA-22, C-23, C-25, decision D5).** A support session had no stated purpose, no admin could see who else was inside a tenant, and ending a session did not stop its token. Support also had no way to find which tenant a customer, tracking code or invoice belongs to.

**Sessions.** Starting one (`support`) needs a reason and takes an optional ticket; both are stored (migration 087: `reason`, `ticket_ref`, `platform_user_id`, `ended_by`) and in the `IMPERSONATION_START` audit row. Operations-wide, `GET /v1/platform/impersonation` lists the live sessions of every tenant (and, with `active=false`, the latest 100), and the Tenant 360 Support tab shows each session's reason and ticket. Any platform admin, whatever their role, can end any session: it is a safety stop. Ending evicts the cached live check, so the impersonating admin's next request gets 401 and the app returns them to the console. Decision D5 stands: the tenant does not see sessions in its own activity log; the terms of service say support may look, read-only, with a reason.

**Lookup.** `services/tenant_management/lookup.py`. An email is matched (case-insensitive) against `tenant_user.email` and `customer.email` (erased customers excluded); anything else against `shipment_tracking.tracking_code`, `billing.invoice_number` and `release_note.reference_number`, exactly, so no prefix listing. The answer is the tenant (name, slug, status) and the record types, never the record. `support` permission (finance and read-only roles cannot); 60 per admin per hour (`rate_limit.PLATFORM_LOOKUP`, counted after validation); `PLATFORM_LOOKUP` audit row with the value masked and the match count, and the tenant when exactly one matched.

**Implementation notes / ground-truth gaps found (2026-11-29).** (1) `shared/auth` never checked the session behind an impersonation token, so `DELETE /v1/platform/impersonation/{id}` marked the row ended while the token kept working for the rest of its 30 minutes; now enforced on every impersonated request. (2) Still open (runbook "Open infrastructure decisions" #3): on AWS the native JWT authorizer rejects HS256 impersonation tokens, so impersonation works locally and on Azure but not yet behind API Gateway.

Covered by `tests/unit/test_platform_admin_phase3c.py`, `tests/db/test_support.py` and the frontend tests in `pages/platform/support/`, `tenant360/ImpersonateModal.test.tsx` and `tenant360/SupportTab.test.tsx`.

### Plans, subscriptions, invoices and revenue (platform audit Phase 4a, 2026-12-01)

**Why (PA-15, PA-19, C-12, C-13; decisions D1, D4, D10).** Plan prices were constants in the tenant Plan page, limits were a settings blob that changed every tenant at once, there was no record of which tenant pays what, and the Plan page's invoice list read a setting nothing wrote, so it was always empty. `services/tenant_management/plan_catalog.py`, `subscriptions.py`; migration 088.

**Plan versions.** Each tier has numbered versions (`plan_version`): name, description, list price in minor units of USD (D10), cycle (monthly or annual), limits, features. One is active per tier. A tenant keeps the version it is on until moved: its limits (`shared/tier_limits`) and its price come from that version. A change without a price change (name, description, limits, features) makes a new version at once and moves the current version's tenants with it, which is what the Settings → Plans limit editor now does. A change to price, currency or cycle is the `plan_price_change` two-person action (D4), now with an executor: once approved the version becomes active for new tenants and plan changes, and existing tenants stay on theirs until **Move tenants** (`POST …/plans/{tier}/move-subscribers`). The executor refuses if another version was made since the request. Audit: `PLAN_VERSION_CREATED`, `PLAN_PRICE_CHANGED`, `PLAN_SUBSCRIBERS_MOVED` (with before and after).

**Subscriptions.** `tenant_subscription`, one per tenant, backfilled by migration 088 (offboarded tenants as cancelled). Created with the tenant, moved to the new tier's active version when its plan changes (`PATCH /v1/platform/tenants/{id}` with `subscription_tier`), cancelled at offboarding, restarted at reactivation; the hourly usage job adds any missing (`subscriptions.ensure_all`). A subscription step that fails is logged and never undoes the tenant change.

**Invoices** (~~D1~~ superseded by ADR-013 on 2026-12-06: issued automatically in naira and paid through Paystack, see "Automatic subscription invoices" below; manual recording stays for invoices paid outside Paystack). Raised outside ShipX and recorded per tenant (`subscription_invoice`): numbered `SX-YYYY-NNNNN` from a sequence, amount in minor units of the currency actually billed (D10), period, issue and due dates; `issued` → `paid` (date, reference) or `void`. Overdue = issued and past due. The tenant sees its own on `GET /v1/tenants/me/plan` (read in its own RLS scope, void ones left out). Audit: `SUBSCRIPTION_INVOICE_RECORDED|PAID|VOIDED`.

**Revenue.** MRR = the monthly-equivalent list price of every active subscription of a tenant that is not offboarded (an annual price counts a twelfth, rounded to the minor unit), per currency; ARR = 12 × MRR. Churn (30 days) = subscriptions cancelled in the window ÷ (active now + cancelled in the window), with the MRR they took. A suspended tenant's subscription still counts (it is not cancelled). `tests/db/test_revenue.py` checks MRR, ARR and churn against a hand calculation.

**Permissions.** Reads need `read` (finance reads revenue); plan versions, moving tenants and invoices need `plans` (owner, admin).

**Implementation notes / ground-truth gaps found (2026-12-01).** (1) The tenant Plan page's invoice list read `tenant_config.shipx_invoices`, which nothing ever wrote, and its prices read a `plan_pricing` setting nothing wrote: every tenant saw the hard-coded catalogue and "No subscription invoices yet". Both now come from the plan catalogue, the subscription and the recorded invoices. (2) ~~The Plan page's naira prices (`monthly_price_ngn`) were constants with no source; under D10 list prices are USD, so the field is now `null` and the page shows each amount in its own currency.~~ Superseded: #221 brought the naira prices back from the `plan_pricing` setting, and since migration 096 (2026-12-03) they come from the plan version's `price_ngn_minor` (see "Plan prices from one source" below). (3) Wire changes on `GET /v1/tenants/me/plan`: new `plan_version`, `price_minor`, `currency`; each plan gains `version`, `price_minor`, `currency`, `billing_cycle`, `features`; each invoice is `{id (number), period, amount_minor, currency, amount_usd, amount_ngn, status (issued|overdue|paid), issued_at, due_at, paid_at}`. (4) Invoices and subscriptions are deleted with the tenant 90 days after offboarding (they cascade); keep copies in your accounting system.

Covered by `tests/unit/test_platform_admin_phase4a.py`, `tests/db/test_revenue.py` and the frontend tests in `pages/platform/revenue/`, `tenant360/SubscriptionTab.test.tsx` and `tenant-admin/TenantPlan.test.tsx`.

### Plan prices from one source (migration 096, 2026-12-03)

**Why.** After Phase 4a and #221 a plan's price lived in two places: the plan version's USD `price_minor` (subscriptions, invoices, revenue) and the `plan_pricing` platform setting (the naira and dollar prices the tenant Plan page showed and Settings → Plans edited). They disagreed (version 1 seeded at 99 / 299 / 799 USD; the setting's defaults 52 / 138 / 345 USD and ₦75,000 / ₦200,000 / ₦500,000), and a price edited in Settings skipped the second admin that D4 requires. Decision: the plan versions are the one source; the naira price sits beside the USD one on each version.

**What.** `plan_version.price_ngn_minor` (kobo, same cycle as `price_minor`, nullable = no naira price). Migration 096 backfills every version from the setting (else the default catalogue) and aligns version 1 of each tier that still held 088's seed price and description to the catalogue tenants were shown; a version anyone changed is left alone. `shared/tier_limits.get_all_plan_pricing` reads each tier's active version (the default catalogue only when the read fails); the `plan_pricing` setting is no longer read. A change to the naira price is a price change: `plan_price_change`, second admin, existing tenants keep their version.

**Settings → Plans** (`PUT /v1/platform/plans/{tier}`): limits, `name` and `description` make one new version at once (`plan_catalog.update_details`; tenants on the current version move with it). A price field (`monthly_price_ngn`, `monthly_price_usd`, `price_minor`, `price_ngn_minor`, `currency`, `billing_cycle`) is refused with 422 `PLAN_PRICE_NEEDS_APPROVAL`; the page shows the price read-only with a link to Plans. An unchanged save is 422 `PLAN_VERSION_UNCHANGED` (it used to make a redundant version).

**Wire changes.** `GET /v1/platform/plan-versions`: each version gains `price_ngn_minor`; `POST …/plan-versions/{tier}` accepts it. `GET /v1/platform/plans`: each `pricing[tier]` is `{name, version, monthly_price_usd, monthly_price_ngn, description}` from the active version (`monthly_price_ngn` may be `null`). `GET /v1/tenants/me/plan`: `monthly_price_ngn` is the tenant's own version's naira price (it was always `null`); each plan's `monthly_price_ngn` comes from that tier's active version (it came from the setting) and each plan gains `price_ngn_minor`; `monthly_price_usd` is `null` for a version not priced in USD.

**Implementation notes / ground-truth gaps found (2026-12-03).** (1) Settings → Plans changed prices with no second admin (it wrote `plan_pricing` directly), against D4. Fixed: prices are refused there. (2) Tenants saw the plan version's dollar price beside the setting's naira price, which did not match (version 1 said $99, the naira figure ₦75,000 matched $52). Fixed: both come from the version. (3) ~~Still open: version 1's limits (088 seed, e.g. 10 starter seats) differ from #221's `TIER_LIMITS` (5).~~ Closed by migration 097 (2026-12-06), see "Version 1 limits aligned" below.

Covered by `tests/unit/test_plan_price_source.py`, `tests/unit/test_tier_entitlements.py`, `tests/db/test_revenue.py` and the frontend tests `PlatformSettings.test.tsx` and `revenue/PlatformPlans.test.tsx`.

### Automatic subscription invoices (migration 099, 2026-12-06; ADR-013)

**Why.** Decision D1 had a platform admin raise every invoice outside ShipX and record it by hand. The owner decided that ShipX invoices its own subscriptions in naira and that tenants pay through Paystack (cost and monetization analysis). `services/tenant_management/invoicing.py`.

**Issuing.** The hourly `subscription_billing` job (`invoicing.run`, between trials and dunning) issues the current period's invoice for every `active` subscription of a tenant that is not offboarded:
- **Period:** anchored on `COALESCE(converted_at, started_at)`, as long as the version's cycle (1, 3 or 12 months; the 31st clamps to the month's end).
- **Amount and terms:** the version's `price_ngn_minor`, `currency = 'NGN'`, due 7 days after issue, `source = 'auto'`, `plan_version_id` set, and `line_items = [{"kind": "plan", "description", "amount_minor"}]`.
- **Skipped:** a period covered by a non-void manual invoice, and a version with no naira price (logged). Trials, expired and cancelled subscriptions are not invoiced.
- **Idempotent:** a unique index on `(tenant_id, period_start)` for automatic invoices, void ones included, so a voided automatic invoice is not issued again. Nothing is back-billed.
- **On issue:** audit `SUBSCRIPTION_INVOICE_ISSUED` (no actor), and an in-app notification to the tenant's admins.

**Paying.**

| Method | Path | Body | Who | Result |
|---|---|---|---|---|
| POST | `/v1/tenants/me/plan/invoices/{invoice_id}/pay` | `{callback_url?}` (our origins only) | tenant_admin | `{authorization_url, access_code, reference, amount_ngn, invoice_number}`: Paystack checkout in ODUM's account (platform key), reference `SUB-{invoice_id}.{nonce}`. ODUM bears Paystack's fee. 422 `INVOICE_NOT_OPEN`, `SUBSCRIPTION_INVOICE_NOT_NAIRA`, `PLATFORM_PAYSTACK_NOT_CONFIGURED`, `TENANT_EMAIL_MISSING`, `BR-PAY-INIT-005`; 404 another tenant's invoice |
| POST | `/v1/tenants/me/plan/invoices/{invoice_id}/verify` | `{reference}` (`SUB-{id}.{nonce}`) | tenant_admin | `{gateway_status, status}`: asks Paystack directly, then settles. 422 `BR-PAY-VERIFY-001` when the reference names another invoice |

**Settling** (`invoicing.settle_payment`). This runs from the payment webhook, where a `SUB-` reference is verified with the platform key and never treated as a billing payment, and from `verify`. A successful naira charge of at least the invoice amount (±₦1) marks it `paid`, with `paid_at` and `payment_reference`. It is audited `SUBSCRIPTION_INVOICE_PAID` (`via: paystack`), stops dunning (`dunning.settle`), and notifies the admins. A repeat is a no-op. A short charge is logged and leaves the invoice open.

**Wire changes.**
- Platform invoice views (`GET …/tenants/{id}/subscription` and revenue) gain `source`, `plan_version_id`, `line_items` and `payable_online`.
- Each invoice on `GET /v1/tenants/me/plan` gains `invoice_id` (`id` stays the number), `payable_online`, `source` and `line_items`.

**Implementation notes / ground-truth gaps found (2026-12-06).** (1) The tenant Plan page's invoice rows carried only the number, so nothing could act on an invoice; they now carry its id. (2) The callback-URL origin check lived only inside the customer checkout; it is now `shared.origin_guard.callback_url_allowed`, shared by both checkouts. Covered by `tests/unit/test_subscription_invoicing.py`, `tests/db/test_subscription_invoicing.py` and `TenantPlan.test.tsx`.

### Activity log window by plan (2026-12-06)

**Why.** This is the cost and monetization analysis's retention ladder. The owner decided on 2026-12-06 that the window **limits what the tenant sees; the records are kept**, so ShipX can still investigate fraud or a dispute, and an upgrade brings the history back.

**What.**
- `shared.tier_limits.AUDIT_LOG_VISIBLE_DAYS` sets the window: 30 days on Starter, 365 on Business, and unlimited (`None`) on Enterprise.
- `GET /v1/tenant/activity` (`tenants.list_tenant_activity`) adds `created_at >= today − window` to every query, whatever `created_after` the caller sends. That includes the staff profile's per-person feed.
- Nothing is deleted, and no migration is needed.
- The full tenant data export is an Enterprise feature, and Enterprise has no window.

**Wire change.** `GET /v1/tenants/me/quota` gains `audit_log_days` (`30`, `365` or `null`).

**Frontend.** `ActivityLog.tsx` shows "Your plan shows the last N days of activity. Older records are kept, not deleted." when there is a window.

Covered by `tests/unit/test_audit_retention_by_plan.py`, `tests/db/test_audit_retention_by_plan.py` and `ActivityLog.test.tsx`.

### Paying ahead: quarterly and annual (migration 102, 2026-12-06)

**Why.** The owner decided on 2026-12-06 that a year is two months free (10 × monthly) and a quarter is 10% off (3 × monthly × 0.9). A tier has one active plan version, so the discounts are prices on the version, not separate versions.

**Prices.**
- `plan_version.price_ngn_quarterly_minor` and `price_ngn_annual_minor` hold the prices, backfilled for every monthly version with a naira price. For Starter that is ₦202,500 a quarter and ₦750,000 a year.
- Both are in `plan_catalog._COMMERCIAL`, so changing them is a price change: it needs a second admin, and Settings → Plans refuses them (`PLAN_PRICE_NEEDS_APPROVAL`).
- `POST /v1/platform/plan-versions/{tier}` accepts both, and the Plans editor has "Quarter paid ahead" and "Year paid ahead" fields for monthly versions.

**The tenant's cycle.**
- `tenant_subscription.billing_cycle` is the cycle paid on (`monthly`, `quarterly` or `annual`); a version priced per year is always annual.
- `pending_billing_cycle` records a switch the tenant asked for. `cycle_anchor` is where the current cycle started.
- The billing job applies a pending switch at the start of the first period not yet invoiced. That day becomes the new anchor, so a period already paid is never billed again, and the invoice is for the new cycle at its price ("a year paid ahead").
- Cancelling extra seats ends them at the end of the period on the cycle paid on.

| Method | Path | Body | Who | Result |
|---|---|---|---|---|
| POST | `/v1/tenants/me/plan/billing-cycle` | `{billing_cycle: monthly \| quarterly \| annual}` | tenant_admin | `{billing_cycle, pending_billing_cycle}`: a switch from the next period. Asking for the current cycle cancels a pending switch. 422 `BILLING_CYCLE_NOT_OFFERED` |

**Wire changes.**
- `GET /v1/tenants/me/plan` gains `billing: {billing_cycle, pending_billing_cycle, options: [{cycle, price_minor, saving_minor}], currency}`, or `null`.
- Plan versions gain `price_ngn_quarterly_minor` and `price_ngn_annual_minor`.

**Implementation notes / ground-truth gaps found (2026-12-06).** MRR and ARR still use the version's USD list price (D10); paying ahead changes the naira collected, not the list revenue. Covered by `tests/unit/test_prepay_cycles.py`, `tests/db/test_prepay_cycles.py`, `TenantPlan.test.tsx` and the revenue tests.

### Paid add-ons (migration 101, 2026-12-06)

**Why.** These are the cost and monetization analysis's bridges, so a growing tenant isn't blocked before it changes plan. `services/tenant_management/addons.py`.

**Offers.**

| Add-on | Starter | Business | Enterprise |
|---|---|---|---|
| Extra containers, this calendar month (one-off) | ₦18,000 each | ₦14,000 each | agreed terms, set as a limit override |
| Extra staff seats, monthly until cancelled | not offered | ₦10,000 each, at most 5 in all | agreed terms, set as a limit override |

**Buying.** One statement raises a `purchase` invoice and a `pending_payment` row in `tenant_addon` tied to it. When the invoice is paid (`invoicing.fulfil_purchase_safely`, online or by hand), the add-on becomes `active` from that day: containers until the month's end, seats until cancelled. A voided invoice voids its pending add-on.

**Limits.** `shared.tier_limits` adds active add-ons on top of the plan limit, or on top of the override when there is one: seats to `users`, containers to `containers_per_month`. An unlimited dimension stays unlimited. `effective_limits_for` now makes four reads.

**Renewal.** Active recurring seats bought before a billing period are a line item on that period's invoice. Cancelling sets `ends_on` to the end of the current billing period, with no refund. The billing job marks add-ons past their end as `ended`, and returns `addons_ended`.

| Method | Path | Body | Who | Result |
|---|---|---|---|---|
| POST | `/v1/tenants/me/plan/addons` | `{kind: extra_containers \| extra_seats, quantity: 1..50}` | tenant_admin | 201 `{invoice_id, number, addon_id, amount_minor, currency}`. 422 `ADDON_NOT_OFFERED`, `ADDON_LIMIT_REACHED` |
| POST | `/v1/tenants/me/plan/addons/{id}/cancel` | none | tenant_admin | `{id, kind, quantity, ends_on}`. 404 when it is not this tenant's active, uncancelled seats. Audit `TENANT_ADDON_CANCELLED` |

**Wire change.** `GET /v1/tenants/me/plan` gains `addons: {offers: [{kind, unit_price_minor, recurring, dimension, max_quantity, currency}], held: [{id, kind, quantity, unit_price_minor, recurring, status, starts_on, ends_on}]}`, or `null`.

**Implementation notes / ground-truth gaps found (2026-12-06).** The white-label custom domain add-on (₦60,000 a month on Business) is not built: the custom domain was removed in migration 082, and the analysis marks it Phase 2. Covered by `tests/unit/test_paid_addons.py`, `tests/db/test_paid_addons.py` and `TenantPlan.test.tsx`.

### Message overage and credit packs (migration 100, 2026-12-06)

**Why.** The owner decided (2026-12-06) that the monthly message quota (`messages_per_month`) never stops a message. What goes over it is billed. Before this, only announcements stopped at the quota, and every operational alert kept sending at ODUM's cost. `services/tenant_management/usage_billing.py`.

**Month close.** The hourly billing job (`invoicing.run`) closes the previous calendar month from the 2nd of the next. For each active subscription:
- WhatsApp and SMS sent over the quota (from `usage_record`; the effective limit, overrides included) come out of the tenant's message credits first, as a `usage` entry in `message_credit_ledger`.
- The rest is a `message_overage` row in `usage_charge`, at the tier rate in kobo per message: ₦25 Starter, ₦20 Business, ₦20 Enterprise. The `message_overage_rates` platform setting overrides a tier's rate, for an agreed Enterprise rate.
- Both are written in one statement, and only while the month has neither. A month closes once, and credits bought after a close are not drawn against it.
- Trials are not charged.

**Invoicing the charges.** The next period invoice takes every pending charge as a line item (`kind: message_overage`), in the same statement that issues it. A subscription not billed monthly gets its own `source = 'usage'` invoice when charges are pending, so an annual plan doesn't carry overage for a year.

**DVA verification fees billed to the tenant** (migration 108, journey audit Phase 1a, owner decision JD-1, 2026-12-08):
- A customer's bank transfer to an ODUM-managed DVA with no quote settles wholly to the tenant's subaccount, so ODUM's verification fee could not come out through Paystack. The webhook records it on `platform_fee_ledger` as `billed_to_tenant` (`13_api_payment_release.md`).
- From the 2nd of the next month, `usage_billing.close_dva_fees` turns a month's such fees into one `dva_fee` usage charge per tenant (`quantity` = transfers, `unit_price_minor` 0), in one statement. Unique per tenant and month, so a rerun is a no-op.
- It is invoiced like overage: the line reads "Verification fees on N bank transfers received without a quote in Mon YYYY".
- Trials are included, because the fee is the customer's and not a plan charge, so it waits for the tenant's first invoice. Offboarded tenants are skipped.

**Credit packs.**

| Method | Path | Body | Who | Result |
|---|---|---|---|---|
| POST | `/v1/tenants/me/plan/message-credits` | `{packs}` (1 to 50) | tenant_admin | 201 `{invoice_id, number, amount_minor, currency: "NGN", credits}`: a `source = 'purchase'` invoice for `packs × 1,000` messages at the tier rate. Pay it with `…/invoices/{invoice_id}/pay`. 422 `CREDIT_PACKS_OUT_OF_RANGE` |

The credits are granted when the invoice is paid, once (a unique index per invoice). Paying online (`invoicing.settle_payment`) and marking it paid by hand (`subscriptions.mark_paid`) both grant them.

**Wire change.** `GET /v1/tenants/me/plan` gains `message_credits: {balance, pack_size, pack_price_minor, overage_rate_minor, pending_overage_minor, currency}`, or `null` when it can't be read.

**Behaviour change.** `shared.notifications.enqueue_notifications` no longer holds an announcement back at the quota (`monthly message quota reached` is gone). The 80% mark is still logged.

**Implementation notes / ground-truth gaps found (2026-12-06).** (1) At the quota, only announcements stopped, so ODUM paid for every operational alert over a tenant's quota with nothing recovered. (2) `created()` needs a `location`; the new 201 route passes `/v1/tenants/me/plan`. Covered by `tests/unit/test_message_overage.py`, `tests/db/test_message_overage.py` and `TenantPlan.test.tsx`.

### Version 1 limits aligned (migration 097, 2026-12-06)

**Why.** Version 1's limits were 088's placeholders (seats 10 / 50 / unlimited, containers 5 / 25 / unlimited, storage 5 / 25 / unlimited GB), and those are the limits enforced, so the published tiers in `TIER_LIMITS` (and the cost and monetization analysis) were not. Warehouses and messages already applied, because a version's limits sit on top of `TIER_LIMITS`.

**What.** Version 1 of each tier still holding the seed now holds every published limit:

| Tier | Seats | Containers / month | Storage | Warehouses | Messages / month |
|---|---:|---:|---:|---:|---:|
| Starter | 5 | 5 | 5 GB | 2 | 1,500 |
| Business | 20 | 15 | 25 GB | 5 | 6,000 |
| Enterprise | 100 | 40 | 100 GB | unlimited | 18,000 |

A version anyone changed is left alone. A tenant on an aligned version whose usage (staff seats, containers created this month, stored GB) is above a lowered limit gets a `tenant_limit_override` at the **old** limit for that dimension, expiring in 90 days, reason "Usage was above the new plan limit when migration 097 aligned the plan; the old limit is kept for 90 days". It shows in the overrides register: extend it, move the tenant up a plan, or let it lapse. No wire-format change.

**Implementation notes / ground-truth gaps found (2026-12-06).** Enterprise was unlimited on seats, containers and storage; it is now 100 / 40 / 100 GB, with larger customers given a per-tenant override, as the analysis prices them. Covered by `tests/unit/test_plan_limits_alignment.py` and `tests/db/test_revenue.py`.

### Trials and dunning (platform audit Phase 4b, 2026-12-01)

**Why (PA-15, PA-18, C-04, C-14; decision D8).** `default_trial_days` was a setting nothing used, and nothing followed up an overdue invoice. `services/tenant_management/trials.py`, `dunning.py`, the hourly `subscription_billing` job; migration 091.

**Trials.** A trial is a subscription state, not a tenant state: `tenant_subscription.status` `trialing` until `trial_ends_at`, then `expired` if it was not converted (also `expired`, not `cancelled`, when a trial tenant is offboarded: it never paid, so it is not churn). A tenant on trial is an `active` tenant everywhere else, so every `tenant.status = 'active'` check is unchanged. (The audit plan had put the trial on `tenant.status`; the subscription, added in 4a, is the right home.) The console's onboarding form ticks "Start with a free trial" and fills the length from `default_trial_days` when that is set; the API only starts a trial when `trial_days` is sent. Every hour the job emails the tenant's admins and its primary contact 7 days and 1 day before the end (each once: `trial_reminders_sent`), and when the end passes marks the trial `expired` and suspends the tenant with the new `trial_ended` category (the usual suspension notices; data kept). A tenant already suspended for something else is only marked expired. A platform admin with `plans` converts (paid from that day; the renewal date counts from it) or extends the trial; either lifts a `trial_ended` suspension, and only that one. Trials count in neither MRR nor ARR. Audit: `TRIAL_REMINDER_SENT`, `TRIAL_EXPIRED`, `TRIAL_CONVERTED`, `TRIAL_EXTENDED`.

**Dunning.** Each issued invoice past its due date moves through `subscription_invoice.dunning_stage`: reminders at 1, 7 and 14 days overdue (stages 1–3; the third says the account may be suspended), then at 21 days, and no sooner than 7 days after the final reminder, ShipX **proposes** suspending the tenant (stage 4): a `non_payment_suspension` approval with no requester (`platform_approval.requested_by` is now nullable) that every approver is emailed about and that waits 7 days. Only the latest reminder due is sent, so an invoice recorded already 20 days late gets the final reminder, not three. **Nothing suspends a tenant for non-payment unless a person approves it.** On approval the suspension is scheduled 3 days ahead (the tenant's admins are told the date) after checking that something is still overdue (422 `NOTHING_OVERDUE` otherwise). A platform admin can also propose it at any stage from the Revenue page or Tenant 360 (step-up; a second admin approves). When the last overdue invoice is paid or voided, the open proposal is withdrawn and a scheduled non-payment suspension is cancelled; one already in force waits for a person to lift it (`paid`/`void` now return `dunning: {overdue_left, proposal_withdrawn, suspension_cancelled, suspended_for_non_payment}`). Audit: `SUBSCRIPTION_INVOICE_REMINDER_SENT`, `NON_PAYMENT_SUSPENSION_PROPOSED`, plus the approval and suspension rows.

**Wire changes.** `GET …/tenants/{id}/subscription`: the subscription gains `trial_ends_at`, `trial_reminders_sent`, `converted_at`, and `status` can be `trialing` or `expired`; each invoice gains `dunning_stage`, `dunning_last_at`, `dunning_approval_id`, `days_overdue`. `GET /v1/platform/revenue` gains `past_due` (every overdue invoice with its tenant and `proposal_status`), `trialing` (count) and `trials` (running, and ended unconverted in the last 30 days). `GET /v1/tenants/me/plan` gains `subscription_status` and `trial_ends_at`; `renewal_date` is `null` during a trial. Approvals: `requested_by` and `requested_by_name` can be `null`; new action `non_payment_suspension`. `GET /v1/platform/tenants/{id}/summary`: `open_issues` gains `overdue_invoices` and `trial`, and the timeline shows trial and proposal events.

**Implementation notes / ground-truth gaps found (2026-12-01).** (1) `default_trial_days` was stored and validated but read by nothing; it now pre-fills the onboarding form. (2) Suspension emails, trial reminders and invoice reminders share `shared/tenant_admins.email_tenant_admins` (it was a private helper in `suspensions.py`). (3) Plan subscriber counts and "move tenants" now include trials (`active` or `trialing`); before 4b there were none to miss.

Covered by `tests/unit/test_platform_admin_phase4b.py`, `tests/db/test_trials_dunning.py` and the frontend tests `tenant360/SubscriptionTab.test.tsx`, `revenue/PlatformRevenue.test.tsx`, `PlatformTenantList.test.tsx`, `PlatformApprovals.test.tsx`, `CreateTenantPage.test.tsx`, `tenant-admin/TenantPlan.test.tsx` and `lib/dunning.test.ts`.

### Overrides register and feature flags (platform audit Phase 4c, 2026-12-01)

**Why (PA-19, C-15, C-16).** A per-tenant limit override was a platform setting with no reason and no end, so a favour for one season became permanent and nobody could say why it was there; and there was no way to release a feature to some tenants first. `services/tenant_management/limit_overrides.py`, `flags.py`, `shared/feature_flags.py`; migration 092.

**Overrides.** Each override (`tenant_limit_override`) is one limit (`users`, `containers_per_month`, `storage_gb`, and since the tier update in #221 `warehouses` and `messages_per_month`) for one tenant, with the value, a **reason** and an **end date** (1 hour to 365 days ahead), and who set it. A new one for the same limit replaces the one in force; **Remove** ends one now (with a reason). An override stops counting the moment it expires (`shared/tier_limits` reads only unexpired rows); the 15-minute `platform_approvals` job then marks it `lapsed` and audits `QUOTA_OVERRIDE_LAPSED` with ShipX as the actor. Set and remove are audited `QUOTA_OVERRIDE_SET` / `QUOTA_OVERRIDE_CLEARED` with before and after. `GET /v1/platform/overrides` is the register across tenants (the Plans → Limit overrides page).

**Feature flags vs tier entitlements.** The tier update (#221) added *entitlements*: what each plan includes, fixed in `shared/tier_limits` (`BUSINESS_FEATURES`, `ENTERPRISE_FEATURES`, `require_tier_feature` → 403 `FEATURE_NOT_AVAILABLE`, `<FeatureGate>`). Flags are a different tool: switches for features being released, changed without a deploy. They do not replace each other; a sold feature that is rolled out gradually checks both.

**Feature flags.** A flag has a key (what the code checks), a description, a global default and optional per-plan values; a tenant may have its own value with a reason. The most specific wins: tenant, then plan, then default (`shared/feature_flags.resolve`). Backend code calls `shared.feature_flags.is_enabled(key, tenant_id)` (one query per tenant, cached 30 seconds per process; a failed read means every flag off); the tenant app calls `GET /v1/tenants/me/features` (any tenant user, customers included; keys only) through `useFeatureFlag(key)`. Audit: `FEATURE_FLAG_CREATED|UPDATED|DELETED` (before and after), `FEATURE_FLAG_TENANT_SET|CLEARED`.

**Wire changes.** `POST /v1/platform/tenants/{id}/quota-override` is **gone** (404); the Tenant 360 Usage tab uses the overrides routes. New tenant route `GET /v1/tenants/me/features` → `{enabled: [key, …]}`.

**Implementation notes / ground-truth gaps found (2026-12-01).** (1) Migration 092 moved every `quota_override:{tenant_id}` setting into the register, one row per limit, with the reason "Set before overrides needed a reason (moved from the settings by migration 092)" and an end 90 days from the migration; settings for tenants that no longer exist, and non-limit keys, were dropped. **Review them before they lapse** (runbook). (2) Platform roles that could set the old override (`plans`) are the ones that can add or remove overrides and change flags; `finance` and `support` read only.

Covered by `tests/unit/test_platform_admin_phase4c.py`, `tests/db/test_overrides_flags.py` and the frontend tests `tenant360/LimitOverridesCard.test.tsx`, `tenant360/TenantFlagsCard.test.tsx`, `revenue/PlatformOverrides.test.tsx`, `revenue/PlatformFeatureFlags.test.tsx`, `hooks/usePlatformControls.test.tsx`.

### Security area: audit log and security events (platform audit Phase 5a, 2026-12-01)

**Why (PA-05, PA-06, PA-12, PA-20, C-31, C-32).** The audit log could filter only by tenant and action, could not be searched or exported, and there was nowhere to see what the backend refused. `services/tenant_management/platform_security_views.py`, `shared/security_events.py`; migration 093.

**Audit log (C-31).** Adds the actor filter (a platform admin; matched through their current and previous identity subjects), a date range (UTC days, end inclusive), server-side search (action, details, tenant name, request id; `%` and `_` match literally) and **Export CSV** for the same filters: up to 10,000 rows with before and after as JSON, formula cells neutralised (`shared/csv_safety`). Exporting writes `PLATFORM_AUDIT_EXPORTED` with the filters and row count.

**Security events (C-32).** `shared/security_events.record` writes one `security_event` row where the backend refuses something or starts a support session: `rate_limited` (from `shared/rate_limit`: the policy and a 12-character hash of what it counted, plus the client address for per-address limits; never the raw identifier, which may be an email), `step_up_failed` (platform or tenant re-authentication), `cross_tenant_refused` (`TenantContext.assert_tenant_scope`), `permission_refused` (`assert_platform_permission`; since 2026-12-08 also reason `not_session_owner` for another admin's support session), `impersonation_started`, `ended_session_token` (a support session used after it ended; since Phase 3 the session id in `X-Support-Session`, not a token). The request id, tenant and user come from the log context. Recording never raises or blocks the request; the same event is written at most once a minute per process; and nothing is written where `SECURITY_EVENTS=off` (the AWS auth Lambda, outside the VPC). Kept 180 days: the daily `data_cleanup` job calls `purge_security_events(180)`; the app role can only `SELECT` and `INSERT`.

**Not covered: failed sign-ins.** Sign-in happens between the browser and Cognito (or Entra), so the backend never sees a wrong password; the plan's "failed sign-ins" need a provider-side source (runbook, open decision 7).

**Implementation notes / ground-truth gaps found (2026-12-01).** (1) Migration 059's default privileges give `logistics_app` every privilege on each new table, so the `GRANT`s in later migrations never limited it: 088's commercial tables and 092's `tenant_limit_override` were deletable although documented as not. Migration 093 (and a fix to 092) revoke `DELETE`/`TRUNCATE` there and `UPDATE`/`DELETE`/`TRUNCATE` on `security_event`; foreign-key cascades still remove rows with a deleted tenant (they run as the table owner). (2) `occurred_at` joined the pagination sort allowlist.

Covered by `tests/unit/test_platform_admin_phase5a.py`, `tests/db/test_security_area.py` and the frontend tests `PlatformAuditLog.test.tsx` and `security/SecurityEvents.test.tsx`.

### Data requests and the onboarding pipeline (platform audit Phase 5b, 2026-12-01)

**Why (PA-18, PA-21, C-27, C-33).** There was no one place to answer "what did we do with this person's or this tenant's data", and leads had no owner, notes or age. `services/tenant_management/data_requests.py`, `onboarding_pipeline.py`; migration 094.

**Data requests (C-33).** A read model over records that already exist, no new table: customer `EXPORT` and erasure (`DELETE` with `after_state.anonymised`) rows of each tenant's `audit_log`; `tenant_offboarding_export`; offboarded tenants' `deletion_scheduled_at`; and the `TENANT_DATA_DELETED` platform audit row once a tenant is gone. Each row: kind, tenant (name joined), subject by id only, who asked (id and role), requested, done or due, state. Read in the `PLATFORM` scope.

**Onboarding pipeline (C-27).** A lead now has an owner (an active platform admin), a one-line next step, the team's notes (`onboarding_request_note`, append-only; the lead's own `notes` from the public form are untouched) and a stage history (`onboarding_request_stage`), kept by a trigger on every status change, including provisioning a tenant from the lead. `pipeline` reports open leads per stage with their median age there and how many lack an owner, the median days leads spent in each stage, and for leads received in the last 90 days the conversion rate (provisioned over provisioned + rejected) and median days to provision. Owner and next-step changes are audited `ONBOARDING_REQUEST_UPDATED` with before and after; notes `ONBOARDING_REQUEST_NOTE_ADDED`.

**Implementation notes / ground-truth gaps found (2026-12-01).** (1) The daily cleanup recorded each tenant deletion with `log_audit(tenant_id="PLATFORM", …)`; `audit_log.tenant_id` is a UUID foreign key to `tenant`, so every insert failed and `log_audit` swallowed it: **no deletion was ever recorded**. It now writes `TENANT_DATA_DELETED` to the platform audit log with the tenant's id in its details. (2) The detail route had to keep the lead's own `notes` (a string) apart from the team's notes, hence `team_notes`. (3) Wire change: `PATCH` returns the lead in full (with `team_notes` and `stages`), not the bare row; the frontend's `updateOnboardingRequest(id, body)` takes an object.

Covered by `tests/unit/test_platform_admin_phase5b.py`, `tests/db/test_pipeline_and_data_requests.py`, `tests/db/test_offboarding_lifecycle.py` (the deletion row) and the frontend tests `OnboardingRequests.test.tsx` and `security/DataRequests.test.tsx`.

### Default notification templates (platform audit Phase 5c, 2026-12-01)

**Why (PA-19, C-35, FR-TN-016).** There was no platform-level wording: each tenant either saved its own or got text hard-coded in the notification service, and a tenant's template list held only what it had saved, so a new tenant had nothing to edit. `services/tenant_management/notification_defaults.py`; migration 095. Full description, routes and the variable syntax in `15_api_notifications.md` ("Notification Template Management API").

**What changed.** `platform_notification_template` holds ShipX's default per event and channel; sending resolves tenant → platform default → built-in. Platform admins (`settings`) edit the defaults on Settings → Message templates; the tenant list now returns every event with its `source`; `DELETE` resets a tenant's own; both editors refuse a body that would not render.

**Implementation notes / ground-truth gaps found (2026-12-01).** (1) The tenant editor inserted `{{variable}}`, which the renderer refuses, so templates built with its buttons were sent as a generic message; it now inserts `{variable}` and offers the event's own variables. (2) Wire change: `GET /v1/tenant/notification-templates` returns every event, with `source`, `default_*` and `placeholders`; `PUT` returns that item.

Covered by `tests/unit/test_platform_admin_phase5c.py`, `tests/db/test_notification_defaults.py` and the frontend tests `PlatformNotificationTemplates.test.tsx` and `tenant-admin/NotificationTemplates.test.tsx` (new).

### Platform Plans, Quota Overrides & Provider Gateways (added 2026-07-09)

| Method | Path | Purpose | Roles |
|---|---|---|---|
| GET | `/v1/platform/plans` | Each tier's limits: since Phase 4a its active plan version's limits (same `{plans: {tier: limits}}` shape); `pricing[tier]` `{name, version, monthly_price_usd, monthly_price_ngn, description}` from the active version since migration 096 (it read the `plan_pricing` setting); `features` | read |
| PUT | `/v1/platform/plans/{tier}` | Change a tier's limits (partial), `name` or `description`. Since Phase 4a this creates a new plan version at the same price and moves the current version's tenants to it (it used to write the `plan_limits` setting). Since migration 096 a price field is 422 `PLAN_PRICE_NEEDS_APPROVAL` (use `POST /v1/platform/plan-versions/{tier}`); nothing changed is 422 `PLAN_VERSION_UNCHANGED` | plans |
| POST | `/v1/platform/plans/{tier}/move-subscribers` | Move every tenant on an older version of the tier to the current one; `{tier, version, moved}`. Step-up (Phase 4a) | plans + step-up |
| GET | `/v1/platform/plan-versions` | The catalogue: `{tiers: [{tier, active, versions}]}`, each version `{id, tier, version, name, description, price_minor, price_ngn_minor, currency, billing_cycle, limits, features, status, created_at, retired_at, created_by_name, subscribers}` (Phase 4a) | read |
| POST | `/v1/platform/plan-versions/{tier}` | A new version. Body any of `{name, description, price_minor, price_ngn_minor, currency, billing_cycle, limits, features, confirm?}` (`price_ngn_minor`: the naira price in kobo, migration 096). A change to either price, the currency or the cycle is the `plan_price_change` two-person action (**202**; a sole admin types the tier for **200**) and existing tenants keep their version; anything else is made now (**200** `{outcome: "executed", result}`) and carries the current version's tenants. 422 `PLAN_VERSION_UNCHANGED`, `PLAN_VERSION_CHANGED`. Step-up (Phase 4a) | plans + step-up (+ approval for a price) |
| GET | `/v1/platform/revenue` | `{mrr_minor, arr_minor, active_subscriptions, by_plan, churn: {days, cancelled, rate, mrr_minor}, open_invoices, recent_invoices}`; amounts in minor units per currency (Phase 4a) | read |
| GET | `/v1/platform/tenants/{id}/subscription` | `{subscription, invoices}`: the version the tenant is on, `renews_on`, `monthly_amount_minor`, `on_current_version`; invoices with `state` `issued\|overdue\|paid\|void` (Phase 4a) | read |
| POST | `/v1/platform/tenants/{id}/invoices` | Record an invoice raised outside ShipX (D1). Body `{period_start, period_end, amount_minor, currency, issued_at?, due_at, notes?}`; numbered `SX-YYYY-NNNNN`. 201 (Phase 4a) | plans |
| POST | `/v1/platform/tenants/{id}/invoices/{invoice_id}/paid` | Body `{paid_at?, payment_reference?}`. 422 `INVOICE_NOT_OPEN` unless issued (Phase 4a) | plans |
| POST | `/v1/platform/tenants/{id}/invoices/{invoice_id}/void` | Void an issued invoice (raised in error); 422 `INVOICE_NOT_OPEN` (Phase 4a) | plans |
| POST | `/v1/platform/tenants/{id}/subscription/convert` | A running or expired trial becomes a paid subscription from today (`converted_at`, `started_at` = now); lifts a `trial_ended` suspension. Body `{note?}`. Returns the subscription. 422 `NOT_A_TRIAL`, `TRIAL_TENANT_OFFBOARDED` (Phase 4b) | plans |
| POST | `/v1/platform/tenants/{id}/subscription/extend-trial` | Body `{trial_ends_at (with timezone, 1 hour to 365 days ahead), reason}`. An expired trial runs again and its `trial_ended` suspension is lifted; reminders already due for the new date count as sent. 422 as above (Phase 4b) | plans |
| GET | `/v1/platform/overrides` | The overrides register: every limit override in force across tenants, soonest to end first; `?expiring_days=1..365` narrows it. `{overrides, expiring_soon, expiring_days}` (Phase 4c) | read |
| GET | `/v1/platform/tenants/{id}/overrides` | The tenant's overrides (in force first, then history) and `effective_limits` (Phase 4c) | read |
| POST | `/v1/platform/tenants/{id}/overrides` | Body `{dimension (users\|containers_per_month\|storage_gb\|warehouses\|messages_per_month), value (0–999999; whole except storage), reason (1–500), expires_at (with timezone, 1 hour to 365 days ahead)}`. Replaces one in force for that limit. 201, the tenant's overrides (Phase 4c) | plans |
| POST | `/v1/platform/tenants/{id}/overrides/{override_id}/remove` | Body `{reason}`. Ends an override in force now; 404 if none (Phase 4c) | plans |
| GET | `/v1/platform/tenants/{id}/features` | Every flag for the tenant: `{key, description, enabled, source (tenant\|plan\|default), tenant_value, reason, set_at, set_by_name}` (Phase 4c) | read |
| PUT | `/v1/platform/tenants/{id}/features/{key}` | Body `{enabled, reason}`: this tenant's own value (Phase 4c) | plans |
| DELETE | `/v1/platform/tenants/{id}/features/{key}` | Drop the tenant's own value; 404 if it has none (Phase 4c) | plans |
| GET | `/v1/platform/feature-flags` | Every flag `{key, description, default_enabled, plan_values, tenants_on, tenants_off, created_*, updated_*}`; `…/{key}` one (Phase 4c) | read |
| POST | `/v1/platform/feature-flags` | Body `{key (^[a-z][a-z0-9_]{2,59}$), description (1–300), default_enabled?, plan_values? (tier → bool)}`. 201; 409 on a duplicate key (Phase 4c) | plans |
| PATCH | `/v1/platform/feature-flags/{key}` | Any of `{description, default_enabled, plan_values}` (`plan_values` replaces the map) (Phase 4c) | plans |
| DELETE | `/v1/platform/feature-flags/{key}` | Delete the flag and every tenant's value for it. 204 (Phase 4c) | plans |
| POST | `/v1/platform/tenants/{id}/dunning/propose-suspension` | Ask a second admin to suspend the tenant for non-payment now (any overdue invoice). Body `{reason?, confirm?}` (`confirm` = slug, sole admin). 202 `pending_approval`, or 200 `executed` for a sole admin (the suspension is then scheduled 3 days ahead). 422 `NOTHING_OVERDUE`; 409 if one is already open. Step-up (Phase 4b) | tenant_lifecycle + step-up (+ approval) |
| ~~POST~~ | ~~`/v1/platform/tenants/{id}/quota-override`~~ | ~~Per-tenant limit override; empty body clears.~~ **Removed in Phase 4c** (migration 092): overrides now need a reason and an end date; see the overrides register (`…/tenants/{id}/overrides`) below | — |
| GET | `/v1/platform/tenants/{id}/users` | Staff users of a tenant (Tenant 360 Users & access tab; recovery and transfer routes above) | read |
| GET | `/v1/platform/tenants/{id}/config` | Read-only tenant config (webhook secret masked) | platform_admin |
| GET | `/v1/platform/settings/gateways` | All three provider configs, secrets masked | platform_admin |
| PUT | `/v1/platform/settings/{sms\|whatsapp\|email}-gateway` | Update provider config. A masked `****` secret in the body keeps the stored value | platform_admin |
| POST | `/v1/platform/settings/{kind}-gateway/test` | ~~Config-shape validation (required fields present), not a live provider call~~ Since Phase 3a (2026-11-29): a **real test send** through the provider that delivers `kind` in this deployment. Body `{destination}` (a phone number for sms/whatsapp, an email address for email; 422 otherwise). Returns `{channel, provider, success, destination (masked), message_id, error, tested_at}`; a provider refusal is `success: false` with its reason, not an error. 10 per admin per hour (429) | settings |

**Limit resolution** (see `shared/tier_limits.py::get_effective_limits`): ~~static `TIER_LIMITS` defaults → platform_settings `plan_limits` overrides → platform_settings `quota_override:{tenant_id}`~~ since Phase 4a: the limits of the plan version the tenant is subscribed to (else the tier's active version, else the static default) → ~~platform_settings `quota_override:{tenant_id}`~~ since Phase 4c the tenant's overrides in force (`tenant_limit_override`: active and not past `expires_at`). Migration 088 folded the `plan_limits` setting into each tier's version 1; it is no longer read. Overrides are partial and **fail open** to static defaults on infra errors (quota is a commercial limit, not a security boundary). Both `services/metering` limit checks and `GET /v1/tenants/me/quota` resolve through this chain.

**Gateway config contracts:** sms/Termii `{api_key*, sender_id}` · whatsapp/Meta `{access_token*, phone_number_id}` · email/Postmark `{server_token*, from_email}` (`*` = secret, masked on read; audit logs record field *names* only, never values).

**Ground-truth gap (found 2026-11-29, platform audit Phase 3a): nothing reads these stored gateway configs.** The send path (`services/notification/service.py`) uses environment variables for a different set of providers: Africa's Talking for SMS (not Termii), Meta for WhatsApp, and Amazon SES or Azure Communication Services for email (not Postmark). Saving a key here, even with a second admin's approval, changes nothing that is sent. The Providers page now says so and names the providers that actually send (`GET /v1/platform/ops/providers`), and the gateway test sends through those. Wiring the stored keys into the send path is a later decision; until then, keys are set in the deployment (`docs/runbook.md`).

## Key Business Logic

### Tenant Creation (POST /platform/tenants)
1. Validate request
2. Insert `tenant` record (status = 'active')
3. Create Cognito user for initial admin with `custom:tenant_id = {new_tenant_id}`
4. Create Cognito group `{tenant_id}:tenant_admin`
5. Add user to group
6. Insert `tenant_user` record — `id` is set explicitly to the Cognito `sub` returned in step 3, never left to `gen_random_uuid()`. `TenantContext.user_id` (every request's JWT `sub`) is used directly as `created_by`/`approved_by`/`rejected_by` with no resolution step, so this is load-bearing: if `id != cognito_sub`, every write by this user 500s on the FK.
7. Insert default `tenant_config` records (dollar_rate_markup, storage_fee, warehouse_address, cbm_rate, etc.)
8. Publish `TenantOnboarded` event
9. Log to `platform_audit_log`
10. Return tenant + admin user info

### Tenant Suspension (PATCH /platform/tenants/{id}/suspend)
1. Validate the body (category, reason, optional `effective_at` within 90 days), then require a step-up
2. Validate tenant exists and is 'active'
3. Insert the `tenant_suspension` row (422 if one is already open). **If `effective_at` is in the future:** status `scheduled`, the tenant stays active, `TENANT_SUSPENSION_SCHEDULED` is audited, admins are emailed the date; the `platform_approvals` job does steps 4–7 when it is due
4. Update `tenant.status = 'suspended'` (same transaction as the row)
5. Evict the status cache, end support sessions, publish `TenantSuspended`
6. Log `TENANT_SUSPENDED` to `platform_audit_log` (category, reason, suspension id)
7. Unless `notify_tenant` is false: the `tenant_suspended` notice to the primary contact (reason = category label) and an email to the other active admins
- **Note:** Suspended tenants have all API requests blocked by auth middleware (403 TENANT_SUSPENDED)

**Ground-truth gap found live, reported by the user (2026-09-09) while investigating a separate missing notification on payment-claim rejection — asked to check every notification in the app:** `tenant_onboarded`/`tenant_suspended` had full SMS/WhatsApp/email templates defined but no call site ever used either — `create_tenant` and `suspend_tenant` only published EventBridge events that were never wired into any routing rule. Both now call `enqueue_notifications` directly against the tenant's own `primary_contact_email`/`primary_contact_phone`, best-effort and never able to fail tenant creation/suspension itself. Full account in `15_api_notifications.md`. Tests: `TestCreateTenantNotifiesOnboarding`, and new cases in `TestSuspendTenant`, in `tests/unit/test_tenant_management.py`.

### User Creation (POST /tenant/users)
**Breaking change (2026-07-20, migration 039 — multi-role staff support):** request body
is now `{email, full_name, roles: TenantUserRole[], primary_role?: TenantUserRole}` —
the previous singular `role` field is gone, no dual-path back-compat (no production
tenants existed at the time of the change). `primary_role` defaults to `roles[0]` when
omitted; if provided it must be a member of `roles` (422 otherwise).

1. Validate request + check usage limits (starter: 10 users, business: 50)
2. Create Cognito user with `custom:tenant_id`, `custom:role` = primary role, temporary password
3. Insert `tenant_user` record with `role` = primary role — same `id = cognito_sub` rule as tenant creation above
4. `repository.set_user_roles()` — transactionally populate `tenant_user_role` with every role in `roles` (primary flagged `is_primary = TRUE`)
5. `CognitoClient.sync_user_groups(email, tenant_id, roles)` — diffs current vs. desired `{tenant_id}:*` groups and adds/removes to match (N=1 case of the same operation used by role updates below; replaces the old single `create_group_if_not_exists` + `add_user_to_group` pair)
6. If `'customer'` is one of `roles` and a customer record exists with matching email, link `customer.user_id` (set to the new `tenant_user.id`, i.e. also the Cognito sub)

### Updating Roles (PATCH /tenant/users/{id})
**Breaking change:** same `role` → `roles`/`primary_role` shape change as create. When
`roles` is present in the PATCH body:
1. `repository.set_user_roles()` replaces the user's `tenant_user_role` rows and mirrors
   the new primary role into `tenant_user.role`, transactionally.
2. `CognitoClient.sync_user_groups()` reconciles Cognito group membership to match —
   **this is the fix for a real, pre-existing bug:** before this change, editing a
   staff member's role updated the DB row and forced re-login
   (`global_sign_out`), but never touched actual Cognito group membership (no
   `remove_user_from_group` existed at all). A user re-derived their *old* role from
   their *old*, untouched group after re-login — role changes had no real effect on
   permissions. `sync_user_groups` is a genuine add/remove diff against
   `admin_list_groups_for_user`, scoped to this tenant's `{tenant_id}:*` groups only
   (never touches `platform_admin` or another tenant's groups).
3. `custom:role` Cognito attribute is updated to the new primary role.
4. `global_sign_out` is called — now it actually matters, since group membership
   genuinely changed.

Verified live against the local stack (Moto Cognito): seeded multi-role user
`amaka@acmeshipping.com` (Acme tenant, `nigeria_office_staff` + `warehouse_attendant`)
started with both Cognito groups; `PATCH /v1/tenant/users/{id} {"roles": ["warehouse_attendant"]}`
removed the `nigeria_office_staff` group (confirmed via `admin-list-groups-for-user`
before/after) and updated `custom:role`. A follow-up request gated to
`nigeria_office_staff` correctly 403'd afterward; a request gated to
`warehouse_attendant` still succeeded.

### Platform Admin Auth Structure
Platform admin requests use a distinct JWT structure from tenant users:
- `cognito:groups`: `"platform_admin"` (no tenant prefix — unlike tenant users which use `"{tenant_id}:{role}"`)
- `custom:tenant_id`: `"PLATFORM"` (bypasses per-tenant active/suspended check in auth middleware)

Since Phase 1 (2026-11-28) the group gets a token to the platform routes and no further: `get_tenant_context` resolves the caller to an active `platform_user` row (`shared/platform_directory.py`) and puts its id and role on the context (`platform_user_id`, `platform_role`). No row, or a disabled one, is 403 (`PLATFORM_ADMIN_NOT_ENROLLED` / `PLATFORM_ADMIN_DISABLED`); a directory outage is 503 (fail-closed). See "Platform admin directory, step-up and approvals" below.

Locally, set `X-Role: platform_admin` and `X-Tenant-ID: PLATFORM` to simulate platform admin access. The seed creates the matching owner row (subject `00000000-0000-0000-0000-000000000000`) and a second admin (`…0002`) for trying approvals.

### Tenant Status Transitions

| From | To | Endpoint | Notes |
|---|---|---|---|
| `active` | `suspended` | `PATCH …/suspend` | Blocks all tenant requests immediately (cache evicted). With a future `effective_at` the status changes when the `platform_approvals` job applies it; `DELETE …/suspension` cancels it first |
| `suspended` | `active` | `PATCH …/activate` | Lifts suspension; the suspension row ends as `lifted` |
| `active` | `offboarded` | `DELETE …/{id}` | Terminal — `offboarded_at` + `deletion_scheduled_at` (+90d) set |
| `offboarded` | `active` | `PATCH …/reactivate` | Re-onboarding only; `activate` is blocked for offboarded tenants |

**Update guard**: `PATCH /v1/platform/tenants/{id}` (update fields) is blocked for `offboarded` tenants — returns 410.

### PATCH /v1/platform/tenants/{id}/reactivate — Re-onboarding

Re-onboards an offboarded tenant under a **new agreement**. Distinct from `/activate` (which only lifts suspension).

**What it does:**
- Sets `status = 'active'`, stamps `reactivated_at = NOW()`, clears `deletion_scheduled_at`
- Evicts the tenant's cached status so requests unblock immediately
- Publishes `TenantReactivated` event to `logistics-events`
- Writes `TENANT_REACTIVATED` to `platform_audit_log`

**Response** includes a `notices` array with mandatory GDPR disclosures:
```json
{
  "tenant": { ... },
  "notices": [
    "CONSENT_REVERIFICATION_REQUIRED: Tenant admin must re-verify consent from all users under the new agreement.",
    "ANONYMISED_DATA_IRRECOVERABLE: Customer records anonymised during the offboarding period cannot be restored."
  ]
}
```

**GDPR considerations:**
- `reactivated_at` is the audit boundary — data processed after this timestamp operates under the new contract
- Anonymised customer records remain anonymised (Art. 17 erasure is irreversible)
- `tenant_user.consent_given_at` timestamps predate the new agreement — tenant admin must re-verify
- Financial records (billing, payments) are retained under legal obligation (Art. 6(1)(c)) and are immediately accessible on re-onboarding

### POST /v1/customers — Field Aliases
The create customer endpoint accepts `full_name` as an alias for the `name` field (normalised in the service layer). Both `{"name": "..."}` and `{"full_name": "..."}` are accepted.

### GET /v1/tenant/dollar-rate + /v1/tenant/cbm-rate — staff read access

**2026-11-17 (audit BE-11):** the dollar-rate response adds `rate_source` (`live` | `last_known` | `hardcoded`), and `fetched_at` is `null` for `hardcoded` (it used to be the request time). `DollarRateConfig` shows "last known rate, fetched …" or "built-in default, never fetched" and a warning banner whenever the rate is not live.

Writes (`PUT`) to these two rate endpoints remain **tenant_admin only**, but the **`GET`** was widened to also allow `china_office_staff` and `nigeria_office_staff` (handler `_dispatch`, special-cased ahead of the blanket `assert_role(TENANT_ADMIN)` on the `/v1/tenant/*` section). Reason: the China packing-list wizard shows a live shipping-price estimate computed from the CBM rate × FX rate, and Nigeria staff preview the same when billing. Least-privilege read-only widening — a shipping rate is neither PII nor a secret. Every other `/v1/tenant/*` path/method is unchanged.

### GET /v1/customers — derived `shipment_count`
The customer **list** endpoint returns a derived `shipment_count` per row: a correlated `COUNT(*)` over `packing_list` for that customer (one packing list = one customer's cargo on one container = one lifetime shipment). Used by the packing-list wizard's customer picker card ("N shipments lifetime"). Not stored; computed in `list_customers` via a subquery-wrapped query so pagination cursors stay unambiguous. The single-record `GET /v1/customers/{id}` does not include it.

### GET /v1/customers/stats — tenant-wide aggregates
Returns SQL-computed counts so the admin customer list's and dashboard's stat cards stay correct beyond the first loaded page (data scales to tens of thousands of rows). Must be matched **before** the `/v1/customers/{id}` branch in `_customer_routes` (segment `"stats"` is not a UUID). Response body:

```json
{ "total": 70, "active": 68, "anonymised": 2, "with_whatsapp": 10, "shipments": 372 }
```

- `active` = `COUNT(*) FILTER (WHERE anonymised_at IS NULL)`, `anonymised` its complement.
- `with_whatsapp` = `COUNT(*) FILTER (WHERE 'whatsapp' = ANY(notification_consent))`.
- `shipments` = `COUNT(*)` over `packing_list` (lifetime shipments across all customers), a second tenant-scoped query.

Both queries run through `execute_with_tenant` (RLS-scoped). Consumed by the frontend as `customersApi.stats()` (`CustomerStats`, `customerKeys.stats()`).

### Minimum CBM per item (2026-10-02)

`GET /v1/tenant/cbm-rate` now also returns `min_cbm_per_item` (float, default 0.1), and `PUT /v1/tenant/cbm-rate` accepts an optional `min_cbm_per_item` (`> 0`; omit to leave unchanged). It's stored in its own `tenant_config` key (`min_cbm_per_item` = `{"value": …}`), separate from the rate config, and read by the packing-list service (`shared/cbm_rate.get_min_cbm_per_item`) to floor each line item's CBM — see `08_api_packing_list.md`. Surfaced on the CBM-rate admin page.

### Container capacity presets (2026-10-01)

`GET /v1/tenant/container-capacities` returns the ten built-in presets (code constants, `is_custom: false`, synthetic `id: "default:<name>"`) merged with the tenant's custom rows (`is_custom: true`, UUID id), sorted by `capacity_cbm` descending. Each item: `{ id, name, capacity_cbm (float), recommended_cbm (float|null), is_custom }`. CBM values are serialized as floats (not Decimal strings) so the frontend can format them directly.

`POST` (tenant_admin) adds a custom preset — validates `name` (required, ≤100 chars), `capacity_cbm` (>0, ≤1000) and optional `recommended_cbm` (>0 and ≤ capacity). `PATCH /{id}` edits the recommended load: for a **custom** preset it updates the DB row (name/capacity/recommended all editable); for a **default** (`default:<name>` id) it stores a per-tenant override of just the recommended load in `tenant_config` under `container_capacity_overrides` (a `{name: recommended}` map applied in the list merge) — a default's name/capacity are physical constants and can't change, and `recommended_cbm: null` reverts a default to its built-in value. `DELETE /{id}` removes a custom preset; a `default:*` id returns 422 (`CAPACITY_DEFAULT_IMMUTABLE`). All audit-logged (`entity_type=container_capacity`). Consumed as `containerCapacitiesApi` (`list`/`create`/`update`/`remove`). The chosen preset's name + CBM are snapshotted onto the container at create time — see `10_api_tracking.md`.

### GDPR Endpoints

#### DELETE /v1/customers/{id} — Right to Erasure (Art. 17)
Soft-deletes the customer by nulling all PII fields:
- `name`, `email`, `phone`, `whatsapp`, `address`, `contract_details` → `NULL`
- `anonymised_at` → set to current timestamp
- Customer UUID is retained for referential integrity (billing, shipment records remain)
- Returns `204 No Content`
- **A customer's own request is refused while anything is still open (journey audit CU-15, owner decision JD-7 A, 2026-12-09):** 422 `rule_id: ACCOUNT_HAS_OPEN_ITEMS` while the customer has an unpaid balance (the earlier `CUSTOMER_HAS_UNPAID_BALANCE` rule, now folded in), goods not yet collected (an approved or pending packing list whose customer stage is not `complete`, the same rule as My shipments), a damage claim not `resolved`/`closed`, or a refund not `processed`/`applied_as_credit`/`rejected`. The message names them, e.g. "Your account can't be deleted yet: you have an unpaid balance, goods not yet collected (container MSCU1234567), an open damage claim (DC-…) and a refund still being processed. You can delete it once these are settled." Nothing is erased. Staff erasure (a tenant handling a legal request) is not blocked. Query: `repository.customer_open_items`.

#### GET /v1/customers/{id}/export — Data Portability (Art. 20)
Returns a full JSON export of all data held for a customer:
```json
{
  "customer": { ... },
  "billing": [ { "id": "...", "invoice_number": "...", "container_number": "...", ... } ],
  "shipments": [ { "id": "...", "tracking_code": "...", "status": "...", ... } ],
  "damage_claims": [ { "id": "...", "status": "...", "claimed_amount_ngn": "...", ... } ]
}
```

### `cognito_client.py` Implementation

```python
"""Cognito user provisioning wrapper."""
import boto3
import os

class CognitoClient:
    def __init__(self):
        self.client = boto3.client("cognito-idp", region_name=os.environ["AWS_REGION"])
        self.user_pool_id = os.environ["COGNITO_USER_POOL_ID"]

    def create_user(self, email: str, full_name: str, tenant_id: str, role: str) -> str:
        """Create Cognito user. Returns cognito_sub."""
        response = self.client.admin_create_user(
            UserPoolId=self.user_pool_id,
            Username=email,
            UserAttributes=[
                {"Name": "email", "Value": email},
                {"Name": "email_verified", "Value": "true"},
                {"Name": "name", "Value": full_name},
                {"Name": "custom:tenant_id", "Value": tenant_id},
                {"Name": "custom:role", "Value": role},
            ],
            DesiredDeliveryMediums=["EMAIL"],
        )
        return response["User"]["Attributes"][...sub...]

    def create_group_if_not_exists(self, group_name: str) -> None: ...
    def add_user_to_group(self, username: str, group_name: str) -> None: ...
    def disable_user(self, username: str) -> None: ...
    def enable_user(self, username: str) -> None: ...

    def update_user_attributes(self, username: str, full_name: str | None = None, role: str | None = None) -> None:
        """Update mutable Cognito attributes. Email (username) cannot be changed."""
        attrs = []
        if full_name is not None:
            attrs.append({"Name": "name", "Value": full_name})
        if role is not None:
            attrs.append({"Name": "custom:role", "Value": role})
        if attrs:
            self.client.admin_update_user_attributes(
                UserPoolId=self.user_pool_id, Username=username, UserAttributes=attrs
            )

    # --- Added 2026-07-20 (migration 039 — multi-role staff support) -------
    def remove_user_from_group(self, username: str, group_name: str) -> None:
        """Remove a user from a Cognito group (admin_remove_user_from_group). Did not
        exist before this change — role removal never actually revoked group membership."""
        ...

    def list_groups_for_user(self, username: str) -> set[str]:
        """Every group the user currently belongs to (admin_list_groups_for_user, paginated)."""
        ...

    def sync_user_groups(self, username: str, tenant_id: str, roles: set[str]) -> None:
        """Reconcile Cognito group membership to exactly match `roles`. Diffs against
        list_groups_for_user(), scoped to this tenant's `{tenant_id}:*` groups only —
        adds missing groups, removes unassigned ones. The actual fix for the group-sync
        bug described below. N=1 (a single-role user) is just the common case."""
        ...
```

### PATCH /tenant/users/{id} — Update User
- Supports updating `full_name`, `locale`, and/or `roles`/`primary_role` (validated by
  `UpdateTenantUserRequest`, replacing the old ad-hoc dict filter off the raw body)
- **Breaking change (2026-07-20, migration 039):** the old singular `role` field is
  gone — see "Updating Roles" above
- Email (`username`) **cannot** be changed — it is the immutable Cognito username used as login credential
- Both DB record and Cognito user attributes/groups are updated in sync:
  - `full_name` → Cognito `name` attribute
  - `roles`/`primary_role` → `tenant_user_role` rows + `tenant_user.role` (via `set_user_roles`) + Cognito `custom:role` attribute + Cognito group membership (via `sync_user_groups` — see "Updating Roles" above for the bug this fixes)

### GET /v1/platform/audit-log — Platform Audit Log

Query params:

| Param | Type | Default | Description |
|---|---|---|---|
| `limit` | int | 50 | Page size |
| `tenant_id` | UUID | — | Filter by target tenant (optional) |
| `action` | string | — | Filter by action e.g. `TENANT_UPDATED`, `TENANT_CREATED` (optional) |
| `cursor` | string | — | Opaque pagination cursor from previous response (optional) |

Response uses the standard `paginated()` envelope: `{ "data": [...], "meta": { "pagination": { "next_cursor": "...", "has_more": true } } }`.

Each row: `id`, `action`, `actor_id` (the platform admin's identity subject, `null` for a platform job), `target_tenant_id`, `target_tenant_name` (joined from `tenant`, `null` once the tenant has been deleted; added 2026-11-28 so the console never needs the whole tenant list to label a row), `details`, `ip_address`, `created_at`.

`action` is always one of `shared.platform_audit.PlatformAuditAction`: `TENANT_CREATED`, `TENANT_UPDATED`, `TENANT_SUSPENDED`, `TENANT_ACTIVATED`, `TENANT_OFFBOARDED`, `TENANT_REACTIVATED`, `TENANT_EXPORT_QUEUED`, `TENANT_DATA_EXPORTED`, `TENANT_EXPORT_LINK_ISSUED`, `IMPERSONATION_START`, `IMPERSONATION_END`, `QUOTA_OVERRIDE_SET`, `QUOTA_OVERRIDE_CLEARED`, `PLAN_LIMITS_UPDATED`, `SETTINGS_UPDATED`, `GATEWAY_SETTINGS_UPDATED`, `ONBOARDING_REQUEST_UPDATED`. The console's filter offers the same list (`frontend/src/api/platformAuditActions.ts`); `tests/unit/test_platform_audit_actions.py` fails if the code writes a value not listed, or the two lists differ.

The table is append-only for the app role: `UPDATE` was revoked in migration 074 and `DELETE` in 075. The 90-day cleanup anonymises a deleted tenant's rows only through the `anonymise_platform_audit_for_tenant(uuid)` function (migration 075).

### GET /v1/platform/tenants — Tenant List (paginated since 2026-11-28)

| Param | Type | Default | Description |
|---|---|---|---|
| `status` | `active` \| `suspended` \| `offboarded` | — | Filter by status; any other value is a 422 |
| `tier` | `starter` \| `business` \| `enterprise` | — | Filter by plan |
| `q` | string (≤ 200) | — | Case-insensitive match on company name, slug, contact email or tenant ID; `%` and `_` match literally |
| `limit` | int | 50 | Page size, 1–100 |
| `cursor` | string | — | From the previous page's `meta.pagination.next_cursor` |

Response: the `paginated()` envelope, newest tenants first, with `meta.pagination.total_count` = every tenant matching the filters. Each row is the `tenant` record plus `user_count` (staff seats in use) and `users_limit` (effective limit: tier, then plan override, then tenant override).

**Wire change (2026-11-28):** the route used to return a bare `data` array, ignore the cursor and stop at 50 tenants with no sign that more existed, so the console's list, dashboard, audit filter and name lookups all lost every tenant after the 50th (audit PA-02). `user_count` also used to count customer portal accounts (PA-03); it now counts staff seats only (`shared/seats.py`, the rule the quota check uses).

### Dollar Rate — Bybit P2P base + per-tenant markup (2026-09-19)

**The rate is no longer typed in directly.** The base USD/NGN rate tracks the real black-market rate via Bybit's public P2P USDT/NGN order book (`shared/fx_rate.py`); a tenant_admin only controls a markup layered on top of it (percentage, or a flat ₦ amount added to the rate). Every consumer that used to read `tenant_config['dollar_rate']` independently — billing (`handle_payment_due`), claims (NGN↔USD conversions), refunds (staff approval threshold) — now calls `shared.fx_rate.get_effective_dollar_rate(tenant_id)`, the single source of truth.

**Bybit endpoint** (public, unauthenticated — the same call bybit.com's own P2P page makes; not part of Bybit's official signed v5 API, which is scoped to a merchant managing their own ads): `POST https://api2.bybit.com/fiat/otc/item/online`, body `{"tokenId":"USDT","currencyId":"NGN","side":"1",...}`. `side="1"` returns sell-USDT ads sorted ascending by price (cheapest first) — the rate at which Naira converts to dollars, verified live to be the lower of the two sides. The effective base rate is the mean of the cheapest 5 online ads.

**Caching/fallback chain** (`shared/fx_rate.get_base_market_rate`), since every billing/claim/refund calculation would otherwise hit Bybit directly:
1. Redis (`DistributedCache`, `fx_rate:ngn_usdt` key, 10-minute TTL) — the fast path almost every call hits.
2. On a cache miss: a circuit-breaker-guarded (`get_circuit_breaker("bybit_p2p")`) live fetch. Success populates both the Redis cache and a platform-wide fallback row (`platform_settings` key `fx_bybit_ngn_rate` — migration 011's table, no RLS, platform-scoped, not tenant data since the black market doesn't vary by tenant).
3. On fetch failure (Bybit down, circuit open): fall back to that persisted `platform_settings` row, however old, logged at WARNING.
4. If that's also missing (a platform that has never successfully fetched a rate): a hardcoded constant, logged at ERROR. Billing/claims/refunds must never hard-block on a missing rate.

No manual override exists (confirmed with the user) — the fallback chain above is the only safety net for a Bybit outage.

- **GET /v1/tenant/dollar-rate** — Returns:
  ```json
  {
    "rate": 1588.20,          // effective — base_rate with this tenant's markup applied; what customers are billed at
    "base_rate": 1573.20,     // raw Bybit P2P rate, before markup
    "markup_type": "flat",    // "percentage" | "flat"
    "markup_value": 15.0,
    "source": "bybit_p2p",
    "fetched_at": "2026-09-19T12:27:57Z",   // when the underlying Bybit rate was last actually fetched (may be older than "now" — cache/fallback)
    "currency_pair": "USD_NGN",
    "effective_from": "2026-09-19T00:00:00Z" // when this tenant's markup was last changed — "" if never changed
  }
  ```
- **PUT /v1/tenant/dollar-rate** — Body: `{ "markup_type": "percentage" | "flat", "markup_value": number }` (`UpdateDollarRateMarkupRequest`, both fields required, `markup_value >= 0` — a markup discounting below Bybit's own rate isn't a "markup"). Upserts `tenant_config['dollar_rate_markup']`, computes the resulting effective rate, appends a `rate_history` row (best-effort, swallowed on failure — values must be pre-cast to plain `float`/`str` before that call, since `repo.append_rate_history`'s `json.dumps()` has no `default=str` and raises on a raw `Decimal`; a real bug caught live during this feature's rollout, see `00_MASTER_PLAN.md`), audit-logs the change, and returns the same shape as GET plus `previous_rate`. tenant_admin only.
- **`tenant_config['dollar_rate']`** (the old key) is no longer read anywhere — a tenant's existing row is harmless legacy data, left in place rather than migrated/deleted. New tenants get `dollar_rate_markup: {markup_type: "percentage", markup_value: 0}` instead (`DEFAULT_CONFIGS`) — zero markup passes Bybit's rate straight through, so no tenant's pricing silently jumps on rollout.

### CBM Rate

**2026-09-20 — currency choice + per-package-type rates.** A tenant admin can
now choose (1) the currency the CBM freight rate is priced in (USD or NGN,
previously USD-only) and (2) whether it's one flat rate or three separate
rates for carton/bag/bale package types (`packing_list_item.package_unit`,
a free-text column — pallet/item/mixed/unspecified/anything else bills at
the carton rate). "Flat" is not a separate code path anywhere downstream —
it's simply the state where `carton_rate == bag_rate == bale_rate`; the
request validator (`UpdateCbmRateRequest._resolve_per_type_rates`) enforces
this server-side whenever `rate_mode = "flat"`, ignoring whatever
`bag_rate`/`bale_rate` the client sends.

`tenant_config['cbm_rate_per_unit']` shape: `{"currency": "usd"|"ngn",
"rate_mode": "flat"|"per_package_type", "carton_rate": number, "bag_rate":
number, "bale_rate": number, "effective_from": iso8601}`. `shared/cbm_rate.py`
(mirrors `shared/fx_rate.py`'s role) is backward-compatible with the
pre-2026-09-20 shape (`{"rate_usd": number}`) at read time — no data
migration was needed; an existing tenant's stored row is normalized on
every read.

- **GET /v1/tenant/cbm-rate** — Returns `{ "currency", "rate_mode",
  "carton_rate", "bag_rate", "bale_rate", "effective_from" }`. Roles: same
  as dollar-rate (`tenant_admin`, `china_office_staff`, `nigeria_office_staff`
  — the China packing-list wizard's live pricing estimate needs it).
- **PUT /v1/tenant/cbm-rate** — Body (`UpdateCbmRateRequest`):
  `{ "currency": "usd"|"ngn", "rate_mode": "flat"|"per_package_type",
  "carton_rate": number, "bag_rate"?: number, "bale_rate"?: number }`.
  `bag_rate`/`bale_rate` are required when `rate_mode = "per_package_type"`,
  ignored (forced equal to `carton_rate`) when `rate_mode = "flat"`. Upserts
  `tenant_config`, appends a `rate_type="cbm_rate"` row to `rate_history`
  (best-effort, values pre-cast to `float` — same `json.dumps` gotcha as
  `dollar_rate_markup`, see above), audit-logs, and returns the same shape
  as GET. tenant_admin only.
- New tenants are seeded directly with the new shape (`DEFAULT_CONFIGS`):
  `{currency: "usd", rate_mode: "flat", carton_rate: 45.00, bag_rate: 45.00,
  bale_rate: 45.00}` — identical effective behavior to the pre-2026-09-20
  default, just in the new shape.
- **Billing** (`services/billing/service.py::handle_payment_due`) groups a
  customer's approved-packing-list CBM by package type
  (`repo.get_cbm_by_package_type`, `GROUP BY package_unit`) and prices each
  bucket at its own rate (`shared/cbm_rate.py::compute_cbm_charge`) — see
  `11_api_billing.md` for the full calculation and the `billing` table's new
  `cbm_rate_currency`/`cbm_rate_mode`/`cbm_breakdown` columns.
- **Ground-truth bug fixed in the same pass**: `rate_history`'s `rate_type`
  for CBM changes has always been written as `"cbm_rate"` (this doc already
  said so), but the frontend queried `"cbm_rate_per_unit"` (the
  `tenant_config` *key*, not the `rate_history` *rate_type*) — so the CBM
  Rate History table/chart on `CbmRateConfig.tsx` silently never matched any
  row. Fixed frontend-side only (`frontend/src/api/tenantManagement.ts`).
- **Ground-truth bug fixed in the same pass**: `get_cbm_rate`'s response
  returned raw `Decimal` values, which `shared/responses.py`'s `success()`
  serializes via `json.dumps(..., default=str)` — silently turning every
  rate into a JSON *string*, inconsistent with `update_cbm_rate`'s response
  (already `float`-cast) and, found live via a real browser hitting this
  route, a frontend crash (`config.carton_rate.toFixed is not a function`,
  since the frontend types these fields as `number`). `get_cbm_rate` now
  casts to `float` before returning, matching `update_cbm_rate`'s existing
  behavior. Note: `get_dollar_rate` has the identical latent issue
  (`rate`/`base_rate`/`markup_value` are raw `Decimal`) — currently benign
  only because `DollarRateConfig.tsx` happens to use `.toLocaleString()`
  everywhere rather than `.toFixed()` (a string silently no-ops through
  `.toLocaleString()`, so no crash, just unformatted display for a JSON
  string vs. a number) — left unfixed here as out of scope for this task,
  flagged for whoever next touches that endpoint.

### Rate History
**GET /v1/tenant/rate-history** — Paginated audit of rate changes (migration 025, `rate_history` table, RLS-enabled, append-only).

Query params: `rate_type` (`dollar_rate` or `cbm_rate`), `limit`, `cursor`.

Response: standard `paginated()` envelope. Each row: `id, tenant_id, rate_type, rate_value (JSONB), previous_value (JSONB), changed_by, effective_from, created_at`.

### Session Invalidation on Role Change
When `PATCH /v1/tenant/users/{id}` changes a user's `roles`, `update_user` calls `cognito.global_sign_out(email)` immediately after `sync_user_groups`/Cognito attribute updates (best-effort — failure is logged at WARNING and does not block the response). This prevents a demoted user's existing JWT from retaining elevated claims for up to 1 hour — and, since migration 039, actually matters: group membership genuinely changes now (previously the group was never touched, so re-login just re-derived the same old role regardless of sign-out).

### Outbound Webhook
Tenant admins configure an outbound HTTP webhook in `tenant_config` key `webhook_config`:
```json
{
  "enabled": true,
  "url": "https://erp.acme.com/hooks/shipx",
  "secret": "hmac-secret-key",
  "events": ["container.status_updated"]
}
```
On each matching event, `shared/webhook.py` fires a signed POST (HMAC-SHA256, header `X-ShipX-Signature-256: sha256=<hex>`). Fire-and-forget — failures are logged at WARNING and never surface to the caller. Default `webhook_config` is disabled. Currently fires on `container.status_updated` from the tracking service.

**Endpoint URL validation / SSRF hardening (2026-09-23).** `endpoint_url` is tenant-controlled and fetched from inside the VPC, so `^https://` was not enough (it allowed `https://169.254.169.254/…`, `https://10.x.x.x/…`, `https://localhost/…`, hostnames resolving to those, and redirects to them). Now:
- **Save time** — `PUT /v1/tenant/config` rejects (`422`) non-https, embedded credentials, `localhost`/`.local`/`.internal`-style hosts, and any IP literal that isn't globally routable (incl. `2130706433`, `0x7f.1`, IPv4-mapped IPv6).
- **Delivery time** — `shared/url_safety.open_public_https()` re-resolves the host and refuses if *any* address is private/reserved (DNS can change after save), connects to the validated IP with TLS verified against the original hostname, and does not follow redirects. A 3xx from the endpoint is treated as a delivery failure.
- `POST /v1/tenant/config/webhook/test` returns the reason (`"Endpoint URL must not point at a private or reserved address"`) for a blocked target instead of a raw socket error, so it can't be used as an internal port-scan oracle.
- Configs saved before this change are re-checked at delivery, so a previously-saved internal URL is inert.

See `02_shared_utilities.md` (`shared/url_safety.py`) and `00_CROSS_CUTTING_STANDARDS.md` §8.4.

### Multi-Tenant Paystack — Design Note (2026-07-19)

**Problem.** Every tenant is a separate shipping company; their customers' payments must land in *that tenant's own* Paystack account, never a platform-wide one. The original implementation used a single `PAYSTACK_SECRET_KEY` Lambda env var (one Terraform variable, shared by every tenant) — a real commingling risk once any second real tenant went live, since a tenant who hadn't set up their own key would silently have payments processed against whoever's key happened to be configured platform-wide.

**Storage.** A new `tenant_config` key, `paystack_config`:
```json
{
  "enabled": true,
  "secret_key_encrypted": "<KMS+Fernet ciphertext — shared/encryption.py>",
  "last4": "3afb",
  "environment": "test",
  "configured_by": "<tenant_user id>",
  "configured_at": "2026-07-19T02:06:40Z"
}
```
`secret_key_encrypted` is **never** returned by `GET /v1/tenant/config` — not masked like `webhook_config.secret` (`****`), stripped from the response entirely. This is a deliberate departure from the `webhook_config` precedent (which stores its HMAC secret in plaintext): a Paystack secret key can move real money out of the tenant's account, whereas the webhook secret only signs outbound payloads ShipX itself sends — the blast radius is categorically different, so it gets the stronger `shared/encryption.py` (KMS + Fernet) protection already used for `pickup_record.id_number`, not the plaintext-JSONB shortcut.

**No platform-wide fallback.** `initialize_online_payment()` resolves the calling tenant's own key via `repository.get_tenant_paystack_secret()`; if none is configured, it raises `PAYMENT_GATEWAY_NOT_CONFIGURED` (422) — bank transfer remains available, "Pay online" simply doesn't appear as a working option until the tenant connects their own account. There is no Terraform variable or Lambda env var to fall back to anymore — `paystack_secret_key` was removed from `infrastructure/aws/variables.tf` / `modules/lambda`.

**Webhook signature verification — the ordering had to invert.** `POST /v1/webhooks/payment` has no JWT (Paystack can't send one) and no `{tenant_id}` in its URL — one shared endpoint for every tenant. Previously: verify HMAC using the one global secret, *then* resolve which tenant the payment belongs to. With per-tenant keys there's no single secret to verify against up front, so the order flips:
1. Parse the JSON body (no trust yet — just reading fields).
2. Extract `billing_id` from the payment `reference` (a harmless string split).
3. Look up `tenant_id` for that `billing_id` (`get_billing_tenant()`, `PLATFORM_TENANT_ID`-scoped — a read, not a trust decision).
4. Fetch and decrypt *that* tenant's own Paystack key.
5. **Only now** verify the HMAC signature — against that specific tenant's key.
6. Only on success does `process_webhook_payment()` ever touch the database.

This is a *stricter* invariant than the old single-secret world, not a weaker one: a signature is only ever accepted against the exact tenant its reference claims to belong to, so a leaked key from tenant B can never be replayed to forge a payment confirmation against tenant A's billing. The endpoint still returns `200` with an empty body on every rejection path (bad signature, unknown billing_id, tenant has no gateway configured) — same anti-timing-attack posture as before, now covering more rejection reasons. See `services/payment_release/webhook.py` and `handler.py::_webhook_routes` for the implementation; `services/payment_release/paystack.py`'s module docstring has the same design note.

Flutterwave (unused — no frontend integration) was left on its original single env-var secret; out of scope for this migration.

**Verified live** (not just unit tests): two tenants each configured with a different key; a webhook payload referencing tenant A's billing but signed with tenant B's key was correctly rejected (billing stayed unpaid); the same payload signed with tenant A's real key was correctly accepted (billing flipped to paid, correct amount). See `tests/unit/test_payment_webhook.py`, `tests/unit/test_payment_release.py::TestInitializeOnlinePayment`, `tests/unit/test_tenant_management.py::TestPaystackConfig`.

### Manual Bank Transfer Configuration (added 2026-09-06; retired 2026-12-06)

> **Retired (owner's decision 2026-12-06):** customers pay by DVA or card only, so ODUM's fee is never bypassed.
> `bank_transfer_config` is no longer saved (`BankTransferConfigRequest` removed), returned by `GET /v1/tenant/config`
> (any role), shown to customers or printed on the invoice PDF. Stored rows are left in place, unread. `GET
> /v1/tenant/config`'s `paystack_config` gains `accepting_payments` (`card_checkout.accepting_payments`); for staff and
> customers `enabled` now means "customers can pay now", false when a key saved on Enterprise outlived the plan. See
> `13_api_payment_release.md` "DVA required". The text below is kept as history.

**Ground-truth gap found live, reported directly by the user:** `MyBillingDetail.tsx`'s "Manual bank transfer" payment option hardcoded a single tenant's bank account ("First Bank of Nigeria" / "Acme Shipping Ltd") and showed it to **every** tenant's customers — a Global Cargo Co customer transferring money would have been shown Acme's account details. Not just an ambiguity; a real money-misdirection risk.

**Storage.** A new `tenant_config` key, `bank_transfer_config` (plain JSONB — nothing here is a secret, unlike `paystack_config`):
```json
{
  "bank_name": "GTBank",
  "account_name": "Acme Shipping Ltd",
  "account_number": "0123456789",
  "sort_code": null,
  "instructions": "Use your invoice number as the payment description"
}
```
Set via the existing generic `PUT /v1/tenant/config {bank_transfer_config}` (`BankTransferConfigRequest` in `services/tenant_management/models.py`) — no new route needed, following the same pattern `branding`/`notification_preferences` already use. Tenant-admin UI: a new "Manual bank transfer" card on `PaymentGatewayConfig.tsx`, alongside the Paystack connection card.

**`GET /v1/tenant/config` widened to `CUSTOMER`** so `MyBillingDetail.tsx` can read the tenant's own account instead of a hardcoded one — safe, since the response already masks `webhook_config.secret` and strips `paystack_config`'s secret key entirely, and every *write* plus the webhook sub-routes stay behind the `tenant_admin` assert (only the exact-path `GET` branch was widened). Covered by `TestTenantConfigReadAccess::test_customer_can_read_config` in `tests/unit/test_tenant_management.py` (renamed from `test_customer_cannot_read_config` — this is a deliberate policy change, not a regression).

A tenant with no `bank_transfer_config` set shows customers a clear "Your shipping company hasn't set up bank transfer details yet" message instead of silently falling back to anyone else's account.

See `13_api_payment_release.md`'s "Payment Claims" section for the customer's "I've made this payment" + evidence flow that sits alongside this fix.

### Cognito Resend-Invite / Reset-Password
- **POST /v1/tenant/users/{id}/resend-invite** — Calls `admin_create_user` with `MessageAction=RESEND`; re-delivers the temporary-password email without creating a new account.
- **POST /v1/tenant/users/{id}/reset-password** — Calls `admin_reset_user_password`; Cognito sends a verification-code reset email.
- **Audited (2026-11-17, audit SEC-07):** resend-invite, reset-password and resend-activation each write an `audit_log` row on the target `tenant_user` — actions `INVITE_RESENT`, `PASSWORD_RESET_SENT`, `ACTIVATION_RESENT` — with the actor, their role and the client IP; the snapshot is `{"user_id"}` only (the email is PII and already on the row). No row is written when the identity provider call fails. They show in the tenant activity log (entity type `tenant_user`, filter "All actions"). Ground-truth gap closed: before this, all three changed a user's way into their account and left no trace; `resend-activation` was not in the audit finding but had the same gap.

Both are tenant_admin only.

### Deactivate / Reactivate
- **DELETE /v1/tenant/users/{id}** — `status = 'deactivated'` + `admin_disable_user`. Returns **204 with no body**.
- **POST /v1/tenant/users/{id}/reactivate** — the way back: `admin_enable_user` + `status = 'active'`, returning the updated `TenantUser` row.

The seat limit is re-checked on reactivate, and that is the part that matters:
deactivation frees a seat (`count_active_users` counts only active rows), so
without the check a tenant sitting at its tier ceiling could deactivate one
user, reactivate another, and run over the plan through a door `create_user`
already guards. A refused reactivation is a `429 USAGE_LIMIT_EXCEEDED` and
touches neither Cognito nor the database.

Both are tenant_admin only.

### Tier Limits (from Task 03)
- Starter: 10 users, 5 containers/month, 5 GB storage
- Business: 50 users, 25 containers/month, 25 GB storage
- Enterprise: unlimited (or very high limits)

## Customer Self-Registration

**POST /v1/register/{slug}** — Public endpoint (no JWT required). `POST /v1/register` (slug in the body's
`slug` field, or Host-header resolution as a last-resort fallback) still works for backward compatibility.

Customers register against the tenant identified by the `{slug}` path param — the frontend's
`/register/:slug` company-specific signup link. Falls back to Host-header resolution (custom_domain, then
subdomain slug) only when no slug is supplied at all, since the frontend calls a shared
`VITE_API_BASE_URL` and never actually reaches the tenant's own host in practice (see ground-truth fix
below).

Request body:
```json
{
  "name": "Ngozi Okonkwo",
  "email": "ngozi@example.com",
  "phone": "+2348012345678",
  "whatsapp": "+2348012345678",
  "notification_consent": ["sms", "email"]
}
```

Guards: tenant must be `active`. ~~email must not already exist in that tenant's customer table~~ **Changed 2026-11-15 (audit SEC-04):** the endpoint is
public, so a distinct error for a taken email let anyone test who is a customer of a given company, so it now answers **`202 Accepted` with `{"data": {"status": "received"}}`, no `Location` and no record,
whether the email is new or already has an account**. A new email gets the Cognito temporary-password email as before; an email that already has an account
(in this tenant, or anywhere in the shared identity pool, which Cognito reports as a different duplicate error) creates nothing and its owner is
emailed `registration_existing_account` ("you already have an account", with a sign-in link; the name in it is the existing account's, never what the
registrant typed). Matching is case-insensitive. A bad or inactive company link is still reported. Residual: a new registration does more work, so response time
still differs slightly; the per-address limit (5/hour) bounds probing through it. Per-address rate limiting is described in `00_CROSS_CUTTING_STANDARDS.md` §8.7.
The response used to be `201` with the new customer row, so a client reading `id` from it must stop.
**Changed 2026-12-09 (journey audit CU-10):** an email or phone that matches a customer record staff created, with
**no login**, creates nothing and sends that record's own contacts the account-creation invite (the claim link
below) instead of "you already have an account" (they had no login) or a `409` (a phone on file was a
`DuplicateResourceError` from this public endpoint, which blocked the sign-up and confirmed the number was a
customer's). A phone matching a customer **with** a login creates nothing and emails their address on file. Every
case answers the same `202`. The claim link goes only to the contacts already on the record, never to what the
registrant typed, and is not re-sent while an invite from the last 15 minutes is still live
(`SIGNUP_INVITE_COOLDOWN`, `shared.invites.has_recent_invite`), so the form cannot flood a customer or keep
breaking their link. `tenant.slug` (migration 023) is auto-derived from
`company_name` at tenant creation. `phone`/`whatsapp` are normalised to E.164 (`shared/phone.py`) using
the tenant's `destination_country` dial code before being stored.

**Ground-truth gap found and fixed (2026-07-11):** this route existed in `tenant_management/handler.py` and was called by the frontend's `RegisterScreen.tsx`, but was missing from both `infrastructure/aws/modules/api-gateway/main.tf`'s `public_routes` map and `scripts/local_server.py`'s `_ROUTES` table — self-registration would 404 in production (never provisioned in API Gateway) and in local dev alike. Added to both.

**Ground-truth bug found and fixed (2026-08-28):** `self_register_customer` wrote the Cognito sub directly into `customer.user_id` — a column with `FOREIGN KEY REFERENCES tenant_user(id)`, verified against the live schema — and never created a `tenant_user` row. That write could never succeed against the real schema; self-registration had never actually worked. Fixed: the function now also creates the `tenant_user` row (`role='customer'`, `id` = the Cognito sub per the existing `id == cognito_sub` convention every other created-by/user chain relies on) and links `customer.user_id` to *that row's id*, not the bare sub. Regression test: `TestSelfRegisterCustomer.test_creates_tenant_user_and_links_customer_user_id` asserts `customer.user_id` resolves to a real `tenant_user`. Tenant resolution was also fixed at the same time: previously Host-header-only (unreachable — see the 2026-07-11 gap above still applying at the transport layer even once the route existed), now resolves from the explicit `{slug}` path param first.

## Customer Account-Creation Invites

Manifest import creates `customer` rows from the forwarder's file with only `name` + `phone` (no email, no
way to log in). This mechanism issues an expiring, single-use link — delivered by SMS/WhatsApp, the only
contact a manifest gives — that lets the customer set an email + password and claim a portal account.

Implementation: `shared/invites.py` (token mint/hash/validity — mirrors `impersonation.py`'s session-row
pattern, minus JWT signing) + `services/tenant_management/service.py` (`issue_customer_invite`,
`get_customer_invite_public`, `accept_customer_invite`). Table: `customer_invite` (migration 042, §05a).

**A random token, never a JWT.** Single-use revocation needs a server-side row regardless (to flip
`consumed_at`), so a JWT buys nothing while adding claims that can't be withdrawn once issued.
`secrets.token_urlsafe(32)`, stored only as a SHA-256 hash — a leaked `customer_invite` table gives no
working links. 48-hour expiry. Issuing (or resending) first deletes any prior unconsumed invite for that
customer — a resend invalidates the old link.

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/v1/customers/{id}/invite` | staff (any `_STAFF_ROLES`) | Issue or resend an invite. Never returns the raw token to staff — only `id`, `expires_at`, `sent_channel`, `sent_to_masked`. `sent_channel` is delegated to `shared/notifications.py::primary_channel` — it was hardcoded to `sms` and kept reporting SMS after the switch to WhatsApp-first, telling staff the link went out over a channel it never used. |
| GET | `/v1/invites/{token}` | public | Claim-page preview — `company_name`, `customer_name`, `expires_at` only. 404 if unknown/expired/consumed (no distinction given to the caller — a leaked token search must not confirm which case it is). |
| POST | `/v1/invites/{token}/accept` | public | Body `{email, password}`. Creates the Cognito login **and** the `tenant_user` row (the same FK the self-register fix above closes), links `customer.user_id`, stamps `consumed_at`. 404 if unknown/expired/consumed; 409 if the email belongs to **another** customer of the tenant or already has a login anywhere. The invited customer's own email is accepted (journey audit CU-06, 2026-12-09: it was refused, because the check found the invited record itself). |

`issue_customer_invite` raises `BusinessRuleViolationError(rule_id="CUSTOMER_ALREADY_HAS_ACCOUNT")` if the
customer already has a `user_id` — inviting is only for customers who cannot yet log in.
`accept_customer_invite` is wrapped so a failed Cognito call leaves the invite unconsumed (the customer's
link keeps working; they can retry).

**Auto-issue on import**: `services/excel/service.py::process_manifest_import` issues an invite for every
customer the import *created* (never matched ones — they may already have a login), best-effort in the
same style as `record_usage` — a notification-side outage never fails the import itself.

**Portability seam**: login creation goes through `cognito_client.py` only —
`CognitoClient.create_user_with_password` (`MessageAction="SUPPRESS"` + `admin_set_user_password(...,
Permanent=True)`, no temp-password email since the customer chooses their own password at claim time). No
new module in this feature calls `boto3.client("cognito-idp")` directly.

Staff UI: "Send account invite" / "Resend account invite" on `AdminCustomerDetail.tsx`'s hero, and an
account-status indicator — *no login* / *invited, expires …* / *active* — on both `AdminCustomerList.tsx`
and `AdminCustomerDetail.tsx`, backed by a new `pending_invite_expires_at` correlated-subquery column on
`GET /v1/customers` and `GET /v1/customers/{id}`.

## Session Persistence — `services/auth/` (added 2026-07-11)

A separate, minimal Lambda service (not part of `tenant_management`) handling the httpOnly-cookie refresh-token flow that lets a page reload silently restore a session instead of forcing re-login. See [frontend/04_auth_and_session.md](frontend/04_auth_and_session.md) ("Token Refresh") and [frontend/11_security_and_compliance.md](frontend/11_security_and_compliance.md) ("Token Storage") for the full frontend-side flow and threat model.

All of these routes are public (`authorization_type = "NONE"`) — by definition, they run before any JWT exists or while one is being renewed:

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/auth/authorize-url` | **Entra only** (interactive login, added 2026-10-14). Server-generates the PKCE verifier + state + nonce, stashes them **base64url-encoded** (JSON `{v,s,n}`) in a short-lived httpOnly transaction cookie (`shipx_auth_tx`), and returns the Entra **authorize URL** for the SPA to redirect to. The BFF start of auth-code + PKCE — the flow that triggers the custom-claims provider (`tenant_id`/`role`). Includes `prompt=select_account` (override via `ENTRA_AUTHORIZE_PROMPT`; `""` disables) so the user can choose/switch accounts instead of Entra silently reusing its one SSO session. |
| POST | `/v1/auth/callback` | **Entra only** (interactive login). Body `{code, state}` from Entra's redirect; validates `state` against the transaction cookie, exchanges the code (`authorization_code` grant + stored verifier) server-side, sets the httpOnly refresh cookie, and returns `{id_token, expires_in}`. The PKCE verifier and refresh token never touch JS. |
| POST | `/v1/auth/login` | **Entra only, legacy ROPC login proxy** (added 2026-10-14; superseded by the interactive flow above for multi-tenant/MFA). Takes `{username, password}`, runs the password grant server-side (`entra_refresh.password_grant`), returns the token set. Kept for local-account/testing use; ROPC can't carry a tenant-scoped user's claims and doesn't trigger the claims provider. On Cognito this route **404s**. | Takes `{username, password}`, runs the OAuth2 password grant against Entra server-side (`entra_refresh.password_grant`), returns `{id_token, access_token, refresh_token, expires_in}`. Exists because Entra's token endpoint sends **no CORS header for the password grant**, so the SPA can't call it directly. Normalizes the submitted email to the account's managed-domain UPN via `ENTRA_USER_DOMAIN` so users log in with their real email. On Cognito this route **404s** (that SPA signs in client-side). |
| POST | `/v1/auth/session` | Persists a just-issued refresh token as a `Secure; HttpOnly; SameSite=Strict` cookie (`Path=/v1/auth`). Called once, immediately after a successful login (client-side on Cognito; from the `/v1/auth/login` response on Entra). |
| POST | `/v1/auth/refresh` | Reads the cookie (attached automatically by the browser), exchanges it (Cognito `REFRESH_TOKEN_AUTH` / Entra OAuth2 refresh-token grant, selected by `AUTH_PROVIDER`), returns a fresh `id_token` in the response body. Called on every app boot and on the API client's 401-recovery path. |
| POST | `/v1/auth/logout` | Revokes the refresh token server-side (`RevokeToken` — invalidates it and every access/ID token issued from it) and clears the cookie. |

Deliberately a separate, narrower Lambda from `tenant_management`: its IAM policy grants only `cognito-idp:InitiateAuth` and `cognito-idp:RevokeToken` on the user pool — the non-admin, non-destructive Cognito APIs. It cannot create, disable, delete, or read users (that stays scoped to `tenant_management`'s broader `cognito_admin` policy). It's also the one Lambda in this service tier not attached to the VPC — it never queries Aurora, so skipping the ENI attach avoids that cold-start cost on a path that sits on the critical render path of every page load.

**Implementation notes / ground-truth gaps found (2026-10-15 — interactive Entra login 401'd at the callback):** `/v1/auth/authorize-url` set the `shipx_auth_tx` cookie value to **raw JSON** (`{"v": …, "s": …, "n": …}`). That value contains spaces, commas, quotes and braces, which are not valid cookie-octets (RFC 6265), so browsers dropped/truncated the `Set-Cookie`; `/v1/auth/callback` then found no transaction cookie and returned `401 AuthenticationRequiredError` *before* the code exchange ran. Fixed by base64url-encoding the JSON on write and decoding on read (`services/auth/handler.py`); a malformed/undecodable tx cookie now fails closed (401). Covered by `tests/unit/test_entra_oauth.py::TestHandlerInteractiveRoutes` (authorize-url cookie value asserted free of raw-JSON chars + decodes to `{v,s,n}`; malformed-cookie case). Verified live on dev — the deployed `Set-Cookie` value is now base64url.

**Implementation notes / ground-truth gaps found (2026-10-15 — client-type mismatch on the code exchange):** once the callback reached Entra, the token redemption failed on the app registration's redirect-URI **platform type**. The callback (`https://shipx-dev-fde-…azurefd.net/auth/callback`) was originally registered under the Entra **SPA** platform, which only permits *cross-origin* redemption (a request carrying an `Origin` header) — `AADSTS9002327`. But this BFF redeems the code **server-side** with PKCE and **no client secret**: that is a **public client**, whose matching platform is **Mobile & desktop (publicClient)**, not SPA and not Web (Web would require a client secret / assertion). Resolution: the redirect URI was moved from `spa.redirectUris` to `publicClient.redirectUris` on the `shipx-spa` app (`c6d0fc93-…`, object `ce145844-…`) in the CIAM tenant via a Graph `PATCH` (`spa` emptied, `publicClient` set). publicClient redemption is a plain same-origin POST, so `services/auth/entra_refresh.py` must **not** send an `Origin` header — sending one makes Entra reject it as a cross-origin SPA redemption (`AADSTS9002326`, the inverse error). `_token_request` therefore sends no `Origin` (a brief SPA-era `cross_origin`/Origin experiment was reverted). Covered by `tests/unit/test_entra_oauth.py` (`test_sends_code_verifier_and_grant`, `test_refresh_does_not_send_origin_header` both assert no `Origin`). NB: the same platform move must be applied to each environment's app registration (staging/prod) when they are stood up.

**Implementation notes / ground-truth gaps found (2026-10-15 — claims extension 401'd token issuance):** with the redemption fixed, the exchange still failed with `AADSTS1100001` / underlying `1003002`. Cause: the `OnTokenIssuanceStart` custom authentication extension *does* fire during the `authorization_code` redemption and calls our `shipx-dev-entra-claims` `/token-claims` endpoint, which returned **401**, so Entra aborted token issuance. The 401 came from the caller **issuer** check: the CIAM tenant stamps tokens with the issuer host `https://<tenantGUID>.ciamlogin.com/<tenantGUID>/v2.0` (confirmed via the tenant OIDC discovery doc's `issuer`), but `entra_claims_caller_issuer` in `infrastructure/azure/environments/dev.tfvars` used the **tenant-name** host (`shipxcustomer.ciamlogin.com`). The JWKS host matched, so the RS256 signature + audience passed in `_verify_caller` (no warning) and only the exact-string `iss` compare in `services/entra_token_claims/security.py::is_authorized` failed — silently. Fixed: (1) `entra_claims_caller_issuer` set to the GUID-host issuer (needs a `terraform apply` to update the `CALLER_ISSUER` env on the claims Container App); (2) `services/entra_token_claims/app.py` now logs the audience/issuer mismatch on the 401 path (token identifiers, not secrets; the token is never logged) so the next such misconfig is diagnosable without a redeploy. Same host caveat applies per-environment.

**Implementation notes / ground-truth gaps found (2026-10-15 — frontend rejected the Entra token):** with issuance fixed, the SPA failed with `JWT is missing required claims (sub|oid / tenant id)`. The backend already normalizes Entra's quirks in `shared/providers/azure/entra_claims.py` (`EntraClaimsMapper`): a cloud-only security group is emitted in `groups` as its directory **object id** (a GUID), not the canonical `{tenant}:{role}`/`platform_admin` name, and CIAM does not emit a `tenant_id` claim for a group-based **platform admin** (tenant_id is derived as `PLATFORM` from the `platform_admin` group). The frontend `frontend/src/auth/jwt.ts` did none of this — it read a literal `tenant_id` claim and canonical group names — so a platform-admin token (only `oid` + a group GUID) threw at the tenant-id guard, and tenant users got degraded roles. Fixed by porting the mapper into `jwt.ts` (`normalizeEntraClaims`, applied only when `VITE_AUTH_PROVIDER=entra`, Cognito untouched): GUID→name via `VITE_ENTRA_PLATFORM_ADMIN_GROUP_ID`/`VITE_ENTRA_GROUP_ID_MAP`, `tenant_id=PLATFORM` derivation, and `{tenant}:{role}` synthesis from the `role`+`tenant_id` claims. The two new VITE vars are sourced from Terraform outputs (`entra_platform_admin_group_id`, `entra_group_id_map`) in `frontend-deploy.yml`, like `entra_client_id` — public ids, no secrets. Covered by `frontend/src/auth/jwt.test.ts` (`normalizeEntraClaims` + `buildSession — Entra provider (CIAM GUID token)`). Requires a **frontend redeploy** (`frontend-deploy.yml`, cloud=azure) to take effect.

**Implementation notes / ground-truth gaps found (2026-10-15 — every authenticated API call 401'd post-login):** login succeeded and the SPA built a session, but the dashboard's API calls returned `401 AUTHENTICATION_REQUIRED` (then refresh 401 → logout → back to login). Cause: the container's in-process token verifier `shared/auth_verify.py::_oidc_claims_to_context` projected the verified token into **Cognito-only** keys (`sub`, `custom:tenant_id`, `cognito:groups`), discarding the Entra claims (`oid`, `tenant_id`, `role`, `groups`). On Azure `get_tenant_context` uses `EntraClaimsMapper`, which reads those Entra keys — so it saw an empty identity and denied. (The backend analogue of the frontend `jwt.ts` gap above.) Fixed: `_oidc_claims_to_context` now passes the verified claims through unchanged, only flattening a list-valued `cognito:groups` to CSV (what `CognitoClaimsMapper` needs); every provider's claims survive to the authorizer context. Covered by `tests/unit/test_auth_verify.py::test_oidc_passes_entra_claims_through_unchanged`. Requires a **backend redeploy** (image roll via `deploy-azure.yml`).

**Implementation notes / ground-truth gaps found (2026-10-15 — provisioning a tenant 500'd):** `POST /v1/platform/tenants` (incl. the onboarding→provision flow) returned `500 Could not create tenant`. `service.create_tenant` creates the initial tenant-admin as an **Entra user via Microsoft Graph** (`EntraIdentityProvider.create_user` → `_graph("POST","/users")`), authenticating with `DefaultAzureCredential` — the Container App's **managed identity**. Two problems on this CIAM setup: (1) the managed identity wasn't resolvable for a Graph `.default` token ("Unable to load the proper Managed Identity"); (2) more fundamentally it is **cross-tenant** — the managed identity lives in the subscription's home tenant (`a59c21d1`), but users must be created in the **CIAM tenant** (`062cb98d`), and a managed identity is single-tenant, so it can never mint a Graph token for a foreign tenant. Fix: `_get_credential` now uses a `ClientSecretCredential` when `ENTRA_GRAPH_TENANT_ID`/`ENTRA_GRAPH_CLIENT_ID`/`ENTRA_GRAPH_CLIENT_SECRET` are set (an app registration **in** the CIAM tenant with Graph application permissions), falling back to `DefaultAzureCredential` otherwise. Wired through the `container_app` module (secret as a Container App secret, gated on the non-sensitive client id) with the secret injected at apply via `TF_VAR_entra_graph_client_secret` (a GitHub Environment secret — never committed). **One-time Entra setup required** (see `docs/runbook.md`): register the confidential app in `062cb98d`, grant Graph app permissions `User.ReadWrite.All` + `Group.ReadWrite.All` (admin-consented), set `entra_graph_client_id` in `dev.tfvars` + the `ENTRA_GRAPH_CLIENT_SECRET` GitHub secret. Covered by `tests/unit/test_entra_identity_provider.py::TestCredentialSelection`.

**Implementation notes / ground-truth gaps found (2026-10-15 — provisioning 500'd on a duplicate user, and duplicated tenants):** with Graph auth working, provisioning a tenant whose admin email already existed in the directory failed with `400 Request_BadRequest / ObjectConflict` ("userPrincipalName already exists"). Two bugs: (1) `shared/providers/azure/entra.py::_graph` only mapped **409** to `DuplicateResourceError`; Graph returns a duplicate UPN/identity as a **400 ObjectConflict**, so it surfaced as a 500. Entra is a shared directory (globally-unique UPNs) while ShipX scopes a user to a tenant via the `{tenant_id}:{role}` group, so an existing directory user is **idempotent**, not an error: `_graph` now maps 400-ObjectConflict→`DuplicateResourceError`, and `_create` catches it, resolves the existing `oid`, reconciles the role group, and returns — so provisioning completes and the same person can admin multiple tenants. (2) `create_tenant` committed the tenant row before creating the user and never closed the lead on failure, so a failed attempt left an orphan tenant with the lead still open, and each retry created another tenant. Added an idempotency guard: when `onboarding_request_id` is already `provisioned` (or linked to a tenant), `create_tenant` raises `DuplicateResourceError` instead of creating a second tenant. Covered by `tests/unit/test_entra_identity_provider.py::TestUserLifecycle` (conflict reuse) + `::TestErrorMapping` (400 ObjectConflict) and `tests/unit/test_tenant_management.py::TestCreateTenantLeadIdempotency`. **Cleanup:** orphan/duplicate tenants created by the earlier failed retries must be removed manually (there is no tenant hard-delete endpoint; offboarding only sets status).

**Implementation notes / ground-truth gaps found (2026-10-16 — ObjectIdentity query unsupported):** the idempotent-reuse path then failed resolving the existing local account: `_resolve_user_id`'s `identities/any(...)` `$filter` returned `400 Request_UnsupportedQuery` ("Unsupported query on property 'ObjectIdentity'"). Root cause: on **Entra External ID (CIAM)** that filter is a *regular* query — sending the advanced-query `ConsistencyLevel: eventual` header (+ `$count=true`) makes Graph reject it, the **opposite** of Azure AD B2C. Verified live against the tenant: no header → `200` with the match, header → `400`. Fixed by dropping the header + `$count` from that lookup in `shared/providers/azure/entra.py::_resolve_user_id`. Covered by `tests/unit/test_entra_identity_provider.py::TestResolveUserId`.

**Implementation notes / ground-truth gaps found (2026-10-18 — Entra External ID never emits the claims provider's output; tenant_id/role now resolved from the DB):** every tenant-scoped sign-in failed with `JWT is missing required claims (sub|oid / tenant id)` while `platform_admin` worked fine. Proven with server-side diagnostics rather than inference: the claims provider logged `Claims issued for oid=…: {'tenant_id': …, 'role': 'tenant_admin'}` (so the lookup and webhook were correct), and the issued token logged `claims present: [aud, exp, groups, iat, iss, name, nbf, nonce, oid, preferred_username, rh, sid, sub, tid, uti, ver] (has tenant_id=False, has role=False)`. So Entra **called** the provider, received the claims, and **discarded them**. Cause: on **Entra External ID (CIAM)** the app-registration `optionalClaims` route (even with `api.acceptMappedClaims = true`, which Graph accepts) is silently ignored — CIAM honours a *service-principal*/Enterprise-Application claims surface instead, and additionally imposes an undocumented limit on custom claims from `onTokenIssuanceStart`. The `platform_admin` split is the fingerprint: it resolves from the **group** claim and never needs the provider.

**Decision:** stop depending on the IdP to carry these claims. `tenant_user.id` **is** the IdP subject, and `oid` **is** in the token, so the same authoritative row the provider reads is resolvable server-side:
- `shared/auth.py::resolve_identity_from_db(subject)` → `(tenant_id, role)` from `tenant_user WHERE id = %s AND status = 'active'`, PLATFORM-scoped, cached 60s per subject (mirroring `_check_tenant_active`; negative results cached too, so an unknown subject costs one query per minute, not one per request). `get_tenant_context` uses it only when the token carries no tenant claim — a token that already has one skips the DB entirely, and `platform_admin` never reaches it.
- For the SPA (which cannot query the DB): `POST /v1/auth/callback` and `POST /v1/auth/refresh` now return `tenant_id` + `role` alongside `id_token`, resolved by `_session_context`. `buildSession(claims, server?)` / `sessionFromIdToken(idToken, server?)` accept that as a fallback; token values still win. Returns nothing for a platform admin (no `tenant_user` row by design).

This keeps one source of truth (`tenant_user`) and removes a dependency that failed silently at three separate layers. The claims provider is left in place — harmless, and it works if CIAM ever starts emitting. Covered by `tests/unit/test_auth.py::TestIdentityResolutionFallback` (resolves, denies an unresolvable subject, skips the DB when the claim exists, platform_admin independent) and `frontend/src/auth/jwt.test.ts` (`buildSession — backend-resolved context`).

**Implementation notes / ground-truth gaps found (2026-10-17 — reusing an admin email 500'd on `tenant_user_pkey`):** provisioning with an admin email that already existed in the directory failed with `psycopg2.errors.UniqueViolation: duplicate key value violates unique constraint "tenant_user_pkey"`. Cause: `create_tenant_user` sets `id = cognito_sub` deliberately (every `created_by`/`approved_by` FK points at `tenant_user(id)`, and `TenantContext.user_id` is the raw IdP subject), so **one IdP identity belongs to exactly one tenant**. The idempotent-reuse added earlier (reuse an existing directory user instead of failing on a duplicate UPN) is correct for an *orphan* directory account, but when that subject already has a `tenant_user` row the insert necessarily violates the PK — and it blew up *after* the tenant row was committed, leaving an orphan tenant. Fixed with two guards using a new PLATFORM-scoped `repo.find_user_across_tenants(email=…|user_id=…)`: (1) `create_tenant` rejects a reused `initial_admin.email` **before creating anything** (`DuplicateResourceError` → 409, no orphan); (2) after the IdP resolves a subject, both `create_tenant` and `create_user` reject if that subject already has a row (catches the same person under a different email spelling, e.g. `…@gmai.com` vs `…@gmail.com`). Operators must use a distinct admin email per tenant. Covered by `tests/unit/test_tenant_management.py::TestCreateTenantIdentityConflict`.

**Implementation notes / ground-truth gaps found (2026-10-17 — provisioning 404'd on Graph replication lag):** `POST /v1/platform/tenants` failed with `404 Request_ResourceNotFound: Resource '<oid>' does not exist or one of its queried reference-property objects are not present`. Cause: Microsoft Graph is **eventually consistent** — provisioning creates the user and then immediately adds them to the `{tenant_id}:{role}` group, and the `POST /groups/{gid}/members/$ref` 404s because the just-created directory object has not replicated yet (that "reference-property objects" wording is the `$ref` target failing to resolve). Fixed in `shared/providers/azure/entra.py`: `_retry_while_missing` retries 404-shaped failures (4 attempts, 0.5s doubling ≈ 3.5s worst case) and `add_user_to_group` now (a) retries while the user/group is unresolvable, (b) treats an already-member re-add as success (Graph reports it as a 400 "already exist"), and (c) degrades to a logged warning rather than raising. `create_group_if_not_exists` tolerates a concurrent-create duplicate, and `_create` wraps the group reconcile best-effort. **Why this is safe:** on Entra the authoritative role is `tenant_user.role` (read by the claims provider), so the Entra group is a secondary signal and must never fail provisioning — unlike Cognito, where group membership *is* authoritative (that path is unchanged). Covered by `tests/unit/test_entra_identity_provider.py::TestReplicationLagTolerance`.

**Implementation notes / feature added (2026-10-16 — account activation so every role can actually log in):** operator-provisioned users (the initial tenant admin via `create_tenant`, and staff/customers via `create_user`) were created in the IdP with a random password and **no email**, so they could never complete a first sign-in — surfacing downstream as `JWT is missing required claims` (they authenticated but never had a usable session). Customers self-registering were fine (`create_user_with_password` sets their own password); only operator-provisioned users were stranded. Added a ShipX-branded **account-activation** flow mirroring `customer_invite`:

- **Data:** `tenant_user_activation` (migration 055) — single-use, 48h, SHA-256-hashed token keyed to `tenant_user`, RLS tenant-isolated (`shared/activation.py`).
- **Issue:** `service.issue_activation` mints a token and emails the user an `account_activation` notification with a `{APP_BASE_URL}/activate/{token}` link (rendered as a CTA button; `APP_BASE_URL`, else derived from `ENTRA_REDIRECT_URI`'s origin). Called best-effort from `create_tenant` (admin) and `create_user` (staff/all roles) — never fails provisioning; resendable.
- **Public endpoints (no JWT):** `GET /v1/activate/{token}` → `{email, full_name}` preview; `POST /v1/activate/{token}` `{password}` → sets the chosen password in the IdP (`IdentityProvider.set_password`, `forceChange=false` — Entra via the Graph provisioning app; Cognito `admin_set_user_password Permanent`) and consumes the token. Added to `shared/http_routing.py` `PUBLIC_ROUTES`/`ROUTES` and `infrastructure/aws/modules/api-gateway` `public_routes`.
- **Delivery in non-production:** the activation email is subject to the recipient guard (`shared/notifications.is_recipient_allowed`), which **fails closed** — outside `ENVIRONMENT=production` nothing is sent unless the address appears in `NOTIFICATION_ALLOWLIST` (dev/staging hold real customer contacts imported from client manifests). Found live 2026-10-17: provisioning created the token but logged `Notification suppressed outside production — recipient not in NOTIFICATION_ALLOWLIST (event=account_activation)`, and the Azure infra had **no variable for it at all** — `ENVIRONMENT` was unset too (every log line read `"environment": "unknown"`). Both are now wired through the `container_app` module (`environment_name`, `notification_allowlist`); set `notification_allowlist` in the environment's tfvars to receive activation mail in dev. The token is valid regardless, so a suppressed email can be re-sent with the resend action below.
- **Resend:** `POST /v1/tenant/users/{id}/resend-activation` (tenant_admin) → `service.resend_activation` re-issues the link (invalidating any prior unconsumed one) — for users provisioned before activation existed, or whose link expired. Surfaced as a "Resend activation link" button on the staff user detail page.
- **Frontend:** `/activate/:token` (`ActivateScreen.tsx`) — fixed email + new-password form; `activationApi` client.
- Covered by `tests/unit/test_activation.py`, `test_entra_identity_provider.py::set_password`. The claims pipeline itself was already correct; this gives provisioned users a first-login path, so **all roles** can sign in.

Cookie attributes (`services/auth/handler.py`): no `Domain` attribute (host-only scope — never sent to the frontend's own origin, only back to the API host that set it); `Max-Age` matches Cognito's `refresh_token_validity` (30 days, `infrastructure/aws/modules/cognito/main.tf`). Requires `allow_credentials = true` on the API Gateway CORS config (`infrastructure/aws/modules/api-gateway/main.tf`) — enforced via a Terraform variable validation block rejecting a wildcard `cors_allow_origins`, since browsers refuse credentialed cross-origin responses against a wildcard origin regardless.

## Notification Template Management

Tenant admins can customise per-event-type message copy:

| Method | Path | Role |
|---|---|---|
| GET | `/v1/tenant/notification-templates` | `tenant_admin` |
| GET | `/v1/tenant/notification-templates/{event_type}/{channel}` | `tenant_admin` |
| PUT | `/v1/tenant/notification-templates/{event_type}/{channel}` | `tenant_admin` |
| DELETE | `/v1/tenant/notification-templates/{event_type}/{channel}` | `tenant_admin` (Phase 5c: back to the default) |

`channel`: `sms`, `whatsapp`, `email`. Stored in `notification_template` table (migration 024, RLS-enabled). Embedded into SQS messages at enqueue time by `shared.notifications.enqueue_notifications`.

## Tenant Activity Log (2026-09-07)

**Ground-truth gap found live, reported directly by the user:** "we need to ensure that we have log trail for everything, since it has to do with people's goods and money, so that the tenant admin can see every activity going on." Two problems, both real:

1. **The only surface was a small dashboard widget** (`shell/ActivityFeed.tsx`, ~8 rows, no filtering) — a tenant admin had no page to actually browse or search the audit trail, unlike platform admins, who already had a full `PlatformAuditLog.tsx` page for platform-level actions. Added `frontend/src/pages/tenant-admin/ActivityLog.tsx` (route `/admin/activity-log`, nav entry under Admin), modelled directly on that existing page: filters, cursor pagination, and an expandable before/after diff per row.
2. **`GET /v1/tenant/activity`'s "lean projection" excluded `before_state`/`after_state` entirely** — "the feed only shows who/what/when" was fine for an 8-row dashboard widget, but is not an audit trail a tenant admin can actually verify a payment or refund against. `repository.list_tenant_activity()` now selects and returns both (`audit_log` already stores them; only `list_tenant_activity`'s hand-picked column list was excluding them).

**Follow-up the same day — the first filter (a single "Record type" dropdown) wasn't real filtering/sorting/search, reported directly by the user.** `GET /v1/tenant/activity` gained the full set, all combinable (`AND`, never a silent `OR` that would widen what an admin thinks they're looking at):

- `?entity_type=` now accepts **one or more** comma-separated values via `= ANY(%(entity_types)s)` — same contract as `GET /v1/containers`'s multi-status filter. This is what makes **categorization** real: the frontend groups every `entity_type` into six categories (Money, Goods & shipments, Customers, Staff & access, Settings, System) and sends every type in a category as one request when a category (not a specific type) is selected — "show me everything money-related" is a real query, not just a label.
- `?action=` — `CREATE` / `UPDATE` / `DELETE` / `STATUS_CHANGE`.
- `?q=` — matches the actor's name **or** the affected record's id (`u.full_name ILIKE %(q)s OR a.entity_id::text ILIKE %(q)s`). This is the actual "search" a money/goods audit trail needs: paste a `billing_id` or `payment_claim.id` to see every action ever taken on that one specific record, or type a name to see everything one person did.
- `?created_after=` / `?created_before=` — ISO dates, same contract as the container list's date-range filter; the frontend uses the shared `DateRangeFilter` component (7/30/90-day presets).
- `?sort=asc|desc` (default `desc`) — passed straight through to `build_paginated_query`'s existing `sort_direction` parameter, which already flips the cursor comparison operator correctly for either direction, so ascending pagination ("oldest first") works with no separate code path.

**Auditing actual log *coverage* while building this turned up real gaps in the backend, not just the viewer** — several money- or goods-affecting writes had no `log_audit()` call at all, so even the new page would have shown nothing for them:

- `billing.handle_payment_due` (creates the invoice itself — the money leaving no trace at all) — now logs `entity_type="billing"`.
- `billing.reject_dispute` (every other dispute transition already logged; reject was the one exception) — now logs `entity_type="cbm_dispute"`.
- `claims.log_missing_item` / `update_missing_item`, `claims.log_seized_item` / `update_seized_item`, and the `refund_request` each can trigger on compensation/recovery — none were logged at all. Now all four log, plus a separate entry for the triggered refund.
- `excel.import_packing_list` and `excel.process_manifest_import` (bulk-creating containers/customers/packing lists/cartons — goods entering the system with zero trail) — each now writes **one summary entry**, not one per row, since a single import can create dozens of records.
- `tenant_management.deactivate_charge_type` (create/update both logged; deactivate was the exception) — now logs.

**A separate, more serious bug found while adding the `billing.handle_payment_due` entry — see `02_shared_utilities.md`'s matching write-up:** `shared.audit.log_audit()` never raises on failure, and two system-triggered call sites were passing a non-UUID placeholder string (`"gateway"`, `"system"`) into `actor_id`, a `UUID` column — every webhook-confirmed payment had **silently never been audit-logged** since that code existed, with nothing surfacing the failure. Fixed by passing `None` instead (a legitimate "no human actor" value the column already supports) and typing `log_audit`'s `actor_id` as `str | None`.

Verified live against the real local stack: `GET /v1/tenant/activity?entity_type=payment_claim` correctly returns the full history for that entity type with real `before_state`/`after_state` (a real customer's claim submission → a real staff confirmation, both fully attributed); the new page renders it with a working filter dropdown and expandable diff. Confirmed the `log_audit` fix directly: reproduced the `invalid input syntax for type uuid: "gateway"` failure against the real DB, then confirmed passing `None` writes a real row.

Tests: `TestTenantActivityFeed` (entity_type/action/search/date-range/sort param passthrough) and the new `TestListTenantActivityFiltersRepository` (asserting the actual SQL each filter produces, and that they combine with `AND`) in `test_tenant_management.py`; `TestMissingSeizedItemAuditLogging` (`test_claims.py`); `TestRejectDisputeAuditLogging` (`test_billing.py`); `ActivityLog.test.tsx` (frontend — category narrows record-type options and clears on category change, action/search/sort each re-fetch correctly, Clear filters resets everything together). See `17_testing.md` for the full list.

Verified live against the real local stack: Category → "Money" correctly returned only the 7 money-related entity types and narrowed the Record-type dropdown to match; selecting a specific type within it narrowed further; searching "Emeka" correctly isolated that one actor's entries; switching sort to "Oldest first" correctly flipped the first row from the newest to the oldest real record.

**Third same-day follow-up, three separate pieces of direct user feedback:**

1. **Custom date range.** The day-preset `DateRangeFilter` alone isn't "fully functional" date filtering for an audit trail — added explicit "From"/"To" date inputs (`?created_after=`/`?created_before=` already existed on the backend from the filtering pass above; this is a frontend-only addition). A custom date always wins over the preset — picking one clears the other, so the two controls never silently disagree about what's actually being queried.
2. **The "Details" modal opened in the wrong place.** It used to render as a block appended *after the entire table* — clicking it on any row but the last meant scrolling well past the rest of the list, and the diff's position moved depending on which row was clicked. Now a `Modal` (design system component), which opens in the same place regardless of which row was clicked and never disturbs the table's scroll position.
3. **Impersonation records must not be visible to a tenant admin at all — reported directly, alongside a broader instruction that a platform admin must never see a tenant's sensitive financial data or logs.** Investigating turned up that `start_impersonation`/`end_impersonation` were writing `IMPERSONATION_START`/`IMPERSONATION_END` into the **tenant's own** `audit_log` (`entity_type="impersonation_session"`) — a platform-admin action performed *on* a tenant, not a tenant-side business event, and (per the bug found in the same investigation) never actually landing there anyway because `IMPERSONATION_START`/`END` aren't valid CHECK values (see `02_shared_utilities.md`'s widened writeup). Fixed properly, not just papered over in the UI: `services/tenant_management/impersonation.py` now calls `repository.insert_platform_audit()` instead of `shared.audit.log_audit()` — the same mechanism every other platform-level action already uses, visible only via `PlatformAuditLog.tsx`, never via a tenant's own `GET /v1/tenant/activity`. `list_tenant_activity()` also gained a hard `AND a.entity_type NOT IN ('impersonation_session')` clause on every query, unconditionally — belt-and-suspenders: a tenant admin cannot see one even if they explicitly ask for it by name in `?entity_type=`, and the exclusion holds even if a future call site regresses and writes one into the wrong table again. The frontend's Record-type dropdown no longer offers "Impersonation" as an option at all.

   **The broader ask — platform admin should not see a tenant's financial information generally, not just this one log type — is a real, separate policy question about what an impersonation session (or any platform-admin view of a tenant) is allowed to read, not something to guess at unilaterally.** Flagged back to the user rather than assumed; not yet implemented pending their answer on scope (e.g., whether impersonation should be blocked from Billing/Refunds/Claims entirely, or whether specific fields should be masked while the rest of the page stays usable for support purposes).

Tests: `TestImpersonationAudit` (`test_impersonation_audit.py`, new — confirms both functions call `insert_platform_audit`, not `log_audit`), `TestTenantActivityExcludesPlatformOnlyRecords` (`test_tenant_management.py` — the exclusion holds even when explicitly requested), plus new `ActivityLog.test.tsx` cases for the custom date range and the missing impersonation option.

## Platform Admin Impersonation

Platform admins can open a read-only support session on a tenant, seeing it as a Tenant Admin would, for support/debugging. Implementation: `services/tenant_management/impersonation.py`, `shared/auth.py`, `shared/support_session.py`.

**Since 2026-12-08 (impersonation audit Phase 3, IMD-4 (b), IMD-5 (b), IMD-6 (a)) a session has no token.** Steps 1–4 and 8 below are the model as it stood before; they are struck through where Phase 3 replaced them.

### How it works
1. ~~`POST /v1/platform/tenants/{id}/impersonate` — validates tenant is `active`, finds an active `tenant_admin` user, creates an `impersonation_session` row (migration 028), mints a short-lived HS256 JWT carrying `impersonated_by`, `session_id`, `read_only=true`. Returns the token + `expires_at`.~~ **Since Phase 3:** validates the tenant is `active` and the caller is in the platform directory, creates the `impersonation_session` row with no target user (`target_user_id` NULL, migration 106) and returns `{session_id, expires_at, …}`. Nothing is signed.
2. ~~The caller uses the impersonation token as a Bearer token in subsequent requests.~~ **Since Phase 3:** the platform admin keeps their own sign-in (it keeps refreshing) and sends `X-Support-Session: {session_id}` on every request outside `/v1/platform/`.
3. ~~The Lambda authorizer (`services/authorizer/handler.py`) detects the token type and validates it: verifies HS256 signature, checks the session is still active in DB.~~ **Since Phase 3:** the gateway sees only the admin's ordinary OIDC token. `shared/auth.get_tenant_context`, for a platform-admin caller (after the MFA check) on a non-platform path carrying the header, checks the session is live and **owned by the caller** (`shared/impersonation_sessions.get_live`, 10-second cache, evicted on end; a failed lookup is 503, fail closed). Ended, expired, unknown or non-UUID → 401 `SUPPORT_SESSION_ENDED`; another admin's session → 401 and a `permission_refused` security event (`not_session_owner`). The header is ignored on `/v1/platform/` routes and from non-platform callers; `impersonated_by`/`read_only` claims on any token are ignored.
4. ~~`shared/auth.py:get_tenant_context()` populates `TenantContext.impersonated_by`, `.session_id`, `.read_only=True`.~~ **Since Phase 3:** the context is the session's tenant, user `support_session.SUPPORT_USER_ID` (`00000000-0000-4000-8000-00000000c0de`, a support identity that is no tenant user, IMD-5), roles `[tenant_admin]`, `impersonated_by` = the admin's subject, `read_only=True`. It checks the tenant is active and skips the maintenance gate, the `tenant_user` lookup, the tenant traffic limit and the tenant's MFA policy.
5. `shared/auth.py:get_tenant_context()` calls `assert_not_read_only(ctx, method)` internally after building the context — this is the **single central chokepoint**. The HTTP method is read directly from `event.requestContext.http.method`. No individual write handler needs to call the guard; any future handler that calls `get_tenant_context()` is automatically protected. Non-GET/HEAD/OPTIONS requests with `read_only=True` raise `BusinessRuleViolationError(rule_id="IMPERSONATION_READ_ONLY")` (HTTP 422; this line said 403 until 2026-12-07, but `BusinessRuleViolationError` has always been 422) before reaching business logic.
6. `DELETE /v1/platform/impersonation/{session_id}` — ends the session; sets `ended_at` + `end_reason` (+ `ended_by` since Phase 3c); writes `IMPERSONATION_END` audit record.
7. **Since Phase 3c:** starting needs `{reason, ticket_ref?}`, stored on the session (migration 087) and in `IMPERSONATION_START`; an ended or expired session is refused (401) from its next request, checked in `shared/impersonation_sessions.py`. Before this an ended session's token kept working until it expired, so "end session" ended nothing but the row.
8. ~~**Since 2026-12-07 (impersonation audit Phase 0):** start signs the token *before* writing, then inserts the session and its `IMPERSONATION_START` row in one transaction, so a failure leaves nothing behind. With no signing secret it answers **503** `SERVICE_UNAVAILABLE`.~~ **Since Phase 3** nothing is signed; the session and its `IMPERSONATION_START` row are still written in one transaction.
9. **Since 2026-12-07 (impersonation audit Phase 1):** starting needs step-up (`X-Step-Up-Token`), like the other dangerous platform actions; the SPA's `fetchWithAuth` already asks for it on any `/v1/platform/` 403 `STEP_UP_REQUIRED`. During a session: refund bank details are masked (`••••6789`, account name `••••`); every export and document download (a path ending `/export` or `/download`, except the `GET /v1/tenant/export` status) is refused with 422 `IMPERSONATION_EXPORT_BLOCKED`; and an audited tenant action goes to the platform audit log as `SUPPORT_SESSION_ACTIVITY` under the platform admin, never to the tenant's log (`shared/support_session.py`). A session stops verifying once its starter is no longer `active` in the platform directory, and disabling an admin ends their sessions (`end_reason = 'admin_disabled'`). Suspending or offboarding a tenant writes one `IMPERSONATION_END` row per session it ends.
10. **Since 2026-12-07 (impersonation audit Phase 2):** every request in a session is recorded after its handler runs (`shared/http_routing.invoke_handler` → `support_session.record_access`: method, templated route, status) in `support_session_access` (migration 105), listed by `GET /v1/platform/impersonation/{id}/access` and shown on Tenant 360's Support tab. A session's requests are not metered (`api_calls`) and do not count against the tenant's traffic limit. ~~The local dev server verifies support tokens with the same `verify_impersonation` as the cloud.~~ Since Phase 3 `record_access` records only a session `get_tenant_context` verified for this request (`support_session.mark_verified`; `begin_request` clears it first), and the local server needs no verification of its own: the header goes through the same `get_tenant_context`.
11. **Since 2026-12-08 (impersonation audit Phase 3, IMD-6 (a)): Azure only.** AWS Lambda has no shared dispatch to record what a session opened, so `support_session.available()` is false there (`AWS_LAMBDA_FUNCTION_NAME` set): start answers 422 `SUPPORT_SESSIONS_UNAVAILABLE` and `GET /v1/platform/me` returns `support_sessions_available: false`, which hides "Impersonate" in the console.

### ~~Token format (HS256 JWT)~~ — retired 2026-12-08 (Phase 3)
A session has no token; the claims below are ignored wherever they appear. Kept for history.
```json
{
  "sub": "target_user_id",
  "tenant_id": "target_tenant_id",
  "role": "tenant_admin",
  "impersonated_by": "platform_admin_user_id",
  "session_id": "uuid",
  "read_only": true,
  "exp": 1234567890,
  "iat": 1234567890
}
```
~~Signing secret: `IMPERSONATION_SECRET`~~ — removed with the token (Phase 3). Step-up and the sign-in cookie keep secrets of their own (`STEP_UP_SECRET`, `AUTH_TX_SECRET`).

### ~~Terraform changes required~~ — not needed since Phase 3
~~Replace the native Cognito JWT authorizer with a Lambda REQUEST authorizer … `IMPERSONATION_SECRET_ARN`.~~ The authorizer verifies OIDC tokens only; support sessions are Azure-only (step 11).

### `impersonation_session` table (migration 028)
Platform-scoped (no tenant RLS). Columns: `id, platform_admin_id, target_tenant_id, target_user_id, target_role, read_only, started_at, expires_at, ended_at, end_reason`.

## Shipping-Company Onboarding Requests (added 2026-10-11)

**Problem:** a shipping company (a *tenant*) had no public way to get onboarded — tenant creation was platform-admin-only, and the public `/register/:slug` page is customer-scoped (it demands a company slug). The two audiences were blurred: a company landing on `/register` was told to "use the link your shipping company gave you."

**Model — admin / sales-led.** A public lead form (`POST /v1/onboarding-requests`) captures a company's interest; a platform admin reviews the queue and provisions the tenant via the existing `POST /v1/platform/tenants`, passing `onboarding_request_id` to link + close the lead in one action. **No public/open tenant creation.** Customer onboarding (invite / `/register/:slug`) is unchanged.

- **`POST /v1/onboarding-requests`** (public, no JWT). Body (`CreateOnboardingRequest`): `company_name`, `contact_name`, `contact_email` (required); `contact_phone`, `monthly_volume`, `notes` optional; `origin_country`/`destination_country` default `China`/`Nigeria`. Inserts a `tenant_onboarding_request` row (status `new`) and best-effort `publish_event("OnboardingRequested", tenant_id=PLATFORM)` so notifications emails **platform ops** (not a customer). Returns only `{id, status}` — no account, no password, no tenant. No PII logged (only the request id). Registered as public in `shared/http_routing.py` `PUBLIC_ROUTES` **and** `infrastructure/aws/modules/api-gateway` `public_routes`, and short-circuited at the top of `lambda_handler` before `get_tenant_context`.
- **`GET /v1/platform/onboarding-requests?status=`** / **`GET …/{id}`** (platform_admin) — review queue, newest first.
- **`PATCH /v1/platform/onboarding-requests/{id}`** (platform_admin) — `OnboardingRequestStatusUpdate` (`status`, optional `rejection_reason`); audited via `insert_platform_audit("ONBOARDING_REQUEST_UPDATED")`.
- **`POST /v1/platform/tenants` extension:** optional `onboarding_request_id` in the body — on a successful create, `create_tenant` best-effort links `tenant_id` onto the lead and flips its status to `provisioned` (sets `reviewed_by`/`reviewed_at`). Failure to link is logged, not fatal (the tenant is already created).

Repository functions (`insert_onboarding_request`, `list_onboarding_requests`, `get_onboarding_request`, `update_onboarding_request`) run at `PLATFORM_TENANT_ID` scope (like `platform_settings`); writes use `RETURNING *` and `execute_write_with_tenant` returns the single row. Table defined in **migration 054** (`05b_database_schema_extended.md`). Tests: `tests/unit/test_onboarding.py`.

## Acceptance Criteria

- [x] All 25+ routes handled with correct role authorization
- [x] Tenant creation provisions Cognito user + group + default config
- [x] Tenant creation auto-generates `slug` from `company_name` (migration 023)
- [x] Tenant suspension blocks all API access for that tenant
- [x] User creation checks tier limits before provisioning
- [x] Dollar rate updates recorded in tenant_config with audit trail
- [x] Dollar rate changes append to `rate_history` (migration 025, best-effort)
- [x] CBM rate has dedicated `GET/PUT /v1/tenant/cbm-rate` endpoints with history tracking
- [x] `GET /v1/tenant/rate-history` returns paginated rate history (supports `?rate_type=dollar_rate|cbm_rate`)
- [x] Role change calls `global_sign_out` to invalidate existing JWT immediately (best-effort)
- [x] Outbound webhook fires on `container.status_updated` with HMAC-SHA256 signature
- [x] `POST /v1/tenant/users/{id}/resend-invite` re-sends Cognito temp-password email
- [x] `POST /v1/tenant/users/{id}/reset-password` triggers Cognito password reset
- [x] `POST /v1/tenant/users/{id}/reactivate` undoes a deactivation (Cognito `admin_enable_user` + `status = 'active'`), re-checking the tier seat limit so a tenant cannot reactivate past its plan
- [x] `GET /v1/health` on all Lambdas (no JWT, returns `{"status":"healthy"}`)
- [x] Customer search supports `?q=` parameter with ILIKE
- [x] Platform dashboard aggregates cross-tenant metrics
- [x] All mutations logged to audit_log or platform_audit_log
- [x] Events published: TenantOnboarded, TenantSuspended
- [x] PATCH user supports `full_name`, `locale`, and/or `roles`/`primary_role` with Cognito sync (email immutable)
- [x] Multi-role staff support (migration 039, 2026-07-20): `tenant_user` can hold more than one role; `POST`/`PATCH /v1/tenant/users` take `roles`/`primary_role` (breaking change — `role` singular removed, no dual-path back-compat); `TenantContext.assert_role()` does a set-intersection against the user's full `roles`, not just the active/primary role — verified against all 113 existing `assert_role`/`require_roles` call sites (count and call shapes unchanged)
- [x] `CognitoClient.sync_user_groups()` fixes a real pre-existing bug: role changes previously never updated Cognito group membership, so they had no effect on permissions after re-login — verified live (Moto): removing a role via PATCH actually removes the corresponding Cognito group (`admin-list-groups-for-user` before/after), and a subsequent request gated to the removed role 403s
- [x] GDPR: DELETE /customers/{id} anonymises PII in place (Art. 17)
- [x] GDPR: GET /customers/{id}/export returns full data bundle (Art. 20)
- [x] Platform admin JWT uses `PLATFORM` tenant and unprefixed `platform_admin` group
- [x] POST /v1/register/{slug} — public self-registration resolved from the explicit path slug (falls back to Host-header slug/custom_domain only when no slug is supplied); creates the tenant_user row customer.user_id's FK requires (2026-08-28 fix — previously wrote the Cognito sub directly into that FK column and could never succeed)
- [x] POST /v1/customers/{id}/invite, GET /v1/invites/{token}, POST /v1/invites/{token}/accept — customer account-creation invites (customer_invite table, migration 042); accept creates the same tenant_user row + link the self-register fix does; single-use, 48h expiry, resend invalidates the prior token
- [x] GET/PUT /v1/tenant/notification-templates/{event_type}/{channel} — custom template management
- [x] POST /v1/platform/tenants/{id}/impersonate — creates read-only 30-min impersonation session; audits IMPERSONATION_START; refuses if tenant not active. ~~mints HS256 JWT; refuses if no tenant_admin~~ (no token and no target user since Phase 3, 2026-12-08)
- [x] DELETE /v1/platform/impersonation/{session_id} — ends session; audits IMPERSONATION_END
- [x] Starting a session needs step-up; masked bank details, no exports, session audits in the platform log; a disabled admin's sessions end; bulk ends audited (impersonation audit Phase 1, 2026-12-07)
- [x] GET /v1/platform/impersonation/{id}/access — the pages a session opened; session requests unmetered and outside the tenant traffic limit; DELETE `?reason=abandoned`; start returns names (impersonation audit Phase 2, 2026-12-07)
- [x] A support session is the admin's own token + `X-Support-Session`, owned by the caller, reading as a support identity; no token, no signing secret; Azure only, hidden on AWS; 401 `SUPPORT_SESSION_ENDED` (impersonation audit Phase 3, 2026-12-08)
- [x] impersonation_session table (migration 028, platform-scoped, no RLS)
- [x] Shipping-company onboarding (admin/sales-led, 2026-10-11): public `POST /v1/onboarding-requests` records a lead (no account/tenant created), emits `OnboardingRequested` to platform ops; platform `GET/GET{id}/PATCH /v1/platform/onboarding-requests` review queue; `POST /v1/platform/tenants` accepts `onboarding_request_id` to link + mark the lead `provisioned`; `tenant_onboarding_request` table (migration 054, platform-scoped, no RLS)
- [x] ~~Lambda authorizer (services/authorizer/handler.py) accepts both Cognito RS256 and ShipX HS256 impersonation tokens~~ OIDC only since Phase 3 (2026-12-08); synthesises cognito:groups for get_tenant_context() compatibility
- [x] TenantContext.read_only enforced centrally: `get_tenant_context()` calls `assert_not_read_only()` internally (single chokepoint in `shared/auth.py`) — POST/PATCH/PUT/DELETE with `read_only=True` return 403 IMPERSONATION_READ_ONLY before any business logic; GET/HEAD/OPTIONS pass through; public/webhook routes unaffected (they bypass `get_tenant_context()` entirely)
- [x] Webhook config save: PUT /v1/tenant/config accepts `webhook_config` (endpoint_url validated HTTPS, enabled, events validated against WebhookEventType enum); secret preserved on update, generated on first save, never returned in GET (masked to `****`)
- [x] POST /v1/tenant/config/webhook/rotate-secret — generates cryptographically random 64-char hex secret via `secrets.token_hex(32)`; returns plaintext once; audited
- [x] POST /v1/tenant/config/webhook/test — sends signed test event to configured URL using same HMAC-SHA256 path as real events; returns `{success, status_code, error}`
- [x] Locale (EN/ZH): `tenant_user.locale` writable via PATCH /v1/tenant/users/{id} (tenant_admin) and PATCH /v1/tenant/me (any authenticated role); validated against `{"en","zh"}`; locale NOT synced to Cognito (DB-only); tracking service passes `locale` from `get_customers_for_container` to `enqueue_notifications` so ZH customers receive Chinese-language notifications

## Customer signup link — `/v1/tenant/registration-link` (2026-11-13)

A company can now see, share and switch off the public customer signup link.
**It did not create that link.** `POST /v1/register/{slug}` has been public and
ungated since it was written, so every tenant already had a working signup
route whether or not anyone told them — what was missing was any way to see it
or turn it off.

### Endpoints

| method | path | role | notes |
|---|---|---|---|
| `GET` | `/v1/tenant/registration-link` | any staff | returns `{enabled, slug, updated_at}` |
| `PATCH` | `/v1/tenant/registration-link` | `tenant_admin` | body `{"enabled": bool}` |

Read is open to any staff role — knowing your own company's signup link is not
privileged, and staff share it. Writing is `tenant_admin` only, because turning
it **on** opens an unauthenticated route into the tenant. Every change is
audited (`UPDATE_SELF_REGISTRATION`, with before/after).

### The switch

Stored in `tenant_config` under `self_registration` as `{"enabled": bool}` — a
config row rather than a tenant column, since `tenant_config` is already a
generic key/value store with RLS and an audit trail, so this needed no
migration.

**Defaults to enabled**, deliberately. Defaulting to disabled would have
silently cut off any customer already using a link, and there is no telemetry
to say nobody is.

When disabled, `POST /v1/register/{slug}` returns the **same** refusal as a
suspended tenant (`422`, "This tenant is not accepting new registrations"). The
message is identical on purpose: an unauthenticated caller should not be able
to distinguish "this company switched signup off" from "this company is
suspended".

### Rate limiting (new)

The public register endpoint creates a Cognito user and two rows, needs no
credentials, and **had no throttle at all**. That was survivable while the link
was undiscoverable; it stops being survivable once companies put it on a QR
poster.

`shared/rate_limit.py` adds a fixed window — 10 attempts per IP per 15 minutes
— counted *after* tenant resolution so a caller cannot burn another tenant's
allowance by guessing slugs. All attempts count, not only successes. Returns
`429` via `RateLimitExceededError`, a `LogisticsBaseError`, so it maps through
the normal RFC 7807 path. The message names no slug, company or address.

**Fails open** when Redis is unreachable, matching `shared/auth.py`'s
tenant-status cache. A Redis blip should not stop the world signing up; the
cost is that whoever can take Redis down also removes the throttle, which is
why it is one layer among several.

### A pre-existing 500 fixed alongside

Self-registration validated email uniqueness but not phone, while
`idx_customer_tenant_phone_unique` enforces one customer per phone per tenant.
A returning customer signing up with a different email hit a raw
`psycopg2.UniqueViolation` surfacing as an **unexplained 500**. Now a clean
`409`. Checked *after* normalisation, because the index is on the normalised
value — comparing raw input would miss `0816…` against a stored `+234816…`.
## Implementation notes — audit Phase 2: access and abuse (2026-11-15)

- **Deactivated staff lose access at once (SEC-02).** `DELETE /v1/tenant/users/{id}` disables the identity-provider account, sets `tenant_user.status = 'deactivated'`, calls
  `global_sign_out` (best effort; revokes the refresh token) and evicts the cached identity (`shared.auth.evict_identity_cache`). The status is what denies an *already-issued*
  token: `get_tenant_context` now checks the user's `tenant_user` row on every request (previously only a token with **no** tenant claim ever consulted the database), so the
  very next request gets `401`, not at token expiry. Role changes evict the cached identity too, because the Entra fallback path reads the role from it. A failed user
  lookup is `503` (fail closed). Detail and trade-offs: `00_CROSS_CUTTING_STANDARDS.md` §8.7.
- **Erasing a customer ends their login (SEC-02).** `DELETE /v1/customers/{id}` (GDPR erasure) reads `customer.user_id` *before* the erasure nulls it, deactivates that portal login the same way (`_revoke_login`,
  audited as `STATUS_CHANGE` with `reason: customer_erasure`) and only then erases the record, so a failure leaves a customer that can be retried. **Updated 2026-11-16:** the erasure also
  deletes the identity-provider account (`IdentityProvider.delete_user`; Cognito `AdminDeleteUser`, Entra Graph `DELETE /users/{id}`; a missing user is a no-op), strictly and *before* the row
  loses the email that finds it, then scrubs the `tenant_user` row (`email` -> `erased-{id}@erased.invalid`, `full_name` -> `Anonymised`, `cognito_sub` cleared, `deactivated`). A failure at the
  provider leaves the customer unerased so the whole erasure can be retried; an already-erased login is skipped.
- **`get_customer_by_email`** now returns `{id, name}` and matches case-insensitively (it selected only `id`, and compared exactly, so a re-cased email would have slipped past the duplicate check).
- **Test-suite note:** `tests/unit/test_auth.py::TestIdentityResolutionFallback::test_explicit_tenant_claim_skips_the_db_entirely` asserted the vulnerable behaviour and was rewritten
  (`..._does_not_use_the_identity_fallback`). A global autouse fixture in `tests/conftest.py` stubs the active-user check for handler-level tests, which build tokens from made-up claims; the check is covered by
  `tests/unit/test_auth.py` and, against a real database, `tests/db/test_access_revocation.py`.
- **Acceptance:** [x] a token issued before deactivation gets `401` on the next request; [x] an erased customer's token gets `401`; [x] new and existing registration emails get identical status and body;
  [x] one tenant's traffic cannot throttle another's.

## Implementation notes — tenant data export at offboarding (audit BE-10, 2026-11-17)

**Gap closed.** FR-TN-004 and resolved question 11 of the PRD promise a full data export when a tenant leaves. Only the per-customer GDPR export existed, and the cleanup job deleted everything 90 days after offboarding, so a tenant's records could be destroyed without ever being handed over.

**What happens now.**
1. `DELETE /v1/platform/tenants/{id}` sets the status and queues an export (`tenant_offboarding_export`, migration 067) in one transaction. The platform audit `TENANT_OFFBOARDED` entry names the export.
2. The hourly job `services/scheduled/offboarding_export.py` claims queued exports (`FOR UPDATE SKIP LOCKED`), reads every table in `shared/tenant_data.TENANT_TABLES` in the tenant's own RLS scope, and writes `{tenant_id}/exports/offboarding/{export_id}.zip`: `manifest.json` (format, version, per-table file, rows, omitted and decrypted columns), `README.txt`, `tenant.jsonl`, `tables/{table}.jsonl`. JSON Lines, not CSV: exact types (money as decimal strings, times ISO 8601 UTC) and nothing a spreadsheet runs as a formula. It records size, SHA-256 and row counts, and writes `TENANT_DATA_EXPORTED` to the platform audit log. A failure is retried hourly up to 3 attempts; a worker that dies leaves it `running`, reclaimed after 60 minutes.
3. The platform tenant page shows the export and offers a download: `POST …/offboarding-export/link` signs a 300-second link with `Content-Disposition: attachment` and records `TENANT_EXPORT_LINK_ISSUED` (actor, IP). If that record cannot be written, no link is issued.
4. The 90-day cleanup refuses to delete a tenant until an export requested at or after its latest offboarding has completed (`16_scheduled_jobs.md`). The archive lives in the tenant's own storage prefix, so it is deleted with the tenant: download it within the 90 days.
5. Reactivation cancels an export not yet written, so a later offboarding queues its own; an export from an earlier offboarding never counts as this one's.

**Threat model.**
- *Trust boundaries:* platform admin (JWT, `platform_admin`) → tenant_management API; the export job (platform role, no user) → database → object storage; storage → the admin's browser through a presigned URL.
- *Data:* every record the tenant kept, including customers' names, phones and addresses, and, decrypted, ID numbers (`pickup_record.id_number`) and bank details (`refund_request.account_number`, `account_name`). An archive the tenant cannot read is no handover, so these are decrypted; a field that fails to decrypt fails the export rather than handing over ciphertext.
- *A non-platform caller asks for a link:* every `/v1/platform/*` route asserts `platform_admin` first (403; tested for tenant admin, staff and customer).
- *A leaked link:* it expires after 5 minutes, and each issuance is audited with actor and IP.
- *A forged or corrupted key:* the key comes from our own row and is still checked to sit under `{tenant_id}/exports/offboarding/` with no `..` before it is signed. IAM limits the job's `s3:PutObject` and tenant_management's `s3:GetObject` to `*/exports/offboarding/*`. Ids are UUID-checked before they become keys.
- *Secrets in the archive:* left out by the inventory: `tenant_user_activation.token_hash`, `customer_invite.token_hash`, `release_note.pickup_code_hash`; inside `tenant_config`, `webhook_config.secret` and `paystack_config.secret_key_encrypted`. Tested against the archive bytes.
- *Another tenant's rows:* each table is read with `execute_with_tenant(tenant_id, …)`, so RLS applies on top of the `WHERE tenant_id` (or parent join).
- *Personal data in logs:* a failure logs the exception type and file:line, never its message or traceback text (a database or decryption error can quote a row); `last_error` stores the type name only. Tested.
- *Deletion before handover:* the cleanup refuses, logs it, and counts it (`refused`).
- **Residual risk (owner call):** the archive is protected at rest by the bucket's encryption only, not field-level, for up to 90 days; any platform admin can download it (audited). Delivering it encrypted to a passphrase the tenant supplies would close that; not done.

**Wire format.** New: `GET /v1/platform/tenants/{id}/offboarding-export` → `{tenant_status, status, export_id, requested_at, completed_at, size_bytes, sha256, row_count, attempts, max_attempts, retrying, can_queue, deletion_scheduled_at}`; `status` is `none|pending|running|completed|failed|cancelled`. `POST …/offboarding-export` returns the same. `POST …/offboarding-export/link` → `{download_url, expires_at, filename, size_bytes, sha256}`. Errors: 404 (tenant id not a UUID, or unknown), 422 `OFFBOARDING_EXPORT_NOT_OFFBOARDED`, `OFFBOARDING_EXPORT_IN_PROGRESS`, `OFFBOARDING_EXPORT_NOT_READY`.

**Verified locally (2026-11-17).** Migration 067 applied to the dev database. `tests/db/test_offboarding_lifecycle.py` offboards a tenant with rows in 20+ tables, writes the archive to local S3 (Moto), reads it back (no secrets or token hashes in the bytes, the ID number decrypted), then runs the cleanup's deletion against real foreign keys and finds nothing left; it fails if the delete order is reversed, a table is dropped from the inventory, or support sessions are left. Not yet run on AWS S3 or Azure Blob.

Tests: `tests/unit/test_tenant_offboarding_export.py` (29), `test_offboarding_export.py` (25), `test_data_cleanup.py` (11), `test_tenant_data.py` (60). Mutation-checked: 12 protections removed one at a time, each caught.

## Implementation notes — the service split by sub-domain (audit BE-13, 2026-11-17)

`services/tenant_management/service.py` was 3,041 lines. The code moved, unchanged (every one of its 103 definitions compares equal before and after), into eight modules, none over 800 lines:

| Module | Holds |
|---|---|
| `tenants.py` | tenant creation and lifecycle (offboard, reactivate), onboarding leads, platform dashboard and activity |
| `suspensions.py` | structured suspension: suspend now or scheduled, cancel, lift (`activate_tenant`), the 15-minute `apply_due`, history (Phase 2b) |
| `tenant360.py` | the Tenant 360 summary and support-session history (Phase 2b) |
| `tenant_support.py` | internal notes and contacts on a tenant (Phase 2b) |
| `offboarding_export.py` | a leaving tenant's data export (BE-10) |
| `activation.py` | account activation; the audit record for access emails (SEC-07) |
| `users.py` | staff users |
| `customers.py` | customers, GDPR erasure and export, self-registration, invites |
| `tenant_config.py` | config keys, webhook, Paystack, notification templates, tenant report |
| `rates.py` | dollar-rate markup, CBM rates, charge types, container capacities |
| `platform.py` | platform settings, plans, quota overrides, notification gateways |

`service.py` is now the entry point: it re-exports every public function (and `repo`), so `handler.py`, `services/excel` and every caller still use `service.<name>`. Dependencies run one way: `tenants` → `activation`; `users` → `tenants`, `activation`; `customers` → `users`; `offboarding_export` → `tenants`.

Tests: no assertion changed; only patch targets moved. A collaborator held by one module is patched there (`patch("services.tenant_management.rates.get_effective_dollar_rate")`); one several modules use (`log_audit`, `get_identity_provider`, a public function a handler test stubs) goes through `tests/patching.py::patch_tenant_management`, which patches it in every module with one shared mock — what the old single `patch.object(service, ...)` did.


### Tenant logo (FD-29, 2026-11-21)

- **Storage:** `{tenant_id}/branding/logo/{random hex}-{safe name}` via `shared/uploads.py::TENANT_LOGO` (PNG, JPEG, WebP; 5 MB; 15-minute presign). SVG is refused: it can carry script, and the logo is shown to every user of the tenant and on its documents. `branding_config.logo_key` names the file; `services/tenant_management/branding_logo.py` owns it.
- **The key is the server's.** `PUT /v1/tenant/config {branding}` drops any `logo_key` or `logo_url` the client sends and keeps the stored key, so the settings form's save never loses the logo and a client can never point it at a file of its choosing (another tenant's, say). `PUT .../logo` accepts only a key directly under this tenant's logo prefix (no `/`, `\` or `..` after it).
- **Readers get a link, never the key:** `GET /v1/tenant/config` returns `branding_config.logo_url`, a presigned GET valid for 1 hour, in place of `logo_key`; a key outside the tenant's prefix is never signed. The read is open to every role that reads the config (staff print documents; customers see the bank panel), which is fine for a logo. The frontend re-reads the config once if a link has expired.
- **Lifecycle:** confirming an upload reads its stored size (`confirm_stored_upload`) and deletes an oversize file; replacing or removing a logo deletes the old file (a failed delete is logged and leaves an orphan, never a broken logo). Each change writes the config row and `tenant.branding_config`, and audits `logo_set` / `logo_removed` (no file name or PII).
- **Not yet consumers:** the server-rendered PDFs (`services/excel/export_*_pdf.py`) still draw the initials tile; the browser print views and the settings preview show the logo.

### Default transit duration & China origin warehouse identity (ENG-1, 2026-11-27)

- **Default transit duration (`default_transit_days`):** `GET /v1/tenant/config` always includes `default_transit_days` (integer, system-wide default `45` when unconfigured). `PUT /v1/tenant/config` accepts `default_transit_days: int` (`1..365`, validated by Pydantic `ge=1, le=365`), persisted in `tenant_config` under `config_key = 'default_transit_days'` as `{"days": int}` with an `UPDATE` audit record (`config_key: "default_transit_days"`). Updating this setting affects future container departures (`sealed → in_transit`) without altering already-shipped containers. Helper: `services/tenant_management/tenant_config.py::get_default_transit_days(tenant_id) -> int`.
- **Optional China origin warehouse branding fields:** `branding` in `PUT /v1/tenant/config` now also supports optional `chinese_display_name`, `china_warehouse_address`, and `china_warehouse_phone` for bilingual document headers (Packing Lists and Loading Receipts in ENG-2 / ENG-4).
- **Tests:** `tests/unit/test_transit_duration.py` (8 tests).

### Effective-dated business policies, Approvals inbox, Customer credit limits & Server-served permissions (Tenant Admin Phase 1, 2026-11-28)

- **Effective-dated policies (`GET /v1/tenant/policies`, `PUT /v1/tenant/policies`, `tenant_admin`):** Edits `storage_fee`, `refund_threshold_usd`, `credit_defaults`, `dispute_escalation`, and `reminder_days` with an `effective_date` (defaulting to tomorrow UTC; backdating refused with `422`). Every save writes an append-only row to `tenant_policy_history` (migration `079`) and an audit entry. `shared/tenant_policies.py::resolve_policy_for_date` resolves the policy in force on any given date so historical storage-fee accrual days are never repriced.
- **Three more policies follow the journey (journey audit Phase 3a, 2026-12-09, migration 112):**
  - **`claims`** `{window_days}` (default 7, 1–365): days after the customer's last collection in which they may file a damage claim (CU-13, JD-5 A; enforcement in `12_api_claims.md`).
  - **`release_note`** `{validity_days}` (default `null`, else 1–365): how long a release note stays valid. `null` follows `storage_fee.grace_period_days`, so a note no longer expires while storage is still free; with no grace period it falls back to 14 days (NS-04, `shared.tenant_policies.release_note_validity_days`).
  - **`reminder_days`** now holds only `storage_first_reminder` (1–365). The final reminder always goes on the last free day, the day before fees start (CU-18). A submitted or stored `storage_final_reminder` is ignored, and the old rule that the first day must be before the final one is gone. A first day on or after the last free day moves to halfway through the grace period (`services/scheduled/storage_reminders.reminder_schedule`).
  - `tenant_policy_history.policy_key`'s CHECK allows `claims` and `release_note`. Wire change: `GET /v1/tenant/policies` returns `policies.claims` and `policies.release_note`, and `policies.reminder_days` may still carry a stale `storage_final_reminder` from an earlier save.
- **`cbm_dispute`** `{paid_window_days}` (default 14, 1–365; journey audit Phase 3d, 2026-12-11, migration 114): days after the invoice date in which a **paid** invoice can still have its CBM disputed (JD-8 A). An unpaid invoice can be disputed at any time. Enforcement and the invoice fields are in `11_api_billing.md`. Wire change: `GET /v1/tenant/policies` returns `policies.cbm_dispute`; the Policies page has a "CBM disputes after payment" card.
- **Approvals inbox (`GET /v1/tenant/approvals`, `tenant_admin`):** Read model aggregating pending `credit_release_request` rows, `refund_request` rows exceeding staff authority, open `damage_claim` rows above the staff USD limit, and pending `announcement_request` rows. Supports `?type=` and `?counts_only=true` (used by the sidebar waiting-count badge).
- **Exposure counts each debt once (journey audit NS-03, 2026-12-08):** `current_exposure_ngn` = `unpaid_billing_ngn` + `active_carryover_ngn` from `shared/credit_exposure.py`. An invoice whose debt a carryover carries (`outstanding` or `applied`) is no longer also in `unpaid_billing_ngn`, so a released-on-credit invoice counted twice before. Same wire fields.
- **Customer credit limits (`PATCH /v1/customers/{id}/credit`, `tenant_admin`):** Sets or clears (`null`) per-customer `credit_limit_ngn` and `credit_terms_days` (falling back to the tenant's `credit_defaults` policy). `GET /v1/customers/{id}` enriches staff responses with `credit_summary` (effective limit, terms, exposure, available credit, `over_limit`). Audited with before/after states.
- **Server-served permissions (`GET /v1/tenant/permissions`, staff/admin):** Returns the canonical role-to-capability map from `shared/role_permissions.py` consumed by the Staff Detail page. `tests/unit/test_role_permissions_parity.py` enforces parity with every domain handler's role tuple in CI.

### Receivables, Customer statement, Admin dashboard & Customer notes (Tenant Admin Phase 2, 2026-11-28)

- **Admin dashboard (`GET /v1/tenant/dashboard`, `tenant_admin`):** Single aggregated call returning monthly billed/collected KPIs, outstanding & >30d overdue totals, approvals waiting counts, 12-week billed vs collected trend, and structured `attention` rules (`overdue_invoices`, `credit_due_passed`, `disputes_near_sla`, `stale_fx_rate`, `plan_limit_*`, `pending_staff_invites`, `open_claims`).
  - **A carried-over debt counts once (journey audit CU-03, 2026-12-08):** `outstanding_ngn`, `overdue_30d_ngn` and `overdue_30d_count` leave out an invoice whose debt an applied carryover moved to another invoice (`shared/credit_exposure.debt_moved_sql`); it is counted on the target. The tenant report's `open_balance_ngn` metric and top open debtors do the same. Same wire fields. Test: `tests/db/test_customer_billing_summary.py`.
- **Receivables ageing (`GET /v1/billing/receivables`, `GET /v1/billing/receivables/export`, `tenant_admin` & `nigeria_office_staff`):** Returns `0–30`, `31–60`, `61–90`, and `90+` day ageing buckets over open invoices plus the per-customer debtor table with credit due dates and formula-safe XLSX/CSV export.
- **Customer statement (`GET /v1/customers/{id}/statement`, `GET /v1/customers/{id}/statement/pdf`):** Chronological running-balance ledger across invoices, confirmed payments, applied credits, and settled refunds, plus a branded PDF export via `services/excel/export_statement_pdf.py`.
- **Internal customer notes (`GET/POST /v1/customers/{id}/notes`, `DELETE /v1/customers/{id}/notes/{note-id}`, migration `080`):** Staff/admin internal notes on Customer 360; deletion restricted to the note author or `tenant_admin`, audited.

### Team security, Reliable webhooks & Duplicate customer merge (Tenant Admin Phase 3, 2026-11-28)

- **Staff sign-in history & sign-out everywhere (`GET /v1/tenant/users/{id}/sessions`, `POST /v1/tenant/users/{id}/sign-out`, `tenant_admin`, migration `081`):** Tracks `last_sign_in_at` and `mfa_enrolled` on `tenant_user`. Admins can view session metadata/MFA compliance and revoke all active sessions via `global_sign_out` + identity-cache eviction (`USER_SIGNED_OUT` audit row).
- **Tenant security policy & step-up (`GET/PUT /v1/tenant/security`, `POST /v1/tenant/auth/step-up`, `tenant_admin`):** Configures `require_mfa_admins` (default `true` per D6), `require_mfa_staff` (default `false`), and `session_timeout_minutes` (`15..1440`, default `480`), persisted in `tenant_config['security_settings']` with before/after audit rows. Enforced at `shared/auth.py` when `TENANT_MFA_ENFORCEMENT=true`.
- **Truthful & reliable webhooks (`GET /v1/tenant/webhooks/deliveries`, `POST /v1/tenant/webhooks/deliveries/{id}/retry`, `tenant_admin`, migration `081`):** All 4 events (`container.status_updated`, `billing.payment_due`, `release_note.generated`, `packing_list.approved`) have active backend senders carrying IDs and statuses only (never customer PII; defensively stripped in `shared/webhook.py`). Every attempt is persisted in `webhook_delivery`, retried with exponential backoff (5m / 30m / 2h / 6h up to 5 attempts via `services/scheduled/webhook_retry.py`), alerts tenant admins after 3 consecutive failures, and auto-pauses after 10 consecutive failures.
- **Duplicate customer merge (`POST /v1/customers/merge`, `tenant_admin`):** Accepts `{ source_customer_id, target_customer_id, dry_run }`. `dry_run=true` previews moved record counts across all 15 customer-referencing tables and portal login impact; `dry_run=false` atomically reassigns all child records inside `tenant_transaction`, transfers or revokes duplicate customer-only logins (never touching staff/admin logins), backfills blank contact fields, archives the source record, and logs a `MERGE` audit entry.

### Deeper reports, Scheduled digests, Plan page & Full data export (Tenant Admin Phase 4, 2026-11-28)

- **Deeper reports (`GET /v1/tenant/reports/{kind}`, `tenant_admin`):** Supports `receivables`, `sla`, `team`, `claims_refunds`, and `storage_fees` with `?created_after=&created_before=`, comparing each metric against the equal-length immediately preceding period with deltas and percentage change.
- **Scheduled report digests (`GET/POST /v1/tenant/scheduled-reports`, `PATCH/DELETE /v1/tenant/scheduled-reports/{id}`, `tenant_admin`, migration `082`):** Persists weekly/monthly email digest schedules in `scheduled_report` (RLS-enabled), delivered by `services/scheduled/scheduled_reports.py`.
- **Plan & upgrade requests (`GET /v1/tenants/me/plan`, `POST /v1/tenants/me/plan/upgrade-request`, `tenant_admin`):** Returns current tier, pricing, monthly renewal date, effective limits & real-time usage, tier catalog, ShipX invoices, and upgrade request flow routing to the ShipX platform team (audited). **Since platform audit Phase 4a** the plans, price, renewal and invoices come from the plan catalogue, the tenant's subscription and the invoices the platform records (see "Plans, subscriptions, invoices and revenue" above).
- **Full tenant data export (`GET /v1/tenant/export`, `POST /v1/tenant/export`, `POST /v1/tenant/export/link`, `tenant_admin`, D7):** Reuses the offboarding archive format (`shared/tenant_export.py`) on demand with step-up re-authentication (`require_step_up`), once-per-24-hour rate limit, mandatory audit rows, and a 5-minute presigned download link.
- **Drop unused `tenant.custom_domain` (D8, migration `082`):** Removed the unimplemented `custom_domain` column and dead hostname lookup path.

## Implementation notes — Entra step-up refused a correct sign-in (2026-12-07)

Found live on dev: offboarding a tenant asked a platform admin to sign in again, the Microsoft sign-in succeeded, and `POST /v1/platform/auth/step-up` still answered 403 `STEP_UP_FAILED` "Check your password and code" — twice, each about half a second after the code exchange.

1. **Zero clock leeway (the probable cause; the verifier did not log why, so it is inferred: config, subject and freshness all check out).** `shared/auth_verify` verified tokens with PyJWT's default leeway of 0, so a token checked within a second of issue was refused as "not yet valid" (`iat`/`nbf`) whenever Entra's clock ran slightly ahead of ours. Ordinary requests never noticed: their token is seconds or minutes old. Verification now allows `CLOCK_SKEW_LEEWAY_SECONDS` (60) on `iat`, `nbf` and `exp`.
2. **No way to tell why.** The verifier logs failures at debug only. A failed Entra step-up now logs, at warning, which check failed (`oidc_rejection_reason`: the error class and message, never a claim value) or that the sign-in was for a different account.
3. **Wrong words.** An Entra admin types no password into ShipX, yet was told to check their password and code. The Entra path now says "Microsoft sign-in could not be confirmed. Try again." or "That was a different account. Sign in with the account you are using ShipX with."

## Implementation notes — impersonation and step-up failed on every deployed stack (2026-12-07, impersonation audit Phase 0)

Found live on dev: "Impersonate" on a tenant answered 500. The audit is the Claude Doc "ShipX Impersonation: Audit and Improvement Plan" (findings IM-01 … IM-19, owner decisions IMD-1 … IMD-7). Phase 0 fixed:

1. **No cloud environment had the signing secret (IM-01).** Neither Terraform root nor any workflow set `IMPERSONATION_SECRET` / `IMPERSONATION_SECRET_ARN`, so `_get_signing_secret()` raised `RuntimeError` on every start. Terraform now generates it (`random_password`, Azure Container App secret / AWS Lambda environment), with no manual step.
2. **Step-up signed with the same missing secret (IM-16).** `step_up._signing_key()` derived its key from the impersonation secret, so after #263 fixed the Microsoft sign-in check, minting the step-up token still failed: offboarding, suspension, admin invites, approvals and settings could not complete. Step-up now has `STEP_UP_SECRET`.
3. **The OAuth transaction cookie fell back to the public client id (IM-17).** `services/auth/handler._tx_signing_key` used `AUTH_TX_SECRET`, else `IMPERSONATION_SECRET`, else `ENTRA_CLIENT_ID`, else a constant; none of the first two was set, so the cookie carrying the PKCE verifier, state and nonce was signed with a value every login URL shows. It now uses `AUTH_TX_SECRET` only.
4. **A failed start left an "active" session with no audit row (IM-02).** The row was inserted before the token was signed. Start now signs first and writes session + audit in one `tenant_transaction`. Migration 103 closes the rows already left (`end_reason = 'start_failed'`).
5. **Verification hid every error at DEBUG (IM-03).** `shared/auth_verify.verify_impersonation` caught everything and returned None, so a missing secret or a database failure looked like a bad token (401, session dropped, nothing logged). Now only a token that does not verify is a quiet None; a missing secret or a failed session lookup is 503, logged at WARNING/ERROR. A token that is not HS256 never reads the secret, so a missing secret cannot turn an expired sign-in into a 503. The container app answers 503 (`error_response`) instead of an uncaught 500.
6. **Nothing tested the real path (IM-07, backend part).** `tests/db/test_support.py` now signs, verifies, reads, is refused a write and ends a session with nothing mocked, and checks that a start without a secret, or with a failing audit write, leaves no row. The Azure post-deploy smoke step requires `GET /health` → `signing_secrets: "configured"` and that a forged support-session token gets 401, not 503.

Wire change: `GET /health` (container app) gains `"signing_secrets": "configured" | "missing"`. The hand-written JWT fallback in `impersonation.py` was deleted (PyJWT is always installed; verification relies on `jwt.InvalidTokenError`). Rotating a secret (`terraform taint` / `-replace`) ends what it signed: open support sessions, step-up grants under five minutes old, sign-ins mid-redirect.

Not changed (later phases): the per-request access record, the browser flow, AWS (the JWT authorizers still refuse HS256, IM-12). Step-up to start, ending a disabled admin's sessions, masking and audit attribution landed in Phase 1 (next section).

## Implementation notes — what a support session may do, and who ends it (2026-12-07, impersonation audit Phase 1)

Owner decisions (2026-12-07): IMD-3 step-up to start; IMD-2 mask bank details and block exports, phone and email stay visible; IMD-1 sessions stay hidden from the tenant; IMD-7 a Postgres limiter for the guessing limits.

1. **Starting needed only a sign-in (IM-04).** The most sensitive platform action had less protection than changing a setting. `POST /v1/platform/tenants/{id}/impersonate` now calls `step_up.require_step_up`. No frontend change: the SPA already handles `STEP_UP_REQUIRED` on platform routes.
2. **A disabled admin's sessions kept working (IM-05).** Disabling cut the sign-in but not a support token, valid for up to 30 minutes. `platform_admins.update_admin` now ends them (`impersonation.end_all_sessions_by_admin`, matched by directory id or, for sessions from before migration 076, by token subject; best effort), and both liveness reads (`shared/impersonation_sessions.LIVE_CONDITION`, used by `is_live` and `get_active_session`) require the starter to be `active`, so a token stops even if ending failed.
3. **Support saw full bank details and could export anything (IM-06).** `services/refunds/repository._decrypt_refund_row` masks `account_number` (last four) and `account_name` in a session; `shared/auth.get_tenant_context` refuses exports and downloads in a session (`support_session.refuse_export`, 422 `IMPERSONATION_EXPORT_BLOCKED`). Pickup `id_number` is only decrypted in the create response, which a read-only session cannot reach.
4. **A session's audited action was written to the tenant's log as its Tenant Admin (IM-08).** `shared/audit.log_audit` now writes it to `platform_audit_log` as `SUPPORT_SESSION_ACTIVITY` (actor: the platform admin's subject; details: session, entity, action; states masked). The session is bound per request in the log context (`shared/logging_config.bind_support_session`, always set by `get_tenant_context`, cleared by `clear_log_context`), so every log line in a session also carries `support_session_id` (IM-09, logging part).
5. **Ending a tenant's sessions wrote no audit and evicted nothing (IM-10).** `end_all_sessions_for_tenant` ignored its `RETURNING` rows. It now writes one `IMPERSONATION_END` per session in the same transaction as the update, then evicts each from the liveness cache; the suspension and offboarding callers pass their actor.
6. **The start's response, a live token, was kept for replay (IM-14).** The idempotency store saved it in the database. `handler._storable` now skips paths ending `/impersonate`; a retried start opens a new session.
7. **Every rate limit was off on Azure (IM-18).** Azure runs without Redis, so the limiter failed open on every request. `RATE_LIMIT_BACKEND=postgres` (set by Terraform when `enable_redis = false`) counts the guessing policies in `rate_limit_window` (migration 104). See `shared/rate_limit.py` and ADR-015.

Wire changes: the start route needs `X-Step-Up-Token`; exports and downloads in a session answer 422; refund `account_number` / `account_name` are masked in a session; new platform audit action `SUPPORT_SESSION_ACTIVITY`. Tests: `tests/unit/test_impersonation_phase1.py`, `tests/db/test_support.py`.

## Implementation notes — what a support session opened, and the browser flow (2026-12-07, impersonation audit Phase 2)

1. **Nothing recorded what support viewed (IM-09).** Phase 1 put `support_session_id` on log lines; logs expire and are not per tenant. `shared/http_routing.invoke_handler` (shared by the Azure container app and `scripts/local_server.py`) now calls `support_session.record_access(event, response)` after every handler. It reads the session from the event's verified claims (`impersonated_by`, `session_id`), not the log context, which handlers clear in `finally`. One row per request in `support_session_access` (migration 105): method, the route with every non-word segment replaced by `{id}` and no query string (`route_template`), and the status. It never fails the request: a failed write counts `audit_write` and logs a warning. `GET /v1/platform/impersonation/{id}/access` lists them. Log lines also carry `impersonated_by` now. AWS Lambda has no shared dispatch, so AWS records nothing until IM-12 (Phase 3) makes support tokens pass its authorizer at all.
2. **The browser flow mislabelled, exited to the wrong page and orphaned sessions (IM-13).** The start's response now carries `tenant_name`, `target_user_name` (removed in Phase 3) and `started_by_name`; the banner shows "Viewing {tenant} as {user} (Tenant Admin)" ("as support (Tenant Admin view)" since Phase 3) and "Started by {name}", never the `impersonated_by` id. Only the session provider ends a session on expiry (the banner's own timer could sign the admin out). Exit lands on that tenant's Tenant 360 (`shell/SupportSessionExit.tsx`). A reload drops the in-memory token; the SPA keeps a `sessionStorage` marker of the open session and, on the next load, ends it with `DELETE …?reason=abandoned`, so the row records how it ended instead of staying live until it expires.
3. **The local server read support tokens without verifying them (IM-15).** *(Superseded by Phase 3: there is no support token; the local server passes `X-Support-Session` to the same `get_tenant_context` as the cloud.)* `scripts/local_server.py` now calls `shared/auth_verify.impersonation_authorizer_claims`, the same `verify_impersonation` the Azure container runs; a token that does not verify is 401, an unreachable session store 503. The hand-written JWT fallback went in Phase 0. The local exit also ends the server session now (it only swapped tokens).
4. **Support traffic counted as the tenant's (IM-19).** `shared/metering.record_usage` returns early in a session, and `shared/auth.get_tenant_context` skips the tenant traffic limit for an impersonated request. Limits keyed by anything other than the tenant (address, account, policy) are unchanged.
5. **The e2e never started a session (IM-07, browser part).** `frontend/e2e/flows/impersonation.spec.ts` now starts one from Tenant 360 through step-up against the local stack, sees the banner's names and a request carrying the support token, exits back to Tenant 360 and finds the session's pages in the Support tab.
6. **Ground-truth gap the new e2e found: a local support session could not read anything.** The SPA marks a support token with `X-Token-Type: impersonation`, which `scripts/local_server.py`'s CORS `allow_headers` did not list, so the browser's preflight refused every tenant request and the dashboard stayed empty. The header is now allowed. The Azure container app echoes the requested headers (`services/http_app/app.py`), so deployed stacks never saw it; API Gateway's list lacks it too, moot once Phase 3 hides support sessions on AWS (IMD-6). Since Phase 3 `X-Token-Type` is gone; the dev server allows `X-Support-Session` instead.
7. **Ground-truth gap the e2e found next: Exit landed on the platform home, not Tenant 360.** Ending a session turns the tenant page on screen into one the platform admin may not open, so `RoleGuard` redirected to the role home in the same render in which `shell/SupportSessionExit` navigated to Tenant 360; with StrictMode and lazy routes the guard's redirect landed last. Both providers now note the return path as the session ends (`auth/supportSessionExit.ts`, valid five seconds) and `RoleGuard` redirects there instead of the role home, so both navigations agree. Reproduced and covered by `shell/SupportSessionExit.test.tsx`.

Wire changes: start response gains `tenant_name`, `target_user_name`, `started_by_name`; `DELETE /v1/platform/impersonation/{id}` accepts `?reason=abandoned` (422 for any other value but `manual`) and answers 404 for a non-UUID id; new `GET /v1/platform/impersonation/{id}/access`. Tests: `tests/unit/test_impersonation_phase2.py`, `tests/db/test_support.py`, frontend `supportSession.test.tsx`, `ImpersonationBanner.test.tsx`, `SupportTab.test.tsx`, e2e `impersonation.spec.ts`.

## Implementation notes — one way into a session, owned by its admin (2026-12-08, impersonation audit Phase 3)

Owner decisions: IMD-4 (b) the admin's own token plus a session id, IMD-5 (b) a support identity, IMD-6 (a) Azure only. Closes IM-11 and IM-12.

1. **Two ways into a tenant, one of them a bearer secret (IM-11).** A support session was an HS256 token anyone holding it could use from anywhere until it expired, signed with a per-environment secret every runtime had to carry. There is no support token now. The SPA keeps the platform admin's own token, which keeps refreshing, and sends `X-Support-Session: {session_id}` on tenant requests (`frontend/src/api/client.ts`, never on `/v1/platform/`). `shared/auth.get_tenant_context` accepts the header only from a platform-admin caller past MFA and only for a session that caller started (`platform_user_id` match). A stolen session id is useless without that admin's sign-in. `IMPERSONATION_SECRET` is gone from `shared/signing_secrets.py`, both Terraform roots, `.env.example` and the smoke test; `shared/auth_verify.py` verifies OIDC only; the local server's token-verification block is gone.
2. **A session borrowed a real tenant user (IM-12, IMD-5).** The session took the identity of the tenant's first active Tenant Admin, so a tenant with none could not be helped and anything keyed by user id landed on a real person. It now reads as `support_session.SUPPORT_USER_ID`, no tenant user; `impersonation_session.target_user_id` is nullable (migration 106) and new sessions leave it NULL. `NO_TENANT_ADMIN` and `target_user_name` are gone. The banner reads "Viewing {tenant} as support (Tenant Admin view)".
3. **AWS could not record a session (IMD-6).** Lambda has no shared dispatch for `record_access`, so sessions are refused there (422 `SUPPORT_SESSIONS_UNAVAILABLE`) and the console hides "Impersonate" (`GET /v1/platform/me` → `support_sessions_available`).
4. **Sessions open at deploy (migration 106).** A session started under the old model has a token the backend no longer accepts; the migration ends every live one (`end_reason = 'session_model_changed'`) and writes one `IMPERSONATION_END` platform audit row each (`actor_id` NULL).
5. **What a 401 means in a session.** `SUPPORT_SESSION_ENDED` exits the session in the SPA and returns to the platform console; any other 401 refreshes the admin's token as usual, and the overlay stays.
6. **Secret retirement takes two releases on Azure.** The API container app runs in `revision_mode = "Multiple"`, so a secret an active revision still references cannot be removed in the same apply. This release drops the `IMPERSONATION_SECRET` env var and keeps the `impersonation-secret` container secret (and `random_password.impersonation_secret`); the follow-up removes both (00_MASTER_PLAN 7.324, done 2026-12-08 with a pre-apply step that deactivates idle revisions).

Wire changes: start response drops `token`, `target_user_id`, `target_user_name`; new request header `X-Support-Session`; new 401 `SUPPORT_SESSION_ENDED`; new 422 `SUPPORT_SESSIONS_UNAVAILABLE`, `NO_PLATFORM_DIRECTORY_ENTRY`; `GET /v1/platform/me` gains `support_sessions_available`. Tests: `tests/unit/test_auth.py`, `test_impersonation_phase0/1/2.py`, `test_platform_admin_phase3c.py`, `tests/db/test_support.py`, frontend `client.test.ts`, `SessionProvider.test.tsx`, `supportSession.test.tsx`, `PlatformTenantDetail.test.tsx`, e2e `impersonation.spec.ts`.

## A staff-created customer can claim their record (journey audit CU-06, CU-10, 2026-12-09)

### Ground-truth gaps found

- **CU-06:** `accept_customer_invite` checked `get_customer_by_email(tenant_id, req.email)` without leaving out the
  invited customer, and staff usually create the customer with that same email, so accepting returned 409 "An
  account with this email already exists. Try signing in instead" to someone with no login. The unit test mocked
  the lookup to return nothing.
- **CU-10:** self-registration had no path into an existing record. The same email got the "sign in" email (no
  login to sign in with); the same phone got a public 409. Only a staff invite connected a person to their record.

### What changed

- [x] `accept_customer_invite`: an email match on the invited `customer_id` is expected; only another customer's
  email, or one with a login anywhere (`find_user_across_tenants`), is a 409.
- [x] `get_customer_by_email` returns `user_id` too (NULL for a staff-created record with no login).
- [x] `self_register_customer`: a matching record with no login → `_invite_to_claim_record` (the existing
  `issue_customer_invite`, to the record's contacts, as the system), skipped while a recent invite is live; a phone
  matching a customer with a login → `registration_existing_account` to their email on file; same `202` in every case.
- [x] `shared/invites.has_recent_invite(tenant_id, customer_id, within)`.
- [x] **Tests:** `tests/db/test_customer_claim.py` (6; the real lookups against a seeded customer: own email
  accepted, another customer's refused, email and phone claims, no resend within the cooldown, a phone with a login),
  `tests/unit/test_customer_claim_signup.py` (identical status and body across five cases; who gets a claim link;
  throttling; failures stay out of the sign-up).


### Tier 2 Finance Roles & SoD Phase 1 (2026-12-12)

- **Role enum:** `accounting_staff` and `finance_manager` are now valid roles in `POST /v1/tenant/users`, `PATCH /v1/tenant/users/{id}`, and `PUT /v1/tenant/users/{id}/roles` (migration 115 widens `tenant_user.role` and `tenant_user_role.role` CHECK constraints). `tenant_admin` retains exclusive staff CRUD, pricing/FX/CBM/policy/Paystack/payout-bank writes, GDPR erasure/merge, and ShipX SaaS plan management.
- **Step-up re-authentication on money-routing config (G4):** `PUT /v1/tenant/payout-account` and `PUT /v1/tenant/config` when modifying `paystack_config` require `X-Step-Up-Token` (`403 STEP_UP_REQUIRED` when absent/expired).
- **Customer financial visibility (G7):** `GET /v1/customers/{id}/statement` and the `credit_summary` field on `GET /v1/customers/{id}` are restricted to Finance (`accounting_staff`, `finance_manager`) and `tenant_admin` (403 for `nigeria_office_staff` on statement; `credit_summary` omitted for non-Finance/Admin callers). Finance roles can read customers and create/delete their own customer notes (`POST/DELETE /v1/customers/{id}/notes`), but cannot mutate customer profiles, merge, or erase.
- **Charge types read (G10):** `GET /v1/tenant/charge-types` is readable by `accounting_staff` and `finance_manager` (writes remain `tenant_admin`-only).
- **Activity log scoping:** `GET /v1/tenant/activity` allows Finance roles but force-scopes results to financial entity types (`billing`, `payment_claim`, `payment_record`, `refund_request`, `misc_charge`, `carryover_ledger`, `charge_type`).
- **Reports scoping:** `GET /v1/tenant/reports` allows Finance roles for financial report kinds (`receivables`, `claims_refunds`, `storage_fees`) and rejects ops/HR kinds (`sla`, `team`) with 403. Scheduled report email delivery remains `tenant_admin`-only.
- **Approvals inbox (`GET /v1/tenant/approvals`):** Accessible to `finance_manager` and `tenant_admin`. Excludes `announcement` items for `finance_manager`, and tags over-limit credit release requests with `requires_tenant_admin: true` so FM cannot self-bypass the credit-limit ceiling (G11).
