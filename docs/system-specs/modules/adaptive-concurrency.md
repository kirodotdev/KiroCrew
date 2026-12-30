# Adaptive concurrency (`kiro_crew.adaptive`)

The controller that turns the user's concurrency configuration into a runtime
cap the host can actually sustain. It implements RFC
[overload-resilience §5](../../request-for-change/rfc-overload-resilience.md#5-adaptive-controller):
the user's `agent.max_subagents` (or `agent.subagent_auto_max` when it is 0) is
the **ceiling and is never written**; a live **effective cap** starts AT it,
halves when admitted work keeps failing, and earns its way back one step per
clean window. A second track shapes the MCP gateway daemon's `SpawnGate`
capacity. That track reads free memory and the daemon's own spawn evidence
(failing and slow backend inits), halves on any one of them alone, and pauses
when memory stays at the critical line. It never reads the gateway's loop lag. Memory is bounded per start by the
spawn floor (`agent.spawn_min_memory_gb`, [subagent.md](subagent.md) *Memory
guard*), never by this cap. Nothing is ever killed to fit a smaller cap: both
actuators shrink naturally as in-flight work finishes.

**Why the execution cap does not read memory or loop lag.** A cap that started
low, halved on gateway loop lag alone or on memory at the critical line, or paused
dispatch at 0 under severe pressure would be a COUNT bound sitting under the
per-start memory floor, so one chat's wave would hold the slots another chat's
subagents wait for while memory is still free, and chats with subagents would
throttle each other. The floor already prices each start at what it will settle
at and queues the ones that would not leave it free, so a count moved by the
same memory only stalls work early; and the gateway's loop lag says nothing
about whether a subagent's own process is healthy. What the floor cannot see --
provider 429s (scoped, below), attributable timeouts, slow or failing MCP
servers, fd and process exhaustion -- is what still cuts the execution cap.

**Why the spawn gate does not read loop lag.** The gate admits forks inside the
MCP gateway daemon, a separate process; the lag is the dashboard gateway's own
event loop. On one idle host (0 spawn failures in 621, load 0.09 per
core) a single 468 ms lag sample cut the gate to 1, 49 times in a day, and with
no idle recovery it stayed there: backends started one at a time and new chats
missed the 90 s MCP readiness deadline. The gate now moves on what says its
starts are in trouble -- memory, gate init failures, slow inits -- and a
cut gate climbs back once those stay quiet.

**Memory waits are admission's, not the controller's.** With the count bounds
gone, memory is the pool every chat's subagents share, and the two rules that
keep it fair live in subagent admission
(`subagent_manager/admission/`), not here ([subagent.md](subagent.md),
*Memory waits: event wake and the per-lane share*): a start waiting for memory
is re-checked on the events that move memory (a run's terminal, a wait
ending, a sampler that runs only while a start waits and also sees a warming
row settle), each
one host reading that starts only what now fits, instead of on a fixed poll,
and while another chat waits for memory, a chat already running its share
of dedicated children does not get the next memory admission. Neither reads or
writes the effective cap, and the controller's own sampling is unchanged.

## Modules

| Module | Role |
|---|---|
| `adaptive/signals.py` | `Sample` (one observation), `Thresholds`, `SpawnGateStats` (typed `stats.admission.spawn_gate`), and the pure `classify(sample, thresholds) -> PressureReport`. |
| `adaptive/policy.py` | `AdaptivePolicy` -- the deterministic AIMD state machine over two tracks (execution cap, spawn-gate capacity). `PolicyParams`, `Decision`, `params_from_config`. No clock, no I/O. |
| `adaptive/controller.py` | `AdaptiveController` -- the gateway-loop task: samples the host off-loop, feeds the policy, applies decisions through `SubagentManager.set_effective_cap` and `GatewayManager.set_spawn_capacity`, exposes `state()`, and the process registry `register/current/current_state` that `resource_status` reads. |
| `adaptive/busy.py` | `LoopBusySampler` -- the daemon thread the controller arms before each sleep; if the controller has not woken by that deadline, it reads the loop thread's frame once and names the code running there (see *Visibility*). |

## Signals

Sampled every `agent.controller_sample_secs` (5 s) into a ring of 60. Every field
has a "not measured" value and an unmeasured field never fires.

| Signal | Source | Read by | Fires when |
|---|---|---|---|
| `loop_lag` | how late the controller's own timer fired on the gateway loop | **neither track** for a cap decision (`HOST_ONLY_SIGNALS` for exec, `GATE_IGNORED_SIGNALS` for the gate); reported on the decision and retires slow start | `>= DEFAULT_LAG_DECREASE_MS` (250) |
| `memory` | `resource_status._read_available_gb` (cgroup-clamped) | **spawn gate only** (`HOST_ONLY_SIGNALS`) | `<=` the critical line (`resource_critical_gb`, 2 GB floor, scaled by `resource_critical_pct`); always **severe** |
| `fds` | `/proc/self/fd` or `/dev/fd` count vs `RLIMIT_NOFILE` soft | both tracks | `>= 80 %` of the limit |
| `procs` | daemon `stats.admission.host_budget` (`procs` / `max_procs`) | both tracks | `>= 90 %` of the budget |
| `start_latency` | `record_start(duration_ms, ...)` hook (session/new, backend initialize) | both tracks | p95 over the window `>= 30 s` |
| `timeouts` | attributable start timeouts + attributable run failures / finished in window | both tracks | rate `>= DEFAULT_TIMEOUT_RATE` (0.2) from at least `timeout_min_events` (2) distinct attributable timeouts in the window, so one timed-out start is a single signal; a subagent run whose session start (shared, replacement shared, fallback or dedicated) failed with its own timed-out `session/new` keeps that start's sample id (`AcpSessionStartTimeout.start_sample`, read off the error's chain in `acquire_session`) and counts once with it while the start is in the window |
| `completion_rate` | successful runs / successful plus attributable runs finished in window (needs >= 5; `non_congestion` runs are left out) | both tracks | `< 0.5` |
| `slow_keys` | distinct PoolKeys with a slow or failing start in the window | both tracks | `>= 2` |
| `gate_failures` | `SpawnGate` `failure` outcomes (daemon snapshot, or `note_gate_outcome` for an in-process gate); a backend that answered `initialize` with an error settles `refused`, which is not one | both tracks; **sufficient alone for the gate** | `>= 2` in window, from `>= slow_keys` (2) servers (below) |
| `gate_slow_inits` | `SpawnGate` snapshot `slow_inits`: successful inits in the daemon's last `SLOW_INIT_WINDOW_SECS` (60) that took `>= SLOW_INIT_FRACTION` (80 %) of their own `initialize_timeout_secs` | both tracks; **sufficient alone for the gate** | `>= gate_slow_inits` (2), from `>= slow_keys` (2) servers (below), so one slow but healthy server does not cut it |
| provider 429 | `record_provider_throttle(scope)` | **per provider** | reported on `Decision.throttled_providers`; **never** a host signal |

`PressureReport.exec_signals` is the set minus `HOST_ONLY_SIGNALS`, and
`exec_corroborated` is two or more of them in one sample: nothing is sufficient
alone for the execution cap. The spawn gate reads `gate_signals` (the set minus
`GATE_IGNORED_SIGNALS`, i.e. minus `loop_lag`): `gate_corroborated` is one of
`GATE_SUFFICIENT_ALONE` (`memory`, `gate_failures`, `gate_slow_inits`) or two
distinct gate signals, `gate_severe` is memory at the critical line, and
`gate_clear_for_increase` is no gate signal with memory at or above the pressure
line. `corroborated` (which `SUFFICIENT_ALONE` still feeds) only retires slow
start.

