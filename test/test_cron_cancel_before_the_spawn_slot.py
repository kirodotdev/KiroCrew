"""A cancel that lands before a script or command run holds its spawn slot stops its payload.

``CronService.cancel()`` flags the run's claim (``_RunClaim.cancelled``) before its kill
call, then asks ``kill_running_process`` to stop the child. That kill can record a cancel
only against a job that is spawning or registered, so a cancel that lands while the job is
in neither registry was lost: in the checks ahead of the slot, in the preparation, before
the worker took its hand-off claim, or between the two attempts of the config-save rerun.
The script then started under a row that said ``cancelled``.

The gateway's cron callbacks now read that claim on the loop (``RUN_CLAIM``,
``_run_cancelled_reader``) and hand the runner a predicate, which the runner asks beside
the spawn registry right before it spawns (``_cancel_recorded``). These tests drive that
glue for real: a ``CronService`` whose callback is the gateway's own ``_cron_run_script``
or ``_cron_run_command`` on a stub orchestrator, the real cron pool, the real claim
hand-off and the vet seam, and the real runner with one step parked. The runner starts no
child and returns ``cancelled``. A run nobody cancelled still spawns (the control).

On ``main`` every order but two fails: the command runner's preparation, where its slot
already records the cancel, and the control.
"""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cron_gate_pool_stub import run_gate_inline
from cron_gateway_integration_helpers import _make_gw
from cron_script_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cron_caller_is_named,
    _crons_dir_tracks_patched_home,
)

import kiro_crew.slack.gateway as gw_mod
from kiro_crew import cron_script, platform_compat
from kiro_crew.cron import CronService
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = [
    pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX kill path only"),
    pytest.mark.xdist_group(name="cron_cancel_before_the_spawn_slot"),
]

#: Plain stand-ins for the sandbox wrap and the cgroup scope, so no OS sandbox is probed.
_PLAIN = {
    "wrap_argv": lambda argv, **_kw: (list(argv), None),
    "cgroup_scope_argv": lambda argv: list(argv),
}
_CANCELLED = {"status": "cancelled", "error": "Cancelled by user"}


class _Gate:
    """A step parked on its ``park_on``-th call until the test releases it; never, when None.
    With ``post`` the park follows the step instead of preceding it."""

    def __init__(self, inner, park_on: int | None = 1, post: bool = False) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self._inner = inner
        self._park_on = park_on
        self._post = post
        self._calls = 0

    def __call__(self, *args, **kwargs):
        self._calls += 1
        parked = self._calls == self._park_on
        if parked and not self._post:
            self._park()
        result = self._inner(*args, **kwargs)
        if parked and self._post:
            self._park()
        return result

    def _park(self) -> None:
        self.entered.set()
        assert self.release.wait(default_timeout()), "the test never released the step"


@pytest.fixture
def rig(tmp_path, monkeypatch, posix_test_shell):
    """The gateway's cron callbacks on a stub orchestrator, over the real pool and runner."""
    monkeypatch.chdir(tmp_path)
    # The launcher child imports kiro_crew from this checkout when a run does spawn.
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    for name, plain in _PLAIN.items():
        monkeypatch.setattr(cron_script, name, plain)
    monkeypatch.setattr(cron_script, "_resolve_command_shell", lambda: posix_test_shell)
    gw = _make_gw()
    gw._alert_cron_failure = AsyncMock()
    gw._deliver_script_result = AsyncMock()
    gw._live_internal_secret = lambda: ""
    monkeypatch.setattr(gw_mod, "sel", MagicMock(name="sel"))
    monkeypatch.setattr(gw_mod, "_await_cron_fire_time_gate", AsyncMock(return_value=(None, False)))
    # The fire-time check is stubbed above, so its shared gate pool is stood in too.
    monkeypatch.setattr(gw_mod, "run_in_cron_gate_pool", run_gate_inline)
    # The claim-time vet passes; the hand-off cases arm it to park. Its own budget
    # is not under test here, so a parked vet never trips it.
    vet = _Gate(lambda job: "", park_on=None)
    monkeypatch.setattr(gw_mod, "vet_job_at_fire_time", vet)
    monkeypatch.setattr(gw_mod, "claim_vet_bound", lambda job: default_timeout())
    spawns: list = []
    real_popen = cron_script.popen_limited

    def recording_popen(*args, **kwargs):
        spawns.append(args[0])
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(cron_script, "popen_limited", recording_popen)
    results: list[dict] = []
    ended = threading.Event()

    def recorded(real):
        def run(*args, **kwargs):
            try:
                result = real(*args, **kwargs)
                results.append(result)
                return result
            finally:
                ended.set()

        return run

    monkeypatch.setattr(gw_mod, "run_script_sandboxed", recorded(cron_script.run_script_sandboxed))
    monkeypatch.setattr(
        gw_mod, "run_command_sandboxed", recorded(cron_script.run_command_sandboxed)
    )
    crons = tmp_path / ".kirocrew" / "crons"
    crons.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(
        gw=gw, vet=vet, spawns=spawns, results=results, ended=ended, crons=crons, tmp=tmp_path
    )


