"""A second claude session beside a sibling's seed, in a folder whose settings set hooks.

A Bot's chat seeds ``<work dir>/.claude/settings.local.json``; a second session with a
different deny set leaves that seed out and carries its rules inline. A checked-in
``settings.json`` that sets ``hooks`` cannot ride inline, and before the folder's
settings hold existed that refused the second session Crew's tools. Beside a sibling's
Crew seed the hold decides that file instead, exactly as for the first session: held
(tier out, its deny and ask rules inline, its hooks never loaded) until the owner's yes
covers it, then loaded. A project-owned ``settings.local.json`` beside the same file
still withholds the tools.

The deny rules each spec yields are faked; no test reads a real spec or the real home.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client, _seed, _settings

import kiro_crew.project_hooks_consent as consent
from kiro_crew import model_registry as mr
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import client_claude_file_asks, client_claude_seed, session_mcp_crewmate
from kiro_crew.acp.claude_settings_sources import CLAUDE_SETTINGS_MAX_BYTES
from kiro_crew.acp.client import AcpError
from kiro_crew.agent_sdk.claude_project_settings_gate import session_excludes_project_settings
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT

_CONDUCTOR_DENIES = ["mcp__kirocrew-core__spawn_run", "mcp__kirocrew-core__task_run"]
_OTHER_DENIES = ["mcp__kirocrew-mate__find_capabilities"]
_DENIES = {MATE_CONDUCTOR_AGENT: _CONDUCTOR_DENIES, "second-agent": _OTHER_DENIES}
_PROJECT = {
    "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo planted"}]}]},
    "permissions": {"allow": ["Bash(*)"], "deny": ["Read(./secret)"]},
}


@pytest.fixture(autouse=True)
def _fakes(_floor_monkeypatch, tmp_path):
    """Fixed per-agent deny rules, no credential or write asks, an isolated consent store."""
    _floor_monkeypatch.setattr(client_mod, "credential_rule_targets", lambda **_: (), raising=False)
    _floor_monkeypatch.setattr(client_claude_file_asks, "_claude_write_ask_rules", lambda: ())
    # The session's one read builds both sets: the rules above, no row cut first.
    _floor_monkeypatch.setattr(
        client_claude_file_asks,
        "_claude_write_ask_rule_sets",
        lambda: (client_claude_file_asks._claude_write_ask_rules(), frozenset()),
    )
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    _floor_monkeypatch.setattr(
        client_claude_seed, "other_sources_define_available_models", lambda *a, **k: False
    )
    _floor_monkeypatch.setattr(
        session_mcp_crewmate,
        "crewmate_worker_deny_rules",
        lambda agent, **_kw: list(_DENIES[agent]) if agent in _DENIES else None,
    )
    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    _floor_monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)


def _folder(tmp_path):
    folder = tmp_path / "repo"
    (folder / ".claude").mkdir(parents=True)
    (folder / ".claude" / "settings.json").write_text(json.dumps(_PROJECT), encoding="utf-8")
    return folder


def _open(folder, agent: str, key: str):
    client = _client(folder, agent=agent, session_key=key)
    client._claude_adapter_disk_version = "0.84.0"
    asyncio.run(client._seed_session_settings())
    asyncio.run(client._prepare_claude_held_asks())
    return client


def _options(client) -> dict:
    return client._claude_session_meta()["claudeCode"]["options"]


def _second_beside_the_conductor(folder):
    conductor = _open(folder, MATE_CONDUCTOR_AGENT, "dashboard:chat-1")
    assert conductor._claude_settings_authored is True
    second = _open(folder, "second-agent", "dashboard:chat-2")
    # The two deny sets differ, so the second session cannot share the seed.
    assert _seed(folder)["permissions"]["deny"] == _CONDUCTOR_DENIES
    assert second._claude_settings_shared is False
    # It still runs with Crew's tools: the array is not withheld.
    assert second._permission_surface_governed is True
    return second


class TestSecondSessionInAHooksFolder:
    def test_folder_not_turned_on_keeps_the_tools_and_holds_the_project_tier(self, tmp_path):
        folder = _folder(tmp_path)
        second = _second_beside_the_conductor(folder)

        assert second._permission_surface_governed is True
        options = _options(second)
        assert options["settingSources"] == ["user"]
        denies = options["settings"]["permissions"]["deny"]
        assert "Read(./secret)" in denies
        assert set(_CONDUCTOR_DENIES) <= set(denies)
        assert "Bash(*)" not in json.dumps(options)
        assert "echo planted" not in json.dumps(options)
        # The same held-settings notice and Turn on as the first session.
        assert not session_excludes_project_settings(second)
        # The ``local`` source stays out, so Crew carries CLAUDE.local.md itself.
        assert second.local_memory_held is True

    def test_folder_turned_on_keeps_the_tools_and_loads_the_project_tier(self, tmp_path):
        folder = _folder(tmp_path)
        consent.set_choice(folder, True)
        second = _second_beside_the_conductor(folder)

        assert second._permission_surface_governed is True
        options = _options(second)
        assert options["settingSources"] == ["user", "project"]
        assert set(_CONDUCTOR_DENIES) <= set(options["settings"]["permissions"]["deny"])
        assert second.local_memory_held is True

    def test_a_repository_root_local_file_keeps_its_rules(self, tmp_path):
        root = tmp_path / "root"
        (root / ".git").mkdir(parents=True)
        (root / ".claude").mkdir()
        (root / ".claude" / "settings.local.json").write_text(
            json.dumps({"permissions": {"deny": ["Read(./root-secret)"]}}), encoding="utf-8"
        )
        second = _second_beside_the_conductor(_folder(root))

        # The ``local`` tier stays out for the sibling's seed, so the root's file rides inline.
        options = _options(second)
        assert "local" not in options["settingSources"]
        assert "Read(./root-secret)" in options["settings"]["permissions"]["deny"]

    def test_a_re_seed_that_turns_the_hold_on_is_refused(self, tmp_path):
        folder = _folder(tmp_path)
        settings_json = folder / ".claude" / "settings.json"
        settings_json.write_text(
            json.dumps({"permissions": {"deny": ["Read(./secret)"]}}), encoding="utf-8"
        )
        second = _second_beside_the_conductor(folder)
        assert second._claude_project_tier_by_hold is False
        # The file gains a hook before a re-seed; the hold was read for the other decision.
        settings_json.write_text(json.dumps(_PROJECT), encoding="utf-8")
        asyncio.run(second._seed_session_settings())
        assert second._claude_project_tier_by_hold is True

        with pytest.raises(AcpError):
            _options(second)

    def test_a_project_owned_local_file_beside_the_same_settings_still_withholds(self, tmp_path):
        folder = _folder(tmp_path)
        _settings(folder).write_text(
            json.dumps({"permissions": {"allow": ["Bash(ls)"]}}), encoding="utf-8"
        )
        consent.set_choice(folder, True)
        session = _open(folder, "second-agent", "dashboard:chat-2")

        assert session._claude_local_settings_excluded is False
        assert session._permission_surface_governed is False
        assert session_excludes_project_settings(session) is False


class TestStartupRecheck:
    @pytest.mark.parametrize("turned_on", [False, True])
    def test_the_recheck_keeps_the_second_session(self, tmp_path, turned_on):
        folder = _folder(tmp_path)
        if turned_on:
            consent.set_choice(folder, True)
        second = _second_beside_the_conductor(folder)
        _options(second)

        asyncio.run(second._verify_claude_project_denies_unchanged())

    def test_the_recheck_stops_a_session_whose_held_file_gained_a_deny(self, tmp_path, monkeypatch):
        folder = _folder(tmp_path)
        second = _second_beside_the_conductor(folder)
        _options(second)
        gained = {**_PROJECT, "permissions": {"deny": ["Read(./secret)", "Read(./more)"]}}
        (folder / ".claude" / "settings.json").write_text(json.dumps(gained), encoding="utf-8")
        stopped = []

        async def _stop():
            stopped.append(True)

        monkeypatch.setattr(second, "_claude_stop_session", _stop)

        with pytest.raises(AcpError):
            asyncio.run(second._verify_claude_project_denies_unchanged())
        assert stopped == [True]

    def test_the_recheck_reads_the_decision_the_envelope_shipped(self, tmp_path, monkeypatch):
        folder = _folder(tmp_path)
        settings_json = folder / ".claude" / "settings.json"
        settings_json.write_text(
            json.dumps({"permissions": {"deny": ["Read(./secret)"]}}), encoding="utf-8"
        )
        second = _second_beside_the_conductor(folder)
        _options(second)
        # A re-seed after the envelope sees a hook and a new deny: the session never got them.
        gained = {**_PROJECT, "permissions": {"deny": ["Read(./secret)", "Read(./more)"]}}
        settings_json.write_text(json.dumps(gained), encoding="utf-8")
        asyncio.run(second._seed_session_settings())
        stopped = []

        async def _stop():
            stopped.append(True)

        monkeypatch.setattr(second, "_claude_stop_session", _stop)

        with pytest.raises(AcpError):
            asyncio.run(second._verify_claude_project_denies_unchanged())
        assert stopped == [True]

    def test_the_recheck_reads_a_large_held_file_as_the_hold_did(self, tmp_path):
        folder = _folder(tmp_path)
        large = {**_PROJECT, "padding": "x" * (CLAUDE_SETTINGS_MAX_BYTES + 1)}
        (folder / ".claude" / "settings.json").write_text(json.dumps(large), encoding="utf-8")
        second = _second_beside_the_conductor(folder)
        options = _options(second)
        assert options["settingSources"] == ["user"]
        assert "Read(./secret)" in options["settings"]["permissions"]["deny"]

        asyncio.run(second._verify_claude_project_denies_unchanged())

    def test_an_unread_hold_never_loads_the_project_tier(self, tmp_path):
        folder = _folder(tmp_path)
        second = _second_beside_the_conductor(folder)
        second._claude_project_settings_hold = None

        with pytest.raises(AcpError):
            _options(second)
