#!/usr/bin/env bash
#
# setup_entra.sh — unified, idempotent, dependency-ordered Entra tenant setup
# for ShipX (combines setup_entra_auth.sh, setup_entra_platform_admin.sh, and
# setup_entra_claims_provider.sh into one run with a single complete summary).
#
# WHY THIS LIVES IN A SCRIPT (NOT TERRAFORM)
#   1. Least privilege: CI/CD deploy identity is a subscription Contributor only;
#      Entra app registrations, Graph application permissions, and admin consent
#      require directory-admin rights (Global Admin / Privileged Role Admin).
#   2. Cross-tenant boundary: the CIAM user directory is a different Entra tenant
#      from the Azure subscription's workforce tenant.
#   3. Ephemeral safety: `dev` runs `terraform destroy` on every merge; Entra
#      identities and app registrations must persist independently.
#   4. Graph /beta endpoints (CIAM user flows & custom auth extensions) have no
#      native Terraform azuread resources.
#
# EXECUTION ORDER (dependencies resolved automatically)
#   Phase 1 — Tenant guard, verified default domain & OIDC discovery
#   Phase 2 — Graph provisioning app (shipx-graph-provisioner), permissions,
#             admin consent, client secret, disable CIAM self-service sign-up,
#             Email OTP status check
#   Phase 3 — SPA app registration (shipx-spa, public client), OIDC scopes,
#             SecurityGroup claim, platform_admin group & platform admin user
#             (MUST run before Phase 4 because Phase 4 binds to SPA_APP_ID)
#   Phase 4 — Claims provider resource app (shipx-token-claims-api), SPA
#             publicClient redirect URI (when FRONTEND_URL is known), and
#             onTokenIssuanceStart custom auth extension + listener (when
#             CLAIMS_ENDPOINT is known). Safe to run BEFORE the first Azure
#             deploy — URL-dependent substeps are skipped gracefully and can be
#             reconciled by re-running with SKIP_SECRET=1 SKIP_ADMIN=1 once
#             Front Door & Claims URLs exist.
#   Phase 5 — Prints ONE copy-pasteable <env>.tfvars block, GitHub Environment
#             secret command, platform admin credentials, and any pending steps.
#
# USAGE
#   az login --tenant <ENTRA_TENANT_ID> --allow-no-subscriptions
#
#   # First-time setup (e.g. demo, staging, prod) before first Azure deploy:
#   ENTRA_TENANT_ID=<ciam-tenant-id> \
#   ADMIN_EMAIL=you@example.com \
#   ENVIRONMENT=demo \
#     ./scripts/setup_entra.sh
#
#   # Post-deploy pass (registers redirect URI + custom auth extension without
#   # rotating the Graph secret or resetting the admin password):
#   ENTRA_TENANT_ID=<ciam-tenant-id> \
#   ENVIRONMENT=demo \
#   SKIP_SECRET=1 \
#   SKIP_ADMIN=1 \
#   FRONTEND_URL=https://<frontdoor-host> \
#   CLAIMS_ENDPOINT=https://<claims-app>.azurecontainerapps.io/token-claims \
#     ./scripts/setup_entra.sh
#
#   # Or pass --help to see all environment variables and flags.
#

set -euo pipefail

usage() {
  cat <<'HELP'
Usage:
  ENTRA_TENANT_ID=<uuid> ADMIN_EMAIL=<email> [OPTIONS] ./scripts/setup_entra.sh

Options / Flags:
  -h, --help          Show this help text and exit
  --dry-run           Report intended changes without mutating Entra (same as DRY_RUN=1)
  --skip-secret       Do not mint/reset the Graph client secret (same as SKIP_SECRET=1)
  --skip-admin        Skip creating/updating the platform admin user (same as SKIP_ADMIN=1)

Required env vars:
  ENTRA_TENANT_ID     Target Entra (CIAM or workforce) tenant UUID. Verified against `az account show`.
  ADMIN_EMAIL         Platform admin contact email (required unless SKIP_ADMIN=1 / --skip-admin).

Optional env vars:
  ENVIRONMENT         Target ShipX env name for summary commands (default: <env>, e.g. demo|dev|staging|prod)
  FRONTEND_URL        SPA Front Door origin, e.g. https://shipx-demo-fde-xxx.z03.azurefd.net
                      (auto-read from `terraform -chdir=$TF_DIR output frontend_url` if unset)
  CLAIMS_ENDPOINT     Claims Container App URL, e.g. https://shipx-demo-entra-claims.xxx.azurecontainerapps.io (/token-claims is added if missing)
                      (auto-read from `terraform -chdir=$TF_DIR output entra_claims_endpoint_url` if unset)
  TF_DIR              Terraform directory for auto-reading outputs (default: infrastructure/azure)
  ENTRA_LOCAL_ACCOUNTS  true|false (default: auto-detected — true on *.ciamlogin.com CIAM tenants, false otherwise)
  ADMIN_NAME          Platform admin display name (default: "Platform Admin")
  ADMIN_PASSWORD      Platform admin password (default: randomly generated)
  TENANT_DOMAIN       Verified domain override (default: tenant's verified default domain)
  GRAPH_APP_NAME      Provisioner app display name (default: shipx-graph-provisioner)
  SPA_APP_NAME        SPA app display name (default: shipx-spa)
  SPA_APP_ID          Reuse an existing SPA app client id instead of lookup by display name
  GROUP_NAME          Platform admin security group name (default: platform_admin)
  RESOURCE_APP_NAME   Claims extension resource app display name (default: shipx-token-claims-api)
  RESOURCE_APP_ID     Reuse an existing claims resource app client id
  EXT_NAME            Custom auth extension display name (default: shipx-token-claims)
  SECRET_YEARS        Graph client secret lifetime in years (default: 1)
  SKIP_SECRET         Set to 1 to avoid rotating the Graph client secret
  SKIP_ADMIN          Set to 1 to skip platform admin user creation/password update
  DRY_RUN             Set to 1 to preview actions without mutating Entra
HELP
}

for arg in "$@"; do
  case "${arg}" in
    -h|--help)
      usage
      exit 0
      ;;
    --dry-run)
      DRY_RUN=1
      ;;
    --skip-secret)
      SKIP_SECRET=1
      ;;
    --skip-admin)
      SKIP_ADMIN=1
      ;;
    *)
      printf '\033[1;31m[setup-entra] ERROR:\033[0m Unknown argument: %s (run with --help)\n' "${arg}" >&2
      exit 1
      ;;
  esac
done

# ── Configuration defaults ────────────────────────────────────────────────────
GRAPH_V1="${GRAPH_V1:-https://graph.microsoft.com/v1.0}"
GRAPH_BETA="${GRAPH_BETA:-https://graph.microsoft.com/beta}"
ENVIRONMENT="${ENVIRONMENT:-<env>}"
TF_DIR="${TF_DIR:-infrastructure/azure}"

