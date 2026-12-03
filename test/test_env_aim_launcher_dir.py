"""A bare-name MCP server that AIM installed resolves without any setting.

``aim mcp install <id>`` writes a launcher at ``~/.aim/mcp-servers/<id>`` and puts
that folder on ``PATH`` only in the user's shell startup files. A gateway started
by the desktop app or a service never reads those files, so an agent that names the
server by bare command (as AIM writes it) must still find it: on the MCP search
path, on the gateway daemon's PATH and on the PATH the agent child (kiro-cli or
KAS) starts its MCP servers with. The folder is appended after every entry already
there (one the PATH already lists keeps its place), and never reaches
:func:`augmented_path`, which the trusted runtime resolvers search.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys

import pytest
from test_acp_launch_goldens import (
    _FakeHost,
    _launch_env,
    _launch_tools,
    _Recording,
    _request,
    _run_launch,
    _Scratch,
)

from kiro_crew import env as env_mod
from kiro_crew.platform.context import current_context

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX launcher fixture (an executable shell script)"
)

#: A name no real tool has, so a copy elsewhere on the host cannot win.
_NAME = "kc-test-aim-demo-mcp"


@pytest.fixture(autouse=True)
def _nothing_contributed(_floor_monkeypatch):
    # Build the platform context first, as boot does, so its lazy config load cannot
    # publish PATH dirs after the reset below. Nothing is registered or configured:
    # the directory must be found by default.
    current_context()
    _floor_monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    _floor_monkeypatch.setattr(env_mod, "_config_path_dirs", ())


def _exe(directory, name: str = _NAME):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(f'#!/bin/sh\nexec aim mcp start-server {name} "$@"\n', encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _aim_dir(home):
    return home / ".aim" / "mcp-servers"


@pytest.fixture
def gateway(monkeypatch, tmp_path):
    """A home with one AIM launcher and a system dir, and a gateway PATH of that dir."""
    home = tmp_path / "home"
    system = tmp_path / "system-bin"
    system.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(system))
    return home, system, _exe(_aim_dir(home))


def test_the_mcp_search_path_finds_an_aim_launcher_last(gateway) -> None:
    home, _system, launcher = gateway

    path = env_mod.mcp_search_path("")

    assert shutil.which(_NAME, path=path) == str(launcher)
    assert path.split(os.pathsep)[-1] == str(_aim_dir(home))


def test_an_aim_launcher_keeps_the_pinned_gateway_part(monkeypatch, gateway) -> None:
    """The dir only trails: a pinned gateway part is not swapped for the live PATH."""
    home, _system, _launcher = gateway
    monkeypatch.setattr(env_mod, "_PINNED_GATEWAY_SPEC_PATH", "/pinned-bin")

    path = env_mod.mcp_search_path("")

    assert path.split(os.pathsep) == ["/pinned-bin", str(_aim_dir(home))]


def test_the_daemon_path_finds_an_aim_launcher_last(gateway) -> None:
    home, system, launcher = gateway

    path = env_mod.mcp_runtime_path(str(system))

    assert shutil.which(_NAME, path=path) == str(launcher)
    assert path.split(os.pathsep)[-1] == str(_aim_dir(home))


def test_an_agent_child_started_without_a_login_path_finds_an_aim_launcher(
    monkeypatch, tmp_path, gateway
) -> None:
    """The child resolves a custom agent's bare-name server against this PATH itself."""
    _home, system, launcher = gateway
    _launch_env(monkeypatch)
    monkeypatch.setenv("PATH", str(system))
    rec = _Recording()
    tools = _launch_tools(rec, scratch=_Scratch(tmp_path / "scratch"))
    object.__setattr__(tools, "augmented_path", env_mod.augmented_path)

    _run_launch(_FakeHost(tmp_path), _request(), tools)

    assert shutil.which(_NAME, path=rec.factory_kwargs["env"]["PATH"]) == str(launcher)


def test_the_daemon_path_keeps_an_empty_entry_verbatim(monkeypatch, gateway) -> None:
    """Adding the AIM dir must not drop an inherited empty (cwd) entry."""
    home, _system, _launcher = gateway
    monkeypatch.setattr(env_mod, "augmented_path", lambda p: p)

    path = env_mod.mcp_runtime_path("/usr/bin::/opt/bin")

    assert path == f"/usr/bin::/opt/bin:{_aim_dir(home)}"


def test_a_tool_found_elsewhere_still_wins_over_an_aim_launcher(gateway) -> None:
    home, system, _launcher = gateway
    own = _exe(system)

    for path in (
        env_mod.mcp_search_path(""),
        env_mod.mcp_runtime_path(str(system)),
        env_mod.append_mcp_path_dirs(str(system)),
    ):
        assert shutil.which(_NAME, path=path) == str(own), path


def test_the_aim_dir_never_reaches_the_augmented_path(gateway) -> None:
    """The trusted runtime resolvers (kiro-cli, claude, codex) search augmented_path."""
    home, system, _launcher = gateway

    assert str(_aim_dir(home)) not in env_mod.augmented_path(str(system)).split(os.pathsep)
    assert str(_aim_dir(home)) not in env_mod.user_tool_bin_dirs(str(home))


def test_a_home_without_aim_resolves_exactly_as_before(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin")

    assert env_mod.mcp_search_path("") == env_mod.spec_env_path("")
    assert env_mod.mcp_runtime_path("/usr/bin") == env_mod.augmented_path("/usr/bin")
    assert env_mod.append_mcp_path_dirs("/usr/bin") == "/usr/bin"
