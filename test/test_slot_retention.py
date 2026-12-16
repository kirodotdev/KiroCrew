"""The live-slot count stays under ``MAX_LIVE_SLOTS`` without a person's click.

Two halves: the open-tab restore stops building ordinary tabs at
``RESTORE_SLOT_BUDGET`` (newest first; pinned and loop-driven tabs always come
back), and the idle sweep archives idle tabs through ``close_slot`` once the
count reaches ``SWEEP_HIGH_WATER``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import slot_retention
from kiro_crew.dashboard.chat_persistence import (
    ENV_AUTHORITY_RESTORED,
    restore_open_slots,
    restore_open_slots_async,
)
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS
from kiro_crew.mcp_gateway.resource_subscription_store import (
    STORE_DIR_LEAF,
    STORE_LEAF,
    HolderRecord,
    ResourceSubscriptionStore,
)

_EN_CATALOG = Path(__file__).parent.parent / "website/src/i18n/locales/en.manual.json"

# ── Restore budget ──

_SEEDED = MAX_LIVE_SLOTS + 1
_PINNED = "chat-0-pinned"
_LOOPED = "chat-0-looped"


def _seed_open_tabs(tmp_path, monkeypatch):
    """Seed more open tabs than the cap; the pinned and looped ones are the OLDEST."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _make_state(tmp_path / "sessions")
    log = state.conversation_log
    keys = [f"chat-{i}-tab" for i in range(1, _SEEDED + 1)] + [_PINNED, _LOOPED]
    base = 1_700_000_000
    for i, key in enumerate(keys):
        history_key = _history_key_for(key)
        log.append(history_key, "user", "hello")
        # chat-1 is the newest; the two exempt tabs are older than every other one.
        mtime = base + (_SEEDED - i if key not in (_PINNED, _LOOPED) else -i)
        os.utime(log._path(history_key), (mtime, mtime))
    log.update_metadata(_history_key_for(_PINNED), {"pinned": True})
    os.utime(log._path(_history_key_for(_PINNED)), (base - 10, base - 10))
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": keys, "ts": 0.0}))
    (tmp_path / "autonudge.json").write_text(
        json.dumps({"version": 1, "loops": [{"slot_key": _LOOPED, "active": True}]})
    )
    return _make_state(tmp_path / "sessions"), log


def _assert_budget_kept(state, log, restored: int) -> None:
    budget = slot_retention.RESTORE_SLOT_BUDGET
    assert restored == budget + 2
    assert len(state._slots) == budget + 2 <= MAX_LIVE_SLOTS
    assert _PINNED in state._slots
    assert _LOOPED in state._slots
    # The newest ordinary tabs came back, the oldest did not.
    assert all(f"chat-{i}-tab" in state._slots for i in range(1, budget + 1))
    left = [f"chat-{i}-tab" for i in range(budget + 1, _SEEDED + 1)]
    assert left and not any(k in state._slots for k in left)
    # Left in history, not deleted and not carried as unreadable.
    assert all(log.has_log(_history_key_for(k)) for k in left)
    assert not set(left) & set(state.unrestored_slot_keys)
    _assert_one_history_notice(state, "moved_to_history_startup", count=len(left), limit=budget)


def _history_notices(state) -> list[dict]:
    return [n for n in state._notification_log if n.get("url") == slot_retention.HISTORY_URL]


def _assert_one_history_notice(state, copy_id: str, **params: int) -> None:
    """One notice, naming its dashboard copy, whose stored English is that copy's."""
    notes = _history_notices(state)
    assert len(notes) == 1
    note = notes[0]
    assert note["count"] == params["count"]
    assert note.get("i18n") == {"id": copy_id, "params": params}
    copy = json.loads(_EN_CATALOG.read_text(encoding="utf-8"))["components"]["notifications"]
    body = copy["systemNote"][f"{copy_id}_body_{'one' if params['count'] == 1 else 'other'}"]
    for name, value in params.items():
        body = body.replace("{{" + name + "}}", str(value))
    assert note["title"] == copy["systemNote"]["moved_to_history_title"]
    assert note["body"] == body


def test_every_history_note_english_is_its_catalog_copy():
    copy = json.loads(_EN_CATALOG.read_text(encoding="utf-8"))["components"]["notifications"]
    for copy_id, forms in slot_retention._HISTORY_NOTE_BODY.items():
        for form, english in zip(("one", "other"), forms):
            catalog = copy["systemNote"][f"{copy_id}_body_{form}"]
            assert english.replace("{", "{{").replace("}", "}}") == catalog


