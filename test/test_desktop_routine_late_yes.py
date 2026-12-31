"""What the history of a routine's run says after its open card was answered, or was not.

The scheduler, its store, its history and the gateway's callback are real, and so is the
routine's own code. The chat and the panel are the stand-ins of ``test_desktop_routine``.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable
from unittest.mock import AsyncMock

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm
from test_cron_host_sign_in_hold import _gateway_callback
from test_desktop_routine import (  # noqa: F401 -- the fixture is requested by name
    _over,
    _running,
    _went_on_without_it,
    world,
)

from kiro_crew import cron as cron_module
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.claims import RUN_CLAIM
from kiro_crew.dashboard import deferred_approvals
from kiro_crew.dashboard import desktop_routine as routine
from kiro_crew.dashboard import host_sandbox_refusal
from kiro_crew.dashboard.background_tasks import _registry
from kiro_crew.dashboard.chat_utils_injected_rows import APPROVAL_ANSWERED_PROMPT_KIND
from kiro_crew.dashboard.state import _mark_permission_resolved
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, finished

EVERY_DAY = {"cron_expr": "0 9 * * *"}


@contextlib.asynccontextmanager
async def _scheduled(world: SimpleNamespace, home: Path) -> AsyncIterator[CronJob]:  # noqa: F811
    """A routine in a real store, whose runs go through the gateway's own callback."""
    gw = _make_gw_for_llm()
    gw.dashboard_state = world.state
    world.state.push_refresh = lambda _what: None
    gw._alert_cron_failure = AsyncMock(return_value=True)
    async with _gateway_callback(gw) as (on_job, _stream, _command):
        svc = world.state.crons = await CronService.create(base_dir=home, on_job=on_job)
        yield await asyncio.to_thread(
            svc.add_job, "Notes", "Write it.", works_in_apps=True, **EVERY_DAY
        )


async def _filed_at_its_card(world: SimpleNamespace, job: CronJob) -> tuple[Any, Any]:  # noqa: F811
    """A run of *job* that the scheduler filed while its card is open: its chat, and the card."""
    crons = world.state.crons
    assert crons.trigger_run(job.id)
    task = crons._claims[job.id].task
    slot = await _running(world)
    card = _went_on_without_it(world, slot)
    await finished(task, "the scheduler's part")
    assert await _row(crons, job) == ("failure", routine.CARD_WAITS)
    assert crons.get_job(job.id).last_error == routine.CARD_WAITS
    return slot, card


async def _row(crons: CronService, job: CronJob) -> tuple[str, str]:
    """The one row of *job*'s run, the same in every list and in its own view: its status, and
    what it says."""
    history = crons.get_history()
    (row,), total = await history.get_job_history(job.id)
    (listed,), listed_total = await history.get_all_history()
    (of_job,), _ = await history.get_all_history(job_ids=[job.id])
    detail = await history.get_run_detail(job.id, row["run_id"])
    assert detail is not None and total == listed_total == 1
    said = {(r["status"], r["summary"], r["error"]) for r in (row, listed, of_job, detail)}
    assert len(said) == 1
    status, summary, error = said.pop()
    assert error == ("" if status in ("success", "stopped") else summary)
    return status, summary


async def _comes_to_say(crons: CronService, job: CronJob, status: str, said: str) -> None:
    rows: list[tuple[str, str]] = []

    async def look() -> bool:
        rows[:] = [await _row(crons, job)]
        return rows == [(status, said)]

    # One read can fall between the writes of the two files.
    await async_wait_until(
        look, describe=lambda: f"the history says {rows}", ignoring=(AssertionError,)
    )


def _closed(slot: Any, card: Any, answer: str) -> None:
    """*card* got *answer*, as the chat keeps it: on its row, and for who waits."""
    assert _mark_permission_resolved([card.row], "r1", answer)
    card.future.set_result("rejected" if answer == "stale" else answer)
    deferred_approvals.let_go(slot, card)


