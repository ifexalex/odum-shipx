"""Notification templates at three levels: built-in, ShipX's platform defaults, and each tenant's own (platform audit
Phase 5c, C-35, FR-TN-016).

At send time a message uses the tenant's template for its event and channel, else ShipX's platform default, else the
built-in text (``shared/notifications._get_custom_template``). This module serves the two editors:

* **Platform** (``list_platform``, ``set_platform``, ``reset_platform``; ``settings`` permission): every event and channel
  with the built-in text, ShipX's default if one is set, and the variables the event provides. Setting one changes the
  message of every tenant that has not written its own; resetting goes back to the built-in.
* **Tenant** (``list_for_tenant``, ``reset_for_tenant``): every event and channel with the text the tenant's customers
  get now and where it comes from (``tenant``, ``platform`` or ``built_in``), so a tenant sees and can edit messages it
  never saved (before 5c its list held only the rows it had saved, so a new tenant saw none); and going back to the
  default by deleting its own.

SMS and email bodies use ``{variable}`` placeholders; a body with any other brace would not render (the sender falls
back to a generic message), so it is refused on save. WhatsApp's body is the name of a Meta-approved template.
"""

import logging
from typing import Any

from services.notification.service import builtin_templates, template_syntax_error
from shared.audit import log_audit
from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import ResourceNotFoundError, ValidationError
from shared.notifications import evict_platform_templates
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

logger = logging.getLogger(__name__)

CHANNELS = ("sms", "email", "whatsapp")


def _catalog() -> dict[tuple[str, str], dict[str, Any]]:
    return {(t["event_type"], t["channel"]): t for t in builtin_templates()}


def _known(event_type: str, channel: str) -> dict[str, Any]:
    builtin = _catalog().get((event_type, channel))
    if builtin is None:
        raise ResourceNotFoundError("notification template", f"{event_type}/{channel}")
    return builtin


def validate_body(channel: str, body: str, subject: str | None) -> None:
    """Refuse a body or subject that would not render.

    Raises:
        ValidationError: A brace that is not part of a ``{variable}``, or a WhatsApp template name that is not one.
    """
    if channel == "whatsapp":
        if not body.strip().replace("_", "").isalnum() or not body.strip().islower():
            raise ValidationError(
                "A WhatsApp template is the name of a template Meta approved: lower case letters, digits and underscores",
                field_errors={"template_body": "A Meta template name"},
            )
        return
    for field, text in (("template_body", body), ("subject", subject or "")):
        problem = template_syntax_error(text)
        if problem:
            raise ValidationError(problem, field_errors={field: problem})


# ---------------------------------------------------------------------------
# Platform defaults
# ---------------------------------------------------------------------------

_PLATFORM_SQL = """
    SELECT pnt.event_type, pnt.channel, pnt.template_body, pnt.subject, pnt.updated_at, pu.name AS updated_by_name
    FROM platform_notification_template pnt LEFT JOIN platform_user pu ON pu.id = pnt.updated_by
"""


def _platform_rows() -> dict[tuple[str, str], dict[str, Any]]:
    return {(r["event_type"], r["channel"]): r for r in execute_with_tenant(PLATFORM_TENANT_ID, _PLATFORM_SQL)}


def list_platform() -> list[dict[str, Any]]:
    """Every event and channel: the built-in text, ShipX's default (``platform``, or None) and the event's variables."""
    defaults = _platform_rows()
    result = []
    for builtin in builtin_templates():
        row = defaults.get((builtin["event_type"], builtin["channel"]))
        result.append(
            {
                "event_type": builtin["event_type"],
                "channel": builtin["channel"],
                "placeholders": builtin["placeholders"],
                "built_in": {"body": builtin["body"], "subject": builtin["subject"]},
                "platform": (
                    {
                        "body": row["template_body"],
                        "subject": row["subject"],
                        "updated_at": row["updated_at"],
                        "updated_by_name": row.get("updated_by_name"),
                    }
                    if row
                    else None
                ),
            }
        )
    return result


def set_platform(
    ctx: TenantContext, event_type: str, channel: str, body: str, subject: str | None, *, ip_address: str | None = None
) -> dict[str, Any]:
    """Set ShipX's default for one event and channel: every tenant without its own template gets it.

    Raises:
        ResourceNotFoundError: No such event or channel.
        ValidationError: The text would not render.
    """
    _known(event_type, channel)
    validate_body(channel, body, subject)
    before = _platform_rows().get((event_type, channel))
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        INSERT INTO platform_notification_template (event_type, channel, template_body, subject, updated_by)
        VALUES (%(event)s, %(channel)s, %(body)s, %(subject)s, %(by)s)
        ON CONFLICT (event_type, channel) DO UPDATE
            SET template_body = EXCLUDED.template_body, subject = EXCLUDED.subject, updated_by = EXCLUDED.updated_by,
                updated_at = NOW()
        RETURNING id
        """,
        {
            "event": event_type,
            "channel": channel,
            "body": body,
            "subject": subject if channel == "email" else None,
            "by": ctx.platform_user_id,
        },
    )
    evict_platform_templates()
    _audit(
        PlatformAuditAction.NOTIFICATION_TEMPLATE_DEFAULT_SET,
        ctx,
        ip_address,
        event_type,
        channel,
        before={"body": before["template_body"], "subject": before["subject"]} if before else None,
        after={"body": body, "subject": subject if channel == "email" else None},
    )
    return next(t for t in list_platform() if t["event_type"] == event_type and t["channel"] == channel)


def reset_platform(ctx: TenantContext, event_type: str, channel: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """Go back to the built-in text for one event and channel.

    Raises:
        ResourceNotFoundError: No ShipX default is set for it.
    """
    _known(event_type, channel)
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        DELETE FROM platform_notification_template WHERE event_type = %(event)s AND channel = %(channel)s
        RETURNING template_body, subject
        """,
        {"event": event_type, "channel": channel},
    )
    if row is None:
        raise ResourceNotFoundError("platform notification template", f"{event_type}/{channel}")
    evict_platform_templates()
    _audit(
        PlatformAuditAction.NOTIFICATION_TEMPLATE_DEFAULT_RESET,
        ctx,
        ip_address,
        event_type,
        channel,
        before={"body": row["template_body"], "subject": row["subject"]},
        after=None,
    )
    return next(t for t in list_platform() if t["event_type"] == event_type and t["channel"] == channel)


