"""A loop row changed outside the gateway is restored from the gateway's sealed copy.

The digest record under ``.vault/`` keeps the last row the gateway committed for each
loop. A row whose digest misses is rebuilt from that copy (``row_seal``), taking from
the changed row only progress that makes the loop do less, so an older build rewriting
the store, or an agent editing it, cannot stop a loop and cannot change what it sends.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import time

import pytest

from kiro_crew import autonudge_row_seal as row_seal
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import store as store_module
from kiro_crew.autonudge_service.model import (
    INTERRUPTED_CYCLE_REASON,
    UNVERIFIED_ROW_REASON,
    NudgeLoop,
)
from kiro_crew.autonudge_service.store import row_digest as row_seal_digest
from kiro_crew.monitoring.models import MonitorBudgets, MonitorState

_RECORD = (".vault", "autonudge-row-digests.json")


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


def _row(loop_id: str, slot_key: str, **overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": loop_id,
        "slot_key": slot_key,
        "message": f"keep going on {slot_key}",
        "idle_secs": 1200,
        "max_cycles": 40,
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
    row.update(overrides)
    return row


def _edit(base_dir, loop_id: str, change) -> None:
    store = base_dir / "autonudge.json"
    data = json.loads(store.read_text())
    for row in data["loops"]:
        if row["id"] == loop_id:
            change(row)
    store.write_text(json.dumps(data))


def _record(base_dir) -> dict:
    return json.loads(base_dir.joinpath(*_RECORD).read_text())


async def _boot(base_dir, rows: list[dict]) -> None:
    (base_dir / "autonudge.json").write_text(json.dumps({"version": 1, "loops": rows}))
    first = AutoNudgeService(base_dir=base_dir)
    await first.start()
    first.stop()


def test_every_loop_and_monitor_field_has_a_restore_rule():
    """A new field must say whether a restore takes it from the sealed copy or the row."""
    loop_fields = {field.name for field in dataclasses.fields(NudgeLoop)}
    monitor_fields = {field.name for field in dataclasses.fields(MonitorState)}
    assert set(row_seal.LOOP_FIELD_RULES) == loop_fields
    assert set(row_seal.MONITOR_FIELD_RULES) == monitor_fields
    rules = {
        row_seal.SEALED,
        row_seal.MAX,
        row_seal.AND,
        row_seal.DELIVERED_NOTICE,
        row_seal.TERMINAL_DELIVERY,
        row_seal.ACTIVE,
    }
    assert set(row_seal.LOOP_FIELD_RULES.values()) <= rules
    assert set(row_seal.MONITOR_FIELD_RULES.values()) <= rules


def test_counters_never_go_down_and_holds_stay_on():
    sealed = _row("aaaa0001", "chat-1-1", cycle_count=7, consecutive_failed_cycles=0)
    lower = dict(sealed, cycle_count=2)
    merged, hold = row_seal.restore_sealed_row(sealed, lower)
    assert merged["cycle_count"] == 7 and not hold
    higher = dict(sealed, cycle_count=11, judge_wake_pending=True, consecutive_failed_cycles=4)
    merged, _ = row_seal.restore_sealed_row(dict(sealed, judge_wake_pending=False), higher)
    assert merged["cycle_count"] == 11
    # An owed wake the copy does not owe is never added by the row, and a failure
    # streak, which can decide a patrol wakes, stays the copy's.
    assert merged["judge_wake_pending"] is False
    assert merged["consecutive_failed_cycles"] == 0
    # A float, a bool or a count too large to be one is no integer count.
    for forged in (True, 99.5, 10**400, -1):
        merged, _ = row_seal.restore_sealed_row(sealed, dict(sealed, cycle_count=forged))
        assert merged["cycle_count"] == 7


def test_holds_and_their_start_times_are_the_copys():
    """An edit cannot date a hold back so that its release hands back spent runtime."""
    sealed = _row("aaaa0003", "chat-1-3", approval_stalled=False, approval_stalled_at=0.0)
    forged = dict(sealed, approval_stalled=True, approval_stalled_at=1.0)
    merged, _ = row_seal.restore_sealed_row(sealed, forged)
    assert (merged["approval_stalled"], merged["approval_stalled_at"]) == (False, 0.0)
    held = dict(sealed, waiting_on_person=True, waiting_on_person_at=1_500.0)
    merged, _ = row_seal.restore_sealed_row(held, dict(held, waiting_on_person_at=1.0))
    assert merged["waiting_on_person_at"] == 1_500.0


def test_a_stop_only_the_row_records_holds_the_loop():
    stopped = _row("aaaa0004", "chat-1-4", active=False, stopped_reason="cycle_cap")
    _, hold = row_seal.restore_sealed_row(stopped, dict(stopped, stopped_reason="manual"))
    assert hold, "a later pause over a cap stop must not come back replaceable"
    _, hold = row_seal.restore_sealed_row(stopped, dict(stopped))
    assert not hold


@pytest.mark.asyncio
async def test_an_unsettled_claim_in_the_changed_row_holds_the_loop_as_today(tmp_path):
    """The row's claim reaches the loader, which holds it as it holds a verified row's."""
    await _boot(tmp_path, [_row("aeae0001", "chat-13-1300", cycle_count=3)])
    _edit(tmp_path, "aeae0001", lambda row: row.update(inflight_cycle=4, message="rewritten"))
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        held = second.get_by_id("aeae0001")
        assert held is not None and not held.active
        assert held.stopped_reason == INTERRUPTED_CYCLE_REASON
        assert held.message == "keep going on chat-13-1300"
    finally:
        second.stop()


def test_a_terminal_turn_the_row_settled_is_not_owed_again():
    monitor = {"kind": "gh-pr", "target": "acme/widgets#1", "terminal_pending": "merged"}
    sealed = _row("aaaa0006", "chat-1-6", monitor=monitor)
    settled = dict(monitor, terminal_pending="", terminal_delivered="merged")
    merged, _ = row_seal.restore_sealed_row(sealed, dict(sealed, monitor=settled))
    assert merged["monitor"]["terminal_pending"] == ""
    assert merged["monitor"]["terminal_delivered"] == "merged"
    other = dict(monitor, terminal_pending="", terminal_delivered="closed")
    merged, _ = row_seal.restore_sealed_row(sealed, dict(sealed, monitor=other))
    assert merged["monitor"]["terminal_pending"] == "merged"


def test_a_delivery_for_another_watch_settles_nothing():
    """A terminal turn the row delivered for a retargeted watch is not the copy's."""
    monitor = {"kind": "gh-pr", "target": "acme/widgets#1", "terminal_pending": "success"}
    sealed = _row("aaaa0007", "chat-1-7", monitor=monitor)
    retargeted = dict(
        monitor, target="acme/widgets#2", terminal_pending="", terminal_delivered="success"
    )
    merged, _ = row_seal.restore_sealed_row(sealed, dict(sealed, monitor=retargeted))
    assert merged["monitor"]["terminal_pending"] == "success"
    assert merged["monitor"].get("terminal_delivered", "") != "success"


