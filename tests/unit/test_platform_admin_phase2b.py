"""Platform admin audit, Phase 2b: structured suspension, Tenant 360, notes and contacts (C-05, C-10, PA-17, PA-18).

The SQL itself runs against a real database in ``tests/db/test_tenant_support_tables.py``; these tests cover the
decisions around it with the database calls mocked.
"""

import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import psycopg2.errors
import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.exceptions import (
    BusinessRuleViolationError,
    InsufficientPermissionsError,
    ResourceNotFoundError,
    ValidationError,
)
from shared.tenant_context import TenantContext, UserRole

NOW = datetime(2026, 11, 29, 9, tzinfo=UTC)
TENANT_ID = "11111111-1111-1111-1111-111111111111"
SUSPENSION_ID = "55555555-5555-5555-5555-555555555555"
NOTE_ID = "66666666-6666-6666-6666-666666666666"
CONTACT_ID = "77777777-7777-7777-7777-777777777777"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER = "aaaaaaaa-0000-0000-0000-000000000002"
INTERNAL_REASON = "Chargeback fraud flagged by Paystack risk team"


def _tenant(**overrides) -> dict:
    base = {
        "id": TENANT_ID,
        "company_name": "Acme Logistics",
        "slug": "acme",
        "status": "active",
        "subscription_tier": "business",
        "primary_contact_email": "owner@acme.test",
        "primary_contact_phone": None,
    }
    return {**base, **overrides}


def _suspension(**overrides) -> dict:
    base = {
        "id": SUSPENSION_ID,
        "tenant_id": TENANT_ID,
        "category": "non_payment",
        "reason": INTERNAL_REASON,
        "status": "active",
        "effective_at": NOW,
        "notify_tenant": True,
        "requested_by_name": "Ada",
        "requested_at": NOW,
        "started_at": NOW,
        "ended_at": None,
        "ended_by_name": None,
        "end_reason": None,
    }
    return {**base, **overrides}


class _SuspensionDb:
    """Stands in for the suspension module's SQL: records each statement, answers from simple rules."""

    def __init__(self, tenant: dict, *, insert_error: Exception | None = None) -> None:
        self.tenant = tenant
        self.insert_error = insert_error
        self.statements: list[tuple[str, dict]] = []
        self.inserted: dict | None = None

    def write(self, _scope: str, query: str, params: dict | None = None) -> dict | None:
        params = params or {}
        self.statements.append((query, params))
        if "INSERT INTO tenant_suspension" in query:
            if self.insert_error:
                raise self.insert_error
            self.inserted = _suspension(
                status=params["status"],
                category=params["category"],
                reason=params["reason"],
                effective_at=params["effective_at"],
                notify_tenant=params["notify"],
                started_at=params["started_at"],
            )
            return self.inserted
        if "UPDATE tenant SET status = 'suspended'" in query:
            return {**self.tenant, "status": "suspended"} if self.tenant["status"] == "active" else None
        return None

    def read(self, _scope: str, query: str, params: dict | None = None) -> list[dict]:
        return [self.inserted] if self.inserted and "WHERE s.id" in query else []


@pytest.fixture
def sdb():
    """Patch suspensions' collaborators; yields (db, mocks)."""
    from services.tenant_management import suspensions

    def make(tenant: dict | None = None, **kwargs):
        db = _SuspensionDb(tenant or _tenant(), **kwargs)
        mocks = {
            "audit": MagicMock(),
            "email": MagicMock(return_value=True),
            "notify": MagicMock(),
            "publish": MagicMock(),
            "admins": MagicMock(
                return_value=[
                    {"id": "u1", "email": "owner@acme.test", "full_name": "Owner"},  # the primary contact: skipped
                    {"id": "u2", "email": "ops@acme.test", "full_name": "Ops Lead"},
                ]
            ),
        }
        patches = [
            patch.object(suspensions.repo, "get_tenant_by_id", return_value=db.tenant),
            patch.object(suspensions.repo, "insert_platform_audit", mocks["audit"]),
            patch.object(suspensions, "tenant_transaction", lambda _scope: nullcontext()),
            patch.object(suspensions, "execute_write_with_tenant", side_effect=db.write),
            patch.object(suspensions, "execute_with_tenant", side_effect=db.read),
            patch.object(suspensions, "publish_event", mocks["publish"]),
            patch("shared.tenant_admins.active_tenant_admins", mocks["admins"]),
            patch("shared.tenant_admins.send_platform_email", mocks["email"]),
            patch("shared.notifications.enqueue_notifications", mocks["notify"]),
            patch("services.tenant_management.impersonation.end_all_sessions_for_tenant"),
        ]
        for p in patches:
            p.start()
        started.extend(patches)
        return db, mocks

    started: list = []
    yield make
    for p in started:
        p.stop()


