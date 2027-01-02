"""Typing and key presses for the built-in Linux driver, and the focus they take first.

Text goes in through AT-SPI ``EditableText`` where the element has it. Anything else
takes X and AT-SPI keyboard focus, verifies it, and sends XTest keys; how far the focus
moved is reported (:class:`_Moves`), never worded here. Routes ``wa`` and ``wx``
send no raw input, so there a key press and typing outside a text field get the one
raw-input refusal, and every XTest send opens its X connection through
``_input_session``, which refuses every route but ``x``. The ``LinuxBackend`` members
here are bound in its one class body in ``linux_driver``, the import path.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from kiro_crew.computer_use import keymap
from kiro_crew.computer_use.backend import run_guarded as _guarded
from kiro_crew.computer_use.linux_driver_apps import _toolkit_label
from kiro_crew.computer_use.linux_driver_texts import (
    _ERR_FOCUS_NOT_HELD,
    _ERR_NEEDS_INDEX,
    _ERR_NO_KEY_FOCUS,
    _ERR_NO_RAW_INPUT,
    _ERR_READ_ONLY,
    _ERR_TAB_OR_BREAK,
    _ERR_UNITS_UNKNOWN,
    _RESULT_SENT,
    _RESULT_TYPED,
    _WHAT_KEY,
    _WHAT_TYPING,
    _fail,
    _label,
    _named,
)
from kiro_crew.computer_use.types import (
    ERR_CLICKS_SENT,
    ERR_PARTLY_SENT,
    READBACK_MATCHED,
    READBACK_TIMED_OUT,
    TOOL_PRESS_KEY,
    TOOL_TYPE_TEXT,
    AppRef,
    ComputerUseError,
    DriverResult,
    EffectFact,
    ElementRec,
    SnapshotRequest,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.atspi_tree import AtspiClient, Node, Ref, WalkRefs
    from kiro_crew.computer_use.linux_driver import LinuxBackend
    from kiro_crew.computer_use.linux_session import X11Session

_TAB_AND_BREAKS = frozenset("\t\n\r")


class _Moves:
    """What one call moved of the operator's keyboard focus and real pointer.

    The driver records it here and reports it on the call's result, a refusal
    included; ``service`` words it. Focus is ``None`` (it may have moved) from
    just before it is asked for, and ``True`` once it is seen to hold. The pointer
    counts as moved once XTest's first motion of a ``global`` gesture is out. And how many
    clicks went out, or the press of a drag: whatever fails after that, a lost connection
    or the answer to an earlier request included, the refusal says so.
    """

    __slots__ = ("held", "maybe", "pointer", "sent")

    def __init__(self) -> None:
        self.held = False
        self.maybe = False
        self.pointer = False
        self.sent = 0

    def asked(self) -> None:
        """Called just before focus is asked for: from then on it may have moved."""
        self.maybe = True

    def aimed(self) -> None:
        """Called once the real pointer's first motion is out."""
        self.pointer = True

    def went_out(self) -> None:
        """Called once a click of this call, or the press of its drag, is out."""
        self.sent += 1

    def report(self, result: DriverResult, *, clicks: int = 0) -> DriverResult:
        """*result* carrying what this call moved; an ok result needs no pointer flag.

        *clicks* is how many clicks the call is for, 0 for a drag.
        """
        took_focus: bool | None = False
        if self.held:
            took_focus = True
        elif self.maybe:
            took_focus = None
        moved_pointer = result.moved_pointer or (self.pointer and not result.ok)
        text = result.text
        if self.sent and not result.ok:
            said = ERR_CLICKS_SENT if clicks else ERR_PARTLY_SENT
            text = said.format(why=text.rstrip("."), sent=self.sent, count=clicks, gesture="drag")
        return replace(result, text=text, took_focus=took_focus, moved_pointer=moved_pointer)


