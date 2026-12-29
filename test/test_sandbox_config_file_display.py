"""Sandbox warnings, refusals and doctor rows name the config.json the gateway reads.

Each tells the operator to edit, read or create ``config.json``. That file is the one in
the data home, which ``KIROCREW_HOME`` moves; with the variable unset the text names
``~/.kiro/crew/config.json``, the default install's file. The namespace launcher's own
refusals get that name from the gateway, through the launch plan.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from test_sandbox_launcher_program import RecordingLibc, refusal

import kiro_crew.sandbox as sb
from kiro_crew import cli_doctor, sandbox_launcher_program, sandbox_plan, security_posture

_PROBE = "unshare(CLONE_NEWNS) failed with errno 1 (EPERM)"

_LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)


@pytest.fixture(
    params=[
        (None, "~/.kiro/crew/config.json"),
        ("home/instances/two", "~/instances/two/config.json"),
        ("otherhome", "<tmp>/otherhome/config.json"),
    ],
    ids=["unset", "under-home", "elsewhere"],
)
def shown(request, monkeypatch, tmp_path) -> str:
    """Create the data home the param names and point at it.

    Returns how the text must name its config.json. The data home is created here, not
    left to ``config_dir()``: that call memoizes on the ``KIROCREW_HOME`` string, so a
    later test with the same string would get a path whose directory pytest removed.
    """
    data_home, shown = request.param
    root = tmp_path.resolve()
    home = root / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    if data_home is None:
        monkeypatch.delenv("KIROCREW_HOME")
        (home / ".kiro" / "crew").mkdir(parents=True, mode=0o700)
    else:
        monkeypatch.setenv("KIROCREW_HOME", str(root / data_home))
        (root / data_home).mkdir(parents=True, mode=0o700)
    if shown.startswith("<tmp>/"):
        shown = str(root.joinpath(*shown.split("/")[1:]))
    return shown


def _warning(monkeypatch, caplog, granted_by: str) -> str:
    monkeypatch.setattr(sb, "_allow_no_isolation", lambda: False)
    monkeypatch.setattr(sb.wrap_argv, "_warned", False, raising=False)
    with caplog.at_level("WARNING"):
        sb._warn_no_isolation("standard", granted_by)
    return " ".join(r.getMessage() for r in caplog.records if "SECURITY" in r.getMessage())


def _guidance(monkeypatch, apparmor_restricted: bool = False, platform: str = "linux") -> str:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.setattr(sb, "_apparmor_userns_restricted", lambda: apparmor_restricted)
    return sb._no_backend_guidance()


def _refusal(monkeypatch, *, container: bool = False, config_state: str = "") -> str:
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    monkeypatch.setattr(
        sb, "_KIRO_INTERNAL_SETTINGS_PATH", "/nonexistent/kirocrew-test/amazon-internal.json"
    )
    monkeypatch.setattr(sb, "detect_backend", lambda *_a, **_k: "none")
    monkeypatch.setattr(sb, "_allow_unsandboxed_exec", lambda: False)
    monkeypatch.setattr(sb, "_inside_macos_sandbox", lambda: False)
    monkeypatch.setattr(sb, "_governance_sandbox_floor", lambda: "")
    monkeypatch.setattr(sb, "_unsandboxed_exec_key_declared", lambda: False)
    monkeypatch.setattr(sb, "_config_not_read", lambda: config_state)
    monkeypatch.setattr(sb, "_platform_allows_unsandboxed", lambda: True)
    monkeypatch.setattr(sb, "is_docker_container", lambda: container)
    monkeypatch.setattr(sb, "_last_unshare_failure", (False, _PROBE, ""))
    with patch("kiro_crew.sel.sel", return_value=MagicMock()):
        with pytest.raises(sb.SandboxUnavailableError) as caught:
            sb.wrap_argv(["kirocrew-test-binary"], mode="standard")
    return str(caught.value)


def _launcher(monkeypatch, stage: str) -> str:
    """Plan a namespace spawn on this host, then run one launcher stage that refuses."""
    program = sandbox_launcher_program
    monkeypatch.setattr(sb, "_ssh_supports_accept_new", lambda: False)
    plan = sb._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, "standard")
    libc = RecordingLibc()
    if stage == "no-prctl":
        libc.prctl = None  # type: ignore[assignment]
        step = program.drop_privileges
    else:
        monkeypatch.setattr(program._plat, "machine", lambda: "riscv64")
        step = program.install_seccomp
    run = program.Launch(
        sandbox_plan.namespace_payload(plan), libc, environ={}, execvp=lambda *_a: None
    )
    return refusal(step, run) or ""


def _doctor(monkeypatch, capsys, config_state: str) -> str:
    monkeypatch.setattr(cli_doctor.sandbox, "unavailable_kind", lambda: "permanent")
    monkeypatch.setattr(cli_doctor.sandbox, "unavailable_reason", lambda: "denied by policy")
    monkeypatch.setattr(cli_doctor.sandbox, "unavailable_remedy", lambda: "none")
    monkeypatch.setattr(
        cli_doctor.sandbox, "detect_backend", lambda config_mode="auto": "namespace"
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(cli_doctor.sandbox, "unsandboxed_exec_permitted_by", lambda: "")
    monkeypatch.setattr(cli_doctor, "unsandboxed_exec_declared", lambda: False)
    monkeypatch.setattr(cli_doctor.sandbox, "_config_not_read", lambda: config_state)
    monkeypatch.setattr(cli_doctor.sandbox, "_platform_allows_unsandboxed", lambda: True)
    cli_doctor._doctor_sandbox_backend([])
    return " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize(
    "site, says",
    [
        (
            lambda mp, _c, log: _warning(mp, log, sb.UNSANDBOXED_BY_PLATFORM),
            "agent.sandbox_allow_unsandboxed_exec=false in {} (or pin",
        ),
        (
            lambda mp, _c, log: _warning(mp, log, ""),
            "agent.sandbox_allow_no_isolation=true in {} to acknowledge",
        ),
        (
            lambda mp, _c, _l: _guidance(mp, apparmor_restricted=True),
            "agent.sandbox_allow_unsandboxed_exec=true in {} allows unsandboxed",
        ),
        (
            lambda mp, _c, _l: _guidance(mp, apparmor_restricted=False),
            "agent.sandbox_allow_unsandboxed_exec=true in {} to explicitly allow",
        ),
        (
            lambda mp, _c, _l: _guidance(mp, platform="win32"),
            "Remove a false value for it from {}, or set",
        ),
        (
            lambda mp, _c, _l: _refusal(mp, container=True),
            "agent.sandbox_allow_unsandboxed_exec=true in {} inside the container.",
        ),
        (
            lambda mp, _c, _l: _refusal(mp, config_state=sb.CONFIG_UNREADABLE),
            "Kiro Crew could not read {} (or config.local.json)",
        ),
        (
            lambda mp, _c, _l: _refusal(mp, config_state=sb.CONFIG_MISSING),
            "there is no {}, so Kiro Crew cannot tell",
        ),
        (
            lambda mp, c, _l: _doctor(mp, c, sb.CONFIG_UNREADABLE),
            "Kiro Crew could not read {} (or config.local.json)",
        ),
        (
            lambda mp, c, _l: _doctor(mp, c, sb.CONFIG_MISSING),
            "There is no {}, so Kiro Crew cannot tell",
        ),
        pytest.param(
            lambda mp, _c, _l: _launcher(mp, "no-prctl"),
            "agent.sandbox='off' in {}.",
            marks=_LINUX_ONLY,
        ),
        pytest.param(
            lambda mp, _c, _l: _launcher(mp, "no-seccomp-table"),
            "agent.sandbox='off' in {}.",
            marks=_LINUX_ONLY,
        ),
    ],
    ids=[
        "platform-default-warning",
        "no-isolation-warning",
        "apparmor-opt-out",
        "no-backend-opt-out",
        "windows-opt-in",
        "container-opt-in",
        "unreadable-refusal",
        "missing-refusal",
        "doctor-unreadable",
        "doctor-missing",
        "launcher-no-prctl",
        "launcher-no-seccomp-table",
    ],
)
def test_the_text_names_the_config_json_the_gateway_reads(
    site, says, shown, monkeypatch, capsys, caplog
) -> None:
    assert says.format(shown) in site(monkeypatch, capsys, caplog)


@pytest.mark.parametrize(
    "holder, other", [("config.local.json", "config.json"), ("config.json", "config.local.json")]
)
def test_the_windows_opt_in_names_the_file_that_holds_the_key(
    holder, other, monkeypatch, tmp_path
) -> None:
    """The overlay's value wins, so the text names the file a load reads the key from."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / holder).write_text('{"agent": {"sandbox_allow_unsandboxed_exec": false}}')
    (tmp_path / other).write_text("{}")
    text = _guidance(monkeypatch, platform="win32")
    assert f"{holder}, or set" in text
    assert f"{other}, or set" not in text


