"""App Kit seam 105: gateway-owned floors and the live launch's measured tier."""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state
from sandbox_floor_helpers import delete_chat, share_store, started_tier

from kiro_crew import chat_sandbox_floor, sandbox
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.config.paths import data_home
from kiro_crew.history_files import transcript_stem
from kiro_crew.testing.wait import await_until

APP = "slot-probe"
KEY = f"{APP}-job-1"
SESSION = f"dashboard:{KEY}"


def _path(key=SESSION):
    digest = hashlib.sha256(transcript_stem(key).encode()).hexdigest()
    return data_home() / "vouched-executions" / f"{digest}.floor.json"


def _record(key=SESSION, floor="strict"):
    path = _path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"session_key": transcript_stem(key), "floor": floor}))
    return path


def _state(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    state.sessions.get_provider.return_value = None
    state.sessions.session_keys.return_value = set()
    share_store(monkeypatch, state)
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [{}, {"sandbox_floor": "standard"}])
async def test_restart_ignores_an_edited_transcript_floor(tmp_path, monkeypatch, metadata):
    state = _state(tmp_path, monkeypatch)
    await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    path = state.conversation_log._path(SESSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"_type": "metadata", "app": APP, **metadata}) + "\n")
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    assert await started_tier(SESSION) == "strict"
    assert json.loads(_path().read_text())["floor"] == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["deleted", "replaced", "corrupt", "compacted"])
async def test_transcript_rewrites_cannot_remove_a_floor(tmp_path, monkeypatch, damage):
    state = _state(tmp_path, monkeypatch)
    await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    path = state.conversation_log._path(SESSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"_type":"metadata"}\n')
    if damage == "deleted":
        path.unlink()
    elif damage == "corrupt":
        path.write_text("{not json\n")
    elif damage == "replaced":
        path.unlink()
        path.write_text('{"_type":"metadata","sandbox_floor":"standard"}\n')
    else:
        path.write_text('{"_type":"metadata"}\n{"role":"assistant","text":"summary"}\n')
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    # The identity reader has its own refusal for a damaged transcript. Isolate the
    # floor's admission, including the live-identity path that needs no transcript.
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda key: None)
    assert await started_tier(SESSION) == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["directory", "eacces", "malformed", "wrong-key", "unknown"])
