"""A script cron's send to its own closed chat reopens it as the chat's saved line left it."""

from __future__ import annotations

import pytest
from test_cron_reopen_keeps_filing import _CRON_KEY, _make_route

from kiro_crew.testing.wait import LoopHop, await_until, finished


async def _open_and_save(client, state):
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    r = await client.post(
        "/api/chat/slots", json={"name": "triage", "title": "Triage", "model": "small-model"}
    )
    assert r.status == 200, await r.text()
    slot = state._slots["triage"]
    slot.append("user", "work 1")
    await save_slot_off_loop(state, slot)
    return slot


async def _send_and_save(client, state, name: str = "triage"):
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.dashboard.handlers._shared_route_guards import cron_creator_stamp

    r = await client.post("/api/chat?ws=1", json={"slot": name, "message": "work 2"})
    assert r.status == 200, await r.text()
    slot = state._slots[name]
    # Every tab a cron's send mints, a reopen or a new chat, is the cron's own.
    assert slot._created_by == cron_creator_stamp(state, _CRON_KEY)
    live = (slot.model, slot.title, slot._titled)
    await save_slot_off_loop(state, slot)
    line = state.conversation_log.get_metadata(f"dashboard:{name}")
    return slot, live, (line.get("model"), line.get("title"))


def _route(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat import api_chat

    state, app = _make_route(tmp_path, monkeypatch)
    app.router.add_post("/api/chat", api_chat)
    return state, app


@pytest.mark.asyncio
@pytest.mark.parametrize("closed_between", [False, True])
async def test_a_chat_a_cron_opens_with_a_model_keeps_it_on_the_next_send(
    tmp_path, monkeypatch, closed_between
):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        slot = await _open_and_save(client, state)
        if closed_between:
            await close_slot(state, slot, slot.key)
            assert "triage" not in state._slots
        _, live, line = await _send_and_save(client, state)

    assert {"tab": live, "line": line} == {
        "tab": ("small-model", "Triage", True),
        "line": ("small-model", "Triage"),
    }


@pytest.mark.asyncio
async def test_the_reopen_restores_what_the_person_changed_after_the_cron_opened_it(
    tmp_path, monkeypatch
):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        slot = await _open_and_save(client, state)
        slot.model = "other-model"
        slot.reasoning_effort = "high"
        slot.title, slot._titled, slot._title_origin = "Renamed", True, "user"
        slot.folder_id, slot.tags, slot.pinned = "reports", ["tag-weekly"], True
        await save_slot_off_loop(state, slot)
        await close_slot(state, slot, slot.key)
        assert "triage" not in state._slots
        slot, live, line = await _send_and_save(client, state)

    assert live == ("other-model", "Renamed", True)
    assert slot.reasoning_effort == "high"
    effort = state.conversation_log.get_metadata("dashboard:triage").get("reasoning_effort")
    assert effort == "high"
    assert line == ("other-model", "Renamed")
    assert (slot.folder_id, list(slot.tags), slot.pinned) == ("reports", ["tag-weekly"], True)


def _forget_advertised_efforts(monkeypatch):
    """A restart: the backend has not advertised its levels, ``minimal`` among them, yet."""
    from kiro_crew.dashboard import chat_persistence as cp

    monkeypatch.setattr(cp, "_reasoning_effort_values", set(cp._REASONING_EFFORT_FALLBACK))
    monkeypatch.setattr(cp, "_reasoning_effort_marked", set())
    assert "minimal" not in cp._REASONING_EFFORT_FALLBACK


async def _save_a_backend_effort_then_restart(client, state, monkeypatch):
    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    _forget_advertised_efforts(monkeypatch)
    monkeypatch.setattr(cp, "_reasoning_effort_ordered", list(cp._REASONING_EFFORT_FALLBACK_ORDER))
    slot = await _open_and_save(client, state)
    cp.update_reasoning_effort_values(["minimal", "high"])
    slot.reasoning_effort = "minimal"
    await save_slot_off_loop(state, slot)
    await close_slot(state, slot, slot.key)
    assert "triage" not in state._slots
    _forget_advertised_efforts(monkeypatch)


def _watch_the_marker_read(monkeypatch, state, during=None):
    """Refuse the restore's ``minimal`` marker read on the event loop; run *during* on the
    loop, once, while its first read that sees the reopened ``triage`` tab live is pending."""
    import asyncio

    from kiro_crew.dashboard import chat_persistence as cp

    real, hop, fired = cp._has_validated_effort_marker, LoopHop(asyncio.get_running_loop()), []

    def _marker(raw):
        if raw != "minimal":
            return real(raw)
        with pytest.raises(RuntimeError):  # no running loop: read in a worker thread
            asyncio.get_running_loop()
        if during is not None and not fired and "triage" in state._slots:
            fired.append(raw)
            hop.run(during(), "the change made during the marker read")
        return real(raw)

    monkeypatch.setattr(cp, "_has_validated_effort_marker", _marker)
    return fired, hop


@pytest.mark.asyncio
async def test_a_backend_advertised_effort_survives_a_restart_before_the_send(
    tmp_path, monkeypatch
):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        await _save_a_backend_effort_then_restart(client, state, monkeypatch)
        _watch_the_marker_read(monkeypatch, state)
        slot, _, _ = await _send_and_save(client, state)

    line = state.conversation_log.get_metadata("dashboard:triage")
    assert (slot.reasoning_effort, line.get("reasoning_effort")) == ("minimal", "minimal")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "during",
    ["close and reopen", "high", "", "queued", "model row", "binding swap"],
    ids=["close and reopen", "effort pick", "default", "queued pick", "codex row", "binding swap"],
)
async def test_what_happens_to_the_tab_during_the_marker_read_stands(tmp_path, monkeypatch, during):
    import copy

    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot
    from kiro_crew.dashboard.session_control_parts.model_switch import PendingModelPick as Pick

    state, app = _route(tmp_path, monkeypatch)
    seen = {}

    async def _act():
        seen["tab"] = tab = state._slots["triage"]
        if during == "queued":  # a session_set_model pick of "high", applied at the next turn
            gens = (tab._model_pick_gen, "high", tab._effort_pick_gen)
            tab._pending_model_pick = seen["pick"] = Pick(None, "cron:x", "tab-x", False, *gens)
        elif during == "model row":  # on codex the model picker is the effort control
            tab._model_pick_gen += 1
        elif during == "binding swap":  # the tab joins a peer's binding, counters equal
            tab._binding = copy.copy(tab._binding)
        elif during != "close and reopen":
            tab.reasoning_effort, tab._effort_pick_gen = during, tab._effort_pick_gen + 1  # a pick
        if during != "close and reopen":
            return
        await close_slot(state, tab, tab.key)
        seen["line"] = dict(state.conversation_log.get_metadata("dashboard:triage"))
        seen["reopened"] = state.get_or_create_slot("triage")

    async with TestClient(TestServer(app)) as client:
        await _save_a_backend_effort_then_restart(client, state, monkeypatch)
        fired, hop = _watch_the_marker_read(monkeypatch, state, _act)
        r = await client.post("/api/chat?ws=1", json={"slot": "triage", "message": "work 2"})
        hop.check()
        assert r.status == 200, await r.text()

    line = state.conversation_log.get_metadata("dashboard:triage")
    assert fired == ["minimal"]
    if during == "queued":
        tab, pick = seen["tab"], seen["pick"]  # the restore leaves the queued pick current
        assert (tab.reasoning_effort, tab._effort_pick_gen) == ("", pick.effort_gen)
    elif during != "close and reopen":
        assert seen["tab"].reasoning_effort == {"high": "high"}.get(during, "")
    else:
        assert (seen["tab"].reasoning_effort, seen["reopened"].reasoning_effort) == ("", "")
        assert line.get("reasoning_effort") == seen["line"].get("reasoning_effort")


