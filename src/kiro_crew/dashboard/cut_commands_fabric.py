"""What a turn that goes on after its engine ended is told of its commands.

The model sees a command without a result and cannot tell what became of it; told only to
look before it repeats a step, it ran about one cut command in three again, also one the
person wanted run once. So the prompt says what Kiro Crew knows: a command that ran when
the engine died, with nothing of it left, was stopped partway (:data:`CUT_TEXT`); of any
other it is not known (:data:`UNSURE_TEXT`). A turn with no command open reads the
continuation as it is.

:func:`note_cut_commands` keeps what a death cut, :func:`with_commands` reads it as a prompt
is built. Fabric-only.
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from kiro_crew import platform_compat
from kiro_crew.agent_sdk.cut_commands_fabric import at_death
from kiro_crew.context_assembly.replay import opens_turn
from kiro_crew.dashboard import cut_turn
from kiro_crew.dashboard.chat_utils import _redact_tool_field, folder_round_row_id
from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS, parse_cls_meta
from kiro_crew.dashboard.worker_recovery import WHY
from kiro_crew.prompt_segments import SOURCE_INJECTED, SegmentedPrompt, segments_of
from kiro_crew.tool_row_prefix import tool_row_kind

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot

_ONCE_ONLY = (
    "If the user asked for it to run only once, or a second run could do harm (a deploy, a "
    "message, a payment), do not run it again: say what happened and ask."
)
#: "May": its processes are ended one at a time, so a shell can reach its next step first.
CUT_TEXT = (
    " A command without a result above was ended with the agent process that ran it: it was "
    "stopped partway and its later steps may never have run, so do not report it as finished. "
    f"Before you run it again, find out which of its steps took effect. {_ONCE_ONLY}"
)
#: Also what holds after a gateway restart, and off Linux, where no command is recorded.
UNSURE_TEXT = (
    " A command without a result above may still be running, may have been stopped before its "
    "last step, or may have finished. Find out which, and which of its steps took effect, "
    f"before you report on it or run it again. {_ONCE_ONLY}"
)

#: Chat -> id of a call an engine's death cut -> the processes of the commands it cut then.
#: A call leaves at the chat's next death once it has a result; a chat takes its own along.
_cut: "weakref.WeakKeyDictionary[_ChatSlot, dict[str, list[int]]]" = weakref.WeakKeyDictionary()


def note_cut_commands(slot: _ChatSlot, client: object) -> None:
    """*slot*'s turn lost its engine, the one behind *client*: keep which of its commands
    that cut. Called before the turn's end resets the session."""
    open_ = _open_commands(slot.messages)
    ids, pids = at_death(client)
    here = open_.intersection(map(_redact_tool_field, ids))
    kept = {one: of for one, of in _cut.get(slot, {}).items() if one in open_ - here}
    # Fewer processes than calls: one command had finished, and nothing says which.
    if len(pids) >= len(here):
        kept.update(dict.fromkeys(here, pids))
    _cut[slot] = kept


async def with_commands(
    prompt: str,
    slot: _ChatSlot,
    rows: list[dict[str, Any]],
    resume_row: dict[str, Any] | None,
    *,
    message: str,
    goes_on: bool,
) -> str:
    """*prompt*, built for *resume_row* and its *message*, with what it adds on the open
    commands of the cut turn in *rows* it *goes_on* with, as does a worker resumed after a
    restart or a death.

    Read as each prompt is built, so the last of several deaths still tells of a command the
    first one cut, and in the prompt alone: the turn's message stays the runner's own words,
    which a retry sends again and the model steps know it by.
    """
    if not goes_on and WHY["restart"] not in message and WHY["runtime_died"] not in message:
        return prompt
    open_ = _open_commands(_turn_rows(slot, rows, resume_row))
    if not open_:
        return prompt
    cut = _cut.get(slot, {})
    text = UNSURE_TEXT
    if open_ <= cut.keys():
        leaders = {pid for one in open_ for pid in cut[one]}
        if not await asyncio.to_thread(_any_left, leaders):
            text = CUT_TEXT
    return SegmentedPrompt([*segments_of(prompt), (SOURCE_INJECTED, text)])


def _turn_rows(
    slot: _ChatSlot, rows: list[dict[str, Any]], resume_row: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Those of *rows* of the turn *resume_row* goes on with (:mod:`.cut_turn`), opener first."""
    above = cut_turn.rows_above(rows, resume_row)
    key = cut_turn._goes_on_with(slot, resume_row)
    rows = cut_turn._resumed_rows(*cut_turn._through_turn(above, key))
    if not rows and not key:
        rows = above  # the turn is longer than the window
    opened = [i for i, row in enumerate(rows) if opens_turn(row, TURN_OPENING_INJECT_KINDS)]
    return rows[opened[-1] :] if opened else rows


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
    # Its group answers at once. Every process is read only for a group with a member, as
    # one that ended and was not reaped yet is a member too.
    return any(
        platform_compat.pgroup_exists(pid) and platform_compat.linux_session_members(pid) != {}
        for pid in leaders
    )
