"""Clicks and drags for the built-in Linux driver.

An element is pressed through AT-SPI and a point is posted to the app's own X window
(``SendEvent``), so neither moves the pointer. Only ``global``, the method the model must
name, moves the real pointer through XTest; ``auto`` never resolves onto it. Routes
``wa`` and ``wx`` send no raw input, so there every gesture but an element press gets
the one raw-input refusal, and so does an element click only the pointer could deliver
(a middle click, or a right click on an element with no menu action). Every gesture that
posts or moves opens its X connection through ``_input_session``, which refuses every
route but ``x`` before anything is sent. The ``LinuxBackend`` members here are bound in
its one class body in ``linux_driver``, the import path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.computer_use import cursor_motion, floors
from kiro_crew.computer_use.backend import run_guarded as _guarded
from kiro_crew.computer_use.linux_driver_apps import _bounds
from kiro_crew.computer_use.linux_driver_keys import _Moves
from kiro_crew.computer_use.linux_driver_texts import (
    _ERR_FOCUS_NOT_HELD,
    _ERR_MIDDLE_BUTTON,
    _ERR_NO_MENU,
    _ERR_NO_PRESS,
    _ERR_NO_RAW_INPUT,
    _ERR_POINT_RANGE,
    _REFUSE_DRAG_ACCESSIBILITY,
    _REFUSE_SKY_CLICK,
    _RESULT_FOCUSED_FIELD,
    _RESULT_GLOBAL_CLICK,
    _RESULT_GLOBAL_DRAG,
    _RESULT_MENU,
    _RESULT_POSTED_CLICK,
    _RESULT_POSTED_DRAG,
    _RESULT_PRESSED,
    _VERB_MENU,
    _VERB_PRESS,
    _WHAT_GLOBAL_CLICK,
    _WHAT_GLOBAL_DRAG,
    POSTED_NOTE,
    _fail,
    _label,
    _named,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_SKY_CLICK,
    DRAG_SHAPE_NOTE,
    ERR_POINT_NOT_OWNED,
    ERR_POINT_REQUIRED,
    ERR_UNKNOWN_CLICK_METHOD,
    ERR_UNKNOWN_MOUSE_BUTTON,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    REFUSAL_ACCESSIBILITY_NEEDS_INDEX,
    REFUSAL_SECURE_TARGET,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    ElementRec,
    SnapshotRequest,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.linux_driver import LinuxBackend

#: X coordinates are signed 16-bit.
_X_COORD_MIN = -(1 << 15)
_X_COORD_MAX = (1 << 15) - 1


def _check_point(point: tuple[float, float]) -> tuple[int, int]:
    """*point* as X coordinates, or a refusal for one X cannot address."""
    x, y = point
    if not (_X_COORD_MIN <= x <= _X_COORD_MAX and _X_COORD_MIN <= y <= _X_COORD_MAX):
        raise ComputerUseError(_ERR_POINT_RANGE.format(x=x, y=y))
    return int(x), int(y)


# -- pointer -------------------------------------------------------------------


def click(
    self: LinuxBackend,
    app: AppRef,
    rec: ElementRec | None,
    req: ClickRequest,
    *,
    budget: SnapshotRequest | None = None,
) -> DriverResult:
    moves = _Moves()

    def run() -> DriverResult:
        method = req.method
        if method == CLICK_METHOD_AUTO:
            # Never onto the pointer-moving route: an element is pressed, a point posted.
            method = CLICK_METHOD_ACCESSIBILITY if rec is not None else CLICK_METHOD_APP_POST
        if method != CLICK_METHOD_ACCESSIBILITY and self._raw_input_off():
            return _fail(_ERR_NO_RAW_INPUT)
        if req.moves_pointer:
            return self._global_click(app, req, moves)
        if method == CLICK_METHOD_ACCESSIBILITY:
            return self._press(app, rec, req, moves)
        if method == CLICK_METHOD_APP_POST:
            return self._posted_click(app, req, moves)
        if method == CLICK_METHOD_SKY_CLICK:
            return _fail(_REFUSE_SKY_CLICK)
        return _fail(ERR_UNKNOWN_CLICK_METHOD.format(method=req.method))

    return moves.report(_guarded("click", _named("click", run)), clicks=req.count)


def _press(
    self: LinuxBackend, app: AppRef, rec: ElementRec | None, req: ClickRequest, moves: _Moves
) -> DriverResult:
    from kiro_crew.computer_use import atspi_actions, atspi_select
    from kiro_crew.computer_use.atspi_tree import (
        CONDITIONAL_TEXT_ROLES,
        IFACE_EDITABLE_TEXT,
        ROLE_PAGE_TAB,
        STATE_EDITABLE,
        TEXT_INPUT_ROLES,
    )

    if rec is None:
        return _fail(REFUSAL_ACCESSIBILITY_NEEDS_INDEX)
    label = _label(app)
    if req.button == MOUSE_BUTTON_MIDDLE:
        # The pointer is the only route left for it, and routes wa and wx send none.
        if self._raw_input_off():
            return _fail(_ERR_NO_RAW_INPUT)
        return _fail(_ERR_MIDDLE_BUTTON.format(index=rec.index, app=label))
    deadline = self._deadline()
    with self._client(deadline) as client:
        refs, ref, node = self._resolve(app, rec, client, for_write=False, deadline=deadline)
        if node.secure:
            # Focus is what makes the next keystrokes land, and a context menu
            # offers Paste, so a field that hides its value is refused here for
            # either button, as it is for typing.
            return _fail(
                REFUSAL_SECURE_TARGET.format(index=rec.index, app=label, subrole=node.secure_reason)
            )
        if req.button == MOUSE_BUTTON_RIGHT:
            name = atspi_actions.do_ladder(
                client,
                ref,
                node,
                atspi_actions.MENU_LADDER,
                toolkit=refs.toolkit,
                verb=_VERB_MENU,
                index=rec.index,
                app_label=label,
                deadline=deadline,
            )
            if name is None:
                if self._raw_input_off():
                    return _fail(_ERR_NO_RAW_INPUT)
                return _fail(_ERR_NO_MENU.format(index=rec.index, app=label))
            return DriverResult(ok=True, text=_RESULT_MENU.format(index=rec.index, name=name))
        editable = IFACE_EDITABLE_TEXT in node.interfaces or STATE_EDITABLE in node.states
        takes_text = node.role in TEXT_INPUT_ROLES or (
            node.role in CONDITIONAL_TEXT_ROLES and editable
        )
        if takes_text:
            # A press on a text field means "put the caret here"; AT-SPI has no
            # press for it, and focusing it is what a real click would do. A real
            # click never selects the field's text, and the grab keeps it so too.
            moves.asked()
            held = atspi_actions.grab_focus(
                client,
                ref,
                node,
                toolkit=refs.toolkit,
                index=rec.index,
                app_label=label,
                deadline=deadline,
                clock=self._clock,
                sleep=self._sleep,
                refuse_secure=True,
                late=atspi_actions.shows_late(refs.toolkit, refs.surfaces[rec.index]),
            )
            if held:
                moves.held = True
                return DriverResult(ok=True, text=_RESULT_FOCUSED_FIELD.format(index=rec.index))
            return _fail(_ERR_FOCUS_NOT_HELD.format(index=rec.index, app=label))
        name = atspi_actions.do_ladder(
            client,
            ref,
            node,
            atspi_actions.PRESS_LADDER,
            toolkit=refs.toolkit,
            verb=_VERB_PRESS,
            index=rec.index,
            app_label=label,
            deadline=deadline,
        )
        effect = None
        if name is None and node.role == ROLE_PAGE_TAB:
            name, effect = atspi_select.open_tab(
                client,
                ref,
                node,
                toolkit=refs.toolkit,
                surface=refs.surfaces[rec.index],
                verb=_VERB_PRESS,
                index=rec.index,
                app_label=label,
                deadline=deadline,
                clock=self._clock,
                sleep=self._sleep,
            )
    if name is None:
        tried = ", ".join(atspi_actions.PRESS_LADDER)
        return _fail(_ERR_NO_PRESS.format(index=rec.index, app=label, tried=tried))
    return DriverResult(
        ok=True, text=_RESULT_PRESSED.format(index=rec.index, name=name), effect=effect
    )


def _button(self: LinuxBackend, name: str) -> int:
    from kiro_crew.computer_use import x11_input

    button = x11_input.BUTTONS.get(name)
    if button is None:
        raise ComputerUseError(ERR_UNKNOWN_MOUSE_BUTTON.format(button=name))
    return button


def _posted_click(
    self: LinuxBackend, app: AppRef, req: ClickRequest, moves: _Moves
) -> DriverResult:
    from kiro_crew.computer_use import x11_input

    if req.point is None:
        return _fail(ERR_POINT_REQUIRED.format(method=CLICK_METHOD_APP_POST))
    button = self._button(req.button)
    x, y = _check_point(req.point)
    with self._input_session(self._deadline()) as sess:
        win = self._window(sess, app)
        refusal = floors.check_point_in_window(app, _bounds(win), [req.point])
        if refusal:
            return _fail(refusal)
        x11_input.post_click(
            sess.conn, win, x, y, button=button, count=req.count, went_out=moves.went_out
        )
    text = _RESULT_POSTED_CLICK.format(
        button=req.button, x=x, y=y, app=_label(app), count=req.count
    )
    return DriverResult(ok=True, text=text + POSTED_NOTE)


def _global_click(
    self: LinuxBackend, app: AppRef, req: ClickRequest, moves: _Moves
) -> DriverResult:
    from kiro_crew.computer_use import served_call, x11_input, x11_windows
    from kiro_crew.computer_use.x11_wire import X11RequestError

    if req.point is None:
        return _fail(ERR_POINT_REQUIRED.format(method=req.method))
    button = self._button(req.button)
    x, y = _check_point(req.point)
    not_owned = ERR_POINT_NOT_OWNED.format(x=x, y=y, app=app.label, winner="")
    with self._input_session(self._deadline()) as sess:
        opcode = x11_input.require_xtest(sess.conn, what=_WHAT_GLOBAL_CLICK)
        win = self._window(sess, app)

        def elsewhere() -> str | None:
            try:
                if not x11_windows.owns_point(sess.conn, win, x, y):
                    return not_owned
                # A pointer grab sends every XTest button to the grabbing client.
                x11_input.require_pointer_free(sess.conn, app_label=_label(app))
            except X11RequestError:  # the window is gone
                return not_owned
            except x11_input.InputRefused as grabbed:
                return str(grabbed)
            return None

        def further() -> str | None:
            # After a Stop the pointer is not even tried, and a Stop can fall into that look.
            return served_call.why_ended() or elsewhere() or served_call.why_ended()

        if refused := elsewhere():
            return _fail(refused)
        x11_input.xtest_click(
            sess.conn,
            opcode,
            x,
            y,
            button=button,
            count=req.count,
            clock=self._clock,
            sleep=self._sleep,
            moved=moves.aimed,
            went_out=moves.went_out,
            elsewhere=further,
        )
    text = _RESULT_GLOBAL_CLICK.format(
        button=req.button, x=x, y=y, app=_label(app), count=req.count
    )
    return DriverResult(ok=True, text=text)


def drag(self: LinuxBackend, app: AppRef, req: DragRequest) -> DriverResult:
    moves = _Moves()

    def run() -> DriverResult:
        if self._raw_input_off():
            return _fail(_ERR_NO_RAW_INPUT)
        if req.moves_pointer:
            return self._drag(app, req, moves, moves_pointer=True)
        if req.method in (CLICK_METHOD_APP_POST, CLICK_METHOD_AUTO):
            return self._drag(app, req, moves, moves_pointer=False)
        if req.method == CLICK_METHOD_SKY_CLICK:
            return _fail(_REFUSE_SKY_CLICK)
        if req.method == CLICK_METHOD_ACCESSIBILITY:
            return _fail(_REFUSE_DRAG_ACCESSIBILITY)
        return _fail(ERR_UNKNOWN_CLICK_METHOD.format(method=req.method))

    return moves.report(_guarded("drag", _named("drag", run)))


def _drag(
    self: LinuxBackend, app: AppRef, req: DragRequest, moves: _Moves, *, moves_pointer: bool
) -> DriverResult:
    from kiro_crew.computer_use import x11_input, x11_windows

    button = self._button(req.button)
    points = cursor_motion.drag_points(req.start, req.end, steps=req.steps, path=req.path)
    ints = [_check_point(p) for p in points]
    shape = "" if len(points) <= 2 else DRAG_SHAPE_NOTE.format(count=len(points), path=req.path)
    (x0, y0), (x1, y1) = ints[0], ints[-1]
    with self._input_session(self._deadline()) as sess:
        if moves_pointer:
            opcode = x11_input.require_xtest(sess.conn, what=_WHAT_GLOBAL_DRAG)
            win = self._window(sess, app)
            for x, y in ints:
                if not x11_windows.owns_point(sess.conn, win, x, y):
                    return _fail(ERR_POINT_NOT_OWNED.format(x=x, y=y, app=app.label, winner=""))
            x11_input.require_pointer_free(sess.conn, app_label=_label(app))
            x11_input.xtest_drag(
                sess.conn,
                opcode,
                ints,
                button=button,
                clock=self._clock,
                sleep=self._sleep,
                moved=moves.aimed,
                went_out=moves.went_out,
            )
            text = _RESULT_GLOBAL_DRAG.format(x0=x0, y0=y0, x1=x1, y1=y1, shape=shape)
            return DriverResult(ok=True, text=text)
        win = self._window(sess, app)
        refusal = floors.check_point_in_window(app, _bounds(win), points)
        if refusal:
            return _fail(refusal)
        x11_input.post_drag(sess.conn, win, ints, button=button, went_out=moves.went_out)
    text = _RESULT_POSTED_DRAG.format(x0=x0, y0=y0, x1=x1, y1=y1, shape=shape)
    return DriverResult(ok=True, text=text + POSTED_NOTE)
