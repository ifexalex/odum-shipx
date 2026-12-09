"""JWT authorizer claim extraction and role-based access control.

Extracts TenantContext from API Gateway event authorizer claims (Cognito JWT).
See 00_CROSS_CUTTING_STANDARDS.md §8 for security standards.
"""

import logging
from collections.abc import Callable
from functools import wraps
from typing import Any

from shared import providers, rate_limit, support_session
from shared.distributed_cache import DistributedCache
from shared.exceptions import (
    AuthenticationRequiredError,
    PlatformMfaRequiredError,
    ResourceNotFoundError,
    ServiceUnavailableError,
    SupportSessionEndedError,
    TenantOffboardedError,
    TenantSuspendedError,
)
from shared.logging_config import bind_log_context, bind_support_session
from shared.platform_identity import is_platform_pool_token, token_shows_mfa
from shared.platform_identity import mfa_required as platform_mfa_required
from shared.providers import get_claims_mapper
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext, UserRole

logger = logging.getLogger(__name__)

# Role values that are valid (used for parsing cognito:groups)
_VALID_ROLES: set[str] = {r.value for r in UserRole}

# Distributed Redis cache for tenant status — consistent across all Lambda instances.
# TTL 15s (see default_ttl below): this bounds how long a SUSPENDED tenant keeps
# being served, so it is a security window, not just a performance knob. Redis
# rather than an in-process cache precisely because an in-process one is
# per-instance — every warm Lambda would expire it independently.
# On Redis failure, get() returns None and the caller falls through to DB.
_tenant_status_cache: DistributedCache = DistributedCache(default_ttl=15, key_prefix="tenant_status:")
# Subject (IdP oid/sub) → "{tenant_id}:{primary_role}:{role1,role2,...}" for a user
# with an ACTIVE tenant_user row, or "" when there is none. Serves two callers:
# the identity fallback for tokens that carry no tenant claim, and the per-request
# active-user + authoritative-role check (_check_user_active).
_identity_cache: DistributedCache = DistributedCache(default_ttl=60, key_prefix="identity:")
# Companion cache storing comma-separated authoritative roles from `tenant_user_role`
# for the same subject (evicted alongside `_identity_cache` in `evict_identity_cache`).
_identity_roles_cache: DistributedCache = DistributedCache(default_ttl=60, key_prefix="identity_roles:")


def _check_maintenance_mode(method: str = "GET") -> None:
    """Refuse a tenant request that maintenance does not allow (the switch or a window; ``shared/maintenance.py``)."""
    from shared import maintenance

    maintenance.check_request(method)


_PLATFORM_ROUTE_PREFIX = "/v1/platform"


def _live_support_session(session_id: str, platform_user_id: str) -> str:
    """The tenant a caller's support session reads, after checking it is live and theirs (impersonation audit Phase 3).

    Raises:
        SupportSessionEndedError: (401) the session does not exist, has ended or expired, its starter is no longer
            active, or another admin started it.
        ServiceUnavailableError: (503, fail closed) the session cannot be looked up.
    """
    import uuid

    from shared import impersonation_sessions, security_events

    try:
        uuid.UUID(session_id)
    except ValueError as exc:
        raise SupportSessionEndedError() from exc
    try:
        live = impersonation_sessions.get_live(session_id)
    except Exception as exc:
        logger.warning("Support session check failed: %s", type(exc).__name__)
        raise ServiceUnavailableError("Could not verify the support session. Try again shortly.") from exc
    if live is None:
        security_events.record("ended_session_token", detail={"session_id": session_id})
        raise SupportSessionEndedError()
    if live.platform_user_id != platform_user_id:
        logger.warning("Refused support session %s: the caller did not start it", session_id)
        security_events.record("permission_refused", detail={"session_id": session_id, "reason": "not_session_owner"})
        raise SupportSessionEndedError()
    return live.tenant_id


