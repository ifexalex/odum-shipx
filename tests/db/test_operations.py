"""Operations against a real database (platform audit Phase 3a, migration 085).

The code runs as the application role, so these check what mocks cannot: the delivery counts are read from
``notification_log`` in the tenant's own scope and written to the platform-only table (whose RLS hides it from the
tenant), a refresh replaces the tenant-day, and a queued manual run is claimed by the job that starts.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.db


@pytest.fixture
def tenant(admin, world):
    """``world``'s tenant with notification_log rows; the 085 table present, its rows and job runs removed afterwards."""
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.notification_delivery_daily')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 085 (notification_delivery_daily missing)")
        rows = [
            ("sms", "sent", "africastalking", None),
            ("sms", "delivered", "africastalking", None),
            ("whatsapp", "failed", None, "Meta 131026: +2348169760253 undeliverable"),
            ("whatsapp", "failed", None, "Meta 131026: +2348000000001 undeliverable"),
            ("email", "suppressed", None, "no consent"),
        ]
        for channel, status, provider, error in rows:
            cur.execute(
                "INSERT INTO notification_log (tenant_id, event_type, channel, status, provider, error_detail, "
                "recipient_masked, recipient_name, message_body) VALUES (%s, 'test', %s, %s, %s, %s, '****0253', 'Ada', 'hi')",
                (world["tenant"], channel, status, provider, error),
            )
    yield world["tenant"]
    with admin.cursor() as cur:
        cur.execute("DELETE FROM notification_delivery_daily WHERE tenant_id = %s", (world["tenant"],))
        cur.execute("DELETE FROM notification_log WHERE tenant_id = %s", (world["tenant"],))
        cur.execute("DELETE FROM job_run WHERE job = 'data_cleanup' AND request_id = 'ops-db-test'")


def test_delivery_counts_land_in_the_platform_table_redacted(admin, tenant):
    from services.scheduled import delivery_metrics

    today = datetime.now(UTC).date()
    delivery_metrics.store_day(tenant, today, delivery_metrics.compute_day(tenant, today), datetime.now(UTC))

    with admin.cursor() as cur:
        cur.execute(
            "SELECT channel, provider, status, reason, count FROM notification_delivery_daily WHERE tenant_id = %s ORDER BY 1, 3",
            (tenant,),
        )
        rows = cur.fetchall()
    assert rows == [
        ("email", "", "suppressed", "no consent", 1),
        ("sms", "africastalking", "delivered", "", 1),
        ("sms", "africastalking", "sent", "", 1),
        ("whatsapp", "", "failed", "Meta 131026: [number] undeliverable", 2),
    ]


def test_a_refresh_replaces_the_day_and_the_tenant_cannot_read_it(admin, tenant):
    from services.scheduled import delivery_metrics
    from shared.db import execute_with_tenant

    today = datetime.now(UTC).date()
    first = datetime.now(UTC)
    delivery_metrics.store_day(tenant, today, delivery_metrics.compute_day(tenant, today), first)
    with admin.cursor() as cur:
        cur.execute("DELETE FROM notification_log WHERE tenant_id = %s AND channel = 'whatsapp'", (tenant,))
    delivery_metrics.store_day(tenant, today, delivery_metrics.compute_day(tenant, today), first + timedelta(seconds=1))

    with admin.cursor() as cur:
        cur.execute("SELECT DISTINCT channel FROM notification_delivery_daily WHERE tenant_id = %s ORDER BY 1", (tenant,))
        assert [r[0] for r in cur.fetchall()] == ["email", "sms"]  # the WhatsApp rows went with their log rows
    assert execute_with_tenant(tenant, "SELECT * FROM notification_delivery_daily") == []  # platform-only


def test_the_delivery_summary_reads_the_counts(tenant):
    from services.scheduled import delivery_metrics
    from services.tenant_management import operations

    today = datetime.now(UTC).date()
    delivery_metrics.store_day(tenant, today, delivery_metrics.compute_day(tenant, today), datetime.now(UTC))
    summary = operations.delivery_summary(1)
    mine = next(t for t in summary["tenants"] if t["tenant_id"] == tenant)
    assert (mine["sent"], mine["failed"], mine["suppressed"]) == (2, 2, 1)
    assert any(r["reason"] == "Meta 131026: [number] undeliverable" for r in summary["reasons"])


def test_a_queued_manual_run_is_claimed_by_the_job(admin, tenant):
    from shared import job_runs

    with patch("shared.job_runs.current_request_id", return_value="ops-db-test"):
        queued = job_runs.queue_manual_run("data_cleanup", requested_by=None)
        handler = job_runs.tracked_job("data_cleanup")(MagicMock(return_value={"tenants_deleted": 0, "errors": 0}))
        handler({"trigger": "manual", "run_id": str(queued["id"])}, None)

    with admin.cursor() as cur:
        cur.execute("SELECT status, trigger, finished_at IS NOT NULL FROM job_run WHERE id = %s", (str(queued["id"]),))
        assert cur.fetchone() == ("succeeded", "manual", True)
        cur.execute("SELECT COUNT(*) FROM job_run WHERE request_id = 'ops-db-test'")
        assert cur.fetchone()[0] == 1  # claimed, not a second row


def test_a_run_that_cannot_start_is_closed(admin, tenant):
    from shared import job_runs

    with patch("shared.job_runs.current_request_id", return_value="ops-db-test"):
        queued = job_runs.queue_manual_run("data_cleanup", requested_by=None)
    job_runs.fail_queued_run(str(queued["id"]), "Could not start the job (ClientError)")
    with admin.cursor() as cur:
        cur.execute("SELECT status, error_summary FROM job_run WHERE id = %s", (str(queued["id"]),))
        assert cur.fetchone() == ("failed", "Could not start the job (ClientError)")


def test_the_jobs_list_reads_the_real_schema(tenant):
    from services.tenant_management import operations

    with patch.object(operations, "get_job_trigger", return_value=None):
        jobs = operations.list_jobs()
    assert {j["name"] for j in jobs["jobs"]} >= {"data_cleanup", "webhook_retry", "scheduled_reports"}


def test_the_runs_page_and_status_read_the_real_schema(tenant):
    from services.tenant_management import operations

    with patch("shared.job_runs.current_request_id", return_value="ops-db-test"):
        from shared.job_runs import queue_manual_run

        queue_manual_run("data_cleanup", requested_by=None)
    page = operations.list_job_runs("data_cleanup", limit=5)
    assert page["runs"][0]["status"] == "queued" and page["runs"][0]["requested_by_name"] is None
    with (
        patch.object(operations, "get_metrics_reader", return_value=None),
        patch.object(operations, "get_job_trigger", return_value=None),
    ):
        status = operations.system_status()
    db_check = next(c for c in status["groups"][0]["checks"] if c["key"] == "db_round_trip")
    assert db_check["value"] is not None
