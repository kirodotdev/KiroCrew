"""Tests for the `kirocrew app` CLI subcommand."""

from __future__ import annotations

import json

import pytest

from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, install_app

# Fixtures


def _make_app_source(tmp_path, name="cli-test-app", crons=None, hooks=None, permissions=None):
    src = tmp_path / "source" / name
    src.mkdir(parents=True)
    manifest = {
        "name": name,
        "version": "1.0.0",
        "displayName": "CLI Test App",
        "description": "App for CLI testing",
        "author": "tester",
        "agents": ["agents/test-agent.json"],
        "skills": ["skills/test-skill"],
    }
    if crons is not None:
        manifest["crons"] = crons
        if crons:
            manifest["permissions"] = {"cron": True}
    if hooks is not None:
        manifest["backend"] = {"hooks": hooks}
    if permissions is not None:
        manifest.setdefault("permissions", {}).update(permissions)
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest, indent=2))
    (src / "agents").mkdir()
    (src / "agents" / "test-agent.json").write_text('{"name": "test-agent"}')
    (src / "skills" / "test-skill").mkdir(parents=True)
    (src / "skills" / "test-skill" / "SKILL.md").write_text("# Test Skill")
    return src


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    kiro_agents = tmp_path / "kiro-agents"
    kiro_agents.mkdir()
    import kiro_crew.apps.bridges as bridges_mod

    monkeypatch.setattr(bridges_mod, "KIRO_AGENTS_DIR", kiro_agents)
    monkeypatch.setattr("kiro_crew.apps.execution.third_party_execution_allowed", lambda: True)
    return {"home": home, "kiro_agents": kiro_agents}


# _handle_app unit tests (call the function directly, not subprocess)


