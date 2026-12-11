"""Issue Radar's frozen copy declares the host services its repository's backend reaches.

The repository's backend runs on the public seams instead of the wheel copy's private
names: its crews' chat slots, their titles, models, nudge loops, close hooks and crew
log through ``ctx.chat_slots`` (``permissions.chatSlots``, section 41), the AI summary,
label suggestion and tagging one-shots through ``ctx.turns.run_oneshot``
(``permissions.agentTurns``, section 32a), the crews' scoped grant through
``ctx.auto_approve`` (``permissions.workerAutoApprove``), every ``gh`` call through
``ctx.github_cli`` (``permissions.githubCli``), its three agent tools on the
``agentTools`` seam, and the pipeline view's cost columns through
``GET /api/usage/turns`` with its own app token, which answers an app only the rows
stamped with its own name (owner ruling D10, option A: no path into the usage ledger,
the app's own rows through the route). The entry is exact: a bare ``/api/usage`` would
also admit the person's whole spend summary and series.

The wheel ships no copy of the app, so its pin row's ``deletedCopy`` is what E9
compares an adopted manifest with (``no_copy_baseline``). These checks read that frozen
copy from the shipped pin table: the repository's list adopts with no widening, one
entry or seam more is a widening, each seam the copy declared is one a copy without it
would refuse, and the entries reach the calls the app makes and nothing beside them.
The row also names the crews' ``crew-<id>`` slots (``legacySlotKeyPrefixes``) and the
``radar/recorded`` ledger entries they already hold (``legacyLogEntryTypes``), which
the app reads back with ``read_log(..., legacy=True)``.

Owning spec: docs/system-specs/modules/app-kit-platform.md, section 33 "Permission
parity of the wheel copies".
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import kiro_crew
from kiro_crew.apps import github_cli_commands as gh_catalog
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline, freeze_grant_inputs
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.builtin_adoption_pins import parse_adoption_pins
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.crew_log.entry_types import RETIRED_SESSION_ENTRY_TYPES
from kiro_crew.dashboard import token_auth_app_scope as scope

NAME = "issue-radar"
#: The shipped pin table, read from the file so no cached or harness table stands in.
PINS = Path(kiro_crew.__file__).resolve().parent / "apps" / "adoption-pins.json"
OWN = ["/api/apps/issue-radar", "/api/apps/issue-radar/*"]
#: The per-turn usage read the pipeline view's cost columns take, by its exact entry.
HOST = ["=/api/usage/turns"]
#: Every host path the repository copy's backend calls with its app token.
BACKEND_CALLS = ["/api/usage/turns"]
#: The ``gh`` commands the copy's clients ran, which the app runs through ``ctx.github_cli``.
GITHUB_CLI = [
    "GET user",
    "GET users/{login}/events",
    "GET repos/{owner}/{repo}",
    "GET repos/{owner}/{repo}/issues",
    "GET repos/{owner}/{repo}/issues/comments",
    "GET repos/{owner}/{repo}/issues/{number}",
    "GET repos/{owner}/{repo}/issues/{number}/timeline",
    "GET repos/{owner}/{repo}/issues/{number}/dependencies/blocked_by",
    "GET search/issues",
    "GET repos/{owner}/{repo}/labels",
    "GET repos/{owner}/{repo}/labels/{name}",
    "GET repos/{owner}/{repo}/collaborators",
    "GET repos/{owner}/{repo}/pulls",
    "GET repos/{owner}/{repo}/pulls/{number}",
    "GET repos/{owner}/{repo}/pulls/{number}/comments",
    "GET repos/{owner}/{repo}/pulls/{number}/merge-async/{name}",
    "GET repos/{owner}/{repo}/commits/{sha}/check-runs",
    "GET repos/{owner}/{repo}/commits/{sha}/status",
    "GET repos/{owner}/{repo}/actions/runs",
    "GRAPHQL query repository.issues blockedBy timelineItems",
    "GRAPHQL query repository.pullRequests summaries",
    "GRAPHQL query repository.pullRequests mergeStateStatus",
    "GRAPHQL query viewer search own open pull requests",
    "PATCH repos/{owner}/{repo}/issues/{number}",
    "POST repos/{owner}/{repo}/issues/{number}/labels",
    "DELETE repos/{owner}/{repo}/issues/{number}/labels/{name}",
    "POST repos/{owner}/{repo}/issues/{number}/comments",
    "POST repos/{owner}/{repo}/labels",
    "PATCH repos/{owner}/{repo}/pulls/{number}",
    "POST repos/{owner}/{repo}/pulls/{number}/reviews",
    "POST repos/{owner}/{repo}/pulls/{number}/comments/{id}/replies",
    "PUT repos/{owner}/{repo}/pulls/{number}/merge-async",
    "POST repos/{owner}/{repo}/actions/runs/{id}/cancel",
    "POST repos/{owner}/{repo}/actions/runs/{id}/rerun",
    "POST repos/{owner}/{repo}/actions/runs/{id}/rerun-failed-jobs",
    "GRAPHQL mutation enablePullRequestAutoMerge",
    "GRAPHQL mutation disablePullRequestAutoMerge",
]
#: The three agent tools, in the order the frozen block declares them.
TOOLS = ["issue_radar_record_investigation", "issue_radar_crew_read", "issue_radar_crew_record"]
#: Neighbours of the declared paths no declaration names.
UNDECLARED = [
    "/api/usage",
    "/api/usage/series",
    "/api/usage/kiro",
    "/api/usage/turnsx",
    "/api/usage/turns/x",
    "/api/chat",
    "/api/chat/slots",
    "/api/autonudge",
    "/api/apps/other-app",
]


def _pin() -> Any:
    pin = parse_adoption_pins(json.loads(PINS.read_text(encoding="utf-8"))).get(NAME)
    assert pin is not None, f"{NAME} has no pin row"
    return pin


def _frozen() -> dict[str, Any]:
    pin = _pin()
    assert pin.deleted_copy, f"{NAME} has no frozen copy in its pin row"
    return json.loads(pin.deleted_copy)


def _repository_manifest(**permissions: Any) -> AppManifest:
    """The app repository's manifest, reduced to what E9 reads: the frozen permissions
    and agent tools, with each keyword replacing that permission (``None`` drops it)."""
    frozen = _frozen()
    declared = copy.deepcopy(frozen["permissions"])
    for key, value in permissions.items():
        if value is None:
            declared.pop(key, None)
        else:
            declared[key] = value
    return AppManifest.from_dict(
        {
            "name": NAME,
            "version": "0.1.3",
            "displayName": "Issue Radar",
            "description": "An issue triage assistant that remembers.",
            "permissions": declared,
            "agentTools": copy.deepcopy(frozen["agentTools"]),
            "ui": {
                "entry": "dist/index.mjs",
                "pages": [{"route": "/apps/issue-radar", "label": "Issue Radar"}],
            },
        }
    )


def _refusal(manifest: AppManifest, permissions: dict[str, Any] | None = None) -> str | None:
    """E9 of *manifest* against the frozen copy, or against a copy declaring *permissions*."""
    if permissions is None:
        return widening_refusal(manifest, deleted_copy_baseline(_frozen()))
    frozen = {"permissions": permissions, "agentTools": _frozen()["agentTools"]}
    return widening_refusal(manifest, deleted_copy_baseline(freeze_grant_inputs(frozen)))


def _frozen_without(key: str) -> dict[str, Any]:
    """The frozen copy's ``permissions`` with *key* removed."""
    permissions = copy.deepcopy(_frozen()["permissions"])
    permissions.pop(key)
    return permissions


