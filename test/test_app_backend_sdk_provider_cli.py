"""The backend SDK's provider CLI search list and session-bus pin (seam level 52).

An app that runs ``glab`` or ``az`` itself (``gh`` goes through ``ctx.github_cli``) found
the binary through the gateway's private search list and pinned the child's session-bus
address through the gateway's private helper. What is pinned: both public names are
published at level 52 and forward to the gateway's own owner at call time; the search
list only lists (the well-known install paths, then a ``PATH`` hit, ``PATH`` skipped in
strict mode) and judges nothing; the bus pin sets or removes that one variable on the
caller's environment and replaces an inherited value.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew import github_runner, platform_compat
from kiro_crew.apps import backend_sdk as sdk

_LEVEL = 52

_NAMES = ("apply_session_bus_address", "provider_executable_candidates")

_BUS = "DBUS_SESSION_BUS_ADDRESS"


@pytest.fixture(autouse=True)
def _relaxed_default(_floor_monkeypatch) -> None:
    # Every test starts with the relaxed default and no Program Files roots, so the list
    # holds only what the test planted beside the fixed POSIX install paths.
    _floor_monkeypatch.delenv(github_runner.STRICT_PROVIDER_BIN_ENV, raising=False)
    for variable in github_runner.WINDOWS_PROGRAM_ROOT_VARS:
        _floor_monkeypatch.delenv(variable, raising=False)


def _planted(directory: Path, name: str) -> Path:
    """An executable *name* in *directory*, spelled the way the platform runs it."""
    directory.mkdir(parents=True, exist_ok=True)
    tool = directory / (name + ".exe" if platform_compat.IS_WINDOWS else name)
    tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    return tool


def _same(a: str, b: str | Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


# ── the names and their level ───────────────────────────────────────────────


def test_both_names_are_published_at_level_forty_seven() -> None:
    for name in _NAMES:
        assert sdk._LAZY_EXPORTS[name] == "tools", name
        assert sdk._EXPORT_LEVELS[name] == _LEVEL <= sdk.SDK_LEVEL, name
        assert name in sdk.__all__ and name in dir(sdk), name
        assert callable(getattr(sdk, name)), name


# ── the search list ─────────────────────────────────────────────────────────


def test_the_list_is_the_gateways_own_read_at_call_time(monkeypatch) -> None:
    seen: list[str] = []

    def gateway_list(executable: str) -> tuple[str, ...]:
        seen.append(executable)
        return (f"/first/{executable}", f"/second/{executable}")

    monkeypatch.setattr(github_runner, "provider_executable_candidates", gateway_list)
    assert sdk.provider_executable_candidates("glab") == ("/first/glab", "/second/glab")
    assert seen == ["glab"]


def test_a_path_hit_follows_the_well_known_paths(monkeypatch, tmp_path) -> None:
    tool = _planted(tmp_path / "bin", "glab")
    monkeypatch.setenv("PATH", str(tool.parent))
    found = sdk.provider_executable_candidates("glab")
    assert isinstance(found, tuple) and all(isinstance(path, str) for path in found)
    hits = [index for index, path in enumerate(found) if _same(path, tool)]
    assert len(hits) == 1
    # The fixed install paths lead, whatever the PATH holds.
    assert found[: hits[0]] == tuple(
        path
        for path in github_runner.PROVIDER_EXECUTABLE_CANDIDATES["glab"]
        if not (platform_compat.IS_WINDOWS and path.startswith("/"))
        and not (platform_compat.IS_MACOS and path.startswith("/home/"))
    )


def test_strict_mode_reads_no_path(monkeypatch, tmp_path) -> None:
    tool = _planted(tmp_path / "bin", "glab")
    monkeypatch.setenv("PATH", str(tool.parent))
    monkeypatch.setenv(github_runner.STRICT_PROVIDER_BIN_ENV, "1")
    assert not any(_same(path, tool) for path in sdk.provider_executable_candidates("glab"))


def test_the_list_judges_nothing(monkeypatch, tmp_path) -> None:
    def refuse(*_args, **_kwargs):
        raise AssertionError("the search list ran the provenance check")

    monkeypatch.setattr(github_runner, "validate_provider_executable", refuse)
    tool = _planted(tmp_path / "bin", "az")
    monkeypatch.setenv("PATH", str(tool.parent))
    assert any(_same(path, tool) for path in sdk.provider_executable_candidates("az"))


@pytest.mark.parametrize("name", ["", "bin/glab", "..\\glab", "/usr/bin/glab"])
def test_a_name_that_is_not_bare_lists_nothing(monkeypatch, name) -> None:
    def unreachable(_executable: str) -> tuple[str, ...]:
        raise AssertionError("the gateway's list was asked about a path")

    monkeypatch.setattr(github_runner, "provider_executable_candidates", unreachable)
    assert sdk.provider_executable_candidates(name) == ()


@pytest.mark.parametrize("name", [None, b"glab", 3])
def test_a_name_that_is_not_a_str_raises(name) -> None:
    with pytest.raises(TypeError):
        sdk.provider_executable_candidates(name)  # type: ignore[arg-type]


# ── the session-bus pin ─────────────────────────────────────────────────────


def test_the_pin_is_the_gateways_own_read_at_call_time(monkeypatch) -> None:
    calls: list[dict[str, str]] = []

    def gateway_pin(env: dict[str, str]) -> dict[str, str]:
        calls.append(env)
        env[_BUS] = "unix:path=/probe/bus"
        return env

    monkeypatch.setattr(github_runner, "apply_session_bus_address", gateway_pin)
    env = {"PATH": "/usr/bin"}
    assert sdk.apply_session_bus_address(env) is env
    assert calls == [env]
    assert env == {"PATH": "/usr/bin", _BUS: "unix:path=/probe/bus"}


def test_no_user_bus_pins_the_inert_address_over_an_inherited_one(monkeypatch, tmp_path) -> None:
    missing = str(tmp_path / "run" / "bus")
    monkeypatch.setattr(github_runner, "_user_bus_socket_candidates", lambda: (missing,))
    env = sdk.apply_session_bus_address({_BUS: "unix:path=/ambient", "NO_COLOR": "1"})
    assert env == {_BUS: github_runner.INERT_SESSION_BUS_ADDRESS, "NO_COLOR": "1"}


def test_no_uid_removes_the_variable(monkeypatch) -> None:
    monkeypatch.setattr(github_runner, "_user_bus_socket_candidates", lambda: ())
    env = sdk.apply_session_bus_address({_BUS: "stale", "NO_COLOR": "1"})
    assert env == {"NO_COLOR": "1"}


def test_the_pin_copies_nothing_else_into_the_environment(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        github_runner, "_user_bus_socket_candidates", lambda: (str(tmp_path / "bus"),)
    )
    monkeypatch.setenv("KIROCREW_PROBE_SECRET", "not-for-the-child")
    env = sdk.apply_session_bus_address({})
    assert set(env) == {_BUS}


@pytest.mark.parametrize("env", [None, [("PATH", "/usr/bin")], "PATH=/usr/bin"])
def test_an_environment_that_is_not_a_dict_raises(env) -> None:
    with pytest.raises(TypeError):
        sdk.apply_session_bus_address(env)  # type: ignore[arg-type]
