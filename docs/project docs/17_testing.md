# Task 17 — Testing: Unit, Integration, Tenant Isolation & Load Tests

> **Prerequisite:** Read `00_CROSS_CUTTING_STANDARDS.md` in its entirety — tests verify compliance with all standards.

## Objective

Implement comprehensive test suites: unit tests for all services, integration tests for API flows, specialized tenant isolation tests (FR-TN-006), and load/performance tests.

## Depends On

- All service tasks (07–16)

## Test Structure

```
tests/
├── conftest.py                    # Shared fixtures (mock DB, tenant contexts, etc.)
├── unit/
│   ├── test_auth.py               # JWT parsing, role validation, suspension check
│   ├── test_responses.py          # Response formatting
│   ├── test_pagination.py         # Cursor encoding/decoding
│   ├── test_tenant_management.py  # Service layer unit tests (incl. self-register FK fix, customer invites)
│   ├── test_onboarding.py         # Shipping-company onboarding leads (public lead + platform queue + provision-links-lead)
│   ├── test_cognito_client.py     # Moto-backed: Cognito group sync, create_user_with_password (invite claim)
│   ├── test_phone.py              # shared/phone.py — E.164 normalisation, dial-code lookup, masking
│   ├── test_invites.py            # shared/invites.py — token mint/hash, expiry/consumed validity checks
│   ├── test_packing_list.py       # State machine, CBM calc, carton tag generation
│   ├── test_manifest.py
│   ├── test_tracking.py           # Stage transition validation
│   ├── test_billing.py            # Billing calculation, carryover, CBM dispute
│   ├── test_claims.py             # Claim lifecycle, approval thresholds
│   ├── test_payment_release.py    # Payment status, partial release, proportional billing
│   ├── test_refunds.py            # Refund workflow, debt check
│   ├── test_notifications.py      # Template rendering
│   └── test_scheduled_jobs.py     # Storage fee calculation, escalation logic
├── integration/
│   ├── test_packing_to_release.py # Full flow: packing list → manifest → tracking → billing → payment → release
│   ├── test_dispute_flow.py       # CBM dispute → resolution → billing adjustment
│   ├── test_claim_flow.py         # Damage claim → inspection → resolution → refund
│   └── test_tenant_lifecycle.py   # Create tenant → config → users → suspend → activate
├── tenant_isolation/
│   ├── test_db_isolation.py       # RLS blocks cross-tenant queries
│   ├── test_api_isolation.py      # API returns empty for wrong tenant
│   └── test_s3_isolation.py       # S3 prefix isolation
└── db/
    └── test_money_integrity.py    # Real Postgres, as logistics_app, parallel processes: invoice numbering, one invoice per customer+container, payment status under concurrency, atomic rollback, gateway dedupe
```

**`tests/db/` (added 2026-11-14).** The mocked unit tests cannot see a race or a half-committed write. These run the real
repository functions against a migrated database as the application role (RLS applies) and use separate processes for the
concurrent cases, because `shared.db` keeps one connection per process. Run with `make test-db`; they skip when no database
is reachable. Verified against the previous code: 12 customers invoiced at once produced **3 invoices and 9 silently
dropped** (`UniqueViolation`, swallowed); the same scenario now issues 12 contiguous numbers. `tests/integration/` is
mock-based and, as of the same date, also runs in CI.

`tests/db/` grew to 43 tests the same day: `test_atomic_writes.py` covers misc charges, carryovers, CBM-dispute re-pricing,
storage-fee accrual and waiver, refund approval, claim resolution, seized-item compensation and the unbilled queue — each
asserting (a) a failure part-way leaves nothing behind, (b) a second simultaneous request changes nothing, (c) the invoice
status is still honest. Fixtures live in `tests/db/conftest.py`, helpers in `tests/db/support.py`. **Mock-based suites get a
fake `shared.db` connection** (`tests/conftest.py::_fake_db_connection`) because services now open a real
`tenant_transaction`; real-database suites (`tests/db/`, `test_rls_enforcement`, `test_db_connection_healing`) opt out.
Writing these found three bugs mocks could not: waiving storage fees returned 500, seized-item compensation hit a CHECK
violation, and the invoice page never showed storage fees.

`tests/db/` is now 46 tests: `TestClaims` gained three for missing-item compensation (confirming an item lost opens one
`missing_item` refund that the database accepts and links it; a status other than `confirmed_lost` opens none; two simultaneous
confirmations open one). The same change added `TestItemUpdateValidation` (9 cases, `tests/unit/test_claims.py`) for the
handler's 422s, and, in the frontend, `GenerateBillingModal.test.tsx` (7), the compensation cases in `MissingItemList.test.tsx`
(5), three "Generate billing" cases in `BillingList.test.tsx`, and `canGenerateInvoices` / `groupUnbilledByContainer` in
`billingRules.test.ts`. **jsdom cannot see clipping:** a Combobox inside the modal rendered and passed its tests while its
dropdown was cut off by the modal body in the browser, found only by a screenshot, so a modal change needs one browser look.

## Key Test Fixtures (`conftest.py`)

```python
import pytest
from shared.tenant_context import TenantContext, UserRole

TENANT_A_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
TENANT_B_ID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

@pytest.fixture
def tenant_a_admin():
    return TenantContext(tenant_id=TENANT_A_ID, user_id="user-a-admin", role=UserRole.TENANT_ADMIN)

@pytest.fixture
def tenant_a_china_staff():
    return TenantContext(tenant_id=TENANT_A_ID, user_id="user-a-china", role=UserRole.CHINA_OFFICE_STAFF)

@pytest.fixture
def tenant_b_admin():
    return TenantContext(tenant_id=TENANT_B_ID, user_id="user-b-admin", role=UserRole.TENANT_ADMIN)

@pytest.fixture
def platform_admin():
    return TenantContext(tenant_id="PLATFORM", user_id="user-platform", role=UserRole.PLATFORM_ADMIN)

@pytest.fixture
def mock_db(monkeypatch):
    """Mock database calls for unit tests."""
    ...

@pytest.fixture
def api_gateway_event():
    """Factory for API Gateway HTTP API events."""
    def _make_event(method, path, body=None, claims=None, query_params=None):
        return {
            "requestContext": {
                "http": {"method": method, "path": path},
                "authorizer": {"claims": claims or {}},
            },
            "body": json.dumps(body) if body else None,
            "queryStringParameters": query_params or {},
            "pathParameters": {},
        }
    return _make_event
```

## Unit Test Coverage Requirements

### State Machine Tests (for each entity)
- Valid transitions succeed
- Invalid transitions raise `IllegalTransitionError` (409)
- Side effects triggered on each valid transition

### Billing Calculation Tests
- CBM summed from packing list items
- Carryover applied correctly
- Credits deducted correctly
- Dollar rate × CBM rate arithmetic
- Partial payment status transitions
- Overpayment detection

### Authorization Tests
- Each endpoint blocks unauthorized roles
- Customer sees only own data
- Self-approval prevention on packing lists

### Approval Threshold Tests
- Claims ≤ $50: nigeria_staff can approve
- Claims > $50: requires tenant_admin
- Correct approval_level recorded

## Tenant Isolation Tests (FR-TN-006)

### `test_db_isolation.py`
1. Create test data for Tenant A and Tenant B (using superuser)
2. Connect as `logistics_app` role
3. Set `app.current_tenant_id = TENANT_A_ID`
4. Query all tenant-scoped tables → verify ONLY Tenant A data returned
5. Attempt to INSERT with `tenant_id = TENANT_B_ID` → verify RLS blocks it
6. Attempt query WITHOUT setting `app.current_tenant_id` → verify RLS blocks it

### `test_api_isolation.py`
1. Create API events with Tenant A JWT claims
2. Call list endpoints → verify no Tenant B data
3. Call get endpoint with Tenant B entity ID → verify 404 (not 403, to prevent enumeration)

### `test_s3_isolation.py`
1. Generate presigned URL for Tenant A claim
2. Verify S3 key starts with `{TENANT_A_ID}/`
3. Attempt to generate URL for Tenant B prefix → verify rejection

## Acceptance Criteria

- [ ] ≥80% code coverage across all services — **NOT MET. Measured 61% on 2026-11-11** (`pytest tests/unit --cov=services --cov=shared`: 12,959 statements, 5,093 uncovered). This had never been measured: the Codecov upload has failed on every run since it was added, because this is a private repo and no `CODECOV_TOKEN` was configured, with `fail_ci_if_error: false` turning the failure green (see `18_cicd_pipeline.md` and master plan 7.171). So the target was never enforced *or* observed. Left unchecked deliberately — closing a 19-point gap is real work, not a tick.
- [x] Every state machine transition tested (valid + invalid)
- [x] Billing arithmetic tests with edge cases (zero CBM, zero rate, negative outstanding)
- [x] All 6 role types tested for authorization on each endpoint
- [x] Tenant isolation tests verify RLS blocks cross-tenant access
- [x] Integration tests cover end-to-end flows
- [x] All tests pass with `pytest tests/ -v`
- [x] Tests use mocks for AWS services (moto for Cognito, S3, SQS)
- [x] Standards compliance tests pass (see below)
- [x] Load test script exists (locust) for smoke/performance testing

---

## Additional Test Categories

### Standards Compliance Tests (`tests/unit/test_standards_compliance.py`)

Verify that all services comply with `00_CROSS_CUTTING_STANDARDS.md`:

```python
def test_all_responses_include_request_id_header():
    """Every response from every handler must include X-Request-Id."""

def test_all_responses_include_security_headers():
    """Every response must include X-Content-Type-Options, Strict-Transport-Security, Cache-Control."""

def test_post_endpoints_return_201():
    """POST create operations must return 201, not 200."""

def test_post_endpoints_include_location_header():
    """POST create operations must include Location header in response."""

def test_delete_endpoints_return_204():
    """DELETE operations must return 204 with empty body."""

def test_error_responses_are_rfc7807():
    """All error responses must follow RFC 7807 format with type, title, status, detail, instance."""

def test_not_found_returns_404_not_403():
    """Cross-tenant resource access returns 404 (not 403) to prevent enumeration."""

def test_idempotency_key_supported_on_post():
    """POST endpoints with Idempotency-Key header return cached response on replay."""
```

### Security Tests (`tests/unit/test_security.py`)

```python
def test_sql_injection_prevention():
    """Verify parameterized queries — no f-strings in SQL."""

def test_sort_field_allowlist():
    """Verify sort fields are validated against allowlist, not passed raw to SQL."""

def test_s3_keys_scoped_to_tenant():
    """Verify all S3 key generation includes tenant_id prefix."""

def test_no_secrets_in_logs():
    """Verify structured logging never includes passwords, tokens, or secrets."""
```

### Structured Logging Tests (`tests/unit/test_logging_config.py`)

Covers `shared/logging_config.py` (see 00_CROSS_CUTTING_STANDARDS §3):

```python
class TestStructuredFormatter:
    # core JSON schema, extra-field passthrough (duration_ms no longer dropped),
    # non-JSON value serialisation (Decimal), exception capture

class TestContextPropagation:
    # bound request_id/tenant_id/user_id appear on every record;
    # partial bind refines without clearing; explicit extra= wins over bound
    # context; clear_log_context() prevents cross-invocation leakage;
    # unbound fields serialise as null (not missing)
```

### Impersonation Read-Only Tests (`tests/unit/test_auth.py` — `TestReadOnlyImpersonation`)

Enforces the central read-only guard added to `get_tenant_context` (Task 1 — P0 security fix):

- `test_post_blocked_for_impersonation` — POST raises `BusinessRuleViolationError(rule_id="IMPERSONATION_READ_ONLY")`
- `test_patch_blocked_for_impersonation`, `test_delete_blocked_for_impersonation`, `test_put_blocked_for_impersonation` — same for all write verbs
- `test_get_allowed_for_impersonation`, `test_head_allowed_for_impersonation`, `test_options_allowed_for_impersonation` — read verbs pass through
- `test_normal_post_not_blocked` — non-impersonated POST is unaffected
- `test_regression_guard_lives_in_get_tenant_context` — `inspect.getsource` verifies `assert_not_read_only` is called inside `get_tenant_context` (fails if guard is moved to individual handlers)

### Scheduled Job Locale Tests (`tests/unit/test_scheduled_jobs.py` — `TestScheduledLocaleForwarding`)

Verifies locale is forwarded from the recipient DB row to `enqueue_notification` (Task 4):

- `storage_reminders` — `zh` customer → `locale='zh'` on both SMS and email calls; `en` customer → `'en'`; missing `locale` key defaults to `'en'`
- `release_expiry` — `zh` customer → `locale='zh'` propagated through `_notify_customer`
- `dispute_escalation` — `zh` admin → `locale='zh'` on `enqueue_notification`
- `sla_check` — `en` staff member → `locale='en'` forwarded
- Regression: `inspect.getsource` checks that `_get_customer_contact` and staff queries include `locale` column
- `test_enqueue_notification_includes_locale_in_sqs_payload` — verifies `locale` appears in the serialised SQS message body

### Container List SQL Construction Tests (`tests/unit/test_tracking.py` — `TestListContainersRepository`)

Regression coverage for `services/tracking/repository.py::list_containers`'s WHERE-clause construction — added while fixing a ground-truth bug where the container list's `q` free-text filter produced invalid SQL (`c.(c.container_number ILIKE ...)`, a 500 on every table/header search on `ContainerList`). Patches `repository.execute_with_tenant` and asserts on the query string/params actually built, rather than mocking at the service layer:

- `test_q_filter_produces_valid_where_clause` — asserts the double-`c.`-prefix bug pattern (`"c.(c."`) is absent and the free-text OR-clause is well-formed
- `test_status_filter_scoped_to_alias` — `status` filter now renders as `c.status = ANY(%(statuses)s)` (updated row 7.37 — see below)
- `test_created_after_and_before_filters_added` — new `created_after`/`created_before` date-range params (see `10_api_tracking.md`) render as `c.created_at >= / <=` with the right bind params

Frontend: `frontend/src/pages/china/ContainerList.test.tsx` gained 4 cases covering the same fix from the UI side — search debounce (no request per keystroke), header-search/table-search state sync via the new `TopBarContext` `onSearch` slot, the `DateRangeFilter` preset control, and the "Filters" panel's "Clear all filters" action. See `frontend/07_domain_modules.md` §5.1 for the full bug list.

### Table Sort + Multi-Status/ETA Filter Tests (row 7.37)

Added while wiring up the previously-dead `Table` sort UI (`sortable: true` columns with no `onSort` handler anywhere in the app) and reworking `ContainerList`'s Filters panel.

**Backend — `tests/unit/test_tracking.py`:**
- `TestListContainersRepository` — `test_status_filter_accepts_a_list_for_the_filters_panel_multi_select` (comma-separated statuses produce one parameterized `ANY(...)` clause), `test_eta_after_and_before_filters_added`, `test_sort_field_defaults_to_created_at`, `test_sort_field_container_number_ascending`, `test_sort_field_estimated_arrival_date`, `test_invalid_sort_field_rejected`
- `TestContainersHandlerQueryParams` (new) — handler-level: comma-separated `?status=` becomes a list filter, `?sort=&direction=` reach the repo call, `?eta_after=&eta_before=` reach the repo filters

**Backend — `tests/unit/test_billing.py`:**
- `TestListBilling` — `test_sort_field_and_direction_passed_through_to_repo`, `test_sort_field_defaults_to_created_at`
- `TestListBillingAllRepositorySort` (new) — `sort_field` is prefixed with the `b.` alias; verifies `ORDER BY b.billed_at ASC` / `ORDER BY b.invoice_number DESC` / default `ORDER BY b.created_at DESC`

**Backend — `tests/unit/test_claims.py`:**
- `TestListClaimsSort` (new, handler-level) — `?sort=&direction=` reach `repo.list_damage_claims`; defaults to `created_at`/`desc` when omitted
- `TestListDamageClaimsRepositorySort` (new) — `sort_field` prefixed with the `dc.` alias; `ORDER BY dc.reference ASC`, default `ORDER BY dc.created_at DESC`

**Backend — `tests/unit/test_pagination.py`:** unaffected (no hardcoded references to the removed `arrival_date`/`departure_date`/`total_amount_ngn` allowlist entries) — confirms those were genuinely dead.

### Multi-Role Staff Support Tests (migration 039, 2026-07-20)

Backend — `tests/unit/test_auth.py`:
- `TestParseRoles` (renamed from `TestParseRole`) — `_parse_roles` now returns a
  `frozenset[UserRole]`: multiple groups for the same tenant are all kept
  (`test_multiple_groups_for_same_tenant_all_kept`), other-tenant groups excluded,
  JSON-array-string format with 2 roles, `platform_admin` group wins over any tenant
  groups, duplicate groups deduplicated.
- `TestParsePrimaryRole` (new) — `_parse_primary_role` reads `custom:role` when valid
  and assigned; falls back to a deterministic (alphabetically-first) member of `roles`
  when the claim is absent, invalid, or names a role the user no longer holds.
- `TestAssertRole` extended — `roles` defaults to `{role}` when a `TenantContext` is
  constructed without it (regression guard: existing fixtures/call sites must not
  silently lose all permissions); union-check passes when *any* of the user's roles
  matches, even a non-primary one; a regression guard asserting `assert_role`'s
  signature is still `*allowed_roles` (proves none of the 113 existing
  `assert_role`/`require_roles` call sites needed to change).
- `TestGetTenantContext` extended — a multi-role claim set produces `ctx.roles` with
  every assigned role and `ctx.role` from `custom:role`.

Backend — `tests/unit/test_cognito_client.py` (new, moto-backed — a real mocked Cognito
user pool, not `MagicMock`, so these exercise the actual boto3 call shapes):
- `TestRemoveUserFromGroup`, `TestListGroupsForUser` — the two new wrapper methods.
- `TestSyncUserGroups` — the direct regression tests for the group-sync bug:
  add-only from no groups, add-only extending existing membership, **remove-only
  (the exact bug scenario — a role taken away must actually drop the group)**,
  add+remove diff in one call, no-op when already matching, never touches another
  tenant's or `platform_admin`'s groups, empty desired-roles removes everything for
  that tenant.

Frontend — `frontend/scripts/mobile-audit.mjs` (2026-11-17): a browser audit, not a unit test; needs the local stack. Every route at 375/360/320 px, fails on sideways scroll or protruding content. All 78 routes pass.

Frontend visual baseline — `frontend/e2e/visual/visual.spec.ts`, Playwright project `visual` (2026-11-19, FD-38): every route at 1366 px, 390 px and dark mode, as an allowed role, with real local-stack records. There are no committed reference images: `npm run visual:baseline` captures the current state, then `npm run visual:compare` fails each changed screen, with before, after and diff images in the report. Stability: a fixed clock (`page.clock.setFixedTime`), animations and caret off, and waiting until no API request is unanswered and nothing shows a loading state. It counts at the response, not `requestfinished`, because a 401 session refresh body is never read. A repeat run with no change finds no differences. CI job `visual` runs it base-then-head on style pull requests and reports the differences without failing the job.

`tests/unit/test_uploads.py::TestSizeLimit` (2026-11-17): 5 MB on every policy, exactly-the-limit accepted, one byte over refused, nonsense sizes refused, the size signed as `content_length`, the stored-size check, and payment claims and imports refusing an over-size stored file. Frontend `lib/uploadLimits.test.ts`, `uploads.test.ts`, `ContainerDetail.test.tsx`.

`tests/db/test_paginated_lists.py` (2026-11-17): the dispute and manifest counts match their filters, not the page.

Frontend — `shell/breadcrumbs.test.tsx` (FD-45/46, 2026-11-17): walks every route in `routeTable.ts` against the expected trail, so a new route needs an expectation; plus link, role, label and component checks.

Frontend type check: `npm run typecheck` (`tsc -b --noEmit`). `npx tsc --noEmit -p .` checks no files (the root `tsconfig.json` only references others). `pages/untestedPages.test.ts` treats a part in a page's folder (`nigeria/billingDetail/*.tsx`) as covered by the page's test (FE-07, 2026-11-17).

`tests/patching.py::patch_tenant_management(name, ...)` (audit BE-13, 2026-11-17): patches a collaborator in every module `services/tenant_management/service.py` was split into, with one shared mock. Use it where several modules use the name; otherwise patch the one module (`services.tenant_management.<module>.<name>`). Patching `service.<name>` no longer reaches the code.

Frontend — `pages/china/ChinaWorkQueue.test.tsx` (audit UX-10, 2026-11-17): each queue reads its list with the right filter, shows the total (or counted rows with "+"), its first rows and an empty message, links to its filtered list, opens a row, and survives one queue failing. `DisputeList.test.tsx` covers `?status=` from a link and an unknown value.

Backend — `tests/unit/test_invoice_rate_source.py` (audit BE-11, 2026-11-17): live and recent last-known rates are recorded without a notice; an old last-known rate notifies tenant admins (age limit from `FX_RATE_MAX_AGE_MINUTES`, nonsense values ignored); the hard-coded rate writes no invoice (`RATE_UNAVAILABLE`) and the container run tells staff; the source shows on the staff invoice and not the customer's. `tests/db/test_invoice_rate_source.py` runs the whole invoicing path against Postgres with the feed cut. Both mutation-checked.

Backend — `tests/unit/test_uploads.py` (audit BE-12, 2026-11-17): every policy refuses `application/octet-stream` and a policy cannot declare it; keys stay under a UUID tenant prefix with server-chosen segments; a refused type never reaches storage; each of the five upload endpoints refuses the unknown type before any repository call. Upload tests now patch `shared.uploads.get_storage_provider`. Frontend `ContainerDetail.test.tsx` (+3): an untyped file is refused in the dialog without a request, the real type is sent, a server refusal shows inside the dialog.

Backend — `tests/unit/test_tenant_management.py`:
- `TestAccessEmailsAreAudited` (audit SEC-07, 2026-11-17) — through the handler, resend-invite,
  reset-password and resend-activation each write one `audit_log` row (`INVITE_RESENT`,
  `PASSWORD_RESET_SENT`, `ACTIVATION_RESENT`) with actor, role and client IP and no email or
  name in the snapshot; a failed identity-provider call writes none.
- `TestCreateUser` extended — `create_user` now takes real `CreateTenantUserRequest`
  instances (not `MagicMock`) with `roles`/`primary_role`; asserts
  `cognito.sync_user_groups(...)` replaces the old `create_group_if_not_exists` +
  `add_user_to_group` pair; a multi-role invite seeds `tenant_user_role` for every
  role via `repository.set_user_roles`, not just the primary; `'customer'` as a
  *secondary* role still links the customer record.
- `TestUpdateUserRoles` (new) — `roles` update calls `set_user_roles` +
  `sync_user_groups` + `global_sign_out`; `primary_role` defaults to `roles[0]` when
  omitted and is honored when explicit; `full_name` + `roles` together reach Cognito
  in one `update_user_attributes` call; a plain `full_name`/`locale`-only update never
  touches Cognito groups (`sync_user_groups`/`global_sign_out` not called).
- `TestSetUserRoles` (new, repository-level) — `set_user_roles` issues exactly one
  `execute_transaction` call: 1 `DELETE` + N `INSERT` (one per role, primary flagged)
  + 1 `UPDATE ... tenant_user SET role` mirroring the primary, asserting the actual
  SQL/params; returns `None` when the target user doesn't exist;
  `get_user_roles` orders primary role first.

Live/migration verification (not unit-testable, run manually against the local stack —
see `LOCAL_TESTING.md` and `05a_database_schema_core.md`'s migration 039 note): backfill
produces exactly one `is_primary=TRUE` row per pre-existing `tenant_user`; the partial
unique index rejects a second primary; `GET /v1/tenant/users/{id}` returns both roles
for a real seeded multi-role user; a request gated to either role succeeds regardless
of which is active; `PATCH .../roles` removing a role actually removes the
corresponding Cognito group (`admin-list-groups-for-user` before/after) and a
subsequent request gated to the removed role 403s.

Frontend — see `frontend/07_domain_modules.md`'s 2026-07-20 notes for the full test
list (`StaffUserDetail.test.tsx`, `StaffUserList.test.tsx`, `RoleGuard.test.tsx`,
`jwt.test.ts`, `SessionProvider.test.tsx`, `LocalAuthProvider.test.tsx`,
`tokenStore.test.ts`).

**Frontend:**
- `ContainerList.test.tsx` (+6 cases) — Container/ETA header click toggles `sort`/`direction` asc↔desc; Filters panel has the granular status multi-select and "Arriving" ETA presets with no duplicate date-created control; selecting a status in the panel re-fetches and composes with a second selection; "Clear all filters" resets status/ETA but leaves the standalone date-created button untouched.
- `BillingList.test.tsx` (+2 cases), `ClaimList.test.tsx` (+2 cases) — header click sends the expected `sort`/`direction` pair; second click toggles direction.
- `ContainerDetail.test.tsx` (+1 case) — 'Ref #' header click reorders the packing-lists sub-table purely client-side (`packingListApi.listByContainer` called exactly once, never re-fetched for a sort).
- `frontend/src/hooks/useTableSort.ts` (new, no dedicated test file — exercised indirectly through the three page test suites above; the toggle/default-direction logic is simple enough that page-level coverage was judged sufficient over a redundant unit test).

### Manifest Import Tests (migration 040, `tests/unit/test_import_manifest.py`, 2026-08-23)

New parser (`services/excel/import_manifest.py`) and orchestration
(`services/excel/service.py::process_manifest_import`) for `POST /v1/manifests/import` — see
`19_excel_import_export.md` §"Manifest Import". One synthetic in-memory workbook
(`_build_combined_workbook`) covers both real column layouts observed in the same source file (bale-type
goods and carton/bag goods), header metadata scan, and an on-hold red-font row, exactly as required by the
plan rather than two separate single-layout fixtures.

- `TestHeaderMetadataScan` — PARTIAL NO / LOADING DATE / PORT / ARRIVAL DATE / DEPARTURE DATE label:value
  pairs above the tabular data are correctly scanned into container metadata.
- `TestBothColumnLayouts` — bale-type row (`BALE NO.`/`BALE TYPE`/`KG` columns, no `QTY`) defaults to
  `quantity=1` with `package_unit` from `BALE TYPE`; carton/bag row (`Qty Ctns/Pkg`/`Meas.`/`Port` columns)
  parses `"17CTNS"` → `quantity=17, package_unit='carton'` and `"3BAGS"` → `quantity=3, package_unit='bag'`.
  Both layouts appear in the *same* sheet, separated by a second header row — this caught a real bug during
  development: the parser originally resolved one static header row for the whole sheet, so the second
  layout's header row was mis-parsed as a data row (see `_match_header_row`/re-detection fix in
  `import_manifest.py`).
- `TestOnHoldDetection` — a row with red-colored font (`openpyxl` `Font(color="FFFF0000")`) is marked
  `on_hold=True`; an unmarked row in the same sheet is not.
- `TestQuantityUnitParsing` — direct unit tests of `_parse_quantity_unit` for `"17CTNS"`, `"3BAGS"`,
  `"1CTN"`, blank, and `None`.
- `TestProcessManifestImport` (repository mocked via `patch.object(service.repo, ...)`, same pattern as
  `test_manifest.py`):
  - `test_auto_creates_new_container_and_customers` — a manifest whose container and all four customers
    are new results in `containers_created=1`, `customers_created=4`, one packing list + one item per row.
  - `test_matches_existing_container_without_overwriting_fields` — when `find_container_by_number` returns
    an existing row, `create_container` and `create_packing_list` (for an already-existing packing list)
    are asserted **never called** — the auto-creation-only-at-creation-time guarantee.
  - `test_dedupe_skips_existing_delivery_note` — when `find_existing_item_by_delivery_note` always returns
    a match, every row is skipped: `items_created=0`, `items_skipped_duplicate=4`,
    `insert_manifest_items` never called.
  - `test_rejects_file_key_outside_tenant_prefix` — cross-tenant S3 key guard, same pattern as the existing
    importer.

Live verification (not unit-testable, run manually against the local stack post-migration — see
`19_excel_import_export.md` §"Manifest Import" and the ground-truth-gap note there): hand-built a real
`.xlsx` (`build_manifest_xlsx.py`, openpyxl) transcribing sample rows in both layouts under one
`PARTIAL NO: STL377` container, uploaded and imported via the real presigned-url → S3 → `POST
/v1/manifests/import` flow. Confirmed via `psql`: container created with correct `ship_date` /
`departure_date` / `estimated_arrival_date` / `destination`; 4 customers created and matched by phone;
packing lists in `draft` status with valid `reference` values; items with correct `quantity`,
`package_unit`, `delivery_note_number`, `bale_no`, `original_receipt_number`, `delivery_zone`, `on_hold`. Then:
hand-edited the container's `destination`/`notes` directly in the DB, re-uploaded and re-imported the exact
same file — confirmed the hand-edit survived (`create_container` not re-invoked) and item count stayed at
4 with `items_skipped_duplicate=4`, `items_created=0` in the response. Also re-ran the *existing*
`POST /v1/packing-lists/import` live end-to-end after the `packing_list.reference` fix (below) to confirm
zero regression.