GRAPH_APP_NAME="${GRAPH_APP_NAME:-shipx-graph-provisioner}"
SPA_APP_NAME="${SPA_APP_NAME:-shipx-spa}"
GROUP_NAME="${GROUP_NAME:-platform_admin}"
ADMIN_NAME="${ADMIN_NAME:-Platform Admin}"
RESOURCE_APP_NAME="${RESOURCE_APP_NAME:-shipx-token-claims-api}"
EXT_NAME="${EXT_NAME:-shipx-token-claims}"
SECRET_YEARS="${SECRET_YEARS:-1}"
SKIP_SECRET="${SKIP_SECRET:-0}"
SKIP_ADMIN="${SKIP_ADMIN:-0}"
DRY_RUN="${DRY_RUN:-0}"

# Well-known Microsoft Graph resource & permission GUIDs.
MS_GRAPH_APP_ID="00000003-0000-0000-c000-000000000000"
SCOPE_OPENID="37f7f235-527c-4136-accd-4a02d197296e"
SCOPE_PROFILE="14dad69e-099b-42c9-810b-d002981feec1"
SCOPE_OFFLINE="7427e0e9-2fba-42fe-b0c0-848c9e6a8182"
PROVISIONED_ROLE_VALUE="CustomAuthenticationExtensions.Receive.Payload"

# Graph APPLICATION permissions for shipx-graph-provisioner:
#   User.ReadWrite.All                  — create/update tenant users
#   Group.ReadWrite.All                 — add users to {tenant}:{role} groups
#   User-PasswordProfile.ReadWrite.All  — set initial passwords (separate from User.ReadWrite.All)
#   CustomAuthenticationExtension.ReadWrite.All — the deploy points the token-claims extension at the claims app's new
#                                         address after a rebuild (scripts/reconcile_entra_claims_url.py); its id is
#                                         resolved by name from the Graph service principal (GRAPH_APP_PERM_NAMES)
#   Application.ReadWrite.OwnedBy       — on CIAM the extension's resource id must be api://<claims host>/<app id>, so
#                                         the same deploy step moves that app's identifier URI; OwnedBy limits it to
#                                         apps the provisioner owns (it is made an owner of that one app below)
declare -a GRAPH_APP_PERM_NAMES=("CustomAuthenticationExtension.ReadWrite.All" "Application.ReadWrite.OwnedBy")
declare -a GRAPH_APP_PERMS=(
  "741f803b-c850-494e-b5df-cde7c675a1ca:User.ReadWrite.All"
  "62a82d76-70ea-41e2-9197-370581804d09:Group.ReadWrite.All"
  "cc117bb9-00cf-4eb8-b580-ea2a878fe8f7:User-PasswordProfile.ReadWrite.All"
)

declare -a ACTION_ITEMS=()

