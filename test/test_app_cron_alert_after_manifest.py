"""An app cron's ``alert_after_failures`` in ``app.json`` reaches the registered job.

The scheduler sends a failure alert on the first failed run. An app whose job
runs often enough that the next run retries a missed one names a higher count
on that cron entry, and the field travels manifest -> ``app-crons.json`` -> the
cron SDK, and is re-applied like the other manifest-owned fields when it changes.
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
from kiro_crew.cron import _ALERT_AFTER_DEFAULT, CronService

APP = "alert-app"
SHORT = "tick"
NAME = f"{APP}/{SHORT}"


def _manifest(cron: dict) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "Alert App",
            "description": "x",
            "author": "t",
            "permissions": {"cron": True},
            "crons": [cron],
        }
    )


def _cron(**extra) -> dict:
    return {"name": SHORT, "every": 600, "message": "tick", "agent": "app-agent", **extra}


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
                "displayName": "Alert App",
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


class TestDeclaredCountReachesTheJob:
    def test_a_declared_count_is_the_jobs_alert_limit(self, home):
        manifest = _manifest(_cron(alert_after_failures=3))
        assert manifest.validate() == []

        job = _registered(home, manifest)

        assert job.alert_after_failures == 3
        assert job.alert_after_limit() == 3

    def test_absent_keeps_the_scheduler_default(self, home):
        job = _registered(home, _manifest(_cron()))
        assert job.alert_after_limit() == _ALERT_AFTER_DEFAULT

    def test_bridge_writes_it_to_app_crons_json(self, home):
        _register_crons(APP, _manifest(_cron(alert_after_failures=3)))
        (d,) = load_app_cron_defs(APP)
        assert d["alert_after_failures"] == 3


class TestManifestParsing:
    def test_serializes_it_when_set_and_omits_it_when_unset(self):
        """``to_dict`` feeds the signed payload: an unset value must not change it."""
        d = CronEntry.from_dict(_cron(alert_after_failures=3)).to_dict()
        assert d["alert_after_failures"] == 3
        assert CronEntry.from_dict(d).alert_after_failures == 3
        assert "alert_after_failures" not in CronEntry.from_dict(_cron()).to_dict()

    def test_null_means_unset(self):
        entry = CronEntry.from_dict(_cron(alert_after_failures=None))
        assert entry.alert_after_failures is None
        assert entry.type_invalid_fields == []

    @pytest.mark.parametrize("bad", ["2", True, 2.5, [2], {"n": 2}])
    def test_a_non_integer_is_ignored_and_reported(self, bad):
        entry = CronEntry.from_dict(_cron(alert_after_failures=bad))
        assert entry.alert_after_failures is None
        errors = _manifest(_cron(alert_after_failures=bad)).validate()
        assert any("'alert_after_failures' has the wrong JSON type" in e for e in errors)

    @pytest.mark.parametrize("bad", [0, -1, 10001])
    def test_out_of_range_is_a_manifest_error(self, bad):
        errors = _manifest(_cron(alert_after_failures=bad)).validate()
        assert any("alert_after_failures must be within" in e for e in errors)


class TestReRegistration:
    def test_an_author_adding_it_reaches_the_installed_job(self, home):
        job = _registered(home, _manifest(_cron()), _manifest(_cron(alert_after_failures=3)))
        assert job.alert_after_failures == 3

    def test_an_author_changing_it_reaches_the_installed_job(self, home):
        job = _registered(
            home,
            _manifest(_cron(alert_after_failures=3)),
            _manifest(_cron(alert_after_failures=6)),
        )
        assert job.alert_after_failures == 6

    def test_an_author_dropping_it_restores_the_default(self, home):
        job = _registered(home, _manifest(_cron(alert_after_failures=3)), _manifest(_cron()))
        assert job.alert_after_failures == _ALERT_AFTER_DEFAULT

    def test_a_persons_count_survives_when_the_author_did_not_touch_it(self, home):
        async def scenario(svc):
            _register_crons(APP, _manifest(_cron()))
            await register_app_crons_with_service(APP, svc)
            assert await svc.update_job_async(_job(svc).id, alert_after_failures=4)
            _register_crons(APP, _manifest(_cron(message="a new prompt")))
            await register_app_crons_with_service(APP, svc)
            return _job(svc)

        job = _run_scenario(home, scenario)
        assert job.message == "a new prompt"
        assert job.alert_after_failures == 4

    def test_a_stamp_written_before_the_key_existed_keeps_a_hand_set_count(self, home):
        async def scenario(svc):
            _register_crons(APP, _manifest(_cron()))
            await register_app_crons_with_service(APP, svc)
            job = _job(svc)
            older = ",".join(
                p
                for p in job.app_manifest_digest.split(",")
                if not p.startswith("alert_after_failures=")
            )
            assert await svc.update_job_async(
                job.id, app_manifest_digest=older, alert_after_failures=4
            )
            await register_app_crons_with_service(APP, svc)
            return _job(svc)

        assert _run_scenario(home, scenario).alert_after_failures == 4
