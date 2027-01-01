"""The sub-agent run record, :class:`SubagentInfo`, and the scope fields it carries.

One mutable record per run, shared by the manager, its coordinators and the gateway.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Iterable, MutableMapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.drivers.acp_vocab import InFlightToolTracker, is_unpinned_pick

if TYPE_CHECKING:
    import asyncio

    from kiro_crew.subagent import (
        CONTEXT_GROUP_LESSONS,
        CONTEXT_GROUP_MEMORY,
        CONTEXT_GROUP_PROJECT,
        ExecutionContext,
        Iterator,
        SubagentDelivery,
        SubagentEnding,
        _RunCreditAccounting,
        classify_ending,
    )


#: Reap reasons that end a run on purpose. A tombstone written with one of these
#: is a neutral "stopped", never a failure, and the same set decides whether the
#: reap-echo arm in ``_run`` and ``_force_reap``'s own record synthesize an error.
_NEUTRAL_REAP_REASONS = frozenset({"user_stop", "parent_end"})

#: Crew's own MCP tools, as a sub-agent run's prompt and its parent's note name them
#: when a settings file in the run's folder withheld them all
#: (``SubagentInfo.crew_tools_withheld``).
CREW_OWN_TOOLS = "Crew's own tools (its MCP servers, spawn_run and cron_add among them)"

#: What a parent is told beside the result of such a run. Prefixed with the agent's
#: label by each caller; ``{reason}`` is the session's ``settings_withheld_reason``, the
#: fact without the remedy, since the parent is a model and the remedy is the person's.
CREW_TOOLS_WITHHELD_NOTE = f"ran without {CREW_OWN_TOOLS} because {{reason}}."

#: Watchdog provenance is advisory: earlier tool calls may already have taken effect.
STALE_TURN_END_NOTE = (
    "stopped producing output for {idle_secs:.0f} seconds, so the watchdog ended the turn. "
    "Any file or step still in progress may be incomplete; verify the artifact."
)


class _BareStateView(MutableMapping[str, Any]):
    """Live ``{toolCallId: ToolCallState}`` view over an :class:`InFlightToolTracker`.

    The sub-agent reads and writes ``_active_tool_calls`` as a map of bare
    :class:`ToolCallState` values (it carries no aux), while the tracker stores
    ``(state, aux)`` tuples shared with ``AcpSessionHandle``. This adapter
    unwraps on read and wraps (with ``aux=None``) on write so the hand-off still
    lives in the one tracker, yet a direct ``view[id] = state`` — used by a test
    staging a stale call, and by nothing in production — persists and is visible
    to membership and to :meth:`InFlightToolTracker.clear`. Reads go straight to
    the tracker's live dict, so a dispatch/result through the tracker shows up
    here with no copy.
    """

    __slots__ = ("_tracker",)

    def __init__(self, tracker: InFlightToolTracker) -> None:
        self._tracker = tracker

    def __getitem__(self, key: str) -> Any:
        return self._tracker.active_calls[key][0]

    def __setitem__(self, key: str, value: Any) -> None:
        self._tracker.active_calls[key] = (value, None)

    def __delitem__(self, key: str) -> None:
        del self._tracker.active_calls[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._tracker.active_calls)

    def __len__(self) -> int:
        return len(self._tracker.active_calls)


class _DoneFlag:
    """Write hook for ``SubagentInfo.done``: a write of True wakes :func:`wait_done`.

    Every ending writes this one field (the run loop, a stop, the reaper, a
    refusal), so the wake-up rides the write and no flip site can miss it.

    It defines ``__set__`` and, on purpose, no ``__get__``. A class attribute
    without ``__get__`` cannot intercept a read: Python serves ``info.done``
    straight from the instance, as it does for any plain field. Admission reads
    ``done`` for every registered run on every admission, so a ``__get__`` here
    would be a Python call tens of millions of times in a wide fan-out, while
    the write happens once per run.
    """

    def __set__(self, info: SubagentInfo, value: bool) -> None:
        info.__dict__["done"] = value
        if value:
            # Absent while ``__init__`` is still assigning the fields before it.
            for wake in tuple(info.__dict__.get("_done_wakers", ())):
                wake()


def _admitting_latch() -> bool:
    """The latch of the spawn being admitted (``agent_budget.ADMITTING``); always False
    with the runtime fabric off, whose agent budget is the only reader."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return False
    from kiro_crew.agent_budget import ADMITTING  # noqa: PLC0415 -- on only

    return bool(ADMITTING.value)


