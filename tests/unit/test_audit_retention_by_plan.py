"""Activity log window by plan (owner's decision 2026-12-06): the window per tier and the quota field."""

from datetime import date
from unittest.mock import patch

import pytest

from shared import tier_limits


@pytest.mark.parametrize(
    ("tier", "visible_from"),
    [("starter", date(2026, 11, 6)), ("business", date(2025, 12, 6)), ("enterprise", None), ("unknown", date(2026, 11, 6))],
)
def test_window_by_plan(tier: str, visible_from: date | None) -> None:
    assert tier_limits.audit_log_visible_from(tier, date(2026, 12, 6)) == visible_from


@pytest.mark.parametrize(("tier", "days"), [("starter", 30), ("business", 365), ("enterprise", None)])
def test_the_quota_says_how_far_back(tier: str, days: int | None) -> None:
    from services.metering import service

    with (
        patch.object(service.repo, "get_tenant_info", return_value={"subscription_tier": tier}),
        patch("shared.tier_limits.get_effective_limits", return_value=dict(tier_limits.TIER_LIMITS[tier])),
        patch.object(service.repo, "get_usage_records", return_value=[]),
        patch.object(service.repo, "count_active_tenant_users", return_value=1),
        patch.object(service.repo, "count_containers_this_month", return_value=0),
        patch.object(service.repo, "count_active_warehouses", return_value=0),
        patch.object(service.repo, "get_latest_storage_bytes", return_value=0),
    ):
        assert service.get_tenant_usage("11111111-2222-3333-4444-555555555555")["audit_log_days"] == days
