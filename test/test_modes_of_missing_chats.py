"""A change to more than one chat's approval mode, and the chats that are missing then.

A chat is missing for the moments a start needs to bring it back, or for as long as its file
cannot be read. What the person set is true for it when the answer says so: it does not come
back with more, and what a conductor was given reaches its workers that come back later.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
    waits_for,
    write_chat,
)
from test_modes_while_chats_come_back import (  # noqa: F401 - two are fixtures
    _after_a_kill,
    _answer,
    _client,
    _every_mode_is_permitted,
    _give,
    _kept,
    _mode,
    _own_yolo,
    _pick_in_b,
    _post,
    _previous_process,
)

from kiro_crew import execution_context
from kiro_crew.dashboard import (
    approval_inheritance,
    boot_tabs,
    chat_handlers,
    chat_persistence,
    chat_trust_restart,
    chat_yolo,
    crewmate_approval,
    late_press,
    mode_scope,
    owed_tabs,
    pending_modes,
    screen_restore,
)
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import (
    session_control,
)
from kiro_crew.dashboard.chat_api import slot_effort
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.dashboard.handlers import api_kirocrew_agent_update
from kiro_crew.dashboard.server_runtime import inherited_trust
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.slack.code_channels import approval_picker
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, until_parked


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


def _worker_of_a_bot(monkeypatch, bot: str, chat: str = B) -> list[str]:
    """*chat* runs as a worker of *bot*, by its execution record. Returns the keys asked."""
    marker = SimpleNamespace(template_id=MATE_WORKER_AGENT, selection_kind="template")
    real_read = execution_context.read_session_execution
    real_name = crewmate_approval.crewmate_name_for
    asked: list[str] = []

    def _read(key, *args, **kwargs):
        asked.append(str(key))
        return marker if chat in str(key) else real_read(key, *args, **kwargs)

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


@pytest.mark.asyncio
async def test_a_mode_picked_in_a_missing_chat_while_a_press_waits_for_that_read_is_newer(
    home, monkeypatch
):
    await _previous_process(home)
    state = next_start(home)
    chat_trust_restart.expect_record(state)
    async with _client(state) as client:
        press = asyncio.create_task(client.post("/api/chat/all-chats-mode", json={"mode": "trust"}))
        await until_parked(getattr(state, pending_modes._READ_ATTR), describe=lambda: press)
        # Which chats come back is not known yet either.
        pick = asyncio.create_task(
            client.post("/api/chat/mode", json={"mode": "trust_reads", "slot": B})
        )
        await until_parked(state.owed_slot_keys_known, describe=lambda: pick)
        async with HeldRestore(state, monkeypatch, at=B) as held:
            assert await _answer(press) == (200, "")
            await held.go()
            assert await _answer(pick) == (200, "")
    assert [_mode(state, key) for key in (A, B, C)] == ["trust", "trust_reads", "trust"]


# ── A pick in one chat, before the start knows what was kept ──


async def _chat_a_is_back_first(home):
    """A staged start: the page shows chat A, and what was kept is not read yet."""
    state = next_start(home)
    chat_trust_restart.expect_record(state)
    boot_tabs.kick(state)
    screen_restore.begin(state, contextlib.nullcontext)
    assert await owed_tabs.wait_for_tab(state, A, FALLBACK_TIMEOUT_SECS) == owed_tabs.BUILT
    return state


async def _waits_or_is_over(state, pick: asyncio.Task) -> None:
    """Return once *pick* waits for the read of what was kept, or has its answer."""
    read = getattr(state, pending_modes._READ_ATTR)
    waits = asyncio.create_task(until_parked(read, describe=lambda: pick))
    await asyncio.wait({pick, waits}, return_when=asyncio.FIRST_COMPLETED)
    waits.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("picked", ["normal", "trust_reads"])
@pytest.mark.parametrize("chat", ["the first chat", "a new chat"])
async def test_a_pick_waits_until_what_was_kept_is_known_and_ends_only_its_own(
    home, monkeypatch, picked, chat
):
    await _previous_process(home, a="trust", b="trust")
    state = await _chat_a_is_back_first(home)
    key = A if chat == "the first chat" else state.get_or_create_slot(origin="user").key
    async with _client(state) as client:
        pick = asyncio.create_task(
            client.post("/api/chat/mode", json={"mode": picked, "slot": key})
        )
        await _waits_or_is_over(state, pick)
        assert [_kept(A), _kept(B)] == ["trust", "trust"]
        async with HeldRestore(state, monkeypatch, at=B) as held:
            response = await await_until(pick, what="the pick")
            assert response.status == 200, await response.text()
            assert _mode(state, key) == picked
            await held.go()
    first = picked if key == A else "trust"
    assert [_mode(state, A), _mode(state, B)] == [first, "trust"]
    assert await asyncio.to_thread(chat_trust_restart.record, state)
    again = await _after_a_kill(home, monkeypatch)
    assert [_mode(again, A), _mode(again, B)] == [first, "trust"]


@pytest.mark.asyncio
async def test_normal_acts_though_what_was_kept_stays_unknown(home, monkeypatch):
    """What cannot be read cannot be told apart, so every chat asks again. A pick that lets
    more run changes nothing."""
    await _previous_process(home, a="trust", b="trust")
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    state = await _chat_a_is_back_first(home)
    async with _client(state) as client:
        status, answer = await _post(client, "/api/chat/mode", mode="trust_reads", slot=A)
        assert (status, answer["code"]) == (503, "mode_not_saved")
        assert [_kept(A), _kept(B)] == ["trust", "trust"]
        status, _ = await _post(client, "/api/chat/mode", mode="normal", slot=A)
        assert status == 200
    assert [_kept(A), _kept(B)] == [None, None]
    await restore(state)
    assert [_mode(state, A), _mode(state, B)] == ["normal", ""]


@pytest.fixture
def _kas(monkeypatch):
    """Every chat runs on a harness that offers Approve for me."""
    backend = next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))
    configured = AsyncMock(return_value=backend)
    monkeypatch.setattr(slot_effort, "_configured_backend_for_slot", configured)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_kas")
async def test_approve_for_me_turned_off_before_what_was_kept_is_known_stays_off(home, monkeypatch):
    await _previous_process(home, a="approve_for_me", b="trust")
    state = await _chat_a_is_back_first(home)
    async with _client(state) as client:
        off = asyncio.create_task(
            client.post(f"/api/chat/slots/{A}/approve-for-me", json={"enabled": False})
        )
        await _waits_or_is_over(state, off)
        async with HeldRestore(state, monkeypatch, at=B) as held:
            response = await await_until(off, what="the pick")
            assert response.status == 200, await response.text()
            assert [_kept(A), _kept(B)] == [None, "trust"]
            await held.go()
    assert [_mode(state, A), _mode(state, B)] == ["", "trust"]


def _press_a_card(state, client, key: str, action: str) -> tuple[asyncio.Future, asyncio.Task]:
    """A tool card of chat *key*, and the owner's press of *action* on it."""
    slot = state.get_slot(key)
    asked: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    card = json.dumps({"request_id": "req-1", "trust_grantable": "1"})
    slot.register_approval("req-1", asked, slot.append("permission", "Tool", card))
    body = {"action": action, "request_id": "req-1"}
    return asked, asyncio.create_task(client.post(f"/api/chat/slots/{key}/approve", json=body))


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", ["trust", "trust_reads"])
async def test_a_mode_pressed_on_a_card_before_what_was_kept_is_known_ends_only_its_own(
    home, monkeypatch, pressed
):
    await _previous_process(home, a="trust", b="trust", c="trust_reads")
    state = await _chat_a_is_back_first(home)
    async with _client(state) as client:
        asked, press = _press_a_card(state, client, A, pressed)
        await _waits_or_is_over(state, press)
        assert [_kept(B), _kept(C)] == ["trust", "trust_reads"]
        async with HeldRestore(state, monkeypatch, at=B) as held:
            assert await _answer(press) == (200, "")
            assert asked.result() == ("approved" if pressed == "trust" else "approved_trust_reads")
            await held.go()
    assert [_mode(state, B), _mode(state, C)] == ["trust", "trust_reads"]
    # The kept Trust did not come back over Reads, which the turn sets once it has the answer.
    assert _mode(state, A) == ("trust" if pressed == "trust" else "normal")


