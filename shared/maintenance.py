"""Is ShipX in maintenance right now, and how? (platform audit Phase 3b, C-21, PA-01, decision D9.)

Two sources, checked on every tenant request by ``shared/auth.get_tenant_context``:

* **The emergency switch**, the ``maintenance_mode`` platform setting: a full stop, on until someone turns it off.
* **Maintenance windows** (``maintenance_window``): scheduled, ``full`` or ``read_only``, in force while
  ``starts_at <= now < ends_at``. The state is worked out from the times on each check, so a window begins and ends on
  time with no job involved.

``full`` refuses every tenant request with 503 ``MAINTENANCE_MODE``. ``read_only`` serves ``GET``, ``HEAD`` and
``OPTIONS`` and refuses everything else with 503 ``MAINTENANCE_READ_ONLY``. Platform admins and read-only
impersonation sessions are never blocked (the caller decides that). Both errors carry the window's message and end.

The state is cached in Redis for at most 5 seconds and never past the next window boundary, so a window starts within a
second or so of ``starts_at``. A failed database read lets the request through, as before: the maintenance lookup is
not a security check, and failing it closed would turn a database blip into a full outage.
"""

import json
import logging
import math
from datetime import UTC, datetime
from typing import Any

from shared.distributed_cache import DistributedCache
from shared.exceptions import MaintenanceModeError, MaintenanceReadOnlyError

logger = logging.getLogger(__name__)

CACHE_SECONDS = 5
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
UPCOMING_DAYS = 7
_cache = DistributedCache(default_ttl=CACHE_SECONDS, key_prefix="platform_maint:")
_STATE_KEY = "state"

_STATE_SQL = """
    SELECT
        (SELECT value FROM platform_settings WHERE key = 'maintenance_mode' LIMIT 1) AS switch,
        (SELECT json_build_object('id', id, 'mode', mode, 'message', message, 'starts_at', starts_at, 'ends_at', ends_at)
           FROM maintenance_window
          WHERE status = 'scheduled' AND starts_at <= NOW() AND ends_at > NOW()
          ORDER BY starts_at LIMIT 1) AS current,
        (SELECT json_build_object('id', id, 'mode', mode, 'message', message, 'starts_at', starts_at, 'ends_at', ends_at)
           FROM maintenance_window
          WHERE status = 'scheduled' AND starts_at > NOW() AND starts_at < NOW() + make_interval(days => %(days)s)
          ORDER BY starts_at LIMIT 1) AS upcoming,
        NOW() AS now
"""


def _switch_on(raw: Any) -> bool:
    return raw is True or str(raw).strip().lower() == "true"


def _read_state() -> dict[str, Any]:
    from shared.db import execute_with_tenant
    from shared.tenant_context import PLATFORM_TENANT_ID

    rows = execute_with_tenant(PLATFORM_TENANT_ID, _STATE_SQL, {"days": UPCOMING_DAYS})
    row = rows[0] if rows else {}
    current = row.get("current")
    upcoming = row.get("upcoming")
    if _switch_on(row.get("switch")):
        current = {"id": None, "mode": "full", "message": None, "starts_at": None, "ends_at": None, "source": "switch"}
    elif current:
        current = {**current, "source": "window"}
    return {"current": current or None, "upcoming": upcoming or None, "now": row.get("now")}


def _ttl(state: dict[str, Any]) -> int:
    """Cache no longer than ``CACHE_SECONDS`` and never past the next start or end."""
    now = _as_datetime(state.get("now")) or datetime.now(UTC)
    boundaries = [
        _as_datetime((state.get("current") or {}).get("ends_at")),
        _as_datetime((state.get("upcoming") or {}).get("starts_at")),
    ]
    seconds = [(b - now).total_seconds() for b in boundaries if b is not None]
    soonest = min([CACHE_SECONDS, *seconds])
    return max(1, math.ceil(soonest))


def _as_datetime(value: Any) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def current_state() -> dict[str, Any] | None:
    """``{"current": {...} | None, "upcoming": {...} | None}``, cached; None when the lookup failed."""
    cached = _cache.get(_STATE_KEY)
    if cached is not None:
        try:
            return dict(json.loads(cached))
        except (TypeError, ValueError):
            pass
    try:
        state = _read_state()
    except Exception as exc:
        logger.warning("Maintenance state lookup failed: %s", type(exc).__name__)
        return None
    _cache.set(_STATE_KEY, json.dumps(state, default=str), ttl=_ttl(state))
    return state


def evict() -> None:
    """Forget the cached state now (after the switch is toggled or a window is scheduled, cancelled or ended)."""
    _cache.delete(_STATE_KEY)


def check_request(method: str) -> None:
    """Refuse a tenant request that maintenance does not allow.

    Raises:
        MaintenanceModeError: A full stop (the switch, or a ``full`` window) is in force.
        MaintenanceReadOnlyError: A ``read_only`` window is in force and ``method`` writes.
    """
    state = current_state()
    current = (state or {}).get("current")
    if not current:
        return
    message = current.get("message")
    ends_at = current.get("ends_at")
    if current.get("mode") == "full":
        raise MaintenanceModeError(message=message, ends_at=ends_at)
    if method.upper() not in READ_METHODS:
        raise MaintenanceReadOnlyError(message=message, ends_at=ends_at)


def public_status() -> dict[str, Any]:
    """What the apps show: the window in force and the next one within a week. No tenant data, no ids.

    Read by the unauthenticated ``GET /v1/status/maintenance`` so the sign-in page and a blocked app can show it.
    """
    state = current_state() or {}

    def view(window: dict[str, Any] | None) -> dict[str, Any] | None:
        if not window:
            return None
        return {k: window.get(k) for k in ("mode", "message", "starts_at", "ends_at")}

    return {"current": view(state.get("current")), "upcoming": view(state.get("upcoming"))}
