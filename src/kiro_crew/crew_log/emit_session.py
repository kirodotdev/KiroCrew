"""Session lifecycle facts: a session opened, adopted, released or spawned, and its class.

:func:`on_session_opened` writes the opening entry -- creating the crew log, resuming it, or
superseding the slot's previous one -- and the other entry points record a takeover, a release,
a spawn, the class a session holds (``session/class``) and a tab that was listed as open but
did not come back. A unit CREATED for a slot that already had units is followed by the slot
carry: every slot fold's state written into the new unit (``session/carried``), then a
``session/closed {superseded}`` on each older unit nothing still holds
(:func:`_queue_slot_carry`), which is what lets retention collect them.
"""

from __future__ import annotations

import functools
import logging
import threading
import time
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from kiro_crew.crew_log.emit_runtime import (
    _child_gone_probe,
    _forget_session,
    _hand_over,
    _handle,
    _queue_predecessor_walk,
    _queue_tail_repair,
    _release_landed_handle,
    _remember,
    _report,
    _submit,
    _tracker,
    _write,
    child_pinned_to,
    live_turn,
)
from kiro_crew.crew_log.emit_state import (
    _KIND,
    _MAX_OPEN_CREW_LOGS,
    _SRC_GATEWAY,
    _creation_failed,
    _crew_log,
    _last_class,
    _lock,
    _note_eager,
    _repair_walked,
    _session_key_probe,
    enabled,
    logger,
)
from kiro_crew.crew_log.emit_text import _entry_line_fits
from kiro_crew.crew_log.emit_tree import (
    _candidate_is_same_slot,
    _durable_previous,
    _parent_citation,
    _record_session_tree_decision,
    _record_session_tree_edge,
    _record_session_tree_spawn,
    _tree_settle_hooks,
)

if TYPE_CHECKING:  # pragma: no cover -- typing only; the runtime imports stay gated
    # Type-only, so the boot-path import gate is untouched: this name exists for the
    # checker and for test_crew_log_exc_info_sites.py, which reads annotations to decide
    # whether a frame can hold a handle. A handle passed in as ``Any`` is invisible to it.
    from kiro_crew.crew_log.projection import Checkpoint
    from kiro_crew.crew_log.schema import Entry
    from kiro_crew.crew_log.store import CrewLog


#: Used when a call site has no agent name, matching the repo's own default.
_DEFAULT_AGENT = "kirocrew"


def _seed_attempts(session_id: str, log: CrewLog) -> None:
    """Rebuild *session_id*'s attempt map from the entries already in its file.

    Runs on the writer thread, and only when memory cannot answer instead: a
    resume, or a session whose map the bound evicted. Without it a restart between
    two retries of one ordinal resets the count and writes attempt 1 twice, which
    is precisely the collision this field exists to prevent -- and the in-memory map
    cannot survive the restart that makes the collision possible.

    NOT on every open. The scan walks the whole file on the single writer thread
    (decoding only the records that name ``turn/started``), so seeding a session
    that already holds its counts would cost one full rescan per open against a
    file that only grows -- paid by every other session's appends too, since they
    queue behind it.

    Best-effort: a file this cannot read leaves the map empty, which degrades to
    the old behaviour rather than failing the resume.
    """
    highest: dict[int, int] = {}
    try:
        # Like read_page, this best-effort scan keeps readable records; folds still refuse seq damage.
        # Only records whose bytes hold the type as a JSON string are decoded, so the cost
        # follows the turns, not the whole file; the type check below still decides.
        for entry in log.iter_from(1, strict_seq=False, contains=b'"turn/started"'):
            if entry.type != "turn/started":
                continue
            turn = entry.data.get("turn")
            if not isinstance(turn, int) or isinstance(turn, bool):
                continue
            attempt = entry.data.get("attempt")
            if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
                attempt = 1
            if attempt > highest.get(turn, 0):
                highest[turn] = attempt
    except Exception as exc:
        _report("seeding turn attempts", exc, op="seed-turn-attempts")
        return
    _tracker().seed_attempts(session_id, highest)


def _latch_class(session_id: str, observed: "tuple[str, str, bool, str]") -> None:
    """Remember the class a line just stated for *session_id*.

    Called only AFTER the entry carrying it is on disk, for the reason
    ``on_request_configured`` gives about its own fingerprint: committing the
    value before the append would let one transient failure suppress every later
    statement of the same class, leaving the log permanently without the record.
    """
    with _lock:
        _last_class[session_id] = observed
        _last_class.move_to_end(session_id)
        _tracker().trim(_last_class, _MAX_OPEN_CREW_LOGS, lambda k: k, "session classes")


def _note_class_change(
    session_id: str, log: CrewLog, observed: "tuple[str, str, bool, str] | None"
) -> None:
    """Append ``session/class`` when *observed* is not what this log last stated.

    The class recorded when a log is opened is true of that instant, and a session
    can be given a channel surface, an app owner or a different memory mode while
    it runs. A reader deciding whether one session may read this log has to be able
    to see that, and for a session that has closed the log is the only thing left
    to see it in -- so a move is recorded here rather than left to a live lookup
    that will not be available when the question is asked.

    ``observed`` is ``None`` when the caller supplied no memory mode. Nothing is
    written then, matching the opening entry: a log that states no class refuses
    every test built on one, and appending a transition to it would leave a log
    whose class history has a middle but no beginning.

    A latch MISS appends rather than seeds. The latch is bounded, so an eviction
    is possible while the log stays open, and the two directions are not
    symmetric: a redundant line cannot change a fold that takes the most
    restrictive value each member ever held, while a skipped one silently widens
    who may read the log.
    """
    if observed is None:
        return
    with _lock:
        known = _last_class.get(session_id)
    if known == observed:
        return
    memory, app, channel, workspace = observed
    data: dict[str, Any] = {"memory": memory}
    if app:
        data["app"] = app
    if channel:
        data["channel"] = True
    if workspace:
        data["workspace"] = workspace
    log.append("session/class", data, src=_SRC_GATEWAY)
    _latch_class(session_id, observed)


def on_class_observed(
    session_id: str,
    *,
    memory: str = "",
    app: str = "",
    channel: bool = False,
    workspace: str = "",
) -> None:
    """Record that this session's CLASS is now *(memory, app, channel, workspace)*.

    For the moment a class becomes true rather than the moment someone next samples
    it. The per-turn observation in :func:`on_session_opened` cannot see a channel
    link that commits and is removed inside ONE turn, and content authored through
    that link is in the log with nothing saying it was published -- so the surfaces
    that COMMIT a link call this instead of waiting to be sampled.

    Writes nothing when the class has not moved, and nothing at all when *memory* is
    empty: a log that states no class refuses every test built on one, and appending a
    transition to it would leave a history with a middle and no beginning.

    Returns without waiting, like every other emitter here, which is what lets a
    caller holding a lock use it. That is safe because a write this writer permanently
    loses is itself recorded, and the class fold reads a dropped write as a hole -- so
    a lost move costs a refusal rather than a silent grant.
    """
    if not session_id or not memory:
        return
    observed = (memory, app, channel, workspace)

    def _job() -> None:
        log = _handle(session_id)
        if log is None:
            return
        _note_class_change(session_id, log, observed)

    _submit(_job, "appending session/class", session_id)


def on_session_adopted(
    session_id: str,
    *,
    slot: str,
    parent_slot: str,
    parent_sid: str = "",
    previous_parent_slot: str = "",
    previous_parent_sid: str = "",
    on_settled: "Callable[[bool], None] | None" = None,
) -> None:
    """Record that *parent_slot* has TAKEN OVER the session *session_id*.

    Written on the session that moved, which is the side ``session/opened.parent``
    already puts a creating edge on -- so the tree reads one axis from one place, and a
    takeover of a session that has children costs one entry rather than one per
    descendant, because descendants cite this session's slot and not a path through it.

    Nothing is rewritten, and nothing could be: the log is append-only, and the opening
    entry states who OPENED the session, which stays true. This entry states who holds
    it now, and the fold prefers the newest of the two.

    ``previous_parent`` is recorded for a reader of the log and is not folded. It is
    passed as two plain strings rather than a mapping so this signature says exactly
    which values it accepts, and the ``sid`` half is omitted when the caller has none:
    an empty string would read as a parent whose id is blank.

    Returns without waiting, like every other emitter here, and the projection is
    advanced inside the job AFTER the append succeeds -- durability first, then memory --
    so the disk can never hold a decision the memory lacks, and a lost write leaves the
    tree where it was rather than moving it on the strength of an append that did not
    land.

    ``on_settled`` is how a CALLER waits for that outcome, and this entry point has one
    where the others do not because the append IS the operation here: a verb that told
    its caller "adopted" and then lost the write would have reported a takeover that
    never happened. It is called once, off the caller's thread, with ``True`` when the
    entry is on disk and ``False`` when the write was given up on or there was no log to
    write to. Not awaited HERE -- ``_submit`` must never block the loop -- so the waiting
    is the caller's to bound.
    """
    if not session_id or not slot or not parent_slot:
        # No slot is not a tree edge: the tree is keyed by slot, so an entry with
        # neither side of the edge names nothing a reader could fold.
        if on_settled is not None:
            on_settled(False)
        return
    data: dict[str, Any] = {"parent": _parent_citation(parent_slot, parent_sid)}
    previous = _parent_citation(previous_parent_slot, previous_parent_sid)
    if previous:
        data["previous_parent"] = previous

    settle = _tree_settle_hooks(on_settled)

    def _job() -> None:
        log = _handle(session_id)
        if log is None:
            settle.fail()
            return
        written = log.append("session/adopted", data, src=_SRC_GATEWAY)
        _note_tree_record(slot)
        settle.wrote()
        _record_session_tree_decision(session_id, slot, written, parent_slot)
        # After the tree holds the decision, so the wake reaches the creator's cell.
        _note_eager(written, "session/adopted", session_id, data)

    _submit(
        _job,
        "appending session/adopted",
        session_id,
        after=settle.after,
        on_permanent_drop=settle.fail,
    )