def _focus_for_keys(
    self: LinuxBackend,
    sess: X11Session,
    app: AppRef,
    client: AtspiClient,
    ref: Ref,
    node: Node,
    refs: WalkRefs,
    *,
    index: int,
    deadline: float,
    moves: _Moves,
    allow_lock: bool,
) -> bool:
    """Give *app*'s window X focus and the element AT-SPI focus; True once both hold.

    No key may be held, and no other client may hold the keyboard: a grab takes
    every XTest key whatever the focus says. *moves* records how far the X focus
    got, so the call's result reports it, a later refusal included. The element
    keeps its caret and selection across the grab, or the call refuses before any
    key (:func:`atspi_actions.grab_focus`).
    """
    from kiro_crew.computer_use import atspi_actions, x11_input, x11_windows

    label = _label(app)
    win = self._window(sess, app)
    self._check_held(sess.conn, allow_lock=allow_lock)
    x11_input.require_keyboard_free(sess.conn, app_label=label)

    def take_keyboard() -> bool:
        came = x11_input.focus_window(sess.conn, win, app_label=label, asking=moves.asked)
        moves.held = True
        return came

    held = atspi_actions.grab_focus(
        client,
        ref,
        node,
        toolkit=refs.toolkit,
        index=index,
        app_label=label,
        deadline=deadline,
        clock=self._clock,
        sleep=self._sleep,
        refuse_secure=True,
        late=atspi_actions.shows_late(refs.toolkit, refs.surfaces[index]),
        take_keyboard=take_keyboard,
    )
    if not held:
        return False
    # GrabFocus may take until the deadline to answer and the AT-SPI focus a
    # moment more to show. Meanwhile a key can go down, another client can grab
    # the keyboard, take the focus or embed a window in the app's, and the keys
    # would then go there or mean something else, so all of it is read again.
    self._check_held(sess.conn, allow_lock=allow_lock)
    x11_input.require_keyboard_free(sess.conn, app_label=label)
    x11_input.require_focus(sess.conn, win, app_label=label)
    if x11_windows.has_foreign_child(sess.conn, win):
        raise x11_input.InputRefused(x11_input.ERR_EMBEDDED_WINDOW.format(app=label))
    return True


# -- keyboard ------------------------------------------------------------------


def type_text(
    self: LinuxBackend,
    app: AppRef,
    rec: ElementRec | None,
    text: str,
    *,
    budget: SnapshotRequest | None = None,
) -> DriverResult:
    moves = _Moves()

    def run() -> DriverResult:
        from kiro_crew.computer_use import x11_input

        if rec is None:
            if self._raw_input_off():
                return _fail(_ERR_NO_RAW_INPUT)
            return _fail(_ERR_NEEDS_INDEX.format(tool=TOOL_TYPE_TEXT))
        if any(ord(ch) in x11_input.CONTROL_CHARS for ch in text.replace("\r", "")):
            return _fail(x11_input.ERR_CONTROL_CHAR)
        return self._type(app, rec, text, moves)

    return moves.report(_guarded("type_text", _named("type_text", run)))


