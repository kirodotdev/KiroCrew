"""The fold catalogue: every registered fold name by the key it is folded by, the
``_Fold`` record a fold is registered as, and the :class:`Projection` value a reader is
served. The lowest layer of the fold owners: it imports no other one.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from kiro_crew.crew_log.entry_types import (
    CUSTOM_FOLD_NAME,
    DASHBOARD_FOLD_NAME,
    GOAL_FOLD_NAME,
    MISTAKES_FOLD_NAME,
    OBJECTS_FOLD_NAME,
    RETIRED_SESSION_ENTRY_TYPES,
    SESSION_ENTRY_TYPES,
    SLOT_CARRY_ENTRY_TYPE,
    WAITING_FOLD_NAME,
)
from kiro_crew.crew_log.schema import Entry, GuestAwareTypes

#: The crew-log folds' one logger, still named for the facade module so a log filter
#: or capture keyed on that name keeps matching; a module that logs imports this one.
logger = logging.getLogger("kiro_crew.crew_log.projection")

#: The session side panel's projections, in the RFC section 5 order. These fold ONE
#: session's crew log and are the set the growth push sends, which is why ``class``
#: is NOT among them: nothing on a client draws it, so pushing it would ship a frame
#: per log growth to every owner socket for no reader.
PROJECTION_NAMES: Final[tuple[str, ...]] = (
    "status",
    "usage",
    "timeline",
    "tools",
    "approvals",
    "subagents",
)

#: Folds the registry holds but does NOT advertise: no panel draws them and the
#: growth push does not carry them. ``class`` answers what kind of session a log
#: belongs to over the log's whole life, for a reader deciding whether another
#: session may read it, and its one caller asks for it by name
#: (``fold_session(("class",))``). It is registered here rather than kept private so
#: that one machinery folds it -- the same checkpoint, the same incremental reuse, the
#: same recreated-log guard -- while staying out of the advertised set, which would
#: otherwise name a projection with no reader.
#: ``outline`` joins it for the same reason stated one way further: it is keyed by one
#: SESSION, because a turn ordinal and a seq both restart in the next succession unit
#: (the ``timeline`` fold raises rather than render two units as one list), so the fold
#: that answers "what was this conversation" answers it per log. But no side panel draws
#: it -- its reader is a dashboard block that asks for it by name, the way ``class``'s
#: one caller does -- and an outline moves on the three entries of every turn, so
#: advertising it would push a frame to every owner socket on each of them for a
#: projection the panel set has no reader for.
#: ``otel_usage`` joins them for the same reason: its one reader is the OTel export
#: subscriber (:mod:`kiro_crew.metrics.crew_log_export`), which asks for the fold by
#: name through the crew-log bus rather than through a side panel, so advertising it
#: would push a frame to every owner socket on every turn for a reader that is not a
#: browser.
#: ``otel_session_tree`` joins them for the reason ``otel_usage`` does: its one reader
#: is the OTel export subscriber (:mod:`kiro_crew.metrics.crew_log_export`), which asks
#: for the fold by name through the crew-log bus, so advertising it would push a frame
#: to every owner socket for a reader that is not a browser.
INTERNAL_PROJECTION_NAMES: Final[tuple[str, ...]] = (
    "class",
    "outline",
    "otel_usage",
    "otel_session_tree",
)

#: Folds keyed by one SESSION, which are the ones the projection kernel drives
#: (:func:`_session_registry`). The advertised panel set plus the internal ``class``:
#: all of them fold a single crew log, so one pass over one file serves them and a
#: savepoint beside that file resumes them. The slot-keyed folds are the complement
#: and are driven by :func:`fold_slot_checkpoint`, which joins several files.
SESSION_FOLD_NAMES: Final[tuple[str, ...]] = PROJECTION_NAMES + INTERNAL_PROJECTION_NAMES

#: The fold's registry name, spelled HERE rather than beside the rest of its
#: constants because :data:`SLOT_PROJECTION_NAMES` below names it and that table is
#: built at import, before the fold's own section is reached.
WORKSTREAMS_FOLD_NAME: Final[str] = "workstreams"
#: The worker sessions a crewmate created and what each is doing
#: (:mod:`~kiro_crew.crew_log.projection_workers`).
WORKERS_FOLD_NAME: Final[str] = "workers"
#: One worker session's own row, folded over that worker's own units only. Read only
#: through ``workers`` (:func:`~kiro_crew.crew_log.projection_readers.read_slot_projection`
#: merges one per worker), so each worker's cell continues on its own growth.
WORKER_FOLD_NAME: Final[str] = "worker"

#: Projections keyed by a SLOT instead of by one crew log. A slot owns one ACP
#: session id at a time, so a fact that belongs to the slot for its whole life --
#: its work ledger -- is spread over a unit per id it ran under, and answering for
#: it means joining them (:func:`fold_slot`). Kept out of
#: :data:`PROJECTION_NAMES` for that reason: the growth push and the side panel
#: address a session, and pushing a slot-wide value under one session's id would
#: report a partial answer as the whole one.
#:
#: The two dashboard folds are slot-keyed for exactly that reason, and for them it
#: is the point rather than an implementation detail. A crewmate's own dashboard
#: values and its record of refused writes are facts about the CREWMATE, so a fold
#: that reset every time its DM session was recreated would blank the dashboard and
#: forget the lesson precisely when a fresh context most needs both.
SLOT_PROJECTION_NAMES: Final[tuple[str, ...]] = (
    "ledger",
    "work",
    "panel",
    DASHBOARD_FOLD_NAME,
    MISTAKES_FOLD_NAME,
    WORKSTREAMS_FOLD_NAME,
    GOAL_FOLD_NAME,
    WAITING_FOLD_NAME,
    CUSTOM_FOLD_NAME,
    OBJECTS_FOLD_NAME,
    WORKERS_FOLD_NAME,
)

#: Slot-keyed folds no page binds and no route serves: each is a PART of an advertised
#: slot fold, read only by the reader that merges it. ``worker`` is one worker's row,
#: kept in a cell of its own so one worker's growth continues that cell instead of
#: refolding every worker's log (``workers`` with two or more workers did).
INTERNAL_SLOT_PROJECTION_NAMES: Final[tuple[str, ...]] = (WORKER_FOLD_NAME,)

#: The fold's registry name, spelled HERE for :data:`TREE_PROJECTION_NAMES`' sake, the
#: way :data:`WORKSTREAMS_FOLD_NAME` is spelled above its own table.
WORKTREE_FOLD_NAME: Final[str] = "worktree"

#: Projections keyed by a TREE ROOT -- the THIRD key kind, and the one that lets a
#: dashboard block bind to a tree instead of to a list.
#:
#: WHY A THIRD KIND AND NOT A WIDE SLOT FOLD. Three facts separate it, and each one on
#: its own would be enough:
#:
#: 1. THE POPULATION. A session fold reads ONE unit; a slot fold reads the units of ONE
#:    slot (:func:`~kiro_crew.crew_log.store.session_units_for_slot`) and joins them
#:    (:func:`fold_slot`). A tree fold reads the units of MANY SLOTS -- a root board's,
#:    every worker it bound, and every board those workers conduct, to closure. No
#:    listing of the key's own slot names them: they are reached by following what the
#:    record says, not by asking the store what one slot ran under.
#: 2. THE KEY DOES NOT DETERMINE THE POPULATION. A slot's units are a property OF THE
#:    SLOT, so a cell may be keyed by it. A tree's membership is a property of the
#:    RECORD: a bind appended today adds a slot that was not in yesterday's closure, and
#:    nothing about the key changed. So the population is re-resolved per read by the
#:    tree's own unit resolver and cannot be cached against the key the way a slot's is.
#: 3. INVALIDATION. A slot cell goes stale when THAT slot's log grows, which is the event
#:    the eager folder already wakes on. A tree cell goes stale when ANY member's log
#:    grows -- including a member the cell did not know existed when it was built -- and
#:    that is a different wake rule with no publisher. It is why the tree fold is LAZY
#:    (:attr:`_Fold.lazy_reason`) and has no bus scope
#:    (:func:`~kiro_crew.dashboard_feed.scope_for`): it is served on a page load and on a
#:    refetch, never pushed.
#:
#: And a third kind needs its OWN measured row cost, which is the other half of why it
#: is named here rather than folded into the slot set: :data:`_SLOT_FOLD_ROW_BYTES`'
#: ceiling is stated against its largest member, so a key kind admitted with no measured
#: cost would charge the fallback and leave that budget unbounded in practice. See
#: :data:`_TREE_FOLD_ROW_BYTES`, which states its method the way the slot table states
#: its own, and the import-time guard (:data:`_UNMEASURED_TREE_FOLDS`) that refuses
#: a tree fold without one.
TREE_PROJECTION_NAMES: Final[tuple[str, ...]] = (WORKTREE_FOLD_NAME,)

#: The session folds a slot's newest unit carries for the reads that fold them over the
#: slot. A session fold answers for one unit, and four are also read over a slot's
#: units: ``status`` by the gone rows of ``session_status``, ``usage`` by the context
#: panel, ``tools`` by the root card and ``subagents`` by the Subagents panel, the child
#: lookups of ``resolve`` and the task timeline. Only ``status`` is carried, because a
#: gone row DECIDES on it: an older unit's open or unclean last turn makes a later tab
#: close read ``lost``, and without the carry collecting that unit would turn the row
#: ``closed``, the answer that tells a conductor to stop looking for the worker.
#: ``usage``, ``tools`` and ``subagents`` show past turns and sub-agent runs, and lose
#: those of collected units (crew-log-core.md, "A slot's units are carried"); a child
#: this process still pins to an older unit, or still owes a closer there, stands the
#: carry down. ``tools`` could not be carried as a slot fold anyway: the
#: card folds the slot's succession chain, a reset starts a new one, and a carry written
#: for the slot would bring an earlier conversation's calls into the next.
CARRIED_SESSION_FOLD_NAMES: Final[tuple[str, ...]] = ("status",)

#: The folds a slot's newest unit CARRIES: every slot-keyed fold, advertised or part of
#: one, every tree fold, and the session folds above. No fold carries a retired type's
#: entry or an app's own guest entry, so an older unit holding one is never closed
#: ``superseded`` (``emit_session._fold_carry``). A ``session/carried`` entry holds
#: one of them's state over every unit the slot ran under before it, and the drivers that
#: fold a slot's units replace the state with it
#: (:func:`~kiro_crew.crew_log.projection_kernel.carried_state`), so a unit the slot
#: moved past stops changing the answer and retention may collect it. A tree fold is
#: here because it reads the ROOT board's own units
#: (:func:`~kiro_crew.crew_log.projection_readers.tree_fold_units`), the very units the
#: root's carry replaces, so it is carried under the root's slot like a slot fold. A
#: carried session fold is replaced only where a driver folds a slot: a read of one unit
#: names no slot, so it still answers for that unit alone.
CARRIED_FOLD_NAMES: Final[frozenset[str]] = frozenset(
    SLOT_PROJECTION_NAMES
    + INTERNAL_SLOT_PROJECTION_NAMES
    + TREE_PROJECTION_NAMES
    + CARRIED_SESSION_FOLD_NAMES
)

#: Every fold the registry (``_FOLDS``) holds, in registry order.
FOLD_NAMES: Final[tuple[str, ...]] = (
    PROJECTION_NAMES
    + INTERNAL_PROJECTION_NAMES
    + SLOT_PROJECTION_NAMES
    + INTERNAL_SLOT_PROJECTION_NAMES
    + TREE_PROJECTION_NAMES
)

#: The SHAPE of what these folds store, which is what a savepoint holds. It lives
#: here because it describes ``start`` and ``step``, and those are here: the
#: projection kernel reads it off each definition
#: (:class:`~kiro_crew.projection.ProjectionDefinition`) and refuses a payload
#: written under another number, so a stored state cannot resume onto logic that
#: keeps different bookkeeping.
#:
#: THE RULE: any change to what a fold's ``start`` or ``step`` STORES moves that
#: FOLD's version, including one that keeps the same keys. Shape is all this number
#: and ``_state_matches_fold`` can check, so a counting fix that leaves the keys
#: alone would resume the old build's state onto the new logic -- and the long
#: sessions a savepoint speeds up are the ones that then serve pre-fix numbers for the
#: life of the unit. Moving it retires that fold's savepoints to a cold fold, which
#: costs one refold each and is the only in-product way to retire them, since the tree
#: is fenced from the agent.
#: ``test_changing_what_a_fold_stores_forces_the_savepoint_version_to_move`` pins each
#: fold's stored state against its own version, so forgetting the move fails CI rather
#: than shipping.
#:
#: A CARRIED state (``session/carried``, :data:`CARRIED_FOLD_NAMES`) is not retired by a
#: move. It records the version it was written under, but it is the only record left of
#: the units it came from once retention collects them, so a carried fold that changes
#: what it stores reads its older carried states too
#: (:func:`~kiro_crew.crew_log.projection_kernel.carried_state`).
#:
#: THE NUMBER IS PER FOLD (:attr:`_Fold.state_version`), and this is the value a fold
#: that has never moved still stands at. A savepoint file records the version of the
#: fold it holds, so a bump retires THAT fold's files and leaves every other fold's
#: standing -- where one shared number retired all six for a change to one of them,
#: and the sessions paying for it were the long ones the savepoints exist for.
_FOLD_STATE_VERSION_BASE: Final[int] = 4

#: The types these folds can interpret, handed to ``iter_from(known=...)`` so an
#: entry from a newer writer stops the fold instead of skewing it. The set is the
#: DECLARED session vocabulary rather than the types these folds branch on: a
#: declared type these folds ignore is a fact they chose not to use, while an
#: undeclared one is a fact they do not know exists, and only the second can
#: change what the entries after it mean. It also holds every app guest type
#: (:class:`~kiro_crew.crew_log.schema.GuestAwareTypes`): an app's own entry in the
#: session of its own chat slot is a fact no fold here interprets and none after it
#: depends on, so it is passed by as known rather than skipped as unknown, which would
#: leave the seq gap the ``class`` fold reads as damage. Hand this object on as it is:
#: a set rebuilt from it (``frozenset(KNOWN_TYPES)``, a union) holds the declared types
#: alone, and a reader given that one skips the guest entries again. It holds the
#: retired types too (``RETIRED_SESSION_ENTRY_TYPES``): no writer appends one now, but a
#: log an earlier build wrote holds them, and an unknown one would stop the fold there.
KNOWN_TYPES: Final[frozenset[str]] = GuestAwareTypes(
    (*SESSION_ENTRY_TYPES, *RETIRED_SESSION_ENTRY_TYPES)
)


# --------------------------------------------------------------------------- #
# The fold surface
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Projection:
    """One fold's rendered value at a stated version.

    ``seq`` is the crew log's seq the value was folded through, which is what
    makes two projections comparable and what a reconnecting client truncates
    against (FR-5).

    ``revision`` is what ORDERS two values of the same (key, fold), and it exists because
    ``seq`` cannot. A slot fold's ``seq`` is the newest unit's own
    (:func:`_slot_checkpoint`), and a slot's units are folded in a fixed order -- so a
    conductor-side change on a board with any worker bound leaves that number unmoved,
    and a client ordering by it would discard the changed value. A session fold's ``seq``
    restarts when its unit is recreated under the same id. The revision is minted by the
    process that folded (:func:`_next_slot_revision`, one counter for both families),
    never read off a file, so a new unit, a recreated unit and a rewritten prefix all
    move it forward. ``0`` means no revision is vouched for: a fold read outside a warm
    memo, or one that has folded nothing.
    """

    name: str
    seq: int
    value: dict[str, Any]
    revision: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "seq": self.seq,
            "value": self.value,
            "revision": self.revision,
        }


@dataclass(frozen=True)
class _Fold:
    """One projection's three pure pieces.

    ``bind_slot`` is the fourth piece a SLOT-keyed fold has: the reader names the slot
    before the first entry, so the fold never infers its board from the first entry.

    ``affects`` and ``copy_state`` let a MUTATING ``step`` serve as the kernel's pure
    ``apply`` (:class:`_SessionFold`): the kernel needs a new object on a real change
    and the SAME object on none, so ``apply`` copies, steps the copy, and skips both
    when the entry cannot touch this fold.

    ``affects`` is the set of entry types ``step`` can change, or ``None`` for every
    type. It may be WIDER than the truth, never narrower: an extra type costs a copy and
    one change-feed frame, a missing one silently serves a stale value.

    ``copy_state`` must copy every container ``step`` can reach, transitively; ``None``
    falls back to a deep copy. ``test_a_fold_never_reaches_into_the_state_it_was_handed``
    catches a nested container left shared.

    ``state_version`` is the version of what THIS fold stores and the number its
    savepoint files carry; per fold, so retiring one fold's meaning cold-folds only it
    (see :data:`_FOLD_STATE_VERSION_BASE`).

    ``mode`` decides WHEN the fold runs; ``"eager"`` IS THE DEFAULT. An eager fold is
    advanced off the append path, so a reader gets an already-current value
    (:mod:`kiro_crew.crew_log.eager`); a lazy one walks the log when a reader asks.
    ``lazy_reason`` is REQUIRED of a lazy fold, so a lazy fold is a stated decision and
    not an oversight, and refused on an eager one. An eager fold must also spell out
    ``affects``: the worker skips entries a fold does not name, and ``None`` would not
    tell "all of them" from "not decided". Both are checked at import.

    ``count_rows`` is how many rows the state RETAINS, which the warm memo's byte budget
    charges a cell by (:func:`slot_fold_cell_bytes`). It must count every container,
    INCLUDING a list nested in each item, and stay O(the item cap): ``len`` calls and one
    pass over the items, never a serialization.

    ``count_opaque`` counts values kept WHOLE and unclamped, each charged
    :data:`MAX_ENTRY_BYTES`, under the same O(item cap) rule. ``work`` has three: an
    item's ``acceptance``, its ``artifacts`` map, and each parked entry.

    ``carried_defaults`` is a CARRIED fold's ``(key, value)`` pairs for keys an older
    build's carry lacks, filled before the shape check
    (:func:`~kiro_crew.crew_log.projection_kernel.carried_state`). A carry is the only
    record of its units once retention collects them, so a fold that adds a key names its
    default here rather than have the check refuse the older carry. A key the carry has
    is never replaced, and the check still refuses any other shape.

    ``None`` for ``count_rows`` charges the one-row floor. That suits a SESSION-keyed
    fold, whose memo weighs it by serialized size (:func:`session_fold_state_bytes`); a
    slot-keyed fold without one is refused at import, since its state grows.
    """

    name: str
    start: Callable[[], dict[str, Any]]
    step: Callable[[dict[str, Any], Entry], None]
    render: Callable[[dict[str, Any]], dict[str, Any]]
    bind_slot: Callable[[dict[str, Any], str], None] | None = None
    affects: frozenset[str] | None = None
    copy_state: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    state_version: int = _FOLD_STATE_VERSION_BASE
    mode: Literal["eager", "lazy"] = "eager"
    lazy_reason: str = ""
    count_rows: Callable[[Mapping[str, Any]], int] | None = None
    count_opaque: Callable[[Mapping[str, Any]], int] | None = None
    #: The bytes those whole-kept values serialize to, when the fold can weigh them
    #: in O(item cap): charged instead of :data:`MAX_ENTRY_BYTES` each, so a board of
    #: thousands of small ``acceptance`` maps is not charged 64 KiB per map.
    weigh_opaque: Callable[[Mapping[str, Any]], int] | None = None
    carried_defaults: tuple[tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if self.carried_defaults and self.name not in CARRIED_FOLD_NAMES:
            raise ValueError(
                f"the {self.name} fold sets carried_defaults but is not carried, so no "
                "carry would ever be read with them"
            )
        if self.mode == "eager" and self.affects is None:
            raise ValueError(
                f"the {self.name} fold is eager with no affects set: an eager fold is "
                "woken by entry type, so one that every entry moves would fold on every "
                "entry in the log off the append path"
            )
        if self.mode == "eager" and self.lazy_reason:
            raise ValueError(
                f"the {self.name} fold is eager and carries a lazy_reason: a reason left "
                "behind a flip describes a posture this registry no longer holds"
            )
        if self.mode == "lazy" and not self.lazy_reason:
            raise ValueError(
                f"the {self.name} fold is lazy with no lazy_reason: eager is the default, "
                "so staying lazy is an exception and an exception with no stated ground "
                "cannot be told apart from an oversight"
            )

    def touched_by(self, entry: Entry) -> bool:
        """Whether *entry* can move this fold, so a copy is worth making."""
        return self.touched_by_type(entry.type)

    def touched_by_type(self, entry_type: str) -> bool:
        """:meth:`touched_by` for a caller holding only the TYPE, not the entry.

        The eager path decides which folds a committed entry wakes before it has read
        the entry back, so it has the type and nothing else. Same answer as
        :meth:`touched_by`, from the same set, rather than a second membership test that
        could drift from it.

        A carried fold is also moved by ``session/carried``, which the driver folding
        its slot applies rather than its ``step`` (:data:`CARRIED_FOLD_NAMES`).
        """
        if self.affects is None or entry_type in self.affects:
            return True
        return entry_type == SLOT_CARRY_ENTRY_TYPE and self.name in CARRIED_FOLD_NAMES

    def copied(self, state: dict[str, Any]) -> dict[str, Any]:
        """*state* copied deeply enough that :attr:`step` cannot reach the original."""
        if self.copy_state is None:
            return copy.deepcopy(state)
        return self.copy_state(state)
