"""Provider factories — resolve the active cloud adapter from CLOUD_PROVIDER.

    CLOUD_PROVIDER = aws (default) | azure

Factories return None when a capability is not configured, preserving the
existing dev-fallback behaviour (e.g. no encryption key → values stored in
plaintext with a warning).
"""

import os

from shared.providers.base import (
    ClaimsMapper,
    EmailProvider,
    EventProvider,
    IdentityProvider,
    JobTrigger,
    KeyProvider,
    MetricsReader,
    QueueProvider,
    SecretsProvider,
    StorageProvider,
)

CLOUD_PROVIDER = os.environ.get("CLOUD_PROVIDER", "aws").lower()

# The identity/auth cloud can differ from the infrastructure cloud — e.g. run
# compute + data on Azure while auth stays on Cognito during an Entra migration
# (ADR-004 dual-run), or vice versa. AUTH_PROVIDER selects the IdentityProvider +
# ClaimsMapper independently; it defaults to CLOUD_PROVIDER so nothing changes
# unless explicitly set.
AUTH_PROVIDER = os.environ.get("AUTH_PROVIDER", CLOUD_PROVIDER).lower()

_key_provider: KeyProvider | None = None
_key_resolved = False

# Storage providers are cached per bucket/container — the default bucket plus any
# explicitly-named one (e.g. the GDPR tenant-data bucket).
_storage_providers: dict[str, StorageProvider] = {}

_secrets_provider: SecretsProvider | None = None
_event_provider: EventProvider | None = None
_queue_provider: QueueProvider | None = None
_email_provider: EmailProvider | None = None
_identity_provider: IdentityProvider | None = None
_claims_mapper: ClaimsMapper | None = None


def get_key_provider() -> KeyProvider | None:
    """Return the configured envelope-key provider, or None when field
    encryption is not configured."""
    global _key_provider, _key_resolved
    if _key_resolved:
        return _key_provider
    _key_resolved = True

    if CLOUD_PROVIDER == "aws":
        key_id = os.environ.get("ENCRYPTION_KMS_KEY_ID", "")
        if key_id:
            from shared.providers.aws.kms import KmsKeyProvider

            _key_provider = KmsKeyProvider(key_id)
    elif CLOUD_PROVIDER == "azure":
        # Azure adapter lands with the Azure stack (Key Vault wrap/unwrap).
        key_id = os.environ.get("ENCRYPTION_KEY_VAULT_KEY_ID", "")
        if key_id:
            from shared.providers.azure.keyvault import (
                KeyVaultKeyProvider,
            )

            _key_provider = KeyVaultKeyProvider(key_id)
    return _key_provider


def get_storage_provider(bucket: str | None = None) -> StorageProvider:
    """Return the object-storage provider for `bucket`.

    `bucket=None` resolves the default assets bucket (`S3_BUCKET_NAME` on AWS).
    An explicit bucket name (e.g. the GDPR `TENANT_DATA_BUCKET`) returns a
    provider bound to it. Instances are cached per bucket.
    """
    key = bucket or _default_bucket()
    cached = _storage_providers.get(key)
    if cached is not None:
        return cached

    if CLOUD_PROVIDER == "azure":
        from shared.providers.azure.blob import (
            BlobStorageProvider,
        )

        provider: StorageProvider = BlobStorageProvider(key)
    else:
        from shared.providers.aws.s3 import S3StorageProvider

        provider = S3StorageProvider(key)

    _storage_providers[key] = provider
    return provider


def _default_bucket() -> str:
    """The default object-storage container name for the active cloud."""
    if CLOUD_PROVIDER == "azure":
        return os.environ.get("BLOB_CONTAINER_NAME", "logistics-assets")
    return os.environ.get("S3_BUCKET_NAME", "logistics-assets")


def get_secrets_provider() -> SecretsProvider:
    """Return the secrets provider for the active cloud (cached singleton)."""
    global _secrets_provider
    if _secrets_provider is not None:
        return _secrets_provider

    if CLOUD_PROVIDER == "azure":
        from shared.providers.azure.keyvault_secrets import (
            KeyVaultSecretsProvider,
        )

        _secrets_provider = KeyVaultSecretsProvider()
    else:
        from shared.providers.aws.secrets import SecretsManagerProvider

        _secrets_provider = SecretsManagerProvider()
    return _secrets_provider


def get_event_provider() -> EventProvider:
    """Return the domain-event provider for the active cloud (cached singleton)."""
    global _event_provider
    if _event_provider is not None:
        return _event_provider

    if CLOUD_PROVIDER == "azure":
        from shared.providers.azure.eventgrid import (
            EventGridProvider,
        )

        _event_provider = EventGridProvider()
    else:
        from shared.providers.aws.eventbridge import EventBridgeProvider

        _event_provider = EventBridgeProvider()
    return _event_provider


