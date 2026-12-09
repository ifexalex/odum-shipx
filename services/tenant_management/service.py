"""Tenant management: one entry point over the sub-domain modules (audit BE-13).

``service.py`` was one 3,041-line module. The code now lives by sub-domain, and this module re-exports every public
function so the handler, other services and tests keep calling ``service.<name>``:

* ``tenants``: tenant creation and lifecycle, onboarding leads, platform dashboard and activity.
* ``offboarding_export``: a leaving tenant's data export (BE-10).
* ``activation``: account activation and the audit record for access emails.
* ``users``: staff users.
* ``customers``: customer records, GDPR erasure and export, self-registration, invites.
* ``tenant_config``: configuration keys, webhook, Paystack, notification templates, report.
* ``rates``: dollar-rate markup, CBM rates, charge types, container capacities.
* ``platform``: platform settings, plans, notification gateways. (Limit overrides: ``limit_overrides``, Phase 4c.)

Patch a collaborator (``log_audit``, ``get_identity_provider``, ...) on the module that calls it, not here: a name
re-exported here is a separate binding.
"""

# The repository, as ``service.repo``: one module object shared by every sub-domain module, so patching an attribute
# on it reaches all of them.
from shared.webhook import (
    list_webhook_deliveries,
    retry_webhook_delivery,
)

from . import repository as repo
from .activation import (
    activate_account,
    get_activation_preview,
    issue_activation,
    resend_activation,
)
from .contact_change import (
    confirm_contact_change,
    drop_unchanged_contact_fields,
    request_contact_change,
)
from .customer_merge import (
    merge_customers,
)
from .customers import (
    SELF_REGISTRATION_CONFIG_KEY,
    accept_customer_invite,
    anonymise_customer,
    create_customer,
    export_customer_data,
    get_customer,
    get_customer_for_user,
    get_customer_invite_public,
    get_customer_stats,
    get_self_registration_setting,
    issue_customer_invite,
    list_customers,
    self_register_customer,
    set_self_registration_enabled,
    update_customer,
    update_customer_credit,
)
from .dashboard import (
    get_admin_dashboard,
)
from .offboarding_export import (
    EXPORT_LINK_SECONDS,
    create_offboarding_export_link,
    get_offboarding_export,
    queue_offboarding_export,
)
from .plan_and_export import (
    create_tenant_data_export_link,
    get_tenant_data_export_status,
    get_tenant_plan,
    request_plan_upgrade,
    request_tenant_data_export,
)
from .platform import (
    get_gateway_settings,
    get_plans,
    get_platform_settings,
    get_tenant_quota,
    update_gateway_settings,
    update_plan,
    update_platform_settings,
)
from .policies import (
    get_tenant_policies,
    update_tenant_policy,
)
from .rates import (
    DEFAULT_CONTAINER_CAPACITIES,
    create_charge_type,
    create_container_capacity,
    deactivate_charge_type,
    delete_container_capacity,
    get_cbm_rate,
    get_dollar_rate,
    list_charge_types,
    list_container_capacities,
    list_rate_history,
    update_cbm_rate,
    update_charge_type,
    update_container_capacity,
    update_dollar_rate,
)
from .reports import (
    create_scheduled_report,
    delete_scheduled_report,
    get_deeper_report,
    list_scheduled_reports,
    update_scheduled_report,
)
from .security import (
    get_tenant_security_settings,
    get_user_sessions,
    sign_out_user_everywhere,
    update_tenant_security_settings,
)
from .statement import (
    create_customer_note,
    delete_customer_note,
    get_customer_statement,
    list_customer_notes,
)
from .suspensions import (
    activate_tenant,
    cancel_scheduled_suspension,
    list_suspensions,
    suspend_tenant,
)
from .tenant_approvals import (
    get_tenant_approvals,
)
from .tenant_config import (
    configure_payout_account,
    get_notification_template,
    get_tenant_config,
    get_tenant_report,
    list_nigerian_banks,
    list_notification_templates,
    rotate_webhook_secret,
    test_paystack_connection,
    test_webhook_delivery,
    update_paystack_config,
    update_tenant_config,
    upsert_notification_template,
)
from .tenants import (
    DEFAULT_CONFIGS,
    create_onboarding_request,
    create_tenant,
    get_onboarding_request,
    get_platform_dashboard,
    get_tenant,
    list_onboarding_requests,
    list_platform_audit_log,
    list_tenant_activity,
    list_tenants,
    offboard_tenant,
    reactivate_tenant,
    update_onboarding_request_status,
    update_tenant,
)
from .users import (
    TIER_USER_LIMITS,
    create_user,
    deactivate_user,
    get_user,
    get_user_by_cognito_sub,
    list_users,
    reactivate_user,
    resend_user_invite,
    reset_user_password,
    update_user,
)

