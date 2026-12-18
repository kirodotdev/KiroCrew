"""The backend's desktop-session refusal, asked by the dispatch chokepoint.

``ComputerUseBackend.session_refusal_for_call`` (``session_refusal`` unless a driver
starts a desktop for a call) is the chokepoint's session check: ``tools._dispatch``
asks it of every backend, after the keystone enable and before the app is resolved,
for every tool but ``computer_end_turn``. Two halves are pinned
here. The seam itself, against a fake backend that refuses: every desktop tool
returns the refusal, audited, with nothing sent to the driver. And the Windows
driver (the upstream driver keeps the default and refuses inside its own calls, and
so does the native Linux driver unless the private desktop is asked for; the macOS
driver's answer is pinned in ``test_computer_use_session_macos.py``): Session 0 and
an unreadable session id refuse every tool with the exact sentence ``setup`` and
``status()`` show, before any UI Automation, capture or ``SendInput`` call. Runs on
every platform: the Windows fact is injected.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator
from unittest.mock import MagicMock, patch

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable

from kiro_crew import platform_compat
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import cli as cu_cli
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import windows_desktop, windows_driver
from kiro_crew.computer_use.backend import ComputerUseBackend, UnsupportedBackend
from kiro_crew.computer_use.driver_runtime.backend import CuaBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.types import (
    ALL_TOOLS,
    ERROR_PREFIX,
    PLATFORM_WINDOWS,
    REFUSAL_DISABLED,
    REFUSAL_UNSUPPORTED,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_END_TURN,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    TOOL_LIST_APPS,
    TOOL_LIST_WINDOWS,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.fake_computer_use import (
    FAKE_DRAW_APP,
    FAKE_FILES_APP,
    FakeComputerUseBackend,
)

_REFUSAL = "computer use is not supported on this platform (fake): no desktop in this session"

#: Every tool that reaches the desktop, with arguments that pass validation, so the
#: call gets as far as the session step and would reach the driver after it.
_DESKTOP_CALLS: dict[str, dict[str, Any]] = {
    TOOL_LIST_APPS: {},
    TOOL_LIST_WINDOWS: {"app": FAKE_FILES_APP.name},
    TOOL_LAUNCH_APP: {"app": FAKE_DRAW_APP.name},
    TOOL_GET_STATE: {"app": FAKE_FILES_APP.name},
    TOOL_CLICK: {"app": FAKE_FILES_APP.name, "element_index": 1},
    TOOL_DRAG: {"app": FAKE_FILES_APP.name, "from_x": 1, "from_y": 1, "to_x": 5, "to_y": 5},
    TOOL_TYPE_TEXT: {"app": FAKE_FILES_APP.name, "element_index": 1, "text": "hi"},
    TOOL_PRESS_KEY: {"app": FAKE_FILES_APP.name, "element_index": 1, "key": "tab"},
    TOOL_SET_VALUE: {"app": FAKE_FILES_APP.name, "element_index": 1, "value": "x"},
    TOOL_SCROLL: {"app": FAKE_FILES_APP.name, "element_index": 1, "direction": "down"},
    TOOL_PERFORM_ACTION: {"app": FAKE_FILES_APP.name, "element_index": 1, "action": "AXPress"},
}


def test_every_tool_but_end_turn_is_a_desktop_tool() -> None:
    """A new tool must land in the table above, or the seam's coverage goes stale."""
    assert set(_DESKTOP_CALLS) == set(ALL_TOOLS) - {TOOL_END_TURN}


class _AskedBackend(FakeComputerUseBackend):
    """The shipped fake, answering the session question with :attr:`answer`."""

    def __init__(self, answer: "str | None") -> None:
        super().__init__()
        self.answer = answer
        self.asked = 0

    def session_refusal(self) -> "str | None":
        self.asked += 1
        return self.answer


class _CallBackend(FakeComputerUseBackend):
    """A backend whose read refuses nothing and whose answer for a call refuses."""

    def __init__(self, answer: str) -> None:
        super().__init__()
        self.answer = answer
        self.asked = 0
        self.read = 0

    def session_refusal(self) -> "str | None":
        self.read += 1
        return None

    def session_refusal_for_call(self) -> "str | None":
        self.asked += 1
        return self.answer


def _register(backend: ComputerUseBackend) -> None:
    cu_backend.register_computer_use_backend(lambda: backend)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


@pytest.fixture(name="registered")
def registered_fixture(home: Path) -> Iterator[Any]:
    """Register a backend behind the dispatcher; drop it and the singletons after."""
    yield _register
    cu_backend.register_computer_use_backend(None)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


def _audited(tool: str, **args: Any) -> "tuple[str, MagicMock]":
    """Dispatch *tool* with the SEL replaced by a recorder, and return both."""
    with patch("kiro_crew.computer_use.tools.sel") as sel_factory:
        recorder = MagicMock()
        sel_factory.return_value = recorder
        out = _dispatch(tool, **args)
    return out, recorder


