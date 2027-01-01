"""Labels and help texts of the ``agent`` fields that bound and pace a gateway's work.

Runtime sharing, sub-agent limits, memory and resource thresholds, admission and the
durable queue, the start and concurrency limits, the adaptive controller and the
dependency waits. ``AgentConfig`` (``config/sections_agent.py``) declares each field
and its default and takes its metadata from here by name.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

from kiro_crew.config.fields import _meta
from kiro_crew.constants import SUBAGENT_TIMEOUT_MIN as _SUBAGENT_TIMEOUT_MIN

# ``agent.subagent_max_depth``: the deepest sub-agent a spawn may create (a root
# session's child is depth 1). The default is the cap that was fixed before the key
# existed; a stored value outside [MIN, MAX] is refused at load, never clamped.
DEFAULT_SUBAGENT_MAX_DEPTH = 4
SUBAGENT_MAX_DEPTH_MIN = 1
SUBAGENT_MAX_DEPTH_MAX = 10

#: Field metadata by ``AgentConfig`` field name, in the class's order.
CAPACITY_META: dict[str, dict] = {
    "session_sharing": _meta(
        "Session Sharing",
        "Subagents reuse a shared ACP runtime instead of spawning a fresh "
        "backend process per subagent. Reduces startup from ~3-5s to ~200ms "
        "and memory from about 0.55 GB to near-zero per subagent. Default ON for the "
        "eligible backends (kiro-cli, codex and KAS; on KAS only when the "
        "chat's own process can close a session and keep its record, runs "
        "engine 0.66.104 or newer, and serves no other chat; the agent steps of a "
        "workflow run started from a KAS chat share that chat's process the same "
        "way); every other ACP "
        "backend ignores it and runs a dedicated process per subagent. Set "
        "false to opt an eligible backend back onto per-subagent processes.",
    ),
    "chat_runtime_sharing_max_sessions": _meta(
        "Chat Runtime Sharing: max sessions per process",
        "How many dashboard chat sessions one shared agent process may serve "
        "before the next session starts another, while the chat_runtime_sharing "
        "feature preview is on. This is the blast radius of one process dying: a "
        "larger value pools more sessions onto one process and loses more of them "
        "at once. Has no effect while the preview is off, which keeps one process "
        "per session. Clamped to 1..64.",
    ),
    "max_subagents": _meta(
        "Max SubAgents",
        "Maximum amount of subagents at one time. 0 = auto: the "
        "subagent_auto_max ceiling, with free memory bounding each start "
        "through spawn_min_memory_gb long before that on most hosts (sized "
        "from host memory when spawn_min_memory_gb is 0, 3 when host memory "
        "cannot be read; see dynamic-subagent-sizing docs). "
        "Default; set a fixed cap by pinning an integer >= 3 (values of 1 or "
        "2 are raised to 3). A live edit moves the subagent cap at once; the "
        "MCP gateway's spawn-gate ceiling, raised to this figure, follows "
        "at the next gateway restart.",
    ),
    "spawn_min_memory_gb": _meta(
        "Spawn Min Memory GB",
        "Available memory (GB) that must remain after admitting a subagent start. A "
        "dedicated-process start is priced at what such a runtime settles at (about 1 GB "
        "until runs of that agent have been measured, then their learned size capped at "
        "2 GB, never below subagent_cost_gb); one that shares its parent's runtime at "
        "about 0.35 GB "
        "less. A spawn that does not fit waits in the queue and is re-checked when "
        "memory can have moved, at the latest after admit_wait_secs; one in "
        "temporary or incognito memory mode, or with "
        "task_queue_enabled off, is lost if the gateway restarts. On macOS a start also "
        "waits while the kernel reports memory pressure and one of this gateway's "
        "dedicated subagents is running. 0 disables the check, that wait included, "
        "and then sizes the auto subagent cap (max_subagents=0) from available memory "
        "instead.",
    ),
    "resource_pressure_gb": _meta(
        "Resource Pressure Threshold (GB)",
        "Available memory (GB) at or below which the agent is told host memory is 'tight' via "
        "a compact [RESOURCES] context line, so it can prefer the lighter path for heavy work "
        "(targeted tests, smaller sub-agent waves). On macOS the kernel's own memory pressure "
        "level decides instead, and this figure only when that level cannot be read. Advisory "
        "only — not enforced. At the default 4.0 this is a floor under resource_pressure_pct; any other value is used exactly, and "
        "resource_pressure_pct 0 pins 4 GB. 0 disables the context line, that macOS case "
        "included. Lower this on small-memory hosts / memory-limited containers (e.g. a 2-4 GB "
        "pod) so the advisory only fires under genuine pressure.",
    ),
    "resource_critical_gb": _meta(
        "Resource Critical Threshold (GB)",
        "Available memory (GB) at or below which the [RESOURCES] context line escalates to "
        "'critically low' and advises against starting heavy work at all; on macOS critical "
        "kernel memory pressure with too little room left for swap to grow decides that "
        "instead, and this figure only when the level cannot be read. At the default 2.0 "
        "this is a floor under resource_critical_pct; any other value is used exactly, and "
        "resource_critical_pct 0 pins 2 GB. Should be <= resource_pressure_gb; the posture "
        "lowers a higher figure to it, the adaptive spawn gate does not. It also arms the host "
        "memory guard, which on Linux stops the largest Crew tool or test tree at critical "
        "memory, or at tight memory with PSI full avg10 >= 10, or, with no memory controller "
        "in view, when the cgroup in view stalls 10% of the time between samples. 0 disables "
        "the critical tier and turns the memory guard off. When the container's memory limit "
        "is at or under it, the gateway logs one start-up warning naming the settings to "
        "lower.",
    ),
    "resource_pressure_pct": _meta(
        "Resource Pressure Threshold (%)",
        "Percent of the memory agents can use (the smallest of host RAM, the container memory "
        "limit and the agents-slice ceiling) at or below which available memory counts as "
        "'tight', so the line grows with the machine. Used only while resource_pressure_gb is "
        "at its default 4.0, which stays the floor; any other resource_pressure_gb is used "
        "exactly. 0, or a total that cannot be read, leaves resource_pressure_gb alone. 0-50.",
    ),
    "resource_critical_pct": _meta(
        "Resource Critical Threshold (%)",
        "Percent of the memory agents can use (the smallest of host RAM, the container memory "
        "limit and the agents-slice ceiling) at or below which available memory counts as "
        "'critically low', so the line grows with the machine. Used only while "
        "resource_critical_gb is at its default 2.0, which stays the floor; any other "
        "resource_critical_gb is used exactly. 0, or a total that cannot be read, leaves "
        "resource_critical_gb alone. 0-50.",
    ),
    "admission_gate": _meta(
        "Posture Admission Gate",
        "While available memory is at or below the critical line (resource_critical_gb, scaled "
        "by resource_critical_pct), defer scheduled cron firings to the next tick, and "
        "TaskRunner steps and workflow ctx.agent() calls by admit_wait_secs, until memory "
        "frees. Background helper turns (titles, labels, summaries, history consolidation) are "
        "skipped while it lasts. Scheduled auto-nudge prompt-loop ticks are held and "
        "re-checked every 30 seconds; the loop stays on and spends no cycle, and a Fire now "
        "press still runs. Subagent spawns are not gated on this posture; they wait on "
        "spawn_min_memory_gb instead. Manually triggered cron runs and direct chat turns are "
        "never gated; an unreadable probe admits (fail-open). Set false to make the critical "
        "posture advisory-only for these deferrals; it does not stop the host memory guard "
        "(see resource_critical_gb).",
    ),
    "task_queue_enabled": _meta(
        "Durable Task Queue",
        "Persist every accepted subagent spawn to $KIROCREW_HOME/tasks/tasks.db "
        "before its id is returned, so accepted work survives a gateway crash "
        "and memory pressure defers a spawn instead of refusing it. Set false "
        "to fall back to the in-memory spawn queue for one release; tasks.db "
        "is left in place and unread.",
    ),
    "task_dispatch_window": _meta(
        "Task Dispatch Window",
        "Maximum number of queued spawns the gateway keeps in memory at once; "
        "the rest wait as rows in tasks.db and are read in FIFO order as the "
        "window drains. 2000 accepted tasks are 2000 rows and this many "
        "Python objects. Clamped to 1..4096. A change applies to the next "
        "refill; a smaller window drops no queued spawn, which stays a row.",
    ),
    "task_store_journal_mode": _meta(
        "Task Store Journal Mode",
        "SQLite journal mode for tasks.db: 'auto' picks WAL only on a volume "
        "DETECTED local, and DELETE both on a detected network filesystem and "
        "when detection cannot tell -- WAL needs local shared memory, which "
        "SMB/NFS does not provide, so an undecidable volume takes the slower "
        "correct mode rather than risking the store. 'wal' or 'delete' force "
        "one and skip the detection, so a local disk whose mount table is "
        "unreadable keeps WAL by declaring it. Unknown values read as 'auto'.",
        restart=True,
        # The loader lower-cases, then reads any other value as 'auto'.
        enum=["auto", "wal", "delete"],
    ),
    "admit_wait_secs": _meta(
        "Admit Wait (seconds)",
        "How long an admitted task may wait for its resources before it goes "
        "back to queued, and the longest a spawn deferred by the memory floor "
        "(spawn_min_memory_gb) waits before it is re-checked. Clamped to 1..3600. "
        "A change applies to the next wait.",
    ),
    "subagent_queue_max_wait_secs": _meta(
        "Subagent Queue Max Wait (seconds)",
        "How long a subagent waits for free memory before it gives up. Its "
        "parent is then told it never started. Waiting for a free slot does not "
        "count, except on macOS: a start held for memory pressure is timed from "
        "its first hold. 0 waits forever; the most is 86400 (one day).",
    ),
    "start_collect_timeout_secs": _meta(
        "Start Collect Timeout (seconds)",
        "After a session start times out, how long the start collector keeps "
        "the task in 'recovering' to adopt a late session/new response before "
        "the start is retried. Reserved for the session-start gate; clamped "
        "to 10..3600.",
    ),
    "lane_weights": _meta(
        "Lane Weights",
        "Per-lane weight overrides for the task dispatcher, keyed by lane "
        "(a root session key, or 'system'). Unlisted lanes weigh 1. Values "
        "are clamped to 1..64. Weights shape the share of picks and, while a lane "
        "waits for memory, each lane's share of running dedicated subagents; never a "
        "hard cap: a lane with nothing pending costs the others nothing.",
    ),
    "child_reserve": _meta(
        "Child Reserve",
        "Execution slots a top-level (depth-0) task may never take while a "
        "nested task is queued or a parent is waiting on its children. Only "
        "children and resuming parents may use them, so a fleet of parents "
        "can never hold every slot with no child able to start; while a "
        "parent waits, an adaptive cap is also lifted to at least "
        "adaptive_floor + child_reserve (never above max_subagents). 0 "
        "disables the reserve. Clamped to 0..8.",
    ),
    "recovery_backoff_base_secs": _meta(
        "Recovery Backoff Base (seconds)",
        "First retry delay of the shared recovery ladder (tool call, backend, "
        "ACP runtime) and of a coordinated dependency wait; each further "
        "attempt doubles it with jitter. One schedule for every layer, so "
        "layers never retry in lock-step. A change applies to the next retry "
        "and keeps the failure counts already recorded. "
        "The gateway-daemon supervisor keeps its own pinned floor. "
        "Clamped to 0.1..60.",
    ),
    "recovery_backoff_max_secs": _meta(
        "Recovery Backoff Cap (seconds)",
        "Longest delay between two recovery attempts on the shared ladder or "
        "a dependency wait; a server-stated retry hint is honoured up to this "
        "cap. A change applies to the next retry. Clamped to 1..3600 and never "
        "below the base.",
    ),
    "session_start_concurrency": _meta(
        "Session Start Concurrency",
        "How many ACP session/new requests may be outstanding at once per "
        "gateway event loop (the SessionStartGate). session/new blocks while "
        "the backend initializes the session's MCP servers, so a burst of "
        "subagent starts on one shared runtime slows every start until the "
        "budget is hit; queued starts a person is waiting on are served first, "
        "except that a waiting background start is let through after a bounded "
        "run of them so it is never starved, and FIFO within each class. Queue "
        "time is not charged to the start budget "
        "or the startup deadline, but a subagent start that stays queued past "
        "the start-queue cap ends as never started, unless its subagent "
        "timeout ends it first. Not adaptive: the adaptive loop is the MCP gateway spawn "
        'gate and the execution-cap controller. "auto" (the default) sizes it '
        "at gateway start as min(cpus // 4, available GB // 3) clamped to "
        "2..16, with cpus the affinity count capped by a cgroup cpu.max quota, "
        "and widens it when a later reading finds more memory available; a "
        "host reading never narrows it and never passes what the cores give. "
        "The gateway logs the value in force at boot and each time it widens, and kirocrew doctor "
        "shows what auto picks for the host now. An integer sets it "
        "explicitly, clamped to 1..64. A change applies to the next start: a "
        "narrower limit lets no new start in until fewer than it are "
        "outstanding, and stops none already running.",
    ),
    "child_env_defaults": _meta(
        "kiro-cli Child Env Defaults",
        "Environment variables given to every spawned kiro-cli process (chat "
        "sessions, background sessions and subagents) ONLY when the variable "
        "is not already set in the environment it inherits. kiro-cli sizes its "
        "thread pools by core count, and every thread counts against the agent "
        "slice's task ceiling, so where that ceiling is in force (Linux with "
        "the agents slice) a name left out of this map defaults to "
        "min(cpus, 4) for TOKIO_WORKER_THREADS and RAYON_NUM_THREADS; on other "
        "hosts no default is set. kirocrew "
        "doctor shows the value in force. A value set here wins, e.g. "
        '{"TOKIO_WORKER_THREADS": "8"}. Only TOKIO_WORKER_THREADS and RAYON_NUM_THREADS are '
        "accepted, each a decimal integer string from 1 to 1024. kirocrew config set with a "
        "key and a value refuses any other name; an entry that reaches the file anyway (a "
        "hand edit, config set --file, a value that is not such a string) is ignored with a "
        "warning. Kiro Crew's own agent environment scrub still applies. Every process the "
        "agent runs (tools, MCP servers, your own programs) inherits these variables too. "
        "Takes effect on the next spawn.",
    ),
    "env": _meta(
        "Agent Environment Variables",
        "Environment variables set on every agent process Kiro Crew starts for "
        "a chat session, background session or subagent, on every backend, and "
        "therefore inherited by everything that agent runs: shell tool calls, "
        "the MCP servers the agent itself starts, and their children. Not the "
        "gateway, MCP servers the gateway hosts, or Kiro Crew's own one-shot "
        "helper commands. For non-sensitive configuration such as a proxy, a CA "
        "bundle, an AWS profile or a package registry, e.g. "
        '{"HTTPS_PROXY": "http://proxy.example:3128", "NO_PROXY": '
        '"localhost,127.0.0.1", "AWS_PROFILE": "dev"}. A value set here wins '
        "over the same variable "
        "in the gateway's own environment; variables Kiro Crew sets for the "
        "session itself still win over this map, except defaults it fills in "
        "only when a name is unset (agent.child_env_defaults, the pytest-xdist "
        "worker cap), which this map overrides. A name this map refuses is "
        "rejected when the setting is saved (kirocrew config set or a dashboard "
        "write fails and names the key and the reason), and dropped with a "
        "warning naming the key if a hand edit puts it in config.json. Values "
        "are stored in plaintext, so a name that looks like a credential, with "
        "a name segment that is or ends in KEY, TOKEN, SECRET, PASSWORD, PASSWD "
        "or CREDENTIAL (API_KEY, GITHUB_TOKEN, APIKEY), is refused: keep "
        "credentials under Settings > Secrets. GOPRIVATE and "
        "TOKENIZERS_PARALLELISM are not credential names. Also refused: names "
        "Kiro Crew or the sandbox owns (PATH, HOME, TMPDIR, "
        "DBUS_*_BUS_ADDRESS, KIROCREW_*, KIRO_*, OPENCODE_*, ...); names known "
        "to make a shell, the loader, a runtime or a tool run code the command "
        "did not name (LD_*, DYLD_*, PYTHON*, NODE_OPTIONS, BASH*, SHELLOPTS, "
        "PS4, ZDOTDIR, IFS, SSH_*, GIT_* except GIT_TERMINAL_PROMPT and "
        "GIT_SSL_CAINFO, and any name ending in PATH, LIB, OPT, OPTS, OPTIONS, "
        "FLAGS, COMMAND, SHELL, EXECUTABLE, EDITOR, PAGER, ASKPASS, BROWSER, "
        "...), including the location of a config file a tool may read a "
        "program from (KUBECONFIG, AWS_CONFIG_FILE, any name ending in CONFIG, "
        "CONFIG_DIR, CONFIG_FILE or CONFIG_HOME); the variables that move "
        "a harness's sign-in directory (CLAUDE_CONFIG_DIR, CODEX_HOME, "
        "XDG_CONFIG_HOME, XDG_DATA_HOME, ...); and names the agent environment "
        "scrub removes. Takes effect for agent processes started after the "
        "change: warm pooled processes and the shared background process are "
        "replaced, while a session that is already running, and subagents "
        "sharing its process, keep the environment that process started with.",
    ),
    "cold_start_concurrency": _meta(
        "Session Cold-Start Concurrency",
        "How many sessions one session manager may cold-start at once. Each "
        "start holds its permit from runtime spawn until its MCP servers have "
        "reported, so a burst of starts beyond this bound queues. A person's "
        'start also has one reserved permit on top. "auto" (the default) '
        "follows the session start concurrency: at least 4, at most 16, so 16 "
        "once that concurrency is 16. An integer is clamped to 1..32. A change "
        "applies to the next start, and a narrower width stops no start already "
        "in; a later host reading can widen it, never narrow it.",
    ),
    "runtime_spawn_concurrency": _meta(
        "Runtime Spawn Concurrency",
        "How many ACP runtime processes may be in spawn + initialize at once "
        'per gateway event loop. "auto" (the default) is half the session '
        "start concurrency: at least 2, at most 8, so 8 once that concurrency "
        "is 16. An "
        "integer is clamped to 1..32. A change applies to the next spawn, and a "
        "narrower width stops no spawn already in; a later host reading can "
        "widen it, never narrow it.",
    ),
    "adaptive_concurrency": _meta(
        "Adaptive Concurrency",
        "Run the adaptive concurrency controller: a runtime execution cap "
        "beneath max_subagents (the ceiling, never written) that starts AT "
        "that ceiling, halves when two signals that admitted work is failing "
        "agree (attributable start timeouts, slow starts on several MCP "
        "servers, failing backend inits, fd or process counts near their "
        "limit, a low completion rate) and earns +1 back per clean window. "
        "It never reads event-loop lag or free memory: spawn_min_memory_gb "
        "bounds memory per start. The MCP gateway daemon's spawn gate is "
        "shaped too, and it does react to loop lag and low memory. Set false "
        "to run at the user cap only.",
    ),
    "adaptive_concurrency_mode": _meta(
        "Adaptive Concurrency Mode",
        "'aimd': multiplicative decrease / additive increase, with "
        "pause-and-probe on the MCP spawn gate. 'fixed': both caps pinned at "
        "their initial values (the execution cap at max_subagents) -- a plain "
        "semaphore -- the one-flip reversal if the controller is seen to "
        "oscillate.",
        enum=["aimd", "fixed"],
    ),
    "adaptive_floor": _meta(
        "Adaptive Floor",
        "Lowest execution cap the controller may shrink to under sustained "
        "pressure. Clamped to 1..64.",
    ),
    "adaptive_initial": _meta(
        "Adaptive Initial Cap",
        "Inert: the execution cap now starts at max_subagents (or "
        "subagent_auto_max when it is 0), because free memory, not a count, "
        "bounds how many subagents start. Preserved on load and save so an "
        "existing config is not rewritten out from under the operator.",
    ),
    "adaptive_slow_start": _meta(
        "Adaptive Slow Start",
        "Until the gateway first meets corroborated host pressure, let a "
        "cap below its ceiling DOUBLE per clear 5-second window (on one "
        "completion and real demand) instead of climbing +1 per clear "
        "30-second window, bounded by max_subagents (subagent_auto_max when "
        "it is 0). The execution cap "
        "starts at that ceiling, so this is how a cut cap climbs back. The "
        "first pressure ends slow start for the life "
        "of the process. Set false to climb +1 per clear 30-second window "
        "from the start. Slow start earns an increase on one completion plus "
        "real demand; congestion avoidance earns each +1 after one full wave "
        "of the CURRENT cap completes (at most 20 runs). Alternatively, "
        "fresh stream progress with queued work and no provider throttle can "
        "earn one probe slot per clear window without a completion; this "
        "never earns doubling or relaxes the initialization gate.",
    ),
    "controller_sample_secs": _meta(
        "Controller Sample Interval (seconds)",
        "How often the adaptive controller samples the host and the spawn "
        "gate. Clamped to 1..300.",
    ),
    "dependency_max_attempts": _meta(
        "Dependency Max Attempts",
        "Coordinated retries a dependency scope gets before every task "
        "waiting on it is failed with the reason. One probe per attempt for "
        "the whole scope, not one per waiting task. Clamped to 1..1000.",
    ),
    "dependency_wait_deadline_secs": _meta(
        "Dependency Wait Deadline (seconds)",
        "Wall-clock ceiling a task may wait on one dependency scope before "
        "it is failed with the reason; 0 disables the clock and leaves only "
        "the attempts cap. Clamped to 0..86400.",
    ),
    "dependency_wake_per_tick": _meta(
        "Dependency Wake Per Tick",
        "How many waiting tasks a recovered dependency releases per wake "
        "tick, after the single probe that confirms recovery. 0 = the "
        "current effective admission capacity, so a recovered dependency "
        "never replays every waiter at once. Clamped to 0..4096.",
    ),
    "dependency_wake_spacing_secs": _meta(
        "Dependency Wake Spacing (seconds)",
        "Pause between wake ticks while a recovered dependency's waiters are "
        "released in capacity-sized batches. Clamped to 0..60.",
    ),
    "subagent_mem_buffer_pct": _meta(
        "SubAgent Memory Buffer %",
        "Percent of available memory reserved for the OS and other processes "
        "when sizing the TaskRunner's auto parallel-step cap "
        "(taskrunner.max_parallel_steps=0). The auto subagent cap is sized "
        "from memory only when spawn_min_memory_gb is 0 or less and so "
        "disables the per-start floor; then it uses this same figure. "
        "Otherwise spawn_min_memory_gb bounds each subagent start.",
    ),
    "subagent_cost_gb": _meta(
        "SubAgent Memory Cost (GB)",
        "The least a dedicated sub-agent start is priced at when admission "
        "reserves its memory (the measured or learned settled size applies "
        "when higher); also the per-agent fallback the TaskRunner's auto "
        "parallel-step cap is sized with until a learned value accumulates, "
        "and the auto subagent cap too while spawn_min_memory_gb is 0 or "
        "less and so disables the per-start floor.",
    ),
    "subagent_auto_max": _meta(
        "SubAgent Auto-Size Max",
        "How many subagents may run at once when max_subagents=0 (auto). A "
        "high count ceiling, not a memory figure: free memory bounds each "
        "start through spawn_min_memory_gb and is reached long before this on "
        "most hosts. It stands in for what the memory floor does not model, "
        "the LLM provider's concurrency and the host's file-descriptor and "
        "process limits. 3 applies instead when host memory cannot be read. "
        "Also the upper bound of the TaskRunner's auto parallel-step cap. "
        "Ignored when max_subagents is set explicitly. Like max_subagents, "
        "a live edit reaches the MCP spawn-gate ceiling at the next gateway "
        "restart.",
    ),
    "subagent_spawn_stagger_secs": _meta(
        "SubAgent Spawn Stagger (seconds)",
        "Delay between successive subagent spawns (initial fill and queued "
        "drain) to bound cold-start CPU/memory spikes. Starts stay "
        "serialized; the interval only decides how fast a wide fan-out "
        "fills. Only a start that launches its own process waits on it or "
        "resets it: one that shares its parent's runtime starts at once. Raise it if this "
        "host or the model provider is the bottleneck -- a spawn still has "
        "to leave spawn_min_memory_gb free after its start and clear the host "
        "budget, and the adaptive "
        "controller cuts the cap when admitted work fails (timeouts, slow "
        "starts, fd or process exhaustion), so this is a smoothing "
        "interval rather than the memory guard.",
    ),
    "subagent_timeout_secs": _meta(
        "SubAgent Timeout (seconds)",
        f"Wall-clock deadline per subagent; 0 is none. Under {_SUBAGENT_TIMEOUT_MIN}s is raised.",
    ),
    "subagent_max_credits": _meta("SubAgent Max Credits", "Credit budget per subagent; 0 is off."),
    "subagent_max_depth": _meta(
        "SubAgent Max Depth",
        "How deep sub-agents may nest: a chat's own sub-agent is depth 1, its "
        "sub-agent depth 2. A spawn whose child would sit deeper is refused. "
        f"Accepted range {SUBAGENT_MAX_DEPTH_MIN}-{SUBAGENT_MAX_DEPTH_MAX}; a value "
        "outside it is refused at load with a warning and the default applies. The "
        "concurrency cap and the memory floor still apply at every depth.",
        min=SUBAGENT_MAX_DEPTH_MIN,
        max=SUBAGENT_MAX_DEPTH_MAX,
    ),
    "subagent_stall_idle_secs": _meta(
        "SubAgent Stall Idle (seconds)",
        "Seconds with no stream activity before a running subagent is surfaced "
        "as 'stalled' in the running-card. 0 uses hardcoded default (120s).",
    ),
    "subagent_result_ttl_secs": _meta(
        "SubAgent Result TTL (seconds)",
        "How long a delivered subagent's result.txt is retained before the "
        "reaper prunes it. The completion event returns a summary plus this "
        "file path; the parent reads the full transcript on demand (read / "
        "grep / spawn_status) within this window instead of re-running the "
        "subagent. 0 prunes on the next reaper sweep. Default 3600 (1h).",
    ),
}
