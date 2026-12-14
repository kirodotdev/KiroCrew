"""The preparing caption names as many tasks as the welcome is about to read.

session.md ("Return-triggered warm task brief"): the caption is built "from what
the welcome is about to read: the non-zero counts of ... its work items (open
ones, plus any that closed while the owner was away)". The count must not be cut
by a character budget left over from the retired prompt: a board with 20 open
items, each with a worker's report, is "20 tasks", and the welcome lists 20. An
item that closed while the owner was away is counted too, though the welcome
lists only open items; one that closed before they left is not.

Drives the real return path (`_prepare_warm_task_brief`), the real work-ledger
store under an isolated home and the real welcome renderer. Counts the tasks the
caption names and the items the posted welcome lists. No clock waits.
"""

from __future__ import annotations

import re
import time

import pytest
from test_warm_task_brief import _DurableSlot, _focus, _iso, _Log, _State

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import warm_task_brief, warm_task_brief_inputs

THREAD = "thread-x"
# A worker's report and the conductor's decision, both a few sentences long.
# Under the store's 500-character report cap.
SUMMARY = ("Rebased onto main, reran the flaky suite twice and pushed the fix. " * 7).strip()
DECISION = ("Keep going; open the PR once the suite is green on both runners. " * 5).strip()


class _CaptionState(_State):
    def __init__(self) -> None:
        super().__init__()
        self.captions: list[str] = []

    def push_slots_update(self) -> None:
        super().push_slots_update()
        for slot in self.slots.values():
            for text, _language in getattr(slot, "_preparing_texts", None) or []:
                self.captions.append(text)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


def _board(open_items: int) -> None:
    wl.ensure_conductor(THREAD, goal="Ship the widget")
    for n in range(open_items):
        item_id = wl.apply_conductor_action(
            THREAD, "create", title=f"Task {n + 1}", acceptance={"kind": "human_approval"}
        )["item"].item_id
        wl.apply_conductor_action(THREAD, "bind", item_id=item_id, worker_session_key=f"w-{n}")
        wl.apply_worker_report(THREAD, item_id, status="progress", summary=SUMMARY)
        wl.apply_conductor_action(THREAD, "decide", item_id=item_id, decision=DECISION)


@pytest.mark.asyncio
@pytest.mark.parametrize("open_items", [5, 12, 20, 32])
async def test_the_caption_counts_every_open_task_the_welcome_lists(monkeypatch, open_items):
    monkeypatch.setattr(warm_task_brief, "_IDLE_POLL_SECS", 0)
    _board(open_items)
    log = _Log(
        [
            {"role": "user", "content": "Ship the widget", "ts": _iso(time.time() - 7200)},
            {"role": "assistant", "content": "On it.", "ts": _iso(time.time() - 7100)},
        ]
    )
    state = _CaptionState()
    state.conversation_log = log
    slot = _DurableSlot(THREAD)
    slot.rows = slot.messages = log.rows
    state.slots[slot.key] = slot
    state._warm_task_brief_last_seen[THREAD] = time.time() - 45 * 60

    await _focus(state, 1, THREAD)

    posted = [r for r in slot.rows if (r.get("meta") or {}).get("kind") == "warm_task_brief_result"]
    assert len(posted) == 1
    listed = len(re.findall(r"^- Task \d+ ", posted[0]["content"], re.M))
    assert listed == open_items
    counts = [int(m) for c in state.captions for m in re.findall(r"(\d+) tasks?\b", c)]
    assert counts, state.captions
    assert counts[0] == open_items, f"caption says {counts[0]} tasks, the welcome lists {listed}"


def test_the_count_adds_only_items_that_closed_while_the_owner_was_away():
    anchor = 1_800_000_000.0
    items = [
        {"state": "open"},
        {"state": "open", "last_report_at": _iso(anchor - 600)},
        {"state": "accepted", "closed_at": _iso(anchor + 60)},
        {"state": "accepted", "closed_at": _iso(anchor - 60)},
    ]
    terminal = warm_task_brief.work_item_is_terminal
    assert warm_task_brief_inputs.task_count(items, anchor, terminal) == 3