class TestTheSeamRefusesEveryDesktopTool:
    @pytest.mark.parametrize("tool", sorted(_DESKTOP_CALLS))
    def test_the_refusal_is_returned_and_audited_with_nothing_sent(
        self, tool: str, keystone: Path, registered: Any
    ) -> None:
        _enable(keystone)
        refusing = _AskedBackend(_REFUSAL)
        registered(refusing)

        out, recorder = _audited(tool, **_DESKTOP_CALLS[tool])

        assert out == f"{ERROR_PREFIX}{_REFUSAL}"
        assert refusing.asked == 1
        # Not list_apps, resolve_app, launch_app, a walk nor any verb.
        assert refusing.calls == []
        assert recorder.log_tool_invocation.call_count == 1
        row = recorder.log_tool_invocation.call_args.kwargs
        assert (row["tool_name"], row["outcome"], row["resources"]) == (tool, "refused", "")

    def test_a_call_asks_the_answer_for_a_call_and_never_the_read(
        self, keystone: Path, registered: Any
    ) -> None:
        """Only the dispatch may start a desktop, so only it asks for a call's answer."""
        _enable(keystone)
        starting = _CallBackend(_REFUSAL)
        registered(starting)
        assert _dispatch(TOOL_LIST_APPS) == f"{ERROR_PREFIX}{_REFUSAL}"
        assert (starting.asked, starting.read, starting.calls) == (1, 0, [])

    def test_end_turn_still_runs(self, keystone: Path, registered: Any) -> None:
        _enable(keystone)
        refusing = _AskedBackend(_REFUSAL)
        registered(refusing)
        out = _dispatch(TOOL_END_TURN)
        assert out == cu_tools.END_TURN_TEXT.format(tool=TOOL_GET_STATE)
        assert refusing.asked == 0

    @pytest.mark.parametrize("tool", sorted(_DESKTOP_CALLS))
    def test_a_disabled_keystone_wins(self, tool: str, keystone: Path, registered: Any) -> None:
        """Off is the first answer, and the backend is not even asked."""
        refusing = _AskedBackend(_REFUSAL)
        registered(refusing)
        out = _dispatch(tool, **_DESKTOP_CALLS[tool])
        assert out == f"{ERROR_PREFIX}{REFUSAL_DISABLED}"
        assert refusing.asked == 0


class TestNoRefusalChangesNothing:
    def test_every_backend_without_a_session_fact_answers_none(self) -> None:
        """The Windows and macOS drivers answer the question, and the native Linux driver
        only while the private desktop is asked for
        (``test_computer_use_private_desktop_wiring``); every other keeps the default."""
        assert MacOSBackend.session_refusal is not ComputerUseBackend.session_refusal
        for cls in (FakeComputerUseBackend, CuaBackend):
            assert cls.session_refusal is ComputerUseBackend.session_refusal, cls.__name__
        # Only the native Linux driver starts something for a call.
        for cls in (FakeComputerUseBackend, CuaBackend, MacOSBackend, WindowsBackend):
            default = ComputerUseBackend.session_refusal_for_call
            assert cls.session_refusal_for_call is default, cls.__name__
        assert LinuxBackend(env={"DISPLAY": ":0"}).session_refusal() is None
        assert LinuxBackend(env={"DISPLAY": ":0"}).session_refusal_for_call() is None
        assert UnsupportedBackend("x", "y").session_refusal() is None
        assert FakeComputerUseBackend().session_refusal() is None

    def test_asking_and_hearing_none_leaves_every_answer_as_it_was(
        self, keystone: Path, registered: Any
    ) -> None:
        """Byte-identical to a backend that is never asked: the same text, the same calls."""
        _enable(keystone)
        plain = FakeComputerUseBackend()
        registered(plain)
        expected = _list_read_press_end()
        expected_calls = list(plain.calls)
        assert not [out for out in expected if out.startswith(ERROR_PREFIX)], expected
        asked = _AskedBackend(None)
        registered(asked)
        assert _list_read_press_end() == expected
        assert asked.calls == expected_calls
        # Asked once per desktop tool, and not for computer_end_turn.
        assert asked.asked == len(expected) - 1


def _list_read_press_end() -> "list[str]":
    """List the apps, read Fake Files, press its Save button, end the turn.

    No screenshot: each frame is written under a fresh name, which would differ run
    to run for a reason that has nothing to do with the session.
    """
    outs = [
        _dispatch(TOOL_LIST_APPS),
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, screenshot=False),
    ]
    snap = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
    assert snap is not None
    save = next(rec.index for rec in snap.elements if rec.title == "Save")
    outs.append(_dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=save))
    outs.append(_dispatch(TOOL_END_TURN))
    return outs


# ── the Windows driver, the first backend that answers ──

_SESSION0 = REFUSAL_UNSUPPORTED.format(
    platform=PLATFORM_WINDOWS, reason=windows_desktop.SESSION0_REASON
)
_UNREADABLE = REFUSAL_UNSUPPORTED.format(
    platform=PLATFORM_WINDOWS, reason=windows_desktop.UNREADABLE_REASON
)


