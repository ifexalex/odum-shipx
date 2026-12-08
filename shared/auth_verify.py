"""Bearer-token verification shared by the AWS Lambda authorizer and the
container (Azure Container Apps) in-process auth middleware.

On AWS, API Gateway runs ``services/authorizer/handler.py`` as a REQUEST
authorizer; on Azure there is no API Gateway, so the container's HTTP app runs
the same verification in-process before dispatching. Both call
:func:`build_authorizer_claims`, which returns the flat, Cognito-shaped claims
dict that ``shared.auth.get_tenant_context`` expects at
``requestContext.authorizer`` (keys: ``sub``, ``custom:tenant_id``,
``cognito:groups``, plus the impersonation markers when present).

Token types accepted, in order:
  1. An OIDC RS256 JWT verified against a JWKS endpoint (Cognito today; Entra
     once ``OIDC_JWKS_URL`` / ``OIDC_AUDIENCE`` point at it).
  2. A ShipX HS256 impersonation token (validated + checked live in the DB).

Environment variables:
  OIDC_JWKS_URL   — JWKS endpoint; falls back to COGNITO_JWKS_URL.
  OIDC_AUDIENCE   — expected audience (app client id); falls back to COGNITO_AUDIENCE.

The raw-claim shape is interpreted downstream by the active cloud's
``ClaimsMapper`` (``shared.providers.get_claims_mapper``); this module only
verifies the signature and normalises the claims into the authorizer contract.
"""

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

#: Seconds of clock difference tolerated on ``iat`` / ``nbf`` / ``exp``. With none, a token checked within a second of
#: being issued (an Entra step-up sign-in, verified straight after the code exchange) was refused as "not yet valid"
#: whenever the identity provider's clock ran slightly ahead of ours.
CLOCK_SKEW_LEEWAY_SECONDS = 60

# Cache PyJWKClient per JWKS URL so each request does not perform a fresh outbound
# JWKS fetch (PyJWKClient caches keys internally for 300s by default).
_JWKS_CLIENTS: dict[str, Any] = {}


def _jwks_url() -> str:
    """Return the configured JWKS endpoint (OIDC_JWKS_URL, else COGNITO_JWKS_URL)."""
    return os.environ.get("OIDC_JWKS_URL") or os.environ.get("COGNITO_JWKS_URL", "")


def _audience() -> str:
    """Return the expected token audience (OIDC_AUDIENCE, else COGNITO_AUDIENCE)."""
    return os.environ.get("OIDC_AUDIENCE") or os.environ.get("COGNITO_AUDIENCE", "")


def _issuer() -> str:
    """Return the expected token issuer (OIDC_ISSUER, else COGNITO_ISSUER)."""
    return os.environ.get("OIDC_ISSUER") or os.environ.get("COGNITO_ISSUER", "")


def _get_jwks_client(jwks_url: str) -> Any:
    client = _JWKS_CLIENTS.get(jwks_url)
    if client is None:
        from jwt import PyJWKClient

        client = PyJWKClient(jwks_url, cache_keys=True)
        _JWKS_CLIENTS[jwks_url] = client
    return client


def verify_oidc_jwt(token: str) -> dict[str, Any] | None:
    """Return decoded claims if ``token`` is a valid OIDC RS256 JWT, else None.

    Verifies signature, expiry, audience (fail-closed: requires OIDC_AUDIENCE /
    COGNITO_AUDIENCE), issuer (fail-closed outside local/test when OIDC_ISSUER /
    COGNITO_ISSUER is absent), and rejects both Cognito access tokens
    (`token_use != "id"`) and Entra access tokens (`scp` claim present).

    A token the tenant pool does not accept is tried against the platform admins' Cognito pool
    (``PLATFORM_COGNITO_JWKS_URL`` / ``COGNITO_PLATFORM_CLIENT_ID`` / ``PLATFORM_COGNITO_ISSUER``, platform audit
    Phase 1b), whose tokens the claims mapper reads as a platform admin. Its issuer is always required.
    """
    claims = _verify_with(token, _jwks_url(), _audience(), _issuer())
    if claims is not None:
        return claims
    platform_jwks = os.environ.get("PLATFORM_COGNITO_JWKS_URL", "").strip()
    platform_audience = os.environ.get("COGNITO_PLATFORM_CLIENT_ID", "").strip()
    platform_issuer = os.environ.get("PLATFORM_COGNITO_ISSUER", "").strip()
    if platform_jwks and platform_audience and platform_issuer:
        return _verify_with(token, platform_jwks, platform_audience, platform_issuer)
    return None


