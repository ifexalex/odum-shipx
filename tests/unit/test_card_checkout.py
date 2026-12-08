"""Card checkout under the same fee rules as a DVA transfer (cost and monetization analysis gap 9, migration 098)."""

import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import patch

import pytest

from services.payment_release import card_checkout, paystack
from services.payment_release.card_checkout import CardQuote, CheckoutRoute

D = Decimal
S1 = CheckoutRoute("odum_managed", "sk_platform", subaccount_code="ACCT_tenant")
E1 = CheckoutRoute(
    "byo_paystack", "sk_tenant", split_code="SPL_odum", odum_subaccount_code="ACCT_odum", flat_fee_ngn=D("1200.00")
)


class TestCardFee:
    @pytest.mark.parametrize(
        ("charge", "fee"),
        [
            ("1000.00", "15.00"),  # under ₦2,500: 1.5% only
            ("2499.99", "37.50"),
            ("2500.00", "137.50"),  # from ₦2,500: 1.5% + ₦100
            ("50000.00", "850.00"),
            ("126667.00", "2000.00"),  # capped
            ("2000000.00", "2000.00"),
        ],
    )
    def test_paystacks_local_fee(self, charge: str, fee: str) -> None:
        assert paystack.card_fee_ngn(D(charge)) == D(fee)

    @pytest.mark.parametrize("net", ["0.01", "500", "2400", "2463", "2470", "5000", "50656", "124700", "128000", "1500000"])
    def test_gross_up_leaves_the_net_whole_and_is_the_smallest_such_charge(self, net: str) -> None:
        charge = paystack.gross_up_for_card_fee(D(net))
        assert charge - paystack.card_fee_ngn(charge) >= D(net)
        one_kobo_less = charge - D("0.01")
        assert one_kobo_less - paystack.card_fee_ngn(one_kobo_less) < D(net)

    def test_nothing_to_charge_for_nothing(self) -> None:
        assert paystack.gross_up_for_card_fee(D("0")) == D("0.00")


class TestResolveRoute:
    def _resolve(self, cfg: dict | None, *, tier: str = "enterprise", new_checkout: bool = True, secret: str = "sk_t"):
        with (
            patch.object(card_checkout.repo, "get_tenant_paystack_config", return_value=cfg),
            patch.object(card_checkout.repo, "get_tenant_paystack_secret", return_value=secret),
            patch.object(card_checkout.paystack, "get_platform_paystack_secret", return_value="sk_platform"),
            patch.object(card_checkout, "get_tenant_tier", return_value=tier),
        ):
            return card_checkout.resolve_route("t1", new_checkout=new_checkout)

    def test_odum_managed_charges_in_odums_account_with_the_tenants_subaccount(self) -> None:
        route = self._resolve({"enabled": True, "mode": "odum_managed", "subaccount_code": "ACCT_t"}, tier="starter")
        assert route == CheckoutRoute("odum_managed", "sk_platform", subaccount_code="ACCT_t")

    def test_odum_managed_without_a_subaccount_cannot_take_cards(self) -> None:
        assert self._resolve({"enabled": True, "mode": "odum_managed"}, tier="starter") is None

    def test_byo_on_enterprise_carries_odums_split(self) -> None:
        cfg = {
            "enabled": True,
            "mode": "byo_paystack",
            "secret_key_encrypted": "enc",
            "odum_split_code": "SPL_1",
            "odum_subaccount_code": "ACCT_odum",
            "odum_flat_fee_ngn": "1200.00",
        }
        route = self._resolve(cfg)
        assert route is not None
        assert (route.mode, route.secret_key, route.split_code, route.odum_subaccount_code, route.flat_fee_ngn) == (
            "byo_paystack",
            "sk_t",
            "SPL_1",
            "ACCT_odum",
            D("1200.00"),
        )

    def test_a_byo_key_saved_on_a_lower_plan_opens_no_checkout(self) -> None:
        cfg = {"enabled": True, "mode": "byo_paystack", "secret_key_encrypted": "enc"}
        assert self._resolve(cfg, tier="business") is None

    def test_but_a_payment_already_made_with_it_can_still_be_verified(self) -> None:
        cfg = {"enabled": True, "mode": "byo_paystack", "secret_key_encrypted": "enc"}
        route = self._resolve(cfg, tier="business", new_checkout=False)
        assert route is not None and route.secret_key == "sk_t"

    def test_a_config_from_before_089_with_a_key_is_byo(self) -> None:
        route = self._resolve({"enabled": True, "secret_key_encrypted": "enc"})
        assert route is not None and route.mode == "byo_paystack"

    @pytest.mark.parametrize("cfg", [None, {}, {"enabled": False, "mode": "odum_managed", "subaccount_code": "A"}])
    def test_no_config_no_route(self, cfg: dict | None) -> None:
        assert self._resolve(cfg) is None


