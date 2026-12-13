"""A macOS click-ladder action that runs out its messaging timeout may have landed.

``MacOSBackend``'s accessibility click sends each ladder action (the press rungs
``AXPress``, ``AXConfirm`` and ``AXOpen``, the blind primary press, ``AXShowMenu`` for a
right click, and the enclosing-control press) through ``macos_ffi.ax_perform_bounded``,
which sets ``AX_MESSAGING_TIMEOUT_SECS`` on the pressed element first and classifies the
answer with ``macos_ffi.ax_timed_out``: ``-25204`` after at least half that timeout.

* A timed-out action ends the ladder with an ok result whose Effect reports
  ``timed_out``: no later rung, no enclosing control and no pointer event is sent.
* A ``-25204`` that came back sooner, and every other error however long it took, keep
  the failure the click returned before.
* A focus write that times out before typing still refuses, so nothing is typed blind.

The slow answers run on a manual clock installed on ``macos_ffi`` (the facade, since
``time`` is a name the facade and ``macos_ffi_ax`` both bind), advanced by the fake
``AXUIElementPerformAction`` itself. All of it runs through the fake frameworks on every
host.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _frame,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import effect, macos_driver, macos_ffi, snapshot_macos
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    ERR_ACTION_FAILED,
    ERROR_PREFIX,
    MOUSE_BUTTON_RIGHT,
    READBACK_TIMED_OUT,
    ClickRequest,
    DriverResult,
    EffectFact,
    ElementRec,
)
from kiro_crew.testing.clock import ManualClock

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see the helpers module).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_LEFT = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
_RIGHT = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_RIGHT)
_PRESS_LADDER = ("AXPress", "AXConfirm", "AXOpen")
_TIMED_OUT = EffectFact(readback=READBACK_TIMED_OUT, same_handle=False)
#: The CoreGraphics calls a pointer route would make: none may follow a timed-out press.
_POINTER_CALLS = ("CGEventPostToPid", "CGEventPost", "CGWarpMouseCursorPosition")
#: Words that would say in the driver's text what the Effect line says. Not the bare stem
#: "confirm": the ``AXConfirm`` rung names itself.
_ECHOES = (*effect.VALUES, *effect.REASONS, "did not answer", "may have landed", "refreshed")
_GUIDE = Path(macos_driver.__file__).resolve().parents[1] / "docs" / "computer-use.md"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """The clock ``ax_perform_bounded`` times each action on."""
    clock = ManualClock()
    clock.install(monkeypatch, macos_ffi)
    return clock


def _answer(
    fakes: _Fakes,
    clock: ManualClock,
    action: str,
    *,
    after: float,
    code: int = macos_ffi.AX_ERR_CANNOT_COMPLETE,
    handle: "int | None" = None,
) -> None:
    """Make *action* (on *handle* only, when given) answer *code* *after* seconds.

    Wraps whatever the fake answers already, so several answers compose.
    """
    staged = fakes.ax.AXUIElementPerformAction._fn

    def perform(elem, name_ref):
        rc = staged(elem, name_ref)
        if fakes.heap.payload(name_ref) != action:
            return rc
        if handle is not None and fakes.heap.identity(elem) != handle:
            return rc
        clock.advance(after)
        return code

    fakes.ax.AXUIElementPerformAction._fn = perform


@dataclass(frozen=True)
class _Staged:
    """One click, staged: its record and request, and where its slow answer goes."""

    rec: ElementRec
    request: ClickRequest
    #: The action that answers slowly, and the handle it answers on.
    action: str
    handle: int
    #: Every ``(handle, action)`` the click sends when that answer times out.
    sent: tuple[tuple[int, str], ...]
    #: The driver's text for the timed-out action.
    text: str


def _refuse(fakes: _Fakes, handle: int, verbs: "tuple[str, ...]") -> None:
    for verb in verbs:
        fakes.ax.perform_results[(handle, verb)] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED


def _button(fakes: _Fakes, actions: "tuple[str, ...]") -> "tuple[ElementRec, int]":
    handle = fakes.new_element()
    _stage_window(
        fakes,
        children=[
            {"handle": handle, "role": "AXButton", "title": "Show alert", "actions": list(actions)}
        ],
    )
    rec = next(
        r for r in snapshot_macos.build_snapshot(_APP, _req()).elements if r.role == "AXButton"
    )
    return rec, handle


def _press_rung(verb: str) -> "Callable[[_Fakes], _Staged]":
    """The press ladder reaching *verb*: every rung before it refuses as unsupported."""

    def stage(fakes: _Fakes) -> _Staged:
        rec, handle = _button(fakes, _PRESS_LADDER)
        before = _PRESS_LADDER[: _PRESS_LADDER.index(verb)]
        _refuse(fakes, handle, before)
        sent = tuple((handle, v) for v in (*before, verb))
        return _Staged(rec, _LEFT, verb, handle, sent, f"sent {verb} to element {rec.index}")

    return stage


def _blind_press(fakes: _Fakes) -> _Staged:
    """An element that advertises no ladder verb, so the primary press goes out blind."""
    rec, handle = _button(fakes, ("AXSomethingElse",))
    return _Staged(
        rec,
        _LEFT,
        "AXPress",
        handle,
        ((handle, "AXPress"),),
        f"sent AXPress to element {rec.index}",
    )


def _show_menu(fakes: _Fakes) -> _Staged:
    rec, handle = _button(fakes, ("AXPress", "AXShowMenu"))
    return _Staged(
        rec,
        _RIGHT,
        "AXShowMenu",
        handle,
        ((handle, "AXShowMenu"),),
        f"sent AXShowMenu to element {rec.index}",
    )


def _text_in_wrappers(fakes: _Fakes, hops: int) -> "tuple[ElementRec, int, list[int]]":
    """A web-style text node that refuses every verb, inside *hops* pressable wrappers."""
    window = _stage_window(
        fakes,
        bounds=(0.0, 0.0, 800.0, 600.0),
        children=[
            {"role": "AXStaticText", "title": "Row label", "frame": (10.0, 10.0, 100.0, 20.0)}
        ],
    )
    node = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])[0]
    _refuse(fakes, node, _PRESS_LADDER)
    current, wrappers = node, []
    for _ in range(hops):
        wrapper = fakes.new_element()
        fakes.ax.attrs[(wrapper, "AXRole")] = fakes.new_string("AXGroup")
        _frame(fakes, wrapper, 10.0, 10.0, 200.0, 20.0)
        fakes.ax.attrs[(current, "AXParent")] = wrapper
        current = wrapper
        wrappers.append(wrapper)
    rec = next(
        r for r in snapshot_macos.build_snapshot(_APP, _req()).elements if r.role == "AXStaticText"
    )
    return rec, node, wrappers


def _ancestor_press(fakes: _Fakes) -> _Staged:
    """The last rung: the nearest wrapper's press runs out, and the next one is never sent."""
    rec, node, wrappers = _text_in_wrappers(fakes, hops=2)
    # Nothing is advertised, so the loop sends every verb and the primary goes out blind.
    sent = (*((node, v) for v in _PRESS_LADDER), (node, "AXPress"), (wrappers[0], "AXPress"))
    text = (
        f"element {rec.index} could not be activated directly, so AXPress was sent to its "
        "enclosing control instead"
    )
    return _Staged(rec, _LEFT, "AXPress", wrappers[0], sent, text)


