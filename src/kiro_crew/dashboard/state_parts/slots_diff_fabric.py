"""Added rows in a ``slots_diff`` delta (``slot_diff.2``): Runtime Fabric behaviour.

Loaded only with the Runtime Fabric switch on, from ``slots_diff.send_slot_diffs``.
A socket that declared ``slot_diff.2`` (``SLOT_DIFF_ADDS_WS_FLAG``, set only on) gets
``added``: rows that joined the end of the list, in order (a new slot is appended to
``_slots``; a row taken out and put back is in ``removed`` and in ``added``). Any other
reorder is a full frame. A ``slot_diff.1``-only socket gets main's delta, so for it a
list that gained a row is a full frame, as before.
"""

from __future__ import annotations

import json

from kiro_crew.dashboard.state_parts import slots_diff
from kiro_crew.dashboard.state_parts.slots_diff import (
    FULL_FRAME_REASONS,
    DiffBase,
    _diff_frame_text,
)

#: A delta: changed rows, removed keys, moved envelope fields, rows added at the end.
_Delta = tuple[list[tuple[str, str]], list[str], list[tuple[str, str]], list[tuple[str, str]]]


def _delta_with_adds(
    base: DiffBase, keys: list[str], texts: list[str], envelope: dict[str, str]
) -> _Delta | str:
    """``(changed rows, removed keys, moved envelope fields, added rows)`` from *base*.

    The list is the base's rows that stayed, in the base's order, followed by the
    added rows: a new slot joins the end of ``_slots``. A row that moved to the end
    (taken out and put back) is both removed and added; so is every row after the
    first one that breaks the base's order. Returns the
    :data:`FULL_FRAME_REASONS` reason instead when only a full frame can say it.
    """
    if list(envelope) != list(base.envelope):
        return "envelope_keys"
    if len(set(keys)) != len(keys):
        return "rows_added_or_moved"
    position = {key: index for index, key in enumerate(base.keys)}
    kept: set[str] = set()
    last = -1
    tail = len(keys)
    for index, key in enumerate(keys):
        at = position.get(key, -1)
        if at <= last:
            # New, or before a row already kept: this row and every one after it
            # are added at the end.
            tail = index
            break
        kept.add(key)
        last = at
    removed = [key for key in base.keys if key not in kept]
    rows = [(key, text) for key, text in zip(keys[:tail], texts[:tail]) if base.rows[key] != text]
    added = list(zip(keys[tail:], texts[tail:]))
    moved = [(field, text) for field, text in envelope.items() if base.envelope[field] != text]
    return rows, removed, moved, added


def _adds_frame_text(
    base_seq: int,
    seq: int,
    rows: list[tuple[str, str]],
    removed: list[str],
    moved: list[tuple[str, str]],
    added: list[tuple[str, str]],
) -> str:
    """The ``slots_diff`` frame with ``added``, as ``json.dumps`` would write it."""
    main = _diff_frame_text(base_seq, seq, rows, removed, moved)
    add_parts = ", ".join(f'{{"key": {json.dumps(key)}, "row": {text}}}' for key, text in added)
    tail = f', "seq": {seq}}}}}'
    return main[: -len(tail)] + f', "added": [{add_parts}]' + tail


def delta_messages(
    base: DiffBase | None,
    seq: int,
    keys: list[str],
    texts: list[str],
    envelope: dict[str, str],
    full_len: int,
) -> tuple[str | None, str, tuple[str | None, str]]:
    """``(diff_msg, reason)`` for a ``slot_diff.1`` socket, and the same pair for a
    ``slot_diff.2`` one. A message is None where the socket gets the full frame,
    and the reason says why."""
    if base is None:
        return None, "no_base", (None, "no_base")
    delta = _delta_with_adds(base, keys, texts, envelope)
    if isinstance(delta, str):
        return None, delta, (None, delta)
    changed, removed, moved, added = delta
    adds_msg: str | None = _adds_frame_text(base.seq, seq, changed, removed, moved, added)
    adds_reason = "no_base"
    if len(adds_msg) > full_len * slots_diff._MAX_DIFF_SHARE:
        adds_msg, adds_reason = None, "over_share"
    if added:
        return None, "rows_added_or_moved", (adds_msg, adds_reason)
    diff_msg: str | None = _diff_frame_text(base.seq, seq, changed, removed, moved)
    if len(diff_msg) > full_len * slots_diff._MAX_DIFF_SHARE:
        return None, "over_share", (adds_msg, adds_reason)
    return diff_msg, "no_base", (adds_msg, adds_reason)


def pick_adds(
    adds: tuple[str | None, str], base: DiffBase | None, view: str, held: object, full_msg: str
) -> str:
    """The frame a ``slot_diff.2`` socket gets; counts why when it is the full one."""
    adds_msg, why = adds
    if adds_msg is not None and base is not None and held == (view, base.seq):
        return adds_msg
    FULL_FRAME_REASONS[why if adds_msg is None else "no_base"] += 1
    return full_msg
