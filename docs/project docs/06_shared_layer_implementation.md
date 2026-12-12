# Task 06 — Shared Layer Full Implementation

> **Prerequisite:** Read `00_CROSS_CUTTING_STANDARDS.md` in its entirety. This task implements the standards.

## Objective

Fully implement all shared utility modules: db.py, auth.py, responses.py, events.py, pagination.py, audit.py, **plus** the new modules: idempotency.py, cache.py, circuit_breaker.py, metering.py, notifications.py, logging_config.py. This is the production-ready implementation of every cross-cutting concern.

## Depends On

- Task 02 (interfaces defined), Task 03 (models), Task 04a (Aurora/RDS Proxy), Task 05c (RLS policies)

## Key Implementation Details

### `shared/db.py` — Full Implementation

```python
"""Database connection management with tenant-scoped RLS."""
import os
import json
import logging
import psycopg2
import psycopg2.extras
import boto3

logger = logging.getLogger(__name__)
_connection = None  # Module-level connection reuse

def _get_db_password() -> str:
    """Fetch DB password from Secrets Manager."""
    client = boto3.client("secretsmanager", region_name=os.environ["AWS_REGION"])
    secret = client.get_secret_value(SecretId=os.environ["DB_SECRET_ARN"])
    return json.loads(secret["SecretString"])["password"]

def get_connection():
    """Get or create a reusable database connection."""
    global _connection
    if _connection is None or _connection.closed:
        _connection = psycopg2.connect(
            host=os.environ["DATABASE_HOST"],
            port=int(os.environ.get("DATABASE_PORT", "5432")),
            dbname=os.environ["DATABASE_NAME"],
            user=os.environ["DATABASE_USER"],
            password=_get_db_password(),
            connect_timeout=5,
        )
        _connection.autocommit = False
    return _connection

def execute_with_tenant(tenant_id: str, query: str, params: dict | None = None) -> list[dict]:
    """Execute SELECT within tenant scope. Sets RLS session variable."""
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SET LOCAL app.current_tenant_id = %s", (tenant_id,))
            cur.execute(query, params or {})
            results = cur.fetchall()
        conn.commit()
        return [dict(row) for row in results]
    except Exception:
        conn.rollback()
        raise

def execute_write_with_tenant(tenant_id: str, query: str, params: dict | None = None) -> dict | None:
    """Execute INSERT/UPDATE/DELETE within tenant scope. Returns affected row."""
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SET LOCAL app.current_tenant_id = %s", (tenant_id,))
            cur.execute(query, params or {})
            result = cur.fetchone() if cur.description else None
        conn.commit()
        return dict(result) if result else None
    except Exception:
        conn.rollback()
        raise

def execute_write_with_tenant_many(tenant_id: str, query: str, params: dict | None = None) -> list[dict]:
    """Execute a multi-row INSERT/UPDATE/DELETE within tenant scope. Returns every affected row.

    Use for bulk writes (`WHERE id = ANY(...)`) — `execute_write_with_tenant` only
    returns the first row, and `execute_with_tenant` never commits.
    """
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SET LOCAL app.current_tenant_id = %s", (tenant_id,))
            cur.execute(query, params or {})
            results = cur.fetchall() if cur.description else []
        conn.commit()
        return [dict(row) for row in results]
    except Exception:
        conn.rollback()
        raise

def tenant_transaction(tenant_id: str):  # reusable: execute_* calls for the same tenant join it (see 02_shared_utilities.md)
    """Context manager yielding a cursor inside one tenant-scoped transaction.

    Commit on normal exit, full rollback on any exception. Use when later statements depend on the
    rows returned by earlier ones (`execute_transaction` takes its statement list up front).
    `next_tenant_counter(cursor, tenant_id, name)` takes the next per-tenant number from `tenant_counter`
    with a row-locking upsert, so concurrent callers get distinct values. Added with migration 062.
    """


def execute_transaction(tenant_id: str, operations: list[tuple[str, dict]]) -> list:
    """Execute multiple queries in a single transaction."""
    conn = get_connection()
    results = []
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SET LOCAL app.current_tenant_id = %s", (tenant_id,))
            for query, params in operations:
                cur.execute(query, params)
                if cur.description:
                    results.append(dict(cur.fetchone()))
                else:
                    results.append(None)
        conn.commit()
        return results
    except Exception:
        conn.rollback()
        raise
```

### `shared/auth.py` — Full Implementation

Must implement:
1. JWT claim extraction from API Gateway event
2. Role parsing from `cognito:groups` format `{tenant_id}:{role}`
3. Tenant suspension check with simple cache (dict + timestamp, 60s TTL)
4. Decorator `@require_roles(*roles)` for handler-level auth

**Tenant suspension check:** Query `SELECT status FROM tenant WHERE id = :tenant_id` with 60-second in-memory cache.

### `shared/responses.py` — Full Implementation

- Standard headers on EVERY response (see Standards §1.4):
  ```python
  STANDARD_HEADERS = {
      "Content-Type": "application/json",
      "X-Content-Type-Options": "nosniff",
      "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
      "Cache-Control": "no-store",
  }
  ```
- `success(data, request_id)` → `{"statusCode": 200, "headers": {**STANDARD_HEADERS, "X-Request-Id": request_id}, "body": json.dumps({"data": ..., "meta": {...}})}`
- `created(data, resource_uri, request_id)` → same with statusCode 201 and `Location` header
- `no_content(request_id)` → `{"statusCode": 204, "headers": {**STANDARD_HEADERS, "X-Request-Id": request_id}, "body": ""}`
- `paginated(data, cursor, has_more, total_count, request_id)` → includes `pagination` block
- `error_response(error, instance, request_id)` → RFC 7807 format from LogisticsBaseError
- `validation_error(errors, instance, request_id)` → 422 with field-level errors

### `shared/events.py` — Full Implementation

- Use boto3 EventBridge client
- Event bus name from `EVENT_BUS_NAME` env var
- Generate UUID for `event_id`
- Include ISO 8601 `occurred_at` timestamp

### `shared/pagination.py` — Full Implementation

- Base64 encode/decode cursor as JSON: `{"id": "...", "created_at": "..."}`
- `build_paginated_query()` appends `WHERE (created_at, id) < (:cursor_created_at, :cursor_id) ORDER BY created_at DESC, id DESC LIMIT :limit + 1`
- Fetch limit+1 rows to determine `has_more`

### `shared/audit.py` — Full Implementation

- Insert into `audit_log` table within the tenant scope
- Accept optional `ip_address` from `event["requestContext"]["identity"]["sourceIp"]`

## Handler Pattern (Template for All Services)

Every Lambda handler should follow this exact pattern:

