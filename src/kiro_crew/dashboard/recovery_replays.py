"""The recovery-replay ledger of a dashboard chat slot.

A recovery replay is a queue entry the runner queues for itself to run a turn
again after a recoverable failure. Each family has its own trigger, but one
hazard: the entry waits in the queue, and a Stop, a session rebind or a newer
user message can land before it runs. A replay must never run work the user has
since stopped, moved or replaced, so it is checked twice: by the queue drain
before it dispatches the entry, and by the turn at its consume seam, because
scheduling the task opens a second window.

The ledger is ``slot.replays``. A family is armed with the identity of the entry
it queued and the Stop counters and session binding it was queued under
(:meth:`RecoveryReplays.arm`). The drain names the families a dispatch carries
(:meth:`RecoveryReplays.claim`), forgets records whose entry left the queue
(:meth:`RecoveryReplays.sweep`), and either seam asks whether a record is revoked
(:meth:`RecoveryReplays.revalidate`). The rule is the same for every family; what
differs per family -- whether one queue entry identifies it, where the consume seam
checks it, the cancellation notice, which one-shot allowance a cancellation
refunds, whether an accepted replay keeps its record until the turn settles its
episode -- is data in :data:`POLICIES`, the one registry of families: its order is
the order the drain re-checks them in. The runner's recovery owner applies the
policy at the two seams.

The ledger holds no reference to its slot and reads nothing itself: a re-check
takes a :class:`LiveSlot`, the slot's Stop state, binding and pending user input
as the caller reads them, so the rule is a function of its arguments.

A sub-agent completion the parent is still owed is never a replay here: a verbatim
requeue of it is queued as the completion it is, with no record, so no Stop,
rebind or newer message cancels it.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, NamedTuple

from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.messaging.link import canonical_key


class ReplayFamily(enum.Enum):
    """The runner's self-queued replays, one per recovery that re-runs a turn."""

    #: The reactive model-access swap re-queues the user's message on the first
    #: advertised model the account can run.
    MODEL_ACCESS = "model_access"
    #: A live backend answering "Session not found" gets one fresh process and one
    #: replay of the turn.
    SESSION_NOT_FOUND = "session_not_found"
    #: The backend rejected an image retained in native history; the conversation
    #: is discarded and the turn replayed without it.
    IMAGE_HISTORY = "image_history"
    #: The conversation was too big for one request; it was compacted in place and
    #: the turn goes on once.
    CONTEXT_OVERFLOW = "context_overflow"
    #: Preserved thinking was bound to another conversation prefix; the native
    #: conversation is discarded and the turn replayed once from the transcript.
    THINKING_BINDING = "thinking_binding"
    #: The content filter declined the turn; it is retried once on the fallback model.
    CONTENT_FILTER = "content_filter"
    #: A turn ended with no closing reply; the runner's own prompt continues it.
    NO_REPLY = "no_reply"
    #: Any retry of a turn whose engine died, stalled, or is being replaced. The old
    #: session's teardown runs before it, and can wait seconds for a dead engine's
    #: commands to end. Only a Stop cancels it.
    ENGINE_RETRY = "engine_retry"
    #: The runner's own continuation prompts: a promise-only ending, a stall after
    #: a mid-turn compaction, a false tool blocker. Identified by entry shape rather
    #: than by one entry id, so every continuation-shaped entry shares the record.
    CONTINUATION = "continuation"


@dataclass(frozen=True)
class LiveSlot:
    """The slot as a re-check sees it: read once by the caller, at the seam.

    ``session_stop_generation`` is the session manager's Stop count for a key. A
    family's record decides which key it asks about, so it is a reader rather
    than a value; each key is read at most once per view.
    """

    session_key: str
    stop_generation: int
    stopping: bool
    user_input: bool
    session_stop_generation: Callable[[str], int]
    #: The Stop in flight is a first one, not the hard kill a second press makes of it.
    soft: bool = False
    _read: dict[str, int] = field(default_factory=dict, init=False, compare=False, repr=False)

    def stop_count_for(self, key: str) -> int:
        if key not in self._read:
            self._read[key] = self.session_stop_generation(key)
        return self._read[key]


