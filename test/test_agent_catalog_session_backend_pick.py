"""The catalog's ``session_backend`` is the harness the asking chat really runs.

A chat created with ``session_create(backend=...)`` runs on that pick, and a
Bot's worker session runs on ``agent.member_acp_backend``
(``members.select_provider_backend``). The agent picker badges markdown-only
rows from ``session_backend``, so the catalog must name the same harness.

The pick and the worker mark are written the way ``session_create``, the slot
metadata restore and the worker's execution record write them; the suite's
``_reset_crewmate_worker_slots`` guard clears both after each test.
"""

from __future__ import annotations

import logging

import pytest

from kiro_crew import crewmate_harness, members
from kiro_crew.acp_backends import backend_to_stored
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.crewmate_harness import crewmate_backend_pin, kas_pin_harnesses
from kiro_crew.dashboard.handlers import agent_catalog

KEY = "dashboard:chat-picked"
MEMBER_ID = "atlas-0123456789ab"
DM_KEY = f"dashboard:member-{MEMBER_ID}"


def _config(default: str, member: str) -> KiroCrewConfig:
    config = KiroCrewConfig()
    config.agents = {}
    config.agent.acp_backend = default
    config.agent.member_acp_backend = member
    return config


def _gate(config: KiroCrewConfig, key: str = KEY) -> str:
    """What the provider factory starts for *key*, in the config-file spelling."""
    pick = members.session_backend_pick(key)
    answer = members.select_provider_backend(
        key,
        config.agent.member_acp_backend,
        config.agent.acp_backend,
        backend_override=pick,
        crew_backend=crewmate_backend_pin(config, key) if pick is None else None,
    )
    return backend_to_stored(answer)


@pytest.mark.parametrize(("default", "pick"), [("", "kas"), ("kas", "claude")])
def test_a_chat_created_on_a_harness_reports_that_harness(default, pick):
    config = _config(default, default)
    members.note_session_backend_pick(KEY, pick)
    assert agent_catalog._session_backend(config, KEY) == pick == _gate(config)


def test_a_bots_worker_reports_the_member_harness():
    config = _config("", "kas")
    members.note_crewmate_worker_session(KEY)
    assert agent_catalog._session_backend(config, KEY) == "kas" == _gate(config)


def test_a_pick_governance_since_denied_reports_the_gates_floor(monkeypatch, caplog):
    from kiro_crew.agent_sdk import backends

    # KAS is not selectable now, so the gate degrades the pick to the floor.
    monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({""}))
    config = _config("kas", "kas")
    members.note_session_backend_pick(KEY, "kas")
    with caplog.at_level(logging.WARNING):
        shown = agent_catalog._session_backend(config, KEY)
    # Every catalog fetch reads this, so it names the floor without a warning.
    assert not [
        r for r in caplog.records if r.name == backends.__name__ and r.levelno >= logging.WARNING
    ]
    assert shown == "kiro" == _gate(config)


def test_a_pick_outranks_the_bots_own_harness_pin():
    config = _config("kas", "kas")
    config.agents = {
        "atlas": KiroCrewAgentConfig(member_id=MEMBER_ID, kiro_agent="atlas", acp_backend="kas"),
    }
    assert agent_catalog._session_backend(config, DM_KEY) == "kas" == _gate(config, DM_KEY)
    members.note_session_backend_pick(DM_KEY, "claude")
    assert agent_catalog._session_backend(config, DM_KEY) == "claude" == _gate(config, DM_KEY)


@pytest.mark.parametrize("harness", kas_pin_harnesses())
def test_a_bot_pinned_to_a_harness_bots_cannot_run_on_reports_where_it_runs(monkeypatch, harness):
    monkeypatch.setattr(crewmate_harness, "_pin_fallback_logged", set())
    config = _config("", "")
    config.agents = {
        "atlas": KiroCrewAgentConfig(member_id=MEMBER_ID, kiro_agent="atlas", acp_backend=harness),
    }
    shown = agent_catalog._session_backend(config, DM_KEY)
    assert shown == crewmate_harness.kas_pin_landing() == _gate(config, DM_KEY)


def test_a_bot_pinned_where_bots_cannot_run_reads_the_floor_quietly_when_kas_is_denied(
    monkeypatch, caplog
):
    from kiro_crew.agent_sdk import backends

    harnesses = kas_pin_harnesses()
    if not harnesses:
        pytest.skip("no selectable harness that Bots cannot run on")
    harness = backends.backend_from_stored(harnesses[0])
    monkeypatch.setattr(crewmate_harness, "_pin_fallback_logged", set())
    # KAS is denied; the pinned harness and the floor stay selectable.
    monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"", harness}))
    config = _config("", "")
    config.agents = {
        "atlas": KiroCrewAgentConfig(
            member_id=MEMBER_ID, kiro_agent="atlas", acp_backend=harnesses[0]
        ),
    }
    with caplog.at_level(logging.WARNING):
        shown = agent_catalog._session_backend(config, DM_KEY)
    # A catalog read logs nothing and leaves the start's one notice unspent.
    assert not [
        r
        for r in caplog.records
        if r.name in (backends.__name__, crewmate_harness.__name__) and r.levelno >= logging.WARNING
    ]
    assert not crewmate_harness._pin_fallback_logged
    assert shown == "kiro" == _gate(config, DM_KEY)


def test_a_denied_kas_reports_the_harness_that_carries_the_bot(monkeypatch, caplog):
    """KAS denied, Goose and Pi left: the gate's own landing (Goose) cannot run a
    Bot, so a Goose pin starts on Pi, and the catalog names Pi quietly."""
    from kiro_crew.agent_sdk import backends

    monkeypatch.setattr(crewmate_harness, "_pin_fallback_logged", set())
    monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"goose", "pi"}))
    config = _config("pi", "pi")
    config.agents = {
        "atlas": KiroCrewAgentConfig(member_id=MEMBER_ID, kiro_agent="atlas", acp_backend="goose"),
    }
    with caplog.at_level(logging.WARNING):
        shown = agent_catalog._session_backend(config, DM_KEY)
    assert not crewmate_harness._pin_fallback_logged
    assert shown == "pi" == crewmate_harness.kas_pin_landing()
    assert _gate(config, DM_KEY) == "pi"


def test_a_pick_outranks_the_member_route_of_a_bots_worker():
    config = _config("", "kas")
    members.note_crewmate_worker_session(KEY)
    members.note_session_backend_pick(KEY, "claude")
    assert agent_catalog._session_backend(config, KEY) == "claude" == _gate(config)


def test_a_fork_reports_the_pick_it_carries_until_it_is_withdrawn():
    config = _config("kas", "kas")
    # chat_fork publishes the parent's pick for the child's key ...
    members.note_session_backend_pick(KEY, "claude")
    assert agent_catalog._session_backend(config, KEY) == "claude" == _gate(config)
    # ... and clears it again when the fork is withdrawn.
    members.note_session_backend_pick(KEY, "")
    assert agent_catalog._session_backend(config, KEY) == "kas" == _gate(config)


def test_a_chat_created_on_a_harness_profile_reports_its_base(tmp_path):
    from kiro_crew.agent_sdk import harness_profiles as hp

    entry = {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": str(tmp_path / "work")}}
    hp.install(hp.parse_harness_profiles({"claude-work": entry}))
    config = _config("kas", "kas")
    members.note_session_backend_pick(KEY, "claude-work")
    assert agent_catalog._session_backend(config, KEY) == "claude" == _gate(config)