**One server failing is that server, not the host.** The daemon's snapshot also
reports `failing_servers` and `slow_init_servers`: how many distinct servers
(server name plus command hash, the permit's `server`) the failures and the slow
inits of its last `SLOW_INIT_WINDOW_SECS` (60) came from. It still reports
`failing_pools` and `slow_init_pools`, the same counts by PoolKey label, which
split one server started from chats with different env or work dirs into
several. `gate_failures` and `gate_slow_inits` fire only when the server count
(the pool count from a daemon that reports no servers) reaches `slow_keys` (2),
on both tracks, so a server whose own starts keep failing or keep running slow,
in however many chats, neither cuts the gate every other server starts through
nor keeps a cut gate from climbing back. A fork the OS refused with a pressure
errno (`ENOMEM`, `EAGAIN`, `EMFILE`, `ENFILE`, `ENOSPC`) is the host's whichever
pool asked, so each counts as a server of its own. A daemon or an in-process gate
that reports neither count (`-1` in `SpawnGateStats`) is judged on the counts
alone. Two servers failing in the same window still cut the gate, whatever the
reason they fail, with one exception: a backend that started and ANSWERED
`initialize` with a JSON-RPC error or a malformed result (`Backend._init_refused`,
for example an app server whose upstream sign-in expired) settles `refused`. It
is counted in `outcomes.refused`, never in `outcomes.failure`, so it is not gate
evidence at all; a crash, an exit or a timeout during `initialize` still is.

Attributable means a congestion failure: a start or turn that timed out, a
stall, a backend that never initialised (`controller.ATTRIBUTABLE_MARKERS`).
Permission denials, invalid parameters, context-length errors, deny-rule
refusals, turn limits and cancellations are `non_congestion` and never feed the
controller (`classify_run_outcome`). A person's Stop and a parent's end are
cancellations too: a stop leaves `error` unset, so the record's `outcome`
(`stopped`) names it, and a stop wins over any error text the run had. A Stop
that joins a deadline reap already under way leaves the reap's failure in place
(`stop_is_neutral`). Completions are inferred each tick by diffing
`SubagentManager._agents` (`done` transitions), so the run loop needs no hook.
Only a transition an enabled tick reads counts: building the controller, or
turning `agent.adaptive_concurrency` back on, seeds that diff from the table as
it stands, and the turn-on reads the runner lane and each run's activity afresh
as a first reading does, so a run that ended before then is not read as a
completion or timeout. A tick the setting turned off while it waited reads
nothing.
`record_start` (from `acp/runtime_start.py`) and `record_provider_throttle`
(from the subagent run loop and chat-turn recovery) have production callers;
`note_gate_outcome`, `record_completion` and the `on_provider_throttle` listener
are seams with no in-tree caller, so `gate_failures` comes from the daemon
snapshot only. Both
spawn-gate outcome counters are the DAEMON's LIFETIME totals, so the policy
diffs them: `failure` against the value one window old, `success` against the
value at the last cap change. A counter that went DOWN is a daemon respawn under
a live policy and both diffs rebase onto the fresh value -- otherwise two
lifetime failures read as permanent pressure and a restart
makes the gate cap re-earn the vanished daemon's whole success total on top of
`DEFAULT_INCREASE_SUCCESSES` before its next `+1`. Silence is not a restart: a
failed `stats()` read arrives as the all-zero `SpawnGateStats` default, a shape a
live daemon never reports (it always carries its capacity), and rebasing the
success base onto it would let the same daemon's unchanged total buy a `+1` the
moment it answers again. The exec track's `completions` needs no rebase at all:
it is the controller's own in-process counter, built beside the policy in the
same constructor and only ever incremented, so it cannot pass its base from
below.

## Decision rules

Parameters are the `agent.adaptive_*` keys; numbers below are their defaults.

Each sample is judged once per track (`AdaptivePolicy._exec_step` /
`_gate_step`); the decision's `action` is the stronger of the two (pause > probe
> resume > decrease > increase > hold) and its `reason` names each track that
moved. Each track keeps its own decrease cooldown, clean-window clock and
one-increase-per-window clock.

| Rule | When | Effect |
|---|---|---|
| **Decrease (exec)** | **>= 2 distinct work signals** in one sample (`exec_corroborated`) and >= `DEFAULT_DECREASE_COOLDOWN_SECS` (30) since the last exec decrease | exec cap -> `clamp(max(ceil(cap x 0.5), healthy_in_flight), floor, cap - 1)`. Successes counted before the cut are discarded on the exec track only |
| **Decrease (gate)** | **`gate_corroborated`**: a signal from `GATE_SUFFICIENT_ALONE` (`memory`, `gate_failures`, `gate_slow_inits`) or >= 2 distinct gate signals; and >= 30 s since the last gate decrease | gate capacity -> `max(gate_floor, ceil(cap x 0.5))` at most `cap - 1`; its successes are discarded on the gate track only |
| **Hold** | a single soft signal for that track, or pressure inside its cooldown, or (gate) clear but inside the hysteresis band | nothing moves on that track |
| **Progress probe** (exec) | new stream activity since the previous sample, active work at the cap, queued ready work, no provider throttle, and the same clear 5 s / 30 s window as the current regime. Free memory is not a term: the spawn floor prices every start | at most `+1` exec slot without waiting for a whole task to finish; never doubles or relaxes the init-gate success bar |
| **Increase (slow start)** | `adaptive_slow_start` is on AND this process has never met corroborated pressure or a pause, AND the sample is clear for the track AND >= `DEFAULT_SLOW_START_CLEAN_SECS` (5) since that track's last pressure AND last increase AND (exec) >= `DEFAULT_SLOW_START_SUCCESSES` (1) since the last change AND demand at the cap. The eased success bar is the **exec track only** -- the gate still owes its flat `increase_successes` (below) | `x DEFAULT_SLOW_START_FACTOR` (2) on the track that qualified, bounded by its ceiling |
| **Increase (congestion avoidance)** | after the first corroborated pressure or pause: the sample is clear for the track -- exec: no work signal; gate: no gate signal AND `memory >=` the tight line (`resource_pressure_gb`, 4 GB floor, scaled by `resource_pressure_pct`) -- AND >= `DEFAULT_INCREASE_CLEAN_SECS` (30) since that track's last pressure AND last increase AND enough work since the last change (exec: `min(DEFAULT_INCREASE_SUCCESSES, cap)`, i.e. one wave of the CURRENT cap; gate: `DEFAULT_INCREASE_SUCCESSES` (20) backend inits) AND demand at the cap (exec: `running + queued >= cap`; gate: `queued > 0` or `in_flight >= capacity`) | `+1` on the track that qualified, bounded by its ceiling; at most one increase per window per track |
| **Idle recovery** (exec) | the exec cap is below the fresh-start value (the ceiling), the exec track has had NO demand (`running + queued == 0`) and no work signal for `DEFAULT_IDLE_RECOVERY_SECS` (60), AND >= one window since the last exec increase | `+1` toward the fresh-start value, never past it. Demand or any work signal restarts the idle clock; loop lag and memory do not |
| **Idle recovery** (gate) | the gate is below `spawn_concurrency_initial`, the sample is clear for the gate, and `DEFAULT_IDLE_RECOVERY_SECS` (60) have passed since its last gate signal AND its last cut, AND >= one window since its last increase. Demand is not required: a cut must not outlive its evidence because no start happens to be queued at the cap | `+1` toward `spawn_concurrency_initial`, never past it; growth beyond still earns on backend inits |
| **Pause** (gate) | memory below critical (`gate_severe`) for `severe_samples` (2) consecutive samples; loop lag never pauses it | gate at its floor; `paused`. The exec cap is untouched; running work untouched |
| **Probe** (gate) | paused and the severe condition cleared | `probing`; the gate stays at its floor |
| **Resume** (gate) | the probe completed (completions advanced) with no signal; or the host is idle and clear for `DEFAULT_IDLE_RECOVERY_SECS` with no probe result | gate to `floor + 1` (idle: left at its floor, to earn on inits); normal AIMD resumes. A probe that meets corroborated pressure re-pauses |
| **Fresh start** | process start | exec cap AT its ceiling (`user_max`); gate at `mcp_gateway.spawn_concurrency_initial`; the first clean window is measured from the first sample |
| **Ceiling raised** | `user_max` rises (a hot reload of `agent.max_subagents`) while the exec cap sat at the old ceiling | the exec cap follows to the new ceiling at once; a cap below the old ceiling (a cut) keeps earning its room |
| **Fixed** | `adaptive_concurrency_mode = "fixed"` | both caps pinned at their initial values on every tick -- the exec cap at its ceiling |

`healthy_in_flight` (running minus stalled) bounds a decrease from below because
natural shrink cannot free what is currently working; that is what turns "10
concurrent starts, 4 time out" into 6, then 4, rather than 5, then 3. A decrease
always cuts by at least one so pressure with all work healthy still makes progress.

Bounds: exec track `user_max` / `adaptive_floor` (1) / `user_max` (start / floor
/ ceiling); gate track `spawn_concurrency_initial` (4) / `spawn_concurrency_min`
(1) / the derived gate ceiling, `max(spawn_concurrency_max, user_max)`
(`mcp_gateway.admission.derive_spawn_gate_ceiling`, 32 at defaults; below). The
user's ceiling is re-read from `SubagentManager.user_max_concurrent` on every
tick, so a hot reload of `agent.max_subagents` clamps the live cap immediately
and never writes the adaptive bound into the config.

`PolicyParams.exec_initial` is `None` in production (start at the ceiling);
`agent.adaptive_initial` is inert, kept on load and save so an existing config
is not rewritten. It is deliberately not marked `deprecated`: `to_dict()` writes
it into every save, so a deprecation notice would fire on every launch for a
value the operator cannot clear. A test that pins a rule from a lower cap
passes `exec_initial`.