def _audit_actions(audit: MagicMock) -> list[str]:
    return [str(c.kwargs["action"]) for c in audit.call_args_list]


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class TestModels:
    def test_a_suspension_defaults_to_other_and_to_notifying(self):
        from services.tenant_management.models import SuspendTenantRequest

        req = SuspendTenantRequest(reason="  late  ")
        assert (req.category, req.reason, req.effective_at, req.notify_tenant) == ("other", "late", None, True)

    @pytest.mark.parametrize(
        "body",
        [
            {"reason": "   "},
            {"reason": "x", "category": "unpaid"},
            {"reason": "x", "effective_at": "2026-12-01T09:00:00"},  # no timezone
            {"reason": "x", "grace_days": 3},  # unknown field
        ],
    )
    def test_bad_suspension_bodies_are_refused(self, body):
        from services.tenant_management.models import SuspendTenantRequest

        with pytest.raises(PydanticValidationError):
            SuspendTenantRequest(**body)

    def test_a_contact_needs_an_email_or_a_phone(self):
        from services.tenant_management.models import CreateTenantContactRequest

        with pytest.raises(PydanticValidationError):
            CreateTenantContactRequest(name="Ada", role="owner", email="  ", phone="")
        ok = CreateTenantContactRequest(name=" Ada ", role="billing", email=" Ada@Acme.TEST ")
        assert (ok.name, ok.email, ok.phone) == ("Ada", "ada@acme.test", None)

    @pytest.mark.parametrize("field,value", [("email", "not-an-email"), ("phone", "call me"), ("phone", "12")])
    def test_contact_channels_are_checked(self, field, value):
        from services.tenant_management.models import CreateTenantContactRequest

        with pytest.raises(PydanticValidationError):
            CreateTenantContactRequest(name="Ada", role="owner", **{field: value})

    def test_an_update_must_change_something(self):
        from services.tenant_management.models import UpdateTenantContactRequest, UpdateTenantNoteRequest

        with pytest.raises(PydanticValidationError):
            UpdateTenantNoteRequest()
        with pytest.raises(PydanticValidationError):
            UpdateTenantContactRequest()
        # An empty string clears the channel: sent, so it counts as a change.
        assert UpdateTenantContactRequest(phone="").model_dump(exclude_unset=True) == {"phone": None}


# ---------------------------------------------------------------------------
# Suspending (C-05)
# ---------------------------------------------------------------------------


