"""The Linux driver's input guards: grabs, the addressed window, focus that moved,
secure fields under a click, and points X cannot address.

Each test drives the real :class:`LinuxBackend` through the same fakes as
``test_computer_use_linux_driver.py`` (its :class:`Desk`), so what is asserted is
what reached the fake X server and the fake AT-SPI bus.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from computer_use_x11_fake import DEFAULT_XTEST_OPCODE, FakeDisplay, FakeRequest
from test_computer_use_linux_driver import (
    CALC,
    CALC_PID,
    CONSOLE,
    ENTRY,
    FIXTURE,
    FRAME,
    NO_IMAGE,
    PASSWORD,
    Desk,
    add_fixture,
    calc_objects,
    key_events,
    make_desk,
    password_field,
)

from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import effect, launch_linux
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use import served_call, x11_input
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.linux_session import X11Session
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_GLOBAL,
    ERR_CLICKS_SENT,
    ERR_PARTLY_SENT,
    ERR_POINT_NOT_OWNED,
    NEXT_CLICK_SETTLE_SECS,
    NOTE_FOCUS_MAY_HAVE_MOVED,
    NOTE_FOCUS_TAKEN,
    REFUSAL_SECURE_TARGET,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DragRequest,
)

LABEL = "gnome-calculator"


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    world = Desk(tmp_path)
    yield world
    world.close()


def _click(desk: Desk, rec: Any, **kwargs: Any) -> Any:
    return desk.backend.click(desk.app, rec, ClickRequest(**kwargs))


def _failing_next(desk: Desk, opcode: int, code: int) -> None:
    """Make the next X session answer *opcode* with error *code*."""
    opened = desk._open_session

    def failing(env: Any, **kwargs: Any) -> X11Session:
        sess = opened(env, **kwargs)
        desk.servers[-1].fail_next(opcode, code)
        return sess

    desk.backend._open_session = failing  # type: ignore[method-assign]


def _handled_by(desk: Desk, opcode: int, handler: Any) -> None:
    """Make every later X session answer *opcode* with *handler*."""
    opened = desk._open_session

    def handled(env: Any, **kwargs: Any) -> X11Session:
        sess = opened(env, **kwargs)
        desk.servers[-1].on(opcode, handler)
        return sess

    desk.backend._open_session = handled  # type: ignore[method-assign]


# ---------------------------------------------------------------------------
# Grabs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [xw.GRAB_ALREADY_GRABBED, xw.GRAB_FROZEN])
def test_keys_are_refused_while_another_client_holds_the_keyboard(desk: Desk, status: int) -> None:
    desk.display.keyboard_grab_status = status
    rec = desk.rec("Console")
    for result in (
        desk.backend.type_text(desk.app, rec, "ab"),
        desk.backend.press_key(desk.app, rec, "return"),
    ):
        assert not result.ok
        assert result.text == x11_input.ERR_KEYBOARD_GRABBED.format(app=LABEL)
        # Refused before the window was asked to take focus, so none is reported.
        assert result.took_focus is False
    assert key_events(desk.display) == []
    assert desk.requests(xw.OP_SET_INPUT_FOCUS) == 0
    desk.assert_x_closed()


def test_a_free_keyboard_is_let_go_before_the_keys_are_sent(desk: Desk) -> None:
    rec = desk.rec("Console")
    assert desk.backend.press_key(desk.app, rec, "return").ok
    # Probed before the focus is asked for and again once it holds.
    assert desk.display.grabs == ["grab_keyboard", "ungrab_keyboard"] * 2
    assert key_events(desk.display) == [(xw.KEY_PRESS, 36), (xw.KEY_RELEASE, 36)]


def test_the_window_hears_nothing_of_the_questions_about_grabs(desk: Desk) -> None:
    """It would lose the keyboard or the pointer for a moment, and a page in Firefox then selects
    the text of a field or closes a menu. GTK keeps a window of its own inside each window."""
    made: list[tuple[str, int]] = []
    desk.display.on_grab = lambda device, window: made.append((device, window))
    inside = desk.display.add_window(CALC + 2, parent=CALC, x=-1, y=-1, width=1, height=1).xid
    for _ in range(2):
        assert desk.backend.press_key(desk.app, desk.rec("Console"), "return").ok
    # Before the first key it is the keyboard of no window.
    root = desk.display.root
    assert made == [("keyboard", root)] + 3 * [("keyboard", inside)]
    made.clear()
    clicked = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0), count=2)
    assert clicked.ok, clicked.text
    drag = DragRequest(start=(150.0, 100.0), end=(250.0, 200.0), method=CLICK_METHOD_GLOBAL)
    assert desk.backend.drag(desk.app, drag).ok
    # Once before the click moves it, where it is in no window, once after, and once for the drag.
    assert made == [("pointer", root)] + 2 * [("pointer", CALC)]


def test_a_typed_insert_needs_no_grab_probe(desk: Desk) -> None:
    # AT-SPI text goes to the element inside the app; no X input is sent at all.
    assert desk.backend.type_text(desk.app, desk.rec("Display"), "12").ok
    assert desk.display.grabs == []


@pytest.mark.parametrize("status", [xw.GRAB_ALREADY_GRABBED, xw.GRAB_FROZEN])
def test_a_global_click_and_drag_are_refused_while_the_pointer_is_held(
    desk: Desk, status: int
) -> None:
    desk.display.pointer_grab_status = status
    pointer = desk.display.pointer
    clicked = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0))
    dragged = desk.backend.drag(
        desk.app, DragRequest(start=(150.0, 100.0), end=(250.0, 200.0), method=CLICK_METHOD_GLOBAL)
    )
    for result in (clicked, dragged):
        assert not result.ok
        assert result.text == x11_input.ERR_POINTER_GRABBED.format(app=LABEL)
        # Refused before the first motion, so no pointer move is reported.
        assert (result.moved_pointer, result.took_focus) == (False, False)
    assert desk.display.fake_inputs == []
    assert desk.display.pointer == pointer


def test_a_global_gesture_past_the_screen_edge_is_refused_before_it_moves(desk: Desk) -> None:
    # The window reaches past the 1600x1000 screen; the server would clamp the motion
    # to the edge and press on whatever is there.
    calc = desk.display.windows[CALC]
    calc.x, calc.y = 1400, 800
    pointer = desk.display.pointer
    clicked = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(1650.0, 900.0))
    dragged = desk.backend.drag(
        desk.app,
        DragRequest(start=(1500.0, 900.0), end=(1500.0, 1050.0), method=CLICK_METHOD_GLOBAL),
    )
    assert clicked.text == ERR_POINT_NOT_OWNED.format(x=1650, y=900, app=desk.app.label, winner="")
    # The first point of the path past the bottom edge is the one refused.
    assert dragged.text in {
        ERR_POINT_NOT_OWNED.format(x=1500, y=y, app=desk.app.label, winner="")
        for y in range(1000, 1051)
    }
    for result in (clicked, dragged):
        assert not result.ok and not result.moved_pointer
    assert desk.display.fake_inputs == [] and desk.display.pointer == pointer


def test_a_global_click_the_server_aims_elsewhere_presses_nothing(desk: Desk) -> None:
    desk.display.confine_pointer = lambda x, y: (x + 1, y)
    result = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0))
    assert not result.ok
    assert result.text == x11_input.ERR_POINTER_NOT_THERE.format(at="(151, 100)", x=150, y=100)
    # The motion went out, so the refusal says the pointer moved; no button did.
    assert result.moved_pointer is True
    assert [t for t, *_ in desk.display.fake_inputs] == [xw.MOTION_NOTIFY]
    assert desk.display.buttons == 0


@pytest.mark.parametrize("count", [2, 3])
@pytest.mark.parametrize("then", ["the same", "closed", "closing", "covered", "held"])
def test_a_further_click_goes_only_where_the_window_still_is(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, then: str, count: int
) -> None:
    """After the first click the window closes, also between two questions of the look at it,
    another app's comes over the point, or another program holds the pointer, as a window picker
    does, which the hit test does not see."""
    waits: list[float] = []
    looked: list[FakeRequest] = []

    def closes(req: FakeRequest) -> None:
        if req.opcode == xw.OP_TRANSLATE_COORDINATES:
            looked.append(req)
            if len(looked) == 2:
                desk.display.remove_window(CALC)

    def settle(secs: float) -> None:
        waits.append(secs)
        if then == "closed":
            desk.display.remove_window(CALC)
        elif then == "closing":
            desk.display.other_client = closes
        elif then == "covered":
            add_fixture(desk.display, x=100, y=50)
        elif then == "held":
            desk.display.pointer_grab_status = xw.GRAB_ALREADY_GRABBED

    monkeypatch.setattr(desk.backend, "_sleep", settle)
    result = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0), count=count)
    sent = [(t, d) for t, d, *_ in desk.display.fake_inputs]
    one = [(xw.MOTION_NOTIFY, 0), (xw.BUTTON_PRESS, 1), (xw.BUTTON_RELEASE, 1)]
    clicks = count if then == "the same" else 1
    assert sent == [(xw.MOTION_NOTIFY, 0), *one * clicks]
    assert waits == [NEXT_CLICK_SETTLE_SECS] * (count - 1 if then == "the same" else 1)
    assert result.ok is (then == "the same")
    if not result.ok:
        why = ERR_POINT_NOT_OWNED.format(x=150, y=100, app=desk.app.label, winner="")
        if then == "held":
            why = x11_input.ERR_POINTER_GRABBED.format(app=LABEL) + "."
        assert result.text == f"{why} 1 of {count} clicks had gone out by then."
        assert result.moved_pointer


def _released(req: FakeRequest) -> bool:
    """Whether *req* lets a button go, sent to the whole display or posted to one window."""
    if req.opcode == DEFAULT_XTEST_OPCODE:
        return req.data == xw.XTEST_FAKE_INPUT and req.raw[4] == xw.BUTTON_RELEASE
    return req.opcode == xw.OP_SEND_EVENT and req.raw[12] == xw.BUTTON_RELEASE


def _lost_after(desk: Desk, releases: int) -> None:
    """The X server is gone once *releases* buttons were let go: its next answer never comes."""
    seen: list[FakeRequest] = []

    def watch(req: FakeRequest) -> None:
        seen.extend([req] * _released(req))
        if len(seen) == releases:
            for asked in (
                xw.OP_TRANSLATE_COORDINATES,
                xw.OP_QUERY_POINTER,
                xw.OP_GET_INPUT_FOCUS,
            ):
                desk.servers[-1].drop_on(asked)

    desk.display.other_client = watch


@pytest.mark.parametrize("method", [CLICK_METHOD_GLOBAL, CLICK_METHOD_APP_POST])
@pytest.mark.parametrize(("count", "sent"), [(1, 1), (2, 1), (2, 2), (3, 2)])
def test_a_connection_lost_after_a_click_says_how_many_went_out(
    desk: Desk, method: str, count: int, sent: int
) -> None:
    """Alone, the loss reads as if nothing had been done, and the model clicks once more."""
    _lost_after(desk, sent)
    result = _click(desk, None, method=method, point=(150.0, 100.0), count=count)
    if method == CLICK_METHOD_APP_POST:
        sent = count  # the server is asked nothing between two posts
    lost = ld._ERR_X11_LOST.format(label="click")
    assert not result.ok
    assert result.text == ERR_CLICKS_SENT.format(why=lost, sent=sent, count=count)
    assert result.moved_pointer is (method == CLICK_METHOD_GLOBAL)


@pytest.mark.parametrize("method", [CLICK_METHOD_GLOBAL, CLICK_METHOD_APP_POST])
def test_a_connection_lost_after_the_press_of_a_drag_says_that_a_part_went_out(
    desk: Desk, method: str
) -> None:
    _lost_after(desk, 1)
    req = DragRequest(start=(150.0, 100.0), end=(250.0, 200.0), method=method)
    result = desk.backend.drag(desk.app, req)
    lost = ld._ERR_X11_LOST.format(label="drag")
    assert not result.ok
    assert result.text == ERR_PARTLY_SENT.format(why=lost, gesture="drag")
    assert result.moved_pointer is (method == CLICK_METHOD_GLOBAL)


@pytest.mark.parametrize("method", [CLICK_METHOD_GLOBAL, CLICK_METHOD_APP_POST])
def test_a_second_click_that_cannot_be_sent_says_that_the_first_went_out(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    send = xw.X11Connection.send_event if method == CLICK_METHOD_APP_POST else None
    name = "send_event" if send else "xtest_fake_input"
    real, seen = getattr(xw.X11Connection, name), []

    def presses(conn: xw.X11Connection, *args: Any, **kwargs: Any) -> None:
        code = args[1][0] if send else kwargs["type_"]
        seen.extend([code] * (code == xw.BUTTON_PRESS))
        if len(seen) == 2:
            raise xw.X11ConnectionLost("the socket is closed")
        real(conn, *args, **kwargs)

    monkeypatch.setattr(xw.X11Connection, name, presses)
    result = _click(desk, None, method=method, point=(150.0, 100.0), count=2)
    lost = ld._ERR_X11_LOST.format(label="click")
    assert (result.ok, result.text) == (False, f"{lost}. 1 of 2 clicks had gone out by then.")


def test_an_unexpected_failure_between_two_clicks_says_that_the_first_went_out(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def settle(_secs: float) -> None:
        raise OSError("/its/own/path")

    monkeypatch.setattr(desk.backend, "_sleep", settle)
    result = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0), count=2)
    assert (result.ok, result.text) == (
        False,
        "click failed unexpectedly (OSError). 1 of 2 clicks had gone out by then.",
    )


@pytest.mark.parametrize(
    ("what", "clicks", "looks"),
    [
        ("a Stop", 1, 1),
        ("a Stop while the pointer is tried", 1, 2),
        ("a Stop, and a program holds the pointer", 1, 1),
        ("the person's hands", 2, 2),
    ],
)
def test_a_stop_holds_a_further_click_back_and_the_persons_hands_do_not(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, what: str, clicks: int, looks: int
) -> None:
    """A Stop is asked about first, so the pointer is not even tried after one, and again last."""
    waits: list[float] = []

    def settle(secs: float) -> None:
        waits.append(secs)
        if "holds" in what:
            desk.display.pointer_grab_status = xw.GRAB_ALREADY_GRABBED

    def tried() -> int:
        return desk.display.grabs.count("grab_pointer")

    def told() -> "str | None":
        return "stopped" if waits and tried() > ("tried" in what) else None

    monkeypatch.setattr(desk.backend, "_sleep", settle)
    call = served_call.ServedCall(ended=lambda: None)
    call = replace(call, **{"over" if "hands" in what else "ended": told})
    with served_call.serving(call):
        result = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0), count=2)
    pressed = [t for t, *_ in desk.display.fake_inputs if t == xw.BUTTON_PRESS]
    assert (len(pressed), desk.display.buttons) == (clicks, 0), result.text
    assert tried() == looks
    assert result.ok is (clicks == 2)
    assert result.ok or result.text == "stopped. 1 of 2 clicks had gone out by then."


def test_a_posted_click_needs_no_grab_probe(desk: Desk) -> None:
    desk.display.pointer_grab_status = xw.GRAB_ALREADY_GRABBED
    # SendEvent goes to the window itself, whoever holds the pointer.
    assert _click(desk, None, method=CLICK_METHOD_APP_POST, point=(150.0, 100.0)).ok
    assert desk.display.grabs == []


# ---------------------------------------------------------------------------
# The addressed window
# ---------------------------------------------------------------------------


def test_a_call_never_falls_back_to_another_window_of_the_app(desk: Desk) -> None:
    # The app's other window is still there, but it was never what the call named.
    desk.display.add_window(0x00600010, net_wm_name="Kiro Crew", x=100, y=50, width=400, height=300)
    desk.display.remove_window(CALC)
    result = _click(desk, None, method=CLICK_METHOD_APP_POST, point=(150.0, 100.0))
    assert not result.ok
    assert result.text == ld._ERR_NO_WINDOW.format(app=LABEL)
    assert desk.display.sent_events == []


def test_a_point_click_never_lands_on_another_window_of_the_app(desk: Desk) -> None:
    # No window manager reparents here, so the app's second window, titled as the
    # dashboard, is a child of the root its own client made, over the named one.
    dashboard = 0x00600010
    desk.display.add_window(dashboard, net_wm_name="Kiro Crew", x=100, y=50, width=200, height=200)
    pointer = desk.display.pointer
    clicked = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0))
    assert not clicked.ok
    assert clicked.text == ERR_POINT_NOT_OWNED.format(x=150, y=100, app=desk.app.label, winner="")
    assert desk.display.fake_inputs == [] and desk.display.pointer == pointer
    assert _click(desk, None, method=CLICK_METHOD_APP_POST, point=(150.0, 100.0)).ok
    assert {dest for dest, *_ in desk.display.sent_events} == {CALC}


def test_a_window_id_reused_by_another_process_is_not_the_window(desk: Desk) -> None:
    other = AppRef(
        name="Gnome-calculator",
        pid=CALC_PID + 1,
        bundle_id=LABEL,
        window_id=CALC,
        window_title="Calculator",
    )
    assert desk.backend.window_bounds(other) is None
    assert not desk.backend.snapshot(other, NO_IMAGE).ok


# ---------------------------------------------------------------------------
# Focus that moved before a refusal
# ---------------------------------------------------------------------------


def test_a_refusal_after_the_window_took_focus_says_so(desk: Desk) -> None:
    desk.node(CONSOLE).takes_focus = False
    rec = desk.rec("Console")
    typed = desk.backend.type_text(desk.app, rec, "ab")
    pressed = desk.backend.press_key(desk.app, rec, "return")
    assert (typed.ok, typed.took_focus) == (False, True)
    assert (pressed.ok, pressed.took_focus) == (False, True)
    assert desk.display.focus == CALC
    assert key_events(desk.display) == []


def test_an_x_error_after_the_window_took_focus_says_so(desk: Desk) -> None:
    rec = desk.rec("Console")
    _failing_next(desk, xw.OP_GET_KEYBOARD_MAPPING, 10)
    result = desk.backend.press_key(desk.app, rec, "return")
    assert not result.ok
    assert result.text == "the X server refused a request during press_key (BadAccess)"
    assert result.took_focus is True
    assert key_events(desk.display) == []


def test_a_focus_the_window_did_not_keep_says_focus_may_have_moved(desk: Desk) -> None:
    # The server applied SetInputFocus, and another program took the focus before
    # it was read back, so the focus left wherever the operator had it.
    def taken(_req: Any) -> None:
        desk.display.focus = xw.REVERT_TO_POINTER_ROOT

    _handled_by(desk, xw.OP_SET_INPUT_FOCUS, taken)
    rec = desk.rec("Console")
    for result in (
        desk.backend.type_text(desk.app, rec, "ab"),
        desk.backend.press_key(desk.app, rec, "return"),
    ):
        assert not result.ok
        assert result.text == x11_input.ERR_WINDOW_FOCUS.format(app=LABEL)
        assert result.took_focus is None
    assert desk.requests(xw.OP_SET_INPUT_FOCUS) == 2
    assert key_events(desk.display) == []


def _service(desk: Desk) -> ComputerUseService:
    return ComputerUseService(backend=desk.backend, idx=SnapshotIndex())


def test_the_service_says_the_focus_was_taken_on_a_result_and_a_refusal(desk: Desk) -> None:
    # The driver reports the take and the shared note is the service's, as on every driver.
    svc = _service(desk)
    rec = desk.rec("Console")
    desk.node(CONSOLE).takes_focus = False
    with pytest.raises(ComputerUseError) as refused:
        svc.type_text(desk.app, rec, "ab")
    assert str(refused.value) == (
        ld._ERR_NO_KEY_FOCUS.format(index=rec.index, app=LABEL) + f"; {NOTE_FOCUS_TAKEN}"
    )
    desk.node(CONSOLE).takes_focus = True
    assert svc.press_key(desk.app, rec, "return") == (
        f"sent return; {NOTE_FOCUS_TAKEN}\n{effect.line(None)}"
    )


def test_the_service_says_the_focus_may_have_moved_when_it_did_not_hold(desk: Desk) -> None:
    def taken(_req: Any) -> None:
        desk.display.focus = xw.REVERT_TO_POINTER_ROOT

    _handled_by(desk, xw.OP_SET_INPUT_FOCUS, taken)
    rec = desk.rec("Console")
    with pytest.raises(ComputerUseError) as refused:
        _service(desk).press_key(desk.app, rec, "return")
    assert str(refused.value) == (
        x11_input.ERR_WINDOW_FOCUS.format(app=LABEL) + f"; {NOTE_FOCUS_MAY_HAVE_MOVED}"
    )


def _focus_taken(display: FakeDisplay) -> None:
    add_fixture(display)
    display.focus = FIXTURE


def _keyboard_grabbed(display: FakeDisplay) -> None:
    display.keyboard_grab_status = xw.GRAB_ALREADY_GRABBED


def _ctrl_down(display: FakeDisplay) -> None:
    display.modifiers = x11_input.STATE_CONTROL


@pytest.mark.parametrize(
    ("change", "text"),
    [
        (_focus_taken, x11_input.ERR_WINDOW_FOCUS.format(app=LABEL)),
        (_keyboard_grabbed, x11_input.ERR_KEYBOARD_GRABBED.format(app=LABEL)),
        (_ctrl_down, "a modifier key (Ctrl) is held down"),
    ],
    ids=["focus-taken", "keyboard-grabbed", "modifier-pressed"],
)
@pytest.mark.parametrize("verb", ["type_text", "press_key"])
def test_no_keys_follow_a_change_while_the_element_took_focus(
    desk: Desk, change: Callable[[FakeDisplay], None], text: str, verb: str
) -> None:
    # GrabFocus is answered by the app, as late as the deadline, so what was
    # checked before it is read again before any key is sent.
    grab = desk.bus._m_GrabFocus

    def changing(app: Any, obj: Any, args: tuple) -> Any:
        change(desk.display)
        return grab(app, obj, args)

    desk.bus._m_GrabFocus = changing  # type: ignore[method-assign]
    rec = desk.rec("Console")
    if verb == "type_text":
        result = desk.backend.type_text(desk.app, rec, "ab")
    else:
        result = desk.backend.press_key(desk.app, rec, "return")
    assert not result.ok
    assert text in result.text
    assert result.took_focus is True
    assert desk.requests(xw.OP_SET_INPUT_FOCUS) == 1
    assert key_events(desk.display) == []


def test_a_minimized_window_is_refused_with_a_hint_to_restore_it(desk: Desk) -> None:
    desk.display.set_property(
        CALC, "_NET_WM_STATE", "ATOM", 32, [desk.display.atom("_NET_WM_STATE_HIDDEN")]
    )
    result = desk.backend.press_key(desk.app, desk.rec("Console"), "return")
    assert not result.ok
    assert result.text == x11_input.ERR_WINDOW_NOT_SHOWN.format(app=LABEL)
    assert result.took_focus is False
    assert desk.requests(xw.OP_SET_INPUT_FOCUS) == 0


# ---------------------------------------------------------------------------
# A click on a text field or a secure field
# ---------------------------------------------------------------------------


def test_a_click_on_a_text_field_says_focus_moved(desk: Desk) -> None:
    rec = desk.rec("Display")
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert result.ok, result.text
    assert result.text == ld._RESULT_FOCUSED_FIELD.format(index=rec.index)
    assert result.took_focus is True
    assert at.STATE_FOCUSED in desk.node(ENTRY).states


def test_a_click_on_a_text_field_that_keeps_no_focus_says_focus_may_have_moved(
    desk: Desk,
) -> None:
    desk.node(ENTRY).takes_focus = False
    rec = desk.rec("Display")
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert not result.ok
    assert result.took_focus is None


@pytest.mark.parametrize("button", ["left", "right"])
def test_a_click_never_focuses_a_secure_field_or_opens_its_menu(
    tmp_path: Path, request: pytest.FixtureRequest, button: str
) -> None:
    objects = calc_objects()
    objects[PASSWORD] = password_field()
    # A context menu on a password field offers Paste, which writes the field.
    objects[PASSWORD].interfaces.append(at.IFACE_ACTION)
    objects[PASSWORD].actions = [("showmenu", "", "")]
    objects[FRAME].children.append(PASSWORD)
    desk = make_desk(tmp_path, request, objects=objects)
    rec = desk.rec("Password")
    assert rec.secure
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY, button=button)
    assert not result.ok
    assert result.text == REFUSAL_SECURE_TARGET.format(
        index=rec.index, app=LABEL, subrole=at.SECURE_PASSWORD
    )
    assert result.took_focus is False
    assert desk.bus.members("GrabFocus") == []
    assert desk.bus.members("DoAction") == []
    assert at.STATE_FOCUSED not in desk.node(PASSWORD).states


# ---------------------------------------------------------------------------
# Drags and points
# ---------------------------------------------------------------------------


def test_an_accessibility_drag_is_refused_by_name(desk: Desk) -> None:
    result = desk.backend.drag(
        desk.app,
        DragRequest(start=(150.0, 100.0), end=(250.0, 200.0), method=CLICK_METHOD_ACCESSIBILITY),
    )
    assert not result.ok
    assert result.text == ld._REFUSE_DRAG_ACCESSIBILITY
    assert desk.display.sent_events == [] and desk.display.fake_inputs == []


@pytest.mark.parametrize(
    "point",
    [(40000.0, 100.0), (150.0, -40000.0), (float("nan"), 100.0), (float("inf"), 1.0)],
    ids=["x-high", "y-low", "nan", "inf"],
)
@pytest.mark.parametrize("method", [CLICK_METHOD_APP_POST, CLICK_METHOD_GLOBAL])
def test_a_point_x_cannot_address_is_a_typed_refusal(
    desk: Desk, point: tuple[float, float], method: str
) -> None:
    result = _click(desk, None, method=method, point=point)
    assert not result.ok
    assert result.text == ld._ERR_POINT_RANGE.format(x=point[0], y=point[1])
    assert desk.display.sent_events == [] and desk.display.fake_inputs == []
