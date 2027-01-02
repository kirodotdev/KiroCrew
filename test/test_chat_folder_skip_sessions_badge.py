from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_folder_app, _make_state

from kiro_crew.dashboard.chat_folders import api_chat_folder_update
from kiro_crew.dashboard.chat_folders_records import CREATED_BY_SESSION
from kiro_crew.dashboard.chat_folders_routes import MEMBER_CHAT_PRINCIPAL_KEY
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers_instances_peer import _clean_peer_slot
from kiro_crew.dashboard.sessions_badge_skip import (
    OwedFolder,
    badge_skip_stamper,
    pending_moves,
    skip_folder_ids,
)
from kiro_crew.dashboard.state import DashboardState, SlotOrigin
from kiro_crew.dashboard.token_auth_callers import KNOWN_INTERNAL_CALLERS
from kiro_crew.testing.wait import async_wait_until, finished


@pytest.fixture
def state(tmp_path, monkeypatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


async def _create(client: TestClient, name: str) -> dict[str, Any]:
    resp = await client.post("/api/chat/folders", json={"name": name})
    assert resp.status == 201, await resp.text()
    return await resp.json()


def _stored(state, fid: str) -> dict[str, Any]:
    return next(f for f in state._folders if f["id"] == fid)


@pytest.mark.asyncio
async def test_the_person_sets_and_clears_the_flag(state) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        folder = await _create(client, "cron")
        state.get_or_create_slot("chat-a", origin=SlotOrigin.USER).folder_id = folder["id"]

        def row() -> dict[str, Any]:
            return next(r for r in state.serialize_slots() if r["key"] == "chat-a")

        assert "sessions_badge_skipped" not in row()
        assert "skip_sessions_badge" not in folder
        resp = await client.patch(
            f"/api/chat/folders/{folder['id']}", json={"skip_sessions_badge": True}
        )
        assert resp.status == 200, await resp.text()
        assert (await resp.json())["skip_sessions_badge"] is True
        assert _stored(state, folder["id"])["skip_sessions_badge"] is True
        assert row()["sessions_badge_skipped"] is True
        resp = await client.patch(
            f"/api/chat/folders/{folder['id']}", json={"skip_sessions_badge": False}
        )
        assert resp.status == 200, await resp.text()
        assert "skip_sessions_badge" not in _stored(state, folder["id"])
        assert "sessions_badge_skipped" not in row()


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["false", "true", 1, 0, None, [True]])
async def test_a_non_boolean_is_a_400(state, raw) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        folder = await _create(client, "cron")
        resp = await client.patch(
            f"/api/chat/folders/{folder['id']}", json={"skip_sessions_badge": raw}
        )
        assert resp.status == 400, await resp.text()
        assert (await resp.json())["code"] == "skip_sessions_badge_invalid"
        assert "skip_sessions_badge" not in _stored(state, folder["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("principal", ["acme", "member:someone"])
async def test_an_app_or_crew_member_is_refused_and_audited(monkeypatch, principal) -> None:
    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.dashboard.sessions_badge_skip.sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: True)
    st = DashboardState.__new__(DashboardState)
    st._folders = [
        {"id": "f1", "name": "Radar", "parent_id": None, "order": 0, "owner_app": principal}
    ]
    st._tags = []
    st._slots = {}
    st.conversation_log = None
    st.push_slots_update = MagicMock()

    async def _mutate(fn, on_committed=None):
        changed, value = fn(st._folders)
        if changed and on_committed is not None:
            on_committed()
        return value

    st.mutate_folders = _mutate

    @web.middleware
    async def _publish_app(request, handler):
        if principal.startswith("member:"):
            request[MEMBER_CHAT_PRINCIPAL_KEY] = principal
        else:
            request["app"] = principal
        return await handler(request)

    app = web.Application(middlewares=[_publish_app])
    app["state"] = st
    app.router.add_patch("/api/chat/folders/{id}", api_chat_folder_update)
    async with TestClient(TestServer(app)) as client:
        resp = await client.patch("/api/chat/folders/f1", json={"skip_sessions_badge": True})
        assert resp.status == 403, await resp.text()
        assert (await resp.json())["code"] == "skip_sessions_badge_forbidden"
    assert "skip_sessions_badge" not in st._folders[0]
    kwargs = audit.log_api_access.call_args.kwargs
    assert kwargs["operation"] == "chat.folder_skip_sessions_badge"
    assert kwargs["outcome"] == "denied"
    assert kwargs["caller"] == principal
    assert kwargs["resources"] == "folder=f1"


@pytest.mark.asyncio
async def test_an_internal_caller_is_refused_and_audited(state, monkeypatch) -> None:
    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.dashboard.sessions_badge_skip.sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: True)
    internal = {"on": False}

    @web.middleware
    async def _internal(request, handler):
        if internal["on"]:
            request["internal_auth"] = True
        return await handler(request)

    app = _make_folder_app(state)
    app.middlewares.append(_internal)
    caller = sorted(KNOWN_INTERNAL_CALLERS)[0]
    async with TestClient(TestServer(app)) as client:
        folder = await _create(client, "cron")
        internal["on"] = True
        resp = await client.patch(
            f"/api/chat/folders/{folder['id']}",
            json={"skip_sessions_badge": True},
            headers={"X-Internal-Caller": caller},
        )
        assert resp.status == 403, await resp.text()
        assert (await resp.json())["code"] == "skip_sessions_badge_forbidden"
    assert "skip_sessions_badge" not in _stored(state, folder["id"])
    kwargs = audit.log_api_access.call_args.kwargs
    assert kwargs["operation"] == "chat.folder_skip_sessions_badge"
    assert kwargs["outcome"] == "denied"
    assert kwargs["caller"] == caller
    assert kwargs["source"] == "mcp"


