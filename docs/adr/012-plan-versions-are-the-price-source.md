# ADR-012: Plan versions are the one source of plan prices

**Status:** Accepted (2026-12-03, owner's decision on the dual price source left by platform admin audit Phase 4a and
#221).
**Supersedes:** the `plan_pricing` platform setting as a price source (#221).
**Related:** `migrations/versions/096_plan_version_naira_price.py`, `services/tenant_management/plan_catalog.py`,
`shared/tier_limits.py`, `07_api_tenant_management.md` ("Plan prices from one source"), ADR-010 (two-person rule).

## Context

Phase 4a (migration 088) made plans versioned. Each `plan_version` holds a USD list price (decision D10), and
subscriptions, invoices and revenue read it. A price change needs a second admin (D4). #221, merged after it, brought
back the `plan_pricing` setting. That setting held the naira and dollar prices the tenant Plan page showed, and Settings
→ Plans edited it directly.

The result was two prices that disagreed. Version 1 was seeded at 99 / 299 / 799 USD, while the setting's defaults were
52 / 138 / 345 USD and ₦75,000 / ₦200,000 / ₦500,000. Tenants saw the version's dollars beside the setting's naira.
Changing a price in Settings also needed no second admin.

## Decision

The plan versions are the only source of plan prices. Each version carries its naira price (`price_ngn_minor`, in kobo,
for the same cycle) beside the USD list price. USD stays the list and revenue currency (D10). The naira figure is set
per version, not converted at an FX rate, so tenants see round prices that are approved the same way as the dollar
price.

* A change to either price, the currency or the cycle is the `plan_price_change` two-person action. Existing tenants
  keep their version until they are moved.
* Settings → Plans edits limits, name and description only, and each save makes a new version at once. It shows the
  price read-only and links to Plans.
* `get_all_plan_pricing`, the tenant Plan page and Settings → Plans read the active versions. `plan_pricing` is no
  longer read; `DEFAULT_PLAN_CATALOG` is only the fallback when the versions cannot be read.
* Migration 096 backfills the naira price. Where a tier's version 1 still holds 088's placeholder seed, the migration
  aligns its price and description to the catalogue tenants were shown.

## Consequences

* One place to change a price, one approval rule, and revenue and the tenant page agree.
* Revenue figures for tenants on an unedited version 1 fall from 99 / 299 / 799 USD to 52 / 138 / 345 USD a month,
  matching what tenants were told.
* Naira prices do not follow the exchange rate. Keeping them in step is a deliberate price change.
* ~~Still open: version 1's limits differ from #221's `TIER_LIMITS`.~~ Closed by migration 097 (2026-12-06): version 1
  holds the published limits, and a tenant above a lowered limit keeps the old one for 90 days through an override.
