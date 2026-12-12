"""Pydantic models for the Payment Release service."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class ReleaseNoteStatus(StrEnum):
    active = "active"
    picked_up = "picked_up"
    expired = "expired"
    cancelled = "cancelled"


class DelegateIdType(StrEnum):
    national_id = "national_id"
    drivers_license = "drivers_license"
    passport = "passport"


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class ConfirmPaymentRequest(BaseModel):
    amount_ngn: Decimal = Field(gt=Decimal("0"), allow_inf_nan=False)
    payment_method: str | None = None
    payment_reference: str | None = None
    payer_name: str | None = None
    payer_address: str | None = None
    bank_name: str | None = None
    cheque_number: str | None = None
    warehouse_id: str | None = None
    physical_receipt_number: str | None = None


class VerifyOnlinePaymentRequest(BaseModel):
    """Reconciles a Paystack payment directly against Paystack's own API —
    see services/payment_release/service.py::confirm_online_payment for why
    this exists (the webhook alone is not reliable enough, and can never
    reach a local dev URL at all)."""

    reference: str = Field(min_length=1)


class RejectPaymentClaimRequest(BaseModel):
    reason: str = Field(min_length=1)


class GenerateReleaseNoteRequest(BaseModel):
    billing_id: str
    carton_tags: list[str] = Field(default_factory=list)
    packages_released: int | None = Field(default=None, gt=0)
    package_unit: str | None = None
    release_with_outstanding: bool = False
    approval_notes: str | None = None
    warehouse_id: str | None = None
    physical_document_number: str | None = None
    credit_granted_by_name: str | None = None
    due_date: date | None = None
    packing_list_invoice_numbers: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _require_carton_tags_or_package_count(self) -> "GenerateReleaseNoteRequest":
        """Either carton_tags (per-carton, existing flow) or packages_released +
        package_unit (count-based, new flow) must be supplied — never neither.
        Both may be supplied (count-based releases against bulk-quantity
        manifest data, 7.41, that also happen to carry tags).
        """
        if not self.carton_tags and self.packages_released is None:
            raise ValueError("Either carton_tags or packages_released is required")
        if self.packages_released is not None and not self.package_unit:
            raise ValueError("package_unit is required when packages_released is supplied")
        return self


class RecordPickupRequest(BaseModel):
    cartons_released: int = Field(gt=0)
    carton_tags_picked: list[str] = Field(default_factory=list)
    is_delegate: bool = False
    collected_by_name: str | None = None
    delegate_name: str | None = None
    delegate_phone: str | None = None
    delegate_id_type: DelegateIdType | None = None
    delegate_id_number: str | None = None
    warehouse_id: str | None = None
    customer_service_officer_id: str | None = None
    accounting_officer_id: str | None = None
    warehouse_attendant_id: str | None = None
    notes: str | None = None
    # The code the customer was sent (audit UX-09). Required, and checked, only for a release note that carries one.
    pickup_code: str | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def _require_collector_name_for_non_delegate(self) -> "RecordPickupRequest":
        """Bug fix regression guard: when the customer collects in person
        (not via a delegate), collected_by_name must be supplied — previously
        nothing captured a collector name at all on the non-delegate path.
        """
        if not self.is_delegate and not self.collected_by_name:
            raise ValueError("collected_by_name is required when is_delegate is false")
        return self


class SplitReleaseNoteRequest(BaseModel):
    carton_tags: list[str] = Field(min_length=1)
    notes: str | None = None


class StorageOverrideRequest(BaseModel):
    """POST /v1/release-notes/{id}/storage-override: why the goods may go with storage fees unpaid (JD-4)."""

    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("reason must not be blank")
        return stripped


class CreateWarehouseRequest(BaseModel):
    """A branch/office letterhead — the paper form this mirrors lists ~9 of
    these for one company; every tenant needs to be able to add its own,
    not just the single default migration 041 backfills."""

    name: str = Field(min_length=1, max_length=120)
    address: str | None = None
    city: str | None = None
    state: str | None = None
    # Destination country for this branch. Defaults to the platform's primary
    # market; it anchors the state/province picker (migration 057).
    country: str | None = Field(default=None, max_length=100)
    phone: str | None = None
    # Promote this warehouse to the tenant's default as part of creating it.
    # The first warehouse becomes the default regardless (nothing else sets it,
    # and a tenant with no default cannot generate a release note); this lets a
    # later one be promoted in the same action instead of requiring a separate
    # "Set default" click the operator has to go and find.
    is_default: bool = False


class CreateCreditReleaseRequest(BaseModel):
    """POST /v1/release-notes/credit-requests — staff request for admin credit release approval (TC-03, D2)."""

    billing_id: str
    carton_tags: list[str] = Field(default_factory=list)
    packages_released: int | None = Field(default=None, gt=0)
    package_unit: str | None = None
    warehouse_id: str | None = None
    physical_document_number: str | None = None
    packing_list_invoice_numbers: list[str] = Field(default_factory=list)
    due_date: date | None = None
    reason: str = Field(min_length=3, max_length=1000)

    @model_validator(mode="after")
    def _require_tags_or_packages(self) -> "CreateCreditReleaseRequest":
        if not self.carton_tags and self.packages_released is None:
            raise ValueError("Either carton_tags or packages_released is required")
        if self.packages_released is not None and not self.package_unit:
            raise ValueError("package_unit is required when packages_released is supplied")
        return self


class DecideCreditReleaseRequest(BaseModel):
    """POST /v1/release-notes/credit-requests/{id}/{approve|reject}."""

    decision_notes: str | None = Field(default=None, max_length=1000)


class UpdateWarehouseRequest(BaseModel):
    """Partial edit of a warehouse's letterhead fields. Every field is optional;
    only those sent are patched (service uses exclude_unset). is_default is not
    editable here — promoting a default is the dedicated set-default route."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    address: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = Field(default=None, max_length=100)
    phone: str | None = None
    # Reactivating a retired warehouse. Deactivating goes through the dedicated
    # DELETE/deactivate path instead, which enforces the default-warehouse and
    # last-active guards that a bare PATCH would bypass.
    is_active: bool | None = None


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class PaymentConfirmationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    payment_id: str
    billing_id: str
    amount_ngn: Decimal
    new_payment_status: str
    outstanding_ngn: Decimal
    release_note_available: bool = False
    confirmed_at: datetime
    receipt_number: str | None = None


class ReleaseNoteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    reference_number: str
    customer_name: str | None = None
    container_number: str | None = None
    carton_count: int
    total_cartons_for_customer: int
    is_partial_release: bool = False
    carton_tags: list[str] = Field(default_factory=list)
    packages_released: int | None = None
    package_unit: str | None = None
    packages_balance: int | None = None
    payment_status: str
    status: ReleaseNoteStatus
    authorized_at: datetime
    warehouse_address: str | None = None
    warehouse_name: str | None = None
    warehouse_phone: str | None = None
    is_on_credit: bool = False
    credit_granted_by_name: str | None = None
    receipt_number: str | None = None
    physical_document_number: str | None = None
    packing_list_invoice_numbers: list[str] = Field(default_factory=list)
    amount_paid_ngn: Decimal | None = None
    balance_ngn: Decimal | None = None
    total_ngn: Decimal | None = None
    debt_due_date: date | None = None


class PickupRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    release_note_id: str
    release_note_status: ReleaseNoteStatus
    pickup_record_id: str
    pickup_date: date
    pickup_time: str | None = None
    attendant_name: str | None = None
    customer_service_officer_name: str | None = None
    accounting_officer_name: str | None = None
    collected_by_name: str | None = None
    delegate_phone: str | None = None
    remaining_cartons: int = 0
    shipment_status: str | None = None


class WarehouseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    address: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = None
    phone: str | None = None
    is_default: bool = False


class DvaQuoteRequest(BaseModel):
    """Request a Dedicated Virtual Account transfer quote for 1..20 invoices."""

    billing_ids: list[str] = Field(..., min_length=1, max_length=20)

    @field_validator("billing_ids")
    @classmethod
    def check_uuids(cls, v: list[str]) -> list[str]:
        seen: list[str] = []
        for raw in v:
            parsed = str(uuid.UUID(str(raw).strip()))
            if parsed not in seen:
                seen.append(parsed)
        return seen


class AllocateUnappliedReceiptRequest(BaseModel):
    """Allocate an open unapplied DVA receipt to a specific invoice belonging to the same customer."""

    billing_id: str = Field(..., min_length=1, max_length=64)
    notes: str | None = Field(None, max_length=1000)

    @field_validator("billing_id")
    @classmethod
    def check_billing_uuid(cls, v: str) -> str:
        return str(uuid.UUID(str(v).strip()))


class RefundUnappliedReceiptRequest(BaseModel):
    """Convert an open unapplied DVA receipt into a customer-choice overpayment refund request."""

    notes: str | None = Field(None, max_length=1000)


class DismissUnappliedReceiptRequest(BaseModel):
    """Dismiss an open unapplied DVA receipt (finance_manager / tenant_admin only)."""

    reason: str = Field(..., min_length=5, max_length=1000)

    @field_validator("reason")
    @classmethod
    def strip_reason(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 5:
            raise ValueError("Reason must be at least 5 characters")
        return cleaned


class CreatePaymentReversalRequest(BaseModel):
    """Request an audited reversal of a previously recorded positive payment."""

    reason: str = Field(..., min_length=5, max_length=1000)

    @field_validator("reason")
    @classmethod
    def strip_reason(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 5:
            raise ValueError("Reason must be at least 5 characters")
        return cleaned


class RejectPaymentReversalRequest(BaseModel):
    """Reject a pending payment reversal request with a mandatory reason."""

    rejection_reason: str = Field(..., min_length=5, max_length=1000)

    @field_validator("rejection_reason")
    @classmethod
    def strip_rejection_reason(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 5:
            raise ValueError("Rejection reason must be at least 5 characters")
        return cleaned
