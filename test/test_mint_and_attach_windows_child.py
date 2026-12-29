"""The managed-environment ProxyCommand's plugin hand-off on Windows.

Windows has no in-place exec: ``os.execvpe`` there starts the plugin under a new pid
and ends the proxy, so the plugin runs parentless or the proxy crashes first. On
Windows the proxy runs the plugin as a child on its own stdio, bound to a job that
ends with it, and exits with the plugin's code. POSIX keeps the exec.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

import kiro_crew.deploy.engine as engine
from kiro_crew import kas_env_shim, platform_compat, provider_check_settings
from kiro_crew.managed_env import mint_and_attach

pytestmark = pytest.mark.usefixtures("keep_interpreter_signals")

_TUPLE = {
    "ssmSessionId": "sid",
    "streamUrl": "wss://example.invalid",
    "tokenValue": "tok",
    "region": "us-east-1",
}


#: The real check, before the fixture swaps it for ``os.path.isabs`` off Windows.
_REAL_FULLY_QUALIFIED = provider_check_settings.is_fully_qualified

#: Fully qualified on every OS, as the plugin lookup answers when it finds the plugin.
_PLUGIN_PATH = os.path.join(os.path.abspath(os.sep), "aws", "smp.exe")


class _Exited(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _raise_exit(code: int) -> None:
    raise _Exited(code)


@pytest.fixture
def proxy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """main() up to the hand-off, with the mint and the plugin lookup stubbed."""
    calls: list[str] = []
    monkeypatch.setattr(mint_and_attach, "mint_tuple", lambda _sid, *a, **k: dict(_TUPLE))
    monkeypatch.setattr(engine, "resolve_aws_tool_bin", lambda _name: _PLUGIN_PATH)
    monkeypatch.setattr(mint_and_attach.os, "_exit", _raise_exit)
    monkeypatch.setattr(
        kas_env_shim, "windows_bind_children_to_self", lambda: calls.append("bind") or 1
    )
    if os.name != "nt":
        # IS_WINDOWS is mocked on a POSIX host, whose real paths carry no drive.
        monkeypatch.setattr(provider_check_settings, "is_fully_qualified", os.path.isabs)
    return calls


class _FakeProc:
    def __init__(self, calls: list, rc: int, wait_error: BaseException | None = None) -> None:
        self._calls, self._rc, self._wait_error = calls, rc, wait_error

    def wait(self) -> int:
        if self._wait_error is not None:
            raise self._wait_error
        return self._rc

    def terminate(self) -> None:
        self._calls.append("terminate")


def _never_exec(*_a: object) -> None:
    raise AssertionError("os.execvpe must not run on Windows")


def test_windows_runs_the_plugin_as_a_child_and_exits_with_its_code(
    monkeypatch: pytest.MonkeyPatch, proxy: list[str]
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    seen: dict = {}

    def popen(args, **kwargs):
        proxy.append("popen")
        seen.update(args=args, **kwargs)
        return _FakeProc(proxy, 7)

    monkeypatch.setattr(mint_and_attach.subprocess, "Popen", popen)
    with pytest.raises(_Exited) as exited:
        mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
    assert exited.value.code == 7
    # Bound to the job before the child exists, so the child cannot escape it.
    assert proxy == ["bind", "popen"]
    want_args, want_env = mint_and_attach.plugin_env_and_argv(_TUPLE, _PLUGIN_PATH, "us-east-1")
    assert seen["args"] == want_args
    # The same env the exec would hand over: nothing added.
    assert seen["env"] == want_env
    assert (seen["stdin"], seen["stdout"], seen["stderr"]) == (0, 1, 2)


def test_windows_relays_a_crash_code_instead_of_overflowing(
    monkeypatch: pytest.MonkeyPatch, proxy: list[str]
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(
        mint_and_attach.subprocess, "Popen", lambda *_a, **_k: _FakeProc(proxy, 0xC0000005)
    )
    with pytest.raises(_Exited) as exited:
        mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
    # Signed 32-bit, the value os._exit accepts; the raw DWORD would overflow.
    assert exited.value.code == -0x3FFFFFFB
    assert exited.value.code & 0xFFFFFFFF == 0xC0000005


def test_windows_ends_the_plugin_when_the_wait_is_interrupted(
    monkeypatch: pytest.MonkeyPatch, proxy: list[str]
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(
        mint_and_attach.subprocess,
        "Popen",
        lambda *_a, **_k: _FakeProc(proxy, 0, wait_error=KeyboardInterrupt()),
    )
    with pytest.raises(KeyboardInterrupt):
        mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
    assert proxy[-1] == "terminate"


def test_windows_plugin_that_cannot_start_is_one_line_and_255(
    monkeypatch: pytest.MonkeyPatch, proxy: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

    def popen(*_a, **_k):
        raise FileNotFoundError(2, "missing")

    monkeypatch.setattr(mint_and_attach.subprocess, "Popen", popen)
    with pytest.raises(SystemExit) as exited:
        mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
    assert exited.value.code == 255
    assert "mint-and-attach: cannot run" in capsys.readouterr().err


def _plugin_file(directory) -> str:
    # A name the platform's own lookup accepts: Windows wants a PATHEXT extension.
    path = directory / (mint_and_attach.PLUGIN + (".exe" if os.name == "nt" else ""))
    path.write_text("")
    path.chmod(0o755)
    return str(path)


def _bare_plugin(monkeypatch: pytest.MonkeyPatch, path_value: str, answer=None) -> list:
    """The plugin lookup's answer: the bare name when it found nothing, or *answer*."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(engine, "resolve_aws_tool_bin", lambda name: answer or name)
    monkeypatch.setenv("PATH", path_value)
    started: list = []

    def popen(args, **_kwargs):
        started.append(args)
        return _FakeProc([], 0)

    monkeypatch.setattr(mint_and_attach.subprocess, "Popen", popen)
    return started


