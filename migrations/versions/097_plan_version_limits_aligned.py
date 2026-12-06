"""097 — Version 1 plan limits aligned to the published tiers; tenants already above them keep the old limit 90 days.

Migration 088 seeded each tier's version 1 with placeholder limits (seats 10 / 50 / 999999, containers 5 / 25 / 999999,
storage 5 / 25 / 999999 GB). The tiers tenants are sold (``TIER_LIMITS``, the cost and monetization analysis) are:

    starter     5 seats,   5 containers a month,   5 GB,  2 warehouses,     1,500 messages a month
    business   20 seats,  15 containers a month,  25 GB,  5 warehouses,     6,000 messages a month
    enterprise 100 seats, 40 containers a month, 100 GB,  unlimited,      18,000 messages a month

1. Version 1 of each tier whose limits still equal 088's seed gets the published limits, warehouses and messages
   included, so the version states every limit it enforces. A version anyone has changed is left alone.
2. A lower limit must not strand a live tenant. For every tenant on an aligned version whose current usage is above a
   new limit (staff seats, containers created this month, stored GB), the migration records a limit override at the
   old 088 limit for that dimension, expiring in 90 days, with the reason stated — the tenant keeps the headroom it had,
   not just today's count. Platform admins see it in the overrides register and either
   extend it, move the tenant to a bigger plan, or let it lapse.

The counts run one tenant at a time in that tenant's RLS scope (``tenant_user``, ``container`` and ``usage_record``
only show a tenant its own rows); the plan and override rows are written in the PLATFORM scope.

Downgrade restores the 088 seed limits on version 1 where they still equal the aligned ones, and ends the overrides this
migration recorded.

Revision ID: 097
Revises: 096
"""

import json
from typing import Any

from alembic import op
from sqlalchemy import text

revision = "097"
down_revision = "096"
branch_labels = None
depends_on = None

_TENANT_SETTING = "app.current_tenant_id"
_GRACE = "90 days"
_REASON = "Usage was above the new plan limit when migration 097 aligned the plan; the old limit is kept for 90 days"

_SEED: dict[str, dict[str, Any]] = {
    "starter": {"users": 10, "containers_per_month": 5, "storage_gb": 5.0},
    "business": {"users": 50, "containers_per_month": 25, "storage_gb": 25.0},
    "enterprise": {"users": 999999, "containers_per_month": 999999, "storage_gb": 999999.0},
}

_ALIGNED: dict[str, dict[str, Any]] = {
    "starter": {"users": 5, "containers_per_month": 5, "storage_gb": 5.0, "warehouses": 2, "messages_per_month": 1500},
    "business": {"users": 20, "containers_per_month": 15, "storage_gb": 25.0, "warehouses": 5, "messages_per_month": 6000},
    "enterprise": {
        "users": 100,
        "containers_per_month": 40,
        "storage_gb": 100.0,
        "warehouses": 999999,
        "messages_per_month": 18000,
    },
}

# Same rule as shared.seats.staff_seat_condition: an active user holding any staff role.
_USAGE_SQL = """
    SELECT
        (SELECT COUNT(*) FROM tenant_user tu
          WHERE tu.tenant_id = CAST(:tenant_id AS uuid) AND tu.status = 'active'
            AND (tu.role <> 'customer' OR EXISTS (
                SELECT 1 FROM tenant_user_role r
                 WHERE r.tenant_user_id = tu.id AND r.tenant_id = tu.tenant_id AND r.role <> 'customer'))) AS users,
        (SELECT COUNT(*) FROM container c
          WHERE c.tenant_id = CAST(:tenant_id AS uuid) AND c.status <> 'cancelled'
            AND c.created_at >= date_trunc('month', NOW())) AS containers_per_month,
        (SELECT COALESCE(SUM(value), 0) / 1073741824.0 FROM usage_record u
          WHERE u.tenant_id = CAST(:tenant_id AS uuid) AND u.metric_type = 'storage_bytes') AS storage_gb
"""


