"""A claude session in a folder that holds another Crew session's seed keeps Crew's tools.

A Bot's own chat seeds ``.claude/settings.local.json`` in the Bot's folder, and the
Bot's scheduled jobs and helpers start there too. They render other settings, so they
cannot share that seed; each leaves the file out of its setting sources and carries
Crew's settings inline. Every rule in the file is another Crew session's own, proven
by its bytes, so an ask the Bot's chat adds when it seeds again is not a rule the
project gained and must not stop the session; its deny rules stay. No allow rule ever
loads from the file.

The target sets are fake ones; no test reads the real home.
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
from kiro_crew.acp import (
    client_claude_file_asks,
    client_claude_seed,
    client_claude_session,
    session_mcp_crewmate,
)
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.mate_worker import MATE_CONDUCTOR_EXCLUDED_TOOLS, MATE_WORKER_AGENT

#: The deny rules a Bot's own chat seeds: its conductor exclusions.
_CONDUCTOR_DENIES = [
    "mcp__" + tool.lstrip("@").replace("/", "__") for tool in MATE_CONDUCTOR_EXCLUDED_TOOLS
]
_VISITOR_TARGETS = ("/fake-home/.aws", "/fake-home/.ssh")
#: The owner built its credential asks later, when one more path existed.
_OWNER_TARGETS = (*_VISITOR_TARGETS, "/fake-home/.kube")


@pytest.fixture(autouse=True)
def _cold_models(_floor_monkeypatch):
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


def _seeded(client) -> None:
    asyncio.run(client._seed_session_settings())


def _bot_chat_seed(tmp_path, monkeypatch):
    """A Bot's own chat seeds the folder and stays open."""
    monkeypatch.setattr(
        client_mod, "credential_rule_targets", lambda **_: _OWNER_TARGETS, raising=False
    )
    monkeypatch.setattr(
        session_mcp_crewmate, "crewmate_worker_deny_rules", lambda *a, **k: list(_CONDUCTOR_DENIES)
    )
    owner = _client(tmp_path)
    _seeded(owner)
    assert _seed(tmp_path)["permissions"]["deny"] == _CONDUCTOR_DENIES
    monkeypatch.setattr(client_mod, "credential_rule_targets", lambda **_: _VISITOR_TARGETS)
    monkeypatch.setattr(session_mcp_crewmate, "crewmate_worker_deny_rules", lambda *a, **k: None)
    return owner


def _assert_keeps_tools(client) -> dict:
    options = client._claude_session_meta()["claudeCode"]["options"]
    assert client._claude_local_settings_excluded is True
    assert client._permission_surface_governed is True
    assert client._claude_tools_withheld_reason is None
    assert "local" not in options["settingSources"]
    permissions = options["settings"]["permissions"]
    assert not permissions.get("allow")
    assert set(_CONDUCTOR_DENIES) <= set(permissions["deny"])
    return permissions


def _stops(client) -> bool:
    stopped = []

    async def _stop(**_kw):
        stopped.append(True)

    client._claude_stop_session = _stop
    try:
        asyncio.run(client._verify_claude_project_denies_unchanged())
    except AcpError:
        return True
    return bool(stopped)


def test_a_visitor_is_not_stopped_when_the_bot_chat_seeds_again(tmp_path, monkeypatch):
    """The Bot's chat seeds the folder again with an ask the visitor did not build
    (a credential path that appeared since). That ask is Crew's, not a restriction
    the project gained, so the visitor's first prompt still runs."""
    owner = _bot_chat_seed(tmp_path, monkeypatch)
    visitor = _client(tmp_path)
    visitor._claude_adapter_disk_version = "0.115.0"
    _seeded(visitor)
    permissions = _assert_keeps_tools(visitor)
    # The seed's asks the visitor did not build still ride inline: nothing is dropped.
    assert "Read(//fake-home/.kube)" in permissions["ask"]

    monkeypatch.setattr(
        client_mod, "credential_rule_targets", lambda **_: (*_OWNER_TARGETS, "/fake-home/.gnupg")
    )
    monkeypatch.setattr(
        session_mcp_crewmate, "crewmate_worker_deny_rules", lambda *a, **k: list(_CONDUCTOR_DENIES)
    )
    _seeded(owner)
    assert "Read(//fake-home/.gnupg)" in _seed(tmp_path)["permissions"]["ask"]

    assert _stops(visitor) is False


def test_an_owner_edit_keeps_every_rule_the_projects(tmp_path, monkeypatch):
    """A seed its owner added a rule to is the project's file: its asks stay."""
    _bot_chat_seed(tmp_path, monkeypatch)
    seed = _seed(tmp_path)
    seed["permissions"]["ask"].append("Bash(x)")
    _settings(tmp_path).write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
    visitor = _client(tmp_path)
    visitor._claude_adapter_disk_version = "0.115.0"
    _seeded(visitor)

    options = visitor._claude_session_meta()["claudeCode"]["options"]
    assert visitor._claude_local_settings_excluded is True
    assert "Read(//fake-home/.kube)" in options["settings"]["permissions"]["ask"]


