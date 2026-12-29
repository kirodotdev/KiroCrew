"""What a restart is waiting on, by name.

The in-flight census (``GatewayOrchestrator._in_flight_work_census``) and the
queue and approval probes of :mod:`kiro_crew.quiescence` describe every item
they count as a :class:`Holder`, and each count is the sum over the holders of
one walk. ``quiescence.assess`` reads the census twice in one synchronous step,
once for the counts that decide and once for the names, which describe them and
decide nothing.

A holder's ``name`` is one of two identifiers its readers already see listed:
a dashboard slot key (``GET /api/chat/slots``) or a cron job name
(``GET /api/crons``). Every other kind of work is counted unnamed. It is never message text, a session title or a path, and it is
cleaned for a terminal and redacted where it is made (:func:`clean_name`). Names
identify other sessions' work, so they go only to a caller entitled to see all
of it: see ``Quiescence.named_holders``. Work that is
counted but has no identifier (sub-agents, callbacks) is a holder with an empty
name and a ``count``.

This module imports nothing from the gateway, so the CLI renders the same
sentence from the payload a gateway answered, and a Remote Crew hub reads back
the entries a crew's CLI relayed with :func:`read_payload`.
"""

from __future__ import annotations

import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from kiro_crew.platform import redact_via_context
from kiro_crew.terminal_safe import safe_terminal_line

TURN = "turn"
SCRIPT = "script"
WORKFLOW = "workflow"
SUBAGENT = "subagent"
CHANNEL_HANDLER = "channel_handler"
QUEUED = "queued"
APPROVAL = "approval"
#: A source that could not be read; ``name`` says which source, never more.
UNREADABLE = "unreadable"
CALLBACK = "callback"
REFUSAL_WRITE = "refusal_write"
UPDATE_BUILD = "update_build"
TASK_RUNNER = "task_runner"
#: A command a chat left running after its turn; it ends with the engine that runs it.
BACKGROUND_JOB = "background_job"

#: How many holders a payload or a sentence lists before ``+N more``.
LIST_CAP = 5

#: The longest name a holder carries.
NAME_MAX_CHARS = 64

# The wall clock a cron run's age is read on, named so a test can drive it.
_now = time.time


@dataclass(frozen=True)
class Holder:
    """One thing a restart would cut: what kind, which one, and for how long."""

    kind: str
    name: str = ""
    #: Seconds it has been running, or ``None`` where no start was recorded.
    since_secs: float | None = None
    #: Census items behind this holder (more than one for unnamed work).
    count: int = 1
    #: Whether the census counts it as a turn (``False``: background).
    turn: bool = False

    def __post_init__(self) -> None:
        # The one place a holder's text is made: every census site gets it
        # cleaned. A kind is one of this module's constants, so it is only made
        # printable; a name is also redacted.
        object.__setattr__(self, "kind", _cut(_printable(self.kind)))
        object.__setattr__(self, "name", clean_name(self.name))


def _printable(value: object) -> str:
    """*value* as one line with no terminal control or format character."""
    if value is None:
        return ""
    text = safe_terminal_line(" ".join(str(value).split()))
    if not text.isascii():
        text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return " ".join(text.split())


def _cut(text: str) -> str:
    if len(text) > NAME_MAX_CHARS:
        text = text[: NAME_MAX_CHARS - 3] + "..."
    return text


def clean_name(value: object) -> str:
    """*value* as one printable line of at most :data:`NAME_MAX_CHARS` characters.

    A name can be text an agent or a remote party chose (a cron job name), and
    it is sent to the host's CLI and printed to a terminal: escape sequences,
    control characters and format characters (the bidi overrides among them)
    are dropped, any run of whitespace is one space, and a credential or a
    credential inside a URL is masked by the active credential policy, as in
    any other text that leaves the gateway. A host whose policy cannot be
    composed gets no name at all: the work stays counted, by kind only.
    """
    text = _printable(value)
    if not text:
        return ""
    try:
        # Before the cut, so a credential is judged whole and never shown in part.
        text = redact_via_context(text)
    except Exception:
        # The census this runs in decides a restart: it must still count.
        return ""
    return _cut(" ".join(text.split()))


