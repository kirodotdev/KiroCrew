"""A cron tab minted again replays its transcript rows unchanged.

A closed ``cron-<id>`` tab is minted again by the job's next run and filled from
the ``cron:<id>`` transcript by ``cron_inject.hydrate_slot_from_history``. The
tab's next save writes that window back over the transcript, so anything the
replay changes becomes permanent on disk:

- a row replayed without its own ``ts`` is stamped with the reopen's time;
- a row whose text repeats an earlier replayed row (a second "yes") is left out
  of the window, and the save keeps it only ahead of the window, out of order.

Driven through the real mint (``ensure_cron_slot``), the real result injection
and the real slot save on a real ``ConversationLog``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.cron import CronJob
from kiro_crew.dashboard import cron_inject
from kiro_crew.dashboard.chat_persistence_parts.save_transaction import save_slot_off_loop

_JOB_ID = "daily-digest"
_KEY = f"cron:{_JOB_ID}"


@pytest.fixture()
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    st = _make_state(tmp_path)
    st.push_slots_update = lambda: None  # type: ignore[method-assign]
    # The tab's workspace comes from the agent config, which is not under test.
    monkeypatch.setattr(cron_inject, "cron_tab_workspace", lambda job: "")
    return st


def _row_ts(i: int) -> str:
    # One row per minute on a fixed past day: no row can share the reopen's time.
    return f"2026-11-02T{i // 60:02d}:{i % 60:02d}:00.000000+00:00"


def _seed_closed_transcript(st: Any, rows: list[tuple[str, str]]) -> None:
    lines = [json.dumps({"_type": "metadata", "created_at": "2026-11-02T00:00:00", "closed": True})]
    lines += [
        json.dumps({"role": role, "content": text, "ts": _row_ts(i)})
        for i, (role, text) in enumerate(rows)
    ]
    path = st.conversation_log._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def _next_run_reopens_and_saves(st: Any) -> Any:
    job = CronJob(id=_JOB_ID, name="daily digest", message="summarize the day")
    await cron_inject.ensure_cron_slot(st, job)
    job.set_run_result("Today's digest is ready.")
    history = await cron_inject.prefetch_cron_history(st, _JOB_ID)
    cron_inject.inject_cron_result_to_dashboard(st, job, job.last_result, history=history)
    slot = st.get_slot(f"cron-{_JOB_ID}")
    assert await save_slot_off_loop(st, slot, force=True, best_effort=False)
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [4, 50, 75])
async def test_reopen_keeps_each_rows_own_time(state: Any, count: int) -> None:
    rows = [("user" if i % 2 == 0 else "assistant", f"row {i}") for i in range(count)]
    _seed_closed_transcript(state, rows)

    slot = await _next_run_reopens_and_saves(state)

    want = {text: _row_ts(i) for i, (_role, text) in enumerate(rows)}
    shown = [m for m in slot.messages if m.get("content") in want]
    assert shown, "the reopened tab replayed none of the transcript"
    retimed_in_tab = [m["content"] for m in shown if m.get("ts") != want[m["content"]]]
    on_disk = state.conversation_log.read_messages(_KEY)
    retimed_on_disk = [
        m["content"]
        for m in on_disk
        if m.get("content") in want and m.get("ts") != want[m["content"]]
    ]
    assert not retimed_in_tab, f"{len(retimed_in_tab)} tab rows show the reopen's time"
    assert not retimed_on_disk, f"the save re-timed {len(retimed_on_disk)} of {count} rows on disk"


@pytest.mark.asyncio
async def test_reopen_keeps_a_repeated_reply_in_order(state: Any) -> None:
    rows = [
        ("user", "deploy the fix"),
        ("assistant", "Deploy failed. Try again?"),
        ("user", "yes"),
        ("assistant", "Failed again. One more try?"),
        ("user", "yes"),
        ("assistant", "Deployed."),
    ]
    _seed_closed_transcript(state, rows)

    slot = await _next_run_reopens_and_saves(state)

    expected = [text for _role, text in rows]
    on_disk = [m["content"] for m in state.conversation_log.read_messages(_KEY)]
    assert on_disk[: len(rows)] == expected, f"the save reordered the transcript: {on_disk}"
    assert [m["content"] for m in slot.messages][: len(rows)] == expected


def test_reused_slot_does_not_replay_rows_it_already_holds(tmp_path: Any) -> None:
    st = _make_state(tmp_path)
    slot = st.get_or_create_slot(name=f"cron-{_JOB_ID}")
    slot.append("assistant", "already here", "msg msg-a", broadcast=False)

    cron_inject.hydrate_slot_from_history(
        slot,
        [
            {"role": "assistant", "content": "already here", "ts": _row_ts(0)},
            {"role": "user", "content": "new", "ts": _row_ts(1)},
        ],
    )

    assert [m["content"] for m in slot.messages] == ["already here", "new"]
