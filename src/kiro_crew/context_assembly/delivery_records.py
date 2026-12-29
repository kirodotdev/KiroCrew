"""Per-session delivery records: what each session was already sent.

Two bounded, oldest-evicted records the builder keeps per session key, both keyed by
``ContextBuilder._cap_memo_key``:

* the shown-lesson record (``_ShownLessons``, defined in ``store_admission``): started
  from the session-start lessons block, reset when a compaction re-injection runs, and
  extended by the per-message lessons block, which ``_turn_lessons_block`` hands to
  ``store_admission.turn_lessons_block``;
* the trigger-matched skill bodies a session was sent, with the per-turn undo record
  that ``rollback_skill_bodies`` and ``commit_skill_bodies`` settle once the turn's fate
  is known.

The sub-agent notices a channel turn's build reads from its conversation's dashboard
tab ride the same per-turn settle, but their settle call goes to the turn that built,
never into a record here: another turn on the session cannot take it.

The ``[AWS ACCESS]`` note's record (``aws_access``) and the ``[WORKER MCP]`` block's
record (``worker_mcp``) are settled by the same two calls, and so is the
``[SCRATCH MOVED]`` note (``scratch_moved``). So is the record of the
``[SLACK SENDER]`` block each Slack sender was sent in a session
(:func:`slack_sender_due`), which only a turn a Slack message opened writes.

Builder state read and written: ``_lessons_shown``, ``_lessons_shadow_shown`` (the
``shadow`` mode's own shown-lesson record) and ``_lessons_shown_lock``;
``_slack_sender_told`` and ``_slack_sender_lock``;
``_sent_skill_bodies``, ``_sent_skill_agents``, ``_sent_skill_bodies_undo`` and
``_sent_skill_bodies_lock``; ``tab_notices_for_session`` is read; the bounds ``_SENT_SKILL_BODY_SESSIONS`` and ``_SENT_SKILL_BODY_ENTRIES`` are read
through the builder, so an instance override applies.

New per-session delivery records belong here.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.context_assembly import aws_access as _aws_access
from kiro_crew.context_assembly import scratch_moved as _scratch_moved
from kiro_crew.context_assembly import store_admission as _store_admission
from kiro_crew.context_assembly import worker_mcp as _worker_mcp

if TYPE_CHECKING:
    from collections import OrderedDict
    from collections.abc import Callable

    from kiro_crew.context import _ShownLessons

logger = logging.getLogger("kiro_crew.context")


def _shown_records(builder: Any, shadow: bool) -> OrderedDict[str, _ShownLessons]:
    """The real shown-lesson records, or the ``shadow`` mode's own.

    Shadow mode keeps what ``enforce`` would have sent apart from what was sent, so
    a later switch to ``enforce`` never skips a lesson the session was not shown.
    """
    return builder._lessons_shadow_shown if shadow else builder._lessons_shown


def _remember_startup_lessons(self, session_key: str, block: str, *, shadow: bool = False) -> None:
    """Start *session_key*'s shown-lesson record from its session-start block."""
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    key = self._cap_memo_key(session_key)
    records = _shown_records(self, shadow)
    with self._lessons_shown_lock:
        records[key] = ctx._ShownLessons(startup_block=block)
        records.move_to_end(key)
        while len(records) > ctx._LESSONS_SHOWN_SESSIONS:
            records.popitem(last=False)


def _forget_shown_lessons(self, session_key: str) -> None:
    """Compaction dropped every block this session was shown; lessons may come back."""
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    key = self._cap_memo_key(session_key)
    with self._lessons_shown_lock:
        for records in (self._lessons_shown, self._lessons_shadow_shown):
            if key in records:
                records[key] = ctx._ShownLessons()