### The spawn gate's ceiling follows the subagent ceiling

The gate bounds how many MCP backend processes fork and initialize at once,
daemon-wide. With its old ceiling of 8 under a subagent ceiling of 32, a fan-out
the subagent cap admitted in full had its backend initializations queued behind
eight windows, so the gate, not memory, bounded how many subagents got started.
The broker therefore launches the daemon with `--spawn-concurrency-max` raised
to the subagent ceiling at launch (`slack/gateway_runtime/mcp_broker.py`), and
the controller's gate track uses the same figure (`gateway_runtime/admission.py`).
Both read that ceiling from CONFIG alone (`subagent_count_ceiling`: the explicit
pin floored at 3, else `agent.subagent_auto_max`), never from the subagent
manager and never through a host-memory probe: on the boot path the broker
starts before `_init_subagents` builds the manager, so a manager-derived figure
launched the daemon at the plain 8 while the controller targeted 32, and the
daemon clamped every raise back; and the boot path before readiness takes no
memory reading. The gate needs only the upper bound the resolved cap can reach,
which that figure is. Pinned by
`test_the_daemon_is_launched_with_the_subagent_ceiling_at_boot` and
`test_the_boot_path_sizes_the_gate_without_probing_host_memory`.
The gate still STARTS at `spawn_concurrency_initial`, still halves on critical
memory and on failing or slow inits, and climbs only on clean backend inits with demand
(slow start doubles its step, never its bar), so a 20-wide fan-out takes it past
8 within a few windows. Like every other `mcp_gateway` admission key the
daemon's ceiling is fixed at its launch; a later `max_subagents` change reaches
it at the next broker start. The host budget is sized from the machine (total RAM, clamped to a
container memory limit): a 16 GiB host derives a 109-process ceiling, above 20
subagents with five private servers each. Pinned by `test_subagent_memory_bounds_concurrency.py`
(`test_the_spawn_gate_ceiling_reaches_the_subagent_ceiling`,
`test_twenty_backend_initializations_run_at_once_under_the_derived_ceiling`,
`test_the_gate_track_climbs_past_eight_on_clean_init_evidence`,
`test_the_host_budget_admits_twenty_subagents_of_backends_on_a_16_gib_host`).

The degrade reason the gateway publishes to session health
(`_wire_overload_health`) keeps its closed set, but `adaptive_pause` and
`adaptive_probe` now come only from the spawn gate, since the exec cap is never
paused. Their Tasks Capacity card copy therefore leads with the lane's own
label, "Backend starts" ("Backend starts held to the minimum until this
computer frees up memory or load eases"), not runs. A paused gate still admits
its floor, so the copy says "held to the minimum" rather than "paused", which
would contradict the lane's own "Up to 1 at once". The pause and probe flags
sit on the `spawn_gate` cap source. The Degrade reason tip names the split:
Subagent runs are lowered only by work evidence, Backend starts also by low
memory or load.

### Growth ceiling: the user's pin, judged live

An exec increase climbs toward `user_max` -- the resolved `agent.max_subagents`
(an explicit pin, or `agent.subagent_auto_max` when it is 0) -- and nothing
else. No host prediction sits under that ceiling. The point of the loop is that
many sessions may ask for many workers at once, the controller admits them up to
the ceiling the user chose, the spawn floor admits each start only while memory
holds it, and the WORK signals in each 5 s sample -- attributable timeouts, slow
starts, fd and process exhaustion -- are what withhold the next increase or cut
the cap. Work that cannot be admitted yet queues on the manager and the spawn
gate; it is never refused for a guessed number.

The climb is bounded by `user_max` alone, not by a figure predicted from each
agent's peak memory and CPU: one build-heavy agent's burst would price every slot
at that burst and hold the cap down while the controller saw only clean samples. Memory
over-commit is the one unrecoverable failure and it is guarded live, once, where
the start is decided: the spawn gate defers every
start that would not leave `spawn_min_memory_gb` free after its own price and
the running agents' unobserved growth (`_startup_memory_reserve_gb`: a start that
has not settled -- the next one, a claim awaiting registration, a worker fewer
than two sweeps have measured -- owes the price it was admitted at, a dedicated
projection from the measured default or the learned settled RSS and never below
`agent.subagent_cost_gb`, or that less the process a shared start skips; never a
whole-run peak, in full until it settles; a settled worker owes nothing, since
its memory is already inside the free-memory reading; yielded parents included --
see `subagent.md`). The execution cap does not guard memory a second time: an
increase gated on the pressure line and a halving at the critical line were
count bounds on top of that floor, and they are what throttled one chat's
subagents behind another's. CPU over-commit only slows work, and slowness is
exactly the pressure the loop already backs off from. `compute_max_subagents`
is therefore not a memory figure at all: it is `agent.subagent_auto_max` as
written (3 when host memory cannot be read, because the floor then fails open,
and sized from host memory when `agent.spawn_min_memory_gb <= 0` turns the floor
off). The retired `agent.subagent_cpu_cost_cores` is ignored at load and
dropped on save (`_SECTION_KEYS_RETIRED`).

`probe_host` reads live signals only: free memory, process RSS, process CPU
seconds (for metrics only, never classified), fd count and the fd soft limit. It
loads no config and no learned-cost store on the worker thread.
`test_adaptive_policy.py::TestSlowStart::
test_no_static_host_prediction_sits_under_the_user_ceiling`,
`test_adaptive_controller.py::TestTick::
test_the_climb_is_bounded_by_the_user_ceiling_alone` and
`test_subagent_sizing.py::TestMemoryIsTheOnlyHostTerm` pin it.

This is what makes `max_subagents = 64` on a clear host start at 64, and on a
host short of memory run however many starts the floor admits, rather than a
number guessed before the work existed.

### Why the increase is not symmetric with the decrease

A decrease is multiplicative on ONE corroborated sample. With a flat `+1` per
`DEFAULT_INCREASE_CLEAN_SECS` (30 s) window gated on a flat
`DEFAULT_INCREASE_SUCCESSES` (20) completions, crossing a 64 ceiling from the
fresh-start `adaptive_initial` (4) is 60 windows: 60 x 30 s = 30 minutes of
perfectly clean samples and 60 x 20 = 1200 finished runs -- and at the floor,
`1 -> 2` costs 20 runs each executed ALONE, so a cap cut to the floor on a
transient lag spike stays there. The exec track now STARTS at its ceiling, so these rules matter only after a
cut, but they still close that gap without weakening any decrease:

- **slow start** doubles per 5 s window until this process has evidence the host
  refuses (its first corroborated pressure or pause);
- the exec bar scales to the cap (`min(increase_successes, cap)`), so a step is
  earned by one full wave of the cap being tested rather than by a constant that
  is cheap at 30 and prohibitive at 1. It is never above the old constant;
- fresh stream progress can earn one probe slot, so a long task need not
  finish before the next queued task can begin. Queued,
  parked, stalled and unstarted records do not supply progress evidence. An
  unchanged activity timestamp never buys another probe.

### Idle recovery: a cut the exec track earns back only under real load

Every increase rule above is earned on the exec track's own evidence -- demand
at the cap and completions. That evidence comes from two admission points on
the same effective cap: the `SubagentManager._agents` run table, and the runner
lane (workflow `ctx.agent()` calls, TaskRunner steps; the lane is bounded by the
effective cap, [taskq.md](taskq.md) § Runner adapters). A workflow agent holds a
lane slot and a sub-agent holds a manager slot, never both, so the two
populations are disjoint and nothing is counted twice. The lane folds its
occupancy into demand, its committed `done` settles (`RunnerLane.settled_ok`,
counted at the one settle choke point -- never a grant, fail, cancel, or a
claim-only container row that holds no slot) into completions, and a fresh
settle into progress; its session starts already feed `record_start`. So a
process whose load runs only on the lane can both CUT the cap and earn a step
back, under the same rules the manager's load obeys. The per-point at-cap tests
read the busier admission point, never the sum, so two manager plus two lane
runs at cap 4 earn nothing (neither point is saturated) while a point that is
genuinely at its cap still earns.

A cut is still evidence only about the load that was running when it fired, and
an idle process produces none of the evidence that retires it. Overlapping long
workflows that timed out while the lane sat otherwise quiet could leave the cap
low until fresh lane or manager load earned it back.

Idle recovery retires that stale evidence without trusting the host with more
than a restart would: after `DEFAULT_IDLE_RECOVERY_SECS` with no exec demand on
EITHER admission point and no work signal, the cap climbs `+1` per clean window
back to the fresh-start value -- the ceiling -- never past it. The next
corroborated work pressure cuts as before, and one work signal restarts the idle
clock; loop lag and memory do not, because the exec track does not read them.
Idle means neither point has demand -- live runner-lane load keeps the track out
of idle recovery, so under load a cut is earned back by the rules above.

