# ADR-013: ShipX issues its own subscription invoices, in naira, paid through Paystack

**Status:** Accepted (2026-12-06, owner's decision on the cost and monetization analysis).
**Supersedes:** platform audit decision D1 ("invoices are raised outside ShipX and recorded").
**Related:** `migrations/versions/099_automatic_subscription_invoices.py`, `services/tenant_management/invoicing.py`,
`services/scheduled/subscription_billing.py`, `07_api_tenant_management.md` ("Automatic subscription invoices"),
ADR-012 (plan versions are the price source), D10 (USD is the list currency).

## Context

Under D1 a platform admin raised each subscription invoice outside ShipX and recorded it, then marked it paid by hand.
That works for a handful of tenants. It does not scale, and it cannot carry the usage-based charges the monetization
plan adds: message overage, credit packs and paid add-ons. Every plan version already holds its naira price beside the
USD list price (ADR-012), and ODUM has a platform Paystack account (Option S1).

## Decision

ShipX issues every active subscription's invoice itself, each billing period. The period is anchored on the day the
subscription started paying, and its length comes from the version's cycle: a month, three months or a year. The
invoice is in **naira**, at the version's naira price, due in 7 days, with line items. The plan is the first item;
later phases add overage and add-ons.

The tenant admin pays an open naira invoice on the Plan page through Paystack checkout in ODUM's own account. ODUM is
the merchant, so it bears Paystack's fee. The HMAC-verified webhook or the browser's return marks the invoice paid and
stops any dunning.

USD stays the list and revenue currency (D10 holds): MRR and ARR still come from the USD list price. A manually
recorded invoice is still possible, for anything paid outside Paystack. When one covers the period, no automatic
invoice is issued.

## Consequences

* Each tenant gets one invoice per period, issued idempotently. An automatic invoice an admin voids is not issued
  again, and nothing is back-billed.
* A plan version with no naira price is not invoiced and is logged. Setting the naira price is a price change, which
  needs a second admin.
* Usage charges become line items on the same invoice, rather than separate payments. Since migration 100 (2026-12-06), message overage is billed this way: the quota never stops a message. Credit packs are `purchase` invoices, and a subscription not billed monthly gets a `usage` invoice for its overage.
* Paystack's fee on subscription payments is ODUM's cost.
* The platform admin audit plan's D1 is superseded. That plan lives in a Claude Doc, so update its "Your call" column
  there.
