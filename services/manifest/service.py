"""Business logic for the Manifest service.

Manifests are auto-created by the packing list approval flow (Task 08).
This service provides read access and the verification workflow.
"""

import logging
import uuid
from decimal import Decimal
from typing import Any

from shared import uploads
from shared.audit import log_audit
from shared.db import tenant_transaction
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError
from shared.providers import get_storage_provider

from . import repository as repo
from .models import ResolveDiscrepancyRequest, VerificationStatus, VerifyManifestRequest

logger = logging.getLogger(__name__)

# Items where actual weight diverges from dispatch weight by more than this
# fraction (5 %) OR by more than 0.1 kg are flagged as discrepancies.
_WEIGHT_DISCREPANCY_THRESHOLD_PCT = 0.05
_WEIGHT_DISCREPANCY_MIN_KG = 0.1

# S3-backed verification evidence (mirrors services/claims/service.py limits).
_URL_EXPIRY = 3600  # 1 hour


def _serialize_evidence(row: dict[str, Any]) -> dict[str, Any]:
    """Evidence row → wire shape with a short-lived presigned GET download URL."""
    download_url = get_storage_provider().presigned_get_url(row["file_key"], expires_in=_URL_EXPIRY)
    return {
        "id": str(row["id"]),
        "file_name": row["file_name"],
        "file_type": row["file_type"],
        "label": row.get("label"),
        "created_at": row.get("created_at"),
        "download_url": download_url,
    }