def _matches(declared: list[str], path: str) -> bool:
    return any(scope._api_pattern_matches(entry, path) for entry in declared)


def test_the_frozen_copy_declares_the_crew_slots_the_one_shots_the_grant_and_the_usage_read():
    frozen = _frozen()
    assert frozen["permissions"] == {
        "api": OWN + HOST,
        "network": True,
        "storage": True,
        "agentTurns": True,
        "chatSlots": True,
        "githubCli": GITHUB_CLI,
        "workerAutoApprove": True,
    }
    assert [tool["name"] for tool in frozen["agentTools"]["tools"]] == TOOLS
    grants = frozen["grants"]
    assert set(grants) == {"api", "githubCli", "workerAutoApprove", "agentTools"}
    assert grants["api"] == OWN + HOST
    assert grants["githubCli"] == GITHUB_CLI
    assert grants["workerAutoApprove"] == ["ownSlots"]
    assert [entry.split("@", 1)[0] for entry in grants["agentTools"]] == TOOLS


def test_the_row_names_the_crews_slots_and_ledger_entries_it_already_holds():
    pin = _pin()
    assert pin.legacy_slot_key_prefixes == ("crew-",)
    assert pin.legacy_log_entry_types == ("radar/recorded",)
    # Core's folds still pass those entries by, though nothing appends one now.
    assert set(pin.legacy_log_entry_types) <= RETIRED_SESSION_ENTRY_TYPES


