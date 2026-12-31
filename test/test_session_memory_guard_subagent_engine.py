"""The guard's tree pass on an engine only a sub-agent still holds.

A chat's session can be recycled while its sub-agent works, and a sub-agent can run on a
companion process. No session entry names either process: the sub-agent's tenancy claim does.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_session_memory_guard import (
    GATEWAY,
    FakeHost,
    FakeManager,
    _pytest_tree,
    _runtime,
    _shell_tree,
    _status,
)

from kiro_crew import runtime_ownership, session_memory_guard, session_memory_guard_hold
from kiro_crew.dashboard.memory_guard_events import wire_memory_guard
from kiro_crew.session_memory_guard import Candidate

CHAT = "dashboard:chat-1"


class _Engine:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._start_time = f"s{pid}"  # FakeHost's form

    def is_alive(self) -> bool:
        return True


def _claim(engine: _Engine, key: str) -> str | None:
    return runtime_ownership.claim_runtime_tenancy(engine, holder=key, session_key=key)


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch):
    fake = FakeHost()
    monkeypatch.setattr(session_memory_guard, "host_view", fake.view)
    monkeypatch.setattr(session_memory_guard_hold, "os", SimpleNamespace(getpid=lambda: GATEWAY))
    monkeypatch.setattr(session_memory_guard, "can_stop_trees", lambda: True)
    runtime_ownership._reset_for_tests()
    yield fake
    runtime_ownership._reset_for_tests()


@pytest.fixture
def stops(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Candidate, frozenset[int]]]:
    seen: list[tuple[Candidate, frozenset[int]]] = []

    def stop(candidate: Candidate, protected: frozenset[int]) -> tuple[int, str]:
        seen.append((candidate, protected))
        return candidate.procs, "TERM"

    monkeypatch.setattr(session_memory_guard, "stop", stop)
    return seen


def _pass(manager: Any) -> None:
    asyncio.run(session_memory_guard.pressure_reclaim(manager, _status(), None, "critical"))


def test_a_recycled_chats_subagent_job_is_stopped_and_the_chat_is_told(host, stops) -> None:
    _runtime(host, 300)
    _shell_tree(host, 300, 310, 2300.0)
    _claim(_Engine(300), "subagent:a")
    manager = FakeManager({})
    manager.memory_guard_chat = {"subagent:a": CHAT}.get

    _pass(manager)

    assert len(stops) == 1
    [(chosen, protected)] = stops
    assert [pid for pid, _start in chosen.targets] == [311, 310]  # the job, not the engine
    assert 300 in protected
    [(key, notice, _summary)] = manager.told
    assert key == CHAT and "that this chat started" in notice


def test_a_stop_there_reports_on_no_work_item(host, stops) -> None:
    """The chat may be bound to another item since it started the sub-agent."""
    _runtime(host, 300)
    _runtime(host, 500)
    _shell_tree(host, 300, 310, 2300.0)
    _shell_tree(host, 500, 510, 900.0)
    _claim(_Engine(300), "subagent:a")
    manager = FakeManager({CHAT: 500})  # the chat's own, newer engine
    manager.memory_guard_chat = lambda _key: CHAT
    manager.memory_guard_binding = lambda _key: "item-b"

    _pass(manager)

    assert [chosen.root_pid for chosen, _protected in stops] == [310]
    assert [(key, summary) for key, _notice, summary in manager.told] == [(CHAT, None)]
    # What a later kernel kill reports on.
    assert manager._memory_guard.seen[510].item == "item-b"
    session_memory_guard.remember(
        manager._memory_guard,
        [stops[0][0]],
        0.0,
        {300: [CHAT]},
        items={CHAT: "item-b"},
        unheld=session_memory_guard_hold.inputs_of(manager).unheld,
    )
    assert manager._memory_guard.seen[310].item is None
    # The stall guard's record of the same tree.
    note = session_memory_guard_hold._note(
        stops[0][0], session_memory_guard_hold.inputs_of(manager)
    )
    assert note.owners == (CHAT,) and note.item is None


def test_a_released_claim_leaves_the_engine_unread(host, stops) -> None:
    _runtime(host, 300)
    _shell_tree(host, 300, 310, 2300.0)
    handle = _claim(_Engine(300), "subagent:a")
    runtime_ownership.release_runtime_tenancy(handle)

    _pass(FakeManager({}))

    assert stops == []


def test_a_job_on_a_companion_is_stopped_only_while_a_subagent_claims_it(host, stops) -> None:
    _runtime(host, 300)
    _shell_tree(host, 300, 310, 2300.0)
    engine = _Engine(300)
    manager = FakeManager({})
    manager.companions = [(engine, 300)]

    _pass(manager)
    assert stops == []

    _claim(engine, "subagent:a")
    _pass(manager)
    assert [chosen.root_pid for chosen, _protected in stops] == [310]


def test_two_subagents_of_one_chat_tell_it_once(host, stops) -> None:
    _runtime(host, 300)
    _shell_tree(host, 300, 310, 2300.0)
    engine = _Engine(300)
    _claim(engine, "subagent:a")
    _claim(engine, "subagent:b")
    manager = FakeManager({})
    manager.memory_guard_chat = lambda _key: CHAT

    _pass(manager)

    assert [key for key, _notice, _summary in manager.told] == [CHAT]


def test_a_subagent_on_its_chats_own_engine_changes_nothing(host, stops) -> None:
    _runtime(host, 100)
    _pytest_tree(host, 100, 110, 1500.0)
    _claim(_Engine(100), "subagent:a")
    manager = FakeManager({CHAT: 100})

    assert session_memory_guard_hold.inputs_of(manager).tenants == {100: [CHAT]}


def test_a_subagent_with_no_known_chat_stands_for_itself(host) -> None:
    _claim(_Engine(300), "subagent:a")
    manager = FakeManager({})
    manager.memory_guard_chat = lambda _key: ""

    assert session_memory_guard_hold.inputs_of(manager).tenants == {300: ["subagent:a"]}


def _run(run_id: str, **keys: str) -> SimpleNamespace:
    return SimpleNamespace(id=run_id, conversation_key="", done=False, **keys)


def test_the_dashboard_names_the_chat_a_subagents_spawn_tree_started_from() -> None:
    nested = _run("b", parent_session_key="subagent:a", root_session_key=CHAT)
    state = SimpleNamespace(
        sessions=SimpleNamespace(), subagents=SimpleNamespace(all_agents=[nested])
    )
    wire_memory_guard(state)  # type: ignore[arg-type]
    chat_of = state.sessions.memory_guard_chat

    assert chat_of("subagent:b") == CHAT
    assert chat_of("subagent:gone") == ""
    assert chat_of("slack:1.2") == "slack:1.2"


def test_a_chat_lookup_that_fails_does_not_end_the_pass() -> None:
    state = SimpleNamespace(sessions=SimpleNamespace(), subagents=None)
    wire_memory_guard(state)  # type: ignore[arg-type]

    assert state.sessions.memory_guard_chat("subagent:a") == ""