class TestSuspend:
    def test_now_suspends_the_tenant_and_records_an_active_suspension(self, sdb):
        from services.tenant_management import suspensions

        _db, mocks = sdb()
        result = suspensions.suspend_tenant(TENANT_ID, INTERNAL_REASON, "sub", category="abuse", platform_user_id=AUTHOR, now=NOW)
        assert result["tenant"]["status"] == "suspended"
        assert result["suspension"]["status"] == "active"
        assert _audit_actions(mocks["audit"]) == ["TENANT_SUSPENDED"]
        details = mocks["audit"].call_args.kwargs["details"]
        assert (details["category"], details["reason"]) == ("abuse", INTERNAL_REASON)
        mocks["publish"].assert_called_once()

    def test_notices_name_the_category_never_the_internal_reason(self, sdb):
        from services.tenant_management import suspensions

        _, mocks = sdb()
        suspensions.suspend_tenant(TENANT_ID, INTERNAL_REASON, "sub", category="non_payment", now=NOW)
        assert mocks["notify"].call_args.kwargs["template_data"] == {"reason": "Non-payment"}
        # The primary contact already has the template notice; the other admin is emailed.
        assert [c.args[0] for c in mocks["email"].call_args_list] == ["ops@acme.test"]
        subject, body = mocks["email"].call_args.args[1:]
        assert "suspended" in subject and "Non-payment" in body
        assert INTERNAL_REASON not in subject + body

    def test_a_future_start_schedules_it_and_leaves_the_tenant_working(self, sdb):
        from services.tenant_management import suspensions

        db, mocks = sdb()
        when = NOW + timedelta(days=7)
        result = suspensions.suspend_tenant(TENANT_ID, "Unpaid", "sub", category="non_payment", effective_at=when, now=NOW)
        assert result["tenant"]["status"] == "active"
        assert (result["suspension"]["status"], result["suspension"]["effective_at"]) == ("scheduled", when)
        assert not any("UPDATE tenant SET" in q for q, _ in db.statements)
        assert _audit_actions(mocks["audit"]) == ["TENANT_SUSPENSION_SCHEDULED"]
        mocks["notify"].assert_not_called()  # the template says "has been suspended": not yet
        assert "06 Dec 2026" in mocks["email"].call_args.args[1]

    def test_a_start_within_a_minute_counts_as_now(self, sdb):
        from services.tenant_management import suspensions

        sdb()
        result = suspensions.suspend_tenant(TENANT_ID, "x", "sub", effective_at=NOW + timedelta(seconds=30), now=NOW)
        assert result["suspension"]["status"] == "active"

    def test_no_notices_when_the_admin_turns_them_off(self, sdb):
        from services.tenant_management import suspensions

        _, mocks = sdb()
        suspensions.suspend_tenant(TENANT_ID, "x", "sub", category="security", notify_tenant=False, now=NOW)
        mocks["notify"].assert_not_called()
        mocks["email"].assert_not_called()

    def test_more_than_ninety_days_ahead_is_refused(self, sdb):
        from services.tenant_management import suspensions

        sdb()
        with pytest.raises(ValidationError):
            suspensions.suspend_tenant(TENANT_ID, "x", "sub", effective_at=NOW + timedelta(days=91), now=NOW)

    def test_a_second_open_suspension_is_refused(self, sdb):
        from services.tenant_management import suspensions

        sdb(insert_error=psycopg2.errors.UniqueViolation())
        with pytest.raises(BusinessRuleViolationError, match="already has a suspension scheduled"):
            suspensions.suspend_tenant(TENANT_ID, "x", "sub", effective_at=NOW + timedelta(days=2), now=NOW)

    def test_only_an_active_tenant_can_be_suspended(self, sdb):
        from services.tenant_management import suspensions

        sdb(_tenant(status="suspended"))
        with pytest.raises(BusinessRuleViolationError):
            suspensions.suspend_tenant(TENANT_ID, "x", "sub", now=NOW)

    def test_a_failed_notice_never_fails_the_suspension(self, sdb):
        from services.tenant_management import suspensions

        _, mocks = sdb()
        mocks["admins"].side_effect = RuntimeError("db blip")
        mocks["notify"].side_effect = RuntimeError("sqs down")
        result = suspensions.suspend_tenant(TENANT_ID, "x", "sub", now=NOW)
        assert result["tenant"]["status"] == "suspended"


