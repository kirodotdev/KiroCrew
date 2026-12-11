"""A first turn that is reserved but not yet dispatched reads as running.

``_api_chat_send`` appends the user row, awaits the automatic Slack link and
only then publishes ``slot.task``. Across that await the slot holds
``_turn_admission_reserved``, which ``_ChatSlot.running`` counts: a push in
that window must not summarise the trailing user row as a turn a restart cut
off, or the sidebar row reads "Turn interrupted · Resume" and the interrupted
sessions banner shows until the task starts.

These tests pin the projection to the same in-flight rule ``_ChatSlot.running``
uses: a reserved turn reads as running and never as interrupted; a trailing
user row with no task and no reservation (the restart shape) reads as
interrupted; a running task and a linked channel turn read as they always have.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_app, _make_state

import kiro_crew
from kiro_crew.dashboard import chat_resume_all
from kiro_crew.dashboard.slot_projection import turn_in_flight
from kiro_crew.dashboard.state import SlotOrigin, _ChatSlot
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

CHANNEL_KEY = "slack:1792530008.294939"


def _slot_with_trailing_user_row() -> _ChatSlot:
    slot = _ChatSlot("test-slot")
    slot.append("user", "first message", "msg msg-u")
    slot._turn_generation = 3
    return slot


def test_a_reserved_first_turn_reads_running_not_interrupted() -> None:
    slot = _slot_with_trailing_user_row()
    slot._turn_admission_reserved = True
    assert slot.running and not slot.turn_running

    row = slot.to_dict()

    assert row["running"] is True
    assert row["interrupted"] is False
    assert row["interrupted_stale"] is False
    assert row["waiting_for_input"] is False


def test_a_reserved_turn_names_no_turn_and_no_run_fields_yet() -> None:
    """The generation is bumped only when ``slot.task`` lands, so naming the
    previous turn beside ``running: true`` would read to the open pane as a
    stale row (the linked-turn rule). No task has stamped the run or pinned a
    project either, so those fields stay null, as for a linked turn."""
    slot = _slot_with_trailing_user_row()
    slot._turn_admission_reserved = True

    row = slot.to_dict()

    assert "turn" not in row and "turn_gen" not in row and "turn_lineage" not in row
    assert row["turn_lineage_pending"] is True
    assert row["turn_lineage_pending_gen"]
    assert row["turn_lineage_pending_turn"] == 4
    assert row["run_started_ts"] is None
    assert row["turn_project"] is None
    assert row["wake_starting"] is False


def test_the_restart_shape_still_reads_interrupted() -> None:
    """No task, no reservation, a trailing user row: a turn a restart cut off."""
    slot = _slot_with_trailing_user_row()

    row = slot.to_dict()

    assert row["running"] is False
    assert row["interrupted"] is True
    assert row["turn"] == 3 and row["turn_gen"]
    assert row["turn_lineage"] == 3
    assert "turn_lineage_pending" not in row


def test_the_row_flips_to_interrupted_once_the_reservation_is_dropped_without_a_task() -> None:
    slot = _slot_with_trailing_user_row()
    slot._turn_admission_reserved = True
    assert slot.to_dict()["interrupted"] is False

    slot._turn_admission_reserved = False

    assert slot.to_dict()["interrupted"] is True


def test_a_running_task_reads_as_before() -> None:
    slot = _slot_with_trailing_user_row()
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    slot._turn_in_flight_generation = slot._turn_generation

    row = slot.to_dict()

    assert row["running"] is True
    assert row["interrupted"] is False
    assert row["turn"] == 4 and row["turn_gen"]
    assert row["turn_lineage"] == 4
    assert "turn_lineage_pending" not in row
    assert row["run_started_ts"] is not None


def test_a_validation_task_does_not_publish_a_visible_turn_lineage() -> None:
    """The app SDK reserves an idle slot by assigning its validation task, then
    replaces it with the real turn. Both assignments bump the raw fencing
    generation, but only the admitted model turn is a visible turn boundary."""
    slot = _slot_with_trailing_user_row()
    reservation = MagicMock()
    reservation.done.return_value = False
    slot.task = reservation

    reserved = slot.to_dict()

    assert reserved["turn"] == 4 and reserved["turn_gen"]
    assert "turn_lineage" not in reserved
    assert reserved["turn_lineage_pending"] is True
    assert reserved["turn_lineage_pending_gen"] == reserved["turn_gen"]
    assert reserved["turn_lineage_pending_turn"] == 4

    slot._turn_in_flight_generation = slot._turn_generation

    admitted = slot.to_dict()
    assert admitted["turn_lineage"] == 4
    assert "turn_lineage_pending" not in admitted


def test_projection_keeps_raw_turn_fencing_separate_from_visible_lineage() -> None:
    slot = _slot_with_trailing_user_row()
    slot._turn_generation = 8
    slot._turn_lineage = (8, 6)

    row = slot.to_dict()

    assert row["turn"] == 8
    assert row["turn_lineage"] == 6


def test_an_own_recovery_publishes_its_raw_generation_as_the_pending_floor() -> None:
    """A recovery task advances raw fencing while retaining its predecessor's
    visible lineage. The pending lower bound must therefore stay above that
    lineage so the client does not mistake recovery for a new visible turn."""
    slot = _slot_with_trailing_user_row()
    slot._turn_generation = 7
    slot._turn_lineage = (7, 6)
    recovery = MagicMock()
    recovery.done.return_value = False
    slot.task = recovery
    slot._turn_lineage = (slot._turn_generation, 6)

    row = slot.to_dict()

    assert row["turn"] == 8
    assert row["turn_lineage_pending"] is True
    assert row["turn_lineage_pending_gen"] == row["turn_gen"]
    assert row["turn_lineage_pending_turn"] == 8
    assert "turn_lineage" not in row

    slot._turn_in_flight_generation = slot._turn_generation
    admitted = slot.to_dict()
    assert admitted["turn_lineage"] == 6
    assert "turn_lineage_pending" not in admitted


def test_a_linked_channel_turn_reads_as_before() -> None:
    slot = _slot_with_trailing_user_row()
    slot.linked_session_key = CHANNEL_KEY
    slot._linked_session_busy = lambda key: key == CHANNEL_KEY

    row = slot.to_dict()

    assert slot.linked_turn_running is True
    assert row["running"] is True
    assert row["interrupted"] is False
    assert "turn" not in row and "turn_gen" not in row and "turn_lineage" not in row
    assert row["turn_lineage_pending"] is True
    assert "turn_lineage_pending_gen" not in row
    assert "turn_lineage_pending_turn" not in row


def test_turn_in_flight_is_the_slots_own_running_rule_or_the_linked_lease() -> None:
    slot = _ChatSlot("test-slot")
    assert turn_in_flight(slot) is False

    slot._turn_admission_reserved = True
    assert turn_in_flight(slot) is True
    slot._turn_admission_reserved = False

    slot.linked_session_key = CHANNEL_KEY
    slot._linked_session_busy = lambda key: True
    assert turn_in_flight(slot) is True


def test_the_bulk_resume_leaves_a_reserved_slot_out_as_the_sidebar_does(tmp_path: Any) -> None:
    """The banner's count and its press read the same in-flight rule as the
    row: a reserved slot is not interrupted, so it is not a candidate either."""
    state = _make_state(tmp_path)
    reserved = state.get_or_create_slot("reserved")
    reserved.append("user", "first message", "msg msg-u")
    reserved._turn_admission_reserved = True
    cut_short = state.get_or_create_slot("cut-short")
    cut_short.append("user", "earlier ask", "msg msg-u")

    picked = [name for name, _ in chat_resume_all.collect_interrupted_idle(state)]

    assert picked == ["cut-short"]


@pytest.mark.asyncio
async def test_a_push_inside_the_send_hold_reads_running_and_a_stop_there_publishes_idle(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real window: ``_api_chat_send`` has appended the user row and waits
    on the automatic link. A slots frame taken there reads the row as running,
    not interrupted. A Stop pressed in the hold ends the turn with no task, and
    the send's exit still publishes the slot the dropped reservation leaves, so
    the last frame does not keep the hold's ``running``."""
    from aiohttp.test_utils import TestClient, TestServer

    state = _make_state(tmp_path)
    state.get_or_create_slot("s1", origin=SlotOrigin.USER)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._maybe_auto_title", AsyncMock())
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", AsyncMock())
    state.sessions.stop_turn = AsyncMock(return_value="idle")
    frames: list[tuple[bool, bool, bool]] = []

    def _push(**_kw: Any) -> None:
        slot = state.get_slot("s1")
        row = slot.to_dict()
        frames.append((row["running"], row["interrupted"], slot._turn_admission_reserved))

    monkeypatch.setattr(state, "push_slots_update", _push)
    holding = asyncio.Event()
    release = asyncio.Event()
    in_hold: dict[str, Any] = {}

    async def _hold(_st: Any, sl: Any) -> bool:
        in_hold.update(sl.to_dict())
        holding.set()
        await release.wait()
        return False

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.maybe_auto_link_slack", _hold)
    async with TestClient(TestServer(_make_app(state))) as client:
        send = asyncio.create_task(
            client.post("/api/chat?ws=1", json={"message": "hello", "slot": "s1"})
        )
        try:
            await asyncio.wait_for(holding.wait(), FALLBACK_TIMEOUT_SECS)
            stop = await client.post("/api/chat/slots/s1/stop")
            assert stop.status == 200
        finally:
            release.set()
        body = await (await asyncio.wait_for(send, FALLBACK_TIMEOUT_SECS)).json()

    assert body["stopped"] is True
    assert in_hold["running"] is True and in_hold["interrupted"] is False
    assert "turn" not in in_hold
    slot = state.get_slot("s1")
    assert slot.task is None and slot._turn_admission_reserved is False
    assert frames, "the send and the Stop publish frames"
    assert frames[-1] == (False, False, False)