@dataclass
class SubagentInfo:
    """Metadata for a running subagent."""

    id: str
    task: str
    started: float = field(default_factory=time.time)
    done: bool = False
    # True for work accepted behind the stagger/concurrency gate but never
    # started. The record returned by ``spawn`` is normally not registered in
    # ``_agents``; a queued stop registers a synthetic copy temporarily so batch
    # settlement can observe it, and keeps this discriminator True so running
    # cancellation and live-resource monitoring do not treat it as executing.
    queued: bool = False
    # Why a ``queued`` record waits: one of the ``QUEUED_REASON_*`` kinds, or ""
    # for a wait the gate did not label (a claim retained across a store outage).
    # ``queued_reason_detail`` is the gate's own sentence for it -- the same text
    # the task store's ``deferred`` event records -- so ``POST /api/spawn`` can
    # relay it verbatim. Both stay "" on a running or terminal record.
    queued_reason: str = ""
    queued_reason_detail: str = ""
    result: str = ""
    result_path: str = ""
    result_truncated: bool = False  # completion-event copy dropped content → summary+path
    # Whether the run's own reply text was non-empty, read before any notice or
    # annotation is added to ``result``. None until the runner decides it (a
    # record that never reached that point); the usage metric then reads
    # ``result`` instead.
    returned_reply: bool | None = None
    error: str = ""
    # Machine-readable identifier for ``error``, forwarded by ``POST /api/spawn``
    # as the response's ``code`` so a client can switch on the decision instead of
    # parsing the prose. Set today only by the unknown-agent refusal
    # (``AGENT_NOT_FOUND_CODE``), which is the one rejection a client acts on
    # differently: ``spawn_run`` stops re-posting a name the gateway already
    # refused. The other kinds that DO carry an error (bad task, low memory, a cwd
    # refusal, governance) stay un-coded and the handler answers them under a
    # generic code — a code with no consumer would be contract surface bought for
    # nothing. A capacity refusal never reaches this field at all: it returns no
    # record, and the handler answers 429 from that absence.
    error_code: str = ""
    parent_session_key: str = ""
    # Lineage depth: 1 for a child of a root session (chat, cron, channel),
    # its parent's depth + 1 for a child of a sub-agent. Set at admission,
    # which refuses a spawn past ``agent.subagent_max_depth``.
    depth: int = field(default=1, kw_only=True)
    # The session the spawn tree started from: a nested run's Subagents panel
    # cards draw in its tab, since a ``subagent:<id>`` parent names none. Set at
    # admission from the spawning run's record; "" reads as the parent's own key.
    root_session_key: str = field(default="", kw_only=True)
    # When the run's first Computer Use call that reached a window began (epoch
    # seconds), or 0. The chat that draws the run's card then draws the window's live
    # view (``dashboard/computer_use_live_runs.py``). In memory only.
    computer_use_since: float = field(default=0.0, kw_only=True)
    # The card's place in that chat, read as the spawn was accepted (``_live_place``): a
    # row's ``(mid, ts)``, and for a nested run the one above it that the chat started.
    computer_use_row: tuple[str, ...] = field(default=(), kw_only=True)
    computer_use_top: str = field(default="", kw_only=True)
    # The agent noted for the cron turn streaming on the parent key when this run
    # registered (``cron_turn_agents``); the report turn into that cron session
    # is judged as it. "" when no cron turn was noted then.
    parent_agent: str = field(default="", kw_only=True)
    # A person's own sub-agent (``agent_budget.person_child``), latched at the spawn's
    # first entry and carried by every re-entry: the agent budget's line class it
    # waits in. The one writer is this default: every record built while a spawn is
    # admitted (``agent_budget.admitting``, around each ``spawn_impl`` call) takes
    # that spawn's latch, so no entry path can start a run without it. A row without the
    # key reads False.
    person_child: bool = field(default_factory=lambda: _admitting_latch(), kw_only=True)
    memory_mode: str = field(default="persistent", kw_only=True)
    _memory_mode_ready: bool = field(default=True, init=False, repr=False)
    agent: str = ""
    # The caller's display name for this run (``spawn_run``'s ``label``), already
    # normalized to one bounded line; "" shows the task text instead. Display
    # only: the run's prompt is ``task``.
    label: str = ""
    # The app that spawned this child (empty for a non-app spawn). Persisted so
    # the child's per-tool-call gate can resolve the app's Level-2 profile, not
    # just the spawn-time decision — without it the profile constrains only
    # whether the spawn was allowed, and the child's ongoing tool calls run
    # unconstrained by the app scope.
    app: str = ""
    approval_mode: str = ""  # "auto" to skip tool approvals in the subagent session
    silent: bool = False  # suppress completion notification (dashboard + Slack)
    turns: int = 0
    last_tool: str = ""
    last_tool_call_id: str = ""  # tool_call_id of last_tool; reconnect replay matches it by id
    tool_count: int = (
        0  # count of observed tool calls (incl. auto-approved); drives running-card progress
    )
    last_activity: float = field(
        default_factory=time.time
    )  # time.time() of last stream event; drives idle-stall detection
    stalled: bool = (
        False  # True while the reaper has flagged this subagent as idle/stalled (UI signal)
    )
    # follow_up delivery mode (spawn_steer mode="follow_up"): messages queued
    # here are NOT injected into the running turn — they are dispatched as ONE
    # continuation on this run's conversation after the run completes, so a
    # correction can wait for the current turn instead of interrupting it
    # mid-execution. Drained by the per-run watcher (_deliver_followups). Each is a
    # ``continuation.QueuedFollowUp``, so the continuation knows whether its askers
    # follow their chat's mode.
    pending_followups: list = field(default_factory=list)
    # True once a followup watcher task is armed for this run (one per run).
    _followup_watcher: bool = False
    _stall_suspect_at: float = (
        0.0  # first reaper sweep that saw the idle threshold exceeded; 2-sweep confirmation (scale dampening)
    )
    # Health notices this run has sent its parent (``subagent_manager/health_notice``):
    # how many, and when the last went (``time.monotonic()``).
    _health_notices: int = 0
    _health_last_at: float = 0.0
    #: A stall flagged but not yet told to the parent (held by the gap or declined): the
    #: liveness verdict and the wall time of the reading.
    _stall_notice_owed: tuple[str, float] | None = None
    # Usage-limit waits for this execution attempt, completed and in progress.
    _exec_paused_secs: float = 0.0
    _exec_pause_started_mono: float | None = None
    # True while blocked on a human approval prompt — either the pre-execution
    # spawn gate or a mid-run tool prompt; exempt from idle-stall. Paired with
    # ``_exec_started is None`` it also tells the reaper which of the two a
    # parked run is sitting on.
    _awaiting_approval: bool = False
    # True while the run's AgentSpawn and UserPromptSubmit hooks run, before
    # its first prompt is sent; exempt from first-prompt silence and idle-stall.
    _prompt_hooks_running: bool = False
    # Seconds this attempt spent in those hooks, kept off the startup clock.
    _prompt_hooks_secs: float = 0.0
    # The in-flight tool hand-off rule, shared with ``AcpSessionHandle`` via
    # ``InFlightToolTracker``. The sub-agent tracks its calls by toolCallId: a
    # native child's call (``sub_session_id`` set) is judged on arrival (so a
    # stall is attributed to the child's own command) but not stored, because
    # its result never reaches this loop; a call with an id is stored until its
    # terminal result and the judged slot passes to the newest one still running
    # when it finishes. The attribution lets the liveness oracle key evidence to
    # THIS subagent's own child process (by cmdline match) instead of to the
    # whole runtime subtree — which, on a session-shared runtime, is dominated
    # by kiro-cli's own background I/O.
    #
    # ``_inflight_tool`` (the most recently dispatched call still in flight,
    # None when none is) and ``_active_tool_calls`` (every dispatched call by
    # toolCallId until its terminal result, so a fast call returning first does
    # not drop a slower one still running beside it) are tracker-backed
    # properties below, not fields — the hand-off rule lives in the tracker.
    _tool_tracker: InFlightToolTracker = field(default_factory=InFlightToolTracker)
    # Per-agent liveness oracle. One instance PER AGENT is required, not one per
    # manager: the oracle keys its counter samples by kind ("io"/"cpu"), not by
    # pid, so a shared instance would let one agent's sample become another's
    # baseline and read as movement. Retired (not cleared) on every new tool
    # dispatch so a walk still running against the previous tool cannot write
    # into the next tool's baseline.
    _stall_oracle: Any = None
    # The in-flight offloaded consult for this agent, if any. Tracked so at most
    # ONE /proc walk per agent is outstanding: a permanently wedged read would
    # otherwise leave a blocked worker behind on every reaper sweep and starve
    # the shared subprocess pool that teardown also draws from. Deliberately NOT
    # cleared when the oracle is retired on a new tool dispatch — dropping the
    # handle would un-bound exactly that growth.
    _consult_future: Any = None
    # Monotonic generation of the attribution snapshot above. Bumped on EVERY
    # retirement (new dispatch, final tool result, fresh stream activity) so an
    # offloaded consult that outlived the tool it was submitted for can be
    # recognised as stale and discarded instead of applied to whatever is in
    # flight now. Without it the ``/proc`` walk's own latency is enough to flag a
    # subagent that resumed work while the walk was still running.
    _stall_gen: int = 0
    # Batch/wave identity: set when this spawn is part of a multi-task wave
    # (spawn_run tasks=[...]) so scale plumbing can digest completions and
    # emit batch lifecycle events. Empty for standalone spawns.
    delegation: dict[str, str] = field(default_factory=dict)
    batch_id: str = ""
    batch_total: int = 0
    # True when this member's per-agent injection was HELD for the wave digest
    # (gateway _subagent_done). The run loop must then SKIP mark_delivered():
    # the result is not yet in the parent's context, and a "delivered"
    # tombstone would exclude it from orphan reconciliation — a gateway
    # restart mid-wave would silently lose every held completion. The gateway
    # marks held members delivered when the digest fires.
    _digest_held: bool = False
    # ``time.time()`` when the gateway HELD this member's delivery for the wave
    # digest; 0.0 once that hold has been flushed (or never held). Separate from
    # ``_digest_held`` on purpose: that flag is the restart-safety contract read
    # by the run loop, and must not be mutated by the hold-deadline sweep. This
    # timestamp is the sweep's only input — see ``_sweep_digest_holds``. It is a
    # ``time.monotonic()`` reading, compared with the reaper's monotonic ``now``.
    _digest_held_at: float = 0.0
    # True ONLY for the synthetic record that :meth:`force_digest_flush`
    # announces to release held results whose hold deadline expired. It is NOT a
    # wave member: it carries the wave's ``batch_id`` so the gateway can find
    # the wave's digest buffer, but the gateway must skip every per-member side
    # effect for it (WS terminal event, orchestration tracker accounting,
    # done/ok/err counters, digest lines) and only force the flush.
    _digest_flush_only: bool = False
    # A reap/stop has STARTED but may still be in its (awaiting) teardown. Split
    # out of `reaped` because that flag carries two incompatible meanings: the
    # cancel-recovery scheduler needs it set BEFORE the teardown awaits (or it
    # respawns the run being killed), while `_run`'s error synthesis needs it
    # still False until the reaper actually owns the record (or a run woken by
    # the reaper's session reset skips its own error and reports a FALSE
    # SUCCESS). One flag cannot be both early and late; this one is the early
    # half — "do not respawn, a reap is in flight".
    _reap_started: bool = False
    # WHY the reap in flight is happening, written next to ``_reap_started`` and
    # read by the run loop when its stream dies UNDER that reap. ``_force_reap``
    # tears the run's session down before it cancels the task, so the in-flight
    # turn observes its own runtime being killed first and raises
    # ``AcpProcessDied`` -- "killed (provider shutdown)". Without these two fields
    # that echo was recorded as the run's failure: a ``cause="error"`` tombstone
    # carrying the death text and an ERROR log, for a run a user had just pressed
    # Stop on (or a parent end had cancelled). ``_reap_reason`` is the tombstone
    # cause the reap itself would write (``user_stop`` / ``parent_end`` /
    # ``reaped`` / ``startup_timeout``); ``_stop_origin`` is the one-line WHO/WHY
    # for the record and the log ("stopped by user", "parent conversation ended
    # (retire_kiro_identity_sessions)", "reaped after 900s (reaped)").
    _reap_reason: str = ""
    _stop_origin: str = ""

    def __post_init__(self) -> None:
        # Every way into a record (a spawn, the queue drain, task-store recovery)
        # holds the label to the one bounded display line the task box shows.
        # Imported here: this class's methods run on the facade's globals.
        if self.label:
            from kiro_crew.spawn_label import normalize_spawn_label

            self.label = normalize_spawn_label(self.label)

    def start_backend(self, resolve: Callable[[Any, str | None], str | None]) -> str | None:
        """The backend this run starts on, *resolve* (``spawn_backend``) read once and kept
        in memory only: no record, journal or wire form carries it. ``None`` is an answer
        (unreadable, main's limits), so an unread one is the key's absence."""
        if "_start_backend" not in self.__dict__:
            self.__dict__["_start_backend"] = resolve(self.execution_context, self.backend)
        return self.__dict__["_start_backend"]

    @property
    def stop_is_neutral(self) -> bool:
        """Whether the reap that owns this run is a deliberate stop, not a failure.

        Decided by the FIRST stopper (``_reap_reason``), never by
        ``user_stopped`` alone: a Stop that lands while a deadline reap is already
        tearing the run down sets ``user_stopped`` too, and reading that flag would
        let the late Stop convert a claimed deadline failure into a neutral stop.
        A user Stop and a parent end are neutral; a deadline or
        startup reap is the run's own failure.
        """
        return self._reap_reason in _NEUTRAL_REAP_REASONS

    @property
    def run_agent(self) -> str:
        """The agent this run executes on, for a card's agent chip.

        ``agent`` is only the name the spawn passed, so it is empty for a
        ``crew=`` or inherited spawn. Those runs execute on the template their
        execution record names, the same fallback the spawn frame and the
        run's ``state.json`` use. ``""`` when neither is known.
        """
        return self.agent or str(getattr(self.execution_context, "template_id", "") or "")

    @property
    def _inflight_tool(self) -> Any:
        """The :class:`ToolCallState` a stall verdict is read against (``None``
        when no tool is in flight).

        A view onto the shared :class:`InFlightToolTracker`'s current judged
        call, so the hand-off rule lives in one place
        (``_note_tool_dispatch`` / ``_note_tool_result`` drive it). The setter
        stages one call directly under the empty-id slot, which is what a test
        or a caller that only has a single call to pin uses.
        """
        return self._tool_tracker.current

    @_inflight_tool.setter
    def _inflight_tool(self, value: Any) -> None:
        if value is None:
            self._tool_tracker.clear()
        else:
            self._tool_tracker.dispatch("", value)

    @property
    def _active_tool_calls(self) -> MutableMapping[str, Any]:
        """The live ``{toolCallId: ToolCallState}`` map of calls still running.

        A :class:`_BareStateView` over the shared tracker, so
        ``_note_tool_result``'s successor hand-off and the tests that read
        membership or stage a stale call keep working. The tracker stores
        ``(state, aux)`` tuples; this unwraps to the bare ``ToolCallState`` the
        sub-agent reads and writes. Prefer ``_note_tool_dispatch`` /
        ``_note_tool_result`` / ``_clear_tool_dispatch`` to mutate it.
        """
        return _BareStateView(self._tool_tracker)

    # Set by the gateway on the wave's FINAL member only: terminal snapshots
    # whose delivery tombstones must be settled once the digest has been
    # successfully handed off (i.e. after _on_done returns without raising —
    # the same contract as the per-agent mark_delivered). Settling these at
    # digest COMPOSITION would re-open the restart-loss window between
    # composing and routing.
    _digest_settle_deliveries: list[SubagentDelivery] = field(default_factory=list)
    # True on the synthetic record of a memory-wait expiry whose report the store
    # owes until it reaches the parent (``finish(..., report_owed=True)``). The
    # gateway reads it to carry that debt with a digest or a queued announce
    # (``SubagentDelivery.report_owed``); the report's done-callback clears the
    # store mark itself only on ``_report_delivered``.
    _report_owed: bool = False
    # True once the route ``_on_done`` took has positively delivered this report:
    # the parent's turn consumed the injection, the blocking tool collected it
    # inline, or the route has no conversation and its notification is the whole
    # delivery. A route that parks the report (a digest hold, a queued announce)
    # or gives up on it leaves this unset, and so does any route added later that
    # does not say so; a memory-wait expiry's owed mark is cleared only on it.
    _report_delivered: bool = False
    # True once the parent's own blocking ``spawn_sub_agents`` call answered with
    # a reply frame carrying this result and that frame was written to the
    # parent's pipe (``POST /api/spawn/mark-collected``, sent only after the
    # write). A completion route skips the injection for an announce whose every
    # member is marked: the parent already holds the result.
    _collected_inline: bool = False
    # A mark on any parent: "pending" until the attempt holding the parent's permit when it arrived
    # (``_inline_token``) ends, then "confirmed" if that turn landed. A revoked
    # mark clears all three, so the completion is delivered
    # (``kiro_crew.parent_turns``).
    _inline_state: str = ""
    _inline_token: tuple[str, Any, int] | None = None
    # A pending mark a pooled ``kirocrew-core`` relayed (``relayed_ids``): the
    # parent's ACP session and the digest of the reply. Its turn's landing confirms
    # it only when kiro-cli reported, in that session, a completed call with that
    # reply (``kiro_crew.spawn_call_receipts``). None for a written mark, which a
    # later relayed one in the same attempt does not replace.
    _inline_relay: tuple[str, str] | None = None
    # The attempt holding the parent's turn permit, with its prompt in flight, when
    # the parent's own tool's spawn request arrived (``POST /api/spawn``), or None
    # when no such turn held it then, that attempt did not hold it when the spawn
    # returned, or the spawn did not come from the parent's own session. A done
    # read stamps ``_seen_done_under`` only under this same attempt, so a call that
    # reads on after its turn ended never names the attempt of whatever holds the
    # permit next (a sibling's injection, a retry, the next turn).
    _spawned_under: tuple[str, Any, int] | None = None
    # The attempt holding the parent's turn permit that first read this run done
    # through the parent's own tool (``GET /api/spawn/{id}``), stamped only when it
    # is the spawning attempt (``_spawned_under``). A mark is held only under that
    # same attempt, so a mark processed after it ended is never held under a
    # retry, a next turn, an injection or a compaction holding the permit.
    _seen_done_under: tuple[str, Any, int] | None = None
    # True once an injection of this report was given up on: every attempt the
    # gateway made failed, so at most a failure notice was queued for the
    # parent's next turn (``notify_injection_failed``). ``_on_done`` still
    # returns, so this is the only sign the parent was never told, and the run
    # loop writes no ``delivered`` tombstone while it is set.
    _report_undelivered: bool = False
    # True when the shutdown ended this run and left it for the next start: its
    # parent has a dashboard tab, so the arm that ended it wrote no tombstone.
    # The report skips ``_on_done`` and marks nothing delivered, so held wave
    # siblings and owed reports stay visible to the next start's orphan sweep,
    # which announces the run in that tab, with a resume hint while its
    # conversation survives. A report made now could only queue in a slot that
    # does not survive the restart or start a turn the shutdown refuses.
    _left_for_next_start: bool = False
    # True once ``create_agent_folder`` wrote this run's ``state.json``: the file
    # the next start's orphan sweep finds runs by. Kept in memory so the shutdown
    # can decide which runs to leave to that sweep without reading the disk on
    # the event loop.
    _folder_seeded: bool = False
    # The newest write of this run's record handed to a worker thread: the spawn's
    # ``state.json`` (``_log_spawned``), then each tombstone. ``queue_record_write``
    # starts a write only once the one before it has landed, so a run has ONE record
    # writer at a time and its writes land in the order they were asked for, while
    # two runs still write in parallel. None until the first one.
    _record_writer: Any = None
    # An ``asyncio.Future`` ``seed_run_folder`` resolves once the spawn's write has
    # landed AND ``_log_spawned`` has recorded the start (or the failure, on
    # ``error``). The run and ``spawn_async`` wait on it: nothing reads the folder,
    # and the spawn is not acknowledged, before then. None when the write ran inline.
    _spawn_record: Any = None
    # True once the shutdown gave up on this run's undelivered report
    # (``cancel_all``) and cleared its tombstone so the next start's orphan sweep
    # finds the folder. A tombstone write still on its worker thread reads it
    # after it publishes and clears its own file, however late it lands.
    _report_abandoned: bool = False
    # True when the gateway QUEUED this completion's injection because the
    # parent's slot was busy. Delivery is not consumption: the announce sits in
    # the slot queue until a turn drains it, and that wait is bounded only by the
    # turn ceiling — far longer than agent.subagent_result_ttl_secs. The run loop
    # must therefore SKIP mark_delivered() (a "delivered" tombstone starts the
    # retention clock, so the reaper would prune result.txt while the promise of
    # it is still queued, and the parent would be handed a dead path). The drain
    # settles the tombstone instead — see
    # ``_ChatSlot.take_pending_subagent_deliveries``.
    _delivery_queued: bool = False
    max_turns: int = 0
    reaped: bool = False
    # True when ``error`` was written for a deadline or by the reaper, not by
    # the run itself: the run's own ``wait_for`` timeout, ``_force_reap``'s
    # synthesis and ``_record_reap_ending``. ``reaped`` alone cannot say this:
    # the reaper sets it late, also on a run whose own failure was recorded
    # first, which is the run's ``failed``, not ``reaped``.
    _deadline_ending: bool = False
    streaming_text: str = ""
    # The run's reasoning so far, stream-redacted and bounded
    # (``cap_streaming_text``); shown in its live status read, never the result.
    streaming_thinking: str = ""
    # The run's newest finished tool calls, each the redacted, bounded row its card's
    # ``subagent_tool_result`` frame carried, with the call's title
    # (``subagent_manager.card_tool_results``); read back by its live status read.
    tool_calls: list[dict[str, Any]] = field(default_factory=list, repr=False, compare=False)
    # Writes to the run folder's record of those calls since it was last rewritten to them.
    tool_call_appends: int = field(default=0, repr=False, compare=False)
    elapsed: float = 0.0
    # Deadline captured when execution starts (``0`` until then). A config
    # reload changes the manager default for future runs only; it never
    # rewrites this run's deadline.
    timeout_secs: int = 0
    # Whether that capture happened: a captured ``0`` is "no deadline", which a
    # later start of the same record (a recovery) and the reaper must keep.
    _deadline_captured: bool = False
    # Cumulative across every attempted turn, including transient retries that
    # consumed credits before failing. Providers that do not bill in credits
    # report zero through the shared TurnUsage contract.
    credits: float = 0.0
    # The run's summed dollar cost, from the same attempts; zero on a credit-billed harness.
    cost_usd: float = 0.0
    # The run's summed token counts, from the same attempts; zero on a harness
    # that reports none (kiro-cli).
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    # Shared with terminal reporters so a reap need not wait for a cancelled
    # consumer's state-write drain before settling the active attempt.
    _credit_accounting: _RunCreditAccounting | None = field(default=None, repr=False, compare=False)
    _raw_task: str = ""  # unredacted task for kiro-cli execution prompt
    # CC-specific overrides (ignored for ACP)
    model: str = ""
    # The model id the live session ACTUALLY resolved to serve, read back from
    # the provider's public ``served_model`` accessor. Distinct from ``model``,
    # which is only the REQUESTED pin (often "" ⇒ provider default): the ACP
    # backend reports the served id even on the default, and a routing/config/
    # availability downgrade makes the two differ. "" means unknown/inconclusive
    # (never a wildcard) — the ACP session/new response fills it at spawn, while
    # the CC/raw path only knows it after the first turn, so it is refreshed at
    # completion too. Surfaced on the subagent WS frames and completion meta so a
    # model-pinned review's actual model is auditable.
    resolved_model: str = ""
    # The EFFECTIVE requested model: the per-spawn pin (``model``), else the
    # role pin of the kind of work the spawn names (``subagent_<kind>``), else the
    # ``agent.role_models['subagent']`` config pin or routed tier. This is the
    # side the downgrade comparison must use: any owner-pinned run served a
    # different model is exactly the "unverifiable pin" this feature exists to
    # catch, and keying off the bare per-spawn ``model`` would miss it.
    # ``"auto"`` means none of those tiers pinned a model and the provider picks
    # it. Resolved once at spawn.
    requested_model: str = ""
    # The model ``model.route`` picked for an UNPINNED start and the tier it ran
    # at; both "" when the start was not routed. Kept apart from ``model``, which
    # is only ever a caller's own pin, so a pinned start is never routed, a
    # recovery respawn of a routed start keeps the routing it already has, and
    # the usage row names the model that actually served (``model_source``)
    # rather than a routed id the child session may have withheld.
    routed_model: str = ""
    routed_tier: str = ""
    # Per-call reasoning-effort override (spawn_run ``reasoning_effort``).
    # Wins over the ``role_efforts['subagent']`` pin; ``""`` defers to it.
    # Like ``model``, a non-empty value forces the dedicated-process path.
    reasoning_effort: str = ""
    # The KIND of work the caller named (spawn_run ``task_kind``, one of
    # ``config.TASK_KINDS``). It selects the role ``subagent_<kind>`` in the
    # owner's ``agent.role_models`` / ``role_efforts``: the caller never names a
    # model or level through it, and an unpinned kind changes nothing. A pin it
    # selects is placed like any other pin.
    task_kind: str = ""
    # Per-call backend (spawn_run ``backend``): the harness this run starts on
    # instead of the gateway default. ``None`` = the default; ``""`` is Kiro's
    # own id. Like ``model``, a value forces the dedicated-process path -- the
    # shared runtime is the PARENT's process, on the parent's backend.
    backend: str | None = None
    # The backend the caller asked for, when ``agent.acp_failover`` started this
    # run on ``backend`` instead; ``None`` when no hop happened. Informational:
    # ``spawn_status`` and ``spawn_list`` show it, nothing decides on it.
    failover_from: str | None = None
    # The harness guarantees an app run requires (``ctx.spawn.run(require=...)``,
    # ``required_harness``): every cold start re-checks ``backend`` against them
    # before the gate, and no failover hop moves the run. ``()`` = not required.
    require: tuple[str, ...] = ()
    allowed_tools: list[str] = field(default_factory=list)
    bare: bool = False
    # Continuable conversations (spawn_run keep=True / spawn_continue):
    # keep=True forces a dedicated (non-shared) session, persists the sid via
    # SessionManager.mark_continuable, and skips session-file deletion at
    # teardown so the conversation can be resumed by a later run.
    keep: bool = False
    # Which switchable context groups this sub-agent inherits from the injected
    # session context. All True ⇒ byte-identical to a non-sub-agent session. A
    # parent opts one out when it can name why this task cannot need it; the
    # sub-agent is told by name what was withheld so it reports the gap instead
    # of guessing. Resolved once at spawn and carried through the queue and
    # retry paths, so a drained or retried run sees the same scope as the run
    # its caller asked for.
    include_memory: bool = True
    include_lessons: bool = True
    include_project: bool = True
    # True when ``agent.subagent_memory`` is ``shadow`` and the model's spawn left
    # memory unset: the run keeps memory and logs what ``withhold`` would drop.
    # Carried like the triple above so a queued or retried run still measures.
    # Not persisted: a run recovered after a restart keeps memory but logs nothing.
    memory_shadow: bool = False
    # The parent's folder steering directories, resolved when each run of this
    # child starts (``SubagentManager._parent_steering_dirs``) and handed to
    # ``build_message`` so the child follows the guides its parent follows. Kept
    # on the record so a child this run spawns inherits the same set. In memory
    # only: a retried, drained or continued run resolves it again from its
    # parent, the same way a chat re-resolves its folder on every rebuild.
    steering_dirs: tuple[str, ...] = ()
    # The memory silo this child reads and writes, or "" for the global store.
    # Carried rather than derived: `agent` above holds a kiro-cli modeId, a
    # namespace disjoint from cfg.agents, so resolving a store from it answers
    # `default` for exactly the crew that configured otherwise — silently, and
    # toward the operator's own memory. The caller passes a name it already
    # resolved (ResolvedBindings.memory_store_name) or nothing at all.
    #
    # Empty is the correct default for a plain spawn: a child that inherits no
    # crew reads the global store, which is what every spawn did before crews
    # had silos.
    memory_store: str = ""
    execution_context: ExecutionContext | None = field(default=None, kw_only=True)
    # A named member remains the conversation owner during a template override.
    crew: str = field(default="", kw_only=True)
    # Session key override for continuation runs: a spawn_continue run reuses
    # the ORIGINAL run's session key (``subagent:<conv-id>``) so get_or_create
    # finds the persisted sid and arms session/load. Empty ⇒ the default
    # ``subagent:{id}``.
    conversation_key: str = ""
    # Successor claims, owned by ``SubagentManager.claim_retry`` and the
    # continuation entries. ``_retried_as``: the run a dashboard retry started
    # from this one, or ``SUCCESSOR_PENDING`` while that start is in flight.
    # ``_continued_as``: the FIRST ``spawn_continue`` of this run that landed,
    # never overwritten. ``_continuation_starting``: a continuation start is in
    # flight, set and cleared with the conversation id it claims in
    # ``SubagentManager._continuations_starting``; ``claim_retry`` reads it. A
    # failed card stays failed for history, so these are what stop a retry from
    # running its task beside another successor.
    _retried_as: str = ""
    _continued_as: str = ""
    _continuation_starting: bool = False
    # Optional subprocess cwd override. When set, the subagent kiro-cli/claude-code
    # process launches here instead of the default ``subagent_<id>`` sandbox, so
    # cwd-relative resource globs (``.kiro/steering/**/*.md``, ``AGENTS.md``,
    # ``CLAUDE.md``) resolve against this directory. Validated on spawn against
    # ``AgentConfig.subagent_cwd_allowed_roots``.
    cwd: str = ""
    # ``spawn_run``'s ``isolate``: ``"worktree"`` gives the run a git worktree of
    # its own, made at run start (``crewmate_worktree.make_run_worktree``), which
    # then replaces ``cwd``. ``worktree`` is that ``RunWorktree``; ``worktree_note``
    # is the completion event's line about it, computed when the run ends.
    isolate: str = ""
    worktree: Any = None
    worktree_note: str = ""
    _pid: int | None = None  # PID of kiro-cli child process, for tombstone diagnostics
    # Wall-clock (time.time) when _run_inner actually began executing. Distinct
    # from ``started`` (set at registration): a subagent may sit in ``_agents``
    # awaiting spawn approval for an arbitrary time before execution begins. The
    # startup watchdog measures from THIS timestamp so it never reaps an agent
    # that is merely waiting for approval. None until execution starts.
    _exec_started: float | None = None
    # ``_exec_started`` on the monotonic clock, stamped and cleared beside it.
    # When it is set the startup watchdogs measure from it, so a wall-clock step
    # cannot reap a start in progress.
    _exec_started_mono: float | None = None
    # The run's registration on the monotonic clock. The reaper measures the run
    # timeout from it, so a wall-clock step cannot reap a healthy run or spare a
    # stuck one; ``started`` stays wall-clock for display and state.json.
    _started_mono: float = field(default_factory=time.monotonic)
    # ``last_activity`` on the monotonic clock, written beside it. The
    # first-prompt-silent watchdog, the stall flag and the snapshot's idle span
    # measure from it (``idle_since_activity``); ``last_activity`` stays
    # wall-clock for state.json and runs without a monotonic start stamp.
    _last_activity_mono: float = field(default_factory=time.monotonic)
    # Wall-clock moment this execution's own session first answered its prompt
    # (``SubagentManager._leave_startup``): the first frame addressed to this
    # session, or a dependency verdict on the prompt. None until then, and reset
    # by ``_run_inner`` for every execution. The startup watchdog and the
    # in-startup bound read it only while ``_pid`` is None, because a runtime
    # PID ends startup on its own; an AcpRuntime-backed start records the PID
    # its runtime reports before the stream opens, and a runtime reports one
    # from spawn until its process is reset. The adaptive controller reads it
    # as the floor of this run's progress.
    _first_stream_started: float | None = None
    # The same moment on the monotonic clock, and the ``_rss_generation`` of the
    # process it belongs to: the reserve's time-based settle reads these, so a
    # wall-clock step or a respawned process never settles a warming row.
    _first_stream_mono: float | None = None
    _first_stream_generation: int = -1
    # The adaptive controller's id for the timed-out ``session/new`` this execution's
    # session start failed with (``AcpSessionStartTimeout.start_sample``), or 0. Set by
    # ``acquire_session`` when the start fails and reset by ``_run_inner`` for every
    # execution, so the run's failure counts once with that start.
    _timed_out_start_sample: int = 0
    # ``runtime_global`` frames this execution received while still in
    # startup; named in the startup reap's error. Reset with the marker.
    _startup_cotenant_frames: int = 0
    # (start clock, deadline) the startup watchdog fixed for this start.
    _startup_deadline_stamp: tuple[float, int] | None = None
    # Wall-clock moment this run began waiting for a start-queue permit
    # (``_gate_wait_mark``); None outside that wait. While set, the startup
    # watchdog reads the start clock as paused at this moment: time queued for a
    # permit is not start time. Cleared by ``_gate_exit_reset`` at acquisition,
    # which adds the wait to ``_start_queue_wait_ms``.
    _gate_wait_started: float | None = None
    # ``_gate_wait_started`` on the monotonic clock, marked and cleared beside it.
    _gate_wait_started_mono: float | None = None
    # True while one of this run's Kiro prompts waits at the request limit gate.
    # The idle-stall check skips the run then: the gate holds the prompt on
    # purpose, and the admission restarts the activity clock.
    _request_limit_waiting: bool = False
    # Learned-cost high-water marks (dynamic-subagent-sizing.md §4.1), sampled
    # periodically by the reaper loop and folded into the cost store at exit.
    peak_rss_gb: float = 0.0
    peak_cpu_cores: float = 0.0
    # Settled-runtime reading: the first quiet subtree sample of a DEDICATED
    # process after its own session answered, with no tool in flight across the
    # read. What the runtime holds once it is up, before its work grows the tree;
    # persisted as the cost store's ``settled_gb``, which the admission gate's
    # dedicated start projection learns from. ``_settled_rss_generation`` ties it
    # to the process it measured, so a respawn re-captures (cancellation.py).
    settled_rss_gb: float = 0.0
    _settled_rss_generation: int = -1
    # GiB the admission gate reserved this start at: the shared price when it was
    # predicted to share its parent's runtime, else the dedicated projection.
    # ``_startup_memory_reserve_gb`` charges it in full until the row
    # settles. None = priced at the dedicated projection (a row the gate did not
    # build, e.g. a recovered one).
    _start_price_gb: float | None = None
    # True while ``_start_price_gb`` is the SHARED price: the one row a
    # dedicated launch must top up first (``_ensure_dedicated_start_priced``).
    _start_priced_shared: bool = False
    # True when admission predicted the run shares its parent's runtime
    # (``_sharing_plan``), whatever the memory floor: the start neither waited on
    # nor stamped the spawn stagger, and it counts toward its KAS parent's shared
    # places until it reserves its own or falls back to a dedicated process.
    _admitted_shared: bool = False
    # True for a shared start that counts in the in-startup population before
    # its run sets ``_exec_started``: one the gate hands straight to its run, or
    # one an approval release hands on. A start parked at the approval prompt is
    # not counted until the pump releases it.
    _startup_before_exec: bool = False
    # True while this row waits its turn for the dedicated top-up's re-check;
    # the row holding the turn does not count waiters queued behind it.
    _topup_waiting: bool = False
    # Most-recent sample of the same two signals. The peaks answer "how big can
    # this agent get" (what sizing needs); a live task-manager surface needs "how
    # big is it right now", which a high-water mark cannot express — it never
    # comes back down. Both are written by the same sweep, so exposing the last
    # sample costs no extra syscalls.
    last_rss_gb: float = 0.0
    last_cpu_cores: float = 0.0
    # Live process/MCP-stub counts of this run's subtree, from the same sweep.
    # ``None`` = not measured yet (or unmeasurable on this platform), which the
    # surface must render as an em dash: a live runtime with "0 processes" is a
    # lie, and it is exactly the reading that made subagent rows look like they
    # carried no MCP stubs at all.
    last_procs: int | None = None
    last_stubs: int | None = None
    _cpu_jiffies_prev: int = 0  # last subtree utime+stime sample (clock ticks)
    _cpu_sample_ts: float = 0.0  # monotonic time of the last CPU sample
    # How many reaper sweeps have measured a non-zero RSS for this run. The
    # spawn guard treats a dedicated worker as still WARMING until it has been
    # seen by two sweeps (an interval apart), so a single reading taken
    # mid-growth is not mistaken for the worker's size (see
    # _startup_memory_reserve_gb).
    _rss_samples: int = 0
    # Bumped when the run gets a NEW process (the cancel-recovery respawn), so
    # an off-loop sweep that read the old process cannot land its reading on
    # the new one: the sweep snapshots this before reading and writes only if
    # it is unchanged.
    _rss_generation: int = 0
    # Session sharing — when True, this subagent runs as a session on the
    # parent's shared AcpRuntime instead of its own process. Cleanup skips
    # release/reset (no entry in SessionManager) and instead calls shutdown()
    # on the _shared_provider directly.
    _session_sharing: bool = False
    _shared_provider: Any = None  # AcpSessionProvider when _session_sharing=True
    # A place held on a KAS parent's process from the moment the run decides to
    # share, before its session exists (``_kas_shared_slot_taken``); cleared when
    # the run falls back to a dedicated process.
    _shared_slot_reserved: bool = False
    # True when the run inherited a remote session environment: its cost samples
    # go to the ``@remote`` bucket.
    _remote_workspace: bool = False
    # ── Turn-resilience state (subagent parity with the main-agent guards) ──
    # True when the user explicitly stopped this agent (DELETE /api/spawn/{id}).
    # Renders as a neutral "stopped" terminal state (not an error) and
    # preserves whatever partial output was streamed.
    user_stopped: bool = False
    # The stop above is a person's no on this run's start card, so it never ran
    # (``subagent_ending.mark_start_rejected``).
    start_rejected: bool = False
    # One-shot budget for auto-continue after an UNEXPECTED (non-user, non-
    # shutdown) asyncio cancellation — mirrors the main path's cancel recovery.
    _cancel_retry_used: bool = False
    # A fresh subagent whose selected agent surface already fills the model
    # window can recover only by rebuilding that surface. Retry once on a
    # dedicated runtime, where native skill projection and Tool Search setup run
    # afresh; a second overflow is terminal so a too-large agent cannot loop.
    _context_overflow_retry_used: bool = False
    # One re-run on a fresh runtime after a live backend lost this run's
    # session; a second loss is terminal.
    _session_not_found_retry_used: bool = False
    # The runtime ``agent.acp_failover`` trigger (``usage_limit`` / ``auth``) that
    # handed this run to a ``backend_failover`` respawn, and the refused
    # attempt's error text, kept for the failure the respawn records when no
    # chain member can start. ``""`` when no runtime hop is in flight.
    _failover_verdict: str = ""
    _failover_detail: str = ""
    # The running execution deadline (``asyncio.timeout`` around ``_run_inner``),
    # so a wait for a spent usage limit's reset can move it out by the time it parks
    # (``subagent_manager/usage_limit_park``). ``None`` while not executing.
    _exec_timeout: Any = None
    # True while the run waits for a spent usage limit's reset: the stall flag skips it.
    _usage_limit_wait: bool = False
    # True while the run waits for its own background jobs to end: the stall flag skips it.
    _jobs_wait: bool = False
    # The run's approval cards its turns went on from, and the yeses it has not used
    # (``late_approvals.LateApprovals``), while it executes.
    _late_approvals: Any = None
    _force_dedicated: bool = False
    # Why the last sharing check said no ("" when it said yes), for the run's
    # placement log line (``run_start._should_use_session_sharing_impl``).
    _placement_reason: str = ""
    # Runtime fabric only: what the run's start read of its agent for the sharing check
    # (``fabric_session_verdict.child_facts``); ``None`` before it, and off.
    _engine_native_facts: Any = None
    # The run's completed-ending CLAIM, a one-shot token like ``_finalized``:
    # taken synchronously by a whole answer (a successful complete event,
    # post-processed into ``result``) when no stop got there first (``done``,
    # ``_reap_started``, ``user_stopped``). From then on the ending is
    # completed whatever lands: every stop path treats the claim as it treats
    # ``done`` (Stop, a parent end and the reaper do nothing), and a cancel, the
    # shutdown or the deadline only ends the run's tail early. A respawn would
    # re-run finished work and a failure would discard a whole answer.
    _ending_claimed: bool = False
    # Set by the tail for a successful ending a reap in flight got to first:
    # True when a complete event ended the answer, False when the stream just
    # stopped. ``_run`` names the reap's ending from it.
    _answer_finished: bool = False
    # True while a cancelled run is draining an in-flight off-loop state.json
    # write worker (every off-loop writer). _run's
    # unexpected-cancel recovery gate reads it: on Python 3.10 a second outer
    # cancel can deliver that gate BEFORE the drain finishes (wait_for's
    # _cancel_and_wait awaits an interruptible bare future), and scheduling a
    # recovery writer while the worker is live re-opens the stale-overwrite race
    # the drain exists to close.
    _state_drain_active: bool = False
    # The ``(session key, revocation stamp)`` pairs, root first, that this run's
    # stored ``parent_policy=auto`` rests on (``turn_session.resolve_parent_policy``);
    # a child of this run inherits them. ``None`` while the run holds no "auto".
    _approval_lineage: tuple[tuple[str, int], ...] | None = None
    # The same pairs for the parent's stored ``"auto"`` alone, kept where a grant of the
    # spawn's or the operator's own empties the lineage above: that grant is not a Trust,
    # and the parent's still is one (``answering_mode.of_run``). ``()`` with none.
    _parent_auto_lineage: tuple[tuple[str, int], ...] = ()
    # Whether this run follows the mode of the chat its spawn tree started from
    # (``answering_mode.run_takes_mode``), read once when the run is admitted
    # (``SubagentManager._take_spawn_follows``) and ended by a steer from anyone else
    # (``deny_override.stop_following_chat_mode``). Never persisted, so a run a restart
    # resumes reads False. None on a record no admission made.
    _deny_follows_chat_mode: bool | None = None
    # Whether a scheduled job's own work started this run (``turn_session.is_jobs_own``), read
    # once when it is admitted and kept whoever steers it: an ``"auto"`` it holds is the job's
    # Trust and ends with it. Never persisted either.
    _jobs_own: bool = False
    # Whether it follows that chat's approve-for-me too (``approve_for_me._run_allows``):
    # the mode answered the turn, or the run, that asked for it. Read with the flag above,
    # ended by a steer from a turn the mode does not answer, and never persisted either.
    _approve_for_me: bool = False
    # The agents of the runs between this one and its chat, as they were when it was asked for
    # (``approve_for_me.asking_agents``), and of each run that sent it more work since
    # (``with_askers``): a profile bound to one of them ends the mode here too. ``None`` when
    # one is not known.
    _approve_for_me_askers: tuple[str, ...] | None = None
    # The Shared Crew teammates whose words the turn that started this run ran
    # (``turn_sender.Senders``), read with the flag above: the run follows the chat's mode
    # only while each is still admitted (``answering_mode.run_senders_admitted``).
    _spawn_senders: tuple[str, ...] = ()
    # The steers into this run whose delivery is still open, and its senders and flag
    # above before the first (``turn_sender.run_steered``): a refused one takes back only
    # what it changed; a settled one folds into that state.
    _steer_holds: dict[object, list[Any]] | None = None
    _pre_steer: tuple[tuple[str, ...], bool | None] | None = None
    # Whether a non-owner's channel turn started, continued or steered this run or one
    # above it (``messaging.owner_grants``): the owner's YOLO, the room's Trust and the
    # spawn auto-approve hook do not reach it. Carried on its queued row.
    _owner_grants_withheld: bool = False
    # Whether the "auto" this run inherited rests on the parent's stored policy or YOLO
    # (``turn_session.resolve_parent_policy``), which the mark above takes away.
    _auto_rests_on_owner_grant: bool = False
    # Set only on the synthetic marker `_conversation_busy` returns for a
    # conversation held by an abandoned state writer, so the two
    # retention callers can say "still settling a state write" instead of
    # promising a completion event that has already fired. The authoritative
    # record is `SubagentManager._abandoned_state_writers`, which survives
    # `evict_completed_agents` pruning a completed run out of `_agents`.
    _state_writer_abandoned: bool = False
    # True between an unexpected cancellation and the recovery respawn; the
    # _run finally block skips terminal finalization (subagent_done, on_done)
    # while set so the agent is not reported done mid-recovery.
    _recovering: bool = False
    # Ownership token for the one-time TERMINAL REPORT (`subagent_done` +
    # `_on_done`), claimed via `SubagentManager._claim_finalize`.
    _finalized: bool = False
    # Ownership token for the one-time SLOT RELEASE (`_running_count` decrement
    # + queue drain), claimed via `SubagentManager._release_slot`. Separate from
    # both `reaped` and `done`: whichever terminal path arrives first frees the
    # slot exactly once, so neither a reap that loses the report claim nor a
    # `_run` that sees `reaped` can leave `_running_count` inflated. At
    # 60-100 concurrent agents, a leaked slot starves the queue.
    _slot_released: bool = False
    # Generation the durable task row was claimed under (``kiro_crew.taskq``).
    # Every store write the run makes carries it, so a late write from a
    # superseded dispatch of the same id is fenced out. 0 = no store row.
    _taskq_generation: int = 0
    # Generation of the claim that began this attempt of the run. A wait wake
    # moves ``_taskq_generation`` and never this, so it is what the run's
    # tombstone records (``taskq_attempt``) for the boot reconcile to tell this
    # attempt's ending from an earlier one's. 0 = no store row.
    _taskq_attempt: int = 0
    # Scheduler-core fields (session-start gate, lane-slot waits; see
    # docs/system-specs/modules/subagent.md § Lane-slot waits).
    # Time this start spent queued at its start queues in total, ms (the paused
    # part of the startup clock); 0 when every queue was free.
    _start_queue_wait_ms: float = 0.0
    # ``_start_queue_wait_ms`` measured on the monotonic clock, accumulated beside
    # it; the startup watchdogs subtract it from a span measured on that clock.
    _start_queue_wait_mono_ms: float = 0.0
    # True once the durable row was written ``running`` -- at the FIRST stream
    # event addressed to the run's own session, not at execution start, so a row is never
    # ``running`` while the session is still being created (RFC §4.4).
    _taskq_running_marked: bool = False
    # Provider built by a StartCollector's late adoption, handed to the run
    # that was waiting for it; None otherwise.
    _late_start_provider: Any = None
    # The live WaitRecord (as a dict) while this run has yielded its lane
    # slot for a wait; None while it holds a slot or has none to hold.
    _wait_record: Any = None
    # Set when the run's lane slot was yielded for a wait and a resume entry
    # is queued in admission; cleared when the slot is granted back.
    _resume_pending: bool = False
    # Awaited children this run released as deferral-held
    # (``taskq_release_deferred_async``); no wait of this run awaits them again.
    _deferred_released: set[str] = field(default_factory=set)
    # Awaited children with no store row that ended during this run's current
    # children wait; emptied when a new wait yields the slot.
    _rowless_ended: set[str] = field(default_factory=set)
    # The run loop's wake-up for a yielded slot: set by ``resume_grant`` when
    # the pump hands the slot back, or by the dependency coordinator's
    # ``on_fail`` when the wait ended in failure (``_wait_failed`` names why),
    # or by the reaper sweep when the run's own runtime handle reads dead
    # (``_runtime_gone`` is the (event, handle) pair it set, so only that wait
    # honours it). None while the run holds its slot.
    _resume_event: Any = None
    _wait_failed: str = ""
    _runtime_gone: Any = None
    # True while a dependency park's report is on the store's writer thread, the
    # window before ``yield_slot`` sets ``_slot_released``. The pump's live-waiter
    # snapshot (``taskq_sweep_pass``) counts it, so a wake that lands in that
    # window goes through admission instead of moving the row to ``retry_wait``.
    _dependency_parking: bool = False
    # One wake-up per caller waiting in ``wait_done``; a write of a true ``done``
    # calls each (``_DoneFlag``). Empty except during such a wait.
    _done_wakers: list[Callable[[], None]] = field(default_factory=list, repr=False, compare=False)
    # The wake-up for a start released from the spawn-approval prompt and
    # waiting to be metered into startup by the pump (``_admit_released_start``).
    # None except during that wait.
    _start_release: Any = None
    # True once the terminal report's `_on_done` injection has RETURNED, i.e.
    # the outcome actually reached the parent. Distinct from `_finalized` (the
    # claim, taken before delivery is attempted) and from the "delivered"
    # tombstone (written later, after teardown). Read by `cancel_all()` to tell
    # a report cancelled BEFORE delivery — which must be made recoverable on the
    # next start — from one cancelled AFTER it, which must not be re-delivered.
    _reported_to_parent: bool = False
    # Set by the run's teardown when its kill left the process standing and no
    # tombstone exists yet (a completed run). The terminal report reads it: a
    # delivery the parent acknowledged writes the ``delivered`` tombstone with
    # ``leaked_process`` so the next start ends the process without a notice.
    _leaked_process: bool = False
    # Set by the run's teardown whenever its kill reported a failure or had not
    # decided at its bound, whatever the outcome. ``_late_kill`` is the kill
    # task the bound stopped waiting for, which runs on. Recovery and a
    # continuation read both (:meth:`process_stop_unconfirmed`), so neither
    # starts the conversation again beside a process that may still run it.
    _kill_unconfirmed: bool = False
    _late_kill: Any = None
    # The run's final ACP ``stop_reason`` and its ``classify_stop_reason``
    # class (a ``STOP_CLASS_*`` value), recorded by ``_run_inner`` on the
    # completion that ended the run
    # and carried on the ``subagent_done`` event so the parent sees WHY the run
    # ended, not only whether ``error`` is set. Empty until the run completes.
    stop_reason: str = ""
    stop_class: str = ""
    stale_idle_secs: float | None = None
    # True when the delivered ``result`` is a PARTIAL: text streamed before a
    # non-success completion (stall, cancel, error). The parent must not read
    # it as a finished answer.
    partial: bool = False
    # True when the run ended NORMALLY but its final segment carries a tool
    # call written as prose (``has_leaked_tool_call``): that call never ran,
    # so the requested output may be missing although the run completed.
    # Notice-only: the outcome stays completed (earlier calls may have taken
    # effect); the parent is told to check the work (LEAKED_TOOL_CALL_NOTE).
    leaked_tool_call: bool = False
    # Why this run's session started without Crew's MCP tools, as one clause: a
    # ``.claude`` settings file in its folder that Crew could not govern withheld
    # the whole array. Recorded when the session is established; "" when the
    # tools were delivered.
    crew_tools_withheld: str = ""
    # What a person approved on this run's spawn card when its backend runs without
    # guards of its agent's own file: ``(agent, backend, guards)``. A continuation
    # and a retry carry it (``subagent_backend_guards.consent_covers``).
    guard_consent: tuple | None = field(default=None, kw_only=True)
    # The line saying this run's backend runs without its agent's guards, when no
    # dashboard tab of its origin could show it, and the line saying the agent's own
    # file refuses every shell command; its completion carries both.
    guard_note: str = ""
    # The (agent, backend, guards) set of that line until the run's outcome reaches
    # its parent, which records it as said (``subagent_backend_guards.note_reached``).
    _guard_said: tuple | None = None
    # Continue-nudges already spent recovering a ``stalled`` / ``recovering``
    # completion in place (``STOP_RECOVERY_MAX_RETRIES`` budget, shared with
    # the main chat's ``slot._tool_stall_retries``).
    _stop_recovery_used: int = 0

    def reap_deadline(self, live_default: float) -> float:
        """The deadline the reaper holds this run to, in seconds; 0 is none.

        A run that captured its deadline keeps it, a captured 0 included, so a
        deadline set later is for the next run. Only a run that has not captured
        one yet (parked before its first start) reads *live_default*.
        """
        return self.timeout_secs or (0 if self._deadline_captured else live_default)

    @property
    def made_no_tool_calls(self) -> bool:
        """Did this run neither emit a ``tool_call`` frame nor raise a permission request?

        The pair the replay gates already read as "no side effect happened":
        ``tool_count`` counts ``tool_call`` frames (and approved child
        escalations) and ``turns`` counts the run's own permission requests, so a
        backend that surfaces a gated tool only as a permission request still
        counts as having called a tool. Such a run wrote no file, ran no command
        and made no commit, whatever its text reports.
        """
        return self.tool_count == 0 and self.turns == 0

    @property
    def process_stop_unconfirmed(self) -> bool:
        """May this run's own process still be running after its teardown's kill?

        True when the kill reported a failure, or stopped at its bound and has not
        since ended every process (still running, cancelled, raised, or reported a
        failure itself).
        """
        if not self._kill_unconfirmed:
            return False
        kill = self._late_kill
        if kill is None or not kill.done() or kill.cancelled() or kill.exception() is not None:
            return True
        return kill.result()[0] is not None

    @property
    def crew_tools_withheld_note(self) -> str:
        """The note on this run's result when its session had no Crew tools, else ``""``."""
        reason = self.crew_tools_withheld
        return CREW_TOOLS_WITHHELD_NOTE.format(reason=reason) if reason else ""

    @property
    def stale_turn_end_note(self) -> str:
        """Keep watchdog provenance beside the result, outside its truncation cap."""
        if self.stale_idle_secs is None:
            return ""
        return STALE_TURN_END_NOTE.format(idle_secs=self.stale_idle_secs)

    @staticmethod
    def stale_turn_end_note_from_state(state: dict) -> str:
        """The same note from a run's ``state.json``, for a run the registry does not hold.

        ``state.json`` is agent-writable, so only a finite, non-negative number counts.
        """
        import math

        stale = state.get("stale_idle_secs")
        if not isinstance(stale, (int, float)) or isinstance(stale, bool):
            return ""
        try:
            idle = float(stale)  # a JSON integer can be too large for a float
        except OverflowError:
            return ""
        if math.isfinite(idle) and idle >= 0:
            return STALE_TURN_END_NOTE.format(idle_secs=idle)
        return ""

    @property
    def served_model_unverified(self) -> bool:
        """Was this run pinned to a model while the backend never reported which one served it?"""
        return (
            not is_unpinned_pick(self.requested_model) and not (self.resolved_model or "").strip()
        )

    @property
    def served_model_downgrade(self) -> str:
        """``model <served> (asked for <requested>)`` when they are different models, else ``""``.

        Decided by :func:`kiro_crew.model_registry.is_model_downgrade`, the rule the
        dashboard card's downgrade chip uses. The ids are NOT redacted here: the
        requested one comes from the caller, so each egress that shows this text
        (``subagent_report`` and ``run_views``) redacts it, as it does the served id.
        """
        from kiro_crew.model_registry import is_model_downgrade

        requested = self.requested_model or self.model or ""
        served = self.resolved_model or ""
        if not is_model_downgrade(requested, served):
            return ""
        return f"model {served.strip()} (asked for {requested.strip()})"

    @property
    def ending(self) -> SubagentEnding:
        """The fine-grained ending of this run (see :class:`SubagentEnding`)."""
        return classify_ending(
            user_stopped=self.user_stopped,
            error=self.error,
            deadline_ending=self._deadline_ending,
            partial=self.partial,
        )

    @property
    def outcome(self) -> str:
        """Canonical three-way terminal outcome: 'stopped' | 'failed' | 'completed'.

        THE single source of truth for terminal-state classification, folded from
        :attr:`ending`. Consumers MUST use this (or the ``outcome`` field
        carried on every subagent_done emission) instead of re-deriving from
        ``error``-nullability — the legacy ``error ? failed : completed`` idiom
        silently misreports a user-stopped agent as completed.
        ``stopped``/``error`` remain on the wire for compatibility.
        """
        return self.ending.coarse


