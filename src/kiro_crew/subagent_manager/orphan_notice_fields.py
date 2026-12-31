"""The text and fields a restart orphan's notice and tombstone are built from.

Module-level helpers with no manager state: the bounded fields a notice carries from the
run record, the resume line for an orphan whose conversation survived, and the
``recovery_action`` a tombstone records. ``monitoring`` re-exports them, and that is the
path callers import.
"""

from __future__ import annotations

import logging as _logging
import re
from typing import Any

from ..session_map import session_files_resumable
from ..subagent_persistence import (
    _agent_dir,
    _check_result_available,
    result_is_whole,
    subagent_id_from_conversation_key,
)

_glue_logger = _logging.getLogger(__name__)

#: Longest ``last_tool`` an orphan's notice and its tombstone keep. The title is
#: backend-authored (a shell tool's is the whole command) and the tombstone a queued
#: notice owes rides the slot ledger in memory until the notice drains; the ledger's
#: entry cap bounds how many records it holds, not how large each one is.
_ORPHAN_LAST_TOOL_CHARS = 80

#: Stands in for a backtick of ``last_tool`` inside the notice's code span, so the
#: command cannot close the span and write its own text after it (the Slack code
#: fence stand-in's character, U+02CB).
_BACKTICK_STAND_IN = "\u02cb"

#: An owner id the resume line may quote: no quote, backtick, backslash, space or
#: control, so a recorded ``conversation_key`` cannot close the quoted argument.
_QUOTABLE_OWNER = re.compile(r"[^\x00-\x20\x7f\"'`\\]{1,128}")


def orphan_carried_fields(state: dict) -> dict[str, Any]:
    """The fields of a restart orphan's tombstone that come from its run record.

    Bounded where they are built, because the record outlives this call: a type
    that is not the one the run's writer stores reads as absent (``pid`` ``None``,
    ``turns`` 0, ``last_tool`` empty), and ``last_tool`` is flattened to one line,
    redacted over the whole value, then cut to :data:`_ORPHAN_LAST_TOOL_CHARS`.
    """
    # Imported here, as ``orphan_resume_hint`` below does.
    from ..security import redact_and_truncate

    pid, turns, tool = state.get("pid"), state.get("turns"), state.get("last_tool")
    return {
        "pid": pid if type(pid) is int else None,
        "turns": turns if type(turns) is int else 0,
        "last_tool": (
            redact_and_truncate(" ".join(tool.split()), _ORPHAN_LAST_TOOL_CHARS)
            if isinstance(tool, str)
            else ""
        ),
        # Set by the sweep for a live process it could not identify or kill.
        **({"leaked_process": True} if state.get("leaked_process") is True else {}),
    }


def orphan_resume_hint(agent_id: str, state: dict) -> str:
    """The resume line for a lost orphan's notice, or ``""`` when nothing survives.

    A run the restart caught before its first token leaves no ``result.txt``,
    but its CONVERSATION -- every turn and tool call kiro-cli persisted -- is a
    file the reconciliation deliberately keeps (retain-by-default), and
    ``spawn_continue`` re-seeds the session map from the run's ``state.json`` to
    resume it after a restart. "No result was captured" therefore under-tells:
    the parent re-spawns from scratch and pays for the same tool calls twice.

    The hint is offered only when the conversation is actually resumable by the
    one rule ``SessionMap.get`` applies before it hands a sid out
    (``session_map.session_files_resumable``: for kiro-cli the ``{sid}.json``
    present and the ``{sid}.jsonl`` holding a turn; for any other backend the
    resume itself decides, so the handle is offered and ``spawn_continue``
    refuses typed if the session is gone). A pruned, released or never-started
    kiro-cli conversation is therefore never advertised. Progress rides along so
    the parent can weigh resuming against re-spawning. Never raises: a notice
    that cannot be decorated is still a notice.
    """
    try:
        sid = str(state.get("session_id") or "")
        if not sid or not session_files_resumable(sid, str(state.get("provider") or "")):
            return ""
        turns = int(state.get("turns") or 0)
        # ``last_tool`` is backend/agent-authored: for a shell tool it is the raw
        # command, which can be multi-line and unbounded. Flatten it so the notice
        # stays one line (a blank line inside it would split the completion card's
        # head/body in the middle of a command), and let ``redact_and_truncate``
        # cap it -- redaction must run over the WHOLE value first, or a credential
        # straddling the cut would survive the later whole-message redaction. The
        # import is local: this is a module-level helper, not an ``_impl`` method
        # ``bind_component_globals`` rebinds onto ``subagent``'s namespace.
        from ..security import redact_and_truncate

        last_tool = redact_and_truncate(
            " ".join(str(state.get("last_tool") or "").split()), _ORPHAN_LAST_TOOL_CHARS
        )
        progress = f"It had completed {turns} turn(s)"
        if last_tool:
            span = last_tool.replace("`", _BACKTICK_STAND_IN)
            progress += f"; its last tool call was `{span}`"
        # The handle names the CONVERSATION's owner, not this run: a run minted
        # by ``spawn_continue`` records ``conversation_key="subagent:<original>"``
        # and shares that run's sid, and continuing under its own id would seed a
        # second session-map key onto the same sid.
        owner = (
            subagent_id_from_conversation_key(str(state.get("conversation_key") or "")) or agent_id
        )
        if not _QUOTABLE_OWNER.fullmatch(owner):
            # A key the run record holds but no spawn wrote: quote the run itself.
            owner = agent_id
        return (
            f"{progress}. Its conversation survived the restart: "
            f'`spawn_continue(conversation="{owner}", task=...)` resumes it with '
            f"everything it had already read and done, instead of re-spawning from scratch."
        )
    except Exception:
        _glue_logger.debug("orphan resume hint failed for %s", agent_id, exc_info=True)
        return ""


def tombstone_recovery_action(agent_id: str, state: dict) -> str:
    """The terminal ``recovery_action`` for a tombstone: read it, or still notify.

    ONE rule for every writer, so the two call sites cannot disagree.

    Whole or not is :func:`~kiro_crew.subagent_persistence.result_is_whole`;
    bytes it does not vouch for are an opening sentence, not an answer.
    """
    if not _check_result_available(_agent_dir(agent_id) / "result.txt"):
        return "notification_pending"
    return "result_available" if result_is_whole(state) else "partial_result"
