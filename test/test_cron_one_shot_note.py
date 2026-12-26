"""A one-shot's dashboard note says the job is not run again, so the dashboard offers Done.

A ``delete_after_run`` job is removed after a run that did not fail, so the note's
Acknowledge (which tells the job not to repeat an item in later runs) has nothing
to apply to. A failed one-shot is kept, and its note keeps Acknowledge, except a
reminder's: that note is the reminder itself.

``waits_on_person`` asks another question: whether a later run could tell the person the
result. So it also marks the result of a kept one-shot (an imported ``at`` job) and of a
script that removes its own job, whose notes offer no Done; a recurring job's is not marked.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from test_cron_dedup import _make_gateway, _make_job, _run_callback

from kiro_crew.cron import CronSchedule
from kiro_crew.slack import gateway

ONE_SHOT = {"schedule": CronSchedule(kind="at", at_ts=4102444800.0), "delete_after_run": True}
#: An ``at`` job kept after its run, as an imported one is: it is disabled, not removed.
KEPT_ONCE = {"schedule": CronSchedule(kind="at", at_ts=4102444800.0)}
RECURRING = {"schedule": CronSchedule(kind="every", every_secs=3600)}


def _cron_metas(gw) -> list[dict]:
    calls = gw.dashboard_state.notify.call_args_list
    return [c.kwargs["meta"] for c in calls if c.args[0] == "cron"]


def _waits(gw) -> list[bool]:
    calls = gw.dashboard_state.notify.call_args_list
    return [c.kwargs.get("waits_on_person", False) for c in calls if c.args[0] == "cron"]


def _agent_run_metas(gw, **fields) -> list[dict]:
    _run_callback(gw, _make_job(**fields), stream_result="Time to call the vet")
    return _cron_metas(gw)


#: Whether the note offers Done, then whether it waits on the person.
RESULTS = pytest.mark.parametrize(
    "fields, marked, waits",
    [(ONE_SHOT, True, True), (KEPT_ONCE, False, True), (RECURRING, False, False)],
    ids=["removed", "kept", "recurring"],
)


@RESULTS
def test_an_agent_result_note_is_marked_only_for_a_one_shot(fields, marked, waits) -> None:
    gw = _make_gateway()
    gw.slack.post_blocks = AsyncMock(return_value="ts1")
    metas = _agent_run_metas(gw, **fields)
    assert len(metas) == 1
    assert metas[0].get("one_shot", False) is marked
    assert _waits(gw) == [waits]


@RESULTS
def test_a_one_shot_slack_failure_warning_is_marked_too(fields, marked, waits) -> None:
    gw = _make_gateway()
    gw.slack.post_blocks = AsyncMock(side_effect=RuntimeError("slack down"))
    metas = _agent_run_metas(gw, **fields)
    assert [m.get("one_shot", False) for m in metas] == [marked, marked]
    assert _waits(gw) == [waits, waits]


@RESULTS
def test_a_result_that_repeats_the_last_one_waits_only_for_a_one_shot(fields, marked, waits):
    """Run again at a new time, a kept one-shot can answer what it answered before. The
    note of a repeat offers no Done, as before Smart notification."""
    gw = _make_gateway()
    gw.slack.post_blocks = AsyncMock(return_value="ts1")
    job = _make_job(**fields)
    _run_callback(gw, job, stream_result="Time to call the vet")
    _run_callback(gw, job, stream_result="Time to call the vet")
    titles = [c.args[1] for c in gw.dashboard_state.notify.call_args_list if c.args[0] == "cron"]
    assert titles[1].endswith("(dup #1)")
    assert [m.get("one_shot", False) for m in _cron_metas(gw)] == [marked, False]
    assert _waits(gw) == [waits, waits]


@pytest.mark.parametrize("fields", [ONE_SHOT, KEPT_ONCE], ids=["removed", "kept"])
def test_a_failed_one_shot_note_keeps_acknowledge(fields) -> None:
    def _refused(job, _tally):
        job.last_status = "error"
        return True

    gw = _make_gateway()
    gw.slack.post_blocks = AsyncMock(return_value="ts1")
    with patch("kiro_crew.slack.gateway._apply_gate_verdict", _refused):
        metas = _agent_run_metas(gw, **fields)
    assert metas
    assert not any("one_shot" in m for m in metas)
    assert not any(_waits(gw))


@pytest.mark.asyncio
@pytest.mark.parametrize("fields, marked", [(ONE_SHOT, True), (RECURRING, False)])
async def test_a_reminder_note_is_marked_only_for_a_one_shot(fields, marked) -> None:
    gw = _make_gw_for_llm()
    gw._deliver_cron_to_channel = AsyncMock(return_value=False)
    job = _make_llm_job(message="call the vet", notify_only=True, **fields)
    await gateway.GatewayOrchestrator._deliver_cron_reminder(gw, job)
    assert _cron_metas(gw) == [{"job_id": job.id, **({"one_shot": True} if marked else {})}]


@pytest.mark.asyncio
@RESULTS
@pytest.mark.parametrize("remove", [False, True], ids=["reports", "removes-itself"])
@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
async def test_a_script_result_note_is_marked_only_for_a_one_shot(
    monkeypatch, fields, marked, waits, remove, on
) -> None:
    monkeypatch.setattr("kiro_crew.notifications.inbox.enabled", lambda: on)
    gw = _make_gw_for_llm()
    gw._deliver_cron_to_channel = AsyncMock(return_value=False)
    job = _make_llm_job(command="df -h", **fields)
    await gateway.GatewayOrchestrator._deliver_script_result(
        gw, job, "disk at 91%", to_session=False, remove=remove
    )
    (meta,) = _cron_metas(gw)
    # A script that ends its own job leaves no job an Acknowledge could be saved on: said
    # with Smart notification on, and with it off the note is as before.
    assert meta.get("one_shot", False) is (marked or (remove and on))
    # Off, a mark nothing shows keeps it for a bell turned on later.
    assert meta.get("job_ended", False) is (remove and not on and not marked)
    assert _waits(gw) == [waits or remove]


@pytest.mark.asyncio
async def test_a_one_time_reminder_keeps_done_when_its_slack_send_fails_the_run() -> None:
    gw = _make_gw_for_llm()
    gw.slack = MagicMock()
    gw.slack.post_message = AsyncMock(side_effect=RuntimeError("slack down"))
    gw._deliver_cron_to_channel = AsyncMock(return_value=False)
    job = _make_llm_job(message="call the vet", notify_only=True, channel="C1", **ONE_SHOT)
    await gateway.GatewayOrchestrator._deliver_cron_reminder(gw, job)
    assert job.last_status == "error"
    assert _cron_metas(gw) == [{"job_id": job.id, "one_shot": True}]
