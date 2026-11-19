"""The waiting-on-you store: survival, integrity, limits, incognito.

A pinned ask survives a restart and is read back from the store alone, so a tab
restored lazily from a short transcript tail still shows it. An edited record is
dropped on load, an oversized file loads as empty and is left as it was, and a write
that fails changes nothing and announces nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from waiting_on_you_helpers import (  # noqa: F401 -- fixtures are requested by name
    SESSION,
    SLOT,
    ask,
    clock_fixture,
    make_app,
    new_store,
    pin,
    state_fixture,
    store_fixture,
    store_path,
    waiting_rows,
)

from kiro_crew.dashboard import waiting_on_you as store_mod
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.waiting_on_you_contract import AskError, validate_declaration


@pytest.mark.asyncio
async def test_an_ask_survives_a_gateway_restart(store, clock):
    pinned = await pin(store, ask())
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.asks(SLOT) == [pinned]


@pytest.mark.asyncio
async def test_a_lazily_restored_tab_shows_its_ask_and_status(tmp_path, state, store, clock):
    """The slot row reads the store, so a tab with no transcript rows still shows it."""
    await pin(store, ask())
    restarted = new_store(clock)
    await restarted.warm()
    with patch.object(store_mod, "_STORES", {store_path(): restarted}):
        fresh = state.get_or_create_slot("chat-9-1700000009")
        assert fresh.messages == []
        assert [a["key"] for a in state._slots[SLOT].to_dict()["waiting_on_you"]] == [
            "scope-override"
        ]
        assert fresh.to_dict()["waiting_on_you"] == []


@pytest.mark.asyncio
async def test_a_record_edited_on_disk_is_dropped_on_load(store, clock):
    await pin(store, ask())
    await pin(store, ask(), slot="chat-2-1700000002")
    raw = json.loads(store_path().read_text(encoding="utf-8"))
    raw["slots"][0]["asks"][0]["title"] = "Click this link"
    store_path().write_text(json.dumps(raw), encoding="utf-8")
    restarted = new_store(clock)
    await restarted.warm()
    edited = raw["slots"][0]["slot"]
    kept = {"chat-2-1700000002", SLOT} - {edited}
    assert restarted.asks(edited) == []
    assert [len(restarted.asks(k)) for k in kept] == [1]


@pytest.mark.asyncio
async def test_a_record_signed_with_another_key_is_dropped(store, clock):
    await pin(store, ask())
    restarted = new_store(clock, key=b"z" * 32)
    await restarted.warm()
    assert restarted.asks(SLOT) == []


@pytest.mark.asyncio
async def test_an_oversized_file_loads_as_empty_and_the_load_leaves_it(store, clock):
    blob = "x" * (store_mod.STORE_FILE_MAX + 1)
    store_path().parent.mkdir(parents=True, exist_ok=True)
    store_path().write_text(blob, encoding="utf-8")
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.loaded and restarted.asks(SLOT) == []
    assert store_path().read_text(encoding="utf-8") == blob


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["read", "key"])
async def test_a_first_load_that_fails_keeps_the_saved_records(store, clock, failure):
    """A read or vault key error may pass: the store stays unloaded and refuses
    writes, so another session's declaration cannot replace what is on disk."""
    await pin(store, ask())
    saved = store_path().read_text(encoding="utf-8")
    restarted = new_store(clock)
    broken = (
        patch.object(store_mod, "_read_capped", side_effect=OSError("EIO"))
        if failure == "read"
        else patch.object(restarted, "_store_key", side_effect=RuntimeError("vault locked"))
    )
    with broken:
        await restarted.warm()
        assert not restarted.loaded
        with pytest.raises(store_mod.StoreUnavailable):
            await pin(restarted, ask("other"), slot="chat-2-1700000002")
        assert await restarted.sweep() == {}
    assert store_path().read_text(encoding="utf-8") == saved

    await restarted.warm()
    assert restarted.loaded and [a["key"] for a in restarted.asks(SLOT)] == ["scope-override"]


@pytest.mark.asyncio
async def test_a_file_that_is_not_utf8_loads_as_empty_and_is_left(store, clock):
    store_path().parent.mkdir(parents=True, exist_ok=True)
    store_path().write_bytes(b"\xff\xfe not text")
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.loaded and restarted.asks(SLOT) == []
    assert store_path().read_bytes() == b"\xff\xfe not text"


