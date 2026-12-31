"""``session_create`` / ``work_dispatch`` on a backend that skips an agent's own guards.

A new chat of an agent whose file sets guards is judged as a sub-agent run is
(``subagent_backend_guards``): on a backend nothing configures it is refused and
nothing is created; on a configured one it opens and one line is said, once; an
agent with no guards opens as before.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from member_memory_helpers import make_request

from kiro_crew import subagent_backend_guards as guards
from kiro_crew.config import paths
from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers.session_control import api_session_control_create
from kiro_crew.dashboard.session_control_parts import session_create_guards
from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.members_parts import member_sessions

_HOOKED = "guard-hooked"
_UNGUARDED = "guard-none"
_CALLER = "chat-1"


@pytest.fixture(autouse=True)
def _fresh_create_budget():
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


@pytest.fixture(autouse=True)
def _session_harness_preview_on(_floor_monkeypatch):
    from kiro_crew import session_harness_preview

    _floor_monkeypatch.setattr(session_harness_preview, "session_harness_enabled", lambda: True)


@pytest.fixture(autouse=True)
def _selectable(_floor_monkeypatch):
    """Kiro, Claude and Codex are allowed and installed."""
    from kiro_crew import acp_backends
    from kiro_crew.agent_sdk import backend_install
    from kiro_crew.agent_sdk.backend_install import INSTALLED, BackendInstallState

    _floor_monkeypatch.setattr(
        acp_backends, "selectable_backend_values", lambda: ["", "claude", "codex"]
    )
    _floor_monkeypatch.setattr(
        backend_install,
        "probe_backend",
        lambda b: BackendInstallState(b, b or "kiro", INSTALLED),
    )
    _floor_monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})


@pytest.fixture
def state(tmp_path, monkeypatch):
    """A dashboard state holding the asking chat as a person's own tab, with two agents."""
    from kiro_crew.slack import handler

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    made = _make_state(tmp_path)
    made.broadcast_ws = MagicMock()
    made.push_slots_update = MagicMock()
    made.get_or_create_slot(_CALLER, origin=SlotOrigin.USER)
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: made)
    agents = paths.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    hooks = {"preToolUse": [{"matcher": "*", "command": "true"}]}
    (agents / f"{_HOOKED}.json").write_text(json.dumps({"name": _HOOKED, "hooks": hooks}))
    (agents / f"{_UNGUARDED}.json").write_text(json.dumps({"name": _UNGUARDED}))
    return made


def _post(state, body: dict, caller_key: str = _CALLER):
    caller = state.get_slot(caller_key)

    async def go():
        return await api_session_control_create(
            make_request(
                state,
                "/api/session-control/create",
                body={"title": "worker", **body},
                internal=True,
                session=slot_history_key(caller),
            )
        )

    response = asyncio.run(go())
    return response.status, json.loads(response.text)


def test_a_guarded_agent_on_a_backend_nothing_configures_is_refused_and_nothing_is_created(state):
    slots = len(state._slots)
    rows = len(state.get_slot(_CALLER).messages)

    status, payload = _post(state, {"agent": _HOOKED, "backend": "codex"})

    assert status == 409, payload
    assert payload["code"] == guards.REFUSED_REASON
    assert len(state._slots) == slots
    assert len(state.get_slot(_CALLER).messages) == rows
    assert not (paths.data_home() / "subagents" / "guard-lines.json").exists()


def _default_backend(monkeypatch, backend: str) -> None:
    """Make *backend* the configured default (``agent.acp_backend``) of every load."""
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    cfg.agent.acp_backend = backend
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda c, *_a, **_k: cfg))


def test_a_guarded_agent_on_the_configured_default_backend_opens_and_the_line_is_said_once(
    state, monkeypatch
):
    _default_backend(monkeypatch, "claude")
    caller = state.get_slot(_CALLER)
    rows = len(caller.messages)

    first_status, first = _post(state, {"agent": _HOOKED, "backend": "claude"})
    after_first = len(caller.messages)
    second_status, second = _post(state, {"agent": _HOOKED, "backend": "claude"})

    assert (first_status, second_status) == (200, 200), (first, second)
    assert state.get_slot(first["target"]).backend == "claude"
    assert after_first == rows + 1
    assert caller.messages[-1]["role"] == "notice"
    assert len(caller.messages) == after_first