```python
"""{Service Name} Lambda handler.

See 00_CROSS_CUTTING_STANDARDS.md for mandatory conventions.
"""
import os
import time
import logging
from shared.logging_config import setup_logging
from shared.auth import get_tenant_context
from shared.responses import success, created, no_content, error_response, validation_error
from shared.exceptions import LogisticsBaseError
from shared.idempotency import check_idempotency, store_idempotency
from .service import {Service}Service

# Module-level init (runs once on cold start)
setup_logging()
logger = logging.getLogger(__name__)

# X-Ray tracing
from aws_xray_sdk.core import patch_all
patch_all()


def lambda_handler(event: dict, context) -> dict:
    start_time = time.time()
    request_id = event.get("requestContext", {}).get("requestId", "unknown")
    path = event.get("requestContext", {}).get("http", {}).get("path", "")
    method = event.get("requestContext", {}).get("http", {}).get("method", "")

    try:
        tenant_ctx = get_tenant_context(event)

        # Structured logging with context
        extra = {"request_id": request_id, "tenant_id": tenant_ctx.tenant_id}
        logger.info(f"→ {method} {path}", extra=extra)

        # Idempotency check for POST
        idempotency_key = None
        if method == "POST":
            idempotency_key = (event.get("headers") or {}).get("idempotency-key")
            cached = check_idempotency(idempotency_key)
            if cached:
                return cached

        # Route dispatch
        if method == "POST" and path == "/v1/{resource}":
            response = _handle_create(event, tenant_ctx, request_id)
        elif method == "GET" and path == "/v1/{resource}":
            response = _handle_list(event, tenant_ctx, request_id)
        # ... etc
        else:
            from shared.exceptions import ResourceNotFoundError
            response = error_response(ResourceNotFoundError("route", path), request_id=request_id)

        # Store idempotency for successful POST
        if method == "POST" and idempotency_key and response.get("statusCode", 500) < 400:
            store_idempotency(idempotency_key, response)

        return response

    except LogisticsBaseError as e:
        logger.warning(f"Business error: {e.error_code} - {e.message}")
        return error_response(e, instance=path, request_id=request_id)
    except Exception:
        logger.exception("Unhandled error")
        return error_response(
            LogisticsBaseError("Internal server error", "INTERNAL_ERROR", 500),
            instance=path, request_id=request_id,
        )
    finally:
        duration = (time.time() - start_time) * 1000
        logger.info(f"← {method} {path} {duration:.0f}ms", extra={"duration_ms": duration})
```

## Acceptance Criteria

- [x] `db.py`: Connection reuse works across Lambda invocations
- [x] `db.py`: `SET LOCAL app.current_tenant_id` is called before EVERY query
- [x] `db.py`: Transactions rollback on error
- [x] `auth.py`: Correctly parses Cognito JWT claims from API Gateway event
- [x] `auth.py`: Tenant suspension check, cached (**corrected 2026-11-11:** it is a *distributed* Redis cache — `DistributedCache` in `shared/distributed_cache.py`, not `shared/cache.py` — and the tenant-status TTL is **15s**, not 60s. The original criterion named the wrong mechanism and a TTL 4× too long; four comments in `shared/auth.py` repeated the 60s figure and have been corrected. Redis was chosen deliberately: an in-process cache is per-Lambda-instance, so a suspended tenant could keep working for the TTL on every warm instance independently.)
- [x] `auth.py`: `@require_roles` decorator blocks unauthorized access
- [x] `responses.py`: All response formats match the API contract spec
- [x] `responses.py`: Security headers included on every response (see Standards §1.4)
- [x] `responses.py`: `X-Request-Id` header included on every response
- [x] `responses.py`: `created()` includes `Location` header
- [x] `responses.py`: `no_content()` returns 204 with empty body
- [x] `events.py`: Publishes to correct EventBridge bus with full envelope including `request_id`
- [x] `pagination.py`: Cursor-based pagination produces correct SQL
- [x] `idempotency.py`: Checks and stores idempotency keys with 24h TTL
- [x] `cache.py`: TTL-based in-memory cache with per-key expiry
- [x] `circuit_breaker.py`: Tracks failures, opens circuit after threshold, recovers after timeout
- [x] `metering.py`: `record_usage()` publishes UsageRecorded events
- [x] `notifications.py`: `enqueue_notifications()` checks preferences before SQS enqueue; looks up `notification_template` per channel and embeds custom copy as `template_override` in SQS payload
- [x] `notifications.py`: `enqueue_notification()` (singular) accepts `locale: str = "en"` and includes it in the SQS message body so notification Lambdas select the correct template language
- [x] `webhook.py`: `fire_tenant_webhook()` signs outbound HTTP POST with HMAC-SHA256 (`X-ShipX-Signature-256: sha256=<hex>`); `test_fire_tenant_webhook()` sends a test event and returns `{success, status_code, error}`
- [x] `fx_rate.py` (2026-09-19): `get_effective_dollar_rate(tenant_id)` centralizes what used to be four independent `tenant_config['dollar_rate']` readers; base rate fetched live from Bybit's public P2P order book (`fetch_bybit_ngn_rate()`, circuit-breaker guarded), cached in Redis (`DistributedCache`, 10 min TTL) with a `platform_settings`-persisted last-known-good fallback for outages; `ssl_context.py::verified_ssl_context()` shares a small TLS-context helper with `paystack.py` rather than duplicating it a second time. See `02_shared_utilities.md`.
- [x] `cbm_rate.py` (2026-09-20): `get_cbm_rate_config(tenant_id)` + `compute_cbm_charge(cbm_by_unit, config)` centralize CBM freight pricing — a tenant admin picks a currency (USD/NGN) and either one flat rate or separate carton/bag/bale rates ("flat" is just the case where all three are equal, one code path, no mode branching in the money math). `normalize_package_unit()` folds any package type other than exact "bag"/"bale" into the carton bucket. Backward-compatible at read time with the pre-2026-09-20 single-rate shape — no data migration. See `02_shared_utilities.md`.
- [x] `logging_config.py`: Structured JSON formatter with service, environment, request_id, tenant_id
- [x] Handler pattern includes X-Ray tracing initialization
- [x] Handler pattern includes idempotency key handling for POST
- [ ] Handler pattern includes request timing and structured logging — **partially: structured logging is universal** (every handler goes through `shared/logging_config.py`), **but explicit request timing is in 4 of 14 handlers** (`auth`, `excel`, `payment_release`, `tracking`). `logging_config` only passes a caller-supplied `duration_ms` through; it does not measure. Audited 2026-11-11.
- [ ] All modules have comprehensive logging — **not met: 20 of 32 `shared/` modules bind a logger.** The remaining 12 are mostly pure helpers with nothing worth logging, so the gap may be correct — but "all" is not true, and this stays unchecked rather than being ticked on a generous reading. Audited 2026-11-11.
- [x] All functions have type hints

### `shared/url_safety.py` — added 2026-09-23