async def _heard(world: SimpleNamespace, slot: Any, card: Any, answer: str) -> None:  # noqa: F811
    """The person gave *answer*, and the turn that hears it is at work."""
    begun = asyncio.Event()

    async def turn(*_args: Any, **_kwargs: Any) -> None:
        await world.agent.goes_on(slot)
        begun.set()
        await asyncio.get_running_loop().create_future()

    _closed(slot, card, answer)
    kind = APPROVAL_ANSWERED_PROMPT_KIND
    assert slot.enqueue_or_run_prompt("Your card.", turn, world.state, gateway_prompt_kind=kind)
    await finished(begun.wait(), "the turn that hears it")


@pytest.mark.asyncio
async def test_a_late_yes_that_was_carried_out_is_done_in_the_history(
    world, tmp_path  # noqa: F811
) -> None:
    async with _scheduled(world, tmp_path) as job:
        crons = world.state.crons
        slot, card = await _filed_at_its_card(world, job)
        assert crons.get_job(job.id).consecutive_failures == 1
        (filed,), _ = await crons.get_history().get_job_history(job.id)
        await _heard(world, slot, card, "approved")
        # Done it is not yet, and a gateway that ends now leaves this line, which is true then.
        await _comes_to_say(crons, job, "failure", routine._WENT_ON)
        await _over(world, slot, ("assistant", "The job is made."))
        await _comes_to_say(crons, job, "success", "The job is made.")
        (done,), _ = await crons.get_history().get_job_history(job.id)
        assert done["started_at"] == filed["started_at"]
        # A start of the gateway after it reads the same.
        again = await CronService.create(base_dir=tmp_path)
        assert await _row(again, job) == ("success", "The job is made.")