#: Every kind of ladder action, by name.
_RUNGS: "dict[str, Callable[[_Fakes], _Staged]]" = {
    "AXPress": _press_rung("AXPress"),
    "AXConfirm": _press_rung("AXConfirm"),
    "AXOpen": _press_rung("AXOpen"),
    "the blind AXPress": _blind_press,
    "AXShowMenu": _show_menu,
    "the enclosing control": _ancestor_press,
}


def _sent(fakes: _Fakes) -> "list[tuple[int, str]]":
    return [tuple(args) for (name, args) in fakes.ax.calls if name == "AXUIElementPerformAction"]


def _pointer_calls(fakes: _Fakes) -> list[str]:
    return [name for (name, _args) in fakes.cg.calls if name in _POINTER_CALLS]


def _click_timing_out(
    name: str, fakes: _Fakes, clock: ManualClock
) -> "tuple[_Staged, DriverResult]":
    staged = _RUNGS[name](fakes)
    _answer(
        fakes,
        clock,
        staged.action,
        after=macos_ffi.AX_MESSAGING_TIMEOUT_SECS,
        handle=staged.handle,
    )
    return staged, macos_driver.MacOSBackend().click(_APP, staged.rec, staged.request)


class TestATimedOutActionEndsTheLadder:
    """The app got the action and did not answer: ok, unconfirmed, and nothing more."""

    @pytest.mark.parametrize("name", sorted(_RUNGS))
    def test_it_is_ok_and_reports_timed_out(self, name: str, fakes: _Fakes, clock: ManualClock):
        staged, result = _click_timing_out(name, fakes, clock)
        assert result.ok is True, result.text
        assert result.text == staged.text
        assert result.effect == _TIMED_OUT
        assert effect.resolve(result.effect) == (effect.COULD_NOT_CONFIRM, effect.REASON_TIMED_OUT)

    @pytest.mark.parametrize("name", sorted(_RUNGS))
    def test_no_later_rung_and_no_pointer_route_runs(
        self, name: str, fakes: _Fakes, clock: ManualClock
    ):
        staged, _ = _click_timing_out(name, fakes, clock)
        assert _sent(fakes) == list(staged.sent)
        assert _pointer_calls(fakes) == []

    def test_a_press_on_the_element_never_reaches_its_wrapper(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """The element's own press may have landed, so its pressable wrapper is not tried."""
        rec, node, wrappers = _text_in_wrappers(fakes, hops=1)
        fakes.ax.perform_results.pop((node, "AXPress"))
        _answer(fakes, clock, "AXPress", after=macos_ffi.AX_MESSAGING_TIMEOUT_SECS, handle=node)
        result = macos_driver.MacOSBackend().click(_APP, rec, _LEFT)
        assert result.effect == _TIMED_OUT
        assert _sent(fakes) == [(node, "AXPress")]

    @pytest.mark.parametrize("name", sorted(_RUNGS))
    def test_each_action_goes_out_under_its_element_s_own_timeout(
        self, name: str, fakes: _Fakes, clock: ManualClock
    ):
        """The call right before every action sets the 2 s timeout on that same element."""
        _click_timing_out(name, fakes, clock)
        calls = fakes.ax.calls
        actions = [i for i, (n, _a) in enumerate(calls) if n == "AXUIElementPerformAction"]
        assert actions
        for at in actions:
            setter, args = calls[at - 1]
            assert setter == "AXUIElementSetMessagingTimeout"
            addr, seconds = args
            assert fakes.heap.identity(addr) == calls[at][1][0]
            assert seconds == pytest.approx(macos_ffi.AX_MESSAGING_TIMEOUT_SECS)

    def test_the_classifier_s_threshold_counts_as_timed_out(
        self, fakes: _Fakes, clock: ManualClock
    ):
        rec, handle = _button(fakes, _PRESS_LADDER)
        _answer(fakes, clock, "AXPress", after=macos_ffi.AX_TIMED_OUT_AFTER_SECS, handle=handle)
        result = macos_driver.MacOSBackend().click(_APP, rec, _LEFT)
        assert result.effect == _TIMED_OUT


class TestEveryOtherAnswerFailsAsBefore:
    """A fast ``-25204`` is the app refusing, and a slow other code is still that code."""

    @pytest.mark.parametrize(
        "name", ["AXPress", "AXConfirm", "AXOpen", "the blind AXPress", "AXShowMenu"]
    )
    def test_a_fast_cannot_complete_fails(self, name: str, fakes: _Fakes, clock: ManualClock):
        staged = _RUNGS[name](fakes)
        fast = macos_ffi.AX_TIMED_OUT_AFTER_SECS / 2
        _answer(fakes, clock, staged.action, after=fast, handle=staged.handle)
        result = macos_driver.MacOSBackend().click(_APP, staged.rec, staged.request)
        assert result.ok is False
        assert result.effect is None
        assert result.text == ERR_ACTION_FAILED.format(
            action=staged.action,
            index=staged.rec.index,
            app=_APP.bundle_id,
            detail=f"accessibility error {macos_ffi.AX_ERR_CANNOT_COMPLETE}",
        )
        assert _sent(fakes) == list(staged.sent)

    def test_a_fast_cannot_complete_on_the_wrapper_fails(self, fakes: _Fakes, clock: ManualClock):
        """The wrapper did not take the press, so the click fails on the element's own code."""
        rec, _node, wrappers = _text_in_wrappers(fakes, hops=1)
        fast = macos_ffi.AX_TIMED_OUT_AFTER_SECS / 2
        _answer(fakes, clock, "AXPress", after=fast, handle=wrappers[0])
        result = macos_driver.MacOSBackend().click(_APP, rec, _LEFT)
        assert result.ok is False
        assert result.effect is None
        assert "element advertises no AXPress action and none succeeded" in result.text

    def test_a_fast_cannot_complete_on_a_wrapper_climbs_to_the_next(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """The nearest wrapper refused the press at once, so the next one up still gets it."""
        rec, _node, wrappers = _text_in_wrappers(fakes, hops=2)
        fast = macos_ffi.AX_TIMED_OUT_AFTER_SECS / 2
        _answer(fakes, clock, "AXPress", after=fast, handle=wrappers[0])
        result = macos_driver.MacOSBackend().click(_APP, rec, _LEFT)
        assert result.ok is True, result.text
        assert result.effect is None
        assert result.text == macos_driver._ancestor_pressed_text(rec.index)
        assert _sent(fakes)[-2:] == [(wrappers[0], "AXPress"), (wrappers[1], "AXPress")]

    def test_a_slow_answer_with_another_code_fails(self, fakes: _Fakes, clock: ManualClock):
        failure = -25200
        rec, handle = _button(fakes, _PRESS_LADDER)
        _answer(
            fakes,
            clock,
            "AXPress",
            after=macos_ffi.AX_MESSAGING_TIMEOUT_SECS,
            code=failure,
            handle=handle,
        )
        result = macos_driver.MacOSBackend().click(_APP, rec, _LEFT)
        assert result.ok is False
        assert result.effect is None
        assert f"accessibility error {failure}" in result.text
        assert _sent(fakes) == [(handle, "AXPress")]


class TestTheClassifier:
    """One rule, on the code and the time together, and nothing sent to no element."""

    @pytest.mark.parametrize(
        ("err", "share", "timed_out"),
        [
            (macos_ffi.AX_ERR_CANNOT_COMPLETE, 1.0, True),
            (macos_ffi.AX_ERR_CANNOT_COMPLETE, 0.99, False),
            (macos_ffi.AX_ERR_CANNOT_COMPLETE, 0.0, False),
            (macos_ffi.AX_ERR_SUCCESS, 4.0, False),
            (macos_ffi.AX_ERR_ACTION_UNSUPPORTED, 4.0, False),
            (-25200, 4.0, False),
        ],
    )
    def test_it_reads_the_code_and_the_time(self, err: int, share: float, timed_out: bool):
        elapsed = macos_ffi.AX_TIMED_OUT_AFTER_SECS * share
        assert macos_ffi.ax_timed_out(err, elapsed) is timed_out

    def test_the_threshold_is_half_the_messaging_timeout(self):
        assert macos_ffi.AX_TIMED_OUT_AFTER_SECS == macos_ffi.AX_MESSAGING_TIMEOUT_SECS / 2

    def test_no_element_sends_nothing_and_never_times_out(self, fakes: _Fakes):
        assert macos_ffi.ax_perform_bounded(None, "AXPress") == (
            macos_ffi.AX_ERR_CANNOT_COMPLETE,
            False,
        )
        assert not fakes.calls_named(fakes.ax, "AXUIElementSetMessagingTimeout")
        assert not fakes.calls_named(fakes.ax, "AXUIElementPerformAction")


class TestAFocusWriteThatTimesOutStillRefuses:
    """Typing never follows a focus write the app did not answer: nothing goes blind."""

    @staticmethod
    def _field(fakes: _Fakes, clock: ManualClock) -> ElementRec:
        handle = fakes.new_element()
        _stage_window(fakes, children=[{"handle": handle, "role": "AXTextField", "title": "Name"}])
        staged = fakes.ax.AXUIElementSetAttributeValue._fn

        def set_attr(elem, key, value):
            rc = staged(elem, key, value)
            if fakes.heap.identity(elem) != handle or fakes.heap.payload(key) != "AXFocused":
                return rc
            clock.advance(macos_ffi.AX_MESSAGING_TIMEOUT_SECS)
            return macos_ffi.AX_ERR_CANNOT_COMPLETE

        fakes.ax.AXUIElementSetAttributeValue._fn = set_attr
        return next(
            r
            for r in snapshot_macos.build_snapshot(_APP, _req()).elements
            if r.role == "AXTextField"
        )

    @pytest.mark.parametrize("verb", ["type_text", "press_key"])
    def test_the_keystrokes_are_not_sent(self, verb: str, fakes: _Fakes, clock: ManualClock):
        rec = self._field(fakes, clock)
        backend = macos_driver.MacOSBackend()
        if verb == "type_text":
            result = backend.type_text(_APP, rec, "hello")
        else:
            result = backend.press_key(_APP, rec, "return")
        assert result.ok is False
        assert result.effect is None
        assert result.text == macos_driver._REASON_FOCUS_FAILED.format(
            index=rec.index, app=_APP.bundle_id, code=macos_ffi.AX_ERR_CANNOT_COMPLETE
        )
        assert not fakes.calls_named(fakes.cg, "CGEventPostToPid")


class TestWhatTheModelReads:
    """The service's text: what was sent, then the one Effect line, and no ``Error:``."""

    @pytest.mark.parametrize("name", sorted(_RUNGS))
    def test_one_effect_line_and_no_error(self, name: str, fakes: _Fakes, clock: ManualClock):
        staged = _RUNGS[name](fakes)
        _answer(
            fakes,
            clock,
            staged.action,
            after=macos_ffi.AX_MESSAGING_TIMEOUT_SECS,
            handle=staged.handle,
        )
        service = ComputerUseService(backend=macos_driver.MacOSBackend(), idx=SnapshotIndex())
        text = service.click(_APP, staged.rec, staged.request, session_key=None)
        assert not text.startswith(ERROR_PREFIX)
        detail, last = text.split("\n")
        assert detail == staged.text
        assert last == effect.line(_TIMED_OUT)

    @pytest.mark.parametrize("name", sorted(_RUNGS))
    def test_the_driver_text_says_nothing_the_effect_line_says(
        self, name: str, fakes: _Fakes, clock: ManualClock
    ):
        _, result = _click_timing_out(name, fakes, clock)
        folded = result.text.casefold()
        assert [echo for echo in _ECHOES if echo.casefold() in folded] == []

    def test_the_guide_states_the_code_s_timeout(self):
        guide = _GUIDE.read_text(encoding="utf-8")
        assert f"about {macos_ffi.AX_MESSAGING_TIMEOUT_SECS:g} seconds" in guide