def test_windows_never_starts_a_bare_name_from_the_working_directory(
    monkeypatch: pytest.MonkeyPatch, proxy: list[str], tmp_path, capsys
) -> None:
    """CreateProcess would search the cwd for a bare name; the exec never did."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    _plugin_file(cwd)
    monkeypatch.chdir(cwd)
    started = _bare_plugin(monkeypatch, str(tmp_path / "empty"))
    with pytest.raises(SystemExit) as exited:
        mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
    assert exited.value.code == 255
    assert started == [] and proxy == []
    assert "mint-and-attach: cannot run" in capsys.readouterr().err


def test_windows_starts_a_bare_name_from_an_absolute_path_entry(
    monkeypatch: pytest.MonkeyPatch, proxy: list[str], tmp_path
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    found = _plugin_file(bin_dir)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    _plugin_file(cwd)
    monkeypatch.chdir(cwd)
    started = _bare_plugin(monkeypatch, os.pathsep.join([".", str(bin_dir)]))
    with pytest.raises(_Exited):
        mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
    # normcase: Windows lookup may answer the PATHEXT spelling (".EXE").
    assert [os.path.normcase(args[0]) for args in started] == [os.path.normcase(found)]


@pytest.mark.parametrize("on_path", [False, True])
def test_windows_never_starts_a_relative_lookup_answer(
    monkeypatch: pytest.MonkeyPatch, proxy: list[str], tmp_path, on_path: bool
) -> None:
    """Windows which() searches the cwd first, so a relative answer is a cwd file."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    installed = _plugin_file(bin_dir) if on_path else None
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    planted = _plugin_file(cwd)
    monkeypatch.chdir(cwd)
    relative = os.path.join(os.curdir, os.path.basename(planted))
    started = _bare_plugin(monkeypatch, str(bin_dir), answer=relative)
    if on_path:
        with pytest.raises(_Exited):
            mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
        assert [os.path.normcase(a[0]) for a in started] == [os.path.normcase(installed)]
    else:
        with pytest.raises(SystemExit) as exited:
            mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
        assert exited.value.code == 255
        assert started == []


def test_a_drive_less_path_is_not_fully_qualified_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check the proxy uses, on any host: ``\\tools`` names a file per drive."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert not _REAL_FULLY_QUALIFIED(os.sep + os.path.join("tools", "smp.exe"))


@pytest.mark.skipif(os.name != "nt", reason="drive-less paths exist only on Windows")
def test_windows_skips_a_drive_less_path_and_path_entry(
    monkeypatch: pytest.MonkeyPatch, proxy: list[str], tmp_path
) -> None:
    """``\\tools`` names a different file on each drive, so it never counts as found."""
    drive_less = os.path.splitdrive(str(tmp_path / "drive_less"))[1]
    assert not _REAL_FULLY_QUALIFIED(drive_less)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    installed = _plugin_file(bin_dir)
    started = _bare_plugin(
        monkeypatch,
        os.pathsep.join([drive_less, str(bin_dir)]),
        answer=os.path.join(drive_less, mint_and_attach.PLUGIN + ".exe"),
    )
    with pytest.raises(_Exited):
        mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
    assert [os.path.normcase(a[0]) for a in started] == [os.path.normcase(installed)]


def test_windows_child_shares_the_proxy_stdio_for_real(
    monkeypatch: pytest.MonkeyPatch, proxy: list[str], capfd: pytest.CaptureFixture[str]
) -> None:
    """A real child: its stdout is the proxy's fd 1 and its code comes back."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    script = "import os, sys; sys.stdout.write('from-plugin'); sys.stdout.flush(); sys.exit(3)"
    monkeypatch.setattr(
        mint_and_attach,
        "plugin_env_and_argv",
        lambda _tup, _plugin, _region: ([sys.executable, "-c", script], {}),
    )
    with pytest.raises(_Exited) as exited:
        mint_and_attach.main(["mint_and_attach", "crew-sbx-abc123"], execvpe=_never_exec)
    assert exited.value.code == 3
    assert "from-plugin" in capfd.readouterr().out


def test_posix_keeps_the_in_place_exec(monkeypatch: pytest.MonkeyPatch, proxy: list[str]) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)

    def popen(*_a, **_k):
        raise AssertionError("POSIX must exec, not spawn")

    monkeypatch.setattr(subprocess, "Popen", popen)
    execs: list = []
    mint_and_attach.main(
        ["mint_and_attach", "crew-sbx-abc123"],
        execvpe=lambda plugin, args, env: execs.append((plugin, args, env)),
    )
    assert [plugin for plugin, _args, _env in execs] == [_PLUGIN_PATH]
    assert proxy == []
