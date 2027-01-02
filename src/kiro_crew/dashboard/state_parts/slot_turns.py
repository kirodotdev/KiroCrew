"""A slot's turn state: the queue and its task, admission, notes, approvals and trust.

The close fence, the live and deferred note buffers, the prompt queue and the
subagent delivery ledger, the running task and its generation, approval futures
and trust scope, question state and the stop machine fields.

Instance fields of ``_ChatSlot`` this module reads and writes:

Writes: ``_acp_client``, ``_active_turn_session_key``, ``_approval_futures``,
``_approval_instances``, ``_approval_stopped``, ``_background_waits``, ``_buffers``,
``_chunk_seq``,
``_close_recorded``,
``_closing``, ``_compacting``, ``_coordinator_approvals``, ``_cycle_reached_provider``,
``_dashboard_card_exempt``, ``_dashboard_card_identity``, ``_deferred_notes``,
``_desktop_ask``, ``_desktop_stopping``, ``_dropped_note_ids``, ``_embed_question_polled_at``, ``_file_changes``, ``_full_chat_waits``,
``_git_repo_touch_overflow``, ``_git_repo_touch_pending``, ``_git_repo_touch_terminal``,
``_git_repo_walk_pending``, ``_git_repo_walk_task``, ``_git_repos``, ``_git_repos_evicted``,
``_git_repos_evicted_overflow``, ``_git_repos_incomplete``, ``_git_repos_seeded``,
``_handed_over_ids``, ``_handoff_generation``, ``_handoff_mark``, ``_has_reader_flag``,
``_hook_continuation_depth``, ``_last_enqueue_ts``, ``_last_turn_auth_required``,
``_last_turn_awaiting_permission``, ``_last_turn_children_announced``,
``_linked_session_busy``, ``_linked_session_provider``, ``_lock``,
``_member_approval_seeded``, ``_member_approval_from``, ``_named_origins``, ``_on_card_event``, ``_on_message``,
``_on_question_retired``, ``_on_row``, ``_pending``, ``_preparing_count``, ``_preparing_texts``, ``_pending_consumers``,
``_pending_context``, ``_pending_release_deferred``, ``_pending_variants``,
``_question_pending``, ``_queue``, ``_queue_persist_inflight``, ``_queue_persist_owed``,
``_queue_commits``, ``_queue_persisted_raw``, ``_queue_repository``, ``_regenerate_target``,
``_rejection_reasons``, ``_replaced_turn_started_wall``, ``_responsive``, ``_side``,
``_restored_turn_marker``, ``_run_started_at``, ``_run_started_turns``, ``_run_started_wall``,
``_stop_check``, ``_stop_declined_at``, ``_stop_escalated_card_id``, ``_stop_event_id``,
``_stop_generation``, ``_stop_state_raw``, ``_stopped_generation``, ``_stopped_on``, ``_stopped_turn_ended``,
``_subagent_delivery_pending``, ``_swap_in_flight``,
``_synthesis_recheck``, ``_task``, ``_task_started_at``, ``_task_started_wall``, ``_trust``,
``_trust_reads``, ``_trust_scope``, ``_trusted_pattern_deadlines``, ``_trusted_patterns``, ``_turn_admission_reserved``,
``_turn_generation``, ``_turn_in_flight_anchor``, ``_turn_in_flight_generation``,
``_turn_in_flight_prompt``, ``_turn_lineage``,
``_turn_project_pin``, ``_turn_reply_mids``, ``_turns_started``, ``_unsent_resends``, ``_unstarted_generation``,
``_wake_starting_task``, ``_session_starting``,
``_window_swap_applying``, ``_window_swap_epoch``, ``credential_evidence``,
``event``,
``linked_session_key``, ``segment_message_id``, ``segment_raw_text``,
``segment_removed``, ``segment_shown_sha``.

A function whose first parameter is ``self`` is a ``_ChatSlot`` method: the
class binds it under the same name (``state_parts/chat_slot.py``), so it reads
and writes the slot's own fields and calls its siblings through ``self``.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import logging
import time
import traceback
import uuid
from collections.abc import Coroutine, Iterator
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Awaitable, Callable, NamedTuple

from kiro_crew.cron_service import run_mode
from kiro_crew.dashboard.slot_buffers import SlotBufferCoordinator
from kiro_crew.dashboard.slot_queue_repository import EMPTY_QUEUE_SIGNATURE, SlotQueueRepository
from kiro_crew.dashboard.state_parts.transcript_rows import append_and_surface, row_mid
from kiro_crew.external_message_contract import is_out_of_memory, with_out_of_memory
from kiro_crew.security.credential_sources import CredentialEvidence

if TYPE_CHECKING:
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
    from kiro_crew.dashboard.state_parts.dashboard_state import DashboardState
    from kiro_crew.subagent import SubagentDelivery

logger = logging.getLogger("kiro_crew.dashboard.state")


# Bounds on the persisted-record fallback the subagent panel rebuilds from when
# the in-memory manager does not know a run. Two numbers rather than one
# retention knob, because each defends a different failure:
#
# ``PERSISTED_SUBAGENT_REPLAY_KEEP`` bounds the BURST. Run folders accumulate
# faster than they are reclaimed, so an unbounded rebuild delivers one frame per
# folder the instant a client connects -- the cost
# ``SUBAGENT_REPLAY_BATCH_THRESHOLD`` absorbs downstream, met here at the source.
#
# ``PERSISTED_SUBAGENT_REPLAY_MAX_AGE_SECS`` bounds RELEVANCE, and is
# deliberately wider than the native terminal TTL above rather than sharing it.
# That TTL bounds cards inside one live session, where an hour is generous. This
# bound has to answer after the gateway process is replaced, and the gap between
# that restart and someone opening the tab is routinely longer than an hour --
# an hour here would leave the panel empty in the exact case the fallback exists
# to serve.
#
# It caps how far back the rebuild REACHES; what is still there to reach is the
# pruner's decision, not this one. ``prune_stale_tombstones`` keeps an abnormal
# ending for its ``max_age_days`` (a week) but reclaims a ``delivered`` folder
# after ``agent.subagent_result_ttl_secs`` (an hour by default). So a day covers
# the interrupted runs a restart leaves behind, which is this fallback's own
# case, while successes delivered longer ago have aged off disk by design and no
# bound here would bring them back.
PERSISTED_SUBAGENT_REPLAY_KEEP = 50


PERSISTED_SUBAGENT_REPLAY_MAX_AGE_SECS = 86_400.0


# Cap on a slot's queued-completion delivery ledger (see
# ``_ChatSlot.note_pending_subagent_delivery``). Well above any legitimate
# in-flight set — the slot queue itself is capped at 50 rows — so it only ever
# evicts entries left behind by rows that vanished from the queue without being
# consumed, and eviction merely defers those agents' cleanup to the next start.
_MAX_PENDING_SUBAGENT_DELIVERIES = 128


def _delivery_key(content: str) -> str:
    """Identity of a queued completion for delivery bookkeeping.

    A digest of the announce rather than the text itself: a wave digest runs to
    tens of kilobytes, and the ledger only needs to recognise the same announce
    again after a pre-consumption failure re-queues it verbatim under a new
    queue-entry id. Not a security boundary — nothing is authenticated by it.
    """
    return hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()[:32]


def _log_task_exception(task: asyncio.Task[Any]) -> None:
    """Log unhandled exceptions from fire-and-forget tasks.

    Shared by gateway._deliver_result and chat.py queue-drain paths.
    Short-circuits on cancelled tasks (task.exception() would raise CancelledError).
    Exception message is redacted to avoid leaking credentials/URLs to log sinks.
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        try:
            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            from kiro_crew.security import redact

            redacted_tb = redact(tb)
            logger.error("Background task failed:\n%s", redacted_tb)
        except Exception as redaction_err:
            # Include the redaction failure class so bugs in the redactor are visible,
            # without logging the raw traceback (which defeats the redaction contract).
            logger.error(
                "Background task failed (redaction error %s): %s",
                type(redaction_err).__name__,
                type(exc).__name__,
            )


