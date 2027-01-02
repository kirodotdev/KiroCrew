---
title: Host memory guard — the gateway stops the heaviest non-gateway tree at critical memory, and the conductor keeps the host healthy
summary: "Accepted when #39188 merged on 2026-11-18. PR A (fast layer: `pressure_reclaim` in `session_memory_guard.py`, `apply_guard_report` in `work_ledger_writes.py`) shipped in [#39270](https://github.com/kirodotdev/KiroCrew/pull/39270) with the follow-up [#39755](https://github.com/kirodotdev/KiroCrew/pull/39755); PR B (per-worker view, posture-change wake, host-health rule) shipped in [#39289](https://github.com/kirodotdev/KiroCrew/pull/39289); the `psi-cgroup` trigger for a memory cgroup out of view shipped in [#40991](https://github.com/kirodotdev/KiroCrew/pull/40991). Re-audited 2026-11-22 against `229e86afa1`."
status: implemented
author: zejiangg (drafted with an agent session)
created: 2026-11-18
last-audited: 2026-12-09
audited-at: 229e86afa1
doc-pr: 39188
implementation-prs: [39270, 39289, 39755, 40991]
tracking-issues: [22681]
supersedes: []
superseded-by: []
---

# RFC: Host memory guard

Status: implemented. #39188 was approved and merged 2026-11-18 20:57Z; the
repository owner approved the design as proposed in the conductor chat on
2026-11-18. PR A (fast layer, `pressure_reclaim` in `session_memory_guard.py`,
`apply_guard_report` in `work_ledger_writes.py`) shipped in #39270 with the
follow-up #39755; PR B (per-worker view, posture-change wake, host-health rule)
shipped in #39289. Every code
reference below was read at `6bd6d5b3ce` (origin/main, 2026-11-18T18:04Z),
except §2.3, §4.1 point 4, the `fall` and shared-runtime parts of §4.2, the
kernel kills in §4.4 and §4.7, read at `e894e08989` (origin/main, 2026-12-09),
and §2.4 and tier 3 in §4.2, read at `3e1f710eff` (origin/main, 2026-12-10),
and the pool in §4.1 point 3, read at `334954e14c` (origin/main, 2026-12-15) with
the change that adds `guard_executor`. Code paths without a leading directory are under `src/kiro_crew/`. Code is cited
by symbol and file, as `scripts/docs_lint.py` requires; each was checked by grep
at that commit.

This document goes RFC-first, as its own pull request, because it changes a
recorded decision: the 2026-11-14 narrowing of
[`rfc-work-ledger-resource-pressure.md`](rfc-work-ledger-resource-pressure.md),
which [#37164](https://github.com/kirodotdev/KiroCrew/pull/37164) (`05aab93d27`,
merged 2026-11-15) implemented. It also extends what Crew may kill by default,
and the First Principles lane reads that decision from the base branch.

## 0. The owner's decision

The repository owner, 2026-11-18, in the conductor chat that dispatched this
document:

> When host memory is critical, Crew must free memory by stopping internal
> non-gateway process trees, heavy tests first, never the gateway; each stop
> leaves a log line and a message in the owning chat, and the conductor that
> dispatched that chat must be told.

The owner widened it the same day (~18:40Z): the conductor must actively manage
memory **and disk**, not only read `resource_status` to size a dispatch wave. It
reads resources on every patrol turn, sees memory and disk per child chat it
dispatched, and is woken when the host posture changes. The owner then narrowed
the conductor half (~18:45Z): resource management is not only for coding work
(a conductor may run research, documents, data, browser or eval work), so the
conductor guidance is **high-level and task-agnostic**: a goal, the facts it
gets, a few hard bounds, and the method left to the model. Concrete actions
appear only as labelled examples.

The owner is asked to restate this decision on the pull request, so it is on
record outside a private chat.

### What this changes in the 2026-11-14 ruling

The 2026-11-14 ruling ("开精简 PR，只留 critical 拒绝", quoted in full in
`rfc-work-ledger-resource-pressure.md`) kept only the critical `create`
refusal: `_refuse_if_host_critical` (`src/kiro_crew/work_ledger_writes.py`,
called from `_create_item`), code `host_memory_critical`
(`src/kiro_crew/work_ledger_records.py`). #37164 removed the
`host_pressure` record, the notifier's `pressure_sink` and level-change wake,
the pressure wake in `conductor_wake` and `WorkLedgerProbe`, and the conductor's
`host_pressure` prompt rule.

This RFC changes exactly two things in that ruling, one per layer:

| Layer | Change | Not changed |
|---|---|---|
| Fast (gateway guard) | **One event on the bound work item** when the guard stops one of that item's worker's trees (§4.4). | No `host_pressure` record. No new wake channel: the event is a `report`, which already wakes the conductor. |
| Slow (conductor) | **A conductor wake when the host posture changes** (memory or disk: ample, tight, critical), carrying the reading (§5.2). A short task-agnostic conductor rule (§5.4), and a per-child view in `resource_status` (§5.3). | No `host_pressure` record file. The `create` refusal stays as it is. The conductor is not told to pause by rule; pausing is one example among others. |

The slow layer reverses more of #37164 than the fast layer does: it brings back
a posture-change wake, which #37164 deleted. That is the owner's 2026-11-18
decision, quoted above.

## 1. Summary

Two layers, each acting at its own speed.

- **Fast layer, in the gateway.** When `ResourcePressureNotifier` reads
  `critical`, the cleanup watchdog runs a *pressure reclaim pass*: it picks the
  largest test-runner sub-tree under any Crew session host (else the largest
  other tool sub-tree above 512 MB), sends it SIGTERM, then SIGKILL after 5 s,
  one tree per pass, and re-reads memory before the next. It never touches the
  gateway, a session host process, an MCP server, or anything outside Crew's
  session trees. Each stop writes one log line, one notice in the owning chat,
  and, when that chat is a bound worker, one `report` event on its work item,
  which wakes the conductor. A tree is stopped on Linux only: macOS logs and
  notifies, and Windows stops one background job instead; a Mac whose swap cannot
  grow has its own stop, outside this pass (§4.6).
- **Slow layer, in the conductor.** The conductor reads `resource_status` at
  the start of every patrol turn. `resource_status` gains a block with each of
  its own workers' memory and the free space of the volumes they use. The
  gateway wakes the conductor once per posture change. A few lines in the
  conductor prompt state the goal (keep the host healthy so the gateway and
  every worker survive), the facts, and the hard bounds; the model picks the
  method.
- [#22683](https://github.com/kirodotdev/KiroCrew/pull/22683)
  (`oom_score_adj` 1000 on session hosts with no cgroup scope) stays as the
  kernel's last-resort layer below both.

## 2. Motivation

### 2.1 What ended the gateway on the dev host

Read from `~/.kiro/crew/gateway.log*`, `~/.kiro/crew/logs/gateway-boots/`,
`~/.kiro/crew/logs/crash-dumps/`, `last -x` and `journalctl --list-boots` on the
owner's host (alinux, kernel 5.10, 61 GB RAM, **no swap**, **cgroup v1**, PSI
present at `/proc/pressure/memory`). The kernel log is not readable as the
user, so no OOM-kill line could be checked.

| Gateway PID | Started | End |
|---|---|---|
| 9276 | loop-stall dump 2026-11-14T17:35:10Z, no `.clean` | journal silent after 19:25:32; host reboot 22:35 |
| 24035 | 2026-11-15 02:01:10, loop-stall dump 02:01:18Z, no `.clean` | journal silent after 02:01:30; host back 02:36:28 |
| 30571, 31864, 4995 | — | graceful shutdowns |

Both abrupt ends are **whole-host deaths** during heavy test runs, not the
kernel OOM killer picking the gateway: a swapless host with no cgroup ceiling
stops logging for ~35 minutes, then reboots. That is page-cache thrash, the case
`_doctor_memory_pressure` warns about
(`src/kiro_crew/doctor_checks/resources.py`). It is not proven without the
kernel log, but nothing points at a gateway-only kill. An `oom_score_adj` bias
only helps once the kernel OOM killer fires, and on this host it fired late or
never.

### 2.2 What main has, and why none of it stops a running test

| Guard | Where | What it does | Stops a running test tree? | Tells chat / conductor? |
|---|---|---|---|---|
| Spawn memory floor | `_spawn_memory_floor_and_cost`, `src/kiro_crew/subagent_parts/start_pricing.py` | refuses or queues new sub-agent starts | No | caller only |
| Work-ledger create refusal | `_refuse_if_host_critical`, `work_ledger_writes.py` | 409 `host_memory_critical` on new items | No | conductor sees the 409 |
| `ResourcePressureNotifier` | `src/kiro_crew/notifications/resource_pressure.py`; `observe`; `SAMPLE_INTERVAL_SECS = 30.0`; channel `system.resources` | tight / critical / recovery toasts | No | a human toast only |
| Cleanup watchdog RSS ceiling | `_rss_threshold_check`, `src/kiro_crew/session_cleanup.py`; default `DEFAULT_WATCHDOG_RSS_MAX_MB = 4096` (`config/sections_defaults.py`), key `session.watchdog_rss_max_mb` (`config/sections_session.py`) | recycles an **idle** session over a fixed per-tree ceiling (`reset(..., skip_if_busy=True)`) | No: a session running pytest is busy and is only reported (`report_busy_sessions`, `session_cleanup.py` → `session_cleanup_leftovers.py`) | chat notice (`on_leftover_memory`, `dashboard/state_parts/session_events.py`); conductor no |
| Mid-turn leftover end | `session.watchdog_end_leftovers_mid_turn` (`config/sections_session.py`), off by default; Linux only (`can_end_leftovers`) | ends processes that left the runtime's tree, when the session is over its ceiling | Only detached leftovers, only when opted in | chat notice |
| Tool OOM bias | `_bias_child_oom_score`, `src/kiro_crew/security/helpers.py` (called from the preexec `_set_limits`); `--oom-bias` added at `sandbox_rlimit.py`; `_bias_oom_score` in `_spawn_exec_shim.py` and `_process_group_supervisor.py` | `oom_score_adj = 1000` on tool children | Only if the kernel OOM killer fires | No |
| cgroup scope / agents slice | `acp/launch.py`; `sandbox_cgroup.py` (`_CGROUP_MEMORY_FRACTION`: `memory.max` = 65% RAM per scope; `_CGROUP_DEFAULT_SCOPE_MEMORY_HIGH_PCT`: `memory.high` 99%) | throttles, then the kernel OOM-kills inside one scope | Yes, by the kernel, inside the scope | slice OOM is read back into the notifier; **unavailable on cgroup v1** |

