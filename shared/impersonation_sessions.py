"""Is an impersonation session still live? (platform audit Phase 3c, C-23.)

An impersonation token is a signed claim that a session was open when it was minted; it stays valid until it expires
(30 minutes). Ending a session from the console has to stop it sooner, so ``shared.auth.get_tenant_context`` asks here
on every impersonated request. The answer is cached for ``CACHE_SECONDS`` per session and evicted when a session is
ended (``evict``), so an ended session stops working at once on the instance that ended it and within that many seconds
elsewhere. This is a security check: a lookup failure raises, and the caller refuses the request.

A session is live only while the admin who started it is still active in the platform directory (impersonation audit
IM-05): disabling an admin stops their support sessions even if ending them failed.
"""

from shared.distributed_cache import DistributedCache

CACHE_SECONDS = 10
_cache = DistributedCache(default_ttl=CACHE_SECONDS, key_prefix="imp_live:")

# What makes a session row live, for a query that aliases ``impersonation_session`` as ``s``. A session from before the
# platform directory (migration 076) has no ``platform_user_id``; those expired long ago but are not refused for it.
LIVE_CONDITION = """
    s.ended_at IS NULL AND s.expires_at > NOW()
    AND (s.platform_user_id IS NULL
         OR EXISTS (SELECT 1 FROM platform_user pu WHERE pu.id = s.platform_user_id AND pu.status = 'active'))
"""


def is_live(session_id: str) -> bool:
    """Whether the session is neither ended nor expired. Raises on a database error."""
    from shared.db import execute_with_tenant
    from shared.tenant_context import PLATFORM_TENANT_ID

    cached = _cache.get(session_id)
    if cached is not None:
        return cached == "1"
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"SELECT 1 AS live FROM impersonation_session s WHERE s.id = %s AND {LIVE_CONDITION} LIMIT 1",
        (session_id,),
    )
    live = bool(rows)
    _cache.set(session_id, "1" if live else "0")
    return live


def evict(session_id: str) -> None:
    """Forget the cached answer (after ending the session)."""
    _cache.delete(session_id)
