"""Approval modes while the startup restore still brings chats back.

A kept mode belongs to one chat and waits for that chat. What would end the mode of an open
chat also ends the one an unbuilt chat still has on disk, before it is answered: a pick in
that chat, All chats, a policy. Nothing else does, and a process that ends in those moments
loses no mode and brings none back.
"""

from __future__ import annotations

import asyncio
import functools
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from restore_window_helpers import (
    A,
    B,
    C,
    HeldRestore,
    next_start,
    on_home,
    open_bot_thread,
    restore,
    saved_home,
    waits_for,
    write_chat,
)

from kiro_crew import approval_mode_policy, kept_grants
from kiro_crew.dashboard import (
    approve_for_me,
    chat_trust_restart,
    chat_yolo,
    late_press,
    mode_scope,
    owed_tabs,
)
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.server_runtime import inherited_trust
from kiro_crew.testing.wait import await_until

MODES = ("trust", "trust_reads", "approve_for_me", "normal")


@pytest.fixture(autouse=True)
def _every_mode_is_permitted(_floor_monkeypatch):
    permitted = approval_mode_policy.session_mode_permitted
    _floor_monkeypatch.setattr(
        approval_mode_policy,
        "session_mode_permitted",
        lambda mode: mode == "approve_for_me" or permitted(mode),
    )
    _floor_monkeypatch.setattr(approve_for_me, "approve_for_me_permitted", lambda: True)
    _floor_monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a: None)


@pytest.fixture
def home(tmp_path, monkeypatch):
    return saved_home(tmp_path, monkeypatch)


def _give(state, key: str, mode: str) -> None:
    """The owner's own pick of *mode* on chat *key*, as a picker leaves it."""
    slot = state.get_slot(key)
    slot._mode_own_pick = True
    if mode == "trust":
        slot._trust_owner_set = True
        slot._trust = True
    elif mode == "trust_reads":
        slot._trust_reads = True
    elif mode == "approve_for_me":
        approve_for_me.approve_for_me_keys(state).add(effective_session_key(slot))


def _mode(state, key: str) -> str:
    return chat_trust_restart._recorded_mode(state, state.get_slot(key))


async def _previous_process(home, **modes: str) -> dict:
    """A gateway in which the chats held *modes*, then stopped. Returns its record."""
    before = next_start(home)
    await restore(before)
    for name, mode in modes.items():
        _give(before, {"a": A, "b": B, "c": C}[name], mode)
    assert await asyncio.to_thread(chat_trust_restart.record, before)
    return _on_disk() or {}


def _on_disk() -> dict | None:
    return kept_grants.read_record(kept_grants.CHATS_RECORD, "chats")


def _kept(key: str) -> str | None:
    """The mode the record on disk would give chat *key* back."""
    for chat in (_on_disk() or {"chats": []})["chats"]:
        if chat["key"] == key:
            return chat["mode"] if chat["keep"] else None
    return None


async def _after_a_kill(home, monkeypatch):
    """The next start on what is on disk now: the process before it saved nothing more."""
    on_home(home, monkeypatch)
    again = next_start(home)
    await restore(again)
    return again


def _client(state) -> TestClient:
    app = _make_app(state)
    app.router.add_post("/api/chat/all-chats-mode", mode_scope.api_all_chats_mode)
    return TestClient(TestServer(app))


async def _post(client, path: str, **body) -> tuple[int, dict]:
    response = await await_until(asyncio.create_task(client.post(path, json=body)), what=path)
    return response.status, await response.json()


# ── A stop in the window ──


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
async def test_a_stop_in_the_window_loses_no_mode(home, monkeypatch, mode):
    record = await _previous_process(home, a=mode, b=mode, c=mode)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        assert _mode(state, A) == mode
        await asyncio.to_thread(state._flush_dirty_slots)
        await held.stop()
        await asyncio.to_thread(chat_trust_restart.record, state)
    assert _on_disk() == record
    again = await _after_a_kill(home, monkeypatch)
    assert [_mode(again, key) for key in (A, B, C)] == [mode] * 3
    assert again.get_slot(B)._trust_owner_set is (mode == "trust")


# ── A pick in one chat ──


@pytest.mark.asyncio
@pytest.mark.parametrize("picked", ["normal", "trust_reads"])
async def test_a_pick_in_one_chat_ends_no_other_chats_mode(home, monkeypatch, picked):
    await _previous_process(home, a="trust", b="trust", c="trust_reads")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B), _client(state) as client:
        status, _ = await _post(client, "/api/chat/mode", mode=picked, slot=A)
        assert status == 200
    again = await _after_a_kill(home, monkeypatch)
    assert [_mode(again, key) for key in (A, B, C)] == [picked, "trust", "trust_reads"]


