"""The browser opener's output never reaches the process that asked for it.

A gateway's stdout and stderr go to its log, and a launcher that cannot open the URL
(``gio`` on a host with no desktop) prints the whole URL, sign-in token included. Off
Windows the opener runs in a child whose output goes nowhere, and its answer is still
whether the browser opened. One test runs that child for real against a failing
launcher; the exit-code mapping and the in-process path are checked with stubs. See
platform-compat.md, "Windows program lookup".
"""

from __future__ import annotations

import shlex
import subprocess
import sys
import webbrowser
from pathlib import Path

import pytest

from kiro_crew import platform_compat as pc
from kiro_crew import platform_compat_runtime as pc_runtime

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX launchers only")

URL = "http://127.0.0.1:6779/?token=opener-output-probe-56653166"


def _failing_launcher(tmp_path: Path, monkeypatch) -> Path:
    """Make ``$BROWSER`` a launcher that prints the URL on both streams, records it, fails."""
    seen = tmp_path / "seen.txt"
    script = tmp_path / "launcher.sh"
    script.write_text(
        'echo "$1"\necho "cannot open $1" >&2\n' f'printf %s "$1" > "{seen}"\nexit 1\n'
    )
    # Run through /bin/sh so the script needs no exec bit on a noexec tmp mount;
    # webbrowser shlex-splits a $BROWSER holding %s and puts the URL there.
    monkeypatch.setenv("BROWSER", f"/bin/sh {shlex.quote(str(script))} %s")
    # No desktop and no console browsers to fall back on when the launcher fails.
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    # The child and its launcher inherit the cwd; keep it inside this test's tmp dir.
    monkeypatch.chdir(tmp_path)
    return seen


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS falls back to the real browser")
def test_a_launcher_that_cannot_open_reports_false_and_prints_nothing(tmp_path, monkeypatch, capfd):
    seen = _failing_launcher(tmp_path, monkeypatch)

    assert pc.browser_open_with_user_lookup(webbrowser.open, URL, new=2) is False

    out, err = capfd.readouterr()
    assert "opener-output-probe" not in out + err
    assert seen.read_text() == URL


@pytest.mark.parametrize(("returncode", "opened"), [(0, True), (1, False)])
def test_the_childs_exit_code_is_whether_the_browser_opened(monkeypatch, returncode, opened):
    def fake_child(source: str, target: str, *args: str) -> subprocess.CompletedProcess[bytes]:
        assert source == pc_runtime._BROWSER_CHILD_SOURCE
        assert (target, args) == (URL, ("2",))
        return subprocess.CompletedProcess(list(args), returncode)

    monkeypatch.setattr(pc_runtime, "_run_opener_child", fake_child)

    assert pc.browser_open_with_user_lookup(webbrowser.open, URL, new=2) is opened


def test_a_terminal_command_opens_in_process(monkeypatch):
    opened: list[tuple[str, int]] = []

    def browser_open(url: str, new: int = 0) -> bool:
        opened.append((url, new))
        return True

    def no_child(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("a terminal command's browser runs in process")

    monkeypatch.setattr(pc_runtime, "_run_opener_child", no_child)

    assert pc.browser_open_with_user_lookup(browser_open, URL, new=2, in_terminal=True) is True
    assert opened == [(URL, 2)]
