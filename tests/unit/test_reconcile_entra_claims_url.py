"""scripts/reconcile_entra_claims_url.py: the deploy points Entra's sign-in claims extension at the new claims app.

Found live 2026-12-06: a rebuilt dev stack got a new Container Apps domain, Entra kept calling the deleted one, and
every sign-in failed with AADSTS1100001 until setup_entra.sh was re-run by hand.
"""

import importlib.util
import io
import json
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "reconcile_entra_claims_url.py"
_spec = importlib.util.spec_from_file_location("reconcile_entra_claims_url", _SCRIPT)
assert _spec is not None and _spec.loader is not None
rec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rec)

OLD_HOST = "shipx-dev-entra-claims.niceflower-e336bb33.northeurope.azurecontainerapps.io"
NEW_HOST = "shipx-dev-entra-claims.gentlesmoke-b53bc85a.northeurope.azurecontainerapps.io"
OLD = f"https://{OLD_HOST}/token-claims"
NEW = f"https://{NEW_HOST}/token-claims"
DEMO = "https://shipx-demo-entra-claims.bluesky-11112222.northeurope.azurecontainerapps.io/token-claims"
APP_ID = "bc01467b-2122-41be-ae25-c678d9248c16"
UNRELATED_URI = "api://shipx-claims-extra"
ENV = {
    "ENTRA_GRAPH_TENANT_ID": "062cb98d-8990-4947-81c4-223cb1e9b8f3",
    "ENTRA_GRAPH_CLIENT_ID": "37c40cbe-5995-4b37-9d2a-0d6a02624426",
    "ENTRA_GRAPH_CLIENT_SECRET": "s",
    "CLAIMS_ENDPOINT": NEW,
    "TARGET_ENV": "dev",
}


def _bad_request(url: str, code: str, message: str) -> urllib.error.HTTPError:
    payload = io.BytesIO(json.dumps({"error": {"code": code, "message": message}}).encode())
    return urllib.error.HTTPError(url, 400, "Bad Request", {}, payload)  # type: ignore[arg-type]


class FakeGraph:
    """Token endpoint, the custom authentication extensions and the extension's resource app, with CIAM's rules:
    the extension's resource id must be ``api://<target host>/<app id>`` and one of that app's identifier URIs."""

    def __init__(self, extensions: list[dict[str, Any]], patch_status: int | None = None, apply_patch: bool = True):
        self.extensions = extensions
        self.patch_status = patch_status
        self.apply_patch = apply_patch
        self.identifier_uris = [f"api://{OLD_HOST}/{APP_ID}", UNRELATED_URI]
        self.calls: list[tuple[str, str]] = []
        self.sent: list[dict[str, Any]] = []

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> dict[str, Any]:
        self.calls.append((method, url))
        if "oauth2/v2.0/token" in url:
            return {"access_token": "t"}
        assert headers["Authorization"] == "Bearer t"
        if f"applications(appId='{APP_ID}')" in url:
            if method == "PATCH":
                if self.patch_status:
                    raise urllib.error.HTTPError(url, self.patch_status, "Forbidden", {}, None)  # type: ignore[arg-type]
                self.identifier_uris = json.loads(body or b"{}")["identifierUris"]
                return {}
            return {"identifierUris": self.identifier_uris}
        if method == "GET" and url.endswith("/customAuthenticationExtensions"):
            return {"value": [*self.extensions, _other()]}
        ext = next(e for e in self.extensions if url.endswith(e["id"]))
        if method == "PATCH":
            sent = json.loads(body or b"{}")
            self.sent.append(sent)
            target = sent["endpointConfiguration"]["targetUrl"]
            resource = sent["authenticationConfiguration"]["resourceId"]
            if resource != f"api://{urllib.parse.urlsplit(target).hostname}/{APP_ID}":
                raise _bad_request(
                    url,
                    "AADB2C",
                    "DomainNameDoesNotMatch:The fully qualified domain name in resourceId should match that of the targetUrl",
                )
            if resource not in self.identifier_uris:
                raise _bad_request(url, "AADB2C", "resourceId is not an identifier URI of the resource app")
            if self.apply_patch:
                ext["endpointConfiguration"] = sent["endpointConfiguration"]
                ext["authenticationConfiguration"] = sent["authenticationConfiguration"]
            return {}
        return ext

    @property
    def patched(self) -> bool:
        return any(method == "PATCH" for method, _ in self.calls)


def _ext(url: str) -> dict[str, Any]:
    host = urllib.parse.urlsplit(url).hostname
    return {
        "@odata.type": "#microsoft.graph.onTokenIssuanceStartCustomExtension",
        "id": "ext-1",
        "displayName": "shipx-token-claims",
        "description": "ShipX DB-backed tenant_id/role claims provider.",
        "endpointConfiguration": {"@odata.type": "#microsoft.graph.httpRequestEndpoint", "targetUrl": url},
        "authenticationConfiguration": {
            "@odata.type": "#microsoft.graph.azureAdTokenAuthentication",
            "resourceId": f"api://{host}/{APP_ID}",
        },
        "claimsForTokenConfiguration": [{"claimIdInApiResponse": "tenant_id"}, {"claimIdInApiResponse": "role"}],
    }


def _other() -> dict[str, Any]:
    """An unrelated extension in the same tenant, which must be ignored."""
    return {"id": "ext-9", "displayName": "someone-else", "endpointConfiguration": {"targetUrl": "https://example.com/x"}}