The gaps: nothing is pressure-driven and acts on a busy session; the notifier
samples every 30 s, too slow on a thrashing host; nothing tells the owning chat
*and* the conductor that work was stopped; and the conductor sees only its own
session's memory.

### 2.3 What ended the gateway on 2026-12-09

Read from `dmesg -T`, `~/.kiro/crew/gateway.log.prev` and
`~/.kiro/crew/logs/crash-dumps/loopstall-20261209T083047Z.txt` on a 184 GB host
with no swap and no cgroup scope (the systemd user bus was not running).

| Time (UTC) | Event |
|---|---|
| 07:24, 07:41, 08:34 | the kernel OOM killer ends a `kas-rs` tool process at 144-155 GB anon RSS |
| 11:02:34 | last gateway log line |
| 11:03:17 | the kernel OOM killer ends `kas-rs` (pid 15550) at 152 GB anon RSS, `oom_score_adj` 1000 |
| 11:04:11 | the loop watchdog's alarm fires, 64 s after it was due; the gateway exits |

Three gaps, each read in the code at `e894e08989`:

1. **The guard never ran.** The notifier samples every 30 s while the host
   reads ample, and the guard's thresholds are fixed at 4 and 2 GB. A tool that
   takes 150 GB at several GB/s crosses from ample to exhausted between two
   samples, so no sample ever read tight or critical. The log has no
   `Memory guard:` line in that run.
2. **The watchdog ended a paused gateway.** The configured budget was 25 s,
   below `stall_after` (30 s), so the exact alarm applied (the desktop rule in
   `loop_watchdog.py`). The host stopped running user processes for about 90 s
   while it reclaimed; the alarm expired during that pause and fired on resume,
   before any thread could look. The next boot itself reported "a host-wide
   pause, not a gateway stall".
3. **Nobody was told.** A kernel kill is not a guard stop, so neither the chat
   that ran `kas-rs` nor its conductor learned why the command died.

### 2.4 What the guard missed on 2026-12-10

Read from `dmesg -T` and `~/.kiro/crew/gateway.log.prev` on the same host. A
test drove 32 parallel searches through a TS KAS engine. Each search ran
ripgrep (`rg`), and each `rg` grew to 6-12 GB. Between 07:16 and 07:21 the
kernel OOM killer ended about 15 `rg` processes and nothing else; the gateway
log has no `Memory guard:` line, and the gateway exited on its loop watchdog.

The guard had no tree to pick, read in the code at `3e1f710eff`:

1. **An engine's own `rg` roots no tree.** KAS's `grep_search` runs `rg`
   straight from the engine process, with no shell, so it is neither a tier-1
   test runner nor a tier-2 shell.
2. **A one-command tool call roots no tree.** A shell runs its last simple
   command in its own process (`zsh -c 'python direct.py'` becomes `python`),
   so the root of most tool calls is the command, not a shell, and tier 2
   misses it.

Tier 3 (§4.2) covers both.

## 3. Goals and non-goals

Goals:

1. At critical host memory, free memory by stopping Crew's own heaviest
   non-gateway tree, tests first, before a swapless host thrashes.
2. Never stop the gateway, a session host, an MCP server, or any process
   outside Crew's session trees.
3. Every stop is visible: a log line, a chat notice in the owning chat, and an
   event on the bound work item that wakes the conductor.
4. The conductor sees the host's memory and disk and its own workers' share,
   on every patrol turn and on a posture change, and keeps the host healthy by
   whatever method fits the work.

Non-goals are in §9.

## 4. Fast layer: the gateway guard

### 4.1 Trigger

**Decision: reuse `ResourcePressureNotifier`'s posture.** One small sampler
thread was added later (point 4): it only reads free memory and asks the
notifier for an early sample, so there is still one posture. The notifier already runs on the event-loop heartbeat
(`dashboard/server_runtime/heartbeat.py`, every 5 s), already runs its probe
off the loop (`asyncio.to_thread` with a timeout below the heartbeat), and
already classifies `critical` as `MemAvailable` (or the cgroup-clamped reading)
at or below `agent.resource_critical_gb`, default 2 GB
(`_DEFAULT_CRITICAL_GB` and `_classify` in `resource_status.py`).

Three changes make it act before a swapless host thrashes:

1. **Sample faster while tight or critical.** The 30 s gate
   (`SAMPLE_INTERVAL_SECS`) drops to the heartbeat's 5 s while the last posture
   was `tight` or `critical`, and returns to 30 s on `ample`. Reason: the probe
   is a few `/proc` and `/sys` reads; at 30 s a host can go from tight to
   livelock between two samples. 5 s is the heartbeat's own floor, so this adds
   no timer.
2. **Read PSI as a second trigger on Linux.** While the posture is `tight`, a
   `/proc/pressure/memory` `full avg10` of 10 or more counts as critical for the
   guard only (not for toasts, the spawn gate or the 409). Reason: on a swapless
   host, reclaim stalls (the start of thrash) can begin while `MemAvailable`
   still reads above 2 GB, because `MemAvailable` counts page cache the kernel
   is already fighting to keep. Requiring `tight` as well keeps an IO-only PSI
   spike on an ample host from stopping anything. Main has no PSI reader today
   (`git grep 'pressure/memory'` finds nothing in `src/`); the reader is about
   15 lines in `platform_compat_metrics.py` beside `_linux_available_mib`, returns `None` when the file is missing (older kernels, macOS,
   Windows), and fails open.

   One exception reads the free figure as no evidence: a container whose memory
   cgroup is out of view. The topmost cgroup the gateway can see is a child
   cgroup (it has `cgroup.events`) whose `cgroup.controllers` has no `memory`,
   no cgroup v1 memory hierarchy is in view, and the kernel was not booted with
   the memory controller off (`cgroup_disable=memory`, or a `memory` row in
   `/proc/cgroups` with `enabled` 0; from Linux 6.12 a kernel built without
   `CONFIG_MEMCG_V1` lists no `memory` row, so a missing row is no evidence).
   The kernel then charges the container's memory to an ancestor above the
   mount, so the free figure is the host's `MemAvailable` and the container's
   limit is never read; no file in view shows whether that ancestor sets one.
   An ample host reading reports posture `unknown`; tight and critical host
   readings keep those postures. The resource and spawn-floor lines name the
   unreadable limit while admission keeps using the host figure. There, the stall
   of Crew's own tasks is the evidence: a host figure that classifies as `tight`
   or `ample` counts as the `psi-cgroup` trigger when that visible cgroup's own
   `memory.pressure` shows every task in it stalled 10% or more of the time
   since the last sample, the growth of its `full` `total=` counter over the
   time between two samples. That file counts the stalls of
   the tasks in view and of no task outside it, so a neighbour's stall on a
   shared host stops nothing here. A share, not `avg10`: `avg10` takes about
   13 s to fall below 10 after a 37.5% stall ends, so the samples at 5 s and
   10 s would each stop another tree (§4.3). On a `tight` reading the host's
   PSI keeps its own `psi` trigger and is judged first. Sampling stays at 5 s
   while the memory cgroup is out of view: the free figure does not show the
   hidden limit, and at 30 s a stall can reach livelock between two samples.
   A `critical` reading reads no stall: it hands off on its own trigger.
3. **Act through a callback, off the event loop.** `observe` calls one
   in-process callback with the sample when the guard trigger holds. The
   callback schedules a single-flight `pressure_reclaim()` on the cleanup
   watchdog; it does not wait for the watchdog's own tick, which can be up to
   300 s (`MAX_TICK_INTERVAL_SECS`, `session_cleanup.py`). Every `/proc`
   walk and every signal runs on a one-worker pool of its own
   (`guard_executor`, `executors.py`), not on the maintenance executor, where
   the cleanup jobs can hold every worker for minutes. This callback is
   not the `pressure_sink` #37164 removed: it writes no record and wakes nobody.

