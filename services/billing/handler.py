"""Billing Lambda handler.

Routes:
  GET   /v1/billing/carryovers                       — tenant_admin, nigeria_office_staff
  PATCH /v1/billing/carryovers/{id}/exempt           — tenant_admin
  POST  /v1/billing/{billing-id}/charges             — tenant_admin, nigeria_office_staff
  GET   /v1/billing/{billing-id}/charges             — tenant_admin, nigeria_office_staff, customer (own)
  DELETE /v1/billing/{billing-id}/charges/{id}       — tenant_admin
  GET   /v1/billing/{billing-id}/storage-fees        — tenant_admin, nigeria_office_staff, customer (own)
  GET   /v1/billing/disputes                         — nigeria_office_staff, tenant_admin, china_office_staff
  GET   /v1/billing/disputes/{dispute-id}            — same roles; measurement data only, no payment data
  GET   /v1/billing/{customer-id}                    — tenant_admin, nigeria_office_staff, customer (own)
  GET   /v1/billing/{billing-id}/detail              — tenant_admin, nigeria_office_staff, customer (own)
  POST  /v1/billing/{billing-id}/dispute             — customer
  GET   /v1/billing/{billing-id}/disputes            — nigeria_office_staff, tenant_admin, customer (own)
  PATCH /v1/billing/disputes/{dispute-id}/acknowledge — nigeria_office_staff
  PATCH /v1/billing/disputes/{dispute-id}/resolve    — nigeria_office_staff, china_office_staff, tenant_admin
  PATCH /v1/billing/{billing-id}/cancel              — tenant_admin, nigeria_office_staff
  PATCH /v1/billing/{billing-id}/apply-carryover     — tenant_admin, nigeria_office_staff

EventBridge:
  source=logistics.tracking, detail-type=PaymentDue → auto-create billing
"""

import json
import logging
import time
import uuid
from typing import Any

from shared.auth import get_tenant_context
from shared.client_ip import client_ip
from shared.exceptions import LogisticsBaseError, ResourceNotFoundError
from shared.idempotency import check_idempotency, get_idempotency_key, store_idempotency
from shared.logging_config import bind_log_context, clear_log_context, setup_logging
from shared.metering import record_usage
from shared.observability import init_tracing, record_failure
from shared.pagination import parse_pagination_params
from shared.responses import created, error_response, no_content, paginated, success
from shared.tenant_context import UserRole
from shared.validation import parse_validated

from . import container_costs, period_close, service
from .models import (
    CancelBillingRequest,
    ExemptCarryoverRequest,
    FileCBMDisputeRequest,
    GenerateBillingRequest,
    ResolveCBMDisputeRequest,
)

# Module-level init (runs once on cold start)
setup_logging()
init_tracing()

logger = logging.getLogger(__name__)