def get_queue_provider() -> QueueProvider:
    """Return the message-queue provider for the active cloud (cached singleton)."""
    global _queue_provider
    if _queue_provider is not None:
        return _queue_provider

    if CLOUD_PROVIDER == "azure":
        from shared.providers.azure.servicebus import (
            ServiceBusQueueProvider,
        )

        _queue_provider = ServiceBusQueueProvider()
    else:
        from shared.providers.aws.sqs import SqsQueueProvider

        _queue_provider = SqsQueueProvider()
    return _queue_provider


def get_email_provider() -> EmailProvider:
    """Return the transactional-email provider for the active cloud (cached singleton)."""
    global _email_provider
    if _email_provider is not None:
        return _email_provider

    if CLOUD_PROVIDER == "azure":
        from shared.providers.azure.acs_email import (
            AcsEmailProvider,
        )

        _email_provider = AcsEmailProvider()
    else:
        from shared.providers.aws.ses import SesEmailProvider

        _email_provider = SesEmailProvider()
    return _email_provider


def get_identity_provider() -> IdentityProvider:
    """Return the user/role provisioning provider for the active AUTH_PROVIDER (cached singleton)."""
    global _identity_provider
    if _identity_provider is not None:
        return _identity_provider

    if AUTH_PROVIDER == "azure":
        from shared.providers.azure.entra import EntraIdentityProvider

        _identity_provider = EntraIdentityProvider()
    else:
        from shared.providers.aws.cognito import CognitoIdentityProvider

        _identity_provider = CognitoIdentityProvider()
    return _identity_provider


_platform_identity_provider: IdentityProvider | None = None


def get_platform_identity_provider() -> IdentityProvider:
    """Return the provider that holds platform admins' sign-ins (platform audit Phase 1b).

    On AWS with a platform pool configured (``COGNITO_PLATFORM_USER_POOL_ID``), a Cognito provider bound to that pool,
    which requires MFA; otherwise the ordinary provider (Entra keeps platform admins in its one directory).
    """
    global _platform_identity_provider
    if _platform_identity_provider is not None:
        return _platform_identity_provider

    from shared.platform_identity import platform_pool_id

    pool_id = platform_pool_id()
    if AUTH_PROVIDER != "azure" and pool_id:
        from shared.providers.aws.cognito import CognitoIdentityProvider

        _platform_identity_provider = CognitoIdentityProvider(user_pool_id=pool_id)
    else:
        _platform_identity_provider = get_identity_provider()
    return _platform_identity_provider


def get_claims_mapper() -> ClaimsMapper:
    """Return the JWT claims mapper for the active AUTH_PROVIDER (cached singleton)."""
    global _claims_mapper
    if _claims_mapper is not None:
        return _claims_mapper

    if AUTH_PROVIDER == "azure":
        from shared.providers.azure.entra_claims import EntraClaimsMapper

        _claims_mapper = EntraClaimsMapper()
    else:
        from shared.providers.aws.cognito_claims import CognitoClaimsMapper

        _claims_mapper = CognitoClaimsMapper()
    return _claims_mapper


def get_metrics_reader() -> MetricsReader | None:
    """Return the cloud metrics reader, or None when this deployment configured no metrics (local dev, tests).

    Not cached: it is read once per Operations page load, and building it reads only environment variables.
    """
    if CLOUD_PROVIDER == "azure":
        from shared.providers.azure.monitor import AzureMonitorMetricsReader

        return AzureMonitorMetricsReader() if AzureMonitorMetricsReader.configured() else None
    from shared.providers.aws.cloudwatch import CloudWatchMetricsReader

    return CloudWatchMetricsReader() if CloudWatchMetricsReader.configured() else None


def get_job_trigger() -> JobTrigger | None:
    """Return what starts a console re-run of a scheduled job, or None when nothing can.

    ``JOB_TRIGGER=inline`` (local dev only) runs the job in a thread of this process; otherwise the cloud's own job
    runner, when Terraform configured one.
    """
    if os.environ.get("JOB_TRIGGER", "").strip().lower() == "inline":
        from shared.providers.inline_jobs import InlineJobTrigger

        return InlineJobTrigger()
    if CLOUD_PROVIDER == "azure":
        from shared.providers.azure.container_jobs import ContainerAppJobTrigger

        return ContainerAppJobTrigger() if ContainerAppJobTrigger.configured() else None
    from shared.providers.aws.lambda_jobs import LambdaJobTrigger

    return LambdaJobTrigger() if LambdaJobTrigger.configured() else None
