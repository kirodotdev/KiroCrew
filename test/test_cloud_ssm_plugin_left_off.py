"""An accepted Session Manager plugin whose folder the gateway leaves off its children's PATH.

The provenance check accepts the file, so Launch and connect go ahead. The aws and ssh
children look the plugin up by name on the PATH the gateway gives them, and that PATH
leaves out a fallback folder the folder check refuses, or one that holds another refused
tool. These tests build the layouts on disk and run the real checks: the reports name
that folder and why, and nothing that is accepted or started changes.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
from pathlib import Path

import pytest
from test_cloud_handlers import _body, _req, _state
from test_ssh_proxycommand_path import _NOT_INSTALLED, _FakeSshProcess

from kiro_crew import cli_cloud, github_runner
from kiro_crew.cloud import ssm
from kiro_crew.dashboard import handlers_cloud as hc
from kiro_crew.deploy import engine
from kiro_crew.instances import diagnostics, token_mint
from kiro_crew.instances.ssh_tunnel_manager import _SshTunnel
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX folder modes and links")

_PLUGIN = "session-manager-plugin"
_EVERY_ACCOUNT = "directory is writable by every account"
_WORLD_WRITABLE = "executable is world-writable"
_GENERIC = "make it reachable from that PATH"
_AWS_MISSING = "sh: 1: aws: not found"
_SSM_PLUGIN_MISSING = (
    "SessionManagerPlugin is not found. Please refer to SessionManager Documentation"
)


def _folder(path: Path, mode: int = 0o755) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(mode)
    return path


def _program(directory: Path, name: str, mode: int = 0o755) -> Path:
    path = directory / name
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(mode)
    return path


@pytest.fixture
def host(monkeypatch, tmp_path):
    """Fresh resolver state, the real checks, and a gateway PATH holding ``ssh`` only."""
    sysbin = _folder(tmp_path / "sysbin")
    _program(sysbin, "ssh")
    monkeypatch.setenv("PATH", str(sysbin))
    monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())
    monkeypatch.setattr(engine, "_WARNED_AWS_TOOL_REFUSALS", set())
    monkeypatch.setattr(engine, "_WARNED_AWS_BIN_DIR_REFUSALS", set())
    monkeypatch.setattr(engine, "_TRUSTED_AWS_BIN_DIRS", ())
    monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
    monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
    # The checks walk down from the root, and in a user namespace that maps only the
    # caller a root-owned folder stats as another account: it would be refused before
    # any folder a test planted is read. A folder above tmp_path is checked as its
    # own owner's; what a test made keeps the real check.
    above = {*tmp_path.parents, *tmp_path.resolve().parents}
    real_check = github_runner.check_provider_path_component

    def check(path, *, label, uid, strict):
        if path in above:
            uid = path.stat().st_uid
        real_check(path, label=label, uid=uid, strict=strict)

    monkeypatch.setattr(github_runner, "check_provider_path_component", check)
    return tmp_path


def _fallback_dirs(monkeypatch, *dirs: Path) -> None:
    monkeypatch.setattr(engine, "_AWS_BIN_DIRS", tuple(str(d) for d in dirs))


def _shared_link(root: Path) -> tuple[Path, Path]:
    """AWS's installer layout: a same-name link to the package's file, in a folder every
    account can write (sticky), outside of which the file sits."""
    target = _program(_folder(_folder(root / "pkg") / "bin"), _PLUGIN)
    shared = _folder(root / "shared", 0o1777)
    link = shared / _PLUGIN
    link.symlink_to(target)
    return shared, link


def _beside_a_refused_aws(root: Path) -> tuple[Path, Path, Path]:
    """A folder the folder check accepts, holding the plugin beside a world-writable aws."""
    folder = _folder(root / "local-bin")
    plugin = _program(folder, _PLUGIN)
    aws = _program(folder, "aws", 0o777)
    return folder, plugin, aws


def _doctor(monkeypatch, capsys) -> tuple[int, str]:
    monkeypatch.setattr(cli_cloud, "_resolve", lambda _args: ("dev", "us-west-2"))
    monkeypatch.setattr(cli_cloud, "_region_is_unchosen_default", lambda _args, _region: False)
    monkeypatch.setattr(
        cli_cloud.iam,
        "reachability_check",
        lambda profile, region: {
            "reachable": True,
            "account": "123456789012",
            "ec2_reachable": True,
            "cloudformation_reachable": True,
            "ssm_reachable": True,
        },
    )
    rc = cli_cloud.handle_cloud(argparse.Namespace(cloud_action="doctor"))
    return rc, capsys.readouterr().out


async def _preflight(monkeypatch, tmp_path) -> dict:
    monkeypatch.setattr(hc.iam, "reachability_check", lambda p, r: {"reachable": True})
    resp = await hc.api_cloud_preflight(_req("GET", "/api/cloud/preflight", state=_state(tmp_path)))
    return _body(resp)


def _ssh_exits(monkeypatch, stderr: str) -> None:
    """Every ssh child exits 255 with *stderr*, as a ProxyCommand that found nothing does."""

    async def fake_exec(*_argv, **_kw):
        return _FakeSshProcess(stderr, 255)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)


async def _mint_error(monkeypatch, stderr: str) -> str:
    _ssh_exits(monkeypatch, stderr)
    with pytest.raises(token_mint.TokenMintError) as ei:
        await token_mint.mint_remote_token("ds-abc", timeout_secs=FALLBACK_TIMEOUT_SECS)
    return str(ei.value)


def test_doctor_names_the_folder_a_linked_plugin_is_left_off_by(host, monkeypatch, capsys):
    _program(host / "sysbin", "aws")
    shared, link = _shared_link(host)
    _fallback_dirs(monkeypatch, shared)

    rc, out = _doctor(monkeypatch, capsys)

    # The link's folder, never the folder of the file the link resolves to.
    assert f"for session-manager-plugin at {link}" in out
    assert f"stop other accounts from changing the folder {shared}" in out
    assert _EVERY_ACCOUNT in out
    assert "session-manager-plugin found" not in out
    # A warning: launch still goes ahead, so the exit code is what it was.
    assert rc == 0


def test_doctor_names_the_refused_aws_that_keeps_the_plugin_folder_off(host, monkeypatch, capsys):
    folder, _plugin, aws = _beside_a_refused_aws(host)
    _fallback_dirs(monkeypatch, folder)

    _rc, out = _doctor(monkeypatch, capsys)

    assert f"stop other accounts from changing the folder {folder}" in out
    assert f"the aws at {aws} in it was refused: {_WORLD_WRITABLE}" in out
    assert "session-manager-plugin found" not in out


@pytest.mark.asyncio
async def test_preflight_names_the_folder_and_keeps_the_plugin_installed(host, monkeypatch):
    shared, link = _shared_link(host)
    _fallback_dirs(monkeypatch, shared)

    body = await _preflight(monkeypatch, host)

    assert body["session_manager_plugin"] is True
    assert body.get("session_manager_plugin_left_off_path") == str(link)
    assert body.get("session_manager_plugin_left_off_folder") == str(shared)
    assert body.get("session_manager_plugin_left_off_reason") == _EVERY_ACCOUNT
    assert body["session_manager_plugin_command"] == ""


@pytest.mark.asyncio
async def test_preflight_names_the_refused_aws_an_earlier_ssh_spawn_recorded(host, monkeypatch):
    folder, _plugin, aws = _beside_a_refused_aws(host)
    _fallback_dirs(monkeypatch, folder)
    # What an ssh spawn's sweep records; the pre-flight runs none itself.
    engine.refresh_aws_tool_trust()

    body = await _preflight(monkeypatch, host)

    assert body["session_manager_plugin"] is True
    assert body.get("session_manager_plugin_left_off_folder") == str(folder)
    assert body.get("session_manager_plugin_left_off_reason") == (
        f"the aws at {aws} in it was refused: {_WORLD_WRITABLE}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stderr", [_NOT_INSTALLED, _AWS_MISSING])
async def test_mint_names_the_left_off_folder_for_a_program_in_it(host, monkeypatch, stderr):
    """A ProxyCommand that runs the plugin, or the aws beside it, by name finds neither."""
    shared, link = _shared_link(host)
    _program(shared, "aws")
    _fallback_dirs(monkeypatch, shared)

    msg = await _mint_error(monkeypatch, stderr)

    assert f"the gateway leaves {shared} off ssh's PATH ({_EVERY_ACCOUNT})" in msg
    assert f"session-manager-plugin at {link} included" in msg
    assert _GENERIC not in msg


@pytest.mark.asyncio
async def test_tunnel_exit_names_the_left_off_folder(host, monkeypatch):
    shared, _link = _shared_link(host)
    _fallback_dirs(monkeypatch, shared)
    _ssh_exits(monkeypatch, _NOT_INSTALLED)
    t = _SshTunnel("ds-1", "ds-abc", 1, 2, connect_timeout_secs=FALLBACK_TIMEOUT_SECS)

    async def _never_reachable() -> bool:
        return False

    # Only the child's exit ends the wait, whatever this host has listening.
    t._port_reachable = _never_reachable  # type: ignore[method-assign]

    assert await t.start() is False
    assert f"the gateway leaves {shared} off ssh's PATH ({_EVERY_ACCOUNT})" in t.status.error
    assert _GENERIC not in t.status.error


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["link", "refused_aws"])
async def test_diagnosis_names_the_left_off_folder_for_a_proxycommand_by_name(
    host, monkeypatch, layout
):
    if layout == "link":
        folder, _link = _shared_link(host)
        why = _EVERY_ACCOUNT
    else:
        folder, _plugin, aws = _beside_a_refused_aws(host)
        why = f"the aws at {aws} in it was refused: {_WORLD_WRITABLE}"
    _fallback_dirs(monkeypatch, folder)
    _ssh_exits(monkeypatch, _NOT_INSTALLED)

    result = await diagnostics.diagnose_instance(
        "ds-abc", 7777, 0, connect_timeout_secs=FALLBACK_TIMEOUT_SECS
    )

    assert result.code == diagnostics.SSH_UNREACHABLE
    assert "runs session-manager-plugin by name in a ProxyCommand" in result.reason
    assert f"stop other accounts from changing the folder {folder}" in result.reason
    assert why in result.reason


def test_ssm_forward_error_names_the_folder_not_an_install(host, monkeypatch):
    """The SSM child's aws is accepted elsewhere; an earlier ssh sweep recorded the
    refused aws beside the plugin, so the child's PATH leaves the plugin's folder out."""
    first = _folder(host / "brew-bin")
    _program(first, "aws")
    folder, _plugin, aws = _beside_a_refused_aws(host)
    _fallback_dirs(monkeypatch, first, folder)
    engine.refresh_aws_tool_trust()
    t = _SshTunnel(
        "i-1", "cd-1-alias", 53997, 7777, transport="ssm", ssm_target="i-0123456789abcdef0"
    )

    argv, env = t._spawn_argv_env()
    t._stderr_buf = _SSM_PLUGIN_MISSING
    error = t._ssm_exit_error(255)

    assert argv[0] == str(first / "aws")
    assert shutil.which(_PLUGIN, path=env["PATH"]) is None
    assert f"stop other accounts from changing the folder {folder}" in error
    assert f"the aws at {aws} in it was refused: {_WORLD_WRITABLE}" in error
    assert "not installed locally" not in error
    # The AWS CLI's own words stay after the sentence, a space apart.
    assert "SessionManagerPlugin is not found" in error
    assert f"{_WORLD_WRITABLE}. SessionManagerPlugin is not found" in error


@pytest.mark.asyncio
async def test_a_refused_earlier_copy_is_not_named_for_the_left_off_one(host, monkeypatch):
    """With a refused copy first and an accepted one later, nothing is refused for
    the plugin: the cause is the later copy's left-off folder, not a refusal."""
    first = _folder(host / "brew-bin")
    _program(first, _PLUGIN, 0o777)
    shared, _link = _shared_link(host)
    _fallback_dirs(monkeypatch, first, shared)

    msg = await _mint_error(monkeypatch, _NOT_INSTALLED)

    assert f"the gateway leaves {shared} off ssh's PATH ({_EVERY_ACCOUNT})" in msg
    assert "because the session-manager-plugin in it was refused" not in msg
    assert str(first) not in msg