New shared module (SSRF guard for tenant-supplied webhook URLs). Full contract in
[02_shared_utilities.md](02_shared_utilities.md#sharedurl_safetypy-added-2026-09-23).
`shared/webhook.py` now delivers through `open_public_https()` instead of
`urllib.request.urlopen()`, and builds the signed request inside its `try` so a
malformed URL stored before this validation existed can no longer raise out of
`fire_tenant_webhook` (documented as never raising).

## `shared/db_credentials.py` — `ensure_app_role_password()` (2026-11-10)

Applies `logistics_app`'s password from `APP_DB_PASSWORD`, idempotently, after
every successful Alembic upgrade. Called from both migrate entrypoints:
`scripts/migrate.py` (the container image's `migrate` command, so Azure and
local/CI) and `services/migrate/handler.py` (AWS).

**Why it is not just migration 060.** 060 sets the same password, but Alembic
runs a migration once per database and 060's effect depends on an *environment
variable*, not on the schema. An environment that applied 060 before its secret
existed got the no-op branch, a role left NOLOGIN, and 060 permanently recorded
as applied — provisioning the secret afterwards changed nothing. Azure dev hit
exactly this and the phase-2 cutover failed authentication on every request.

Returns a status string (`"set"`, `"skipped-no-password"`, `"skipped-no-role"`)
which both entrypoints log, so a deploy says what it did to the credential.

An unset `APP_DB_PASSWORD` is not an error — an environment awaiting cutover has
no such secret, and refusing to migrate would block its deploy. The skip happens
*before* connecting, which `tests/unit/test_db_credentials.py` asserts directly.

The password is bound as a parameter into a transaction-local `set_config`, then
quoted by `format('%L')` inside a DO block: `ALTER ROLE` cannot take a bind
parameter, and the project forbids interpolating values into SQL text. A test
asserts the secret never appears in any statement string.

### `NOBYPASSRLS` requires SUPERUSER, so it is conditional (2026-11-10)

The first version of `ensure_app_role_password()` ran
`ALTER ROLE logistics_app NOBYPASSRLS` unconditionally. That **failed every Azure
deploy** with `must be superuser to change bypassrls attribute`, while passing
locally — the local Docker Postgres superuser can run it; a managed Flexible
Server / RDS admin login cannot.

Two changes:

1. **The statement is conditional.** `CREATE ROLE` defaults to NOBYPASSRLS, so
   the attribute is already correct and nothing is issued. It runs only when the
   role genuinely has BYPASSRLS, and then the error is allowed to propagate —
   an app role that bypasses RLS makes 059's policies inert.
2. **The password is committed first.** The two statements were one DO block, so
   the privilege error rolled the password back as well: a failed deploy *also*
   left the credential unset, two problems reported as one. Verified against a
   real non-superuser — `rolcanlogin` goes `false → true` even when the BYPASSRLS
   change raises.

Migration 060 carried the identical statement and the identical latent bug. It
escaped only because it took its no-op branch on the one managed server it ran
against; it is now guarded the same way.

Verified by simulating the managed-server privilege model locally — a
`CREATEROLE NOSUPERUSER` role — rather than trusting the local superuser:

| case | result |
|---|---|
| non-superuser, role already NOBYPASSRLS | `set`, app connects |
| non-superuser, old unconditional statement | `ERROR: must be superuser…` (the regression) |
| non-superuser, role **has** BYPASSRLS | raises `InsufficientPrivilege` — correct |
| superuser, role **has** BYPASSRLS | `set-and-stripped-bypassrls` |

## `shared/` additions — audit Phase 2 (2026-11-15)

(Same table as in `02_shared_utilities.md`.)

| Module | Purpose |
|---|---|
| `shared/auth.py` | `get_tenant_context` now confirms the user still has an active `tenant_user` row (`_check_user_active`, 401 / 503), and counts the tenant against its rate limit. New `evict_identity_cache(user_id)`; `_active_identity` is the strict cached lookup (raises on DB failure) and `resolve_identity_from_db` the tolerant wrapper the identity fallback keeps using. |
| `shared/origin_guard.py` | `trusted_origins()`, `assert_trusted_origin(event)` (403 `ORIGIN_NOT_ALLOWED`; a missing `Origin` is refused; fail closed when none is configured), `assert_json_content_type(event)` (415). Used by `services/auth/handler.py`. |
| `shared/rate_limit.py` | Fixed-window limiter: `hit`, `peek` + `record_failure` + `clear`, `hit_for_client`; named policies (`LOGIN_IP`, `LOGIN_FAILURES`, `REGISTER_IP`, `ONBOARDING_IP`, `TRACKING_IP`, `TRACKING_FAILURES`, `SESSION_IP`, `TENANT`, ...); `RATE_LIMIT_<NAME>` overrides and `RATE_LIMIT_ENABLED`. Counted in Redis, or with `RATE_LIMIT_BACKEND=postgres` (Azure, no Redis; 2026-12-07, ADR-015) the policies marked `postgres=True` (the guessing limits) in `rate_limit_window` (migration 104) and the flood limits not at all. Fails open, logging `rate_limiter_unavailable`. Identifiers are hashed in keys. |
| `shared/client_ip.py` | `client_ip(event)` (reads `requestContext.http.sourceIp` then `identity.sourceIp`), `resolve_client_ip(peer, xff, hops)`, `trusted_proxy_hops()` (`TRUSTED_PROXY_HOPS`). All handlers now use `client_ip` for `ip_address`. |
| `shared/notification_consent.py` | Pure policy: `ACCOUNT_EVENTS`, `OPERATIONAL_EVENTS`, `CONSENT_BOUND_EVENTS`, `is_consent_bound`, `permits`. |
| `shared/notifications.py` | `consent_verdict`, `ConsentVerdict`, `record_suppressed`; both enqueue paths apply them; channels are de-duplicated. |
| `shared/distributed_cache.py` | `incr_window` (atomic INCR + expiry in one Lua script) and `window_state`; **no client retries and a 5 s circuit breaker** (a Redis outage cost ~4 s per call before). |
| `shared/exceptions.py` / `shared/responses.py` | `UntrustedOriginError` (403), `UnsupportedMediaTypeError` (415), `RateLimitExceededError` (429, `retry_after`); `accepted()` (202); `error_response` sets `Retry-After`. |
| `shared/app_urls.py` | `origin_of` is now public (shared with the origin guard); new `login_url()`. |

## `shared/list_filters.py` (2026-11-16)

The invoice-list and container-list filters (`status`, dates, `q`, ...) as pure functions returning a WHERE clause and bound parameters. `services/billing/repository.py::list_billing_all`, `services/tracking/repository.py::list_containers` and `services/excel/repository.py::list_billing_for_export` / `list_containers_for_export` all build from them. Lives in `shared/` because each Lambda ships only its own `services/<name>/` plus the layer, so the excel service cannot import the billing or tracking repositories.

## `shared/` additions — tenant data export (audit BE-10, 2026-11-17)

- **`shared/tenant_data.py`** — the single inventory of tables holding a tenant's data, parent-first: `TENANT_TABLES` (each a `TenantTable(name, via=(fk_column, parent) | None, omit=…, decrypt=…)` with `select_sql()` / `delete_sql()`; names are checked to be plain SQL identifiers), `NOT_TENANT_DATA` (platform tables, with the reason), `redact_config(config_key, value)` (drops the webhook secret and the Paystack key), `table(name)`. The export reads it forwards, the cleanup deletes it backwards. `tests/unit/test_tenant_data.py` reads every migration and fails when a table is unaccounted for or the order breaks a foreign key: **add new tables here.**
- **`shared/tenant_export.py`** — the `tenant_offboarding_export` record: `export_prefix`, `object_key` (UUID-checked), `queue_export`, `latest_export`, `has_completed_export(tenant_id, since)`, `claim_next` (`SKIP LOCKED`), `mark_completed` / `mark_failed` / `mark_cancelled` (only from the right state), `cancel_open_exports`. `MAX_ATTEMPTS = 3`, `STALE_AFTER_MINUTES = 60`. PLATFORM scope throughout.
- **`shared/platform_audit.py`** — `insert_platform_audit(action, actor_id, target_tenant_id, details, ip_address)`, moved out of `services/tenant_management/repository.py` (which re-exports it) so platform jobs can write the platform trail.

## `shared/observability.py` — failure counters (audit OPS-04, 2026-11-17)

`record_failure(operation)` counts one failure that was caught and not re-raised; `record_outcome(operation, failed=)` counts an attempt and whether it failed (for a rate). Both write one log line through the normal JSON formatter in CloudWatch's Embedded Metric Format (namespace `ShipX`, dimensions `Environment` and `Operation`); on Azure the same line is queried in Log Analytics. Never raises. `operation` must be one of the fixed `OPERATIONS` (`invoice_generation`, `notification_enqueue`, `notification_send`, `audit_write`, `scheduled_job_step`, `tenant_deletion_refused`): a name is a billed metric dimension, so it is never built from data. The `shipx.metrics` logger is pinned at INFO so a higher `LOG_LEVEL` cannot switch the counts off. Called from `shared/audit.py`, `shared/platform_audit.py` (counts, then re-raises), `shared/notifications.py`, `services/billing` (invoice generation), `services/notification/service.py` (`log_sent` / `log_failed`), and the per-tenant and per-record catches of every scheduled job.

## `shared/uploads.py` — one set of upload rules (audit BE-12, 2026-11-17)

Every direct-to-storage upload goes through it: claim evidence, manifest evidence, payment-claim evidence, container documents and the packing-list import. `UploadPolicy(name, content_types, expires_in)` with three instances — `EVIDENCE` (JPEG, PNG, PDF; 1 h), `CONTAINER_DOCUMENT` (those plus WebP; 15 min), `SPREADSHEET_IMPORT` (`.xlsx`; 15 min), `TENANT_LOGO` (PNG, JPEG, WebP; 15 min; `max_bytes` 5 MB, the same as other uploads (owner decision 2026-11-24; was 1 MB); no SVG, which can carry script — FD-29). `policy.check_content_type(ct)` raises `BusinessRuleViolationError(rule_id="INVALID_CONTENT_TYPE")` and is called before any database read; `presign_upload(policy, tenant_id, segments, filename, ct)` checks again, builds `upload_key(...)` = `{tenant_id}/{segments...}/{safe_filename(filename)}` (the tenant ID must parse as a UUID; a segment that is empty or holds `/`, `\\` or `..` raises `ValueError`) and returns `PresignedUpload(key, expires_in, ticket)` with `as_response()`. A policy cannot be declared with `application/octet-stream`.

Changed behaviour: container documents no longer accept `application/octet-stream` (it let any file through the type check); the frontend now refuses a file the browser cannot type, in the upload dialog. ~~Known limits, not fixed here: no upload size is enforced anywhere (the per-service `_MAX_FILE_SIZE` constants were never read and are removed; runbook "Upload size is not limited"); the declared type binds the upload only on AWS S3 (SigV4) — an Azure SAS and the local Moto do not enforce it.~~ **Superseded 2026-11-17:** uploads are limited to 5 MB (`MAX_UPLOAD_BYTES`, every policy's `max_bytes`). `policy.check(content_type, size_bytes)` refuses a missing size (`ValidationError`) or one over the limit (`FILE_TOO_LARGE`) before any database work; `presign_upload(..., size_bytes)` passes it to the provider as `content_length`. `S3StorageProvider` uses SigV4 against real AWS (`Config(signature_version="s3v4")`; botocore's presign default can be SigV2, which signs nothing), so the URL signs `content-length;content-type;host` and S3 refuses a different size or type. Azure SAS cannot bind either, and local Moto uses SigV2: there, `check_stored_size(policy, key)` (missing → `UPLOAD_NOT_FOUND`, over → `FILE_TOO_LARGE`) guards where a file is used — payment-claim submit and both spreadsheet imports. ~~Evidence and container documents are not re-checked after upload on Azure.~~ **2026-11-19:** they are, by `confirm_stored_upload(policy, key)` at the new confirm routes (see below).

## Upload confirmation in `shared/uploads.py` (2026-11-19)

- `upload_key` now ends `{uuid4 hex}-{safe_filename}`: two uploads of one name to one record no longer share a key, so one cannot overwrite, or be deleted with, the other. `PresignedUpload.filename` carries the plain safe name for the row.
- `confirm_stored_upload(policy, key) -> int`: the stored size; nothing there → `UPLOAD_NOT_FOUND`; over `max_bytes` → the object is deleted, then `FILE_TOO_LARGE`. Used by the claim-evidence, manifest-evidence and container-document confirm routes.
- `StorageProvider.delete_object(key)` (S3: `delete_object`, the bucket's noncurrent-version rule purges the old version after 30 days; Azure: `delete_blob` with snapshots, a missing blob is not an error).

## Paging past empty sort values (2026-11-19)

**Ground-truth gap closed (found 2026-11-17):** `build_paginated_query` ignored a cursor whose sort value was NULL, so a list sorted by a column that is empty on some rows (invoices by billed date, with unbilled ones) restarted at page one once it reached them. Now every paginated list orders `NULLS LAST` in both directions, the cursor carries `sort_is_null: true` for an empty value, and the next page continues by id among the empty rows; a cursor on a real value also admits the empty rows after it. Visible change: empty values sort at the end even in descending order (Postgres had put them first). Applies to every list using `shared.pagination` (23 call sites). Tests: `tests/unit/test_pagination_walk.py::TestEmptySortValues` (walks page by page through SQLite; all 6 fail on the old code).

## `shared/` additions — platform admin audit Phase 0 (2026-11-28)

- **`shared/seats.py`**, `staff_seat_condition(alias="tenant_user")`: the one SQL rule for a staff seat: an active user with any staff role, primary or assigned in `tenant_user_role` (so a multi-role user whose primary role is customer still counts, as #195's quota check does), written as an `EXISTS` so nobody counts twice. It is used by the quota check, the tenant's plan page, the platform tenant list, the platform dashboard and metering's Usage tab (PA-03). `alias` must be a plain identifier, or it raises `ValueError`.
- **`shared/exceptions.py`**, `MaintenanceModeError`: a 503 with `error_code="MAINTENANCE_MODE"`, raised by `shared/auth._check_maintenance_mode` so the apps can show a maintenance screen (PA-01). It subclasses `ServiceUnavailableError`, so existing handling is unchanged.
- **`shared/platform_audit.py`**, `PlatformAuditAction` (StrEnum): every `action` value written to `platform_audit_log`. `tests/unit/test_platform_audit_actions.py` keeps it in step with the code and with `frontend/src/api/platformAuditActions.ts` (PA-05).
- **`shared/platform_roles.py`** (Phase 1, 2026-11-28): `PlatformRole` (`owner|admin|support|finance`), `PlatformPermission` (`read|tenant_lifecycle|support|plans|settings|admins|approve`), `ROLE_PERMISSIONS`, `APPROVER_ROLES` (owner, admin) and `permissions_for(role)` (an unknown role grants nothing). The one place that says what a platform role may do.
- **`shared/signing_secrets.py`** (2026-12-07, impersonation audit Phase 0): the ~~impersonation,~~ step-up and sign-in cookie secrets, one per purpose (impersonation retired 2026-12-08, Phase 3). Replaces `impersonation._get_signing_secret()` as step-up's key source and the `AUTH_TX_SECRET → IMPERSONATION_SECRET → ENTRA_CLIENT_ID → constant` chain in `services/auth/handler.py`. Fails closed (503) on Container Apps / Lambda when a secret is missing; `auth_verify.verify_impersonation` only reads it for an HS256 token and now raises `ServiceUnavailableError` for a missing secret or a failed session lookup instead of returning None.
- **`shared/support_session.py`** (2026-12-07, impersonation audit Phase 1): the limits on a support session beyond read-only (owner decisions IMD-1, IMD-2). `mask` (refund bank details, `services/refunds/repository._decrypt_refund_row`), `refuse_export` (called by `shared/auth.get_tenant_context` for a read-only context), and `current` (read by `shared/audit.log_audit`, which then writes `SUPPORT_SESSION_ACTIVITY` to the platform audit log under the platform admin instead of the tenant's `audit_log`). The session lives in the request's log context (`shared/logging_config.bind_support_session` / `current_support_session`), so it is reset with every request and stamps `support_session_id` on log lines. Phase 2 (2026-12-07): `record_access` / `list_access` / `route_template` keep the pages a session opened in `support_session_access` (migration 105); `http_routing.invoke_handler` records after the handler returns, from the event's claims because the handler has already cleared the log context. `impersonated_by` joins `support_session_id` on log lines; `metering.record_usage` and the tenant traffic limit in `auth.get_tenant_context` skip session requests (IM-19). `auth_verify.impersonation_authorizer_claims` lets `scripts/local_server.py` verify support tokens with the cloud's code (IM-15).
- **Support sessions without a token** (2026-12-08, impersonation audit Phase 3, ADR-016): `shared/auth._support_session_context` builds the context for a platform admin's request carrying `X-Support-Session` (owned, live session; support identity `support_session.SUPPORT_USER_ID`; read-only Tenant Admin). `shared/impersonation_sessions.get_live` returns the session's tenant and owner (replaces `is_live`). `support_session` gains `HEADER`, `SUPPORT_USER_ID`, `available()`, `requested_session_id`, `begin_request` and `mark_verified`; `record_access` reads the verified session, not claims. `auth_verify` is OIDC only (`verify_impersonation`, `impersonation_authorizer_claims` removed); `signing_secrets` loses `IMPERSONATION`; `exceptions.SupportSessionEndedError` (401 `SUPPORT_SESSION_ENDED`).
- **`shared/platform_identity.py`** (Phase 1b): `platform_issuer()`, `platform_pool_id()`, `platform_client_id()`, `is_platform_pool_token(claims)` (by verified `iss`), `mfa_required()` (`PLATFORM_MFA_REQUIRED`) and `token_shows_mfa(claims, auth_provider)` (AWS: the platform pool; Entra: `amr` or `acrs`). `CognitoClaimsMapper` reads a platform-pool token as `PLATFORM` / `platform_admin`; `shared.auth` raises `PlatformMfaRequiredError` (403 `PLATFORM_MFA_REQUIRED`) when MFA is required and missing; `auth_verify.verify_oidc_jwt` falls back to the platform pool's keys (and, since 2026-12-07, allows 60 s of clock skew, `CLOCK_SKEW_LEEWAY_SECONDS`; `oidc_rejection_reason` explains a refusal for logs); `shared.providers.get_platform_identity_provider()` returns a `CognitoIdentityProvider(user_pool_id=…)` bound to the platform pool (the ordinary provider on Entra).
- **`shared/job_runs.py`** (Phase 1c): `tracked_job(job)` decorator for scheduled handlers, writing one `job_run` row per run (best effort), and `count_result(result) -> (items, failures)`.
- **`shared/tenant_health.py`** (Phase 2a): `HealthInputs`, `score_tenant(inputs) -> (score, band, factors)`, `band_for(score)`, `limit_usage(inputs)`; the factor table is in the module docstring.
- **`shared/csv_safety.py`** (Phase 2a): `csv_safe(value)` and the formula prefixes, moved out of `services/excel/_tables.py` (which re-exports it) so the tenant-management Lambda can use it without openpyxl.
- **`shared/tier_limits.effective_limits_for(tenants)`** (Phase 2a): limits for many `(tenant_id, tier)` pairs in two settings reads.
- **`shared/responses.csv_file(content, filename, request_id)`** (Phase 2a): a 200 `text/csv` attachment with the standard headers.
- **`shared/tenant_admins.py`** (Phase 2b): `active_tenant_admins(tenant_id, *, scope=None)` → each active admin (primary or extra role, joined on `tenant_user_role.tenant_user_id`) with an email: `id`, `email`, `full_name`; reads under the tenant's scope unless `scope="PLATFORM"`. Replaces two copies of the query that joined on a non-existent `user_id` column (webhook failure emails, scheduled digests), which had never sent.
- **`shared/platform_audit.PlatformAuditAction`** (Phase 2b) gains `TENANT_SUSPENSION_SCHEDULED`, `TENANT_SUSPENSION_CANCELLED`, `TENANT_NOTE_ADDED|UPDATED|DELETED`, `TENANT_CONTACT_ADDED|UPDATED|REMOVED` (mirrored in `frontend/src/api/platformAuditActions.ts`).
- **`shared/platform_audit.PlatformAuditAction`** (Phase 2c) gains `TENANT_ADMIN_INVITE_RESENT`, `TENANT_ADMIN_PASSWORD_RESET`, `TENANT_ADMIN_SIGNED_OUT`, `TENANT_ADMIN_TRANSFERRED` (tenant admin recovery, `services/tenant_management/admin_recovery.py`).
- **`shared/tenant_data.NOT_TENANT_DATA`** (Phase 2b) lists `tenant_suspension`, `tenant_note`, `tenant_contact`: the platform's records about a tenant, deleted with it, not exported to it.
- **`shared/platform_directory.py`**: `resolve_platform_caller(subject, email, name) -> (platform_user_id, role)`, called by `shared.auth.get_tenant_context` for every platform request (through `shared.auth._resolve_platform_caller`, which test suites stub). Binds a console invite on first request, binds a seeded invite by email, bootstraps the first owner while there is none (advisory lock), refuses a disabled row (`PlatformAdminDisabledError`, 403) or a stranger (`PlatformAdminNotEnrolledError`, 403), and fails closed (503) when the directory cannot be read. 30-second Redis cache; `evict_platform_caller(subject)` after a change.
- **`shared/tenant_context.py`**: `TenantContext` gains `platform_user_id` and `platform_role`, and `has_platform_permission()` / `assert_platform_permission()` (False for any non-platform context).
- **`shared/auth.py`**: resolves platform callers as above, and `_assert_platform_write_outside_console` refuses a support or finance admin any write outside `/v1/platform` and `/v1/tenants`.
- **`shared/platform_audit.py`**: `insert_platform_audit(..., *, before_state=None, after_state=None)` stores both plus the bound `request_id`; `PlatformAuditAction` gains the directory, step-up and approval actions.
- **`shared/platform_mail.py`**: `send_platform_email(to, subject, text)` for approval and owner notices; honours the non-production allowlist, never raises.
- **`shared/logging_config.py`**: `current_request_id()` returns the bound request id.
- **`shared/exceptions.py`**: `PlatformAdminNotEnrolledError` (403 `PLATFORM_ADMIN_NOT_ENROLLED`) and `StepUpRequiredError` (403 `STEP_UP_REQUIRED`).

## `shared/` additions — platform admin audit Phase 3a (2026-11-29)

- **`shared/job_catalog.py`**: `JobSpec(name, label, description, schedule, expected_every_minutes, rerunnable)`, `JOBS`, `JOB_NAMES`, `get_job(name)`. The one list of scheduled jobs: `services/scheduled/run.py` accepts exactly these, the Operations page shows them, and a unit test checks both clouds' schedules against it.
- **`shared/job_runs.py`**: `tracked_job` now claims a queued row when the event carries `{"trigger": "manual", "run_id": ...}` (a scheduled run never does); `queue_manual_run(job, *, requested_by)` writes the `queued` row (raises on a database error, unlike the rest of the module); `fail_queued_run(run_id, reason)` closes one that could not start.
- **`shared/providers/base.py`**: two read/act ports for Operations (decision D7). `MetricsReader` (`queues()`, `read(signals, *, minutes) -> {signal: float | None}`) with `MetricSignal` (`api_requests`, `api_5xx`, `api_latency_p95_ms`, `db_connections`, `db_cpu_percent`, `cache_memory_percent`, `cache_evictions`) and the per-queue `queue_depth_signal(q)` / `dead_letter_signal(q)`; `JobTrigger` (`start(job, run_id)`); `parse_metric_queues(raw)` for `METRICS_QUEUES`.
- **Adapters**: `shared/providers/aws/cloudwatch.py` (`CloudWatchMetricsReader`, one `GetMetricData` call; env `METRICS_API_ID`, `METRICS_DB_CLUSTER_ID`, `METRICS_CACHE_CLUSTER_ID`, `METRICS_QUEUES`), `shared/providers/azure/monitor.py` (`AzureMonitorMetricsReader`, the Azure Monitor REST API with the managed identity, no new dependency; env `METRICS_AZURE_*_RESOURCE_ID`, `METRICS_QUEUES`), `shared/providers/aws/lambda_jobs.py` (`LambdaJobTrigger`, async invoke; env `SCHEDULED_JOB_FUNCTIONS`), `shared/providers/azure/container_jobs.py` (`ContainerAppJobTrigger`, Container App Job `start` with `JOB_RUN_ID`; env `SCHEDULED_JOB_RESOURCE_IDS`), `shared/providers/inline_jobs.py` (`InlineJobTrigger`, a thread, local dev only).
- **`shared/providers/__init__.py`**: `get_metrics_reader()` and `get_job_trigger()`, each `None` when this deployment configures none (`JOB_TRIGGER=inline` selects the thread).
- **`shared/redaction.py`**: `redact_contacts(text, limit=160)`: emails and phone-number-shaped digit runs replaced, one line, capped. For provider errors shown to platform staff.
- **`shared/distributed_cache.DistributedCache.ping()`**: Redis round trip in ms, or None (respects the circuit breaker).
- **`shared/rate_limit.GATEWAY_TEST`**: 10 real gateway tests per platform admin per hour.
- **`shared/platform_audit.PlatformAuditAction`** gains `GATEWAY_TESTED` and `JOB_RUN_STARTED`; **`shared/tenant_data.NOT_TENANT_DATA`** lists `notification_delivery_daily`.

## `shared/` additions — platform admin audit Phase 3b (2026-11-29)

- **`shared/maintenance.py`**: `check_request(method)` (raises `MaintenanceModeError` for the switch or a `full` window, `MaintenanceReadOnlyError` for a write during a `read_only` one), `current_state()` (cached up to 5 s and never past the next window boundary; None when the lookup fails, which lets requests through), `public_status()` (`{current, upcoming}` without ids), `evict()`. `shared/auth._check_maintenance_mode(method)` and `evict_maintenance_cache()` now delegate here.
- **`shared/exceptions.py`**: `MaintenanceModeError(message=None, ends_at=None)` and the new `MaintenanceReadOnlyError` (503 `MAINTENANCE_READ_ONLY`), each with a `maintenance` dict that `shared/responses.error_response` adds to the problem body.
- **`shared/rate_limit.STATUS_IP`**: 120 public maintenance-status reads per address per minute.
- **`shared/http_routing.py`**: `/v1/status` → `tenant_management`; `GET /v1/status/maintenance` is public.
- **`shared/platform_audit.PlatformAuditAction`** gains `MAINTENANCE_WINDOW_SCHEDULED|CANCELLED|ENDED`, `ANNOUNCEMENT_PUBLISHED|WITHDRAWN`; **`shared/tenant_data.NOT_TENANT_DATA`** lists `maintenance_window`, `platform_announcement`, `platform_announcement_read`.

## `shared/` additions — platform admin audit Phase 3c (2026-11-29)

- **`shared/impersonation_sessions.py`**: `is_live(session_id)` (ended, expired, or since 2026-12-07 its starter no longer `active` in the platform directory → False, via `LIVE_CONDITION`, which `impersonation.get_active_session` shares; cached 10 s; raises on a database error) and `evict(session_id)`. `shared/auth._check_impersonation_session` calls it for every impersonated request: no session id or a dead session → 401; a failed lookup → 503 (fail closed).
- **`shared/rate_limit.PLATFORM_LOOKUP`**: 60 cross-tenant lookups per platform admin per hour.
- **`shared/platform_audit.PlatformAuditAction.PLATFORM_LOOKUP`**.

## `shared/` changes — platform admin audit Phase 4a (2026-12-01)

- **`shared/tier_limits.py`**: limits come from plan versions: `get_effective_limits(tier, tenant_id)` = the tenant's subscribed version (else the tier's active version, else `TIER_LIMITS`) ⊕ its quota override; `get_all_plan_limits()` = each tier's active version; `effective_limits_for(pairs)` in three reads. Fails open to `TIER_LIMITS`. The `plan_limits` setting is no longer read (`PLAN_LIMITS_SETTING_KEY` kept for migration history).
  Since migration 101, active paid add-ons are added on top of the plan limit or override (`_addons`, `_add_addons`).
  The activity log window by plan lives here too (`AUDIT_LOG_VISIBLE_DAYS`, 2026-12-06).
- **`shared/platform_audit.PlatformAuditAction`** gains `PLAN_VERSION_CREATED`, `PLAN_PRICE_CHANGED`, `PLAN_SUBSCRIBERS_MOVED`, `SUBSCRIPTION_INVOICE_RECORDED|PAID|VOIDED`; `PLAN_LIMITS_UPDATED` is no longer written and left the list (older rows keep it).
- **`shared/tenant_data.NOT_TENANT_DATA`** lists `plan_version`, `tenant_subscription`, `subscription_invoice`.

## `shared/` changes — platform admin audit Phase 4b (2026-12-01)

- **`shared/tenant_admins.email_tenant_admins(tenant, subject, body, *, scope, include_primary_contact=False)`**: emails a platform notice to every active admin of a tenant (each copy addressed by name, deduplicated by address), optionally to its primary contact too; never raises; returns how many were sent. Used by suspension notices (moved from a private helper in `suspensions.py`), trial reminders and overdue-invoice reminders.
- **`shared/job_catalog.JOBS`** gains `subscription_billing` (hourly).
- **`shared/platform_audit.PlatformAuditAction`** gains `SUBSCRIPTION_INVOICE_REMINDER_SENT`, `NON_PAYMENT_SUSPENSION_PROPOSED`, `TRIAL_REMINDER_SENT`, `TRIAL_EXPIRED`, `TRIAL_CONVERTED`, `TRIAL_EXTENDED`.

## `shared/` changes — platform admin audit Phase 4c (2026-12-01)

- **New `shared/feature_flags.py`**: `resolve(default, plan_value, tenant_value)` (tenant, then plan, then default, with the source), `evaluate(tenant_id)` (every flag for one tenant in one query, cached `CACHE_SECONDS` = 30 per process; a failed read returns `{}`, every flag off), `is_enabled(key, tenant_id)`, `enabled_keys(tenant_id)`, `evict(tenant_id=None)`.
- **`shared/tier_limits.py`**: the per-tenant override step reads `tenant_limit_override` (active and unexpired, one row per dimension; `_overrides(tenant_ids)` in one query for any number of tenants) instead of the `quota_override:{tenant_id}` setting; `QUOTA_OVERRIDE_KEY_PREFIX` and `_read_setting` are gone.
- **`shared/platform_audit.PlatformAuditAction`** gains `QUOTA_OVERRIDE_LAPSED`, `FEATURE_FLAG_CREATED`, `FEATURE_FLAG_UPDATED`, `FEATURE_FLAG_DELETED`, `FEATURE_FLAG_TENANT_SET`, `FEATURE_FLAG_TENANT_CLEARED`.
- **`shared/tenant_data.NOT_TENANT_DATA`** lists `tenant_limit_override`, `feature_flag`, `feature_flag_tenant`.

## `shared/` changes — platform admin audit Phase 5a (2026-12-01)

- **New `shared/security_events.py`**: `record(kind, *, tenant_id, actor_ref, ip_address, detail)` writes one `security_event` row in the `PLATFORM` scope; never raises; at most once a minute per identical event per process; off where `SECURITY_EVENTS=off`. `fingerprint(value)` (12-hex sha256) for identifiers that must not be stored. `KINDS`.
- **Recording points**: `shared/rate_limit.hit`/`peek` (refusal; `hit` gains `ip_address=`, passed by `hit_for_client`), `TenantContext.assert_tenant_scope` and `assert_platform_permission`, `shared/auth._check_impersonation_session` (ended session).
- **`shared/logging_config`** gains `current_tenant_id()` and `current_user_id()` beside `current_request_id()`.
- **`shared/pagination.ALLOWED_SORT_FIELDS`** gains `occurred_at`.
- **`shared/platform_audit.PlatformAuditAction`** gains `PLATFORM_AUDIT_EXPORTED`; **`shared/tenant_data.NOT_TENANT_DATA`** lists `security_event`.

## `shared/` changes — platform admin audit Phase 5b (2026-12-01)

- **`shared/platform_audit.PlatformAuditAction`** gains `TENANT_DATA_DELETED` (written by the daily cleanup) and `ONBOARDING_REQUEST_NOTE_ADDED`.
- **`shared/tenant_data.NOT_TENANT_DATA`** lists `onboarding_request_stage` and `onboarding_request_note`.

## `shared/` changes — platform admin audit Phase 5c (2026-12-01)

- **`shared/notifications._get_custom_template`**: the tenant's template, else ShipX's platform default (`platform_default_templates()`, read once a minute per process; empty, so the built-in text, when unreadable), else None. `evict_platform_templates()` after an edit. A failed tenant read is now logged at WARNING.
- **`services/notification/service.py`** (used by the editors): `builtin_templates()`, `placeholders_in(text)`, `template_syntax_error(text)`, `COMMON_PLACEHOLDERS`.
- **`shared/platform_audit.PlatformAuditAction`** gains `NOTIFICATION_TEMPLATE_DEFAULT_SET|RESET`; **`shared/tenant_data.NOT_TENANT_DATA`** lists `platform_notification_template`.

## `shared/` changes — plan prices from one source (migration 096, 2026-12-03)

- **`shared/tier_limits.get_all_plan_pricing()`**: each tier's `{name, version, monthly_price_usd, monthly_price_ngn, description}` from its active plan version (an annual price counts a twelfth; `monthly_price_ngn` is `None` without a naira price). Falls back to `DEFAULT_PLAN_CATALOG` only when the read fails. The `plan_pricing` setting is no longer read (`PLAN_PRICING_SETTING_KEY` kept for migration history) and `_read_setting` is gone again (it had been restored only for that setting).

## `shared/` changes — journey audit Phase 0 (migration 107, 2026-12-08)

- **`shared/tenant_data.TENANT_TABLES`** gains `dva_unapplied_receipt` (after `payment_record`), so a tenant export carries its held DVA transfers and tenant deletion removes them.

## `shared/` changes — journey audit Phase 1a (2026-12-08)

- **`shared/credit_exposure.py`** (new): `customer_credit_exposure(tenant_id, customer_id) -> {unpaid_billing_ngn, active_carryover_ngn}`, with each debt counted once (NS-03). An invoice whose debt a carryover carries (`outstanding` or `applied`) is left out of the invoice sum. It replaces the two copies in `services/payment_release/repository.get_customer_credit_snapshot` and `services/tenant_management/repository.get_customer_credit_exposure`, which now call it.
- **`shared/credit_exposure.py`** (journey audit CU-03, Phase 1b): adds `OWED_STATUSES_SQL`, `debt_moved_sql(alias)` and `OWED_INVOICE_SQL`, fixed SQL fragments (no input) that define an owed invoice once. `shared/list_filters.overdue_condition` now leaves out an invoice whose debt moved, so the overdue stat and filter agree with it.

## `shared/` changes — journey audit Phase 1c (2026-12-08)

- **`shared/customer_notifications.py`** (new): `get_customer_contact` and `notify_customer`, one place to message a customer about their own record (channels plus bell). It never raises, so a notification failure cannot undo the money action that caused it. Used by `services/refunds`. Seven modules still hold their own copy of the contact lookup (billing, claims, notification, packing_list, payment_release, and the storage-reminder and release-expiry jobs); moving them here is a follow-up.
- **`shared/notification_consent.OPERATIONAL_EVENTS`** gains `refund_bank_details_received`, `refund_approved`, `refund_credited`, `refund_paid` and `refund_rejected`: messages about the customer's own money, sent whatever their marketing consent.

## `shared/` changes — journey audit Phase 2a (2026-12-09)

- **`shared/packing_list_visibility.py`** (new): `CUSTOMER_VISIBLE_STATUSES` and `customer_can_see(status)`. A customer sees approved packing lists and the ones waiting for approval; drafts and rejected lists stay hidden (CU-12, JD-6 A). Three services read it, so the rule lives once: the packing list service (list filter and detail 404), search (customer shipment results) and the excel service (packing list and loading receipt documents). See `08_api_packing_list.md`.

## `shared/` changes — journey audit Phase 2d (migration 111, 2026-12-09)

- **`shared/pickup_code`** also secures the code that confirms a customer's new phone or WhatsApp number (CU-22): the same six digits, HMAC and constant-time check, bound to `contact_change:{row id}` instead of a release note id. No code change beyond the docstring.
- **`shared/tenant_data.TENANT_TABLES`** gains `customer_contact_change` (after `customer_invite`), with `code_hash` omitted from exports.
- **`shared/notification_consent.ACCOUNT_EVENTS`** gains `contact_change_code` and `contact_changed`: a customer cannot opt out of a code they asked for, or of being told their number changed.

## `shared/` changes — journey audit Phase 2c (2026-12-09)

- **`shared/invites.has_recent_invite(tenant_id, customer_id, within)`** (new): a live invite created within `within`. The public sign-up's claim link (CU-10) is skipped while one exists, because every re-issue invalidates the previous link and sends another message. See `07_api_tenant_management.md`.

## `shared/` changes — journey audit Phase 3a (migration 112, 2026-12-09)

- **`shared/tenant_policies`**: `POLICY_KEYS` gains `claims` (`{window_days: 7}`) and `release_note` (`{validity_days: None}`); `reminder_days` defaults to `{storage_first_reminder: 7}` only (the final reminder follows the grace period, CU-18). New `release_note_validity_days(tenant_id, as_of_date=None)` (the set validity, else the grace period, else 14) and `release_note_valid_until(tenant_id, issued_on)`, used by every path that issues a release note (NS-04).

## `shared/` changes — journey audit Phase 3b (migration 113, 2026-12-10)

- **New `shared/storage_terms`**: one statement of the storage rule for the release note, the pickup message and the pickup check, so what the customer is told cannot drift from what the storage job charges (CU-14, JD-4).
  - `StorageTerms(started_on, grace_period_days, daily_fee_per_carton_ngn)`; `.free_until` (start + grace, the last free day), `.as_response()`, `.message_vars()`.
  - `storage_terms(tenant_id, started_on, as_of_date=None) -> StorageTerms | None`: `None` when the `storage_fee` policy is off, the plan lacks `automated_storage_fees`, the rate is not above zero, or the policy cannot be read. These are the cases in which the job charges nothing.
  - `NO_STORAGE_RESPONSE`: the response fields for a tenant without storage fees.
  - `unpaid_storage_ngn(storage_fees_ngn, balance_ngn) -> Decimal`: `max(0, min(fees, balance))`. Payments count against the goods first.
- **`shared/notification_consent`**: `storage_fees_started` is an operational event.

### Journey audit Phase 3d — CBM disputes after payment (2026-12-11)

- **`shared/tenant_policies`**: `POLICY_KEYS` gains `cbm_dispute` (`{paid_window_days: 14}`): how many days after the invoice date a paid invoice can still have its CBM disputed (JD-8). Validated (1–365) in `services/tenant_management/policies.py`; read by `services/billing/service._paid_dispute_window_days`. Migration 114 widens the `policy_key` CHECK.
- **`shared/notification_consent.OPERATIONAL_EVENTS`** gains `cbm_dispute_acknowledged`, `cbm_dispute_adjusted` and `cbm_dispute_upheld` (CU-16): messages about a dispute the customer filed, sent whatever their marketing preferences. They go through `shared/customer_notifications.notify_customer`.

### Tier 2 Finance Roles & SoD Phase 1 (2026-12-12)

- **`shared/tenant_context.py`**: Added `UserRole.ACCOUNTING_STAFF = "accounting_staff"` and `UserRole.FINANCE_MANAGER = "finance_manager"`, plus `FINANCE_ROLES` and `FINANCE_APPROVER_ROLES`.
- **`shared/role_permissions.py`**: Separated `billing.write` from `billing.read` (`nigeria_office_staff` keeps read-only single-invoice lookup; financial writes belong to Finance/Admin), added `accounting_staff` and `finance_manager` to the canonical permission matrix.
- **`shared/exceptions.py`**: `SelfApprovalForbiddenError` now accepts an optional custom `message` parameter so billing dispute repricing, credit-release approvals, and refund SoD checks return clear domain-specific error messages (`422 SELF_APPROVAL_FORBIDDEN`).

### Finance Phase 5 — Accounting Period Lock Guard (2026-12-12)

- **`shared/period_lock.py`**: Adds `assert_period_open(tenant_id, effective_date=None)` + `_is_period_closed(tenant_id, year, month)` to enforce closed-period write locks (`422 ACCOUNTING_PERIOD_CLOSED`) across `billing`, `payment_release`, and `refunds`.
