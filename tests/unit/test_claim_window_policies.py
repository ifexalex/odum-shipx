"""Journey audit Phase 3a: the claim window, release note validity and storage reminders follow tenant policy.

CU-13 (JD-5 A): ``claims.window_days`` from the customer's last collection; staff file late only with a reason.
NS-04: ``release_note.validity_days``, or the grace period when unset, on every path that issues a note.
CU-18: the final storage reminder goes on the last free day; the first, before it.

The window itself is checked against the real schema in ``tests/db/test_claim_window.py``.
"""

import json
import re
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from shared.exceptions import BusinessRuleViolationError, ValidationError
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_ROOT = Path(__file__).resolve().parents[2]


def _ctx(role: UserRole, user_id: str = "user-1") -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id=user_id, role=role)


# ---------------------------------------------------------------------------
# CU-18: the reminder days follow the grace period
# ---------------------------------------------------------------------------


class TestReminderSchedule:
    @pytest.mark.parametrize(
        ("grace", "first_configured", "expected"),
        [
            (14, 7, (7, 14)),  # the default: halfway and the last free day (was day 13, a day early)
            (7, 7, (3, 7)),  # the configured day is not before the last free day: halfway instead
            (7, 13, (3, 7)),  # the old day-13 default with a 7-day grace period no longer lands after fees began
            (30, 5, (5, 30)),
            (2, 10, (1, 2)),
            (1, 7, (None, 1)),  # one free day: room only for the final reminder
            (0, 7, (None, None)),  # no free storage, nothing to remind about
        ],
    )
    def test_days(self, grace: int, first_configured: int, expected: tuple) -> None:
        from services.scheduled.storage_reminders import reminder_schedule

        assert reminder_schedule(grace, first_configured) == expected

    def test_the_final_reminder_is_the_last_day_without_a_fee(self) -> None:
        """The storage job charges once more than ``grace`` days have passed, so from the day after the reminder."""
        from services.scheduled import storage_fee
        from services.scheduled.storage_reminders import reminder_schedule

        grace = 10
        _, final_day = reminder_schedule(grace, 7)
        today = date.today()

        def note(days_since: int) -> dict:
            started = datetime.combine(today - timedelta(days=days_since), time(12), tzinfo=UTC)
            return {"id": "n1", "billing_id": "b1", "total_cartons": 1, "_precomputed_picked": 0, "created_at": started}

        assert storage_fee._accrue_for_note(TENANT_ID, note(final_day), grace, 500, today) is False
        with patch.object(storage_fee, "tenant_transaction", side_effect=RuntimeError("would charge")):
            with pytest.raises(RuntimeError, match="would charge"):
                storage_fee._accrue_for_note(TENANT_ID, note(final_day + 1), grace, 500, today)

    def test_a_tenant_with_a_short_grace_period_gets_the_final_reminder_on_its_last_free_day(self) -> None:
        from services.scheduled import storage_reminders

        created = datetime.combine(date.today() - timedelta(days=7), time(12), tzinfo=UTC)
        note = {"id": "n1", "customer_id": "c1", "reference_number": "RN-1", "total_cartons": 3, "created_at": created}
        with (
            patch.object(storage_reminders, "_get_storage_fee_config", return_value={"enabled": True, "grace_period_days": 7}),
            patch.object(storage_reminders, "_get_reminder_config", return_value={"storage_first_reminder": 7}),
            patch.object(storage_reminders, "_get_active_release_notes", return_value=[note]),
            patch.object(storage_reminders, "_sum_cartons_picked", return_value=0),
            patch.object(storage_reminders, "_get_customer_contact", return_value={"phone": "+2348000000000"}),
            patch.object(storage_reminders, "enqueue_notification") as enqueue,
            patch.object(storage_reminders, "datetime") as fake_datetime,
        ):
            fake_datetime.now.return_value = datetime.combine(date.today(), time(8), tzinfo=UTC)
            sent = storage_reminders._process_tenant(TENANT_ID)

        assert sent == 1
        assert enqueue.call_args.kwargs["template_id"] == "storage_final_reminder"

    def test_no_reminders_without_a_grace_period(self) -> None:
        from services.scheduled import storage_reminders

        with (
            patch.object(storage_reminders, "_get_storage_fee_config", return_value={"enabled": True, "grace_period_days": 0}),
            patch.object(storage_reminders, "_get_reminder_config", return_value={"storage_first_reminder": 7}),
            patch.object(storage_reminders, "_get_active_release_notes") as notes,
        ):
            assert storage_reminders._process_tenant(TENANT_ID) == 0

        notes.assert_not_called()