async def test_bad_floor_record_refuses_start_and_open(tmp_path, monkeypatch, damage):
    from pathlib import Path
    from unittest.mock import Mock

    from sandbox_floor_helpers import session_manager

    state = _state(tmp_path, monkeypatch)
    path = _record()
    if damage == "directory":
        path.unlink()
        path.mkdir()
    elif damage == "malformed":
        path.write_text("{not json")
    elif damage == "wrong-key":
        path.write_text(json.dumps({"session_key": "another", "floor": "strict"}))
    elif damage == "unknown":
        path.write_text(json.dumps({"session_key": transcript_stem(SESSION), "floor": "future"}))
    before = None if path.is_dir() else path.read_bytes()
    if damage == "eacces":
        read = Path.read_text

        def denied(self, *args, **kwargs):
            if self == path:
                raise PermissionError(13, "denied", str(path))
            return read(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", denied)
    await asyncio.to_thread(chat_sandbox_floor.warm_saved_floors)
    assert chat_sandbox_floor.floor_for(SESSION) == ""
    manager = session_manager()
    factory = Mock(side_effect=AssertionError("factory must not be reached"))
    monkeypatch.setattr(manager, "_provider_factory", factory)
    try:
        with pytest.raises(
            ValueError,
            match=r"^(Cannot read the sandbox floor|Invalid sandbox floor record).*"
            r"; the session was not started$",
        ):
            await manager.get_or_create(SESSION)
        factory.assert_not_called()
        with pytest.raises(OSError, match="sandbox floor"):
            await ChatSlotSDK(APP).open(state, KEY, sandbox="standard")
        assert state.get_slot(KEY) is None
        assert chat_sandbox_floor.floor_for(SESSION) == ""
        assert (None if path.is_dir() else path.read_bytes()) == before
    finally:
        await manager.close_all()


@pytest.mark.asyncio
async def test_missing_floor_record_starts_normally(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    assert not _path().exists()
    assert await started_tier(SESSION) == "auto"


@pytest.mark.asyncio
async def test_open_is_durable_before_birth_and_raise_only(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    sdk = ChatSlotSDK(APP)
    mint = state.get_or_create_slot

    def checked_mint(*args, **kwargs):
        assert json.loads(_path().read_text())["floor"] == "strict"
        return mint(*args, **kwargs)

    monkeypatch.setattr(state, "get_or_create_slot", checked_mint)
    slot, created = await sdk.open(state, KEY, sandbox="strict")
    assert created
    assert await sdk.open(state, KEY, sandbox="standard") == (slot, False)
    assert chat_sandbox_floor.floor_for(SESSION) == "strict"
    assert json.loads(_path().read_text())["floor"] == "strict"
    assert chat_sandbox_floor.slot_floor(slot) == "strict"
    assert (sdk.status(state, KEY) or {})["sandbox_level"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [False, True])
async def test_cancelled_open_finishes_floor_and_slot(tmp_path, monkeypatch, existing):
    state = _state(tmp_path, monkeypatch)
    sdk = ChatSlotSDK(APP)
    slot = (await sdk.open(state, KEY, sandbox="standard"))[0] if existing else None
    entered, committed, checkpoint = asyncio.Event(), asyncio.Event(), asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    write = chat_sandbox_floor.save_floor

    def parked(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "floor write never released"
        result = write(*args, **kwargs)
        loop.call_soon_threadsafe(committed.set)
        return result

    monkeypatch.setattr(chat_sandbox_floor, "save_floor", parked)
    task = asyncio.create_task(sdk.open(state, KEY, sandbox="strict"))
    try:
        await await_until(entered)
        for _ in range(2):
            checkpoint.clear()
            task.cancel()
            # FIFO: dispatch the cancellation before acknowledging this checkpoint.
            loop.call_soon(checkpoint.set)
            await await_until(checkpoint)
            assert not task.done(), "cancellation abandoned the floor write"
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task)
        await await_until(committed)
    live = state.get_slot(KEY)
    assert live is not None and (not existing or live is slot)
    assert list(state._slots) == [KEY]
    assert chat_sandbox_floor.read_floor(SESSION) == "strict"
    assert chat_sandbox_floor.slot_floor(live) == "strict"
    assert not chat_sandbox_floor._OPENING


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "plain",
        "restored",
        "prior-disk",
        "prior-cache",
        "confirmed",
        "confirmed-unfloored",
        "raised",
        "linked-disk",
        "linked-cache",
        "unlink-fails",
        "winner-deleted",
    ],
)
async def test_refused_open_removes_only_its_unshared_floor(tmp_path, monkeypatch, caplog, case):
    from pathlib import Path

    from kiro_crew.apps import chat_slot_sdk
    from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused

    state = _state(tmp_path, monkeypatch)
    if case == "prior-disk":
        _record()
    elif case == "prior-cache":
        chat_sandbox_floor.note_floor(SESSION, "strict")
    entered, removing = asyncio.Event(), asyncio.Event()
    release, unlink_release = threading.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    write, unlink = chat_sandbox_floor.save_floor, Path.unlink
    requested = "cc" if case == "raised" else "strict"
    first_write = True

    def parked(*args, **kwargs):
        nonlocal first_write
        if first_write:
            first_write = False
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(30), "floor write never released"
        return write(*args, **kwargs)

    first_result = True

    async def hop(fn, *args, **kwargs):
        nonlocal first_result
        result = await asyncio.to_thread(fn, *args, **kwargs)
        if fn.__name__ == "save_floor" and first_result:
            first_result = False
            if case == "restored":
                await chat_sandbox_floor.restore_saved_floor(SESSION)
            elif case in {"confirmed", "confirmed-unfloored", "raised"}:
                # A second registry lets the other open finish before this one's
                # ownership recheck, without changing the person's winning slot.
                other = _make_state(tmp_path / "other")
                tier = None if case == "confirmed-unfloored" else "strict"
                await ChatSlotSDK(APP).open(other, KEY, sandbox=tier)
        return result

    def fail_unlink(path, *args, **kwargs):
        if path == _path() and case in {"unlink-fails", "winner-deleted"}:
            loop.call_soon_threadsafe(removing.set)
            assert unlink_release.wait(30), "floor removal never released"
            raise OSError("floor removal failed")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(chat_sandbox_floor, "save_floor", parked)
    monkeypatch.setattr(
        chat_slot_sdk, "asyncio", SimpleNamespace(**{**vars(asyncio), "to_thread": hop})
    )
    monkeypatch.setattr(Path, "unlink", fail_unlink)
    task = asyncio.create_task(ChatSlotSDK(APP).open(state, KEY, sandbox=requested))
    try:
        await await_until(entered)
        winner = state.get_or_create_slot(name=KEY)
        if case.startswith("linked-"):
            linked = "cron:winner-floor"
            if case == "linked-disk":
                _record(linked)
            else:
                chat_sandbox_floor.note_floor(linked, "strict")
            winner.linked_session_key = linked
        release.set()
        if case in {"unlink-fails", "winner-deleted"}:
            await await_until(removing)
            if case == "winner-deleted":
                state._slots.pop(KEY)
            unlink_release.set()
        with pytest.raises(ChatSlotRefused):
            await await_until(task)
    finally:
        release.set()
        unlink_release.set()
        await await_until(asyncio.gather(task, return_exceptions=True))
    assert state.get_slot(KEY) is (None if case == "winner-deleted" else winner)
    kept = case not in {"plain", "restored"}
    assert _path().exists() is kept
    assert chat_sandbox_floor.floor_for(SESSION) == ("strict" if kept else "")
    assert await started_tier(SESSION) == ("strict" if kept else "auto")
    if case.startswith("linked-"):
        assert chat_sandbox_floor.floor_for(linked) == "strict"
    if case in {"unlink-fails", "winner-deleted"}:
        assert "Cannot retire sandbox floor" in caplog.text
    assert not chat_sandbox_floor._OPENING
    assert not getattr(chat_sandbox_floor, "_OPEN_CLAIMS", {})


@pytest.mark.asyncio
async def test_refused_open_io_leaves_cache_unlocked_and_keeps_a_live_raise(tmp_path, monkeypatch):
    from pathlib import Path

    from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused

    state = _state(tmp_path, monkeypatch)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    write, read, unlink = chat_sandbox_floor.save_floor, chat_sandbox_floor.read_floor, Path.unlink
    path = _path()
    reads, removed = set(), []

    def check_cache_lock(*, raise_floor=False):
        checked = threading.Event()
        acquired = []

        def on_loop():
            held = chat_sandbox_floor._CACHE_LOCK.acquire(blocking=False)
            acquired.append(held)
            try:
                if held and raise_floor:
                    chat_sandbox_floor.note_floor(SESSION, "strict")
            finally:
                if held:
                    chat_sandbox_floor._CACHE_LOCK.release()
                checked.set()

        assert threading.current_thread() is not threading.main_thread()
        loop.call_soon_threadsafe(on_loop)
        assert checked.wait(30), "cache-lock probe never ran"
        assert acquired == [True], "floor I/O holds the loop's cache lock"

    def parked(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "floor write never released"
        return write(*args, **kwargs)

    def checked_read(key):
        check_cache_lock()
        reads.add(key)
        return read(key)

    def checked_unlink(target, *args, **kwargs):
        if target == path:
            check_cache_lock(raise_floor=True)
            removed.append(target)
        return unlink(target, *args, **kwargs)

    monkeypatch.setattr(chat_sandbox_floor, "save_floor", parked)
    monkeypatch.setattr(chat_sandbox_floor, "read_floor", checked_read)
    monkeypatch.setattr(Path, "unlink", checked_unlink)
    task = asyncio.create_task(ChatSlotSDK(APP).open(state, KEY, sandbox="cc"))
    linked = "cron:winner-without-floor"
    try:
        await await_until(entered)
        winner = state.get_or_create_slot(name=KEY)
        winner.linked_session_key = linked
        release.set()
        with pytest.raises(ChatSlotRefused):
            await await_until(task)
    finally:
        release.set()
        await await_until(asyncio.gather(task, return_exceptions=True))
    assert {chat_sandbox_floor._key(key) for key in (SESSION, linked)} <= reads
    assert removed == [path] and not path.exists()
    assert state.get_slot(KEY) is winner
    assert chat_sandbox_floor._FLOORS[chat_sandbox_floor._key(SESSION)] == "strict"
    assert not chat_sandbox_floor._OPENING
    assert not chat_sandbox_floor._OPEN_CLAIMS


@pytest.mark.asyncio
@pytest.mark.parametrize("previous", ["", "cc"])
@pytest.mark.parametrize("failure", ["construction", "reserved", "birth"])
async def test_failed_slot_birth_retires_only_new_floor(tmp_path, monkeypatch, previous, failure):
    state = _state(tmp_path, monkeypatch)
    sdk = ChatSlotSDK("member" if failure == "reserved" else APP)
    key = f"{sdk.app_name}-job-1"
    session = f"dashboard:{key}"
    if previous:
        await asyncio.to_thread(chat_sandbox_floor.save_floor, session, previous)

    def fail(*args, **kwargs):
        raise ValueError("slot birth failed")

    with monkeypatch.context() as patch:
        if failure == "construction":
            patch.setattr(state, "_slots_under_construction", {key})
        elif failure == "birth":
            patch.setattr("kiro_crew.dashboard.transcript_binding.bind_transcript", fail)
        message = {
            "construction": "still being built",
            "reserved": "member thread slots",
            "birth": "slot birth failed",
        }[failure]
        with pytest.raises(ValueError, match=message):
            await sdk.open(state, key, sandbox="strict")
    assert state.get_slot(key) is None
    assert chat_sandbox_floor.read_floor(session) == ("strict" if previous else "")
    assert not chat_sandbox_floor._OPENING
    monkeypatch.setattr("kiro_crew.apps.hidden_sessions.may_hide_sessions", lambda app: True)
    await sdk.open(state, key, hidden=failure == "reserved")
    assert await started_tier(session) == ("strict" if previous else "auto")


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [False, True])
async def test_failed_write_publishes_nothing(tmp_path, monkeypatch, existing):
    from kiro_crew import atomic_write

    state = _state(tmp_path, monkeypatch)
    sdk = ChatSlotSDK(APP)
    slot = (await sdk.open(state, KEY))[0] if existing else None

    def fail(*args, **kwargs):
        raise OSError("floor write failed")

    monkeypatch.setattr(atomic_write, "atomic_write", fail)
    with pytest.raises(OSError, match="floor write failed"):
        await sdk.open(state, KEY, sandbox="strict")
    assert state.get_slot(KEY) is slot
    assert chat_sandbox_floor.floor_for(SESSION) == ""
    assert not _path().exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", ["", "standard"])
async def test_linked_open_stages_every_record_before_publishing(tmp_path, monkeypatch, initial):
    import errno

    from kiro_crew import atomic_write

    state = _state(tmp_path, monkeypatch)
    linked = "cron:linked-floor"
    slot = state.get_or_create_slot(name=KEY, app=APP, linked_session_key=linked)
    sdk = ChatSlotSDK(APP)
    await sdk.open(state, KEY, sandbox=initial or None)
    paths = [_path(linked), _path()]
    before = [path.read_bytes() if path.exists() else None for path in paths]
    cache = dict(chat_sandbox_floor._FLOORS)
    status = sdk.status(state, KEY)
    write = atomic_write.atomic_write
    writes = []

    def fail_second(path, content, **kwargs):
        writes.append(path)
        if len(writes) == 2:
            raise OSError(errno.ENOSPC, "floor record disk full")
        return write(path, content, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(atomic_write, "atomic_write", fail_second)
        with pytest.raises(OSError, match="floor record disk full"):
            await sdk.open(state, KEY, sandbox="strict")
    assert len(writes) == 2
    assert [path.read_bytes() if path.exists() else None for path in paths] == before
    assert chat_sandbox_floor._FLOORS == cache
    assert sdk.status(state, KEY) == status
    assert state.get_slot(KEY) is slot
    assert set(paths[0].parent.iterdir()) == {path for path in paths if path.exists()}

    await sdk.open(state, KEY, sandbox="strict")
    assert [chat_sandbox_floor.read_floor(key) for key in (SESSION, linked)] == ["strict"] * 2
    assert [chat_sandbox_floor.floor_for(key) for key in (SESSION, linked)] == ["strict"] * 2
    assert chat_sandbox_floor.slot_floor(slot) == "strict"
    assert set(paths[0].parent.iterdir()) == set(paths)


@pytest.mark.asyncio
async def test_linked_open_keeps_stricter_records_after_a_publish_failure(tmp_path, monkeypatch):
    from kiro_crew import atomic_write

    state = _state(tmp_path, monkeypatch)
    linked = "cron:linked-floor"
    state.get_or_create_slot(name=KEY, app=APP, linked_session_key=linked)
    sdk = ChatSlotSDK(APP)
    await sdk.open(state, KEY, sandbox="standard")
    publish = atomic_write.publish_replacement
    replaced = []

    def fail_second(staged, path, **kwargs):
        if path.name.endswith(".floor.json"):
            if replaced:
                raise OSError("floor replace failed")
            replaced.append(path)
        return publish(staged, path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(atomic_write, "publish_replacement", fail_second)
        with pytest.raises(OSError, match="floor replace failed"):
            await sdk.open(state, KEY, sandbox="strict")
    assert replaced == [_path()]
    assert [chat_sandbox_floor.read_floor(key) for key in (SESSION, linked)] == [
        "strict",
        "standard",
    ]
    assert [chat_sandbox_floor.floor_for(key) for key in (SESSION, linked)] == [
        "strict",
        "standard",
    ]
    assert chat_sandbox_floor.slot_floor(state.get_slot(KEY)) == "strict"
    assert set(_path().parent.iterdir()) == {_path(), _path(linked)}
    slot = state.get_slot(KEY)
    assert await sdk.archive(state, slot)
    await sdk.open(state, KEY)
    assert await started_tier(SESSION) == "strict"
    state.get_slot(KEY).linked_session_key = linked
    await sdk.open(state, KEY, sandbox="strict")
    assert [chat_sandbox_floor.read_floor(key) for key in (linked, SESSION)] == ["strict"] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", ["standard", "strict"])
async def test_a_save_removes_unpublished_stage_leftovers(tmp_path, monkeypatch, requested):
    from kiro_crew import atomic_write

    _state(tmp_path, monkeypatch)
    await asyncio.to_thread(chat_sandbox_floor.save_floor, SESSION, "standard")
    staged = _path().with_suffix(".json.stage")
    atomic_write.atomic_write(
        staged, json.dumps({"session_key": transcript_stem(SESSION), "floor": "cc"}), fsync=True
    )
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    await asyncio.to_thread(chat_sandbox_floor.warm_saved_floors)
    assert chat_sandbox_floor.floor_for(SESSION) == "standard"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, SESSION, requested)
    assert chat_sandbox_floor.read_floor(SESSION) == requested
    assert chat_sandbox_floor.floor_for(SESSION) == requested
    assert not staged.exists()


@pytest.mark.asyncio
async def test_concurrent_raises_are_serialized_off_loop(tmp_path, monkeypatch):
    from kiro_crew import atomic_write

    state = _state(tmp_path, monkeypatch)
    sdk = ChatSlotSDK(APP)
    write = atomic_write.atomic_write
    threads = []

    def checked(*args, **kwargs):
        threads.append(threading.current_thread() is threading.main_thread())
        return write(*args, **kwargs)

    monkeypatch.setattr(atomic_write, "atomic_write", checked)
    await asyncio.gather(*(sdk.open(state, KEY, sandbox=t) for t in ("cc", "strict", "standard")))
    assert json.loads(_path().read_text())["floor"] == "strict"
    assert chat_sandbox_floor.floor_for(SESSION) == "strict"
    assert threads and not any(threads)


@pytest.mark.asyncio
async def test_vouch_withdrawal_keeps_the_floor(tmp_path, monkeypatch):
    from kiro_crew._durable_vouch import forget_durable_vouch, record_durable_vouch

    state = _state(tmp_path, monkeypatch)
    await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    record_durable_vouch(SESSION, {"scope": "test"})
    forget_durable_vouch(SESSION)
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    assert await started_tier(SESSION) == "strict"
    assert json.loads(_path().read_text())["floor"] == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_key", [SESSION, transcript_stem(SESSION)])
async def test_delete_then_reopen_without_a_floor_starts_at_the_gateway(
    tmp_path, monkeypatch, delete_key
):
    state = _state(tmp_path, monkeypatch)
    sdk = ChatSlotSDK(APP)
    await sdk.open(state, KEY, sandbox="strict")
    await asyncio.to_thread(state.conversation_log.update_metadata, SESSION, {"app": APP})
    assert await delete_chat(state, delete_key)
    assert not _path().exists()
    assert chat_sandbox_floor.floor_for(SESSION) == ""
    state.get_or_create_slot(name=KEY, app=APP)
    assert chat_sandbox_floor.slot_floor(state.get_slot(KEY)) == ""
    await sdk.open(state, KEY)
    assert chat_sandbox_floor.slot_floor(state.get_slot(KEY)) == ""
    assert await started_tier(SESSION) == "auto"
    state._slots.clear()
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    assert await started_tier(SESSION) == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["failed-unlink", "runtime", "slot", "opening"])
async def test_retirement_preserves_a_floor_when_it_cannot_unlink(tmp_path, monkeypatch, holder):
    from contextlib import nullcontext
    from pathlib import Path

    state = _state(tmp_path, monkeypatch)
    await asyncio.to_thread(chat_sandbox_floor.save_floor, SESSION, "strict")
    if holder == "failed-unlink":
        unlink = Path.unlink

        def refused(path, *args, **kwargs):
            if path == _path():
                raise PermissionError("floor is busy")
            return unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", refused)
    elif holder == "runtime":
        state.sessions.session_keys.return_value = {SESSION}
    elif holder == "slot":
        state.get_or_create_slot(name=KEY, app=APP)
    held = chat_sandbox_floor.opening(state, [SESSION]) if holder == "opening" else nullcontext()
    with held:
        await chat_sandbox_floor.retire_floors(state, [SESSION])
    assert _path().exists()
    assert chat_sandbox_floor.floor_for(SESSION) == "strict"


@pytest.mark.asyncio
async def test_delete_keeps_a_live_runtime_floor(tmp_path, monkeypatch):
    from sandbox_floor_helpers import session_manager

    state = _state(tmp_path, monkeypatch)
    await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    await asyncio.to_thread(state.conversation_log.update_metadata, SESSION, {"app": APP})
    manager = session_manager()
    state.sessions = manager
    try:
        await manager.get_or_create(SESSION)
        manager.release(SESSION)
        state._slots.clear()
        assert await delete_chat(state, SESSION)
        assert _path().exists()
    finally:
        await manager.close_all()


@pytest.mark.parametrize("stalled", [False, True])
@pytest.mark.parametrize("host_kind", ["client", "runtime", "shared", "provider"])
@pytest.mark.parametrize(
    "wrapped,tier,alive,expected",
    [
        (True, "strict", True, "strict"),
        (True, "cc", True, "cc"),
        (False, "off", True, "off"),
        (False, "strict", True, "strict"),
        (True, "", True, ""),
        (True, "strict", False, ""),
        (False, "", False, ""),
    ],
)
def test_status_reports_only_the_live_process_record(
    tmp_path, monkeypatch, host_kind, wrapped, tier, alive, expected, stalled
):
    from kiro_crew.acp.client_class import AcpClient
    from kiro_crew.acp.runtime_class import AcpRuntime
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.acp import AcpProvider

    state = _state(tmp_path, monkeypatch)
    state.get_or_create_slot(name=KEY, app=APP)
    host: Any = object.__new__(AcpClient if host_kind in {"client", "provider"} else AcpRuntime)
    host._process = SimpleNamespace(returncode=None) if alive else None
    host._dead = stalled
    host._sandbox_wrapped_by_crew = wrapped
    host._spawn_sandbox_tier = "strict"
    host._applied_sandbox_tier = tier
    host._sandbox_mode = "auto"
    provider: Any = host
    if host_kind == "shared":
        provider = object.__new__(AcpSessionProvider)
        provider._runtime = host
    elif host_kind == "provider":
        provider = object.__new__(AcpProvider)
        provider._client = host
    state.sessions.get_provider.return_value = provider

    def no_io(*args, **kwargs):
        raise AssertionError("status must not probe or load config")

    monkeypatch.setattr(sandbox, "detect_backend", no_io)
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", no_io)
    assert "sandbox_floor" not in (ChatSlotSDK(APP).status(state, KEY) or {})
    assert (ChatSlotSDK(APP).status(state, KEY) or {})["sandbox_level"] == expected
    host._sandbox_mode = "off"
    assert (ChatSlotSDK(APP).status(state, KEY) or {})["sandbox_level"] == expected
    if alive:
        assert host._process is not None
        host._process.returncode = 0
        assert (ChatSlotSDK(APP).status(state, KEY) or {})["sandbox_level"] == ""


@pytest.mark.asyncio
async def test_a_forged_delete_link_cannot_remove_another_floor(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    victim = "dashboard:victim"
    _record(victim)
    await asyncio.to_thread(
        state.conversation_log.update_metadata, SESSION, {"linked_session_key": victim}
    )
    assert await asyncio.to_thread(state.conversation_log.delete_session, SESSION)
    assert _path(victim).exists()
    assert await started_tier(victim) == "strict"


@pytest.mark.asyncio
async def test_unchanged_write_refreshes_cache_without_fs_work(tmp_path, monkeypatch):
    from kiro_crew import atomic_write, platform_compat

    _state(tmp_path, monkeypatch)
    await asyncio.to_thread(chat_sandbox_floor.save_floor, SESSION, "strict")
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})

    def forbidden(*args, **kwargs):
        raise AssertionError("an unchanged floor must not write or chmod")

    monkeypatch.setattr(atomic_write, "atomic_write", forbidden)
    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", forbidden)
    assert await asyncio.to_thread(chat_sandbox_floor.save_floor, SESSION, "standard") == "strict"
    assert chat_sandbox_floor.floor_for(SESSION) == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("previous", ["", "cc"])
