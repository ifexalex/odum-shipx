"""Impersonation audit Phase 0 (2026-12-07): signing secrets, and a start that leaves nothing behind.

Covers IM-01/IM-16/IM-17 (one secret per purpose, refused on a deployed runtime when missing) and IM-02 (session and
audit in one transaction). The impersonation secret and the support token it signed were retired in Phase 3
(2026-12-08, IMD-4 (b)); their tests went with them, and ``tests/unit/test_impersonation_phase3.py`` covers what
replaced them. The same path against a real database is in ``tests/db/test_support.py``.
"""

from unittest.mock import patch

import pytest

from shared import signing_secrets
from shared.exceptions import ServiceUnavailableError

TENANT_ID = "11111111-1111-1111-1111-111111111111"
SECRET = "s" * 40


@pytest.fixture
def local(monkeypatch):
    """A local process: no Container Apps or Lambda runtime variables, no signing secrets."""
    for name in signing_secrets._DEPLOYED_RUNTIME_ENV:
        monkeypatch.delenv(name, raising=False)
    for secret in signing_secrets.ALL:
        monkeypatch.delenv(secret.env, raising=False)
    return monkeypatch


@pytest.fixture
def deployed(local):
    """A Container App with no signing secrets set."""
    local.setenv("CONTAINER_APP_NAME", "shipx-dev-api")
    return local


class TestSigningSecrets:
    def test_a_local_process_gets_a_development_value_per_purpose(self, local):
        values = {signing_secrets.get(secret) for secret in signing_secrets.ALL}
        assert len(values) == 2
        assert signing_secrets.missing() == []

    @pytest.mark.parametrize("value", ["", "too-short"])
    def test_a_deployed_runtime_refuses_a_missing_or_short_secret_with_503(self, deployed, value, caplog):
        deployed.setenv("STEP_UP_SECRET", value)
        with pytest.raises(signing_secrets.SigningSecretNotConfiguredError) as raised:
            signing_secrets.get(signing_secrets.STEP_UP)
        assert raised.value.status_code == 503
        assert "signing_secret_missing: STEP_UP_SECRET" in caplog.text
        if value:
            assert value not in caplog.text  # the secret itself is never logged

    def test_a_deployed_runtime_uses_the_configured_secret(self, deployed):
        deployed.setenv("AUTH_TX_SECRET", SECRET)
        assert signing_secrets.get(signing_secrets.AUTH_TX) == SECRET

    def test_a_lambda_counts_as_deployed(self, local):
        local.setenv("AWS_LAMBDA_FUNCTION_NAME", "shipx-tenant-management")
        assert signing_secrets.missing() == ["STEP_UP_SECRET", "AUTH_TX_SECRET"]

    def test_the_impersonation_secret_is_retired(self):
        """Phase 3 (IMD-4 (b)): a support session signs nothing, so no runtime needs IMPERSONATION_SECRET."""
        assert "IMPERSONATION_SECRET" not in {secret.env for secret in signing_secrets.ALL}
        assert not hasattr(signing_secrets, "IMPERSONATION")


class TestEachPurposeHasItsOwnKey:
    def test_step_up_no_longer_follows_the_impersonation_secret(self, deployed):
        from services.tenant_management import step_up

        deployed.setenv("STEP_UP_SECRET", SECRET)
        deployed.setenv("IMPERSONATION_SECRET", "a" * 40)
        first = step_up._signing_key()
        deployed.setenv("IMPERSONATION_SECRET", "b" * 40)
        assert step_up._signing_key() == first

    def test_step_up_without_its_secret_is_a_503_not_a_500(self, deployed):
        from services.tenant_management import step_up

        deployed.setenv("IMPERSONATION_SECRET", SECRET)
        with pytest.raises(signing_secrets.SigningSecretNotConfiguredError):
            step_up.mint_step_up_token("sub-1")

    def test_the_sign_in_cookie_never_falls_back_to_the_public_client_id(self, deployed):
        from services.auth import handler as auth_handler

        deployed.setenv("ENTRA_CLIENT_ID", "public-client-id")
        deployed.setenv("IMPERSONATION_SECRET", SECRET)
        with pytest.raises(signing_secrets.SigningSecretNotConfiguredError):
            auth_handler._tx_signing_key()
        deployed.setenv("AUTH_TX_SECRET", SECRET)
        signed = auth_handler._sign_tx({"s": "state"})
        assert auth_handler._verify_tx(signed)["s"] == "state"


class TestStartLeavesNothingBehind:
    def _start(self, **patches: object):
        from services.tenant_management import impersonation

        with (
            patch.object(impersonation, "_get_tenant_status", return_value="active"),
            patch.object(impersonation, "_create_session", **patches.get("create", {"return_value": {"id": "s"}})) as create,
            patch("services.tenant_management.repository.insert_platform_audit", **patches.get("audit", {})) as audit,
        ):
            try:
                result = impersonation.start_impersonation(
                    "platform-1", TENANT_ID, reason="Invoice missing", platform_user_id="pu-1"
                )
                return result, create, audit
            except Exception as exc:
                return exc, create, audit

    def test_the_session_and_its_audit_row_are_written_in_one_transaction(self, deployed):
        from shared import db

        scopes: list[object] = []
        result, _create, audit = self._start(
            create={"side_effect": lambda data: scopes.append(db._active_transaction.get()) or {"id": data["id"]}},
            audit={"side_effect": lambda **kwargs: scopes.append(db._active_transaction.get())},
        )
        assert result["session_id"] and "token" not in result
        assert len(scopes) == 2 and scopes[0] is not None and scopes[0] is scopes[1]
        assert audit.call_args.kwargs["details"]["session_id"] == result["session_id"]

    def test_a_failed_audit_write_fails_the_start(self, deployed):
        result, create, _audit = self._start(audit={"side_effect": RuntimeError("audit down")})
        assert isinstance(result, RuntimeError)
        create.assert_called_once()


class TestContainerApp:
    @pytest.fixture
    def client(self):
        from services.http_app import app as http_app

        http_app.app.config["TESTING"] = True
        return http_app.app.test_client()

    def test_health_reports_whether_the_signing_secrets_are_set(self, deployed, client):
        assert client.get("/health").get_json()["signing_secrets"] == "missing"
        for secret in signing_secrets.ALL:
            deployed.setenv(secret.env, SECRET)
        resp = client.get("/health")
        assert resp.status_code == 200 and resp.get_json()["signing_secrets"] == "configured"

    def test_a_check_that_cannot_complete_is_a_503_not_a_500(self, client):
        from services.http_app import app as http_app

        with patch.object(http_app, "build_authorizer_claims", side_effect=ServiceUnavailableError("support session")):
            resp = client.get("/v1/packing-lists", headers={"Authorization": "Bearer x"})
        assert resp.status_code == 503
        assert resp.get_json()["error_code"] == "SERVICE_UNAVAILABLE"

    def test_a_support_session_header_without_a_sign_in_is_a_401(self, deployed, client):
        """The header is worth nothing on its own: it only names a session for the admin's own verified sign-in."""
        with patch("shared.auth_verify.verify_oidc_jwt", return_value=None):
            resp = client.get(
                "/v1/packing-lists",
                headers={"Authorization": "Bearer not-a-token", "X-Support-Session": "00000000-0000-0000-0000-000000000000"},
            )
        assert resp.status_code == 401