# ── Logging helpers ───────────────────────────────────────────────────────────
phase() { printf '\n\033[1;36m━━━ %s ━━━\033[0m\n' "$*"; }
log()   { printf '\033[1;34m[setup-entra]\033[0m %s\n' "$*"; }
ok()    { printf '\033[1;32m[setup-entra]\033[0m %s\n' "$*"; }
warn()  { printf '\033[1;33m[setup-entra] WARN:\033[0m %s\n' "$*" >&2; }
die()   { printf '\033[1;31m[setup-entra] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }
would() { [ "${DRY_RUN}" = "1" ] && { log "DRY_RUN: would $*"; return 0; } || return 1; }
note_action() { ACTION_ITEMS+=("$*"); }

# ==============================================================================
# PHASE 1 — Preflight, Tenant Guard, Verified Domain & OIDC Discovery
# ==============================================================================
phase "Phase 1/4: Tenant guard, domain & OIDC discovery"

for cmd in az python3 curl openssl; do
  command -v "${cmd}" >/dev/null 2>&1 || die "${cmd} not found in PATH."
done

[ -n "${ENTRA_TENANT_ID:-}" ] || die \
  "ENTRA_TENANT_ID is required (the target CIAM/Entra tenant UUID).
  Refusing to guess — ShipX's Azure subscription lives in a different tenant."

if [ "${SKIP_ADMIN}" != "1" ] && [ -z "${ADMIN_EMAIL:-}" ]; then
  die "ADMIN_EMAIL is required (e.g. ADMIN_EMAIL=you@example.com), or pass --skip-admin / SKIP_ADMIN=1."
fi

az account show >/dev/null 2>&1 || die \
  "Not logged in. Run: az login --tenant ${ENTRA_TENANT_ID} --allow-no-subscriptions"

CURRENT_TENANT="$(az account show --query tenantId -o tsv)"
if [ "${CURRENT_TENANT}" != "${ENTRA_TENANT_ID}" ]; then
  die "Logged into tenant ${CURRENT_TENANT}, but ENTRA_TENANT_ID=${ENTRA_TENANT_ID}.
  Re-login against the target tenant:
    az login --tenant ${ENTRA_TENANT_ID} --allow-no-subscriptions"
fi
ok "Tenant confirmed: ${ENTRA_TENANT_ID}"

# Verified default domain
if [ -z "${TENANT_DOMAIN:-}" ]; then
  log "Resolving verified default domain…"
  TENANT_DOMAIN="$(az rest --method GET \
    --url "${GRAPH_V1}/domains?\$select=id,isVerified,isDefault" \
    --query "value[?isDefault && isVerified].id | [0]" -o tsv 2>/dev/null || true)"
  if [ -z "${TENANT_DOMAIN}" ]; then
    TENANT_DOMAIN="$(az rest --method GET \
      --url "${GRAPH_V1}/organization" \
      --query 'value[0].verifiedDomains[?isDefault]|[0].name' -o tsv 2>/dev/null || true)"
  fi
  [ -n "${TENANT_DOMAIN}" ] || die "Could not resolve verified default domain; set TENANT_DOMAIN explicitly."
fi
TENANT_SHORT="${TENANT_DOMAIN%%.*}"
ok "Verified domain: ${TENANT_DOMAIN}"

# Resolve real issuer, jwks_uri, and token_endpoint from OIDC discovery (never guess CIAM hosts)
log "Fetching OIDC discovery document…"
OIDC_ISSUER=""
OIDC_JWKS_URL=""
OIDC_TOKEN_ENDPOINT=""
IS_CIAM="false"

for BASE in \
  "https://${TENANT_SHORT}.ciamlogin.com/${ENTRA_TENANT_ID}/v2.0/.well-known/openid-configuration" \
  "https://login.microsoftonline.com/${ENTRA_TENANT_ID}/v2.0/.well-known/openid-configuration"
do
  DISCOVERY="$(curl -fsS "${BASE}" 2>/dev/null || true)"
  [ -n "${DISCOVERY}" ] || continue
  PARSED="$(printf '%s' "${DISCOVERY}" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print(d.get("issuer", ""))
print(d.get("jwks_uri", ""))
print(d.get("token_endpoint", ""))
' 2>/dev/null || true)"
  OIDC_ISSUER="$(printf '%s\n' "${PARSED}" | sed -n '1p')"
  OIDC_JWKS_URL="$(printf '%s\n' "${PARSED}" | sed -n '2p')"
  OIDC_TOKEN_ENDPOINT="$(printf '%s\n' "${PARSED}" | sed -n '3p')"
  if [ -n "${OIDC_ISSUER}" ] && [ -n "${OIDC_JWKS_URL}" ]; then
    if [[ "${BASE}" == *"ciamlogin.com"* ]]; then
      IS_CIAM="true"
    fi
    ok "OIDC discovery loaded from ${BASE}"
    break
  fi
done

if [ -z "${OIDC_ISSUER}" ] || [ -z "${OIDC_JWKS_URL}" ]; then
  warn "Could not read OIDC discovery document — do NOT guess issuer/jwks_uri."
  note_action "Fetch OIDC discovery manually: curl -s https://${TENANT_SHORT}.ciamlogin.com/${ENTRA_TENANT_ID}/v2.0/.well-known/openid-configuration | jq '{issuer, jwks_uri, token_endpoint}'"
  OIDC_ISSUER="<copy issuer from OIDC discovery>"
  OIDC_JWKS_URL="<copy jwks_uri from OIDC discovery>"
fi

if [ -z "${OIDC_TOKEN_ENDPOINT}" ]; then
  if [ "${IS_CIAM}" = "true" ]; then
    OIDC_TOKEN_ENDPOINT="https://${TENANT_SHORT}.ciamlogin.com/${TENANT_DOMAIN}/oauth2/v2.0/token"
  else
    OIDC_TOKEN_ENDPOINT="https://login.microsoftonline.com/${ENTRA_TENANT_ID}/oauth2/v2.0/token"
  fi
fi

# Default ENTRA_LOCAL_ACCOUNTS based on detected tenant type if caller didn't override
if [ -z "${ENTRA_LOCAL_ACCOUNTS:-}" ]; then
  LOCAL_ACCOUNTS="${IS_CIAM}"
else
  LOCAL_ACCOUNTS="$(printf '%s' "${ENTRA_LOCAL_ACCOUNTS}" | tr '[:upper:]' '[:lower:]')"
fi
log "Tenant type: $([ "${IS_CIAM}" = "true" ] && echo "Entra External ID (CIAM)" || echo "Workforce") (entra_local_accounts=${LOCAL_ACCOUNTS})"

# ==============================================================================
# PHASE 2 — Graph Provisioning App, Consent, Secret, Sign-Up & Email OTP
# ==============================================================================
phase "Phase 2/4: Graph provisioning app (${GRAPH_APP_NAME}) & tenant auth policies"

GRAPH_APP_ID="$(az ad app list --display-name "${GRAPH_APP_NAME}" --query "[?displayName=='${GRAPH_APP_NAME}'].appId | [0]" -o tsv 2>/dev/null || true)"
if [ -z "${GRAPH_APP_ID}" ] || [ "${GRAPH_APP_ID}" = "None" ]; then
  if would "create app registration '${GRAPH_APP_NAME}'"; then
    GRAPH_APP_ID="<would-be-created>"
  else
    log "Creating app registration '${GRAPH_APP_NAME}'…"
    GRAPH_APP_ID="$(az ad app create --display-name "${GRAPH_APP_NAME}" \
      --sign-in-audience AzureADMyOrg --query appId -o tsv)"
    ok "Created ${GRAPH_APP_NAME}: ${GRAPH_APP_ID}"
  fi
else
  ok "Reusing ${GRAPH_APP_NAME}: ${GRAPH_APP_ID}"
fi

GRAPH_CLIENT_SECRET=""
if [ "${GRAPH_APP_ID}" != "<would-be-created>" ]; then
  az ad sp show --id "${GRAPH_APP_ID}" >/dev/null 2>&1 || {
    would "create service principal for ${GRAPH_APP_ID}" || {
      log "Creating service principal for ${GRAPH_APP_NAME}…"
      az ad sp create --id "${GRAPH_APP_ID}" >/dev/null
    }
  }

  for PERM_NAME in "${GRAPH_APP_PERM_NAMES[@]}"; do
    PERM_ID="$(az ad sp show --id "${MS_GRAPH_APP_ID}" --query "appRoles[?value=='${PERM_NAME}'].id | [0]" -o tsv 2>/dev/null || true)"
    if [ -n "${PERM_ID}" ]; then
      GRAPH_APP_PERMS+=("${PERM_ID}:${PERM_NAME}")
    else
      warn "Could not resolve Graph permission ${PERM_NAME}; the deploy cannot update the claims address."
      note_action "Add Graph application permission ${PERM_NAME} to ${GRAPH_APP_NAME} and grant admin consent"
    fi
  done

  log "Reconciling Graph application permissions…"
  for ENTRY in "${GRAPH_APP_PERMS[@]}"; do
    PERM_ID="${ENTRY%%:*}"
    PERM_NAME="${ENTRY#*:}"
    HAS="$(az ad app show --id "${GRAPH_APP_ID}" \
      --query "requiredResourceAccess[?resourceAppId=='${MS_GRAPH_APP_ID}'].resourceAccess[] | [?id=='${PERM_ID}'] | length(@)" \
      -o tsv 2>/dev/null || echo 0)"
    if [ "${HAS}" != "0" ]; then
      ok "  ${PERM_NAME} already requested"
      continue
    fi
    would "add ${PERM_NAME} to ${GRAPH_APP_NAME}" && continue
    log "  adding ${PERM_NAME}…"
    az ad app permission add --id "${GRAPH_APP_ID}" \
      --api "${MS_GRAPH_APP_ID}" --api-permissions "${PERM_ID}=Role" >/dev/null
  done

  if ! would "grant admin consent for ${GRAPH_APP_NAME}"; then
    log "Granting admin consent for ${GRAPH_APP_NAME}…"
    if az ad app permission admin-consent --id "${GRAPH_APP_ID}" 2>/dev/null; then
      ok "Admin consent granted."
    else
      warn "Automatic admin consent failed for ${GRAPH_APP_NAME}."
    fi
  fi

  # Verify appRoleAssignments directly
  SP_OBJECT_ID="$(az ad sp show --id "${GRAPH_APP_ID}" --query id -o tsv 2>/dev/null || true)"
  if [ -n "${SP_OBJECT_ID}" ]; then
    GRANTED="$(az rest --method GET \
      --url "${GRAPH_V1}/servicePrincipals/${SP_OBJECT_ID}/appRoleAssignments" \
      --query 'value[].appRoleId' -o json 2>/dev/null || echo '[]')"
    MISSING=""
    for ENTRY in "${GRAPH_APP_PERMS[@]}"; do
      printf '%s' "${GRANTED}" | grep -qF "${ENTRY%%:*}" || MISSING="${MISSING} ${ENTRY#*:}"
    done
    if [ -n "${MISSING}" ]; then
      warn "Admin consent still MISSING for:${MISSING}"
      note_action "Grant admin consent in Entra portal → App registrations → ${GRAPH_APP_NAME} → API permissions (missing:${MISSING})"
    else
      ok "Verified all ${#GRAPH_APP_PERMS[@]} Graph application permissions are consented."
    fi
  fi

  if [ "${SKIP_SECRET}" = "1" ]; then
    log "SKIP_SECRET=1 — keeping existing Graph client secret."
  elif ! would "mint a ${SECRET_YEARS}y client secret for ${GRAPH_APP_NAME}"; then
    log "Minting client secret (${SECRET_YEARS}y)…"
    GRAPH_CLIENT_SECRET="$(az ad app credential reset --id "${GRAPH_APP_ID}" \
      --display-name "shipx-provisioner-$(date -u +%Y%m%d)" \
      --years "${SECRET_YEARS}" --query password -o tsv)"
    ok "Client secret minted (will be printed once in final summary)."
  fi
fi

# Disable self-service sign-up on CIAM user flows
log "Checking self-service sign-up on CIAM user flows…"
FLOWS="$(az rest --method GET --url "${GRAPH_BETA}/identity/authenticationEventsFlows" \
  --query 'value' -o json 2>/dev/null || true)"
if [ -z "${FLOWS}" ] || [ "${FLOWS}" = "null" ]; then
  if [ "${IS_CIAM}" = "true" ]; then
    warn "Could not read CIAM user flows (needs directory-admin rights)."
    note_action "Disable self-service sign-up in Entra portal → External Identities → User flows → Settings"
  else
    log "  No External ID user flows exposed (expected on non-CIAM tenant)."
  fi
else
  FLOW_IDS="$(printf '%s' "${FLOWS}" | python3 -c '
import json, sys
flows = json.load(sys.stdin) or []
for f in flows:
    start = f.get("onInteractiveAuthFlowStart") or {}
    if start.get("isSignUpAllowed") is True:
        print(f["id"])
' 2>/dev/null || true)"
  if [ -z "${FLOW_IDS}" ]; then
    ok "  Self-service sign-up already disabled on all user flows."
  else
    while read -r FLOW_ID; do
      [ -n "${FLOW_ID}" ] || continue
      would "disable self-service sign-up on flow ${FLOW_ID}" && continue
      log "  disabling self-service sign-up on flow ${FLOW_ID}…"
      if az rest --method PATCH \
        --url "${GRAPH_BETA}/identity/authenticationEventsFlows/${FLOW_ID}" \
        --headers "Content-Type=application/json" \
        --body '{"@odata.type":"#microsoft.graph.externalUsersSelfServiceSignUpEventsFlow","onInteractiveAuthFlowStart":{"@odata.type":"#microsoft.graph.onInteractiveAuthFlowStartExternalUsersSelfServiceSignUp","isSignUpAllowed":false}}' \
        >/dev/null 2>&1; then
        ok "  sign-up disabled on ${FLOW_ID}."
      else
        warn "  could not patch flow ${FLOW_ID}."
        note_action "Disable self-service sign-up manually on flow ${FLOW_ID} in Entra portal"
      fi
    done <<< "${FLOW_IDS}"
  fi
fi

# Email OTP status (report only — do not mutate tenant-wide auth methods)
EMAIL_METHOD="$(az rest --method GET \
  --url "${GRAPH_V1}/policies/authenticationMethodsPolicy/authenticationMethodConfigurations/Email" \
  --query 'state' -o tsv 2>/dev/null || true)"
if [ -n "${EMAIL_METHOD}" ]; then
  if [ "${EMAIL_METHOD}" = "enabled" ]; then
    ok "Email OTP (Forgot password?): enabled"
  else
    warn "Email OTP is '${EMAIL_METHOD}' — self-service password reset won't be offered to local accounts."
    note_action "Enable Email OTP in Entra admin center → Authentication methods → Email OTP if you want 'Forgot password?'"
  fi
else
  log "Email OTP status unreadable (check Entra admin center → Authentication methods → Email OTP)."
fi

# ==============================================================================
# PHASE 3 — SPA App Registration, Security Group & Platform Admin User
# (Runs BEFORE Phase 4 because Phase 4 requires SPA_APP_ID)
# ==============================================================================
phase "Phase 3/4: SPA app (${SPA_APP_NAME}), ${GROUP_NAME} group & platform admin"

if [ -z "${SPA_APP_ID:-}" ]; then
  SPA_APP_ID="$(az ad app list --display-name "${SPA_APP_NAME}" --query "[?displayName=='${SPA_APP_NAME}'].appId | [0]" -o tsv 2>/dev/null || true)"
fi

if [ -z "${SPA_APP_ID}" ] || [ "${SPA_APP_ID}" = "None" ]; then
  if would "create public-client SPA app '${SPA_APP_NAME}'"; then
    SPA_APP_ID="<would-be-created>"
    SPA_OBJECT_ID=""
  else
    log "Creating public-client app registration '${SPA_APP_NAME}'…"
    SPA_APP_ID="$(az ad app create --display-name "${SPA_APP_NAME}" \
      --is-fallback-public-client true --query appId -o tsv)"
    SPA_OBJECT_ID="$(az ad app show --id "${SPA_APP_ID}" --query id -o tsv)"
    ok "Created ${SPA_APP_NAME}: ${SPA_APP_ID}"
  fi
else
  SPA_OBJECT_ID="$(az ad app show --id "${SPA_APP_ID}" --query id -o tsv)"
  ok "Reusing ${SPA_APP_NAME}: ${SPA_APP_ID}"
  if ! would "ensure --is-fallback-public-client true on ${SPA_APP_ID}"; then
    az ad app update --id "${SPA_APP_ID}" --is-fallback-public-client true >/dev/null
  fi
fi

if [ "${SPA_APP_ID}" != "<would-be-created>" ]; then
  az ad sp show --id "${SPA_APP_ID}" >/dev/null 2>&1 || {
    would "create service principal for ${SPA_APP_ID}" || {
      log "Creating service principal for ${SPA_APP_NAME}…"
      az ad sp create --id "${SPA_APP_ID}" >/dev/null
    }
  }

  if ! would "register & admin-consent OIDC scopes (openid/profile/offline_access) on ${SPA_APP_ID}"; then
    log "Registering + admin-consenting OIDC delegated scopes…"
    az ad app permission add --id "${SPA_APP_ID}" --api "${MS_GRAPH_APP_ID}" \
      --api-permissions "${SCOPE_OPENID}=Scope" "${SCOPE_PROFILE}=Scope" "${SCOPE_OFFLINE}=Scope" >/dev/null 2>&1 || true
    CONSENTED="false"
    for attempt in 1 2 3 4 5; do
      if az ad app permission admin-consent --id "${SPA_APP_ID}" 2>/dev/null; then
        CONSENTED="true"
        break
      fi
      log "  admin-consent not ready yet (attempt ${attempt}/5); retrying in 10s…"
      sleep 10
    done
    [ "${CONSENTED}" = "true" ] && ok "OIDC scopes consented." || {
      warn "Automatic OIDC admin-consent failed for ${SPA_APP_NAME}."
      note_action "Grant admin consent in Entra portal → App registrations → ${SPA_APP_NAME} → API permissions"
    }
  fi

  if ! would "set groupMembershipClaims=SecurityGroup on ${SPA_APP_ID}"; then
    log "Enabling SecurityGroup claim on ${SPA_APP_NAME}…"
    az rest --method PATCH --url "${GRAPH_V1}/applications/${SPA_OBJECT_ID}" \
      --headers "Content-Type=application/json" \
      --body '{"groupMembershipClaims": "SecurityGroup"}' >/dev/null
    ok "SecurityGroup claim enabled."
  fi
fi

# platform_admin security group
GROUP_ID="$(az ad group list --display-name "${GROUP_NAME}" --query "[?displayName=='${GROUP_NAME}'].id | [0]" -o tsv 2>/dev/null || true)"
if [ -z "${GROUP_ID}" ] || [ "${GROUP_ID}" = "None" ]; then
  if would "create security group '${GROUP_NAME}'"; then
    GROUP_ID="<would-be-created>"
  else
    log "Creating security group '${GROUP_NAME}'…"
    GROUP_ID="$(az ad group create --display-name "${GROUP_NAME}" --mail-nickname "${GROUP_NAME}" --query id -o tsv)"
    ok "Created group ${GROUP_NAME}: ${GROUP_ID}"
  fi
else
  ok "Reusing group ${GROUP_NAME}: ${GROUP_ID}"
fi

# Platform admin user
ADMIN_LOGIN=""
ADMIN_PASSWORD_OUT=""
if [ "${SKIP_ADMIN}" = "1" ]; then
  log "SKIP_ADMIN=1 — skipping platform admin user provisioning."
else
  case "${ADMIN_EMAIL}" in
    *@"${TENANT_DOMAIN}") UPN="${ADMIN_EMAIL}" ;;
    *) UPN="$(printf '%s' "${ADMIN_EMAIL}" | tr '@' '_')@${TENANT_DOMAIN}" ;;
  esac

  if would "create/update platform admin user (${ADMIN_EMAIL}) and add to '${GROUP_NAME}'"; then
    ADMIN_LOGIN="$( [ "${LOCAL_ACCOUNTS}" = "true" ] && echo "${ADMIN_EMAIL} (email)" || echo "${UPN} (UPN)" )"
  else
    ADMIN_PASSWORD_OUT="${ADMIN_PASSWORD:-$(openssl rand -base64 18)A1!}"
    if [ "${LOCAL_ACCOUNTS}" = "true" ]; then
      ADMIN_LOGIN="${ADMIN_EMAIL} (email local account)"
      FILTER_ENC="$(python3 -c "import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1]))" \
        "identities/any(i:i/issuerAssignedId eq '${ADMIN_EMAIL}' and i/issuer eq '${TENANT_DOMAIN}')")"
      USER_ID="$(az rest --method GET \
        --url "${GRAPH_V1}/users?\$filter=${FILTER_ENC}&\$select=id&\$count=true" \
        --headers "ConsistencyLevel=eventual" --query 'value[0].id' -o tsv 2>/dev/null || true)"
      if [ -z "${USER_ID}" ]; then
        log "Creating LOCAL account for ${ADMIN_EMAIL}…"
        USER_ID="$(az rest --method POST --url "${GRAPH_V1}/users" \
          --headers "Content-Type=application/json" \
          --body "{
            \"accountEnabled\": true,
            \"displayName\": \"${ADMIN_NAME}\",
            \"creationType\": \"LocalAccount\",
            \"identities\": [ {\"signInType\":\"emailAddress\",\"issuer\":\"${TENANT_DOMAIN}\",\"issuerAssignedId\":\"${ADMIN_EMAIL}\"} ],
            \"passwordProfile\": {\"password\":\"${ADMIN_PASSWORD_OUT}\",\"forceChangePasswordNextSignIn\":false},
            \"passwordPolicies\": \"DisablePasswordExpiration\"
          }" --query id -o tsv)"
      else
        log "Reusing local account ${ADMIN_EMAIL} (${USER_ID}); updating password…"
        az rest --method PATCH --url "${GRAPH_V1}/users/${USER_ID}" \
          --headers "Content-Type=application/json" \
          --body "{\"passwordProfile\":{\"password\":\"${ADMIN_PASSWORD_OUT}\",\"forceChangePasswordNextSignIn\":false}}" >/dev/null
      fi
    else
      ADMIN_LOGIN="${UPN} (UPN member account)"
      USER_ID="$(az ad user show --id "${UPN}" --query id -o tsv 2>/dev/null || true)"
      if [ -z "${USER_ID}" ]; then
        log "Creating member account ${UPN}…"
        USER_ID="$(az ad user create \
          --display-name "${ADMIN_NAME}" \
          --user-principal-name "${UPN}" \
          --mail-nickname "$(printf '%s' "${ADMIN_EMAIL%@*}" | tr -cd 'A-Za-z0-9._-')" \
          --password "${ADMIN_PASSWORD_OUT}" \
          --force-change-password-next-sign-in false \
          --query id -o tsv)"
      else
        log "Reusing member account ${UPN} (${USER_ID}); updating password…"
        az ad user update --id "${UPN}" --password "${ADMIN_PASSWORD_OUT}" --force-change-password-next-sign-in false >/dev/null
      fi
      az rest --method PATCH --url "${GRAPH_V1}/users/${USER_ID}" \
        --headers "Content-Type=application/json" \
        --body "{\"otherMails\":[\"${ADMIN_EMAIL}\"]}" >/dev/null
    fi

    if az ad group member check --group "${GROUP_ID}" --member-id "${USER_ID}" --query value -o tsv 2>/dev/null | grep -qi true; then
      ok "Admin user already in '${GROUP_NAME}'."
    else
      log "Adding admin user to '${GROUP_NAME}'…"
      az ad group member add --group "${GROUP_ID}" --member-id "${USER_ID}" >/dev/null
      ok "Added admin user to '${GROUP_NAME}'."
    fi
  fi