def test_every_reservation_clear_publishes_a_slots_frame() -> None:
    """The slot list reads a reservation as running, so the code that drops one
    publishes the slot it leaves: a send refused or stopped inside its window,
    or a queue drain that started nothing, has no task to push the idle row.
    Every ``_turn_admission_reserved`` clear in the package (the slot's own
    initializer aside) is followed by a ``push_slots_update()`` in the same
    ``finally``."""
    root = Path(kiro_crew.__file__).parent
    clear = re.compile(r"(?<!self\.)_turn_admission_reserved = (False|_prior_reserved)\b")
    unpublished: list[str] = []
    for path in sorted(root.rglob("*.py")):
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if not clear.search(line):
                continue
            depth = len(line) - len(line.lstrip())
            # The rest of the enclosing ``finally`` block: the lines after the
            # clear indented deeper than that ``finally:``. A push after the
            # block (``if started:``) is not one, because a drain that started
            # nothing skips it.
            boundary = next(
                (
                    len(earlier) - len(earlier.lstrip())
                    for earlier in reversed(lines[:index])
                    if earlier.strip() == "finally:"
                    and len(earlier) - len(earlier.lstrip()) < depth
                ),
                depth - 1,
            )
            block = []
            for later in lines[index + 1 :]:
                if later.strip() and len(later) - len(later.lstrip()) <= boundary:
                    break
                block.append(later)
            if "push_slots_update()" not in "\n".join(block):
                unpublished.append(f"{path.relative_to(root)}:{index + 1}")
    assert unpublished == [], unpublished
