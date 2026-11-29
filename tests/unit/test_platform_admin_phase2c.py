"""Platform admin audit, Phase 2c: tenant admin recovery and admin transfer (C-24, PA-14, decisions D4 and D6).

The tenant-side functions (invite, reset, sign-out, role change, deactivation) have their own tests; these cover the
platform routes around them: who may be acted on, the order a transfer runs in, what each side records, and that a
transfer goes through two-person approval.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.exceptions import BusinessRuleViolationError, ValidationError
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_ID = "22222222-2222-2222-2222-222222222222"
STAFF_ID = "33333333-3333-3333-3333-333333333333"
CUSTOMER_ID = "44444444-4444-4444-4444-444444444444"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
SUBJECT = "00000000-0000-0000-0000-00000000000a"


def _tenant(**overrides) -> dict:
    return {"id": TENANT_ID, "company_name": "Acme Logistics", "slug": "acme", "status": "active", **overrides}


def _user(user_id: str, roles: list[str], *, status: str = "active", name: str = "Ada Obi") -> dict:
    return {
        "id": user_id,
        "tenant_id": TENANT_ID,
        "full_name": name,
        "email": f"{user_id[:4]}@acme.test",
        "role": roles[0],
        "roles": roles,
        "status": status,
    }


PEOPLE = {
    ADMIN_ID: _user(ADMIN_ID, ["tenant_admin"], name="Ada Obi"),
    STAFF_ID: _user(STAFF_ID, ["china_office_staff"], name="Bo Chen"),
    CUSTOMER_ID: _user(CUSTOMER_ID, ["customer"], name="Cy Eze"),
}


def _ctx(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM",
        user_id=SUBJECT,
        role=UserRole.PLATFORM_ADMIN,
        platform_user_id=PLATFORM_USER,
        platform_role=role,
    )


@pytest.fixture
def rec():
    """Patch admin_recovery's collaborators; yields the mocks. ``people`` maps user id → row."""
    from services.tenant_management import admin_recovery

    people = {k: dict(v) for k, v in PEOPLE.items()}

    def get_user(_tenant_id, user_id):
        from shared.exceptions import ResourceNotFoundError

        if user_id not in people:
            raise ResourceNotFoundError("user", user_id)
        return people[user_id]

    def update_user(_tenant_id, user_id, updates, **_kwargs):
        people[user_id] = {**people[user_id], "roles": updates["roles"], "role": updates["primary_role"]}
        return people[user_id]

    def deactivate_user(_tenant_id, user_id, **_kwargs):
        people[user_id] = {**people[user_id], "status": "deactivated"}
        return people[user_id]

    mocks = {
        "people": people,
        "tenant": MagicMock(return_value=_tenant()),
        "get_user": MagicMock(side_effect=get_user),
        "update_user": MagicMock(side_effect=update_user),
        "deactivate_user": MagicMock(side_effect=deactivate_user),
        "resend": MagicMock(),
        "reset": MagicMock(),
        "sign_out": MagicMock(return_value={}),
        "audit": MagicMock(),
    }
    with (
        patch.object(admin_recovery, "get_tenant", mocks["tenant"]),
        patch.object(admin_recovery.users, "get_user", mocks["get_user"]),
        patch.object(admin_recovery.users, "update_user", mocks["update_user"]),
        patch.object(admin_recovery.users, "deactivate_user", mocks["deactivate_user"]),
        patch.object(admin_recovery.users, "resend_user_invite", mocks["resend"]),
        patch.object(admin_recovery.users, "reset_user_password", mocks["reset"]),
        patch.object(admin_recovery.security, "sign_out_user_everywhere", mocks["sign_out"]),
        patch.object(admin_recovery, "insert_platform_audit", mocks["audit"]),
    ):
        yield mocks


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


class TestModels:
    def test_recovery_needs_a_reason(self):
        from services.tenant_management.models import TenantAdminRecoveryRequest

        assert TenantAdminRecoveryRequest(reason="  Ticket 41  ").reason == "Ticket 41"
        for body in ({}, {"reason": "   "}, {"reason": "x", "extra": 1}):
            with pytest.raises(PydanticValidationError):
                TenantAdminRecoveryRequest(**body)

    @pytest.mark.parametrize(
        "body",
        [
            {"to_user_id": STAFF_ID, "from_user_id": STAFF_ID, "reason": "x"},  # the same person twice
            {"to_user_id": STAFF_ID, "deactivate_previous": True, "reason": "x"},  # deactivate whom?
            {"to_user_id": "not-a-uuid", "reason": "x"},
            {"to_user_id": STAFF_ID, "reason": " "},
        ],
    )
    def test_bad_transfer_bodies_are_refused(self, body):
        from services.tenant_management.models import TransferTenantAdminRequest

        with pytest.raises(PydanticValidationError):
            TransferTenantAdminRequest(**body)


