"""Whether Windows takes input for this session, and the one route that asks before sending.

``windows_desktop.input_desktop_reachable`` is read through a fake ``user32`` and
``kernel32``: ``platform_compat.IS_WINDOWS`` is flipped, ``ctypes.WinDLL`` hands out the
fakes, and ``ctypes.set_last_error``/``get_last_error`` (Windows only) are replaced by
one fake thread error, so a macOS or Linux shard runs the read a Windows host does.

``WindowsBackend.type_text`` and ``press_key`` write focus before they send, so their
element routes ask first, and a False answer refuses with focus untouched; a focus
refusal past the check asks again, so a session that stopped taking input meanwhile is
named instead of the element. A point refused as not the window's asks too, so the
refusal can name the session rather than another window.
Every other route asks only after Windows accepted none of its input, to name the cause.
"""

from __future__ import annotations

import ast
import contextlib
import ctypes
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use import effect, snapshot_windows, windows_desktop, windows_driver
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    AppRef,
    ClickRequest,
    DragRequest,
    ElementRec,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.clock import ManualClock

#: The handle ``OpenInputDesktop`` returns, and the one ``GetThreadDesktop`` returns.
_INPUT = 0x10
_THREAD = 0x20
_THREAD_ID = 77
#: What a call before the probe left as the thread's last error.
_STALE = 1234
#: ``E_FAIL``, a focus request the provider failed.
_E_FAIL = -2147467259

_APP = AppRef(name="target", pid=99, bundle_id="target.exe", window_id=0x2222)
_REC = ElementRec(index=3, role="Edit", title="Name")


class _Export:
    """One export: runs *run*, and holds the types the read sets on it."""

    def __init__(self, run: Callable[..., Any]) -> None:
        self._run = run
        self.argtypes: Any = None
        self.restype: Any = None

    def __call__(self, *args: Any) -> Any:
        return self._run(*args)


