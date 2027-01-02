"""The ``session`` section, crew records, workspaces, and a session's resolved bindings.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew.config.fields import _meta
from kiro_crew.config.sections_defaults import (
    COMPACTION_METHODS,
    DEFAULT_AUTOCOMPACT_PCT,
    DEFAULT_COMPACTION_METHOD,
    DEFAULT_CREW_LOG_CARRY_PRIME_MAX_UNITS,
    DEFAULT_HARNESS_BACKGROUND_HOLD_SECS,
    DEFAULT_MAX_PER_CREATOR,
    DEFAULT_POOL_SIZE,
    DEFAULT_RECONCILE_MAX_KILLS,
    DEFAULT_SEARCH_SCAN_WINDOW,
    DEFAULT_SESSION_TIMEOUT,
    DEFAULT_WATCHDOG_RSS_MAX_MB,
    MAX_CREW_LOG_CARRY_PRIME_MAX_UNITS,
    MAX_CREW_LOG_WRITER_LANES,
    SectionReader,
)

# Highest dock position a crew may hold. Far above any roster a person drags by
# hand; it only bounds a hand-edited or hostile value.
STAR_ORDER_MAX = 10_000

# How many sessions that run as one Bot may be open at once (``max_workers``): its
# workers and every session a session-control verb opened as the Bot, at any depth
# (``bot_worker_cap``); sub-agent runs are not counted. The
# owner sets it on the Bot's settings page; no Bot tool writes it. 0, the
# default, sets no limit of the Bot's own: the bound on parallel work comes from
# the host's resources unless the owner chooses a number
# (rfc-work-ledger-concurrency-cap.md section 7). The ceiling is the work
# ledger's own open bound (``work_ledger_records.MAX_ITEMS_PER_CONDUCTOR``).
# 0 means the same while the Bot's ``worker_conducts`` switch is on: no fixed
# number stands in for the host's resources (an owner decision in docs/decisions).
BOT_MAX_WORKERS_DEFAULT = 0
BOT_MAX_WORKERS_MIN = 0
BOT_MAX_WORKERS_MAX = 32

# ``session.claude_prompt_cache_ttl``: the two prompt-cache TTLs Claude Code takes
# for its main conversation, and ``auto``, which leaves the choice to it.
CLAUDE_PROMPT_CACHE_TTL_AUTO = "auto"
CLAUDE_PROMPT_CACHE_TTL_CHOICES = ("1h", "5m", CLAUDE_PROMPT_CACHE_TTL_AUTO)


def _archive_retention_days(session_data: dict) -> int:
    """Resolve session.archive_retention_days, normalizing the disable sentinel.

    An explicit ``null`` (``None``) and any negative value both mean "disable
    automatic cleanup"; both normalize to ``-1``.  A non-negative integer is the
    retention window in days.  An omitted key, or a value ``int()`` cannot read,
    takes the field's default (30).
    """
    section = SectionReader(SessionConfig, session_data)
    raw = section.get("archive_retention_days")
    if raw is None:
        return -1
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return section.default("archive_retention_days")
    return val if val >= 0 else -1


def _compaction_method(session_data: dict) -> str:
    """Resolve session.compaction_method to a known method name.

    A name outside ``COMPACTION_METHODS`` (or a non-string) takes the field's
    default, so the coordinator always runs a method it knows. Type handling is
    owned by the schema validation that runs over the raw dict first; a
    non-string here only means that validation was unavailable.
    """
    section = SectionReader(SessionConfig, session_data)
    raw = section.get("compaction_method")
    if not isinstance(raw, str):
        return str(section.default("compaction_method"))
    return raw if raw in COMPACTION_METHODS else str(section.default("compaction_method"))


@dataclass
class SessionConfig:
    timeout_secs: int = field(
        default=DEFAULT_SESSION_TIMEOUT,
        metadata=_meta("Session Timeout", "Idle session timeout in seconds."),
    )
    automated_idle_timeout_secs: int = field(
        default=0,
        metadata=_meta(
            "Idle Timeout After an Automated Turn",
            "Idle timeout in seconds for a session whose last turn no person sent, such as "
            "a scheduled job, a loop wake, a sub-agent completion or an app waking a chat. "
            "Your next message puts the session back on the Session Timeout. Used only when "
            "shorter than the Session Timeout, and not while that is 0. 0 (the default) "
            "turns it off. Read at every idle sweep, so a change needs no restart.",
        ),
    )
    idle_exempt_keys: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Idle-Exempt Sessions",
            "Session keys the idle timeout never ends, for a chat that automation wakes "
            "hours apart. A dashboard chat's key is dashboard: followed by the sid in its "
            "URL, e.g. dashboard:chat-12-1790000000, unless the tab is linked to a cron job "
            "or a channel thread, which uses that link's key instead, e.g. cron:<job id>. "
            "Closing a dashboard or cron tab still ends its process; a channel thread's "
            "session belongs to the channel, so closing its viewer does not. The Watchdog "
            "RSS Limit, when set, still applies. A listed session with no tab, such as a "
            "cron job that runs without one, keeps running even after its job is deleted, "
            "so take a deleted job's key off the list. The RSS limit or a gateway restart "
            "still ends it. On the kiro-cli or KAS backend, a Kiro sign-out from the dashboard "
            "ends it at once, whatever account it signed in with. After any other switch or "
            "sign-out of the Kiro account it signed in with, the next dashboard chat turn ends "
            "it, and so does the next session start or reuse elsewhere, such as an agent cron "
            "run, a channel reply or a task step, unless Kiro Crew then cannot tell which "
            "account is signed in, as with a social login. A session that "
            "is mid-turn then ends later instead, when its next turn starts or at a later "
            "dashboard chat turn or session start. At most 10 keys are kept.",
        ),
    )
    empty_response_auto_continue: bool = field(
        default=True,
        metadata=_meta(
            "Auto-Continue on Empty Response",
            "After the model returns an empty response twice in a row, "
            "automatically send a 'continue' nudge on the same session "
            "(transcript-visible, bounded by Max Auto-Continues on Empty "
            "Response).",
        ),
    )
    empty_response_max_continues: int = field(
        default=1,
        metadata=_meta(
            "Max Auto-Continues on Empty Response",
            "How many 'continue' nudges may run back to back before the "
            "runner gives up and asks for a message (1-10). Above 1 the "
            "recovery notice shows progress ('recovery 2 of 3'). Useful "
            "during provider-instability windows where each continuation "
            "makes real progress before failing the same way. Only applies "
            "while Auto-Continue on Empty Response is enabled.",
        ),
    )
    autocompact_pct: float = field(
        default=DEFAULT_AUTOCOMPACT_PCT,
        metadata=_meta(
            "Auto-Compact Threshold",
            "Context usage percentage at which auto-compaction triggers (5-90).",
        ),
    )
    background_compaction: bool = field(
        default=True,
        metadata=_meta(
            "Background Compaction",
            "On a Kiro Agent dashboard chat (not a scheduled job's chat) whose Auto-Compact "
            "Threshold is 50% or more and whose model window is 400K tokens or more, write "
            "the summary in the background while the chat keeps working, starting 10 points "
            "below the lower of the threshold and 80%, and move the chat to a new session "
            "seeded with it between two turns, instead of stopping a turn to compact. Other "
            "chats keep the usual "
            "compaction. Read at each turn, so a change needs no restart.",
        ),
    )
    context_cap: bool = field(
        default=True,
        metadata=_meta(
            "Conductor Context Cap",
            "Trim a goal conductor's or a Bot's own chat on the KAS backend at the "
            "start of a dashboard turn, only once its prompt cache has expired: a chat over "
            "200K tokens whose previous turn ended 5 minutes or more ago starts that "
            "turn on a new session seeded with its session-ledger snapshot, a list "
            "of its tool results and the newest messages as text. A chat whose cache "
            "is still warm is never trimmed, at any size. Older messages and tool "
            "output stay in the chat's transcript. Read at each turn start, so a "
            "change needs no restart.",
        ),
    )
    worker_context_cap: bool = field(
        default=False,
        metadata=_meta(
            "Worker Context Cap",
            "Trim a dispatched worker's or a Bot's worker's chat on the KAS backend the "
            "same way as the Conductor Context Cap, over 300K tokens and only once its "
            "prompt cache has expired (previous turn ended 5 minutes or more ago). A "
            "warm cache is never trimmed. Off by default. Read at each turn start, so "
            "a change needs no restart.",
        ),
    )
    idle_compaction: bool = field(
        default=False,
        metadata=_meta(
            "Compact Idle Chats Before Cache Expiry",
            "When a dashboard chat has been idle for slightly less than its "
            "backend's prompt-cache lifetime, compact it once so your next turn "
            "re-sends a summary instead of the full history. It saves credits only "
            "on large chats you come back to: each idle compaction is an extra "
            "model call that can cost about as much as one or two replies in that "
            "chat, even if you never return, if you return "
            "just after it starts you wait for it to finish, up to the compaction "
            "wait limit plus about 20 seconds (5 minutes by default), "
            "and the summary loses detail from earlier in the conversation. The "
            "dashboard shows the cost of a reply below it when that cost is known. "
            "Only "
            "chats whose context is at least Idle Compaction Minimum Context full "
            "are compacted. Backends with an unknown cache lifetime are skipped.",
        ),
    )
    idle_compaction_min_context_pct: float = field(
        default=50.0,
        metadata=_meta(
            "Idle Compaction Minimum Context",
            "Context usage percentage below which an idle chat is left alone. "
            "Below about 40% a compaction costs more than re-sending the history "
            "it replaces, so values below 40 are raised to 40 (40-90).",
        ),
    )
    claude_prompt_cache_ttl: str = field(
        default="1h",
        metadata=_meta(
            "Claude Chat Prompt Cache",
            "How long the Claude Code backend keeps a dashboard chat's prompt "
            "cached between turns. 1h (the default) keeps it through idle breaks "
            "up to an hour, so a reply after a pause re-reads the history at the "
            "cached rate; each cache write costs 2x the input price instead of "
            "1.25x. 5m is cheaper for chats you answer within five minutes. auto "
            "leaves the choice to Claude Code (one hour on a subscription within "
            "plan usage, else five minutes). Scheduled jobs and other non-chat "
            "sessions are left to Claude Code. A CLAUDE_CODE_PROMPT_CACHE_TTL "
            "already in the environment, or a promptCacheTtl in a Claude Code "
            "settings file, wins. Applies to chats started after the change.",
            enum=list(CLAUDE_PROMPT_CACHE_TTL_CHOICES),
        ),
    )
    compact_wait_secs: float = field(
        default=0.0,
        metadata=_meta(
            "Compaction Wait Budget",
            "Seconds to wait for a compaction to finish: automatic, the task "
            "runner's context-overflow compaction, and a manual /compact on "
            "any surface. Past it, the session manager's automatic compaction "
            "and the task runner's compaction restart the session, a chat "
            "channel's near-limit compaction gives up and keeps the session, "
            "and a manual /compact reports that it timed out. 0 (the default) "
            "uses the built-in budget. A positive value "
            "below 60 is raised to 60 and a value above 3600 is capped. Raise "
            "it on a host where compaction on a large context window regularly "
            "needs longer than the built-in budget; a stuck compaction also "
            "waits the full budget.",
        ),
    )
    compaction_method: str = field(
        default=DEFAULT_COMPACTION_METHOD,
        metadata=_meta(
            "Compaction Method",
            "What runs when the Auto-Compact Threshold fires. native (default): "
            "one model call summarizes the context; large windows take minutes; "
            "everything is kept as a summary. On DeepSeek, native restarts the "
            "session with no summary. soft: a fresh session with only the recent "
            "turns; no summary call; older "
            "turns are gone from the agent's memory (the transcript stays on "
            "screen). soft runs in dashboard tabs only. Before it restarts, soft "
            "waits up to 10 minutes for the sub-agents that share the chat's "
            "process, and new messages wait with it; then it stops any still "
            "running. When soft "
            "would not free enough context, or cannot run, native runs. A "
            "running turn defers the attempt to the next check. The chat notice "
            "names the method that ran.",
            enum=list(COMPACTION_METHODS),
        ),
    )
    pool_size: int = field(
        default=DEFAULT_POOL_SIZE,
        metadata=_meta(
            "Warm Pool Size",
            "Number of pre-spawned kiro-cli processes kept ready for instant session start. 0 disables.",
        ),
    )
    pool_agent: str = field(
        default="",
        metadata=_meta(
            "Warm Pool Agent",
            "Agent name for warm pool processes. Empty string uses agent.default_agent.",
        ),
    )
    pool_ttl_secs: int = field(
        default=1800,
        metadata=_meta(
            "Warm Pool TTL",
            "Max age in seconds for pooled processes. Stale processes are discarded at claim time. 0 disables.",
        ),
    )
    eager_spawn: bool = field(
        default=True,
        metadata=_meta(
            "Eager Session Spawn",
            "Speculatively create a chat slot's session when the slot is created, "
            "its agent is switched, or its project directory changes, instead of "
            "on first message. Hides the multi-second session handshake behind "
            "user think-time.",
        ),
    )
    archive_retention_days: int = field(
        default=30,
        metadata=_meta(
            "Archive Retention (days)",
            "Days to keep compacted/rotated session archives before auto-cleanup. "
            "-1 disables cleanup (manage deletion manually). The same window collects "
            "a closed session's crew log, and with the crew log on that is where "
            "Issue Radar keeps each repository's shared skip memory and its crews' "
            "open work items.",
            nullable=True,
        ),
    )
    crew_log_writer_lanes: int = field(
        default=0,
        metadata=_meta(
            "Crew Log Writer Lanes",
            "How many crew log units the gateway writes at once. Each lane is a "
            "thread that holds one unit at a time, and a slot's units share one lane, "
            "so a slow unit holds one lane, not all. 0, the default, scales with the "
            "machine: a quarter of its cpus, at least 4 and at most 32. Applies at the "
            "next gateway start.",
            min=0,
            max=MAX_CREW_LOG_WRITER_LANES,
            restart=True,
        ),
    )
    crew_log_carry_prime_max_units: int = field(
        default=DEFAULT_CREW_LOG_CARRY_PRIME_MAX_UNITS,
        metadata=_meta(
            "Crew Log Carry Prime Budget (units)",
            "A slot that has no saved state to carry from (after an upgrade that adds a "
            "carried fold) is read once in the background, so its older crew logs can be "
            "closed and collected. This is the most units that read may span; a slot "
            "with more units is skipped and its older crew logs stay open. `0` never "
            "reads.",
            min=0,
            max=MAX_CREW_LOG_CARRY_PRIME_MAX_UNITS,
        ),
    )
    file_changes_keep_turns: int = field(
        default=0,
        metadata=_meta(
            "File-Change Copies Kept (turns)",
            "How many of a dashboard chat's most recent file-changing turns keep "
            "the before and after copies their file-change card diffs. An older "
            "turn keeps its file list, and the rows that held its copies are "
            "written to the session archive first. 0, the default, keeps every "
            "turn's copies.",
        ),
    )
    kas_delete_delay_secs: int = field(
        default=0,
        metadata=_meta(
            "KAS Session Record Delete Delay (seconds)",
            "On the kas backend, seconds a task-runner session's record, and a reused "
            "workflow worker's previous conversation, stay on disk after the session "
            "ends before Kiro Crew deletes them. The session leaves the engine's "
            "memory when it ends either way. 0 (the default) deletes the record when "
            "the session ends. Incognito and temporary sessions are deleted when "
            "they end whatever this says. A record that comes due while another "
            "backend is selected waits until kas is selected again. Other backends "
            "ignore it.",
        ),
    )
    search_scan_window: int = field(
        default=DEFAULT_SEARCH_SCAN_WINDOW,
        metadata=_meta(
            "Session Search Scan Window",
            "How many of the most recently changed session transcripts a session "
            "search reads: the dashboard search, search_chat_history and a chat "
            "channel's session picker. An older session is not searched, and the "
            "results say how many were searched out of how many there are. A larger "
            "window makes each search read more transcripts. Clamped to "
            "100..100000. Read at each search, so a change needs no restart.",
        ),
    )
    semantic_search: bool = field(
        default=False,
        metadata=_meta(
            "Session Search by Meaning",
            "Let session search find a conversation by describing it, as well as "
            "by its words. Off by default. While on, the session index worker cuts "
            "each quiet session into chunks with the embedding model's tokenizer, "
            "and the gateway embeds them with the local embedding model at "
            "background priority. A search then also ranks sessions by meaning and "
            "labels those rows; a long query that occurs whole in the best text "
            "match keeps that session first. Nothing is embedded, and search stays "
            "text only, with the ollama_http provider; incognito and temporary "
            "sessions are never read. Read at each search, so a change needs no "
            "restart.",
        ),
    )
    watchdog_rss_max_mb: int = field(
        default=DEFAULT_WATCHDOG_RSS_MAX_MB,
        metadata=_meta(
            "Watchdog RSS Limit (MiB)",
            "Recycle a session when its process tree resident memory exceeds "
            "this many MiB (default 4096). 0 disables; the internal background "
            "runtime recycles once it grows past 1536 MiB, or past this value when it is lower. "
            "Busy sessions (turn in flight) are never recycled. A process above the limit when the watchdog "
            "takes its size, at its second reading of it, is left running and recycled "
            "only once it doubles: so with many MCP servers or a long first turn. Not so "
            "for a process read under the limit more than about twelve minutes before, or for a "
            "chat recycled in the last 24 hours.",
        ),
    )
    pressure_recycle: bool = field(
        default=False,
        metadata=_meta(
            "Idle Session Pressure Recycle",
            "When memory pressure holds and the memory guard finds no tool process to "
            "stop, recycle long-idle sessions one at a time. Never a busy, persistent "
            "or channel session.",
        ),
    )
    pressure_recycle_hold_secs: int = field(
        default=60,
        metadata=_meta("Pressure Recycle Hold (s)", "Pressure must hold this long first."),
    )
    pressure_recycle_min_idle_secs: int = field(
        default=1800,
        metadata=_meta("Pressure Recycle Idle Floor (s)", "Only sessions idle this long."),
    )
    pressure_recycle_stop_psi: float = field(
        default=5.0,
        metadata=_meta("Pressure Recycle Stop Bar (%)", "Stops when the stall falls to this."),
    )
    watchdog_end_leftovers_mid_turn: bool = field(
        default=False,
        metadata=_meta(
            "End Leftover Processes During a Turn",
            "When a session is over the Watchdog RSS Limit during a turn and the "
            "memory is held by processes its commands left running outside the "
            "agent's process tree (for example a job a timed-out shell command "
            "started), end those processes at once instead of only reporting them. "
            "Off by default: such a process can be work the agent started on purpose. "
            "Linux only. Read every cleanup tick, so a change needs no restart.",
        ),
    )
    harness_background_hold_secs: int = field(
        default=DEFAULT_HARNESS_BACKGROUND_HOLD_SECS,
        metadata=_meta(
            "Background Work Hold (seconds)",
            "On the Claude backend, how long after the agent starts background work "
            "(a Workflow or a backgrounded command) the idle timeout and the Watchdog "
            "RSS Limit still leave its session running (default 3600, 300-86400). "
            "Claude Code does not report when that work ends, so after this time the "
            "work is treated as finished and the session can be ended; the chat then "
            "says the work may have been stopped. Raise it for work that runs longer. "
            "Twice the Watchdog RSS Limit still ends a session inside the hold.",
        ),
    )
    reconcile_max_kills: int = field(
        default=DEFAULT_RECONCILE_MAX_KILLS,
        metadata=_meta(
            "Reconciler Kill Budget (per pass)",
            "Unowned root candidates the runtime reconciler may signal the process "
            "tree of in one pass, at most 5 -- one candidate can signal several "
            "processes. Lower it where more than one install shares this data "
            "home, since a runtime owned by another install has no record here and "
            "reads as unowned. 0 makes the arm observe-only: it still publishes the "
            "leak reading and audits each candidate it would have signalled.",
        ),
    )
    max_per_creator: int = field(
        default=DEFAULT_MAX_PER_CREATOR,
        metadata=_meta(
            "Sessions per Creator",
            "How many live sessions one creator may hold: a Bot's own chat, a "
            "conductor, or any session that opens other sessions (10-450). A "
            "creator that holds this many cannot open another until it closes "
            "one. The chats you open yourself do not count. All sessions together "
            "still stop at 500. Read at each session create, so a change needs no "
            "restart.",
        ),
    )


#: The template kiro-cli runs when ``agent.default_agent`` names none.
DEFAULT_KIRO_TEMPLATE = "kirocrew"


@dataclass
class KiroCrewAgentConfig:
    member_id: str = field(
        default="",
        metadata=_meta("Member ID", "Immutable identity assigned when member memory is created."),
    )
    bot_id: str = field(
        default="",
        metadata=_meta(
            "Bot ID",
            "This Bot's own id (bot_ and a UUID v4), which owns its event subscriptions. "
            "Written when the Bot "
            "is created (or at the first event subscription of a Bot made before it), kept "
            "through a rename and never reused: a Bot that adopts this one's kept memory "
            "gets its own. Not a Slack or WeCom bot id.",
        ),
    )
    kiro_agent: str = field(
        default="",
        metadata=_meta("Kiro Agent", "Kiro agent name (modeId for session/set_mode)."),
    )
    workspace: str = field(
        default="default",
        metadata=_meta("Workspace", "Named workspace from the workspaces section."),
    )
    memory_store: str = field(
        default="default",
        metadata=_meta("Memory Store", "Named memory store from the memory_stores section."),
    )
    model: str = field(
        default="",
        metadata=_meta(
            "Model",
            "Default model for sessions on this agent. Empty inherits: the bound "
            "kiro agent's own pinned model first, then the global agent.model "
            "fallback. A per-session pick still overrides this.",
        ),
    )
    reasoning_effort: str = field(
        default="",
        metadata=_meta(
            "Reasoning Effort",
            "Default reasoning effort for sessions on this crew. Empty inherits: "
            "the global agent.reasoning_effort (or, for a background worker crew, "
            "its role effort). A per-session pick still overrides this. Only "
            "reasoning-capable models accept a level; on any other model the pin "
            "is ignored, exactly as the global default is.",
        ),
    )
    worker_model: str = field(
        default="",
        metadata=_meta(
            "Worker Model",
            "Model for the sessions this Bot dispatches through "
            "session_create when the call names none. Empty copies the "
            "Bot's model pin when set; with both fields empty, no session "
            "model is pinned and the worker's own agent or the global default "
            "decides. Unlike 'model', 'auto' is a real pin here: workers run "
            "on the backend's own default, which is how a Bot on a costly "
            "model keeps its workers cheap. An explicit model on the call wins.",
        ),
    )
    worker_reasoning_effort: str = field(
        default="",
        metadata=_meta(
            "Worker Reasoning Effort",
            "Reasoning effort for the sessions this Bot dispatches through "
            "session_create when the call names none. Empty means: while the "
            "workers run the Bot's own model (worker_model empty and no model "
            "on the call) they take the Bot's own effort (the field above); "
            "under any other model no level is pinned and the worker's agent "
            "decides as usual (its own crew pin if it runs as a Bot, else "
            "agent.reasoning_effort, else the model default). Set, one of the five "
            "standard levels. An explicit effort on the call wins.",
        ),
    )
    max_workers: int = field(
        default=BOT_MAX_WORKERS_DEFAULT,
        metadata=_meta(
            "Workers at once",
            "How many sessions that run as this Bot may be open at once: its "
            "worker sessions and the sessions they open, on any template or as "
            "the Bot, at any depth (not the Bot's own chat, a person's chats or "
            "sub-agent runs). A session_create, session_revive or session_fork "
            "past it is refused with bot_worker_cap_reached until enough of them "
            "are closed: one at the limit, more when more are already open than it "
            "allows (the refusal says how many). Set by the owner on the Bot's "
            "settings page; "
            "the Bot cannot change it. 0 (the default) sets no limit, whether or "
            "not Workers can conduct is on. Otherwise 1 to 32, used as set.",
        ),
    )
    acp_backend: str = field(
        default="",
        metadata=_meta(
            "Harness",
            "Agent harness for this Bot's own chat and the worker sessions it "
            "opens, spelled as agent.acp_backend (kiro, kas, claude, ...). Empty "
            "inherits agent.member_acp_backend. A harness this gateway cannot start "
            "refuses the session with the reason instead of running another one. "
            "The model and worker_model pins are judged against this harness.",
        ),
    )
    worker_conducts: bool = field(
        default=False,
        metadata=_meta(
            "Workers can conduct",
            "Off (the default): a worker this Bot opens does its task itself. On: "
            "each worker the Bot's own thread opens can split its task into tracked "
            "work-ledger items, open further workers of this Bot for them, follow "
            "them and check their results. Those workers keep the Bot's identity, "
            "memory, permissions and limits and count toward Workers at once. Set "
            "by the owner; the Bot cannot change it. A change "
            "reaches each worker at its next start: saving it reloads the Bot's "
            "workers, an idle one at once and a busy one when its turn ends.",
        ),
    )
    approval_mode: str = field(
        default="",
        metadata=_meta(
            "Approval Mode",
            "Tool approval for this Bot's own Bots-page thread: normal, "
            "trust_reads or trust. Empty means the user never chose one, and the "
            "thread opens in trust.",
        ),
    )
    self_apply: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Changes without asking",
            "The changes this Bot may make to itself without a card: goal (new text "
            "for a goal it already has; a goal it adds stays a card) and key_results (add, change or remove its "
            "milestones). In one of the Bot's own check-ins (the Heartbeat, or a "
            "daily, weekly or monthly check-in) that nobody steered into, the owner included, each one is "
            "applied at once, written to the security log first, and shown in its "
            "chat with an Undo; in any other turn it stays a card. Empty (the "
            "default) means every such change is a card the owner presses. Any other "
            "value is left out with a warning. Set by the "
            "owner; the Bot cannot change it, and an organisation policy can turn it "
            "off (capabilities.bot_self_apply).",
        ),
    )
    display_name: str = field(
        default="",
        metadata=_meta(
            "Display Name",
            "Optional label the dashboard shows instead of the agent's name. "
            "Purely presentational: the name stays the immutable identity — it "
            "keys this record, addresses /api/agents/{name}, and is what "
            "dispatch, crons and spawn resolve — so renaming the label never "
            "breaks a binding. Empty means the dashboard shows the name itself.",
        ),
    )
    description: str = field(
        default="",
        metadata=_meta("Description", "Human-readable agent description."),
    )
    triggers: str = field(
        default="",
        metadata=_meta(
            "Triggers",
            "Routing intent for orchestrator crew selection: free-text 'when to "
            "use this crew' guidance the main agent reads via select_crew. A crew "
            "with no triggers is not offered for selection.",
        ),
    )
    source: str = field(
        default="kirocrew",
        metadata=_meta("Source", "Agent origin: kirocrew or builtin."),
    )
    starred: bool = field(
        default=False,
        metadata=_meta(
            "Starred",
            "Marks this crew as a favourite on the Bots page. Purely a "
            "roster preference: the page's star filter shows only starred "
            "crews, so the dozens of package-installed crews the agent sync "
            "writes here can be collapsed behind the few you actually drive. "
            "Never read by routing, spawning, or the orchestrator.",
        ),
    )
    star_order: int = field(
        default=0,
        metadata=_meta(
            "Star order",
            "Position of this starred crew in the dashboard's left dock, set by "
            "dragging its row there. 1 is the top; 0 means not placed yet, which "
            "sorts after every placed crew. Cleared when the crew is unstarred. "
            "Purely a display preference, like starred.",
        ),
    )
    # Preview, off by default: a crewmate must opt in before any Dashboard card
    # button can send a turn. Absent or non-bool reads as off (see card_send),
    # so this changes nothing until it is turned on and the page-to-host `send`
    # behaves exactly as `act` (fill the composer) meanwhile.
    dashboard_card_send: bool = field(
        default=False,
        metadata=_meta(
            "Dashboard card send (preview)",
            "Preview, off by default. When on, a button on this crewmate's "
            "Dashboard tab may send its reply straight into the crewmate's own "
            "thread with one click. Off (the default), such a button only puts "
            "the reply in the chat box and the person presses send, which is what "
            "every card did before. A card-sent turn is tagged '[Dashboard "
            "card]', is never an approval, and is refused while the thread has an "
            "open approval or question.",
        ),
    )
    # Off by default: the sessions this Bot's thread opens are listed in its side
    # panel only. On lists them in the person's own session list too
    # (``crew_mode.list_view`` and the dashboard's ``crewModeView``). While
    # ``dashboard.show_bot_sessions_in_list`` is on, every Bot's are listed and this
    # switch does not apply.
    show_sessions_in_list: bool = field(
        default=False,
        metadata=_meta(
            "Show this bot's sessions in Sessions",
            "Sessions this bot opens for its work also show on the Sessions page, "
            "in its folder. While Show every bot's sessions in Sessions is on in "
            "Settings, every bot's show there, whatever this says.",
        ),
    )
    starters: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Conversation starters",
            "Up to four short prompts shown as buttons on this Bot's empty chat; a "
            "press sends the prompt as the person's first message. Each is one line of "
            "at most 120 characters. A value that is too long, repeated or not text is "
            "left out with a warning, and the rest are kept; a credential-shaped one is "
            "left out of a save and never shown. Empty by default, which shows nothing.",
        ),
    )
    # Per-agent watchdog window overrides. The global ``watchdog.tool_stall_*``
    # defaults are build-scale forbearance; an agent that never runs a long
    # build (a pure-LLM reviewer, read-only git) can declare much lower windows
    # here. 0 (the default) inherits the global value — mirrors the
    # empty-inherits convention of ``model`` above.
    watchdog_tool_stall_suspect_secs: float = field(
        default=0.0,
        metadata=_meta(
            "Tool stall suspect override (s)",
            "Per-agent override for watchdog.tool_stall_suspect_secs on sessions "
            "running this agent. 0 inherits watchdog.tool_stall_suspect_secs (tuned "
            "for long builds). Set low (e.g. 900) for a pure-LLM agent whose "
            "longest legitimate silent gap is minutes, not hours.",
        ),
    )
    watchdog_tool_stall_hard_cap_secs: float = field(
        default=0.0,
        metadata=_meta(
            "Tool stall hard cap override (s)",
            "Per-agent override for watchdog.tool_stall_hard_cap_secs on sessions "
            "running this agent. 0 inherits watchdog.tool_stall_hard_cap_secs. Applies "
            "to UNKNOWN verdicts and to the WORKING readings that key bounds; every "
            "other WORKING session is never acted on.",
        ),
    )
    # Per-agent compaction threshold. Same empty-inherits convention as the
    # watchdog windows above: 0 means "use session.autocompact_pct". A
    # session's own slider override still wins over this.
    autocompact_pct: float = field(
        default=0.0,
        metadata=_meta(
            "Auto-compact threshold override (%)",
            "Default context-usage percentage at which sessions running this "
            "agent compact. 0 inherits session.autocompact_pct, and so does a "
            "negative value. A positive value is held to the same 5-90 range as "
            "the global. Set low (e.g. 45) for "
            "an orchestrator that should stay sharp, high (e.g. 85) for a worker "
            "that should keep its long context. A session's own threshold "
            "override (the context popover slider) still takes precedence.",
        ),
    )
    session_color: str = field(
        default="",
        metadata=_meta(
            "Session Color",
            "Default session color for sessions created by this agent. Accepts "
            "a CSS hex color string (#rrggbb, lowercase). Applied at render time "
            "to any session this agent started that has no color of its own, so "
            "editing it re-tints those sessions live. A color set on the session "
            "itself (a manual pick or the dashboard default-color policy) always "
            "takes precedence. Empty means no agent color.",
        ),
    )
    telegram_account: str = field(
        default="",
        metadata=_meta(
            "Telegram Account",
            "Deprecated and inert: a binding to a named telegram.accounts entry "
            "no longer routes anything, because named accounts no longer start a "
            "bot. Preserved on load and save so an existing config is not "
            "rewritten out from under the operator.",
            deprecated=True,
        ),
    )
    avatar: dict = field(
        default_factory=dict,
        metadata=_meta(
            "Avatar",
            "Per-crew avatar override. Empty means the face is derived from "
            "the crew's name. {'kind': 'ghost', 'traits': {...}} pins explicit "
            "ghost traits chosen in the avatar builder; {'kind': 'image'} "
            "means an uploaded picture served from the per-crew avatar "
            "endpoint.",
        ),
    )
    imported: dict = field(
        default_factory=dict,
        metadata=_meta(
            "Imported",
            "Provenance stamp of a Bot imported from a .kirobot file: "
            "{'format_version', 'sender_label', 'sha256', 'imported_at'}. Empty "
            "for a Bot made here. The sender label is self-declared; nothing "
            "reads the stamp to reach the sender.",
        ),
    )


@dataclass
class WorkspaceConfig:
    dir: str = field(
        default="workspace",
        metadata=_meta("Directory", "Workspace directory path."),
    )


def _migrate_workspaces(raw_workspaces: dict) -> dict[str, WorkspaceConfig]:
    """Auto-migrate workspaces from flat or structured format.

    - String values → WorkspaceConfig(dir=value)
    - Dict values → WorkspaceConfig(dir=value["dir"]), the field default without ``dir``
    - Non-string/non-dict values → default WorkspaceConfig()
    - Empty input → {"default": WorkspaceConfig()}
    """
    result: dict[str, WorkspaceConfig] = {}
    for name, value in raw_workspaces.items():
        if isinstance(value, str):
            result[name] = WorkspaceConfig(dir=value)
        elif isinstance(value, dict):
            result[name] = WorkspaceConfig(dir=SectionReader(WorkspaceConfig, value).get("dir"))
        else:
            result[name] = WorkspaceConfig()
    if not result:
        result["default"] = WorkspaceConfig()
    return result


@dataclass
class SessionEnvironmentProfileConfig:
    """One named remote workspace profile the Session Environments UI offers.

    Configuration only: a profile names a template and a working directory, it
    does not provision anything. Validated by
    ``config.session_environments.validate_profile``.
    """

    id: str = field(
        default="",
        metadata=_meta(
            "Profile ID",
            "Stable identifier: an ASCII letter or digit first, then letters, "
            "digits, '_' or '-'; at most 64 characters and unique within the list.",
        ),
    )
    name: str = field(
        default="",
        metadata=_meta("Profile Name", "Display name shown in the picker (1-128 characters)."),
    )
    template: str = field(
        default="",
        metadata=_meta(
            "Template", "Name of the workspace template this profile uses (1-255 characters)."
        ),
    )
    workdir: str = field(
        default="",
        metadata=_meta(
            "Working Directory",
            "Absolute POSIX path sessions start in inside the workspace "
            "(at most 1024 characters).",
        ),
    )
    compute_survives_stop: bool = field(
        default=True,
        metadata=_meta(
            "Files Survive A Stop",
            "Whether the template's workspace storage survives a workspace stop. "
            "Turn it off for a template whose stop destroys the compute and its "
            "files (such as MicroVM): Kiro Crew then never stops that workspace "
            "itself, and its session is not recoverable after a stop.",
        ),
    )


@dataclass
class SessionEnvironmentsConfig:
    """Persisted Session Environments settings (configuration only).

    Saving this section registers no provider, activates no remote runtime and
    contacts nothing. It holds no credential. The UI is gated by the per-device
    preview flag, so there is deliberately no ``enabled`` field here.
    """

    coder_url: str = field(
        default="",
        metadata=_meta(
            "Coder URL",
            "Base URL of the Coder deployment: empty, or an http(s) URL with a "
            "hostname and no username, password, query or fragment.",
        ),
    )
    profiles: list[SessionEnvironmentProfileConfig] = field(
        default_factory=list,
        metadata=_meta(
            "Profiles",
            "Named workspace profiles (at most 20), each {id, name, template, workdir, "
            "compute_survives_stop}.",
        ),
    )
    sprites_profiles: list[dict[str, Any]] = field(
        default_factory=list,
        metadata=_meta(
            "Sprites Profiles",
            "Named Fly.io Sprites profiles (at most 20), each {id, name, token_secret, "
            "workdir}. token_secret names the Settings > Secrets entry that holds the "
            "Sprites API token; the token itself is never stored here.",
        ),
    )
    boxd_profiles: list[dict[str, Any]] = field(
        default_factory=list,
        metadata=_meta(
            "boxd Profiles",
            "Named boxd machine profiles (at most 20), each {id, name, snapshot, vcpu, "
            "workdir}. The gateway machine's own boxd auth login authenticates; no "
            "credential is stored.",
        ),
    )
    default_profile: str = field(
        default="",
        metadata=_meta(
            "Default Environment",
            "Profile id new dashboard chats start on; empty runs them on this machine. "
            "Applied once, when a chat is created, and changeable in its composer until "
            "the first message. Scheduled jobs, channels and subagents are unaffected "
            "(a subagent follows its parent).",
        ),
    )

    stop_on_shutdown: bool = field(
        default=True,
        metadata=_meta(
            "Stop On Shutdown",
            "Stop every remote session environment when the gateway shuts down, except "
            "one whose files do not survive a workspace stop. Off keeps them running "
            "across a restart, which reconnects faster. Coder's own auto-stop still "
            "applies either way.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "SessionEnvironmentsConfig":
        """Build from the raw section, keeping every valid part (never raises)."""
        from kiro_crew.config.session_environments import (
            load_boxd_profiles,
            load_default_profile,
            load_session_environments,
            load_sprites_profiles,
            load_stop_on_shutdown,
        )

        coder_url, profiles = load_session_environments(section)
        # Keep cross-provider collisions visible to the launch resolver: choosing
        # one provider by list order could send an existing session elsewhere.
        return cls(
            coder_url=coder_url,
            profiles=[SessionEnvironmentProfileConfig(**p) for p in profiles],
            sprites_profiles=load_sprites_profiles(section),
            boxd_profiles=load_boxd_profiles(section),
            default_profile=load_default_profile(section),
            stop_on_shutdown=load_stop_on_shutdown(section),
        )


@dataclass
class ResolvedBindings:
    """Resolved workspace, memory store, and kiro agent for a session."""

    workspace_dir: Path
    memory_store_name: str
    effective_memory_config: dict
    kiro_agent: str
    execution_context: object | None = None
    # The Kiro Crew agent's own default model, "" when it pins none. Ranks below
    # a per-session pick and above the bound kiro agent's pin / the global
    # agent.model fallback. Defaulted so existing keyword constructions and
    # test doubles built before this field stay valid.
    model: str = ""
    # Whether the REQUESTED agent name was actually honored. False means the
    # resolver fell back to the default agent, so dispatching these bindings runs
    # a different agent than the caller asked for. Callers that store the
    # requested name (chat slots) must not advertise it when this is False.
    # Defaults True so constructions predating this field keep their meaning.
    requested_resolved: bool = True
    # The Kiro Crew ALIAS whose bindings these are ("" when no alias applied). A
    # caller replacing an unhonored request must store THIS, not ``kiro_agent``:
    # the stored value is re-resolved later and an alias is matched first, so a
    # physical kiro agent name that also happens to be an alias key would resolve
    # to that alias's target instead — reintroducing the advertised-vs-answering
    # mismatch. An alias key round-trips to itself.
    resolved_alias: str = ""
    # Positive selection provenance. A later discovered member with the same
    # name must not change a conversation that selected the provider template.
    selection_kind: str = ""
    # Revision observed before resolution: "" means no protected record;
    # None means no observation was made. Only automatic publication uses it.
    selection_revision: str | None = None
    # For a ``member`` record: the agent a NEW chat with its member runs now
    # (``member_template_id``), "" for any other session. It differs from
    # ``kiro_agent`` once the member is set to another agent than the record
    # keeps, which the chat then tells its user; this turn never runs it.
    new_chat_agent: str = ""

    def same_dispatch_binding(self, other: "ResolvedBindings") -> bool:
        """Whether two resolutions name the SAME dispatch target.

        Owned here, next to the field set, so a future dispatch-relevant
        binding field forces the identity question at the layer that defines
        it rather than silently widening a permission check that enumerated
        fields by hand (the dashboard's slot agent-conflict guard uses this to
        decide whether two different NAMES may share a slot). Compares every
        field that changes what answers a turn — the kiro agent, workspace,
        memory store, and model — and deliberately not ``resolved_alias``
        (two names resolving to one alias's target ARE the same binding) or
        ``selection_kind`` (the namespace is retained separately for later
        resolution; identical current targets may still share a slot) or
        ``selection_revision`` (a publication guard, not a dispatch target) or
        ``requested_resolved``/``effective_memory_config`` (the former is
        request metadata the caller checks separately; the latter is derived
        from ``memory_store_name`` plus global config shared by both sides).
        ``execution_context`` carries the admitted session's identity and mode;
        session selection checks those separately before comparing these targets.
        ``new_chat_agent`` is what another chat would run, not this one's target.
        """
        return (
            self.kiro_agent == other.kiro_agent
            and self.workspace_dir == other.workspace_dir
            and self.memory_store_name == other.memory_store_name
            and self.model == other.model
        )