@pytest.mark.asyncio
async def test_a_pick_in_a_new_chat_before_the_record_is_read_ends_no_mode(home):
    await _previous_process(home, b="trust")
    state = next_start(home)
    new = state.get_or_create_slot(origin="user")
    chat_trust_restart.note_mode_pick(state, new, "normal")
    assert _kept(B) == "trust"
    await restore(state)
    assert _mode(state, B) == "trust"


# ── All chats ──


@pytest.mark.asyncio
async def test_all_chats_normal_acts_at_once_and_no_chat_comes_back_above_it(home, monkeypatch):
    await _previous_process(home, a="trust", b="trust", c="approve_for_me")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        status, answer = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert (status, answer["applied"], answer["later"]) == (200, 1, 2)
        assert _mode(state, A) == ""
        # On disk before the answer, so a kill right after it brings nothing back.
        assert [_kept(key) for key in (A, B, C)] == [None] * 3
        await held.go()
        assert [_mode(state, key) for key in (A, B, C)] == [""] * 3
        assert chat_trust_restart.report_task(state) is None, "the owner's own choice, no loss"
    again = await _after_a_kill(home, monkeypatch)
    assert [_mode(again, key) for key in (A, B, C)] == [""] * 3


@pytest.mark.asyncio
async def test_all_chats_reads_lowers_a_kept_trust_and_raises_the_rest(home, monkeypatch):
    await _previous_process(home, b="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        status, answer = await _post(client, "/api/chat/all-chats-mode", mode="trust_reads")
        assert (status, answer["later"]) == (200, 2)
        assert [_kept(key) for key in (A, B)] == ["trust_reads", "trust_reads"]
        await held.go()
        assert [_mode(state, key) for key in (A, B, C)] == ["trust_reads"] * 3
        assert not any(state.get_slot(key)._mode_own_pick for key in (A, B, C))
        assert _kept(C) == "trust_reads"


@pytest.mark.asyncio
async def test_all_chats_trust_reaches_the_chats_that_come_back_later(home, monkeypatch):
    await _previous_process(home, c="normal")
    state = next_start(home)
    real = chat_trust_restart.restore_or_report

    async def _then_the_owner_picks_in_b(st, held_modes):
        await real(st, held_modes)
        pick = mode_scope.begin_pick(st, st.get_slot(B), own=True)
        st.get_slot(B)._trust_reads = True
        await mode_scope.after_pick(st, st.get_slot(B), owner_set=True, pick=pick)

    monkeypatch.setattr(chat_trust_restart, "restore_or_report", _then_the_owner_picks_in_b)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        status, answer = await _post(client, "/api/chat/all-chats-mode", mode="trust")
        assert (status, answer["applied"], answer["later"]) == (200, 1, 2)
        assert _kept(C) == "normal", "a press that lets more run takes nothing away"
        await held.go()
    # The newer pick in B wins; C takes the press though its Normal was its own pick.
    assert [_mode(state, key) for key in (A, B, C)] == ["trust", "trust_reads", "trust"]
    assert [state.get_slot(key)._mode_own_pick for key in (A, B, C)] == [False, True, False]


@pytest.mark.asyncio
async def test_a_newer_normal_for_every_chat_ends_a_press_still_on_its_way(home, monkeypatch):
    await _previous_process(home, b="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        await _post(client, "/api/chat/all-chats-mode", mode="trust")
        status, _ = await _post(client, "/api/chat/mode", mode="normal")
        assert status == 200
        assert _kept(B) is None
        await held.go()
    assert [_mode(state, key) for key in (A, B, C)] == [""] * 3


@pytest.mark.asyncio
async def test_all_chats_off_raises_no_chat_that_comes_back_later(home, monkeypatch):
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        await _post(client, "/api/chat/all-chats-mode", mode="trust")
        status, answer = await _post(client, "/api/chat/all-chats-mode", mode="off")
        assert (status, answer["later"]) == (200, 0)
        await held.go()
    # Off changes no open chat, so A keeps what the press gave it.
    assert [_mode(state, key) for key in (A, B, C)] == ["trust", "", ""]


@pytest.mark.asyncio
async def test_a_press_that_is_refused_leaves_the_kept_modes(home, monkeypatch):
    await _previous_process(home, b="trust", c="trust")

    async def _cannot(*_args, **_kwargs):
        raise OSError("read-only")

    state = next_start(home)
    monkeypatch.setattr(mode_scope, "_write_default", _cannot)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert status == 500
        await held.go()
    assert [_mode(state, key) for key in (B, C)] == ["trust", "trust"]


@pytest.mark.asyncio
async def test_a_pick_for_every_chat_that_lets_more_run_waits_for_every_chat(home, monkeypatch):
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        status, answer = await _post(client, "/api/chat/mode", mode="trust")
        assert (status, answer["code"]) == (409, "session_loading")
        assert _mode(state, A) == ""
        await held.go()
        status, _ = await _post(client, "/api/chat/mode", mode="trust")
        assert status == 200
    assert [_mode(state, key) for key in (A, B, C)] == ["trust"] * 3


# ── YOLO ──


@pytest.fixture
def _own_yolo():
    chat_yolo._reset_for_tests()
    yield
    chat_yolo._reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.usefixtures("_own_yolo")
async def test_all_chats_normal_ends_the_own_yolo_of_a_chat_that_is_not_back(home, monkeypatch):
    await _previous_process(home)
    assert chat_yolo.set_available(True)
    assert chat_yolo.arm(f"dashboard:{C}", C)
    chat_yolo._reset_for_tests()
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B), _client(state) as client:
        assert chat_yolo.live(f"dashboard:{C}")
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert status == 200
        assert not chat_yolo.live(f"dashboard:{C}")
        kept = kept_grants.read_record(kept_grants.CHAT_YOLO_RECORD, "chat_yolo")
        assert C not in json.dumps(kept)


@pytest.mark.asyncio
async def test_yolo_for_the_whole_gateway_ends_no_kept_mode(home, monkeypatch):
    await _previous_process(home, b="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        chat_trust_restart.note_mode_pick(state, None, "yolo")
        assert _kept(B) == "trust"
        await held.go()
    assert _mode(state, B) == "trust"


# ── A policy ──


@pytest.mark.asyncio
@pytest.mark.parametrize("before_the_record_is_read", [True, False], ids=["early", "in the window"])
async def test_a_mode_a_policy_denied_does_not_come_back_when_it_allows_it_again(
    home, monkeypatch, before_the_record_is_read
):
    await _previous_process(home, b="trust", c="trust_reads")
    state = next_start(home)
    deny = frozenset({"trust"})
    if before_the_record_is_read:
        inherited_trust._drop_policy_denied_trust(state, deny)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        if not before_the_record_is_read:
            await asyncio.to_thread(inherited_trust._drop_policy_denied_trust, state, deny)
        assert _kept(B) is None
        # The policy allows Trust again before the chat is back.
        await held.go()
        assert [_mode(state, key) for key in (B, C)] == ["", "trust_reads"]
        report = chat_trust_restart.report_task(state)
        assert report is not None, "the person is told that Trust is off"
        await await_until(report, what="the report")
        assert any("Trust mode was turned off" in m["content"] for m in state.get_slot(B).messages)
    again = await _after_a_kill(home, monkeypatch)
    assert [_mode(again, key) for key in (B, C)] == ["", "trust_reads"]


# ── A chat that could not be read ──


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", ["trust", "trust_reads"])
@pytest.mark.parametrize("denied", ["after the press", "while it came in"])
async def test_a_press_whose_mode_a_policy_denied_reaches_no_chat_that_comes_back_later(
    home, monkeypatch, pressed, denied
):
    """The policy allows the mode again before the chats are back: the open chat has lost it,
    and the others do not get it."""
    await _previous_process(home)
    state = next_start(home)
    deny = functools.partial(inherited_trust._drop_policy_denied_trust, state, frozenset({pressed}))
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        with monkeypatch.context() as policy:
            if denied == "while it came in":
                # The policy's hook has run by the time the press is noted.
                real = late_press.bots_chats

                async def _denies(*args):
                    await asyncio.to_thread(deny)
                    policy.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: False)
                    return await real(*args)

                policy.setattr(late_press, "bots_chats", _denies)
            status, _ = await _post(client, "/api/chat/all-chats-mode", mode=pressed)
            assert status == 200
            if denied == "after the press":
                await asyncio.to_thread(deny)
        await held.go()
    # What the open chat gets is decided on its own write.
    missing = (B, C) if denied == "while it came in" else (A, B, C)
    assert {_mode(state, key) for key in missing} == {""}


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", MODES)
async def test_yolo_for_the_whole_gateway_stays_on_when_an_older_press_ends(
    home, monkeypatch, pressed
):
    """It was turned on after the press, and the chats have the pressed mode under it, as on
    a gateway whose chats were all back. Approve for me it ends in every chat."""
    monkeypatch.setattr(mode_scope, "approve_for_me_eligible", _always)
    await _previous_process(home, b="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        assert (await _post(client, "/api/chat/all-chats-mode", mode=pressed))[0] == 200
        assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_GATEWAY) == ""
        await held.go()
    assert chat_yolo.scope() == chat_yolo.SCOPE_GATEWAY
    after = {_mode(state, key) or "normal" for key in (A, B, C)}
    assert after == {"normal" if pressed == "approve_for_me" else pressed}
    # The last policy written for each session: the workers of a chat under YOLO follow it.
    policies = dict(call.args for call in state.sessions.set_approval_policy.call_args_list)
    assert {policies[f"dashboard:{key}"] for key in (A, B, C)} == {"auto"}


async def _always(*_args) -> bool:
    return True


@pytest.mark.asyncio
async def test_a_chat_that_could_not_be_read_keeps_its_mode_until_it_opens(home, monkeypatch):
    from kiro_crew.dashboard import chat_persistence
    from kiro_crew.dashboard.chat_utils import _history_key_for

    await _previous_process(home, a="trust", b="trust")
    state = next_start(home)
    real = state.conversation_log.get_metadata_status
    with monkeypatch.context() as held_by_a_scanner:
        held_by_a_scanner.setattr(
            state.conversation_log,
            "get_metadata_status",
            lambda key: ({}, False) if key == _history_key_for(B) else real(key),
        )
        await restore(state)
    assert B not in state._slots
    assert await asyncio.to_thread(chat_trust_restart.record, state)
    assert [_kept(key) for key in (A, B)] == ["trust", "trust"]
    slot = await chat_persistence.rehydrate_slot_from_history_async(state, B)
    assert slot is not None and _mode(state, B) == "trust"
    # From here the live chat is what the record says of it.
    slot._trust = False
    slot._mode_own_pick = False
    assert await asyncio.to_thread(chat_trust_restart.record, state)
    assert _kept(B) is None


# ── A worker's own mode ──


@pytest.mark.asyncio
async def test_a_worker_whose_own_pick_was_normal_stays_there_under_a_trusted_conductor(
    home, monkeypatch
):
    from kiro_crew.dashboard import approval_inheritance, session_control

    monkeypatch.setattr(session_control, "_creation_parent", lambda key: A if key == B else "")
    monkeypatch.setattr(
        approval_inheritance, "_verified_child", lambda child, parent: child.key == B
    )
    write_chat(home, B, created_by=A)
    await _previous_process(home, a="trust")
    before = next_start(home)
    await restore(before)
    assert _mode(before, B) == "trust", "a worker follows its conductor"
    # Then the owner picks Normal on the worker itself.
    worker = before.get_slot(B)
    worker._trust = False
    worker._mode_own_pick = True
    worker._posture_inherited = False
    assert await asyncio.to_thread(chat_trust_restart.record, before)
    after = next_start(home)
    await restore(after)
    assert [_mode(after, key) for key in (A, B)] == ["trust", "normal"]
    assert await asyncio.to_thread(chat_trust_restart.record, after)
    assert _kept(B) == "normal"


@pytest.mark.asyncio
async def test_a_bots_new_approval_mode_reaches_its_thread_while_it_comes_back(home, monkeypatch):
    from kiro_crew.dashboard.handlers import api_kirocrew_agent_update

    key = open_bot_thread(home, "scout")
    before = next_start(home)
    await restore(before)
    _give(before, key, "trust")
    assert await asyncio.to_thread(chat_trust_restart.record, before)
    state = next_start(home)
    app = _make_app(state)
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    async with TestClient(TestServer(app)) as client:
        async with HeldRestore(state, monkeypatch, at=key) as held:
            save = asyncio.create_task(
                client.put("/api/agents/scout", json={"approval_mode": "normal"})
            )
            await waits_for(state, key, save)
            await held.go()
            response = await await_until(save, what="the save")
            assert response.status == 200, await response.text()
    assert _mode(state, key) in ("", "normal")


# ── What it costs ──


@pytest.mark.asyncio
async def test_a_chat_that_comes_back_fences_no_write_another_answer_waits_for(home, monkeypatch):
    """A pick waits for a write no newer change started over: a thousand trusted chats that
    come back meanwhile are no newer change."""
    await _previous_process(home, b="trust", c="trust")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        writer = getattr(state, chat_trust_restart._WRITER_ATTR)
        before = writer.gen
        seen: list[int] = []
        real = chat_trust_restart.restore_chat

        async def _note(st, held_modes, key):
            await real(st, held_modes, key)
            seen.append(writer.gen - before)

        monkeypatch.setattr(chat_trust_restart, "restore_chat", _note)
        await held.go()
    assert [_mode(state, key) for key in (B, C)] == ["trust", "trust"]
    assert seen == [0, 0]


@pytest.mark.asyncio
async def test_nothing_is_left_of_a_press_once_the_restore_is_over(home, monkeypatch):
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        await _post(client, "/api/chat/all-chats-mode", mode="trust_reads")
        await held.go()
        assert getattr(state, late_press._LATE_ATTR, None) is None
        status, answer = await _post(client, "/api/chat/all-chats-mode", mode="normal")
        assert (status, answer["applied"], answer["later"]) == (200, 3, 0)