@pytest.mark.asyncio
@pytest.mark.parametrize("newer", ["in the chat", "in every chat"])
async def test_a_card_that_waits_for_that_read_gives_way_to_a_newer_mode(home, monkeypatch, newer):
    await _previous_process(home)
    state = await _chat_a_is_back_first(home)
    async with _client(state) as client:
        asked, press = _press_a_card(state, client, A, "trust")
        await _waits_or_is_over(state, press)
        path, body = (
            ("/api/chat/mode", {"mode": "normal", "slot": A})
            if newer == "in the chat"
            else ("/api/chat/all-chats-mode", {"mode": "normal"})
        )
        normal = asyncio.create_task(client.post(path, json=body))
        await until_parked(getattr(state, pending_modes._READ_ATTR), count=2)
        await restore(state)
        assert await _answer(normal) == (200, "")
        given_way = (409, "pick_superseded")
        # Every chat's mode may be written after the card's, and over it.
        assert await _answer(press) in ([given_way] + [(200, "")] * (newer == "in every chat"))
    assert _mode(state, A) in ("", "normal")


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", ["trust", "trust_reads"])
async def test_a_card_gives_no_mode_while_what_was_kept_stays_unknown(home, monkeypatch, pressed):
    await _previous_process(home, b="trust")
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    state = await _chat_a_is_back_first(home)
    async with _client(state) as client:
        asked, press = _press_a_card(state, client, A, pressed)
        assert await _answer(press) == (409, "session_loading")
        assert not asked.done(), "the card can be answered again"
        assert (_mode(state, A), _kept(B)) == ("", "trust")


