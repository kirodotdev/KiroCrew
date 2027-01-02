"""Open a page tab that names no action of ``PRESS_LADDER``.

Firefox names the action of a tab in its own strip ``switch``, and Chromium ``dodefault``, which
it puts on nearly every part: it means a press on a tab alone. A GTK 3 tab names no action, and
its list opens it (``Selection.SelectChild``) by the tab's number. That number counts only when
the list names this very tab under it. What the list reports then (``IsChildSelected``) is the
readback, since GTK answers True to the request also when the app kept its page.

Only page tabs. A row or a cell that its list selects can join other chosen ones, and a click on
it may open it.
"""

from __future__ import annotations

from collections.abc import Callable

from kiro_crew.computer_use.atspi_actions import (
    ERR_ACTION_REFUSED,
    _unconfirmed,
    do_ladder,
    refuse_disabled,
)
from kiro_crew.computer_use.atspi_tree import (
    IFACE_ACCESSIBLE,
    AtspiAppUnresponsive,
    AtspiClient,
    Node,
    Ref,
    _call,
    _first_bool,
    _first_int,
    _one_ref,
)
from kiro_crew.computer_use.types import (
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    ComputerUseError,
    EffectFact,
)
from kiro_crew.dbus_client import DBusConnectionLost, DBusRemoteError, DBusTimeout

IFACE_SELECTION = "org.a11y.atspi.Selection"
#: What a tab of a browser's own strip names its press.
TAB_LADDER: tuple[str, ...] = ("switch", "dodefault")
SELECT_CHILD = "SelectChild"
#: How long the list may take in all to report the tab as the open one, its last answer included.
OPEN_SETTLE_SECS = 0.05
#: How often it is asked, and how long it has for an answer at the last time.
OPEN_POLL_SECS = 0.005

ERR_TAB_NOT_OPENED = (
    "element {index} in {app} did not open: its tab list does not report it as selected. The app "
    "may want something done on the open tab first. Look with computer_get_state before you try "
    "again"
)


def open_tab(
    client: AtspiClient,
    ref: Ref,
    node: Node,
    *,
    toolkit: tuple[str, str],
    surface: str,
    verb: str,
    index: int,
    app_label: str,
    deadline: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> tuple[str | None, EffectFact | None]:
    """What opened page tab *ref*, and what its list read back. Two ``None``: nothing was sent."""
    name = do_ladder(
        client,
        ref,
        node,
        TAB_LADDER,
        toolkit=toolkit,
        verb=verb,
        index=index,
        app_label=app_label,
        deadline=deadline,
    )
    kit, version = toolkit
    gtk3 = (kit.strip().lower(), version.strip().split(".", 1)[0]) == ("gtk", "3")
    if name is not None or not gtk3:
        return name, None
    # Its list would open it all the same.
    refuse_disabled(node, toolkit=toolkit, verb=verb, index=index, app_label=app_label)
    try:
        reply = client.call(ref, IFACE_ACCESSIBLE, "GetIndexInParent", deadline=deadline)
        number = _first_int(reply)
        parent = client.get_property(ref, IFACE_ACCESSIBLE, "Parent", deadline=deadline)
        tabs = _one_ref((parent,))
        if number is None or tabs is None or tabs.bus != ref.bus:
            return None, None
        at = ("i", (number,))
        before = client.call(tabs, IFACE_SELECTION, "IsChildSelected", *at, deadline=deadline)
        # Last: a tab that is moved or closed during a read leaves its number to another one.
        child = client.call(tabs, IFACE_ACCESSIBLE, "GetChildAtIndex", *at, deadline=deadline)
    except DBusRemoteError:
        return None, None
    except DBusTimeout:
        raise AtspiAppUnresponsive(app_label) from None
    was_open = _first_bool(before)
    if _one_ref(child) != ref or was_open is None:
        return None, None
    try:
        client.call(tabs, IFACE_SELECTION, SELECT_CHILD, *at, deadline=deadline)
    except DBusTimeout:
        raise _unconfirmed(app_label, verb) from None
    except DBusRemoteError:
        raise ComputerUseError(
            ERR_ACTION_REFUSED.format(verb=verb, index=index, app=app_label)
        ) from None
    asked = [
        _call(tabs, IFACE_SELECTION, "IsChildSelected", *at),
        _call(tabs, IFACE_ACCESSIBLE, "GetChildAtIndex", *at),
    ]
    give_up = min(deadline, clock() + OPEN_SETTLE_SECS)
    try:
        while True:
            selected, child = client.batch(asked, deadline=give_up)
            # None without an answer, and when the number is another tab's now: the window may
            # have closed with the press, and a "+" tab puts a new one in its own place.
            is_open = _first_bool(selected) if _one_ref(child) == ref else None
            left = give_up - OPEN_POLL_SECS - clock()
            if is_open or left <= 0:
                break
            sleep(min(OPEN_POLL_SECS, left))
    except DBusConnectionLost:
        is_open = None  # The app answered the press. The next call opens a new connection.
    if is_open is False:
        raise ComputerUseError(ERR_TAB_NOT_OPENED.format(index=index, app=app_label))
    readback = READBACK_UNCHANGED if was_open else READBACK_MATCHED
    if is_open is None:
        readback = READBACK_INCONCLUSIVE
    return SELECT_CHILD, EffectFact(readback, same_handle=True, surface=surface)