def _scope(bind: Any, value: str) -> None:
    bind.execute(text("SELECT set_config(:name, :value, TRUE)"), {"name": _TENANT_SETTING, "value": value})


def _kept(usage: dict[str, Any], tier: str) -> dict[str, float]:
    """The dimensions where usage is above the new limit, each with the old (088 seed) limit to keep for the grace period.

    The old limit, not today's usage: a tenant at 7 of 10 seats keeps room for the 3 it was promised, rather than being
    frozen at 7.
    """
    kept: dict[str, float] = {}
    for dimension in ("users", "containers_per_month", "storage_gb"):
        new, old = float(_ALIGNED[tier][dimension]), float(_SEED[tier][dimension])
        if old > new and float(usage.get(dimension) or 0) > new:
            kept[dimension] = old
    return kept


def upgrade() -> None:
    bind = op.get_bind()
    previous = bind.execute(text("SELECT current_setting(:name, TRUE)"), {"name": _TENANT_SETTING}).scalar()
    _scope(bind, "PLATFORM")

    aligned_tiers: list[str] = []
    for tier, limits in _ALIGNED.items():
        row = bind.execute(
            text(
                """
                UPDATE plan_version SET limits = CAST(:limits AS jsonb)
                WHERE tier = :tier AND version = 1 AND limits = CAST(:seed AS jsonb)
                RETURNING id
                """
            ),
            {"tier": tier, "limits": json.dumps(limits), "seed": json.dumps(_SEED[tier])},
        ).first()
        if row is not None:
            aligned_tiers.append(tier)

    if aligned_tiers:
        tenants = (
            bind.execute(
                text(
                    """
                SELECT ts.tenant_id::text AS tenant_id, pv.tier
                FROM tenant_subscription ts
                JOIN plan_version pv ON pv.id = ts.plan_version_id
                WHERE pv.version = 1 AND pv.tier = ANY(:tiers)
                """
                ),
                {"tiers": aligned_tiers},
            )
            .mappings()
            .all()
        )
        for tenant in tenants:
            _scope(bind, tenant["tenant_id"])
            usage = dict(bind.execute(text(_USAGE_SQL), {"tenant_id": tenant["tenant_id"]}).mappings().one())
            _scope(bind, "PLATFORM")
            for dimension, value in _kept(usage, tenant["tier"]).items():
                bind.execute(
                    text(
                        f"""
                        INSERT INTO tenant_limit_override (tenant_id, dimension, value, reason, expires_at)
                        VALUES (CAST(:tenant_id AS uuid), :dimension, :value, :reason, NOW() + INTERVAL '{_GRACE}')
                        ON CONFLICT (tenant_id, dimension) WHERE status = 'active' DO NOTHING
                        """
                    ),
                    {"tenant_id": tenant["tenant_id"], "dimension": dimension, "value": value, "reason": _REASON},
                )

    _scope(bind, previous or "")


def downgrade() -> None:
    bind = op.get_bind()
    previous = bind.execute(text("SELECT current_setting(:name, TRUE)"), {"name": _TENANT_SETTING}).scalar()
    _scope(bind, "PLATFORM")
    for tier, limits in _ALIGNED.items():
        bind.execute(
            text(
                """
                UPDATE plan_version SET limits = CAST(:seed AS jsonb)
                WHERE tier = :tier AND version = 1 AND limits = CAST(:limits AS jsonb)
                RETURNING id
                """
            ),
            {"tier": tier, "limits": json.dumps(limits), "seed": json.dumps(_SEED[tier])},
        )
    bind.execute(
        text(
            """
            UPDATE tenant_limit_override
            SET status = 'removed', ended_at = NOW(), end_reason = 'Migration 097 downgraded'
            WHERE status = 'active' AND reason = :reason
            RETURNING id
            """
        ),
        {"reason": _REASON},
    )
    _scope(bind, previous or "")
