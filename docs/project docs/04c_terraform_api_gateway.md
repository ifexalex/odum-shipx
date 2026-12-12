# Task 04c — Terraform: API Gateway (HTTP API) + Cognito Authorizer

## Objective

Create the Terraform module for Amazon API Gateway HTTP API with JWT authorizer (Cognito) and all route definitions.

## Depends On

- Task 01, Task 04b (Cognito outputs: user_pool_id, client_id)

## Architecture Context

- **HTTP API** (not REST API) — 70% cheaper, sufficient for this use case
- Base URL: `https://api.logistics.example.com/v1`
- JWT Authorizer validates Cognito tokens and extracts claims
- Rate limiting: a stage-wide throttle (50 req/s, burst 100) plus per-route throttles on the public routes. ~~per-API-key throttling~~: an HTTP API has no usage plans or API keys. Per-client and per-tenant limits are in the Lambdas (`shared/rate_limit.py`, ADR-007).
- CORS enabled for web client origins

## Deliverables

### File: `infrastructure/aws/modules/api-gateway/main.tf`

**Resources:**
- `aws_apigatewayv2_api` — "logistics-api-{env}", protocol_type = "HTTP"
  - cors_configuration: allow_origins (configurable), allow_methods, allow_headers, max_age
- `aws_apigatewayv2_authorizer` — JWT authorizer pointing to Cognito
  - authorizer_type = "JWT"
  - identity_sources = ["$request.header.Authorization"]
  - jwt_configuration: audience = [cognito_client_id], issuer = cognito_issuer_url
