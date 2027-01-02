"""What a turn that goes on after its engine ended is told of its commands and its answer.

The model sees a command without a result and cannot tell what became of it; told only to
look before it repeats a step, it ran about one cut command in three again, also one the
person wanted run once. So the prompt says what Kiro Crew knows: a command that ran when
the engine died, with nothing of it left, was stopped partway (:data:`CUT_TEXT`); of any
other it is not known (:data:`UNSURE_TEXT`). Of the part of its answer the prompt hands back
it says that the person has it (:mod:`kiro_crew.cut_answer_fabric`).

:func:`note_cut_commands` keeps what a death cut, :func:`with_cut_turn` reads it as a prompt
is built. Fabric-only.
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from kiro_crew import platform_compat
from kiro_crew.agent_sdk.cut_commands_fabric import END_UNKNOWN, ONCE_ONLY, at_death
from kiro_crew.context_assembly.replay import opens_turn
from kiro_crew.cron import cron_job_id_from_session_key
from kiro_crew.cut_answer_fabric import already_shown
from kiro_crew.dashboard import cut_turn
from kiro_crew.dashboard.chat_utils import _redact_tool_field, folder_round_row_id
from kiro_crew.dashboard.mate_thread_wakes import reporting_creator
from kiro_crew.dashboard.state import (
    POSTTOKEN_RECOVERY_PREFIX,
    STALE_RECOVERY_PREFIX,
    TURN_OPENING_INJECT_KINDS,
    parse_cls_meta,
)
from kiro_crew.prompt_segments import SOURCE_INJECTED, SegmentedPrompt, segments_of
from kiro_crew.tool_row_prefix import tool_row_kind

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import _ChatTurn
    from kiro_crew.dashboard.state import _ChatSlot

#: "May": its processes are ended one at a time, so a shell can reach its next step first.
CUT_TEXT = (
    " A command without a result above was ended with the agent process that ran it: it was "
    "stopped partway and its later steps may never have run, so do not report it as finished. "
    f"Before you run it again, find out which of its steps took effect. {ONCE_ONLY}"
)
#: Also what holds after a gateway restart, and off Linux, where no command is recorded.
UNSURE_TEXT = f" A command without a result above {END_UNKNOWN}"

#: How a turn begins that goes on with a cut one and names another cause than its engine's end.
_GOES_ON = (POSTTOKEN_RECOVERY_PREFIX, STALE_RECOVERY_PREFIX)

#: Chat -> id of a call an engine's death cut -> the processes of the commands it cut then.
#: A call leaves at the chat's next death once it has a result; a chat takes its own along.
_cut: "weakref.WeakKeyDictionary[_ChatSlot, dict[str, list[int]]]" = weakref.WeakKeyDictionary()


def note_cut_commands(slot: _ChatSlot, client: object) -> None:
    """*slot*'s turn lost its engine, the one behind *client*: keep which of its commands
    that cut. Called before the turn's end resets the session."""
    open_ = _open_commands(_newest_turn(slot.messages))
    ids, pids = at_death(client)
    here = open_.intersection(map(_redact_tool_field, ids))
    kept = {one: of for one, of in _cut.get(slot, {}).items() if one in open_ - here}
    # Fewer processes than calls: one command had finished, and nothing says which.
    if len(pids) >= len(here):
        kept.update(dict.fromkeys(here, pids))
    _cut[slot] = kept


async def with_cut_turn(
    turn: _ChatTurn, prompt: str, rows: list[dict[str, Any]], *, goes_on: bool
) -> str:
    """*turn*'s *prompt*, with what it adds on the cut turn it *goes_on* with, which is in
    *rows*. An automatic resume and the one of a stalled turn go on with one as well, and
    whatever they name as the cause, an engine's death before that can have cut a command of
    the turn.

    Read as each prompt is built, so the last of several deaths still tells of a command the
    first one cut, and in the prompt alone: the turn's message stays the runner's own words,
    which a retry sends again and the model steps know it by.
    """
    if not goes_on and not any(prefix in turn.message for prefix in _GOES_ON):
        return prompt
    rows = _turn_rows(turn.slot, rows, turn._current_replay_message)
    told = ""
    if turn._interrupted_turn_preamble and not _read_elsewhere(turn):
        told = already_shown(rows)
    if open_ := _open_commands(rows):
        cut = _cut.get(turn.slot, {})
        leaders = {pid for one in open_ for pid in cut.get(one, ())}
        known = open_ <= cut.keys() and not await asyncio.to_thread(_any_left, leaders)
        told += CUT_TEXT if known else UNSURE_TEXT
    return SegmentedPrompt([*segments_of(prompt), (SOURCE_INJECTED, told)]) if told else prompt


def _read_elsewhere(turn: _ChatTurn) -> bool:
    """Whether *turn*'s reply goes where the cut part did not: to the chat's linked thread, to
    a scheduled job as the result of the run that the turn finishes, into the history of a
    desktop routine, whose chat the job made, or to the Bot whose worker the chat is."""
    key, state = turn.session_key, turn.state
    return bool(
        cron_job_id_from_session_key(key)
        or cron_job_id_from_session_key(getattr(turn.slot, "_created_by", ""))
        or state.sessions.get_mirror_link(key) is not None
        or reporting_creator(state, turn.slot) is not None
    )


def _turn_rows(
    slot: _ChatSlot, rows: list[dict[str, Any]], resume_row: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Those of *rows* of the turn *resume_row* goes on with (:mod:`.cut_turn`), opener first."""
    above = cut_turn.rows_above(rows, resume_row)
    key = cut_turn._goes_on_with(slot, resume_row)
    rows = cut_turn._resumed_rows(*cut_turn._through_turn(above, key))
    if not rows and not key:
        rows = above  # the turn is longer than the window
    return _newest_turn(rows)


def _newest_turn(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* from the newest one that opened a turn; all of them when none did."""
    for at in range(len(rows) - 1, -1, -1):
        if opens_turn(rows[at], TURN_OPENING_INJECT_KINDS):
            return rows[at:]
    return rows


def _open_commands(rows: Iterable[dict[str, Any]]) -> set[str]:
    """The ids in *rows* of the shell calls that may have started and have no result."""
    called: set[str] = set()
    idle: set[str] = set()  # asked for and not approved, or refused
    for row in rows:
        meta = meta if isinstance(meta := row.get("meta"), dict) else {}
        call_id = meta.get("tool_call_id") or ""
        if row.get("role") == "permission":  # a card keeps the id as the engine sent it
            asked = (parse_cls_meta(row.get("cls") or "") or {}).get("tool_call_id")
            idle.add(_redact_tool_field(asked))
        elif row.get("role") == "tool":
            kind = tool_row_kind(row.get("content") or "")
            if kind == "approved":  # KAS's second card, for the folder, starts it as well
                idle.discard(call_id.removesuffix(folder_round_row_id("")))
            elif kind == "refused":
                idle.add(call_id)
            elif meta.get("kind") == "execute" and not (meta.get("mcp_server") or meta.get("done")):
                called.add(call_id)
    return called - idle


def _any_left(leaders: set[int]) -> bool:
    """Whether a process of a command is left, or cannot be told. Blocking."""
    # Its session, as a command can put a process in a group of its own (``timeout``, a job
    # of ``set -m``), which then outlives the command's group.
    return any(platform_compat.linux_session_members(pid) != {} for pid in leaders)
