"""Research Lab's frozen copy declares the host services its repository's backend reaches.

Research Lab (``auto-research``) hands a campaign's findings to the person's Knowledge
Library and to a shareable artifact, drafts its question tree and its report with one
model call, and runs its campaign worker in a slot of its own. Its repository reaches
each through a public spelling behind a manifest permission, never a private gateway
object (app-kit-platform.md section 40):

- ``=/api/knowledge/ingest``: the upload route, which admits an app token on its
  manifest grant and runs its own type, size, archive and import-budget checks;
- ``=/api/artifacts``: the create route, whose ``source_path`` dedup re-exports the
  same report and whose ``source_path`` filter on the list answers whether it still
  exists. ``/api/artifacts/*`` is not declared: it would admit the edit, delete,
  publish and sharing routes of every artifact;
- ``permissions.agentTurns``: ``ctx.turns.run_oneshot``, the tool-less one-shot call
  under the app's spawn ceiling and turn admission;
- ``permissions.chatSlots``: ``ctx.chat_slots``, the campaign worker's own slot and its
  AutoNudge loop. It is no grant family and adds no reach;
- ``permissions.workerAutoApprove``: ``ctx.auto_approve``, the worker's bounded,
  audited auto-approve grant on its own slot;
- ``permissions.workflows: ["research"]``: the one workflow the campaign's workflow
  mode runs through ``ctx.workflows``. The workflow routes are not declared: they
  refuse every app-owned caller, so an entry would reach nothing.

The wheel ships no copy of the app, so its pin row's ``deletedCopy`` is what E9
compares an adopted manifest with (``no_copy_baseline``). These checks read that frozen
copy from the shipped pin table: the repository's list adopts with no widening, a
broader or further entry is a widening, and the entries reach the routes the backend
calls and nothing beside them.

Owning spec: docs/system-specs/modules/app-kit-platform.md, "Permission parity of the
wheel copies".
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import kiro_crew
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.builtin_adoption_pins import parse_adoption_pins
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.worker_auto_approve import GRANT_ENTRY, WorkerAutoApprove
from kiro_crew.dashboard import token_auth_app_scope as scope
from kiro_crew.dashboard.route_access import ROUTES

NAME = "auto-research"
#: The shipped pin table, read from the file so no cached or harness table stands in.
PINS = Path(kiro_crew.__file__).resolve().parent / "apps" / "adoption-pins.json"
ROUTE_BASELINE = Path(__file__).resolve().parent.parent / ".github" / "route-access-baseline.txt"
OWN = ["/api/apps/auto-research"]
HOST = ["=/api/knowledge/ingest", "=/api/artifacts"]
WORKFLOWS = ["research"]
WORKER_FLAGS = ("agentTurns", "chatSlots", "workerAutoApprove")
#: The host routes the backend calls through these entries, as (METHOD, path).
CALLS = [
    ("POST", "/api/knowledge/ingest"),
    ("POST", "/api/artifacts"),
    ("GET", "/api/artifacts"),
]
#: Host paths beside the declared ones that the entries must not reach.
UNDECLARED = [
    "/api/knowledge",
    "/api/knowledge/ingestx",
    "/api/knowledge/ingest/x",
    "/api/knowledge/sources",
    "/api/knowledge/sources/s1",
    "/api/knowledge/sources/s1/ingest-text",
    "/api/knowledge/items",
    "/api/knowledge/items/i1",
    "/api/knowledge/import",
    "/api/knowledge/export",
    "/api/knowledge/agent-document",
    "/api/knowledge/jobs/j1",
    "/api/artifactsx",
    "/api/artifacts/r1",
    "/api/artifacts/r1/publish",
    "/api/artifacts/r1/sharing",
    "/api/artifacts/r1/relocate",
    "/api/artifacts/r1/versions",
    "/api/artifacts/session-docs",
    "/api/artifacts/materialize",
    "/api/artifact-folders",
    "/api/remote-artifacts",
    "/api/workflows",
    "/api/workflows/run",
    "/api/workflows/runs",
    "/api/workflows/runs/r1",
    "/api/workflows/runs/r1/cancel",
    "/api/apps",
    "/api/apps/auto-research-other",
]


def _frozen() -> dict[str, Any]:
    pin = parse_adoption_pins(json.loads(PINS.read_text(encoding="utf-8"))).get(NAME)
    assert pin is not None and pin.deleted_copy, f"{NAME} has no frozen copy in its pin row"
    return json.loads(pin.deleted_copy)


def _repository_manifest(
    api: list[str], workflows: list[str] | None = None, **flags: bool
) -> AppManifest:
    """The app repository's manifest, reduced to what E9 reads, with *api* as its grant."""
    permissions: dict[str, Any] = {"api": api, "agentTurns": True, **flags}
    if workflows is not None:
        permissions["workflows"] = workflows
    return AppManifest.from_dict(
        {
            "name": NAME,
            "version": "0.1.3",
            "displayName": "Research Lab",
            "description": "Runs multi-cycle research campaigns.",
            "permissions": permissions,
            "ui": {
                "entry": "dist/index.mjs",
                "pages": [{"route": "/apps/auto-research", "label": "Research Lab"}],
            },
        }
    )


