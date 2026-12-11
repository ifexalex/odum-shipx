# Task 16 — Scheduled Jobs: Storage Fees, Dispute Escalation, Cleanup, Aggregation

## Objective

Implement all 7 scheduled Lambda functions triggered by EventBridge cron rules.

## Depends On

- Task 06 (shared layer), Task 11 (billing), Task 12 (claims)

## Job Registry

| Job | Schedule | Lambda |
|---|---|---|
| Storage Fee Accrual | Daily 00:00 UTC | `logistics-storage-fee-{env}` |
| Dispute Auto-Escalation | Every 6 hours | `logistics-dispute-escalation-{env}` |
| SLA Breach Check | Every 4 hours | `logistics-sla-check-{env}` |
| Storage Reminders | Daily 08:00 UTC | `logistics-storage-reminders-{env}` |
| Tenant Data Cleanup | Daily 02:00 UTC | `logistics-data-cleanup-{env}` |
| Usage Aggregation | Hourly | `logistics-usage-aggregation-{env}` |
| Release Note Expiry | Daily 00:00 UTC | `logistics-release-expiry-{env}` |
| Offboarding Export | Hourly (AWS `rate(1 hour)`; Azure `30 * * * *`) | `logistics-offboarding-export-{env}` (1024 MB, 900 s) |
| Platform Approvals | Every 15 minutes | `logistics-platform-approvals-{env}` (`services/scheduled/platform_approvals.py`) |
| Webhook Retry | Every 5 minutes | `logistics-webhook-retry-{env}` (`services/scheduled/webhook_retry.py`) |
| Scheduled Reports | Daily 07:00 UTC | `logistics-scheduled-reports-{env}` (`services/scheduled/scheduled_reports.py`) |

All jobs iterate over **all active tenants** and process each tenant's data within tenant scope.

