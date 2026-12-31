"""Open in chat / View last result on a closed job tab writes the result once.

``POST /api/crons/{id}/to-chat`` re-surfaces the job's stored result. The run's own
delivery already wrote it to the ``cron:<id>`` transcript, and the route is meant
to be idempotent against that write. A tab the route mints again is hydrated with
only the newest 50 rows of the transcript, so once the person's follow-up in the
tab (their messages, the replies, the tool rows) passes that many rows, the
result's row is on disk but not in the tab's window. The repeat check therefore
also reads the rows the route read. A new run, or an open tab, is still written
exactly once.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from image_destination_helpers import md_image_dest

from kiro_crew.cron import CronJob
from kiro_crew.dashboard import cron_inject
from kiro_crew.dashboard.chat_persistence_parts.save_transaction import save_slot_off_loop
from kiro_crew.dashboard.handlers.cron import api_cron_to_chat
from kiro_crew.testing.wait import async_wait_until, default_timeout

PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6300010000050001"
    "0d0a2db40000000049454e44ae426082"
)

#: The tab's window, and follow-up row counts inside it, just past it and far past it.
WINDOW = cron_inject.CRON_TAB_HYDRATE_ROWS
FOLLOW_UP_ROWS = (WINDOW // 5, WINDOW + 10, WINDOW * 4)

JOB_ID = "report1"
KEY = f"cron:{JOB_ID}"
SLOT = f"cron-{JOB_ID}"


@pytest.fixture()
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    st = _make_state(tmp_path)
    st.push_slots_update = lambda: None  # type: ignore[method-assign]
    # The tab's workspace is resolved from the agent config, which is not under test.
    monkeypatch.setattr(cron_inject, "cron_tab_workspace", lambda job: "")
    monkeypatch.setattr("kiro_crew.history._sessions_dir", lambda: tmp_path)
    return st


def _copies(rows: list[dict[str, Any]], marker: str) -> int:
    return sum(1 for r in rows if r.get("role") == "assistant" and marker in r.get("content", ""))


def _record_writes(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every durable write queued from here on, so a test awaits it rather than a clock."""
    writes: list[Any] = []
    real_append = cron_inject.append_rows_if_absent_off_loop

    def _recording_append(*args: Any, **kwargs: Any) -> Any:
        fut = real_append(*args, **kwargs)
        writes.append(fut)
        return fut

    monkeypatch.setattr(cron_inject, "append_rows_if_absent_off_loop", _recording_append)
    return writes


async def _settled(writes: list[Any]) -> None:
    """Await every recorded write, bounded so a stuck write fails by name."""
    await asyncio.wait_for(asyncio.gather(*(w for w in writes if w is not None)), default_timeout())