def on_session_released(
    session_id: str,
    *,
    slot: str,
    previous_parent_slot: str = "",
    previous_parent_sid: str = "",
    on_settled: "Callable[[bool], None] | None" = None,
) -> None:
    """Record that the session *session_id* has been LET GO and is a root again.

    The counterpart of :func:`on_session_adopted` and the only entry that takes a
    parent edge away. A ``session/opened`` carrying no parent does not: it means that
    entry did not repeat a creator, which a reader must not read as a retraction, so
    the retraction needs a record of its own.

    ``previous_parent`` is the parent that let it go, recorded for a reader and not
    folded. It is optional because the entry's meaning does not depend on it: what this
    says is that there is no parent NOW.

    ``on_settled`` reports the durable outcome, for the reason it does on
    :func:`on_session_adopted`: the append is the operation, so a caller that must not
    claim a release it did not land waits for this.
    """
    if not session_id or not slot:
        if on_settled is not None:
            on_settled(False)
        return
    data: dict[str, Any] = {}
    previous = _parent_citation(previous_parent_slot, previous_parent_sid)
    if previous:
        data["previous_parent"] = previous

    settle = _tree_settle_hooks(on_settled)

    def _job() -> None:
        log = _handle(session_id)
        if log is None:
            settle.fail()
            return
        written = log.append("session/released", data, src=_SRC_GATEWAY)
        _note_tree_record(slot)
        settle.wrote()
        _record_session_tree_decision(session_id, slot, written, None)
        # After the tree holds the decision, so the wake reaches the creator's cell.
        _note_eager(written, "session/released", session_id, data)

    _submit(
        _job,
        "appending session/released",
        session_id,
        after=settle.after,
        on_permanent_drop=settle.fail,
    )


def on_session_spawned(
    creator_sid: str,
    *,
    creator_slot: str,
    child_slot: str,
    on_settled: "Callable[[bool], None] | None" = None,
) -> None:
    """Record, on the CREATOR's log, that *creator_slot* created *child_slot*.

    The child has no log yet -- its log is keyed by an ACP session id that only exists
    after its first turn -- so this is the only durable record of the creating edge
    before that turn. Without it a gateway restart in between lost the edge for good.

    The creator is the session whose log holds the entry, so the entry names only the
    child. A creator with no ACP session has no log to write to; ``_handle`` then
    answers None and nothing is written, which leaves today's in-memory witness as the
    only record, as before.

    Returns without waiting, and the projection is advanced inside the job AFTER the
    append succeeds. ``on_settled`` reports the durable outcome the way it does on
    :func:`on_session_adopted`: called once, off the caller's thread, ``True`` when the
    entry is on disk and ``False`` when it was given up on or there was no log.
    """
    if not creator_sid or not creator_slot or not child_slot or creator_slot == child_slot:
        if on_settled is not None:
            on_settled(False)
        return
    data: dict[str, Any] = {"child": {"slot": child_slot}}

    settle = _tree_settle_hooks(on_settled)

    def _job() -> None:
        log = _handle(creator_sid)
        if log is None:
            settle.fail()
            return
        written = log.append("session/spawned", data, src=_SRC_GATEWAY)
        _note_tree_record(creator_slot)
        settle.wrote()
        _record_session_tree_spawn(creator_sid, creator_slot, child_slot, written)
        # After the tree holds the create, so the creator's page draws the new worker.
        _note_eager(written, "session/spawned", creator_sid, data)

    _submit(
        _job,
        "appending session/spawned",
        creator_sid,
        after=settle.after,
        on_permanent_drop=settle.fail,
    )


def on_open_tab_unrestored(
    session_id: str,
    *,
    listed: int,
    restored: int,
    kept: int,
) -> None:
    """Record that this session's tab was listed as open but did not come back.

    The durable account of a dashboard startup that could not rebuild a tab. Before
    this, a tab that vanished left NOTHING anywhere: no ``session/closed``, because
    the gateway did not stop serving the session; no delete, because nothing was
    deleted; and the restore's own ``logger.warning`` goes to a rotated gateway log
    that is gone long before anyone asks what happened. So the only account of a lost
    working set was the user noticing it, which is how a loss of sixteen tabs went
    from happening to being understood with nothing in between.

    It is emitted on the DROPPED session's own log rather than on a gateway-wide one
    because that is where a reader goes: the question is always "what happened to this
    conversation", asked of the conversation. The counts put the one tab in context --
    one of sixteen that did not come back reads differently from one of one.

    ``kept`` is how many listed keys this restore DROPPED -- the shown-missing
    subset, this tab included. They are not gone from disk: the keys stay in the
    reopen seed and are re-read next boot. The entry says the tab was not SHOWN,
    which is the fact the user saw. (A remote-only seed that is expected to sit
    unrestored across boots is deliberately NOT in this count -- see
    ``_record_unrestored_open_tabs`` -- so a correctly-behaving system does not
    raise the notice.)
    """
    if not session_id:
        return
    # No session serves a tab that did not come back, so no ``session/closed`` will
    # release the handle this write opens. Kept, it holds the unit's write lease until
    # the handle cache evicts it or the process exits, and History's permanent delete
    # answers ``owned`` and leaves the conversation's log on disk.
    _write(
        session_id,
        "session/unrestored",
        {"listed": int(listed), "restored": int(restored), "kept": int(kept)},
        src=_SRC_GATEWAY,
        on_settled=functools.partial(_release_landed_handle, session_id),
    )


