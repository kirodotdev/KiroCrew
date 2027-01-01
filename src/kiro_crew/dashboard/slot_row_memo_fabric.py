"""What a slot-list pass keeps of each chat: Runtime Fabric behaviour.

Loaded only with the Runtime Fabric switch on. With it off a pass that shows text as
written keeps nothing, exactly as on main.

Kept here, for as long as its chat lives: the three memos of a row (``slot_row_memo`` and
``slots_frame._slot_link_projection``) for a pass that shows every text as written: the
owner's own list while redaction is off, which is the default. ``display_redaction_stamp``
is ``None`` for such a pass, since nothing in it says that redaction stood down;
:func:`as_written_stamp` says just that. Any change of the setting, whoever makes it, ends
them, and no other reader has a stamp that finds them. The fourth memo of a row, its
source-link chips, holds nothing that redaction touches and stays the slot's own.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from kiro_crew import redaction_seams
from kiro_crew.security.redaction_switch import bypassed_in, credential_pass_bypassed

if TYPE_CHECKING:
    from kiro_crew.dashboard.slot_row_memo import RowMemoContext
    from kiro_crew.dashboard.state import DashboardState

#: What :func:`as_written_stamp` begins with. A stamp of ``display_redaction_stamp`` begins
#: with a number, so a masked text and one as written never have equal keys.
_AS_WRITTEN = "as written"


def as_written_stamp() -> tuple[object, ...] | None:
    """What the memos of a pass that shows every text as written are keyed on, or ``None``.

    ``None`` for every other reader: a teammate, an app and whatever their requests start
    (``always_scan``), and the owner's Files view while redaction is on. The second part
    moves with each change of the setting, so a memo made before one is never read after
    it. The third tells the owner's running turn from the rest of the gateway: a channel id
    that reads as a credential is drawn with its tail in the one and without it in the other.
    """
    if redaction_seams.published_off() and bypassed_in(redaction_seams.CHAT):
        return (_AS_WRITTEN, redaction_seams.generation(), credential_pass_bypassed())
    return None


#: The as-written memos of each chat (summary, title, channel rows), for the passes outside
#: the owner's running turn and for those inside it. Apart from the slot's own fields, which
#: hold the masked ones: an owner's pass and a teammate's run in turn, and in one place each
#: would take the other's memos away.
_as_written: dict[object, WeakKeyDictionary[Any, tuple[Any, Any, Any]]] = {
    False: WeakKeyDictionary(),
    True: WeakKeyDictionary(),
}
_NOTHING_KEPT = (None, None, None)


def row_builder(state: DashboardState, ctx: RowMemoContext | None) -> Callable[..., dict]:
    """What builds the rows of the pass that runs with *ctx*: ``state.serialize_slot``, and
    around it, in a pass that shows text as written, that pass's own memos on the slot."""
    if not redaction_seams.published_off():
        for kept in _as_written.values():
            kept.clear()
    if ctx is None or ctx.redaction[0] != _AS_WRITTEN:
        return state.serialize_slot
    stamp = ctx.redaction
    memos = _as_written[stamp[2]]

    def build(slot: Any, **audience: bool) -> dict:
        if as_written_stamp() != stamp:
            # The setting changed since the pass began. Its stamp finds no memo in the slot's
            # own fields, and what it leaves there nothing finds.
            return state.serialize_slot(slot, **audience)
        masked = slot._row_summary_memo, slot._row_redacted_memo, slot._slot_links_memo
        slot._row_summary_memo, slot._row_redacted_memo, slot._slot_links_memo = memos.get(
            slot, _NOTHING_KEPT
        )
        try:
            return state.serialize_slot(slot, **audience)
        finally:
            memos[slot] = slot._row_summary_memo, slot._row_redacted_memo, slot._slot_links_memo
            slot._row_summary_memo, slot._row_redacted_memo, slot._slot_links_memo = masked

    return build