@pytest.mark.parametrize("body", [{"agent": _UNGUARDED, "backend": "codex"}, {"backend": "codex"}])
def test_an_agent_with_no_guards_opens_as_before(state, body):
    rows = len(state.get_slot(_CALLER).messages)

    status, payload = _post(state, body)

    assert status == 200, payload
    assert state.get_slot(payload["target"]).backend == "codex"
    assert len(state.get_slot(_CALLER).messages) == rows
    assert not (paths.data_home() / "subagents" / "guard-lines.json").exists()


def _save_config(change) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    change(cfg)
    cfg.save()


def test_with_no_agent_named_the_default_agent_that_runs_is_the_one_judged(state):
    _save_config(lambda cfg: setattr(cfg.agent, "default_agent", _HOOKED))
    slots = len(state._slots)

    status, payload = _post(state, {"backend": "codex"})

    assert status == 409, payload
    assert payload["code"] == guards.REFUSED_REASON
    assert len(state._slots) == slots


def test_a_member_row_is_judged_as_the_template_it_runs(state):
    """The row's own name has no agent file; the template it runs sets a hook."""
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.memory_stores import provision_member_memory

    def add_row(cfg) -> None:
        cfg.agents["alice"] = KiroCrewAgentConfig(kiro_agent=_HOOKED)
        provision_member_memory(cfg, "alice")

    _save_config(add_row)
    slots = len(state._slots)

    status, payload = _post(state, {"agent": "alice", "backend": "codex"})

    assert status == 409, payload
    assert payload["code"] == guards.REFUSED_REASON
    assert len(state._slots) == slots


def test_a_bots_own_worker_is_judged_on_its_merged_spec(state, monkeypatch):
    """The worker's own file sets no hook; its bot's kit does, and that is what is read."""
    from kiro_crew import mate_worker

    merged = {"hooks": {"preToolUse": [{"matcher": "*", "command": "true"}]}}
    seen: list[tuple[str, str | None]] = []

    def scope_spec(agent, session_key, *, member_id=None):
        seen.append((agent, member_id))
        return merged, paths.kiro_agents_dir() / f"{agent}.json"

    monkeypatch.setattr(mate_worker, "mate_service_scope_spec", scope_spec)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda config, crew=None: "claude")
    from kiro_crew.config import KiroCrewConfig

    config = KiroCrewConfig()
    key = slot_history_key(state.get_slot(_CALLER))
    judge = session_create_guards.judge_create_backend
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    worker = ExecutionContext(
        None, MemoryStoreRef("default"), "template", mate_worker.MATE_WORKER_AGENT
    )
    chat = (worker, "")

    with pytest.raises(SessionControlError) as refused:
        asyncio.run(judge(key, chat, "", "codex", config, "member-1"))
    line = asyncio.run(judge(key, chat, "", "claude", config, "member-1"))

    assert refused.value.code == guards.REFUSED_REASON
    assert line == (mate_worker.MATE_WORKER_AGENT, "claude", (guards.GUARD_HOOK,))
    assert seen and all(pair == (mate_worker.MATE_WORKER_AGENT, "member-1") for pair in seen)


@pytest.mark.parametrize("named", [True, False], ids=["backend-named", "no-backend"])
def test_a_chat_created_on_a_backend_does_not_make_that_backend_configured(state, named):
    """A chat created on ``codex`` carries that backend as its pick. A guarded chat it
    asks for on ``codex`` is refused: the pick is the caller's choice, not configuration.
    Naming no backend, the new chat gets the configured default, not the pick."""
    first_status, first = _post(state, {"agent": _UNGUARDED, "backend": "codex"})
    assert first_status == 200, first
    child = state.get_slot(first["target"])
    assert member_sessions.session_backend_pick(slot_history_key(child)) == "codex"
    slots = len(state._slots)

    body = {"agent": _HOOKED, **({"backend": "codex"} if named else {})}
    second_status, second = _post(state, body, caller_key=child.key)

    if named:
        assert second_status == 409, second
        assert second["code"] == guards.REFUSED_REASON
        assert len(state._slots) == slots
    else:
        assert second_status == 200, second
        assert state.get_slot(second["target"]).backend != "codex"
    assert not (paths.data_home() / "subagents" / "guard-lines.json").exists()