fi

# ==============================================================================
# PHASE 4 — Claims Provider Resource App, Redirect URI & Custom Auth Extension
# (Depends on SPA_APP_ID from Phase 3)
# ==============================================================================
phase "Phase 4/4: Claims resource app (${RESOURCE_APP_NAME}), redirect URI & custom extension"

# Auto-read Terraform outputs if URLs weren't supplied on the command line
tf_out() { terraform -chdir="${TF_DIR}" output -raw "$1" 2>/dev/null || true; }
if [ -z "${FRONTEND_URL:-}" ] && command -v terraform >/dev/null 2>&1; then
  FRONTEND_URL="$(tf_out frontend_url)"
fi
if [ -z "${CLAIMS_ENDPOINT:-}" ] && command -v terraform >/dev/null 2>&1; then
  CLAIMS_ENDPOINT="$(tf_out entra_claims_endpoint_url)"
fi
# Entra calls the target URL verbatim, so it must end in the claims route: accept the bare app URL too.
if [ -n "${CLAIMS_ENDPOINT:-}" ]; then
  CLAIMS_ENDPOINT="${CLAIMS_ENDPOINT%/}"
  case "${CLAIMS_ENDPOINT}" in
    */token-claims) ;;
    *) CLAIMS_ENDPOINT="${CLAIMS_ENDPOINT}/token-claims" ;;
  esac