def _verify_with(token: str, jwks_url: str, audience: str, issuer: str) -> dict[str, Any] | None:
    """Verify ``token`` against one identity provider's keys, audience and issuer; None when it does not verify."""
    try:
        return _decode_with(token, jwks_url, audience, issuer)
    except Exception as exc:
        logger.debug("OIDC JWT verification failed: %s", exc)
        return None


def _decode_with(token: str, jwks_url: str, audience: str, issuer: str) -> dict[str, Any]:
    """Verify ``token`` against one identity provider; raise saying why when it does not verify."""
    import jwt

    env = os.environ.get("ENVIRONMENT", "").strip().lower()
    if not jwks_url or not audience:
        raise _NotVerifiedError("no JWKS URL or audience configured")
    if not issuer and env not in ("", "local", "test"):
        logger.warning("OIDC_ISSUER / COGNITO_ISSUER is not configured in environment=%s — rejecting token", env)
        raise _NotVerifiedError("no issuer configured")
    jwks_client = _get_jwks_client(jwks_url)
    signing_key = jwks_client.get_signing_key_from_jwt(token)
    decode_kwargs: dict[str, Any] = {
        "algorithms": ["RS256"],
        "audience": audience,
        "leeway": CLOCK_SKEW_LEEWAY_SECONDS,
        "options": {"verify_aud": True},
    }
    if issuer:
        decode_kwargs["issuer"] = issuer
    claims = jwt.decode(token, signing_key.key, **decode_kwargs)
    # Reject Cognito access tokens (only ID tokens carry tenant/role claims).
    if claims.get("token_use") is not None and claims.get("token_use") != "id":
        raise _NotVerifiedError("a Cognito access token, not an ID token")
    # Reject Entra access tokens (ID tokens never carry delegated OAuth scopes).
    if claims.get("scp") is not None:
        raise _NotVerifiedError("an Entra access token, not an ID token")
    return dict(claims)


class _NotVerifiedError(Exception):
    """A token this module refuses for a reason of its own (not a PyJWT error)."""


def oidc_rejection_reason(token: str) -> str:
    """Say why :func:`verify_oidc_jwt` refuses ``token``: the error class and message, never a claim value.

    For a refusal that needs explaining in the logs (a failed step-up). Not on the request path: every request whose
    token is an impersonation token is refused by the OIDC check first, and that is expected.
    """
    try:
        _decode_with(token, _jwks_url(), _audience(), _issuer())
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return "verifies"


def verify_impersonation(token: str) -> dict[str, Any] | None:
    """Return claims if ``token`` is a valid, still-active ShipX impersonation
    token, else None.

    Validates the HS256 signature, confirms the impersonation session has not
    been ended or expired in the DB, and verifies that the token's tenant, user,
    role, and platform_admin claims match the authoritative DB session row.

    Only a token that does not verify (wrong algorithm, bad signature, expired, malformed) is a quiet None: every
    other token reaches here after OIDC verification fails, so that is the ordinary case. A token that is not HS256
    never touches the signing secret, so a missing secret cannot turn an expired sign-in into a 503.

    Raises:
        ServiceUnavailableError: (503, fail closed) when the signing secret is missing on a deployed runtime or the
            session cannot be looked up (impersonation audit IM-03; before 2026-12-07 both were logged at DEBUG and
            answered with a 401 that dropped the support session).
    """
    import jwt

    from shared.exceptions import ServiceUnavailableError

    try:
        if jwt.get_unverified_header(token).get("alg") != "HS256":
            return None
    except jwt.InvalidTokenError:
        return None

    from services.tenant_management.impersonation import (
        get_active_session,
        verify_impersonation_token,
    )

    try:
        claims = verify_impersonation_token(token)
    except jwt.InvalidTokenError as exc:
        logger.debug("Impersonation token did not verify: %s", type(exc).__name__)
        return None
    if "impersonated_by" not in claims or "session_id" not in claims:
        return None

    try:
        session = get_active_session(claims["session_id"])
    except Exception as exc:
        logger.warning("Impersonation session %s lookup failed: %s", claims["session_id"], type(exc).__name__)
        raise ServiceUnavailableError("Could not verify the support session. Try again shortly.") from exc
    if not session:
        logger.warning("Impersonation session %s is not active", claims["session_id"])
        return None
    if (
        str(session.get("target_tenant_id") or "") != str(claims.get("tenant_id") or "")
        or str(session.get("target_user_id") or "") != str(claims.get("sub") or "")
        or str(session.get("platform_admin_id") or "") != str(claims.get("impersonated_by") or "")
        or str(session.get("target_role") or "tenant_admin") != str(claims.get("role") or "")
        or not bool(session.get("read_only", True))
    ):
        logger.warning("Impersonation session %s claim mismatch — rejecting token", claims["session_id"])
        return None
    return claims