# An arrival over this is refused, not admitted by evicting a seated entry
# the caller already holds a 200 for.
_MAX_PENDING_CONTEXT = 50
# Process-local replay guards outlive their queue seats: a stamped guard still
# answers a hydration that read the hold before the stamp, and an unstamped one
# holds back every twin until the write lands. Bound the registry independently
# of slot count, and evict the stamped ones first (_register_consumed_merge_contexts).
_MAX_CONSUMED_MERGE_CARDS = 512
# Live entries one source may hold in that queue. Shared by the /context and
# /note admission checks and by the turn that takes its session's note
# context from another slot, so one prompt is bounded as one queue is.
_MAX_CONTEXT_PER_SOURCE = 10


class _ConsumedMergeCard(NamedTuple):
    """One merge card's process-local replay guard.

    ``transcript`` is the key the card was consumed on, matched by file.
    ``stamped`` says its durable ``consumed`` stamp has been proven, which makes
    the guard the cheaper one to evict: it then only answers a hydration that
    read the hold before the stamp, where an unstamped guard is the whole
    protection until the write lands.
    """

    transcript: str
    stamped: bool = False


def context_entry_expired(entry: dict, now: float) -> bool:
    """True if a pending-context entry's TTL has elapsed.

    Shared by the drain, the per-source cap count, and the deferred-note
    promotion so they cannot disagree about which entries are still live. It
    lives here rather than in chat_runner because ``_ChatSlot`` itself needs it.
    """
    max_age = entry.get("maxAge")
    if max_age is None:
        return False
    return entry.get("injectedAt", 0) + max_age < now


def _note_authorized_elsewhere(stamped: object, live_session: str) -> bool:
    """True when note content records a session other than *live_session*.

    Reads the same ``session`` stamp off a pending-context entry or off a
    transcript row's ``meta``. Absent stamp means not note content that carries
    an authorizing session, so it is never dropped.
    """
    if not isinstance(stamped, dict):
        return False
    authorized = stamped.get("noteSession")
    return authorized is not None and authorized != live_session


