"""Card checkout under the same fee rules as a DVA transfer (cost and monetization analysis gap 9, migration 098).

Before this, card checkout charged the tenant's own Paystack key for the bare invoice. An ODUM-managed tenant (Option
S1, Starter and Business) had no key, so could not take cards at all, and a BYO-Paystack tenant (Option E1) took cards
with no ODUM fee and no split, while the card payment still auto-issued the release note: card was a way round the fee
the DVA transfer charges. Now every checkout goes the way the tenant's DVA transfers go, and the payer pays on top:

* ``invoice``: the outstanding balance, which is what the tenant receives and what is credited to the invoice;
* ``verification_fee``: ODUM's fee, the same as on a DVA transfer (S1: 2%, ₦500 to ₦2,000; E1: the flat split fee);
* ``card_fee``: Paystack's local fee, grossed up (``paystack.gross_up_for_card_fee``) so the two above arrive whole.

Routing:

* **S1** — the charge is made in ODUM's account with the tenant's subaccount: ``transaction_charge`` (verification fee +
  card fee) stays with ODUM, which also bears Paystack's fee, and the subaccount receives exactly the invoice. Any gap
  between the card fee estimate and Paystack's actual fee is ODUM's, never the tenant's.
* **E1** — the charge is made in the tenant's own account with ODUM's flat split. On settlement the split is checked
  (``webhook.verify_enterprise_split_settlement``), as for a DVA transfer: a payment without ODUM's share is recorded,
  but its release is paused and the tenant admin and platform are alerted. A BYO key is only used for a *new* checkout
  when the tenant's plan includes ``byo_paystack``; a key saved before the gating no longer opens checkouts.

The quote travels in the transaction's metadata (set server-side; the webhook is HMAC-verified and the callback is
verified with Paystack directly), and settlement re-checks the charged amount against it.
"""

import json
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from shared.tier_limits import get_tenant_tier, has_tier_feature

from . import paystack
from . import repository as repo
from .split_guard import report_split_tampering

logger = logging.getLogger(__name__)

QUOTE_METADATA_KEY = "shipx_card_quote"
ODUM_MANAGED = "odum_managed"
BYO_PAYSTACK = "byo_paystack"
_TOLERANCE_NGN = Decimal("1.00")
_ZERO = Decimal("0.00")


@dataclass(frozen=True)
class CheckoutRoute:
    """Which Paystack account a checkout is made in, and how ODUM's fee reaches ODUM."""

    mode: str
    secret_key: str
    subaccount_code: str | None = None
    split_code: str | None = None
    odum_subaccount_code: str | None = None
    flat_fee_ngn: Decimal | None = None


@dataclass(frozen=True)
class CardQuote:
    """What the payer is charged: the invoice, ODUM's verification fee and Paystack's card fee, on top."""

    mode: str
    invoice_ngn: Decimal
    verification_fee_ngn: Decimal
    card_fee_ngn: Decimal

    @property
    def total_ngn(self) -> Decimal:
        """The amount charged to the card."""
        return self.invoice_ngn + self.verification_fee_ngn + self.card_fee_ngn

    @property
    def odum_keeps_ngn(self) -> Decimal:
        """What ODUM's main account keeps on an S1 charge (``transaction_charge``); it pays Paystack's fee from it."""
        return self.verification_fee_ngn + self.card_fee_ngn

    def metadata(self) -> dict[str, Any]:
        """The quote as transaction metadata, amounts as strings."""
        return {
            QUOTE_METADATA_KEY: {
                "mode": self.mode,
                "invoice_ngn": str(self.invoice_ngn),
                "verification_fee_ngn": str(self.verification_fee_ngn),
                "card_fee_ngn": str(self.card_fee_ngn),
                "total_ngn": str(self.total_ngn),
            }
        }

    def as_response(self) -> dict[str, str]:
        """The breakdown the customer is shown before paying."""
        return {
            "invoice_ngn": str(self.invoice_ngn),
            "verification_fee_ngn": str(self.verification_fee_ngn),
            "card_fee_ngn": str(self.card_fee_ngn),
            "total_ngn": str(self.total_ngn),
        }


@dataclass(frozen=True)
class Settlement:
    """How a successful card charge is applied: the amount credited to the invoice, and whether release waits."""

    credit_ngn: Decimal
    suppress_auto_release: bool = False