def test_sync_restore_stops_at_the_budget_and_keeps_pinned_and_looped(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    state, log = _seed_open_tabs(tmp_path, monkeypatch)
    # Suspended as at startup, so the 400 builds broadcast once rather than each.
    with state.suspend_slots_push():
        restored = restore_open_slots(state)
    _assert_budget_kept(state, log, restored)


def test_async_restore_stops_at_the_budget_and_keeps_pinned_and_looped(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    state, log = _seed_open_tabs(tmp_path, monkeypatch)
    with state.suspend_slots_push():
        restored = asyncio.run(restore_open_slots_async(state))
    _assert_budget_kept(state, log, restored)


def test_unreadable_loop_store_applies_no_budget(tmp_path, monkeypatch):
    """Which tabs a loop drives is unknown, so no tab is left unbuilt."""
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr(slot_retention, "RESTORE_SLOT_BUDGET", 2)
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 2)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    keys = [f"chat-{i}-tab" for i in range(1, 5)]
    for key in keys:
        seed.conversation_log.append(_history_key_for(key), "user", "hello")
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": keys, "ts": 0.0}))
    (tmp_path / "autonudge.json").write_text("{not json")
    state = _make_state(tmp_path / "sessions")
    assert restore_open_slots(state) == 4
    assert _history_notices(state) == []


# ── Idle sweep ──

_NOW = datetime(2026, 10, 1, tzinfo=timezone.utc)


class _FakeNudge:
    def __init__(self, looped: str) -> None:
        self._loops = [MagicMock(active=True, slot_key=looped)]
        self.remove_by_slot = AsyncMock(return_value=None)

    def arm(self, slot_key: str) -> None:
        self._loops.append(MagicMock(active=True, slot_key=slot_key))

    def list_all(self):
        return list(self._loops)


def _sweep_state(tmp_path, monkeypatch, *, fill_to: int):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    nudge = _FakeNudge("looped")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: nudge)
    state = _make_state(tmp_path)
    old = (_NOW - timedelta(days=30)).isoformat()
    fresh = (_NOW - timedelta(hours=1)).isoformat()
    for name in ("idle", "pinned", "looped", "running", "fresh", "app"):
        slot = state.get_or_create_slot(name)
        slot.append("user", "msg", ts=fresh if name == "fresh" else old)
        slot.drain()
    state._slots["pinned"].pinned = True
    state._slots["app"]._app = "issue-radar"
    running = state._slots["running"]
    never_done = asyncio.get_running_loop().create_future()
    running.task = never_done
    for i in range(fill_to - len(state._slots)):
        filler = state.get_or_create_slot(f"filler-{i}")
        filler.append("user", "msg", ts=fresh)
        filler.drain()
    return state, never_done


# ── Resource subscriptions ──

#: The idle tab whose session the rows subscribe, and an idle tab none subscribes.
_SUBSCRIBED_TAB = "idle"
_FREE_TAB = "idle-other"
_KEPT = {_SUBSCRIBED_TAB}
_BOTH_ARCHIVED = [_SUBSCRIBED_TAB, _FREE_TAB]


def _holder(session_key: str) -> HolderRecord:
    return HolderRecord(
        session_key=session_key,
        channel_id="",
        server="files",
        register={},
        initialize={},
        uris=["file:///watched"],
    )


class _ServiceDouble:
    """What the idle selection reads off ``ResourceSubscriptionService``."""

    def __init__(self, *, started: bool, store_unreadable: bool, subscribed: bool) -> None:
        self.started = started
        self.store_unreadable = store_unreadable
        self._records = [_holder(f"dashboard:{_SUBSCRIBED_TAB}")] if subscribed else []

    def records(self) -> list[HolderRecord]:
        return list(self._records)


def _subscription_world(tmp_path, monkeypatch, *, enabled: bool, store: str):
    """Set the switch, and leave the data home's store absent, empty, holding a record or unreadable."""
    from kiro_crew.config import live

    config = MagicMock()
    config.mcp_gateway.resource_subscriptions.enabled = enabled
    monkeypatch.setattr(live, "snapshot", lambda: config)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_api.slot_lifecycle._retire_resource_subscriptions",
        AsyncMock(),
    )
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    path = home / STORE_DIR_LEAF / STORE_LEAF
    if store == "unreadable":
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\xff not a subscription store")
    elif store in ("empty", "record"):
        disk = ResourceSubscriptionStore(path)
        disk.put(_holder(f"dashboard:{_SUBSCRIBED_TAB}"))
        if store == "empty":
            disk.remove(f"dashboard:{_SUBSCRIBED_TAB}")


