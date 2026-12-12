#!/usr/bin/env python3
"""Delete an ephemeral environment's users and groups from Entra before the environment is destroyed.

Entra (the CIAM tenant) is not part of the environment: ``terraform destroy`` removes the apps, database and storage but
not the accounts ShipX created in Entra, so tenant admins', staff's and customers' names and emails stayed in the
directory after the data they belonged to was gone (data minimisation; owner's decision 2026-12-06). The teardowns
(``_deploy-azure-env.yml`` ephemeral teardown and ``dev-reaper-azure.yml``) run this first, inside the environment
(through the migrate Container App Job, which reaches the private database and holds the Graph credentials).

Modes:
    environment  Delete the Entra users named by this environment's ``tenant_user.cognito_sub`` and the
                 ``{tenant_id}:{role}`` groups of this environment's tenants. The teardown mode.
    orphans      Delete Entra users and ShipX tenant groups that this environment's database does not reference.
                 One-off, for accounts left by environments destroyed before this script existed; their databases are
                 gone, so they cannot be matched. Only safe in a tenant that serves this environment alone.

Never deleted, in either mode: members of the platform admin group (``ENTRA_PLATFORM_ADMIN_GROUP_ID``), every
subject in ``platform_user``, and anyone holding an Entra directory role (Global Administrator and the like: the people
who run the tenant itself; found live 2026-12-07, when orphans mode listed the tenant's Global Administrator and only
Entra's own refusal kept it). When that role check cannot be made, the user is kept. Refuses to run unless ``ENVIRONMENT`` is an ephemeral environment (``dev``): staging,
demo and prod users leave only through ShipX's deactivation and GDPR erasure flows.

Deleted users and groups go to Entra's recycle bin, then are purged from it (``/directory/deletedItems``). Purging a
user needs ``User.DeleteRestore.All``; without it the user stays recoverable until Entra purges it after 30 days, which
is reported, not treated as a failure.

Usage (inside the container)::

    python scripts/purge_environment_entra_users.py --mode environment           # dry run: lists ids only
    python scripts/purge_environment_entra_users.py --mode environment --apply

Logs carry only directory object ids and creation dates, never names or emails. Exit 0 on success (or nothing to do),
1 when any deletion fails, 2 when refused.
"""

import argparse
import json
import logging
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("shipx_purge_entra")

GRAPH = "https://graph.microsoft.com/v1.0"
EPHEMERAL_ENVIRONMENTS = frozenset({"dev"})
TENANT_ROLES = (
    "tenant_admin",
    "china_office_staff",
    "nigeria_office_staff",
    "accounting_staff",
    "finance_manager",
    "warehouse_attendant",
    "customer",
)
_TENANT_GROUP = re.compile(r"^([0-9a-f-]{36}):(" + "|".join(TENANT_ROLES) + r")$")

# (method, path, body) -> parsed JSON ({} for an empty body); raises urllib.error.HTTPError. Injected by tests.
Graph = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]


@dataclass
class Plan:
    """What would be deleted, as directory object ids."""

    users: list[str] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)
    protected: int = 0


@dataclass
class Outcome:
    """What happened."""

    users_deleted: int = 0
    groups_deleted: int = 0
    purged: int = 0
    purge_denied: int = 0
    failures: list[str] = field(default_factory=list)