@pytest.mark.asyncio
async def test_a_program_outside_the_left_off_folder_keeps_the_path_line(host, monkeypatch):
    shared, _link = _shared_link(host)
    _fallback_dirs(monkeypatch, shared)

    msg = await _mint_error(monkeypatch, "bash: cloudflared: command not found")

    assert _GENERIC in msg
    assert "off ssh's PATH" not in msg


@pytest.mark.asyncio
async def test_a_second_accepted_copy_on_the_child_path_is_not_left_off(host, monkeypatch, capsys):
    shared, _link = _shared_link(host)
    trusted = _folder(host / "opt-bin")
    _program(trusted, _PLUGIN)
    _fallback_dirs(monkeypatch, shared, trusted)

    _rc, out = _doctor(monkeypatch, capsys)
    body = await _preflight(monkeypatch, host)

    assert "session-manager-plugin found" in out
    assert "off their PATH" not in out
    assert body.get("session_manager_plugin_left_off_folder", "") == ""


@pytest.mark.asyncio
async def test_an_accepted_folder_reports_as_before(host, monkeypatch, capsys):
    folder = _folder(host / "local-bin")
    _program(folder, _PLUGIN)
    _program(host / "sysbin", "aws")
    _fallback_dirs(monkeypatch, folder)

    rc, out = _doctor(monkeypatch, capsys)
    body = await _preflight(monkeypatch, host)

    assert rc == 0
    assert "session-manager-plugin found" in out
    assert "off their PATH" not in out
    assert body["session_manager_plugin"] is True
    assert body.get("session_manager_plugin_left_off_path", "") == ""
    assert body.get("session_manager_plugin_left_off_reason", "") == ""


