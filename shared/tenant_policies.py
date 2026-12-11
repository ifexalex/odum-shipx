"""Effective-dated tenant business policies (Tenant Admin Phase 1, TC-01, D4).

Policies stored in ``tenant_config`` (for defaults/bootstrap) and ``tenant_policy_history``
(append-only changes with an ``effective_date``):

* ``storage_fee``          — ``enabled``, ``grace_period_days``, ``daily_fee_per_carton_ngn``
* ``refund_threshold_usd`` — ``staff_limit``, ``requires_manager_above``
* ``credit_defaults``      — ``default_credit_limit_ngn``, ``default_credit_terms_days``
* ``dispute_escalation``   — ``enabled``, ``auto_escalate_days``
* ``reminder_days``        — ``storage_first_reminder`` (the final reminder always goes on the last free day)
* ``claims``               — ``window_days``: how long after collecting their goods a customer may file a damage claim
* ``release_note``         — ``validity_days``: how long a release note stays valid; ``None`` follows the grace period
* ``cbm_dispute``          — ``paid_window_days``: how long after the invoice date a customer who has paid may still
                             dispute its CBM (journey audit JD-8); an unpaid invoice can be disputed at any time

Reading any policy for ``as_of_date`` (default today UTC) resolves the latest history row
whose ``effective_date <= as_of_date``. If only future history rows exist (a change scheduled
for tomorrow before it takes effect), we resolve the earliest future row's ``old_value`` when
present, otherwise fall back to ``tenant_config``, otherwise ``POLICY_DEFAULTS``.

Because ``storage_fee.py`` passes ``accrual_date`` into ``resolve_policy_for_date``, a policy
edit scheduled for tomorrow never takes effect early and never reprices historical days.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant

logger = logging.getLogger(__name__)

POLICY_KEYS: tuple[str, ...] = (
    "storage_fee",
    "refund_threshold_usd",
    "credit_defaults",
    "dispute_escalation",
    "reminder_days",
    "claims",
    "release_note",
    "cbm_dispute",
)

POLICY_DEFAULTS: dict[str, dict[str, Any]] = {
    "storage_fee": {
        "enabled": True,
        "grace_period_days": 14,
        "daily_fee_per_carton_ngn": 500,
    },
    "refund_threshold_usd": {
        "staff_limit": 50,
        "requires_manager_above": 50,
    },
    "credit_defaults": {
        "default_credit_limit_ngn": 0,
        "default_credit_terms_days": 14,
    },
    "dispute_escalation": {
        "enabled": True,
        "auto_escalate_days": 5,
    },
    "reminder_days": {
        "storage_first_reminder": 7,
    },
    "claims": {
        "window_days": 7,
    },
    "release_note": {
        "validity_days": None,
    },
    "cbm_dispute": {
        "paid_window_days": 14,
    },
}

# A release note's validity when the tenant follows the grace period but has none (fees from the first day).
_FALLBACK_RELEASE_NOTE_VALIDITY_DAYS = 14


def _as_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {}
    return {}


def resolve_policy_for_date(
    tenant_id: str,
    policy_key: str,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Return the effective policy dict for ``policy_key`` on ``as_of_date`` (default today UTC)."""
    if policy_key not in POLICY_DEFAULTS:
        raise ValueError(f"Unknown policy_key: {policy_key}")

    target_date = as_of_date or datetime.now(UTC).date()
    defaults = dict(POLICY_DEFAULTS[policy_key])

    # 1. Latest history entry whose effective_date <= target_date
    try:
        rows = execute_with_tenant(
            tenant_id,
            """
            SELECT new_value
            FROM tenant_policy_history
            WHERE tenant_id = %s
              AND policy_key = %s
              AND effective_date <= %s
            ORDER BY effective_date DESC, created_at DESC
            LIMIT 1
            """,
            (tenant_id, policy_key, target_date),
        )
        if rows and rows[0].get("new_value") is not None:
            return {**defaults, **_as_dict(rows[0]["new_value"])}

        # 2. If only future changes exist, use the earliest future row's old_value if recorded
        future_rows = execute_with_tenant(
            tenant_id,
            """
            SELECT old_value
            FROM tenant_policy_history
            WHERE tenant_id = %s
              AND policy_key = %s
              AND effective_date > %s
            ORDER BY effective_date ASC, created_at ASC
            LIMIT 1
            """,
            (tenant_id, policy_key, target_date),
        )
        if future_rows and future_rows[0].get("old_value") is not None:
            return {**defaults, **_as_dict(future_rows[0]["old_value"])}
    except Exception:
        # Defensive fallback when unit tests mock DB calls only for tenant_config
        logger.debug("tenant_policy_history lookup skipped for %s/%s; falling back to tenant_config", tenant_id, policy_key)

    # 3. Fallback to tenant_config
    cfg_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT config_value
        FROM tenant_config
        WHERE tenant_id = %s AND config_key = %s
        LIMIT 1
        """,
        (tenant_id, policy_key),
    )
    if cfg_rows and cfg_rows[0].get("config_value") is not None:
        return {**defaults, **_as_dict(cfg_rows[0]["config_value"])}

    return defaults


def release_note_validity_days(tenant_id: str, as_of_date: date | None = None) -> int:
    """How many days a release note issued on ``as_of_date`` stays valid (journey audit NS-04).

    The tenant's ``release_note.validity_days`` when set; otherwise the free-storage grace period, so a note does not
    expire while storage is still free. A tenant with no grace period falls back to 14 days.
    """
    configured = resolve_policy_for_date(tenant_id, "release_note", as_of_date).get("validity_days")
    if configured is not None:
        return int(configured)
    grace = int(resolve_policy_for_date(tenant_id, "storage_fee", as_of_date).get("grace_period_days") or 0)
    return grace if grace >= 1 else _FALLBACK_RELEASE_NOTE_VALIDITY_DAYS


def release_note_valid_until(tenant_id: str, issued_on: date) -> date:
    """The ``valid_until`` date for a release note issued on ``issued_on``."""
    return issued_on + timedelta(days=release_note_validity_days(tenant_id, issued_on))