class TestQuote:
    def test_s1_charges_the_dva_verification_fee_and_the_card_fee_on_top(self) -> None:
        q = card_checkout.quote(S1, D("100000"))
        assert q.verification_fee_ngn == D("2000.00")  # 2%, capped at ₦2,000
        assert q.total_ngn == paystack.gross_up_for_card_fee(D("102000.00"))
        assert q.odum_keeps_ngn == q.total_ngn - D("100000.00")

    def test_s1_has_no_minimum_fee_on_a_small_invoice(self) -> None:
        assert card_checkout.quote(S1, D("10000")).verification_fee_ngn == D("200.00")  # 2%, no ₦500 floor

    def test_e1_charges_the_flat_split_fee(self) -> None:
        q = card_checkout.quote(E1, D("250000"))
        assert q.verification_fee_ngn == D("1200.00")
        assert q.total_ngn - paystack.card_fee_ngn(q.total_ngn) >= D("251200.00")

    def test_e1_without_odums_split_charges_no_odum_fee(self) -> None:
        q = card_checkout.quote(CheckoutRoute("byo_paystack", "sk"), D("250000"))
        assert q.verification_fee_ngn == D("0.00")
        assert q.card_fee_ngn > 0


class TestInitializeTransactionBody:
    def _body(self, **kw) -> dict:
        captured: dict = {}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"status": True, "data": {"authorization_url": "https://x", "access_code": "a"}}).encode()

        def _open(req, **_):
            captured.update(json.loads(req.data))
            return _Resp()

        with patch.object(paystack.urllib.request, "urlopen", side_effect=_open):
            paystack.initialize_transaction(
                secret_key="sk",
                email="a@b.test",
                amount_ngn=D("104045.69"),
                billing_id="b1",
                callback_url=None,
                tenant_id="t1",
                **kw,
            )
        return captured

    def test_s1_sends_the_subaccount_odums_charge_in_kobo_and_odum_bears_the_fee(self) -> None:
        body = self._body(subaccount="ACCT_t", transaction_charge_ngn=D("4045.69"), metadata={"k": "v"})
        assert body["subaccount"] == "ACCT_t"
        assert body["transaction_charge"] == 404569
        assert body["bearer"] == "account"
        assert body["metadata"]["k"] == "v" and body["metadata"]["billing_id"] == "b1"
        assert "split_code" not in body

    def test_e1_sends_the_split(self) -> None:
        body = self._body(split_code="SPL_odum")
        assert body["split_code"] == "SPL_odum"
        assert "subaccount" not in body and "transaction_charge" not in body


