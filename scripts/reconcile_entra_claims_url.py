#!/usr/bin/env python3
"""Point Entra's token-claims custom authentication extension at this deployment's claims provider.

Entra calls the claims provider (``services/entra_token_claims``) on every sign-in to add ShipX's ``tenant_id`` and
``role`` claims. Its address is registered on the custom authentication extension, and a rebuilt Container Apps
environment gets a new random default domain (e.g. ``niceflower-e336bb33`` → ``gentlesmoke-b53bc85a``). Before this
step, the extension kept the old address after every ephemeral ``dev`` rebuild and every sign-in failed with
``AADSTS1100001`` (underlying 1003027) until someone re-ran ``scripts/setup_entra.sh`` by hand.

The deploy runs this after the claims app is live. It authenticates as the Graph provisioning app
(``shipx-graph-provisioner``, client credentials in the CIAM tenant), which needs the application permission
``CustomAuthenticationExtension.ReadWrite.All`` (granted by ``scripts/setup_entra.sh``).

Safety:
* The new address must be this environment's claims app (``https://shipx-<env>-entra-claims.<domain>
  .azurecontainerapps.io/token-claims``): a wrong Terraform output cannot point sign-in somewhere else.
* An extension that points at another environment's claims app is never taken over (one CIAM tenant can only serve
  one environment through this extension name).
* Fails the deploy when the address is wrong and cannot be fixed, so a broken sign-in is never shipped silently.

Environment:
    ENTRA_GRAPH_TENANT_ID, ENTRA_GRAPH_CLIENT_ID, ENTRA_GRAPH_CLIENT_SECRET  the provisioning app (CIAM tenant).
    CLAIMS_ENDPOINT  this deployment's claims URL (Terraform output ``entra_claims_endpoint_url``).
    TARGET_ENV       the environment being deployed (dev, staging, demo, prod).
    EXT_NAME         the extension's display name (default ``shipx-token-claims``, as in setup_entra.sh).

Exit codes: 0 already current, updated, or skipped (Entra not configured for this environment); 1 refused or failed.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

GRAPH = "https://graph.microsoft.com/beta"
DEFAULT_EXT_NAME = "shipx-token-claims"
_TIMEOUT_SECONDS = 20

# (method, url, headers, body) -> parsed JSON response ({} for an empty body). Injected by tests.
Requester = Callable[[str, str, dict[str, str], bytes | None], dict[str, Any]]


class ReconcileError(Exception):
    """The extension cannot be safely pointed at this deployment."""


def _http(method: str, url: str, headers: dict[str, str], body: bytes | None) -> dict[str, Any]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def claims_host_pattern(env: str) -> re.Pattern[str]:
    """The claims app's URL for ``env``: its Container Apps hostname under any environment domain."""
    return re.compile(
        rf"^https://shipx-{re.escape(env)}-entra-claims\.[a-z0-9-]+\.[a-z0-9-]+\.azurecontainerapps\.io/token-claims$"
    )


def belongs_to(url: str, env: str) -> bool:
    """Whether ``url`` is ``env``'s claims endpoint (any Container Apps domain)."""
    return bool(claims_host_pattern(env).match(url))


def get_token(tenant_id: str, client_id: str, client_secret: str, http: Requester = _http) -> str:
    """A Microsoft Graph application token for the provisioning app (client credentials)."""
    body = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        }
    ).encode()
    url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
    response = http("POST", url, {"Content-Type": "application/x-www-form-urlencoded"}, body)
    token = response.get("access_token")
    if not token:
        raise ReconcileError("Entra returned no access token for the Graph provisioning app")
    return str(token)


_WRITABLE = (
    "displayName",
    "description",
    "authenticationConfiguration",
    "clientConfiguration",
    "claimsForTokenConfiguration",
    "behaviorOnError",
)


def full_definition(extension: dict[str, Any], endpoint: str) -> dict[str, Any]:
    """The extension's whole writable definition with only the target URL changed.

    The first deploy run got a 400 from Graph and a PATCH carrying the endpoint alone is one likely cause, so this sends
    what ``setup_entra.sh`` sends: the type, the endpoint, and every writable property as Graph returned it.
    """
    body: dict[str, Any] = {
        "@odata.type": extension.get("@odata.type") or "#microsoft.graph.onTokenIssuanceStartCustomExtension",
        "endpointConfiguration": {"@odata.type": "#microsoft.graph.httpRequestEndpoint", "targetUrl": endpoint},
    }
    for key in _WRITABLE:
        if extension.get(key) is not None:
            body[key] = extension[key]
    return body


