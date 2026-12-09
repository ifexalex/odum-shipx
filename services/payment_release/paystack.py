"""Paystack transaction initialization + verification (audit gap B12 —
customer pay-online).

The customer's browser is redirected to Paystack's hosted checkout
(`authorization_url`); the HMAC-verified webhook (`POST /v1/webhooks/payment`
→ webhook.py) is the primary source of truth for the actual payment, never
the browser redirect by itself.

**Ground-truth gap found live (2026-09-19):** that webhook can only ever
reach a publicly-addressable URL — Paystack's servers cannot call
`http://localhost:3000`, so in local dev the webhook *never* fires at all,
and even in production a webhook can be delayed, retried, or lost. The
customer saw Paystack's own "successful" page, but our own billing record
never updated: clicking "View invoice" showed the bill as still unpaid, and
"Pay" was still there, offering to charge them again. `verify_transaction()`
below is the fix — a direct, synchronous call to Paystack's own
`GET /transaction/verify/:reference`, made when the customer's browser lands
back on our `callback_url` (services/payment_release/service.py's
`confirm_online_payment`), so the payment is reconciled immediately rather
than only if/when a webhook happens to arrive. Both paths ultimately call
the same `service.process_webhook_payment()`, and `gateway_transaction_id`'s
`ON CONFLICT DO NOTHING` (repository.create_webhook_payment_record) makes
running both harmless — whichever gets there first wins, the other is a
no-op.

Secret handling (2026-07-19 — multi-tenant Paystack): each tenant connects
their own Paystack secret key (services/tenant_management, stored encrypted
in tenant_config under 'paystack_config') so customer payments land directly
in that tenant's own account — there is no platform-wide key. The secret is
always passed in by the caller (services/payment_release/service.py, which
resolves it via repository.get_tenant_paystack_secret), never read from an
env var here. Paystack signs webhooks with this same secret key — see
webhook.py.
"""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation
from typing import Any

from shared.exceptions import ExternalServiceError
from shared.ssl_context import verified_ssl_context as _ssl_context

logger = logging.getLogger(__name__)

_PAYSTACK_BASE_URL = "https://api.paystack.co"
_PAYSTACK_INITIALIZE_URL = "https://api.paystack.co/transaction/initialize"
_PAYSTACK_VERIFY_URL = "https://api.paystack.co/transaction/verify/"
_PAYSTACK_TEST_URL = "https://api.paystack.co/transaction?perPage=1"
_TIMEOUT_SECONDS = 15

#: Invoices are in naira and every checkout we open asks for naira, so that is the only currency a charge is applied in.
SETTLEMENT_CURRENCY = "NGN"
_KOBO_PER_NAIRA = Decimal("100")

ODUM_DVA_FEE_RATE = Decimal("0.02")
ODUM_DVA_FEE_MIN_NGN = Decimal("500.00")
ODUM_DVA_FEE_CAP_NGN = Decimal("2000.00")
ENTERPRISE_DEFAULT_FLAT_FEE_NGN = Decimal("1200.00")

# Paystack's local (Nigerian) card and checkout fee: 1.5% + ₦100, the ₦100 waived under ₦2,500, capped at ₦2,000
# (https://paystack.com/pricing, checked 2026-12-06). Card checkout passes it on to the payer, on top.
CARD_FEE_RATE = Decimal("0.015")
CARD_FEE_FLAT_NGN = Decimal("100.00")
CARD_FEE_FLAT_WAIVED_BELOW_NGN = Decimal("2500.00")
CARD_FEE_CAP_NGN = Decimal("2000.00")
_CENT = Decimal("0.01")


