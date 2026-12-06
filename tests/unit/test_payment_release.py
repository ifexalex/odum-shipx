"""Unit tests for services.payment_release.service — payment status, partial release."""

import json
import urllib.error
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from services.payment_release.repository import RecordedPayment
from shared.exceptions import (
    BusinessRuleViolationError,
    ResourceNotFoundError,
)
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_TOL = Decimal("0.01")


def _ctx(role: UserRole) -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id="user-1", role=role)


def _own_key_route(secret: str | None):
    """A checkout route in the tenant's own Paystack account with no ODUM split, or None (card_checkout.py)."""
    from services.payment_release.card_checkout import CheckoutRoute

    return CheckoutRoute("byo_paystack", secret) if secret else None


def _billing(**kw) -> dict:
    base = {
        "id": "billing-001",
        "tenant_id": TENANT_ID,
        "customer_id": "customer-001",
        "container_id": "container-001",
        "total_ngn": Decimal("100000.00"),
        "amount_paid_ngn": Decimal("0.00"),
        "balance_ngn": Decimal("100000.00"),
        "total_cbm": Decimal("10.00"),
        "total_cartons": 10,
        "status": "unpaid",
        "invoice_number": "INV-001",
        "customer_name": "Chinedu Okafor",
        "customer_email": "chinedu@example.com",
        "customer_phone": "08012345678",
        "container_number": "MSKU1234567",
    }
    base.update(kw)
    return base


def _recorded(billing: dict, overpayment: str = "0") -> RecordedPayment:
    """What `repo.record_payment` returns: the stored payment and the updated invoice.

    The status on `billing` is the one the database computed. The SQL that
    computes it is covered by the real-database tests in tests/db/.
    """
    return RecordedPayment(
        payment={"id": "pay-001", "created_at": None, "receipt_number": "ACME-RCT-20261114-0001"},
        billing=billing,
        overpayment_ngn=Decimal(overpayment),
    )


# ---------------------------------------------------------------------------
# Payment status transitions
# ---------------------------------------------------------------------------


class TestConfirmPayment:
    def _req(self, amount: str) -> MagicMock:
        req = MagicMock()
        req.amount_ngn = Decimal(amount)
        req.payment_method = "bank_transfer"
        req.payment_reference = "REF-001"
        req.payment_date = "2026-02-01"
        return req

    def test_exact_payment_sets_paid(self):
        from services.payment_release import service

        billing = _billing(balance_ngn=Decimal("100000"))
        updated = {**billing, "amount_paid_ngn": Decimal("100000"), "balance_ngn": Decimal("0"), "status": "paid"}

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "record_payment", return_value=_recorded(updated)),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.confirm_payment(
                TENANT_ID, "billing-001", self._req("100000"), actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
            )
            assert result["new_payment_status"] == "paid"

    def test_partial_payment_sets_partially_paid(self):
        from services.payment_release import service

        billing = _billing(balance_ngn=Decimal("100000"))
        updated = {**billing, "amount_paid_ngn": Decimal("60000"), "balance_ngn": Decimal("40000"), "status": "partially_paid"}

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "record_payment", return_value=_recorded(updated)),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.confirm_payment(
                TENANT_ID, "billing-001", self._req("60000"), actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
            )
            assert result["new_payment_status"] == "partially_paid"

    def test_overpayment_creates_refund_request(self):
        from services.payment_release import service

        billing = _billing(balance_ngn=Decimal("100000"))
        updated = {
            **billing,
            "amount_paid_ngn": Decimal("105000"),
            "balance_ngn": Decimal("-5000"),
            "status": "overpaid",
        }

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "record_payment", return_value=_recorded(updated)) as mock_record,
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.confirm_payment(
                TENANT_ID, "billing-001", self._req("105000"), actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
            )
            # The refund request is created inside record_payment's transaction
            # (covered against a real database); the service just reports the status.
            assert result["new_payment_status"] == "overpaid"
            assert mock_record.call_args.args[2] == Decimal("105000")

    def test_payment_within_tolerance_treated_as_paid(self):
        """Payment of 99999.99 on a 100000 bill is within ±0.01 tolerance → paid."""
        from services.payment_release import service

        billing = _billing(balance_ngn=Decimal("100000"))
        updated = {**billing, "balance_ngn": Decimal("0.01"), "status": "paid"}

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "record_payment", return_value=_recorded(updated)),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.confirm_payment(
                TENANT_ID, "billing-001", self._req("99999.99"), actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
            )
            assert result["new_payment_status"] == "paid"

    def test_billing_not_found_raises(self):
        from services.payment_release import service

        with patch.object(service.repo, "get_billing_by_id", return_value=None):
            with pytest.raises(ResourceNotFoundError):
                service.confirm_payment(
                    TENANT_ID, "nonexistent", self._req("100000"), actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
                )


# ---------------------------------------------------------------------------
# Generate release note
# ---------------------------------------------------------------------------


class TestGenerateReleaseNote:
    def _req(self, carton_tags=None, release_with_outstanding=False) -> MagicMock:
        req = MagicMock()
        req.billing_id = "billing-001"
        req.carton_tags = carton_tags or ["TAG-001", "TAG-002"]
        req.release_with_outstanding = release_with_outstanding
        req.approval_notes = "Approved by manager" if release_with_outstanding else None
        req.notes = ""
        # Explicitly None (not a truthy MagicMock auto-attribute) so
        # generate_release_note's `if warehouse_id else None` branch behaves
        # like a real request with no warehouse selected.
        req.warehouse_id = None
        req.packages_released = None
        return req

    def test_unpaid_billing_blocks_release(self):
        from services.payment_release import service

        billing = _billing(status="unpaid", balance_ngn=Decimal("100000"))

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_carton_tags", return_value=[]),
        ):
            with pytest.raises(BusinessRuleViolationError):
                service.generate_release_note(TENANT_ID, self._req(), actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

    def test_release_with_outstanding_flag_bypasses_payment_check(self):
        from services.payment_release import service

        billing = _billing(status="partially_paid", balance_ngn=Decimal("10000"))
        release_note = {
            "id": "note-001",
            "reference_number": "ACME-RN-001",
            "status": "active",
            "carton_tags": ["TAG-001", "TAG-002"],
            "total_cartons": 2,
            "is_partial": False,
            "created_at": None,
        }

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_carton_tags", return_value=[]),
            patch.object(service.repo, "get_default_warehouse", return_value=None),
            patch.object(service.repo, "mark_billing_released_with_outstanding"),
            patch.object(service.repo, "create_carryover_entry", return_value={"id": "co-001"}),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "get_next_release_note_seq", return_value=1),
            patch.object(service.repo, "create_release_note", return_value=release_note),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.generate_release_note(
                TENANT_ID, self._req(release_with_outstanding=True), actor_id="u", ctx=_ctx(UserRole.TENANT_ADMIN)
            )
            assert result["id"] == "note-001"

    def test_paid_billing_allows_release(self):
        from services.payment_release import service

        billing = _billing(status="paid", balance_ngn=Decimal("0"))
        release_note = {
            "id": "note-001",
            "reference_number": "ACME-RN-001",
            "status": "active",
            "carton_tags": ["TAG-001", "TAG-002"],
            "total_cartons": 2,
            "is_partial": False,
            "created_at": None,
        }

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_carton_tags", return_value=[]),
            patch.object(service.repo, "get_default_warehouse", return_value=None),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "get_next_release_note_seq", return_value=1),
            patch.object(service.repo, "create_release_note", return_value=release_note),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.generate_release_note(TENANT_ID, self._req(), actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))
            assert result["id"] == "note-001"

    def test_immediate_response_shows_customer_container_and_warehouse_without_a_second_fetch(self):
        # Ground-truth gap found live: create_release_note's RETURNING row
        # carries no joins, so customer_name/container_number/warehouse_name
        # were null on the immediate POST response even though the caller
        # just selected a warehouse — only a follow-up GET (which does join)
        # showed them. generate_release_note must backfill both from data
        # it already has in hand (billing + the resolved warehouse row).
        from services.payment_release import service

        billing = _billing(status="paid", balance_ngn=Decimal("0"))
        release_note = {
            "id": "note-001",
            "reference_number": "ACME-RN-001",
            "status": "active",
            "carton_tags": ["TAG-001", "TAG-002"],
            "total_cartons": 2,
            "is_partial": False,
            "created_at": None,
        }
        warehouse_row = {"id": "wh-001", "name": "Lagos Island", "address": "12 Marina Rd", "phone": "0700000000"}
        req = self._req()
        req.warehouse_id = "wh-001"

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_carton_tags", return_value=[]),
            patch.object(service.repo, "get_warehouse_by_id", return_value=warehouse_row),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "get_next_release_note_seq", return_value=1),
            patch.object(service.repo, "create_release_note", return_value=release_note),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.generate_release_note(TENANT_ID, req, actor_id="u", ctx=_ctx(UserRole.TENANT_ADMIN))

        assert result["customer_name"] == billing["customer_name"]
        assert result["container_number"] == billing["container_number"]
        assert result["warehouse_name"] == "Lagos Island"
        assert result["warehouse_address"] == "12 Marina Rd"
        assert result["warehouse_phone"] == "0700000000"


class TestGenerateReleaseNoteDuplicateGuard:
    """Ground-truth gap found live: create_release_note is a bare INSERT with
    no uniqueness constraint, so re-submitting the same carton_tags (or an
    over-large packages_released) against a billing that already has an
    active/picked-up release note silently created a second, fully valid
    release note authorising the same cartons for pickup a second time.
    Reproduced live against a real seeded billing before this guard existed:
    the DB write succeeded and a duplicate 'active' note was created over
    already-picked-up cartons."""

    def _req(self, carton_tags=None, packages_released=None, package_unit=None) -> MagicMock:
        req = MagicMock()
        req.billing_id = "billing-001"
        req.carton_tags = carton_tags or []
        req.packages_released = packages_released
        req.package_unit = package_unit
        req.release_with_outstanding = False
        req.approval_notes = None
        req.warehouse_id = None
        return req

    def test_rejects_carton_tags_already_on_an_active_release_note(self):
        from services.payment_release import service

        billing = _billing(status="paid", balance_ngn=Decimal("0"))

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(
                service.repo,
                "get_active_release_note_carton_tags",
                return_value=["TAG-001"],
            ),
        ):
            with pytest.raises(BusinessRuleViolationError) as exc_info:
                service.generate_release_note(
                    TENANT_ID,
                    self._req(carton_tags=["TAG-001", "TAG-002"]),
                    actor_id="u",
                    ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF),
                )
        assert exc_info.value.rule_id == "BR-RN-DUPLICATE-001"
        assert "TAG-001" in str(exc_info.value)

    def test_allows_carton_tags_with_no_overlap(self):
        from services.payment_release import service

        billing = _billing(status="paid", balance_ngn=Decimal("0"))
        release_note = {
            "id": "note-001",
            "reference_number": "ACME-RN-001",
            "status": "active",
            "carton_tags": ["TAG-002"],
            "total_cartons": 1,
            "is_partial": False,
            "created_at": None,
        }

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_carton_tags", return_value=["TAG-001"]),
            patch.object(service.repo, "get_default_warehouse", return_value=None),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "get_next_release_note_seq", return_value=1),
            patch.object(service.repo, "create_release_note", return_value=release_note),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.generate_release_note(
                TENANT_ID,
                self._req(carton_tags=["TAG-002"]),
                actor_id="u",
                ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF),
            )
        assert result["id"] == "note-001"

    def test_rejects_count_based_release_exceeding_remaining_balance(self):
        from services.payment_release import service

        billing = _billing(status="paid", balance_ngn=Decimal("0"))
        billing["total_cartons"] = 2

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_packages_released", return_value=2),
        ):
            with pytest.raises(BusinessRuleViolationError) as exc_info:
                service.generate_release_note(
                    TENANT_ID,
                    self._req(packages_released=1, package_unit="cartons"),
                    actor_id="u",
                    ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF),
                )
        assert exc_info.value.rule_id == "BR-RN-OVERRELEASE-001"

    def test_allows_count_based_release_within_remaining_balance(self):
        from services.payment_release import service

        billing = _billing(status="paid", balance_ngn=Decimal("0"))
        billing["total_cartons"] = 2
        release_note = {
            "id": "note-001",
            "reference_number": "ACME-RN-001",
            "status": "active",
            "carton_tags": [],
            "total_cartons": 1,
            "is_partial": True,
            "created_at": None,
        }

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_packages_released", return_value=1),
            patch.object(service.repo, "get_default_warehouse", return_value=None),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "get_next_release_note_seq", return_value=1),
            patch.object(service.repo, "create_release_note", return_value=release_note),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.generate_release_note(
                TENANT_ID,
                self._req(packages_released=1, package_unit="cartons"),
                actor_id="u",
                ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF),
            )
        assert result["id"] == "note-001"