def _money(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def byo_key_allowed(tenant_id: str) -> bool:
    """Whether the tenant's plan lets new DVAs and checkouts use its own Paystack key (Enterprise's ``byo_paystack``)."""
    return has_tier_feature(get_tenant_tier(tenant_id), BYO_PAYSTACK)


def accepting_payments(tenant_id: str) -> bool:
    """Whether the tenant's customers can pay now, by DVA or card: ODUM's DVA, or its own key on a plan that allows it.

    Customers have no other way to pay since normal bank transfer was retired (owner's decision 2026-12-06), so this is
    what the tenant config, the invoice PDF and the Payments health check report.
    """
    return resolve_route(tenant_id, new_checkout=True) is not None


def resolve_route(tenant_id: str, *, new_checkout: bool) -> CheckoutRoute | None:
    """The tenant's checkout route, or ``None`` when it cannot take card payments.

    Args:
        tenant_id: The tenant.
        new_checkout: True when opening a checkout: a BYO key then also needs the ``byo_paystack`` plan feature. False
            when verifying a payment already made, which must be verifiable whatever the plan is now.
    """
    cfg = repo.get_tenant_paystack_config(tenant_id)
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return None
    # Configs written before migration 089 have no mode: a stored secret key means the tenant's own account.
    mode = str(cfg.get("mode") or (BYO_PAYSTACK if cfg.get("secret_key_encrypted") else ""))
    if mode == ODUM_MANAGED:
        secret = paystack.get_platform_paystack_secret()
        subaccount = str(cfg.get("subaccount_code") or "").strip()
        if not secret or not subaccount:
            return None
        return CheckoutRoute(ODUM_MANAGED, secret, subaccount_code=subaccount)
    if mode == BYO_PAYSTACK:
        if new_checkout and not byo_key_allowed(tenant_id):
            logger.warning("Card checkout refused for tenant=%s: BYO Paystack key without the byo_paystack feature", tenant_id)
            return None
        secret = repo.get_tenant_paystack_secret(tenant_id)
        if not secret:
            return None
        split_code = str(cfg.get("odum_split_code") or "").strip() or None
        return CheckoutRoute(
            BYO_PAYSTACK,
            secret,
            split_code=split_code,
            odum_subaccount_code=str(cfg.get("odum_subaccount_code") or "").strip() or None,
            flat_fee_ngn=_money(cfg.get("odum_flat_fee_ngn")),
        )
    return None


def quote(route: CheckoutRoute, invoice_ngn: Decimal) -> CardQuote:
    """The charge for paying ``invoice_ngn`` by card on ``route``."""
    invoice = Decimal(str(invoice_ngn)).quantize(Decimal("0.01"))
    if route.mode == ODUM_MANAGED:
        fee = paystack.calculate_verification_fee_ngn(invoice, mode=ODUM_MANAGED)
    elif route.split_code:
        fee = (
            route.flat_fee_ngn
            if route.flat_fee_ngn is not None
            else paystack.calculate_verification_fee_ngn(invoice, mode=BYO_PAYSTACK)
        )
    else:
        # No ODUM split in the tenant's account (ODUM's settlement bank was not configured when they connected):
        # nothing reaches ODUM, so no fee is charged for it; the card fee still is.
        fee = _ZERO
    total = paystack.gross_up_for_card_fee(invoice + fee)
    return CardQuote(route.mode, invoice, fee, total - invoice - fee)


def _quote_from_metadata(data: dict[str, Any]) -> CardQuote | None:
    raw = data.get("metadata")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    stored = raw.get(QUOTE_METADATA_KEY) if isinstance(raw, dict) else None
    if not isinstance(stored, dict):
        return None
    invoice = _money(stored.get("invoice_ngn"))
    fee = _money(stored.get("verification_fee_ngn"))
    card_fee = _money(stored.get("card_fee_ngn"))
    if invoice is None or fee is None or card_fee is None:
        return None
    return CardQuote(str(stored.get("mode") or ""), invoice, fee, card_fee)


def settle(
    route: CheckoutRoute,
    *,
    tenant_id: str,
    billing_id: str,
    data: dict[str, Any],
    amount_ngn: Decimal,
    gateway_transaction_id: str,
) -> Settlement:
    """How much of a successful, verified card charge to credit, after recording ODUM's fee.

    A charge with no quote in its metadata (opened before this change) is credited in full, as before. A charge that
    does not match its quote is credited in full and logged: the fees are not taken out of the payer's money on a guess.
    Otherwise the invoice amount is credited and the fee is recorded in ``platform_fee_ledger`` (channel ``card``).
    On a BYO-Paystack route with ODUM's split, a charge whose split did not settle ODUM's fee is recorded as
    ``split_tampered`` and its release waits; the alert goes out once, with the ledger row.
    """
    amount = Decimal(str(amount_ngn))
    card_quote = _quote_from_metadata(data)
    if card_quote is None:
        return Settlement(credit_ngn=amount)
    if abs(amount - card_quote.total_ngn) > _TOLERANCE_NGN:
        logger.warning(
            "Card charge %s for tenant=%s does not match its quote (charged %s, quoted %s): crediting it in full",
            gateway_transaction_id,
            tenant_id,
            amount,
            card_quote.total_ngn,
        )
        return Settlement(credit_ngn=amount)

    status = "collected"
    collected = card_quote.verification_fee_ngn
    notes: str | None = None
    suppress = False
    if route.mode == BYO_PAYSTACK and route.split_code and card_quote.verification_fee_ngn > 0:
        from .webhook import verify_enterprise_split_settlement

        is_valid, collected = verify_enterprise_split_settlement(
            data.get("split"),
            expected_subaccount_code=route.odum_subaccount_code or "",
            expected_fee_ngn=card_quote.verification_fee_ngn,
        )
        if not is_valid:
            status, notes, suppress = "split_tampered", "Enterprise BYO-Paystack split mismatch (card)", True

    recorded = repo.record_platform_fee_ledger(
        {
            "tenant_id": tenant_id,
            "billing_id": billing_id,
            "gateway_transaction_id": gateway_transaction_id,
            "provider_mode": route.mode,
            "channel": "card",
            "invoice_amount_ngn": card_quote.invoice_ngn,
            "expected_fee_ngn": card_quote.verification_fee_ngn,
            "collected_fee_ngn": collected,
            "card_fee_ngn": card_quote.card_fee_ngn,
            "paystack_subaccount_code": route.odum_subaccount_code or route.subaccount_code,
            "status": status,
            "notes": notes,
        }
    )
    if suppress and recorded:
        report_split_tampering(
            tenant_id=tenant_id,
            gateway_transaction_id=gateway_transaction_id,
            billing_ids=[billing_id],
            expected_fee_ngn=card_quote.verification_fee_ngn,
            collected_fee_ngn=collected,
            expected_subaccount_code=route.odum_subaccount_code or "",
            channel="card",
        )
    return Settlement(credit_ngn=card_quote.invoice_ngn, suppress_auto_release=suppress)
