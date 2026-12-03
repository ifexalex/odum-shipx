"""Platform admin audit, Phase 4b: trials and dunning (C-04, C-14, PA-15, PA-18; decision D8).

Trials end on their date with reminders 7 days and 1 day before; an overdue invoice produces reminders, then a proposed
suspension that a person approves. Nothing suspends a tenant for non-payment on its own.
"""

import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.exceptions import BusinessRuleViolationError, SelfApprovalForbiddenError, ValidationError
from shared.tenant_context import TenantContext, UserRole

SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
INVOICE_ID = "77777777-7777-7777-7777-777777777777"
APPROVAL_ID = "99999999-9999-9999-9999-999999999999"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TODAY = NOW.date()


def _platform(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


def _trial(**overrides):
    return {
        "tenant_id": TENANT_ID,
        "status": "trialing",
        "trial_ends_at": NOW + timedelta(days=6),
        "trial_reminders_sent": 0,
        "company_name": "Acme Freight",
        "slug": "acme",
        "tenant_status": "active",
        "primary_contact_email": "owner@acme.test",
        "plan_name": "Business",
        **overrides,
    }


def _invoice(**overrides):
    return {
        "id": INVOICE_ID,
        "tenant_id": TENANT_ID,
        "number": "SX-2026-00007",
        "amount_minor": 29900,
        "currency": "USD",
        "due_at": TODAY - timedelta(days=1),
        "dunning_stage": 0,
        "dunning_last_at": None,
        "company_name": "Acme Freight",
        "slug": "acme",
        "tenant_status": "active",
        "primary_contact_email": "owner@acme.test",
        **overrides,
    }


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class TestModels:
    def test_trial_ended_is_never_chosen_by_hand(self):
        from services.tenant_management.models import SuspendTenantRequest

        with pytest.raises(PydanticValidationError):
            SuspendTenantRequest(category="trial_ended", reason="x")
        assert SuspendTenantRequest(category="non_payment", reason="x").category == "non_payment"

    def test_trial_days_bounds(self):
        from services.tenant_management.models import CreateTenantRequest

        base = {
            "company_name": "Acme",
            "primary_contact_email": "a@acme.test",
            "subscription_tier": "starter",
            "initial_admin": {"email": "a@acme.test", "full_name": "A"},
        }
        assert CreateTenantRequest(**base).trial_days is None
        assert CreateTenantRequest(**base, trial_days=14).trial_days == 14
        for bad in (0, 366):
            with pytest.raises(PydanticValidationError):
                CreateTenantRequest(**base, trial_days=bad)

    def test_extend_needs_an_aware_end_and_a_reason(self):
        from services.tenant_management.models import ExtendTrialRequest

        with pytest.raises(PydanticValidationError):
            ExtendTrialRequest(trial_ends_at=datetime(2026, 12, 20, 12, 0), reason="Pilot running long")
        with pytest.raises(PydanticValidationError):
            ExtendTrialRequest(trial_ends_at=NOW + timedelta(days=7), reason="   ")

    def test_list_billing_views(self):
        from services.tenant_management.models import TenantListQuery

        assert TenantListQuery(billing="past_due").billing == "past_due"
        with pytest.raises(PydanticValidationError):
            TenantListQuery(billing="overdue")


# ---------------------------------------------------------------------------
# Trials
# ---------------------------------------------------------------------------


class TestTrialReminders:
    @pytest.mark.parametrize(
        ("left", "due"),
        [(timedelta(days=8), 0), (timedelta(days=7), 1), (timedelta(days=2), 1), (timedelta(hours=23), 2)],
    )
    def test_reminders_due(self, left, due):
        from services.tenant_management.trials import _reminders_due

        assert _reminders_due(NOW + left, NOW) == due

    def _run(self, upcoming, ended, *, claim=True, suspend=None):
        from services.tenant_management import suspensions, trials

        writes: list[tuple[str, dict]] = []

        def read(scope, sql, params=None):
            return upcoming if "trial_reminders_sent <" in sql else ended

        def write(scope, sql, params=None):
            writes.append((sql, params))
            return {"tenant_id": TENANT_ID} if claim else None

        mocks = {"email": MagicMock(return_value=2), "audit": MagicMock(), "suspend": suspend or MagicMock()}
        with (
            patch.object(trials, "execute_with_tenant", side_effect=read),
            patch.object(trials, "execute_write_with_tenant", side_effect=write),
            patch.object(trials, "email_tenant_admins", mocks["email"]),
            patch.object(trials, "insert_platform_audit", mocks["audit"]),
            patch.object(suspensions, "suspend_tenant", mocks["suspend"]),
        ):
            counts = trials.run(NOW)
        return counts, writes, mocks

    def test_the_seven_day_reminder_goes_once_to_admins_and_the_primary_contact(self):
        counts, writes, mocks = self._run([_trial()], [])
        assert counts == {"trial_reminders": 1, "trials_expired": 0, "trial_failures": 0}
        assert writes[0][1] == {"id": TENANT_ID, "target": 1}
        assert "trial_reminders_sent < %(target)s" in writes[0][0]  # the claim: a second run cannot send it again
        subject = mocks["email"].call_args.args[1]
        assert subject == "ShipX: Acme Freight's trial ends on 07 Dec 2026"
        assert mocks["email"].call_args.kwargs["include_primary_contact"] is True
        audit = mocks["audit"].call_args.kwargs
        assert audit["action"] == "TRIAL_REMINDER_SENT" and audit["details"]["reminder"] == 1

    def test_the_last_day_reminder(self):
        counts, writes, _ = self._run([_trial(trial_ends_at=NOW + timedelta(hours=20), trial_reminders_sent=1)], [])
        assert counts["trial_reminders"] == 1
        assert writes[0][1]["target"] == 2

    def test_a_reminder_already_claimed_is_not_sent(self):
        counts, _, mocks = self._run([_trial()], [], claim=False)
        assert counts["trial_reminders"] == 0
        mocks["email"].assert_not_called()


class TestTrialExpiry:
    def _run(self, row, suspend):
        return TestTrialReminders()._run([], [row], suspend=suspend)

    def test_an_ended_trial_expires_and_the_tenant_is_suspended(self):
        counts, writes, mocks = self._run(_trial(trial_ends_at=NOW - timedelta(minutes=5)), MagicMock())
        assert counts == {"trial_reminders": 0, "trials_expired": 1, "trial_failures": 0}
        assert "SET status = 'expired'" in writes[0][0]
        kwargs = mocks["suspend"].call_args.kwargs
        assert mocks["suspend"].call_args.args[0] == TENANT_ID
        assert kwargs["category"] == "trial_ended"
        assert mocks["suspend"].call_args.args[2] is None  # ShipX, not a person
        assert mocks["audit"].call_args.kwargs["details"]["suspended"] is True

    def test_a_tenant_suspended_for_something_else_is_only_marked_expired(self):
        counts, _, mocks = self._run(_trial(trial_ends_at=NOW - timedelta(hours=1), tenant_status="suspended"), MagicMock())
        assert counts["trials_expired"] == 1
        mocks["suspend"].assert_not_called()

    def test_a_scheduled_suspension_stands(self):
        suspend = MagicMock(side_effect=BusinessRuleViolationError("already scheduled"))
        counts, _, mocks = self._run(_trial(trial_ends_at=NOW - timedelta(hours=1)), suspend)
        assert counts["trials_expired"] == 1
        assert mocks["audit"].call_args.kwargs["details"]["suspended"] is False

    def test_a_failed_suspension_puts_the_trial_back_for_the_next_run(self):
        suspend = MagicMock(side_effect=RuntimeError("db"))
        counts, writes, _ = self._run(_trial(trial_ends_at=NOW - timedelta(hours=1)), suspend)
        assert counts == {"trial_reminders": 0, "trials_expired": 0, "trial_failures": 1}
        assert "SET status = 'trialing'" in writes[1][0]


class TestConvertAndExtend:
    def _patches(self, row, open_suspension=None):
        from services.tenant_management import suspensions, trials

        mocks = {
            "write": MagicMock(return_value={"tenant_id": TENANT_ID}),
            "audit": MagicMock(),
            "activate": MagicMock(),
            "cancel": MagicMock(),
        }
        return mocks, [
            patch.object(trials, "execute_with_tenant", return_value=[row]),
            patch.object(trials, "execute_write_with_tenant", mocks["write"]),
            patch.object(trials, "insert_platform_audit", mocks["audit"]),
            patch.object(trials, "_subscription", return_value={"status": "active"}),
            patch.object(suspensions, "get_open_suspension", return_value=open_suspension),
            patch.object(suspensions, "activate_tenant", mocks["activate"]),
            patch.object(suspensions, "cancel_scheduled_suspension", mocks["cancel"]),
        ]

    def _with(self, patches, fn):
        for p in patches:
            p.start()
        try:
            return fn()
        finally:
            for p in patches:
                p.stop()

    def test_converting_an_expired_trial_lifts_its_suspension(self):
        from services.tenant_management import trials

        mocks, patches = self._patches(
            _trial(status="expired", tenant_status="suspended"), {"category": "trial_ended", "status": "active"}
        )
        self._with(patches, lambda: trials.convert(_platform(), TENANT_ID, "Signed annual"))
        sql, params = mocks["write"].call_args.args[1:]
        assert "SET status = 'active', converted_at = NOW(), started_at = NOW()" in sql
        assert params == {"id": TENANT_ID, "status": "expired"}
        mocks["activate"].assert_called_once()
        audit = mocks["audit"].call_args.kwargs
        assert audit["action"] == "TRIAL_CONVERTED" and audit["details"]["suspension_lifted"] is True

    def test_converting_leaves_another_suspension_alone(self):
        from services.tenant_management import trials

        mocks, patches = self._patches(
            _trial(status="expired", tenant_status="suspended"), {"category": "abuse", "status": "active"}
        )
        self._with(patches, lambda: trials.convert(_platform(), TENANT_ID))
        mocks["activate"].assert_not_called()

    @pytest.mark.parametrize(
        ("row", "rule"),
        [(_trial(status="active"), "NOT_A_TRIAL"), (_trial(tenant_status="offboarded"), "TRIAL_TENANT_OFFBOARDED")],
    )
    def test_only_a_live_tenants_trial(self, row, rule):
        from services.tenant_management import trials

        _, patches = self._patches(row)
        with pytest.raises(BusinessRuleViolationError) as exc:
            self._with(patches, lambda: trials.convert(_platform(), TENANT_ID))
        assert exc.value.rule_id == rule

    def test_extending_counts_reminders_already_due_and_restarts_an_expired_trial(self):
        from services.tenant_management import trials

        mocks, patches = self._patches(
            _trial(status="expired", tenant_status="suspended"), {"category": "trial_ended", "status": "active"}
        )
        ends = NOW + timedelta(days=3)
        self._with(patches, lambda: trials.extend(_platform(), TENANT_ID, ends, "Pilot running long", now=NOW))
        params = mocks["write"].call_args.args[2]
        assert params["sent"] == 1  # the 7-day reminder's time has passed for the new date
        assert params["ends_at"] == ends
        mocks["activate"].assert_called_once()
        audit = mocks["audit"].call_args.kwargs
        assert audit["action"] == "TRIAL_EXTENDED" and audit["details"]["reason"] == "Pilot running long"

    @pytest.mark.parametrize("ends", [NOW + timedelta(minutes=30), NOW + timedelta(days=366)])
    def test_extension_bounds(self, ends):
        from services.tenant_management import trials

        with pytest.raises(ValidationError):
            trials.extend(_platform(), TENANT_ID, ends, "x", now=NOW)


# ---------------------------------------------------------------------------
# Dunning
# ---------------------------------------------------------------------------


class TestDunningRun:
    @pytest.mark.parametrize(("days", "stage"), [(0, 0), (1, 1), (6, 1), (7, 2), (14, 3), (40, 3)])
    def test_reminder_stage(self, days, stage):
        from services.tenant_management.dunning import reminder_stage

        assert reminder_stage(days) == stage

    def _run(self, rows, *, claim=True, propose=None):
        from services.tenant_management import approvals, dunning

        writes: list[tuple[str, dict]] = []

        def write(scope, sql, params=None):
            writes.append((sql, params))
            return {"id": INVOICE_ID} if claim else None

        mocks = {
            "email": MagicMock(return_value=1),
            "audit": MagicMock(),
            "propose": propose or MagicMock(return_value={"id": APPROVAL_ID}),
        }
        with (
            patch.object(dunning, "execute_with_tenant", return_value=rows),
            patch.object(dunning, "execute_write_with_tenant", side_effect=write),
            patch.object(dunning, "email_tenant_admins", mocks["email"]),
            patch.object(dunning, "insert_platform_audit", mocks["audit"]),
            patch.object(dunning, "_has_open_suspension", return_value=False),
            patch.object(dunning, "overdue_invoices", return_value=rows),
            patch.object(approvals, "propose", mocks["propose"]),
        ):
            counts = dunning.run(NOW)
        return counts, writes, mocks

    def test_the_first_reminder(self):
        counts, writes, mocks = self._run([_invoice()])
        assert counts == {"invoice_reminders": 1, "suspensions_proposed": 0, "dunning_failures": 0}
        assert writes[0][1]["stage"] == 1
        assert mocks["email"].call_args.args[1] == "ShipX: invoice SX-2026-00007 is overdue"
        assert "USD 299.00" in mocks["email"].call_args.args[2]
        assert mocks["audit"].call_args.kwargs["action"] == "SUBSCRIPTION_INVOICE_REMINDER_SENT"
        mocks["propose"].assert_not_called()

    def test_an_invoice_recorded_late_gets_only_the_final_reminder(self):
        counts, writes, mocks = self._run([_invoice(due_at=TODAY - timedelta(days=30))])
        assert counts["invoice_reminders"] == 1 and len(mocks["email"].call_args_list) == 1
        assert writes[0][1]["stage"] == 3
        assert "may be suspended" in mocks["email"].call_args.args[2]
        mocks["propose"].assert_not_called()  # the proposal waits 7 days after the final reminder

    def test_a_claimed_stage_sends_nothing(self):
        counts, _, mocks = self._run([_invoice()], claim=False)
        assert counts["invoice_reminders"] == 0
        mocks["email"].assert_not_called()

    def test_twenty_one_days_and_a_week_after_the_final_reminder_proposes_a_suspension(self):
        row = _invoice(due_at=TODAY - timedelta(days=22), dunning_stage=3, dunning_last_at=NOW - timedelta(days=8))
        counts, writes, mocks = self._run([row])
        assert counts == {"invoice_reminders": 0, "suspensions_proposed": 1, "dunning_failures": 0}
        protected = mocks["propose"].call_args.args[0]
        assert protected.action == "non_payment_suspension"
        assert protected.target_label == TENANT_ID and protected.confirm_text == "acme"
        assert protected.payload == {"tenant_id": TENANT_ID, "invoice_ids": [INVOICE_ID], "grace_days": 3}
        assert protected.summary == "Suspend Acme Freight for non-payment (1 overdue invoice)"
        assert writes[-1][1]["stage"] == 4 and writes[-1][1]["approval_id"] == APPROVAL_ID
        assert mocks["audit"].call_args.kwargs["action"] == "NON_PAYMENT_SUSPENSION_PROPOSED"
        mocks["email"].assert_not_called()  # the tenant hears when (if) a person approves it

    def test_no_proposal_before_the_final_reminder_is_a_week_old(self):
        row = _invoice(due_at=TODAY - timedelta(days=22), dunning_stage=3, dunning_last_at=NOW - timedelta(days=2))
        counts, writes, mocks = self._run([row])
        assert counts == {"invoice_reminders": 0, "suspensions_proposed": 0, "dunning_failures": 0}
        assert writes == []
        mocks["propose"].assert_not_called()

    def test_a_second_invoice_joins_the_open_proposal(self):
        from services.tenant_management import dunning

        row = _invoice(due_at=TODAY - timedelta(days=30), dunning_stage=3, dunning_last_at=NOW - timedelta(days=9))
        with patch.object(dunning, "_open_proposal", return_value={"id": APPROVAL_ID}):
            counts, writes, _ = self._run([row], propose=MagicMock(return_value=None))
        assert counts["suspensions_proposed"] == 0
        assert writes[-1][1]["approval_id"] == APPROVAL_ID

    def test_a_suspended_tenant_gets_no_proposal(self):
        row = _invoice(
            due_at=TODAY - timedelta(days=30), dunning_stage=3, dunning_last_at=NOW - timedelta(days=9), tenant_status="suspended"
        )
        counts, writes, mocks = self._run([row])
        assert counts["suspensions_proposed"] == 0
        mocks["propose"].assert_not_called()
        assert writes[-1][1]["stage"] == 4  # not looked at again every hour

    def test_one_failure_does_not_stop_the_rest(self):
        from services.tenant_management import dunning

        rows = [_invoice(id="bad"), _invoice()]
        with patch.object(dunning, "_remind", side_effect=[RuntimeError("smtp"), True]):
            counts, _, _ = self._run(rows)
        assert counts == {"invoice_reminders": 1, "suspensions_proposed": 0, "dunning_failures": 1}


class TestDunningDecisions:
    def test_the_approved_suspension_is_scheduled_after_the_grace_period(self):
        from services.tenant_management import dunning, suspensions

        with (
            patch.object(dunning, "overdue_invoices", return_value=[_invoice()]),
            patch.object(suspensions, "suspend_tenant", return_value={"tenant": {}, "suspension": {}}) as suspend,
        ):
            dunning.execute_suspension({"tenant_id": TENANT_ID, "invoice_ids": [INVOICE_ID], "grace_days": 3}, SUBJECT, "1.1.1.1")
        kwargs = suspend.call_args.kwargs
        assert kwargs["category"] == "non_payment" and kwargs["notify_tenant"] is True
        assert timedelta(days=2, hours=23) < kwargs["effective_at"] - datetime.now(UTC) <= timedelta(days=3)
        assert suspend.call_args.args[1] == "Non-payment: overdue invoice SX-2026-00007"

    def test_paid_in_the_meantime_suspends_nothing(self):
        from services.tenant_management import dunning, suspensions

        with (
            patch.object(dunning, "overdue_invoices", return_value=[]),
            patch.object(suspensions, "suspend_tenant") as suspend,
            pytest.raises(BusinessRuleViolationError) as exc,
        ):
            dunning.execute_suspension({"tenant_id": TENANT_ID, "invoice_ids": [INVOICE_ID]}, SUBJECT, None)
        assert exc.value.rule_id == "NOTHING_OVERDUE"
        suspend.assert_not_called()

    def _settle(self, left, suspension):
        from services.tenant_management import approvals, dunning, suspensions

        with (
            patch.object(dunning, "overdue_invoices", return_value=[_invoice()] * left),
            patch.object(suspensions, "get_open_suspension", return_value=suspension),
            patch.object(suspensions, "cancel_scheduled_suspension") as cancel,
            patch.object(approvals, "withdraw_open", return_value={"id": APPROVAL_ID}) as withdraw,
        ):
            result = dunning.settle(TENANT_ID, actor_id=SUBJECT, platform_user_id=PLATFORM_USER)
        return result, cancel, withdraw

    def test_paying_the_last_overdue_invoice_withdraws_the_proposal_and_a_scheduled_suspension(self):
        result, cancel, withdraw = self._settle(0, {"category": "non_payment", "status": "scheduled"})
        assert result == {
            "overdue_left": 0,
            "proposal_withdrawn": True,
            "suspension_cancelled": True,
            "suspended_for_non_payment": False,
        }
        withdraw.assert_called_once_with("non_payment_suspension", TENANT_ID, "Nothing overdue any more")
        cancel.assert_called_once()

    def test_a_suspension_in_force_waits_for_a_person(self):
        result, cancel, _ = self._settle(0, {"category": "non_payment", "status": "active"})
        assert result["suspended_for_non_payment"] is True
        cancel.assert_not_called()

    def test_something_still_overdue_keeps_the_chase(self):
        result, cancel, withdraw = self._settle(1, {"category": "non_payment", "status": "scheduled"})
        assert result["overdue_left"] == 1 and result["proposal_withdrawn"] is False
        withdraw.assert_not_called()
        cancel.assert_not_called()

    def test_another_categorys_scheduled_suspension_is_left_alone(self):
        result, cancel, _ = self._settle(0, {"category": "abuse", "status": "scheduled"})
        assert result["suspension_cancelled"] is False
        cancel.assert_not_called()

    def test_an_admin_can_propose_at_any_stage(self):
        from services.tenant_management import approvals, dunning, tenants

        writes: list = []
        with (
            patch.object(
                tenants,
                "get_tenant",
                return_value={"id": TENANT_ID, "status": "active", "company_name": "Acme Freight", "slug": "acme"},
            ),
            patch.object(dunning, "overdue_invoices", return_value=[_invoice()]),
            patch.object(
                approvals,
                "request_protected_action",
                return_value={"outcome": "pending_approval", "approval": {"id": APPROVAL_ID}},
            ) as request,
            patch.object(dunning, "execute_write_with_tenant", side_effect=lambda *a: writes.append(a) or {"id": INVOICE_ID}),
            patch.object(dunning, "insert_platform_audit") as audit,
        ):
            outcome = dunning.propose(_platform(), TENANT_ID, "Promised twice", confirm=None)
        assert outcome["outcome"] == "pending_approval"
        assert request.call_args.args[1].reason == "Promised twice"
        assert writes[0][2]["approval_id"] == APPROVAL_ID and writes[0][2]["stage"] == 4
        assert audit.call_args.kwargs["actor_id"] == SUBJECT

    @pytest.mark.parametrize(("status", "overdue"), [("suspended", [_invoice()]), ("active", [])])
    def test_propose_needs_an_active_tenant_with_something_overdue(self, status, overdue):
        from services.tenant_management import dunning, tenants

        with (
            patch.object(
                tenants, "get_tenant", return_value={"id": TENANT_ID, "status": status, "company_name": "A", "slug": "a"}
            ),
            patch.object(dunning, "overdue_invoices", return_value=overdue),
            pytest.raises(BusinessRuleViolationError),
        ):
            dunning.propose(_platform(), TENANT_ID, None, confirm=None)


# ---------------------------------------------------------------------------
# Approvals ShipX proposes
# ---------------------------------------------------------------------------


class TestSystemProposals:
    def _protected(self):
        from services.tenant_management.approvals import ApprovalAction, ProtectedAction

        return ProtectedAction(
            action=ApprovalAction.NON_PAYMENT_SUSPENSION,
            target_label=TENANT_ID,
            summary="Suspend Acme Freight for non-payment (1 overdue invoice)",
            confirm_text="acme",
            payload={"tenant_id": TENANT_ID, "invoice_ids": [INVOICE_ID], "grace_days": 3},
            target_tenant_id=TENANT_ID,
            reason="21 days overdue",
        )

    def test_a_proposal_has_no_requester_waits_seven_days_and_emails_every_approver(self):
        from services.tenant_management import approvals

        prepo = approvals.prepo
        with (
            patch.object(prepo, "find_open_approval", return_value=None),
            patch.object(prepo, "insert_approval", side_effect=lambda v: {**v, "id": APPROVAL_ID}) as insert,
            patch.object(prepo, "list_active_users_with_roles", return_value=[{"id": PLATFORM_USER, "email": "ada@shipx.test"}]),
            patch.object(approvals, "send_platform_email") as email,
            patch.object(approvals, "insert_platform_audit"),
        ):
            approval = approvals.propose(self._protected())
        values = insert.call_args.args[0]
        assert values["requested_by"] is None and values["status"] == "pending"
        assert timedelta(days=6, hours=23) < values["expires_at"] - datetime.now(UTC) <= timedelta(days=7)
        assert approval["id"] == APPROVAL_ID
        assert email.call_args.args[0] == "ada@shipx.test"
        assert "ShipX proposes" in email.call_args.args[2]

    def test_an_open_proposal_is_not_duplicated(self):
        from services.tenant_management import approvals

        with (
            patch.object(approvals.prepo, "find_open_approval", return_value={"id": APPROVAL_ID}),
            patch.object(approvals.prepo, "insert_approval") as insert,
        ):
            assert approvals.propose(self._protected()) is None
        insert.assert_not_called()

    def test_any_approver_may_approve_and_it_runs_as_them(self):
        from services.tenant_management import approvals

        pending = {
            "id": APPROVAL_ID,
            "status": "pending",
            "requested_by": None,
            "expires_at": datetime.now(UTC) + timedelta(days=3),
        }
        with (
            patch.object(approvals, "_load_pending", return_value=pending),
            patch.object(approvals.prepo, "transition_approval", return_value={**pending, "status": "approved"}),
            patch.object(approvals.prepo, "get_platform_user") as get_user,
            patch.object(approvals, "_audit"),
            patch.object(approvals, "_execute", return_value={"approval": {}, "result": {}}) as execute,
        ):
            approvals.approve(_platform(), APPROVAL_ID, None)
        get_user.assert_not_called()
        assert execute.call_args.kwargs["actor_id"] == SUBJECT

    def test_a_person_still_cannot_approve_their_own_request(self):
        from services.tenant_management import approvals

        pending = {"id": APPROVAL_ID, "status": "pending", "requested_by": PLATFORM_USER}
        with patch.object(approvals, "_load_pending", return_value=pending), pytest.raises(SelfApprovalForbiddenError):
            approvals.approve(_platform(), APPROVAL_ID, None)

    def test_withdraw_open(self):
        from services.tenant_management import approvals

        with (
            patch.object(approvals.prepo, "find_open_approval", return_value={"id": APPROVAL_ID}),
            patch.object(
                approvals.prepo, "transition_approval", return_value={"id": APPROVAL_ID, "status": "cancelled"}
            ) as transition,
            patch.object(approvals, "_audit") as audit,
        ):
            assert (
                approvals.withdraw_open(approvals.ApprovalAction.NON_PAYMENT_SUSPENSION, TENANT_ID, "Paid")["status"]
                == "cancelled"
            )
        assert transition.call_args.args[1:3] == (["pending", "scheduled"], "cancelled")
        assert audit.call_args.args[1] is None


# ---------------------------------------------------------------------------
# Subscriptions, revenue and the job
# ---------------------------------------------------------------------------


class TestSubscriptionLifecycle:
    def test_a_new_tenant_can_start_on_a_trial(self):
        from services.tenant_management import subscriptions

        with patch.object(subscriptions, "execute_write_with_tenant") as write:
            subscriptions.ensure_subscription(TENANT_ID, "business", 14)
        assert write.call_args.args[2] == {"tenant_id": TENANT_ID, "tier": "business", "trial_days": 14}

    def test_offboarding_a_trial_expires_it_rather_than_churning_it(self):
        from services.tenant_management import subscriptions

        with patch.object(subscriptions, "execute_write_with_tenant") as write:
            subscriptions.cancel(TENANT_ID, "offboarded")
        sql = write.call_args.args[1]
        assert "CASE WHEN status = 'trialing' THEN 'expired' ELSE 'cancelled' END" in sql
        assert "status IN ('active', 'trialing')" in sql

    def test_paying_reports_what_happened_to_the_chase(self):
        from services.tenant_management import subscriptions
        from services.tenant_management.models import MarkInvoicePaidRequest

        settled = {"overdue_left": 0, "proposal_withdrawn": True, "suspension_cancelled": False}
        with (
            patch.object(subscriptions, "execute_write_with_tenant", return_value={"id": INVOICE_ID}),
            patch.object(
                subscriptions,
                "_get_invoice",
                return_value={
                    "id": INVOICE_ID,
                    "tenant_id": TENANT_ID,
                    "number": "SX-1",
                    "amount_minor": 1,
                    "currency": "USD",
                    "status": "paid",
                },
            ),
            patch.object(subscriptions, "_audit"),
            patch("services.tenant_management.dunning.settle", return_value=settled) as settle,
        ):
            invoice = subscriptions.mark_paid(_platform(), TENANT_ID, INVOICE_ID, MarkInvoicePaidRequest())
        assert invoice["dunning"] == settled
        assert settle.call_args.kwargs["platform_user_id"] == PLATFORM_USER

    def test_a_settle_failure_never_undoes_the_payment(self):
        from services.tenant_management import subscriptions

        with patch("services.tenant_management.dunning.settle", side_effect=RuntimeError("db")):
            assert subscriptions._settle_dunning(_platform(), TENANT_ID, None) is None

    def test_overdue_days_on_the_invoice_view(self):
        from services.tenant_management.subscriptions import _invoice_view

        row = {
            "id": INVOICE_ID,
            "tenant_id": TENANT_ID,
            "currency": "USD ",
            "status": "issued",
            "due_at": date(2026, 11, 20),
            "dunning_approval_id": None,
        }
        view = _invoice_view(row, TODAY)
        assert view["state"] == "overdue" and view["days_overdue"] == 11
        assert _invoice_view({**row, "status": "paid"}, TODAY)["days_overdue"] == 0

    def test_revenue_lists_past_due_and_trials(self):
        from services.tenant_management import subscriptions

        past_due = [
            {
                **_invoice(due_at=date(2026, 11, 10)),
                "period_start": date(2026, 10, 1),
                "period_end": date(2026, 10, 31),
                "status": "issued",
                "issued_at": date(2026, 10, 27),
                "paid_at": None,
                "payment_reference": None,
                "notes": None,
                "created_at": NOW,
                "dunning_approval_id": APPROVAL_ID,
                "proposal_status": "pending",
            }
        ]
        trials = [{**_trial(), "trial_reminders_sent": 1, "tier": "business"}, {**_trial(status="expired"), "tier": "business"}]

        def read(scope, sql, params=None):
            if "pa.status AS proposal_status" in sql:
                return past_due
            if "ts.trial_ends_at, ts.trial_reminders_sent" in sql:
                return trials
            return []

        with patch.object(subscriptions, "execute_with_tenant", side_effect=read):
            summary = subscriptions.revenue_summary(NOW)
        assert summary["past_due"][0]["days_overdue"] == 21
        assert summary["past_due"][0]["proposal_status"] == "pending"
        assert summary["past_due"][0]["dunning_approval_id"] == APPROVAL_ID
        assert summary["trialing"] == 1
        assert [t["status"] for t in summary["trials"]] == ["trialing", "expired"]
        assert summary["mrr_minor"] == {}  # trials pay nothing


class TestJobAndOverview:
    def test_the_job_runs_trials_then_dunning(self):
        from services.scheduled import subscription_billing

        with (
            patch.object(
                subscription_billing.trials, "run", return_value={"trial_reminders": 1, "trials_expired": 0, "trial_failures": 0}
            ),
            patch.object(
                subscription_billing.dunning,
                "run",
                return_value={"invoice_reminders": 2, "suspensions_proposed": 1, "dunning_failures": 0},
            ),
        ):
            counts = subscription_billing.lambda_handler({"source": "cron", "job": "subscription_billing"}, None)
        assert counts["trial_reminders"] == 1 and counts["suspensions_proposed"] == 1

    def test_the_job_is_in_the_catalog(self):
        from shared.job_catalog import get_job

        assert get_job("subscription_billing").expected_every_minutes == 60

    def test_overview_queues_overdue_invoices_and_trials_ending(self):
        from services.tenant_management import overview

        def read(scope, sql, params=None):
            if "overdue_invoices" in sql:
                assert params["trial_days"] == 7
                return [{"overdue_invoices": 3, "trials_ending": 2}]
            if "FROM job_run" in sql:
                return []
            if "metric_date" in sql and "GROUP BY" in sql:
                return []
            return [{}]

        with patch.object(overview, "execute_with_tenant", side_effect=read):
            data = overview.get_overview(NOW)
        rules = {a["rule"]: a for a in data["attention"]}
        assert rules["overdue_invoices"]["count"] == 3
        assert rules["overdue_invoices"]["link"] == "/platform/tenants?view=past_due"
        assert rules["trials_ending"]["count"] == 2

    def test_the_list_filters_by_billing_view(self):
        from services.tenant_management.repository import _tenant_list_filters

        trial, _ = _tenant_list_filters(None, None, None, billing="trial")
        past_due, _ = _tenant_list_filters(None, None, None, billing="past_due")
        assert "bs.status = 'trialing'" in trial
        assert "bi.due_at < CURRENT_DATE" in past_due
        assert _tenant_list_filters(None, None, None)[0] == ""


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
        ("path", "permission"),
        [
            (f"/v1/platform/tenants/{TENANT_ID}/subscription/convert", "plans"),
            (f"/v1/platform/tenants/{TENANT_ID}/subscription/extend-trial", "plans"),
            (f"/v1/platform/tenants/{TENANT_ID}/dunning/propose-suspension", "tenant_lifecycle"),
        ],
    )
    def test_each_route_names_its_permission(self, path, permission):
        from services.tenant_management.handler import _required_platform_permission

        assert _required_platform_permission("POST", path.strip("/").split("/")) == permission

    def test_finance_cannot_convert(self):
        assert _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/subscription/convert", {}), "finance")["statusCode"] == 403

    def test_convert_and_extend(self):
        with patch("services.tenant_management.handler.trials.convert", return_value={"status": "active"}) as convert:
            resp = _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/subscription/convert", {"note": "Signed"}))
        assert resp["statusCode"] == 200 and convert.call_args.args[2] == "Signed"
        with patch("services.tenant_management.handler.trials.extend", return_value={}) as extend:
            resp = _call(
                _event(
                    "POST",
                    f"/v1/platform/tenants/{TENANT_ID}/subscription/extend-trial",
                    {"trial_ends_at": "2026-12-20T12:00:00Z", "reason": "Pilot"},
                )
            )
        assert resp["statusCode"] == 200 and extend.call_args.args[3] == "Pilot"

    def test_propose_validates_then_steps_up(self):
        with (
            patch("services.tenant_management.handler.step_up.require_step_up") as step_up,
            patch(
                "services.tenant_management.handler.dunning.propose",
                return_value={"outcome": "pending_approval", "approval": {"id": APPROVAL_ID}},
            ) as propose,
        ):
            path = f"/v1/platform/tenants/{TENANT_ID}/dunning/propose-suspension"
            assert _call(_event("POST", path, {"unexpected": 1}))["statusCode"] == 422
            step_up.assert_not_called()
            resp = _call(_event("POST", path, {"reason": "Promised twice"}))
        assert resp["statusCode"] == 202
        step_up.assert_called_once()
        assert propose.call_args.args[2] == "Promised twice"


class TestTenant360:
    def test_open_issues_name_overdue_invoices_and_a_trial_ending(self):
        from services.tenant_management.tenant360 import LIFECYCLE_ACTIONS, _open_issues

        soon = datetime.now(UTC) + timedelta(days=2)
        issues = _open_issues(
            {"status": "active", "overdue_invoices": 2, "subscription_status": "trialing", "trial_ends_at": soon}, None, {}
        )
        assert {"kind": "overdue_invoices", "severity": "error", "label": "2 overdue invoices", "at": None} in issues
        assert {"kind": "trial", "severity": "warning", "label": "Trial ends", "at": soon} in issues
        later = datetime.now(UTC) + timedelta(days=20)
        trial = _open_issues({"subscription_status": "trialing", "trial_ends_at": later}, None, {})[0]
        assert trial["severity"] == "info"
        assert "TRIAL_EXPIRED" in LIFECYCLE_ACTIONS and "NON_PAYMENT_SUSPENSION_PROPOSED" in LIFECYCLE_ACTIONS