# ---------------------------------------------------------------------------
# Release note reference number format
# ---------------------------------------------------------------------------


class TestReleaseNoteReferenceFormat:
    def test_reference_number_format(self):
        """Release note reference: {TENANT_SHORT}-RN-{YYYYMMDD}-{seq:04d}."""
        from datetime import date

        tenant_short = "ACME"
        today = date(2026, 3, 1)
        seq = 12

        ref = f"{tenant_short}-RN-{today.strftime('%Y%m%d')}-{seq:04d}"
        assert ref == "ACME-RN-20260301-0012"

    def test_sequence_zero_padded_to_four_digits(self):
        from datetime import date

        ref = f"TEST-RN-{date(2026, 1, 1).strftime('%Y%m%d')}-{1:04d}"
        assert ref.endswith("-0001")

        ref_large = f"TEST-RN-{date(2026, 1, 1).strftime('%Y%m%d')}-{1234:04d}"
        assert ref_large.endswith("-1234")


# ---------------------------------------------------------------------------
# Idempotency on payment confirmation
# ---------------------------------------------------------------------------


class TestPaymentConfirmIdempotency:
    def _event(self, idempotency_key: str | None = None) -> dict:
        headers = {}
        if idempotency_key is not None:
            headers["idempotency-key"] = idempotency_key

        return {
            "requestContext": {
                "requestId": "req-idem-001",
                "http": {"method": "POST", "path": "/v1/payments/billing-001/confirm"},
                "authorizer": {
                    "claims": {
                        "sub": "user-1",
                        "custom:tenant_id": TENANT_ID,
                        "cognito:groups": f"{TENANT_ID}:nigeria_office_staff",
                    }
                },
                "identity": {"sourceIp": "127.0.0.1"},
            },
            "headers": headers,
            "body": '{"amount_ngn": 100000, "payment_method": "bank_transfer", "payment_reference": "REF-001", "payment_date": "2026-02-01"}',
            "queryStringParameters": {},
            "pathParameters": {},
        }

    def _ctx(self) -> TenantContext:
        return TenantContext(tenant_id=TENANT_ID, user_id="user-1", role=UserRole.NIGERIA_OFFICE_STAFF)

    def test_cached_key_returns_cached_response_without_calling_service(self):
        from services.payment_release import handler

        cached_response = {"statusCode": 201, "body": '{"payment_id":"pay-cached"}'}

        with (
            patch("services.payment_release.handler.get_tenant_context", return_value=self._ctx()),
            patch("services.payment_release.handler.check_idempotency", return_value=cached_response) as mock_check,
            patch("services.payment_release.handler.service") as mock_service,
            patch("services.payment_release.handler.store_idempotency"),
            patch("services.payment_release.handler.record_usage"),
        ):
            result = handler.lambda_handler(self._event("idem-key-001"), None)

        mock_check.assert_called_once()
        assert mock_check.call_args[0] == ("idem-key-001", TENANT_ID)
        assert mock_check.call_args.kwargs["actor_id"] == "user-1"
        assert mock_check.call_args.kwargs["method"] == "POST"
        assert mock_check.call_args.kwargs["path"] == "/v1/payments/billing-001/confirm"
        mock_service.confirm_payment.assert_not_called()
        assert result == cached_response

    def test_new_key_calls_service_then_stores(self):
        from services.payment_release import handler

        service_result = {
            "payment_id": "pay-001",
            "billing_id": "billing-001",
            "amount_ngn": Decimal("100000"),
            "new_payment_status": "paid",
            "outstanding_ngn": Decimal("0"),
            "release_note_available": True,
            "confirmed_at": None,
        }

        with (
            patch("services.payment_release.handler.get_tenant_context", return_value=self._ctx()),
            patch("services.payment_release.handler.check_idempotency", return_value=None),
            patch("services.payment_release.handler.service") as mock_service,
            patch("services.payment_release.handler.store_idempotency") as mock_store,
            patch("services.payment_release.handler.record_usage"),
        ):
            mock_service.confirm_payment.return_value = service_result
            handler.lambda_handler(self._event("idem-key-002"), None)

        mock_service.confirm_payment.assert_called_once()
        mock_store.assert_called_once()
        stored_key_arg = mock_store.call_args[0][0]
        assert stored_key_arg == "idem-key-002"

    def test_missing_key_calls_service_without_storing(self):
        from services.payment_release import handler

        service_result = {
            "payment_id": "pay-001",
            "billing_id": "billing-001",
            "amount_ngn": Decimal("100000"),
            "new_payment_status": "paid",
            "outstanding_ngn": Decimal("0"),
            "release_note_available": True,
            "confirmed_at": None,
        }

        with (
            patch("services.payment_release.handler.get_tenant_context", return_value=self._ctx()),
            patch("services.payment_release.handler.check_idempotency", return_value=None),
            patch("services.payment_release.handler.service") as mock_service,
            patch("services.payment_release.handler.store_idempotency") as mock_store,
            patch("services.payment_release.handler.record_usage"),
        ):
            mock_service.confirm_payment.return_value = service_result
            handler.lambda_handler(self._event(idempotency_key=None), None)

        mock_service.confirm_payment.assert_called_once()
        mock_store.assert_not_called()


# ---------------------------------------------------------------------------
# Webhook payment processing (service layer)
# ---------------------------------------------------------------------------


class TestWebhookPayment:
    def _billing(self, **kw) -> dict:
        return _billing(**kw)

    def test_first_delivery_processes_and_publishes(self):
        from services.payment_release import service

        billing = self._billing(status="unpaid", balance_ngn=Decimal("100000"))
        updated = {**billing, "amount_paid_ngn": Decimal("100000"), "balance_ngn": Decimal("0"), "status": "paid"}

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch("services.payment_release.webhook.validate_billing_for_webhook"),
            patch.object(service.repo, "record_payment", return_value=_recorded(updated)) as mock_record,
            patch("services.payment_release.service.publish_event") as mock_publish,
        ):
            result = service.process_webhook_payment(
                tenant_id=TENANT_ID,
                billing_id="billing-001",
                amount_ngn=Decimal("100000"),
                payment_method="paystack",
                payment_reference="REF-WH-001",
                gateway_transaction_id="gw-tx-001",
            )

        assert result is not None
        assert result["new_payment_status"] == "paid"
        assert mock_record.call_args.kwargs["gateway_transaction_id"] == "gw-tx-001"
        mock_publish.assert_called_once()

    def test_duplicate_delivery_returns_none(self):
        """record_payment returning None signals a duplicate delivery — service returns None."""
        from services.payment_release import service

        billing = self._billing(status="unpaid", balance_ngn=Decimal("100000"))

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch("services.payment_release.webhook.validate_billing_for_webhook"),
            patch.object(service.repo, "record_payment", return_value=None),
            patch("services.payment_release.service.publish_event") as mock_publish,
        ):
            result = service.process_webhook_payment(
                tenant_id=TENANT_ID,
                billing_id="billing-001",
                amount_ngn=Decimal("100000"),
                payment_method="paystack",
                payment_reference="REF-WH-001",
                gateway_transaction_id="gw-tx-001",
            )

        assert result is None
        mock_publish.assert_not_called()

    def test_cancelled_billing_raises(self):
        from services.payment_release import service

        billing = self._billing(status="cancelled")

        with patch.object(service.repo, "get_billing_by_id", return_value=billing):
            with pytest.raises(BusinessRuleViolationError):
                service.process_webhook_payment(
                    tenant_id=TENANT_ID,
                    billing_id="billing-001",
                    amount_ngn=Decimal("50000"),
                    payment_method="flutterwave",
                    payment_reference="REF-WH-002",
                    gateway_transaction_id="gw-tx-002",
                )


# ---------------------------------------------------------------------------
# B12 — POST /v1/payments/{billing-id}/initialize (customer Paystack checkout)
# ---------------------------------------------------------------------------


class TestInitializeOnlinePayment:
    def _billing(self, **kw) -> dict:
        base = {
            "id": "billing-001",
            "tenant_id": TENANT_ID,
            "customer_id": "customer-001",
            "customer_email": "ngozi@example.com",
            "status": "unpaid",
            "total_ngn": Decimal("100000"),
            "amount_paid_ngn": Decimal("0"),
            "balance_ngn": Decimal("50656.00"),
        }
        base.update(kw)
        return base

    def _ctx(self):
        return TenantContext(tenant_id=TENANT_ID, user_id="cust-user-1", role=UserRole.CUSTOMER)

    def _run(
        self,
        billing=None,
        customer=None,
        callback="https://app.shipx.test/cb",
        init_result=None,
        paystack_secret="sk_test_tenant_own_key",
    ):
        from services.payment_release import service

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing or self._billing()),
            patch.object(
                service.repo,
                "get_customer_by_user_id",
                return_value=customer if customer is not None else {"id": "customer-001"},
            ),
            patch("services.payment_release.card_checkout.resolve_route", return_value=_own_key_route(paystack_secret)),
            patch(
                "services.payment_release.paystack.initialize_transaction",
                return_value=init_result
                or {
                    "authorization_url": "https://checkout.paystack.com/x",
                    "reference": "r",
                    "access_code": "a",
                    "amount_ngn": "50656.00",
                },
            ) as mock_init,
        ):
            result = service.initialize_online_payment(TENANT_ID, "billing-001", self._ctx(), callback)
            return result, mock_init

    def test_initializes_with_outstanding_balance_and_customer_email(self):
        result, mock_init = self._run()
        assert result["authorization_url"].startswith("https://checkout.paystack.com/")
        kwargs = mock_init.call_args.kwargs
        assert kwargs["email"] == "ngozi@example.com"
        # The card fee is on top (card_checkout.py): Paystack's 1.5% + ₦100 grossed up; no ODUM split, so no ODUM fee.
        assert kwargs["amount_ngn"] == Decimal("51528.93")
        assert result["breakdown"] == {
            "invoice_ngn": "50656.00",
            "verification_fee_ngn": "0.00",
            "card_fee_ngn": "872.93",
            "total_ngn": "51528.93",
        }
        assert kwargs["billing_id"] == "billing-001"
        # The resolved route's key is passed through, never read from an env var inside paystack.py.
        assert kwargs["secret_key"] == "sk_test_tenant_own_key"

    def test_rejects_when_tenant_has_no_paystack_configured(self):
        """Ground-truth multi-tenant fix: no platform-wide fallback key —
        a tenant who hasn't connected their own Paystack account gets a
        clear error, not a silent charge to someone else's account."""
        from shared.exceptions import BusinessRuleViolationError

        with pytest.raises(BusinessRuleViolationError) as exc_info:
            self._run(paystack_secret=None)
        assert exc_info.value.rule_id == "PAYMENT_GATEWAY_NOT_CONFIGURED"

    def test_rejects_when_caller_is_not_the_billing_owner(self):
        from shared.exceptions import InsufficientPermissionsError

        with pytest.raises(InsufficientPermissionsError):
            self._run(customer={"id": "customer-somebody-else"})

    def test_rejects_when_nothing_outstanding(self):
        from shared.exceptions import BusinessRuleViolationError

        with pytest.raises(BusinessRuleViolationError):
            self._run(billing=self._billing(balance_ngn=Decimal("0")))

    def test_rejects_cancelled_billing(self):
        from shared.exceptions import BusinessRuleViolationError

        with pytest.raises(BusinessRuleViolationError):
            self._run(billing=self._billing(status="cancelled"))

    def test_rejects_missing_customer_email(self):
        from shared.exceptions import BusinessRuleViolationError

        with pytest.raises(BusinessRuleViolationError):
            self._run(billing=self._billing(customer_email=None))

    def test_rejects_non_http_callback(self):
        from shared.exceptions import BusinessRuleViolationError

        with pytest.raises(BusinessRuleViolationError):
            self._run(callback="javascript:alert(1)")

    def test_reference_format_is_retry_safe(self):
        from services.payment_release import paystack

        ref = paystack.build_reference("billing-001")
        assert ref.startswith("billing-001.")
        assert ref != paystack.build_reference("billing-001")  # unique per attempt