### Accepted scope: one-way slow-start retirement

Slow start is one-way for the process lifetime after the first corroborated
pressure or pause. The controller then stays in congestion avoidance and earns
`+1` per clear window; only a process restart restores doubling. This is
acceptable because congestion avoidance still climbs, so the cap is not pinned.
The target defect is a cap that cannot climb at all, not slower growth after the
host has rejected doubling.

The gate track keeps the flat `increase_successes` and slow start does not ease
it: its counter is backend inits, which land far faster than runs finish. Easing
it would double the gate on a single init inside one clean window, and hand a
respawned daemon its capacity back for one success, against the restart-rebase
contract above. Slow start does double the gate's STEP once the bar is paid,
which is how a fan-out takes it from 4 past 8 toward the derived ceiling.

## Actuators

- **Execution cap.** `SubagentManager.set_effective_cap(cap | None)` sets
  `_adaptive_cap`; `_max_concurrent` -- the attribute every admission read site
  consults -- becomes `min(_user_max_concurrent, _adaptive_cap)`. `apply_limits`
  writes only `_user_max_concurrent` (the ceiling) and re-clamps. A raise pumps
  the queue through the staggered drain exactly as a config raise does, AND
  pumps the runner lane (TaskRunner steps, workflow `ctx.agent()` calls) through
  the manager's `set_cap_raise_listener` hook: that edge is the only wake for a
  runner waiter parked while the cap was `0`, because such a waiter holds no
  lane slot and nothing else will release one
  ([taskq.md](taskq.md) § Runner adapters). The two gates count their own
  occupancy under the shared ceiling; it does not bound their total. A cut
  admits nothing new and cancels nothing; `0` admits nothing (the controller no
  longer produces it: the exec track has no pause). `None` removes the bound.
  Applied synchronously at controller construction so the first spawn already
  sees the fresh-start cap -- the ceiling -- before the gateway's wiring pass,
  so that first application legitimately finds no lane hook and needs none (no
  waiters exist yet).
- **Spawn gate.** `GatewayManager.set_spawn_capacity(n)` sends
  `{"type": "set-spawn-capacity", "capacity": n}` on a one-shot control
  connection; gatewayd answers `{"type": "spawn-capacity", "capacity": <clamped>,
  ...gate snapshot}` after `admission.gate.set_capacity(n)`, or
  `spawn-capacity-rejected`. `None` (daemon down, rejected) leaves the value
  **pending** on the controller and it is retried on the next tick -- the
  controller never assumes a capacity the daemon did not confirm.

## Configuration (`agent.*`, all live -- no restart)

| Key | Default | Meaning |
|---|---|---|
| `adaptive_concurrency` | `true` | run the controller; `false` = user cap only, gate back to its initial |
| `adaptive_concurrency_mode` | `"aimd"` | `"fixed"` pins both caps (plain semaphore; the exec cap at its ceiling) |
| `adaptive_floor` | `1` | lowest exec cap under sustained work pressure (clamped 1..64) |
| `adaptive_initial` | `4` | **inert** (not flagged deprecated, see above): the exec cap starts at its ceiling. Kept on load and save |
| `adaptive_slow_start` | `true` | before the first corroborated pressure, double a cap below its ceiling per clear 5 s window instead of `+1` per 30 s; `false` = `+1` per clear 30 s window from the start, with the exec success bar still scaled to the live cap (`min(DEFAULT_INCREASE_SUCCESSES, cap)`) |
| `controller_sample_secs` | `5` | sampling interval (1..300) |

`adaptive_concurrency = false` costs the launch nothing, not even an import.
`slack.gateway` names `AdaptiveController` under `TYPE_CHECKING` only and imports
`adaptive.{controller,policy,signals}` inside `_start_adaptive_controller`'s
ENABLED branch — the `adaptive` package and roughly 15 ms of first-load work
(about 8 ms with bytecode cached) that the
gateway boot path would otherwise pay before the dashboard socket binds, on every
launch, for a subsystem the switch turned off (`AUTOSDE.yaml`'s
`no-new-work-on-gateway-boot-path`, clause 5). Flipping the switch at runtime
loses nothing: the disabled branch registers a `live.watch_object`
(`GatewayAdaptiveStart`) whose callback re-enters that same branch and takes the
import then. Shutdown's `adaptive_controller.register(None)` imports locally too
and is reached only past a live controller, so it is a `sys.modules` lookup.
Pinned by
`test_slack_gateway_overload_wiring.py::test_importing_the_gateway_loads_no_adaptive_module`,
in a subprocess because this suite's `sys.modules` already holds whatever else
imported it.

Memory thresholds are the advisory's own lines
(`resource_status.resolve_memory_lines`, critical not clamped to tight), so they follow
`resource_pressure_gb` / `resource_critical_gb` and their `_pct` pair; they shape the
spawn gate only. Each tick re-reads them off the loop (`_follow_memory_lines`), so a
total that moved without a config edit (the agents slice appearing) moves the gate's
lines with the posture's. The controller subscribes to all of these (bar the
inert `adaptive_initial`) through `live.watch_object` and
re-parameterises the policy in place (`update_params`): a lowered ceiling clamps,
a raised one does not lift the live cap (it is earned), and a mode switch to
`fixed` snaps on the next tick.

## Fixed tuning (`adaptive/policy.py`)

These are module constants, not settings. Tests and experiments may pass
`PolicyParams` and `Thresholds` directly without adding config keys.

| Constant | Value |
|---|---|
| `DEFAULT_DECREASE_FACTOR` | 0.5 |
| `DEFAULT_DECREASE_COOLDOWN_SECS` | 30 seconds |
| `DEFAULT_INCREASE_CLEAN_SECS` | 30 seconds |
| `DEFAULT_INCREASE_SUCCESSES` | 20 (exec: capped at the live cap) |
| `DEFAULT_SLOW_START` | `True` |
| `DEFAULT_SLOW_START_CLEAN_SECS` | 5 seconds |
| `DEFAULT_SLOW_START_SUCCESSES` | 1 |
| `DEFAULT_SLOW_START_FACTOR` | 2 |
| `DEFAULT_LAG_DECREASE_MS` | 250 ms |
| `DEFAULT_LAG_INCREASE_MS` | 100 ms |
| `DEFAULT_LAG_SEVERE_MS` | 2000 ms |
| `DEFAULT_TIMEOUT_RATE` | 0.2 |
| `DEFAULT_IDLE_RECOVERY_SECS` | 60 seconds |

## Visibility

`AdaptiveController.state()` carries the enabled flag, mode, effective exec cap
vs ceiling, the growth regime (`slow_start`), gate
capacity vs ceiling, the gate's paused/probing flags, decision counts, the applied and pending
actuator values, the last error, the last sample, and `recent_decisions`: the
last 32 cap-changing decisions, newest last, each with its wall-clock time,
action, reason, the caps the actuators confirmed after it (a gate update the
daemon did not answer shows the previous gate cap), and the loop lag of the
sample that produced it. `last_cut` is the decision that last LOWERED the exec
cap (action, reason, signals, the sample time `t`, and in `state()` its
`age_secs`); it is never cleared by an increase, so the answer to "why is the
cap low" survives both the holds that follow and the decision ring rolling
over. A clear hold's `reason` says what the next exec step waits for: the
ceiling, the idle clock ("idle; restoring toward 32 in 25s"), demand at the cap,
or the completions still owed; when only host-only evidence (loop lag, memory)
fired, the gate's hold is named instead. Cap decreases, pauses and resumes are logged at
WARNING (growth at INFO) so `gateway.log` keeps them. So that a throttled period's
end, and its length, are in that log too, the first cut or pause opens a period and
one WARNING closes it, `adaptive concurrency restored: exec_cap=N gate_cap=M after
Ss (before the cut: exec_cap=N gate_cap=M)`, when the policy's caps are back at the
values held just before that cut (a ceiling lowered meanwhile lowers the target; a
switch to fixed mode also closes it; with no demand left, a return to the policy's
start caps closes it too, since idle recovery restores only that far). A decrease or pause that loop lag caused ends
with `busy=<module.qualname>[ via <module.qualname>]`: what the loop thread was
running while the controller's timer was late. `adaptive/busy.py`'s
`LoopBusySampler` is one daemon thread, armed before each sample's sleep for the
sleep plus `lag_decrease_ms`; if the controller has not woken by then it reads the
loop thread's frame once, and the controller disarms it on waking. It names code
only (the innermost frame, and the innermost `kiro_crew` frame below a library
frame, each at most 120 characters), never a file path, argument or local value.
The walk stops at asyncio's `Handle._run`; with no `kiro_crew` frame inside the
callback the handle is running, it names that callback (the watchdog's
`stall_enrichment._callable_name`, attributes only), which is the only name a
native callback has.
A punctual tick reads no frame.
Session health publishes the same state (`slack/gateway_runtime/admission.py`):
the exec cap (`subagents`) and the spawn gate cap (`spawn_gate`) as cap sources,
and a degrade reason of `adaptive_pause`, `adaptive_probe` or `adaptive_decrease`
as a pressure source, so `dashboard/session_health.py` can name why work waits.
`resource_status.adaptive_state()` reads it from the registry and
`adaptive_summary_lines()` renders it at the end of the `resource_status` MCP
tool's report ("Execution cap: 64/64   MCP spawn gate: 4/32 (active)", the
gate's state in brackets -- `paused` or `probing` under severe host pressure --
then "Growth toward ceiling: slow start (x2/window)", the last decision and
its signals, throttled provider scopes, and the last five of
`recent_decisions` under "Recent cap changes"). While the exec cap is below the
ceiling and a cut is on record it adds "Last pressure cut: decrease 42s ago
(corroborated pressure: slow_keys,timeouts); signals: ..."). Only an exec cut
is on record: a gate cut or pause lowers no exec cap.