@pytest.mark.parametrize("failure", ["permission", "delete"])
async def test_failed_reopen_retires_only_new_floor(tmp_path, monkeypatch, previous, failure):
    from contextlib import nullcontext

    from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused

    state = _state(tmp_path, monkeypatch)
    sdk = ChatSlotSDK(APP)
    await sdk.open(state, KEY, sandbox=previous or None)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    write = chat_sandbox_floor.save_floor

    def parked(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "floor write never released"
        return write(*args, **kwargs)

    monkeypatch.setattr(chat_sandbox_floor, "save_floor", parked)

    def no_permission(app):
        assert not chat_sandbox_floor._OPENING, "the prior attempt must release before retrying"
        return False

    monkeypatch.setattr("kiro_crew.apps.hidden_sessions.may_hide_sessions", no_permission)
    task = asyncio.create_task(
        sdk.open(state, KEY, hidden=failure == "permission", sandbox="strict")
    )
    window = (
        state.conversation_log.delete_in_flight_window(SESSION)
        if failure == "delete"
        else nullcontext()
    )
    try:
        await await_until(entered)
        state._slots.pop(KEY)
        with window:
            release.set()
            with pytest.raises(ChatSlotRefused, match="may not hide|being deleted"):
                await await_until(task)
    finally:
        release.set()
        if not task.done():
            await await_until(asyncio.gather(task, return_exceptions=True))
    assert state.get_slot(KEY) is None
    assert chat_sandbox_floor.read_floor(SESSION) == ("strict" if previous else "")
    assert not chat_sandbox_floor._OPENING
    await sdk.open(state, KEY)
    assert await started_tier(SESSION) == ("strict" if previous else "auto")


@pytest.mark.asyncio
async def test_open_refuses_delete_window(tmp_path, monkeypatch):
    from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused

    state = _state(tmp_path, monkeypatch)
    with state.conversation_log.delete_in_flight_window(SESSION):
        with pytest.raises(ChatSlotRefused, match="being deleted"):
            await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    assert state.get_slot(KEY) is None
    assert not _path().exists()


@pytest.mark.asyncio
async def test_absent_record_replaces_stale_cache_on_open(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    sdk = ChatSlotSDK(APP)
    await sdk.open(state, KEY, sandbox="strict")
    state._slots.clear()
    _path().unlink()
    slot, _ = await sdk.open(state, KEY)
    assert chat_sandbox_floor.slot_floor(slot) == ""
    assert await started_tier(SESSION) == "auto"
    state._slots.clear()
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    assert await started_tier(SESSION) == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("sync", [False, True])
async def test_boot_restore_warms_status_before_any_start(tmp_path, monkeypatch, sync):
    from kiro_crew.dashboard import chat_persistence as persistence

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _state(tmp_path / "sessions", monkeypatch)
    await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    await asyncio.to_thread(state.conversation_log.update_metadata, SESSION, {"app": APP})
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": [KEY], "ts": 0.0}))
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    restored = _state(tmp_path / "sessions", monkeypatch)
    if sync:
        assert await asyncio.to_thread(persistence.restore_open_slots, restored) == 1
    else:
        assert await persistence.restore_open_slots_async(restored) == 1
    status = ChatSlotSDK(APP).status(restored, KEY)
    assert status is not None
    assert chat_sandbox_floor.slot_floor(restored.get_slot(KEY)) == "strict"
    assert status["sandbox_level"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["restored", "cancelled", "error"])
async def test_boot_floor_read_holds_restore_guard(tmp_path, monkeypatch, outcome):
    from kiro_crew.dashboard import chat_persistence as persistence
    from kiro_crew.ledger_wake import worker_closed

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _state(tmp_path / "sessions", monkeypatch)
    await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    await asyncio.to_thread(state.conversation_log.update_metadata, SESSION, {"app": APP})
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": [KEY], "ts": 0.0}))
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    restored = _state(tmp_path / "sessions", monkeypatch)
    entered, finished = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    warm = chat_sandbox_floor.warm_saved_floors

    def parked():
        loop.call_soon_threadsafe(entered.set)
        try:
            assert release.wait(30), "floor read never released"
            if outcome == "error":
                raise OSError("floor read failed")
            warm()
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(chat_sandbox_floor, "warm_saved_floors", parked)
    task = asyncio.create_task(persistence.restore_open_slots_async(restored))
    try:
        await await_until(entered)
        assert restored.restoring_open_slots is True
        assert restored.get_slot(KEY) is None
        assert restored.slot_exists(KEY)
        assert not worker_closed(restored, KEY)
        assert not restored.open_slots_restored
        if outcome == "cancelled":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await await_until(task)
        else:
            release.set()
            if outcome == "error":
                with pytest.raises(OSError, match="floor read failed"):
                    await await_until(task)
            else:
                assert await await_until(task) == 1
                assert chat_sandbox_floor.slot_floor(restored.get_slot(KEY)) == "strict"
        assert restored.restoring_open_slots is False
        assert restored.open_slots_restored is (outcome == "restored")
    finally:
        release.set()
        await await_until(asyncio.gather(task, return_exceptions=True))
        await await_until(finished)


@pytest.mark.asyncio
async def test_pending_open_survives_delete_between_write_and_mint(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    await asyncio.to_thread(state.conversation_log.update_metadata, SESSION, {"app": APP})
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    write = chat_sandbox_floor.save_floor

    def parked(*args, **kwargs):
        written = write(*args, **kwargs)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10), "the open was never released"
        return written

    monkeypatch.setattr(chat_sandbox_floor, "save_floor", parked)
    task = asyncio.create_task(ChatSlotSDK(APP).open(state, KEY, sandbox="strict"))
    try:
        await await_until(entered)
        assert json.loads(_path().read_text())["floor"] == "strict"
        assert state.get_slot(KEY) is None
        assert await delete_chat(state, SESSION)
        assert _path().exists()
    finally:
        release.set()
        slot, created = await await_until(task)
    assert created and state.get_slot(KEY) is slot
    assert json.loads(_path().read_text())["floor"] == "strict"
    assert not chat_sandbox_floor._OPENING


def test_delete_generation_tracks_nested_windows_across_logs(tmp_path):
    from kiro_crew.history import ConversationLog

    class OtherLog(ConversationLog):
        pass

    log = ConversationLog(tmp_path / "first")
    other = OtherLog(tmp_path / "second")
    before = log.delete_generation()
    with log.delete_in_flight_window(SESSION):
        assert other.delete_generation() == before + 1
        with other.delete_in_flight_window("dashboard:another-chat"):
            assert log.delete_generation() == before + 2
        assert log.delete_generation() == before + 3
    assert other.delete_generation() == before + 4


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden", [False, True])
@pytest.mark.parametrize("requested", [None, "strict"])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("deletion", ["same", "unrelated", "in-flight"])
async def test_delete_during_floor_save_rechecks_legacy_ownership(
    tmp_path, monkeypatch, hidden, requested, legacy, deletion
):
    from contextlib import ExitStack

    from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(ChatSlotSDK, "_legacy_prefixes", lambda self: ("crew-",))
    monkeypatch.setattr("kiro_crew.apps.hidden_sessions.may_hide_sessions", lambda app: True)
    key = "crew-saved-chat" if legacy else KEY
    session = f"dashboard:{key}"
    deleted = "dashboard:unrelated-chat" if deletion == "unrelated" else session
    log = state.conversation_log
    for saved_key in {session, deleted}:
        await asyncio.to_thread(log.update_metadata, saved_key, {"app": APP})
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    write = chat_sandbox_floor.save_floor

    def parked(*args, **kwargs):
        result = write(*args, **kwargs)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "floor save never released"
        return result

    monkeypatch.setattr(chat_sandbox_floor, "save_floor", parked)
    task = asyncio.create_task(ChatSlotSDK(APP).open(state, key, hidden=hidden, sandbox=requested))
    try:
        await await_until(entered)
        assert state.get_slot(key) is None
        with ExitStack() as windows:
            if deletion == "in-flight":
                windows.enter_context(log.delete_in_flight_window(deleted))
            if deletion == "unrelated":
                assert await asyncio.to_thread(log.delete_session, deleted)
            else:
                assert await delete_chat(state, deleted)
            release.set()
            if legacy and deletion != "unrelated":
                with pytest.raises(ChatSlotRefused, match="legacy key|being deleted"):
                    await await_until(task)
                assert state.get_slot(key) is None
                assert not _path(session).exists()
                assert chat_sandbox_floor.floor_for(session) == ""
            else:
                slot, created = await await_until(task)
                assert created and state.get_slot(key) is slot
                assert slot._app == APP
                assert chat_sandbox_floor.read_floor(session) == (requested or "")
    finally:
        release.set()
        await await_until(asyncio.gather(task, return_exceptions=True))
    assert not chat_sandbox_floor._OPENING


@pytest.mark.asyncio
async def test_retirement_holds_alias_windows_and_never_blocks_the_loop(tmp_path, monkeypatch):
    from pathlib import Path

    from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused

    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot(name=KEY, app=APP, linked_session_key="cron:linked-floor")
    await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    # The claim names the retired slot's own key as well as its transcript key.
    from kiro_crew.dashboard.handlers.sessions_parts.delete_claim import _HistoryDeleteClaim
    from kiro_crew.dashboard.handlers.sessions_parts.slot_teardown import (
        _remove_slot_for_history_key,
    )

    claim = _HistoryDeleteClaim(KEY, slot, "cron:linked-floor", "cron:linked-floor", 0, True, True)
    state._slots.clear()
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    unlink = Path.unlink

    def parked(path, *args, **kwargs):
        if path == _path():
            assert threading.current_thread() is not threading.main_thread()
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(10), "floor unlink never released"
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", parked)
    with state.conversation_log.delete_in_flight_window("cron:linked-floor"):
        task = asyncio.create_task(
            _remove_slot_for_history_key(state, "cron:linked-floor", delete_claim=claim)
        )
        try:
            await await_until(entered)
            assert state.conversation_log.delete_in_flight(SESSION)
            task.cancel()
            with pytest.raises(ChatSlotRefused, match="being deleted"):
                await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await await_until(task)
    assert not _path().exists()
    assert not state.conversation_log.delete_in_flight(SESSION)


@pytest.mark.parametrize(
    "wrapped,before,after,reported",
    [
        (True, "strict", "strict", "strict"),
        (False, "strict", "strict", None),
        (False, "off", "off", "off"),
        (True, "auto", "auto", "standard"),
        (True, "auto", "standard", "standard"),
        (True, "standard", "strict", "cc"),
        (True, "strict", "standard", "strict"),
        (True, "standard", "standard", "strict"),
        (True, "strict", "strict", None),
        (False, "off", "off", None),
    ],
)
def test_status_reads_the_real_launch_tail(tmp_path, monkeypatch, wrapped, before, after, reported):
    import dataclasses

    from test_acp_launch_goldens import (
        _FakeHost,
        _launch_env,
        _launch_tools,
        _Recording,
        _request,
        _run_launch,
        _Scratch,
    )

    from kiro_crew.acp.client_class import AcpClient

    class Host(_FakeHost):
        sandbox_level = AcpClient.sandbox_level

    state = _state(tmp_path, monkeypatch)
    state.get_or_create_slot(name=KEY, app=APP)
    _launch_env(monkeypatch)
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)
    host: Any = Host(tmp_path)
    state.sessions.get_provider.return_value = host
    tools = _launch_tools(
        _Recording(), scratch=_Scratch(tmp_path / "scratch"), delegate=not wrapped
    )

    async def wrap(argv, **kwargs):
        if reported is not None:
            kwargs["applied_tier_out"].append(reported)
        return (["sandbox", *argv] if wrapped else list(argv)), None

    expected = reported or ""
    tiers = iter((before, after))
    tools = dataclasses.replace(
        tools, wrap_argv_async=wrap, effective_sandbox_tier=lambda mode: next(tiers)
    )
    assert (ChatSlotSDK(APP).status(state, KEY) or {})["sandbox_level"] == ""
    launched = _run_launch(host, _request(sandbox_mode=before), tools)
    from kiro_crew.mcp_gateway.runtime_confinement import stricter_tier

    assert host._spawn_sandbox_tier == stricter_tier(before, after)
    host._process = launched.process
    host._process.returncode = None
    assert (ChatSlotSDK(APP).status(state, KEY) or {})["sandbox_level"] == expected
    host._sandbox_mode = "standard"
    assert (ChatSlotSDK(APP).status(state, KEY) or {})["sandbox_level"] == expected
    host._process.returncode = 0
    assert (ChatSlotSDK(APP).status(state, KEY) or {})["sandbox_level"] == ""


def test_an_off_wrap_reports_off(monkeypatch):
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "_warn_mode_off_unconfined", lambda *args: None)
    applied: list[str] = []
    assert sandbox.wrap_argv(["true"], mode="off", applied_tier_out=applied) == (["true"], None)
    assert applied == ["off"]