@pytest.fixture(name="windows")
def windows_fixture(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A Windows host whose session id the test sets, with UI Automation loadable."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_driver.windows_ffi, "available", lambda: True)

    def in_session(session: "int | None") -> None:
        monkeypatch.setattr(windows_desktop, "session_id", lambda: session)

    return in_session


class TestTheWindowsDriver:
    @pytest.mark.parametrize(
        ("session", "reason"),
        [
            pytest.param(0, windows_desktop.SESSION0_REASON, id="session0"),
            pytest.param(None, windows_desktop.UNREADABLE_REASON, id="unreadable"),
        ],
    )
    def test_no_desktop_refuses_and_status_says_why(
        self, windows: Any, session: "int | None", reason: str
    ) -> None:
        windows(session)
        driver = WindowsBackend()
        assert driver.session_refusal() == (
            f"computer use is not supported on this platform (windows): {reason}"
        )
        # Supported, as a setup state is: the reason names what every call refuses with.
        assert driver.status() == windows_driver.BackendStatus(
            supported=True, platform_id=PLATFORM_WINDOWS, reason=reason
        )

    @pytest.mark.parametrize("session", [1, 7])
    def test_a_signed_in_session_refuses_nothing(self, windows: Any, session: int) -> None:
        windows(session)
        driver = WindowsBackend()
        assert driver.session_refusal() is None
        assert driver.status().reason == ""
        assert driver.status().supported is True

    def test_a_fault_reading_the_session_refuses(
        self, windows: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Guarded: a read that raises reads as unreadable, never as a desktop."""

        def boom() -> int:
            raise RuntimeError("kernel32 went away")

        monkeypatch.setattr(windows_desktop, "session_id", boom)
        driver = WindowsBackend()
        assert driver.session_refusal() == _UNREADABLE
        assert driver.status().reason == windows_desktop.UNREADABLE_REASON

    def test_without_ui_automation_the_status_is_unchanged(
        self, windows: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        windows(0)
        monkeypatch.setattr(windows_driver.windows_ffi, "available", lambda: False)
        status = WindowsBackend().status()
        assert status.supported is False
        assert status.reason == windows_driver.UNAVAILABLE_REASON

    def test_doctor_names_the_session_reason(
        self, windows: Any, registered: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``kirocrew computer doctor`` over SSH says why no call will run."""
        windows(0)
        registered(WindowsBackend())
        with pytest.raises(SystemExit) as excinfo:
            cu_cli.run_computer(["doctor"])
        assert excinfo.value.code == cu_cli._EXIT_OK
        assert (
            "Supported:     yes, but no call runs until this is fixed: "
            f"{windows_desktop.SESSION0_REASON}\n"
        ) in capsys.readouterr().out


class TestTheWindowsDriverThroughTheDispatcher:
    """Every desktop tool refuses before the driver lists, walks, captures or sends."""

    @pytest.fixture(name="tripped")
    def tripped_fixture(self, monkeypatch: pytest.MonkeyPatch) -> "list[str]":
        """Make the driver's first native step on each path record itself and fail."""
        reached: list[str] = []

        def tripwire(name: str) -> Any:
            def trip(*_args: Any, **_kwargs: Any) -> Any:
                reached.append(name)
                raise AssertionError(f"{name} ran in a session with no desktop")

            return trip

        for module, name in (
            (windows_driver.apps_windows, "list_apps"),
            (windows_driver.apps_windows, "resolve_app"),
            (windows_driver.launch_windows, "resolve_target"),
        ):
            monkeypatch.setattr(module, name, tripwire(name))
        return reached

    @pytest.mark.parametrize("tool", sorted(_DESKTOP_CALLS))
    @pytest.mark.parametrize(
        ("session", "refusal"),
        [
            pytest.param(0, _SESSION0, id="session0"),
            pytest.param(None, _UNREADABLE, id="unreadable"),
        ],
    )
    def test_each_tool_refuses_with_the_session_sentence(
        self,
        tool: str,
        session: "int | None",
        refusal: str,
        keystone: Path,
        registered: Any,
        windows: Any,
        tripped: "list[str]",
    ) -> None:
        _enable(keystone)
        windows(session)
        registered(WindowsBackend())
        out = _dispatch(tool, **_DESKTOP_CALLS[tool])
        assert out == f"{ERROR_PREFIX}{refusal}"
        assert tripped == []

    def test_a_signed_in_session_reaches_the_driver(
        self, keystone: Path, registered: Any, windows: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _enable(keystone)
        windows(1)
        monkeypatch.setattr(windows_driver.apps_windows, "list_apps", lambda: (FAKE_FILES_APP,))
        registered(WindowsBackend())
        out = _dispatch(TOOL_LIST_APPS)
        assert not out.startswith(ERROR_PREFIX), out
        assert FAKE_FILES_APP.name in out