**The chat header shows a cut while it is in force.** `GET /api/spawn/adaptive`
(below) returns, beside the snapshot, a `throttle` reading
(`dashboard/handlers/spawn_resume.py::throttle_view`): whether a cut is in force,
the execution cap and the spawn gate each as `{cap, configured, cut}` (the gate
also carries `paused`), `queued`, the work the last sample saw waiting for an
execution slot, `running`, the work it saw holding one, and `recent_cut`, true
while the spawn gate is cut or while the last pressure cut (`last_cut.age_secs`),
or the last exec pressure (`exec_pressure_age_secs`, which pressure at the floor
or inside the cooldown still moves though it cuts nothing), is within
`RECENT_CUT_SECS` (10 minutes, a
display window, not a policy interval; a cut age the snapshot does not carry
counts as recent). A cut is a cap below the value a fresh process starts it at --
the execution cap below the policy's `exec_start` (the user's ceiling), the gate
paused or below `gate_start` (`spawn_concurrency_initial`). A gate below its
ceiling is not a cut, because the gate starts at its initial capacity and grows
from there. The Tasks & capacity card's "lowered" mark reads the same start
value: `/api/tasks/summary` publishes it as the gate lane's `start`
(`handlers/tasks.py::_lane_caps`, through the same `_start_caps` read), so a
gate between its start value and its ceiling is cut on neither surface. A disabled controller and
`fixed` mode answer `{"cut": false}`. The
dashboard's chat header (`components/ConcurrencyCutChip.tsx`) polls it every
15 s and, while `cut` holds, shows one chip naming the reduced cap as a limit
("up to 2 agents at once per lane, down from 8") beside the running count and
the queue, so the cap never reads as occupancy; the subagent manager and the
runner lane each hold to the cap on their own while `running` is their sum, so
the count reads "in all", linked to the Tasks & capacity card, with a
polite live region that announces the cut and not each move of the running or
queued count. The cap regrows only on demand at the cap or on idle, so steady
work below it keeps it lowered with no pressure left: once `recent_cut` is false
an execution-cap sentence leads with "Lowered limit" instead of "Under load",
and its hover title and screen-reader description (`hint_lowered`) name the
earlier load and how the limit regrows, not current load (the cap and the cut
verdict are unchanged). Next to it the open session gets a
marker when its own subagent starts wait for a slot under a cut execution cap; a
memory wait keeps the sidebar's memory wording instead. Both read the title row
as a container (`@container/chathead`), so they step down with the pane, not the
window: as the row narrows the chip's sentence gives way to the limit ("up to 2
at once", or "starting 1 at a time" for a spawn-gate cut), led by "Under load:"
or "Lowered limit:" where the row has room, then to the gauge alone, and the
marker folds away (the subagent progress bar and the sidebar row still count
the queue). The narrow form never shows a bare cap/configured pair, which reads
as occupancy, and carries no running count, since the cap is per lane and the
count is in all; it keeps its width, so the session title truncates instead of
the limit. A row that also holds the two-way channel-link chip shows the
sentence from a wider row and the limit only where it shows the lead. The
sentence stays the
link's accessible name at every width, and its numbers are formatted in the
active locale's numerals, as the narrow form's are. On a phone the title
row is not rendered, so the top bar's overflow menu carries the cut as a row
linking to the card, with the chip's hover reassurance (waiting work keeps its
place) as a visible second line, since a touch screen shows no hover title; its
trigger carries a warning-toned dot, and the bar holds the live
region. A read that fails twice renders through `ErrorNotice` on both
surfaces, in place of the chip and the menu row, and the phone trigger's dot
turns error-toned: the last good reading is
withheld once the failure is reported, so no surface shows numbers it cannot
confirm (withheld while the dashboard is disconnected, which its offline
banner covers).

**A tool server is not the gateway process,** so that registry is empty there:
`mcp_tools/spawn.py::_live_adaptive_state` falls back to `GET
/api/spawn/adaptive` (`dashboard/handlers/spawn_resume.py`), which returns
`{"adaptive": adaptive_state() or {}}`. Its own route under the `/api/spawn`
prefix, which is on `_MIXED_INTERNAL_API_PATHS`, so a loopback
`X-Internal-Secret` caller reaches it with no allowlist change.
`GET /api/tasks/summary` carries the same object and is deliberately NOT used
here: it is in neither internal bucket (and also lists per-task session keys and
lease owners), so reading it would 403 -- silently, since the fallback swallows
failures -- and leave the tool printing the ceiling it exists to replace. Every
failure on this path is logged at debug for that reason. Only when neither path
answers does the tool print `agent.max_subagents`, and then it is labelled a
ceiling rather than the cap in force -- the number a caller sizes a fan-out from
has to be the effective one.

**`kirocrew doctor` is another process outside the gateway.** Its overload
section prints the configured adaptive bounds, then reads the same `GET
/api/spawn/adaptive` snapshot with the local secret resolved for the
`127.0.0.1` listener it dials (over the gateway's unix socket when that file
exists, TCP loopback otherwise) and prints it through
`adaptive_summary_lines()` under "adaptive controller (running gateway on port
N)": the mode, both caps against their ceilings, the last pressure cut while
the exec cap is below its ceiling, the last decision, and the last five cap
changes, newest last. With no credential for the port nothing is sent; with no
answer, a refusal or a snapshot-less reply it prints one "not read" line naming
why, and none of those is a doctor issue, since the Connectivity section reports
a gateway that is down (`doctor_checks/workload.py::_doctor_adaptive_live`).

The two other places the model is handed a fan-out figure -- the spawn tool
descriptions (`mcp_tools/spawn_parts/schemas.py::schemas`, "You can run up to N sub-agents
concurrently", followed in both branches by the note that each start also waits
until host memory can hold it) and the `{{MAX_SUBAGENTS}}` prompt token
(`context_assembly/agent_spec.py::_resolve_prompt_templates`) -- read the in-process
registry only,
through `resource_status.adaptive_exec_cap()`, and never the loopback API: the
prompt token is resolved once per session -- a session start takes the reading
and the restore of the contract after compaction reuses it, unless the memo has
since evicted that session, in which case the restore takes a live reading and
the two renders can differ -- and `schemas()`
runs on the gateway's own discovery cycle as well as in a tool server. In the
gateway that read is the live cap (a disabled controller reports the user's max,
which is then the cap in force; its `state()` reads that max from
`SubagentManager.user_max_concurrent` on every call, because no tick refreshes
the policy's ceiling while the switch is off, so a live `agent.max_subagents`
edit shows at once; a cap of 0, which the controller no longer
produces, reads as unknown). Where it is empty the configured ceiling is printed
and labelled as one -- "N (configured ceiling)" in the prompt, "Your configured
sub-agent ceiling is N; the cap actually in force may be lower" in the tool
description. `resolve_max_subagents` never answers 0, so the figure is always a
number (`subagent_auto_max`, 64 at defaults where chats share an engine and 32
where they do not, though a KAS gateway whose engine cannot share keeps 64, on any host; 3 where host memory
cannot be read); "several" is left only for a config that cannot be loaded.
Pinned by `test_subagent_memory_bounds_concurrency.py::
test_the_prompt_figure_is_the_auto_ceiling_on_any_host` and
`test_the_spawn_tool_names_the_figure_and_the_memory_wait`.