def test_doctor_runs_no_sweep(host, monkeypatch, capsys):
    """With no install folder on its PATH, the doctor's answer is a gateway's: a sweep
    would record the aws beside the plugin and change the child PATH, so it runs none."""
    first = _folder(host / "brew-bin")
    _program(first, "aws")
    folder, _plugin, _aws = _beside_a_refused_aws(host)
    _fallback_dirs(monkeypatch, first, folder)
    head = engine.resolve_aws_bin()
    assert ssm.session_manager_plugin_installed() is True
    before = (engine.tool_spawn_env(head), set(engine._REFUSED_AWS_BIN_DIRS))

    _doctor(monkeypatch, capsys)

    assert (engine.tool_spawn_env(head), set(engine._REFUSED_AWS_BIN_DIRS)) == before
    assert str(folder) in engine.tool_spawn_env(head)["PATH"].split(os.pathsep)


def _on_this_path(monkeypatch, host: Path, folder: Path) -> None:
    """This terminal's PATH holds *folder* too (written with a trailing separator)."""
    monkeypatch.setenv("PATH", os.pathsep.join([str(host / "sysbin"), f"{folder}{os.sep}"]))


def test_doctor_names_the_folder_a_gateway_without_it_on_its_path_leaves_off(
    host, monkeypatch, capsys
):
    _program(host / "sysbin", "aws")
    shared, _link = _shared_link(host)
    _fallback_dirs(monkeypatch, shared)
    _on_this_path(monkeypatch, host, shared)

    rc, out = _doctor(monkeypatch, capsys)

    assert (
        "session-manager-plugin found on this terminal's PATH, but a gateway started with a "
        f"PATH that lacks {shared} does not find it"
    ) in out
    assert f"What the folder check found: {_EVERY_ACCOUNT}." in out
    assert "A gateway started from this terminal finds it." in out
    assert f"to stop other accounts from changing the folder {shared}" in out
    assert rc == 0