# ---------------------------------------------------------------------------
# Policy values
# ---------------------------------------------------------------------------


class TestPolicyValidation:
    def _validate(self, key: str, value: dict) -> dict:
        from services.tenant_management.policies import _validate_policy_value

        return _validate_policy_value(key, value)

    def test_claims_window(self) -> None:
        assert self._validate("claims", {"window_days": 14}) == {"window_days": 14}
        assert self._validate("claims", {"window_days": "30"}) == {"window_days": 30}
        assert self._validate("claims", {}) == {"window_days": 7}

    @pytest.mark.parametrize("bad", [0, 366, 2.5, "x", True, None, [7]])
    def test_claims_window_rejects(self, bad: object) -> None:
        with pytest.raises(ValidationError):
            self._validate("claims", {"window_days": bad})

    def test_release_note_validity_may_follow_the_grace_period(self) -> None:
        assert self._validate("release_note", {"validity_days": None}) == {"validity_days": None}
        assert self._validate("release_note", {}) == {"validity_days": None}
        assert self._validate("release_note", {"validity_days": 21}) == {"validity_days": 21}
        with pytest.raises(ValidationError):
            self._validate("release_note", {"validity_days": 0})

    def test_reminder_days_keeps_only_the_first_reminder(self) -> None:
        assert self._validate("reminder_days", {"storage_first_reminder": 5, "storage_final_reminder": 9}) == {
            "storage_first_reminder": 5
        }
        with pytest.raises(ValidationError):
            self._validate("reminder_days", {"storage_first_reminder": 0})

    def test_the_new_keys_are_policies(self) -> None:
        from shared.tenant_policies import POLICY_DEFAULTS, POLICY_KEYS

        assert {"claims", "release_note"} <= set(POLICY_KEYS)
        assert POLICY_DEFAULTS["claims"] == {"window_days": 7}
        assert POLICY_DEFAULTS["release_note"] == {"validity_days": None}

    def test_the_latest_policy_key_check_allows_every_policy_key(self) -> None:
        """The newest migration that rewrites the ``policy_key`` CHECK must list every key in ``POLICY_KEYS``."""
        from shared.tenant_policies import POLICY_KEYS

        sources = sorted(
            (path for path in (_ROOT / "migrations/versions").glob("*.py") if "_POLICY_KEYS_AFTER" in path.read_text()),
            key=lambda path: int(path.name.split("_", 1)[0]),
        )
        source = sources[-1].read_text()
        before = source.split("_POLICY_KEYS_AFTER =")[0].split("_POLICY_KEYS_BEFORE =")[1]
        after = source.split("_POLICY_KEYS_AFTER =")[1].split("\n\n")[0]
        listed = set(re.findall(r'"(\w+)"', before + after))
        assert listed == set(POLICY_KEYS)


# ---------------------------------------------------------------------------
# NS-04: release note validity
# ---------------------------------------------------------------------------


