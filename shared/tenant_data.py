"""Every table that holds a tenant's data, in one list.

Two jobs walk a tenant's data table by table: the offboarding export (``services/scheduled/offboarding_export.py``)
reads all of it, and the 90-day cleanup (``services/scheduled/data_cleanup.py``) deletes all of it. Before this module
each kept its own list, and the cleanup's had fallen behind the schema by about twenty tables, so a tenant with a
payment claim, a warehouse or a staff notification could not be deleted at all.

``TENANT_TABLES`` is in parent-first order: a table comes after every table it references, unless that reference
cascades or is set null on delete. Exporting walks it forwards; deleting walks it backwards. A unit test reads the
migrations and fails if a table is missing from this list (or from ``NOT_TENANT_DATA``) or if the order breaks a
foreign key (``tests/unit/test_tenant_data.py``).
"""

import re
from dataclasses import dataclass, field

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class TenantTable:
    """One table of tenant data and how to find a tenant's rows in it.

    Attributes:
        name: The table.
        via: For a table with no ``tenant_id`` column, ``(foreign_key_column, parent_table)``: its rows belong to the
            tenant that owns the parent row. ``None`` for a table with its own ``tenant_id``.
        omit: Columns left out of the export: secrets and hashes of secrets, which are of no use to the tenant and
            must not leave the database.
        decrypt: Columns stored encrypted with ``shared.encryption``; the export holds their plaintext.
    """

    name: str
    via: tuple[str, str] | None = None
    omit: frozenset[str] = field(default_factory=frozenset)
    decrypt: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        # Table and column names are interpolated into SQL; they come from this file, never from input.
        names = [self.name, *self.omit, *self.decrypt, *(self.via or ())]
        bad = [n for n in names if not _IDENTIFIER.match(n)]
        if bad:
            raise ValueError(f"not an SQL identifier: {bad}")

    def select_sql(self) -> str:
        """``SELECT`` for this tenant's rows, with one ``%s`` for the tenant id."""
        if self.via is None:
            return f"SELECT * FROM {self.name} WHERE tenant_id = %s"
        column, parent = self.via
        return (
            f"SELECT child.* FROM {self.name} child "
            f"JOIN {parent} parent ON parent.id = child.{column} WHERE parent.tenant_id = %s"
        )

    def delete_sql(self) -> str:
        """``DELETE`` of this tenant's rows, with one ``%(tenant_id)s`` parameter, ``RETURNING 1``."""
        if self.via is None:
            return f"DELETE FROM {self.name} WHERE tenant_id = %(tenant_id)s RETURNING 1"
        column, parent = self.via
        return f"DELETE FROM {self.name} WHERE {column} IN (SELECT id FROM {parent} WHERE tenant_id = %(tenant_id)s) RETURNING 1"


#: Parent-first. Comments name the references that fix a table's place.
TENANT_TABLES: tuple[TenantTable, ...] = (
    TenantTable("tenant_user"),  # referenced by nearly every table (created_by, actor_id, ...)
    TenantTable("tenant_user_role"),
    TenantTable("tenant_user_activation", omit=frozenset({"token_hash"})),
    TenantTable("tenant_config"),  # secrets inside config_value are removed by the export, see redact_config
    TenantTable("tenant_policy_history"),  # → tenant_user
    TenantTable("tenant_counter"),
    TenantTable("charge_type"),
    TenantTable("warehouse"),
    TenantTable("notification_template"),
    TenantTable("rate_history"),
    TenantTable("container"),
    TenantTable("container_capacity"),
    TenantTable("container_event"),  # → container
    TenantTable("container_document"),  # → container
    TenantTable("container_cost"),  # → container, tenant_user
    TenantTable("accounting_period"),  # → tenant_user
    TenantTable("customer"),  # → tenant_user
    TenantTable("customer_note"),  # → customer, tenant_user
    TenantTable("customer_invite", omit=frozenset({"token_hash"})),  # → customer
    TenantTable("customer_contact_change", omit=frozenset({"code_hash"})),  # → customer
    TenantTable("customer_virtual_account"),  # → customer
    TenantTable("manifest"),  # → container
    TenantTable("manifest_evidence", via=("manifest_id", "manifest")),
    TenantTable("packing_list"),  # → container, customer, manifest
    TenantTable("packing_list_item", via=("packing_list_id", "packing_list")),
    TenantTable("shipment_tracking"),  # → packing_list_item
    TenantTable("tracking_event", via=("shipment_tracking_id", "shipment_tracking")),
    TenantTable("billing"),  # → customer, container, packing_list
    TenantTable("credit_debit_note"),  # → billing, customer, tenant_user
    TenantTable("misc_charge", via=("billing_id", "billing")),
    TenantTable("payment_record"),  # → billing
    TenantTable("payment_reversal_request"),  # → payment_record, billing, tenant_user
    TenantTable("dva_unapplied_receipt"),  # → customer, customer_virtual_account
    TenantTable("payment_claim"),  # → billing, payment_record
    TenantTable("storage_fee_log"),  # → billing, container, misc_charge
    TenantTable("cbm_dispute"),  # → billing, packing_list
    TenantTable("release_note", omit=frozenset({"pickup_code_hash"})),  # → billing, container, release_note
    TenantTable("credit_release_request"),  # → billing, customer, warehouse, release_note
    TenantTable("pickup_record", decrypt=frozenset({"id_number"})),  # → release_note
    TenantTable("carryover_ledger"),  # → billing, release_note
    TenantTable("damage_claim"),  # → container, packing_list
    TenantTable("claim_evidence", via=("damage_claim_id", "damage_claim")),
    TenantTable("refund_request", decrypt=frozenset({"account_number", "account_name"})),  # → billing, damage_claim
    TenantTable("claim_resolution"),  # → damage_claim, refund_request
    TenantTable("billing_credit_application"),  # → billing, refund_request
    TenantTable("missing_item"),  # → manifest, packing_list
    TenantTable("seized_item"),  # → container, packing_list_item
    TenantTable("staff_notification"),
    TenantTable("staff_notification_read"),  # → staff_notification
    TenantTable("announcement_request"),
    TenantTable("notification_log"),  # → notification_log (retries)
    TenantTable("webhook_delivery"),
    TenantTable("scheduled_report"),
    TenantTable("usage_record"),
    TenantTable("audit_log"),
)