def test_doctor_names_the_refused_aws_a_gateway_without_the_folder_would_see(
    host, monkeypatch, capsys
):
    folder, _plugin, aws = _beside_a_refused_aws(host)
    _fallback_dirs(monkeypatch, folder)
    _on_this_path(monkeypatch, host, folder)

    rc, out = _doctor(monkeypatch, capsys)

    # The aws row answers for this terminal, as before; the plugin row says what a
    # gateway started without the folder on its PATH would do.
    assert "aws CLI found" in out
    assert f"a gateway started with a PATH that lacks {folder} does not find it" in out
    assert f"the aws at {aws} in it was refused: {_WORLD_WRITABLE}." in out
    assert rc == 0


def test_doctor_names_no_gateway_folder_this_path_does_not_hold(host, monkeypatch, capsys):
    """The plugin sits only in an install folder off this PATH; another one is on it."""
    _program(host / "sysbin", "aws")
    other = _folder(host / "other-bin")
    folder, _plugin, _aws = _beside_a_refused_aws(host)
    _fallback_dirs(monkeypatch, other, folder)
    _on_this_path(monkeypatch, host, other)

    _rc, out = _doctor(monkeypatch, capsys)

    assert "does not find it" not in out


def test_doctor_with_an_accepted_folder_on_its_path_reports_as_before(host, monkeypatch, capsys):
    folder = _folder(host / "local-bin")
    _program(folder, _PLUGIN)
    _program(host / "sysbin", "aws")
    _fallback_dirs(monkeypatch, folder)
    _on_this_path(monkeypatch, host, folder)

    rc, out = _doctor(monkeypatch, capsys)

    assert rc == 0
    assert "session-manager-plugin found" in out
    assert "does not find it" not in out


