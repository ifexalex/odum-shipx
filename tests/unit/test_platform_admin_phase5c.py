"""Platform admin audit, Phase 5c: default notification templates that tenants inherit (C-35, PA-19, FR-TN-016).

A message uses the tenant's template, else ShipX's platform default, else the built-in text. Editors refuse a body that
would not render. A tenant sees every event, not only those it saved.
"""

import json
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.exceptions import ResourceNotFoundError, ValidationError
from shared.tenant_context import TenantContext, UserRole

SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def _platform(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


class TestBuiltIns:
    def test_every_event_has_three_channels_and_its_variables(self):
        from services.notification.service import builtin_templates

        rows = builtin_templates()
        events = {r["event_type"] for r in rows}
        assert len(rows) == 3 * len(events)
        invite = {r["channel"]: r for r in rows if r["event_type"] == "customer_invite"}
        assert {"company_name", "name", "invite_link"} <= set(invite["sms"]["placeholders"])
        assert invite["email"]["subject"]
        assert invite["whatsapp"]["body"] == "customer_invite"  # a Meta template name

    @pytest.mark.parametrize(
        ("text", "ok"),
        [("Hi {name}", True), ("No variables", True), ("{{name}}", False), ("Hi {name", False), ("{bad-name}", False)],
    )
    def test_syntax(self, text, ok):
        from services.notification.service import template_syntax_error

        assert (template_syntax_error(text) is None) is ok


class TestResolution:
    def test_tenant_then_platform_then_built_in(self):
        from shared import notifications

        def read(tenant_id, query, params):
            if "FROM notification_template" in query:
                return [{"template_body": "Tenant {name}", "subject": None}] if params[1] == "customer_invite" else []
            return [{"event_type": "payment_due", "channel": "sms", "template_body": "ShipX {amount}", "subject": None}]

        with patch.object(notifications, "execute_with_tenant", side_effect=read) as reads:
            assert notifications._get_custom_template(TENANT_ID, "customer_invite", "sms")["template_body"] == "Tenant {name}"
            assert notifications._get_custom_template(TENANT_ID, "payment_due", "sms")["template_body"] == "ShipX {amount}"
            assert notifications._get_custom_template(TENANT_ID, "shipment_update", "sms") is None
            platform_reads = [c for c in reads.call_args_list if "platform_notification_template" in c.kwargs["query"]]
        assert len(platform_reads) == 1  # cached for the minute

    def test_unreadable_defaults_mean_the_built_in(self):
        from shared import notifications

        def read(tenant_id, query, params):
            if "platform_notification_template" in query:
                raise RuntimeError("db down")
            return []

        with patch.object(notifications, "execute_with_tenant", side_effect=read):
            assert notifications._get_custom_template(TENANT_ID, "payment_due", "sms") is None


class TestPlatformDefaults:
    def test_setting_validates_upserts_evicts_and_audits(self):
        from services.tenant_management import notification_defaults

        with (
            patch.object(notification_defaults, "execute_with_tenant", return_value=[]),
            patch.object(notification_defaults, "execute_write_with_tenant", return_value={"id": "x"}) as write,
            patch.object(notification_defaults, "evict_platform_templates") as evict,
            patch.object(notification_defaults, "insert_platform_audit") as audit,
        ):
            notification_defaults.set_platform(_platform(), "payment_due", "sms", "{company_name}: pay {amount}", None)
        assert "ON CONFLICT (event_type, channel) DO UPDATE" in write.call_args.args[1]
        assert write.call_args.args[2]["by"] == PLATFORM_USER
        evict.assert_called_once()
        assert audit.call_args.kwargs["action"] == "NOTIFICATION_TEMPLATE_DEFAULT_SET"
        assert audit.call_args.kwargs["after_state"] == {"body": "{company_name}: pay {amount}", "subject": None}

    @pytest.mark.parametrize(
        ("event", "channel", "body", "error"),
        [
            ("payment_due", "sms", "pay {{amount}}", ValidationError),
            ("payment_due", "whatsapp", "Not A Name", ValidationError),
            ("not_an_event", "sms", "hi", ResourceNotFoundError),
            ("payment_due", "fax", "hi", ResourceNotFoundError),
        ],
    )
    def test_refusals(self, event, channel, body, error):
        from services.tenant_management import notification_defaults

        with pytest.raises(error):
            notification_defaults.set_platform(_platform(), event, channel, body, None)

    def test_reset_needs_a_default(self):
        from services.tenant_management import notification_defaults

        with (
            patch.object(notification_defaults, "execute_write_with_tenant", return_value=None),
            pytest.raises(ResourceNotFoundError),
        ):
            notification_defaults.reset_platform(_platform(), "payment_due", "sms")


class TestTenantList:
    def test_every_event_with_its_source(self):
        from services.tenant_management import notification_defaults

        def read(scope, sql, params=None):
            if "FROM notification_template" in sql:
                return [
                    {
                        "id": "t1",
                        "event_type": "customer_invite",
                        "channel": "sms",
                        "template_body": "Mine",
                        "subject": None,
                        "updated_at": NOW,
                    },
                    {
                        "id": "t2",
                        "event_type": "retired_event",
                        "channel": "sms",
                        "template_body": "Old",
                        "subject": None,
                        "updated_at": NOW,
                    },
                ]
            return [
                {
                    "event_type": "payment_due",
                    "channel": "sms",
                    "template_body": "ShipX",
                    "subject": None,
                    "updated_at": NOW,
                    "updated_by_name": "Ada",
                }
            ]

        with patch.object(notification_defaults, "execute_with_tenant", side_effect=read):
            rows = notification_defaults.list_for_tenant(TENANT_ID)
        by_key = {(r["event_type"], r["channel"]): r for r in rows}
        assert by_key[("customer_invite", "sms")]["source"] == "tenant"
        assert by_key[("customer_invite", "sms")]["default_source"] == "built_in"
        assert by_key[("payment_due", "sms")]["source"] == "platform"
        assert by_key[("payment_due", "sms")]["template_body"] == "ShipX"
        assert by_key[("shipment_update", "sms")]["source"] == "built_in"
        assert by_key[("retired_event", "sms")]["template_body"] == "Old"  # nothing the tenant wrote disappears

    def test_a_tenant_save_that_would_not_render_is_refused(self):
        from services.tenant_management import tenant_config
        from services.tenant_management.models import UpsertNotificationTemplateRequest

        with pytest.raises(ValidationError):
            tenant_config.upsert_notification_template(
                TENANT_ID, "payment_due", "sms", UpsertNotificationTemplateRequest(template_body="Pay {{amount}}"), actor_id="u1"
            )

    def test_reset_deletes_the_tenant_row_and_audits(self):
        from services.tenant_management import notification_defaults

        with (
            patch.object(
                notification_defaults,
                "execute_write_with_tenant",
                return_value={"id": "t1", "template_body": "Mine", "subject": None},
            ) as write,
            patch.object(notification_defaults, "log_audit") as audit,
            patch.object(notification_defaults, "list_for_tenant", return_value=[]),
        ):
            notification_defaults.reset_for_tenant(TENANT_ID, "customer_invite", "sms", actor_id="u1")
        assert write.call_args.args[0] == TENANT_ID and "RETURNING id" in write.call_args.args[1]
        assert audit.call_args.kwargs["action"] == "DELETE"


class TestModelsAndRoutes:
    def test_platform_body(self):
        from services.tenant_management.models import PlatformNotificationTemplateRequest

        with pytest.raises(PydanticValidationError):
            PlatformNotificationTemplateRequest(template_body="  ")

    def _call(self, method, path, body=None, role="owner"):
        from services.tenant_management import handler

        event = {
            "requestContext": {"requestId": "r", "http": {"method": method, "path": path}, "identity": {"sourceIp": "1.1.1.1"}},
            "headers": {},
            "body": json.dumps(body) if body is not None else None,
            "queryStringParameters": {},
            "pathParameters": {},
        }
        with patch("services.tenant_management.handler.get_tenant_context", return_value=_platform(role)):
            return handler.lambda_handler(event, None)

    def test_routes_and_permissions(self):
        from services.tenant_management.handler import _required_platform_permission

        assert (
            _required_platform_permission("PUT", ["v1", "platform", "notification-templates", "payment_due", "sms"]) == "settings"
        )
        assert _required_platform_permission("GET", ["v1", "platform", "notification-templates"]) == "read"
        with patch("services.tenant_management.handler.notification_defaults.set_platform", return_value={}) as set_default:
            resp = self._call("PUT", "/v1/platform/notification-templates/payment_due/sms", {"template_body": "Pay {amount}"})
        assert resp["statusCode"] == 200 and set_default.call_args.args[1:5] == ("payment_due", "sms", "Pay {amount}", None)
        resp = self._call("PUT", "/v1/platform/notification-templates/payment_due/sms", {"template_body": "x"}, role="support")
        assert resp["statusCode"] == 403