def init_turns_fields(self: _ChatSlot) -> None:
    """Set this module's slot fields to their defaults (``_ChatSlot.__init__``)."""
    # Generation of the LOCAL turn ``chat_runner._run_chat`` durably admitted;
    # zero when no local turn is outstanding. Persisted beside the transcript
    # (``history_turn_state``) before provider dispatch and removed after teardown, so a process that
    # dies mid-turn leaves it on disk and every restore path converts it into
    # the interruption row the transcript shape alone cannot prove -- partial
    # assistant text followed by completed tool rows and no error row looks
    # exactly like a finished answer once the process is gone.
    self._turn_in_flight_generation = 0
    # A copy of the row that opened the in-flight turn, for readers in this
    # process. The row itself is saved when the turn starts. None when no turn
    # is in flight.
    self._turn_in_flight_prompt = None
    # Which rows that turn is anchored to (``turn_marker._turn_anchor``), persisted
    # with the generation: a restore reads a turn whose rows are not in the
    # transcript, or have a finished turn after them, as over.
    self._turn_in_flight_anchor = None
    # The generation and opening-row identity a restore read from a marker that
    # outlived its process (the dispatcher's own evidence that the restart cut
    # that turn), kept for readers that run after the restore clears the marker.
    self._restored_turn_marker = None
    self._buffers = SlotBufferCoordinator()
    self._queue_repository = SlotQueueRepository(
        id_provider=lambda: uuid.uuid4().hex[:12],
        timestamp_provider=lambda: datetime.now(timezone.utc).isoformat(),
        delivery_key=lambda content: _delivery_key(content),
        max_pending_deliveries=lambda: _MAX_PENDING_SUBAGENT_DELIVERIES,
    )
    # Admission fence while slot deletion spans monitor retirement and history
    # I/O. A DEPTH: two retractions can overlap on one slot, and each must
    # release only its own acquisition (see ``begin_close``).
    self._closing = 0
    # See ``note_close_recorded`` and ``metadata_line.keeps_own_close``.
    self._close_recorded = False
    # The queued messages a hand-over of this slot counted, so it tells the person about
    # those it lost (``handover_drain._owed_prompts_lost_on_line``); None without one.
    self._handed_over_ids = None
    # This turn's tool results, reduced to sources and credential
    # fingerprints, so a credential in the reply can name where it came
    # from. Memory only and cleared at every turn start; see
    # ``security.credential_sources``.
    self.credential_evidence = CredentialEvidence()
    # The current segment's text as the model wrote it, before any
    # redaction. The run loop redacts each streamed delta on its own, which
    # can leave pieces of a value a delta boundary cut; the flush saves THIS
    # copy redacted as one text instead (``chat_turn.segment_flush._redact_segment``).
    # Memory only, never persisted, dropped at each flush.
    self.segment_raw_text = ""
    # The hash of the same segment as it streamed (each delta after its own
    # redaction), and each value that redaction replaced, with its tag. The
    # flush saves the raw copy redacted as one text only when the hash
    # proves it is the copy of the streamed text, and withholds it when it
    # still holds one of these values (``chat_turn.segment_flush._redact_segment``). Memory only,
    # dropped with the raw copy.
    self.segment_shown_sha = hashlib.sha256()
    self.segment_removed = {}
    # The backend's id for the model message the current segment's text came
    # from (the last one seen). Written onto the segment's row as
    # ``meta["native_message_id"]`` at the flush, which drops it.
    self.segment_message_id = ""
    self._task = None
    # A send reserved the next turn and is between admission and dispatch.
    self._turn_admission_reserved = False
    self._desktop_stopping = False
    self._desktop_ask = None
    self._named_origins = ()
    # Monotonic publication history for turn ownership. ``task`` returns to
    # None after teardown, so consumers that span awaits cannot distinguish
    # "stayed idle" from "ran and finished" by comparing task references.
    self._turn_generation = 0
    # When the running run's first turn started (``run_clock.now()``); None
    # between runs. Stamped by the ``task`` setter, cleared by the run's final
    # ``chat_done``.
    self._run_started_at = None
    # ``run_clock.wall_now()`` read with that stamp; None while unstamped.
    self._run_started_wall = None
    # ``_turns_started`` at that stamp; -1 (never equal to it) while unstamped.
    self._run_started_turns = -1
    # When the task holding the slot was set (``run_clock.now()``); None while
    # none is. A person's message restamps the run from it at the dispatch gates.
    self._task_started_at = None
    # ``run_clock.wall_now()`` read with that stamp; None while none is.
    self._task_started_wall = None
    # The start of the turn the task the ``task`` setter last replaced ran, which
    # that turn's own retry keeps (``_ChatSlot.turn_started_wall``).
    self._replaced_turn_started_wall = None
    # ``(generation, first generation)`` of the latest dispatch that was a turn's
    # own retry (``queue_drain``), so it counts as that turn, not a new one.
    self._turn_lineage = (0, 0)
    # The ``_turn_generation`` of a dispatch that ended without starting its
    # turn (``turn_dispatch.mark_turn_unstarted``), so no tail hands off the
    # queue a send built behind it; its done callback does
    # (``chat_turn.queue_cycle._hand_off_unstarted_turn``). -1: none, since a
    # published ``task`` is generation 1 or later.
    self._unstarted_generation = -1
    # The ``_turn_generation`` of the turn a person's Stop ended (-1: none), so Resume
    # all does not continue it (``crew_pause.note_stop``).
    self._stopped_generation = -1
    # A pause cut this slot's work and no turn has carried it on yet (``pause_cut_note``).
    self._pause_cut_owed = False
    # False while the turn that Stop named still runs on the linked session, whose next
    # turn does not move ``_turn_generation`` (``crew_pause.stopping``).
    self._stopped_turn_ended = True
    # Reads the engine that turn ran on (a weak reference); None when it was not a turn on
    # the linked session. A forced Stop retires that session and reports no end.
    self._stopped_on = None
    # Whether that Stop still names the last turn; None until one is accepted. Writes of
    # the pause file read it (``crew_pause._with_stops``).
    self._stop_check = None
    # Waits for a background-turn permit in flight on this slot
    # (``DashboardState.run_background_turn``); the row's ``background_queued``.
    self._background_waits = 0
    # The ``_turn_generation`` of the turn that last opened its stream to the
    # engine (-1: none has, for the same reason as above), and the future the
    # session's background helpers wait on until the running turn does
    # (``dashboard/prompt_handoff.py``); None while nothing waits.
    self._handoff_generation = -1
    self._handoff_mark = None
    # How many turns have passed every dispatch gate (``_turn_dispatch_gates``),
    # so a reader can tell whether one ran since it looked (Resume all).
    self._turns_started = 0
    # Memory only, never saved or hydrated, so a transcript row cannot claim a resend.
    self._unsent_resends = None
    # The turn a structured monitor wake started, until the runner accepts it
    # and the wake's ``nudge`` row is written. Until then the transcript cannot
    # say who opened the running turn, so the projection's ``wake_starting``
    # says it. A refused wake leaves its finished task here, which matches no
    # later ``task``.
    self._wake_starting_task = None
    # The running turn waits for a slow session start (``slot_preparing.slow_start_shown``).
    self._session_starting = False
    # The directory the running turn's process works in, with the
    # ``_turn_generation`` it belongs to. A project pick made mid-reply moves
    # ``project`` at once, so the summary's ``turn_project`` reads this
    # instead; a pin from an earlier generation names no running turn.
    self._turn_project_pin = None
    # Wire seq of the newest chat_chunk this slot has emitted, across turns:
    # the counter never restarts, so a client's replay floor (the seq its
    # transcript already holds) orders every later chunk above it without
    # knowing where one turn ended and the next began.
    self._chunk_seq = 0
    self.event = asyncio.Event()
    self._pending = []
    # Number of readers currently treating ``_pending`` as their delivery
    # queue -- see ``pending_consumer``. Zero means a row left in the queue
    # can never reach a client, which is what makes releasing it safe.
    self._pending_consumers = 0
    # Set when a release was ASKED FOR and refused because a consumer held
    # the queue. Without it the refusal is silent and final: the turn-end
    # purge never runs again for that slot, so the rows it declined to drop
    # outlive every consumer and the leak survives its own fix.
    self._pending_release_deferred = False
    # Which stream reads ``_pending`` now, and, by epoch, what each replaced
    # stream's turn left for it (``slot_buffers.drain_stale_pending``).
    self._stream_epoch = 0
    self._stream_handoffs = {}
    self._queue = []  # [{"id": uuid, "content": str}, ...]
    # Signature of the durable queue value this slot's last committed save
    # wrote (see slot_queue_repository.queue_persist_signature). Drift
    # between it and the live queue is what tells the periodic flush a
    # queued prompt is not on disk yet, so durability does not depend on
    # every queue mutation site remembering to mark the slot dirty. Starts
    # at the EMPTY signature: a slot with nothing queued owes no write, and
    # an unnecessary save would rewrite the transcript and invalidate every
    # cache keyed on its mtime.
    self._queue_persisted_raw = EMPTY_QUEUE_SIGNATURE
    self._queue_commits = 0  # Only moves forward: see ``_queue_persisted_sig``
    # Single-flight for the immediate queue write (``start_queue_persist``).
    # Loop-affine: set on the event loop, cleared in the future's done
    # callback, which the loop also runs. The executor thread doing the save
    # never reads either one, so they need no lock.
    self._queue_persist_inflight = False
    self._queue_persist_owed = False
    # Newest enqueue instant, read only while ``_queue`` is non-empty — see
    # ``_note_enqueue``.
    self._last_enqueue_ts = ""
    self._approval_futures = {}  # type: ignore[type-arg]
    # Bind the host permission-row identity to the exact future, not the
    # connection-scoped request id that a reconnect can reuse.
    self._approval_instances = {}
    # Approval ids a STOP rejected, rather than a person. A stop resolves the
    # future with an ordinary "rejected", so the runner cannot tell the two
    # apart at the point it records the decision, and its ledger entry would
    # name a person who never answered. The id is added where the stop
    # resolves the future and removed where the runner reads it, so nothing
    # accumulates and a later human rejection on this slot cannot inherit the
    # attribution. Ids rather than a flag, for exactly that reason.
    self._approval_stopped = set()
    # The reason a person typed with a rejection, keyed by request id and bound
    # to the exact future it answered, so a reused id cannot inherit it. Written
    # where the rejection is accepted and taken where the runner reads it.
    self._rejection_reasons = {}
    # Open cards whose turn went on, by request id, and the answers that came after
    # it, by the call they are for. In memory only (``dashboard/deferred_approvals``).
    self._deferred_approvals = {}
    self._late_answers = {}
    self._card_answers_out = 0  # answers the agent is still to be told
    self._cards_refused = 0  # those cards that ended with no yes, ever
    self._trust = False  # auto-approve tools for this slot
    # True when ``_trust`` came from a Crew Mode conductor's approval card
    # ("Trust this crew member"). It covers what any Trust does, the sessions this slot
    # creates included (``approval_posture.trust_carries``); the mark keeps it out of
    # the modes a restart restores. Any direct trust of this slot clears it.
    self._trust_card_scoped = False
    # True only while ``_trust`` is the one the machine owner set from their own
    # dashboard (mode picker or a card's Trust press). Every other writer of
    # ``_trust`` (an app, a cron, a teammate, inheritance) leaves it False. A restart
    # restores only the owner's own Trust, and keeps it (``chat_trust_restart``).
    self._trust_owner_set = False
    # The mode is the chat's own pick, not All chats (the chats record keeps an own Normal).
    self._mode_own_pick = False
    # The mode the owner picked in this chat (``mode_scope.keep_own_mode``), "" once anything
    # else wrote its mode. A Bot's chat is kept over a restart only while it holds this one.
    self._own_mode = ""
    # In an Ask Kiro Crew chat, what it goes on with after the app's Quit (``chat_trust_restart``):
    # Approve for me given as it was made (``seed_panel_chat``) or picked in it, for as long as
    # the chat is in it; "" for nothing. None in any other chat.
    self._panel_mode = None
    # SafetyOverride scope key holding an EXPIRING, SEL-audited auto-approve
    # grant, for an unattended app worker with no human present to click
    # "trust this session". Empty on an ordinary session, and empty is what
    # makes the approval path ignore it entirely. Never a substitute for
    # ``_trust``: this names where the live decision is held, it is not itself
    # the decision — ``safety_override().is_scope_active()`` is.
    self._trust_scope = ""
    self._trust_reads = False  # auto-approve read-only bash commands
    # True while this slot's posture (``_trust`` / ``_trust_reads``) is the one its
    # creator handed it, at birth or by a later change on the creator
    # (``approval_inheritance``). A person setting this slot's own mode clears it,
    # and from then on the creator's changes leave this slot alone.
    self._posture_inherited = False
    # A crewmate thread took its profile's approval mode (members handler).
    self._member_approval_seeded = False
    # The newest profile value it was compared with or put on (``crewmate_approval``);
    # None: it takes none from the file.
    self._member_approval_from = None
    self._trusted_patterns = set()  # session-scoped fnmatch globs
    # Timed command-scoped grants, kept apart from ``_trusted_patterns`` so
    # no other writer of that set can end or extend one. Each maps a pattern
    # to its deadline and is pruned at the first decision after it passes.
    # In memory only, so a restart drops timed grants along with every other
    # grant on the slot.
    self._trusted_pattern_deadlines = {}
    # Deny-rule refusal keys a person overrode "for this session" on the
    # dashboard approval card (``kiro_crew.dashboard.deny_override``). In memory
    # only, never persisted and never written to ``denied_commands.json``: it
    # ends with this slot or a gateway restart.
    self._deny_waivers = set()
    # The kinds of card a person said yes to under Trust, for the rest of the session
    # (``kiro_crew.dashboard.session_approvals``). In memory only, as those keys are.
    self._session_approvals = set()
    # Depth of the current unbroken Stop-hook continuation run: 0 on a normal
    # turn, incremented on each consecutive hook-continuation turn, reset by
    # any turn that is not a hook continuation. Surfaced to Stop hooks as
    # `hook_continuation_count` for diagnostics or stricter hook-owned limits.
    self._hook_continuation_depth = 0
    # Depth of the current unbroken run of tool-refusal recovery turns, counted
    # like ``_hook_continuation_depth``. Bounds the recoveries a transport-made
    # refusal is owed (``chat_turn.tool_approval._fold_host_refusals``).
    self._refusal_recovery_depth = 0
    # Callback for broadcasting messages via global SSE
    self._on_message = None
    # Every appended row, RECORDED rather than rendered: Callable[[str,
    # dict], None] | None, wired by DashboardState like _on_message. Kept
    # apart from it deliberately — _on_message is the SSE delivery hook and
    # is skipped for a row some other surface already rendered (a user row
    # the composer echoed optimistically) or for a slot with its own HTTP
    # stream reader. Neither says anything about whether the row happened,
    # so a durable record hung off that hook loses exactly the rows a
    # person typed.
    self._on_row = None
    self._on_card_event = None
    self._dashboard_card_identity = uuid.uuid4().hex
    #: Set on a throwaway API slot that no person follows, so automatic
    #: cards never spend the shared budget on it.
    self._dashboard_card_exempt = False
    # Announce stateless question cards this slot retires, so every client
    # drops them: Callable[[str, list[str]], None] | None, wired by
    # DashboardState like _on_message. A retirement that only mutates state
    # is invisible to a second window, and to a /pending response already in
    # flight — either would re-render a card whose answer has been sent.
    self._on_question_retired = None
    # Live ApprovalCoordinator records owned by this slot, wired by
    # DashboardState like _on_message. A sub-agent spawn gate or a tool
    # approval inside a running sub-agent parks its future on the STATE
    # registry, never on _approval_futures, so the projection has to ask
    # the state to learn that this slot is waiting.
    self._coordinator_approvals = None
    # ``full_chat_waits.needs_full_chat`` bound to the state, wired like
    # _coordinator_approvals: the cards, guides and asks it reads are not on the slot.
    self._full_chat_waits = None
    # The linked session's turn-lease probe (``SessionManager.is_busy``), wired
    # by DashboardState like _coordinator_approvals. A channel-born slot's
    # turns usually run on the channel path, which holds that lease and never
    # sets this slot's task; ``linked_turn_running`` reads it through this.
    self._linked_session_busy = None
    # The linked session's live engine (``DashboardState.linked_session_provider``).
    self._linked_session_provider = None
    self._has_reader_flag = False  # True when HTTP SSE stream is draining
    # True while the session manager runs an automatic compaction on this
    # slot's session. Written by the compacting observer wired in
    # ``wire_session_compact_callback`` and read by the slot projection, so
    # the composer can show the compaction while it runs and the Stop button
    # can warn before a press that would fail it. Not persisted:
    # a compaction never outlives the gateway process.
    self._compacting = False
    # Background assistant messages being prepared for this slot outside any
    # turn (``dashboard.slot_preparing``). A count, so two producers on one
    # slot cannot clear each other's indicator. Not a turn and not persisted:
    # the work it marks dies with the gateway process.
    self._preparing_count = 0
    # Each open span's (caption, language), newest last (empty: the client's own).
    self._preparing_texts = []
    # Monotonic time of the last cooperative Stop this slot DECLINED because
    # its session was compacting; 0.0 when none. Kept apart from
    # ``_stop_state`` on purpose: that machine is read by the queue drain as
    # "a stop is in progress" and persists a "Session reset" row on it, and a
    # declined Stop stopped nothing. What the marker buys is the escape
    # hatch: a press that lands within ``STOP_DECLINED_ESCALATION_SECS`` of
    # a decline is the user's second press and escalates to the force stop.
    self._stop_declined_at = 0.0
    self._stop_state_raw = "idle"  # 'idle' | 'soft_pending' | 'killing'
    # Monotonic count of stop INITIATIONS (idle → active edges of
    # _stop_state). Teardown resets _stop_state back to "idle" but never
    # touches this, so long-running decision points (the poisoned-
    # conversation canary probe) can capture it before a wait and detect
    # a Stop that fired AND resolved during the wait — re-reading
    # _stop_state alone would miss it (the exact race documented in
    # chat_handlers._make_stop_resolver).
    self._stop_generation = 0
    self._stop_event_id = None  # transcript message id for in-flight stop
    # Id of the stop card the user escalated to a hard kill, or None. Kept
    # separate from `_stop_state` because turn teardown resets that back to
    # "idle" (see the `_stopping` setter below), which would erase the
    # escalation and let a late cooperative ack relabel the card as a clean
    # stop. Holds an id rather than a bool so the marker cannot leak onto a
    # later card: a boolean left set would make the NEXT card's cooperative
    # ack defer to a hard callback that never fires, stranding it at
    # "stopping". A later press usually mints a fresh uuid, so a stale id
    # stops matching on its own — with ONE exception: a press that finds a
    # same-turn orphan RE-ARMS that card under its existing id
    # (chat_handlers._open_stop_event_card), so that path clears
    # this marker explicitly, and per-attempt identity for the resolver
    # callbacks is carried by `_stop_generation` above, not by the card id.
    self._stop_escalated_card_id = None
    # Set by _run_chat's teardown to that turn's ACP auth-required outcome.
    # The completion-sound gate reads it: a queue held for post-login resume
    # does not count as the session continuing.
    self._last_turn_auth_required = False
    # Whether a turn of the current queue cycle reached a provider (it opened
    # its stream). Set by each turn's tail, read and cleared where the cycle
    # ends (``_finish_queue_cycle``): only such a cycle has a reply to title
    # and summarize, however many local commands or cancelled replays it
    # also ran.
    self._cycle_reached_provider = False
    # The exit record (``_TurnExit``) of the dashboard runner, set by its exit
    # guard for the runner's whole turn and compare-and-cleared there, so an
    # older runner cannot clear a successor's. A Stop that finds no provider
    # turn to cancel reads the record's ``reached_provider`` to tell a turn
    # still preparing from a dispatched one, and ends only the former
    # (``turn_stop._cancel_preparing_runner``), clearing the record first.
    self._preparing_turn = None
    # Queued sub-agent completions whose delivery tombstone is still owed:
    # queue-id -> the agent ids whose ``result.txt`` that row promises. A
    # completion routed into a BUSY slot is queued, so the parent's context
    # does not contain it until the row drains; the run loop therefore skips
    # its own ``mark_delivered`` and the drain settles these instead, so the
    # retention TTL is measured from consumption rather than from run
    # completion. See ``take_pending_subagent_deliveries``.
    self._subagent_delivery_pending = {}
    self._pending_context = []
    self._inflight_merge_contexts = []
    self._desktop_run = ()
    self._deferred_notes = []
    # Note ids whose remaining delivery obligation ended without a row-based
    # retirement: rebind drops and committed plain notes restored from disk.
    # The next full save removes their durable hold entries unconditionally.
    self._dropped_note_ids = set()
    # Regenerate feature: variants pending attachment to next finalized assistant message
    self._pending_variants = []
    # The previous reply a running Regenerate will replace at its turn end
    # (``chat_turn.regenerate_swap``); ``None`` outside a Regenerate.
    self._regenerate_target = None
    # Committed Regenerate swaps, so a save whose window copy predates one
    # re-takes it instead of writing the old reply back.
    self._window_swap_epoch = 0
    self._swap_in_flight = False
    self._window_swap_applying = None
    self._lock = asyncio.Lock()
    self._file_changes = (
        []
    )  # [{path, content, canonical_path, pending_str_replace?}] before-snapshots per turn for chips
    # Real roots of the git repositories this session's tool calls worked
    # in, oldest to newest touch (``git_repo_touches``). In memory only:
    # ``_git_repos_seeded`` records whether the transcript's file-change rows
    # have been folded in yet, which is how a restored slot gets its list
    # back after a gateway restart.
    self._git_repos = []
    # Distinct roots the cap dropped and not held now (bounded), plus how
    # many older evicted roots are kept only as a count.
    self._git_repos_evicted = []
    self._git_repos_evicted_overflow = 0
    self._git_repos_seeded = False
    # Sticky loss of executed path evidence, separate from counted roots.
    self._git_repos_incomplete = False
    # Turn-local proposal eviction: only an untracked executed result can
    # promote this uncertainty to the sticky listing flag.
    self._git_repo_touch_overflow = False
    # Proposed calls retain only bounded raw candidate strings and a loss
    # bit until their successful terminal result. Never persisted.
    self._git_repo_touch_pending = {}
    # Bounded terminal receipts for a result whose first paths arrive in
    # its following refinement event, including receipts that forbid a touch.
    self._git_repo_touch_terminal = {}
    # Executed paths queued for this slot's one repository walker and the
    # walker task itself: resolution runs off the runner's event path.
    self._git_repo_walk_pending = []
    self._git_repo_walk_task = None
    # ``meta.mid`` of every reply row the runner in flight appended this
    # turn (``chat_runner._flush_segment`` / ``_persist_partial_reply``).
    # ``_flush_file_changes`` attaches the turn's chips only to one of these
    # rows: an assistant row another writer injects into the live window
    # mid-turn (a workflow or sub-agent completion) is never this turn's
    # reply, whatever its position. Reset where the turn's start is captured.
    self._turn_reply_mids = []
    # The turn-end file-change flush while it runs off the loop
    # (``_flush_file_changes_off_loop``), so a close that gave up waiting
    # for the cancelled turn can still drain it before archiving.
    self._file_changes_flush = None
    self.linked_session_key = ""  # when set, _run_chat uses this as session key
    # Where the turn CURRENTLY in flight actually started, as opposed to
    # where the slot would route a new one. The two diverge whenever the
    # routing above is reassigned on a live slot — a cron injection binds an
    # existing slot to ``cron:<id>`` with no ``running`` gate — and a cancel
    # must address the turn, not the routing. Runtime-only: never persisted,
    # never serialized, empty after a restart, and ``_run_chat`` is its sole
    # lifecycle owner (installed once the turn is committed, cleared after
    # its session is released).
    self._active_turn_session_key = ""
    # The TRANSCRIPT this turn authorized, captured beside the identity above:
    # an unbound channel slot resolves a different key on each side.
    self._active_turn_history_key = ""
    # Process-local human priority; queue/history metadata cannot restore it.
    self._responsive = None
    self._side = None
    # Live inner AcpClient for the in-flight turn, published by _run_chat at
    # turn start and cleared in _turn_release_handles (chat_turn/turn_entry.py).
    # Lets a concurrent request (the dashboard steer handler) reach the running
    # session's client to inject a mid-turn steer. None when idle.
    self._acp_client = None
    # Hang-attribution snapshot stashed by _turn_release_handles just before
    # _acp_client is dropped; read by finish_turn_task when the dashboard
    # ceiling cut the turn (kirocrew.turn.timeout.cause).
    self._last_turn_awaiting_permission = False
    self._last_turn_children_announced = False
    # No Crew Mode dispatch notice written on this slot yet. Stamped with the
    # ``_turn_generation`` whenever one is written, so a turn's later dispatches
    # write no second notice (crew_dispatch_notice.py). -1 never equals a real
    # generation, so the first dispatch of the first turn always writes.
    self._crew_dispatch_notice_turn_gen = -1
    # Agent questions this slot has not answered yet, keyed by the ask's
    # identity: ``{card_id: {"ts": float, "blocking": bool}}``, empty when the
    # agent is not waiting on anything.
    #
    # A question card is a websocket broadcast with no transcript row, so
    # without this record the only surface that knows the agent is waiting is
    # the browser tab that happened to receive the card — a reload, a second
    # window, or the sessions board sees a quiet, finished-looking session.
    #
    # A MAP rather than one slot-wide record because asks overlap: a single
    # field let a second ask overwrite the first, and then whichever resolved
    # first cleared the only record while the other was still parked. Each ask
    # owns its own entry and retires exactly that one. ``blocking``
    # distinguishes an ask_question HTTP round-trip (the turn is parked on the
    # answer) from a stateless card (the turn has ended and the answer arrives
    # as the next message) — the difference between "the agent is stuck" and
    # "the agent is done and asked you something", and which entries a user
    # message may retire.
    self._question_pending = {}
    # When an app embed last polled the cards above (``note_embed_poll``); None until then.
    self._embed_question_polled_at = None


