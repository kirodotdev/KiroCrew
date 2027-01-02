"""``computer_launch_app`` starts the app behind the user's app, on macOS and Windows.

macOS: ``launch_macos.spawn_detached`` hands ``/usr/bin/open`` the verified bundle path
with ``-g``, which asks LaunchServices to start the app without activating it. Without
the flag the new app takes the user's keyboard focus and covers their work.

Windows: the launch asks for its window without activation. Beside
``test_computer_use_launch.py``, which is at its size cap. So is how often the window of a
launched app is looked for, which every platform shares.

Runs on every platform: ``Popen`` is a fake that records what it was given, and
``subprocess`` and ``platform_compat`` are faked where ``launch_windows`` reads them, so
nothing is started and the Windows branch is measured on every shard.
"""

from __future__ import annotations

import types

import pytest

from kiro_crew.computer_use import backend, desktop_env, launch_windows
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP

pytestmark = pytest.mark.xdist_group("computer_use_launch")


def test_a_launch_does_not_bring_the_app_forward(monkeypatch, tmp_path):
    from kiro_crew.computer_use import launch_macos

    launcher = tmp_path / "open"
    launcher.write_bytes(b"")
    monkeypatch.setattr(launch_macos, "_OPEN_BIN", str(launcher))
    seen: list[list[str]] = []

    class _Popen:
        def __init__(self, argv, **_kwargs):
            seen.append(list(argv))

    monkeypatch.setattr(launch_macos.subprocess, "Popen", _Popen)
    bundle = str(tmp_path / "Paintbrush.app")
    launch_macos.spawn_detached(bundle)
    # The whole argv, in order. ``-g`` keeps the user's front app in front; ``-a`` with
    # the verified path launches exactly that bundle as an application. Nothing the
    # caller supplied is in it.
    assert seen == [[str(launcher), "-g", "-a", bundle]]


#: WinUser.h's values, written out so the test checks the module's numbers instead of
#: reading them back from it.
STARTF_USESHOWWINDOW = 0x00000001
SW_SHOWNOACTIVATE = 4


class _StartupInfo:
    """Stands in for ``subprocess.STARTUPINFO``, keeping what it was built with."""

    def __init__(self, *, dwFlags: int = 0, wShowWindow: int = 0) -> None:  # noqa: N803
        self.dwFlags = dwFlags
        self.wShowWindow = wShowWindow


def _spawn(monkeypatch, tmp_path, *, windows: bool, **subprocess_attrs: object) -> dict:
    """Run ``spawn_detached`` against fakes and return the keywords ``Popen`` received.

    The fake ``subprocess`` holds only what is passed in, so a read of anything else, such
    as ``STARTUPINFO`` off Windows, fails the test with ``AttributeError``.
    """
    seen: dict = {}

    def popen(argv, **kwargs):
        seen["argv"] = list(argv)
        seen.update(kwargs)

    monkeypatch.setattr(
        launch_windows,
        "subprocess",
        types.SimpleNamespace(DEVNULL=-3, Popen=popen, **subprocess_attrs),
    )
    monkeypatch.setattr(
        launch_windows,
        "platform_compat",
        types.SimpleNamespace(IS_WINDOWS=windows, CREATE_NEW_PROCESS_GROUP=0),
    )
    launch_windows.spawn_detached(str(tmp_path / "app.exe"))
    return seen


def test_a_windows_launch_asks_for_its_first_window_without_activation(monkeypatch, tmp_path):
    # Without it a launched program's window takes the user's foreground and keyboard
    # focus, so their next keystrokes go to the app the agent opened.
    seen = _spawn(
        monkeypatch,
        tmp_path,
        windows=True,
        STARTUPINFO=_StartupInfo,
        STARTF_USESHOWWINDOW=STARTF_USESHOWWINDOW,
    )
    info = seen["startupinfo"]
    assert isinstance(info, _StartupInfo)
    assert info.dwFlags == STARTF_USESHOWWINDOW
    assert info.wShowWindow == SW_SHOWNOACTIVATE
    assert seen["argv"] == [str(tmp_path / "app.exe")]


