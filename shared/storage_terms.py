"""What a customer's free storage is, when it ends, and how much storage they still owe (journey audit CU-14, JD-4).

The storage-fee job (``services/scheduled/storage_fee.py``) charges a carton for each day after the free period: a fee
accrues when the days since storage started exceed ``grace_period_days``, so the last free day is the start date plus
the grace period. Storage starts when the first release note of a split/reissue chain is issued, so a reissue never
restarts the free period.

These helpers state the same rule for the release note, the pickup message and the pickup check, so what the customer
is told and what they are charged cannot drift apart.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from shared.tenant_policies import resolve_policy_for_date
from shared.tier_limits import get_tenant_tier, has_tier_feature

logger = logging.getLogger(__name__)

_FEATURE = "automated_storage_fees"


@dataclass(frozen=True)
class StorageTerms:
    """A tenant's storage charge applied to one release note chain.

    Attributes:
        started_on: The day the chain's first release note was issued.
        grace_period_days: Free days after ``started_on``.
        daily_fee_per_carton_ngn: Charge per uncollected carton per day once the free period ends.
    """

    started_on: date
    grace_period_days: int
    daily_fee_per_carton_ngn: Decimal

    @property
    def free_until(self) -> date:
        """The last day with no storage charge."""
        return self.started_on + timedelta(days=self.grace_period_days)

    def as_response(self) -> dict[str, Any]:
        """The fields a release note response carries."""
        return {
            "storage_fees_enabled": True,
            "free_storage_until": self.free_until.isoformat(),
            "storage_daily_fee_per_carton_ngn": f"{self.daily_fee_per_carton_ngn:.2f}",
        }

    def message_vars(self) -> dict[str, str]:
        """The template values a customer message uses to state the terms."""
        return {
            "free_storage_until": self.free_until.isoformat(),
            "storage_daily_fee_ngn": f"{self.daily_fee_per_carton_ngn:,.2f}",
        }


NO_STORAGE_RESPONSE: dict[str, Any] = {
    "storage_fees_enabled": False,
    "free_storage_until": None,
    "storage_daily_fee_per_carton_ngn": None,
}


def storage_terms(tenant_id: str, started_on: date, as_of_date: date | None = None) -> StorageTerms | None:
    """The tenant's storage terms for a chain that started on ``started_on``, or None when it charges no storage.

    None when the tenant's ``storage_fee`` policy is off, or its plan does not include automated storage fees: the
    storage-fee job skips both, so no charge will ever accrue.

    Args:
        tenant_id: The tenant.
        started_on: The day the release note chain's first note was issued.
        as_of_date: The policy date; today (UTC) by default.

    Returns:
        The terms, or None.
    """
    policy = resolve_policy_for_date(tenant_id, "storage_fee", as_of_date=as_of_date)
    if not policy.get("enabled"):
        return None
    if not has_tier_feature(get_tenant_tier(tenant_id), _FEATURE):
        return None
    try:
        grace = max(0, int(policy.get("grace_period_days", 0)))
        rate = Decimal(str(policy.get("daily_fee_per_carton_ngn", 0)))
    except (TypeError, ValueError, ArithmeticError):
        logger.warning("Unreadable storage_fee policy for tenant %s", tenant_id)
        return None
    if rate <= 0:
        return None
    return StorageTerms(started_on=started_on, grace_period_days=grace, daily_fee_per_carton_ngn=rate)


def unpaid_storage_ngn(storage_fees_ngn: Any, balance_ngn: Any) -> Decimal:
    """How much of an invoice's storage charge is still unpaid.

    Storage fees are added to the invoice total, so a payment does not say which part of the invoice it paid. Payments
    count against the goods charges first: the unpaid storage is the part of the balance the storage fees account for,
    never more than the fees themselves and never below zero.
    """
    fees = Decimal(str(storage_fees_ngn or 0))
    balance = Decimal(str(balance_ngn or 0))
    return max(Decimal("0"), min(fees, balance))