def begin_close(self: _ChatSlot) -> None:
    """Fence new monitor admission before teardown reaches its first await.

    A DEPTH, not a flag, because more than one retraction can be in flight on
    the same slot: a close the person asked for suspends inside its wait for
    guarded history writes, and the bulk stale-slot sweep can reach the same
    slot while it is suspended. With a shared flag, whichever of them finished
    first cleared the fence for both, and the other's remaining awaits then ran
    unfenced -- which is exactly the window the fence exists to close, since
    the dispatch-seam re-reads that are the last line of defence read this
    value.

    Counting instead means each holder releases only its own acquisition, so
    the fence stays up until the last retraction lets go.
    """
    self._closing += 1
    if self._synthesis_recheck is not None:
        self._synthesis_recheck.cancel()
        self._synthesis_recheck = None
    if self._responsive is not None:
        # A responsive steer's grace timer may not outlive its slot.
        self._responsive.cancel_grace()


def cancel_close(self: _ChatSlot) -> None:
    """Release THIS holder's admission fence when teardown leaves the slot live.

    Floors at zero so an unmatched release cannot make the count negative and
    leave a later ``begin_close`` reading as not-closing.
    """
    self._closing = max(0, self._closing - 1)


def note_close_recorded(self: _ChatSlot) -> None:
    """Mark this slot's close committed; the archive calls it under the transcript lock."""
    self._close_recorded = True


