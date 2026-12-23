"""A folder's Chat expiry time: its idle chats move to History whatever the open count.

``chat_expiry_hours`` on a folder (or its nearest ancestor) makes the hourly idle
sweep archive a chat filed there once it has been idle that long, through the same
``close_slot`` path and keep rules as the 450-open rule, which every other chat
still follows.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_folder_app, _make_state

from kiro_crew.dashboard import slot_retention
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.testing.wait import async_wait_until, default_timeout

_NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    nudge = MagicMock(list_all=MagicMock(return_value=[]), retire_slot=AsyncMock(return_value=[]))
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: nudge)
    st = _make_state(tmp_path)
    st._folders = [
        {"id": "cron", "name": "Cron runs", "order": 0, "parent_id": "", "chat_expiry_hours": 12},
        {"id": "nightly", "name": "Nightly", "order": 0, "parent_id": "cron"},
        {"id": "project", "name": "Project", "order": 1, "parent_id": ""},
    ]
    return st


def _tab(state, name: str, folder_id: str, idle_hours: float):
    slot = state.get_or_create_slot(name)
    slot.append("user", "msg", ts=(_NOW - timedelta(hours=idle_hours)).isoformat())
    slot.drain()
    slot.folder_id = folder_id
    return slot


def _history_notices(state) -> list[dict]:
    return [n for n in state._notification_log if n.get("url") == slot_retention.HISTORY_URL]


# ── The sweep ──


@pytest.mark.asyncio
async def test_a_folder_expiry_archives_its_idle_chats_below_the_high_water_mark(state):
    _tab(state, "cron-old", "cron", 13)
    _tab(state, "nightly-old", "nightly", 13)  # no value of its own: the parent's 12 h
    _tab(state, "cron-fresh", "cron", 11)
    _tab(state, "cron-pinned", "cron", 13).pinned = True
    _tab(state, "project-old", "project", 13)  # nothing set on its chain
    _tab(state, "unfiled-old", "", 13)
    assert state.live_slot_count() < slot_retention.SWEEP_HIGH_WATER

    # 0 turns off only the 450-open rule; the folder's own expiry still applies.
    archived = await slot_retention.sweep_idle_slots(state, 0, now=_NOW.timestamp())

    assert sorted(archived) == ["cron-old", "nightly-old"]
    assert set(state._slots) == {"cron-fresh", "cron-pinned", "project-old", "unfiled-old"}
    for name in archived:
        assert state.conversation_log.get_metadata(_history_key_for(name)).get("closed") is True
    # The person set that expiry, so the move posts no History notice.
    assert _history_notices(state) == []


@pytest.mark.asyncio
async def test_a_longer_folder_expiry_holds_its_chats_past_the_global_days(state):
    state._folders.append(
        {"id": "long", "name": "Long", "order": 2, "parent_id": "", "chat_expiry_hours": 30 * 24}
    )
    _tab(state, "long-10d", "long", 10 * 24)
    _tab(state, "unfiled-10d", "", 10 * 24)
    for i in range(slot_retention.SWEEP_HIGH_WATER - len(state._slots)):
        _tab(state, f"filler-{i}", "", 1)

    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())

    assert archived == ["unfiled-10d"]
    assert "long-10d" in state._slots


@pytest.mark.asyncio
async def test_the_sweep_keeps_a_chat_moved_to_another_folder_mid_pass(state, monkeypatch):
    _tab(state, "cron-old", "cron", 13)

    def _moved_then_unbound(name: str) -> bool:
        # The crew-binding probe runs between the selection and the close.
        state._slots[name].folder_id = "project"
        return False

    monkeypatch.setattr(slot_retention, "crew_bound_on_disk", _moved_then_unbound)

    archived = await slot_retention.sweep_idle_slots(state, 0, now=_NOW.timestamp())

    assert archived == []
    assert "cron-old" in state._slots


@pytest.mark.asyncio
async def test_the_sweep_holds_a_chat_to_an_expiry_raised_mid_pass(state, monkeypatch):
    _tab(state, "cron-old", "cron", 13)

    def _raised_then_unbound(name: str) -> bool:
        # Saved between the selection and the close: 13 h idle is inside 24 h.
        next(f for f in state._folders if f["id"] == "cron")["chat_expiry_hours"] = 24
        return False

    monkeypatch.setattr(slot_retention, "crew_bound_on_disk", _raised_then_unbound)

    archived = await slot_retention.sweep_idle_slots(state, 0, now=_NOW.timestamp())

    assert archived == []
    assert "cron-old" in state._slots


@pytest.mark.asyncio
async def test_the_sweep_keeps_a_chat_while_a_lowered_expiry_is_still_being_saved(
    state, monkeypatch
):
    _tab(state, "cron-old", "cron", 13)
    started, release = threading.Event(), threading.Event()
    saves: list[asyncio.Future] = []

    def _write_then_fail(path, snapshot) -> None:
        started.set()
        if not release.wait(default_timeout()):
            raise AssertionError("the test never released the folder write")
        raise OSError("disk full")

    def _lower(folders):
        next(f for f in folders if f["id"] == "cron")["chat_expiry_hours"] = 12
        return True, None

    async def _raised_then_lowering(_state, _slot) -> bool:
        # Saved between the selection and the close: 13 h idle is inside 24 h. A save
        # lowering it back to 12 h is then still being written at both close checks.
        next(f for f in state._folders if f["id"] == "cron")["chat_expiry_hours"] = 24
        saves.append(asyncio.ensure_future(state.mutate_folders(_lower)))
        await async_wait_until(started.is_set)
        return False

    monkeypatch.setattr(state, "_write_folders_confirmed", _write_then_fail)
    monkeypatch.setattr(slot_retention, "_queued_or_attached", _raised_then_lowering)
    try:
        archived = await asyncio.wait_for(
            slot_retention.sweep_idle_slots(state, 0, now=_NOW.timestamp()), default_timeout()
        )
    finally:
        release.set()
    assert len(saves) == 1, "the sweep never reached the close checks"
    with pytest.raises(OSError):
        await asyncio.wait_for(saves[0], default_timeout())

    assert archived == []
    assert "cron-old" in state._slots
    # The failed save rolled back to the 24 h the chat was kept under.
    assert next(f for f in state._folders if f["id"] == "cron")["chat_expiry_hours"] == 24


@pytest.mark.asyncio
async def test_the_sweep_loop_starts_with_the_global_days_off(tmp_path, monkeypatch):
    from kiro_crew.dashboard import server as srv

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(srv.cautious_boot, "pause_before", AsyncMock(return_value=None))
    monkeypatch.setattr(srv.chat, "restore_open_slots_async", AsyncMock(return_value=0))
    monkeypatch.setattr(srv.chat, "restore_recent_sessions_async", AsyncMock(return_value=0))
    loop = AsyncMock(return_value=None)
    monkeypatch.setattr(srv.slot_retention, "idle_slot_sweep_loop", loop)
    st = _make_state(tmp_path)
    cfg = SimpleNamespace(
        dashboard=SimpleNamespace(
            restore_window_minutes=30,
            restore_sessions=True,
            idle_slot_sweep_days=0,
            surface_channel_sessions=False,
        )
    )

    await srv._restore_dashboard_sessions(st, cfg)

    loop.assert_called_once_with(st, 0)


# ── The folder record ──


@pytest.mark.asyncio
async def test_create_and_update_store_keep_and_clear_it(state):
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        resp = await client.post(
            "/api/chat/folders", json={"name": "Triage", "chat_expiry_hours": 24}
        )
        assert resp.status == 201, await resp.text()
        fid = (await resp.json())["id"]
        row = next(f for f in state._folders if f["id"] == fid)
        assert row["chat_expiry_hours"] == 24
        resp = await client.patch(f"/api/chat/folders/{fid}", json={"name": "Renamed"})
        assert resp.status == 200, await resp.text()
        assert row["chat_expiry_hours"] == 24
        resp = await client.patch(f"/api/chat/folders/{fid}", json={"chat_expiry_hours": 12})
        assert resp.status == 200, await resp.text()
        row = next(f for f in state._folders if f["id"] == fid)
        assert row["chat_expiry_hours"] == 12
        resp = await client.patch(f"/api/chat/folders/{fid}", json={"chat_expiry_hours": None})
        assert resp.status == 200, await resp.text()
    assert "chat_expiry_hours" not in next(f for f in state._folders if f["id"] == fid)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [0, -1, 1.5, "12", True, 3650 * 24 + 1],
    ids=["zero", "negative", "fraction", "text", "bool", "too-long"],
)
async def test_an_unusable_expiry_is_refused_on_create_and_update(state, bad):
    before = json.loads(json.dumps(state._folders))
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        resp = await client.post(
            "/api/chat/folders", json={"name": "New", "chat_expiry_hours": bad}
        )
        assert resp.status == 400
        assert (await resp.json())["code"] == "chat_expiry_hours_invalid"
        resp = await client.patch("/api/chat/folders/project", json={"chat_expiry_hours": bad})
        assert resp.status == 400
        assert (await resp.json())["code"] == "chat_expiry_hours_invalid"
    assert state._folders == before


def test_a_folder_carrying_it_is_kept_by_cleanup():
    from kiro_crew.dashboard.chat_folder_cleanup import removable_folder_ids

    folders = [
        {"id": "top", "name": "top", "order": 0, "parent_id": ""},
        {"id": "leaf", "name": "leaf", "order": 0, "parent_id": "top", "chat_expiry_hours": 24},
    ]
    assert removable_folder_ids(folders, set(), include_top_level=True) == []


def test_an_archive_import_carries_a_usable_expiry_only(tmp_path):
    from kiro_crew.dashboard.folder_portability import read_archive_folders

    rows = [
        {"id": "a", "name": "A", "chat_expiry_hours": 24},
        {"id": "b", "name": "B", "chat_expiry_hours": 0},
        {"id": "c", "name": "C", "chat_expiry_hours": "24"},
    ]
    (tmp_path / "folders.json").write_text(json.dumps(rows))
    read = read_archive_folders(tmp_path)
    assert read is not None
    assert {row["id"]: row.get("chat_expiry_hours") for row in read[0]} == {
        "a": 24,
        "b": None,
        "c": None,
    }
