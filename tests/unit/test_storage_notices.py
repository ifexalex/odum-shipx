"""Free-storage terms, the first-charge notice and unpaid storage at pickup (journey audit Phase 3b, CU-14, JD-4).

The rules without a database: when free storage ends, how much storage is unpaid, when that stops a pickup, what the
customer's messages say, and who may allow the goods to go. ``tests/db/test_storage_notices.py`` runs them for real.
"""

import json
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest

from services.excel.export_release_note_pdf import build_meta_pairs
from services.notification import service as notification_service
from services.payment_release import handler, service
from services.payment_release.models import RecordPickupRequest, StorageOverrideRequest
from shared import storage_terms as terms_module
from shared.exceptions import BusinessRuleViolationError
from shared.notification_consent import OPERATIONAL_EVENTS
from shared.storage_terms import StorageTerms, storage_terms, unpaid_storage_ngn
from shared.tenant_context import TenantContext, UserRole

TENANT = "11111111-1111-1111-1111-111111111111"
NOTE_ID = "22222222-2222-2222-2222-222222222222"
_TERMS = StorageTerms(started_on=date(2026, 12, 1), grace_period_days=14, daily_fee_per_carton_ngn=Decimal("1500"))


class TestStorageTerms:
    def test_the_last_free_day_is_the_start_plus_the_grace_period(self):
        # The job charges when the days since the start exceed the grace period: day 14 is still free.
        assert _TERMS.free_until == date(2026, 12, 15)

    def test_the_response_and_message_carry_the_end_date_and_rate(self):
        assert _TERMS.as_response() == {
            "storage_fees_enabled": True,
            "free_storage_until": "2026-12-15",
            "storage_daily_fee_per_carton_ngn": "1500.00",
        }
        assert _TERMS.message_vars() == {"free_storage_until": "2026-12-15", "storage_daily_fee_ngn": "1,500.00"}

    @pytest.mark.parametrize(
        ("policy", "tier", "expected"),
        [
            ({"enabled": True, "grace_period_days": 10, "daily_fee_per_carton_ngn": 200}, "business", True),
            ({"enabled": False, "grace_period_days": 10, "daily_fee_per_carton_ngn": 200}, "business", False),
            ({"enabled": True, "grace_period_days": 10, "daily_fee_per_carton_ngn": 200}, "starter", False),
            ({"enabled": True, "grace_period_days": 10, "daily_fee_per_carton_ngn": 0}, "business", False),
            ({"enabled": True, "grace_period_days": "ten", "daily_fee_per_carton_ngn": 200}, "business", False),
        ],
    )
    def test_terms_only_when_storage_will_be_charged(self, policy, tier, expected):
        with (
            patch.object(terms_module, "resolve_policy_for_date", return_value=policy),
            patch.object(terms_module, "get_tenant_tier", return_value=tier),
        ):
            terms = storage_terms(TENANT, date(2026, 12, 1))
        assert (terms is not None) is expected
        if expected:
            assert terms.free_until == date(2026, 12, 11)


class TestUnpaidStorage:
    @pytest.mark.parametrize(
        ("fees", "balance", "unpaid"),
        [
            ("2000", "2000", "2000"),  # goods paid, storage not
            ("2000", "50000", "2000"),  # goods unpaid as well: all the storage is unpaid
            ("2000", "500", "500"),  # part of the storage paid
            ("2000", "0", "0"),
            ("0", "50000", "0"),  # no storage at all
            ("2000", "-100", "0"),  # overpaid
            (None, None, "0"),
        ],
    )
    def test_payments_count_against_the_goods_first(self, fees, balance, unpaid):
        assert unpaid_storage_ngn(fees, balance) == Decimal(unpaid)

    @pytest.mark.parametrize(
        ("status", "unpaid", "allowed", "blocked"),
        [
            ("partially_paid", "2000", None, True),
            ("partially_paid", "2000", "2000", False),
            ("partially_paid", "2000", "1999.99", True),  # storage charged after the allowance
            ("partially_paid", "0", None, False),
            ("released_with_outstanding", "2000", None, False),  # a credit release already let the balance go
            ("waived", "2000", None, False),
        ],
    )
    def test_unpaid_storage_stops_a_pickup_unless_allowed(self, status, unpaid, allowed, blocked):
        assert service._storage_blocks_pickup(status, Decimal(unpaid), allowed) is blocked


class TestPickupCheck:
    def _note(self, **kw):
        return {
            "id": NOTE_ID,
            "billing_id": "b-1",
            "customer_id": "c-1",
            "container_id": "k-1",
            "status": "active",
            "total_cartons": 2,
            "pickup_code_hash": "h",
            **kw,
        }

    def test_refused_before_the_pickup_code_is_checked(self):
        req = RecordPickupRequest(cartons_released=1, collected_by_name="Ada", pickup_code="000000")
        ctx = TenantContext(tenant_id=TENANT, user_id="u-1", role=UserRole.WAREHOUSE_ATTENDANT)
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=self._note()),
            patch.object(service, "_unpaid_storage", return_value=(Decimal("3000"), "paid")),
            patch.object(service, "_verify_pickup_code") as verify,
            pytest.raises(BusinessRuleViolationError) as refused,
        ):
            service.record_pickup(TENANT, NOTE_ID, req, actor_id="u-1", ctx=ctx)
        assert refused.value.rule_id == "STORAGE_FEES_OUTSTANDING"
        assert "NGN 3,000.00" in refused.value.message
        verify.assert_not_called()

    def test_an_allowance_only_for_an_active_note(self):
        ctx = TenantContext(tenant_id=TENANT, user_id="u-1", role=UserRole.NIGERIA_OFFICE_STAFF)
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=self._note(status="picked_up")),
            patch.object(service.repo, "set_storage_override") as store,
            pytest.raises(BusinessRuleViolationError) as refused,
        ):
            service.allow_pickup_with_unpaid_storage(TENANT, NOTE_ID, "Paying at the gate", actor_id="u-1", ctx=ctx)
        assert refused.value.rule_id == "RELEASE_NOTE_NOT_ACTIVE"
        store.assert_not_called()


