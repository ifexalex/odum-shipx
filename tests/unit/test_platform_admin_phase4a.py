"""Platform admin audit, Phase 4a: plan versions, subscriptions, invoices and revenue (C-12, C-13, PA-15, PA-19).

Decisions D1 (invoices raised outside ShipX and recorded), D4 (a price change needs a second admin) and D10 (USD list
prices; each invoice records the currency billed).
"""

import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError, ValidationError
from shared.tenant_context import TenantContext, UserRole

SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
INVOICE_ID = "77777777-7777-7777-7777-777777777777"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def _platform(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


def _version(**overrides):
    return {
        "id": "pv-1",
        "tier": "business",
        "version": 3,
        "name": "Business",
        "description": "For established corridors.",
        "price_minor": 29900,
        "price_ngn_minor": 20000000,
        "currency": "USD",
        "billing_cycle": "monthly",
        "limits": {"users": 50, "containers_per_month": 25, "storage_gb": 25.0},
        "features": ["Scheduled reports"],
        "status": "active",
        "created_at": NOW,
        "retired_at": None,
        "created_by_name": "Ada",
        "subscribers": 4,
        **overrides,
    }


# ---------------------------------------------------------------------------
# Limits come from the plan version
# ---------------------------------------------------------------------------


class TestTierLimits:
    def test_a_subscribed_tenant_gets_its_version_limits_then_its_override(self):
        from shared import tier_limits

        def query(sql, params):
            if "tenant_subscription" in sql:
                return [{"tenant_id": TENANT_ID, "tier": "business", "limits": {"users": 70}}]
            return [{"tier": "business", "limits": {"users": 99}}]

        with (
            patch.object(tier_limits, "_query", side_effect=query),
            patch.object(tier_limits, "_overrides", return_value={TENANT_ID: {"containers_per_month": 40}}),
        ):
            limits = tier_limits.get_effective_limits("business", TENANT_ID)
        assert limits == {
            "users": 70,
            "containers_per_month": 40,
            "storage_gb": 25.0,
            "warehouses": 5,
            "messages_per_month": 6000,
        }  # its version, not the active one

    def test_without_a_subscription_the_tiers_active_version_applies(self):
        from shared import tier_limits

        def query(sql, params):
            return [] if "tenant_subscription" in sql else [{"tier": "starter", "limits": {"users": 12}}]

        with (
            patch.object(tier_limits, "_query", side_effect=query),
            patch.object(tier_limits, "_overrides", return_value={}),
        ):
            assert tier_limits.get_effective_limits("starter", TENANT_ID)["users"] == 12
            assert tier_limits.get_all_plan_limits()["starter"]["users"] == 12

    def test_a_failed_read_falls_back_to_the_static_defaults(self):
        from shared import tier_limits

        with (
            patch.object(tier_limits, "_query", return_value=None),
            patch.object(tier_limits, "_overrides", return_value={}),
        ):
            assert tier_limits.get_effective_limits("starter", TENANT_ID) == tier_limits.TIER_LIMITS["starter"]
            assert tier_limits.effective_limits_for([(TENANT_ID, "business")])[TENANT_ID] == tier_limits.TIER_LIMITS["business"]

    def test_the_batch_reads_once_for_every_tenant(self):
        from shared import tier_limits

        other = "22222222-2222-2222-2222-222222222222"

        def query(sql, params):
            if "tenant_subscription" in sql:
                assert params == ([TENANT_ID, other],)
                return [{"tenant_id": TENANT_ID, "tier": "business", "limits": {"users": 70}}]
            if "tenant_limit_override" in sql:  # the overrides register (Phase 4c)
                return [{"tenant_id": other, "dimension": "users", "value": 3}]
            return []

        with patch.object(tier_limits, "_query", side_effect=query) as read:
            limits = tier_limits.effective_limits_for([(TENANT_ID, "business"), (other, "starter")])
        assert limits[TENANT_ID]["users"] == 70 and limits[other]["users"] == 3
        assert read.call_count == 4  # versions, subscriptions, overrides, paid add-ons (migration 101)


# ---------------------------------------------------------------------------
# Plan catalogue
# ---------------------------------------------------------------------------


class TestCatalog:
    def test_a_change_without_a_price_change_is_made_now_and_carries_subscribers(self):
        from services.tenant_management import plan_catalog

        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            patch.object(plan_catalog, "_create_version", return_value=(_version(), _version(version=4))) as create,
            patch.object(plan_catalog, "insert_platform_audit") as audit,
        ):
            outcome = plan_catalog.request_version(_platform(), "business", {"limits": {"users": 60}}, confirm=None)
        assert outcome["outcome"] == "executed"
        fields = create.call_args.args[1]
        assert fields["limits"]["users"] == 60 and fields["price_minor"] == 29900
        assert create.call_args.kwargs["carry_subscribers"] is True
        assert audit.call_args.kwargs["action"] == "PLAN_VERSION_CREATED"

    def test_a_price_change_goes_to_two_person_approval(self):
        from services.tenant_management import approvals, plan_catalog

        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            patch.object(plan_catalog.approvals, "request_protected_action", return_value={"outcome": "pending_approval"}) as req,
            patch.object(plan_catalog, "_create_version") as create,
        ):
            plan_catalog.request_version(_platform(), "business", {"price_minor": 34900}, confirm=None)
        create.assert_not_called()
        protected = req.call_args.args[1]
        assert protected.action == approvals.ApprovalAction.PLAN_PRICE_CHANGE
        assert protected.confirm_text == "business"
        assert protected.payload["from_version"] == 3 and protected.payload["fields"]["price_minor"] == 34900
        assert "349.00 USD/month" in protected.summary and "version 4" in protected.summary
        assert approvals.ApprovalAction.PLAN_PRICE_CHANGE in approvals._EXECUTORS

    @pytest.mark.parametrize("change", [{"currency": "NGN"}, {"billing_cycle": "annual"}])
    def test_currency_and_cycle_count_as_price(self, change):
        from services.tenant_management import plan_catalog

        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            patch.object(plan_catalog.approvals, "request_protected_action", return_value={"outcome": "pending_approval"}) as req,
        ):
            plan_catalog.request_version(_platform(), "business", change, confirm=None)
        req.assert_called_once()

    def test_no_change_is_refused(self):
        from services.tenant_management import plan_catalog

        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            pytest.raises(BusinessRuleViolationError) as err,
        ):
            plan_catalog.request_version(_platform(), "business", {"name": "Business"}, confirm=None)
        assert err.value.rule_id == "PLAN_VERSION_UNCHANGED"

    def test_the_executor_keeps_subscribers_and_refuses_a_stale_request(self):
        from services.tenant_management import plan_catalog

        payload = {"tier": "business", "from_version": 3, "fields": {"price_minor": 34900}, "requested_by": PLATFORM_USER}
        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            patch.object(plan_catalog, "_create_version", return_value=(_version(), _version(version=4))) as create,
            patch.object(plan_catalog, "insert_platform_audit") as audit,
        ):
            plan_catalog.execute_price_change(payload, SUBJECT, None)
        assert create.call_args.kwargs == {"created_by": PLATFORM_USER, "carry_subscribers": False}
        assert audit.call_args.kwargs["action"] == "PLAN_PRICE_CHANGED"
        with (
            patch.object(plan_catalog, "active_version", return_value=_version(version=5)),
            pytest.raises(BusinessRuleViolationError) as err,
        ):
            plan_catalog.execute_price_change(payload, SUBJECT, None)
        assert err.value.rule_id == "PLAN_VERSION_CHANGED"

    def test_the_limit_editor_needs_a_valid_dimension(self):
        from services.tenant_management import plan_catalog

        with pytest.raises(BusinessRuleViolationError) as err:
            plan_catalog.update_details("business", limits={"seats": 5, "users": -1}, actor_id=SUBJECT, platform_user_id=None)
        assert err.value.rule_id == "INVALID_PLAN_LIMITS"

    def test_creating_a_version_retires_then_inserts_and_moves_subscribers_in_one_transaction(self):
        from services.tenant_management import plan_catalog

        writes = []

        def write(scope, sql, params):
            writes.append(sql)
            return {"id": "pv-new"}

        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            patch.object(plan_catalog, "tenant_transaction") as transaction,
            patch.object(plan_catalog, "execute_write_with_tenant", side_effect=write),
            patch.object(plan_catalog, "_get", return_value=_version(version=4)),
        ):
            plan_catalog._create_version(
                "business", plan_catalog._fields(_version(), {}), created_by=None, carry_subscribers=True
            )
        transaction.assert_called_once_with("PLATFORM")
        assert (
            "status = 'retired'" in writes[0] and "INSERT INTO plan_version" in writes[1] and "tenant_subscription" in writes[2]
        )

    def test_unknown_tier(self):
        from services.tenant_management import plan_catalog

        with pytest.raises(ResourceNotFoundError):
            plan_catalog.active_version("gold")


