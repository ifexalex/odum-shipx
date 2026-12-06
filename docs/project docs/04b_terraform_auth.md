# Task 04b — Terraform: Cognito User Pool & Multi-Tenant Auth

## Objective

Create the Terraform module for Amazon Cognito — the single shared User Pool for all tenants with `custom:tenant_id` as an immutable custom attribute.

## Depends On

- Task 01 (Terraform directory structure)

## Architecture Context

- **Single Cognito User Pool** for all tenants (up to 50K MAU free tier)
- Custom attributes: `custom:tenant_id` (immutable after creation), `custom:role`
- Cognito Groups prefixed with tenant_id: `{tenant_id}:china_office_staff`
- Platform Admin has `custom:tenant_id = PLATFORM`
- JWT tokens include `custom:tenant_id` and `cognito:groups`
- Password policy: min 8 chars, requires uppercase, lowercase, numbers

## Deliverables

### File: `infrastructure/aws/modules/cognito/main.tf`

**Resources:**
- `aws_cognito_user_pool` — "logistics-users-{env}"
  - Custom attributes:
    - `custom:tenant_id` — string, mutable = false (immutable after set)
    - `custom:role` — string, mutable = true
  - Password policy: min_length=8, require_lowercase=true, require_uppercase=true, require_numbers=true, require_symbols=false
  - MFA: optional (for admin roles)
  - Auto-verified attributes: email
  - Schema: email (required, mutable), name (required, mutable)
  - Account recovery: email
  - admin_create_user_config: allow_admin_create_user_only = true (users can't self-register in v1)
  - Invite message: customized for logistics platform

- `aws_cognito_user_pool_client` — "logistics-web-client"
  - explicit_auth_flows: ADMIN_NO_SRP_AUTH, USER_PASSWORD_AUTH, ALLOW_REFRESH_TOKEN_AUTH
  - token_validity: access_token = 1 hour, id_token = 1 hour, refresh_token = 30 days
  - read_attributes: all standard + custom:tenant_id + custom:role
  - write_attributes: standard only (NOT custom:tenant_id — prevents user modification)

- `aws_cognito_user_pool_domain` — "{project}-{env}" (Cognito hosted UI domain)

**Outputs:** user_pool_id, user_pool_arn, client_id, user_pool_domain

### File: `infrastructure/aws/modules/cognito/variables.tf`

```hcl
variable "project_name" { type = string }
variable "environment" { type = string }
variable "callback_urls" { type = list(string), default = ["http://localhost:3000/callback"] }
variable "logout_urls" { type = list(string), default = ["http://localhost:3000/logout"] }
```

## Roles & Group Naming Convention

When a tenant user is created, they are added to a Cognito group with the naming pattern:
```
{tenant_id}:{role}
```

Example groups for tenant `abc-123`:
- `abc-123:tenant_admin`
- `abc-123:china_office_staff`
- `abc-123:nigeria_office_staff`
- `abc-123:warehouse_attendant`
- `abc-123:customer`

Platform Admin group: `PLATFORM:platform_admin`

Groups are created dynamically by the Tenant Management Lambda when users are provisioned (not in Terraform).

## Acceptance Criteria

- [x] User Pool has `custom:tenant_id` as immutable custom attribute
- [x] User Pool Client cannot write `custom:tenant_id` (prevents user self-modification)
- [x] Admin-only user creation (no self-registration)
- [x] Token validity: 1h access, 1h id, 30d refresh
- [x] Password policy: min 8 chars, upper+lower+numbers required
- [ ] `terraform plan` succeeds — **`terraform validate` passes (audited 2026-11-11); a real `plan` needs AWS credentials this environment does not have, so the stronger claim is unverified.** Same caveat as `04c_terraform_api_gateway.md`.

## Platform admins' pool (platform audit Phase 1b, 2026-11-28)

`aws_cognito_user_pool.platform` (`{project}-platform-admins-{env}`) and `aws_cognito_user_pool_client.platform_web`, both in `modules/cognito`. MFA `ON` with software tokens only; password policy 14 characters with upper, lower, number and symbol, temporary passwords valid 2 days; admin-created users only; `deletion_protection = ACTIVE`. The client is public (no secret) with `ALLOW_USER_SRP_AUTH` (console sign-in), `ALLOW_USER_PASSWORD_AUTH` (the server-side step-up) and `ALLOW_REFRESH_TOKEN_AUTH`; ID and access tokens last 15 minutes, the refresh token 8 hours; token revocation on. Outputs `platform_user_pool_id`, `platform_user_pool_arn`, `platform_client_id`; the root exposes `cognito_platform_user_pool_id` and `cognito_platform_client_id` for the SPA's `VITE_COGNITO_PLATFORM_*`. The pool keeps `custom:tenant_id` and `custom:role` only so the shared provisioning code works; the backend never reads them from a platform-pool token.

## Implementation notes / ground-truth gaps found

- **Entra kept calling a deleted claims app after a dev rebuild (2026-12-06).** The `shipx-token-claims` custom
  authentication extension's `targetUrl` is set by `scripts/setup_entra.sh`, but each rebuilt Container Apps
  environment gets a new random default domain, so the URL changed and every sign-in failed with `AADSTS1100001`
  (underlying 1003027). The Azure deploy now re-points it (`scripts/reconcile_entra_claims_url.py`, see
  `18_cicd_pipeline.md`). New Graph application permission on `shipx-graph-provisioner`:
  `CustomAuthenticationExtension.ReadWrite.All`. On CIAM the resource id must be `api://<claims host>/<app id>`
  (Graph 400 `DomainNameDoesNotMatch` when only the URL changed, the second deploy run), and the deploy cannot get
  rights over the resource app (an app cannot own another app on CIAM; `Application.ReadWrite.All` declined), so the
  claims address is now the **stable Front Door host**: `azurerm_cdn_frontdoor_route.claims` sends `/token-claims` to
  the claims Container App and `entra_claims_endpoint_url` is `<frontend_url>/token-claims`. The extension and the
  resource app's identifier URI are set once; rebuilds change nothing in Entra. **Threat model:** whoever holds that app's secret could point
  sign-in claims at another endpoint; the app already holds `User.ReadWrite.All` + `Group.ReadWrite.All` (it could add
  itself to `platform_admin`), so the privilege does not widen, and the deploy step only ever writes this
  environment's own claims URL (pattern-checked) and refuses to touch another environment's extension. New Terraform
  outputs `entra_graph_tenant_id` / `entra_graph_client_id` (not secrets).
- **`setup_entra.sh` `CLAIMS_ENDPOINT`**: its example omitted `/token-claims` although Entra calls the URL verbatim;
  the script now appends it when missing.
- **Per environment (ADR-014):** dev needs one portal change (the claims resource app's Application ID URI →
  `api://<dev front door host>/<app id>`), then no manual step on any deploy or rebuild. Staging, demo and prod have no
  Entra yet; each needs its one-time `setup_entra.sh` run when enabled, which includes that identifier URI. Prod gets
  its own CIAM tenant; staging/demo may share one only with distinct `EXT_NAME`s.

