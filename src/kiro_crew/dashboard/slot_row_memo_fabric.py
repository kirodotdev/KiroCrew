"""What a slot-list pass keeps of each chat: Runtime Fabric behaviour.

Loaded only with the Runtime Fabric switch on. With it off a pass that shows text as
written keeps nothing, and every pass walks all rows of every chat, exactly as on main.

Two things are kept here, each for as long as its chat lives:

* The three memos of a row (``slot_row_memo`` and ``slots_frame._slot_link_projection``)
  for a pass that shows every text as written: the owner's own list while redaction is off,
  which is the default. ``display_redaction_stamp`` is ``None`` for such a pass, since
  nothing in it says that redaction stood down; :func:`as_written_stamp` says just that.
  Any change of the setting, whoever makes it, or of the platform's policy ends them, and
  no other reader has a stamp that finds them. The fourth memo of a row, its source-link
  chips, holds nothing that redaction touches and stays the slot's own.
* What the walks over all rows of a chat give (:func:`cut_turn_end`, :func:`durable_rows`,
  :func:`prompt_ts`), for every pass. A row added, edited or removed ends it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from kiro_crew import redaction_seams
from kiro_crew.dashboard import cut_turn
from kiro_crew.dashboard.slot_row_memo import ROW_MEMO, RowMemoContext
from kiro_crew.security.redaction import _token_param_exempt_prefixes
from kiro_crew.security.redaction_switch import bypassed_in, credential_pass_bypassed

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

#: What :func:`as_written_stamp` begins with. A stamp of ``display_redaction_stamp`` begins
#: with a number, so a masked text and one as written never have equal keys.
_AS_WRITTEN = "as written"


def as_written_stamp() -> tuple[object, ...] | None:
    """What the memos of a pass that shows every text as written are keyed on, or ``None``.

    ``None`` for every other reader: a teammate, an app and whatever their requests start
    (``always_scan``), and the owner's Files view while redaction is on. The second part
    moves with each change of the setting, so a memo made before one is never read after
    it. The third tells the owner's running turn from the rest of the gateway: outside that
    turn a credential in the target of a channel link is masked whatever the setting. The
    fourth is what the platform's policy takes out of that: addresses whose token is public.
    """
    if redaction_seams.published_off() and bypassed_in(redaction_seams.CHAT):
        return (
            _AS_WRITTEN,
            redaction_seams.generation(),
            credential_pass_bypassed(),
            _token_param_exempt_prefixes(),
        )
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
    if ctx is None or ctx.redaction[0] != _AS_WRITTEN:
        return state.serialize_slot
    stamp = ctx.redaction
    memos = _as_written[stamp[2]]

    def build(slot: Any, **audience: bool) -> dict:
        if as_written_stamp() != stamp:
            # The setting or the policy changed since the pass began: the rest of the pass
            # keeps nothing. What it left on the slot, another pass that began under the same
            # stamp would find here, and show after redaction was turned on.
            ROW_MEMO.set(None)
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


#: Per chat: its rows when they were last walked (``_dirty_gen``, their number, the newest
#: one), and what each walk over them gave.
_walks: WeakKeyDictionary[Any, tuple[int, int, Any, dict[str, Any]]] = WeakKeyDictionary()


def _walked(slot: Any, rows: Sequence[Any]) -> dict[str, Any]:
    """What the walks over *rows* gave since *slot*'s rows last changed.

    A row added or removed changes the number of rows or the newest one, and an edit moves
    ``_dirty_gen``, or a restart would lose it. What is edited without that decides nothing
    kept here: the order of the queued rows, the state of a card, what a running turn writes
    on its own tool rows. Whether a turn was cut short (``is_turn_interrupted``) reads the
    last of these, so each pass asks that again. None of it depends on who reads.
    """
    newest = rows[-1] if rows else None
    held = _walks.get(slot)
    if held is None or held[0] != slot._dirty_gen or held[1] != len(rows) or held[2] is not newest:
        held = _walks[slot] = (slot._dirty_gen, len(rows), newest, {})
    return held[3]


def cut_turn_end(slot: Any, rows: list[dict[str, Any]]) -> int | None:
    """``cut_turn.cut_turn_end(rows)``, where ``None`` is kept until *slot*'s rows change.

    The place of a cut turn is not kept: it counts the queued rows before it, and a reorder
    of the queue moves those. Only a chat that waits for Resume below a wake-up has one.
    """
    walked = _walked(slot, rows)
    if "no_cut_turn" in walked:
        return None
    end = cut_turn.cut_turn_end(rows)
    if end is None:
        walked["no_cut_turn"] = True
    return end


def durable_rows(slot: Any, rows: list[dict[str, Any]], transient_roles: frozenset[str]) -> int:
    """How many of *rows* have no transient role, counted again only when they changed."""
    walked = _walked(slot, rows)
    if "durable_rows" not in walked:
        walked["durable_rows"] = sum(1 for row in rows if row.get("role") not in transient_roles)
    return walked["durable_rows"]


def prompt_ts(slot: Any, rows: list[dict[str, Any]], prompt_roles: frozenset[str]) -> str:
    """When the newest of *rows* with a prompt's role was written, looked for again only when
    they changed: in a long turn that row is as far up as the turn is long."""
    walked = _walked(slot, rows)
    if "prompt_ts" not in walked:
        asked = (row.get("ts") or "" for row in reversed(rows) if row.get("role") in prompt_roles)
        walked["prompt_ts"] = next(asked, "")
    return walked["prompt_ts"]