def push_wire_frame(self: _ChatSlot, cls: str, content: str) -> None:
    """Queue an ephemeral frame for live SSE readers only."""
    self._buffers.push_wire_frame(self, cls, content)


def drain(self: _ChatSlot) -> list[dict[str, str]]:
    """Return and clear pending messages."""
    return self._buffers.drain(self)


def _retry_deferred_release(self: _ChatSlot) -> int:
    """Retry a release refused while a delivery consumer was attached."""
    return self._buffers.retry_deferred_release(self)


@contextlib.contextmanager
def pending_consumer(self: _ChatSlot) -> Iterator[None]:
    """Hold the pending list as an attached delivery queue for the block."""
    with self._buffers.pending_consumer(self):
        yield


def release_pending_chunks(self: _ChatSlot) -> int:
    """Release chunk rows unless a live consumer still owns the queue."""
    return self._buffers.release_pending_chunks(self)


def purge_chunks(self: _ChatSlot) -> int:
    """Drop finalized stream chunks from the transcript and live queue."""
    return self._buffers.purge_chunks(self)


def has_pending_context_seat(self: _ChatSlot) -> bool:
    """True if one more entry fits the queue's seat ceiling.

    Counts live entries, each held note's context half, and each merge-card
    context a running turn has taken (``_inflight_merge_contexts``), because the
    deferred-note flush promotes that half into this same queue and a turn that
    does not land puts its merge cards back at the front -- without the
    reservation a later arrival takes a seat one of them needs.
    """
    now = time.time()
    seats = sum(1 for e in self._pending_context if not context_entry_expired(e, now))
    for note in self._deferred_notes:
        ctx = note.get("context")
        if isinstance(ctx, dict) and not context_entry_expired(ctx, now):
            seats += 1
    seats += sum(
        1 for entry in self._inflight_merge_contexts if not context_entry_expired(entry, now)
    )
    return seats + 1 <= _MAX_PENDING_CONTEXT


