"""Claims Lambda handler.

Routes:
  POST  /v1/claims                          — customer, nigeria_office_staff
  GET   /v1/claims                          — nigeria_office_staff, tenant_admin, customer (own)
  GET   /v1/claims/{id}                     — same
  PATCH /v1/claims/{id}/inspect             — nigeria_office_staff
  PATCH /v1/claims/{id}/resolve             — nigeria_office_staff, tenant_admin

  POST  /v1/uploads/presigned-url           — customer, nigeria_office_staff
  POST  /v1/claims/{id}/evidence/{evidence_id}/confirm — customer, nigeria_office_staff

  POST  /v1/claims/missing-items            — nigeria_office_staff
  PATCH /v1/claims/missing-items/{id}       — nigeria_office_staff (any status, compensation); china_office_staff
                                              (investigating / found_and_shipping and notes only)
  POST  /v1/claims/seized-items             — nigeria_office_staff
  PATCH /v1/claims/seized-items/{id}        — nigeria_office_staff
  GET   /v1/claims/my-items[?container_id=] — customer (own missing and seized items, journey audit CU-17)
"""

import json
import logging
import time
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

from shared.auth import get_tenant_context
from shared.client_ip import client_ip
from shared.exceptions import LogisticsBaseError, ResourceNotFoundError, ValidationError
from shared.idempotency import check_idempotency, get_idempotency_key, store_idempotency
from shared.logging_config import bind_log_context, clear_log_context, setup_logging
from shared.metering import record_usage
from shared.observability import init_tracing
from shared.pagination import parse_pagination_params
from shared.responses import created, error_response, paginated, success
from shared.tenant_context import UserRole
from shared.validation import parse_validated

from . import service
from .models import (
    FileDamageClaimRequest,
    LogMissingItemRequest,
    LogSeizedItemRequest,
    MissingItemStatus,
    ResolveClaimRequest,
    SeizedItemStatus,
    StartInspectionRequest,
)

# Module-level init (runs once on cold start)
setup_logging()
init_tracing()

logger = logging.getLogger(__name__)

# Who may file a claim: the customer, or staff on their behalf (journey audit Phase 3a: tenant admins too, who
# already read and resolve claims and were shown a "Log claim" button the API refused).
_CLAIM_ROLES = (
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.TENANT_ADMIN,
    UserRole.CUSTOMER,
)
_CLAIM_READ_ROLES = (
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.TENANT_ADMIN,
    UserRole.CUSTOMER,
)
_INSPECT_ROLES = (UserRole.NIGERIA_OFFICE_STAFF, UserRole.TENANT_ADMIN)
_RESOLVE_ROLES = (
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.TENANT_ADMIN,
)
_UPLOAD_ROLES = (
    UserRole.CUSTOMER,
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.TENANT_ADMIN,
)
_STAFF_ROLES = (UserRole.NIGERIA_OFFICE_STAFF, UserRole.TENANT_ADMIN)


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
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

        # Idempotency for POST /claims only
        idempotency_key = None
        if method == "POST" and path.rstrip("/").endswith("/claims"):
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

        if idempotency_key and response.get("statusCode", 500) < 400:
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
# Dispatch
# ---------------------------------------------------------------------------


