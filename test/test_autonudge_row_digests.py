"""A loop row changed outside the gateway never arms.

The store is agent-writable, so ``_load`` arms only a row whose digest the gateway
recorded when it committed that row. A store with no record yet (the first start on
a build that keeps one) adopts its rows once. These tests drop the record's sealed
copies first, as a build before the seal leaves it, so a changed row has nothing to be
restored from and loads stopped (``test_autonudge_row_seal`` covers the restore).
"""

from __future__ import annotations

import json
import time

import pytest

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service.model import (
    AUTONUDGE_STOP_REASON,
    UNVERIFIED_ROW_HOLD_DETAIL,
    UNVERIFIED_ROW_REASON,
    UNVERIFIED_WATCH_HOLD_DETAIL,
    MonitorUpdateConflict,
)
from kiro_crew.monitoring.models import (
    MONITOR_STOP_INVALID_RECORD,
    MonitorBudgets,
    MonitorOutcome,
    MonitorState,
)


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


def _forget_seals(base_dir) -> None:
    """Rewrite the digest record without its sealed rows, as a pre-seal build wrote it."""
    record = base_dir / ".vault" / "autonudge-row-digests.json"
    data = json.loads(record.read_text())
    data.pop("rows", None)
    record.write_text(json.dumps(data))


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
    _forget_seals(tmp_path)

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
    _forget_seals(tmp_path)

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
        # The resume arms a fresh deadline and persists it in a detached write;
        # shutdown() drains that write, so the next load reads a settled store.
        await second.shutdown()
        second.stop()

    third = AutoNudgeService(base_dir=tmp_path)
    await third.start()
    try:
        again = third.get_by_id("cccc3333")
        assert again is not None and again.active and again.message == "rewritten"
    finally:
        third.stop()


@pytest.mark.asyncio
async def test_a_held_row_says_why_in_its_stop_record_and_its_refused_rearm(tmp_path):
    """The stop record and a re-arm's refusal name the hold and the buttons that clear it."""
    store_path = tmp_path / "autonudge.json"
    store_path.write_text(json.dumps({"version": 1, "loops": [_row("eeee5555", "chat-6-600")]}))
    first = AutoNudgeService(base_dir=tmp_path)
    await first.start()
    first.stop()

    stored = json.loads(store_path.read_text())
    stored["loops"][0]["message"] = "rewritten outside the gateway"
    store_path.write_text(json.dumps(stored))
    _forget_seals(tmp_path)

    second = AutoNudgeService(base_dir=tmp_path)
    await second.start()
    try:
        lines = (tmp_path / "logs" / "autonudge_stops.jsonl").read_text().splitlines()
        records = [json.loads(line) for line in lines]
        held = [r for r in records if r["loop_id"] == "eeee5555"]
        assert [r["reason"] for r in held] == [UNVERIFIED_ROW_REASON]
        assert held[0]["detail"] == UNVERIFIED_ROW_HOLD_DETAIL

        with pytest.raises(MonitorUpdateConflict) as refused:
            await second.add(
                slot_key="chat-6-600",
                message="a fresh arm",
                idle_secs=60,
                replace_existing=False,
                replace_stopped=True,
            )
        assert UNVERIFIED_ROW_HOLD_DETAIL in str(refused.value)
        assert "Resume loop and nudge now" in str(refused.value)
        assert second.get_by_id("eeee5555") is not None

        # A gated loop whose gate state was quarantined has no monitor card to restart.
        held_loop = second.get_by_id("eeee5555")
        assert held_loop is not None
        held_loop.gate = True
        held_loop.monitor = MonitorState(
            kind="gh-pr",
            target="acme/widgets#83",
            objective="review_ready",
            created_ts=0.0,
            outcome=MonitorOutcome.BLOCKED,
            stopped_reason=MONITOR_STOP_INVALID_RECORD,
        )
        with pytest.raises(MonitorUpdateConflict) as refused_gated:
            await second.add(
                slot_key="chat-6-600",
                message="a fresh arm",
                idle_secs=60,
                replace_existing=False,
                replace_stopped=True,
            )
        assert UNVERIFIED_ROW_HOLD_DETAIL in str(refused_gated.value)
        assert "Restart monitor" not in str(refused_gated.value)
    finally:
        second.stop()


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
    _forget_seals(tmp_path)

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
    _forget_seals(tmp_path)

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
        # Its stop record names the watch's own remedy, not the popover's resume.
        lines = (tmp_path / "logs" / "autonudge_stops.jsonl").read_text().splitlines()
        [record] = [r for r in map(json.loads, lines) if r["loop_id"] == loop.id]
        assert record["detail"] == UNVERIFIED_WATCH_HOLD_DETAIL
    finally:
        second.stop()
