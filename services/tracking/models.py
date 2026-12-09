"""Pydantic models for the Tracking service."""

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class TrackingStage(StrEnum):
    received_china = "received_china"
    packed = "packed"
    in_transit = "in_transit"
    arrived_nigeria = "arrived_nigeria"
    customs_clearance = "customs_clearance"
    cleared = "cleared"
    ready_for_pickup = "ready_for_pickup"
    picked_up = "picked_up"


# The stages public tracking reports, in the order a shipment passes through them (journey audit CU-07). The
# tracking page's stepper uses the same list (`PUBLIC_STAGE_ORDER` in frontend/src/api/customer.ts), and a test keeps
# the two equal. `packed` is not here: no container status maps to it, so no shipment ever reports it.
PUBLIC_TRACKING_STAGES: tuple[TrackingStage, ...] = (
    TrackingStage.received_china,
    TrackingStage.in_transit,
    TrackingStage.arrived_nigeria,
    TrackingStage.customs_clearance,
    TrackingStage.cleared,
    TrackingStage.ready_for_pickup,
    TrackingStage.picked_up,
)


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class UpdateShipmentStatusRequest(BaseModel):
    stage: TrackingStage
    notes: str | None = None


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class StageEvent(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    stage: TrackingStage
    occurred_at: datetime
    notes: str | None = None


class EstimatedStage(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    stage: TrackingStage
    estimated: date


class TrackingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tracking_code: str
    current_stage: TrackingStage
    company_name: str | None = None
    # The tenant's brand colour (#rrggbb) for the public tracking page, or None (FD-28).
    brand_color: str | None = None
    stage_history: list[StageEvent] = Field(default_factory=list)
    estimated_stages: list[EstimatedStage] | None = None
