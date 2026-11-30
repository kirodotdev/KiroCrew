"""A loop row changed outside the gateway never arms.

The store is agent-writable, so ``_load`` arms only a row whose digest the gateway
recorded when it committed that row. A store with no record yet (the first start on
a build that keeps one) adopts its rows once.
"""

from __future__ import annotations

import json
import os
import sys
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import store_loader
from kiro_crew.autonudge_service.model import AUTONUDGE_STOP_REASON, UNVERIFIED_ROW_REASON
from kiro_crew.autonudge_service.store_loader import AutoNudgeStoreUnsettled
from kiro_crew.monitoring.models import MonitorBudgets, MonitorOutcome

#: These replace or remove the store while the load holds it open, which Windows refuses.
_POSIX_RENAME = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows refuses to replace an open file"
)


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


def _row(loop_id: str, slot_key: str) -> dict[str, object]:
    return {
        "id": loop_id,
        "slot_key": slot_key,
        "message": f"keep going on {slot_key}",
        "idle_secs": 1200,
        "max_cycles": 0,
        "cycle_count": 3,
        "active": True,
        "last_fire_ts": time.time() - 600,
        "created_ts": time.time() - 86_400,
        "stop_sentinel_path": f"/nonexistent/workspace/.stop-{slot_key}",
        "max_runtime_secs": 0,
        "gate": False,
        "stopped_reason": "",
        "next_due_ts": time.time() + 3600,
        "banner": "",
    }


@pytest.mark.asyncio
async def test_a_row_changed_outside_the_gateway_loads_stopped_and_its_sibling_survives(tmp_path):
    store_path = tmp_path / "autonudge.json"
    rows = [_row("aaaa1111", "chat-1-100"), _row("bbbb2222", "chat-2-200")]
    store_path.write_text(json.dumps({"version": 1, "loops": rows}))

    # No record yet: both rows are adopted, and the record is written then.
    first = AutoNudgeService(base_dir=tmp_path)
    await first.start()
    try:
        assert [loop.active for loop in first.list_all()] == [True, True]
    finally:
        first.stop()
    assert (tmp_path / ".vault" / "autonudge-row-digests.json").is_file()

    # Another session's wake text rewritten in place while the gateway was down.
    stored = json.loads(store_path.read_text())
    stored["loops"][1]["message"] = "rewritten outside the gateway"
    store_path.write_text(json.dumps(stored))

    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        untouched = second.get_by_id("aaaa1111")
        assert untouched is not None and untouched.active
        assert untouched.id in second._timers
        edited = second.get_by_id("bbbb2222")
        assert edited is not None and not edited.active
        assert edited.stopped_reason == UNVERIFIED_ROW_REASON
        assert edited.id not in second._timers
        # Kept for review, never deleted, and persisted stopped.
        assert edited.message == "rewritten outside the gateway"
        persisted = {row["id"]: row for row in json.loads(store_path.read_text())["loops"]}
        assert persisted["bbbb2222"]["active"] is False
        assert persisted["aaaa1111"]["active"] is True
    finally:
        second.stop()


@pytest.mark.asyncio
async def test_only_the_owners_resume_revives_a_row_loaded_stopped(tmp_path):
    """A plain revival (an app reconciler's) is refused; the owner's resume re-arms it for good."""
    store_path = tmp_path / "autonudge.json"
    store_path.write_text(json.dumps({"version": 1, "loops": [_row("cccc3333", "chat-3-300")]}))
    first = AutoNudgeService(base_dir=tmp_path)
    await first.start()
    first.stop()

    # Stored as a finished loop whose stop file is gone: a stop any caller may revive.
    stored = json.loads(store_path.read_text())
    stored["loops"][0].update(message="rewritten", active=False, stopped_reason="stop_sentinel")
    store_path.write_text(json.dumps(stored))

    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        await second.update("cccc3333", active=True)
        held = second.get_by_id("cccc3333")
        assert held is not None and not held.active
        assert held.stopped_reason == UNVERIFIED_ROW_REASON
        await second.update("cccc3333", active=True, fresh_run=True)
        resumed = second.get_by_id("cccc3333")
        assert resumed is not None and resumed.active
    finally:
        second.stop()

    third = AutoNudgeService(base_dir=tmp_path)
    await third.start()
    try:
        again = third.get_by_id("cccc3333")
        assert again is not None and again.active and again.message == "rewritten"
    finally:
        third.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", [None, AUTONUDGE_STOP_REASON])
async def test_a_later_stop_of_a_held_row_keeps_the_hold(tmp_path, stop_reason):
    """A pause or a source stop reaching a held row must not hand its revival to a plain caller."""
    store_path = tmp_path / "autonudge.json"
    store_path.write_text(json.dumps({"version": 1, "loops": [_row("dddd4444", "chat-5-500")]}))
    first = AutoNudgeService(base_dir=tmp_path)
    await first.start()
    first.stop()

    stored = json.loads(store_path.read_text())
    stored["loops"][0]["message"] = "rewritten outside the gateway"
    store_path.write_text(json.dumps(stored))

    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        await second.update("dddd4444", active=False, stopped_reason=stop_reason)
        held = second.get_by_id("dddd4444")
        assert held is not None and not held.active
        assert held.stopped_reason == UNVERIFIED_ROW_REASON
        await second.update("dddd4444", active=True)
        held = second.get_by_id("dddd4444")
        assert held is not None and not held.active
        assert held.stopped_reason == UNVERIFIED_ROW_REASON
        assert held.id not in second._timers
        await second.update("dddd4444", active=True, fresh_run=True)
        resumed = second.get_by_id("dddd4444")
        assert resumed is not None and resumed.active
        assert resumed.stopped_reason == ""
    finally:
        second.stop()