fi

# 4a. Resource app (audience for inbound Entra custom-extension tokens) — always safe before first deploy
if [ -z "${RESOURCE_APP_ID:-}" ]; then
  RESOURCE_APP_ID="$(az ad app list --display-name "${RESOURCE_APP_NAME}" --query "[?displayName=='${RESOURCE_APP_NAME}'].appId | [0]" -o tsv 2>/dev/null || true)"
fi
if [ -z "${RESOURCE_APP_ID}" ] || [ "${RESOURCE_APP_ID}" = "None" ]; then
  if would "create claims resource app '${RESOURCE_APP_NAME}'"; then
    RESOURCE_APP_ID="<would-be-created>"
    RESOURCE_OBJECT_ID=""
  else
    log "Creating claims resource app '${RESOURCE_APP_NAME}'…"
    RESOURCE_APP_ID="$(az ad app create --display-name "${RESOURCE_APP_NAME}" --sign-in-audience AzureADMyOrg --query appId -o tsv)"
    RESOURCE_OBJECT_ID="$(az ad app show --id "${RESOURCE_APP_ID}" --query id -o tsv)"
    ok "Created ${RESOURCE_APP_NAME}: ${RESOURCE_APP_ID}"
  fi
else
  RESOURCE_OBJECT_ID="$(az ad app show --id "${RESOURCE_APP_ID}" --query id -o tsv)"
  ok "Reusing ${RESOURCE_APP_NAME}: ${RESOURCE_APP_ID}"
