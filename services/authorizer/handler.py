"""Lambda Authorizer — verifies an identity provider's ID token (Cognito or Entra).

A REQUEST authorizer that could replace API Gateway's native JWT authorizer. Verification lives in
``shared/auth_verify.py`` so the same logic backs the Azure Container Apps in-process auth middleware
(``services/http_app/app.py``). This handler is the AWS/API-Gateway adapter around it: it turns the verified claims into
an IAM policy + context. Not wired in Terraform.

It was written so ShipX HS256 support-session tokens could pass alongside Cognito tokens. Those tokens are gone since
2026-12-08 (impersonation audit Phase 3, IMD-4 (b): a support session is the admin's own token plus the
``X-Support-Session`` header), and support sessions are not offered on AWS (IMD-6 (a)), so nothing needs this today.

On success, the authorizer returns an IAM policy + context dict with ``principalId`` = sub and the verified claims
injected into ``requestContext.authorizer``.

Environment variables:
  COGNITO_JWKS_URL   — e.g. https://cognito-idp.eu-west-1.amazonaws.com/{pool_id}/.well-known/jwks.json
  COGNITO_AUDIENCE   — Cognito user pool client ID
"""

import logging
from typing import Any

from shared.auth_verify import build_authorizer_claims
from shared.logging_config import bind_log_context, clear_log_context, setup_logging

# Module-level init (runs once on cold start)
setup_logging()

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# IAM policy helper
# ---------------------------------------------------------------------------


def _build_policy(
    principal_id: str,
    effect: str,
    resource: str,
    context: dict[str, Any],
) -> dict[str, Any]:
    return {
        "principalId": principal_id,
        "policyDocument": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Action": "execute-api:Invoke",
                    "Effect": effect,
                    "Resource": resource,
                }
            ],
        },
        "context": {k: str(v) if v is not None else "" for k, v in context.items()},
    }


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """API Gateway REQUEST authorizer.

    Accepts an identity provider's RS256 ID token. Returns an IAM policy document with principal + context claims injected
    into the request so downstream Lambdas can call get_tenant_context() as-is.
    """
    clear_log_context()
    bind_log_context(request_id=event.get("requestContext", {}).get("requestId") or getattr(context, "aws_request_id", None))
    method_arn = event.get("routeArn") or event.get("methodArn") or "*"
    headers = event.get("headers") or {}
    auth_header = next((str(v) for k, v in headers.items() if str(k).lower() == "authorization"), "")
    if not auth_header.lower().startswith("bearer "):
        logger.warning("Missing or malformed Authorization header")
        raise Exception("Unauthorized")  # API GW interprets this as 401

    token = auth_header[len("Bearer ") :].strip()

    claims = build_authorizer_claims(token)
    if claims is None:
        logger.warning("Token validation failed for all strategies")
        raise Exception("Unauthorized")

    sub = claims.get("sub", "")
    bind_log_context(
        tenant_id=claims.get("custom:tenant_id") or None,
        user_id=sub or None,
    )
    return _build_policy(sub or "user", "Allow", method_arn, claims)
