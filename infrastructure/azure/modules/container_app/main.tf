# ---------------------------------------------------------------------------
# Container Apps — the Azure compute plane (ADR-005), the analogue of AWS
# Lambda + API Gateway + SQS event sources + EventBridge schedules. One image
# (the repo-root Dockerfile) runs four workload shapes, all selected by the
# entrypoint arg:
#   - api       : one Container App with external HTTPS ingress (= API Gateway)
#   - worker    : one Container App per queue, KEDA-scaled on Service Bus depth
#                 (= the SQS event-source Lambdas)
#   - scheduled : one Container App Job per cron job (= the EventBridge rules)
#   - migrate   : a manually-triggered Container App Job (alembic)
#
# The image, env, and secrets are identical across all four; CLOUD_PROVIDER=azure
# makes the app resolve the Azure adapters built in Phases 1–2.
#
# Bootstrap note: the ACR image does not exist on the first apply. `container_image`
# defaults to a public placeholder so the resources provision cleanly; the Phase-5
# deploy workflow pushes the real image to ACR and updates the apps. image changes
# are ignored by Terraform so CI owns the running tag.
# ---------------------------------------------------------------------------

# The secret that keys the pickup-code hash. Generated once and kept in state. Changing it makes every code already issued
# unverifiable, so those release notes would need a new code (POST /v1/release-notes/{id}/pickup-code).
resource "random_password" "pickup_code_pepper" {
  length  = 48
  special = false
}

# One HMAC signing secret per purpose (shared/signing_secrets.py; impersonation audit IM-01, IM-16, IM-17), generated
# once and kept in state, so no deploy needs a manual step. A deployed runtime without them answers 503 instead of
# signing with a guessable value. Replacing one ends what it signed: step-up grants younger than five minutes, or
# sign-ins mid-redirect (each is short-lived).
#
# RETIRED 2026-12-08 (impersonation audit Phase 3, IMD-4 (b)): nothing reads the impersonation secret any more, and no
# container is given it. The container-app secret stays one more release only because the API app runs in Multiple
# revision mode and Azure refuses to delete a secret an active older revision still references. Remove this resource
# and its `impersonation-secret` entry below in the next infrastructure change.
resource "random_password" "impersonation_secret" {
  length  = 64
  special = false
}

resource "random_password" "step_up_secret" {
  length  = 64
  special = false
}

resource "random_password" "auth_tx_secret" {
  length  = 64
  special = false
}

