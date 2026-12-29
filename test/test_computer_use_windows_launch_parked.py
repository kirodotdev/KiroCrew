"""The Windows launch verb sees a running app whose only window is minimized or cloaked.

``computer_launch_app`` refuses to start a second copy of an app that already has a
window. On Windows the on-screen window list leaves out a minimized window and a
DWM-cloaked one (a window on another virtual desktop), so a check that asks that list
alone reads an app in either state as not running and starts a second copy. These
tests pin each layer of the check on any OS, through the seams ``windows_ffi`` exposes:

* :func:`windows_ffi.window_list` keeps a parked window only when asked, and says why;
* :func:`apps_windows.find_parked_window_for` names one by the app's exact names, and
  leaves a packaged app's hosted window alone;
* ``WindowsBackend.launch_app`` refuses such a launch and spawns nothing, while
  :func:`apps_windows.list_apps` still leaves parked windows out.
"""

from __future__ import annotations

import ctypes
from contextlib import contextmanager
from ctypes import wintypes

import pytest
from computer_use_identity_helpers import FRAME_HOST, stage_program_files

from kiro_crew.computer_use import apps_windows, launch_windows
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.backend import RunningResult
from kiro_crew.computer_use.types import (
    ERR_LAUNCH_RUNNING_PARKED,
    TOOL_LIST_APPS,
    ComputerUseError,
    LaunchIdentity,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend

_EXE = "C:\\Windows\\System32\\notepad.exe"


def _info(
    *,
    hwnd: int,
    title: str = "Untitled - Notepad",
    exe: str = "notepad.exe",
    cls: str = "Notepad",
    image: str = "",
    parked: str = "",
) -> ffi.WindowInfo:
    return ffi.WindowInfo(
        hwnd=hwnd,
        root_hwnd=hwnd,
        pid=100 + hwnd,
        title=title,
        class_name=cls,
        exe_name=exe,
        bounds=(0.0, 0.0, 800.0, 600.0),
        image_path=image,
        parked=parked,
    )


def _windows(monkeypatch, *infos: ffi.WindowInfo) -> list[bool]:
    """Answer ``window_list`` with *infos*, as the real one filters them.

    A parked window is listed only when the caller asks for parked ones. Returns the
    ``include_parked`` value of each call, in order.
    """
    asked: list[bool] = []

    def window_list(*, include_parked: bool = False) -> list[ffi.WindowInfo]:
        asked.append(include_parked)
        return [i for i in infos if include_parked or not i.parked]

    monkeypatch.setattr(ffi, "window_list", window_list)
    return asked


class TestWindowIsCloaked:
    """The DWM read on its own, which ``window_list`` uses to name a parked window."""

    @staticmethod
    def _dwm(monkeypatch, *, cloaked=0, hr=None, raises=False) -> None:
        class _Dwmapi:
            @staticmethod
            def DwmGetWindowAttribute(h, attr, out, size):
                if raises:
                    raise OSError("dwmapi unavailable")
                assert attr == ffi.DWMWA_CLOAKED
                ctypes.cast(out, ctypes.POINTER(wintypes.DWORD))[0] = cloaked
                return ffi.S_OK if hr is None else hr

        monkeypatch.setattr(ffi, "_libraries", lambda: {"dwmapi": _Dwmapi()})

    def test_a_window_on_another_virtual_desktop_is_cloaked(self, monkeypatch) -> None:
        # DWM_CLOAKED_SHELL, the value the shell sets for another desktop's window.
        self._dwm(monkeypatch, cloaked=2)
        assert ffi.window_is_cloaked(0x10) is True

    def test_an_uncloaked_window_is_not(self, monkeypatch) -> None:
        self._dwm(monkeypatch)
        assert ffi.window_is_cloaked(0x10) is False

    @pytest.mark.parametrize("raises", [False, True], ids=["failed-read", "no-dwm"])
    def test_an_unreadable_attribute_is_not_cloaked(self, monkeypatch, raises) -> None:
        # "Cannot ask" is no evidence that the app holds a hidden window.
        self._dwm(monkeypatch, cloaked=2, hr=-2147024809, raises=raises)
        assert ffi.window_is_cloaked(0x10) is False


class TestWindowListKeepsParkedWindowsOnlyWhenAsked:
    """The on-screen list is unchanged; the parked ones come only on request."""

    @staticmethod
    def _enum(monkeypatch, states: dict[int, str]) -> None:
        """Enumerate the handles of *states*: ``on``, ``minimized``, ``cloaked`` or ``gone``."""

        @contextmanager
        def _scope():
            yield

        class _User32:
            @staticmethod
            def IsWindowVisible(h):
                return True

            @staticmethod
            def EnumWindows(callback, param):
                for handle in states:
                    callback(handle, 0)
                return 1

        # ``window_list`` builds a stdcall callback type, which only the Windows ctypes
        # build has. Here the callback is the plain function the fake enumeration calls.
        monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *types: (lambda f: f), raising=False)
        monkeypatch.setattr(ffi, "_libraries", lambda: {"user32": _User32()})
        monkeypatch.setattr(ffi, "dpi_awareness_scope", _scope)
        monkeypatch.setattr(ffi, "window_text", lambda h: f"Window {h}")
        monkeypatch.setattr(ffi, "window_root", lambda h: h)
        monkeypatch.setattr(ffi, "window_pid", lambda h: 42)
        monkeypatch.setattr(ffi, "window_class", lambda h: "Cls")
        monkeypatch.setattr(ffi, "window_bounds", lambda h: (0.0, 0.0, 10.0, 10.0))
        monkeypatch.setattr(ffi, "_exe_name", lambda pid: "app.exe")
        monkeypatch.setattr(ffi, "_image_path", lambda pid: "")
        monkeypatch.setattr(ffi, "window_is_on_screen", lambda h: states[h] == "on")
        monkeypatch.setattr(ffi, "window_is_minimized", lambda h: states[h] == "minimized")
        monkeypatch.setattr(ffi, "window_is_cloaked", lambda h: states[h] == "cloaked")

    _STATES = {11: "on", 12: "minimized", 13: "cloaked", 14: "gone"}

    def test_the_default_list_holds_on_screen_windows_only(self, monkeypatch) -> None:
        # ``computer_list_apps`` and every verb that resolves a window read this list:
        # a window the operator cannot see stays out of it.
        self._enum(monkeypatch, self._STATES)
        assert [(w.hwnd, w.parked) for w in ffi.window_list()] == [(11, "")]

    def test_asked_for_parked_windows_it_adds_them_and_says_why(self, monkeypatch) -> None:
        # A window off screen for any other reason (here a zero-area one) stays out.
        self._enum(monkeypatch, self._STATES)
        listed = ffi.window_list(include_parked=True)
        assert [(w.hwnd, w.parked) for w in listed] == [
            (11, ""),
            (12, ffi.PARKED_MINIMIZED),
            (13, ffi.PARKED_CLOAKED),
        ]


