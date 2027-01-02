"""What the startup restore does once for all chats instead of once for each of them.

The config and the agent-to-model map are read once, off the loop, for both passes; the
open-slot set is published key by key and in full at the end; and a slot's aliases are
looked up in an index whose answers are the ones the search over every slot gives.
"""

from __future__ import annotations

import asyncio
import json
import threading

import pytest
from chat_test_helpers import _make_state
from open_slots_persistence_helpers import _seed_session

from kiro_crew import session_surface
from kiro_crew.dashboard import chat_persistence, chat_utils, transcript_binding
from kiro_crew.dashboard.chat_utils import slot_transcript_key
from kiro_crew.dashboard.slot_persistence.restore_inputs import RestoreReads

OPEN = ["chat-1-a", "chat-2-b", "chat-3-c"]
FILED = "chat-9-filed"


@pytest.fixture(autouse=True)
def _own_registries(_floor_monkeypatch):
    """No loop service runs yet, and the process-wide surface registry starts empty."""
    _floor_monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    _floor_monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset())
    _floor_monkeypatch.setattr(session_surface, "_dashboard_tabs", frozenset())


def _home(tmp_path, monkeypatch, *, model: str | None):
    """Three open tabs and one filed chat, and the state of the next start."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    for name in (*OPEN, FILED):
        _seed_session(seed, name)
        fields = {"folder_id": "f1"} if name == FILED else {}
        if model is not None:
            fields["model"] = model
        if fields:
            seed.conversation_log.update_metadata(slot_transcript_key(name), fields)
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": OPEN}), encoding="utf-8")
    return _make_state(tmp_path / "sessions")


def _spy(monkeypatch, name: str) -> list[int]:
    """The thread of each call of ``chat_persistence.<name>``."""
    threads: list[int] = []
    real = getattr(chat_persistence, name)

    def _recorded(*args, **kwargs):
        threads.append(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(chat_persistence, name, _recorded)
    return threads


async def _both_passes(state) -> None:
    reads = RestoreReads()
    assert await chat_persistence.restore_open_slots_async(state, reads=reads) == len(OPEN)
    assert await chat_persistence.restore_recent_sessions_async(state, 0, reads=reads) == 1
    assert set(state._slots) == {*OPEN, FILED}


@pytest.mark.parametrize(
    ("model", "maps"), [(None, 1), ("", 0)], ids=["legacy lines", "lines that name a model"]
)
def test_the_config_and_the_model_map_are_read_once_off_the_loop(
    tmp_path, monkeypatch, model, maps
):
    """A line with a ``model`` key, an empty one included, never asks for the map."""
    state = _home(tmp_path, monkeypatch, model=model)
    configs = _spy(monkeypatch, "_load_restore_cfg")
    built = _spy(monkeypatch, "_build_kiro_model_map")

    asyncio.run(_both_passes(state))

    assert len(configs) == 1 and len(built) == maps
    assert threading.get_ident() not in {*configs, *built}


def test_a_targeted_rehydrate_reads_the_config_off_the_loop(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch, model="")
    configs = _spy(monkeypatch, "_load_restore_cfg")

    slot = asyncio.run(chat_persistence.rehydrate_slot_from_history_async(state, OPEN[0]))

    assert slot is not None and len(configs) == 1
    assert threading.get_ident() not in configs


def test_the_recent_pass_leaves_the_listing_index_built(tmp_path, monkeypatch):
    """The first Older Sessions listing then opens no transcript a second time."""
    state = _home(tmp_path, monkeypatch, model="")
    asyncio.run(_both_passes(state))
    assert state.conversation_log._listing_index._built


def test_the_open_slot_set_is_published_in_full_once(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch, model="")
    refreshes: list[int] = []
    monkeypatch.setattr(state, "push_listing_refresh", lambda: refreshes.append(1))
    keys = {f"dashboard:{name}" for name in (*OPEN, FILED)}
    surfaced: list[frozenset[str]] = []

    async def _seen(_key: str) -> None:
        surfaced.append(session_surface.dashboard_surfaced_keys())

    async def _run() -> None:
        await chat_persistence.restore_open_slots_async(state, on_restored=_seen)
        # Each tab is published as it is built, with nothing sent to the listing yet.
        assert [len(found) for found in surfaced] == [1, 2, 3]
        assert state.sessions.set_active_dashboard_slots.call_count == 0
        assert refreshes == []
        await chat_persistence.restore_recent_sessions_async(state, 0)

    asyncio.run(_run())

    added = [call.args[0] for call in state.sessions.add_active_dashboard_slot.call_args_list]
    assert sorted(added) == sorted(keys)
    state.sessions.set_active_dashboard_slots.assert_called_once_with(keys)
    assert session_surface.dashboard_surfaced_keys() == keys
    assert session_surface.dashboard_tab_name(f"dashboard:{FILED}") == FILED
    assert refreshes == [1]


def test_a_tab_on_another_session_is_published_under_it_as_soon_as_it_is_back(
    tmp_path, monkeypatch
):
    """Its saved line names the session. While the other chats come back, its sub-agents and the
    directives of its agent look the tab up by that name."""
    token = "0f3c5a9e7b2d4c18a6e0f1b2c3d4e5f6"
    linked = {
        "cron-1a2b3c4d": "cron:1a2b3c4d",
        f"task-review-{token}": f"taskrunner:nightly:chat:{token}",
    }
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    saved = _make_state(tmp_path / "sessions")
    saved.open_slots_restored = True
    for name, session in linked.items():
        slot = saved.get_or_create_slot(name, linked_session_key=session)
        slot.append("user", "tick")
        saved.flush_slot_now(slot)
    saved._persist_open_slots()
    monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset())
    monkeypatch.setattr(session_surface, "_dashboard_tabs", frozenset())
    state = _make_state(tmp_path / "sessions")
    found: dict[str, str] = {}

    async def _back(key: str) -> None:
        found[key] = session_surface.dashboard_tab_name(linked[key])

    asyncio.run(chat_persistence.restore_open_slots_async(state, on_restored=_back))
    assert found == {name: name for name in linked}


def test_a_second_tab_on_one_session_is_published_with_every_slot_read(tmp_path, monkeypatch):
    """Which of two tabs a session is shown by takes both, so nothing is just added."""
    state = _make_state(tmp_path)
    state.restoring_open_slots = True
    state.get_or_create_slot("workflow-r1", linked_session_key="dashboard:chat-1-a")
    assert session_surface.dashboard_tab_name("dashboard:chat-1-a") == "workflow-r1"
    state.get_or_create_slot("chat-1-a")
    assert session_surface.dashboard_tab_name("dashboard:chat-1-a") == "chat-1-a"
    assert state.sessions.set_active_dashboard_slots.call_count == 1


def test_a_slot_added_to_the_live_set_is_owned_like_a_published_one(monkeypatch):
    from kiro_crew.session import SessionManager

    one, all_at_once = SessionManager.__new__(SessionManager), SessionManager.__new__(
        SessionManager
    )
    keys = ["dashboard:a", "taskrunner:t:chat:x", "slack:1.1"]
    for key in keys:
        one.add_active_dashboard_slot(key)
    all_at_once._sessions = {}
    all_at_once.set_active_dashboard_slots(set(keys))
    assert one._active_dashboard_slots == all_at_once._active_dashboard_slots == set(keys)
    owned = {"dashboard:a", "taskrunner:t:chat:x"}
    assert one._cleanup_state_boundary().slot_owned_keys == owned
    assert all_at_once._cleanup_state_boundary().slot_owned_keys == owned


# ── The alias index ──

#: One transcript shown by several tabs, one tab that leaves it, and tabs of their own.
_BUILDS = [
    ("chat-1-a", ""),
    ("workflow-r1", "dashboard:chat-1-a"),
    ("chat-2-b", ""),
    ("cron-j1", "cron:j1"),
    ("cron-j1-again", "cron:j1"),
    ("workflow-r2", "dashboard:chat-1-a"),
]


def _groups(state) -> set[frozenset[str]]:
    held: dict[int, set[str]] = {}
    for name, slot in state._slots.items():
        held.setdefault(id(slot._binding), set()).add(name)
    return {frozenset(names) for names in held.values()}


def _build(state) -> None:
    for name, linked in _BUILDS:
        slot = state.get_or_create_slot(name, linked_session_key=linked)
        slot.project = f"/{name}"
    # One tab is closed and one moves to a transcript of its own.
    state._slots.pop("workflow-r1")
    moved = state._slots["workflow-r2"]
    moved.linked_session_key = "workflow:r2"
    transcript_binding.bind_transcript(state, moved)
    moved.project = "/moved"
    state.get_or_create_slot("chat-1-late", linked_session_key="dashboard:chat-1-a")


def test_an_indexed_build_shares_what_a_searched_one_shares(tmp_path):
    searched, indexed = _make_state(tmp_path / "a"), _make_state(tmp_path / "b")
    _build(searched)
    with transcript_binding.alias_index(indexed):
        _build(indexed)
        peers = {n: len(transcript_binding._peers(indexed, s)) for n, s in indexed._slots.items()}
    assert _groups(indexed) == _groups(searched)
    assert _groups(searched) == {
        frozenset({"chat-1-a", "chat-1-late"}),
        frozenset({"chat-2-b"}),
        frozenset({"cron-j1", "cron-j1-again"}),
        frozenset({"workflow-r2"}),
    }
    assert {n: s.project for n, s in indexed._slots.items()} == {
        n: s.project for n, s in searched._slots.items()
    }
    assert peers == {
        n: len(transcript_binding._peers(searched, s)) for n, s in searched._slots.items()
    }


def test_the_index_holds_the_slots_that_were_there_before_it(tmp_path):
    state = _make_state(tmp_path)
    first = state.get_or_create_slot("chat-1-a")
    with transcript_binding.alias_index(state):
        joined = state.get_or_create_slot("workflow-r1", linked_session_key="dashboard:chat-1-a")
        assert joined._binding is first._binding
    assert transcript_binding._index_of(state) is None


def test_a_restored_tab_reads_no_other_slot(tmp_path, monkeypatch):
    """Building the last of many tabs asks no slot but its own for its transcript."""
    state = _make_state(tmp_path)
    state.restoring_open_slots = True
    asked: list[str] = []
    real = chat_utils.slot_history_key

    def _asked(slot):
        asked.append(slot.key)
        return real(slot)

    # As the restore holds it: a list sent to the page reads every slot by nature.
    with state.suspend_slots_push(), transcript_binding.alias_index(state):
        for n in range(20):
            state.get_or_create_slot(f"chat-{n}-x")
        monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", _asked)
        state.get_or_create_slot("chat-20-x")
        assert set(asked) == {"chat-20-x"}


# ── The first line of a saved chat ──


def test_the_restore_takes_the_agent_record_from_the_line_it_has_read(tmp_path, monkeypatch):
    """A second read of that line opens every saved chat's file once more."""
    from kiro_crew import execution_context
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    state = _home(tmp_path, monkeypatch, model="")
    worker = "kirocrew-worker"
    execution_context.bind_session_execution(
        slot_transcript_key(OPEN[1]),
        ExecutionContext(
            None, MemoryStoreRef("default"), "template", worker, selection_name=worker
        ),
    )
    monkeypatch.setattr(execution_context, "_LIVE_EXECUTIONS", {})
    again: list[str] = []
    real = execution_context._session_record_state
    monkeypatch.setattr(
        execution_context, "_session_record_state", lambda key: (again.append(key), real(key))[1]
    )
    asyncio.run(_both_passes(state))
    assert state._slots[OPEN[1]].agent == worker
    assert again == []


def test_a_chat_on_another_session_reads_that_sessions_record(tmp_path, monkeypatch):
    """Its own line says nothing about the agent the linked session runs."""
    from kiro_crew import execution_context
    from kiro_crew.dashboard.slot_persistence.restore_inputs import _restored_agent_name
    from kiro_crew.history import ConversationLog

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    asked: list[str] = []
    monkeypatch.setattr(
        execution_context,
        "_session_record_state",
        lambda key: (asked.append(key), ({"agent": "x"}, execution_context.METADATA_LINE_READABLE))[
            1
        ],
    )
    line = {"agent": "kirocrew"}
    own = slot_transcript_key(OPEN[0])
    log, elsewhere = ConversationLog(), ConversationLog(tmp_path / "elsewhere")
    assert _restored_agent_name(own, line, line_of=(log, own)) == "kirocrew"
    assert asked == []
    assert _restored_agent_name("workflow:run-1", line, line_of=(log, own)) == "kirocrew"
    # Nor does a line in another folder, where no execution record is kept.
    assert _restored_agent_name(own, line, line_of=(elsewhere, own)) == "kirocrew"
    assert asked == ["workflow:run-1", own]