def _compute_weight_discrepancies(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return items where weight_actual_kg diverges meaningfully from weight_dispatch_kg."""
    discrepancies = []
    for item in items:
        dispatch = item.get("weight_dispatch_kg")
        actual = item.get("weight_actual_kg")
        if dispatch is None or actual is None:
            continue
        try:
            dispatch_f = float(dispatch)
            actual_f = float(actual)
        except (TypeError, ValueError):
            continue
        diff = abs(actual_f - dispatch_f)
        threshold = max(_WEIGHT_DISCREPANCY_MIN_KG, dispatch_f * _WEIGHT_DISCREPANCY_THRESHOLD_PCT)
        if diff > threshold:
            discrepancies.append(
                {
                    "item_id": item.get("id"),
                    "carton_tag": item.get("carton_tag"),
                    "tracking_code": item.get("tracking_code"),
                    "customer_id": item.get("customer_id"),
                    "weight_dispatch_kg": dispatch_f,
                    "weight_actual_kg": actual_f,
                    "difference_kg": round(actual_f - dispatch_f, 3),
                }
            )
    return discrepancies


def get_manifest(tenant_id: str, manifest_id: str) -> dict[str, Any]:
    """Fetch a manifest with per-customer summaries, weight discrepancies, and missing items."""
    manifest = repo.get_manifest_by_id(tenant_id, manifest_id)
    if not manifest:
        raise ResourceNotFoundError("manifest", manifest_id)
    customers = repo.get_customer_summaries(tenant_id, manifest_id)
    items = repo.get_items_with_weights_for_manifest(tenant_id, manifest_id)
    missing_items = repo.get_missing_items_for_manifest(tenant_id, manifest_id)
    evidence = repo.list_manifest_evidence(tenant_id, manifest_id)
    return {
        **manifest,
        "customers": customers,
        "weight_discrepancies": _compute_weight_discrepancies(items),
        "missing_items": [
            {
                "id": str(mi["id"]),
                "customer_id": str(mi["customer_id"]),
                "carton_tags": list(mi.get("carton_tags") or []),
                "description": mi.get("description"),
                "status": mi.get("status"),
            }
            for mi in missing_items
        ],
        "evidence": [_serialize_evidence(e) for e in evidence],
    }


def _is_valid_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return False
    return True


def get_manifest_customer(tenant_id: str, manifest_id: str, customer_id: str) -> dict[str, Any]:
    """Return one customer's combined approved packing lists and items for a manifest.

    Combines every approved packing list the customer holds in this container into a single
    itemized view so staff can inspect or print all items together rather than one packing
    list at a time.

    Raises:
        ResourceNotFoundError: If the manifest does not exist or the customer has no approved
            packing lists on this manifest.
    """
    if not _is_valid_uuid(manifest_id):
        raise ResourceNotFoundError("manifest", manifest_id)
    if not _is_valid_uuid(customer_id):
        raise ResourceNotFoundError("manifest_customer", customer_id)

    manifest = repo.get_manifest_by_id(tenant_id, manifest_id)
    if not manifest:
        raise ResourceNotFoundError("manifest", manifest_id)

    packing_lists = repo.get_customer_packing_lists_for_manifest(tenant_id, manifest_id, customer_id)
    if not packing_lists:
        raise ResourceNotFoundError("manifest_customer", customer_id)

    items = repo.get_customer_items_for_manifest(tenant_id, manifest_id, customer_id)
    missing_items = [
        {
            "id": str(mi["id"]),
            "customer_id": str(mi["customer_id"]),
            "carton_tags": list(mi.get("carton_tags") or []),
            "description": mi.get("description"),
            "status": mi.get("status"),
        }
        for mi in repo.get_missing_items_for_manifest(tenant_id, manifest_id)
        if str(mi.get("customer_id") or "") == str(customer_id)
    ]

    package_mix: dict[str, int] = {}
    total_cartons = 0
    total_cbm = Decimal("0")
    total_weight_kg = Decimal("0")
    for item in items:
        qty = int(item.get("quantity") or 1)
        unit = (item.get("package_unit") or "").strip() or "unspecified"
        package_mix[unit] = package_mix.get(unit, 0) + qty
        total_cartons += qty
        if item.get("cbm") is not None:
            total_cbm += Decimal(str(item["cbm"]))
        if item.get("weight_actual_kg") is not None:
            total_weight_kg += Decimal(str(item["weight_actual_kg"]))

    first = packing_lists[0]
    return {
        "manifest_id": str(manifest["id"]),
        "container_id": str(manifest["container_id"]),
        "container_number": manifest.get("container_number"),
        "container_status": manifest.get("container_status"),
        "verification_status": manifest.get("verification_status"),
        "customer_id": str(customer_id),
        "customer_name": first.get("customer_name"),
        "customer_phone": first.get("customer_phone"),
        "packing_list_count": len(packing_lists),
        "carton_count": total_cartons,
        "total_cbm": str(total_cbm),
        "total_weight_kg": str(total_weight_kg),
        "package_mix": package_mix or None,
        "packing_lists": [
            {
                "id": str(pl["id"]),
                "reference": pl.get("reference"),
                "supplier_name": pl.get("supplier_name"),
                "status": pl.get("status"),
                "carton_count": int(pl.get("carton_count") or 0),
                "total_cbm": str(pl.get("total_cbm") or 0),
                "total_weight_kg": str(pl.get("total_weight_kg") or 0),
                "created_at": pl.get("created_at"),
            }
            for pl in packing_lists
        ],
        "items": items,
        "missing_items": missing_items,
    }


def list_manifests(
    tenant_id: str,
    filters: dict[str, Any],
    limit: int,
    cursor: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], str | None, bool, int]:
    """Return a page of the tenant's manifests, and how many match in all."""
    page, next_cursor, has_more = repo.list_manifests(tenant_id, filters, limit, cursor)
    return page, next_cursor, has_more, repo.count_manifests(tenant_id, filters)


def get_manifest_stats(tenant_id: str) -> dict[str, int]:
    """Per-verification-status counts + overdue for the list stats row (§6.2, P2-4)."""
    return repo.get_manifest_stats(tenant_id)


def verify_manifest(
    tenant_id: str,
    manifest_id: str,
    req: VerifyManifestRequest,
    actor_id: str,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Verify a manifest or log discrepancies.

    Transitions:
      pending → verified            (all items accounted for)
      pending → discrepancies_found (missing/damaged items noted)

    For each discrepancy with type='missing', a missing_item record is created
    per carton_tag. Damaged items are noted in the discrepancy list but no
    record is created — damage claims are filed via a separate workflow.
    """
    manifest = repo.get_manifest_by_id(tenant_id, manifest_id)
    if not manifest:
        raise ResourceNotFoundError("manifest", manifest_id)

    if manifest.get("container_status") == "cancelled":
        raise BusinessRuleViolationError(
            "Cannot verify a manifest belonging to a cancelled container.",
            rule_id="CONTAINER_CANCELLED",
        )

    current_status = manifest["verification_status"]
    if current_status != "pending":
        raise BusinessRuleViolationError(
            f"Manifest verification_status is already '{current_status}' — only 'pending' manifests can be verified",
            rule_id="MANIFEST_ALREADY_VERIFIED",
        )

    if req.verification_status not in (VerificationStatus.verified, VerificationStatus.discrepancies_found):
        raise BusinessRuleViolationError(
            f"Invalid verification status '{req.verification_status}' — expected 'verified' or 'discrepancies_found'",
            rule_id="INVALID_VERIFICATION_STATUS",
        )

    if req.verification_status == VerificationStatus.discrepancies_found:
        if not req.discrepancies:
            raise BusinessRuleViolationError(
                "At least one discrepancy is required when reporting discrepancies_found.",
                rule_id="DISCREPANCIES_REQUIRED",
            )
        manifest_customers = repo.get_customer_summaries(tenant_id, manifest_id)
        if manifest_customers:
            valid_customer_ids = {str(c["customer_id"]) for c in manifest_customers if c.get("customer_id")}
            for discrepancy in req.discrepancies:
                if valid_customer_ids and str(discrepancy.customer_id) not in valid_customer_ids:
                    raise BusinessRuleViolationError(
                        f"Customer {discrepancy.customer_id} has no approved cargo on this manifest.",
                        rule_id="CUSTOMER_NOT_IN_MANIFEST",
                    )

    with tenant_transaction(tenant_id):
        if req.verification_status == VerificationStatus.verified:
            updated = repo.set_manifest_verified(
                tenant_id,
                manifest_id,
                actor_id,
                notes=None,
            )
        else:  # discrepancies_found
            updated = repo.set_manifest_discrepancies_found(tenant_id, manifest_id, actor_id)
            if updated is not None:
                for discrepancy in req.discrepancies or []:
                    if discrepancy.type != "missing":
                        # 'damaged' discrepancies are recorded in the request payload but
                        # do not create missing_item rows — damage claims filed separately.
                        continue
                    for carton_tag in list(dict.fromkeys(discrepancy.carton_tags)):
                        item = repo.get_item_by_carton_tag(
                            tenant_id,
                            carton_tag,
                            manifest_id=manifest_id,
                            customer_id=discrepancy.customer_id,
                        )
                        repo.create_missing_item(
                            tenant_id,
                            {
                                "tenant_id": tenant_id,
                                "manifest_id": manifest_id,
                                "customer_id": discrepancy.customer_id,
                                "packing_list_id": item["packing_list_id"] if item else None,
                                "carton_tag": carton_tag,
                                "carton_tags": [carton_tag],
                                "tracking_code": item["tracking_code"] if item else None,
                                "description": discrepancy.notes or f"Missing item \u2014 carton tag {carton_tag}",
                                "notes": discrepancy.notes,
                                "reported_by": actor_id,
                            },
                        )

        if updated is None:
            raise BusinessRuleViolationError(
                "Manifest is no longer in 'pending' status — verification aborted.",
                rule_id="MANIFEST_ALREADY_VERIFIED",
            )

    log_audit(
        tenant_id=tenant_id,
        entity_type="manifest",
        entity_id=manifest_id,
        action="STATUS_CHANGE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"verification_status": current_status},
        after_state={"verification_status": req.verification_status},
        ip_address=ip_address,
    )

    customers = repo.get_customer_summaries(tenant_id, manifest_id)
    items = repo.get_items_with_weights_for_manifest(tenant_id, manifest_id)
    return {**updated, "customers": customers, "weight_discrepancies": _compute_weight_discrepancies(items)}


def generate_evidence_upload(
    tenant_id: str,
    manifest_id: str,
    filename: str,
    content_type: str,
    actor_id: str,
    label: str | None = None,
    size_bytes: object = None,
) -> dict[str, Any]:
    """Presign an S3 POST for a manifest-verification photo/doc (§6.3).

    Mirrors the claims evidence flow: validates the content type, confirms the
    manifest belongs to the tenant, records an unconfirmed `manifest_evidence` row,
    and returns the presigned upload plus the resulting file_key. The browser uploads
    directly to storage, then calls `confirm_evidence`; until then the row is not
    listed. Tenant isolation comes from the `{tenant_id}/manifests/...` key prefix
    and the tenant-scoped manifest lookup.
    """
    uploads.EVIDENCE.check(content_type, size_bytes)

    manifest = repo.get_manifest_by_id(tenant_id, manifest_id)
    if not manifest:
        raise ResourceNotFoundError("manifest", manifest_id)

    upload = uploads.presign_upload(uploads.EVIDENCE, tenant_id, ("manifests", manifest_id), filename, content_type, size_bytes)
    file_key = upload.key
    filename = upload.filename

    evidence = repo.create_manifest_evidence(
        tenant_id,
        {
            "manifest_id": manifest_id,
            "file_key": file_key,
            "file_name": filename,
            "file_type": content_type,
            "file_size_bytes": None,
            "label": label,
            "uploaded_by": actor_id,
        },
    )

    return {
        **upload.as_response(),
        "evidence_id": str(evidence["id"]) if evidence else None,
        "file_key": file_key,
    }


def confirm_evidence(
    tenant_id: str,
    manifest_id: str,
    evidence_id: str,
    actor_id: str,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Confirm a verification photo/doc landed: check its stored size, then list it on the manifest.

    A file over the limit (possible on Azure, where the upload URL cannot bind the length) is deleted with its row.
    Confirming an already confirmed file returns it unchanged.

    Raises:
        ResourceNotFoundError: The manifest or the evidence row is not the tenant's.
        BusinessRuleViolationError: ``UPLOAD_NOT_FOUND`` or ``FILE_TOO_LARGE``.
    """
    if not repo.get_manifest_by_id(tenant_id, manifest_id):
        raise ResourceNotFoundError("manifest", manifest_id)
    evidence = repo.get_manifest_evidence(tenant_id, manifest_id, evidence_id)
    if not evidence:
        raise ResourceNotFoundError("manifest_evidence", evidence_id)
    if evidence.get("confirmed_at") is None:
        try:
            size = uploads.confirm_stored_upload(uploads.EVIDENCE, str(evidence["file_key"]))
        except BusinessRuleViolationError as exc:
            if exc.rule_id == "FILE_TOO_LARGE":
                logger.warning("Manifest evidence over the size limit deleted at confirmation (manifest_id=%s)", manifest_id)
                repo.delete_unconfirmed_manifest_evidence(tenant_id, manifest_id, evidence_id)
            raise
        evidence = repo.confirm_manifest_evidence(tenant_id, manifest_id, evidence_id, size) or evidence
        log_audit(
            tenant_id=tenant_id,
            entity_type="manifest_evidence",
            entity_id=evidence_id,
            action="CREATE",
            actor_id=actor_id,
            actor_role=str(ctx.role),
            after_state={"manifest_id": manifest_id, "file_type": evidence["file_type"], "file_size_bytes": size},
            ip_address=ip_address,
        )
    return _serialize_evidence(evidence)


def revoke_verification(
    tenant_id: str,
    manifest_id: str,
    actor_id: str,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Revert a verified manifest back to pending.

    Transition: verified → pending.
    Clears verified_by and verified_at so the manifest can be re-verified.
    Only allowed while the manifest is still in 'verified' status — once
    downstream processes (release notes, customs) have consumed it, revocation
    should be blocked at the business process level, not here.
    """
    manifest = repo.get_manifest_by_id(tenant_id, manifest_id)
    if not manifest:
        raise ResourceNotFoundError("manifest", manifest_id)

    current_status = manifest["verification_status"]
    if current_status != "verified":
        raise BusinessRuleViolationError(
            f"Manifest is '{current_status}' — only 'verified' manifests can have their verification revoked",
            rule_id="MANIFEST_NOT_VERIFIED",
        )

    container_status = manifest.get("container_status")
    if container_status and container_status != "loading":
        raise BusinessRuleViolationError(
            f"Cannot revoke verification — the container is already '{container_status}'. "
            "Verification can only be revoked while the container is still in 'loading' status.",
            rule_id="CONTAINER_ALREADY_ADVANCED",
        )

    updated = repo.revoke_manifest_verification(tenant_id, manifest_id)
    if updated is None:
        raise BusinessRuleViolationError(
            "Manifest is no longer in 'verified' status.",
            rule_id="MANIFEST_NOT_VERIFIED",
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="manifest",
        entity_id=manifest_id,
        action="STATUS_CHANGE",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"verification_status": "verified"},
        after_state={"verification_status": "pending"},
        ip_address=ip_address,
    )

    customers = repo.get_customer_summaries(tenant_id, manifest_id)
    items = repo.get_items_with_weights_for_manifest(tenant_id, manifest_id)
    return {**updated, "customers": customers, "weight_discrepancies": _compute_weight_discrepancies(items)}


def resolve_discrepancy(
    tenant_id: str,
    manifest_id: str,
    req: ResolveDiscrepancyRequest,
    actor_id: str,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Close out a discrepancies_found manifest after staff resolution.

    Transitions: discrepancies_found → resolved.
    Guards: manifest must be in discrepancies_found state.
    """
    manifest = repo.get_manifest_by_id(tenant_id, manifest_id)
    if not manifest:
        raise ResourceNotFoundError("manifest", manifest_id)

    current_status = manifest["verification_status"]
    if current_status != "discrepancies_found":
        raise BusinessRuleViolationError(
            f"Manifest is '{current_status}' — only 'discrepancies_found' manifests can be resolved",
            rule_id="MANIFEST_NOT_DISCREPANCIES_FOUND",
        )

    updated = repo.resolve_manifest_discrepancy(
        tenant_id,
        manifest_id,
        resolved_by=actor_id,
        resolution_notes=req.resolution_notes,
        final_counts=req.final_counts,
    )
    if updated is None:
        raise BusinessRuleViolationError(
            "Manifest is no longer in 'discrepancies_found' status.",
            rule_id="MANIFEST_NOT_DISCREPANCIES_FOUND",
        )

    log_audit(
        tenant_id=tenant_id,
        entity_type="manifest",
        entity_id=manifest_id,
        action="DISCREPANCY_RESOLVED",
        actor_id=actor_id,
        actor_role=str(ctx.role),
        before_state={"verification_status": current_status},
        after_state={"verification_status": "resolved", "resolution_notes": req.resolution_notes},
        ip_address=ip_address,
    )

    customers = repo.get_customer_summaries(tenant_id, manifest_id)
    return {**updated, "customers": customers}
