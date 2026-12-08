"""Message overage and credit packs (migration 100): the split, rates, packs, the route, and nothing held back."""

import json
from datetime import date
from unittest.mock import patch

import pytest

from services.tenant_management import usage_billing
from shared.exceptions import BusinessRuleViolationError

TENANT_ID = "11111111-2222-3333-4444-555555555555"


class TestSplit:
    @pytest.mark.parametrize(
        ("over", "balance", "split"),
        [(500, 300, (300, 200)), (500, 0, (0, 500)), (500, 900, (500, 0)), (0, 900, (0, 0)), (-20, 10, (0, 0)), (5, -3, (0, 5))],
    )
    def test_credits_first_then_charged(self, over: int, balance: int, split: tuple[int, int]) -> None:
        assert usage_billing.split_overage(over, balance) == split

    def test_previous_month(self) -> None:
        assert usage_billing.previous_month(date(2026, 1, 2)) == date(2025, 12, 1)
        assert usage_billing.previous_month(date(2026, 3, 31)) == date(2026, 2, 1)

    def test_nothing_closes_on_the_first(self) -> None:
        with patch.object(usage_billing, "execute_with_tenant") as read:
            assert usage_billing.close_month(date(2026, 12, 1)) == {"overage_months_closed": 0, "overage_charged_messages": 0}
        read.assert_not_called()


class TestRates:
    @pytest.mark.parametrize(
        ("setting", "tier", "rate"),
        [
            (None, "starter", 2500),
            (None, "business", 2000),
            ({"enterprise": 1500}, "enterprise", 1500),  # an agreed rate
            ({"starter": "cheap"}, "starter", 2500),
            ({"starter": -1}, "starter", 2500),
            ({"starter": True}, "starter", 2500),
        ],
    )
    def test_setting_or_default(self, setting: object, tier: str, rate: int) -> None:
        rows = [{"value": setting}] if setting is not None else []
        with patch.object(usage_billing, "execute_with_tenant", return_value=rows):
            assert usage_billing.overage_rate_minor(tier) == rate

    def test_an_unreadable_setting_falls_back(self) -> None:
        with patch.object(usage_billing, "execute_with_tenant", side_effect=RuntimeError("db down")):
            assert usage_billing.overage_rate_minor("business") == 2000


class TestPacks:
    @pytest.mark.parametrize("packs", [0, 51, -1])
    def test_out_of_range(self, packs: int) -> None:
        with pytest.raises(BusinessRuleViolationError) as exc:
            usage_billing.buy_credit_packs(TENANT_ID, packs, tier="starter")
        assert exc.value.rule_id == "CREDIT_PACKS_OUT_OF_RANGE"

    def test_a_purchase_invoice_at_the_tier_rate(self) -> None:
        with (
            patch.object(usage_billing, "overage_rate_minor", return_value=2000),
            patch.object(
                usage_billing, "execute_write_with_tenant", return_value={"id": "inv-1", "number": "SX-2026-00099", "attached": 0}
            ) as write,
            patch.object(usage_billing, "_audit"),
        ):
            bought = usage_billing.buy_credit_packs(TENANT_ID, 3, tier="business")
        params = write.call_args.args[2]
        assert params["source"] == "purchase" and params["amount_minor"] == 3 * 1000 * 2000
        assert json.loads(params["line_items"])[0] == {
            "kind": "message_credits",
            "description": "3,000 message credits (3 × 1,000) at ₦20.00",
            "quantity": 3000,
            "amount_minor": 6_000_000,
        }
        assert bought == {
            "invoice_id": "inv-1",
            "number": "SX-2026-00099",
            "amount_minor": 6_000_000,
            "currency": "NGN",
            "credits": 3000,
        }

    @pytest.mark.parametrize(
        ("row", "granted"),
        [
            ({"tenant_id": TENANT_ID, "source": "auto", "status": "paid", "line_items": []}, 0),
            (
                {
                    "tenant_id": TENANT_ID,
                    "source": "purchase",
                    "status": "issued",
                    "line_items": [{"kind": "message_credits", "quantity": 1000}],
                },
                0,
            ),
        ],
    )
    def test_only_a_paid_purchase_grants(self, row: dict, granted: int) -> None:
        with (
            patch.object(usage_billing, "execute_with_tenant", return_value=[row]),
            patch.object(usage_billing, "execute_write_with_tenant") as write,
        ):
            assert usage_billing.grant_purchased_credits("inv-1") == granted
        write.assert_not_called()


