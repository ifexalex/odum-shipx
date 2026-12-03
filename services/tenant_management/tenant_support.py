"""Internal notes and contacts on a tenant (platform audit Phase 2b, C-10): the Tenant 360 Support tab.

Notes are what platform staff need to remember about a tenant; the tenant never sees them (RLS ``platform_only``).
Anyone with the support permission can add a note and pin or unpin one; only its author or a platform owner can
change its text or delete it. Contacts are the people platform staff deal with at the tenant, each with a role; at
most one is primary, and marking one primary unmarks the other in the same transaction.

Audit rows record ids, roles and which fields changed, never a note's text or a contact's name, email or phone.
"""

from typing import Any

import psycopg2.errors

from shared.db import execute_with_tenant, execute_write_with_tenant, tenant_transaction
from shared.exceptions import InsufficientPermissionsError, ResourceNotFoundError, ValidationError
from shared.platform_audit import PlatformAuditAction
from shared.platform_roles import PlatformRole
from shared.tenant_context import PLATFORM_TENANT_ID

from . import repository as repo
from .models import (
    CreateTenantContactRequest,
    CreateTenantNoteRequest,
    UpdateTenantContactRequest,
    UpdateTenantNoteRequest,
)

_NOTE_SELECT = """
    SELECT n.id, n.tenant_id, n.body, n.pinned, n.author_id, n.created_at, n.updated_at, pu.name AS author_name
    FROM tenant_note n
    LEFT JOIN platform_user pu ON pu.id = n.author_id
"""

_CONTACT_COLUMNS = ("name", "role", "email", "phone", "is_primary", "notes")


def _require_tenant(tenant_id: str) -> dict[str, Any]:
    tenant = repo.get_tenant_by_id(tenant_id)
    if tenant is None:
        raise ResourceNotFoundError("tenant", tenant_id)
    return tenant


def _audit(action: PlatformAuditAction, ctx: Any, tenant_id: str, details: dict[str, Any], ip_address: str | None) -> None:
    # Raises: a note or contact change without its audit row is not allowed to stand (it runs inside the transaction).
    repo.insert_platform_audit(
        action=action, actor_id=ctx.user_id, target_tenant_id=tenant_id, details=details, ip_address=ip_address
    )


# ---------------------------------------------------------------------------
# Notes
# ---------------------------------------------------------------------------