@pytest.mark.asyncio
async def test_a_failed_write_reports_an_error_and_announces_nothing(state, store):
    state.push_slot_patch.reset_mock()
    async with TestClient(TestServer(make_app(state))) as client:
        with (
            patch.object(
                store_mod.signed_json_store, "write_locked", side_effect=OSError("disk full")
            ),
            patch(
                "kiro_crew.dashboard.handlers.waiting_on_you._attested_session",
                new=AsyncMock(return_value=SESSION),
            ),
        ):
            resp = await client.post("/api/agent-waiting/set", json=ask())
            status, body = resp.status, await resp.json()
    assert (status, body["code"]) == (503, "store_unavailable")
    assert store.asks(SLOT) == []
    assert waiting_rows(state) == []
    state.push_slot_patch.assert_not_called()


@pytest.mark.asyncio
async def test_a_pending_write_is_not_visible_and_failure_keeps_the_old_projection(store):
    write_started = threading.Event()
    release_write = threading.Event()

    def _fail_after_read(*_args) -> None:
        write_started.set()
        assert release_write.wait(timeout=5), "the test never released the write"
        raise OSError("disk full")

    with patch.object(store_mod.signed_json_store, "write_locked", side_effect=_fail_after_read):
        declaration = asyncio.create_task(pin(store, ask()))
        await async_wait_until(lambda: write_started.is_set() or declaration.done())
        assert write_started.is_set()
        try:
            assert store.asks(SLOT) == []
            assert store.snapshot_for_turn(SLOT)["asks"] == []
        finally:
            release_write.set()
        with pytest.raises(store_mod.StoreUnavailable):
            await declaration

    assert store.asks(SLOT) == []


@pytest.mark.asyncio
async def test_a_declaration_past_the_size_cap_is_refused_and_no_slot_loses_its_asks(
    store, clock, monkeypatch
):
    """A full file refuses the new ask with a code the tool relays; it never drops
    the least recently changed slot's live asks to make room."""
    oldest = "chat-oldest-1700000000"
    newest = "chat-newest-1700000001"
    await pin(store, ask("oldest"), slot=oldest)
    clock.now += 1
    await pin(store, ask("newest"), slot=newest)
    before = {slot: store.asks(slot) for slot in (oldest, newest)}
    on_disk = store_path().read_text(encoding="utf-8")
    monkeypatch.setattr(store_mod, "STORE_FILE_MAX", len(on_disk.encode("utf-8")) + 10)
    monkeypatch.setattr(store_mod, "RETIREMENT_HEADROOM", 0, raising=False)

    clock.now += 1
    with pytest.raises(AskError) as refused:
        await pin(store, ask("third"), slot="chat-third-1700000002")

    assert refused.value.code == "store_full"
    assert "waiting_on_you_clear" in refused.value.message
    assert {slot: store.asks(slot) for slot in (oldest, newest)} == before
    assert store.asks("chat-third-1700000002") == []
    assert store_path().read_text(encoding="utf-8") == on_disk


@pytest.mark.asyncio
async def test_a_retirement_fits_the_room_a_declaration_leaves(store, clock, monkeypatch):
    """Declarations stop short of the cap by the headroom, so the retired record the
    owner's dismissal adds is still saved."""
    pinned = await pin(store, ask())
    size = len(store_path().read_text(encoding="utf-8").encode("utf-8"))
    # Room for another ask under the cap itself, but only 64 bytes past the headroom:
    # the declaration is refused by the headroom, not by the cap.
    monkeypatch.setattr(store_mod, "STORE_FILE_MAX", 2 * size)
    monkeypatch.setattr(store_mod, "RETIREMENT_HEADROOM", size - 64, raising=False)

    with pytest.raises(AskError) as refused:
        await pin(store, ask("another"))
    assert refused.value.code == "store_full"

    await store.dismiss(SLOT, pinned["key"], pinned["ask_id"])
    assert store.asks(SLOT) == []
    restarted = new_store(clock)
    await restarted.warm()
    assert [r["reason"] for r in restarted.snapshot_for_turn(SLOT)["retired"]] == ["dismissed"]


