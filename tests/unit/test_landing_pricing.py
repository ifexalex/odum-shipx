"""The landing page's pricing matches the published plans (shared.tier_limits and the add-on and overage prices).

The landing page is public and has no API to read prices from, so its numbers are typed in; this test fails when the
plan catalogue, the tier limits, the activity-log windows, the add-on or overage prices change and the page does not.
"""

from pathlib import Path

import pytest

from services.tenant_management import addons, usage_billing
from shared import tier_limits

PAGE = (Path(__file__).resolve().parents[2] / "frontend/src/pages/marketing/LandingPage.tsx").read_text()


def _card(tier: str) -> str:
    """The text of one tier's pricing card, from its name to the next card."""
    name = tier_limits.DEFAULT_PLAN_CATALOG[tier]["name"]
    start = PAGE.index(f"tier: '{name}'")
    end = PAGE.find("tier: '", start + 1)
    return PAGE[start : end if end != -1 else len(PAGE)]


def _naira(amount: float) -> str:
    return f"₦{amount:,.0f}"


@pytest.mark.parametrize("tier", ["starter", "business", "enterprise"])
def test_price_and_a_year_ahead(tier: str) -> None:
    monthly = tier_limits.DEFAULT_PLAN_CATALOG[tier]["monthly_price_ngn"]
    card = _card(tier)
    assert f"amount: '{_naira(monthly)}'" in card
    assert f"{_naira(monthly * 10)} a year (two months free)" in card


@pytest.mark.parametrize("tier", ["starter", "business", "enterprise"])
def test_limits(tier: str) -> None:
    limits = tier_limits.TIER_LIMITS[tier]
    card = _card(tier)
    assert f"Up to {limits['users']} staff users" in card
    assert f"{limits['containers_per_month']} containers / month" in card
    assert f"{limits['storage_gb']:g} GB document storage" in card
    assert f"{limits['messages_per_month']:,} WhatsApp + SMS messages / month" in card
    warehouses = "Unlimited warehouses" if limits["warehouses"] >= 999999 else f"{limits['warehouses']} warehouses"
    assert warehouses in card


@pytest.mark.parametrize(
    ("tier", "phrase"),
    [("starter", "30 days of activity log"), ("business", "A year of activity log"), ("enterprise", "full activity log")],
)
def test_activity_log_window(tier: str, phrase: str) -> None:
    days = {"30 days of activity log": 30, "A year of activity log": 365, "full activity log": None}[phrase]
    assert tier_limits.AUDIT_LOG_VISIBLE_DAYS[tier] == days
    assert phrase in _card(tier)


def test_the_middle_plan_is_business_not_professional() -> None:
    assert "Professional" not in PAGE


def test_enterprise_only_features_are_not_promised_lower_down() -> None:
    for tier in ("starter", "business"):
        card = _card(tier)
        for claim in ("Paystack", "webhook", "White-label", "MFA", "API access", "SSO"):
            assert claim not in card, (tier, claim)
    assert "byo_paystack" in tier_limits.ENTERPRISE_FEATURES and "white_label" in tier_limits.ENTERPRISE_FEATURES


def test_add_on_and_overage_prices() -> None:
    containers = addons.PRICES_MINOR["extra_containers"]
    seats = addons.PRICES_MINOR["extra_seats"]
    assert f"{_naira(containers['starter'] / 100)} each on Starter, {_naira(containers['business'] / 100)} on Business" in PAGE
    assert f"staff seats at {_naira(seats['business'] / 100)} each a month" in PAGE
    rates = usage_billing.DEFAULT_OVERAGE_RATE_MINOR
    assert f"{_naira(rates['starter'] / 100)} each on Starter" in PAGE
    assert f"{_naira(rates['business'] / 100)} on Business" in PAGE
