"""Answer "which crew log unit does this slot's work belong to?".

:mod:`kiro_crew.crew_log.emit` keys every entry by an ACP session id,
because the turn path holds one: the runner has the client in hand and reads the
id straight off it. Several sites that produce facts about a session do NOT hold
that client -- a background model call charged to the session, a subagent spawned
by it, the agent's own task list -- and carry only the key naming the slot or the
session. This module is the one place that gap is closed.

**What the resolver may claim.** A slot owns exactly one ACP session id AT A
TIME, not for its whole life. A plain resume reuses the persisted id
(``AcpSessionHandle`` replays it into ``session/load``), but a reset, an
agent/model/effort switch, a compaction that recycles the session, and a provider
swap all tear the ACP session down, and the successor cold-starts a NEW id --
``session_lifecycle_parts/teardown.py`` (``reset``) says so at the teardown itself. So the honest question this
module answers is "which unit is this slot's work landing in *now*", and the
answer is only valid at the moment it is asked. That is exactly the guarantee an
emit site needs, because every entry records what was observed at that site when
it was observed; it is NOT enough to reconstruct which unit some earlier fact
went to, and no caller should use it that way.

**Read-only, and synchronous.** The lookup is an exact registry read plus an
attribute read on the provider it returns, so this never awaits and never touches
disk. The persisted :class:`~kiro_crew.session_map.SessionMap` is deliberately
NOT consulted: its ``get`` repairs or removes an entry it finds stale, which is a
write, and this module is called from paths that must not mutate session state as
a side effect of describing it. It also answers only for ids that reached disk, so
it would miss exactly the live session the caller is asking about.

There is deliberately no slot-keyed entry point. An earlier draft had one that
read the slot's live ``_acp_client`` first and fell back to the registry, but the
registry answers the same id during a turn as between turns -- the provider it
holds IS the one the runner reads -- so the extra level had no caller and no
question only it could answer.

**Unknown is an answer.** Every function returns :data:`UNKNOWN` (the empty
string) when the key has no live ACP session -- a slot that has never run a turn,
one whose session was torn down and not yet re-created, a key naming nothing. The
emitter treats an empty session id as a no-op, so an unresolved key drops the
entry rather than filing it under a guess. A log that omits a fact is behind;
one that attributes a fact to the wrong session is wrong, and nothing downstream
can tell.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kiro_crew.connected_servers.hosted_sessions import hosted_conversation
from kiro_crew.crew_log.emit import session_id_of

__all__ = [
    "UNKNOWN",
    "ChildRecord",
    "child_record",
    "unit_for_client",
    "unit_for_session_key",
]

#: What every function here returns when the key has no live ACP session. The
#: emitter's own no-op guard is ``not session_id``, so this value flows straight
#: through as "do not write" without the caller needing a second branch.
UNKNOWN = ""


def unit_for_session_key(sessions: Any, session_key: str) -> str:
    """The crew log unit *session_key*'s provider is serving, or :data:`UNKNOWN`.

    For callers that hold a SessionManager and a session key but no dashboard
    state -- the subagent manager is the case that matters, since a subagent's
    parent is named to it as a key and it never sees the parent's slot.

    ``get_provider`` is an exact registry lookup, so a key naming nothing answers
    None and this answers :data:`UNKNOWN`. One retry is allowed, and only under a
    premise that makes it a lookup rather than a guess: a key containing no colon
    cannot already be a namespaced session key (``dashboard:``, ``slack:``,
    ``subagent:`` all carry one), so a bare slot name is retried in its dashboard
    form. A key that already carries a namespace is never rewritten -- doing so is
    how ``slack:<ts>`` becomes the nonexistent ``dashboard:slack:<ts>``.

    A chat whose agent runs under a runner's session host has no provider here until
    this gateway runs a turn on it, though its agent is at work and calls tools. The
    host names the conversation it holds, whose log is open from then on
    (``dashboard.handlers.runner_host``), and that is the unit while no provider is live.
    """
    if not session_key:
        return UNKNOWN
    keys = (session_key,) if ":" in session_key else (session_key, f"dashboard:{session_key}")
    live = next(filter(None, (_live_unit(sessions, key) for key in keys)), UNKNOWN)
    return live or next(filter(None, map(hosted_conversation, keys)), UNKNOWN)


def _live_unit(sessions: Any, session_key: str) -> str:
    """The unit of the provider the registry holds for exactly *session_key*."""
    get_provider = getattr(sessions, "get_provider", None)
    if not callable(get_provider):
        return UNKNOWN
    try:
        return session_id_of(get_provider(session_key))
    except Exception:
        return UNKNOWN


def unit_for_client(client: Any, session_key: str) -> str:
    """The unit *client*, a slot's own handle, is serving, for a caller that holds the slot.

    With no handle it is the conversation a runner's session host holds for
    *session_key*, as in :func:`unit_for_session_key`; :data:`UNKNOWN` for neither.
    """
    return session_id_of(client) or hosted_conversation(session_key)


class UnitSearchFailed(Exception):
    """A slot's units, or one unit's fold, could not be read.

    Raised rather than answered, because the thing a caller wants to know is
    whether a later fact about a child has a unit to go into -- and "no unit holds
    this child" and "the store would not say" are opposite answers to that. A
    caller publishing on the strength of the search (dropping a run from live
    state, telling a user the card is gone) must treat this as retryable; one
    merely reading can catch it and show nothing.
    """


def unit_holding_child(slot_key: str, agent_id: str) -> str:
    """The unit of *slot_key* whose ``subagents`` fold holds *agent_id*, or ``""``.

    Asked by a caller that must write a LATER fact about a child into the unit that
    recorded the child -- a dismissal is the case. The alternatives both name the
    wrong unit for a child dispatched before a reset: the emitter's in-process pin
    is released by the terminal report, so it answers nothing once the run has
    finished, and :func:`unit_for_session_key` answers the unit the slot is landing
    work in now, which the module contract above says may not be the one an earlier
    fact went to.

    The slot's units come from :func:`session_ledger.crew_log_units`, which is the
    resolver that applies the slot's permanent-delete exclusion list; a slot key is
    reused, so resolving through the raw store index would write a later fact into
    a deleted conversation's log. Reversed, because that resolver answers
    oldest-first for a fold that applies later updates over earlier ones, while a
    search for one child's row is answered soonest from the newest unit.

    Searches the fold rather than the raw entries because the fold is what the
    reader of this answer draws, and it already carries the retention and dismissal
    rules: a row the fold stopped offering answers ``""``, which is the right answer
    for a dismissal, since the card is already cleared and a second entry would
    change nothing.

    ``""`` ONLY when no unit holds the child, which a caller must not read as a
    failure: a child whose dispatch this slot's logs never recorded has no row for
    the later fact to be about. A store that could not be read raises
    :class:`UnitSearchFailed` instead, because answering ``""`` there reports an
    obligation discharged that was never even looked for.
    """
    from kiro_crew.crew_log.projection import fold_session
    from kiro_crew.session_ledger import crew_log_units

    if not agent_id or not slot_key:
        return ""
    try:
        units = tuple(reversed(crew_log_units(slot_key, strict=True)))
    except Exception as exc:
        raise UnitSearchFailed(f"slot {slot_key!r}'s units could not be listed") from exc
    for unit in units:
        try:
            rows = fold_session(unit, names=("subagents",)).projection("subagents").value
        except Exception as exc:
            # Not skipped: a unit whose fold would not read is a unit that MIGHT
            # hold the row, so continuing would answer "no unit holds it" from a
            # search that did not finish.
            raise UnitSearchFailed(f"unit {unit!r}'s subagents fold could not be read") from exc
        if agent_id in (rows.get("by_id") or {}):
            return unit
    return ""


@dataclass(frozen=True)
class ChildRecord:
    """Where a slot's logs recorded one child's dispatch, as :func:`child_record` found it.

    ``unit`` is ``""`` when no searched unit's fold state holds the child. ``omitted`` is
    True when at least one searched unit's fold did not retain every dispatch, so a
    child that was not found may still have been recorded there.
    """

    unit: str = ""
    seq_spawned: int = 0
    omitted: bool = False


def child_record(slot_key: str, agent_id: str) -> ChildRecord:
    """The unit of *slot_key* that recorded *agent_id*'s dispatch, for a READER.

    The read-only sibling of :func:`unit_holding_child`, for a caller that shows a
    child's history rather than writing a later fact about it. The units are resolved
    the same way -- :func:`session_ledger.crew_log_units` with ``strict``, so the
    permanent-delete exclusion list applies, searched newest first -- but each unit's
    ``subagents`` fold STATE is searched instead of its render. The state keeps a row
    the user dismissed; the render leaves it out because the panel draws only the
    cards the user kept, and a child whose card was cleared still has a history.

    A dispatch past the fold's retain cap has no row in either. The search reports that
    through ``omitted`` instead of guessing a position in the log.

    Raises :class:`UnitSearchFailed` when the units cannot be listed or a unit's fold
    cannot be read, for the reason :func:`unit_holding_child` does.
    """
    from kiro_crew.crew_log.projection import fold_session
    from kiro_crew.session_ledger import crew_log_units

    if not agent_id or not slot_key:
        return ChildRecord()
    try:
        units = tuple(reversed(crew_log_units(slot_key, strict=True)))
    except Exception as exc:
        raise UnitSearchFailed(f"slot {slot_key!r}'s units could not be listed") from exc
    omitted = False
    for unit in units:
        try:
            state = fold_session(unit, names=("subagents",)).checkpoints["subagents"].state
        except Exception as exc:
            raise UnitSearchFailed(f"unit {unit!r}'s subagents fold could not be read") from exc
        omitted = omitted or _count(state.get("omitted")) > 0
        row = (state.get("by_id") or {}).get(agent_id)
        if isinstance(row, Mapping):
            return ChildRecord(unit=unit, seq_spawned=_count(row.get("seq_spawned")))
    return ChildRecord(omitted=omitted)


def _count(value: Any) -> int:
    """*value* when it is a positive integer, else 0."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 0