# ---------------------------------------------------------------------------
# Resend invite, reset password, sign out everywhere
# ---------------------------------------------------------------------------


class TestRecovery:
    @pytest.mark.parametrize(
        ("action", "mock", "audit_action"),
        [
            ("resend-invite", "resend", "TENANT_ADMIN_INVITE_RESENT"),
            ("reset-password", "reset", "TENANT_ADMIN_PASSWORD_RESET"),
            ("sign-out", "sign_out", "TENANT_ADMIN_SIGNED_OUT"),
        ],
    )
    def test_each_action_runs_on_the_tenant_side_and_is_recorded_on_both(self, rec, action, mock, audit_action):
        from services.tenant_management import admin_recovery

        result = admin_recovery.recover_tenant_admin(
            TENANT_ID, ADMIN_ID, admin_recovery.RecoveryAction(action), reason="Ticket 41", actor_id=SUBJECT
        )
        assert (result["user_id"], result["action"]) == (ADMIN_ID, action)
        # The tenant's own audit row: no actor id (a platform admin has no tenant_user row), the role says who.
        kwargs = rec[mock].call_args.kwargs
        assert (kwargs["actor_id"], kwargs["actor_role"]) == (None, "platform_admin")
        audit = rec["audit"].call_args.kwargs
        assert (audit["action"], audit["actor_id"], audit["target_tenant_id"]) == (audit_action, SUBJECT, TENANT_ID)
        assert audit["details"] == {"user_id": ADMIN_ID, "reason": "Ticket 41"}

    def test_only_a_tenant_admin_can_be_recovered(self, rec):
        from services.tenant_management import admin_recovery

        with pytest.raises(BusinessRuleViolationError) as exc:
            admin_recovery.recover_tenant_admin(
                TENANT_ID, STAFF_ID, admin_recovery.RecoveryAction.RESET_PASSWORD, reason="x", actor_id=SUBJECT
            )
        assert exc.value.rule_id == "NOT_A_TENANT_ADMIN"
        rec["reset"].assert_not_called()
        rec["audit"].assert_not_called()

    def test_an_admin_by_extra_role_counts(self, rec):
        from services.tenant_management import admin_recovery

        rec["people"][STAFF_ID]["roles"] = ["china_office_staff", "tenant_admin"]
        admin_recovery.recover_tenant_admin(
            TENANT_ID, STAFF_ID, admin_recovery.RecoveryAction.SIGN_OUT, reason="Laptop stolen", actor_id=SUBJECT
        )
        rec["sign_out"].assert_called_once()

    def test_an_offboarded_tenant_is_refused(self, rec):
        from services.tenant_management import admin_recovery

        rec["tenant"].return_value = _tenant(status="offboarded")
        with pytest.raises(BusinessRuleViolationError):
            admin_recovery.recover_tenant_admin(
                TENANT_ID, ADMIN_ID, admin_recovery.RecoveryAction.RESEND_INVITE, reason="x", actor_id=SUBJECT
            )
        rec["resend"].assert_not_called()

    def test_a_suspended_tenant_can_still_be_recovered(self, rec):
        from services.tenant_management import admin_recovery

        rec["tenant"].return_value = _tenant(status="suspended")
        admin_recovery.recover_tenant_admin(
            TENANT_ID, ADMIN_ID, admin_recovery.RecoveryAction.RESET_PASSWORD, reason="x", actor_id=SUBJECT
        )
        rec["reset"].assert_called_once()

    def test_nothing_is_recorded_when_the_identity_provider_fails(self, rec):
        from services.tenant_management import admin_recovery

        rec["resend"].side_effect = RuntimeError("Cognito down")
        with pytest.raises(RuntimeError):
            admin_recovery.recover_tenant_admin(
                TENANT_ID, ADMIN_ID, admin_recovery.RecoveryAction.RESEND_INVITE, reason="x", actor_id=SUBJECT
            )
        rec["audit"].assert_not_called()

    def test_a_failed_platform_audit_does_not_undo_a_done_action(self, rec):
        from services.tenant_management import admin_recovery

        rec["audit"].side_effect = RuntimeError("db")
        result = admin_recovery.recover_tenant_admin(
            TENANT_ID, ADMIN_ID, admin_recovery.RecoveryAction.SIGN_OUT, reason="x", actor_id=SUBJECT
        )
        assert result["action"] == "sign-out"