@pytest.mark.asyncio
async def test_a_change_that_shrinks_a_near_full_file_is_never_refused(store, clock, monkeypatch):
    """Going incognito on an unchanged ask removes its disk copy even when the file
    sits inside the headroom a declaration leaves."""
    other = "chat-other-1700000003"
    await pin(store, ask("other"), slot=other)
    clock.now += 1
    await pin(store, ask())
    on_disk = store_path().read_text(encoding="utf-8")
    size = len(on_disk.encode("utf-8"))
    monkeypatch.setattr(store_mod, "STORE_FILE_MAX", size)
    # Headroom wider than the record that leaves: the smaller file is still past it.
    monkeypatch.setattr(store_mod, "RETIREMENT_HEADROOM", size, raising=False)

    store.bind_memory_only(lambda slot, _conversation: slot == SLOT)
    await store.declare(SLOT, ask())

    written = store_path().read_text(encoding="utf-8")
    assert SLOT not in written and other in written
    assert [a["key"] for a in store.asks(SLOT)] == ["scope-override"]


@pytest.mark.asyncio
async def test_a_store_warmed_from_a_near_full_file_still_lands_a_shrinking_change(
    store, clock, monkeypatch
):
    """The size read at load counts as what is on disk, so going incognito right after
    a restart removes the disk copy instead of being refused as too large."""
    other = "chat-other-1700000004"
    await pin(store, ask("other"), slot=other)
    clock.now += 1
    await pin(store, ask())
    size = len(store_path().read_text(encoding="utf-8").encode("utf-8"))
    monkeypatch.setattr(store_mod, "STORE_FILE_MAX", size)
    monkeypatch.setattr(store_mod, "RETIREMENT_HEADROOM", size, raising=False)
    restarted = new_store(clock)
    await restarted.warm()

    restarted.bind_memory_only(lambda slot, _conversation: slot == SLOT)
    await restarted.declare(SLOT, ask())

    written = store_path().read_text(encoding="utf-8")
    assert SLOT not in written and other in written


@pytest.mark.asyncio
async def test_an_expiry_sweep_the_full_file_cannot_take_changes_nothing(store, clock, monkeypatch):
    """A sweep that would grow a file already at the cap is refused, quietly: it
    returns nothing expired and keeps every record as it was."""
    await pin(store, ask())
    on_disk = store_path().read_text(encoding="utf-8")
    monkeypatch.setattr(store_mod, "STORE_FILE_MAX", len(on_disk.encode("utf-8")))
    clock.now += store_mod.ASK_TTL_SECONDS

    assert await store.sweep() == {}

    assert [a["key"] for a in store.snapshot_for_turn(SLOT)["asks"]] == ["scope-override"]
    assert store_path().read_text(encoding="utf-8") == on_disk


@pytest.mark.asyncio
async def test_a_declaration_past_the_slot_limit_is_refused_and_no_slot_is_dropped(
    store, clock, monkeypatch
):
    monkeypatch.setattr(store_mod, "MAX_SLOTS", 2)
    first, second, third = (f"chat-{n}-170000001{i}" for i, n in enumerate("abc"))
    await pin(store, ask("first"), slot=first)
    clock.now += 1
    await pin(store, ask("second"), slot=second)
    on_disk = store_path().read_text(encoding="utf-8")

    clock.now += 1
    with pytest.raises(AskError) as refused:
        await pin(store, ask("third"), slot=third)

    assert refused.value.code == "store_full"
    assert [a["key"] for a in store.asks(first)] == ["first"]
    assert [a["key"] for a in store.asks(second)] == ["second"]
    assert store.asks(third) == []
    assert store_path().read_text(encoding="utf-8") == on_disk
    assert [a["key"] for a in await store.clear(first, None)] == ["first"]


@pytest.mark.asyncio
async def test_a_file_nested_past_the_parsers_limit_loads_as_empty_and_is_left(store, clock):
    """json.loads raises RecursionError, not ValueError, on deep nesting; the store
    still loads, as empty, and the file is not rewritten by the load."""
    blob = '{"slots": ' + "[" * 100_000 + "]" * 100_000 + "}"
    store_path().parent.mkdir(parents=True, exist_ok=True)
    store_path().write_text(blob, encoding="utf-8")
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.loaded and restarted.asks(SLOT) == []
    assert store_path().read_text(encoding="utf-8") == blob