locals {
  # Non-secret env — plain values. CLOUD_PROVIDER=azure drives adapter selection.
  plain_env = {
    CLOUD_PROVIDER = "azure"
    AUTH_PROVIDER  = var.auth_provider
    DATABASE_HOST  = var.db_host
    DATABASE_PORT  = tostring(var.db_port)
    DATABASE_NAME  = var.db_name
    # PHASE 2 of the RLS credential switchover: application workloads connect as
    # `logistics_app` (DML-only, NOBYPASSRLS) so PostgreSQL RLS policies are
    # enforced at the database layer. The `migrate` job overrides DATABASE_USER
    # and DATABASE_PASSWORD with the owner login below.
    DATABASE_USER    = var.db_app_user
    DATABASE_SSLMODE = "require"
    REDIS_HOST       = var.redis_host
    REDIS_PORT       = tostring(var.redis_port)
    REDIS_SSL        = "true"
    # Without Redis the guessing limits (sign-in, tracking-phone guesses, lookups) are counted in Postgres
    # (migration 104, impersonation audit IM-18); with it, every limit is counted in Redis.
    RATE_LIMIT_BACKEND          = var.enable_redis ? "redis" : "postgres"
    AZURE_EVENT_GRID_ENDPOINT   = var.event_grid_endpoint
    AZURE_KEY_VAULT_URL         = var.key_vault_url
    ENCRYPTION_KEY_VAULT_KEY_ID = var.encryption_key_id
    BLOB_CONTAINER_NAME         = var.blob_container_name
    SES_FROM_ADDRESS            = var.acs_sender_address
    # OIDC token verification — Entra values wired in Phase 4 (empty until then).
    OIDC_JWKS_URL     = var.oidc_jwks_url
    OIDC_AUDIENCE     = var.oidc_audience
    OIDC_ISSUER       = var.oidc_issuer
    ENTRA_USER_DOMAIN = var.entra_user_domain
    # Account model for provisioning (EntraIdentityProvider): "true" on an Entra
    # External ID (CIAM) tenant → email local accounts (email sign-in); "false"
    # on workforce → member/UPN accounts.
    ENTRA_LOCAL_ACCOUNTS = var.entra_local_accounts ? "true" : "false"
    # Maps the platform_admin group's object id → the platform_admin role (and
    # any other GUID→name entries), so EntraClaimsMapper resolves roles on CIAM.
    ENTRA_PLATFORM_ADMIN_GROUP_ID = var.entra_platform_admin_group_id
    ENTRA_GROUP_ID_MAP            = var.entra_group_id_map
    # Platform admins must sign in with MFA (platform audit Phase 1b, D3): a Conditional Access policy requires it for
    # the platform_admin group, and the backend checks the token's amr/acrs (shared/platform_identity.py).
    PLATFORM_MFA_REQUIRED  = var.platform_mfa_required ? "true" : "false"
    ENTRA_PLATFORM_MFA_ACR = var.entra_platform_mfa_acr
    # Backend httpOnly-cookie session refresh when AUTH_PROVIDER=azure (services/auth/entra_refresh.py).
    ENTRA_TOKEN_ENDPOINT = var.entra_token_endpoint
    ENTRA_CLIENT_ID      = var.entra_client_id
    ENTRA_SCOPE          = var.entra_scope
    # Graph client-credentials for user/group provisioning (EntraIdentityProvider).
    # Required when the managed directory is a DIFFERENT tenant from the compute's
    # (e.g. provisioning into a CIAM tenant): a managed identity is single-tenant
    # and cannot mint a Graph token for it. Empty → DefaultAzureCredential fallback.
    # The secret is a Container App secret (see secret_env below), not a plain env.
    ENTRA_GRAPH_TENANT_ID = var.entra_graph_tenant_id
    ENTRA_GRAPH_CLIENT_ID = var.entra_graph_client_id
    # Interactive login (BFF auth-code + PKCE, services/auth/entra_oauth.py).
    # ENTRA_AUTHORIZE_ENDPOINT defaults to the token endpoint with /token→/authorize.
    ENTRA_AUTHORIZE_ENDPOINT = var.entra_authorize_endpoint
    ENTRA_REDIRECT_URI       = var.entra_redirect_uri
    # Account picker. Without a `prompt`, Entra reuses its single active SSO
    # session and the login button silently signs the same person back in, so a
    # second user can never get in on a shared browser. Declared here rather
    # than left to the code default so the behaviour is visible in the env.
    ENTRA_AUTHORIZE_PROMPT = var.entra_authorize_prompt
    # Base URL used to build activation/password links in outbound email
    # (services/tenant_management/service.py `_app_base_url`). It falls back to
    # ENTRA_REDIRECT_URI's origin, so dev worked by accident — but an
    # environment with no redirect URI set would email an EMPTY link. Set it.
    APP_BASE_URL = var.app_base_url
    # SPA and API are different sites on Azure (*.azurefd.net vs
    # *.azurecontainerapps.io), so the auth cookies must be SameSite=None to be
    # sent cross-site. (AWS shares a registrable domain → default Strict.)
    AUTH_COOKIE_SAMESITE = var.auth_cookie_samesite
    # Browser origins allowed to call the API (the frontend URL).
    CORS_ALLOW_ORIGINS = var.cors_allow_origins
    # The client's address, for rate limits and audit logs (shared/client_ip.py). Behind Front Door and the ingress
    # the socket peer is a proxy. A request stamped with this Front Door's id is given the address Front Door
    # saw; TRUSTED_PROXY_HOPS is only the fallback for requests that did not come through it (0 = unknown).
    AZURE_FRONT_DOOR_ID = var.front_door_id
    REQUIRE_FRONT_DOOR  = tostring(var.require_front_door)
    TRUSTED_PROXY_HOPS  = tostring(var.trusted_proxy_hops)
    # Stamped on every structured log line, and read by the notification
    # recipient guard ("production" disables it).
    ENVIRONMENT = var.environment_name
    # Who may be messaged outside production. The guard fails CLOSED — empty
    # means every non-production notification is suppressed, which is why dev
    # sends no activation emails until this is set.
    NOTIFICATION_ALLOWLIST = var.notification_allowlist
    # Per-channel queue names (the opaque queue reference on Azure).
    SQS_SMS_QUEUE_URL      = lookup(var.queue_names, "sms", "")
    SQS_WHATSAPP_QUEUE_URL = lookup(var.queue_names, "whatsapp", "")
    SQS_EMAIL_QUEUE_URL    = lookup(var.queue_names, "email", "")
    SQS_METERING_QUEUE_URL = lookup(var.queue_names, "metering", "")

    # Override for customer invite links, when the customer portal is hosted
    # separately from the staff app. Falls back to APP_BASE_URL above —
    # previously this was read with an empty default and set nowhere, so every
    # customer invite went out as the relative path "/invite/<token>".
    CUSTOMER_PORTAL_BASE_URL = var.customer_portal_base_url

    # SMS — Africa's Talking. These were absent from the Azure deployment
    # entirely, so send_sms logged "AFRICASTALKING_API_KEY not configured" and
    # returned False for every message: no SMS was ever delivered on Azure and
    # nothing failed. AFRICASTALKING_USERNAME must be the LIVE username in
    # production — the application default is "sandbox", which accepts messages
    # and delivers nothing.
    AFRICASTALKING_USERNAME  = var.africastalking_username
    AFRICASTALKING_SENDER_ID = var.africastalking_sender_id

    # WhatsApp — Meta Cloud API. Also absent, and WhatsApp is the PRIMARY
    # customer channel (SMS is only its fallback), so this was the main way
    # customers are contacted being silently dead. META_WHATSAPP_TEMPLATE_LANG
    # must match the language the templates named in WA_TEMPLATE_MAP were
    # approved under, or Meta 404s every send.
    META_WHATSAPP_PHONE_ID      = var.meta_whatsapp_phone_id
    META_WHATSAPP_TEMPLATE_LANG = var.meta_whatsapp_template_lang

    # Paystack tiered DVA monetization (Options S1 & E1 — services/payment_release/paystack.py).
    ODUM_PAYSTACK_BANK_CODE      = var.odum_paystack_bank_code
    ODUM_PAYSTACK_ACCOUNT_NUMBER = var.odum_paystack_account_number
    ODUM_PAYSTACK_BUSINESS_NAME  = var.odum_paystack_business_name
    ENTERPRISE_DVA_FLAT_FEE_NGN  = var.enterprise_dva_flat_fee_ngn
    PAYSTACK_DVA_EMAIL_DOMAIN    = var.paystack_dva_email_domain
  }

  # Container App secret name (lowercase alnum + '-') → value. Optional secrets
  # are gated by NON-SENSITIVE flags (var.enable_redis), not by inspecting the
  # sensitive values — a predicate over a sensitive value would mark the whole
  # map sensitive and break `for_each`. Azure also rejects an empty-valued
  # secret, which is why the disabled entry is omitted entirely rather than "".
  secret_values = merge(
    {
      database-password      = var.db_password
      db-app-password        = var.db_app_password
      service-bus-connection = var.service_bus_connection_string
      event-grid-key         = var.event_grid_key
      acs-connection         = var.acs_connection_string
      storage-connection     = var.storage_connection_string
      appinsights-connection = var.app_insights_connection_string
      # Keys the HMAC that hashes release-note pickup codes (shared/pickup_code.py).
      pickup-code-pepper = random_password.pickup_code_pepper.result
      # Signing secrets: step-up tokens, the OAuth transaction cookie (shared/signing_secrets.py). impersonation-secret
      # is retired and read by nothing; see the random_password above for why it stays one more release.
      impersonation-secret = random_password.impersonation_secret.result
      step-up-secret       = random_password.step_up_secret.result
      auth-tx-secret       = random_password.auth_tx_secret.result
    },
    var.enable_redis ? { redis-password = var.redis_password } : {},
    # Graph provisioning app secret — gated on the NON-SENSITIVE client id (an
    # empty gate over a sensitive value would mark the whole map sensitive and
    # break for_each; Azure also rejects an empty-valued secret).
    var.entra_graph_client_id != "" ? { entra-graph-client-secret = var.entra_graph_client_secret } : {},
    # Notification channel credentials, gated the same way: on the channel's
    # non-sensitive companion value, never on the secret itself.
    var.africastalking_username != "" ? { africastalking-api-key = var.africastalking_api_key } : {},
    var.meta_whatsapp_phone_id != "" ? {
      meta-whatsapp-access-token = var.meta_whatsapp_access_token
      whatsapp-verify-token      = var.whatsapp_verify_token
    } : {},
    # ODUM platform Paystack key — gated on non-sensitive paystack_platform_enabled.
    var.paystack_platform_enabled ? { paystack-platform-secret-key = var.paystack_platform_secret_key } : {},
  )

  # Env var name → secret name. The redis mapping is included only when Redis is
  # enabled, so a disabled service never references a non-existent secret.
  # tomap(): the conditional fragment makes this an object; for_each needs a map.
  secret_env = tomap(merge(
    {
      # PHASE 2: application role password matching DATABASE_USER = var.db_app_user.
      # The migrate job overrides this with `database-password` (owner).
      DATABASE_PASSWORD                     = "db-app-password"
      AZURE_SERVICE_BUS_CONNECTION_STRING   = "service-bus-connection"
      AZURE_EVENT_GRID_KEY                  = "event-grid-key"
      AZURE_COMMUNICATION_CONNECTION_STRING = "acs-connection"
      AZURE_STORAGE_CONNECTION_STRING       = "storage-connection"
      APPLICATIONINSIGHTS_CONNECTION_STRING = "appinsights-connection"
      PICKUP_CODE_PEPPER                    = "pickup-code-pepper"
      STEP_UP_SECRET                        = "step-up-secret"
      AUTH_TX_SECRET                        = "auth-tx-secret"
    },
    var.enable_redis ? { REDIS_PASSWORD = "redis-password" } : {},
    var.entra_graph_client_id != "" ? { ENTRA_GRAPH_CLIENT_SECRET = "entra-graph-client-secret" } : {},
    var.africastalking_username != "" ? { AFRICASTALKING_API_KEY = "africastalking-api-key" } : {},
    var.meta_whatsapp_phone_id != "" ? {
      META_WHATSAPP_ACCESS_TOKEN = "meta-whatsapp-access-token"
      WHATSAPP_VERIFY_TOKEN      = "whatsapp-verify-token"
    } : {},
    var.paystack_platform_enabled ? { PAYSTACK_PLATFORM_SECRET_KEY = "paystack-platform-secret-key" } : {},
  ))

  image = var.container_image

  # Scheduled jobs → cron expression, mirroring the AWS EventBridge rules.
  scheduled_jobs = {
    storage_fee        = "0 0 * * *"    # midnight UTC daily
    storage_reminders  = "0 8 * * *"    # 08:00 UTC daily
    data_cleanup       = "0 2 * * *"    # 02:00 UTC daily
    release_expiry     = "0 0 * * *"    # midnight UTC daily
    dispute_escalation = "0 */6 * * *"  # every 6 hours
    sla_check          = "0 */4 * * *"  # every 4 hours
    usage_aggregation  = "0 * * * *"    # hourly
    offboarding_export = "30 * * * *"   # hourly, half past: queued tenant data exports (audit BE-10)
    platform_approvals = "*/15 * * * *" # every 15 minutes: due sole-admin offboardings, expired approvals
    # Both existed in code with no schedule, so they never ran on Azure (fixed 2026-11-29; shared/job_catalog.py).
    webhook_retry        = "*/5 * * * *" # every 5 minutes: redeliver failed tenant webhooks
    scheduled_reports    = "0 7 * * *"   # 07:00 UTC daily: weekly and monthly report digests
    subscription_billing = "50 * * * *"  # hourly at :50: trials and dunning (platform audit Phase 4b)
  }

  # The API only: what the platform Operations page reads (platform audit Phase 3a). Resource ids for the Azure Monitor
  # reader (shared/providers/azure/monitor.py) and the jobs a console re-run may start
  # (shared/providers/azure/container_jobs.py; data_cleanup only, matching shared/job_catalog.py).
  rerunnable_jobs = ["data_cleanup"]
  operations_env = {
    METRICS_AZURE_API_RESOURCE_ID        = "/subscriptions/${data.azurerm_client_config.current.subscription_id}/resourceGroups/${var.resource_group_name}/providers/Microsoft.App/containerApps/${var.name_prefix}-api"
    METRICS_AZURE_DB_RESOURCE_ID         = var.metrics_db_resource_id
    METRICS_AZURE_CACHE_RESOURCE_ID      = var.metrics_cache_resource_id
    METRICS_AZURE_SERVICEBUS_RESOURCE_ID = var.metrics_servicebus_resource_id
    METRICS_QUEUES                       = jsonencode({ for key, name in var.queue_names : key => { queue = name } if name != "" })
    SCHEDULED_JOB_RESOURCE_IDS = jsonencode({
      for job in local.rerunnable_jobs : job => azurerm_container_app_job.scheduled[job].id
    })
  }

  # Workers → the Service Bus queue each consumes (for the KEDA scaler).
  workers = {
    sms      = lookup(var.queue_names, "sms", "")
    whatsapp = lookup(var.queue_names, "whatsapp", "")
    email    = lookup(var.queue_names, "email", "")
    metering = lookup(var.queue_names, "metering", "")
  }
}