Metrics: `kirocrew.adaptive.decisions{action}` (`metrics/events.py::ADAPTIVE_DECISIONS`)
increments once per decision that changed a cap or the paused flag; `action` is
the closed policy enum. Holds and fixed-mode ticks are not counted. Each tick also
records the process RSS and CPU-utilization histograms
(`kirocrew.process.memory.rss_sampled`, `kirocrew.process.cpu.utilization`;
`PROCESS_RSS_SAMPLED` and `PROCESS_CPU_UTILIZATION` in `metrics/events.py`).

## Learned throttle cap

`agent_budget.py` + `learned_throttle_cap.py`. The model account's per-account
rate limit is not readable by any client, moves, and is shared with every other
client on the same sign-in. What Crew does see is the throttle itself, so the agent
budget learns from it how many **agent turns** (`PRIORITY_CHILD` and
`PRIORITY_BACKGROUND`: sub-agents, task steps, workflow steps, dispatched workers,
cron and `_bg` work) run at once, and agent work past that count waits in the
budget's line, holding no session, in the line's own order. It is a gate in front
of the same line, never a refusal: nothing is dropped or failed by it.

| Rule | Detail |
|---|---|
| Off until needed | the cap is `None` until the first per-account throttle; admission is unchanged |
| Who it holds | agent turns only (`_held_back`: priority above `PRIORITY_CONDUCTOR`). A person's turns and a conductor's own are not counted and never wait, also one that joins the slot a pre-warm of its chat holds (`_claim_again`); a child its parent lends a slot to still starts on the loan |
| Free place | agent work runs one below the cap (`max(1, cap - 1)`), so a person's turn always finds a place on the account |
| Level | the cap an agent-side throttle set. A person's throttle cuts the cap to one below the agent turns running, at once, and leaves the level |
| What moves it | a throttle `throttle_teaches_cap` accepts: `KIND_RATE_LIMITED`, `AcpError.user_rate_limit`, no retry-after, and not one the request limit gate paces |
| Beside the request limit gate | while `agent.request_limit_gate` is on (the default), `acp/request_limit_gate.py` learns a cap from the same throttle and holds every Kiro prompt to it, so this cap learns nothing from that throttle: two caps would cut twice. The budget then only holds new agent turns until the gate's cool-down ends (the retry-after `taskq/adapters/acp_provider.py` gives the throttle). With the gate off, this cap learns as below |
| Decrease | the cap (or, with none yet, the agent turns in flight) times `DEFAULT_DECREASE_FACTOR` (0.5), floor 1, even when that is below the turns still running: the account limits how fast requests arrive, and a turn past it waits inside the engine instead of failing, so a cut to the turns running changes nothing. A further throttle moves nothing inside `DEFAULT_DECREASE_COOLDOWN_SECS` or while more agent turns run than the cap (the last cut has not taken effect yet), so a burst is one cut |
| Increase | `+1` per `DEFAULT_INCREASE_CLEAN_SECS` with no throttle, once `min(DEFAULT_INCREASE_SUCCESSES, cap)` agent turns ended since the last change and agent work waited on the cap (congestion avoidance), only back up to the level |
| Probe | at the level, with agent work waiting and no throttle for `PROBE_SECS`, the level rises by `PROBE_STEP` (2: agents run one below the cap, so they, not a person, meet a limit that did not move). The step never grows: the engine retries most throttles inside the model call and Crew hears only the ones it gave up on, so a quiet stretch is no proof of room |
| Retry sleeps | a held agent turn asleep before its own retry (`stream_and_collect`'s transient ladder, a sub-agent's in-turn ladder, a sub-agent parked on the dependency coordinator) is wrapped in `AgentBudget.off_cap`: it keeps its slot and session but does not count against the cap, and on waking it passes the cap again, ahead of new work. No new slot or session is ever taken for it |
| Parked turns | a held agent turn whose every open tool call has been parkable for `PARK_SECS` (the policy's `DEFAULT_INCREASE_CLEAN_SECS`) stops counting, keeping its slot and session; it counts again the moment it is not parkable, over the cap if need be. The session handle reports the state under the session's own key (`acp/turn_park.py`, `AgentBudget.note_in_tool`): a dispatch restarts the wait (the model just ran), and so does a call's end (a model step may follow it, even with calls left open; with none left the turn is not parkable). The model's text, kiro-cli's `tool_call_chunk` (the model writing a call's input), a native sub-agent's frame and the per-prompt clear make the turn not parkable. Parkable: a shell call, an MCP call (Kiro Crew's own `wait`, `ask_question`, `spawn_run` and `spawn_sub_agents` included: a Crew sub-agent holds its own counted slot), a named built-in, also while it waits on an approval card. Never parkable: a harness's own sub-agent call (`HARNESS_SUBAGENT_TOOLS`), any turn with a native sub-agent this prompt (`_native_child_sids`, the KAS roster), a built-in its harness never ends (`is_unterminated_builtin`), a call with no `toolCallId`, a nameless built-in, a tracker that evicted a call. Parking and a retry sleep are one state per held turn (`_Held.retrying`, `_Held.parked`, `_Held.counts`) moved by `_recount`. Tracked while the setting is on, cap learned or not, so the first throttle's base is the turns that count; with no cap admission reads no count and is unchanged. Only harnesses in `ACP_BACKENDS_LEARNED_THROTTLE_CAP` report. A parkable report naming a key that holds no slot, while the setting is on, changes nothing and is counted (`park_unknown_keys`); a `_bg` one-liner's handle names no key and holds no slot by design |
| Who teaches | every path an agent turn meets a throttle on calls `teach_from_throttle`: the chat recovery (`_report_throttle`, from both the retry arm and the after-output continue arm, `_on_acp_posttoken_transient`), `stream_and_collect` (workflow steps under `budget_key`, cron, background, task turns), a sub-agent's turn |
| Lift | no throttle and no NEW agent work waiting on the cap for `DEFAULT_IDLE_RECOVERY_SECS`: the cap is gone. An admitted turn back from its retry sleep and waiting on the cap (`ThrottleState.resumers`) may earn a `+1` but never holds the lift off (`note_pressed(admitted=True)`). The line's recheck timer (`_arm_recheck`) also runs while such a turn waits and tries the lift, so it lands on time even when nothing else asks for a place; the timer is armed when a turn parks and cancelled when no turn waits either way |
| Account | one cap, one hold and one line of returns per sign-in and harness (`fabric_engine_capacity.ThrottleKey`, `ThrottleState`): the sign-in is the spawn stamp of the turn's process (`learned_throttle_cap.throttle_key_of`, bound to the held turn once its session exists, `AgentBudget.bind_throttle`), so one account's throttle neither holds another's new work, retries or tool returns nor clears its cap. A session opened on another session's process carries no stamp: that process keeps the one its own chat's session loaded (`learned_throttle_cap.note_process_account`, noted at each claim), and `account_of` reads it there. A claim made while anything is throttled reads the live sign-in (`claims_fabric.claim_throttle`), which is the one its turn will run under. A sub-agent and a workflow run (`claims_fabric.child_throttle`) need no live turn of their parent: a sub-agent planned on its parent's process waits for that process's account, unless the parent is marked to restart; any other child waits for the live sign-in, or while nothing is throttled is counted under its parent's stamp. A shared sub-agent's slot is bound to its process's account once its session opens, answered or adopted late (`run_start._create_shared_session_impl`). The line's fair share (`AgentBudget._fairest`, the conductor holding the fewest slots first) picks only among claims that may start now: it passes over one its own throttle holds or its own limit does not fit, so a held account never takes the place of one that is not. A turn already waiting when the sign-in changes keeps the account it was queued with until it starts, and one queued by a session claim while nothing was throttled carries no account, so any account's later throttle holds it until that account has room; each such turn that starts is bound to its real account and lets the next one go (`bind_throttle` wakes the line). A stamp counts as the same account unless it is proven different (`identity_stamp_mismatch`), so an unknown account waits for every account's throttle and counts under every account's cap. A re-registered client is a new stamp: its cap is learned again. Status reads show the lowest cap. One gateway learns one cap per account; two gateways on one account each learn their own share from their own throttles |
| Other throttles | a throttle with a retry-after holds new agent turns for that long (at most `RETRY_AFTER_HOLD_MAX_SECS`); any other throttle, or every throttle with the cap off, holds them for `THROTTLE_HOLD_SECS`. The hold is the account's when the error names the account's own limit (`user_rate_limit`), else the service's: every account on the turn's harness waits, so another sign-in does not pass it. A quota or credit exhaustion is terminal and reaches neither |
| Harnesses | `ACP_BACKENDS_LEARNED_THROTTLE_CAP` (Kiro CLI, KAS; defined in `agent_sdk/backends_turns.py`, exempt from X-capture as a standard `session/prompt` JSON-RPC error): the harnesses whose frames carry the per-account reason. Any other harness never moves the cap |
| Switch | none of its own: on exactly while the runtime fabric is on (`edition_locks.runtime_fabric_on`) and the gateway runs a harness in `ACP_BACKENDS_LEARNED_THROTTLE_CAP` (`learned_throttle_cap.enabled_now`) (no setting of its own). Off there is no cap and no budget, and a chat turn's throttle reaches the adaptive controller only, as on main |
| Visible | one `learned throttle cap: A -> B agent turns (why)` log line per change; the budget's `queued (...)` line ends `held by <holder>` (`learned cap N with M in flight`, `a throttle hold` or `the width`, `AgentBudget._holder`), and while waiters remain its 30 s re-check writes at most one `agent budget: N waiting, held by <holder>` line per `WAIT_LOG_SECS` (60 s); `AgentBudget.state()["learned_cap"]`; `learned_cap_state()` carries `agent_in_flight` (what the cap counts), `parked` and `park_unknown_keys` beside it; with the Runtime Fabric preview on, `resource_status.adaptive_state()` carries `learned_throttle_cap` (off, the block is the controller's alone), so `/api/spawn/adaptive` and the `resource_status` tool's adaptive block print "Learned throttle cap" |