def _oidc_claims_to_context(claims: dict[str, Any]) -> dict[str, Any]:
    """Project verified OIDC claims into the authorizer-context shape.

    Passes the verified claims through unchanged except for mirroring API
    Gateway's HTTP-API-v2 flattening of the list-valued ``cognito:groups`` claim
    to a comma-joined string. The claims are interpreted downstream by the active
    cloud's ``ClaimsMapper``, so the provider-specific keys must survive: Cognito
    reads ``sub`` / ``custom:tenant_id`` / ``cognito:groups``, while Entra reads
    ``oid`` / ``tenant_id`` / ``role`` / ``groups`` (GUIDs). Projecting to only the
    Cognito keys (as this did originally) dropped every Entra claim, so on Azure
    the mapper saw an empty identity and every authenticated request 401'd.
    """
    context = dict(claims)
    groups = context.get("cognito:groups")
    if isinstance(groups, list):
        context["cognito:groups"] = ",".join(groups)
    return context


def _impersonation_claims_to_context(claims: dict[str, Any]) -> dict[str, Any]:
    """Project impersonation claims into the authorizer-context shape.

    Emits both Cognito (`custom:tenant_id`, `cognito:groups`) and Entra
    (`oid`, `tenant_id`, `role`, `groups`) keys so impersonation works identically
    regardless of `CLOUD_PROVIDER`, and passes the impersonation markers through
    for fail-closed read-only enforcement.
    """
    sub = claims.get("sub", "")
    tenant_id = claims.get("tenant_id", "")
    role = claims.get("role", "tenant_admin")
    return {
        "sub": sub,
        "oid": sub,
        "tenant_id": tenant_id,
        "role": role,
        "custom:tenant_id": tenant_id,
        "cognito:groups": f"{tenant_id}:{role}",
        "impersonated_by": claims.get("impersonated_by", ""),
        "session_id": claims.get("session_id", ""),
        "read_only": "true",
    }


def impersonation_authorizer_claims(token: str) -> dict[str, Any] | None:
    """Verify a support-session token and return its authorizer-context claims, or None if it does not verify.

    The impersonation half of ``build_authorizer_claims``, for the local dev server, which has no OIDC verifier but
    must check support tokens the way the cloud does (impersonation audit IM-15). Raises ``ServiceUnavailableError``
    like ``verify_impersonation``.
    """
    claims = verify_impersonation(token)
    return _impersonation_claims_to_context(claims) if claims else None


def build_authorizer_claims(token: str) -> dict[str, Any] | None:
    """Verify a bearer token and return the authorizer-context claims, or None.

    Tries an OIDC JWT first, then a ShipX impersonation token. The returned dict
    is the flat, Cognito-shaped claims structure that
    ``shared.auth.get_tenant_context`` reads from ``requestContext.authorizer``.
    Returns None when the token is missing/invalid so the caller denies (401).
    """
    if not token:
        return None

    oidc_claims = verify_oidc_jwt(token)
    if oidc_claims:
        return _oidc_claims_to_context(oidc_claims)

    impersonation_claims = verify_impersonation(token)
    if impersonation_claims:
        return _impersonation_claims_to_context(impersonation_claims)

    return None