4. **Watch free memory once a second, off the loop** (§2.3). A daemon
   thread, `MemoryFallWatch` in `notifications/memory_fall_watch.py`, reads
   `MemAvailable` every second on Linux and hands the notifier one of two
   signals on the loop (`on_fall_signal`):
   - `sample`, when free memory crosses below `agent.resource_pressure_gb`: the
     next sample runs now, not up to 30 s later;
   - `fall`, when free memory fell at least 0.5 GB/s over the last 5 s
     (`FALL_MIN_GB_PER_SEC`, `FALL_WINDOW_SECS`) and, at that rate, reaches
     `agent.resource_critical_gb` within 12 s (`FALL_HORIZON_SECS`). The rate
     is the faster of the 5 s average and the last 2 s (`RECENT_SECS`), so a
     fall that starts after a flat spell is not averaged down; the last 2 s
     count only when the 5 s window itself falls 0.5 GB/s, so a build that
     takes back what one compiler batch just gave up is no fall. The next sample
     hands the guard the trigger `fall` with the rate, whatever the posture
     reads; `critical` wins over it. At most one `fall` per 5 s
     (`SIGNAL_COOLDOWN_SECS`): the guard pass is single-flight, so the signals
     during a pass are dropped. A pass that stopped nothing because its confirms
     found the fall slowed re-arms the watch (`rearm`), so a fall that resumes
     signals at its next reading; a shorter cool-down would let every reading
     force a sample and, at `critical`, a stop.
   The window keeps a short burst (a linker, an unpack) from reading as a rate.
   12 s is what the guard needs from a signal to a freed host (up to 3 s before
   the loop runs the pass, 2 s of scans around the 1 s re-measure, the 5 s
   SIGTERM grace) plus 2 s. The horizon is in seconds while a host's room is in
   GB, so a wider one made a 123 GB host stop a parallel build that took tens
   of GB in a few seconds and levelled off with more than 40 GB free (#63422).
   Replays at 0 and 3 s of added delay: 15 s already stops such a build, 12 s
   stops none, and a 5 GB/s runaway on 123 GB still ends with 15 GB free with
   SIGKILL after the full grace (45 GB at 30 s). What it gives up, in that
   worst case of 3 s delay and a tree that ignores SIGTERM: a 0 to 8 GB/s ramp
   on that host ends 2 GB free, under critical (18 GB at 30 s); a runaway that
   pauses 2 s exactly at the guard's re-check runs the host out (the 1 s pause
   ends 20 GB free; with SIGTERM obeyed the 2 s pause ends 15 GB free); slow
   runaways are stopped later, so 0.6 GB/s on 123 GB ends 6.8 GB free instead
   of 17.6, and 1 GB/s on 32 GB ends 4 GB instead of 14 (9 instead of 19 with
   SIGTERM obeyed). Two fast runaways on 16 and 32 GB hosts (3 and 4 GB/s) run
   out at either horizon: the 5 s window fills too late.
   The notifier starts the thread on its first sample once the guard is wired,
   and only in the gateway (`fall_watch=True` from `DashboardState`). A
   replay of the §2.3 shape (60 GB free, 5 GB/s from t=20 s, heartbeat every
   5 s) asks the guard nothing before the host runs out at t=32 s on
   `e894e08989`, and asks it for `fall` at t=22 s with 50 GB free with this
   watch.

The off switch is the existing one: `agent.resource_critical_gb = 0` disables
the critical posture at the source (`_classify`). The guard reads the same
threshold, so with it at `0` the guard is off on **every** trigger: the
critical posture never occurs, and the PSI triggers in point 2 are skipped too
(they only stand in for critical, so they are armed only while
`critical_gb > 0`). No new config key.

### 4.2 Victim choice

**Population.** Every live session runtime pid in the session manager's map,
the same map `_rss_threshold_check` reads, **without** its skip of persistent
and channel sessions: that skip protects a session from being *recycled*, and
this pass never recycles a session. A runtime that only sub-agents hold is read too:
the process of a chat whose session was recycled while its sub-agent worked, or a
companion. The map does not name it, so it comes from the list the job relief reads
(`session_memory_guard_hold.session_engines`), and its trees are told to the chat each
sub-agent with a live claim on it was started from (`SessionManager.memory_guard_chat`).
One that nobody claims is not read. For each runtime: its descendants
(`_iter_descendant_pids`, `acp/runtime_process_tree.py`) plus its detached
leftovers: those that keep the runtime's session id (`find_session_leftovers`,
`session_pid_rss.py`) and, on Linux, every process in the runtime's own
cgroup scope (`kirocrew-rt-*.scope`, or a client's `kirocrew-cl-*.scope`, and
the cgroups below it) that its tree does not reach (`_scope_leftovers`,
`session_memory_guard.py`). The second set is the one that holds for kiro-cli:
its shell tool runs each command as a session of its own, so a job the command
left running keeps that session's id, not the runtime's, but stays in the
scope. The scope is read twice with start identities, as the session listing
is, and nothing outside the runtime's own scope is added. A scope the gateway
itself is in is not a runtime's own: a gateway started from an agent's shell
sits in that agent's scope, and a runtime it spawns with no scope of its own
inherits it, so that runtime gets no scope leftovers and no `memory.high` rule.

**Never a victim**, checked on every pass:

- the gateway's own pid and anything that is not a descendant or leftover of a
  session runtime (processes in the user's own terminals are outside every
  session tree);
- every session runtime pid itself, the warm-pool spares (`_pool_pids`), the
  companion sub-agent runtimes (`_companion_runtime_pids`) and in-flight
  launches (`_in_flight_pids`), passed as `protected_pids`;
- any process whose basename is a managed agent runtime
  (`_MANAGED_AGENT_RUNTIME_BASENAMES`, `session_pid_harness.py`), so a
  nested harness is never mistaken for a tool;
- any sub-tree whose root matches the MCP predicates the orphan sweep already
  uses (`_is_orphan_mcp` and
  `_is_marked_mcp_launcher` in `session_pid_orphan_scan.py`).

**Tier 1, test runners.** A sub-tree whose root is the topmost process matching
`_work_sweep_cmdline_is_test_runner` (`session_pid_orphan_scan.py`: argv0
`pytest`, `-m pytest`, or the xdist bootstrap), pytest's console script, or a
Node runner (`node_test_runner`: argv0 `jest` or `vitest`, or `node` running a
`jest` or `vitest` bin, `.js` or `.mjs` suffix allowed). Topmost means its parent
does not match, so a pytest run and its xdist workers, or jest and its workers,
are one tree, by ancestry, not by name. Reason for reuse: the classifier is
structural (never a substring), is already trusted to pick kill targets in the
orphan sweep, and covers the workload that killed the host. The Node shapes are
the guard's own: the orphan sweep's classifier does not change. A detached
runner has no shell root, so it would never reach tier 2. The log line and the
notice name the runner (`pytest`, `jest`, `vitest`). `mocha` is not in it.

**Tier 2, other tool trees.** When no tier-1 tree exists, a sub-tree rooted at a
shell child of a session host (basename `sh`, `bash`, `zsh`, `dash`, `fish`,
`cmd.exe`, `powershell`, `pwsh`): the agent's shell tool. Reason: MCP servers
are exec'd directly (`npx`, `uvx`, `node`, `python`), never through a shell, so
requiring a shell root keeps a user-configured MCP server that matches no
marker out of reach.