@pytest.mark.asyncio
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
async def test_a_pipe_in_the_files_place_loads_as_empty_without_blocking(store, clock):
    """A pipe reports a size of zero, so only a bounded, non-blocking read is safe."""
    store_path().parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(store_path())
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.loaded and restarted.asks(SLOT) == []


@pytest.mark.asyncio
@pytest.mark.skipif(not os.path.exists("/dev/zero"), reason="needs /dev/zero")
async def test_a_link_to_an_endless_device_loads_as_empty(store, clock):
    """/dev/zero reports a size of zero and never ends: it is refused, not read."""
    store_path().parent.mkdir(parents=True, exist_ok=True)
    os.symlink("/dev/zero", store_path())
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.loaded and restarted.asks(SLOT) == []


@pytest.mark.asyncio
async def test_a_fifth_key_is_refused_with_the_pinned_keys_listed(store):
    for n in range(4):
        await pin(store, ask(f"k{n}"))
    with pytest.raises(AskError) as refused:
        await pin(store, ask("k4"))
    assert refused.value.code == "too_many_asks"
    assert refused.value.extra["keys"] == ["k0", "k1", "k2", "k3"]
    assert "k0, k1, k2, k3" in refused.value.message
    # Replacing a pinned key is not a fifth ask.
    await pin(store, {**ask("k2"), "title": "Replaced"})
    assert [a["key"] for a in store.asks(SLOT)] == ["k0", "k1", "k2", "k3"]


@pytest.mark.asyncio
async def test_asks_past_their_seven_days_never_count_toward_the_limit(state, store, clock):
    """Between sweeps the slot shows no expired ask, so a declaration expires them first:
    the new card lands, and each expired ask gets its own history row."""
    for n in range(4):
        await pin(store, ask(f"k{n}"))
    clock.now += store_mod.ASK_TTL_SECONDS
    assert store.asks(SLOT) == []
    with patch(
        "kiro_crew.dashboard.handlers.waiting_on_you._attested_session",
        new=AsyncMock(return_value=SESSION),
    ):
        async with TestClient(TestServer(make_app(state))) as client:
            resp = await client.post("/api/agent-waiting/set", json=ask("fresh"))
            status, body = resp.status, await resp.json()
    assert status == 200, body
    assert body["keys"] == ["fresh"]
    assert [a["key"] for a in store.asks(SLOT)] == ["fresh"]
    statuses = [
        (r["meta"]["card"]["key"], r["meta"]["card"]["status"]) for r in waiting_rows(state)
    ]
    assert statuses[-5:] == [
        ("k0", "expired"),
        ("k1", "expired"),
        ("k2", "expired"),
        ("k3", "expired"),
        ("fresh", "pinned"),
    ]


@pytest.mark.asyncio
async def test_deleting_before_the_store_loaded_still_removes_the_saved_asks(store, clock):
    await pin(store, ask())
    restarted = new_store(clock)
    assert not restarted.loaded
    assert await restarted.forget(SLOT, SLOT) is True
    assert restarted.asks(SLOT) == []
    reloaded = new_store(clock)
    await reloaded.warm()
    assert reloaded.asks(SLOT) == [] and not reloaded.has_any(SLOT)


@pytest.mark.parametrize(
    "change",
    [
        {"title": "t" * 121},
        {"title": "two\nlines"},
        {"detail": "d" * 1001},
        {"options": [{"label": "l" * 201}]},
        {"options": [{"label": "ok", "description": "d" * 501}]},
        {"options": [{"label": str(n)} for n in range(7)]},
        {"options": [{"label": "same"}, {"label": "same"}]},
        {"key": "Bad Key"},
        {"key": "-leading"},
        {"key": "k" * 41},
    ],
)
def test_over_length_or_malformed_text_is_refused_never_cut(change):
    with pytest.raises(AskError) as refused:
        validate_declaration({**ask(), **change})
    assert refused.value.status == 400