class TestFindParkedWindowFor:
    """The pre-spawn lookup for the windows the on-screen list cannot see."""

    @pytest.mark.parametrize("parked", [ffi.PARKED_MINIMIZED, ffi.PARKED_CLOAKED])
    def test_a_parked_window_is_found_by_the_apps_names(self, monkeypatch, parked) -> None:
        _windows(monkeypatch, _info(hwnd=1, parked=parked))
        for name in ("notepad", "notepad.exe", "NOTEPAD"):
            found = apps_windows.find_parked_window_for(name)
            assert found is not None and found.window_id == 1, name

    def test_list_apps_and_find_window_for_still_leave_it_out(self, monkeypatch) -> None:
        # The listing hides a window the operator cannot see; only the launch check
        # asks for it, so the two answer from different sets, on purpose.
        asked = _windows(monkeypatch, _info(hwnd=1, parked=ffi.PARKED_MINIMIZED))
        assert apps_windows.list_apps() == ()
        assert apps_windows.find_window_for("notepad") is None
        assert asked == [False, False]

    def test_an_on_screen_window_is_not_its_answer(self, monkeypatch) -> None:
        # ``find_window_for`` answers for those; this one names parked windows only.
        _windows(monkeypatch, _info(hwnd=1))
        assert apps_windows.find_parked_window_for("notepad") is None

    def test_a_title_alone_does_not_match(self, monkeypatch) -> None:
        # A parked window of another app whose title holds the name is not the app.
        _windows(
            monkeypatch,
            _info(hwnd=1, title="notepad notes", exe="explorer.exe", parked=ffi.PARKED_CLOAKED),
        )
        assert apps_windows.find_parked_window_for("notepad") is None

    def test_a_packaged_apps_hosted_window_is_passed_over(self, monkeypatch) -> None:
        """DWM cloaks a suspended packaged app too, although nothing of it is open.

        A launch of a running packaged app activates its own instance, so the spawn
        makes no second copy; refusing it would leave the model with no way on.
        """
        stage_program_files(monkeypatch)
        _windows(
            monkeypatch,
            _info(
                hwnd=1,
                title="Calculator",
                cls="ApplicationFrameWindow",
                exe="ApplicationFrameHost.exe",
                image=FRAME_HOST,
                parked=ffi.PARKED_CLOAKED,
            ),
        )
        assert apps_windows.find_parked_window_for("Calculator") is None
        assert apps_windows.find_parked_window_for("calc") is None

    def test_an_enumeration_failure_is_None(self, monkeypatch) -> None:
        # The launch then goes on as it did before this check existed.
        def boom(**_kwargs):
            raise ComputerUseError("enumeration failed")

        monkeypatch.setattr(ffi, "window_list", boom)
        assert apps_windows.find_parked_window_for("notepad") is None

    def test_an_empty_name_is_None(self, monkeypatch) -> None:
        _windows(monkeypatch, _info(hwnd=1, parked=ffi.PARKED_MINIMIZED))
        assert apps_windows.find_parked_window_for("  ") is None


