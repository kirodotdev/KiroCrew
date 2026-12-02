"""Research Lab's wheel copy declares the host services its backend reaches.

Research Lab (``auto-research``) hands a campaign's findings to the person's
Knowledge Library and to a shareable artifact, and drafts its question tree and its
report with one model call. Its wheel copy reaches private gateway objects for each
(the knowledge store and pipeline off the dashboard state, the artifact store, the
Knowledge Library's LLM pool), and a private name keeps the copy in core
(app-kit-platform.md section 40). Each already has a public spelling, so the copy
declares it instead of a new seam being added:

- ``=/api/knowledge/ingest``: the upload route, which admits an app token on its
  manifest grant and runs its own type, size, archive and import-budget checks;
- ``=/api/artifacts``: the create route, whose ``source_path`` dedup re-exports the
  same report and whose ``source_path`` filter on the list answers whether it still
  exists. ``/api/artifacts/*`` is not declared: it would admit the edit, delete,
  publish and sharing routes of every artifact;
- ``permissions.agentTurns``: ``ctx.turns.run_oneshot``, the tool-less one-shot call
  under the app's spawn ceiling and turn admission;
- ``permissions.chatSlots``: ``ctx.chat_slots``, the campaign worker's own slot and its
  AutoNudge loop, in place of ``get_or_create_slot``, the slot registry and the
  AutoNudge service off the dashboard state. It is no grant family and adds no reach;
- ``permissions.workerAutoApprove``: ``ctx.auto_approve``, the worker's bounded,
  audited auto-approve grant on its own slot, in place of the ``slot._trust`` flag and
  the session approval policy the copy writes itself.

The workflow routes are not declared: they refuse every app-owned caller
(``dashboard/handlers/workflows.py``, ``_private_memory_refusal``), so an entry
would reach nothing. The campaign's workflow mode runs through ``ctx.workflows``
instead (seam level 35), so the copy declares the one workflow it runs,
``permissions.workflows: ["research"]``.

A built-in approves what its wheel copy ships at every start, and an adopted copy
must declare nothing the record does not hold (E9), so the app repository declares
the same list, and the copy's pin row freezes it when the copy is deleted. Owning spec: docs/system-specs/modules/app-kit-platform.md,
"Permission parity of the wheel copies".
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import kiro_crew
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline, freeze_grant_inputs
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manager_builtins import builtin_approved_grants
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.apps.worker_auto_approve import GRANT_ENTRY, WorkerAutoApprove
from kiro_crew.dashboard import token_auth_app_scope as scope
from kiro_crew.dashboard.route_access import ROUTES

NAME = "auto-research"
#: The wheel copy's manifest, read from the file so no cached copy stands in.
WHEEL_COPY = Path(kiro_crew.__file__).resolve().parent / "apps" / "builtins" / "auto_research"
ROUTE_BASELINE = Path(__file__).resolve().parent.parent / ".github" / "route-access-baseline.txt"
OWN = ["/api/apps/auto-research"]
HOST = ["=/api/knowledge/ingest", "=/api/artifacts"]
WORKFLOWS = ["research"]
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


def _wheel_manifest() -> dict[str, Any]:
    return json.loads((WHEEL_COPY / "app.json").read_text(encoding="utf-8"))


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
            "version": "0.1.2",
            "displayName": "Research Lab",
            "description": "Runs multi-cycle research campaigns.",
            "permissions": permissions,
            "ui": {
                "entry": "dist/index.mjs",
                "pages": [{"route": "/apps/auto-research", "label": "Research Lab"}],
            },
        }
    )


def _refusal(
    api: list[str],
    workflows: list[str] | None = None,
    *,
    wheel: dict[str, Any] | None = None,
    **flags: bool,
) -> str | None:
    baseline = deleted_copy_baseline(freeze_grant_inputs(wheel or _wheel_manifest()))
    return widening_refusal(_repository_manifest(api, workflows, **flags), baseline)


def _registered_routes() -> set[tuple[str, str]]:
    """Every core route, labelled or baselined (test_route_access_labels pins the union)."""
    rows = set(ROUTES)
    for line in ROUTE_BASELINE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            method, _, path = line.partition(" ")
            rows.add((method, path))
    return rows


def test_the_wheel_copy_declares_its_host_paths_worker_seams_and_its_workflow():
    assert _wheel_manifest()["permissions"] == {
        "api": OWN + HOST,
        "agentTurns": True,
        "chatSlots": True,
        "workerAutoApprove": True,
        "workflows": WORKFLOWS,
    }


def test_each_declared_host_path_is_a_route_core_registers():
    routes = _registered_routes()
    for call in CALLS:
        assert call in routes, call


def test_the_entries_reach_the_backend_calls_and_nothing_undeclared():
    declared = _wheel_manifest()["permissions"]["api"]
    for _method, path in CALLS:
        assert any(scope._api_pattern_matches(entry, path) for entry in declared), path
    for path in UNDECLARED:
        assert not any(scope._api_pattern_matches(entry, path) for entry in declared), path


def test_a_start_approves_the_entries_and_a_deletion_freezes_them():
    raw = _wheel_manifest()
    approved = builtin_approved_grants(grant_source(raw))
    assert approved["api"] == OWN + HOST
    assert approved["workflows"] == WORKFLOWS
    assert approved["workerAutoApprove"] == [GRANT_ENTRY]
    frozen = freeze_grant_inputs(raw)
    assert frozen["grants"] == {
        "api": OWN + HOST,
        "workerAutoApprove": [GRANT_ENTRY],
        "workflows": WORKFLOWS,
    }
    for flag in ("agentTurns", "chatSlots", "workerAutoApprove"):
        assert frozen["permissions"][flag] is True, flag


def test_the_repository_list_adopts_without_widening():
    assert _refusal(OWN + HOST) is None
    assert _refusal(OWN + HOST, WORKFLOWS) is None
    assert _refusal(OWN + HOST, WORKFLOWS, chatSlots=True, workerAutoApprove=True) is None


def test_each_worker_seam_is_a_widening_over_a_copy_that_does_not_declare_it():
    """Why the copy declares them: E9 holds an adopted copy to what the wheel copy declared."""
    raw = _wheel_manifest()
    for flag in ("chatSlots", "workerAutoApprove"):
        narrower = {
            **raw,
            "permissions": {k: v for k, v in raw["permissions"].items() if k != flag},
        }
        assert _refusal(OWN + HOST, WORKFLOWS, wheel=narrower, **{flag: True}) == (
            "permission_widening"
        ), flag


def test_a_further_workflow_is_a_widening():
    assert _refusal(OWN + HOST, WORKFLOWS + ["another"]) == "permission_widening"


def test_a_broader_or_further_host_entry_is_a_widening():
    assert _refusal(OWN + ["=/api/knowledge/ingest", "/api/artifacts/*"]) == "permission_widening"
    assert _refusal(OWN + ["/api/knowledge", "=/api/artifacts"]) == "permission_widening"
    assert _refusal(OWN + HOST + ["/api/workflows"]) == "permission_widening"


def test_the_backend_context_carries_its_turns_worker_seams_and_workflows(tmp_path: Path):
    host = {"state": SimpleNamespace(sessions=None, workflow_service=None)}
    permissions = _wheel_manifest()["permissions"]
    ctx = build_app_context(NAME, tmp_path, permissions=permissions, turn_host=host)
    assert ctx.turns is not None
    assert ctx.turns.app_name == NAME
    assert ctx.workflows is not None and ctx.workflows.app_name == NAME
    assert isinstance(ctx.chat_slots, ChatSlotSDK) and ctx.chat_slots.app_name == NAME
    assert isinstance(ctx.auto_approve, WorkerAutoApprove) and ctx.auto_approve.app == NAME
    without = {key: value for key, value in permissions.items() if key != "agentTurns"}
    assert build_app_context(NAME, tmp_path, permissions=without, turn_host=host).turns is None