# ---------------------------------------------------------------------------
# Subscriptions and invoices
# ---------------------------------------------------------------------------


class TestSubscriptions:
    def test_monthly_equivalent(self):
        from services.tenant_management.subscriptions import monthly_minor

        assert monthly_minor(29900, "monthly") == 29900
        assert monthly_minor(299000, "annual") == 24917

    def test_next_renewal(self):
        from services.tenant_management.subscriptions import _next_renewal

        started = datetime(2026, 1, 31, tzinfo=UTC)
        assert _next_renewal(started, "monthly", date(2026, 2, 10)) == date(2026, 2, 28)
        assert _next_renewal(started, "monthly", date(2026, 2, 28)) == date(2026, 3, 31)
        assert _next_renewal(started, "annual", date(2026, 11, 30)) == date(2027, 1, 31)

    def test_the_tenant_lifecycle_keeps_the_subscription_in_step(self):
        from services.tenant_management import tenants

        existing = {"id": TENANT_ID, "status": "active", "subscription_tier": "starter"}
        with (
            patch.object(tenants, "get_tenant", return_value=existing),
            patch.object(tenants.repo, "update_tenant", return_value={**existing, "subscription_tier": "business"}),
            patch.object(tenants.repo, "insert_platform_audit"),
            patch.object(tenants.subscriptions, "change_tier") as change,
        ):
            tenants.update_tenant(TENANT_ID, SimpleNamespace(model_dump=lambda **_: {"subscription_tier": "business"}), SUBJECT)
        change.assert_called_once_with(TENANT_ID, "business")

    def test_a_subscription_failure_never_undoes_the_tenant_change(self):
        from services.tenant_management import subscriptions

        subscriptions.safely("cancel", MagicMock(side_effect=RuntimeError("db")), TENANT_ID, "offboarded")  # no raise

    def test_invoice_rules(self):
        from services.tenant_management import subscriptions
        from services.tenant_management.models import RecordSubscriptionInvoiceRequest

        body = RecordSubscriptionInvoiceRequest(
            period_start=date(2026, 11, 1),
            period_end=date(2026, 10, 1),
            amount_minor=29900,
            currency="USD",
            due_at=date(2026, 12, 15),
        )
        with patch("services.tenant_management.tenants.get_tenant"), pytest.raises(ValidationError):
            subscriptions.record_invoice(_platform(), TENANT_ID, body)
        late = body.model_copy(update={"period_end": date(2026, 11, 30), "issued_at": date(2026, 12, 20)})
        with patch("services.tenant_management.tenants.get_tenant"), pytest.raises(ValidationError):
            subscriptions.record_invoice(_platform(), TENANT_ID, late)
        for bad in ({"currency": "usd"}, {"amount_minor": -1}, {"extra": 1}):
            with pytest.raises(PydanticValidationError):
                RecordSubscriptionInvoiceRequest(
                    **{
                        "period_start": "2026-11-01",
                        "period_end": "2026-11-30",
                        "amount_minor": 1,
                        "currency": "USD",
                        "due_at": "2026-12-15",
                        **bad,
                    }
                )

    def test_recording_numbers_the_invoice_and_audits_it(self):
        from services.tenant_management import subscriptions
        from services.tenant_management.models import RecordSubscriptionInvoiceRequest

        body = RecordSubscriptionInvoiceRequest(
            period_start=date(2026, 11, 1),
            period_end=date(2026, 11, 30),
            amount_minor=29900,
            currency="USD",
            due_at=date(2099, 12, 15),
        )
        row = {
            "id": INVOICE_ID,
            "tenant_id": TENANT_ID,
            "number": "SX-2026-00001",
            "period_start": date(2026, 11, 1),
            "period_end": date(2026, 11, 30),
            "amount_minor": 29900,
            "currency": "USD",
            "status": "issued",
            "issued_at": date(2026, 11, 30),
            "due_at": date(2099, 12, 15),
            "paid_at": None,
            "payment_reference": None,
            "notes": None,
            "created_at": NOW,
        }
        with (
            patch("services.tenant_management.tenants.get_tenant"),
            patch.object(subscriptions, "execute_write_with_tenant", return_value={"id": INVOICE_ID}) as write,
            patch.object(subscriptions, "execute_with_tenant", return_value=[row]),
            patch.object(subscriptions, "insert_platform_audit") as audit,
        ):
            invoice = subscriptions.record_invoice(_platform(), TENANT_ID, body)
        assert "subscription_invoice_number_seq" in write.call_args.args[1]
        assert invoice["state"] == "issued"
        assert audit.call_args.kwargs["action"] == "SUBSCRIPTION_INVOICE_RECORDED"
        assert subscriptions._invoice_view({**row, "due_at": date(2026, 11, 1)}, date(2026, 11, 30))["state"] == "overdue"

    def test_only_an_issued_invoice_can_be_paid_or_voided(self):
        from services.tenant_management import subscriptions
        from services.tenant_management.models import MarkInvoicePaidRequest

        with (
            patch.object(subscriptions, "execute_write_with_tenant", return_value=None),
            patch.object(subscriptions, "_get_invoice", return_value={}),
        ):
            with pytest.raises(BusinessRuleViolationError) as err:
                subscriptions.mark_paid(_platform(), TENANT_ID, INVOICE_ID, MarkInvoicePaidRequest())
            assert err.value.rule_id == "INVOICE_NOT_OPEN"
            with pytest.raises(BusinessRuleViolationError):
                subscriptions.void_invoice(_platform(), TENANT_ID, INVOICE_ID)


