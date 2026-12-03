"""An app cron's ``auto_pause_after_failures`` in ``app.json`` reaches the registered job.

The scheduler pauses a job after 5 failed runs in a row. An app whose own recovery
depends on one job (Ops Mission Control's ``rotation-check`` re-arms its other jobs)
names its own limit on that cron entry, 0 for "never pause", and the field travels
manifest -> ``app-crons.json`` -> the cron SDK, and is re-applied like the other
manifest-owned fields when it changes.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import kiro_crew.apps.execution as execution_mod
from kiro_crew.apps.bridges import (
    _register_crons,
    load_app_cron_defs,
    register_app_crons_with_service,
)
from kiro_crew.apps.manifest import AppManifest, CronEntry
from kiro_crew.cron import _AUTO_PAUSE_THRESHOLD, CronService

APP = "limit-app"
SHORT = "re-arm"
NAME = f"{APP}/{SHORT}"


def _manifest(cron: dict) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "Limit App",
            "description": "x",
            "author": "t",
            "permissions": {"cron": True},
            "crons": [cron],
        }
    )


def _cron(**extra) -> dict:
    return {"name": SHORT, "every": 300, "message": "re-arm", "agent": "app-agent", **extra}


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """An isolated crew home with one installed app bundle."""
    root = tmp_path / "kirocrew-home"
    bundle = root / "apps" / APP
    bundle.mkdir(parents=True)
    (root / "crons").mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(root))
    (bundle / "app.json").write_text(
        json.dumps(
            {
                "name": APP,
                "version": "1.0.0",
                "displayName": "Limit App",
                "description": "x",
                "author": "t",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("kiro_crew.apps.bridges._registration_denied", lambda *a, **k: False)
    monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: True)
    return root


def _job(svc: CronService):
    jobs = [j for j in svc.list_jobs(include_disabled=True) if j.name == NAME]
    assert len(jobs) == 1, [j.name for j in svc.list_jobs(include_disabled=True)]
    return jobs[0]


def _run_scenario(home: Path, scenario):
    async def _go():
        svc = CronService(base_dir=home / "crons")
        await svc.start()
        try:
            return await scenario(svc)
        finally:
            await svc.stop()

    return asyncio.run(_go())


def _registered(home: Path, *manifests: AppManifest):
    """The job after each manifest in turn was written and registered."""

    async def scenario(svc):
        for manifest in manifests:
            _register_crons(APP, manifest)
            await register_app_crons_with_service(APP, svc)
        return _job(svc)

    return _run_scenario(home, scenario)


class TestDeclaredLimitReachesTheJob:
    def test_zero_registers_a_job_no_run_of_failures_pauses(self, home):
        manifest = _manifest(_cron(auto_pause_after_failures=0))
        assert manifest.validate() == []

        job = _registered(home, manifest)

        assert job.auto_pause_after_failures == 0
        for _ in range(_AUTO_PAUSE_THRESHOLD * 4):
            job.record_failure()
        assert job.enabled is True and job.auto_paused is False

    def test_absent_keeps_the_scheduler_default(self, home):
        job = _registered(home, _manifest(_cron()))

        assert job.auto_pause_after_failures == _AUTO_PAUSE_THRESHOLD
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            job.record_failure()
        assert job.auto_paused is True

    def test_bridge_writes_it_to_app_crons_json(self, home):
        _register_crons(APP, _manifest(_cron(auto_pause_after_failures=0)))
        (d,) = load_app_cron_defs(APP)
        assert d["auto_pause_after_failures"] == 0


class TestManifestParsing:
    def test_serializes_it_when_set_and_omits_it_when_unset(self):
        """``to_dict`` feeds the signed payload: an unset value must not change it."""
        d = CronEntry.from_dict(_cron(auto_pause_after_failures=0)).to_dict()
        assert d["auto_pause_after_failures"] == 0
        assert CronEntry.from_dict(d).auto_pause_after_failures == 0
        assert "auto_pause_after_failures" not in CronEntry.from_dict(_cron()).to_dict()

    def test_null_means_unset(self):
        entry = CronEntry.from_dict(_cron(auto_pause_after_failures=None))
        assert entry.auto_pause_after_failures is None
        assert entry.type_invalid_fields == []

    @pytest.mark.parametrize("bad", ["0", True, False, 0.5, [0], {"n": 0}])
    def test_a_non_integer_is_ignored_and_reported(self, bad):
        """``false`` and ``0.5`` must not read as 0, which turns the pause off."""
        entry = CronEntry.from_dict(_cron(auto_pause_after_failures=bad))
        assert entry.auto_pause_after_failures is None
        errors = _manifest(_cron(auto_pause_after_failures=bad)).validate()
        assert any("'auto_pause_after_failures' has the wrong JSON type" in e for e in errors)

    @pytest.mark.parametrize("bad", [-1, 10001])
    def test_out_of_range_is_a_manifest_error(self, bad):
        errors = _manifest(_cron(auto_pause_after_failures=bad)).validate()
        assert any("auto_pause_after_failures must be within" in e for e in errors)


class TestReRegistration:
    def test_an_author_adding_it_reaches_the_installed_job(self, home):
        job = _registered(home, _manifest(_cron()), _manifest(_cron(auto_pause_after_failures=0)))
        assert job.auto_pause_after_failures == 0

    def test_an_author_dropping_it_restores_the_default(self, home):
        job = _registered(home, _manifest(_cron(auto_pause_after_failures=0)), _manifest(_cron()))
        assert job.auto_pause_after_failures == _AUTO_PAUSE_THRESHOLD

    def test_a_persons_limit_survives_when_the_author_did_not_touch_it(self, home):
        async def scenario(svc):
            _register_crons(APP, _manifest(_cron()))
            await register_app_crons_with_service(APP, svc)
            assert await svc.update_job_async(_job(svc).id, auto_pause_after_failures=9)
            _register_crons(APP, _manifest(_cron(message="a new prompt")))
            await register_app_crons_with_service(APP, svc)
            return _job(svc)

        job = _run_scenario(home, scenario)
        assert job.message == "a new prompt"
        assert job.auto_pause_after_failures == 9

    def test_a_stamp_written_before_the_key_existed_keeps_a_hand_set_limit(self, home):
        async def scenario(svc):
            _register_crons(APP, _manifest(_cron()))
            await register_app_crons_with_service(APP, svc)
            job = _job(svc)
            older = ",".join(
                p
                for p in job.app_manifest_digest.split(",")
                if not p.startswith("auto_pause_after_failures=")
            )
            assert await svc.update_job_async(
                job.id, app_manifest_digest=older, auto_pause_after_failures=9
            )
            await register_app_crons_with_service(APP, svc)
            return _job(svc)

        assert _run_scenario(home, scenario).auto_pause_after_failures == 9