def total(holders: Iterable[Holder]) -> int:
    """The census items behind *holders*."""
    return sum(h.count for h in holders)


def counts(holders: Iterable[Holder]) -> tuple[int, int]:
    """``(turns, background)`` over *holders*."""
    turns = 0
    background = 0
    for holder in holders:
        if holder.turn:
            turns += holder.count
        else:
            background += holder.count
    return turns, background


def summarize(holders: Iterable[Holder]) -> tuple[Holder, ...]:
    """One holder per ``(kind, name)``, longest running first.

    A chat turn is counted twice by the census (its provider and its task), and
    unnamed work arrives as several counts of one kind: both read as one line.
    Holders with no recorded start follow those with one, in census order.
    """
    merged: dict[tuple[str, str], Holder] = {}
    for holder in holders:
        key = (holder.kind, holder.name)
        seen = merged.get(key)
        if seen is None:
            merged[key] = holder
            continue
        ages = [a for a in (seen.since_secs, holder.since_secs) if a is not None]
        merged[key] = Holder(
            kind=holder.kind,
            name=holder.name,
            since_secs=max(ages) if ages else None,
            count=seen.count + holder.count,
            turn=seen.turn or holder.turn,
        )
    timed = sorted(
        (h for h in merged.values() if h.since_secs is not None),
        key=lambda h: -(h.since_secs or 0.0),
    )
    return (*timed, *(h for h in merged.values() if h.since_secs is None))


def payload(holders: Iterable[Holder]) -> tuple[list[dict[str, object]], int]:
    """The first :data:`LIST_CAP` holders as JSON entries, and how many were left out."""
    listed = list(holders)
    entries: list[dict[str, object]] = [
        {
            "kind": h.kind,
            "name": h.name,
            "since_secs": None if h.since_secs is None else int(h.since_secs),
            "count": h.count,
        }
        for h in listed[:LIST_CAP]
    ]
    return entries, max(0, len(listed) - LIST_CAP)


def read_payload(entries: object, more: object = 0) -> tuple[list[dict[str, object]], int] | None:
    """The entries of :func:`payload` as another process sent them, re-cleaned, or ``None``.

    Strict: anything that is not a list of entries, any entry of the wrong
    shape, or a *more* that is not a non-negative integer reads as ``None``.
    Each kind and name is cleaned again (the sender is another process), at
    most :data:`LIST_CAP` entries are kept, and the rest are added to the count
    left out.
    """
    if not isinstance(entries, list) or type(more) is not int or more < 0:
        return None
    kept: list[dict[str, object]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        kind, name = entry.get("kind"), entry.get("name")
        since, count = entry.get("since_secs"), entry.get("count")
        if not isinstance(kind, str) or not isinstance(name, str):
            return None
        if since is not None and (type(since) is not int or since < 0):
            return None
        if type(count) is not int or count < 0:
            return None
        clean_kind = _cut(_printable(kind))
        if not clean_kind:
            return None
        kept.append(
            {"kind": clean_kind, "name": clean_name(name), "since_secs": since, "count": count}
        )
    return kept[:LIST_CAP], more + max(0, len(kept) - LIST_CAP)


def _age(secs: object) -> str:
    if isinstance(secs, bool) or not isinstance(secs, (int, float)) or secs < 0:
        return ""
    if secs < 60:
        return f"{int(secs)} s"
    if secs < 3600:
        return f"{int(secs // 60)} min"
    return f"{int(secs // 3600)} h"


def describe(entries: object, more: object = 0) -> str:
    """``chat-95 turn (4 min), nightly script (21 s), subagent x3, +3 more``.

    Reads the entries of :func:`payload`, as a gateway answered them: anything
    that is not an entry is skipped, so an older or foreign answer reads as "".
    """
    parts: list[str] = []
    for entry in entries if isinstance(entries, (list, tuple)) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("kind"), str):
            continue
        label = _cut(_printable(entry["kind"])).replace("_", " ")
        name = clean_name(entry.get("name"))
        count = entry.get("count")
        text = f"{name} {label}" if name else label
        # A named turn's count is its provider and its task; a chat's jobs are that many jobs.
        counted = not name or entry["kind"] == BACKGROUND_JOB
        if counted and isinstance(count, int) and not isinstance(count, bool) and count > 1:
            text += f" x{count}"
        age = _age(entry.get("since_secs"))
        parts.append(f"{text} ({age})" if age else text)
    if not parts:
        return ""
    if isinstance(more, int) and not isinstance(more, bool) and more > 0:
        parts.append(f"+{more} more")
    return ", ".join(parts)