**Ground-truth gap found and fixed during this task:** `services/excel/repository.py::create_packing_list`
(shared by both importers) never supplied `packing_list.reference`, which migration 031 made `NOT NULL`.
Every real (non-mocked) run of `POST /v1/packing-lists/import` would have raised a `NotNullViolation` —
masked because the unit suite mocks the repository layer entirely. Found live during this task's first
end-to-end manifest-import run. Fixed with a new `get_next_pl_reference()` helper (mirrors
`services/packing_list/repository.py`'s existing implementation) wired into both importers' `create_packing_list`
calls; see `19_excel_import_export.md`'s "Implementation notes / ground-truth gaps found" section.

### Load Tests (`tests/load/locustfile.py`)

```python
from locust import HttpUser, task, between

class LogisticsUser(HttpUser):
    wait_time = between(1, 3)

    def on_start(self):
        """Authenticate and get JWT token."""
        ...

    @task(5)
    def list_packing_lists(self):
        self.client.get("/v1/packing-lists", headers=self.auth_headers)

    @task(3)
    def get_tracking(self):
        self.client.get(f"/v1/shipments/{self.tracking_code}", headers=self.auth_headers)

    @task(1)
    def create_packing_list(self):
        self.client.post("/v1/packing-lists", json=self.sample_packing_list, headers=self.auth_headers)
```

**Performance targets (p95):**
- GET list endpoints: < 500ms
- GET single resource: < 200ms
- POST create: < 1000ms
- State transitions (PATCH): < 500ms


### Manifest import — real-export regression suite (`tests/unit/test_import_manifest.py`)

`TestRealExportShape` and `TestContainerMetadataDates` are pinned to the structural quirks of a
genuine `STL409` export supplied by the user. Every one of them corresponds to a defect the
synthetic fixtures missed: the first run of the real file parsed **0 of 87 rows**.

| Test | Defect it pins |
|---|---|
| `test_reads_every_sheet_not_just_the_active_one` | Parser read `wb.active` only; real exports split layouts across `Master-BALES` + `Master-CTN GOOD`, so one whole class of goods was dropped |
| `test_metadata_value_columns_right_of_label_and_misspelled_arrival` | Values sit several columns right of their label, and the source misspells `ARRIVEL DATE` |
| `test_two_row_header_does_not_clobber_the_column_map` | The unit sub-header row was accepted as a fresh header and replaced the real column map, failing every data row |
| `test_double_spaced_alias_and_bale_type_normalisation` | `DLVY  NO.` (double space) missed the alias table; `BIG BALE` needed to normalise to `bale` without losing the type |
| `test_compound_and_annotated_quantities` | `1PALLET(61items)` and `3bags2ctns1pallet` both failed a single-pair regex |
| `test_total_and_footer_rows_are_skipped_not_reported_as_errors` | `TOTAL:` / `CLOSE CONTAINER ITEM:` rows surfaced as bogus "customer name required" errors |
| `test_native_excel_date_cells_survive_to_a_parsed_date` | Excel date cells stringified to `2026-07-04 00:00:00`, matching no format — every container date imported NULL |

**Live cross-check against the source document's own totals.** The real export declares its own
`TOTAL:` figures, which gives an independent checksum no unit test can fake: after importing,
`SUM(cbm) = 72.55` and the carton/package quantity sum `= 419` match the sheet's declared
`CBM: 17.65 + 54.9` and `CTNS/PKGS: 419` exactly. Re-importing the identical file is idempotent
(`items_created: 0`, `items_skipped_duplicate: 81`).

### Customer account-creation invites + self-register FK fix (migration 042, 2026-09-01)

New: `tests/unit/test_phone.py`, `tests/unit/test_invites.py`; extended:
`tests/unit/test_tenant_management.py`, `tests/unit/test_cognito_client.py`,
`tests/unit/test_import_manifest.py`.

- `test_phone.py::TestNormalizePhone` — `08012345678` and `+2348012345678` normalise to the same
  E.164 value; punctuation/whitespace tolerant; blank/unparseable input returns `None`; default dial
  code is Nigeria's `234`. `TestDialCodeForCountry` / `TestMaskPhone` cover the lookup table fallback
  and the `+23480****678`-style masking used in `customer_invite.sent_to_masked`.
- `test_invites.py::TestMintAndHashToken` — `mint_token()` is non-deterministic and URL-safe;
  `hash_token()` is a plain SHA-256 hex digest that never contains the plaintext token.
  `TestIsInviteValid` — `None`, consumed, and expired invites are all invalid; a fresh unconsumed
  invite is valid; string vs. naive-vs-aware `expires_at` values (as Postgres/psycopg2 may hand back)
  don't crash the comparison.
- `test_tenant_management.py::TestSelfRegisterCustomer` — **the FK regression test the plan called
  for**: `test_creates_tenant_user_and_links_customer_user_id` asserts `repo.create_tenant_user` is
  called with the Cognito sub and `role='customer'`, and that `repo.create_customer`'s `user_id` is
  the *tenant_user row's id*, not the bare sub — pinning `customer.user_id` to a real `tenant_user`
  the way its `FOREIGN KEY REFERENCES tenant_user(id)` requires. Plus explicit-slug tenant resolution,
  unknown-slug 404, duplicate-email 409.
- `test_tenant_management.py::TestReactivateUser` — the undo for `deactivate_user`. Reactivation
  re-checks the tier seat limit, so `test_at_seat_limit_raises` is the one that earns its keep: it
  asserts the refusal happens *before* either `enable_user` or `set_user_status` is called, so a
  rejected reactivation cannot leave an enabled identity behind a still-deactivated row. Plus the
  happy path (Cognito `enable_user` on the user's email, `status = 'active'`), an already-active
  user raising `BusinessRuleViolationError`, and an unknown id raising `ResourceNotFoundError`.
  Frontend counterpart: `StaffUserDetail.test.tsx`'s "activation controls" block, which pins the
  per-status control and the 429-at-seat-limit banner.
- `test_tenant_management.py::TestIssueCustomerInvite` / `TestAcceptCustomerInvite` — issuing deletes
  prior unconsumed invites first (resend invalidates the old link); refuses a customer who already has
  `user_id` set; `accept_customer_invite` has the same FK-regression assertion as self-register (its
  own `create_tenant_user`/`update_customer` call), then marks the invite consumed; expired, consumed,
  and unknown tokens all 404 before any Cognito call is attempted.
- `test_cognito_client.py::TestCreateUserWithPassword` (moto-backed) — the invite-claim path's Cognito
  call sets a **permanent** password directly (`UserStatus == 'CONFIRMED'`, no temp-password email,
  no `NEW_PASSWORD_REQUIRED` challenge on first login) and raises `DuplicateResourceError` on a
  repeat email, exercising the real boto3 call shape rather than a `MagicMock`.
- `test_import_manifest.py::TestProcessManifestImport` extended — asserts `issue_customer_invite` is
  called once per **newly created** customer and never for a phone/name match against an existing one
  (`mock_issue_invite.assert_not_called()` on the match-only case); `get_tenant_destination_country`
  mocked across all three `process_manifest_import` cases now that phone normalisation resolves a
  dial code up front.

Live verification (not unit-testable — see `LOCAL_TESTING.md` and the plan's Verification section, run
against the running local stack): migration 042 pre-flight duplicate report and unique-index creation;
RLS blocks a cross-tenant invite read; re-imported STL409 and confirmed invites issued + visible in
`notification_log`; claimed a real invite end-to-end and logged in as that customer to see their
shipment's transit status; reuse/expiry/resend of the same token; self-signup via `/register/{slug}`
end to end confirming the FK bug is gone. Full log in `00_MASTER_PLAN.md` row 7.52.

## Backend debugging pass — tenant-isolation drift, SSRF, infrastructure contracts, lint/type gates (2026-09-23)

**Tenant-isolation tests had drifted from the code.** Four tests failed on a clean checkout:
`test_list_passes_jwt_tenant` (mock returned a 3-tuple; `service.list_packing_lists` has returned a 4-tuple
`(page, next_cursor, has_more, total)` since the count feature), and three `test_db_isolation.py` cases that
called through to a real DB (`KeyError: 'DATABASE_HOST'`) because later features added unmocked calls:
`get_cbm_rate_config` / `get_effective_dollar_rate` / `repo.get_cbm_by_package_type` in `handle_payment_due`
(module-level imports, so `patch.object(service.repo, …)` cannot intercept them — they must be patched at
`services.billing.service.<name>`), `resolve_container_id` / `get_container_status` / `get_next_claim_reference`
in `file_claim`, and `get_tenant_short` / `get_next_receipt_number` / `log_audit` in `confirm_payment`. Fixed by
mocking them; the tests still assert what they exist to assert — that `tenant_id` is the first argument to
every repo call.

**New: `tests/unit/test_url_safety.py`** (44 cases) — `validate_public_https_url` (accepts public hosts; rejects
http/file/ftp, embedded credentials, localhost/.internal/.local, RFC1918, link-local/metadata `169.254.169.254`,
CGNAT, `0.0.0.0`, `::1`, `fe80::`, `fd00::`, IPv4-mapped private, and the numeric forms `2130706433`, `0x7f.1`,
`127.1`), `resolve_public_ips` (a multi-record answer with one private record is refused; unresolvable is
refused), `open_public_https` (no connection is attempted for a private target; redirects aren't followed; the
connection goes to the validated IP with SNI on the hostname; falls back across validated IPs), webhook delivery
(`fire_tenant_webhook` never raises or connects for an unsafe or malformed URL), and the
`WebhookConfigRequest` save-time validator. Also verified once against real TLS (not in the suite — needs
network): pinned-IP delivery succeeds, a redirect to the metadata IP surfaces as 302 and is not followed, and a
hostname-mismatched certificate still fails verification.

**New: `tests/unit/test_infrastructure_contracts.py`** (26 cases, file parsing only) — every frontend API call has
an API Gateway route; every route targets a service key the lambda module actually exposes (catches the silent
`active_routes` drop); route keys are unique; every Lambda `handler` in Terraform resolves to a function that
exists in `services/`. Confirmed non-vacuous by running it against the pre-fix Terraform from git: it reported 22
unroutable frontend calls, the orphaned metering route, and all three `notification.handler.lambda_handler`
references.

**New: `tests/unit/test_sort_injection.py`** (51 cases) — a **CRITICAL SQL injection** in `?sort=` on
`GET /v1/billing|claims|containers`, found while auditing bandit's B608 findings: `build_paginated_query` validated
only `sort_field.split(".")[-1]` against the allowlist but interpolated the whole string into `ORDER BY`, so
`id,(select pg_sleep(5))::text,b.created_at` passed as `created_at` and ran (reproduced against Postgres: 2.2s vs
0.1s; the existing regression test used `"injected; DROP TABLE"`, which has no trailing `.created_at` and so never
exercised the bypass). Fixed at the choke point (`fullmatch` of `identifier[.identifier]` plus allowlisted column).
Tests: 17 hostile payloads (each ending in a real allowlisted column so the *old* validator accepted them — stacked
statement, subquery, `desc,id`, double dot, trailing newline/space/NUL, quoted identifier…) × with and without a
cursor; legitimate aliased/negated fields still work; a non-allowlisted column is still refused; a hostile
`sort_direction` cannot carry a payload; and, for billing (staff **and** customer), claims (staff **and** customer)
and containers, the real handler → service → repository → builder chain returns `422` with `execute_with_tenant`
wired to raise if any query is sent at all. Confirmed non-vacuous against the pre-fix `pagination.py` from git.

**New: `tests/unit/test_safe_filename.py`** (33 cases) — `safe_filename` (traversal, backslash paths, quote/`filename*=`
breakout, CRLF, bidi override, hidden/dot-only names, non-strings, length cap keeping the extension, and that Chinese
and `IMG (1).jpg` names are preserved), each of the four upload flows (the S3 key **and** the stored name are the
sanitised value, and an unusable name is a `422` before any S3 call), and both `Content-Disposition` builders for
legacy unsafe rows.

**Lint/type gates are now clean** (`make check`): `ruff` 89 → 0 (48 import-sort and 9 unused-import autofixes; SLA
constants hoisted out of `_fmt_dispute`; dead local removed; four over-long lines wrapped; test-only
`S105/S106/S107/N803/N814` added to `tests/**` per-file ignores in `pyproject.toml` — fixture strings and boto3-style
kwargs, not credentials), `mypy` 31 → 0. The mypy pass also removed real hazards: an unguarded `None`
dereference in the payment-verify race path (`current["status"]` when the billing row vanished), `Decimal | float`
from `sum()` in the Bybit averaging, and count-based release maths that mypy showed could see `None`.

## Notification delivery tests (added 2026-09-06)

`tests/unit/test_whatsapp_first.py` covers WhatsApp-first routing and the SMS
fallback. Four production defects survived the original suite because the fallback
tests stub `get_log_for_fallback` to *return* `customer_id` and `locale` — they
asserted the stub, not the code that was supposed to supply those values.

Added classes assert the **inputs** instead:

- `TestFallbackInputsArePersisted` — the enqueued SQS message carries `customer_id`,
  and `log_queued` persists `locale`.
- `TestSendResultsAreHonoured` — a `False` return from `send_sms` records `failed`
  and meters no usage (it previously logged `sent` and billed for a message that
  never left), and a WhatsApp failure's `error_detail` names Meta's own code rather
  than a generic "raised an exception".

Each was verified to fail when its fix is reverted. **A stub that supplies the value
under test cannot detect its absence** — when a test mocks the layer that produces
the data, add a companion test asserting the producer.

## Frontend e2e coverage sweep (2026-09-06)

`frontend/e2e/flows/smoke-navigation.spec.ts` drives directly off the real
`navConfig` export (not a hand-maintained route list, so it can't drift): for
every role, click every item its own nav renders and assert no error banner
and a `<main>` region is present. Cheap, broad net for "this route 500s or
renders blank" across the ~30 destinations no dedicated flow spec visits.

**Found live, not hypothetically:** running it surfaced a real connection-
poisoning bug in `shared/db.py` (see `02_shared_utilities.md`'s "connection
self-heal" entry) that was intermittently crashing arbitrary pages with
"Internal server error" — fixed there, verified by re-running this exact
sweep clean.

## Frontend e2e — real login/logout lifecycle (2026-09-13)

`frontend/e2e/flows/auth-logout.spec.ts` (new) drives a real Cognito-via-Moto
login/logout/reload cycle against the running local stack — claim a real
invite, log in with the resulting credentials, log out, and assert `/login`
(not a still-authenticated dev-shim page); reload and confirm it stays there;
navigate straight to a protected route and confirm the bounce-back; log back
in and confirm it still works. Added alongside the `LocalAuthProvider` fix in
`frontend/04_auth_and_session.md`'s "Explicit logout must not resurrect the
dev-shim session" entry — the existing `flows/auth.spec.ts` only exercises the
dev role-switcher, never a real Cognito login, so it could not have caught
this bug at all.

**Known flakiness, not a regression:** this file's 4 cases each mint a fresh
invite via `mint_test_invite.py` (shelled out per test, same helper
`customer-invite.spec.ts` already uses) — at the suite's default parallelism
that setup step intermittently times out under concurrent DB/Moto load. All 4
pass reliably run serially (`--workers=1`); this is a pre-existing property of
the shared invite-minting helper under concurrency, not something this spec
introduced.

Also added: `manifest-import.spec.ts` (real `.xlsx` upload through Moto's S3
endpoint), `customer-invite.spec.ts` (a real invite minted via
`scripts/mint_test_invite.py` — the API never returns a raw token — then
claimed end to end), `container-list.spec.ts` (search/filters/sort),
`bulk-packing-list-actions.spec.ts` (found the "Submit for approval"
unreachable-checkbox bug documented in `08_api_packing_list.md`).

`tests/unit/test_db_connection_healing.py` covers the self-heal directly:
a connection left `TRANSACTION_STATUS_INERROR` gets rolled back before use;
a healthy one is returned untouched (no unnecessary rollback); `None`
still creates a fresh connection. Uses `setup_method`/`teardown_method`
(not `setup_function`/`teardown_function`) to reset `shared.db._connection`
between tests — the module-level hooks silently don't apply inside a test
class, which the first version of this file discovered the hard way: a mock
connection leaked from one test into the next, and from there into an
unrelated file (`test_scheduled_jobs.py`) in the same pytest session.

## Deep interaction e2e specs (2026-09-06)

Beyond the smoke sweep, real multi-step interaction flows against the live
local stack — each one chained through a genuine business process rather
than testing one screen in isolation:

- `manifest-verify-and-advance.spec.ts` — verify a pending manifest, then
  advance its container `loading` → `sealed`. The exact chain from an
  earlier session bug report ("container must have a manifest"). Confirmed
  by reading the database afterward, not just the UI: the container is
  genuinely `sealed`, the manifest genuinely `verified`.
- `billing-payment-and-release.spec.ts` — record a payment, generate a
  release note (including the "release with outstanding balance" manager-
  override path), record its pickup. Found two real, previously-undetected
  bugs (see `13_api_payment_release.md` and `frontend/07_domain_modules.md`):
  a page-crashing null-safety bug in the tenant dashboard, and a completely
  broken non-delegate pickup path. Confirmed each fix by reading the
  database afterward — `release_note.status = 'picked_up'`, not just a
  green checkmark in the test runner.

Both specs mutate real seeded data (not isolated fixtures) and are written
to be idempotent on re-run — each step checks the record's current state
and skips cleanly if a previous run already advanced it, rather than
assuming a fixed starting point.

**Testing-gap pattern repeated here, worth naming explicitly:** every bug
these two specs found was invisible to the existing unit suite, because
unit tests mock the layer where the bug actually lived (a component's own
`.replace()` call, a cross-service SQL upsert, nine copies of the same
error-formatting function) rather than exercising it. Matches the exact
caveat already recorded in `13_api_payment_release.md`'s two earlier
ground-truth fixes for the pickup endpoint.

## cbm-rate-config.spec.ts (2026-09-20)

New e2e coverage for the CBM rate config page (currency + flat/per-package-
type modes — full account in `frontend/07_domain_modules.md`'s "CBM rate"
entry). Directly caught a real, otherwise-invisible bug: `get_cbm_rate`'s
`Decimal` values serialized as JSON *strings* (`shared/responses.py`'s
`success()` uses `json.dumps(..., default=str)`) while `update_cbm_rate`'s
response (already `float`-cast) returned JSON *numbers* for the same
field — the page crashed on load (`config.carton_rate.toFixed is not a
function`) since the frontend types these as `number`. Every Vitest test
for this page mocks `configApi.getCbmRate()` to return a plain JS number
literal directly, so it never exercises real JSON serialization at all —
this class of bug is structurally invisible to a mocked unit test and was
only caught by loading the real page against the real backend. Two cases:
loading in both modes without crashing, and a full `PUT` → reload → confirm
persisted round-trip (restores the tenant's rate to its original value
afterward so it doesn't drift shared config for other tests/manual use).

## Release-note migration-041 fields + split e2e coverage (2026-09-20)

`billing-payment-and-release.spec.ts` (above) predates all of the migration-041
release-note field completeness work (2026-09-13) and only exercises the
original carton-tag generate → pickup path — none of warehouse selection,
document/invoice numbers, count-based release, the officer pickers, print
view, PDF export, or split had any frontend e2e coverage until this pass.
Full account of what was found and fixed (a count-based-release UI gap, a
backend duplicate/over-release guard, a stale release-note-list query cache)
in `frontend/07_domain_modules.md`'s "Release flow audit" entry and
`13_api_payment_release.md`'s "Duplicate / over-release guard" section.

New specs, both following the same real-seeded-data + `test.skip()`
idempotency convention as `billing-payment-and-release.spec.ts` (a genuine
run only succeeds once per fixture; re-runs correctly skip rather than
fail):

- `release-note-migration-fields.spec.ts` — count-based generation with
  warehouse/document-number/invoice-numbers, detail-page field rendering,
  pickup with the warehouse/CSO/accounting-officer pickers, print view
  content, PDF export (a `download` event, not a `popup` — Chromium has no
  PDF viewer plugin in this project's browser config, so `window.open` to a
  PDF URL is treated as a file download; confirmed via trace inspection
  before writing the assertion).
- `release-note-split.spec.ts` — generate a two-tag release note, split one
  tag into a child note, confirm the child shows up as a second row on the
  list.

**A real, repeatable race found writing these:** navigating to
`/release-notes` and immediately checking `page.locator(...).count()` for a
row can return 0 even though the row exists, because the list's data fetch
starts on mount (a tick after the nav click resolves) while a one-shot
`.count()` doesn't wait — it can catch the `Table` component's loading
skeleton (5 blank `<tr>`s) instead. `page.waitForLoadState('networkidle')`
does not reliably fix this (it can resolve in the brief window before the
fetch even starts). Fixed everywhere this list is checked right after a nav,
across all three release-note spec files, with an auto-retrying
`expect(locator).toHaveCount(1, { timeout: 10_000 })` instead.

## App-wide responsive pass — Table.tsx card view + responsive_smoke.spec.ts (2026-09-20)

Full account of the pass this coverage belongs to (why it was needed, what
was found, what changed) is in `frontend/07_domain_modules.md`'s "App-wide
responsive pass" entry and `frontend/03_component_library.md`'s matching
addendum.

**`Table.test.tsx`** (7 → 15 cases): new `describe('mobile card view (width
<= 860px)')` block covers card rendering when the wrapper's measured width is
≤860px (stubbed via `HTMLElement.prototype.getBoundingClientRect`, since
jsdom always reports an all-zero rect and never evaluates `@container`
queries at all) — column 0 as card header, a trailing empty-title column as
the action row, every other column as a label:value pair, the
`hideInCard` escape hatch, `selected`/`suspended` row-state styling
carrying through to the card, and the loading-skeleton/empty-state card
variants. Plus one top-level case confirming the table markup still renders
unchanged at a wide measured width (regression guard for the other 29 pages'
existing `getByText()` row assertions, which would become ambiguous if both
markups ever rendered at once). `frontend/src/test/setup.ts` gained a
`ResizeObserver` polyfill (absent before this pass) since `Table.tsx`'s
`useIsNarrow` hook needs one to measure its wrapper at all.

**`CustomerTopNav.test.tsx`** (+4 cases, new `describe('mobile drawer
(inside a CustShell)')` block): hamburger opens the drawer and shows the nav
links a second time (once in the always-rendered horizontal bar, once in the
drawer), clicking a drawer link closes the drawer and still navigates and
marks the link active, clicking the overlay closes it, Escape closes it.
Plus one new case confirming no hamburger renders when there's no
`ShellDrawer` context (i.e. `CustomerTopNav` rendered standalone, outside a
`CustShell`).

**`e2e/flows/responsive_smoke.spec.ts`** (new, permanent — this started as a
throwaway debugging script during the pass and was kept, since it's the only
signal that actually caught the two overflow bugs below): all 5 cases run at
a fixed 375×800 viewport against the real local stack, with a shared
`assertNoHorizontalOverflow()` helper that scans every DOM element for
`scrollWidth` exceeding `document.documentElement.clientWidth` and logs the
worst 10 offenders before asserting none exist.

- `BillingList` renders the `Table` card view (zero `<table>` elements) with
  no overflow.
- `BillingDetail`'s hero action-button row (up to 4 buttons) has no overflow.
- `PackingListList`'s bulk-selection toolbar, triggered via a real row
  checkbox click (not just loaded — the toolbar only renders once something
  is selected), has no overflow.
- Customer `Account` page has no overflow across all three tabs (Profile /
  Notifications / Privacy).
- The customer-portal hamburger opens the drawer, a drawer link navigates to
  a different page, and the hamburger is present again there (confirms the
  drawer isn't just visually present but actually wired to `ShellDrawer`
  end-to-end).

**Two real overflow bugs live-verified and fixed this way**, neither
catchable by jsdom-based unit tests (jsdom has no layout engine and never
evaluates `@container`/`@media` at all): `BillingList`'s stats row was a
fixed `repeat(4, 1fr)` grid that stayed wider than the phone viewport even
after the `Table` card view landed; `TopBar`'s injected page-action buttons
(e.g. BillingList's Export/Generate-billing) didn't fit at 860px even with
search/role-switcher/user-text already hidden, because `.topbar` had a fixed
`height: 64px` with no way for a second action to wrap onto its own row.

**Test-writing gotchas found using existing e2e support helpers at a mobile
viewport** (worth flagging since `roleSwitch.ts`'s helpers predate any
mobile-viewport test): `goToViaNav()` clicks the staff `Sidebar`'s nav
buttons directly, which are hidden behind the mobile hamburger drawer at
≤860px — it only works at the default desktop viewport. Mobile-viewport
specs navigate via `page.goto(path)` instead. The customer-drawer's nav
items (`CustNavLink`) and the `Check` selection primitive both render as
`role="checkbox"`/plain `<button>`, not native `<input type="checkbox">` /
`<a>` — `getByRole('checkbox')` / `getByRole('button', { name: ... })` are
the correct queries, not a CSS-attribute selector or `getByRole('link')`.

## claims-and-refunds.spec.ts (2026-09-06)

Chains the full real business process — customer files a damage claim,
staff inspects and resolves it as a refund, the resulting refund request
goes through accounts review, and is either approved (tenant_admin, for the
over-threshold case) or rejected. No claims or refunds existed in seed data
at all before this spec created the first ones.

**Found three real bugs, none from code review — from actually running the
chain:**
1. Filing a claim by container *number* (what a customer actually sees, per
   the form's own placeholder) crashed every time — the backend only ever
   accepted a raw UUID.
2. The staff-approval refund threshold was completely dead code —
   `nigeria_office_staff` could resolve a refund of any size with no
   escalation, confirmed by resolving a ₦500,000 refund with zero rejection.
3. Every claim-triggered refund's page title rendered blank —
   `refund_type` was never set at the point of creation.

Full account of all three in `12_api_claims.md`'s "Ground-truth gaps found"
and `14_api_refunds.md`'s matching entry.

**Same pattern as the billing/release-note chain before it:** every one of
these was invisible to the existing unit suite, which mocks the exact layer
where each bug lived (a repository function's own SQL, a request field the
tests always populated by hand even though the real frontend never sends
it, a switch statement's missing default). The fix in each case was
confirmed by reading the real database afterward — a genuinely resolved
`damage_claim`, a `refund_request` with the right `refund_type` and status
— not by the test runner going green alone.

## Follow-up sweep after the claims/refunds chain (2026-09-06)

Prompted by finding three real bugs in one chained flow, swept the codebase
for the same *shapes* of bug elsewhere rather than only moving on to the
next untested page:

- **Other label-rendering switch statements with no default** (the exact
  shape of the `refundTypeLabel` bug): found 10 more across `nigeria/`,
  `customer/` pages and `releaseNotesRules.ts`. All are backed by `status`
  columns that are `NOT NULL DEFAULT '...'` at the DB level — confirmed via
  `information_schema.columns` — so none carry the same live risk
  `refund_type` did (nullable, no default, no code-level fallback).
  Left as-is; noted here so a future column-nullability change to one of
  these doesn't quietly reopen the same failure mode.
- **Other customer-facing free-text fields with number-or-UUID ambiguity**
  (the shape of the claims `container_id` bug): none found — that was the
  only one.
- **Other places checking a request field the real frontend never
  sends**: led directly to `customer-refund-request.spec.ts`'s finding
  below — a second, worse instance of the same *class* of bug (a frontend
  comment asserting server behavior that was never implemented).

`customer-refund-request.spec.ts` — RefundRequest.tsx's self-service
"Request a Refund" flow, reachable from every customer's billing page, had
**never worked for any customer**: the endpoint's role check excluded
`CUSTOMER` outright (a 403 on every attempt), and behind that,
`customer_id` was read directly from a request field the frontend
deliberately sends empty (per its own code comment, on the assumption the
server would derive it from the session — it never did). Full account in
`14_api_refunds.md`. Confirmed fixed by reading the resulting
`refund_request` row in the database — correctly attributed to the
submitting customer, not empty or mismatched.

## MyShipments.test.tsx (2026-09-06)

Found live while testing the customer-invite login flow end to end (not by
this spec — by hand, logged in as a real customer with 3 simultaneously
active shipments): `MyShipments` only ever rendered `activeShipments[0]`
as a single "Active shipment" feature card, silently dropping every other
shipment still in transit from the page entirely — they weren't even
listed in a table, since "Past shipments" only covers
`fully_released`/`cancelled`. Fixed by rendering the same card once per
active shipment in a stack instead of indexing into the array; see
`frontend/07_domain_modules.md`'s matching entry. `MyShipments.test.tsx`
(new) regression-guards both the plural case (3 active shipments → all 3
cards render, `Active shipments (3)` heading) and the singular case (1
active shipment → singular `Active shipment` heading, not the pluralized
form with a count of one).

## Claims could be filed before a shipment arrived (2026-09-06)

Reported directly by the user, not found by a test. Neither
`services/claims/service.py::file_claim` nor `MyClaimsNew.tsx`'s free-text
container field checked whether the container had actually arrived — a
customer could file (and staff would then investigate) a damage claim
against cargo still `loading` or at sea. Full account in
`12_api_claims.md` and `frontend/07_domain_modules.md`.

Backend: `tests/unit/test_claims.py::TestClaimStateMachine` gained
`test_cannot_file_claim_before_container_arrives` (parametrized over
`loading`/`sealed`/`in_transit` — all raise `BusinessRuleViolationError`,
`create_damage_claim` never called) and
`test_can_file_claim_once_container_has_arrived` (parametrized over
`arrived`/`customs_clearance`/`cleared`/`at_warehouse`/`fully_released` —
all still succeed, proving the fix doesn't over-block). The two
pre-existing tests that call `file_claim()` were updated to mock the new
`repository.get_container_status()` call (an unmocked real DB call would
otherwise `KeyError` on `DATABASE_HOST` under pytest — caught immediately
by running the suite, not discovered later).

Frontend: `MyClaimsNew.test.tsx` (new) covers the redesigned step 1 —
zero eligible shipments shows the explanatory banner with no combobox and
no submit button; a mix of statuses lists only the arrived ones in the
dropdown; submitting sends the selected shipment's real container number,
not a free-text value.

Verified live end-to-end against the local stack, not just the test
runner: `curl POST /v1/claims` for a `loading` container returned `422
CONTAINER_NOT_ARRIVED`; the same call against an `at_warehouse` container
returned `201`. Both test claims were deleted from the database afterward.

## Billing money-clarity + manual-payment-claim flow (2026-09-06)

Two related pieces of user feedback in the same session: "misc fees" doesn't
say what it's for (plus a broader ask to check the same surface for other
unclear-money issues), and a request to add a customer confirmation step
with mandatory evidence for manual bank transfers. Full account in
`frontend/07_domain_modules.md`, `07_api_tenant_management.md`,
`13_api_payment_release.md`, and `19_excel_import_export.md`.

**Backend, `tests/unit/test_payment_release.py`** — new `TestSubmitPaymentClaim`,
`TestListPaymentClaims`, `TestConfirmPaymentClaim`, `TestRejectPaymentClaim`
classes: ownership guard (a customer can't submit/list against another
customer's billing, mirroring the exact shape of `12_api_claims.md`'s
container-ownership fix), the fully-paid/waived billing guard, the
one-pending-claim-per-billing conflict returning a clean 422 (not a raw
`IntegrityError` 500 — found live during manual testing, see below), and
`confirm_payment_claim()` proven to go through the *real* `confirm_payment()`
function rather than mutating billing directly.

**Backend, `tests/unit/test_excel.py`** — `test_invoice_names_each_fee_instead_of_a_bare_total`
asserts the exported invoice's itemized fee string names each charge by
description, and that the full breakdown columns (`total_cbm`,
`cbm_rate_usd`, `subtotal_ngn`, `amount_paid_ngn`, …) are present — not the
old 7-column bare-total export.

**Backend, `tests/unit/test_tenant_management.py`** — `test_customer_can_read_config`
(renamed from `test_customer_cannot_read_config` — a deliberate policy
change, not a regression: `GET /v1/tenant/config` now allows `CUSTOMER`)
and ~~`test_update_tenant_config_saves_bank_transfer_config`~~ (removed 2026-12-06 with the retired bank transfer;
`tests/unit/test_dva_required.py` covers what replaced it: payments open only by DVA or card, no claim submission, no
disconnect, bank details never saved or returned, the BYO key refused after leaving Enterprise, and staff recording a direct transfer on any plan and any invoice still owing).

**Found live, not just in unit tests:** the first version of
`create_payment_claim()`'s INSERT had no `ON CONFLICT` clause at all,
relying on the partial unique index (`idx_payment_claim_one_pending_per_billing`)
to reject a second pending claim — which it did, but as a raw
`IntegrityError` surfacing to the caller as a bare `500`, not the intended
`422 PAYMENT_CLAIM_ALREADY_PENDING`. Caught by manually exercising the
duplicate-submission path against the real local stack (not by a unit test,
since the mocked repository layer never touches a real constraint) — fixed
with `ON CONFLICT (billing_id) WHERE status = 'pending' DO NOTHING RETURNING *`,
then verified the corrected 422 live.

**Frontend, `src/pages/customer/MyBillingDetail.test.tsx` and manual
verification** — the existing test file continues to pass with the new
`configApi.getConfig()`/`paymentClaimApi.listForBilling()` calls (both
`.catch()`-guarded, so an unmocked call in tests degrades to an empty/null
state rather than hanging or throwing). The full flow — real bank details
from tenant config, mandatory evidence upload gating the submit button, and
the resulting "pending review" status banner — was verified through an
actual browser session against the local stack rather than only asserted in
jsdom: logged in as a seeded customer, opened bank transfer details,
uploaded a file, submitted, and confirmed the pending-claim banner rendered
with the correct amount, date, and filename.

## Payment-claim staff review + double-payment prevention (2026-09-07)

Same-day follow-up after the user started using the payment-claim feature
and asked how staff actually confirm one, then separately caught a real
double-payment risk while reviewing the answer. Full account in
`13_api_payment_release.md` and `frontend/07_domain_modules.md`.

**Backend, `tests/unit/test_payment_release.py`** — new
`TestGetPaymentClaimEvidenceUrl`: staff can view any claim's evidence,
a customer can view their own, a customer cannot view another
customer's (mirrors the exact ownership-guard shape used throughout this
feature), unknown claim 404s.

**Frontend, `src/pages/nigeria/BillingDetailPaymentClaims.test.tsx`** (new)
— the staff-side review UI: a pending claim renders with Confirm/Reject;
confirming calls `paymentClaimApi.confirm` and the billing view reflects
the new paid status; rejecting is disabled until a reason is typed, then
calls `paymentClaimApi.reject` with it; clicking the evidence filename
opens the presigned URL via `window.open`; a billing with no claims at all
renders no "Payment claims" section (positive-and-negative coverage, not
just the happy path).

**Frontend, `src/pages/customer/MyBillingDetailPaymentClaim.test.tsx`**
(new) — regression-guards the double-payment fix directly: a pending claim
hides both "Pay online" and "Show bank details" and shows the awaiting-
confirmation banner; a rejected claim (nothing pending) shows the rejection
reason *and* restores normal payment options; no claims at all renders
normally. **This test caught a real bug before it shipped**: the first
version rendered the rejection-reason banner twice (once new at the top
level, once from the pre-existing `PaymentClaimPanel`, which auto-expands
whenever the customer has any claim history) — `findByText` failed with
"found multiple elements," not a false pass. Fixed by removing the
now-redundant inner banner and its dead `pending`/`mostRecent` computation
from `PaymentClaimPanel`, which only ever renders once the parent has
already confirmed there's nothing pending.

Verified live against the real API (not just mocks): `GET
/v1/payments/{billing_id}/claims` as staff correctly returned the user's
own real pending claims (submitted through the UI while testing this
feature themselves), confirming the whole chain — real evidence in S3,
real claim rows, real staff-role visibility — works end to end outside the
test suite too.

## Tenant-admin Activity Log + audit-log coverage gaps (2026-09-07)

User feedback: "we need to ensure that we have log trail for everything,
since it has to do with people's goods and money, so that the tenant admin
can see every activity going on." Full account in
`07_api_tenant_management.md`, `02_shared_utilities.md`, and
`frontend/07_domain_modules.md`.

**Backend, `test_tenant_management.py`** — `TestTenantActivityFeed` gained
`test_entity_type_filter_passed_through` and
`test_activity_rows_include_before_after_state`; new
`test_deactivate_writes_audit_entry` on `TestChargeTypes`.

**Backend, `test_claims.py`** — new `TestMissingSeizedItemAuditLogging` (5
cases): `log_missing_item`/`update_missing_item`/`log_seized_item` each
write the right `entity_type`/`action`, and the `refund_request` a
compensation/recovery triggers gets its own separate audit entry with the
right `entity_id`.

**Backend, `test_billing.py`** — new `TestRejectDisputeAuditLogging`,
confirming `reject_dispute` now logs like every other dispute transition.

**Backend, `test_import_manifest.py`** — updated to pass the new required
`ctx` parameter `process_manifest_import` needs for its audit-log call
(a real signature change caught immediately by running the suite, not
discovered later).

**Frontend, `ActivityLog.test.tsx`** (new) — renders real activity rows;
expanding "Details" shows the actual before/after JSON, not just that
something changed; changing the record-type filter re-fetches with
`entityType`; a row with no before/after state renders no Details button.

**Found live while building this, not by code review:** `shared.audit.
log_audit()` never raises on failure — by design, so audit logging can
never break a primary operation — but that also means a broken call
site fails completely silently, logged only as a WARNING nobody was
watching. Two call sites (`payment_release/service.py::
process_webhook_payment`, and a newly-written one in `billing/service.py::
handle_payment_due`) passed a non-UUID placeholder string
(`"gateway"`, `"system"`) into `actor_id`, a `UUID` column — every
webhook-confirmed payment had **silently never been audit-logged** since
that code existed. Reproduced directly against the real local DB
(`invalid input syntax for type uuid: "gateway"`), then confirmed the fix
(`actor_id=None`) writes a real row — this bug could not have been caught
by a unit test alone, since the mocked repository layer never touches a
real UUID column constraint.

Verified live against the real local stack, not just unit tests: `GET
/v1/tenant/activity?entity_type=payment_claim` returned the full real
history built up over this session's testing (real customer submissions,
a real staff confirmation) with correct `before_state`/`after_state`; the
new page rendered it correctly through an actual browser session, filter
dropdown and expandable diff both working.

## Activity Log — real filtering, search, sort, categorization (2026-09-07)

Same-day follow-up: the first Activity Log version's single "Record type"
dropdown "lacks fully functional filtering, sorting and search... we need
it to be properly categorized for easy filtering." Full account in
`07_api_tenant_management.md` and `frontend/07_domain_modules.md`.

**Backend, `test_tenant_management.py`** — `TestTenantActivityFeed` gained
handler-level passthrough tests for the category/multi-entity_type filter,
action filter, search query, date range, and sort direction (default and
override). New `TestListTenantActivityFiltersRepository` asserts the actual
SQL each filter produces against the real query string (`= ANY(...)` for
multiple entity types, the exact ILIKE clause for search, both date-range
bounds, `ORDER BY created_at ASC/DESC` for sort) and — the one that matters
most for an audit trail — that combining filters produces `AND`, never a
silent `OR` that would widen the result set past what the admin selected.

**Frontend, `ActivityLog.test.tsx`** — rewritten around the real filter set:
choosing a category sends every entity_type in it; picking a specific
record type within a category narrows further; switching category clears
a record-type selection that no longer belongs to it (and re-fetches with
the new category's types); the action filter, the debounced search box,
and the sort toggle each independently trigger a correctly-parameterized
re-fetch; "Clear filters" resets category/record-type/action/search/date
range together, verified by the resulting `configApi.activity()` call
having no leftover filter values, not just by the visible option resetting.

Verified live against the real local stack, not just mocks: Category →
"Money" returned exactly the 7 money-related entity types and narrowed the
Record-type dropdown to match; searching an actor's name isolated their
entries; switching to "Oldest first" changed the first visible row from
the newest real record to the oldest one.

## Activity Log UX + information-boundary fixes (2026-09-07)

Third same-day round of direct feedback: filter-bar alignment, "Details"
opening in the wrong place, impersonation records leaking into a tenant's
own view, and a systemic audit-log write failure found while fixing the
Action filter. Full account in `07_api_tenant_management.md`,
`02_shared_utilities.md`, and `frontend/07_domain_modules.md`.

**Backend, `test_impersonation_audit.py`** (new) — `start_impersonation`/
`end_impersonation` call `repository.insert_platform_audit`, never
`shared.audit.log_audit`; a regression guard asserts the module doesn't
even import `log_audit` anymore.

**Backend, `test_tenant_management.py`** — new
`TestTenantActivityExcludesPlatformOnlyRecords`: `impersonation_session`
is excluded from `list_tenant_activity()`'s results with no filters
applied, and — the case that actually matters — still excluded even when
a caller explicitly asks for it via `?entity_type=impersonation_session`.

**Frontend, `ActivityLog.test.tsx`** — new cases: a custom From/To range
sends `createdAfter`/`createdBefore`; setting a custom date clears and
overrides the day-preset selector; "Impersonation" appears in neither the
Category nor Record-type dropdown options.

**Found live while wiring up the Action filter, not by code review — the
largest single finding of the day:** a grep across every `log_audit()`
call site for action values outside `{CREATE, UPDATE, DELETE,
STATUS_CHANGE}` (`audit_log.action`'s CHECK constraint) turned up **20**
call sites across seven services silently failing on every call since
they were written — `EXPORT`, `CANCEL`, `RETRY`, `BULK_APPROVE`, and
sixteen others. Reproduced live (`invalid input syntax` was the wrong
mental model here — this is `new row ... violates check constraint`, a
different failure shape from the earlier `actor_id` bug but the identical
silent-failure *pattern*), then fixed with migration 045 (drop the
constraint, widen to VARCHAR(100), matching `platform_audit_log`'s
already-unconstrained design) and confirmed the exact same repro call now
writes a real row. No mocked unit test could have caught this — the bug
lived entirely in a real Postgres constraint the mocked repository layer
never touches, which is exactly why it had been invisible for as long as
the code existed.

Verified live end-to-end: the filter bar renders with every control's
bottom edge level (screenshot-confirmed); clicking "Details" opens a
centered modal regardless of which row was clicked; a custom "From"/"To"
range correctly narrowed the visible rows to the selected window; the
Category and Record-type dropdowns no longer list impersonation as an
option.

## Server-side stat endpoints — billing/claims/container/customer aggregates (2026-10-01)

Production-readiness pass (task 7.82) moved stat cards off capped client samples onto SQL aggregate endpoints. Backend unit coverage added alongside each endpoint:

- `tests/unit/test_billing.py` — `TestTenantReport` and `get_billing_stats` cases (outstanding/paid-this-month/overdue + per-status counts; the report's overview/claims/pipeline/top-customers/container-billing shape).
- `tests/unit/test_claims.py` — `TestClaimStats` (open/under-inspection/resolved-30d + per-status counts, service delegation scoped by `tenant_id`).
- `tests/unit/test_tracking.py` — `TestContainerStats` (per-status counts + `cleared_30d`, service delegation).
- `tests/unit/test_tenant_management.py` — `TestCustomerStats`: service delegation passes `tenant_id`; repository maps its **two** `execute_with_tenant` calls (customer aggregate row + `packing_list` count) into one dict and scopes both queries to the tenant; empty-tenant returns all-zero.

All four delegation tests follow `test_tracking.py::TestContainerStats`'s `patch.object(service.repo, …)` pattern. `GET /v1/customers/stats` was also verified live against direct SQL (70 total / 372 shipments on the Acme dev tenant). 1145 backend + 799 frontend unit tests pass.

## Dashboard consistency follow-up — formatNgnCompact + Table cardBreakpoint (2026-10-01)

- `frontend/src/lib/format.test.ts` (new): `formatNgnCompact` — millions/thousands collapse, full small amounts, zero/null/undefined/non-finite → `₦0`, sign preserved for negatives.
- `frontend/src/design/components/Table.test.tsx` (+2): a custom `cardBreakpoint` keeps the table tabular above the threshold (776px vs a 600px override) and collapses it to cards below (375px). Drives a stubbed `getBoundingClientRect` width, same harness as the existing card-view cases.

806 frontend unit tests pass.

## Filter-bar consistency — Customers / Users / Activity Log (2026-10-01)

- `ActivityLog.test.tsx`: Category is now a chip set (not a `<select>`), so the four category-interaction cases click `getByRole('button', { name: /^Money/ })` etc. instead of `selectOptions(getByLabelText('Category'), …)`; the Clear-filters case now asserts the reset via the Record-type select showing "All types" + the `entityTypes: undefined` query call; the impersonation-not-offered case checks no category chip names impersonation. Record type / Action / Sort keep their `<label htmlFor>` associations; search + date inputs keep their accessible names via `aria-label`.
- `StaffUserList.test.tsx` / `AdminCustomerList.test.tsx`: unaffected — the search box is still found by placeholder, role/status chips by text.

## Light / dark theme (2026-10-01)

- `frontend/src/design/colorScheme.test.tsx` (5 cases): default = system resolving to the OS preference; cycle System → Light → Dark → System writing `data-theme`; explicit preference persists to localStorage; a stored preference is read on mount; works standalone without a provider.
- `frontend/src/design/components/ThemeToggle.test.tsx` (1 case): clicking cycles the theme and updates the button's accessible label + `data-theme`.
- `frontend/src/test/setup.ts`: added a default `window.matchMedia` mock (jsdom lacks it) so the color-scheme provider can resolve 'system'; a test overrides it to simulate a dark OS.

812 frontend unit tests pass.

## Container capacity presets + Combobox (2026-10-01)

- `frontend/src/design/components/Combobox.test.tsx` (5): opens, filters by label and by meta text, empty state, disabled no-op, keyboard select. The option handler is on the `<li role="option">` (not an inner button) so a click on the row selects — a regression caught in review.
- `frontend/src/pages/tenant-admin/ContainerCapacities.test.tsx` (4): default+custom listing with source badges, Remove only on custom, create delegates with coerced numbers, submit blocked when recommended > capacity.
- `tests/unit/test_tenant_management.py::TestContainerCapacities` (8): defaults+custom merge sorted desc, create coercion/validation (missing name, non-positive capacity, recommended > capacity), delete-default rejected (422), delete-custom delegates, delete-missing 404.
- `tests/unit/test_tracking.py::TestCreateContainer` (+2): capacity snapshot persisted; blank/zero capacity coerced to NULL (guards the NUMERIC(>0) CHECK).
- Updated `CreateContainer.test.tsx` (QueryClientProvider + capacity mock) and `CreatePackingList.test.tsx` (Combobox selection helper) for the picker changes.

1093 backend + 822 frontend unit tests pass.

## Edit container capacity recommended CBM (2026-10-01)

- `tests/unit/test_tenant_management.py::TestUpdateContainerCapacity` (8): default override persisted to `tenant_config`, over-capacity 422, unknown default 404, clearing reverts, list applies the override, custom full-field edit, custom over-capacity 422, missing custom 404.
- `frontend/src/pages/tenant-admin/ContainerCapacities.test.tsx` (+2): editing a default locks name/capacity and PATCHes recommended only; editing a custom PATCHes all fields.

## ContainerDetail overview — top-shippers list (2026-10-01)

- `frontend/src/pages/china/ContainerDetail.test.tsx`: with 20 customers the overview renders the **Top shippers by CBM** list (top 5 only — Customer 5+ absent), subtitle "20 customers on this container", and "View all →" switches to the packing-lists tab. Updated the cargo-summary and contact tests (contact now lives only on the packing-lists tab, not the overview).

## Packing-list item entry + min-CBM + draft edit (2026-10-02)

- `tests/unit/test_packing_list.py::TestMinCbmAndBaleSizing` (3): `apply_min_cbm` floors sub-minimum/None CBM and passes larger values through; `_bale_type_for` returns BIG/SMALL only for bales (threshold 0.3); `get_min_cbm_per_item` default 0.1 + config read + non-positive fallback. Plus a live end-to-end create (floored 0.1, SMALL/BIG BALE, dates, negatives → 422).
- `frontend/src/pages/china/CreatePackingList.test.tsx` (+3): a 0.06-CBM bale floors to 0.100 with `min` + `SM BALE`; a 0.4-CBM bale shows `BIG BALE`; a draft opens prefilled with customer/container disabled and items loaded (uses `packingListApi.get`, never `create`). Updated the existing CBM tests' mock min to 0.001 and the step-2 readiness marker to "Line items".
- `TestGetCbmRate`/`TestUpdateCbmRate`: patched `get_min_cbm_per_item` and asserted `min_cbm_per_item` in the responses; `CbmRateConfig.test.tsx` updated for the extra `min_cbm_per_item` field.

### Nigeria-ops dashboard pipeline (2026-10-03)

- `frontend/src/pages/tenant-admin/DashboardPipeline.test.tsx` (6): every stage + "All active" tile renders with its count (no 6-card cap / h-scroll kanban); the default view fetches the full active list (`status=loading,…,fully_released`); selecting a stage refetches the complete list filtered to that stage (`status=at_warehouse`); the search box passes `?q=` (debounced); the "Arriving" ETA chips apply `eta_after`/`eta_before` (incl. the overdue upper-bound-only case); the container row carries route + packing-list count + a View action.
- `Dashboard.test.tsx` updated: asserts the new **Outstanding invoices** + **Awaiting pickup** cards (replacing the old recent-payments / incoming-containers cards).

### Manifest package-type breakdown (2026-10-03)

- `tests/unit/test_manifest.py::TestManifestPackageMixQuery` (2): the list + detail repo queries carry the `package_mix` aggregation (`jsonb_object_agg` over `pli.package_unit`, approved packing lists only) — a SQL-string guard, since the suite mocks the DB.
- `frontend/src/pages/nigeria/ManifestList.test.tsx` (+2): the row renders the package breakdown (`ctn`/`bale`/`bag` + counts) and total weight (`412 kg`); falls back to the carton count when `package_mix` is null. (Both manifest test files' `vi.mock('../../api/manifest')` now spread `importOriginal` so the new `orderedPackageMix` export resolves.)

### Container utilization column (2026-10-03)

- `frontend/src/pages/china/ContainerList.test.tsx` (+3): renders packed CBM + "% of capacity" when an exact `capacity_cbm` is set (68.4 / 76 → 90%); falls back to the container-type capacity estimate ("40' High Cube (HC)" → ~76 → 50% at 38 CBM); shows just the packed CBM with no % when capacity is unknown. Shared helpers (`containerCapacityCbm`, `utilizationLevel`) live in `api/containerRules.ts`.

### Cloud-portability ports — crypto + object storage (2026-10-05)

- **`tests/unit/test_encryption.py`** (6): field encrypt/decrypt round-trip via a fake `KeyProvider`, `None` passthrough, dev plaintext-fallback when unconfigured, envelope format (`base64(enc_key || "||" || ciphertext)`), and the factory default (`CLOUD_PROVIDER=aws` → `KmsKeyProvider`, satisfies the `KeyProvider` protocol).
- **`tests/unit/test_storage_provider.py`** (9): `S3StorageProvider` exercised against **moto** (real S3 behaviour) — put/get round-trip, `object_size` (HEAD + None-when-absent), `presigned_upload` is a PUT `UploadTicket` with the Content-Type header + correct `.as_response()` wire shape, `presigned_get_url` signs the key and passes through `response_content_disposition`, `delete_prefix` removes only the matching tenant prefix and counts them; plus factory wiring (default cloud → `S3StorageProvider`, per-bucket caching).
- **Migrated patch sites** (the services no longer hold a module-level `_s3_client`/`_S3`): `test_safe_filename.py`, `test_manifest.py`, `test_payment_release.py`, `test_import_manifest.py` now patch `service.get_storage_provider` and assert on the `StorageProvider` interface (`presigned_upload(key, …)`, `presigned_get_url(key, …, response_content_disposition=…)`, `get_object → bytes`) instead of boto3 call kwargs.
- **Frontend** `uploads.test.ts` / `excel.test.ts` / `manifest.test.ts`: assert the new cloud-neutral **PUT** upload contract (`fetch(upload_url, { method:'PUT', headers: upload_headers, body: file })`) rather than a multipart `FormData` POST.

### Cloud-portability ports — secrets + event publishing (2026-10-05)

- **`tests/unit/test_secrets_event_providers.py`** (5): `SecretsManagerProvider.get_secret` returns the raw secret string (moto round-trip); `EventBridgeProvider.publish` succeeds against a real moto bus and raises `ExternalServiceError` when `put_events` reports `FailedEntryCount` (stubbed client); factory wiring (default cloud → AWS adapters) + singleton caching for both.
- No existing test needed rewriting: `publish_event` is patched at each service's import site (`conftest.py::mock_publish_event` + per-service `patch("…service.publish_event")`), the DB tests force local-mode (`DB_SECRET_ARN=""`) so they never hit the secrets provider, and `test_impersonation_audit.py` patches the unchanged `_get_signing_secret`.

### Cloud-portability ports — queue (SQS) + email (SES) (2026-10-05)

- **`tests/unit/test_queue_email_providers.py`** (4): `SqsQueueProvider.send` round-trips a body through a moto queue; `SesEmailProvider.send` maps to the SES `send_email` Source/Destination/Message structure (stubbed client); factory wiring (default → AWS adapters) + singleton caching.
- **Migrated mocks** — the notification tests moved from patching the removed `_get_sqs()` + asserting boto3 `send_message(QueueUrl=…, MessageBody=…)` to patching `get_queue_provider` and asserting `send(destination=…, body=…)`: `test_whatsapp_first.py` (whole suite — note the SMS-fallback cases patch `services.notification.service.get_queue_provider`, since the fallback/retry call the provider imported into the *service* module, while `enqueue_notifications` cases patch `shared.notifications.get_queue_provider`), `test_notification_guard.py`, and `test_scheduled_jobs.py` (locale-passthrough capture rewritten to `send(*, destination, body)`).

### Cloud-portability — X-Ray tracing shim (2026-10-05)

- No test changes needed. All 19 Lambda entry points replaced `from aws_xray_sdk.core import patch_all; patch_all()` with `shared/observability.py::init_tracing()` (no-op when `CLOUD_PROVIDER != "aws"`). `conftest.py` already stubs the `aws_xray_sdk` modules, so the lazy import inside `init_tracing` resolves to the stub under test exactly as the direct import did — handler-import and `init_tracing()` smoke-verified; full suite green (1150).

### Cloud-portability — IdentityProvider port (ADR-004 Phase 1, 2026-10-06)

- **`tests/unit/test_cognito_client.py`** (now 15, +2): re-pointed from `services.tenant_management.cognito_client.CognitoClient` to `shared.providers.aws.cognito.CognitoIdentityProvider` (same moto-backed group-management regression tests, byte-identical adapter); added `TestIdentityProviderPort` — the adapter satisfies the `IdentityProvider` protocol, and the factory returns a cached `CognitoIdentityProvider` on the default cloud.
- **`tests/unit/test_tenant_management.py`**: the 18 Cognito mock sites moved from patching `service.get_cognito_client` to `service.get_identity_provider` — a target rename only; the mocked method names (`create_user`, `sync_user_groups`, …) are unchanged since the port mirrors the old class surface. Full suite green (1152).

### Cloud-portability — ClaimsMapper (ADR-004 Phase 2, 2026-10-06)

- **`tests/unit/test_auth.py::TestCognitoClaimsMapper`** (+4): `CognitoClaimsMapper` extracts `user_id`/`tenant_id`/`groups`/`primary_role` from Cognito claims, handles the HTTP-API-v2 `[a,b]` bracket form and missing claims, and the factory returns a cached `CognitoClaimsMapper` satisfying the `ClaimsMapper` protocol on the default cloud.
- The existing `_parse_roles` / `_parse_primary_role` / `get_tenant_context` tests were **not** changed: they pass Cognito-shaped claims and the default mapper reads exactly the same keys, so the interpretation layer's behaviour is byte-identical. Full suite green (1156).

### Azure Blob provider — fully mocked (2026-10-06, revised 2026-10-08)

- **`tests/unit/test_azure_blob_provider.py`** (8): **hermetic — no Azurite, no network, no real Azure.** A small in-memory fake stands in for the Blob container client (put/get/size/delete round-trip in a dict) and `generate_blob_sas` is patched to a fixed token, so the adapter's logic + SDK call shapes (incl. the `x-ms-blob-type: BlockBlob` upload header and the `content_disposition` passed into the SAS) are verified without any external service. Factory returns `BlobStorageProvider` when `CLOUD_PROVIDER=azure`.
- **Policy:** the pytest suite is fully mocked and never touches a real cloud or a running emulator. The real end-to-end proof (live SAS PUT→201 / GET→200 against Azurite or a real account) lives in **`scripts/azure_smoke.py`**, run manually — it is not collected by pytest. (This replaces the earlier Azurite-backed/skip-when-down version of these tests.)

### Azure Service Bus provider — mocked SDK (2026-10-06)

- **`tests/unit/test_azure_servicebus_provider.py`** (3): `ServiceBusQueueProvider.send` targets the right queue and constructs a real `ServiceBusMessage(body)` (asserted via `str(msg)`), protocol conformance, and the factory returning it when `CLOUD_PROVIDER=azure`. Uses a stubbed Service Bus client rather than the emulator — the SB emulator needs a SQL Edge sidecar and is arm64-finicky, and the adapter is send-only, so the mocked SDK gives the same rigor as the SES stub. Full e2e against the emulator is a documented follow-up.

### Azure Key Vault providers — mocked SDK (2026-10-06)

- **`tests/unit/test_azure_keyvault_provider.py`** (8): `KeyVaultKeyProvider` (envelope via RSA-OAEP wrap/unwrap) — generate returns a 32-byte key + wrapped blob, generate→decrypt round-trips, non-32-byte unwrap raises, and — the real-coverage case — a full `shared/encryption.py` `encrypt_field`/`decrypt_field` round-trip with only the Key-Vault wrap stubbed (the Fernet envelope is real). `KeyVaultSecretsProvider.get_secret` returns the raw secret value. Both factory selections (`CLOUD_PROVIDER=azure`). Stubbed Key Vault clients — no official emulator exists.

### Azure Event Grid + ACS email providers — mocked SDK (2026-10-06)

- **`tests/unit/test_azure_eventgrid_acs_providers.py`** (7): `EventGridProvider.publish` maps `source`→`subject` / `detail_type`→`event_type` / `detail`→`data` on a real `EventGridEvent`, and normalizes any SDK error to `ExternalServiceError`; `AcsEmailProvider.send` builds the ACS message shape (`senderAddress` / `recipients.to` / `content.{subject,html,plainText}`); both factory selections. Stubbed SDK clients — neither service has a local emulator.

### Compute portability — container edge (ADR-005, 2026-10-09)

Fully mocked — no gunicorn, Service Bus, JWKS, DB, or Azure SDK is touched.

- **`tests/unit/test_auth_verify.py`** (12; +3 on 2026-12-07 — a token issued a few seconds ahead of our clock verifies, one beyond the leeway is refused with `ImmatureSignatureError` as the reason, a good token's reason is `verifies`): `shared/auth_verify.build_authorizer_claims` — the OIDC branch projects the Cognito-shaped context and flattens a list-valued `cognito:groups` to CSV; falls through to the impersonation branch; returns `None` when both strategies fail or the token is empty. `verify_oidc_jwt` returns `None` without a JWKS URL and on a bogus token; `OIDC_*` env takes precedence over `COGNITO_*` with fallback.
- **`tests/unit/test_http_routing.py`** (19): `resolve_service` for every special case (excel export/pdf/import, container `/packing-lists` sub-resource, platform `/usage`→metering, GDPR `/customers/{id}/export` stays tenant_management, query-string stripping, unrouted→None) and `is_public_route` (health, public tracking with path param vs authenticated list, both webhook methods, invite/register/auth-session routes, method + segment-count discrimination).
- **`tests/unit/test_http_app.py`** (8): the container HTTP app via Flask test client with `build_authorizer_claims`/`invoke_handler` patched — `/health` 200 unauthenticated; authenticated route 401 without a token and invokes the handler with the verified claims in the event when present; unrouted→404; handler exception→500; public route skips verification and carries no authorizer context; OPTIONS preflight→204.
- **`tests/unit/test_queue_worker.py`** (14; +7 on 2026-12-07 — keeps receiving through a quiet queue (regression: it exited after 5 idle seconds), completes good and abandons failing messages, a stop mid-batch hands the rest back, reconnects after a failed connection, back-off doubles to its cap, a stop ends it without reconnecting, SIGTERM stops instead of killing): `process_message` wraps a Service Bus body into a single-record SQS-shaped event and propagates handler errors (for abandon/retry); `_QUEUE_CONFIG` covers sms/whatsapp/email/metering; `run_worker` guards unknown queue key + missing queue-name/connection-string env; argparse rejects an unknown queue.
- **`tests/unit/test_scheduled_run.py`** (5): `run_job` returns 0 on success (invoking the job's `lambda_handler` with a traceable event) / 1 on handler failure / raises on an unknown job; every advertised job name imports and exposes `lambda_handler`; argparse rejects an unknown job.
- **`tests/unit/test_db_connection_healing.py::TestSslMode`** (3, added Phase 3): `shared/db.py` sslmode selection — explicit `DATABASE_SSLMODE` wins (Azure sets `require`), AWS `DB_SECRET_ARN` defaults to `require`, local defaults to `prefer`; `psycopg2.connect` + `_get_db_password` mocked.
- **`tests/unit/test_distributed_cache.py`** (3, added Phase 3): the redis client is built with `password`/`ssl` off by default (AWS/local) and on from `REDIS_PASSWORD`/`REDIS_SSL=true` (Azure); case-insensitive flag; the `redis` package is faked.

### Compute portability — Entra identity (ADR-004 Phase 4, 2026-10-09)

Fully mocked — no Microsoft Graph, credential, or network.

- **`tests/unit/test_entra_claims.py`** (23): `EntraClaimsMapper` — `user_id` prefers `oid` then `sub`; tenant id from the configurable claim; `groups` from a list / JSON-array string / CSV normalized to `{tenant_id}:{role}`; `primary_role` from the role claim. Plus the ADR-004 addendum (2026-10-11) three-shape handling: bare object-id groups are dropped when unmapped; `platform_admin` / `{tenant_id}:{role}` are synthesized from the `role`+`tenant_id` optional claims; `ENTRA_PLATFORM_ADMIN_GROUP_ID` + `ENTRA_GROUP_ID_MAP` translate GUIDs (malformed JSON ignored); `ENTRA_TENANT_ID_CLAIM`/`ENTRA_ROLE_CLAIM` redirect to directory-extension claim names; and the CIAM case — `tenant_id` derived as `PLATFORM` from `platform_admin` group membership when no tenant claim is present (not derived for tenant-scoped users). `TestDualCloudRoleResolution` asserts the same `shared.auth` logic resolves platform/tenant admin from both a Cognito-shaped token and a native Entra/CIAM token (incl. the real group-GUID-only id_token), proving config-only cloud switching.
- **`tests/unit/test_entra_token_claims.py`** (19): the Entra custom authentication extension (OnTokenIssuanceStart claims provider, `services/entra_token_claims/`, a Container App workload on the shared image) — `extract_object_id` from the event (and empty on missing pieces); `build_claims_response` maps an injected lookup into the Microsoft response envelope, passes the oid to the lookup, drops empty values, and fails open (empty claim set, valid envelope) for an unknown user or a `None` lookup; `is_authorized` accepts matching `aud`+`iss`, rejects either mismatch, and fails closed on unconfigured expected values; the `DatabaseClaimsReader` resolves tenant_id/role by oid with a PLATFORM-scoped parameterized read (short-circuits empty oid, empty on unknown user, fails open on DB error, honours custom output claim names); and the Flask `app.py` wiring (`/health` 200, 401 without a valid caller, full claims envelope when caller + lookup are stubbed). Pure logic / Flask test client — `execute_with_tenant` and the JWKS verify are stubbed, no DB or network.
- **`tests/unit/test_entra_identity_provider.py`** (8): `EntraIdentityProvider` with `_graph` stubbed — `create_user`/`create_user_with_password` POST `/users` with the right `forceChangePasswordNextSignIn` and sync groups; disable/enable PATCH `accountEnabled`; `sync_user_groups` adds missing + removes stale groups scoped to the tenant prefix (leaving other tenants' groups); and with `urlopen`+token stubbed, `_graph` maps HTTP 409 → `DuplicateResourceError` and other codes → `ExternalServiceError`; factory selects Entra under `CLOUD_PROVIDER=azure`.

### Warehouse management — reported defects pinned (2026-11-02)

Three live-reported defects, each with a regression test that fails against the
pre-fix code. Full root-cause account in `13_api_payment_release.md`.

**Backend — `tests/unit/test_payment_release.py::TestWarehouses` (+11, 41 total):**
- `test_china_office_staff_can_read_the_warehouse_list` — the role gate that
  emptied the arrival-warehouse picker. A route-level test, since the defect was
  in `_WAREHOUSE_READ_ROLES`, not in any service function.
- `test_create_rejects_a_name_an_active_warehouse_already_holds` /
  `test_a_retired_warehouses_name_can_be_reused` — the pair that encodes
  migration 056's rule. The second asserts `active_only=True` is actually passed,
  because the whole bug was a uniqueness check with the wrong scope.
- `test_create_with_is_default_promotes_the_new_warehouse` /
  `test_create_does_not_promote_on_a_non_boolean_is_default` — the latter exists
  because the service reads `is_default` off a request object with `getattr`; a
  truthiness test would make a `MagicMock` (or any stray value) silently
  reassign the tenant's default, so promotion requires `is True`.
- `test_delete_hard_deletes_an_unreferenced_warehouse` — asserts a real `DELETE`
  and that the audit entry carries a `before_state` rich enough to recreate the
  row, since a hard delete is unrecoverable and the trail is all that remains.
- `test_delete_refuses_a_warehouse_a_release_note_references` — asserts
  `rule_id == "WAREHOUSE_IN_USE"` **and** that the message names the counts
  ("2 release notes", "1 pickup record"), not a generic "in use".
- `test_delete_refuses_the_default_warehouse`,
  `test_patch_cannot_deactivate_a_warehouse` (a bare PATCH must not bypass the
  default/last-active guards), `test_rename_onto_another_active_warehouses_name_is_rejected`,
  `test_renaming_a_warehouse_to_its_own_name_is_allowed` (the clash check compares
  ids, so a no-op rename is not a conflict).

**Frontend:**
- `Warehouses.test.tsx` (+6) — real delete vs. deactivate (`expect(deactivate).not.toHaveBeenCalled()`
  is the assertion that distinguishes the fix from the old behaviour), declined
  confirmation, retire-on-`WAREHOUSE_IN_USE`, explicit success confirmation,
  a surfaced set-default failure, and create-as-default.
- `CreatePackingList.test.tsx` (+2) — the important one asserts both that
  "could not be loaded" appears **and** that "No warehouses configured" does
  *not*: the original defect was those two states being indistinguishable.

**Totals:** 1380 backend, 877 frontend passing. 7 frontend failures
(`colorScheme.test.tsx`, `storage.test.ts`) were verified identical on `main` by
stashing the branch and re-running — pre-existing and unrelated.

**Harness note:** `vite.config.ts` sets `test.exclude: ['node_modules', 'e2e']`
as plain strings rather than globs. Running `vitest` from the repo root (instead
of `frontend/`) therefore collects the Playwright specs under `frontend/e2e/`
and reports hundreds of spurious failures. Always run it from `frontend/`.

### Country/state pickers + phone field (2026-11-02)

**The seam test is the important one.** `tests/unit/test_phone.py::TestFrontendDialCodesAgree`
parses `frontend/src/data/countries.ts` **from the backend suite** and asserts it
agrees with `shared/phone.py::_DIAL_CODES` for every country the backend knows,
and that the frontend default is still Nigeria. Without it, each side could stay
internally consistent while disagreeing on a dial code — and because the backend
*prepends* a dial code to local-format numbers, that would store a number under
the wrong country's prefix with nothing to catch it. It lives in pytest rather
than vitest because the frontend tsconfig carries no Node types, and loosening
that config for one test is the wrong trade.

**Frontend:**
- `src/data/phone.test.ts` (18) — parse/format round-trips, longest-dial-code
  matching (+1268 beating +1), the shared-dial-code tie-break, and two tests that
  exist because of a real bug: `toE164` tested emptiness *before* stripping the
  trunk `0`, so a lone `"0"` emitted a bare `+234` that `parsePhone` read back as
  national digits — the next keystroke produced `+234234…`. One test asserts the
  lone-zero case directly; the other **simulates typing character by character**
  through the controlled loop, which is the shape that actually failed.
- `src/data/countries.test.ts` (12) — unique codes, plausible dial codes, picker
  ordering, and that each subdivision list is sorted and duplicate-free.
- `src/design/components/PhoneField.test.tsx` (8) — defaults to +234, splits a
  stored E.164 back into its parts, parses a legacy local-format value, rewrites
  the number when the country changes, and emits `''` (not `+234`) when cleared.
- `src/design/components/StateSelect.test.tsx` (11) — includes `CountrySelect`.
  Asserts the **free-text fallback** for a country with no list (Kenya), that an
  unrecognised stored value is preserved rather than blanked, and that the label
  follows local usage (Province for China, Region for Ghana).

**Backend:** `TestGetShipmentByCodeAndPhone` (+3) — a local-format number must
normalise to E.164 before matching, the raw input stays a candidate (for rows
predating normalisation and for foreign numbers), and an E.164 input passes
through unchanged.

**Updated, not deleted:** `AdminCustomerList.test.tsx` and `Warehouses.test.tsx`
typed a full `+234…` string into what is now the *national* box. Corrected to type
the national part only — which is what a user does, and what surfaced the
doubling bug above.

**Totals:** 1385 backend, 927 frontend passing. The 7 frontend failures
(`colorScheme.test.tsx`, `storage.test.ts`, `ThemeToggle.test.tsx`) remain the
pre-existing, unrelated set verified against `main` earlier.

### Cache invalidation (2026-11-03)

Two test files, deliberately split, because the bug had two halves — a missing
rule and missing wiring — and either alone would have let it through.

**`api/cacheInvalidation.test.ts` (10) — the registry.** The load-bearing one
scrapes every mutating path out of `api/*.ts` and asserts each matches a rule, so
adding an endpoint without a mapping fails CI rather than silently going stale.
It reads the sources via `import.meta.glob` rather than `node:fs`, because the app
tsconfig carries no Node types and loosening it for one test is the wrong trade.
A companion test asserts the scraper itself finds >50 paths — otherwise a change in
how `api/*.ts` is written would make every other assertion here vacuously pass.
Also covers: specific-before-generic ordering (`/v1/claims/seized-items/...` must
not be swallowed by `/v1/claims/...`), query-string stripping, the named
cross-domain effects, pre-auth paths mapping to an empty root set, and that no
rule's roots are `undefined` (a typo'd key import would invalidate nothing while
looking fine).

**`api/client.test.ts` (+6) — the wiring.** That the client actually *applies* the
rule: a container DELETE invalidates containers and packing lists; a GET
invalidates nothing (invalidating on reads is how you build a refetch loop); a
**failed** write invalidates nothing (it changed nothing, and refetching would
mask the failure); and a write still resolves normally when invalidation itself
throws — a cache problem must never turn a successful write into a UI error.

**Totals:** 943 frontend passing, same 7 pre-existing failures. No existing test
needed changing, which is the useful signal: the behaviour was added without
altering any page's contract.
### Packing-list goods dates (2026-11-03)

**Backend — `TestShipmentDateOrdering` (8):** loading-before-delivery rejected;
same-day allowed (goods received in the morning are loaded that afternoon);
future `delivery_date` rejected; future `loading_date` **allowed** (unbounded on
purpose); each date still optional on its own; and the same rules asserted on
`UpdatePackingListRequest`, because the edit path has its own model and could
otherwise write exactly the ordering the create path refuses.

One test exists purely for a timezone trap:
`test_todays_date_is_accepted_even_from_a_timezone_ahead_of_utc`. The China office
is UTC+8, so a naive comparison against UTC "today" would reject the date on their
own wall calendar for several hours each evening. The validator allows one day
past UTC; the test pins that allowance so a later "tightening" cannot silently
reintroduce the bug.

**Frontend — `CreatePackingList.test.tsx` (+8):** DOM order (delivery before
loading), both helper texts present, `max`/`min` attributes on the pickers, and
the four rule cases.

**A weak assertion caught while writing them:** the "Next is disabled" tests
initially passed for the wrong reason — `canProceedFrom1` also requires a customer
and container, so the button was disabled regardless of the dates. They now call
`pickCustomerAndContainer()` first, so the step is genuinely valid and only the
date rule can disable it. The two "accepts" cases are what exposed this, by
failing where they should have passed.

### Row-level security, tested for real (2026-11-03)

`tests/tenant_isolation/test_rls_enforcement.py` (13 tests) is the first test in
the repo that exercises **layer 3** — the Postgres policies themselves. Everything
else under `tests/tenant_isolation/` tests the application layer: that services
pass `tenant_id` and handlers reject the wrong role.

**The design point is who connects.** Postgres exempts a table's owner from
non-forced RLS, and exempts any `SUPERUSER`/`BYPASSRLS` role from RLS entirely.
CI's Postgres service runs as `POSTGRES_USER=test_user`, which **is** a superuser
— so a test connecting the normal way would pass whether or not RLS worked at
all. Each test here creates a deliberately unprivileged probe role and connects
as it, and the fixture **asserts** `NOT rolsuper AND NOT rolbypassrls` rather
than trusting `CREATE ROLE`'s defaults: the test is worthless if the probe can
bypass what it is measuring.

Covered:
- A tenant sees only its own `warehouse` rows, and cannot read another tenant's
  even by asking for that `tenant_id` directly.
- `PLATFORM` scope still reads across tenants — the access pattern migration
  005's `::uuid` cast cannot support (`'PLATFORM'::uuid` raises).
- A connection that never called `_set_tenant` sees **nothing** (fails closed:
  `current_setting(..., TRUE)` is NULL, and `tenant_id::text = NULL` is NULL).
- `WITH CHECK` blocks writing a row for another tenant — without it a scoped
  session could create rows it then could not see.
- Every repaired table is both `ENABLE`d **and** `FORCE`d (`pg_class`), and no
  policy still references `app.tenant_id` (`pg_policy`) — the latter pins the
  exact bug.

These skip when no database is reachable, so a local run without the stack stays
green; CI always has one, migrated before the suite.

**Would have caught it:** run against pre-058 schema, the `FORCE` and
`app.current_tenant_id` assertions fail outright.

**Unexplained observation, recorded rather than guessed at:** during this work
`tests/unit/test_azure_keyvault_provider.py::...::test_integrates_with_the_real_fernet_envelope`
failed **once** in a combined `tests/unit tests/tenant_isolation` run, then passed
in four subsequent runs including the identical invocation. It is not caused by
the new file (the combined run passes with it present), `shared/encryption.py`
has no cached global that would explain order-dependence, and no randomising
pytest plugin is installed. Flagged as intermittent; cause unknown.

#### Extended for migration 059 (same day)

Six more tests, and the important ones are **catalog-driven** rather than
hardcoded — a hardcoded table list is exactly how four tables drifted onto a
broken predicate for four migrations:

- Every tenant-scoped table (RLS enabled **and** a `tenant_id` column) is
  `FORCE`d. A table that is `ENABLE`-only is bypassed by the owner.
- No policy casts to `::uuid` (raises on `'PLATFORM'`), references
  `app.tenant_id` (the setting nothing sets), or lacks a PLATFORM branch (denies
  platform-scoped reads). All three historical styles are rejected by name.
- A guard asserting the catalog query finds **≥ 20** tables, because every
  assertion above passes vacuously on an empty list.
- Functional isolation on `customer` — one of migration 005's original 21, the
  group whose uuid-cast predicate 059 replaced — proving the rewrite works on
  them and not just the four 058 repaired.
- `logistics_app` cannot log in (005 committed its password), and **has grants on
  tables added after 005**: that `GRANT ... ON ALL TABLES` covered only tables
  existing at the time, so the switchover would have failed with "permission
  denied" on a newer table.

**A future migration that adds a tenant-scoped table with a non-canonical policy
fails CI**, which is the property the schema previously lacked.

**Local verification was not possible and that is worth stating.** Docker is down
and the Homebrew `postgresql@14` install is broken (`postgres` missing from its
Cellar bin), so migrations 058/059 were reviewed by reading the generated SQL,
not executed locally. Their `format('%I', ...)`-inside-`op.execute` pattern is
the same one migration 005 uses and CI runs successfully, so the `%` handling is
proven; the policy logic is verified by these tests in CI against `postgres:15`.

### Why `e2e-local-stack` was permanently red (2026-11-03)

This job had been failing on `main` throughout, and I merged past it several
times on the grounds that it was "environmental". With Docker available it
reproduced locally in minutes, and it was **two real test defects**, not the
environment.

**1. Test emails were not unique.** Both `auth-logout.spec.ts` and
`customer-invite.spec.ts` built accounts as:

```ts
const email = `e2e-${Date.now()}@example.com`
```

`playwright.config.ts` sets `fullyParallel: true`, so four workers start at once.
Two reaching that line in the same millisecond get the **same address**, and the
second invite acceptance fails with `409 DUPLICATE_RESOURCE`. The API log showed
it exactly — four accepts milliseconds apart, the first `200` and the rest `409`:

```
POST /v1/invites/7-cWHT.../accept  200
POST /v1/invites/VxPegw.../accept  409
POST /v1/invites/Km5Se1.../accept  409
POST /v1/invites/xQOcjs.../accept  409
```

Confirmed by running the same spec with `--workers=1`: three of the four
failures disappeared. Replaced with a shared `uniqueTestEmail()` helper using
`crypto.randomUUID()`, which has no such window.

**2. Playwright's 30s default timeout was too tight for this flow.** The one
failure that survived `--workers=1` timed out on the *first field of the invite
form* — nothing the spec is actually testing. `claimInviteAndLogin` performs two
full auth round-trips against Moto, and the logout path's Cognito `RevokeToken`
intermittently 500s and is retried four times (`reached max retries: 4`, visible
in the API log). The describe block now sets `timeout: 120_000`.

**Result:** the spec went from 3 failures to **4 passed in 4.8s**. The earlier
3.4-minute serial run was almost entirely the failing test's timeout and retry.

**The lesson worth keeping:** "environmental" was the wrong diagnosis, and I
repeated it several times before checking. A permanently-red job trains everyone
to ignore it — the two bugs above were visible in the API log the whole time.

### Four more defects found by running the *whole* suite (2026-11-03)

Fixing the two defects above made `auth-logout.spec.ts` pass in isolation, which
is not the same as the job passing. A full `--project=local-stack` run against a
freshly seeded stack still reported 8 failures across five other specs. All four
root causes below were real; none were environmental.

**3. Loading skeletons were counted as data rows.** `Table.tsx` renders
`SKELETON_ROWS = 5` placeholder `<tr>`s with a full set of `<td>`s while a query
is in flight, and `dataRows()` matched them. So **any row count taken mid-load
returned 5**, regardless of the real data — a plausible-looking number that is
simply wrong.

This is what failed `container-list.spec.ts`'s status-chip test. The local stack
held only two containers; instrumenting the test showed the truth:

```
initial 2 · chip "In transit0" · filtered immediate 5 · filtered +1.5s 0 · restored 2
```

The real filtered count was **0**; the test read **5** (the skeleton) and then
compared it against the correctly-restored **2**, failing `restored >= filtered`.
It also accounted for all three `bulk-packing-list-actions.spec.ts` failures.

Fixed on both sides. `Table.tsx` now marks placeholder rows `aria-hidden="true"`
(they convey nothing) and `data-skeleton-row`, and sets `aria-busy` on the
`<table>`; `dataRows()` excludes `tr[data-skeleton-row]`. A new
`waitForTableSettled()` waits for `aria-busy="false"`, replacing
`clickFilterAndSettle`'s fixed 300ms guess — and correcting this file's earlier
claim that "there is no DOM signal to poll for instead". There is one now.

**4. `networkidle` is the wrong wait against this dev server.**
`scripts/local_server.py` runs `threaded=False` **deliberately** — `shared/db.py`'s
connection singleton is not thread-safe, and one request at a time is the
faithful match to Lambda. So the whole API serializes. With Playwright's four
workers all driving it, a page's own requests can stay pending long enough that
no 500ms idle window ever opens, and `waitForLoadState('networkidle')` throws at
30s.

Four tests in `billing-payment-and-release.spec.ts` and
`bulk-packing-list-actions.spec.ts` died on that exact line — never on an
assertion — purely because other workers had the server busy. Settling is now an
optimization, not a precondition: `settleNetwork()` waits up to 5s and **carries
on if it times out**, with correctness left to auto-waiting assertions and
`waitForTableSettled()`. Playwright's own docs discourage `networkidle` for this
reason; all 18 direct uses across the specs were replaced.

**5. No browser upload could ever work against Moto (local only).** Every upload
in this app is a browser `PUT` straight to object storage against a presigned URL
(`src/api/uploads.ts`); the API only mints the URL. It carries a `Content-Type`
header, so the browser sends a CORS preflight first — and **Moto validates the
presigned signature on that `OPTIONS`**, rejecting it:

```
HTTP/1.1 403 FORBIDDEN
<Code>SignatureDoesNotMatch</Code>
```

The signature was computed for the `PUT`. Real S3 answers preflight
unauthenticated, so this is a Moto-only limitation — but a fatal one, and it is
why `manifest-import.spec.ts` failed while the identical import **succeeded under
curl**, which ignores CORS. Two fixes, both local-dev only:

- `scripts/bootstrap_local.sh` now applies a CORS rule to the Moto bucket,
  mirroring the real bucket's `cors_rule` in
  `infrastructure/aws/modules/s3/main.tf`. Necessary but not sufficient on its
  own, because of the signature check above.
- `vite.config.ts` proxies `/__storage` to the storage endpoint, and
  `scripts/local_server.py` rewrites presigned URLs onto that prefix
  (`LOCAL_UPLOAD_PROXY_BASE`). The `PUT` becomes **same-origin**, so no preflight
  is sent at all. The signature still validates: SigV2's string-to-sign covers
  the object path, which the proxy preserves, not the host.

Production is untouched and already correct — the real bucket has a CORS rule, and
handlers, `shared/storage` and the deployed stack are unchanged.

**6. A stale spec and a missing form label.** `claims-and-refunds.spec.ts` typed
into a free-text "container id or number" field that no longer exists:
`MyClaimsNew.tsx` was changed on 2026-09-06 to a dropdown of the customer's
*arrived* shipments, mirroring `_PRE_ARRIVAL_STATUSES` server-side. The spec had
never been updated, so it timed out on a field that was gone.

Fixing it surfaced a genuine accessibility defect: that `<select>` had a sibling
`<label>` with **no `htmlFor`**, so it had no accessible name at all — nothing for
a screen reader to announce, and nothing for `getByLabel` to find.
`MyClaimsNew.tsx` now wires `htmlFor`/`id`.

**Result: 86 passed, 15 skipped, 0 failed** on a freshly seeded stack.

**Two things this exposed that are not fixed here:**

- **The suite is not idempotent.** Several specs mutate seeded state and
  `test.skip` when it has already been consumed, so re-running without
  `make stack` silently converts failures into skips (15 of 101 on a clean run).
  Each run also adds users, eventually tripping the tenant's plan limit — the
  local DB reached 50 `tenant_user` rows against a starter limit of 10.
- **7 frontend unit tests fail locally** (`src/auth/storage.test.ts`,
  `src/design/colorScheme.test.tsx`, `src/design/components/ThemeToggle.test.tsx`),
  verified pre-existing by stashing all of the above. **Corrected below** — these
  do *not* fail on `main` in CI, and the reason they fail locally is a Node
  version difference, not a missing CI job. See "Node 26 shadows jsdom's
  localStorage".

### Why CI stayed red after all of that, and the local/CI divergence behind it (2026-11-04)

The suite was green locally and `e2e-local-stack` still failed. The cause was not
in the specs at all.

**7. CI never provisioned `frontend/.env.local`.** The job copies the backend's
`.env.local.sample`, and nothing created the frontend's own env file. Without it
`VITE_API_BASE_URL` is undefined and `src/api/client.ts` throws
`Missing required env var: VITE_API_BASE_URL` **before any request is sent**, so
every API call fails. `InviteClaimScreen`'s token fetch rejected, `loadState`
became `'invalid'`, and the page rendered "This link is no longer valid." — the
specs then waited 120s for an email field that could never appear.

Reproduced locally by moving `frontend/.env.local` aside: byte-identical failure.
The giveaway is which test *passed* — "an unknown token shows the same friendly
invalid state", the one case that **expects** the invalid state.

The workflow now copies `frontend/.env.local.example` **before** `make bootstrap`
(which patches the freshly generated Cognito pool/client IDs into that file, but
only if it already exists) and appends `VITE_COGNITO_ENDPOINT`, since
`auth-logout.spec.ts` performs a real Cognito login against Moto.

**The divergence that hid everything.** Playwright defaults `workers` to 1 on CI
but to half the CPU count locally, so a local run and the CI run were simply
different tests, each hiding what the other found:

| | Local (4 workers) | CI (1 worker) |
|---|---|---|
| Specs sharing seed data | often **skipped** | **ran**, and failed |
| `networkidle` waits | timed out under contention | fine |
| Net result | 0 failed | 8 failed |

`playwright.config.ts` now pins `workers: 1` everywhere. Serial is the honest
model here anyway: one API connection, served one request at a time, and specs
that share tenant state.

**8. Four defects only a serial run reaches.**

- **`.or()` is not "either outcome".** `bulk-packing-list-actions` asserted
  `getByText(/succeeded/).or(getByText(/no packing lists/))`, and approving the
  *last* pending list shows **both** — "1 succeeded · 0 failed" and an empty
  list. That is a strict-mode violation, so the test failed **because it
  worked**. Needs `.first()`.
- **StrictMode's double fetch overwrites user input.** `main.tsx` wraps the app
  in `<StrictMode>`, so in dev React runs `CbmRateConfig`'s load effect twice and
  the second `getCbmRate()` is still in flight after the form renders. When it
  resolves it re-applies the persisted config, discarding anything selected or
  typed meanwhile. It silently reverted "By package type" to "Single rate"
  mid-test, and reset a typed rate so the save persisted the **old** number —
  the rate history recorded a `+$0` change. Dev-only (the form is gated on
  `loading`), but it makes interacting before settling unsound. Fixed by
  settling first, and by asserting `toHaveValue` before submitting so the race
  fails loudly rather than silently saving the wrong value.
- **A test depending on a sibling test having run.** `manifest-verify-and-advance`'s
  sealing test needed an approved packing list *and* a verified manifest, and
  established neither. No ordering fixes it: specs run alphabetically, so
  `bulk-packing-list-actions` (which approves pending lists) runs **before**
  `manifest-import` creates this container's list. The server was right to refuse
  — "Container must have at least 1 approved packing list before sealing" — and
  the test only ever "passed" by being skipped. It now sets up both over the API.
  **Note the role:** approving wants `tenant_admin`, while verifying a manifest
  requires `china_office_staff`/`nigeria_office_staff` and answers **403** to
  `tenant_admin`. The first version used one role for both and ignored the
  response, so the precondition looked satisfied and wasn't — hence `expectOk()`
  on every setup call.
- **A transient error asserted as a permanent one.** `smoke-navigation` asserted
  `not.toBeVisible()` on an error message *during* load. `queryClient.ts` retries
  a failed query once, so a query that loses a race against the serialized API
  renders an error, retries, and succeeds. `/admin/customers` failed that way and
  the captured snapshot contained **no error text at all**. The sweep now waits
  for the page to arrive, settles, then asserts `toHaveCount(0)` — a settled
  state rather than a moment in time. A page genuinely stuck on an error still
  fails.

**A regression of my own, worth recording.** `waitForTableSettled()` first waited
for `table[aria-busy="false"]` to attach with a 10s timeout, and the `catch` only
fires *after* that timeout — so every navigation to a page without a table burned
the full 10s. That alone pushed `smoke-navigation` past the per-test limit and
stretched the file from seconds to ~5 minutes. It now returns immediately when
`page.locator('table').count()` is 0. Whole-suite wall clock: 9.8m → 5.1m.

**Result: 86 passed, 15 skipped, 0 failed**, verified against a full CI replica —
both env files built from their tracked samples, `make stack` from scratch, and a
serial run.

### Node 26 shadows jsdom's `localStorage` (2026-11-05)

**Correcting an earlier claim in this file.** The 7 failing frontend unit tests
were described above as "failing on `main`" with "`ci.yml` has no frontend job,
so nothing was catching them". The second half is wrong, and so is the
conclusion: **`frontend-ci.yml`'s `build-and-test` job does run `npm test`**, and
it passed. The tests were failing on *this machine* only.

The cause is the Node version. `frontend-ci.yml` pins `node-version: "22"`;
locally this was Node **26.12.1**. Node 26 defines a global `localStorage` of its
own that is `undefined` unless the process is started with
`--localstorage-file`, and inside Vitest's jsdom environment that Node global
**shadows jsdom's**. jsdom itself is fine — proven directly:

```
$ node -e "const {JSDOM}=require('jsdom'); …"
jsdom window.localStorage: object
node global localStorage:  undefined
```

So `window.localStorage` read back as `undefined` and every test touching it
threw `Cannot read properties of undefined (reading 'setItem')`. The origin was
never the issue (`http://localhost:3000`, non-opaque, which is what jsdom
requires).

`src/test/setup.ts` now installs a spec-shaped in-memory `Storage` for
`localStorage`/`sessionStorage` **only when the global is missing**, defined
`configurable`/`writable` so tests can still swap individual methods
(`colorScheme.test.tsx` replaces `setItem` to assert it is never called). On
Node 22 nothing changes, because jsdom's own Storage is present.

Full frontend suite: **958 passed, 145 files, 0 failed**.

**The real gap this exposes** is a Node version divergence: CI pins 22, nothing
pins a local version (no `.nvmrc`, no `engines` field), so a developer on a newer
Node runs a measurably different test suite. Worth pinning, and deliberately not
done here — it belongs in its own change rather than inside an e2e fix.

## jsdom gaps are an async-flake source, not just a missing API (2026-11-07)

`Element.prototype.scrollIntoView` is **absent** in jsdom — not a no-op. Product
code that calls it is correct in a browser; under test the call throws
`TypeError: ... is not a function`.

That is worse than a plain failure because of *where* it throws.
`Warehouses.tsx` scrolls its error banner into view from inside a
`requestAnimationFrame`, so the throw lands **after** the test's assertions have
passed, in a callback nothing awaits. Vitest reports it as an unhandled error
attributed to whichever file happened to be running, and only when the frame
fires before the environment tears down.

The symptom was therefore a drifting, unreproducible flake:

| When | Symptom |
|---|---|
| first seen | `Errors 1 error`, exit 0 — gates nothing |
| later | `Errors 4 errors`, exit 0 |
| during the react-hooks 7 work | real failures in `App.test.tsx` and `CompanySettings.test.tsx`, each passing in isolation and on re-run |

It never reproduced on demand (3 clean runs in a row while hunting it), so it was
found by reading the code path rather than by repetition — the trigger is a
timing race against teardown, not an input.

**Beware the false guard.** `el?.scrollIntoView(...)` does **not** protect
against this: the optional chain tests the *element*, not the *method*.

`src/test/setup.ts` now installs a no-op only when the method is missing, beside
the existing `matchMedia` and `ResizeObserver` stubs. Verified with four
consecutive full runs: 958 passed, **0 errors, 0 failed files**.

Checked for the same class elsewhere — `matchMedia` and `ResizeObserver` were
already stubbed, `IntersectionObserver` is used only behind a
`if (!('IntersectionObserver' in window))` feature check with a fallback
(`LandingPage.tsx`), and `scrollTo`/`requestIdleCallback` are unused. When adding
a browser API jsdom lacks, stub it in `setup.ts` **or** feature-check it; a call
inside a timer or rAF will otherwise surface as someone else's flaky test.

## A one-shot `isVisible()` inside `test.skip()` silently deletes coverage (2026-11-07)

15 of 101 `local-stack` specs skipped on a **freshly seeded** stack, i.e. they
were never testing anything — behind a green CI check. The cause was not seed
data. Several specs decided availability with:

```js
test.skip(!(await btn.isVisible().catch(() => false)), '...')
```

`isVisible()` is a **one-shot check with no retry**, so "the page has not
finished rendering" was recorded as "this action does not apply".

Proved rather than inferred — on the billing detail page, for a `paid` billing
as `tenant_admin`:

```
PROBE gen visible immediately: false
PROBE gen visible after 3s:    true        (same URL)
```

The action was available throughout. And because the **first** test in the
release-note chain gave up early, every later test in it skipped on "run the
generation test first" — **one premature check cost eight tests**.

**A settle marker is not a fix, and was tried first.** The unconditional
`Export` button in the same action row becomes visible *before* the conditional
actions beside it, so waiting on Export still reported "Generate release note"
as missing.

Use `actionAvailable(page, /name/i)` from `e2e/support/roleSwitch.ts`: it waits
for the action itself and only then answers. When an action genuinely is
unavailable the caller pays the timeout once — **a slow skip is cheap, a false
skip is invisible lost coverage.**

CI, clean environment: **15 skipped / 86 passed → 7 skipped / 94 passed.**

### The suite is still not idempotent

Measured across two consecutive runs without `make stack` in between:

| Run | Skipped |
|---|---|
| 1 — fresh `make stack` | 15 |
| 2 — same DB, after run 1 | 17 |

Run 1 consumed the preconditions for two `bulk-packing-list-actions` tests and
a manifest verification, so **coverage degrades silently on re-run**. Re-seed
with `make stack` before trusting a local run.

**The "remaining 7 are genuine missing fixtures" conclusion was wrong** — see
the 2026-11-08 section below. Two of the seven had the data they needed and were
skipping on a race; the seed gaps that were real are now filled. A fresh run is
**1 skipped / 100 passed**.

### Local-stack runs need the backend env

`set -a; source .env.local; set +a` from the repo root **in the same shell**
before `npx playwright test`, or `mint_test_invite.py` fails and takes the auth
specs with it. CI does this; it is easy to forget locally.

---

## `GET /v1/billing/{billing-id}/detail` (2026-11-07, master plan 7.154)

**Backend — `tests/unit/test_billing.py::TestBillingService`** (5 new cases):

| Test | Asserts |
|---|---|
| `test_get_billing_by_id_returns_enriched_record` | the by-id read returns the same enriched shape as a list row (`invoice_number`, `customer_name`, `payment_status`) |
| `test_get_billing_by_id_unknown_raises_not_found` | an id absent from this tenant raises `ResourceNotFoundError` — a 404, not an empty success |
| `test_get_billing_by_id_rejects_other_customers_record` | a customer addressing another customer's billing id gets `InsufficientPermissionsError` |
| `test_get_billing_by_id_allows_own_record` | the same customer reading their own record succeeds |
| `test_get_billing_by_id_fails_closed_when_customer_unmapped` | a customer-role token with no `customer` row is **denied, not served** |

The ownership cases carry the weight here: unlike a list, a by-id endpoint is
addressable by guessing, so the check has to be asserted in the service rather
than assumed of the caller.

**Frontend — `BillingDetail.test.tsx`:** `fetches the record by id when there is
no router state` asserts `billingApi.get` is called **with the id** and that
`billingApi.list` is **never** called — the negative half is the point, since the
bug being fixed was precisely a list call standing in for a record read.
`BillingDetailPaymentClaims.test.tsx` and the customer-side specs mock
`billingApi.get` for the post-mutation refresh.

**What unit tests cannot cover here**, verified live against the seeded stack
instead: cross-tenant isolation (another tenant's staff reading the id → **404,
not a leak**), role gating through the real handler (`china_office_staff` → 403),
and wire-shape parity — both responses diffed key-for-key, no missing keys, no
extra keys, no differing values. The off-page failure itself never reproduces
locally: the seed holds 3 billing rows against a page size of 50, which is why
the bug survived this long.

---

## A `QueryClientProvider` is required once a page uses queries (2026-11-07, master plan 7.155)

Migrating a page off hand-rolled fetch effects onto TanStack Query breaks its
existing tests in a way that looks unrelated to the change:

```
Error: No QueryClient set, use QueryClientProvider to set one
    at useQueryClient (.../QueryClientProvider.js:15:11)
    at MyBillingDetail (src/pages/customer/MyBillingDetail.tsx:258:14)
```

The render helper needs the provider, with retries off so a failing stub fails
fast instead of being retried three times:

```tsx
function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      {/* …router + routes… */}
    </QueryClientProvider>,
  )
  return { queryClient }
}
```

`BillingDetail.test.tsx` already followed this shape; `MyBillingDetail.test.tsx`
and `MyBillingDetailPaymentClaim.test.tsx` gained it in 7.155.

**Also stub every endpoint the page newly reads through a query.** An effect that
swallowed its own failure (`.catch(() => setX(null))`) becomes a query that
retries and logs, so `configApi.getConfig` and `paymentClaimApi.listForBilling`
both needed mocks they had not needed before.

### `npx tsc --noEmit` is not a typecheck in this repo

`frontend/tsconfig.json` is solution-style — `"files": []` plus references to
`tsconfig.app.json` and `tsconfig.node.json` — so a bare `tsc` resolves **zero
input files**, prints nothing and exits 0. That is indistinguishable from a
clean run and it checked nothing.

Use **`npm run typecheck`** (`tsc -b --noEmit`), which is also what
`frontend-ci.yml` runs. `tsc -b` is incremental, so pass `--force` when you need
certainty after a fix, and read the output rather than piping to `tail` and
checking `$?` — that reports `tail`'s status, not tsc's.

---

## `withQuery()` — the shared provider helper (2026-11-08, master plan 7.156)

`src/test/queryWrapper.tsx` exports `withQuery(children, client?)` and
`createTestQueryClient()`. Thirteen harnesses adopted it while completing 7.150;
use it for any page that reads through TanStack Query.

```tsx
function renderPage() {
  return render(
    withQuery(
      <MemoryRouter initialEntries={['/thing/1']}>
        <Routes>…</Routes>
      </MemoryRouter>,
    ),
  )
}
```

It composes with whatever providers a harness already has rather than replacing
them, which matters because the existing harnesses nest session, router and
top-bar providers in several different orders.

`retry: false` is deliberate. A stubbed endpoint that rejects would otherwise be
retried three times with backoff, turning a clear assertion failure into a
timeout.

**Also stub every endpoint a migrated page newly reads.** An effect that
swallowed its own failure (`.catch(() => setX([]))`) becomes a query that retries
and logs, so endpoints that previously needed no mock now do.

### Expect some assertions to need `find*` instead of `get*`

Where a page replaced one `Promise.all` with several independent queries, the
parts no longer land together. `WarehouseDashboard`'s stat labels can paint a
tick before their counts, so those assertions became `await screen.findByText(…)`.
This is a real property of the new code, not a flake to paper over — the labels
genuinely render first.

---

## Tenant isolation measured through the real credential (2026-11-08, migration 060)

`tests/tenant_isolation/test_rls_enforcement.py` previously proved the
*policies* worked, using a synthetic `probe_role` created by the fixture. That
says nothing about whether the application connects on a role those policies
apply to — and for most of this project's life it did not.

Three cases added under `TestTheRealApplicationCredentialIsSubjectToRls`, which
connect as `DATABASE_USER` itself:

| Test | Asserts |
|---|---|
| `test_it_sees_only_the_scoped_tenant` | exactly one tenant visible with `app.current_tenant_id` set |
| `test_an_unscoped_connection_sees_nothing` | no tenant set → 0 rows, i.e. fails closed |
| `test_it_cannot_run_ddl` | `CREATE TABLE` is refused — an app role able to alter the schema could drop its own constraints |

They **skip** unless `DATABASE_ADMIN_USER` is set, which is the signal that
`DATABASE_USER` has genuinely been repointed off the owner. CI sets both, so
these run there rather than skipping.

`TestLogisticsAppRoleCannotLogIn` was renamed to `TestLogisticsAppRole` and its
`test_the_role_exists_but_has_no_login` replaced. That assertion was correct
*between* migrations 059 and 060 and is deliberately inverted by 060; the
replacement asserts what actually matters — the role is neither superuser nor
`BYPASSRLS`, since `BYPASSRLS` overrides `FORCE ROW LEVEL SECURITY` and would
leave every policy inert while the catalog still looked correct.

**The fixtures now need the owner explicitly.** `_admin_conn()` resolves
`DATABASE_ADMIN_*` via `shared/db_credentials.py` instead of using
`DATABASE_USER`. Without that change six tests error with `new row violates
row-level security policy for table "warehouse"` — which is the switchover
working correctly, and useless for setting up a two-tenant fixture.

---

## e2e skips: 7 → 1 (2026-11-08)

A fresh `make stack` run now reports **1 skipped / 100 passed**, from 7 / 94.
The seven were not one problem, and the skip *messages* were actively
misleading — two of them named a fixture gap that did not exist.

### Two were races, not missing data

`customer-refund-request` skipped with "No billing records for the seeded
customer identity" while that identity demonstrably had two (checked against
`GET /v1/billing` directly rather than trusting the message). Its guard was:

```ts
test.skip((await card.count()) === 0, '…')
```

**`count()` has exactly the same flaw as the `isVisible()` guards 7.153 fixed**
— a single DOM read, here immediately after a navigation — and 7.153 converted
only the `isVisible()` ones. All **15** `count()`-based skip guards across the
suite are now `hasRows()`, which waits before deciding, so a skip means the data
is absent rather than merely late.

Worse, ten more one-shot `isVisible()` checks survived inside `if (...)` rather
than `test.skip(...)`, where the failure is **silent and more damaging**: the
step is simply not performed, the test continues, and something later fails for
an unrelated-looking reason. That is exactly how `claims-and-refunds`'s
accounts-review step came to be skipped, leaving the refund in `pending_review`
so the *next* guard reported "No pending_approval refund found". All ten are now
`actionAvailable()` or the new `becomesVisible()`.

One of them deserves special mention: `manifest-verify-and-advance.spec.ts`
carried a comment correctly describing the one-shot trap — *"isVisible() is a
one-shot check with no retry … give it the same chance to appear that an
assertion would"* — and then called `isVisible()` anyway. The right diagnosis
with the wrong code, so the bug it warned about was live.

### One was a spec targeting an ineligible record

`customer-refund-request` clicked `.first()` ACME billing card, which for the
seeded customer is a **fully paid** invoice. "Request refund" is gated on
`outstanding > 0 && !isPaid`, so that record can never offer the action. The
spec now filters to a card with an outstanding balance.

### Four were genuine seed gaps

`scripts/seed.py` gained `create_refund_request` and `create_release_note`, plus
fixture rows in `seed_tenant_a`:

| fixture | why |
|---|---|
| 1 `draft` packing list | bulk-submit filtered to Draft and found nothing (0 seeded) |
| 2 extra `pending_approval` lists | the bulk specs *consume* the one that existed, starving the next spec and the next run |
| 1 `pending_review` refund | the review/approve tests depended on an upstream spec creating one through the UI |
| 1 `active` 2-tag release note | split needs `active` (picked-up cannot split) **and** ≥2 tags (splitting moves one out) |

The release note has to sit on the billing the spec actually navigates to —
Ngozi Adeyemi / ACME001002 / INV-A-003. My first attempt put it on INV-A-001 and
the spec kept skipping: the fixture existed, just not where the spec looks.

`refund_request`'s CHECK-constrained columns are now documented on the helper,
because I got `customer_choice` wrong on the first try: it is
`immediate_refund` | `credit_next_shipment`, and `refund_type`
(`overpayment` | `cbm_correction` | `damage_or_loss`) is NOT NULL.

### The one that remains

`manifest-verify-and-advance.spec.ts:119` still skips in a full run while
**passing in isolation** immediately after `manifest-import`. The container and
its manifest demonstrably exist in the API at that point, so it is a
render/navigation race with a tail longer than the 7s guard, not a fixture gap.

Suspected cause, unconfirmed: `waitForTableSettled()` early-outs on
`(await page.locator('table').count()) === 0` — the same one-shot pattern, in the
**shared** helper, which would explain intermittency across unrelated specs. A
short bounded wait there was tried and **did not fix it**, so it was reverted
rather than kept as an unjustified change. Worth another look with a trace.

### Honest note on run-to-run variance

Across four fresh-stack runs during this work I saw `1 skipped / 100 passed`
three times and one run with an additional **failure** in
`billing-payment-and-release` that did not reproduce — in isolation on fresh
seed that whole file passes 3/3. Treat a single red run here as a flake to
re-run, not a verdict; and a single green run as weaker evidence than it looks.

## The last e2e skip: a correct guard on a precondition that never existed (2026-11-09)

The suite's one remaining skip —
`manifest-verify-and-advance.spec.ts` › "verifying a pending manifest updates
its status" — is fixed. **0 skipped / 101 passed** on a fresh stack.

### What it actually was

A `manifest` row is created in exactly one place: `_apply_approval_side_effects`
in `services/packing_list/service.py`, the only caller of `create_manifest`.
It runs when a **packing list is approved**.

Importing a forwarder manifest does *not* create a manifest. It creates the
container and a packing list. So the test waited for a row that nothing had
produced, and skipped on every clean serial run.

Its skip message said `run manifest-import.spec.ts first`. That spec **had** run
— immediately before, tests 41 and 42, both passing. The message named the wrong
fixture, which is why the skip survived an earlier attempt to fix it.

### How it was pinned down

A Playwright trace, read rather than reasoned about:

| evidence | value |
|---|---|
| `GET /v1/manifests` fired at | `23:39:22.169` → **200**, two rows, neither this container |
| the container's manifest row written at | `23:39:34.024` |
| gap | **11.9 s later**, by the *next test in the same file* |

That next test approves the packing list as its own setup — so it created the
very row its sibling had just given up waiting for.

### Four hypotheses that died on evidence

Recorded because each was plausible and each would have produced a wrong fix:

1. **Pagination** — 4 manifests against `limit = 50`, sorted `created_at DESC`;
   the row would have been *first*, not off-page.
2. **Tenant mismatch** — the dev shim sends the same Acme tenant the spec's API
   helpers use. (The `…011`/`…012` values in `LocalAuthProvider` are *user* ids.)
3. **Parallel-worker congestion against single-threaded Flask** — CI runs
   `workers: 1` and skips the identical test.
4. **`waitForTableSettled`'s one-shot `count()` early-out** — the inherited
   theory, and the reason a previous fix attempt failed and was reverted. The
   mechanism was never involved.

### The misleading "pass" that cost the most time

Running the file alone **passed**, which looked like proof the fixture was fine
and the problem was timing. It was not: the *previous* full run's second test had
left a manifest in the database. Isolation was exercising leftover state.

A test that passes in isolation and skips in a suite is not automatically a
flake. It can be a test whose precondition is supplied by whatever ran before
it — which is the same defect either way.

### The fix

The first test now approves the packing list over the API before navigating,
exactly as the second test already did. The file's own docstring said *"A test
should not depend on a sibling having actually run"* — that principle had been
applied to the second test and not the first.

The guard stays. It now means what it says: the **container** is missing, so
`manifest-import` genuinely did not run.

## The `billing-payment-and-release` flake: a third one-shot read (2026-11-11)

`billing-payment-and-release.spec.ts:42` ("recording a payment reduces the
outstanding balance") failed intermittently — once as a hard failure on
2026-11-09, then as `1 flaky` (failed, passed on retry) on 2026-11-10.

### Cause

```ts
const outstandingAfter = await outstandingCard.textContent()
expect(outstandingAfter).not.toBe(outstandingBefore)
```

`locator.textContent()` waits for the element to be **attached**, but does not
retry the **value**. The Outstanding card is attached the entire time, showing
the old figure — so the read could land in the window between the dialog closing
and the invalidated query committing its refetch, and compare the stale value
against itself.

Now a retrying assertion:

```ts
await expect(outstandingCard).not.toHaveText(outstandingBefore!, { timeout: 10_000 })
```

### The rule this should have produced two fixes ago

This is the **third** member of one family:

| fixed in | one-shot call |
|---|---|
| 7.153 | `isVisible()` |
| 7.160 | `count()` |
| 7.169 | `textContent()` |

Each time the lesson was recorded as "that particular helper does not retry",
which is why a third instance survived. The rule that actually generalises:

> **Assert with `expect(locator)`, which retries. Do not read a value into a
> variable and assert on the variable.**

`expect(locator).toHaveText / toHaveCount / toBeVisible` poll until the timeout.
`await locator.textContent()` / `.count()` / `.isVisible()` sample once, and any
assertion built on the sample inherits that.

### Two more `count()` instances, in a file 7.160 missed

`container-list.spec.ts` still had two — one in a `test.skip` guard, one in an
assertion. 7.160 converted fifteen call sites across ten files; this file was not
among them, so the sweep was incomplete and reported as complete.

A pre-existing unused import (`goToViaNav`) was removed from the same file. It
had survived because **`e2e/**` is in eslint's `ignores`**, so dead code there is
never reported — worth revisiting whether that ignore still earns its place.

### Verification

| run | state | result |
|---|---|---|
| 1 | fresh `reset_db` + `seed` — the condition CI uses | **101 passed, 0 skipped, 0 flaky** |
| 2 | run 1's mutated state | 95 passed, 6 skipped |
| 3 | run 2's mutated state | 95 passed, 6 skipped — identical |

All 6 skips on a dirty stack are the documented "already consumed by a previous
run" guards (release note generated, pickup recorded, drafts submitted, container
Sealed, note split) — verified by name, not assumed. `0 flaky` in all three.

**What this does not claim.** The flake was never reproduced locally; it appeared
twice in CI. The evidence here is a correct structural fix for a defect visible
in the code — `expect(locator)` polls, so the stale-read window no longer exists
— which is weaker than a reproduction, and is stated as such.

## Bulk-quantity entry (2026-11-12)

**Backend** — `tests/unit/test_packing_list.py`, 17 new cases in two classes.
`TestBulkQuantityExpansion` pins the correctness properties rather than the
mechanics:

- a quantity expands into that many rows
- every row gets its **own** carton tag (a shared tag would break release notes)
- CBM is **per package**, so `SUM(cbm)` bills every one — the reason for
  expanding at all
- the **minimum-CBM floor applies per package**, matching hand entry; a bulk row
  would have floored the line once
- `quantity` on the row is **left alone**, so `SUM(COALESCE(quantity, 1))`
  package counts read 100 and not 10,000
- batch refs: shared within a line, distinct between lines, absent for a single
  package, and preserved across an edit
- tag sequence is unbroken across mixed bulk and single lines

`TestBulkQuantitySafeguard` covers the model-level gate: `quantity > 1` without
`identical_confirmed` raises; the cap and its boundary; zero and negative; and
that ticking the box alone changes nothing.

**Frontend** — 6 cases in `CreatePackingList.test.tsx`: the input stays disabled
until affirmed, unticking resets the value, the preview states the CBM, the cap
clamps, saving a large quantity asks and can be cancelled without writing, and a
single-package list saves without interruption.

**Against a real database** — verified through the running API, not only in
unit tests: `quantity: 100` produced 100 rows with 100 unique tags
(`ACM-ACME002001-001 … -100`), one shared `batch_ref`, `quantity` left at 1, in
168 ms; `quantity: 500` in 229 ms; 501 and unconfirmed quantities both rejected
with 422; and a mixed list kept one unbroken tag sequence.

## Notification links, branding and channel config (2026-11-13)

`tests/unit/test_app_urls.py` (12) — absolute-URL resolution. The ones that
earn their keep are the refusals: nothing configured raises rather than
returning a relative URL, and a variable that is *set but relative* raises
naming that variable rather than falling through to another host. Plus the
override precedence (`invite_url` follows `CUSTOMER_PORTAL_BASE_URL`,
`activation_url` never does) and a check that both paths still match the
frontend routes in `shell/routes.tsx`, since a path mismatch renders the SPA's
not-found page and looks identical to a broken link.

`tests/unit/test_notification_email.py` (37) —

- **Branding**: `display_name` wins; falls back to the tenant row's
  `company_name`; blank strings are not "set"; the `"Logistics"` fallback is
  only reached with nothing at all. Producer side: the query selects
  `company_name`, does not overwrite `display_name`, and degrades to defaults
  rather than raising when the DB is unreachable.
- **Rendering**: the lead paragraph explains why the message arrived; links
  become a button *and* a pasteable URL; support contacts and footer appear only
  when published; plumbing keys (`name`, `company_name`) are not shown as rows;
  ZH renders Chinese copy.
- **Escaping**: a recipient name of `<script>x</script>` and a value of
  `"><b>hi</b>` come out escaped — these values come from imported manifests and
  went into the HTML raw.
- **Fallbacks**: an unresolved placeholder falls back to the generic lead rather
  than emailing a half-substituted sentence; a malformed override returns empty
  so the caller falls back to the default shell.
- **Config guards**: the placeholder sender is refused in production but allowed
  locally; `AFRICASTALKING_USERNAME == "sandbox"` is refused in production
  without touching the network; provider error bodies are stripped of
  phone-number-shaped digits and truncated.

`tests/unit/test_whatsapp_first.py::TestUnconfiguredWhatsAppIsNotReportedAsSent`
(3) — `send_whatsapp` returning `""` must log `failed` and trigger the SMS
fallback, not `log_sent` + `record_usage`; a real message id still records a
send; and a failing fallback does not raise, because an SQS retry would re-send
a message already known to be unsendable.

The existing invite tests in `test_tenant_management.py` were updated: they set
no base URL, so under the new behaviour nothing is sent — which is itself now
pinned by `test_no_base_url_sends_nothing_and_does_not_claim_it_did`, asserting
`sent_channel IS NULL` on the row so staff are not told a customer was
contacted.

## Audit Phase 2 tests (2026-11-15)

Backend 1850 passed (+264 over Phase 1), `tests/db/` 81 (+35), frontend 1017 (+30). What each group pins:

- **SEC-02** `tests/unit/test_auth.py::TestActiveUserCheck` / `TestActiveIdentityLookup`; `tests/db/test_access_revocation.py` issues a token for an active user, deactivates them through the service, and asks whether the very next request is served; includes an erased customer. A mutation check (switching the check off) fails exactly the three revocation tests.
- **SEC-05** `tests/unit/test_origin_guard.py`: look-alike origins (`app.shipx.co.evil.example`, userinfo trick, wrong port or scheme), missing and `null` origins, fail closed with nothing configured, no cookie on refusal, `text/plain` refused (415). `tests/browser.py` is what a browser sends; a global fixture trusts it.
- **SEC-04** `tests/db/test_registration_enumeration.py` runs two registrations through the real handler and SQL; `TestSelfRegisterResponsesAreIdentical` asserts identical status and body.
- **SEC-03** `tests/unit/test_rate_limit.py` (limiter, fail-open, every protected route, per-tenant isolation), `tests/unit/test_client_ip.py` (forged `X-Forwarded-For`, unconfigured proxies), `tests/unit/test_distributed_cache.py::TestRedisOutageIsFastNotSlow`, and **`tests/db/test_rate_limit_redis.py` against a real Redis** (atomicity under 8 threads, the window not sliding, a counter with no expiry being re-armed, a genuinely unreachable Redis).
- **SEC-01** `tests/unit/test_notification_consent.py` (including `TestEveryEventTypeIsClassified`, which scans the code and the template tables for event types and fails until each is classified), `tests/db/test_notification_consent.py`.
- **What mocks hid again.** A real Redis showed that every operation against an unreachable one took ~4 s (redis-py 8 retries); a real database showed `get_customer_by_email` selected only `id`, so the "you already have an account" email had no name; the real HTTP stack showed the local dev server dropped every response header except `Content-Type`.
- **Global fixtures** in `tests/conftest.py`: `_rate_limiter_off` (no test needs Redis), `_trusted_browser_origin`, `_active_user_check_stubbed` (opts out for `tests/db/`). A test that wants the real behaviour turns it on itself.
- **Redis in the DB suite:** the rate-limiter tests need `REDIS_HOST`; they skip without one locally, and fail when `CI` is set and none is provided.

## Audit Phase 3 tests (2026-11-16)

Frontend 1089 (+69), backend 1866 unit/integration (+11). `ErrorBoundary.test.tsx` (fallback, retry, reset on route change, logging without personal data, the quiet boundary), `returnPath.test.ts` (the open-redirect cases from the brief plus encoded variants) and the RoleGuard/LoginScreen return-path tests, `DisputeDetail.test.tsx` (list to detail to resolve in one flow through the real router), `MyReleaseNote.test.tsx`, `navConfig.test.ts` (Nigeria menu), and the header-search tests in `TopBar`/`StaffLayout`. `tests/db/test_dispute_detail.py` runs the two new SQL queries on real Postgres. **A test must register a stable `onSearch`**: a fresh function each render loops the layout (it hung the suite once). `App.test.tsx` no longer touches the network.

## Global search tests (2026-11-16)

Backend: `tests/unit/test_search.py` (89 with the infrastructure-contract tests): the role-to-kind map, the customer pin, phone patterns however typed, LIKE wildcards made literal, ranking and the 20-result cap, no internal fields in a result, a platform admin refused, and an **SQL inspection** of every query (tenant scope, the customer pin in SQL, erased customers excluded, the text only ever a bound parameter, LIKE escaped). The handler never logs the text. `tests/db/test_search.py` runs the same queries on real Postgres; **it has not been run** (Docker was unavailable), so run `make test-db` before relying on it. Frontend: `GlobalSearch.test.tsx` (debounce makes one request, keyboard, click, Escape, empty and error states, customer routes, Ctrl/Cmd+K, the phone-width toggle), `searchRoutes.test.ts` (every kind a role can find lands on a route that admits that role; the id is encoded), and the `StaffLayout`/`CustomerLayout`/`TopBar` tests for where the box appears. The route-table drift guard `tests/unit/test_infrastructure_contracts.py` covers the new service's Terraform and CI registration.

## List export tests (2026-11-16)

`tests/unit/test_list_exports.py` (81): the shared filter fragments pinned to exactly what the list queries produced before extraction (the golden master, plus a test that each of the four queries contains the shared clause), the export SQL (tenant scope, bound text, the limit plus one, an allowlisted sort), the writers (a name like `=HYPERLINK(...)` stays text in xlsx and csv, a negative amount is not mistaken for a formula, UTC timestamps, exact decimals, BOM and CRLF), the query model, the service (truncation refuses and uploads nothing, audit has no search text) and the handler (roles, forwarding, 422s, the single-invoice route not shadowed). Mutation-checked: removing the xlsx guard, the csv guard, the shared filter, the truncation check, the role check or the audit masking each fails a named test. `tests/db/test_list_exports.py` (42, **unrun**, no Docker) compares list and export row ids and order on Postgres, checks carryover, storage-fee and balance columns, and that no exported column is blank for every row. Frontend: `useListExport.test.tsx`, the Export blocks in `BillingList.test.tsx` and `ContainerList.test.tsx` (including the filters-at-the-moment-of-the-click regression, mutation-checked), and `client.test.ts` (filters forwarded; `format` wins). `tests/db/conftest.py` now clears `audit_log` in teardown.

## Phase 4 frontend tests (2026-11-16)

Frontend 165 files / 1,296 tests. New guards that fail on regression: `routes.test.tsx` (a page or layout imported statically, FE-02), `shell/dialogs.test.ts` (an `aria-modal` dialog without focus handling, FE-04; since 2026-11-17 also any native `window.confirm`/`alert`/`prompt`, UX-11), `lib/format.test.ts` (a page calling `toLocale*String` or slicing an ISO date, FE-03), `shell/noFetchInEffect.test.ts` (an effect that calls an API module, FE-05). Each was mutation-checked. Backend 2,162 unit/integration tests. **Unrun, written for a real database (no Docker in this session):** `tests/db/test_search.py`, `test_list_exports.py`, `test_paginated_lists.py`, `test_claim_read.py`, `test_pickup_code.py`, and migration 065.

## Owner decisions 2026-11-17: claim reason and the invoice-list export

- `tests/unit/test_claims.py`: `TestGetClaimForTheCustomer` (a customer gets `resolution.reason` only for `no_action`; staff always; the approver never), `TestResolvingAgainstTheCustomerNeedsAReason` (422 on a blank reason for `no_action`; other outcomes unchanged).
- `tests/unit/test_refunds.py::TestGetRefund`: the customer view of a refund (their own reason only, the rejection reason always, no approval level, debt-check notes or threshold). Mutation-checked: returning the reason unconditionally fails two tests.
- `tests/unit/test_list_exports.py`: `GET /v1/billing/export` is the tenant admin's; Nigeria and China staff, warehouse, customer and platform admin are 403.
- `tests/db/test_claim_read.py`: one more case (the outcome query returns the reason). **Unrun**: no Docker.
- Frontend: `MyClaimDetail.test.tsx` (the Why row appears only with a reason), `ClaimDetail.test.tsx` (the reason field says whether the customer will read it).

## BE-07 — invoice totals and credits (2026-11-17)

- `tests/unit/test_invoice_credits.py` (31): `_credits_to_apply` (capped at what is due, oldest first, approved amount, earlier use counted), generation with credits (the brief's case: ₦50,000 credit on a ₦20,000 charge gives a zero `paid` invoice and leaves ₦30,000), the credit write's SQL (adds instead of completing, optimistic guard, tenant scoped, `RETURNING`), `adjust_billing`'s zero floor, `new_overpayment` past zero, and the invoice showing the credit. Mutation-checked: nine protections removed one at a time, each caught.
- `tests/db/test_invoice_credits.py` (10): the same against a real database, including the CHECK refusing a negative total. **Unrun**: no Docker.
- Frontend: `RefundDetail.test.tsx` ("Credit used ₦X of ₦Y").

## BE-08 — Paystack currency (2026-11-17)

`tests/unit/test_payment_webhook.py`: `TestPaystackChargeAmount` (only a positive naira amount; other currencies, no currency, zero, negative, NaN, Infinity and malformed amounts refused; the log line does not echo the payload), `TestExtractPaystackPaymentCurrency`, and `TestASignedEventInAnotherCurrencyDoesNotChangeTheInvoice` (the brief's acceptance test: a correctly signed USD `charge.success` through `_webhook_routes` records no payment; the same event in NGN does). `tests/unit/test_payment_release.py`: the verify path refuses the same charges (422 `BR-PAY-VERIFY-002`). Mutation-checked: 5 protections, each caught.

## BE-09 — no EventBridge rule feeds a notification queue (2026-11-17)

`tests/unit/test_infrastructure_contracts.py::TestNoEventGoesToANotificationQueue` (4): the EventBridge module targets only the metering queue, has no routing-rule list, does not grant EventBridge send on every queue, and `scripts/bootstrap_local.sh` creates only `route-metering`. Checked against the files from before the change: 4 of 4 fail there. The notification consumer tests (`test_notifications.py` and friends) still pass.

## BE-10 — offboarding export (2026-11-17)

- `tests/unit/test_tenant_data.py` (60): parses every migration's `upgrade()` (CREATE TABLE, ALTER TABLE … ADD COLUMN / FOREIGN KEY, DROP TABLE) and checks that every table is in `TENANT_TABLES` or `NOT_TENANT_DATA`, that tables read through a parent have that key, that the order never breaks a foreign key on delete, that omitted and decrypted columns exist, and the SQL shapes. Guarded itself: it asserts the parser sees the core tables, later-added columns and more than 100 foreign keys.
- `tests/unit/test_offboarding_export.py` (25): archive contents (every table, manifest, exact values, secrets and hashes left out, encrypted fields decrypted, decryption failure fails the export), job outcomes (completed, cancelled for a reactivated tenant, failed by type only with no personal data in the log), the loop and time budget, the record's SQL.
- `tests/unit/test_data_cleanup.py` (11): refusal without an export (and only one since the latest offboarding), children-first deletes in one transaction, platform records cleared before the tenant row, storage first and a storage failure deleting nothing, Cognito after commit.
- `tests/unit/test_tenant_offboarding_export.py` (29): offboarding queues in the same transaction, reactivation cancels, status rules, queue rules, the link (five minutes, attachment, audited, refused without the audit record, never signed outside the tenant's export folder), routes (platform admin only, UUID check).
- Mutation-checked: 12 protections across the four files, each caught. Note: `scratchpad/mutate.py` now deletes the module's `.pyc` before each run, because a same-size edit made within one second kept the old bytecode valid and let one mutant look like it survived.
- Frontend: `PlatformTenantDetail.test.tsx` (8, new: the page had no test): export card states, download through a fresh link, queue, no card for an active tenant, and the three tabs reading through hooks. `shell/noFetchInEffect.test.ts` now recognises an API object imported under another name (it missed `platformApi as platformExtras`).

## OPS-03 — coverage floors and the untested-pages ratchet (2026-11-17)

- `scripts/check_coverage.py` + `[tool.shipx.coverage-floors]` in `pyproject.toml`; CI step "Enforce coverage floors". Tests: `tests/unit/test_check_coverage.py` (7: at the floor passes, below fails, a floored directory with nothing measured fails, a `shared/` file with a similar name does not count toward the service, the raise hint, the floors exist, CI runs the check after the unit tests).
- New frontend tests for money-moving pages that had none: `pages/customer/RefundRequest.test.tsx` (4: no zero amount; the request body, payout choice and return to the invoice; **a retry reuses the idempotency key**, so a failed-then-retried submit cannot file two refunds; the credit wording), `pages/customer/MyBilling.test.tsx` (4), `pages/nigeria/CarryoverLedger.test.tsx` (6: the outstanding total excludes applied entries; only tenant admins exempt, only outstanding entries; the exemption sends the reason; a refused exemption keeps the dialog open).
- `src/pages/untestedPages.test.ts`: the ratchet described in `18_cicd_pipeline.md`.

## OPS-04 — failure counters and alarms (2026-11-17)

`tests/unit/test_failure_metrics.py` (23): the metric line, written through the production `StructuredFormatter`, is valid Embedded Metric Format (namespace, dimensions, metric names as top-level keys, integer timestamp); outcomes carry attempts and failures; counted even with the root log level at ERROR; only the fixed operation names become metrics; counting never raises; and each catch site counts (audit, platform audit, notification enqueue, invoice generation but not a skipped invoice, both send outcomes, a failed tenant step in each of six scheduled jobs). Mutation-checked: 7 protections, each caught. `test_infrastructure_contracts.py::TestFailureAlarmsMatchTheCounters` (3): every operation an AWS or Azure alarm names is one the code counts, and the namespaces agree. **Not verified:** an alarm firing in a deployed environment (the brief's gate).

## Real-database run, 2026-11-17

Docker Desktop had stopped because the disk was full ("no space left on device" in its backend log); after space was freed it started. Migrations 065–067 were applied to the local dev database (`make migrate`, data kept; `make stack` was not used because it drops the database). `make test-db`: **183 passed**. Every database test written while Docker was down now runs: `test_search.py`, `test_list_exports.py`, `test_paginated_lists.py`, `test_claim_read.py`, `test_pickup_code.py`, `test_invoice_credits.py`, and the new `test_offboarding_lifecycle.py` (2: offboard, export to Moto S3, read back, then the cleanup deletes everything against real foreign keys; mutation-checked three ways).

Found by running them: **a real bug** (invoice generation set a used credit to `completed`, which `refund_request` does not allow, so every invoice that used a credit failed; fixed, `processed`), and two fixture mistakes in `test_claim_read.py` (approval level `admin`, a claim without `reference`).

## Upload confirmation (2026-11-19)

- `tests/unit/test_upload_confirmation.py` (15): for each of claim evidence, manifest evidence and container documents, a file over the limit is deleted with its row; a confirmed file records its stored size; a missing upload keeps the row hidden; confirming twice reads storage once; a customer can neither upload to nor confirm on another customer's claim (mutation-checked: dropping the ownership check fails both); each confirm path reaches its confirm function, not the presign route.
- `tests/unit/test_uploads.py`: `confirm_stored_upload` (size, missing, over and exactly at the limit); two uploads of one name get different keys. `test_storage_provider.py` / `test_azure_blob_provider.py`: `delete_object`. Key assertions in `test_safe_filename.py` and `test_manifest.py` now expect the `{hex}-name` form.
- `tests/db/test_upload_confirmation.py` (7, real database): unconfirmed rows are not listed or downloadable, confirming keeps the first time, the refusal path never deletes a confirmed row, another tenant cannot confirm or delete a container document (RLS). `test_claim_read.py`'s fixture evidence is now confirmed. Full `make test-db`: 195 passed.
- Frontend: `src/hooks/useFileUpload.test.ts` (4, fake XHR): confirm runs after the PUT, done only after it; its refusal is the message; a failed PUT is not confirmed. `ContainerDetail.test.tsx`: confirm after upload, and a confirm refusal shown inside the dialog.
- End to end against a second API server on :3010 with local Moto storage (which, like Azure, does not enforce the signed length): a 6 MB body declared as 4 bytes was stored, then refused and deleted at confirm.

## Tracking events export and Lambda package layout (2026-11-19)

- `tests/unit/test_list_exports.py` `TestContainerEventExport` (6) and `TestContainerEventExportRoute` (7): csv and xlsx content with readable statuses and roles, a formula in a note neutralised, an event with no actor, audit on the container, 404 before any upload; routing to excel, the four reading roles allowed, a customer refused, PDF refused. Live on :3010: csv/xlsx downloaded, PDF 422.
- `tests/unit/test_infrastructure_contracts.py` `TestLambdaPackageLayout` (10): see `18_cicd_pipeline.md` "Lambda zips carry the `services` package".
- Frontend: `ContainerDetail.test.tsx` tracking export (2): the button exports xlsx; a failed export is shown.

## Cancelling an invoice gives back credit and carryover (2026-11-19)

- `tests/unit/test_invoice_credits.py`: each credit used is recorded against the invoice; `TestCancelGivesBackWhatTheInvoiceTook` (4, fake cursor) pins the reversal SQL, the carryover reopening, nothing written for an invoice no longer unpaid, and rollback when a credit cannot be returned. `test_billing.py` `TestCancelBilling`: the response and audit report what was given back; an older invoice with unrecorded credit is refused `CREDIT_NOT_TRACEABLE`. An existing assertion that matched `INSERT INTO billing` as a prefix (and so also the new ledger insert) now matches `INSERT INTO billing (`.
- `tests/db/test_invoice_credits.py` `TestCancelGivesBackWhatTheInvoiceTook` (5, real database): a used-up credit comes back and the container can be invoiced again with it; a credit shared by two invoices gets back only the cancelled one's part; a carried-over balance is outstanding again; a paid invoice is not cancelled and nothing is returned; another tenant sees no applications. `conftest.py` cleanup deletes `billing_credit_application` first.
- Frontend: `CancelBillingModal.test.tsx` (2).

## No payment-due message for a ₦0 invoice (2026-11-19)

`tests/unit/test_billing.py::TestHandlePaymentDueNotification::test_an_invoice_the_credit_covered_sends_no_payment_due_message`: credit larger than the charge → no `enqueue_notifications`, one bell saying "nothing to pay". Mutation-checked (removing the guard fails it).

## Refund bank details and encrypted column widths (2026-11-19)

- `tests/unit/test_refund_bank_details.py` (15): required for a bank refund, refused for a credit, 10 digits; encrypted before the write; claim refunds write none; staff see the account, a customer the masked number; the audit entry is masked.
- `tests/db/test_encrypted_columns.py` (2, real database): a 600-character ciphertext stores in the refund account columns; the three encrypted columns are TEXT.
- Frontend: see `frontend/07_domain_modules.md`.

## Paging past empty sort values (2026-11-19)

`tests/unit/test_pagination_walk.py::TestEmptySortValues` (6): a joined list sorted by a column with eight empty values, walked page by page in both directions, equals the one-shot ordering with nothing repeated or skipped, empty values last, and the cursor marks an empty value. Mutation-checked against the previous `shared/pagination.py` (all 6 fail). Three SQL-text assertions updated for `NULLS LAST`. `make test-db`: 202 passed.

## Reports page export (2026-11-20)

- `tests/unit/test_report_export.py` (19): the shared per-container query binds the period and limit (a hostile date never reaches the SQL) and the report page takes its top 200 from it; `ReportExportQuery` refuses pdf and bad dates; the service asks for one row more than the limit, refuses past 10,000 with "Narrow the period", writes the page's columns and exact figures in csv, and audits the period; the handler is the tenant admin's (five other roles 403), forwards period and format, 422 on bad input, and is not taken by the single-invoice export route; `resolve_service` sends it to excel.
- `tests/db/test_list_exports.py::TestReportExportEndToEnd` (2, real Postgres): invoices summed per container, ranked by billed, every container exported, the page's list in the same order; the period bounds the rows.
- Frontend `TenantReports.test.tsx` (+4): one Export, beside the table, none in the top bar; Excel by default for the whole period; the period on screen at the click, CSV when chosen; a refusal shown as a banner; the note when the table is only the top 200.

## One page header (FD-14, 2026-11-20)

- `frontend/src/pages/pageHeader.test.ts` (241): every routed page inside the layouts (found from the area chunks in `shell/areas/`) is titled by `PageHeader` or `ResultScreen`; no page inside the layouts writes an `<h1>`; nothing uses the removed top-bar slot. Mutation-checked: an `<h1>` put back on the refunds list fails two cases.
- `shell/PageHeader.test.tsx` (7): one `<h1>`; meta facts joined by middle dots with empty ones dropped; a one-sentence meta; action order (secondaries, primary, overflow); the overflow menu runs its action; no action row when there are none; a reference in the title kept whole.
- `design/components/MenuButton.test.tsx` (6): named button with `aria-haspopup`/`aria-expanded`, focus on the first item; choosing runs the action, closes and refocuses the button; arrow keys wrap, End, Escape; click outside closes; nothing rendered with no items; a destructive item disabled in a read-only session.
- `shell/TopBar.test.tsx`, `shell/StaffLayout.test.tsx`: the top bar has no heading, breadcrumb or page actions; the layout adds no `<h1>` and puts the breadcrumb at the top of `main`, ahead of the page, before the page has loaded.
- Page tests updated for the record titles ("Container MSCU1234567", "Invoice …", "Damage claim DC-…") and for actions now in the overflow menu (Apply carryover, Split note). `TopBarTestWrapper` and the per-file `TopBarContext` fixtures were deleted: actions render in the page now.

## Tab titles (FD-48, 2026-11-20)

- `frontend/src/shell/documentTitle.test.tsx` (9): tab title order (record, parents, tenant), the route's name before a record loads, top-level and public titles, a distinct title for every staff, customer and shell-less route, sentence-case route titles, `useDocumentTitle` sets `document.title`, and focus moves to the new page's heading after a navigation but not on first load. Mutation-checked (two staff pages given one title fail).

## Heading structure (FD-49, 2026-11-20)

- `frontend/scripts/headings.mjs` (route audit, local stack): one non-empty `<h1>` per route and no skipped levels, all 78 routes passing; proved with `HEADINGS_INJECT='<h3>…</h3>'` (every injected page fails). The unit suite needed no changes: page tests query headings by name, not level.

## Not-found page (FD-55, 2026-11-20)

- `frontend/src/shell/routes.test.tsx` (+3, replacing one): a signed-in staff user and a customer see "Page not found" inside their layout, with "Go to your home page" and the nearest list, tab "Page not found · ShipX"; a signed-out visitor gets the bare page with "Sign in". `shell/nearestList.test.ts` (3): closest openable list, skips one the role cannot open, none when it is home or there is none.

## Shell notices (FD-16, 2026-11-20)

- `frontend/src/shell/ShellNotice.test.tsx` (7): the plan notice is one line with a "View plan" link for the tenant admin, hidden from other staff, warns from 80%, stays dismissed for the session, returns when a warning becomes a reached limit; the announcement shows first and the plan notice after it is dismissed; nothing in the content column during impersonation.

## The menu (FD-15, 2026-11-20)

- `frontend/src/shell/navConfig.test.ts` (+20): for every role, at most one item lit on every route it can open; the deepest item wins (`/claims/missing-items`, `/packing-lists/new`, `/billing/disputes/:id`); no two items share an icon; sentence case and no create pages; the tenant admin's groups. `TopBar.test.tsx` (+2) account menu; `Sidebar.test.tsx`, `AppSidebar.test.tsx`, `StaffLayout.test.tsx` updated (no sidebar sign-out; role switch through the account menu).

## The staff layout on a phone (FD-35, 2026-11-20)

- `frontend/src/design/breakpoints.test.ts` (2): every `@media` and `@container sxapp` rule uses 600, 860 or 1200 px. Proved with a 640 px rule.
- `frontend/scripts/mobile-audit.mjs` (route audit): also fails a page whose header starts more than 140 px from the top at phone widths.

## Names and precision (FD-17, 2026-11-20)

- `tests/db/test_refund_read.py` (3, real Postgres): the refund detail read joins the customer's name, invoice number and claim reference; absent links read as null; another tenant cannot read it.
- `frontend/src/lib/format.test.ts` (+5): `formatKg`, grouped `formatCbm`, `plural`; guards against CBM or weight rounded by hand and against "(s)" plurals (each proved by reintroducing one). `design/components/Kvp.test.tsx` (+2): optional rows. Page tests updated for the new precision ("68.400", "412.0 kg", "+1.7").

## Chart colours (FD-52, 2026-11-20)

- `frontend/src/design/statusRegistry.test.ts` (+2): a status series takes its badge's colour, "Released, balance owed" is amber not purple, two of one colour stay apart; the neutral series colour.

## One list layout (FD-18, 2026-11-20)

- `frontend/src/pages/listPages.test.ts` (19): every staff list page uses `ListPage` and `FilterBar` and builds no stats row or filter card of its own. `shell/ListPage.test.tsx` (6): layout order, more than four stats reported, a stat as a toggle, the filter bar's fixed order and landmark, More filters and clear-all.
- `tests/db/test_overdue_filter.py` (2, real Postgres): `overdue` lists exactly what the Overdue stat counts. Unit: `overdue_condition` and the `overdue` parameter in the handler and the export query.
- Page tests: chips are found inside the filter bar (a stat and a chip can now both say "Unpaid"); "Filters" is "More filters"; new tests for the Overdue and Outstanding stats and a release-note stat as a filter.

## One detail layout (FD-19, 2026-11-21)

- `frontend/src/pages/detailPages.test.ts` (16): every record page uses `DetailPage`; both invoices use `InvoiceBreakdown`. `shell/DetailPage.test.tsx` (2): layout order, the summary as a complementary region, a section named by its heading with the heading inside its card. `pages/shared/InvoiceBreakdown.test.tsx` (3): rows and figures, optional rows, the last-known-rate note. `ContainerDetail.test.tsx`: the container type is stated once (it asserted it appeared twice).

## Next steps (FD-23, 2026-11-21)

- `frontend/src/design/nextAction.test.ts` (32): each status's next step, none for finished records, every registry status covered. `BillingDetail.test.tsx` (+2): owed → Record payment, paid → Generate release note. Page tests renamed for the new labels.

## Destructive actions (FD-24, 2026-11-21)

- `design/components/ConfirmDialog.test.tsx` (3), `pages/destructiveActions.test.ts` (every page: destructive buttons styled as danger). Page tests updated: Reject from the overflow menu (packing list, refund), withdrawing an announcement asks first.

## Create packing list prerequisites and tab draft (FD-25, 2026-11-21)

- `hooks/useTabDraft.test.tsx` (4): kept per tenant and user, nothing stored for an untouched form or when disabled, clear wins over a pending write.
- `CreatePackingList.test.tsx` (+6): the no-container callout (ask the China office without a session; a "Create a container" link with `return` for China office staff), no callout when one is loading, the draft restored on reopening, nothing stored for an untouched form, Start over.
- `CreateContainer.test.tsx` (+2): goes back to `return` after creating; ignores a `return` that leaves the app.
- `test/setup.ts` clears `sessionStorage` before every test, so one test's draft never pre-fills the next.

## Warehouse counter (FD-26, 2026-11-21)

- `WarehouseDashboard.test.tsx` (+4, 2 updated): the reference field is focused on arrival; a full pickup by keyboard only (scan + Enter, code + Enter, focus back on the empty field with the toast shown); Look up with nothing entered explains rather than being disabled; no chip on a note that is not urgent; the title is "Pickups"; the urgent chip reads "Waiting 24h+".

## Customer shipments wording (FD-27, 2026-11-21)

- `pages/customer/shipmentStage.test.ts` (22): the stage of every container status; the by-stage summary; the arrival label for each status (expected, delayed with a past date, arrived from `arrived` onwards, nothing without a date).
- `MyShipments.test.tsx` (+6): "3 in transit, 2 ready for pickup"; Delayed / Arrived / Expected arrival on the card; the card opens the shipment through one link with no button; total in ink and only the owed amount red. `MyShipmentDetail.test.tsx`: cartons asserted as rows.

## Public tracking page (FD-28, 2026-11-21)

- `PublicTrack.test.tsx` (new, 5): ShipX header and footer before a lookup; the company's name and colour after one (the `--color-primary` override on the theme wrapper); ShipX colours when the company has none; the shared stepper, the latest update and the sign-in link; Enter submits.
- `tests/unit/test_tracking.py` (+6): `brand_color` returned only as a plain `#rrggbb` (named colours, short hex, a value carrying extra CSS and non-strings are dropped).

## Tenant logo (FD-29, 2026-11-21)

- `tests/unit/test_tenant_logo.py` (new, 20): the policy (PNG/JPEG/WebP accepted; SVG, PDF, HTML refused; over 5 MB refused (1 MB until 2026-11-24)); presign under `{tenant}/branding/logo/`; set stores the key, keeps the rest, returns a link not the key, audits, deletes the replaced file; set refuses another tenant's key, a non-logo key, a path that walks out, a nested key, an upload that never landed, and deletes an oversize one; remove drops the key and deletes the file; readers get a link and a foreign key is never signed; a branding save keeps the stored logo and ignores one sent by the client.
- `CompanySettings.test.tsx` (+5): no forward-looking copy; upload to storage then set; SVG and over-5 MB refused before sending; the uploaded logo shows and Remove confirms first; a branding save never sends `logo_url`.
- Verified live against a second local API on :3011 (2026-11-21): presign, PUT to Moto S3, set, fetch through `logo_url`, a branding save keeping the logo, staff 403, foreign key 422, remove.

## Sign-up entry points (FD-30, 2026-11-21)

- `pages/marketing/LandingPage.test.tsx` (new, 3): no link to `/register`; every "Request access" goes to `/get-started`; no "free trial", "30-day" or "no card required" copy. Off the untested-pages list.
- `RegisterScreen.test.tsx` (rewritten chooser tests, +4): bare `/register` explains the company link with no "Which are you?"; the footer's Request access reaches `/get-started`; every channel starts unticked; nothing ticked sends `[]`, one ticked sends exactly that one.

## Failed loads (FD-53, 2026-11-21)

- `ActivityFeed.test.tsx` (+1): a failed request shows "Couldn't load activity", not the empty state, and Retry loads the entries. `StaffNotificationPanel.test.tsx` (+1): a failed list is not "No notifications yet.". `pages/customer/ReleaseNoteCard.test.tsx` (new, 2): nothing shown with no note; a failed load shows an error with a retry.

## Unsaved changes (FD-54, 2026-11-21)

- `shell/UnsavedChangesGuard.test.tsx` (new, 7, under `createMemoryRouter`): an untouched form leaves freely; unsaved input asks, Keep editing keeps it, Leave goes on; Back asks; an allowed destination does not; the tab-close prompt only while dirty; without a data router, the tab-close prompt only.
- `CreatePackingList.test.tsx` (+2): leaving a half-filled wizard asks ("It stays in this tab") and the input is restored on return; an untouched wizard leaves without asking. `hooks/useTabDraft.test.tsx` (+3): a pending write is flushed on unmount and on `pagehide`; a cleared draft is not brought back.
- Verified live (2026-11-21): the sidebar and in-app Back prompt on Company settings with an edit, Keep editing keeps it, reload gets the browser prompt; `scripts/headings.mjs` passes on every route under the data router.

## Design step 4 gate: every role's main flow by primary actions (2026-11-21)

- `frontend/e2e/flows/primary-actions.spec.ts` (local-stack, serial, 6): China office creates a packing list and submits it (through the wizard's "Create a container" round trip when none is loading); tenant admin approves it from the header primary; Nigeria office records a payment from the invoice's header primary; warehouse attendant scans a release note and records the pickup with the keyboard only; customer pays from the invoice's "Pay ₦…" primary (Paystack's `initialize` stubbed, since checkout leaves the app); platform admin onboards a tenant. Only the page header's primary (`[data-sticky-action]`), or a form's or dialog's single primary, is pressed. Run: `PW_E2E=local-stack npx playwright test e2e/flows/primary-actions.spec.ts --project=local-stack`. **All 6 passed 2026-11-21.** Each run creates a container (when none is loading), a packing list, a ₦1,000 payment, a pickup and a tenant in the local data; contacts it types are example.com. The warehouse flow skips once no active release note is left.

## Documents (FD-39 to FD-42, FD-44, 2026-11-21)

- `tests/unit/test_pdf_documents.py` (new, 44; replaces `test_export_release_note_pdf.py` and `test_export_receipt_pdf.py`): formats as in the app (₦, CBM 3 dp, kg 1 dp, half-up, Lagos dates); markup escaping and Chinese runs; the fonts cover ₦ and Chinese; brand fields and the green default; an unreadable logo falls back to initials; no table cell wider than its column; every document rendered with 40-character tags, 60 items and Chinese text and read back with pypdf: "Page n of N" on every page, title and author set, only the embedded Noto fonts, the content list per document, no column names or raw values; the QR payload is the bare reference; the new routes, roles and customer ownership; `?format=pdf` refused on the data exports; the logo read only from the tenant's prefix; download filenames. Dev dependency `pypdf==5.4.0`.
- The release note's QR code was decoded from a rendered page with OpenCV (one-off check, 2026-11-21): `ACM-RN-20261121-0001`.
- Frontend: `api/client.test.ts` (pdf tab opened before the request, sent to the link, closed on failure, current-tab fallback when blocked), `lib/documents.test.ts` (3), `MyBillingDetail.test.tsx` (invoice PDF, not the export; failure names itself). e2e `release-note-migration-fields.spec.ts`: Print opens the PDF in a new tab (was: the print page).

## Receipts (FD-43, 2026-11-21)

- `pages/nigeria/billingDetail/Breakdown.test.tsx` (new, 2): a receipt per payment, named by amount and date, opening that payment's receipt; a failure names itself. `PaymentSuccess.test.tsx` (+2): the receipt of the payment just confirmed (matched by reference); no button when it is not on the invoice yet. `design/toastRules.test.ts` reads `…Pdf` API methods as reads.

## Logo limit raised to 5 MB (2026-11-24)

- `test_tenant_logo.py`: over 5 MB refused, exactly 5 MB accepted, a 6 MB stored file deleted and refused. `CompanySettings.test.tsx`: a file over 5 MB is refused in the browser with "The limit is 5 MB.".

## Platform admin audit Phase 0 (2026-11-28)

- `tests/unit/test_platform_admin_phase0.py`: the `MAINTENANCE_MODE` 503 (PA-01); tenant list paging, filters, total count and literal wildcard search (PA-02); staff-only seat counts in the list, dashboard and metering (PA-03); a missing or blank offboarding reason refused and a valid one passed through (PA-04); tenant names joined onto audit rows; metering's dashboard path now 404 (PA-10).
- `tests/unit/test_platform_audit_actions.py`: every action the code writes is in `PlatformAuditAction`, every listed action is written somewhere, and the console offers exactly that list (PA-05).
- `tests/unit/test_data_cleanup.py`: the cleanup anonymises platform audit rows through migration 075's function and never issues `UPDATE platform_audit_log` (PA-07).
- `tests/unit/test_platform_admin_phase1.py` (Phase 1a, 88 tests; +2 on 2026-12-07 — an Entra step-up that does not verify logs why and never mentions a password; one made with another account says so): the role matrix; every platform route's permission and a finance/support caller refused; writes outside the console; the directory lookup (active, invited, disabled, seeded invite by email, bootstrap owner under an advisory lock, stranger refused, outage → 503, cache); step-up tokens (missing, another admin's, expired, an impersonation token) and verification (local password only in local/test, Cognito password then TOTP with the tokens revoked, a sign-in naming someone else, lockout counting, Entra freshness); each dangerous route refused without step-up; approvals (waits for another admin, requester not counted, duplicate refused, sole-admin confirmation, 24-hour schedule, immediate maintenance, no executor yet); deciding (no self-approval, runs as the requester, not twice, tampered payload not run, failure recorded, expiry, reject, cancel rights); the scheduled run; which settings changes are protected; the directory service (invite, duplicate, self-change, last owner, disable); audit rows with before/after and request id, and actor names.
- `tests/conftest.py` stubs `shared.auth._resolve_platform_caller` as an owner for every non-`tests/db/` suite, and the platform fixtures carry `platform_role="owner"`.
- `tests/unit/test_platform_admin_phase1b.py` (Phase 1b, 32 tests): platform-pool recognition by issuer; MFA from `amr`/`acrs` on Entra; the claims mapper; `PLATFORM_MFA_REQUIRED` refusing a tenant-pool platform admin and passing a platform-pool one (and never asking tenant users); `auth_verify`'s platform-pool fallback; the platform identity provider; disabling across both pools; step-up through the platform client; the session pool cookie for session, refresh and logout; the Entra step-up authorize URL (`prompt=login`, `max_age=0`, `su.` state) and a callback that sets no session cookie; the move-to-platform-pool script. Frontend: `auth/CognitoClient.mfa.test.ts`, `pages/auth/LoginScreen.platform.test.tsx`, `pages/auth/AuthCallback.stepup.test.tsx`, `shell/StepUpHost.entra.test.tsx`.
- `tests/unit/test_platform_admin_phase1c.py` (Phase 1c, 24 tests): counting a job's result; a run opened and closed with its counts, a failure keeping only the exception class (no message, so no customer detail), a tracking outage leaving the job alone, and every job in `run.JOBS` wrapped under its own name; tenant metrics read in the tenant's scope with UTC day bounds and the staff-seat rule, an idempotent upsert, one tenant's failure not stopping the rest, the hourly days, backfill order, pruning, which tenants are tracked; the usage job calling the refresh and prune; the backfill script's bounds. Frontend: `AppSidebar.test.tsx` checks the platform areas, the hidden unbuilt ones, and Plans lit on its own page.
- `tests/unit/test_platform_admin_phase2b.py` (Phase 2b, 58 tests): the request models; suspending now and scheduled, the one-minute threshold, the 90-day limit, a second open suspension refused, notices naming the category and never the reason, the primary contact skipped in admin emails, notices off; cancel and lift; offboarding closing what is open; `apply_due` applying, cancelling for a tenant no longer active, skipping one already claimed, counting a failure and carrying on; the 15-minute job's counts; notes (author recorded, no text audited, pin by anyone with support, reword and delete by author or owner only); contacts (primary unmarked first, only sent fields set, clearing the last channel refused, no PII audited); the summary (header, primary contact fallback, open issues order, an offboarded tenant without its export, live sessions); route permissions, malformed ids 404 before any query, the suspend route's fields and step-up; the tenant-admin lookup's join.
- `tests/db/test_tenant_support_tables.py` (Phase 2b, real database): RLS hides all three tables from the tenant; `DELETE` on `tenant_suspension` denied; schedule → not yet due → applied → lifted; a cancelled schedule never applies; one primary contact; `active_tenant_admins` finds an admin by extra role in both scopes. Checked on a fresh database migrated 001 → 084.
- Frontend (Phase 2b): `PlatformTenantDetail.test.tsx` (header health and primary contact, scheduled-suspension banner and cancel, suspending with a category, the page standing when the summary fails), `tenant360/SuspendTenantModal.test.tsx` (reason required and internal, now, grace period with notices off, a date at 09:00 UTC within 90 days), `tenant360/OverviewTab.test.tsx`, `tenant360/SupportTab.test.tsx` (notes, pins, delete rights, read-only without support, contacts add / edit sends only changes / remove, live sessions).
- `tests/unit/test_platform_admin_phase2c.py` (Phase 2c, 43 tests): the recovery and transfer request bodies; each recovery action runs the tenant-side function with no actor id and `actor_role="platform_admin"` and writes its platform audit row with the reason; non-admins, offboarded tenants and a failed identity-provider call are refused or record nothing; a suspended tenant can be recovered; the transfer goes to `admin_transfer` approval with the people in the payload and nothing changed yet; people who cannot take part are refused at once; the executor grants before it deactivates or removes the role, keeps the previous admin's other roles, skips the grant for someone already an admin, re-checks the people when it runs and records roles before and after with no contact details; route permissions (support for recovery, tenant_lifecycle for transfer), step-up, 422 before step-up on a missing reason, 404 for unknown verbs and bad ids, 202 vs 200.
- `tests/db/test_admin_transfer.py` (Phase 2c, real database): the transfer as the app role — roles and primary role written, the previous admin deactivated, the tenant's `audit_log` rows with a NULL actor and `platform_admin`, the `TENANT_ADMIN_TRANSFERRED` row; and the last-admin guard still refusing under a platform actor.
- Frontend (Phase 2c): `tenant360/UsersTab.test.tsx` (staff only, recovery on admin rows only, a reset with a reason, permissions hide the actions, nothing on an offboarded tenant, a transfer forcing deactivation of an admin with no other role, adding an admin without replacing anyone).
- `tests/unit/test_platform_admin_phase3a.py` (Phase 3a, 69 tests): the job catalogue matches `run.py`, the AWS Lambda configs and rules, the Azure schedules and the deploy workflow (`webhook_retry` and `scheduled_reports` had none); a manual run claims its queued row and a scheduled one never does; `run.py` passes `JOB_RUN_ID`; the CloudWatch reader's queries and dimensions and the Azure Monitor reader's mapping and parsing (a failed read is None); the Lambda, Container App and inline job triggers; contact redaction; delivery counts merged after redaction, a tenant-day replaced, one tenant's failure isolated; status grading, the worst state leading, no reader or a failed read; job states (ok, failed, late, running, never run), runs paging; the re-run's rules, its two-person approval and executor, a trigger failure closing the run; delivery aggregation, cost estimate, windows; the unit-cost setting; the gateway test through the real send functions (SMS normalised, WhatsApp `hello_world`, Meta and HTTP 401 and SES errors shown redacted, the allowlist and an unconfigured provider sending nothing, bad destinations refused before the rate limit); routes and permissions.
- `tests/db/test_operations.py` (Phase 3a, real database): delivery counts read as the tenant and written to the platform table with reasons redacted; a refresh replaces the day and a tenant scope reads nothing; the delivery summary; a queued run claimed by its job, a run that cannot start closed; the jobs list, runs page and status read the real schema.
- Frontend (Phase 3a): `operations/OperationsStatus.test.tsx`, `OperationsJobs.test.tsx`, `OperationsDelivery.test.tsx` (the worst check leads, no-cloud notice; job states, run only where allowed and with the settings permission, reason and job name before a run request, a pending request shown, run history; channel counts, tenant links, reasons, no-cost hint, period switch); `PlatformSettings.test.tsx` (the providers that send, a real test to a typed number with the provider's error shown, unit costs saved with blanks as null); `AppSidebar.test.tsx` (the Operations area).
- `tests/unit/test_platform_admin_phase3b.py` (Phase 3b, 46 tests): the maintenance state (nothing, read-only serving reads and refusing writes, full refusing reads, the switch with no end, a failed lookup letting requests through, the cache never outliving the next boundary, a cached state used), the public status without ids, auth passing the method, the error envelope's `maintenance`; request bodies; window times, the request going to `maintenance_window` approval, overlap refused early and by the executor, a window already over refused, cancel withdrawing and end expiring the notice, wrong states and unknown ids, the notice sweep posting once; announcement audience stored as chosen, unknown tenants, a past expiry, withdrawal, states, a tenant's notices filtered with read flags and no targeting, marking read only when aimed at the tenant, emails sent once per admin with the count; the 15-minute job running both sweeps and surviving a failure; route permissions, step-up after validation, support refused, tenant admins only for notices, the public status route needing no token.
- `tests/db/test_maintenance_announcements.py` (Phase 3b, real database): the state query (current and next, a cancelled window ignored), the no-overlap constraint, the notice sweep posting one announcement, cancelling withdrawing it, targeting by plan and tenant with reads and counts, a tenant unable to write another tenant's read, the email sweep sending once.
- Frontend (Phase 3b): `operations/OperationsMaintenance.test.tsx` (4), `OperationsAnnouncements.test.tsx` (4), `shell/MaintenanceBanner.test.tsx` (read-only strip, a window within a day, notices dismissed and read), `shell/TenantBlockedScreen.test.tsx` (the window's message, the app let back in when maintenance ends).
- `tests/unit/test_platform_admin_phase3c.py` (Phase 3c, 20 tests): a live session passes and is cached, an ended one is refused, a cached answer is used, no session id is refused, a failed lookup fails closed (503), ending evicts and records who ended it; the start body needs a reason and the reason and ticket are stored and audited; the cross-tenant list; the lookup's email sources (users and customers, case-insensitive) and reference sources (shipments, invoices, release notes), tenant and record types only, masked audit, no match, too short refused before counting; route permissions (ending and listing for every role, starting and lookup for support).
- `tests/unit/test_impersonation_phase0.py` (impersonation audit Phase 0, 2026-12-07, 21 tests): each purpose gets its own secret, a deployed runtime refuses a missing or short one with 503 and never logs the value, the provider-named impersonation secret, a Lambda counts as deployed; step-up no longer follows the impersonation secret, the sign-in cookie never falls back to the public client id; start writes nothing without a secret, writes session and audit in one transaction, fails on a failed audit write, and its token verifies; verification never reads the secret for a non-HS256 token, is a quiet None for a forged or expired one, 503 for a missing secret or a failed lookup; the container `/health` reports `signing_secrets`, a check that cannot complete is 503, and the smoke step's forged token gets 401.
- `tests/db/test_support.py` (+3 on 2026-12-07): a real session signs, verifies, reads as the tenant admin, is refused a write and stops verifying once ended, with nothing mocked; a start without a secret and a start whose audit write fails each leave no session row. These found that `tests/conftest.py` mocks `_check_impersonation_session` everywhere but `tests/db/`, which is why no test had noticed a deployed stack could not sign (audit IM-07).
- `tests/unit/test_impersonation_phase1.py` (impersonation audit Phase 1, 2026-12-07, 47 tests): start needs step-up and is never stored for idempotent replay; bulk ends audit and evict each session in one transaction (a failed audit ends nothing); a disabled admin's sessions are ended by directory id or subject, best effort; both liveness reads require an active starter; masking and export refusal only in a session; `get_tenant_context` binds and clears the session and refuses exports; log lines carry `support_session_id`; `log_audit` routes a session's rows to the platform log; the Postgres limiter counts only `postgres` policies, keeps the flag through overrides and fails open. `tests/conftest.py` gains an autouse `_no_support_session` reset.
- `tests/unit/test_impersonation_phase2.py` (impersonation audit Phase 2, 2026-12-07, 24 tests): route templating; `record_access` writes only for a verified session, never raises and counts a failed write; `list_access`; the dispatch hook records after the handler; the access route (read role, 404 for a non-UUID id) and the end route's `reason` (`abandoned`, `manual`, 422 otherwise); log lines carry `impersonated_by`; the start returns names; metering and the tenant traffic limit skip a session; `scripts/local_server.py` (loaded by `importlib`) refuses a forged support token with 401, passes a verified one's claims and answers 503 when the store is down.
- `tests/db/test_support.py` (+3 on 2026-12-07, Phase 2): a session's requests are recorded and listed with templated routes; deleting a session deletes its record; the start returns the tenant's and both people's names.
- Frontend (Phase 2): `shell/SupportSessionExit.test.tsx` (2, 2026-12-08: in a data router under StrictMode with lazy routes, exit from a tenant-only page lands on Tenant 360, not the role home; the return path lapses after five seconds), `auth/supportSession.test.tsx` (6: the reload marker and ending an abandoned session), `shell/ImpersonationBanner.test.tsx` (names; never exits on its own), `tenant360/SupportTab.test.tsx` (the pages-opened dialog). e2e `e2e/flows/impersonation.spec.ts` now starts a real session through step-up on the local stack, exits to Tenant 360 and reads the session's pages (IM-07, browser part).
- **Impersonation audit Phase 3 (2026-12-08, ADR-016): a session is the admin's token plus `X-Support-Session`.** `tests/support_sessions.py` (new helper: `support_event(method, path, session_id=, claims=)` builds a platform admin's request carrying the header; `live_session(tenant, owner)` patches `impersonation_sessions.get_live` and the tenant-active check). `tests/unit/test_auth.py`: the header from a platform admin on a tenant path gives a read-only Tenant Admin context for the support identity, a write is refused, an export is refused, an ended/unknown/non-UUID session is 401 `SUPPORT_SESSION_ENDED`, another admin's session is 401 with a `not_session_owner` event, a failed lookup is 503, the header is ignored on `/v1/platform/` and from tenant users, old `impersonated_by` claims are ignored, a session needs no `tenant_user` row and skips the tenant traffic limit. `test_auth_verify.py`: OIDC only. `test_impersonation_phase0/1/2.py`, `test_platform_admin_phase3c.py` (`_live_support_session`, `get_live`) and `test_platform_admin_phase5a.py` rewritten against the header; phase 0 asserts no runtime needs `IMPERSONATION_SECRET`; phase 2 asserts `record_access` records only a session verified this request and the start returns no `target_user_name`. `tests/db/test_support.py` (rewritten, real database): a real session reads as support, stores `target_user_id` NULL, refuses a write and ends; another admin's session is refused. Frontend: `api/client.test.ts` (the header on tenant paths only; `SUPPORT_SESSION_ENDED` exits, any other 401 refreshes), `auth/SessionProvider.test.tsx` (the admin token stays and keeps refreshing under the overlay; exit and expiry clear the session id), `auth/supportSession.test.tsx` (`supportSessionView`), `auth/jwt.test.ts` (impersonation claims on a token are ignored), `PlatformTenantDetail.test.tsx` (Impersonate hidden when `support_sessions_available` is false), `cache-isolation.test.tsx`; e2e `impersonation.spec.ts` waits for a tenant read carrying `X-Support-Session`.
- `tests/db/test_support.py` (+7 on 2026-12-07, Phase 1): a disabled starter's session stops verifying; disabling ends and audits; a suspension audits each session it ends; a session's audit lands in `platform_audit_log`, not `audit_log`; the `rate_limit_window` upsert counts, resets an ended window and forgets; the Postgres limiter refuses past the limit; the cleanup purges ended windows only.
- `tests/db/test_support.py` (Phase 3c, real database): a session's reason and ticket stored, listed across tenants, live then refused after ending; the lookup's five queries on the real tables, matching a sign-in and a customer email and returning only tenant fields.
- Frontend (Phase 3c): `support/SupportSessions.test.tsx` (2), `support/SupportLookup.test.tsx` (2), `tenant360/ImpersonateModal.test.tsx`, `tenant360/SupportTab.test.tsx` (reason and ticket), `shell/AppSidebar.test.tsx` (the Support area).
- `tests/unit/test_platform_admin_phase4a.py` (Phase 4a, 31 tests): limits from the subscribed version, the tier's active one, or the static default on a failed read, three reads in bulk; a change without a price change made at once and carrying tenants, a price (or currency or cycle) change going to `plan_price_change` approval, no change refused, the executor keeping tenants and refusing a stale request, retire-insert-move in one transaction; monthly equivalents and renewal dates; the tenant lifecycle moving the subscription; invoice rules, numbering, overdue, paying and voiding only an issued one; MRR, ARR and churn arithmetic; route permissions (finance reads revenue, cannot record invoices), validation before step-up.
- `tests/db/test_revenue.py` (Phase 4a, real database): MRR, ARR and churn match a hand calculation (two starters, one annual business, one cancelled); a limit change carries tenants and their limits follow, a price change keeps them, moving moves them; invoices numbered, paid, shown to the tenant in its own scope and to no other tenant; create / tier change / cancel / reactivate / the hourly sweep each leave one subscription.
- Frontend (Phase 4a): `revenue/PlatformRevenue.test.tsx`, `revenue/PlatformPlans.test.tsx` (3), `tenant360/SubscriptionTab.test.tsx` (3), `tenant-admin/TenantPlan.test.tsx` (recorded invoices), `shell/AppSidebar.test.tsx` (Revenue and Plans).
- `tests/unit/test_platform_admin_phase4b.py` (Phase 4b, 67 tests): models (trial_ended refused by hand, trial days and extension bounds, billing views); reminder timing, the 7-day and last-day reminders claimed once and sent to admins and the primary contact, a claimed one not resent; expiry suspending with `trial_ended`, a tenant suspended for something else only expired, a scheduled suspension left standing, a failed suspension putting the trial back; convert and extend lifting only a `trial_ended` suspension, refusing a paid or offboarded tenant; dunning stages (only the latest reminder, the final one warning of suspension, the proposal 7 days after it and not before, joining an open proposal, none for a suspended tenant, one failure not stopping the rest); the approved suspension scheduled after the grace period and refused when nothing is overdue; settling (withdraw and cancel only when nothing is left, an active suspension left for a person, another category left alone); an admin's proposal; ShipX proposals (no requester, 7 days, approvers emailed, not duplicated, approved by anyone and run as them, self-approval still refused), withdrawal; trial start, offboarding a trial as expired, paid/void reporting the chase; revenue past due and trials; the job, catalog entry, Overview rules, list filters, Tenant 360 issues; route permissions, finance refused, validation before step-up.
- `tests/db/test_trials_dunning.py` (Phase 4b, real database): a 3-day trial reminds twice (each once), expires and suspends with `trial_ended`, then converts and the suspension is lifted; an invoice 22 days overdue gets the final reminder, a week later a ShipX proposal with no requester (tenant still active), shows in revenue and the Past due list, and paying it cancels the proposal; an approved proposal schedules the suspension with a grace period.
- Frontend (Phase 4b): `tenant360/SubscriptionTab.test.tsx` (8: chase column, propose with slug, none when open, convert an expired trial, extend with a reason), `revenue/PlatformRevenue.test.tsx` (past due and trials), `PlatformTenantList.test.tsx` (Trial and Past due views), `PlatformApprovals.test.tsx` (a ShipX proposal), `CreateTenantPage.test.tsx` (new: trial from the default, cleared, out of range; removed from the untested-pages list), `tenant-admin/TenantPlan.test.tsx` (trial end), `lib/dunning.test.ts`.
- `tests/unit/test_platform_admin_phase4c.py` (Phase 4c, 46 tests): flag resolution (tenant, plan, default), one cached read per tenant and eviction, every flag off when the read fails; limits reading the register (seats as integers, storage fractional); adding replaces the one in force inside one transaction and audits before and after, expiry bounds, no override for an offboarded tenant, removing needs one in force and audits what ended, lapses each audited by ShipX, an expired unswept row shown lapsed, the register's "ending soon", the 15-minute job's `overrides_lapsed`; flag admin (duplicate key, create audit, update only what was sent with eviction, tenant upsert audited with its old value, clear needs a value, a tenant's flags with their sources); models; route permissions, the old `quota-override` route gone, finance refused, validation first, `expiring_days`, flag routes (201, 204), `GET /v1/tenants/me/features` for a tenant user and 404 for the platform; registers.
- `tests/db/test_overrides_flags.py` (Phase 4c, real database): an override raises the limit, a second replaces it, an expired one stops counting before the sweep and the sweep lapses and audits it; removing restores the plan limit; flags resolve default, plan and tenant values, and follow updates, clears and deletion.
- Frontend (Phase 4c): `tenant360/LimitOverridesCard.test.tsx` (4), `tenant360/TenantFlagsCard.test.tsx` (3), `revenue/PlatformOverrides.test.tsx`, `revenue/PlatformFeatureFlags.test.tsx` (4), `hooks/usePlatformControls.test.tsx` (`useFeatureFlag` on, off and off on failure).
- `tests/unit/test_platform_admin_phase5a.py` (Phase 5a, 21 tests): an event written in the platform scope with the bound request, tenant and user; once a minute per identical event; unknown kinds, `SECURITY_EVENTS=off` and a failing write never raise; non-UUID tenants not stored; fingerprints; recording at each point (rate limit with the policy and a hash, never the identifier; cross-tenant; platform permission; ended support token; failed step-up); the auth Lambda's `SECURITY_EVENTS=off` in Terraform; the audit query model, parameterised filters with an inclusive end date and literal `%`/`_`, the CSV export (formulas neutralised, before/after as JSON, audited); the security summary and list filters; the daily purge; route permissions and parameters.
- `tests/db/test_security_area.py` (Phase 5a, real database): an event recorded, listed by tenant and address, counted in the summary; the purge keeps a recent event, deletes an old one and refuses under 30 days; `logistics_app` has `INSERT` but not `DELETE` on `security_event`; the audit log's search (details and request id), date range and export on the real query.
- Frontend (Phase 5a): `PlatformAuditLog.test.tsx` (actor and search sent to the server, CSV export), `security/SecurityEvents.test.tsx` (list, filter by kind and address).
- `tests/unit/test_platform_admin_phase5b.py` (Phase 5b, 17 tests): data requests from every source with counts that ignore the kind filter and no name, email or phone selected; the cleanup writes `TENANT_DATA_DELETED`; the update model needs something and blank next steps clear; owner must be an active admin, owner and next step audited before and after; status changes keep the old rules; notes added by the admin and audited; an unknown lead; the pipeline's medians and conversion; route permissions, filters and the non-UUID 404.
- `tests/db/test_pipeline_and_data_requests.py` (Phase 5b, real database): a lead's stages through the console and through a raw status update (the trigger), owner and next step, team notes apart from the lead's own, the pipeline numbers; the data requests union over audit_log, offboarding exports and scheduled deletions, with counts unaffected by the kind filter. `tests/db/test_offboarding_lifecycle.py` now checks the deletion is recorded.
- Frontend (Phase 5b): `OnboardingRequests.test.tsx` (pipeline stats, age and owner columns, owner and note from the lead; the reject call takes an object), `security/DataRequests.test.tsx` (list, filter by kind).
- `tests/unit/test_platform_admin_phase5c.py` (Phase 5c, 19 tests): every event has its three built-in channels and variables; the `{name}` syntax rule; tenant → platform → built-in resolution with the platform defaults read once; unreadable defaults mean the built-in; setting a default validates, upserts, evicts and audits; refusals (bad braces, a WhatsApp name that is not one, unknown event or channel); reset needs a default; the tenant list's sources, including a row for an event ShipX no longer sends; a tenant save that would not render is refused; tenant reset deletes and audits; routes and permissions.
- `tests/unit/test_plan_price_source.py` (migration 096, 12 tests): pricing reads each tier's active version (monthly USD and naira, annual ÷ 12, no naira price → `None`) and falls back to the default catalogue on a failed read; the setting is not read; Settings → Plans refuses every price field without writing, and saves limits, name and description as one version; `update_details` carries subscribers and refuses no change; a naira change goes to the second admin; an approval requested before 096 keeps the current naira price; the tenant Plan page's naira prices come from the versions and the tenant's own version. `tests/db/test_revenue.py` gains: version 1 of each tier has a naira price and the catalogue reads it; a new version carries the naira price (MRR figures now use the 52 USD starter price).
- `tests/unit/test_plan_limits_alignment.py` (migration 097, 7 tests): the aligned limits equal `TIER_LIMITS`; the seed is 088's; a tenant within the new limits gets no override; one above a lowered limit keeps the old limit (not its usage); no override where the limit did not go down (starter containers stay 5); enterprise above the new caps keeps unlimited; missing usage counts as zero. `tests/db/test_revenue.py`: a starter tenant on version 1 now has 5 seats.
- `tests/unit/test_card_checkout.py` (migration 098, card checkout): Paystack's local fee in each regime; the gross-up leaves the net whole and is the smallest such charge; route resolution (S1 platform key + subaccount, E1 own key + split, a BYO key on a lower plan opens no checkout but still verifies, pre-089 configs, no config); quotes (S1 2% min/cap, E1 flat, no split → no ODUM fee); the initialize body (S1 subaccount/`transaction_charge` in kobo/`bearer`, E1 `split_code`); settlement (no quote → full credit, mismatch → full credit, S1 ledger row, metadata as a JSON string, E1 split settled, tampered → release paused and alerted once, redelivery → no second alert); the service passes the route and quote; the webhook verifies an S1 card charge with the platform key and credits the invoice, and rejects another key. `MyBillingDetail.test.tsx`: the fee dialog before redirect, cancel, Pay online on ODUM-managed.
- `tests/unit/test_subscription_invoicing.py` (migration 099, 30 tests): billing periods (month-end clamping, quarterly, annual, before the anchor, no gap or overlap over 400 periods); `SUB-` references; paying (ODUM's account, nothing added; refused when not open, not naira, no platform key, foreign callback, another tenant's invoice); verify refuses another invoice's reference before asking Paystack and reports a pending charge; the webhook settles a `SUB-` charge with the platform key and never as a billing payment, and rejects another key; routes (tenant admin only, reference shape). `tests/db/test_subscription_invoicing.py` (5, as the application role): the current period invoiced once in naira with its line item; manual, trial and unpriced not invoiced; a voided automatic invoice not reissued; a verified charge pays it once and a short one does not; the tenant sees it payable in its own scope. `TenantPlan.test.tsx`: Pay redirects with the return URL, no Pay on a USD or paid invoice, the return is confirmed once.
- `tests/unit/test_message_overage.py` (migration 100, 25 tests): the credits-then-charge split; the previous month; nothing closes on the 1st; rates from the setting or the default (bad values ignored, unreadable falls back); pack range; a purchase invoice at the tier rate with its line item; only a paid purchase grants; the route (tenant admin, 201, validated body); an announcement over the quota is still queued. `tests/db/test_message_overage.py` (5, application role): credits drawn first then charged at ₦25; a month closes once and later credits aren't drawn against it; the charge goes on the next period invoice; a pack is granted once when paid; the tenant reads its own credits. `TenantPlan.test.tsx`: the credits card, and buying a pack goes straight to paying it.
- `tests/unit/test_paid_addons.py` (migration 101, 12 tests): offers by plan (Enterprise none); add-ons add on top, unlimited stays unlimited, an override then add-ons; routes (tenant admin 201, unknown kind refused, staff 403, cancel needs a UUID). `tests/db/test_paid_addons.py` (6, application role): seats start when paid and raise the limit, once; the seat cap counts pending and active; seats renew on a later period invoice; cancelling ends them at the period's end; a voided invoice voids its add-on; Starter can't buy seats. `test_platform_admin_phase2a`/`4a`: batch limits make four reads. `TenantPlan.test.tsx`: buy a seat goes to paying, stop at period end, no card when nothing applies.
- `tests/unit/test_prepay_cycles.py` (migration 102, 7 tests): the cycle and price for monthly and yearly versions, options without a price, the route (tenant admin, unknown cycle, staff), and the new prices needing a second admin and being refused in Settings. `tests/db/test_prepay_cycles.py` (4, application role): a switch to annual waits for the next period, then bills a year at 10 × monthly and nothing inside it; quarterly is 3 × monthly − 10%; asking for the current cycle cancels a switch; the options show the savings. `TenantPlan.test.tsx`: savings and switching, a pending switch.
- `tests/unit/test_audit_retention_by_plan.py` (7 tests): the window per tier (unknown tier gets Starter's) and `audit_log_days` on the quota. `tests/db/test_audit_retention_by_plan.py` (4, application role): Starter sees 30 days, Business a year, Enterprise everything; older records are kept. `ActivityLog.test.tsx`: the window banner.
- `tests/db/test_notification_defaults.py` (Phase 5c, real database): built-in → platform default (and the sender sees it) → the tenant's own wins → reset brings the default back → resetting the default brings the built-in back.
- Frontend (Phase 5c): `PlatformNotificationTemplates.test.tsx` (3), `tenant-admin/NotificationTemplates.test.tsx` (new, 3; removed from the untested-pages list).
- `tests/unit/test_platform_admin_phase2a.py` (Phase 2a): every health factor and threshold, bands, new tenants and small message counts excluded, the tightest limit named, unlimited limits ignored; bulk limits in two reads; the health refresh's upsert and failure isolation; the tenant list's health and factor filters on page and total, new columns, sort reaching the cursor; route parameters and refusals; the CSV export (read-only role allowed, formulas neutralised, attachment headers) and the shared guard; the Overview's KPIs, rule links, failed-job items and zero-filled 90 days; the metric series' validation and tenant filter. Frontend: `PlatformDashboard.test.tsx` (rewritten for the Overview), `PlatformTenantList.views.test.tsx`, `shell/TrendChart.test.tsx`.
- Frontend: `auth/stepUp.test.ts` (token store; the client prompts on `STEP_UP_REQUIRED` and retries once with the token, reports a cancel, sends the token only to platform routes, ignores other 403s), `shell/StepUpHost.test.tsx`, `pages/platform/PlatformApprovals.test.tsx`, `PlatformAdmins.test.tsx`, and new cases in `PlatformTenantDetail.test.tsx` and `PlatformAuditLog.test.tsx`.
- Frontend: `PlatformTenantList.test.tsx` (server filters, platform-total chip counts, loading the 51st tenant), `PlatformDashboard.test.tsx` (rows named by the server), `PlatformAuditLog.test.tsx` (new: the action list and actor column), `PlatformSettings.test.tsx` (maintenance wording, new general fields, "Check fields"), `PlatformTenantDetail.test.tsx` (edit sends only changes; reactivate shows the notices), `TenantBlockedScreen.test.tsx` and `api/client.test.ts` (the maintenance screen and message).
- Migration 075 was checked by hand against Postgres 15 as `logistics_app`, inside rolled-back transactions: the plain `UPDATE` is denied under 074's grants, the function anonymises, `DELETE` is denied, and the function refuses a non-`PLATFORM` context.

### Landing page pricing (2026-12-06)

`tests/unit/test_landing_pricing.py` (12 tests) reads `frontend/src/pages/marketing/LandingPage.tsx` and checks each
plan card against `shared/tier_limits.py` (catalogue price and 10 × year-ahead price, `TIER_LIMITS`,
`AUDIT_LOG_VISIBLE_DAYS`), that Enterprise-only features are not promised on Starter or Business, and the add-on
(`addons.PRICES_MINOR`) and overage (`usage_billing.DEFAULT_OVERAGE_RATE_MINOR`) prices in the notes. A price or limit
change that forgets the public page fails CI.
### Entra claims address on deploy (2026-12-06)

`tests/unit/test_reconcile_entra_claims_url.py` (19 tests, a fake Graph with CIAM's rule that the resource id is `api://<target host>/<app id>` and one of the app's identifier URIs; the one-time switch to the Front Door address, the portal step printed when the app cannot be edited, and only this environment's Front Door host accepted): a rebuilt dev stack is registered; an
up-to-date address changes nothing; another environment's extension is never taken over; only this environment's
`https://shipx-<env>-entra-claims.<domain>.azurecontainerapps.io/token-claims` is accepted (other host, other env,
missing path, http refused); a 403 fails with the missing permission named; a change Entra did not keep fails; no
extension says to run `setup_entra.sh`; an environment without the Graph app is skipped.
### New tenants told how to sign in (2026-12-06)

`tests/unit/test_onboarding_sign_in_guidance.py` (8 tests): the company welcome shows the administrator's email, the
spam and 48-hour notes, the "Forgot password?" fallback and a sign-in button (English and Chinese); the activation email
says what to do once its link expires; without an app URL the welcome still goes, without the button; Graph error logs
carry no email address (plain or URL-encoded), and object ids are kept.

### Entra users purged on dev teardown (2026-12-06)

`tests/unit/test_purge_environment_entra_users.py` (11 tests, fake Graph): teardown deletes the environment's users and
its tenants' groups and purges them from the recycle bin; the platform admin and console-created platform users are
never deleted, even when the database names them; a dry run deletes nothing; `orphans` mode removes only what the live
database does not reference; staging, demo, prod and an unset environment are refused; a missing
`User.DeleteRestore.All` is reported, not a failure; a failed deletion fails (so the stack is kept); no email reaches
the log.

- Frontend (onboarding, 2026-12-06): e2e `primary-actions.spec.ts` onboarding flow now fills **Confirm email**; `lib/emailTypos.test.ts` (provider typos suggested, company domains and correct providers left alone, `sameEmail`), `CreateTenantPage.test.tsx` (+2: Create disabled until the admin email is confirmed; "Use it" takes the suggestion and the address is sent trimmed).
- `tests/unit/test_purge_environment_entra_users.py` (+4, 2026-12-06): `docker-entrypoint.sh purge-entra` passes the script the right flags (stub `python`), and the purge action gives the job no dashed argument (`az --args` rejects them).
- Frontend (2026-12-07): `auth/SessionProvider.test.tsx` (+2: a restored token with no ShipX company signs out, revokes the cookie and never stays `loading`; a failed `completeLogin` revokes the cookie), `auth/jwt.test.ts` (+1: the no-company message).
- `tests/unit/test_purge_environment_entra_users.py` (+3, 2026-12-07): a directory-role holder is kept in `orphans` mode and in teardown even when the database names it; a user whose roles cannot be read is kept.

## Journey audit Phase 0: DVA receipts, storage fees on re-issued notes, carried-over invoices (2026-12-08)

- **`tests/unit/test_dva_unapplied.py`** (12 tests): CU-01. Covers:
  - An unquoted transfer is held and alerts once; a redelivered one holds nothing.
  - A full transfer clears the quote and points the DVA back at the tenant's subaccount.
  - A partial transfer keeps the quote for the rest with no fee; the rest then settles it.
  - The share of an invoice that refuses is held, and the others are still credited.
  - Money left after invoices settled elsewhere is held.
  - BYO keeps ODUM's split; a failed reroute still records the payment.
- **`tests/unit/test_card_checkout.py::TestRefuseUnpayableInvoice`** (3): CU-08. A cancelled invoice (`BR-PAY-INIT-001`) and a carried-over one (`BR-PAY-INIT-006`) are refused before any checkout or quote.
- **`tests/unit/test_scheduled_jobs.py`** (2 new): storage grace counts from the chain's root.
- **`tests/unit/test_money_reconciliation.py`** (2): the report's rows; a failing tenant becomes an `error` row.
- **Real Postgres, as the application role:**
  - `tests/db/test_storage_fee_reissue.py` (6): CU-02. Covers:
    - A re-issued parent and its re-issue bill the cartons once, and nothing is billed once the re-issue is collected.
    - A re-issue does not restart grace.
    - An expired note that was split but not re-issued still bills its own cartons.
    - A re-issued note cannot be re-issued again, even once its re-issue expired.
    - A split child does not block re-issuing the expired parent.
  - `tests/db/test_dva_unapplied.py` (5): unique per transfer; held and `<id>:<n>` payments count as seen; partial quote kept with no fee; split cleared.
  - `tests/db/test_money_reconciliation.py` (3): a receipt no invoice took is listed and a paid one is not; a day billed for both parent and re-issue is an overcharge; a day before the re-issue is not listed.
  - `tests/db/test_carried_over_to.py` (2): the single read, the staff list and the customer's list agree on `carried_over_to`.
- **Teardown:** `tests/db/conftest.py` deletes `pickup_record` before `release_note`.
- **Frontend:** `billingRules.test.ts` (no recording on a carried-over invoice) and `MyBillingDetail.test.tsx` ("This balance was moved" with a link, no Pay).
- **Run locally:** all `tests/db` and `tests/tenant_isolation` (355 passed, 11 skipped) were run against a scratch Postgres 17 migrated to 107 with the CI job's environment.

## Journey audit Phase 1a: unquoted DVA transfers, release notes on online payments, credit exposure (2026-12-08)

- **`tests/unit/test_dva_unapplied.py`** (rewritten, 23 tests). The repository is an in-memory book of invoices, payments by gateway id, held receipts and fee ledger rows, so redelivery and crash recovery run for real.
  - **Unquoted:**
    - The fee is taken and billed to the tenant; the oldest invoice is paid first.
    - One receipt names every invoice and the fee.
    - The surplus becomes credit and staff are told.
    - With nothing to pay, the whole transfer is held with no fee; a transfer below the fee is held.
    - An invoice cancelled after it was listed is skipped.
    - The E1 flat fee is taken by ODUM's standing split.
  - **Redelivery:**
    - A redelivery does nothing.
    - A redelivery after a crash finishes with the first credit.
    - A held transfer is held once.
    - A pre-108 ledger row is left alone once seen.
  - **Quoted:**
    - Full, partial, and the rest of a partial.
    - A bundle pays each invoice under `<tx>` / `<tx>:1`.
    - Change under ₦1 rides on the last quoted invoice.
    - What the quote cannot use goes to the oldest other invoice, or is held.
    - A refused quoted invoice does not strand the others.
    - E1 keeps its split; a tampered E1 split holds the release.
- **`tests/unit/test_gateway_payment_release.py`** (17): JD-2 and CU-04.
  - A paid invoice issues its release note as `SYSTEM_ACTOR`; part payments and tampered splits issue nothing.
  - Staff are asked only when issuing failed.
  - The receipt and the staff notice are sent; a DVA part sends none of its own; a duplicate delivery does nothing.
  - `overpayment_choice` reaches `record_payment`.
  - `_auto_issue_release_note` reports each reason.
- **`tests/unit/test_paystack_dva.py`:** `split_unquoted_transfer` at the ₦500 minimum, at 2% (with the rounding kobo), and at the ₦2,000 cap. A transfer below the fee pays nothing; E1 takes its flat fee. The DVA ledger, bundle and tamper tests moved to `test_dva_unapplied.py`. `test_process_webhook_payment_honors_suppress_auto_release` also checks that no note is issued.
- **`tests/unit/test_message_overage.py::TestDvaFees`** (3): the `dva_fee` line text, singular and plural; the month closes from the 2nd.
- **`tests/db/test_dva_allocation.py`** (7, real Postgres as the application role):
  - Payable invoices: oldest first, leaving out cancelled, paid, carried-over and disputed invoices, and other customers'.
  - The amount already recorded for a transfer, across parts and held receipts.
  - The credit stored on the fee ledger; an overpayment refund defaulting to credit.
  - **End to end:** an unquoted ₦51,000 pays ₦20,000 + ₦30,000 to two invoices with a `billed_to_tenant` ₦1,000 fee, and a redelivery changes nothing.
  - `close_dva_fees` charges November's two billed fees once (not December's, not a collected one).
  - NS-03: a released-on-credit debt counts once, before and after its carryover is applied.
- **Migration 108:** downgrade and upgrade tested on the scratch Postgres 17.

## Journey audit Phase 1b: what a customer owes, counted once (CU-03, 2026-12-08)

- **`tests/unit/test_customer_billing_summary.py`** (15):
  - `amount_due_ngn`: the balance on an owed invoice; 0 on a cancelled, waived, paid, overpaid or carried-over one, and on a negative balance.
  - `GET /v1/billing/summary`: a customer gets their own totals whatever `customer_id` they pass; a customer with no profile gets zeroes; staff name the customer, and without one get `422`; the route serves it.
  - Receivables: an invoice released on credit counts once against the credit limit (₦5,000, not ₦10,000, under an ₦8,000 limit).
- **`tests/unit/test_list_exports.py`:** the overdue fragment now leaves out an invoice whose debt moved (aliased and unaliased).
- **`tests/db/test_customer_billing_summary.py`** (8, real Postgres as the application role). One customer has an open invoice that took a ₦5,000 carryover, a part-paid invoice, a cancelled one, a waived one with a payment, and the carried-over source. Every figure agrees on ₦21,000 owed:
  - The summary: 4 invoices, 2 open, ₦25,000 billed, ₦5,000 paid, ₦21,000 due.
  - Each invoice's `amount_due_ngn` adds up to the summary; a cancelled invoice keeps its raw `outstanding_ngn`.
  - Billing stats `outstanding_ngn`, the overdue filter and count, receivables buckets and debtor, the admin dashboard's outstanding and overdue KPIs, and the receivables report's open balance and top debtor.
- **Frontend:**
  - `MyBilling.test.tsx`: totals from the summary past the first page; a cancelled card reads "Cancelled: nothing to pay"; a carried-over card names its target.
  - `MyShipments.test.tsx`: a cancelled invoice on the page is not owed; the live invoice wins over an older cancelled one.
  - `MyBillingDetail.test.tsx`: a cancelled invoice has a banner and no Pay; the carried-over fixture carries `amount_due_ngn: '0'`.
  - `InvoiceBreakdown.test.tsx`: Outstanding is ₦0 on cancelled, waived and carried-over invoices; an overpaid invoice keeps its negative balance.
  - `billingRules.test.ts`: `liveInvoiceByContainer`.

## Journey audit Phase 1c: the customer completes their refund (CU-05 / JD-3, CU-09, 2026-12-08)

- **`tests/unit/test_refund_customer_choice.py`** (29):
  - `choose_refund`:
    - Credit: no bank fields.
    - Bank: stored through the repository. The audit masks the bank fields, the confirmation carries only the last four digits, and the returned view is masked.
    - Another customer's refund → 404. A reviewed, already answered or rejected refund → 409. A lost race → 409.
    - The route is customer-only (staff → 403). Staff calling the service directly get 404 and nothing is recorded.
    - Model validation: bank details required for a bank refund, refused for credit, and 10 digits.
  - The customer list is forced to the caller's own `customer_id`, has no bank details and passes `billing_id`. A customer with no profile gets an empty list.
  - `awaiting_customer` across states.
  - `customer_choice_at` is stamped when a customer files, and when staff file with a choice. A staff refund with no choice waits.
  - Outcome notifications:
    - approve as bank → `refund_approved`;
    - approve as credit → `refund_credited`;
    - process → `refund_paid` with `payout_reference`;
    - reject → `refund_rejected` with the reason;
    - a failed debt check at review → `refund_rejected`; a passed one sends nothing.
  - The debt check reads `customer_credit_exposure`.
- **`tests/db/test_refund_customer_choice.py`** (4, real Postgres as the application role):
  - The choice is stored once, with the account columns encrypted.
  - A reviewed refund refuses a choice.
  - The list filters by `billing_id` and customer.
  - The debt check equals the credit exposure (₦40,000 with a carried-over invoice counted once).
- **Notifications:** `tests/unit/test_notification_consent.py` covers the five new events (every event in the template maps is classified). `scripts/create_wa_templates.py` checks each body's placeholders against `WA_TEMPLATE_PARAMS` when it runs; it passed for the five new bodies.
- **Coverage floor:** `services/refunds` rises from 40.7 % to 73.9 % (`pyproject.toml`).
- **Frontend:**
  - `MyRefund.test.tsx` (7);
  - `RefundList.test.tsx` (6);
  - `MyBillingDetail.test.tsx`: a refund action only while one waits; the banner and list;
  - `MyBilling.test.tsx`: all refunds, waiting first;
  - `RefundDetail.test.tsx` (+2);
  - `breadcrumbs.test.tsx`.
- **e2e:** `customer-refund-request.spec.ts` now answers the seeded waiting refund (Ngozi, INV-A-001, ₦5,000; `scripts/seed.py`) with bank details. Not run in this change (needs `make stack`).
- **Typecheck fix:** four staff-side `Billing` fixtures gained `amount_due_ngn` (Phase 1b left `tsc -b` failing; vitest does not typecheck).

## Journey audit Phase 2a: customers see only approved and pending packing lists (CU-12 / JD-6, 2026-12-09)

- **`tests/unit/test_packing_list_customer_view.py`** (12):
  - The rule: `pending_approval` and `approved` only.
  - The exact customer field lists, for the packing list and its items, pinned against the service's allowlists, so adding a field to what customers receive is a visible change to this test. A list row without items gains none.
  - A customer's list passes `statuses` and keeps any `?status=` (ANDed, so a hidden status matches nothing); its rows are projected. A staff list is neither filtered nor projected.
  - A customer's own draft or rejected list → 404, and its items are never read.
  - Documents: a hidden list → 404 for a customer; a pending list is allowed; staff get any status.
- **`tests/db/test_packing_list_customer_view.py`** (12, real schema): one list per status for one customer with a held carton and approval comments.
  - The customer's list holds only the approved and pending lists, and `total_count` agrees across pages. `?status=draft|rejected` returns nothing. No internal fields on the rows.
  - Detail: hidden → 404; no staff names, comments, hold flags or reasons; staff still see them.
  - Search: a customer finds only the visible lists, and a hidden list's tracking code finds nothing; staff find every status.
- Frontend: `MyShipments.test.tsx` (a pending list shows "Being checked", an approved one does not) and `MyShipmentDetail.test.tsx` (the same on the detail header).

## Customer shipments grouped by container (PR #277, 2026-12-09)

- **`frontend/src/pages/customer/containerGroups.test.ts`** (3): grouping multiple packing lists by `container_id` with summed cartons/CBM, unassigned `pl:<id>` fallback, and 1 / 2–3 / 4+ packing-list summary labels.
- **`frontend/src/pages/customer/MyShipments.test.tsx`** (13): multi-packing-list container renders one active card with summed cartons/CBM and one consolidated invoice total, container-level KPI counts, and one row per completed container in Past shipments.
- **`frontend/src/pages/customer/MyShipmentDetail.test.tsx`** (7): single-list container renders cartons and documents directly; multi-list container renders collapsible packing-list panels with Expand all / Collapse all; legacy `packing_list.id` route falls back, loads sibling lists in the same container, and pre-expands the targeted list.
- Guardrails verified: `src/design/buttonRules.test.ts` (`Pressable` used for accordion/toggle controls), `src/design/rawValues.test.ts` (shared `--shadow-focus-ring` token), `src/api/queryKeyOwnership.test.ts` (`packingListKeys.lookup`).

## Journey audit Phase 2b: public tracking stages and the customer's own stage (CU-07, CU-11, 2026-12-09)

- **`tests/unit/test_tracking_stages.py`** (18):
  - The frontend's `PUBLIC_STAGE_ORDER` (read from `frontend/src/api/customer.ts`) equals `PUBLIC_TRACKING_STAGES`; every shipment status and every container event maps into it; `packed` is never reported.
  - `_stage_history`: `received_china` dated from the tracking row, an event for it wins, older raw statuses are translated, no row date adds nothing.
  - `customer_stage` for every container status, with and without a release note or collection.
  - `record_pickup` writes the pickup event before it moves the tracking rows.
- **`tests/db/test_customer_tracking_stage.py`** (8, real schema): the customer's stage through the list and detail (awaiting payment, ready with a release note, a cancelled note does not count, collected while the container waits, in transit); the pickup event lands once on the customer's rows only; public tracking reports only public stages, each dated, starting with `received_china` at the row's creation.
- `tests/unit/test_tracking.py`: the status mapping test now includes `picked_up`.
- Frontend: `PublicTrack.test.tsx` (each of the seven stages: label, stepper position, every date; first date wins), `shipmentStage.test.ts`, `ShipmentStatusBadge.test.tsx`, `MyShipments.test.tsx`, `MyShipmentDetail.test.tsx`.

## Journey audit Phase 2d: a new phone or WhatsApp number is confirmed by code (CU-22, 2026-12-09)

- **`tests/unit/test_customer_contact_change.py`** (18):
  - Routes: the customer requests a code and confirms it (own record checked through `get_customer`); staff get 403; another customer's record gets 404; a malformed body (`field: email`, missing value, extra key) gets 422.
  - Profile PATCH: a customer's new phone gets 422 `CONTACT_CHANGE_NEEDS_CODE` and nothing is saved; staff still save a new number; an unchanged number is dropped; clearing WhatsApp passes.
  - Request guards: `CONTACT_UNCHANGED`; `VERIFICATION_UNAVAILABLE` without a pepper, with nothing stored.
  - Messages: both events are `ACCOUNT_EVENTS`; `verification_code` is masked in the log; `contact_change_code` is not retryable; EN and ZH texts fill every placeholder.
- **`tests/db/test_customer_contact_change.py`** (13, real Postgres as the application role, migration 111):
  - The right code changes the phone; nothing changes before; only the hash is stored; the code goes by SMS to the new number; the notice goes by SMS to the old number and by email.
  - A used code does not work twice; a WhatsApp change leaves the phone alone.
  - Five wrong codes end the change (with "N tries left"); an expired code is refused; a new request replaces the last; a second code within a minute is refused; another customer's phone is refused at request and at confirm; a code that could not be sent leaves nothing pending.
  - The PATCH guard against the real row; another tenant reads no rows (RLS); erasure deletes the customer's rows.
- **Frontend:** `Account.test.tsx` (+4): a new phone sends a code and saves only on confirm; a wrong code shows under the field and the change stays pending; clearing WhatsApp saves without a code; two new numbers at once are refused.

## Journey audit Phase 2c: a staff-created customer claims their record (CU-06, CU-10, 2026-12-09)

- **`tests/db/test_customer_claim.py`** (6, real lookups, identity provider and queue mocked): the invited customer accepts with the email already on their record (any case), and another customer's email is still refused; a sign-up with the record's email, or its phone, sends one claim invite and creates no account; a second sign-up within the cooldown sends nothing and keeps the same invite; a phone belonging to a customer with a login emails their address and sends no invite.
- **`tests/unit/test_customer_claim_signup.py`** (9): the public endpoint's status and body are identical across five cases (new, email with a login, email or phone on a staff-created record, phone with a login); only staff-created records get a claim link, and no account is created for them; the claim link is throttled, sent as the system, and a failure never reaches the sign-up.
- `tests/unit/test_tenant_management.py`: the "existing account" fixtures now carry a login (`user_id`), since a record without one is now the claim case.
- Frontend: `RegisterScreen.test.tsx` checks the confirmation mentions the claim link.

## Manifest customer search, combined customer items & offload PDF (2026-12-10)

- **`tests/unit/test_manifest.py::TestManifestCustomerDetail`** (5): combines items across multiple approved packing lists for one customer (totals + package mix), returns 404 for unknown customer or malformed UUID, enforces staff role checks (customer → 403, Nigeria staff → 200), and verifies `get_customer_summaries` counts distinct packing lists and orders alphabetically (`LOWER(COALESCE(c.name, '')) ASC`).
- **`tests/unit/test_pdf_documents.py`** (+4): `generate_manifest_offload_pdf` collates multi-packing-list items per customer in alphabetical order (`A–Z`) with container totals and sign-off lines; single-customer offload sheet renders customer title without container grand totals; handler forwards `variant` and `customer_id`; rejects invalid `variant` (422) and unknown `customer_id` (404).
- **Contract checks:** `tests/unit/test_infrastructure_contracts.py` verifies `GET /v1/manifests/{id}/customers/{customer-id}` is declared in API Gateway and routable.
- **Frontend:** `manifest.test.ts` (+2), `ManifestDetail.test.tsx` (+4: name/phone search with normalized digits, 25/page pagination + Load more, row click → `/manifests/:id/customers/:customerId`, Summary vs Offload PDF menu), `ManifestCustomerDetail.test.tsx` (3: combined multi-PL items, single-customer offload PDF, missing cartons), plus full design/route/breadcrumb/title/toast guardrail suites (61 files, 1,108 tests).



## Journey audit Phase 3a: claim window, release note validity, storage reminders (CU-13, NS-04, CU-18, 2026-12-09)

- **`tests/unit/test_claim_window_policies.py`** (41):
  - `reminder_schedule` for grace periods 0, 1, 2, 7, 14 and 30; against `storage_fee._accrue_for_note`, the final reminder's day carries no fee and the next day does; a 7-day grace sends the final reminder on day 7; no grace, no reminders.
  - Policy validation: `claims.window_days` (1–365, whole numbers, not booleans), `release_note.validity_days` (`null` or 1–365), `reminder_days` keeps only the first day.
  - Release note validity: set, following the grace period, 14 with no grace; `valid_until` from the issue day; a source check that no fixed `timedelta(days=14)` remains and all three issue paths use the policy.
  - `file_claim`: on time, last day, after the window (customer refused), the tenant's window length, nothing collected yet, staff without and with a reason (stored, trimmed, audited), a tenant admin files as staff, the reason's length limit.
  - `GET /v1/claims/policy` for customer, Nigeria staff and tenant admin; China staff 403; only GET; the gateway route.
- **`tests/db/test_claim_window.py`** (16, real schema, migration 112): the window from the last collection, the last day on time, another container's collection does not count, the tenant's window through `update_tenant_policy`, a customer's reason ignored, staff need a reason and the stored one is shown to staff only, `CUSTOMER_NOT_ON_CONTAINER`, the `late_reason` CHECK, release note validity through the saved policies, the listed defaults.
- `tests/unit/test_tenant_admin_phase1.py`: the reminder-order test became `test_update_policy_rejects_an_invalid_first_reminder`. `tests/unit/test_claims.py`: the staff filing test stubs the goods-on-container check.
- **Frontend:** `FileClaimModal.test.tsx` (arrived containers and customers with goods only, an on-time claim, the late-reason flow under a new idempotency key, other refusals), `claimWindow.test.ts`, `ClaimList.test.tsx` (+2: "Log claim" opens the form; tenant admins see it), `ClaimDetail.test.tsx` (+2: "Accepted late" with the reason, nothing for an on-time claim), `MyShipments.test.tsx` (+1: the tenant's window, not "7 days of delivery"), `PoliciesConfig.test.tsx` (+3: claim window, release note validity empty = grace, reminders send only the first day), `claimsRules.test.ts` (tenant admins may file).

## Journey audit Phase 3b: free storage terms, first storage charge, unpaid storage at pickup (CU-14, JD-4, 2026-12-10)

- `tests/unit/test_storage_notices.py` (39):
  - `StorageTerms` dates and fields, and when `storage_terms` returns terms (policy on, plan, rate, an unreadable policy).
  - `unpaid_storage_ngn`: payments count against the goods first.
  - `_storage_blocks_pickup`: allowance amount; credit-released and waived invoices.
  - The pickup is refused (`STORAGE_FEES_OUTSTANDING`) before the pickup code is checked; an allowance only for an active note.
  - `StorageOverrideRequest` trimming and limits; route roles (office and admin yes; warehouse, customer and China staff 403).
  - SMS: storage clause in EN and ZH, absent without storage fees, a tenant's template left as written; `storage_fees_started` text, consent class and WhatsApp parameter budget.
  - The PDF line.
- `tests/db/test_storage_notices.py` (13, real Postgres, migration 113):
  - The override CHECKs; free storage counted from the chain's first note; no terms on a plan without storage fees.
  - Unpaid storage stops the pickup; an allowance lets it go and is audited; storage charged after the allowance stops it again; a credit release is not stopped; `NO_UNPAID_STORAGE`; a customer does not see the allowance.
  - The storage job sends `storage_fees_started` with the daily charge and new balance on the first charge only.
- `tests/conftest.py::no_storage_charges`: a fixture for release note tests about something else that stub repository calls one by one. It is applied with `pytestmark` in `test_payment_release.py`, `test_pickup_code_release.py`, `test_tenant_admin_phase0.py` and `test_tracking_stages.py`.
- `tests/db/conftest.py`: the `world` cleanup also deletes `container_event`, which a pickup that clears a container writes.
- Frontend: see `frontend/07_domain_modules.md` (Phase 3b notes).

### CBM disputes after payment and the outcome on the invoice (journey audit Phase 3d, CU-16, JD-8, 2026-12-11)

- **`tests/unit/test_cbm_dispute_window.py`** (50): who may dispute (unpaid at any time; paid and overpaid up to and on the last day, not the day after, closed without a date; cancelled/waived; one open; none after resolved), the window from `billed_at` / `created_at`, the policy default and validation (1–365, whole days), filing on a recent and an old paid invoice, the outcome (correction with totals and refund; staff notes never included; upheld shows no correction), the three customer notices and which resolve steps send nothing, and every SMS (EN/ZH), WhatsApp parameter list and consent class.
- **`tests/db/test_cbm_dispute_outcome.py`** (10, real schema, migration 114): a paid invoice inside and after the default 14 days, the tenant policy widening it, an unpaid invoice with no window, a correction storing both totals and the `cbm_correction` refund, a correction that leaves money owed opening none, an unchanged CBM ending disputes, a rejected dispute that can be filed again, the outcome hidden while another dispute is open, and the acknowledgement notice.
- `tests/unit/test_claim_window_policies.py`: the policy-key CHECK test now reads the newest migration that rewrites the CHECK and requires it to list exactly `POLICY_KEYS`. `tests/unit/test_billing.py`: the `_enrich_billing` stub takes the new keyword.
- **Frontend:** `DisputeOutcomeCard.test.tsx` (correction with totals and refund link; older correction without totals; unchanged and rejected), `MyBillingDetail.test.tsx` (+3: a paid invoice inside the window can be disputed and the dialog says the difference comes back; no button when the server says closed; the outcome card with the refund link), `PoliciesConfig.test.tsx` (+1: saves `cbm_dispute.paid_window_days`).

## Journey audit Phase 3c: erasure refused while goods, claims or refunds are open (CU-15 / JD-7, 2026-12-09)

- **`tests/db/test_erasure_blockers.py`** (21, real schema): goods on the way and at the warehouse block; collected goods, a finished container and a rejected list do not; each open claim status blocks and `resolved`/`closed` do not; each open refund status blocks and `processed`/`applied_as_credit`/`rejected` do not; one message names the unpaid balance, the container, both claims and the refund count; nothing open erases; staff erasure is not blocked.
- **`tests/unit/test_erasure_blockers.py`** (10): the wording for one and many of each kind, joining with "and", only the customer's own request is checked, and nothing is erased when it is refused.
- Frontend: `Account.test.tsx` (+1): the Privacy tab says when deletion is possible and shows the API's list of open items.

### Missing and seized items reach the customer (journey audit Phase 3e, CU-17, 2026-12-11)

- **`tests/unit/test_item_notices.py`** (54): the carton phrase (one, several, more than five counted, none); the notice (cartons, container, opens the shipment, staff notes never sent, a seizure's reason, nothing without an event or customer); which changes send which event (logging both kinds, each missing and seized outcome, investigating / recovery in progress and same-status updates send nothing, the joined container survives the update); the customer list (customer only, scoped to the caller, no staff fields); the route (customer only, UUID check, gateway route); every SMS (EN/ZH), WhatsApp parameter list and consent class; and **every WhatsApp body passes Meta's "no leading or trailing variable" rule** (`scripts/create_wa_templates.validate`), which caught the Phase 3d dispute bodies.
- **`tests/db/test_customer_items.py`** (6, real schema): logging a missing item sends the manifest's container, confirming it lost sends `missing_item_lost` and opens compensation, a seizure sends its reason, the customer list shows both kinds with the refund and no staff notes, only the caller's items and only the asked container, and another tenant has no such customer.
- **Frontend:** `MissingItemsCard.test.tsx` (items with customer status, cartons, reason and refund link; nothing when none; no request without a container; a failed check says so), `MyShipmentDetail.test.tsx` (+1, and `claimsApi.listMine` mocked for the rest), `CustomerNotificationPanel.test.tsx` (+1: a `container` notice opens the shipment).
