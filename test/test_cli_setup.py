"""The ``kirocrew setup`` wizard, ``kirocrew manifest`` and the files under ``config_dir()``.

The workspace-directory and timezone prompts (with system timezone detection), the alias lookup,
the Slack app manifest, the prerequisite check, the ``project_dir`` pointer read from, and the
Slack-token ``.env`` written to, ``config_dir()``, the listener port ``logout`` reads its secret
for, and which messaging channels ``setup`` configures.
"""

import io
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from cli_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _doctor_reads_the_warm_probe_cache,
)


class TestSetupWorkspaceDir:
    """Tests for _setup_workspace_dir prompt default and label logic."""

    def test_uses_saved_path_as_default(self, tmp_path, monkeypatch):
        ws_file = tmp_path / "workspace_dir"
        ws_file.write_text("/custom/workspace\n")
        custom_dir = tmp_path / "custom"
        monkeypatch.setattr("kiro_crew.cli_setup._workspace_dir_file", lambda: ws_file)
        with patch("builtins.input", return_value=str(custom_dir)) as mock_input:
            from kiro_crew.cli_setup import _setup_workspace_dir

            _setup_workspace_dir()
        prompt = mock_input.call_args[0][0]
        # Path() normalizes separators, so the POSIX literal only matches on
        # POSIX; compare against the normalized form on every platform.
        assert str(Path("/custom/workspace")) in prompt

    def test_shows_configured_label_when_saved(self, tmp_path, monkeypatch, capsys):
        ws_file = tmp_path / "workspace_dir"
        ws_file.write_text("/custom/workspace\n")
        custom_dir = tmp_path / "custom"
        monkeypatch.setattr("kiro_crew.cli_setup._workspace_dir_file", lambda: ws_file)
        with patch("builtins.input", return_value=str(custom_dir)):
            from kiro_crew.cli_setup import _setup_workspace_dir

            _setup_workspace_dir()
        output = capsys.readouterr().out
        assert "Configured:" in output

    def test_shows_default_label_when_no_saved(self, tmp_path, monkeypatch, capsys):
        ws_file = tmp_path / "no_such_file"
        custom_dir = tmp_path / "ws"
        monkeypatch.setattr("kiro_crew.cli_setup._workspace_dir_file", lambda: ws_file)
        with patch("builtins.input", return_value=str(custom_dir)):
            from kiro_crew.cli_setup import _setup_workspace_dir

            _setup_workspace_dir()
        output = capsys.readouterr().out
        assert "Default:" in output

    def test_a_default_that_cannot_be_probed_offers_home_workplace(
        self, tmp_path, monkeypatch, capsys
    ):
        """The macOS /Volumes probe raises when /Volumes cannot be searched."""

        def probe():
            raise PermissionError(13, "Permission denied", "/Volumes/workplace")

        ws_file = tmp_path / "no_such_file"
        monkeypatch.setattr("kiro_crew.cli_setup._workspace_dir_file", lambda: ws_file)
        monkeypatch.setattr("kiro_crew.cli_setup._default_workspace_base", probe)
        with patch("builtins.input", return_value=str(tmp_path / "ws")):
            from kiro_crew.cli_setup import _setup_workspace_dir

            _setup_workspace_dir()
        output = capsys.readouterr().out
        assert str(Path.home() / "workplace" / "kirocrew-workspace") in output

    @staticmethod
    def _run_with_chat_config(
        tmp_path,
        monkeypatch,
        default_project="",
        workspace_folder="",
        workspace_path=None,
        session_folder_root="",
        load=None,
    ):
        """Run the step against a ``dashboard.default_project`` and a workspace folder.

        *workspace_folder* is what ``default_project_dir`` answers: ``""`` when the
        default workspace's folder is missing or unusable. *workspace_path* is what
        ``workspace_dir_for`` answers, an existing folder unless given.
        """
        cfg = SimpleNamespace(
            dashboard=SimpleNamespace(
                default_project=default_project, session_folder_root=session_folder_root
            )
        )
        monkeypatch.setattr(
            "kiro_crew.cli_setup_chat_folder.KiroCrewConfig",
            SimpleNamespace(load=load or (lambda: cfg)),
        )
        monkeypatch.setattr(
            "kiro_crew.cli_setup_chat_folder.default_project_dir",
            lambda _workspace=None: workspace_folder,
        )
        monkeypatch.setattr(
            "kiro_crew.cli_setup_chat_folder.workspace_dir_for",
            lambda _workspace=None: workspace_path or tmp_path,
        )
        monkeypatch.setattr(
            "kiro_crew.cli_setup._workspace_dir_file", lambda: tmp_path / "no_such_file"
        )
        with patch("builtins.input", return_value=str(tmp_path / "ws")):
            from kiro_crew.cli_setup import _setup_workspace_dir

            _setup_workspace_dir()

    def test_names_the_folder_dashboard_chats_start_in(self, tmp_path, monkeypatch, capsys):
        """The saved folder is not where dashboard chats run, so the step names both."""
        chat_dir = str(tmp_path / "chat-workspace")
        self._run_with_chat_config(tmp_path, monkeypatch, workspace_folder=chat_dir)
        output = capsys.readouterr().out
        assert f"Dashboard chats start in the default workspace's folder: {chat_dir}" in output
        assert "workspaces.<name>.dir" in output
        assert "KIROCREW_WORKSPACE" in output

    def test_names_the_dashboard_default_project_when_it_applies(
        self, tmp_path, monkeypatch, capsys
    ):
        """A usable ``dashboard.default_project`` is where a new chat starts, as slot create picks."""
        project = tmp_path / "proj"
        project.mkdir()
        unused = str(tmp_path / "unused")
        self._run_with_chat_config(
            tmp_path, monkeypatch, default_project=str(project), workspace_folder=unused
        )
        output = capsys.readouterr().out
        assert f"Dashboard chats start in: {os.path.realpath(project)}" in output
        assert "set by `dashboard.default_project`" in output
        assert unused not in output

    def test_a_missing_dashboard_default_project_falls_back_to_the_workspace(
        self, tmp_path, monkeypatch, capsys
    ):
        chat_dir = str(tmp_path / "chat-workspace")
        self._run_with_chat_config(
            tmp_path,
            monkeypatch,
            default_project=str(tmp_path / "missing"),
            workspace_folder=chat_dir,
        )
        output = capsys.readouterr().out
        assert f"Dashboard chats start in the default workspace's folder: {chat_dir}" in output

    def test_an_unusable_workspace_folder_is_named_as_no_project(
        self, tmp_path, monkeypatch, capsys
    ):
        """Slot create leaves Project empty when the existing folder is refused, so setup names none."""
        self._run_with_chat_config(tmp_path, monkeypatch)
        output = capsys.readouterr().out
        assert "Dashboard chats start with no project" in output
        assert "Dashboard chats start in" not in output
        assert "workspaces.<name>.dir" in output

    def test_a_missing_folder_outside_the_base_is_named_as_no_project(
        self, tmp_path, monkeypatch, capsys
    ):
        """The gateway creates only the base workspace folder, so a missing other one stays missing."""
        missing = tmp_path / "not-yet"
        self._run_with_chat_config(tmp_path, monkeypatch, workspace_path=missing)
        output = capsys.readouterr().out
        assert "Dashboard chats start with no project" in output
        assert "created when the gateway first starts" not in output

    def test_a_fresh_data_home_names_its_workspace_folder(self, tmp_path, monkeypatch, capsys):
        """An empty data home has no ``workspace`` folder yet; setup still names it."""
        home = tmp_path / "crew-home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(
            "kiro_crew.cli_setup._workspace_dir_file", lambda: tmp_path / "no_such_file"
        )
        with patch("builtins.input", return_value=str(tmp_path / "ws")):
            from kiro_crew.cli_setup import _setup_workspace_dir

            _setup_workspace_dir()
        output = capsys.readouterr().out
        folder = home / "workspace"
        assert f"Dashboard chats start in the default workspace's folder: {folder}" in output
        assert "created when the gateway first starts" in output
        assert "no project" not in output

    def test_names_the_session_folder_root_when_set(self, tmp_path, monkeypatch, capsys):
        """Slot create gives each new chat a folder under this root before any default."""
        root = str(tmp_path / "sessions")
        chat_dir = str(tmp_path / "chat-workspace")
        self._run_with_chat_config(
            tmp_path, monkeypatch, workspace_folder=chat_dir, session_folder_root=root
        )
        output = capsys.readouterr().out
        assert f"a folder of its own under: {root}" in output
        assert "dashboard.session_folder_root" in output
        assert f"Dashboard chats start in the default workspace's folder: {chat_dir}" in output

    def test_an_unloadable_config_does_not_stop_setup(self, tmp_path, monkeypatch, capsys):
        """The note is informational: a config that cannot load leaves setup going on."""

        def unloadable():
            raise RuntimeError("config cannot load")

        self._run_with_chat_config(tmp_path, monkeypatch, load=unloadable)
        output = capsys.readouterr().out
        assert "The folder dashboard chats start in could not be resolved" in output
        assert f"Workspace: {tmp_path / 'ws'}" in output

    @pytest.mark.parametrize("interactive", [True, False])
    def test_refused_answer_keeps_the_configured_folder(
        self, tmp_path, monkeypatch, capsys, interactive
    ):
        configured = tmp_path / "kc-quoted"
        ws_file = tmp_path / "workspace_dir"
        ws_file.write_text(f"{configured}\n")
        monkeypatch.setattr("kiro_crew.cli_setup._workspace_dir_file", lambda: ws_file)
        monkeypatch.setattr(sys.stdin, "isatty", lambda: interactive, raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: interactive, raising=False)
        with patch("builtins.input", side_effect=["work", ""]) as mock_input:
            from kiro_crew.cli_setup import _setup_workspace_dir

            _setup_workspace_dir()
        output = capsys.readouterr().out
        assert "Cannot create work: not an absolute path" in output
        assert "platform default" not in output
        assert mock_input.call_count == (2 if interactive else 1)
        if not interactive:
            assert f"Keeping the configured folder: {configured}" in output
        assert ws_file.read_text().strip() == str(configured)


