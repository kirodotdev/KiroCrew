# Resource Protection Mechanisms

Kiro Crew runs long-lived LLM sessions that spawn OS processes (kiro-cli, MCP servers) across
several workflows: chat subagents, cron jobs, task runner steps, and background sessions.
Each workflow has different failure modes (event-loop saturation, orphaned tasks, hung
processes, context overflow), so protection is layered. Primary timeouts catch the common
case, independent watchdogs catch what timeouts miss, and startup/periodic sweeps clean up
anything that survived a gateway crash. No single mechanism is a single point of failure.

## Mechanism table

| Mechanism | Module | Scope | Timeout / threshold | Independent watchdog? | What happens when it fires |
|-----------|--------|-------|--------------------|-----------------------|---------------------------|
| `asyncio.wait_for` on `_run_inner` | `subagent_parts/run_surface.py` | Subagent tasks | None by default (`agent.subagent_timeout_secs` `0`; a positive value is the deadline, `_TIMEOUT_SECS` fallback) | No (see reaper below) | Raises `TimeoutError`, marks subagent failed, resets session |
| Periodic reaper loop | `subagent_parts/monitor_surface.py` | Subagent tasks | 60s sweep (`_REAPER_INTERVAL`), kills at the same deadline | Yes, runs independently of the spawning session | `_force_reap`: reset, SIGKILL fallback, mark done, SEL audit, announce |
| Startup watchdog | `subagent_parts/manager.py` | Pre-first-turn subagents | Two handshake rounds of the spawn's `initialize` budget plus the session-start budget, plus the late-start collector wait plus a 30s margin, at least 120s, with no runtime; measured on a clock that pauses while the start is queued (`SubagentManager._startup_deadline`) | Yes | Reaps a subagent that never got a runtime |
| Reset timeout in `_run` finally | `subagent_parts/run_surface.py` | Subagent cleanup | 30s (`_RESET_TIMEOUT`) | No | SIGKILL fallback plus SEL audit if `reset()` hangs |
| Turn limit | `subagent_parts/run_limits.py` | Subagent tool calls | 1000 turns (`_TURN_LIMIT`, configurable) | No | Stops execution, returns partial output |
| Stall surfacing | `subagent_parts/run_limits.py` | Running subagents | 120s with no stream activity by default (`_STALL_IDLE_SECS`), tunable via `agent.subagent_stall_idle_secs` (`0` keeps the default) | Yes | Surfaces the subagent as "stalled" in the UI, and stops it holding the parent's queued user messages (`chat_turn.queue_drain.subagents_hold_user_messages`); never terminates it |
| `_wait_awake` on `_execute` | `cron_service/service/run_execution.py` (`_execute_with_timeout`) | Cron jobs | Per-job `timeout_secs` (default 30 min from `_JOB_TIMEOUT_SECS`, valid range 1..86400s), counted in awake time (`platform_compat.awake_now()`), so a host sleep does not use it up | No | Raises `TimeoutError`, logs error, marks job failed |
| Periodic reaper loop | `cron_service/service/run_teardown.py` (the constants in `cron.py`) | Cron jobs | 60s sweep (`_REAPER_INTERVAL`), kills at the same per-job deadline; reset bounded by `_REAPER_RESET_TIMEOUT` (30s) | Yes, runs independently of job execution | `_force_reap`: reset, SIGKILL fallback, mark failed, SEL audit |
| Task runner watchdog | `taskrunner_parts/run_steps.py` | Task runner steps | 60 min warn / 2 hr kill (`STALL_TIMEOUT` / `STALL_CANCEL_TIMEOUT` in `task_models.py`) | Yes, 30s heartbeat loop (`_HEARTBEAT_INTERVAL`) | Notifies on stall, resets the stuck session after 2 hr |
| Global task timeout | `taskrunner_parts/run_steps.py` | Entire task run | User-configurable (`--timeout`) | Checked in the watchdog loop | Stops the task run, marks failed |
| ACP process death detection | `acp/client_turn.py`, `acp/client_timeouts.py` | All sessions | 5 consecutive empty reads (`_MAX_CONSECUTIVE_EMPTY`) | No | Raises `AcpProcessDied`, triggers session recovery |
| ACP init timeout | `acp/client_start.py`, `acp/client_timeouts.py` | Session creation | 4 min (`_INIT_TIMEOUT`; MCP servers can be slow to initialize) | No | Raises `AcpTimeoutError`, retries once |
| ACP prompt timeout | `acp/client_turn.py`, `acp/client_timeouts.py` | Per prompt | 4 hr (`_DEFAULT_PROMPT_TIMEOUT`) | No | Raises `AcpTimeoutError` |
| ACP read timeout | `acp/client_turn.py`, `acp/client_timeouts.py` | Per readline | 20s (`_READ_TIMEOUT`) | No | Allows `CancelledError` delivery at each yield point |
| Cooperative-cancel grace | `acp/client_turn_control.py`, `acp/client_lifecycle.py`, `acp/client_timeouts.py` | Per cancel | `max(_CANCEL_GRACE_SECS, caller budget)`, floor 10s | No | Read loop abandons the turn as unresponsive once the grace elapses |
| Process group kill | `acp/client_lifecycle.py` | Process cleanup | Immediate | No | `killpg(SIGTERM)`, `killpg(SIGKILL)`, then `_kill_escaped_children` for descendants that changed PGID |
| Per-process resource limits | `security/helpers.py` (`apply_resource_limits`, re-exported by the `security` package), delivered **after `exec`** by `_spawn_exec_shim.py` via `sandbox_rlimit.py` (`create_subprocess_limited` / `spawn_shim_argv`) | Every agent-influenced spawn (see the profile list below) | Kernel-enforced `RLIMIT_NOFILE=1024` default-on; `RLIMIT_NPROC` / `RLIMIT_CPU` / `RLIMIT_AS` opt-in (default off) | Yes, the kernel enforces at fork/alloc/open time, no sweep needed | Kernel refuses `open()` past the FD cap (EMFILE); on opt-in NPROC/CPU/AS: EAGAIN, SIGXCPU, ENOMEM |
| Windows Job object (fork bomb + memory) | `platform_compat_winproc.py` (`apply_job_limits`) via `sandbox_slice.py` (`apply_windows_resource_ceiling`) | The ACP agent spawn tree on Windows (`AcpClient._spawn` and `AcpRuntime._spawn`), where `cgroup_scope_argv` is a no-op | `ActiveProcessLimit` plus `JobMemoryLimit`, read from the SAME `resource_limits` config as the cgroup path, so the per-spawn `max_processes` and `max_memory_mb` keys govern both platforms. The aggregate slice, CPU and rlimit keys (`background_cpu_weight`, `cpu_weight`, `max_address_space_mb`, `max_cpu_percent`, `max_cpu_seconds`, `max_open_files`, `max_total_memory_mb`, `max_total_processes`, `max_user_processes`, `scope_memory_high_pct`, `slice_reclaim_trigger_pct`) are not enforced on Windows; a value set for any of them logs one warning naming it. The memory limit stands in for `MemoryMax` but counts committed memory, not resident: an allocation is refused once the tree's commitments pass the limit even when little of it is in RAM (a reserve-only allocation is not charged). Its default is derived from `GlobalMemoryStatusEx` because the POSIX `os.sysconf` probe does not exist on Windows and the flat fallback it fell back to could equal or exceed physical RAM on a small host, leaving the ceiling unable to engage. The process limit is NOT a one-for-one `TasksMax` mapping: `TasksMax` counts tasks (threads) while `ActiveProcessLimit` counts processes, so the same budget binds more loosely here, though it still bounds a fork bomb | Yes, the kernel refuses the spawn or allocation | Fork bomb bounded: past the process limit the member's `CreateProcess` fails with `ERROR_NOT_ENOUGH_QUOTA` (1816); past the memory limit allocations fail. `KILL_ON_JOB_CLOSE` is deliberately NOT set (it would make a gateway exit kill running agents, a lifecycle change rather than a ceiling); omitting it also means the limits do not depend on a held handle, since a job stays alive while processes are assigned. The handle is kept only by an admitted Windows cleanup tree, whose teardown ends the job after its exact-handle drain ([platform-compat](../system-specs/common/platform-compat.md#windows-session-tree-teardown)); a gateway exit just closes it. Applied while the child is still suspended (`CREATE_SUSPENDED`), then resumed via `resume_process_main_thread`, because job membership covers a member's FUTURE descendants only. Fails soft: any Win32 error logs a SECURITY warning and returns `False`, never failing the spawn |
| cgroup v2 scope (fork bomb + memory) | `sandbox_slice.py` (`cgroup_scope_argv`) | Every agent-influenced spawn tree (each ACP harness process tree gets a scope; subagent sessions sharing that runtime stay in its tree, while a dedicated subagent process gets its own; each cron, app-backend, hook, git or tool spawn also gets its own) | `pids.max=8192` (`TasksMax`) plus `memory.max=65% of host RAM` (`MemoryMax`, `MemorySwapMax=0`) and `memory.high=99% of that MemoryMax` (`MemoryHigh`, `resource_limits.scope_memory_high_pct`, `0` = off) per transient `systemd-run --user --scope` under `kirocrew-agents.slice`, default-on where cgroup v2 delegation exists | Yes, the kernel enforces at `fork()`/alloc time; OOM-kills one process in the scope on a memory breach (`OOMPolicy=continue`, where systemd takes it on a scope, keeps the rest running), `fork()` fails EAGAIN past `pids.max` — **per scope**: the aggregate across concurrent scopes is bounded by the slice row below | Fork bomb bounded to `pids.max`; memory balloon OOM-killed at `memory.max`. Unavailable (no delegation, macOS): no-op plus one loud SECURITY warning, `RLIMIT_NOFILE` still applies |
| cgroup v2 slice (aggregate across concurrent spawns) | `sandbox_slice.py` (`ensure_agents_slice_limits`), applied at gateway startup | ALL concurrent agent scopes together (they are siblings under `kirocrew-agents.slice`) | `memory.max=80% of host RAM` (`MemoryMax`, `MemorySwapMax=0`) plus a host-sized `pids.max` (`TasksMax`, at least 32768 unless the host's own task ceiling is lower) on the slice, via `systemctl --user set-property --runtime`; overridable via `resource_limits.max_total_memory_mb` / `max_total_processes`. A pod (`KIROCREW_POD`) writes these on its own per-instance child slice instead, and on the parent fills only a property systemd shows as `infinity`, so it never replaces a value the host's gateway set | Yes — cgroup v2 bounds a descendant by the **minimum** effective limit of itself and all ancestors, so N scopes at 65% each can no longer jointly exceed the slice ceiling | Kernel OOM-kills a process in some scope inside the slice on an aggregate breach; the resource-pressure sampler logs new kills with victim scopes, slice `memory.current`, and whether the slice ceiling (vs a scope's own) engaged. Same availability gate and single SECURITY warning as the scope row |
| macOS memory (none) | None: `sandbox_slice.py` (`cgroup_scope_argv`) is a no-op off Linux, and the `session_host` rlimit profile sets only `RLIMIT_NOFILE` | The ACP agent spawn tree on macOS | **No ceiling.** `resource_limits.max_memory_mb` set or unset, nothing bounds the agent tree's resident memory: macOS has no cgroup or Job-object equivalent, `RLIMIT_AS` is never applied to the session host, and macOS accepts `RLIMIT_AS` without enforcing it anyway. The orphan MCP reaper below bounds leaked processes, not memory. Recorded in [`docs/decisions/2026-10-09-macos-has-no-agent-tree-memory-ceiling.md`](../decisions/2026-10-09-macos-has-no-agent-tree-memory-ceiling.md) | No | A runaway tree grows until the macOS kernel (jetsam) kills processes or the host stalls; once swap cannot grow under CRITICAL pressure, the swap watch (host memory guard row below) stops the KAS background jobs that hold the most memory. What stands in front of that: the xdist `-n auto` cap (`resource_limits.xdist_auto_cap`) and the extractor's own RSS watchdog, each for its own child only. `session.watchdog_rss_max_mb` recycles an IDLE session that grew past its limit, holds one it finds already over the limit at that session's own size, and never stops a session mid-turn, so it is not a ceiling; in a chat with a running KAS background job it stops the job whose processes hold the most `phys_footprint` instead (`background_job_relief.job_groups`). Operators who need one run the gateway in a Linux VM or container, where the cgroup rows apply. With the runtime fabric on, on a gateway whose chats share engines (KAS by default), less stands there: the xdist cap at `-1` seeds nothing (a stored `N` still applies), so `-n auto` is pytest-xdist's own CPU count, and main's sub-agent spawn floor (a stored `agent.spawn_min_memory_gb` brings it back) and kernel memory-pressure hold are lifted ([subagent](../system-specs/modules/subagent.md)). The agent budget there reads no free memory: its width is `agent_budget.machine_slots`, 48 turns on 8 GiB, 112 turns on 16 GiB, 368 turns on 48 GiB, and a lean worker weighs a whole slot there ([session](../system-specs/modules/session.md)). There are no CPU classes either: with no scope there is no background `CPUWeight`, so a dispatched worker's engine and a person's take the same CPU share. What bounds a fast `work_dispatch` batch there is the batch start lane (`work_dispatch_batch.BATCH_START_WIDTH` (4) starts at once, each begun once no person's turn is being built, or 2 s later), that width, and the gateway's own CPU lane (`cpu_lane`), not memory. So the decision's advice to keep `xdist_auto_cap` at `-1` does not size `-n auto` there |
| Background job run-time limit | `dashboard/background_job_limits.py` (`RunTimeLimit`) | KAS background jobs of every chat, native Slack thread, model cron run and `spawn_run` sub-agent; no limit on how many run | 2 h from the job's first frame (`MAX_RUN_SECS`), a server included; a host sleep does not count | Yes, one gateway timer, set for the job due first; a due job whose session cannot be asked is looked at again every 60 s | Sends `_kiro/job/cancel`, records `time_limit` and tells the chat or thread; a stop KAS refuses is not asked again, and the chat is told |
| Host memory guard | `session_memory_guard.py`, triggered from `notifications/resource_pressure.py` (`guard_trigger`) | Tool trees under live session runtimes: never a runtime, pool spare, companion, in-flight launch, managed harness, MCP root or the gateway | Posture `critical` (`agent.resource_critical_gb`, default 2 GB, a floor under `agent.resource_critical_pct`, 5%, of the memory agents can use), or `tight` with `/proc/pressure/memory` `full avg10` >= 10, or, while the memory cgroup is out of view, `tight` or `ample` with the topmost visible cgroup stalled 10% or more of the time since the last sample (`trigger=psi-cgroup`: the growth of its `memory.pressure` `full` `total=`; that cgroup is a child cgroup whose `cgroup.controllers` has no `memory`, on a kernel not booted with the controller off, so the free figure is the host's and a container's limit above it goes unread; `out_of_view_memory_stall_us`); sampled every 5 s while tight or critical and while the memory cgroup is out of view; no reading taken at a hand-off or while its pass still runs is the next share's baseline, so one stall stops one tree; or `fall`: a one-second `MemAvailable` watch (`notifications/memory_fall_watch.py`) saw free memory fall 0.5 GB/s or more over 5 s and, at that rate, reach critical within 12 s, at any posture; `agent.resource_critical_gb = 0` turns every arm off | The pass rides the notifier on the event-loop heartbeat; only the `fall` watch is its own daemon thread, which reads one file a second and asks the notifier to sample | Linux with pidfd support stops ONE tree per pass, the largest test-runner tree (pytest, jest or vitest) else the largest shell-rooted tree of at least 512 MB (its members' PSS summed, so a page they share counts once), first among the trees of a runtime whose own cgroup scope is over its `memory.high` (a job its shell left running counts in that scope, in whatever session it runs), SIGTERM then SIGKILL after 5 s (`terminate_pids_pinned`), with a 60 s per-session cool-down; on `fall` it stops the tree that grew the most in 1 s (at least 256 MB), any tier, and nothing if none grew or the fall levelled off by then; one log line, one notice in the owning chat (in its Slack or other channel conversation when it has no dashboard tab), and a `question` report on a bound worker's item; a kernel OOM kill of a tree member a pass saw, named by `/dev/kmsg` where readable, gets the same three (`session_memory_guard_oom.py`); a `/proc/vmstat` `oom_kill` rise alone is only logged. macOS, and a Linux host that refuses `pidfd_open` (a kernel before 5.3, or a seccomp filter), name the tree and stop nothing; macOS stops no background job in this pass: while its kernel reports CRITICAL and swap cannot grow (under 4 GiB of room in the swap files and on their volume), a thread of its own that does not wait for the event loop, read once a second, SIGKILLs the heaviest KAS background jobs until about 8 GiB of room is back, and the loop then records each stop and tells its chat (`dashboard/background_job_swap_watch.py`, [rfc-host-memory-guard §4.6](../request-for-change/rfc-host-memory-guard.md#46-per-os), which names the decision); Windows reads no tool tree, and at `critical` stops the KAS background job that holds the most memory instead, through KAS's own cancel, at most one each 10 s and none while the measured jobs hold less than 512 MB together (`dashboard/background_job_relief.py`), or logs once that nothing was stopped. In a container whose memory limit is at or under the critical line, posture reads critical all the time, so the guard stops each agent test or shell tree of 512 MB or more on every 5 s sample; lower `resource_critical_gb` there, or set it to 0 to turn the guard off. RFC: [`rfc-host-memory-guard.md`](../request-for-change/rfc-host-memory-guard.md) |
| Aggregate agent-slice soft ceiling (throttle) | `sandbox_slice.py` (`_ensure_agent_slice_memory_high`) | The SUM of all concurrent agent scopes (`kirocrew-agents.slice` as one subtree); never the gateway, which runs outside the slice | `memory.high=75% of host RAM` on the slice (`systemctl --user set-property --runtime`); deliberately NOT config-driven — the slice is UID-global and shared by every gateway instance (live, dev, pods), so no single instance may lift the others' ceiling; default-on where cgroup v2 delegation exists | Yes, the kernel throttles-and-reclaims the whole subtree past `memory.high` | Concurrent agent trees that together cross 75% get throttled BEFORE the slice's hard 80% `MemoryMax` (row above) OOM-kills a process; the reconcile worker also watches the slice's `memory.events` `high` counter and logs once per climbing episode so "agents mysteriously slow" is diagnosable as ceiling throttling. Two consumers read the slice as well: the cgroup-clamped memory probe behind `resource_status` / `admission_check` / `compute_max_subagents` takes the slice's headroom (`min(memory.high, memory.max)` minus the working set, which is `memory.current` less clean page cache, active and inactive) as one of its ceilings, so posture reaches `critical` once agent memory the kernel cannot drop fills the ceiling, even though host `MemAvailable` is still large, and a critical posture still defers cron's `every`/`at` firings (a cron-expression job is never deferred) and the TaskRunner and workflow rows, which read `admission_check` (the rows through `cached_admission_check`), and skips the background helper turns (`run_bg_oneliner` at `BACKGROUND` priority bar the `nudge.wake` judge, and `background_turn`) -- spawns do not read posture at all: only the per-spawn `agent.spawn_min_memory_gb` floor holds one, it reads the same clamped figure and must remain AFTER a start's price, and a start that does not fit waits in the queue (in memory when it has no durable row) instead of being refused on capacity -- the one refusal is a durable start whose wait the task store cannot record, which answers the store's error (`task_store_unavailable`); a slice held at `memory.high` only by clean file cache is not refused, because reclaiming that cache is cheap; and `AcpRuntime` reads `sandbox.agents_slice_throttling()` (`memory.current >= memory.high`, or the `high` counter climbing between probes) when its `initialize` handshake (cold-start budget `_INITIALIZE_TIMEOUT`, throttled or not) runs out — a deadline that lands with the process still alive under throttle raises `AcpRuntimeOverloaded` rather than reporting a killed process; that error carries `transient = False`, so the retry layers that read the verdict structurally do not respawn a fresh cold start into the same throttle, and the message names the remedy (free agent memory). Unavailable or `systemctl` fails: no-op plus one loud SECURITY warning, the slice and per-scope `MemoryMax` still apply |
| Bounded restart shutdown | `dashboard/handlers/sessions_parts/restart.py` | Dashboard Apply & Restart | 10s (`_SHUTDOWN_TIMEOUT_SECS`) | No | `asyncio.wait_for` on `provider.shutdown()`; `_sync_kill_provider` fallback on timeout |
| Subagent injection outer cap | `subagent_parts/run_surface.py` `_run()` | Per-subagent completion | 1200s (`_ON_DONE_TIMEOUT`) | No | Covers semaphore wait plus injection; on timeout kills the stuck kiro-cli via `sessions.reset()`, unless the parent's own turn holds the session, and queues a failure event for the parent to drain |
| Subagent injection inner cap | `slack/gateway_runtime/subagent_injection.py` | Per `stream_and_collect` | 900s (`INJECTION_TIMEOUT`, from `_DEFAULT_INJECTION_TIMEOUT`; override with `KIROCREW_INJECTION_TIMEOUT`, clamped down to `_ON_DONE_TIMEOUT`) | No | `_inject_with_retry` up to 3 attempts with backoff, bounded by the outer 1200s cap |
| Prompt-busy recovery | `llm_helpers_parts/turn_stream.py` | Per `stream_and_collect` | 2 retries plus backoff | No | Cancels the orphaned prompt; kills the provider on exhaustion |
| Message queue | `session_parts/claims.py` plus `slack/events.py`, `slack/events_queue.py`, `slack/events_inbound.py` and `slack/midturn.py` | Per Slack thread | Unbounded FIFO | No | Steers a message into the running turn by default (`messaging.queue_mode: steer`); queues it with `!queue`, `queue_mode: queue`, or when the steer does not land; `message_deleted` cancels; `!stop` clears |
| Orphaned dashboard reaping | `session_parts/sweeps.py` | Dashboard sessions | Immediate | Yes | `set_active_dashboard_slots()` reaps sessions whose slot is gone |
| Empty dir cleanup | `session.py` | `sessions/` subdirs | Startup | No | Removes empty dirs left by timed-out subagents |
| `cleanup_orphaned_sessions` | `session_pid.py` | All kiro-cli PIDs | Startup and shutdown only | No | Reads `kiro_session_pids.txt`, validates that each PID still names the process the entry recorded (start token, so a recycled PID is spared), kills descendants bottom-up, truncates the file. Also removes stale `session_pid_*.txt` files for dead processes, and calls `_cleanup_orphaned_mcp_servers()` internally |
| `_cleanup_orphaned_mcp_servers` | `session_pid.py` | MCP child PIDs | Every ~5 min (periodic sweep) | Yes, runs in `_cleanup_loop` | Scans for orphaned MCP processes, sends SIGKILL |
| Idle session expiry | `session_parts/sweeps.py` | All sessions | `session.timeout_secs`, clamped up to a 60s minimum; `0` disables the sweep but keeps process hygiene | Yes, runs in `_cleanup_loop` (~5 min interval) | Calls `provider.shutdown()`, removes the session |
| Circuit breaker | `session_parts/policy.py` plus `session_allocation.py` | Per session | 5 consecutive failures (`_CIRCUIT_BREAKER_THRESHOLD`) | No | Auto-resets the session (kills the process, creates a fresh one) |
| Context compaction | `session_parts/turn_context.py` | Chat sessions | `session.autocompact_pct` | No | Sends `/compact` to kiro-cli to free context window |
| Background session recycle | `session_parts/policy.py` plus `session_background.py` | Background sessions (cron, subagent) | 70% context usage (`_BG_RECYCLE_PCT`) | No | Recycles the session before context overflow |
| Watchdog process liveness | `taskrunner_parts/run_steps.py` | Task runner steps | 2 consecutive dead checks (`_DEAD_THRESHOLD`) at 30s intervals | Yes, part of the watchdog loop | Resets the session to trigger crash recovery |
| Config bound clamp | `config/loader_builders.py` | Subagent count, timeouts and pool size at load time | `subagent_auto_max` and `max_subagents` to 64 (`SUBAGENT_AUTO_MAX_CEILING`), a positive `subagent_timeout_secs` raised to 60 with no upper bound (0 is no deadline; a subagent has no turn limit setting, only a spawn's own `max_turns`), `chat_turn_timeout_secs` 300..86400 (`CHAT_TURN_TIMEOUT_MAX`; 14400 is the default, not the ceiling), `session_start_timeout_secs`, `tool_approval_timeout_secs` 30..7200 and cross-field to 60s under the turn ceiling (`APPROVAL_TURN_MARGIN_SECS`), `loop_stall_exit_after_secs` 10..300, `dashboard.chat_entry_cache_max_entries` and `dashboard.chat_entry_cache_max_bytes`, `pool_size` 0..10, `session.reconcile_max_kills` (floor 0, its off value) (`_SECURITY_BOUNDED_FIELDS`) | No | `_clamp_security_bounds` clamps out-of-range ints, logs a WARNING, emits SEL `config_bounds_clamped` (`outcome=clamped`) |

With the runtime fabric on, where chats share processes (`limits_off.HOST_MEMORY`
lifted), the soft ceilings in the scope and slice rows are not applied unless a
`resource_limits.scope_memory_high_pct` is stored, which a scope keeps; the hard `MemoryMax` rows still apply
(see [the aggregate slice ceiling](#the-aggregate-slice-ceiling-memoryhigh-on-kirocrew-agentsslice)).
Then `admission_check` does not refuse background work at a critical posture either
(`edition_locks.limit_lifted("host_memory")`): the agent budget admits active work by free memory
instead (`agent_budget._read_free`). A gateway whose default backend's chats do not share
keeps every row as written, and so does Windows, where the lift is off
(`limits_off.HOST_MEMORY_LIFTS`): an allocation past the commit limit fails there in
whichever process asks next, the gateway included, and no slice bounds the agents together.

## Per-workflow coverage matrix

|  | Primary timeout | Watchdog / reaper | Process cleanup | Context management |
|--|----------------|-------------------|-----------------|-------------------|
| **Chat subagents** | `wait_for` 3 h | Reaper (60s sweep) | `reset()` plus SIGKILL fallback | `_BG_RECYCLE_PCT` 70% recycle |
| **Cron jobs** | Per-job `timeout_secs` (30 min default, 1..86400s) | Reaper (60s sweep, same deadline) | `reset()` plus SIGKILL fallback | `_BG_RECYCLE_PCT` 70% recycle |
| **Task runner** | Global timeout plus stall detection | Watchdog (30s heartbeat) | `_cleanup_run_sessions` plus `asyncio.shield` | Compaction at `autocompact_pct` |
| **Other background sessions** (shared: heartbeat, lessons) | Workflow-specific cap where present (heartbeat: 30 min); otherwise idle expiry | Periodic sweep (~5 min) | `cleanup_orphaned_sessions` at startup | `_BG_RECYCLE_PCT` 70% recycle |

The shared background-session row has no universal per-turn timeout: heartbeat
adds its own 30-minute task cap, while a workflow without one relies on idle
expiry, its own watchdog, or context recycle. Cron is listed separately because
its persisted `timeout_secs` supplies a per-wake deadline.

## Per-process resource limits

`security.apply_resource_limits(config)` resolves the POSIX `setrlimit` caps, and
`sandbox._rlimit_spec()` renders them as the `RLIMIT_NAME:value` policy string that
`_spawn_exec_shim.py` applies **after `exec`**, in the single-threaded child.
`sandbox.create_subprocess_limited()` is the accessor every agent-influenced ASYNC spawn
uses: it prepends the shim via `spawn_shim_argv()` and passes `preexec_fn=None`. The
shim's interpreter is `supervised_tree.supervisor_interpreter_prefix()`: on Linux
`/proc/self/exe`, the program the gateway runs, never a virtual environment's
`bin/python` or a standard library its `pyvenv.cfg` names, both writable to the
sandbox; `sys.executable` where there is no `/proc`. Where `/proc/self/exe` names the
dynamic loader that started Python, it is that loader by `/proc/self/exe` with its
library options (`--argv0` dropped; only absolute, non-empty library-path entries, each
root-owned down its whole path unless the program is the account's own file; no preload
or audit library; no hwcaps-prepend name with a `/`; no value or program with a `$`) and
the program resolved at import; with a value or program it does not carry it is
`sys.executable` with its symlinks resolved, as before
([security](../system-specs/modules/security.md), "On Linux the interpreters a sandboxed
spawn starts outside the sandbox").

Seven profiles:

| Profile | Used by | Effect |
|---------|---------|--------|
| `tool` (default) | Every ordinary agent-influenced spawn | The full rlimit ceiling plus `oom_score_adj=1000` |
| `extractor` | The PDF text-extraction child (`pdf_extract.py` -> `python -m kiro_crew.pdf_extract_child`), fed untrusted document bytes on stdin by file-grep and knowledge ingest, and the Office parser child (`office_extract.py` -> `python -m kiro_crew.office_extract_child`), fed them by the dashboard's sheet, preview, deck and content search routes | A FIXED ceiling independent of `resource_limits`: `RLIMIT_AS` 1 GiB, `RLIMIT_CPU` 60 s, `RLIMIT_NOFILE` 1024, plus the OOM bias. `pdfplumber` allocates a page's whole character list before any caller can measure it, so the memory bound has to be on by default and one process down; a pure-CPython child measures ~270 MB virtual on a one-page document, which is why a virtual cap is safe here where `tool` leaves it opt-in. On Windows (no rlimits) `pdf_extract.py` spawns the child `CREATE_SUSPENDED`, attaches a Job object with `JobMemoryLimit` at the same byte count and `ActiveProcessLimit` of `1 + python_launcher_hops()` (a venv's `python.exe` redirector spawns the base interpreter as its child, which a limit of exactly one would refuse) via `platform_compat.apply_job_limits`, kills by tree (`kill_process_tree`, then `proc.kill()`) so the interpreter under a redirector is not orphaned, and FAILS CLOSED -- kills the unrun child and reports `unbounded` -- when the job cannot be attached. macOS accepts `RLIMIT_AS` without enforcing it, so the child additionally polices its own peak RSS (sampled every 20 ms) against the same 1 GiB and ends itself with the `memory` report: the ceiling there, a second layer on Linux. The sample is the CHILD's own high-water mark: `getrusage` `ru_maxrss` on macOS, but `/proc/self/status` `VmHWM` on Linux, because there `execve` folds the pre-exec image's peak into `ru_maxrss` and a child of a gateway already past 1 GiB would read its parent's peak on the first tick and lose every document unparsed |
| `session_host` | The trusted ACP session-host spawns (the launch tail `acp/launch.py`, for both `acp/client.py` and `acp/runtime.py`, when its scope carries `CPUWeight`) | RAISES NOFILE to the inherited hard limit and does nothing else. A session host multiplexes many MCP pipe pairs, and the 1024 cap caused EMFILE crashes. No OOM bias: a trusted session host must not be the preferred kill target while its cgroup scope bounds it |
| `unbounded_session_host` | The same launch tail, when `cgroup_scope_argv` could not wrap the spawn (no cgroup v2 delegation, or no trusted `systemd-run`) | `session_host`'s NOFILE headroom plus the OOM bias. With no `memory.max` over the tree, the host OOM killer is the only memory ceiling, and an unbiased tree ties the gateway at `oom_score_adj` 0, where the gateway's size makes it the victim and every session dies. Biased, the kernel takes the largest process in some agent tree, including commands the harness runs itself, which no `tool` spawn covers. Also nice 10 (`_PROFILE_NICE`, `--nice=`): with no `CPUWeight` over the tree, the runtimes and the builds they start would otherwise compete with the gateway at nice 0 and can starve its event loop |
| `unweighted_session_host` | The same launch tail, when the scope wraps the spawn without `CPUWeight` (the cpu controller is not delegated) | `session_host`'s NOFILE headroom and no OOM bias, since the scope's `memory.max` bounds the tree. Nice 10, as for `unbounded_session_host`: with no `CPUWeight` the tree would otherwise compete with the gateway at nice 0 |
| `build` | The backend of an app whose host grants ask for `build_rlimit` (`apps/backend.py`; Dev Fleet's, through its pin row's frozen `hostGrants`), and every build it spawns | Vite and npm need thousands of descriptors; keeps the OOM bias |
| `none` | The user's own interactive terminal | No rlimits and no OOM bias, so the shim is skipped entirely unless the spawn also asks for a controlling terminal (`ctty_fd=`), which the terminal does |

Async, shim-routed spawns cover MCP server probes (`mcp_discovery_probe.py`), the app
registry's clone and build spawns (`apps/registry.py`, `apps/registry_pipeline/`, `apps/routes.py`), the task
runner's test spawn (`task_executor.py`), agent-selected git (`git_coord.py`), shell
hooks (`hooks.py`), the knowledge worker pool (`knowledge/llm_pool.py`), voice
synthesis (`voice_reply.py`), the source-provider CLI spawns
(`dashboard/source_providers/runner.py`), and the builtin app subprocesses under
`apps/builtins/`. Synchronous `subprocess.run` / `Popen` spawns route through
`run_limited()` / `popen_limited()`, the sync siblings of the async wrapper: same
post-exec delivery, same refusal of a caller-supplied `preexec_fn`, and the same
fallback to `preexec_fn` when a profile carries policy but no shim is available.
The core gateway is migrated, including cron scripts (`cron_script.py`) and
app-backend dependency installs (`apps/backend.py` npm, `apps/backend_runtime/provisioning.py` pip), and so are the builtin app
backends under `apps/builtins/` and the two standalone scripts under
`deploy/skills/`. No call site passes `resource_limit_preexec()` as `preexec_fn=`
any more; the shrink-only ratchet in `test/test_spawn_preexec_guard.py` is empty
and fails on any NEW synchronous `preexec_fn` spawn anywhere under
`src/kiro_crew`. A synchronous spawn wedges a worker thread rather than the event
loop, so the hazard below does not apply to it with the same force, but it is the
same `fork()` and the child still inherits every open fd until it `exec`s.

Because the shim source rides in argv as a single ~8 KB `-c` element, the sync
wrappers reset what the spawn reports back — `CompletedProcess.args`, `Popen.args`,
and the `cmd` of a `CalledProcessError` / `TimeoutExpired` — to the command's own
argv, so a `check=True` or timeout failure does not put the whole shim into the log
line.

`test/test_spawn_audit.py` enforces that every sandbox-routed spawn also applies the
ceiling, so the helper cannot regress into dead code.

### Why after `exec` and not in a `preexec_fn`

`preexec_fn` forces CPython off `posix_spawn`/`vfork` onto a plain `fork()` of the
multi-GB, roughly-118-thread gateway, and runs Python bytecode in the child before
`exec`. A lock another thread held at fork time cannot be released there, so the child can
wedge before ever reaching `exec`, and a wedged child takes more than itself down:

- `subprocess.Popen._execute_child` blocks in an unbounded `os.read(errpipe_read, ...)`
  waiting for the child to exec or die. For `asyncio.create_subprocess_exec` on a stock loop
  that read runs on the event loop thread with no `await` point, so no `asyncio.wait_for` can
  interrupt it and the whole gateway stops. The gateway loop builds each child on a worker
  thread instead ([platform-compat](../system-specs/common/platform-compat.md#posix-gateway-spawns-build-their-child-off-the-event-loop)),
  but the `fork()` itself still holds the GIL, and a wedged child holds that worker.
- `_posixsubprocess`'s `child_exec()` runs `_close_open_fds()` *after* `preexec_fn`, so the
  wedged child still holds a duplicate of every inherited fd, `gateway.lock` and the
  dashboard's listening socket included, which then outlive the gateway.

This is observed behavior, not theory: a child deadlocked in a futex, never exec'd, and
pinned the fds it inherited. Limits set post-`exec` are inherited by the exec'd image and
all its descendants, so coverage is unchanged; only the delivery point moved.
`test/test_spawn_preexec_guard.py` is the AST tripwire that keeps a new async call site
from reintroducing the fork.

**One documented exception**, allowlisted in the tripwire:

- `sandbox.create_subprocess_limited`'s own fallback, for a host with no usable shim
  (non-POSIX, or a truncated install). Dropping the caps silently would be worse.

`dashboard/handlers/terminal.py`'s interactive shell is NOT an exception, and the reason is
worth stating because the callable a fork would run there looks harmless. It carries the
`none` profile, so the shim has no *limits* to deliver for it, and the callable is a single
pre-resolved `ioctl` claiming the PTY as the controlling terminal -- no allocation, no lock
acquisition. The fork it forces is not harmless: at 3GB resident and 121 threads the
page-table copy holds the event loop for **107ms per terminal open** (13ms at 0.52GB, so it
tracks resident size), and a clone that cannot reach `exec` holds it without bound. The shim
carries the claim instead, through `--ctty-fd=`, which brings the loop-side cost to
**0.5ms**: the interpreter startup it adds is paid by the CHILD after `exec`, not by the
loop waiting for it.

`--group-anchor-fd=` (`create_subprocess_limited(group_anchor_fd=...)`, passed by script
hooks only) makes the shim fork, after its session step and before the limits, a process
that stays in the child's process group until a pipe the caller keeps reads EOF. The
caller can then still signal the group by its id after the command was reaped
([memory-skills-hooks](../system-specs/modules/memory-skills-hooks.md)). It is the only
process the shim leaves running, and it is forked twice, so it is never the command's child.

`--start-fd=` (`popen_limited(start_fd=...)`, passed by the app backend spawn only) makes the
shim wait on a pipe before anything else and run the command only once the caller has
written a byte to it. End of file, the caller's death included, ends the shim without
running it, so a child nobody has on record is never left behind
([app-kit-platform](../system-specs/modules/app-kit-platform.md)).

### Defaults: one safe blanket limit, three opt-in knobs

- **`RLIMIT_NOFILE = 1024` (default-on)**, max open file descriptors. It is
  **per-process**, generous enough that no legitimate tool trips it, yet finite, so a
  descriptor leak (which climbs unbounded) is arrested. This is the only limit safe as a
  blanket default.
- **`RLIMIT_NPROC = 0` (disabled).** It is enforced **per real UID** against the count of
  ALL the user's existing processes *and threads*, not the spawn's own subtree. A busy
  login or desktop UID routinely holds thousands of threads (roughly 3600 measured on one
  dev host), so any fixed cap tight enough to bound a fork bomb already sits below the
  host's baseline and would make **every** spawn fail to fork (EAGAIN), strictly worse than
  the DoS gap. Safe to enable only when the gateway runs as its own dedicated UID, through
  its own key, `max_user_processes`. `max_processes` is the scope's task budget only and
  never sets it, because a budget sized for one spawn tree would be below the UID's
  baseline. cgroup v2 `pids.max` (per-cgroup, not per-UID) is the correct fork-bomb
  ceiling. Darwin nuance:
  the kernel silently clamps a non-root `RLIMIT_NPROC` to `kern.maxprocperuid`, which can
  sit below the inherited hard cap (`kern.maxproc`); the clamp is strictly tighter, so
  enforcement is unaffected, and `test_config_overrides_applied` folds the sysctl into its
  expectation on macOS.
- **`RLIMIT_CPU = 0` (disabled).** CPU-seconds accrue over a process's **whole lifetime**,
  and the root agent runs up to a 30-minute turn while a busy tool-heavy session can
  legitimately burn hundreds of CPU-seconds, so a non-zero global cap would `SIGXCPU`-kill
  healthy sessions. Opt in per deployment only when the spawn population is exclusively
  short-lived.
- **`RLIMIT_AS = 0` (disabled).** It caps **virtual** address space, not resident memory,
  and Node/V8 (kiro-cli, every npm MCP server) reserves huge virtual mappings far exceeding
  real use (roughly 2 GB VSZ measured for 4 idle worker threads, 3.4 GB for 8, and
  `fetch()` cannot allocate its Wasm parser under 5 GB), so even a generous 4 GB cap
  `SIGKILL`s normal MCP-heavy sessions with spurious ENOMEM. A GraalVM native image
  reserves its heap range at startup and fails to create its isolate under such a cap (one
  CLI was measured failing at 16 GB and starting at 64 GB). cgroup v2 `memory.max` is the
  correct RSS ceiling; `RLIMIT_AS` is left as an opt-in escape hatch for non-Node fleets,
  set through its own key, `max_address_space_mb`. `max_memory_mb` is the resident cap
  only and never sets it, because every script and command cron spawns on the `tool`
  profile, so a resident budget that also set `RLIMIT_AS` would stop those binaries from
  starting in every cron child. `kirocrew config set` warns when the key is given a
  positive value.

**Config.** Operators override the defaults with a `resource_limits` object in the config
JSON: `max_user_processes`, `max_open_files`, `max_cpu_seconds`, `max_address_space_mb`,
`max_processes` and `max_memory_mb` (per-scope), plus `max_total_memory_mb` and
`max_total_processes`
(aggregate, on the slice), each a positive int to set; `0` leaves an rlimit inherited and gives
a scope or slice key its default. `max_processes` is accepted up to 4294967295 and
`max_memory_mb` up to 2^44 - 1, the widths of the Windows Job fields they fill
(`ActiveProcessLimit`, a 32-bit count, and `JobMemoryLimit`, a 64-bit byte count); a
larger value is refused with one warning and the default applies on every platform,
because the Job field would otherwise wrap it to a small ceiling or none. A
requested limit is always clamped **down**
to the inherited hard limit, so the helper only tightens, never raises. On non-POSIX
platforms (no `resource` module) it is a no-op; on a platform lacking a specific rlimit
(macOS has no `RLIMIT_NPROC`) that limit degrades gracefully.

## The cgroup v2 scope

Because RLIMIT is the wrong tool for the fork-bomb and memory-DoS threats (`RLIMIT_NPROC`
is per-UID, `RLIMIT_AS` caps virtual rather than resident memory), the actual default-on
defense for both is a **cgroup v2 scope** applied by `sandbox.cgroup_scope_argv()`. Every
agent-influenced spawn is wrapped in a transient `systemd-run --user --scope` nested under
an instance-specific child of `kirocrew-agents.slice`. The child separates live,
dev, and pod gateway populations; the shared parent remains the aggregate hard
and soft enforcement boundary. Each scope has:

- **`TasksMax`** = `pids.max`, default **8192** from `_CGROUP_DEFAULT_MAX_PROCESSES`
  (override via `resource_limits.max_processes`), the **fork-bomb** ceiling. `pids.max`
  counts tasks (threads), not processes. 1024 starved legitimate JVM build trees (Gradle
  plus parallel test workers need thousands of threads, failing as `pthread_create` EAGAIN
  while the host is idle); 8192 still bounds fork bombs, which spawn tens of thousands of
  tasks near-instantly. It is per-cgroup, so it bounds the agent plus all its MCP-server and
  tool descendants as one unit without the per-UID footgun. `fork()` fails `EAGAIN` past it.
- **`MemoryMax`** plus **`MemorySwapMax=0`** = `memory.max`, default **65% of physical RAM**
  (`_CGROUP_MEMORY_FRACTION`, roughly 10.6 GB on a 16 GB box and 21.3 GB on 32 GB;
  overridable via `max_memory_mb`, with an 8192 MB fallback from
  `_CGROUP_FALLBACK_MAX_MEMORY_MB` when host RAM cannot be read), the **memory-balloon**
  ceiling. It scales with the machine, where a flat 8 GB cap was both too tight on big boxes
  and too loose on small ones. There is deliberately **no floor**: a floor could push a tiny
  box above 65%, and 65% is the ceiling on our take. It is lowered with the slice's own
  default on a small host (`_with_host_room`, below), so a scope's default line never sits
  above the slice's: 4,707 MiB on a 7,779 MiB host. It is a **per-scope** cap (each spawn
  tree gets its own scope), so it bounds a single runaway tree while leaving headroom for the
  OS and the gateway; the aggregate across concurrent scopes is bounded separately by the
  slice ceiling below. It is a
  true RSS cap, not virtual, so it does not trip on Node/V8's large virtual mappings; the
  kernel OOM-kills one process in the scope on breach. The scope also carries
  `OOMPolicy=continue` once `probe_scope_oom_policy` has started one empty scope with it:
  the manager's default, `stop`, would otherwise stop the rest of the scope, which is the
  runtime and every session it serves. Upstream systemd takes the property on a scope from
  version 253; an older `systemd-run` refuses it as an unknown assignment and would fail
  the spawn, so until the probe answers yes the property is left out. The gateway asks at
  startup in the background, and a spawn that finds no answer yet asks again at most once a
  minute. With the runtime fabric preview on, an engine start
  (`runtime_spawn_launch._launch_tools`) asks the probe itself each time the answer is
  still unknown, which can take up to 10 s.
- **No stop of its own for a scope whose root the kernel killed**, with the runtime fabric
  preview on or off, as on main. `OOMPolicy=continue` leaves a scope's tree running when the
  kernel kills its root, and the root's exit stops nothing. The scope reaper then judges the
  scope by its usual rules
  ([session](../system-specs/modules/session.md#reaping-abandoned-agent-scopes)), and
  `kirocrew doctor` lists one older than ten minutes that it keeps because no agent runtime
  is left in it or a member is not this install's, for the operator to stop
  ([2026-11-10 decision](../decisions/2026-11-10-a-runtime-scope-with-no-agent-runtime-left-is-the-operators-to-stop.md)).
- **`MemoryHigh`** = `memory.high`, default **99% of that scope's own `MemoryMax`**
  (`_CGROUP_DEFAULT_SCOPE_MEMORY_HIGH_PCT`, resolved by `_scope_memory_high_mb`; override via
  `resource_limits.scope_memory_high_pct`, accepted 1-100, `0` emits no `MemoryHigh` and
  leaves the scope at `memory.high=max` as before; anything else uses the default), the
  **per-runtime isolation** ceiling. The kernel charges page cache to the cgroup that read the
  file, so without it one runtime's file-heavy work (build trees, repo checkouts) filled the
  shared slice `memory.high` below and every runtime was throttled together. With it,
  a runtime past its own `memory.high` reclaims its own cache and is throttled alone first. The
  gap to `MemoryMax` is kept at 1% on purpose: above `memory.high` the kernel puts the
  allocating process to sleep for a time that grows with the square of the overage, so with
  a wider gap (it was 10%) a command that ran out of memory hung for minutes and was never
  ended. At 1% it reaches `MemoryMax` and the kernel ends it. The value is floored at 1 MB and never exceeds
  `MemoryMax`. Not enforced on Windows or macOS.
  With the runtime fabric on only a stored percentage is applied: see the aggregate
  slice ceiling below for when the automatic 99% is lifted.
- **`CPUWeight`**, default **50** from `_CGROUP_DEFAULT_CPU_WEIGHT` (systemd's own default is
  100; override via `resource_limits.cpu_weight`), the **CPU fair-share** control, emitted
  only when the `cpu` controller is delegated. It is a proportional share, never a hard
  throttle: agent scopes use 100% of an idle host but yield to interactive work under CPU
  contention. A hard cap, `CPUQuota`, is available **opt-in only** via
  `resource_limits.max_cpu_percent` (`200` = 2 cores) and is off by default because hard
  quotas slow legitimate builds.
- **Background `CPUWeight`**, default **1** from `_CGROUP_DEFAULT_BACKGROUND_CPU_WEIGHT`
  (`resource_limits.background_cpu_weight`, at least 1, never above `cpu_weight`; runtime fabric on only): the scope of
  an agent engine no person waits on (a dispatched worker's, a workflow step's, memory
  cleanup's; `acp/launch_fabric.no_person_waits`, the same class its placement used,
  `runtime_ownership._person_start`) and every MCP server and tool it starts. Rewritten into
  the scope's argv by `sandbox.background_scope_argv`; no other property changes. Under CPU
  contention a person's engine, a conductor's and their MCP servers get the CPU first; an
  idle host still gives background engines every core. Linux with a delegated cpu
  controller only: elsewhere the argv carries no `CPUWeight` and is left as it is. With
  the runtime fabric off (`edition_locks.runtime_fabric_on`) `background_scope_argv` returns the argv as it is: every
  engine's scope has the one `CPUWeight`.

The spawn shim additionally writes `oom_score_adj=1000` on the child it execs (inherited by
its descendants), biasing the kernel OOM killer toward tool subprocesses so a
memory-ballooning command is killed *before* `memory.max` takes out the entire agent scope.
It is requested explicitly (`--oom-bias`) by the `tool`, `build`, `extractor` and
`unbounded_session_host` profiles only (`_PROFILE_OOM_BIAS`). A command KAS runs itself is no
Crew spawn, so when one becomes a background job Crew writes the same score on the commands
the engine runs (`acp.tool_commands.prefer_for_oom`); otherwise many small jobs leave the engine
as the scope's biggest process, and the kernel's kill ends all of them with it.

With the runtime fabric on, an engine no person waits on (the class the background
`CPUWeight` above goes by) and everything it starts carry 300 points more than a person's
engine (`acp/launch_fabric.ends_first`, `BACKGROUND_OOM_POINTS`), so when the slice or the
host runs out, the kernel ends background work before the engine that holds up to 64 of a
person's chats. The points are thousandths of the memory being shared out: a process that
holds 30% more of it than the background engine still goes first, so one runaway command
under a person's engine is not spared at the cost of every worker. A `sh` inside the scope raises the
score, relative to the one it inherits, and execs the command. Where no scope wraps the
engine, `unbounded_session_host` gives both kinds the top score, so size decides there. Off,
as on main, both carry the same score.

For `unbounded_session_host` and `unweighted_session_host` only, the shim also raises the
child's nice value by 10 (`--nice=10`, `_PROFILE_NICE`), inherited the same way, so the
gateway keeps CPU under contention when no scope `CPUWeight` covers the agent tree.

### Scope unit names

`systemd-run` names a scope after the invocation (`run-u<N>.scope`) unless it is
given a `--unit`, so a scope in a kernel OOM report or a `systemctl` listing
identifies nothing about what it held. `AcpRuntime._spawn` passes
`--unit kirocrew-rt-<spawn instance>.scope` (`sandbox.scope_unit_name` builds the
name, `sandbox.name_scope_unit` inserts it) and logs that unit name beside the
runtime's pid at initialization, so an operator reading a kill can join the scope
back to the runtime it held, and from that pid to the sessions it served — those
are logged against the same pid as they are created.

Every other wrap keeps the default anonymous name: cron, app-backend, hook, git and
tool spawns. `AcpClient._spawn` names its scope too, as
`kirocrew-cl-<process instance>.scope` (`_CLIENT_SCOPE_UNIT_PREFIX`), because its
scope admission wait must find the unit in `/proc/<pid>/cgroup`. The prefix is its
own, so the readers of `kirocrew-rt-*` runtime scopes skip it. The token is not
written to the child's environment, so no reader can match a process to the scope
through its environment. The client's `scope_admission` log record names the unit
beside the pid.

### Failed scopes are collected

Every wrap passes `--collect` (`CollectMode=inactive-or-failed`). `systemd-run --scope`
registers its own pid and waits for the user manager to attach it before it execs the
command. If that pid is gone before the manager attaches it (a caller timed out and
killed the waiting wrapper), the scope fails with `Result=resources` ("No PIDs left to
attach"); a kernel OOM kill fails it too. Without `--collect` the manager keeps each
failed unit loaded until someone runs `reset-failed`, so a slow manager whose callers
keep timing out accumulates failed units on every call. With it, the unit record is
freed once the scope ends. No limit changes. `test/test_scope_collect_policy.py` pins
the flag and has an opt-in check against a real user manager.

### The aggregate slice ceiling (`memory.high` on `kirocrew-agents.slice`)

`MemoryMax` is a **per-scope** cap, and scopes are created per spawn — so several
concurrent agent trees, each legitimately under its own 65% ceiling, can still **sum past
physical RAM** and livelock a swapless host: nothing individually breaches, everything
collectively starves. The containment for that failure mode is one level up, on the slice
every agent scope is parented under. `sandbox._ensure_agent_slice_memory_high()` sets
**`MemoryHigh`** on `kirocrew-agents.slice`, **75% of physical RAM**
(`_SLICE_MEMORY_HIGH_FRACTION`, with a `_SLICE_FALLBACK_MEMORY_HIGH_MB` = 12288 MB fallback
when RAM cannot be read); under 15,360 MiB, where the slice's `MemoryMax` keeps a fixed room
outside it, 0.75 / 0.80 of that lower `MemoryMax` instead, so it stays below the kill line
on every host size (4,412 MiB of 4,707 on a 7,779 MiB host). With the runtime fabric off
that is the line, as on main. With it on, where chats share processes
(`limits_off.HOST_MEMORY` lifted) it applies `MemoryHigh=infinity` and each scope gets
no `MemoryHigh` (`sandbox_slice._desired_slice_memory_high`,
`sandbox_cgroup._scope_memory_high_mb`): 50 chats on a 32 GB host passed 23.1 GB, the
kernel throttled every KAS engine together, and their `initialize` timed out at 90 s.
The hard `MemoryMax` ceilings, the slice's and each scope's, stay on by default, so
the slice is OOM-killed before the host and the gateway outside it. They stay at main's value
or lower (`_with_host_room` lowers them on a host under 15,360 MiB). While
`limits_off.HOST_MEMORY` is lifted the automatic scope percentage is lifted, and a
`resource_limits.scope_memory_high_pct` the operator stored is kept (`0` emits none, as
without the fabric; a value outside 0..100 counts as unset). No setting gives the slice
ceiling back. The only ways back to it, and to the automatic scope percentage, are the
runtime fabric off, or a gateway whose default backend's chats do not share processes
(Claude and Codex among them), whose soft ceilings are main's or lower. The ceiling is deliberately **not config-driven**: the slice is
UID-global — every gateway instance under the user (live, dev-backend, pods where delegation
applies) parents scopes into the same slice — so a per-instance config key would let one
permissively-configured instance lift or lower the ceiling that protects the others.
Past `memory.high` the kernel **throttles and reclaims** the whole subtree
instead of OOM-killing it — agents slow down, the host stays interactive, and each scope's
`memory.max` still hard-kills an individual runaway. The gateway itself never runs inside
the slice, so slice pressure degrades agents, never the control plane.

The mechanism is deliberately root-free and stateless on disk: `systemctl --user
set-property --runtime kirocrew-agents.slice MemoryHigh=<N>M`, run by the unprivileged user
manager that owns the slice. `--runtime` keeps the drop-in under `$XDG_RUNTIME_DIR` (it
vanishes with the login session), so no persistent unit files accumulate and a stale ceiling
never outlives the login session. Reconciliation before each scope wrap is a no-op string
compare in steady state; after a re-login (a new enforcement epoch from the probe) the first
spawn applies the ceiling to the new user manager. It shares the scope
wrapper's availability gate (`_probe_cgroup_scope`: Linux, cgroup v2, `memory` controller
delegated, systemd user session); where that gate fails, or `systemctl` itself fails, the
ceiling degrades to a no-op with **one loud SECURITY warning** per login session and agent
spawns proceed uncontained at the slice level — per-scope `MemoryMax` still applies.

Throttling past `memory.high` is otherwise **silent**: agents just slow down, nothing kills,
and nothing alerts (per-scope `MemoryMax` never fired). To keep "agents mysteriously slow"
diagnosable as ceiling throttling rather than a hang, each reconcile also reads the slice
cgroup's `memory.events.local` and logs **one warning per climbing episode** of its `high`
counter (the kernel's count of throttle-and-reclaim passes for the slice's OWN ceiling; the
hierarchical `memory.events` also counts each scope's own `MemoryHigh` breaches, so it is never
read; a kernel without the `.local` file gives no counter signal): the first
observed increase logs, further increases stay silent until the counter is seen stable, and
a counter that went *down* is a recreated slice cgroup and only re-baselines. The read is a
plain file read of the systemd user manager's cgroup subtree, shares the reconciler's
per-spawn cadence and kill switch, and degrades to a silent no-op wherever the file does not
exist (macOS/Windows, no cgroup v2, slice not materialized).

**Page cache counts against the ceiling, so the gateway reclaims it first.** The kernel
charges page cache to the cgroup that read the file, so file-heavy agent work (build trees,
checkouts, logs) fills `memory.high` with clean cache. `memory.current` then sits at the
ceiling and the kernel throttles the whole subtree, even when almost none of it is process
memory (one host measured 1030 GiB of file cache against 27 GiB of anon).
`sandbox.reclaim_agents_slice_page_cache()` runs on every tick of the resource-pressure
sampler (`notifications/resource_pressure.py`, already on a worker thread) and writes the
slice's `memory.reclaim` when all of these hold:

- `memory.high` is finite, and `memory.current` is at least the trigger percent of it
  (`resource_limits.slice_reclaim_trigger_pct`: unset is `95`, `0` turns the feature off,
  `50..99` is used as written, anything else is `95`);
- reclaimable file cache is at least half of `memory.current`, where reclaimable is
  `file - shmem - file_dirty - file_writeback` from `memory.stat` (in cgroup v2 `file`
  includes `shmem`, and dirty pages need writeback first);
- a reclaim cannot push agent memory to swap: the slice's `memory.swap.max` reads `0`
  (`ensure_agents_slice_limits` sets `MemorySwapMax=0`) or the host has no swap
  (`SwapTotal` is `0`). Otherwise it is skipped, logged once at INFO.

It asks for enough to bring `memory.current` to 85% of `memory.high` (or ten points under
a lower trigger), capped at the reclaimable cache, in 1 GiB writes so one write cannot hold
the thread for minutes, and stops early once usage reaches the target, after 10 s, or when
the kernel answers `EAGAIN` (it reclaimed less than asked; logged at debug). The writes run
in their own daemon thread, so the sampler's 2 s probe budget is never spent on them, and
at most one episode starts per 60 s. Each episode logs one INFO line with
`memory.current`, `file` and `anon` before and after. A kernel without `memory.reclaim`
(before 5.19), or a write refused with any other error (`EACCES`, `EPERM`, `EINVAL`,
`ENOENT`), turns the feature off for the process with one log line (INFO for the missing
file, which is normal on an older kernel; WARNING for a refused write); nothing raises and no
spawn depends on it. Without cgroup v2, off Linux, or with the slice not materialized it
does nothing. A gateway inside a pod (`KIROCREW_POD` set) never reclaims: the slice it
sees is the user's live one. The slice is UID-global, so every non-pod gateway under the
user may reclaim it, each on its own 60 s limit; `0` turns off reclaim only for the gateway
whose config sets it, and a reclaim only drops clean cache and never moves the ceiling
itself. The floor also fails the test during whose run a refused write happened, since the
reclaim thread swallows the refusal. The test suite's host-service floor
(`test/conftest_floor_services.py`) refuses any `memory.reclaim` write under
`/sys/fs/cgroup`.

**The advisories name the ceiling their figure measured.** The posture's figure is the
tightest of host `MemAvailable`, a container limit and this slice's headroom. Its tight and
critical lines (`resource_status.resolve_memory_lines`) are taken of the total behind that
same figure, the smallest of host RAM, the container limit and the slice ceiling, which is
the smallest `min(memory.high, memory.max)` over the slice levels
(`subagent.agent_memory_total_gb`, read fresh on every probe): at the shipped defaults
the line is `max(4 GB, 15%)` tight and `max(2 GB, 5%)` critical (`agent.resource_*_pct`); a
GB value other than the default is used exactly, and `*_pct: 0` pins the GB value. When the
slice first appears its ceiling (its 75% `memory.high` at defaults) replaces host RAM as the
total, so the lines step down once, by about a quarter. The figure being that tight, agents can
read `critical` while the host still holds the quarter of RAM the ceiling keeps back, and the
dashboard's memory gauge, which reads host `MemAvailable`, shows plenty free. On a pressured
probe `resource_status_agent_ceiling.read_agent_ceiling()` checks whether the slice is the tighter reading
(below host `MemAvailable` and below any container headroom it measured, leaving out a level
whose usage cannot be read, as the figure does) and, when it is, records the
ceiling, the host figure and the `shmem` of the slice level that bound
(`subagent._agents_slice_binding`) on `ResourceStatus.agent_ceiling`.
The bell notes (`notifications/resource_pressure.py`) then say "Agent memory critically low"
or "Agent memory tight" with the host figure beside the agents' headroom, the recovery note
keeps the episode's wording, and the `[RESOURCES]` line, the `resource_status` tool,
`admission_check`'s refusal reason (what a deferred cron firing reports) and the posture
reading a watching conductor's work-ledger wake carries (`combined_posture`, and the memory
text of a step of decline) name the ceiling the same way. A host-bound reading keeps the
"Host memory" wording, and the conductor wake keeps "memory N GB free". Shared memory
is named once it holds a tenth of the ceiling (`_SLICE_SHMEM_NOTABLE_RATIO`): it is usually
files in a tmpfs (`/dev/shm`, a tmpfs `/tmp`), charged to the slice until they are deleted,
and no reclaim can drop it. The ample path reads nothing extra, and nothing gates on the
attribution: posture, admission and the spawn floor read the same figure as before.
In a container whose memory limit is at or under the unclamped critical line (in practice
its 2 GB floor: the percentage is taken of a total no larger than the limit), the
posture's figure never rises above that threshold, so at start-up the gateway logs one warning
naming that limit and the settings to lower
(`resource_status_container_limit.start_container_limit_notice`).

**A limit on the gateway's own unit is reported apart.** The container term counts only
the levels of the probing process's own cgroup ancestry that bound agent work: those the
slice is at or under, and those at or under the slice, so a tool server inside an agent
scope counts its own scope (`subagent.CGROUP_SCOPE_AGENTS`). Levels are left out only while
this process wraps its spawns into the slice (`_agent_spawns_wrapped`, the checks
`cgroup_scope_argv` makes); an unwrapped spawn inherits the gateway's cgroup, so every
level counts then. Every level also counts while an agent started unwrapped still runs,
after scopes came back (`unscoped_agents`: the ACP launch and the knowledge pool's CLI
worker record each by pid and start time; one-off tool subprocesses are not recorded). Before the first scope brings the slice up, its directory is absent, and the
walk places it at its systemd path (`sandbox._agents_slice_expected_cgroup_dir`). A level that does not, such as a dev-fleet pod unit's
`MemoryMax=4G` on `kirocrew-pod@<name>.service` beside `kirocrew.slice`, bounds the gateway
and not one agent, so stopping agents frees nothing under it. Counting it read a 247 GB
host as "~1.9 GB free, critical" and made the memory guard stop agent trees all day. That
level is the `gateway` scope instead (`resource_status_gateway_cap`):
`ResourceStatus.gateway_cap` carries one level's limit and headroom, paired (the low level
with the least headroom, else the level with the least), the `resource_status` tool prints
it, and once its headroom is at or under `min(agent.resource_pressure_gb, limit / 4)`
the `[RESOURCES]` line gains a sentence (remote-workspace turns included) and the bell gets one "Gateway process near its own
memory limit" note per low spell. The gateway cap and remote workspace checks use the
configured GB line without percentage scaling. It moves no posture: the guard, the spawn floor, the
work-ledger gate and `admission_check` never read it. Session import admission still reads
every level, because an import parses inside the gateway, and so do the STT boot prewarm,
the recall pool's child and the semantic-scoring cap, through
`subagent._gateway_available_memory_gb`: each holds memory in the gateway's own cgroup, so
it reads host `MemAvailable` and every level of that cgroup, and not the agents slice. The
memory backlog's embedder load also stands down while `gateway_cap_low` holds
(`slack/gateway_runtime/memory_lifecycle.py`). While spawns are wrapped, or the reader
already runs inside the shared slice (a tool server in an agent's scope), the slice term reads
this instance's own child slice, the shared slice and its parent `kirocrew.slice`, each
ceiling against its own level's usage, since a pod puts its agents' `MemoryMax` on the child
and an operator may cap `kirocrew.slice`; any other unwrapped spawn enters none of them, and
the shared slice alone is read for it. With no slice in view, or a slice
outside the mount being walked, every level counts as before.

**On WSL 2 every figure is read inside the virtual machine.** The gate, the posture and the slice
ceilings read Linux, so none of them sees what Windows has free, and page cache the virtual
machine holds counts as available. `resource_status.wsl_memory_note()` says so in the
`resource_status` tool and in `kirocrew doctor`, with the `.wslconfig` settings that bound
the virtual machine. Admission does not change.

**On macOS the advice follows the kernel's pressure level.** Available memory reads low on a
small Mac that is not short of memory, so `resource_status_advice.advised_level` takes the
level the dashboard's memory pill shows (`resource_status_memory_pill.memory_pill`): NORMAL
and WARN advise nothing, CRITICAL advises the lighter path while swap can grow and against any
heavy work once it cannot (`ResourceStatus.swap_headroom_bytes`, read by the probe at CRITICAL, under
`MACOS_SWAP_GROWTH_MARGIN_BYTES`; the critical bell note then rings at once), and the posture
decides only when the level cannot be read. With `resource_critical_gb` 0 the advice stays at
the lighter path. The `[RESOURCES]` line, the `resource_status` tool's guidance and
the tight, critical and recovery bell notes read it (`bell_posture` for the notes, where a
tier whose GB line is 0 stays off), and name the level with no GB figure. At WARN the
`[RESOURCES]` line says only that new subagents may queue. Advice only: `posture`, admission,
the spawn floor, the memory guard's trigger and sampling cadence, the pre-warm trim and the
conductor wake (`combined_posture`) keep the figure.

The tight and critical bell notes also carry one **Reduce memory use** button while a
sharing switch is off (`notifications/memory_sharing_hint.py`); the page it opens names
the switch, and the body gains no line, since the banner card shows only two. MCP sharing (`mcp_gateway.enabled`) is offered first and opens
`/mcp?view=sharing`; once it is on, ACP runtime sharing (the `chat_runtime_sharing`
Feature Preview, while the `runtime_fabric` preview is off; with Runtime Fabric on, sharing is on and there is no button) opens Settings > Developer > Feature Previews, except in a build that
locks Feature Previews. With both on, or the config unreadable, the notes carry no
button. The recovery note never does.

The kernel enforces both ceilings at `fork()` and allocation time, so there is no reaper
race. `--scope` execs into the target rather than forking a wrapper, so the gateway's PID
tracking, `killpg` and descendant scan are unaffected. It composes *outside* the OS-level
sandbox: a child is filesystem-isolated (namespace or seatbelt) **and** cgroup-bounded.
`test/test_spawn_audit.py` asserts every sandbox-routed spawn also applies the scope.

### The aggregate slice hard cap (`memory.max` and `TasksMax`)

`memory.max` is a **per-cgroup** limit and every scope is a sibling, so the per-scope
ceilings do not compose: N concurrent spawns may collectively request N × 65% of host RAM
with no single cgroup ever breaching its own limit — and `compute_max_subagents()` creates
exactly that concurrency (up to 32 subagents by default). cgroup v2 bounds a descendant by
the **minimum** effective limit of itself and all its ancestors, so the parent slice every
scope already nests under is the natural aggregate boundary.
`sandbox.ensure_agents_slice_limits()` puts a ceiling on it at gateway startup, or on the
first agent spawn of a login session that started after the gateway did. A pod
(`KIROCREW_POD`) is the exception: it boots from an empty home, so its defaults would replace
the ceiling the host's gateway set for every gateway's agents. It writes the same properties
on its own per-instance child (`kirocrew-agents-<token>.slice`), which the parent still
bounds, and the sampler's self-heal reads that child. Where systemd shows the parent's
`MemoryMax` or `TasksMax` as `infinity`, the pod also sets each such property on the parent,
so a host that runs only pods keeps an aggregate hard cap; a value already set is never
replaced. A pod can start in a new login session before the host gateway sees its own ceiling
gone, so the sampler's self-heal re-applies a gateway's ceiling once per new enforcement epoch
(a new login session), whatever the slice then reads. With the runtime fabric on, a process
with it off (a terminal `kirocrew` command, an app backend's child) still writes main's
values on this one per-user slice, once per process per login session, so the same self-heal
also puts this gateway's own values back (`sandbox_slice_fabric.restore_own_slice_pair`), each half
only one way, so a restore never raises `MemoryMax`; a restore does not write `TasksMax`. It
writes its own `MemoryMax` (with `MemorySwapMax=0`, which only tightens) only when the slice's `memory.max` reads above its own line, on
any host size: an off process writes a higher line only under 15 GiB, but a line raised by hand,
or by a gateway with a higher configured `max_total_memory_mb`, is put back too on the next
tick; off and main leave it. A lower line, configured by a neighbour or set by hand, stays, and so does a lower
`TasksMax` (`sandbox_slice_fabric._write_memory_max`; the start and the self-heal above
still write `TasksMax`). A pod restores the `MemoryMax` of its own child only and never writes the parent,
`MemoryHigh` included, and a
`MemoryMax` write that fails is tried again on each later tick. It
writes its own `MemoryHigh` only when the slice reads it finite where its own answer lifts
`MemoryHigh`, or finite and above its own finite line where it does not (memory guards on, or
a backend whose chats do not share processes, Claude and Codex among them); a finite line
never goes over a `max`. The `MemoryHigh` half goes first, both under the reconcile mutex,
whether or not an agent spawn has applied its `MemoryHigh` yet. It writes neither half when
the result would hold `memory.high` above `memory.max` (for example a `memory.max` set by hand
under its own finite `MemoryHigh`), while its `MemoryHigh` is disarmed (a failed apply keeps it
so until the next login session), or when the `MemoryHigh` write fails: the pair it read then
stays. So a restore never leaves `memory.high` above `memory.max`. A gateway whose configured
`max_total_memory_mb` is below its own finite `MemoryHigh` has that inverted pair as its own
start pair, as on main, so after an off process of another configuration writes main's pair it
writes neither half and the off pair stays, as on main, which has no restore. The restore logs which half it found past, at WARNING the first
time and at INFO after. `infinity` wins and the lower `MemoryMax` wins, so two gateways never
take turns, and an off gateway beside an on one loses its soft ceiling (Known gaps, 5). With the fabric off the
self-heal reads and calls exactly what main's does (`test_agents_slice_sticky.py`). Each write logs the slice's previous `pids.max` and `memory.max`, at WARNING when
it lowers either:

- **`MemoryMax`** plus **`MemorySwapMax=0`** on `kirocrew-agents.slice`, default **80% of
  physical RAM** (`_CGROUP_TOTAL_MEMORY_FRACTION`; 12288 MB fallback when RAM cannot be
  read; override via `resource_limits.max_total_memory_mb`), lowered on a small host so
  at least `_CGROUP_HOST_ROOM_MB` (3 GiB) stays outside the slice, and never under half the
  RAM (`_with_host_room`). On a 7.6 GiB host 1.9 GB was in use outside the slice and the
  kernel ran its host-wide killer with 0.7-0.9 GB still available, under the 80% line, so
  the host fell before the slice. The room equals 20% at 15 GiB, so 16 GiB and larger hosts
  keep 80%; a 7,779 MiB host gets 4,707 MiB. The room is fixed: a person's browser and
  editor outside the slice are not in it, so on a small desktop the host can still fill first.
  With the runtime fabric off (`edition_locks.runtime_fabric_on`) there is no room: `_with_host_room` returns the share as it
  is, so the slice, its `MemoryHigh` and a scope's default line are 80%, 75% and 65% of RAM
  on every host (`test_runtime_fabric_off_engines.py`).
  The fraction sits *above* the per-scope 65% — a slice tighter than one scope would silently shrink a single spawn's
  documented headroom — and below 100% so the OS and the gateway keep breathing room when
  agent work saturates the ceiling. The two memory knobs are deliberately independent:
  per-scope answers "how big may one tree get", aggregate answers "how much may all trees
  claim together".
- **`TasksMax`** on the slice, default sized from the host
  (`host_task_sizing.size_slice_tasks`: 512 tasks per runtime the slice's memory can hold
  plus one 8192-task scope, capped at half the tightest user or kernel task ceiling, never
  below 32768 unless that ceiling is lower; `_CGROUP_DEFAULT_MAX_TOTAL_TASKS` = 32768 when
  the host cannot be read; override via `resource_limits.max_total_processes`). `pids.max`
  has the same sibling-composition problem (32 scopes × 8192 = 262144 tasks), so the slice
  carries it too.

The property is applied with `systemctl --user set-property --runtime`, chosen over a
shipped unit drop-in deliberately: the value is re-derived from config and re-applied on
every gateway start, so a config change never leaves a stale on-disk artifact, and an
uninstall leaves nothing behind. It shares `_probe_cgroup_scope()`'s availability gate with
the per-spawn wrapper — where delegation is missing, both layers are skipped under the same
single SECURITY warning.

A slice-level breach OOM-kills *some* scope inside the slice, and the kernel picks the
victim — not necessarily the spawn that grew. To keep that diagnosable,
`sandbox.check_agents_slice_pressure()` (polled from the resource-pressure sampler's worker
thread) logs new `oom_kill` events with the victim scopes (each scope's own
`memory.events.local`), the slice's `memory.current` versus `memory.max`, and which limit
fired. The slice's own `memory.events.local max` means the aggregate ceiling engaged. Failing
that, a new hierarchical `oom` event means a scope hit its own per-tree limit, and the message
names this gateway's configured per-scope `MemoryMax` (a scope keeps the value it started
with, so this is configuration, not the victim's enforced limit). A new `oom_kill` with no
`oom` event means no limit inside the slice was reached: the kernel counts `oom_kill` for any
OOM killer, and an `oom` event raised above the slice does not reach it, so this is the
host-wide OOM killer or a limit on an enclosing slice, and the kernel log says which. A
victim scope already gone is pointed at the kernel log, which still names the killed process.
The worker only adds a report to those waiting for the loop, never replaces them, so a kill
found by a probe that outlived its timeout still reaches the bell on the next tick. At most
`MAX_PENDING_OOM_REPORTS` reports wait; older ones are counted, and the count opens the next
note. The loop pushes them as notes that each fit the bus body limit, and a report leaves the
stash only once its note was pushed. The same tick's pressure check runs however that push
ends, so a push that fails keeps its reports for the next tick without costing the tick its
critical alert.

A **task** breach has no comparable kernel event to observe: past `pids.max` the kernel
fails `fork()` with `EAGAIN` in whichever scope asks next, logs nothing, and every agent
under that slice hits the same wall at once — the whole agent population of this user's
gateways, since the slice lives in the per-UID user manager, not the machine's other users.
What makes it observable is the count on the way up, so
`resource_status.probe()` reads the slice's `pids.current` against its `pids.max` and carries
three figures on its snapshot — the slice total, the ceiling, and this instance's own
child-slice share, read separately so an install is never credited with a co-resident
gateway's tasks. The reading reaches the `resource_status` pull tool and the diagnostics
bundle's posture block; past
`_SLICE_TASKS_TIGHT_RATIO` (90%) of the ceiling it also rides the injected `[RESOURCES]`
line, and raises that line by itself when memory is not the constraint — the case the memory
figure cannot express at all. Note the asymmetry with memory, which is deliberate: the task
figure is **reported, never gated**. `posture` stays a single memory scalar, so
`admission_check` and `prewarm_allowance` behave identically at any task count, and a
refusal keeps naming the GB reading an operator can act on. The dashboard's `/api/system`
payload deliberately does NOT carry these figures: nothing renders them yet, and the key
lands in the same change as its consumer rather than ahead of it.

Where there is no cgroup task ceiling to approach (macOS, Windows, no delegation) all three
figures read `-1`. The RENDERED surfaces then print nothing rather than an unknown —
`summary_lines()` drops its line and the `[RESOURCES]` advisory cannot be raised by a task
count at all — while the diagnostics bundle carries the `-1` sentinel through, because a
reader parsing fields needs the key present to tell "not measurable here" from a field this
gateway version does not serve. An absent ceiling and an unreadable one stay distinct:
`pids.max` holding the kernel's `max` sentinel reports `0` and prints "no ceiling set", while
a read that fails — a slice released between the directory check and the read — reports `-1`
and prints "ceiling unreadable", so a teardown is never published as an absent limit.

Temp-directory headroom is the third figure the pull tool reports, and like the task figure
it is reported, never gated. `resource_status.temp_headroom_lines()` measures `/tmp`, the
first existing `TMPDIR`/`TEMP`/`TMP` directory, and the calling process's
`tempfile.gettempdir()`. A host without `os.statvfs` (native Windows) measures free space
through `shutil.disk_usage` and reports no inode limit. On macOS the free-space figure is
the larger of `statvfs` and `platform_compat.macos_volume_available_bytes`, the volume's
capacity for important usage, which counts space APFS frees on demand, and never above the
volume size. An agent's `$TMPDIR` is its own scratch dir, so `/tmp` is listed
explicitly, and the configured directory is read from the environment because
`gettempdir()` skips one that is full. The tool keeps a second root only when it sits on a different device,
and flags a root below 10% free space, below 10% free inodes, or under 1,000 free inodes.
These are the doctor's Runtime tmpfs thresholds. A low root adds a guidance line that sends
test homes and caches to `$KIROCREW_SCRATCH`, but only when that directory sits on a device
none of the low roots share and is not low itself, since it is usually the same directory
as `$TMPDIR`. Inodes are the usual limit on a tmpfs `/tmp`,
because every fake HOME a test run creates there rebuilds its own bytecode, uv and npm
caches. So the conductor wake's step of decline on disk (`_read_disk_posture`) measures what
is short: the worst free space while any root is low on space or none is low, else the worst
free inode percent of the roots low on inodes, and its text then says "inodes free".
`posture` stays memory-only: a full `/tmp` fails writes with `ENOSPC`, which an
admission gate holding back spawns would not fix. The doctor's Runtime tmpfs row adds `/tmp`
and the same configured temp directory to the sandbox's mount-source roots when the chooser
did not list them.
When a root is low, it counts the top-level directories there that hold `.cache/kirocrew`,
which marks a leftover test home. The scan is bounded to 4,096 entries and deletes nothing.
Every root that is a tmpfs, low or not, also gets an advisory line counting the top-level
directories that look like a git checkout or worktree (they hold `.git`, a directory or a
file) or a Python virtual environment (they hold `pyvenv.cfg`). An agent's temp variables
point at its scratch directory on disk, but a command that names `/tmp` directly still writes
there, and on a tmpfs that holds RAM until someone removes it. So on most Linux hosts the
same bounded top-level scan runs on every doctor run. It counts rather than sizes, skips a
top-level entry that is a link, does not look below the top level, and stays out of the
doctor's issue list. Nothing stops the write itself.

### Availability and fallback

The scope requires Linux with cgroup v2 delegation (the `pids` and `memory` controllers
delegated to the user manager) plus a systemd user session. The probe reads them from
`cgroup.controllers` of `user@<uid>.service`, where the scopes live, and from the user slice
above it only when that file does not exist, not when it cannot be read: the slice can list a controller the manager was not
delegated. Where that is unavailable (older
Linux without delegation, no user session, macOS), `cgroup_scope_argv` returns the argv
unchanged and logs a **one-time loud SECURITY warning**. `RLIMIT_NOFILE` still applies, but
the fork-bomb and memory ceilings are NOT enforced there. Operators on such hosts should run
the gateway under an externally-configured cgroup or container limit.

On Linux the fallback also leaves the agent's tree in the cgroup of the process that spawned
it, normally the gateway's own: the scope wrapper is the only step that moves it, and the
sandbox launcher writes no cgroup file. logind reads a process's login session from that
cgroup (a `session-<id>.scope` unit), and polkit reads a caller's session the same way. So
when that cgroup is a login session's scope (a gateway or a CLI command started from a console
or SSH shell and left there; a user service is not), a sandboxed command counts as part of that
session. polkit's `allow_active` answers are for clients in an active session on a local
console, so in such a session a sandboxed command that asks over the system bus, which the
sandbox leaves unchanged, can get the answers the logged-in user gets. A scoped tree runs
under the user manager, in no session scope; polkit may still map such a caller to the user's
graphical session, so on a desktop the difference can be small. On Linux the one-time
warning says so, and so does the warning for a loss while the gateway runs.

The user session half of that gate belongs to the user's login, not to the gateway process.
On a host without lingering, logind stops the per-user manager and removes `/run/user/<uid>`
and `user-<uid>.slice` when the last login session ends, while `XDG_RUNTIME_DIR` stays set in
the gateway's environment. So `_probe_cgroup_scope` requires the user manager's own socket,
`systemd/private` in `XDG_RUNTIME_DIR` or beside a session bus socket named `bus`, to accept a
non-blocking `connect()`; one beside that `bus` counts only when the bus answers too, since it is
`systemd-run`'s only way there. A session bus that answers with no manager behind it (a gateway under
its own `dbus-run-session` bus after the manager stopped) is unavailable, and so is a stale
socket file or a seccomp/LSM policy refusing the connect. Its cached answer is keyed on a
stat-only fingerprint of the runtime directory, those sockets and the controllers file,
re-checked at every spawn, with a 60-second TTL behind it for a manager that died without
removing its socket. A gateway that started inside
an SSH session therefore stops prepending `systemd-run` once the manager is gone, instead of
failing every spawn with `Failed to connect to bus`, and takes the same no-scope path a
gateway started after the logout takes; it bounds spawns again once the manager returns. Each
flip is logged, the loss as a SECURITY warning naming the remedy, `loginctl enable-linger
$USER`, which keeps the manager and the ceiling across logouts (it needs sudo on a managed
host such as a Cloud Desktop).

An install made before `service install` turned linger on gets that step once from
the gateway where polkit allows it (`service/linger_keep.py`), and never again. While the
manager's exit runs, and for a moment after it, no new scope can be made. A start that
died during scope admission while the manager was not up (read from
`systemctl --user is-system-running`, never from systemd-run's words) is retried once,
after the exit, through the same probe (`acp/user_manager_exit.py`). That retry starts
unscoped only when the probe already reports no manager. Shared Crew's hard-limit mode
(`dashboard.shared_crew.hard_limits`) fails closed instead: a refused start is not
retried, and the launch itself refuses any argv that came back without a scope
(`acp/launch.py`).

### macOS: a reaper, not a ceiling

macOS has containment of a different kind and strictly weaker guarantees, so the two must
not be confused for each other. What it has is the **orphan MCP reaper**
(`session_pid.kill_orphan_mcps`), which reclaims a launcher tree *after* it leaks. What it
does not have is any ceiling that stops one growing in the first place.

The reaper's fingerprint-less arm — the cmdlines a user's own shell could reproduce
(`npx @playwright/mcp`, `<launcher> mcp start-server <name>`) — demands positive identity
before it signals, and that identity is the process's exec-time `KIROCREW_SPAWNED` environ
entry. macOS reads it from `sysctl(CTL_KERN, KERN_PROCARGS2, pid)`
(`platform_compat.darwin_process_environ`), the record `ps -E` prints: same-uid only, no
entitlement, no elevated privilege, and a kernel copy fixed at exec, so it is evidence one
process cannot forge for another. The read is bounded at the kernel's `ARG_MAX` ceiling on
argv-plus-environment rather than the smaller bound the argv probe uses, because the
environment sits *after* argv in that one record — a launcher that appends to its own argv
on every generation would otherwise push its own environment out of the read and be refused
for want of identity. Windows has no comparable same-uid read and keeps failing closed.

Two residuals on macOS, both deliberate:

- The **descendant** walk under a reaped root stays a no-op there: it needs a per-pid parent
  edge and start identity from one atomic read (`_pid_parent_and_token`, `/proc`-only) and a
  NUL-separated argv (`_pid_cmdline`), and the `ps` fallback supplies neither. The root's
  `killpg` still reclaims everything sharing its process group; a member that `setsid`-ed
  away survives to a later sweep.
- The sweep's own floors (`_ORPHAN_MIN_AGE_SECONDS` 120s, `_ORPHAN_SWEEP_MAX_KILLS` 30) are
  sized for a leak, not a storm, and they are shared with every other sweep class.

**No bounded per-subtree process ceiling exists on macOS.** Checked, and why each candidate
is not one:

| Candidate | Why it is not a subtree ceiling |
|---|---|
| cgroup v2 `pids.max` | Linux-only; macOS has no cgroup equivalent at any version |
| `RLIMIT_NPROC` (`setrlimit`, `ulimit -u`) | Counted **per real UID**, not per spawn subtree, so a value low enough to bound one agent tree caps the operator's entire login session — and the Darwin kernel additionally clamps a non-root value to `kern.maxprocperuid` |
| `launchd` job `SoftResourceLimits`/`HardResourceLimits` → `NumberOfProcesses` | The same `RLIMIT_NPROC`, so the same per-UID problem; it also only reaches processes launchd itself started, and the gateway spawns its MCP servers directly |
| Seatbelt (`sandbox-exec`, `process-fork`) | The operation is deny-or-allow, not a counted budget: denying `fork` breaks every legitimate MCP server that spawns a child. Also a deprecated interface |
| Jetsam / `memorystatus_control` | Memory pressure, not process count, and per-process rather than per-subtree; the private interface needs an entitlement |
| `kqueue` `EVFILT_PROC` + `NOTE_TRACK` | Delivers fork events for a tracked subtree, so a supervisor could *count* — but enforcement would then be a userspace reaper racing a fork storm, which is the race this section exists to describe, not a ceiling. `NOTE_TRACK` can also fail to attach (`NOTE_TRACKERR`) |

So on macOS the honest position is: a fork storm is reclaimed after the fact, on the sweep's
cadence, and is not prevented. Operators who need prevention should run the gateway inside a
Linux VM or container where the cgroup scope applies.

**No memory ceiling exists on macOS either.** The memory candidates fail for the same
reasons: there is no cgroup `memory.max` and no Job object, macOS accepts `RLIMIT_AS`
without enforcing it (and it caps virtual memory, which Node/V8 overshoots by design), and
jetsam is per-process and entitlement-gated. So `resource_limits.max_memory_mb` has no
effect on the agent tree there, set or unset, and the `macOS memory (none)` row in the
mechanism table says what does stand in front of a runaway tree. macOS stays best-effort
with no memory ceiling by decision, recorded in
[`docs/decisions/2026-10-09-macos-has-no-agent-tree-memory-ceiling.md`](../decisions/2026-10-09-macos-has-no-agent-tree-memory-ceiling.md).

### Bus locators are part of the wrapper contract, and only the wrapper's

`systemd-run --user` reaches the user session bus via `XDG_RUNTIME_DIR` and
`DBUS_SESSION_BUS_ADDRESS`, so those must be present in the environment the spawn is created
with, not merely the gateway's. That environment is credential-scrubbed, and some callers
(`dashboard/source_providers/runner.py` builds it from a strict allowlist rather than
inheriting `os.environ`), so `sandboxed_spawn_argv` restores the two keys via
`cgroup_scope_bus_env()` after the scrub, gated on the same availability probe that decides
whether to wrap at all. Omitting them does not degrade to an unbounded spawn, it fails the
spawn outright: `systemd-run` exits 1 with `Failed to connect to bus: No medium found`
before exec'ing the wrapped command.

They must not survive into the sandboxed child, however. A live user-bus address inside the
sandbox can be used to ask the user systemd manager to start a unit that runs *outside* the
namespace. So the forward is paired with an `env -u XDG_RUNTIME_DIR -u
DBUS_SESSION_BUS_ADDRESS` shim placed inside the scope, immediately after `--`, which drops
exactly the keys this layer added; a value the caller supplied itself is left alone. `env`
`exec`s in place, so PID tracking, `killpg` and descendant scans are unaffected. It is
resolved from an absolute path, never a caller-influenced `PATH`, and when no `env` binary
exists the layer **fails closed**: the locators are not forwarded at all, so the wrapper
fails loudly rather than handing the child a reachable bus.

"Left alone" is load-bearing for the provider CLIs. A child with NO bus address is not
inert: `gh`, `glab` and `az` probe the keyring over D-Bus, and every client library involved
first looks for the user bus at its standard path and, failing that, autolaunches a private
`dbus-daemon` (which then activates `gnome-keyring-daemon`), leaking both per call. So every
allowlist-based provider-CLI environment builder applies `github_runner.apply_session_bus_address`, which
resolves that search once in the parent: `unix:path=<path>` for the first of
`$XDG_RUNTIME_DIR/bus` and `/run/user/<uid>/bus` that is a socket, else `INERT_SESSION_BUS_ADDRESS` (`disabled:`, a transport libdbus, godbus and GDBus
all reject without connecting or spawning). Because the caller set it, this layer neither
replaces it with the gateway's bus nor strips it inside the scope; and because it is never
empty, `cgroup_scope_bus_env` (which reads an empty value as unset) never forwards the real
locator in its place. The full rationale lives in `security.md` under the scoped user-bus
locator forward.

## Memory-aware cap for pytest-xdist `-n auto`

> **One macOS figure.** `platform_compat.macos_available_pages` is the one sum every macOS
> reader takes: `platform_compat.host_available_mib` (the test-worker budget, the browser
> check's floor, the session transfer intake and WhatsApp media) and the sub-agent figure
> `subagent._macos_vm_reclaimable_pages` (the spawn floor, the memory posture, the
> TaskRunner's memory-sized auto value and the auto cap's disabled-floor fallback). It is
> free + file-backed + purgeable pages, plus the anonymous active and inactive pages as far
> as swap can still take them (`platform_compat.macos_swap_headroom_bytes`: the free space
> in the swap files and on their volume). While swap can grow that is free + active +
> inactive, the kernel's own free figure (`kern.memorystatus_level`, what `memory_pressure`
> reports), measured within 2 points of it on a 128 GB M1 Ultra and a 24 GB M2. When the
> swap volume fills it falls to what can be reclaimed without swap, which the kernel's
> figure does not show ([rfc-host-memory-guard §4.6](../request-for-change/rfc-host-memory-guard.md#46-per-os)).

pytest-xdist resolves `-n auto` to the CPU count and never looks at memory, so on a
many-core host a full-suite run inside an agent turn spawns one worker per core at roughly
1 GB each — and two agent sessions doing it concurrently can exhaust an unswapped host
before either cgroup ceiling helps (the per-scope ceiling is per-spawn-tree, and the
slice's aggregate ceiling OOM-kills rather than throttles). xdist honors the
[`PYTEST_XDIST_AUTO_NUM_WORKERS`](https://pytest-xdist.readthedocs.io/en/stable/distribution.html)
environment variable when resolving `auto`, so the launch tail both agent spawn
boundaries share (`acp/launch.py`, for `acp/client.py` and `acp/runtime.py`) seeds it via
`resource_status.inject_xdist_auto_cap()`:
`min(cpus, floor(available_gb * 0.5 / per_worker_gb))`, floored at 1, where `per_worker_gb` is the assumed steady-state footprint of one worker (5 GB on Linux and Windows, 16 GB on macOS; `_DEFAULT_XDIST_PER_WORKER_GB` / `_MACOS_XDIST_PER_WORKER_GB`, constants rather than config keys) and `cpus` is the agent child's CPU allowance (`cpu_affinity.affinity_cpu_count()` capped by the cgroup v2 `cpu.max` quota on the cgroup namespace root, the limit a container sets, through `session_start_sizing.quota_capped_cpus`; a quota on the gateway's own unit, the agents slice or an agent scope is not counted; 1 when unknown), computed from the same
cgroup-clamped memory probe the advisory `resource_status` tool uses. Half of the
*currently available* memory, so two sessions sizing themselves at the same instant cannot
jointly commit more than what was free. This shapes **only** `auto`/`logical` resolution:
explicit `-n N`, non-xdist runs, and venvs without xdist installed are untouched, and a
value already present in the environment is never overridden. Configured via
`resource_limits.xdist_auto_cap`: `-1` (default) auto-computes, `0` disables the injection
entirely, `N > 0` pins a fixed worker cap.
With the runtime fabric on, where `limits_off.HOST_MEMORY` is lifted for the child's own
backend, the automatic cap (`-1`) is lifted and nothing is injected: xdist's own `auto`
resolution and the scope's `MemoryMax` bound the run. A stored `N > 0` is still injected
and `0` still injects nothing, and a value already in the environment is still kept.

In **this repo's own** test suite the variable is read by the worker budget in the
rootdir `conftest.py` rather than by xdist, and it is honoured as a **ceiling** —
tightened further by that budget's own memory readings, never loosened. The hook is
`firstresult`, and a conftest implementation outranks a plugin one, so this hook runs
*instead of* xdist's default; reading the variable there is what stops an injected cap
being silently discarded. An agent-spawned run therefore gets the tighter of the two
budgets. Anywhere else — a venv that merely has xdist installed — xdist reads it
itself and the injection works as described above.

## Known gaps

1. **`agent.subagent_timeout_secs` is not settable from the dashboard.** A positive
   value is raised to a floor at load, but the config PUT allowlist still covers only
   the turn limit and the concurrency caps, so setting a subagent deadline needs the
   CLI or a `config.json` edit. With the default `0` a run has no clock bound; the
   bounds on it are its parent, the person (the stalled badge and Stop) and
   `agent.subagent_max_credits`. A dashboard parent is told when the run stalls or
   runs long (health notices, see the subagent spec); a cron, channel or sub-agent
   parent gets no notice, so a wedged run that spends nothing under one of those is
   ended only by a person.

2. **`cleanup_orphaned_sessions` only runs at startup and shutdown.** Between those, the
   cleanup tick's `_sweep_periodic_pids` (`_periodic_pid_sweep` in `session_pid.py`) covers a
   session whose process dies mid-run without triggering `AcpProcessDied` (an OOM kill, for
   instance): it prunes a dead PID from `kiro_session_pids.txt`, and kills a live PID this
   gateway tracked that is absent from the active set after a second-phase re-check.
   `_cleanup_orphaned_mcp_servers` handles MCP children separately. What waits for the next
   gateway start is an entry the periodic pass skips: one recorded by another gateway, or an
   untagged one with no gateway PID.

3. **cgroup enforcement depends on cgroup v2 delegation being present.** Where it is
   missing (older Linux, no systemd user session, macOS), neither the per-scope ceilings
   nor the aggregate slice throttle and hard cap apply. The load-time config clamp bounds process
   *counts* (subagent count, turn budget, pool size), not memory or CPU. The slice's
   runtime property is dropped when the user manager restarts (logout/reboot); the
   resource-pressure sampler detects the vanished ceiling on its next tick and
   re-applies it, so the unprotected window is at most one sample interval. A gateway
   that started while the user was logged out never applied it, so the sampler has
   nothing to restore; the first agent spawn after the login applies it instead (once
   per login session). `MemoryHigh` follows the login session the same way: the first
   spawn after a re-login re-applies it, and a failed apply disarms it only until the
   next login session.

4. **The xdist auto-cap is snapshotted at session spawn, not at test-run time.** Agent
   sessions are long-lived: a session spawned while memory was ample carries its generous
   `PYTEST_XDIST_AUTO_NUM_WORKERS` for its whole lifetime, so a suite launched hours later
   under pressure still gets the stale cap — and conversely, a session spawned under
   transient pressure stays throttled after the pressure clears. The "two sessions cannot
   jointly over-commit" property holds at *spawn* instant only. Refreshing the value at
   command-execution time (a pre-tool-use boundary rather than process birth) is the
   planned follow-up.

5. **With the runtime fabric on, a gateway lifts the slice soft ceiling an off gateway of
   the same user wrote (Linux).** A pod does not: it writes main's line there, switch or not. `kirocrew-agents.slice` is one per user. A gateway whose
   own answer lifts `MemoryHigh` puts `infinity` back on each pressure-sampler tick where
   the slice reads it finite (`sandbox_slice_fabric.restore_own_slice_pair`), and a
   gateway with the fabric off writes its line only once per process per login session,
   so it never takes the line back while the other runs
   (`test_e_two_gateways_do_not_take_turns`). A clean stop gives main's pair back
   (`sandbox_slice_fabric.give_back_main_pair`): `MemoryHigh`, and on a
   host under 15 GiB `MemoryMax`, each only where the unit still reads what this gateway
   wrote. So while a gateway with the switch on runs beside an everyday gateway with it
   off, the off one has no aggregate soft ceiling; the slice's hard `MemoryMax` stays at
   main's value or lower. A killed gateway gives nothing back, and the slice keeps
   `MemoryHigh=infinity` until a process with the fabric off applies its line again (the
   first agent spawn of its next start, or of a new login session). A slice of each
   gateway's own would end both, and with them the one hard limit over all agents.

## Interaction notes

- **The reaper's `reaped` flag prevents double cleanup.** When the reaper force-kills a
  subagent it sets `info.reaped = True`. `_run()`'s `CancelledError` handler and `finally`
  block check the flag and skip their own cleanup (release, reset, decrement, announce) to
  avoid double side effects. The cron reaper uses the same pattern: it sets the `reaped`
  flag on the claim of the run it reaped (`_RunClaim.reaped`, `cron_service/claims.py`), and
  `_run_job_isolated` reads the flag off its own claim, so it does not merge a stale result
  after the reaper has already updated job state.

- **`asyncio.shield` in the task runner protects cleanup from cancellation.** When a task run
  is cancelled, `_cleanup_run_sessions` is wrapped in `asyncio.shield()` so session resets
  complete even if the parent task is cancelled, which is what prevents orphaned processes.

- **The circuit breaker and context compaction are complementary.** The circuit breaker
  handles repeated failures (a broken session), while compaction handles context-window
  exhaustion (a healthy session that has been running a long time). Both trigger a session
  reset, for different reasons.

- **Idle expiry and `_cleanup_orphaned_mcp_servers` run on the same loop.** `_cleanup_loop`
  in `session_parts/sweeps.py` runs every ~5 min (timeout/6, between 60s and 300s) and performs both idle session
  expiry and orphaned MCP server cleanup in the same iteration.

- **The ACP read timeout is what enables cooperative cancellation.** The 20s `_READ_TIMEOUT`
  on each `readline()` in the prompt loop ensures `CancelledError` can be delivered at every
  yield point, which is what makes the reaper's `task.cancel()` effective.

- **The periodic sweep's active set unions live shared-runtime PIDs.** Every `AcpRuntime`
  records its PID at spawn, so the orphan sweep would SIGKILL any tracked PID missing from
  the active set (surfacing as `process exited (rc=-9 (signal SIGKILL))` mid-chat on POSIX). Two runtime kinds live
  outside `self._sessions` and are invisible to `_collect_active_pids`: companion subagent
  runtimes (`_subagent_runtimes`, alive for the parent's whole lifetime) and the background
  `kirocrew-lite` runtime (`_bg_runtime`). The sweep unions
  `SessionManager._companion_runtime_pids()` into the active set in both the
  candidate-collection and the phase-2 re-check passes, so live shared runtimes are never
  swept. Only alive runtimes contribute, because a dead entry SHOULD be reaped.

- **Long-lived pool sessions are shielded from the sweep by an explicit PID registration.**
  Pool workers are long-lived agent sessions the sweep cannot see via
  `_collect_active_pids`, so without a shield it would SIGKILL a *busy* worker mid-task.
  Three shields, one mechanism (`register_protected_pid` / `unregister_protected_pid` in
  `session_pid_tracking.py`): the shared `WorkerPool` engine (`acp/worker_pool.py`) registers each
  worker's PID as part of the worker lifecycle and re-syncs it on every `reset()` (which
  respawns under a new PID), so any pool built on it (`workflows/agent_pool.py`) is
  protected by construction; the knowledge `LLMPool` worker (`AcpWorker`,
  `knowledge/llm_pool.py`) registers inline because it does not ride that engine; and
  `AcpRuntime` (`acp/runtime_spawn_launch.py`) registers at spawn.

- **Browser-triggerable filesystem work runs on an isolated pool.** Dashboard list
  endpoints (`/api/agents/installed`, `/api/prompts`, plus the themes, steering and prompt
  readers) do `os.walk`-style filesystem discovery on the dedicated `discovery_executor` pool
  (`executors.py`), kept separate from the reaper-critical `maintenance_executor` so a burst
  of concurrent user-triggered scans can never starve the orphan sweeps. The whole skill list
  build behind `GET /api/skills` runs on its own `mc-skilllist` pool, as wide as the discovery
  pool (`skill_list_pool.skill_list_executor`), and the project key check before it on another
  (`mc-skillkey`), so a reader never waits behind a build to join one. Both pools are built
  off the event loop before first use, and an unsupported platform answers the project check
  without touching the folder. On a GIL-busy gateway one build can run for
  minutes, and four would hold every discovery worker the agent catalog needs
  (`test/scale_budget/test_skill_list_budget.py`). The prompt WRITE handlers (`POST /api/prompts`,
  `PUT`/`DELETE /api/prompts/{name}`) use the discovery pool for the same reason: directory
  resolution, the link check, and the write itself all touch the filesystem, and on a
  network-mounted home that is a multi-second stall the event loop must not take.
  Quick dashboard reads stay off `subprocess_executor` too, because process-tree walks can
  hold all of its workers past their callers' timeouts: the folder routes' archived-session
  scan, the folder suggestion's directory match and sample titles, the artifact folder
  list, and the terminal's cwd and title probes and selection redaction all run on
  `discovery_executor` (`test/test_dashboard_reads_off_subprocess_pool.py`).
  The top bar's `GET /api/system` poll is off both pools, on its own one-worker
  `mc-sysmetrics` pool (`executors.system_metrics_executor`): a busy host can hold every
  worker of either one for longer than a proxy in front of the dashboard waits, and the
  route's lock already runs one collection at a time (`test/test_system_metrics_pool.py`).
  `resource_status`'s own-memory route, `GET /api/spawn/session-memory`, runs its caller
  check and host sample off both pools for the same reason, on its own two-worker `mc-memscope` pool
  (`dashboard.memory_scope_pool.memory_scope_executor`): its caller waits 8 s
  (`test/test_session_memory_scope.py::TestBusyHost`).
  Session listing and the hourly scratch sweeps are off the default executor too
  (`background_pools.py`, [#63756](https://github.com/kirodotdev/KiroCrew/issues/63756)).
  The async callers of `list_sessions_indexed` (the sessions route, the Shared Crew catalog,
  the channel resume picker and folder backfill, Webex `/sessions`) await
  `history_listing_async.list_sessions_indexed`: one listing per log runs at a time on the
  two-worker `mc-chatlist` pool (`chat_list_pool`), a caller that arrives meanwhile joins the next one and every
  caller gets its own row copies, so a burst on a cold index holds one pool worker where it
  held one default worker per caller, all parked on the index lock. The hourly wake's sweeps
  run one after another on the one-worker `mc-sweep` pool, and the single-tree reclaim of a
  runtime kill on the one-worker `mc-reclaim` pool so it never waits behind that sweep. A
  consolidation pass's semantic snapshot reads on `mc-membg`. This does not cover the
  telemetry page's own reads (`telemetry._cost_block`, the folder-spend listing), which still
  run on the default executor (`test/test_background_pools.py`).
  The artifact routes' store calls (`artifacts_parts/route_plumbing._run_off_loop`, which
  runs their reads, writes and listings, and its folder-reference resolver) run on their
  own four-worker `mc-artifacts` pool (`artifact_store_pool.artifact_store_executor`), and
  the peer checks internal calls over the dashboard or agent Unix socket take (the
  dashboard socket's tenancy walk and session-token check in `token_auth_callers`, for a
  call that declares `X-Session-Key`; the agent socket's capability and session-token
  checks in `agent_ipc`) run on the four-worker `mc-peerid` pool
  (`internal_caller_pool.peer_identity_executor`): queued on `subprocess_executor`, an
  `/api/session-keepalive` ping or an `/api/artifacts/{slug}` read would wait behind spawns
  and teardowns for minutes (`test/test_dashboard_reads_off_subprocess_pool.py`,
  `test/test_dashboard_peer_auth.py`).
  The Subagents panel's reconnect replay (the crew-log fold, or the run-folder scan with
  the log off) stays off both the default executor and `discovery_executor`, on its own
  two-worker `mc-replay` pool (`subagent_replay_scope.replay_executor`): every tab starts
  one on each connect, so a reconnect burst would otherwise hold the workers every
  `asyncio.to_thread` caller or every chat turn needs (`test/test_subagent_replay_scope.py`).
  The reads of the commands an engine runs (`acp.tool_commands`) run on their own two-worker
  `mc-toolcmds` pool (`tool_commands.read_pool`), because a command no read has recorded by
  the time its engine dies runs on: behind the clean-up of other dead engines on
  `subprocess_executor` a read waits for seconds, and behind a sweep on `maintenance_executor`
  for minutes (`test/test_acp_tool_commands_table.py`).
  An app's `ctx.pods` calls (`apps.pods_sdk`) run their exchange on the four-worker
  `mc-pods` pool, so a long lock wait never holds the gateway's shared pool
  (`test/test_app_pods_sdk.py`).
