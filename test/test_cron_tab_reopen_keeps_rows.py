"""A cron tab minted again keeps its rows as the transcript holds them.

When a person closes a job's ``cron-<id>`` tab, the next run (or Open in chat)
mints it again and hydrates it from the ``cron:<id>`` transcript
(``cron_inject.hydrate_slot_from_history``). The tab's next save re-serializes that
window over the transcript, so whatever the hydration changed is written to disk:

- each row must keep its own ``ts``: a row replayed without it takes the moment of
  the reopen, and the save then gives every one of the newest 50 messages that
  time, in the tab and in the transcript;
- a row whose text repeats an earlier one (a second "yes", a second "Done.") must
  stay in the window: dropped there, the save keeps it only as a line the window
  does not hold, ahead of the window, so the conversation is reordered on disk.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.cron import CronJob
from kiro_crew.dashboard import cron_inject
from kiro_crew.dashboard.chat_persistence_parts.save_transaction import save_slot_off_loop
from kiro_crew.history import _safe_key

JOB_ID = "report1"
KEY = f"cron:{JOB_ID}"


@pytest.fixture()
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    st = _make_state(tmp_path)
    st.push_slots_update = lambda: None  # type: ignore[method-assign]
    # The tab's workspace is resolved from the agent config, which is not under test.
    monkeypatch.setattr(cron_inject, "cron_tab_workspace", lambda job: "")
    monkeypatch.setattr("kiro_crew.history._sessions_dir", lambda: tmp_path)
    return st


def _ts(i: int) -> str:
    return f"2026-11-01T09:{i // 60:02d}:{i % 60:02d}.000000+00:00"


def _write_closed_transcript(tmp_path: Any, rows: list[tuple[str, str]]) -> None:
    lines = [json.dumps({"_type": "metadata", "created_at": "2026-11-01T09:00:00", "closed": True})]
    lines += [
        json.dumps({"role": role, "content": content, "ts": _ts(i)})
        for i, (role, content) in enumerate(rows)
    ]
    (tmp_path / f"{_safe_key(KEY)}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


async def _reopen_by_next_run(state: Any) -> Any:
    """The next run mints the closed tab, lands its pair, and the tab is saved."""
    job = CronJob(id=JOB_ID, name="queue report", message="report the queue depth")
    await cron_inject.ensure_cron_slot(state, job)
    job.set_run_result("The queue is at 42 items.")
    cron_inject.inject_cron_result_to_dashboard(
        state, job, job.last_result, history=await cron_inject.prefetch_cron_history(state, JOB_ID)
    )
    slot = state.get_slot(f"cron-{JOB_ID}")
    assert await save_slot_off_loop(state, slot, force=True, best_effort=False)
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [6, 50, 120])
async def test_reopen_keeps_every_rows_time(state: Any, tmp_path: Any, count: int) -> None:
    rows = [("user" if i % 2 == 0 else "assistant", f"message {i}") for i in range(count)]
    _write_closed_transcript(tmp_path, rows)

    slot = await _reopen_by_next_run(state)

    stamped = {m["content"]: m.get("ts") for m in slot.messages}
    retimed_live = sum(1 for i, (_r, c) in enumerate(rows) if c in stamped and stamped[c] != _ts(i))
    on_disk = {m["content"]: m.get("ts") for m in state.conversation_log.read_messages(KEY)}
    retimed_disk = sum(1 for i, (_r, c) in enumerate(rows) if on_disk.get(c) != _ts(i))
    assert (retimed_live, retimed_disk) == (0, 0), (
        f"{retimed_live} rows in the tab show the reopen's time; "
        f"the save re-timed {retimed_disk} of {count} rows in the transcript"
    )


@pytest.mark.asyncio
async def test_reopen_keeps_a_repeated_message_in_its_place(state: Any, tmp_path: Any) -> None:
    rows = [
        ("user", "check the build"),
        ("assistant", "It failed. Retry?"),
        ("user", "yes"),
        ("assistant", "Retried; it failed again. Retry once more?"),
        ("user", "yes"),
        ("assistant", "Passed."),
    ]
    _write_closed_transcript(tmp_path, rows)

    slot = await _reopen_by_next_run(state)

    on_disk = [m["content"] for m in state.conversation_log.read_messages(KEY)][: len(rows)]
    assert on_disk == [c for _r, c in rows], f"the save reordered the transcript: {on_disk}"
    shown = [m["content"] for m in slot.messages][: len(rows)]
    assert shown == [c for _r, c in rows], "the tab dropped the repeated message"