def _public_note(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "body": row["body"],
        "pinned": bool(row["pinned"]),
        "author_id": str(row["author_id"]) if row.get("author_id") else None,
        "author_name": row.get("author_name"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_notes(tenant_id: str) -> list[dict[str, Any]]:
    """The tenant's notes, pinned first, then newest first."""
    _require_tenant(tenant_id)
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"{_NOTE_SELECT} WHERE n.tenant_id = %(tenant_id)s ORDER BY n.pinned DESC, n.created_at DESC LIMIT 200",
        {"tenant_id": tenant_id},
    )
    return [_public_note(r) for r in rows]


def add_note(tenant_id: str, req: CreateTenantNoteRequest, ctx: Any, ip_address: str | None = None) -> dict[str, Any]:
    """Add a note written by the caller."""
    _require_tenant(tenant_id)
    with tenant_transaction(PLATFORM_TENANT_ID):
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            INSERT INTO tenant_note (tenant_id, body, pinned, author_id)
            VALUES (%(tenant_id)s, %(body)s, %(pinned)s, %(author_id)s)
            RETURNING *
            """,
            {"tenant_id": tenant_id, "body": req.body, "pinned": req.pinned, "author_id": ctx.platform_user_id},
        )
        if row is None:
            raise RuntimeError("tenant_note insert returned no row")
        _audit(
            PlatformAuditAction.TENANT_NOTE_ADDED,
            ctx,
            tenant_id,
            {"note_id": str(row["id"]), "pinned": req.pinned, "length": len(req.body)},
            ip_address,
        )
    return _get_note(tenant_id, str(row["id"]))


def update_note(
    tenant_id: str, note_id: str, req: UpdateTenantNoteRequest, ctx: Any, ip_address: str | None = None
) -> dict[str, Any]:
    """Change a note's text (author or owner only) and/or its pin (anyone with the support permission)."""
    note = _get_note(tenant_id, note_id)
    if req.body is not None and not _may_edit(note, ctx):
        raise InsufficientPermissionsError("Only the note's author or a platform owner can change its text.")
    with tenant_transaction(PLATFORM_TENANT_ID):
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            UPDATE tenant_note
            SET body = COALESCE(%(body)s, body), pinned = COALESCE(%(pinned)s, pinned), updated_at = NOW()
            WHERE id = %(id)s AND tenant_id = %(tenant_id)s
            RETURNING id
            """,
            {"id": note_id, "tenant_id": tenant_id, "body": req.body, "pinned": req.pinned},
        )
        if row is None:
            raise ResourceNotFoundError("note", note_id)
        changed = [f for f in ("body", "pinned") if getattr(req, f) is not None]
        _audit(PlatformAuditAction.TENANT_NOTE_UPDATED, ctx, tenant_id, {"note_id": note_id, "fields": changed}, ip_address)
    return _get_note(tenant_id, note_id)


def delete_note(tenant_id: str, note_id: str, ctx: Any, ip_address: str | None = None) -> dict[str, Any]:
    """Delete a note (author or owner only)."""
    note = _get_note(tenant_id, note_id)
    if not _may_edit(note, ctx):
        raise InsufficientPermissionsError("Only the note's author or a platform owner can delete it.")
    with tenant_transaction(PLATFORM_TENANT_ID):
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            "DELETE FROM tenant_note WHERE id = %(id)s AND tenant_id = %(tenant_id)s RETURNING id",
            {"id": note_id, "tenant_id": tenant_id},
        )
        if row is None:
            raise ResourceNotFoundError("note", note_id)
        _audit(PlatformAuditAction.TENANT_NOTE_DELETED, ctx, tenant_id, {"note_id": note_id}, ip_address)
    return {"id": note_id, "deleted": True}


def _get_note(tenant_id: str, note_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"{_NOTE_SELECT} WHERE n.id = %(id)s AND n.tenant_id = %(tenant_id)s",
        {"id": note_id, "tenant_id": tenant_id},
    )
    if not rows:
        raise ResourceNotFoundError("note", note_id)
    return _public_note(rows[0])


def _may_edit(note: dict[str, Any], ctx: Any) -> bool:
    is_author: bool = note["author_id"] is not None and note["author_id"] == ctx.platform_user_id
    is_owner: bool = ctx.platform_role == PlatformRole.OWNER
    return is_author or is_owner


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------


def _public_contact(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "role": row["role"],
        "email": row.get("email"),
        "phone": row.get("phone"),
        "is_primary": bool(row["is_primary"]),
        "notes": row.get("notes"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_contacts(tenant_id: str) -> list[dict[str, Any]]:
    """The tenant's contacts, primary first, then by name."""
    _require_tenant(tenant_id)
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT * FROM tenant_contact WHERE tenant_id = %(tenant_id)s ORDER BY is_primary DESC, lower(name) LIMIT 200",
        {"tenant_id": tenant_id},
    )
    return [_public_contact(r) for r in rows]