class ReplayRevocation(NamedTuple):
    """Why a queued replay is revoked. All False: it may run."""

    #: The slot is bound to another session than the one the replay was queued for.
    rebound: bool = False
    #: A Stop moved the slot's or the session's counter since the replay was queued.
    stop_moved: bool = False
    #: A Stop is in flight now.
    stopping: bool = False
    #: User input -- a pending steer or a user-authored queue entry -- is waiting.
    superseded: bool = False

    @property
    def stopped(self) -> bool:
        return self.stop_moved or self.stopping

    @property
    def revoked(self) -> bool:
        return self.rebound or self.stopped or self.superseded

    @property
    def only_rebound(self) -> bool:
        """The chat moved to another session, with no Stop and no newer input."""
        return self.rebound and not (self.superseded or self.stopped)

    def __repr__(self) -> str:
        return (
            f"ReplayRevocation(rebound={self.rebound}, stopped={self.stopped}, "
            f"superseded={self.superseded})"
        )


@dataclass(frozen=True)
class _Record:
    entry_id: str
    session_key: str
    stop_gen: int
    session_stop_gen: int
    charged: str = ""
    #: The slot's Stop count of the Run now this entry waited through, 0 with none.
    run_now_gen: int = 0


#: What a retry spent when it spent the poisoned-conversation discard one-shot, whose
#: owner refunds it; any other charge is the slot counter's own name.
DISCARD_ONE_SHOT = "discard-one-shot"

#: What a retry spent when a runtime this slot shared died: one on ``runtime_death``'s
#: shared-death streak, not on a counter of the slot.
SHARED_DEATH = "shared-death"

#: Where the turn's consume seam re-checks a family: before or after the
#: turn-start refresh of the per-turn allowances, which a lost-session or
#: image-history veto must not reach and a model-access replay must.
ConsumePhase = Literal["before_allowances", "after_allowances"]


@dataclass(frozen=True)
class ReplayPolicy:
    """What differs between families when a replay is cancelled or accepted."""

    #: The record names one queue entry by id, which the drain claims for its
    #: dispatch and the consume seam re-checks. Otherwise the record covers every
    #: entry of the family's shape and only the drain's purge reads it.
    keyed_by_entry: bool = True
    #: Where the consume seam re-checks a claimed replay of the family.
    consume_phase: ConsumePhase | None = None
    #: The notice a cancellation appends: fixed wording, or ``"{label} retry
    #: cancelled -- <reason>"`` when ``label`` is set. Neither means no row.
    notice: str = ""
    label: str = ""
    #: The one-shot allowances a cancellation re-arms, as ``(slot attribute,
    #: re-armed value)``, at the drain and at the consume seam.
    drain_refunds: tuple[tuple[str, Any], ...] = ()
    consume_refunds: tuple[tuple[str, Any], ...] = ()
    #: The allowances re-armed when the drain finds the record's entry gone.
    sweep_refunds: tuple[tuple[str, Any], ...] = ()
    #: A cancellation at the drain or the consume seam also refunds the
    #: poisoned-conversation discard one-shot the recovery spent. Its owner,
    #: ``PoisonedConversationEscalation``, performs the refund, so no table here
    #: names that cell.
    refunds_discard_one_shot: bool = False
    #: Where the drain forgets a record whose entry left the queue: once, at its
    #: head (``"head"``, :meth:`RecoveryReplays.sweep`), or in the family's own step.
    swept_at: Literal["head", "step"] = "step"
    #: An accepted replay keeps its record past the consume seam. A content-filter
    #: retry's is forgotten by the turn's episode settlement, a no-reply
    #: continuation's when its prompt is sent.
    consume_keeps_record: bool = False
    #: Only a Stop revokes the replay: a newer message runs after it, and it runs
    #: whatever session the slot is bound to.
    only_stop_revokes: bool = False
    #: Each queued replay keeps its own record until it runs: a second one can be
    #: queued while the first still waits. Otherwise a family has one at a time.
    many: bool = False
    #: Whose Stop count the session-scoped check reads: the session the record was
    #: queued for (``"recorded"``), or the slot's live binding (``"live"``).
    session_count_of: Literal["recorded", "live"] = "recorded"
    #: Log lines for a cancellation, and for a record the drain head swept.
    #: ``log_flags`` formats a cancellation's reasons as ``(stop_moved, superseded,
    #: rebound)``; otherwise the revocation itself.
    drain_log: str = ""
    consume_log: str = ""
    sweep_log: str = ""
    log_flags: bool = False