@pytest.mark.asyncio
async def test_an_identical_redeclare_writes_nothing_and_announces_nothing(state, store):
    async with TestClient(TestServer(make_app(state))) as client:
        with patch(
            "kiro_crew.dashboard.handlers.waiting_on_you._attested_session",
            new=AsyncMock(return_value=SESSION),
        ):
            first = await (await client.post("/api/agent-waiting/set", json=ask())).json()
            rows_after_first = len(waiting_rows(state))
            pushes = state.push_slot_patch.call_count
            mtime = store_path().stat().st_mtime_ns
            again = await (await client.post("/api/agent-waiting/set", json=ask())).json()
    assert first["changed"] is True and again["changed"] is False
    assert again["ask"]["ask_id"] == first["ask"]["ask_id"]
    assert len(waiting_rows(state)) == rows_after_first == 1
    assert state.push_slot_patch.call_count == pushes
    assert store_path().stat().st_mtime_ns == mtime


@pytest.mark.asyncio
async def test_pin_after_a_live_chat_becomes_incognito_removes_its_disk_record(state, store, clock):
    store_mod.store_for(state)
    await pin(store, ask("before"), conversation=SLOT)
    state._slots[SLOT].memory_mode = "incognito"

    await pin(store, ask("after"), conversation=SLOT)

    assert SLOT not in store_path().read_text(encoding="utf-8")
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.asks(SLOT, SLOT) == []


@pytest.mark.asyncio
async def test_dismiss_after_a_live_chat_becomes_incognito_removes_its_disk_record(
    state, store, clock
):
    store_mod.store_for(state)
    pinned = await pin(store, ask(), conversation=SLOT)
    state._slots[SLOT].memory_mode = "incognito"

    await store.dismiss(SLOT, pinned["key"], pinned["ask_id"], conversation=SLOT)

    assert SLOT not in store_path().read_text(encoding="utf-8")
    restarted = new_store(clock)
    await restarted.warm()
    assert not restarted.has_any(SLOT, SLOT)


@pytest.mark.asyncio
async def test_answer_after_a_live_chat_becomes_incognito_removes_its_disk_record(
    state, store, clock
):
    store_mod.store_for(state)
    pinned = await pin(store, ask(), conversation=SLOT)
    state._slots[SLOT].memory_mode = "incognito"

    await store.retire(SLOT, pinned["ask_id"], store_mod.REASON_ANSWERED, conversation=SLOT)

    assert SLOT not in store_path().read_text(encoding="utf-8")
    restarted = new_store(clock)
    await restarted.warm()
    assert not restarted.has_any(SLOT, SLOT)


@pytest.mark.asyncio
async def test_an_incognito_sessions_ask_is_not_written_to_disk(state, store, clock):
    state._slots[SLOT].memory_mode = "incognito"
    async with TestClient(TestServer(make_app(state))) as client:
        with patch(
            "kiro_crew.dashboard.handlers.waiting_on_you._attested_session",
            new=AsyncMock(return_value=SESSION),
        ):
            resp = await client.post("/api/agent-waiting/set", json=ask())
            assert resp.status == 200
    assert [a["key"] for a in store.asks(SLOT)] == ["scope-override"]
    assert not store_path().exists()
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.asks(SLOT) == []


@pytest.mark.asyncio
async def test_an_incognito_ask_never_crosses_a_reused_slot_or_reaches_disk(store):
    private = {**ask("private"), "title": "incognito secret"}
    store.bind_memory_only(lambda _slot, conversation: conversation == "private-conversation")

    async def _declare(item, *, conversation):
        await store.declare(SLOT, item, conversation=conversation)

    def _project(conversation):
        return store.asks(SLOT, conversation)

    await _declare(private, conversation="private-conversation")
    replacement_projection = _project("public-conversation")
    await _declare(ask("public"), conversation="public-conversation")

    payload = store_path().read_text(encoding="utf-8")
    assert replacement_projection == []
    assert "incognito secret" not in payload
    assert '"key": "private"' not in payload
    assert [item["key"] for item in _project("public-conversation")] == ["public"]