class TestHandleApp:
    """Test _handle_app by simulating argparse Namespace objects."""

    def test_install_and_list(self, tmp_path, app_env):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        src = _make_app_source(tmp_path)

        ns = argparse.Namespace(app_action="install", source=str(src))
        _handle_app(ns)  # should not raise

        from kiro_crew.apps.manager import list_apps

        apps = list_apps()
        assert len(apps) == 1
        assert apps[0]["name"] == "cli-test-app"

    def test_enable_disable(self, tmp_path, app_env):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        src = _make_app_source(tmp_path)
        install_app(src)

        ns = argparse.Namespace(app_action="enable", name="cli-test-app")
        _handle_app(ns)
        from kiro_crew.apps.manager import _read_installed

        meta = _read_installed("cli-test-app")
        assert meta is not None
        assert meta.enabled is True

        ns = argparse.Namespace(app_action="disable", name="cli-test-app")
        _handle_app(ns)
        meta = _read_installed("cli-test-app")
        assert meta is not None
        assert meta.enabled is False

    def test_enable_registers_unrecorded_builtin(self, tmp_path, app_env, monkeypatch):
        # A data home no gateway has started in has no builtin records yet.
        import argparse

        import kiro_crew.apps.manager as manager
        import kiro_crew.cli_commands as cc
        from kiro_crew.apps.manager import _read_installed

        src = _make_app_source(tmp_path)
        registered = []

        def _register():
            registered.append(True)
            return 1 if install_app(src).ok else 0

        monkeypatch.setattr(manager, "shipped_builtin_names", lambda: {"cli-test-app"})
        monkeypatch.setattr(manager, "register_builtin_apps", _register)

        cc._handle_app(argparse.Namespace(app_action="enable", name="cli-test-app"))

        assert registered == [True]
        meta = _read_installed("cli-test-app")
        assert meta is not None
        assert meta.enabled is True

    def test_disable_registers_unrecorded_builtin(self, tmp_path, app_env, monkeypatch):
        # A default-on builtin turned off before the first gateway start.
        import argparse

        import kiro_crew.apps.manager as manager
        import kiro_crew.cli_commands as cc
        from kiro_crew.apps.manager import _read_installed

        src = _make_app_source(tmp_path)

        def _register():
            install_app(src)
            return 1 if manager.enable_app("cli-test-app").ok else 0

        monkeypatch.setattr(manager, "shipped_builtin_names", lambda: {"cli-test-app"})
        monkeypatch.setattr(manager, "register_builtin_apps", _register)

        cc._handle_app(argparse.Namespace(app_action="disable", name="cli-test-app"))

        meta = _read_installed("cli-test-app")
        assert meta is not None
        assert meta.enabled is False

    def test_enable_unknown_app_registers_nothing(self, app_env, monkeypatch, capsys):
        import argparse

        import kiro_crew.apps.manager as manager
        import kiro_crew.cli_commands as cc

        registered = []
        monkeypatch.setattr(manager, "shipped_builtin_names", lambda: {"some-builtin"})
        monkeypatch.setattr(manager, "register_builtin_apps", lambda: registered.append(True))

        with pytest.raises(SystemExit) as exited:
            cc._handle_app(argparse.Namespace(app_action="enable", name="cli-test-app"))

        assert exited.value.code == 1
        assert registered == []
        assert "is not installed" in capsys.readouterr().err

    def test_info(self, tmp_path, app_env, capsys):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        src = _make_app_source(tmp_path)
        install_app(src)

        ns = argparse.Namespace(app_action="info", name="cli-test-app")
        _handle_app(ns)
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["name"] == "cli-test-app"
        assert "manifest" in data

    def test_uninstall_preserves_data_by_default(self, tmp_path, app_env):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        src = _make_app_source(tmp_path)
        install_app(src)
        data_file = app_env["home"] / "apps" / "cli-test-app" / "data" / "state.json"
        data_file.write_text('{"saved": true}')

        ns = argparse.Namespace(app_action="uninstall", name="cli-test-app", purge_data=False)
        _handle_app(ns)

        from kiro_crew.apps.manager import get_app

        assert get_app("cli-test-app") is None
        assert data_file.read_text() == '{"saved": true}'

    def test_uninstall_purge_data_requires_explicit_flag(self, tmp_path, app_env):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        src = _make_app_source(tmp_path)
        install_app(src)
        app_dir = app_env["home"] / "apps" / "cli-test-app"
        (app_dir / "data" / "state.json").write_text('{"saved": true}')

        ns = argparse.Namespace(app_action="uninstall", name="cli-test-app", purge_data=True)
        _handle_app(ns)

        assert not app_dir.exists()

    def test_offline_uninstall_releases_the_dependencies_it_keeps(
        self, tmp_path, app_env, monkeypatch, capsys
    ):
        """A ledger write that fails is a warning, and running the command again retries it."""
        import argparse

        from kiro_crew.apps import dependency_ledger
        from kiro_crew.apps.manager import get_app
        from kiro_crew.cli_commands import _handle_app

        key = "capability/mcp/acme/tools"
        install_app(_make_app_source(tmp_path))
        dependency_ledger.record_install(key, "cli-test-app", "capability.mcp", preexisting=False)
        ns = argparse.Namespace(app_action="uninstall", name="cli-test-app", purge_data=False)

        def refuse(data):
            raise OSError("disk full")

        with monkeypatch.context() as broken:
            broken.setattr(dependency_ledger, "_write_ledger_unlocked", refuse)
            _handle_app(ns)
        assert get_app("cli-test-app") is None
        assert "disk full" in capsys.readouterr().err
        row = dependency_ledger.get_entry(key)
        assert row is not None and row.installedBy == ["cli-test-app"]

        with pytest.raises(SystemExit):  # the app is already gone
            _handle_app(ns)
        assert "disk full" not in capsys.readouterr().err
        # An install that began before the keep does not make it that app's to remove.
        dependency_ledger.record_install(key, "late", "capability.mcp", preexisting=False)
        row = dependency_ledger.get_entry(key)
        assert row is not None and row.installedBy == ["late"] and row.preexisting is True

    def test_install_invalid_source(self, app_env):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        ns = argparse.Namespace(app_action="install", source="/nonexistent")
        with pytest.raises(SystemExit):
            _handle_app(ns)

    def test_no_action_prints_usage(self, app_env, capsys):
        import argparse

        import pytest

        from kiro_crew.cli_commands import _handle_app

        ns = argparse.Namespace(app_action=None)
        # A missing sub-action is a usage error: usage line to stderr, exit 2
        # (argparse convention), not a 0 on stdout a script would read as success.
        with pytest.raises(SystemExit) as exited:
            _handle_app(ns)
        assert exited.value.code == 2
        captured = capsys.readouterr()
        assert "Usage" in captured.err

    def test_printed_next_steps_keep_a_path_with_a_space_as_one_argument(self, tmp_path, capsys):
        # A profile folder such as "First Last" puts a space in the path, and an
        # unquoted hint splits into two arguments when it is pasted.
        import argparse

        from plugin_import_helpers import _package, _skill

        from kiro_crew.cli_commands import _handle_app, _handle_app_import
        from kiro_crew.shell_quoting import shell_quoted

        work = tmp_path / "First Last" / "work"
        _handle_app(
            argparse.Namespace(
                app_action="init", name="my-app", dir=str(work), backend=False, ui=True, cron=False
            )
        )
        app_dir = work.resolve() / "my-app"
        root = _package(tmp_path)
        _skill(root / "skills", "greet")
        out = tmp_path / "First Last" / "demo-app"
        _handle_app_import(argparse.Namespace(source=str(root), name=None, out=str(out)))

        lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
        assert shell_quoted(str(app_dir)) != str(app_dir)
        assert f"cd {shell_quoted(f'{app_dir}/ui')}" in lines
        assert f"kirocrew app install {shell_quoted(str(app_dir))}" in lines
        assert f"Run: kirocrew app install {shell_quoted(str(out))}" in lines

    @pytest.mark.parametrize(("npm", "named"), [(None, True), ("/usr/bin/npm", False)])
    def test_ui_next_steps_name_node_only_when_npm_is_not_on_path(
        self, npm, named, tmp_path, capsys, monkeypatch
    ):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        monkeypatch.setattr("shutil.which", lambda *_args, **_kwargs: npm)
        _handle_app(
            argparse.Namespace(
                app_action="init",
                name="my-app",
                dir=str(tmp_path),
                backend=False,
                ui=True,
                cron=False,
            )
        )
        lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
        hint = (
            "⚠️  npm is not on PATH. The UI build needs Node.js and npm: "
            "install Node.js (npm comes with it) from https://nodejs.org"
        )
        assert (tmp_path / "my-app" / "ui" / "package.json").is_file()
        assert (hint in lines) is named
        assert hint not in lines[lines.index("npm install") :]