SESSION_NOT_FOUND_CANCELLED_TEXT = "ℹ️ Session reconnect cancelled — nothing was run."
IMAGE_RECOVERY_CANCELLED_TEXT = "ℹ️ Image-history recovery cancelled — nothing was run."
THINKING_BINDING_CANCELLED_TEXT = "ℹ️ Model-session recovery cancelled — nothing was run."

#: What a no-reply continuation spent: the empty-response budget and what its episode
#: recorded. One that never ran gives all of it back.
_NO_REPLY_REFUNDS: tuple[tuple[str, Any], ...] = (
    ("_empty_response_retries", 0),
    ("_empty_episode_productive", False),
    ("_empty_episode_refused", False),
)

POLICIES: dict[ReplayFamily, ReplayPolicy] = {
    ReplayFamily.MODEL_ACCESS: ReplayPolicy(
        consume_phase="after_allowances",
        label="Model-fallback",
        # The swap itself stays: the next genuine turn's restore probe unwinds it.
        # Only a drain-side cancellation refunds the one-shot. Every cancellation
        # drops the probe skip, which belongs to this replay alone.
        drain_refunds=(
            ("_model_access_fallback_used", False),
            ("_model_access_swap_unserved", False),
        ),
        consume_refunds=(("_model_access_swap_unserved", False),),
        sweep_refunds=(
            ("_model_access_fallback_used", False),
            ("_model_access_swap_unserved", False),
        ),
        swept_at="head",
        sweep_log=(
            "Cleared model-access recovery record for slot %s: the replay "
            "entry (qid=%s) was swept from the queue before dispatch"
        ),
        drain_log="Dropped model-access recovery replay before dispatch for slot %s (%s)",
        consume_log="Model-access recovery replay aborted at consume for slot %s (%s)",
    ),
    ReplayFamily.SESSION_NOT_FOUND: ReplayPolicy(
        consume_phase="before_allowances",
        notice=SESSION_NOT_FOUND_CANCELLED_TEXT,
        drain_refunds=(("_session_not_found_retry_used", False),),
        consume_refunds=(("_session_not_found_retry_used", False),),
        drain_log=(
            "Dropped lost-session replay before dispatch for slot %s "
            "(stop_since_enqueue=%s superseded=%s rebound=%s)"
        ),
        consume_log=(
            "Lost-session replay aborted at consume for slot %s "
            "(stopped=%s superseded=%s rebound=%s)"
        ),
        log_flags=True,
    ),
    ReplayFamily.IMAGE_HISTORY: ReplayPolicy(
        consume_phase="before_allowances",
        notice=IMAGE_RECOVERY_CANCELLED_TEXT,
        # The conversation discard is not unwound -- a cold start on the next turn
        # is the safe direction -- but its one-shot, shared with the poisoned-
        # conversation canary, is refunded.
        refunds_discard_one_shot=True,
        drain_log="Dropped unsupported-image recovery before dispatch for slot %s (%s)",
        consume_log="Unsupported-image recovery aborted at consume for slot %s (%s)",
    ),
    ReplayFamily.CONTEXT_OVERFLOW: ReplayPolicy(
        consume_phase="before_allowances",
        # No notice: the person's Stop already shows, and nothing else changed.
        # The compaction stays; only the shared one-shot is refunded.
        refunds_discard_one_shot=True,
        drain_log="Dropped oversized-conversation recovery before dispatch for slot %s (%s)",
        consume_log="Oversized-conversation recovery aborted at consume for slot %s (%s)",
    ),
    ReplayFamily.THINKING_BINDING: ReplayPolicy(
        consume_phase="before_allowances",
        notice=THINKING_BINDING_CANCELLED_TEXT,
        # Same shape as the image-history recovery: the discard is not unwound,
        # and the shared poisoned-conversation one-shot is refunded.
        refunds_discard_one_shot=True,
        drain_log="Dropped thinking-binding recovery before dispatch for slot %s (%s)",
        consume_log="Thinking-binding recovery aborted at consume for slot %s (%s)",
    ),
    ReplayFamily.CONTENT_FILTER: ReplayPolicy(
        consume_phase="after_allowances",
        label="Content-filter",
        # The record dies with a cancelled retry, so an identical later message is
        # a genuine turn. The allowance stays spent: the episode's one retry was
        # used. The model swap is unwound by the next genuine turn's restore probe.
        consume_keeps_record=True,
        drain_log="Purged superseded refusal replay before dispatch for slot %s (%s)",
        consume_log="Refusal replay aborted at consume for slot %s (%s)",
    ),
    ReplayFamily.NO_REPLY: ReplayPolicy(
        consume_phase="before_allowances",
        drain_refunds=_NO_REPLY_REFUNDS,
        consume_refunds=_NO_REPLY_REFUNDS,
        sweep_refunds=_NO_REPLY_REFUNDS,
        # Until its prompt is sent it has spent nothing: a turn that ends while it is
        # being prepared leaves the record, and the next sweep hands the budget back.
        consume_keeps_record=True,
        swept_at="head",
        sweep_log=(
            "Cleared no-reply continuation record for slot %s: the entry (qid=%s) "
            "was swept from the queue before dispatch"
        ),
        drain_log="Dropped no-reply continuation before dispatch for slot %s (%s)",
        consume_log="No-reply continuation aborted at consume for slot %s (%s)",
    ),
    # Last at both seams: an entry can carry a recovery-specific family too, and that
    # one's notice wins. What the retry was charged is on its record
    # (``RecoveryReplays.take_charge``).
    ReplayFamily.ENGINE_RETRY: ReplayPolicy(
        consume_phase="after_allowances",
        only_stop_revokes=True,
        many=True,
        drain_log="Dropped retry before dispatch for slot %s (%s)",
        consume_log="Retry aborted at consume for slot %s (%s)",
    ),
    ReplayFamily.CONTINUATION: ReplayPolicy(
        keyed_by_entry=False,
        drain_refunds=(("_promise_only_retries", 0), ("_compaction_continue_retries", 0)),
        session_count_of="live",
    ),
}