class TestRevenue:
    def test_mrr_arr_churn_and_open_invoices(self):
        from services.tenant_management import subscriptions

        active = [
            {
                "tier": "starter",
                "name": "Starter",
                "version": 1,
                "price_minor": 9900,
                "currency": "USD",
                "billing_cycle": "monthly",
                "subscriptions": 3,
            },
            {
                "tier": "business",
                "name": "Business",
                "version": 2,
                "price_minor": 299000,
                "currency": "USD",
                "billing_cycle": "annual",
                "subscriptions": 2,
            },
        ]
        churned = [{"price_minor": 9900, "currency": "USD", "billing_cycle": "monthly", "subscriptions": 1}]
        open_invoices = [{"currency": "NGN", "invoices": 2, "amount_minor": 30000000, "overdue": 1, "overdue_minor": 15000000}]

        def read(scope, sql, params=None):
            if "ts.trial_ends_at" in sql or "pa.status AS proposal_status" in sql:  # trials and past due (Phase 4b)
                return []
            if "ts.cancelled_at >=" in sql:
                assert params == {"since": NOW - timedelta(days=30)}
                return churned
            if "status = 'issued' GROUP BY" in sql:
                return open_invoices
            if "ORDER BY i.created_at DESC" in sql:
                return []
            return active

        with patch.object(subscriptions, "execute_with_tenant", side_effect=read):
            summary = subscriptions.revenue_summary(NOW)
        # 3 × 99.00 + 2 × 2,990.00 / 12 (= 249.17 each) = 297.00 + 498.34
        assert summary["mrr_minor"] == {"USD": 3 * 9900 + 2 * 24917}
        assert summary["arr_minor"] == {"USD": (3 * 9900 + 2 * 24917) * 12}
        assert summary["active_subscriptions"] == 5
        assert summary["churn"] == {"days": 30, "cancelled": 1, "rate": round(1 / 6 * 100, 2), "mrr_minor": {"USD": 9900}}
        assert summary["open_invoices"][0]["overdue_minor"] == 15000000


