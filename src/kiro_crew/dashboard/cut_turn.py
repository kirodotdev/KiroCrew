"""The turn a crash or a restart cut: where it is, and the prompt that goes on with it.

The harness stores a prompt only once its turn is under way, so a turn cut by the
process dying can be missing from the conversation ``session/load`` restores, and a
natively resumed session gets no Kiro Crew replay. The prompt of a Resume then carries
that turn, or the model answers the message before it.

A reminder of the chat or a webhook message that waited while the gateway was down runs
as a turn of its own right after the start. Its answer is not the answer of the cut turn,
so ``is_turn_interrupted``, which reads the newest turn, says "finished" while the chat
still says "resume to continue". Until the person resumes or writes again,
:func:`cut_turn_end` finds that turn. Its dashboard twin is ``cutTurnBelowWakes`` in
``website/src/store/chat/selectors.ts``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.scheduling import idle, pause_stops

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot

logger = logging.getLogger(__name__)

#: On the queue entry of a retry, and of a Resume that goes below wake-ups, and so on its
#: row: the key that names the turn it goes on with (:func:`resume_meta`).
RETRY_META_KEY = "cutTurn"


def _row_key(row: dict[str, Any]) -> str:
    # circular import: the dashboard state imports the turn code.
    from kiro_crew.dashboard.state import row_mid

    return row_mid(row) or str(row.get("ts") or "")


def _mark(row: dict[str, Any] | None) -> str:
    """The key of the turn that *row*, a Resume or its retry, names; ``""`` for none."""
    meta = (row or {}).get("meta")
    marked = meta.get(RETRY_META_KEY) if isinstance(meta, dict) else None
    return marked if isinstance(marked, str) else ""


def _goes_on_with(slot: _ChatSlot, row: dict[str, Any] | None) -> str:
    """The key of the owed turn the continuation *row* goes on with, or ``""``.

    One that is marked goes on with that turn. The retry of another request carries no
    mark and owes nothing here. A Resume without a mark goes on with the turn the slot
    still owes.
    """
    # circular import: the runner imports this module.
    from kiro_crew.dashboard import chat_runner

    if marked := _mark(row):
        return marked
    runner: Any = chat_runner  # it binds its owners' names at runtime
    meta = (row or {}).get("meta")
    retry = isinstance(meta, dict) and runner._RECOVERY_TURN_META_KEY in meta
    return "" if retry else slot._owed_cut_turn[0]


def _ran_for(
    slot: _ChatSlot, row: dict[str, Any] | None, *, continuation: bool, carried: bool
) -> str:
    """The key of the owed turn that a turn ran for; ``""`` for a newer request.

    One whose prompt *carried* the block ran for it, also the automatic recovery of a
    lost connection, whose own row has no mark.
    """
    if carried:
        return slot._owed_cut_turn[0]
    return _goes_on_with(slot, row) if continuation else ""


def retry_meta(
    slot: _ChatSlot, row: dict[str, Any] | None, *, continuation: bool, carried: bool = False
) -> dict[str, str]:
    """The mark the retry of a *continuation* turn takes along; nothing for another turn."""
    key = _ran_for(slot, row, continuation=continuation, carried=carried)
    return {RETRY_META_KEY: key} if key else {}


#: ``meta.kind`` of the row a restart or a close leaves under the turn it cut
#: (``slot_persistence.turn_marker``; ``test_cut_turn.py`` pins them equal).
_CUT_KINDS = frozenset({"gateway_restart_interruption", "chat_close_interruption"})

#: Inject kinds a schedule or a program outside the chat sends: none is the person's
#: answer to the cut turn, and none goes on with its work.
_WAKE_INJECT_KINDS = frozenset({"cron", "webhook", "resource"})

#: How the event id of a wake-up the chat set for itself begins, all that
#: ``scheduling.chat_wakes._prefix_of`` gives. A person's message from a chat app carries an
#: inbox id too, so an id alone does not say "wake-up". ``isWakeRow`` in
#: ``website/src/store/chat/selectors.ts`` reads the same ones.
_WAKE_ID_PREFIXES = ("sch_", idle.ID_PREFIX, pause_stops.ID_PREFIX)


def _is_wake_row(row: dict[str, Any]) -> bool:
    """Whether *row* opened a turn no person asked for: a wake-up or a program's message."""
    meta = row.get("meta")
    if not isinstance(meta, dict) or not row.get("content"):
        return False
    if row.get("role") == "inject":
        return meta.get("injectKind") in _WAKE_INJECT_KINDS
    took = meta.get("inboxDeliveryId")
    ids = took if isinstance(took, list) else [took]
    return (
        row.get("role") == "user"
        and bool(ids)
        and all(isinstance(one, str) and one.startswith(_WAKE_ID_PREFIXES) for one in ids)
    )