def append_pending_context(
    self: _ChatSlot, entry: dict[str, Any], *, own_note: bool = False
) -> bool:
    """Append one built context entry, pruning expired ones and refusing overflow.

    Returns whether the entry was seated. Shared by /context, /note and the
    deferred-note promotion, so the three cannot drift on the ceiling. Expired
    entries are pruned first, which is what frees capacity; an entry that still
    does not fit is refused rather than evicting a live one, and one that arrives
    already expired is dropped rather than seated.

    Every caller must branch on the return: seating is the only thing that makes
    the entry reachable by the drain, so ignoring a ``False`` acknowledges content
    the turn will never see.

    *own_note*: the caller is Kiro Crew and wrote the text itself, with no person there. The
    caller says so; the entry's ``source`` is any sender's to choose.
    """
    now = time.time()
    # A held note's maxAge can elapse while its turn runs, so an entry can
    # arrive dead; seating it would take a seat from a live one.
    if context_entry_expired(entry, now):
        return False
    self._pending_context[:] = [
        e for e in self._pending_context if not context_entry_expired(e, now)
    ]
    # NO DEDUPLICATION, DELIBERATELY: identical content posted twice on purpose is
    # legitimate, and collapsing it would drop context already answered 200.
    if not self.has_pending_context_seat():
        return False
    self._pending_context.append(entry)
    # Text for the chat: what a routine lent it is over. The routine's own request is queued
    # before it lends anything.
    if not own_note:
        run_mode.take_back(self.key)
    return True


def drop_foreign_authorized_notes(self: _ChatSlot) -> int:
    """Drop note content whose authorization belongs to another session."""
    return self._buffers.drop_foreign_authorized_notes(
        self,
        authorized_elsewhere=_note_authorized_elsewhere,
        logger=logger,
    )


def deferred_context_count(self: _ChatSlot) -> int:
    """Held notes whose context half has not reached the queue yet."""
    return self._buffers.deferred_context_count(self)


def flush_deferred_notes(
    self: _ChatSlot,
    *,
    markers_only: bool,
    hold_markers: bool = False,
    broadcast: bool = True,
    retain: bool | None = None,
) -> int:
    """Flush held notes in order, restoring the unwritten suffix on failure.

    ``markers_only`` has no default ON PURPOSE: the hold carries two element
    classes with opposite release policies, and neither wrong choice fails
    visibly, so a new seam must state which class it releases.
    """
    return self._buffers.flush_deferred_notes(
        self,
        logger=logger,
        markers_only=markers_only,
        hold_markers=hold_markers,
        broadcast=broadcast,
        retain=retain,
    )


def register_approval(
    self: _ChatSlot, request_id: str, future: asyncio.Future[str], permission_row: dict
) -> None:
    from kiro_crew.dashboard import deferred_approvals  # circular: reads through state

    if request_id in self._approval_futures:
        deferred_approvals.retire(self, request_id)
    self._approval_futures[request_id] = future
    self._approval_instances.pop(request_id, None)
    mid = row_mid(permission_row)
    if mid:
        self._approval_instances[request_id] = (future, mid)
    # A code-channel conductor's worker: its channel's work board shows the wait
    # while it lasts and clears it when answered (one dict lookup otherwise). The
    # board is a bystander here: nothing it does may fail the registration, so a
    # future without done-callbacks (a test double) only skips the clearing hop.
    from kiro_crew.slack.code_channels.board import note_session_turn

    note_session_turn(self.key)
    # A code channel's own session: the channel shows suspended while it waits.
    # A bystander as well: nothing it does may fail the registration.
    try:
        from kiro_crew.slack.code_channels.status import note_approval as _note
    except Exception:  # pragma: no cover - a broken install must not block approvals
        _note = None  # type: ignore[assignment]
    note_approval = _note
    if note_approval is not None:
        note_approval(self.key, pending=True, request_id=request_id)
    add_done = getattr(future, "add_done_callback", None)
    if callable(add_done):
        add_done(lambda _done: note_session_turn(self.key))
        if note_approval is not None:
            add_done(lambda _done: note_approval(self.key, pending=False, request_id=request_id))


def approval_instance(self: _ChatSlot, request_id: str, message: dict | None = None) -> str | None:
    instance = self._approval_instances.get(request_id)
    if (
        instance is not None
        and self._approval_futures.get(request_id) is instance[0]
        and not instance[0].done()
        and (message is None or row_mid(message) == instance[1])
    ):
        return instance[1]
    return None


def unregister_approval(self: _ChatSlot, request_id: str, future: asyncio.Future[str]) -> bool:
    owned = self._approval_futures.get(request_id) is future
    if owned:
        self._approval_futures.pop(request_id)
    instance = self._approval_instances.get(request_id)
    if instance is not None and instance[0] is future:
        self._approval_instances.pop(request_id)
    return owned


