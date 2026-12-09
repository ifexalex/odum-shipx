# ADR-015: Guessing limits are counted in Postgres where Redis is not deployed

**Status:** Accepted (2026-12-07, owner decision IMD-7 in the impersonation audit, finding IM-18).
**Related:** ADR-007 (amends it), `shared/rate_limit.py`, migration 104 (`rate_limit_window`),
`infrastructure/azure/modules/container_app/main.tf` (`RATE_LIMIT_BACKEND`), `services/scheduled/data_cleanup.py`,
`docs/runbook.md`.

## Context

ADR-007 counts every limit in Redis and fails open when Redis cannot be reached. Azure runs without Redis in every
environment (`enable_redis = false`: classic Azure Cache for Redis is retiring and blocked on some subscriptions), and
the container app receives `REDIS_HOST=""`. So on Azure every limit failed open on every request. Nothing limited
password guessing at sign-in or step-up, wrong-phone guesses on a tracking code, or the platform's cross-tenant lookup.
The only sign was a `rate_limiter_unavailable` line every 30 seconds per process.

The options were: deploy a Redis (Azure Managed Redis, a new paid dependency per environment); keep the limits off
and rely on Entra's own lockout (which covers neither tracking nor the lookup); or count in the database every
request already reaches.

## Decision

* **A second counter store, chosen by `RATE_LIMIT_BACKEND`** (`redis` by default, `postgres`). Terraform sets it
  from `enable_redis`, so no deploy step changes. Both stores have the same contract (`incr_window`, `window_state`,
  `delete`), so the limiter's logic and its two shapes (flood and guessing) are unchanged.
* **Postgres counts only the guessing limits**, the policies with `postgres=True`: sign-in per address, wrong
  passwords per username (sign-in and step-up), self-registration and onboarding requests per address, wrong-phone
  guesses per tracking code, platform lookups and gateway tests per admin. Each is a rare request where one upsert
  is cheap.
* **The flood limits stay Redis-only** and are off on the Postgres backend: tracking reads, cookie and session
  calls, the public status read and per-tenant traffic. Writing a row on every request would put the database on
  the hot path of exactly the traffic a flood limit exists to absorb. Front Door and the platform's per-route limits
  remain in front of them.
* **One row per window.** `rate_limit_window (key PRIMARY KEY, count, window_ends_at)`, keys hashed exactly as in
  Redis. A single `INSERT … ON CONFLICT DO UPDATE` counts and resets an ended window atomically. The daily
  `data_cleanup` job deletes ended rows.
* **Fail open, as with Redis.** A database error is logged and the request goes through with
  `rate_limiter_unavailable`; a request that cannot reach the database will fail on its own anyway.

## Consequences

* Sign-in, step-up, tracking and lookup guessing are limited on Azure for the first time.
* The guessing limits now share the database's availability and add one small write to each rare request. A
  tracking lookup adds one indexed read (`peek`).
* A limiter query inside an open transaction for another scope raises in `shared.db`; the store catches it and
  fails open. No caller runs the limiter inside a transaction today.
* Turning Redis on for an environment moves every limit back to Redis on the next deploy. The Postgres rows are
  left to expire and be purged.