class _Desktops:
    """A Windows host whose input desktop and thread desktop are named here.

    ``input_name`` ``None`` makes ``OpenInputDesktop`` fail, leaving ``open_error``
    as the thread's last error (``None`` leaves the error as it was). A handle in
    ``unreadable`` fails its name read. Every call is journalled in ``calls`` in order,
    every ``CloseDesktop`` in ``closed``, and every library load in ``loads``.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.input_name: "str | None" = "Default"
        self.open_error: "int | None" = 0
        self.own_name = "Default"
        self.thread_desktop = _THREAD
        self.unreadable: set[int] = set()
        self.last_error = _STALE
        self.calls: list[tuple[str, Any]] = []
        self.closed: list[int] = []
        self.loads: list[tuple[str, dict]] = []
        self.user32 = SimpleNamespace(
            OpenInputDesktop=_Export(self._open),
            CloseDesktop=_Export(self._close),
            GetThreadDesktop=_Export(self._thread_desktop),
            GetUserObjectInformationW=_Export(self._read_name),
        )
        self.kernel32 = SimpleNamespace(GetCurrentThreadId=_Export(lambda: _THREAD_ID))
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(ctypes, "WinDLL", self._load, raising=False)
        monkeypatch.setattr(ctypes, "set_last_error", self._set_last_error, raising=False)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: self.last_error, raising=False)

    def _load(self, name: str, **kwargs: Any) -> Any:
        self.loads.append((name, kwargs))
        return {"user32": self.user32, "kernel32": self.kernel32}[name]

    def _set_last_error(self, value: int) -> int:
        self.calls.append(("set_last_error", value))
        previous, self.last_error = self.last_error, value
        return previous

    def _open(self, flags: int, inherit: bool, access: int) -> int:
        self.calls.append(("OpenInputDesktop", (flags, inherit, access)))
        if self.input_name is None:
            if self.open_error is not None:
                self.last_error = self.open_error
            return 0
        return _INPUT

    def _close(self, handle: int) -> int:
        self.closed.append(handle)
        return 1

    def _thread_desktop(self, thread_id: int) -> int:
        self.calls.append(("GetThreadDesktop", thread_id))
        return self.thread_desktop

    def _read_name(self, handle: int, index: int, buffer: Any, size: int, needed: Any) -> int:
        assert index == 2, "the read asked for something other than UOI_NAME"
        if handle in self.unreadable:
            return 0
        buffer.value = self.input_name if handle == _INPUT else self.own_name
        return 1


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> _Desktops:
    return _Desktops(monkeypatch)


class TestTheRead:
    def test_matching_names_read_true(self, host: _Desktops) -> None:
        assert windows_desktop.input_desktop_reachable() is True

    def test_another_desktop_taking_input_reads_false(self, host: _Desktops) -> None:
        """The secure desktop of a sign-in or elevation prompt has its own name."""
        host.input_name = "Winlogon"
        assert windows_desktop.input_desktop_reachable() is False

    def test_access_denied_on_the_open_reads_false(self, host: _Desktops) -> None:
        """Error 5 is what a locked or disconnected session answers."""
        host.input_name, host.open_error = None, 5
        assert windows_desktop.input_desktop_reachable() is False
        assert host.closed == [], "a handle the open never returned was closed"

    def test_another_error_on_the_open_reads_none(self, host: _Desktops) -> None:
        host.input_name, host.open_error = None, 87
        assert windows_desktop.input_desktop_reachable() is None

    def test_a_stale_access_denied_is_never_read_as_the_opens(self, host: _Desktops) -> None:
        """An earlier call left error 5 behind and the open set none of its own: the
        error is cleared before the open, so that 5 is not read as a locked session."""
        host.last_error = 5
        host.input_name, host.open_error = None, None
        assert windows_desktop.input_desktop_reachable() is None

    def test_the_error_is_cleared_just_before_the_open_with_the_least_access(
        self, host: _Desktops
    ) -> None:
        windows_desktop.input_desktop_reachable()
        assert host.calls[:2] == [("set_last_error", 0), ("OpenInputDesktop", (0, False, 1))]
        assert ("GetThreadDesktop", _THREAD_ID) in host.calls

    @pytest.mark.parametrize("handle", [_INPUT, _THREAD], ids=["input", "thread"])
    def test_a_name_that_cannot_be_read_reads_none(self, host: _Desktops, handle: int) -> None:
        host.unreadable.add(handle)
        assert windows_desktop.input_desktop_reachable() is None

    def test_a_thread_without_a_desktop_reads_none(self, host: _Desktops) -> None:
        host.thread_desktop = 0
        assert windows_desktop.input_desktop_reachable() is None

    @pytest.mark.parametrize(
        "setup",
        [
            pytest.param(lambda h: None, id="same-desktop"),
            pytest.param(lambda h: setattr(h, "input_name", "Winlogon"), id="other-desktop"),
            pytest.param(lambda h: h.unreadable.add(_INPUT), id="input-name-unread"),
            pytest.param(lambda h: h.unreadable.add(_THREAD), id="thread-name-unread"),
            pytest.param(lambda h: setattr(h, "thread_desktop", 0), id="no-thread-desktop"),
        ],
    )
    def test_only_the_opened_handle_is_closed(
        self, host: _Desktops, setup: Callable[[_Desktops], None]
    ) -> None:
        """The thread's desktop handle belongs to the thread: closing it would take the
        desktop from every later call on this thread."""
        setup(host)
        windows_desktop.input_desktop_reachable()
        assert host.closed == [_INPUT]

    def test_the_libraries_are_loaded_on_every_call(self, host: _Desktops) -> None:
        windows_desktop.input_desktop_reachable()
        windows_desktop.input_desktop_reachable()
        assert [name for name, _ in host.loads] == ["user32", "kernel32"] * 2
        assert all(kwargs == {"use_last_error": True} for _, kwargs in host.loads)

    def test_a_loader_failure_reads_none(self, host: _Desktops, monkeypatch) -> None:
        def refuse(name: str, **kwargs: Any) -> Any:
            raise OSError("the library could not be loaded")

        monkeypatch.setattr(ctypes, "WinDLL", refuse, raising=False)
        assert windows_desktop.input_desktop_reachable() is None

    def test_off_windows_it_loads_nothing(self, host: _Desktops, monkeypatch) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert windows_desktop.input_desktop_reachable() is None
        assert host.loads == []


class TestTheCauseNamedAfterARefusal:
    @pytest.mark.parametrize(
        ("answer", "reason"),
        [
            (False, windows_desktop.INPUT_DESKTOP_REASON),
            (True, windows_desktop.UIPI_REASON),
            (None, windows_desktop.UIPI_REASON),
        ],
    )
    def test_the_reason_follows_the_answer(
        self, monkeypatch: pytest.MonkeyPatch, answer: "bool | None", reason: str
    ) -> None:
        monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: answer)
        assert windows_desktop.refused_input_reason() == reason


class _Typing:
    """``type_text``'s seams, faked: the probe's answer, and each lookup, focus write and
    ``SendInput`` batch, journalled in ``log`` in order. The real ``send_text`` builds the
    records, and *accepted* is how many of them the fake ``SendInput`` inserts (``None``
    for all of them)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answer: "bool | None" = None
        #: Answers handed out first, one per ask, before ``answer`` is.
        self.answers: "list[bool | None]" = []
        self.accepted: "int | None" = None
        self.focus_hr = ffi.S_OK
        self.held = True
        self.log: list[str] = []

        @contextlib.contextmanager
        def addressed(app: Any, rec: Any, req: Any, *, for_write: bool = False):
            self.log.append("lookup")
            yield object()

        def probe() -> "bool | None":
            self.log.append("probe")
            return self.answers.pop(0) if self.answers else self.answer

        def focus(element: Any) -> int:
            self.log.append("focus")
            return self.focus_hr

        def send(records: Any) -> "tuple[int, int]":
            self.log.append("send")
            return (len(records), 0) if self.accepted is None else (self.accepted, 5)

        monkeypatch.setattr(windows_desktop, "input_desktop_reachable", probe)
        monkeypatch.setattr(snapshot_windows, "addressed", addressed)
        monkeypatch.setattr(ffi, "set_element_focus", focus)
        monkeypatch.setattr(ffi, "element_has_focus", lambda element: self.held)
        ManualClock().install(monkeypatch, effect)  # a focus that is not held is waited for
        monkeypatch.setattr(snapshot_windows, "_secure_for_role", lambda element, role: False)
        monkeypatch.setattr(ffi, "_send", send)
        monkeypatch.setattr(ffi, "dpi_awareness_scope", contextlib.nullcontext)