def test_off_windows_the_launch_passes_no_startupinfo(monkeypatch, tmp_path):
    # ``subprocess`` has no STARTUPINFO off Windows and ``Popen`` raises ValueError for one
    # that is not None, so the module must neither build nor pass it there.
    seen = _spawn(monkeypatch, tmp_path, windows=False)
    assert seen.get("startupinfo") is None


@pytest.mark.parametrize(
    ("comes", "found"), [(0.0, 0.0), (0.12, 0.15), (0.97, 1.0), (1.3, 1.5), (None, 30.0)]
)
def test_a_window_is_looked_for_more_often_in_the_first_second(monkeypatch, comes, found):
    """A warm start has its window by then. Later the looks are as far apart as they were."""
    clock = ManualClock()
    clock.install(monkeypatch, backend)
    started, looks = clock.monotonic(), []

    def find():
        looks.append(clock.monotonic() - started)
        return FAKE_FILES_APP if comes is not None and looks[-1] >= comes else None

    app, waited = backend.await_launched_window(find)
    assert (app, waited) == (None if comes is None else FAKE_FILES_APP, pytest.approx(found))
    apart = [round(b - a, 2) for a, b in zip(looks, looks[1:])]
    assert apart == [0.05] * min(20, len(apart)) + [0.25] * max(0, len(apart) - 20)


def test_a_shorter_time_between_two_looks_is_kept(monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, backend)
    looks = []
    backend.await_launched_window(
        lambda: looks.append(1),
        timeout=0.02,  # flake-ok: a time of the manual clock, never a real wait
        interval=0.005,
    )
    assert len(looks) == 5


def test_a_windows_launch_gets_the_desktop_allowlist_not_the_gateway_environment(
    monkeypatch, tmp_path
):
    # The launched app keeps the user's program lookup (Path, PathExt) and the Windows
    # system names, and never a variable the gateway holds for itself.
    for name in ("DUMMY_GATEWAY_SECRET", "AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN"):
        monkeypatch.setenv(name, "dummy")
    # Off Windows the names are case-sensitive, so PATH goes first: only the mixed-case
    # spellings Windows uses are left for the case-insensitive match to find.
    monkeypatch.delenv("PATH", raising=False)
    monkeypatch.delenv("PATHEXT", raising=False)
    monkeypatch.setenv("Path", "C:\\Windows\\System32")
    monkeypatch.setenv("PathExt", ".COM;.EXE")
    monkeypatch.setenv("SYSTEMROOT", "C:\\Windows")
    monkeypatch.setenv("ALLUSERSPROFILE", "C:\\ProgramData")
    seen = _spawn(monkeypatch, tmp_path, windows=False)
    env = {k.upper(): v for k, v in seen["env"].items()}
    assert "DUMMY_GATEWAY_SECRET" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "GITHUB_TOKEN" not in env
    assert env["PATH"] == "C:\\Windows\\System32"
    assert env["PATHEXT"] == ".COM;.EXE"
    assert env["SYSTEMROOT"] == "C:\\Windows"
    assert env["ALLUSERSPROFILE"] == "C:\\ProgramData"


def test_the_windows_only_names_stay_off_the_shared_allowlist():
    # The Linux launch reads ALLOWED_NAMES alone, so it is unchanged by what only
    # the Windows launch adds.
    assert not desktop_env.WINDOWS_LAUNCH_NAMES & desktop_env.ALLOWED_NAMES
    base = {"ALLUSERSPROFILE": "C:\\ProgramData", "COMPUTERNAME": "HOST", "DISPLAY": ":1"}
    assert desktop_env.desktop_env(base, case_insensitive=True) == {"DISPLAY": ":1"}