def cut_turn_end(rows: list[dict[str, Any]]) -> int | None:
    """Where the cut turn under the newest wake-ups ends in *rows*, or ``None``.

    The index past its interruption row, so ``rows[:end]`` is the transcript as the
    restart left it. A Resume that failed is passed, and so is a wake-up that a second
    restart cut, with its own Resume. ``None`` when no wake-up followed the cut turn, or
    when anything else did: a message, a Resume of it that settled it, a Stop, a loop's
    cycle, a sub-agent's report.
    """
    # circular import: the dashboard state imports the slot projection, which reads this.
    # As a module: a ``from`` import would probe the facade once for each chat of the list.
    import kiro_crew.dashboard.state as _st

    woken = False
    settled = False  # whether a Resume without a mark settled the turn right above it
    end: int | None = None
    upto = len(rows)  # where the turn being read ends
    for i in range(len(rows) - 1, -1, -1):
        row = rows[i]
        role = row.get("role")
        meta = row.get("meta")
        meta = meta if isinstance(meta, dict) else {}
        if role == "error":
            if woken and not settled and end is None and meta.get("kind") in _CUT_KINDS:
                end = i + 1
        elif _is_wake_row(row):
            # An interruption or a Resume found so far is this wake-up's, not the turn's below.
            woken, settled, end, upto = True, False, None, i
        elif role in ("user", "nudge", "subagent") or _st.is_stop_event_row(row):
            return end
        elif role == "inject":
            kind = meta.get("injectKind")
            if kind in _st.TURN_OPENING_INJECT_KINDS:
                return end
            if kind not in ("recovery", "user_replay") or end is not None:
                continue
            if not _st.is_turn_interrupted(rows[i:upto]):
                if _mark(row):
                    return None
                settled = True
    return end


def offered_above_cut(rows: list[dict[str, Any]], end: int | None, options_ts: str) -> bool:
    """Whether the reply that offers the choices *options_ts* is not newer than the cut turn.

    *end* is :func:`cut_turn_end`. A wake-up that wrote no reply leaves that older reply as
    the newest one, but its choices belong to the turn that waits for Resume.
    """
    return end is not None and not any(
        row.get("role") == "assistant" and str(row.get("ts") or "") == options_ts
        for row in rows[end:]
    )


def rows_to_continue(rows: list[dict[str, Any]], *, below_wakes: bool) -> list[dict[str, Any]]:
    """*rows* up to the end of the turn a Resume goes on with.

    Only a person's press goes *below_wakes*, to the turn they still wait for. One that
    the gateway or an agent starts goes on with the newest turn; when that is itself a
    Resume that was cut, with the turn it names.
    """
    if below_wakes and (end := cut_turn_end(rows)) is not None:
        return rows[:end]
    if marked := _newest_mark(rows):
        return _through_turn(rows, marked)[1] or rows
    return rows


def _newest_mark(rows: list[dict[str, Any]]) -> str:
    """The mark of a Resume in the newest turn of *rows*; ``""`` for none."""
    # circular import: the dashboard state and the context builder import the turn code.
    from kiro_crew.context_assembly.replay import opens_turn
    from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

    for row in reversed(rows):
        if marked := _mark(row):
            return marked
        if opens_turn(row, TURN_OPENING_INJECT_KINDS):
            break
    return ""


def resume_meta(rows: list[dict[str, Any]], turn: list[dict[str, Any]]) -> dict[str, str]:
    """The mark of a Resume that goes on with *turn* (:func:`rows_to_continue`): none for
    the newest turn of *rows*, which a Resume without a mark means.

    The key of the turn's opener, or of its last row when the window starts after the
    opener: such a turn ends at the row a restart or a close left under it. No turn opens
    at that row, so the mark selects no rows (:func:`rows_to_continue`). The Resume of a
    Resume keeps its mark when it goes on with the whole window, and below a wake-up only
    a mark that names no opener in the window: the rows an opener's key selects end above
    the wake-up, without a steer into the cut Resume.
    """
    if len(turn) < len(rows):
        carried = _newest_mark(turn)
        if carried and not _through_turn(turn, carried)[0]:
            key = carried
        else:
            key = _through_turn(turn, "")[0] or _row_key(turn[-1])
    else:
        key = _newest_mark(rows)
    return {RETRY_META_KEY: key} if key else {}


