"""Outbound webhook dispatcher for tenant ERP/WMS integrations (Phase 3, TC-15 & TC-16).

Fires a signed HTTP POST to the tenant's configured webhook URL for key
domain events, records every delivery attempt in ``webhook_delivery``,
schedules exponential backoff retries on failure, notifies tenant admins
after repeated failures, and auto-pauses the webhook after a long failure
streak.

Payloads carry IDs and statuses only — never customer personal data.

Configuration is stored in ``tenant_config`` under key ``webhook_config``:
  {
    "url": "https://erp.acme.com/hooks/shipx",
    "secret": "hmac-secret-key",
    "enabled": true,
    "events": ["container.status_updated", "billing.payment_due", ...]
  }

Signature: HMAC-SHA256 of the raw JSON body, sent as ``X-ShipX-Signature-256``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError
from shared.url_safety import UnsafeUrlError, open_public_https

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 5

MAX_WEBHOOK_ATTEMPTS = 5
# Backoff delays (minutes) after attempts 1, 2, 3, 4 (attempt 5 failure -> exhausted)
RETRY_BACKOFF_MINUTES: tuple[int, ...] = (5, 30, 120, 360)
EMAIL_ALERT_FAILURE_STREAK = 3
AUTO_PAUSE_FAILURE_STREAK = 10

# Defensive PII blocklist — webhook payloads carry IDs and statuses only (TC-15 / D1).
FORBIDDEN_WEBHOOK_PII_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "customer_name",
        "full_name",
        "email",
        "customer_email",
        "phone",
        "customer_phone",
        "whatsapp",
        "customer_whatsapp",
        "address",
        "delivery_address",
        "account_number",
        "account_name",
        "id_number",
        "delegate_phone",
    }
)


def sanitize_webhook_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Strip any forbidden PII keys recursively before dispatching a webhook."""
    cleaned: dict[str, Any] = {}
    for k, v in payload.items():
        if str(k).lower() in FORBIDDEN_WEBHOOK_PII_KEYS:
            continue
        if isinstance(v, dict):
            cleaned[k] = sanitize_webhook_payload(v)
        elif isinstance(v, list):
            cleaned[k] = [sanitize_webhook_payload(item) if isinstance(item, dict) else item for item in v]
        else:
            cleaned[k] = v
    return cleaned


def _endpoint_host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "")[:255] or "unknown"
    except Exception:
        return "unknown"


def _get_webhook_config(tenant_id: str) -> dict[str, Any] | None:
    """Fetch the tenant's webhook_config from tenant_config table."""
    try:
        rows = execute_with_tenant(
            tenant_id,
            "SELECT config_value FROM tenant_config WHERE tenant_id = %s AND config_key = 'webhook_config' LIMIT 1",
            (tenant_id,),
        )
        if not rows:
            return None
        val = rows[0]["config_value"]
        return val if isinstance(val, dict) else None
    except Exception as exc:
        logger.warning("Could not fetch webhook_config for tenant %s: %s", tenant_id, exc)
        return None


def _build_signed_request(
    url: str,
    secret: str,
    body: dict[str, Any],
    request_id: str = "",
) -> tuple[urllib.request.Request, bytes]:
    """Build a signed HTTP POST request for the given webhook payload."""
    raw_body = json.dumps(body, default=str).encode("utf-8")
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "X-ShipX-Event": str(body.get("event_type", "")),
        "X-Request-Id": request_id,
    }
    if secret:
        sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        headers["X-ShipX-Signature-256"] = f"sha256={sig}"
    return urllib.request.Request(url, data=raw_body, headers=headers, method="POST"), raw_body


def _send_http(url: str, secret: str, body: dict[str, Any], request_id: str) -> tuple[bool, int | None, int, str | None]:
    """Perform the HTTP POST and return (success, status_code, latency_ms, error_message)."""
    t0 = time.monotonic()
    try:
        req, _ = _build_signed_request(url, secret, body, request_id)
        with open_public_https(req, _TIMEOUT_SECONDS) as resp:
            latency_ms = int((time.monotonic() - t0) * 1000)
            return True, int(resp.status), latency_ms, None
    except UnsafeUrlError as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return False, None, latency_ms, str(exc)
    except urllib.error.HTTPError as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return False, int(exc.code), latency_ms, f"HTTP {exc.code}"
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return False, None, latency_ms, str(exc)[:500]