def test_a_rebuilt_dev_stack_is_registered() -> None:
    """Found live: changing the URL alone is refused (DomainNameDoesNotMatch); the resource id and the app's
    identifier URI move with it, and the app id (the audience the claims app checks) stays the same."""
    graph = FakeGraph([_ext(OLD)])
    assert rec.main(ENV, graph) == 0
    ext = graph.extensions[0]
    assert ext["endpointConfiguration"]["targetUrl"] == NEW
    assert ext["authenticationConfiguration"]["resourceId"] == f"api://{NEW_HOST}/{APP_ID}"
    assert graph.identifier_uris == [UNRELATED_URI, f"api://{NEW_HOST}/{APP_ID}"]


def test_the_update_sends_the_whole_definition() -> None:
    graph = FakeGraph([_ext(OLD)])
    rec.main(ENV, graph)
    (sent,) = graph.sent
    assert sent == {k: v for k, v in _ext(NEW).items() if k != "id"}


def test_graphs_error_message_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    class Rejecting(FakeGraph):
        def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> dict[str, Any]:
            if method == "PATCH" and "customAuthenticationExtensions" in url:
                raise _bad_request(url, "BadRequest", "Invalid property")
            return super().__call__(method, url, headers, body)

    assert rec.main(ENV, Rejecting([_ext(OLD)])) == 1
    out = capsys.readouterr().out
    assert "400 (BadRequest: Invalid property)" in out and "customAuthenticationExtensions/ext-1" in out


def test_a_resource_id_of_another_shape_is_not_guessed(capsys: pytest.CaptureFixture[str]) -> None:
    ext = _ext(OLD)
    ext["authenticationConfiguration"]["resourceId"] = APP_ID
    graph = FakeGraph([ext])
    assert rec.main(ENV, graph) == 1
    assert not graph.patched
    assert "api://<host>/<app id>" in capsys.readouterr().out


def test_already_current_changes_nothing() -> None:
    graph = FakeGraph([_ext(NEW)])
    assert rec.main(ENV, graph) == 0
    assert not graph.patched


def test_another_environments_extension_is_never_taken_over(capsys: pytest.CaptureFixture[str]) -> None:
    graph = FakeGraph([_ext(DEMO)])
    assert rec.main(ENV, graph) == 1
    assert not graph.patched
    assert "another environment" in capsys.readouterr().out


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://evil.example.com/token-claims",
        "https://shipx-demo-entra-claims.x-1.northeurope.azurecontainerapps.io/token-claims",
        "https://shipx-dev-entra-claims.x-1.northeurope.azurecontainerapps.io/",
        "http://shipx-dev-entra-claims.x-1.northeurope.azurecontainerapps.io/token-claims",
    ],
)
def test_only_this_environments_claims_app_can_be_registered(endpoint: str) -> None:
    graph = FakeGraph([_ext(OLD)])
    assert rec.main({**ENV, "CLAIMS_ENDPOINT": endpoint}, graph) == 1
    assert not graph.patched


def test_an_app_the_deploy_may_not_edit_gets_the_portal_step(capsys: pytest.CaptureFixture[str]) -> None:
    """On CIAM an app cannot own another app, so the deploy cannot move the identifier URI: it says what to set."""
    graph = FakeGraph([_ext(OLD)], patch_status=403)
    assert rec.main(ENV, graph) == 1
    out = capsys.readouterr().out
    assert f"Application ID URI → Edit → api://{NEW_HOST}/{APP_ID}" in out
    assert not graph.sent  # the extension is left alone


FD_HOST = "shipx-dev-fde-a3d7cufpbwgwcgc2.z03.azurefd.net"
FD = f"https://{FD_HOST}/token-claims"


def test_switching_to_the_stable_front_door_address_once_the_portal_step_is_done() -> None:
    """The deploy cannot edit the app; once its identifier URI is set in the portal, the deploy switches the extension."""
    graph = FakeGraph([_ext(OLD)], patch_status=403)
    graph.identifier_uris = [f"api://{FD_HOST}/{APP_ID}"]  # set in the portal
    assert rec.main({**ENV, "CLAIMS_ENDPOINT": FD}, graph) == 0
    ext = graph.extensions[0]
    assert ext["endpointConfiguration"]["targetUrl"] == FD
    assert ext["authenticationConfiguration"]["resourceId"] == f"api://{FD_HOST}/{APP_ID}"


def test_after_the_switch_a_rebuild_changes_nothing() -> None:
    graph = FakeGraph([_ext(FD)])
    assert rec.main({**ENV, "CLAIMS_ENDPOINT": FD}, graph) == 0
    assert not graph.patched


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://shipx-demo-fde-a3d7cufpbwgwcgc2.z03.azurefd.net/token-claims",
        "https://shipx-dev-fde-a3d7cufpbwgwcgc2.z03.azurefd.net.evil.com/token-claims",
        "https://shipx-dev-fde-a3d7cufpbwgwcgc2.z03.azurefd.net/v1/token-claims",
    ],
)
def test_only_this_environments_front_door_address_is_accepted(endpoint: str) -> None:
    graph = FakeGraph([_ext(OLD)])
    assert rec.main({**ENV, "CLAIMS_ENDPOINT": endpoint}, graph) == 1
    assert not graph.patched


def test_a_change_entra_did_not_keep_fails() -> None:
    assert rec.main(ENV, FakeGraph([_ext(OLD)], apply_patch=False)) == 1


def test_no_extension_yet_says_run_setup(capsys: pytest.CaptureFixture[str]) -> None:
    assert rec.main(ENV, FakeGraph([])) == 1
    assert "setup_entra.sh" in capsys.readouterr().out


def test_an_environment_without_entra_is_skipped() -> None:
    graph = FakeGraph([_ext(OLD)])
    assert rec.main({**ENV, "ENTRA_GRAPH_CLIENT_SECRET": ""}, graph) == 0
    assert graph.calls == []