def _dispatch(event: dict[str, Any], method: str, path: str, ctx: Any, request_id: str, ip_address: str | None) -> dict[str, Any]:
    parts = path.strip("/").split("/")

    if len(parts) < 2:
        raise ResourceNotFoundError("route", path)

    section = parts[1]

    if section == "uploads":
        return _upload_routes(event, parts, method, ctx, request_id, ip_address)

    if section == "claims":
        sub = parts[2] if len(parts) > 2 else None

        if sub == "missing-items":
            return _missing_item_routes(event, parts, method, ctx, request_id, ip_address)

        if sub == "seized-items":
            return _seized_item_routes(event, parts, method, ctx, request_id, ip_address)

        # GET /v1/claims/stats — tenant-wide aggregates for the list stats row +
        # status chips. Staff only (tenant-wide, not per-customer), SQL-computed.
        if sub == "stats":
            if method == "GET":
                ctx.assert_role(UserRole.TENANT_ADMIN, UserRole.NIGERIA_OFFICE_STAFF)
                return success(service.get_claim_stats(ctx.tenant_id), request_id=request_id)
            raise ResourceNotFoundError("route", path)

        # GET /v1/claims/policy — the tenant's damage claim window, so the portal copy states the rule the API
        # enforces (journey audit CU-13). Anyone who can read claims.
        if sub == "policy":
            if method == "GET":
                ctx.assert_role(*_CLAIM_READ_ROLES)
                return success(service.get_claim_policy(ctx.tenant_id), request_id=request_id)
            raise ResourceNotFoundError("route", path)

        # GET /v1/claims/my-items[?container_id=] — the calling customer's own missing and seized items, with any
        # compensation refund (journey audit CU-17). Customers only: staff use the missing/seized item lists.
        if sub == "my-items":
            if method == "GET":
                ctx.assert_role(UserRole.CUSTOMER)
                container_id = _qp(event, "container_id") or None
                if container_id is not None:
                    try:
                        container_id = str(uuid.UUID(str(container_id)))
                    except ValueError as exc:
                        raise ValidationError(
                            "container_id must be a UUID", field_errors={"container_id": "must be a UUID"}
                        ) from exc
                return success(service.list_my_items(ctx.tenant_id, ctx, container_id), request_id=request_id)
            raise ResourceNotFoundError("route", path)

        # sub is None or a claim UUID
        return _claim_routes(event, parts, method, ctx, request_id, ip_address, sub)

    raise ResourceNotFoundError("route", path)


# ---------------------------------------------------------------------------
# Claim routes
# ---------------------------------------------------------------------------


_CLAIM_SORT_FIELDS = frozenset({"created_at", "updated_at", "status", "reference"})