def _idle_tab(state, name: str) -> None:
    slot = state.get_or_create_slot(name)
    slot.append("user", "msg", ts=(_NOW - timedelta(days=30)).isoformat())
    slot.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module_loaded", "enabled", "service", "store", "expected_keys", "expected_archived"),
    [
        pytest.param(False, False, "", "record", set(), _BOTH_ARCHIVED, id="module-absent"),
        pytest.param(True, False, "", "record", set(), _BOTH_ARCHIVED, id="switch-off"),
        pytest.param(True, True, "started", "absent", _KEPT, [_FREE_TAB], id="started-service"),
        pytest.param(True, True, "", "record", _KEPT, [_FREE_TAB], id="no-service-store-record"),
        pytest.param(True, True, "", "empty", set(), _BOTH_ARCHIVED, id="no-service-store-empty"),
        pytest.param(True, True, "", "absent", set(), _BOTH_ARCHIVED, id="no-service-no-store"),
        pytest.param(True, True, "", "unreadable", None, [], id="no-service-store-unreadable"),
        pytest.param(True, True, "starting", "record", _KEPT, [_FREE_TAB], id="service-starting"),
        pytest.param(
            True, True, "unreadable-start", "record", _KEPT, [_FREE_TAB], id="unreadable-start"
        ),
        pytest.param(False, True, "", "record", _KEPT, [_FREE_TAB], id="module-absent-switch-on"),
    ],
)
async def test_resource_subscription_state_controls_idle_archival(
    tmp_path, monkeypatch, module_loaded, enabled, service, store, expected_keys, expected_archived
):
    """Archival never takes a tab whose session holds a stored subscription.

    A started service that read its store answers from memory. Otherwise, with
    the switch on, the store on disk answers, and only a store that cannot be
    read keeps every tab. With the switch off nothing is imported or read.
    """
    _subscription_world(tmp_path, monkeypatch, enabled=enabled, store=store)
    module_name = slot_retention._RESOURCE_SUBSCRIPTIONS_MODULE
    if module_loaded:
        from kiro_crew.mcp_gateway import resource_subscriptions

        double = None
        if service:
            double = _ServiceDouble(
                started=service != "starting",
                store_unreadable=service == "unreadable-start",
                subscribed=service == "started",
            )
        monkeypatch.setattr(resource_subscriptions, "active_service", lambda: double)
    else:
        import kiro_crew.mcp_gateway as mcp_gateway

        monkeypatch.delitem(sys.modules, module_name, raising=False)
        monkeypatch.delattr(mcp_gateway, "resource_subscriptions", raising=False)

    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    _idle_tab(state, _FREE_TAB)
    subscribed = await slot_retention.resource_subscribed_slot_keys()
    if not enabled:
        assert (module_name in sys.modules) is module_loaded
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()

    assert archived == expected_archived
    for name in _BOTH_ARCHIVED:
        assert (name in state._slots) is (name not in expected_archived)
    assert subscribed == expected_keys


@pytest.mark.asyncio
async def test_sweep_keeps_a_tab_subscribed_after_the_selection(tmp_path, monkeypatch):
    """A service that starts mid-pass and takes a subscribe is read again before the pop."""
    from kiro_crew.mcp_gateway import resource_subscriptions

    _subscription_world(tmp_path, monkeypatch, enabled=True, store="absent")
    services: list[_ServiceDouble | None] = [None]
    monkeypatch.setattr(resource_subscriptions, "active_service", lambda: services[0])
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    real_select = slot_retention.select_idle_slot_keys

    def _select_then_subscribe(*args, **kwargs):
        picked = real_select(*args, **kwargs)
        services[0] = _ServiceDouble(started=True, store_unreadable=False, subscribed=True)
        return picked

    monkeypatch.setattr(slot_retention, "select_idle_slot_keys", _select_then_subscribe)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert _SUBSCRIBED_TAB in state._slots


@pytest.mark.asyncio
async def test_cleanup_selects_with_the_stored_subscriptions_while_no_service_runs(
    tmp_path, monkeypatch
):
    from kiro_crew.mcp_gateway import resource_subscriptions

    _subscription_world(tmp_path, monkeypatch, enabled=True, store="record")
    monkeypatch.setattr(resource_subscriptions, "active_service", lambda: None)
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    _idle_tab(state, _FREE_TAB)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/cleanup", json={"max_inactive_days": 3, "dry_run": True}
        )
        data = await resp.json()
    never_done.cancel()
    assert _FREE_TAB in data["keys"]
    assert _SUBSCRIBED_TAB not in data["keys"]


@pytest.mark.asyncio
async def test_cleanup_keeps_a_tab_subscribed_after_the_selection(tmp_path, monkeypatch):
    """A subscribe that commits while Clean up archives other tabs is read before each pop."""
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.mcp_gateway import resource_subscriptions

    _subscription_world(tmp_path, monkeypatch, enabled=True, store="absent")
    services: list[_ServiceDouble | None] = [None]
    monkeypatch.setattr(resource_subscriptions, "active_service", lambda: services[0])
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    _idle_tab(state, _FREE_TAB)
    real_select = chat_handlers.select_idle_slot_keys

    def _select_then_subscribe(*args, **kwargs):
        picked = real_select(*args, **kwargs)
        services[0] = _ServiceDouble(started=True, store_unreadable=False, subscribed=True)
        return picked

    monkeypatch.setattr(chat_handlers, "select_idle_slot_keys", _select_then_subscribe)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/cleanup", json={"max_inactive_days": 3})
        data = await resp.json()
    never_done.cancel()
    assert _FREE_TAB in data["keys"]
    assert _SUBSCRIBED_TAB not in data["keys"]
    assert _SUBSCRIBED_TAB in state._slots