class TestVerifyTransaction:
    """paystack.verify_transaction — the raw HTTP call to Paystack's
    GET /transaction/verify/:reference, mocked at urllib.request.urlopen
    exactly like shared/fx_rate.py's fetch_bybit_ngn_rate tests."""

    def _urlopen_returning(self, body: bytes) -> MagicMock:
        resp = MagicMock()
        resp.read.return_value = body
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        return resp

    def test_returns_the_data_object_on_success(self):
        from services.payment_release import paystack

        body = json.dumps({"status": True, "data": {"status": "success", "amount": 10000000, "id": "gw-tx-1"}}).encode()
        with patch("urllib.request.urlopen", return_value=self._urlopen_returning(body)) as mock_urlopen:
            data = paystack.verify_transaction("sk_test_x", "billing-001.abc")

        assert data == {"status": "success", "amount": 10000000, "id": "gw-tx-1"}
        request = mock_urlopen.call_args[0][0]
        assert request.full_url == "https://api.paystack.co/transaction/verify/billing-001.abc"
        assert request.get_header("Authorization") == "Bearer sk_test_x"

    def test_url_encodes_the_reference(self):
        from services.payment_release import paystack

        body = json.dumps({"status": True, "data": {"status": "success"}}).encode()
        with patch("urllib.request.urlopen", return_value=self._urlopen_returning(body)) as mock_urlopen:
            paystack.verify_transaction("sk_test_x", "billing-001.abc/def")

        request = mock_urlopen.call_args[0][0]
        assert request.full_url == "https://api.paystack.co/transaction/verify/billing-001.abc%2Fdef"

    def test_http_error_raises_external_service_error(self):
        from services.payment_release import paystack
        from shared.exceptions import ExternalServiceError

        err = urllib.error.HTTPError(url="", code=404, msg="Not Found", hdrs=None, fp=None)
        err.read = lambda: b"not found"
        with patch("urllib.request.urlopen", side_effect=err):
            with pytest.raises(ExternalServiceError):
                paystack.verify_transaction("sk_test_x", "billing-001.abc")

    def test_network_unreachable_raises_external_service_error(self):
        from services.payment_release import paystack
        from shared.exceptions import ExternalServiceError

        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timed out")):
            with pytest.raises(ExternalServiceError):
                paystack.verify_transaction("sk_test_x", "billing-001.abc")

    def test_status_false_raises_external_service_error(self):
        from services.payment_release import paystack
        from shared.exceptions import ExternalServiceError

        body = json.dumps({"status": False, "message": "Transaction reference not found"}).encode()
        with patch("urllib.request.urlopen", return_value=self._urlopen_returning(body)):
            with pytest.raises(ExternalServiceError):
                paystack.verify_transaction("sk_test_x", "unknown-ref")


# ---------------------------------------------------------------------------
# Ground-truth gap: webhook alone never reconciled an online payment when
# Paystack can't reach the callback (always true in local dev; possible in
# prod too) — POST /v1/payments/{billing-id}/verify closes the loop directly.
# ---------------------------------------------------------------------------


class TestConfirmOnlinePayment:
    def _billing(self, **kw) -> dict:
        base = {
            "id": "billing-001",
            "tenant_id": TENANT_ID,
            "customer_id": "customer-001",
            "status": "unpaid",
            "total_ngn": Decimal("100000"),
            "amount_paid_ngn": Decimal("0"),
            "balance_ngn": Decimal("100000"),
        }
        base.update(kw)
        return base

    def _ctx(self):
        return TenantContext(tenant_id=TENANT_ID, user_id="cust-user-1", role=UserRole.CUSTOMER)

    def test_verified_success_reconciles_via_the_shared_webhook_path(self):
        from services.payment_release import service

        billing = self._billing()
        reference = "billing-001.abc123"
        confirm_result = {
            "payment_id": "pay-001",
            "billing_id": "billing-001",
            "amount_ngn": Decimal("100000"),
            "new_payment_status": "paid",
            "outstanding_ngn": Decimal("0"),
            "release_note_available": True,
        }

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch("services.payment_release.card_checkout.resolve_route", return_value=_own_key_route("sk_test_x")),
            patch(
                "services.payment_release.paystack.verify_transaction",
                return_value={
                    "status": "success",
                    "amount": 10000000,
                    "currency": "NGN",
                    "id": "gw-tx-999",
                    "reference": reference,
                },
            ) as mock_verify,
            patch.object(service, "process_webhook_payment", return_value=confirm_result) as mock_confirm,
        ):
            result = service.confirm_online_payment(TENANT_ID, "billing-001", reference, self._ctx())

        mock_verify.assert_called_once_with("sk_test_x", reference)
        mock_confirm.assert_called_once()
        kwargs = mock_confirm.call_args.kwargs
        assert kwargs["amount_ngn"] == Decimal("100000")  # 10,000,000 kobo -> NGN
        assert kwargs["gateway_transaction_id"] == "gw-tx-999"
        assert kwargs["payment_method"] == "paystack"
        assert result["gateway_status"] == "success"
        assert result["new_payment_status"] == "paid"

    @pytest.mark.parametrize(
        "charge",
        [
            {"amount": 10000000, "currency": "USD"},
            {"amount": 10000000},  # no currency at all
            {"amount": 0, "currency": "NGN"},
        ],
    )
    def test_a_successful_charge_that_is_not_a_positive_naira_amount_is_not_applied(self, charge):
        """Audit BE-08: the verify path reads the amount the same way the webhook does."""
        from services.payment_release import service

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=self._billing()),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch("services.payment_release.card_checkout.resolve_route", return_value=_own_key_route("sk_test_x")),
            patch(
                "services.payment_release.paystack.verify_transaction",
                return_value={"status": "success", "id": "gw-tx-999", **charge},
            ),
            patch.object(service, "process_webhook_payment") as mock_confirm,
        ):
            with pytest.raises(BusinessRuleViolationError) as raised:
                service.confirm_online_payment(TENANT_ID, "billing-001", "billing-001.abc123", self._ctx())

        mock_confirm.assert_not_called()
        assert raised.value.rule_id == "BR-PAY-VERIFY-002"

    def test_already_reconciled_by_a_webhook_is_not_an_error(self):
        """process_webhook_payment returns None on a duplicate — the webhook
        (or an earlier call to this same endpoint) already got there first.
        Must still report success, re-reading current billing state."""
        from services.payment_release import service

        billing = self._billing()
        current = self._billing(status="paid", amount_paid_ngn=Decimal("100000"), balance_ngn=Decimal("0"))

        with (
            patch.object(service.repo, "get_billing_by_id", side_effect=[billing, current]),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch("services.payment_release.card_checkout.resolve_route", return_value=_own_key_route("sk_test_x")),
            patch(
                "services.payment_release.paystack.verify_transaction",
                return_value={"status": "success", "amount": 10000000, "currency": "NGN", "id": "gw-tx-999"},
            ),
            patch.object(service, "process_webhook_payment", return_value=None),
        ):
            result = service.confirm_online_payment(TENANT_ID, "billing-001", "billing-001.abc123", self._ctx())

        assert result["gateway_status"] == "success"
        assert result["new_payment_status"] == "paid"
        assert result["outstanding_ngn"] == Decimal("0")

    def test_not_yet_successful_on_paystacks_side_is_reported_not_raised(self):
        from services.payment_release import service

        billing = self._billing()

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch("services.payment_release.card_checkout.resolve_route", return_value=_own_key_route("sk_test_x")),
            patch("services.payment_release.paystack.verify_transaction", return_value={"status": "abandoned"}),
            patch.object(service, "process_webhook_payment") as mock_confirm,
        ):
            result = service.confirm_online_payment(TENANT_ID, "billing-001", "billing-001.abc123", self._ctx())

        mock_confirm.assert_not_called()
        assert result["gateway_status"] == "abandoned"
        assert result["new_payment_status"] == "unpaid"

    def test_rejects_a_reference_that_belongs_to_a_different_billing(self):
        from services.payment_release import service

        billing = self._billing()
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
        ):
            with pytest.raises(BusinessRuleViolationError) as exc_info:
                service.confirm_online_payment(TENANT_ID, "billing-001", "some-other-billing.abc123", self._ctx())
        assert exc_info.value.rule_id == "BR-PAY-VERIFY-001"

    def test_rejects_when_caller_is_not_the_billing_owner(self):
        from services.payment_release import service
        from shared.exceptions import ResourceNotFoundError

        billing = self._billing()
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "somebody-else"}),
        ):
            with pytest.raises(ResourceNotFoundError):
                service.confirm_online_payment(TENANT_ID, "billing-001", "billing-001.abc123", self._ctx())

    def test_rejects_when_tenant_has_no_paystack_configured(self):
        from services.payment_release import service

        billing = self._billing()
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch("services.payment_release.card_checkout.resolve_route", return_value=_own_key_route(None)),
        ):
            with pytest.raises(BusinessRuleViolationError) as exc_info:
                service.confirm_online_payment(TENANT_ID, "billing-001", "billing-001.abc123", self._ctx())
        assert exc_info.value.rule_id == "PAYMENT_GATEWAY_NOT_CONFIGURED"


# ---------------------------------------------------------------------------
# Release-note list wire shape + reference lookup (P2-2 audit fixes)
# ---------------------------------------------------------------------------


class TestListReleaseNotes:
    def _row(self, **kw) -> dict:
        base = {
            "id": "rn-1",
            "reference_number": "RN-20260716-001",
            "customer_name": "Ngozi Okonkwo",
            "container_number": "MSCU1234567",
            "total_cartons": 4,
            "is_partial": False,
            "carton_tags": ["SHX-1"],
            "status": "active",
            "payment_status": "paid",
            "billing_total_cartons": 4,
            "created_at": "2026-07-16T08:00:00Z",
            "updated_at": "2026-07-16T08:00:00Z",
            "valid_until": None,
            "parent_release_note_id": None,
        }
        base.update(kw)
        return base

    def test_list_rows_use_detail_wire_shape(self):
        """Raw DB columns must be mapped: carton_count / authorized_at / is_partial_release."""
        from services.payment_release import service

        with patch.object(service.repo, "list_release_notes", return_value=([self._row()], None, False)):
            page, _, _ = service.list_release_notes(TENANT_ID, {}, 50, None, _ctx(UserRole.NIGERIA_OFFICE_STAFF))

        note = page[0]
        assert note["carton_count"] == 4
        assert note["authorized_at"] == "2026-07-16T08:00:00Z"
        assert note["is_partial_release"] is False
        assert note["payment_status"] == "paid"
        assert note["total_cartons_for_customer"] == 4
        # Raw column names must not leak
        assert "total_cartons" not in note
        assert "is_partial" not in note

    def test_reference_filter_passed_to_repo(self):
        from services.payment_release import service

        with patch.object(service.repo, "list_release_notes", return_value=([], None, False)) as mock_list:
            service.list_release_notes(
                TENANT_ID,
                {"reference": "RN-20260716-001"},
                50,
                None,
                _ctx(UserRole.NIGERIA_OFFICE_STAFF),
            )

        assert mock_list.call_args[0][1] == {"reference": "RN-20260716-001"}


# ---------------------------------------------------------------------------
# Payment claims — customer-submitted "I've made this payment" + evidence
# ---------------------------------------------------------------------------


def _claim(**kw) -> dict:
    base = {
        "id": "claim-001",
        "tenant_id": TENANT_ID,
        "billing_id": "billing-001",
        "customer_id": "customer-001",
        "amount_ngn": Decimal("50000.00"),
        "evidence_file_key": f"{TENANT_ID}/payment-claims/billing-001/receipt.jpg",
        "evidence_file_name": "receipt.jpg",
        "status": "pending",
    }
    base.update(kw)
    return base


