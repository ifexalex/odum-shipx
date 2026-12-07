"""One HMAC signing secret per purpose (impersonation audit IM-01, IM-16, IM-17).

Three things are signed with a server-side secret: impersonation tokens, step-up tokens and the short-lived OAuth
transaction cookie that carries the PKCE verifier across the sign-in redirect. Each has its own secret, so a leak or a
rotation of one touches nothing else. Before 2026-12-07 step-up derived its key from the impersonation secret and the
cookie fell back to it (and then to the public Entra client id), and no cloud environment set any of them: every
impersonation start and every step-up failed with a 500.

Terraform generates all three per environment (``random_password`` in the Azure ``container_app`` module and the AWS
``lambda`` module), so a deploy needs no manual step. On a deployed runtime a missing or short secret is refused with
``SigningSecretNotConfiguredError`` (503) rather than replaced by a guessable value. Only a local process (no Container
Apps or Lambda runtime variables) falls back to a fixed, per-purpose development value, which is not a secret.
"""

import json
import logging
import os
from dataclasses import dataclass

from shared.exceptions import ServiceUnavailableError

logger = logging.getLogger(__name__)

MIN_SECRET_LENGTH = 32

# Set by the platform on every deployed runtime: Azure Container Apps (apps and jobs) and AWS Lambda.
_DEPLOYED_RUNTIME_ENV = ("CONTAINER_APP_NAME", "CONTAINER_APP_JOB_NAME", "AWS_LAMBDA_FUNCTION_NAME")


@dataclass(frozen=True)
class SigningSecret:
    """Where one purpose's secret comes from.

    Attributes:
        env: Environment variable holding the secret itself.
        purpose: Short name, used in messages and in the local development value.
        name_env: Optional environment variable naming the secret in the secrets provider instead (Secrets Manager ARN
            on AWS, Key Vault secret name on Azure); its JSON value must hold the secret under ``"secret"``.
    """

    env: str
    purpose: str
    name_env: str | None = None


IMPERSONATION = SigningSecret("IMPERSONATION_SECRET", "impersonation", name_env="IMPERSONATION_SECRET_ARN")
STEP_UP = SigningSecret("STEP_UP_SECRET", "step-up")
AUTH_TX = SigningSecret("AUTH_TX_SECRET", "sign-in cookie")

ALL = (IMPERSONATION, STEP_UP, AUTH_TX)


class SigningSecretNotConfiguredError(ServiceUnavailableError):
    """503: a deployed runtime has no usable secret for this purpose. The deploy's smoke check catches it."""

    def __init__(self, secret: SigningSecret) -> None:
        super().__init__(f"The {secret.purpose} signing key is not configured.")
        self.secret = secret


def running_deployed() -> bool:
    """True on Azure Container Apps or AWS Lambda; False for a local process or a test run."""
    return any(os.environ.get(name) for name in _DEPLOYED_RUNTIME_ENV)


def get(secret: SigningSecret) -> str:
    """Return the secret for ``secret``'s purpose.

    Raises:
        SigningSecretNotConfiguredError: on a deployed runtime when the secret is missing or shorter than
            ``MIN_SECRET_LENGTH``.
    """
    if secret.name_env and (secret_name := os.environ.get(secret.name_env, "")):
        from shared.providers import get_secrets_provider

        return str(json.loads(get_secrets_provider().get_secret(secret_name))["secret"])

    value = os.environ.get(secret.env, "")
    if not running_deployed():
        return value or f"shipx-local-{secret.purpose}-not-a-secret"
    if len(value) < MIN_SECRET_LENGTH:
        logger.error(
            "signing_secret_missing: %s is %s on a deployed runtime; refusing to sign or verify",
            secret.env,
            "too short" if value else "not set",
        )
        raise SigningSecretNotConfiguredError(secret)
    return value


def missing() -> list[str]:
    """The environment variables of the secrets this deployed runtime lacks; empty locally or when all are set.

    Reported by the container health route so the post-deploy smoke check fails on a stack without them.
    """
    if not running_deployed():
        return []
    return [
        secret.env
        for secret in ALL
        if not (secret.name_env and os.environ.get(secret.name_env)) and len(os.environ.get(secret.env, "")) < MIN_SECRET_LENGTH
    ]
