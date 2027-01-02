"""The conductor work ledger's vocabulary, limits, refusal codes and record types.

The states, verdicts, statuses and event kinds a record may carry; the caps every stored
field and every goal board is held to; the ``CODE_*`` refusal codes the routes map to HTTP
statuses; :class:`WorkLedgerError`; the three record dataclasses (:class:`ConductorRecord`,
:class:`WorkItem`, :class:`WorkEvent`) with the coercions that read a stored record back;
and the store's clock. :mod:`kiro_crew.work_ledger` binds every name defined here, so each
one reads, imports and patches as ``kiro_crew.work_ledger.<name>``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# Read by no code here; the ``work_ledger`` facade serves it from this module.
from kiro_crew.work_vocab import WORK_STORED_ITEM_LIMIT  # noqa: F401
from kiro_crew.work_vocab import (
    WORK_BLOCKED_REASONS,
    WORK_ITEM_STATES,
    WORK_MAX_ARTIFACT_VALUE_CHARS,
    WORK_MAX_DEPTH_DEFAULT,
    WORK_MAX_WAKE_REF_CHARS,
    WORK_VERDICTS,
    WORK_WORKER_STATUSES,
    coerce_ask,
    coerce_deliverables,
    coerce_discussion,
    coerce_retired_bindings,
)

# Named for the module callers import, so every record the store's owners log carries
# the logger name ``kiro_crew.work_ledger``.
logger = logging.getLogger("kiro_crew.work_ledger")

SCHEMA_VERSION = 1

# Vocabularies

#: A work item's disposition, written by the conductor. A DIFFERENT question from
#: ``verdict``: an item may hold ``verdict: fail`` and stay ``open`` while the
#: worker retries.
ITEM_STATES: frozenset[str] = frozenset(WORK_ITEM_STATES)

#: States from which no further write is accepted.
TERMINAL_ITEM_STATES: frozenset[str] = frozenset({"accepted", "rejected", "abandoned"})

#: ``accept_eval.py``'s own five values, reused rather than paralleled, so a verdict
#: crosses from that script into this store with no translation.
VERDICTS: frozenset[str] = frozenset(WORK_VERDICTS)

#: What a worker may say about itself. ``blocked`` and ``question`` are separate
#: because they differ in WHO must act: an external dependency versus the conductor.
WORKER_STATUSES: frozenset[str] = frozenset(WORK_WORKER_STATUSES)

#: Why a ``blocked`` / ``question`` report is stuck; see :data:`WORK_BLOCKED_REASONS`.
BLOCKED_REASONS: frozenset[str] = frozenset(WORK_BLOCKED_REASONS)

#: The statuses from which a report gap still means "the WORKER went quiet", the only
#: thing :func:`is_stale` surfaces. Only ``progress`` leaves the next move with the
#: worker; ``done``, ``blocked`` and ``question`` hand it to the conductor or a person,
#: so a worker silent after one of them is waiting, not stalled.
STALE_ELIGIBLE_STATUSES: frozenset[str] = frozenset({"progress"})

#: The statuses that wait on the conductor or a person. A conductor ``decide`` newer
#: than such a report hands the move BACK to the worker, and from then on
#: :func:`is_stale` measures the worker's silence from the decision.
WAITING_STATUSES: frozenset[str] = frozenset({"blocked", "question"})

#: Field values that mean "not filled in yet". A conductor may open an item whose bar
#: is not knowable at dispatch (the worker learns the pull request number) and write
#: ``"TBD"`` meanwhile. See :func:`is_acceptance_concrete`.
ACCEPTANCE_PLACEHOLDERS: frozenset[str] = frozenset({"tbd", ""})

#: Per ``kind``, the fields ``accept_eval.py`` actually READS: only a placeholder in
#: one of these makes a bar unevaluable for :func:`is_acceptance_concrete`. ``cmd``
#: reads nothing because the script always REFUSES it, and that refusal must still
#: reach the conductor, so such an item stays in the batch. A test derives this map's
#: keys from the script's own dispatch and fails on drift. The optional pins
#: (``pr_merged`` ``head``; ``file`` ``min_bytes``, ``newer_than``) are
#: left out: their type rules already refuse a placeholder, and every field here is
#: also quoted in ``ACCEPTANCE_SHAPES``, a tool description every conductor carries.
ACCEPTANCE_READ_FIELDS: dict[str, tuple[str, ...]] = {
    "pr_checks": ("pr", "repo"),
    "pr_merged": ("pr", "repo"),
    "file": ("path", "exists"),
    "human_approval": (),
    "cmd": (),
    "edition_check": ("check", "ref"),
    "git_commit": ("repo", "branch", "base"),
}

#: ``accept_eval.py``'s own ``pr_merged`` ``repo`` pattern, mirrored so a bar it can
#: only answer ``error`` to is not called concrete. Applied with ``fullmatch``, as
#: there. A test pins the two equal.
ACCEPTANCE_GH_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")

#: ``accept_eval.py``'s own ``edition_check`` field patterns, mirrored so a bar it
#: can only answer ``error`` to is not called concrete. Applied with ``fullmatch``,
#: as there. A test pins both equal to the script's.
ACCEPTANCE_CHECK_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
ACCEPTANCE_CHECK_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

#: ``accept_eval.py``'s own ``git_commit`` ``branch`` and ``base`` patterns, mirrored
#: the same way and pinned equal by a test. A ``branch`` holding ``..`` is refused
#: there too.
ACCEPTANCE_GIT_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
ACCEPTANCE_GIT_BASE = re.compile(r"[0-9a-f]{7,64}")
#: The ``kind`` values that script dispatches on at all. Anything else is an error-only
#: spec (its closing ``return ("error", f"unknown accept kind ...")``), so it is not
#: concrete. Derived from the map above rather than spelled twice.
ACCEPTANCE_KINDS: frozenset[str] = frozenset(ACCEPTANCE_READ_FIELDS)

#: Every ITEM write appends exactly one event, so no item field moves without a line
#: explaining it (the ``goal``/``round`` header write belongs to no item and has none).
#: ``report`` is the only kind a worker produces; ``steer`` comes from a person's
#: Crew Mode side panel and moves no field.
EVENT_KINDS: frozenset[str] = frozenset(
    {
        "create",
        "bind",
        "report",
        "decision",
        "verdict",
        "close",
        "steer",
        "retire",
        "destroy",
        "ask",
        "release",
    }
)

#: The conductor's disjoint operations. One action per call, because the field sets
#: do not overlap and a single flat schema would accept nonsense combinations.
CONDUCTOR_ACTIONS: frozenset[str] = frozenset(
    {"create", "bind", "decide", "verdict", "close", "goal"}
)

# Caps. Each one refuses; none truncates.

#: How many OPEN items one conductor may hold at once: the bound on live fan-out.
#: :data:`TERMINAL_ITEM_STATES` items do not count, or a queue conductor that closes
#: one item per ticket would exhaust the cap on its own history. Enforced by
#: :func:`_create_item`. Lifetime creates are unbounded: the crew log's ``work`` fold
#: forgets a closed item once ``work_vocab.WORK_CLOSED_WINDOW`` newer closed items sit
#: behind it. This cache keeps every record. Main's bound, in force while the runtime
#: fabric is off; :func:`max_items_per_conductor` gives the one in force now.
MAX_ITEMS_PER_CONDUCTOR = 32
#: The open-item cap with the runtime fabric on, and its goal default. Not a
#: store-format bound: each item is a file of its own (``work_ledger_store.items_dir``).
#: Where chats share processes the open cap is lifted (``limits_off.LEDGER_ITEMS``) and
#: where they do not the unshared 32 applies, so no create is refused at 256 today; it
#: stays as the default a goal header written on stores, which the lifted admission
#: reads to tell a default from a cap the user set.
FABRIC_MAX_ITEMS_PER_CONDUCTOR = 256
#: The open-item cap where chats share nothing (``limits_off.unless_unshared``); it also
#: bounds a goal left at its default there, as on a gateway with no shared engines.
UNSHARED_MAX_ITEMS_PER_CONDUCTOR = 32
#: How many OPEN items one GOAL may hold at once when the user set no bound: the
#: store's own open bound, so no fixed number sits below it. Host resources size
#: each wave instead (the conductors' ``resource_status`` rule). A bound the user
#: sets is stored as :attr:`ConductorRecord.concurrency_cap` (``work_ledger_record
#: action=goal concurrency_cap=N``) and enforced by :func:`_create_item` only on a
#: board that recorded a goal; queue boards that never write one (the pipeline and
#: security conductors) keep only the store's open bound. Closed items do not count.
DEFAULT_GOAL_CONCURRENCY_CAP = MAX_ITEMS_PER_CONDUCTOR
#: The default with the runtime fabric on (:func:`default_goal_concurrency_cap`).
FABRIC_DEFAULT_GOAL_CONCURRENCY_CAP = FABRIC_MAX_ITEMS_PER_CONDUCTOR
#: Every other shipped default a goal header may still store (main's 32). A goal
#: header always stores its cap, so one written then still holds that default.
PAST_DEFAULTS_GOAL_CONCURRENCY_CAP: tuple[int, ...] = (32,)
#: The highest ``concurrency_cap`` a goal write accepts with the runtime fabric off:
#: a cap past the store's open bound could never be reached.
MAX_GOAL_CONCURRENCY_CAP = MAX_ITEMS_PER_CONDUCTOR
#: The same with the fabric on: ``limits_off.UNLIMITED``, because the store's open
#: bound is lifted by default there (``limits_off.LEDGER_ITEMS``) and a user may
#: bound a goal at any width the host can run.
FABRIC_MAX_GOAL_CONCURRENCY_CAP = 1_000_000


def max_items_per_conductor() -> int:
    """The open-item cap in force now: the fabric's with the runtime fabric on."""
    from kiro_crew.edition_locks import runtime_fabric_on

    return FABRIC_MAX_ITEMS_PER_CONDUCTOR if runtime_fabric_on() else MAX_ITEMS_PER_CONDUCTOR