class TestSubmitPaymentClaim:
    @pytest.fixture(autouse=True)
    def _stored_upload_within_limit(self):
        """The stored file's size is checked where it is used (shared.uploads.check_stored_size); stub it here."""
        with patch("shared.uploads.check_stored_size", return_value=1024):
            yield

    def _req(self) -> MagicMock:
        req = MagicMock()
        req.amount_ngn = Decimal("50000.00")
        req.evidence_file_key = f"{TENANT_ID}/payment-claims/billing-001/receipt.jpg"
        req.evidence_file_name = "receipt.jpg"
        req.customer_note = "Sent via bank app"
        return req

    def test_customer_submits_claim_against_own_billing(self):
        from services.payment_release import service

        billing = _billing(status="unpaid")
        customer = {"id": "customer-001"}

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value=customer),
            patch.object(service.repo, "create_payment_claim", return_value=_claim()) as mock_create,
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.submit_payment_claim(
                TENANT_ID, "billing-001", self._req(), actor_id="user-1", ctx=_ctx(UserRole.CUSTOMER)
            )

        assert result["status"] == "pending"
        mock_create.assert_called_once()

    def test_submitting_notifies_staff(self):
        """Ground-truth follow-up to the payment-claim-rejection notification
        bug: staff previously had no way to even know a claim was pending
        review, in-app, beyond navigating to the list. New payment claims
        now feed the TopBar bell for nigeria_office_staff and tenant_admin."""
        from services.payment_release import service

        billing = _billing(status="unpaid")
        customer = {"id": "customer-001"}

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value=customer),
            patch.object(service.repo, "create_payment_claim", return_value=_claim()),
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.notify_staff") as mock_notify,
        ):
            service.submit_payment_claim(TENANT_ID, "billing-001", self._req(), actor_id="user-1", ctx=_ctx(UserRole.CUSTOMER))

        assert mock_notify.call_count == 2
        roles = {c.kwargs["target_role"] for c in mock_notify.call_args_list}
        assert roles == {"nigeria_office_staff", "tenant_admin"}
        assert all(c.kwargs["event_type"] == "payment_claim_submitted" for c in mock_notify.call_args_list)

    def test_notification_identifies_the_customer_and_payment_source(self):
        """Direct user report: they submitted a payment but "on the staff's
        notification, it did not tell the staff the customer who submitted
        the payment" — staff had to open the claim just to see whose payment
        it was. The title now names the customer; the body carries the
        amount, invoice, container, and phone so staff can record the
        payment without opening anything first."""
        from services.payment_release import service

        billing = _billing(
            status="unpaid",
            customer_name="Chinedu Okafor",
            customer_phone="08012345678",
            container_number="MSKU1234567",
            invoice_number="INV-2026-00123",
        )
        customer = {"id": "customer-001"}

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value=customer),
            patch.object(service.repo, "create_payment_claim", return_value=_claim(amount_ngn=Decimal("50000.00"))),
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.notify_staff") as mock_notify,
        ):
            service.submit_payment_claim(TENANT_ID, "billing-001", self._req(), actor_id="user-1", ctx=_ctx(UserRole.CUSTOMER))

        for call in mock_notify.call_args_list:
            assert call.kwargs["title"] == "New payment claim — Chinedu Okafor"
            body = call.kwargs["body"]
            assert "NGN 50000.00" in body
            assert "Invoice INV-2026-00123" in body
            assert "Container MSKU1234567" in body
            assert "08012345678" in body

    def test_notification_omits_missing_container_and_phone(self):
        """A billing record with no linked container (e.g. an air-freight or
        misc-charge invoice) or a customer with no phone on file must not
        render a literal "None" into the notification body."""
        from services.payment_release import service

        billing = _billing(
            status="unpaid",
            customer_name="Ada Nwosu",
            customer_phone=None,
            container_number=None,
        )
        customer = {"id": "customer-001"}

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value=customer),
            patch.object(service.repo, "create_payment_claim", return_value=_claim()),
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.notify_staff") as mock_notify,
        ):
            service.submit_payment_claim(TENANT_ID, "billing-001", self._req(), actor_id="user-1", ctx=_ctx(UserRole.CUSTOMER))

        for call in mock_notify.call_args_list:
            assert "None" not in call.kwargs["body"]
            assert "Container" not in call.kwargs["body"]

    def test_notification_falls_back_when_customer_name_is_missing(self):
        """A billing record whose customer join comes back empty (deleted/
        anonymised customer) must still produce a sane title, not "New
        payment claim — None"."""
        from services.payment_release import service

        billing = _billing(status="unpaid", customer_name=None)
        customer = {"id": "customer-001"}

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value=customer),
            patch.object(service.repo, "create_payment_claim", return_value=_claim()),
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.notify_staff") as mock_notify,
        ):
            service.submit_payment_claim(TENANT_ID, "billing-001", self._req(), actor_id="user-1", ctx=_ctx(UserRole.CUSTOMER))

        for call in mock_notify.call_args_list:
            assert call.kwargs["title"] == "New payment claim — A customer"

    def test_customer_cannot_submit_against_another_customers_billing(self):
        """Without this check, a customer could claim payment against any
        billing record in the tenant by guessing/enumerating billing ids."""
        from services.payment_release import service

        billing = _billing(customer_id="someone-elses-customer-id")
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch.object(service.repo, "create_payment_claim") as mock_create,
        ):
            with pytest.raises(ResourceNotFoundError):
                service.submit_payment_claim(
                    TENANT_ID, "billing-001", self._req(), actor_id="user-1", ctx=_ctx(UserRole.CUSTOMER)
                )
        mock_create.assert_not_called()

    def test_cannot_submit_against_a_fully_paid_billing(self):
        from services.payment_release import service

        billing = _billing(status="paid")
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch.object(service.repo, "create_payment_claim") as mock_create,
        ):
            with pytest.raises(BusinessRuleViolationError):
                service.submit_payment_claim(
                    TENANT_ID, "billing-001", self._req(), actor_id="user-1", ctx=_ctx(UserRole.CUSTOMER)
                )
        mock_create.assert_not_called()

    def test_second_pending_claim_rejected_as_business_rule_not_500(self):
        """create_payment_claim returns None when
        idx_payment_claim_one_pending_per_billing already has a row — must
        surface as a clear 422, not a raw unique-violation crash."""
        from services.payment_release import service

        billing = _billing(status="unpaid")
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch.object(service.repo, "create_payment_claim", return_value=None),
        ):
            with pytest.raises(BusinessRuleViolationError):
                service.submit_payment_claim(
                    TENANT_ID, "billing-001", self._req(), actor_id="user-1", ctx=_ctx(UserRole.CUSTOMER)
                )


class TestListPaymentClaims:
    def test_customer_can_list_own_billing_claims(self):
        from services.payment_release import service

        billing = _billing()
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch.object(service.repo, "list_payment_claims_for_billing", return_value=[_claim()]),
        ):
            result = service.list_payment_claims(TENANT_ID, "billing-001", _ctx(UserRole.CUSTOMER))
        assert len(result) == 1

    def test_customer_cannot_list_another_customers_claims(self):
        from services.payment_release import service

        billing = _billing(customer_id="someone-elses-customer-id")
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
        ):
            with pytest.raises(ResourceNotFoundError):
                service.list_payment_claims(TENANT_ID, "billing-001", _ctx(UserRole.CUSTOMER))

    def test_staff_can_list_any_billing_claims(self):
        from services.payment_release import service

        billing = _billing(customer_id="some-customer-id")
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "list_payment_claims_for_billing", return_value=[_claim()]),
        ):
            result = service.list_payment_claims(TENANT_ID, "billing-001", _ctx(UserRole.NIGERIA_OFFICE_STAFF))
        assert len(result) == 1


class TestConfirmPaymentClaim:
    def test_confirming_creates_the_real_payment_record(self):
        """Confirming a claim must go through confirm_payment() — the actual
        source of truth for billing totals — not mutate billing directly."""
        from services.payment_release import service

        claim = _claim()
        billing = _billing(total_ngn=Decimal("50000"), balance_ngn=Decimal("50000"))
        updated_billing = {**billing, "amount_paid_ngn": Decimal("50000"), "balance_ngn": Decimal("0"), "status": "paid"}

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "record_payment", return_value=_recorded(updated_billing)),
            patch.object(
                service.repo, "update_payment_claim_status", return_value={**claim, "status": "confirmed"}
            ) as mock_update,
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.confirm_payment_claim(
                TENANT_ID, "claim-001", actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
            )

        assert result["new_payment_status"] == "paid"
        # The claim is linked back to the payment record it created.
        assert mock_update.call_args.kwargs["payment_record_id"] == "pay-001"

    def test_confirming_notifies_the_customer(self):
        """Ground-truth gap found live, reported by the user: a staff account
        rejected a claim and "no notification was showing" — reject/confirm
        fired an unrouted EventBridge event only, never enqueue_notifications,
        so the customer was never actually told either way."""
        from services.payment_release import service

        claim = _claim()
        billing = _billing(total_ngn=Decimal("50000"), balance_ngn=Decimal("50000"))
        updated_billing = {**billing, "amount_paid_ngn": Decimal("50000"), "balance_ngn": Decimal("0"), "status": "paid"}
        contact = {
            "id": "customer-001",
            "name": "Ngozi",
            "phone": "+2348012345678",
            "email": "n@x.com",
            "whatsapp": None,
            "locale": "en",
        }

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "record_payment", return_value=_recorded(updated_billing)),
            patch.object(service.repo, "update_payment_claim_status", return_value={**claim, "status": "confirmed"}),
            patch.object(service.repo, "get_customer_contact", return_value=contact) as mock_contact,
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.enqueue_notifications") as mock_notify,
        ):
            service.confirm_payment_claim(TENANT_ID, "claim-001", actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        mock_contact.assert_called_once_with(TENANT_ID, "customer-001")
        mock_notify.assert_called_once()
        assert mock_notify.call_args.kwargs["event_type"] == "payment_claim_confirmed"
        assert mock_notify.call_args.kwargs["recipient"]["phone"] == "+2348012345678"
        assert mock_notify.call_args.kwargs["customer_id"] == "customer-001"

    def test_confirming_also_notifies_the_customer_in_app_when_they_have_a_portal_account(self):
        """Ground-truth follow-up, reported live by the user: they rejected a
        real payment claim and "did not see the notification when I logged
        in as [the customer]" — SMS/WhatsApp/email can each fail for reasons
        entirely outside this app, and the customer portal itself showed
        nothing at all until they happened to open that one billing page."""
        from services.payment_release import service

        claim = _claim()
        billing = _billing(total_ngn=Decimal("50000"), balance_ngn=Decimal("50000"))
        updated_billing = {**billing, "amount_paid_ngn": Decimal("50000"), "balance_ngn": Decimal("0"), "status": "paid"}
        contact = {
            "id": "customer-001",
            "user_id": "portal-user-001",
            "name": "Ngozi",
            "phone": "+2348012345678",
            "email": "n@x.com",
            "whatsapp": None,
            "locale": "en",
        }

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "record_payment", return_value=_recorded(updated_billing)),
            patch.object(service.repo, "update_payment_claim_status", return_value={**claim, "status": "confirmed"}),
            patch.object(service.repo, "get_customer_contact", return_value=contact),
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.enqueue_notifications"),
            patch("services.payment_release.service.notify_staff") as mock_notify_staff,
        ):
            service.confirm_payment_claim(TENANT_ID, "claim-001", actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        mock_notify_staff.assert_called_once()
        assert mock_notify_staff.call_args.kwargs["target_user_id"] == "portal-user-001"
        assert mock_notify_staff.call_args.kwargs["event_type"] == "payment_claim_confirmed"
        assert (
            "target_role" not in mock_notify_staff.call_args.kwargs
            or mock_notify_staff.call_args.kwargs.get("target_role") is None
        )

    def test_rejecting_also_notifies_the_customer_in_app_with_the_reason(self):
        from services.payment_release import service

        claim = _claim()
        rejected = {**claim, "status": "rejected", "rejection_reason": "we did not receive your payment"}
        req = MagicMock()
        req.reason = "we did not receive your payment"
        contact = {
            "id": "customer-001",
            "user_id": "portal-user-001",
            "name": "Ngozi",
            "phone": "+2348012345678",
            "email": "n@x.com",
            "whatsapp": None,
            "locale": "en",
        }

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "update_payment_claim_status", return_value=rejected),
            patch.object(service.repo, "get_customer_contact", return_value=contact),
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.enqueue_notifications"),
            patch("services.payment_release.service.notify_staff") as mock_notify_staff,
        ):
            service.reject_payment_claim(TENANT_ID, "claim-001", req, actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        mock_notify_staff.assert_called_once()
        assert mock_notify_staff.call_args.kwargs["target_user_id"] == "portal-user-001"
        assert "we did not receive your payment" in mock_notify_staff.call_args.kwargs["body"]

    def test_no_in_app_notification_for_a_customer_with_no_portal_account(self):
        from services.payment_release import service

        claim = _claim()
        rejected = {**claim, "status": "rejected"}
        req = MagicMock()
        req.reason = "no evidence"
        contact = {
            "id": "customer-001",
            "user_id": None,
            "name": "Ngozi",
            "phone": "+2348012345678",
            "email": "n@x.com",
            "whatsapp": None,
            "locale": "en",
        }

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "update_payment_claim_status", return_value=rejected),
            patch.object(service.repo, "get_customer_contact", return_value=contact),
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.enqueue_notifications"),
            patch("services.payment_release.service.notify_staff") as mock_notify_staff,
        ):
            service.reject_payment_claim(TENANT_ID, "claim-001", req, actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        mock_notify_staff.assert_not_called()

    def test_a_notification_failure_does_not_fail_the_confirm(self):
        from services.payment_release import service

        claim = _claim()
        billing = _billing(total_ngn=Decimal("50000"), balance_ngn=Decimal("50000"))
        updated_billing = {**billing, "amount_paid_ngn": Decimal("50000"), "balance_ngn": Decimal("0"), "status": "paid"}

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "record_payment", return_value=_recorded(updated_billing)),
            patch.object(service.repo, "update_payment_claim_status", return_value={**claim, "status": "confirmed"}),
            patch.object(service.repo, "get_customer_contact", side_effect=RuntimeError("db down")),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.confirm_payment_claim(
                TENANT_ID, "claim-001", actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
            )

        assert result["new_payment_status"] == "paid"

    def test_cannot_confirm_an_already_reviewed_claim(self):
        from services.payment_release import service

        with patch.object(service.repo, "get_payment_claim_by_id", return_value=_claim(status="confirmed")):
            with pytest.raises(BusinessRuleViolationError):
                service.confirm_payment_claim(TENANT_ID, "claim-001", actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

    def test_unknown_claim_404s(self):
        from services.payment_release import service

        with patch.object(service.repo, "get_payment_claim_by_id", return_value=None):
            with pytest.raises(ResourceNotFoundError):
                service.confirm_payment_claim(TENANT_ID, "claim-001", actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))