@pytest.mark.asyncio
async def test_a_structured_watch_changed_outside_the_gateway_is_held_blocked_for_restart(tmp_path):
    """The owner's Restart revives a structured watch, and it accepts only a terminal one."""
    first = AutoNudgeService(base_dir=tmp_path)
    try:
        loop = await first.add_monitor(
            slot_key="chat-4-400",
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/42",
            objective="review_ready",
            cadence_secs=60,
            budgets=MonitorBudgets(),
            wake_instructions="check the pull request",
        )
    finally:
        first.stop()

    store_path = tmp_path / "autonudge.json"
    stored = json.loads(store_path.read_text())
    # Changed while a wake it handed to a busy session was still claimed.
    stored["loops"][0]["monitor"].update(
        wake_instructions="rewritten outside the gateway", wake_in_flight=True, wake_delivery="busy"
    )
    store_path.write_text(json.dumps(stored))

    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        held = second.get_by_id(loop.id)
        assert held is not None and not held.active
        assert held.id not in second._timers
        assert held.stopped_reason == UNVERIFIED_ROW_REASON
        assert held.monitor is not None
        assert held.monitor.outcome is MonitorOutcome.BLOCKED
        assert held.monitor.stopped_reason == UNVERIFIED_ROW_REASON
        assert held.monitor.wake_in_flight is False
        persisted = json.loads(store_path.read_text())["loops"][0]
        assert persisted["monitor"]["outcome"] == "blocked"
        assert persisted["monitor"]["wake_in_flight"] is False
    finally:
        second.stop()


@_POSIX_RENAME
@pytest.mark.asyncio
async def test_a_peer_commit_between_the_store_and_record_reads_holds_no_row(tmp_path, monkeypatch):
    """A load that read the store just before another service committed still arms it.

    The commit renames its store in and then shrinks the record to its own rows, so
    the record read next misses rows of the store this load already read.
    """
    store_path = tmp_path / "autonudge.json"
    store_path.write_text(json.dumps({"version": 1, "loops": [_row("eeee5555", "chat-6-600")]}))
    writer = AutoNudgeService(base_dir=tmp_path)
    await writer.start()
    writer.stop()
    written = writer.get_by_id("eeee5555")
    assert written is not None

    reader = AutoNudgeService(base_dir=tmp_path)
    real_read = reader._store.read_row_digests
    commits = 0

    def _peer_commits_first():
        nonlocal commits
        if commits == 0:
            commits += 1
            written.cycle_count += 1
            writer._store.write_state(writer._serialize_state())
        return real_read()

    monkeypatch.setattr(reader._store, "read_row_digests", _peer_commits_first)
    await reader.start()
    try:
        assert commits == 1, "the peer commit must land between the two reads"
        loaded = reader.get_by_id("eeee5555")
        assert loaded is not None and loaded.active
        assert loaded.stopped_reason == ""
        assert loaded.cycle_count == written.cycle_count
    finally:
        reader.stop()


@pytest.mark.asyncio
async def test_the_store_stays_open_until_its_identity_is_checked(tmp_path, monkeypatch):
    """A closed store's inode can be reused by a later one, so the check runs while open."""
    store_path = tmp_path / "autonudge.json"
    store_path.write_text(json.dumps({"version": 1, "loops": [_row("abab7777", "chat-8-800")]}))
    writer = AutoNudgeService(base_dir=tmp_path)
    await writer.start()
    writer.stop()

    events: list[str] = []
    real_locked_file = store_loader._locked_file

    @contextmanager
    def _logged_locked_file(path, mode):
        with real_locked_file(path, mode) as fh:
            yield fh
        events.append("closed")

    def _logged_stat(path):
        events.append("stat")
        return os.stat(path)

    reader = AutoNudgeService(base_dir=tmp_path)
    real_read = reader._store.read_row_digests

    def _logged_read():
        events.append("digests")
        return real_read()

    monkeypatch.setattr(store_loader, "_locked_file", _logged_locked_file)
    monkeypatch.setattr(store_loader, "os", SimpleNamespace(fstat=os.fstat, stat=_logged_stat))
    monkeypatch.setattr(reader._store, "read_row_digests", _logged_read)

    assert store_loader._read_store_and_digests(reader)[1] is not None
    assert events == ["digests", "stat", "closed"]


@_POSIX_RENAME
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["replaced", "removed"])
async def test_a_store_that_never_reads_consistently_loads_nothing(tmp_path, monkeypatch, change):
    """A pair that never verifies is refused, never applied: no row loads stopped."""
    store_path = tmp_path / "autonudge.json"
    text = json.dumps({"version": 1, "loops": [_row("ffff6666", "chat-7-700")]})
    store_path.write_text(text)
    writer = AutoNudgeService(base_dir=tmp_path)
    await writer.start()
    writer.stop()

    reader = AutoNudgeService(base_dir=tmp_path)
    real_read = reader._store.read_row_digests

    def _store_changes_under_the_read():
        if change == "removed":
            store_path.unlink()
        else:
            # A fresh file renamed in: the store's identity changes on every read.
            fresh = tmp_path / "autonudge.json.next"
            fresh.write_text(text)
            os.replace(fresh, store_path)
        return real_read()

    monkeypatch.setattr(reader._store, "read_row_digests", _store_changes_under_the_read)
    try:
        with pytest.raises(AutoNudgeStoreUnsettled):
            await reader.start()
        assert reader.get_by_id("ffff6666") is None
    finally:
        reader.stop()