# ---------------------------------------------------------------------------
# Transfer admin rights
# ---------------------------------------------------------------------------


def _transfer(**body):
    from services.tenant_management.models import TransferTenantAdminRequest

    return TransferTenantAdminRequest(**{"to_user_id": STAFF_ID, "reason": "Ada left the company", **body})


class TestRequestTransfer:
    def test_it_goes_to_two_person_approval_with_the_people_in_the_payload(self, rec):
        from services.tenant_management import admin_recovery

        rec["people"][ADMIN_ID]["roles"] = ["tenant_admin", "warehouse_staff"]
        with patch.object(
            admin_recovery.approvals, "request_protected_action", return_value={"outcome": "pending_approval"}
        ) as req:
            outcome = admin_recovery.request_admin_transfer(_ctx(), TENANT_ID, _transfer(from_user_id=ADMIN_ID, confirm="acme"))
        assert outcome == {"outcome": "pending_approval"}
        protected = req.call_args.args[1]
        assert protected.action == "admin_transfer"
        assert (protected.target_label, protected.target_tenant_id, protected.confirm_text) == (TENANT_ID, TENANT_ID, "acme")
        assert protected.payload == {
            "tenant_id": TENANT_ID,
            "to_user_id": STAFF_ID,
            "from_user_id": ADMIN_ID,
            "deactivate_previous": False,
            "reason": "Ada left the company",
        }
        assert protected.summary == "Make Bo Chen an admin of Acme Logistics, replacing Ada Obi"
        assert req.call_args.kwargs["confirm"] == "acme"
        rec["update_user"].assert_not_called()  # nothing changes until it is approved

    @pytest.mark.parametrize(
        ("to_user", "from_user", "rule"),
        [
            (CUSTOMER_ID, None, "TRANSFER_TARGET_NOT_STAFF"),
            (ADMIN_ID, None, "TRANSFER_TARGET_IS_ADMIN"),
            (STAFF_ID, CUSTOMER_ID, "TRANSFER_SOURCE_NOT_ADMIN"),
        ],
    )
    def test_people_who_cannot_take_part_are_refused_at_once(self, rec, to_user, from_user, rule):
        from services.tenant_management import admin_recovery

        with (
            patch.object(admin_recovery.approvals, "request_protected_action") as req,
            pytest.raises(BusinessRuleViolationError) as exc,
        ):
            admin_recovery.request_admin_transfer(_ctx(), TENANT_ID, _transfer(to_user_id=to_user, from_user_id=from_user))
        assert exc.value.rule_id == rule
        req.assert_not_called()

    def test_a_deactivated_new_admin_is_refused(self, rec):
        from services.tenant_management import admin_recovery

        rec["people"][STAFF_ID]["status"] = "deactivated"
        with pytest.raises(BusinessRuleViolationError) as exc:
            admin_recovery.request_admin_transfer(_ctx(), TENANT_ID, _transfer())
        assert exc.value.rule_id == "TRANSFER_TARGET_INACTIVE"

    def test_an_admin_with_no_other_role_must_be_deactivated_or_kept(self, rec):
        from services.tenant_management import admin_recovery

        with pytest.raises(ValidationError) as exc:
            admin_recovery.request_admin_transfer(_ctx(), TENANT_ID, _transfer(from_user_id=ADMIN_ID))
        assert "deactivate_previous" in exc.value.field_errors

    def test_a_user_of_another_tenant_is_not_found(self, rec):
        from services.tenant_management import admin_recovery
        from shared.exceptions import ResourceNotFoundError

        with pytest.raises(ResourceNotFoundError):
            admin_recovery.request_admin_transfer(_ctx(), TENANT_ID, _transfer(to_user_id="99999999-9999-9999-9999-999999999999"))
        # The read is tenant-scoped: the id is looked up inside this tenant only.
        assert rec["get_user"].call_args.args[0] == TENANT_ID