@pytest.fixture
def typing(monkeypatch: pytest.MonkeyPatch) -> _Typing:
    return _Typing(monkeypatch)


class TestTypeTextAsksFirst:
    def test_a_session_taking_no_input_refuses_before_the_focus_write(
        self, typing: _Typing
    ) -> None:
        typing.answer = False
        result = WindowsBackend().type_text(_APP, _REC, "secret")
        assert result.ok is False
        assert result.text == (
            "no keystrokes were sent and keyboard focus was not moved: "
            f"{windows_desktop.INPUT_DESKTOP_REASON}. Until then, computer_set_value can "
            "still write the field, because it sends no keystrokes"
        )
        assert typing.log == ["probe"], "focus was written or keys sent past the check"
        assert result.took_focus is False

    @pytest.mark.parametrize("answer", [True, None], ids=["reachable", "unreadable"])
    def test_any_other_answer_types_as_before(self, typing: _Typing, answer: "bool | None") -> None:
        typing.answer = answer
        result = WindowsBackend().type_text(_APP, _REC, "hi")
        assert result.ok is True, result.text
        assert typing.log == ["probe", "lookup", "focus", "send"]
        assert result.took_focus is True

    def test_the_focused_element_route_never_asks_before_sending(self, typing: _Typing) -> None:
        """It writes no focus, so there is nothing a check before it would spare."""
        typing.answer = False
        assert WindowsBackend().type_text(_APP, None, "hi").ok is True
        assert typing.log == ["send"]

    @pytest.mark.parametrize(
        ("rec", "answer", "reason"),
        [
            pytest.param(None, False, windows_desktop.INPUT_DESKTOP_REASON, id="locked"),
            pytest.param(_REC, True, windows_desktop.UIPI_REASON, id="reachable"),
            pytest.param(_REC, None, windows_desktop.UIPI_REASON, id="unreadable"),
        ],
    )
    def test_none_accepted_says_nothing_was_typed_and_why(
        self, typing: _Typing, rec: "ElementRec | None", answer: "bool | None", reason: str
    ) -> None:
        typing.answer, typing.accepted = answer, 0
        result = WindowsBackend().type_text(_APP, rec, "hello")
        assert result.ok is False
        assert result.text == (
            "none of the 5 characters were accepted by the system input queue, so nothing "
            f"was typed and no key is held. {reason}"
        )
        assert typing.log[-2:] == ["send", "probe"], "the cause was not read after the send"
        assert "partial" not in result.text

    @pytest.mark.parametrize(
        ("text", "accepted"),
        [
            pytest.param("hello", 1, id="first-key-down"),
            pytest.param("\U0001f600a", 2, id="half-a-surrogate-pair"),
            pytest.param("\U0001f600a", 3, id="a-surrogate-pair-without-its-last-up"),
        ],
    )
    def test_a_record_that_went_out_is_a_partial_value_at_zero_characters(
        self, typing: _Typing, text: str, accepted: int
    ) -> None:
        """No whole character went out, but a key-down did, and Windows turns a key-down
        alone into a typed character, so the field may hold part of the text."""
        typing.accepted = accepted
        result = WindowsBackend().type_text(_APP, _REC, text)
        assert result.ok is False
        assert result.text == (
            f"only 0 of {len(text)} characters were accepted by the system input queue; the "
            "field may hold a partial value"
        )
        assert "nothing was typed" not in result.text
        assert typing.log == ["probe", "lookup", "focus", "send"], "the cause was read"


