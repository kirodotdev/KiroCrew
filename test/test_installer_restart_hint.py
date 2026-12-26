"""A cli.sh re-run under a running gateway names the command that restarts it.

Both install branches write the new version into the tree the running gateway
was loaded from, so that gateway runs a mix of old and new code until it is
restarted. The installer never restarts it: it finds a running gateway with
read-only probes (``systemctl show``, ``launchctl print``, ``ps``) and
ends with a warning that names the restart command for how that gateway runs.

The cases drive the real script through the signed-manifest harness of
``test_installer_binary_only``, with recording stubs for ``systemctl``,
``launchctl`` and ``ps`` placed ahead of the system directories on the closed
``PATH``, so no host service manager is ever asked anything.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from installer_test_helpers import run_bounded
from test_cli_manifest_signature import (  # noqa: F401  (fixtures are looked up by name)
    SigningKey,
    _openssl_bin,
    test_key,
)
from test_installer_binary_only import _existing_managed_venv, _prepare_installer

WARNING = "WARNING: a Kiro Crew gateway is running and still has the previous version loaded."

# Each stub records its argv and answers from the environment.
# FAKE_SYSTEM_ACTIVE / FAKE_USER_ACTIVE: 1 = our unit is active; "alias" =
# the name is an alias of another, active unit (the manager reports that
# unit's Id); "activating" / "deactivating" = our unit in that state.
# Anything else: no unit by that name in the scope.
# FAKE_UNIT_ENV: the unit's Environment= entries after USER=; unset, the unit
# names this run's HOME and KIROCREW_HOME. FAKE_UNIT_EXEC: the program its
# ExecStart= names; unset, no ExecStart= line. Any property list gets the same
# answer.
_SYSTEMCTL = """#!/bin/sh
printf 'systemctl %s\\n' "$*" >> "$FAKE_SVC_LOG"
case "$*" in
  "show -p "*" kirocrew.service") state="${FAKE_SYSTEM_ACTIVE:-0}" ;;
  "--user show -p "*" kirocrew.service") state="${FAKE_USER_ACTIVE:-0}" ;;
  *) exit 1 ;;
esac
case "$state" in
  1) printf 'Id=kirocrew.service\\nActiveState=active\\n' ;;
  alias) printf 'Id=shared.service\\nActiveState=active\\n' ;;
  activating|deactivating) printf 'Id=kirocrew.service\\nActiveState=%s\\n' "$state" ;;
  *) printf 'Id=kirocrew.service\\nActiveState=inactive\\n' ;;
esac
printf 'Environment=USER=kc %s\\n' "${FAKE_UNIT_ENV-HOME=$HOME KIROCREW_HOME=$KIROCREW_HOME}"
if [ -n "${FAKE_UNIT_EXEC:-}" ]; then
  printf 'ExecStart={ path=%s ; argv[]=%s gateway --no-open ; ignore_errors=no ; pid=0 }\\n' \\
    "$FAKE_UNIT_EXEC" "$FAKE_UNIT_EXEC"
fi
exit 0
"""

# A loaded agent prints `launchctl print`'s layout: launchd's own `default` and
# `inherited` environment blocks (decoys naming other homes), then the agent's
# `environment` block with FAKE_LAUNCHD_ENV_HOME / FAKE_LAUNCHD_ENV_CREW_HOME as
# its HOME / KIROCREW_HOME, each line left out when unset.
_LAUNCHCTL = """#!/bin/sh
printf 'launchctl %s\\n' "$*" >> "$FAKE_SVC_LOG"
[ "$1" = print ] && [ "${FAKE_LAUNCHD_LOADED:-0}" = 1 ] || exit 113
printf '%s = {\\n\\tstate = running\\n' "$2"
printf '\\tdefault environment = {\\n\\t\\tKIROCREW_HOME => /decoy/default\\n\\t}\\n'
printf '\\tinherited environment = {\\n\\t\\tKIROCREW_HOME => /decoy/inherited\\n\\t}\\n'
printf '\\tenvironment = {\\n'
[ -n "${FAKE_LAUNCHD_ENV_HOME:-}" ] && printf '\\t\\tHOME => %s\\n' "$FAKE_LAUNCHD_ENV_HOME"
[ -n "${FAKE_LAUNCHD_ENV_CREW_HOME:-}" ] \\
  && printf '\\t\\tKIROCREW_HOME => %s\\n' "$FAKE_LAUNCHD_ENV_CREW_HOME"
