"""An app update removes the manifest cron jobs its new version does not declare.

Every update route (both branches of ``apply_app_update``, the registry install
routes over an installed app, the automatic updater) ends in
``_resync_app_crons_after_update``. Registration walks only the new manifest's
entries, so the resync retires the jobs of dropped entries before it registers;
otherwise they stay in the store and keep firing, across restarts too.

What an update keeps is pinned beside it: a still-declared job keeps its id and
the person's pause, a job the app made at runtime through ``ctx.cron`` is the
app's own, and a declared job whose ``command`` changed is left for a disable and
enable as the manifest reference says. Every scenario runs against a real
``CronService`` on an isolated home.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

import kiro_crew.apps.execution as execution_mod
from kiro_crew.apps.bridges import (
    _deregister_crons,
    _register_crons,
    register_app_crons_with_service,
)
from kiro_crew.apps.cron_sdk import CronSDK
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.routes import _resync_app_crons_after_update
from kiro_crew.cron import CronService, CronStoreBusy

pytestmark = pytest.mark.usefixtures("command_crons_run_here")

APP = "upd-app"
KEPT = f"{APP}/digest"
DROPPED = f"{APP}/cleanup"
RUNTIME = f"{APP}/made-at-runtime"


def _manifest_dict(*crons: dict) -> dict:
    return {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Update App",
        "description": "x",
        "author": "t",
        "permissions": {"cron": True},
        "crons": list(crons),
    }


def _manifest(*crons: dict) -> AppManifest:
    return AppManifest.from_dict(_manifest_dict(*crons))


def _digest(**extra) -> dict:
    return {"name": "digest", "every": 600, "message": "digest", "agent": "app-agent", **extra}


def _cleanup() -> dict:
    return {"name": "cleanup", "every": 600, "message": "clean up", "agent": "app-agent"}


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """An isolated crew home with one installed app bundle."""
    root = tmp_path / "kirocrew-home"
    bundle = root / "apps" / APP
    bundle.mkdir(parents=True)
    (root / "crons").mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(root))
    (bundle / "app.json").write_text(json.dumps(_manifest_dict()), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.apps.bridges._registration_denied", lambda *a, **k: False)
    monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: True)
    return root


def _write_version(*crons: dict) -> None:
    """Replace the app's manifest and cron file the way an update's copy and re-register do."""
    _app_json().write_text(json.dumps(_manifest_dict(*crons)), encoding="utf-8")
    _deregister_crons(APP)
    _register_crons(APP, _manifest(*crons))


def _app_json() -> Path:
    return Path(os.environ["KIROCREW_HOME"]) / "apps" / APP / "app.json"


def _jobs(svc: CronService) -> dict[str, tuple[str, bool]]:
    """name -> (id, enabled) for every job the app owns."""
    return {
        j.name: (j.id, j.enabled)
        for j in svc.list_jobs(include_disabled=True)
        if j.created_by == f"app:{APP}"
    }


def _run(home: Path, scenario):
    async def _go():
        svc = CronService(base_dir=home / "crons")
        await svc.start()
        try:
            return await scenario(svc)
        finally:
            await svc.stop()

    return asyncio.run(_go())


async def _install_v1(svc: CronService) -> dict[str, tuple[str, bool]]:
    """v1 declares digest and cleanup, the app adds a job at runtime, the person pauses digest."""
    _write_version(_digest(), _cleanup())
    await register_app_crons_with_service(APP, svc)
    await CronSDK(APP, svc).add_job_async(
        RUNTIME, "made by on_startup", every_secs=3600, agent="app-agent"
    )
    assert await svc.enable_job_async(_jobs(svc)[KEPT][0], False)
    return _jobs(svc)


def test_an_update_removes_the_cron_its_new_version_dropped(home):
    async def scenario(svc):
        before = await _install_v1(svc)
        _write_version(_digest())
        refused = await _resync_app_crons_after_update(svc, APP, "test")
        return before, _jobs(svc), refused

    before, after, refused = _run(home, scenario)

    assert set(before) == {KEPT, DROPPED, RUNTIME}
    assert set(after) == {KEPT, RUNTIME}, "only the dropped manifest job leaves"
    assert after[KEPT] == (before[KEPT][0], False), "same id, and the person's pause stays"
    assert after[RUNTIME] == before[RUNTIME], "the app's own runtime job is not the update's"
    assert refused == []

    # A fresh scheduler on the same store, as after a gateway restart.
    restarted = _run(home, lambda svc: asyncio.sleep(0, result=_jobs(svc)))
    assert set(restarted) == {KEPT, RUNTIME}


def test_an_update_to_a_version_with_no_crons_removes_every_manifest_job(home):
    async def scenario(svc):
        await _install_v1(svc)
        _write_version()
        await _resync_app_crons_after_update(svc, APP, "test")
        return _jobs(svc)

    assert set(_run(home, scenario)) == {RUNTIME}


def test_an_update_leaves_a_changed_command_to_a_disable_and_enable(home):
    """The scheduler takes a command at creation only. An update reports the
    change and keeps the job; it does not recreate it."""

    def _cmd(command: str) -> dict:
        return {"name": "digest", "every": 600, "command": command}

    async def scenario(svc):
        _write_version(_cmd("echo one"))
        await register_app_crons_with_service(APP, svc)
        before = _jobs(svc)
        _write_version(_cmd("echo two"))
        await _resync_app_crons_after_update(svc, APP, "test")
        live = {j.name: j for j in svc.list_jobs(include_disabled=True)}
        return before, _jobs(svc), live[KEPT].command

    before, after, command = _run(home, scenario)

    assert after[KEPT][0] == before[KEPT][0]
    assert command == "echo one"


def test_an_unreadable_cron_file_does_not_read_as_no_crons(home):
    """The declared names come from the manifest, so a torn ``app-crons.json``
    (which registration reads as "no crons") removes only the dropped job."""

    async def scenario(svc):
        await _install_v1(svc)
        _write_version(_digest())
        (home / "apps" / APP / "app-crons.json").write_text("{torn", encoding="utf-8")
        await _resync_app_crons_after_update(svc, APP, "test")
        return _jobs(svc)

    assert set(_run(home, scenario)) == {KEPT, RUNTIME}


def test_an_unreadable_manifest_removes_nothing(home):
    async def scenario(svc):
        before = await _install_v1(svc)
        _write_version(_digest())
        _app_json().write_text("{torn", encoding="utf-8")
        await _resync_app_crons_after_update(svc, APP, "test")
        return before, _jobs(svc)

    before, after = _run(home, scenario)
    assert after == before


def test_a_removal_that_fails_is_reported_and_registration_still_runs(home, monkeypatch):
    async def scenario(svc):
        await _install_v1(svc)
        _write_version(_digest(), _cleanup(), {**_cleanup(), "name": "added"})

        async def busy(*_a, **_k):
            raise CronStoreBusy("held by another writer")

        monkeypatch.setattr(svc, "remove_jobs_by_owner", busy)
        refused = await _resync_app_crons_after_update(svc, APP, "test")
        return refused, _jobs(svc)

    refused, after = _run(home, scenario)
    assert len(refused) == 1 and "were not removed" in refused[0], refused
    assert f"{APP}/added" in after, "registration still ran"


@pytest.mark.parametrize("crons", [_digest(), [None], ["digest"]], ids=["object", "null", "string"])
def test_a_crons_field_that_is_not_a_list_of_objects_removes_nothing(home, crons):
    """The manifest parser reads a present non-list ``crons`` as no crons, and drops
    a member that is not an object; neither is the author dropping every entry."""

    async def scenario(svc):
        before = await _install_v1(svc)
        broken = {**_manifest_dict(), "crons": crons}
        _app_json().write_text(json.dumps(broken), encoding="utf-8")
        _deregister_crons(APP)
        _register_crons(APP, AppManifest.from_dict(broken))
        await _resync_app_crons_after_update(svc, APP, "test")
        return before, _jobs(svc)

    before, after = _run(home, scenario)
    assert after == before