class TestExecuteTransfer:
    def _payload(self, **overrides) -> dict:
        return {
            "tenant_id": TENANT_ID,
            "to_user_id": STAFF_ID,
            "from_user_id": ADMIN_ID,
            "deactivate_previous": True,
            "reason": "Ada left",
            **overrides,
        }

    def test_the_new_admin_is_granted_before_the_previous_one_goes(self, rec):
        from services.tenant_management import admin_recovery

        order = MagicMock()
        order.attach_mock(rec["update_user"], "grant")
        order.attach_mock(rec["deactivate_user"], "deactivate")
        result = admin_recovery.execute_admin_transfer(self._payload(), SUBJECT, "1.1.1.1")

        assert [c[0] for c in order.mock_calls] == ["grant", "deactivate"]
        grant = rec["update_user"].call_args
        assert grant.args[2] == {"roles": ["tenant_admin", "china_office_staff"], "primary_role": "tenant_admin"}
        assert (grant.kwargs["actor_id"], grant.kwargs["actor_role"]) == (None, "platform_admin")
        assert result["new_admin"] == {
            "id": STAFF_ID,
            "full_name": "Bo Chen",
            "roles": ["tenant_admin", "china_office_staff"],
            "status": "active",
        }
        assert result["previous_admin"]["outcome"] == "deactivated"
        assert "email" not in json.dumps(result)

    def test_an_admin_with_other_roles_keeps_them(self, rec):
        from services.tenant_management import admin_recovery

        rec["people"][ADMIN_ID]["roles"] = ["tenant_admin", "warehouse_staff"]
        result = admin_recovery.execute_admin_transfer(self._payload(deactivate_previous=False), SUBJECT, None)
        demote = rec["update_user"].call_args_list[-1]
        assert demote.args[1:3] == (ADMIN_ID, {"roles": ["warehouse_staff"], "primary_role": "warehouse_staff"})
        assert result["previous_admin"]["outcome"] == "role_removed"
        rec["deactivate_user"].assert_not_called()

    def test_adding_an_admin_without_replacing_anyone(self, rec):
        from services.tenant_management import admin_recovery

        result = admin_recovery.execute_admin_transfer(self._payload(from_user_id=None, deactivate_previous=False), SUBJECT, None)
        assert result["previous_admin"] is None
        assert rec["update_user"].call_count == 1
        assert rec["audit"].call_args.kwargs["details"]["previous_admin"] == "kept"

    def test_an_already_admin_target_is_not_signed_out_for_nothing(self, rec):
        from services.tenant_management import admin_recovery

        rec["people"][STAFF_ID]["roles"] = ["tenant_admin"]
        admin_recovery.execute_admin_transfer(self._payload(), SUBJECT, None)
        rec["update_user"].assert_not_called()
        rec["deactivate_user"].assert_called_once()

    def test_it_rechecks_the_people_when_it_runs(self, rec):
        from services.tenant_management import admin_recovery

        rec["people"][STAFF_ID]["status"] = "deactivated"  # deactivated while the request waited
        with pytest.raises(BusinessRuleViolationError):
            admin_recovery.execute_admin_transfer(self._payload(), SUBJECT, None)
        rec["update_user"].assert_not_called()
        rec["deactivate_user"].assert_not_called()

    def test_the_platform_audit_row_has_roles_before_and_after_and_no_contact_details(self, rec):
        from services.tenant_management import admin_recovery

        admin_recovery.execute_admin_transfer(self._payload(), SUBJECT, None)
        audit = rec["audit"].call_args.kwargs
        assert audit["action"] == "TENANT_ADMIN_TRANSFERRED"
        assert audit["before_state"] == {"new_admin_roles": ["china_office_staff"], "previous_admin_roles": ["tenant_admin"]}
        assert audit["after_state"]["previous_admin_status"] == "deactivated"
        assert "@" not in json.dumps(audit, default=str)


class TestApprovalWiring:
    def test_admin_transfer_has_an_executor(self):
        from services.tenant_management import approvals

        assert approvals.ApprovalAction.ADMIN_TRANSFER in approvals._EXECUTORS

    def test_the_executor_runs_the_transfer_as_the_requester(self):
        from services.tenant_management import admin_recovery, approvals

        payload = {"tenant_id": TENANT_ID, "to_user_id": STAFF_ID}
        with patch.object(admin_recovery, "execute_admin_transfer", return_value={"ok": True}) as run:
            result = approvals._EXECUTORS[approvals.ApprovalAction.ADMIN_TRANSFER](payload, None, SUBJECT, "1.1.1.1")
        assert result == {"ok": True}
        run.assert_called_once_with(payload, SUBJECT, "1.1.1.1")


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


