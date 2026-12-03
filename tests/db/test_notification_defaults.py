"""Default notification templates against a real database (platform audit Phase 5c, migration 095).

A platform default reaches a tenant without its own template, the tenant's own wins over it, resetting the tenant's
brings the default back, and resetting the default brings the built-in back.
"""

import uuid

import pytest

from shared.tenant_context import TenantContext, UserRole

pytestmark = pytest.mark.db


@pytest.fixture
def tenant(admin):
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.platform_notification_template')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 095")
    tid = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) VALUES (%s, %s, %s, %s, %s)",
            (tid, "Template Co", "tpl@example.test", "business", f"tpl-{tid[:8]}"),
        )
    yield tid
    with admin.cursor() as cur:
        cur.execute("DELETE FROM notification_template WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM platform_notification_template WHERE event_type = 'payment_due' AND channel = 'sms'")
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (tid,))
        cur.execute("DELETE FROM audit_log WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant WHERE id = %s", (tid,))


def test_tenant_platform_built_in(admin, tenant):
    from services.tenant_management import notification_defaults, tenant_config
    from services.tenant_management.models import UpsertNotificationTemplateRequest
    from shared import notifications

    ctx = TenantContext(tenant_id="PLATFORM", user_id=str(uuid.uuid4()), role=UserRole.PLATFORM_ADMIN)

    def current() -> dict:
        return next(
            t for t in notification_defaults.list_for_tenant(tenant) if t["event_type"] == "payment_due" and t["channel"] == "sms"
        )

    assert current()["source"] == "built_in"
    notification_defaults.set_platform(ctx, "payment_due", "sms", "{company_name}: please pay {amount}", None)
    assert current()["source"] == "platform"
    notifications.evict_platform_templates()
    assert (
        notifications._get_custom_template(tenant, "payment_due", "sms")["template_body"] == "{company_name}: please pay {amount}"
    )

    tenant_config.upsert_notification_template(
        tenant, "payment_due", "sms", UpsertNotificationTemplateRequest(template_body="Our own: {amount}"), actor_id=None
    )
    assert current()["source"] == "tenant" and current()["default_source"] == "platform"
    assert notifications._get_custom_template(tenant, "payment_due", "sms")["template_body"] == "Our own: {amount}"

    notification_defaults.reset_for_tenant(tenant, "payment_due", "sms", actor_id=None)
    assert current()["source"] == "platform"
    notification_defaults.reset_platform(ctx, "payment_due", "sms")
    assert current()["source"] == "built_in"
