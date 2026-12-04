"""Code Review Sage's wheel copy declares the pull-request family its page already calls.

The built-in page reads a pull request and acts on it through the dashboard's
``/api/source/pull-request`` family: the SDK ``PullRequestPanel``'s members (the
read, ``checks``, ``status``, ``ready``, ``auto-merge``, ``reply``, ``comment``,
``resolve``, ``unresolve``) and the publish bar's ``pending-review`` and
``submit-review``. An adopted bundle reaches them through the scoped client, which
refuses an undeclared path, so the wheel copy declares ``/api/source/pull-request``:
a bare entry covers every path below it. The app repository declares the same
list, so its adoption is no widening (E9).

The app repository's backend runs the review on the public seams, so the wheel copy
also declares them, each the public spelling of something the copy does today by
private name: ``permissions.agentTurns`` and ``permissions.unattended`` (its reviewers
as unattended pooled turns, in place of the copy's own runtime and approvals),
``=/api/artifacts`` (the report archive created with the app's own token, in place of
the internal secret), and the two ``gh`` calls its poster session runs (the stale
pending review it deletes and the one it creates). The copy's own code is unchanged.

Owning spec: docs/system-specs/modules/app-kit-platform.md, section 18g and "Permission
parity of the wheel copies".
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.apps import builtin_adoption_checks as checks
from kiro_crew.apps import github_cli_commands as gh_catalog
from kiro_crew.apps import manager
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline, freeze_grant_inputs
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manager_builtins import builtin_approved_grants
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.apps.unattended_grant import GRANT_ENTRY as UNATTENDED_ENTRY
from kiro_crew.dashboard import token_auth_app_scope as scope

NAME = "code-review-sage"
SHIPPED = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "apps"
    / "builtins"
    / "code_review_sage"
    / "app.json"
)
OWN = ["/api/apps/code-review-sage", "/api/apps/code-review-sage/*"]
#: The pull-request family the page calls, and the artifact create and list the backend
#: calls with the app's own token (exact: ``/api/artifacts/*`` would admit the edit,
#: delete, publish and sharing routes of every artifact).
HOST = ["/api/source/pull-request", "=/api/artifacts"]
#: Every host path the repository copy's backend calls with its app token. Its old
#: reports are deleted through the app's own namespace (§ 56), which needs no entry.
BACKEND_CALLS = ["/api/artifacts"]
#: The ``gh`` commands the copy's argv builders run, then the two its poster session runs.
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
#: Every host path the built-in page calls (``website/src/apps/code-review-sage``,
#: through ``api/client/sourceControl.ts`` and the SDK panel's ``PULL_REQUEST_PANEL_PATHS``).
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


def _shipped() -> dict:
    return json.loads(SHIPPED.read_text(encoding="utf-8"))


@pytest.fixture
def registered(tmp_path, monkeypatch):
    """The real wheel copy registered as a built-in in an isolated data home."""
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    shipped = _shipped()
    monkeypatch.setattr(manager, "_BUILTIN_APPS", [])
    monkeypatch.setattr(manager, "discover_builtin_apps", lambda *a, **k: [shipped])
    monkeypatch.setattr(manager, "_edition_builtin_apps", lambda: [])
    manager.register_builtin_apps()
    return shipped


def _repository_manifest(api: list[str]) -> AppManifest:
    """The app repository's manifest: the wheel copy's, with *api* as its grant."""
    data = copy.deepcopy(_shipped())
    data["permissions"]["api"] = api
    return AppManifest.from_dict(data)


def test_the_sdk_panel_paths_are_the_ones_listed_here():
    """The SDK panel's endpoint table, read from its source, is in ``PAGE_CALLS``."""
    source = (
        Path(__file__).resolve().parents[1] / "website" / "src" / "app-sdk" / "PullRequestPanel.tsx"
    ).read_text(encoding="utf-8")
    table = source.split("PULL_REQUEST_PANEL_PATHS = {", 1)[1].split("}", 1)[0]
    paths = [line.split("'")[1] for line in table.splitlines() if "'" in line]
    assert paths and set(paths) <= set(PAGE_CALLS)


def test_one_more_host_path_is_still_a_widening(registered):
    widened = _repository_manifest(OWN + HOST + ["/api/source/issues"])
    assert checks.permission_refusal(NAME, widened) == "permission_widening"


def test_the_app_token_matches_the_family_and_nothing_undeclared(registered, monkeypatch):
    from kiro_crew.apps import host_exec_grants

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: name == NAME)
    monkeypatch.setattr(scope, "_app_perms_cache", {})
    monkeypatch.setattr(scope, "_app_perms_denied", set())
    for path in [*PAGE_CALLS, *BACKEND_CALLS, f"/api/apps/{NAME}/artifacts/sage-report-1"]:
        assert scope.app_token_path_allowed(NAME, path), path
    for path in (
        "/api/source/pull-requestx",
        "/api/source/issue",
        "/api/source/issues",
        "/api/chat",
        "/api/apps",
        "/api/artifacts/sage-report-1",
        "/api/artifacts/sage-report-1/publish",
        "/api/artifactsx",
        "/api/apps/other-app/artifacts/sage-report-1",
    ):
        assert not scope.app_token_path_allowed(NAME, path), path


# The follow-up chat the page opens (`permissions.chatLaunch`, section 44): the wheel
# copy declares it, so the repository copy declaring the same is no widening.
LAUNCH = {
    "keyPrefix": "sage-followup-",
    "agents": ["code-review-sage-reviewer", "kirocrew"],
    "folder": "Sage Review",
    "memoryModes": ["persistent"],
}