def on_session_opened(
    session_id: str,
    *,
    agent: str = "",
    slot: str = "",
    model: str = "",
    model_requested: str = "",
    cwd: str = "",
    owner: str = "default",
    resumed: bool = False,
    parent_slot: str = "",
    parent_sid: str = "",
    depth: int | None = None,
    memory: str = "",
    app: str = "",
    channel: bool = False,
    workspace: str = "",
    previous_sid: str = "",
    previous_undecided: bool | None = None,
    session_key: str = "",
    minted: bool = False,
) -> None:
    """Create the crew log if this session has none, then echo its header.

    Called once per turn, because the per-turn session claim is where the ACP
    id becomes known -- but an entry is written only when there is something new
    to say: the crew log was just created, or this claim RE-ATTACHED to an existing
    conversation (a new gateway process taking over the same session id). A warm
    reuse of a session already carrying a crew log adds nothing, so it is silent.

    ``owner`` and ``agent`` are header fields, written once at create time and
    never rewritten. A resumed session id reuses its existing crew log and
    appends, so an agent or model switch that kept the conversation continues
    one log rather than starting a second one. ``model`` is not a header field
    in the storage schema, so it is carried on this entry instead.

    ``model`` is the id the backend CONFIRMED, and it is empty whenever that id
    is not known. It alone cannot say what the gateway chose: no tier resolved
    anything above the backend's own default, a chosen model was applied, or a
    chosen one never took effect and the backend's choice serves instead (a model
    this account cannot run is withheld before it is sent, and a ``set_model``
    that raises is logged and left alone). Each of the last two can end with an id
    here or without one.

    So ``model_requested`` records what the gateway SELECTED for the ALLOCATION
    that produced this session, and its presence is not conditioned on ``model``.
    The caller resolves that value once, hands it to the provider and retains it
    with the slot, because the turn that observes a session is not always the one
    that allocated it: an eager allocation can outlive a config change, and
    re-resolving at the first turn would record a model that session never used.
    Selection is not transmission either: the withhold happens inside the
    provider, so this field names the choice rather than a message the backend
    received. The pair is the record -- ``model`` states what serves the session,
    ``model_requested`` what was chosen -- and the entry infers nothing from the
    two. A difference between them is not by itself a refusal, because the backend
    serves the spelling it resolved; whether a choice was APPLIED is not something
    this entry knows, and a reader that needs it reads the provider's own outcome
    rather than comparing these strings. Absent ``model_requested`` means no tier
    resolved one, OR that this process did not observe the allocation (a re-attach
    carries provenance from a process that is gone) -- and on an entry written
    before the field existed it means nothing at all.

    ``parent_slot`` names the session that made this one through
    ``session_create`` (the slot's ``_created_by``), and ``parent_sid`` the
    creator's ACP session id as ``session_create`` froze it at mint (the slot's
    ``_created_by_sid``) -- the creator crew log that holds the call. The edge is
    written on the CHILD because that is the side that knows it: the creator is
    stamped on the slot at mint, before any turn, while the creator never learns
    the child's session id, which is assigned at the child's first turn. The sid
    is NOT read live here: a creator slot can be closed and replaced between the
    mint and the child's first turn, and a live read would cite the replacement's
    crew log in an entry that can never be corrected. Both empty means nobody
    created this session (a person's own tab, a fork) and no ``parent`` is
    written at all, so a fold can tell "no creator" from "creator unknown".

    ``depth`` is how many creators stand ABOVE this session: ``0`` for a session
    nobody created, and a child's creator's depth plus one. It is the caller's
    reading, resolved before the call and passed in rather than derived here,
    which is the whole point of the field. The creator chain lives across OTHER
    sessions' logs, so the only two ways to answer are to join those logs or to
    ask the tree a reader already holds in memory -- and this runs on the writer
    thread, where neither belongs. The caller is where the no-I/O read already
    happens (the same fold ``parent_slot`` itself can come from), so the depth
    arrives as a value and this function only records it.

    ``None`` -- the default -- writes no key, and that is the honest answer for
    every caller and every state that cannot establish the number: a writer that
    does not resolve one, and a session whose creator is KNOWN to exist while the
    tree could not place it. It is deliberately NOT inferred from ``parent_slot``
    being empty, which would be the obvious shortcut and is wrong: an empty
    creator covers both a session nobody made and one whose creator this entry
    may not cite, and writing ``0`` for the second would record a child as the
    root of its own tree in an entry nothing rewrites. A caller that knows there
    is no creator says ``0`` and says it on purpose.

    ``memory``, ``app`` and ``channel`` record WHAT KIND of session this log
    belongs to: the slot's memory mode verbatim, the app that owns it if one does,
    and whether its conversation is published to a messaging channel by a link or
    a mirror. They are written as one ``class`` object and only when ``memory`` is
    given, which makes that member the witness that the class was recorded -- so a
    reader can tell a session with nothing to declare from a log written before
    this existed, and must refuse rather than assume on the second.

    They belong on the record rather than in a live lookup because the question
    they answer -- may another session read this log -- is asked about sessions
    that have CLOSED, and a closed session has no slot left to ask. They are also
    facts and not a verdict: recording "readable" would freeze this build's reading
    of a rule into an entry that can never be corrected. The facts are true when
    the log is opened; a class a session ACQUIRES later (a channel link added
    mid-conversation) is not in them, so a reader that can also see the live
    session applies both and refuses on either.

    ``previous_sid`` names the crew log this SLOT was writing before, and it
    answers the continuity ``resumed`` cannot. ``resumed`` is true only when this
    claim re-attached to the same crew log; when the ACP session was instead torn
    down and a successor cold-started, the successor has a different id and
    therefore a different unit, and nothing in the record joined the two. So a
    ``create`` that is handed a DIFFERENT prior id writes ``previous {sid}``, and
    the comparison is made here rather than trusted from the caller: on the resume
    path the prior id and this one are the same store, and an edge pointing at
    itself would make a chain walker loop. Empty, or equal to this session, means
    no edge is written -- the slot's first crew log, and a predecessor the gateway
    could not name, are both "nothing to follow" rather than a store with an empty
    name.

    The edge itself is a citation and nothing more: this entry records which store
    came before, and no writer here touches that store. Closing the superseded
    store's own dangling turn and tool calls is a SEPARATE job, queued under that
    store's id so it runs behind whatever that store still owes -- see
    :func:`_repair_superseded`. Keeping the two apart is what lets the entry land
    at once while the repair waits for an ordering it cannot have yet.

    ``session_key`` is the session key this unit's turns run under: the dashboard tab's
    effective session key (its linked key when it has one), or the channel
    conversation's own key. It is recorded beside ``slot`` because the two differ for a
    tab linked to another conversation's key, and a ledger caller in this unit reads and
    writes under that key's spelling, which joins the units headed with it. The slot
    carry reads it back from this unit's opening entry and joins those units too
    (:func:`kiro_crew.session_ledger.ledger_carry_units`); a unit whose opening states no
    key is not carried at all, since its carry could not know that join. Empty writes no
    key.

    ``minted`` is the caller's statement that the provider's live handle got this id from
    its own ``session/new`` (``kas_record_retirement.minted_session``). Written only when
    True; a chat delete reads it back (``store_units.unit_opened_minted``) as the proof
    that the engine record is this conversation's to delete.
    """
    if not session_id or not enabled():
        return
    # Read BEFORE the release below, which is what makes this the only place the
    # evidence still exists: a claim ends every turn this process believes is
    # running, so by the time the write job runs the record is already gone.
    live_at_claim = live_turn(session_id)
    # A claim ends every turn this process has no closer coming for. A turn whose
    # terminal event is already queued keeps its record, because the write job
    # owes the release and the file still shows that turn open until the entry
    # lands.
    _tracker().release_unclosed(session_id)
    # Latched on the FIRST attempt and read back on every later one. The decisions
    # below are derived from filesystem state this job itself changes: a retry after
    # the header landed but the entry did not finds ``exists`` true and ``created``
    # false, so an unlatched decision would flip to "nothing new to say" and skip
    # the entry it still owes -- permanently, and without counting the loss. It
    # holds the supersede edge too, which is a session id rather than a flag, so
    # the values are not all bools.
    announce: "dict[str, Any]" = {}

    from kiro_crew.crew_log.pending_open import drain as _drain_pending

    def _job() -> None:
        created = False
        if _crew_log().CrewLog.exists(_KIND, session_id):
            # THE resume path, and the only caller that may repair. ``resumed``
            # means this claim re-attached to a conversation a DIFFERENT gateway
            # process was writing, so a turn left open in that file belongs to a
            # writer that is gone and closing it records what happened. A warm
            # reuse inside this process passes ``resumed=False`` and must not
            # repair: its turn may still be running. A reconnect after a cache
            # eviction never reaches here at all -- it goes through ``_handle``,
            # which opens without repair.
            #
            # A live turn of OUR OWN contradicts the claim. ``resumed`` is the
            # caller's belief that the writer is gone, and this process holding a
            # running turn for that id is direct evidence that it is not -- it is
            # us. Repairing then closes a turn that is still producing entries, and
            # the file ends up saying the turn completed as interrupted and then
            # completed again for real, with the same tool closed both unknown and
            # completed: a fold reads two outcomes for one turn and cannot tell
            # which happened. Local evidence beats the flag, so this degrades to a
            # reconnect. A writer in ANOTHER process is caught one layer down
            # instead of here: the repair is an append, so it takes that unit's
            # write ownership and is refused while another process holds it, and
            # this check is what covers the same-process race a cache eviction
            # produces -- which no kernel lock can see, both handles being ours.
            may_repair = bool(resumed) and not live_at_claim
            if resumed and live_at_claim:
                logger.warning(
                    "session log %s: opened as a resume while turn %d is still "
                    "running in this process, so the open turn is NOT repaired -- "
                    "closing it would record an outcome the turn never had and then "
                    "be followed by the rest of that turn",
                    session_id,
                    live_at_claim,
                )
            # A repair may close an unmatched `subagent/spawned` only for a child
            # with no outcome still coming, and `resumed` cannot answer that: it is
            # raised for an IN-PROCESS `session/load` too, so it does not even imply
            # a different process wrote this file, let alone that the children that
            # process spawned have stopped. The registry of running children is the
            # only thing that knows, and a process with none registered closes no
            # child at all.
            log = _crew_log().CrewLog.open(
                _KIND, session_id, repair=may_repair, child_gone=_child_gone_probe(session_id)
            )
            # Rebuild the attempt counts from what is already in the file, for
            # the two cases where memory cannot answer: a resume, whose counts
            # belong to a process that is gone, and a session whose map was
            # evicted by the bound. A warm reuse still HOLDS its counts, and
            # re-seeding it would rescan the whole file on the one thread that
            # serializes every session's appends -- once per open, against a file
            # that only grows.
            needs_seed = bool(resumed) or not _tracker().knows_attempts(session_id)
            if needs_seed:
                _seed_attempts(session_id, log)
            if slot and resumed:
                # CRASH RECOVERY. The edge is DURABLE and the repair job is not: the
                # opening entry carrying ``previous.sid`` is an append, while the
                # repair rides the in-memory buffer, so a crash between the two loses
                # the repair and a superseded id is never resumed to re-queue it. A
                # re-attach is the one moment a later process holds this crew log
                # again and can read its OWN edge back, so the repair is recovered
                # from the file rather than from state that did not survive.
                #
                # This log's own entry, never the caller's ``previous_sid``. The latch
                # below refuses the caller's value on a re-attach for a stated reason
                # -- the unit it names may be this same one or an unrelated one that
                # is still LIVE -- and that reason does not apply here: this value was
                # written by an earlier attempt of THIS session's opening entry, which
                # verified it against the slot before writing it.
                #
                # Gated on ``slot`` because the repair verifies the candidate against
                # that slot and refuses without one, and nothing is lost by the gate:
                # an edge is only ever written for two crew logs KNOWN to be one
                # slot's, so a session with no slot has no durable edge to recover.
                # On ``resumed`` because a warm turn owes no opening entry and returns
                # below before any repair is queued.
                #
                # Latched like every other decision in this job, so a retry acts on
                # the first attempt's reading rather than re-deriving from a file the
                # attempt before it may have changed.
                announce.setdefault("recovered_previous", _durable_previous(session_id))
        else:
            log = _crew_log().CrewLog.create(
                _KIND,
                session_id,
                owner=owner or "default",
                agent=agent or _DEFAULT_AGENT,
                slot=slot or None,
                cwd=cwd or None,
            )
            created = True
        _remember(session_id, log)
        # The class as observed for THIS turn. The caller reads it off the live slot
        # on every turn rather than only the first, which is what lets a class the
        # session acquires LATER reach the log at all.
        observed = (memory, app, bool(channel), workspace) if memory else None
        # Latched on the FIRST attempt and read back on every later one, exactly like
        # ``owed`` below and for the same reason: the decision is derived from
        # filesystem state this job itself changes, so a retry after the header
        # landed reads ``exists`` true and ``created`` false, and an unlatched edge
        # would be dropped there -- silently, and permanently, while the entry it
        # belongs to still gets written. The latch holds the ID rather than a flag,
        # so the retry writes the edge the first attempt decided on, and an empty
        # string is a latched "no edge" that nothing downstream re-tests.
        #
        # ``created`` is part of the condition, not just the ``previous_sid``
        # comparison. A re-attach has a store already, so the unit the caller names
        # is either this same one or an unrelated one that may still be LIVE, and
        # repairing that is how a running turn gets an outcome it never had.
        superseded = announce.setdefault(
            "superseded",
            (
                previous_sid
                if (
                    created
                    and previous_sid
                    and previous_sid != session_id
                    and _candidate_is_same_slot(previous_sid, slot)
                )
                else ""
            ),
        )
        # Latched with the edge, for the same reason: a retry after the header landed
        # reads ``created`` false, and the slot carry this create owes would be lost.
        carry_owed = announce.setdefault("carry", bool(created and slot))
        # Buffered beside the id above and gated the same way, because it answers the
        # same question: what this entry says about the slot's earlier store. It is
        # only meaningful when NOTHING was named -- a named edge already says the
        # predecessor is known -- so a caller passing both leaves the id winning.
        #
        # THREE values, not two, and the third is the one that keeps this honest. A
        # caller that looked reports what it found; a caller that never looked passes
        # nothing, and this entry then says nothing either way. Collapsing the last
        # two would make the emitter state a conclusion on behalf of a caller that
        # never reached one, which is the same defect as reading an absent key as a
        # conclusion, written from the other side.
        determined = announce.setdefault(
            "previous_determined", bool(created and previous_undecided is not None)
        )
        unresolved = announce.setdefault(
            "previous_unresolved",
            bool(created and previous_undecided is True and not superseded),
        )
        if not announce.setdefault("owed", created or bool(resumed)):
            # Nothing new to say about the OPENING, which is what this entry
            # records. A class that has moved since the last statement of it is
            # something new to say about the session, and it goes out as its own
            # entry rather than as a second opening entry: the opener is read as
            # what the session was CREATED as, and a fold over the transitions
            # after it is what gives a reader the whole life.
            _note_class_change(session_id, log, observed)
            _drain_pending(session_id, log)
            return
        data: dict[str, Any] = {
            "agent": agent or _DEFAULT_AGENT,
            "slot": slot,
            "model": model,
            "cwd": cwd,
            "owner": owner or "default",
            "resumed": bool(resumed),
        }
        if model_requested:
            # Written whenever the gateway resolved one, and never conditioned on
            # ``model``. Both guards tried before this inferred the application
            # outcome from the two ids and both lost the record: suppressing on a
            # DIFFERENCE reported an honoured request as unconfirmed, because the
            # backend serves the spelling it resolved; suppressing on a KNOWN
            # ``model`` dropped the request whenever a refused pin left the session
            # on a concrete backend default rather than the auto sentinel, which is
            # ordinary operation. Recording the request outright costs one short
            # string and cannot lose the requested/served pair. The entry states two
            # facts and infers nothing: what the gateway asked for, and what serves.
            data["model_requested"] = model_requested
        if session_key:
            # The spelling a ledger caller in this unit is keyed by, for the slot carry
            # to join (``unit_opened_session_key``). Absent means not stated.
            data["session_key"] = session_key
        if minted is True:
            data["minted"] = True
        if superseded:
            # No ``slot`` inside: it is the slot in ``data.slot``, and repeating it
            # would invite a reader to trust a second copy of one fact.
            data["previous"] = {"sid": superseded}
        elif unresolved:
            # A predecessor EXISTS and could not be named. Recorded BESIDE the
            # citation rather than as an empty one, because ``previous.sid`` is
            # required and a citation naming nothing would be a weaker promise for
            # every reader of it. This is a third thing from the two a reader already
            # tells apart: a named edge, and neither key, which means this log starts
            # the slot's chain. Without it this log would read as that chain start,
            # and a fold ranking the slot's logs would pass over it and elect the log
            # before it -- the citation this read refused to guess, written anyway by
            # another route and frozen into an append-only entry.
            data["previous_undecided"] = True
        elif created and determined and not previous_sid:
            # The caller LOOKED and there is no predecessor: this is the slot's first
            # store. Stated rather than left to the absence of the other two keys,
            # because a store written before any of these keys existed also has none of
            # them -- and ITS omission may equally be a predecessor the gateway of the
            # day failed to name. Only a store that says this may be passed over when a
            # later reader ranks the slot's stores. A named predecessor that was
            # REJECTED for belonging to another slot says nothing either way, so it
            # falls through to writing no key at all.
            #
            # ``determined`` is what makes the claim answerable for, and it is not a
            # formality: a caller that hands over an id it read from one source and
            # never established whether a predecessor exists would otherwise have this
            # entry declare, in an append-only record, that the slot has none. An empty
            # id from such a caller means "I have nothing to give you", which is the
            # unexplained silence this key exists to be distinguished FROM.
            data["previous_none"] = True
        if parent_slot:
            # Written only when there IS a creator, and ``sid`` only when the
            # creator still had a live handle: an empty string in either place
            # would read as a creator with an empty name.
            parent: dict[str, str] = {"slot": parent_slot}
            if parent_sid:
                parent["sid"] = parent_sid
            data["parent"] = parent
        if isinstance(depth, int) and not isinstance(depth, bool) and depth >= 0:
            # Written only for a reading the caller actually made. ``None`` is the
            # ordinary absence and costs nothing to check; the type and sign checks
            # cover a caller handing over something that is not a depth at all --
            # a bool, which is an int in Python and would land as 0 or 1, or a
            # negative, which no walk of a tree can produce. Each of those would be
            # a number in an append-only entry that no later read can correct, and
            # the alternative to refusing them here is a counting reader learning to
            # distrust the field. A depth that cannot be stated is simply absent,
            # which every reader of this field already has to handle.
            data["depth"] = depth
        if memory:
            # The class of session this log belongs to, as facts. Written only when
            # the caller supplied ``memory``, which every live slot has: that makes
            # one member the witness that the class was recorded at all, so a reader
            # can tell "recorded, and nothing applies" from "not recorded", and an
            # object that is never empty carries that distinction without a flag
            # saying so. A caller that passes no memory mode -- a test fixture, an
            # older build's log -- records no class, and a reader that needs one
            # must refuse rather than read the absence as "nothing applies".
            #
            # These live HERE, on the opening entry, because the crew log is the
            # authoritative record of a session and the question they answer is
            # asked about sessions that have CLOSED. A gate that read them from the
            # live slot instead can answer only for a session still being served,
            # which is the one case it does not need.
            #
            # Facts, not a verdict: what owns the session, whether it keeps memory,
            # whether its conversation is published to a channel. A verdict recorded
            # here would be this build's reading of a rule that may change, and the
            # entry cannot be rewritten.
            session_class: dict[str, Any] = {"memory": memory}
            if app:
                session_class["app"] = app
            if channel:
                session_class["channel"] = True
            if workspace:
                session_class["workspace"] = workspace
            data["class"] = session_class
        log.append("session/opened", data, src=_SRC_GATEWAY)
        # DURABILITY FIRST, THEN MEMORY. The session tree is a projection folded in
        # memory and advanced here, at commit, so no reader ever has to re-derive it
        # from disk; this line is the only thing that keeps it current. It runs AFTER
        # the append, never before, so the disk can never hold an edge the memory
        # lacks -- and if it did run first, an append that then failed would leave a
        # creator edge that no log records.
        #
        # This gateway is the store's only writer (a pod or the internal gateway has
        # its own data home), which is what makes an in-process projection complete
        # rather than a guess about somebody else's writes.
        #
        # Never raises: ``record_opened`` swallows its own failures, because an append
        # that already succeeded must not be reported as failed on account of the
        # memory image of it, and a projection that missed a record self-heals through
        # the tail replay on the next cold start.
        _record_session_tree_edge(session_id, slot, log, parent_slot, superseded)
        if observed is not None:
            # This line states the class, so it is also what later turns compare
            # themselves against. Seeding it here is what stops the first warm turn
            # from restating an unchanged class as though it had moved.
            _latch_class(session_id, observed)
        # The caller's edge when this open wrote one, else the durable edge recovered
        # from this log's own opening entry on a re-attach. ONE submission site for
        # both, so the guards, the bucket and the ceiling exemption cannot differ
        # between a first pass and a recovery.
        repair_target = superseded or str(announce.get("recovered_previous") or "")
        if repair_target:
            # AFTER the append, so the repair is queued exactly once: a failed
            # ``session/opened`` is retained and this job runs again, and queueing
            # above would queue one repair per attempt.
            with _lock:
                repaired_here = not superseded and _repair_walked.get(repair_target) is True
            if repaired_here:
                # A recovery of a log THIS process already repaired successfully: no
                # repair was lost, so only the walk on from it is queued, never a rescan
                # of a closed tail, and a lost hop further back is still retried.
                _queue_predecessor_walk(repair_target, slot)
            else:
                if not superseded:
                    logger.info(
                        "session log %s: recovered the superseded crew log %s from this "
                        "log's own session/opened entry, so its tail is rechecked in case "
                        "the queued repair did not survive",
                        session_id,
                        repair_target,
                    )
                _queue_tail_repair(repair_target, slot)
        # After every opening append, retried or not: entries held while this unit had
        # no crew log go in behind its ``session/opened``.
        _drain_pending(session_id, log)
        if carry_owed and not announce.get("carry_queued"):
            # After the repair, and into the same predecessor's bucket, so the slot's
            # state is read only once that unit's last entries and its repaired tail
            # have been attempted. Marked so a retry of this job queues it once.
            announce["carry_queued"] = True
            _queue_slot_carry(session_id, slot, superseded)

    def _flag_creation_failed() -> None:
        # The creating record died with no crew log file behind it: no later append
        # for this session can land, so _handle stops treating its absence as a
        # policy no-op and later discards are COUNTED instead of silently dropped.
        with _lock:
            _creation_failed.add(session_id)

    # Imported here: the writer modules stay off the gateway boot path.
    from kiro_crew.crew_log import writer_groups
    from kiro_crew.crew_log.writer import WriteJob

    # Before the hand-over, so the writer knows this unit's slot for its first claim.
    writer_groups.note_unit_slot(session_id, slot)
    _hand_over(
        session_id,
        WriteJob.opening(_job, "opening a crew log", on_drop=_flag_creation_failed),
    )


