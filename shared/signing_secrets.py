"""One HMAC signing secret per purpose (impersonation audit IM-01, IM-16, IM-17).

Two things are signed with a server-side secret: step-up tokens and the short-lived OAuth transaction cookie that
carries the PKCE verifier across the sign-in redirect. Each has its own secret, so a leak or a rotation of one touches
nothing else. Before 2026-12-07 step-up derived its key from the impersonation secret and the cookie fell back to it
(and then to the public Entra client id), and no cloud environment set any of them: every impersonation start and every
step-up failed with a 500. The impersonation secret itself retired on 2026-12-08 (impersonation audit Phase 3, IMD-4
(b)): a support session is now the admin's own sign-in plus a session id, and nothing is signed for it.

Terraform generates both per environment (``random_password`` in the Azure ``container_app`` module and the AWS
``lambda`` module), so a deploy needs no manual step. On a deployed runtime a missing or short secret is refused with
``SigningSecretNotConfiguredError`` (503) rather than replaced by a guessable value. Only a local process (no Container
Apps or Lambda runtime variables) falls back to a fixed, per-purpose development value, which is not a secret.
"""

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
    """

    env: str
    purpose: str


STEP_UP = SigningSecret("STEP_UP_SECRET", "step-up")
AUTH_TX = SigningSecret("AUTH_TX_SECRET", "sign-in cookie")

ALL = (STEP_UP, AUTH_TX)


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
    return [secret.env for secret in ALL if len(os.environ.get(secret.env, "")) < MIN_SECRET_LENGTH]