__all__ = [
    "DEFAULT_CONFIGS",
    "DEFAULT_CONTAINER_CAPACITIES",
    "EXPORT_LINK_SECONDS",
    "SELF_REGISTRATION_CONFIG_KEY",
    "TIER_USER_LIMITS",
    "accept_customer_invite",
    "activate_account",
    "activate_tenant",
    "anonymise_customer",
    "cancel_scheduled_suspension",
    "configure_payout_account",
    "confirm_contact_change",
    "create_charge_type",
    "create_container_capacity",
    "create_customer",
    "create_customer_note",
    "create_offboarding_export_link",
    "create_onboarding_request",
    "create_scheduled_report",
    "create_tenant",
    "create_tenant_data_export_link",
    "create_user",
    "deactivate_charge_type",
    "deactivate_user",
    "delete_container_capacity",
    "delete_customer_note",
    "delete_scheduled_report",
    "drop_unchanged_contact_fields",
    "export_customer_data",
    "get_activation_preview",
    "get_admin_dashboard",
    "get_cbm_rate",
    "get_customer",
    "get_customer_for_user",
    "get_customer_invite_public",
    "get_customer_statement",
    "get_customer_stats",
    "get_deeper_report",
    "get_dollar_rate",
    "get_gateway_settings",
    "get_notification_template",
    "get_offboarding_export",
    "get_onboarding_request",
    "get_plans",
    "get_platform_dashboard",
    "get_platform_settings",
    "get_self_registration_setting",
    "get_tenant",
    "get_tenant_approvals",
    "get_tenant_config",
    "get_tenant_data_export_status",
    "get_tenant_plan",
    "get_tenant_policies",
    "get_tenant_quota",
    "get_tenant_report",
    "get_tenant_security_settings",
    "get_user",
    "get_user_by_cognito_sub",
    "get_user_sessions",
    "issue_activation",
    "issue_customer_invite",
    "list_charge_types",
    "list_container_capacities",
    "list_customer_notes",
    "list_customers",
    "list_nigerian_banks",
    "list_notification_templates",
    "list_onboarding_requests",
    "list_platform_audit_log",
    "list_rate_history",
    "list_scheduled_reports",
    "list_suspensions",
    "list_tenant_activity",
    "list_tenants",
    "list_users",
    "list_webhook_deliveries",
    "merge_customers",
    "offboard_tenant",
    "queue_offboarding_export",
    "reactivate_tenant",
    "reactivate_user",
    "repo",
    "request_contact_change",
    "request_plan_upgrade",
    "request_tenant_data_export",
    "resend_activation",
    "resend_user_invite",
    "reset_user_password",
    "retry_webhook_delivery",
    "rotate_webhook_secret",
    "self_register_customer",
    "set_self_registration_enabled",
    "sign_out_user_everywhere",
    "suspend_tenant",
    "test_paystack_connection",
    "test_webhook_delivery",
    "update_cbm_rate",
    "update_charge_type",
    "update_container_capacity",
    "update_customer",
    "update_customer_credit",
    "update_dollar_rate",
    "update_gateway_settings",
    "update_onboarding_request_status",
    "update_paystack_config",
    "update_plan",
    "update_platform_settings",
    "update_scheduled_report",
    "update_tenant",
    "update_tenant_config",
    "update_tenant_policy",
    "update_tenant_security_settings",
    "update_user",
    "upsert_notification_template",
]