def set_rejection_reason(
    self: _ChatSlot, request_id: str, future: asyncio.Future[str], reason: str
) -> None:
    """Keep *reason* for the rejection of *future*, until the runner takes it."""
    self._rejection_reasons[request_id] = (future, reason)


def take_rejection_reason(self: _ChatSlot, request_id: str, future: asyncio.Future[str]) -> str:
    """The reason kept for *future*'s rejection, removed; ``""`` when none was."""
    kept = self._rejection_reasons.get(request_id)
    if kept is None or kept[0] is not future:
        return ""
    del self._rejection_reasons[request_id]
    return kept[1]


def mark_permission_resolved(self: _ChatSlot, approval_id: str, decision: str = "approved") -> None:
    """Update the matching stored permission row without marking it dirty."""
    self._buffers.mark_permission_resolved(self, approval_id, decision)


# ── Queue helpers (dict-based queue items) ──


def enqueue_or_run_prompt(
    self: _ChatSlot,
    prompt: str,
    run_chat_coro: Callable[..., Coroutine[Any, Any, None]],
    state: DashboardState,
    *,
    extra_meta: dict[str, Any] | None = None,
    relay_meta: dict[str, Any] | None = None,
    author: dict[str, Any] | None = None,
    gateway_prompt_kind: str = "",
    at_head: bool = False,
    behind_waiting: bool = False,
    person: bool = False,
) -> bool:
    """Queue *prompt* if busy, otherwise start an agent turn.

    Encapsulates the queue-vs-run decision so callers don't need to
    touch ``_queue``, ``task``, or ``_background_tasks`` directly.
    Always registers :func:`_log_task_exception` to prevent silent failures.

    Returns ``True`` if the prompt started an agent turn, ``False`` if
    it was queued. Lets callers gate UI-visible side-effects (notifications,
    SSE pushes) on whether the prompt actually ran.

    *extra_meta* is merged onto the queued entry's ``meta`` beside the
    containment stamp, for a producer that must record something about the
    ADMISSION for the drain to read later -- ``session_control.send_to_target``
    stamps the sending session there (``send_origin_meta``) so a drop can be
    reported back to it. Ignored on the run arm: a prompt that starts its turn
    immediately has no queue entry and no later drain to tell anything to. The seven
    exceptions are the Dashboard card mark (``card_send.CARD_ORIGIN_META_KEY``): the
    row carries it on either arm, so a regenerate or continue of that row stays
    an untrusted turn; the delivery id
    (``session_deliver.DELIVERY_ID_META_KEY``), which a second delivery looks for;
    the mark of a wake-up (``session_deliver.WAKE_META_KEY``), which draws its row as a note;
    the out-of-memory mark of a *gateway_prompt_kind* prompt, which its row carries on
    either arm; the mark of a workflow marker (``KAS_MARKER_META_KEY``), which draws its
    row as a workflow notice; the change cards a *gateway_prompt_kind* prompt continues
    (``chat_utils_injected_rows.CARD_IDS_META_KEY``), which admission reads off the
    turn's row (``handlers.guide_turn_origin``); and a channel server's Slack sender
    (``slack_sender`` and ``sender_label.SENDER_META_KEY``), which the turn reads off its
    row. The containment keys win a collision, since the drain's own authorization
    decision must not be overwritable by a caller's extra fields.

    *author* is the server-derived author of a relay row, or who started the turn a
    late approval is passed on for. It reaches the queued
    entry for the drain and the direct row, so busy state does not change
    attribution.

    *gateway_prompt_kind* (a key of ``GATEWAY_PROMPT_INJECT_KINDS``: a
    workflow follow-up, a heartbeat prompt) marks *prompt* as the gateway's
    own words: queued under that kind, or appended directly as the ``inject``
    row that kind drains to, so neither arm draws it as the person's bubble.
    The caller hands a *run_chat_coro* that runs it as a synthetic payload
    with ``_text_injected`` and takes the row as ``_current_message``; the queued entry carries ``TEXT_INJECTED_META_KEY``.

    *at_head* queues the entry at the HEAD instead of the tail, for a held
    peer steer its turn outlived: steers outrank queued messages, as the
    unconsumed-steer requeue (``_requeue_unconsumed_steers``) has them.
    Ignored on the run arm.

    *behind_waiting* also queues *prompt* on an idle slot whose queue already
    holds entries (a held queue, or a held steer a failed turn handed on), so it
    never runs ahead of them. The caller then starts the queue's drain.

    *person* marks a person's own words, which do not wait behind the turn a Resume all
    owes this session (``crew_pause.holds_send``).

    Concurrency: the check (``self.running``) and mutation (``self.task = ...``)
    run synchronously on the asyncio event loop with no ``await`` between them,
    so two concurrent callers targeting the same slot cannot both observe
    ``running == False`` within a single loop iteration.
    """
    # A conductor mode "Pause all" holds this session, or its Resume still owes it the
    # stopped turn: queue, never start.
    from kiro_crew import crew_pause

    # circular import: chat_utils_injected_rows imports through state.
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        CARD_IDS_META_KEY,
        GATEWAY_PROMPT_INJECT_KINDS,
        KAS_MARKER_META_KEY,
        TEXT_INJECTED_META_KEY,
        card_ids_of,
    )
    from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

    # Checked before either arm, so an unknown kind fails the same way
    # whether the slot is idle or busy.
    if gateway_prompt_kind and gateway_prompt_kind not in GATEWAY_PROMPT_INJECT_KINDS:
        raise ValueError(f"unknown gateway prompt kind: {gateway_prompt_kind!r}")
    if (
        self.running
        or crew_pause.holds_send(self, person=person)
        or (behind_waiting and self._queue)
    ):
        # circular import: session_control imports this module at module level.
        from kiro_crew.dashboard.chat_delivery import start_queue_persist
        from kiro_crew.dashboard.session_control import containment_meta

        # Stamp the containment constraints holding at ADMISSION, so the
        # queue drain can re-assert them at delivery: a target
        # that gains a channel/mirror link while this prompt waits must not
        # execute it under the weaker constraints that admitted it.
        #
        # *extra_meta* rides alongside, applied FIRST so the containment keys
        # win a collision: a caller's extra fields are descriptive, and the
        # drain's authorization input must not be replaceable from here.
        _meta: dict[str, Any] = dict(extra_meta or {})
        # The gateway-set cross-session sender (``meta.relay``) rides the queue
        # entry so the drain unions it onto the row it later appends — the one
        # path a queued peer send reaches the transcript. Descriptive, applied
        # before the containment update so an authorization key still wins.
        if relay_meta:
            _meta["relay"] = dict(relay_meta)
        if author:
            _meta[MESSAGE_AUTHOR_META_KEY] = dict(author)
        _meta.update(containment_meta(state, self))
        if gateway_prompt_kind:
            _meta[TEXT_INJECTED_META_KEY] = True
        if at_head:
            from kiro_crew.tracing import steps as trace_steps

            # Its queue wait is timed as an appended entry's is.
            trace_steps.note_queued(
                self.queue_insert(0, prompt, kind=gateway_prompt_kind, meta=_meta)
            )
        else:
            self.queue_append(prompt, kind=gateway_prompt_kind, meta=_meta)
        # Returning False IS the receipt that the prompt was accepted onto the
        # queue, and until the drain writes its transcript row the queue is the
        # prompt's only record -- so a restart inside the periodic flush
        # interval loses a prompt the caller was told had landed.
        # ``start_queue_persist``'s own contract is that every place a prompt is
        # accepted onto a slot queue starts the write that makes it durable,
        # "a receipt from one path and a write from only the other" being the
        # asymmetry it exists to prevent. This admission point is one of those
        # places. Started, not awaited, and self-limiting: it is skipped unless
        # the slot is dirty or its queue drifted from disk, and it is
        # single-flight per slot, so a burst of queued prompts is not a burst of
        # transcript rewrites.
        start_queue_persist(state, self)
        return False
    # Function-local, as this function's other dashboard imports are.
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

    from_card = (extra_meta or {}).get(CARD_ORIGIN_META_KEY) is True
    if gateway_prompt_kind:
        # Named to the turn, as the drain names its row: a person's can land below it
        # before the turn starts.
        row = self.append(
            "inject",
            prompt,
            "msg msg-inject",
            meta={
                "injectKind": GATEWAY_PROMPT_INJECT_KINDS[gateway_prompt_kind],
                **({CARD_ORIGIN_META_KEY: True} if from_card else {}),
                **({MESSAGE_AUTHOR_META_KEY: dict(author)} if author else {}),
                **(with_out_of_memory(None) if is_out_of_memory({"meta": extra_meta}) else {}),
                **({CARD_IDS_META_KEY: ids} if (ids := card_ids_of(extra_meta)) else {}),
            },
        )
        run_chat_coro = functools.partial(run_chat_coro, _current_message=row)
    else:
        # The run arm has no queue entry, so the relay facts are applied directly
        # to the user row it appends (``extra_meta`` is queue-only).
        row_meta: dict[str, Any] = {}
        # Function-local, as this function's other dashboard imports are.
        from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY, WAKE_META_KEY

        if from_card:
            row_meta[CARD_ORIGIN_META_KEY] = True
        if delivery_id := (extra_meta or {}).get(DELIVERY_ID_META_KEY):
            row_meta[DELIVERY_ID_META_KEY] = delivery_id
        if wake := (extra_meta or {}).get(WAKE_META_KEY):
            row_meta[WAKE_META_KEY] = wake
        if (extra_meta or {}).get(KAS_MARKER_META_KEY) is True:
            row_meta[KAS_MARKER_META_KEY] = True
        # So does a channel server's Slack sender (``channel_host.deliver.sender_meta``):
        # the turn reads it off the row, as a queued entry's drain puts it there.
        from kiro_crew.slack.sender_label import SENDER_META_KEY

        for _sender_key in (SENDER_META_KEY, "slack_sender"):
            if _sender_key in (extra_meta or {}):
                row_meta[_sender_key] = (extra_meta or {})[_sender_key]
        if relay_meta:
            row_meta["relay"] = dict(relay_meta)
        if author:
            row_meta[MESSAGE_AUTHOR_META_KEY] = dict(author)
        # No composer drew this row (every caller is a sender other than the person
        # typing here), so it is surfaced live, also while a finishing stream reader
        # is still attached; else it showed only after a reload.
        append_and_surface(
            state, self, "user", prompt, "msg msg-u", meta=row_meta or None, broadcast_user=True
        )
    task = asyncio.create_task(run_chat_coro(state, self, prompt))
    self.task = task
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    task.add_done_callback(_log_task_exception)
    return True


