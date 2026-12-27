"""Folding one session's crew log on the projection kernel: the panel bundle
(:class:`SessionProjections`), the cold fold and its savepoint resume
(:func:`fold_session`), and the kernel units that drive the session folds.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew.crew_log.prefix_extent import PrefixExtent, extent_at, extent_holds
from kiro_crew.crew_log.projection_catalogue import (
    KNOWN_TYPES,
    PROJECTION_NAMES,
    Projection,
    _Fold,
    logger,
)
from kiro_crew.crew_log.projection_kernel import Checkpoint, initial, projection_of, require_name
from kiro_crew.crew_log.projection_registry import _FOLDS
from kiro_crew.crew_log.projection_session_log import (
    _log_identity,
    fresh_log_identity,
    log_origin,
    open_session_log,
)
from kiro_crew.crew_log.schema import Entry
from kiro_crew.crew_log.store import (
    ConsumedSpan,
    CrewLog,
    ReadCursor,
    ResumePoint,
    log_exception_text,
    resolved_home_for_pass,
)
from kiro_crew.projection import ProjectionRegistry, Savepoint, attribute_seq

if TYPE_CHECKING:
    # Type-only: the savepoint module imports the fold surface, so a runtime
    # import here would close the cycle its function-local imports avoid.
    from kiro_crew.crew_log.checkpoint import CutWitness, DiskResume, PrefixWitness


# --------------------------------------------------------------------------- #
# Reading a session's log
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SessionProjections:
    """Every projection for one session, all folded through the same seq.

    One pass over the file serves every requested fold, which is what makes pushing the whole
    side panel on each growth cost one read rather than one per fold.
    """

    session_id: str
    last_seq: int
    checkpoints: Mapping[str, Checkpoint] = field(default_factory=dict)
    #: The crew log file's creation identity when these checkpoints were folded,
    #: so a reuse (:func:`fold_session` ``since=``) can tell that the log it folds
    #: now is the SAME file. A log removed and recreated restarts its seqs, and if
    #: it grows past the cached seq before the next fold the seq guard alone
    #: passes -- stale state would then apply to a different file's bytes. ``None``
    #: when no log existed (the empty bundle) and never matches a real file.
    origin: str | None = None
    #: The seq every checkpoint in this bundle is PERSISTED through
    #: (:mod:`kiro_crew.crew_log.checkpoint`), which is not the seq it was folded
    #: through: a savepoint is allowed to lag, because resuming from an older one
    #: replays the tail and reaches the same value. Carried on the bundle so a
    #: caller reusing it across reads decides whether a write is owed from what it
    #: already holds, instead of reading the savepoint files to find out. 0 is
    #: "nothing on disk", which is what an unpersisted bundle must claim.
    saved_seq: int = 0

    #: A size fingerprint of the WHOLE segment set, captured beside ``origin``:
    #: the byte sum across every segment the walk would read, with the segment
    #: count folded in so a segment appearing or vanishing cannot cancel against
    #: another's growth. A reusable bundle may skip walking the log only while
    #: this still matches; ``None`` keeps bundles created before this field safe
    #: by forcing one validating walk before their next O(1) poll.
    size: int | None = None

    #: The newest modification time across the same segment set as ``size``. It
    #: detects an in-place same-size rewrite that size alone cannot distinguish;
    #: ``None`` keeps older bundles safe by forcing one validating walk.
    mtime_ns: int | None = None

    #: The unit's settled cut count read BEFORE the pass that built this bundle, set only
    #: when the same count still read so after it and every earlier bundle in the chain
    #: this one continued carried it too. It is the bundle's CUSTODY of the prefix it was
    #: folded from: a cut is the only thing that changes a committed record, so a later
    #: pass that reads the same count may write a savepoint from this state without
    #: folding the prefix again. ``None`` -- a log with no counter, a count that moved, a
    #: bundle from before this field -- vouches for nothing, and a write then waits for a
    #: pass that folds the prefix itself.
    cuts: int | None = None

    #: Where the pass that built this bundle stopped reading, as a byte position, so the
    #: next incremental pass opens the file there instead of decoding every record below
    #: ``last_seq``. Re-checked by the store against the live file before every use.
    resume: "ResumePoint | None" = None

    #: :mod:`~kiro_crew.crew_log.prefix_extent` at :attr:`resume`, taken when this bundle
    #: was built. A later pass continuing this bundle uses :attr:`resume` and
    #: :attr:`cuts` only while it still holds, so a file replaced or rewritten in place
    #: under a cached bundle is walked from the top -- and its damage refused -- as before.
    extent: "PrefixExtent | None" = None

    def projection(self, name: str) -> Projection:
        """One rendered projection, or raise ``bad_data`` for an unknown name."""
        return projection_of(self.checkpoints[require_name(name)])

    def rendered(self) -> dict[str, Projection]:
        """Every projection this bundle holds, rendered."""
        return {name: projection_of(cp) for name, cp in self.checkpoints.items()}


def empty_session(session_id: str, names: Iterable[str] = PROJECTION_NAMES) -> SessionProjections:
    """A bundle at seq 0 -- what a session with no crew log folds to.

    An absent log is not an error here. A session that ran with the emitter off
    has none, and its projections are the empty ones rather than a refusal, so a
    caller can render the panel without first asking whether the file exists.
    """
    return SessionProjections(
        session_id=session_id,
        last_seq=0,
        checkpoints={name: initial(name) for name in (require_name(n) for n in names)},
    )


def fold_session(
    session_id: str,
    names: Iterable[str] = PROJECTION_NAMES,
    *,
    since: SessionProjections | None = None,
    log: CrewLog | None = None,
) -> SessionProjections:
    """Every named projection for *session_id*, folded in one pass.

    *since* is a bundle from an earlier call and turns this into an incremental
    read: only the entries after its seq are consumed. It is discarded and the
    fold starts over in the cases where continuing would be wrong -- the log
    is now SHORTER than the bundle (the unit was removed and recreated, so its
    seqs start again and the bundle describes different bytes), the log was CUT
    since the bundle was folded (the slot memo's cut-count rule), or the bundle is
    missing a name this call asks for.

    *log* is an already-open handle, so a caller that has just read
    ``last_seq`` folds against the same handle rather than opening the file
    twice.

    The on-disk savepoint (:mod:`kiro_crew.crew_log.checkpoint`) is not optional
    and has no switch: with no reusable *since* the fold resumes from what is
    beside the log instead of from seq 1, and the result is written back once it
    has moved far enough to earn a write. A read that DID reuse *since* serves from
    it but writes nothing, because it cannot vouch for the prefix that bundle was
    folded from -- so a hot incremental reader's savepoint is brought forward by the
    next read that folds the prefix itself rather than by every read. A flag would be
    a public surface with no production caller, and it is not needed to reach the
    from-scratch answer -- :func:`fold` and :func:`advance` ARE that answer, and a
    savepoint is never load-bearing, since every failure over there falls back to
    folding from seq 1.
    """
    wanted = tuple(require_name(name) for name in names)
    from kiro_crew.crew_log import read_budget

    # One session fold is one call to the read budget: every record it decodes counts,
    # the savepoint's prefix check included, and a cold fold has delta 0.
    with read_budget.fold_scope(session_id, "session"), resolved_home_for_pass():
        bundle, stable, handle, prefix, owes_point, span = _fold_attempt(
            session_id, wanted, since=since, log=log, resume=True
        )
        if stable:
            return _persisted(
                bundle, handle=handle, prefix=prefix, owes_point=owes_point, span=span
            )
        # The file's identity changed WHILE it was being folded: the unit was removed
        # and recreated between the identity read and the pass, so the entries just
        # consumed may belong to a different file than the state they were folded onto.
        # One more attempt, from scratch -- no cached bundle, no savepoint, and a freshly
        # opened handle, since the one this call was given does not name the file it was
        # opened on.
        bundle, stable, handle, prefix, _owes, span = _fold_attempt(
            session_id, wanted, since=None, log=None, resume=False
        )
        if stable:
            return _persisted(bundle, handle=handle, prefix=prefix, span=span)
        # Twice in a row, so the unit is being recreated faster than it can be read.
        # The value is served, because the alternative is refusing to render a session
        # that exists, but its identity is reported as UNKNOWN: that is what stops a
        # caller from reusing it and stops it from being written to disk, both of which
        # compare against this field and neither of which accepts ``None``.
        logger.debug("crew log %s changed identity twice while folding it", session_id)
        return SessionProjections(
            session_id=session_id,
            last_seq=bundle.last_seq,
            checkpoints=bundle.checkpoints,
            origin=None,
            saved_seq=0,
        )


def _note_session_fold_origin(origin: str) -> None:
    """Stamp where this session pass got its starting state, for the metrics side.

    Function-local import and swallowed failure, which is the policy
    :mod:`kiro_crew.crew_log.eager` already follows for this same package: a
    telemetry package that will not load costs a fold its metric and nothing
    else. It also keeps ``kiro_crew.metrics`` out of this family's module-scope
    imports, so the projection facade does not have to re-export a name that is
    an implementation detail of one record site.

    STAMPS, never records: the mark is turned into a point by the eager fold
    worker after the pass, outside the per-cell locks. Off that worker's thread
    the stamp itself is a no-op, so a dashboard read pays one attribute lookup.
    No ``exc_info``: this module's frames bind open ``CrewLog`` handles.
    """
    from kiro_crew.crew_log import read_budget

    read_budget.note_origin(origin)
    try:
        from kiro_crew.metrics.crew_log_health import SCOPE_SESSION, note_fold_origin

        note_fold_origin(SCOPE_SESSION, origin)
    except Exception:  # pragma: no cover - a broken install loses the metric only
        logger.debug("crew log fold origin metric unavailable")


def _fold_attempt(
    session_id: str,
    wanted: Sequence[str],
    *,
    since: SessionProjections | None,
    log: CrewLog | None,
    resume: bool,
) -> tuple[
    SessionProjections,
    bool,
    CrewLog | None,
    "CutWitness | PrefixWitness | None",
    bool,
    "ConsumedSpan | None",
]:
    """One pass for :func:`fold_session`.

    ``(bundle, the file held still, handle, witness, a tail position is owed)``. The last
    is :attr:`~kiro_crew.crew_log.checkpoint.DiskResume.owes_point`, for :func:`_persisted`.

    The middle element is what makes the pass checkable. ``iter_from`` opens the
    log by NAME, so a unit removed and recreated mid-pass hands this function a
    different file's entries while it holds the first file's state -- and the seq
    numbers do not say so, because a recreated log starts its own again. So the
    identity is read before the pass and again after it, and a change makes the
    bundle untrustworthy rather than merely stale. The caller decides what to do
    about it; nothing is persisted from here, which is why the handle comes back
    too -- the caller writes the savepoint against the same handle rather than
    opening the file a second time.
    """
    handle = log if log is not None else open_session_log(session_id)
    if handle is None:
        return (empty_session(session_id, wanted), True, None, None, False, None)
    last_seq = handle.last_seq
    # A handle opened just above has its header fresh from disk, which saves the second
    # header read; a handle the caller passed in is older and is re-read.
    origin, size, mtime_ns = (_log_identity if log is not None else fresh_log_identity)(handle)
    # What the pass trusted about the file before reading it, so the same two things
    # can be asked again afterwards. The savepoint is held rather than a copy of its
    # digest: re-running the load is what re-checks it, and that keeps one routine
    # deciding whether a savepoint describes this file.
    resumed_from: SessionProjections | None = None
    prefix_seen: "CutWitness | PrefixWitness | None" = None
    # Whether this pass is standing on state an EARLIER call folded. That decides
    # whether it may write a savepoint at all, because a savepoint has to carry a
    # digest of the bytes its state came from. A pass that resumed from DISK carries
    # one transitively: the savepoint records the digest its own writer read before
    # folding, and ``resumed_prefix_still_verifies`` checks it again here, so the
    # custody survives the gap between the two calls. A cached bundle records no
    # digest -- there is no such field on it -- and the bytes below its seq were
    # consumed by a call that has already returned, so nothing this pass can read is
    # evidence about them. A digest read now would be honest about the file and wrong
    # about the state beside it, and the two would then agree with each other, so
    # every later resume would recompute those same bytes, match, and serve that state
    # for the life of the unit. So this pass takes no witness, and ``save`` writes
    # nothing without one. The savepoint is brought forward by the next read that
    # folds the prefix itself, which is a lag the module already allows for: resuming
    # from an older savepoint replays the tail and reaches the same value.
    reused_cached_state = False
    # Byte positions the savepoints stored, keyed by the seq they point at, for the tail
    # read to seek to instead of decoding every record below the savepoint.
    points: "dict[int, ResumePoint]" = {}
    owes_point = False
    # The settled cut count before this pass, and the custody it gives the state (see
    # ``SessionProjections.cuts``). A cached bundle keeps custody only when it was
    # folded under this same count, which is what lets a warm pass write a savepoint
    # from the state it already holds instead of re-folding the prefix to earn one.
    cuts_before = handle.cuts()

    def cached_prefix_holds(bundle: SessionProjections) -> bool:
        """Whether the records the cached *bundle* was folded from are still on disk.

        The slot memo's rule (``projection_slot_memo._folded_prefix_holds``): two settled
        cut counts decide it, by whether they are equal. Either one ``None`` proves nothing,
        and a bundle has no digest, so it is continued only over untouched files.
        """
        if cuts_before is not None and bundle.cuts is not None:
            return bundle.cuts == cuts_before
        return extent_holds(handle, bundle.extent)

    def held_still() -> bool:
        """Whether the file still matches everything this pass trusted about it.

        Three facts, and every one is read BEFORE the pass: the file's identity; on a
        read that resumed, the digest of the prefix the savepoint stood for; and, on a
        pass that will write a savepoint, the digest of the prefix it is about to
        consume. A pass is only trustworthy if none of them moved, so they are asked
        together here rather than at each return, where one would eventually be
        forgotten.

        The third is what lets the savepoint be written from a digest read before the
        pass instead of after it: proving that prefix held still is what makes the
        digest describe the bytes this fold actually consumed.

        Every pass asks a fourth: the cut count reads as it did and a continued bundle's
        prefix holds. A cut during the pass reuses seqs it read, and moves no identity.
        """
        from kiro_crew.crew_log import checkpoint as savepoints

        if log_origin(handle) != origin:
            return False
        if handle.cuts() != cuts_before or (
            reused_cached_state and since is not None and not cached_prefix_holds(since)
        ):
            return False
        if prefix_seen is not None and not savepoints.witness_unchanged(handle, prefix_seen):
            return False
        if resumed_from is None:
            return True
        return savepoints.resumed_prefix_still_verifies(handle, resumed_from)

    reusable = (
        since is not None
        and since.session_id == session_id
        # Same file: a recreated log gets a new inode, so a bundle folded from the
        # old one is refused even after the new file grows past its cached seq --
        # the case the seq guard below cannot catch on its own. ``origin is None``
        # (stat failed, or an old cached bundle predating this field) never
        # matches, so it falls back to the full rebuild.
        and origin is not None
        and since.origin == origin
        and since.last_seq <= last_seq
        and all(name in since.checkpoints for name in wanted)
    )
    custody: int | None = cuts_before
    # Same RECORDS, too: a cut reuses the seqs it frees, which every test above misses.
    if reusable and since is not None and not cached_prefix_holds(since):
        reusable = False
    if reusable and since is not None:
        base: dict[str, Checkpoint] = {name: since.checkpoints[name] for name in wanted}
        saved_seq = since.saved_seq
        reused_cached_state = True
        # Growth is expected here (the bundle is continued over an appending log); the
        # cut count, required for custody below, is what vouches for the prefix.
        files_held = extent_holds(handle, since.extent, grown_ok=True)
        if since.cuts is None or since.cuts != cuts_before or not files_held:
            custody = None
        if files_held and since.resume is not None and since.resume.seq == since.last_seq:
            points = {since.resume.seq: since.resume}
        _note_session_fold_origin("warm")
    else:
        # No bundle in hand, so ask the disk before folding the file. A savepoint
        # covers the names it has and is silent about the rest, and each checkpoint
        # takes only the part of a chunk above its own seq, so a partial answer
        # costs the cold fold to the folds it did not cover rather than to all of
        # them.
        base = {name: initial(name) for name in wanted}
        saved_seq = 0
        # ``resume`` is false only on the retry a mid-pass identity change forces:
        # the savepoint on disk describes the file that just went away, so the
        # retry must not read it. It is private for that reason -- the one caller
        # that needs it is the retry, and a public switch would be a surface with
        # no production caller.
        disk = _resume_from_disk(handle, wanted) if resume else None
        resumed = disk.bundle if disk is not None else None
        if disk is not None and resumed is not None:
            points = disk.points
            owes_point = disk.owes_point
            base.update(resumed.checkpoints)
            saved_seq = resumed.saved_seq
            resumed_from = resumed
            _note_session_fold_origin("savepoint")
        else:
            # Nothing warm and nothing on disk: this pass rebuilds from the first
            # record. The counter exists to make that share visible, because a
            # rising cold share is what a savepoint that is not being kept looks
            # like from the outside.
            _note_session_fold_origin("cold")
    from kiro_crew.crew_log import checkpoint as savepoints

    # The digest a savepoint is written with has to be read BEFORE the pass consumes
    # the file, and it is read here rather than at the write because a digest taken
    # afterwards can cover bytes the pass never saw. Only a fold that owes a write
    # pays for it, and only one that can vouch for the whole prefix may write at all --
    # see ``reused_cached_state``. Its boundary is the seq read before the pass, so a
    # pass that ends somewhere else -- the file grew under it, or the handle's own seq
    # was stale -- matches no fold in the bundle and writes nothing, which costs the
    # savepoint rather than the read: what this fold SERVES is unaffected either way.
    from_seq = min((cp.last_seq for cp in base.values()), default=0) + 1
    # A position is owed only to a pass that WALKS: one with nothing new to read finds no
    # position to give, and must not pay for a witness it cannot write.
    owes_point = owes_point and from_seq <= last_seq
    if not reused_cached_state and (owes_point or savepoints.write_is_earned(last_seq, saved_seq)):
        prefix_seen = savepoints.fold_witness(handle, last_seq)
    elif custody is not None and savepoints.write_is_earned(last_seq, saved_seq):
        # A warm pass whose bundle has custody of its prefix under the count read just
        # now: the cut witness is sound for it for the reason it is for any pass, and
        # ``held_still`` re-reads the count after the pass.
        prefix_seen = savepoints.CutWitness(seq=last_seq, cuts=custody)
    if from_seq > last_seq and (
        not reused_cached_state
        or (
            since is not None
            and since.size is not None
            and since.size == size
            and since.mtime_ns is not None
            and since.mtime_ns == mtime_ns
        )
    ):
        # No entries were read, but the bundle still describes the identity and the
        # prefix seen before this check. Recheck both so a recreation or interior
        # damage during the call retries cold instead of serving retired state.
        #
        # A pass standing on an in-memory cached bundle carries no prefix digest
        # (see ``reused_cached_state``), so identity alone is all ``held_still``
        # can recheck for it -- and identity survives an in-place rewrite that
        # regresses the tail seq back to the bundle's position. The segment-set
        # size and mtime fingerprint read beside the identity closes that gap:
        # they may skip the validating walk only while both still match what the
        # bundle recorded, and ``None`` (a bundle from before these fields) never
        # matches, which costs one validating walk before that bundle's next O(1)
        # poll. A pass that did NOT reuse a cached bundle is covered by the
        # digest machinery instead, so it keeps the fast return unconditionally.
        quiet_point = _reached_point(
            ReadCursor(), last_seq, since if reused_cached_state else None, points
        )
        return (
            SessionProjections(
                session_id=session_id,
                last_seq=last_seq,
                checkpoints=base,
                origin=origin,
                saved_seq=saved_seq,
                size=size,
                mtime_ns=mtime_ns,
                cuts=_custody_kept(handle, custody),
                # The position this bundle stands at: the cached bundle's own, or on a
                # read that resumed from disk the one its savepoint stored, so the next
                # advance continuing this bundle seeks instead of walking the prefix.
                resume=quiet_point,
                extent=(
                    since.extent
                    if reused_cached_state and since is not None
                    else extent_at(handle, quiet_point)
                ),
            ),
            held_still(),
            handle,
            prefix_seen,
            owes_point,
            None,
        )
    cursor = ReadCursor(span=ConsumedSpan())
    grown = _drive_session(
        _session_registry(wanted), session_id, base, handle, points=points, cursor=cursor
    )
    reached = max((cp.last_seq for cp in grown.values()), default=last_seq)
    point = _reached_point(cursor, reached, since if reused_cached_state else None, points)
    if isinstance(prefix_seen, savepoints.CutWitness):
        # The file may have GROWN during the pass. A cut count vouches for every record
        # the pass read, not only those below the seq sampled before it, so when the
        # files are larger than before the pass and the count still reads the same, the
        # witness names what was FOLDED and the fingerprint the write compares against
        # is the file as this pass left it. Without that, any append while the pass ran
        # cost the savepoint. A file that moved WITHOUT growing (rewritten in place)
        # keeps the pre-pass fingerprint, so the write refuses it. A digest covers only
        # what it hashed, so a digest witness keeps both, and a grown pass writes nothing.
        _origin, live_size, live_mtime = _log_identity(handle)
        grew = size is not None and live_size is not None and live_size > size
        if grew and savepoints.cuts_unchanged(handle, prefix_seen):
            if reached > prefix_seen.seq:
                prefix_seen = savepoints.CutWitness(seq=reached, cuts=prefix_seen.cuts)
            size, mtime_ns = live_size, live_mtime
    if prefix_seen is not None and cursor.at is not None and cursor.at.seq == prefix_seen.seq:
        # The position of the record the witness ends at, from THIS pass's own walk, so
        # the savepoint it is written into lets the next resume seek there.
        prefix_seen = prefix_seen._replace(resume=cursor.at)
    return (
        SessionProjections(
            session_id=session_id,
            last_seq=reached,
            checkpoints=grown,
            origin=origin,
            saved_seq=saved_seq,
            size=size,
            mtime_ns=mtime_ns,
            cuts=_custody_kept(handle, custody),
            resume=point,
            extent=extent_at(handle, point),
        ),
        held_still(),
        handle,
        prefix_seen,
        owes_point,
        cursor.span,
    )


def _custody_kept(handle: CrewLog, custody: "int | None") -> "int | None":
    """*custody* if the unit's settled cut count still reads as it, else ``None``."""
    if custody is None:
        return None
    return custody if handle.cuts() == custody else None


def _reached_point(
    cursor: ReadCursor,
    reached: int,
    since: "SessionProjections | None",
    points: "Mapping[int, ResumePoint] | None" = None,
) -> "ResumePoint | None":
    """The position of the record at *reached*: this walk's, the cached bundle's it
    continued, or the one a savepoint stored -- whichever names that record."""
    if cursor.at is not None and cursor.at.seq == reached:
        return cursor.at
    if since is not None and since.resume is not None and since.resume.seq == reached:
        return since.resume
    stored = points.get(reached) if points else None
    return stored if stored is not None and stored.seq == reached else None


# The savepoint module imports the fold surface it persists from the facade, which
# loads this module, so these two calls are function-local: a module-level import
# here would close that cycle.


def _resume_from_disk(handle: CrewLog, wanted: Sequence[str]) -> "DiskResume":
    """The savepoints for *wanted* beside *handle*'s log, with their tail positions.

    Through :func:`~kiro_crew.crew_log.checkpoint.load_resumable`, which also rewrites,
    once, a file still witnessed by a full prefix digest with evidence a later resume can
    check in O(1) reads.
    """
    from kiro_crew.crew_log import checkpoint as savepoints

    return savepoints.load_resumable(handle, wanted)


def _persisted(
    bundle: SessionProjections,
    *,
    handle: CrewLog | None,
    prefix: "CutWitness | PrefixWitness | None",
    owes_point: bool = False,
    span: "ConsumedSpan | None" = None,
) -> SessionProjections:
    """*bundle*, with its savepoint on disk brought forward if a write is owed.

    Whether a write is owed is the savepoint module's decision, not this one's: how
    far a fold must have moved to earn one is a property of the files, and stating
    it here as well would give two places an answer that has to agree. A session
    with no log has nothing to write beside.

    *prefix* is the digest the pass read before consuming the file and rechecked
    after it, and it is what the savepoint is written with -- that write must not read
    the file again, or it could certify bytes no fold saw.
    """
    if handle is None:
        return bundle
    from kiro_crew.crew_log import checkpoint as savepoints

    return savepoints.save(handle, bundle, prefix=prefix, owes_point=owes_point, span=span)


def seal_session_bundle(bundle: SessionProjections) -> None:
    """Write *bundle*'s savepoint at its seq, however few entries it advanced.

    The write :func:`~kiro_crew.crew_log.projection_session_memo.seal_session_folds`
    makes when a session closes; the caller holds the session's fold lock. Kept in this
    module so the savepoint writers are reached from the fold surface only. The witness is
    the cut count the bundle has custody under, re-read here, so a cut since the bundle
    was folded writes nothing. A bundle with no custody (no cut counter) writes nothing:
    only a pass that folds its prefix can vouch for it.
    """
    if bundle.cuts is None or bundle.last_seq <= bundle.saved_seq:
        return
    handle = open_session_log(bundle.session_id)
    if handle is None:
        return
    from kiro_crew.crew_log import checkpoint as savepoints

    point = bundle.resume
    witness = savepoints.CutWitness(
        seq=bundle.last_seq,
        cuts=bundle.cuts,
        resume=point if point is not None and point.seq == bundle.last_seq else None,
    )
    if savepoints.cuts_unchanged(handle, witness):
        savepoints.save(handle, bundle, prefix=witness, final=True)


# --------------------------------------------------------------------------- #
# The folds as projection-kernel units
# --------------------------------------------------------------------------- #


class _SessionFold:
    """One crew-log fold as a :mod:`kiro_crew.projection` unit.

    The kernel drives a pure ``apply`` and decides "something changed" by comparing
    the returned object's IDENTITY with the one it handed over. These folds are
    written the other way round -- ``step`` edits the dict it is given and returns
    nothing -- so this wrapper supplies the difference rather than the folds being
    rewritten: an entry the fold cannot be moved by returns the state UNTOUCHED, and
    any other entry is stepped onto a copy.

    Keeping ``step`` as it is, byte for byte, is the point. The folds are where this
    module's meaning lives, and a rewrite of every mutation site into a functional
    form would put a hundred chances to change a number between the old behaviour and
    the new one, in the one place that must not move.
    """

    def __init__(self, fold: _Fold) -> None:
        self._fold = fold
        self.key = fold.name
        self.state_version = fold.state_version

    def init(self) -> dict[str, Any]:
        return self._fold.start()

    def apply(self, state: dict[str, Any], entry: Entry) -> dict[str, Any]:
        if not self._fold.touched_by(entry):
            return state
        grown = self._fold.copied(state)
        self._fold.step(grown, entry)
        return grown

    def apply_owned(self, state: dict[str, Any], entry: Entry) -> dict[str, Any]:
        """:meth:`apply` onto a state the caller owns: stepped in place, never copied.

        The registry calls it only on a private copy no reader can see until the pass
        ends (``prime`` and ``prime_checkpointed``'s tail), so the per-entry copy that
        made a cold fold O(N^2) buys nothing there.
        """
        if self._fold.touched_by(entry):
            self._fold.step(state, entry)
        return state

    def view(self, state: dict[str, Any]) -> dict[str, Any]:
        return self._fold.render(state)


class _HeldCheckpoints:
    """The checkpoints a read already holds, offered as the kernel's savepoint source.

    ``prime_checkpointed`` installs each unit's state at its watermark and then folds
    only the tail past the lowest of them, which is exactly what a read resuming from
    a cached bundle or from disk wants -- so both arrive through this one seam rather
    than through a second seeding path the tail fold would have to agree with.

    The identity is not checked here and no equality is compared, because the caller
    has already decided these checkpoints describe the log it is about to fold: a
    cached bundle passes the reuse test in :func:`_fold_attempt`, and a savepoint read
    from disk passed every admission condition in
    :mod:`kiro_crew.crew_log.checkpoint`. Re-deciding it on weaker evidence is how the
    two answers would get the chance to disagree.

    A name this holds nothing for answers ``None``, which drops the kernel's floor to
    the start and refolds the whole log -- the cold fold, which reaches the same value.
    """

    def __init__(self, held: Mapping[str, Checkpoint]) -> None:
        self._held = held

    def load(
        self,
        store: str,
        key: str,
        *,
        state_version: int,
        identity: Mapping[str, Any],
        admit: Any = None,
    ) -> Savepoint | None:
        checkpoint = self._held.get(key)
        if checkpoint is None:
            return None
        return Savepoint(
            key=key,
            state_version=state_version,
            watermark=checkpoint.last_seq,
            state=checkpoint.state,
            identity=identity,
        )

    def save(self, store: str, savepoint: Savepoint) -> bool:
        """Never written to. Persisting is :mod:`kiro_crew.crew_log.checkpoint`'s."""
        return False

    def discard(self, store: str, key: str) -> None:
        return None


def _session_registry(names: Sequence[str]) -> ProjectionRegistry:
    """A registry holding exactly *names*, for one read.

    Per READ, not one shared instance, and that is a behaviour requirement rather
    than a preference. A registry folds every unit registered in it, so a shared one
    would make ``fold_session(("status",))`` fold all six session folds and write all
    six savepoints -- and it would compute the persisted floor across folds the caller
    never asked for. What this module caches between reads is the bundle a caller
    hands back as ``since=``, so the registry's own cells have nothing to carry.
    """
    registry = ProjectionRegistry(seq_of=attribute_seq)
    for name in names:
        registry.register(_SessionFold(_FOLDS[name]))
    return registry


def _drive_session(
    registry: ProjectionRegistry,
    session_id: str,
    base: Mapping[str, Checkpoint],
    handle: CrewLog,
    *,
    points: "Mapping[int, ResumePoint] | None" = None,
    cursor: "ReadCursor | None" = None,
) -> dict[str, Checkpoint]:
    """*base* carried forward over every entry of *handle* above it.

    One pass over the file for every fold, and NOTHING is materialized: the kernel
    takes the tail as a stream and folds each entry through every unit as it arrives,
    so a cold fold of a long log holds one entry at a time. Each unit drops an entry
    at or below its own watermark inside the kernel's own fold step -- the same step a
    live event takes -- which is what lets one pass serve folds sitting at different
    seqs: a resumed bundle can hold ``status`` further along than ``tools``.

    A fold that RAISES over resumed state retires the state instead of the read. The
    shape checks a savepoint passes read a state's top level, so a value malformed
    below it -- a tool row holding a number where a list belongs -- is admitted and
    fails in the fold, and nothing above catches that: the routes answer only to
    ``CrewLogError``, so the read 500s and does so on every later read, because the
    file that caused it is still there. Any exception therefore discards the savepoints
    and folds the whole log from empty, which is the module's standing answer to doubt.
    A cold fold that raises is NOT swallowed -- that is a fold defect on real entries,
    and serving a value past it would hide it.
    """
    try:
        registry.prime_checkpointed(
            session_id, _HeldCheckpoints(base), {}, _tail_reader(handle, points, cursor)
        )
        return _cells_as_checkpoints(registry, session_id)
    except Exception:
        log_exception_text(
            logger,
            logging.DEBUG,
            "crew log %s could not fold its resumed state; discarding and folding cold",
            session_id,
        )

    from kiro_crew.crew_log import checkpoint as savepoints

    if cursor is not None and cursor.span is not None:
        # The cold fold below walks without the span, so it vouches for nothing.
        cursor.span.spoil()
    wanted = tuple(base)
    savepoints.discard(handle, wanted)
    # A FRESH registry: the one above holds cells the failed pass half-folded, and
    # priming over them would carry that half into the cold answer. An empty source
    # drops the kernel's floor to the start, which is the cold fold.
    cold = _session_registry(wanted)
    cold.prime_checkpointed(session_id, _HeldCheckpoints({}), {}, _tail_reader(handle))
    return _cells_as_checkpoints(cold, session_id)


def _above(entries: Iterable[Entry], floor: int) -> Iterator[Entry]:
    """*entries* with every seq at or below *floor* left out."""
    for entry in entries:
        if entry.seq > floor:
            yield entry


def _tail_reader(
    handle: CrewLog,
    points: "Mapping[int, ResumePoint] | None" = None,
    cursor: "ReadCursor | None" = None,
) -> Callable[[int], Iterable[Entry]]:
    """The kernel's tail source for *handle*: the entries strictly above a watermark.

    *points* are byte positions a savepoint stored, by the seq of the record each names.
    The one at the watermark lets the walk open the file there; ``iter_from`` checks it
    against the live file first and walks from the top when it does not hold, so it
    changes what is read and never what is yielded. *cursor* receives where this walk
    stopped, for the savepoint the pass may write.
    """

    def tail_from(watermark: int) -> Iterable[Entry]:
        # The kernel's empty watermark is -1 and a checkpoint's is 0; both mean
        # nothing consumed, and the log's own first seq is 1.
        floor = max(watermark, 0)
        if floor == 0:
            # A walk from the first record reads the whole unit, whatever else this
            # pass resumed: to the read budget it is cold, with delta 0.
            from kiro_crew.crew_log import read_budget

            read_budget.note_origin("cold")
        resume = points.get(floor) if points else None
        if cursor is None or floor == 0 or resume is not None:
            return handle.iter_from(floor + 1, known=KNOWN_TYPES, resume=resume, cursor=cursor)
        # No stored position: the walk starts AT the floor's own record and drops it
        # here, so the cursor names that record even when nothing above it arrived.
        # Without it a session resumed from a file with no stored position could not
        # learn one, and would decode its whole log on every restart.
        return _above(handle.iter_from(floor, known=KNOWN_TYPES, cursor=cursor), floor)

    return tail_from


def _cells_as_checkpoints(registry: ProjectionRegistry, session_id: str) -> dict[str, Checkpoint]:
    """Every registered fold's cell as the checkpoint this module's callers carry."""
    return {
        name: Checkpoint(name=name, last_seq=max(watermark, 0), state=state)
        for name, (state, watermark) in registry.cells(session_id).items()
    }