# --------------------------------------------------------------------------- #
# The slot carry: a slot moved to a new unit, so its folds move with it
# --------------------------------------------------------------------------- #


def set_session_key_probe(probe: "Callable[[str], str | None] | None") -> None:
    """Register the process's answer to "which session-map key maps this session id".

    Called once by the gateway, which owns the session map. This module has no route to
    it and must not grow one, the reason ``set_child_liveness`` is registered from
    outside too. *probe* takes an ACP session id and returns a key that maps it, or
    ``None`` when no key does; it raises when it cannot tell.

    It is read only to WITHHOLD a ``superseded`` close (:func:`_close_superseded`), the
    read ``destroy`` makes before it claims ``destroyed``: a forged or emptied map can
    only make the gateway assert less. Unset is safe and is what tests and an embedder
    with no session map get: no slot carry runs and no unit is closed ``superseded``, so
    retention keeps every unit it kept before.
    """
    with _lock:
        _session_key_probe[:] = [] if probe is None else [probe]


def _session_key_holds(session_id: str) -> "bool | None":
    """Whether a session-map key maps *session_id*: ``None`` when nothing can say."""
    with _lock:
        probe = _session_key_probe[0] if _session_key_probe else None
    if probe is None:
        return None
    try:
        return probe(session_id) is not None
    except Exception:
        # An unreadable map is not evidence that nothing holds the id.
        return None


def _queue_slot_carry(session_id: str, slot: str, predecessor: str) -> None:
    """Start the carry of *slot*'s folds into *session_id*, a unit just created for it.

    WRITER THREAD, from the opening job. When the opening named a predecessor the start
    is queued into THAT unit's bucket, behind the tail repair queued just before it: the
    writer runs a unit's jobs in order, so its last turn's closers and its repaired tail
    have been attempted before its state is read. Without a probe nothing runs at all,
    since no unit could then be closed and a carry would buy nothing.
    """
    if not _session_key_probe:
        return
    if not predecessor:
        _start_carry_fold(session_id, slot)
        return
    from kiro_crew.crew_log.writer import WriteJob

    _hand_over(
        predecessor,
        WriteJob.follow_on(
            functools.partial(_start_carry_fold, session_id, slot),
            "waiting on a superseded crew log before carrying its slot",
        ),
    )


#: How many times one carry folds AGAIN because a unit it read gained an entry between
#: the fold's read and the write (:func:`_write_carries`). Past it the carry stands down,
#: and the slot's next new unit asks again.
_CARRY_REFOLDS = 2


#: ``slot`` -> the stamp of the newest session-tree record (``session/spawned``, ``adopted``,
#: ``released``) this process appended to one of its units. A tree record can land in a unit a
#: carry already counts as settled (closed ``superseded``), which is never re-checked, so a carry
#: reads the stamp when its fold starts and again on the writer lane before it commits, and folds
#: again when it moved. Bounded: past the cap the oldest slot is dropped and ``floor`` takes its
#: stamp, so a slot's reading never goes down and a drop reads as a move.
_TREE_GEN: "dict[str, int]" = {}
_TREE_STATE: "dict[str, int]" = {}
_TREE_GEN_MAX = 4096
_TREE_LOCK = threading.Lock()