# ─── Container registry (private) ───────────────────────────────────────────
# Two pull modes, chosen by `grant_acr_pull`:
#   true  (default) — managed-identity pull + an AcrPull role assignment. The
#                     secure path; needs the deploy identity to have rights to
#                     write role assignments (User Access Administrator/Owner).
#   false           — enable the ACR admin user and pull with admin creds. Use
#                     when the deploy identity is Contributor-only (can't create
#                     role assignments — e.g. a restricted/Free-Trial account).
resource "azurerm_container_registry" "acr" {
  # ACR names: 5–50 chars, alphanumeric only, globally unique.
  name                = substr(lower(replace("${var.name_prefix}acr", "-", "")), 0, 40)
  resource_group_name = var.resource_group_name
  location            = var.location
  sku                 = var.acr_sku
  admin_enabled       = !var.grant_acr_pull
  tags                = var.common_tags
}

# The app identity pulls images from ACR (secure path).
resource "azurerm_role_assignment" "acr_pull" {
  count                = var.grant_acr_pull ? 1 : 0
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = var.identity_principal_id
}

locals {
  # Registry auth: managed identity, or ACR admin creds when role assignment
  # isn't permitted. The non-chosen fields are null (unset).
  acr_identity        = var.grant_acr_pull ? var.identity_id : null
  acr_username        = var.grant_acr_pull ? null : azurerm_container_registry.acr.admin_username
  acr_password_secret = var.grant_acr_pull ? null : "acr-admin-password"

  # The ACR admin password is a Container App secret only in admin-creds mode.
  acr_secret = var.grant_acr_pull ? {} : { acr-admin-password = azurerm_container_registry.acr.admin_password }
  # Full secret map every app/job uses (base + optional ACR admin password).
  # tomap(): merge()/conditional fragments yield an object type, but for_each
  # requires a map — coerce it (all values are strings).
  all_secrets = tomap(merge(local.secret_values, local.acr_secret))
}