@pytest.mark.asyncio
async def test_a_mode_set_from_a_channel_before_what_was_kept_is_known_ends_only_its_own(
    home, monkeypatch
):
    await _previous_process(home, a="trust", b="trust")
    state = await _chat_a_is_back_first(home)
    change = asyncio.create_task(
        approval_picker._apply(state, state.get_slot(A), "trust_reads", "U1")
    )
    await _waits_or_is_over(state, change)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        assert await await_until(change, what="the change") == (True, "")
        await held.go()
    assert [_mode(state, A), _mode(state, B)] == ["trust_reads", "trust"]


# ── A chat that has its slot and not its mode ──


@contextlib.asynccontextmanager
async def _chat_b_waits_for_its_mode(state, monkeypatch):
    """The restore, held where chat B has its slot and not the mode it kept."""
    reached, go = asyncio.Event(), asyncio.Event()
    real = chat_persistence._recover_mcp_app_claims_async

    async def _park(slot, files):
        if slot.key == B:
            reached.set()
            await go.wait()
        await real(slot, files)

    monkeypatch.setattr(chat_persistence, "_recover_mcp_app_claims_async", _park)
    task = asyncio.create_task(srv._restore_dashboard_sessions(state, restore_cfg()))
    await await_until(reached, what="the chat's slot")
    assert B in state._slots and _mode(state, B) == ""
    try:
        yield
    finally:
        go.set()
        await await_until(task, what="the restore")


async def _own_yolo_of_b(state, client) -> None:
    status, answer = await _post(client, "/api/chat/mode", mode="yolo", slot=B)
    assert status == 200, answer
    assert chat_yolo.live(f"dashboard:{B}")


async def _approve_for_me_off_in_b(state, client) -> None:
    status, answer = await _post(client, f"/api/chat/slots/{B}/approve-for-me", enabled=False)
    assert status == 200, answer


async def _press_a_card_in_b(state, client, action: str) -> str:
    """The owner presses *action* on a tool card of chat B. What its turn is told."""
    asked, press = _press_a_card(state, client, B, action)
    assert await _answer(press) == (200, "")
    return asked.result()


async def _trust_on_a_card_in_b(state, client) -> None:
    assert await _press_a_card_in_b(state, client, "trust") == "approved"


async def _reads_on_a_card_in_b(state, client) -> None:
    assert await _press_a_card_in_b(state, client, "trust_reads") == "approved_trust_reads"
    # What the chat's turn does with that answer.
    state.get_slot(B)._trust_reads = True