@pytest.mark.asyncio
@pytest.mark.parametrize("picture", [False, True], ids=["text", "picture"])
@pytest.mark.parametrize("follow_up_rows", FOLLOW_UP_ROWS)
async def test_open_in_chat_after_a_long_follow_up_writes_no_second_copy(
    state: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, follow_up_rows: int, picture: bool
) -> None:
    job = CronJob(id=JOB_ID, name="queue report", message="report the queue depth")
    result = "The queue is at 42 items."
    if picture:
        # The stored row names the transcript's copy of the picture, while
        # ``job.last_result`` still names the file the run wrote.
        shot = tmp_path / "scratch" / "chart.png"
        shot.parent.mkdir(parents=True)
        shot.write_bytes(PNG_BYTES)
        result += f"\n\n![chart]({md_image_dest(shot)})"
    job.set_run_result(result)
    state.crons.list_jobs.return_value = [job]
    marker = cron_inject.run_marker(job)
    log = state.conversation_log

    # The run's delivery lands the pair in the tab and the transcript.
    cron_inject.inject_cron_result_to_dashboard(state, job, job.last_result, history=[])
    await async_wait_until(lambda: _copies(log.read_messages(KEY), marker) == 1, off_loop=True)
    # The person follows up in the tab: a question, tool calls, a reply, ...
    roles = ("user", "tool", "tool", "assistant")
    for i in range(follow_up_rows):
        log.append(KEY, roles[i % 4], f"follow-up row {i}")

    writes = _record_writes(monkeypatch)

    app = _make_app(state)
    app.router.add_post("/api/crons/{job_id}/to-chat", api_cron_to_chat)
    async with TestClient(TestServer(app)) as client:
        # The person closes the tab, then clicks View last result on the run's note.
        assert (await client.delete(f"/api/chat/slots/{SLOT}")).status == 200
        assert state.get_slot(SLOT) is None
        resp = await client.post(f"/api/crons/{JOB_ID}/to-chat")
        assert resp.status == 200
        assert (await resp.json())["slot"] == SLOT
        await _settled(writes)

        on_disk = log.read_messages(KEY)
        assert (
            _copies(on_disk, marker) == 1
        ), f"the transcript holds {_copies(on_disk, marker)} copies of one run's result"
        assert len(on_disk) == 2 + follow_up_rows  # the run's prompt and result, then the follow-up
        detail = await client.get(f"/api/chat/slots/{SLOT}?limit=500")
        assert detail.status == 200
        shown = (await detail.json())["messages"]
        assert _copies(shown, marker) == 1, "the tab shows the last result twice"
        # Still in the order it happened: the result above the follow-up.
        assert marker in next(m["content"] for m in shown if m.get("role") == "assistant")


async def _first_run_and_follow_up(state: Any, job: CronJob, rows: int) -> str:
    marker = cron_inject.run_marker(job)
    log = state.conversation_log
    cron_inject.inject_cron_result_to_dashboard(state, job, job.last_result, history=[])
    await async_wait_until(lambda: _copies(log.read_messages(KEY), marker) == 1, off_loop=True)
    roles = ("user", "tool", "tool", "assistant")
    for i in range(rows):
        log.append(KEY, roles[i % 4], f"follow-up row {i}")
    return marker