@pytest.mark.parametrize(
    "mode,expected", [("auto", "standard"), ("cc", "cc"), ("strict", "strict")]
)
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_namespace_wrap_reports_its_built_tier(
    tmp_path, monkeypatch, mode, expected, private, asynchronous
):
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: None)
    monkeypatch.setattr(sandbox, "_inside_kirocrew_sandbox", lambda: False)
    monkeypatch.setattr(sandbox, "_warn_aliased_strict_leaves", lambda: None)
    monkeypatch.setattr(sandbox, "enterprise_policy_cache_view", lambda *args: ())
    monkeypatch.setattr(sandbox, "detect_backend", lambda **kwargs: "namespace")
    monkeypatch.setattr(sandbox, "_launcher_script_of", lambda argv: "plan")
    built = []

    def namespace(argv, level, **kwargs):
        built.append(level)
        return ["launcher", *argv]

    monkeypatch.setattr(sandbox, "namespace_argv", namespace)
    applied: list[str] = []
    options: dict[str, Any] = dict(mode=mode, is_kiro_cli=False, applied_tier_out=applied)
    if private:
        options["extra_private_dirs"] = (str(tmp_path),)
    result = (
        asyncio.run(sandbox.wrap_argv_async(["true"], **options))
        if asynchronous
        else sandbox.wrap_argv(["true"], **options)
    )
    assert result == (["launcher", "true"], "plan")
    assert built == [expected]
    assert applied == [expected]