#: The families whose record names one queue entry, in the drain's re-check order.
ENTRY_FAMILIES = tuple(family for family, policy in POLICIES.items() if policy.keyed_by_entry)


def consumed_in(phase: ConsumePhase) -> tuple[ReplayFamily, ...]:
    """The families the consume seam re-checks in *phase*, in registry order."""
    return tuple(family for family, policy in POLICIES.items() if policy.consume_phase == phase)


def _cancel_reason(revocation: ReplayRevocation) -> str:
    # A rebind reads as a move only when the replay was neither superseded nor
    # stopped; a newer message outranks a Stop.
    if revocation.only_rebound:
        return "this chat moved to another session."
    if revocation.superseded:
        return "your newer message runs instead."
    return "the turn was stopped."


#: The families whose cancellation reads "Auto-continue cancelled".
_AUTO_CONTINUES = (ReplayFamily.NO_REPLY, ReplayFamily.CONTINUATION, ReplayFamily.ENGINE_RETRY)


def cancel_notice(family: ReplayFamily, revocation: ReplayRevocation) -> str:
    """The transcript notice for a cancelled replay of *family*."""
    if family in _AUTO_CONTINUES:
        # Only a real user follow-up takes over; a Stop with nothing queued ran
        # nothing, so the notice never promises a takeover.
        if revocation.superseded:
            return "ℹ️ Auto-continue cancelled — your message takes over."
        if revocation.rebound:
            return (
                "ℹ️ Auto-continue cancelled — this chat moved to another session, nothing was run."
            )
        return "ℹ️ Auto-continue cancelled — the turn was stopped, nothing was run."
    policy = POLICIES[family]
    if policy.label:
        return f"ℹ️ {policy.label} retry cancelled — " + _cancel_reason(revocation)
    return policy.notice