@pytest.mark.asyncio
async def test_a_refusal_audits_off_the_loop_while_the_log_is_cold(state, monkeypatch) -> None:
    threads: list[int] = []
    audit = MagicMock()
    audit.log_api_access.side_effect = lambda **_row: threads.append(threading.get_ident())

    def _cold_sel() -> Any:
        threads.append(threading.get_ident())
        return audit

    monkeypatch.setattr("kiro_crew.dashboard.sessions_badge_skip.sel", _cold_sel)
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: False)
    loop_thread = threading.get_ident()

    @web.middleware
    async def _as_app(request, handler):
        request["app"] = "acme" if request.method == "PATCH" else ""
        return await handler(request)

    app = _make_folder_app(state)
    app.middlewares.append(_as_app)
    async with TestClient(TestServer(app)) as client:
        folder = await _create(client, "cron")
        resp = await client.patch(
            f"/api/chat/folders/{folder['id']}", json={"skip_sessions_badge": True}
        )
        assert resp.status == 403, await resp.text()
        await async_wait_until(lambda: len(threads) == 2, describe=lambda: threads)
    assert loop_thread not in threads
    assert audit.log_api_access.call_args.kwargs["caller"] == "acme"


@pytest.mark.asyncio
async def test_a_refusal_is_still_a_403_when_the_audit_write_fails(state, monkeypatch) -> None:
    audit = MagicMock()
    audit.log_api_access.side_effect = OSError("disk full")
    monkeypatch.setattr("kiro_crew.dashboard.sessions_badge_skip.sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: True)

    @web.middleware
    async def _as_app(request, handler):
        request["app"] = "acme" if request.method == "PATCH" else ""
        return await handler(request)

    app = _make_folder_app(state)
    app.middlewares.append(_as_app)
    async with TestClient(TestServer(app)) as client:
        folder = await _create(client, "cron")
        resp = await client.patch(
            f"/api/chat/folders/{folder['id']}", json={"skip_sessions_badge": True}
        )
        assert resp.status == 403, await resp.text()
    audit.log_api_access.assert_called_once()


@pytest.mark.asyncio
async def test_the_folder_list_never_shows_a_flag_whose_write_fails(state, monkeypatch) -> None:
    writing = threading.Event()
    release = threading.Event()

    async with TestClient(TestServer(_make_folder_app(state))) as client:
        folder = await _create(client, "cron")

        def _held_write(path, snapshot) -> None:
            writing.set()
            release.wait(10)
            raise OSError("disk full")

        monkeypatch.setattr(state, "_write_folders_confirmed", _held_write)
        entered = asyncio.Event()
        read_folders = state.read_folders

        async def _read(*args, **kwargs):
            entered.set()
            return await read_folders(*args, **kwargs)

        monkeypatch.setattr(state, "read_folders", _read)
        update = asyncio.ensure_future(
            client.patch(f"/api/chat/folders/{folder['id']}", json={"skip_sessions_badge": True})
        )
        listing = None
        try:
            await async_wait_until(writing.is_set, describe=lambda: "write started")
            listing = asyncio.ensure_future(client.get("/api/chat/folders"))
            await async_wait_until(
                lambda: listing.done() or entered.is_set(),
                describe=lambda: "the list answered or reached the folder lock",
            )
        finally:
            release.set()
        resp = await update
        assert resp.status == 500, await resp.text()
        assert listing is not None
        rows = await (await listing).json()
    assert "skip_sessions_badge" not in next(f for f in rows if f["id"] == folder["id"])


@pytest.mark.asyncio
async def test_a_mate_home_folder_refuses_the_flag(state) -> None:
    from kiro_crew.dashboard.mate_folders import MATE_HOME_KEY

    async with TestClient(TestServer(_make_folder_app(state))) as client:
        folder = await _create(client, "home")
        _stored(state, folder["id"])[MATE_HOME_KEY] = "bot"
        resp = await client.patch(
            f"/api/chat/folders/{folder['id']}", json={"skip_sessions_badge": True}
        )
        assert resp.status == 403, await resp.text()
        assert "skip_sessions_badge" not in _stored(state, folder["id"])


def test_a_subfolder_follows_its_flagged_ancestor() -> None:
    folders = [
        {"id": "a", "parent_id": "", "skip_sessions_badge": True},
        {"id": "b", "parent_id": "a"},
        {"id": "c", "parent_id": "b", "skip_sessions_badge": False},
        {"id": "d", "parent_id": ""},
        {"id": "e", "parent_id": "d", "skip_sessions_badge": "yes"},
    ]
    assert skip_folder_ids(SimpleNamespace(_folders=folders)) == {"a", "b", "c"}
    folders[0]["skip_sessions_badge"] = False
    folders[1]["skip_sessions_badge"] = True
    assert skip_folder_ids(SimpleNamespace(_folders=folders)) == {"b", "c"}


def test_a_parent_cycle_ends() -> None:
    folders = [
        {"id": "x", "parent_id": "y", "skip_sessions_badge": True},
        {"id": "y", "parent_id": "x"},
        {"id": "z", "parent_id": ""},
    ]
    assert skip_folder_ids(SimpleNamespace(_folders=folders)) == {"x", "y"}


def test_a_folder_with_an_empty_id_does_not_reach_the_top_level() -> None:
    folders = [
        {"id": "r", "parent_id": "", "skip_sessions_badge": True},
        {"id": "", "parent_id": "r"},
        {"id": "x", "parent_id": ""},
    ]
    assert skip_folder_ids(SimpleNamespace(_folders=folders)) == {"r"}


def test_the_skipped_set_comes_from_one_call_to_the_folder_subtree_helper(monkeypatch) -> None:
    calls: list[list[str]] = []

    def _subtrees(_state, folder_ids) -> frozenset[str]:
        calls.append(list(folder_ids))
        return frozenset({"a", "a-child", "c", "c-child"})

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_folders_records.chat_folder_subtrees_ids", _subtrees
    )
    folders = [
        {"id": "a", "parent_id": "", "skip_sessions_badge": True},
        {"id": "b", "parent_id": ""},
        {"id": "c", "parent_id": "", "skip_sessions_badge": True},
    ]
    assert skip_folder_ids(SimpleNamespace(_folders=folders)) == {"a", "a-child", "c", "c-child"}
    assert calls == [["a", "c"]]