@pytest.mark.parametrize("host", ["no backend, exec allowed", "nested in standard"])
def test_a_host_that_cannot_apply_the_floor_reports_no_tier(monkeypatch, host):
    nested = host == "nested in standard"
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: "standard" if nested else None)
    monkeypatch.setattr(sandbox, "_inside_kirocrew_sandbox", lambda: False)
    monkeypatch.setattr(sandbox, "detect_backend", lambda **kwargs: "none")
    monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: True)
    applied: list[str] = []
    argv, plan = sandbox.wrap_argv(
        ["true"], mode="strict", is_kiro_cli=False, applied_tier_out=applied
    )
    assert argv[-1] == "true" and plan is None
    assert applied == []


@pytest.mark.asyncio
async def test_cancelled_retirement_finishes_every_alias(tmp_path, monkeypatch):
    from pathlib import Path

    state = _state(tmp_path, monkeypatch)
    keys = (SESSION, "cron:retired-alias")
    await asyncio.to_thread(chat_sandbox_floor.save_floor, SESSION, "strict", keys)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    unlink = Path.unlink
    removed = []

    def parked(path, *args, **kwargs):
        if path in {_path(key) for key in keys}:
            if not removed:
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(30), "alias retirement never released"
            removed.append(path)
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", parked)
    task = asyncio.create_task(chat_sandbox_floor.retire_floors(state, keys))
    try:
        await await_until(entered)
        task.cancel()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task)
    assert set(removed) == {_path(key) for key in keys}
    for key in keys:
        assert not _path(key).exists()
        assert chat_sandbox_floor.floor_for(key) == ""
        assert not state.conversation_log.delete_in_flight(key)
