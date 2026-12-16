"""An update approves the new entries that give an app nothing new; Crew's sensitive ones wait.

``update_held_grants.held_on_update`` is the one reading. An update or a re-registration
approves an entry its new manifest adds when that reading does not hold it; an entry the
replaced manifest already declared, an entry the reading holds, and an agent tool the
owner turned off keep waiting for the owner on the app's page.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.apps import manager as manager_mod
from kiro_crew.apps import protected_app_state
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    enable_app,
    get_app,
    install_app,
    register_external_app,
    update_app,
)
from kiro_crew.apps.manager_records import STAGED_GRANT_FAMILIES, _approved_grants_after_update
from kiro_crew.apps.update_held_grants import (
    HELD_API_PREFIXES,
    ROUTINE_FAMILIES,
    held_on_update,
)
from kiro_crew.dashboard import token_auth

APP = "test-app"
OLD_API = "/api/sessions"
ROUTINE_API = "/api/chat/slots"
HELD_API = "/api/memory"


def _source(tmp_path, sub, version="1.0.0", api=(), events=()):
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Test App",
        "description": "held grants on update",
        "author": "tester",
        "permissions": {"api": list(api), "events": list(events)},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture()
def app_home(tmp_path, monkeypatch):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    return home


def _installed_v1(tmp_path):
    assert install_app(_source(tmp_path, "v1", api=[OLD_API], events=["slots:own"])).ok
    assert enable_app(APP).ok


def test_an_update_approves_a_routine_api_path_and_event_at_once(tmp_path, app_home):
    _installed_v1(tmp_path)

    result = update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API, ROUTINE_API], events=["slots:own", "log"])
    )

    assert result.ok, result.error
    assert "new permissions" not in result.message
    info = get_app(APP)
    assert info["enabled"] is True
    assert info["approvedGrants"] == {"api": [OLD_API, ROUTINE_API], "events": ["slots:own", "log"]}
    token_auth._app_perms_cache.clear()
    assert token_auth._app_api_allowlist(APP) == (OLD_API, ROUTINE_API)


def test_an_update_still_holds_a_sensitive_api_path(tmp_path, app_home):
    _installed_v1(tmp_path)

    result = update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API, ROUTINE_API, HELD_API], events=["slots:own"])
    )

    assert result.ok, result.error
    assert "requests new permissions" in result.message
    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API, ROUTINE_API]
    token_auth._app_perms_cache.clear()
    assert HELD_API not in token_auth._app_api_allowlist(APP)


def test_an_entry_the_replaced_version_declared_but_was_never_approved_keeps_waiting(
    tmp_path, app_home
):
    _installed_v1(tmp_path)
    # v2 adds a routine path; the owner turns it back off by storing a set without it.
    assert update_app(_source(tmp_path, "v2", "2.0.0", api=[OLD_API, ROUTINE_API])).ok
    manager_mod._write_approved_grants(APP, {"api": [OLD_API], "events": []})

    assert update_app(_source(tmp_path, "v3", "3.0.0", api=[OLD_API, ROUTINE_API])).ok

    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API]


def test_a_self_registration_approves_a_routine_entry_and_holds_a_sensitive_one(app_home):
    def _register(api, version):
        manifest = {"name": APP, "version": version, "permissions": {"api": api, "events": []}}
        return register_external_app(APP, version, "Test App", manifest_data=manifest)

    assert _register([OLD_API], "1.0.0").ok
    assert _register([OLD_API, ROUTINE_API, HELD_API], "2.0.0").ok

    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API, ROUTINE_API]


def test_an_unreadable_replaced_manifest_approves_nothing_new():
    declared = {"api": [OLD_API, ROUTINE_API], "events": ["log"]}
    approved = _approved_grants_after_update(
        APP,
        existing_approved={"api": [OLD_API], "events": []},
        old_permissions=None,
        new_permissions=declared,
    )
    assert approved["api"] == [OLD_API]
    assert approved["events"] == []


@pytest.mark.parametrize("revoked", [frozenset({"pod_ls"}), None], ids=["turned-off", "unreadable"])
def test_an_agent_tool_the_owner_turned_off_stays_off(monkeypatch, revoked):
    monkeypatch.setattr(protected_app_state, "revoked_agent_tools_or_none", lambda _name: revoked)
    approved = _approved_grants_after_update(
        APP,
        existing_approved={"agentTools": ["pod_ls@aaaa"]},
        old_permissions={"agentTools": ["pod_ls@aaaa"]},
        new_permissions={"agentTools": ["pod_ls@bbbb", "pod_ps@cccc"]},
    )
    expected = ["pod_ps@cccc"] if revoked is not None else []
    assert approved["agentTools"] == expected


def test_a_changed_agent_tool_is_approved_with_the_update(monkeypatch):
    monkeypatch.setattr(
        protected_app_state, "revoked_agent_tools_or_none", lambda _name: frozenset()
    )
    approved = _approved_grants_after_update(
        APP,
        existing_approved={"agentTools": ["pod_ls@aaaa"]},
        old_permissions={"agentTools": ["pod_ls@aaaa"]},
        new_permissions={"agentTools": ["pod_ls@bbbb"]},
    )
    assert approved["agentTools"] == ["pod_ls@bbbb"]


def test_a_changed_watch_recipe_is_approved_but_its_watch_yes_waits_for_the_owner():
    # The owner turned the watch of recipe R off; the update changes one step of R.
    approved = _approved_grants_after_update(
        APP,
        existing_approved={"browserRecipes": ["R"], "browserRecipeWatch": []},
        old_permissions={"browserRecipes": ["R"], "browserRecipeWatch": ["R"]},
        new_permissions={"browserRecipes": ["R2"], "browserRecipeWatch": ["R2"]},
    )
    assert approved["browserRecipes"] == ["R2"]
    assert approved["browserRecipeWatch"] == []


# -- the reading itself ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "family",
    [
        "pods",
        "awsCli",
        "githubCli",
        "pullRequests",
        "kiroOperations",
        "slack",
        "hostData",
        "browserSites",
        "desktopCapabilities",
        "workerAutoApprove",
        "unattended",
        "browserRecipeWatch",
        "bots",
        "harnessRequirements",
    ],
)
def test_crews_sensitive_families_are_held(family):
    assert held_on_update(family, "anything")


def test_a_family_nobody_classified_is_held():
    assert held_on_update("aFamilyAddedLater", "x")


def test_every_routine_family_is_a_staged_one():
    assert ROUTINE_FAMILIES <= set(STAGED_GRANT_FAMILIES)


@pytest.mark.parametrize(
    "entry, held",
    [
        ("github:run", True),  # entitlement github.run
        ("turns.unattended:fs_read", True),  # entitlement turns.unattended
        ("bots:chat", True),
        ("bots:read", True),
        ("responses:write", True),
        ("artifacts:read", True),
    ],
)
def test_crew_api_entitlements_and_bot_scopes_are_held(entry, held):
    assert held_on_update("crewApi", entry) is held


@pytest.mark.parametrize(
    "entry, held",
    [
        ("/api/chat", False),
        ("/api/chat/slots/*/settings", False),
        ("=/api/chat/slots", False),
        (f"/api/apps/{APP}/state", True),  # its own namespace: a built-in row may hold it
        ("/api/apps/other-app", True),
        ("/api/memory", True),
        ("/api/memory/recall", True),
        ("=/api/notifications", True),
        ("/api/crons/*/enable", True),
        ("/api/security/settings", True),
        ("/v1/crew/memory/recall", True),
        ("/", True),
        ("/api", True),
        ("/api/*", True),
        ("/api/m*", True),
        ("*", True),
        ("api/chat", True),  # not a path
        ("/api/chat/slot", False),  # a bare prefix stops at the path boundary
        ("/api/session-control", True),
        ("/api/agent/config", True),  # MCP server env and headers
        ("/api/session/archive", True),
        ("/api/sessions", True),  # clear all, restart
        ("/api/sessions/search", True),
        ("/api/webhooks/tokens", True),
        ("/api/skills/-/trust", True),
        ("/api/skills", True),  # covers /api/skills/-/trust
        ("/api/skills/catalog", False),
    ],
)
def test_an_api_entry_is_held_when_it_reaches_a_sensitive_area(entry, held):
    assert held_on_update("api", entry) is held


def test_every_held_api_prefix_is_a_path():
    assert all(p.startswith("/") and not p.endswith("/") for p in HELD_API_PREFIXES)
