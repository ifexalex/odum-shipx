"""scripts/purge_environment_entra_users.py: an ephemeral environment's Entra users go with it (owner's decision 2026-12-06).

Before, ``terraform destroy`` left every account ShipX had created in Entra (names and emails) after the environment's
data was gone. The platform admin must always survive.
"""

import importlib.util
import os
import shutil
import subprocess
import urllib.error
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "purge_environment_entra_users.py"
_spec = importlib.util.spec_from_file_location("purge_environment_entra_users", _SCRIPT)
assert _spec is not None and _spec.loader is not None
purge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(purge)

ADMIN_GROUP = "7eec8dba-c70f-4043-b84d-5c3a82b86c37"
ADMIN = "de2d2091-5dc7-4c26-a122-e2becc220727"  # the platform admin, in the group
CONSOLE_ADMIN = "aaaaaaaa-0000-4000-8000-000000000009"  # a platform_user created in the console
TENANT = "11111111-2222-3333-4444-555555555555"
OLD_TENANT = "99999999-2222-3333-4444-555555555555"  # from an environment already destroyed
STAFF = "aaaaaaaa-0000-4000-8000-000000000001"
CUSTOMER = "aaaaaaaa-0000-4000-8000-000000000002"
ORPHAN = "aaaaaaaa-0000-4000-8000-000000000003"
DIRECTORY_ADMIN = "aaaaaaaa-0000-4000-8000-000000000004"  # the tenant's Global Administrator: no ShipX row anywhere
ENV = {"ENVIRONMENT": "dev", "ENTRA_GRAPH_CLIENT_ID": "37c40cbe", "ENTRA_PLATFORM_ADMIN_GROUP_ID": ADMIN_GROUP}


class FakeGraph:
    def __init__(self, purge_status: int | None = None, fail_delete: str | None = None, unreadable_roles: str | None = None):
        self.users = {
            u: {"id": u, "createdDateTime": "2026-11-01T00:00:00Z"}
            for u in (ADMIN, CONSOLE_ADMIN, STAFF, CUSTOMER, ORPHAN, DIRECTORY_ADMIN)
        }
        self.unreadable_roles = unreadable_roles
        self.groups = {
            "g-admin": {"id": ADMIN_GROUP, "displayName": "platform_admin"},
            "g-ours": {"id": "g-ours", "displayName": f"{TENANT}:tenant_admin"},
            "g-old": {"id": "g-old", "displayName": f"{OLD_TENANT}:customer"},
            "g-other": {"id": "g-other", "displayName": "Marketing"},
        }
        self.purge_status = purge_status
        self.fail_delete = fail_delete
        self.deleted: list[str] = []
        self.purged: list[str] = []

    def __call__(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        if method == "GET" and path.startswith(f"/groups/{ADMIN_GROUP}/members"):
            return {"value": [{"id": ADMIN}]}
        if method == "GET" and path.startswith("/groups?"):
            return {"value": list(self.groups.values())}
        if method == "GET" and path.startswith("/users?"):
            return {"value": list(self.users.values())}
        if method == "GET" and "/memberOf" in path:
            user_id = path.split("/")[2]
            if user_id == self.unreadable_roles:
                raise urllib.error.HTTPError(path, 403, "x", {}, None)  # type: ignore[arg-type]
            if user_id == DIRECTORY_ADMIN:
                return {"value": [{"@odata.type": "#microsoft.graph.directoryRole", "id": "role-global-admin"}]}
            return {"value": [{"@odata.type": "#microsoft.graph.group", "id": "g-ours"}]}
        if method == "DELETE" and path.startswith("/directory/deletedItems/"):
            if self.purge_status:
                raise urllib.error.HTTPError(path, self.purge_status, "x", {}, None)  # type: ignore[arg-type]
            self.purged.append(path.rsplit("/", 1)[1])
            return {}
        if method == "DELETE":
            object_id = path.rsplit("/", 1)[1]
            if object_id == self.fail_delete:
                raise urllib.error.HTTPError(path, 500, "x", {}, None)  # type: ignore[arg-type]
            self.deleted.append(object_id)
            return {}
        raise AssertionError(f"unexpected {method} {path}")


def _rows(users: list[str] | None = None) -> Any:
    return lambda: (users if users is not None else [STAFF, CUSTOMER], [TENANT], [CONSOLE_ADMIN])


def test_teardown_deletes_this_environments_users_and_groups_and_keeps_the_admin() -> None:
    graph = FakeGraph()
    assert purge.main(["--apply"], graph=graph, rows=_rows(), environ=ENV) == 0
    assert sorted(graph.deleted) == sorted([STAFF, CUSTOMER, "g-ours"])
    assert sorted(graph.purged) == sorted(graph.deleted)  # out of the recycle bin too


def test_the_platform_admin_is_never_deleted_even_if_the_database_names_it() -> None:
    graph = FakeGraph()
    assert purge.main(["--apply"], graph=graph, rows=_rows([STAFF, ADMIN, CONSOLE_ADMIN]), environ=ENV) == 0
    assert graph.deleted == [STAFF, "g-ours"]


def test_a_dry_run_deletes_nothing(caplog: pytest.LogCaptureFixture) -> None:
    graph = FakeGraph()
    with caplog.at_level("INFO"):
        assert purge.main([], graph=graph, rows=_rows(), environ=ENV) == 0
    assert graph.deleted == []
    assert "Dry run" in caplog.text and STAFF in caplog.text


def test_orphans_mode_clears_what_destroyed_environments_left_behind() -> None:
    graph = FakeGraph()
    assert purge.main(["--mode", "orphans", "--apply"], graph=graph, rows=_rows(), environ=ENV) == 0
    # Not this environment's live users, not the admin, not the console admin, not unrelated groups.
    assert sorted(graph.deleted) == sorted([ORPHAN, "g-old"])


@pytest.mark.parametrize("environment", ["staging", "demo", "prod", ""])
def test_refuses_outside_ephemeral_environments(environment: str) -> None:
    graph = FakeGraph()
    assert purge.main(["--apply"], graph=graph, rows=_rows(), environ={**ENV, "ENVIRONMENT": environment}) == 2
    assert graph.deleted == []


def test_without_the_purge_permission_the_deletion_still_counts(caplog: pytest.LogCaptureFixture) -> None:
    """Deleted users stay recoverable for 30 days without User.DeleteRestore.All; that is reported, not a failure."""
    graph = FakeGraph(purge_status=403)
    with caplog.at_level("INFO"):
        assert purge.main(["--apply"], graph=graph, rows=_rows(), environ=ENV) == 0
    assert sorted(graph.deleted) == sorted([STAFF, CUSTOMER, "g-ours"])
    assert "User.DeleteRestore.All" in caplog.text


def test_a_failed_deletion_fails_so_the_stack_is_kept_for_a_retry() -> None:
    graph = FakeGraph(fail_delete=CUSTOMER)
    assert purge.main(["--apply"], graph=graph, rows=_rows(), environ=ENV) == 1
    assert STAFF in graph.deleted


def test_no_names_or_emails_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    graph = FakeGraph()
    graph.users[STAFF]["mail"] = "ada@example.com"
    with caplog.at_level("INFO"):
        purge.main(["--mode", "orphans"], graph=graph, rows=_rows(), environ=ENV)
    assert "@" not in caplog.text


# --- How the job runs it (found live 2026-12-06: `az containerapp job update --args ... --mode orphans` failed with
# "unrecognized arguments", so the purge never ran and a failed purge keeps the stack). ---

_REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (["orphans"], "scripts/purge_environment_entra_users.py --mode orphans"),
        (["environment", "apply"], "scripts/purge_environment_entra_users.py --mode environment --apply"),
        ([], "scripts/purge_environment_entra_users.py --mode environment"),
    ],
)
def test_the_entrypoint_turns_plain_words_into_the_script_flags(tmp_path: Path, words: list[str], expected: str) -> None:
    stub = tmp_path / "python"
    stub.write_text('#!/bin/sh\necho "$@"\n')
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    shell = shutil.which("sh")
    assert shell is not None
    command = [shell, str(_REPO / "docker-entrypoint.sh"), "purge-entra", *words]
    run = subprocess.run(command, env=env, capture_output=True, text=True, check=True)  # noqa: S603 - fixed argv, test words
    assert run.stdout.strip() == expected