- `aws_apigatewayv2_stage` — "$default" with auto_deploy = true
  - default_route_settings: throttling_burst_limit = 100, throttling_rate_limit = 50
  - Route added 2026-11-16: `GET /v1/billing/disputes/{id}` -> billing (measurement-only dispute detail, audit UX-01).
  - Route added 2026-11-16: `GET /v1/search` -> search (global search, audit UX-05).
  - Route added 2026-11-16: `POST /v1/release-notes/{id}/pickup-code` -> payment_release (send a new pickup code, audit UX-09).
  - Route added 2026-12-10: `POST /v1/release-notes/{id}/storage-override` -> payment_release (let goods go with storage unpaid, journey audit JD-4).
  - Routes added 2026-11-16: `GET /v1/billing/export` and `GET /v1/containers/export` -> excel (whole-list exports). A literal segment wins over the `{id}` routes on the same path.
  - Route added 2026-11-20: `GET /v1/billing/report/export` -> excel (the reports page's billing by container).
  - `route_settings` per public route (`public_route_throttles`, 2026-11-15): auth refresh 30/s (burst 60), the other auth routes 10/s, `/auth/login` 5/s, register 3/s, onboarding-requests 2/s. These are per ROUTE, not per client; they stop a flood of one public route from using the stage-wide budget. The stage `depends_on` the public routes, because API Gateway rejects a route key that does not exist yet.
  - access_log_settings → CloudWatch log group
- Route integrations (one per Lambda, using `aws_apigatewayv2_integration` + `aws_apigatewayv2_route`):

**Platform Admin Routes (all require JWT auth):**
```
POST   /v1/platform/tenants                → tenant_management Lambda
GET    /v1/platform/tenants                → tenant_management Lambda
GET    /v1/platform/tenants/{id}           → tenant_management Lambda
PATCH  /v1/platform/tenants/{id}           → tenant_management Lambda
DELETE /v1/platform/tenants/{id}           → tenant_management Lambda
PATCH  /v1/platform/tenants/{id}/suspend   → tenant_management Lambda
PATCH  /v1/platform/tenants/{id}/activate  → tenant_management Lambda
GET    /v1/platform/tenants/{id}/usage     → metering Lambda
GET    /v1/platform/dashboard              → tenant_management Lambda
GET    /v1/platform/audit-log              → tenant_management Lambda
```

**Tenant Admin Routes:**
```
GET    /v1/tenant/config                   → tenant_management Lambda
PUT    /v1/tenant/config                   → tenant_management Lambda
POST   /v1/tenant/users                    → tenant_management Lambda
GET    /v1/tenant/users                    → tenant_management Lambda
GET    /v1/tenant/users/{id}               → tenant_management Lambda
PATCH  /v1/tenant/users/{id}               → tenant_management Lambda
DELETE /v1/tenant/users/{id}               → tenant_management Lambda
GET    /v1/tenant/dollar-rate              → tenant_management Lambda
PUT    /v1/tenant/dollar-rate              → tenant_management Lambda
POST   /v1/tenant/charge-types             → tenant_management Lambda
GET    /v1/tenant/charge-types             → tenant_management Lambda
PUT    /v1/tenant/charge-types/{id}        → tenant_management Lambda
DELETE /v1/tenant/charge-types/{id}        → tenant_management Lambda
```

**Operational Routes:**
```
POST   /v1/packing-lists                   → packing_list Lambda
GET    /v1/packing-lists                   → packing_list Lambda
GET    /v1/packing-lists/{id}              → packing_list Lambda
PUT    /v1/packing-lists/{id}              → packing_list Lambda
PATCH  /v1/packing-lists/{id}/approve      → packing_list Lambda
PATCH  /v1/packing-lists/{id}/reject       → packing_list Lambda
GET    /v1/containers/{id}/packing-lists   → packing_list Lambda  (sub-resource alias)

POST   /v1/manifests                       → manifest Lambda
GET    /v1/manifests                       → manifest Lambda
GET    /v1/manifests/{id}                  → manifest Lambda
PATCH  /v1/manifests/{id}/verify           → manifest Lambda

GET    /v1/shipments                       → tracking Lambda
GET    /v1/shipments/{tracking-code}       → tracking Lambda
PATCH  /v1/shipments/{id}/status           → tracking Lambda

GET    /v1/billing/{customer-id}           → billing Lambda
GET    /v1/billing/{billing-id}/detail     → billing Lambda
POST   /v1/billing/{id}/dispute            → billing Lambda

POST   /v1/claims                          → claims Lambda
GET    /v1/claims                          → claims Lambda
GET    /v1/claims/policy                   → claims Lambda
GET    /v1/claims/{id}                     → claims Lambda
PATCH  /v1/claims/{id}/inspect             → claims Lambda
PATCH  /v1/claims/{id}/resolve             → claims Lambda

POST   /v1/payments/{billing-id}/confirm   → payment_release Lambda
POST   /v1/release-notes                   → payment_release Lambda
GET    /v1/release-notes/{id}              → payment_release Lambda
PATCH  /v1/release-notes/{id}/release      → payment_release Lambda

POST   /v1/refunds                         → refunds Lambda
GET    /v1/refunds                         → refunds Lambda
GET    /v1/refunds/{id}                    → refunds Lambda
PATCH  /v1/refunds/{id}/review             → refunds Lambda
PATCH  /v1/refunds/{id}/approve            → refunds Lambda
PATCH  /v1/refunds/{id}/process            → refunds Lambda
PATCH  /v1/refunds/{id}/reject             → refunds Lambda
PATCH  /v1/refunds/{id}/customer-choice    → refunds Lambda   (journey audit Phase 1c, 2026-12-08)
PATCH  /v1/refunds/{id}/bank-details       → refunds Lambda   (staff-audited pre-payout update, 2026-12-09)

POST   /v1/uploads/presigned-url           → claims Lambda

POST   /v1/customers                       → tenant_management Lambda
GET    /v1/customers                       → tenant_management Lambda
GET    /v1/customers/{id}                  → tenant_management Lambda
PATCH  /v1/customers/{id}                  → tenant_management Lambda

POST   /v1/containers                      → tracking Lambda
GET    /v1/containers                      → tracking Lambda
GET    /v1/containers/{id}                 → tracking Lambda
```

**Note:** Each route's integration points to a Lambda ARN (provided as variable). The actual Lambda resources are created in Task 04e.

Use `for_each` or dynamic blocks to reduce repetition.

**Outputs:** api_endpoint, api_id, execution_arn (for Lambda permissions)

### File: `infrastructure/aws/modules/api-gateway/variables.tf`

```hcl
variable "project_name" { type = string }
variable "environment" { type = string }
variable "cognito_user_pool_id" { type = string }
variable "cognito_client_id" { type = string }
variable "cognito_issuer_url" { type = string }
variable "lambda_arns" { type = map(string) }  # service_name → Lambda ARN
variable "cors_allow_origins" { type = list(string) }
```

## Per-Tenant Rate Limiting

> **Correction (2026-11-15):** the section below was never implemented and cannot be: an HTTP API (protocol 2.0) has no
> usage plans and no API keys, so the Terraform never created any. The per-tenant limit is application-level,
> `shared/rate_limit.py` (600 requests/min per tenant by default, enforced in `get_tenant_context`; see ADR-007 and
> `00_CROSS_CUTTING_STANDARDS.md` §8.7). The tier table below is the *intended* quota shape, not what runs.

~~API Gateway usage plans enforce per-tenant throttling via API keys.~~ Each tenant receives an API key mapped to a usage plan:

| Tier | Burst limit (RPS) | Steady-state limit (RPS) | Monthly quota |
|---|---|---|---|
| starter | 10 | 5 | 100,000 |
| business | 50 | 25 | 500,000 |
| enterprise | 200 | 100 | unlimited |

When a tenant exceeds their quota, API Gateway returns `429 Too Many Requests` before the Lambda is invoked. The app-level `UsageLimitExceededError` (429) supplements this for soft limits enforced in code (container limit, user count).

Terraform resources:
- `aws_api_gateway_usage_plan` per tier
- `aws_api_gateway_api_key` per tenant (provisioned at tenant creation)
- `aws_api_gateway_usage_plan_key` to link key → plan

## Public Routes — Customer Account-Creation Invites (2026-09-01)

Added to `local.public_routes` (`main.tf`) alongside `POST /v1/register`: `POST /v1/register/{slug}`
(the primary tenant-scoped self-signup path — `POST /v1/register` is kept for backward compatibility,
slug resolved from the body), `GET /v1/invites/{token}` (claim-page preview), `POST
/v1/invites/{token}/accept` (claim). All `authorization_type = "NONE"` like the rest of `public_routes`
— see `07_api_tenant_management.md` §"Customer Account-Creation Invites". Same ground-truth-gap class as
the original `POST /v1/register` omission (2026-07-11): a handler route with no API Gateway route 404s
in every real deployment while working in unit tests, since those mock the handler directly.

## Route-table catch-up (2026-09-23)

An audit comparing what the application serves against `local.all_routes` found **~80 served routes that
API Gateway never declared**. `scripts/local_server.py` routes by path prefix, so all of them worked in
local dev and would have returned 404 in AWS — the third occurrence of this ground-truth-gap class
(`POST /v1/register` 2026-07-11, invites 2026-09-01). Now declared, grouped in `main.tf`:

| Area | Routes added |
|---|---|
| Billing | `GET/POST /v1/billing`, `PATCH /v1/billing/{id}/cancel`, `…/apply-carryover`, `POST …/{billing-id}/storage-fees/waive` |
| Claims | `POST /v1/claims/missing-items`, `POST /v1/claims/seized-items` |
| Claims (policy) | `GET /v1/claims/policy` (journey audit CU-13, 2026-12-09) |
| Packing lists | `POST /v1/packing-lists/bulk-submit|bulk-approve|bulk-reject` |
| Excel service | `POST /v1/manifests/import`; PDFs `GET /v1/packing-lists/{id}/pdf`, `/v1/release-notes/{id}/pdf`, `/v1/payments/{id}/receipt/pdf` |
| Payments / warehouses | `POST /v1/payments/{billing-id}/verify`, `GET/POST /v1/warehouses`, `PATCH /v1/warehouses/{id}`, `PATCH /v1/warehouses/{id}/set-default`, `PATCH /v1/warehouses/{id}/deactivate`, `DELETE /v1/warehouses/{id}` |
| Containers | `DELETE /v1/containers/{id}`, `…/cancel`, `…/events`, `…/documents` (+ `presigned-url`, `{doc-id}/download`) |
| Tenant admin | `GET/PUT /v1/tenant/cbm-rate`, `GET /v1/tenant/rate-history`, `PATCH /v1/tenant/me`, `GET /v1/tenants/me/quota`, Paystack config (`PUT`/`DELETE`/`POST …/test`), webhook `rotate-secret`/`test`, notification-templates, `POST /v1/tenant/users/{id}/resend-invite|reset-password`, `POST /v1/customers/{id}/invite` |
| Customers (self-service) | `POST /v1/customers/{id}/contact-change`, `POST /v1/customers/{id}/contact-change/confirm` (journey audit CU-22, 2026-12-09) |
| Platform admin | `GET/PUT /v1/platform/plans`, `GET /v1/platform/settings/gateways`, `PUT`/`POST …/test` on `/v1/platform/settings/{gateway}`, `GET /v1/platform/tenants/{id}/config|users`, `POST …/impersonate` (~~`…/quota-override`~~ removed in Phase 4c; see the overrides routes below), `DELETE /v1/platform/impersonation/{id}` |
| Notifications | all 29 `/v1/notifications/*` routes (delivery log, staff + customer bells, banners, announcements) → new `notification_api` service key |

**New service keys.** `notification_api` (`notification.handler.http_handler`) and `notification_webhook`
(`notification.handler.webhook_handler`, now serving the public `GET/POST /v1/webhooks/whatsapp`) are
VPC-attached API Lambdas — see `04e_terraform_lambda_monitoring.md`. Previously *no* Lambda served the
notification HTTP surface, and the WhatsApp webhook was routed to an SQS consumer.

**Silent-drop gotcha.** `active_routes` filters out any route whose service key isn't in `var.lambda_arns`
with no error. `GET /v1/platform/tenants/{id}/usage` mapped to `metering`, which the lambda module never
exposed (and had no invoke permission for), so that route had been silently inert. `metering` is now in
`api_lambda_arns` with an `aws_lambda_permission`.

**Guard.** `tests/unit/test_infrastructure_contracts.py` fails if a frontend API call has no route, a route
targets a service key with no deployed Lambda, or a route key is duplicated.

## Acceptance Criteria

- [x] Route table stays in sync with the application (enforced by `tests/unit/test_infrastructure_contracts.py`)
- [x] HTTP API (not REST API) created
- [x] JWT authorizer configured with Cognito User Pool
- [x] All routes defined matching the API specification
- [x] CORS configured for web client
- [x] Access logging enabled
- [x] Stage with auto-deploy and throttling
- [x] ~~Per-tenant usage plans with tier-based rate limits configured~~ never existed (HTTP API has none); replaced by `shared/rate_limit.py` per-tenant limit (2026-11-15)
- [x] Per-route throttles on the public routes (`public_route_throttles`)
- [ ] `terraform plan` succeeds — `terraform validate` passes (2026-09-23); a real plan/apply against AWS is still outstanding

- Routes added 2026-11-17 (audit BE-10): `GET` and `POST /v1/platform/tenants/{id}/offboarding-export`, `POST /v1/platform/tenants/{id}/offboarding-export/link` → tenant_management.
- Routes added 2026-11-28 (platform audit Phase 1): `GET /v1/platform/me`, `POST /v1/platform/auth/step-up`, `GET`/`POST /v1/platform/admins`, `PATCH /v1/platform/admins/{id}`, `GET /v1/platform/approvals`, `GET /v1/platform/approvals/{id}`, `POST /v1/platform/approvals/{id}/{decision}` (approve, reject, cancel) → tenant_management. CORS `allow_headers` gains `X-Step-Up-Token`.
- Second JWT authorizer, `aws_apigatewayv2_authorizer.platform` (2026-11-28, platform audit Phase 1b): audience = the platform pool's client, issuer = the platform pool. Every route whose path starts `/v1/platform` uses it; all others keep `cognito`. New module variables `platform_cognito_client_id`, `platform_cognito_issuer_url`.
- Routes added 2026-11-28 (platform audit Phase 2a): `GET /v1/platform/overview`, `GET /v1/platform/metrics`, `GET /v1/platform/tenants/export` → tenant_management (platform authorizer).
- Routes added 2026-11-29 (platform audit Phase 2b): `GET /v1/platform/tenants/{id}/summary`, `GET …/suspensions`, `DELETE …/suspension`, `GET …/impersonation-sessions`, `GET`/`POST …/notes`, `PATCH`/`DELETE …/notes/{note-id}`, `GET`/`POST …/contacts`, `PATCH`/`DELETE …/contacts/{contact-id}` → tenant_management (platform authorizer).
- Routes added 2026-11-29 (platform audit Phase 2c): `POST /v1/platform/tenants/{id}/users/{user-id}/resend-invite`, `…/reset-password`, `…/sign-out` and `POST /v1/platform/tenants/{id}/transfer-admin` → `tenant_management`. Listed one by one rather than as `{action}` so the gateway passes only these.
- Routes added 2026-11-29 (platform audit Phase 3a): `GET /v1/platform/ops/status`, `GET …/ops/providers`, `GET …/ops/jobs`, `GET …/ops/jobs/{job}/runs`, `POST …/ops/jobs/{job}/run`, `GET …/ops/notifications` → `tenant_management`. The existing `POST /v1/platform/settings/{gateway}/test` now takes `{destination}` and sends a real message.
- Routes added 2026-11-29 (platform audit Phase 3b): `GET|POST /v1/platform/maintenance-windows`, `POST …/maintenance-windows/{id}/cancel|end`, `GET|POST /v1/platform/announcements`, `POST …/announcements/{id}/withdraw`, `GET /v1/tenant/platform-notices`, `POST …/platform-notices/{id}/read` → `tenant_management`; and the **public** `GET /v1/status/maintenance` (`public_routes`, throttled 20/s, burst 40; also rate-limited per address in the Lambda).
- Routes added 2026-11-29 (platform audit Phase 3c): `GET /v1/platform/impersonation` and `GET /v1/platform/lookup` → `tenant_management`. (Impersonation tokens still cannot pass the native JWT authorizer on AWS: runbook open decision #3.)
- Routes added 2026-12-01 (platform audit Phase 4a): `GET /v1/platform/plan-versions`, `POST …/plan-versions/{tier}`, `POST /v1/platform/plans/{tier}/move-subscribers`, `GET /v1/platform/revenue`, `GET /v1/platform/tenants/{id}/subscription`, `POST …/tenants/{id}/invoices`, `POST …/invoices/{invoice-id}/paid|void` → `tenant_management`.
- Routes added 2026-12-01 (platform audit Phase 4b): `POST /v1/platform/tenants/{id}/subscription/convert`, `POST …/subscription/extend-trial`, `POST …/tenants/{id}/dunning/propose-suspension` → `tenant_management`.
- Routes added 2026-12-01 (platform audit Phase 4c): `GET /v1/platform/overrides`; `GET|POST /v1/platform/tenants/{id}/overrides`, `POST …/overrides/{override-id}/remove`; `GET /v1/platform/tenants/{id}/features`, `PUT|DELETE …/features/{key}`; `GET|POST /v1/platform/feature-flags`, `GET|PATCH|DELETE …/feature-flags/{key}`; `GET /v1/tenants/me/features` → `tenant_management`. Removed: `POST /v1/platform/tenants/{id}/quota-override`.
- Routes added 2026-12-01 (platform audit Phase 5a): `GET /v1/platform/audit-log/export`, `GET /v1/platform/security-events`, `GET /v1/platform/security-events/summary` → `tenant_management`.
- Routes added 2026-12-01 (platform audit Phase 5b): `GET /v1/platform/data-requests`, `GET /v1/platform/onboarding-requests/pipeline`, `GET|POST /v1/platform/onboarding-requests/{id}/notes` → `tenant_management`.
- Routes added 2026-12-01 (platform audit Phase 5c): `GET /v1/platform/notification-templates`, `PUT|DELETE /v1/platform/notification-templates/{event}/{channel}`, `DELETE /v1/tenant/notification-templates/{event}/{channel}` → `tenant_management`.
- Route added 2026-12-07 (impersonation audit Phase 2, IM-09): `GET /v1/platform/impersonation/{id}/access` → `tenant_management`. Recording the pages a session opens happens in the shared dispatch, which Lambda does not use, and support tokens still cannot pass the native JWT authorizer on AWS (IM-12, Phase 3). Since 2026-12-08 (Phase 3, IMD-6) support sessions are Azure-only: AWS answers 422 `SUPPORT_SESSIONS_UNAVAILABLE` and the console hides them, so `X-Support-Session` is deliberately not added to the CORS `allow_headers`.

**Tenant logo routes (FD-29, 2026-11-21):** `POST /v1/tenant/config/logo/upload-url`, `PUT /v1/tenant/config/logo` and `DELETE /v1/tenant/config/logo` → `tenant_management` (added to `infrastructure/aws/modules/api-gateway/main.tf`). JWT-authorised like the other tenant-admin routes; the handler asserts `tenant_admin`.

**Document routes (FD-39, 2026-11-21):** `GET /v1/billing/{id}/pdf` and `GET /v1/manifests/{id}/pdf` → `excel`. `shared/http_routing._EXCEL_PDF_PREFIXES` gains `/v1/billing/` and `/v1/manifests/` so the local server and the container app route them the same way.

**Manifest customer detail route (2026-12-10):** `GET /v1/manifests/{id}/customers/{customer-id}` → `manifest` (added to `infrastructure/aws/modules/api-gateway/main.tf`; already routed by prefix `/v1/manifests` in `shared/http_routing.py`). `GET /v1/manifests/{id}/pdf` now also supports query params `variant=summary|offload` and optional `customer_id={uuid}` without adding a new API Gateway route.

### Finance Phase 2 Routes — Reconciliation, Unapplied DVA, Reversals & Exports (2026-12-12)

Added 11 routes in `infrastructure/aws/modules/api-gateway/main.tf` (mirrored in `shared/http_routing.py`):
- `GET /v1/payments/claims` → `payment_release`
- `GET /v1/payments/unapplied-receipts` → `payment_release`
- `POST /v1/payments/unapplied-receipts/{id}/allocate` → `payment_release`
- `POST /v1/payments/unapplied-receipts/{id}/refund` → `payment_release`
- `PATCH /v1/payments/unapplied-receipts/{id}/dismiss` → `payment_release`
- `POST /v1/payments/{id}/reversal-requests` → `payment_release`
- `GET /v1/payments/reversal-requests` → `payment_release`
- `PATCH /v1/payments/reversal-requests/{id}/approve` → `payment_release`
- `PATCH /v1/payments/reversal-requests/{id}/reject` → `payment_release`
- `GET /v1/billing/payments/export` → `excel`
- `GET /v1/refunds/payout-batch/export` → `excel`

### Finance Phase 4 Routes — Container Costing & Container P&L (2026-12-12)

Added 10 routes in `infrastructure/aws/modules/api-gateway/main.tf` (mirrored in `shared/http_routing.py`):
- `GET /v1/containers/{id}/costs` → `billing`
- `POST /v1/containers/{id}/costs` → `billing`
- `POST /v1/containers/{id}/costs/receipt-upload-url` → `billing`
- `PATCH /v1/containers/{id}/costs/{cost-id}` → `billing`
- `DELETE /v1/containers/{id}/costs/{cost-id}` → `billing`
- `POST /v1/containers/{id}/costs/{cost-id}/approve` → `billing`
- `POST /v1/containers/{id}/costs/{cost-id}/pay` → `billing`
- `GET /v1/containers/{id}/pnl` → `billing`
- `GET /v1/finance/pnl` → `billing`
- `GET /v1/finance/pnl/export` → `excel`

### Finance Phase 5 Routes — Period Close, Credit/Debit Notes, Tax Summary & ERP Export (2026-12-12)

Added 8 routes in `infrastructure/aws/modules/api-gateway/main.tf` (mirrored in `shared/http_routing.py`):
- `GET /v1/finance/periods` → `billing`
- `POST /v1/finance/periods/{period}/close` → `billing`
- `POST /v1/finance/periods/{period}/reopen` → `billing`
- `GET /v1/finance/notes` → `billing`
- `POST /v1/finance/notes` → `billing`
- `GET /v1/finance/notes/{id}/pdf` → `excel`
- `GET /v1/finance/tax-summary` → `billing`
- `GET /v1/finance/erp-export` → `excel`