RECOVER = f"/v1/platform/tenants/{TENANT_ID}/users/{ADMIN_ID}"


class TestRoutes:
    @pytest.mark.parametrize(
        ("method", "path", "permission"),
        [
            ("POST", f"{RECOVER}/resend-invite", "support"),
            ("POST", f"{RECOVER}/reset-password", "support"),
            ("POST", f"{RECOVER}/sign-out", "support"),
            ("GET", f"/v1/platform/tenants/{TENANT_ID}/users", "read"),
            ("POST", f"/v1/platform/tenants/{TENANT_ID}/transfer-admin", "tenant_lifecycle"),
        ],
    )
    def test_each_route_names_its_permission(self, method, path, permission):
        from services.tenant_management.handler import _required_platform_permission

        assert _required_platform_permission(method, path.strip("/").split("/")) == permission

    def test_support_resets_an_admins_password_after_step_up(self):
        with (
            patch("services.tenant_management.handler.step_up.require_step_up") as step_up,
            patch(
                "services.tenant_management.handler.admin_recovery.recover_tenant_admin", return_value={"action": "x"}
            ) as recover,
        ):
            resp = _call(_event("POST", f"{RECOVER}/reset-password", {"reason": "Ticket 41"}), role="support")
        assert resp["statusCode"] == 200
        step_up.assert_called_once()
        assert recover.call_args.args == (TENANT_ID, ADMIN_ID, "reset-password")
        assert recover.call_args.kwargs["reason"] == "Ticket 41"
        assert recover.call_args.kwargs["actor_id"] == SUBJECT

    def test_finance_cannot_recover(self):
        with patch("services.tenant_management.handler.admin_recovery.recover_tenant_admin") as recover:
            resp = _call(_event("POST", f"{RECOVER}/sign-out", {"reason": "x"}), role="finance")
        assert resp["statusCode"] == 403
        recover.assert_not_called()

    def test_support_cannot_transfer_admin_rights(self):
        with patch("services.tenant_management.handler.admin_recovery.request_admin_transfer") as transfer:
            resp = _call(
                _event("POST", f"/v1/platform/tenants/{TENANT_ID}/transfer-admin", {"to_user_id": STAFF_ID, "reason": "x"}),
                role="support",
            )
        assert resp["statusCode"] == 403
        transfer.assert_not_called()

    def test_a_missing_reason_is_refused_before_step_up(self):
        with patch("services.tenant_management.handler.step_up.require_step_up") as step_up:
            resp = _call(_event("POST", f"{RECOVER}/resend-invite", {}), role="support")
        assert resp["statusCode"] == 422
        step_up.assert_not_called()

    @pytest.mark.parametrize(
        "path",
        [
            f"{RECOVER}/delete",
            f"/v1/platform/tenants/{TENANT_ID}/users/not-a-uuid/sign-out",
            "/v1/platform/tenants/x/users/y/sign-out",
        ],
    )
    def test_unknown_verbs_and_bad_ids_are_not_found(self, path):
        with (
            patch("services.tenant_management.handler.step_up.require_step_up"),
            patch("services.tenant_management.handler.admin_recovery.recover_tenant_admin") as recover,
        ):
            resp = _call(_event("POST", path, {"reason": "x"}), role="support")
        assert resp["statusCode"] == 404
        recover.assert_not_called()

    @pytest.mark.parametrize(("outcome", "status"), [("pending_approval", 202), ("executed", 200)])
    def test_transfer_answers_202_while_it_waits_and_200_when_it_ran(self, outcome, status):
        with (
            patch("services.tenant_management.handler.step_up.require_step_up") as step_up,
            patch(
                "services.tenant_management.handler.admin_recovery.request_admin_transfer",
                return_value={"outcome": outcome, "approval": {}},
            ) as transfer,
        ):
            resp = _call(
                _event(
                    "POST",
                    f"/v1/platform/tenants/{TENANT_ID}/transfer-admin",
                    {"to_user_id": STAFF_ID, "from_user_id": ADMIN_ID, "deactivate_previous": True, "reason": "Ada left"},
                )
            )
        assert resp["statusCode"] == status
        step_up.assert_called_once()
        req = transfer.call_args.args[2]
        assert (str(req.to_user_id), str(req.from_user_id), req.deactivate_previous) == (STAFF_ID, ADMIN_ID, True)
