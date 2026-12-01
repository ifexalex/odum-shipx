"""Unit tests for Tenant Admin Console Phase 3 (TC-11, TC-12, TC-13, TC-15, TC-16).

Covers:
  - TC-15 / D1: All 4 webhook events offered have active senders and never include customer PII.
  - TC-16: Webhook delivery logging, exponential backoff retry schedule, admin alert, auto-pause, and scheduled retry job.
  - TC-12: Staff sessions view and "Sign out everywhere" revoking sessions & writing audit row.
  - TC-13 / D6: Tenant MFA & session security settings + enforcement check + tenant step-up.
  - TC-11: Duplicate customer merge preview (dry_run) and atomic execution across all child FK tables.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from services.tenant_management import customer_merge, security
from services.tenant_management import handler as tm_handler
from services.tenant_management.models import UpdateTenantSecurityRequest, WebhookEventType
from shared import webhook
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_ID = "22222222-2222-2222-2222-222222222222"
STAFF_ID = "33333333-3333-3333-3333-333333333333"
SOURCE_CUST_ID = "44444444-4444-4444-4444-444444444444"
TARGET_CUST_ID = "55555555-5555-5555-5555-555555555555"


def _ctx(role: UserRole = UserRole.TENANT_ADMIN, user_id: str = ADMIN_ID) -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id=user_id, role=role, roles=frozenset({role}))


class TestTC15AndTC16ReliableWebhooks:
    def test_all_four_webhook_events_are_offered_and_pii_is_stripped(self) -> None:
        assert {e.value for e in WebhookEventType} == {
            "container.status_updated",
            "billing.payment_due",
            "release_note.generated",
            "packing_list.approved",
        }
        cleaned = webhook.sanitize_webhook_payload(
            {
                "billing_id": "b-1",
                "customer_id": "c-1",
                "status": "unpaid",
                "customer_name": "Should Be Removed",
                "phone": "+2348011111111",
                "email": "secret@example.com",
                "nested": {"id": "x", "address": "123 Main St"},
            }
        )
        assert cleaned == {"billing_id": "b-1", "customer_id": "c-1", "status": "unpaid", "nested": {"id": "x"}}

    def test_failed_webhook_schedules_backoff_and_auto_pauses_after_streak(self) -> None:
        cfg = {
            "enabled": True,
            "url": "https://erp.example.com/hook",
            "secret": "whsec_test_only",
            "events": ["billing.payment_due"],
        }
        with (
            patch.object(webhook, "_get_webhook_config", return_value=cfg),
            patch.object(webhook, "_send_http", return_value=(False, 502, 120, "HTTP 502")),
            patch.object(webhook, "_record_delivery_attempt") as mock_record,
            patch.object(webhook, "_count_consecutive_failures", return_value=webhook.AUTO_PAUSE_FAILURE_STREAK),
            patch.object(webhook, "_auto_pause_webhook") as mock_pause,
            patch.object(webhook, "_alert_admins_webhook_failures") as mock_alert,
        ):
            webhook.fire_tenant_webhook(
                TENANT_ID,
                "billing.payment_due",
                {"billing_id": "b-1", "status": "unpaid", "customer_name": "Leaky Name"},
            )

        mock_record.assert_called_once()
        recorded_payload = mock_record.call_args.kwargs["payload"]
        assert "customer_name" not in recorded_payload
        assert recorded_payload["billing_id"] == "b-1"
        mock_pause.assert_called_once()
        mock_alert.assert_called_once()
        assert mock_alert.call_args.kwargs["auto_paused"] is True

    def test_backoff_schedule_exhausts_at_max_attempts(self) -> None:
        now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        st1, next1 = webhook._next_retry_for_attempt(1, now)
        assert st1 == "retrying" and next1 is not None
        assert int((next1 - now).total_seconds()) == 5 * 60

        st5, next5 = webhook._next_retry_for_attempt(webhook.MAX_WEBHOOK_ATTEMPTS, now)
        assert st5 == "exhausted" and next5 is None

    def test_scheduled_webhook_retry_job_processes_due_rows(self) -> None:
        from services.scheduled import webhook_retry

        with (
            patch("shared.job_runs._start", return_value="run-1"),
            patch("shared.job_runs._finish"),
            patch.object(
                webhook_retry,
                "process_due_webhook_retries",
                return_value={"processed": 2, "delivered": 1, "failed": 1},
            ) as mock_proc,
        ):
            res = webhook_retry.lambda_handler({"source": "cron", "job": "webhook_retry"}, {})

        mock_proc.assert_called_once_with(limit=50)
        assert res == {"processed": 2, "delivered": 1, "failed": 1}


class TestTC12AndTC13TeamSecurity:
    def test_sign_out_everywhere_revokes_idp_evicts_cache_and_audits(self) -> None:
        fake_idp = MagicMock()
        user_row = {"id": STAFF_ID, "email": "staff@acme.test", "full_name": "Ada Staff", "status": "active"}

        with (
            patch.object(security.repo, "get_user_by_id", return_value=user_row),
            patch.object(security, "get_identity_provider", return_value=fake_idp),
            patch.object(security, "evict_identity_cache") as mock_evict,
            patch.object(security, "log_audit") as mock_audit,
        ):
            res = security.sign_out_user_everywhere(TENANT_ID, STAFF_ID, actor_id=ADMIN_ID, ip_address="127.0.0.1")

        fake_idp.global_sign_out.assert_called_once_with("staff@acme.test")
        mock_evict.assert_called_once_with(STAFF_ID)
        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["action"] == "USER_SIGNED_OUT"
        assert res["user_id"] == STAFF_ID

    def test_mfa_policy_enforces_admin_mfa_and_respects_staff_choice(self) -> None:
        settings = {"require_mfa_admins": True, "require_mfa_staff": False, "session_timeout_minutes": 480}
        with (
            patch.dict(os.environ, {"TENANT_MFA_ENFORCEMENT": "true"}),
            patch.object(security, "_read_raw_security_settings", return_value=settings),
        ):
            # Admin without MFA claim is rejected
            with pytest.raises(security.TenantMfaRequiredError):
                security.check_tenant_mfa_policy(TENANT_ID, frozenset({UserRole.TENANT_ADMIN}), {}, "aws")

            # Admin WITH MFA claim passes
            security.check_tenant_mfa_policy(
                TENANT_ID, frozenset({UserRole.TENANT_ADMIN}), {"cognito:amr": ["SOFTWARE_TOKEN_MFA"]}, "aws"
            )

            # Regular staff passes when require_mfa_staff=False
            security.check_tenant_mfa_policy(TENANT_ID, frozenset({UserRole.NIGERIA_OFFICE_STAFF}), {}, "aws")

    def test_update_security_settings_persists_and_audits(self) -> None:
        req = UpdateTenantSecurityRequest(require_mfa_admins=True, require_mfa_staff=True, session_timeout_minutes=240)
        with (
            patch.object(
                security,
                "_read_raw_security_settings",
                return_value={
                    "require_mfa_admins": True,
                    "require_mfa_staff": False,
                    "session_timeout_minutes": 480,
                    "updated_at": None,
                },
            ),
            patch.object(security.repo, "upsert_config") as mock_upsert,
            patch.object(security.repo, "list_users", return_value=[]),
            patch.object(security, "log_audit") as mock_audit,
        ):
            security.update_tenant_security_settings(TENANT_ID, req, actor_id=ADMIN_ID)

        mock_upsert.assert_called_once()
        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["after_state"]["require_mfa_staff"] is True


class TestTC11CustomerMerge:
    def test_dry_run_preview_returns_counts_without_mutating(self) -> None:
        src = {
            "id": SOURCE_CUST_ID,
            "name": "Ibrahim Dup",
            "phone": "+234801",
            "email": None,
            "user_id": "u-src",
            "anonymised_at": None,
        }
        tgt = {
            "id": TARGET_CUST_ID,
            "name": "Ibrahim Main",
            "phone": "+234801",
            "email": "ibrahim@test.com",
            "user_id": None,
            "anonymised_at": None,
        }

        with (
            patch.object(customer_merge.repo, "get_customer_by_id", side_effect=[src, tgt]),
            patch.object(customer_merge, "_count_source_records", return_value={"billing": 2, "packing_list": 1}),
        ):
            res = customer_merge.merge_customers(TENANT_ID, SOURCE_CUST_ID, TARGET_CUST_ID, dry_run=True, actor_id=ADMIN_ID)

        assert res["dry_run"] is True
        assert res["total_moved"] == 3
        assert res["portal_login_action"] == "transfer_source_login"

    def test_execute_merge_reassigns_child_tables_and_audits(self) -> None:
        src = {
            "id": SOURCE_CUST_ID,
            "name": "Ibrahim Dup",
            "phone": "+234801",
            "email": "dup@test.com",
            "user_id": None,
            "anonymised_at": None,
        }
        tgt = {
            "id": TARGET_CUST_ID,
            "name": "Ibrahim Main",
            "phone": "+234801",
            "email": None,
            "user_id": None,
            "anonymised_at": None,
        }

        fake_cur = MagicMock()
        fake_cur.fetchall.return_value = [(1,)]

        @contextmanager
        def _fake_tx(_tid: str):
            yield fake_cur

        with (
            patch.object(customer_merge.repo, "get_customer_by_id", side_effect=[src, tgt, {**tgt, "email": "dup@test.com"}]),
            patch.object(
                customer_merge, "_count_source_records", return_value=dict.fromkeys(customer_merge._CUSTOMER_CHILD_TABLES, 1)
            ),
            patch.object(customer_merge, "tenant_transaction", _fake_tx),
            patch.object(customer_merge, "log_audit") as mock_audit,
        ):
            res = customer_merge.merge_customers(TENANT_ID, SOURCE_CUST_ID, TARGET_CUST_ID, dry_run=False, actor_id=ADMIN_ID)

        assert res["dry_run"] is False
        assert res["total_moved"] == len(customer_merge._CUSTOMER_CHILD_TABLES)
        assert res["backfill_fields"] == ["email"]
        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["action"] == "MERGE"


class TestPhase3HandlerRoutes:
    def test_handler_dispatches_security_sessions_sign_out_deliveries_and_merge(self) -> None:
        admin_ctx = _ctx(UserRole.TENANT_ADMIN)
        with (
            patch("services.tenant_management.handler.get_tenant_context", return_value=admin_ctx),
            patch("services.tenant_management.handler.check_idempotency", return_value=None),
            patch("services.tenant_management.handler.store_idempotency"),
            patch("services.tenant_management.handler.record_usage"),
            patch("shared.tier_limits.get_tenant_tier", return_value="enterprise"),
            patch.object(tm_handler.service, "get_tenant_security_settings", return_value={"require_mfa_admins": True}),
            patch.object(tm_handler.service, "update_tenant_security_settings", return_value={"require_mfa_admins": True}),
            patch.object(tm_handler.service, "get_user_sessions", return_value={"user_id": STAFF_ID}),
            patch.object(tm_handler.service, "sign_out_user_everywhere", return_value={"user_id": STAFF_ID}),
            patch.object(tm_handler.service, "list_webhook_deliveries", return_value=[]),
            patch.object(tm_handler.service, "retry_webhook_delivery", return_value={"id": "d1", "status": "delivered"}),
            patch.object(tm_handler.service, "merge_customers", return_value={"dry_run": True, "total_moved": 0}),
            patch.object(tm_handler.service, "get_user", return_value={"id": ADMIN_ID, "email": "admin@acme.test"}),
            patch.object(tm_handler.step_up, "tenant_step_up", return_value={"step_up_token": "tok", "expires_at": 9999999999}),
        ):
            r1 = tm_handler.lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/v1/tenant/security"}}}, {})
            r2 = tm_handler.lambda_handler(
                {
                    "requestContext": {"http": {"method": "PUT", "path": "/v1/tenant/security"}},
                    "body": json.dumps({"require_mfa_admins": True, "require_mfa_staff": False, "session_timeout_minutes": 480}),
                },
                {},
            )
            r3 = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": f"/v1/tenant/users/{STAFF_ID}/sessions"}}}, {}
            )
            r4 = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "POST", "path": f"/v1/tenant/users/{STAFF_ID}/sign-out"}}}, {}
            )
            r5 = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": "/v1/tenant/webhooks/deliveries"}}}, {}
            )
            r6 = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "POST", "path": "/v1/tenant/webhooks/deliveries/d1/retry"}}}, {}
            )
            r7 = tm_handler.lambda_handler(
                {
                    "requestContext": {"http": {"method": "POST", "path": "/v1/customers/merge"}},
                    "body": json.dumps(
                        {"source_customer_id": SOURCE_CUST_ID, "target_customer_id": TARGET_CUST_ID, "dry_run": True}
                    ),
                },
                {},
            )
            r8 = tm_handler.lambda_handler(
                {
                    "requestContext": {"http": {"method": "POST", "path": "/v1/tenant/auth/step-up"}},
                    "body": json.dumps({"password": "test-pass-only"}),
                },
                {},
            )

        for resp in (r1, r2, r3, r4, r5, r6, r7, r8):
            assert resp["statusCode"] == 200
