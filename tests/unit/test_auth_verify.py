"""Unit tests for shared/auth_verify.py — the bearer-token verification shared
by the AWS Lambda authorizer and the container HTTP app. Fully mocked: no JWKS
network calls (the clock-skew tests sign real RS256 tokens with a throwaway key)."""

import time
from unittest.mock import MagicMock, patch

import pytest

from shared import auth_verify


class TestBuildAuthorizerClaims:
    def test_returns_none_for_empty_token(self):
        assert auth_verify.build_authorizer_claims("") is None

    def test_oidc_path_projects_cognito_shape(self):
        oidc_claims = {
            "sub": "user-123",
            "custom:tenant_id": "tenant-abc",
            "cognito:groups": "tenant-abc:tenant_admin",
        }
        with patch.object(auth_verify, "verify_oidc_jwt", return_value=oidc_claims):
            result = auth_verify.build_authorizer_claims("tok")
        assert result == {
            "sub": "user-123",
            "custom:tenant_id": "tenant-abc",
            "cognito:groups": "tenant-abc:tenant_admin",
        }

    def test_oidc_groups_list_is_flattened_to_csv(self):
        oidc_claims = {
            "sub": "u1",
            "custom:tenant_id": "t1",
            "cognito:groups": ["t1:tenant_admin", "t1:china_office_staff"],
        }
        with patch.object(auth_verify, "verify_oidc_jwt", return_value=oidc_claims):
            result = auth_verify.build_authorizer_claims("tok")
        assert result["cognito:groups"] == "t1:tenant_admin,t1:china_office_staff"

    def test_oidc_passes_entra_claims_through_unchanged(self):
        # Entra tokens carry oid / tenant_id / role / groups (object-id GUIDs), not
        # the Cognito keys. These must survive to the authorizer context so the
        # EntraClaimsMapper can read them downstream — projecting to only the
        # Cognito keys previously dropped them and 401'd every authenticated call.
        entra_claims = {
            "oid": "entra-obj-1",
            "tenant_id": "tenant-abc",
            "role": "tenant_admin",
            "groups": ["7eec8dba-c70f-4043-b84d-5c3a82b86c37"],
        }
        with patch.object(auth_verify, "verify_oidc_jwt", return_value=entra_claims):
            result = auth_verify.build_authorizer_claims("tok")
        assert result["oid"] == "entra-obj-1"
        assert result["tenant_id"] == "tenant-abc"
        assert result["role"] == "tenant_admin"
        assert result["groups"] == ["7eec8dba-c70f-4043-b84d-5c3a82b86c37"]

    def test_falls_through_to_impersonation_when_oidc_fails(self):
        imp_claims = {
            "sub": "admin-1",
            "tenant_id": "tenant-xyz",
            "role": "tenant_admin",
            "impersonated_by": "platform-admin-1",
            "session_id": "sess-1",
        }
        with (
            patch.object(auth_verify, "verify_oidc_jwt", return_value=None),
            patch.object(auth_verify, "verify_impersonation", return_value=imp_claims),
        ):
            result = auth_verify.build_authorizer_claims("tok")
        assert result == {
            "sub": "admin-1",
            "oid": "admin-1",
            "tenant_id": "tenant-xyz",
            "role": "tenant_admin",
            "custom:tenant_id": "tenant-xyz",
            "cognito:groups": "tenant-xyz:tenant_admin",
            "impersonated_by": "platform-admin-1",
            "session_id": "sess-1",
            "read_only": "true",
        }

    def test_returns_none_when_all_strategies_fail(self):
        with (
            patch.object(auth_verify, "verify_oidc_jwt", return_value=None),
            patch.object(auth_verify, "verify_impersonation", return_value=None),
        ):
            assert auth_verify.build_authorizer_claims("tok") is None


class TestVerifyOidcJwt:
    def test_returns_none_without_jwks_url(self, monkeypatch):
        monkeypatch.delenv("OIDC_JWKS_URL", raising=False)
        monkeypatch.delenv("COGNITO_JWKS_URL", raising=False)
        assert auth_verify.verify_oidc_jwt("any.token.here") is None

    def test_env_prefers_oidc_over_cognito(self, monkeypatch):
        monkeypatch.setenv("OIDC_JWKS_URL", "https://entra.example/jwks")
        monkeypatch.setenv("COGNITO_JWKS_URL", "https://cognito.example/jwks")
        assert auth_verify._jwks_url() == "https://entra.example/jwks"

    def test_env_falls_back_to_cognito(self, monkeypatch):
        monkeypatch.delenv("OIDC_JWKS_URL", raising=False)
        monkeypatch.setenv("COGNITO_JWKS_URL", "https://cognito.example/jwks")
        assert auth_verify._jwks_url() == "https://cognito.example/jwks"

    def test_verification_failure_returns_none(self, monkeypatch):
        # A configured JWKS but a bogus token must swallow the error and return None.
        monkeypatch.setenv("OIDC_JWKS_URL", "https://entra.example/jwks")
        monkeypatch.setenv("OIDC_AUDIENCE", "aud")
        assert auth_verify.verify_oidc_jwt("not-a-jwt") is None


class TestClockSkew:
    """A fresh token whose issuer's clock runs a little ahead of ours (an Entra step-up, verified at once)."""

    @pytest.fixture
    def rsa_env(self, monkeypatch):
        from cryptography.hazmat.primitives.asymmetric import rsa

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        monkeypatch.setenv("ENVIRONMENT", "dev")
        monkeypatch.setenv("OIDC_JWKS_URL", "https://entra.example/jwks")
        monkeypatch.setenv("OIDC_AUDIENCE", "client-1")
        monkeypatch.setenv("OIDC_ISSUER", "https://issuer.example/v2.0")
        jwks = MagicMock()
        jwks.get_signing_key_from_jwt.return_value = MagicMock(key=key.public_key())
        monkeypatch.setattr(auth_verify, "_get_jwks_client", lambda _url: jwks)
        return key

    def _token(self, key, issued_in: int) -> str:
        import jwt

        now = int(time.time()) + issued_in
        claims = {"oid": "u-1", "aud": "client-1", "iss": "https://issuer.example/v2.0", "iat": now, "nbf": now}
        return jwt.encode({**claims, "exp": now + 3600}, key, algorithm="RS256")

    def test_a_token_issued_a_few_seconds_ahead_of_our_clock_verifies(self, rsa_env):
        claims = auth_verify.verify_oidc_jwt(self._token(rsa_env, issued_in=5))
        assert claims is not None
        assert claims["oid"] == "u-1"

    def test_a_token_from_well_beyond_the_leeway_is_refused_and_says_why(self, rsa_env):
        token = self._token(rsa_env, issued_in=auth_verify.CLOCK_SKEW_LEEWAY_SECONDS + 120)
        assert auth_verify.verify_oidc_jwt(token) is None
        assert auth_verify.oidc_rejection_reason(token).startswith("ImmatureSignatureError")

    def test_the_reason_for_a_good_token(self, rsa_env):
        assert auth_verify.oidc_rejection_reason(self._token(rsa_env, issued_in=0)) == "verifies"