def default_goal_concurrency_cap() -> int:
    """A goal's default ``concurrency_cap`` now, by the same rule."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        return FABRIC_DEFAULT_GOAL_CONCURRENCY_CAP
    return DEFAULT_GOAL_CONCURRENCY_CAP


def max_goal_concurrency_cap() -> int:
    """The highest ``concurrency_cap`` a goal write accepts now, by the same rule."""
    from kiro_crew.edition_locks import runtime_fabric_on

    return FABRIC_MAX_GOAL_CONCURRENCY_CAP if runtime_fabric_on() else MAX_GOAL_CONCURRENCY_CAP


MAX_EVENTS_PER_ITEM = 200
#: How many levels may CONDUCT: the root at depth 0 and the conductors below it, up
#: to but not including depth :data:`MAX_DEPTH`. Depth ``MAX_DEPTH`` itself is the
#: first level that may only work -- it may neither open a ledger nor create an item
#: -- so a conductor dispatched by the last conducting level is refused at its first
#: ledger call (:func:`child_depth` denies the open), before any ledger exists for it.
#: The DEFAULT is two levels (root at 0, one conductor at 1) because each level
#: multiplies sessions (three levels of three items is twenty-seven) and a summary of
#: summaries stops being evidence; a guess, not a measurement (RFC Q5).
#:
#: The cap in force is :func:`work_ledger_rules.max_depth`: this default, or the
#: ``work_ledger.max_depth`` config key, kept inside
#: ``[WORK_MAX_DEPTH_MIN, WORK_MAX_DEPTH_MAX]`` (bounds in ``work_vocab``). Read ONLY
#: through :func:`may_conduct`, which every depth guard asks, so dispatch, ledger open
#: and item create cannot drift apart.
MAX_DEPTH = WORK_MAX_DEPTH_DEFAULT

MAX_GOAL_CHARS = 2000
MAX_TITLE_CHARS = 200
MAX_DECISION_CHARS = 2000
MAX_SUMMARY_CHARS = 500
MAX_EVENT_TEXT_CHARS = 500

MAX_ARTIFACT_KEYS = 16
MAX_ARTIFACT_KEY_CHARS = 64
MAX_ARTIFACT_VALUE_CHARS = WORK_MAX_ARTIFACT_VALUE_CHARS

MIN_PR = 1
MAX_PR = 1_000_000_000

#: A record over this size reads as absent. The writers cannot approach it — every
#: field is capped far below — so crossing it means the file was torn, hand-edited,
#: or written by something that is not this module.
MAX_RECORD_BYTES = 1_000_000

#: How long an item may go unreported before :func:`is_stale` will consider it, once
#: its worker is also confirmed not running. A default, not a policy: the caller
#: passes its own window.
DEFAULT_STALE_WINDOW_SECS = 900.0

#: How far ahead a ``progress`` report's ``wake_at`` may point. A wait longer than a
#: day is a ``blocked`` report, and the bound keeps a typo from parking an item for a
#: week (rfc-work-report-wake-at §3.1).
MAX_WAKE_AT_SECS = 24 * 60 * 60.0

#: How long one item's acceptance may read ``pending`` on end before
#: :func:`is_pending_overdue` flags it. Per item, and wall-clock rather than patrol
#: cycles, because the conductor picks its own interval. A day is far past any CI run
#: that is only slow.
PENDING_BUDGET_SECS = 24 * 60 * 60.0

# Error codes. Named for the HTTP-facing vocabulary, so mapping them is a lookup.

CODE_NO_LEDGER = "no_ledger"
CODE_UNKNOWN_ITEM = "unknown_item"
CODE_ALREADY_BOUND = "already_bound"
#: A caller-chosen item id the board already holds (``create_bound_item``).
CODE_DUPLICATE_ITEM = "duplicate_item"
CODE_ITEM_CLOSED = "item_closed"
CODE_ITEM_CAP_EXCEEDED = "item_cap_exceeded"
CODE_GOAL_CONCURRENCY_CAP_REACHED = "goal_concurrency_cap_reached"
#: A ``create`` while host memory is critical (rfc-work-ledger-resource-pressure §3.5).
CODE_HOST_MEMORY_CRITICAL = "host_memory_critical"
CODE_CREW_LOG_INCOMPLETE = "crew_log_incomplete"
CODE_CACHE_DIRTY = "cache_dirty"
CODE_DEPTH_EXCEEDED = "depth_exceeded"
CODE_FIELD_TOO_LONG = "field_too_long"
CODE_INVALID_ACTION = "invalid_action"
CODE_INVALID_STATUS = "invalid_status"
CODE_INVALID_VALUE = "invalid_value"
CODE_LEDGER_NOT_FINISHED = "ledger_not_finished"
#: A ``wake_at`` refusal names which of its rules failed (rfc-work-report-wake-at §3.1).
CODE_WAKE_AT_REQUIRES_PROGRESS = "wake_at_requires_progress"
CODE_WAKE_AT_INVALID = "wake_at_invalid"
CODE_WAKE_AT_IN_PAST = "wake_at_in_past"
CODE_WAKE_AT_TOO_FAR = "wake_at_too_far"


class WorkLedgerError(Exception):
    """A store invariant was violated, or a cap refused a write.

    Carries ``code`` — one of the ``CODE_*`` constants — and, for a bound that
    refused, the ``field`` whose cap it was, so the caller learns WHICH bound it
    crossed.
    """

    def __init__(self, message: str, *, code: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.field = field


# Records


@dataclass
class ConductorRecord:
    """One conductor session's ledger header. The conductor is the sole writer.

    There is deliberately NO item roster field. The item list is derived by listing
    the items directory (:func:`list_work_items`), which removes a writer and with
    it a class of clobber — the same choice Issue Radar's ``list_work_items`` makes.
    """

    slot_key: str = ""
    goal: str = ""
    round: int = 0
    depth: int = 0
    parent_item: str | None = None
    created_at: str = ""
    schema: int = SCHEMA_VERSION
    #: An opaque id minted when the record is created. A slot reused after its board
    #: was purged mints a new one, which is how the crew-log fold tells the two
    #: boards apart without comparing timestamps. Empty on records from before it.
    generation: str = ""
    #: Counts the header's goal writes. A goal entry carries it and the fold keeps
    #: the highest it saw, so a rebuild can tell a header the record holds whole
    #: from one the cache wrote after the record's last goal entry. Zero on
    #: records from before it.
    goal_version: int = 0
    #: Stamped once a goal entry has landed in the crew log (the header's
    #: counterpart of an item's ``recorded_at``): from then on the record is
    #: expected to hold every goal write, and a rebuild checks that it does.
    recorded_at: str = ""
    #: How many items this board has created over its life, open and closed
    #: together; the current goal's spend (:attr:`goal_items_used`) is measured off
    #: it. Monotonic under the store's own writes: :func:`_create_item` bumps it under
    #: the conductor lock in the same hold that writes the item, and nothing here
    #: lowers it -- a record removed from ``items/`` keeps the create it counted,
    #: as the crew log keeps that create's entry. :func:`rebuild_from_projection`
    #: sets it to the count the log holds. Zero on records from before it; the
    #: first create on such a board seeds it from the records on the board.
    created_total: int = 0
    #: How many items the current goal may hold OPEN at once --
    #: :data:`DEFAULT_GOAL_CONCURRENCY_CAP` unless a ``goal`` write set it. The
    #: bound :func:`_create_item` refuses on, once the board has recorded a goal.
    concurrency_cap: int = field(default_factory=default_goal_concurrency_cap)
    #: Whether a ``goal`` write gave :attr:`concurrency_cap` explicitly, set only with
    #: the runtime fabric on: lifted limits then still enforce it, whatever its number.
    #: Stored only when true, so a header without it reads and writes as on main.
    concurrency_cap_set: bool = False
    #: Off, a marked cap above main's range an on write stored: re-stored, never shown.
    kept_cap: int | None = field(default=None, repr=False, compare=False)
    #: :attr:`created_total` when the current goal started, so the goal's own
    #: creates are the difference. Only a goal write with ``new_goal=True`` moves
    #: it: a reworded goal text, a round bump or a cap raise keeps the count.
    #: :data:`LEGACY_GOAL_BASE` on a header from before this field: the
    #: current goal then counts from the upgrade, and the next header write
    #: settles it to the board's create total (:func:`_settle_goal_base`).
    goal_items_base: int = 0
    #: A random id minted with the board and by each ``new_goal`` (and by the next
    #: goal write on a header from before it), so every round of one goal shares it;
    #: the tracer keys a round's trace on it. Rides no crew-log entry: a rebuild
    #: keeps the cache's, as it does :attr:`goal_items_base`.
    goal_id: str = ""
    #: When the current round began: stamped with the board, and by a goal write that
    #: changes the round or starts a new goal. The tracer rolls a round's trace over
    #: by its age. Rides no crew-log entry: a rebuild keeps the cache's.
    round_started_at: str = ""
    #: A per-chat worker guidance choice, ``{"allowed": [names], "default": name}``,
    #: that an older build stored. Nothing reads or writes it now (every usable file
    #: is offered, :mod:`kiro_crew.worker_guidance`); it is kept as stored so a
    #: header write never drops it. Rides no crew-log entry: a rebuild keeps the cache's.
    worker_guidance: dict[str, Any] | None = None

    @property
    def goal_items_used(self) -> int:
        """How many items the current goal has created, re-plans included."""
        if self.goal_items_base == LEGACY_GOAL_BASE:
            return 0
        return max(0, self.created_total - self.goal_items_base)

    def to_dict(self) -> dict[str, Any]:
        """The record as a reader gets it: the cap mark only with the runtime fabric on."""
        from kiro_crew.edition_locks import runtime_fabric_on

        return self._as_dict(runtime_fabric_on())

    def to_stored_dict(self) -> dict[str, Any]:
        """The record as the store writes it: the cap mark whenever it is set, so a
        mark an on write stored survives an off write and binds again once on."""
        return self._as_dict(True)

    def _as_dict(self, with_mark: bool) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "slot_key": self.slot_key,
            "goal": self.goal,
            "round": self.round,
            "depth": self.depth,
            "parent_item": self.parent_item,
            "created_at": self.created_at,
            "generation": self.generation,
            "goal_version": self.goal_version,
            "recorded_at": self.recorded_at,
            "created_total": self.created_total,
            "concurrency_cap": (with_mark and self.kept_cap) or self.concurrency_cap,
            **({"concurrency_cap_set": True} if with_mark and self.concurrency_cap_set else {}),
            "goal_items_base": self.goal_items_base,
            "goal_id": self.goal_id,
            "round_started_at": self.round_started_at,
            **({"worker_guidance": dict(self.worker_guidance)} if self.worker_guidance else {}),
        }

    @staticmethod
    def _kept_cap(raw: dict[str, Any]) -> int | None:
        number = _finite_int(raw.get("concurrency_cap"))
        if raw.get("concurrency_cap_set") is not True or number is None:
            return None
        on_range = 1 <= number <= FABRIC_MAX_GOAL_CONCURRENCY_CAP
        return number if on_range and number != _stored_concurrency_cap(number) else None

    @classmethod
    def from_dict(cls, raw: Any) -> ConductorRecord:
        """Coerce stored JSON into a record. NEVER raises.

        A wrong-typed field resets to its default rather than failing the read: this
        file is written by one party and read by a probe, a page and the conductor
        itself, and a single bad field must not take all three down.
        """
        if not isinstance(raw, dict):
            return cls()
        return cls(
            slot_key=_as_str(raw.get("slot_key")),
            goal=_as_str(raw.get("goal")),
            round=_as_int(raw.get("round"), 0),
            depth=_as_int(raw.get("depth"), 0),
            parent_item=_as_opt_str(raw.get("parent_item")),
            created_at=_as_str(raw.get("created_at")),
            schema=_as_int(raw.get("schema"), SCHEMA_VERSION),
            generation=_as_str(raw.get("generation")),
            goal_version=_as_int(raw.get("goal_version"), 0),
            recorded_at=_as_str(raw.get("recorded_at")),
            created_total=max(0, _as_int(raw.get("created_total"), 0)),
            concurrency_cap=_stored_concurrency_cap(raw.get("concurrency_cap")),
            concurrency_cap_set=raw.get("concurrency_cap_set") is True,
            kept_cap=cls._kept_cap(raw),
            goal_items_base=(
                max(0, _as_int(raw.get("goal_items_base"), 0))
                if "goal_items_base" in raw
                else LEGACY_GOAL_BASE
            ),
            goal_id=_as_str(raw.get("goal_id")),
            round_started_at=_as_str(raw.get("round_started_at")),
            worker_guidance=(
                dict(raw["worker_guidance"])
                if isinstance(raw.get("worker_guidance"), dict)
                else None
            ),
        )


#: The ``goal_items_base`` a header from before the field reads with. Its goal was
#: set before the store counted per goal, so its earlier creates are not charged
#: to it: it counts from the upgrade, never from the board's first create.
LEGACY_GOAL_BASE = -1


def _settle_goal_base(record: ConductorRecord) -> None:
    """Turn a legacy count start into the board's create total, in place.

    Called under the conductor lock after the create counter's one-time backfill,
    so the goal starts counting at the upgrade and the next write stores the key.
    """
    if record.goal_items_base == LEGACY_GOAL_BASE:
        record.goal_items_base = record.created_total


def _stored_concurrency_cap(value: Any) -> int:
    """A stored ``concurrency_cap``, or the default when absent or out of range.

    A header from before the field reads as the default, so an upgraded board's
    fan-out is bounded the same way a new one's is.
    """
    number = _finite_int(value)
    if number is None or not 1 <= number <= max_goal_concurrency_cap():
        return default_goal_concurrency_cap()
    return number


@dataclass
class WorkItem:
    """One dispatched work item. Two writers, one per-item lock, disjoint fields.

    Conductor-owned: ``title``, ``acceptance``, ``state``, ``verdict``, ``decision``,
    ``worker_session_key``, ``round``, ``fails``, ``pending_wake_at``, ``ask``.
    Worker-owned: ``status``, ``reason``, ``wake_at``, ``summary``, ``artifacts``,
    ``pr``, ``discussion``, ``deliverables``, ``last_report_at``, ``last_report_status``,
    ``received_at``.
    Server-owned: ``item_id``, ``created_at``, ``closed_at``, ``decided_at``,
    ``pending_since``.

    ``orphaned`` and ``stale`` are NOT fields. They are derived at read time by
    :func:`is_orphaned` and :func:`is_stale`, because a stamped flag would need
    something running at close time to stamp it, a missed stamp would stay wrong
    forever, and a derived flag self-heals when a session is reopened.
    """

    item_id: str = ""
    title: str = ""
    acceptance: dict[str, Any] = field(default_factory=dict)
    state: str = "open"
    verdict: str | None = None
    decision: str = ""
    worker_session_key: str | None = None
    #: The remote crew the worker runs on (rfc-conductor-remote-dispatch §3), set by
    #: a remote bind beside ``worker_session_key`` (then the PEER's slot key), else
    #: ``None``. Serialized only when set, so a board with no remote item is stored
    #: and read exactly as before the field existed.
    worker_instance_id: str | None = None
    #: Remote bindings the hub retired (rfc-conductor-remote-dispatch §5b), oldest
    #: first: each ``{worker_session_key, worker_instance_id, branch, state, reason,
    #: retired_at, destroyed_at}``, ``state`` ``retired`` or ``destroyed``. The
    #: current binding is the pair above, never listed here. Serialized only when
    #: non-empty, so an item that was never retired is stored exactly as before.
    retired_bindings: list[dict[str, Any]] = field(default_factory=list)
    round: int = 0
    fails: int = 0
    status: str | None = None
    #: Why a ``blocked`` / ``question`` report is stuck (:data:`BLOCKED_REASONS`), or
    #: ``None``. Every report replaces it, so one without a reason clears it.
    reason: str | None = None
    #: When a ``progress`` report's worker said it would resume, or ``None``. Every
    #: report replaces it; :func:`quiet_since` measures the quiet window from it.
    #: Serialized only when set, so an item that never waited is stored as before.
    wake_at: str | None = None
    summary: str = ""
    artifacts: dict[str, str] = field(default_factory=dict)
    pr: int | None = None
    last_report_at: str | None = None
    last_report_status: str | None = None
    #: The HUB's clock when it filed the last report, set only on a report ingested
    #: from a remote peer, else ``None``. ``last_report_at`` is then the peer's own
    #: stamp, which keys ingest dedup, so the quiet-window rules measure from this
    #: one instead. Every report replaces it. Serialized only when set, so a local
    #: item is stored exactly as before the field.
    received_at: str | None = None
    created_at: str = ""
    closed_at: str | None = None
    #: When the conductor last wrote ``decide`` on this item, or ``None``. A ``decide``
    #: newer than the last report hands a ``blocked`` / ``question`` item back to the
    #: worker; see :func:`is_stale`.
    decided_at: str | None = None
    #: When the item's current run of ``pending`` verdicts began, or ``None``. The
    #: first ``pending`` verdict stamps it; any other verdict, or a new bar from
    #: ``accept``, clears it. See :func:`is_pending_overdue`.
    pending_since: str | None = None
    #: When a ``pending`` verdict asked the patrol to wake the conductor for a recheck,
    #: or ``None``. Every verdict replaces it and ``accept`` clears it; see
    #: :func:`is_recheck_due`. Serialized only when set, like ``wake_at``.
    pending_wake_at: str | None = None
    #: What the item needs from the person, as the conductor wrote it when it relayed
    #: the question (:func:`~kiro_crew.work_vocab.coerce_ask`), or ``None``. ``decide``
    #: and ``close`` clear it. Serialized only when set, so an item that never asked
    #: is stored exactly as before.
    ask: dict[str, Any] | None = None
    #: Where a discussion this item's worker hosts stands, from its last report
    #: (:func:`~kiro_crew.work_vocab.coerce_discussion`), or ``None``. Every report
    #: replaces it, so one without it clears it. Serialized only when set.
    discussion: dict[str, Any] | None = None
    #: The files and links the worker reported as asked-for output, ``{seq, ref, at}``
    #: rows newest first (:func:`~kiro_crew.work_vocab.coerce_deliverables`). A report
    #: ADDS to it rather than replacing it, and one that names any wakes the conductor.
    #: Serialized only when non-empty.
    deliverables: list[dict[str, Any]] = field(default_factory=list)
    #: The worker guidance a dispatch ran with, ``{"name", "path", "hash"}``
    #: (:mod:`kiro_crew.worker_guidance`). Server-owned, set once at create. Rides
    #: no crew-log entry: a rebuild keeps the cache's.
    guidance: dict[str, str] | None = None
    #: The ref of the owner's wake this item's work is for, or ``None``. Server-owned,
    #: set once at create (:mod:`kiro_crew.dashboard.wake_lineage`), never a model's
    #: value. Serialized only when set.
    wake_ref: str | None = None
    schema: int = SCHEMA_VERSION
    #: When the crew log first held this item whole (its recorded create, or the
    #: baseline its first recorded mutation carried). Empty until then: the write
    #: routes carry the whole item on the next entry, so a lost file rebuilds.
    recorded_at: str = ""

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_ITEM_STATES

    def to_dict(self) -> dict[str, Any]:
        out = self._base_dict()
        if self.worker_instance_id:
            out["worker_instance_id"] = self.worker_instance_id
        if self.wake_at:
            out["wake_at"] = self.wake_at
        if self.pending_wake_at:
            out["pending_wake_at"] = self.pending_wake_at
        if self.received_at:
            out["received_at"] = self.received_at
        if self.retired_bindings:
            out["retired_bindings"] = [dict(b) for b in self.retired_bindings]
        if self.ask:
            out["ask"] = dict(self.ask)
        if self.discussion:
            out["discussion"] = dict(self.discussion)
        if self.deliverables:
            out["deliverables"] = [dict(row) for row in self.deliverables]
        if self.guidance:
            out["guidance"] = dict(self.guidance)
        if self.wake_ref:
            out["wake_ref"] = self.wake_ref
        return out

    def _base_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "item_id": self.item_id,
            "title": self.title,
            "acceptance": self.acceptance,
            "state": self.state,
            "verdict": self.verdict,
            "decision": self.decision,
            "worker_session_key": self.worker_session_key,
            "round": self.round,
            "fails": self.fails,
            "status": self.status,
            "reason": self.reason,
            "summary": self.summary,
            "artifacts": self.artifacts,
            "pr": self.pr,
            "last_report_at": self.last_report_at,
            "last_report_status": self.last_report_status,
            "created_at": self.created_at,
            "closed_at": self.closed_at,
            "decided_at": self.decided_at,
            "pending_since": self.pending_since,
            "recorded_at": self.recorded_at,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> WorkItem:
        """Coerce stored JSON into an item. NEVER raises. See
        :meth:`ConductorRecord.from_dict` for why a bad field resets rather than
        failing the read."""
        if not isinstance(raw, dict):
            return cls()
        state = _as_str(raw.get("state"))
        status = _as_opt_str(raw.get("status"))
        reason = _as_opt_str(raw.get("reason"))
        last_report_status = _as_opt_str(raw.get("last_report_status"))
        if last_report_status not in WORKER_STATUSES:
            last_report_status = status if raw.get("last_report_at") else None
        verdict = _as_opt_str(raw.get("verdict"))
        artifacts_raw = raw.get("artifacts")
        artifacts: dict[str, str] = {}
        if isinstance(artifacts_raw, dict):
            artifacts = {str(k): v for k, v in artifacts_raw.items() if isinstance(v, str)}
        return cls(
            item_id=_as_str(raw.get("item_id")),
            title=_as_str(raw.get("title")),
            acceptance=raw["acceptance"] if isinstance(raw.get("acceptance"), dict) else {},
            state=state if state in ITEM_STATES else "open",
            verdict=verdict if verdict in VERDICTS else None,
            decision=_as_str(raw.get("decision")),
            worker_session_key=_as_opt_str(raw.get("worker_session_key")),
            worker_instance_id=_as_opt_str(raw.get("worker_instance_id")) or None,
            retired_bindings=coerce_retired_bindings(raw.get("retired_bindings")),
            round=_as_int(raw.get("round"), 0),
            fails=_as_int(raw.get("fails"), 0),
            status=status if status in WORKER_STATUSES else None,
            reason=reason if reason in BLOCKED_REASONS else None,
            wake_at=_as_opt_str(raw.get("wake_at")) or None,
            summary=_as_str(raw.get("summary")),
            artifacts=artifacts,
            pr=_finite_int(raw.get("pr")),
            last_report_at=_as_opt_str(raw.get("last_report_at")),
            last_report_status=(
                last_report_status if last_report_status in WORKER_STATUSES else None
            ),
            received_at=_as_opt_str(raw.get("received_at")) or None,
            created_at=_as_str(raw.get("created_at")),
            closed_at=_as_opt_str(raw.get("closed_at")),
            decided_at=_as_opt_str(raw.get("decided_at")),
            pending_since=_as_opt_str(raw.get("pending_since")),
            pending_wake_at=_as_opt_str(raw.get("pending_wake_at")) or None,
            ask=coerce_ask(raw.get("ask")),
            discussion=coerce_discussion(raw.get("discussion")),
            deliverables=coerce_deliverables(raw.get("deliverables")),
            guidance=coerce_guidance(raw.get("guidance")),
            wake_ref=_as_str(raw.get("wake_ref"))[:WORK_MAX_WAKE_REF_CHARS] or None,
            recorded_at=_as_str(raw.get("recorded_at")),
            schema=_as_int(raw.get("schema"), SCHEMA_VERSION),
        )


def coerce_guidance(raw: Any) -> dict[str, str] | None:
    """A stored item's ``guidance`` record, or ``None`` when absent or malformed."""
    if not isinstance(raw, dict):
        return None
    out = {k: raw.get(k) for k in ("name", "path", "hash")}
    if not all(isinstance(v, str) and v for v in out.values()):
        return None
    return {k: str(v) for k, v in out.items()}