def _cancel_reason_name(revocation: ReplayRevocation) -> str:
    # Same precedence as ``_cancel_reason``.
    if revocation.only_rebound:
        return "rebound"
    if revocation.superseded:
        return "superseded"
    return "stopped"


#: The ``meta.notice`` token per cancelled family whose wording is fixed.
_FIXED_CANCEL_TOKENS: dict[ReplayFamily, str] = {
    ReplayFamily.SESSION_NOT_FOUND: gn.GATEWAY_NOTICE_SESSION_RECONNECT_CANCELLED,
    ReplayFamily.IMAGE_HISTORY: gn.GATEWAY_NOTICE_IMAGE_RECOVERY_CANCELLED,
    ReplayFamily.THINKING_BINDING: gn.GATEWAY_NOTICE_MODEL_SESSION_RECOVERY_CANCELLED,
}
#: The ``meta.notice`` token per labelled family and reason.
_LABELLED_CANCEL_TOKENS: dict[ReplayFamily, dict[str, str]] = {
    ReplayFamily.MODEL_ACCESS: {
        "rebound": gn.GATEWAY_NOTICE_FALLBACK_RETRY_CANCELLED_REBOUND,
        "superseded": gn.GATEWAY_NOTICE_FALLBACK_RETRY_CANCELLED_SUPERSEDED,
        "stopped": gn.GATEWAY_NOTICE_FALLBACK_RETRY_CANCELLED_STOPPED,
    },
    ReplayFamily.CONTENT_FILTER: {
        "rebound": gn.GATEWAY_NOTICE_FILTER_RETRY_CANCELLED_REBOUND,
        "superseded": gn.GATEWAY_NOTICE_FILTER_RETRY_CANCELLED_SUPERSEDED,
        "stopped": gn.GATEWAY_NOTICE_FILTER_RETRY_CANCELLED_STOPPED,
    },
}


def cancel_notice_token(family: ReplayFamily, revocation: ReplayRevocation) -> str:
    """The ``meta.notice`` token naming the wording :func:`cancel_notice` returns."""
    if family in _AUTO_CONTINUES:
        if revocation.superseded:
            return gn.GATEWAY_NOTICE_AUTO_CONTINUE_CANCELLED_SUPERSEDED
        if revocation.rebound:
            return gn.GATEWAY_NOTICE_AUTO_CONTINUE_CANCELLED_REBOUND
        return gn.GATEWAY_NOTICE_AUTO_CONTINUE_CANCELLED_STOPPED
    if family in _LABELLED_CANCEL_TOKENS:
        return _LABELLED_CANCEL_TOKENS[family][_cancel_reason_name(revocation)]
    return _FIXED_CANCEL_TOKENS[family]


def cancel_notice_meta(family: ReplayFamily, revocation: ReplayRevocation) -> dict[str, object]:
    """The row ``meta`` for the notice :func:`cancel_notice` returns."""
    return gn.gateway_notice_meta(cancel_notice_token(family, revocation))


def log_args(family: ReplayFamily, revocation: ReplayRevocation) -> tuple[Any, ...]:
    """The reason arguments a cancellation log line of *family* formats."""
    if POLICIES[family].log_flags:
        return (revocation.stop_moved, revocation.superseded, revocation.rebound)
    return (revocation,)


#: The record a family not keyed by entry starts with: queued under no binding,
#: before any Stop.
_UNKEYED_AT_START = _Record(entry_id="", session_key="", stop_gen=0, session_stop_gen=0)