_BILLING_READ_ROLES = (
    UserRole.TENANT_ADMIN,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.CUSTOMER,
)
_FINANCE_STAFF_ROLES = (
    UserRole.TENANT_ADMIN,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
)
_FINANCE_APPROVER_ROLES = (
    UserRole.TENANT_ADMIN,
    UserRole.FINANCE_MANAGER,
)
_DISPUTE_READ_ROLES = (
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
    UserRole.TENANT_ADMIN,
    UserRole.CUSTOMER,
)
_DISPUTE_CREATE_ROLES = (
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
    UserRole.TENANT_ADMIN,
    UserRole.CUSTOMER,
)
_DISPUTE_LIST_ALL_ROLES = (
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
    UserRole.TENANT_ADMIN,
    UserRole.CHINA_OFFICE_STAFF,
)
_ACKNOWLEDGE_ROLES = (
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
    UserRole.TENANT_ADMIN,
)
_RESOLVE_ROLES = (
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.CHINA_OFFICE_STAFF,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
    UserRole.TENANT_ADMIN,
)
_CARRYOVER_READ_ROLES = _FINANCE_STAFF_ROLES
_CARRYOVER_EXEMPT_ROLES = (UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER)
_CARRYOVER_APPLY_ROLES = _FINANCE_STAFF_ROLES
_CHARGE_WRITE_ROLES = _FINANCE_STAFF_ROLES
_CHARGE_READ_ROLES = _BILLING_READ_ROLES
_CHARGE_DELETE_ROLES = _FINANCE_STAFF_ROLES
_STORAGE_FEE_READ_ROLES = _BILLING_READ_ROLES
_STORAGE_WAIVE_ROLES = _FINANCE_STAFF_ROLES
_CANCEL_BILLING_ROLES = (UserRole.TENANT_ADMIN, UserRole.FINANCE_MANAGER)


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    # EventBridge events arrive with a "source" key
    if event.get("source") == "logistics.tracking":
        return _handle_event(event)

    # API Gateway HTTP
    start_time = time.time()
    request_id = event.get("requestContext", {}).get("requestId") or str(uuid.uuid4())
    clear_log_context()
    bind_log_context(request_id=request_id)
    http = event.get("requestContext", {}).get("http", {})
    method = http.get("method", "")
    path = http.get("path", "")
    ip_address = client_ip(event)

    if method == "GET" and path.strip("/") == "v1/health":
        return _health_response(request_id)

    try:
        tenant_ctx = get_tenant_context(event)
        logger.info(
            "→ %s %s",
            method,
            path,
            extra={"request_id": request_id, "tenant_id": tenant_ctx.tenant_id},
        )

        idempotency_key = None
        if method == "POST":
            idempotency_key = get_idempotency_key(event)
            cached = check_idempotency(
                idempotency_key,
                tenant_ctx.tenant_id,
                actor_id=tenant_ctx.user_id,
                method=method,
                path=path,
                body=event.get("body"),
            )
            if cached:
                return cached

        response = _dispatch(event, method, path, tenant_ctx, request_id, ip_address)

        if method == "POST" and idempotency_key and response.get("statusCode", 500) < 400:
            store_idempotency(
                idempotency_key,
                response,
                tenant_ctx.tenant_id,
                actor_id=tenant_ctx.user_id,
                method=method,
                path=path,
                body=event.get("body"),
            )

        record_usage(tenant_ctx.tenant_id, "api_calls", request_id=request_id)
        return response

    except LogisticsBaseError as exc:
        logger.warning("Business error: %s - %s", exc.error_code, exc.message)
        return error_response(exc, instance=path, request_id=request_id)
    except Exception:
        logger.exception("Unhandled error")
        return error_response(
            LogisticsBaseError("Internal server error", "INTERNAL_ERROR", 500),
            instance=path,
            request_id=request_id,
        )
    finally:
        duration_ms = (time.time() - start_time) * 1000
        logger.info(
            "← %s %s %.0fms",
            method,
            path,
            duration_ms,
            extra={"request_id": request_id, "duration_ms": duration_ms},
        )


# ---------------------------------------------------------------------------
# EventBridge handler
# ---------------------------------------------------------------------------


def _handle_event(event: dict[str, Any]) -> dict[str, Any]:
    detail_type = event.get("detail-type", "")
    detail = event.get("detail") or {}
    tenant_id = detail.get("tenant_id", "")
    payload = detail.get("payload") or {}
    request_id = detail.get("request_id", "")

    if detail_type == "PaymentDue":
        try:
            service.handle_payment_due(
                tenant_id=tenant_id,
                container_id=payload.get("container_id", ""),
                customer_id=payload.get("customer_id", ""),
                container_number=payload.get("container_number"),
                request_id=request_id,
            )
        except Exception:
            logger.exception(
                "Failed to process PaymentDue for customer %s / container %s",
                payload.get("customer_id"),
                payload.get("container_id"),
            )
            record_failure("invoice_generation")
    else:
        logger.info("Ignoring unhandled event type: %s", detail_type)

    return {"statusCode": 200}


