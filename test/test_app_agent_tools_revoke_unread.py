"""Turning an app's agent tool off works while another part of its approved set is damaged,
and reports a failure when the set cannot be read at all."""

from __future__ import annotations

import json

import pytest

from kiro_crew.apps import manager, protected_app_state
from kiro_crew.dashboard import token_auth

APP = "unread-revoke"


@pytest.fixture(autouse=True)
def _installed(tmp_path, _floor_monkeypatch):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    _floor_monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    src = tmp_path / APP
    src.mkdir()
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Unread Revoke",
        "description": "agent tool revoke",
        "author": "tester",
        "permissions": {"api": [], "events": []},
    }
    (src / manager.APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert manager.install_app(src).ok


def _stored(**parts) -> str:
    stored = json.loads(protected_app_state.read_grants_text(APP))
    text = json.dumps({**stored, "agentTools": ["fs_read@1", "grep@1"], **parts})
    protected_app_state.write_grants_text(APP, text)
    return text


@pytest.mark.parametrize(
    "damage",
    [{"events": "not-a-list"}, {"api": ["/x", 7]}],
    ids=["a_value_that_is_no_list", "an_entry_that_is_no_text"],
)
def test_a_tool_is_turned_off_beside_a_damaged_part(damage) -> None:
    _stored(**damage)
    result = manager.revoke_agent_tools(APP, ["fs_read"])
    assert result.ok, result.error
    assert manager._read_approved_grants(APP)["agentTools"] == ["grep@1"]
    assert "fs_read" in protected_app_state.read_revoked_agent_tools(APP)


def test_a_set_that_cannot_be_read_reports_the_failure() -> None:
    _stored()
    protected_app_state.write_grants_text(APP, "{not json")
    result = manager.revoke_agent_tools(APP, ["fs_read"])
    assert not result.ok
    assert result.error_code == "agent_tools_not_saved"
    assert protected_app_state.read_grants_text(APP) == "{not json"
    assert not any(manager._read_approved_grants(APP).values())
