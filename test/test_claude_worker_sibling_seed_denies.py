"""A crewmate worker on claude does not inherit its Bot chat's deny rules.

A Bot's chat (``kirocrew-mate-conductor``) seeds ``<work dir>/.claude/settings.local.json``
with its conductor exclusions as ``permissions.deny``. Its worker opens in the same
work dir with a different payload, so it leaves that seed out and carries the file's
restrictions inline. Those denies are the conductor's spec limits, not the project's,
so the worker drops them and keeps only its own. Any other agent next to a sibling
seed still carries its denies, and a project's own file is carried whole.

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

from kiro_crew import model_registry as mr
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import client_claude_file_asks, client_claude_seed, session_mcp_crewmate
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT

_CONDUCTOR_DENIES = [
    "mcp__kirocrew-core__spawn_run",
    "mcp__kirocrew-core__task_run",
    "mcp__kirocrew-core__workflow_run",
]
_WORKER_DENIES = [
    "mcp__kirocrew-mate__find_capabilities",
    "mcp__kirocrew-mate__request_capabilities",
]
_DENIES = {MATE_CONDUCTOR_AGENT: _CONDUCTOR_DENIES, MATE_WORKER_AGENT: _WORKER_DENIES}


@pytest.fixture(autouse=True)
def _fakes(_floor_monkeypatch):
    """Fixed per-agent deny rules, no credential or write asks, a cold model cache."""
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


def _open(tmp_path, agent: str, key: str):
    client = _client(tmp_path, agent=agent, session_key=key)
    client._claude_adapter_disk_version = "0.84.0"
    asyncio.run(client._seed_session_settings())
    return client


def _inline_denies(client) -> list[str]:
    options = client._claude_session_meta()["claudeCode"]["options"]
    return ((options.get("settings") or {}).get("permissions") or {}).get("deny") or []


def _conductor_seeded(tmp_path):
    conductor = _open(tmp_path, MATE_CONDUCTOR_AGENT, "dashboard:chat-1")
    assert conductor._claude_settings_authored is True
    assert _seed(tmp_path)["permissions"]["deny"] == _CONDUCTOR_DENIES
    return conductor


class TestWorkerBesideItsBotChatsSeed:
    def test_the_worker_carries_only_its_own_denies(self, tmp_path):
        _conductor_seeded(tmp_path)
        worker = _open(tmp_path, MATE_WORKER_AGENT, "dashboard:chat-2")

        assert worker._claude_local_settings_excluded is True
        assert _inline_denies(worker) == _WORKER_DENIES
        # The conductor's seed is left as it was.
        assert _seed(tmp_path)["permissions"]["deny"] == _CONDUCTOR_DENIES
        # The pre-prompt re-read reads the seed the same way, so it does not stop
        # the worker for the denies it left out.
        asyncio.run(worker._verify_claude_project_denies_unchanged())

    def test_another_agent_beside_the_seed_still_carries_its_denies(self, tmp_path):
        _conductor_seeded(tmp_path)
        other = _open(tmp_path, "someone-else", "dashboard:chat-3")

        assert other._claude_local_settings_excluded is True
        assert set(_CONDUCTOR_DENIES) <= set(_inline_denies(other))

    def test_a_project_owned_file_keeps_its_denies_for_the_worker(self, tmp_path):
        path = _settings(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"permissions": {"deny": ["mcp__kirocrew-core__workflow_run"]}}),
            encoding="utf-8",
        )
        worker = _open(tmp_path, MATE_WORKER_AGENT, "dashboard:chat-2")

        assert worker._claude_local_settings_excluded is True
        assert "mcp__kirocrew-core__workflow_run" in _inline_denies(worker)
