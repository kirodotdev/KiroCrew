"""A cron store another process changed refreshes an open Schedule page.

``kirocrew cron add``, ``pause``, ``update``, ``remove`` and ``adopt`` write
``crons.json`` from the CLI's own process. The gateway reloads the file on its next
timer tick and no writer in the gateway announces that write, so the reload itself pushes
one ``crons`` refresh for an open Schedule page to read the list again.

Each test drives two real ``CronService`` objects on one ``tmp_path`` home: one stands
in for the gateway (it holds the refresh callback), the other for the CLI process.
"""

from __future__ import annotations

import asyncio
import threading

from kiro_crew.cron import CronService


def _service(tmp_path, monkeypatch) -> CronService:
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return CronService(base_dir=tmp_path)


def _gateway(tmp_path, monkeypatch) -> tuple[CronService, list[str]]:
    gateway = _service(tmp_path, monkeypatch)
    pushed: list[str] = []
    gateway.set_refresh_callback(pushed.append)
    return gateway, pushed


def test_a_job_added_by_another_process_pushes_one_crons_refresh(tmp_path, monkeypatch):
    gateway, pushed = _gateway(tmp_path, monkeypatch)
    cli = CronService(base_dir=tmp_path)

    cli.add_job(name="cli-job", message="say hi", every_secs=3600)
    gateway._tick_scan_locked()

    assert [job.name for job in gateway.list_jobs(include_disabled=True)] == ["cli-job"]
    assert pushed == ["crons"]

    gateway._tick_scan_locked()  # nothing changed since: no second frame
    assert pushed == ["crons"]


def test_a_pause_and_a_removal_by_another_process_each_push_once(tmp_path, monkeypatch):
    gateway, pushed = _gateway(tmp_path, monkeypatch)
    cli = CronService(base_dir=tmp_path)
    job = cli.add_job(name="cli-job", message="say hi", every_secs=3600)
    gateway._tick_scan_locked()
    del pushed[:]

    cli.enable_job(job.id, enabled=False)
    gateway._tick_scan_locked()
    assert pushed == ["crons"]

    cli.remove_job(job.id, actor="cli", source="cli")
    gateway._tick_scan_locked()
    assert pushed == ["crons", "crons"]


def test_the_gateways_own_save_pushes_nothing_from_the_reload_path(tmp_path, monkeypatch):
    """A write this process made records its digest, so the next sync is not a reload."""
    gateway, pushed = _gateway(tmp_path, monkeypatch)

    job = gateway.add_job(name="own-job", message="say hi", every_secs=3600)
    gateway._tick_scan_locked()
    gateway.enable_job(job.id, enabled=False)
    gateway._tick_scan_locked()
    gateway.list_jobs(include_disabled=True)
    gateway._synced_snapshot(include_disabled=True)

    assert pushed == []


def test_a_process_with_no_refresh_callback_reloads_silently(tmp_path, monkeypatch):
    """The CLI and MCP processes hold no callback: a reload there announces nothing."""
    reader = _service(tmp_path, monkeypatch)
    writer = CronService(base_dir=tmp_path)

    writer.add_job(name="cli-job", message="say hi", every_secs=3600)
    reader._tick_scan_locked()

    assert [job.name for job in reader.list_jobs(include_disabled=True)] == ["cli-job"]


def test_the_refresh_runs_on_the_gateway_loop_not_on_the_tick_worker(tmp_path, monkeypatch):
    """The dashboard's push writes to asyncio queues, which only the loop thread may touch."""
    gateway = _service(tmp_path, monkeypatch)
    cli = CronService(base_dir=tmp_path)
    calls: list[tuple[str, int]] = []
    gateway.set_refresh_callback(lambda kind: calls.append((kind, threading.get_ident())))

    async def tick_with_a_bound_loop() -> int:
        gateway._loop = asyncio.get_running_loop()
        cli.add_job(name="cli-job", message="say hi", every_secs=3600)
        await asyncio.to_thread(gateway._tick_scan_locked)
        await asyncio.sleep(0)  # let the handed-over call run
        return threading.get_ident()

    loop_thread = asyncio.run(tick_with_a_bound_loop())

    assert calls == [("crons", loop_thread)]


def test_a_closed_gateway_loop_drops_the_refresh_without_raising(tmp_path, monkeypatch):
    gateway, pushed = _gateway(tmp_path, monkeypatch)
    cli = CronService(base_dir=tmp_path)
    loop = asyncio.new_event_loop()
    loop.close()
    gateway._loop = loop

    cli.add_job(name="cli-job", message="say hi", every_secs=3600)
    gateway._tick_scan_locked()

    assert [job.name for job in gateway.list_jobs(include_disabled=True)] == ["cli-job"]
    assert pushed == []
