"""A change to more than one chat's approval mode, and the chats that are missing then.

A chat is missing for the moments a start needs to bring it back, or for as long as its file
cannot be read. What the person set is true for it when the answer says so: it does not come
back with more, and what a conductor was given reaches its workers that come back later.
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from restore_window_helpers import (
    A,
    B,
    C,
    HeldRestore,
    close_tab,
    next_start,
    open_bot_thread,
    restore,
    restore_cfg,
    saved_home,
    write_chat,
)
from test_modes_while_chats_come_back import (  # noqa: F401 - two are fixtures
    _after_a_kill,
    _client,
    _every_mode_is_permitted,
    _give,
    _kept,
    _mode,
    _own_yolo,
    _post,
    _previous_process,
)

from kiro_crew import execution_context
from kiro_crew.dashboard import (
    approval_inheritance,
    chat_persistence,
    chat_trust_restart,
    chat_yolo,
    crewmate_approval,
    late_press,
    mode_scope,
    owed_tabs,
    pending_modes,
)
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import (
    session_control,
)
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.dashboard.handlers import api_kirocrew_agent_update
from kiro_crew.dashboard.server_runtime import inherited_trust
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.testing.wait import await_until, until_parked


@pytest.fixture
def home(tmp_path, monkeypatch):
    return saved_home(tmp_path, monkeypatch)


@contextlib.contextmanager
def _unreadable(state, monkeypatch, key: str):
    """Another program holds the file of chat *key*."""
    real = state.conversation_log.get_metadata_status
    with monkeypatch.context() as held:
        held.setattr(
            state.conversation_log,
            "get_metadata_status",
            lambda asked: ({}, False) if asked == _history_key_for(key) else real(asked),
        )
        yield


async def _start_without(home, monkeypatch, key: str):
    """A start that is over and could not read chat *key*."""
    state = next_start(home)
    with _unreadable(state, monkeypatch, key):
        await restore(state)
    assert key not in state._slots and owed_tabs.over(state)
    return state


def _worker_of_a_conductor(home, monkeypatch) -> None:
    """Chat B was dispatched by chat A."""
    monkeypatch.setattr(session_control, "_creation_parent", lambda key: A if key == B else "")
    monkeypatch.setattr(
        approval_inheritance, "_verified_child", lambda child, parent: child.key == B
    )
    write_chat(home, B, created_by=A)


async def _own_mode_on_the_worker(home, mode: str) -> None:
    """The last gateway stopped with worker B on *mode*, picked in it by the owner."""
    before = next_start(home)
    await restore(before)
    _give(before, B, mode)
    before.get_slot(B)._posture_inherited = False
    assert await asyncio.to_thread(chat_trust_restart.record, before)


def _worker_of_a_bot(monkeypatch, bot: str) -> list[str]:
    """Chat B runs as a worker of *bot*, by its execution record. Returns the keys asked."""
    marker = SimpleNamespace(template_id=MATE_WORKER_AGENT, selection_kind="template")
    real_read = execution_context.read_session_execution
    real_name = crewmate_approval.crewmate_name_for
    asked: list[str] = []

    def _read(key, *args, **kwargs):
        asked.append(str(key))
        return marker if B in str(key) else real_read(key, *args, **kwargs)

    monkeypatch.setattr(execution_context, "read_session_execution", _read)
    monkeypatch.setattr(
        crewmate_approval,
        "crewmate_name_for",
        lambda config, execution: bot if execution is marker else real_name(config, execution),
    )
    return asked


async def _set_the_bots_mode(state, bot: str, mode: str):
    app = _make_app(state)
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    async with TestClient(TestServer(app)) as client:
        response = await client.put(f"/api/agents/{bot}", json={"approval_mode": mode})
        return response.status, await response.json()


# ── All chats, before the start knows what was kept ──


@pytest.mark.asyncio
@pytest.mark.usefixtures("_own_yolo")
async def test_a_press_waits_until_what_was_kept_is_known(home, monkeypatch):
    """The gateway answers before it has read the kept modes. A press then has nothing to
    end yet, so it waits those moments: every chat it reaches is on Normal from its answer
    on, and a kill right after it brings nothing back."""
    await _previous_process(home, a="trust", b="trust", c="trust")
    assert chat_yolo.set_available(True)
    assert chat_yolo.arm(f"dashboard:{B}", B)
    chat_yolo._reset_for_tests()
    state = next_start(home)
    chat_trust_restart.expect_record(state)
    async with _client(state) as client:
        press = asyncio.create_task(
            client.post("/api/chat/all-chats-mode", json={"mode": "normal"})
        )
        await until_parked(getattr(state, pending_modes._READ_ATTR), describe=lambda: press)
        async with HeldRestore(state, monkeypatch, at=B) as held:
            response = await await_until(press, what="the press")
            assert response.status == 200, await response.text()
            assert _mode(state, A) == ""
            assert [_kept(key) for key in (A, B, C)] == [None] * 3
            assert not chat_yolo.live(f"dashboard:{B}")
            await held.go()
    assert [_mode(state, key) for key in (A, B, C)] == [""] * 3
    again = await _after_a_kill(home, monkeypatch)
    assert [_mode(again, key) for key in (A, B, C)] == [""] * 3


@pytest.mark.asyncio
async def test_a_mode_picked_while_a_press_waits_is_newer_than_the_press(home, monkeypatch):
    """The press stands behind another one while the person puts a chat back on Normal."""
    state = next_start(home)
    async with _client(state) as client, HeldRestore(state, monkeypatch, at=C) as held:
        turn = mode_scope._all_chats_lock(state)
        async with turn:
            press = asyncio.create_task(
                client.post("/api/chat/all-chats-mode", json={"mode": "trust"})
            )
            await until_parked(turn, describe=lambda: press)
            status, _ = await _post(client, "/api/chat/mode", mode="normal", slot=A)
            assert status == 200
        response = await await_until(press, what="the press")
        assert response.status == 200, await response.text()
        await held.go()
    assert [_mode(state, key) for key in (A, B, C)] == ["normal", "trust", "trust"]


@pytest.mark.asyncio
async def test_a_press_is_refused_while_what_was_kept_stays_unknown(home, monkeypatch):
    await _previous_process(home, b="trust")
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    state = next_start(home)
    chat_trust_restart.expect_record(state)
    async with _client(state) as client:
        status, answer = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert (status, answer["code"]) == (409, "session_loading")
        # Off reaches no open chat, so there is nothing to wait for.
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode="off")
        assert status == 200
    # Refused means nothing was done.
    assert _kept(B) == "trust"


# ── All chats, while a chat has its slot and not its mode ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kept, pressed, ends_on",
    [
        ("trust", "normal", ""),
        ("trust", "trust_reads", "trust_reads"),
        ("normal", "trust", "trust"),
    ],
)
async def test_a_press_between_a_workers_slot_and_the_mode_that_is_its_own(
    home, monkeypatch, kept, pressed, ends_on
):
    """Until its mode is back the worker's slot says that it follows its creator, and a press
    passes over those that do."""
    _worker_of_a_conductor(home, monkeypatch)
    await _own_mode_on_the_worker(home, kept)
    reached, go = asyncio.Event(), asyncio.Event()
    real = chat_persistence._recover_mcp_app_claims_async

    async def _park(slot, files):
        if slot.key == B:
            reached.set()
            await go.wait()
        await real(slot, files)

    monkeypatch.setattr(chat_persistence, "_recover_mcp_app_claims_async", _park)
    state = next_start(home)
    task = asyncio.create_task(srv._restore_dashboard_sessions(state, restore_cfg()))
    await await_until(reached, what="the chat's slot")
    assert B in state._slots and _mode(state, B) == ""
    async with _client(state) as client:
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode=pressed)
        assert status == 200
        go.set()
        await await_until(task, what="the restore")
    assert _mode(state, B) == ends_on
    assert state.get_slot(B)._mode_own_pick is False


# ── All chats, and a chat this start could not read ──


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed, ends_on", [("normal", ""), ("trust_reads", "trust_reads")])
async def test_a_press_reaches_a_chat_that_opens_long_after_it(home, monkeypatch, pressed, ends_on):
    await _previous_process(home, a="trust", b="trust")
    state = await _start_without(home, monkeypatch, B)
    async with _client(state) as client:
        status, answer = await _post(client, "/api/chat/all-chats-mode", mode=pressed)
        assert (status, answer["later"]) == (200, 0)
        assert _kept(B) == (ends_on or None)
        assert (await client.get(f"/api/chat/slots/{B}")).status == 200
    assert _mode(state, B) == ends_on


@pytest.mark.asyncio
async def test_a_refused_press_leaves_the_mode_of_a_chat_that_could_not_be_read(home, monkeypatch):
    async def _cannot(*_args, **_kwargs):
        raise OSError("read-only")

    await _previous_process(home, b="trust")
    state = await _start_without(home, monkeypatch, B)
    monkeypatch.setattr(mode_scope, "_write_default", _cannot)
    async with _client(state) as client:
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert status == 500
        assert (await client.get(f"/api/chat/slots/{B}")).status == 200
    assert _mode(state, B) == "trust"


@pytest.mark.asyncio
@pytest.mark.usefixtures("_own_yolo")
async def test_a_press_ends_the_own_yolo_of_a_chat_that_could_not_be_read(home, monkeypatch):
    await _previous_process(home)
    assert chat_yolo.set_available(True)
    assert chat_yolo.arm(f"dashboard:{B}", B)
    chat_yolo._reset_for_tests()
    state = await _start_without(home, monkeypatch, B)
    assert chat_yolo.live(f"dashboard:{B}")
    async with _client(state) as client:
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert status == 200
        assert not chat_yolo.live(f"dashboard:{B}")


# ── All chats never touches a Bot's sessions ──


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [True, False], ids=["missing", "back"])
async def test_a_press_leaves_a_bots_worker_alone_whenever_it_comes(home, monkeypatch, missing):
    _worker_of_a_bot(monkeypatch, "scout")
    await _previous_process(home, b="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        if not missing:
            await held.go()
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert status == 200
        assert _kept(B) == "trust"
        if missing:
            await held.go()
    assert _mode(state, B) == "trust"


@pytest.mark.asyncio
async def test_a_chat_whose_owner_cannot_be_read_is_not_taken_for_a_bots(home, monkeypatch):
    def _refuse(_key, *_args, **_kwargs):
        raise OSError("locked")

    await _previous_process(home, b="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        with monkeypatch.context() as locked:
            locked.setattr(execution_context, "read_session_execution", _refuse)
            status, _ = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert status == 200
        assert _kept(B) is None
        await held.go()
    assert _mode(state, B) == ""


@pytest.mark.asyncio
async def test_a_press_with_every_chat_back_reads_no_record_of_a_missing_one(home, monkeypatch):
    asked = _worker_of_a_bot(monkeypatch, "scout")
    await _previous_process(home, a="trust")
    state = next_start(home)
    await restore(state)
    asked.clear()
    assert await late_press.bots_chats(state, "normal") == frozenset()
    assert asked == []


# ── A Bot's own mode ──


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [True, False], ids=["missing", "back"])
async def test_a_bots_new_mode_reaches_a_worker_that_is_not_back(home, monkeypatch, missing):
    # The Bot's thread is on no tab, so the save has nothing to wait for.
    open_bot_thread(home, "scout")
    close_tab(home, "member-scout")
    _worker_of_a_bot(monkeypatch, "scout")
    await _previous_process(home, b="trust", c="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        if not missing:
            await held.go()
            assert _mode(state, B) == "trust"
        status, answer = await _set_the_bots_mode(state, "scout", "normal")
        assert status == 200, answer
        assert _kept(B) != "trust"
        if missing:
            assert B not in state._slots
            await held.go()
    assert _mode(state, B) in ("", "normal")
    # Somebody else's chat keeps what it had.
    assert _mode(state, C) == "trust"


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["thread", "worker"])
async def test_a_bots_new_mode_reaches_a_session_this_start_could_not_read(home, monkeypatch, who):
    thread = open_bot_thread(home, "scout")
    _worker_of_a_bot(monkeypatch, "scout")
    before = next_start(home)
    await restore(before)
    missing = thread if who == "thread" else B
    for key in (missing, C):
        _give(before, key, "trust")
    assert await asyncio.to_thread(chat_trust_restart.record, before)
    state = next_start(home)
    with _unreadable(state, monkeypatch, missing):
        await restore(state)
        # The save is not held back by a file that cannot be read.
        status, answer = await _set_the_bots_mode(state, "scout", "normal")
        assert status == 200, answer
        assert [_kept(key) for key in (missing, C)] == [None, "trust"]
    async with _client(state) as client:
        assert (await client.get(f"/api/chat/slots/{missing}")).status == 200
    assert _mode(state, missing) in ("", "normal")
    assert _mode(state, C) == "trust"


@pytest.mark.asyncio
async def test_a_session_whose_owner_cannot_be_read_gives_no_mode_back(home, monkeypatch):
    def _refuse(_key, *_args, **_kwargs):
        raise OSError("locked")

    await _previous_process(home, b="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        with monkeypatch.context() as locked:
            locked.setattr(execution_context, "read_session_execution", _refuse)
            await pending_modes.end_for_bot(state, "scout")
        await held.go()
        assert _mode(state, B) == ""
        report = chat_trust_restart.report_task(state)
        assert report is not None, "the person is told that Trust is off"
        await await_until(report, what="the report")


# ── A conductor's new mode, and its worker that comes back later ──


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["one chat", "all chats"])
@pytest.mark.parametrize("mode", ["trust", "trust_reads"])
async def test_a_mode_given_to_a_conductor_reaches_the_worker_that_comes_back_later(
    home, monkeypatch, how, mode
):
    _worker_of_a_conductor(home, monkeypatch)
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        if how == "one chat":
            status, answer = await _post(client, "/api/chat/mode", mode=mode, slot=A)
        else:
            status, answer = await _post(client, "/api/chat/all-chats-mode", mode=mode)
        assert status == 200, answer
        await held.go()
    assert [_mode(state, key) for key in (A, B)] == [mode, mode]
    assert state.get_slot(B)._posture_inherited is True
    # What a sub-agent of the worker is admitted by.
    stored = dict(call.args for call in state.sessions.set_approval_policy.call_args_list)
    assert stored[f"dashboard:{B}"] == ("auto" if mode == "trust" else "")


@pytest.mark.asyncio
async def test_the_newest_mode_of_a_conductor_is_the_one_that_is_handed_down(home, monkeypatch):
    _worker_of_a_conductor(home, monkeypatch)
    await _previous_process(home, a="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        for mode in ("trust_reads", "trust", "normal"):
            status, _ = await _post(client, "/api/chat/mode", mode=mode, slot=A)
            assert status == 200
        await held.go()
    assert [_mode(state, key) for key in (A, B)] == ["normal", ""]


@pytest.mark.asyncio
async def test_a_worker_with_a_mode_of_its_own_keeps_it(home, monkeypatch):
    _worker_of_a_conductor(home, monkeypatch)
    await _own_mode_on_the_worker(home, "normal")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        status, _ = await _post(client, "/api/chat/mode", mode="trust", slot=A)
        assert status == 200
        await held.go()
    assert [_mode(state, key) for key in (A, B)] == ["trust", "normal"]


# ── A policy that is lifted again ──


@pytest.mark.asyncio
async def test_a_denied_mode_does_not_come_back_with_a_late_chat_of_its_session(home, monkeypatch):
    from kiro_crew.dashboard import chat_utils

    await _previous_process(home, a="trust")
    state = next_start(home)
    real = chat_utils.effective_session_key

    def _shared(slot):
        first = state.get_slot(A)
        return real(first) if slot.key == C and first is not None else real(slot)

    monkeypatch.setattr(chat_utils, "effective_session_key", _shared)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        assert _mode(state, A) == "trust"
        await asyncio.to_thread(
            inherited_trust._drop_policy_denied_trust, state, frozenset({"trust"})
        )
        # The policy allows Trust again before the other chat is back.
        await held.go()
    assert [state.get_slot(key)._trust for key in (A, C)] == [False, False]


@pytest.mark.asyncio
async def test_a_late_chat_of_a_session_takes_the_mode_the_first_one_holds(home, monkeypatch):
    from kiro_crew.dashboard import chat_utils

    await _previous_process(home, a="trust")
    state = next_start(home)
    real = chat_utils.effective_session_key

    def _shared(slot):
        first = state.get_slot(A)
        return real(first) if slot.key == C and first is not None else real(slot)

    monkeypatch.setattr(chat_utils, "effective_session_key", _shared)
    await restore(state)
    assert [state.get_slot(key)._trust for key in (A, C)] == [True, True]
