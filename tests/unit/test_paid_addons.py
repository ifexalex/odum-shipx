"""Paid add-ons (migration 101): offers by plan, limits, and the routes."""

import json
from unittest.mock import patch

import pytest

from services.tenant_management import addons
from shared import tier_limits

TENANT_ID = "11111111-2222-3333-4444-555555555555"
ADDON_ID = "6f1c2a8e-3b4d-4e5f-8a9b-0c1d2e3f4a5b"


class TestOffers:
    def test_starter_buys_containers_only(self) -> None:
        assert [(o["kind"], o["unit_price_minor"]) for o in addons.offers("starter")] == [("extra_containers", 1_800_000)]

    def test_business_buys_containers_and_seats(self) -> None:
        assert {o["kind"]: (o["unit_price_minor"], o["recurring"]) for o in addons.offers("business")} == {
            "extra_containers": (1_400_000, False),
            "extra_seats": (1_000_000, True),
        }

    def test_enterprise_terms_are_agreed_not_bought(self) -> None:
        assert addons.offers("enterprise") == []


class TestLimits:
    @pytest.mark.parametrize(
        ("limits", "extra", "expected"),
        [
            ({"users": 20}, {"users": 3}, {"users": 23}),
            ({"users": 999999}, {"users": 3}, {"users": 999999}),  # unlimited stays unlimited
            ({"users": 20, "containers_per_month": 15}, {"containers_per_month": 4}, {"users": 20, "containers_per_month": 19}),
            ({"users": 20}, None, {"users": 20}),
        ],
    )
    def test_addons_add_on_top(self, limits: dict, extra: dict | None, expected: dict) -> None:
        tier_limits._add_addons(limits, extra)
        assert limits == expected

    def test_an_override_then_addons(self) -> None:
        def query(sql, params):
            if "tenant_addon" in sql:
                return [{"tenant_id": TENANT_ID, "kind": "extra_seats", "quantity": 2}]
            if "tenant_limit_override" in sql:
                return [{"tenant_id": TENANT_ID, "dimension": "users", "value": 30}]
            return []

        with patch.object(tier_limits, "_query", side_effect=query):
            assert tier_limits.get_effective_limits("business", TENANT_ID)["users"] == 32


class TestRoutes:
    def _call(self, role: str, path: str, body: dict) -> tuple[dict, object, object]:
        from services.tenant_management import handler
        from shared.tenant_context import TenantContext, UserRole

        ctx = TenantContext(tenant_id=TENANT_ID, user_id="u1", role=UserRole(role))
        event = {"requestContext": {"http": {"method": "POST", "path": path}}, "body": json.dumps(body)}
        with (
            patch("services.tenant_management.handler.get_tenant_context", return_value=ctx),
            patch("services.tenant_management.handler.check_idempotency", return_value=None),
            patch("services.tenant_management.handler.store_idempotency"),
            patch("services.tenant_management.handler.record_usage"),
            patch("shared.tier_limits.get_tenant_tier", return_value="business"),
            patch.object(addons, "buy", return_value={"invoice_id": "inv-1"}) as buy,
            patch.object(addons, "cancel", return_value={"id": ADDON_ID}) as cancel,
        ):
            return handler.lambda_handler(event, {}), buy, cancel

    def test_a_tenant_admin_buys_seats(self) -> None:
        response, buy, _ = self._call("tenant_admin", "/v1/tenants/me/plan/addons", {"kind": "extra_seats", "quantity": 2})
        assert response["statusCode"] == 201
        assert buy.call_args.args == (TENANT_ID, "extra_seats", 2) and buy.call_args.kwargs == {"tier": "business"}

    def test_an_unknown_kind_is_refused(self) -> None:
        response, buy, _ = self._call("tenant_admin", "/v1/tenants/me/plan/addons", {"kind": "free_stuff", "quantity": 2})
        assert response["statusCode"] in (400, 422)
        buy.assert_not_called()

    def test_staff_cannot(self) -> None:
        response, buy, _ = self._call("china_office_staff", "/v1/tenants/me/plan/addons", {"kind": "extra_seats", "quantity": 1})
        assert response["statusCode"] == 403
        buy.assert_not_called()

    def test_cancel_takes_a_uuid(self) -> None:
        response, _, cancel = self._call("tenant_admin", f"/v1/tenants/me/plan/addons/{ADDON_ID}/cancel", {})
        assert response["statusCode"] == 200
        assert cancel.call_args.args == (TENANT_ID, ADDON_ID)
        response, _, cancel = self._call("tenant_admin", "/v1/tenants/me/plan/addons/not-a-uuid/cancel", {})
        assert response["statusCode"] == 404
        cancel.assert_not_called()