@pytest.mark.asyncio
async def test_a_new_run_into_a_reminted_tab_after_a_long_follow_up_is_written(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = CronJob(id=JOB_ID, name="queue report", message="report the queue depth")
    job.set_run_result("The queue is at 42 items.")
    state.crons.list_jobs.return_value = [job]
    await _first_run_and_follow_up(state, job, WINDOW + 10)
    writes = _record_writes(monkeypatch)
    app = _make_app(state)
    async with TestClient(TestServer(app)) as client:
        assert (await client.delete(f"/api/chat/slots/{SLOT}")).status == 200
    # The next run, with the same output text, is a different run.
    job.last_result_ts = job.last_result_ts + 3600.0
    marker2 = cron_inject.run_marker(job)
    history = await cron_inject.prefetch_cron_history(state, JOB_ID)
    cron_inject.inject_cron_result_to_dashboard(state, job, job.last_result, history=history)
    await _settled(writes)
    on_disk = state.conversation_log.read_messages(KEY)
    assert _copies(on_disk, marker2) == 1
    assert _copies(state.get_slot(SLOT).messages, marker2) == 1


@pytest.mark.asyncio
async def test_open_in_chat_with_the_tab_still_open_after_a_long_follow_up(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = CronJob(id=JOB_ID, name="queue report", message="report the queue depth")
    job.set_run_result("The queue is at 42 items.")
    state.crons.list_jobs.return_value = [job]
    marker = await _first_run_and_follow_up(state, job, WINDOW + 10)
    writes = _record_writes(monkeypatch)
    app = _make_app(state)
    app.router.add_post("/api/crons/{job_id}/to-chat", api_cron_to_chat)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/api/crons/{JOB_ID}/to-chat")
        assert resp.status == 200
        await _settled(writes)
    assert _copies(state.conversation_log.read_messages(KEY), marker) == 1


@pytest.mark.asyncio
async def test_open_in_chat_compares_pictures_only_against_its_own_run(
    state: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """Earlier runs' picture rows are skipped by their marker, not image-compared.

    The repeat check walks every row the route read on the event loop, so a long
    picture job's history must not cost one picture-aware compare per row.
    """
    shot = tmp_path / "scratch" / "chart.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(PNG_BYTES)
    job = CronJob(id=JOB_ID, name="queue report", message="report the queue depth")
    state.crons.list_jobs.return_value = [job]
    log = state.conversation_log
    earlier_runs = WINDOW * 2
    for i in range(earlier_runs):
        job.set_run_result(f"The queue is at {i} items.\n\n![chart]({md_image_dest(shot)})")
        job.last_result_ts = 1_000_000.0 + i
        cron_inject.inject_cron_result_to_dashboard(state, job, job.last_result, history=[])
    marker = cron_inject.run_marker(job)
    await async_wait_until(lambda: _copies(log.read_messages(KEY), marker) == 1, off_loop=True)

    compared: list[str] = []
    real_compare = cron_inject.same_text_modulo_images

    def _counting_compare(existing: str, content: str, **kwargs: Any) -> bool:
        compared.append(existing)
        return real_compare(existing, content, **kwargs)

    monkeypatch.setattr(cron_inject, "same_text_modulo_images", _counting_compare)
    writes = _record_writes(monkeypatch)
    app = _make_app(state)
    app.router.add_post("/api/crons/{job_id}/to-chat", api_cron_to_chat)
    async with TestClient(TestServer(app)) as client:
        assert (await client.delete(f"/api/chat/slots/{SLOT}")).status == 200
        assert (await client.post(f"/api/crons/{JOB_ID}/to-chat")).status == 200
        await _settled(writes)

    assert _copies(log.read_messages(KEY), marker) == 1
    assert compared, "the picture-aware compare never ran"
    assert all(marker in c for c in compared), "another run's row was image-compared"


@pytest.mark.asyncio
async def test_open_in_chat_on_a_long_reopened_tab_keeps_one_result_and_every_row(
    state: Any, tmp_path: Any
) -> None:
    """Open in chat on a closed tab whose result shows a picture and sits past the window.

    The re-mint replays the newest rows (their times, the repeated "yes"), the repeat
    check finds the result on disk though the window does not hold it and though its
    picture now names the transcript's copy, and the tab's save then leaves the
    transcript as it was.
    """
    job = CronJob(id=JOB_ID, name="queue report", message="report the queue depth")
    shot = tmp_path / "scratch" / "chart.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(PNG_BYTES)
    job.set_run_result(f"The queue is at 42 items.\n\n![chart]({md_image_dest(shot)})")
    state.crons.list_jobs.return_value = [job]
    marker = cron_inject.run_marker(job)
    log = state.conversation_log

    cron_inject.inject_cron_result_to_dashboard(state, job, job.last_result, history=[])
    await async_wait_until(lambda: _copies(log.read_messages(KEY), marker) == 1, off_loop=True)
    follow_up = WINDOW + 10
    for i in range(follow_up):
        content = "yes" if i % 2 == 0 else f"Retried; attempt {i} failed. Retry?"
        log.append(KEY, "user" if i % 2 == 0 else "assistant", content)

    app = _make_app(state)
    app.router.add_post("/api/crons/{job_id}/to-chat", api_cron_to_chat)
    async with TestClient(TestServer(app)) as client:
        # The close saves the tab first, so the transcript is read after it.
        assert (await client.delete(f"/api/chat/slots/{SLOT}")).status == 200
        before = [(m["role"], m["content"], m.get("ts")) for m in log.read_messages(KEY)]
        assert (await client.post(f"/api/crons/{JOB_ID}/to-chat")).status == 200
    slot = state.get_slot(SLOT)
    assert await save_slot_off_loop(state, slot, force=True, best_effort=False)

    after = [(m["role"], m["content"], m.get("ts")) for m in log.read_messages(KEY)]
    assert after == before, "open in chat and the save changed the transcript"
    assert _copies(slot.messages, marker) == 0, "the result was added again to the window"
    shown = [m["content"] for m in slot.messages]
    assert shown.count("yes") == min(follow_up, WINDOW) // 2