def _note_tree_record(slot: str) -> None:
    """Stamp *slot*: a session-tree record was appended to one of its units."""
    if not slot:
        return
    with _TREE_LOCK:
        stamp = _TREE_STATE.get("seq", 0) + 1
        _TREE_STATE["seq"] = stamp
        _TREE_GEN.pop(slot, None)
        _TREE_GEN[slot] = stamp
        while len(_TREE_GEN) > _TREE_GEN_MAX:
            dropped = _TREE_GEN.pop(next(iter(_TREE_GEN)))
            _TREE_STATE["floor"] = max(_TREE_STATE.get("floor", 0), dropped)


def _tree_generation(slot: str) -> int:
    """The stamp of *slot*'s newest session-tree record; it only goes up."""
    with _TREE_LOCK:
        return max(_TREE_GEN.get(slot, 0), _TREE_STATE.get("floor", 0))


def _start_carry_fold(session_id: str, slot: str, refold: int = 0) -> None:
    """Hand the carry's fold to a background thread. Never folds on the writer.

    *refold* counts the folds this carry already threw away (:data:`_CARRY_REFOLDS`).
    """
    try:
        _submit_carry_fold(functools.partial(_fold_carry, session_id, slot, refold))
    except Exception as exc:
        # A pool shut down for exit: the slot's next new unit carries instead.
        _report("slot carry", exc, op="slot-carry")


def _submit_carry_fold(job: "Callable[[], None]") -> None:
    """Run *job* on the maintenance pool. A test replaces this to run it inline."""
    from kiro_crew.executors import maintenance_executor

    maintenance_executor().submit(job)


def _still_slots_newest(session_id: str, slot: str) -> bool:
    """Whether *session_id* is still *slot*'s newest unit by succession; False when unread.

    A slot can move twice before the first new unit's carry lands: a reset, then a model
    switch, a fallback, a compaction or a rewind. The later unit's own carry folds every
    unit before it, this one included. A carry from here would fold that later unit
    BEFORE this one, so its entries would be read twice, and would be published after it
    in the order files, so their readers would fold this older state last. So this carry
    writes nothing and closes nothing, and leaves the slot's units to the later unit's.

    False too when a read fails, which inside the carry's held listing
    (``store.held_listing``) includes a listed unit's header or opening that will not read
    again: the order would rest on it.
    """
    try:
        from kiro_crew.crew_log import projection

        newest = projection.newest_unit_in_succession(slot)
    except Exception:
        # Rendered to text, never ``exc_info``: this also runs on the writer thread, and a
        # kept traceback keeps every caller frame, a live ``CrewLog`` among them, and that
        # handle's write lease. Pinned by test_crew_log_exc_info_sites.py.
        from kiro_crew.crew_log.store import log_exception_text

        log_exception_text(
            logger, logging.DEBUG, "session log %s: no newest unit for slot %s", session_id, slot
        )
        return False
    if newest == session_id:
        return True
    logger.debug(
        "session log %s: slot %s moved on to %s, which carries the slot instead",
        session_id,
        slot,
        newest or "no unit",
    )
    return False


def _unit_tail(unit_id: str) -> "tuple[Any, ...]":
    """What *unit_id*'s crew log is on disk right now: its identity, size and mtime.

    Stat calls only (``projection_session_log._unit_log_identity``), so the writer can
    ask it of every unit a carry read. Any append moves the size, and a log removed or
    recreated under the same id moves the identity, so two equal answers mean nothing
    was written to the unit between them.
    """
    from kiro_crew.crew_log.projection_session_log import _unit_log_identity

    return _unit_log_identity(_KIND, unit_id)


def _fold_carry(session_id: str, slot: str, refold: int = 0) -> None:
    """Fold every carried fold of *slot* with *session_id* last. OFF the writer.

    The read covers every unit the slot ran under, which for a long-lived slot is most of
    its history, and on the writer it would hold this unit's appends behind it. So it
    runs here and the writer gets the result, which it continues over whatever the unit
    appended meanwhile (:func:`_write_carries`), reading only that unit's own log, and bounded by
    what it gained since the rollover. A fold whose state is still its empty
    start, and which the new unit alone leaves empty too, has nothing to carry.

    Every OTHER unit the folds read must not change before the write, because the carry
    replaces what they gave the folds and only *session_id*'s own growth is continued
    there. So an older unit with a live turn of this process, or a child this process
    dispatched from it that still pins there or whose closer is handed over and not
    landed yet, stands the carry down before anything is read: that turn or child is
    still writing it. And each unit's tail is taken BEFORE
    the read (:func:`_unit_tail`, over :func:`~kiro_crew.crew_log.projection.carried_fold_units`),
    so the writer can tell whether any of them gained an entry the read may have missed.

    A slot whose ledger join reads another conversation's units (a workflow's fallback
    tab reading its chat's) carries nothing and closes nothing
    (:func:`_joins_another_conversation`). A slot's FIRST unit has no older unit of its
    own, so it carries only the ledger, and only when the ledger's readers in it join
    units headed with a raw caller key the gateway names the slot from (an older build's
    ``cron:<id>`` units of the ``cron-<id>`` tab): that spelling carries and closes them
    under its own name, and the fold here applies those carries inside its units. The
    state lands in this unit as the slot's first carry, which replaces what that read
    folds from them, so retention may collect them (``retention_joins``). Nothing is
    closed.

    A slot whose older units hold a session-tree or creation record stands the carry
    down (:func:`_holds_tree_record`): the session tree and the ownership checks read
    those units, so none of them is closed. An older unit holding an entry no carry
    holds, a retired type's or an app's own guest entry, is kept open too
    (:func:`_uncarried_holders`); the slot's other older units close as for any slot.

    A slot that already moved past *session_id* carries nothing from here
    (:func:`_still_slots_newest`).

    The fold continues from each fold's warm cell or savepoint, else from the slot's previous
    carry, reading only the entries above their watermark (``projection.carried_fold_states``).
    A fold with none of them is folded right here, once per slot and process, within a unit budget
    and a time cap (:func:`_prime_lacking_folds`), and the carry goes on in the same job; this runs
    on the carry worker, never on a writer lane or the append path.
    A fold whose state is its empty start is named in the ``blank`` field of every entry, so a
    later carry can tell it from a fold a later build added.

    Every fact the fold rests on comes from ONE strict listing of the store, held from the
    newest check to the fold (``store.held_listing``): the slot's units, their order, each
    fold's unit list (computed once, and folded exactly as listed) and the tails. A store
    that cannot be listed whole, or a read under it that fails, stands the carry down.
    """
    entered = False
    tree_gen = _tree_generation(slot)  # before the fold reads anything
    try:
        from kiro_crew.crew_log import store

        with store.held_listing():
            entered = True
            folded = _fold_held(session_id, slot)
    except Exception as exc:
        if entered:
            _report("slot carry", exc, op="slot-carry")
            return
        from kiro_crew.crew_log.store import log_exception_text

        log_exception_text(
            logger,
            logging.DEBUG,
            "session log %s: slot %s's crew logs cannot all be read, so it is not carried",
            session_id,
            slot,
        )
        return
    if folded is None:
        return
    older, carried, tails, keep, settled, blank, extra = folded
    from kiro_crew.crew_log.writer import WriteJob

    _hand_over(
        session_id,
        WriteJob.follow_on(
            functools.partial(
                _write_carries,
                session_id,
                slot,
                older,
                carried,
                tails,
                refold,
                keep,
                settled=settled,
                blank=blank,
                tree_gen=tree_gen,
                extra=extra,
            ),
            "carrying a slot's fold state into its newest crew log",
        ),
    )


def _fold_held(session_id: str, slot: str) -> "tuple[Any, ...] | None":
    """:func:`_fold_carry`'s fold, under its held listing: what to write, or None."""
    if not _still_slots_newest(session_id, slot):
        return None
    from kiro_crew.crew_log import projection
    from kiro_crew.crew_log.store import session_units_for_slot
    from kiro_crew.session_ledger import _FOLD_NAME as ledger_fold

    tail_before = _unit_tail(session_id)  # before the fold reads the unit
    older = tuple(unit for unit in session_units_for_slot(slot) if unit != session_id)
    if _older_turn_runs(session_id, slot, older):
        return None
    if older:
        lists = projection.carried_fold_units(slot, session_id)
    elif projection.ledger_units_of_other_spellings(slot, session_id):
        lists = projection.carried_fold_units(slot, session_id, names=(ledger_fold,))
    else:
        return None
    if _joins_another_conversation(session_id, slot, lists.get(ledger_fold, ())):
        return None
    read = tuple(dict.fromkeys(u for units in lists.values() for u in units if u != session_id))
    tails = {unit: _unit_tail(unit) for unit in dict.fromkeys(older + read)}
    # After the tails, so a record landing later moves one and is answered below.
    if older and _holds_tree_record(session_id, slot, older):
        return None
    primed: "tuple[tuple[str, str, str], ...]" = ()
    try:
        states = projection.carried_fold_states(slot, session_id, tuple(lists), units=lists)
    except projection.SlotFoldNotReady as exc:
        done = exc.args[2] if len(exc.args) > 2 else {}
        states, primed = _prime_lacking_folds(session_id, slot, exc.args[1], lists, done)
        if states is None:
            return None
    if states is None:
        logger.debug(
            "session log %s: a fold of slot %s does not read its newest crew log "
            "last, so nothing is carried and no older crew log is closed",
            session_id,
            slot,
        )
        return None
    blank = projection.fold_slot_checkpoints(tuple(states), (), slot=slot)
    alone = projection.fold_slot_checkpoints(tuple(states), (session_id,), slot=slot)
    carried = {
        name: checkpoint
        for name, checkpoint in states.items()
        if checkpoint.state != blank[name].state or alone[name].state != blank[name].state
    }
    quiet = {name: (states[name], blank[name].state) for name in states if name not in carried}
    # Only now, when the carry will be written: nothing above has read a close.
    settled, retry, cap, deferred, terminal = _settled_units(session_id, slot, older)
    # A settled unit is never closed again, so whether it holds an uncarried entry decides nothing.
    keep, unread = _uncarried_holders(
        tuple(unit for unit in older if unit not in settled and unit not in terminal)
    )
    lowest = min(
        (cp.last_seq for cp in (*carried.values(), *(cp for cp, _empty in quiet.values()))),
        default=0,
    )
    extra = {
        "tail": tail_before,
        "primed": primed,
        # A unit that could not be read is kept open AND asked again: the watermark does not pass it.
        "retry": [*retry, *unread],
        "watermark": _durable_previous(session_id),
        "watermark_cap": cap,
        # A deferred unit is not closed, but one the fold read is still tail-checked: an entry it
        # gains before the write would be replaced by this carry.
        "recheck": deferred & set(read),
        # Where the writer's catch-up starts reading the new unit, found here, off the writer.
        "resume": _resume_point(session_id, lowest),
    }
    keep = keep | terminal
    return older, carried, tails, keep, settled, quiet, extra