Known limits: the cap lives in memory, so a restart forgets it and the next throttle
burst teaches it again; two gateways on one account each learn their own share from
their own throttles; a throttle the engine absorbs by retrying inside one model call
reaches Crew as nothing at all (no ACP notice), so it teaches nothing. On a 1x300
fleet run Crew saw about one throttled attempt in ten; the cap therefore settles near,
not below, the account's limit, and a person's request can still meet the
throttles that happen before Crew hears one. A fan-out admitted all at once (64
sub-agents, a wide workflow) has only admitted turns waiting, so after a quiet
`DEFAULT_IDLE_RECOVERY_SECS` its cap lifts and is learned again at the next throttle
(model-free rows: 1.4 -> 2 and 0.4 -> 1.8 lifts per run). A small fan-out after a
throttle it did not cause still runs below its width until the lift: four or eight
sub-agents after another client's 30 s burst took about 338 s against 267 / 279 s (model-free)
with no cap.

It reuses the policy's decrease factor, cooldown, clean window, wave size and idle
recovery constants instead of running a second controller. What it cannot see: it
counts turns, and an engine may run several model streams inside one turn (its own
sub-agents, a workflow inside the engine); a turn waiting out a retry inside itself
counts while it waits. A tool that itself calls the model on the same account leaves
the count with its parked turn.