def add_contact(tenant_id: str, req: CreateTenantContactRequest, ctx: Any, ip_address: str | None = None) -> dict[str, Any]:
    """Add a contact; marking it primary unmarks the previous primary contact."""
    _require_tenant(tenant_id)
    with tenant_transaction(PLATFORM_TENANT_ID):
        if req.is_primary:
            _unmark_primary(tenant_id)
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            INSERT INTO tenant_contact (tenant_id, name, role, email, phone, is_primary, notes, created_by)
            VALUES (%(tenant_id)s, %(name)s, %(role)s, %(email)s, %(phone)s, %(is_primary)s, %(notes)s, %(by)s)
            RETURNING *
            """,
            {
                "tenant_id": tenant_id,
                "name": req.name,
                "role": str(req.role),
                "email": req.email,
                "phone": req.phone,
                "is_primary": req.is_primary,
                "notes": req.notes,
                "by": ctx.platform_user_id,
            },
        )
        if row is None:
            raise RuntimeError("tenant_contact insert returned no row")
        _audit(
            PlatformAuditAction.TENANT_CONTACT_ADDED,
            ctx,
            tenant_id,
            {"contact_id": str(row["id"]), "role": row["role"], "is_primary": bool(row["is_primary"])},
            ip_address,
        )
    return _public_contact(row)


def update_contact(
    tenant_id: str, contact_id: str, req: UpdateTenantContactRequest, ctx: Any, ip_address: str | None = None
) -> dict[str, Any]:
    """Change the fields sent; an email or phone sent empty is cleared, as long as the contact keeps one of the two.

    Raises:
        ValidationError: The change would leave the contact with neither an email nor a phone number.
    """
    changes = {k: v for k, v in req.model_dump(exclude_unset=True).items() if k in _CONTACT_COLUMNS}
    if "role" in changes and changes["role"] is not None:
        changes["role"] = str(changes["role"])
    for required in ("name", "role", "is_primary"):
        if required in changes and changes[required] is None:
            raise ValidationError(f"{required} cannot be empty", field_errors={required: "Required"})
    set_clause = ", ".join(f"{column} = %({column})s" for column in changes)  # columns from _CONTACT_COLUMNS only
    try:
        with tenant_transaction(PLATFORM_TENANT_ID):
            if changes.get("is_primary"):
                _unmark_primary(tenant_id, except_id=contact_id)
            row = execute_write_with_tenant(
                PLATFORM_TENANT_ID,
                f"""
                UPDATE tenant_contact SET {set_clause}, updated_at = NOW()
                WHERE id = %(id)s AND tenant_id = %(tenant_id)s
                RETURNING *
                """,
                {**changes, "id": contact_id, "tenant_id": tenant_id},
            )
            if row is None:
                raise ResourceNotFoundError("contact", contact_id)
            _audit(
                PlatformAuditAction.TENANT_CONTACT_UPDATED,
                ctx,
                tenant_id,
                {"contact_id": contact_id, "fields": sorted(changes), "is_primary": bool(row["is_primary"])},
                ip_address,
            )
    except psycopg2.errors.CheckViolation as exc:  # ty: ignore[missing-attribute]
        raise ValidationError(
            "A contact needs an email address or a phone number",
            field_errors={"email": "Give an email or a phone number", "phone": "Give an email or a phone number"},
        ) from exc
    return _public_contact(row)


def remove_contact(tenant_id: str, contact_id: str, ctx: Any, ip_address: str | None = None) -> dict[str, Any]:
    """Remove a contact."""
    with tenant_transaction(PLATFORM_TENANT_ID):
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            "DELETE FROM tenant_contact WHERE id = %(id)s AND tenant_id = %(tenant_id)s RETURNING id, role, is_primary",
            {"id": contact_id, "tenant_id": tenant_id},
        )
        if row is None:
            raise ResourceNotFoundError("contact", contact_id)
        _audit(
            PlatformAuditAction.TENANT_CONTACT_REMOVED,
            ctx,
            tenant_id,
            {"contact_id": contact_id, "role": row["role"], "was_primary": bool(row["is_primary"])},
            ip_address,
        )
    return {"id": contact_id, "deleted": True}


def _unmark_primary(tenant_id: str, except_id: str | None = None) -> None:
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_contact SET is_primary = FALSE, updated_at = NOW()
        WHERE tenant_id = %(tenant_id)s AND is_primary AND id IS DISTINCT FROM %(except_id)s::uuid
        RETURNING id
        """,
        {"tenant_id": tenant_id, "except_id": except_id},
    )