@pytest.mark.asyncio
async def test_cleanup_keeps_a_tab_snoozed_after_the_selection(tmp_path, monkeypatch):
    """A snooze that commits while Clean up archives an earlier tab is read before the pop."""
    from kiro_crew.dashboard import chat_handlers

    _subscription_world(tmp_path, monkeypatch, enabled=False, store="absent")
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    _idle_tab(state, _FREE_TAB)
    first_saved = asyncio.Event()
    real_save = chat_handlers.save_slot_off_loop

    async def _snooze_the_second_tab_during_the_first_archive(slot, *args, **kwargs):
        if not first_saved.is_set():
            first_saved.set()
            # The route's commit hook, run in another request while this save awaits.
            state._slots[_FREE_TAB].snoozed_until = 4_000_000_000.0
            await asyncio.sleep(0)
        return await real_save(slot, *args, **kwargs)

    monkeypatch.setattr(
        chat_handlers, "save_slot_off_loop", _snooze_the_second_tab_during_the_first_archive
    )
    monkeypatch.setattr(
        chat_handlers,
        "select_idle_slot_keys",
        lambda *a, **k: ([_SUBSCRIBED_TAB, _FREE_TAB], False),
    )
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/cleanup", json={"max_inactive_days": 3})
        data = await resp.json()
    never_done.cancel()
    assert first_saved.is_set()
    assert _SUBSCRIBED_TAB in data["keys"]
    assert _FREE_TAB not in data["keys"]
    assert _FREE_TAB in state._slots
    assert _SUBSCRIBED_TAB not in state._slots


@pytest.mark.asyncio
async def test_cleanup_keeps_a_tab_woken_after_the_selection(tmp_path, monkeypatch):
    """A wake that lands while Clean up archives an earlier tab makes the tab active."""
    from kiro_crew.dashboard import chat_handlers

    _subscription_world(tmp_path, monkeypatch, enabled=False, store="absent")
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    _idle_tab(state, _FREE_TAB)
    first_saved = asyncio.Event()
    real_save = chat_handlers.save_slot_off_loop

    async def _wake_the_second_tab_during_the_first_archive(slot, *args, **kwargs):
        if not first_saved.is_set():
            first_saved.set()
            # The wake's commit hook, run while this save awaits.
            free_tab = state._slots[_FREE_TAB]
            free_tab.snoozed_until = None
            free_tab.snooze_woke_at = time.time()
            await asyncio.sleep(0)
        return await real_save(slot, *args, **kwargs)

    monkeypatch.setattr(
        chat_handlers, "save_slot_off_loop", _wake_the_second_tab_during_the_first_archive
    )
    monkeypatch.setattr(
        chat_handlers,
        "select_idle_slot_keys",
        lambda *a, **k: ([_SUBSCRIBED_TAB, _FREE_TAB], False),
    )
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/cleanup", json={"max_inactive_days": 3})
        data = await resp.json()
    never_done.cancel()
    assert first_saved.is_set()
    assert _FREE_TAB in state._slots
    assert _FREE_TAB not in data["keys"]