def _resume_point(unit_id: str, seq: int) -> "Any":
    """A resume point at *unit_id*'s entry *seq*, for the writer's catch-up read; ``None`` if none.

    Read here, off the writer, so the writer's read of what the unit gained since the fold opens
    the file at that entry instead of decoding every record below it
    (``CrewLog.iter_from(resume=...)``, which ignores a point it cannot confirm).
    """
    if seq < 1:
        return None
    from kiro_crew.crew_log.projection_session_log import open_session_log
    from kiro_crew.crew_log.store_results import ReadCursor

    try:
        log = open_session_log(unit_id)
        if log is None:
            return None
        cursor = ReadCursor()
        # The first entry at or after *seq* is all this needs. shortcut: reaching it decodes the
        # records below it; store the point with the carry when a busy unit makes that matter.
        for _entry in log.iter_from(seq, known=None, cursor=cursor):
            break
        point = cursor.at
        return point if point is not None and point.seq <= seq else None
    except Exception:
        return None


def _older_turn_runs(session_id: str, slot: str, older: "tuple[str, ...]") -> bool:
    """Whether one of *older* can still be written by this process, said in the log if so.

    A child this process dispatched from an older unit writes its closers into that unit:
    :func:`~kiro_crew.crew_log.emit_runtime.child_pinned_to` covers it while its pin
    holds and, once the closer is handed to the writer, until that closer lands or is
    dropped. A live turn or such a child stands the carry down; an unrelated job the
    writer owes the unit, such as the predecessor walk's next hop, does not.
    """
    running = [unit for unit in older if live_turn(unit) or child_pinned_to(unit)]
    if running:
        logger.info(
            "session log %s: not carrying slot %s yet -- %s still runs a turn or a child "
            "of one here",
            session_id,
            slot,
            running[0],
        )
    return bool(running)


def _joins_another_conversation(session_id: str, slot: str, joined: "tuple[str, ...]") -> bool:
    """Whether *joined*, *slot*'s ledger join into *session_id*, reads another conversation's units.

    *joined* is the exact list the carry folds the ledger over
    (:func:`~kiro_crew.crew_log.projection.carried_fold_units`), so the carry stands down
    on the units it would fold, never on a second listing of them. Such a slot (a
    workflow's fallback tab, whose turns run under its chat's session key) carries
    nothing and closes nothing, as when the join lists no unit at all: a carry folded
    over that conversation's units would hold its records past its permanent delete,
    which takes that conversation's units and none of this slot's. Its ledger read
    applies that conversation's own carry inside its units instead
    (``projection_slot_memo._leading_run``). A raw caller key the gateway names *slot*
    from is the slot's own conversation, whose units the carry folds
    (:func:`~kiro_crew.session_ledger.other_conversations_units`).
    """
    from kiro_crew import session_ledger

    others = session_ledger.other_conversations_units(slot, joined)
    if others:
        logger.debug(
            "session log %s: slot %s's ledger reads another conversation's crew log %s, "
            "so nothing is carried and no older crew log is closed",
            session_id,
            slot,
            others[0],
        )
    return bool(others)


#: The session-tree and creation records a slot's older unit may hold beside its
#: opening: a creator's ``session/spawned``, and a tree decision about the slot.
_TREE_RECORD_TYPES = frozenset({"session/spawned", "session/adopted", "session/released"})


def _holds_tree_record(session_id: str, slot: str, older: "tuple[str, ...]") -> bool:
    """Whether one of *older* holds a session-tree or creation record, said in the log if so.

    A ``session/opened`` naming a parent slot on the unit's head (the slot was created by
    another), a ``session/spawned`` (it created one), or a ``session/adopted`` or
    ``session/released`` (a tree decision about it): the session tree, the
    created-session roster and the ownership checks read each from the unit that holds
    it, so a slot holding one keeps every older unit, as before the carry existed. The
    openings are read first, then the whole of each unit (every segment), newest older
    unit first, stopping at the first record that qualifies as the tree reads it. A unit
    that cannot be read answers True: nothing about it is proven.
    """
    from kiro_crew.crew_log import projection
    from kiro_crew.crew_log.schema import KIND_SESSION
    from kiro_crew.crew_log.session_tree import edge_record, spawned_record
    from kiro_crew.crew_log.store import first_entry_of_types, unit_dir_for, unit_opened_parent

    listed = projection.units_in_succession(slot)
    ordered = tuple(unit for unit in older if unit not in listed) + tuple(
        unit for unit in listed if unit in older
    )
    newest_first = ordered[::-1]
    # ``None`` (unread) or a parent slot: either keeps the slot's units.
    found = next((u for u in newest_first if unit_opened_parent(KIND_SESSION, u) != ""), "")
    if not found:
        for unit in newest_first:
            directory = unit_dir_for(KIND_SESSION, unit)

            def _qualifies(entry: "Entry", unit: str = unit) -> bool:
                if entry.type == "session/spawned":
                    return spawned_record(slot, unit, entry) is not None
                return edge_record(slot, unit, entry) is not None

            try:
                if directory is None or first_entry_of_types(
                    directory, _TREE_RECORD_TYPES, _qualifies
                ):
                    found = unit
            except (OSError, ValueError):
                found = unit
            if found:
                break
    if found:
        logger.info(
            "session log %s: not carrying slot %s -- crew log %s holds a session-tree or "
            "creation record, or could not be read, so its older crew logs are kept",
            session_id,
            slot,
            found,
        )
    return bool(found)


def _uncarried_holders(older: "tuple[str, ...]") -> "tuple[frozenset[str], tuple[str, ...]]":
    """``(kept, unread)``: the units of *older* kept open, and those of them that could not be read.

    No fold carries a retired type's entry (``entry_types.RETIRED_SESSION_ENTRY_TYPES``),
    which a log an earlier build wrote still holds and the legacy read hands back to the
    app that owned it, nor an app's own guest entry, which no fold interprets and the app
    reads back over every unit of its slot (``apps/chat_slot_crew_log.py``). So such an
    entry has no other record and its unit
    is not closed ``superseded`` (``store.first_entry_of_types`` over
    ``store.uncarried_entry_types``). A unit that cannot be read is kept too, and named in
    *unread* so the carry asks again rather than passing it for good. A unit with no
    directory holds nothing to keep.
    """
    from kiro_crew.crew_log.schema import KIND_SESSION
    from kiro_crew.crew_log.store import first_entry_of_types, uncarried_entry_types, unit_dir_for

    types = uncarried_entry_types()
    kept = set()
    unread: list[str] = []
    for unit in older:
        directory = unit_dir_for(KIND_SESSION, unit)
        if directory is None:
            continue
        try:
            if first_entry_of_types(directory, types) is not None:
                kept.add(unit)
        except (OSError, ValueError):
            kept.add(unit)
            unread.append(unit)
    return frozenset(kept), tuple(unread)


def _settled_units(
    session_id: str, slot: str, older: "tuple[str, ...]"
) -> "tuple[frozenset[str], list[str], str, frozenset[str], frozenset[str]]":
    """``(settled, retry, cap, deferred, terminal)``: what a carry does with each unit of *older*.

    Only the units after the previous carry's watermark are looked at, at most
    :data:`_EXAMINED_MAX` of them, oldest first, beside the ones its ``previous`` links reach back
    to that carry (at most 32) and the few it could not close or read (``open_units``). Behind the
    watermark every unit was dealt with once, closed or left open for an entry no carry holds, and
    is not read again. With no watermark in reach (a carry written before it, or a watermark unit
    retention removed) every older unit counts as after it, so a slot that retains thousands is
    worked through one batch per carry, and only when the carry will be written. The units past
    the batch are *deferred*: their close is not read and they are not closed this time.
    *settled* are the units neither closed nor tail-checked: a ``superseded`` close was read, the
    watermark covers it, or it is deferred (the writer still tail-checks a deferred unit the fold
    read, :func:`_fold_held`). *retry* are the examined units whose close could not be read;
    *cap* is the batch's newest unit when units were deferred (the watermark this carry writes goes
    no further), else ``""``. *terminal* are examined units closed ``destroyed``: never closed
    again nor retried, but not settled either, since that close does not say a carry holds them.

    The previous carry's group is found where its successor's close says it landed
    (``carried_at``), so a group written after a long run of records is still found.
    """
    from kiro_crew.crew_log import projection
    from kiro_crew.crew_log.entry_types import SUPERSEDED_CLOSE_REASON
    from kiro_crew.crew_log.schema import KIND_SESSION
    from kiro_crew.crew_log.store import _newest_close, unit_dir_for

    chain: list[str] = []
    group = None
    cursor = _durable_previous(session_id)
    for _ in range(projection.CARRY_BASE_PROBES):
        if not cursor:
            break
        chain.append(cursor)
        before = _durable_previous(cursor)
        at = projection._carried_at((before, cursor), 1) if before else 0
        group = projection._carry_group(cursor, slot, at)
        if group is not None:
            break
        cursor = before
    mark = group[4] if group is not None else None
    # Every unit after the watermark (older is in succession order), or every older unit with no
    # watermark in reach, and what that carry left pending: a close it queued and a process
    # declined or lost is asked again here.
    after = older[older.index(mark) + 1 :] if mark is not None and mark in older else older
    # Only the oldest batch of them: the rest are left as they are, neither read nor closed, and
    # the watermark this carry writes stops at the batch's newest, so the next carry takes the next.
    cap = after[_EXAMINED_MAX - 1] if len(after) > _EXAMINED_MAX else ""
    examined = {*chain, *after[:_EXAMINED_MAX], *((group[3] or ()) if group else ())} & set(older)
    behind = set(older[: older.index(mark) + 1]) if mark is not None and mark in older else set()
    deferred = {unit for unit in older if unit not in examined and unit not in behind}
    settled = {unit for unit in older if unit not in examined}
    retry: list[str] = []
    terminal: set[str] = set()
    for unit in sorted(examined):
        try:
            directory = unit_dir_for(KIND_SESSION, unit)
            closed = None if directory is None else _newest_close(directory)
        except OSError:
            retry.append(unit)
            continue
        reason = closed.data.get("reason") if closed is not None else None
        if reason == SUPERSEDED_CLOSE_REASON:
            settled.add(unit)
        elif reason == _DESTROYED_CLOSE_REASON:
            terminal.add(unit)
    return frozenset(settled), retry, cap, frozenset(deferred), frozenset(terminal)