class TestRejectPaymentClaim:
    def test_rejecting_records_the_reason(self):
        from services.payment_release import service

        claim = _claim()
        rejected = {**claim, "status": "rejected", "rejection_reason": "Amount doesn't match"}
        req = MagicMock()
        req.reason = "Amount doesn't match"

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "update_payment_claim_status", return_value=rejected) as mock_update,
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.reject_payment_claim(
                TENANT_ID, "claim-001", req, actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
            )

        assert result["status"] == "rejected"
        assert mock_update.call_args.kwargs["rejection_reason"] == "Amount doesn't match"

    def test_rejecting_notifies_the_customer_with_the_reason(self):
        """Ground-truth gap found live, reported by the user: a staff account
        rejected a claim and "no notification was showing" — reject fired an
        unrouted EventBridge event only, never enqueue_notifications."""
        from services.payment_release import service

        claim = _claim()
        rejected = {**claim, "status": "rejected", "rejection_reason": "Amount doesn't match"}
        req = MagicMock()
        req.reason = "Amount doesn't match"
        contact = {
            "id": "customer-001",
            "name": "Ngozi",
            "phone": "+2348012345678",
            "email": "n@x.com",
            "whatsapp": None,
            "locale": "en",
        }

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "update_payment_claim_status", return_value=rejected),
            patch.object(service.repo, "get_customer_contact", return_value=contact) as mock_contact,
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.enqueue_notifications") as mock_notify,
        ):
            service.reject_payment_claim(TENANT_ID, "claim-001", req, actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        mock_contact.assert_called_once_with(TENANT_ID, "customer-001")
        mock_notify.assert_called_once()
        assert mock_notify.call_args.kwargs["event_type"] == "payment_claim_rejected"
        assert mock_notify.call_args.kwargs["template_data"]["reason"] == "Amount doesn't match"

    def test_a_notification_failure_does_not_fail_the_reject(self):
        from services.payment_release import service

        claim = _claim()
        rejected = {**claim, "status": "rejected", "rejection_reason": "too late"}
        req = MagicMock()
        req.reason = "too late"

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "update_payment_claim_status", return_value=rejected),
            patch.object(service.repo, "get_customer_contact", side_effect=RuntimeError("db down")),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.reject_payment_claim(
                TENANT_ID, "claim-001", req, actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
            )

        assert result["status"] == "rejected"

    def test_no_notification_when_customer_contact_is_missing(self):
        from services.payment_release import service

        claim = _claim()
        rejected = {**claim, "status": "rejected", "rejection_reason": "too late"}
        req = MagicMock()
        req.reason = "too late"

        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=claim),
            patch.object(service.repo, "update_payment_claim_status", return_value=rejected),
            patch.object(service.repo, "get_customer_contact", return_value=None),
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.enqueue_notifications") as mock_notify,
        ):
            service.reject_payment_claim(TENANT_ID, "claim-001", req, actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        mock_notify.assert_not_called()

    def test_cannot_reject_an_already_reviewed_claim(self):
        from services.payment_release import service

        req = MagicMock()
        req.reason = "too late"
        with patch.object(service.repo, "get_payment_claim_by_id", return_value=_claim(status="rejected")):
            with pytest.raises(BusinessRuleViolationError):
                service.reject_payment_claim(
                    TENANT_ID, "claim-001", req, actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF)
                )


class TestGetPaymentClaimEvidenceUrl:
    """Staff (and the submitting customer) need to actually see the receipt
    before confirming a claim — not just its filename."""

    def test_staff_can_view_evidence_for_any_claim(self):
        from services.payment_release import service

        storage = MagicMock()
        storage.presigned_get_url.return_value = "https://s3.example.com/signed"
        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=_claim()),
            patch.object(service.repo, "get_billing_by_id", return_value=_billing()),
            patch.object(service, "get_storage_provider", return_value=storage),
        ):
            result = service.get_payment_claim_evidence_url(TENANT_ID, "claim-001", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        assert result["url"] == "https://s3.example.com/signed"
        assert storage.presigned_get_url.call_args.args[0] == _claim()["evidence_file_key"]

    def test_customer_can_view_own_claim_evidence(self):
        from services.payment_release import service

        billing = _billing(customer_id="customer-001")
        storage = MagicMock()
        storage.presigned_get_url.return_value = "https://s3.example.com/signed"
        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=_claim()),
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
            patch.object(service, "get_storage_provider", return_value=storage),
        ):
            result = service.get_payment_claim_evidence_url(TENANT_ID, "claim-001", ctx=_ctx(UserRole.CUSTOMER))

        assert result["url"]

    def test_customer_cannot_view_another_customers_claim_evidence(self):
        from services.payment_release import service

        billing = _billing(customer_id="someone-elses-customer-id")
        with (
            patch.object(service.repo, "get_payment_claim_by_id", return_value=_claim()),
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
        ):
            with pytest.raises(ResourceNotFoundError):
                service.get_payment_claim_evidence_url(TENANT_ID, "claim-001", ctx=_ctx(UserRole.CUSTOMER))

    def test_unknown_claim_404s(self):
        from services.payment_release import service

        with patch.object(service.repo, "get_payment_claim_by_id", return_value=None):
            with pytest.raises(ResourceNotFoundError):
                service.get_payment_claim_evidence_url(TENANT_ID, "claim-001", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))


# ---------------------------------------------------------------------------
# Release note field completeness — audited against a real paper "Goods
# Release Note" (Dollarman-style) reference the user shared.
# ---------------------------------------------------------------------------


def _release_note(**kw) -> dict:
    """A full row shape as returned by repo.get_release_note_by_id — every
    migration-041 column plus its joined aliases."""
    base = {
        "id": "note-001",
        "reference_number": "ACME-RN-20260913-0001",
        "customer_id": "customer-001",
        "billing_id": "billing-001",
        "container_id": "container-001",
        "customer_name": "Chinedu Okafor",
        "container_number": "MSKU1234567",
        "status": "active",
        "carton_tags": ["TAG-001", "TAG-002"],
        "total_cartons": 2,
        "is_partial": False,
        "created_at": None,
        "updated_at": None,
        "valid_until": None,
        "parent_release_note_id": None,
        "warehouse_id": "wh-001",
        "warehouse_name": "Lagos Island",
        "warehouse_address": "3rd Floor, Capital Plaza",
        "warehouse_phone": "07066171191",
        "is_on_credit": False,
        "credit_granted_by": None,
        "credit_granted_by_name": None,
        "receipt_number": None,
        "packages_released": None,
        "package_unit": None,
        "packages_balance": 8,
        "physical_document_number": "08280",
        "packing_list_invoice_numbers": ["#53534"],
        "billing_amount_paid_ngn": Decimal("1590600.00"),
        "billing_balance_ngn": Decimal("0.00"),
        "billing_total_ngn": Decimal("1590600.00"),
        "debt_due_date": None,
        "payment_status": "paid",
        "billing_total_cartons": 10,
    }
    base.update(kw)
    return base


class TestFmtReleaseNoteFieldCompleteness:
    """Ground-truth gap found live, from a real paper form the user shared:
    "check if there are other thing we need to do." physical_document_number,
    packing_list_invoice_numbers, the billing amounts, and the debt due date
    were all already fetched by the repository layer but silently dropped
    before _fmt_release_note's dict ever left this module."""

    def test_get_surfaces_every_migration_041_field(self):
        from services.payment_release import service

        note = _release_note(is_on_credit=True, credit_granted_by_name="Mr Hassel", debt_due_date="2026-09-30")
        with patch.object(service.repo, "get_release_note_by_id", return_value=note):
            result = service.get_release_note(TENANT_ID, "note-001", _ctx(UserRole.NIGERIA_OFFICE_STAFF))

        assert result["physical_document_number"] == "08280"
        assert result["packing_list_invoice_numbers"] == ["#53534"]
        assert result["amount_paid_ngn"] == "1590600.00"
        assert result["balance_ngn"] == "0.00"
        assert result["total_ngn"] == "1590600.00"
        assert result["debt_due_date"] == "2026-09-30"
        assert result["warehouse_name"] == "Lagos Island"
        assert result["warehouse_phone"] == "07066171191"
        assert result["is_on_credit"] is True
        assert result["credit_granted_by_name"] == "Mr Hassel"

    def test_generate_response_shows_the_due_date_immediately_without_a_refetch(self):
        """The POST /v1/release-notes response is built from the just-inserted
        row (no billing_ prefix, no join) — due_date must still show up since
        the caller supplied it in the same request."""
        from datetime import date

        from services.payment_release import service

        billing = _billing(status="unpaid", balance_ngn=Decimal("10000"))
        release_note = {
            "id": "note-001",
            "reference_number": "ACME-RN-001",
            "status": "active",
            "carton_tags": ["TAG-001", "TAG-002"],
            "total_cartons": 2,
            "is_partial": False,
            "created_at": None,
        }
        req = MagicMock()
        req.billing_id = "billing-001"
        req.carton_tags = ["TAG-001", "TAG-002"]
        req.packages_released = None
        req.release_with_outstanding = True
        req.approval_notes = "Approved by manager"
        req.due_date = date(2026, 9, 30)
        req.warehouse_id = None
        req.physical_document_number = "08280"
        req.credit_granted_by_name = "Mr Hassel"
        req.packing_list_invoice_numbers = ["#53534"]

        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_carton_tags", return_value=[]),
            patch.object(service.repo, "get_default_warehouse", return_value=None),
            patch.object(service.repo, "mark_billing_released_with_outstanding"),
            patch.object(service.repo, "create_carryover_entry", return_value={"id": "co-001"}),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "get_next_release_note_seq", return_value=1),
            patch.object(service.repo, "create_release_note", return_value=release_note),
            patch("services.payment_release.service.publish_event"),
        ):
            result = service.generate_release_note(TENANT_ID, req, actor_id="u", ctx=_ctx(UserRole.TENANT_ADMIN))

        assert result["debt_due_date"] == "2026-09-30"


class TestSplitReleaseNote:
    def _req(self, tags=None) -> MagicMock:
        req = MagicMock()
        req.carton_tags = tags or ["TAG-002"]
        req.notes = None
        return req

    def test_carries_forward_warehouse_and_credit_terms_from_the_parent(self):
        """Ground-truth bug fix: create_split_release_note's INSERT used to
        name only the migration-003 columns, so a split child always lost
        its warehouse and any credit-release context the parent had."""
        from services.payment_release import service

        parent = _release_note(
            warehouse_id="wh-001",
            packing_list_invoice_numbers=["#53534"],
            is_on_credit=True,
            credit_granted_by="admin-1",
            credit_granted_by_name="Mr Hassel",
        )
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=parent),
            patch.object(service.repo, "get_picked_carton_tags", return_value=[]),
            patch.object(service.repo, "get_billing_by_id", return_value=_billing()),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "get_next_release_note_seq", return_value=2),
            patch.object(
                service.repo,
                "create_split_release_note",
                return_value={**parent, "id": "note-002", "carton_tags": ["TAG-002"], "total_cartons": 1},
            ) as mock_create,
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.log_audit"),
        ):
            service.split_release_note(TENANT_ID, "note-001", self._req(), actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        call_kwargs = mock_create.call_args.args[1]
        assert call_kwargs["warehouse_id"] == "wh-001"
        assert call_kwargs["packing_list_invoice_numbers"] == ["#53534"]
        assert call_kwargs["is_on_credit"] is True
        assert call_kwargs["credit_granted_by_name"] == "Mr Hassel"

    def test_rejects_tags_not_on_the_parent(self):
        from services.payment_release import service

        parent = _release_note(carton_tags=["TAG-001", "TAG-002"])
        with patch.object(service.repo, "get_release_note_by_id", return_value=parent):
            with pytest.raises(BusinessRuleViolationError):
                service.split_release_note(
                    TENANT_ID,
                    "note-001",
                    self._req(tags=["TAG-999"]),
                    actor_id="u",
                    ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF),
                )

    def test_rejects_tags_already_picked_up(self):
        from services.payment_release import service

        parent = _release_note(carton_tags=["TAG-001", "TAG-002"])
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=parent),
            patch.object(service.repo, "get_picked_carton_tags", return_value=["TAG-002"]),
        ):
            with pytest.raises(BusinessRuleViolationError):
                service.split_release_note(
                    TENANT_ID,
                    "note-001",
                    self._req(tags=["TAG-002"]),
                    actor_id="u",
                    ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF),
                )


