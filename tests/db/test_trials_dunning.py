"""Trials and dunning against a real database (platform audit Phase 4b, migration 089).

As the application role: a trial starts on the subscription, its reminders go once each, it expires on its date and
suspends the tenant, and converting lifts that suspension. An overdue invoice reaches the final reminder, then (a week
later) a suspension proposal with no requester, and paying it withdraws the proposal. The jobs sweep every tenant, so
assertions are on this test's own rows, never on counts.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest

from shared.tenant_context import TenantContext, UserRole

pytestmark = pytest.mark.db


def _platform() -> TenantContext:
    return TenantContext(tenant_id="PLATFORM", user_id=str(uuid.uuid4()), role=UserRole.PLATFORM_ADMIN)


@pytest.fixture
def tenant(admin):
    """One active starter tenant, its rows removed afterwards."""
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.tenant_subscription'), to_regclass('public.plan_version')")
        if None in cur.fetchone():
            pytest.skip("database is not migrated to 089")
        cur.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'tenant_subscription' AND column_name = 'trial_ends_at'"
        )
        if cur.fetchone() is None:
            pytest.skip("database is not migrated to 089 (trial_ends_at missing)")
    tid = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) VALUES (%s, %s, %s, %s, %s)",
            (tid, "Trial Co", "trial@example.test", "starter", f"trial-{tid[:8]}"),
        )
    yield tid
    with admin.cursor() as cur:
        cur.execute("UPDATE subscription_invoice SET dunning_approval_id = NULL WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM platform_approval WHERE target_tenant_id = %s", (tid,))
        cur.execute("DELETE FROM subscription_invoice WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant_subscription WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant_suspension WHERE tenant_id = %s", (tid,))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant WHERE id = %s", (tid,))


def _quiet():
    """No email, events or session teardown leaves the test."""
    return (
        patch("services.tenant_management.trials.email_tenant_admins", return_value=1),
        patch("services.tenant_management.dunning.email_tenant_admins", return_value=1),
        patch("services.tenant_management.suspensions.email_tenant_admins", return_value=0),
        patch("services.tenant_management.suspensions.publish_event"),
        patch("services.tenant_management.approvals.send_platform_email"),
        patch("shared.notifications.enqueue_notifications"),
        patch("services.tenant_management.impersonation.end_all_sessions_for_tenant"),
    )


def _start(patches):
    for p in patches:
        p.start()


def _stop(patches):
    for p in patches:
        p.stop()


def _row(admin, sql: str, params: tuple) -> tuple:
    with admin.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def test_a_trial_reminds_twice_expires_and_converts(admin, tenant):
    from services.tenant_management import subscriptions, trials

    patches = _quiet()
    _start(patches)
    try:
        subscriptions.ensure_subscription(tenant, "starter", 3)
        status, ends = _row(admin, "SELECT status, trial_ends_at FROM tenant_subscription WHERE tenant_id = %s", (tenant,))
        assert status == "trialing"
        now = datetime.now(UTC)
        assert timedelta(days=2, hours=23) < ends - now <= timedelta(days=3)

        trials.run(now)  # 3 days left: the 7-day reminder
        trials.run(now)  # nothing new
        assert _row(admin, "SELECT trial_reminders_sent FROM tenant_subscription WHERE tenant_id = %s", (tenant,))[0] == 1
        trials.run(ends - timedelta(hours=12))  # the last-day reminder
        assert _row(admin, "SELECT trial_reminders_sent FROM tenant_subscription WHERE tenant_id = %s", (tenant,))[0] == 2

        trials.run(ends + timedelta(minutes=1))
        assert _row(admin, "SELECT status, cancel_reason FROM tenant_subscription WHERE tenant_id = %s", (tenant,)) == (
            "expired",
            "trial_ended",
        )
        assert _row(admin, "SELECT status FROM tenant WHERE id = %s", (tenant,))[0] == "suspended"
        assert _row(admin, "SELECT category, status FROM tenant_suspension WHERE tenant_id = %s", (tenant,)) == (
            "trial_ended",
            "active",
        )
        assert subscriptions.revenue_summary()["trials"]  # listed as a recently expired trial

        sub = trials.convert(_platform(), tenant, "Signed")
        assert sub["status"] == "active" and sub["converted_at"] is not None
        assert _row(admin, "SELECT status FROM tenant WHERE id = %s", (tenant,))[0] == "active"
        assert _row(admin, "SELECT status, end_reason FROM tenant_suspension WHERE tenant_id = %s", (tenant,)) == (
            "ended",
            "lifted",
        )
    finally:
        _stop(patches)


def test_an_overdue_invoice_is_chased_then_a_suspension_is_proposed_and_withdrawn_on_payment(admin, tenant):
    from services.tenant_management import dunning, repository, subscriptions
    from services.tenant_management.models import MarkInvoicePaidRequest, RecordSubscriptionInvoiceRequest

    patches = _quiet()
    _start(patches)
    try:
        subscriptions.ensure_subscription(tenant, "starter")
        today = datetime.now(UTC).date()
        invoice = subscriptions.record_invoice(
            _platform(),
            tenant,
            RecordSubscriptionInvoiceRequest(
                period_start=today - timedelta(days=60),
                period_end=today - timedelta(days=31),
                amount_minor=9900,
                currency="USD",
                issued_at=today - timedelta(days=36),
                due_at=today - timedelta(days=22),
            ),
        )
        now = datetime.now(UTC)
        dunning.run(now)  # 22 days overdue but nothing sent yet: the final reminder only
        stage, last = _row(
            admin, "SELECT dunning_stage, dunning_last_at FROM subscription_invoice WHERE id = %s", (invoice["id"],)
        )
        assert stage == 3 and last is not None

        dunning.run(now + timedelta(days=8))  # a week after the final reminder: a proposal
        stage, approval_id = _row(
            admin, "SELECT dunning_stage, dunning_approval_id FROM subscription_invoice WHERE id = %s", (invoice["id"],)
        )
        assert stage == 4 and approval_id is not None
        action, status, requested_by = _row(
            admin, "SELECT action, status, requested_by FROM platform_approval WHERE id = %s", (approval_id,)
        )
        assert (action, status, requested_by) == ("non_payment_suspension", "pending", None)
        assert _row(admin, "SELECT status FROM tenant WHERE id = %s", (tenant,))[0] == "active"  # nothing suspended

        past_due = [r for r in subscriptions.revenue_summary()["past_due"] if r["tenant_id"] == tenant]
        assert past_due[0]["proposal_status"] == "pending" and past_due[0]["days_overdue"] >= 22
        page, _, _, _ = repository.list_tenants(limit=200, billing="past_due")
        assert tenant in {str(t["id"]) for t in page}

        paid = subscriptions.mark_paid(_platform(), tenant, invoice["id"], MarkInvoicePaidRequest(paid_at=date.today()))
        assert paid["dunning"]["proposal_withdrawn"] is True
        assert _row(admin, "SELECT status FROM platform_approval WHERE id = %s", (approval_id,))[0] == "cancelled"
    finally:
        _stop(patches)


def test_the_approved_proposal_schedules_the_suspension(admin, tenant):
    from services.tenant_management import dunning, subscriptions
    from services.tenant_management.models import RecordSubscriptionInvoiceRequest

    patches = _quiet()
    _start(patches)
    try:
        subscriptions.ensure_subscription(tenant, "starter")
        today = datetime.now(UTC).date()
        subscriptions.record_invoice(
            _platform(),
            tenant,
            RecordSubscriptionInvoiceRequest(
                period_start=today - timedelta(days=40),
                period_end=today - timedelta(days=10),
                amount_minor=9900,
                currency="USD",
                issued_at=today - timedelta(days=20),
                due_at=today - timedelta(days=5),
            ),
        )
        result = dunning.execute_suspension({"tenant_id": tenant, "grace_days": 3}, str(uuid.uuid4()), None)
        assert result["suspension"]["status"] == "scheduled" and result["suspension"]["category"] == "non_payment"
        assert _row(admin, "SELECT status FROM tenant WHERE id = %s", (tenant,))[0] == "active"  # the grace period

        settled = dunning.settle(tenant, actor_id=None, platform_user_id=None)
        assert settled["overdue_left"] == 1 and settled["suspension_cancelled"] is False
    finally:
        _stop(patches)