def script_holder(cron_svc: Any, job_id: str) -> Holder:
    """The holder for running script or command job *job_id*.

    Its name and start are the cron service's own (``get_job``, cache-only, and
    ``running_since``), the ``name`` and ``running_since`` ``GET /api/crons``
    lists. A run the service cannot describe (no service, a job removed mid-run,
    a claim already taken) and a job that list leaves out are still holders, by
    kind only.
    """
    name = ""
    age: float | None = None
    try:
        job = cron_svc.get_job(job_id)
        if job is not None and not _unlisted_job(job):
            job_name = getattr(job, "name", "")
            name = job_name if isinstance(job_name, str) else ""
            started = cron_svc.running_since(job_id)
            if isinstance(started, (int, float)) and not isinstance(started, bool):
                age = max(0.0, _now() - started)
    except Exception:
        # No cron service, or one that cannot answer: the run still counts.
        pass
    return Holder(SCRIPT, name, age)


def _unlisted_job(job: Any) -> bool:
    """Whether the schedule list leaves *job* out (a goal check-in, the stale-wake job)."""
    # circular import: the dashboard package imports the gateway at load.
    from kiro_crew.dashboard.goal_reminder import is_reminder_job
    from kiro_crew.dashboard.stale_wake import is_stale_wake_job

    return bool(is_reminder_job(job) or is_stale_wake_job(job))


def slot_names(state: Any) -> dict[str, str]:
    """``session key -> slot key`` for every dashboard slot, or ``{}``.

    A slot's turns run on the session ``effective_session_key`` names
    (``dashboard:<slot>``, or the channel's own key for a channel-born slot),
    so work the gateway files under that session key is the slot's work and is
    named by the slot.
    """
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return {}
    # circular import: the dashboard package imports the gateway at load.
    from kiro_crew.dashboard.chat_utils import effective_session_key

    names: dict[str, str] = {}
    for slot_key, slot in list(slots.items()):
        try:
            names[effective_session_key(slot)] = str(slot_key)
        except Exception:
            # A slot with no key to derive from keeps its own name only.
            continue
    return names


def session_name(session_key: object, slots: dict[str, str]) -> str:
    """The slot a session's work is listed under, or ``""`` for a session with no slot.

    A session with no dashboard slot (a channel thread nobody opened) has no
    name any list already shows this caller, so its work is counted unnamed.
    """
    return slots.get(str(session_key), "")


def provider_names(sessions: Any, slots: dict[str, str]) -> dict[int, str]:
    """``id(provider) -> name`` from the allocation table, or ``{}``."""
    try:
        table = sessions._allocation_boundary()._sessions
        return {id(s.provider): session_name(k, slots) for k, s in list(table.items())}
    except Exception:
        return {}


def subagent_providers(sessions: Any) -> set[int]:
    """``id(provider)`` of each sub-agent run's own session (``subagent:<id>``), or ``set()``."""
    try:
        table = sessions._allocation_boundary()._sessions
        return {id(s.provider) for k, s in list(table.items()) if str(k).startswith("subagent:")}
    except Exception:
        return set()


async def track(in_flight: set[Any], work: Any) -> Any:
    """Await *work* with the current task in *in_flight* until it ends, however it ends.

    For work the in-flight census must see that has no other registry (a cron
    fire, a reminder's send included).
    """
    import asyncio

    task = asyncio.current_task()
    if task is not None:
        in_flight.add(task)
    try:
        return await work
    finally:
        if task is not None:
            in_flight.discard(task)