fi

if [ "${RESOURCE_APP_ID}" != "<would-be-created>" ]; then
  RESOURCE_URI="api://${RESOURCE_APP_ID}"
  CUR_URIS="$(az ad app show --id "${RESOURCE_APP_ID}" --query 'identifierUris' -o json)"
  if ! printf '%s' "${CUR_URIS}" | grep -qF "${RESOURCE_URI}"; then
    would "set identifier URI ${RESOURCE_URI}" || {
      az ad app update --id "${RESOURCE_APP_ID}" --identifier-uris "${RESOURCE_URI}" >/dev/null 2>&1 || \
        warn "Could not set identifier URI ${RESOURCE_URI}; appId still works as resourceId."
    }
  fi

  HAS_ROLE="$(az ad app show --id "${RESOURCE_APP_ID}" \
    --query "appRoles[?value=='${PROVISIONED_ROLE_VALUE}'] | length(@)" -o tsv 2>/dev/null || echo 0)"
  if [ "${HAS_ROLE}" = "0" ]; then
    if ! would "expose app role ${PROVISIONED_ROLE_VALUE} on ${RESOURCE_APP_NAME}"; then
      log "Exposing app role ${PROVISIONED_ROLE_VALUE}…"
      ROLE_ID="$(python3 -c 'import uuid;print(uuid.uuid4())')"
      az rest --method PATCH \
        --url "${GRAPH_BETA}/applications/${RESOURCE_OBJECT_ID}" \
        --headers "Content-Type=application/json" \
        --body "{\"appRoles\": [ {
          \"id\": \"${ROLE_ID}\",
          \"allowedMemberTypes\": [\"Application\"],
          \"displayName\": \"Receive token-issuance payload\",
          \"description\": \"Entra custom authentication extensions call this API.\",
          \"value\": \"${PROVISIONED_ROLE_VALUE}\",
          \"isEnabled\": true } ]}" >/dev/null || \
        warn "Could not add app role ${PROVISIONED_ROLE_VALUE}."
    fi
  fi

  az ad sp show --id "${RESOURCE_APP_ID}" >/dev/null 2>&1 || {
    would "create service principal for ${RESOURCE_APP_ID}" || \
      az ad sp create --id "${RESOURCE_APP_ID}" >/dev/null
  }
fi

# 4b. Public-client redirect URI on SPA app (requires FRONTEND_URL)
REDIRECT_URI=""
if [ -n "${FRONTEND_URL:-}" ]; then
  FRONTEND_URL="${FRONTEND_URL%/}"
  REDIRECT_URI="${FRONTEND_URL}/auth/callback"
  if [ "${SPA_APP_ID}" != "<would-be-created>" ]; then
    log "Ensuring publicClient redirect URI: ${REDIRECT_URI}"
    PLATFORMS="$(az ad app show --id "${SPA_APP_ID}" --query '{spa: spa.redirectUris, publicClient: publicClient.redirectUris}' -o json)"
    REDIRECT_PATCH="$(printf '%s' "${PLATFORMS}" | python3 -c '
import sys, json
want = sys.argv[1]
cur = json.load(sys.stdin) or {}
spa = [u for u in (cur.get("spa") or []) if u != want]
public = sorted(set((cur.get("publicClient") or []) + [want]))
changed = spa != (cur.get("spa") or []) or public != sorted(cur.get("publicClient") or [])
print(json.dumps({
    "changed": changed,
    "body": {"spa": {"redirectUris": spa}, "publicClient": {"redirectUris": public}},
}))' "${REDIRECT_URI}")"
    if [ "$(printf '%s' "${REDIRECT_PATCH}" | python3 -c 'import sys,json;print(json.load(sys.stdin)["changed"])')" = "True" ]; then
      if ! would "patch ${SPA_APP_NAME} publicClient.redirectUris += ${REDIRECT_URI} (and remove from spa)"; then
        TMP_REDIRECT_BODY="$(mktemp)"
        printf '%s' "${REDIRECT_PATCH}" \
          | python3 -c 'import sys,json;print(json.dumps(json.load(sys.stdin)["body"]))' > "${TMP_REDIRECT_BODY}"
        az rest --method PATCH \
          --url "${GRAPH_BETA}/applications/${SPA_OBJECT_ID}" \
          --headers "Content-Type=application/json" \
          --body "@${TMP_REDIRECT_BODY}" >/dev/null
        rm -f "${TMP_REDIRECT_BODY}"
        ok "Redirect URI set under publicClient only."
      fi
    else
      ok "Redirect URI already correct."
    fi
  fi