printf '\\t\\tXPC_SERVICE_NAME => dev.kirocrew.gateway\\n\\t}\\n}\\n'
exit 0
"""

_PS = """#!/bin/sh
printf 'ps %s\\n' "$*" >> "$FAKE_SVC_LOG"
[ -n "${FAKE_PS_ARGS:-}" ] && printf '%s\\n' "$FAKE_PS_ARGS"
exit 0
"""

# Stands for this run's own KIROCREW_HOME in FAKE_LAUNCHD_ENV_CREW_HOME.
_DATA_HOME = "<data-home>"

# The only argv shapes the probes may send: every one is a read.
_READ_ONLY_CALLS = {
    "systemctl show -p Id -p ActiveState -p Environment -p ExecStart kirocrew.service",
    "systemctl --user show -p Id -p ActiveState -p Environment -p ExecStart kirocrew.service",
    f"launchctl print gui/{getattr(os, 'getuid', lambda: 0)()}/dev.kirocrew.gateway",
}


@pytest.fixture(scope="module")
def signing_key(test_key: SigningKey) -> SigningKey:  # noqa: F811 -- pytest fixture by name
    if os.name == "nt":
        pytest.skip("cli.sh is supported on macOS and Linux only")
    return test_key


def _run(
    case: Path,
    key: SigningKey,
    *,
    with_pipx: bool = True,
    existing: bool = True,
    lock_pid: str | None = None,
    env_extra: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    if not with_pipx and existing:
        _existing_managed_venv(case)
    argv, env, run_root, _argv_file = _prepare_installer(
        case, key, with_pipx=with_pipx, existing_pipx_venv=with_pipx and existing
    )
    # A real account's home exists; the probe compares a unit's HOME= with it.
    Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
    stubs = run_root / "svc-stubs"
    stubs.mkdir()
    for name, body in (("systemctl", _SYSTEMCTL), ("launchctl", _LAUNCHCTL), ("ps", _PS)):
        stub = stubs / name
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)
    log = run_root / "svc-calls"
    env["PATH"] = os.pathsep.join([str(stubs), env["PATH"]])
    env["FAKE_SVC_LOG"] = str(log)
    if lock_pid is not None:
        data_home = Path(env["KIROCREW_HOME"])
        data_home.mkdir(parents=True, exist_ok=True)
        (data_home / "gateway.lock").write_text(f"{lock_pid}\n", encoding="utf-8")
    if env_extra:
        env.update(env_extra)
    if env.get("FAKE_LAUNCHD_ENV_CREW_HOME") == _DATA_HOME:
        env["FAKE_LAUNCHD_ENV_CREW_HOME"] = env["KIROCREW_HOME"]
    result = run_bounded([*argv, "--no-kas"], env, cwd=str(run_root))
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return result, calls


def _assert_only_reads(calls: list[str]) -> None:
    for call in calls:
        assert call in _READ_ONLY_CALLS or call.startswith("ps -p "), call


_EXPECTED = {
    "systemd-user": "systemctl --user restart kirocrew",
    "systemd-system": "sudo systemctl restart kirocrew",
    "systemd-both": "kirocrew restart",
    "launchd": "launchctl kickstart -k gui/{uid}/dev.kirocrew.gateway",
}


@pytest.mark.parametrize(
    ("setup", "env_extra"),
    [
        ("systemd-user", {"FAKE_USER_ACTIVE": "1"}),
        ("systemd-system", {"FAKE_SYSTEM_ACTIVE": "1"}),
        ("systemd-both", {"FAKE_SYSTEM_ACTIVE": "1", "FAKE_USER_ACTIVE": "1"}),
        ("launchd", {"FAKE_LAUNCHD_LOADED": "1", "FAKE_LAUNCHD_ENV_CREW_HOME": _DATA_HOME}),
    ],
    ids=list(_EXPECTED),
)
def test_rerun_under_a_running_service_names_its_restart_command(
    tmp_path: Path,
    signing_key: SigningKey,
    setup: str,
    env_extra: dict[str, str],
) -> None:
    expected = _EXPECTED[setup].format(uid=os.getuid())
    if setup == "systemd-system" and os.getuid() == 0:
        expected = "systemctl restart kirocrew"
    result, calls = _run(tmp_path / "case", signing_key, env_extra=env_extra)

    assert result.returncode == 0, result.stderr
    assert WARNING in result.stderr
    assert f"  {expected}\n" in result.stderr
    # The hint closes the run, after the install summary.
    assert "Installed kirocrew" in result.stdout
    _assert_only_reads(calls)


def test_rerun_of_the_managed_venv_names_the_restart_command(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    result, calls = _run(
        tmp_path / "case", signing_key, with_pipx=False, env_extra={"FAKE_USER_ACTIVE": "1"}
    )

    assert result.returncode == 0, result.stderr
    assert WARNING in result.stderr
    assert "  systemctl --user restart kirocrew\n" in result.stderr
    _assert_only_reads(calls)


@pytest.mark.parametrize(
    "ps_args",
    [
        "/srv/kc/.local/bin/kirocrew gateway",
        "/srv/kc/.local/bin/kirocrew -v gateway --no-open",
        "/srv/kc/venv/bin/python -m kiro_crew --verbose gateway",
    ],
    ids=["plain", "global-flag", "module"],
)
def test_rerun_under_a_foreground_gateway_names_kirocrew_restart(
    tmp_path: Path, signing_key: SigningKey, ps_args: str
) -> None:
    result, calls = _run(
        tmp_path / "case",
        signing_key,
        lock_pid="4242",
        env_extra={"FAKE_PS_ARGS": ps_args},
    )

    assert result.returncode == 0, result.stderr
    assert WARNING in result.stderr
    assert "  kirocrew restart\n" in result.stderr
    assert "ps -p 4242 -o args=" in calls
    _assert_only_reads(calls)


@pytest.mark.parametrize(
    "env_extra",
    [{"FAKE_SYSTEM_ACTIVE": "alias"}, {"FAKE_USER_ACTIVE": "alias"}],
    ids=["system-alias", "user-alias"],
)
def test_an_alias_of_another_unit_gets_no_restart_command(
    tmp_path: Path, signing_key: SigningKey, env_extra: dict[str, str]
) -> None:
    """``kirocrew.service`` aliasing another active unit is not this gateway: a
    command naming kirocrew would restart that other unit."""
    result, calls = _run(tmp_path / "case", signing_key, env_extra=env_extra)

    assert result.returncode == 0, result.stderr
    assert WARNING not in result.stderr
    assert "systemctl" not in result.stderr
    _assert_only_reads(calls)


_USER_RESTART = "systemctl --user restart kirocrew"


@pytest.mark.parametrize("with_pipx", [True, False], ids=["pipx", "managed-venv"])
@pytest.mark.parametrize(
    (
        "unit_env",
        "unit_exec",
        "scope_state",
        "default_home",
        "lock_pid",
        "launcher",
        "expected_pipx",
        "expected_managed",
    ),
    [
        ("HOME={home}", "", "USER=1", False, None, "", _USER_RESTART, None),
        ("HOME={home} KIROCREW_HOME={other}", "", "USER=1", False, "4242", "", _USER_RESTART, None),
        (
            "HOME={home} KIROCREW_HOME={other}",
            "",
            "USER=activating",
            False,
            "4242",
            "",
            "kirocrew restart",
            None,
        ),
        (
            "HOME={home} KIROCREW_HOME={other}",
            "{data_home}-venv/bin/kirocrew",
            "USER=1",
            False,
            None,
            "",
            _USER_RESTART,
            _USER_RESTART,
        ),
        (
            "HOME={home} KIROCREW_HOME={other}",
            "{home}/.local/bin/kirocrew",
            "USER=1",
            False,
            None,
            "{data_home}-venv/bin/kirocrew",
            _USER_RESTART,
            _USER_RESTART,
        ),
        (
            "HOME={home}",
            "{home}/.local/bin/kirocrew",
            "USER=1",
            False,
            None,
            "{home}/.kiro/crew-venv/bin/kirocrew",
            _USER_RESTART,
            None,
        ),
        ("HOME={account}", "", "USER=1", True, None, "", None, None),
        ('"HOME={home}"', "", "USER=1", True, None, "", None, None),
        ("", "", "SYSTEM=1", True, None, "", None, None),
        ("HOME={home}", "", "USER=1", True, None, "", _USER_RESTART, _USER_RESTART),
        (
            "HOME={home}/ KIROCREW_HOME={data_home}/",
            "",
            "USER=1",
            False,
            None,
            "",
            _USER_RESTART,
            _USER_RESTART,
        ),
        (
            "HOME={home} KIROCREW_HOME=~/.kiro/crew",
            "",
            "USER=1",
            True,
            None,
            "",
            _USER_RESTART,
            _USER_RESTART,
        ),
    ],
    ids=[
        "second-home-run",
        "other-home-unit-beside-a-live-lock",
        "other-home-unit-starting-beside-a-live-lock",
        "other-home-unit-running-this-venv",
        "other-home-unit-running-this-venv-through-the-shared-link",
        "default-home-unit-through-the-shared-link-on-a-second-home-run",
        "unit-of-another-account",
        "unit-with-a-quoted-home",
        "system-unit-naming-no-home",
        "default-home-run",
        "same-home-spelled-differently",
        "unit-home-with-a-tilde",
    ],
)
def test_a_unit_counts_only_if_it_loaded_the_tree_this_run_replaced(
    tmp_path: Path,
    signing_key: SigningKey,
    unit_env: str,
    unit_exec: str,
    scope_state: str,
    default_home: bool,
    lock_pid: str | None,
    launcher: str,
    expected_pipx: str | None,
    expected_managed: str | None,
    with_pipx: bool,
) -> None:
    """A managed venv belongs to one data home, so a re-run for a second
    ``KIROCREW_HOME`` replaced only that home's venv: a unit counts when its
    ``KIROCREW_HOME``, else the default home under its ``HOME=``, is this run's
    data home, or when its ``ExecStart`` program is in that venv, through
    ``~/.local/bin/kirocrew`` only as that link pointed before the run. The pipx venv
    is the account's, shared by every home, so there a unit counts when its
    ``HOME=`` is this run's; a quoted ``HOME=``, or none on a system unit, is
    another account's. While a unit that loaded another tree runs,
    ``kirocrew restart`` would restart it, so no command is named even beside
    this home's live ``gateway.lock``; a starting unit of this account is left
    to that lock. Every home the unit names exists, so the comparison, not a
    missing directory, decides."""
    case = tmp_path / "case"
    home = case / "run" / "home"
    data_home = home / ".kiro" / "crew" if default_home else case / "run" / "data-home"
    other = case / "other-home"
    account = case / "another-account"
    for directory in (home / ".kiro" / "crew", other, account / ".kiro" / "crew"):
        directory.mkdir(parents=True)
    if not with_pipx:
        venv = Path(f"{data_home}-venv")
        (venv / "bin").mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text("home = /previous\n", encoding="utf-8")
        (venv / "bin" / "kirocrew").write_text("#!/bin/sh\necho previous\n", encoding="utf-8")
        (venv / "bin" / "kirocrew").chmod(0o755)
    names = {"home": home, "data_home": data_home, "other": other, "account": account}
    if launcher and not with_pipx:
        target = Path(launcher.format(**names))
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text("#!/bin/sh\necho other\n", encoding="utf-8")
            target.chmod(0o755)
        (home / ".local" / "bin").mkdir(parents=True)
        (home / ".local" / "bin" / "kirocrew").symlink_to(target)
    scope, state = scope_state.split("=")
    env_extra = {
        f"FAKE_{scope}_ACTIVE": state,
        "FAKE_UNIT_ENV": unit_env.format(**names),
        "FAKE_UNIT_EXEC": unit_exec.format(**names),
        "FAKE_PS_ARGS": "/srv/kc/.local/bin/kirocrew gateway",
        "KIROCREW_HOME": str(data_home),
    }
    result, calls = _run(
        case,
        signing_key,
        with_pipx=with_pipx,
        existing=with_pipx,
        lock_pid=lock_pid,
        env_extra=env_extra,
    )

    expected = expected_pipx if with_pipx else expected_managed
    assert result.returncode == 0, result.stderr
    if expected is None:
        assert WARNING not in result.stderr
    else:
        assert WARNING in result.stderr
        assert f"  {expected}\n" in result.stderr
    _assert_only_reads(calls)


@pytest.mark.parametrize(
    ("lock_pid", "ps_args"),
    [
        ("4242", "/usr/bin/sleep 100"),
        ("4242", "vim /srv/kc/kirocrew-gateway.log"),
        ("4242", ""),
        ("not-a-pid", "kirocrew gateway"),
        (None, ""),
    ],
    ids=[
        "stale-pid-other-process",
        "stale-pid-lookalike",
        "stale-pid-gone",
        "garbled-lock",
        "no-lock",
    ],
)
def test_rerun_with_no_running_gateway_prints_no_hint(
    tmp_path: Path, signing_key: SigningKey, lock_pid: str | None, ps_args: str
) -> None:
    result, calls = _run(
        tmp_path / "case", signing_key, lock_pid=lock_pid, env_extra={"FAKE_PS_ARGS": ps_args}
    )

    assert result.returncode == 0, result.stderr
    assert WARNING not in result.stderr
    _assert_only_reads(calls)


def test_retiring_the_legacy_in_data_home_venv_names_the_restart_command(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """A first managed-venv build that retires the legacy ``<data home>/venv``
    deletes the tree a running gateway was loaded from, so it warns too."""
    case = tmp_path / "case"
    legacy = case / "run" / "data-home" / "venv"
    (legacy / "bin").mkdir(parents=True)
    (legacy / "pyvenv.cfg").write_text("home = /legacy\n", encoding="utf-8")
    (legacy / "bin" / "kirocrew").write_text("#!/bin/sh\necho legacy\n", encoding="utf-8")
    result, calls = _run(
        case, signing_key, with_pipx=False, existing=False, env_extra={"FAKE_USER_ACTIVE": "1"}
    )

    assert result.returncode == 0, result.stderr
    assert not legacy.exists()
    assert WARNING in result.stderr
    assert "  systemctl --user restart kirocrew\n" in result.stderr
    _assert_only_reads(calls)


def test_first_install_prints_no_hint(tmp_path: Path, signing_key: SigningKey) -> None:
    """A first install replaced nothing a gateway could have loaded."""
    result, calls = _run(
        tmp_path / "case", signing_key, existing=False, env_extra={"FAKE_USER_ACTIVE": "1"}
    )

    assert result.returncode == 0, result.stderr
    assert WARNING not in result.stderr
    assert calls == []


def test_next_steps_say_the_service_needs_sudo_on_linux(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """The service step names its sudo before a user without sudo follows it."""
    result, _calls = _run(tmp_path / "case", signing_key, existing=False)

    assert result.returncode == 0, result.stderr
    assert "  kirocrew service install    # asks for sudo on Linux; run it 24/7" in result.stdout


_KICKSTART = "launchctl kickstart -k gui/{uid}/dev.kirocrew.gateway"


def test_a_launchd_agent_of_the_default_home_gets_no_hint_for_a_second_home(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """The label is one per user: an agent whose environment names no
    KIROCREW_HOME serves the default home, not this run's scratch home, whose
    own managed venv is what this run replaced."""
    result, calls = _run(
        tmp_path / "case",
        signing_key,
        with_pipx=False,
        env_extra={"FAKE_LAUNCHD_LOADED": "1"},
    )

    assert result.returncode == 0, result.stderr
    assert WARNING not in result.stderr
    assert "launchctl kickstart" not in result.stderr
    _assert_only_reads(calls)


def test_a_launchd_agent_of_another_home_on_a_shared_venv_still_gets_the_hint(
    tmp_path: Path, signing_key: SigningKey
) -> None:
    """A pipx venv serves every data home, so the default home's agent runs the
    tree this second-home run just replaced, as the systemd probe reads it."""
    result, calls = _run(tmp_path / "case", signing_key, env_extra={"FAKE_LAUNCHD_LOADED": "1"})

    assert result.returncode == 0, result.stderr
    assert WARNING in result.stderr
    assert f"  {_KICKSTART.format(uid=os.getuid())}\n" in result.stderr
    _assert_only_reads(calls)


@pytest.mark.parametrize(
    "crew_home",
    ["/srv/other-home", "/decoy/default"],
    ids=["other-home", "only-launchd-blocks-name-it"],
)
def test_a_launchd_agent_of_another_home_falls_through_to_the_lock_probe(
    tmp_path: Path, signing_key: SigningKey, crew_home: str
) -> None:
    """This run's own foreground gateway is still found behind another
    home's agent, and gets the command that restarts it."""
    result, calls = _run(
        tmp_path / "case",
        signing_key,
        with_pipx=False,
        lock_pid="4242",
        env_extra={
            "FAKE_LAUNCHD_LOADED": "1",
            "FAKE_LAUNCHD_ENV_CREW_HOME": crew_home,
            "FAKE_PS_ARGS": "/srv/kc/.local/bin/kirocrew gateway",
        },
    )

    assert result.returncode == 0, result.stderr
    assert "  kirocrew restart\n" in result.stderr
    assert "launchctl kickstart" not in result.stderr
    _assert_only_reads(calls)


