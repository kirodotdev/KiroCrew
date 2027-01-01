"""Approval modes while the startup restore still brings chats back.

A kept mode belongs to one chat and waits for that chat. What would end the mode of an open
chat also ends the one an unbuilt chat still has on disk, before it is answered: a pick in
that chat, All chats, a policy. Nothing else does, and a process that ends in those moments
loses no mode and brings none back.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
from unittest.mock import AsyncMock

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
    waits_for_the_last_chat,
    write_chat,
)

from kiro_crew import approval_mode_policy, kept_grants
from kiro_crew.config import loader as config_loader
from kiro_crew.dashboard import (
    approve_for_me,
    chat_handlers,
    chat_trust_restart,
    chat_yolo,
    late_press,
    mode_scope,
    owed_tabs,
)
from kiro_crew.dashboard.chat_api import slot_effort
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.server_runtime import inherited_trust
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, until_parked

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
    _floor_monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)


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
    app.router.add_post(
        "/api/chat/slots/{slot}/approve-for-me", chat_handlers.api_chat_slot_approve_for_me
    )
    return TestClient(TestServer(app))


async def _post(client, path: str, **body) -> tuple[int, dict]:
    response = await await_until(asyncio.create_task(client.post(path, json=body)), what=path)
    return response.status, await response.json()


def _approve_for_me_is_offered(monkeypatch) -> None:
    """Every chat runs on a harness that offers it, and nothing holds it off."""
    backend = next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))
    configured = AsyncMock(return_value=backend)
    monkeypatch.setattr(slot_effort, "_configured_backend_for_slot", configured)
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)
    monkeypatch.setattr(chat_handlers, "approve_for_me_permitted", lambda: True)
    monkeypatch.setattr(chat_handlers, "approve_for_me_profile_binds", lambda *_a: False)


async def _pick_in_b(state, client, mode: str) -> asyncio.Task:
    """The owner picks *mode* in chat B, which is not back: the request, waiting for it."""
    path, body = (
        (f"/api/chat/slots/{B}/approve-for-me", {"enabled": True})
        if mode == "approve_for_me"
        else ("/api/chat/mode", {"mode": mode, "slot": B})
    )
    pick = asyncio.create_task(client.post(path, json=body))
    await waits_for(state, B, pick)
    return pick


async def _answer(request: asyncio.Task) -> tuple[int, str]:
    response = await await_until(request, what="the answer")
    return response.status, (await response.json()).get("code", "")


#: Where an All chats press can stand before it is noted.
PRESS_WAITS = ["at its first read", "for another press", "to learn whose the chats are"]


@contextlib.asynccontextmanager
async def _a_press_that_waits(state, monkeypatch, client, where: str, mode: str):
    """An All chats press of *mode* that came in, and stands at *where* until the block ends."""
    reached, go = asyncio.Event(), asyncio.Event()

    def _press() -> asyncio.Task:
        return asyncio.create_task(client.post("/api/chat/all-chats-mode", json={"mode": mode}))

    if where == "for another press":
        turn = mode_scope._all_chats_lock(state)
        async with turn:
            press = _press()
            await until_parked(turn, describe=lambda: press)
            yield press
        return
    with monkeypatch.context() as held:
        if where == "at its first read":
            loop, real_pins = asyncio.get_running_loop(), config_loader.overlay_pins

            def _pins(*args):
                loop.call_soon_threadsafe(reached.set)
                asyncio.run_coroutine_threadsafe(go.wait(), loop).result(FALLBACK_TIMEOUT_SECS)
                return real_pins(*args)

            held.setattr(config_loader, "overlay_pins", _pins)
        else:
            real_bots = late_press.bots_chats

            async def _bots(*args):
                reached.set()
                await go.wait()
                return await real_bots(*args)

            held.setattr(late_press, "bots_chats", _bots)
        press = _press()
        try:
            await await_until(reached, what="the press")
            yield press
        finally:
            go.set()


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
async def test_a_pick_while_a_press_is_saved_for_the_restored_chats_costs_no_other_the_press(
    home, monkeypatch
):
    """The last chat is back and the press is being saved for B and C when B gets a pick."""
    await _previous_process(home)
    state = next_start(home)
    notes: list[tuple] = []
    monkeypatch.setattr(state, "notify", lambda *args, **_kwargs: notes.append(args))
    real = mode_scope.save_widening
    picks: list[int] = []
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        assert (await _post(client, "/api/chat/all-chats-mode", mode="trust"))[0] == 200

        async def _the_owner_picks_first(st, slots, mode, **kwargs):
            if not picks:
                picks.append(0)
                picks[0], _ = await _post(client, "/api/chat/mode", mode="normal", slot=B)
            return await real(st, slots, mode, **kwargs)

        monkeypatch.setattr(mode_scope, "save_widening", _the_owner_picks_first)
        await held.go()
    assert picks == [200]
    assert [_mode(state, key) for key in (A, B, C)] == ["trust", "normal", "trust"]
    assert notes == []


@pytest.mark.asyncio
async def test_a_press_the_disk_refuses_for_the_restored_chats_is_said_once(home, monkeypatch):
    await _previous_process(home)
    state = next_start(home)
    notes: list[tuple] = []
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        assert (await _post(client, "/api/chat/all-chats-mode", mode="trust"))[0] == 200
        monkeypatch.setattr(state, "notify", lambda *args, **_kwargs: notes.append(args))
        monkeypatch.setattr(chat_trust_restart, "record_acknowledged", lambda _state: False)
        await held.go()
    assert [_mode(state, key) for key in (A, B, C)] == ["trust", "", ""]
    assert [note[2] for note in notes] == [kept_grants.NOT_SAVED]


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", [True, False])
async def test_a_teammates_press_goes_on_to_later_chats_only_while_they_have_access(
    home, monkeypatch, stays
):
    """Each write asks the admission again, the ones after the restore too, and names them."""
    await _previous_process(home)
    state = next_start(home)
    admitted = [True]
    monkeypatch.setattr(mode_scope, "teammate_admission", lambda _request: lambda: admitted[0])
    monkeypatch.setattr(mode_scope, "teammate_caller", lambda base, _request: f"{base}:mate")
    real, callers = chat_handlers.apply_approval_mode, []

    async def _apply(st, *, slot, audit_caller, **kwargs):
        callers.append((slot.key, audit_caller("")))
        return await real(st, slot=slot, audit_caller=audit_caller, **kwargs)

    monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        assert (await _post(client, "/api/chat/all-chats-mode", mode="trust"))[0] == 200
        admitted[0] = stays
        await held.go()
    reached = [A, B, C] if stays else [A]
    assert [key for key in (A, B, C) if _mode(state, key) == "trust"] == reached
    assert callers == [(key, "dashboard:all_chats:mate") for key in reached]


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
@pytest.mark.parametrize("newer", ["/api/chat/all-chats-mode", "/api/chat/mode"])
@pytest.mark.parametrize("older", ["trust", "approve_for_me"])
async def test_a_pick_that_waits_for_its_chat_lands_over_no_newer_mode_for_every_chat(
    home, monkeypatch, older, newer
):
    """The person picks a mode in B, which is not back, and then turns every chat down."""
    _approve_for_me_is_offered(monkeypatch)
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        pick = await _pick_in_b(state, client, older)
        assert (await _post(client, newer, mode="normal"))[0] == 200
        await held.go()
        assert await _answer(pick) == (409, "pick_superseded")
    assert _mode(state, B) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("where", PRESS_WAITS)
async def test_a_mode_picked_in_a_missing_chat_is_newer_than_a_press_that_still_waits(
    home, monkeypatch, where
):
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        async with _a_press_that_waits(state, monkeypatch, client, where, "trust") as press:
            pick = await _pick_in_b(state, client, "trust_reads")
        assert await _answer(press) == (200, "")
        await held.go()
        assert await _answer(pick) == (200, "")
    assert [_mode(state, key) for key in (A, B, C)] == ["trust", "trust_reads", "trust"]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", PRESS_WAITS)
async def test_a_press_that_still_waits_is_newer_than_a_pick_from_before_it(
    home, monkeypatch, where
):
    """The chat comes back, and its pick goes on, before the press has its turn."""
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        pick = await _pick_in_b(state, client, "trust")
        async with _a_press_that_waits(state, monkeypatch, client, where, "normal") as press:
            await held.go()
            assert await _answer(pick) == (409, "pick_superseded")
        assert await _answer(press) == (200, "")
    assert [_mode(state, key) for key in (A, B, C)] == [""] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("where", PRESS_WAITS)
@pytest.mark.parametrize("back", ["before the press goes on", "after it"])
async def test_a_mode_for_every_chat_is_newer_than_a_press_that_still_waits(
    home, monkeypatch, where, back
):
    """All chats Trust waits while the person puts every chat on Normal."""
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        async with _a_press_that_waits(state, monkeypatch, client, where, "trust") as press:
            every = asyncio.create_task(client.post("/api/chat/mode", json={"mode": "normal"}))
            if where == "at its first read":
                assert await _answer(every) == (200, "")
            else:
                # Behind the press, which has the turn or stands before it.
                count = 2 if where == "for another press" else 1
                await until_parked(
                    mode_scope._all_chats_lock(state), count=count, describe=lambda: every
                )
            if back == "before the press goes on":
                await held.go()
        assert await _answer(press) == (200, "")
        assert await _answer(every) == (200, "")
        await held.go()
    assert [_mode(state, key) for key in (A, B, C)] == [""] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, shown, refused_with",
    [
        ("/api/chat/all-chats-mode", {}, (500, "all_chats_write_failed")),
        # Another window changed All chats since: refused before it is noted.
        ("/api/chat/all-chats-mode", {"shown": "trust"}, (409, "all_chats_changed")),
        ("/api/chat/mode", {}, (503, "mode_not_saved")),
    ],
)
async def test_a_refused_mode_for_every_chat_costs_no_pick_that_waits(
    home, monkeypatch, path, shown, refused_with
):
    async def _cannot(*_args, **_kwargs):
        raise OSError("read-only")

    async def _not_saved(*_args, **_kwargs) -> bool:
        return False

    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        pick = await _pick_in_b(state, client, "trust")
        with monkeypatch.context() as full_disk:
            full_disk.setattr(mode_scope, "_write_default", _cannot)
            if path == "/api/chat/mode":
                full_disk.setattr(mode_scope, "save_widening", _not_saved)
            status, refused = await _post(client, path, mode="normal", **shown)
            assert (status, refused["code"]) == refused_with
        await held.go()
        assert await _answer(pick) == (200, "")
    assert _mode(state, B) == "trust"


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
@pytest.mark.parametrize("refused_by", ["the disk", "a Settings save", "their access ended"])
async def test_a_refused_press_is_undone_on_disk_before_it_is_answered(
    home, monkeypatch, refused_by
):
    """The process is gone right after the answer: no write that was only scheduled runs."""
    await _previous_process(home, b="trust", c="approve_for_me")
    admitted = [True]

    async def _refuses(*_args, still, **_kwargs):
        if refused_by == "the disk":
            raise OSError("read-only")
        admitted[0] = refused_by != "their access ended"
        assert still() is admitted[0]  # as the write asks it
        return None

    state = next_start(home)
    monkeypatch.setattr(chat_trust_restart, "_launch_prompt_write", lambda _target: None)
    monkeypatch.setattr(mode_scope, "teammate_admission", lambda _request: lambda: admitted[0])
    monkeypatch.setattr(mode_scope, "_write_default", _refuses)
    seen = {"shown": mode_scope._all_chats_now()} if refused_by == "a Settings save" else {}
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        status, _ = await _post(client, "/api/chat/all-chats-mode", mode="normal", **seen)
        assert status == {"the disk": 500, "a Settings save": 409}.get(refused_by, 403)
        assert (_kept(B), _kept(C)) == ("trust", "approve_for_me")
        await held.go()


async def _press_then(home, monkeypatch, second, *, first: str = "trust", before=None) -> list[str]:
    """All chats is set to *first* while B and C are missing, then *second* runs. What the
    chats hold once they are all back. *before* runs ahead of both."""
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        if before is not None:
            await before(state)
        assert (await _post(client, "/api/chat/all-chats-mode", mode=first))[0] == 200
        with monkeypatch.context() as meanwhile:
            await second(state, client, meanwhile)
        await held.go()
    return [_mode(state, key) for key in (A, B, C)]


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["normal", "trust_reads", "off"])
async def test_a_press_that_is_refused_leaves_the_press_before_it(home, monkeypatch, second):
    async def _refused(_state, client, meanwhile):
        async def _cannot(*_args, **_kwargs):
            raise OSError("read-only")

        meanwhile.setattr(mode_scope, "_write_default", _cannot)
        assert (await _post(client, "/api/chat/all-chats-mode", mode=second))[0] == 500

    assert await _press_then(home, monkeypatch, _refused) == ["trust"] * 3


async def _yolo_on_and_off(state) -> None:
    assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_GATEWAY) == ""
    assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_OFF) == ""


async def _trust_denied_and_allowed(state) -> None:
    await asyncio.to_thread(inherited_trust._drop_policy_denied_trust, state, frozenset({"trust"}))


@pytest.mark.asyncio
@pytest.mark.usefixtures("_own_yolo")
@pytest.mark.parametrize(
    "ended_once, first",
    [(_yolo_on_and_off, "approve_for_me"), (_trust_denied_and_allowed, "trust")],
)
async def test_a_refused_press_leaves_a_press_whose_mode_had_ended_before_it(
    home, monkeypatch, ended_once, first
):
    """What ended the mode is older than the press that set it again."""

    async def _refused(_state, client, meanwhile):
        async def _cannot(*_args, **_kwargs):
            raise OSError("read-only")

        meanwhile.setattr(mode_scope, "_write_default", _cannot)
        assert (await _post(client, "/api/chat/all-chats-mode", mode="normal"))[0] == 500

    monkeypatch.setattr(mode_scope, "approve_for_me_eligible", _always)
    after = await _press_then(home, monkeypatch, _refused, first=first, before=ended_once)
    assert after == [first] * 3


@pytest.mark.asyncio
@pytest.mark.usefixtures("_own_yolo")
async def test_a_refused_yolo_for_no_chat_leaves_the_press_before_it(home, monkeypatch):
    """While YOLO is per chat it has to name one."""

    async def _refused(_state, client, _meanwhile):
        assert chat_yolo.set_available(True)
        status, answer = await _post(client, "/api/chat/mode", mode="yolo")
        assert (status, answer["code"]) == (400, "slot_required")

    assert await _press_then(home, monkeypatch, _refused) == ["trust"] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("newer", ["a policy", "normal for every chat"])
async def test_a_refused_press_brings_back_none_that_something_newer_ended(
    home, monkeypatch, newer
):
    picks: list[asyncio.Task] = []

    async def _refused(state, client, meanwhile):
        async def _cannot(*_args, **_kwargs):
            if newer == "a policy":
                # It allows Trust again right after.
                await asyncio.to_thread(
                    inherited_trust._drop_policy_denied_trust, state, frozenset({"trust"})
                )
            else:
                picks.append(
                    asyncio.create_task(client.post("/api/chat/mode", json={"mode": "normal"}))
                )
                await until_parked(mode_scope._all_chats_lock(state), describe=lambda: picks)
            raise OSError("read-only")

        meanwhile.setattr(mode_scope, "_write_default", _cannot)
        assert (await _post(client, "/api/chat/all-chats-mode", mode="trust_reads"))[0] == 500
        for pick in picks:
            assert (await await_until(pick, what="the pick")).status == 200

    assert await _press_then(home, monkeypatch, _refused) == [""] * 3


@pytest.mark.asyncio
async def test_a_press_that_broke_off_brings_back_no_press_before_it(home, monkeypatch):
    """Its mode is saved by then, so an older press would go over it."""

    async def _breaks_off(_state, client, meanwhile):
        async def _broken(*_args, **_kwargs):
            raise RuntimeError("broken")

        meanwhile.setattr(mode_scope, "apply_all_chats", _broken)
        response = await client.post("/api/chat/all-chats-mode", json={"mode": "normal"})
        assert response.status == 500

    assert (await _press_then(home, monkeypatch, _breaks_off))[1:] == ["", ""]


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, body",
    [
        ("/api/chat/mode", {"mode": "normal", "slot": A}),
        ("/api/chat/mode", {"mode": "normal"}),
        ("/api/chat/all-chats-mode", {"mode": "normal"}),
    ],
    ids=["one chat", "every chat", "All chats"],
)
async def test_a_pick_for_every_chat_that_waited_lands_over_no_newer_mode(
    home, monkeypatch, path, body
):
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        every = asyncio.create_task(client.post("/api/chat/mode", json={"mode": "trust"}))
        await waits_for_the_last_chat(state, every)
        assert (await _post(client, path, **body))[0] == 200
        await held.go()
        assert await _answer(every) == (409, "pick_superseded")
    assert "trust" not in [_mode(state, key) for key in (A, B, C)]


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
@pytest.mark.parametrize("before_the_record_is_read", [True, False], ids=["early", "in the window"])
async def test_yolo_for_the_whole_gateway_ends_a_kept_approve_for_me_and_no_other_mode(
    home, monkeypatch, before_the_record_is_read
):
    """As in the chats that are back. Turned off again, it brings nothing back."""
    await _previous_process(home, b="approve_for_me", c="trust")
    state = next_start(home)
    if before_the_record_is_read:
        assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_GATEWAY) == ""
    async with HeldRestore(state, monkeypatch, at=B) as held:
        if not before_the_record_is_read:
            assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_GATEWAY) == ""
            assert _kept(C) == "trust"
        assert _kept(B) is None
        await held.go()
        assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_OFF) == ""
        assert [_mode(state, key) for key in (B, C)] == ["", "trust"]
        assert await asyncio.to_thread(chat_trust_restart.record, state)
    again = await _after_a_kill(home, monkeypatch)
    assert [_mode(again, key) for key in (B, C)] == ["", "trust"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("_own_yolo")
@pytest.mark.parametrize(
    "picked, answer, ends_on",
    [("approve_for_me", (409, "pick_superseded"), ""), ("trust", (200, ""), "trust")],
)
async def test_yolo_for_the_whole_gateway_stays_on_when_an_older_pick_has_its_chat(
    home, monkeypatch, picked, answer, ends_on
):
    """It ends Approve for me in every chat, so one picked before it does not land. Trust it
    replaces in none: the chat has it once YOLO is off."""
    _approve_for_me_is_offered(monkeypatch)
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        pick = await _pick_in_b(state, client, picked)
        assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_GATEWAY) == ""
        await held.go()
        assert await _answer(pick) == answer
    assert chat_yolo.scope() == chat_yolo.SCOPE_GATEWAY
    assert _mode(state, B) == ends_on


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


@pytest.mark.asyncio
async def test_a_mode_a_policy_denied_is_not_given_by_a_pick_from_before_it(home, monkeypatch):
    """The policy allows Trust again before the chat is back. In an open chat it had ended."""
    await _previous_process(home)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        pick = await _pick_in_b(state, client, "trust")
        await _trust_denied_and_allowed(state)
        await held.go()
        assert await _answer(pick) == (409, "pick_superseded")
    assert _mode(state, B) == ""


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
async def test_yolo_turned_on_while_a_press_of_approve_for_me_is_finished_ends_it_too(
    home, monkeypatch
):
    """The press is being saved for the chats that came back when YOLO goes on."""
    await _previous_process(home)
    state = next_start(home)
    turned_on: list[str] = []

    async def _yolo_first(_state, slot) -> bool:
        if slot.key == B and not turned_on:
            turned_on.append("")
            turned_on[0] = await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_GATEWAY)
        return True

    monkeypatch.setattr(mode_scope, "approve_for_me_eligible", _yolo_first)
    async with HeldRestore(state, monkeypatch, at=B) as held, _client(state) as client:
        answer = await _post(client, "/api/chat/all-chats-mode", mode="approve_for_me")
        assert answer[0] == 200
        assert _mode(state, A) == "approve_for_me"
        await held.go()
    assert turned_on == [""]
    assert [_mode(state, key) for key in (A, B, C)] == [""] * 3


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