def test_a_deny_rule_the_bot_chat_seed_gains_still_stops_a_visitor(tmp_path, monkeypatch):
    owner = _bot_chat_seed(tmp_path, monkeypatch)
    visitor = _client(tmp_path)
    visitor._claude_adapter_disk_version = "0.115.0"
    _seeded(visitor)
    _assert_keeps_tools(visitor)

    monkeypatch.setattr(
        session_mcp_crewmate,
        "crewmate_worker_deny_rules",
        lambda *a, **k: [*_CONDUCTOR_DENIES, "mcp__kirocrew-core__cron_add"],
    )
    _seeded(owner)
    assert "mcp__kirocrew-core__cron_add" in _seed(tmp_path)["permissions"]["deny"]

    assert _stops(visitor) is True


def test_a_worker_is_not_stopped_by_the_conductor_denies_of_a_resaved_seed(tmp_path, monkeypatch):
    """Claude Code saves the Bot chat's seed again (an allow it saves) after a worker
    read it: the seed's conductor denies are the Bot chat's limits, not the worker's."""
    _bot_chat_seed(tmp_path, monkeypatch)
    worker = _client(tmp_path, agent=MATE_WORKER_AGENT)
    worker._claude_adapter_disk_version = "0.115.0"
    _seeded(worker)
    worker._claude_session_meta()

    path = _settings(tmp_path)
    seed = _seed(tmp_path)
    seed["permissions"] = {"allow": ["Bash(ls:*)"], **seed["permissions"]}
    path.write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
    assert client_claude_session._holds_crew_seed_claude_code_resaved(path)

    assert _stops(worker) is False


def test_a_worker_is_stopped_by_a_deny_the_bot_chat_seed_gains_after_a_resave(
    tmp_path, monkeypatch
):
    """The Bot chat seeds again with one more conductor deny and Claude Code saves an
    allow into it: a worker that started a moment later would carry that deny, so
    the worker already running is stopped rather than run without it."""
    owner = _bot_chat_seed(tmp_path, monkeypatch)
    worker = _client(tmp_path, agent=MATE_WORKER_AGENT)
    worker._claude_adapter_disk_version = "0.115.0"
    _seeded(worker)
    worker._claude_session_meta()

    monkeypatch.setattr(
        session_mcp_crewmate,
        "crewmate_worker_deny_rules",
        lambda *a, **k: [*_CONDUCTOR_DENIES, "mcp__kirocrew-core__cron_add"],
    )
    _seeded(owner)
    path = _settings(tmp_path)
    seed = _seed(tmp_path)
    seed["permissions"] = {"allow": ["Bash(ls:*)"], **seed["permissions"]}
    path.write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
    assert client_claude_session._holds_crew_seed_claude_code_resaved(path)

    assert _stops(worker) is True


def test_a_worker_seeded_again_keeps_the_denies_its_envelope_shipped(tmp_path, monkeypatch):
    """The worker starts beside a seed Claude Code saved again, so the conductor denies
    ride in its envelope. The Bot chat writes its seed afresh with one more deny, and
    the worker's own seeding runs again after its session exists: that deny, which the
    envelope never shipped, still stops the worker once Claude Code saves the file."""
    owner = _bot_chat_seed(tmp_path, monkeypatch)
    path = _settings(tmp_path)

    def resave() -> None:
        seed = _seed(tmp_path)
        seed["permissions"] = {"allow": ["Bash(ls:*)"], **seed["permissions"]}
        path.write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
        assert client_claude_session._holds_crew_seed_claude_code_resaved(path)

    resave()
    worker = _client(tmp_path, agent=MATE_WORKER_AGENT)
    worker._claude_adapter_disk_version = "0.115.0"
    _seeded(worker)
    worker._claude_session_meta()

    monkeypatch.setattr(
        session_mcp_crewmate,
        "crewmate_worker_deny_rules",
        lambda *a, **k: [*_CONDUCTOR_DENIES, "mcp__kirocrew-core__cron_add"],
    )
    path.unlink()
    _seeded(owner)
    assert worker._foreign_settings_is_crew_seed(path)
    # The worker's re-seed after session/new (_reseed_after_capture) takes the
    # exclusion again, beside the seed as it is now.
    assert worker._exclude_foreign_local_settings(path, worker._render_claude_settings_payload())
    resave()

    assert _stops(worker) is True


def test_a_worker_is_stopped_by_a_deny_the_bot_chat_seed_gains(tmp_path, monkeypatch):
    """The worker leaves the seed's conductor denies out of its envelope; a deny the
    Bot chat seeds afterwards is not one of them and still stops the worker."""
    owner = _bot_chat_seed(tmp_path, monkeypatch)
    worker = _client(tmp_path, agent=MATE_WORKER_AGENT)
    worker._claude_adapter_disk_version = "0.115.0"
    _seeded(worker)
    worker._claude_session_meta()
    assert _stops(worker) is False

    monkeypatch.setattr(
        session_mcp_crewmate,
        "crewmate_worker_deny_rules",
        lambda *a, **k: [*_CONDUCTOR_DENIES, "mcp__kirocrew-core__cron_add"],
    )
    _seeded(owner)
    assert worker._foreign_settings_is_crew_seed(_settings(tmp_path))

    assert _stops(worker) is True
