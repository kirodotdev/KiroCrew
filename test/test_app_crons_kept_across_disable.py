"""An app cron's id and pause survive the app's disable and enable (``kept_app_crons``).

A disable records the id, pause, hook kind and run generation of each manifest job it
removes; the next enable rebuilds the job from them. Each test below is one way the
record could carry the wrong state, lose an entry, or hand it to the wrong job.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import inspect
import json
from collections.abc import AsyncIterator

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401
from app_bridges_helpers import _make_app_source
from test_app_cron_hook_job import _hook_cron, _hook_manifest
from test_app_cron_manifest_resync import APP as HOOK_APP
from test_app_cron_manifest_resync import _run_scenario, home  # noqa: F401

from kiro_crew.apps import bridges_crons
from kiro_crew.apps.bridges import (
    _deregister_crons,
    _register_crons,
    deregister_app_crons_from_service,
    register_app_crons_with_service,
)
from kiro_crew.apps.cron_sdk import CronSDK
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, install_app, uninstall_app
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.cron import CronService

pytestmark = pytest.mark.usefixtures("command_crons_run_here")

APP = "test-app"
NAME = f"{APP}/refresh"
REFRESH = {"name": "refresh", "every": 3600, "agent": "my-agent", "message": "go"}
NIGHTLY = {"name": "nightly", "every": 7200, "agent": "my-agent", "message": "go"}


def _kept():
    """The record module, imported here so this file still collects without the change."""
    from kiro_crew.apps import kept_app_crons

    return kept_app_crons


def _install(tmp_path, app_env, crons=(REFRESH,)) -> None:
    install_app(_make_app_source(tmp_path, crons=list(crons)))
    manifest_path = app_env["home"] / "apps" / APP / APP_MANIFEST_FILENAME
    _register_crons(APP, AppManifest.from_json_file(manifest_path))


def _jobs(svc: CronService, name: str = NAME) -> list:
    return [j for j in svc.list_jobs(include_disabled=True) if j.name == name]


async def _stored(svc: CronService, name: str = NAME) -> list:
    return [j for j in await svc.list_jobs_async(True) if j.name == name]


@contextlib.asynccontextmanager
async def _service(app_env) -> AsyncIterator[CronService]:
    svc = CronService(base_dir=app_env["home"] / "crons")
    await svc.start()
    try:
        yield svc
    finally:
        await svc.stop()


async def _paused_then_disabled(svc: CronService):
    await register_app_crons_with_service(APP, svc)
    (job,) = _jobs(svc)
    assert await svc.enable_job_async(job.id, False)
    await deregister_app_crons_from_service(APP, svc)
    return job


def test_an_app_cannot_name_the_id_of_the_job_it_adds() -> None:
    assert "job_id" not in inspect.signature(CronSDK.add_job_if_absent_async).parameters


@pytest.mark.asyncio
async def test_an_id_another_job_holds_is_not_given_twice(app_env) -> None:
    async with _service(app_env) as svc:
        held = await svc.add_job_async(name="mine", message="m", every_secs=3600)
        job = await svc.add_job_if_absent_async(
            lambda _j: False, name="other", message="m", every_secs=3600, job_id=held.id
        )
        ids = [j.id for j in await svc.list_jobs_async(True)]
    assert job is not None and job.id != held.id
    assert len(ids) == len(set(ids)) == 2


@pytest.mark.asyncio
async def test_disable_keeps_the_pause_the_store_holds(tmp_path, app_env) -> None:
    _install(tmp_path, app_env)
    async with _service(app_env) as svc:
        await register_app_crons_with_service(APP, svc)
        (job,) = _jobs(svc)
        cli = CronService(base_dir=app_env["home"] / "crons")  # another process
        assert await cli.enable_job_async(job.id, False)
        assert _jobs(svc)[0].user_paused is False, "this service has not seen the pause"
        assert await deregister_app_crons_from_service(APP, svc) == 1
    assert _kept().read(APP)[NAME]["paused"] is True


@pytest.mark.asyncio
async def test_a_second_disable_keeps_an_entry_still_owed(tmp_path, app_env, monkeypatch) -> None:
    _install(tmp_path, app_env, crons=(REFRESH, NIGHTLY))
    real = bridges_crons._manifest_job_fields

    def refuse_refresh(d, **kw):
        if d.get("name") == NAME:
            raise ValueError("its script is missing")
        return real(d, **kw)

    async with _service(app_env) as svc:
        first = await _paused_then_disabled(svc)
        monkeypatch.setattr(bridges_crons, "_manifest_job_fields", refuse_refresh)
        await register_app_crons_with_service(APP, svc)
        assert not _jobs(svc) and _jobs(svc, f"{APP}/nightly")
        await deregister_app_crons_from_service(APP, svc)
        monkeypatch.setattr(bridges_crons, "_manifest_job_fields", real)
        await register_app_crons_with_service(APP, svc)
        (back,) = _jobs(svc)
    assert (back.id, back.user_paused) == (first.id, True)


@pytest.mark.asyncio
async def test_an_enable_rebuilds_a_job_its_cache_still_lists(tmp_path, app_env) -> None:
    _install(tmp_path, app_env)
    async with _service(app_env) as svc:
        await register_app_crons_with_service(APP, svc)
        (job,) = _jobs(svc)
        cli = CronService(base_dir=app_env["home"] / "crons")  # a CLI disable
        assert await deregister_app_crons_from_service(APP, cli) == 1
        assert _jobs(svc), "this service has not seen the removal"
        await register_app_crons_with_service(APP, svc)
        back = await _stored(svc)
    assert [j.id for j in back] == [job.id]
    assert _kept().read(APP) == {}


@pytest.mark.asyncio
async def test_an_unreadable_record_defers_the_rebuild(tmp_path, app_env) -> None:
    _install(tmp_path, app_env)
    async with _service(app_env) as svc:
        await _paused_then_disabled(svc)
        path = _kept()._path(APP)
        path.write_text("{not json", encoding="utf-8")
        refused: list[str] = []
        assert await register_app_crons_with_service(APP, svc, refused) == []
        assert not await _stored(svc)
    assert path.read_text(encoding="utf-8") == "{not json"
    assert len(refused) == 1 and NAME in refused[0]


@pytest.mark.asyncio
async def test_a_record_from_another_install_is_not_used(tmp_path, app_env, monkeypatch) -> None:
    _install(tmp_path, app_env)
    async with _service(app_env) as svc:
        job = await _paused_then_disabled(svc)
        monkeypatch.setattr(_kept(), "_installed_at", lambda _app: "a later install")
        await register_app_crons_with_service(APP, svc)
        (back,) = _jobs(svc)
    assert back.id != job.id and back.enabled is True


@pytest.mark.asyncio
async def test_an_uninstall_drops_the_record(tmp_path, app_env) -> None:
    _install(tmp_path, app_env)
    async with _service(app_env) as svc:
        await _paused_then_disabled(svc)
    assert _kept().read(APP)[NAME]["paused"] is True
    assert (await asyncio.to_thread(uninstall_app, APP)).ok
    assert not _kept()._path(APP).exists()


@pytest.mark.asyncio
async def test_an_apps_own_remove_all_removes_its_jobs_and_keeps_none(tmp_path, app_env) -> None:
    _install(tmp_path, app_env)
    async with _service(app_env) as svc:
        own = CronSDK(APP, svc)  # the app's ctx.cron, not the manifest bridge's
        assert getattr(own, "_removed_rows", "unset") is None, "an app's SDK collects no rows"
        await own.add_job_async(f"{APP}/own", "go", every_secs=3600, agent="my-agent")
        assert await own.remove_all_async() == 1
        assert not await _stored(svc, f"{APP}/own")
    assert _kept().read(APP) == {}


@pytest.mark.asyncio
async def test_a_version_declaring_no_crons_drops_the_record(tmp_path, app_env) -> None:
    _install(tmp_path, app_env)
    async with _service(app_env) as svc:
        await _paused_then_disabled(svc)
        manifest_path = app_env["home"] / "apps" / APP / APP_MANIFEST_FILENAME
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_path.write_text(json.dumps({**raw, "crons": []}), encoding="utf-8")
        _deregister_crons(APP)
        assert await register_app_crons_with_service(APP, svc) == []
    assert _kept().read(APP) == {}


@pytest.mark.asyncio
async def test_disable_keeps_a_legacy_unstamped_manifest_job(tmp_path, app_env) -> None:
    _install(tmp_path, app_env)
    async with _service(app_env) as svc:
        await register_app_crons_with_service(APP, svc)
        (job,) = _jobs(svc)
        assert await svc.enable_job_async(job.id, False)
        assert await svc.update_job_async(job.id, app_manifest_digest="")
        await CronSDK(APP, svc).add_job_async(f"{APP}/own", "go", every_secs=3600, agent="my-agent")
        assert await deregister_app_crons_from_service(APP, svc) == 2
    kept = _kept().read(APP)
    assert set(kept) == {NAME}
    assert (kept[NAME]["id"], kept[NAME]["paused"]) == (job.id, True)


@pytest.mark.asyncio
async def test_a_run_of_the_removed_job_does_not_land_on_the_rebuilt_one(tmp_path, app_env) -> None:
    _install(tmp_path, app_env)
    async with _service(app_env) as svc:
        await register_app_crons_with_service(APP, svc)
        (job,) = _jobs(svc)
        record = copy.deepcopy(job)
        record.run_generation = job.run_generation + 1
        record.last_status, record.last_error = "error", "the removed job's run"
        svc._hold_run_record(job, record)  # its merge still waits for the store lock
        await deregister_app_crons_from_service(APP, svc)
        await register_app_crons_with_service(APP, svc)
        await asyncio.to_thread(svc._merge_job_result, record)
        (back,) = await _stored(svc)
    assert back.id == job.id
    assert back.last_error != "the removed job's run"


def test_a_kind_change_while_disabled_is_a_new_job(home) -> None:  # noqa: F811
    name = f"{HOOK_APP}/watch-check"

    async def scenario(svc):
        entry = {"name": "watch-check", "every": 43200, "agent": "app-agent", "message": "digest"}
        _register_crons(HOOK_APP, _hook_manifest(entry))
        await register_app_crons_with_service(HOOK_APP, svc)
        (old,) = _jobs(svc, name)
        await deregister_app_crons_from_service(HOOK_APP, svc)
        _register_crons(HOOK_APP, _hook_manifest(_hook_cron(enabled=False)))
        await register_app_crons_with_service(HOOK_APP, svc)
        (new,) = _jobs(svc, name)
        return old, new

    old, new = _run_scenario(home, scenario)
    assert new.id != old.id
    assert (new.hook, new.enabled) == ("on_schedule", False)
