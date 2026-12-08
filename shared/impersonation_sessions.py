"""Is a support (impersonation) session still live, and whose is it? (platform audit Phase 3c, impersonation audit.)

Since impersonation audit Phase 3 (IMD-4 (b), 2026-12-08) a session is proven on every request by the platform admin's
own sign-in plus the session id in ``X-Support-Session``; ``shared.auth.get_tenant_context`` asks here which tenant the
session reads and which admin started it. The answer is cached for ``CACHE_SECONDS`` per session and evicted when a
session is ended (``evict``), so an ended session stops working at once on the instance that ended it and within that
many seconds elsewhere. This is a security check: a lookup failure raises, and the caller refuses the request.

A session is live only while the admin who started it is still active in the platform directory (impersonation audit
IM-05): disabling an admin stops their support sessions even if ending them failed.
"""

from dataclasses import dataclass

from shared.distributed_cache import DistributedCache

CACHE_SECONDS = 10
_cache = DistributedCache(default_ttl=CACHE_SECONDS, key_prefix="imp_live:")
_NOT_LIVE = "0"

# What makes a session row live, for a query that aliases ``impersonation_session`` as ``s``. A session from before the
# platform directory (migration 076) has no ``platform_user_id``; those expired long ago but are not refused for it.
LIVE_CONDITION = """
    s.ended_at IS NULL AND s.expires_at > NOW()
    AND (s.platform_user_id IS NULL
         OR EXISTS (SELECT 1 FROM platform_user pu WHERE pu.id = s.platform_user_id AND pu.status = 'active'))
"""


@dataclass(frozen=True)
class LiveSession:
    """A live session: the tenant it reads and the platform admin (directory id) who started it."""

    tenant_id: str
    platform_user_id: str


def get_live(session_id: str) -> LiveSession | None:
    """The session if it is neither ended nor expired and its starter is active, else None. Raises on a DB error."""
    from shared.db import execute_with_tenant
    from shared.tenant_context import PLATFORM_TENANT_ID

    cached = _cache.get(session_id)
    if cached is not None:
        return _decode(str(cached))
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"""
        SELECT s.target_tenant_id, s.platform_user_id FROM impersonation_session s
        WHERE s.id = %s AND {LIVE_CONDITION} LIMIT 1
        """,
        (session_id,),
    )
    live = (
        LiveSession(tenant_id=str(rows[0]["target_tenant_id"]), platform_user_id=str(rows[0]["platform_user_id"]))
        if rows and rows[0].get("platform_user_id")
        else None
    )
    _cache.set(session_id, f"{live.tenant_id}|{live.platform_user_id}" if live else _NOT_LIVE)
    return live


def _decode(cached: str) -> LiveSession | None:
    tenant_id, _, platform_user_id = cached.partition("|")
    return LiveSession(tenant_id=tenant_id, platform_user_id=platform_user_id) if platform_user_id else None


def evict(session_id: str) -> None:
    """Forget the cached answer (after ending the session)."""
    _cache.delete(session_id)
