"""Migration 097: version 1 plan limits aligned to the published tiers, with a 90-day grace for tenants above them."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from shared.tier_limits import TIER_LIMITS

_PATH = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "097_plan_version_limits_aligned.py"


@pytest.fixture(scope="module")
def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_097", _PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestAlignedLimits:
    def test_the_aligned_limits_are_the_published_tiers(self, migration: ModuleType) -> None:
        assert migration._ALIGNED == TIER_LIMITS

    def test_the_seed_is_088s(self, migration: ModuleType) -> None:
        assert migration._SEED["starter"] == {"users": 10, "containers_per_month": 5, "storage_gb": 5.0}
        assert migration._SEED["enterprise"]["users"] == 999999


class TestGrace:
    def test_a_tenant_within_the_new_limits_gets_no_override(self, migration: ModuleType) -> None:
        assert migration._kept({"users": 5, "containers_per_month": 5, "storage_gb": 4.9}, "starter") == {}

    def test_a_tenant_above_a_new_limit_keeps_the_old_limit_not_its_usage(self, migration: ModuleType) -> None:
        assert migration._kept({"users": 7, "containers_per_month": 0, "storage_gb": 0}, "starter") == {"users": 10.0}

    def test_no_override_where_the_limit_did_not_go_down(self, migration: ModuleType) -> None:
        # Starter's container limit was 5 and stays 5: a tenant at 6 is over either way.
        assert migration._kept({"users": 0, "containers_per_month": 6, "storage_gb": 0}, "starter") == {}

    def test_enterprise_above_the_new_caps_keeps_unlimited(self, migration: ModuleType) -> None:
        kept = migration._kept({"users": 140, "containers_per_month": 55, "storage_gb": 180.5}, "enterprise")
        assert kept == {"users": 999999.0, "containers_per_month": 999999.0, "storage_gb": 999999.0}

    def test_missing_usage_counts_as_zero(self, migration: ModuleType) -> None:
        assert migration._kept({}, "business") == {}
