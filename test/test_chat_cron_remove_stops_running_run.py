"""Removing a running cron job with the chat ``cron remove`` command ends its run.

Slack, Telegram and the other bridges answer ``cron remove <id>`` and ``cron remove
all`` from the shared reply in ``messaging.commands``, on the gateway's own
``CronService``. ``CronService.remove_job*`` leaves a run in flight alone, so the
Schedule page's delete routes end it through ``CronService.cancel`` after the
removal. A chat removal that skips that step leaves the run going to its timeout,
and it still delivers a result for a job that was removed.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from kiro_crew.cron import CronJob, CronService
from kiro_crew.messaging.commands import cron_command_reply
from kiro_crew.testing.wait import async_wait_until, finished


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.reset = AsyncMock()
    sessions._sessions = {}
    sessions.tearing_down = MagicMock(return_value=[])
    return sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["one", "all"])
async def test_chat_cron_remove_of_a_running_job_ends_its_run(tmp_path: Any, which: str) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    delivered: list[str] = []

    async def on_job(job: CronJob) -> None:
        started.set()
        await release.wait()
        delivered.append(job.id)

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    svc._sessions = _sessions()
    try:
        job = await svc.add_job_async(
            "overnight build", "summarise the overnight build", every_secs=3600
        )
        jid = job.id
        assert svc.trigger_run(jid)
        await async_wait_until(started.is_set, describe=lambda: f"{jid} never started")
        task = svc._claims[jid].task
        assert task is not None
        target = jid if which == "one" else "all"
        with patch("kiro_crew.sel.sel"):
            reply = await cron_command_reply(
                f"cron remove {target}", svc, source="slack", caller="U1"
            )
        assert reply is not None and "Removed" in reply
        assert svc.get_job(jid) is None
        assert not svc.is_running(jid), "the removed job's run is still claimed"
        svc._sessions.reset.assert_awaited_with(f"cron:{jid}", ends_conversation=True, scope=ANY)
        # Let go of the hold: a run the removal left going would now deliver.
        release.set()
        await async_wait_until(task.done, describe=lambda: f"the run of {jid} never settled")
        assert delivered == [], "the removed job's run still delivered its result"
    finally:
        release.set()
        await finished(svc.stop(), "the cron service stop")


@pytest.mark.asyncio
async def test_chat_cron_remove_of_an_idle_job_cancels_nothing(tmp_path: Any) -> None:
    svc = CronService(base_dir=tmp_path, on_job=AsyncMock())
    svc._sessions = _sessions()
    try:
        job = await svc.add_job_async("digest", "send the digest", every_secs=3600)
        cancel = AsyncMock()
        with patch("kiro_crew.sel.sel"), patch.object(svc, "cancel", cancel):
            reply = await cron_command_reply(f"cron remove {job.id}", svc, source="telegram")
        assert reply is not None and "Removed" in reply
        assert svc.get_job(job.id) is None
        cancel.assert_not_awaited()
    finally:
        await finished(svc.stop(), "the cron service stop")


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["one", "all"])
async def test_chat_cron_remove_still_reports_removed_when_the_cancel_raises(
    tmp_path: Any, which: str
) -> None:
    svc = CronService(base_dir=tmp_path, on_job=AsyncMock())
    svc._sessions = _sessions()
    try:
        job = await svc.add_job_async("digest", "send the digest", every_secs=3600)
        cancel = AsyncMock(side_effect=RuntimeError("kill failed"))
        target = job.id if which == "one" else "all"
        with (
            patch("kiro_crew.sel.sel"),
            patch.object(svc, "is_running", MagicMock(return_value=True)),
            patch.object(svc, "cancel", cancel),
        ):
            reply = await cron_command_reply(f"cron remove {target}", svc, source="slack")
        assert reply is not None and "Removed" in reply
        assert svc.get_job(job.id) is None
        cancel.assert_awaited_once_with(job.id, job_removed=True)
    finally:
        await finished(svc.stop(), "the cron service stop")