def _retry_meta(slot: _ChatSlot, kind: str, meta: dict | None) -> dict | None:
    """*meta* of an entry about to join the queue: a retry of a turn that may save nothing
    to memory carries that on (``external_message_contract``), for it is the same turn."""
    if not slot._turn_out_of_memory:
        return meta
    # circular import: the queue kinds' module reads the state facade
    from kiro_crew.dashboard.chat_utils_injected_rows import is_synthetic_recovery_item

    return with_out_of_memory(meta) if is_synthetic_recovery_item({"kind": kind}) else meta


def queue_append(
    self: _ChatSlot,
    content: str,
    kind: str = "",
    meta: dict | None = None,
    *,
    directive_user_origin: bool = False,
    directive_channel_origin: bool = False,
    directive_owner_origin: bool = False,
    directive_teammate_origin: tuple[str, ...] = (),
    source_channels: tuple[str, ...] = (),
) -> str:
    meta = _retry_meta(self, kind, meta)
    if directive_user_origin or directive_owner_origin or directive_teammate_origin:
        # A person's words, from the composer or a channel: what a routine lent the chat ends
        # as they are queued, not when their turn comes.
        run_mode.take_back(self.key)
    return self._queue_repository.queue_append(
        self,
        content,
        kind,
        meta,
        directive_user_origin=directive_user_origin,
        directive_channel_origin=directive_channel_origin,
        directive_owner_origin=directive_owner_origin,
        directive_teammate_origin=directive_teammate_origin,
        source_channels=source_channels,
    )


def _note_enqueue(self: _ChatSlot) -> None:
    self._queue_repository.note_enqueue(self)


def queue_insert(
    self: _ChatSlot,
    index: int,
    content: str,
    kind: str = "",
    payload: str = "",
    meta: dict | None = None,
    on_consumed: Callable[[bool], None] | None = None,
    on_irreversibly_consumed: Callable[[], Awaitable[None] | None] | None = None,
    directive_user_origin: bool = False,
    directive_channel_origin: bool = False,
    directive_owner_origin: bool = False,
    directive_teammate_origin: tuple[str, ...] = (),
    source_channels: tuple[str, ...] = (),
) -> str:
    meta = _retry_meta(self, kind, meta)
    return self._queue_repository.queue_insert(
        self,
        index,
        content,
        kind,
        payload,
        meta,
        on_consumed,
        on_irreversibly_consumed,
        directive_user_origin,
        directive_channel_origin,
        directive_owner_origin,
        directive_teammate_origin,
        source_channels,
    )


def queue_pop(self: _ChatSlot, index: int = 0) -> dict[str, Any]:
    return self._queue_repository.queue_pop(self, index)


def queue_restore(self: _ChatSlot, items: list[dict[str, Any]]) -> int:
    return self._queue_repository.queue_restore(self, items)


def note_pending_subagent_delivery(
    self: _ChatSlot, content: str, deliveries: list[SubagentDelivery]
) -> None:
    self._queue_repository.note_pending_subagent_delivery(self, content, deliveries)


def owes_subagent_delivery(self: _ChatSlot, contents: list[str]) -> bool:
    return self._queue_repository.owes_subagent_delivery(self, contents)


def take_pending_subagent_deliveries(
    self: _ChatSlot, contents: list[str]
) -> list[SubagentDelivery]:
    return self._queue_repository.take_pending_subagent_deliveries(self, contents)


def queue_remove_by_id(self: _ChatSlot, queue_id: str) -> str | None:
    return self._queue_repository.queue_remove_by_id(self, queue_id)


def queue_edit_by_id(
    self: _ChatSlot,
    queue_id: str,
    content: str,
    *,
    directive_user_origin: bool = False,
    directive_channel_origin: bool = False,
    directive_owner_origin: bool = False,
    directive_teammate_origin: tuple[str, ...] = (),
) -> bool:
    return self._queue_repository.queue_edit_by_id(
        self,
        queue_id,
        content,
        directive_user_origin=directive_user_origin,
        directive_channel_origin=directive_channel_origin,
        directive_owner_origin=directive_owner_origin,
        directive_teammate_origin=directive_teammate_origin,
    )


def queue_promote_by_id(self: _ChatSlot, queue_id: str) -> bool:
    return self._queue_repository.queue_promote_by_id(self, queue_id)
