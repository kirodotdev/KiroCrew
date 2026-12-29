"""Code Review Sage's frozen copy declares the host services its repository's app reaches.

The app's page reads a pull request and acts on it through the dashboard's
``/api/source/pull-request`` family: the SDK ``PullRequestPanel``'s members (the
read, ``checks``, ``status``, ``ready``, ``auto-merge``, ``reply``, ``comment``,
``resolve``, ``unresolve``) and the publish bar's ``pending-review`` and
``submit-review``. A bundle reaches them through the scoped client, which refuses an
undeclared path, so the app declares ``/api/source/pull-request``: a bare entry covers
every path below it.

Its backend runs the review on the public seams: ``permissions.agentTurns`` and
``permissions.unattended`` (its reviewers as unattended pooled turns),
``=/api/artifacts`` (the report archive created and listed with the app's own token;
``/api/artifacts/*`` would admit the edit, delete, publish and sharing routes of every
artifact), and the ``gh`` commands its argv builders and its poster session run (the
stale pending review it deletes and the one it creates). The follow-up chat its page
opens is ``permissions.chatLaunch`` (section 44).

The wheel ships no copy of the app, so its pin row's ``deletedCopy`` is what E9
compares an adopted manifest with (``no_copy_baseline``). These checks read that frozen
copy from the shipped pin table: the repository's list adopts with no widening, one
entry, seam or chat axis more is a widening, each seam the copy declared is one a copy
without it would refuse, the adoption keeps the owner's stored unattended approval and
with none stored holds it, and the entries reach the calls the app makes and nothing
beside them.

Owning spec: docs/system-specs/modules/app-kit-platform.md, section 18g and "Permission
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
from kiro_crew.apps import manager
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline, freeze_grant_inputs
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.builtin_adoption_pins import parse_adoption_pins
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.unattended_grant import GRANT_ENTRY as UNATTENDED_ENTRY
from kiro_crew.dashboard import token_auth_app_scope as scope

NAME = "code-review-sage"
#: The shipped pin table, read from the file so no cached or harness table stands in.
PINS = Path(kiro_crew.__file__).resolve().parent / "apps" / "adoption-pins.json"
OWN = ["/api/apps/code-review-sage", "/api/apps/code-review-sage/*"]
#: The pull-request family the page calls, and the artifact create and list the backend
#: calls with the app's own token.
HOST = ["/api/source/pull-request", "=/api/artifacts"]
#: Every host path the backend calls with its app token. Its old reports are deleted
#: through the app's own namespace (section 56), which needs no entry.
BACKEND_CALLS = ["/api/artifacts"]
#: The ``gh`` commands the argv builders run, then the two the poster session runs.
GITHUB_CLI = [
    "GET user",
    "GET user/repos",
    "GET users/{login}/events",
    "GET repos/{owner}/{repo}/pulls",
    "GET repos/{owner}/{repo}/pulls/{number}",
    "GET repos/{owner}/{repo}/pulls/{number}/files",
    "GET repos/{owner}/{repo}/pulls/{number}/reviews",
    "GET repos/{owner}/{repo}/pulls/{number}/reviews/{id}/comments",
    "search prs --review-requested=@me",
    "POST repos/{owner}/{repo}/pulls/{number}/reviews",
    "DELETE repos/{owner}/{repo}/pulls/{number}/reviews/{id}",
]
POSTER_COMMANDS = GITHUB_CLI[-2:]
#: The follow-up chat the page opens.
LAUNCH = {
    "keyPrefix": "sage-followup-",
    "agents": ["code-review-sage-reviewer", "kirocrew"],
    "folder": "Sage Review",
    "memoryModes": ["persistent"],
}
#: Every host path the page calls: the SDK panel's ``PULL_REQUEST_PANEL_PATHS`` and the
#: publish bar's two review calls.
PAGE_CALLS = [
    "/api/source/pull-request",
    "/api/source/pull-request/checks",
    "/api/source/pull-request/status",
    "/api/source/pull-request/ready",
    "/api/source/pull-request/auto-merge",
    "/api/source/pull-request/reply",
    "/api/source/pull-request/comment",
    "/api/source/pull-request/resolve",
    "/api/source/pull-request/unresolve",
    "/api/source/pull-request/pending-review",
    "/api/source/pull-request/submit-review",
]
#: Host paths beside the declared ones that the entries must not reach.
UNDECLARED = [
    "/api/source/pull-requestx",
    "/api/source/issue",
    "/api/source/issues",
    "/api/chat",
    "/api/apps",
    "/api/artifacts/sage-report-1",
    "/api/artifacts/sage-report-1/publish",
    "/api/artifactsx",
    "/api/apps/other-app/artifacts/sage-report-1",
]


def _frozen() -> dict[str, Any]:
    pin = parse_adoption_pins(json.loads(PINS.read_text(encoding="utf-8"))).get(NAME)
    assert pin is not None and pin.deleted_copy, f"{NAME} has no frozen copy in its pin row"
    return json.loads(pin.deleted_copy)


def _repository_manifest(**permissions: Any) -> AppManifest:
    """The app repository's manifest, reduced to what E9 reads: the frozen permissions,
    with each keyword replacing that key (``None`` drops it)."""
    declared = copy.deepcopy(_frozen()["permissions"])
    for key, value in permissions.items():
        if value is None:
            declared.pop(key, None)
        else:
            declared[key] = value
    return AppManifest.from_dict(
        {
            "name": NAME,
            "version": "0.9.7",
            "displayName": "Code Review Sage",
            "description": "Deep-reviews GitHub pull requests.",
            "permissions": declared,
            "ui": {
                "entry": "dist/index.mjs",
                "pages": [{"route": "/apps/code-review-sage", "label": "Code Review Sage"}],
            },
        }
    )


def _refusal(manifest: AppManifest, permissions: dict[str, Any] | None = None) -> str | None:
    """E9 of *manifest* against the frozen copy, or against a copy declaring *permissions*."""
    if permissions is None:
        return widening_refusal(manifest, deleted_copy_baseline(_frozen()))
    return widening_refusal(
        manifest, deleted_copy_baseline(freeze_grant_inputs({"permissions": permissions}))
    )


def _frozen_without(key: str) -> dict[str, Any]:
    """The frozen copy's ``permissions`` with *key* removed."""
    permissions = copy.deepcopy(_frozen()["permissions"])
    permissions.pop(key)
    return permissions


