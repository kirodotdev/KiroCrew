"""Whether a tool call runs in its owner's own trusted turn: the evidence
``events.bot_rows.may_change`` asks for before a Bot's event subscription changes.

An MCP request carries no ``user`` claim, so the only record of who asked is the running
turn the gateway itself wrote on the slot (``handlers_instances_crew_reads._slot_refusal``
reads the same one). The turn is the owner's own when all of these hold:

* ``_turn_owner_sent``: the host owner sent it from the dashboard. Set at the turn's entry
  only for a person's send that ``is_host_owner_dashboard_request`` passed
  (``turn_entry``). A Shared Crew teammate, a ``session_send`` from another chat, a cron,
  a loop or sub-agent wake and an event wake never set it. A queued batch keeps it only
  when every entry was the owner's (``queue_drain``), and a steer that is not the owner's
  clears it (``chat_delivery``).
* ``deny_override.turn_is_owners``: no channel text and no teammate's steer in the turn.
* None of the mixed-turn marks (``approval_opener._MIXED_TURN_MARKS``), and not a turn
  read back from disk, one an agent or a job started.

It is asked at the change itself, and the turn asked is the one the call was made in: a
call whose turn has ended or been replaced is not its owner's, and the handler gives the
owner's answer only to a call it finds among that turn's own open calls (:func:`call_asker`).

Known gap: this is per turn, never per sentence. Text the owner pasted (a Slack message,
a quote) inside their own message counts as the owner's words; nothing here can tell them
apart.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.events.bot_rows import never_owners_turn as never  # noqa: F401 - the "no"

#: Marks on a running turn that read back, or was started by, something other than a
#: person's message just sent.
_NOT_SENT_NOW = ("_turn_provenance_restored", "_agent_started", "_job_wake")


def owners_own_turn(slot: Any, task: Any) -> bool:
    """Whether the turn *task* runs on *slot* is still running there now and is its
    owner's own trusted turn. Never raises."""
    from kiro_crew.dashboard.approval_opener import _MIXED_TURN_MARKS
    from kiro_crew.dashboard.deny_override import turn_is_owners

    if slot is None or task is None or getattr(slot, "task", None) is not task:
        return False
    if getattr(task, "done", lambda: True)():
        return False
    turn = getattr(slot, "_running_turn", None)
    if turn is None or getattr(slot, "_turn_owner_sent", False) is not True:
        return False
    if getattr(turn, "_directive_owner_origin", False) is not True:
        return False
    if any(getattr(slot, mark, False) is True for mark in _MIXED_TURN_MARKS):
        return False
    if any(getattr(turn, mark, False) is True for mark in _NOT_SENT_NOW):
        return False
    if getattr(slot, "_turn_job_wake", False) is True:
        return False
    return turn_is_owners(slot)


def asker(slot: Any, task: Any) -> Callable[[], bool]:
    """The ``owner_turn`` of one call made in the turn *task* on *slot*, asked again at
    each change."""
    return lambda: owners_own_turn(slot, task)


#: The calls that change a row; a list changes nothing.
_CHANGES = ("subscribe", "cancel")


async def call_asker(
    slot: Any, task: Any, op: object, tool: object, its_call: Callable[[], Awaitable[bool]]
) -> Callable[[], bool]:
    """The ``owner_turn`` of one ``/api/automation`` call *op* of *tool*: :func:`asker`
    only when the tool is the op's own, the owner's turn runs now and *its_call* finds this
    call among that turn's own open calls (a late call of the turn before comes with the
    same session), else :func:`never`."""
    if op in _CHANGES and tool == op and owners_own_turn(slot, task) and await its_call():
        return asker(slot, task)
    return never


#: The reads that may reach a server a Bot's chat does not have
#: (``mcp_event_sink._unmounted``): they start its binding's holder, so they are the
#: owner's alone, as a change is. Listing a Bot's rows reaches no server and stays open.
_DISCOVERY_KINDS = ("sources", "event")


async def read_asker(
    slot: Any,
    task: Any,
    call: dict[str, Any],
    tool: object,
    its_call: Callable[[], Awaitable[bool]],
) -> Callable[[], bool]:
    """The ``owner_turn`` of one discovery ``list`` *call* of *tool*, proved as
    :func:`call_asker` proves a change (the op's own tool, the owner's turn now, and this
    call among that turn's own open calls), else :func:`never`. It changes nothing; it
    only lets the read look at the owner's user-level sources."""
    if (
        call.get("op") == "list"
        and call.get("kind") in _DISCOVERY_KINDS
        and tool == "list"
        and owners_own_turn(slot, task)
        and await its_call()
    ):
        return asker(slot, task)
    return never
