"""The runtime fabric's help for the settings of ``config/sections_agent.py`` whose behaviour
it changes. Imported only with the fabric on; with it off each key shows main's help."""

from __future__ import annotations

#: Settings key -> its help with the runtime fabric on.
HELP: dict[str, str] = {
    "agent.adaptive_concurrency": (
        "Run the adaptive concurrency controller: a runtime execution cap beneath"
        " max_subagents (the ceiling, never written) that starts AT that ceiling,"
        " halves when two signals that admitted work is failing agree "
        "(attributable start timeouts, slow starts on several MCP servers, "
        "failing backend inits, fd or process counts near their limit, a low "
        "completion rate) and earns +1 back per clean window. It never reads "
        "event-loop lag or free memory: spawn_min_memory_gb bounds memory per "
        "start, or the agent budget with the runtime_fabric feature preview on "
        "where chats share engines. The MCP gateway daemon's spawn gate is shaped"
        " too; it does not read loop lag, and it reacts to low memory except with"
        " that preview on where this gateway's chats share. Set false to run at "
        "the user cap only."
    ),
    "agent.admission_gate": (
        "While available memory is at or below the critical line "
        "(resource_critical_gb, scaled by resource_critical_pct), defer "
        "scheduled cron firings to the next tick, and TaskRunner steps and "
        "workflow ctx.agent() calls by admit_wait_secs, until memory frees. "
        "Background helper turns (titles, labels, summaries, history "
        "consolidation) are skipped while it lasts. Scheduled auto-nudge "
        "prompt-loop ticks are held and re-checked every 30 seconds; the loop "
        "stays on and spends no cycle, and a Fire now press still runs. Subagent "
        "spawns are not gated on this posture; they wait on spawn_min_memory_gb, "
        "or on the agent budget with the runtime_fabric feature preview on where "
        "chats share. Manually triggered cron runs and direct chat turns are "
        "never gated; an unreadable probe admits (fail-open). Set false to make "
        "the critical posture advisory-only for these deferrals; it does not stop"
        " the host memory guard (see resource_critical_gb). With the "
        "runtime_fabric feature preview on where this gateway's chats share "
        "engines, memory defers none of this work; the agent budget admits it."
    ),
    "agent.agent_started_turns": (
        "Show a reply the agent starts on its own between your messages, such as "
        "Claude Code answering when a background command finishes, as its own "
        "message in the dashboard chat, with its tool calls and permission "
        "prompts. Only the claude backend starts such turns; on Kiro Agent a "
        "workflow step's permission request after your turn ended opens one, so "
        "your approval mode decides it. Set false to turn it off: that reply then"
        " shows under your next message, and the step's request is refused. "
        "Applies from the next turn."
    ),
    "agent.chat_runtime_sharing_harnesses": (
        "Which harnesses may share one agent process between sessions (dashboard "
        "chats, workers, cron runs, app turns, workflow steps) while the "
        "runtime_fabric feature preview is on, by harness name, each true or "
        "false. A harness switched off keeps one process per session. A "
        "harness that is absent takes its default (KAS: on, codex: off, claude: "
        "off, goose: off, deepseek: off). Has no effect while the preview is off."
        " Applies to sessions started after the change."
    ),
    "agent.chat_runtime_sharing_max_sessions": (
        "How many sessions (chats, workers, cron runs) one shared agent process may "
        "serve before the next session starts another, while the runtime_fabric feature"
        " preview is on. This is the blast radius of one process dying: a larger "
        "value pools more sessions onto one process and loses more of them at "
        "once. 0 is no cap. Left at 10, the runtime fabric uses 64. Has no effect"
        " while the preview is off, which keeps one process per session. Clamped "
        "to 0..512."
    ),
    "agent.max_subagents": (
        "Maximum amount of subagents at one time. 0 = auto: the subagent_auto_max"
        " ceiling, each start bounded by spawn_min_memory_gb, or by the agent "
        "budget with the runtime_fabric feature preview on where chats share "
        "engines (sized from host memory when spawn_min_memory_gb is 0, 3 when "
        "host memory cannot be read; see dynamic-subagent-sizing docs). Default; "
        "set a fixed cap by pinning an integer >= 3 (values of 1 or 2 are raised "
        "to 3). A live edit moves the subagent cap at once; the MCP gateway's "
        "spawn-gate ceiling, raised to this figure, follows at the next gateway "
        "restart."
    ),
    "agent.spawn_min_memory_gb": (
        "Available memory (GB) that must remain after admitting a subagent start."
        " A dedicated-process start is priced at what such a runtime settles at "
        "(about 1 GB until runs of that agent have been measured, then their "
        "learned size capped at 2 GB, never below subagent_cost_gb); one that "
        "shares its parent's runtime at about 0.35 GB less. A spawn that does not"
        " fit waits in the queue and is re-checked when memory can have moved, at"
        " the latest after admit_wait_secs; one in temporary or incognito memory "
        "mode, or with task_queue_enabled off, is lost if the gateway restarts. "
        "On macOS a start also waits while the kernel reports memory pressure and"
        " one of this gateway's dedicated subagents is running. 0 disables the "
        "check, that wait included, and then sizes the auto subagent cap "
        "(max_subagents=0) from available memory instead. With the runtime_fabric"
        " feature preview on where chats share engines, the check applies only to"
        " a value you set other than the default, the macOS wait not at all; the "
        "agent budget admits each start (on macOS by the machine's size, not free"
        " memory)."
    ),
    "agent.subagent_auto_max": (
        "How many subagents may run at once when max_subagents=0 (auto): a fixed "
        "bound on runaway fan-out, not a memory figure. Left at 32, the "
        "runtime_fabric feature preview uses 64 where chats share engines; pin "
        "max_subagents for more. 3 applies when host memory cannot be read. Also "
        "the upper bound of the TaskRunner's auto parallel-step cap, except where "
        "chats share engines or are refused them for a structural reason: there "
        "the preview sets no auto cap on task steps (taskrunner.max_parallel_steps)."
        " Ignored when max_subagents is set explicitly. Like max_subagents, a live"
        " edit reaches the MCP spawn-gate ceiling at the next gateway restart."
    ),
    "agent.subagent_mem_buffer_pct": (
        "Percent of available memory reserved for the OS and other processes when"
        " sizing the TaskRunner's auto parallel-step cap "
        "(taskrunner.max_parallel_steps=0). With the runtime_fabric feature "
        "preview on where chats share engines or are refused them for a "
        "structural reason, no such cap is sized: the agent budget admits each "
        "step. The auto subagent cap is sized from "
        "memory only when spawn_min_memory_gb is 0 or less and so disables the "
        "per-start floor; then it uses this same figure. Otherwise "
        "spawn_min_memory_gb bounds each subagent start, or the agent budget with"
        " the runtime_fabric feature preview on where chats share."
    ),
    "agent.subagent_spawn_stagger_secs": (
        "Delay between successive subagent spawns (initial fill and queued drain)"
        " to bound cold-start CPU/memory spikes. Starts stay serialized; the "
        "interval only decides how fast a wide fan-out fills. Only a start that "
        "launches its own process waits on it or resets it: one that shares its "
        "parent's runtime starts at once. Raise it if this host or the model "
        "provider is the bottleneck -- a spawn still has to leave "
        "spawn_min_memory_gb free after its start (or pass the agent budget with "
        "the runtime_fabric feature preview on where chats share) and clear the "
        "host budget, and the adaptive controller cuts the cap when admitted work"
        " fails (timeouts, slow starts, fd or process exhaustion), so this is a "
        "smoothing interval rather than the memory guard."
    ),
}