# ─── Container Apps Environment (VNet-integrated, logs → Log Analytics) ──────
resource "azurerm_container_app_environment" "main" {
  name                       = "${var.name_prefix}-cae"
  resource_group_name        = var.resource_group_name
  location                   = var.location
  log_analytics_workspace_id = var.log_analytics_workspace_id
  infrastructure_subnet_id   = var.subnet_id
  tags                       = var.common_tags
}

# ─── API ─────────────────────────────────────────────────────────────────────
resource "azurerm_container_app" "api" {
  name                         = "${var.name_prefix}-api"
  resource_group_name          = var.resource_group_name
  container_app_environment_id = azurerm_container_app_environment.main.id
  revision_mode                = "Multiple"
  tags                         = var.common_tags

  identity {
    type         = "UserAssigned"
    identity_ids = [var.identity_id]
  }

  registry {
    server               = azurerm_container_registry.acr.login_server
    identity             = local.acr_identity
    username             = local.acr_username
    password_secret_name = local.acr_password_secret
  }

  dynamic "secret" {
    for_each = local.all_secrets
    content {
      name  = secret.key
      value = secret.value
    }
  }

  ingress {
    external_enabled = true
    target_port      = 8080
    transport        = "auto"
    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  template {
    min_replicas = var.api_min_replicas
    max_replicas = var.api_max_replicas

    container {
      name   = "api"
      image  = local.image
      cpu    = var.api_cpu
      memory = var.api_memory
      args   = ["api"]

      dynamic "env" {
        for_each = merge(local.plain_env, local.operations_env)
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
    }
  }

  lifecycle {
    # CI owns the running image tag and Blue-Green revision traffic weights.
    ignore_changes = [
      template[0].container[0].image,
      ingress[0].traffic_weight,
    ]
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# ─── Queue workers (one per queue, KEDA-scaled on Service Bus depth) ─────────
resource "azurerm_container_app" "worker" {
  for_each = local.workers

  name                         = "${var.name_prefix}-worker-${each.key}"
  resource_group_name          = var.resource_group_name
  container_app_environment_id = azurerm_container_app_environment.main.id
  revision_mode                = "Single"
  tags                         = var.common_tags

  identity {
    type         = "UserAssigned"
    identity_ids = [var.identity_id]
  }

  registry {
    server               = azurerm_container_registry.acr.login_server
    identity             = local.acr_identity
    username             = local.acr_username
    password_secret_name = local.acr_password_secret
  }

  dynamic "secret" {
    for_each = local.all_secrets
    content {
      name  = secret.key
      value = secret.value
    }
  }

  template {
    min_replicas = 0
    max_replicas = var.worker_max_replicas

    container {
      name   = "worker"
      image  = local.image
      cpu    = var.worker_cpu
      memory = var.worker_memory
      args   = ["worker", "--queue", each.key]

      dynamic "env" {
        for_each = local.plain_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
    }

    # Scale 0→N on Service Bus queue depth (the KEDA azure-servicebus scaler).
    custom_scale_rule {
      name             = "sb-${each.key}"
      custom_rule_type = "azure-servicebus"
      metadata = {
        queueName    = each.value
        messageCount = "5"
      }
      authentication {
        secret_name       = "service-bus-connection"
        trigger_parameter = "connection"
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# ─── Scheduled jobs (cron) ───────────────────────────────────────────────────
resource "azurerm_container_app_job" "scheduled" {
  for_each = local.scheduled_jobs

  # Azure Container App Job names must be <= 32 chars and cannot end with '-'.
  # Truncating preserves every existing <= 32-char name while keeping longer
  # keys (e.g. subscription_billing, staging prefix) valid; uniqueness is
  # enforced across all environments in tests/unit/test_infrastructure_contracts.py.
  name                         = trim(substr("${var.name_prefix}-job-${replace(each.key, "_", "-")}", 0, 32), "-")
  resource_group_name          = var.resource_group_name
  location                     = var.location
  container_app_environment_id = azurerm_container_app_environment.main.id

  replica_timeout_in_seconds = var.job_timeout_seconds
  replica_retry_limit        = 1

  identity {
    type         = "UserAssigned"
    identity_ids = [var.identity_id]
  }

  registry {
    server               = azurerm_container_registry.acr.login_server
    identity             = local.acr_identity
    username             = local.acr_username
    password_secret_name = local.acr_password_secret
  }

  dynamic "secret" {
    for_each = local.all_secrets
    content {
      name  = secret.key
      value = secret.value
    }
  }

  schedule_trigger_config {
    cron_expression          = each.value
    parallelism              = 1
    replica_completion_count = 1
  }

  template {
    container {
      name   = "job"
      image  = local.image
      cpu    = var.job_cpu
      memory = var.job_memory
      args   = ["job", "--job", each.key]

      dynamic "env" {
        for_each = local.plain_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# ─── Migration job (manual trigger) ─────────────────────────────────────────
resource "azurerm_container_app_job" "migrate" {
  name                         = "${var.name_prefix}-job-migrate"
  resource_group_name          = var.resource_group_name
  location                     = var.location
  container_app_environment_id = azurerm_container_app_environment.main.id

  replica_timeout_in_seconds = var.job_timeout_seconds
  replica_retry_limit        = 0

  identity {
    type         = "UserAssigned"
    identity_ids = [var.identity_id]
  }

  registry {
    server               = azurerm_container_registry.acr.login_server
    identity             = local.acr_identity
    username             = local.acr_username
    password_secret_name = local.acr_password_secret
  }

  dynamic "secret" {
    for_each = local.all_secrets
    content {
      name  = secret.key
      value = secret.value
    }
  }

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  template {
    container {
      name   = "migrate"
      image  = local.image
      cpu    = var.job_cpu
      memory = var.job_memory
      args   = ["migrate"]

      # The only container that connects as the OWNER. merge() puts the
      # migrate_* overrides last so they win over the app-facing defaults.
      dynamic "env" {
        for_each = merge(local.plain_env, local.migrate_env)
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = merge(local.secret_env, local.migrate_secret_env)
        content {
          name        = env.key
          secret_name = env.value
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# ─── Entra custom-claims provider (OnTokenIssuanceStart) ────────────────────
# Own Container App (not the api) so token issuance is isolated from the API's
# availability, on the same shared image via the `claims` entrypoint. External
# ingress because Entra calls it from the internet; always-on (min 1) because
# the extension call times out ~2s. Reads users' tenant_id/role extension attrs
# from Graph with the shared managed identity (grant it User.Read.All — manual).
locals {
  # Inbound-verify + output-claim config on top of the shared app env
  # (local.plain_env/secret_env give it DB connectivity — it reads tenant_id/role
  # from tenant_user by the Entra oid, so no Graph permission is needed).
  # Migrations run as the OWNER by design, not omission: DDL cannot be run by
  # logistics_app, which holds only DML (migration 059).
  #
  # In phase 1 the app-facing defaults are already the owner, so these overrides
  # are a no-op for DATABASE_USER/PASSWORD — stated explicitly so that phase 2,
  # which flips the defaults to the application role, needs no change here and
  # cannot accidentally leave migrations running as a role that cannot run DDL.
  migrate_env = {
    DATABASE_USER = var.db_user
  }
  # APP_DB_PASSWORD is the one that matters today: migration 060 reads it to set
  # logistics_app's password. Without it 060 logs a notice and leaves the role
  # NOLOGIN, which is exactly the state phase 2 depends on NOT being in.
  migrate_secret_env = {
    DATABASE_PASSWORD = "database-password"
    APP_DB_PASSWORD   = "db-app-password"
  }

  claims_env = {
    CALLER_JWKS_URL  = var.claims_caller_jwks_url
    CALLER_AUDIENCE  = var.claims_caller_audience
    CALLER_ISSUER    = var.claims_caller_issuer
    OUT_TENANT_CLAIM = var.claims_out_tenant_claim
    OUT_ROLE_CLAIM   = var.claims_out_role_claim
  }
}

resource "azurerm_container_app" "claims" {
  name                         = "${var.name_prefix}-entra-claims"
  resource_group_name          = var.resource_group_name
  container_app_environment_id = azurerm_container_app_environment.main.id
  revision_mode                = "Multiple"
  tags                         = var.common_tags

  identity {
    type         = "UserAssigned"
    identity_ids = [var.identity_id]
  }

  registry {
    server               = azurerm_container_registry.acr.login_server
    identity             = local.acr_identity
    username             = local.acr_username
    password_secret_name = local.acr_password_secret
  }

  dynamic "secret" {
    for_each = local.all_secrets
    content {
      name  = secret.key
      value = secret.value
    }
  }

  ingress {
    external_enabled = true
    target_port      = 8080
    transport        = "auto"
    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  template {
    min_replicas = var.claims_min_replicas
    max_replicas = var.claims_max_replicas

    container {
      name   = "claims"
      image  = local.image
      cpu    = var.claims_cpu
      memory = var.claims_memory
      args   = ["claims"]

      # Shared app env (incl. DB connection) + the claims-specific config.
      dynamic "env" {
        for_each = merge(local.plain_env, local.claims_env)
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
    }
  }

  lifecycle {
    # CI owns the running image tag and Blue-Green revision traffic weights.
    ignore_changes = [
      template[0].container[0].image,
      ingress[0].traffic_weight,
    ]
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# ─── Platform Operations page (platform audit Phase 3a) ─────────────────────
# The app identity reads this resource group's metrics, and may start the re-runnable jobs, nothing more: a custom role
# with jobs/read (the start call copies the job's template) and jobs/start/action, assigned on each such job alone.
# Creating role definitions and assignments needs rights a Contributor-only deploy identity lacks; with
# grant_operations_roles = false the Operations page shows no Azure metrics and a re-run fails to start.
data "azurerm_client_config" "current" {}

resource "azurerm_role_assignment" "metrics_reader" {
  count                = var.grant_operations_roles ? 1 : 0
  scope                = var.resource_group_id
  role_definition_name = "Monitoring Reader"
  principal_id         = var.identity_principal_id
}

resource "azurerm_role_definition" "job_starter" {
  count       = var.grant_operations_roles ? 1 : 0
  name        = "${var.name_prefix}-job-starter"
  scope       = var.resource_group_id
  description = "Start an execution of a ShipX scheduled job (platform console re-run)."

  permissions {
    actions = ["Microsoft.App/jobs/read", "Microsoft.App/jobs/start/action"]
  }

  assignable_scopes = [var.resource_group_id]
}

resource "azurerm_role_assignment" "job_starter" {
  for_each           = var.grant_operations_roles ? toset(local.rerunnable_jobs) : toset([])
  scope              = azurerm_container_app_job.scheduled[each.key].id
  role_definition_id = azurerm_role_definition.job_starter[0].role_definition_resource_id
  principal_id       = var.identity_principal_id
}