def _type(
    self: LinuxBackend, app: AppRef, rec: ElementRec, text: str, moves: _Moves
) -> DriverResult:
    from kiro_crew.computer_use import atspi_actions, line_breaks, x11_input
    from kiro_crew.computer_use.atspi_tree import (
        IFACE_EDITABLE_TEXT,
        STATE_EDITABLE,
        STATE_READ_ONLY,
    )

    given, text = text, line_breaks.typed(text)
    label, left_out = _label(app), ""
    deadline = self._deadline()
    with self._client(deadline) as client:
        refs, ref, node = self._resolve(app, rec, client, for_write=True, deadline=deadline)
        if line_breaks.ATSPI_SINGLE_LINE in node.states:
            text, left_out = line_breaks.for_one_line(text, rec.index)
        if IFACE_EDITABLE_TEXT in node.interfaces:
            if STATE_READ_ONLY in node.states:
                return _fail(_ERR_READ_ONLY.format(index=rec.index, app=label))
            if STATE_EDITABLE in node.states:
                if atspi_actions.insert_length(text, refs.toolkit[0]) is None:
                    return _fail(
                        _ERR_UNITS_UNKNOWN.format(app=label, toolkit=_toolkit_label(refs.toolkit))
                    )
                surface = refs.surfaces[rec.index]
                # One insert, never retyped and never sent again by XTest: a
                # partial insert is reported, not repaired, and a removed
                # selection is named in the refusal.
                result = atspi_actions.insert_text(
                    client,
                    ref,
                    node,
                    text,
                    toolkit=refs.toolkit,
                    index=rec.index,
                    app_label=label,
                    deadline=deadline,
                    late=atspi_actions.shows_late(refs.toolkit, surface),
                    sleep=self._sleep,
                )
                if result.inserted == result.expected or result.unseen:
                    # The character count read back through the field is the readback.
                    readback = READBACK_TIMED_OUT if result.unseen else READBACK_MATCHED
                    return DriverResult(
                        ok=True,
                        text=_RESULT_TYPED.format(n=len(text), index=rec.index) + left_out,
                        effect=EffectFact(readback, same_handle=True, surface=surface),
                    )
                short = atspi_actions.short_insert_refusal(result, index=rec.index, app_label=label)
                counted = line_breaks.counted(given, text)
                said = f" {counted}." if counted else ""
                if result.expected != len(text):  # Qt counts UTF-16 units
                    said += line_breaks.NOTE_UNITS
                raise ComputerUseError(f"{short}{said}") if said else short
        if self._raw_input_off():
            return _fail(_ERR_NO_RAW_INPUT)
        text, edges = line_breaks.without_edges(text, line_breaks.WHY_KEYS_ALONE)
        left_out += edges
        if any(ch in _TAB_AND_BREAKS for ch in text):
            return _fail(_ERR_TAB_OR_BREAK.format(index=rec.index))
        with self._input_session(deadline) as sess:
            opcode = x11_input.require_xtest(sess.conn, what=_WHAT_TYPING)
            if not self._focus_for_keys(
                sess,
                app,
                client,
                ref,
                node,
                refs,
                index=rec.index,
                deadline=deadline,
                moves=moves,
                allow_lock=False,
            ):
                return _fail(_ERR_NO_KEY_FOCUS.format(index=rec.index, app=label))
            keys = x11_input.Keymap.load(sess.conn)
            count = x11_input.type_chars(
                sess.conn, opcode, keys, text, clock=self._clock, sleep=self._sleep
            )
    return DriverResult(ok=True, text=_RESULT_TYPED.format(n=count, index=rec.index) + left_out)


def press_key(
    self: LinuxBackend,
    app: AppRef,
    rec: ElementRec | None,
    key: str,
    *,
    budget: SnapshotRequest | None = None,
) -> DriverResult:
    moves = _Moves()

    def run() -> DriverResult:
        from kiro_crew.computer_use import x11_input

        if self._raw_input_off():
            return _fail(_ERR_NO_RAW_INPUT)
        spec = keymap.parse_spec(key)
        if rec is None:
            return _fail(_ERR_NEEDS_INDEX.format(tool=TOOL_PRESS_KEY))
        label = _label(app)
        deadline = self._deadline()
        with self._client(deadline) as client:
            refs, ref, node = self._resolve(app, rec, client, for_write=True, deadline=deadline)
            with self._input_session(deadline) as sess:
                opcode = x11_input.require_xtest(sess.conn, what=_WHAT_KEY)
                if not self._focus_for_keys(
                    sess,
                    app,
                    client,
                    ref,
                    node,
                    refs,
                    index=rec.index,
                    deadline=deadline,
                    moves=moves,
                    allow_lock=True,
                ):
                    return _fail(_ERR_FOCUS_NOT_HELD.format(index=rec.index, app=label))
                keys = x11_input.Keymap.load(sess.conn)
                x11_input.send_chord(
                    sess.conn,
                    opcode,
                    keys,
                    spec,
                    glyph=keymap.shifted_glyph(key),
                    clock=self._clock,
                    sleep=self._sleep,
                )
        return DriverResult(ok=True, text=_RESULT_SENT.format(key=key))

    return moves.report(_guarded("press_key", _named("press_key", run)))