class TestFileOnlyInstallRegistration:
    """A file-only `app install` registers nothing, under the gateway's install rule.

    The gateway's install route registers resources only for an enabled record
    (``_app_may_run_after_install``), and an install writes its record disabled.
    The CLI path, taken when no gateway answers, follows the same rule and leaves
    registration to ``app enable``.
    """

    def _install(self, monkeypatch, src):
        import argparse

        from kiro_crew.apps.bridges import RegistrationResult
        from kiro_crew.cli_commands import _handle_app

        registered: list[str] = []

        def _record(name):
            registered.append(name)
            return RegistrationResult()

        monkeypatch.setattr(
            "kiro_crew.cli_commands._install_app_through_gateway", lambda _source: False
        )
        monkeypatch.setattr("kiro_crew.cli_commands.register_app", _record)
        _handle_app(argparse.Namespace(app_action="install", source=str(src)))
        return registered

    def test_a_session_approval_app_registers_nothing_and_stays_pending(
        self, tmp_path, app_env, monkeypatch, capsys
    ):
        from kiro_crew.apps.manager import _read_installed

        src = _make_app_source(tmp_path, permissions={"sessionApproval": True})

        registered = self._install(monkeypatch, src)

        assert registered == []
        meta = _read_installed("cli-test-app")
        assert meta is not None
        assert meta.sessionApprovalConsentPending is True
        assert meta.enabled is False
        out = capsys.readouterr().out
        assert "stays off until enabled from the dashboard" in out
        assert "Run: kirocrew app enable cli-test-app" in out

    def test_a_plain_app_registers_nothing_until_enabled(
        self, tmp_path, app_env, monkeypatch, capsys
    ):
        from kiro_crew.apps.manager import _read_installed

        src = _make_app_source(tmp_path)

        registered = self._install(monkeypatch, src)

        assert registered == []
        meta = _read_installed("cli-test-app")
        assert meta is not None
        assert meta.enabled is False
        out = capsys.readouterr().out
        assert "session approval" not in out
        assert "Run: kirocrew app enable cli-test-app" in out