# Installed once the dataclass is built, so the field keeps its ``False`` default
# and its ``bool`` type; the class attribute is the write hook from here on.
SubagentInfo.done = _DoneFlag()  # type: ignore[assignment]


# Callback: (subagent_info) -> None
AnnounceCallback = Callable[[SubagentInfo], Awaitable[None]]


async def wait_done(info: SubagentInfo, timeout: float) -> bool:
    """Wait up to *timeout* seconds for *info* to end; True once it has.

    Woken by the write that flips ``done``, whichever path and thread makes it,
    so a caller waiting for a run to end needs no poll interval of its own.
    """
    ended = asyncio.Event()
    loop = asyncio.get_running_loop()

    def wake() -> None:
        try:
            loop.call_soon_threadsafe(ended.set)
        except RuntimeError:
            pass  # the loop closed; nobody is waiting any more

    info._done_wakers.append(wake)
    try:
        if not info.done and timeout > 0:
            await asyncio.wait_for(ended.wait(), timeout)
    except asyncio.TimeoutError:
        pass
    finally:
        info._done_wakers.remove(wake)
    return info.done


def idle_since_activity(info: Any, now: float, mono_now: float | None) -> float:
    """Seconds since *info*'s last activity: on the monotonic clock when the
    run carries its monotonic start stamp and *mono_now* is given, so a host
    sleep, which moves only the wall clock, is not counted as silence."""
    if mono_now is not None and getattr(info, "_exec_started_mono", None) is not None:
        return mono_now - info._last_activity_mono
    return now - info.last_activity