#: ``(data home, slot, fold)`` cells a prime ran for and the carry still found no state, so a later
#: rollover does not ask again. Bounded: past the cap the oldest is forgotten, and that slot may be
#: primed once more. Not stored on disk, so a restart forgets it too.
_PRIME_DECLINED: "dict[tuple[str, str, str], None]" = {}
_PRIME_DECLINED_MAX = 1024
#: Most crew logs one carry names to try again (``open_units``).
_OPEN_UNITS_MAX = 32
#: Most units after the watermark one carry reads the close of (:func:`_settled_units`).
_EXAMINED_MAX = 32
#: A unit closed for this reason is gone for good: no carry closes it again or asks again.
_DESTROYED_CLOSE_REASON = "destroyed"
#: Longest the folds of one prime may keep going; checked between folds.
_CARRY_PRIME_SECONDS = 60.0


def _carry_prime_unit_budget() -> int:
    """``session.crew_log_carry_prime_max_units``: the most units one carry prime may span."""
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        # The gateway's applied config is a plain attribute read; the disk read is for a
        # process with no config watcher (the CLI, a test).
        return int(
            (live.snapshot() or KiroCrewConfig.load()).session.crew_log_carry_prime_max_units
        )
    except Exception:
        return 0


def _decline_primes(cells: "Iterable[tuple[str, str, str]]") -> None:
    """Remember *cells* as primed without giving a carry a state, within :data:`_PRIME_DECLINED_MAX`."""
    _PRIME_DECLINED.update(dict.fromkeys(cells))
    while len(_PRIME_DECLINED) > _PRIME_DECLINED_MAX:
        _PRIME_DECLINED.pop(next(iter(_PRIME_DECLINED)), None)


def _prime_lacking_folds(
    session_id: str,
    slot: str,
    names: "tuple[str, ...]",
    lists: "dict[str, tuple[str, ...]]",
    done: "dict[str, Checkpoint] | None" = None,
) -> "tuple[dict[str, Checkpoint] | None, tuple[tuple[str, str, str], ...]]":
    """Fold *names*, which have no warm cell, savepoint or previous carry, and read the states again.

    Only those folds, over the exact lists the carry asked for, so the cells it leaves are the
    ones the second read finds. *done* are the folds the first read already finished
    (``SlotFoldNotReady.args[2]``): they are used as they are and not read again. It is the one read from the first record the carry makes, once per
    slot and process: the carry written next holds the state, and later carries continue from it.
    A slot over ``session.crew_log_carry_prime_max_units``, a fold a prime already tried without
    giving the carry a state, and folds past the time cap are logged and left; the older units
    stay open until a later unit finds state. ``(states, primed)``: the states read again, ``None``
    when the carry has to stand down, and the cells of the folds that primed without raising.
    """
    from kiro_crew.config import paths
    from kiro_crew.crew_log import projection
    from kiro_crew.crew_log.store import log_exception_text

    home = str(paths.data_home())
    cells = [(home, slot, name) for name in names]
    units = max((len(lists[name]) for name in names), default=0)
    budget = _carry_prime_unit_budget()
    if any(cell in _PRIME_DECLINED for cell in cells):
        why = "they were already primed in this process"
    elif units > budget:
        why = f"{units} units are past the {budget}-unit prime budget"
    else:
        why = ""
    logger.info(
        "session log %s: slot %s's %s have no warm cell, savepoint or previous carry, %s",
        session_id,
        slot,
        ", ".join(names),
        f"so they are not carried: {why}" if why else "so they are primed once",
    )
    if why:
        return None, ()
    started = time.monotonic()
    tried = []
    primed = []
    results: dict[str, Checkpoint] = {}
    for name in names:
        if time.monotonic() - started >= _CARRY_PRIME_SECONDS:
            logger.warning(
                "session log %s: prime of slot %s ran past its time cap", session_id, slot
            )
            break
        tried.append((home, slot, name))
        try:
            results[name] = projection.fold_slot_warm(name, lists[name], slot=slot)
            primed.append(tried[-1])
        except Exception:
            log_exception_text(logger, logging.DEBUG, "slot %s: could not prime %s", slot, name)
    try:
        # What the prime returned is used as it is: the warm cache may have dropped a state over
        # its ceiling, and the carry does not need a cache hit for what it just computed.
        finished = {**(done or {}), **results}
        rest = tuple(name for name in lists if name not in finished)
        states = projection.carried_fold_states(slot, session_id, rest, units=lists) if rest else {}
        return (None if states is None else {**states, **finished}), tuple(primed)
    except projection.SlotFoldNotReady as exc:
        # Tried AND still missing: a fold the prime finished, or never reached, is not declined.
        _decline_primes(cell for cell in tried if cell[2] in exc.args[1])
        return None, ()