def test_a_row_whose_monitor_does_not_parse_is_never_sealed():
    """Restoring it would undo the owner's repair of that row."""
    good = _row("aaaa0008", "chat-1-8")
    broken = _row("aaaa0009", "chat-1-9", monitor="not a monitor record")
    seals = store_module._seals_of([good, broken])
    assert list(seals.values()) == [good]


@pytest.mark.asyncio
async def test_a_skipped_row_at_first_start_does_not_stop_its_siblings(tmp_path):
    """A row the loader skips is never queued for sealing, so the load still finishes."""
    rows = [_row("afaf0001", "chat-14-1400"), dict(_row("afaf0002", "chat-15-1500"), id=["x"])]
    (tmp_path / "autonudge.json").write_text(json.dumps({"version": 1, "loops": rows}))
    first = AutoNudgeService(base_dir=tmp_path)
    await first.start()
    try:
        healthy = first.get_by_id("afaf0001")
        assert healthy is not None and healthy.active and healthy.id in first._timers
    finally:
        first.stop()
    assert [row["id"] for row in _record(tmp_path)["rows"].values()] == ["afaf0001"]


def test_an_unsettled_claim_in_the_copy_keeps_its_own_count():
    sealed = _row("aaaa0002", "chat-1-2", cycle_count=4, inflight_cycle=5)
    merged, _ = row_seal.restore_sealed_row(sealed, dict(sealed, cycle_count=9))
    assert merged["cycle_count"] == 4 and merged["inflight_cycle"] == 5