#: Why the host starts no chat, as the chat has it for the owner.
_WHY_NO_CHAT = host_sandbox_refusal.row_text("Sandbox backend unavailable: bwrap, EPERM on host7.")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "then", "status", "said"),
    [
        # What a teammate sees of that row, who reads the history as well.
        (
            "approved",
            [("error", _WHY_NO_CHAT)],
            "failure",
            "This Crew's host can't start chats right now. Ask the Crew's owner to check it.",
        ),
        ("approved", [("error", "The engine failed.")], "failure", "The engine failed."),
        ("approved", [], "failure", routine._NO_ANSWER),
        ("approved", "stop", "stopped", "Stopped by you"),
        # The turn that was to hear it was taken out of the queue.
        ("approved", None, "failure", routine._NO_ANSWER),
        # The No is told to the agent with the person's words, or closes the card and no more.
        ("rejected_once", [("assistant", "I left it.")], "failure", routine._NOT_ALLOWED),
        ("rejected", None, "failure", routine._NOT_ALLOWED),
        ("stale", None, "failure", routine._NOT_ALLOWED),
        ("", "stop", "stopped", "Stopped by you"),
    ],
)
async def test_the_history_says_how_a_run_at_its_card_ended(
    world, tmp_path, answer: str, then: Any, status: str, said: str  # noqa: F811
) -> None:
    async with _scheduled(world, tmp_path) as job:
        crons = world.state.crons
        slot, card = await _filed_at_its_card(world, job)
        # The person asked something else in the chat: its answer is not the routine's.
        slot.append("assistant", "It is nine.")
        if answer and then is not None:
            await _heard(world, slot, card, answer)
            line = routine._WENT_ON if answer == "approved" else routine.CARD_WAITS
            await _comes_to_say(crons, job, "failure", line)
        elif answer:
            _closed(slot, card, answer)
        if then == "stop":
            run = world.hold.stop(ending=True)
            slot._task = None
            slot._deferred_approvals.clear()
            world.hold.stop_done(run.run_id)
        else:
            await _over(world, slot, *(then or []))
        await _comes_to_say(crons, job, status, said)
        # One run, one failure: how it ended is no second one, and takes none back.
        now = crons.get_job(job.id)
        assert (now.last_status, now.consecutive_failures) == ("error", 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("trimmed", [False, True])
async def test_a_step_refused_for_another_request_does_not_undo_what_was_done(
    world, tmp_path, trimmed: bool  # noqa: F811
) -> None:
    async with _scheduled(world, tmp_path) as job:
        slot, card = await _filed_at_its_card(world, job)
        # The person asked for something else in the chat meanwhile, and refused a step of it.
        slot.append("permission", "", '{"request_id": "r2", "resolved": "rejected_once"}')
        slot.append("assistant", "I left it.")
        await _heard(world, slot, card, "approved")
        await _comes_to_say(world.state.crons, job, "failure", routine._WENT_ON)
        if trimmed:  # the turn is so long that the chat's window keeps its end only
            slot.messages.clear()
        await _over(world, slot, ("assistant", "The job is made."))
        await _comes_to_say(world.state.crons, job, "success", "The job is made.")


async def _looked(world: SimpleNamespace) -> None:  # noqa: F811
    """The one look at a run after its card is over."""
    (look,) = [t for t in world.state._background_tasks if "_goes_on_later" in repr(t)]
    await finished(look, "the look at the run")


@pytest.mark.asyncio
async def test_a_card_that_outlives_its_run_still_waits_in_the_history(
    world, tmp_path  # noqa: F811
) -> None:
    async with _scheduled(world, tmp_path) as job:
        slot, _card = await _filed_at_its_card(world, job)
        world.hold.start_run("dashboard:desk", past=world.hold.snapshot().run_id)
        world.hold.computer_use_off()  # it ends the run set aside, and closes no card
        await _looked(world)
        assert slot._deferred_approvals
        assert await _row(world.state.crons, job) == ("failure", routine.CARD_WAITS)


@pytest.mark.asyncio
async def test_a_run_that_lost_its_helpers_says_so_and_no_more_that_a_card_waits(
    world, tmp_path  # noqa: F811
) -> None:
    async with _scheduled(world, tmp_path) as job:
        slot, _card = await _filed_at_its_card(world, job)
        run = world.hold.snapshot()
        world.hold.turn_ended(run.session_key, reason=hold_mod.REASON_UNREADABLE, run_id=run.run_id)
        await _looked(world)
        assert slot._deferred_approvals
        assert await _row(world.state.crons, job) == ("failure", routine._LOST)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("then", "status", "said"),
    [
        ("done", "success", "Both are made."),
        ("refused", "failure", routine._NOT_ALLOWED),
        # What the first turn said is not how the run ended.
        ("its turn is taken out of the queue", "failure", routine._NO_ANSWER),
        ("the gateway stops", "failure", routine.CARD_WAITS),
    ],
)
async def test_the_line_asks_again_at_the_next_card_of_the_same_run(
    world, tmp_path, then: str, status: str, said: str  # noqa: F811
) -> None:
    async with _scheduled(world, tmp_path) as job:
        crons = world.state.crons
        slot, card = await _filed_at_its_card(world, job)
        await _heard(world, slot, card, "approved")
        await _comes_to_say(crons, job, "failure", routine._WENT_ON)
        slot.append("assistant", "The first is made, and the second waits for you.")
        second = _went_on_without_it(world, slot)
        await _comes_to_say(crons, job, "failure", routine.CARD_WAITS)
        if then == "done":
            await _heard(world, slot, second, "approved")
            await _over(world, slot, ("assistant", "Both are made."))
        else:
            if then == "the gateway stops":
                _registry(world.state)["stop_began"] = True
            marks = {"refused": "rejected", "the gateway stops": "stale"}
            _closed(slot, second, marks.get(then, "approved"))
            await _over(world, slot)
        await _looked(world)
        assert await _row(crons, job) == (status, said)