class TestCancelAndLift:
    def test_cancel_closes_the_scheduled_row_and_tells_the_admins(self, sdb):
        from services.tenant_management import suspensions

        _db, mocks = sdb()
        scheduled = _suspension(status="cancelled", effective_at=NOW + timedelta(days=3))
        with patch.object(suspensions, "execute_write_with_tenant", return_value=scheduled) as write:
            result = suspensions.cancel_scheduled_suspension(TENANT_ID, "sub", platform_user_id=AUTHOR, now=NOW)
        assert "status = 'scheduled'" in write.call_args.args[1]
        assert result["status"] == "cancelled"
        assert _audit_actions(mocks["audit"]) == ["TENANT_SUSPENSION_CANCELLED"]
        assert "will not be suspended" in mocks["email"].call_args.args[1]

    def test_cancel_without_a_scheduled_suspension_is_not_found(self, sdb):
        from services.tenant_management import suspensions

        sdb()
        with patch.object(suspensions, "execute_write_with_tenant", return_value=None):
            with pytest.raises(ResourceNotFoundError):
                suspensions.cancel_scheduled_suspension(TENANT_ID, "sub", now=NOW)

    def test_lifting_ends_the_active_suspension(self, sdb):
        from services.tenant_management import suspensions

        _, mocks = sdb(_tenant(status="suspended"))
        with (
            patch.object(suspensions.repo, "set_tenant_status", return_value=_tenant()),
            patch.object(suspensions, "execute_write_with_tenant", return_value={"id": SUSPENSION_ID}) as write,
        ):
            result = suspensions.activate_tenant(TENANT_ID, "sub", platform_user_id=AUTHOR, now=NOW)
        assert result["status"] == "active"
        query, params = write.call_args.args[1:]
        assert "end_reason = 'lifted'" in query and params["by"] == AUTHOR
        assert mocks["audit"].call_args.kwargs["details"] == {"suspension_id": SUSPENSION_ID}

    def test_offboarding_closes_whatever_is_open(self):
        from services.tenant_management import suspensions

        with patch.object(suspensions, "execute_write_with_tenant") as write:
            suspensions.close_for_offboarding(TENANT_ID, now=NOW)
        query = write.call_args.args[1]
        assert "end_reason = 'offboarded'" in query and "IN ('scheduled', 'active')" in query

    def test_offboard_tenant_closes_the_open_suspension_in_its_transaction(self):
        from services.tenant_management import service, tenants

        with (
            patch.object(service.repo, "get_tenant_by_id", return_value=_tenant(status="suspended")),
            patch.object(service.repo, "set_tenant_status", return_value=_tenant(status="offboarded")),
            patch.object(service.repo, "list_users", return_value=[]),
            patch.object(service.repo, "insert_platform_audit"),
            patch.object(tenants.tenant_export, "queue_export", return_value={"id": "x"}),
            patch("services.tenant_management.suspensions.close_for_offboarding") as close,
            patch("services.tenant_management.impersonation.end_all_sessions_for_tenant"),
        ):
            service.offboard_tenant(TENANT_ID, actor_id="sub", reason="Contract ended")
        close.assert_called_once_with(TENANT_ID)


class TestApplyDue:
    def _run(self, sdb, tenant: dict, claimed: dict | None):
        from services.tenant_management import suspensions

        db, mocks = sdb(tenant)

        def write(_scope, query, params=None):
            if "SET status = 'active', started_at" in query:
                return claimed
            return db.write(_scope, query, params)

        with (
            patch.object(suspensions, "execute_with_tenant", return_value=[{"id": SUSPENSION_ID}]),
            patch.object(suspensions, "execute_write_with_tenant", side_effect=write),
        ):
            return suspensions.apply_due(NOW), db, mocks

    def test_a_due_suspension_takes_hold(self, sdb):
        counts, _, mocks = self._run(sdb, _tenant(), _suspension(status="active"))
        assert counts == {"applied": 1, "cancelled": 0, "failed": 0}
        assert _audit_actions(mocks["audit"]) == ["TENANT_SUSPENDED"]
        assert mocks["audit"].call_args.kwargs["actor_id"] is None  # the job, not a person

    def test_a_tenant_no_longer_active_cancels_it(self, sdb):
        counts, db, mocks = self._run(sdb, _tenant(status="offboarded"), _suspension(status="active"))
        assert counts == {"applied": 0, "cancelled": 1, "failed": 0}
        assert any("tenant_not_active" in q for q, _ in db.statements)
        mocks["audit"].assert_not_called()

    def test_one_already_taken_by_another_run_is_skipped(self, sdb):
        counts, _, _ = self._run(sdb, _tenant(), None)
        assert counts == {"applied": 0, "cancelled": 0, "failed": 0}

    def test_a_failure_is_counted_and_the_rest_continue(self, sdb):
        from services.tenant_management import suspensions

        sdb()
        with (
            patch.object(suspensions, "execute_with_tenant", return_value=[{"id": "a"}, {"id": "b"}]),
            patch.object(suspensions, "_apply_one", side_effect=[RuntimeError("boom"), "applied"]),
        ):
            assert suspensions.apply_due(NOW) == {"applied": 1, "cancelled": 0, "failed": 1}

    def test_the_fifteen_minute_job_applies_them(self):
        from services.scheduled import platform_approvals

        with (
            patch("services.tenant_management.approvals.run_due", return_value={"executed": 0, "failed": 0, "expired": 0}),
            patch(
                "services.tenant_management.suspensions.apply_due",
                return_value={"applied": 2, "cancelled": 1, "failed": 0},
            ),
        ):
            result = platform_approvals.lambda_handler.__wrapped__({}, None)
        assert (result["suspensions_applied"], result["suspensions_cancelled"], result["suspensions_failed"]) == (2, 1, 0)