class RecoveryReplays:
    """The armed replays of one slot, keyed by family.

    An entry family is armed while its record names a queue entry; arming one
    with an empty entry id disarms it. A ``many`` family keeps one record per
    waiting entry. A family not keyed by entry (the continuations) always has a
    record: it starts at zero counters and no binding, and is re-armed whenever
    one is queued or purged.
    """

    __slots__ = ("_records", "_claimed")

    def __init__(self) -> None:
        #: Each family's records by entry id, in the order they were queued.
        self._records: dict[ReplayFamily, dict[str, _Record]] = {
            family: {"": _UNKEYED_AT_START}
            for family, policy in POLICIES.items()
            if not policy.keyed_by_entry
        }
        #: The entry the last dispatch claimed, which its consume seam re-checks.
        self._claimed = ""

    def arm(
        self,
        family: ReplayFamily,
        *,
        entry_id: str,
        session_key: str,
        stop_gen: int,
        session_stop_gen: int,
        charged: str = "",
    ) -> None:
        """Record the replay *family* just queued.

        It replaces the family's earlier record, or joins the others of a ``many``
        family. ``stop_gen`` and ``session_stop_gen`` are the slot's and the
        session's Stop counts at enqueue; ``session_key`` is the binding the replay
        belongs to; ``charged`` is the retry counter it spent, if any.
        """
        policy = POLICIES[family]
        if policy.keyed_by_entry and not entry_id:
            self._records.pop(family, None)
            return
        if not policy.many:
            self._records.pop(family, None)
        self._records.setdefault(family, {})[entry_id if policy.keyed_by_entry else ""] = _Record(
            entry_id=entry_id,
            session_key=session_key,
            stop_gen=stop_gen,
            session_stop_gen=session_stop_gen,
            charged=charged,
        )

    def disarm(self, family: ReplayFamily, entry_id: str | None = None) -> None:
        """Forget *family*'s records, or only *entry_id*'s: it ran, was cancelled, or is gone."""
        if not POLICIES[family].keyed_by_entry:
            self._records[family] = {"": _UNKEYED_AT_START}
        elif entry_id is None:
            self._records.pop(family, None)
        else:
            self._records.get(family, {}).pop(entry_id, None)

    def armed(self, family: ReplayFamily) -> bool:
        """Whether *family* has a queued replay on record."""
        return bool(self._records.get(family))

    def entry_ids(self, family: ReplayFamily) -> tuple[str, ...]:
        """The queue entry ids *family*'s replays wait under, in the order they were queued."""
        return tuple(entry for entry in self._records.get(family, ()) if entry)

    def entry_id(self, family: ReplayFamily) -> str:
        """The one *family* entry a turn asks about: the claimed one, else the latest, or ``""``."""
        entries = self.entry_ids(family)
        if self._claimed in entries:
            return self._claimed
        return entries[-1] if entries else ""

    def take_charge(self, entry_id: str) -> str:
        """Forget the engine retry queued as *entry_id*; what it was charged, or ``""``."""
        record = self._records.get(ReplayFamily.ENGINE_RETRY, {}).pop(entry_id, None)
        return record.charged if record is not None else ""

    def let_run_now_pass(self, claim: int) -> None:
        """Keep the waiting engine retries through the Run now that claimed Stop count *claim*.

        A Run now ends the running turn with the machinery of a Stop, but it asks for a
        queued message, so it is no Stop of a retry that waits in the queue. Only a retry
        that no Stop had cancelled is kept, and a later Stop still cancels it: a new one
        moves the count again, and a second press makes this claim a hard kill, not ``soft``.
        """
        waiting = self._records.get(ReplayFamily.ENGINE_RETRY, {})
        for entry, record in waiting.items():
            if record.stop_gen == claim - 1:
                waiting[entry] = replace(record, stop_gen=claim, run_now_gen=claim)

    def expect_run_now_stop(self, session_key: str, count: int) -> Callable[[int], None]:
        """Keep those retries through the one Stop the Run now counts on *session_key*, now
        at *count*.

        Called before that Stop is sent, since the turn it ends can drain the queue while
        the send is still awaited. The caller hands the returned function the count it
        reads afterwards: with none counted, the retries are put back as they were.
        """
        waiting = self._records.get(ReplayFamily.ENGINE_RETRY, {})
        key = canonical_key(session_key)
        moved: dict[str, tuple[_Record, _Record]] = {}
        for entry, record in waiting.items():
            of_session = canonical_key(record.session_key or session_key) == key
            if record.run_now_gen and of_session and record.session_stop_gen == count:
                moved[entry] = (record, replace(record, session_stop_gen=count + 1))
                waiting[entry] = moved[entry][1]

        def settle(after: int) -> None:
            for entry, (before, expected) in moved.items():
                if after == count and waiting.get(entry) is expected:
                    waiting[entry] = before

        return settle

    def claim(self, consumed: Sequence[dict]) -> frozenset[ReplayFamily]:
        """The families whose replay this dispatch IS.

        A replay counts only when its entry drained alone: a merge that folds user
        input into the same dispatch is a correction, not the retry. One entry can
        carry several families -- a content-filter retry re-queued verbatim by
        another recovery keeps the retry identity -- so every match is returned.
        """
        self._claimed = str(consumed[0].get("id") or "") if len(consumed) == 1 else ""
        return frozenset(f for f in ENTRY_FAMILIES if self._claimed in self.entry_ids(f))

    def sweep(
        self, live_ids: Iterable[object], families: Iterable[ReplayFamily] = ENTRY_FAMILIES
    ) -> list[tuple[ReplayFamily, str]]:
        """Forget the records among *families* whose entry is not in *live_ids*.

        Another removal -- the admission sweep, a merge, a hard Stop's queue clear --
        can take a replay's entry without touching the ledger, and a later entry
        must not inherit its gate. Returns each forgotten family with the entry id
        it named, so the caller can re-arm the family's ``sweep_refunds``.
        """
        live = set(live_ids)
        swept: list[tuple[ReplayFamily, str]] = []
        for family in families:
            for entry in self.entry_ids(family):
                if entry not in live:
                    self.disarm(family, entry)
                    swept.append((family, entry))
        return swept

    def revalidate(
        self, family: ReplayFamily, live: LiveSlot, entry_id: str | None = None
    ) -> ReplayRevocation:
        """Whether *family*'s replay (*entry_id*'s, when given) is revoked by what
        happened since it was queued.

        Revoked when the slot is bound away from the session the replay was queued
        for, when a Stop moved the slot or session counter past the counts taken at
        enqueue or one is in flight, or when user input is waiting behind it; only a
        Stop counts for a family whose policy sets ``only_stop_revokes``. An
        empty recorded binding means none was taken and is never a rebind. An
        unarmed family reads as not revoked.
        """
        entry = self.entry_id(family) if entry_id is None else entry_id
        record = self._records.get(family, {}).get(entry)
        if record is None:
            return ReplayRevocation()
        only_stop = POLICIES[family].only_stop_revokes
        if POLICIES[family].session_count_of == "live":
            count_key = live.session_key
        else:
            count_key = record.session_key or live.session_key
        session_count = live.stop_count_for(count_key)
        return ReplayRevocation(
            rebound=(
                not only_stop
                and bool(record.session_key)
                and live.session_key != record.session_key
            ),
            stop_moved=(
                live.stop_generation != record.stop_gen or session_count != record.session_stop_gen
            ),
            stopping=live.stopping
            and not (live.soft and record.run_now_gen == live.stop_generation),
            superseded=not only_stop and live.user_input,
        )


def replays_of(slot: Any) -> RecoveryReplays:
    """*slot*'s ledger, attaching an empty one to a slot that has none yet.

    Every :class:`~kiro_crew.dashboard.state._ChatSlot` carries one from
    construction; a partially built slot or a test double gets one on first use.
    A slot that cannot hold one raises ``AttributeError``: a ledger it would not
    keep would drop every record armed on it, and with them the Stop and rebind
    checks.
    """
    replays = getattr(slot, "replays", None)
    if not isinstance(replays, RecoveryReplays):
        replays = RecoveryReplays()
        slot.replays = replays
    return replays
