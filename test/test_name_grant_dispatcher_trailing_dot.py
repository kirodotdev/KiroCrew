"""A dispatcher spelled with a trailing dot is still the dispatcher on Windows.

Windows drops a trailing dot or space from a file name, so
``C:\\Windows\\System32\\cmd.exe.`` runs the system ``cmd.exe``. The name as
written misses the dispatcher table, so the resolved file has to be asked too.

The Windows model is patched on, and ``os.path.realpath`` and the trusted
System32 lookup fold the trailing dot the way Windows does, so these run on any
host.
"""

from __future__ import annotations

import ntpath
import os
import types

import pytest

from kiro_crew import name_grant, name_grant_lookup, platform_compat

_SYSTEM32 = "C:\\Windows\\System32"
_SYSTEM_FILES = {"cmd.exe", "where.exe"}


def _fold(name: str) -> str:
    return name.rstrip(". ")


@pytest.fixture(autouse=True)
def _clear_pins():
    name_grant._PINS.clear()
    yield
    name_grant._PINS.clear()


def _own_realpath(monkeypatch, realpath) -> None:
    """Give the name-grant modules their own ``os`` whose ``path.realpath`` is *realpath*.

    The stdlib ``os`` and ``os.path`` are untouched.
    """

    class _Path(types.ModuleType):
        def __getattr__(self, name):
            return getattr(os.path, name)

    class _Os(types.ModuleType):
        def __getattr__(self, name):
            return getattr(os, name)

    path = _Path("os.path")
    path.realpath = realpath
    stand_in = _Os("os")
    stand_in.path = path
    for module in (name_grant, name_grant_lookup):
        monkeypatch.setattr(module, "os", stand_in)


@pytest.fixture
def win(tmp_path, monkeypatch):
    """A Windows host whose shell starts without a profile."""

    real_realpath = os.path.realpath

    def fake_realpath(path, *args, **kwargs):
        text = os.fspath(path)
        if isinstance(text, str) and text[:3].upper() == "C:\\":
            head, tail = ntpath.split(text)
            return ntpath.join(head, _fold(tail))
        return real_realpath(path, *args, **kwargs)

    def fake_system_bin(name: str) -> str | None:
        for suffix in ("", ".exe", ".com"):
            if (_fold(name) + suffix).lower() in _SYSTEM_FILES:
                return ntpath.join(_SYSTEM32, name + suffix)
        return None

    documents = tmp_path / "Documents"
    documents.mkdir()
    search = tmp_path / "bin"
    search.mkdir()
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _own_realpath(monkeypatch, fake_realpath)
    monkeypatch.setattr(platform_compat, "trusted_system_bin", fake_system_bin)
    monkeypatch.setattr(
        platform_compat,
        "windows_powershell_profile_paths",
        lambda: tuple(
            str(documents / sub / name) for sub, name in platform_compat._POWERSHELL_USER_PROFILES
        ),
    )
    monkeypatch.setattr(name_grant, "_agent_search_path", lambda: str(search))
    monkeypatch.setattr(name_grant, "_agent_writable_roots", lambda: ())
    monkeypatch.setattr(name_grant, "_path_is_ambiguous", lambda: False)
    monkeypatch.setattr(name_grant, "_wsl_package_families", lambda: ())
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    return search


def _refusal(command: str):
    return name_grant.name_grant_refusal(command, shell_loads_no_profile=True)


@pytest.mark.parametrize("spelling", ["cmd.exe.", "cmd.exe ", "CMD.EXE.."])
def test_a_trailing_dot_cmd_path_is_refused_as_a_dispatcher(win, spelling):
    refusal = _refusal(f'& "{_SYSTEM32}\\{spelling}" /c whoami')
    assert refusal is not None
    assert refusal.code == name_grant.DISPATCHER


def test_the_plain_cmd_path_is_still_refused(win):
    refusal = _refusal(f"{_SYSTEM32}\\cmd.exe /c whoami")
    assert refusal is not None
    assert refusal.code == name_grant.DISPATCHER


def test_a_system32_program_that_dispatches_nothing_keeps_its_grant(win):
    assert _refusal(f"{_SYSTEM32}\\where.exe x") is None


def test_a_bare_trailing_dot_cmd_keeps_mains_verdict(win):
    refusal = _refusal("cmd. /c whoami")
    assert refusal is not None
    assert refusal.code == name_grant.UNKNOWN_COMMAND


def test_a_winget_grant_is_unchanged(win):
    (win / "winget.exe").write_bytes(b"MZ not a real image\n")
    name_grant.pin_human_approval("winget list", shell_loads_no_profile=True)
    assert _refusal("winget list") is None


def test_off_windows_a_trusted_system_path_is_not_asked_the_dispatcher_rule(monkeypatch):
    """A BusyBox ``/bin/ls`` resolves to ``/bin/busybox``; off Windows it keeps its grant path.

    The resolved file is asked the dispatcher rule only on Windows, so a POSIX
    system program whose realpath is a multi-call binary is judged as before.
    """
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _own_realpath(monkeypatch, lambda p, *a, **k: "/bin/busybox" if p == "/bin/ls" else p)
    monkeypatch.setattr(
        platform_compat, "trusted_system_bin", lambda name: "/bin/ls" if name == "ls" else None
    )
    asked: list[str] = []
    real_rule = name_grant._dispatcher_target_refusal

    def spy(name, real, *args, **kwargs):
        asked.append(real)
        return real_rule(name, real, *args, **kwargs)

    monkeypatch.setattr(name_grant, "_dispatcher_target_refusal", spy)
    monkeypatch.setattr(name_grant, "_agent_writable_roots", lambda: ())
    assert name_grant_lookup._is_trusted_system_file("ls", "/bin/busybox")
    name_grant._program_refusal("/bin/ls")
    assert "/bin/busybox" not in asked
