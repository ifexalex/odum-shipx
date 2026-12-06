"""scripts/reconcile_entra_claims_url.py: the deploy points Entra's sign-in claims extension at the new claims app.

Found live 2026-12-06: a rebuilt dev stack got a new Container Apps domain, Entra kept calling the deleted one, and
every sign-in failed with AADSTS1100001 until setup_entra.sh was re-run by hand.
"""

import importlib.util
import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "reconcile_entra_claims_url.py"
_spec = importlib.util.spec_from_file_location("reconcile_entra_claims_url", _SCRIPT)
assert _spec is not None and _spec.loader is not None
rec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rec)

OLD = "https://shipx-dev-entra-claims.niceflower-e336bb33.northeurope.azurecontainerapps.io/token-claims"
NEW = "https://shipx-dev-entra-claims.gentlesmoke-b53bc85a.northeurope.azurecontainerapps.io/token-claims"
DEMO = "https://shipx-demo-entra-claims.bluesky-11112222.northeurope.azurecontainerapps.io/token-claims"
ENV = {
    "ENTRA_GRAPH_TENANT_ID": "062cb98d-8990-4947-81c4-223cb1e9b8f3",
    "ENTRA_GRAPH_CLIENT_ID": "37c40cbe-5995-4b37-9d2a-0d6a02624426",
    "ENTRA_GRAPH_CLIENT_SECRET": "s",
    "CLAIMS_ENDPOINT": NEW,
    "TARGET_ENV": "dev",
}


class FakeGraph:
    """Token endpoint + the custom authentication extensions collection."""

    def __init__(self, extensions: list[dict[str, Any]], patch_status: int | None = None, apply_patch: bool = True):
        self.extensions = extensions
        self.patch_status = patch_status
        self.apply_patch = apply_patch
        self.calls: list[tuple[str, str]] = []
        self.sent: list[dict[str, Any]] = []

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> dict[str, Any]:
        self.calls.append((method, url))
        if "oauth2/v2.0/token" in url:
            return {"access_token": "t"}
        assert headers["Authorization"] == "Bearer t"
        if method == "GET" and url.endswith("/customAuthenticationExtensions"):
            return {"value": [*self.extensions, _other()]}
        ext = next(e for e in self.extensions if url.endswith(e["id"]))
        if method == "PATCH":
            if self.patch_status:
                raise urllib.error.HTTPError(url, self.patch_status, "Forbidden", {}, None)  # type: ignore[arg-type]
            sent = json.loads(body or b"{}")
            self.sent.append(sent)
            if self.apply_patch:
                ext["endpointConfiguration"] = sent["endpointConfiguration"]
            return {}
        return ext

    @property
    def patched(self) -> bool:
        return any(method == "PATCH" for method, _ in self.calls)


def _ext(url: str) -> dict[str, Any]:
    return {
        "@odata.type": "#microsoft.graph.onTokenIssuanceStartCustomExtension",
        "id": "ext-1",
        "displayName": "shipx-token-claims",
        "description": "ShipX DB-backed tenant_id/role claims provider.",
        "endpointConfiguration": {"@odata.type": "#microsoft.graph.httpRequestEndpoint", "targetUrl": url},
        "authenticationConfiguration": {"@odata.type": "#microsoft.graph.azureAdTokenAuthentication", "resourceId": "r1"},
        "claimsForTokenConfiguration": [{"claimIdInApiResponse": "tenant_id"}, {"claimIdInApiResponse": "role"}],
    }


def _other() -> dict[str, Any]:
    """An unrelated extension in the same tenant, which must be ignored."""
    return {"id": "ext-9", "displayName": "someone-else", "endpointConfiguration": {"targetUrl": "https://example.com/x"}}


def test_a_rebuilt_dev_stack_is_registered() -> None:
    graph = FakeGraph([_ext(OLD)])
    assert rec.main(ENV, graph) == 0
    assert graph.extensions[0]["endpointConfiguration"]["targetUrl"] == NEW


def test_the_update_sends_the_whole_definition_with_only_the_address_changed() -> None:
    """The first deploy run got a 400 from Graph; a partial PATCH is one likely cause, so send what setup_entra.sh sends."""
    graph = FakeGraph([_ext(OLD)])
    rec.main(ENV, graph)
    (sent,) = graph.sent
    expected = {k: v for k, v in _ext(NEW).items() if k != "id"}
    assert sent == expected


def test_graphs_error_message_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    class Rejecting(FakeGraph):
        def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> dict[str, Any]:
            if method == "PATCH":
                import io

                payload = io.BytesIO(b'{"error": {"code": "BadRequest", "message": "Invalid property"}}')
                raise urllib.error.HTTPError(url, 400, "Bad Request", {}, payload)  # type: ignore[arg-type]
            return super().__call__(method, url, headers, body)

    assert rec.main(ENV, Rejecting([_ext(OLD)])) == 1
    out = capsys.readouterr().out
    assert "400 (BadRequest: Invalid property)" in out and "customAuthenticationExtensions/ext-1" in out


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


def test_missing_permission_fails_the_deploy_with_the_fix(capsys: pytest.CaptureFixture[str]) -> None:
    assert rec.main(ENV, FakeGraph([_ext(OLD)], patch_status=403)) == 1
    out = capsys.readouterr().out
    assert "403" in out and "CustomAuthenticationExtension.ReadWrite.All" in out


def test_a_change_entra_did_not_keep_fails() -> None:
    assert rec.main(ENV, FakeGraph([_ext(OLD)], apply_patch=False)) == 1


def test_no_extension_yet_says_run_setup(capsys: pytest.CaptureFixture[str]) -> None:
    assert rec.main(ENV, FakeGraph([])) == 1
    assert "setup_entra.sh" in capsys.readouterr().out


def test_an_environment_without_entra_is_skipped() -> None:
    graph = FakeGraph([_ext(OLD)])
    assert rec.main({**ENV, "ENTRA_GRAPH_CLIENT_SECRET": ""}, graph) == 0
    assert graph.calls == []