def _next_retry_for_attempt(attempt_number: int, now: datetime) -> tuple[str, datetime | None]:
    """Compute (status, next_retry_at) after a failed attempt."""
    if attempt_number >= MAX_WEBHOOK_ATTEMPTS:
        return "exhausted", None
    idx = min(max(attempt_number - 1, 0), len(RETRY_BACKOFF_MINUTES) - 1)
    return "retrying", now + timedelta(minutes=RETRY_BACKOFF_MINUTES[idx])


def _record_delivery_attempt(
    tenant_id: str,
    *,
    event_type: str,
    endpoint_url: str,
    payload: dict[str, Any],
    attempt_number: int,
    ok: bool,
    status_code: int | None,
    latency_ms: int,
    error_message: str | None,
) -> dict[str, Any] | None:
    """Persist a webhook_delivery row (best-effort so callers never fail on DB telemetry)."""
    now = datetime.now(UTC)
    if ok:
        status = "delivered"
        next_retry_at = None
        delivered_at = now
    else:
        status, next_retry_at = _next_retry_for_attempt(attempt_number, now)
        delivered_at = None

    try:
        return execute_write_with_tenant(
            tenant_id,
            """
            INSERT INTO webhook_delivery (
                tenant_id, event_type, endpoint_host, endpoint_url, payload,
                attempt_number, status_code, latency_ms, error_message,
                status, next_retry_at, delivered_at
            ) VALUES (
                %(tenant_id)s, %(event_type)s, %(endpoint_host)s, %(endpoint_url)s, %(payload)s::jsonb,
                %(attempt_number)s, %(status_code)s, %(latency_ms)s, %(error_message)s,
                %(status)s, %(next_retry_at)s, %(delivered_at)s
            )
            RETURNING id, event_type, endpoint_host, attempt_number, status_code,
                      latency_ms, error_message, status, next_retry_at, delivered_at, created_at
            """,
            {
                "tenant_id": tenant_id,
                "event_type": event_type,
                "endpoint_host": _endpoint_host(endpoint_url),
                "endpoint_url": endpoint_url,
                "payload": json.dumps(payload, default=str),
                "attempt_number": attempt_number,
                "status_code": status_code,
                "latency_ms": latency_ms,
                "error_message": error_message,
                "status": status,
                "next_retry_at": next_retry_at,
                "delivered_at": delivered_at,
            },
        )
    except Exception as exc:
        logger.warning("Could not record webhook_delivery for tenant %s: %s", tenant_id, exc)
        return None


