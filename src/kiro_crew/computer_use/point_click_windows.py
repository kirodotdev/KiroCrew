"""The Windows half of a coordinate ``auto`` click: the roles, the rung, the wording.

:mod:`point_click` turns a coordinate ``auto`` click into the indexed control under the
point, for a backend that names the roles it may press, and :mod:`point_hit_windows`
finds that control with UI Automation's own hit test. This module holds the rest of what
is Windows-specific about it, so :mod:`windows_driver` only delegates:

* **The roles are the coordinate-independent UIA control types**: controls whose
  whole rect means one action, wherever inside it the point falls. A ``Slider``, an
  ``Edit`` or a ``Document`` is left out, because there the point itself carries
  meaning (a value, a caret position) that a pattern call cannot reproduce. The hit
  test climbs from an ``Edit`` to the control around it (a list row's name cell selects
  the row) and refuses at the others. Every name is one of
  ``snapshot_windows.CONTROL_TYPE_ROLES``.
* **A single click on a ``ListItem`` or ``TreeItem`` selects it**
  (``SelectionItem.Select``) and never runs ``Invoke``. An item's ``Invoke`` is
  commonly its open action (Explorer opens the file), so the driver's ladder, which
  tries ``Invoke`` first, would turn a single click into an open. An item without the
  selection pattern refuses rather than falling onto the ladder. A double click on an
  item, and any click on another role, runs the driver's existing ladder.
* **The result names the index, the control, the rung and the point**, so the model
  learns which control its coordinate reached and what pressing it did.

No native library is touched here: the pattern calls stay in the driver and
:mod:`windows_ffi`.
"""

from __future__ import annotations

from dataclasses import replace

from kiro_crew.computer_use.point_click import describe
from kiro_crew.computer_use.types import DriverResult, ElementRec

POINT_CLICK_ROLES: frozenset[str] = frozenset(
    {
        "Button",
        "CheckBox",
        "RadioButton",
        "MenuItem",
        "ListItem",
        "TreeItem",
        "TabItem",
        "Hyperlink",
        "SplitButton",
    }
)

#: The roles a single click selects rather than presses.
SELECT_ROLES: frozenset[str] = frozenset({"ListItem", "TreeItem"})

#: The rung's name, as the driver's ladder spells it in a result.
RUNG_SELECT = "SelectionItem.Select"

ERR_NO_SELECT = (
    "element {index} in {app} is a list or tree item without a selection pattern, so a "
    "single click there cannot be performed without the real cursor. Name click_method "
    "'global' to move it, or address another control by element_index"
)

POINT_RESULT = "{text}, the control under ({x}, {y})"


def selects(rec: ElementRec, count: int) -> bool:
    """Whether a click of *count* on *rec* is a select rather than the press ladder."""
    return count == 1 and rec.role in SELECT_ROLES


def named(result: DriverResult, rec: ElementRec, x: float, y: float) -> DriverResult:
    """*result* naming the control *rec* and the point it was resolved from, when it landed.

    The control's role and title follow its index (``pressed element 48 (ListItem
    'System') via SelectionItem.Select``), because the model gave only a coordinate. A
    refusal is left as it is: it already names the element and why nothing landed.
    """
    if not result.ok:
        return result
    subject = f"element {rec.index}"
    text = result.text.replace(subject, f"{subject} ({describe(rec.role, rec.title)})", 1)
    return replace(result, text=POINT_RESULT.format(text=text, x=int(x), y=int(y)))


__all__ = [
    "ERR_NO_SELECT",
    "POINT_CLICK_ROLES",
    "POINT_RESULT",
    "RUNG_SELECT",
    "SELECT_ROLES",
    "named",
    "selects",
]
