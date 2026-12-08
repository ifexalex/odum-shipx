# ADR-016: A support session rides the platform admin's own sign-in

**Status:** Accepted (2026-12-08, owner decisions IMD-4 (b), IMD-5 (b) and IMD-6 (a) in the impersonation audit,
findings IM-11 and IM-12).
**Related:** ADR-004 (amends section C), ADR-014, `shared/auth.py` (`_support_session_context`),
`shared/support_session.py`, `shared/impersonation_sessions.py`, `services/tenant_management/impersonation.py`,
`frontend/src/api/client.ts`, migration 106, `docs/project docs/07_api_tenant_management.md` ("Platform Admin
Impersonation").

## Context

A support session (a platform admin viewing a tenant read-only) was a ShipX-signed HS256 token. That gave the
backend two ways to authenticate a tenant request: the identity provider's token, and a token of its own, signed
with a secret every runtime had to carry (`IMPERSONATION_SECRET`). The support token was a bearer secret: whoever
held it could use it from anywhere for up to 30 minutes, and nothing tied it to the admin who started it. A missing
secret had already broken sessions on every deployed stack (Phase 0), and verification had to be repeated in the
API Gateway authorizer, the container app and the local server.

The token also borrowed a real tenant user: the session took the identity of the tenant's first active Tenant Admin.
A tenant with no active Tenant Admin could not be helped, and anything keyed by user id (notifications, preferences,
"created by") pointed at a real person who did nothing.

Finally, AWS Lambda has no shared dispatch, so the per-request record of what a session opened (Phase 2, IM-09)
could not be kept there.

## Decision

* **No support token (IMD-4 (b)).** Starting a session returns its id. The SPA keeps the admin's own token, which keeps
  refreshing as normal, and sends `X-Support-Session: {session_id}` on every request outside `/v1/platform/`.
* **One place decides.** `shared/auth.get_tenant_context` accepts the header only from a platform-admin caller, after
  the MFA check, on a non-platform route, and only for a live session that same admin started (`platform_user_id`
  match). Anything else with the header is 401 `SUPPORT_SESSION_ENDED`, or for another admin's session 401 plus a
  `permission_refused` security event. The lookup fails closed (503). Old `impersonated_by`/`read_only` claims on any
  token are ignored.
* **A support identity, not a borrowed user (IMD-5 (b)).** The context's user is `SUPPORT_USER_ID`
  (`00000000-0000-4000-8000-00000000c0de`), role Tenant Admin, `read_only`. Sessions store no target user
  (`target_user_id` nullable, migration 106). The Phase 1 and 2 limits (masking, no exports, platform-side audit,
  access record, no metering) apply unchanged.
* **Azure only (IMD-6 (a)).** `support_session.available()` is false on Lambda; start answers 422
  `SUPPORT_SESSIONS_UNAVAILABLE` and the console hides "Impersonate".
* **Open sessions end at deploy.** Migration 106 ends every live session (`session_model_changed`) with an audit row,
  since their tokens are no longer accepted.

## Consequences

* A leaked session id is useless without the admin's own sign-in, MFA included. Disabling the admin, signing them out
  or ending the session stops it on the next request.
* One fewer secret: `IMPERSONATION_SECRET` is gone from code, Terraform, `.env.example` and the smoke test. On Azure the
  container secret stayed one more release because the API container app runs in Multiple revision mode; 7.324
  removed it, with a deploy step that first deactivates revisions taking no traffic.
* Code keyed by `ctx.user_id` sees an id with no `tenant_user` row during a session and must handle it.
* AWS has no support sessions until it gains a shared dispatch that can record access.
* A session cannot outlive its tab: a reload drops the in-memory id, and the tab ends the session as `abandoned`
  (Phase 2).
