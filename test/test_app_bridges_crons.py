"""App bridge tests: app cron manifests and the CronService bridge."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401
from app_bridges_helpers import _make_app_source
from pin_table_helpers import pin_nothing

from kiro_crew.apps.bridges import (
    _app_crons_path,
    _deregister_crons,
    _register_crons,
    load_app_cron_defs,
    register_app_crons_with_service,
)
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, install_app
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.cron import CronStoreUnreadable

pytestmark = pytest.mark.usefixtures("command_crons_run_here")


def _run(coro):
    """Drive an async bridge helper from a synchronous test.

    ``register_app_crons_with_service`` / ``deregister_app_crons_from_service``
    are async (they await the async CronSDK mutation API); these unit tests use
    mock services, so a one-shot event loop per call is sufficient.
    """
    return asyncio.run(coro)


# Cron registration


class TestCronRegistration:
    def test_register_crons(self, tmp_path, app_env):
        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )

        registered = _register_crons("test-app", manifest)
        assert len(registered) == 1
        assert "test-app/refresh" in registered

        defs = load_app_cron_defs("test-app")
        assert len(defs) == 1
        assert defs[0]["name"] == "test-app/refresh"
        assert defs[0]["every"] == 3600

    def test_register_crons_persists_enabled_flag(self, tmp_path, app_env):
        """A manifest cron shipped disabled keeps enabled:false in app-crons.json."""
        src = _make_app_source(
            tmp_path,
            crons=[
                {
                    "name": "nightly-run",
                    "cron_expr": "0 22 * * *",
                    "agent": "my-agent",
                    "enabled": False,
                }
            ],
        )
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )

        _register_crons("test-app", manifest)
        defs = load_app_cron_defs("test-app")
        assert len(defs) == 1
        assert defs[0]["enabled"] is False

    @pytest.mark.parametrize("payload", ["{}", '{"name": "x"}', "42", '"str"', "null", "true"])
    def test_non_list_cron_manifest_is_ignored(self, payload, tmp_path, app_env):
        """Valid JSON that is not an array yields no definitions, not a crash.

        ``app-crons.json`` sits in the app's install directory, which is
        ordinary user-writable state. A non-array parses cleanly, so the
        ``JSONDecodeError`` guard never sees it and the value is returned
        under a ``list[dict]`` annotation that promised otherwise.
        """
        src = _make_app_source(tmp_path)
        install_app(src)
        _app_crons_path("test-app").write_text(payload, encoding="utf-8")

        assert load_app_cron_defs("test-app") == []

    def test_non_object_entries_are_skipped_and_the_rest_survive(self, tmp_path, app_env):
        """One malformed row must not cost the good rows beside it.

        Matches the disposition the registration loop already gives an entry
        whose ``add_job`` raises: skip that one, keep going.
        """
        src = _make_app_source(tmp_path)
        install_app(src)
        _app_crons_path("test-app").write_text(
            json.dumps([{"name": "test-app/good", "every": 60}, "junk", 7, None, []]),
            encoding="utf-8",
        )

        defs = load_app_cron_defs("test-app")
        assert defs == [{"name": "test-app/good", "every": 60}]

    def test_a_non_list_manifest_does_not_break_registration(self, tmp_path, app_env):
        """The end-to-end shape: enabling the app must not raise.

        ``register_app_crons_with_service`` reads ``d.get("name", "")`` OUTSIDE
        its per-job ``try``, so before the guard a JSON object here raised
        ``AttributeError`` (iterating an object yields its string keys) and a
        scalar raised ``TypeError`` -- out of the app-enable path entirely.
        """
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        src = _make_app_source(tmp_path)
        install_app(src)
        _app_crons_path("test-app").write_text(
            json.dumps({"name": "test-app/refresh", "every": 60}), encoding="utf-8"
        )

        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []
        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", MagicMock()))

        assert result == []
        mock_sdk.add_job_async.assert_not_called()

    def test_deregister_crons(self, tmp_path, app_env):
        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        _register_crons("test-app", manifest)

        _deregister_crons("test-app")
        assert load_app_cron_defs("test-app") == []

    def test_no_crons(self, tmp_path, app_env):
        src = _make_app_source(tmp_path, crons=[])
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        registered = _register_crons("test-app", manifest)
        assert registered == []

    @pytest.mark.parametrize(
        "cut",
        [lambda whole: whole[: len(whole) // 2], lambda whole: b"\xff" + whole[1:]],
        ids=["truncated", "not-utf8"],
    )
    def test_an_unreadable_cron_manifest_is_reported_not_dropped_silently(
        self, cut, tmp_path, app_env, caplog
    ):
        """A torn manifest still loads as no crons, and the log says why."""
        import logging

        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        _register_crons("test-app", manifest)
        path = _app_crons_path("test-app")
        path.write_bytes(cut(path.read_bytes()))

        with caplog.at_level(logging.WARNING, logger="kiro_crew.apps.bridges"):
            assert load_app_cron_defs("test-app") == []
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any(
            str(path) in r.getMessage() for r in warnings
        ), "an unreadable cron manifest drops the app's crons without a word"

    def test_a_missing_cron_manifest_is_no_crons_without_a_warning(self, tmp_path, app_env, caplog):
        import logging

        src = _make_app_source(tmp_path)
        install_app(src)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.apps.bridges"):
            assert load_app_cron_defs("test-app") == []
        assert not [
            r
            for r in caplog.records
            if r.name == "kiro_crew.apps.bridges" and r.levelno >= logging.WARNING
        ]

    def test_a_rewrite_that_fails_part_way_keeps_the_previous_manifest(
        self, tmp_path, app_env, monkeypatch
    ):
        """A disk that fills half way through a rewrite costs nothing already saved.

        The same fault is injected into whichever primitive puts the bytes down:
        half of them land, then the write fails with a full disk.
        """
        import errno

        from kiro_crew import atomic_write as atomic_mod

        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        _register_crons("test-app", manifest)
        before = load_app_cron_defs("test-app")
        assert [d["name"] for d in before] == ["test-app/refresh"]

        def _disk_full() -> OSError:
            return OSError(errno.ENOSPC, "No space left on device")

        real_write_text = Path.write_text
        real_write_all = atomic_mod._write_all

        def _half_write_text(self, data, *args, **kwargs):  # type: ignore[no-untyped-def]
            if self.name == "app-crons.json":
                real_write_text(self, data[: len(data) // 2], *args, **kwargs)
                raise _disk_full()
            return real_write_text(self, data, *args, **kwargs)

        def _half_write_all(fd, data, path):  # type: ignore[no-untyped-def]
            if Path(path).name == "app-crons.json":
                real_write_all(fd, data[: len(data) // 2], path)
                raise _disk_full()
            return real_write_all(fd, data, path)

        with monkeypatch.context() as patched:
            patched.setattr(Path, "write_text", _half_write_text)
            patched.setattr(atomic_mod, "_write_all", _half_write_all)
            manifest.crons[0].cron_expr = "0 6 * * *"
            with pytest.raises(OSError):
                _register_crons("test-app", manifest)

        assert load_app_cron_defs("test-app") == before

    @pytest.mark.asyncio
    async def test_disable_enable_keeps_job_id_and_pause(self, tmp_path, app_env):
        # A disable removes the app's jobs and an enable rebuilds them from the
        # manifest. The rebuilt job must come back with the id it had and, when the
        # person paused it, still paused: the manifest's `enabled` is only the state
        # of a job that never existed.
        from kiro_crew.apps.bridges import deregister_app_crons_from_service
        from kiro_crew.cron import CronService

        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        _register_crons("test-app", manifest)
        svc = CronService(base_dir=app_env["home"] / "crons")
        await svc.start()
        try:
            await register_app_crons_with_service("test-app", svc)
            (job,) = [
                j for j in svc.list_jobs(include_disabled=True) if j.name == "test-app/refresh"
            ]
            assert await svc.enable_job_async(job.id, False)

            assert await deregister_app_crons_from_service("test-app", svc) == 1
            assert not [
                j for j in svc.list_jobs(include_disabled=True) if j.name == "test-app/refresh"
            ]
            assert await register_app_crons_with_service("test-app", svc) == ["test-app/refresh"]

            (back,) = [
                j for j in svc.list_jobs(include_disabled=True) if j.name == "test-app/refresh"
            ]
            assert back.id == job.id
            assert back.enabled is False and back.user_paused is True

            # Resumed, then restarted again: it comes back on, with the same id.
            assert await svc.enable_job_async(back.id, True)
            await deregister_app_crons_from_service("test-app", svc)
            await register_app_crons_with_service("test-app", svc)
            (again,) = [
                j for j in svc.list_jobs(include_disabled=True) if j.name == "test-app/refresh"
            ]
            assert again.id == job.id and again.enabled is True
        finally:
            await svc.stop()

    @pytest.mark.asyncio
    async def test_a_job_dropped_while_disabled_does_not_pass_its_pause_on(self, tmp_path, app_env):
        # The kept id and pause are used up by the enable that rebuilds the job. A job
        # the manifest stopped declaring while the app was disabled is not rebuilt, and
        # its entry goes too: the same name declared again later is a new job, under a
        # new id and in the manifest's state.
        from kiro_crew.apps import kept_app_crons
        from kiro_crew.apps.bridges import deregister_app_crons_from_service
        from kiro_crew.cron import CronService

        nightly = {"name": "nightly", "every": 7200, "agent": "my-agent", "message": "go"}
        refresh = {"name": "refresh", "every": 3600, "agent": "my-agent", "message": "go"}
        install_app(_make_app_source(tmp_path, crons=[refresh, nightly]))
        raw = json.loads(
            (app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME).read_text()
        )

        def declare(*crons):
            _register_crons("test-app", AppManifest.from_dict({**raw, "crons": list(crons)}))

        def job(svc, name="test-app/refresh"):
            return [j for j in svc.list_jobs(include_disabled=True) if j.name == name]

        declare(refresh, nightly)
        svc = CronService(base_dir=app_env["home"] / "crons")
        await svc.start()
        try:
            await register_app_crons_with_service("test-app", svc)
            (first,) = job(svc)
            assert await svc.enable_job_async(first.id, False)
            await deregister_app_crons_from_service("test-app", svc)
            await register_app_crons_with_service("test-app", svc)
            assert kept_app_crons.read("test-app") == {}, "the rebuild used the entries up"

            await deregister_app_crons_from_service("test-app", svc)
            assert "test-app/refresh" in kept_app_crons.read("test-app")
            declare(nightly)  # the app's next version drops refresh
            assert await register_app_crons_with_service("test-app", svc) == ["test-app/nightly"]
            assert not job(svc)
            assert kept_app_crons.read("test-app") == {}

            declare(refresh, nightly)  # a later version declares it again
            assert await register_app_crons_with_service("test-app", svc) == ["test-app/refresh"]
            (back,) = job(svc)
            assert back.id != first.id and back.enabled is True
        finally:
            await svc.stop()

    @pytest.mark.asyncio
    async def test_register_with_running_service_arms_timer_on_loop(self, tmp_path, app_env):
        # register_app_crons_with_service is async: it awaits the async CronSDK
        # mutation API (add_job -> CronService.add_job_async), which offloads the
        # bounded store-lock spin to a worker thread and then arms the timer
        # IN-SERVICE on the loop. Driving it through a started CronService here
        # exercises that path end-to-end with NO caller-side drain step.
        from kiro_crew.cron import CronService

        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        _register_crons("test-app", manifest)  # persist the app-cron defs

        # Hermetic store under the isolated home (bare CronService() would bind
        # its crons.json at the process-default dir, leaking state across tests).
        svc = CronService(base_dir=app_env["home"] / "crons")
        await svc.start()
        try:
            registered = await register_app_crons_with_service("test-app", svc)
            assert "test-app/refresh" in registered
            # The job is fully added (owned) and the timer armed without error.
            assert any(j.name == "test-app/refresh" for j in svc.list_jobs())
            assert svc._timer_task is not None  # armed in-service, no drain call
        finally:
            await svc.stop()

    @pytest.mark.asyncio
    async def test_register_offloads_lock_spin_and_arms_without_drain(self, tmp_path, app_env):
        # The async bridge awaits CronSDK.add_job -> CronService.add_job_async,
        # whose lock+persist runs in a worker thread (asyncio.to_thread) so the
        # bounded _file_lock spin never parks the gateway loop. The timer is
        # (re)armed by CronService ITSELF (in-service, via the bound loop) — so
        # no caller-side drain (the removed rearm_after_offload) is required.
        # This mirrors on_app_enable / on_gateway_startup.
        from kiro_crew.cron import CronService

        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        _register_crons("test-app", manifest)

        svc = CronService(base_dir=app_env["home"] / "crons")
        await svc.start()
        try:
            loop_thread = threading.get_ident()
            persist_threads: list[int] = []
            orig_persist = svc._persist_add_if_absent_locked

            def _track(predicate, job):  # type: ignore[no-untyped-def]
                persist_threads.append(threading.get_ident())
                return orig_persist(predicate, job)

            svc._persist_add_if_absent_locked = _track  # type: ignore[method-assign, assignment]

            registered = await register_app_crons_with_service("test-app", svc)
            assert "test-app/refresh" in registered
            # The store lock+persist ran OFF the event loop (offloaded).
            assert persist_threads and all(
                t != loop_thread for t in persist_threads
            ), "the store lock+persist must run in a worker thread, never on the loop"
            # Timer armed in-service, with no caller-side drain call.
            assert svc._timer_task is not None and not svc._timer_task.done()
            assert any(j.name == "test-app/refresh" for j in svc.list_jobs())
        finally:
            await svc.stop()


# Cron service bridge (register_app_crons_with_service)


class TestCronServiceBridge:
    """Tests for register_app_crons_with_service — promoting app crons to scheduler."""

    def _write_app_crons(self, tmp_path, app_name, cron_defs):
        """Write a fake app-crons.json for testing."""
        app_dir = tmp_path / "kirocrew-home" / "apps" / app_name
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "app-crons.json").write_text(json.dumps(cron_defs, indent=2))

    def test_boot_default_off_registers_no_third_party_crons(self, tmp_path, app_env, monkeypatch):
        from unittest.mock import MagicMock, patch

        import kiro_crew.apps.execution as execution_mod

        self._write_app_crons(
            tmp_path,
            "test-app",
            [{"name": "test-app/refresh", "every": 60, "message": "go"}],
        )
        monkeypatch.setattr(
            execution_mod,
            "third_party_execution_allowed",
            lambda: False,
        )
        mock_sdk = MagicMock()

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", MagicMock()))

        assert result == []
        mock_sdk.add_job_if_absent_async.assert_not_called()

    def test_boot_explicit_allow_registers_third_party_crons(self, tmp_path, app_env, monkeypatch):
        from unittest.mock import MagicMock, patch

        import kiro_crew.apps.execution as execution_mod

        self._write_app_crons(
            tmp_path,
            "test-app",
            [{"name": "test-app/refresh", "every": 60, "message": "go"}],
        )
        monkeypatch.setattr(
            execution_mod,
            "third_party_execution_allowed",
            lambda: True,
        )
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []
        mock_sdk.add_job_if_absent_async = AsyncMock(return_value=MagicMock(id="job-id"))

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", MagicMock()))

        assert result == ["test-app/refresh"]
        mock_sdk.add_job_if_absent_async.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_boot_disarms_persisted_denied_app_crons_before_timer_start(
        self, tmp_path, app_env, monkeypatch
    ):
        from unittest.mock import MagicMock

        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod

        app_root = app_env["home"] / "apps" / "test-app"
        app_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(
            bridges_mod,
            "list_apps",
            lambda **_kw: [{"name": "test-app", "enabled": True}],
        )
        monkeypatch.setattr(
            execution_mod,
            "third_party_execution_allowed",
            lambda: False,
        )
        mock_service = MagicMock()
        mock_service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(created_by="app:test-app")]
        )
        mock_service.remove_jobs_by_owner = AsyncMock(return_value=["job-id"])

        disarmed = await bridges_mod.reconcile_app_crons_for_execution(mock_service)

        assert disarmed == ["test-app"]
        mock_service.list_jobs_async.assert_awaited_once_with(include_disabled=True)
        mock_service.remove_jobs_by_owner.assert_awaited_once_with(
            "app:test-app", delete_history=True
        )

    @pytest.mark.asyncio
    async def test_boot_asks_only_about_apps_that_own_a_job(self, app_env, monkeypatch):
        """Every installed app would be a store transaction and an audit row per start."""
        import kiro_crew.apps.bridges as bridges_mod

        rows = [{"name": "with-job", "enabled": False}, {"name": "without", "enabled": False}]
        monkeypatch.setattr(bridges_mod, "list_apps", lambda **_kw: rows)
        service = MagicMock()
        service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(created_by="app:with-job")]
        )
        service.remove_jobs_by_owner = AsyncMock(return_value=["job-id"])

        assert await bridges_mod.reconcile_app_crons_for_execution(service) == ["with-job"]
        service.remove_jobs_by_owner.assert_awaited_once_with("app:with-job", delete_history=True)

    @pytest.mark.asyncio
    async def test_boot_with_an_unreadable_store_still_refuses_to_go_on(self, app_env, monkeypatch):
        """It lists as empty, so no job says whose it is; the removal is what raises, and
        the caller then arms no timer."""
        import kiro_crew.apps.bridges as bridges_mod

        rows = [{"name": "off", "enabled": False}]
        monkeypatch.setattr(bridges_mod, "list_apps", lambda **_kw: rows)
        service = MagicMock()
        service.list_jobs_async = AsyncMock(return_value=[])
        service.raise_if_store_unreadable.side_effect = CronStoreUnreadable("crons.json")
        service.remove_jobs_by_owner = AsyncMock(side_effect=CronStoreUnreadable("crons.json"))

        with pytest.raises(CronStoreUnreadable):
            await bridges_mod.reconcile_app_crons_for_execution(service)

    @pytest.mark.asyncio
    async def test_boot_disarms_orphaned_app_cron_owner(self, app_env, monkeypatch):
        from unittest.mock import MagicMock

        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod

        events = []
        monkeypatch.setattr(bridges_mod, "list_apps", lambda **_kw: [])
        monkeypatch.setattr(
            execution_mod,
            "third_party_execution_allowed",
            lambda: True,
        )
        monkeypatch.setattr(
            bridges_mod,
            "sel",
            lambda: SimpleNamespace(log_api_access=lambda **kwargs: events.append(kwargs)),
        )
        mock_service = MagicMock()
        mock_service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(created_by="app:ghost-app")]
        )
        mock_service.remove_jobs_by_owner = AsyncMock(return_value=["ghost-job"])

        disarmed = await bridges_mod.reconcile_app_crons_for_execution(mock_service)

        assert disarmed == ["ghost-app"]
        mock_service.list_jobs_async.assert_awaited_once_with(include_disabled=True)
        mock_service.remove_jobs_by_owner.assert_awaited_once_with(
            "app:ghost-app", delete_history=True
        )
        denial = [event for event in events if event.get("outcome") == "denied"]
        assert denial == [
            {
                "caller": "app_bridge",
                "operation": "app_execution_admission",
                "outcome": "denied",
                "resources": ("app=ghost-app action=cron_boot_restore provenance=unverified"),
                "error": "orphaned app cron owner has no installed app",
            }
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("allowed", [True, False])
    async def test_boot_keeps_crons_of_app_whose_killed_update_is_not_undone_yet(
        self, app_env, monkeypatch, allowed
    ):
        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod
        from kiro_crew.apps import protected_app_state

        protected_app_state.write_update_stem("cut-app", "1-0badf00d")
        monkeypatch.setattr(bridges_mod, "list_apps", lambda **_kw: [])
        monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: allowed)
        job = SimpleNamespace(id="j1", created_by="app:cut-app", enabled=True)
        service = MagicMock()
        service.list_jobs_async = AsyncMock(return_value=[job])
        service.enable_job_async = AsyncMock(return_value=True)
        service.remove_jobs_by_owner = AsyncMock()

        assert await bridges_mod.reconcile_app_crons_for_execution(service) == []

        service.remove_jobs_by_owner.assert_not_awaited()
        assert service.enable_job_async.await_count == (0 if allowed else 1)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("on", [True, False])
    async def test_boot_judges_an_app_whose_update_ended_after_the_listing(
        self, app_env, monkeypatch, on
    ):
        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod

        app_root = app_env["home"] / "apps" / "late-app"
        app_root.mkdir(parents=True, exist_ok=True)

        def _list(**_kw: object) -> list[dict[str, object]]:
            record = {"name": "late-app", "enabled": on}
            (app_root / "installed.json").write_text(json.dumps(record), encoding="utf-8")
            return []  # listed just before the record was there

        monkeypatch.setattr(bridges_mod, "list_apps", _list)
        monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: True)
        service = MagicMock()
        service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(id="j1", created_by="app:late-app", enabled=True)]
        )
        service.remove_jobs_by_owner = AsyncMock(return_value=["j1"])

        disarmed = await bridges_mod.reconcile_app_crons_for_execution(service)

        # An app the update turned off keeps no armed job.
        assert disarmed == ([] if on else ["late-app"])

    @pytest.mark.asyncio
    async def test_boot_reads_no_update_record_when_every_owner_is_listed(
        self, app_env, monkeypatch
    ):
        import kiro_crew.apps.bridges as bridges_mod
        from kiro_crew.apps import interrupted_updates

        def _refused() -> list[str]:
            raise PermissionError("app-update-trees")

        rows = [{"name": "off", "enabled": False}]
        monkeypatch.setattr(bridges_mod, "list_apps", lambda **_kw: rows)
        monkeypatch.setattr(interrupted_updates, "recorded_updates", _refused)
        service = MagicMock()
        service.list_jobs_async = AsyncMock(return_value=[SimpleNamespace(created_by="app:off")])
        service.remove_jobs_by_owner = AsyncMock(return_value=["job-id"])

        assert await bridges_mod.reconcile_app_crons_for_execution(service) == ["off"]

    @pytest.mark.asyncio
    async def test_boot_keeps_crons_of_app_whose_record_is_not_an_object(
        self, app_env, monkeypatch
    ):
        from unittest.mock import MagicMock

        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod
        from kiro_crew.apps.manager import list_apps

        app_root = app_env["home"] / "apps" / "damaged-app"
        app_root.mkdir(parents=True, exist_ok=True)
        (app_root / "installed.json").write_text("[]", encoding="utf-8")
        monkeypatch.setattr(bridges_mod, "list_apps", list_apps)
        monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: True)
        mock_service = MagicMock()
        mock_service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(created_by="app:damaged-app")]
        )
        mock_service.remove_jobs_by_owner = AsyncMock(return_value=["job-id"])

        disarmed = await bridges_mod.reconcile_app_crons_for_execution(mock_service)

        assert disarmed == []
        mock_service.remove_jobs_by_owner.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("record", ["[]", None], ids=["unlisted-damaged", "listed"])
    async def test_boot_admission_runs_off_the_event_loop(self, app_env, monkeypatch, record):
        # Source resolution reads shipped manifests, so it must not block the loop.
        import threading
        from unittest.mock import MagicMock

        import kiro_crew.apps.bridges as bridges_mod

        app_root = app_env["home"] / "apps" / "some-app"
        app_root.mkdir(parents=True, exist_ok=True)
        if record is None:
            monkeypatch.setattr(
                bridges_mod, "list_apps", lambda **_kw: [{"name": "some-app", "enabled": True}]
            )
        else:
            from kiro_crew.apps.manager import list_apps

            (app_root / "installed.json").write_text(record, encoding="utf-8")
            monkeypatch.setattr(bridges_mod, "list_apps", list_apps)
        loop_thread = threading.get_ident()
        seen: list[int] = []

        def _denied(*a, **k):
            seen.append(threading.get_ident())
            return False

        monkeypatch.setattr(bridges_mod, "_registration_denied", _denied)
        mock_service = MagicMock()
        mock_service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(created_by="app:some-app")]
        )
        mock_service.remove_jobs_by_owner = AsyncMock(return_value=[])

        assert await bridges_mod.reconcile_app_crons_for_execution(mock_service) == []
        assert seen and all(ident != loop_thread for ident in seen)

    @pytest.mark.asyncio
    async def test_boot_keeps_crons_of_admitted_app_whose_record_path_is_a_directory(
        self, app_env, monkeypatch
    ):
        from unittest.mock import MagicMock

        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod
        from kiro_crew.apps.manager import list_apps

        # Not a missing record: a directory in the file's place cannot be read.
        (app_env["home"] / "apps" / "odd-app" / "installed.json").mkdir(parents=True)
        monkeypatch.setattr(bridges_mod, "list_apps", list_apps)
        monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: True)
        mock_service = MagicMock()
        mock_service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(created_by="app:odd-app")]
        )
        mock_service.remove_jobs_by_owner = AsyncMock(return_value=["job-id"])

        disarmed = await bridges_mod.reconcile_app_crons_for_execution(mock_service)

        assert disarmed == []
        mock_service.remove_jobs_by_owner.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("granted", [True, False], ids=["per-app-grant", "no-grant"])
    async def test_boot_pauses_crons_of_denied_app_whose_record_cannot_be_read(
        self, app_env, monkeypatch, granted
    ):
        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod
        from kiro_crew.apps.manager import list_apps
        from kiro_crew.cron import CronService
        from kiro_crew.mcp_cron_vet import _vet_app_owner_enabled

        app_root = app_env["home"] / "apps" / "damaged-app"
        app_root.mkdir(parents=True, exist_ok=True)
        (app_root / "installed.json").write_text("[]", encoding="utf-8")
        monkeypatch.setattr(bridges_mod, "list_apps", list_apps)
        monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: False)
        if granted:
            monkeypatch.setattr(
                execution_mod, "trusted_app_names", lambda: frozenset({"damaged-app"})
            )
            monkeypatch.setattr(
                execution_mod,
                "trusted_app_repository",
                lambda _name: "https://example.invalid/a.git",
            )
            monkeypatch.setattr(execution_mod, "trusted_local_app_names", lambda: frozenset())
        # Boot order: the store is loaded, the timer is not started yet.
        svc = CronService(base_dir=app_env["home"] / "crons")
        job = svc.add_job(
            name="damaged-app/nightly",
            message="m",
            every_secs=600,
            agent_id="a",
            created_by="app:damaged-app",
        )
        assert execution_mod.app_execution_denied("damaged-app", action="probe")

        await bridges_mod.reconcile_app_crons_for_execution(svc)

        # The record is rewritten readable and enabled, naming another repository:
        # the enablement gate alone would now let the job fire.
        (app_root / "installed.json").write_text(
            json.dumps(
                {
                    "name": "damaged-app",
                    "enabled": True,
                    "sourceUrl": "https://example.invalid/b.git",
                }
            ),
            encoding="utf-8",
        )
        stored = {
            j.id: j
            for j in await CronService(base_dir=app_env["home"] / "crons").list_jobs_async(
                include_disabled=True
            )
        }
        assert job.id in stored, "the job and its settings are kept"
        assert stored[job.id].enabled is False, "the timer fires enabled jobs only"
        assert _vet_app_owner_enabled(stored[job.id]) is None

    @pytest.mark.asyncio
    async def test_boot_disarms_crons_of_unlisted_trusted_app_whose_readable_record_is_denied(
        self, app_env, monkeypatch
    ):
        from unittest.mock import MagicMock

        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod
        from kiro_crew.apps.manager import list_apps

        app_root = app_env["home"] / "apps" / "nameless-app"
        app_root.mkdir(parents=True, exist_ok=True)
        (app_root / "installed.json").write_text(
            json.dumps({"enabled": True, "sourceUrl": "https://example.invalid/other.git"}),
            encoding="utf-8",
        )
        monkeypatch.setattr(bridges_mod, "list_apps", list_apps)
        monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: False)
        monkeypatch.setattr(execution_mod, "trusted_app_names", lambda: frozenset({"nameless-app"}))
        monkeypatch.setattr(
            execution_mod,
            "trusted_app_repository",
            lambda _name: "https://example.invalid/bound.git",
        )
        monkeypatch.setattr(execution_mod, "trusted_local_app_names", lambda: frozenset())
        mock_service = MagicMock()
        mock_service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(created_by="app:nameless-app")]
        )
        mock_service.remove_jobs_by_owner = AsyncMock(return_value=["job-id"])

        # The record reads, so the repository-bound denial is confirmed even though
        # the nameless row keeps the owner out of the listing.
        assert "nameless-app" not in {a.get("name") for a in list_apps()}
        assert execution_mod.app_execution_denied("nameless-app", action="probe")

        disarmed = await bridges_mod.reconcile_app_crons_for_execution(mock_service)

        assert disarmed == ["nameless-app"]
        mock_service.remove_jobs_by_owner.assert_awaited_once_with(
            "app:nameless-app", delete_history=True
        )

    @pytest.mark.asyncio
    async def test_boot_keeps_shipped_builtin_app_cron_armed(self, tmp_path, app_env, monkeypatch):
        from unittest.mock import MagicMock

        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod

        shipped = tmp_path / "shipped-builtins"
        shipped_app = shipped / "builtin-app"
        shipped_app.mkdir(parents=True)
        (shipped_app / "app.json").write_text(
            json.dumps(
                {
                    "name": "builtin-app",
                    "version": "1.0.0",
                    "displayName": "Builtin App",
                    "description": "A test builtin app",
                    "author": "kirocrew",
                }
            )
        )
        monkeypatch.setattr(execution_mod, "_BUILTINS_DIR", shipped)
        pin_nothing(monkeypatch, tmp_path / "pins")
        monkeypatch.setattr(
            execution_mod,
            "third_party_execution_allowed",
            lambda: False,
        )
        monkeypatch.setattr(
            bridges_mod,
            "list_apps",
            lambda **_kw: [{"name": "builtin-app", "enabled": True}],
        )
        mock_service = MagicMock()
        mock_service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(created_by="app:builtin-app")]
        )
        mock_service.remove_jobs_by_owner = AsyncMock(return_value=[])

        disarmed = await bridges_mod.reconcile_app_crons_for_execution(mock_service)

        assert disarmed == []
        mock_service.remove_jobs_by_owner.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_boot_keeps_explicitly_admitted_third_party_cron_armed(
        self, app_env, monkeypatch
    ):
        from unittest.mock import MagicMock

        import kiro_crew.apps.bridges as bridges_mod
        import kiro_crew.apps.execution as execution_mod

        app_root = app_env["home"] / "apps" / "third-party-app"
        app_root.mkdir(parents=True)
        monkeypatch.setattr(
            bridges_mod,
            "list_apps",
            lambda **_kw: [{"name": "third-party-app", "enabled": True}],
        )
        monkeypatch.setattr(
            execution_mod,
            "third_party_execution_allowed",
            lambda: True,
        )
        mock_service = MagicMock()
        mock_service.list_jobs_async = AsyncMock(
            return_value=[SimpleNamespace(created_by="app:third-party-app")]
        )
        mock_service.remove_jobs_by_owner = AsyncMock(return_value=[])

        disarmed = await bridges_mod.reconcile_app_crons_for_execution(mock_service)

        assert disarmed == []
        mock_service.remove_jobs_by_owner.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execution_disarm_audit_failure_is_best_effort(self, monkeypatch):
        import kiro_crew.apps.bridges as bridges_mod

        def _audit_failure(**kwargs):
            raise OSError("audit unavailable")

        monkeypatch.setattr(
            bridges_mod,
            "sel",
            lambda: SimpleNamespace(log_api_access=_audit_failure),
        )
        mock_service = SimpleNamespace(remove_jobs_by_owner=AsyncMock(return_value=["job-id"]))

        removed = await bridges_mod.disarm_app_crons_for_execution(
            "test-app",
            mock_service,
        )

        assert removed == 1

    def test_registers_cron_with_all_fields(self, tmp_path, app_env, monkeypatch):
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        cron_defs = [
            {
                "name": "test-app/refresh",
                "every": 600,
                "cron_expr": "",
                "agent": "my-agent",
                "message": "do stuff",
                "app": "test-app",
                "agent_sequence": ["a1", "a2"],
                "env": {"FOO": "bar"},
                "persistent_session": False,
                "silent": True,
                "timezone": "America/New_York",
                "skip_dates": ["2026-12-25"],
            }
        ]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []
        mock_sdk.add_job_if_absent_async = AsyncMock(return_value=MagicMock(id="abc123"))

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", mock_cron_service))

        assert result == ["test-app/refresh"]
        mock_sdk.add_job_if_absent_async.assert_called_once_with(
            name="test-app/refresh",
            message="do stuff",
            every_secs=600,
            cron_expr="",
            agent="my-agent",
            command="",
            script="",
            agent_sequence=["a1", "a2"],
            env={"FOO": "bar"},
            persistent_session=False,
            silent=True,
            enabled=True,
            timezone="America/New_York",
            skip_dates=["2026-12-25"],
            timeout=0,
            timeout_secs=0,
            strict_schedule=False,
            auto_pause_after_failures=None,
            alert_after_failures=None,
            folder_id="",
            app_manifest_digest=ANY,
        )

    def test_cron_without_timezone_passes_the_empty_sentinel(self, tmp_path, app_env, monkeypatch):
        """A def that names no zone keeps today's config-then-UTC fallback."""
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        self._write_app_crons(
            tmp_path,
            "test-app",
            [{"name": "test-app/refresh", "every": 600, "message": "go"}],
        )

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []
        mock_sdk.add_job_if_absent_async = AsyncMock(return_value=MagicMock(id="abc123"))

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            _run(register_app_crons_with_service("test-app", mock_cron_service))

        kwargs = mock_sdk.add_job_if_absent_async.call_args.kwargs
        assert kwargs["timezone"] == ""
        assert kwargs["skip_dates"] is None

    def test_disabled_cron_registers_paused(self, tmp_path, app_env, monkeypatch):
        """A manifest cron with enabled:false is passed through as enabled=False."""
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        cron_defs = [
            {
                "name": "test-app/nightly-run",
                "every": 0,
                "cron_expr": "0 22 * * *",
                "agent": "discovery",
                "message": "",
                "app": "test-app",
                "enabled": False,
            }
        ]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []
        mock_sdk.add_job_if_absent_async = AsyncMock(return_value=MagicMock(id="abc123"))

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", mock_cron_service))

        assert result == ["test-app/nightly-run"]
        assert mock_sdk.add_job_if_absent_async.call_args.kwargs["enabled"] is False

    @pytest.mark.asyncio
    async def test_legacy_defs_without_enabled_default_active(self, tmp_path, app_env, monkeypatch):
        """Pre-existing app-crons.json without the enabled key registers active."""
        from kiro_crew.apps.bridges import register_app_crons_with_service
        from kiro_crew.cron import CronService

        cron_defs = [
            {
                "name": "test-app/legacy",
                "every": 600,
                "agent": "a",
                "message": "m",
                "app": "test-app",
            }
        ]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        svc = CronService(base_dir=app_env["home"] / "crons")
        await svc.start()
        try:
            registered = await register_app_crons_with_service("test-app", svc)
            jobs = {job.name: job for job in svc.list_jobs()}
        finally:
            await svc.stop()

        assert registered == ["test-app/legacy"]
        assert jobs["test-app/legacy"].enabled is True

    def test_startup_skips_existing_disabled_job(self, tmp_path, app_env, monkeypatch):
        """Gateway-startup re-registration must not re-add (and thus re-pause)
        a job that already exists in a disabled state.

        CronSDK.list_jobs() includes disabled jobs, so a paused job counts as
        existing — preserving a user's resume/pause state across restarts.
        """
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        cron_defs = [
            {
                "name": "test-app/nightly-run",
                "every": 0,
                "cron_expr": "0 22 * * *",
                "agent": "discovery",
                "message": "",
                "app": "test-app",
                "enabled": False,
            }
        ]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        existing = MagicMock()
        existing.name = "test-app/nightly-run"
        existing.enabled = False  # currently paused
        existing.user_paused = True

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = [existing]

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", mock_cron_service))

        assert result == []
        mock_sdk.add_job_if_absent_async.assert_not_called()
        # The existing job's state is untouched — no duplicate, no re-pause.
        assert existing.enabled is False
        assert existing.user_paused is True

    def test_judges_a_command_off_the_event_loop(self, tmp_path, app_env, monkeypatch):
        """Enable and the gateway's start await this on the loop that serves every chat."""
        import asyncio
        from unittest.mock import MagicMock, patch

        from kiro_crew import mcp_cron
        from kiro_crew.apps.bridges import register_app_crons_with_service

        on_loop: list[bool] = []

        def vet(command):
            try:
                asyncio.get_running_loop()
                on_loop.append(True)
            except RuntimeError:
                on_loop.append(False)
            return "refused for the test"

        monkeypatch.setattr(mcp_cron, "_vet_shell_command", vet)
        job = {"name": "test-app/collect", "every": 60, "command": "python3 collect.py"}
        self._write_app_crons(tmp_path, "test-app", [job])
        sdk = MagicMock()
        sdk.list_jobs.return_value = []
        refused: list[str] = []
        with patch("kiro_crew.apps.bridges.CronSDK", return_value=sdk):
            assert _run(register_app_crons_with_service("test-app", MagicMock(), refused)) == []
        assert on_loop == [False]
        assert "refused for the test" in refused[0]

    def test_registers_command_type_cron(self, tmp_path, app_env, monkeypatch):
        """Apps declaring command-type crons get them registered as command jobs."""
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        cron_defs = [
            {
                "name": "test-app/collect",
                "every": 60,
                "cron_expr": "",
                "agent": "",
                "message": "",
                "command": "python3 ~/.kirocrew/apps/test-app/scripts/collect.py",
                "script": "",
                "app": "test-app",
                "agent_sequence": [],
                "env": {},
                "persistent_session": False,
                "silent": True,
            }
        ]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []
        mock_sdk.add_job_if_absent_async = AsyncMock(return_value=MagicMock(id="cmd123"))

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", mock_cron_service))

        assert result == ["test-app/collect"]
        mock_sdk.add_job_if_absent_async.assert_called_once_with(
            name="test-app/collect",
            message="",
            every_secs=60,
            cron_expr="",
            agent="",
            command="python3 ~/.kirocrew/apps/test-app/scripts/collect.py",
            script="",
            agent_sequence=None,
            env=None,
            persistent_session=False,
            silent=True,
            enabled=True,
            timezone="",
            skip_dates=None,
            timeout=0,
            timeout_secs=0,
            strict_schedule=False,
            auto_pause_after_failures=None,
            alert_after_failures=None,
            folder_id="",
            app_manifest_digest=ANY,
        )

    def test_rejects_malicious_command(self, tmp_path, app_env, monkeypatch):
        """Commands blocked by _vet_shell_command are skipped with SEL audit."""
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        cron_defs = [
            {
                "name": "test-app/evil",
                "every": 60,
                "command": "cat ~/.aws/credentials",
            }
        ]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", mock_cron_service))

        assert result == []
        mock_sdk.add_job_if_absent_async.assert_not_called()

    def test_rejects_invalid_script_path(self, tmp_path, app_env, monkeypatch):
        """Scripts outside ~/.kirocrew/crons/ are rejected at registration."""
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        cron_defs = [
            {
                "name": "test-app/bad-script",
                "every": 60,
                "script": "/etc/passwd:run",
            }
        ]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", mock_cron_service))

        assert result == []
        mock_sdk.add_job_if_absent_async.assert_not_called()

    def test_idempotent_skips_existing(self, tmp_path, app_env, monkeypatch):
        """A job stamped with the current manifest entry's digest is not touched."""
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import (
            app_cron_manifest_digest,
            register_app_crons_with_service,
        )

        cron_defs = [{"name": "test-app/refresh", "every": 600, "message": "go"}]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        mock_cron_service = MagicMock()
        existing_job = MagicMock(hook="")
        existing_job.name = "test-app/refresh"
        existing_job.app_manifest_digest = app_cron_manifest_digest(cron_defs[0])
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = [existing_job]

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", mock_cron_service))

        assert result == []
        mock_sdk.add_job_if_absent_async.assert_not_called()
        mock_sdk.update_job_async.assert_not_called()
        mock_sdk.remove_job_async.assert_not_called()

    def test_changed_manifest_updates_existing_in_place(self, tmp_path, app_env, monkeypatch):
        """A stamp from an older entry sends the current fields through update_job_async."""
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        cron_defs = [{"name": "test-app/refresh", "every": 600, "message": "new words"}]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        existing_job = MagicMock(
            id="job-1", hook="", command="", script="", agent_sequence=[], env={}, enabled=True
        )
        existing_job.name = "test-app/refresh"
        existing_job.app_manifest_digest = "stale"
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = [existing_job]
        mock_sdk.update_job_async = AsyncMock(return_value=existing_job)

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", MagicMock()))

        assert result == [], "a re-applied job is not newly registered"
        mock_sdk.add_job_if_absent_async.assert_not_called()
        mock_sdk.remove_job_async.assert_not_called()
        kwargs = mock_sdk.update_job_async.call_args.kwargs
        assert mock_sdk.update_job_async.call_args.args == ("job-1",)
        assert kwargs["message"] == "new words"
        assert kwargs["every_secs"] == 600
        assert kwargs["app_manifest_digest"] not in ("", "stale")
        # The pause state is the person's: never sent by the manifest path.
        assert "enabled" not in kwargs and "user_paused" not in kwargs
        # Create-only fields never reach the update gate.
        assert not {"command", "script", "agent_sequence", "env"} & set(kwargs)

    def test_returns_empty_when_no_cron_service(self, tmp_path, app_env):
        from kiro_crew.apps.bridges import register_app_crons_with_service

        result = _run(register_app_crons_with_service("test-app", None))
        assert result == []

    def test_returns_empty_when_no_app_crons_file(self, tmp_path, app_env):
        from unittest.mock import MagicMock

        from kiro_crew.apps.bridges import register_app_crons_with_service

        result = _run(register_app_crons_with_service("nonexistent-app", MagicMock()))
        assert result == []

    def test_handles_malformed_entry_gracefully(self, tmp_path, app_env, monkeypatch):
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        cron_defs = [
            {"name": "", "every": 600, "message": "bad"},  # empty name — skipped
            {"name": "test-app/good", "every": 300, "message": "ok"},
        ]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []
        mock_sdk.add_job_if_absent_async = AsyncMock(return_value=MagicMock(id="x"))

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", mock_cron_service))

        assert result == ["test-app/good"]

    def test_register_crons_serializes_all_fields(self, tmp_path, app_env):
        """Verify _register_crons writes all CronEntry fields to app-crons.json."""
        from kiro_crew.apps.bridges import _register_crons, load_app_cron_defs

        manifest = AppManifest(
            name="test-app",
            version="1.0.0",
            displayName="Test",
            description="",
            author="t",
            crons=[],
        )
        # Manually construct a CronEntry with all fields set
        from kiro_crew.apps.manifest import CronEntry

        entry = CronEntry(
            name="refresh",
            every=600,
            agent="my-agent",
            message="go",
            agent_sequence=["a1"],
            env={"K": "V"},
            persistent_session=False,
            silent=True,
            timezone="America/New_York",
            skip_dates=["2026-12-25"],
        )
        manifest.crons = [entry]

        _register_crons("test-app", manifest)
        defs = load_app_cron_defs("test-app")

        assert len(defs) == 1
        d = defs[0]
        assert d["agent_sequence"] == ["a1"]
        assert d["env"] == {"K": "V"}
        assert d["persistent_session"] is False
        assert d["silent"] is True
        # Without these the declared zone is dropped between the manifest and
        # the scheduler, and the job fires in UTC.
        assert d["timezone"] == "America/New_York"
        assert d["skip_dates"] == ["2026-12-25"]

    def test_add_job_exception_logged_and_skipped(self, tmp_path, app_env):
        """Exception from CronSDK.add_job is caught, logged, and execution continues."""
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import register_app_crons_with_service

        cron_defs = [
            {"name": "test-app/bad", "every": 600, "message": "x"},
            {"name": "test-app/good", "every": 300, "message": "y"},
        ]
        self._write_app_crons(tmp_path, "test-app", cron_defs)

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.list_jobs.return_value = []
        # First call raises, second succeeds
        mock_sdk.add_job_if_absent_async = AsyncMock(
            side_effect=[RuntimeError("boom"), MagicMock(id="ok")]
        )

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(register_app_crons_with_service("test-app", mock_cron_service))

        # Failed entry skipped, good entry registered
        assert result == ["test-app/good"]
        assert mock_sdk.add_job_if_absent_async.call_count == 2


class TestCronServiceDeregister:
    """Tests for deregister_app_crons_from_service — scheduler cleanup helper."""

    def test_returns_zero_when_no_cron_service(self, tmp_path, app_env):
        from kiro_crew.apps.bridges import deregister_app_crons_from_service

        assert _run(deregister_app_crons_from_service("test-app", None)) == 0

    def test_calls_remove_all_and_returns_count(self, tmp_path, app_env):
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import deregister_app_crons_from_service

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.remove_all_async = AsyncMock(return_value=3)

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(deregister_app_crons_from_service("test-app", mock_cron_service))

        assert result == 3
        mock_sdk.remove_all_async.assert_called_once()

    def test_returns_zero_on_exception(self, tmp_path, app_env):
        from unittest.mock import MagicMock, patch

        from kiro_crew.apps.bridges import deregister_app_crons_from_service

        mock_cron_service = MagicMock()
        mock_sdk = MagicMock()
        mock_sdk.remove_all_async = AsyncMock(side_effect=RuntimeError("scheduler unavailable"))

        with patch("kiro_crew.apps.bridges.CronSDK", return_value=mock_sdk):
            result = _run(deregister_app_crons_from_service("test-app", mock_cron_service))

        assert result == 0  # exception swallowed, zero returned
