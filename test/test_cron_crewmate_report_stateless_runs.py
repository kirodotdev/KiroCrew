"""A stateless Bot cron's runs hold one pending report, as a persistent job's do.

``note_cron_result`` reports a Bot's scheduled turn as one of its workers, and a
worker holds one pending report, replaced and counted by its later turn ends.
A stateless job (``persistent_session=False``) runs each turn on its own
``cron:<id>:<run>`` key, so the report must still be held per job, not per run.
These hold the Bot's thread busy while a job reports many changed results, then
let it go idle and read the one wake it gets.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import mate_worker
from kiro_crew import members as members_mod
from kiro_crew.cron import CronJob
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.testing.wait import async_wait_until

CAPTURED = ExecutionContext("alpha", MemoryStoreRef("member-alpha", "alpha"), "member", "kirocrew")
THREAD = "member-alpha"


class _Thread(SimpleNamespace):
    """A stand-in chat that, like a real one, can be the key of a weak map."""

    __hash__ = object.__hash__


class _State:
    """One Bot thread, busy with its own turn."""

    def __init__(self):
        self.thread = _Thread(
            key=THREAD,
            agent="alpha",
            mode=members_mod.DM_SLOT_MODE,
            executor="",
            running=True,
            _queue=[],
            task=None,
        )

    def get_slot(self, key):
        return self.thread if key == THREAD else None


@pytest.fixture
def wakes_sent(monkeypatch):
    sent: list[str] = []
    from kiro_crew.dashboard import mate_welcome

    def _dispatch(state, slot, prompt, *, human_seen, sound_automation=None):
        sent.append(prompt)
        return True

    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda state: False)
    monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", _dispatch)
    monkeypatch.setattr(wakes, "page_line", lambda slug: "")
    monkeypatch.setattr(mate_worker, "cron_worker_execution", lambda execution, config=None: True)
    monkeypatch.setattr(
        members_mod,
        "read_dm_binding",
        lambda slug: {"slot_key": THREAD, "member": "alpha"} if slug == "alpha" else None,
    )
    return sent


def _job(job_id: str, *, persistent: bool) -> CronJob:
    return CronJob(
        id=job_id,
        name=f"{job_id} job",
        message="check the open pull requests",
        member_id="alpha",
        execution_context=CAPTURED.to_record(),
        persistent_session=persistent,
    )


def _run_key(job: CronJob, run: int) -> str:
    return f"cron:{job.id}" if job.persistent_session else f"cron:{job.id}:{run:08x}"


def _result(job: CronJob, run: int) -> str:
    return f"{job.id} run {run}: {run} pull requests wait for review."


async def _report_runs(state: _State, job: CronJob, runs: int) -> None:
    for run in range(runs):
        assert await wakes.note_cron_result(state, job, _run_key(job, run), _result(job, run))


async def _wake_once_idle(state: _State, sent: list[str]) -> str:
    state.thread.running = False
    wakes.note_turn_end(state, state.thread, "", quiet_end=True)
    await async_wait_until(lambda: sent and not wakes._pending(state).get(THREAD))
    [prompt] = sent
    return prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [True, False], ids=["persistent", "stateless"])
async def test_a_jobs_runs_hold_one_report_while_the_thread_is_busy(wakes_sent, persistent):
    state = _State()
    job = _job("watch", persistent=persistent)

    await _report_runs(state, job, 50)

    assert len(wakes._pending(state)[THREAD]) == 1
    prompt = await _wake_once_idle(state, wakes_sent)
    assert prompt.count(wakes._BEGIN) == 1
    assert _result(job, 49) in prompt
    assert _result(job, 48) not in prompt
    # The newest run's own key is named, so the Bot can read that run.
    assert _run_key(job, 49) in prompt


@pytest.mark.asyncio
async def test_two_stateless_jobs_still_report_apart(wakes_sent):
    state = _State()
    watch, digest = _job("watch", persistent=False), _job("digest", persistent=False)

    await _report_runs(state, watch, 3)
    await _report_runs(state, digest, 3)

    assert len(wakes._pending(state)[THREAD]) == 2
    prompt = await _wake_once_idle(state, wakes_sent)
    assert prompt.count(wakes._BEGIN) == 2
    assert _result(watch, 2) in prompt and _result(digest, 2) in prompt