else
  warn "FRONTEND_URL not set and not in Terraform outputs — skipping redirect URI registration for now."
fi

# 4c. Custom authentication extension + listener (requires CLAIMS_ENDPOINT)
# Writing the extension needs the delegated scope CustomAuthenticationExtension.ReadWrite.All, which the Azure CLI can
# never get on a CIAM tenant: `az login --scope …` fails with AADSTS65002 (Microsoft's first-party CLI is not
# preauthorized for it), and a directory-admin role does not help (found live 2026-12-06). Fall back to the portal or
# Microsoft Graph PowerShell; after the first deploy with CustomAuthenticationExtension.ReadWrite.All consented on
# shipx-graph-provisioner, the deploy keeps the address current itself (scripts/reconcile_entra_claims_url.py).
ext_scope_hint() {
  warn "Graph refused to write the custom authentication extension: the Azure CLI cannot hold the scope it needs."
  note_action "Set the extension's target URL to ${CLAIMS_ENDPOINT} in the Entra admin center (External Identities → Custom authentication extensions → ${EXT_NAME} → Endpoint configuration), or with Graph PowerShell: Connect-MgGraph -TenantId ${ENTRA_TENANT_ID} -Scopes CustomAuthenticationExtension.ReadWrite.All"
}
if [ -n "${CLAIMS_ENDPOINT:-}" ] && [ "${SPA_APP_ID}" != "<would-be-created>" ] && [ "${RESOURCE_APP_ID}" != "<would-be-created>" ]; then
  EXT_BODY="$(cat <<JSON
{
  "@odata.type": "#microsoft.graph.onTokenIssuanceStartCustomExtension",
  "displayName": "${EXT_NAME}",
  "description": "ShipX DB-backed tenant_id/role claims provider.",
  "endpointConfiguration": { "@odata.type": "#microsoft.graph.httpRequestEndpoint", "targetUrl": "${CLAIMS_ENDPOINT}" },
  "authenticationConfiguration": { "@odata.type": "#microsoft.graph.azureAdTokenAuthentication", "resourceId": "${RESOURCE_APP_ID}" },
  "claimsForTokenConfiguration": [ { "claimIdInApiResponse": "tenant_id" }, { "claimIdInApiResponse": "role" } ]
}
JSON
)"
  EXT_ID="$(az rest --method GET \
    --url "${GRAPH_BETA}/identity/customAuthenticationExtensions?\$filter=displayName eq '${EXT_NAME}'" \
    --query 'value[0].id' -o tsv 2>/dev/null || true)"
  if [ -z "${EXT_ID}" ]; then
    if ! would "create custom authentication extension '${EXT_NAME}' → ${CLAIMS_ENDPOINT}"; then
      log "Creating custom authentication extension '${EXT_NAME}' → ${CLAIMS_ENDPOINT}…"
      if EXT_ID="$(az rest --method POST \
        --url "${GRAPH_BETA}/identity/customAuthenticationExtensions" \
        --headers "Content-Type=application/json" --body "${EXT_BODY}" --query id -o tsv)"; then
        ok "Created extension: ${EXT_ID}"
      else
        EXT_ID=""
        ext_scope_hint
      fi
    fi
  else
    if ! would "reconcile custom authentication extension ${EXT_ID}"; then
      log "Reconciling custom authentication extension ${EXT_ID}…"
      if az rest --method PATCH \
        --url "${GRAPH_BETA}/identity/customAuthenticationExtensions/${EXT_ID}" \
        --headers "Content-Type=application/json" --body "${EXT_BODY}" >/dev/null; then
        ok "Reconciled extension: ${EXT_ID}"
      else
        ext_scope_hint
      fi
    fi
  fi

  # The deploy (scripts/reconcile_entra_claims_url.py) moves the resource app's identifier URI with the claims host,
  # which Application.ReadWrite.OwnedBy allows only on an app the provisioner owns. The resource app is the one in the
  # extension's resource id (api://<host>/<app id>), not found by name: a second app may share the name.
  if [ -n "${EXT_ID:-}" ] && [ "${GRAPH_APP_ID}" != "<would-be-created>" ]; then
    EXT_RESOURCE_ID="$(az rest --method GET \
      --url "${GRAPH_BETA}/identity/customAuthenticationExtensions/${EXT_ID}" \
      --query 'authenticationConfiguration.resourceId' -o tsv 2>/dev/null || true)"
    EXT_RESOURCE_APP_ID="${EXT_RESOURCE_ID##*/}"
    PROVISIONER_SP_ID="$(az ad sp show --id "${GRAPH_APP_ID}" --query id -o tsv 2>/dev/null || true)"
    if [ -n "${EXT_RESOURCE_APP_ID}" ] && [ -n "${PROVISIONER_SP_ID}" ]; then
      IS_OWNER="$(az ad app owner list --id "${EXT_RESOURCE_APP_ID}" --query "[?id=='${PROVISIONER_SP_ID}'] | length(@)" -o tsv 2>/dev/null || echo 0)"
      if [ "${IS_OWNER}" != "0" ]; then
        ok "${GRAPH_APP_NAME} already owns the extension's resource app (${EXT_RESOURCE_APP_ID})."
      elif ! would "make ${GRAPH_APP_NAME} an owner of the extension's resource app ${EXT_RESOURCE_APP_ID}"; then
        if az ad app owner add --id "${EXT_RESOURCE_APP_ID}" --owner-object-id "${PROVISIONER_SP_ID}" >/dev/null; then
          ok "${GRAPH_APP_NAME} now owns the extension's resource app (${EXT_RESOURCE_APP_ID})."
        else
          warn "Could not make ${GRAPH_APP_NAME} an owner of ${EXT_RESOURCE_APP_ID}."
          note_action "Make ${GRAPH_APP_NAME} an owner of app ${EXT_RESOURCE_APP_ID}: az ad app owner add --id ${EXT_RESOURCE_APP_ID} --owner-object-id ${PROVISIONER_SP_ID}"
        fi
      fi
    else
      warn "Could not read the extension's resource app; the deploy cannot move its identifier URI."
    fi
  fi

  if [ -n "${EXT_ID:-}" ]; then
    LISTENER_ID="$(az rest --method GET \
      --url "${GRAPH_BETA}/identity/authenticationEventListeners" \
      --query "value[?handler.customExtension.id=='${EXT_ID}'] | [0].id" -o tsv 2>/dev/null || true)"
    if [ -z "${LISTENER_ID}" ]; then
      if ! would "bind extension ${EXT_ID} to SPA app ${SPA_APP_ID}"; then
        log "Binding extension to ${SPA_APP_NAME} (${SPA_APP_ID})…"
        az rest --method POST \
          --url "${GRAPH_BETA}/identity/authenticationEventListeners" \
          --headers "Content-Type=application/json" \
          --body "{
            \"@odata.type\": \"#microsoft.graph.onTokenIssuanceStartListener\",
            \"conditions\": { \"applications\": { \"includeApplications\": [ { \"appId\": \"${SPA_APP_ID}\" } ] } },
            \"handler\": { \"@odata.type\": \"#microsoft.graph.onTokenIssuanceStartCustomExtensionHandler\",
                           \"customExtension\": { \"id\": \"${EXT_ID}\" } }
          }" >/dev/null
        ok "Extension listener bound."
      fi
    else
      ok "Extension listener already bound (${LISTENER_ID})."
    fi
  fi

  # Optional claims mapping (effective on workforce; harmless no-op on CIAM)
  if ! would "request optional tenant_id/role claims mapping on ${SPA_APP_NAME}"; then
    CLAIMS_JSON='[
      { "name": "tenant_id", "source": "customClaimsProvider", "essential": false, "additionalProperties": [] },
      { "name": "role",      "source": "customClaimsProvider", "essential": false, "additionalProperties": [] }
    ]'
    az rest --method PATCH \
      --url "${GRAPH_V1}/applications/${SPA_OBJECT_ID}" \
      --headers "Content-Type=application/json" \
      --body "{
        \"api\": { \"acceptMappedClaims\": true, \"requestedAccessTokenVersion\": 2 },
        \"optionalClaims\": { \"idToken\": ${CLAIMS_JSON}, \"accessToken\": ${CLAIMS_JSON}, \"saml2Token\": [] }
      }" >/dev/null 2>&1 || true
  fi

  if ! would "grant admin consent for claims resource app ${RESOURCE_APP_ID}"; then
    if ! az ad app permission admin-consent --id "${RESOURCE_APP_ID}" 2>/dev/null; then
      warn "Automatic consent didn't complete for ${RESOURCE_APP_NAME}."
      note_action "Grant extension permission in Entra portal → Enterprise applications → Custom authentication extensions → ${EXT_NAME} → Grant permission"
    fi
  fi
