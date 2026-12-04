"""Issue Radar's wheel copy declares the host services its repository's backend reaches.

The repository's backend runs on the public seams instead of the copy's private names:
its crews' chat slots, their titles, models, nudge loops, close hooks and crew log
through ``ctx.chat_slots`` (``permissions.chatSlots``, section 41), the AI summary,
label suggestion and tagging one-shots through ``ctx.turns.run_oneshot``
(``permissions.agentTurns``, section 32a), and the pipeline view's cost columns
through ``GET /api/usage/turns`` with its own app token, which answers an app only the
rows stamped with its own name (owner ruling D10, option A: no path into the usage
ledger, the app's own rows through the route). The entry is exact: a bare
``/api/usage`` would also admit the person's whole spend summary and series.

E9 holds an adopted manifest to what the wheel copy declares, and a deletion freezes
the copy from the commit before it, so the copy declares them first. Its own code is
unchanged: its routes hook takes no context.

Owning spec: docs/system-specs/modules/app-kit-platform.md, section 33 "Permission
parity of the wheel copies".
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.apps import builtin_adoption_checks as checks
from kiro_crew.apps import manager
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline, freeze_grant_inputs
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manager_builtins import builtin_approved_grants
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.dashboard import token_auth_app_scope as scope

NAME = "issue-radar"
SHIPPED = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "apps"
    / "builtins"
    / "issue_radar"
    / "app.json"
)
OWN = ["/api/apps/issue-radar", "/api/apps/issue-radar/*"]
#: The per-turn usage read the pipeline view's cost columns take, by its exact entry.
HOST = ["=/api/usage/turns"]
#: The adopted bundle calls only the app's own namespace.
PAGE_CALLS: list[str] = []
#: Every host path the repository copy's backend calls with its app token.
BACKEND_CALLS = ["/api/usage/turns"]
#: Neighbours of that path no declaration names.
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


def _matches(declared: list[str], path: str) -> bool:
    return any(scope._api_pattern_matches(p, path) for p in declared)


def test_the_wheel_copy_declares_the_crew_slots_the_one_shots_and_the_usage_read():
    permissions = _shipped()["permissions"]
    assert permissions["api"] == OWN + HOST
    assert permissions["chatSlots"] is True
    assert permissions["agentTurns"] is True
    assert permissions["workerAutoApprove"] is True


def test_the_usage_entry_reaches_the_turns_read_and_no_neighbour():
    declared = _shipped()["permissions"]["api"]
    for path in BACKEND_CALLS:
        assert _matches(declared, path), path
    for path in UNDECLARED:
        assert not _matches(declared, path), path


def test_a_start_approves_the_entries_and_a_deletion_freezes_them():
    raw = _shipped()
    approved = builtin_approved_grants(grant_source(raw))
    assert approved["api"] == OWN + HOST
    frozen = freeze_grant_inputs(raw)
    assert frozen["grants"]["api"] == OWN + HOST
    assert frozen["permissions"]["chatSlots"] is True
    assert frozen["permissions"]["agentTurns"] is True


def test_the_repository_copy_declaring_the_same_adopts(registered):
    manifest = AppManifest.from_dict(copy.deepcopy(_shipped()))
    assert checks.permission_refusal(NAME, manifest) is None
    assert _frozen_refusal(manifest) is None


def test_each_declaration_is_a_widening_over_a_copy_that_does_not_declare_it():
    """Why the copy declares them: E9 holds an adopted copy to what the wheel copy declared."""
    manifest = AppManifest.from_dict(copy.deepcopy(_shipped()))
    assert _frozen_refusal(manifest, _without("chatSlots")) == "permission_widening"
    narrower = copy.deepcopy(_shipped())
    narrower["permissions"]["api"] = OWN
    assert _frozen_refusal(manifest, narrower) == "permission_widening"


@pytest.mark.parametrize(
    "wider",
    [
        {"api": OWN + HOST + ["/api/usage"]},
        {"api": OWN + ["/api/usage/turns"]},
        {"unattended": True},
        {"members": True},
    ],
)
def test_one_more_than_the_copy_is_still_a_widening(wider):
    data = copy.deepcopy(_shipped())
    data["permissions"].update(wider)
    assert _frozen_refusal(AppManifest.from_dict(data)) == "permission_widening"


def test_the_app_token_reaches_the_turns_read_and_nothing_undeclared(registered, monkeypatch):
    from kiro_crew.apps import host_exec_grants

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: name == NAME)
    monkeypatch.setattr(scope, "_app_perms_cache", {})
    monkeypatch.setattr(scope, "_app_perms_denied", set())
    for path in [*BACKEND_CALLS, f"/api/apps/{NAME}/crews"]:
        assert scope.app_token_path_allowed(NAME, path), path
    for path in UNDECLARED:
        assert not scope.app_token_path_allowed(NAME, path), path


def test_the_backend_context_carries_the_slots_and_the_turns(tmp_path):
    host = {"state": SimpleNamespace(sessions=None, workflow_service=None)}
    permissions = _shipped()["permissions"]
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