@pytest.mark.asyncio
@pytest.mark.usefixtures("_own_yolo", "_kas")
@pytest.mark.parametrize(
    "kept, pick, ends_on",
    [
        ("approve_for_me", _own_yolo_of_b, "normal"),
        # YOLO ends no Trust: the chat has it again once YOLO is off.
        ("trust", _own_yolo_of_b, "trust"),
        ("approve_for_me", _approve_for_me_off_in_b, ""),
        ("trust", _reads_on_a_card_in_b, "trust_reads"),
        ("trust_reads", _trust_on_a_card_in_b, "trust"),
    ],
)
async def test_the_mode_a_chat_kept_does_not_come_back_over_a_newer_pick_in_it(
    home, monkeypatch, kept, pick, ends_on
):
    await _previous_process(home, b=kept)
    assert chat_yolo.set_available(True)
    chat_yolo._reset_for_tests()
    state = next_start(home)
    async with _client(state) as client, _chat_b_waits_for_its_mode(state, monkeypatch):
        await pick(state, client)
    assert _mode(state, B) == ends_on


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
    state = next_start(home)
    async with _client(state) as client, _chat_b_waits_for_its_mode(state, monkeypatch):
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode=pressed)
        assert status == 200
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
async def test_a_refused_press_leaves_what_the_press_before_it_made_of_a_kept_mode(
    home, monkeypatch
):
    async def _cannot(*_args, **_kwargs):
        raise OSError("read-only")

    await _previous_process(home, b="trust")
    state = await _start_without(home, monkeypatch, B)
    async with _client(state) as client:
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode="trust_reads")
        assert status == 200
        monkeypatch.setattr(mode_scope, "_write_default", _cannot)
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert status == 500
        assert (await client.get(f"/api/chat/slots/{B}")).status == 200
    assert _mode(state, B) == "trust_reads"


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


@pytest.mark.asyncio
async def test_yolo_for_the_whole_gateway_reaches_a_chat_that_opens_long_after_it(
    home, monkeypatch
):
    await _previous_process(home, b="approve_for_me")
    state = await _start_without(home, monkeypatch, B)
    assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_GATEWAY) == ""
    assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_OFF) == ""
    assert _kept(B) is None
    async with _client(state) as client:
        assert (await client.get(f"/api/chat/slots/{B}")).status == 200
    assert _mode(state, B) == ""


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
@pytest.mark.parametrize(
    "who, missing",
    [
        ("thread", True),
        ("thread", False),
        # Nothing but the thread itself says whose it is.
        ("thread that never ran", True),
        ("worker", True),
        ("worker", False),
    ],
)
async def test_a_mode_picked_in_a_bots_session_stays_under_a_newer_press(
    home, monkeypatch, who, missing
):
    key = B if who == "worker" else open_bot_thread(home, "scout")
    if who != "thread that never ran":
        _worker_of_a_bot(monkeypatch, "scout", key)
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=key) as held, _client(state) as client:
        if not missing:
            await held.go()
        pick = asyncio.create_task(
            client.post("/api/chat/mode", json={"mode": "trust", "slot": key})
        )
        if missing:
            await waits_for(state, key, pick)
        else:
            await await_until(pick, what="the pick")
        assert (await _post(client, "/api/chat/all-chats-mode", mode="normal"))[0] == 200
        await held.go()
        assert await _answer(pick) == (200, "")
    assert _mode(state, key) == "trust"


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [True, False], ids=["missing", "back"])
async def test_a_mode_picked_in_a_worker_is_older_than_a_newer_press(home, monkeypatch, missing):
    """A pick ends the worker's following its creator, so the press reaches it."""
    _worker_of_a_conductor(home, monkeypatch)
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        if missing:
            pick = await _pick_in_b(state, client, "trust_reads")
        else:
            await held.go()
            assert (await _post(client, "/api/chat/mode", mode="trust_reads", slot=B))[0] == 200
        assert (await _post(client, "/api/chat/all-chats-mode", mode="normal"))[0] == 200
        await held.go()
        if missing:
            assert await _answer(pick) == (409, "pick_superseded")
    assert _mode(state, B) == ""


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