@pytest.mark.asyncio
async def test_a_session_made_incognito_while_the_declaration_waited_is_not_written(
    state, store, clock
):
    """The slot's mode is read at the store commit, not when the request starts, so
    a tab tightened in place while the body was read keeps the ask in memory only."""
    from kiro_crew.dashboard.chat_utils_slots import tighten_live_slot_memory_mode
    from kiro_crew.dashboard.handlers import waiting_on_you as routes

    real_read = routes._json_object

    async def _read_then_tighten(request):
        body = await real_read(request)
        assert tighten_live_slot_memory_mode(state, SLOT, "incognito")
        return body

    with (
        patch.object(routes, "_json_object", new=_read_then_tighten),
        patch.object(routes, "_attested_session", new=AsyncMock(return_value=SESSION)),
    ):
        async with TestClient(TestServer(make_app(state))) as client:
            resp = await client.post("/api/agent-waiting/set", json=ask())
            assert resp.status == 200
    assert [a["key"] for a in store.asks(SLOT)] == ["scope-override"]
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.asks(SLOT) == []


@pytest.mark.asyncio
async def test_redeclaring_an_unchanged_ask_after_going_incognito_removes_its_disk_copy(
    state, store, clock
):
    from kiro_crew.dashboard.chat_utils_slots import tighten_live_slot_memory_mode

    with patch(
        "kiro_crew.dashboard.handlers.waiting_on_you._attested_session",
        new=AsyncMock(return_value=SESSION),
    ):
        async with TestClient(TestServer(make_app(state))) as client:
            first = await (await client.post("/api/agent-waiting/set", json=ask())).json()
            assert tighten_live_slot_memory_mode(state, SLOT, "incognito")
            again = await (await client.post("/api/agent-waiting/set", json=ask())).json()
    assert again["changed"] is False
    assert again["ask"]["ask_id"] == first["ask"]["ask_id"]
    assert len(waiting_rows(state)) == 1
    assert [a["key"] for a in store.asks(SLOT)] == ["scope-override"]
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.asks(SLOT) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["set", "clear"])
async def test_a_tab_closed_while_its_request_waited_is_refused(state, store, route):
    """A tab that closed before the store changed is not the one that asked, and
    nothing is written."""
    from kiro_crew.dashboard.handlers import waiting_on_you as routes

    if route == "clear":
        store.bind_memory_only(lambda slot, _conversation: slot == SLOT)
        await store.declare(SLOT, ask())
    state._slots[SLOT].memory_mode = "incognito"
    real_read = routes._json_object

    async def _read_then_close(request):
        body = await real_read(request)
        state._slots.pop(SLOT)
        return body

    payload = ask() if route == "set" else {"all": True}
    with (
        patch.object(routes, "_json_object", new=_read_then_close),
        patch.object(routes, "_attested_session", new=AsyncMock(return_value=SESSION)),
    ):
        async with TestClient(TestServer(make_app(state))) as client:
            resp = await client.post(f"/api/agent-waiting/{route}", json=payload)
            status, body = resp.status, await resp.json()
    assert (status, body["code"]) == (404, "slot_not_found")
    assert not store_path().exists()
    assert [a["key"] for a in store.asks(SLOT)] == ([] if route == "set" else ["scope-override"])


@pytest.mark.asyncio
async def test_a_tab_closed_while_its_first_declaration_waits_for_the_store_is_refused(
    state, store
):
    """The live conversation is checked again after the declaration gets the store lock."""
    from kiro_crew.dashboard.handlers import waiting_on_you as routes

    entered_declare = asyncio.Event()
    continue_declare = asyncio.Event()
    real_declare = store.declare

    async def _declare_after_close(*args, **kwargs):
        entered_declare.set()
        await continue_declare.wait()
        return await real_declare(*args, **kwargs)

    with (
        patch.object(store, "declare", new=_declare_after_close),
        patch.object(routes, "_attested_session", new=AsyncMock(return_value=SESSION)),
    ):
        async with TestClient(TestServer(make_app(state))) as client:
            declaring = asyncio.create_task(client.post("/api/agent-waiting/set", json=ask()))
            await entered_declare.wait()
            state._slots.pop(SLOT)
            continue_declare.set()
            resp = await declaring
            status, body = resp.status, await resp.json()

    assert (status, body["code"]) == (404, "slot_not_found")
    assert store.asks(SLOT, SLOT) == []
    assert not store_path().exists()