**One list (platform audit Phase 3a, 2026-11-29).** `shared/job_catalog.py` names every job once, with its label, cadence in words and minutes between runs (for the Operations page's "late" state) and whether it may be re-run from the console. `services/scheduled/run.py` (the Azure entry point) accepts exactly these names, and `tests/unit/test_platform_admin_phase3a.py::TestJobCatalog` checks the AWS Lambda configs and EventBridge rules, the Azure job schedules and the deploy workflow against it. **Ground-truth gap found:** Webhook Retry and Scheduled Reports were listed here, but neither cloud had a Lambda, rule or schedule for them, so failed tenant webhooks were never retried and report digests never sent. Both now run on AWS and Azure.

## File: `services/scheduled/storage_fee.py`

### Storage Fee Accrual Logic (BR-SF-001, BR-SF-002, BR-SF-003)

```
For each tenant where storage_fee.enabled = TRUE:
  For each release_note with status = 'active':
    grace_period = tenant_config.storage_fee.grace_period_days (default 14)
    days_since_authorized = (NOW() - release_note.authorized_at).days
    if days_since_authorized > grace_period:
      unreleased_count = release_note.carton_count - SUM(pickup_records.cartons_released)
      if unreleased_count > 0:
        day_number = days_since_authorized - grace_period
        if no storage_fee_log for today + this release_note:
          daily_rate = tenant_config.storage_fee.daily_fee_per_carton_ngn
          fee = unreleased_count × daily_rate
          IN ONE TRANSACTION (shared.db.tenant_transaction):
            INSERT storage_fee_log            -- ON CONFLICT (billing_id, accrual_date) DO NOTHING
            UPDATE billing: total_ngn += fee, status recomputed   -- shared.billing_money.adjust_billing
          Publish StorageFeeAccrued event     -- after commit
          If the invoice had no storage_fee_log row before today:
            notify_customer("storage_fees_started")   -- after commit (journey audit CU-14)
```

**The first charge tells the customer (journey audit CU-14, 2026-12-10).** The first storage charge on an invoice used to arrive with no message: the customer saw a larger balance and nothing else. Now, after the transaction commits, the job checks whether the invoice had a `storage_fee_log` row before today (`_has_earlier_storage_charge`; a waived row counts, since the customer was told then). If not, it sends `storage_fees_started` through `shared/customer_notifications.notify_customer` with `reference_number`, `carton_count`, `amount_ngn` (the day's charge) and `balance_ngn` (the invoice's new balance from `adjust_billing`), plus a bell entry linked to the invoice (`15_api_notifications.md`). This depends on "first ever", not "day 1 after the grace period", so a missed run does not skip the notice. A notification failure never fails the accrual. The note query now also selects `reference_number`.

**Updated 2026-11-14.** The log row and the invoice update used to be two separate commits: if the second failed, the
unique `(billing_id, accrual_date)` key blocked every retry and the fee was logged but never charged. They now commit
together or not at all. The status is recomputed in the same statement, so a `paid` invoice that takes a fee becomes
`partially_paid` instead of staying `paid` while owing.

**Storage fees on an invoice = the un-waived rows of `storage_fee_log`.** The job writes only the log and the total; it
never creates `misc_charge` rows. `billing.storage_fees_ngn` in the API is therefore `SUM(storage_fee_log.amount_ngn)
WHERE waived_at IS NULL`. (It used to be summed from `misc_charge` rows of type `storage_fee`, which never exist, so it was
always 0: the storage banner never showed accrued fees and the waive action was never offered.)

**Waiving** (`POST /v1/billing/{id}/storage-fees/waive`): one transaction marks the un-waived rows `waived_at = NOW()`,
takes their sum off `total_ngn`, recomputes the status, and opens a `pending_review` refund request if the customer has
already paid more than the new total. Waived rows stay in the log as history. Fees that accrue after a waiver are charged
as normal (the waiver covers what has accrued so far). With nothing to waive the call returns `422 NO_STORAGE_FEES`.
Before 2026-11-14 the waive query deleted `misc_charge` rows by a `tenant_id` column that table does not have, so every
call returned 500.

## File: `services/scheduled/dispute_escalation.py`

```
For each tenant where dispute_escalation.enabled = TRUE:
  For each cbm_dispute with status = 'investigating':
    days_investigating = (NOW() - last status change to 'investigating').days
    if days_investigating >= tenant_config.dispute_escalation.auto_escalate_days:
      UPDATE cbm_dispute SET status = 'escalated_china', escalated_at = NOW()
      Publish DisputeEscalated event
      Notify China Office Staff + Tenant Admin
```

## File: `services/scheduled/sla_check.py`

```
For each cbm_dispute with status = 'submitted':
  if (NOW() - submitted_at) > 24 hours AND NOT acknowledged:
    Log SLA breach in audit_log (entity_type = 'sla_breach')
    Send reminder notification to Nigeria Office Staff
```

**Staff bell (2026-09-12):** both jobs' "Notify ..." steps above were email-only until now — each also writes a `staff_notification` row (`cbm_dispute_sla_breach`/`cbm_dispute_escalated`) so the same reminder shows up in the TopBar bell, not just an inbox. Full account in `15_api_notifications.md`.

## File: `services/scheduled/storage_reminders.py`

```
For each tenant where storage_fee.enabled = TRUE:
  grace = storage_fee.grace_period_days
  first, final = reminder_schedule(grace, reminder_days.storage_first_reminder)
  For each release_note with status = 'active' and unreleased cartons:
    days_since = (today - storage start of the note's chain).days
    if days_since == first:
      Send "goods ready for pickup, X days free storage remaining"
    if days_since == final (== grace, the last free day):
      Send "free storage ends today, fees begin tomorrow"
```

**Reminders follow the grace period (journey audit CU-18, 2026-12-09).** The final reminder day was a separate setting (`storage_final_reminder`, default 13). With the default 14-day grace it went a day early (fees accrue once more than `grace` days have passed, so from day 15), and with a 7-day grace its "fees begin tomorrow" arrived six days after fees began. Now `reminder_schedule(grace, first)`:
- final = `grace` (the last free day), or none when `grace` is 0;
- first = the configured day when it is before `grace`, otherwise `grace // 2`, or none when that is 0 (a one-day grace gets only the final reminder).

The Chinese final-reminder SMS said free storage ends tomorrow; it now says it ends today, like the English text and the email (`15_api_notifications.md`). Tests: `tests/unit/test_claim_window_policies.py::TestReminderSchedule`, which also checks against `storage_fee._accrue_for_note` that the final reminder's day carries no fee and the next day does.

## File: `services/scheduled/data_cleanup.py`

**Ground-truth gap closed (2026-11-17):** the object-storage purge read `TENANT_DATA_BUCKET`, which no deployment sets, so it logged "object-storage cleanup skipped" and a deleted tenant's files (claim evidence, documents, exports) stayed in storage. It now purges `{tenant_id}/` in the assets bucket; `TENANT_DATA_BUCKET` is only an override. Tests: `tests/unit/test_data_cleanup.py`.

```
For each tenant with status = 'offboarded' and offboarded_at older than 90 days:
  if no offboarding export requested at/after offboarded_at has completed:
      refuse: log a warning, count it as `refused`, try again tomorrow          (audit BE-10)
  purge object storage {tenant_id}/ (export archive included)               — a failure stops here; retried tomorrow
  one transaction:
      delete every table in shared/tenant_data.TENANT_TABLES, children first
      delete impersonation_session rows for the tenant (NOT NULL key to tenant)
      anonymise platform_audit_log rows about it (target_tenant_id, details → NULL) through
        anonymise_platform_audit_for_tenant(uuid) — migration 075; the app role may not UPDATE that table
      delete the tenant row
  delete Cognito users with this tenant_id (best effort)
  log in audit_log (platform scope)
Returns {deleted, errors, refused}.
```

**Ground-truth gap closed (2026-11-17, found during BE-10): the cleanup could not delete a real tenant.** Its hand-kept table list had 21 tables; the schema has 42 tables of tenant data. Any tenant with rows in a missing table that references a listed one without a cascade (`payment_claim` → `billing`, `warehouse`, `staff_notification`, `customer_invite`, `container_document`, `impersonation_session` → `tenant`, and more) failed on a foreign key, and since each table was its own commit, it failed half-deleted. It now uses the shared inventory (`shared/tenant_data.py`), deletes in one transaction, and purges storage first so a storage failure never leaves files behind a deleted tenant. `tests/unit/test_tenant_data.py` parses every migration and fails if a table is missing from the inventory or the order breaks a foreign key. **Not run against a real database.**

## File: `services/scheduled/offboarding_export.py` (audit BE-10, 2026-11-17)

Hourly. Claims queued exports one at a time (`shared/tenant_export.claim_next`: pending, failed with attempts left, or running for more than 60 minutes), stops claiming after 300 s so the current export can finish under the AWS (900 s) and Azure (600 s) timeouts, and for each: cancels it if the tenant is no longer offboarded; otherwise writes the archive described in `07_api_tenant_management.md` to `{tenant_id}/exports/offboarding/{export_id}.zip`, marks it completed with size, SHA-256 and row counts, and audits `TENANT_DATA_EXPORTED`. Returns `{completed, failed, cancelled}`. The archive is built in memory (hence 1024 MB on AWS); a tenant much larger than today's would need streaming to a temporary file.

## File: `services/scheduled/usage_aggregation.py`

Aggregate raw daily usage events (`period_end = period_start`) into daily summaries in `usage_record` inside a `tenant_transaction(tenant_id)`.

## File: `services/scheduled/release_expiry.py`

```
For each release_note with status = 'active' AND valid_until IS NOT NULL AND valid_until < CURRENT_DATE (UTC) AND unreleased cartons > 0:
  UPDATE release_note SET status = 'expired' WHERE status = 'active' RETURNING id
  Notify customer with template_id = 'release_note_expired'
```

### Which notes are billed, and from when (journey audit CU-02, 2026-12-08)

- **Expired note already re-issued:** it is no longer billed. "Re-issued" means a non-cancelled child note created, by UTC date, after the parent's `valid_until`. Its cartons are billed on the new note. Before this the job billed both the expired parent and the re-issued child, so the cartons were charged twice, and after collection the parent kept charging.
- **Split parent:** an `active` split parent is still billed for what it holds. A split shrinks the parent, so no carton is billed twice.
- **Grace:** it runs from the root of the note's chain (`storage_started_at`, a recursive CTE over `parent_release_note_id`). Neither a re-issue nor a split restarts the free days. `_storage_start` falls back to the note's own `created_at`.
- **Fees already charged:** `scripts/reconcile_money_phase0.py` lists the overcharge per fee day (`docs/runbook.md`).

## Full Business-Logic Audit Hardening (2026-11-23)

- `dispute_escalation.py`: queries `status IN ('investigating', 'under_review')`, atomically transitions to `'escalated_china'` with a status CAS guard, and joins `tenant_user_role` for multi-role staff notifications.
- `sla_check.py`: queries `status IN ('submitted', 'open') AND acknowledged_at IS NULL AND sla_breached_at IS NULL`, atomically stamps `sla_breached_at = NOW()` (migration 072), passes `actor_id=None` to `log_audit`, and joins `tenant_user_role`.
- `storage_fee.py`: includes `'active'` and `'expired'` release notes with uncollected cartons, excludes `'cancelled'`/`'waived'` invoices, aggregates split release notes per `billing_id` before inserting `storage_fee_log`, and uses UTC dates. (2026-12-08: an expired note that was re-issued is no longer included. See "Which notes are billed" above.)
- `storage_reminders.py`: excludes `'cancelled'`/`'waived'` invoices and uses UTC dates.

## Acceptance Criteria

- [x] All 7 jobs implemented with correct tenant iteration
- [x] Storage fee accrual creates storage_fee_log records and updates billing
- [x] Grace period respected (no fees before day 15)
- [x] Partial pickup reduces carton count for fee calculation
- [x] Dispute escalation respects tenant config (enabled/disabled)
- [x] SLA breach logged for unacknowledged disputes after 24h
- [x] Storage reminders sent on correct days
- [x] Data cleanup deletes all tenant data after 90 days
- [x] All jobs are idempotent (safe to re-run)

**Ground-truth gap closed (2026-11-28, platform audit PA-07):** migration 074 revoked `UPDATE` on `platform_audit_log` from `logistics_app`, but the cleanup still anonymised a deleted tenant's rows with a plain `UPDATE`. Since the app connects as `logistics_app`, the statement was refused, the transaction rolled back, and no offboarded tenant could be deleted after its 90 days. The cleanup now calls `anonymise_platform_audit_for_tenant(uuid)`, a `SECURITY DEFINER` function from migration 075 that only runs in the `PLATFORM` context. Tests: `tests/unit/test_data_cleanup.py`.

### `platform_approvals` — every 15 minutes (platform audit Phase 1, 2026-11-28)

### Every run is recorded (platform audit Phase 1c, 2026-11-28)

Each scheduled `lambda_handler` is wrapped with `shared.job_runs.tracked_job("<job>")`: a `job_run` row opens as `running` and closes as `succeeded` or `failed`, with the handler's counts (integers whose key names an error, failure or refusal count as failures; the rest as items) and, on failure, the exception's class name only. Recording is best effort and never changes what the job does. An event with `"trigger": "manual"` is recorded as a manual run (Phase 3 adds the console's re-run). `tests/unit/test_platform_admin_phase1c.py` fails if a job in `services/scheduled/run.JOBS` is not wrapped under its own name.

### Daily tenant metrics, in `usage_aggregation` (Phase 1c)

After the metrics, the same run scores every active or suspended tenant into `tenant_health` (`tenant_metrics.refresh_health`, platform audit Phase 2a): one query over the last 28 days of metrics, the limits for every tenant in two settings reads, then one upsert per tenant. The result gains `health_scored` and `health_errors`.

After consolidating usage records, the hourly job calls `tenant_metrics.refresh_recent()`: it upserts yesterday's and today's `tenant_metrics_daily` rows for every active or suspended tenant, reading each tenant in its own RLS scope, then deletes `job_run` rows older than 180 days. The result gains `metric_rows`, `metric_errors` and `job_runs_pruned`. Days before the table existed: `python3 scripts/backfill_tenant_metrics.py --days 90` (1–730; idempotent).

`services/scheduled/platform_approvals.py` calls `services.tenant_management.approvals.run_due()`: it runs each `scheduled` approval whose `execute_after` has passed (a sole admin's offboarding, 24 hours after the request, as the requester) and moves undecided `pending` requests past `expires_at` to `expired`. Returns `{executed, failed, expired}`; a failed action is recorded on its row and counted as `scheduled_job_step`. AWS: EventBridge `rate(15 minutes)` → Lambda `platform-approvals`; Azure: Container App Job `*/15 * * * *`. The 90-day cleanup also anonymises a deleted tenant's approvals now (payload, reason, secret and target cleared; open ones cancelled). Tests: `tests/unit/test_platform_admin_phase1.py::TestScheduledRun`.

**Scheduled suspensions (platform audit Phase 2b, 2026-11-29).** The same run then calls `services.tenant_management.suspensions.apply_due()`: up to 100 `tenant_suspension` rows with `status = 'scheduled'` and `effective_at <= now`, oldest first, each in its own transaction. A row is claimed with `UPDATE … WHERE status = 'scheduled' RETURNING`; if its tenant is still active it is suspended (status cache evicted, sessions ended, `TenantSuspended` published, `TENANT_SUSPENDED` audited with no actor, notices sent unless turned off); otherwise the row is cancelled with `end_reason = 'tenant_not_active'`. A failure is logged with the exception class only and retried next run. The result gains `suspensions_applied`, `suspensions_cancelled`, `suspensions_failed`; any failure counts as `scheduled_job_step`. A suspension therefore takes hold up to 15 minutes after its time. Tests: `tests/unit/test_platform_admin_phase2b.py::TestApplyDue`, `tests/db/test_tenant_support_tables.py`.

### Console re-runs, and delivery counts in `usage_aggregation` (platform audit Phase 3a, 2026-11-29)

- **A manual run.** Operations → Scheduled jobs can start an extra `data_cleanup` run (the only job with `rerunnable=True`) after a second admin approves. The request writes a `job_run` row with status `queued` and `requested_by` (`shared/job_runs.queue_manual_run`), then the `JobTrigger` port starts the job in its own runner with that row's id: on AWS an asynchronous invoke of the job's Lambda with `{"trigger": "manual", "run_id": ...}` (IAM: `lambda:InvokeFunction` on that function only); on Azure a start of its Container App Job with `JOB_RUN_ID` in the environment (a custom role allowing `jobs/read` and `jobs/start/action` on that job only), which `run.py` turns into the same event; locally a thread (`JOB_TRIGGER=inline`). `tracked_job` claims the queued row (`queued → running`) instead of opening a new one, so the run is recorded as `manual`. A run the trigger could not start is closed `failed` with the reason. A scheduled run never claims a queued row.
- **Delivery counts.** After the tenant metrics and health scores, the hourly job refreshes yesterday and today in `notification_delivery_daily` for every active or suspended tenant (`services/scheduled/delivery_metrics.py`): counts by channel, provider, status and redacted reason, read from `notification_log` in the tenant's own scope. The result adds `delivery_days` and `delivery_errors`.
- [x] Every job in `shared/job_catalog.py` is scheduled on AWS and Azure and deployed (checked by a unit test)
- [x] A queued manual run is claimed by its job (`tests/db/test_operations.py`)

### Maintenance notices and announcement emails, in `platform_approvals` (platform audit Phase 3b, 2026-11-29)

After approvals and suspensions, the 15-minute job runs `maintenance_windows.send_due_notices` (posts each window's advance notice as an announcement once, claiming `notice_sent_at`) and then `announcements.send_due_emails` (emails each live `send_email` announcement once to every targeted tenant admin, claiming `emailed_at`), so a notice posted in a run is emailed in the same run. A failing step is logged and counted and the others still run; the result adds `notices_sent`, `notices_failed`, `announcements_emailed`, `announcement_emails`, `announcement_email_failures`. Windows themselves start and end by their times (`shared/maintenance.py`), not by this job.

### Missing subscriptions, in `usage_aggregation` (platform audit Phase 4a, 2026-12-01)

After the delivery counts, the hourly job adds a subscription for every tenant that has none (`subscriptions.ensure_all`: on the tier's active plan version; cancelled for an offboarded tenant), so tenants made by scripts or outside the API are counted in revenue. The result adds `subscriptions_added`.

### `subscription_billing`: trials, automatic invoices and dunning (platform audit Phase 4b, 2026-12-01; migration 099, 2026-12-06)

`services/scheduled/subscription_billing.py`, hourly at :50 (AWS EventBridge `subscription-billing` → Lambda `subscription-billing`; Azure Container App Job `subscription_billing`; in `shared/job_catalog.py` and the deploy smoke list). Two steps, each idempotent (every stage is claimed with a guarded `UPDATE … RETURNING`, so a re-run or an overlapping run sends nothing twice), and each tenant or invoice handled on its own so one failure never blocks the rest:

1. **Trials** (`trials.run`): the reminder 7 days and 1 day before `trial_ends_at` to the tenant's admins and primary contact; then, once the end has passed, `expired` and a `trial_ended` suspension (skipped if the tenant is already suspended for something else). A suspension that fails puts the trial back to `trialing` so the next run retries.
2. **Dunning** (`dunning.run`): for each issued invoice past due, the latest reminder due (1, 7, 14 days), then at 21 days, and at least 7 days after the final reminder, a `non_payment_suspension` approval proposed by ShipX. Nothing is suspended without a person's approval.

1b. **Invoices** (`invoicing.run`, migration 099, runs between the two): the current period's naira invoice for each active subscription that has none; idempotent through a unique index; see `07_api_tenant_management.md` "Automatic subscription invoices". Adds `invoices_issued` to the result.
   Since migration 100 it first closes the previous calendar month's message usage (`usage_billing.close_month`, from the 2nd: credits first, then an overage charge), puts pending charges on the period invoice it issues, and gives subscriptions not billed monthly a separate usage invoice. It adds `overage_months_closed`, `overage_charged_messages` and `usage_invoices_issued` to the result.

Result: `{trial_reminders, trials_expired, trial_failures, invoices_issued, invoice_reminders, suspensions_proposed, dunning_failures}`; the two `*_failures` count as the run's failures on the Operations page.

- [x] Reminders go once each; a trial expires on its date and suspends; an overdue invoice reaches a proposal, and paying withdraws it (`tests/db/test_trials_dunning.py`)

### Lapsed limit overrides, in `platform_approvals` (platform audit Phase 4c, 2026-12-01)

After the announcement emails, the 15-minute job runs `limit_overrides.lapse_due`: every override still `active` past its `expires_at` becomes `lapsed` (`ended_at`, `end_reason = 'Expired'`), each audited `QUOTA_OVERRIDE_LAPSED` with no actor. It records the lapse only: limits stopped counting the override at `expires_at` (`shared/tier_limits`). The result adds `overrides_lapsed` (and `override_lapse_failures` when the step fails, which also counts as a scheduled-job failure).

- [x] An expired override stops counting before the sweep, and the sweep marks and audits it (`tests/db/test_overrides_flags.py`)

### Security event retention, in `data_cleanup` (platform audit Phase 5a, 2026-12-01)

After the tenant deletions, the daily job calls `purge_security_events(180)` (migration 093's `SECURITY DEFINER` function; the app role cannot delete security events itself). The result adds `security_events_purged`, or `security_event_purge_failures` (also a scheduled-job failure) when it fails.

**Each deletion is now recorded (Phase 5b, 2026-12-01).** After deleting a tenant the job writes `TENANT_DATA_DELETED` to the platform audit log (actor none, the tenant's id and offboarding time in its details); the Data requests view lists it. ~~It called `log_audit(tenant_id="PLATFORM", entity_type="tenant", action="DELETE")`~~: `audit_log.tenant_id` is a UUID foreign key to `tenant`, so that insert always failed silently and no deletion was ever recorded.

## `subscription_billing` closes billed-to-tenant DVA fees (journey audit Phase 1a, migration 108, 2026-12-08)

`invoicing.run` now also calls `usage_billing.close_dva_fees()` after the message-overage close. From the 2nd of a month it adds one `dva_fee` usage charge per tenant for the previous month's `billed_to_tenant` fee ledger rows (unquoted DVA transfers, owner decision JD-1). The period or usage invoice then takes it. The job result gains `dva_fee_months_closed`. Idempotent: `usage_charge` is unique per tenant, kind and month.