def test_the_frozen_copy_declares_its_paths_review_seams_poster_and_follow_up_chat():
    frozen = _frozen()
    assert frozen["permissions"] == {
        "api": OWN + HOST,
        "network": True,
        "storage": True,
        "agentTurns": True,
        "unattended": True,
        "githubCli": GITHUB_CLI,
        "chatLaunch": LAUNCH,
    }
    assert frozen["grants"] == {
        "api": OWN + HOST,
        "unattended": [UNATTENDED_ENTRY],
        "githubCli": GITHUB_CLI,
    }


def test_the_catalog_holds_every_frozen_gh_command():
    assert gh_catalog.declared_commands(GITHUB_CLI) == GITHUB_CLI


def test_an_adoption_ends_with_the_seams_approved():
    """With no approval stored, the unattended entry waits for the owner on the app's page."""
    approved = deleted_copy_baseline(_frozen()).approved
    assert approved is not None
    assert approved["api"] == OWN + HOST
    assert approved["githubCli"] == GITHUB_CLI
    assert approved["unattended"] == []


def test_an_adoption_keeps_the_owners_stored_unattended_approval():
    approved = deleted_copy_baseline(_frozen(), {"unattended": [UNATTENDED_ENTRY]}).approved
    assert approved is not None
    assert approved["api"] == OWN + HOST
    assert approved["githubCli"] == GITHUB_CLI
    assert approved["unattended"] == [UNATTENDED_ENTRY]


def test_the_sdk_panel_paths_are_the_ones_listed_here():
    """The SDK panel's endpoint table, read from its source, is in ``PAGE_CALLS``."""
    source = (
        Path(__file__).resolve().parents[1] / "website" / "src" / "app-sdk" / "PullRequestPanel.tsx"
    ).read_text(encoding="utf-8")
    table = source.split("PULL_REQUEST_PANEL_PATHS = {", 1)[1].split("}", 1)[0]
    paths = [line.split("'")[1] for line in table.splitlines() if "'" in line]
    assert paths and set(paths) <= set(PAGE_CALLS)


def test_the_entries_reach_the_calls_and_nothing_undeclared():
    declared = _frozen()["permissions"]["api"]
    for path in [*PAGE_CALLS, *BACKEND_CALLS, f"/api/apps/{NAME}/artifacts/sage-report-1"]:
        assert any(scope._api_pattern_matches(entry, path) for entry in declared), path
    for path in UNDECLARED:
        assert not any(scope._api_pattern_matches(entry, path) for entry in declared), path


def test_the_repository_copy_adopts_without_widening():
    assert _refusal(_repository_manifest()) is None
    assert _refusal(_repository_manifest(chatLaunch=None)) is None