# ---------------------------------------------------------------------------
# Notes and contacts (C-10)
# ---------------------------------------------------------------------------


def _ctx(platform_user_id: str = AUTHOR, role: str = "support") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM",
        user_id="00000000-0000-0000-0000-00000000000a",
        role=UserRole.PLATFORM_ADMIN,
        platform_user_id=platform_user_id,
        platform_role=role,
    )


def _note(author: str = AUTHOR) -> dict:
    return {
        "id": NOTE_ID,
        "tenant_id": TENANT_ID,
        "body": "Prefers WhatsApp",
        "pinned": False,
        "author_id": author,
        "author_name": "Ada",
        "created_at": NOW,
        "updated_at": NOW,
    }


@pytest.fixture
def support_db():
    from services.tenant_management import tenant_support

    audit = MagicMock()
    with (
        patch.object(tenant_support.repo, "get_tenant_by_id", return_value=_tenant()),
        patch.object(tenant_support.repo, "insert_platform_audit", audit),
        patch.object(tenant_support, "tenant_transaction", lambda _scope: nullcontext()),
        patch.object(tenant_support, "execute_with_tenant", return_value=[_note()]),
        patch.object(tenant_support, "execute_write_with_tenant") as write,
    ):
        yield write, audit


class TestNotes:
    def test_adding_a_note_records_its_author_and_audits_no_text(self, support_db):
        from services.tenant_management import tenant_support
        from services.tenant_management.models import CreateTenantNoteRequest

        write, audit = support_db
        write.return_value = {"id": NOTE_ID}
        note = tenant_support.add_note(TENANT_ID, CreateTenantNoteRequest(body="Prefers WhatsApp"), _ctx())
        assert note["id"] == NOTE_ID
        assert write.call_args.args[2]["author_id"] == AUTHOR
        details = audit.call_args.kwargs["details"]
        assert details == {"note_id": NOTE_ID, "pinned": False, "length": len("Prefers WhatsApp")}

    def test_anyone_with_support_can_pin_but_only_the_author_can_reword(self, support_db):
        from services.tenant_management import tenant_support
        from services.tenant_management.models import UpdateTenantNoteRequest

        write, audit = support_db
        write.return_value = {"id": NOTE_ID}
        tenant_support.update_note(TENANT_ID, NOTE_ID, UpdateTenantNoteRequest(pinned=True), _ctx(OTHER))
        assert audit.call_args.kwargs["details"] == {"note_id": NOTE_ID, "fields": ["pinned"]}
        with pytest.raises(InsufficientPermissionsError):
            tenant_support.update_note(TENANT_ID, NOTE_ID, UpdateTenantNoteRequest(body="new"), _ctx(OTHER))

    def test_an_owner_can_delete_anyones_note_but_others_cannot(self, support_db):
        from services.tenant_management import tenant_support

        write, _ = support_db
        write.return_value = {"id": NOTE_ID}
        with pytest.raises(InsufficientPermissionsError):
            tenant_support.delete_note(TENANT_ID, NOTE_ID, _ctx(OTHER, role="admin"))
        assert tenant_support.delete_note(TENANT_ID, NOTE_ID, _ctx(OTHER, role="owner")) == {"id": NOTE_ID, "deleted": True}

    def test_a_note_of_another_tenant_is_not_found(self, support_db):
        from services.tenant_management import tenant_support

        with patch.object(tenant_support, "execute_with_tenant", return_value=[]):
            with pytest.raises(ResourceNotFoundError):
                tenant_support.delete_note(TENANT_ID, NOTE_ID, _ctx())