def _live_shown_lessons(self, session_key: str, *, shadow: bool = False) -> _ShownLessons:
    """*session_key*'s record in place now, made the newest; the caller holds the lock.

    A session with none -- the setting turned on after it started, or its
    record dropped -- starts an empty one.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    key = self._cap_memo_key(session_key)
    records = _shown_records(self, shadow)
    record = records.get(key)
    if record is None:
        record = ctx._ShownLessons()
        records[key] = record
    records.move_to_end(key)
    while len(records) > ctx._LESSONS_SHOWN_SESSIONS:
        records.popitem(last=False)
    return record


def _turn_lessons_block(
    self,
    text: str,
    session_key: str,
    *,
    workspace: str | None,
    memory_store: str | None,
    project: str | None,
    member: str,
    execution_context: Any,
    context_groups: frozenset[str] | None,
) -> str:
    """The ``memory.inject_lessons_per_turn`` block for one message, or ``""``.

    Contract and rationale: ``context_assembly.store_admission.turn_lessons_block``.
    """
    return _store_admission.turn_lessons_block(
        self,
        text,
        session_key,
        workspace=workspace,
        memory_store=memory_store,
        project=project,
        member=member,
        execution_context=execution_context,
        context_groups=context_groups,
    )


def _dedup_triggered_bodies(
    self,
    session_key: str | None,
    agent: str | None,
    reset: bool,
    candidates: list[tuple[str, str]],
) -> set[str]:
    """Return the subset of *candidates* to DEMOTE from body to pointer.

    *candidates* is ``[(skill_key, body_sha256), ...]`` for the skills whose
    body this turn would inject. A skill is demoted when the SAME body hash
    was already recorded in this session — the provider replays native
    history, so a second identical copy adds nothing. A skill whose hash
    differs (an edited skill) is not demoted, so the new body arrives. The
    record is written at build time and read on the next match, so the dedup
    holds at EVERY ``build_message`` caller with no per-caller wiring. The
    check-and-record is one guarded transaction.

    *reset* True (a fresh session, or the first turn after a compaction, or
    an agent switch on this key) drops the prior record first: those are the
    turns whose provider window cannot hold the earlier bodies, so
    everything sends again. A missing ``session_key`` (CLI, tests) keeps no
    record and demotes nothing.

    Fails SAFE in both directions. A rare turn that builds but never lands
    records its body, so the next turn demotes it to the POINTER line — the
    agent still learns the skill applies, which is today's behaviour for an
    ``inject_on_trigger: false`` skill, not silence. And a missed reset
    likewise demotes to a pointer, never to nothing.

    Each build stashes the prior value of every entry it writes into
    ``_sent_skill_bodies_undo[key]`` so a caller whose turn never lands can
    call :meth:`rollback_skill_bodies` and undo this build's writes — the
    record then does not outlive the provider copy it names. Only fresh
    records and hash changes are captured; a demote touches an entry to the
    LRU end without changing its value, so it needs no undo.
    """
    if not session_key:
        return set()
    key = self._cap_memo_key(session_key)
    # Store a fixed-size digest of the agent, not the raw agent name: the
    # caller supplies `agent` at whatever length it likes and this entry
    # leaves `_sent_skill_agents` only by eviction, so an oversized name
    # would stay retained -- the same "cap the count AND the stored field"
    # reason `_cap_memo_key` digests the session key. `None` (no agent) must
    # stay distinct from any digest, so it is carried through unchanged.
    agent_key = None if agent is None else self._cap_memo_key(agent)
    demote: set[str] = set()
    undo: dict[str, str | None] = {}
    with self._sent_skill_bodies_lock:
        if reset or self._sent_skill_agents.get(key) != agent_key:
            self._sent_skill_bodies.pop(key, None)
        # A reset (or agent switch) drops the record, so this build starts
        # the session's history fresh; its own writes are the only thing a
        # rollback of THIS turn should undo, so start the undo log empty.
        self._sent_skill_bodies_undo.pop(key, None)
        # Move this session to the END of the LRU maps (pop + reinsert the
        # SAME record object) so eviction drops the least-recently-touched
        # session -- the insertion-ordered shape `_cap_figures` uses.
        sent = self._sent_skill_bodies.pop(key, {})
        self._sent_skill_bodies[key] = sent
        self._sent_skill_agents.pop(key, None)
        self._sent_skill_agents[key] = agent_key
        for skill_key, digest in candidates:
            # Store under a fixed-size digest of the skill key, not the key
            # itself: a skill key reaches here from the caller at whatever
            # length it likes and an inner entry leaves the record only by
            # eviction, so an oversized key would stay retained. Digesting it
            # makes `_SENT_SKILL_BODY_ENTRIES` govern bytes as well as count,
            # the same reason `_cap_memo_key` digests the session key.
            skey = self._cap_memo_key(skill_key)
            if sent.get(skey) == digest:
                demote.add(skill_key)
                # Touch so the per-session cap keeps the still-matching skill.
                sent[skey] = sent.pop(skey)
            else:
                # Capture the prior value once (None if the entry is new) so
                # a rollback restores exactly what stood before this build.
                if skey not in undo:
                    undo[skey] = sent.get(skey)
                sent.pop(skey, None)
                sent[skey] = digest
        # Bound the inner dict AND the session map with the SAME cap that
        # admits entries, so what is retained equals what was admitted. A
        # session that matches more than `_SENT_SKILL_BODY_ENTRIES` distinct
        # skills over its life, or more than `_SENT_SKILL_BODY_SESSIONS`
        # sessions live at once, drops its oldest record — and a dropped
        # entry re-injects that body on its next match. That is fail-safe (a
        # re-sent body, never a dropped skill) but it silently narrows dedup
        # coverage, so report each forced eviction rather than evicting
        # quietly: an operator watching a session matching an unusually wide
        # skill set can see the record is at its bound.
        while len(sent) > self._SENT_SKILL_BODY_ENTRIES:
            dropped = next(iter(sent))
            sent.pop(dropped, None)
            logger.debug(
                "skill-body dedup: per-session entry cap %d reached for "
                "session=%s; oldest skill record evicted, its body "
                "re-injects on next match",
                self._SENT_SKILL_BODY_ENTRIES,
                key,
            )
        while len(self._sent_skill_bodies) > self._SENT_SKILL_BODY_SESSIONS:
            oldest = next(iter(self._sent_skill_bodies))
            self._sent_skill_bodies.pop(oldest, None)
            self._sent_skill_agents.pop(oldest, None)
            self._sent_skill_bodies_undo.pop(oldest, None)
            logger.debug(
                "skill-body dedup: session cap %d reached; oldest session "
                "record evicted, its bodies re-inject on next match",
                self._SENT_SKILL_BODY_SESSIONS,
            )
        # Keep only THIS build's undo entry for the session, and only for
        # keys that survived the cap above: an eviction drops a key from
        # `sent`, so retaining its undo row would hold a row the per-session
        # count already refused — the undo map must obey the same bound as
        # the record it reverses. A landed turn never rolls back and the
        # next build overwrites this entry; a dropped undo row only means an
        # evicted body re-injects on its next match, which is already the
        # eviction's fail-safe.
        undo = {skey: prior for skey, prior in undo.items() if skey in sent}
        if undo:
            self._sent_skill_bodies_undo[key] = undo
        else:
            self._sent_skill_bodies_undo.pop(key, None)
    return demote


def rollback_skill_bodies(self, session_key: str | None) -> None:
    """Undo the current turn's skill-body dedup writes for *session_key*.

    Call at a turn's ``finally`` when the turn did NOT land (a provider
    error, a cancel, a driver fault): the prompt that carried the freshly
    recorded bodies never reached the provider window, so the build-time
    record names bodies the model never received. Restoring the pre-build
    values makes the next turn re-inject them as full bodies rather than
    demote them to pointers.

    Acts on an undo entry only. A landed build clears its own undo entry
    through :meth:`commit_skill_bodies`, and turns on one session key are
    serialized, so an armed undo entry belongs to the current turn's own
    un-settled build — a turn that built no context (a slash command, an
    early return) finds nothing armed and is a no-op. Idempotent and
    best-effort: a missing key or record is a no-op, and it never raises so
    the turn's own outcome stands. A caller that skips it keeps the fail-safe
    (the next turn demotes to a pointer, not silence).

    The ``[AWS ACCESS]`` note this turn's build recorded is taken back with it.
    """
    if not session_key:
        return
    _aws_access.settle(self, session_key, landed=False)
    _worker_mcp.settle(self, session_key, landed=False)
    _scratch_moved.settle(session_key, landed=False)
    _settle_slack_sender(self, session_key, landed=False)
    key = self._cap_memo_key(session_key)
    with self._sent_skill_bodies_lock:
        undo = self._sent_skill_bodies_undo.pop(key, None)
        if not undo:
            return
        sent = self._sent_skill_bodies.get(key)
        if sent is None:
            # The record was evicted or reset since the build; nothing of
            # this build survives to undo.
            return
        for skey, prior in undo.items():
            if prior is None:
                sent.pop(skey, None)
            else:
                sent[skey] = prior


def commit_skill_bodies(self, session_key: str | None) -> None:
    """Discard the current turn's rollback state after its turn LANDED.

    Call at a turn's ``finally`` when the turn landed. The build-time record
    stays (the bodies reached the provider window), but the undo entry that
    would let a rollback erase them is dropped, so a later turn that never
    lands cannot roll back a build that already succeeded. Without this a
    landed build's undo stays armed until the next build, and the next
    non-landing turn's ``finally`` would roll back the earlier LANDED build,
    wrongly re-injecting bodies the window already holds. Idempotent and
    best-effort: a missing key or no armed entry is a no-op; never raises.

    The ``[AWS ACCESS]`` note this turn's build recorded is kept with it.
    """
    if not session_key:
        return
    _aws_access.settle(self, session_key, landed=True)
    _worker_mcp.settle(self, session_key, landed=True)
    _scratch_moved.settle(session_key, landed=True)
    _settle_slack_sender(self, session_key, landed=True)
    key = self._cap_memo_key(session_key)
    with self._sent_skill_bodies_lock:
        self._sent_skill_bodies_undo.pop(key, None)


#: Sessions, and senders in one session, whose ``[SLACK SENDER]`` record is kept. In
#: memory, oldest evicted: one past the bound is sent its block once more.
_SLACK_SENDER_SESSIONS = 512
_SLACK_SENDER_PER_SESSION = 64


def forget_slack_senders(builder: Any, session_key: str | None) -> None:
    """Drop every sender's ``[SLACK SENDER]`` record of *session_key*: its window is new.

    Called on every build that starts or rebuilds a context window (a new or resumed
    session, the turn after a compaction), whoever opened the turn: the window flag
    is spent by the first turn after the cut, which need not be a listed person's.
    """
    if session_key:
        with builder._slack_sender_lock:
            builder._slack_sender_told.pop(builder._cap_memo_key(session_key), None)


def slack_sender_due(builder: Any, session_key: str | None, sender_id: str, block: str) -> bool:
    """Whether this turn's message carries *block*, the ``[SLACK SENDER]`` block of *sender_id*.

    Due on the sender's first message in *session_key* since its context window
    began (:func:`forget_slack_senders`), and when *block* differs from the one the
    session last took for them. The record is a digest per session and sender; it
    counts only once the turn settles as landed (:func:`_settle_slack_sender`), so a
    turn that never reached the provider sends the block again. No session key keeps
    no record: the block is sent every time.
    """
    if not session_key:
        return True
    sender = builder._cap_memo_key(sender_id)
    digest = builder._cap_memo_key(block)
    with builder._slack_sender_lock:
        records = builder._slack_sender_told
        told = records.setdefault(builder._cap_memo_key(session_key), {})
        records.move_to_end(builder._cap_memo_key(session_key))
        if told.get(sender) == (digest, True):
            return False
        # (digest, False) until a settle says the prompt landed.
        told.pop(sender, None)
        told[sender] = (digest, False)
        while len(told) > _SLACK_SENDER_PER_SESSION:
            del told[next(iter(told))]
        while len(records) > _SLACK_SENDER_SESSIONS:
            records.popitem(last=False)
    return True


def _settle_slack_sender(builder: Any, session_key: str, *, landed: bool) -> None:
    """Keep or take back the ``[SLACK SENDER]`` records this turn's build wrote."""
    with builder._slack_sender_lock:
        told = builder._slack_sender_told.get(builder._cap_memo_key(session_key))
        if not told:
            return
        for sender, (digest, settled) in list(told.items()):
            if not settled and landed:
                told[sender] = (digest, True)
            elif not settled:
                del told[sender]


def _read_tab_notices(self, session_key: str | None, settles: list[Callable[[bool], None]]) -> str:
    """The sub-agent notices queued on the tab showing *session_key*, as a turn prefix.

    A notice for a channel conversation's agent waits on the dashboard tab that shows
    the conversation, and a turn started in the channel's own thread never runs the
    tab's drain, so its build reads them here through the dashboard's
    ``tab_notices_for_session``. They stay queued: the call that removes and settles
    them once the turn landed replaces what *settles* held, a list the building turn
    owns and settles (``turn_bracket.rollback_skill_bodies``), so a rebuild of the
    turn (a compaction replay) reads them again and no other turn can settle them.
    ``""`` when none are queued or no dashboard installed the reader.
    """
    settles.clear()
    read = self.tab_notices_for_session
    if not session_key or read is None:
        return ""
    queued = read(session_key)
    if not queued:
        return ""
    notices, settle = queued
    settles.append(settle)
    return "\n\n".join(notices) + "\n\n"