def test_the_windows_missing_config_refusal_does_not_say_to_remove_a_value(monkeypatch) -> None:
    """With no config file there is no value to remove; the restart is the remedy."""
    monkeypatch.setattr(sys, "platform", "win32")
    text = _refusal(monkeypatch, config_state=sb.CONFIG_MISSING)
    assert "Restart the gateway" in text
    assert "Remove a false value" not in text


def test_the_ui_prefs_posture_row_names_no_fixed_data_home() -> None:
    """The row describes the file wherever the data home is, so it names no home path."""
    (detail,) = [
        detail
        for label, _module, detail in security_posture._REDACTION_SINKS
        if label == "Host-side UI preference backup"
    ]
    assert "`ui-prefs.json`" in detail and "~/.kiro/crew" not in detail


@pytest.mark.parametrize(
    ("content", "says"),
    [
        ('{"agent": {}}'.encode("utf-16"), "UTF-16"),
        (b'{"agent": ', "config.json"),
    ],
    ids=["utf-16", "cut-off"],
)
def test_the_refusal_says_why_the_config_was_not_read(monkeypatch, tmp_path, content, says):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "config.json").write_bytes(content)
    text = _refusal(monkeypatch, config_state=sb.CONFIG_UNREADABLE)
    assert "refuses unsandboxed execution" in text
    assert says in text
    assert "To fix it: " in text
    assert "Make the file readable, valid JSON" not in text