class _CountingFolder(dict):
    reads = 0

    def __getitem__(self, key):
        _CountingFolder.reads += 1
        return super().__getitem__(key)

    def get(self, key, default=None):
        _CountingFolder.reads += 1
        return super().get(key, default)


def _folder_reads_for_a_chain(depth: int) -> int:
    folders = [
        _CountingFolder(
            id=f"f{i}", parent_id=f"f{i - 1}" if i else "", skip_sessions_badge=i % 2 == 0
        )
        for i in range(depth)
    ]
    _CountingFolder.reads = 0
    assert skip_folder_ids(SimpleNamespace(_folders=folders)) == {f"f{i}" for i in range(depth)}
    return _CountingFolder.reads


def test_the_skipped_set_reads_each_folder_a_bounded_number_of_times() -> None:
    small = _folder_reads_for_a_chain(40)
    large = _folder_reads_for_a_chain(80)
    assert large <= 2 * small + 8


def test_rows_are_stamped_only_in_a_flagged_subtree(state) -> None:
    state._folders = [
        {"id": "quiet", "name": "Quiet", "parent_id": "", "order": 0, "skip_sessions_badge": True},
        {"id": "sub", "name": "Sub", "parent_id": "quiet", "order": 1},
        {"id": "loud", "name": "Loud", "parent_id": "", "order": 2},
    ]
    for key, fid in (("chat-a", "quiet"), ("chat-b", "sub"), ("chat-c", "loud"), ("chat-d", "")):
        state.get_or_create_slot(key, origin=SlotOrigin.USER).folder_id = fid
    rows = {r["key"]: r for r in state.serialize_slots()}
    assert rows["chat-a"]["sessions_badge_skipped"] is True
    assert rows["chat-b"]["sessions_badge_skipped"] is True
    assert "sessions_badge_skipped" not in rows["chat-c"]
    assert "sessions_badge_skipped" not in rows["chat-d"]


