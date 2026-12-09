"""Per-client rate limits for public endpoints, and a per-tenant limit for authenticated traffic (audit SEC-03).

Before this the only limit was one stage-wide API Gateway throttle shared by every tenant, so one script could
flood sign-ups and onboarding leads, guess tracking-code and phone pairs, try passwords through the login proxy,
or use up the shared budget for everyone.

Each limit is a fixed window counted in Redis, keyed by who is being limited and what for. A *policy* names one
(`LOGIN_IP`, `TRACKING_FAILURES`, ...). Two shapes:

* `hit` counts every request and refuses the one that passes the limit. For flood limits (per IP, per tenant).
* `peek` + `record_failure` + `clear` count only failures. For guessing limits, where a user who gets it right
  must not be punished for typos: `peek` refuses a client already at its limit, `record_failure` counts a wrong
  guess, `clear` forgets the count after a success.

When refused, the request gets 429 with `Retry-After` (`RateLimitExceededError`).

**Fail open.** If Redis cannot be reached the request goes through, and `rate_limiter_unavailable` is logged at
ERROR (a log metric filter on that string is the alarm, OPS-04). The alternative, failing closed, would make
Redis an availability dependency of sign-in: a Redis blip would be a full outage. A limiter that is briefly off
costs protection for that long; it never takes the product down.

**Where Redis is not deployed** (Azure: ``enable_redis = false`` in every environment), Terraform sets
``RATE_LIMIT_BACKEND=postgres`` and the guessing limits are counted in the ``rate_limit_window`` table instead
(migration 104; impersonation audit IM-18, decision IMD-7, 2026-12-07): sign-in, wrong passwords, self-registration,
onboarding requests, tracking-phone guesses, platform lookups and gateway tests, the policies marked ``postgres``. Each
is a single upsert on a request that is rare and already slow. The flood limits (tracking reads, session calls,
status reads, per-tenant traffic) stay with Redis and are off on that backend: a database write on every request would
cost more than the limit protects. A database failure fails open like a Redis one.

**Where it does not run.** A Lambda outside the VPC cannot reach ElastiCache, and trying would add a connection
timeout to every request, so Terraform sets `RATE_LIMIT_ENABLED=false` there (the auth Lambda, which only talks
to Cognito). Those routes are throttled per route at API Gateway instead.

Configuration, all by environment variable:

    RATE_LIMIT_ENABLED         "false" turns the limiter off entirely (default on).
    RATE_LIMIT_BACKEND         "redis" (default) or "postgres".
    RATE_LIMIT_<POLICY>        "limit/window_seconds", e.g. RATE_LIMIT_LOGIN_IP=20/60. "off" disables one policy.

Keys never contain a raw email, tracking code or address: identifiers are hashed, so Redis (and anything that
dumps it) holds no personal data, only opaque counters that expire within the policy's window.
"""

import dataclasses
import hashlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Protocol

from shared.client_ip import client_ip
from shared.distributed_cache import DistributedCache
from shared.exceptions import RateLimitExceededError

logger = logging.getLogger(__name__)

ENABLED_ENV = "RATE_LIMIT_ENABLED"
BACKEND_ENV = "RATE_LIMIT_BACKEND"
_cache: DistributedCache = DistributedCache(default_ttl=60, key_prefix="ratelimit:")

# An outage is logged at most this often per process, so a Redis outage is one alarm and not a flood of lines.
_UNAVAILABLE_LOG_INTERVAL_SECONDS = 30.0
_last_unavailable_log = 0.0


@dataclass(frozen=True)
class RateLimit:
    """A named limit: `limit` events per fixed window of `window_seconds`."""

    name: str
    limit: int
    window_seconds: int
    # Counted in Postgres when Redis is not deployed: a guessing limit on a rare request (module docstring).
    postgres: bool = False