def _count_consecutive_failures(tenant_id: str) -> int:
    """Count how many most-recent deliveries failed consecutively without a success."""
    try:
        rows = execute_with_tenant(
            tenant_id,
            """
            SELECT status
            FROM webhook_delivery
            WHERE tenant_id = %s
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (tenant_id, AUTO_PAUSE_FAILURE_STREAK + 1),
        )
    except Exception:
        return 0
    streak = 0
    for r in rows:
        if r.get("status") == "delivered":
            break
        streak += 1
    return streak


def _alert_admins_webhook_failures(
    tenant_id: str,
    *,
    streak: int,
    auto_paused: bool,
    endpoint_host: str,
    last_error: str | None,
) -> None:
    """Alert tenant admins in-app and via email on repeated webhook failures / auto-pause."""
    try:
        from shared.notifications import enqueue_notifications
        from shared.staff_notifications import notify_staff
        from shared.tenant_context import UserRole

        title = (
            "Webhook auto-paused after repeated failures" if auto_paused else f"Webhook failing ({streak} consecutive attempts)"
        )
        body = f"Outbound webhook to {endpoint_host} failed {streak} times in a row ({last_error or 'delivery error'}). " + (
            "Deliveries have been paused automatically — fix your endpoint and re-enable in Settings > Webhooks."
            if auto_paused
            else "ShipX will keep retrying with backoff, and will auto-pause after 10 consecutive failures."
        )
        notify_staff(
            tenant_id=tenant_id,
            event_type="webhook_failure_alert",
            entity_type="tenant_config",
            entity_id=tenant_id,
            title=title,
            body=body,
            target_role=str(UserRole.TENANT_ADMIN),
        )

        # Also email active tenant admins
        admins = execute_with_tenant(
            tenant_id,
            """
            SELECT DISTINCT tu.email, tu.full_name
            FROM tenant_user tu
            LEFT JOIN tenant_user_role tur ON tur.user_id = tu.id AND tur.tenant_id = tu.tenant_id
            WHERE tu.tenant_id = %s
              AND tu.status = 'active'
              AND tu.email IS NOT NULL
              AND (tu.role = 'tenant_admin' OR tur.role = 'tenant_admin')
            """,
            (tenant_id,),
        )
        for admin in admins:
            if not admin.get("email"):
                continue
            enqueue_notifications(
                tenant_id=tenant_id,
                event_type="webhook_failure_alert",
                recipient={"email": admin["email"], "phone": "", "whatsapp": "", "name": admin.get("full_name") or ""},
                template_data={
                    "name": admin.get("full_name") or "Admin",
                    "title": title,
                    "body": body,
                    "endpoint_host": endpoint_host,
                    "streak": streak,
                },
            )
    except Exception as exc:
        logger.warning("Could not send webhook failure alert for tenant %s: %s", tenant_id, exc)


def _auto_pause_webhook(tenant_id: str, config: dict[str, Any], *, streak: int, last_error: str | None) -> None:
    """Disable webhook_config after AUTO_PAUSE_FAILURE_STREAK consecutive failures."""
    reason = f"Auto-paused after {streak} consecutive failures ({last_error or 'delivery error'})"
    paused_cfg = {
        **config,
        "enabled": False,
        "auto_paused_at": datetime.now(UTC).isoformat(),
        "auto_paused_reason": reason,
    }
    try:
        execute_write_with_tenant(
            tenant_id,
            """
            UPDATE tenant_config
            SET config_value = %(val)s::jsonb, updated_at = NOW()
            WHERE tenant_id = %(tenant_id)s AND config_key = 'webhook_config'
            RETURNING config_key
            """,
            {"tenant_id": tenant_id, "val": json.dumps(paused_cfg, default=str)},
        )
    except Exception as exc:
        logger.warning("Could not auto-pause webhook_config for tenant %s: %s", tenant_id, exc)


def _handle_failure_streak(tenant_id: str, config: dict[str, Any], endpoint_url: str, last_error: str | None) -> None:
    streak = _count_consecutive_failures(tenant_id)
    host = _endpoint_host(endpoint_url)
    if streak >= AUTO_PAUSE_FAILURE_STREAK and config.get("enabled", False):
        _auto_pause_webhook(tenant_id, config, streak=streak, last_error=last_error)
        _alert_admins_webhook_failures(tenant_id, streak=streak, auto_paused=True, endpoint_host=host, last_error=last_error)
    elif streak in (EMAIL_ALERT_FAILURE_STREAK, EMAIL_ALERT_FAILURE_STREAK * 2):
        _alert_admins_webhook_failures(tenant_id, streak=streak, auto_paused=False, endpoint_host=host, last_error=last_error)


def test_fire_tenant_webhook(
    tenant_id: str,
    request_id: str = "",
) -> dict[str, Any]:
    """Send a signed test event to the configured webhook URL and return the result."""
    config = _get_webhook_config(tenant_id)
    if not config:
        return {"success": False, "status_code": None, "error": "No webhook_config found for tenant"}

    url: str = config.get("url", "")
    secret: str = config.get("secret", "")
    if not url:
        return {"success": False, "status_code": None, "error": "No endpoint URL configured"}

    body: dict[str, Any] = {
        "event_type": "test",
        "tenant_id": tenant_id,
        "request_id": request_id,
        "data": {"message": "This is a ShipX webhook test event"},
    }
    ok, status_code, latency_ms, err = _send_http(url, secret, body, request_id)
    return {"success": ok, "status_code": status_code, "latency_ms": latency_ms, "error": err}


def fire_tenant_webhook(
    tenant_id: str,
    event_type: str,
    payload: dict[str, Any],
    request_id: str = "",
) -> None:
    """Dispatch a signed HTTP POST webhook to the tenant's configured endpoint.

    Completely fire-and-forget — never raises. Records every attempt in
    ``webhook_delivery`` and schedules backoff retries on failure.
    """
    config = _get_webhook_config(tenant_id)
    if not config:
        return

    if not config.get("enabled", False):
        return

    allowed_events: list[str] | None = config.get("events")
    if allowed_events is not None and event_type not in allowed_events:
        return

    url: str = config.get("url", "")
    secret: str = config.get("secret", "")
    if not url:
        return

    clean_payload = sanitize_webhook_payload(payload)
    body: dict[str, Any] = {
        "event_type": event_type,
        "tenant_id": tenant_id,
        "request_id": request_id,
        "data": clean_payload,
    }
    ok, status_code, latency_ms, err = _send_http(url, secret, body, request_id)
    if ok:
        logger.info("Webhook delivered: event=%s tenant=%s status=%s", event_type, tenant_id, status_code)
    else:
        logger.warning("Webhook delivery failed: event=%s tenant=%s status=%s error=%s", event_type, tenant_id, status_code, err)

    _record_delivery_attempt(
        tenant_id,
        event_type=event_type,
        endpoint_url=url,
        payload=clean_payload,
        attempt_number=1,
        ok=ok,
        status_code=status_code,
        latency_ms=latency_ms,
        error_message=err,
    )
    if not ok:
        _handle_failure_streak(tenant_id, config, url, err)


def _serialize_delivery(row: dict[str, Any]) -> dict[str, Any]:
    def _iso(v: Any) -> str | None:
        if v is None:
            return None
        return v.isoformat() if hasattr(v, "isoformat") else str(v)

    return {
        "id": str(row["id"]),
        "event_type": row["event_type"],
        "endpoint_host": row["endpoint_host"],
        "attempt_number": int(row.get("attempt_number") or 1),
        "status_code": row.get("status_code"),
        "latency_ms": row.get("latency_ms"),
        "error_message": row.get("error_message"),
        "status": row["status"],
        "next_retry_at": _iso(row.get("next_retry_at")),
        "delivered_at": _iso(row.get("delivered_at")),
        "created_at": _iso(row.get("created_at")),
    }


def list_webhook_deliveries(
    tenant_id: str,
    *,
    limit: int = 50,
    event_type: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Return recent webhook delivery attempts for a tenant."""
    clauses = ["tenant_id = %(tenant_id)s"]
    params: dict[str, Any] = {"tenant_id": tenant_id, "limit": max(1, min(limit, 100))}
    if event_type:
        clauses.append("event_type = %(event_type)s")
        params["event_type"] = event_type
    if status:
        clauses.append("status = %(status)s")
        params["status"] = status

    rows = execute_with_tenant(
        tenant_id,
        f"""
        SELECT id, event_type, endpoint_host, attempt_number, status_code,
               latency_ms, error_message, status, next_retry_at, delivered_at, created_at
        FROM webhook_delivery
        WHERE {" AND ".join(clauses)}
        ORDER BY created_at DESC
        LIMIT %(limit)s
        """,  # noqa: S608 - clauses are fixed literals
        params,
    )
    return [_serialize_delivery(r) for r in rows]


def retry_webhook_delivery(
    tenant_id: str,
    delivery_id: str,
    *,
    request_id: str = "",
    from_scheduler: bool = False,
) -> dict[str, Any]:
    """Retry a failed/retrying/exhausted webhook delivery using the current tenant config."""
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT id, event_type, endpoint_url, payload, attempt_number, status
        FROM webhook_delivery
        WHERE tenant_id = %s AND id = %s
        LIMIT 1
        """,
        (tenant_id, delivery_id),
    )
    if not rows:
        raise ResourceNotFoundError("webhook_delivery", delivery_id)

    row = rows[0]
    if row["status"] == "delivered":
        raise BusinessRuleViolationError("This webhook delivery already succeeded.", rule_id="ALREADY_DELIVERED")

    config = _get_webhook_config(tenant_id) or {}
    url = str(config.get("url") or row.get("endpoint_url") or "")
    secret = str(config.get("secret") or "")
    if not url:
        raise BusinessRuleViolationError("No webhook endpoint URL is configured.", rule_id="WEBHOOK_URL_MISSING")

    raw_payload = row.get("payload")
    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
    clean_payload = sanitize_webhook_payload(payload)
    body = {
        "event_type": row["event_type"],
        "tenant_id": tenant_id,
        "request_id": request_id,
        "data": clean_payload,
    }
    next_attempt = int(row.get("attempt_number") or 1) + 1
    ok, status_code, latency_ms, err = _send_http(url, secret, body, request_id)
    now = datetime.now(UTC)
    if ok:
        new_status = "delivered"
        next_retry_at = None
        delivered_at = now
    else:
        if from_scheduler:
            new_status, next_retry_at = _next_retry_for_attempt(next_attempt, now)
        else:
            # Manual retry: if it still fails, keep failed/exhausted without silently looping forever
            new_status = "exhausted" if next_attempt >= MAX_WEBHOOK_ATTEMPTS else "failed"
            next_retry_at = None
        delivered_at = None

    updated = execute_write_with_tenant(
        tenant_id,
        """
        UPDATE webhook_delivery
        SET attempt_number = %(attempt_number)s,
            endpoint_host = %(endpoint_host)s,
            endpoint_url = %(endpoint_url)s,
            status_code = %(status_code)s,
            latency_ms = %(latency_ms)s,
            error_message = %(error_message)s,
            status = %(status)s,
            next_retry_at = %(next_retry_at)s,
            delivered_at = %(delivered_at)s
        WHERE tenant_id = %(tenant_id)s AND id = %(id)s
        RETURNING id, event_type, endpoint_host, attempt_number, status_code,
                  latency_ms, error_message, status, next_retry_at, delivered_at, created_at
        """,
        {
            "tenant_id": tenant_id,
            "id": delivery_id,
            "attempt_number": next_attempt,
            "endpoint_host": _endpoint_host(url),
            "endpoint_url": url,
            "status_code": status_code,
            "latency_ms": latency_ms,
            "error_message": err,
            "status": new_status,
            "next_retry_at": next_retry_at,
            "delivered_at": delivered_at,
        },
    )
    if not ok and config:
        _handle_failure_streak(tenant_id, config, url, err)

    return _serialize_delivery(updated or row)


def process_due_webhook_retries(*, limit: int = 50) -> dict[str, int]:
    """Process due webhook retries across active tenants (scheduled job)."""
    due = execute_with_tenant(
        "PLATFORM",
        """
        SELECT id, tenant_id
        FROM webhook_delivery
        WHERE status = 'retrying'
          AND next_retry_at IS NOT NULL
          AND next_retry_at <= NOW()
        ORDER BY next_retry_at ASC
        LIMIT %s
        """,
        (max(1, min(limit, 200)),),
    )
    delivered = 0
    failed = 0
    for item in due:
        try:
            res = retry_webhook_delivery(
                str(item["tenant_id"]),
                str(item["id"]),
                from_scheduler=True,
            )
            if res.get("status") == "delivered":
                delivered += 1
            else:
                failed += 1
        except Exception as exc:
            failed += 1
            logger.warning("Scheduled webhook retry failed for %s: %s", item.get("id"), exc)
    return {"processed": len(due), "delivered": delivered, "failed": failed}