class TestRoute:
    def _call(self, role: str, body: dict) -> tuple[dict, object]:
        from services.tenant_management import handler
        from shared.tenant_context import TenantContext, UserRole

        ctx = TenantContext(tenant_id=TENANT_ID, user_id="u1", role=UserRole(role))
        event = {
            "requestContext": {"http": {"method": "POST", "path": "/v1/tenants/me/plan/message-credits"}},
            "body": json.dumps(body),
        }
        with (
            patch("services.tenant_management.handler.get_tenant_context", return_value=ctx),
            patch("services.tenant_management.handler.check_idempotency", return_value=None),
            patch("services.tenant_management.handler.store_idempotency"),
            patch("services.tenant_management.handler.record_usage"),
            patch("shared.tier_limits.get_tenant_tier", return_value="starter"),
            patch.object(usage_billing, "buy_credit_packs", return_value={"invoice_id": "inv-1"}) as buy,
        ):
            return handler.lambda_handler(event, {}), buy

    def test_a_tenant_admin_buys_packs(self) -> None:
        response, buy = self._call("tenant_admin", {"packs": 2})
        assert response["statusCode"] == 201
        assert buy.call_args.args == (TENANT_ID, 2) and buy.call_args.kwargs == {"tier": "starter"}

    def test_staff_cannot(self) -> None:
        response, buy = self._call("warehouse_attendant", {"packs": 2})
        assert response["statusCode"] == 403
        buy.assert_not_called()

    def test_the_body_is_validated(self) -> None:
        response, buy = self._call("tenant_admin", {"packs": 0})
        assert response["statusCode"] in (400, 422)
        buy.assert_not_called()


class TestNothingHeldBack:
    def test_an_announcement_over_the_quota_is_still_queued(self) -> None:
        from shared import notifications

        queue = patch.object(notifications, "get_queue_provider")
        with (
            patch("services.metering.service.check_message_limit", return_value={"used": 2000, "max": 1500, "exceeded": True}),
            patch.object(notifications, "should_notify", return_value=True),
            patch.object(notifications, "consent_verdict", return_value=None),
            patch.object(notifications, "is_recipient_allowed", return_value=True),
            patch.object(notifications, "_tenant_branding", return_value={}),
            patch.object(notifications, "primary_channel", return_value="whatsapp"),
            patch.object(notifications, "record_suppressed") as suppressed,
            patch.object(notifications, "_get_custom_template", return_value=None),
            patch.dict(
                "os.environ", {"SQS_WHATSAPP_QUEUE_URL": "https://queue/whatsapp", "SQS_EMAIL_QUEUE_URL": "https://queue/email"}
            ),
            queue as provider,
        ):
            notifications.enqueue_notifications(
                tenant_id=TENANT_ID,
                event_type="announcement",
                recipient={"whatsapp": "+2348169760253", "phone": "+2348169760253"},
                template_data={"message": "Hello"},
            )
        suppressed.assert_not_called()
        destinations = [c.kwargs.get("destination") for c in provider.return_value.send.call_args_list]
        assert "https://queue/whatsapp" in destinations


class TestDvaFees:
    """Verification fees on unquoted DVA transfers, billed to the tenant (journey audit Phase 1a, JD-1)."""

    def test_a_months_fees_become_one_invoice_line(self) -> None:
        line = usage_billing.charge_line(
            {
                "id": "u1",
                "kind": "dva_fee",
                "month": date(2026, 12, 1),
                "quantity": 3,
                "unit_price_minor": 0,
                "amount_minor": 350000,
            }
        )
        assert line["description"] == "Verification fees on 3 bank transfers received without a quote in Dec 2026"
        assert (line["kind"], line["amount_minor"], line["quantity"]) == ("dva_fee", 350000, 3)

    def test_one_transfer_reads_in_the_singular(self) -> None:
        line = usage_billing.charge_line(
            {
                "id": "u1",
                "kind": "dva_fee",
                "month": date(2026, 12, 1),
                "quantity": 1,
                "unit_price_minor": 0,
                "amount_minor": 50000,
            }
        )
        assert "on 1 bank transfer received" in line["description"]

    def test_the_month_closes_from_the_second(self) -> None:
        with patch.object(usage_billing, "execute_write_with_tenant_many", return_value=[{"tenant_id": "t1"}]) as write:
            assert usage_billing.close_dva_fees(date(2027, 1, 1)) == 0
            write.assert_not_called()
            assert usage_billing.close_dva_fees(date(2027, 1, 2)) == 1
        params = write.call_args.args[2]
        assert params["month"] == date(2026, 12, 1)
        assert (params["start"].date(), params["next_start"].date()) == (date(2026, 12, 1), date(2027, 1, 1))