@pytest.mark.asyncio
@pytest.mark.parametrize("seen_open", [False, True])
@pytest.mark.parametrize("working", [False, True])
async def test_a_no_to_one_of_two_open_cards_is_not_forgotten(
    world, tmp_path, monkeypatch, working: bool, seen_open: bool  # noqa: F811
) -> None:
    looks: list[int] = []
    is_open = world.hold.is_open

    def look(run_id: int) -> bool:
        looks.append(run_id)
        return bool(is_open(run_id))

    async def seen() -> None:
        """What is so now was looked at."""
        at = len(looks)
        await async_wait_until(lambda: len(looks) > at + 1, describe=lambda: "a look at the run")

    async with _scheduled(world, tmp_path) as job:
        slot, card = await _filed_at_its_card(world, job)
        monkeypatch.setattr(world.hold, "is_open", look)
        if working:  # the turn that heard the yes went on without the other one, and still works
            await _heard(world, slot, card, "approved")
        row = slot.append("permission", "", '{"request_id": "r2"}')
        second = SimpleNamespace(request_id="r2", future=_unanswered(), row=row)
        slot._deferred_approvals["r2"] = second
        if seen_open:  # else it came and went between two looks
            await seen()
        assert _mark_permission_resolved([row], "r2", "rejected")
        deferred_approvals.let_go(slot, second)
        await seen()
        if not working:
            await _heard(world, slot, card, "approved")
        await _over(world, slot, ("assistant", "One of them is made."))
        await _looked(world)
        assert await _row(world.state.crons, job) == ("failure", routine._NOT_ALLOWED)


def _unanswered() -> "asyncio.Future[Any]":
    return asyncio.get_running_loop().create_future()


@pytest.mark.asyncio
async def test_a_routine_that_reports_the_waiting_line_is_done(
    world, tmp_path  # noqa: F811
) -> None:
    async with _scheduled(world, tmp_path) as job:
        crons = world.state.crons
        assert crons.trigger_run(job.id)
        task = crons._claims[job.id].task
        await _over(world, await _running(world), ("assistant", routine.CARD_WAITS))
        await finished(task, "the scheduler's part")
        assert not [t for t in world.state._background_tasks if "_goes_on_later" in repr(t)]
        assert await _row(crons, job) == ("success", routine.CARD_WAITS)


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [False, True])
async def test_after_a_restart_the_line_is_still_true(
    world, tmp_path, answered: bool  # noqa: F811
) -> None:
    """A gateway that stops closes the card and cuts the turn: neither is how the run ended."""
    async with _scheduled(world, tmp_path) as job:
        slot, card = await _filed_at_its_card(world, job)
        line = routine.CARD_WAITS
        if answered:
            await _heard(world, slot, card, "approved")
            line = routine._WENT_ON
            await _comes_to_say(world.state.crons, job, "failure", line)
        _registry(world.state)["stop_began"] = True
        if not answered:
            _closed(slot, card, "stale")
        await _over(world, slot, *([("assistant", "I am at")] if answered else []))
        await _looked(world)
        again = await CronService.create(base_dir=tmp_path)
        assert await _row(again, job) == ("failure", line)
        assert again.get_job(job.id).last_status == "error"
        # No promise that a card is there, and none that it went well.
        assert "While its card is in" in line or "Its chat says how it went" in line