@pytest.mark.parametrize("shape", ["trailing-slash", "symlink", "tilde", "default-of-agent-home"])
def test_a_launchd_agent_naming_this_home_another_way_gets_the_kickstart_hint(
    tmp_path: Path, signing_key: SigningKey, shape: str
) -> None:
    case = tmp_path / "case"
    data_home = case / "run" / "data-home"
    agent_home = tmp_path / "agent-home"
    env_extra = {"FAKE_LAUNCHD_LOADED": "1", "FAKE_LAUNCHD_ENV_HOME": str(agent_home)}
    if shape == "trailing-slash":
        env_extra["FAKE_LAUNCHD_ENV_CREW_HOME"] = f"{data_home}/"
    elif shape in ("symlink", "tilde"):
        agent_home.mkdir()
        (agent_home / "crew-link").symlink_to(data_home, target_is_directory=True)
        # config_dir() expands a baked "~" against the agent's own HOME.
        link = "~/crew-link" if shape == "tilde" else str(agent_home / "crew-link")
        env_extra["FAKE_LAUNCHD_ENV_CREW_HOME"] = link
    else:
        (agent_home / ".kiro").mkdir(parents=True)
        (agent_home / ".kiro" / "crew").symlink_to(data_home, target_is_directory=True)
    result, calls = _run(case, signing_key, with_pipx=False, env_extra=env_extra)

    assert result.returncode == 0, result.stderr
    assert WARNING in result.stderr
    assert f"  {_KICKSTART.format(uid=os.getuid())}\n" in result.stderr
    _assert_only_reads(calls)