# ---------------------------------------------------------------------------
# HTTP dispatch
# ---------------------------------------------------------------------------


def _dispatch(event: dict[str, Any], method: str, path: str, ctx: Any, request_id: str, ip_address: str | None) -> dict[str, Any]:
    parts = path.strip("/").split("/")

    if len(parts) < 2 or parts[0] != "v1":
        raise ResourceNotFoundError("route", path)

    # /v1/containers/{id}/costs[/{cost_id}[/approve|pay]] & /v1/containers/{id}/pnl
    if parts[1] == "containers":
        return _container_cost_and_pnl_routes(event, parts, method, ctx, request_id, ip_address)

    # /v1/finance/pnl
    if parts[1] == "finance":
        return _finance_routes(event, parts, method, ctx, request_id)

    if parts[1] != "billing":
        raise ResourceNotFoundError("route", path)

    segment = parts[2] if len(parts) > 2 else None

    # /v1/billing — top-level list and generate
    if segment is None:
        if method == "GET":
            ctx.assert_role(*_BILLING_READ_ROLES)
            filters: dict[str, Any] = {}
            if _qp(event, "status"):
                # Comma-separated multi-select (Filters panel) — a single
                # status is just a 1-element list, matched against
                # ANY(%(statuses)s) in list_billing_all.
                filters["status"] = [s for s in _qp(event, "status", "").split(",") if s]
            if _qp(event, "customer_id"):
                filters["customer_id"] = _qp(event, "customer_id")
            if _qp(event, "created_after"):
                filters["created_after"] = _qp(event, "created_after")
            if _qp(event, "created_before"):
                filters["created_before"] = _qp(event, "created_before")
            if (_qp(event, "overdue") or "").lower() in ("true", "1"):
                # Only invoices owed for over 30 days: what the "Overdue" stat opens (FD-18).
                filters["overdue"] = True
            if (_qp(event, "open_only") or "").lower() in ("true", "1"):
                # Only invoices with an unpaid balance not moved by carryover (matches summary open_invoice_count).
                filters["open_only"] = True
            if (_qp(event, "settled_only") or "").lower() in ("true", "1"):
                # Only invoices settled or waived (excludes cancelled and unpaid carried-over sources).
                filters["settled_only"] = True
            if (_qp(event, "has_pending_claim") or "").lower() in ("true", "1"):
                filters["has_pending_claim"] = True
            if _qp(event, "q"):
                # Free-text search over invoice_number / customer name /
                # container_number (ILIKE in list_billing_all). The frontend
                # BillingList search box sends ?q= — it was silently dropped.
                filters["q"] = _qp(event, "q")
            cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
            sort_field = _qp(event, "sort") or "created_at"
            sort_direction = _qp(event, "direction") or "desc"
            page, next_cursor, has_more = service.list_billing(
                ctx.tenant_id,
                filters,
                limit,
                cursor,
                ctx=ctx,
                sort_field=sort_field,
                sort_direction=sort_direction,
            )
            return paginated(page, next_cursor, has_more, request_id=request_id)
        if method == "POST":
            ctx.assert_role(*_CHARGE_WRITE_ROLES)
            req = parse_validated(GenerateBillingRequest, _parse_body(event))
            result = service.generate_billing(ctx.tenant_id, req, actor_id=ctx.user_id, ctx=ctx)
            if req.customer_id is None:
                return success(result, request_id=request_id)
            return created(result, location="/v1/billing", request_id=request_id)
        raise ResourceNotFoundError("route", path)

    # GET /v1/billing/stats — tenant-wide aggregates for the list stats row +
    # status-chip counts. Finance/Admin only (tenant-wide revenue figures are not
    # exposed to operations or customer roles), and computed in SQL.
    if segment == "stats":
        if method == "GET":
            ctx.assert_role(*_FINANCE_STAFF_ROLES)
            return success(service.get_billing_stats(ctx.tenant_id), request_id=request_id)
        raise ResourceNotFoundError("route", path)

    # GET /v1/billing/summary[?customer_id=] — one customer's totals over all their invoices (journey audit CU-03).
    # A customer always gets their own; staff name the customer.
    if segment == "summary":
        if method == "GET":
            ctx.assert_role(*_BILLING_READ_ROLES)
            return success(
                service.get_customer_billing_summary(ctx.tenant_id, ctx, _qp(event, "customer_id") or None),
                request_id=request_id,
            )
        raise ResourceNotFoundError("route", path)

    # GET /v1/billing/unbilled — customers on cleared containers with CBM to bill and no
    # invoice (dashboard queue). Finance/Admin only; completed by POST /v1/billing {container_id}.
    if segment == "unbilled":
        if method == "GET":
            ctx.assert_role(*_FINANCE_STAFF_ROLES)
            return success(service.list_unbilled_customers(ctx.tenant_id), request_id=request_id)
        raise ResourceNotFoundError("route", path)

    # GET /v1/billing/receivables — ageing buckets and debtor list (Phase 2, TC-06)
    if segment == "receivables":
        if method == "GET":
            ctx.assert_role(*_FINANCE_STAFF_ROLES)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(ctx.tenant_id, "receivables_ageing")
            from . import receivables

            return success(receivables.get_receivables(ctx.tenant_id), request_id=request_id)
        raise ResourceNotFoundError("route", path)

    # GET /v1/billing/report?created_after=&created_before= — period report
    # aggregates for the TenantReports / FinanceReports pages. Finance/Admin only; SQL-computed.
    if segment == "report":
        if method == "GET":
            ctx.assert_role(*_FINANCE_STAFF_ROLES)
            return success(
                service.get_tenant_report(
                    ctx.tenant_id,
                    created_after=_qp(event, "created_after") or None,
                    created_before=_qp(event, "created_before") or None,
                ),
                request_id=request_id,
            )
        raise ResourceNotFoundError("route", path)

    # /v1/billing/carryovers[/{id}/exempt]
    if segment == "carryovers":
        return _carryover_routes(event, parts, method, ctx, request_id, ip_address)

    # /v1/billing/disputes[/{dispute_id}/{action}]
    if segment == "disputes":
        return _dispute_action_routes(event, parts, method, ctx, request_id, ip_address)

    # GET /v1/billing/payments — recent payments across all billings (§6.1
    # dashboard feed, P2-5). Finance/Admin only — a tenant-wide money feed is not
    # for operations or customer roles.
    if segment == "payments":
        if method == "GET":
            ctx.assert_role(*_FINANCE_STAFF_ROLES)
            _, parsed_limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=8)
            limit = min(parsed_limit, 50)
            results = service.list_recent_payments(ctx.tenant_id, limit)
            return success(results, request_id=request_id)
        raise ResourceNotFoundError("route", path)

    # /v1/billing/{resource_id}[/{action}[/{sub_id}]]
    resource_id = segment
    action = parts[3] if len(parts) > 3 else None
    sub_id = parts[4] if len(parts) > 4 else None

    return _billing_routes(event, parts, method, ctx, request_id, ip_address, resource_id, action, sub_id)


