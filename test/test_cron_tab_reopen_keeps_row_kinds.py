"""A cron tab minted again keeps each row's Stop card and Regenerate replies.

A closed ``cron-<id>`` tab (closed by the person, by the idle sweep, or left out
of a restart's tab budget) is minted again by the job's next run and filled from
the ``cron:<id>`` transcript by ``cron_inject.hydrate_slot_from_history``. The
tab's next save writes that window back over the transcript, so anything the
replay drops is dropped on disk for good:

- a Stop card is a ``system`` row whose JSON ``cls`` is its only carrier of
  ``kind: stop_event``; replayed as ``msg msg-u`` it does not render as a stop card;
- the replies Regenerate kept on a row (``variants``, ``variant_idx``) are erased.

The sibling restore (``slot_builders._load_rehydrated_window``) keeps both.
Rows a reopen should leave as they were (a plain prompt, result and follow-up
without a stored class) are checked too. Driven through the real mint
(``ensure_cron_slot``), the real result injection and the real slot save on a
real ``ConversationLog``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.cron import CronJob
from kiro_crew.dashboard import cron_inject
from kiro_crew.dashboard.chat_persistence_parts.save_transaction import save_slot_off_loop
from kiro_crew.dashboard.chat_utils_display import _prepare_messages
from kiro_crew.dashboard.state_parts.transcript_rows import is_stop_event_row

_JOB_ID = "daily-digest"
_KEY = f"cron:{_JOB_ID}"
_TAB = f"cron-{_JOB_ID}"
_STOP = json.dumps(
    {"kind": "stop_event", "id": "stop-1", "state": "stopped", "outcome": None, "ts_start": 1.0}
)


@pytest.fixture()
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    st = _make_state(tmp_path)
    st.push_slots_update = lambda: None  # type: ignore[method-assign]
    # The tab's workspace comes from the agent config, which is not under test.
    monkeypatch.setattr(cron_inject, "cron_tab_workspace", lambda job: "")
    return st


async def _run(st: Any, job: CronJob, result: str) -> Any:
    await cron_inject.ensure_cron_slot(st, job)
    job.set_run_result(result)
    history = await cron_inject.prefetch_cron_history(st, _JOB_ID)
    cron_inject.inject_cron_result_to_dashboard(st, job, job.last_result, history=history)
    slot = st.get_slot(_TAB)
    assert await save_slot_off_loop(st, slot, force=True, best_effort=False)
    return slot


async def _followed_up_closed_and_rerun(st: Any) -> list[dict[str, Any]]:
    """Run 1, a follow-up the person stopped and regenerated, a close, run 2."""
    job = CronJob(id=_JOB_ID, name="daily digest", message="summarize the day")
    slot = await _run(st, job, "Today's digest is ready.")
    slot.append("user", "check the build too", "msg msg-u", broadcast=False)
    slot.append("system", _STOP, _STOP, broadcast=False)
    slot.append("user", "try again", "msg msg-u", broadcast=False)
    slot.append("assistant", "The build is green.", "msg msg-a", broadcast=False)
    slot.messages[-1]["variants"] = [
        {"content": "The build is red."},
        {"content": "The build is green."},
    ]
    slot.messages[-1]["variant_idx"] = 1
    assert await save_slot_off_loop(st, slot, force=True, best_effort=False)
    before = st.conversation_log.read_messages(_KEY)
    assert any(is_stop_event_row(m) for m in _prepare_messages(before, False, live_child=""))
    assert any(m.get("variants") for m in before)
    # The tab is closed; the job's next run mints it again from the transcript.
    st._slots.pop(_TAB)
    await asyncio.to_thread(st.conversation_log.update_metadata, _KEY, {"closed": True})
    reopened = await _run(st, job, "Tomorrow's digest is ready.")
    assert reopened is not slot
    return st.conversation_log.read_messages(_KEY)


@pytest.mark.asyncio
async def test_reopen_keeps_the_stop_card(state: Any) -> None:
    on_disk = await _followed_up_closed_and_rerun(state)
    served = _prepare_messages(on_disk, False, live_child="")
    stops = [m for m in served if is_stop_event_row(m)]
    assert len(stops) == 1, (
        "the reopened tab's save turned the Stop card into a plain row: "
        f"{[(m.get('role'), m.get('cls')) for m in on_disk if m.get('role') == 'system']}"
    )
    tab = state.get_slot(_TAB)
    assert sum(is_stop_event_row(m) for m in tab.messages) == 1


@pytest.mark.asyncio
async def test_reopen_keeps_the_replies_regenerate_kept(state: Any) -> None:
    on_disk = await _followed_up_closed_and_rerun(state)
    row = next(m for m in on_disk if m.get("content") == "The build is green.")
    assert [v.get("content") for v in row.get("variants") or []] == [
        "The build is red.",
        "The build is green.",
    ], "the reopened tab's save erased the replies Regenerate kept"
    assert row.get("variant_idx") == 1
    tab_row = next(m for m in state.get_slot(_TAB).messages if m["content"] == row["content"])
    assert len(tab_row.get("variants") or []) == 2


@pytest.mark.asyncio
async def test_reopen_leaves_plain_rows_as_they_were(state: Any) -> None:
    on_disk = await _followed_up_closed_and_rerun(state)
    plain = [
        (m["role"], m.get("cls"))
        for m in on_disk
        if m.get("role") in ("user", "assistant") and m.get("content") != "The build is green."
    ]
    # Six plain rows: two runs' prompt/result pairs and two follow-ups, no class stored.
    assert plain == [(r, None) for r in ("user", "assistant", "user", "user", "user", "assistant")]
    tab = state.get_slot(_TAB)
    classes = {m["cls"] for m in tab.messages if m["role"] in ("user", "assistant")}
    assert classes == {"msg msg-u", "msg msg-a"}
