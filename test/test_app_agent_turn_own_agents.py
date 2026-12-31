"""``ctx.turns.run`` runs only the app's own agents, and never as a person's Bot.

An app with ``permissions.agentTurns`` names the agent its turn runs. Before any
session is acquired the SDK asks whether that name loads one of the app's own files
(``<app>--<agent>.json`` in the user agents folder). A person's Bot, another app's
agent and the host's default are refused with ``AgentTurnRefused`` and one SEL
denial row, and no session opens. Every session the SDK opens states the template
namespace (``crew_agent=""``), so a name a Bot's ``config.agents`` row shares never
resolves to that Bot through the crew-namespace fallback.

The agents folder is real (tmp); the session manager is a recorder.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kiro_crew import llm_helpers
from kiro_crew.apps import agent_turn_sdk, spawn_sdk
from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused, AgentTurnSDK
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.config.loader_agents import resolve_crew_identity
from kiro_crew.shared_crew import turn_gate

APP = "turn-probe"
OTHER_APP = "other-probe"
KEY = f"{APP}-n-1"
#: A person's Bot: a ``config.agents`` row, which no app ships.
BOT = "alice-bot"
#: The agent this app ships, materialized as ``turn-probe--helper.json``.
OWN = "helper"
#: Names a hang only; every awaited turn here finishes on its own signal.
_BOUND = 30.0


class _Manager:
    """Records each session open; *reuse_as* answers a reused session recording that agent."""

    def __init__(self, reuse_as: str = "") -> None:
        self.opened: list[tuple[str, str, dict[str, Any]]] = []
        self.released: list[str] = []
        self.agents: dict[str, str] = {}
        self.reuse_as = reuse_as

    async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
        self.opened.append((key, str(agent), dict(kwargs)))
        if self.reuse_as:
            self.agents[key] = self.reuse_as
            return object(), False, False
        self.agents[key] = agent or ""
        return object(), True, False

    def get_agent(self, key: str) -> str:
        return self.agents.get(key, "")

    def release(self, key: str) -> None:
        self.released.append(key)

    async def destroy(self, key: str) -> None:
        return None


class _Sel:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_tool_invocation(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture
def agents_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A real, empty user agents folder in tmp (and crewmate folder), with no pins set.

    The same seams ``test_app_agent_turn_approval.agent_dirs`` patches:
    ``session_agent_spec_path`` runs on ``kiro_crew.agent``'s globals.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew import agent_spec_pins
    from kiro_crew.config import paths

    user_dir, mate_dir = tmp_path / "user", tmp_path / "mate"
    user_dir.mkdir()
    mate_dir.mkdir()
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: user_dir)
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mate_dir)
    monkeypatch.setattr(agent_mod, "kiro_agents_dir", lambda: user_dir)
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", None)
    monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: {})
    return user_dir


def _ship(directory: Path, app: str, name: str) -> None:
    """Materialize *app*'s agent *name* the way the app bridge does: ``<app>--<name>.json``."""
    spec = {"name": name, "prompt": f"{app} {name}"}
    (directory / f"{app}--{name}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.fixture
def denials(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The SDK's SEL denial rows. The ceiling permits every agent; turns run as admitted."""
    spy = _Sel()
    monkeypatch.setattr(spawn_sdk, "sel", lambda: spy)
    monkeypatch.setattr(
        agent_turn_sdk, "_spawn_denial", lambda _key, agent, _app: (agent or "host-default", None)
    )
    monkeypatch.setattr(agent_turn_sdk, "_own_agent_by_session", {})
    # A new conversation: no session-map entry names an owner for the key.
    monkeypatch.setattr(agent_turn_sdk, "_entry_owner", lambda _sessions, _key: None)
    # The launch of the registered spec has its own file, test_app_agent_turn_launch.py.
    monkeypatch.setattr(agent_turn_sdk, "_launch_plan", lambda _app, _agent, _backend: (None, ""))
    monkeypatch.setattr(agent_turn_sdk, "_turn_backend", AsyncMock(return_value=None))
    monkeypatch.setattr(agent_turn_sdk, "_claim_refusal", lambda _app, _provider, _copy: None)

    async def _admit(work: Any, **_kwargs: Any) -> Any:
        return await work

    async def _stream(_provider: Any, _message: str, **_kwargs: Any) -> str:
        return "reply"

    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", _admit)
    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    return spy.rows


def _turn(manager: _Manager, agent: str) -> str:
    sdk = AgentTurnSDK(APP, lambda: manager)
    return asyncio.run(asyncio.wait_for(sdk.run(KEY, "a line", agent=agent), _BOUND))


def _refused(manager: _Manager, agent: str) -> str:
    with pytest.raises(AgentTurnRefused, match="not one of this app's own agents") as caught:
        _turn(manager, agent)
    return str(caught.value)


def _the_denial(rows: list[dict[str, Any]], agent: str) -> None:
    assert [(r["tool_name"], r["outcome"], r["metadata"]) for r in rows] == [
        ("agent_turn", "denied", {"app": APP, "agent": agent or "default"})
    ]


def test_an_app_naming_a_persons_bot_is_refused_before_a_session_opens(agents_dir, denials):
    _ship(agents_dir, APP, OWN)
    cfg = KiroCrewConfig.load()
    cfg.agents[BOT] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    # Opened by name with no crew claim, the Bot's key is the Bot's session.
    assert resolve_crew_identity(cfg, BOT, None) == BOT
    manager = _Manager()

    message = _refused(manager, BOT)

    assert repr(BOT) in message
    assert manager.opened == [] and manager.released == []
    _the_denial(denials, BOT)


def test_a_pooled_turn_naming_a_persons_bot_is_refused_before_a_session_opens(
    agents_dir, denials, tmp_path
):
    """``ctx.turns.pool`` runs through the same refusal: never a Bot, never its session."""
    _ship(agents_dir, APP, OWN)
    cfg = KiroCrewConfig.load()
    cfg.agents[BOT] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    assert resolve_crew_identity(cfg, BOT, None) == BOT
    manager = _Manager()
    data = tmp_path / "data"
    data.mkdir()
    pool = AgentTurnSDK(APP, lambda: manager, lambda: None, data_dir=data).pool()

    with pytest.raises(AgentTurnRefused, match="not one of this app's own agents") as caught:
        asyncio.run(asyncio.wait_for(pool.run("a line", agent=BOT), _BOUND))

    assert repr(BOT) in str(caught.value)
    assert manager.opened == [] and manager.released == []
    _the_denial(denials, BOT)
    # Its own agent runs, in the template namespace like any turn.
    assert asyncio.run(asyncio.wait_for(pool.run("a line", agent=OWN), _BOUND)).reply == "reply"
    ((_key, agent, kwargs),) = manager.opened
    assert (agent, kwargs["crew_agent"], kwargs["owning_app"]) == (OWN, "", APP)


def test_a_pooled_session_recorded_as_a_bot_is_refused_and_released(agents_dir, denials, tmp_path):
    """The recorded agent is asked again under the same rule, for a pooled turn as for ``run``."""
    _ship(agents_dir, APP, OWN)
    manager = _Manager(reuse_as=BOT)
    pool = AgentTurnSDK(APP, lambda: manager, lambda: None, data_dir=tmp_path).pool()

    with pytest.raises(AgentTurnRefused, match="not one of this app's own agents"):
        asyncio.run(asyncio.wait_for(pool.run("a line", agent=OWN), _BOUND))

    ((key, _agent, _kwargs),) = manager.opened
    assert manager.released == [key]
    _the_denial(denials, BOT)


def test_an_app_naming_another_apps_agent_is_refused(agents_dir, denials):
    _ship(agents_dir, OTHER_APP, "worker")
    manager = _Manager()

    _refused(manager, "worker")

    assert manager.opened == []
    _the_denial(denials, "worker")


def test_an_empty_agent_is_refused_as_the_host_default(agents_dir, denials):
    manager = _Manager()

    assert "'host-default'" in _refused(manager, "")

    assert manager.opened == []
    _the_denial(denials, "")


def test_an_ownership_read_that_fails_refuses_the_turn(agents_dir, denials, monkeypatch):
    from kiro_crew import agent as agent_mod

    _ship(agents_dir, APP, OWN)

    def _unreadable(*_args: object, **_kwargs: object) -> Any:
        raise OSError("agents folder unreadable")

    monkeypatch.setattr(agent_mod, "session_agent_spec_path", _unreadable)
    manager = _Manager()

    _refused(manager, OWN)

    assert manager.opened == []
    _the_denial(denials, OWN)


def test_an_app_naming_its_own_agent_runs_it_in_the_template_namespace(agents_dir, denials):
    _ship(agents_dir, APP, OWN)
    manager = _Manager()

    assert _turn(manager, OWN) == "reply"

    assert manager.opened == [(KEY, OWN, {"crew_agent": "", "owning_app": APP})]
    assert manager.released == [KEY]
    assert denials == []


def test_an_own_agent_sharing_a_bots_name_never_runs_as_that_bot(agents_dir, denials):
    """The app chooses its agents' names, so one may spell a Bot's key; it stays a template."""
    _ship(agents_dir, APP, BOT)
    cfg = KiroCrewConfig.load()
    cfg.agents[BOT] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    manager = _Manager()

    assert _turn(manager, BOT) == "reply"

    _key, agent, kwargs = manager.opened[0]
    assert agent == BOT and kwargs["crew_agent"] == ""
    # The stated namespace is what keeps the session off the Bot.
    assert resolve_crew_identity(cfg, agent, kwargs["crew_agent"]) == ""
    assert resolve_crew_identity(cfg, agent, None) == BOT


def test_a_reused_session_that_runs_a_bot_is_refused_and_its_lease_released(agents_dir, denials):
    _ship(agents_dir, APP, OWN)
    manager = _Manager(reuse_as=BOT)

    _refused(manager, OWN)

    assert manager.released == [KEY]
    _the_denial(denials, BOT)


def test_a_oneshot_still_runs_the_sdks_tool_less_agent(agents_dir, denials):
    """``kirocrew-lite`` is the SDK's agent, not one the app names: no ownership refusal."""
    manager = _Manager()
    sdk = AgentTurnSDK(APP, lambda: manager)

    reply = asyncio.run(asyncio.wait_for(sdk.run_oneshot("p", label="translate"), _BOUND))

    assert reply == "reply"
    ((_key, agent, kwargs),) = manager.opened
    assert (agent, kwargs) == ("kirocrew-lite", {"crew_agent": ""})
    assert denials == []