class TestOverrideRequest:
    def test_the_reason_is_trimmed(self):
        assert StorageOverrideRequest(reason="  Paying at the gate ").reason == "Paying at the gate"

    @pytest.mark.parametrize("reason", ["", "   ", "x" * 1001])
    def test_a_blank_or_overlong_reason_is_refused(self, reason):
        with pytest.raises(ValueError):
            StorageOverrideRequest(reason=reason)


class TestOverrideRoute:
    @staticmethod
    def _call(role):
        event = {
            "requestContext": {
                "requestId": "r1",
                "http": {"method": "POST", "path": f"/v1/release-notes/{NOTE_ID}/storage-override"},
                "authorizer": {"claims": {"sub": "user-1", "custom:tenant_id": TENANT}},
                "identity": {"sourceIp": "127.0.0.1"},
            },
            "headers": {},
            "body": json.dumps({"reason": "Paying at the gate"}),
            "queryStringParameters": {},
            "pathParameters": {},
        }
        ctx = TenantContext(tenant_id=TENANT, user_id="user-1", role=role)
        with (
            patch.object(handler, "get_tenant_context", return_value=ctx),
            patch.object(service, "allow_pickup_with_unpaid_storage", return_value={"id": NOTE_ID}) as allow,
        ):
            return handler.lambda_handler(event, None), allow

    @pytest.mark.parametrize("role", [UserRole.ACCOUNTING_STAFF, UserRole.FINANCE_MANAGER, UserRole.TENANT_ADMIN])
    def test_the_nigeria_office_can_allow_it(self, role):
        response, allow = self._call(role)
        assert response["statusCode"] == 200
        assert allow.call_args.args[2] == "Paying at the gate"

    @pytest.mark.parametrize(
        "role",
        [UserRole.NIGERIA_OFFICE_STAFF, UserRole.WAREHOUSE_ATTENDANT, UserRole.CUSTOMER, UserRole.CHINA_OFFICE_STAFF],
    )
    def test_nobody_else_can(self, role):
        response, allow = self._call(role)
        assert response["statusCode"] == 403 and not allow.called


class TestCustomerMessages:
    _BRAND = {"company_name": "Acme Cargo"}

    def test_the_pickup_code_sms_states_the_free_storage_end_and_rate(self):
        data = {"reference_number": "RN-1", "pickup_code": "123456", **_TERMS.message_vars()}
        sms = notification_service.format_sms("pickup_code_issued", self._BRAND, data)
        assert sms.endswith("Free storage until 2026-12-15, then NGN 1,500.00 per carton per day.")
        zh = notification_service.format_sms("pickup_code_issued", self._BRAND, data, locale="zh")
        assert zh.endswith("免费仓储至 2026-12-15，之后每件每天 NGN 1,500.00。")

    def test_the_release_note_sms_states_them_too(self):
        data = {"reference_number": "RN-1", "carton_count": "4", **_TERMS.message_vars()}
        assert "Free storage until 2026-12-15" in notification_service.format_sms("release_note_generated", self._BRAND, data)

    def test_without_storage_fees_the_message_is_unchanged(self):
        data = {"reference_number": "RN-1", "pickup_code": "123456"}
        sms = notification_service.format_sms("pickup_code_issued", self._BRAND, data)
        assert "storage" not in sms.lower() and "{" not in sms

    def test_a_tenants_own_template_is_left_as_written(self):
        data = {"reference_number": "RN-1", "pickup_code": "1", **_TERMS.message_vars()}
        sms = notification_service.format_sms("pickup_code_issued", self._BRAND, data, template_override="Code {pickup_code}")
        assert sms == "Code 1"

    def test_the_first_charge_notice_gives_the_daily_charge_and_balance(self):
        data = {"reference_number": "RN-1", "carton_count": 4, "amount_ngn": "6,000.00", "balance_ngn": "6,000.00"}
        sms = notification_service.format_sms("storage_fees_started", self._BRAND, data)
        assert sms == (
            "Acme Cargo: Free storage for release note RN-1 has ended. Your 4 uncollected cartons now cost "
            "NGN 6,000.00 a day. Balance due: NGN 6,000.00."
        )
        assert "{" not in notification_service.format_sms("storage_fees_started", self._BRAND, data, locale="zh")

    def test_the_first_charge_notice_is_operational_and_fits_whatsapp(self):
        assert "storage_fees_started" in OPERATIONAL_EVENTS
        params = notification_service.WA_TEMPLATE_PARAMS["storage_fees_started"]
        assert len(params) + 1 <= notification_service._WA_MAX_PARAMS


class TestPrintedReleaseNote:
    def test_it_states_when_free_storage_ends(self):
        note = {"free_storage_until": date(2026, 12, 15), "storage_daily_fee_per_carton_ngn": Decimal("1500")}
        labels = dict(build_meta_pairs(note))
        assert "Free storage until" in labels
        assert "per carton per day" in labels["Free storage until"]

    def test_nothing_when_the_tenant_charges_no_storage(self):
        assert "Free storage until" not in dict(build_meta_pairs({}))