# ---------------------------------------------------------------------------
# Routes and permissions
# ---------------------------------------------------------------------------


def _event(method: str, path: str, body: dict | None = None) -> dict:
    return {
        "requestContext": {"requestId": "r", "http": {"method": method, "path": path}, "identity": {"sourceIp": "1.1.1.1"}},
        "headers": {},
        "body": json.dumps(body) if body is not None else None,
        "queryStringParameters": {},
        "pathParameters": {},
    }


def _call(event: dict, role: str = "owner") -> dict:
    from services.tenant_management import handler

    with patch("services.tenant_management.handler.get_tenant_context", return_value=_platform(role)):
        return handler.lambda_handler(event, None)


class TestRoutes:
    @pytest.mark.parametrize(
        ("method", "path", "permission"),
        [
            ("GET", "/v1/platform/revenue", "read"),
            ("GET", "/v1/platform/plan-versions", "read"),
            ("POST", "/v1/platform/plan-versions/business", "plans"),
            ("POST", "/v1/platform/plans/business/move-subscribers", "plans"),
            ("GET", f"/v1/platform/tenants/{TENANT_ID}/subscription", "read"),
            ("POST", f"/v1/platform/tenants/{TENANT_ID}/invoices", "plans"),
            ("POST", f"/v1/platform/tenants/{TENANT_ID}/invoices/{INVOICE_ID}/paid", "plans"),
        ],
    )
    def test_each_route_names_its_permission(self, method, path, permission):
        from services.tenant_management.handler import _required_platform_permission

        assert _required_platform_permission(method, path.strip("/").split("/")) == permission

    def test_finance_reads_revenue_but_cannot_record_invoices(self):
        with patch("services.tenant_management.handler.subscriptions.revenue_summary", return_value={}):
            assert _call(_event("GET", "/v1/platform/revenue"), "finance")["statusCode"] == 200
        body = {
            "period_start": "2026-11-01",
            "period_end": "2026-11-30",
            "amount_minor": 29900,
            "currency": "USD",
            "due_at": "2026-12-15",
        }
        assert _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/invoices", body), "finance")["statusCode"] == 403

    def test_a_new_version_validates_then_steps_up(self):
        with (
            patch("services.tenant_management.handler.step_up.require_step_up") as step_up,
            patch(
                "services.tenant_management.handler.plan_catalog.request_version", return_value={"outcome": "pending_approval"}
            ) as req,
        ):
            assert _call(_event("POST", "/v1/platform/plan-versions/business", {"price_minor": -5}))["statusCode"] == 422
            step_up.assert_not_called()
            resp = _call(_event("POST", "/v1/platform/plan-versions/business", {"price_minor": 34900, "limits": {"users": 60}}))
        assert resp["statusCode"] == 202
        assert req.call_args.args[2] == {"price_minor": 34900, "limits": {"users": 60}}

    def test_invoice_routes(self):
        with patch("services.tenant_management.handler.subscriptions.mark_paid", return_value={}) as paid:
            assert (
                _call(
                    _event("POST", f"/v1/platform/tenants/{TENANT_ID}/invoices/{INVOICE_ID}/paid", {"payment_reference": "TRF-9"})
                )["statusCode"]
                == 200
            )
        assert paid.call_args.args[3].payment_reference == "TRF-9"
        assert _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/invoices/nope/void"))["statusCode"] == 404