class TestReleaseNoteValidity:
    def _validity(self, release_note: dict, storage_fee: dict) -> int:
        from shared import tenant_policies

        def resolve(_tenant: str, key: str, _as_of: date | None = None) -> dict:
            return {"release_note": release_note, "storage_fee": storage_fee}[key]

        with patch.object(tenant_policies, "resolve_policy_for_date", side_effect=resolve):
            return tenant_policies.release_note_validity_days(TENANT_ID)

    def test_set_validity_wins(self) -> None:
        assert self._validity({"validity_days": 30}, {"grace_period_days": 14}) == 30

    def test_unset_follows_the_grace_period(self) -> None:
        assert self._validity({"validity_days": None}, {"grace_period_days": 21}) == 21

    def test_no_grace_period_falls_back_to_fourteen_days(self) -> None:
        assert self._validity({"validity_days": None}, {"grace_period_days": 0}) == 14

    def test_valid_until_counts_from_the_issue_day(self) -> None:
        from shared import tenant_policies

        with patch.object(tenant_policies, "release_note_validity_days", return_value=21):
            assert tenant_policies.release_note_valid_until(TENANT_ID, date(2026, 12, 1)) == date(2026, 12, 22)

    def test_no_path_issues_a_note_with_a_fixed_fourteen_days(self) -> None:
        source = (_ROOT / "services/payment_release/service.py").read_text()

        assert "timedelta(days=14)" not in source
        # Issue, split and reissue: each note's valid_until comes from the tenant policy.
        assert source.count('"valid_until": release_note_valid_until(tenant_id, date.today())') == 3


# ---------------------------------------------------------------------------
# CU-13: file_claim applies the window
# ---------------------------------------------------------------------------


def _file(role: UserRole, *, last_pickup: date | None, late_reason: str | None = None, window: int = 7):
    from services.claims import service
    from services.claims.models import FileDamageClaimRequest

    req = FileDamageClaimRequest(container_id="container-001", description="Crushed", late_reason=late_reason)
    created = {"id": "claim-1", "status": "filed", "container_id": "container-uuid", "customer_id": "customer-001"}
    with (
        patch.object(service.repo, "get_customer_by_user_id", return_value={"id": "customer-001"}),
        patch.object(service.repo, "resolve_container_id", return_value="container-uuid"),
        patch.object(service.repo, "customer_has_cargo_in_container", return_value=True),
        patch.object(service.repo, "get_container_status", return_value="at_warehouse"),
        patch.object(service.repo, "latest_pickup_date", return_value=last_pickup),
        patch.object(service, "resolve_policy_for_date", return_value={"window_days": window}),
        patch.object(service.repo, "get_next_claim_reference", return_value="DC-1"),
        patch.object(service.repo, "create_damage_claim", side_effect=lambda _t, data: {**created, **data}) as create,
        patch.object(service, "log_audit") as audit,
        patch.object(service, "publish_event"),
        patch.object(service, "notify_staff"),
    ):
        result = service.file_claim(
            TENANT_ID,
            req,
            actor_id="user-1",
            ctx=_ctx(role),
            customer_id_override=None if role == UserRole.CUSTOMER else "customer-001",
        )
    return result, create.call_args[0][1], audit.call_args.kwargs