class TestTheLaunchVerbRefusesASecondCopy:
    """``WindowsBackend.launch_app`` end to end, with the catalog and launcher replaced."""

    @staticmethod
    def _launcher(monkeypatch, *, appears: "ffi.WindowInfo | None" = None) -> list[str]:
        """Resolve every query to Notepad and record each spawn instead of starting it.

        *appears* is the on-screen window the launched process shows, so the post-spawn
        poll ends at once.
        """
        spawned: list[str] = []
        monkeypatch.setattr(launch_windows, "resolve_target", lambda q: (_EXE, "notepad"))
        monkeypatch.setattr(
            launch_windows,
            "target_identity",
            lambda exe, display: LaunchIdentity(display=display, key="notepad.exe"),
        )

        def spawn(target: str) -> None:
            spawned.append(target)
            if appears is not None:
                _windows(monkeypatch, appears)

        monkeypatch.setattr(launch_windows, "spawn_detached", spawn)
        return spawned

    @pytest.mark.parametrize("parked", [ffi.PARKED_MINIMIZED, ffi.PARKED_CLOAKED])
    def test_a_parked_window_refuses_the_launch_and_spawns_nothing(
        self, monkeypatch, parked
    ) -> None:
        spawned = self._launcher(monkeypatch)
        _windows(monkeypatch, _info(hwnd=1, parked=parked))
        result = WindowsBackend().launch_app("notepad")
        assert result.ok is False
        assert result.text == ERR_LAUNCH_RUNNING_PARKED.format(app="notepad", tool=TOOL_LIST_APPS)
        assert spawned == [], "a second copy was started"
        # Not the on-screen refusal: the dispatcher reads the window that one carries,
        # and nothing may read a window the operator cannot see.
        assert not isinstance(result, RunningResult)
        assert result.app is None

    def test_an_on_screen_window_still_gets_the_on_screen_refusal(self, monkeypatch) -> None:
        spawned = self._launcher(monkeypatch)
        _windows(monkeypatch, _info(hwnd=1))
        result = WindowsBackend().launch_app("notepad")
        assert isinstance(result, RunningResult)
        assert result.running is not None and result.running.window_id == 1
        assert spawned == []

    def test_an_app_with_no_window_is_launched_once(self, monkeypatch) -> None:
        appears = _info(hwnd=2)
        spawned = self._launcher(monkeypatch, appears=appears)
        _windows(monkeypatch)
        result = WindowsBackend().launch_app("notepad")
        assert spawned == [_EXE]
        assert result.ok is True
        assert result.app is not None and result.app.window_id == 2

    def test_a_suspended_packaged_app_is_launched_as_before(self, monkeypatch) -> None:
        # A hosted window whose title names the target, cloaked: the check leaves it.
        stage_program_files(monkeypatch)
        spawned = self._launcher(monkeypatch, appears=_info(hwnd=2))
        _windows(
            monkeypatch,
            _info(
                hwnd=1,
                title="notepad",
                cls="ApplicationFrameWindow",
                exe="ApplicationFrameHost.exe",
                image=FRAME_HOST,
                parked=ffi.PARKED_CLOAKED,
            ),
        )
        WindowsBackend().launch_app("notepad")
        assert spawned == [_EXE]