def graph_client() -> Graph:
    """A Graph caller as the provisioning app (client credentials), like shared.providers.azure.entra."""
    from azure.identity import ClientSecretCredential

    credential = ClientSecretCredential(
        os.environ["ENTRA_GRAPH_TENANT_ID"], os.environ["ENTRA_GRAPH_CLIENT_ID"], os.environ["ENTRA_GRAPH_CLIENT_SECRET"]
    )

    def call(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        token = credential.get_token("https://graph.microsoft.com/.default").token
        data = json.dumps(body).encode() if body is not None else None
        url = path if path.startswith("https://") else f"{GRAPH}{path}"
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", f"Bearer {token}")
        request.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
        return json.loads(raw) if raw else {}

    return call


def _all(graph: Graph, path: str) -> list[dict[str, Any]]:
    """Every page of a Graph collection."""
    items: list[dict[str, Any]] = []
    next_url: str | None = path
    while next_url:
        page = graph("GET", next_url, None)
        items.extend(page.get("value") or [])
        next_url = page.get("@odata.nextLink")
    return items


def protected_ids(graph: Graph, platform_admin_group_id: str, platform_subjects: Iterable[str]) -> set[str]:
    """Accounts never deleted: the platform admin group's members and every platform_user subject."""
    ids = {str(s) for s in platform_subjects if s}
    if platform_admin_group_id:
        ids |= {str(m["id"]) for m in _all(graph, f"/groups/{platform_admin_group_id}/members?$select=id")}
    return ids


def holds_directory_role(graph: Graph, user_id: str) -> bool:
    """Whether the user holds an Entra directory role; True (keep) when that cannot be read.

    ``memberOf`` lists a role as a ``#microsoft.graph.directoryRole`` entry even to an app that may not read roles
    themselves, so ``User.ReadWrite.All`` is enough.
    """
    try:
        memberships = _all(graph, f"/users/{user_id}/memberOf?$select=id")
    except urllib.error.HTTPError as exc:
        logger.warning("Could not read the directory roles of user %s (%s); keeping it.", user_id, exc.code)
        return True
    return any(str(m.get("@odata.type", "")).endswith(".directoryRole") for m in memberships)


def plan_environment(graph: Graph, user_subjects: Iterable[str], tenant_ids: Iterable[str], protected: set[str]) -> Plan:
    """This environment's users (from its database) and its tenants' role groups."""
    plan = Plan()
    for subject in sorted({str(s) for s in user_subjects if s}):
        if subject in protected or holds_directory_role(graph, subject):
            plan.protected += 1
        else:
            plan.users.append(subject)
    ours = {str(t) for t in tenant_ids}
    for group in _all(graph, "/groups?$select=id,displayName"):
        match = _TENANT_GROUP.match(str(group.get("displayName") or ""))
        if match and match.group(1) in ours and str(group["id"]) not in protected:
            plan.groups.append(str(group["id"]))
    return plan


def plan_orphans(graph: Graph, live_subjects: Iterable[str], tenant_ids: Iterable[str], protected: set[str]) -> Plan:
    """Users and ShipX tenant groups that this environment's database does not reference."""
    plan = Plan()
    live = {str(s) for s in live_subjects if s} | protected
    for user in _all(graph, "/users?$select=id,createdDateTime"):
        uid = str(user["id"])
        if uid in protected:
            plan.protected += 1
        elif uid not in live:
            if holds_directory_role(graph, uid):
                plan.protected += 1
            else:
                plan.users.append(uid)
    ours = {str(t) for t in tenant_ids}
    for group in _all(graph, "/groups?$select=id,displayName"):
        match = _TENANT_GROUP.match(str(group.get("displayName") or ""))
        if match and match.group(1) not in ours:
            plan.groups.append(str(group["id"]))
    return plan


def _delete(graph: Graph, kind: str, object_id: str, outcome: Outcome) -> None:
    try:
        graph("DELETE", f"/{kind}/{object_id}", None)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:  # already gone is fine
            outcome.failures.append(f"{kind}/{object_id}: {exc.code}")
            return
    if kind == "users":
        outcome.users_deleted += 1
    else:
        outcome.groups_deleted += 1
    try:
        graph("DELETE", f"/directory/deletedItems/{object_id}", None)
        outcome.purged += 1
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            outcome.purge_denied += 1
        elif exc.code != 404:
            outcome.failures.append(f"deletedItems/{object_id}: {exc.code}")


def apply(graph: Graph, plan: Plan) -> Outcome:
    """Delete the plan's users, then groups, and purge each from the recycle bin."""
    outcome = Outcome()
    for uid in plan.users:
        _delete(graph, "users", uid, outcome)
    for gid in plan.groups:
        _delete(graph, "groups", gid, outcome)
    return outcome


def _database_rows() -> tuple[list[str], list[str], list[str]]:
    """(tenant_user subjects, tenant ids, platform_user subjects) from this environment's database."""
    from shared.db import execute_with_tenant
    from shared.tenant_context import PLATFORM_TENANT_ID

    users = execute_with_tenant(
        PLATFORM_TENANT_ID, "SELECT DISTINCT cognito_sub FROM tenant_user WHERE cognito_sub IS NOT NULL", ()
    )
    tenants = execute_with_tenant(PLATFORM_TENANT_ID, "SELECT id FROM tenant", ())
    platform = execute_with_tenant(PLATFORM_TENANT_ID, "SELECT subject FROM platform_user WHERE subject IS NOT NULL", ())
    return (
        [str(r["cognito_sub"]) for r in users],
        [str(r["id"]) for r in tenants],
        [str(r["subject"]) for r in platform],
    )


def main(
    argv: list[str] | None = None,
    *,
    graph: Graph | None = None,
    rows: Callable[[], tuple[list[str], list[str], list[str]]] | None = None,
    environ: dict[str, str] | None = None,
) -> int:
    """Plan (and with --apply, perform) the deletion. See the module docstring."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mode", choices=("environment", "orphans"), default="environment")
    parser.add_argument("--apply", action="store_true", help="delete; without it, only list what would be deleted")
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ

    environment = env.get("ENVIRONMENT", "").strip()
    if environment not in EPHEMERAL_ENVIRONMENTS:
        logger.error("Refusing: ENVIRONMENT=%r is not ephemeral; its users leave only through ShipX's own flows.", environment)
        return 2
    if not env.get("ENTRA_GRAPH_CLIENT_ID", "").strip():
        logger.info("No Entra Graph app configured for %s; nothing to purge.", environment)
        return 0

    graph = graph or graph_client()
    user_subjects, tenant_ids, platform_subjects = (rows or _database_rows)()
    protected = protected_ids(graph, env.get("ENTRA_PLATFORM_ADMIN_GROUP_ID", "").strip(), platform_subjects)
    if args.mode == "environment":
        plan = plan_environment(graph, user_subjects, tenant_ids, protected)
    else:
        plan = plan_orphans(graph, user_subjects, tenant_ids, protected)

    logger.info(
        "%s mode for %s: %d user(s) and %d group(s) to delete; %d protected account(s) kept.",
        args.mode,
        environment,
        len(plan.users),
        len(plan.groups),
        plan.protected,
    )
    for uid in plan.users:
        logger.info("  user %s", uid)
    for gid in plan.groups:
        logger.info("  group %s", gid)
    if not args.apply:
        logger.info("Dry run: nothing deleted (pass --apply).")
        return 0

    outcome = apply(graph, plan)
    logger.info(
        "Deleted %d user(s) and %d group(s); %d purged from the recycle bin.",
        outcome.users_deleted,
        outcome.groups_deleted,
        outcome.purged,
    )
    if outcome.purge_denied:
        logger.warning(
            "%d deleted object(s) stay in Entra's recycle bin until Entra purges them after 30 days "
            "(grant shipx-graph-provisioner User.DeleteRestore.All to purge at once).",
            outcome.purge_denied,
        )
    if outcome.failures:
        for failure in outcome.failures:
            logger.error("  failed: %s", failure)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