def test_the_catalog_holds_every_frozen_gh_command():
    assert gh_catalog.declared_commands(GITHUB_CLI) == GITHUB_CLI


def test_an_adoption_ends_with_the_seams_approved():
    approved = deleted_copy_baseline(_frozen()).approved
    assert approved is not None
    assert approved["api"] == OWN + HOST
    assert approved["githubCli"] == GITHUB_CLI
    assert approved["workerAutoApprove"] == ["ownSlots"]


def test_the_usage_entry_reaches_the_turns_read_and_no_neighbour():
    declared = _frozen()["permissions"]["api"]
    for path in [*BACKEND_CALLS, f"/api/apps/{NAME}/crews"]:
        assert _matches(declared, path), path
    for path in UNDECLARED:
        assert not _matches(declared, path), path


def test_the_repository_copy_adopts_without_widening():
    assert _refusal(_repository_manifest()) is None


def test_each_declaration_is_a_widening_over_a_copy_that_does_not_declare_it():
    """Why the copy declared them: E9 holds an adopted copy to what the frozen copy declares."""
    manifest = _repository_manifest()
    assert _refusal(manifest, _frozen_without("chatSlots")) == "permission_widening"
    narrower = copy.deepcopy(_frozen()["permissions"])
    narrower["api"] = OWN
    assert _refusal(manifest, narrower) == "permission_widening"


@pytest.mark.parametrize(
    "wider",
    [
        {"api": OWN + HOST + ["/api/usage"]},
        {"api": OWN + ["/api/usage/turns"]},
        {"githubCli": GITHUB_CLI + ["DELETE repos/{owner}/{repo}/pulls/{number}/reviews/{id}"]},
        {"unattended": True},
        {"members": True},
    ],
)
def test_one_more_than_the_copy_is_still_a_widening(wider):
    assert _refusal(_repository_manifest(**wider)) == "permission_widening"


def test_the_frozen_permissions_give_the_backend_its_slots_turns_grant_and_gh(tmp_path):
    host = {"state": SimpleNamespace(sessions=None, workflow_service=None)}
    permissions = _frozen()["permissions"]
    ctx = build_app_context(NAME, tmp_path, permissions=permissions, turn_host=host, http_app=host)
    assert ctx.chat_slots is not None and ctx.chat_slots.app_name == NAME
    assert ctx.turns is not None and ctx.turns.app_name == NAME
    assert ctx.auto_approve is not None
    assert ctx.github_cli is not None
    for key, member in (("chatSlots", "chat_slots"), ("agentTurns", "turns")):
        without = {k: v for k, v in permissions.items() if k != key}
        rebuilt = build_app_context(
            NAME, tmp_path, permissions=without, turn_host=host, http_app=host
        )
        assert getattr(rebuilt, member) is None, key