class TestFileClaimWindow:
    _today = datetime.now(UTC).date()

    def test_on_time_claim(self) -> None:
        result, data, audit = _file(UserRole.CUSTOMER, last_pickup=self._today - timedelta(days=7))

        assert data["late_reason"] is None
        assert result["filed_late"] is False
        assert "filed_late" not in audit["after_state"]

    def test_customer_after_the_window(self) -> None:
        with pytest.raises(BusinessRuleViolationError) as exc:
            _file(UserRole.CUSTOMER, last_pickup=self._today - timedelta(days=8))

        assert exc.value.rule_id == "CLAIM_WINDOW_CLOSED"

    def test_the_tenant_window_length_is_used(self) -> None:
        _file(UserRole.CUSTOMER, last_pickup=self._today - timedelta(days=20), window=30)

        with pytest.raises(BusinessRuleViolationError) as exc:
            _file(UserRole.CUSTOMER, last_pickup=self._today - timedelta(days=4), window=3)
        assert "within 3 days" in exc.value.message

    def test_nothing_collected_yet(self) -> None:
        result, _, _ = _file(UserRole.CUSTOMER, last_pickup=None)

        assert result["filed_late"] is False

    def test_staff_late_without_a_reason(self) -> None:
        with pytest.raises(BusinessRuleViolationError) as exc:
            _file(UserRole.NIGERIA_OFFICE_STAFF, last_pickup=self._today - timedelta(days=30))

        assert exc.value.rule_id == "LATE_REASON_REQUIRED"

    def test_staff_late_with_a_reason_is_stored_and_audited(self) -> None:
        result, data, audit = _file(
            UserRole.NIGERIA_OFFICE_STAFF, last_pickup=self._today - timedelta(days=30), late_reason=" Abroad "
        )

        assert data["late_reason"] == "Abroad"
        assert result["filed_late"] is True
        assert audit["after_state"]["filed_late"] is True
        assert audit["after_state"]["late_reason"] == "Abroad"

    def test_a_tenant_admin_files_as_staff(self) -> None:
        """Admins were shown "Log claim" but refused by the API; they file on a customer's behalf like staff."""
        from services.claims.handler import _CLAIM_ROLES

        assert UserRole.TENANT_ADMIN in _CLAIM_ROLES
        _, data, _ = _file(UserRole.TENANT_ADMIN, last_pickup=self._today - timedelta(days=30), late_reason="Abroad")
        assert data["customer_id"] == "customer-001"
        assert data["late_reason"] == "Abroad"
        with pytest.raises(BusinessRuleViolationError) as exc:
            _file(UserRole.TENANT_ADMIN, last_pickup=self._today - timedelta(days=30))
        assert exc.value.rule_id == "LATE_REASON_REQUIRED"

    def test_the_request_limits_the_reason_length(self) -> None:
        from pydantic import ValidationError as PydanticValidationError

        from services.claims.models import FileDamageClaimRequest

        with pytest.raises(PydanticValidationError):
            FileDamageClaimRequest(container_id="c", description="d", late_reason="x" * 1001)


class TestClaimPolicyRoute:
    def _event(self, method: str = "GET") -> dict:
        return {
            "requestContext": {
                "requestId": "req-policy",
                "http": {"method": method, "path": "/v1/claims/policy"},
                "authorizer": {"claims": {"sub": "user-1", "custom:tenant_id": TENANT_ID}},
                "identity": {"sourceIp": "127.0.0.1"},
            },
            "headers": {},
            "body": "{}" if method == "GET" else json.dumps({}),
            "queryStringParameters": {},
            "pathParameters": {},
        }

    @pytest.mark.parametrize("role", [UserRole.CUSTOMER, UserRole.NIGERIA_OFFICE_STAFF, UserRole.TENANT_ADMIN])
    def test_claim_readers_get_the_window(self, role: UserRole) -> None:
        from services.claims import handler, service

        with (
            patch("services.claims.handler.get_tenant_context", return_value=_ctx(role)),
            patch.object(service, "resolve_policy_for_date", return_value={"window_days": 10}),
        ):
            resp = handler.lambda_handler(self._event(), None)

        assert resp["statusCode"] == 200
        assert json.loads(resp["body"])["data"] == {"window_days": 10, "starts": "pickup"}

    def test_china_staff_are_refused(self) -> None:
        from services.claims import handler

        with patch("services.claims.handler.get_tenant_context", return_value=_ctx(UserRole.CHINA_OFFICE_STAFF)):
            resp = handler.lambda_handler(self._event(), None)

        assert resp["statusCode"] == 403

    def test_only_get(self) -> None:
        from services.claims import handler

        with patch("services.claims.handler.get_tenant_context", return_value=_ctx(UserRole.CUSTOMER)):
            resp = handler.lambda_handler(self._event("POST"), None)

        assert resp["statusCode"] == 404

    def test_the_gateway_routes_it(self) -> None:
        source = (_ROOT / "infrastructure/aws/modules/api-gateway/main.tf").read_text()

        assert '"GET /v1/claims/policy"' in source
