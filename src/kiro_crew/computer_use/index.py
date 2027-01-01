"""Per-session, per-app snapshot cache — the element-index lifecycle.

Element indices address a LIVE user interface, so the cache that maps an index
back to an element is a correctness control, not an optimization. Three
mechanisms bound its validity, none of which needs a turn-boundary signal
kiro-cli does not have:

1. **Hard fail, never lazy re-snapshot.** Acting on an app with no cached
   snapshot is refused. A lazy re-walk would silently let the model act on a
   tree it was never shown, which is exactly the failure indices are supposed to
   make impossible.
2. **TTL** (:data:`SNAPSHOT_TTL_SECS`). ``time.monotonic()`` throughout: a wall
   clock adjustment must never make a stale snapshot look fresh.
3. **Fingerprint drift**, checked by the caller against a FRESH walk before
   every mutating action. This module supplies the comparison; the driver
   supplies the fresh tree.

Plus :meth:`SnapshotIndex.end_turn` for an explicit early release, and a sweep that
frees what expired entries hold even when no session reads again (below).

An entry also holds the tree lines its session was last shown of that window
(``refresh_diff.Shown``), so a later refresh can list only the rows that changed.
They live and go with the snapshot: TTL, ``end_turn``, a drift drop and a backend
reset drop both, and a new walk of the window starts without them.

**The shared index sweeps itself.** An expired entry is emptied when its session asks for
it, so a session that stopped without ``computer_end_turn`` would hold its
trees and screenshots for the life of the process. Every :data:`SWEEP_INTERVAL_SECS` the
shared index's own thread (never a dispatch pool worker) frees what each expired entry
holds and keeps only its age, walk and walk budget, so an action on that window is still
told how old its state is and gets the window read again at that budget, and a yes for that
walk is still known to be for it; after :data:`EXPIRED_KEEP_SECS` more it drops the entry.
The thread runs while the index holds an entry and ends when it is empty.

**Entries are keyed by ``(session_key, window_key)``** — session, then the specific
WINDOW.

The WINDOW half: element indices address one window's accessibility tree, so keying
by application alone aliased distinct windows of the same app. Snapshot document A,
focus document B, and the follow-up action — which re-resolves to B — retrieved A's
cached tree. The fingerprint check cannot catch it, because two documents of the same
app routinely have identically-shaped toolbars, so ``role|subrole|title`` at a given
index matches and the action mutates the wrong document. ``AppRef.window_key``
carries the pid as well as the window id, since a window id is only unique within a
session and a relaunched app can reuse one.

The SESSION half. The gateway runs one
process serving every surface — dashboard tabs, Slack threads, cron jobs — so a
cache keyed by application ALONE is shared mutable state across concurrent
sessions: session A walks Preview and is shown indices, session B then walks
Preview after the UI moved and its snapshot REPLACES A's under the same key, and
A's next action resolves (and fingerprint-verifies) against B's tree. Both
sessions look internally consistent and the wrong control is activated, which is
the one outcome element addressing exists to prevent. The key is therefore
``(session_key, app_key)``, and lifecycle operations are per-session: one
session's ``computer_end_turn`` must not blow away another's live indices.

The cap is per session as well, so a chatty session cannot evict another's
entries — the eviction path would otherwise be a cross-session denial of service
that surfaces as a confusing "call computer_get_state first".

Honest limit, stated here and in the spec: fingerprinting narrows the race, it
does not eliminate it. A tree can still change between the verifying walk and
the action microseconds later. It converts a silent wrong-click into a loud
refusal in the overwhelming majority of cases; it is not a transactional
guarantee. Namespacing removes the CROSS-SESSION race entirely (two sessions cannot
share an entry); it does not remove the within-session one, which is
inherent to driving a live UI.

Pure: no ctypes, no I/O, no platform calls.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kiro_crew.computer_use.types import (
    ERR_INDEX_DRIFT,
    ERR_NO_STATE,
    ERR_STALE_STATE,
    ERR_UNKNOWN_INDEX,
    MAX_INDEXED_APPS,
    SNAPSHOT_TTL_SECS,
    TOOL_GET_STATE,
    AppRef,
    ElementRec,
    Snapshot,
    SnapshotRequest,
    StaleIndex,
    TurnFence,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.refresh_diff import Shown

logger = logging.getLogger(__name__)

#: What a drift or stale refusal tells the model when no fresh read of the window
#: follows it.
CALL_AGAIN = "Call {tool} again."

#: How often the shared index frees what its sessions' expired entries hold.
SWEEP_INTERVAL_SECS = 30.0
#: How long past its TTL an expired entry keeps its age and walk budget for the
#: stale refusal, and its walk for a yes that was for it (``card_control.same_reading``),
#: before the sweep drops it. No card waits longer (``TOOL_APPROVAL_TIMEOUT_MAX``).
EXPIRED_KEEP_SECS = 7200.0
#: The sweep thread's name, so a stack dump names it.
SWEEP_THREAD_NAME = "computer-use-index-sweep"


class ReadAgain(StaleIndex):
    """A refusal after which the window is read again: a drift, or an expired snapshot.

    ``str()`` is the whole refusal, ending in :data:`CALL_AGAIN`, for a reply that
    carries no fresh read. ``fact`` is the same sentence without that instruction,
    for the reply that does (``tools._refusal_with_state``). ``budget`` is the walk
    the refused snapshot was taken with, so the fresh read reproduces it, or ``None``
    when that snapshot is gone.
    """

    def __init__(self, fact: str, *, budget: "SnapshotRequest | None") -> None:
        super().__init__(f"{fact} {CALL_AGAIN.format(tool=TOOL_GET_STATE)}")
        self.fact = fact
        self.budget = budget


@dataclass(frozen=True)
class _Entry:
    """One cached walk, and the lines its session was shown of it once a render keeps them.

    ``swept`` marks an expired entry that was emptied: its snapshot keeps only
    what :func:`_expired_shell` leaves.
    """

    snap: Snapshot
    shown: "Shown | None" = None
    swept: bool = False


def _expired_shell(snap: Snapshot) -> Snapshot:
    """*snap* without its tree, screenshot and selection: its age, window, walk and budget only."""
    return replace(snap, elements=(), walked=(), image_jpeg=b"", selected_text="")


class SnapshotIndex:
    """Bounded, TTL'd map of ``(session key, window key)`` -> last :class:`Snapshot`.

    Thread-safe: the MCP stdio loop dispatches tool calls on a worker thread
    while the main thread reads stdin, and the gateway dispatches concurrent
    sessions' calls on a thread pool — so every mutation is under one lock.

    Every accessor takes the ``session_key`` explicitly rather than reading an
    ambient value. The dispatcher already carries that identity (it is the same
    key the authoritative gate is queried with), and a thread-local would be
    wrong here: the gateway runs each dispatch on a POOLED thread, so a
    thread-local would attribute one session's snapshot to whichever session
    reused the thread next.
    """

    def __init__(
        self,
        *,
        ttl_secs: float = SNAPSHOT_TTL_SECS,
        max_apps: int = MAX_INDEXED_APPS,
        sweep_secs: float | None = None,
    ) -> None:
        self._ttl = ttl_secs
        self._max_apps = max_apps
        self._lock = threading.Lock()
        # The sweep thread waits on this, so a close wakes it at once. ``None``
        # *sweep_secs* starts no thread: only the shared index sweeps itself.
        self._wake = threading.Condition(self._lock)
        self._sweep_secs = sweep_secs
        self._sweeper: threading.Thread | None = None
        self._closed = False
        # Insertion-ordered: dicts preserve order, so the oldest inserted key is
        # the first one to evict once the cap is hit. Keyed by the COMPOSITE
        # (session, app) — see the module docstring for why app alone is unsafe.
        self._snapshots: dict[tuple[str, str], _Entry] = {}
        #: The window each session read last of each app, for as long as any of the app is kept.
        self._last_read: dict[tuple[str, str], str] = {}
        self._fence = TurnFence()

    def __len__(self) -> int:
        with self._lock:
            return len(self._snapshots)

    @property
    def keys(self) -> tuple[tuple[str, str], ...]:
        """Currently cached ``(session key, app key)`` pairs (diagnostics/tests)."""
        with self._lock:
            return tuple(self._snapshots)

    def app_keys(self, session_key: str) -> tuple[str, ...]:
        """App keys cached for ONE session (diagnostics/tests)."""
        with self._lock:
            return tuple(app for sess, app in self._snapshots if sess == session_key)

    def _count_locked(self, session_key: str) -> int:
        """Entries held by *session_key*. Caller holds the lock."""
        return sum(1 for sess, _app in self._snapshots if sess == session_key)

    def put(self, snap: Snapshot, *, session_key: str, turn: int | None = None) -> None:
        """Cache *snap* for *session_key*, replacing that session's prior entry.

        Evicts the oldest entry OF THIS SESSION when the per-session cap is hit.
        Only a handful of apps are ever in play in one turn, so the cap exists to
        bound RSS (each snapshot holds its encoded JPEG), not to manage
        contention — and it is per-session so a chatty surface cannot evict
        another's live indices.

        *turn* is the one whose call read it: a walk that returns once a later turn has
        stored or released a snapshot of the session is not kept.
        """
        composite = (session_key, snap.key)
        with self._lock:
            if self._fence.late(session_key, turn):
                return
            self._snapshots.pop(composite, None)
            self._snapshots[composite] = _Entry(snap)
            self._last_read[session_key, snap.app.key] = snap.key
            while self._count_locked(session_key) > self._max_apps:
                oldest = next(key for key in self._snapshots if key[0] == session_key)
                self._snapshots.pop(oldest, None)
            kept = {(key[0], entry.snap.app.key) for key, entry in self._snapshots.items()}
            self._last_read = {k: v for k, v in self._last_read.items() if k in kept}
            self._start_sweeper_locked()

    def sweep(self, *, now: float | None = None) -> None:
        """Empty every session's expired entries, and drop those long expired.

        An entry past the TTL keeps only its age, window, walk and walk budget, which is all
        that is read of it then; one :data:`EXPIRED_KEEP_SECS` past that is gone.
        A live entry is untouched, whichever session holds it.
        """
        stamp = time.monotonic() if now is None else now
        with self._lock:
            self._sweep_locked(stamp)

    def _sweep_locked(self, stamp: float) -> None:
        for key, entry in list(self._snapshots.items()):
            age = stamp - entry.snap.captured_at
            if age > self._ttl + EXPIRED_KEEP_SECS:
                del self._snapshots[key]
            elif age > self._ttl and not entry.swept:
                self._snapshots[key] = _Entry(_expired_shell(entry.snap), swept=True)

    def _start_sweeper_locked(self) -> None:
        if self._sweep_secs is None or self._sweeper is not None or self._closed:
            return
        thread = threading.Thread(target=self._sweep_loop, name=SWEEP_THREAD_NAME, daemon=True)
        try:
            thread.start()
        except RuntimeError:
            # The sweep only frees memory sooner; a lookup still empties what it finds expired.
            logger.debug("computer-use index sweep thread did not start", exc_info=True)
            return
        self._sweeper = thread

    def _sweep_loop(self) -> None:
        with self._wake:
            try:
                while self._snapshots and not self._closed:
                    self._wake.wait(self._sweep_secs)
                    if not self._closed:
                        self._sweep_locked(time.monotonic())
            finally:
                # Under the lock, so the next ``put`` starts a thread exactly when
                # this one has stopped looking.
                self._sweeper = None

    def close(self, timeout: float = 5.0) -> None:
        """Stop the sweep thread and start no other; the entries are left as they are."""
        with self._wake:
            self._closed = True
            self._wake.notify_all()
            thread = self._sweeper
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def keep_shown(self, snap: Snapshot, shown: frozenset[int], *, session_key: str) -> None:
        """Narrow *snap*'s cached entry to the records whose index is in *shown*.

        The renderer cut the tree to fit the response, so the model saw only these
        indices; an index past the cut then resolves as unknown instead of acting on
        a control the model was never shown. Only *snap* itself is narrowed: an entry
        a later walk put in its place is left alone.
        """
        composite = (session_key, snap.key)
        with self._lock:
            if self._holds_locked(composite, snap):
                kept = tuple(rec for rec in snap.elements if rec.index in shown)
                self._snapshots[composite] = _Entry(
                    replace(
                        snap,
                        elements=kept,
                        walked=snap.walked or snap.elements,
                        narrowed=snap.narrowed or len(kept) < len(snap.elements),
                    )
                )

    def remember(self, snap: Snapshot, shown: "Shown", *, session_key: str) -> None:
        """Keep *shown*, the lines this session was shown of *snap*, on *snap*'s entry.

        Only *snap*'s own entry takes them: lines of a walk a later one replaced would
        describe rows the cache does not hold.
        """
        composite = (session_key, snap.key)
        with self._lock:
            if self._holds_locked(composite, snap):
                self._snapshots[composite] = _Entry(snap, shown)

    def shown(
        self,
        app_key: str,
        *,
        session_key: str,
        of: "Snapshot | None" = None,
        now: float | None = None,
    ) -> "Shown | None":
        """The lines this session was last shown of *app_key*, or ``None``.

        ``None`` when the entry is absent, expired or holds none, and, with *of*, when
        the entry holds another walk.
        """
        stamp = time.monotonic() if now is None else now
        with self._lock:
            entry = self._snapshots.get((session_key, app_key))
        if entry is None or stamp - entry.snap.captured_at > self._ttl:
            return None
        return entry.shown if of is None or entry.snap is of else None

    def forget_shown(self, *, session_key: str) -> None:
        """Drop every line *session_key* was shown, and keep its snapshots.

        Its conversation was compacted, so the model may not hold those lines:
        the next refresh of each window is the whole tree.
        """
        with self._lock:
            for key, entry in list(self._snapshots.items()):
                if key[0] == session_key and entry.shown is not None:
                    self._snapshots[key] = _Entry(entry.snap)

    def _holds_locked(self, composite: tuple[str, str], snap: Snapshot) -> bool:
        """Whether *composite*'s entry is *snap* itself. Caller holds the lock."""
        entry = self._snapshots.get(composite)
        return entry is not None and entry.snap is snap

    def get(
        self,
        app_key: str,
        *,
        session_key: str,
        now: float | None = None,
        turn: int | None = None,
    ) -> Snapshot | None:
        """This session's cached snapshot for *app_key*, or ``None`` if absent/expired.

        An expired entry is emptied here as by the :meth:`sweep`, so no later call can act on
        it. It is not dropped: that would pass for the work of another call. A call of *turn*
        finds none once a later turn was here: the entry may be that one's.
        """
        stamp = time.monotonic() if now is None else now
        composite = (session_key, app_key)
        with self._lock:
            entry = self._snapshots.get(composite)
            if entry is None or self._fence.late(session_key, turn):
                return None
            if stamp - entry.snap.captured_at > self._ttl:
                self._sweep_locked(stamp)
                return None
            return entry.snap

    def held(self, app_key: str, *, session_key: str, turn: int | None = None) -> Snapshot | None:
        """This session's cached snapshot for *app_key*, expired or not, or ``None``.

        Read whatever its age, so an expiry refusal can quote that and
        carry the budget the expired walk used. *turn* as in :meth:`get`.
        """
        with self._lock:
            late = self._fence.late(session_key, turn)
            entry = None if late else self._snapshots.get((session_key, app_key))
        return None if entry is None else entry.snap

    def windows_named(self, query: str, *, session_key: str) -> tuple[Snapshot, ...]:
        """This session's snapshots, expired or not, of the windows *query* may name: those of
        the app with that very name or the window with it (``TextEdit#4312``), else those with
        it in their app's or their own name. All of them for an empty one.

        A driver looks a name up among all that is open, by rules of its own platform, so
        *query* can still resolve to a window that is not here.
        """
        needle = query.strip().casefold()
        owner, _, number = needle.rpartition("#")
        owner = " ".join(owner.split())
        with self._lock:
            held = [e.snap for (session, _), e in self._snapshots.items() if session == session_key]

        def names(snap: Snapshot) -> tuple[str, ...]:
            app = snap.app
            return tuple(name.casefold() for name in (app.bundle_id, app.name, app.named))

        def title(snap: Snapshot) -> str:
            # The walk's own: the window can have had another one when it was looked up.
            return (snap.window_title or snap.app.window_title).casefold()

        def numbered(snap: Snapshot) -> bool:
            app = snap.app
            spelled = (" ".join(name.split()).casefold() for name in (app.bundle_id, app.name))
            return bool(owner) and owner in spelled and number.lstrip("0") == str(app.window_id)

        whole = tuple(snap for snap in held if needle in names(snap) or numbered(snap))
        return (whole if needle else ()) or tuple(
            snap for snap in held if any(needle in text for text in (*names(snap), title(snap)))
        )

    def live(self, snap: Snapshot) -> bool:
        """Whether *snap* has not expired."""
        return time.monotonic() - snap.captured_at <= self._ttl

    def last_read(self, app: AppRef, *, session_key: str) -> str | None:
        """The key of the window of *app* that this session read last, also once that window's
        snapshot was dropped, or ``None``."""
        with self._lock:
            return self._last_read.get((session_key, app.key))

    def require(
        self,
        app_key: str,
        app_label: str,
        *,
        session_key: str,
        now: float | None = None,
        turn: int | None = None,
    ) -> Snapshot:
        """Return a live snapshot for *app_key* or raise :class:`StaleIndex`.

        The two refusals are distinct on purpose: "call get_state first" and
        "your state is N seconds old" tell the model different things, and the
        age number is what makes the second one actionable. A snapshot another
        session took is not visible here at all, so it produces the ordinary
        "call get_state first" refusal rather than someone else's tree.
        """
        stamp = time.monotonic() if now is None else now
        held = self.held(app_key, session_key=session_key, turn=turn)
        snap = self.get(app_key, session_key=session_key, now=stamp, turn=turn)
        if snap is None:
            if held is None:
                raise StaleIndex(ERR_NO_STATE.format(app=app_label, tool=TOOL_GET_STATE))
            # This session held a snapshot of the window and it expired: the window
            # is read again for the refusal, at the budget that snapshot used.
            raise ReadAgain(
                ERR_STALE_STATE.format(app=app_label, age=int(stamp - held.captured_at)),
                budget=held.walk_budget,
            )
        return snap

    def resolve(self, snap: Snapshot, element_index: int) -> ElementRec:
        """Return the element at *element_index* within *snap*.

        Looked up by the record's own ``index`` field rather than by list
        position: elided container nodes never consume an index, so position and
        index are NOT interchangeable, and indexing by position would silently
        address a different element than the one the model was shown.
        """
        for rec in snap.elements:
            if rec.index == element_index:
                return rec
        raise StaleIndex(
            ERR_UNKNOWN_INDEX.format(
                index=element_index,
                app=snap.app.bundle_id or snap.app.name,
                count=len(snap.elements),
            )
        )

    def invalidate(self, app_key: str, *, session_key: str, turn: int | None = None) -> None:
        """Drop THIS session's cached snapshot for one app (post-action, or on drift).

        A call of *turn* drops none once a later turn was here.
        """
        with self._lock:
            if not self._fence.late(session_key, turn):
                self._snapshots.pop((session_key, app_key), None)

    def end_turn(self, *, session_key: str, turn: int | None = None) -> None:
        """Drop every snapshot cached for *session_key* — the explicit early release.

        Called by ``computer_end_turn``: once the model is done acting, holding
        stale trees serves no purpose and every later index is a liability.

        Scoped to the calling session. A process-wide clear would let any surface
        invalidate every OTHER surface's live indices, turning another session's
        next action into a spurious "call computer_get_state first".

        *turn* is the ending one: its call takes nothing once a later turn has stored or
        released a snapshot, and no walk of an earlier turn is kept after it.
        """
        with self._lock:
            if self._fence.late(session_key, turn):
                return
            for key in [k for k in self._snapshots if k[0] == session_key]:
                self._snapshots.pop(key, None)

    def clear(self) -> None:
        """Drop EVERY session's snapshots — lifecycle only (backend reset/teardown).

        Deliberately not reachable from a tool: this is the process-wide reset the
        backend swap needs (indices from one driver's walk are meaningless against
        another's), whereas :meth:`end_turn` is the per-session release a model
        can ask for.
        """
        with self._lock:
            self._snapshots.clear()


