"""The CLI installers download the pinned KAS engine by default.

The engine is not part of the wheel (it must never reach a GitHub Release or a
ghcr image, and it belongs in the data home's read-only ``engines/`` leaf), so
each installer runs the just-installed ``kirocrew kas install`` once Kiro Crew
itself is in. A failed download names the exact command to retry and fails a
first ``cli.sh`` install and every ``install.sh`` run. A first install on a host
that cannot run the engine at all ends ``cli.sh`` with exit 3 instead. ``--no-kas``
means "Kiro CLI only": it skips the step and saves ``agent.kas_bundle`` off, so the
build's preference for the engine does not apply. The installer never turns it on.

The ``cli.sh`` cases drive the real script through the signed-manifest harness
of ``test_installer_binary_only`` (pipx branch, everything faked), with a
recorder standing in for the installed ``kirocrew`` launcher.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
from installer_test_helpers import run_bounded
from test_cli_manifest_signature import (  # noqa: F401  (fixtures are looked up by name)
    SigningKey,
    _openssl_bin,
    test_key,
)
from test_installer_binary_only import _prepare_installer

ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = ROOT / "install.sh"
CLI_SH = ROOT / "cli.sh"

# Stands in for the launcher pipx puts in PIPX_BIN_DIR (the fake pipx answers
# $HOME/.local/bin). Records every invocation, one per line, and exits with
# FAKE_KIROCREW_EXIT so the failure branch is reachable without a network.
_RECORDER = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_KIROCREW_LOG"
exit "${FAKE_KIROCREW_EXIT:-0}"
"""


@pytest.fixture(scope="module")
def signing_key(test_key: SigningKey) -> SigningKey:  # noqa: F811 -- pytest fixture by name
    if os.name == "nt":
        pytest.skip("cli.sh is supported on macOS and Linux only")
    return test_key