class TestReissueReleaseNote:
    def test_reissue_is_a_full_clone_of_the_expired_parent(self):
        """Ground-truth bug fix: reissue is meant to be the *same* release —
        same warehouse, same credit terms, same physical document — just a
        fresh 14-day window. It silently lost every migration-041 field."""
        from services.payment_release import service

        parent = _release_note(
            status="expired",
            warehouse_id="wh-001",
            is_on_credit=True,
            credit_granted_by="admin-1",
            credit_granted_by_name="Mr Hassel",
            packages_released=5,
            package_unit="CTNS",
            packages_balance=3,
            physical_document_number="08280",
            packing_list_invoice_numbers=["#53534"],
        )
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=parent),
            patch.object(service.repo, "get_billing_by_id", return_value=_billing()),
            patch.object(service.repo, "get_tenant_short", return_value="ACME"),
            patch.object(service.repo, "get_next_release_note_seq", return_value=3),
            patch.object(
                service.repo,
                "create_split_release_note",
                return_value={**parent, "id": "note-003", "status": "active"},
            ) as mock_create,
            patch("services.payment_release.service.publish_event"),
            patch("services.payment_release.service.log_audit"),
        ):
            service.reissue_release_note(TENANT_ID, "note-001", actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        call_kwargs = mock_create.call_args.args[1]
        assert call_kwargs["warehouse_id"] == "wh-001"
        assert call_kwargs["is_on_credit"] is True
        assert call_kwargs["credit_granted_by_name"] == "Mr Hassel"
        assert call_kwargs["packages_released"] == 5
        assert call_kwargs["package_unit"] == "CTNS"
        assert call_kwargs["packages_balance"] == 3
        assert call_kwargs["physical_document_number"] == "08280"
        assert call_kwargs["packing_list_invoice_numbers"] == ["#53534"]

    def test_only_expired_notes_can_be_reissued(self):
        from services.payment_release import service
        from shared.exceptions import BusinessRuleViolationError as BRV

        parent = _release_note(status="active")
        with patch.object(service.repo, "get_release_note_by_id", return_value=parent):
            with pytest.raises(BRV):
                service.reissue_release_note(TENANT_ID, "note-001", actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))


class TestRecordPickupOfficerNames:
    """Ground-truth gap found live, from the paper form: two more named
    sign-off lines (Customer Service Officer, Accounting Officer) exist
    alongside the warehouse attendant — RecordPickupRequest already captured
    both ids, but get_tenant_user_name (whose own docstring already says
    "officer names") was only ever called for the attendant."""

    def _req(self, **overrides) -> MagicMock:
        req = MagicMock()
        req.is_delegate = False
        req.collected_by_name = "Baba Sunny"
        req.delegate_name = None
        req.delegate_phone = None
        req.delegate_id_type = None
        req.delegate_id_number = None
        req.cartons_released = 2
        req.carton_tags_picked = []
        req.warehouse_id = "wh-001"
        req.customer_service_officer_id = "cso-1"
        req.accounting_officer_id = "acct-1"
        req.warehouse_attendant_id = "att-1"
        req.notes = None
        for k, v in overrides.items():
            setattr(req, k, v)
        return req

    def test_resolves_customer_service_officer_and_accounting_officer_names(self):
        from services.payment_release import service

        note = _release_note(status="active", total_cartons=2)
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=note),
            patch.object(
                service.repo,
                "create_pickup_record",
                return_value={"id": "pu-1", "pickup_date": "2026-09-13", "collected_by_name": "Baba Sunny", "created_at": None},
            ),
            patch.object(service.repo, "sum_cartons_picked_for_release_note", return_value=2),
            patch.object(service.repo, "update_release_note_status"),
            patch.object(service.repo, "sum_cartons_released_for_customer", return_value=2),
            patch.object(service.repo, "sum_total_cartons_from_billing", return_value=2),
            patch.object(service.repo, "sum_cartons_released_for_container", return_value=2),
            patch.object(service.repo, "update_container_status"),
            patch.object(service.repo, "update_shipment_tracking_for_customer"),
            patch.object(
                service.repo,
                "get_tenant_user_name",
                side_effect=lambda tenant_id, user_id: {"att-1": "John Warehouse", "cso-1": "Mr Njubusi", "acct-1": "Evelyn"}.get(
                    user_id
                ),
            ),
            patch("services.payment_release.service.log_audit"),
        ):
            result = service.record_pickup(
                TENANT_ID, "note-001", self._req(), actor_id="u", ctx=_ctx(UserRole.WAREHOUSE_ATTENDANT)
            )

        assert result["attendant_name"] == "John Warehouse"
        assert result["customer_service_officer_name"] == "Mr Njubusi"
        assert result["accounting_officer_name"] == "Evelyn"

    def test_officer_names_are_none_when_not_supplied(self):
        from services.payment_release import service

        note = _release_note(status="active", total_cartons=2)
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=note),
            patch.object(
                service.repo,
                "create_pickup_record",
                return_value={"id": "pu-1", "pickup_date": "2026-09-13", "collected_by_name": "Baba Sunny", "created_at": None},
            ),
            patch.object(service.repo, "sum_cartons_picked_for_release_note", return_value=2),
            patch.object(service.repo, "update_release_note_status"),
            patch.object(service.repo, "sum_cartons_released_for_customer", return_value=2),
            patch.object(service.repo, "sum_total_cartons_from_billing", return_value=2),
            patch.object(service.repo, "sum_cartons_released_for_container", return_value=2),
            patch.object(service.repo, "update_container_status"),
            patch.object(service.repo, "update_shipment_tracking_for_customer"),
            patch.object(service.repo, "get_tenant_user_name", return_value="John Warehouse"),
            patch("services.payment_release.service.log_audit"),
        ):
            result = service.record_pickup(
                TENANT_ID,
                "note-001",
                self._req(customer_service_officer_id=None, accounting_officer_id=None),
                actor_id="u",
                ctx=_ctx(UserRole.WAREHOUSE_ATTENDANT),
            )

        assert result["customer_service_officer_name"] is None
        assert result["accounting_officer_name"] is None