class TestEnableWarnsHooksNeedRestart:
    """CLI `app enable` states how a backend-hook change reaches a gateway.

    Only the gateway imports hooks (``load_app_module``); the CLI is a separate process.
    The hook reconciler (``apps/hook_reconcile.py``) picks up the change within a poll
    interval, or a stopped gateway loads it on start, and the notice says so.
    """

    HOOKS = {
        "routes": "backend.routes:register_routes",
        "on_startup": "backend.hooks:on_startup",
    }

    def _enable(self):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        _handle_app(argparse.Namespace(app_action="enable", name="cli-test-app"))

    def test_enable_warns_when_the_app_declares_backend_hooks(self, tmp_path, app_env, capsys):
        install_app(_make_app_source(tmp_path, hooks=self.HOOKS))

        self._enable()

        out = capsys.readouterr().out
        assert "backend hooks" in out
        # Names the declared hooks, so the operator can tell which code changed.
        assert "routes" in out and "on_startup" in out
        # States the actual timing: a running gateway reconciles the change
        # automatically (the reconciler picks it up), and a stopped one loads it on
        # next start -- so it must NOT tell the operator a manual restart is
        # required (that was true only before the reconciler landed).
        assert "reloads them automatically" in out
        assert "next start" in out
        assert "restart" not in out
        # The enable itself still reports success -- the notice is additive.
        from kiro_crew.apps.manager import _read_installed

        meta = _read_installed("cli-test-app")
        assert meta is not None and meta.enabled is True

    def test_enable_says_nothing_for_an_app_without_hooks(self, tmp_path, app_env, capsys):
        """No hooks means nothing in-process can be stale -- stay quiet."""
        install_app(_make_app_source(tmp_path))

        self._enable()

        out = capsys.readouterr().out
        assert "backend hooks" not in out
        assert "restart" not in out

    def test_file_only_enable_of_an_exec_backend_on_windows_says_it_will_not_start(
        self, tmp_path, app_env, monkeypatch, capsys
    ):
        """Native Windows refuses an exec backend, so no restart starts it."""
        src = _make_app_source(tmp_path)
        manifest_path = src / APP_MANIFEST_FILENAME
        manifest = json.loads(manifest_path.read_text())
        manifest["backend"] = {"type": "exec", "entryPoint": "run.sh"}
        manifest_path.write_text(json.dumps(manifest, indent=2))
        (src / "run.sh").write_text("#!/bin/sh\necho hi\n")
        assert install_app(src).ok
        monkeypatch.setattr("kiro_crew.platform_compat.IS_POSIX", False)

        from kiro_crew.cli_commands import _print_file_only_app_result

        _print_file_only_app_result("cli-test-app", enabled=True)

        out = capsys.readouterr().out
        assert "declares an exec (shell launcher) backend" in out
        assert "not supported on native Windows" in out
        assert "restart the gateway" not in out

    def test_notice_helper_tolerates_a_malformed_backend_block(self, tmp_path, app_env):
        """A hand-edited app.json must not turn the notice into a crash.

        ``backend`` and ``backend.hooks`` are user-editable JSON, so either can
        arrive as a non-dict. The helper reports "nothing to warn about" rather
        than raising out of a successful enable.
        """
        from kiro_crew.cli_commands import _warn_hooks_need_restart

        install_app(_make_app_source(tmp_path))
        app_json = app_env["home"] / "apps" / "cli-test-app" / APP_MANIFEST_FILENAME
        data = json.loads(app_json.read_text())
        data["backend"] = {"hooks": "backend.routes:register_routes"}
        app_json.write_text(json.dumps(data))

        assert _warn_hooks_need_restart("cli-test-app") is False