class TestPressKeyAsksFirst:
    """``press_key``'s element route writes focus before it sends, as ``type_text``'s
    does, and while the session was locked, disconnected or behind a secure prompt it
    waited about 2 s and then blamed the element for not taking focus."""

    def test_a_session_taking_no_input_refuses_before_the_focus_write(
        self, typing: _Typing
    ) -> None:
        typing.answer = False
        result = WindowsBackend().press_key(_APP, _REC, "escape")
        assert result.ok is False
        assert result.text == (
            "no keystrokes were sent and keyboard focus was not moved: "
            f"{windows_desktop.INPUT_DESKTOP_REASON}"
        )
        assert typing.log == ["probe"], "focus was written or keys sent past the check"
        assert result.took_focus is False

    @pytest.mark.parametrize("answer", [True, None], ids=["reachable", "unreadable"])
    def test_any_other_answer_sends_as_before(self, typing: _Typing, answer: "bool | None") -> None:
        typing.answer = answer
        result = WindowsBackend().press_key(_APP, _REC, "b")
        assert result.ok is True, result.text
        assert typing.log == ["probe", "lookup", "focus", "send", "send"]
        assert result.took_focus is True

    def test_the_focused_element_route_never_asks_before_sending(self, typing: _Typing) -> None:
        typing.answer = False
        assert WindowsBackend().press_key(_APP, None, "b").ok is True
        assert typing.log == ["send", "send"]


class TestAFocusRefusalNamesASessionThatStoppedTakingInput:
    """The session was taking input at the check and is not by the time focus failed: the
    refusal names the session, not the element, because the element is not the cause."""

    @pytest.mark.parametrize(
        ("verb", "focus_hr", "held", "took_focus"),
        [
            pytest.param("type_text", ffi.S_OK, False, None, id="type-not-held"),
            pytest.param("type_text", _E_FAIL, True, False, id="type-request-failed"),
            pytest.param("press_key", ffi.S_OK, False, None, id="key-not-held"),
            pytest.param("press_key", _E_FAIL, True, False, id="key-request-failed"),
        ],
    )
    def test_the_cause_is_the_session(
        self,
        typing: _Typing,
        verb: str,
        focus_hr: int,
        held: bool,
        took_focus: "bool | None",
    ) -> None:
        typing.answers, typing.focus_hr, typing.held = [True, False], focus_hr, held
        result = getattr(WindowsBackend(), verb)(_APP, _REC, "b")
        assert result.ok is False
        assert result.text == (f"no keystrokes were sent: {windows_desktop.INPUT_DESKTOP_REASON}")
        assert typing.log == ["probe", "lookup", "focus", "probe"]
        assert result.took_focus is took_focus

    @pytest.mark.parametrize("answer", [True, None], ids=["reachable", "unreadable"])
    @pytest.mark.parametrize(
        ("focus_hr", "held", "starts"),
        [
            pytest.param(ffi.S_OK, False, "element 3 in target.exe did not take", id="not-held"),
            pytest.param(_E_FAIL, True, "could not move keyboard focus to element 3", id="failed"),
        ],
    )
    def test_a_session_still_taking_input_keeps_the_focus_refusal(
        self, typing: _Typing, answer: "bool | None", focus_hr: int, held: bool, starts: str
    ) -> None:
        typing.answer, typing.focus_hr, typing.held = answer, focus_hr, held
        result = WindowsBackend().press_key(_APP, _REC, "b")
        assert result.ok is False
        assert result.text.startswith(starts), result.text
        assert typing.log == ["probe", "lookup", "focus", "probe"]