class TestWarehouses:
    """New GET/POST /v1/warehouses — a multi-branch tenant (the paper form
    this feature was audited against lists ~9 offices for one company) had
    no way to register more than the single default migration 041 backfills."""

    def test_list_warehouses_returns_repo_rows(self):
        from services.payment_release import service

        rows = [{"id": "wh-001", "name": "Lagos Island", "is_default": True}]
        with patch.object(service.repo, "list_warehouses", return_value=rows) as mock_list:
            result = service.list_warehouses(TENANT_ID)

        assert result == rows
        mock_list.assert_called_once_with(TENANT_ID)

    def test_create_warehouse_audits_and_returns_the_new_row(self):
        from services.payment_release import service

        req = MagicMock()
        req.name = "Onitsha Office"
        req.address = "27 Sokoto Road"
        req.city = "Onitsha"
        req.state = "Anambra"
        req.phone = "07066171191"

        with (
            patch.object(service.repo, "list_warehouses", return_value=[{"id": "wh-001"}]),
            patch.object(service.repo, "find_warehouse_by_name", return_value=None),
            patch.object(service.repo, "create_warehouse", return_value={"id": "wh-002", "name": "Onitsha Office"}),
            patch("services.payment_release.service.log_audit") as mock_audit,
        ):
            result = service.create_warehouse(TENANT_ID, req, actor_id="admin-1", actor_role="tenant_admin")

        assert result["name"] == "Onitsha Office"
        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["entity_type"] == "warehouse"

    def test_the_first_warehouse_a_tenant_creates_becomes_the_default(self):
        """Ground-truth gap found live: a real tenant's warehouse list came
        back completely empty (onboarded after migration 041's one-time
        backfill), and get_default_warehouse() has no other way to ever
        return a row unless something explicitly sets is_default."""
        from services.payment_release import service

        req = MagicMock()
        req.name = "Main Warehouse"
        req.address = None
        req.city = None
        req.state = None
        req.phone = None

        with (
            patch.object(service.repo, "list_warehouses", return_value=[]),
            patch.object(service.repo, "find_warehouse_by_name", return_value=None),
            patch.object(service.repo, "create_warehouse", return_value={"id": "wh-001"}) as mock_create,
            patch("services.payment_release.service.log_audit"),
        ):
            service.create_warehouse(TENANT_ID, req, actor_id="admin-1", actor_role="tenant_admin")

        assert mock_create.call_args.args[1]["is_default"] is True

    def test_a_subsequent_warehouse_is_not_auto_defaulted(self):
        from services.payment_release import service

        req = MagicMock()
        req.name = "Onitsha Office"
        req.address = None
        req.city = None
        req.state = None
        req.phone = None

        with (
            patch.object(service.repo, "list_warehouses", return_value=[{"id": "wh-001", "is_default": True}]),
            patch.object(service.repo, "find_warehouse_by_name", return_value=None),
            patch.object(service.repo, "create_warehouse", return_value={"id": "wh-002"}) as mock_create,
            patch("services.payment_release.service.log_audit"),
        ):
            service.create_warehouse(TENANT_ID, req, actor_id="admin-1", actor_role="tenant_admin")

        assert mock_create.call_args.args[1]["is_default"] is False

    def test_set_default_warehouse_audits_and_returns_the_updated_row(self):
        from services.payment_release import service

        with (
            patch.object(service.repo, "get_warehouse_by_id", return_value={"id": "wh-002", "is_default": False}),
            patch.object(service.repo, "set_default_warehouse", return_value={"id": "wh-002", "is_default": True}),
            patch("services.payment_release.service.log_audit") as mock_audit,
        ):
            result = service.set_default_warehouse(TENANT_ID, "wh-002", actor_id="admin-1", actor_role="tenant_admin")

        assert result["is_default"] is True
        assert mock_audit.call_args.kwargs["action"] == "UPDATE"

    def test_set_default_warehouse_404s_for_an_unknown_id(self):
        from services.payment_release import service

        with patch.object(service.repo, "get_warehouse_by_id", return_value=None):
            with pytest.raises(ResourceNotFoundError):
                service.set_default_warehouse(TENANT_ID, "missing", actor_id="admin-1", actor_role="tenant_admin")

    def test_warehouse_list_route_forbidden_for_customer(self):
        from services.payment_release import handler

        event = {
            "requestContext": {
                "requestId": "req-wh-001",
                "http": {"method": "GET", "path": "/v1/warehouses"},
                "authorizer": {"claims": {"sub": "u1", "custom:tenant_id": TENANT_ID}},
                "identity": {"sourceIp": "127.0.0.1"},
            },
            "headers": {},
            "body": None,
            "queryStringParameters": {},
            "pathParameters": {},
        }
        ctx = _ctx(UserRole.CUSTOMER)
        with patch("services.payment_release.handler.get_tenant_context", return_value=ctx):
            resp = handler.lambda_handler(event, None)

        assert resp["statusCode"] == 403

    def test_warehouse_create_route_forbidden_for_nigeria_office_staff(self):
        from services.payment_release import handler

        event = {
            "requestContext": {
                "requestId": "req-wh-002",
                "http": {"method": "POST", "path": "/v1/warehouses"},
                "authorizer": {"claims": {"sub": "u1", "custom:tenant_id": TENANT_ID}},
                "identity": {"sourceIp": "127.0.0.1"},
            },
            "headers": {},
            "body": '{"name": "Onitsha Office"}',
            "queryStringParameters": {},
            "pathParameters": {},
        }
        ctx = _ctx(UserRole.NIGERIA_OFFICE_STAFF)
        with patch("services.payment_release.handler.get_tenant_context", return_value=ctx):
            resp = handler.lambda_handler(event, None)

        assert resp["statusCode"] == 403

    def test_warehouse_create_route_succeeds_for_tenant_admin(self):
        from services.payment_release import handler, service

        event = {
            "requestContext": {
                "requestId": "req-wh-003",
                "http": {"method": "POST", "path": "/v1/warehouses"},
                "authorizer": {"claims": {"sub": "admin-1", "custom:tenant_id": TENANT_ID}},
                "identity": {"sourceIp": "127.0.0.1"},
            },
            "headers": {},
            "body": '{"name": "Onitsha Office", "address": "27 Sokoto Road"}',
            "queryStringParameters": {},
            "pathParameters": {},
        }
        ctx = _ctx(UserRole.TENANT_ADMIN)
        with (
            patch("services.payment_release.handler.get_tenant_context", return_value=ctx),
            patch.object(service, "create_warehouse", return_value={"id": "wh-002", "name": "Onitsha Office"}) as mock_create,
        ):
            resp = handler.lambda_handler(event, None)

        assert resp["statusCode"] == 201
        # _ctx() always builds user_id="user-1" regardless of role — the
        # event's own "sub" claim is irrelevant since get_tenant_context is
        # mocked to return this fixture directly.
        assert mock_create.call_args.kwargs["actor_id"] == "user-1"

    # ── Reported live, 2026-11-02 ────────────────────────────────────────────
    # Three real defects, each pinned here:
    #   1. the arrival-warehouse picker was empty when creating a packing list
    #   2. a deleted warehouse's name stayed reserved and could not be reused
    #   3. there was no way to make a warehouse the default as you created it

    def test_china_office_staff_can_read_the_warehouse_list(self):
        """Regression: CHINA_OFFICE_STAFF create packing lists, and a packing
        list records its arrival warehouse (migration 053) — yet they were
        omitted from the read roles, so GET /v1/warehouses 403'd and the
        picker rendered "No warehouses configured"."""
        from services.payment_release import handler, service

        event = {
            "requestContext": {
                "requestId": "req-wh-china",
                "http": {"method": "GET", "path": "/v1/warehouses"},
                "authorizer": {"claims": {"sub": "u1", "custom:tenant_id": TENANT_ID}},
                "identity": {"sourceIp": "127.0.0.1"},
            },
            "headers": {},
            "body": None,
            "queryStringParameters": {},
            "pathParameters": {},
        }
        ctx = _ctx(UserRole.CHINA_OFFICE_STAFF)
        with (
            patch("services.payment_release.handler.get_tenant_context", return_value=ctx),
            patch.object(service, "list_warehouses", return_value=[{"id": "wh-001", "name": "Lagos"}]),
        ):
            resp = handler.lambda_handler(event, None)

        assert resp["statusCode"] == 200

    def test_create_rejects_a_name_an_active_warehouse_already_holds(self):
        from services.payment_release import service
        from shared.exceptions import DuplicateResourceError

        req = MagicMock()
        req.name = "Lagos — Trade Fair"
        req.address = req.city = req.state = req.phone = None
        req.is_default = False

        with (
            patch.object(service.repo, "list_warehouses", return_value=[{"id": "wh-001"}]),
            patch.object(service.repo, "find_warehouse_by_name", return_value={"id": "wh-001"}),
            patch.object(service.repo, "create_warehouse") as mock_create,
            patch("services.payment_release.service.log_audit"),
            pytest.raises(DuplicateResourceError),
        ):
            service.create_warehouse(TENANT_ID, req, actor_id="admin-1", actor_role="tenant_admin")

        mock_create.assert_not_called()

    def test_a_retired_warehouses_name_can_be_reused(self):
        """The reported bug: delete "Lagos", recreate "Lagos" → blocked. The
        duplicate check is scoped to ACTIVE rows (matching migration 056's
        partial index), so a retired name is free again."""
        from services.payment_release import service

        req = MagicMock()
        req.name = "Lagos — Trade Fair"
        req.address = req.city = req.state = req.phone = None
        req.is_default = False

        with (
            patch.object(service.repo, "list_warehouses", return_value=[{"id": "wh-001"}]),
            # active_only=True finds nothing: the row holding this name is inactive.
            patch.object(service.repo, "find_warehouse_by_name", return_value=None) as mock_find,
            patch.object(service.repo, "create_warehouse", return_value={"id": "wh-009"}),
            patch("services.payment_release.service.log_audit"),
        ):
            result = service.create_warehouse(TENANT_ID, req, actor_id="admin-1", actor_role="tenant_admin")

        assert result["id"] == "wh-009"
        assert mock_find.call_args.kwargs["active_only"] is True

    def test_create_with_is_default_promotes_the_new_warehouse(self):
        from services.payment_release import service

        req = MagicMock()
        req.name = "Kano — Sabon Gari"
        req.address = req.city = req.state = req.phone = None
        req.is_default = True

        with (
            patch.object(service.repo, "list_warehouses", return_value=[{"id": "wh-001", "is_default": True}]),
            patch.object(service.repo, "find_warehouse_by_name", return_value=None),
            patch.object(service.repo, "create_warehouse", return_value={"id": "wh-002", "is_default": False}),
            patch.object(
                service.repo, "set_default_warehouse", return_value={"id": "wh-002", "is_default": True}
            ) as mock_promote,
            patch("services.payment_release.service.log_audit"),
        ):
            result = service.create_warehouse(TENANT_ID, req, actor_id="admin-1", actor_role="tenant_admin")

        mock_promote.assert_called_once_with(TENANT_ID, "wh-002")
        assert result["is_default"] is True

    def test_create_does_not_promote_on_a_non_boolean_is_default(self):
        """`is True`, not truthiness: a stub or stray value must never silently
        reassign a tenant's default warehouse as a side effect of create."""
        from services.payment_release import service

        req = MagicMock()  # req.is_default is a MagicMock — truthy, but not True
        req.name = "Aba Office"
        req.address = req.city = req.state = req.phone = None

        with (
            patch.object(service.repo, "list_warehouses", return_value=[{"id": "wh-001", "is_default": True}]),
            patch.object(service.repo, "find_warehouse_by_name", return_value=None),
            patch.object(service.repo, "create_warehouse", return_value={"id": "wh-002"}),
            patch.object(service.repo, "set_default_warehouse") as mock_promote,
            patch("services.payment_release.service.log_audit"),
        ):
            service.create_warehouse(TENANT_ID, req, actor_id="admin-1", actor_role="tenant_admin")

        mock_promote.assert_not_called()

    def test_delete_hard_deletes_an_unreferenced_warehouse(self):
        from services.payment_release import service

        with (
            patch.object(
                service.repo,
                "get_warehouse_by_id",
                return_value={"id": "wh-002", "name": "Aba Office", "is_default": False, "is_active": True},
            ),
            patch.object(service.repo, "count_active_warehouses", return_value=3),
            patch.object(service.repo, "count_warehouse_references", return_value={}),
            patch.object(service.repo, "delete_warehouse", return_value={"id": "wh-002"}) as mock_delete,
            patch("services.payment_release.service.log_audit") as mock_audit,
        ):
            service.delete_warehouse(TENANT_ID, "wh-002", actor_id="admin-1", actor_role="tenant_admin")

        mock_delete.assert_called_once_with(TENANT_ID, "wh-002")
        # A hard delete is unrecoverable, so the audit trail is the only record
        # the warehouse ever existed — it must carry enough to recreate it.
        assert mock_audit.call_args.kwargs["action"] == "DELETE"
        assert mock_audit.call_args.kwargs["before_state"]["name"] == "Aba Office"

    def test_delete_refuses_a_warehouse_a_release_note_references(self):
        """Handover documents must never lose the warehouse that released the
        goods, so the delete is refused and deactivation offered instead."""
        from services.payment_release import service
        from shared.exceptions import BusinessRuleViolationError

        with (
            patch.object(
                service.repo,
                "get_warehouse_by_id",
                return_value={"id": "wh-002", "is_default": False, "is_active": True},
            ),
            patch.object(service.repo, "count_active_warehouses", return_value=3),
            patch.object(service.repo, "count_warehouse_references", return_value={"release note": 2, "pickup record": 1}),
            patch.object(service.repo, "delete_warehouse") as mock_delete,
            patch("services.payment_release.service.log_audit"),
        ):
            with pytest.raises(BusinessRuleViolationError) as exc:
                service.delete_warehouse(TENANT_ID, "wh-002", actor_id="admin-1", actor_role="tenant_admin")

        mock_delete.assert_not_called()
        assert exc.value.rule_id == "WAREHOUSE_IN_USE"
        # The message names what is blocking it, rather than "it is in use".
        assert "2 release notes" in str(exc.value)
        assert "1 pickup record" in str(exc.value)

    def test_delete_refuses_the_default_warehouse(self):
        from services.payment_release import service
        from shared.exceptions import BusinessRuleViolationError

        with (
            patch.object(
                service.repo, "get_warehouse_by_id", return_value={"id": "wh-001", "is_default": True, "is_active": True}
            ),
            patch.object(service.repo, "delete_warehouse") as mock_delete,
            pytest.raises(BusinessRuleViolationError) as exc,
        ):
            service.delete_warehouse(TENANT_ID, "wh-001", actor_id="admin-1", actor_role="tenant_admin")

        mock_delete.assert_not_called()
        assert exc.value.rule_id == "WAREHOUSE_DEFAULT_IMMUTABLE"

    def test_patch_cannot_deactivate_a_warehouse(self):
        """is_active = False via PATCH would walk past the default-warehouse and
        last-active guards that only the delete/deactivate path enforces."""
        from services.payment_release import service
        from shared.exceptions import BusinessRuleViolationError

        req = MagicMock()
        req.model_dump.return_value = {"is_active": False}

        with (
            patch.object(service.repo, "get_warehouse_by_id", return_value={"id": "wh-002", "is_default": False}),
            patch.object(service.repo, "update_warehouse") as mock_update,
            pytest.raises(BusinessRuleViolationError) as exc,
        ):
            service.update_warehouse(TENANT_ID, "wh-002", req, actor_id="admin-1", actor_role="tenant_admin")

        mock_update.assert_not_called()
        assert exc.value.rule_id == "WAREHOUSE_DEACTIVATE_VIA_DELETE"

    def test_rename_onto_another_active_warehouses_name_is_rejected(self):
        from services.payment_release import service
        from shared.exceptions import DuplicateResourceError

        req = MagicMock()
        req.model_dump.return_value = {"name": "Lagos — Trade Fair"}

        with (
            patch.object(service.repo, "get_warehouse_by_id", return_value={"id": "wh-002", "is_default": False}),
            patch.object(service.repo, "find_warehouse_by_name", return_value={"id": "wh-001"}),
            patch.object(service.repo, "update_warehouse") as mock_update,
            pytest.raises(DuplicateResourceError),
        ):
            service.update_warehouse(TENANT_ID, "wh-002", req, actor_id="admin-1", actor_role="tenant_admin")

        mock_update.assert_not_called()

    def test_renaming_a_warehouse_to_its_own_name_is_allowed(self):
        """The clash check compares ids, so a no-op rename of the row itself
        (or a PATCH that resends the unchanged name) is not a conflict."""
        from services.payment_release import service

        req = MagicMock()
        req.model_dump.return_value = {"name": "Lagos — Trade Fair", "phone": "08012345678"}

        with (
            patch.object(service.repo, "get_warehouse_by_id", return_value={"id": "wh-001", "is_default": False}),
            patch.object(service.repo, "find_warehouse_by_name", return_value={"id": "wh-001"}),
            patch.object(service.repo, "update_warehouse", return_value={"id": "wh-001"}) as mock_update,
            patch("services.payment_release.service.log_audit"),
        ):
            service.update_warehouse(TENANT_ID, "wh-001", req, actor_id="admin-1", actor_role="tenant_admin")

        mock_update.assert_called_once()

    def test_set_default_route_forbidden_for_nigeria_office_staff(self):
        from services.payment_release import handler

        event = {
            "requestContext": {
                "requestId": "req-wh-004",
                "http": {"method": "PATCH", "path": "/v1/warehouses/wh-002/set-default"},
                "authorizer": {"claims": {"sub": "u1", "custom:tenant_id": TENANT_ID}},
                "identity": {"sourceIp": "127.0.0.1"},
            },
            "headers": {},
            "body": "{}",
            "queryStringParameters": {},
            "pathParameters": {},
        }
        ctx = _ctx(UserRole.NIGERIA_OFFICE_STAFF)
        with patch("services.payment_release.handler.get_tenant_context", return_value=ctx):
            resp = handler.lambda_handler(event, None)

        assert resp["statusCode"] == 403

    def test_set_default_route_succeeds_for_tenant_admin(self):
        from services.payment_release import handler, service

        event = {
            "requestContext": {
                "requestId": "req-wh-005",
                "http": {"method": "PATCH", "path": "/v1/warehouses/wh-002/set-default"},
                "authorizer": {"claims": {"sub": "admin-1", "custom:tenant_id": TENANT_ID}},
                "identity": {"sourceIp": "127.0.0.1"},
            },
            "headers": {},
            "body": "{}",
            "queryStringParameters": {},
            "pathParameters": {},
        }
        ctx = _ctx(UserRole.TENANT_ADMIN)
        with (
            patch("services.payment_release.handler.get_tenant_context", return_value=ctx),
            patch.object(service, "set_default_warehouse", return_value={"id": "wh-002", "is_default": True}) as mock_set,
        ):
            resp = handler.lambda_handler(event, None)

        assert resp["statusCode"] == 200
        mock_set.assert_called_once_with(TENANT_ID, "wh-002", actor_id="user-1", actor_role="tenant_admin")