def queue_record_write(info: "SubagentInfo", job: Callable[[], Any]) -> Any:
    """Run *job*, a blocking write of *info*'s record, on a worker thread, in order.

    Call it on the event loop; it answers the ``asyncio.Future`` of the write. The
    write starts once the run's earlier one (``_record_writer``) has landed, so the
    spawn's ``state.json`` is on disk before the run's first tombstone starts, and two
    tombstones of one run land in the order they were asked for: the later one
    replaces the file. Nothing here cancels a write, and an awaiter drains it
    through ``_drain_state_writer``.
    """
    return queue_records_write((info,), job)


def queue_records_write(infos: "Iterable[SubagentInfo]", job: Callable[[], Any]) -> Any:
    """:func:`queue_record_write` for a *job* that writes the record of several runs.

    A wave's delivery settle writes every held member's ``delivered`` tombstone
    in one worker. It starts once the earlier record write of EACH run in *infos*
    has landed, and becomes the newest write of each. With no run it just runs.
    """
    import asyncio

    runs = list(infos)
    earlier = {
        writer
        for writer in (run._record_writer for run in runs)
        if writer is not None and not writer.done()
    }

    async def _in_order() -> Any:
        if earlier:
            # ``asyncio.wait`` neither cancels its members nor raises their errors.
            await asyncio.wait(earlier)
        return await asyncio.to_thread(job)

    writer = asyncio.ensure_future(_in_order())
    for run in runs:
        run._record_writer = writer
    return writer