class TestEnableRegistersCrons:
    """CLI `app enable` must promote manifest crons into the scheduler store.

    The CLI cannot reach the running CronService, so it writes the shared on-disk store,
    which the gateway's timer tick re-syncs by content digest. Without that the crons lie
    dormant until a restart.
    """

    CRONS = [
        {
            "name": "poller",
            "every": 900,
            "message": "poll things",
            "agent": "app-agent",
            "silent": True,
        }
    ]

    def _store_job_names(self):
        from kiro_crew.config import config_dir
        from kiro_crew.cron import CronService

        svc = CronService(base_dir=config_dir())
        return [j.name for j in svc.list_jobs(include_disabled=True)]

    def _enable(self):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        ns = argparse.Namespace(app_action="enable", name="cli-test-app")
        _handle_app(ns)

    def test_enable_registers_manifest_crons_in_store(self, tmp_path, app_env):
        src = _make_app_source(tmp_path, crons=self.CRONS)
        install_app(src)

        assert self._store_job_names() == []  # nothing before enable
        self._enable()

        names = self._store_job_names()
        assert names == ["cli-test-app/poller"]

        # Ownership tag must match what disable-side cleanup removes by.
        from kiro_crew.config import config_dir
        from kiro_crew.cron import CronService

        svc = CronService(base_dir=config_dir())
        job = svc.list_jobs(include_disabled=True)[0]
        assert job.created_by == "app:cli-test-app"

    def test_enable_twice_is_idempotent(self, tmp_path, app_env):
        src = _make_app_source(tmp_path, crons=self.CRONS)
        install_app(src)

        self._enable()
        self._enable()

        assert self._store_job_names() == ["cli-test-app/poller"]

    def test_concurrent_registration_persists_single_job(self, tmp_path, app_env):
        """Two registrars with stale absent-snapshots must not persist duplicates.

        The CLI-enable-vs-gateway-boot race: both services see the name absent, then add.
        ``add_job_if_absent_async`` checks and appends under one store lock, so one wins.
        """
        import asyncio

        from kiro_crew.apps.cron_sdk import CronSDK
        from kiro_crew.config import config_dir
        from kiro_crew.cron import CronService

        async def _race() -> list:
            # Two independent store-backed services, as in separate processes;
            # both snapshot the store before either has appended.
            svc_a = CronService(base_dir=config_dir())
            svc_a._load()
            svc_b = CronService(base_dir=config_dir())
            svc_b._load()
            return await asyncio.gather(
                CronSDK("cli-test-app", svc_a).add_job_if_absent_async(
                    "cli-test-app/poller",
                    "poll things",
                    every_secs=900,
                    agent="app-agent",
                ),
                CronSDK("cli-test-app", svc_b).add_job_if_absent_async(
                    "cli-test-app/poller",
                    "poll things",
                    every_secs=900,
                    agent="app-agent",
                ),
            )

        results = asyncio.run(_race())

        assert self._store_job_names() == ["cli-test-app/poller"]
        # Exactly one registrar won; the loser observed the existing job.
        assert sorted(r is None for r in results) == [False, True]

    def test_disable_removes_registered_crons(self, tmp_path, app_env):
        import argparse

        from kiro_crew.cli_commands import _handle_app

        src = _make_app_source(tmp_path, crons=self.CRONS)
        install_app(src)
        self._enable()
        assert self._store_job_names() == ["cli-test-app/poller"]

        ns = argparse.Namespace(app_action="disable", name="cli-test-app")
        _handle_app(ns)

        assert self._store_job_names() == []

    def test_enable_without_crons_registers_nothing(self, tmp_path, app_env):
        src = _make_app_source(tmp_path)  # no crons in manifest
        install_app(src)

        self._enable()

        assert self._store_job_names() == []