@pytest.mark.asyncio
async def test_sweep_archives_only_the_idle_slot_above_high_water(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == ["idle"]
    assert "idle" not in state._slots
    for kept in ("pinned", "looped", "running", "fresh", "app"):
        assert kept in state._slots
    meta = state.conversation_log.get_metadata(_history_key_for("idle"))
    assert meta.get("closed") is True
    _assert_one_history_notice(
        state, "moved_to_history_idle", count=1, days=7, limit=MAX_LIVE_SLOTS
    )


@pytest.mark.asyncio
async def test_sweep_hands_nothing_up_from_an_archived_manager(tmp_path, monkeypatch):
    """An idle archive leaves the sessions it managed naming it, so a revive gets them back."""
    from kiro_crew.dashboard import session_control

    hand_back = AsyncMock(return_value=[])
    monkeypatch.setattr(session_control, "hand_back_on_close", hand_back)
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == ["idle"]
    hand_back.assert_not_awaited()


@pytest.mark.asyncio
async def test_sweep_keeps_an_archived_workers_own_worktrees(tmp_path, monkeypatch):
    """An idle archive is revivable, so a worker's own worktrees stay for it."""
    from kiro_crew.dashboard import crewmate_worktree_scope

    released: list[str] = []
    monkeypatch.setattr(
        crewmate_worktree_scope,
        "release_closed_worker",
        lambda _s, slot, _key: released.append(slot.key),
    )
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == ["idle"]
    assert released == []


@pytest.mark.asyncio
async def test_sweep_does_nothing_below_high_water(tmp_path, monkeypatch):
    state, never_done = _sweep_state(
        tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER - 1
    )
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert "idle" in state._slots
    assert _history_notices(state) == []


@pytest.mark.asyncio
async def test_sweep_does_nothing_without_the_nudge_service(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert "idle" in state._slots


@pytest.mark.asyncio
async def test_sweep_keeps_a_slot_that_turns_active_before_the_pop(tmp_path, monkeypatch):
    """The pre-pop re-check aborts the close when the slot got pinned mid-close."""
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    from kiro_crew.dashboard import chat_handlers

    real_close = chat_handlers.close_slot

    async def _pin_then_close(state_, slot, name, *, pre_pop_check=None, **kwargs):
        slot.pinned = True
        await real_close(state_, slot, name, pre_pop_check=pre_pop_check, **kwargs)

    monkeypatch.setattr(chat_handlers, "close_slot", _pin_then_close)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert "idle" in state._slots
    assert not state._slots["idle"].is_closing


@pytest.mark.asyncio
async def test_sweep_keeps_a_slot_whose_loop_was_armed_after_selection(tmp_path, monkeypatch):
    """A loop armed between the selection and the close is seen before close_slot retires it."""
    import kiro_crew.autonudge as autonudge

    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    nudge = autonudge.get_instance()
    real_select = slot_retention.select_idle_slot_keys

    def _select_then_arm(*args, **kwargs):
        picked = real_select(*args, **kwargs)
        nudge.arm("idle")
        return picked

    monkeypatch.setattr(slot_retention, "select_idle_slot_keys", _select_then_arm)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert "idle" in state._slots
    nudge.remove_by_slot.assert_not_awaited()


def test_unreadable_pin_read_past_the_budget_keeps_the_reopen_seed(tmp_path, monkeypatch):
    """Past the budget an unreadable tab is carried as unrestored, not dropped as unpinned."""
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 1)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    log = seed.conversation_log
    for i, key in enumerate(("chat-1-new", "chat-2-old")):
        log.append(_history_key_for(key), "user", "hello")
        mtime = 1_700_000_000 - i
        os.utime(log._path(_history_key_for(key)), (mtime, mtime))
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": ["chat-1-new", "chat-2-old"], "ts": 0.0})
    )
    state = _make_state(tmp_path / "sessions")
    real_status = state.conversation_log.get_metadata_status

    def _status(history_key):
        if history_key == _history_key_for("chat-2-old"):
            return {}, False
        return real_status(history_key)

    monkeypatch.setattr(state.conversation_log, "get_metadata_status", _status)
    assert restore_open_slots(state) == 1
    assert "chat-1-new" in state._slots
    assert "chat-2-old" in state.unrestored_slot_keys


def test_sweep_help_text_names_the_high_water_mark():
    from kiro_crew.config.sections import DashboardConfig

    field = DashboardConfig.__dataclass_fields__["idle_slot_sweep_days"]
    help_text = str(field.metadata)
    assert f"{slot_retention.SWEEP_HIGH_WATER} or more sessions" in help_text


@pytest.mark.asyncio
async def test_sweep_keeps_a_slot_whose_loop_is_paused(tmp_path, monkeypatch):
    """A paused loop exempts its tab: a resume could land while close_slot removes it."""
    import kiro_crew.autonudge as autonudge

    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    nudge = autonudge.get_instance()
    nudge._loops.append(MagicMock(active=False, slot_key="idle"))
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert "idle" in state._slots
    nudge.remove_by_slot.assert_not_awaited()


@pytest.mark.parametrize("driver", ["sync", "async"])
def test_remote_only_tab_past_the_budget_keeps_the_reopen_seed(tmp_path, monkeypatch, driver):
    """After a remote authority restore a tab with no local transcript stays in the seed."""
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 1)
    monkeypatch.setenv(ENV_AUTHORITY_RESTORED, "1")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    seed.conversation_log.append(_history_key_for("chat-1-local"), "user", "hello")
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": ["chat-1-local", "chat-2-remote"], "ts": 0.0})
    )
    state = _make_state(tmp_path / "sessions")
    if driver == "sync":
        restored = restore_open_slots(state)
    else:
        restored = asyncio.run(restore_open_slots_async(state))
    assert restored == 1
    assert "chat-1-local" in state._slots
    assert "chat-2-remote" in state.unrestored_slot_keys


# ── Guards, each pinned on its own ──

_CUTOFF = (_NOW - timedelta(days=7)).timestamp()


def _select(state, **kwargs) -> list[str]:
    picked, _ = slot_retention.select_idle_slot_keys(
        state, looped={"looped"}, cutoff=_CUTOFF, **kwargs
    )
    return picked


def _recheck_keeps(state, name: str) -> bool:
    from kiro_crew.dashboard.chat_handlers import SlotCloseError

    check = slot_retention._still_idle_check(
        state, state._slots[name], name, _CUTOFF, subscribed=set()
    )
    try:
        check()
    except SlotCloseError:
        return True
    return False


