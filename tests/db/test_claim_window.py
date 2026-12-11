"""The damage claim window, release note validity and their tenant policies, on the real schema (journey audit Phase 3a).

CU-13 / JD-5 A: a customer may file a damage claim until ``claims.window_days`` after their last collection from the
container. After that the customer is refused; staff can still file, but only with a reason, stored on the claim.
NS-04: a release note stays valid for ``release_note.validity_days``, or the free-storage grace period when unset.

Real Postgres as the application role (migration 112): the pickup lookup, the ``late_reason`` column and the
``tenant_policy_history.policy_key`` CHECK are what is checked, not mocks of them.
"""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import psycopg2
import pytest

from services.claims import service as claims_service
from services.claims.models import FileDamageClaimRequest
from services.tenant_management import policies
from shared.exceptions import BusinessRuleViolationError
from shared.tenant_context import TenantContext, UserRole
from shared.tenant_policies import release_note_validity_days
from tests.db.support import _make_invoice, _rows

pytestmark = pytest.mark.db

_TODAY = datetime.now(UTC).date()


@pytest.fixture
def portal(admin, world):
    """Customer 0 has a portal login and goods on containers 0 and 1, both at the warehouse."""
    login = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Ada', 'customer')",
            (login, world["tenant"], f"ada-{login[:6]}@example.test"),
        )
        cur.execute("UPDATE customer SET user_id = %s WHERE id = %s", (login, world["customers"][0]))
        for container in world["containers"][:2]:
            cur.execute("UPDATE container SET status = 'at_warehouse' WHERE id = %s", (container,))
            cur.execute(
                "INSERT INTO packing_list (tenant_id, container_id, customer_id, reference, status, created_by) "
                "VALUES (%s, %s, %s, %s, 'approved', %s)",
                (world["tenant"], container, world["customers"][0], f"PL-CW-{container[:6]}", world["user"]),
            )
    return {"login": login, "billing": _make_invoice(admin, world)}


def _collected(admin, world, portal, *, container: int, days_ago: int) -> None:
    """Customer 0 collected goods from ``container`` ``days_ago`` days back."""
    note_id = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO release_note (id, tenant_id, billing_id, customer_id, container_id, reference_number, status, "
            "total_cartons) VALUES (%s, %s, %s, %s, %s, %s, 'picked_up', 1)",
            (
                note_id,
                world["tenant"],
                portal["billing"],
                world["customers"][0],
                world["containers"][container],
                f"RN-CW-{note_id[:8]}",
            ),
        )
        cur.execute(
            "INSERT INTO pickup_record (release_note_id, customer_id, tenant_id, cartons_count, pickup_date, collected_by_name) "
            "VALUES (%s, %s, %s, 1, %s, 'Ada')",
            (note_id, world["customers"][0], world["tenant"], _TODAY - timedelta(days=days_ago)),
        )


def _customer(world, portal) -> TenantContext:
    return TenantContext(tenant_id=world["tenant"], user_id=portal["login"], role=UserRole.CUSTOMER)


def _staff(world) -> TenantContext:
    return TenantContext(tenant_id=world["tenant"], user_id=world["user"], role=UserRole.NIGERIA_OFFICE_STAFF)


def _file(world, ctx: TenantContext, *, container: int = 0, late_reason: str | None = None) -> dict:
    req = FileDamageClaimRequest(
        container_id=world["containers"][container], description="Crushed carton", late_reason=late_reason
    )
    staff = ctx.role != UserRole.CUSTOMER
    with patch.object(claims_service, "publish_event"), patch.object(claims_service, "notify_staff"):
        return claims_service.file_claim(
            world["tenant"],
            req,
            actor_id=ctx.user_id,
            ctx=ctx,
            customer_id_override=world["customers"][0] if staff else None,
        )


def _claims(admin, world) -> list[tuple]:
    return _rows(admin, "SELECT late_reason FROM damage_claim WHERE tenant_id = %s", (world["tenant"],))


def _set_policy(world, key: str, value: dict) -> None:
    policies.update_tenant_policy(world["tenant"], key, value, _TODAY, actor_id=world["user"])


