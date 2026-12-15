"""The activity pointers a member's sessions leave, and their read.

Which sessions may be recorded at all, the append of one pointer entry, and the read of a
member's entries oldest first, with whether the read saw all of them.

:mod:`kiro_crew.members` stays the import path and the patch surface; see
:mod:`kiro_crew.members_parts`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from kiro_crew.members_parts.member_space import MemberSlugError, member_slug, validate_slug

# Logs under the facade's name, which operators and tests filter on.
logger = logging.getLogger("kiro_crew.members")


#: The ONLY mode whose sessions may be recorded. An allowlist, not a denylist of
#: no-trace modes: a mode that is missing, empty (metadata not yet flushed for a
#: brand-new session) or simply unrecognized would pass a denylist and durably
#: record a private session key in a log that outlives session pruning. Failing
#: closed costs at most a missing entry in an advisory log.
_TRACEABLE_MEMORY_MODES = frozenset({"persistent"})


def record_activity(
    member: str,
    session_key: str,
    memory_mode: str,
    *,
    project: str = "",
    via: str = "",
    dedupe_session: bool = False,
) -> bool:
    """Append one pointer entry to a member's activity log.

    Takes the member's NAME and derives the slug internally, so callers need no
    try/except: every failure path — a name that yields no usable slug, a
    read-only home, a torn write — is handled here and reported ``False``. This
    is best-effort by contract; a logging failure must never break the turn that
    triggered it, and one call site (``mcp_core``) has no logger of its own.

    ``memory_mode`` is REQUIRED and positional, not an opt-in keyword: it gates
    whether the session may be recorded at all, and a caller that simply forgot
    it would durably log a private session. It is matched against an allowlist
    (:data:`_TRACEABLE_MEMORY_MODES`), so an absent, empty or unrecognized mode
    skips the write rather than passing through.

    ``dedupe_session`` suppresses a repeat entry for a member/session pair. The
    chat site needs it because its ``is_new`` flag tracks the PROVIDER session,
    not the conversation: a dead provider cold-starts the same conversation with
    ``is_new=True`` again, which would append the same pointer twice and inflate
    the counts this log exists to feed. Routing decisions are NOT deduped — each
    ``select_crew`` bind is a distinct event even for one session.

    ``via`` records HOW the member was chosen, because the call sites mean
    different things and a mixed log cannot be read apart afterwards:

    * ``"chat"`` — the human picked this member for the session.
    * ``"select_crew"`` — the orchestrator judged this member fits the task.
    * ``"spawn"`` — the member ran a delegated ``spawn_run(crew=...)``.
    * an app's id — that app's own runner ran the member, and passes its id.

    A ``select_crew`` entry records the routing *decision*, not an execution:
    binding a crew does not oblige the model to delegate to it. That is the
    useful signal for trigger generation (what the router believes belongs to
    whom), but it means these counts are intent, not runs.

    Blocking file IO: call via ``asyncio.to_thread`` from async code.
    """
    if not member or not session_key:
        return False
    if memory_mode.strip().lower() not in _TRACEABLE_MEMORY_MODES:
        return False
    # The record carries the exact member name: slugification is lossy, so two
    # names ("Review_Agent", "review-agent") can share one log.
    #
    # A routing decision is recorded in the parent session that made it, not in
    # the sub-agent session the member later runs in, so it goes under
    # `decided_in`; only participation goes under `session`. One key would let a
    # consumer count a session the member never ran in.
    entry = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "member": member,
    }
    if via == "select_crew":
        entry["decided_in"] = session_key
    else:
        entry["session"] = session_key
    if project:
        entry["project"] = project
    if via:
        entry["via"] = via
    # Imported BEFORE the try, not beside the sibling imports inside it: the
    # handler below reads this name, so an import that failed inside the block it
    # guards would raise NameError from the handler itself.
    from kiro_crew.crew_log.errors import CODE_ALREADY_OWNED

    try:
        # member_slug, not the bare fold: it honours an explicit `member_id` in
        # config, so the log is keyed by the same id the rest of the roster uses.
        slug = member_slug(member)
        from kiro_crew.eventlog.service import get_service
        from kiro_crew.eventlog.types import ACTIVITY_RECORD

        svc = get_service()
        # ENSURE FIRST, then dedupe: ``ensure`` folds a pre-upgrade
        # ``activity.jsonl`` into the log, and a scan before it would miss those
        # rows and append a permanent duplicate. Both steps are idempotent.
        svc.ensure(slug, member)
        if dedupe_session:
            # Matched on BOTH session and member: a colliding slug means one log
            # can hold two members. Only participation entries carry `session`;
            # routing decisions are distinct events and are not deduped.
            #
            # The scan is UNBOUNDED on purpose: the whole log is loaded either
            # way, so a limit saves no I/O and only misses a session resumed
            # after many later events, writing a duplicate record.
            from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

            if runtime_fabric_on():
                # The service answers from its index of the log's entries
                # (``eventlog.activity_index``), the same answer as the scan.
                from kiro_crew.eventlog.activity_index import recorded_in

                if recorded_in(svc, slug, session_key, member):
                    return False
            else:
                recent = svc.history(slug, before=None, limit=None)
                for ev in recent:
                    if ev.get("type") != ACTIVITY_RECORD:
                        continue
                    rec = ev.get("data") or {}
                    if rec.get("session") == session_key and rec.get("member") == member:
                        return False
        svc.append(slug, ACTIVITY_RECORD, entry)
        return True
    except Exception as exc:
        # ``already_owned`` is a LOST entry, so warn. The write lease is
        # non-blocking: a second process appending at the same instant
        # (``kirocrew-core`` is its own subprocess) is refused and nothing is
        # written. ``crew_log.lease`` says report the loss, do not retry; a
        # debug line would hide a dropped routing decision.
        if getattr(exc, "code", "") == CODE_ALREADY_OWNED:
            logger.warning(
                "member activity entry DROPPED for %r (session %r, via %r): another "
                "process owns writes to this member's log, so the entry is lost and "
                "is not retried: %s",
                member,
                session_key,
                via,
                exc,
            )
        else:
            logger.debug("member activity log write failed for %r", member, exc_info=True)
        return False


def read_activity(slug: str, limit: int = 0) -> list[dict]:
    """Return a member's activity entries, oldest first.

    The degrading view of :func:`_read_activity_checked`: it drops the
    completeness flag. Backed by the per-member append-only event log — the
    entries are the record dicts carried by ``ACTIVITY_RECORD`` events, in
    append order (oldest first). ``limit`` > 0 returns only the most recent N.
    Every failure reads as an empty list, so a caller that only displays or
    counts entries needs no try/except.
    """
    rows, _complete = _read_activity_checked(slug, limit)
    return rows


def _read_activity_checked(slug: str, limit: int = 0) -> tuple[list[dict], bool]:
    """Return a member's activity entries oldest first, and whether they are ALL of them.

    Backed by the per-member append-only event log: reads ``ACTIVITY_RECORD``
    events (newest first from the service), unwraps each to the record dict it
    carries, and reverses to oldest-first — the order the former file-backed
    reader returned. ``limit`` > 0 returns the most recent N. A bad slug or any
    read failure yields ``([], True)``.

    The second element is retained for callers that fail closed on a partial
    read of the agent-writable file. The event log commits one line
    per append under fsync and the reader repairs a torn trailing line at load,
    so a partial-read completeness gap does not arise here — the flag is
    always ``True`` on a successful read. It stays in the signature so the
    ``record_activity`` dedupe probe and its tests keep their shape.
    """
    try:
        validate_slug(slug)
    except MemberSlugError:
        return [], True
    try:
        from kiro_crew.eventlog.service import get_service
        from kiro_crew.eventlog.types import ACTIVITY_RECORD

        svc = get_service()
        events = svc.history(slug, before=None, limit=None)
        records = [
            ev.get("data") or {} for ev in reversed(events) if ev.get("type") == ACTIVITY_RECORD
        ]
        rows = [r for r in records if isinstance(r, dict)]
    except Exception:
        logger.debug("member activity log read failed for %r", slug, exc_info=True)
        return [], True
    return (rows[-limit:] if limit > 0 else rows), True