class _FakeSubagents:
    def __init__(self, running=None, *, raises: bool = False, queued: int = 0) -> None:
        self._running = running or {}
        self._raises = raises
        self._queued = queued

    def running_agents_for(self, session_key: str):
        if self._raises:
            raise RuntimeError("registry gone")
        return self._running.get(session_key, [])

    async def queued_count_for_async(self, session_key: str) -> int:
        return self._queued


def _session_key(state, name: str) -> str:
    from kiro_crew.dashboard.chat_utils import effective_session_key

    return effective_session_key(state._slots[name])


@pytest.mark.asyncio
async def test_selection_alone_skips_a_running_slot(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    assert "running" in _select(state)
    assert "running" not in _select(state, skip_running=True)
    never_done.cancel()


@pytest.mark.asyncio
async def test_recheck_alone_keeps_a_running_slot(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    assert not _recheck_keeps(state, "idle")
    assert _recheck_keeps(state, "running")
    never_done.cancel()


@pytest.mark.asyncio
async def test_no_nudge_service_archives_nothing_before_any_selection(tmp_path, monkeypatch):
    """The early return alone stops the pass: no selection, no close, no re-check."""
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)

    def _no_select(*args, **kwargs):
        raise AssertionError("the sweep selected with no auto-nudge service")

    monkeypatch.setattr(slot_retention, "select_idle_slot_keys", _no_select)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []


@pytest.mark.asyncio
async def test_pending_coordinator_approval_keeps_the_slot_in_selection_and_recheck(
    tmp_path, monkeypatch
):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    monkeypatch.setattr(
        state,
        "pending_coordinator_approvals",
        lambda key: [{"slot": key}] if key == "idle" else [],
    )
    assert "idle" in _select(state)
    assert "idle" not in _select(state, skip_busy=True)
    assert _recheck_keeps(state, "idle")
    never_done.cancel()


@pytest.mark.asyncio
async def test_own_pending_approval_keeps_the_slot(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    waiting = asyncio.get_running_loop().create_future()
    state._slots["idle"]._approval_futures["a-1"] = waiting
    assert "idle" not in _select(state, skip_busy=True)
    assert _recheck_keeps(state, "idle")
    waiting.cancel()
    never_done.cancel()


@pytest.mark.asyncio
async def test_unanswerable_approval_registry_keeps_the_slot(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)

    def _broken(key):
        raise RuntimeError("registry gone")

    monkeypatch.setattr(state, "pending_coordinator_approvals", _broken)
    assert "idle" not in _select(state, skip_busy=True)
    assert _recheck_keeps(state, "idle")
    never_done.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["running", "unknown", "raises"])
async def test_attached_subagents_keep_the_slot_in_selection_and_recheck(
    tmp_path, monkeypatch, shape
):
    """Running children, a None answer and a probe that raises all keep the slot."""
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    key = _session_key(state, "idle")
    if shape == "running":
        state.subagents = _FakeSubagents({key: [{"id": "c1"}]})
    elif shape == "unknown":
        state.subagents = _FakeSubagents({key: None})
    else:
        state.subagents = _FakeSubagents(raises=True)
    assert "idle" in _select(state)
    assert "idle" not in _select(state, skip_busy=True)
    assert _recheck_keeps(state, "idle")
    never_done.cancel()


class _FakeKasRouter:
    """The router rows ``idle_held_sessions`` reads: one run of the ``idle`` chat."""

    def __init__(self, status: str, attention: list[dict]) -> None:
        self._row = {
            "workflowId": "w1",
            "status": status,
            "attention": attention,
            "driven": True,
            "slotKey": "idle",
        }

    def rows(self) -> list[dict]:
        return [dict(self._row)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,attention",
    [("running", []), ("paused", [{"kind": "question", "nodeId": "ask"}])],
    ids=["working", "waiting_on_a_person"],
)
async def test_a_live_kas_workflows_run_keeps_its_chat_in_selection_and_recheck(
    tmp_path, monkeypatch, status, attention
):
    """The run lives in the chat's process: archiving the chat would end it for good."""
    from kiro_crew.kas_workflows import router as kas_router

    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    assert "idle" in _select(state, skip_busy=True)
    monkeypatch.setattr(kas_router, "_ROUTER", _FakeKasRouter(status, attention))
    assert "idle" in _select(state)
    assert "idle" not in _select(state, skip_busy=True)
    assert _recheck_keeps(state, "idle")
    never_done.cancel()


class _BrokenKasRouter:
    def rows(self) -> list[dict]:
        raise RuntimeError("rows gone")


@pytest.mark.asyncio
async def test_unreadable_kas_run_rows_keep_the_chat(tmp_path, monkeypatch):
    from kiro_crew.kas_workflows import router as kas_router

    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    monkeypatch.setattr(kas_router, "_ROUTER", _BrokenKasRouter())
    assert "idle" not in _select(state, skip_busy=True)
    assert _recheck_keeps(state, "idle")
    never_done.cancel()


@pytest.mark.asyncio
async def test_a_result_still_delivering_keeps_the_slot(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    state.subagents = _FakeSubagents()
    assert "idle" in _select(state, skip_busy=True)
    state._slots["idle"]._subagent_deliveries_inflight = 1
    assert "idle" not in _select(state, skip_busy=True)
    assert _recheck_keeps(state, "idle")
    never_done.cancel()


@pytest.mark.asyncio
async def test_sweep_keeps_a_slot_with_queued_children(tmp_path, monkeypatch):
    """The queued half of the probe reads the store, so the sweep asks it before closing."""
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    state.subagents = _FakeSubagents(queued=1)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert "idle" in state._slots


@pytest.mark.asyncio
async def test_sweep_keeps_the_slot_when_the_full_probe_raises(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    state.subagents = _FakeSubagents()

    async def _broken(*args, **kwargs):
        raise RuntimeError("store gone")

    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.subagents_attached_async", _broken)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert "idle" in state._slots


@pytest.mark.asyncio
async def test_foreground_slot_is_kept_until_blur_or_disconnect(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    slot_retention.note_foreground(state, 1, "idle")
    assert "idle" not in _select(state, skip_busy=True)
    assert _recheck_keeps(state, "idle")
    slot_retention.note_foreground(state, 1, None)
    assert "idle" in _select(state, skip_busy=True)
    assert not _recheck_keeps(state, "idle")
    never_done.cancel()


@pytest.mark.asyncio
async def test_sweep_keeps_a_crew_bound_worker_tab(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    monkeypatch.setattr(slot_retention, "crew_bound_on_disk", lambda key: key == "idle")
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert "idle" in state._slots


@pytest.mark.parametrize("driver", ["sync", "async"])
def test_crew_bound_tab_past_the_budget_is_built(tmp_path, monkeypatch, driver):
    """A worker tab left unbuilt would read as closed to the work-ledger wake gate."""
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 1)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence.crew_bound_on_disk",
        lambda key: key == "chat-2-worker",
    )
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    log = seed.conversation_log
    keys = ["chat-1-new", "chat-2-worker", "chat-3-old"]
    for i, key in enumerate(keys):
        log.append(_history_key_for(key), "user", "hello")
        mtime = 1_700_000_000 - i
        os.utime(log._path(_history_key_for(key)), (mtime, mtime))
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": keys, "ts": 0.0}))
    state = _make_state(tmp_path / "sessions")
    if driver == "sync":
        restored = restore_open_slots(state)
    else:
        restored = asyncio.run(restore_open_slots_async(state))
    assert restored == 2
    assert {"chat-1-new", "chat-2-worker"} <= set(state._slots)
    assert "chat-3-old" not in state._slots
    _assert_one_history_notice(state, "moved_to_history_startup", count=1, limit=1)


@pytest.mark.parametrize("driver", ["sync", "async"])
def test_a_tab_a_restart_record_names_is_built_past_the_budget(tmp_path, monkeypatch, driver):
    """The resume acts only on built tabs: a recorded chat left in History never resumes."""
    from kiro_crew.dashboard import restart_resume

    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 1)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    log = seed.conversation_log
    keys = ["chat-1-new", "chat-2-cut", "chat-3-old"]
    for i, key in enumerate(keys):
        log.append(_history_key_for(key), "user", "hello")
        mtime = 1_700_000_000 - i
        os.utime(log._path(_history_key_for(key)), (mtime, mtime))
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": keys, "ts": 0.0}))
    restart_resume.write_intent(["chat-2-cut"])
    state = _make_state(tmp_path / "sessions")
    if driver == "sync":
        restored = restore_open_slots(state)
    else:
        restored = asyncio.run(restore_open_slots_async(state))
    assert restored == 2
    assert {"chat-1-new", "chat-2-cut"} <= set(state._slots)
    assert "chat-3-old" not in state._slots
    # Read, not taken: the resume still finds its record.
    assert restart_resume.take_intent() == {"chat-2-cut"}


def test_crew_bound_reads_an_open_item_bound_to_the_worker(monkeypatch):
    from kiro_crew import work_ledger

    item = MagicMock(is_terminal=False, worker_session_key="chat-9-w")
    monkeypatch.setattr(
        work_ledger,
        "read_binding",
        lambda key, strict=False: ("chat-1-c", "it_00000001") if key == "chat-9-w" else None,
    )
    monkeypatch.setattr(work_ledger, "read_work_item", lambda *a, **k: item)
    assert slot_retention.crew_bound_on_disk("chat-9-w")
    item.is_terminal = True
    assert not slot_retention.crew_bound_on_disk("chat-9-w")
    assert not slot_retention.crew_bound_on_disk("chat-8-other")


def test_crew_bound_fails_closed_on_an_unreadable_binding(monkeypatch):
    from kiro_crew import work_ledger

    def _broken(key, strict=False):
        raise OSError("transient")

    monkeypatch.setattr(work_ledger, "read_binding", _broken)
    assert slot_retention.crew_bound_on_disk("chat-9-w")


def test_sweep_high_water_leaves_headroom_above_the_restore_budget():
    assert slot_retention.RESTORE_SLOT_BUDGET < slot_retention.SWEEP_HIGH_WATER < MAX_LIVE_SLOTS


@pytest.mark.asyncio
async def test_sweep_keeps_a_replacement_opened_during_the_probe(tmp_path, monkeypatch):
    """A tab reopened under the same key while the probe awaits is not the slot judged."""
    from kiro_crew.dashboard import chat_utils

    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=slot_retention.SWEEP_HIGH_WATER)
    replacement = MagicMock()

    async def _swap_then_answer(state_, slot, session_key, operation):
        if slot.key == "idle":
            state_._slots["idle"] = replacement
        return False

    monkeypatch.setattr(chat_utils, "subagents_attached_async", _swap_then_answer)
    archived = await slot_retention.sweep_idle_slots(state, 7, now=_NOW.timestamp())
    never_done.cancel()
    assert archived == []
    assert state._slots["idle"] is replacement


def test_foldered_tab_past_the_budget_is_built_and_not_counted(tmp_path, monkeypatch):
    """The recent-sessions restore rebuilds a foldered tab, so the budget never skips one."""
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 1)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    log = seed.conversation_log
    keys = ["chat-1-new", "chat-2-foldered", "chat-3-old"]
    for i, key in enumerate(keys):
        log.append(_history_key_for(key), "user", "hello")
        mtime = 1_700_000_000 - i
        os.utime(log._path(_history_key_for(key)), (mtime, mtime))
    log.update_metadata(_history_key_for("chat-2-foldered"), {"folder_id": "f1"})
    os.utime(log._path(_history_key_for("chat-2-foldered")), (1_699_999_999, 1_699_999_999))
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": keys, "ts": 0.0}))
    state = _make_state(tmp_path / "sessions")
    assert restore_open_slots(state) == 2
    assert "chat-2-foldered" in state._slots
    _assert_one_history_notice(state, "moved_to_history_startup", count=1, limit=1)


