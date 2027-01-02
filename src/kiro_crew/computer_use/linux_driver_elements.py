"""Setting values, scrolling and named actions on one element, for the built-in Linux driver.

Each runs over AT-SPI inside the target app, against the element re-read live, so neither
the pointer nor the keyboard focus moves. A write read back through the element it wrote
reports that readback as its ``EffectFact``. The ``LinuxBackend`` members here are bound in
its one class body in ``linux_driver``, the import path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.computer_use.backend import run_guarded as _guarded
from kiro_crew.computer_use.linux_driver_texts import (
    _ACTION_WORDS,
    _ERR_AT_EDGE,
    _ERR_NO_SCROLL,
    _ERR_NO_VALUE,
    _ERR_NOT_A_NUMBER,
    _ERR_NOT_OFFERED,
    _ERR_READ_ONLY,
    _ERR_READS_DIFFERENTLY,
    _ERR_SCROLL_PAGES,
    _ERR_UNKNOWN_ACTION,
    _ERR_UNKNOWN_DIRECTION,
    _RESULT_ACTION,
    _RESULT_SCROLLED,
    _RESULT_SET,
    _RESULT_SET_NUMBER,
    _fail,
    _label,
    _named,
)
from kiro_crew.computer_use.types import (
    MAX_SCROLL_PAGES,
    MIN_SCROLL_PAGES,
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_TIMED_OUT,
    SCROLL_DIRECTIONS,
    SURFACE_WEB,
    AppRef,
    DriverResult,
    EffectFact,
    ElementRec,
    SnapshotRequest,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.linux_driver import LinuxBackend

_MAX_ECHO_CHARS = 64


# -- values, scrolling, actions -------------------------------------------------


def set_value(
    self: LinuxBackend,
    app: AppRef,
    rec: ElementRec,
    value: str,
    *,
    budget: SnapshotRequest | None = None,
) -> DriverResult:
    def run() -> DriverResult:
        from kiro_crew.computer_use import atspi_actions
        from kiro_crew.computer_use.atspi_tree import (
            IFACE_EDITABLE_TEXT,
            IFACE_VALUE,
            STATE_EDITABLE,
            STATE_READ_ONLY,
        )

        label = _label(app)
        deadline = self._deadline()
        with self._client(deadline) as client:
            refs, ref, node = self._resolve(app, rec, client, for_write=True, deadline=deadline)
            surface = refs.surfaces[rec.index]
            late = atspi_actions.shows_late(refs.toolkit, surface)
            if IFACE_EDITABLE_TEXT in node.interfaces and STATE_EDITABLE in node.states:
                if STATE_READ_ONLY in node.states:
                    return _fail(_ERR_READ_ONLY.format(index=rec.index, app=label))
                reads = atspi_actions.set_text(
                    client,
                    ref,
                    value,
                    index=rec.index,
                    app_label=label,
                    deadline=deadline,
                    late=late,
                    sleep=self._sleep,
                )
                if reads is False:
                    return _fail(_ERR_READS_DIFFERENTLY.format(index=rec.index, app=label))
                readback = READBACK_MATCHED if reads else READBACK_TIMED_OUT
                return DriverResult(
                    ok=True,
                    text=_RESULT_SET.format(index=rec.index),
                    effect=EffectFact(readback, same_handle=True, surface=surface),
                )
            if IFACE_VALUE in node.interfaces:
                try:
                    number = float(value)
                except ValueError:
                    return _fail(
                        _ERR_NOT_A_NUMBER.format(
                            index=rec.index, app=label, value=value[:_MAX_ECHO_CHARS]
                        )
                    )
                actual = atspi_actions.set_number(
                    client,
                    ref,
                    number,
                    index=rec.index,
                    app_label=label,
                    deadline=deadline,
                    late=late,
                    sleep=self._sleep,
                )
                if actual is None:
                    text, readback = _RESULT_SET.format(index=rec.index), READBACK_TIMED_OUT
                else:
                    text = _RESULT_SET_NUMBER.format(index=rec.index, actual=actual)
                    # A value the app clamped or rounded reads back as one not written.
                    readback = READBACK_MATCHED if actual == number else READBACK_INCONCLUSIVE
                return DriverResult(
                    ok=True,
                    text=text,
                    effect=EffectFact(readback, same_handle=True, surface=surface),
                )
        return _fail(_ERR_NO_VALUE.format(index=rec.index, app=label))

    return _guarded("set_value", _named("set_value", run))


def scroll(
    self: LinuxBackend,
    app: AppRef,
    rec: ElementRec,
    direction: str,
    pages: float,
    *,
    budget: SnapshotRequest | None = None,
) -> DriverResult:
    def run() -> DriverResult:
        from kiro_crew.computer_use import atspi_actions

        if direction not in SCROLL_DIRECTIONS:
            return _fail(
                _ERR_UNKNOWN_DIRECTION.format(
                    direction=direction, supported=", ".join(SCROLL_DIRECTIONS)
                )
            )
        # A NaN passes the schema's range check, since every comparison with it is
        # false, and on a scroll bar it works out to the bar's start either way.
        if not MIN_SCROLL_PAGES <= pages <= MAX_SCROLL_PAGES:
            return _fail(_ERR_SCROLL_PAGES.format(low=MIN_SCROLL_PAGES, high=MAX_SCROLL_PAGES))
        label = _label(app)
        deadline = self._deadline()
        with self._client(deadline) as client:
            refs, ref, node = self._resolve(app, rec, client, for_write=True, deadline=deadline)
            result = atspi_actions.scroll(
                client,
                ref,
                node,
                direction,
                pages,
                toolkit=refs.toolkit,
                deadline=deadline,
                index=rec.index,
                app_label=label,
            )
        if result is None:
            return _fail(_ERR_NO_SCROLL.format(index=rec.index, app=label))
        if not result.moved:
            return _fail(_ERR_AT_EDGE.format(index=rec.index, app=label, edge=result.edge))
        fact = None
        if result.readback:
            surface = SURFACE_WEB if result.web else refs.surfaces[rec.index]
            fact = EffectFact(result.readback, same_handle=True, surface=surface)
        return DriverResult(
            ok=True,
            text=_RESULT_SCROLLED.format(index=rec.index, direction=direction, pages=pages),
            effect=fact,
        )

    return _guarded("scroll", _named("scroll", run))


def perform_action(
    self: LinuxBackend,
    app: AppRef,
    rec: ElementRec,
    action: str,
    *,
    budget: SnapshotRequest | None = None,
) -> DriverResult:
    def run() -> DriverResult:
        from kiro_crew.computer_use import atspi_actions

        wanted = action.strip().lower()
        if wanted not in atspi_actions.LINUX_ACTIONS:
            return _fail(
                _ERR_UNKNOWN_ACTION.format(
                    action=action,
                    index=rec.index,
                    supported=", ".join(atspi_actions.LINUX_ACTIONS),
                )
            )
        label = _label(app)
        noun, past = _ACTION_WORDS[wanted]
        deadline = self._deadline()
        with self._client(deadline) as client:
            refs, ref, node = self._resolve(app, rec, client, for_write=True, deadline=deadline)
            ladder = atspi_actions.ladder_for(wanted, node)
            name = (
                atspi_actions.do_ladder(
                    client,
                    ref,
                    node,
                    ladder,
                    toolkit=refs.toolkit,
                    verb=noun,
                    index=rec.index,
                    app_label=label,
                    deadline=deadline,
                )
                if ladder
                else None
            )
            offered = ", ".join(atspi_actions.vocabulary(node)) or "nothing"
        if name is None:
            return _fail(
                _ERR_NOT_OFFERED.format(index=rec.index, app=label, action=wanted, offered=offered)
            )
        return DriverResult(
            ok=True, text=_RESULT_ACTION.format(verb=past, index=rec.index, name=name)
        )

    return _guarded("perform_action", _named("perform_action", run))