def _script(rig, body: str) -> str:
    script = rig.crons / "prep.py"
    script.write_text("import os\n\n\ndef run(ctx):\n" + body, encoding="utf-8")
    return f"{script}:run"


def _marker_script(rig) -> tuple[str, Path]:
    marker = rig.tmp / "ran"
    return _script(rig, f"    open({str(marker)!r}, 'w').close()\n"), marker


async def _cancel_while_parked(svc: CronService, job_id: str, gate: _Gate) -> bool:
    await async_wait_until(
        gate.entered.is_set, describe=lambda: "the run never reached the parked step"
    )
    try:
        return await svc.cancel(job_id)
    finally:
        gate.release.set()


async def _rows(rig, svc: CronService, job_id: str) -> list[str]:
    await async_wait_until(
        rig.ended.is_set, describe=lambda: f"the runner never returned: {rig.results}"
    )
    await async_wait_until(lambda: not svc.is_running(job_id), describe=lambda: "still running")

    async def _written():
        rows, _ = await svc._history.get_job_history(job_id)
        return rows or None

    rows = await async_wait_until(_written, describe=lambda: "no history row yet")
    return [r["status"] for r in rows]


def _assert_stopped(rig, cancelled: bool, statuses: list[str], job_id: str) -> None:
    assert cancelled is True
    assert statuses == ["cancelled"]
    assert rig.spawns == [], "the cancelled payload was launched after cancel() answered True"
    assert rig.results == [_CANCELLED], rig.results
    assert job_id not in cron_script._SPAWNING_JOBS
    assert job_id not in cron_script._CANCELLED_PROC_JOBS
    assert job_id not in cron_script._RUNNING_PROCS


def _hand_off_order(rig, monkeypatch) -> None:
    """Force the hand-off order: the kill check runs while the worker is still in the
    vet, the worker then takes its hand-off claim, and the abandon comes after it."""
    claimed = threading.Event()

    rig.vet._park_on = 1

    class _SignallingHandoff(gw_mod._ClaimHandoff):
        def claim(self) -> bool:
            taken = super().claim()
            claimed.set()
            return taken

    monkeypatch.setattr(gw_mod, "_ClaimHandoff", _SignallingHandoff)
    real_kill = cron_script.kill_running_process

    def kill_then_let_the_worker_claim(job_id: str) -> bool:
        answer = real_kill(job_id)  # nothing to record: the job is in neither registry
        rig.vet.release.set()
        assert claimed.wait(default_timeout()), "the worker never took its hand-off claim"
        return answer

    monkeypatch.setattr(cron_script, "kill_running_process", kill_then_let_the_worker_claim)


@pytest.mark.asyncio
@pytest.mark.parametrize("seam", ["_default_temp_dir", "wrap_argv", "_begin_spawn"])
async def test_a_cancel_before_the_script_s_slot_stops_the_script(rig, monkeypatch, seam):
    """The checks ahead of the slot (``_default_temp_dir``) and the preparation
    (``wrap_argv``): the job is in neither registry when the cancel lands. The slot
    claim itself (``_begin_spawn``, parked right after it): the slot records the
    cancel, and the read right before the spawn honours it without launching."""
    spec, marker = _marker_script(rig)
    svc = CronService(base_dir=rig.tmp, on_job=rig.gw._cron_run_script)
    job = await svc.add_job_async("prep", "x", every_secs=300, script=spec)
    gate = _Gate(_PLAIN.get(seam) or getattr(cron_script, seam), post=seam == "_begin_spawn")
    monkeypatch.setattr(cron_script, seam, gate)

    assert svc.trigger_run(job.id)
    cancelled = await _cancel_while_parked(svc, job.id, gate)

    _assert_stopped(rig, cancelled, await _rows(rig, svc, job.id), job.id)
    assert not marker.exists(), "the cancelled script ran and wrote its marker"