# ── A snoozed tab is kept as a pinned one is ──

_SNOOZE_DUE = (_NOW + timedelta(days=3)).timestamp()


@pytest.mark.asyncio
async def test_selection_and_recheck_keep_a_snoozed_slot(tmp_path, monkeypatch):
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    assert "idle" in _select(state) and not _recheck_keeps(state, "idle")
    state._slots["idle"].snoozed_until = _SNOOZE_DUE
    assert "idle" not in _select(state)
    assert _recheck_keeps(state, "idle")
    never_done.cancel()


@pytest.mark.asyncio
async def test_a_snoozed_slot_is_kept_past_its_folders_chat_expiry_time(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_handlers import SlotCloseError

    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    state._folders = [{"id": "f1", "chat_expiry_hours": 1}]
    slot = state._slots["idle"]
    slot.folder_id = "f1"
    now = _NOW.timestamp()
    assert slot_retention.folder_expiry_cutoffs(state, state._folders, now) == {"idle": now - 3600}

    def _kept() -> bool:
        check = slot_retention._still_idle_check(
            state, slot, "idle", None, subscribed=set(), folder_id="f1", now=now
        )
        try:
            check()
        except SlotCloseError:
            return True
        return False

    assert not _kept()
    slot.snoozed_until = _SNOOZE_DUE
    assert _kept()
    assert "idle" not in _select(state)
    never_done.cancel()


@pytest.mark.asyncio
async def test_a_woken_slot_is_not_idle_until_its_wake_is_older_than_the_cutoff(
    tmp_path, monkeypatch
):
    """The wake clears the keep, so its time is the floor of the slot's activity."""
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    slot = state._slots["idle"]
    messages_at = slot_retention.slot_last_activity(slot)
    assert messages_at < _CUTOFF
    slot.snooze_woke_at = _CUTOFF + 60
    assert slot_retention.slot_last_activity(slot) == _CUTOFF + 60
    assert "idle" not in _select(state) and _recheck_keeps(state, "idle")
    slot.snooze_woke_at = _CUTOFF - 60
    assert slot_retention.slot_last_activity(slot) == max(messages_at, _CUTOFF - 60)
    assert "idle" in _select(state) and not _recheck_keeps(state, "idle")
    never_done.cancel()


@pytest.mark.asyncio
async def test_a_future_snooze_wake_does_not_lift_slot_activity(tmp_path, monkeypatch):
    from kiro_crew.dashboard import snooze_values

    monkeypatch.setattr(snooze_values, "clock", lambda: _NOW.timestamp())
    state, never_done = _sweep_state(tmp_path, monkeypatch, fill_to=0)
    try:
        slot = state._slots["idle"]
        messages_at = slot_retention.slot_last_activity(slot)
        slot.snooze_woke_at = _NOW.timestamp() + 3600
        assert slot_retention.slot_last_activity(slot) == messages_at
    finally:
        never_done.cancel()