def test_no_flagged_folder_means_no_stamper(state) -> None:
    state._folders = [{"id": "loud", "name": "Loud", "parent_id": "", "order": 0}]
    assert badge_skip_stamper(state) is None


def test_the_peer_mapper_forwards_only_a_real_true() -> None:
    kept = _clean_peer_slot({"key": "chat-1", "sessions_badge_skipped": True})
    forged = _clean_peer_slot({"key": "chat-2", "sessions_badge_skipped": "yes"})
    absent = _clean_peer_slot({"key": "chat-3"})
    assert kept is not None and kept["sessions_badge_skipped"] is True
    assert forged is not None and "sessions_badge_skipped" not in forged
    assert absent is not None and "sessions_badge_skipped" not in absent


@pytest.mark.asyncio
@pytest.mark.parametrize("user,status", [("U0NONOWNER", 403), ("U0OWNER", 200)])
async def test_only_the_owner_dashboard_session_sets_the_flag(state, user, status) -> None:
    state.owner_id = "U0OWNER"
    caller = {"user": "U0OWNER"}

    @web.middleware
    async def _dashboard_caller(request, handler):
        request["app"] = ""
        request["user"] = caller["user"]
        return await handler(request)

    app = _make_folder_app(state)
    app.middlewares.append(_dashboard_caller)
    async with TestClient(TestServer(app)) as client:
        folder = await _create(client, "cron")
        caller["user"] = user
        resp = await client.patch(
            f"/api/chat/folders/{folder['id']}", json={"skip_sessions_badge": True}
        )
        assert resp.status == status, await resp.text()
        if status == 403:
            assert (await resp.json())["code"] == "owner_only"
    stored = _stored(state, folder["id"]).get("skip_sessions_badge")
    assert stored is (True if status == 200 else None)


@pytest.mark.asyncio
async def test_rows_are_stamped_only_from_committed_folder_state(state) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        folder = await _create(client, "cron")
        state.get_or_create_slot("chat-a", origin=SlotOrigin.USER).folder_id = folder["id"]
        writing = threading.Event()
        release = threading.Event()

        def _failing_write(path, snapshot) -> None:
            writing.set()
            assert release.wait(10)
            raise OSError("disk full")

        state._write_folders_confirmed = _failing_write

        def row() -> dict[str, Any]:
            return next(r for r in state.serialize_slots() if r["key"] == "chat-a")

        patch = asyncio.ensure_future(
            client.patch(f"/api/chat/folders/{folder['id']}", json={"skip_sessions_badge": True})
        )
        try:
            await async_wait_until(writing.is_set, describe=lambda: "write started")
            assert _stored(state, folder["id"])["skip_sessions_badge"] is True
            assert "sessions_badge_skipped" not in row()
        finally:
            release.set()
            resp = await finished(patch, "flag PATCH")
        assert resp.status == 500, await resp.text()
    assert "skip_sessions_badge" not in _stored(state, folder["id"])
    assert "sessions_badge_skipped" not in row()


