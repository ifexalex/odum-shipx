"""Which packing lists a customer may see (journey audit CU-12, owner decision JD-6 A, 2026-12-09).

A customer sees their approved packing lists, and the ones waiting for approval (shown as "Being checked").
Drafts are still being written by staff, and a rejected list is being corrected, so both stay hidden until they
come back for approval.

Every customer-facing read of a packing list applies this one rule: the list and detail routes, search, and the
packing list's documents (PDF, image).
"""

CUSTOMER_VISIBLE_STATUSES: tuple[str, ...] = ("pending_approval", "approved")


def customer_can_see(status: object) -> bool:
    """Whether a customer may see a packing list in this status."""
    return status in CUSTOMER_VISIBLE_STATUSES