def _support_session_context(event: dict[str, Any], session_id: str, subject: str, platform_user_id: str) -> TenantContext:
    """The context of a request made in a support session: the session's tenant, read as the support identity.

    Owner decisions IMD-4 (b) and IMD-5 (b), 2026-12-08: the platform admin's own verified sign-in plus the session
    they started, never a token of its own, and never one of the tenant's users. Read-only, no exports, no maintenance
    check, no tenant traffic limit or tenant MFA policy (none of them are the tenant's), and the tenant must be active.
    """
    tenant_id = _live_support_session(session_id, platform_user_id)
    _check_tenant_active(tenant_id)
    ctx = TenantContext(
        tenant_id=tenant_id,
        user_id=support_session.SUPPORT_USER_ID,
        role=UserRole.TENANT_ADMIN,
        roles=frozenset({UserRole.TENANT_ADMIN}),
        impersonated_by=subject,
        session_id=session_id,
        read_only=True,
    )
    bind_log_context(tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    bind_support_session(session_id, subject)
    # Before the refusals below, so a refused write or export is recorded on the session too (IM-09).
    support_session.mark_verified(support_session.SupportSession(session_id=session_id, impersonated_by=subject))
    http = event.get("requestContext", {}).get("http", {})
    assert_not_read_only(ctx, http.get("method", "") or event.get("httpMethod", ""))
    # Nor may a session take the tenant's data away as a file (impersonation audit IM-06, IMD-2).
    support_session.refuse_export(str(http.get("path") or event.get("rawPath") or event.get("path") or ""))
    return ctx


def _request_path(event: dict[str, Any]) -> str:
    http = (event.get("requestContext") or {}).get("http") or {}
    return str(http.get("path") or event.get("rawPath") or event.get("path") or "")


def evict_maintenance_cache() -> None:
    """Forget the cached maintenance state immediately after an admin toggles the switch or changes a window."""
    from shared import maintenance

    maintenance.evict()


def get_tenant_context(event: dict[str, Any]) -> TenantContext:
    """Extract and validate tenant context from an API Gateway proxy event.

    Reads JWT claims injected by the authorizer at:
        event["requestContext"]["authorizer"]["claims"]        (REST API v1 / local)
        event["requestContext"]["authorizer"]["jwt"]["claims"] (HTTP API v2 JWT)
        event["requestContext"]["authorizer"]["lambda"]        (HTTP API v2 REQUEST authorizer)
        event["requestContext"]["authorizer"]["<key>"]         (REQUEST authorizer / flat context)

    Cognito JWT claim structure:
        sub               → user_id
        custom:tenant_id  → tenant_id
        cognito:groups    → comma-separated list of "{tenant_id}:{role}" strings

    Support sessions (impersonation audit Phase 3, IMD-4 (b)): a platform admin's request to a tenant route that names
    a session in ``X-Support-Session`` reads that session's tenant, read-only, as ``support_session.SUPPORT_USER_ID``
    (``_support_session_context``). The header is ignored on platform routes and from anyone but a platform admin.
    """
    try:
        authorizer: dict[str, Any] = event.get("requestContext", {}).get("authorizer", {})
        # HTTP API v2 JWT authorizer: requestContext.authorizer.jwt.claims
        # HTTP API v2 REQUEST authorizer (payload 2.0): requestContext.authorizer.lambda
        # REST API v1 / local simulation: requestContext.authorizer.claims
        # Direct/flat REQUEST authorizer context: requestContext.authorizer directly
        raw_lambda = authorizer.get("lambda")
        lambda_ctx: dict[str, Any] = raw_lambda if isinstance(raw_lambda, dict) else {}
        claims: dict[str, Any] = (
            authorizer.get("jwt", {}).get("claims", {})
            or authorizer.get("claims", {})
            or (lambda_ctx if lambda_ctx.get("sub") or lambda_ctx.get("oid") else {})
            or (authorizer if authorizer.get("sub") or authorizer.get("oid") else {})
        )
        if not claims:
            raise AuthenticationRequiredError()

        mapper = get_claims_mapper()
        user_id: str = mapper.user_id(claims)
        tenant_id: str = mapper.tenant_id(claims)

        if not user_id:
            raise AuthenticationRequiredError()

        # No tenant claim in the token → resolve it from tenant_user by subject.
        # Entra External ID does not emit the custom-claims provider's output
        # (see resolve_identity_from_db), so for tenant-scoped users the claim is
        # simply absent; the DB holds the same authoritative answer. A platform
        # admin never reaches here — mapper.tenant_id derives PLATFORM from the
        # group claim.
        db_role: str | None = None
        db_roles: frozenset[UserRole] | None = None
        if not tenant_id:
            resolved = resolve_identity_from_db(user_id)
            if resolved is None:
                raise AuthenticationRequiredError()
            tenant_id, db_role = resolved[0], resolved[1]
            db_roles = _cached_db_roles(user_id)
            user_id = _canonical_user_id(user_id)

        roles = _parse_roles(claims, tenant_id)
        role = _parse_primary_role(claims, roles)
        # The token carried no tenant/role claims — trust the full DB role set.
        if db_roles:
            roles = db_roles
            role = UserRole(db_role) if (db_role in _VALID_ROLES and UserRole(db_role) in db_roles) else min(db_roles)
        elif db_role is not None and db_role in _VALID_ROLES:
            role = UserRole(db_role)
            roles = frozenset({role}) if roles == frozenset({UserRole.CUSTOMER}) else roles | {role}

    except AuthenticationRequiredError:
        raise
    except Exception as exc:
        logger.warning("Failed to parse JWT claims: %s", exc)
        raise AuthenticationRequiredError() from exc

    # Tenant suspension check, 15s distributed (Redis) cache — see
    # _tenant_status_cache; not in-memory, and not 60s.
    if tenant_id != PLATFORM_TENANT_ID:
        http = (event.get("requestContext") or {}).get("http") or {}
        _check_maintenance_mode(str(http.get("method") or event.get("httpMethod") or "GET"))
        _check_tenant_active(tenant_id)
        # A token is a signed claim that was true when it was issued. Without this a
        # deactivated user, an erased customer, or a demoted admin keeps their old
        # access until the token expires.
        if db_role is None:
            checked = _check_user_active(user_id, tenant_id)
            if checked is not None:
                active_primary, active_roles = checked
                user_id = _canonical_user_id(user_id)
                if active_roles:
                    roles = active_roles
                    role = (
                        UserRole(active_primary)
                        if (active_primary in _VALID_ROLES and UserRole(active_primary) in active_roles)
                        else min(active_roles)
                    )
        # One tenant's traffic must not be able to starve the others: API Gateway's throttle is shared by
        # all of them. Counted only for a request that got this far, so a revoked token costs the tenant nothing.
        # A support session's reading never gets here: it is not the tenant's traffic (impersonation audit IM-19).
        rate_limit.hit(rate_limit.TENANT, tenant_id)
        # Tenant MFA policy enforcement (Phase 3, TC-13, D6) — active when TENANT_MFA_ENFORCEMENT=true.
        from services.tenant_management.security import check_tenant_mfa_policy

        check_tenant_mfa_policy(tenant_id, roles, claims, providers.AUTH_PROVIDER)

    # A platform-group token is not enough on its own: the caller must be an active admin in the platform directory,
    # whose role then decides what they may do (platform audit Phase 1, C-28). Fail-closed on a lookup failure.
    platform_user_id: str | None = None
    platform_role: str | None = None
    platform_pool = False
    if tenant_id == PLATFORM_TENANT_ID and UserRole.PLATFORM_ADMIN in roles:
        # Multi-factor sign-in first (Phase 1b, D3): a password alone never reaches the directory.
        platform_pool = is_platform_pool_token(claims)
        if platform_mfa_required() and not token_shows_mfa(claims, providers.AUTH_PROVIDER):
            raise PlatformMfaRequiredError()
        platform_user_id, platform_role = _resolve_platform_caller(
            user_id,
            str(claims.get("email") or claims.get("preferred_username") or "") or None,
            str(claims.get("name") or "") or None,
        )
        support_session_id = support_session.requested_session_id(event)
        if support_session_id and not _request_path(event).startswith(_PLATFORM_ROUTE_PREFIX):
            return _support_session_context(event, support_session_id, user_id, platform_user_id)
        http = event.get("requestContext", {}).get("http", {})
        _assert_platform_write_outside_console(
            platform_role, http.get("method", "") or event.get("httpMethod", ""), http.get("path", "")
        )

    ctx = TenantContext(
        tenant_id=tenant_id,
        user_id=user_id,
        role=role,
        roles=roles,
        platform_user_id=platform_user_id,
        platform_role=platform_role,
        platform_pool=platform_pool,
    )

    # Bind trace context the moment identity is known, from this single
    # chokepoint, so every downstream log line carries tenant_id/user_id
    # without each handler wiring it. request_id is bound separately at the
    # handler entry point, which also calls clear_log_context() first so a
    # reused Lambda execution environment cannot leak the previous request.
    bind_log_context(tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    # Always bound, so a request outside a session never inherits one from a reused execution context. A session's
    # requests return from _support_session_context, which binds the session and enforces read-only and no exports.
    bind_support_session(None, None)

    return ctx


def _resolve_platform_caller(subject: str, email: str | None, name: str | None) -> tuple[str, str]:
    """Indirection over ``shared.platform_directory`` so handler test suites can stub the directory in one place."""
    from shared.platform_directory import resolve_platform_caller

    return resolve_platform_caller(subject, email, name)


# Roles whose platform permissions include writes to tenant data. Platform routes check their own permission per
# route; this is the backstop for the few tenant routes outside /v1/platform that accept a platform admin.
_PLATFORM_ROLES_THAT_MAY_WRITE = frozenset({"owner", "admin"})
_PLATFORM_CONSOLE_PREFIXES = ("/v1/platform", "/v1/tenants")


def _assert_platform_write_outside_console(platform_role: str | None, method: str, path: str) -> None:
    """Deny a support or finance admin any write outside the platform console's own routes."""
    from shared.exceptions import InsufficientPermissionsError

    if method in ("", "GET", "HEAD", "OPTIONS") or path.startswith(_PLATFORM_CONSOLE_PREFIXES):
        return
    if platform_role not in _PLATFORM_ROLES_THAT_MAY_WRITE:
        raise InsufficientPermissionsError(f"Your platform role ({platform_role or 'none'}) does not allow this.")


def assert_not_read_only(ctx: Any, method: str) -> None:
    """Raise BusinessRuleViolationError if this is a read-only impersonation session
    and the HTTP method is mutating.

    Call this at the top of any handler that performs writes, before business logic.
    This is the safety net for impersonated sessions that bypass per-endpoint checks.
    """
    if getattr(ctx, "read_only", False) and method not in ("GET", "HEAD", "OPTIONS"):
        from shared.exceptions import BusinessRuleViolationError

        raise BusinessRuleViolationError(
            "Impersonation sessions are read-only — mutating requests are not allowed",
            rule_id="IMPERSONATION_READ_ONLY",
        )


def _parse_roles(claims: dict[str, Any], tenant_id: str) -> frozenset[UserRole]:
    """Extract every assigned role from the identity provider's group claim.

    Groups format: "{tenant_id}:{role}" e.g. "abc-123:tenant_admin"
    Platform admins belong to the "platform_admin" group (no tenant prefix).
    Falls back to {UserRole.CUSTOMER} if no matching group is found. Unlike
    the single-role parsing this replaces, every matching group is kept —
    not just the first — so staff can hold more than one role at once.

    The raw claim shape is read by the cloud's `ClaimsMapper`; this function
    keeps the cloud-agnostic `{tenant_id}:{role}` interpretation.
    """
    groups = get_claims_mapper().groups(claims)

    # Platform admin group has no tenant prefix
    if "platform_admin" in groups:
        return frozenset({UserRole.PLATFORM_ADMIN})

    # Collect every group that matches "{tenant_id}:{role}"
    prefix = f"{tenant_id}:"
    roles = {
        UserRole(group[len(prefix) :]) for group in groups if group.startswith(prefix) and group[len(prefix) :] in _VALID_ROLES
    }

    return frozenset(roles) if roles else frozenset({UserRole.CUSTOMER})


def _parse_primary_role(claims: dict[str, Any], roles: frozenset[UserRole]) -> UserRole:
    """Determine the user's primary/active role.

    Read from the primary-role claim (kept in sync with `tenant_user.role`
    by the tenant management service on every role change). Falls back to a
    deterministic member of `roles` if the claim is absent, stale, or names a
    role the user no longer holds — the group claim carries no ordering
    guarantee, so "first matching group" (the pre-multi-role behavior) is
    replaced with a stable, reproducible choice.
    """
    primary_claim = get_claims_mapper().primary_role(claims)
    if primary_claim in _VALID_ROLES:
        primary = UserRole(primary_claim)
        if primary in roles:
            return primary
    return min(roles)


# Process-local fallback for roles & canonical user_id populated on every DB lookup
# in `_active_identity()`, so role-downgrade enforcement and Entra multi-role staff
# resolution NEVER fail open when Redis is disabled (`enable_redis = false`) or evicts keys.
_local_identity_roles: dict[str, frozenset[UserRole]] = {}
_local_canonical_ids: dict[str, str] = {}
_local_sub_aliases: dict[str, set[str]] = {}


def _canonical_user_id(user_id: str) -> str:
    return _local_canonical_ids.get(user_id, user_id)


def _cached_db_roles(user_id: str) -> frozenset[UserRole] | None:
    """Return the authoritative DB role set for `user_id` (Redis first, then process-local fallback)."""
    raw = _identity_roles_cache.get(user_id)
    if raw:
        parsed = frozenset(UserRole(r) for r in str(raw).split(",") if r in _VALID_ROLES)
        if parsed:
            return parsed
    return _local_identity_roles.get(user_id)


def _active_identity(user_id: str) -> tuple[str, str] | None:
    """Return (tenant_id, primary_role) from the user's ACTIVE `tenant_user` row, or None when there is none.

    Matches both ``tu.id`` and ``tu.cognito_sub`` (supporting Entra-migrated users) and stores the
    full assigned role set in both Redis and the process-local fallback so role downgrades and
    multi-role staff resolution work even when Redis is disabled.
    """
    cached = _identity_cache.get(user_id)
    if cached is not None:
        if cached == "":  # negative result cached — do not re-query every request
            return None
        tenant_id, _, role = str(cached).partition(":")
        return (tenant_id, role) if tenant_id and role else None

    from shared.db import execute_with_tenant

    rows = execute_with_tenant(
        tenant_id=PLATFORM_TENANT_ID,  # spans tenants, like the status check
        query=(
            "SELECT tu.id, tu.tenant_id, tu.role, "
            "COALESCE(ARRAY_AGG(tur.role) FILTER (WHERE tur.role IS NOT NULL), ARRAY[tu.role]) AS roles "
            "FROM tenant_user tu "
            "LEFT JOIN tenant_user_role tur ON tur.tenant_user_id = tu.id "
            "WHERE (tu.id::text = %s OR tu.cognito_sub = %s) AND tu.status = 'active' "
            "GROUP BY tu.id, tu.tenant_id, tu.role "
            "LIMIT 1"
        ),
        params=(user_id, user_id),
    )
    if not rows:
        _identity_cache.set(user_id, "")
        _identity_roles_cache.delete(user_id)
        _local_identity_roles.pop(user_id, None)
        _local_canonical_ids.pop(user_id, None)
        return None
    canonical_uid = str(rows[0].get("id") or user_id)
    tenant_id = str(rows[0]["tenant_id"])
    role = str(rows[0]["role"])
    raw_roles = rows[0].get("roles") or [role]
    valid_role_strs = sorted({str(r) for r in raw_roles if str(r) in _VALID_ROLES})
    if role in _VALID_ROLES and role not in valid_role_strs:
        valid_role_strs.append(role)
    role_set = frozenset(UserRole(r) for r in valid_role_strs)
    _identity_cache.set(user_id, f"{tenant_id}:{role}")
    if valid_role_strs:
        _identity_roles_cache.set(user_id, ",".join(valid_role_strs))
        _local_identity_roles[user_id] = role_set
        _local_identity_roles[canonical_uid] = role_set
    _local_canonical_ids[user_id] = canonical_uid
    if canonical_uid != user_id:
        _local_sub_aliases.setdefault(canonical_uid, set()).add(user_id)
    return tenant_id, role


def resolve_identity_from_db(user_id: str) -> tuple[str, str] | None:
    """Resolve (tenant_id, primary_role) for an IdP subject straight from `tenant_user`."""
    try:
        return _active_identity(user_id)
    except Exception as exc:
        logger.warning("Identity resolution failed for subject %s: %s", user_id, exc)
        return None


def resolve_identity_roles_from_db(user_id: str) -> tuple[str, str, list[str]] | None:
    """Resolve ``(tenant_id, primary_role, roles_list)`` for an IdP subject from ``tenant_user``."""
    resolved = resolve_identity_from_db(user_id)
    if resolved is None:
        return None
    tenant_id, primary_role = resolved
    role_set = _cached_db_roles(user_id)
    roles_list = sorted(r.value for r in role_set) if role_set else [primary_role]
    return tenant_id, primary_role, roles_list


def evict_identity_cache(*identifiers: str | None) -> None:
    """Forget the cached identity and roles for one or more user identifiers (plus tracked sub aliases)."""
    keys: set[str] = set()
    for ident in identifiers:
        if ident:
            key = str(ident)
            keys.add(key)
            keys.update(_local_sub_aliases.pop(key, set()))
    for key in keys:
        _identity_cache.delete(key)
        _identity_roles_cache.delete(key)
        _local_identity_roles.pop(key, None)
        _local_canonical_ids.pop(key, None)


def _check_user_active(user_id: str, tenant_id: str) -> tuple[str, frozenset[UserRole]] | None:
    """Deny a token whose user has no active `tenant_user` row in the token's tenant.

    Returns ``(primary_role, roles)`` from the live DB row so ``get_tenant_context``
    enforces immediate role downgrades even when Redis is disabled.
    """
    try:
        identity = _active_identity(user_id)
    except Exception as exc:
        logger.error("User status check failed for %s — denying request (fail-closed): %s", user_id, exc)
        raise ServiceUnavailableError("User status check unavailable") from exc
    if identity is None:
        logger.warning("Denied token for user %s: no active tenant_user row", user_id)
        raise AuthenticationRequiredError()
    if identity[0].lower() != tenant_id.lower():
        logger.warning("Denied token for user %s: the token's tenant is not the user's tenant", user_id)
        raise AuthenticationRequiredError()
    db_roles = _cached_db_roles(user_id)
    if db_roles:
        return identity[1], db_roles
    return None


def _check_tenant_active(tenant_id: str) -> None:
    """Check whether a tenant is active. Raises TenantSuspendedError or
    TenantOffboardedError if not.

    Results are cached for 15 seconds per tenant (``_tenant_status_cache``) to
    avoid a DB hit on every request. That TTL is the window in which a tenant
    suspended in the database is still served, so it is deliberately short.
    Raises ServiceUnavailableError if the DB is unavailable (fail-closed).
    """
    # Check cache first
    cached_status = _tenant_status_cache.get(tenant_id)
    if cached_status is not None:
        if cached_status == "suspended":
            raise TenantSuspendedError(tenant_id)
        if cached_status == "offboarded":
            raise TenantOffboardedError(tenant_id)
        if cached_status == "not_found":
            raise ResourceNotFoundError("tenant", tenant_id)
        return

    try:
        from shared.db import execute_with_tenant

        rows = execute_with_tenant(
            tenant_id=PLATFORM_TENANT_ID,  # admin scope to bypass RLS for status check
            query="SELECT status FROM tenant WHERE id = %s LIMIT 1",
            params=(tenant_id,),
        )
        if not rows:
            _tenant_status_cache.set(tenant_id, "not_found")
            raise ResourceNotFoundError("tenant", tenant_id)
        status: str = rows[0]["status"]
        _tenant_status_cache.set(tenant_id, status)
        if status == "suspended":
            raise TenantSuspendedError(tenant_id)
        if status == "offboarded":
            raise TenantOffboardedError(tenant_id)
    except (TenantSuspendedError, TenantOffboardedError, ResourceNotFoundError):
        raise
    except Exception as exc:
        # DB unavailable — fail-closed: deny the request rather than allowing
        # a suspended/offboarded tenant through during an outage.
        logger.error(
            "Tenant status check failed for %s — denying request (fail-closed): %s",
            tenant_id,
            exc,
        )
        raise ServiceUnavailableError("Tenant status check unavailable") from exc


def require_roles(*roles: UserRole) -> Callable[..., Any]:
    """Decorator: validates the caller has one of the specified roles.

    Injects a `tenant_ctx` keyword argument into the decorated function.
    The decorated function MUST accept `event` as its first positional argument.

    Usage:
        @require_roles(UserRole.TENANT_ADMIN, UserRole.PLATFORM_ADMIN)
        def handler(event, context, *, tenant_ctx: TenantContext):
            ...
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(func)
        def wrapper(event: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            ctx = get_tenant_context(event)
            ctx.assert_role(*roles)
            return func(event, *args, tenant_ctx=ctx, **kwargs)

        return wrapper

    return decorator