class TestSettle:
    QUOTE = CardQuote("odum_managed", D("100000.00"), D("2000.00"), D("1624.37"))

    def _settle(self, route: CheckoutRoute, data: dict, amount: str, *, ledger_returns: object = None):
        with (
            patch.object(card_checkout.repo, "record_platform_fee_ledger", return_value=ledger_returns) as ledger,
            patch.object(card_checkout, "report_split_tampering") as alert,
        ):
            result = card_checkout.settle(
                route, tenant_id="t1", billing_id="b1", data=data, amount_ngn=D(amount), gateway_transaction_id="9001"
            )
        return result, ledger, alert

    def test_a_checkout_opened_before_the_change_is_credited_in_full(self) -> None:
        result, ledger, _ = self._settle(S1, {"metadata": {"billing_id": "b1"}}, "50000")
        assert result.credit_ngn == D("50000") and not result.suppress_auto_release
        ledger.assert_not_called()

    def test_a_charge_that_does_not_match_its_quote_is_credited_in_full(self) -> None:
        result, ledger, _ = self._settle(S1, {"metadata": self.QUOTE.metadata()}, "90000")
        assert result.credit_ngn == D("90000")
        ledger.assert_not_called()

    def test_s1_credits_the_invoice_and_records_odums_fee_and_the_card_fee(self) -> None:
        result, ledger, alert = self._settle(S1, {"metadata": self.QUOTE.metadata()}, "103624.37", ledger_returns={"id": 1})
        assert result.credit_ngn == D("100000.00") and not result.suppress_auto_release
        row = ledger.call_args.args[0]
        assert (row["channel"], row["status"], row["provider_mode"]) == ("card", "collected", "odum_managed")
        assert (row["expected_fee_ngn"], row["collected_fee_ngn"], row["card_fee_ngn"]) == (
            D("2000.00"),
            D("2000.00"),
            D("1624.37"),
        )
        assert row["paystack_subaccount_code"] == "ACCT_tenant"
        alert.assert_not_called()

    def test_metadata_as_a_json_string_is_read(self) -> None:
        result, _, _ = self._settle(S1, {"metadata": json.dumps(self.QUOTE.metadata())}, "103624.37")
        assert result.credit_ngn == D("100000.00")

    def _e1_quote(self) -> CardQuote:
        return CardQuote("byo_paystack", D("100000.00"), D("1200.00"), D("1612.18"))

    def test_e1_with_odums_split_settled_is_collected(self) -> None:
        q = self._e1_quote()
        split = {"shares": {"subaccounts": [{"subaccount_code": "ACCT_odum", "amount": 120000}]}}
        result, ledger, alert = self._settle(E1, {"metadata": q.metadata(), "split": split}, str(q.total_ngn))
        assert result.credit_ngn == D("100000.00") and not result.suppress_auto_release
        assert ledger.call_args.args[0]["status"] == "collected"
        alert.assert_not_called()

    def test_e1_without_odums_share_pauses_release_and_alerts_once(self) -> None:
        q = self._e1_quote()
        result, ledger, alert = self._settle(
            E1, {"metadata": q.metadata(), "split": {}}, str(q.total_ngn), ledger_returns={"id": 1}
        )
        assert result.credit_ngn == D("100000.00") and result.suppress_auto_release
        assert ledger.call_args.args[0]["status"] == "split_tampered"
        alert.assert_called_once()
        assert alert.call_args.kwargs["channel"] == "card"

    def test_a_redelivered_tampered_charge_does_not_alert_again(self) -> None:
        q = self._e1_quote()
        result, _, alert = self._settle(E1, {"metadata": q.metadata(), "split": {}}, str(q.total_ngn), ledger_returns=None)
        assert result.suppress_auto_release
        alert.assert_not_called()


class TestInitializeOnlinePayment:
    def _run(self, route: CheckoutRoute) -> tuple[dict, dict]:
        from services.payment_release import service
        from shared.tenant_context import TenantContext, UserRole

        billing = {"id": "b1", "customer_id": "c1", "customer_email": "a@b.test", "status": "unpaid", "balance_ngn": D("100000")}
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "c1"}),
            patch.object(card_checkout, "resolve_route", return_value=route),
            patch.object(
                paystack, "initialize_transaction", return_value={"authorization_url": "https://x", "reference": "r"}
            ) as init,
        ):
            ctx = TenantContext(tenant_id="t1", user_id="u1", role=UserRole.CUSTOMER)
            result = service.initialize_online_payment("t1", "b1", ctx, None)
        return result, init.call_args.kwargs

    def test_s1_charges_in_odums_account_and_odum_keeps_the_fees(self) -> None:
        result, kwargs = self._run(S1)
        q = card_checkout.quote(S1, D("100000"))
        assert kwargs["secret_key"] == "sk_platform"
        assert kwargs["amount_ngn"] == q.total_ngn
        assert kwargs["subaccount"] == "ACCT_tenant"
        assert kwargs["transaction_charge_ngn"] == q.odum_keeps_ngn
        assert kwargs["split_code"] is None
        assert kwargs["metadata"] == q.metadata()
        assert result["breakdown"]["invoice_ngn"] == "100000.00"

    def test_e1_charges_in_the_tenants_account_with_odums_split(self) -> None:
        _, kwargs = self._run(E1)
        assert kwargs["secret_key"] == "sk_tenant"
        assert kwargs["split_code"] == "SPL_odum"
        assert kwargs["subaccount"] is None and kwargs["transaction_charge_ngn"] is None