class TestWarehouseUpdateAndDeactivate:
    """Service-level behaviour for the admin warehouse edit/remove operations
    added alongside the arrival-warehouse feature."""

    def test_update_patches_only_sent_fields(self):
        from services.payment_release import service
        from services.payment_release.models import UpdateWarehouseRequest

        existing = {"id": "wh-1", "name": "Lagos", "is_default": False, "is_active": True}
        req = UpdateWarehouseRequest(phone="08099999999")  # name/city/etc omitted
        with (
            patch.object(service.repo, "get_warehouse_by_id", return_value=existing),
            patch.object(service.repo, "update_warehouse", return_value={**existing, "phone": "08099999999"}) as mock_upd,
            patch("services.payment_release.service.log_audit"),
        ):
            service.update_warehouse(TENANT_ID, "wh-1", req, actor_id="u", actor_role="tenant_admin")

        # exclude_unset → only `phone` reaches the repo, nothing nulled.
        assert mock_upd.call_args.args[2] == {"phone": "08099999999"}

    def test_update_unknown_warehouse_raises(self):
        from services.payment_release import service
        from services.payment_release.models import UpdateWarehouseRequest
        from shared.exceptions import ResourceNotFoundError

        with patch.object(service.repo, "get_warehouse_by_id", return_value=None):
            with pytest.raises(ResourceNotFoundError):
                service.update_warehouse(
                    TENANT_ID, "missing", UpdateWarehouseRequest(name="X"), actor_id="u", actor_role="tenant_admin"
                )

    def test_deactivate_default_is_refused(self):
        from services.payment_release import service
        from shared.exceptions import BusinessRuleViolationError

        with patch.object(
            service.repo, "get_warehouse_by_id", return_value={"id": "wh-1", "is_default": True, "is_active": True}
        ):
            with pytest.raises(BusinessRuleViolationError):
                service.deactivate_warehouse(TENANT_ID, "wh-1", actor_id="u", actor_role="tenant_admin")

    def test_deactivate_last_active_is_refused(self):
        from services.payment_release import service
        from shared.exceptions import BusinessRuleViolationError

        with (
            patch.object(
                service.repo, "get_warehouse_by_id", return_value={"id": "wh-1", "is_default": False, "is_active": True}
            ),
            patch.object(service.repo, "count_active_warehouses", return_value=1),
        ):
            with pytest.raises(BusinessRuleViolationError):
                service.deactivate_warehouse(TENANT_ID, "wh-1", actor_id="u", actor_role="tenant_admin")

    def test_deactivate_non_default_succeeds(self):
        from services.payment_release import service

        existing = {"id": "wh-2", "is_default": False, "is_active": True}
        with (
            patch.object(service.repo, "get_warehouse_by_id", return_value=existing),
            patch.object(service.repo, "count_active_warehouses", return_value=3),
            patch.object(service.repo, "update_warehouse", return_value={**existing, "is_active": False}) as mock_upd,
            patch("services.payment_release.service.log_audit"),
        ):
            result = service.deactivate_warehouse(TENANT_ID, "wh-2", actor_id="u", actor_role="tenant_admin")

        assert mock_upd.call_args.args[2] == {"is_active": False}
        assert result["is_active"] is False


class TestManualPaymentOnClosedInvoices:
    """Manual payment refuses cancelled and waived invoices, like the gateway path."""

    @pytest.mark.parametrize("status", ["cancelled", "waived"])
    def test_a_payment_against_a_closed_invoice_is_refused_before_anything_is_written(self, status):
        from services.payment_release import service

        req = MagicMock()
        req.amount_ngn = Decimal("1000")
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=_billing(status=status)),
            patch.object(service.repo, "record_payment") as mock_record,
        ):
            with pytest.raises(BusinessRuleViolationError) as exc:
                service.confirm_payment(TENANT_ID, "billing-001", req, actor_id="u", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))

        assert exc.value.rule_id == "BILLING_NOT_PAYABLE"
        mock_record.assert_not_called()


class TestCustomerReadsOnlyTheirOwnReleaseNote:
    """UX-02: the customer portal now shows release notes, so the scoping is load-bearing."""

    def _read(self, owner_customer_id: str):
        from services.payment_release import service

        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=_release_note(customer_id="customer-001")),
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": owner_customer_id}),
        ):
            return service.get_release_note(TENANT_ID, "note-001", _ctx(UserRole.CUSTOMER))

    def test_the_owner_reads_it(self):
        assert self._read("customer-001")["reference_number"] == "ACME-RN-20260913-0001"

    def test_another_customer_gets_404_not_403(self):
        """A 403 would confirm that the other customer's note exists."""
        with pytest.raises(ResourceNotFoundError):
            self._read("customer-999")

    def test_a_user_with_no_customer_record_gets_404(self):
        from services.payment_release import service

        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=_release_note()),
            patch.object(service.repo, "get_customer_by_user_id", return_value=None),
        ):
            with pytest.raises(ResourceNotFoundError):
                service.get_release_note(TENANT_ID, "note-001", _ctx(UserRole.CUSTOMER))


class TestSingleTagMultiQuantityPartialPickup:
    """Single-tag line items (e.g. 1 tag for quantity=10) support partial pickup deduction."""

    def test_partial_pickup_deducts_quantity_and_keeps_note_active_until_exhausted(self):
        from datetime import date

        from services.payment_release import service
        from services.payment_release.models import RecordPickupRequest

        note = _release_note(
            carton_tags=["ACM-CONT001-001"],
            total_cartons=10,
            billing_total_cartons=10,
            pickup_code_hash=None,
        )
        req1 = RecordPickupRequest(
            cartons_released=5,
            carton_tags_picked=["ACM-CONT001-001"],
            collected_by_name="Chinedu Okafor",
        )
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=note),
            patch.object(service, "tenant_transaction"),
            patch.object(service.repo, "lock_release_note", return_value=note),
            patch.object(
                service.repo,
                "create_pickup_record",
                return_value={"id": "pu-1", "pickup_date": date.today(), "created_at": None},
            ),
            patch.object(service.repo, "sum_cartons_picked_for_release_note", return_value=5),
            patch.object(service.repo, "sum_cartons_released_for_customer", return_value=5),
            patch.object(service.repo, "all_container_customers_fully_released", return_value=False),
            patch.object(service.repo, "get_tenant_user_name", return_value="Warehouse Attendant"),
            patch.object(service, "publish_event"),
            patch.object(service, "log_audit"),
            patch.object(service.repo, "get_customer_contact", return_value=None),
        ):
            res1 = service.record_pickup(TENANT_ID, "note-001", req1, actor_id="u1", ctx=_ctx(UserRole.WAREHOUSE_ATTENDANT))

        assert res1["release_note_status"] == "active"
        assert res1["remaining_cartons"] == 5

        # Second pickup of remaining 5 on the same tag completes the release note
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=note),
            patch.object(service, "tenant_transaction"),
            patch.object(service.repo, "lock_release_note", return_value=note),
            patch.object(
                service.repo,
                "create_pickup_record",
                return_value={"id": "pu-2", "pickup_date": date.today(), "created_at": None},
            ),
            patch.object(service.repo, "sum_cartons_picked_for_release_note", return_value=10),
            patch.object(service.repo, "update_release_note_status") as mock_status,
            patch.object(service.repo, "sum_cartons_released_for_customer", return_value=10),
            patch.object(service.repo, "update_shipment_tracking_for_customer"),
            patch.object(service.repo, "all_container_customers_fully_released", return_value=False),
            patch.object(service.repo, "get_tenant_user_name", return_value="Warehouse Attendant"),
            patch.object(service, "publish_event"),
            patch.object(service, "log_audit"),
            patch.object(service.repo, "get_customer_contact", return_value=None),
        ):
            res2 = service.record_pickup(TENANT_ID, "note-001", req1, actor_id="u1", ctx=_ctx(UserRole.WAREHOUSE_ATTENDANT))

        assert res2["release_note_status"] == "picked_up"
        assert res2["remaining_cartons"] == 0
        mock_status.assert_called_once_with(TENANT_ID, "note-001", "picked_up")


class TestAutoIssueReleaseNoteAndPickupRecords:
    """Coverage for auto-issuance on full payment at_warehouse and persisted pickup records."""

    def test_auto_issue_creates_tag_based_release_note_when_paid_at_warehouse(self):
        from services.payment_release import service

        billing = _billing(
            status="paid",
            container_status="at_warehouse",
            total_cartons=2,
            customer_id="cust-001",
            container_id="con-001",
        )
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_total_cartons", return_value=0),
            patch.object(service.repo, "get_approved_carton_tags_for_billing", return_value=["TAG-1", "TAG-2"]),
            patch.object(service.repo, "get_active_release_note_carton_tags", return_value=[]),
            patch.object(
                service,
                "generate_release_note",
                return_value={"id": "rn-auto-1", "release_note_number": "ACME-RN-AUTO-1"},
            ) as mock_gen,
        ):
            res = service._try_auto_issue_release_note(TENANT_ID, "billing-001", "u1", _ctx(UserRole.NIGERIA_OFFICE_STAFF))

        assert res == {"id": "rn-auto-1", "release_note_number": "ACME-RN-AUTO-1"}
        req = mock_gen.call_args.kwargs["req"]
        assert req.carton_tags == ["TAG-1", "TAG-2"]
        assert req.packages_released is None

    def test_auto_issue_falls_back_to_count_mode_when_tags_do_not_match_remaining(self):
        from services.payment_release import service

        billing = _billing(
            status="overpaid",
            container_status="at_warehouse",
            total_cartons=5,
            customer_id="cust-001",
            container_id="con-001",
        )
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_release_note_total_cartons", return_value=1),
            patch.object(service.repo, "get_approved_carton_tags_for_billing", return_value=["TAG-1"]),
            patch.object(service.repo, "get_active_release_note_carton_tags", return_value=[]),
            patch.object(
                service,
                "generate_release_note",
                return_value={"id": "rn-auto-2", "release_note_number": "ACME-RN-AUTO-2"},
            ) as mock_gen,
        ):
            res = service._try_auto_issue_release_note(TENANT_ID, "billing-001", "u1", _ctx(UserRole.NIGERIA_OFFICE_STAFF))

        assert res == {"id": "rn-auto-2", "release_note_number": "ACME-RN-AUTO-2"}
        req = mock_gen.call_args.kwargs["req"]
        assert req.packages_released == 4
        assert req.package_unit == "carton"

    def test_auto_issue_skips_ineligible_states_and_swallows_errors(self):
        from services.payment_release import service

        ctx = _ctx(UserRole.NIGERIA_OFFICE_STAFF)
        # Missing billing
        with patch.object(service.repo, "get_billing_by_id", return_value=None):
            assert service._try_auto_issue_release_note(TENANT_ID, "b1", "u1", ctx) is None

        # Not paid
        with patch.object(
            service.repo, "get_billing_by_id", return_value=_billing(status="partially_paid", container_status="at_warehouse")
        ):
            assert service._try_auto_issue_release_note(TENANT_ID, "b1", "u1", ctx) is None

        # Container not at_warehouse
        with patch.object(service.repo, "get_billing_by_id", return_value=_billing(status="paid", container_status="in_transit")):
            assert service._try_auto_issue_release_note(TENANT_ID, "b1", "u1", ctx) is None

        # Already fully released
        with (
            patch.object(
                service.repo,
                "get_billing_by_id",
                return_value=_billing(status="paid", container_status="at_warehouse", total_cartons=2),
            ),
            patch.object(service.repo, "get_active_release_note_total_cartons", return_value=2),
        ):
            assert service._try_auto_issue_release_note(TENANT_ID, "b1", "u1", ctx) is None

        # Unexpected exception swallowed
        with patch.object(service.repo, "get_billing_by_id", side_effect=RuntimeError("boom")):
            assert service._try_auto_issue_release_note(TENANT_ID, "b1", "u1", ctx) is None

    def test_get_release_note_includes_pickup_records_and_pickup_code_configured(self):
        from datetime import date

        from services.payment_release import service

        pickup_rows = [
            {
                "id": "pu-100",
                "collected_by_name": "Ngozi Adeyemi",
                "collected_by_phone": "+2348022222222",
                "is_delegate": False,
                "delegate_name": None,
                "delegate_phone": None,
                "id_type": None,
                "cartons_count": 2,
                "carton_tags": ["TAG-001", "TAG-002"],
                "pickup_date": date(2026, 12, 2),
                "created_at": "2026-12-02T10:00:00Z",
                "attendant_name": "Tunde Bakare",
                "customer_service_officer_name": "Ada Obi",
                "accounting_officer_name": "Emeka Nwosu",
                "notes": "Collected in good condition",
            }
        ]
        with (
            patch.object(service.repo, "get_release_note_by_id", return_value=_release_note(status="picked_up")),
            patch.object(service.repo, "list_pickup_records_for_release_note", return_value=pickup_rows),
            patch.object(service.pickup_code, "is_configured", return_value=False),
        ):
            res = service.get_release_note(TENANT_ID, "note-001", _ctx(UserRole.NIGERIA_OFFICE_STAFF))

        assert res["pickup_code_configured"] is False
        assert len(res["pickup_records"]) == 1
        rec = res["pickup_records"][0]
        assert rec["id"] == "pu-100"
        assert rec["collected_by_name"] == "Ngozi Adeyemi"
        assert rec["cartons_count"] == 2
        assert rec["attendant_name"] == "Tunde Bakare"
        assert rec["customer_service_officer_name"] == "Ada Obi"
        assert rec["accounting_officer_name"] == "Emeka Nwosu"