@dataclass
class WorkEvent:
    """One line in an item's event log.

    ``id`` is content-addressed, so a line written twice — a retry, a restored
    backup, a rollback that replayed — collapses on read instead of double-counting.
    """

    id: str = ""
    ts: str = ""
    item_id: str = ""
    kind: str = ""
    status: str | None = None
    text: str = ""

    @property
    def is_progress_report(self) -> bool:
        """Whether this is the one event kind that coalesces. See
        :func:`_coalesce_progress`."""
        return self.kind == "report" and self.status == "progress"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ts": self.ts,
            "item_id": self.item_id,
            "kind": self.kind,
            "status": self.status,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> WorkEvent | None:
        """Parse one stored line, or ``None`` when it is not one.

        ``None`` rather than a defaulted record: an event log is append-only and a
        torn tail must be SKIPPED, not folded in as an event with empty fields that
        a reader would then have to distinguish from a real one.
        """
        if not isinstance(raw, dict):
            return None
        kind = _as_str(raw.get("kind"))
        if kind not in EVENT_KINDS:
            return None
        status = _as_opt_str(raw.get("status"))
        return cls(
            id=_as_str(raw.get("id")),
            ts=_as_str(raw.get("ts")),
            item_id=_as_str(raw.get("item_id")),
            kind=kind,
            status=status if status in WORKER_STATUSES else None,
            text=_as_str(raw.get("text")),
        )