class _Pointing:
    """The pointer routes' seams, faked: whether the point is the window's, the probe's
    answer, the window's live frame and the virtual screen, and a tripwire on every
    ``SendInput`` batch and hit test. The defaults put (473, 356) inside both."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.owned = False
        self.answer: "bool | None" = None
        self.frame: "tuple[float, float, float, float] | None | Exception" = (
            0.0,
            0.0,
            800.0,
            600.0,
        )
        self.screen: "tuple[int, int, int, int] | Exception" = (0, 0, 800, 600)
        self.log: list[str] = []
        pointing = self

        def bounds(app: Any) -> "tuple[float, float, float, float] | None":
            self.log.append("frame")
            if isinstance(self.frame, Exception):
                raise self.frame
            return self.frame

        def screen() -> "tuple[int, int, int, int]":
            self.log.append("screen")
            if isinstance(self.screen, Exception):
                raise self.screen
            return self.screen

        @contextlib.contextmanager
        def scope() -> Any:
            pointing.log.append("scope")
            yield

        def owns(app: Any, x: float, y: float) -> bool:
            self.log.append("owns")
            return self.owned

        def probe() -> "bool | None":
            self.log.append("probe")
            return self.answer

        def send(records: Any) -> "tuple[int, int]":
            self.log.append("send")
            return len(records), 0

        def hit(*args: Any, **kwargs: Any) -> Any:
            self.log.append("hit")
            return "no hit"

        monkeypatch.setattr(windows_driver.apps_windows, "hwnd_owns_point", owns)
        monkeypatch.setattr(
            windows_driver.apps_windows, "point_in_owned_popup", lambda app, x, y: False
        )
        monkeypatch.setattr(windows_desktop, "input_desktop_reachable", probe)
        monkeypatch.setattr(ffi, "_send", send)
        monkeypatch.setattr(windows_driver.apps_windows, "window_bounds", bounds)
        monkeypatch.setattr(ffi, "_virtual_screen", screen)
        monkeypatch.setattr(ffi, "dpi_awareness_scope", scope)
        monkeypatch.setattr(windows_driver.point_hit_windows, "hit", hit)

    def refusal_log(self) -> "list[str]":
        """The log without the DPI scopes the routes open around their own reads."""
        return [entry for entry in self.log if entry != "scope"]


@pytest.fixture
def pointing(monkeypatch: pytest.MonkeyPatch) -> _Pointing:
    return _Pointing(monkeypatch)


def _point_target() -> str:
    answer = WindowsBackend().point_target(_APP, (473.0, 356.0), origin=(0.0, 0.0, 800.0, 600.0))
    assert isinstance(answer, str)
    return answer


#: Every refusal ``hwnd_owns_point`` decides: a coordinate ``auto`` click as it is resolved
#: and as it is pressed, and a ``global`` click and drag.
_POINT_ROUTES = [
    pytest.param(_point_target, id="auto-point-resolve"),
    pytest.param(
        lambda: WindowsBackend()
        .click(
            _APP,
            ElementRec(index=4, role="ListItem", title="file001"),
            ClickRequest(
                method=CLICK_METHOD_ACCESSIBILITY,
                requested_method=CLICK_METHOD_AUTO,
                resolved_from=(473.0, 356.0),
            ),
        )
        .text,
        id="auto-point-press",
    ),
    pytest.param(
        lambda: WindowsBackend()
        .click(_APP, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=(473.0, 356.0)))
        .text,
        id="global-click",
    ),
    pytest.param(
        lambda: WindowsBackend()
        .drag(
            _APP,
            DragRequest(start=(473.0, 356.0), end=(533.0, 356.0), method=CLICK_METHOD_GLOBAL),
        )
        .text,
        id="global-drag",
    ),
]


_SESSION_TEXT = (
    "nothing was sent to the point (473, 356) in target.exe: "
    f"{windows_desktop.INPUT_DESKTOP_REASON}. Until then, a control addressed by "
    "element_index can still be pressed, because that sends no pointer input"
)
_NOT_OWNED = "the point (473, 356) is not owned by target.exe's own window"


class TestAPointRefusalNamesASessionTakingNoInput:
    """While the session is locked, disconnected or behind a secure prompt, a point inside
    the window can read as not this window's. Bringing the window to the front cannot help
    then, so the refusal names the session instead, but only for a point the window could
    own: inside its live frame and on the virtual screen. A point off either keeps the
    ownership text: points off both were refused as not owned in each session state
    measured, so the session text would have sent the model to a recovery that never
    came. Asked only once the point was refused: a point that is the window's goes on to
    send, and names a cause only if Windows refuses."""

    @pytest.mark.parametrize("route", _POINT_ROUTES)
    def test_the_cause_is_the_session(self, pointing: _Pointing, route: Callable[[], str]) -> None:
        pointing.answer = False
        text = route()
        assert text == _SESSION_TEXT
        assert "bring the window to the front" not in text
        assert pointing.refusal_log() == [
            "owns",
            "probe",
            "frame",
            "screen",
        ], "something past the refusal ran"

    @pytest.mark.parametrize("route", _POINT_ROUTES)
    def test_the_screen_is_read_in_a_dpi_scope(
        self, pointing: _Pointing, route: Callable[[], str]
    ) -> None:
        """``_press_point`` asks after leaving its own scope, so the read opens one."""
        pointing.answer = False
        route()
        assert pointing.log[pointing.log.index("screen") - 1] == "scope"

    @pytest.mark.parametrize(
        ("frame", "screen"),
        [
            pytest.param((0.0, 0.0, 400.0, 300.0), (0, 0, 800, 600), id="off-the-frame"),
            pytest.param((-9.0, -9.0, 818.0, 618.0), (0, 0, 400, 300), id="in-frame-off-screen"),
            pytest.param((500.0, 0.0, 300.0, 600.0), (0, 0, 400, 300), id="off-both"),
            pytest.param((0.0, 0.0, 473.0, 600.0), (0, 0, 800, 600), id="on-the-frame-edge"),
            pytest.param((0.0, 0.0, 800.0, 600.0), (0, 0, 473, 600), id="on-the-screen-edge"),
            pytest.param((0.0, 0.0, 800.0, 600.0), (0, 0, 0, 0), id="no-screen"),
        ],
    )
    @pytest.mark.parametrize("route", _POINT_ROUTES)
    def test_a_point_the_window_could_not_own_stays_not_owned(
        self,
        pointing: _Pointing,
        route: Callable[[], str],
        frame: "tuple[float, float, float, float]",
        screen: "tuple[int, int, int, int]",
    ) -> None:
        """Measured: (881, 175) and (881, 263) on an 800x600 screen, off both the frame
        and the screen, were refused as not owned unlocked and after an unlock, so naming
        the session for them promised a recovery that failed."""
        pointing.answer, pointing.frame, pointing.screen = False, frame, screen
        assert route().startswith(_NOT_OWNED)

    @pytest.mark.parametrize(
        ("frame", "screen"),
        [
            pytest.param(None, (0, 0, 800, 600), id="no-frame"),
            pytest.param(OSError("GetWindowRect"), (0, 0, 800, 600), id="frame-raises"),
            pytest.param((0.0, 0.0, 800.0, 600.0), OSError("metrics"), id="screen-raises"),
        ],
    )
    @pytest.mark.parametrize("route", _POINT_ROUTES)
    def test_a_failed_read_gives_the_ownership_refusal_and_never_raises(
        self,
        pointing: _Pointing,
        route: Callable[[], str],
        frame: Any,
        screen: Any,
    ) -> None:
        pointing.answer, pointing.frame, pointing.screen = False, frame, screen
        assert route().startswith(_NOT_OWNED)

    def test_a_maximized_window_counts_only_its_on_screen_part(self, pointing: _Pointing) -> None:
        """A maximized window's frame starts at (-9, -9) and runs past the screen: a point
        on the screen inside it gets the session text."""
        pointing.answer, pointing.frame = False, (-9.0, -9.0, 818.0, 618.0)
        assert _point_target() == _SESSION_TEXT

    @pytest.mark.parametrize("answer", [True, None], ids=["reachable", "unreadable"])
    @pytest.mark.parametrize("route", _POINT_ROUTES)
    def test_a_session_taking_input_keeps_the_ownership_refusal(
        self, pointing: _Pointing, route: Callable[[], str], answer: "bool | None"
    ) -> None:
        """No frame or screen is read unless the probe already said False."""
        pointing.answer = answer
        text = route()
        assert text.startswith(_NOT_OWNED)
        assert pointing.refusal_log() == ["owns", "probe"]

    def test_a_point_the_window_owns_is_sent_without_asking(self, pointing: _Pointing) -> None:
        pointing.owned, pointing.answer = True, False
        result = WindowsBackend().click(
            _APP, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=(473.0, 356.0))
        )
        assert result.ok is True, result.text
        assert "probe" not in pointing.log


class TestNoOtherSendAsksBeforeSending:
    @pytest.mark.parametrize(
        "gesture",
        [
            pytest.param(
                lambda: ffi.post_mouse_click(5.0, 5.0, button="left", count=1), id="click"
            ),
            pytest.param(
                lambda: ffi.post_mouse_drag((1.0, 1.0), (9.0, 9.0), button="left"), id="drag"
            ),
            pytest.param(lambda: ffi.send_key_chord("a", ("ctrl",)), id="chord"),
            pytest.param(lambda: ffi.send_text("hi"), id="text"),
        ],
    )
    def test_a_gesture_windows_accepts_never_asks(
        self, monkeypatch: pytest.MonkeyPatch, gesture: Callable[[], Any]
    ) -> None:
        asked: list[int] = []
        monkeypatch.setattr(
            windows_desktop, "input_desktop_reachable", lambda: asked.append(1) or False
        )
        monkeypatch.setattr(ffi, "_virtual_screen", lambda: (0, 0, 1920, 1200))
        monkeypatch.setattr(ffi, "_send", lambda records: (len(records), 0))
        gesture()
        assert asked == []

    def test_only_the_focus_write_and_the_refusals_ask(self) -> None:
        """Matched by AST call, so a docstring naming the probe does not count. Every
        ``SendInput`` route asks through ``refused_input_reason``, after Windows refused
        it. The direct readers outside that are the focus write (``_focus`` before it,
        ``_unless_input_lost`` after a focus refusal), a point already refused as not
        the window's (``_point_refusal``), and the owner's live stream, which sends
        nothing and asks before it reads the window (``live_capture_windows.live_frame``)."""
        package = Path(inspect.getfile(windows_driver)).parent
        callers: dict[str, set[str]] = {}
        for path in sorted(package.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            # Module functions and methods; a nested function counts as its owner's.
            owners = [node for node in tree.body if isinstance(node, ast.ClassDef)]
            scopes = [
                node
                for node in [*tree.body, *(n for c in owners for n in c.body)]
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            for scope in scopes:
                for node in ast.walk(scope):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        name = node.func.attr
                    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                        name = node.func.id
                    else:
                        continue
                    if name in {"input_desktop_reachable", "refused_input_reason"}:
                        callers.setdefault(name, set()).add(f"{path.stem}.{scope.name}")
        assert callers == {
            "input_desktop_reachable": {
                "live_capture_windows.live_frame",
                "windows_desktop.refused_input_reason",
                "windows_driver._focus",
                "windows_driver._point_refusal",
                "windows_driver._unless_input_lost",
            },
            "refused_input_reason": {"windows_ffi._nothing_sent", "windows_ffi.send_text"},
        }