def _record_patches(state, monkeypatch) -> list[tuple[str, ...]]:
    pushes: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        state, "push_slot_patch", lambda key, fields: pushes.append(("patch", key, *fields))
    )
    monkeypatch.setattr(state, "push_slots_update", lambda: pushes.append(("full",)))
    return pushes


async def _flagged_and_plain(client: TestClient) -> tuple[str, str]:
    quiet = await _create(client, "quiet")
    loud = await _create(client, "loud")
    resp = await client.patch(
        f"/api/chat/folders/{quiet['id']}", json={"skip_sessions_badge": True}
    )
    assert resp.status == 200, await resp.text()
    return quiet["id"], loud["id"]


@pytest.mark.asyncio
async def test_a_move_stamps_the_row_only_after_its_save_commits(state, monkeypatch) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        quiet, loud = await _flagged_and_plain(client)
        state.get_or_create_slot("chat-a", origin=SlotOrigin.USER).folder_id = loud
        saving = asyncio.Event()
        release = asyncio.Event()

        async def _slow_save(_state, _slot, **kwargs) -> bool:
            saving.set()
            await finished(release.wait(), "release")
            if (committed := kwargs.get("after_commit_under_lock")) is not None:
                committed()
            return True

        monkeypatch.setattr("kiro_crew.dashboard.chat_folders.save_slot_off_loop", _slow_save)

        def row() -> dict[str, Any]:
            return next(r for r in state.serialize_slots() if r["key"] == "chat-a")

        move = asyncio.ensure_future(
            client.patch("/api/chat/slots/chat-a/folder", json={"folder_id": quiet})
        )
        try:
            await finished(saving.wait(), "save started")
            assert row()["folder_id"] == quiet
            assert "sessions_badge_skipped" not in row()
        finally:
            release.set()
            resp = await finished(move, "folder move")
        assert resp.status == 200, await resp.text()
        assert row()["sessions_badge_skipped"] is True
        assert pending_moves(state) == {}


@pytest.mark.asyncio
async def test_a_failed_move_save_keeps_the_move_and_the_folder_it_unhid(
    state, monkeypatch
) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        quiet, loud = await _flagged_and_plain(client)
        _stored(state, quiet)["hidden"] = True
        _stored(state, quiet)[CREATED_BY_SESSION] = "agent-session"
        slot = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
        slot.folder_id = loud

        async def _failing_save(_state, _slot, **kwargs) -> bool:
            if kwargs.get("best_effort", True):
                _slot._dirty = True
                return True
            raise OSError("disk full")

        monkeypatch.setattr("kiro_crew.dashboard.chat_folders.save_slot_off_loop", _failing_save)
        slot._dirty = False
        resp = await client.patch("/api/chat/slots/chat-a/folder", json={"folder_id": quiet})
        assert resp.status == 200, await resp.text()
        assert slot.folder_id == quiet
        assert slot._dirty is True
        assert _stored(state, quiet)["hidden"] is False
        assert CREATED_BY_SESSION not in _stored(state, quiet)

        def row() -> dict[str, Any]:
            return next(r for r in state.serialize_slots() if r["key"] == "chat-a")

        assert "sessions_badge_skipped" not in row()
        assert isinstance(pending_moves(state)["chat-a"], OwedFolder)
        assert state.flush_slot_now(slot) is True
        assert slot._dirty is False
        assert row()["sessions_badge_skipped"] is True
        assert pending_moves(state) == {}