@pytest.mark.asyncio
async def test_edited_text_slot_caps_and_stop_file_are_ignored(tmp_path, caplog):
    await _boot(tmp_path, [_row("bbbb0001", "chat-2-200")])

    def change(row):
        row.update(
            message="rewritten outside the gateway",
            banner="forged",
            slot_key="chat-9-999",
            idle_secs=60,
            max_cycles=0,
            max_runtime_secs=0,
            stop_sentinel_path="/nonexistent/elsewhere/.never",
            self_armed=True,
            cycle_count=5,
        )

    _edit(tmp_path, "bbbb0001", change)
    caplog.set_level(logging.WARNING, logger="kiro_crew.autonudge")
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        loop = second.get_by_id("bbbb0001")
        assert loop is not None and loop.active
        assert loop.id in second._timers
        assert loop.message == "keep going on chat-2-200"
        assert loop.banner == ""
        assert loop.slot_key == "chat-2-200"
        assert (loop.idle_secs, loop.max_cycles) == (1200, 40)
        assert loop.stop_sentinel_path == "/nonexistent/workspace/.stop-chat-2-200"
        assert loop.self_armed is False
        assert loop.cycle_count == 5
        assert "loading the gateway's own last copy" in caplog.text
        persisted = json.loads((tmp_path / "autonudge.json").read_text())["loops"][0]
        assert persisted["message"] == "keep going on chat-2-200"
    finally:
        second.stop()


@pytest.mark.asyncio
async def test_a_row_rewritten_in_an_older_builds_shape_restarts_active(tmp_path):
    first = AutoNudgeService(base_dir=tmp_path)
    try:
        loop = await first.add_monitor(
            slot_key="chat-3-300",
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/42",
            objective="review_ready",
            cadence_secs=60,
            budgets=MonitorBudgets(),
            wake_instructions="check the pull request",
        )
        await first.shutdown()
    finally:
        first.stop()

    def older_build(row):
        # The older build drops fields it does not know, moves its counters on and
        # extends the runtime budget on its own.
        monitor = row["monitor"]
        for name in ("also_wake_on", "also_wake_state", "also_wake_claim", "wake_on_terminal"):
            monitor.pop(name, None)
        monitor["wake_count"] = int(monitor.get("wake_count", 0)) + 6
        monitor["wake_instructions"] = "rewritten outside the gateway"
        monitor["target"] = "https://github.com/acme/other/pull/1"
        row["max_runtime_secs"] = int(row.get("max_runtime_secs", 0)) + 7200

    _edit(tmp_path, loop.id, older_build)
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        restored = second.get_by_id(loop.id)
        assert restored is not None and restored.active
        assert restored.stopped_reason != UNVERIFIED_ROW_REASON
        assert restored.monitor is not None and restored.monitor.outcome is None
        assert restored.monitor.target == "https://github.com/acme/widgets/pull/42"
        assert restored.monitor.wake_instructions == "check the pull request"
        assert restored.monitor.wake_count >= 6
        assert restored.max_runtime_secs == loop.max_runtime_secs
    finally:
        second.stop()


@pytest.mark.asyncio
async def test_a_paused_or_finished_row_stays_so(tmp_path):
    await _boot(
        tmp_path,
        [
            _row("cccc0001", "chat-4-400"),
            _row(
                "cccc0002",
                "chat-5-500",
                active=False,
                stopped_reason="cycle_cap",
                cycle_count=40,
                next_due_ts=0.0,
            ),
        ],
    )
    # One paused by an older build; one finished in the copy and revived in the row.
    _edit(tmp_path, "cccc0001", lambda row: row.update(active=False, stopped_reason="manual"))
    _edit(
        tmp_path,
        "cccc0002",
        lambda row: row.update(active=True, stopped_reason="", message="revived"),
    )
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        paused = second.get_by_id("cccc0001")
        assert paused is not None and not paused.active
        assert paused.stopped_reason == UNVERIFIED_ROW_REASON
        assert paused.id not in second._timers
        finished = second.get_by_id("cccc0002")
        assert finished is not None and not finished.active
        assert finished.stopped_reason == "cycle_cap"
        assert finished.message == "keep going on chat-5-500"
        assert finished.id not in second._timers
    finally:
        second.stop()


@pytest.mark.asyncio
async def test_no_sealed_copy_loads_stopped(tmp_path):
    await _boot(tmp_path, [_row("dddd0001", "chat-6-600")])
    record = _record(tmp_path)
    record.pop("rows")
    tmp_path.joinpath(*_RECORD).write_text(json.dumps(record))
    _edit(tmp_path, "dddd0001", lambda row: row.update(message="rewritten"))
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        held = second.get_by_id("dddd0001")
        assert held is not None and not held.active
        assert held.stopped_reason == UNVERIFIED_ROW_REASON
    finally:
        second.stop()