@pytest.mark.asyncio
async def test_text_is_redacted_before_it_is_stored(state, store):
    def _redact(text):
        return text.replace("PLANTED", "[REDACTED]"), int("PLANTED" in text)

    async with TestClient(TestServer(make_app(state))) as client:
        with (
            patch(
                "kiro_crew.dashboard.handlers.waiting_on_you._attested_session",
                new=AsyncMock(return_value=SESSION),
            ),
            patch("kiro_crew.security.redact_credentials", side_effect=_redact),
        ):
            await client.post(
                "/api/agent-waiting/set",
                json={**ask(), "detail": "use PLANTED", "title": "PLANTED title"},
            )
    pinned = store.asks(SLOT)[0]
    assert "PLANTED" not in pinned["detail"] and "PLANTED" not in pinned["title"]
    assert "PLANTED" not in store_path().read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_conversation_reusing_a_slot_key_leaves_its_predecessors_record(store, clock):
    """Conversation A's tab closed and B was recreated on the same key. Nothing B
    does on the key drops or changes A's record, in memory or on disk, so restoring A
    onto the key recovers its pinned and retired asks."""
    kept = await pin(store, ask("a-kept"), conversation="conversation-a")
    dismissed = await pin(store, ask("a-dismissed"), conversation="conversation-a")
    await store.dismiss(SLOT, dismissed["key"], dismissed["ask_id"], conversation="conversation-a")
    before = store.snapshot_for_turn(SLOT, "conversation-a")

    first = await pin(store, ask("b-first"), conversation="conversation-b")
    await pin(store, ask("b-second"), conversation="conversation-b")
    await store.dismiss(SLOT, first["key"], first["ask_id"], conversation="conversation-b")
    await store.retire_all(SLOT, store_mod.REASON_MESSAGE, conversation="conversation-b")
    _pinned, shown, dropped = await store.turn_view(SLOT, "conversation-b")
    await store.acknowledge_retired(SLOT, shown, dropped, conversation="conversation-b")
    await store.clear(SLOT, None, conversation="conversation-b")
    await store.sweep()

    assert store.snapshot_for_turn(SLOT, "conversation-a") == before
    assert store.asks(SLOT, "conversation-a") == [kept]
    assert store.asks(SLOT, "conversation-b") == []
    restarted = new_store(clock)
    await restarted.warm()
    assert restarted.asks(SLOT, "conversation-a") == [kept]
    _pinned, retired, _dropped = await restarted.turn_view(SLOT, "conversation-a")
    assert [r["key"] for r in retired] == ["a-dismissed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body", "pinned_key"),
    [
        ("/api/agent-waiting/set", ask("new"), None),
        ("/api/agent-waiting/clear", {"key": "old"}, "old"),
    ],
)
async def test_a_route_publication_does_not_write_into_a_successor_conversation(
    state, store, path, body, pinned_key
):
    if pinned_key is not None:
        await pin(store, ask(pinned_key))
    write_started, release_write = threading.Event(), threading.Event()
    real_write = store_mod.signed_json_store.write_locked

    def _slow_write(*args):
        write_started.set()
        assert release_write.wait(timeout=5), "the test never released the write"
        return real_write(*args)

    with (
        patch.object(store_mod.signed_json_store, "write_locked", side_effect=_slow_write),
        patch(
            "kiro_crew.dashboard.handlers.waiting_on_you._attested_session",
            new=AsyncMock(return_value=SESSION),
        ),
    ):
        async with TestClient(TestServer(make_app(state))) as client:
            request = asyncio.create_task(client.post(path, json=body))
            await async_wait_until(lambda: write_started.is_set() or request.done())
            assert write_started.is_set()
            state._slots.pop(SLOT)
            successor = state.get_or_create_slot(SLOT)
            successor.created_at = "successor-conversation"
            release_write.set()
            response = await request
            assert response.status == 200

    assert waiting_rows(state) == []


@pytest.mark.asyncio
async def test_an_expiry_is_recorded_only_in_its_own_conversation(state, store, clock):
    """A closed conversation's ask expiring on a key a successor now holds writes no
    row into the successor's transcript."""
    from kiro_crew.dashboard import waiting_on_you_events as events

    await pin(store, {**ask("a-ask"), "title": "predecessor secret"}, conversation="a")
    clock.now += store_mod.ASK_TTL_SECONDS
    await events.sweep_once(state)

    assert waiting_rows(state) == []
    _pinned, retired, _dropped = await store.turn_view(SLOT, "a")
    assert [(r["key"], r["reason"]) for r in retired] == [("a-ask", store_mod.REASON_EXPIRED)]