class TestAnAppTheCatalogDoesNotName:
    """Notepad has no ``App Paths`` entry, so its name resolves to nothing to launch."""

    @staticmethod
    def _no_catalog_entry(monkeypatch) -> None:
        monkeypatch.setattr(launch_windows, "installed_apps", lambda: ())

    def test_a_minimized_window_is_reported_as_running(self, monkeypatch) -> None:
        self._no_catalog_entry(monkeypatch)
        _windows(monkeypatch, _info(hwnd=1, parked=ffi.PARKED_MINIMIZED))
        result = WindowsBackend().launch_app("Notepad")
        assert result.ok is False
        assert result.text == ERR_LAUNCH_RUNNING_PARKED.format(app="notepad", tool=TOOL_LIST_APPS)

    def test_with_no_such_window_it_is_still_not_installed(self, monkeypatch) -> None:
        self._no_catalog_entry(monkeypatch)
        _windows(monkeypatch, _info(hwnd=1, exe="other.exe", parked=ffi.PARKED_MINIMIZED))
        result = WindowsBackend().launch_app("Notepad")
        assert result.ok is False
        assert "no installed application matches 'Notepad'" in result.text

    def test_a_denied_app_gets_the_policys_refusal(self, monkeypatch) -> None:
        self._no_catalog_entry(monkeypatch)
        _windows(monkeypatch, _info(hwnd=1, parked=ffi.PARKED_MINIMIZED))
        seen: list[LaunchIdentity] = []

        def permit(who: LaunchIdentity) -> str:
            seen.append(who)
            return "denied by the operator"

        result = WindowsBackend().launch_app("notepad", permit=permit)
        assert result.ok is False
        assert result.text == "denied by the operator"
        assert [who.key for who in seen] == ["notepad.exe"]

    def test_a_deny_rule_on_the_windows_title_refuses_it(self, monkeypatch) -> None:
        self._no_catalog_entry(monkeypatch)
        window = _info(hwnd=1, title="secret.txt - Notepad", parked=ffi.PARKED_MINIMIZED)
        _windows(monkeypatch, window)
        result = WindowsBackend().launch_app(
            "notepad",
            permit=lambda who: None,
            refuse_launched=lambda app: f"denied: {app.window_title}",
        )
        assert result.ok is False
        assert result.text == "denied: secret.txt - Notepad"

    def test_a_window_on_screen_wins_over_a_minimized_one(self, monkeypatch) -> None:
        self._no_catalog_entry(monkeypatch)
        _windows(monkeypatch, _info(hwnd=1, parked=ffi.PARKED_MINIMIZED), _info(hwnd=2))
        result = WindowsBackend().launch_app("notepad")
        assert result.ok is False
        assert "minimized" not in result.text and TOOL_LIST_APPS in result.text
