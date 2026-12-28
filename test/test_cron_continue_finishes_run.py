"""A Continue that finishes a failed cron run in its own tab records that run on the job.

A persistent single-agent cron run that fails mid-turn writes its prompt row and a
result row opening with ``RUN_ENDED_WITHOUT_RESULT`` into its ``cron-<id>`` tab. When
the person presses Continue there and the turn lands with ``end_turn``, the job
record takes the turn's whole reply as the run's result and the run as a success
(``CronService.record_continued_run_async``); nothing else does.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.cron import CronRunRecord, CronService
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.dashboard import chat_runner, cron_run_ending
from kiro_crew.dashboard.chat_utils_turn_recovery import _MANUAL_CONTINUE_MSG
from kiro_crew.dashboard.cron_run_ending import RUN_ENDED_WITHOUT_RESULT
from kiro_crew.testing.wait import await_until

ANSWER = "Report done: 43 proposals applied."
#: The time on the ending row's marker (``_ENDING``'s ``1.000000``).
ENDED_AT = 1.0

# -- the service write ------------------------------------------------------------ #


def _failed_job(svc: CronService, **fields: Any) -> str:
    """A job in the state a throttled persistent run leaves it in."""
    job = svc.add_job(name="lesson-decay", message="decay the lessons", cron_expr="0 14 1 * *")
    with svc._file_lock():
        svc._sync_for_write()
        stored = next(j for j in svc._jobs if j.id == job.id)
        stored.last_status = "error"
        stored.last_error = "ThrottlingException: Rate exceeded"
        stored.last_error_kind = "throttle"
        stored.consecutive_failures = 1
        stored.last_result = "the November report"
        stored.last_result_ts = 1.0
        for name, value in fields.items():
            setattr(stored, name, value)
        svc._save()
    return job.id


def _stored(svc: CronService, job_id: str) -> dict[str, Any]:
    rows = json.loads((svc._dir / _CRONS_FILE).read_text(encoding="utf-8"))
    rows = rows["jobs"] if isinstance(rows, dict) else rows
    return next(r for r in rows if r["id"] == job_id)


def test_the_write_records_the_run_as_finished(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    refreshed: list[str] = []
    svc._push_refresh = refreshed.append
    job_id = _failed_job(svc)
    # The failed run's own row: claimed before its ending, finished after it.
    assert svc.get_history().append_sync(
        CronRunRecord(job_id=job_id, started_at=0.5, finished_at=1.5, status="failure")
    )
    before = time.time()

    assert asyncio.run(svc.record_continued_run_async(job_id, ANSWER, ENDED_AT)) is True

    job = svc.get_job(job_id)
    assert job is not None
    assert (job.last_status, job.last_error, job.last_error_kind) == ("ok", None, "")
    assert job.last_result == ANSWER and job.last_result_ts >= before
    assert job.consecutive_failures == 0
    row = _stored(svc, job_id)
    assert (row["last_status"], row["last_result"], row["consecutive_failures"]) == (
        "ok",
        ANSWER,
        0,
    )
    assert refreshed == ["crons"]


@pytest.mark.parametrize(
    "fields",
    [
        {"auto_paused": True, "enabled": False},
        {"last_error_kind": "never_started"},
        {"script": "crons/x.py:run"},
        {"last_status": "ok"},
        {"persistent_session": False},
        {"agent_sequence": ["a", "b"]},
    ],
    ids=["auto_paused", "never_started", "script", "ok", "stateless", "sequence"],
)
def test_the_write_leaves_any_other_job_state_alone(tmp_path, fields: dict[str, Any]) -> None:
    svc = CronService(base_dir=tmp_path)
    job_id = _failed_job(svc, **fields)
    before = _stored(svc, job_id)

    assert asyncio.run(svc.record_continued_run_async(job_id, ANSWER, ENDED_AT)) is False

    assert _stored(svc, job_id) == before


def test_the_write_leaves_a_running_job_alone(tmp_path, monkeypatch) -> None:
    svc = CronService(base_dir=tmp_path)
    job_id = _failed_job(svc)
    before = _stored(svc, job_id)
    monkeypatch.setattr(svc, "is_running", lambda jid: jid == job_id)

    assert asyncio.run(svc.record_continued_run_async(job_id, ANSWER, ENDED_AT)) is False

    assert _stored(svc, job_id) == before


def test_the_write_leaves_a_later_runs_outcome_alone(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job_id = _failed_job(svc, last_error="Refused at fire time: denied", last_error_kind="")
    history = svc.get_history()
    # The continued run's own row, then a later run's that wrote no tab rows
    # (a message job the fire-time gate denied), so its error is the job's.
    assert history.append_sync(
        CronRunRecord(job_id=job_id, started_at=0.5, finished_at=1.5, status="failure")
    )
    assert history.append_sync(
        CronRunRecord(job_id=job_id, started_at=60.0, finished_at=60.1, status="failure")
    )
    before = _stored(svc, job_id)

    assert asyncio.run(svc.record_continued_run_async(job_id, ANSWER, ENDED_AT)) is False

    assert _stored(svc, job_id) == before
    assert (before["last_status"], before["last_error"]) == (
        "error",
        "Refused at fire time: denied",
    )


# -- the dashboard trigger -------------------------------------------------------- #

_PROMPT = "# Cron Run: lesson-decay — Dec 1\n\n<!-- cron-run:ab12cd34:1.000000 -->\n\ndecay"
_ENDING = (
    "# Cron Job Result: lesson-decay — Dec 1\n\n<!-- cron-run:ab12cd34:1.000000 -->\n\n"
    f"{RUN_ENDED_WITHOUT_RESULT} ThrottlingException: Rate exceeded"
)
_REFUSAL = (
    "# Cron Job Result: lesson-decay — Dec 1\n\n<!-- cron-run:ab12cd34:1.000000 -->\n\n"
    "Refused: the run asked for a tool its job does not allow."
)


def _transcript(*, typed: bool = False, result: str = _ENDING, cont: bool = True) -> list[dict]:
    rows = [{"role": "user", "content": _PROMPT}, {"role": "assistant", "content": result}]
    if typed:
        rows += [
            {"role": "user", "content": "why did it fail?"},
            {"role": "assistant", "content": "A throttle."},
        ]
    if cont:
        rows.append({"role": "inject", "content": _MANUAL_CONTINUE_MSG})
    rows.append({"role": "assistant", "content": ANSWER})
    return rows


async def _land(
    monkeypatch: pytest.MonkeyPatch,
    messages: list[dict],
    *,
    stop_reason: str = chat_runner.STOP_REASON_END_TURN,
    session_key: str = "cron:ab12cd34",
    answer: str = ANSWER,
    reply_mids: list[str] | None = None,
) -> AsyncMock:
    """Land one turn through ``_turn_context_usage``; return the cron write it made."""
    monkeypatch.setattr(chat_runner, "_context_usage_payload", lambda *a: {})
    monkeypatch.setattr(chat_runner, "record_interaction_event", lambda *a: None)
    write = AsyncMock(return_value=True)
    state = MagicMock()
    state.crons.record_continued_run_async = write
    turn = SimpleNamespace(
        _escalation=MagicMock(),
        _responsive_owner=object(),
        _responsive_turn=SimpleNamespace(owner=None, interrupted=False),
        client=SimpleNamespace(context_usage_pct=lambda: 1.0, last_prompt_stats=None),
        session_key=session_key,
        slot=SimpleNamespace(key="cron-ab12cd34", messages=messages, _turn_reply_mids=reply_mids),
        state=state,
        _turn_lands=True,
        # A real turn always carries this (turn_entry initializes it False);
        # _turn_context_usage reads it beside _turn_lands.
        _recovering_provider_artifact=False,
        _stop_reason=stop_reason,
        # The final segment; *reply_mids* names the turn's reply rows in *messages*.
        assistant_text=answer,
        _reply_mids_snapshot=None,
        _compaction_notice_chunks=[],
    )
    await chat_runner._turn_context_usage(turn)
    await await_until(
        asyncio.gather(*cron_run_ending._CONTINUED_RUN_WRITES, return_exceptions=True),
        what="the continued-run write",
    )
    return write


@pytest.mark.asyncio
async def test_a_continue_after_the_ending_records_the_answer(monkeypatch) -> None:
    write = await _land(monkeypatch, _transcript())
    write.assert_awaited_once_with("ab12cd34", ANSWER, ENDED_AT)


def test_a_withdrawn_steer_is_no_reply_from_the_person() -> None:
    rows = _transcript()
    withdrawn = {"steer": True, "steerState": "retracted", "human": True}
    rows.insert(-1, {"role": "user", "content": "", "meta": withdrawn})
    assert cron_run_ending._continued_ending_at(rows) == ENDED_AT


@pytest.mark.asyncio
async def test_a_continue_records_its_whole_reply_not_its_last_segment(monkeypatch) -> None:
    messages = _transcript()[:-1] + [
        {"role": "assistant", "content": ANSWER, "meta": {"mid": "m-report"}},
        {"role": "tool", "content": "write_file report.md"},
        {"role": "assistant", "content": "Done.", "meta": {"mid": "m-done"}},
    ]
    write = await _land(monkeypatch, messages, answer="Done.", reply_mids=["m-report", "m-done"])
    write.assert_awaited_once_with("ab12cd34", f"{ANSWER}\n\nDone.", ENDED_AT)


@pytest.mark.parametrize(
    ("messages", "kwargs"),
    [
        (_transcript(typed=True), {}),
        (_transcript(result=_REFUSAL), {}),
        (_transcript(cont=False), {}),
        (_transcript(), {"stop_reason": "max_tokens"}),
        (_transcript(), {"session_key": "cron:ab12cd34:ef56ab78"}),
        (_transcript(), {"answer": ""}),
    ],
    ids=[
        "typed_in_between",
        "refusal_result",
        "no_continue",
        "not_end_turn",
        "run_key",
        "empty_answer",
    ],
)
@pytest.mark.asyncio
async def test_any_other_landing_records_nothing(monkeypatch, messages, kwargs) -> None:
    write = await _land(monkeypatch, messages, **kwargs)
    write.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_write_never_reaches_the_turn(caplog) -> None:
    state = SimpleNamespace(crons=None)
    cron_run_ending.record_continue_finished_run(state, "cron:ab12cd34", _transcript(), ANSWER)
    await await_until(
        asyncio.gather(*cron_run_ending._CONTINUED_RUN_WRITES, return_exceptions=True),
        what="the continued-run write",
    )
    assert "not recorded" in caplog.text