async def _failed_first(home: Path, runs: int) -> tuple[CronService, CronJob, Any]:
    """A job whose first of *runs* runs failed and whose others did not, and that run's claim."""
    claims: list[Any] = []

    async def on_job(job: CronJob) -> "str | None":
        claims.append(RUN_CLAIM.get()[1])  # type: ignore[index]
        if len(claims) == 1:
            job.last_status, job.last_error = "error", "It waits."
            job.record_failure()
            return None
        job.set_run_result("Written.")
        return "Written."

    crons = await CronService.create(base_dir=home, on_job=on_job)
    job = await asyncio.to_thread(crons.add_job, "Notes", "Write it.", **EVERY_DAY)
    for _ in range(runs):
        assert await crons.run_job(job.id)
    return crons, job, claims[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first",
    [
        "filed",
        "ended by Cancel",
        "gone from the job's file",
        "met by a full disk",
        "met by a file it may not write",
    ],
)
async def test_a_later_end_changes_its_own_run_only(tmp_path, monkeypatch, first: str) -> None:
    clock = ManualClock(start=time.time())
    clock.install(monkeypatch, cron_module)
    crons, job, claim = await _failed_first(tmp_path, runs=2)
    history = crons.get_history()
    of_job, index = (history._dir / f"{name}.jsonl" for name in (job.id, "_index"))
    if first == "ended by Cancel":
        claim.taken = True
    for path in (of_job, index):
        rows = path.read_bytes().splitlines(keepends=True)
        dropped = first == "gone from the job's file" and path == of_job  # its cap is the smaller
        path.write_bytes(b"".join([b"no row at all\n", *rows[1 if dropped else 0 :]]))
    pushed: list[str] = []
    crons._push_refresh = pushed.append
    kept = {"met by a full disk": errno.ENOSPC, "met by a file it may not write": errno.EACCES}
    if first in kept:
        _not_written(monkeypatch, index, kept[first], lambda: True)
    clock.advance(3600.0)
    # Asked for again only where that can help.
    again = not await crons.file_later_end(claim, "It was not allowed.", cron_module.time.time())
    assert again is (first == "met by a full disk")
    assert not list(history._dir.glob("*.tmp"))
    if first == "met by a file it may not write":
        return  # a history that is denied is off from then on
    newer = ("success", "Written.")
    later = [("failure", "It was not allowed."), newer]  # it ended last
    if first in ("ended by Cancel", "met by a full disk"):
        later = [newer, ("failure", "It waits.")]
    listed, _ = await history.get_all_history()
    assert [(row["status"], row["summary"]) for row in listed] == later
    listed, _ = await history.get_job_history(job.id)
    in_file = [newer] if first == "gone from the job's file" else later
    assert [(row["status"], row["summary"]) for row in listed] == in_file
    assert {path.read_text().splitlines()[0] for path in (of_job, index)} == {"no row at all"}
    if first == "filed":  # its time goes up to its end
        assert listed[0]["finished_at"] == listed[1]["finished_at"] + 3600.0
        assert listed[0]["duration_ms"] == listed[1]["duration_ms"] + 3_600_000
    # The job keeps how the newer run ended.
    now = crons.get_job(job.id)
    assert (now.last_status, now.last_error, now.consecutive_failures) == ("ok", None, 0)
    unchanged = first in ("ended by Cancel", "met by a full disk")
    assert pushed == ([] if unchanged else ["cron_history"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ended, place",
    [(5.0, 1), (15.0, 4), (25.0, 5)],
    ids=["before both others", "between the others", "last"],
)
async def test_an_end_written_late_stands_where_its_run_ended(
    tmp_path, ended: float, place: int
) -> None:
    """A full disk kept the line from the files, and other runs ended before it was written."""
    crons, job, claim = await _failed_first(tmp_path, runs=1)
    history = crons.get_history()
    of_job, index = (history._dir / f"{name}.jsonl" for name in (job.id, "_index"))
    row = json.loads(index.read_text())
    run, filed_at = row["run_id"], row["finished_at"]

    def other(name: str, **said: Any) -> bytes:
        return json.dumps({**row, "run_id": name, "status": "success", **said}).encode()

    no_time = {k: v for k, v in json.loads(other("no time")).items() if k != "finished_at"}
    after = [
        json.dumps(no_time).encode(),  # as an older version can have left it
        other("second", finished_at=filed_at + 10.0),
        other("a time that is none", finished_at="later"),
        b"no row at all",
        other("third", finished_at=filed_at + 20.0),
    ]
    for path in (of_job, index):
        path.write_bytes(path.read_bytes() + b"\n".join(after) + b"\n")
    assert await crons.file_later_end(claim, "The job is made.", filed_at + ended, "success")
    for path in (of_job, index):
        lines = path.read_bytes().splitlines()
        now = json.loads(lines.pop(place))
        assert (now["run_id"], now["status"], now["finished_at"]) == (
            run,
            "success",
            filed_at + ended,
        )
        assert lines == after
    newest = run if ended > 20.0 else "third"
    for (listed,), total in (
        await history.get_job_history(job.id, limit=1),
        await history.get_all_history(limit=1),
        await history.get_all_history(limit=1, job_ids=[job.id]),
    ):
        assert (listed["run_id"], total) == (newest, 5)


def _not_written(
    monkeypatch: pytest.MonkeyPatch, path: Path, error: int, now: Callable[[], bool]
) -> None:
    """A rewrite of *path* fails with *error* while *now* says so."""
    opened = os.open

    def opens(at: Any, *args: Any, **kwargs: Any) -> int:
        if str(at) == str(path.with_suffix(".tmp")) and now():
            raise OSError(error, os.strerror(error))
        return opened(at, *args, **kwargs)

    monkeypatch.setattr("kiro_crew.cron_history.os.open", opens)


@pytest.mark.asyncio
async def test_what_a_full_disk_kept_from_the_history_is_written_once_there_is_room(
    world, tmp_path, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(routine, "_RETRY_SECS", 0.0)
    full, tries = [True], []

    def is_full() -> bool:
        tries.append(full[0])
        return full[0]

    async def tried() -> None:
        at = len(tries)
        await async_wait_until(lambda: len(tries) > at + 1, describe=lambda: "two more tries")

    async with _scheduled(world, tmp_path) as job:
        crons = world.state.crons
        slot, card = await _filed_at_its_card(world, job)
        history = crons.get_history()
        index = history._dir / "_index.jsonl"
        _not_written(monkeypatch, index, errno.ENOSPC, is_full)
        ends: dict[str, list[float]] = {}
        files = crons.file_later_end

        async def asked(claim: Any, said: str, ended_at: float, *status: str) -> bool:
            ends.setdefault(said, []).append(ended_at)
            return await files(claim, said, ended_at, *status)

        monkeypatch.setattr(crons, "file_later_end", asked)
        for said, status, goes_on in (
            (routine._WENT_ON, "failure", _heard(world, slot, card, "approved")),
            ("Made.", "success", _over(world, slot, ("assistant", "Made."))),
        ):
            before = await _row(crons, job)
            full[0] = True
            await goes_on
            await tried()
            assert await _row(crons, job) == before
            full[0] = False
            await _comes_to_say(crons, job, status, said)
        # The run ended when it did, and not when there was room for the line.
        (row,), _ = await history.get_job_history(job.id)
        assert len(ends["Made."]) > 2 and set(ends["Made."]) == {row["finished_at"]}


@pytest.mark.asyncio
async def test_a_long_error_is_filed_cut_to_the_length_of_every_row(tmp_path) -> None:
    crons, job, claim = await _failed_first(tmp_path, runs=1)
    await crons.file_later_end(claim, "The engine failed. " * 1000, time.time())
    (row,), _ = await crons.get_history().get_job_history(job.id)
    assert row["error"] == row["summary"] and len(row["error"]) < 1000


@pytest.mark.asyncio
async def test_a_later_end_brings_back_no_job_and_no_row(tmp_path) -> None:
    crons, job, claim = await _failed_first(tmp_path, runs=1)
    assert await crons.remove_job_async(job.id, actor="dashboard", source="api_cron_delete")
    assert await crons.get_history().get_all_history() == ([], 0)
    await crons.file_later_end(claim, "Done.", time.time(), "success")
    assert crons.get_job(job.id) is None and await crons.get_history().get_all_history() == ([], 0)