@pytest.mark.asyncio
async def test_a_send_cancelled_during_the_marker_read_still_sets_its_tabs_effort(
    tmp_path, monkeypatch
):
    import asyncio
    import threading

    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard import cron_inject

    _forget_advertised_efforts(monkeypatch)
    state, _ = _route(tmp_path, monkeypatch)
    loop, reading, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

    def _marker(raw, real=cp._has_validated_effort_marker):
        if raw != "minimal":
            return real(raw)
        loop.call_soon_threadsafe(reading.set)
        return release.wait(10)

    monkeypatch.setattr(cp, "_has_validated_effort_marker", _marker)
    slot = state.get_or_create_slot("triage")
    line = {"reasoning_effort": "minimal"}
    send = asyncio.ensure_future(cron_inject.stamp_cron_chat(state, slot, "cron:job", line))
    try:
        await await_until(reading, what="the marker read")
        send.cancel()
        with pytest.raises(asyncio.CancelledError):
            await send
        pending = set(getattr(cron_inject, "_PENDING_EFFORT_RESTORES", ()))
    finally:
        release.set()
    await finished(asyncio.gather(*pending), "the shielded restore")

    held = getattr(cron_inject, "_PENDING_EFFORT_RESTORES", set())
    assert (slot.reasoning_effort, held) == ("minimal", set())


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["cancelled", "raised"])
async def test_a_restore_that_does_not_finish_is_not_kept(tmp_path, monkeypatch, ending):
    """The held restore is dropped whether it is cancelled or its marker read raises."""
    import asyncio
    import threading

    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard import cron_inject

    _forget_advertised_efforts(monkeypatch)
    state, _ = _route(tmp_path, monkeypatch)
    loop, reading, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

    def _marker(raw, real=cp._has_validated_effort_marker):
        if raw != "minimal":
            return real(raw)
        loop.call_soon_threadsafe(reading.set)
        assert release.wait(30), "the test never released the marker read"
        raise OSError("the marker read failed")

    monkeypatch.setattr(cp, "_has_validated_effort_marker", _marker)
    slot = state.get_or_create_slot("triage")
    line = {"reasoning_effort": "minimal"}
    send = asyncio.ensure_future(cron_inject.stamp_cron_chat(state, slot, "cron:job", line))
    try:
        await await_until(reading, what="the marker read")
        if ending == "cancelled":
            for restore in getattr(cron_inject, "_PENDING_EFFORT_RESTORES", ()):
                restore.cancel()
        else:
            release.set()
        with pytest.raises(asyncio.CancelledError if ending == "cancelled" else OSError):
            await await_until(send, what="the send")
    finally:
        release.set()

    held = getattr(cron_inject, "_PENDING_EFFORT_RESTORES", None)
    assert (slot.reasoning_effort, held) == ("", set())