def _claim_routes(
    event: dict[str, Any], parts: list[str], method: str, ctx: Any, request_id: str, ip_address: str | None, claim_id: str | None
) -> dict[str, Any]:
    tenant_id = ctx.tenant_id
    action = parts[3] if len(parts) > 3 else None

    if claim_id is None:
        # POST /v1/claims
        if method == "POST":
            ctx.assert_role(*_CLAIM_ROLES)
            body = _parse_body(event)
            req = parse_validated(FileDamageClaimRequest, body)
            customer_id_override = (
                body.get("customer_id")
                if not ctx.must_scope_to_customer(UserRole.NIGERIA_OFFICE_STAFF, UserRole.TENANT_ADMIN)
                else None
            )
            result = service.file_claim(
                tenant_id,
                req,
                actor_id=ctx.user_id,
                ctx=ctx,
                customer_id_override=customer_id_override,
                request_id=request_id,
                ip_address=ip_address,
            )
            return created(
                result,
                location=f"/v1/claims/{result['id']}",
                request_id=request_id,
            )

        # GET /v1/claims
        if method == "GET":
            ctx.assert_role(*_CLAIM_READ_ROLES)
            filters = {}
            if _qp(event, "status"):
                filters["status"] = _qp(event, "status")
            # Staff-only in effect: for the customer role, list_claims always
            # overwrites customer_id with the caller's own record, so this
            # param cannot widen what a customer can see. Used by the admin
            # Customer Profile's Claims tab (audit gap A2).
            if _qp(event, "customer_id"):
                filters["customer_id"] = _qp(event, "customer_id")
            if _qp(event, "created_after"):
                filters["created_after"] = _qp(event, "created_after")
            if _qp(event, "created_before"):
                filters["created_before"] = _qp(event, "created_before")
            cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
            sort_field = _qp(event, "sort") or "created_at"
            if sort_field not in _CLAIM_SORT_FIELDS:
                raise ValidationError(f"Invalid sort field: {sort_field}", field_errors={"sort": "unsupported sort field"})
            sort_direction = _qp(event, "direction") or "desc"
            page, next_cursor, has_more = service.list_claims(
                tenant_id,
                ctx,
                filters,
                limit,
                cursor,
                sort_field=sort_field,
                sort_direction=sort_direction,
            )
            return paginated(page, next_cursor, has_more, request_id=request_id)

    else:
        if action is None:
            # GET /v1/claims/{id}
            if method == "GET":
                ctx.assert_role(*_CLAIM_READ_ROLES)
                result = service.get_claim(tenant_id, claim_id, ctx)
                return success(result, request_id=request_id)

        else:
            # PATCH /v1/claims/{id}/inspect
            if action == "inspect" and method == "PATCH":
                ctx.assert_role(*_INSPECT_ROLES)
                body = _parse_body(event)
                req = parse_validated(StartInspectionRequest, body)
                result = service.start_inspection(
                    tenant_id,
                    claim_id,
                    req,
                    actor_id=ctx.user_id,
                    ip_address=ip_address,
                    actor_role=str(ctx.role),
                )
                return success(result, request_id=request_id)

            # POST /v1/claims/{id}/evidence/{evidence_id}/confirm — the browser finished the upload
            if action == "evidence" and len(parts) == 6 and parts[5] == "confirm" and method == "POST":
                ctx.assert_role(*_UPLOAD_ROLES)
                result = service.confirm_evidence(tenant_id, claim_id, parts[4], ctx, ip_address=ip_address)
                return success(result, request_id=request_id)

            # PATCH /v1/claims/{id}/resolve
            if action == "resolve" and method == "PATCH":
                ctx.assert_role(*_RESOLVE_ROLES)
                body = _parse_body(event)
                req = parse_validated(ResolveClaimRequest, body)
                result = service.resolve_claim(
                    tenant_id,
                    claim_id,
                    req,
                    actor_id=ctx.user_id,
                    ctx=ctx,
                    request_id=request_id,
                    ip_address=ip_address,
                )
                return success(result, request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


# ---------------------------------------------------------------------------
# Upload / presigned URL route
# ---------------------------------------------------------------------------


def _upload_routes(
    event: dict[str, Any], parts: list[str], method: str, ctx: Any, request_id: str, ip_address: str | None
) -> dict[str, Any]:
    # POST /v1/uploads/presigned-url
    if len(parts) >= 3 and parts[2] == "presigned-url" and method == "POST":
        ctx.assert_role(*_UPLOAD_ROLES)
        body = _parse_body(event)
        claim_id = body.get("claim_id", "")
        filename = body.get("filename", "")
        content_type = body.get("content_type", "")
        if (
            not isinstance(claim_id, str)
            or not isinstance(filename, str)
            or not isinstance(content_type, str)
            or not claim_id.strip()
            or not filename.strip()
            or not content_type.strip()
        ):
            from shared.exceptions import BusinessRuleViolationError

            raise BusinessRuleViolationError(
                "claim_id, filename, and content_type are required strings",
                rule_id="MISSING_PRESIGNED_URL_FIELDS",
            )
        result = service.generate_presigned_url(
            ctx.tenant_id,
            claim_id,
            filename,
            content_type,
            ctx=ctx,
            size_bytes=body.get("size_bytes"),
        )
        return success(result, request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


# ---------------------------------------------------------------------------
# Missing item routes
# ---------------------------------------------------------------------------


_ITEM_READ_ROLES = (UserRole.NIGERIA_OFFICE_STAFF, UserRole.TENANT_ADMIN)
# The China office records the supply and loading check on a missing item (PRD FR-DC-005/006, audit UX-08), so it
# reads missing items and may update their investigation. It does not read seized items, and the service refuses it
# any compensation or any decision.
_MISSING_ITEM_READ_ROLES = (*_ITEM_READ_ROLES, UserRole.CHINA_OFFICE_STAFF)
_MISSING_ITEM_UPDATE_ROLES = (UserRole.NIGERIA_OFFICE_STAFF, UserRole.CHINA_OFFICE_STAFF)


def _compensation_amount(body: dict[str, Any]) -> Decimal | None:
    """Parse the optional ``refund_amount_ngn`` of a missing/seized item update.

    A non-numeric, non-finite or non-positive amount is a 422 here rather than a 500 from
    the refund_request CHECK constraint later.
    """
    raw_amount = body.get("refund_amount_ngn")
    if raw_amount is None or raw_amount == "":
        return None
    try:
        amount = Decimal(str(raw_amount))
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite() or amount <= 0:
        raise ValidationError(
            "refund_amount_ngn must be a positive number", field_errors={"refund_amount_ngn": "must be greater than 0"}
        )
    return amount


def _missing_item_routes(
    event: dict[str, Any], parts: list[str], method: str, ctx: Any, request_id: str, ip_address: str | None
) -> dict[str, Any]:
    tenant_id = ctx.tenant_id
    item_id = parts[3] if len(parts) > 3 else None

    if item_id is None:
        # GET /v1/claims/missing-items
        if method == "GET":
            ctx.assert_role(*_MISSING_ITEM_READ_ROLES)
            filters = {}
            if _qp(event, "container_id"):
                filters["container_id"] = _qp(event, "container_id")
            if _qp(event, "customer_id"):
                filters["customer_id"] = _qp(event, "customer_id")
            if _qp(event, "status"):
                filters["status"] = _qp(event, "status")
            cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
            page, next_cursor, has_more = service.list_missing_items(tenant_id, filters, limit, cursor)
            return paginated(page, next_cursor, has_more, request_id=request_id)

        # POST /v1/claims/missing-items
        if method == "POST":
            ctx.assert_role(*_STAFF_ROLES)
            body = _parse_body(event)
            req = parse_validated(LogMissingItemRequest, body)
            result = service.log_missing_item(tenant_id, req, actor_id=ctx.user_id, ctx=ctx, ip_address=ip_address)
            return created(
                result,
                location=f"/v1/claims/missing-items/{result['id']}",
                request_id=request_id,
            )
    else:
        # GET /v1/claims/missing-items/{id}
        if method == "GET":
            ctx.assert_role(*_MISSING_ITEM_READ_ROLES)
            result = service.get_missing_item(tenant_id, item_id)
            return success(result, request_id=request_id)

        # PATCH /v1/claims/missing-items/{id}
        if method == "PATCH":
            ctx.assert_role(*_MISSING_ITEM_UPDATE_ROLES)
            body = _parse_body(event)
            status = body.get("status", "")
            notes = body.get("notes")
            if not status:
                from shared.exceptions import BusinessRuleViolationError

                raise BusinessRuleViolationError("status is required", rule_id="MISSING_STATUS")
            if status not in MissingItemStatus:
                raise ValidationError(
                    f"status must be one of: {', '.join(MissingItemStatus)}", field_errors={"status": "invalid status"}
                )
            result = service.update_missing_item(
                tenant_id,
                item_id,
                status,
                notes,
                actor_id=ctx.user_id,
                ctx=ctx,
                refund_amount_ngn=_compensation_amount(body),
                ip_address=ip_address,
            )
            return success(result, request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


# ---------------------------------------------------------------------------
# Seized item routes
# ---------------------------------------------------------------------------


def _seized_item_routes(
    event: dict[str, Any], parts: list[str], method: str, ctx: Any, request_id: str, ip_address: str | None
) -> dict[str, Any]:
    tenant_id = ctx.tenant_id
    item_id = parts[3] if len(parts) > 3 else None

    if item_id is None:
        # GET /v1/claims/seized-items
        if method == "GET":
            ctx.assert_role(*_ITEM_READ_ROLES)
            filters = {}
            if _qp(event, "container_id"):
                filters["container_id"] = _qp(event, "container_id")
            if _qp(event, "customer_id"):
                filters["customer_id"] = _qp(event, "customer_id")
            if _qp(event, "status"):
                filters["status"] = _qp(event, "status")
            cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
            page, next_cursor, has_more = service.list_seized_items(tenant_id, filters, limit, cursor)
            return paginated(page, next_cursor, has_more, request_id=request_id)

        # POST /v1/claims/seized-items
        if method == "POST":
            ctx.assert_role(*_STAFF_ROLES)
            body = _parse_body(event)
            req = parse_validated(LogSeizedItemRequest, body)
            result = service.log_seized_item(tenant_id, req, actor_id=ctx.user_id, ctx=ctx, ip_address=ip_address)
            return created(
                result,
                location=f"/v1/claims/seized-items/{result['id']}",
                request_id=request_id,
            )
    else:
        # GET /v1/claims/seized-items/{id}
        if method == "GET":
            ctx.assert_role(*_ITEM_READ_ROLES)
            result = service.get_seized_item(tenant_id, item_id)
            return success(result, request_id=request_id)

        # PATCH /v1/claims/seized-items/{id}
        if method == "PATCH":
            ctx.assert_role(*_STAFF_ROLES)
            body = _parse_body(event)
            recovery_status = body.get("recovery_status") or body.get("status", "")
            notes = body.get("notes")
            if not recovery_status:
                from shared.exceptions import BusinessRuleViolationError

                raise BusinessRuleViolationError("recovery_status is required", rule_id="MISSING_STATUS")
            if recovery_status not in SeizedItemStatus:
                raise ValidationError(
                    f"recovery_status must be one of: {', '.join(SeizedItemStatus)}",
                    field_errors={"recovery_status": "invalid status"},
                )
            result = service.update_seized_item(
                tenant_id,
                item_id,
                recovery_status,
                notes,
                actor_id=ctx.user_id,
                ctx=ctx,
                refund_amount_ngn=_compensation_amount(body),
                ip_address=ip_address,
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
