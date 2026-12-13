"""An action's refreshed tree sent as the rows that changed, behind ``refresh_diff``.

Every mutating action answers with its window walked again. With
``computer_use.refresh_diff`` on (default off), and on a backend that declares
:attr:`~kiro_crew.computer_use.backend.ComputerUseBackend.diffs_refresh`, that refresh
lists only the rows that changed since the lines this session was last shown of the
window, when every rule below holds. Otherwise the whole tree goes, as before:

* the same window, walked with the same node, depth and text budgets;
* both renders complete (:class:`~kiro_crew.computer_use.render.TreeLines`): no walk
  or response cut, and redaction left each render's line count alone, so each line
  is cut from the redacted text the model was shown;
* every index in both keeps its role, subrole and depth; rows are only added after
  the last row or removed from the end; the window line is unchanged; no trailer
  line went away;
* at least one row changed, the reply is at most :data:`MAX_SHARE` of the whole
  tree's length, and at most :data:`MAX_IN_A_ROW` replies in a row are changed rows.

While a changed-rows reply can follow, that is with the key on and on such a backend,
a whole refreshed tree is headed by :data:`REPLACED`. Otherwise a refreshed tree is the
whole tree alone. The computer_get_state and launch trees are always whole.

The lines a session was shown live on the window's own cache entry (``index``), so
the TTL, ``end_turn``, a drift drop and a backend reset drop them with the snapshot,
and the session compaction owner drops a session's through ``index.forget_shown``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kiro_crew.computer_use import service
from kiro_crew.computer_use.types import TOOL_GET_STATE

if TYPE_CHECKING:
    from kiro_crew.computer_use.render import RenderedTree, TreeLines
    from kiro_crew.computer_use.types import Snapshot, SnapshotRequest

#: Heads a whole refreshed tree while :func:`on`: an index from before it may now name
#: another row.
REPLACED = "This tree replaces every earlier one of this window: act only on its indices."
#: Heads a changed-rows refresh, where the tree would be.
ONLY_CHANGED = (
    "Only the rows that changed since this window's last state follow (~ changed, "
    "+ added). Every other row and index is as shown before; if you are unsure what a "
    "row holds, call {tool}."
)
CHANGED_ROW = "~ {line}"
ADDED_ROW = "+ {line}"
GONE_ROWS = "Rows {first} to {last} are gone; their indices are refused."
GONE_ROW = "Row {index} is gone; its index is refused."
#: The longest a changed-rows reply may be, as a share of the whole tree's length.
MAX_SHARE = 0.6
#: How many changed-rows replies may follow one another before a whole tree.
MAX_IN_A_ROW = 5
#: The ``computer_use`` config key that turns it on.
CONFIG_KEY = "refresh_diff"
#: The focus line's place in :attr:`TreeLines.trailer`. It is always sent, changed or not.
_FOCUS_SLOT = 1


@dataclass(frozen=True)
class Shown:
    """The lines one session was shown of one walk of one window."""

    #: ``Snapshot.key``: the window the walk read.
    window: str
    #: The walk's node, depth and text budgets.
    budget: tuple[int, int, int]
    #: ``(index, role, subrole, depth)`` of each row, in the order of ``lines.rows``.
    rows: tuple[tuple[int, str, str, int], ...]
    lines: "TreeLines"
    #: How many changed-rows replies in a row ended at this one.
    streak: int = 0


def on(svc: "service.ComputerUseService") -> bool:
    """Whether a refresh on *svc*'s backend may be sent as its changed rows.

    Off unless the backend declares ``diffs_refresh`` and the config key is a literal
    ``true``: a missing or unparseable value keeps the whole tree.
    """
    if getattr(svc.backend, "diffs_refresh", False) is not True:
        return False
    return getattr(service._config_section(), CONFIG_KEY, False) is True


def keep(
    svc: "service.ComputerUseService",
    snap: "Snapshot",
    tree: "RenderedTree",
    *,
    session_key: str,
) -> None:
    """Cache what *tree* showed of *snap*: its rows when it was cut, its lines when whole."""
    if tree.shown is not None:
        svc.index.keep_shown(snap, tree.shown, session_key=session_key)
        return
    lines, budget = tree.lines, snap.walk_budget
    if lines is None or budget is None or not on(svc):
        return
    shown = Shown(
        window=snap.key,
        budget=_budget(budget),
        rows=tuple((rec.index, rec.role, rec.subrole, rec.depth) for rec in snap.elements),
        lines=lines,
    )
    svc.index.remember(snap, shown, session_key=session_key)


def refreshed(
    svc: "service.ComputerUseService",
    snap: "Snapshot",
    full: str,
    before: "Shown | None",
    *,
    session_key: str,
) -> str:
    """*snap*'s refreshed tree as the reply carries it.

    *full* is the whole rendered tree and *before* the lines this session was shown of
    the window before the action (``None`` for a refresh that must stay whole). *full*
    alone unless :func:`on`; then the changed rows when every rule holds, else *full*
    under :data:`REPLACED`.
    """
    if not on(svc):
        return full
    # Lines of this very walk are kept only while the key is on (``keep``).
    after = svc.index.shown(snap.key, session_key=session_key, of=snap)
    if before is not None and after is not None:
        text = _changed_rows(before, after, full)
        if text is not None:
            streak = replace(after, streak=before.streak + 1)
            svc.index.remember(snap, streak, session_key=session_key)
            return text
    return f"{REPLACED}\n{full}"


def _changed_rows(before: Shown, after: Shown, full: str) -> "str | None":
    """The changed-rows reply from *before* to *after*, or ``None`` when a rule fails."""
    if before.streak >= MAX_IN_A_ROW or not full.startswith(after.lines.body):
        return None
    same = (before.window, before.budget, before.lines.head)
    if same != (after.window, after.budget, after.lines.head):
        return None
    common = min(len(before.rows), len(after.rows))
    if before.rows[:common] != after.rows[:common]:
        return None
    was, now = before.lines.rows, after.lines.rows
    lines = [CHANGED_ROW.format(line=now[i]) for i in range(common) if was[i] != now[i]]
    lines.extend(ADDED_ROW.format(line=line) for line in now[common:])
    if len(before.rows) > common:
        first, last = before.rows[common][0], before.rows[-1][0]
        if first == last:
            lines.append(GONE_ROW.format(index=first))
        else:
            lines.append(GONE_ROWS.format(first=first, last=last))
    if not lines:
        return None
    for slot, (old, new) in enumerate(zip(before.lines.trailer, after.lines.trailer)):
        if old and not new:
            return None
        if new and (new != old or slot == _FOCUS_SLOT):
            lines.append(new)
    head = ONLY_CHANGED.format(tool=TOOL_GET_STATE)
    text = "\n".join((head, *lines)) + full[len(after.lines.body) :]
    return text if len(text) <= MAX_SHARE * len(full) else None


def _budget(req: "SnapshotRequest") -> tuple[int, int, int]:
    """The parts of a walk's budget that decide which rows it shows and how."""
    return (req.max_nodes, req.max_depth, req.text_limit)