def test_the_action_passes_the_job_no_dashed_arguments() -> None:
    action = (_REPO / ".github/actions/purge-entra-users/action.yml").read_text()
    lines = [line for line in action.splitlines() if "SCRIPT_ARGS" in line and "=" in line and not line.strip().startswith("#")]
    assert lines, "the action no longer builds SCRIPT_ARGS"
    for line in lines:
        words = line.split("(", 1)[1].rsplit(")", 1)[0].split()
        assert not [w for w in words if w.strip('"').startswith("-")], line


# --- Directory admins (found live 2026-12-07: orphans mode listed the tenant's Global Administrator; only Entra's own
# 403 kept the account that runs the tenant). ---


def test_orphans_mode_never_deletes_someone_who_runs_the_tenant() -> None:
    graph = FakeGraph()
    assert purge.main(["--mode", "orphans", "--apply"], graph=graph, rows=_rows(), environ=ENV) == 0
    assert DIRECTORY_ADMIN not in graph.deleted
    assert sorted(graph.deleted) == sorted([ORPHAN, "g-old"])


def test_teardown_keeps_a_directory_admin_even_if_the_database_names_it() -> None:
    graph = FakeGraph()
    assert purge.main(["--apply"], graph=graph, rows=_rows([STAFF, DIRECTORY_ADMIN]), environ=ENV) == 0
    assert graph.deleted == [STAFF, "g-ours"]


def test_a_user_whose_roles_cannot_be_read_is_kept() -> None:
    graph = FakeGraph(unreadable_roles=ORPHAN)
    assert purge.main(["--mode", "orphans", "--apply"], graph=graph, rows=_rows(), environ=ENV) == 0
    assert ORPHAN not in graph.deleted