# The defaults the owner approved (2026-11-15). Each can be overridden by RATE_LIMIT_<NAME>.
LOGIN_IP = RateLimit("login_ip", 10, 60, postgres=True)  # login attempts per client address
LOGIN_FAILURES = RateLimit("login_failures", 5, 900, postgres=True)  # wrong passwords per username
REGISTER_IP = RateLimit("register_ip", 5, 3600, postgres=True)  # customer self-registrations per address
ONBOARDING_IP = RateLimit("onboarding_ip", 5, 3600, postgres=True)  # company onboarding requests per address
TRACKING_IP = RateLimit("tracking_ip", 30, 60)  # public tracking lookups per address
TRACKING_FAILURES = RateLimit("tracking_failures", 10, 3600, postgres=True)  # wrong-phone guesses per tracking code
SESSION_IP = RateLimit("session_ip", 60, 60)  # refresh / session / logout / sign-in redirect calls per address
TENANT = RateLimit("tenant", 600, 60)  # authenticated requests per tenant
STATUS_IP = RateLimit("status_ip", 120, 60)  # public maintenance-status reads per address (platform Phase 3b)
PLATFORM_LOOKUP = RateLimit("platform_lookup", 60, 3600, postgres=True)  # cross-tenant lookups per admin (Phase 3c)
GATEWAY_TEST = RateLimit("gateway_test", 10, 3600, postgres=True)  # real test sends per platform admin (Phase 3a)


class _WindowStore(Protocol):
    """Fixed-window counters: ``DistributedCache`` (Redis) or ``_PostgresWindows``. None from a read means unreachable."""

    def incr_window(self, key: str, window_seconds: int) -> tuple[int, int] | None: ...

    def window_state(self, key: str) -> tuple[int, int] | None: ...

    def delete(self, key: str) -> None: ...


class _PostgresWindows:
    """The ``rate_limit_window`` table (migration 104), with the same contract as ``DistributedCache``'s windows."""

    def incr_window(self, key: str, window_seconds: int) -> tuple[int, int] | None:
        """Count one event; ``(count, seconds left)``, or None if the database could not be reached."""
        rows = self._run(
            """
            INSERT INTO rate_limit_window AS w (key, count, window_ends_at)
            VALUES (%(key)s, 1, NOW() + make_interval(secs => %(window)s))
            ON CONFLICT (key) DO UPDATE SET
                count = CASE WHEN w.window_ends_at <= NOW() THEN 1 ELSE w.count + 1 END,
                window_ends_at = CASE WHEN w.window_ends_at <= NOW()
                                      THEN NOW() + make_interval(secs => %(window)s) ELSE w.window_ends_at END
            RETURNING count, GREATEST(CEIL(EXTRACT(EPOCH FROM window_ends_at - NOW())), 1)::int AS seconds_left
            """,
            {"key": key, "window": window_seconds},
            write=True,
        )
        return None if rows is None else (int(rows[0]["count"]), int(rows[0]["seconds_left"]))

    def window_state(self, key: str) -> tuple[int, int] | None:
        """``(count, seconds left)`` without counting, ``(0, 0)`` if there is no live window; None if unreachable."""
        rows = self._run(
            """
            SELECT count, GREATEST(CEIL(EXTRACT(EPOCH FROM window_ends_at - NOW())), 1)::int AS seconds_left
            FROM rate_limit_window WHERE key = %(key)s AND window_ends_at > NOW()
            """,
            {"key": key},
        )
        if rows is None:
            return None
        return (int(rows[0]["count"]), int(rows[0]["seconds_left"])) if rows else (0, 0)

    def delete(self, key: str) -> None:
        """Forget a counter. A failure is logged and dropped, as ``DistributedCache.delete`` does."""
        self._run("DELETE FROM rate_limit_window WHERE key = %(key)s RETURNING key", {"key": key}, write=True)

    @staticmethod
    def _run(query: str, params: dict[str, Any], *, write: bool = False) -> list[dict[str, Any]] | None:
        from shared.db import execute_with_tenant, execute_write_with_tenant_many
        from shared.tenant_context import PLATFORM_TENANT_ID

        try:
            if write:
                return execute_write_with_tenant_many(PLATFORM_TENANT_ID, query, params)
            return execute_with_tenant(PLATFORM_TENANT_ID, query, params)
        except Exception as exc:
            logger.warning("Rate-limit counter query failed: %s", type(exc).__name__)
            return None


_postgres: _WindowStore = _PostgresWindows()


def _store(policy: RateLimit) -> _WindowStore | None:
    """Where ``policy`` is counted, or None when this backend does not count it."""
    if os.environ.get(BACKEND_ENV, "redis").strip().lower() == "postgres":
        return _postgres if policy.postgres else None
    return _cache


def enabled() -> bool:
    """False when the limiter is switched off for this process."""
    return os.environ.get(ENABLED_ENV, "true").strip().lower() not in {"false", "0", "off", "no"}