def drift_message(
    app_label: str,
    element_index: int,
    before: str,
    after: str,
) -> str:
    """The refusal fact for a fingerprint mismatch, without the instruction after it.

    Names BOTH the old and the new identity: without them the model cannot tell
    whether the UI merely re-laid out or it was about to click something
    genuinely different, and it would just retry blindly. :class:`ReadAgain` adds
    the instruction.
    """
    return ERR_INDEX_DRIFT.format(
        index=element_index,
        tool=TOOL_GET_STATE,
        before=before,
        after=after,
    )


# ── Process-wide shared index ──
# The sidecar has exactly one snapshot cache: the dispatch chokepoint and the
# lifecycle hooks (``computer_end_turn``, backend reset) must all see the same
# map, and passing it through every call site would be threaded state for no
# benefit in a single-purpose process.

_shared_index: SnapshotIndex | None = None
_shared_index_lock = threading.Lock()


def get_shared_index() -> SnapshotIndex:
    """Process-wide snapshot cache singleton."""
    global _shared_index
    with _shared_index_lock:
        if _shared_index is None:
            _shared_index = SnapshotIndex(sweep_secs=SWEEP_INTERVAL_SECS)
        return _shared_index


def reset_shared_index() -> None:
    """Drop the shared cache (tests, backend swap, KIROCREW_HOME changes).

    Swapping the backend MUST drop the cache: indices from one driver's walk are
    meaningless against another's, and a fake backend inheriting a real
    driver's snapshot (or the reverse) would be a genuine correctness bug.
    """
    global _shared_index
    with _shared_index_lock:
        dropped, _shared_index = _shared_index, None
    if dropped is not None:
        dropped.clear()
        dropped.close()


def forget_shown(session_key: str) -> None:
    """Drop the lines *session_key* was shown, when this process has a shared index.

    The session compaction owner calls it: a compacted conversation may not
    hold the trees a changed-rows refresh would build on. It never creates the index.
    """
    with _shared_index_lock:
        shared = _shared_index
    if shared is not None:
        shared.forget_shown(session_key=session_key)