def rows_above(rows: list[dict[str, Any]], row: dict[str, Any] | None) -> list[dict[str, Any]]:
    """*rows* above *row*, the Resume's own, found by identity; all of them without one."""
    for i in range(len(rows) - 1, -1, -1):
        if rows[i] is row:
            return rows[:i]
    return rows


def _through_turn(rows: list[dict[str, Any]], key: str) -> tuple[str, list[dict[str, Any]]]:
    """*rows* up to the end of the turn *key* opened, or of the newest turn for no *key*.

    With the key of that turn's opener; ``("", [])`` when the window does not hold it.
    """
    # circular import: the dashboard state and the context builder import the turn code.
    from kiro_crew.context_assembly.replay import opens_turn
    from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

    end = len(rows)
    for i in range(len(rows) - 1, -1, -1):
        if opens_turn(rows[i], TURN_OPENING_INJECT_KINDS):
            if not key or _row_key(rows[i]) == key:
                return _row_key(rows[i]), rows[:end]
            end = i
    return "", []


def _resumed_rows(key: str, turn: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows the block of *turn*, the rows through the turn *key* opened, is built from.

    When that turn opens at a wake-up below which a Resume marked with another turn went
    on, they are that turn's rows and then the Resume's, without the wake-up's own, down a
    chain of such Resumes; none when the window does not hold that turn. A retry marked
    with the wake-up's own key leaves its rows as they are.
    """
    tail: list[dict[str, Any]] = []
    while key:
        start = next((i for i in range(len(turn) - 1, -1, -1) if _row_key(turn[i]) == key), None)
        if start is None or not _is_wake_row(turn[start]):
            break
        for resumed in range(start + 1, len(turn)):
            marked = _mark(turn[resumed])
            if marked and marked != key:
                key, earlier = _through_turn(turn[:start], marked)
                if not key:
                    return []
                tail, turn = [*turn[resumed:], *tail], earlier
                break
        else:
            break
    return [*turn, *tail]


def cut_turn_preamble(
    slot: _ChatSlot,
    rows: list[dict[str, Any]],
    *,
    resume_row: dict[str, Any] | None,
    resumed: bool,
    replayed: bool = False,
) -> str:
    """The ``[INTERRUPTED TURN]`` block of the turn *resume_row* goes on with, or ``""``.

    Built when this turn *resumed* the session natively, and when the row names a turn,
    since the newest request the session holds can then be a wake-up's. Owed until a prompt
    that carried it lands (:func:`settle_cut_turn`): an attempt the model refused (a
    throttle, a dropped connection) is rewound with it, so the next attempt needs it again.
    The caller puts it in front of the finished prompt, after the egress scrub, which would
    otherwise neutralize the block's own (registered) frame. A session that is *replayed*
    from the transcript holds the cut turn, so it needs the block only below wake-ups.
    """
    above = rows_above(rows, resume_row)
    key = _goes_on_with(slot, resume_row)
    if not key and not resumed:
        return ""
    if replayed and _through_turn(above, "")[0] == key:
        return ""
    if resumed or key != slot._owed_cut_turn[0]:
        # circular import: as above.
        from kiro_crew.context import build_interrupted_turn_preamble
        from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

        opener, turn = _through_turn(above, key)
        built = build_interrupted_turn_preamble(
            _resumed_rows(opener, turn), opener_inject_kinds=TURN_OPENING_INJECT_KINDS
        )
        if built:
            slot._owed_cut_turn = (opener, built)
        elif key != slot._owed_cut_turn[0]:
            return ""
    if slot._owed_cut_turn[1]:
        logger.info("Restoring the interrupted turn of slot %s", slot.key)
    return slot._owed_cut_turn[1]


def settle_cut_turn(
    slot: _ChatSlot,
    row: dict[str, Any] | None,
    *,
    continuation: bool,
    landed: bool,
    carried: bool = False,
) -> None:
    """Drop what the slot owes, unless the turn that ended goes on with it and did not land.

    A newer request drops it whatever its own end: the next Resume is about that one. A
    retry that still waits behind it is marked, and builds its block again.
    """
    key = _ran_for(slot, row, continuation=continuation, carried=carried)
    if landed or key != slot._owed_cut_turn[0]:
        slot._owed_cut_turn = ("", "")
