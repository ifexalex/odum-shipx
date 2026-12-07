"""Impersonation audit Phase 0 (2026-12-07): signing secrets, a start that leaves nothing behind, loud verification.

Covers IM-01/IM-16/IM-17 (one secret per purpose, refused on a deployed runtime when missing), IM-02 (sign before any
write; session and audit in one transaction) and IM-03 (verification fails closed with 503 instead of a DEBUG line).
The same path against a real database is in ``tests/db/test_support.py``.
"""

import time
from unittest.mock import MagicMock, patch

import jwt
import pytest

from shared import signing_secrets
from shared.exceptions import ServiceUnavailableError

TENANT_ID = "11111111-1111-1111-1111-111111111111"
SECRET = "s" * 40


@pytest.fixture
def local(monkeypatch):
    """A local process: no Container Apps or Lambda runtime variables, no signing secrets."""
    for name in (*signing_secrets._DEPLOYED_RUNTIME_ENV, "IMPERSONATION_SECRET_ARN"):
        monkeypatch.delenv(name, raising=False)
    for secret in signing_secrets.ALL:
        monkeypatch.delenv(secret.env, raising=False)
    return monkeypatch


@pytest.fixture
def deployed(local):
    """A Container App with no signing secrets set."""
    local.setenv("CONTAINER_APP_NAME", "shipx-dev-api")
    return local


def _hs256(claims: dict, secret: str = SECRET) -> str:
    return jwt.encode(claims, secret, algorithm="HS256")


def _support_claims(**overrides: object) -> dict:
    claims = {
        "sub": "admin-1",
        "tenant_id": TENANT_ID,
        "role": "tenant_admin",
        "impersonated_by": "platform-1",
        "session_id": "sess-1",
        "read_only": True,
        "exp": int(time.time()) + 600,
    }
    claims.update(overrides)
    return claims


class TestSigningSecrets:
    def test_a_local_process_gets_a_development_value_per_purpose(self, local):
        values = {signing_secrets.get(secret) for secret in signing_secrets.ALL}
        assert len(values) == 3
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
        assert signing_secrets.missing() == ["IMPERSONATION_SECRET", "STEP_UP_SECRET", "AUTH_TX_SECRET"]

    def test_the_impersonation_secret_can_come_from_the_secrets_provider(self, deployed):
        deployed.setenv("IMPERSONATION_SECRET_ARN", "shipx-impersonation")
        provider = MagicMock()
        provider.get_secret.return_value = '{"secret": "from-the-vault"}'
        with patch("shared.providers.get_secrets_provider", return_value=provider):
            assert signing_secrets.get(signing_secrets.IMPERSONATION) == "from-the-vault"
        provider.get_secret.assert_called_once_with("shipx-impersonation")
        assert signing_secrets.missing() == ["STEP_UP_SECRET", "AUTH_TX_SECRET"]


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
            patch.object(impersonation, "_get_tenant_admin", return_value={"user_id": "admin-1"}),
            patch.object(impersonation, "_create_session", **patches.get("create", {"return_value": {"id": "s"}})) as create,
            patch("services.tenant_management.repository.insert_platform_audit", **patches.get("audit", {})) as audit,
        ):
            try:
                return impersonation.start_impersonation("platform-1", TENANT_ID, reason="Invoice missing"), create, audit
            except Exception as exc:
                return exc, create, audit

    def test_without_a_secret_nothing_is_written_and_the_answer_is_503(self, deployed):
        result, create, audit = self._start()
        assert isinstance(result, signing_secrets.SigningSecretNotConfiguredError)
        create.assert_not_called()
        audit.assert_not_called()

    def test_the_session_and_its_audit_row_are_written_in_one_transaction(self, deployed):
        from shared import db

        deployed.setenv("IMPERSONATION_SECRET", SECRET)
        scopes: list[object] = []
        result, _create, audit = self._start(
            create={"side_effect": lambda data: scopes.append(db._active_transaction.get()) or {"id": data["id"]}},
            audit={"side_effect": lambda **kwargs: scopes.append(db._active_transaction.get())},
        )
        assert result["token"]
        assert len(scopes) == 2 and scopes[0] is not None and scopes[0] is scopes[1]
        assert audit.call_args.kwargs["details"]["session_id"] == result["session_id"]

    def test_a_failed_audit_write_fails_the_start(self, deployed):
        deployed.setenv("IMPERSONATION_SECRET", SECRET)
        result, create, _audit = self._start(audit={"side_effect": RuntimeError("audit down")})
        assert isinstance(result, RuntimeError)
        create.assert_called_once()

    def test_the_token_verifies_with_the_same_secret(self, deployed):
        from services.tenant_management import impersonation

        deployed.setenv("IMPERSONATION_SECRET", SECRET)
        result, _create, _audit = self._start()
        claims = impersonation.verify_impersonation_token(result["token"])
        assert (claims["session_id"], claims["tenant_id"], claims["read_only"]) == (result["session_id"], TENANT_ID, True)


class TestVerificationFailsClosed:
    def test_a_token_that_is_not_hs256_never_reads_the_secret(self, deployed):
        from shared import auth_verify

        with patch("services.tenant_management.impersonation._get_signing_secret") as secret:
            assert auth_verify.verify_impersonation("not-a-jwt") is None
            assert auth_verify.verify_impersonation(jwt.encode({"sub": "x"}, "k" * 64, algorithm="HS512")) is None
        secret.assert_not_called()

    def test_a_forged_or_expired_token_is_a_quiet_none(self, deployed, caplog):
        from shared import auth_verify

        deployed.setenv("IMPERSONATION_SECRET", SECRET)
        assert auth_verify.verify_impersonation(_hs256(_support_claims(), "x" * 40)) is None
        assert auth_verify.verify_impersonation(_hs256(_support_claims(exp=int(time.time()) - 600))) is None
        assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]

    def test_a_missing_secret_is_a_503(self, deployed):
        from shared import auth_verify

        with pytest.raises(ServiceUnavailableError):
            auth_verify.verify_impersonation(_hs256(_support_claims()))

    def test_a_session_lookup_failure_is_a_503(self, deployed, caplog):
        from shared import auth_verify

        deployed.setenv("IMPERSONATION_SECRET", SECRET)
        with (
            patch("services.tenant_management.impersonation.get_active_session", side_effect=OSError("db down")),
            pytest.raises(ServiceUnavailableError),
        ):
            auth_verify.verify_impersonation(_hs256(_support_claims()))
        assert "lookup failed" in caplog.text

    def test_a_live_session_returns_its_claims(self, deployed):
        from shared import auth_verify

        deployed.setenv("IMPERSONATION_SECRET", SECRET)
        row = {
            "target_tenant_id": TENANT_ID,
            "target_user_id": "admin-1",
            "platform_admin_id": "platform-1",
            "target_role": "tenant_admin",
            "read_only": True,
        }
        with patch("services.tenant_management.impersonation.get_active_session", return_value=row):
            claims = auth_verify.verify_impersonation(_hs256(_support_claims()))
        assert claims is not None and claims["session_id"] == "sess-1"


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

    def test_a_forged_support_token_is_a_401_once_the_secret_is_set(self, deployed, client):
        """What the post-deploy smoke step sends (.github/actions/smoke-test)."""
        deployed.setenv("IMPERSONATION_SECRET", SECRET)
        forged = _hs256(_support_claims(session_id="00000000-0000-0000-0000-000000000000"), "forged" * 8)
        with patch("shared.auth_verify.verify_oidc_jwt", return_value=None):
            resp = client.get("/v1/packing-lists", headers={"Authorization": f"Bearer {forged}"})
        assert resp.status_code == 401
