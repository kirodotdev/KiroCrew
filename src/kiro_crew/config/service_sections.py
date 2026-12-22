"""Sections that configure the gateway's background services.

Owns the DTOs and defaults for ``taskrunner``, ``messaging``, ``cron``, ``routing``,
``cron_history``, ``monitoring``, ``heartbeat``, ``watchdog`` and ``power``. The monitoring
runtime bounds come from ``monitoring.limits``, their single owner.
``config.sections`` re-exports every name; this module never imports it, the
loader, schema or validation.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta, field_default
from kiro_crew.monitoring.limits import (
    DEFAULT_RUNTIME_CEILING_SECS,
    MAX_BUDGET_NOTICE_PCT,
    MAX_RUNTIME_CEILING_SECS,
)
from kiro_crew.work_vocab import (
    WORK_MAX_DEPTH_DEFAULT,
    WORK_MAX_DEPTH_MAX,
    WORK_MAX_DEPTH_MIN,
)

DEFAULT_MAX_PARALLEL_STEPS = (
    0  # 0 = auto: host memory over the per-agent cost (compute_memory_sized_parallel_cap)
)


#: ``cron.max_workers``: how many script and command crons run at once.
CRON_MAX_WORKERS_DEFAULT = 4
CRON_MAX_WORKERS_MIN = 1
CRON_MAX_WORKERS_MAX = 32


@dataclass
class TaskRunnerConfig:
    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Enabled",
            "Show Task Runner in the sidebar and let new runs start. Off by default. "
            "Off hides the sidebar row and refuses every new start (the "
            "page, the task_run tool, the task run command and a saved task-plan "
            "workflow); runs already going keep going and their pages stay open.",
        ),
    )
    max_parallel_steps: int = field(
        default=DEFAULT_MAX_PARALLEL_STEPS,
        metadata=_meta(
            "Max Parallel Steps",
            "Maximum task steps to run in parallel. 0 = auto: a host-safe cap sized from available memory and agent.subagent_cost_gb, between 3 and agent.subagent_auto_max (3 when memory cannot be read). A positive value only *lowers* concurrency — it is capped at the auto maximum and can never exceed the host-safe limit.",
        ),
    )
    workspace_dir: str = field(
        default="",
        metadata=_meta(
            "Workspace Folder",
            "Absolute path where task runner executions run. When set, "
            "every execution operates in this folder instead of a per-run scratch "
            "directory, so the task runner works on the intended target location. "
            "Empty = use the default per-run workspace directory.",
        ),
    )
    test_command: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Test Command",
            'Argument list run after each step, no shell (e.g. ["python", "-m", '
            '"pytest", "-q"]). Exit 0 verifies the step. Empty = not configured.',
            restart=True,
        ),
    )
    require_verification: bool = field(
        default=False,
        metadata=_meta(
            "Require Verification",
            "Fail a step unless its test command exited 0; refuse a run with none to run.",
            restart=True,
        ),
    )


@dataclass
class MessagingConfig:
    use_transport: bool = field(
        default=True,
        metadata=_meta(
            "Use Transport",
            "Route inbound Slack messages through the SlackTransport → TurnDriver → "
            "SlackRenderer channel-neutral path instead of the native handle_message "
            "monolith. Default ON in Kiro Crew (the transport abstraction is the canonical "
            "path, shared with future channels). Set to false to fall back to the legacy "
            "native handler.",
        ),
    )
    dm_scope: str = field(
        default="per-channel-peer",
        metadata=_meta(
            "DM Session Scope",
            "How direct-message conversations map to sessions. 'per-channel-peer' "
            "(default) keeps one session per (channel, user), so the same person on "
            "Telegram vs WeCom stays isolated. 'unified' collapses all DMs into one "
            "shared session per agent for cross-surface continuity. Takes effect at "
            "the next restart: each conversation's generation counter is seeded from "
            "the namespace in force at boot, so switching namespaces live could "
            "resume a stale session persisted under the other one.",
            restart=True,
            # __post_init__ reads any other value as per-channel-peer.
            enum=["per-channel-peer", "unified"],
        ),
    )
    idle_reset_minutes: int = field(
        default=0,
        metadata=_meta(
            "DM Idle Reset (minutes)",
            "Start a fresh session generation when a DM arrives after this many "
            "minutes of inactivity. 0 (default) disables idle reset.",
        ),
    )
    daily_reset_hour: int = field(
        default=-1,
        metadata=_meta(
            "DM Daily Reset Hour",
            "Local-time hour (0-23) at which the next DM starts a fresh session "
            "generation once per day. -1 (default) disables daily reset.",
            min=-1,
            max=23,
        ),
    )
    queue_mode: str = field(
        default="steer",
        metadata=_meta(
            "DM Queue Mode",
            "How a DM that arrives while a turn is running is handled. 'steer' "
            "(default) folds it into the running reply; 'queue' holds it and runs "
            "it after the current turn finishes.",
            # __post_init__ reads any other value as the field default.
            enum=["steer", "queue"],
        ),
    )

    def __post_init__(self) -> None:
        # Fail safe on hand-edited values (mirrors WeComConfig): an unknown scope
        # narrows to per-peer sessions whatever the default is, since "unified"
        # puts two people's DMs in one session; an unknown mode falls back to the
        # field default; and the reset windows clamp to valid ranges so a bad
        # config can't wedge dispatch.
        if self.dm_scope not in ("per-channel-peer", "unified"):
            self.dm_scope = "per-channel-peer"
        if self.queue_mode not in ("steer", "queue"):
            self.queue_mode = field_default(MessagingConfig, "queue_mode")
        self.idle_reset_minutes = max(0, self.idle_reset_minutes)
        if not 0 <= self.daily_reset_hour <= 23:
            self.daily_reset_hour = -1


@dataclass
class CronConfig:
    sign_in_notice: bool = field(
        default=True,
        metadata=_meta(
            "Sign-in notice for held runs",
            "Tell the job's owner when a scheduled run is not started because this host's own "
            "sign-in has expired: the dashboard bell, the job's conversation or channel, or a "
            "direct message, once per wait. Off tells nobody, for every job on this gateway, "
            "silent jobs, Bot check-ins and jobs other people scheduled included; the Schedules "
            "page still shows the held run as an error with the sign-in remedy. Only an edition "
            "whose tools sign in with the host's credential holds a run.",
        ),
    )
    max_workers: int = field(
        default=CRON_MAX_WORKERS_DEFAULT,
        metadata=_meta(
            "Cron worker pool size",
            "How many script and command crons run at the same time; more wait in line. "
            f"From {CRON_MAX_WORKERS_MIN} to {CRON_MAX_WORKERS_MAX}: a value out of range "
            "is held to the nearest end, and anything that is not a whole number reads as "
            f"the default, {CRON_MAX_WORKERS_DEFAULT}. Agent crons are not counted here. "
            "Takes effect at the next gateway start.",
            restart=True,
            min=CRON_MAX_WORKERS_MIN,
            max=CRON_MAX_WORKERS_MAX,
        ),
    )

    def __post_init__(self) -> None:
        # A hand-edited value must not wedge cron dispatch: 0 workers runs nothing.
        value = self.max_workers
        if isinstance(value, bool) or not isinstance(value, int):
            self.max_workers = CRON_MAX_WORKERS_DEFAULT
        else:
            self.max_workers = min(max(value, CRON_MAX_WORKERS_MIN), CRON_MAX_WORKERS_MAX)


#: The modes of the event-routing core (``event_router`` and the parts on it). ``off``
#: keeps today's code paths; ``shadow`` keeps them and runs the core alongside, which
#: records what it would have done and acts on nothing; ``on`` runs every part on the
#: core.
ROUTING_MODES: tuple[str, ...] = ("off", "shadow", "on")

#: The parts of the core ``routing.fallback`` may send back to their old path one by
#: one: the event sources on the router, then the shared watch, delivery and clock.
ROUTING_PARTS: tuple[str, ...] = (
    "cron",
    "mcp_events",
    "channel_host",
    "webhooks",
    "register_hook",
    "watches",
    "delivery",
    "scheduler",
    "automation",
)


@dataclass
class RoutingConfig:
    core: str = field(
        default="off",
        metadata=_meta(
            "Event routing core",
            "How schedules, check-ins, monitors, MCP events, channel messages and "
            "webhooks reach their handlers. 'off' (default) keeps today's code. "
            "'shadow' keeps it and runs the new core alongside, which only records "
            "what it would have done. 'on' runs them all on the new core. Most "
            "parts read it at each event; watches and scheduler apply at the next "
            "gateway start, and a channel server's poll at its next connection.",
            # __post_init__ reads any other value as off.
            enum=list(ROUTING_MODES),
        ),
    )
    fallback: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Event routing fallback",
            "Parts that stay on today's code while the core is shadow or on: any of "
            + ", ".join(ROUTING_PARTS)
            + ". An emergency switch for one part; unknown names are ignored. "
            "watches and scheduler change at the next gateway start.",
        ),
    )

    def __post_init__(self) -> None:
        # A hand-edited unknown mode keeps today's code path.
        if self.core not in ROUTING_MODES:
            self.core = "off"
        raw = self.fallback if isinstance(self.fallback, list) else []
        self.fallback = [part for part in raw if part in ROUTING_PARTS]

    def mode(self, part: str) -> str:
        """The mode *part* runs in: ``off`` when it falls back, else ``core``."""
        return "off" if part in self.fallback else self.core


@dataclass
class CronHistoryConfig:
    cron_summary_cap: int = field(
        default=200,
        metadata=_meta("Summary Cap", "Max characters for run summary field."),
    )
    cron_trace_cap_kb: int = field(
        default=50,
        metadata=_meta("Trace Cap KB", "Max kilobytes for run trace field."),
    )
    cron_max_records_per_job: int = field(
        default=100,
        metadata=_meta("Max Records Per Job", "Max history records kept per job file."),
    )
    cron_max_index_records: int = field(
        default=2000,
        metadata=_meta("Max Index Records", "Max records in the global index."),
    )

    def __post_init__(self) -> None:
        # A negative cap is unreadable: ``trace[:-1024]`` drops the END of the trace and
        # a negative summary cap does the same. Read it as the field default; 0 keeps its
        # current meaning (``_trim_file`` skips trimming at 0).
        for name in (
            "cron_summary_cap",
            "cron_trace_cap_kb",
            "cron_max_records_per_job",
            "cron_max_index_records",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                setattr(self, name, field_default(CronHistoryConfig, name))


@dataclass
class MonitoringConfig:
    """Monitor arming preference and finite wall-clock policy.

    The preference changes tool guidance, not eligibility. The runtime ceiling
    is checked whenever a budget is written (monitor tools, API mutations,
    structured-monitor writes); persisted records are not re-checked on load.
    Raising it never extends an existing loop's stored budget or creation time.
    """

    max_runtime_secs: int = field(
        default=DEFAULT_RUNTIME_CEILING_SECS,
        metadata=_meta(
            "Maximum monitoring runtime (seconds)",
            "Finite wall-clock ceiling for new and updated monitors. Accepts up to "
            "2592000 seconds (30 days). Raising this limit never extends an existing deadline.",
            min=1,
            max=MAX_RUNTIME_CEILING_SECS,
        ),
    )

    prefer_structured_arming: bool = field(
        default=False,
        metadata=_meta(
            "Prefer the structured monitor when arming",
            "Which side has to justify itself before a supported pull request is "
            "watched. Off, the default and the shipped wording: the structured "
            "monitor monitor_watch is admissible only once the caller has "
            "satisfied itself that the objective is fully determined by typed "
            "provider facts, a judgement that leans to the prompt loop whenever "
            "the caller is unsure. On: a supported pull request is enough, and "
            "the prompt loop monitor_start becomes the exception that needs its "
            "own reason. Both positions send evidence the typed provider cannot "
            "observe -- comments, advisory review findings -- to the prompt loop, "
            "so this moves the burden rather than swapping two defaults. What it "
            "changes is the text those two descriptions give the agent: it does "
            "not refuse either tool and cannot guarantee which one the agent "
            "picks. Neither path is gated by this key -- both are armable with it "
            "off -- so turning it on grants no new unattended capability. The "
            "value is read afresh every time the tool list is built, so no "
            "gateway restart is needed; a session already open keeps the tool "
            "list it was given, so the change reaches the next session. Two "
            "things to know before turning it on. The structured path observes "
            "typed provider facts only -- lifecycle, checks, mergeability, "
            "review decision, review threads -- and not generic comments or "
            "advisory review findings, so an objective that depends on reading "
            "those still needs the prompt loop. And this key is reversible but "
            "a person's stop of an armed structured monitor is not: a Stop from "
            "the dashboard records a retained USER_STOP outcome that refuses a "
            "re-arm, so moving such a session to the prompt loop needs its owner "
            "to clear that record in the dashboard's monitor popover first. A "
            "stop the agent makes through monitor_stop does not hold the "
            "session: that session's own monitor_watch or monitor_start can arm "
            "again.",
        ),
    )

    budget_notice_pct: int = field(
        default=0,
        metadata=_meta(
            "Budget notice on a watch's wake (percent)",
            "When a structured watch's wake arrives with this share or more of its agent "
            "turns, tokens or runtime used, the wake carries one extra line stating the "
            "used and the total of each bound, so the agent can ask for a larger budget "
            "with monitor_update before the watch stops. 0 turns it off and the wake is "
            "unchanged. Accepts 1 to 99; any other value reads as 0. Read on every wake, "
            "so no restart is needed.",
            min=0,
            max=MAX_BUDGET_NOTICE_PCT,
        ),
    )

    require_system_cli: bool = field(
        default=False,
        metadata=_meta(
            "Monitors run only system-installed gh, glab and az",
            "Which gh, glab and az the pull request and workflow-run monitors may "
            "run with the owner's sign-in. Off, the default: the copy the gateway "
            "user could run in a terminal, under the rule Issue Radar and the pull "
            "request sidebar use, so a user-owned install (Homebrew, a package "
            "manager's own bin directory) works. On: only a copy owned by root, "
            "unwritable by this account through every parent, at a path with no "
            "symbolic links. Set it with kirocrew "
            "config set or config.json; KIROCREW_PROVIDER_BIN_STRICT=1 also turns "
            "it on. Read on every probe, so no restart is needed.",
        ),
    )


@dataclass
class HeartbeatConfig:
    """Heartbeat background task queue (~/.kiro/crew/workspace/HEARTBEAT.md)."""

    default_deliver: str = field(
        default="slack",
        metadata=_meta(
            "Default delivery",
            "Where a heartbeat completion with no inline <!-- deliver:... --> tag is "
            "routed: 'slack' (Slack DM + dashboard bell, the default) or 'dashboard' "
            "(dashboard slot + bell only, no Slack). Per-task deliver tags always "
            "override this.",
            # The loader reads any other value as 'slack', so the write gate
            # refuses it instead of storing what the reader drops.
            enum=["slack", "dashboard"],
        ),
    )
    keep_backoff: bool = field(
        default=False,
        metadata=_meta(
            "Space out a retained task",
            "A heartbeat task that keeps being retained (it answers HEARTBEAT_KEEP, fails, "
            "times out or is refused by fair admission) waits 1, 2, 4, 8 and then 15 minutes "
            "between runs instead of running on every 60-second tick, and stays in "
            "HEARTBEAT.md meanwhile. Each run starts a new session, so spacing the retries "
            "saves the context it builds. A new or edited task runs on the next tick; a "
            "restart starts the ladder again. Off by default: every retained task runs on "
            "every tick.",
        ),
    )


@dataclass
class WatchdogConfig:
    """ACP per-session watchdog / liveness-oracle tuning (acp/session_handle_watchdog.py).

    Wellness (the liveness oracle) is the primary detector; these windows govern
    only the UNKNOWN-verdict backstop class and the hard cap on the WORKING
    readings that cannot be tied to the work. Every watchdog action is non-lethal
    (auto-recovery, never a silent kill).
    """

    check_after_secs: float = field(
        default=60.0,
        metadata=_meta(
            "Check after (s)",
            "Idle seconds on a turn before the liveness oracle is consulted at all. "
            "Below this, the dispatch loop does no watchdog work.",
        ),
    )
    stale_window_secs: float = field(
        default=600.0,
        metadata=_meta(
            "Stale probe window (s)",
            "Idle seconds before an UNKNOWN-verdict model-wait turn is safe-probed "
            "via session/cancel. Probes are non-lethal, but a probe of a LIVE think "
            "cancels and regenerates it, so the window must clear an ordinary "
            "silent think. Default 10 min. A think the oracle can attest (an "
            "established backend socket) gets the longer model-silent window "
            "instead, so this one governs only thinks with no such evidence: a "
            "host without procfs, or a backend connection that is momentarily "
            "down. Its cost is wedge-recovery latency on a runtime that is "
            "already dead, never lost work.",
        ),
    )
    tool_stall_suspect_secs: float = field(
        default=5400.0,
        metadata=_meta(
            "Tool stall suspect (s)",
            "Idle seconds before an UNKNOWN-verdict in-flight tool is cancelled and "
            "the turn routed to tool-stall recovery (continue-nudge, no re-run of "
            "the original message). WORKING tools (a matched live build child, an "
            "MCP subtree with CPU movement) are never cancelled regardless of "
            "duration, so this window governs only what the liveness oracle cannot "
            "attest. Default 90 min: it clears every shipped budget a single tool "
            "call can legitimately spend silent (the task runner's 90-minute test "
            "command, a full test suite with one retry in one shell call) while "
            "still landing inside the turn's own ceiling "
            "(agent.chat_turn_timeout_secs) so recovery is reachable. Enforcement is "
            "at handle construction, not config load: a window past the headroom "
            "fraction of the transport's per-prompt timeout is clamped with a "
            "warning, while one that merely exceeds agent.chat_turn_timeout_secs is "
            "warned about but left as set, because the same handle also serves "
            "callers that pass a larger prompt timeout (review and cron turns).",
        ),
    )
    tool_stall_hard_cap_secs: float = field(
        default=7200.0,
        metadata=_meta(
            "Hard cap (s)",
            "Absolute ceiling for UNKNOWN-verdict forbearance (e.g. the extended "
            "probably-thinking window) and for any per-agent "
            "watchdog_tool_stall_* override. Also bounds an opaque MCP tool "
            "whose only WORKING evidence is movement somewhere in the runtime's "
            "process tree, and a Windows shell tool whose only WORKING evidence "
            "is CPU movement in processes started since its dispatch, and a model "
            "wait's WORKING reading. Every other WORKING reading (a matched shell child, "
            "a declared wait, a keepalive-pinging core tool) is deferred before "
            "this cap is consulted and is bounded only by the turn's own ceiling. "
            "Default 2h, clamped against the transport's per-prompt timeout like "
            "the suspect window.",
        ),
    )
    model_silent_probe_secs: float = field(
        default=1800.0,
        metadata=_meta(
            "Silent-think probe window (s)",
            "Extended probe window for a model-wait with an established backend "
            "connection but flat counters (non-streamed server-side reasoning, "
            "e.g. long xhigh thinks). Probing a live think cancels and regenerates "
            "it, so this window is deliberately generous: 30 min clears the long "
            "end of an extended-effort think.",
        ),
    )
    remote_flat_probe_secs: float = field(
        default=0.0,
        metadata=_meta(
            "Remote-call stall window (s)",
            "Idle seconds before an MCP tool that looks blocked on its own remote "
            "call is cancelled and the turn routed to tool-stall recovery. The "
            "shape is a tool whose process tree shows no CPU or IO movement while "
            "the tool's own MCP server, or a process it started, holds an "
            "established TCP connection: a remote call waiting on a peer that may "
            "never answer. The server is recognized by the command the session "
            "launched it with, so another server's persistent connection never "
            "counts; a server that cannot be recognized exactly once (a launcher "
            "that re-executes under a different command line, or a second copy "
            "of it on the same runtime) keeps the full window. The window is "
            "measured from the last stream frame or the last probe that saw the "
            "tree move, whichever is later, so a slow stream that moves bytes now "
            "and then keeps the full tool_stall_suspect_secs window. Linux and "
            "macOS only; Windows has no socket view and keeps the full window. "
            "Off (0) by default; 900 is the suggested value when opting in. "
            "Clamped against the transport's per-prompt timeout like the other "
            "windows.",
        ),
    )
    builtin_tool_silence_secs: float = field(
        default=300.0,
        metadata=_meta(
            "Built-in tool silence (s)",
            "Seconds a non-shell built-in tool call (a file edit, a read, a search, a "
            "fetch) may go with no frame for it before it is cancelled and the agent "
            "is told it timed out, so it can retry. Counted from the call's dispatch "
            "and restarted by any frame for that call; time spent waiting on a person "
            "(an approval card, an MCP question) is not counted, and the answer "
            "restarts it. A shell call keeps the liveness-oracle rules instead. This "
            "and the three bounds below run only while Kiro Crew can see the call's "
            "activity: a call whose activity may be out of sight (one a frame of an "
            "unknown kind names, a sub-agent call whose sub-agent's frames may not have "
            "reached the session) loses its timer, and no call is judged while a KAS "
            "hook runs or another request is reading the session's frames; such a call "
            "is left to the liveness oracle and tool_stall_hard_cap_secs. Default 5 "
            "min; 0 turns the timer off for these calls. Never longer than "
            "tool_stall_hard_cap_secs. Applies on kiro-cli and KAS, whose tool frames "
            "say which calls an MCP server served.",
        ),
    )
    mcp_network_silence_secs: float = field(
        default=300.0,
        metadata=_meta(
            "MCP network tool silence (s)",
            "The same per-call silence bound for a tool on an MCP server the session "
            "declared with a url. Any frame the harness sends for that call restarts "
            "it. Default 5 min; 0 turns it off.",
        ),
    )
    mcp_stdio_silence_secs: float = field(
        default=1800.0,
        metadata=_meta(
            "MCP stdio tool silence (s)",
            "The same per-call silence bound for a tool on any other MCP server, Kiro "
            "Crew's own included. Kiro Crew's own long tools (wait, ask_question, the "
            "browser's hand-back) send a heartbeat about every 30 s, so they are never "
            "cut short while they work. Kiro Crew's sub-agent tools (spawn_run, "
            "spawn_continue, spawn_sub_agents) are bounded by subagent_silence_secs "
            "instead. Default 30 min; 0 turns it off.",
        ),
    )
    subagent_silence_secs: float = field(
        default=600.0,
        metadata=_meta(
            "Sub-agent call silence (s)",
            "The same per-call silence bound for a sub-agent call (the harness's own "
            "sub-agent tool, spawn_run, spawn_continue, spawn_sub_agents), counted "
            "from the sub-agent's own activity: its frames, and any tool call it has "
            "open, which holds the timer while it runs. A kiro-cli sub-agent call has "
            "no timer once any frame on its runtime may have missed the session this "
            "turn: while another session shares the runtime, even for a moment, its "
            "sub-agent's frames are dropped. Default 10 min; 0 turns it off.",
        ),
    )
    wellness_sample_secs: float = field(
        default=3.0,
        metadata=_meta(
            "Wellness sample interval (s)",
            "Minimum spacing between CPU/IO counter samples used for movement "
            "deltas in the liveness oracle.",
        ),
    )


@dataclass
class WorkLedgerConfig:
    """Work-ledger nesting (``work_ledger_records.MAX_DEPTH``, read through ``may_conduct``)
    and the remote-dispatch preview (``dashboard.remote_dispatch_headroom``)."""

    max_depth: int = field(
        default=WORK_MAX_DEPTH_DEFAULT,
        metadata=_meta(
            "Max conducting depth",
            "How many levels of the work ledger may conduct: depth 0 is the root, so 2 "
            "(the default) lets a root dispatch one level of conductors whose own items "
            "are workers, and 3 lets those conductors dispatch conductors of their own. "
            f"Accepted range {WORK_MAX_DEPTH_MIN}-{WORK_MAX_DEPTH_MAX}; a value outside it is "
            "refused at load with a warning and the default applies, it is never "
            "clamped. Each extra level multiplies sessions (three levels of three items "
            "is 27), so raise it only where concurrency is already capped per level. "
            "Lowering it does not touch ledgers already open: new ledgers and new items "
            "at the levels it removes are refused.",
            min=WORK_MAX_DEPTH_MIN,
            max=WORK_MAX_DEPTH_MAX,
        ),
    )
    remote_dispatch: bool = field(
        default=False,
        metadata=_meta(
            "Remote dispatch (preview)",
            "Preview: lets a conductor on another machine place work items on this "
            "crew. When true, GET /api/chat/headroom answers this machine's free "
            "memory, CPU load and free scratch disk to the owner, and an owner session "
            "create that carries a work item is refused as crew_busy when one of them is short. Off (the "
            "default): the route answers 404 and no create is checked. Read on every "
            "request, so no restart is needed.",
        ),
    )
    # Measured defaults (RFC wave 6; method and numbers in
    # docs/system-specs/modules/session-control.md, "Wave 6: estimate defaults").
    remote_dispatch_memory_gb: float = field(
        default=5.0,
        metadata=_meta(
            "Remote dispatch memory estimate (GB)",
            "Free memory one dispatched worker needs. A work-item create is refused "
            "as crew_busy when less is free. The default covers the largest measured "
            "worker session process tree. Used only with remote_dispatch on; a "
            "value that is not a positive number uses the default.",
            exclusive_min=0,
        ),
    )
    remote_dispatch_disk_gb: float = field(
        default=5.0,
        metadata=_meta(
            "Remote dispatch disk estimate (GB)",
            "Free scratch disk one dispatched worker needs. A work-item create is "
            "refused as crew_busy when less is free. The default is about twice the "
            "measured size of one self-contained clone with its dependencies. Used "
            "only with remote_dispatch on; a value that is not a positive number "
            "uses the default.",
            exclusive_min=0,
        ),
    )
    remote_dispatch_retire_minutes: float = field(
        default=30.0,
        metadata=_meta(
            "Remote dispatch retire timeout (minutes)",
            "How long a crew a work item is bound to may stay unreachable before the "
            "conductor's next ledger read retires that binding and leaves the item "
            "unbound for redispatch on another crew. Used only with remote_dispatch "
            "on; a value that is not a positive number uses the default.",
            exclusive_min=0,
        ),
    )
    remote_dispatch_tags: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Remote dispatch tags",
            'Words this crew advertises to a dispatching hub, such as ["gpu", "docker"]. '
            "A work item whose requires.tags names a word this list lacks is never "
            "placed here. Each tag is 1-32 characters of a-z, 0-9, '_' or '-', "
            "starting with a letter or digit and holding at least one letter; at most "
            "16. Anything else is dropped. Do not put a host or account name here. "
            "Used only with remote_dispatch on.",
        ),
    )


#: ``power.on_battery`` values. ``normal`` ignores the power source.
ON_BATTERY_NORMAL = "normal"
ON_BATTERY_REDUCED = "reduced"
ON_BATTERY_PAUSED = "paused"
ON_BATTERY_MODES = (ON_BATTERY_NORMAL, ON_BATTERY_REDUCED, ON_BATTERY_PAUSED)


def normalize_on_battery(value: object) -> str:
    """``power.on_battery`` as a known mode; anything else is ``normal``.

    An unknown value keeps today's behaviour rather than guessing a throttle: a
    typo must never silently stop background work.
    """
    if isinstance(value, str) and value.strip().lower() in ON_BATTERY_MODES:
        return value.strip().lower()
    return ON_BATTERY_NORMAL


#: The highest ``power.low_battery_pct``; 0 turns the low-battery note off.
LOW_BATTERY_PCT_MAX = 99


def normalize_low_battery_pct(value: object) -> int:
    """``power.low_battery_pct`` as a level from 1 to 99, else 0 (off).

    A value this read cannot honour (a bool, a string, a number out of range)
    reads as off: the setting only sends a note, so the safe reading of a bad
    value is no note.
    """
    if type(value) is int and 1 <= value <= LOW_BATTERY_PCT_MAX:
        return value
    return 0


@dataclass
class PowerConfig:
    """What this machine does while it runs on battery: how Knowledge Library
    background sweeps run, and whether a low charge sends a note."""

    on_battery: str = field(
        default=ON_BATTERY_NORMAL,
        metadata=_meta(
            "On battery",
            "What Knowledge Library background sweeps do while this machine "
            "runs on battery; nothing else reads it yet. 'normal' (the default) "
            "ignores the power source. 'reduced' cuts each sweep's chunk budget "
            "to a quarter, at least 10 chunks and never more than the "
            "configured budget. 'paused' skips the sweeps until the machine is "
            "back on mains. A document you add yourself always ingests; a folder "
            "you add ingests its first paced batch at once, and the rest of a "
            "large folder arrives with the sweeps, so under 'paused' it waits "
            "for mains. A host that cannot report its power source counts as "
            "plugged in.",
            enum=list(ON_BATTERY_MODES),
        ),
    )
    low_battery_pct: int = field(
        default=0,
        metadata=_meta(
            "Low battery note",
            "Send one notification when this machine runs on battery and its "
            "charge drops to this percent or lower, for example 20. It sends "
            "again after the machine has been back on wall power, or after "
            "Kiro Crew restarts. 0, the default, turns it off. A machine with "
            "no system battery, or one that cannot report its power source "
            "(macOS today), never sends it.",
            min=0,
            max=LOW_BATTERY_PCT_MAX,
        ),
    )