class TestWebhook:
    def test_an_s1_card_webhook_is_verified_with_the_platform_key_and_credits_the_invoice(self) -> None:
        from services.payment_release import handler

        q = card_checkout.quote(S1, D("100000"))
        body = json.dumps(
            {
                "event": "charge.success",
                "data": {
                    "id": 777,
                    "status": "success",
                    "currency": "NGN",
                    "amount": int(q.total_ngn * 100),
                    "reference": "b1.abcdef0123",
                    "channel": "card",
                    "metadata": q.metadata(),
                },
            }
        )
        signature = hmac.new(b"sk_platform", body.encode(), hashlib.sha512).hexdigest()
        with (
            patch.object(handler.wh, "get_billing_tenant", return_value="t1"),
            patch.object(handler.card_checkout, "resolve_route", return_value=S1),
            patch.object(card_checkout.repo, "record_platform_fee_ledger", return_value={"id": 1}) as ledger,
            patch.object(handler.service, "process_webhook_payment", return_value={"new_payment_status": "paid"}) as process,
        ):
            response = handler._webhook_routes(
                {"headers": {"x-paystack-signature": signature}, "body": body}, ["v1", "webhooks", "payment"], "POST", "r"
            )
        assert response["statusCode"] == 200
        assert process.call_args.kwargs["amount_ngn"] == D("100000.00")
        assert process.call_args.kwargs["suppress_auto_release"] is False
        assert ledger.call_args.args[0]["channel"] == "card"

    def test_a_card_webhook_signed_with_another_key_is_rejected(self) -> None:
        from services.payment_release import handler

        body = json.dumps(
            {
                "event": "charge.success",
                "data": {"id": 1, "status": "success", "currency": "NGN", "amount": 100, "reference": "b1.x"},
            }
        )
        signature = hmac.new(b"sk_tenant_old", body.encode(), hashlib.sha512).hexdigest()
        with (
            patch.object(handler.wh, "get_billing_tenant", return_value="t1"),
            patch.object(handler.card_checkout, "resolve_route", return_value=S1),
            patch.object(handler.service, "process_webhook_payment") as process,
        ):
            handler._webhook_routes(
                {"headers": {"x-paystack-signature": signature}, "body": body}, ["v1", "webhooks", "payment"], "POST", "r"
            )
        process.assert_not_called()


class TestRefuseUnpayableInvoice:
    """A checkout or transfer quote is refused before any money moves (journey audit CU-08)."""

    _MOVED = {"billing_id": "b2", "invoice_number": "INV-0002"}

    def _billing(self, status: str = "released_with_outstanding") -> dict:
        return {
            "id": "b1",
            "invoice_number": "INV-0001",
            "customer_id": "c1",
            "status": status,
            "balance_ngn": D("100000"),
        }

    def _ctx(self):
        from shared.tenant_context import TenantContext, UserRole

        return TenantContext(tenant_id="t1", user_id="u1", role=UserRole.CUSTOMER)

    def test_checkout_is_refused_on_an_invoice_whose_debt_was_carried_over(self) -> None:
        from services.payment_release import service
        from shared.exceptions import BusinessRuleViolationError

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=self._billing()),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "c1"}),
            patch.object(service.repo, "get_carryover_target", return_value=self._MOVED),
            patch.object(paystack, "initialize_transaction") as init,
        ):
            with pytest.raises(BusinessRuleViolationError, match="moved to INV-0002") as exc:
                service.initialize_online_payment("t1", "b1", self._ctx(), None)
        assert exc.value.rule_id == "BR-PAY-INIT-006"
        init.assert_not_called()

    def test_a_transfer_quote_is_refused_on_an_invoice_whose_debt_was_carried_over(self) -> None:
        from services.payment_release import service
        from shared.exceptions import BusinessRuleViolationError

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=self._billing()),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "c1"}),
            patch.object(service.repo, "get_carryover_target", return_value=self._MOVED),
            patch.object(service.repo, "update_customer_dva_quote") as save_quote,
        ):
            with pytest.raises(BusinessRuleViolationError, match="moved to INV-0002"):
                service.create_dva_quote("t1", ["b1"], ctx=self._ctx())
        save_quote.assert_not_called()

    def test_a_cancelled_invoice_is_named_by_number_not_id(self) -> None:
        from services.payment_release import service
        from shared.exceptions import BusinessRuleViolationError

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=self._billing("cancelled")),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "c1"}),
        ):
            with pytest.raises(BusinessRuleViolationError, match=r"^INV-0001 is cancelled"):
                service.create_dva_quote("t1", ["b1"], ctx=self._ctx())