@pytest.mark.asyncio
async def test_a_cancel_whose_kill_ran_before_the_hand_off_claim_stops_the_script(rig, monkeypatch):
    spec, marker = _marker_script(rig)
    svc = CronService(base_dir=rig.tmp, on_job=rig.gw._cron_run_script)
    job = await svc.add_job_async("prep", "x", every_secs=300, script=spec)
    _hand_off_order(rig, monkeypatch)

    assert svc.trigger_run(job.id)
    cancelled = await _cancel_while_parked(svc, job.id, rig.vet)

    _assert_stopped(rig, cancelled, await _rows(rig, svc, job.id), job.id)
    assert not marker.exists()


@pytest.mark.asyncio
async def test_a_cancel_between_the_rerun_s_two_attempts_stops_the_second(rig, monkeypatch):
    """The first attempt's child exits non-zero and the sandbox pin says a config save
    refused its launch, so ``_once_more_after_a_config_save`` runs the script again; the
    cancel lands while the second attempt is still in its checks."""
    count = rig.tmp / "count"
    spec = _script(rig, f"    open({str(count)!r}, 'a').write('x')\n    os._exit(3)\n")
    svc = CronService(base_dir=rig.tmp, on_job=rig.gw._cron_run_script)
    job = await svc.add_job_async("prep", "x", every_secs=300, script=spec)
    refusals = iter([True])
    monkeypatch.setattr(
        cron_script, "refused_by_config_save", lambda *a, **k: next(refusals, False)
    )
    gate = _Gate(cron_script.verified_body, park_on=2)  # the second attempt's integrity check
    monkeypatch.setattr(cron_script, "verified_body", gate)

    assert svc.trigger_run(job.id)
    cancelled = await _cancel_while_parked(svc, job.id, gate)
    statuses = await _rows(rig, svc, job.id)

    assert cancelled is True
    assert statuses == ["cancelled"]
    assert len(rig.spawns) == 1, "the second attempt was launched after cancel() answered True"
    assert count.read_text(encoding="utf-8") == "x", "the script body ran more than once"
    assert rig.results == [_CANCELLED], rig.results


@pytest.mark.asyncio
async def test_a_cancel_whose_kill_ran_before_the_hand_off_claim_stops_the_command(
    rig, monkeypatch
):
    marker = rig.tmp / "ran"
    svc = CronService(base_dir=rig.tmp, on_job=rig.gw._cron_run_command)
    job = await svc.add_job_async("prep", "x", every_secs=300, command=f"touch {marker}")
    _hand_off_order(rig, monkeypatch)

    assert svc.trigger_run(job.id)
    cancelled = await _cancel_while_parked(svc, job.id, rig.vet)
    statuses = await _rows(rig, svc, job.id)

    assert cancelled is True
    assert statuses == ["cancelled"]
    assert rig.spawns == []
    assert rig.results == [{"status": "cancelled", "output": "Cancelled by user", "exit_code": -1}]
    assert not marker.exists()


@pytest.mark.asyncio
async def test_a_cancel_in_the_command_s_preparation_is_recorded_by_its_slot(rig, monkeypatch):
    """The command runner claims its slot before its shell probe, so a cancel in its
    preparation is recorded there; passes on ``main`` and pins that the claim read beside
    it changes nothing for a cancel the registry already holds."""
    marker = rig.tmp / "ran"
    svc = CronService(base_dir=rig.tmp, on_job=rig.gw._cron_run_command)
    job = await svc.add_job_async("prep", "x", every_secs=300, command=f"touch {marker}")
    gate = _Gate(_PLAIN["wrap_argv"])
    monkeypatch.setattr(cron_script, "wrap_argv", gate)

    assert svc.trigger_run(job.id)
    cancelled = await _cancel_while_parked(svc, job.id, gate)
    statuses = await _rows(rig, svc, job.id)

    assert cancelled is True
    assert statuses == ["cancelled"]
    assert rig.spawns == []
    assert not marker.exists()


@pytest.mark.asyncio
async def test_a_run_nobody_cancelled_still_spawns_and_succeeds(rig):
    """The control: with a claim reader handed down and no cancel, the script runs."""
    spec, marker = _marker_script(rig)
    svc = CronService(base_dir=rig.tmp, on_job=rig.gw._cron_run_script)
    job = await svc.add_job_async("prep", "x", every_secs=300, script=spec)

    assert svc.trigger_run(job.id)
    statuses = await _rows(rig, svc, job.id)

    assert statuses == ["success"]
    assert len(rig.spawns) == 1
    assert marker.exists(), "the uncancelled script did not run"
    assert rig.results == [{"status": "ok"}], rig.results
    stored = svc.get_job(job.id)
    assert stored is not None and stored.last_status == "ok"