A parked turn coming back is held on KAS (the return gate). A KAS engine asks its
client for the `postToolUse` hooks list after every tool call and sends no model
request until it has the answer. The gate exists only with the runtime fabric on
(`edition_locks.runtime_fabric_on()`); with it off, no hooks are announced and a
list gets main's answer from the hook store (agent-host-contract.md). While this cap
is on, the handshake of a local KAS
engine no person waits on (`launch_fabric.no_person_waits`, the class its CPU weight uses)
announces `hooks: {enabled: true}` (`runtime_spawn_launch._with_return_gate`). Every
list is answered empty, and `executeHook` stays refused. The turn loop answers for the
turn it reads. The engine also asks when a background command of an idle session ends
and for the sessions it opened itself (a workflow's step, its own sub-agent), and waits
for the answer with no limit, so the runtime's reader answers those at once
(`acp/kas_unread_hooks_fabric.py`); nothing is held there. For an agent turn whose
last report took it out of a park, the `postToolUse` answer waits in the
line of its own account (`ThrottleState.resumers`), first in, first out (`AgentBudget.takes_return`), except that a
person's own sub-agent's return goes before every other held return. That is the
class its claim was made in (`PRIORITY_PERSON_CHILD`, which its spawn latched on
`SubagentInfo.person_child`; the budget keeps the key in `_person_children` while it
holds or waits for a slot). The parent's turn is not read. Among a person's
sub-agents, and among the rest, the order stays first come first served. The other
held returns each move one return place back, and an `off_cap` waiter keeps its
place, so nothing else waits longer. It waits while
agent turns are at the learned cap, or with no cap at the start width
(`learned_throttle_cap.StartWidth`). The start width is twice the most agent turns
in flight in a clean 30 s window, over the last 60 such windows. A throttled window
is dropped, and an idle one adds nothing, so the last width learned stays. It is
none (no hold) only while no window ever had an agent turn. The width is compared
with the agent turns in flight of a kind the gate holds (`ThrottleState.held_kind_agents`, the turns
whose return `takes_return` once took, `_Held.held_kind`), not with every agent turn: a
Claude Code or Codex worker on a KAS gateway, a turn on an engine not told hooks are
on, and a KAS turn of a kind the hold point lets go never fill it, so a held return
never waits on them. Turns held at the width
fill it, so each clean window doubles it until the first throttle, but never past
`START_WIDTH_CEILING` (336): 1,000 returns over 2 minutes would otherwise reach
about 1,000 in flight before any throttle. The learned cap then rules, and it is
not bound by that ceiling: it grows by its own increase and probe rules. Every
count these rules read is read with the parks swept (`_sweep_parked`),
so a hold never depends on a status read. A person's throttle
pauses the release of return holds only (an `off_cap` waiter keeps main's rule)
until that person's retry has run (a grant, then its release), at most
`PERSON_PAUSE_SECS`. A throttle is a person's when its key is marked a person's (`AgentBudget.is_person`): a
person's claim marks the key, and the mark goes only when the key's last claim ends
(`_forget`). So background work that still holds the key after the person's claim has
ended, whichever of the two claims came first, keeps the person's handling (the short
retry, and this pause with a person's cap cut in place of an agent throttle's lowered
level) until that last claim ends. Only three kinds are ever held: a sub-agent's or workflow step's
key (`runtime_spread.is_busy_key`), a session running the Bot worker agent now
(`kas_projected_agent == MATE_WORKER_AGENT`), or a work-item-bound session (a stat of
its binding, run last and in a worker thread, never on the loop, as a hook task: a Stop,
close or shutdown during it cancels it, so no hold follows; a Stop in the loop step after
it ends is read from the handle's `_cancelled` right before the hold. A close or shutdown
in that one step still leaves a hold, which the turn's end drops, `_forget`). The hold point asks the kind before `takes_return`, so a turn
of any other kind never joins the line or the width's count, and asks it only of a turn
`could_take` (memory only) says the budget could take: an agent turn back from a park
and not in a retry. A person's or a conductor's turn, and one that never parked, pays
no stat; an agent turn back from a park pays one, room or not, since its kind decides
whether it counts for the width. Every other turn, a person's own chat woken
by cron included, is answered at once. `RETURN_HOLD_MAX_SECS` is a stuck-line
detector, not a per-hold timer: when the line has let nobody go for that long, its
front return hold goes (walking past `off_cap` waiters, and even during a person's
pause), which counts as the line moving, so the next goes no sooner than one bound
later. The count starts when the first return hold joins a line that holds none. A
held workflow step can still reach its own 1,800 s send timeout and fail, as it does
on main through throttle retries. Stop, session close and
shutdown cancel it (`_cancel_hook_tasks`); the turn ending, as when its engine
exits, drops it (`_forget`). Every way out answers the list and lets the turn count
again, also when a cancel or the bound ended the hold in the same loop step as
another turn's release. While a list is held the stale-turn probe stays off
(`_no_tool_in_flight`); at the release it is armed as a call's last frame arms it,
with the idle clock starting at the release (`note_keepalive`). Other engines and harnesses get main's handshake, and there
a parked turn coming back cannot be slowed: when many return at once they all count
again past the cap and only new agent work waits. In a simulation of a throttled
account, not measured on a host (1000 parked turns released within 60 s), the next
300 s held up to 530 agent turns in flight against a cap near 32, and a person's
probe met a throttle on 6 of 10 tries with a first token of up to about 10 s;
nothing was lost there. The handle cannot see two things, and either leaves a
turn off the count until its next frame, so more agent turns run than the cap: a
call whose terminal frame never comes, and a model step that sends Crew no frame
at all. A park report dropped while the setting was off keeps that turn counted
until its next dispatch. A turn that ends while parked, or in its retry sleep,
adds nothing to the ended turns the cap's `+1` waits for.

## Dependency signals

Per-provider throttling stays in that provider's dependency channel: the policy
reports `throttled_providers` and the controller calls its
`on_provider_throttle(scope, count)` listener on every `record_provider_throttle`.
The `DependencyCoordinator` of [`taskq.md`](taskq.md) is the intended subscriber;
the controller itself never lowers a host cap for a 429. The agent budget's
learned throttle cap (above) is the one count a 429 moves, and it counts agent
turns, not host capacity.

## Tests

`test_adaptive_runner_lane_feed.py` pins that runner-lane load (workflow
`ctx.agent()` and TaskRunner steps) earns an exec-cap increase, not only a cut.

`test_adaptive_startup_memory.py` runs the real manager, durable pump, admission
guard and controller with virtual time, 0.25-second starts and five-second RSS
growth, under a cap of 64 the controller never moves. The floor's reserve, not
a count, stops the wave; a post-sample host-memory shock stops the drain at
once (nothing starts after it), and a shock inside the headroom the floor kept
leaves the floor intact -- a larger one is another application's memory, which
admission does not shed. Small cases cover unregistered claims, yielded parents,
shared sessions and observed RSS replacing reservations.

`test_subagent_memory_bounds_concurrency.py` is the acceptance map for memory,
not a count, bounding concurrency: 20 auto-sized spawns on a host simulated at
40 GiB all start, paced only by the stagger, with the real controller attached;
3 s of loop lag leaves both caps unchanged, and memory at the critical line
leaves the exec cap unchanged (the gate backs off); an explicit `max_subagents=3` still caps and the
child reserve still hands a yielded slot to the waiting parent's child; the gate
ceiling and host budget carry the fan-out; timeouts on two servers and fd plus
process exhaustion still cut the exec cap, a 429 still never does; the prompt
and spawn-tool figures are defined; the TaskRunner auto value is never 0 and a
non-positive workflow concurrency is bounded.

`test_adaptive_policy.py` (pure, injected timestamps): fresh start at the
ceiling (or a pinned `exec_initial`); the 10 -> 6 -> 4 descent produced by
`observe` under injected concurrency timeouts, the plain x0.5 descent to the
floor, minimum progress and the healthy-work bound; a single soft signal never
cuts, one slow server is not the host, memory and the gate's own failing or slow
inits cut the spawn gate alone and never the exec cap, loop lag (even severe)
moves neither cap and does not restart the gate's recovery clock, one slow init
is no evidence, a cut gate climbs back to its fresh
start with no demand, and nothing is sufficient alone for the exec cap; a
single provider's 429s never move either
cap but are reported; cooldown blocks a second cut and discards pre-cut
successes on the cut track only -- a gate-only cut with exec at its floor leaves
the exec completions counted, so the 20th completion afterwards still buys
exec its `+1`, and a pause / resume likewise resets only the tracks it moved;
a noisy lag series around the threshold never oscillates the gate, the gate's
increase side needs the hysteresis band and the exec track has none; +1 per
clean window with demand and successes, no demand no increase, the gate earns
on inits; the gate's pause -> probe -> resume with the exec cap untouched, a
probe meeting pressure re-pauses, one severe sample is not a pause;
the ceiling is never exceeded, a lowered ceiling clamps, `fixed` disables
adaptation; `TestIdleRecovery`: a cut cap climbs back one step per window to the
fresh-start value and stops there, an unreported gate probe resumes once idle
and clear, demand or a lone soft work signal restarts the idle clock, work below the cap
is not idle, a gate step on the same sample does not suppress the idle exec step due on it, and every increase names each track it moved (a gate step as its `spawn gate target X -> Y`, never under an exec note; `TestSlowStart` pins the doubled-gate variant), a cap already at the fresh-start value never drifts, and
`last_cut` names the exec cut behind a low cap, never a gate pause; `Decision.changed` and the snapshot shape. Those cases construct
their params with slow start OFF, because each one pins a congestion-avoidance
rule; `TestSlowStart` owns the other regime: doubling per window up to the
user ceiling with no static host prediction under it, free memory neither
braking nor cutting the exec track, one corroborated pressure ending
slow start for the life of the process (including pressure the cooldown only
holds, and a config edit that turns the key back on), a pause ending it too, the
exec bar scaling to the cap instead of a flat 20, demand and a clear sample still
being required, and the snapshot carrying the regime. `params_from_config` is
where the shipped default (slow start ON) is pinned. A daemon restart is
pinned on both gate counters: fresh failures after the drop still fire the
signal, and the gate cap owes only `increase_successes` fresh inits for its next
`+1` (11 samples at 2 inits per sample, not the 21 a stale base costs), rebased
onto whatever the fresh counter reads rather than onto zero -- while a sample
carrying no gate snapshot at all leaves the base alone, so a failed stats read
buys the cap nothing.

`test_adaptive_controller.py` (fakes for the manager and daemon, injected clock
and host probe): the fresh-start cap -- the ceiling, whatever `adaptive_initial`
says -- is applied synchronously; a decrease reaches `set_effective_cap` and
`set_capacity`; low memory moves the gate and never the exec cap;
the shaped descent is driven end to end by the controller; a gate value stays
pending until the daemon answers; a pause holds the gate at its floor and
leaves the exec cap; the ceiling is re-read every tick and a raise is followed; disabling
removes the bound and re-enabling restores the earned position; fixed mode pins
both caps; one full `tick` reads host, gate and manager runs without
double-counting; the hooks feed the sample; the area-L listener fires; the run
loop measures lag and survives a failing probe; the outcome classifier's
buckets; the real `SubagentManager` seam (min of user and adaptive, `apply_limits`
moves only the ceiling, a raise pumps the queue, `reconfigure` never shrinks the
ceiling to the bound); the gatewayd frame clamps and rejects; the manager
actuator's round trip; `resource_status` rendering and the registry; config
defaults, parse clamps and that every live path is a schema key; an idle
controller restores the cap after a cut on failing starts and `resource_status`
names the cut ("Last pressure cut") until the cap is back at the ceiling. The climb is
pinned to the user's ceiling alone: the sizing helpers are not consulted on the
way up and `probe_host` reads only live signals.
`test_mcp_core_more_coverage.py::TestResourceStatusTool` /
`TestLiveAdaptiveState` pin the tool's side: the live cap is reported when the
gateway answers, the in-process registry wins without a request, an unreachable
gateway labels the number a ceiling, and a gateway-owned block is not rendered
twice.
`test_subagent_config_hot_reload.py::TestCapChangeVersusAdaptiveClamp` and
`test_subagent_sizing.py::test_manager_effective_cap_sits_under_the_resolved_ceiling`
pin the seam from the manager's side; `test/metrics/test_business_counters.py`
pins the counter's owner and bounded attributes.

## Advisory health telemetry

### Live health telemetry

Each `AdaptiveController` sample now carries the active provider-session
count, the cron executor's queue depth, per-core CPU pressure, and the
probe's own observation timestamp. Cheap readers are wired at the gateway
composition root (`gateway_runtime/admission.py`); they do not create pools or
sessions merely to measure them. Readings the diag recorder and the process
gauges already publish (RSS, thread count, fds, the spawn gate's queue) are not
duplicated here: the sample keeps only what the two hypotheses below read.

`cpu_pressure` is the process's CPU share multiplied by the logical core
count, so `1.0` is one core saturated whatever the machine size: a GIL-bound
gateway burning one core of thirty-two reads `1.0`, not `0.03`. The
`PROCESS_CPU_UTILIZATION` histogram keeps its whole-machine share semantics;
the two are derived from the same reading.

`adaptive/signals.py` maps those readings onto the closed health signal set
`HEALTH_ACTIVE_SESSIONS`, `HEALTH_CRON_QUEUE`, `HEALTH_CPU`,
`HEALTH_LOOP_LAG`, and `HEALTH_SAMPLE_STALE` (`HEALTH_SIGNALS`). Missing
readings use the non-firing sentinel. A sample is stale once its age exceeds
`max(15s, 3 x controller_sample_secs)`, derived from the live cadence by
`HealthThresholds.for_cadence`, so a sixty-second cadence is not reported stale
between its own ticks. A stale sample suppresses both hypotheses.

The classifier exposes two bounded hypotheses: `cron_collision_suspected`
(cron queue signal plus CPU or loop-lag contention) and `renderer_suspected`
(active-sessions signal plus loop lag). `controller.state()` computes sample
age from its monotonic read time and returns it under `health` with the
signals and hypotheses, beside the raw readings under `last_sample`.
`resource_status.adaptive_summary_lines` renders them as the two `Health`
lines of the `resource_status` tool. The dashboard receives the same `health`
dict through `adaptive_state()`. No metric is emitted from them. These health
fields are advisory; they do not resize the execution cap, move the spawn gate,
or bypass corroborated pressure decisions.

### Measurement gates

Local integration tests prove live field population, state exposure, stale
sample handling, the rendered lines, and the unchanged AIMD path. Production
acceptance remains interactive loop-lag p99 < 250 milliseconds, session-start
queue p90 < 2 seconds, and no cold-wave regression in interactive TTFT p95
over a representative window. Use the health signals to confirm or reject the
cron collision and renderer hypotheses before adding any new admission,
priority, or schedule policy.
