"""``rotation-check`` runs as a script: one arm call every 300 seconds, no model turn.

The job is one fixed call whose usual answer is "nothing moved". An agent job pays for
a model turn per run before that answer is read, so the shipped manifest names a script
for it and the scheduler makes the call itself. These tests register the shipped bundle
with a real scheduler and run the shipped script against a fake ``ctx``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

import kiro_crew.apps.execution as execution_mod
from kiro_crew.apps.bridges import _register_crons, register_app_crons_with_service
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.cron import _AUTO_PAUSE_THRESHOLD, CronService
from kiro_crew.cron_service.service.run_execution import JOB_KIND_SCRIPT, job_kind

APP = "ops-mission-control"
SHIPPED = Path(__file__).resolve().parents[1]


class FakeCtx:
    """The two ``ctx`` calls the script makes, recorded."""

    def __init__(self, answer):
        self._answer = answer
        self.calls: list[tuple[str, str, dict]] = []
        self.notified: list[str] = []

    def call_tool(self, server, tool, args):
        self.calls.append((server, tool, args))
        return self._answer if isinstance(self._answer, str) else json.dumps(self._answer)

    def notify(self, text, **kwargs):
        self.notified.append(text)
        return {"ok": True}


@pytest.fixture()
def installed(tmp_path, monkeypatch):
    """An empty crew home; a built-in app's bundle is the shipped package directory."""
    root = tmp_path / "kirocrew-home"
    (root / "crons").mkdir(parents=True)
    (root / "apps" / APP).mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(root))
    monkeypatch.setattr("kiro_crew.apps.bridges._registration_denied", lambda *a, **k: False)
    monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: True)
    return root


def _registered_jobs(home: Path) -> dict:
    async def _go():
        svc = CronService(base_dir=home / "crons")
        await svc.start()
        try:
            _register_crons(APP, AppManifest.from_json_file(SHIPPED / "app.json"))
            await register_app_crons_with_service(APP, svc)
            return {j.name: j for j in svc.list_jobs(include_disabled=True)}
        finally:
            await svc.stop()

    with asyncio.Runner() as runner:
        return runner.run(_go())


class TestShippedManifestRegistersAScriptJob:
    def test_rotation_check_is_a_script_job_so_no_model_turn_starts(self, installed):
        job = _registered_jobs(installed)[f"{APP}/rotation-check"]

        assert job_kind(job) == JOB_KIND_SCRIPT, "an agent job spends a model turn per run"
        assert job.script == f"{SHIPPED / 'backend' / 'crons' / 'rotation_check.py'}:run"
        assert job.schedule.every_secs == 300
        assert job.enabled is True

    def test_no_run_of_failures_pauses_it(self, installed):
        """It is what re-arms the gated jobs: paused, nothing would ever resume them."""
        job = _registered_jobs(installed)[f"{APP}/rotation-check"]

        assert job.auto_pause_after_failures == 0
        for _ in range(_AUTO_PAUSE_THRESHOLD * 4):
            job.record_failure()
        assert job.enabled is True and job.auto_paused is False

    def test_the_other_jobs_are_still_agent_jobs_with_the_default_limit(self, installed):
        jobs = _registered_jobs(installed)
        others = {n: j for n, j in jobs.items() if n != f"{APP}/rotation-check"}

        assert {f"{APP}/dispatch", f"{APP}/reconcile"} <= set(others)
        for name, job in others.items():
            assert job_kind(job) != JOB_KIND_SCRIPT, name
            assert job.auto_pause_after_failures == _AUTO_PAUSE_THRESHOLD, name


@pytest.fixture()
def rotation_check():
    """The module the manifest's ``script`` names, loaded from its file as the launcher does."""
    entry = next(
        c
        for c in AppManifest.from_json_file(SHIPPED / "app.json").crons
        if c.name == "rotation-check"
    )
    assert entry.script, "rotation-check names no script, so each run is an agent turn"
    rel_path, func = entry.script.rsplit(":", 1)
    spec = importlib.util.spec_from_file_location("rotation_check_under_test", SHIPPED / rel_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert func == "run" and callable(module.run)
    return module


class TestTheScript:
    def test_it_makes_the_one_arm_call(self, rotation_check):
        ctx = FakeCtx({"ok": True, "changed": [], "tiers": {}})
        rotation_check.run(ctx)
        assert ctx.calls == [
            (
                "kirocrew-core",
                "ops_mission_control_api",
                {"method": "POST", "path": "/rotation/arm"},
            )
        ]

    @pytest.mark.parametrize("answer", [{"ok": True, "changed": []}, {"ok": True}])
    def test_nothing_changed_ends_quietly(self, rotation_check, answer):
        ctx = FakeCtx(answer)
        rotation_check.run(ctx)
        assert len(ctx.calls) == 1
        assert ctx.notified == []

    def test_a_transition_is_reported_once_naming_each_job(self, rotation_check):
        ctx = FakeCtx(
            {
                "ok": True,
                "changed": [
                    {"name": "ops-mission-control/dispatch", "enabled": True},
                    {"name": "ops-mission-control/handover", "enabled": False},
                ],
            }
        )
        rotation_check.run(ctx)
        assert ctx.notified == [
            "Ops Mission Control rotation check: resumed ops-mission-control/dispatch; "
            "paused ops-mission-control/handover."
        ]

    @pytest.mark.parametrize(
        "answer",
        [
            {"ok": False, "error": "scheduler unavailable"},
            {"error": "tool refused"},
            "not json",
            "[]",
        ],
    )
    def test_a_failed_arm_call_fails_the_run_and_reports_nothing(self, rotation_check, answer):
        """A raise records a failed run; the next tick tries again."""
        ctx = FakeCtx(answer)
        with pytest.raises(RuntimeError, match="rotation arm failed"):
            rotation_check.run(ctx)
        assert ctx.notified == []