@pytest.mark.asyncio
async def test_a_send_to_a_chat_that_never_existed_starts_on_the_default_untitled(
    tmp_path, monkeypatch
):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        _, live, line = await _send_and_save(client, state, "fresh")

    assert live == ("", "fresh", False)
    assert line == ("", None)


@pytest.mark.asyncio
async def test_a_closed_chat_another_cron_opened_is_refused_and_not_reopened(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        slot = await _open_and_save(client, state)
        await close_slot(state, slot, slot.key)

        async def _other_cron(_request):
            return "cron:someone-else"

        monkeypatch.setattr(chat_handlers, "cron_slot_creator", _other_cron)
        r = await client.post("/api/chat?ws=1", json={"slot": "triage", "message": "work 2"})
        assert r.status == 403, await r.text()

    assert "triage" not in state._slots
    line = state.conversation_log.get_metadata("dashboard:triage")
    assert (line.get("model"), line.get("title")) == ("small-model", "Triage")


@pytest.mark.asyncio
async def test_a_chat_the_cron_opened_muted_comes_back_muted_on_the_send(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.dashboard.notification_coordinator import session_is_muted

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        r = await client.post("/api/chat/slots", json={"name": "triage", "muted": True})
        assert r.status == 200, await r.text()
        slot = state._slots["triage"]
        slot.append("user", "work 1")
        await save_slot_off_loop(state, slot)
        await close_slot(state, slot, slot.key)
        assert "triage" not in state._slots
        assert state.conversation_log.get_metadata("dashboard:triage").get("muted") is True
        slot, _, _ = await _send_and_save(client, state)

        assert {
            "tab": slot.muted,
            "server mute rule": session_is_muted(state, "dashboard:triage"),
            "line": state.conversation_log.get_metadata("dashboard:triage").get("muted"),
        } == {"tab": True, "server mute rule": True, "line": True}