_STRICT_LEFT_OFF = engine.AwsToolLeftOff(
    "/usr/local/bin/session-manager-plugin",
    "/usr/local/bin",
    "the aws at /usr/local/bin/aws in it was refused: "
    "path must be canonical and contain no symlinks",
    False,
)


def test_the_strict_check_left_off_step_names_its_own_rules(host, monkeypatch):
    """Under the strict policy no other account is part of the refusal: root alone and links are."""
    monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: True)

    message = ssm.session_manager_plugin_left_off_message(_STRICT_LEFT_OFF)

    assert message.startswith(
        "Ask the administrator of the computer that runs the gateway to make the folder "
        "/usr/local/bin, every folder above it and the aws and session-manager-plugin in it "
        "changeable only by root, with no symbolic links. Until then, "
    )
    assert "other accounts" not in message
    assert message.endswith(f"What the folder check found: {_STRICT_LEFT_OFF.reason}.")


@pytest.mark.asyncio
@pytest.mark.parametrize(("strict", "code"), [(True, "strict_policy"), (False, "")])
async def test_preflight_says_when_the_strict_check_left_the_folder_off(
    host, monkeypatch, strict, code
):
    monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: True)
    monkeypatch.setattr(ssm, "session_manager_plugin_left_off", lambda: _STRICT_LEFT_OFF)
    monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: strict)

    body = await _preflight(monkeypatch, host)

    assert body.get("session_manager_plugin_left_off_folder") == "/usr/local/bin"
    assert body.get("session_manager_plugin_left_off_code") == code


def test_the_strict_check_connect_error_names_its_own_rules(host, monkeypatch):
    """The connect error for a folder the strict check refuses gives the doctor's strict
    step: no other account is part of that refusal, so blaming one cannot clear it."""
    folder = _folder(host / "bin")
    left_off = engine.AwsToolLeftOff(
        str(folder / _PLUGIN), str(folder), "path must be canonical and contain no symlinks", True
    )
    monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: True)
    monkeypatch.setattr(ssm, "session_manager_plugin_left_off", lambda: left_off)

    message = token_mint.left_off_plugin_folder("").message

    assert message.endswith(
        "To fix it, ask the administrator of the computer that runs the gateway to make that "
        "folder, every folder above it and the aws and session-manager-plugin in it changeable "
        "only by root, with no symbolic links."
    )
    assert "other accounts" not in message