def test_one_more_host_path_is_still_a_widening():
    widened = _repository_manifest(api=OWN + HOST + ["/api/source/issues"])
    assert _refusal(widened) == "permission_widening"


@pytest.mark.parametrize(
    "wider",
    [
        {**LAUNCH, "agents": [*LAUNCH["agents"], "kirocrew-conductor"]},
        {**LAUNCH, "memoryModes": ["persistent", "incognito"]},
        {**LAUNCH, "folder": "Inbox"},
        {**LAUNCH, "keyPrefix": "sage-"},
    ],
)
def test_a_wider_chat_launch_is_a_widening(wider):
    assert _refusal(_repository_manifest(chatLaunch=wider)) == "permission_widening"


def test_each_seam_is_a_widening_over_a_copy_that_does_not_declare_it():
    """Why the copy declared them: E9 holds an adopted copy to what the frozen copy declares."""
    manifest = _repository_manifest()
    assert _refusal(manifest, _frozen_without("unattended")) == "permission_widening"
    narrower = copy.deepcopy(_frozen()["permissions"])
    narrower["api"] = OWN + ["/api/source/pull-request"]
    assert _refusal(manifest, narrower) == "permission_widening"
    for command in POSTER_COMMANDS:
        narrower = copy.deepcopy(_frozen()["permissions"])
        narrower["githubCli"] = [c for c in GITHUB_CLI if c != command]
        assert _refusal(manifest, narrower) == "permission_widening", command


@pytest.mark.parametrize(
    "wider",
    [
        {"api": OWN + HOST + ["/api/artifacts/*"]},
        {"githubCli": GITHUB_CLI + ["POST repos/{owner}/{repo}/issues/{number}/comments"]},
        {"members": True},
    ],
)
def test_one_more_seam_than_the_copy_is_still_a_widening(wider):
    assert _refusal(_repository_manifest(**wider)) == "permission_widening"


def test_the_adopted_record_launches_what_it_declares_only_while_enabled(monkeypatch):
    from kiro_crew.apps.chat_launch import declared_chat_launch, parse_chat_launch

    adopted = _repository_manifest()
    monkeypatch.setattr(manager, "get_app_manifest", lambda name: adopted if name == NAME else None)
    monkeypatch.setattr(manager, "is_app_enabled", lambda name: False)
    assert declared_chat_launch(NAME) is None
    monkeypatch.setattr(manager, "is_app_enabled", lambda name: name == NAME)
    assert declared_chat_launch(NAME) == parse_chat_launch(LAUNCH)


def test_the_frozen_permissions_give_the_backend_its_turns_and_the_gh_seam(tmp_path):
    host = {"state": SimpleNamespace(sessions=None, workflow_service=None)}
    permissions = _frozen()["permissions"]
    ctx = build_app_context(NAME, tmp_path, permissions=permissions, turn_host=host)
    assert ctx.turns is not None and ctx.turns.app_name == NAME
    assert ctx.github_cli is not None
    without = {key: value for key, value in permissions.items() if key != "agentTurns"}
    assert build_app_context(NAME, tmp_path, permissions=without, turn_host=host).turns is None


def test_the_poster_commands_match_its_calls_and_nothing_wider():
    """The two calls the poster session makes, as the catalog holds them."""
    post = ["api", "--method", "POST", "repos/o/r/pulls/7/reviews", "--input", "-"]
    delete = ["api", "--method", "DELETE", "repos/o/r/pulls/7/reviews/55"]
    for args, command in ((post, POSTER_COMMANDS[0]), (delete, POSTER_COMMANDS[1])):
        matched = gh_catalog.match(args, POSTER_COMMANDS)
        assert matched is not None and matched.command.id == command, args
    for refused in (
        [*delete, "--input", "-"],
        ["api", "--method", "DELETE", "repos/o/r/pulls/7/reviews/55/comments"],
        ["api", "--method", "DELETE", "repos/o/r/pulls/7/reviews/abc"],
        ["api", "--method", "DELETE", "repos/o/r/pulls/7/reviews/%2e%2e"],
        ["api", "--method", "DELETE", "repos/o/r/pulls/7/comments/55"],
        ["api", "--method", "PUT", "repos/o/r/pulls/7/reviews/55"],
        ["api", "--method", "POST", "repos/o/r/pulls/7/reviews/55/events", "--input", "-"],
    ):
        assert gh_catalog.match(refused, POSTER_COMMANDS) is None, refused