def _repository_launch(launch: dict | None) -> AppManifest:
    data = copy.deepcopy(_shipped())
    if launch is None:
        data["permissions"].pop("chatLaunch", None)
    else:
        data["permissions"]["chatLaunch"] = launch
    return AppManifest.from_dict(data)


def test_the_wheel_copy_declares_the_follow_up_chat():
    assert _shipped()["permissions"]["chatLaunch"] == LAUNCH


def test_the_repository_copy_declaring_the_same_chat_adopts(registered):
    assert checks.permission_refusal(NAME, _repository_launch(LAUNCH)) is None
    assert checks.permission_refusal(NAME, _repository_launch(None)) is None


@pytest.mark.parametrize(
    "wider",
    [
        {**LAUNCH, "agents": [*LAUNCH["agents"], "kirocrew-conductor"]},
        {**LAUNCH, "memoryModes": ["persistent", "incognito"]},
        {**LAUNCH, "folder": "Inbox"},
        {**LAUNCH, "keyPrefix": "sage-"},
    ],
)
def test_a_wider_chat_launch_is_a_widening(registered, wider):
    assert checks.permission_refusal(NAME, _repository_launch(wider)) == "permission_widening"


def test_the_registered_builtin_launches_what_it_declares_only_while_enabled(
    registered, monkeypatch
):
    from kiro_crew.apps.chat_launch import declared_chat_launch, parse_chat_launch

    # Off by default (`defaultEnabled: false`), so the gate admits no launch.
    assert declared_chat_launch(NAME) is None
    monkeypatch.setattr(manager, "is_app_enabled", lambda name: name == NAME)
    assert declared_chat_launch(NAME) == parse_chat_launch(LAUNCH)


# The public seams the repository copy's backend runs the review on (see the module
# docstring): declared on the wheel copy first, so the repository copy declaring the
# same is no widening, and frozen with the rest when the copy is deleted.


def _frozen_refusal(manifest: AppManifest, wheel: dict | None = None) -> str | None:
    """E9 of *manifest* against the copy a deletion would freeze from *wheel*."""
    return widening_refusal(
        manifest, deleted_copy_baseline(freeze_grant_inputs(wheel or _shipped()))
    )


def _without(key: str) -> dict:
    """The wheel copy with ``permissions[key]`` removed."""
    raw = copy.deepcopy(_shipped())
    raw["permissions"].pop(key)
    return raw


def test_the_wheel_copy_declares_the_review_seams_and_the_poster_commands():
    permissions = _shipped()["permissions"]
    assert permissions["agentTurns"] is True
    assert permissions["unattended"] is True
    assert permissions["githubCli"] == GITHUB_CLI
    assert gh_catalog.declared_commands(GITHUB_CLI) == GITHUB_CLI


def test_a_start_approves_the_seams_and_a_deletion_freezes_them():
    raw = _shipped()
    approved = builtin_approved_grants(grant_source(raw))
    assert approved["api"] == OWN + HOST
    assert approved["githubCli"] == GITHUB_CLI
    assert approved["unattended"] == [UNATTENDED_ENTRY]
    frozen = freeze_grant_inputs(raw)
    assert frozen["grants"]["api"] == OWN + HOST
    assert frozen["grants"]["githubCli"] == GITHUB_CLI
    assert frozen["grants"]["unattended"] == [UNATTENDED_ENTRY]
    assert frozen["permissions"]["agentTurns"] is True
    assert frozen["permissions"]["unattended"] is True


def test_the_repository_copy_declaring_the_seams_adopts(registered):
    manifest = AppManifest.from_dict(copy.deepcopy(_shipped()))
    assert checks.permission_refusal(NAME, manifest) is None
    assert _frozen_refusal(manifest) is None


def test_each_seam_is_a_widening_over_a_copy_that_does_not_declare_it():
    """Why the copy declares them: E9 holds an adopted copy to what the wheel copy declared."""
    manifest = AppManifest.from_dict(copy.deepcopy(_shipped()))
    assert _frozen_refusal(manifest, _without("unattended")) == "permission_widening"
    narrower = copy.deepcopy(_shipped())
    narrower["permissions"]["api"] = OWN + ["/api/source/pull-request"]
    assert _frozen_refusal(manifest, narrower) == "permission_widening"
    for command in POSTER_COMMANDS:
        narrower = copy.deepcopy(_shipped())
        narrower["permissions"]["githubCli"] = [c for c in GITHUB_CLI if c != command]
        assert _frozen_refusal(manifest, narrower) == "permission_widening", command


@pytest.mark.parametrize(
    "wider",
    [
        {"api": OWN + HOST + ["/api/artifacts/*"]},
        {"githubCli": GITHUB_CLI + ["POST repos/{owner}/{repo}/issues/{number}/comments"]},
        {"members": True},
    ],
)
def test_one_more_seam_than_the_copy_is_still_a_widening(wider):
    data = copy.deepcopy(_shipped())
    data["permissions"].update(wider)
    assert _frozen_refusal(AppManifest.from_dict(data)) == "permission_widening"


def test_the_backend_context_carries_the_turns_and_the_gh_seam(tmp_path):
    host = {"state": SimpleNamespace(sessions=None, workflow_service=None)}
    permissions = _shipped()["permissions"]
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