def _audit(
    action: PlatformAuditAction,
    ctx: TenantContext,
    ip_address: str | None,
    event_type: str,
    channel: str,
    *,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    try:
        insert_platform_audit(
            action=action,
            actor_id=ctx.user_id,
            target_tenant_id=None,
            details={"event_type": event_type, "channel": channel},
            ip_address=ip_address,
            before_state=before,
            after_state=after,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for %s: %s", action, type(exc).__name__)


# ---------------------------------------------------------------------------
# A tenant's templates
# ---------------------------------------------------------------------------


def list_for_tenant(tenant_id: str) -> list[dict[str, Any]]:
    """Every event and channel as this tenant's customers get it now, with where the text comes from.

    Each item: ``event_type``, ``channel``, ``template_body``, ``subject``, ``source`` (``tenant``, ``platform`` or
    ``built_in``), ``default_body``/``default_subject`` (what "Reset to default" goes back to), ``placeholders`` and, for
    the tenant's own, ``id``, ``updated_at``.
    """
    own = {
        (r["event_type"], r["channel"]): r
        for r in execute_with_tenant(
            tenant_id,
            "SELECT * FROM notification_template WHERE tenant_id = %s ORDER BY event_type, channel",
            (tenant_id,),
        )
    }
    defaults = _platform_rows()
    result = []
    for builtin in builtin_templates():
        key = (builtin["event_type"], builtin["channel"])
        platform = defaults.get(key)
        default_body = platform["template_body"] if platform else builtin["body"]
        default_subject = platform["subject"] if platform else builtin["subject"]
        mine = own.get(key)
        result.append(
            {
                "event_type": builtin["event_type"],
                "channel": builtin["channel"],
                "template_body": mine["template_body"] if mine else default_body,
                "subject": mine["subject"] if mine else default_subject,
                "source": "tenant" if mine else ("platform" if platform else "built_in"),
                "default_body": default_body,
                "default_subject": default_subject,
                "default_source": "platform" if platform else "built_in",
                "placeholders": builtin["placeholders"],
                "id": str(mine["id"]) if mine else None,
                "updated_at": mine["updated_at"] if mine else None,
            }
        )
    # A row the tenant saved for an event ShipX no longer sends is kept visible, so nothing it wrote disappears.
    for key, mine in own.items():
        if key not in {(b["event_type"], b["channel"]) for b in builtin_templates()}:
            result.append(
                {
                    **{k: mine[k] for k in ("event_type", "channel", "template_body", "subject")},
                    "source": "tenant",
                    "default_body": None,
                    "default_subject": None,
                    "default_source": None,
                    "placeholders": [],
                    "id": str(mine["id"]),
                    "updated_at": mine["updated_at"],
                }
            )
    return result


def reset_for_tenant(
    tenant_id: str, event_type: str, channel: str, *, actor_id: str, ip_address: str | None = None
) -> dict[str, Any]:
    """Delete the tenant's own template: its customers get ShipX's default (or the built-in) again.

    Raises:
        ResourceNotFoundError: The tenant has no template of its own for it.
    """
    row = execute_write_with_tenant(
        tenant_id,
        """
        DELETE FROM notification_template WHERE tenant_id = %(tenant_id)s AND event_type = %(event)s AND channel = %(channel)s
        RETURNING id, template_body, subject
        """,
        {"tenant_id": tenant_id, "event": event_type, "channel": channel},
    )
    if row is None:
        raise ResourceNotFoundError("notification template", f"{event_type}/{channel}")
    log_audit(
        tenant_id=tenant_id,
        entity_type="notification_template",
        entity_id=str(row["id"]),
        action="DELETE",
        actor_id=actor_id,
        actor_role="tenant_admin",
        before_state={"event_type": event_type, "channel": channel, "template_body": row["template_body"]},
        ip_address=ip_address,
    )
    return next(
        (t for t in list_for_tenant(tenant_id) if t["event_type"] == event_type and t["channel"] == channel),
        {"event_type": event_type, "channel": channel},
    )