def _carryover_routes(
    event: dict[str, Any], parts: list[str], method: str, ctx: Any, request_id: str, ip_address: str | None
) -> dict[str, Any]:
    tenant_id = ctx.tenant_id
    carryover_id = parts[3] if len(parts) > 3 else None
    action = parts[4] if len(parts) > 4 else None

    if carryover_id is None:
        # GET /v1/billing/carryovers
        if method == "GET":
            ctx.assert_role(*_CARRYOVER_READ_ROLES)
            filters = {}
            if _qp(event, "customer_id"):
                filters["customer_id"] = _qp(event, "customer_id")
            if _qp(event, "status"):
                filters["status"] = _qp(event, "status")
            cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
            page, next_cursor, has_more = service.list_carryovers(tenant_id, filters, limit, cursor)
            return paginated(page, next_cursor, has_more, request_id=request_id)

    elif action == "exempt" and method == "PATCH":
        # PATCH /v1/billing/carryovers/{id}/exempt
        ctx.assert_role(*_CARRYOVER_EXEMPT_ROLES)
        body = _parse_body(event)
        req = parse_validated(ExemptCarryoverRequest, body)
        result = service.exempt_carryover(
            tenant_id,
            carryover_id,
            req.notes,
            actor_id=ctx.user_id,
            ip_address=ip_address,
            actor_role=str(ctx.role),
        )
        return success(result, request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


def _billing_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
    resource_id: str,
    action: str | None,
    sub_id: str | None = None,
) -> dict[str, Any]:
    tenant_id = ctx.tenant_id

    if action is None:
        # GET /v1/billing/{customer-id}
        if method == "GET":
            ctx.assert_role(*_BILLING_READ_ROLES)
            container_id = _qp(event, "container_id")
            results = service.get_billing_for_customer(tenant_id, resource_id, ctx, container_id)
            return success(results, request_id=request_id)

    else:
        if action == "dispute" and method == "POST":
            # POST /v1/billing/{billing-id}/dispute
            ctx.assert_role(UserRole.CUSTOMER)
            body = _parse_body(event)
            req = parse_validated(FileCBMDisputeRequest, body)
            result = service.file_cbm_dispute(
                tenant_id,
                resource_id,
                req,
                actor_id=ctx.user_id,
                ctx=ctx,
                request_id=request_id,
                ip_address=ip_address,
            )
            return created(result, location=f"/v1/billing/{resource_id}/disputes", request_id=request_id)

        if action == "detail" and method == "GET":
            # GET /v1/billing/{billing-id}/detail — single record by its OWN id.
            # It lives under /{billing-id}/ rather than at /v1/billing/{id}
            # because that bare shape is already taken by the customer-id read
            # above, and both ids are UUIDs so the two cannot be told apart.
            ctx.assert_role(*_BILLING_READ_ROLES)
            return success(service.get_billing(tenant_id, resource_id, ctx), request_id=request_id)

        if action == "disputes" and method == "GET":
            # GET /v1/billing/{billing-id}/disputes
            ctx.assert_role(*_DISPUTE_READ_ROLES)
            results = service.list_billing_disputes(tenant_id, resource_id, ctx)
            return success(results, request_id=request_id)

        if action == "charges":
            # POST /v1/billing/{billing-id}/charges
            if method == "POST" and sub_id is None:
                ctx.assert_role(*_CHARGE_WRITE_ROLES)
                body = _parse_body(event)
                result = service.add_misc_charge(
                    tenant_id,
                    resource_id,
                    body,
                    actor_id=ctx.user_id,
                    ip_address=ip_address,
                    actor_role=str(ctx.role),
                )
                return success(result, request_id=request_id, status_code=201)

            # GET /v1/billing/{billing-id}/charges
            if method == "GET" and sub_id is None:
                ctx.assert_role(*_CHARGE_READ_ROLES)
                results = service.list_misc_charges(tenant_id, resource_id, ctx)
                return success(results, request_id=request_id)

            # DELETE /v1/billing/{billing-id}/charges/{charge-id}
            if method == "DELETE" and sub_id:
                ctx.assert_role(*_CHARGE_DELETE_ROLES)
                service.delete_misc_charge(
                    tenant_id,
                    resource_id,
                    sub_id,
                    actor_id=ctx.user_id,
                    ip_address=ip_address,
                    actor_role=str(ctx.role),
                )
                return no_content(request_id=request_id)

        if action == "storage-fees" and method == "GET":
            # GET /v1/billing/{billing-id}/storage-fees
            ctx.assert_role(*_STORAGE_FEE_READ_ROLES)
            results = service.list_storage_fees(tenant_id, resource_id, ctx)
            return success(results, request_id=request_id)

        if action == "storage-fees" and sub_id == "waive" and method == "POST":
            # POST /v1/billing/{billing-id}/storage-fees/waive
            ctx.assert_role(*_STORAGE_WAIVE_ROLES)
            body = _parse_body(event)
            reason = body.get("reason", "")
            result = service.waive_storage_fees(
                tenant_id,
                resource_id,
                reason=reason,
                actor_id=ctx.user_id,
                ip_address=ip_address or "",
                actor_role=str(ctx.role),
                ctx=ctx,
            )
            return success(result, request_id=request_id)

        if action == "cancel" and method == "PATCH":
            # PATCH /v1/billing/{billing-id}/cancel
            ctx.assert_role(*_CANCEL_BILLING_ROLES)
            body = _parse_body(event)
            req = parse_validated(CancelBillingRequest, body)
            result = service.cancel_billing(
                tenant_id,
                resource_id,
                req.cancel_reason,
                actor_id=ctx.user_id,
                ip_address=ip_address,
                actor_role=str(ctx.role),
            )
            return success(result, request_id=request_id)

        if action == "apply-carryover" and method == "PATCH":
            # PATCH /v1/billing/{billing-id}/apply-carryover
            ctx.assert_role(*_CARRYOVER_APPLY_ROLES)
            body = _parse_body(event)
            carryover_id = body.get("carryover_id", "")
            if not carryover_id:
                from shared.exceptions import ValidationError

                raise ValidationError("Request validation failed", field_errors={"carryover_id": "required"})
            result = service.apply_carryover(
                tenant_id,
                resource_id,
                carryover_id,
                actor_id=ctx.user_id,
                ip_address=ip_address,
                actor_role=str(ctx.role),
            )
            return success(result, request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


def _dispute_action_routes(
    event: dict[str, Any], parts: list[str], method: str, ctx: Any, request_id: str, ip_address: str | None
) -> dict[str, Any]:
    tenant_id = ctx.tenant_id
    dispute_id = parts[3] if len(parts) > 3 else None
    action = parts[4] if len(parts) > 4 else None

    if dispute_id is None:
        # GET /v1/billing/disputes — top-level listing
        if method == "GET":
            ctx.assert_role(*_DISPUTE_LIST_ALL_ROLES)
            filters = {}
            if _qp(event, "status"):
                filters["status"] = _qp(event, "status")
            if _qp(event, "customer_id"):
                filters["customer_id"] = _qp(event, "customer_id")
            cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
            page, next_cursor, has_more, total = service.list_disputes(tenant_id, filters, limit, cursor)
            return paginated(page, next_cursor, has_more, total_count=total, request_id=request_id)
        # POST /v1/billing/disputes — create a dispute (billing_id in body)
        if method == "POST":
            ctx.assert_role(*_DISPUTE_CREATE_ROLES)
            body = _parse_body(event)
            result = service.create_dispute(
                tenant_id, body, actor_id=ctx.user_id, ctx=ctx, request_id=request_id, ip_address=ip_address
            )
            return created(result, location=f"/v1/billing/disputes/{result.get('id', '')}", request_id=request_id)
        raise ResourceNotFoundError("route", "/".join(parts))

    # GET /v1/billing/disputes/{dispute-id} — measurement data only (UX-01)
    if action is None and method == "GET":
        ctx.assert_role(*_DISPUTE_LIST_ALL_ROLES)
        return success(service.get_dispute_detail(tenant_id, dispute_id), request_id=request_id)

    if action == "acknowledge" and method == "PATCH":
        ctx.assert_role(*_ACKNOWLEDGE_ROLES)
        result = service.acknowledge_dispute(
            tenant_id,
            dispute_id,
            actor_id=ctx.user_id,
            ip_address=ip_address,
            actor_role=str(ctx.role),
            request_id=request_id,
        )
        return success(result, request_id=request_id)

    if action == "resolve" and method == "PATCH":
        ctx.assert_role(*_RESOLVE_ROLES)
        body = _parse_body(event)
        req = parse_validated(ResolveCBMDisputeRequest, body)
        result = service.resolve_dispute(
            tenant_id,
            dispute_id,
            req,
            actor_id=ctx.user_id,
            ctx=ctx,
            request_id=request_id,
            ip_address=ip_address,
        )
        return success(result, request_id=request_id)

    if action == "reject" and method == "PATCH":
        ctx.assert_role(*_RESOLVE_ROLES)
        body = _parse_body(event)
        reason = body.get("reason", "")
        result = service.reject_dispute(
            tenant_id,
            dispute_id,
            reason,
            actor_id=ctx.user_id,
            ctx=ctx,
            ip_address=ip_address,
            request_id=request_id,
        )
        return success(result, request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body") or "{}"
    try:
        return json.loads(raw)  # type: ignore[no-any-return]
    except json.JSONDecodeError:
        return {}


def _qp(event: dict[str, Any], key: str, default: Any = None) -> Any:
    return (event.get("queryStringParameters") or {}).get(key, default)


# ---------------------------------------------------------------------------
# Health check (no auth)
# ---------------------------------------------------------------------------


def _health_response(request_id: str) -> dict[str, Any]:
    import datetime
    import json as _json

    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json", "X-Request-Id": request_id},
        "body": _json.dumps(
            {
                "status": "healthy",
                "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
            }
        ),
    }


# ---------------------------------------------------------------------------
# Phase 4: Container costing (vendor AP) & Container P&L routes
# ---------------------------------------------------------------------------


def _container_cost_and_pnl_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    """Routes under /v1/containers/{id}/costs* and /v1/containers/{id}/pnl (Finance/Admin only)."""
    if len(parts) < 4:
        raise ResourceNotFoundError("route", "/".join(parts))

    container_id = parts[2]
    resource = parts[3]

    if resource == "pnl" and len(parts) == 4 and method == "GET":
        ctx.assert_role(*_FINANCE_STAFF_ROLES)
        return success(container_costs.get_container_pnl(ctx.tenant_id, container_id), request_id=request_id)

    if resource == "costs":
        cost_id = parts[4] if len(parts) > 4 else None
        action = parts[5] if len(parts) > 5 else None

        if cost_id is None:
            if method == "GET":
                ctx.assert_role(*_FINANCE_STAFF_ROLES)
                return success(container_costs.list_container_costs(ctx.tenant_id, container_id), request_id=request_id)
            if method == "POST":
                ctx.assert_role(*_FINANCE_STAFF_ROLES)
                req = parse_validated(container_costs.CreateContainerCostRequest, _parse_body(event))
                result = container_costs.create_container_cost(ctx.tenant_id, container_id, req, ctx=ctx, ip_address=ip_address)
                return created(
                    result,
                    location=f"/v1/containers/{container_id}/costs/{result['id']}",
                    request_id=request_id,
                )

        if cost_id == "receipt-upload-url" and action is None and method == "POST":
            ctx.assert_role(*_FINANCE_STAFF_ROLES)
            up_req = parse_validated(container_costs.CostReceiptUploadUrlRequest, _parse_body(event))
            return success(
                container_costs.create_cost_receipt_upload_url(ctx.tenant_id, container_id, up_req),
                request_id=request_id,
            )

        if cost_id and action is None:
            if method == "PATCH":
                ctx.assert_role(*_FINANCE_STAFF_ROLES)
                upd_req = parse_validated(container_costs.UpdateContainerCostRequest, _parse_body(event))
                result = container_costs.update_container_cost(
                    ctx.tenant_id, container_id, cost_id, upd_req, ctx=ctx, ip_address=ip_address
                )
                return success(result, request_id=request_id)
            if method == "DELETE":
                ctx.assert_role(*_FINANCE_STAFF_ROLES)
                container_costs.delete_container_cost(ctx.tenant_id, container_id, cost_id, ctx=ctx, ip_address=ip_address)
                return no_content(request_id=request_id)

        if cost_id and action == "approve" and method == "POST":
            ctx.assert_role(*_FINANCE_APPROVER_ROLES)
            result = container_costs.approve_container_cost(ctx.tenant_id, container_id, cost_id, ctx=ctx, ip_address=ip_address)
            return success(result, request_id=request_id)

        if cost_id and action == "pay" and method == "POST":
            ctx.assert_role(*_FINANCE_STAFF_ROLES)
            pay_req = parse_validated(container_costs.PayContainerCostRequest, _parse_body(event))
            result = container_costs.pay_container_cost(
                ctx.tenant_id, container_id, cost_id, pay_req, ctx=ctx, ip_address=ip_address
            )
            return success(result, request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


def _finance_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
) -> dict[str, Any]:
    """Routes under /v1/finance/... (Finance/Admin only)."""
    ip_address = client_ip(event)

    if len(parts) == 3 and parts[2] == "pnl" and method == "GET":
        ctx.assert_role(*_FINANCE_STAFF_ROLES)
        result = container_costs.get_portfolio_pnl(
            ctx.tenant_id,
            created_after=_qp(event, "created_after") or None,
            created_before=_qp(event, "created_before") or None,
        )
        return success(result, request_id=request_id)

    # Phase 5: Accounting periods
    if len(parts) == 3 and parts[2] == "periods" and method == "GET":
        ctx.assert_role(*_FINANCE_STAFF_ROLES)
        raw_year = _qp(event, "year")
        year = int(raw_year) if raw_year and raw_year.isdigit() else None
        return success(period_close.list_periods(ctx.tenant_id, year=year), request_id=request_id)

    if len(parts) == 5 and parts[2] == "periods" and parts[4] == "close" and method == "POST":
        ctx.assert_role(*_FINANCE_APPROVER_ROLES)
        close_req = parse_validated(period_close.ClosePeriodRequest, _parse_body(event))
        result = period_close.close_period(ctx.tenant_id, parts[3], close_req, ctx=ctx, ip_address=ip_address)
        return success(result, request_id=request_id)

    if len(parts) == 5 and parts[2] == "periods" and parts[4] == "reopen" and method == "POST":
        ctx.assert_role(UserRole.TENANT_ADMIN)
        reopen_req = parse_validated(period_close.ReopenPeriodRequest, _parse_body(event))
        result = period_close.reopen_period(ctx.tenant_id, parts[3], reopen_req, ctx=ctx, ip_address=ip_address)
        return success(result, request_id=request_id)

    # Phase 5: Credit & Debit Notes
    if len(parts) == 3 and parts[2] == "notes":
        if method == "GET":
            ctx.assert_role(*_FINANCE_STAFF_ROLES)
            items = period_close.list_credit_debit_notes(
                ctx.tenant_id,
                billing_id=_qp(event, "billing_id") or None,
                note_type=_qp(event, "note_type") or None,
                period_str=_qp(event, "period") or None,
            )
            return success({"items": items}, request_id=request_id)
        if method == "POST":
            ctx.assert_role(*_FINANCE_STAFF_ROLES)
            note_req = parse_validated(period_close.CreateCreditDebitNoteRequest, _parse_body(event))
            result = period_close.issue_credit_debit_note(ctx.tenant_id, note_req, ctx=ctx, ip_address=ip_address)
            return created(result, location=f"/v1/finance/notes/{result['id']}", request_id=request_id)

    # Phase 5: Nigeria VAT & WHT Summary
    if len(parts) == 3 and parts[2] == "tax-summary" and method == "GET":
        ctx.assert_role(*_FINANCE_STAFF_ROLES)
        period_str = _qp(event, "period")
        if not period_str:
            from datetime import UTC, datetime

            now = datetime.now(UTC)
            period_str = f"{now.year:04d}-{now.month:02d}"
        return success(period_close.get_tax_summary(ctx.tenant_id, period_str), request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))
