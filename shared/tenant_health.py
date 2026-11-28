"""Tenant health: a 0–100 score built from factors the console can show (platform audit Phase 2a, C-08).

Every tenant starts at 100; each factor below takes points off and says why. The console lists the factors beside the
score, so an admin sees what lowered it rather than a bare number. Bands: 80 and over is ``healthy``, 50–79 ``watch``,
under 50 ``at_risk``.

| Factor | When | Points |
|---|---|---|
| ``inactivity`` | no audit activity for 8–30 days / over 30 days or never | −20 / −40 |
| ``usage_drop`` | API calls in 14 days down 25–50% / over 50% on the 14 before (tenants over 28 days old) | −10 / −20 |
| ``delivery_failures`` | over 5% / over 20% of messages failed in the last 14 days (at least 10 sent) | −10 / −20 |
| ``limit_pressure`` | a plan limit (staff seats, containers this month, storage) at 90% or over / reached | −10 / −20 |

An overdue invoice is part of the target design (C-08) and joins with billing in Phase 4.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

HEALTHY_FROM = 80
WATCH_FROM = 50
_GB = 1024**3


@dataclass(frozen=True)
class HealthInputs:
    """What the score is computed from; all counts come from ``tenant_metrics_daily`` and the effective limits."""

    now: datetime
    tenant_created_at: datetime
    last_activity_at: datetime | None
    api_calls_recent: int
    api_calls_prior: int
    messages_sent: int
    messages_failed: int
    staff_seats: int
    containers_this_month: int
    storage_bytes: int
    limits: dict[str, Any] = field(default_factory=dict)


def band_for(score: int) -> str:
    """The band a score falls in."""
    if score >= HEALTHY_FROM:
        return "healthy"
    if score >= WATCH_FROM:
        return "watch"
    return "at_risk"


def _factor(key: str, label: str, impact: int, detail: str) -> dict[str, Any]:
    return {"key": key, "label": label, "impact": impact, "detail": detail}


def score_tenant(inputs: HealthInputs) -> tuple[int, str, list[dict[str, Any]]]:
    """Return ``(score, band, factors)``; factors are the ones that cost points, largest first."""
    factors: list[dict[str, Any]] = []

    if inputs.last_activity_at is None:
        factors.append(_factor("inactivity", "No activity yet", -40, "No staff action has been recorded."))
    else:
        idle_days = (inputs.now - inputs.last_activity_at).days
        if idle_days > 30:
            factors.append(_factor("inactivity", "Inactive", -40, f"No activity for {idle_days} days."))
        elif idle_days > 7:
            factors.append(_factor("inactivity", "Quiet", -20, f"No activity for {idle_days} days."))

    if (inputs.now - inputs.tenant_created_at).days > 28 and inputs.api_calls_prior > 0:
        drop = 1 - inputs.api_calls_recent / inputs.api_calls_prior
        detail = f"API calls down {round(drop * 100)}% on the previous 14 days."
        if drop > 0.5:
            factors.append(_factor("usage_drop", "Usage fell sharply", -20, detail))
        elif drop > 0.25:
            factors.append(_factor("usage_drop", "Usage fell", -10, detail))

    total_messages = inputs.messages_sent + inputs.messages_failed
    if total_messages >= 10:
        failure_rate = inputs.messages_failed / total_messages
        detail = f"{round(failure_rate * 100)}% of messages failed in 14 days."
        if failure_rate > 0.2:
            factors.append(_factor("delivery_failures", "Messages failing", -20, detail))
        elif failure_rate > 0.05:
            factors.append(_factor("delivery_failures", "Some messages failing", -10, detail))

    pressure = _limit_pressure(inputs)
    if pressure is not None:
        name, ratio = pressure
        if ratio >= 1:
            factors.append(_factor("limit_pressure", "At a plan limit", -20, f"{name} at {round(ratio * 100)}% of the plan."))
        elif ratio >= 0.9:
            factors.append(_factor("limit_pressure", "Near a plan limit", -10, f"{name} at {round(ratio * 100)}% of the plan."))

    score = max(0, 100 + sum(f["impact"] for f in factors))
    factors.sort(key=lambda f: f["impact"])
    return score, band_for(score), factors


def limit_usage(inputs: HealthInputs) -> dict[str, float]:
    """Each limited dimension's use as a fraction of its limit (dimensions with no positive limit are left out)."""
    used = {
        "Staff seats": float(inputs.staff_seats),
        "Containers this month": float(inputs.containers_this_month),
        "Storage": inputs.storage_bytes / _GB,
    }
    limit_keys = {"Staff seats": "users", "Containers this month": "containers_per_month", "Storage": "storage_gb"}
    ratios: dict[str, float] = {}
    for name, value in used.items():
        limit = inputs.limits.get(limit_keys[name])
        if isinstance(limit, int | float) and not isinstance(limit, bool) and limit > 0:
            ratios[name] = value / float(limit)
    return ratios


def _limit_pressure(inputs: HealthInputs) -> tuple[str, float] | None:
    ratios = limit_usage(inputs)
    if not ratios:
        return None
    name = max(ratios, key=lambda k: ratios[k])
    return name, ratios[name]