elif [ -z "${CLAIMS_ENDPOINT:-}" ]; then
  warn "CLAIMS_ENDPOINT not set and not in Terraform outputs — skipping custom auth extension binding for now."
fi

if [ -z "${FRONTEND_URL:-}" ] || [ -z "${CLAIMS_ENDPOINT:-}" ]; then
  note_action "After your first Azure deploy creates Front Door & the claims Container App, re-run this script idempotently to register the redirect URI and bind the claims extension:
    ENTRA_TENANT_ID=${ENTRA_TENANT_ID} ENVIRONMENT=${ENVIRONMENT} SKIP_SECRET=1 SKIP_ADMIN=1 \\
      FRONTEND_URL=https://<frontdoor-host> \\
      CLAIMS_ENDPOINT=https://<claims-app>.azurecontainerapps.io/ \\
      ./scripts/setup_entra.sh"
fi

# ==============================================================================
# PHASE 5 — Unified Output Summary (All Required Values)
# ==============================================================================
APP_BASE_URL_OUT="${FRONTEND_URL:-https://<frontdoor-host>}"
REDIRECT_URI_OUT="${REDIRECT_URI:-https://<frontdoor-host>/auth/callback}"

cat <<SUMMARY

================================================================================
 ShipX Entra Setup Complete — Required Values (${ENVIRONMENT})
================================================================================

1) Paste into infrastructure/azure/environments/${ENVIRONMENT}.tfvars:

auth_provider                 = "azure"
entra_local_accounts          = ${LOCAL_ACCOUNTS}
auth_cookie_samesite          = "Lax"
app_base_url                  = "${APP_BASE_URL_OUT}"
entra_redirect_uri            = "${REDIRECT_URI_OUT}"
oidc_jwks_url                 = "${OIDC_JWKS_URL}"
oidc_audience                 = "${SPA_APP_ID}"
oidc_issuer                   = "${OIDC_ISSUER}"
entra_user_domain             = "${TENANT_DOMAIN}"
entra_platform_admin_group_id = "${GROUP_ID}"
entra_client_id               = "${SPA_APP_ID}"
entra_token_endpoint          = "${OIDC_TOKEN_ENDPOINT}"
entra_claims_caller_audience  = "${RESOURCE_APP_ID}"
entra_claims_caller_issuer    = "${OIDC_ISSUER}"
entra_claims_caller_jwks_url  = "${OIDC_JWKS_URL}"
entra_graph_tenant_id         = "${ENTRA_TENANT_ID}"
entra_graph_client_id         = "${GRAPH_APP_ID}"

SUMMARY

if [ -n "${GRAPH_CLIENT_SECRET}" ]; then
  cat <<SECRET_SUMMARY
2) GitHub Environment secret (shown ONCE — NEVER commit to tfvars):

  ENTRA_GRAPH_CLIENT_SECRET = ${GRAPH_CLIENT_SECRET}

  Store it with:
    gh secret set ENTRA_GRAPH_CLIENT_SECRET --env ${ENVIRONMENT}

  (Note: 'az ad app credential reset' replaces previous secrets on ${GRAPH_APP_NAME}.)

SECRET_SUMMARY
else
  cat <<SECRET_SKIPPED
2) GitHub Environment secret:
  Skipped (SKIP_SECRET=1 or DRY_RUN=1) — existing ENTRA_GRAPH_CLIENT_SECRET unchanged.

SECRET_SKIPPED
fi

if [ -n "${ADMIN_LOGIN}" ]; then
  cat <<ADMIN_SUMMARY
3) Platform Admin credentials (shown ONCE):

  Login         : ${ADMIN_LOGIN}
  Contact email : ${ADMIN_EMAIL}
  Password      : ${ADMIN_PASSWORD_OUT:-<dry-run>}
  Group         : ${GROUP_NAME} (${GROUP_ID})

ADMIN_SUMMARY
else
  cat <<ADMIN_SKIPPED
3) Platform Admin credentials:
  Skipped (SKIP_ADMIN=1) — group ${GROUP_NAME} (${GROUP_ID}) ensured.

ADMIN_SKIPPED
fi

if [ "${#ACTION_ITEMS[@]}" -gt 0 ]; then
  printf '4) Remaining manual / follow-up items:\n\n'
  idx=1
  for item in "${ACTION_ITEMS[@]}"; do
    printf '  %d. %s\n' "${idx}" "${item}"
    idx=$((idx + 1))
  done
  printf '\n'
fi

printf '================================================================================\n'
