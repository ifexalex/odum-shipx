"""Duplicate customer merge with dry-run preview and atomic execution (Phase 3, TC-11).

Reassigns every child record referencing ``customer(id)`` from the duplicate
(``source_customer_id``) to the surviving record (``target_customer_id``) inside
a single tenant-scoped transaction, transfers or revokes duplicate portal-only
logins (never touching a staff/admin login), backfills blank contact details on
the target, archives the merged source record, and writes an audit row.
"""

from __future__ import annotations

import logging
from typing import Any

from shared.audit import log_audit
from shared.db import execute_with_tenant, tenant_transaction
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError

from . import repository as repo
from .users import _revoke_login

logger = logging.getLogger(__name__)

# Every table with a `customer_id REFERENCES customer(id)` FK (verified against migrations/), except
# customer_contact_change (migration 111), whose rows are deleted rather than moved.
_CUSTOMER_CHILD_TABLES: tuple[str, ...] = (
    "packing_list",
    "billing",
    "cbm_dispute",
    "damage_claim",
    "missing_item",
    "seized_item",
    "release_note",
    "pickup_record",
    "refund_request",
    "storage_fee_log",
    "carryover_ledger",
    "customer_invite",
    "payment_claim",
    "dva_unapplied_receipt",
    "credit_release_request",
    "customer_note",
)


def _portal_login_plan(
    tenant_id: str,
    source: dict[str, Any],
    target: dict[str, Any],
) -> tuple[str, dict[str, Any] | None]:
    """Decide how portal logins behave during merge. Never revokes a staff/admin login."""
    src_uid = source.get("user_id")
    tgt_uid = target.get("user_id")
    if not src_uid:
        return ("keep_target" if tgt_uid else "none"), None
    if not tgt_uid:
        return "transfer_source_login", None
    if str(src_uid) == str(tgt_uid):
        return "keep_target", None

    # Both have distinct logins — deactivate source login only if it is customer-only.
    src_login = repo.get_user_by_id(tenant_id, str(src_uid))
    if src_login is not None:
        raw_roles = src_login.get("roles") or ([src_login.get("role")] if src_login.get("role") else [])
        roles = {str(r) for r in raw_roles if r}
        if roles - {"customer"}:
            return "unlink_staff_login_keep_target", None
        return "deactivate_source_login", src_login
    return "keep_target", None