def _graph_error(exc: urllib.error.HTTPError) -> str:
    """Graph's error code and message from a failed call (no secrets: Graph never echoes the token)."""
    try:
        error = json.loads(exc.read() or b"{}").get("error") or {}
    except (ValueError, OSError):
        return ""
    if isinstance(error, str):  # the token endpoint returns {"error": "...", "error_description": "..."}
        return error
    return ": ".join(str(part) for part in (error.get("code"), error.get("message")) if part)


def reconcile(token: str, ext_name: str, endpoint: str, env: str, http: Requester = _http) -> str:
    """Point the extension at ``endpoint``. Returns ``"current"`` or ``"updated"``.

    Raises:
        ReconcileError: the endpoint is not this environment's, the extension is missing, or it belongs to another
            environment.
    """
    if not belongs_to(endpoint, env):
        raise ReconcileError(f"refusing to register {endpoint!r}: not the {env} claims app")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    # Listed and matched here rather than with a server-side $filter, which may not be supported for an app-only
    # caller: the first deploy run got a 400 from Graph, from this call or the PATCH.
    found = http("GET", f"{GRAPH}/identity/customAuthenticationExtensions", headers, None)
    extensions = [e for e in found.get("value") or [] if e.get("displayName") == ext_name]
    if not extensions:
        raise ReconcileError(f"no custom authentication extension named {ext_name!r}; run scripts/setup_entra.sh once")
    if len(extensions) > 1:
        raise ReconcileError(f"{len(extensions)} extensions named {ext_name!r}; expected exactly one")
    extension = extensions[0]
    current = str((extension.get("endpointConfiguration") or {}).get("targetUrl") or "")
    if current == endpoint:
        return "current"
    if current and not belongs_to(current, env):
        raise ReconcileError(f"extension {ext_name!r} points at another environment ({current!r}); not taking it over")
    url = f"{GRAPH}/identity/customAuthenticationExtensions/{extension['id']}"
    patch = full_definition(extension, endpoint)
    http("PATCH", url, headers, json.dumps(patch).encode())
    after = http("GET", url, headers, None)
    if (after.get("endpointConfiguration") or {}).get("targetUrl") != endpoint:
        raise ReconcileError("Entra accepted the change but still reports the old address")
    return "updated"


def main(environ: dict[str, str] | None = None, http: Requester = _http) -> int:
    """Run from the deploy; prints GitHub Actions annotations."""
    env = os.environ if environ is None else environ
    tenant_id = env.get("ENTRA_GRAPH_TENANT_ID", "").strip()
    client_id = env.get("ENTRA_GRAPH_CLIENT_ID", "").strip()
    secret = env.get("ENTRA_GRAPH_CLIENT_SECRET", "").strip()
    endpoint = env.get("CLAIMS_ENDPOINT", "").strip()
    target_env = env.get("TARGET_ENV", "").strip()
    ext_name = env.get("EXT_NAME", "").strip() or DEFAULT_EXT_NAME
    if not (tenant_id and client_id and secret):
        print(f"::notice::Entra Graph app not configured for {target_env or 'this environment'}; claims address not reconciled")
        return 0
    if not endpoint or not target_env:
        print("::error::CLAIMS_ENDPOINT and TARGET_ENV are required")
        return 1
    try:
        outcome = reconcile(get_token(tenant_id, client_id, secret, http), ext_name, endpoint, target_env, http)
    except ReconcileError as exc:
        print(f"::error::Entra sign-in claims address: {exc}")
        return 1
    except urllib.error.HTTPError as exc:
        hint = (
            " — grant shipx-graph-provisioner CustomAuthenticationExtension.ReadWrite.All (re-run scripts/setup_entra.sh)"
            if exc.code == 403
            else ""
        )
        detail = _graph_error(exc)
        print(f"::error::Entra sign-in claims address: {exc.url} returned {exc.code}{f' ({detail})' if detail else ''}{hint}")
        return 1
    except urllib.error.URLError as exc:
        print(f"::error::Entra sign-in claims address: could not reach Entra ({exc.reason})")
        return 1
    if outcome == "updated":
        print(f"Entra now calls {endpoint} on sign-in.")
    else:
        print(f"Entra already calls {endpoint} on sign-in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