def _refusal(api: list[str], workflows: list[str] | None = None, **flags: bool) -> str | None:
    manifest = _repository_manifest(api, workflows, **flags)
    return widening_refusal(manifest, deleted_copy_baseline(_frozen()))


def _registered_routes() -> set[tuple[str, str]]:
    """Every core route, labelled or baselined (test_route_access_labels pins the union)."""
    rows = set(ROUTES)
    for line in ROUTE_BASELINE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            method, _, path = line.partition(" ")
            rows.add((method, path))
    return rows


def test_the_frozen_copy_declares_its_host_paths_worker_seams_and_its_workflow():
    frozen = _frozen()
    assert frozen["permissions"] == {
        "api": OWN + HOST,
        "agentTurns": True,
        "chatSlots": True,
        "workerAutoApprove": True,
        "workflows": WORKFLOWS,
    }
    assert frozen["grants"] == {
        "api": OWN + HOST,
        "workerAutoApprove": [GRANT_ENTRY],
        "workflows": WORKFLOWS,
    }


def test_each_declared_host_path_is_a_route_core_registers():
    routes = _registered_routes()
    for call in CALLS:
        assert call in routes, call


def test_the_entries_reach_the_backend_calls_and_nothing_undeclared():
    declared = _frozen()["permissions"]["api"]
    for _method, path in CALLS:
        assert any(scope._api_pattern_matches(entry, path) for entry in declared), path
    for path in UNDECLARED:
        assert not any(scope._api_pattern_matches(entry, path) for entry in declared), path


def test_the_repository_list_adopts_without_widening():
    assert _refusal(OWN + HOST) is None
    assert _refusal(OWN + HOST, WORKFLOWS) is None
    assert _refusal(OWN + HOST, WORKFLOWS, chatSlots=True, workerAutoApprove=True) is None


def test_a_further_workflow_is_a_widening():
    assert _refusal(OWN + HOST, WORKFLOWS + ["another"]) == "permission_widening"


def test_a_broader_or_further_host_entry_is_a_widening():
    assert _refusal(OWN + ["=/api/knowledge/ingest", "/api/artifacts/*"]) == "permission_widening"
    assert _refusal(OWN + ["/api/knowledge", "=/api/artifacts"]) == "permission_widening"
    assert _refusal(OWN + HOST + ["/api/workflows"]) == "permission_widening"


def test_the_frozen_permissions_give_the_backend_its_turns_worker_seams_and_workflows(
    tmp_path: Path,
):
    host = {"state": SimpleNamespace(sessions=None, workflow_service=None)}
    permissions = _frozen()["permissions"]
    for flag in WORKER_FLAGS:
        assert permissions[flag] is True, flag
    ctx = build_app_context(NAME, tmp_path, permissions=permissions, turn_host=host)
    assert ctx.turns is not None and ctx.turns.app_name == NAME
    assert ctx.workflows is not None and ctx.workflows.app_name == NAME
    assert isinstance(ctx.chat_slots, ChatSlotSDK) and ctx.chat_slots.app_name == NAME
    assert isinstance(ctx.auto_approve, WorkerAutoApprove) and ctx.auto_approve.app == NAME
