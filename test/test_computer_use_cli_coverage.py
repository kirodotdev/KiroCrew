"""Coverage for ``kirocrew computer doctor``, ``help`` and ``main``."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.agent_sdk.drivers import acp as acp_driver
from kiro_crew.computer_use import cli as cu_cli
from kiro_crew.computer_use import enable_state as cu_enable_state
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use.types import PERMISSION_UNKNOWN, STATE_KEY_ENABLED


@pytest.fixture(autouse=True)
def fresh_singletons():
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    yield
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def enabled(home: Path) -> None:
    (home / "computer_use.json").write_text(
        json.dumps({"enabled": True, "allow_cli_diagnostics": True}), encoding="utf-8"
    )


def _report(**overrides) -> dict:
    report = {
        "platform": "linux",
        "supported": True,
        "reason": "",
        "enabled": True,
        "state_file": "/state/computer_use.json",
        "state_key": STATE_KEY_ENABLED,
        "permissions": {
            "accessibility": PERMISSION_UNKNOWN,
            "screen_recording": PERMISSION_UNKNOWN,
            "responsible": {"kind": "unknown", "name": "", "subject": "command"},
            "responsible_hint": "",
        },
        "blocked_apps": [],
        "errors": [],
    }
    report.update(overrides)
    return report


def _render(monkeypatch: pytest.MonkeyPatch, **overrides) -> None:
    monkeypatch.setattr(cu_cli, "build_doctor_report", lambda: _report(**overrides))


_ROUTE_OR_KIRO = (
    "Chat backend:  {} chats do not load these tools. Route kirocrew-computer in MCP "
    "Management and restart, or use the Kiro CLI backend."
)
_KIRO_ONLY = "Chat backend:  {} chats do not load these tools. Use the Kiro CLI backend."


class TestBuildDoctorReport:
    def test_a_disabled_install_reports_the_documented_shape(self, home):
        report = cu_cli.build_doctor_report()
        assert report["enabled"] is False
        assert report["state_key"] == STATE_KEY_ENABLED
        assert report["state_file"] == str(cu_enable_state.computer_use_state_path())
        assert report["errors"] == []

    def test_the_primary_enable_is_reported_when_set(self, enabled, monkeypatch):
        monkeypatch.setattr(
            acp_driver, "agent_spec_mcp_refs", lambda agent, *, backends=None: (True, [])
        )
        assert cu_cli.build_doctor_report()["enabled"] is True

    def test_a_bom_saved_enable_is_reported_as_enabled(self, home, monkeypatch):
        monkeypatch.setattr(
            acp_driver, "agent_spec_mcp_refs", lambda agent, *, backends=None: (True, [])
        )
        (home / "computer_use.json").write_bytes(b'\xef\xbb\xbf{"enabled": true}')
        report = cu_cli.build_doctor_report()
        assert report["enabled"] is True
        assert not any("computer_use.json" in m for m in report["errors"])

    def test_an_unparseable_state_file_is_named_in_errors(self, home):
        (home / "computer_use.json").write_text('{"enabled": tr', encoding="utf-8")
        report = cu_cli.build_doctor_report()
        assert report["enabled"] is False
        assert any("computer_use.json could not be parsed" in m for m in report["errors"])

    def test_the_doctor_names_a_bad_keystone_without_a_warning_line(self, home, caplog):
        (home / "computer_use.json").write_text('{"enabled": tr', encoding="utf-8")
        with caplog.at_level("WARNING", logger=cu_enable_state.logger.name):
            report = cu_cli.build_doctor_report()
        assert [m for m in report["errors"] if "computer_use.json" in m]
        assert not [r for r in caplog.records if r.name == cu_enable_state.logger.name]

    def test_a_state_read_failure_is_recorded_and_not_raised(self, home, monkeypatch):
        def broken(*_args, **_kwargs) -> bool:
            raise OSError("disk gone")

        monkeypatch.setattr(cu_enable_state, "is_enabled", broken)
        report = cu_cli.build_doctor_report()
        assert report["enabled"] is False
        assert any("state file" in m and "disk gone" in m for m in report["errors"])

    def test_an_unresolvable_state_path_becomes_a_placeholder(self, home, monkeypatch):
        def unresolved():
            raise RuntimeError("no home")

        monkeypatch.setattr(cu_enable_state, "computer_use_state_path", unresolved)
        assert cu_cli.build_doctor_report()["state_file"] == "(unresolved)"

    def test_a_driver_that_will_not_construct_is_named_not_crashed_on(self, home, monkeypatch):
        def no_driver():
            raise RuntimeError("no framework")

        monkeypatch.setattr(cu_service, "get_shared_service", no_driver)
        report = cu_cli.build_doctor_report()
        assert report["supported"] is False
        assert report["reason"] == "no framework"
        assert report["permissions"]["accessibility"] == PERMISSION_UNKNOWN
        assert "could not be probed: no framework" in report["errors"][0]

    def test_the_driver_status_and_probe_fill_the_report(self, home, monkeypatch):
        fake = SimpleNamespace(
            status=lambda: SimpleNamespace(supported=True, reason="", platform_id="macos"),
            probe_permissions=lambda: SimpleNamespace(
                accessibility="granted", screen_recording="missing"
            ),
        )
        monkeypatch.setattr(cu_service, "get_shared_service", lambda: fake)
        monkeypatch.setattr(
            cu_cli,
            "_responsible_reading",
            lambda: {"kind": "this_app", "name": "Kiro Crew", "subject": "gateway"},
        )
        report = cu_cli.build_doctor_report()
        assert report["platform"] == "macos"
        assert report["supported"] is True
        assert report["permissions"]["screen_recording"] == "missing"
        assert report["permissions"]["responsible"] == {
            "kind": "this_app",
            "name": "Kiro Crew",
            "subject": "gateway",
        }
        assert report["permissions"]["responsible_hint"] == ""

    def test_blocked_targets_are_category_and_reason_rows(self, home):
        blocked = cu_cli.build_doctor_report()["blocked_apps"]
        assert blocked
        assert all("category" in entry and "reason" in entry for entry in blocked)


class TestDoctorCommand:
    def test_json_prints_the_real_report_and_returns_without_exiting(self, home, capsys):
        cu_cli.run_computer(["doctor", "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert payload["state_key"] == STATE_KEY_ENABLED
        assert payload["enabled"] is False

    def test_a_supported_enabled_report_exits_zero_without_permission_rows(
        self, monkeypatch, capsys
    ):
        _render(monkeypatch)
        with pytest.raises(SystemExit) as excinfo:
            cu_cli.run_computer(["doctor"])
        out = capsys.readouterr().out
        assert excinfo.value.code == cu_cli._EXIT_OK
        assert "Supported:     yes\n" in out and "Enabled:       yes" in out
        assert "Accessibility" not in out

    def test_a_supported_report_with_a_reason_names_it(self, monkeypatch, capsys):
        """A setup state (no desktop session, a driver to install) refuses every call,
        so the line says so instead of a bare yes. The exit code stays supported's."""
        _render(monkeypatch, reason="no desktop in this session")
        with pytest.raises(SystemExit) as excinfo:
            cu_cli.run_computer(["doctor"])
        out = capsys.readouterr().out
        assert excinfo.value.code == cu_cli._EXIT_OK
        assert (
            "Supported:     yes, but no call runs until this is fixed: "
            "no desktop in this session\n"
        ) in out

    def test_an_unsupported_disabled_report_gives_the_reason_and_exits_one(
        self, monkeypatch, capsys
    ):
        _render(monkeypatch, supported=False, reason="no display", enabled=False)
        with pytest.raises(SystemExit) as excinfo:
            cu_cli.run_computer(["doctor"])
        out = capsys.readouterr().out
        assert excinfo.value.code == cu_cli._EXIT_PROBLEM
        assert "Supported:     no — no display" in out
        assert "Enabled:       no (Settings -> Computer Use)" in out

    def test_macos_prints_the_advisory_permission_rows(self, monkeypatch, capsys):
        permissions = {
            "accessibility": "granted",
            "screen_recording": "missing",
            "responsible": {"kind": "terminal", "name": "Terminal", "subject": "gateway"},
            "responsible_hint": "",
        }
        _render(monkeypatch, platform="macos", permissions=permissions)
        with pytest.raises(SystemExit):
            cu_cli.run_computer(["doctor"])
        out = capsys.readouterr().out
        assert "Accessibility: granted" in out
        assert "Screen record: missing" in out
        assert "Grant to:      Terminal, the terminal Kiro Crew was started from" in out
        assert "Note: these permission readings are advisory." in out

    def test_blocked_targets_are_printed_under_their_heading(self, monkeypatch, capsys):
        _render(
            monkeypatch, blocked_apps=[{"category": "password managers", "reason": "holds secrets"}]
        )
        with pytest.raises(SystemExit):
            cu_cli.run_computer(["doctor"])
        out = capsys.readouterr().out
        assert "Always-blocked targets (built in, not configurable):" in out
        assert "  - password managers: holds secrets" in out

    @pytest.mark.parametrize(
        ("backend", "routing", "asked_for", "line"),
        [
            ("codex", None, [(ACP_BACKEND_CODEX,)], _ROUTE_OR_KIRO.format("codex")),
            # Saved but not yet restarted: the overlay holds no stub, so no session has it.
            ("codex", "saved", [(ACP_BACKEND_CODEX,)], _ROUTE_OR_KIRO.format("codex")),
            ("codex", "served", [], None),
            ("opencode", None, [(ACP_BACKEND_OPENCODE,)], _ROUTE_OR_KIRO.format("opencode")),
            ("opencode", "served", [], None),
            ("goose", None, [(ACP_BACKEND_GOOSE,)], _ROUTE_OR_KIRO.format("goose")),
            ("copilot", None, [(ACP_BACKEND_COPILOT,)], _ROUTE_OR_KIRO.format("copilot")),
            ("deepseek", None, [(ACP_BACKEND_DEEPSEEK,)], _ROUTE_OR_KIRO.format("deepseek")),
            ("strands", None, [(ACP_BACKEND_STRANDS,)], _ROUTE_OR_KIRO.format("strands")),
            (
                "antigravity",
                None,
                [(ACP_BACKEND_ANTIGRAVITY,)],
                _ROUTE_OR_KIRO.format("antigravity"),
            ),
            ("mimocode", "served", [(ACP_BACKEND_MIMOCODE,)], _KIRO_ONLY.format("mimocode")),
            # A stored "kiro" (the removed Kiro CLI harness) runs on KAS.
            ("kiro", None, [(ACP_BACKEND_KAS,)], None),
        ],
        ids=[
            "codex",
            "codex-saved",
            "codex-served",
            "opencode",
            "opencode-served",
            "goose",
            "copilot",
            "deepseek",
            "strands",
            "antigravity",
            "mimocode-served",
            "kiro-runs-on-kas",
        ],
    )
    def test_a_backend_whose_projection_drops_the_server_is_named_with_the_remedy(
        self, home, enabled, monkeypatch, capsys, backend, routing, asked_for, line
    ):
        config: dict = {"agent": {"acp_backend": backend}}
        if routing:
            config["mcp_gateway"] = {"stub_servers": ["kirocrew-computer"]}
        (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
        # What the running gateway routes: the saved list AND a stub in the overlay
        # built at its start.
        monkeypatch.setattr(
            agent_mod,
            "gateway_routed_names",
            lambda: frozenset({"kirocrew-computer"} if routing == "served" else ()),
        )
        asked: list[tuple[str, ...]] = []

        def refs(agent, *, backends=None):
            asked.append(tuple(backends))
            # The seam's answer: codex's and opencode's projections leave the
            # computer server unresolved, KAS resolves every ref against the
            # spec itself. It never models the gateway's stub, routed or not.
            return True, [
                (b, [] if b == ACP_BACKEND_KAS else ["@kirocrew-computer"], True) for b in backends
            ]

        monkeypatch.setattr(acp_driver, "agent_spec_mcp_refs", refs)

        report = cu_cli.build_doctor_report()
        with pytest.raises(SystemExit):
            cu_cli.run_computer(["doctor"])
        out = capsys.readouterr().out

        assert asked == asked_for * 2
        # The literal, not the module's constant: ``--json`` is a machine contract,
        # and renaming the constant would otherwise rename the key unnoticed.
        assert report.get("withheld_on_backend") == (backend if line else None)
        if line is None:
            assert "Chat backend:" not in out
        else:
            assert line in out.splitlines()

    def test_the_routable_backends_are_codex_and_every_single_binary_harness(self):
        mirrors = Path(cu_cli.__file__).parent.parent / "providers" / "mirrors"
        callers = {
            p.stem
            for p in mirrors.glob("*.py")
            if any(
                isinstance(node, ast.Call)
                and (
                    (
                        isinstance(node.func, ast.Name)
                        and node.func.id == "place_single_binary_array"
                    )
                    or (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr == "place_single_binary_array"
                    )
                )
                for node in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
            )
        }
        assert cu_cli._ROUTABLE_BACKENDS == {ACP_BACKEND_CODEX, *callers}

    def test_report_errors_go_to_stderr_and_exit_one(self, monkeypatch, capsys):
        _render(monkeypatch, errors=["the probe broke"])
        with pytest.raises(SystemExit) as excinfo:
            cu_cli.run_computer(["doctor"])
        assert excinfo.value.code == cu_cli._EXIT_PROBLEM
        assert "Problem: the probe broke" in capsys.readouterr().err


class TestHelpAndEntryPoint:
    @pytest.mark.parametrize("flag", ["-h", "--help", "help"])
    def test_help_spellings_print_the_usage(self, flag, capsys):
        cu_cli.run_computer([flag])
        assert "Commands:" in capsys.readouterr().out

    def test_main_reads_the_process_arguments(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["kirocrew", "help"])
        cu_cli.main()
        assert "Commands:" in capsys.readouterr().out