# Coercion helpers. None of these raise.


def _as_str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _as_opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _as_int(value: Any, default: int) -> int:
    parsed = _finite_int(value)
    return default if parsed is None else parsed


def _finite_int(value: Any) -> int | None:
    """*value* as an int, or ``None`` when it is not one.

    ``bool`` is rejected before ``int`` because ``True`` is an ``int`` in Python, so
    a cap written as ``value <= MAX`` is silently defeated by a boolean. A FRACTIONAL
    float is rejected too rather than truncated: ``int()`` would store a number the
    caller never asked for while reporting success.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        if not value.is_integer():
            return None
    return int(value)


def _now_iso() -> str:
    """Local time with offset, seconds precision — the same stamp
    :mod:`kiro_crew.session_ledger` writes, so two ledgers read side by side sort
    against each other."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def parse_stamp(value: str) -> datetime | None:
    """An ISO-8601 stamp as an AWARE datetime, or ``None`` when it is not one.

    :func:`_now_iso` writes local time with an offset; a stamp without one (a caller's
    ``since``, an older record) is taken as local time, because comparing naive with
    aware raises and a read filter must never raise.

    A naive stamp at either end of the calendar (``0001-01-01T00:00:00``,
    ``9999-12-31T23:59:59``) may not shift into the local zone, and the platform raises
    ``OverflowError`` or ``ValueError`` depending on the host. Such a sentinel is read as
    UTC, so ``since=0001-01-01T00:00:00`` means "everything", never a failed read.
    """
    parsed = _parse_iso(value)
    if parsed is None:
        return None
    if parsed.tzinfo is not None:
        return parsed
    try:
        return parsed.astimezone()
    except (OverflowError, ValueError, OSError):
        return parsed.replace(tzinfo=timezone.utc)


# Named by the path callers import it from, so a traceback or an error chain renders
# ``kiro_crew.work_ledger.WorkLedgerError``.
WorkLedgerError.__module__ = "kiro_crew.work_ledger"