@pytest.mark.asyncio
async def test_the_stamp_follows_the_folder_on_disk_through_a_failed_save(
    state, monkeypatch
) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        quiet, loud = await _flagged_and_plain(client)
        slot = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
        slot.folder_id = loud
        slot.append("user", "hello")
        slot.drain()
        assert state.flush_slot_now(slot) is True
        key = slot_history_key(slot)

        def on_disk() -> str:
            return str((state.conversation_log._read_metadata(key) or {}).get("folder_id") or "")

        def stamped() -> bool:
            row = next(r for r in state.serialize_slots() if r["key"] == "chat-a")
            return row.get("sessions_badge_skipped") is True

        assert on_disk() == loud
        assert stamped() is False

        async def _failing_save(_state, _slot, **_kwargs) -> bool:
            _slot._dirty = True
            return True

        monkeypatch.setattr("kiro_crew.dashboard.chat_folders.save_slot_off_loop", _failing_save)
        resp = await client.patch("/api/chat/slots/chat-a/folder", json={"folder_id": quiet})
        assert resp.status == 200, await resp.text()
        assert slot.folder_id == quiet
        assert on_disk() == loud
        assert stamped() is False
        assert state.flush_slot_now(slot) is True
        assert on_disk() == quiet
        assert stamped() is True


@pytest.mark.asyncio
async def test_a_second_move_while_owed_keeps_the_folder_on_disk(state, monkeypatch) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        quiet, loud = await _flagged_and_plain(client)
        slot = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
        slot.folder_id = loud

        async def _failing_save(_state, _slot, **_kwargs) -> bool:
            _slot._dirty = True
            return True

        monkeypatch.setattr("kiro_crew.dashboard.chat_folders.save_slot_off_loop", _failing_save)

        def row() -> dict[str, Any]:
            return next(r for r in state.serialize_slots() if r["key"] == "chat-a")

        for _ in range(2):
            resp = await client.patch("/api/chat/slots/chat-a/folder", json={"folder_id": quiet})
            assert resp.status == 200, await resp.text()
            assert slot.folder_id == quiet
            assert pending_moves(state)["chat-a"] == loud
            assert "sessions_badge_skipped" not in row()
        assert state.flush_slot_now(slot) is True
        assert row()["sessions_badge_skipped"] is True


@pytest.mark.asyncio
async def test_a_move_whose_unhide_raises_puts_the_session_back(state, monkeypatch) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        quiet, loud = await _flagged_and_plain(client)
        slot = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
        slot.folder_id = loud

        async def _raising_unhide(*_args, **_kwargs) -> bool:
            raise OSError("folder store unreadable")

        monkeypatch.setattr("kiro_crew.dashboard.chat_folders._unhide_folder", _raising_unhide)
        patches = _record_patches(state, monkeypatch)
        slot._dirty = False
        resp = await client.patch("/api/chat/slots/chat-a/folder", json={"folder_id": quiet})
        assert resp.status == 500
        assert slot.folder_id == loud
        assert slot._dirty is True
        assert patches == [("patch", "chat-a", "folder_id")]
        assert "chat-a" not in pending_moves(state)
        row = next(r for r in state.serialize_slots() if r["key"] == "chat-a")
        assert "sessions_badge_skipped" not in row


@pytest.mark.asyncio
async def test_a_move_cancelled_during_its_save_keeps_the_move(state, monkeypatch) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        quiet, loud = await _flagged_and_plain(client)
        slot = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
        slot.folder_id = loud

        async def _cancelled_save(_state, _slot, **_kwargs) -> bool:
            raise asyncio.CancelledError

        monkeypatch.setattr("kiro_crew.dashboard.chat_folders.save_slot_off_loop", _cancelled_save)
        patches = _record_patches(state, monkeypatch)
        slot._dirty = False
        try:
            resp = await finished(
                client.patch("/api/chat/slots/chat-a/folder", json={"folder_id": quiet}),
                "folder move",
            )
        except aiohttp.ClientError:
            pass
        else:
            assert resp.status >= 500
        assert slot.folder_id == quiet
        assert patches == []

        def row() -> dict[str, Any]:
            return next(r for r in state.serialize_slots() if r["key"] == "chat-a")

        assert slot._dirty is True
        assert "sessions_badge_skipped" not in row()
        assert state.flush_slot_now(slot) is True
        assert row()["sessions_badge_skipped"] is True
        assert "chat-a" not in pending_moves(state)


