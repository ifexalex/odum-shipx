"""The onboarding pipeline and data requests against a real database (platform audit Phase 5b, migration 094).

The stage trigger records every status change however it happens; owner, next step and notes are kept; the pipeline's
medians and conversion run on the real tables; the data requests list joins customer exports and erasures, tenant
exports and scheduled deletions. Assertions are on this test's own rows.
"""

import uuid

import pytest

from shared.tenant_context import TenantContext, UserRole

pytestmark = pytest.mark.db


@pytest.fixture
def lead(admin):
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.onboarding_request_stage')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 094")
        cur.execute(
            "INSERT INTO tenant_onboarding_request (company_name, contact_name, contact_email) "
            "VALUES ('Pipeline Co', 'Lead', 'lead@example.test') RETURNING id"
        )
        lid = str(cur.fetchone()[0])
    yield lid
    with admin.cursor() as cur:
        cur.execute("DELETE FROM tenant_onboarding_request WHERE id = %s", (lid,))


def _ctx() -> TenantContext:
    return TenantContext(tenant_id="PLATFORM", user_id=str(uuid.uuid4()), role=UserRole.PLATFORM_ADMIN)


def test_a_lead_moves_through_the_pipeline(admin, lead):
    from services.tenant_management import onboarding_pipeline
    from services.tenant_management.models import UpdateOnboardingRequest

    ctx = _ctx()
    onboarding_pipeline.update(ctx, lead, UpdateOnboardingRequest(status="contacted", next_step="Send pricing"))
    onboarding_pipeline.add_note(ctx, lead, "Called; interested in Lagos corridor")
    detail = onboarding_pipeline.get_request(lead)
    assert detail["status"] == "contacted" and detail["next_step"] == "Send pricing"
    assert [s["status"] for s in detail["stages"]] == ["new", "contacted"]
    assert detail["stages"][0]["left_at"] is not None and detail["stages"][1]["left_at"] is None
    assert [n["body"] for n in detail["team_notes"]] == ["Called; interested in Lagos corridor"]
    assert detail["notes_count"] == 1

    # Provisioning flips the status outside this module: the trigger still records it.
    with admin.cursor() as cur:
        cur.execute("UPDATE tenant_onboarding_request SET status = 'provisioned' WHERE id = %s", (lead,))
    after = onboarding_pipeline.get_request(lead)
    assert after["provisioned_at"] is not None
    assert [s["status"] for s in after["stages"]] == ["new", "contacted", "provisioned"]

    numbers = onboarding_pipeline.pipeline()
    assert numbers["provisioned"] >= 1 and numbers["received"] >= 1
    assert {s["status"] for s in numbers["stages"]} == {"new", "contacted", "approved"}


def test_data_requests_join_every_source(admin):
    from services.tenant_management import data_requests

    tid = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug, status, offboarded_at, "
            "deletion_scheduled_at) VALUES (%s, 'Data Co', 'data@example.test', 'starter', %s, 'offboarded', NOW(), "
            "NOW() + INTERVAL '90 days')",
            (tid, f"data-{tid[:8]}"),
        )
        cur.execute("INSERT INTO tenant_offboarding_export (tenant_id, status) VALUES (%s, 'pending')", (tid,))
        for action, after in (("EXPORT", '{"exported_at": "now"}'), ("DELETE", '{"anonymised": true}')):
            cur.execute(
                "INSERT INTO audit_log (tenant_id, entity_type, entity_id, action, actor_role, after_state) "
                "VALUES (%s, 'customer', %s, %s, 'tenant_admin', %s::jsonb)",
                (tid, str(uuid.uuid4()), action, after),
            )
    try:
        result = data_requests.list_requests(tenant_id=tid)
        kinds = sorted(r["kind"] for r in result["requests"])
        assert kinds == ["customer_erasure", "customer_export", "tenant_deletion", "tenant_export"]
        assert all(r["tenant_name"] == "Data Co" for r in result["requests"])
        assert result["counts"]["tenant_export"] == 1
        only = data_requests.list_requests(tenant_id=tid, kind="customer_erasure")
        assert [r["kind"] for r in only["requests"]] == ["customer_erasure"]
        assert only["counts"]["customer_export"] == 1  # counts ignore the kind filter
    finally:
        with admin.cursor() as cur:
            cur.execute("DELETE FROM audit_log WHERE tenant_id = %s", (tid,))
            cur.execute("DELETE FROM tenant_offboarding_export WHERE tenant_id = %s", (tid,))
            cur.execute("DELETE FROM tenant WHERE id = %s", (tid,))