#: Tables in the schema that are not a tenant's data, and why. Each still has to be handled when a tenant is deleted
#: if it references the tenant: see ``services/scheduled/data_cleanup.py``.
NOT_TENANT_DATA: dict[str, str] = {
    "tenant": "the tenant row itself: exported separately as tenant.jsonl, deleted last",
    "platform_audit_log": "the platform's record of admin actions; anonymised, not deleted, when the tenant goes",
    "impersonation_session": "the platform's record of support sessions; deleted with the tenant (target is NOT NULL)",
    "platform_settings": "platform-wide settings, no tenant",
    "tenant_onboarding_request": "the platform's sales lead; its tenant_id is set null when the tenant is deleted",
    "tenant_offboarding_export": "the record of this export itself; cascades with the tenant",
    "idempotency_key": "ephemeral 24h POST idempotency cache; not tenant business data",
    "platform_user": "the platform admin directory; no tenant",
    "platform_approval": "the platform's two-person approvals; anonymised, not deleted, when the tenant goes",
    "tenant_metrics_daily": "derived daily counts for the platform console; cascades with the tenant",
    "job_run": "the platform's scheduled-job history; no tenant",
    "maintenance_window": "the platform's maintenance schedule; no tenant",
    "platform_announcement": "the platform's notices to tenant admins; no tenant column",
    "plan_version": "the platform's plan catalogue; no tenant column",
    "tenant_subscription": "the platform's commercial record of the tenant's plan; cascades with the tenant",
    "subscription_invoice": "the platform's invoices to the tenant (shown on its Plan page); cascades with the tenant",
    "tenant_limit_override": "the platform's register of limit overrides for the tenant; cascades with the tenant",
    "feature_flag": "the platform's feature flag catalogue; no tenant column",
    "feature_flag_tenant": "the platform's feature flag setting for the tenant; cascades with the tenant",
    "security_event": "the platform's security log (ids and addresses only); its tenant reference is cleared, not deleted",
    "onboarding_request_stage": "the platform's stage history of a company onboarding lead; no tenant column",
    "onboarding_request_note": "platform admins' notes on a company onboarding lead; no tenant column",
    "platform_notification_template": "ShipX's default message wording, which tenants inherit; no tenant column",
    "support_session_access": "the platform's record of what a support session opened; cascades with the session",
    "rate_limit_window": "the platform's rate-limit counters (hashed keys, minutes to hours long); no tenant column",
    "notification_delivery_daily": "derived daily delivery counts for the platform console; cascades with the tenant",
    "platform_announcement_read": "which admin read a platform notice; the platform's record, cascades with the tenant",
    "tenant_health": "the platform's derived health score; cascades with the tenant",
    "tenant_suspension": "the platform's suspension history for the tenant; cascades with the tenant",
    "tenant_note": "platform staff's internal notes about the tenant; cascades with the tenant",
    "tenant_contact": "the platform's contacts at the tenant; cascades with the tenant",
    "platform_fee_ledger": "ODUM's platform DVA fee collection and split-tampering ledger; cascades with the tenant",
    "message_credit_ledger": "the platform's record of the tenant's message credits; cascades with the tenant",
    "usage_charge": "the platform's usage charges to the tenant (message overage); cascades with the tenant",
    "tenant_addon": "the platform's record of the tenant's paid add-ons; cascades with the tenant",
}

#: Keys inside ``tenant_config.config_value`` that hold credentials, by config key.
_CONFIG_SECRETS: dict[str, tuple[str, ...]] = {
    "webhook_config": ("secret",),
    "paystack_config": ("secret_key_encrypted",),
}


def redact_config(config_key: str, config_value: object) -> object:
    """``config_value`` without the credentials it holds (the webhook signing secret, the Paystack key)."""
    secrets = _CONFIG_SECRETS.get(config_key)
    if not secrets or not isinstance(config_value, dict):
        return config_value
    return {k: v for k, v in config_value.items() if k not in secrets}


def table(name: str) -> TenantTable:
    """The inventory entry for ``name``."""
    for entry in TENANT_TABLES:
        if entry.name == name:
            return entry
    raise KeyError(name)