def _run_cli_sh(
    case: Path,
    key: SigningKey,
    *,
    extra_args: tuple[str, ...] = (),
    extra_env: dict[str, str] | None = None,
    existing_pipx_venv: bool = False,
    packaged_engine: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    argv, env, run_root, _argv_file = _prepare_installer(
        case, key, with_pipx=True, extra_env=extra_env, existing_pipx_venv=existing_pipx_venv
    )
    bin_dir = run_root / "home" / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    launcher = bin_dir / "kirocrew"
    text = _RECORDER
    if packaged_engine:
        # The launcher's interpreter answers the packaged-engine probe "yes", the
        # way a platform wheel's own Python does.
        probe = bin_dir / "packaged-python"
        probe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        probe.chmod(0o755)
        text = f"#!{probe}\n" + _RECORDER
    launcher.write_text(text, encoding="utf-8")
    launcher.chmod(0o755)
    log = run_root / "kirocrew-calls"
    env["FAKE_KIROCREW_LOG"] = str(log)
    result = run_bounded([*argv, *extra_args], env, cwd=str(run_root))
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return result, calls, launcher


def test_cli_sh_runs_kas_install_after_the_wheel_by_default(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    result, calls, _launcher = _run_cli_sh(tmp_path / "case", signing_key)

    assert result.returncode == 0, result.stderr
    # Exactly the install, and nothing that would flip agent.kas_bundle.
    assert calls == ["kas install"], calls
    out = result.stdout
    assert "Downloading the built-in KAS engine" in out
    # Kiro Crew itself is installed first; the engine is fetched by the new CLI.
    assert out.index("Installed kirocrew") < out.index("Downloading the built-in KAS engine")
    assert "could not install the built-in KAS engine" not in result.stderr


def test_cli_sh_downloads_nothing_when_the_wheel_carries_the_engine(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """A platform wheel's engine is found through the installed interpreter, so
    `kas install` (which an LTS build refuses before sign-in) never runs."""
    result, calls, _launcher = _run_cli_sh(tmp_path / "case", signing_key, packaged_engine=True)

    assert result.returncode == 0, result.stderr
    assert calls == [], calls
    assert "The built-in KAS engine is part of this install" in result.stdout
    assert "Downloading the built-in KAS engine" not in result.stdout


@pytest.mark.parametrize(
    ("extra_args", "extra_env"),
    [(("--no-kas",), None), ((), {"KIROCREW_INSTALL_KAS": "0"})],
    ids=["flag", "env"],
)
def test_cli_sh_no_kas_means_kiro_cli_only(
    tmp_path: Path,
    signing_key: SigningKey,
    extra_args: tuple[str, ...],
    extra_env: dict[str, str] | None,
) -> None:
    """Never "on with no engine": the engine is skipped and the choice saved off."""
    result, calls, _launcher = _run_cli_sh(
        tmp_path / "case", signing_key, extra_args=extra_args, extra_env=extra_env
    )

    assert result.returncode == 0, result.stderr
    assert calls == ["config set agent.kas_bundle false"], calls
    assert "Downloading the built-in KAS engine" not in result.stdout
    assert "KAS will use Kiro CLI (--no-kas)" in result.stdout


def test_cli_sh_no_kas_names_the_command_when_the_choice_cannot_be_saved(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    result, calls, _launcher = _run_cli_sh(
        tmp_path / "case",
        signing_key,
        extra_args=("--no-kas",),
        extra_env={"FAKE_KIROCREW_EXIT": "1"},
    )

    assert result.returncode == 0, result.stderr
    assert calls == ["config set agent.kas_bundle false"], calls
    assert "config set agent.kas_bundle false" in result.stderr


def test_cli_sh_failed_engine_download_fails_a_first_install_with_the_retry_command(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """Engine guarantee: a first install never ends "installed" without
    its engine. The code is in place, so the run names the retry and exits 1."""
    result, calls, launcher = _run_cli_sh(
        tmp_path / "case", signing_key, extra_env={"FAKE_KIROCREW_EXIT": "1"}
    )

    assert result.returncode == 1, result.stderr
    assert calls == ["kas install"], calls
    assert "Installed kirocrew" in result.stdout
    assert "ERROR: could not install the built-in KAS engine" in result.stderr
    assert f"Retry now when online: {launcher} kas install" in result.stderr


def test_cli_sh_interrupted_engine_download_stops_the_install(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """A `kas install` killed by Ctrl-C exits 130 (faked here): the installer
    stops there with that status instead of warning and printing its banner."""
    result, calls, _launcher = _run_cli_sh(
        tmp_path / "case", signing_key, extra_env={"FAKE_KIROCREW_EXIT": "130"}
    )

    assert result.returncode == 130, result.stderr
    assert calls == ["kas install"], calls
    assert "could not install the built-in KAS engine" not in result.stderr
    assert "Next steps:" not in result.stdout


def test_cli_sh_host_that_cannot_run_the_engine_gets_no_retry_advice(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """Exit 3 is `kas install`'s "this host cannot run the engine" (old glibc):
    a retry cannot help, so none is suggested. Kiro Crew stays installed, the
    next steps (which lead to a chat the default agent cannot start) give way to
    what that means here, and a first install ends with the same 3."""
    result, calls, _launcher = _run_cli_sh(
        tmp_path / "case", signing_key, extra_env={"FAKE_KIROCREW_EXIT": "3"}
    )

    assert result.returncode == 3, result.stderr
    assert calls == ["kas install"], calls
    assert "Installed kirocrew" in result.stdout
    assert "this host cannot run the built-in KAS engine" in result.stderr
    assert "a chat cannot start here" in result.stderr
    assert "pass --no-kas to skip this step" in result.stderr
    assert "Next steps:" not in result.stdout
    assert "Retry now when online" not in result.stderr
    assert "could not install the built-in KAS engine" not in result.stderr


def test_cli_sh_rerun_on_a_host_that_cannot_run_the_engine_still_exits_0(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """A re-run over an existing install says the same, but keeps exit 0:
    released `kirocrew update` re-runs this script on a pipx install and reads
    any non-zero as a failed update."""
    result, calls, _launcher = _run_cli_sh(
        tmp_path / "case",
        signing_key,
        extra_env={"FAKE_KIROCREW_EXIT": "3"},
        existing_pipx_venv=True,
    )

    assert result.returncode == 0, result.stderr
    assert calls == ["kas install"], calls
    assert "a chat cannot start here" in result.stderr
    assert "Next steps:" not in result.stdout


def test_cli_sh_help_names_the_opt_out() -> None:
    if os.name == "nt":
        pytest.skip("cli.sh is supported on macOS and Linux only")
    result = run_bounded(["sh", str(CLI_SH), "--help"], os.environ.copy(), cwd=str(ROOT))

    assert result.returncode == 0, result.stderr
    assert "--no-kas" in result.stdout


# install.sh: a full run builds the clone (npm, vite, pip), so these pin its text.


def _install_sh() -> str:
    return INSTALL_SH.read_text(encoding="utf-8")


def test_install_sh_downloads_the_engine_by_default() -> None:
    text = _install_sh()

    assert re.search(r"^WITH_KAS=1$", text, re.MULTILINE), "the engine download is the default"
    assert not re.search(r"^WITH_KAS=0$", text, re.MULTILINE)
    assert re.search(r"^\s*--no-kas\)\s+WITH_KAS=0 ;;$", text, re.MULTILINE)
    # The former opt-in keeps parsing, so an existing command line still runs.
    assert re.search(r"^\s*--kas\)\s+WITH_KAS=1 ;;$", text, re.MULTILINE)
    # A checkout prefers the engine, so nothing says it stays off until turned on.
    assert "until you turn it on" not in text
    assert "Kiro Crew uses it once you sign in to Kiro Crew." in text


def test_install_sh_failed_engine_download_fails_the_install_after_the_next_steps() -> None:
    """A checkout prefers the engine, so the install is never "done" without it.

    The block only records the failure, so the next steps still print; the script's
    last statement then exits 1 with the retry command.
    """
    text = _install_sh()
    block = text[text.index('"$_kirocrew" kas install || _kas_rc=$?') :]
    block = block[: block.index("\n        fi\n")]

    assert "exit" not in block, "the next steps must still print after a failed download"
    assert 'detail "Retry when online: kirocrew kas install"' in block
    assert "KAS_DOWNLOAD_FAILED=1" in block
    tail = text[text.rindex('if [ "$KAS_DOWNLOAD_FAILED" -eq 1 ]; then') :]
    assert "Retry when online: kirocrew kas install" in tail
    assert tail.rstrip().endswith("exit 1\nfi")
    # Exit 3 (the host cannot run the engine) gets no retry advice.
    unsupported = block[block.index('"$_kas_rc" -eq 3') :]
    unsupported = unsupported[: unsupported.index("else")]
    assert "Retry" not in unsupported
    assert "KAS_HOST_UNSUPPORTED=1" in unsupported


def test_install_sh_never_turns_the_bundle_route_on() -> None:
    text = _install_sh()

    # The switch is only ever named in hints; the installer never sets it.
    for line in text.splitlines():
        stripped = line.strip()
        if "kas_bundle true" in stripped and not stripped.startswith("#"):
            assert stripped.startswith(("echo ", "ok ", "detail ", "info ")), line


def test_install_sh_no_kas_saves_the_kiro_cli_choice() -> None:
    """--no-kas is "Kiro CLI only": the switch is saved off, behind the flag alone."""
    text = _install_sh()
    block = text.split('if [ "$WITH_KAS" -eq 0 ] && [ -n "$_kirocrew" ]; then', 1)[1]
    block = block.split("\nfi\n", 1)[0]
    assert '"$_kirocrew" config set agent.kas_bundle false' in block


@pytest.mark.parametrize(
    "home",
    [None, "data-home", ""],
    ids=["custom-home", "relative-home", "unset"],
)
def test_cli_sh_next_steps_name_the_data_home_only_when_it_is_set(
    tmp_path: Path, signing_key: SigningKey, home: str | None
) -> None:
    # The harness sets KIROCREW_HOME to the absolute <run_root>/data-home and runs
    # from <run_root>, so "data-home" is the same folder spelled relative; an
    # empty value is the installer's "unset".
    extra_env = None if home is None else {"KIROCREW_HOME": home}
    result, _calls, launcher = _run_cli_sh(tmp_path / "case", signing_key, extra_env=extra_env)

    assert result.returncode == 0, result.stderr
    out = result.stdout
    block = out[out.index("Next steps:") : out.index("Need a non-default port")]
    if home != "":
        data_home = str(launcher.parents[3].resolve() / "data-home")
        export_line = f'  export KIROCREW_HOME="{data_home}"\n'
        assert f"This install used the data home {data_home}" in block, block
        assert export_line in block, block
        assert block.index(export_line) < block.index("kirocrew gateway"), block
    else:
        assert block == (
            "Next steps:\n"
            "  kirocrew gateway            # start the dashboard now (http://localhost:5476)\n"
            "  kirocrew service install    # asks for sudo on Linux; run it 24/7 as a service"
            " (survives logout, restarts on crash)\n"
            "  kirocrew stop               # stop it (a service starts again at the next boot"
            " or login; kirocrew service uninstall removes it)\n"
            "  kirocrew --help             # everything else\n"
            "\n"
        ), block


def test_cli_sh_engine_unsupported_ending_names_the_data_home(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """The ending that replaces the next steps still names the data home."""
    result, _calls, launcher = _run_cli_sh(
        tmp_path / "case", signing_key, extra_env={"FAKE_KIROCREW_EXIT": "3"}
    )

    assert result.returncode == 3, result.stderr
    data_home = launcher.parents[3].resolve() / "data-home"
    assert f'  export KIROCREW_HOME="{data_home}"\n' in result.stderr, result.stderr


def test_cli_sh_data_home_export_ignores_an_exported_cdpath(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """A `cd` that finds the directory through CDPATH echoes it; the export stays one path."""
    result, _calls, launcher = _run_cli_sh(
        tmp_path / "case",
        signing_key,
        extra_env={"KIROCREW_HOME": "data-home", "CDPATH": "."},
    )

    assert result.returncode == 0, result.stderr
    data_home = launcher.parents[3].resolve() / "data-home"
    assert f'  export KIROCREW_HOME="{data_home}"\n' in result.stdout, result.stdout


def test_cli_sh_data_home_export_expands_a_leading_tilde(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """A quoted `~/...` home is expanded against HOME, as the app does, not made a `~` folder."""
    result, _calls, launcher = _run_cli_sh(
        tmp_path / "case", signing_key, extra_env={"KIROCREW_HOME": "~/data-home"}
    )

    assert result.returncode == 0, result.stderr
    data_home = launcher.parents[2].resolve() / "data-home"
    assert f'  export KIROCREW_HOME="{data_home}"\n' in result.stdout, result.stdout
    assert not (launcher.parents[3] / "~").exists()


@pytest.mark.parametrize(
    ("script", "flag"),
    [("setup.sh", "_kc_kas_failed"), ("minimal_install.sh", "_kas_failed")],
)
def test_contributor_installers_fail_on_the_engine_only_after_every_other_step(
    script: str, flag: str
) -> None:
    """The engine step only records a failure; the script's last statement fails it.

    Failing at the step itself would stop before the PATH link and the agent config,
    so the printed retry would leave the install unfinished.
    """
    text = (ROOT / script).read_text(encoding="utf-8")
    step = text.index("kas install --if-in-use")
    assert f"{flag}=1" in text[step : step + 300]
    tail = text[text.rindex(f'if [ "${flag}" -eq 1 ]; then') :]
    assert "Retry when online:" in tail and "kirocrew kas install" in tail
    assert tail.rstrip().endswith("fi")
    assert text.rindex("ln -sf") < text.rindex(f'if [ "${flag}" -eq 1 ]; then')


_HOST_PROBE_COMMENT = "# A host the engine cannot run on"


def _host_probe_block(script: str) -> str:
    """The contributor installer's unsupported-host probe, from its comment to its ``fi``."""
    text = (ROOT / script).read_text(encoding="utf-8")
    start = text.index(_HOST_PROBE_COMMENT)
    end = text.index("\nfi\n", start) + len("\nfi\n")
    return text[start:end]


def _run_host_probe(tmp_path: Path, script: str, reason: str) -> str:
    """Run the probe with a fake venv Python that answers ``reason`` for the host."""
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    python = venv_bin / "python"
    python.write_text(f"#!/bin/sh\nprintf '%s' '{reason}'\n", encoding="utf-8")
    python.chmod(0o755)
    snippet = f'_venv="{tmp_path / "venv"}"\n' + _host_probe_block(script)
    if script == "minimal_install.sh":
        # This script only records the answer; its next steps read the flag.
        snippet += 'echo "unsupported=$_kas_host_unsupported"\n'
    result = run_bounded(["bash", "-c", snippet], dict(os.environ), cwd=str(tmp_path))
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.skipif(os.name == "nt", reason="the contributor installers are POSIX shell")
@pytest.mark.parametrize(
    ("reason", "unsupported"),
    [("glibc 2.17 is older than the engine needs", True), ("", False)],
    ids=["unsupported", "supported"],
)
def test_setup_sh_points_an_unsupported_host_at_kiro_cli(
    tmp_path: Path, reason: str, unsupported: bool
) -> None:
    """`kas install --if-in-use` exits 0 on a host the engine cannot run on, so the
    script asks the host itself and names the sign-in that works there."""
    out = _run_host_probe(tmp_path, "setup.sh", reason)

    assert ("https://kiro.dev/cli/" in out) is unsupported, out
    assert ("kiro-cli login" in out) is unsupported, out
    assert ("kirocrew kas login" in out) is not unsupported, out


@pytest.mark.skipif(os.name == "nt", reason="the contributor installers are POSIX shell")
@pytest.mark.parametrize(
    ("reason", "flag"),
    [("glibc 2.17 is older than the engine needs", "1"), ("", "0")],
    ids=["unsupported", "supported"],
)
def test_minimal_install_sh_records_an_unsupported_host(
    tmp_path: Path, reason: str, flag: str
) -> None:
    assert _run_host_probe(tmp_path, "minimal_install.sh", reason).strip() == f"unsupported={flag}"


def test_minimal_install_sh_next_steps_point_an_unsupported_host_at_kiro_cli() -> None:
    text = (ROOT / "minimal_install.sh").read_text(encoding="utf-8")
    probe = text.index(_HOST_PROBE_COMMENT)
    branches = text[probe:].split('if [ "$_kas_host_unsupported" -eq 1 ]; then')[1:]
    # The agent-backend note and the numbered next steps both branch on the probe.
    assert len(branches) == 2, branches
    for branch in branches:
        kiro_cli, kas = branch.split("\nelse\n", 1)
        kas = kas.split("\nfi\n", 1)[0]
        assert "https://kiro.dev/cli/" in kiro_cli and "kiro-cli login" in kiro_cli
        assert "kirocrew kas login" not in kiro_cli
        assert "kirocrew kas login" in kas


def test_cli_sh_unsupported_host_ending_names_how_to_get_kiro_cli(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    result, _calls, _launcher = _run_cli_sh(
        tmp_path / "case", signing_key, extra_env={"FAKE_KIROCREW_EXIT": "3"}
    )

    assert result.returncode == 3, result.stderr
    assert "install Kiro CLI from https://kiro.dev/cli/" in result.stderr
    assert "kiro-cli login" in result.stderr


def test_a_failed_cloud_install_is_retried_once_then_fails_the_launch() -> None:
    """install.sh exits 1 when the KAS engine download fails (the engine guarantee).

    The EC2 bootstrap runs it: one retry covers a CDN blip on first boot, and a
    second failure fails the stack rather than bringing up a box with no engine.
    """
    from kiro_crew.cloud import ec2

    text = ec2.load_template()
    attempt = "if ! bash install.sh --voice; then"
    first = text.index(attempt)
    retry = text.index("bash install.sh --voice", first + len(attempt))
    fatal = text.index('|| fail "kirocrew source fetch or install failed"')
    assert first < retry < fatal