def _count_source_records(tenant_id: str, source_id: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for tbl in _CUSTOMER_CHILD_TABLES:
        rows = execute_with_tenant(
            tenant_id,
            f"SELECT COUNT(*) AS cnt FROM {tbl} WHERE tenant_id = %s AND customer_id = %s",
            (tenant_id, source_id),
        )
        counts[tbl] = int((rows[0] if rows else {}).get("cnt") or 0)
    return counts


def _backfill_fields(source: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """Identify contact fields blank on target that can be filled from source."""
    updates: dict[str, Any] = {}
    for field in ("email", "phone", "whatsapp", "address"):
        if not (target.get(field) or "").strip() and (source.get(field) or "").strip():
            updates[field] = source[field]
    return updates


def merge_customers(
    tenant_id: str,
    source_customer_id: str,
    target_customer_id: str,
    *,
    dry_run: bool = False,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Preview (``dry_run=True``) or execute (``dry_run=False``) a duplicate customer merge."""
    if source_customer_id == target_customer_id:
        raise BusinessRuleViolationError(
            "Source and target customers must be different records.",
            rule_id="MERGE_SAME_CUSTOMER",
        )

    source = repo.get_customer_by_id(tenant_id, source_customer_id)
    if not source:
        raise ResourceNotFoundError("customer", source_customer_id)
    target = repo.get_customer_by_id(tenant_id, target_customer_id)
    if not target:
        raise ResourceNotFoundError("customer", target_customer_id)

    if source.get("anonymised_at"):
        raise BusinessRuleViolationError("Source customer is already archived or anonymised.", rule_id="SOURCE_ANONYMISED")
    if target.get("anonymised_at"):
        raise BusinessRuleViolationError("Cannot merge into an archived or anonymised customer.", rule_id="TARGET_ANONYMISED")

    counts = _count_source_records(tenant_id, source_customer_id)
    login_action, login_to_revoke = _portal_login_plan(tenant_id, source, target)
    backfill = _backfill_fields(source, target)

    if dry_run:
        return {
            "dry_run": True,
            "source_customer": {
                "id": str(source["id"]),
                "name": source.get("name"),
                "phone": source.get("phone"),
                "email": source.get("email"),
            },
            "target_customer": {
                "id": str(target["id"]),
                "name": target.get("name"),
                "phone": target.get("phone"),
                "email": target.get("email"),
            },
            "moved_counts": counts,
            "total_moved": sum(counts.values()),
            "portal_login_action": login_action,
            "backfill_fields": sorted(backfill.keys()),
        }

    moved_counts: dict[str, int] = {}
    with tenant_transaction(tenant_id) as cur:
        # 1. Reassign all child tables
        for tbl in _CUSTOMER_CHILD_TABLES:
            cur.execute(
                f"UPDATE {tbl} SET customer_id = %(target)s WHERE tenant_id = %(tid)s AND customer_id = %(source)s RETURNING 1",
                {"tid": tenant_id, "source": source_customer_id, "target": target_customer_id},
            )
            moved_counts[tbl] = len(cur.fetchall())

        # The duplicate's number changes (CU-22) are not carried over: a pending code belongs to the login that asked
        # for it, and every row holds a phone number the anonymised duplicate must not keep.
        cur.execute(
            "DELETE FROM customer_contact_change WHERE tenant_id = %(tid)s AND customer_id = %(source)s RETURNING id",
            {"tid": tenant_id, "source": source_customer_id},
        )
        cur.fetchall()

        # 2. Handle portal login transfer & contact backfill on target
        target_sets: list[str] = []
        target_params: dict[str, Any] = {"tid": tenant_id, "target": target_customer_id}
        for field, val in backfill.items():
            target_sets.append(f"{field} = %({field})s")
            target_params[field] = val
        if login_action == "transfer_source_login":
            # Detach from source first to avoid any unique user_id conflict
            cur.execute(
                "UPDATE customer SET user_id = NULL, updated_at = NOW() "
                "WHERE tenant_id = %(tid)s AND id = %(source)s RETURNING id",
                {"tid": tenant_id, "source": source_customer_id},
            )
            target_sets.append("user_id = %(user_id)s")
            target_params["user_id"] = str(source["user_id"])

        if target_sets:
            cur.execute(
                f"UPDATE customer SET {', '.join(target_sets)}, updated_at = NOW() "
                "WHERE tenant_id = %(tid)s AND id = %(target)s RETURNING *",
                target_params,
            )

        # 3. Archive/anonymise duplicate source record so it cannot be billed or selected again
        merged_label = f"Merged into {target.get('name') or target_customer_id}"[:255]
        cur.execute(
            """
            UPDATE customer
            SET name = %(merged_label)s,
                email = NULL,
                phone = NULL,
                whatsapp = NULL,
                address = NULL,
                user_id = NULL,
                contract_details = %(note)s,
                anonymised_at = NOW(),
                updated_at = NOW()
            WHERE tenant_id = %(tid)s AND id = %(source)s
            RETURNING id
            """,
            {
                "tid": tenant_id,
                "source": source_customer_id,
                "merged_label": merged_label,
                "note": f"Merged into customer {target_customer_id}",
            },
        )

    # Revoke duplicate customer-only portal login outside the DB transaction (calls IdP)
    if (
        login_action == "deactivate_source_login"
        and login_to_revoke is not None
        and login_to_revoke.get("status") != "deactivated"
    ):
        try:
            _revoke_login(tenant_id, login_to_revoke)
        except Exception as exc:
            logger.warning("Could not revoke duplicate portal login %s after customer merge: %s", login_to_revoke.get("id"), exc)

    log_audit(
        tenant_id=tenant_id,
        entity_type="customer",
        entity_id=target_customer_id,
        action="MERGE",
        actor_id=actor_id,
        actor_role="tenant_admin",
        before_state={"source_customer_id": source_customer_id, "target_customer_id": target_customer_id},
        after_state={
            "source_customer_id": source_customer_id,
            "target_customer_id": target_customer_id,
            "moved_counts": {k: v for k, v in moved_counts.items() if v > 0},
            "total_moved": sum(moved_counts.values()),
            "portal_login_action": login_action,
            "backfill_fields": sorted(backfill.keys()),
        },
        ip_address=ip_address,
    )

    updated_target = repo.get_customer_by_id(tenant_id, target_customer_id) or target
    return {
        "dry_run": False,
        "source_customer_id": source_customer_id,
        "target_customer_id": target_customer_id,
        "moved_counts": moved_counts,
        "total_moved": sum(moved_counts.values()),
        "portal_login_action": login_action,
        "backfill_fields": sorted(backfill.keys()),
        "target_customer": updated_target,
    }