def seed_run_folder(
    info: "SubagentInfo",
    seed: Callable[..., Any],
    recorded: "Callable[[BaseException | bool], None]",
) -> "BaseException | bool | None":
    """Write *info*'s folder with *seed* (``create_agent_folder``), off a running event loop.

    With no running loop the write runs here, and the answer is True or the error
    it raised. On the loop it is queued on a worker thread (``queue_record_write``)
    and the answer is None: once it has landed, the loop calls *recorded* with True
    or the error, and ``info._spawn_record`` resolves after that call returns, so a
    waiter on it never runs ahead of what records the write's outcome. The fields
    are read here, on the caller's thread: the worker gets values, not the live record.
    """
    import asyncio
    import logging

    fields: dict[str, Any] = dict(
        task=info.task,
        agent=info.agent,
        parent_session=info.parent_session_key,
        max_turns=info.max_turns,
        context_groups=_context_groups_field(info),
        delegation=info.delegation,
        backend=info.backend,
        require=info.require,
        depth=info.depth,
        silent=info.silent,
        label=info.label,
        memory_store=info.memory_store,
        execution_context=info.execution_context,
        memory_mode=info.memory_mode,
        app=info.app,
    )

    def _write() -> None:
        seed(info.id, **fields)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            _write()
        except Exception as exc:
            return exc
        return True
    settled: asyncio.Future[None] = loop.create_future()

    def _settled(done: "asyncio.Future[Any]") -> None:
        failure: BaseException | None = (
            asyncio.CancelledError("the folder write was cancelled")
            if done.cancelled()
            else done.exception()
        )
        try:
            recorded(failure or True)
        except Exception:
            # A done-callback's error reaches only the loop's handler.
            logging.getLogger("kiro_crew.subagent").exception(
                "Recording the start of subagent %s failed", info.id
            )
        finally:
            if not settled.done():
                settled.set_result(None)

    info._spawn_record = settled
    queue_record_write(info, _write).add_done_callback(_settled)
    return None


def _context_groups_of(info: "SubagentInfo") -> frozenset[str]:
    """The switchable context groups this run KEEPS.

    One source of truth for the run's scope, shared by the ``build_message``
    call that applies it and the ``state.json`` record a continuation reads it
    back from, so the two cannot drift.
    """
    return frozenset(
        group
        for group, on in (
            (CONTEXT_GROUP_MEMORY, info.include_memory),
            (CONTEXT_GROUP_LESSONS, info.include_lessons),
            (CONTEXT_GROUP_PROJECT, info.include_project),
        )
        if on
    )


def _context_groups_field(info: "SubagentInfo") -> str:
    """``state.json`` encoding of the run's scope: comma-joined, sorted."""
    return ",".join(sorted(_context_groups_of(info)))