def _write_carries(
    session_id: str,
    slot: str,
    older: "tuple[str, ...]",
    carried: "dict[str, Checkpoint]",
    tails: "dict[str, tuple[Any, ...]]",
    refold: int = 0,
    keep: "frozenset[str]" = frozenset(),
    *,
    settled: "frozenset[str]" = frozenset(),
    blank: "dict[str, tuple[Checkpoint, dict[str, Any]]] | None" = None,
    requeued: bool = False,
    tree_gen: "int | None" = None,
    extra: "dict[str, Any] | None" = None,
) -> None:
    """Append *carried* into *session_id*, then queue each older unit's close. WRITER THREAD.

    In *session_id*'s own bucket, so nothing else appends to it while this runs: each
    state is continued over the entries the unit gained since the fold read it, and the
    carry lands exactly where that state stands. ONE group commit for every fold, so a
    reader sees all of them or none. A state too large for one entry carries nothing at
    all and closes nothing: the units it would replace are still the only record of it.
    The units of *keep* hold an entry no carry holds, so they are not closed
    (:func:`_uncarried_holders`).

    An older unit with a live turn of this process, or a child of it still pinned there or
    whose closer is still owed there, stands the whole carry down, because a carry
    replaces what the folds read from it and that turn or child is still writing. A
    refusal from the store carries nothing too, and is reported here rather than handed
    to the writer, which would count this job's own entries as a loss of the session's.

    Every other unit the fold read is asked again too: *tails* holds each one's tail from
    before the read (:func:`_unit_tail`). One that moved since gained an entry the read
    may have missed -- a turn that started and ended in between, a late closer, a record
    -- and a carry of the state read before it would replace that entry and let its
    unit's close hand it to retention. So the carry is folded again from the start,
    :data:`_CARRY_REFOLDS` times at most, and past that stands down. The slot's own units
    are written on this job's lane alone (``writer_groups`` holds one slot's units to one
    lane), so none of them gains an entry between this check and the append. The other
    units it read are headed with a raw caller key the slot is named from, which only the
    ledger reads, and a ledger write into one is decided on this lane too
    (``late_writes._joining_slot``): none lands in that gap, a later one goes to the carrier.

    Units already closed ``superseded`` (*settled*, :func:`_settled_units`) are neither
    checked for a moved tail nor handed a close job (a tree record appended to one meanwhile
    is found by *tree_gen*, :func:`_note_tree_record`, and the carry folds again): a writer's lane spends this job's time
    on the units a carry still has something to do for, not on every unit the slot retains.

    The slot is asked again here whether *session_id* is still its newest unit, because
    the fold ran off the writer and the slot may have opened a later unit meanwhile. The
    same one lane means a later unit's opening does not run between this answer and the
    append.

    A unit the fold read that a permanent delete excluded (``deleted-units``) stands the
    carry down too, as does a list that will not read: a carry of it would serve a deleted
    conversation's state to whoever holds the slot key next, or to the slot whose ledger
    joins that conversation's spelling (:func:`_deleted_since_the_fold`).

    That one lane is asked of the writer's hold before anything else
    (``writer_groups.held_on_slot_lane``). The fold ran off the writer, and meanwhile
    *session_id*'s slot key can go: its session closes (``_forget_session``) or the
    bounded map evicts it. Once its queue drains the writer forgets the key it froze, so
    this job is claimed alone, beside a job of an older unit of the slot, which could append
    between the tail check and the append and be replaced by the carry. So the key is noted
    again and the job queued again (*requeued*), where it was in its bucket
    (``CrewLogWriter._run_continuing``), claimed on the slot's lane, where it asks again. A key that will not take, or a requeued job still claimed alone, stands
    the carry down: nothing is written and nothing is closed.

    These checks read the store once, under one strict listing (``store.held_listing``);
    any failure among them, a tail that will not stat included, stands the carry down or
    folds it again. The append, its notes and the closes run after that listing is let go.
    """
    from kiro_crew.crew_log import writer_groups
    from kiro_crew.crew_log.writer import WriteJob

    if not writer_groups.held_on_slot_lane(session_id, slot):
        writer_groups.note_unit_slot(session_id, slot)
        if requeued or writer_groups.slot_of(session_id) != slot:
            logger.info(
                "session log %s: not carrying slot %s -- the writer cannot hold it to "
                "the slot's lane",
                session_id,
                slot,
            )
            return
        _hand_over(
            session_id,
            WriteJob.follow_on(
                functools.partial(
                    _write_carries,
                    session_id,
                    slot,
                    older,
                    carried,
                    tails,
                    refold,
                    keep,
                    settled=settled,
                    blank=blank,
                    requeued=True,
                    tree_gen=tree_gen,
                    extra=extra,
                ),
                "carrying a slot's fold state into its newest crew log",
            ),
        )
        return
    try:
        from kiro_crew.crew_log import store

        with store.held_listing() as listing:
            if _older_turn_runs(session_id, slot, older):
                return
            if not _candidate_is_same_slot(session_id, slot):
                return
            if not _still_slots_newest(session_id, slot):
                return
            if _deleted_since_the_fold(slot, tails, listing):
                return
            recheck = (extra or {}).get("recheck", frozenset())
            moved = [
                unit
                for unit, tail in tails.items()
                if (unit not in settled or unit in recheck) and _tail_moved(unit, tail)
            ]
            # A settled unit is not re-checked, so a tree record appended to one since the fold
            # started is found by the slot's stamp instead.
            tree_moved = tree_gen is not None and _tree_generation(slot) != tree_gen
    except Exception:
        from kiro_crew.crew_log.store import log_exception_text

        log_exception_text(
            logger,
            logging.DEBUG,
            "session log %s: slot %s's crew logs cannot all be read, so it is not carried",
            session_id,
            slot,
        )
        return
    if moved or tree_moved:
        what = moved[0] if moved else "a session-tree record"

        if refold < _CARRY_REFOLDS:
            logger.debug(
                "session log %s: %s changed while slot %s's carry folded, so it folds again",
                session_id,
                what,
                slot,
            )
            _start_carry_fold(session_id, slot, refold + 1)
            return
        logger.info(
            "session log %s: not carrying slot %s -- %s kept changing while it folded",
            session_id,
            slot,
            what,
        )
        return
    from kiro_crew.crew_log import projection

    try:
        log = _handle(session_id)
        if log is None:
            return
        items: list[dict[str, Any]] = []
        # Every unit this carry queues a close for stays pending in the entry until a later carry
        # has seen its durable ``superseded`` close; the watermark does not pass what does not fit.
        waiting = {
            *((extra or {}).get("retry", ())),
            *(unit for unit in older if unit not in keep and unit not in settled),
        }
        pending = [unit for unit in older if unit in waiting]
        watermark = (extra or {}).get("watermark", "")
        # The units past the batch :func:`_settled_units` examined were not looked at.
        cap = (extra or {}).get("watermark_cap", "")
        if cap in older and (watermark not in older or older.index(cap) < older.index(watermark)):
            watermark = cap
        if len(pending) > _OPEN_UNITS_MAX:
            pending = pending[:_OPEN_UNITS_MAX]
            if watermark not in older or older.index(pending[-1]) < older.index(watermark):
                watermark = pending[-1]
        # What the NEW unit gained since the fold read it (its first turn lands right after the
        # rollover), read here but bounded by that: nothing when its tail is where it was before the
        # fold, else one walk from the lowest checkpoint. Each lagging fold is advanced once, over
        # the entries above its own checkpoint, so its state is copied once, not once per entry.
        current = {
            **carried,
            **{name: checkpoint for name, (checkpoint, _empty) in (blank or {}).items()},
        }
        lowest = min((cp.last_seq for cp in current.values()), default=0)
        tail = (extra or {}).get("tail")
        if tail is None or _tail_moved(session_id, tail):
            # Opened at the point the fold found (:func:`_resume_point`), so only what the unit
            # gained is decoded; a point the store cannot confirm reads from the top instead.
            resume = (extra or {}).get("resume")
            gained = list(log.iter_from(lowest + 1, known=projection.KNOWN_TYPES, resume=resume))
            for name, checkpoint in current.items():
                above = [entry for entry in gained if entry.seq > checkpoint.last_seq]
                if above:
                    current[name] = projection.advance(checkpoint, above, slot=slot)
        grown_all = {name: current[name] for name in sorted(carried)}
        still_blank: list[str] = []
        for name, (_checkpoint, empty) in sorted((blank or {}).items()):
            # An entry the unit gained since the fold read it may have moved a fold off its
            # empty start: that fold is carried, not named blank.
            if current[name].state == empty:
                still_blank.append(name)
            else:
                grown_all[name] = current[name]
        for name in sorted(grown_all):
            grown = grown_all[name]
            data = {
                "fold": name,
                "slot": slot,
                "version": projection.fold_state_version(name),
                **projection.carry_state_fields(name, grown.state),
                "blank": still_blank,
                "open_units": pending,
                "watermark": watermark,
            }
            if not _entry_line_fits("session/carried", data, src=_SRC_GATEWAY):
                logger.info(
                    "session log %s: slot %s's %s state is too large for one entry, so "
                    "nothing is carried and its older crew logs are kept",
                    session_id,
                    slot,
                    name,
                )
                # What primed for this carry is not primed again at the next rollover.
                _decline_primes((extra or {}).get("primed", ()))
                return
            items.append({"type": "session/carried", "data": data, "ignorable": False})
        entries = log.append_many(items, src=_SRC_GATEWAY) if items else []
        del log
    except _crew_log().CrewLogError as exc:
        _report("slot carry", exc, op="slot-carry")
        return
    for entry, item in zip(entries, items):
        _note_eager(entry, "session/carried", session_id, item["data"])
    # On this lane, before the order is published: a ledger, work-board, relay, panel or
    # dashboard job that runs on it after this files its entry under this unit
    # (``late_writes.hand_to_carrier``), and publishes its order after this one.
    from kiro_crew.crew_log import late_writes

    if items:
        # Only what a persisted group carries or names blank: a restart finds the same carrier.
        late_writes.note_carried(slot, session_id, (*grown_all, *still_blank))
        _note_carried_order(slot, session_id, frozenset(grown_all))
    for unit_id in older:
        if unit_id in keep or unit_id in settled:
            continue
        _hand_over(
            unit_id,
            WriteJob.follow_on(
                functools.partial(
                    _close_superseded,
                    unit_id,
                    slot,
                    session_id,
                    tails[unit_id],
                    int(entries[0].seq) if entries else 0,
                ),
                "closing a crew log its slot moved past",
            ),
        )


def _deleted_since_the_fold(
    slot: str, tails: "dict[str, tuple[Any, ...]]", listing: "dict[str, tuple[str, ...]]"
) -> bool:
    """Whether a permanent delete excluded a unit the carry's fold read, since it read it.

    The fold leaves out every unit already excluded (``session_ledger._joined_units``), so
    one found here was excluded between the fold and this check. A delete excludes a unit under the slot
    its header names, which for a unit of a spelling the ledger joins is that spelling,
    not *slot*: so every spelling *listing* files one of *tails* under is asked, *slot*
    included. RAISES when a list will not read, which stands the carry down.
    """
    from kiro_crew.session_ledger import _excluded_units

    read = set(tails)
    spellings = {slot, *(spelling for spelling, units in listing.items() if read & set(units))}
    return any(_excluded_units(spelling) & read for spelling in sorted(spellings))


def _tail_moved(unit_id: str, tail: "tuple[Any, ...]") -> bool:
    """Whether *unit_id*'s tail differs from *tail*; a tail that will not stat has moved."""
    now = _unit_tail(unit_id)
    return now[1] is None or now != tail


def _note_carried_order(slot: str, session_id: str, names: "frozenset[str]") -> None:
    """Publish *session_id* as the unit that recorded last, for each fold that orders by it.

    A carry IS that fold's newest record, so the file records it as one, and a unit that
    records after it follows it there. The folds that order units by a recorded-order
    file place a unit the file does not name by succession, after the recorded units
    before it (``session_ledger_control._succession_placed_units``), so an unpublished
    carry still folds after the units it holds; this keeps the file's own account of the
    order whole. The work board and the work tree read one file, the work order, so a carry of
    either publishes it.
    """
    from kiro_crew import session_ledger
    from kiro_crew.crew_log.entry_types import PANEL_FOLD_NAME
    from kiro_crew.crew_log.projection_catalogue import WORKTREE_FOLD_NAME

    if session_ledger._FOLD_NAME in names:
        session_ledger.note_ledger_unit_recorded(slot, session_id)
    if "work" in names or WORKTREE_FOLD_NAME in names:
        session_ledger.note_work_unit_recorded(slot, session_id, canonical=slot)
    if PANEL_FOLD_NAME in names:
        session_ledger.note_panel_unit_recorded(slot, session_id)


def _close_superseded(
    unit_id: str, slot: str, successor: str, tail: "tuple[Any, ...]", carried_at: int = 0
) -> None:
    """Close *unit_id* as superseded by *successor*, unless something still holds it.

    WRITER THREAD, in *unit_id*'s own bucket, queued only once *successor* carries the
    slot's state. Each of these keeps the unit open, and the next unit the slot opens
    asks again: a live turn of this process for it, a child this process dispatched from
    it that is still pinned there or whose closer is handed over and not landed yet, an
    entry it gained after the carry read it (its tail differs from *tail*, the one
    :func:`_write_carries` checked: a job already queued in this bucket ran first, or will
    not stat, which proves nothing), a
    header that does not name *slot*, a session-map key that maps its id or a map that
    cannot be read, and a unit already closed for good. Any other job the writer still
    owes it, the predecessor walk's next hop for one, does not keep it open. The close is
    then the unit's newest lifecycle entry, which is the whole of what retention reads.
    """
    if live_turn(unit_id) or child_pinned_to(unit_id):
        return
    if _tail_moved(unit_id, tail):
        logger.debug(
            "session log %s: crew log %s gained an entry after %s carried it, so it is "
            "not closed superseded",
            slot,
            unit_id,
            successor,
        )
        return
    if not _candidate_is_same_slot(unit_id, slot):
        return
    if _session_key_holds(unit_id) is not False:
        logger.debug(
            "session log %s: crew log %s is still mapped, or the map cannot say, so it "
            "is not closed superseded",
            slot,
            unit_id,
        )
        return
    from kiro_crew.crew_log.entry_types import SUPERSEDED_CLOSE_REASON
    from kiro_crew.crew_log.store import closed_for_good, unit_dir_for

    directory = unit_dir_for(_KIND, unit_id)
    if directory is None or closed_for_good(directory):
        return
    data: dict[str, Any] = {"reason": SUPERSEDED_CLOSE_REASON, "successor": successor}
    if carried_at > 0:
        data["carried_at"] = carried_at
    try:
        log = _handle(unit_id)
        if log is None:
            return
        entry = log.append("session/closed", data, src=_SRC_GATEWAY)
        del log
    except _crew_log().CrewLogError as exc:
        # The unit keeps its old state and the slot's next unit asks again; reported
        # here so the writer does not count this job as a loss of the unit's entries.
        _report("superseded close", exc, op="slot-carry")
        return
    _note_eager(entry, "session/closed", unit_id, data)
    # Nothing writes this unit again, and its cached handle holds the lease retention
    # needs SOLE, so it goes the way a closed session's state goes.
    _forget_session(unit_id)