def calculate_verification_fee_ngn(
    invoice_subtotal_ngn: Decimal,
    *,
    mode: str = "odum_managed",
    flat_fee_override: Decimal | None = None,
) -> Decimal:
    """Calculate ODUM's importer-paid DVA verification fee.

    - ``odum_managed`` (Option S1): 2% of invoice subtotal, clamped to [₦500, ₦2,000].
    - ``byo_paystack`` (Option E1): fixed flat fee (default ₦1,200 or env/override).
    """
    if mode == "byo_paystack":
        if flat_fee_override is not None:
            return Decimal(str(flat_fee_override)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        raw_env = os.environ.get("ENTERPRISE_DVA_FLAT_FEE_NGN", "").strip()
        if raw_env:
            try:
                return Decimal(raw_env).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            except InvalidOperation:
                pass
        return ENTERPRISE_DEFAULT_FLAT_FEE_NGN

    subtotal = Decimal(str(invoice_subtotal_ngn))
    raw_fee = (subtotal * ODUM_DVA_FEE_RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if raw_fee < ODUM_DVA_FEE_MIN_NGN:
        return ODUM_DVA_FEE_MIN_NGN
    if raw_fee > ODUM_DVA_FEE_CAP_NGN:
        return ODUM_DVA_FEE_CAP_NGN
    return raw_fee


def split_unquoted_transfer(
    amount_ngn: Decimal,
    *,
    mode: str = "odum_managed",
    flat_fee_override: Decimal | None = None,
) -> tuple[Decimal, Decimal] | None:
    """Split a DVA transfer that matched no quote into ``(credit, fee)``, as if it had been quoted (owner decision JD-1).

    A quote charges ``subtotal + calculate_verification_fee_ngn(subtotal)``. For a transfer of ``amount`` with no quote
    the credit is the largest subtotal that transfer would have paid, and the fee is the rest, so ``credit + fee ==
    amount`` to the kobo. ``s + fee(s)`` only grows with ``s``, so a binary search over kobo finds it in any fee mode.

    Returns:
        ``(credit_ngn, fee_ngn)``, or None when the transfer is no larger than the fee on nothing (it pays no invoice).
    """
    amount = Decimal(str(amount_ngn)).quantize(_CENT, rounding=ROUND_DOWN)

    def covers(kobo: int) -> bool:
        subtotal = Decimal(kobo) / 100
        return subtotal + calculate_verification_fee_ngn(subtotal, mode=mode, flat_fee_override=flat_fee_override) <= amount

    low, high = 0, int(amount * 100)
    while low < high:
        mid = (low + high + 1) // 2
        if covers(mid):
            low = mid
        else:
            high = mid - 1
    if low <= 0:
        return None
    credit = (Decimal(low) / 100).quantize(_CENT)
    # Anything at or below the ₦1 dust threshold cannot pay an invoice and must be treated as below_fee rather than
    # billing the tenant a verification fee for an unapplied transfer.
    if credit <= Decimal("1.00"):
        return None
    return credit, (amount - credit).quantize(_CENT)


def card_fee_ngn(charge_ngn: Decimal) -> Decimal:
    """Paystack's local fee on a charge of ``charge_ngn``: 1.5% + ₦100 (₦100 waived under ₦2,500), at most ₦2,000."""
    charge = Decimal(str(charge_ngn))
    flat = CARD_FEE_FLAT_NGN if charge >= CARD_FEE_FLAT_WAIVED_BELOW_NGN else Decimal("0.00")
    return min(CARD_FEE_CAP_NGN, (charge * CARD_FEE_RATE + flat).quantize(_CENT, rounding=ROUND_HALF_UP))


def gross_up_for_card_fee(net_ngn: Decimal) -> Decimal:
    """The smallest charge that leaves at least ``net_ngn`` after Paystack's local fee (``card_fee_ngn``).

    Three regimes, tried cheapest first: below ₦2,500 the fee is 1.5% only; above it 1.5% + ₦100; once the fee
    reaches the cap the charge is simply ``net + ₦2,000``. Each candidate is rounded down to the kobo, then stepped up a
    kobo at a time until it suffices, because the fee is itself rounded to the kobo.
    """
    net = Decimal(str(net_ngn))
    if net <= 0:
        return Decimal("0.00")
    one = Decimal("1")
    candidates = (
        (net / (one - CARD_FEE_RATE)).quantize(_CENT, rounding=ROUND_DOWN),
        ((net + CARD_FEE_FLAT_NGN) / (one - CARD_FEE_RATE)).quantize(_CENT, rounding=ROUND_DOWN),
        (net + CARD_FEE_CAP_NGN).quantize(_CENT, rounding=ROUND_UP),
    )
    for candidate in sorted(candidates):
        charge = candidate - _CENT
        for _ in range(4):
            if charge - card_fee_ngn(charge) >= net:
                return charge
            charge += _CENT
    return (net + CARD_FEE_CAP_NGN).quantize(_CENT, rounding=ROUND_UP)


def get_platform_paystack_secret() -> str | None:
    """Return ODUM's platform-level Paystack secret key (Option S1), if configured."""
    return os.environ.get("PAYSTACK_PLATFORM_SECRET_KEY", "").strip() or None


def get_odum_settlement_bank() -> dict[str, str] | None:
    """Return ODUM's corporate bank details for Enterprise reverse subaccount splits (Option E1)."""
    bank_code = os.environ.get("ODUM_PAYSTACK_BANK_CODE", "").strip()
    account_number = os.environ.get("ODUM_PAYSTACK_ACCOUNT_NUMBER", "").strip()
    if not bank_code or not account_number:
        return None
    business_name = os.environ.get("ODUM_PAYSTACK_BUSINESS_NAME", "").strip() or "ODUM ShipX Technologies"
    return {
        "bank_code": bank_code,
        "account_number": account_number,
        "business_name": business_name,
    }


def charge_amount_ngn(data: dict[str, Any]) -> Decimal | None:
    """The naira value of a Paystack charge, or ``None`` if the charge must not be applied to an invoice.

    Paystack reports ``amount`` in the smallest unit of ``currency``. Reading it as kobo without looking at the
    currency turned a charge of 100.00 in any other currency into ₦100.00 paid. A charge in another currency, with no
    currency, or with an amount that is not a positive number is refused here and logged; both the webhook and the
    verify call read the amount through this function.

    Args:
        data: The ``data`` object of a ``charge.success`` webhook or of a verify response.

    Returns:
        The amount in naira, or ``None`` when the charge is not a positive naira amount.
    """
    # Values below come from a payload that may not have been authenticated yet: log them cut short and quoted.
    gateway_id = str(data.get("id", ""))[:40]
    currency = str(data.get("currency") or "").strip().upper()
    if currency != SETTLEMENT_CURRENCY:
        logger.warning("Ignoring Paystack charge %r: currency %r is not %s", gateway_id, currency[:8], SETTLEMENT_CURRENCY)
        return None
    try:
        amount_kobo = Decimal(str(data.get("amount")))
    except InvalidOperation:
        logger.warning("Ignoring Paystack charge %r: amount is not a number", gateway_id)
        return None
    if not amount_kobo.is_finite() or amount_kobo <= 0:
        logger.warning("Ignoring Paystack charge %r: amount is not positive", gateway_id)
        return None
    return amount_kobo / _KOBO_PER_NAIRA


def build_reference(billing_id: str) -> str:
    """Unique per attempt: `{billing_id}.{nonce}`.

    Paystack rejects duplicate references, so a bare billing UUID would make a
    retried payment (after an abandoned/failed attempt) impossible. webhook.py
    strips the `.{nonce}` suffix to recover the billing id. Separator is `.`
    because Paystack only accepts alphanumerics and `-.=` in references
    (verified against the live API), and `.` cannot appear inside a UUID.
    """
    return f"{billing_id}.{uuid.uuid4().hex[:10]}"


def initialize_transaction(
    *,
    secret_key: str,
    email: str,
    amount_ngn: Decimal,
    billing_id: str,
    callback_url: str | None,
    tenant_id: str,
    request_id: str = "",
    subaccount: str | None = None,
    transaction_charge_ngn: Decimal | None = None,
    split_code: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a Paystack checkout session; returns authorization_url + reference.

    `secret_key` is the key of the Paystack account the charge is made in: ODUM's platform key for an ODUM-managed
    tenant (Option S1), the tenant's own for a BYO-Paystack Enterprise tenant (Option E1). The caller resolves it
    (services/payment_release/card_checkout.py) and refuses before reaching here when there is none.

    Args:
        subaccount: Option S1 — the tenant's subaccount; it receives the charge less ``transaction_charge_ngn``, which
            stays in ODUM's main account. Paystack's fee is borne by the main account (``bearer=account``).
        transaction_charge_ngn: Option S1 — what ODUM's main account keeps (verification fee + card fee).
        split_code: Option E1 — the flat split that pays ODUM's subaccount its fee inside the tenant's own account.
        metadata: Extra metadata merged into the transaction's (the fee breakdown the payment is settled against).

    Raises:
        ExternalServiceError: Paystack rejected the request or is unreachable.
    """
    amount_kobo = int((amount_ngn * _KOBO_PER_NAIRA).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    reference = build_reference(billing_id)

    body: dict[str, Any] = {
        "email": email,
        "amount": amount_kobo,
        "currency": "NGN",
        "reference": reference,
        "metadata": {**(metadata or {}), "billing_id": billing_id, "tenant_id": tenant_id, "request_id": request_id},
    }
    if callback_url:
        body["callback_url"] = callback_url
    if subaccount:
        body["subaccount"] = subaccount
        body["bearer"] = "account"
        if transaction_charge_ngn is not None:
            body["transaction_charge"] = int(
                (Decimal(str(transaction_charge_ngn)) * _KOBO_PER_NAIRA).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
    elif split_code:
        body["split_code"] = split_code

    req = urllib.request.Request(
        _PAYSTACK_INITIALIZE_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {secret_key}",
            "Content-Type": "application/json",
            # Paystack sits behind Cloudflare, which rejects urllib's default
            # UA ("Python-urllib/…") with error 1010 — identify ourselves.
            "User-Agent": "ShipX-Logistics/1.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS, context=_ssl_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        logger.warning("Paystack initialize rejected (%s): %s", exc.code, detail)
        raise ExternalServiceError("Paystack", f"initialize failed with HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        logger.warning("Paystack unreachable: %s", exc)
        raise ExternalServiceError("Paystack", "gateway unreachable") from exc

    if not payload.get("status") or "data" not in payload:
        raise ExternalServiceError("Paystack", payload.get("message", "initialize returned no data"))

    data = payload["data"]
    return {
        "authorization_url": data["authorization_url"],
        "access_code": data.get("access_code", ""),
        "reference": reference,
        "amount_ngn": str(amount_ngn),
    }


def verify_transaction(secret_key: str, reference: str) -> dict[str, Any]:
    """Ask Paystack directly whether `reference` actually succeeded.

    Returns the raw `data` object from Paystack's response — same shape
    `webhook.py::extract_paystack_payment` reads out of a webhook payload
    (`status`, `amount` in kobo, `reference`, `id`) — so both paths can feed
    the same extraction/confirmation logic.

    Raises:
        ExternalServiceError: Paystack rejected the request or is unreachable.
    """
    req = urllib.request.Request(
        _PAYSTACK_VERIFY_URL + urllib.parse.quote(reference, safe=""),
        headers={
            "Authorization": f"Bearer {secret_key}",
            "User-Agent": "ShipX-Logistics/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS, context=_ssl_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        logger.warning("Paystack verify rejected (%s) for reference=%s: %s", exc.code, reference, detail)
        raise ExternalServiceError("Paystack", f"verify failed with HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        logger.warning("Paystack unreachable during verify: %s", exc)
        raise ExternalServiceError("Paystack", "gateway unreachable") from exc

    if not payload.get("status") or "data" not in payload:
        raise ExternalServiceError("Paystack", payload.get("message", "verify returned no data"))

    return payload["data"]  # type: ignore[no-any-return]


def test_connection(secret_key: str) -> None:
    """Verify a Paystack secret key actually works with a live, harmless call.

    Unlike a shape-only validation, this proves the key is accepted by
    Paystack — GET /transaction (list, capped to 1 row) is read-only and
    touches no real transaction. Used by the tenant-admin "Test connection"
    action after saving a new key.

    Raises:
        ExternalServiceError: Paystack rejected the key or is unreachable —
            the exception message is safe to surface to the tenant_admin.
    """
    req = urllib.request.Request(
        _PAYSTACK_TEST_URL,
        headers={
            "Authorization": f"Bearer {secret_key}",
            "User-Agent": "ShipX-Logistics/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS, context=_ssl_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise ExternalServiceError("Paystack", "Paystack rejected this key — check it's correct and active") from exc
        raise ExternalServiceError("Paystack", f"connection test failed with HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ExternalServiceError("Paystack", "gateway unreachable") from exc

    if not payload.get("status"):
        raise ExternalServiceError("Paystack", payload.get("message", "connection test failed"))


def _paystack_request(
    secret_key: str,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    operation: str = "request",
) -> Any:
    """Shared Paystack REST helper returning ``payload['data']``."""
    data_bytes = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Authorization": f"Bearer {secret_key}",
        "User-Agent": "ShipX-Logistics/1.0",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(
        f"{_PAYSTACK_BASE_URL}{path}",
        data=data_bytes,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS, context=_ssl_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        logger.warning("Paystack %s rejected (%s): %s", operation, exc.code, detail)
        raise ExternalServiceError("Paystack", f"{operation} failed with HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        logger.warning("Paystack unreachable during %s: %s", operation, exc)
        raise ExternalServiceError("Paystack", "gateway unreachable") from exc

    if not payload.get("status"):
        raise ExternalServiceError("Paystack", str(payload.get("message") or f"{operation} failed"))
    return payload.get("data")


def list_banks(secret_key: str) -> list[dict[str, str]]:
    """Fetch active Nigerian banks from Paystack (`GET /bank`)."""
    data = _paystack_request(
        secret_key,
        "GET",
        "/bank?country=nigeria&currency=NGN",
        operation="list_banks",
    )
    if not isinstance(data, list):
        return []
    return [{"name": str(b.get("name") or ""), "code": str(b.get("code") or "")} for b in data if b.get("name") and b.get("code")]


def resolve_bank_account(secret_key: str, *, account_number: str, bank_code: str) -> dict[str, str]:
    """Resolve a Nigerian NUBAN account name (`GET /bank/resolve`)."""
    qs = urllib.parse.urlencode({"account_number": account_number, "bank_code": bank_code})
    data = _paystack_request(secret_key, "GET", f"/bank/resolve?{qs}", operation="resolve_bank_account")
    if not isinstance(data, dict):
        raise ExternalServiceError("Paystack", "resolve_bank_account returned invalid data")
    return {
        "account_number": str(data.get("account_number") or account_number),
        "account_name": str(data.get("account_name") or ""),
    }


def create_subaccount(
    secret_key: str,
    *,
    business_name: str,
    settlement_bank: str,
    account_number: str,
    percentage_charge: float = 0.0,
) -> dict[str, Any]:
    """Create a Paystack subaccount (`POST /subaccount`)."""
    data = _paystack_request(
        secret_key,
        "POST",
        "/subaccount",
        body={
            "business_name": business_name,
            "settlement_bank": settlement_bank,
            "account_number": account_number,
            "percentage_charge": percentage_charge,
        },
        operation="create_subaccount",
    )
    if not isinstance(data, dict) or not data.get("subaccount_code"):
        raise ExternalServiceError("Paystack", "create_subaccount returned no subaccount_code")
    return data


def create_customer(
    secret_key: str,
    *,
    email: str,
    first_name: str,
    last_name: str,
    phone: str = "",
) -> dict[str, Any]:
    """Create or fetch a Paystack customer (`POST /customer`)."""
    body: dict[str, Any] = {
        "email": email,
        "first_name": first_name,
        "last_name": last_name,
    }
    if phone:
        body["phone"] = phone
    data = _paystack_request(secret_key, "POST", "/customer", body=body, operation="create_customer")
    if not isinstance(data, dict) or not data.get("customer_code"):
        raise ExternalServiceError("Paystack", "create_customer returned no customer_code")
    return data


def create_dedicated_account(
    secret_key: str,
    *,
    customer_code: str,
    preferred_bank: str = "wema-bank",
    subaccount: str | None = None,
    split_code: str | None = None,
) -> dict[str, Any]:
    """Provision a permanent Paystack DVA (`POST /dedicated_account`)."""
    body: dict[str, Any] = {
        "customer": customer_code,
        "preferred_bank": preferred_bank,
    }
    if split_code:
        body["split_code"] = split_code
    elif subaccount:
        body["subaccount"] = subaccount
    data = _paystack_request(secret_key, "POST", "/dedicated_account", body=body, operation="create_dedicated_account")
    if not isinstance(data, dict) or not data.get("account_number"):
        raise ExternalServiceError("Paystack", "create_dedicated_account returned no account_number")
    return data


def create_flat_split(
    secret_key: str,
    *,
    name: str,
    subaccount_code: str,
    share_kobo: int,
    bearer_type: str = "account",
) -> dict[str, Any]:
    """Create a flat transaction split (`POST /split`, `type='flat'`)."""
    data = _paystack_request(
        secret_key,
        "POST",
        "/split",
        body={
            "name": name[:100],
            "type": "flat",
            "currency": SETTLEMENT_CURRENCY,
            "subaccounts": [{"subaccount": subaccount_code, "share": share_kobo}],
            "bearer_type": bearer_type,
        },
        operation="create_flat_split",
    )
    if not isinstance(data, dict) or not data.get("split_code"):
        raise ExternalServiceError("Paystack", "create_flat_split returned no split_code")
    return data


def attach_dva_split(
    secret_key: str,
    *,
    account_number: str,
    split_code: str | None = None,
    subaccount: str | None = None,
) -> dict[str, Any]:
    """Attach or update a split on an existing Paystack DVA (`POST /dedicated_account/split`)."""
    body: dict[str, Any] = {"account_number": account_number}
    if split_code:
        body["split_code"] = split_code
    if subaccount:
        body["subaccount"] = subaccount
    data = _paystack_request(secret_key, "POST", "/dedicated_account/split", body=body, operation="attach_dva_split")
    return data if isinstance(data, dict) else {}