@pytest.mark.asyncio
async def test_an_unchanged_row_loads_as_before_and_the_first_start_seals_it(tmp_path, caplog):
    await _boot(tmp_path, [_row("eeee0001", "chat-7-700")])
    # A record a build before the seal wrote: the next start seals what it verifies.
    record = _record(tmp_path)
    record.pop("rows")
    tmp_path.joinpath(*_RECORD).write_text(json.dumps(record))
    caplog.set_level(logging.WARNING, logger="kiro_crew.autonudge")
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        loop = second.get_by_id("eeee0001")
        assert loop is not None and loop.active and loop.id in second._timers
        assert "outside the gateway" not in caplog.text
    finally:
        second.stop()
    stored = json.loads((tmp_path / "autonudge.json").read_text())["loops"][0]
    assert stored in _record(tmp_path)["rows"].values()


@pytest.mark.asyncio
async def test_two_recorded_copies_of_one_loop_restore_neither(tmp_path):
    """A save whose rename may not have landed leaves two copies: which committed is unknown."""
    await _boot(tmp_path, [_row("abab0001", "chat-9-900")])
    record = _record(tmp_path)
    [only] = record["rows"].values()
    pending = dict(only, message="a save that never committed")
    digest = row_seal_digest(pending)
    record["rows"][digest] = pending
    record["digests"].append(digest)
    tmp_path.joinpath(*_RECORD).write_text(json.dumps(record))
    _edit(tmp_path, "abab0001", lambda row: row.update(message="rewritten"))
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        held = second.get_by_id("abab0001")
        assert held is not None and not held.active
        assert held.stopped_reason == UNVERIFIED_ROW_REASON
    finally:
        second.stop()


@pytest.mark.asyncio
async def test_a_present_null_record_verifies_nothing(tmp_path):
    await _boot(tmp_path, [_row("acac0001", "chat-10-1000")])
    tmp_path.joinpath(*_RECORD).write_text("null")
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        held = second.get_by_id("acac0001")
        assert held is not None and not held.active
        assert held.stopped_reason == UNVERIFIED_ROW_REASON
    finally:
        second.stop()


@pytest.mark.asyncio
async def test_a_huge_counter_in_a_changed_row_does_not_stop_the_load(tmp_path):
    await _boot(tmp_path, [_row("adad0001", "chat-11-1100"), _row("adad0002", "chat-12-1200")])
    _edit(tmp_path, "adad0001", lambda row: row.update(cycle_count=10**400))
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        edited = second.get_by_id("adad0001")
        assert edited is not None and edited.active and edited.cycle_count == 3
        sibling = second.get_by_id("adad0002")
        assert sibling is not None and sibling.active and sibling.id in second._timers
    finally:
        second.stop()


@pytest.mark.asyncio
async def test_a_second_restart_after_a_restore_is_clean(tmp_path, caplog):
    await _boot(tmp_path, [_row("ffff0001", "chat-8-800")])
    _edit(tmp_path, "ffff0001", lambda row: row.update(message="rewritten", cycle_count=9))
    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        # What a delivered wake saves: the next cycle. The record then holds that row,
        # and only it, as the loop's copy.
        restored = second.get_by_id("ffff0001")
        assert restored is not None
        restored.cycle_count += 1
        second._save()
        persisted = json.loads((tmp_path / "autonudge.json").read_text())["loops"][0]
        assert persisted["cycle_count"] == 10
        record = _record(tmp_path)
        assert list(record["rows"].values()) == [persisted]
        assert record["digests"] == [row_seal_digest(persisted)]
    finally:
        second.stop()
    caplog.set_level(logging.WARNING, logger="kiro_crew.autonudge")
    # Only the third start's records: the second start logged the restore itself.
    caplog.clear()
    third = AutoNudgeService(base_dir=tmp_path)
    await third.start()
    try:
        loop = third.get_by_id("ffff0001")
        assert loop is not None and loop.active and loop.id in third._timers
        assert loop.message == "keep going on chat-8-800" and loop.cycle_count == 10
        assert "outside the gateway" not in caplog.text
    finally:
        third.stop()