def _contact_row(**overrides) -> dict:
    base = {
        "id": CONTACT_ID,
        "tenant_id": TENANT_ID,
        "name": "Ada Obi",
        "role": "billing",
        "email": "ada@acme.test",
        "phone": None,
        "is_primary": True,
        "notes": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    return {**base, **overrides}


class TestContacts:
    def test_a_new_primary_contact_unmarks_the_old_one_first(self, support_db):
        from services.tenant_management import tenant_support
        from services.tenant_management.models import CreateTenantContactRequest

        write, audit = support_db
        write.side_effect = [None, _contact_row()]
        contact = tenant_support.add_contact(
            TENANT_ID, CreateTenantContactRequest(name="Ada Obi", role="billing", email="ada@acme.test", is_primary=True), _ctx()
        )
        assert "SET is_primary = FALSE" in write.call_args_list[0].args[1]
        assert contact["is_primary"] is True
        # Ids and roles only: no name, email or phone in the audit row.
        details = audit.call_args.kwargs["details"]
        assert details == {"contact_id": CONTACT_ID, "role": "billing", "is_primary": True}

    def test_an_update_sets_only_the_fields_sent(self, support_db):
        from services.tenant_management import tenant_support
        from services.tenant_management.models import UpdateTenantContactRequest

        write, audit = support_db
        write.return_value = _contact_row(phone="+234 800 000 0000", email=None)
        tenant_support.update_contact(
            TENANT_ID, CONTACT_ID, UpdateTenantContactRequest(email="", phone="+234 800 000 0000"), _ctx()
        )
        query, params = write.call_args.args[1:]
        assert "email = %(email)s" in query and "phone = %(phone)s" in query and "name =" not in query
        assert (params["email"], params["phone"]) == (None, "+234 800 000 0000")
        assert audit.call_args.kwargs["details"]["fields"] == ["email", "phone"]

    def test_clearing_the_last_channel_is_a_validation_error(self, support_db):
        from services.tenant_management import tenant_support
        from services.tenant_management.models import UpdateTenantContactRequest

        write, _ = support_db
        write.side_effect = psycopg2.errors.CheckViolation()
        with pytest.raises(ValidationError, match="email address or a phone number"):
            tenant_support.update_contact(TENANT_ID, CONTACT_ID, UpdateTenantContactRequest(email=""), _ctx())

    def test_a_required_field_cannot_be_sent_empty(self, support_db):
        from services.tenant_management import tenant_support
        from services.tenant_management.models import UpdateTenantContactRequest

        with pytest.raises(ValidationError):
            tenant_support.update_contact(TENANT_ID, CONTACT_ID, UpdateTenantContactRequest(role=None), _ctx())


# ---------------------------------------------------------------------------
# Tenant 360 summary (C-10)
# ---------------------------------------------------------------------------


def _summary_row(**overrides) -> dict:
    base = {
        **_tenant(),
        "created_at": NOW - timedelta(days=100),
        "user_count": 5,
        "health_score": 60,
        "health_band": "watch",
        "health_factors": [{"key": "inactivity", "label": "Inactive", "impact": -40, "detail": "No activity in 30 days."}],
        "health_computed_at": NOW,
        "last_activity_at": NOW - timedelta(days=31),
        "containers_this_month": 3,
        "storage_bytes": 1024,
        "export_status": None,
        "deletion_scheduled_at": None,
    }
    return {**base, **overrides}


def _summary(row: dict, *, suspension: dict | None = None, contact: dict | None = None, counts: dict | None = None):
    from services.tenant_management import tenant360

    def read(_scope, query, params=None):
        if "AS impersonation_sessions" in query:
            return [counts or {"notes": 2, "contacts": 1, "impersonation_sessions": 0, "open_approvals": 0}]
        if "FROM tenant_contact" in query:
            return [contact] if contact else []
        if "FROM platform_audit_log" in query:
            assert "TENANT_SUSPENDED" in params["actions"]
            return [{"id": "e1", "action": "TENANT_CREATED", "created_at": NOW, "details": None, "actor_name": "Ada"}]
        raise AssertionError(query)

    with (
        patch.object(tenant360.repo, "get_tenant_with_metrics", return_value=row),
        patch.object(tenant360, "attach_users_limit", side_effect=lambda rows: rows[0].update(users_limit=5)),
        patch.object(tenant360, "execute_with_tenant", side_effect=read),
        patch.object(tenant360.suspensions, "get_open_suspension", return_value=suspension),
    ):
        return tenant360.get_summary(TENANT_ID)


class TestSummary:
    def test_the_header_and_overview_come_from_one_call(self):
        summary = _summary(_summary_row())
        assert summary["health"]["score"] == 60 and summary["health"]["factors"][0]["key"] == "inactivity"
        assert summary["usage"] == {
            "staff_seats": 5,
            "seat_limit": 5,
            "containers_this_month": 3,
            "storage_bytes": 1024,
            "last_activity_at": NOW - timedelta(days=31),
        }
        assert summary["timeline"][0] == {
            "id": "e1",
            "action": "TENANT_CREATED",
            "at": NOW,
            "actor_name": "Ada",
            "category": None,
            "effective_at": None,
        }
        assert summary["counts"]["notes"] == 2
        assert [i["kind"] for i in summary["open_issues"]] == ["seat_limit"]

    def test_the_primary_contact_falls_back_to_the_tenant_record(self):
        assert _summary(_summary_row())["primary_contact"]["source"] == "tenant"
        contact = {"id": CONTACT_ID, "name": "Ada Obi", "role": "billing", "email": "ada@acme.test", "phone": None}
        primary = _summary(_summary_row(), contact=contact)["primary_contact"]
        assert (primary["name"], primary["source"]) == ("Ada Obi", "contact")

    def test_open_issues_lead_with_the_suspension(self):
        from services.tenant_management.suspensions import _public

        scheduled = _public(_suspension(status="scheduled", effective_at=NOW + timedelta(days=3)))
        issues = _summary(
            _summary_row(user_count=1),
            suspension=scheduled,
            counts={"notes": 0, "contacts": 0, "impersonation_sessions": 0, "open_approvals": 2},
        )["open_issues"]
        assert [(i["kind"], i["severity"]) for i in issues] == [("suspension_scheduled", "warning"), ("open_approvals", "info")]
        assert issues[0]["label"] == "Suspension scheduled: Non-payment"

    def test_an_offboarded_tenant_without_its_export_is_flagged(self):
        row = _summary_row(status="offboarded", deletion_scheduled_at=NOW + timedelta(days=10), export_status="failed")
        issue = _summary(row)["open_issues"][0]
        assert (issue["kind"], issue["severity"]) == ("deletion_scheduled", "error")
        assert "not ready" in issue["label"]

    def test_an_unknown_tenant_is_not_found(self):
        from services.tenant_management import tenant360

        with patch.object(tenant360.repo, "get_tenant_with_metrics", return_value=None):
            with pytest.raises(ResourceNotFoundError):
                tenant360.get_summary(TENANT_ID)

    def test_impersonation_history_marks_live_sessions(self):
        from services.tenant_management import tenant360

        live = {"id": "s1", "started_at": NOW, "expires_at": datetime.now(UTC) + timedelta(minutes=10), "ended_at": None}
        over = {"id": "s2", "started_at": NOW, "expires_at": NOW, "ended_at": NOW, "end_reason": "manual"}
        with (
            patch.object(tenant360.repo, "get_tenant_by_id", return_value=_tenant()),
            patch.object(tenant360, "execute_with_tenant", return_value=[live, over]),
        ):
            sessions = tenant360.list_impersonation_sessions(TENANT_ID)
        assert [s["active"] for s in sessions] == [True, False]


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

    with patch("services.tenant_management.handler.get_tenant_context", return_value=_ctx(role=role)):
        return handler.lambda_handler(event, None)


class TestRoutes:
    @pytest.mark.parametrize(
        ("method", "path", "permission"),
        [
            ("GET", f"/v1/platform/tenants/{TENANT_ID}/summary", "read"),
            ("GET", f"/v1/platform/tenants/{TENANT_ID}/notes", "read"),
            ("POST", f"/v1/platform/tenants/{TENANT_ID}/notes", "support"),
            ("DELETE", f"/v1/platform/tenants/{TENANT_ID}/notes/{NOTE_ID}", "support"),
            ("PATCH", f"/v1/platform/tenants/{TENANT_ID}/contacts/{CONTACT_ID}", "support"),
            ("DELETE", f"/v1/platform/tenants/{TENANT_ID}/suspension", "tenant_lifecycle"),
        ],
    )
    def test_each_route_names_its_permission(self, method, path, permission):
        from services.tenant_management.handler import _required_platform_permission

        assert _required_platform_permission(method, path.strip("/").split("/")) == permission

    def test_the_summary_route(self):
        with patch("services.tenant_management.handler.tenant360.get_summary", return_value={"tenant": {}}) as get:
            resp = _call(_event("GET", f"/v1/platform/tenants/{TENANT_ID}/summary"), role="finance")
        assert resp["statusCode"] == 200
        get.assert_called_once_with(TENANT_ID)

    def test_a_malformed_id_is_not_found_before_any_query(self):
        with patch("services.tenant_management.handler.tenant_support.list_notes") as list_notes:
            resp = _call(_event("GET", "/v1/platform/tenants/not-a-uuid/notes"))
        assert resp["statusCode"] == 404
        list_notes.assert_not_called()

    def test_finance_cannot_add_a_note(self):
        with patch("services.tenant_management.handler.tenant_support.add_note") as add:
            resp = _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/notes", {"body": "hi"}), role="finance")
        assert resp["statusCode"] == 403
        add.assert_not_called()

    def test_support_adds_a_note_and_gets_its_location(self):
        with patch("services.tenant_management.handler.tenant_support.add_note", return_value={"id": NOTE_ID}) as add:
            resp = _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/notes", {"body": "hi", "pinned": True}), "support")
        assert resp["statusCode"] == 201
        assert resp["headers"]["Location"].endswith(f"/notes/{NOTE_ID}")
        assert add.call_args.args[1].pinned is True

    def test_suspend_passes_the_structured_fields_after_step_up(self):
        body = {"category": "non_payment", "reason": "Unpaid", "effective_at": "2026-12-06T09:00:00Z", "notify_tenant": False}
        with (
            patch("services.tenant_management.handler.step_up.require_step_up") as step_up,
            patch(
                "services.tenant_management.handler.service.suspend_tenant", return_value={"tenant": {}, "suspension": {}}
            ) as suspend,
        ):
            resp = _call(_event("PATCH", f"/v1/platform/tenants/{TENANT_ID}/suspend", body))
        assert resp["statusCode"] == 200
        step_up.assert_called_once()
        kwargs = suspend.call_args.kwargs
        assert (kwargs["category"], kwargs["notify_tenant"], kwargs["platform_user_id"]) == ("non_payment", False, AUTHOR)
        assert kwargs["effective_at"] == datetime(2026, 12, 6, 9, tzinfo=UTC)

    def test_cancelling_a_scheduled_suspension(self):
        with patch("services.tenant_management.handler.service.cancel_scheduled_suspension", return_value={}) as cancel:
            resp = _call(_event("DELETE", f"/v1/platform/tenants/{TENANT_ID}/suspension"))
        assert resp["statusCode"] == 200
        assert cancel.call_args.kwargs["platform_user_id"] == AUTHOR


# ---------------------------------------------------------------------------
# The tenant-admin lookup (bug found on the way: a join on a column that does not exist)
# ---------------------------------------------------------------------------


class TestActiveTenantAdmins:
    def test_joins_extra_roles_on_tenant_user_id(self):
        from shared import tenant_admins

        assert "tur.tenant_user_id = tu.id" in tenant_admins._ACTIVE_ADMINS_SQL
        assert "tur.user_id" not in tenant_admins._ACTIVE_ADMINS_SQL

    def test_reads_under_the_scope_asked_for(self):
        from shared import tenant_admins

        with patch.object(tenant_admins, "execute_with_tenant", return_value=[]) as read:
            tenant_admins.active_tenant_admins(TENANT_ID)
            tenant_admins.active_tenant_admins(TENANT_ID, scope="PLATFORM")
        assert [c.args[0] for c in read.call_args_list] == [TENANT_ID, "PLATFORM"]

    def test_no_copy_of_the_broken_join_is_left(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        offenders = [
            str(p.relative_to(root))
            for folder in ("shared", "services")
            for p in (root / folder).rglob("*.py")
            if "tur.user_id" in p.read_text()
        ]
        assert offenders == []
