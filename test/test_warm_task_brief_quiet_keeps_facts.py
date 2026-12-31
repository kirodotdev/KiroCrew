"""A quiet line between two welcomes must not make the next return repeat the welcome.

The spec (session.md, "Return-triggered warm task brief"): the result row stores
``facts_digest``; "when it equals the newest delivered welcome's and the thread
said nothing since the away anchor, the quiet line posts instead of the full
welcome". A quiet return in between (nothing in the ledger changed) posts the
quiet line; the next return, after a worker ``progress`` report that changes
nothing the welcome says, must post the quiet line again, not the same welcome.

Drives the real snapshot read, the real work-ledger store (isolated home) and the
real welcome renderer; counts the full welcomes posted. No clock waits.
"""

from __future__ import annotations

import time

import pytest
from test_warm_task_brief import _DurableSlot, _focus, _iso, _Log, _State

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import warm_task_brief, warm_task_brief_facts

THREAD = "thread-x"
HOUR = 3600.0


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


def _results(slot) -> list[dict]:
    return [
        row for row in slot.rows if (row.get("meta") or {}).get("kind") == "warm_task_brief_result"
    ]


def _an_hour_passes(log: _Log, state: _State) -> None:
    """Every stored row moves an hour into the past and the owner leaves for 45 minutes."""
    for row in log.rows:
        if row.get("ts"):
            row["ts"] = _iso(warm_task_brief._row_epoch(row["ts"]) - HOUR)
    state._warm_task_brief_last_seen[THREAD] = time.time() - 45 * 60
    state._warm_task_brief_not_before.clear()


async def _return(state: _State) -> None:
    """The owner looks away (a null focus frame), then comes back to the thread."""
    await _focus(state, 1, None)
    state._warm_task_brief_last_seen[THREAD] = time.time() - 45 * 60
    await _focus(state, 1, THREAD)


@pytest.mark.asyncio
async def test_a_quiet_return_between_two_returns_does_not_repeat_the_welcome(monkeypatch):
    monkeypatch.setattr(warm_task_brief, "_IDLE_POLL_SECS", 0)
    # A Bot thread with one dispatched item whose worker reports progress.
    wl.ensure_conductor(THREAD, goal="Ship the widget")
    item_id = wl.apply_conductor_action(
        THREAD, "create", title="Port the gate", acceptance={"kind": "human_approval"}
    )["item"].item_id
    wl.apply_conductor_action(THREAD, "bind", item_id=item_id, worker_session_key="worker-1")
    wl.apply_worker_report(THREAD, item_id, status="progress", summary="Reproduced the bug")

    log = _Log(
        [
            {"role": "user", "content": "Ship the widget", "ts": _iso(time.time() - 2 * HOUR)},
            {"role": "assistant", "content": "On it.", "ts": _iso(time.time() - 2 * HOUR + 60)},
        ]
    )
    state = _State()
    state.conversation_log = log
    slot = _DurableSlot(THREAD)
    slot.rows = slot.messages = log.rows
    state.slots[slot.key] = slot

    # Return 1: the full welcome.
    state._warm_task_brief_last_seen[THREAD] = time.time() - 45 * 60
    await _focus(state, 1, THREAD)
    first = _results(slot)
    assert len(first) == 1 and first[0]["content"].startswith("**Goal**")

    # The owner reads one more reply on screen, then leaves. Return 2, an hour
    # later: the ledger is as the welcome left it and nothing was said since the
    # owner left, so the quiet line.
    log.rows.append({"role": "assistant", "content": "Still on it.", "ts": _iso(time.time())})
    _an_hour_passes(log, state)
    await _return(state)
    second = _results(slot)
    assert len(second) == 2
    quiet = warm_task_brief._QUIET_TEXT["en"].split("{at}")[0]
    assert second[1]["content"].startswith(quiet)

    # Return 3, an hour later: the worker sent one more progress report (a ledger
    # write; progress wakes nobody, so the thread said nothing). Nothing the welcome
    # says changed: it is the same welcome as return 1.
    _an_hour_passes(log, state)
    wl.apply_worker_report(THREAD, item_id, status="progress", summary="Wrote the fix")
    await _return(state)
    third = _results(slot)
    assert len(third) == 3
    full_welcomes = [row for row in third if row["content"].startswith("**Goal**")]
    # The facts are the ones the first welcome stated, so no second full welcome.
    assert len(full_welcomes) == 1, f"{len(full_welcomes)} full welcomes posted"
    assert third[2]["content"].startswith(quiet)


_KIND, _MISS = "warm_task_brief_result", "grounding_miss"


def _row(digest: str = "", miss: bool = False) -> dict:
    meta: dict = {"kind": _KIND}
    if digest:
        meta["facts_digest"] = digest
    if miss:
        meta[_MISS] = True
    return {"role": "assistant", "content": "x", "meta": meta}


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], ""),
        ([_row("D")], "D"),
        ([_row("D"), _row()], "D"),
        ([_row("D"), _row(), _row()], "D"),
        ([_row("D"), _row("E")], "E"),
        ([_row("D"), _row(miss=True)], ""),
        ([_row("D"), _row(miss=True), _row()], ""),
        ([_row("D", miss=True)], ""),
        ([_row(), _row()], ""),
    ],
)
def test_the_walk_skips_quiet_rows_and_stops_at_a_grounding_miss(rows, expected):
    assert warm_task_brief_facts.previous_facts_digest(rows, _KIND, _MISS) == expected