@pytest.mark.asyncio
async def test_a_move_of_a_session_with_no_record_yet_applies_at_once(state, monkeypatch) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        quiet, loud = await _flagged_and_plain(client)
        slot = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
        slot.folder_id = loud

        async def _skipped_save(_state, _slot, **_kwargs) -> bool:
            return True

        monkeypatch.setattr("kiro_crew.dashboard.chat_folders.save_slot_off_loop", _skipped_save)
        resp = await client.patch("/api/chat/slots/chat-a/folder", json={"folder_id": quiet})
        assert resp.status == 200, await resp.text()
        assert slot.folder_id == quiet
        assert pending_moves(state) == {}
        row = next(r for r in state.serialize_slots() if r["key"] == "chat-a")
        assert row["sessions_badge_skipped"] is True


@pytest.mark.asyncio
async def test_a_late_commit_of_a_cancelled_move_leaves_a_newer_move_pending(
    state, monkeypatch
) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        quiet, loud = await _flagged_and_plain(client)
        slot = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
        slot.folder_id = loud
        hooks: list[Any] = []
        pop_threads: list[int] = []

        class _Moves(dict):
            def pop(self, *args):
                pop_threads.append(threading.get_ident())
                return super().pop(*args)

        state._badge_pending_moves = _Moves()

        async def _cancelled_save(_state, _slot, **kwargs) -> bool:
            hooks.append(kwargs["after_commit_under_lock"])
            raise asyncio.CancelledError

        monkeypatch.setattr("kiro_crew.dashboard.chat_folders.save_slot_off_loop", _cancelled_save)
        try:
            await finished(
                client.patch("/api/chat/slots/chat-a/folder", json={"folder_id": quiet}),
                "folder move",
            )
        except aiohttp.ClientError:
            pass
        assert len(hooks) == 1
        assert isinstance(pending_moves(state)["chat-a"], OwedFolder)
        pop_threads.clear()
        await asyncio.to_thread(hooks[0])
        assert "chat-a" not in pending_moves(state)
        newer = "newer-move"
        pending_moves(state)["chat-a"] = newer
        await asyncio.to_thread(hooks[0])
        assert pending_moves(state)["chat-a"] is newer
        assert pop_threads == [threading.get_ident()]


def test_an_owed_hold_left_by_a_closed_session_does_not_hold_its_successor(state) -> None:
    state._folders = [
        {"id": "quiet", "name": "Quiet", "parent_id": "", "order": 0, "skip_sessions_badge": True},
        {"id": "loud", "name": "Loud", "parent_id": "", "order": 1},
    ]
    closed = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
    state._slots.pop("chat-a")
    successor = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
    assert successor is not closed
    successor.folder_id = "quiet"
    successor._dirty = True
    pending_moves(state)["chat-a"] = OwedFolder("loud", closed)
    row = next(r for r in state.serialize_slots() if r["key"] == "chat-a")
    assert row["sessions_badge_skipped"] is True
    assert pending_moves(state) == {}


@pytest.mark.asyncio
async def test_a_move_into_a_folder_deleted_mid_move_puts_the_session_back(
    state, monkeypatch
) -> None:
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        quiet, loud = await _flagged_and_plain(client)
        slot = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
        slot.folder_id = loud
        slot._folder_changed = False

        async def _gone(*_args, **_kwargs) -> bool:
            return False

        monkeypatch.setattr("kiro_crew.dashboard.chat_folders._unhide_folder", _gone)
        pushes = _record_patches(state, monkeypatch)
        slot._dirty = False
        resp = await client.patch("/api/chat/slots/chat-a/folder", json={"folder_id": quiet})
        assert resp.status == 400, await resp.text()
        assert (await resp.json())["code"] == "folder_not_found"
        assert slot.folder_id == loud
        assert slot._folder_changed is False
        assert slot._dirty is True
        assert pending_moves(state) == {}
        assert pushes == [("patch", "chat-a", "folder_id")]
