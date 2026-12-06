# ADR-014: Entra sign-in claims go through Front Door; Entra is set up once per environment

**Status:** Accepted (2026-12-06, owner's decisions: least privilege for the pipeline; no manual step on deploys).
**Related:** `scripts/reconcile_entra_claims_url.py`, `scripts/setup_entra.sh`,
`infrastructure/azure/modules/frontend/main.tf` (claims origin and route), `infrastructure/azure/outputs.tf`
(`entra_claims_endpoint_url`), `docs/runbook.md` ("Azure deployment — required one-time setup"), ADR-004 (the claims
provider runs as a Container App).

## Context

On every sign-in, Entra External ID (CIAM) calls ShipX's claims provider (`services/entra_token_claims`) through a
custom authentication extension (`shipx-token-claims`) to add `tenant_id` and `role` to the token. The extension holds
two things that depend on the claims provider's hostname:

* its **target URL**;
* its **resource id**, which on CIAM must be `api://<target host>/<resource app id>` and must also be one of that
  resource app's identifier URIs (Graph answers 400 `DomainNameDoesNotMatch` otherwise).

Until now the target was the claims Container App's own hostname. A Container Apps environment gets a **random default
domain** each time it is created (dev: `niceflower-e336bb33` → `gentlesmoke-b53bc85a` on 2026-12-06), so after every
rebuild of the ephemeral `dev` stack Entra called a deleted host and **every sign-in failed** with `AADSTS1100001`
(underlying 1003027).

Keeping Entra current from the pipeline would mean editing the resource app's identifier URI on every rebuild. On CIAM
the pipeline cannot get that right narrowly: an app cannot own another app ("The request is currently not supported"),
so `Application.ReadWrite.OwnedBy` cannot apply, and `Application.ReadWrite.All` (edit any app in the tenant, including
adding credentials to it) was declined as too broad.

## Decision

1. **The claims address is the Front Door hostname.** Front Door routes `/token-claims` (HTTPS only, never cached) to
   the claims Container App, beside the existing `/v1/*` and `/health` API routes. `entra_claims_endpoint_url` is
   `<frontend_url>/token-claims` whenever the frontend exists. The Front Door endpoint's hostname survives a rebuild
   (dev's `shipx-dev-fde-a3d7cufpbwgwcgc2.z03.azurefd.net` was the same before and after the 2026-12-06 rebuild), and
   Terraform re-points the Front Door origin at each new Container Apps hostname by itself.
2. **Entra is set up once per environment, then never touched by deploys.** The resource app's identifier URI
   (`api://<front door host>/<resource app id>`) is set once, when the environment's Entra is set up. The pipeline
   holds only `CustomAuthenticationExtension.ReadWrite.All` and no permission over app registrations.
3. **Every deploy checks it.** `scripts/reconcile_entra_claims_url.py` runs after the apps are rolled. It confirms the
   extension targets this environment's address, performs the one-time switch of the target URL and resource id when
   the identifier URI is already in place, refuses any address that is not this environment's, never takes over
   another environment's extension, and fails the deploy with the exact portal step when something is missing.
4. **One CIAM tenant per production environment.** Each tenant has one `shipx-token-claims` extension, and the deploy
   refuses to take over an extension pointing at another environment. Production gets its own CIAM tenant (its real
   users are isolated from test accounts); staging and demo may share a non-production tenant only with distinct
   extension names (`EXT_NAME`).

## What is manual, and when

| Environment | One-time step | After that |
|---|---|---|
| **dev** (Entra live since 2026-10-14) | Set the resource app's Application ID URI to `api://shipx-dev-fde-a3d7cufpbwgwcgc2.z03.azurefd.net/bc01467b-2122-41be-ae25-c678d9248c16` (portal: App registrations → `bc01467b-…` → Expose an API), then deploy | No manual step on any deploy or rebuild |
| **staging, demo, prod** (Entra not configured yet; tfvars commented out) | The environment's Entra setup (`setup_entra.sh`, run once by a directory admin when the environment is first enabled), which includes this identifier URI | No manual step on any deploy or rebuild |

It comes back only if an environment's **Front Door endpoint itself** is renamed or deleted (a new hostname). Normal
deploys and `terraform destroy`/apply rebuilds keep the endpoint name and so its hostname.

## Consequences

* Sign-in no longer depends on a hostname that changes; a dev rebuild needs nothing in Entra.
* Least privilege: the pipeline cannot edit any app registration.
* Entra's call to the claims provider now passes through Front Door, a small added hop inside Entra's ~2 s extension
  timeout; the claims provider still validates Entra's bearer token (audience, issuer, caller app id) itself.
* A brand-new environment still needs its one-time Entra setup by a directory admin, as before; that step was always
  required (app registrations, platform admin, redirect URI, extension) and now also covers the identifier URI.
* Rejected: granting `Application.ReadWrite.All` so the pipeline rewrites the identifier URI on each rebuild (too broad);
  making the pipeline an owner of the resource app (not supported on CIAM); a custom domain on the claims Container App
  (DNS and certificate per environment for no gain over the Front Door hostname).