class TestSetupTimezone:
    def test_auto_detect_from_tz_env(self, monkeypatch):
        """TZ env var is checked before /etc/localtime."""
        from kiro_crew.cli_setup import _detect_system_timezone

        monkeypatch.setenv("TZ", "Europe/London")
        assert _detect_system_timezone() == "Europe/London"

    def test_auto_detect_tz_env_with_colon(self, monkeypatch):
        """TZ env var with glibc colon prefix is handled."""
        from kiro_crew.cli_setup import _detect_system_timezone

        monkeypatch.setenv("TZ", ":America/Chicago")
        assert _detect_system_timezone() == "America/Chicago"

    def test_windows_uses_tzlocal_when_no_posix_signal(self, monkeypatch):
        """On Windows (no TZ, no /etc/localtime), the zone comes from tzlocal —
        otherwise the product silently ran in UTC and cron fired hours off."""
        import sys
        import types

        from kiro_crew import cli_setup

        monkeypatch.delenv("TZ", raising=False)
        monkeypatch.setattr(cli_setup.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(cli_setup.Path, "is_symlink", lambda self: False)
        fake_tzlocal = types.SimpleNamespace(get_localzone_name=lambda: "America/Los_Angeles")
        monkeypatch.setitem(sys.modules, "tzlocal", fake_tzlocal)

        assert cli_setup._detect_system_timezone() == "America/Los_Angeles"

    def test_windows_tzlocal_missing_degrades_to_empty(self, monkeypatch):
        """A source checkout without tzlocal must skip-and-ask, never crash."""
        import builtins

        from kiro_crew import cli_setup

        monkeypatch.delenv("TZ", raising=False)
        monkeypatch.setattr(cli_setup.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(cli_setup.Path, "is_symlink", lambda self: False)
        real_import = builtins.__import__

        def _no_tzlocal(name, *args, **kwargs):
            if name == "tzlocal":
                raise ImportError("no tzlocal")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _no_tzlocal)
        assert cli_setup._detect_system_timezone() == ""

    def test_input_or_skip_returns_none_on_empty_and_raises_on_eof(self, monkeypatch):
        """Empty input keeps the caller's default (returns None as the "skip"
        sentinel). A closed/piped stdin raises _SetupAborted so the wizard exits
        cleanly at the top level rather than tracebacking at the NEXT bare
        input() call in a later step."""
        from kiro_crew.cli_setup import _input_or_skip, _SetupAborted

        monkeypatch.setattr("builtins.input", lambda _p: "")
        assert _input_or_skip("tz: ") is None

        def _raise_eof(_prompt):
            raise EOFError

        monkeypatch.setattr("builtins.input", _raise_eof)
        with pytest.raises(_SetupAborted):
            _input_or_skip("tz: ")

    def test_timezone_retry_eof_propagates_setup_aborted(self, tmp_path, monkeypatch):
        """EOF on any prompt inside a step propagates _SetupAborted so the
        top-level catch can exit cleanly with one line, rather than leaving the
        next step to traceback."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("{}")
        monkeypatch.setattr("kiro_crew.cli_setup.config_path", lambda: cfg_file)

        from kiro_crew.cli_setup import _setup_timezone, _SetupAborted

        answers = iter(["Not/AZone"])

        def _input(_prompt):
            try:
                return next(answers)
            except StopIteration:
                raise EOFError

        with patch("builtins.input", _input):
            with patch("kiro_crew.cli_setup._detect_system_timezone", return_value=""):
                with pytest.raises(_SetupAborted):
                    _setup_timezone()

        # Skipped: no timezone persisted.
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert not data.get("timezone")

    def test_a_detected_zone_is_shown_and_local_is_the_default(self, tmp_path, monkeypatch, capsys):
        """The detected zone is shown, but pressing Enter saves "local", which keeps
        following the computer after it travels; a fixed name would not."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("{}")
        monkeypatch.setattr("kiro_crew.cli_setup.config_path", lambda: cfg_file)

        from kiro_crew.cli_setup import _setup_timezone

        with patch("builtins.input", return_value="") as mock_input:
            with patch(
                "kiro_crew.cli_setup._detect_system_timezone",
                return_value="America/Los_Angeles",
            ):
                _setup_timezone()

        assert "[local]" in mock_input.call_args[0][0]
        assert "Detected: America/Los_Angeles" in capsys.readouterr().out
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert data["timezone"] == "local"

    def test_a_detected_zone_typed_in_is_saved_as_typed(self, tmp_path, monkeypatch):
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("{}")
        monkeypatch.setattr("kiro_crew.cli_setup.config_path", lambda: cfg_file)

        from kiro_crew.cli_setup import _setup_timezone

        with patch("builtins.input", return_value="America/Los_Angeles"):
            with patch(
                "kiro_crew.cli_setup._detect_system_timezone",
                return_value="America/Los_Angeles",
            ):
                _setup_timezone()

        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert data["timezone"] == "America/Los_Angeles"

    def test_local_in_any_case_is_saved_as_local(self, tmp_path, monkeypatch):
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("{}")
        monkeypatch.setattr("kiro_crew.cli_setup.config_path", lambda: cfg_file)

        from kiro_crew.cli_setup import _setup_timezone

        with patch("builtins.input", return_value="Local"):
            with patch("kiro_crew.cli_setup._detect_system_timezone", return_value=""):
                _setup_timezone()

        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert data["timezone"] == "local"

    def test_manual_entry(self, tmp_path, monkeypatch):
        """When no auto-detect, user types timezone manually."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("{}")
        monkeypatch.setattr("kiro_crew.cli_setup.config_path", lambda: cfg_file)

        from kiro_crew.cli_setup import _setup_timezone

        with patch("builtins.input", return_value="America/New_York"):
            with patch("kiro_crew.cli_setup._detect_system_timezone", return_value=""):
                _setup_timezone()

        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert data["timezone"] == "America/New_York"

    def test_skip_on_empty_input(self, tmp_path, monkeypatch, capsys):
        """Empty input skips timezone setup, and says the undetected zone means UTC."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("{}")
        monkeypatch.setattr("kiro_crew.cli_setup.config_path", lambda: cfg_file)

        from kiro_crew.cli_setup import _setup_timezone

        with patch("builtins.input", return_value=""):
            with patch("kiro_crew.cli_setup._detect_system_timezone", return_value=""):
                _setup_timezone()

        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert "timezone" not in data
        # The runtime cannot detect the zone either, so these jobs run in UTC.
        output = capsys.readouterr().out
        assert "run in UTC until this computer's time zone can be detected" in output
        assert "follow this computer's time zone" not in output

    def test_invalid_timezone_rejected(self, tmp_path, monkeypatch, capsys):
        """Invalid timezone is rejected, not saved."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("{}")
        monkeypatch.setattr("kiro_crew.cli_setup.config_path", lambda: cfg_file)

        from kiro_crew.cli_setup import _setup_timezone

        with patch("builtins.input", return_value="Invalid/Timezone"):
            with patch("kiro_crew.cli_setup._detect_system_timezone", return_value=""):
                _setup_timezone()

        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert "timezone" not in data
        output = capsys.readouterr().out
        assert "Unknown timezone" in output

    def test_keeps_existing_on_enter(self, tmp_path, monkeypatch):
        """Re-running setup with existing timezone keeps it on Enter."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(json.dumps({"timezone": "America/Chicago"}))
        monkeypatch.setattr("kiro_crew.cli_setup.config_path", lambda: cfg_file)

        from kiro_crew.cli_setup import _setup_timezone

        with patch("builtins.input", return_value=""):
            _setup_timezone()

        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert data["timezone"] == "America/Chicago"

    def test_corrupted_config_not_overwritten(self, tmp_path, monkeypatch, capsys):
        """Corrupted config file is not overwritten."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("not json {{{")
        monkeypatch.setattr("kiro_crew.cli_setup.config_path", lambda: cfg_file)

        from kiro_crew.cli_setup import _setup_timezone

        _setup_timezone()

        assert cfg_file.read_text(encoding="utf-8") == "not json {{{"
        output = capsys.readouterr().out
        assert "Could not read" in output


class TestGetAlias:
    """Tests for _get_alias."""

    def test_returns_user_env(self, monkeypatch):
        monkeypatch.setenv("USER", "testuser")
        from kiro_crew.cli_setup import _get_alias

        assert _get_alias() == "testuser"

    def test_a_domain_qualified_user_gives_the_plain_account_name(self, monkeypatch):
        # Win32-OpenSSH sets USER to domain\user for a domain account.
        monkeypatch.setenv("USER", "contoso\\tester")
        monkeypatch.setattr(
            "kiro_crew.snapshot_build._DOMAIN_QUALIFIED_ACCOUNTS", True, raising=False
        )
        from kiro_crew.cli_setup import _get_alias

        assert _get_alias() == "tester"

    def test_falls_back_to_getlogin(self, monkeypatch):
        monkeypatch.delenv("USER", raising=False)
        with patch("os.getlogin", return_value="loginuser"):
            from kiro_crew.cli_setup import _get_alias

            assert _get_alias() == "loginuser"

    def test_falls_back_to_prompt(self, monkeypatch):
        monkeypatch.delenv("USER", raising=False)
        with (
            patch("os.getlogin", side_effect=OSError("no tty")),
            patch("builtins.input", return_value="prompted"),
        ):
            from kiro_crew.cli_setup import _get_alias

            assert _get_alias() == "prompted"

    def test_exits_when_no_alias(self, monkeypatch):
        monkeypatch.delenv("USER", raising=False)
        with (
            patch("os.getlogin", side_effect=OSError("no tty")),
            patch("builtins.input", return_value=""),
        ):
            from kiro_crew.cli_setup import _get_alias

            try:
                _get_alias()
                assert False, "should have exited"
            except SystemExit as e:
                assert e.code == 1

    @pytest.mark.parametrize(
        "no_answer",
        [EOFError(), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")],
    )
    def test_exits_with_alias_hint_when_stdin_has_no_answer(self, monkeypatch, capsys, no_answer):
        monkeypatch.delenv("USER", raising=False)
        with (
            patch("os.getlogin", side_effect=OSError("no tty")),
            patch("builtins.input", side_effect=no_answer),
        ):
            from kiro_crew.cli_setup import _get_alias

            with pytest.raises(SystemExit) as exc:
                _get_alias()

        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "Cannot determine username" in err
        assert "--alias" in err


class TestManifest:
    """Tests for _manifest."""

    def test_packaged_manifest_declares_complete_oauth_scopes(self):
        import yaml

        from kiro_crew import slack_manifest

        manifest = yaml.safe_load(slack_manifest.render("scope-test"))
        assert manifest["oauth_config"]["scopes"] == {
            "bot": [
                "app_mentions:read",
                "channels:history",
                "channels:read",
                "chat:write",
                "commands",
                "files:read",
                "files:write",
                "groups:read",
                "im:history",
                "im:read",
                "im:write",
                "reactions:write",
                "users:read",
                "users:read.email",
            ],
        }
        bot_events = manifest["settings"]["event_subscriptions"]["bot_events"]
        assert "message.groups" not in bot_events
        assert "app_mention" in bot_events

    def _patch_template(
        self, content="name: KiroCrew-{{ALIAS}}\ndisplay_name: KiroCrew-{{ALIAS}}\n"  # brand-ok
    ):
        """Patch importlib.resources.files to return a fake template.

        Patched on ``slack_manifest`` — the single module that reads the packaged
        template for the CLI, the dashboard handler, and the exfil validator.
        """
        mock_resource = MagicMock()
        mock_resource.joinpath.return_value.read_text.return_value = content
        return patch("kiro_crew.slack_manifest._pkg_files", return_value=mock_resource)

    def test_renders_alias_to_stdout(self, capsys):
        with self._patch_template():
            from kiro_crew.cli_setup import _manifest

            _manifest(alias="alice")
        out = capsys.readouterr().out
        assert "KiroCrew-alice" in out  # brand-ok
        assert "{{ALIAS}}" not in out

    def test_writes_to_output_file(self, tmp_path):
        out_file = tmp_path / "sub" / "out.yaml"
        with self._patch_template("name: KiroCrew-{{ALIAS}}\n"):  # brand-ok
            from kiro_crew.cli_setup import _manifest

            _manifest(alias="bob", output=str(out_file))
        assert out_file.exists()
        assert "KiroCrew-bob" in out_file.read_text(encoding="utf-8")  # brand-ok

    def test_no_alias_names_the_app_for_a_domain_qualified_user(self, monkeypatch, tmp_path):
        # Win32-OpenSSH sets USER to domain\user for a domain account.
        monkeypatch.setenv("USER", "contoso\\tester")
        monkeypatch.setattr(
            "kiro_crew.snapshot_build._DOMAIN_QUALIFIED_ACCOUNTS", True, raising=False
        )
        out_file = tmp_path / "out.yaml"
        with self._patch_template("name: KiroCrew-{{ALIAS}}\n"):  # brand-ok
            from kiro_crew.cli_setup import _manifest

            _manifest(output=str(out_file))
        assert "KiroCrew-tester" in out_file.read_text(encoding="utf-8")  # brand-ok

    def test_creates_parent_dirs(self, tmp_path):
        out_file = tmp_path / "deep" / "nested" / "out.yaml"
        with self._patch_template("name: KiroCrew-{{ALIAS}}\n"):  # brand-ok
            from kiro_crew.cli_setup import _manifest

            _manifest(alias="carol", output=str(out_file))
        assert out_file.exists()

    @pytest.mark.parametrize("target", ["a-directory", "a-file/out.yaml"])
    def test_unwritable_output_is_one_error_line(self, tmp_path, capsys, target):
        (tmp_path / "a-directory").mkdir()
        (tmp_path / "a-file").write_text("", encoding="utf-8")
        out_file = tmp_path / target
        with self._patch_template("name: KiroCrew-{{ALIAS}}\n"):  # brand-ok
            from kiro_crew.cli_setup import _manifest

            try:
                with pytest.raises(SystemExit) as exc_info:
                    _manifest(alias="erin", output=str(out_file))
            except OSError as exc:
                pytest.fail(f"a raw {type(exc).__name__} escaped instead of an error line: {exc}")
        assert exc_info.value.code == 1
        err_lines = [line for line in capsys.readouterr().err.splitlines() if line.strip()]
        assert len(err_lines) == 1
        assert err_lines[0].startswith(f"❌ Could not write {out_file}: ")

    def test_exits_when_template_missing(self):
        mock_resource = MagicMock()
        mock_resource.joinpath.return_value.read_text.side_effect = FileNotFoundError
        with patch("kiro_crew.slack_manifest._pkg_files", return_value=mock_resource):
            from kiro_crew.cli_setup import _manifest

            try:
                _manifest(alias="dave")
                assert False, "should have exited"
            except SystemExit as e:
                assert e.code == 1

    def test_rejects_invalid_alias(self):
        from kiro_crew.cli_setup import _manifest

        for bad in ["a\nb", "foo:bar", "x{{y}}", "hello world"]:
            try:
                _manifest(alias=bad)
                assert False, f"should have exited for alias={bad!r}"
            except SystemExit as e:
                assert e.code == 1

    def test_url_flag_prints_creation_link(self, capsys):
        with self._patch_template("# comment\nname: KiroCrew-{{ALIAS}}\n"):  # brand-ok
            from kiro_crew.cli_setup import _manifest

            _manifest(alias="alice", url=True)
        out = capsys.readouterr().out
        assert "https://api.slack.com/apps?new_app=1&manifest_yaml=" in out
        assert "KiroCrew-alice" in out  # alias substituted  # brand-ok
        assert "%0A" in out  # newlines are URL-encoded
        assert "\nname:" not in out  # raw YAML not printed
        assert "%23" not in out  # comments stripped from URL


class TestEnsurePrerequisites:
    """Tests for _ensure_prerequisites return value."""

    def test_returns_true_when_all_satisfied(self):
        from kiro_crew.cli_setup import _ensure_prerequisites

        with (
            patch("kiro_crew.cli_setup.shutil.which", return_value="/usr/bin/kiro-cli"),
            patch("kiro_crew.cli_doctor.subprocess.run", return_value=MagicMock(returncode=0)),
        ):
            assert _ensure_prerequisites() is True

    def test_returns_true_when_optional_kiro_absent(self):
        """kiro-cli's absence must not block setup.

        _ensure_prerequisites only prints guidance for missing tooling (it does
        no installs and imposes no login prerequisite) and always returns True so
        setup proceeds even when the kiro-cli backend is not yet on PATH.
        """
        from kiro_crew.cli_setup import _ensure_prerequisites

        with patch("kiro_crew.cli_setup.shutil.which", return_value=None):
            assert _ensure_prerequisites() is True

    @pytest.mark.parametrize("bundle_route", [True, False])
    def test_node_advice_follows_the_kas_bundle_route(self, monkeypatch, capsys, bundle_route):
        """When every role runs on the bundle the engine runs its own Node, as doctor says."""
        from kiro_crew.agent_sdk import kas_bundle
        from kiro_crew.cli_setup import _ensure_prerequisites

        monkeypatch.setattr("kiro_crew.cli_setup.shutil.which", lambda name, **_kw: None)
        monkeypatch.setattr(kas_bundle, "kas_selected_for_every_role", lambda: bundle_route)
        monkeypatch.setattr(
            kas_bundle, "installed_bundle", lambda: SimpleNamespace(node_version="22.23.3")
        )
        _ensure_prerequisites()
        out = capsys.readouterr().out
        assert ("install Node.js" in out) is not bundle_route
        assert ("not needed (KAS runs its engine bundle's own Node 22.23.3)" in out) is bundle_route


class TestConfigDirOverride:
    """Tests that CLI functions respect KIROCREW_HOME env var via config_dir()."""

    def test_project_dir_file_uses_config_dir(self, tmp_path, monkeypatch):
        """_project_dir_file() returns path under config_dir(), not hardcoded home."""
        monkeypatch.setattr("kiro_crew.cli.config_dir", lambda: tmp_path)

        from kiro_crew.cli import _project_dir_file

        assert _project_dir_file() == tmp_path / "project_dir"

    def test_detect_project_dir_reads_from_config_dir(self, tmp_path, monkeypatch):
        """_detect_project_dir reads saved path from config_dir()/project_dir."""
        proj = tmp_path / "my_project"
        proj.mkdir()
        (proj / "skills").mkdir()
        (proj / "src" / "kiro_crew").mkdir(parents=True)

        config_home = tmp_path / "custom_config"
        config_home.mkdir()
        (config_home / "project_dir").write_text(str(proj) + "\n")

        monkeypatch.setattr("kiro_crew.cli.config_dir", lambda: config_home)
        # "CWD has no project markers" has to be pinned, not assumed of tmp_path:
        # the walk climbs every ancestor, and a temp root under a checkout (a
        # developer's `TMPDIR=./tmp`) puts the real `skills/` + `src/kiro_crew`
        # above it. The seam the walk reads is `Path.cwd()`, so it answers a
        # fabricated, marker-free location; the path is never created because
        # `resolve()` is lexical for a missing path and nothing here opens it.
        monkeypatch.setattr(
            Path,
            "cwd",
            classmethod(lambda cls: cls("/kc-detect-project-dir-has-no-markers/cwd")),
        )

        from kiro_crew.cli import _detect_project_dir

        assert _detect_project_dir() == str(proj)

    def test_detect_project_dir_reads_a_non_utf8_saved_file_as_none(self, tmp_path, monkeypatch):
        """A saved path that is not UTF-8 reads as none, so startup reaches doctor."""
        config_home = tmp_path / "custom_config"
        config_home.mkdir()
        (config_home / "project_dir").write_bytes(b"/home/\xff\xfe/clone\n")
        monkeypatch.setattr("kiro_crew.cli.config_dir", lambda: config_home)
        # Marker-free CWD, pinned the same way as the test above.
        monkeypatch.setattr(
            Path,
            "cwd",
            classmethod(lambda cls: cls("/kc-detect-project-dir-has-no-markers/cwd")),
        )

        from kiro_crew.cli import _detect_project_dir

        assert _detect_project_dir() is None

    def test_detect_project_dir_no_agents_dir(self, tmp_path, monkeypatch):
        """Detection works without a project-level agents/ dir (removed in bbbc1f6e).

        Regression guard: agent config was consolidated into src/kiro_crew/config/
        and the root agents/ dir deleted, which silently broke detection (and the
        dashboard changelog) while the marker still required agents/ + skills/.
        """
        proj = tmp_path / "KiroCrew"  # brand-ok: checkout directory name
        (proj / "skills").mkdir(parents=True)
        (proj / "src" / "kiro_crew").mkdir(parents=True)
        assert not (proj / "agents").exists()

        monkeypatch.setattr("kiro_crew.cli.config_dir", lambda: tmp_path / "cfg")
        (tmp_path / "cfg").mkdir()
        monkeypatch.chdir(proj)

        from kiro_crew.cli import _detect_project_dir

        assert _detect_project_dir() == str(proj.resolve())

    def test_logout_reads_secret_for_listener_port(self, monkeypatch, capsys):
        """_logout resolves the secret paired with the requested listener."""
        read_secret = MagicMock(return_value="test-secret")
        monkeypatch.setattr("kiro_crew.cli_server.platform_compat.IS_POSIX", True)
        monkeypatch.setattr("kiro_crew.cli_server.read_local_secret", read_secret)

        from kiro_crew.cli_server import _logout

        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true}'
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        monkeypatch.setattr(
            "kiro_crew.cli_server._owner_verified_secret_urlopen",
            lambda req, port, timeout, *, operation="": __import__(
                "kiro_crew.cli_server", fromlist=["loopback_urlopen"]
            ).loopback_urlopen(req, timeout=timeout),
        )
        with patch("kiro_crew.cli_server.loopback_urlopen", return_value=mock_resp) as opener:
            _logout(5476)
        read_secret.assert_called_once_with(5476, dial_host="127.0.0.1")
        # The secret read for that listener is the one the request carries.
        assert opener.call_args.args[0].get_header("X-local-secret") == "test-secret"
        assert "All dashboard sessions revoked" in capsys.readouterr().out

    def test_setup_slack_tokens_writes_to_config_dir(self, tmp_path, monkeypatch):
        """_setup_slack_tokens writes .env to config_dir(), not ~/.kirocrew."""
        monkeypatch.setattr("kiro_crew.cli_setup.env_path", lambda: tmp_path / ".env")

        from kiro_crew.cli_setup import _setup_slack_tokens

        inputs = iter(["y", "xapp-test", "xoxb-test", "U12345"])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        _setup_slack_tokens()
        assert (tmp_path / ".env").exists()
        content = (tmp_path / ".env").read_text(encoding="utf-8")
        assert "xapp-test" in content

    def test_setup_slack_tokens_locks_env_to_owner(self, tmp_path, monkeypatch):
        """The credential write must route through atomic_write's owner
        lockdown: a bare chmod(0o600) is a silent no-op for Windows ACLs, and
        any lockdown applied only AFTER the tokens are on disk leaves them
        readable through the directory's inherited DACL in the failure window.
        The lockdown therefore lands on the temp file, before any token byte
        reaches it, and that temp sits in the masked staging directory rather
        than beside .env."""
        import os as os_mod

        import kiro_crew.cli_setup as cs
        from kiro_crew import platform_compat as pc

        env_file = tmp_path / ".env"
        monkeypatch.setattr("kiro_crew.cli_setup.env_path", lambda: env_file)
        inputs = iter(["y", "xapp-test", "xoxb-test", "U12345"])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        seen: list[tuple[Path, bool]] = []
        test_thread = threading.get_ident()
        real = pc.restrict_to_owner

        def _spy(path):
            # Record what the lockdown saw: the path, and whether the tokens
            # were already readable there at that moment. This thread only: the
            # SEL writer thread re-locks its non-empty log per append.
            if threading.get_ident() == test_thread:
                p = Path(path)
                seen.append((p.parent, "xoxb-test" in p.read_text(encoding="utf-8")))
            return real(path)

        monkeypatch.setattr(pc, "restrict_to_owner", _spy)
        cs._setup_slack_tokens()
        # Locked exactly once, on a file in the masked staging directory, while
        # it was still empty of tokens.
        assert seen == [(tmp_path / "auth-store-staging", False)]
        assert "xoxb-test" in env_file.read_text(encoding="utf-8")
        assert not list(tmp_path.glob("*.tmp"))  # no temp residue
        assert not list((tmp_path / "auth-store-staging").iterdir())
        if os_mod.name == "posix":
            assert env_file.stat().st_mode & 0o777 == 0o600

    def test_setup_slack_tokens_survives_a_lockdown_refusal(self, tmp_path, monkeypatch):
        """A host where the owner lockdown fails (e.g. SID resolution refused)
        must not abort the wizard with a traceback after the user already
        typed their tokens: the .env doctrine is enforce-and-warn, matching
        the dashboard credential writers."""
        import kiro_crew.cli_setup as cs
        from kiro_crew import platform_compat as pc

        env_file = tmp_path / ".env"
        monkeypatch.setattr("kiro_crew.cli_setup.env_path", lambda: env_file)
        inputs = iter(["y", "xapp-test", "xoxb-test", "U12345"])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.setattr(
            pc, "restrict_to_owner", MagicMock(side_effect=OSError("icacls failed"))
        )

        cs._setup_slack_tokens()  # must not raise
        assert "xoxb-test" in env_file.read_text(encoding="utf-8")
        assert not list(tmp_path.glob("*.tmp"))  # failure leaves no temp residue

    def test_setup_slack_tokens_aborts_when_shared_env_lock_is_held(
        self, tmp_path, monkeypatch, capsys
    ):
        """The Slack setup writer serializes on the SAME .env.lock the importer
        and the dashboard credential writers use, so it aborts (rather than
        racing the importer's commit and clobbering it) when another writer
        holds the lock — and leaves .env untouched."""
        import os as os_mod

        import kiro_crew.cli_setup as cs
        from kiro_crew import platform_compat as pc
        from kiro_crew.secrets.migrate import _env_lock_path

        env_file = tmp_path / ".env"
        env_file.write_text("EXISTING=1\n", encoding="utf-8")
        monkeypatch.setattr("kiro_crew.cli_setup.env_path", lambda: env_file)
        inputs = iter(["y", "xapp-test", "xoxb-test", "U12345"])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        # Simulate another writer (e.g. `kirocrew secrets import`) holding the
        # shared advisory lock.
        lock_path = _env_lock_path(env_file)
        held_fd = os_mod.open(lock_path, os_mod.O_CREAT | os_mod.O_RDWR, 0o600)
        assert pc.try_acquire_lock(held_fd, exclusive=True)
        try:
            cs._setup_slack_tokens()  # must not raise
            # .env is untouched — the aborted save did not write the tokens.
            assert env_file.read_text(encoding="utf-8") == "EXISTING=1\n"
        finally:
            pc.release_lock(held_fd)
            os_mod.close(held_fd)


class TestSetupChannelGating:
    """`kirocrew setup` runs the Slack steps only with --slack.

    Messaging channels are optional: the default wizard must configure none and
    instead print the pointer to connect channels later, while `--slack` opts
    into the guided Slack credential + slash-command steps.
    """

    def _run_setup(
        self,
        monkeypatch,
        tmp_path,
        argv=None,
        install_wrote: bool = True,
        sandbox_blocks: bool = False,
        stale_mcp=lambda: [],
        **kwargs,
    ):
        import kiro_crew.cli_setup as cs

        calls: list[str] = []
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)

        def _install(clean=False, _wrote_out=None, **_):
            if _wrote_out is not None:
                _wrote_out.append(install_wrote)
            return tmp_path / "agent.json"

        # Imported inside _setup_impl — patch at their source modules.
        monkeypatch.setattr("kiro_crew.agent.install_agent", _install)
        # Mirror the real signature (bin_dir, *, claim_existing): the setup path
        # passes claim_existing=True, and a stub that refused it would fail here
        # for a reason that has nothing to do with channel gating.
        monkeypatch.setattr("kiro_crew.agent.ensure_kirocrew_on_path", lambda *a, **k: None)
        monkeypatch.setattr("kiro_crew.mcp_cleanup.clean_stale_managed_mcp", stale_mcp)
        # Neutralize every unrelated wizard step so only the gating is under test.
        for name in (
            "_ensure_prerequisites",
            "_setup_workspace_dir",
            "_setup_timezone",
            "_maybe_setup_dashboard_url",
            "_maybe_setup_custom_domain",
            "_maybe_setup_cloud",
            "_ensure_default_agent_in_config",
        ):
            monkeypatch.setattr(cs, name, lambda *a, **k: None)
        monkeypatch.setattr(cs, "_setup_sandbox_consent", lambda: sandbox_blocks)
        monkeypatch.setattr(cs, "_setup_slack_tokens", lambda: calls.append("slack_tokens"))
        monkeypatch.setattr(cs, "_setup_slash_command", lambda: calls.append("slash_command"))
        monkeypatch.setattr(cs, "_setup_whatsapp", lambda: calls.append("whatsapp"))
        # Conductor-skill step catches Exception and continues.
        monkeypatch.setattr(
            cs, "KiroCrewConfig", MagicMock(load=MagicMock(side_effect=RuntimeError("no config")))
        )
        # Keep the macOS-only desktop-app input() prompt off the path.
        monkeypatch.setattr(cs.platform, "system", lambda: "Linux")

        if argv is None:
            cs._setup_impl(**kwargs)
        else:
            from kiro_crew.cli import main

            monkeypatch.setattr("sys.argv", argv)
            main()
        return calls

    @pytest.mark.parametrize("kind", ["locked folder", "unfinished save"])
    def test_setup_goes_on_when_the_stale_mcp_check_cannot_run(
        self, tmp_path, monkeypatch, capsys, kind
    ):
        from kiro_crew.mcp_file_save import HalfSaved

        path = tmp_path / "mcp.json"
        error = HalfSaved(path) if kind == "unfinished save" else PermissionError(13, "denied")
        self._run_setup(monkeypatch, tmp_path, stale_mcp=MagicMock(side_effect=error))
        out = capsys.readouterr().out
        assert f"Skipped the check for stale MCP entries: {error}" in out
        assert "Messaging Channels" in out

    def test_default_setup_skips_slack_steps(self, tmp_path, monkeypatch, capsys):
        """Default wizard: no Slack prompts, prints the channels pointer instead."""
        calls = self._run_setup(monkeypatch, tmp_path)
        assert calls == []
        out = capsys.readouterr().out
        assert "Messaging Channels" in out
        assert "setup --slack" in out

    def test_the_closing_hint_names_each_command_without_an_and_chain(
        self, tmp_path, monkeypatch, capsys
    ):
        """Windows PowerShell 5.1 rejects `&&`, so a pasted chain runs nothing.
        The line still says the gateway follows a clean doctor run, the stop
        that `&&` gave on other shells."""
        self._run_setup(monkeypatch, tmp_path)
        closing = capsys.readouterr().out.rstrip().splitlines()[-1]
        assert "&&" not in closing
        assert (
            "Run `kirocrew doctor`; when it reports no issues, run `kirocrew gateway`." in closing
        )

    @pytest.mark.parametrize(
        ("agent_only", "done"),
        [
            (
                False,
                "👻 Done! Run `kirocrew doctor`; when it reports no issues, run `kirocrew gateway`.",
            ),
            (True, "👻 Done! Try: kirocrew gateway"),
        ],
        ids=["wizard", "agent-only"],
    )
    def test_the_closing_line_says_no_agent_can_run_while_the_sandbox_refuses_all(
        self, tmp_path, monkeypatch, capsys, agent_only, done
    ):
        """A host the sandbox step leaves refusing every agent is not "Done!": the
        first chat would fail. Any other outcome keeps the closing line as it was."""
        self._run_setup(monkeypatch, tmp_path, sandbox_blocks=True, agent_only=agent_only)
        out = capsys.readouterr().out
        assert "Done!" not in out
        assert "no agent can run on this host yet" in out
        assert "`kirocrew doctor`" in out
        self._run_setup(monkeypatch, tmp_path, sandbox_blocks=False, agent_only=agent_only)
        assert capsys.readouterr().out.rstrip().splitlines()[-1] == done

    def test_a_rebuild_that_did_not_write_is_not_reported_installed(
        self, tmp_path, monkeypatch, capsys
    ):
        """An unreadable spec (or a refused shared home) is left as it was, and says so."""
        self._run_setup(monkeypatch, tmp_path, install_wrote=False, agent_only=True)
        out = capsys.readouterr().out
        assert "Agent config left unchanged" in out
        assert "Agent installed" not in out
        self._run_setup(monkeypatch, tmp_path, agent_only=True)
        assert "✅ Agent installed" in capsys.readouterr().out

    def test_agents_kept_on_old_settings_are_named_with_the_file(
        self, tmp_path, monkeypatch, capsys
    ):
        """The default agent was written; the ones built with ``agent.json`` were not."""
        from kiro_crew import agent

        overrides = tmp_path / "agent.json"
        overrides.write_text("", encoding="utf-8")
        monkeypatch.setattr(agent, "_user_overrides_path", lambda: overrides)
        self._run_setup(monkeypatch, tmp_path, agent_only=True)
        out = capsys.readouterr().out
        assert "✅ Agent installed" in out
        assert f"Some agents keep their last settings: Kiro Crew cannot read {overrides}" in out

    def test_slack_flag_opts_into_slack_steps(self, tmp_path, monkeypatch):
        """--slack runs the guided Slack credential + slash-command steps in order."""
        calls = self._run_setup(monkeypatch, tmp_path, slack=True)
        assert calls == ["slack_tokens", "slash_command"]

    def test_agent_only_with_slack_warns_and_skips_slack_steps(self, tmp_path, monkeypatch, capsys):
        """--agent-only --slack: no Slack steps run, but a notice explains why."""
        calls = self._run_setup(monkeypatch, tmp_path, agent_only=True, slack=True)
        assert calls == []
        out = capsys.readouterr().out
        assert "--slack is ignored with --agent-only" in out
        assert "setup --slack" in out

    def test_agent_only_without_slack_prints_no_notice(self, tmp_path, monkeypatch, capsys):
        """--agent-only alone: the guided-setup pointer is not printed."""
        calls = self._run_setup(monkeypatch, tmp_path, agent_only=True)
        assert calls == []
        out = capsys.readouterr().out
        assert "--slack is ignored" not in out

    def test_default_setup_names_whatsapp_among_the_connectable_channels(
        self, tmp_path, monkeypatch, capsys
    ):
        """The fallback blurb is where an operator learns which channels exist.
        Omitting WhatsApp made the only channel with an install prerequisite the
        one channel the wizard never mentions."""
        self._run_setup(monkeypatch, tmp_path)
        out = capsys.readouterr().out
        assert "WhatsApp" in out
        assert "setup --whatsapp" in out

    def test_whatsapp_flag_opts_into_the_whatsapp_step_only(self, tmp_path, monkeypatch):
        """--whatsapp runs its own step and NOT the Slack ones (there is no token
        to collect and no slash command on WhatsApp)."""
        calls = self._run_setup(monkeypatch, tmp_path, whatsapp=True)
        assert calls == ["whatsapp"]

    def test_both_flags_run_both_guided_setups(self, tmp_path, monkeypatch):
        calls = self._run_setup(monkeypatch, tmp_path, slack=True, whatsapp=True)
        assert calls == ["slack_tokens", "slash_command", "whatsapp"]

    def test_the_whatsapp_flag_reaches_setup_from_the_command_line(self, tmp_path, monkeypatch):
        """The wizard-level tests call ``_setup_impl`` directly, so the argparse
        flag and its plumbing need their own guard: without them
        ``kirocrew setup --whatsapp`` exits 2 instead of running anything."""
        calls = self._run_setup(monkeypatch, tmp_path, argv=["kirocrew", "setup", "--whatsapp"])
        assert calls == ["whatsapp"]

    def test_agent_only_with_whatsapp_warns_and_skips_the_step(self, tmp_path, monkeypatch, capsys):
        """--agent-only --whatsapp: the step is skipped, and the notice names the
        flag the caller actually passed rather than only --slack."""
        calls = self._run_setup(monkeypatch, tmp_path, agent_only=True, whatsapp=True)
        assert calls == []
        out = capsys.readouterr().out
        assert "--whatsapp is ignored with --agent-only" in out
        assert "--slack is ignored" not in out


class TestSetupAbortNamesUnfinishedSteps:
    """A closed stdin stops the wizard; the message names what it did not finish.

    The steps from the one that read the closed stdin onward never ran, so the
    abort lists them and gives the command that finishes them.
    """

    _STEPS = (
        "_setup_workspace_dir",
        "_setup_sandbox_consent",
        "_setup_slack_tokens",
        "_setup_slash_command",
        "_setup_whatsapp",
        "_setup_timezone",
        "_maybe_setup_dashboard_url",
        "_maybe_setup_custom_domain",
        "_maybe_setup_cloud",
    )

    def _abort_at(self, monkeypatch, tmp_path, step: str | None, system="Linux", **kwargs):
        """Run ``_setup`` with every step stubbed and ``step`` reading a closed stdin."""
        import kiro_crew.cli_setup as cs

        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.agent.install_agent", lambda **_: tmp_path / "agent.json")
        monkeypatch.setattr("kiro_crew.agent.ensure_kirocrew_on_path", lambda *a, **k: None)
        monkeypatch.setattr("kiro_crew.mcp_cleanup.clean_stale_managed_mcp", lambda: [])
        for name in ("_ensure_prerequisites", "_ensure_default_agent_in_config", *self._STEPS):
            monkeypatch.setattr(cs, name, lambda *a, **k: None)
        monkeypatch.setattr(
            cs, "KiroCrewConfig", MagicMock(load=MagicMock(side_effect=RuntimeError("no config")))
        )
        monkeypatch.setattr(cs.platform, "system", lambda: system)
        monkeypatch.setattr(cs, "_find_electron_dir", lambda: tmp_path)

        def _raise_eof(_prompt):
            raise EOFError

        monkeypatch.setattr("builtins.input", _raise_eof)
        if step is not None:
            monkeypatch.setattr(cs, step, lambda *a, **k: cs._input_or_skip("? "))
        with pytest.raises(SystemExit) as exc:
            cs._setup(**kwargs)
        # A script reading the exit code must not see success for a setup that stopped.
        assert exc.value.code == 1

    def test_a_record_file_it_may_not_open_ends_setup_with_the_repair(self, monkeypatch):
        import kiro_crew.cli_setup as cs
        from kiro_crew.host_import_ledger import RecordFilesBlocked

        def _blocked(**_):
            raise RecordFilesBlocked("this account cannot open a file. Run `chown` in a terminal")

        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.agent.install_agent", _blocked)
        monkeypatch.setattr(cs, "_ensure_prerequisites", lambda *a, **k: None)
        with pytest.raises(SystemExit) as exc:
            cs._setup(agent_only=True)
        assert "Run `chown` in a terminal, then run this command again." in str(exc.value.code)

    def test_an_abort_at_the_timezone_names_the_steps_after_it(self, tmp_path, monkeypatch, capsys):
        self._abort_at(monkeypatch, tmp_path, "_setup_timezone")
        out = capsys.readouterr().out
        assert "Setup aborted: stdin closed; setup cannot continue." in out
        assert "Not finished: timezone, dashboard URL, AWS launch offer." in out
        assert "run `kirocrew setup` again" in out
        assert "Done!" not in out

    def test_an_abort_at_the_first_prompt_names_every_step(self, tmp_path, monkeypatch, capsys):
        self._abort_at(monkeypatch, tmp_path, "_setup_workspace_dir")
        out = capsys.readouterr().out
        assert (
            "Not finished: workspace folder, agent config, sandbox check, timezone, "
            "dashboard URL, AWS launch offer." in out
        )

    def test_the_rerun_command_carries_the_flags_given(self, tmp_path, monkeypatch, capsys):
        self._abort_at(monkeypatch, tmp_path, "_setup_slash_command", slack=True, whatsapp=True)
        out = capsys.readouterr().out
        assert "Not finished: slash command, WhatsApp, timezone," in out
        assert "run `kirocrew setup --slack --whatsapp` again" in out

    def test_agent_only_lists_only_its_own_steps(self, tmp_path, monkeypatch, capsys):
        self._abort_at(monkeypatch, tmp_path, "_setup_sandbox_consent", agent_only=True)
        out = capsys.readouterr().out
        assert "Not finished: sandbox check." in out
        assert "run `kirocrew setup --agent-only` again" in out

    def test_the_macos_desktop_prompt_aborts_cleanly(self, tmp_path, monkeypatch, capsys):
        """The desktop-app question reads stdin through the guarded prompt, so a
        closed stdin there ends in the same message rather than a traceback."""
        self._abort_at(monkeypatch, tmp_path, None, system="Darwin")
        out = capsys.readouterr().out
        assert "Not finished: desktop app, AWS launch offer." in out

    def test_the_dashboard_url_prompt_raises_setup_aborted_on_eof(self, monkeypatch):
        import kiro_crew.cli_setup as cs

        cfg = MagicMock()
        cfg.load_credentials.return_value = {"SLACK_APP_TOKEN": "a", "SLACK_BOT_TOKEN": "b"}
        cfg.dashboard.url = "http://host:1"
        monkeypatch.setattr(cs, "KiroCrewConfig", MagicMock(load=MagicMock(return_value=cfg)))
        monkeypatch.setattr(cs, "_resolve_hostname_bounded", lambda _h: "10.0.0.1")
        monkeypatch.setattr(cs, "_configured_port", lambda: 1)

        def _raise_eof(_prompt):
            raise EOFError

        monkeypatch.setattr("builtins.input", _raise_eof)
        with pytest.raises(cs._SetupAborted):
            cs._maybe_setup_dashboard_url()


class TestDashboardUrlRefusesControlCharacters:
    """Ctrl+D then Enter on a Windows console reaches ``input()`` as U+0004."""

    @pytest.mark.parametrize(
        ("current", "outcome"),
        [("http://old:1", "Keeping: http://old:1"), ("", "Skipped.")],
    )
    def test_a_control_character_answer_is_not_saved(
        self, tmp_path, monkeypatch, capsys, current, outcome
    ):
        import kiro_crew.cli_setup as cs

        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(json.dumps({"dashboard": {}}), encoding="utf-8")
        before = cfg_file.read_text(encoding="utf-8")
        cfg = MagicMock()
        cfg.load_credentials.return_value = {"SLACK_APP_TOKEN": "a", "SLACK_BOT_TOKEN": "b"}
        cfg.dashboard.url = current
        monkeypatch.setattr(cs, "config_path", lambda: cfg_file)
        monkeypatch.setattr(cs, "KiroCrewConfig", MagicMock(load=MagicMock(return_value=cfg)))
        monkeypatch.setattr(cs, "_resolve_hostname_bounded", lambda _h: "10.0.0.1")
        monkeypatch.setattr(cs, "_configured_port", lambda: 1)
        monkeypatch.setattr("sys.stdin", io.StringIO("\x04\n"))

        cs._maybe_setup_dashboard_url()

        assert cfg_file.read_text(encoding="utf-8") == before
        out = capsys.readouterr().out
        assert "Not saved: the URL contains a control character." in out
        assert outcome in out
        assert "Dashboard URL saved" not in out