def _effective(policy: RateLimit) -> RateLimit | None:
    """The policy with any environment override applied, or None if it is switched off."""
    raw = os.environ.get(f"RATE_LIMIT_{policy.name.upper()}", "").strip().lower()
    if not raw:
        return policy
    if raw == "off":
        return None
    try:
        limit_text, _, window_text = raw.partition("/")
        limit, window = int(limit_text), int(window_text)
        if limit < 1 or window < 1:
            raise ValueError("limit and window must be positive")
    except ValueError:
        logger.warning("Ignoring RATE_LIMIT_%s=%r: expected 'limit/window_seconds'", policy.name.upper(), raw)
        return policy
    return dataclasses.replace(policy, limit=limit, window_seconds=window)


def _key(policy: RateLimit, identifier: str) -> str:
    digest = hashlib.sha256(identifier.strip().lower().encode()).hexdigest()[:32]
    return f"{policy.name}:{digest}"


def _log_unavailable(policy: RateLimit) -> None:
    global _last_unavailable_log
    now = time.monotonic()
    if now - _last_unavailable_log >= _UNAVAILABLE_LOG_INTERVAL_SECONDS:
        _last_unavailable_log = now
        logger.error(
            "rate_limiter_unavailable: the counter store could not be reached, allowing requests (policy=%s)", policy.name
        )


def _report_refusal(policy: RateLimit, identifier: str, ip_address: str | None) -> None:
    """A refused request is a security event (platform audit Phase 5a): the policy and a hash of what it counted."""
    from shared import security_events

    security_events.record(
        "rate_limited",
        ip_address=ip_address,
        detail={"policy": policy.name, "key": security_events.fingerprint(identifier)},
    )


def hit(policy: RateLimit, identifier: str, *, ip_address: str | None = None) -> None:
    """Count one request against `identifier`; raise RateLimitExceededError once it is past the limit.

    ``ip_address`` is recorded with the security event when the limit is per client address.
    """
    if not enabled() or not identifier:
        return
    effective = _effective(policy)
    store = _store(effective) if effective is not None else None
    if effective is None or store is None:
        return
    state = store.incr_window(_key(effective, identifier), effective.window_seconds)
    if state is None:
        _log_unavailable(effective)
        return
    count, retry_after = state
    if count > effective.limit:
        logger.warning("Rate limit exceeded (policy=%s, key=%s)", effective.name, _key(effective, identifier)[-8:])
        _report_refusal(effective, identifier, ip_address)
        raise RateLimitExceededError(retry_after)


def peek(policy: RateLimit, identifier: str) -> None:
    """Raise RateLimitExceededError if `identifier` has already used up the limit, without counting."""
    if not enabled() or not identifier:
        return
    effective = _effective(policy)
    store = _store(effective) if effective is not None else None
    if effective is None or store is None:
        return
    state = store.window_state(_key(effective, identifier))
    if state is None:
        _log_unavailable(effective)
        return
    count, retry_after = state
    if count >= effective.limit:
        logger.warning("Rate limit exceeded (policy=%s, key=%s)", effective.name, _key(effective, identifier)[-8:])
        _report_refusal(effective, identifier, None)
        raise RateLimitExceededError(retry_after or effective.window_seconds)


def record_failure(policy: RateLimit, identifier: str) -> None:
    """Count one failure against `identifier`. Never raises: the request that failed has already been answered."""
    if not enabled() or not identifier:
        return
    effective = _effective(policy)
    store = _store(effective) if effective is not None else None
    if effective is None or store is None:
        return
    if store.incr_window(_key(effective, identifier), effective.window_seconds) is None:
        _log_unavailable(effective)


def clear(policy: RateLimit, identifier: str) -> None:
    """Forget `identifier`'s count, for after a success."""
    if not enabled() or not identifier:
        return
    effective = _effective(policy)
    store = _store(effective) if effective is not None else None
    if effective is not None and store is not None:
        store.delete(_key(effective, identifier))


def hit_for_client(policy: RateLimit, event: dict[str, Any]) -> None:
    """`hit` keyed by the request's client address.

    An unknown address is not limited: lumping every request with no address into one bucket would
    let a handful of them lock everybody out.
    """
    address = client_ip(event)
    if address:
        hit(policy, address, ip_address=address)