**Tier 3, other processes the agent process started.** When no tier-1 or
tier-2 tree is at or over the floor, a sub-tree rooted at a child of a session
host (the process the agent's tools run under, `hosts_tools` in `scan`) that
is no test runner, shell, harness or session host itself, and outside every
tier-1 and tier-2 tree (`TIER_ENGINE_CHILD`, `session_memory_guard.py`). Its
root must be one of:

- a process carrying the shell tool's launch marker (`SHELL_TOOL_MARKERS`): a
  tool command the shell exec'd into, with everything it started; or a
  detached leftover carrying it. The marker counts only when the process
  above it (the session host, or the runtime for a leftover) does not carry it
  too: a gateway started from an agent's shell passes it to every engine and
  MCP server below it;
- a search binary the engine runs itself, by basename
  (`ENGINE_TOOL_BASENAMES`: `rg`, which KAS's `grep_search` and `file_search`
  and Claude Code's Grep run). Each `rg` is its own tree, so the guard stops
  the one that is largest or grew most, and the engine keeps running.

Reason: an MCP server the agent starts is also a child of the session host,
and one a user configures matches no MCP predicate (`builder-mcp` here). It
carries no marker and is not `rg`, so it stays out of reach. The engine
itself, the session host, is never a root and never in a tree. A harness's only
child reads as its engine, unless it carries a marker the harness does not: a
marked command that is the harness's only child is still a root.
`shortcut: ripgrep only; add another engine-run binary to ENGINE_TOOL_BASENAMES
when one is seen to grow.` Many small `rg`, each under the floor, stop
nothing: on this host about 360 of them would be needed to exhaust memory.

**Ranking.** Within a tier, by the memory the tree holds. On Linux that is the
sum of its members' proportional set size (`smaps_rollup`, `_linux_pss_mb`):
resident pages count a page the members share once in each of them, so a forked
tree would read several times what stopping it frees. A member whose
`smaps_rollup` cannot be read counts by its resident pages. macOS sums
footprints. A tree under
**512 MB** is never picked in any tier: stopping it frees too little to be
worth the lost work. On Linux, the trees of a runtime whose scope uses more
than its own `memory.high` (`memory.current` over it, which Crew sets at 99%
of the scope's `MemoryMax`, so only for a scope about to reach its hard limit)
are chosen from first, by the same tier order, size and cool-down among
themselves; when none of them is at the floor, every
runtime's trees are chosen from as before. That scope holds more than Crew set it to, so it is where the
memory went. `shortcut: one fixed floor; make it a fraction of RAM if
small hosts show it never fires.`

**On `fall`.** Free memory is falling but nothing may be low yet, so the
largest tree is not the cause unless it is the one growing. The pass measures
every candidate, waits 1 s (`GROWTH_REMEASURE_SECS`), measures the same members
again (`remeasure`), and stops the one that grew the most, regardless of tier or
cool-down (`pick_growing`). A tree that grew under 256 MB
(`GROWTH_TREE_MIN_MB`), or is under the 512 MB floor, is never picked, so a
fall that no Crew tree causes stops nothing. Before it picks, the pass confirms
the fall (`fall_continues`, on the guard executor because it reads procfs): the
watch reads free memory fresh and measures it from the lowest watch reading since
the signal that woke the pass and is at least 1 s old, over the real time between
the two (`MemoryFallWatch.fall_goes_on`). The fall goes on only when that falls at
least 0.5 GB/s and, at that rate, reaches critical within the 12 s horizon. The
signal is early and cannot tell compiler batches turning over (60, 60, 72, 64, 56
GB) from a runaway that starts the same way (90, 90, 103, 95, 87 GB); the next
seconds can: 56 to 55 GB is 49 s from critical and stops nothing, 87 to 79 GB is
9 s and stops the tree. Measured from the lowest reading, a second batch that
takes back what the first gave up (55, 67, 59, 51 GB) is no fall either, and a
signal while the pass runs never moves that reading. When the confirm finds the
fall slowed, the pass reads again once a second, up to 3 more times
(`FALL_CONFIRM_RETRIES`), and stops the tree at the first read that confirms it,
re-measuring growth since its first scan; only after the last read does it stop
nothing and re-arm the watch. So a runaway that pauses for up to 3 s costs about a
second of fall, not a whole new signal and pass; 2 reads missed a 3 s pause in the
replays. Such a stop comes up to 3 s and one scan later than the 10 s the horizon
is sized for. The pass gives up at once, stopping nothing, when the guard is off,
when free memory rose more than 0.5 GB above the reading it measures from (a
retry could only measure a new fall from a reading it already left behind; less is
the jitter of a paused runaway, which keeps its retries), or when free memory is
at or under the critical line, where the `critical` trigger stops the largest tree
as before; that stop is unchanged. With no watch the answer is always yes; with
no reading that old or a failed read the first answer is yes, so a stale watch
never lets a runaway go. Once a
read found the fall slowed, a retry that cannot measure keeps that answer: only a
read stops the tree after a slowdown, and a pass with no readable retry stops
nothing and re-arms the watch.

Known limit. A build whose memory falls fast enough to signal, then rises, then
runs away within a few seconds: the pass measures from the low before the rise, so
it gives up and the next signal's pass stops the tree, one pass later than main.
Replayed over 11,040 such shapes (6,526 where main did not win by stopping the
first fall), 24 end with no free memory where main keeps some; the worst keeps
25 GB where main keeps 73 (123 GB host, 8 GB/s for 3 s from 110 GB, 5 GB back,
2 s flat, then 8 GB/s, SIGKILL). Main wins these only because it stops the first
fall, which for a real build is a compiler batch turning over.
That pass records no verdict (`last_found` stays None), so the idle pressure
recycle does not read it as a pass that found nothing to stop.

**Shared runtimes.** On a runtime several chats share, the tree's root carries
the ACP session id of the chat whose shell tool started it, as
`KIRO_SESSION_ID`. When exactly one sharer has that id (`owners`), the tree is
that chat's: it gets the notice and, as a bound worker, the report. Otherwise
every sharer gets the shared notice and no report is filed. The id is read from
the root's environment, which the tree itself can set, so it only chooses among
the chats already sharing that runtime.

**PID-reuse safety.** The candidate tree is captured with each pid's start id
(`_capture_child_records`, `runtime_process_tree.py`). Signals go through
`terminate_pids_pinned` (`platform_compat_kill.py`), which pins each target
with a pidfd and re-identifies it before signalling; a target that cannot be
pinned is never signalled by pid.

### 4.3 Stop

- **SIGTERM to the whole sub-tree, leaf first, then SIGKILL after a 5 s grace**,
  through `terminate_pids_pinned(targets, protected_pids=..., grace_secs=5.0)`.
  Reason for 5 s: pytest and node runners exit on SIGTERM within a second; a
  longer grace keeps memory held while the host is critical.
- **One tree per pass.** After a stop, the next pass runs on the next
  notifier sample (≤ 5 s) and only if the trigger still holds. Reason: one large
  test tree is usually the whole excess; stopping several at once kills work
  that did not need to die. The `psi-cgroup` share is measured afresh after
  every hand-off: no reading taken at the hand-off, or while the pass that
  `pressure_reclaim` runs is still going, becomes its baseline. So the next
  share starts after the stop ends, and the stall behind one stop, including
  the seconds the tree takes to exit, cannot cause a second one.
- **Per-session cool-down of 60 s.** After a stop in session S, S's trees are
  skipped while another session has a candidate. If S is the only session with
  a candidate, it is picked anyway: the host must not die to honour a
  cool-down.
- The session itself is never reset: its agent sees its command fail and
  carries on with the chat notice in front of it.

### 4.4 Tell

Each stop does three things, in the same pass. They ship in the same PR as the
kill, because a stop without them is the silent failure the owner ruled out.

1. **Log line**, `logger.warning`, one line:
   `Memory guard: stopped tier=test session=<key> root_pid=<pid> start=<start id> cmd=<basename> tree_rss_mb=<n> procs=<n> available_gb=<x> psi_full_avg10=<x|-> trigger=<critical|psi|psi-cgroup> signal=<TERM|KILL> freed=<yes|no>`.
   For `trigger=psi-cgroup` the PSI field is `psi_full_pct=<x>`, the visible
   cgroup's stall share, and the notice and summary say what was measured
   and name the host figure as such: "Memory was under heavy pressure
   (stalled in Crew's cgroup, whose memory use Crew cannot read; ~11.3 GB free
   on the host)".
2. **Chat notice** in the owning chat, through the existing
   `on_leftover_memory`-style callback (a sibling `on_memory_guard_stop`), worded
   in the chat's language through the usual i18n keys:
   "Host memory was critically low (1.4 GB free), so Crew stopped `pytest`
   (3.1 GB, 9 processes) that this chat started. The session keeps running.
   Retry with fewer parallel workers, or wait until memory frees."
   A chat that lives on a channel with no dashboard tab gets the same text in
   its channel conversation, through the governed legs the auto-compact notice uses.
   A Slack thread the dashboard disconnected, or one whose channel holds a wake reply
   (off, review or refused by policy), gets nothing (`thread_ready`,
   `dashboard/background_thread_stop.py`).
3. **Work-ledger event** when the owning session is a bound worker
   (`read_binding`, `work_ledger_writes.py`): one `report` event on its
   item, written by the gateway through a new `apply_guard_report` beside
   `apply_worker_report` (`work_ledger_writes.py`), under the same
   `item_lock`.
   - `status: question`, `reason` unset. Reason for `question`: deciding how to
     re-plan (fewer workers, one heavy step at a time) is the conductor's
     decision, and `question` always wakes it, while a `blocked` right after a
     `blocked` is suppressed as a repeat (`repeats_status`,
     `ledger_wake.py`). `reason` stays unset because no person must act.
   - `summary`: `memory guard: stopped pytest (3.1 GB) at 1.4 GB free; the
     worker keeps running`.
   - It carries the item's current `artifacts`, `pr` and `discussion` forward
     unchanged, so the worker's pointers are not wiped (a plain
     `apply_worker_report` would replace them).
   - The worker's next own report replaces it, as any report does.
   - Nothing else is written: no `host_pressure` record, no new event kind, no
     new wake path. The conductor wakes through the existing report wake
     (`conductor_wake.py`, `_report_stamp` moves).

A stop in a session with no binding (a person's own chat) writes the log line
and the chat notice only. So does one on a runtime that only sub-agents hold
(`Inputs.unheld`): the chat may be bound to another item since it started the
sub-agent, and a report there would replace that item's status.

**Kernel kills.** When the guard is too late and the kernel's OOM killer ends a
tool process, the same three things happen (`session_memory_guard_oom.py`).
Every pass keeps each member of every candidate tree it saw, by pid, for 300 s
(`MemoryGuardState.seen`, `SEEN_TTL_SECS`). The notifier's probe thread reads
new kills from `kernel_oom_log.KernelOomLog`:

- `/dev/kmsg`, opened non-blocking and read from its end, where the kernel log
  is readable (`kernel.dmesg_restrict` 0): each `Killed process <pid> (<comm>)`
  record, host-wide or memory-cgroup, names the victim. A victim whose pid and
  `comm` match a seen member is that member's chat's;
- otherwise `/proc/vmstat` `oom_kill`, the kernel's kill count. It names no
  victim, so a rise is logged and no chat is told: a guess would tell a chat a
  false cause.

Who a kill is told to is settled when the pass sees the tree (§4.2's owner
rule against that pass's tenants), so a chat that leaves the runtime later
never hands its kill to a co-tenant. The item that chat was bound to is read with it, and the report lands only while the chat is still bound to that item (`record_guard_report` `expect_item`); a chat rebound since, or unbound when seen, gets the notice and no report. A memory-cgroup record says Crew's agent
memory limit was reached, not that host memory ran out. A tree the guard itself
stopped is dropped from the seen members, and members past the 4,096 kept are
dropped with a WARNING. Log line: `Memory guard: kernel
OOM killer killed pid=<pid> cmd=<comm> rss_mb=<n> session=<key> tenants=<n>`; a
kill that matches nothing is logged with `session=-` and told to nobody. Notice: "Host memory ran
out, and the kernel's out-of-memory killer ended `kas-rs` (148.4 GB), which this
chat started. The session keeps running. Before running it again, cap its
memory (for example `prlimit --as=<bytes> -- <command>`) or run fewer heavy jobs
at once." Report summary: `kernel OOM killer: killed kas-rs (148.4 GB) this
worker started; the worker keeps running`. Shared runtimes follow the rule in
§4.2. Each kill is told once.

### 4.5 Relation to #22683

[#22683](https://github.com/kirodotdev/KiroCrew/pull/22683) ("fix(sandbox):
OOM-bias session hosts that no cgroup scope bounds", read live 2026-11-18:
`OPEN`, `MERGEABLE`, head `483d4b683f`, landed by another chat) sets
`oom_score_adj = 1000` on session hosts with no cgroup scope. It stays as the
**kernel last-resort layer**. The guard acts earlier, at 2 GB free or at PSI
stall, while the kernel OOM killer acts only at exhaustion. With both, the
order on a host with no cgroup is: guard stops a test tree → if memory still
runs out, the kernel kills a biased session host or tool → the gateway (score
0) is last. Neither PR depends on the other.

### 4.6 Per OS

| Host | Today | After |
|---|---|---|
| Linux, cgroup v2 with delegation | the kernel OOM-kills inside one agent scope at 65% RAM; several scopes can still sum past RAM | same scope limit; the guard also runs at host level, and the log line names which layer acted |
| Linux, no cgroup (v1 or no delegation) | nothing acts until the kernel OOM killer, which may never fire before thrash | the guard stops the heaviest test tree at critical / PSI stall; #22683 stays below it |
| Linux, a container whose memory cgroup is out of view (its limit sits on an ancestor above the cgroup mount) | nothing acts until the kernel OOM-kills inside the container's limit; posture reads the host's free memory, so it stays `ample` | an `ample` host reading reports posture `unknown` while `tight` and `critical` stay visible; the report names the unreadable container limit; the guard stops the heaviest test tree when the visible cgroup's `memory.pressure` stalls 10% of the time between two samples (§4.1 point 2, `psi-cgroup`) |
| macOS | toasts only; no `/proc`, no `oom_score_adj` | the guard picks a victim the same way (RSS via libproc, `_get_rss_mb` in `runtime_process_tree.py`) and writes the log line and chat notice saying it could not stop the tree on this host; **no tree stop, no ledger event**. Reason: `terminate_pids_pinned` signals nothing off Linux, and a pid-only kill there has a reuse window. While the kernel reports CRITICAL and swap cannot grow, a thread of its own stops the heaviest KAS background jobs (below) |
| Windows | toasts only | no tool tree is read or stopped; at `critical` one KAS background job is stopped through the engine's own cancel, the one that holds the most memory (below) |

Linux-first is deliberate: it is the host that died. A stop of a tool tree on macOS and
Windows needs a pinned tree kill there (`kill_process_tree_pinned` exists for Windows,
`platform_compat_kill.py`, with hard termination only) and is a later PR.

**A background job goes before the engine.** One engine runs a chat's background jobs,
so losing the engine loses every one of them (`dashboard/background_job_relief.py`).

- **Linux.** Inside the engine's scope the kernel kills the biggest process. Many small
  jobs leave the engine as the biggest: 40 jobs of 200 MB on an 8 GB host lost the engine
  and all 40. Each job's processes therefore get `oom_score_adj` 1000 when the job first
  runs (`acp.tool_commands.prefer_for_oom`), as `tool` spawns do, and so do the commands
  that run beside it. The engine and its MCP servers keep theirs. The same 40 jobs then
  lost 7 and kept the engine.
- **Windows.** Nothing is killed: allocations fail, in whichever process asks next. At
  `critical` the pass hands over to `job_relief`, which stops the measured job that holds
  the most memory among those its stop can reach (a chat slot's, a run's or a native
  Slack thread's), then waits
  `RELIEF_GAP_SECS` (10 s) before another. It stops none while the measured jobs, reachable
  or not, together hold less than `TREE_FLOOR_MB`. The chat gets a notice, and
  the job records `memory_watchdog`. The dashboard draws that notice in the reader's
  language from its token (`background_job_memory_stopped`); the English is for channels
  and transcripts. A job is a direct child of the engine with all below
  it. Its size is the larger of working set and commit charge
  (`windows_held_bytes_for_pid`), because Windows pages working sets out exactly when
  memory is short: 26 jobs that had committed 13.2 GB read as 5.5 GB.
- **macOS.** No `oom_score_adj`, and while swap can grow no reading stops work
  ([2026-12-20 decision](../decisions/2026-12-20-with-the-runtime-fabric-on-a-mac-holds-no-work-back-for-a-memory-reading.md)).
  On a 24 GB and a 128 GB Mac with jobs holding about 1.3 times the RAM and disk to
  spare, the kernel read CRITICAL, swapped 17 to 57 GB and killed nothing, and the
  engine and every job lived. With 6 GB of disk free the 24 GB Mac could not grow its
  swap (`vnode_setsize for swap files failed: 28`, then `low swap: failed to create
  swapfile`): the kernel found no process its no-paging-space action may end, stopped
  answering, and its watchdog restarted it seven minutes later.
  So while the kernel reports CRITICAL and swap cannot grow, Kiro Crew stops the
  heaviest background jobs itself (`dashboard/background_job_swap_watch.py`,
  `docs/decisions/2026-12-27-a-mac-that-cannot-grow-its-swap-stops-its-heaviest-background-jobs.md`).
  Swap cannot grow when the room left in the swap files plus the free space of their
  volume is under 4 GiB (`platform_compat.macos_swap_headroom_bytes`, from
  `vm.swapusage` and `statvfs` of the `vm.swapfileprefix` directory): about 9 s at the
  fastest swap growth measured, about 440 MB/s. No unprivileged kernel signal says swap
  is low (XNU's low-swap note reaches root only), and the kernel adds 1 GiB swap files,
  so a margin of one file (1.25 GiB) leaves about 4 s at the 347 MB/s the 24 GB Mac
  reached. Every reading with less than 4 GiB of room came while the kernel read
  CRITICAL, so CRITICAL stays a condition: a Mac whose disk is full and whose memory is
  not short stops nothing.
  The stop does not wait for the gateway's event loop. With 20 jobs growing to 1.6 GB
  each the room fell at 347 MB/s and the loop stalled on paging for 16 to 45 s at a time,
  so a stop the loop runs came too late: the Mac stopped answering in every such run.
  A daemon thread reads the level and the room once a second. While both conditions
  hold it SIGKILLs the process groups of the heaviest jobs, heaviest first, until the
  jobs it stopped add up to the room it wants back: 8 GiB less the room left, plus what
  the room falls by in 10 s, less what the jobs it stopped in the last 10 s still give
  back. It waits 2 s between passes, never counts a group it already killed, stops none
  while the measured jobs hold less than `TREE_FLOOR_MB`, reads the room and the level
  again after measuring and stops nothing if either has cleared, and asks neither the
  loop nor KAS. Stopping the watch at shutdown does not wait for the thread; a pass
  under way signals no more groups. The loop gives it the running jobs no Crew stop is
  asking for, a job KAS refused to stop among them, at once when the watch starts and
  again on each change, and, once it runs,
  records `memory_watchdog` on each job it stopped and posts the
  `background_job_memory_stopped` notice in that job's chat. A job has one stop: the
  thread and `crew_stop` (the 2-hour limit, the engine's own limit, an ended grant) each
  claim the job before they act (`background_job_swap_watch.claim`), and the one that
  loses leaves the job and its notice to the other. The guard's critical pass stops no
  job on macOS (`job_relief`), so the thread is the one path. The cost: a pass may stop a
  few more jobs than the room strictly needed, because it wants twice the margin back.
  On the 24 GB Mac with about 8.6 GB of disk and swap room, 20 jobs growing to 1.6 GB
  each lost 6 jobs in each of three runs, with 3.7 to 3.9 GB of room left at the first
  stop, and the other 14 jobs, the engine and the Mac lived. One job growing to 20 GB
  beside ten of 300 MB was the one job stopped. With the disk free, 20 jobs of 1.6 GB
  lost none. A job is a command under the engine: the process group the engine started
  (`pbi_pgid`) with the groups its processes started, such as the one `timeout` runs
  its command in. Its size is the sum of its processes' `phys_footprint`. A command is a
  job's only when its start matches that job's one to one, so a command still running
  in the foreground is never signalled. A job a person moved to the background with the
  button or a steer is matched by its command's own start
  (`background_job_relief.job_start`, `agent_sdk/background_job_moves.py`): KAS names the
  move as the job's start, and the command started nearest that moment may be one run in
  the foreground. The start is the moment the call's card first said `in_progress`, which
  KAS sends as it starts the command, after any approval (on the Mac, 0.04 to 0.26 s
  before the process began). KAS runs the foreground commands of one step one after
  another and starts the next as this one moves, so only a command that began before Kiro
  Crew asked for the move can be the job's. The job is matched only when one command alone
  began within 5 s of its start and before that ask, and no other job started nearer to
  that command. When two fit, or the start was not seen, the job matches no command and
  is not stopped. A job whose call KAS has not named yet matches no command either:
  `_kiro/job/update` names only the job, and the card that names its call follows at
  once (on the Mac, in the same second for each `start_in_background` job). A call KAS
  answers it did not move is forgotten, so KAS's own move of it later is matched.
  `ps` RSS leaves out swapped and compressed
  pages: on the 24 GB Mac, 20 jobs that held 32.2 GB read as 2.7 GB.
- **The macOS free figure.** The kernel's own figure (`kern.memorystatus_level`,
  free + active + inactive pages) counts a process's pages as available whether or not
  swap can take them: as the low-disk Mac said "System is unhealthy" it counted 4.2 GB,
  17 %, available, and Crew's posture, the same sum, read 4.0 GB, `tight`. Crew's other
  macOS figure, `host_available_mib`, summed free + purgeable + `min(inactive,
  external)`: on the 128 GB Mac it read 0.15 GB in the same sample where the posture
  read 23 GB and the kernel 18 % free.
  Both now read `platform_compat.macos_available_pages`: free, file-backed and purgeable
  pages, and the anonymous ones as far as the swap room can take them. With disk to
  spare that is the kernel's figure, so a Mac with free disk reads as it did.
  Chromium's figure (`process_metrics_apple.mm`: free less speculative, plus
  `external_page_count`), with purgeable added, was measured beside it and not taken: it
  leaves out every anonymous page, as `host_available_mib` did. In the free-disk runs
  above, where every job lived, it read 2 GB or less (the `critical` line) in 21 to 25 % of
  the 128 GB Mac's samples (lowest 0.13 GB) and 9 to 11 % of the 24 GB Mac's, so the
  guard would have stopped jobs the kernel was keeping. psutil's `free + inactive` and
  `kern.memorystatus_level` count anonymous pages whether or not swap can take them,
  which is what the swap room bounds here. The pressure level is read as
  `kern.memorystatus_vm_pressure_level`, as Chromium
  (`system_memory_pressure_evaluator_mac.cc`) and Firefox
  (`AvailableMemoryWatcherMac.cpp`) do, and never derived from the free figure: XNU
  sets it from compressed against uncompressed pages (`kern_memorystatus*.c`,
  `vm_compressor*.c`).

KAS gives no pid for a job, so a job is matched to its processes by start time
(`job_sizes`). A job KAS moved to the background after 60 s names the moment of the move,
so its process may have started 60 s earlier. A job a person moved is matched by its
command's own start on every platform, and a command no job matched one to one counts for
no job, so the per-engine memory limit never counts a foreground command against a job.
On Linux too a command is its process group with the groups its processes started
(`_job_trees`). The engine of a job's session is the runtime pid the guard itself reads
for the live sessions and for the runtimes no session entry holds, such as a sub-agent's
companion runtime (`session_memory_guard_hold.session_engines`). A cron run's or a
sub-agent's session is found by the engine it runs on.

The per-engine memory limit compares a resident total, which counts a page several
processes share once in each of them. So on Linux a job has two sizes, read together
(`job_groups`): its resident size, and what it holds (PSS, which splits a shared page among
its sharers; a process whose PSS cannot be read counts by its resident size). Of the jobs
whose resident size alone covers what the total is over by, the limit stops the one that
holds the most; when none covers it, the one with the largest resident size
(`heaviest_job`). By held memory alone it could stop a job that leaves the total over the
limit, and then another on the next tick. While sizes hold steady and a stop ends the whole
job, the rule stops no more jobs than the largest resident size would each time; sizes that
move between the total's read and the jobs' can break that. Of the jobs that cover the
overshoot, the one with the highest measured PSS is not always the one whose stop frees the
most: a page it shares with a process outside the job stays in memory. A forked job that
holds little is still the one stopped when only its stop brings the total under the limit.
macOS and Windows have one size for a job, and there the largest is stopped.

### 4.7 The loop watchdog through a host memory stall

The gateway's loop watchdog (`dashboard/loop_watchdog.py`) ends a gateway
whose event loop stays silent past its budget, by a kernel alarm that fires
even when no thread can run. A swapless host running out of memory stops every
user process for a minute or more, and an alarm armed before that fires the
moment the host resumes (§2.3). So on Linux every watchdog poll reads the host's
memory PSI (`host_memory_stalled`: `/proc/pressure/memory` `full avg10` at or over
`HOST_STALL_PSI_FULL_AVG10`, 10). While it reads a stall, each beat and that
poll arm the alarm `HOST_STALL_GRACE_MAX_SECS` (300 s) past the budget, and the
daemon thread makes the budget's exit itself, net of the time it could not run
(`_hold_while_host_stalls`, `_decide_exit`), on any budget.

- A loop that wedges while the daemon thread runs still exits on its budget.
- A loop that holds the GIL in a C call during a stall exits at the backstop.
- A pause the PSI did not read before it began still ends a gateway on a
  desktop budget on resume.
- Off for a gateway the desktop app hosts (`KIROCREW_DESKTOP_GATEWAY`): its
  liveness probe waits for about five minutes at most, and for about one where it
  cannot read the deadline, so a later alarm there can lose the stack dump.

The stall reading is PSI `full avg10` at or over 10, or free memory under the
notifier's tight line (the guard's posture, tight or critical), so a host that
runs short without a PSI reading holds too. Free memory is the notifier's own
cgroup-clamped reading (`resource_status._read_posture_available_gb`), so a
container short of its limit on an ample host counts, and an unreadable cgroup
reads as unknown, not low. A stop is recorded even when the loop beats while
the step runs, and an exit record is written only once the exit commits.

**The watchdog steps in only once the guard has nothing left to stop.** On
2026-12-10 a gateway exited on its own watchdog while tool processes were still
filling the host. The guard runs on the event loop, so it cannot act while the
loop is the thing that is silent. So when a silence that read a stall reaches
its budget (net of pauses), the daemon thread asks the guard's off-loop step
(`TreeHold.step`, `session_memory_guard_hold.py`) before it exits:

| What the step finds | What the watchdog does |
|---|---|
| The guard's trigger holds (free under critical, or under tight with PSI >= 10) and a tree it would pick is left | Stops that one tree (the guard's `scan_host`, `pick`, pinned `stop`), writes a `hold` record, holds |
| A stop just happened, or a tree would not end | Holds for `HOST_STALL_SETTLE_SECS` (10 s): freed memory must page the loop back in, and `avg10` takes about 10 s to fall |
| Nothing left to stop (or the guard is off, not wired, or cannot stop trees here) and the settle is over | Exits with the stack dump and an `exit` record |
| The loop beats | No exit; the records are told now |
| Silence reaches the outer bound | Exits whatever is left |

- The step reads only what the loop published (`publish`): every guard pass,
  and every notifier sample (the lines always; the runtimes, spawn identities,
  protected pids, sharers and binding reader while memory is tight or
  critical). Both are built by one function, `session_memory_guard_hold.inputs_of`
  (the pass reads it under the session manager's lock, `guard_inputs`), so the
  step honours the same protected pids as the pass. Its trigger uses the
  notifier's own `GUARD_PSI_FULL_AVG10`. With nothing published it stops nothing.
- One tree per poll (5 s, plus up to the guard's 5 s TERM-to-KILL grace). A
  tree tried once in a silence is not tried again and does not count as left,
  so a tree that refuses to die cannot hold the gateway.
- The outer bound is the budget plus `HOST_STALL_GRACE_MAX_SECS` (300 s) less
  three polls (one of them for a step's own scan and stop), so the daemon thread writes its record and stack before the
  kernel alarm, held at budget plus 300 s, can fire. 300 s keeps the value
  #50219 chose for the alarm: at one stop per 5 to 10 s it lets the guard stop
  30 or more trees, and on this host the kernel OOM killer had cleared each
  stall within about five minutes (2026-12-10, 07:16 to 07:21). The bound
  follows the alarm actually armed: while a paging deferral has moved that alarm
  later (up to the budget plus `PAGING_GRACE_MAX_SECS`), the bound moves with it,
  so the hold never ends a paging gateway sooner than main's deferral would.
- A wedge that read no stall exits on its budget as before; the step is never
  asked. A silence that read a stall only from tight free memory, where no step
  found the guard's own trigger held and nothing was stopped (including a stall
  reading that ended before any step ran), is recorded as a `wedge` too, so no
  chat is told memory caused it.
- The step records how old the loop's published inputs were
  (`inputs_age_secs`), since it acts on the last snapshot taken before the loop
  went silent; `left` lists every tier the guard picks from, including
  `engine-child`, read again after every stop, so a tree that
  held the stopped one (a shell tool's tree around its test run) is measured
  without the processes the step just ended. When that read fails, the scan
  before the stop stands, less the stopped tree's members only if every one of
  them ended.

**Every hold and every exit leaves a reason** (`dashboard/watchdog_reasons.py`).
Before each, the daemon thread appends one JSON line to
`<data home>/diag/watchdog-reasons.jsonl` (in `diag/`, which every sandbox mode masks, written through `atomic_write.append_line` with `O_NOFOLLOW`, every byte or none, a torn tail started on a fresh line; owner-only, 16 KB per line, a longer record split into parts that lose no tree, 1 MB per
file): time, event (`hold` or `exit`), why (`wedge`,
`memory_stall_stopping`, `memory_stall_nothing_left`,
`memory_stall_outer_bound`), budget, silence, seconds paused, PSI and free
memory, why the guard did not act, the trees stopped, refused and left, the five
heaviest at exit, their chats and items, and the live thread count. The loop
thread's stack stays in the crash dump, where the exit writes it first
(`_write_loop_stack`), since faulthandler lists only the newest 100 threads. Exits the kernel alarm makes (a
desktop budget, or a daemon thread that could not run) write no record.

The next boot (once the dashboard has restored its chats), and the first beat
after a held silence, claim the file whole by one rename (serialized with every append, so no write lands in a claimed file), so each line is told
once. Each record is logged. One silence's records are merged, and each chat
that owned a named tree is told once per silence through the guard's own seam
(`on_memory_guard_stop`): one notice in the chat, and for a bound worker's own
tree one `question` report on the item it was bound to then (§4.4), which wakes
its conductor. A wedge record is logged only.

A paging deferral (the loop thread still faulting pages in) moves the exit past
the budget, but not the guard's turn: a stalled silence past its own budget
still steps, and the outer bound still holds.

The hold stops only guard trees (§4.2). The 2026-12-10 memory was in `rg`
processes that agent engines started under a probe script; a tree that holds an
agent harness is never a guard tree, so for such a run the step finds nothing
left and the watchdog exits on its budget as before, now with a reason record.

### 4.8 How the layers work together

```mermaid
flowchart TD
    A[Tool process grows] --> B{cgroup scope delegated?}
    B -- yes --> C[scope memory.max: kernel OOM-kills inside the scope]
    B -- no --> D[oom_score_adj 1000 on tool children]
    C --> E
    D --> E[Spawn gate and adaptive concurrency refuse or queue new work]
    E --> F[Notifier samples posture: 30 s ample, 5 s tight or critical]
    E --> G[Fall watch: MemAvailable every 1 s]
    F -- critical or PSI stall --> H[Guard stops the largest test or shell tree]
    G -- fast fall --> I[Guard scans twice and stops the fastest-growing tree]
    H --> N
    I --> N
    F -. too late .-> K[Kernel OOM killer ends a process]
    G -. too late .-> K
    K --> L[Probe thread reads /dev/kmsg: victim pid and comm]
    K --> M[No kernel log: /proc/vmstat oom_kill count, logged only]
    L -- matches a member a pass saw --> N[Log line, notice in the chat, question report on its item]
    N --> O[Conductor wakes and serializes or shrinks work]
    K -. host stalls while it reclaims .-> P{Loop watchdog: loop silent}
    P -- PSI full avg10 >= 10 or memory tight --> Q[Kernel alarm held 300 s past budget]
    Q --> S{At budget: guard tree left?}
    S -- yes --> T[Watchdog thread stops one tree off the loop, writes a hold record]
    T --> S
    S -- no, settle over --> U[Exit with stack dump and exit record]
    Q -- outer bound --> U
    T -- loop beats --> V[No exit; records told now]
    U --> W[Next boot: notice in each owning chat, question report on its item]
    P -- no host stall --> R[Real wedge: exit on budget with a stack dump and a wedge record]
```

| Layer | Trigger | Action | If it is missing |
|---|---|---|---|
| cgroup scope `memory.max` | scope over its limit (delegated cgroup v2 only) | kernel kills inside the scope | nothing bounds one runtime below host RAM |
| `oom_score_adj` 1000 | kernel OOM, no scope | kernel picks the tool, not the gateway | the kernel may kill the gateway |
| Spawn gate, adaptive concurrency | free memory under the spawn floor | refuse or queue new sub-agents | new work piles onto a full host |
| Notifier sampling | 30 s while ample, 5 s while tight or critical | posture notes, guard trigger | no posture, no guard |
| Fall watch (new) | free memory falls 0.5 GB/s over 5 s, critical within 12 s | guard `fall` trigger now | a fast fall crosses ample to exhausted between two samples |
| Guard stop | critical, PSI stall, or `fall` | stop one tree, pinned, leaf first | only the kernel acts, after the host stalls |
| Kernel OOM killer | memory exhausted | kills the biased tool | host thrashes or dies |
| Kernel kill reader (new) | a `Killed process` record in `/dev/kmsg` | match the victim to a seen tree member | the chat and conductor never learn why the command died |
| Notice and `question` report | a stop or a matched kernel kill | chat notice, report on the bound item | the conductor repeats the same heavy step |
| Watchdog host-stall hold (new) | memory PSI `full avg10` >= 10 | alarm 300 s past budget; daemon thread exits on budget | the alarm fires on resume and ends a paused gateway |

Cost: the fall watch is one off-loop daemon thread reading `/proc/meminfo` once a
second (about 26 µs per read, measured on the §2.3 host); the guard's second scan
runs only on a `fall`; the kernel log read rides the notifier's existing probe
thread.

## 5. Slow layer: the conductor

### 5.1 When it reads resources

**Every patrol turn, plus a wake on posture change.** The conductor's rule says
to call `resource_status` at the start of every patrol turn that does work, not
only before a dispatch wave. A quiet patrol cycle under `watch="work-ledger"`
costs no turn today and still costs none: the rule applies only to a turn that
runs.

### 5.2 The posture-change wake

**Decision: the notifier, on a change of the combined posture, pulls each
watched conductor's patrol forward; the patrol tick emits one wake with the
reading.** The combined posture is the worse of memory (`ample` / `tight` /
`critical`, as today) and disk (§5.3: `tight` when any watched volume is low by
the existing `TempHeadroom.low` rule, `resource_status.py` `TEMP_FREE_PCT_WARN
= 10.0`, `TEMP_FREE_INODES_FLOOR = 1000`; `critical` under 3% space or 200
inodes).

- Delivery reuses `conductor_wake._fire` (`conductor_wake.py`) over
  `_watched_boards`, the path a worker report already uses; the tick's
  `WorkLedgerProbe` (`probes/work_ledger.py`) reads the **live** posture,
  not a record file, and emits one observation keyed `posture:<level>` per
  conductor, deduped against the last level it emitted for that conductor.
- The wake text names the reading: `[work-ledger wake] host posture is tight
  (memory 3.1 GB free; /tmp 6% free)`.
- Only boards with an active work-ledger patrol loop are watched
  (`_watched_boards`), so a conductor that armed no patrol is not woken.
- This is the wake #37164 removed, rebuilt without the `host_pressure` record:
  #36481 needed the record because its probe read a cross-process file; the
  probe runs in the gateway, so it reads the posture directly.

### 5.3 What it sees: a per-child view in `resource_status`

Today `resource_status` shows the host and the caller's own session: its
runtime, its sub-agent runtime and its runs, through `GET
/api/spawn/session-memory` (`api_spawn_session_memory` and
`caller_memory_view` in `dashboard/handlers/session_memory_scope.py`). A conductor's workers are separate chats, so it
sees none of them.

**Decision: that route, for a conductor caller, adds one `workers` list; the
tool renders it as a "Your workers" block.** One row per open item on the
caller's **own** board whose worker is bound (`read_binding`):

| Field | Meaning |
|---|---|
| `item_id` | the conductor's own item id (it already knows it) |
| `rss_mb`, `procs` | the worker session's tree, as the route measures its own row |
| `test_mb` | the largest tier-1 tree in it (§4.2), or 0 |
| `turn` | `busy` or `idle` |
| `volume_free_pct` | free space of the volume holding the worker's working directory |

Scope rule: only sessions bound to the caller's own items, which are its own
descendants. The route keeps its contract: counts, sizes and flags only; no
session key, title, path or pid of any session leaves it, and a session bound
to someone else's board is never listed. Host disk stays per volume: `/tmp`,
`$TMPDIR` (`temp_roots`, `resource_status.py`) and each worker's working
volume. **No per-child `du`**: walking build trees on every patrol would load
the same disk that is short. A conductor that needs a worker's own usage asks
the worker, which can measure its own tree.

### 5.4 What it does, and where the rule lives

The rule is a few lines of principle, task-agnostic, replacing the current
`resource_wave` rule (`agent_parts/spec_prompts.py`) and its mirror in the
goal-conductor skill (the "Capacity decides the wave" paragraph in
`src/kiro_crew/builtin_skills/goal-conductor/SKILL.md`). Proposed
text:

> **Keep the host healthy.** Your goal is that the gateway and every worker
> survive. Read `resource_status` at the start of every patrol turn; it shows
> host memory and disk and each of your workers' share, and you are woken when
> the posture changes. On `tight` or `critical`, act on what your workers are
> doing, by whatever method fits the work. Hard bounds: never stop or slow the
> gateway; never delete or overwrite anything outside your own workers' output
> without asking the owner; tell the affected worker, and say in your reply
> what you did. *Examples only, not a rulebook:* dispatch less or none, ask the
> heaviest worker to serialize or shrink a heavy step, close an idle finished
> worker chat (`session_close` archives), ask a worker to remove its own build
> output once its work is pushed.

What stays out of the rule, on purpose: per-task recipes (test worker counts,
browser tabs, dataset sizes), a fixed pause rule, and any number of the
conductor's own. The existing wave sizing by posture remains true but becomes
one example.

## 6. Implementation plan (round 2)

| PR | Layer | Contents | Exit criteria |
|---|---|---|---|
| A | fast | PSI reader; notifier fast sampling while tight/critical and the guard callback; `pressure_reclaim()` on the cleanup watchdog (victim choice, pinned stop, cool-down); log line; chat notice; `apply_guard_report`; macOS/Windows notice-only arm; i18n keys; this RFC's status → `in-progress` | tests in §8 pass; on a Linux host with no cgroup, a synthetic 3 GB pytest tree is stopped within 10 s of `critical`, its chat shows the notice, its bound item shows the `question` report, and its conductor wakes |
| B | slow | `workers` list on `/api/spawn/session-memory` and its rendering; disk posture in the notifier; posture-change wake through `_fire` and `WorkLedgerProbe`; the §5.4 rule in `spec_prompts.py`, `crewmate_prompts.json` and goal-conductor `SKILL.md` with the parity pin; this RFC's status → `implemented` when both land | tests in §8 pass; a conductor with two workers sees both rows; one posture change produces one wake per watched conductor and a repeat produces none |

Kill and notify ship together in PR A. PR B does not depend on PR A and may
land first. Both extend existing code (cleanup watchdog, notifier, session-memory
route, work-ledger probe); neither adds a daemon, a sampler, a record file or a
config key.

## 7. Backward compatibility and security

- No config key, persisted format or public API changes. The only new
  `report` writer is the gateway, through one function, on items it resolves
  from a worker's own binding.
- Kill authority widens: Crew may now stop a **running** tool tree in a busy
  session without the user opting in. It is bounded to descendants and
  leftovers of Crew session hosts, excludes session hosts, MCP servers and
  harnesses, signals only pinned identities, and is off when
  `agent.resource_critical_gb = 0`.
- The `fall` trigger widens when Crew acts, not what it may stop: the same
  population, walls and pinned stop, at any posture, and only a tree that grew
  256 MB in 1 s. Reading `/dev/kmsg` grants nothing: it is opened read-only,
  only where the kernel already lets the user read it, and its text reaches a
  notice only as a pid, a `[A-Za-z0-9._+-]` name and a size.
- The per-child view reveals nothing outside the caller's own board: sizes and
  flags keyed by its own item ids.
- `session.watchdog_end_leftovers_mid_turn` keeps its meaning: it governs the
  RSS-ceiling path, not the pressure path.

## 8. Tests the implementation must have

PR A:

1. Victim choice picks the largest tier-1 tree over a larger tier-2 tree, and
   the topmost pytest with its xdist workers as one tree.
2. A session host pid, a pool spare, a companion runtime, an MCP-marked root,
   a managed-harness basename and a non-session process are never picked, even
   when largest.
3. A tier-2 root that is not a shell is never picked; a tree under 512 MB is
   never picked.
4. A recycled pid (start id changed) is not signalled.
5. SIGTERM, then SIGKILL after the grace for a survivor; one tree per pass; the
   next pass re-reads memory and stops nothing once the trigger clears; a
   `psi-cgroup` stall that the stop ends stops exactly one tree, and no
   reading taken at a hand-off or while its pass still runs is a baseline.
6. Cool-down skips a just-stopped session while another has a candidate, and
   picks it when it is the only one.
7. Trigger: `critical` fires; `tight` with PSI `full avg10 ≥ 10` fires; PSI
   alone on `ample` does not; while the memory cgroup is out of view, an
   `ample` host figure reports posture `unknown`, `tight` and `critical` keep
   their postures, and a host figure classifying as `tight` or `ample` fires
   `psi-cgroup` when the visible cgroup stalled 10% or more of the time since
   the last sample. The first reading, or one after a missing reading, is only
   a baseline; a kernel booted with the memory controller off is never out of
   view, and a missing `/proc/cgroups` row is no evidence of that; a missing
   PSI file fails open; `resource_critical_gb = 0` disables the guard,
   including on a `tight` reading with PSI `full avg10 ≥ 10`.
8. Sampling drops to 5 s on tight/critical and while the memory cgroup is out
   of view, and returns to 30 s on ample.
9. The kill path does not run on the event loop (executor called; loop not
   blocked).
10. Each stop writes the log line with every field, one chat notice, and on a
    bound worker exactly one `report` event with `status: question`, no
    reason, and the item's prior `artifacts`, `pr` and `discussion` unchanged;
    an unbound session gets no ledger write; the conductor's report wake fires.
11. One test per platform arm: Linux stops; macOS writes the log and notice, stops
    nothing and writes no ledger event; Windows stops one background job, or logs once
    that nothing was stopped.

PR B:

12. The `workers` list holds only items on the caller's own board; a session
    bound to another board is absent; no key, title, path or pid is served.
13. One wake per conductor per posture change (memory and disk), none on a
    repeat, none for a board with no active work-ledger patrol.
14. Parity pin: the §5.4 rule text is identical in `spec_prompts.py`,
    `crewmate_prompts.json` and the goal-conductor skill.

Tier 3 (§2.4, `test_session_memory_guard_engine_child.py`):

- Each `rg` an engine runs is its own tier-3 candidate, and the engine is in
  none; a user MCP server with no marker is never one; the largest `rg` is
  picked at critical and the one that grew most on `fall`, the engine kept;
  an `rg` that exits between the two scans is not picked.
- A tool command the shell exec'd is one tree with the engine and `rg` it
  started; so is a detached one.
- With the marker inherited from the gateway, only `rg` is a root.
- A marked command that is a harness's only child is picked, with or without
  a sibling.
- The engine (even one carrying a marker it inherited), the gateway, an MCP server's own
  `rg` and a process outside every session tree are never candidates; a
  recycled pid is never a target.
- An `rg` inside a shell tree stays in that tier-2 tree, and a tier-2 tree is
  picked before a larger tier-3 one; 32 `rg` each under the floor stop
  nothing, and one large among them is picked.

The fall watch, kernel kills and the watchdog hold (§2.3):

15. A sustained fall within the horizon signals `fall`; a burst shorter than
    the window, a slow fall and a fall far from the threshold signal nothing; a
    crossing below tight signals `sample`; `resource_critical_gb = 0` turns it
    off; one `fall` per cool-down; on a 123 GB host a build that takes tens of
    GB and levels off signals nothing, a runaway signals with the guard's 10 s
    left, a fall after a flat spell reads its own speed, compiler batches
    turning over and a runaway signal alike and the confirm's fresh read parts
    them over the real time between reads, measured from the lowest reading
    since the signal, which a signal during the pass does not move and a
    cancelled pass does not hold, the confirm goes on when it shows nothing, and
    `rearm` lets the next reading signal
    (`test_memory_fall_watch.py`; on one clock with the guard's pass,
    `test_memory_fall_guard_replay.py`).
16. A `fall` signal samples inside the 30 s gate and hands the guard `fall` with
    the rate once; `critical` wins; the watch starts only in the gateway; kernel
    kills reach the guard on the loop (`test_resource_pressure_fall.py`).
17. On `fall` the growing tree is stopped, not the largest; nothing is stopped
    when no tree grew 256 MB, nor when the confirm, run off the loop, and its
    retries find the fall slowed; a retry that confirms re-scans and stops the
    tree; only the last read re-arms the watch;
    a root's ACP session id names the one sharer
    (`test_session_memory_guard_fall.py`).
18. A kill the kernel log names by pid and `comm` is told and reported once; a
    different `comm` on that pid is not; a count rise alone tells no chat; an
    expired view and a tree the guard stopped name nobody; a shared runtime gets
    no report; the log is read from its end (`test_kernel_oom_log.py`).
19. While the host stalls, beats and polls arm the alarm 300 s past the budget,
    a host pause does not exit, a wedge still exits on the budget, and a
    desktop-hosted gateway holds nothing; a real watchdog on a 3 s budget
    survives a 6 s `SIGSTOP` with the hold and dies on resume without it
    (`test_loop_stall_host_memory_hold.py`).
20. Through a stall the watchdog holds while the guard step stops trees, and a
    loop that recovers never exits; with nothing left it exits after the settle
    with an `exit` record; with no tree at all it exits on the budget; a wedge
    with no stall exits on the budget and asks the step nothing; the outer
    bound exits whatever is left; a tree that refuses to die is tried once; a
    desktop-hosted gateway holds nothing; the step acts only where the guard
    would (guard off, PSI missing or low on a tight host, no inputs, a host that
    cannot stop trees); delivery tells each owning chat once, reports only a
    sole owner's item, and tells nothing on a second boot
    (`test_loop_stall_guard_hold.py`).

## 9. Out of scope

- CPU or load average, CI queue depth, network.
- Creating cgroups on v1 hosts, installing `systemd-oomd` or `earlyoom`
  (doctor already advises).
- Stopping a tool tree on macOS and Windows (a later PR, §4.6).
- Per-child disk usage by walking trees (§5.3).
- Any change to the idle RSS recycle, the spawn-floor admission decision, or the `create` 409.
- A `host_pressure` record or any ledger record of host state.
- Automatic deletion of anything by the gateway: disk cleanup is the
  conductor's, through its own workers, inside the §5.4 bounds.

## 10. Alternatives considered

| Alternative | Why not |
|---|---|
| Rely on #22683 alone | it acts only when the kernel OOM killer fires; the observed failure is thrash where it fires late or never |
| A separate memory daemon or sampler | the notifier already samples off the loop on the heartbeat; a second sampler would disagree with it. The one-second watch in §4.1 point 4 is not one: it reads one figure, judges no posture and only asks the notifier to sample |
| Reset the whole session (the RSS-ceiling path) | loses the chat's in-flight turn and every other process in it; a sub-tree stop frees the same memory |
| Kill by largest process, any kind | can pick an MCP server, a harness or a dev server the user watches |
| Write the stop as a new event kind | needs a new wake path; the owner's bound is no new wake channel |
| `status: blocked` for the stop event | a `blocked` after a `blocked` is suppressed as a repeat, so the conductor could miss it |
| A per-task conductor rulebook (test workers, tabs, batch sizes) | the owner ruled the conductor guidance task-agnostic (2026-11-18 ~18:45Z) |

## 11. Open questions

None blocking. The thresholds (5 s grace, 512 MB floor, PSI 10, disk 3% /
200 inodes, 60 s cool-down) are first values to tune from the log line's data.