class TestCustomerClaimWindow:
    def test_a_claim_inside_the_window_is_filed_on_time(self, admin, world, portal):
        _collected(admin, world, portal, container=0, days_ago=3)

        claim = _file(world, _customer(world, portal))

        assert claim["filed_late"] is False
        assert _claims(admin, world) == [(None,)]

    def test_the_last_day_of_the_window_is_still_on_time(self, admin, world, portal):
        _collected(admin, world, portal, container=0, days_ago=7)

        _file(world, _customer(world, portal))

        assert len(_claims(admin, world)) == 1

    def test_a_claim_after_the_window_is_refused_and_says_when_it_ended(self, admin, world, portal):
        _collected(admin, world, portal, container=0, days_ago=8)

        with pytest.raises(BusinessRuleViolationError) as exc:
            _file(world, _customer(world, portal))

        assert exc.value.rule_id == "CLAIM_WINDOW_CLOSED"
        ended = _TODAY - timedelta(days=1)
        assert "within 7 days of collecting" in exc.value.message
        assert f"{ended.day} {ended:%B %Y}" in exc.value.message
        assert _claims(admin, world) == []

    def test_before_collection_the_window_has_not_started(self, admin, world, portal):
        _file(world, _customer(world, portal))

        assert len(_claims(admin, world)) == 1

    def test_the_window_runs_from_the_last_collection(self, admin, world, portal):
        _collected(admin, world, portal, container=0, days_ago=30)
        _collected(admin, world, portal, container=0, days_ago=2)

        _file(world, _customer(world, portal))

        assert len(_claims(admin, world)) == 1

    def test_a_collection_from_another_container_does_not_start_the_window(self, admin, world, portal):
        _collected(admin, world, portal, container=1, days_ago=30)

        _file(world, _customer(world, portal), container=0)

        assert len(_claims(admin, world)) == 1

    def test_the_tenant_window_applies_and_the_portal_reads_it(self, admin, world, portal):
        _collected(admin, world, portal, container=0, days_ago=20)
        _set_policy(world, "claims", {"window_days": 30})

        _file(world, _customer(world, portal))

        assert claims_service.get_claim_policy(world["tenant"]) == {"window_days": 30, "starts": "pickup"}

    def test_a_customer_cannot_bypass_the_window_with_a_reason(self, admin, world, portal):
        _collected(admin, world, portal, container=0, days_ago=8)

        with pytest.raises(BusinessRuleViolationError) as exc:
            _file(world, _customer(world, portal), late_reason="I was travelling")

        assert exc.value.rule_id == "CLAIM_WINDOW_CLOSED"


class TestStaffLateClaim:
    def test_staff_need_a_reason_after_the_window(self, admin, world, portal):
        _collected(admin, world, portal, container=0, days_ago=8)

        with pytest.raises(BusinessRuleViolationError) as exc:
            _file(world, _staff(world), late_reason="   ")

        assert exc.value.rule_id == "LATE_REASON_REQUIRED"
        assert _claims(admin, world) == []

    def test_staff_accept_a_late_claim_with_a_reason_only_staff_read(self, admin, world, portal):
        _collected(admin, world, portal, container=0, days_ago=8)

        claim = _file(world, _staff(world), late_reason="  Customer was abroad; photos taken at pickup  ")

        assert claim["filed_late"] is True
        assert _claims(admin, world) == [("Customer was abroad; photos taken at pickup",)]
        staff_view = claims_service.get_claim(world["tenant"], claim["id"], _staff(world))
        assert staff_view["late_reason"] == "Customer was abroad; photos taken at pickup"
        customer_view = claims_service.get_claim(world["tenant"], claim["id"], _customer(world, portal))
        assert customer_view["filed_late"] is True
        assert "late_reason" not in customer_view
        audit = _rows(
            admin,
            "SELECT after_state->>'filed_late' FROM audit_log WHERE tenant_id = %s AND entity_type = 'damage_claim'",
            (world["tenant"],),
        )
        assert audit == [("true",)]

    def test_a_reason_on_an_on_time_claim_is_not_stored(self, admin, world, portal):
        _collected(admin, world, portal, container=0, days_ago=1)

        claim = _file(world, _staff(world), late_reason="not needed")

        assert claim["filed_late"] is False
        assert _claims(admin, world) == [(None,)]

    def test_staff_cannot_file_for_a_customer_with_no_goods_on_the_container(self, admin, world, portal):
        with pytest.raises(BusinessRuleViolationError) as exc:
            _file(world, _staff(world), container=2)

        assert exc.value.rule_id == "CUSTOMER_NOT_ON_CONTAINER"

    def test_the_database_refuses_a_blank_late_reason(self, admin, world, portal):
        with pytest.raises(psycopg2.errors.CheckViolation), admin.cursor() as cur:
            cur.execute(
                "INSERT INTO damage_claim (tenant_id, customer_id, container_id, description, status, reference, late_reason) "
                "VALUES (%s, %s, %s, 'x', 'filed', 'DC-BLANK', '  ')",
                (world["tenant"], world["customers"][0], world["containers"][0]),
            )


class TestReleaseNoteValidityPolicy:
    def test_validity_follows_the_grace_period_until_set(self, world):
        _set_policy(world, "storage_fee", {"enabled": True, "grace_period_days": 21, "daily_fee_per_carton_ngn": 500})
        assert release_note_validity_days(world["tenant"]) == 21

        _set_policy(world, "release_note", {"validity_days": 30})
        assert release_note_validity_days(world["tenant"]) == 30

        _set_policy(world, "release_note", {"validity_days": None})
        assert release_note_validity_days(world["tenant"]) == 21

    def test_no_grace_period_falls_back_to_fourteen_days(self, world):
        _set_policy(world, "storage_fee", {"enabled": True, "grace_period_days": 0, "daily_fee_per_carton_ngn": 500})

        assert release_note_validity_days(world["tenant"]) == 14

    def test_the_new_policies_are_listed_with_their_defaults(self, world):
        listed = policies.get_tenant_policies(world["tenant"])["policies"]

        assert listed["claims"] == {"window_days": 7}
        assert listed["release_note"] == {"validity_days": None}
        assert listed["reminder_days"] == {"storage_first_reminder": 7}
