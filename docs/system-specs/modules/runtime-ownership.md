# Runtime Ownership — Design Document

## Overview

One agent runtime is one operating-system process, and one process can serve
several sessions. Everything in this spec follows from that sentence. A pid names
a process, never a session, so any code that reads a pid to mean "this session's
runtime" is making a statement about the wrong subject as soon as a sub-agent's
session sits beside its principal's on one process: a teardown ends a neighbour's
live process, a retry budget is charged to a session that did nothing wrong, a
stall verdict is derived from a co-tenant's activity.

The model is three rules:

1. **A pool owns the process.** `runtime_ownership.RuntimeOwnership` places a
   session on a runtime and hands back a lease. A session never names a pid.
2. **Anyone who may end a runtime holds a lease; anyone who is merely using one
   holds a tenancy.** `runtime_ownership.RuntimeTenancy` is the second table,
   because the two claims are held by different parties and answer different
   questions.
3. **Exactly one function decides whether a runtime may die.**
   `runtime_ownership.authorize_runtime_kill` asks both tables and records who
   fired. Every other path asks it first.

What this spec owns: the two ownership tables, the kill gate, death
classification, the kernel-versus-registry reconciler, the pid-shaped guards, and
the asymmetries between platforms. What it does not own: the session registry and
the sweep that drives the cleanup tick ([session.md](session.md)), the eight-step
peer check on a shared pid ([dashboard-token-auth.md](dashboard-token-auth.md) §
*Unix-socket transport: kernel-attested `X-Session-Key`*), and the threat model
([security.md](security.md)).

`runtime_ownership` imports nothing from `kiro_crew`. It is a leaf on purpose:
`session_pid` is the pid-bookkeeping leaf and calls the gate, so an import in the
other direction would close `session_pid → acp → acp.runtime → session_pid`.

`session_pid` is a facade over sibling owners (`kiro_crew._facade_mirror`): every name still
resolves as `kiro_crew.session_pid.<name>`, and a patch through it reaches the owner that
reads the name. New work goes to the owner of its responsibility:

| Module | Owns |
|---|---|
| `src/kiro_crew/session_pid.py` | the reaper's passes over the tracking files (`cleanup_orphaned_sessions`, `_sweep_pid_entries`, `_periodic_pid_sweep`, `_kill_confirmed_and_writeback`, `_cleanup_orphaned_mcp_servers`, `cleanup_orphaned_session_roots`), the kill phase of the orphan sweep (`kill_orphan_mcps`), and the two tree kills that walk descendants through the ACP layer (`_kill_pid_tree`, `_kill_orphan_work_tree`) |
| `src/kiro_crew/session_pid_tracking.py` | `kiro_pids.txt` and `kiro_session_pids.txt`: paths, locks, reads, atomic rewrites, track and untrack (each entry is added through `atomic_write.append_line`, so an append a full disk cuts short is taken back; a last entry with no newline, left by a writer that died, is removed before the next one is added, since its pid may be cut short); the start-token and age probes; the sweep-protected pid registry |
| `src/kiro_crew/session_pid_harness.py` | whether a pid is a managed agent runtime, read from its command line (`_is_managed_agent_process` and the marker sets) |
| `src/kiro_crew/session_pid_orphan_scan.py` | the untracked-orphan predicates, the environ markers they read, the tracked-pid snapshot, the untracked-runtime report, and the find phase (`find_orphan_mcp_candidates`) |
| `src/kiro_crew/session_pid_provider_kill.py` | the synchronous teardown of a leaked provider (`_sync_kill_provider`: the gate, the commit, the identity-pinned group and descendant signals, then on Linux the leftovers of the root's session), the orphaned spawn-group signalling (`signal_orphaned_spawn_group`, `_signal_orphaned_runtime_group`), and `_tracked_child_has_runtime_identity`, the argv check that the vouched members of the ACP runtime's group signalling must pass, and so must a tracked `kiro_pids.txt` child reparented to a `systemd` subreaper in the facade's `_cleanup_orphaned_mcp_servers` |
| `src/kiro_crew/session_pid_orphan_kill.py` | the unreachable-gatewayd, browser-daemon and MCP-subtree orphan kills, and their security event log records |
| `src/kiro_crew/session_pid_mappings.py` | pruning stale `session_pid_<pid>` and `session_token_*` identity mappings |
| `src/kiro_crew/session_pid_rss.py` | a session tree's resident memory, and the leftovers of a runtime's session: processes in it that its live tree does not reach (`find_session_leftovers`), ended only through `platform_compat.terminate_pids_pinned` (`end_session_leftovers`). They are not runtimes, so no lease or tenancy covers them and the runtime gate is not asked; `session_cleanup_leftovers` decides when (after a recycle once the root is gone, or mid-turn behind `session.watchdog_end_leftovers_mid_turn`), and so do `AcpRuntime.kill`, `AcpClient.shutdown` and every other stop of a live `AcpClient` (`runtime_tree_kill.kill_ending_session_leftovers`: read before the kill, so the SIGTERM waits for it, and ended once the root is gone; on Linux a root with nothing outside its tree costs one `/proc` pass, which takes seconds on a gateway whose threads keep the GIL busy), and the synchronous teardown of an abandoned provider (`session_pid_provider_kill._sync_kill_provider`: read once its teardown is committed and its root verified, ended after the escalation) |
| `src/kiro_crew/session_memory_guard.py` | the host memory guard's pass at critical memory (`rfc-host-memory-guard.md` §4): which tool tree under a session runtime, or left running in its session or its own cgroup scope, it may stop (`scan`, `pick`: the largest topmost test-runner tree, else the largest shell-rooted tree, else the largest tree rooted at a marked tool command or an `rg` the engine runs (`TIER_ENGINE_CHILD`), first among the trees of a runtime whose scope is over its own `memory.high`; on the `fall` trigger `pick_growing`: the tree that grew the most in 1 s, never a runtime, the engine below it, pool spare, companion, in-flight launch, managed harness, MCP root or the gateway), and the stop itself (`stop`), only through `platform_compat.terminate_pids_pinned`, so Linux with `pidfd_open` only (`can_stop_trees`). It never ends a runtime, so no lease or tenancy is asked |

### What the model is made of

| Mechanism | Where it lives |
|---|---|
| The lease table, and a lease taken where a chat session joins the registry | `runtime_ownership.RuntimeOwnership` (main's table, defined in `runtime_ownership_leases.py` and served through the `runtime_ownership` mirror facade), `runtime_ownership.table()` (the table in use), `acquire_session_lease`; the runtime fabric's placement, spares and reaping are `runtime_ownership_leases_fabric.FabricRuntimeOwnership`, a subclass |
| The tenancy table, so a party that cannot hold a lease is still defended | `runtime_ownership.RuntimeTenancy`, `claim_runtime_tenancy` |
| The one gate, and the release-before-signal rule every kill path obeys | `runtime_ownership.authorize_runtime_kill`, `process_identity.release_teardown_lease` |
| One death classified once, read by every tenant of the process | `runtime_death.announce`, `caused_by_this_session` |
| The kernel compared against the registry, in both directions | `runtime_reconcile.RuntimeReconciler`, `session_scope_reap.instance_slice_pids` |
| One client-side identity ladder, and a pid mapping that records its tenants | `mcp_caller.resolve_own_identity`, `session_pid_sig.read_session_pid_mapping` |
| Liveness attributed per probe rather than claimed per module | `acp.liveness.LivenessOracle` |
| A cgroup scope named after the runtime that holds it | `sandbox.scope_unit_name`, `name_scope_unit` |
| A per-chat MCP copy's own scope, named at its start and stopped when it ends | `per_chat_copy.wrap_argv_for_copy`, `scope_unit_of`, `stop_scope` |
| Two counts of the pattern being removed, each allowed to fall only | `test/test_kill_chokepoint_ratchet.py`, `test/test_pid_reader_ratchet.py` |

## The model

### Leases

`RuntimeOwnership.acquire(key, session_key, spawn, cap=...)` returns an
`Acquisition`. Placement prefers the runtime this session key last landed on while
it is alive, of the start's class (a person's or a background engine) and has room, then any compatible runtime with room, then `spawn()`. The runtime it last landed on also needs fewer than `START_BURST` starts in flight, as any other does: chats that hibernated on one engine and come back together spread over engines instead of queueing on its one node thread (`_pick`).
Room means an entry not closed to joins (`RuntimeOwnership.close_to_joins` by pid,
or `close_runtimes_to_joins` for each runtime object a test accepts) with fewer than `cap` leases, AND that no lease on that runtime is this
session key's own (`_Entry.admits`). `close_shared_chat_runtime(provider, session_key)` closes the
process of one chat that must leave it: the owner's Bot restart
(`dashboard/crew_api_owner_bot_restart.py`) calls it before its Stop, so the Bot's chat
starts on another process while the chats still on the old one keep it. A chat with no
live engine leaves the process it was on last, while another chat still holds it. After
the Reload the restart ends the commands the Bot left on the old process
(`session_own_commands.py`, Linux): the processes that carry the Bot's own
`KIRO_SESSION_ID`, with all they started, and no other chat's. The engine's own
`session/close` ends them too, but not in an engine that has stopped reading. With the
runtime fabric on it closes the fabric's own lease row (`table()`), and a chat whose
`session/close` went unanswered still goes back to the engine that may hold its session,
closed or not (`_takes_back`). A runtime lives while at least one lease is
outstanding; the **last** release hands it back for teardown and every earlier
release only drops a reference.

**A shared process is recycled by draining, never by a kill that takes its
co-tenants down.** It is closed to joins, keeps its holders, and dies with the last
of them. The one exception is an engine that answers nobody ("A stuck engine" below). With the switch off that happens in one case, as on main: its tree is over the scaled RSS
ceiling (`session_cleanup_spare.rss_limit_for`). With the runtime fabric on there are eight cases:
a join's session start failed MCP init there
(`chat_share_fabric._close_poisoned`: one failed init left an engine failing every later
join, 213 and 192 in the 1000-worker run), unless the same server also failed on an
engine its own start founded within the last 10 minutes, which is a broken MCP
config, so the error goes to the chat and the engine stays open rather than every
next chat founding one that fails; a session start there timed out (an
`AcpRequestTimeout` marked `session_start_failed`, joiner or founder, no memo: a
SIGSTOPped engine took the timed-out session straight back on its resume, by its
sticky placement, and timed it out again); the engine could not read the
organization's settings (a `KasGovernanceOffError`, joiner or founder: until the
engine's own next read every session that starts there has no tools and fails too; each
chat that failed there is started once more, on another engine); the RSS case above (`rss_limit_for`;
see *An engine over its RSS ceiling* below); it is past its
`max_age_secs` (`FabricRuntimeOwnership._drained_for_age`, checked at placement, cheap
and without I/O); a co-tenant's `session/close` went unconfirmed
(`session_provider_shared.close_after_unconfirmed_close`), because that session may
still be resident and its returned lease frees no real room; or a mid-session MCP
sign-in whose link a live session was shown ended without success
(`kas_mcp_lazy_sign_in_fabric.close_after_failed_sign_in`, see acp-client.md), because
that engine keeps the client the authorization server may have forgotten and only a
new engine registers again; or a skill folder it has read was replaced or is gone
(`engine_skill_folders_fabric`, checked at each KAS placement for `~/.kiro/skills`,
`~/.agents/skills` and the chat folder's `.kiro/skills` and `.agents/skills`): KAS scans those
folders once for all its sessions and its watcher loses a folder that is deleted and made
again, so every later chat would keep the old list. A folder counts as replaced when its
device, file number or creation time differs from the one the first chat found there. A
folder that is gone counts too, because a chat placed while it is away would not see it
come back; one that appears later does not. Each case but the last counts once in `kirocrew.chat_runtime_share.reclaimed`
under its own `reason` ([metrics](metrics.md)); with the switch off only `rss` does. The subagent arm reads
the same fact with the fabric on only: a host with a close that ENDED unanswered takes no new shared
subagent (`_should_use_session_sharing_impl` reads
`runtime_session_registry.settled_unconfirmed_teardowns`). A close still on the wire
does not count: its session is leaving, and when 64 sub-agents leave one process at
once their closes queue. `session/close` is bounded by `_CLOSE_TIMEOUT` (30 s), not
the 5 s terminate bound, because KAS disposes the session's MCP servers before it
answers and answers one process's closes in turn. That bound holds only with the runtime
fabric on (`runtime_fabric_on()`, read when the close is sent); off, as on main, the close
waits the 5 s `_TERMINATE_TIMEOUT` (or a lower `_CLOSE_TIMEOUT`). The close of a session
whose record is to go has no bound but its engine's life, and no caller waits that long
([session](session.md), "Released KAS session records"). A KAS host is exempt from the
subagent-arm rule: under load a close outlives that bound while KAS still ends the
session, and the rule sent every later sub-agent to a process of its own.

**An engine over its RSS ceiling.** With the switch off, as on main, a judged reading
closes a shared process and each tick recycles one idle co-tenant: resetting all of them
would cost every chat a restart for a process that lives on while one tenant remains. With
the fabric on the engine is emptied (`session_rss_drain_fabric`), because no chat it moves
comes back to it (but for an unconfirmed close, below) and only its exit returns its heap:

- The first reading over the ceiling closes it to joins, one the settle rule leaves for the
  next tick and one of an engine with a single or only busy chats included
  (`note_reading`).
- A pass resets every idle chat that passes the tick's guards, and the last one's reset
  ends the engine. A chat with a background job or workflow running (the idle holds) stays
  until that ends, while the engine is at most twice the ceiling it was first read over:
  the ceiling falls with each chat moved and the heap does not, so by the current ceiling
  the last chat's job was stopped for memory the others had used. Past that size, and for a
  chat that had its engine to itself, the rules of the switched-off tick apply. A job
  that goes with its chat is named in the chat's notice (`jobs_cut`): the engine ends it as
  it closes the session, before the exit whose notice names running jobs. A pass
  starts no further such reset after `DRAIN_PASS_SECS` (120 s).
- A shared engine over its ceiling at two readings in a row is judged although a chat on it
  was just used (`settled_quiet`).
- Until the engine is gone or under its ceiling, the whole RSS tick runs at every wake of
  the cleanup loop (`POLICY_REFRESH_SECS`, 60 s) instead of every 300 s (`drain_pass`). An
  engine whose footprint is unsettled or held adds no such look.

So the idle chats of a full engine leave at the first look, or 60 s later when one was just
used, plus one reset each; one in use leaves at the first look that finds it between two
turns. A chat mid-turn at every look keeps the engine: nothing here ends a turn. The holds
of `session_rss_rebound` still apply to each chat, and the ceiling still scales by leases,
so the default 4096 MiB is 256 GiB for an engine of 64 chats.

**A session whose close went unconfirmed goes back to its engine.** The engine may still
hold it, and KAS refuses a prompt for a session another engine process holds ("loaded in
another program"), so a wake placed elsewhere would have its first send refused and wait
([error-handling](../common/error-handling.md#a-session-another-program-holds)).
`close_after_unconfirmed_close` records the session key and id on the
engine's entry (`FabricRuntimeOwnership.note_unconfirmed_close`), and `_pick` sends that
key's next start back there first, whatever closed the engine to joins, its start burst, its
age or its class, a new conversation included. The cap and the pool key still hold, a second
start of the session never shares its process, and the record lapses with the engine's end or
a later close the host answers (`_unconfirmed_teardowns`); then the chat is placed as any
other. No other chat joins that engine. On KAS its Tool Search list may be another than the
chat's, whose agent was switched in between (`kas_deferral_share_fabric.same_but_the_list`):
no other engine can serve the session, and a tool left off the list costs one request. A chat
that engine cannot take starts by its own list. A start that failed after its placement
(`ChatSharePlacement.abandon`) is judged the same way on every harness: a teardown returns
whether or not it was answered, so `teardown_confirmed` decides. A `session/load` its chat
gave up (`acp/abandoned_load_fabric.py`) counts the same until it settled and was closed: the
engine finishes it and then owns the session. It closes the engine to no other chat.

**A returning session's last engine is kept for 4,096 keys** (`MAX_LAST_ENGINES`). An engine
serves chats, steps and sub-agents for hours, each under a key of its own. Past the bound the
sessions longest off theirs are forgotten and placed as new ones, never one still on it.

**A stuck engine is ended, and all its chats go on elsewhere** (fabric on,
`acp/engine_stuck_fabric.py`). A frozen or deadlocked process never exits: the rule above
kept sending a chat back to one stopped with SIGSTOP, whose other chats kept it leased, and
11 minutes of Stop and send again brought no answer. So the runtime watches its engine
while it owes an answer (`runtime_wire` names every request and every cancelled prompt),
looking once a second. It judges the engine and never one chat: a line read for ANY session
starts it over, so a single cancel or close left unanswered beside 63 working chats ends
nothing. It looks once nothing was read for `QUIET_SECS` (5 s), or `PROMPT_QUIET_SECS`
(60 s) while all it owes are prompts nobody cancelled, sends KAS a request it refuses at
once (`PROBE_METHOD`), and has two verdicts:

| Verdict | Evidence, all of it without one line read | After an ask nobody answers |
|---|---|---|
| stopped | the engine's process reads suspended (`platform_compat_stopped`) at 4 looks in a row; every harness | about 9 s; about 64 s with only prompts owed |
| silent | the probe unanswered for `SILENT_SECS` (120 s), or for `FLAT_SECS` (30 s) in which its process tree used no CPU; KAS only | about 125 s or 35 s; 60 s more with only prompts owed |

- **What a busy engine shows.** It is not suspended, it uses CPU, and it has 120 s to send
  one line, the time a busy engine has to read its stdin (`_BUSY_READER_BOUND_SECS`). An
  engine whose one thread runs without a break for longer than that is ended: that is the
  worst case, and it cannot be told from an endless loop. The tree's CPU counts its MCP
  servers and commands, so one of them at work only delays the verdict. macOS has no
  reading of a tree's CPU, so there the silent verdict takes the 120 s.
- **A pause of the gateway or of the host is not silence.** A look counts at most two
  seconds, on the clock that stops while the host sleeps.
- **The watch is every chat's**, whoever asked first. So it keeps no class
  (`cpu_lane.outliving_task`, [acp-client](acp-client.md)), and neither does the reap of a
  dead engine below: no look of theirs waits for a person's turn to be built.
- **A model that thinks is not silence** either: the probe is answered meanwhile. While
  only prompts are owed the silent verdict needs an engine that answered a probe before,
  and a harness never measured to answer an unknown request (any but KAS) is judged by the
  state of its process alone.
- **What the verdict does.** It declares the runtime dead (`_mark_dead`), so each chat takes
  the recovery of a killed engine ("A death is a process event"): a running turn is queued
  again, a start in flight starts again, a stopped turn stays stopped.
  Its process tree, MCP servers included, is ended in the same step (next point), and
  `FabricRuntimeOwnership.end_stuck` drops the entry. A chat waits for the process's end
  before it is placed ("A dead runtime whose process still runs"), so no two engines hold
  one session, which is what the return to the old engine protects; that record lapses with
  the engine.
- **No command in the tree reaches its next step** (`platform_compat_tree_end`). KAS runs a
  command as `bash -c` in a session of its own, which no signal to the engine's group
  reaches, and a chat's teardown ends what is left one pid at a time, the innermost first
  (`_kill_escaped_children`): the `sleep` of `test; publish` ended, and the shell was
  already on `publish` when its own turn came (60 of 60 with one busy thread in the gateway,
  none of 60 without). So there is no SIGTERM and no grace here. The whole tree is stopped
  from the outside in, whatever group or session a process is in, with what a shell left in
  the runtime's session; then the death is declared, the kill gate is asked, and SIGKILL
  goes out from the inside out, all in one step of the loop, before any chat hears of the
  death. A stopped shell cannot act on its child's end. One group SIGKILL each would not do:
  a command may hold groups of its own, and an engine that ends first makes the kernel
  continue the stopped groups it orphans. Each signal is bound to a pid and its start id,
  through a pidfd where the host has one; without it (Linux before 5.3, macOS) the id is
  read again right before the signal, and the frozen parent keeps the pid from being used
  again. On Windows the tree is suspended and the runtime's own drain ends it. An ordinary
  shutdown keeps its grace and its order.
- **The retried turn is told** what became of its commands, as after every engine's death
  ("What a turn is told of its commands"). An incognito chat's too.
- **Every way back to an engine is covered by the ask it makes**: a return after an
  unconfirmed close, the sticky placement, a new chat, a warm spare, a wake from
  hibernation, a watchdog's reset, and an MCP change that reloads the session each send it a
  request, and the first of them left unanswered starts the watch.

Pinned by `test_engine_stuck_fabric.py` and `test_engine_stuck_kill.py`.

**Long turns spread by count.** A session that runs one long turn, a workflow step (`wf-pool:`, `wf:`, `wf-unpooled:`) or a spawn_run sub-agent (`subagent:`), counts against its engine for as long as it holds its lease (`runtime_spread`): an engine takes `BUSY_PER_ENGINE` (2) of them before the next founds another, up to `cpus // 4` engines of a key, and past that each joins the engine holding the fewest. 100 workers dispatched one after another otherwise landed 64 to an engine, whose node thread then left the next workers' MCP servers unconnected past the 180-270 s readiness bound.

**A busy engine takes no new person's chat.** A person's start that is not returning to its last engine skips an engine running `BUSY_TURNS` (4) or more turns and takes the next one with room, or founds one, because every turn of an engine runs on its one node thread (60 chats with 2,000-turn histories on one engine: first token p50 +0.7 s with 4 sending at once, +4.0 s with 8, +42 s with 60, against a process each). Idle chats do not count, so chats opened one by one still fill one engine to its cap. When no engine may be opened for it (`FabricRuntimeOwnership._person_may_found`: the engine ceiling, the processes a burst spreads over, or less than `ENGINE_COST_MB` of the agent budget's room), it joins the engine with the fewest running turns, then the fewest leases: this rule never refuses a start or makes it wait for a place. The return rules above and the start burst come first, a chat already on an engine is never moved, and workers, steps and background starts keep packing. The count is the runtime's own `_turn_active_sessions` (`mark_turn_active`), read in the same step as the choice (`_Entry.running_turns`): it includes a background task's turn and a turn waiting for an approval, and misses a turn still being prepared and work the engine runs outside a prompt. `join_place_free()` applies the same rule.

**An engine's JavaScript heap.** The chats of one engine share one V8 heap, which can fill while the host has memory to spare, and then all of them end at once: chats that each carried 100 screenshots ended an engine at the 56th of them, three runs of three. So a start passes over an engine whose heap could not hold one more session with every session on it running (`engine_heap_fabric.EngineHeap.admits`, asked wherever `_pick` asks for room: the return to its last engine, the first engine with room, a launch it waited on, `_joinable`, `join_place_free`), and takes the next or founds one. The estimate is `BASE_MIB` (230) + sessions x (`SESSION_MIB` 2.4 + `TURN_MIB` 12) + the history each carries, measured on KAS 0.66.179; it stopped every measured mix that ended an engine and lets 64 text chats fill one, so the cap of leases is as it was. A history is the part of the engine's own `messages.jsonl` after its last compaction, two bytes a character in a string that holds one outside ASCII; a file up to 1 MiB counts whole at twice its size, unread. The sessions counted are the ones the runtime holds (`_session_queues`, sub-agents included, and `_unconfirmed_teardowns`) and the starts placed there that have none yet (`_Entry.minted_at`; one whose session just opened counts twice until its start ends). The limit is what node gives itself: half the memory it may use (its own cgroup's `memory.max`/`memory.high` where lower than the host), at most 2 GiB, or 4 GiB from 15 GiB of memory on. No heap flag is added: the default holds 64 text chats ten times over, and an 8 GiB limit left up to 1.3 GiB more resident after a burst. `acquire(loads=...)` names the session a start resumes; `measure` reads the files in worker threads, so the choice reads memory only, and a file it cannot read counts as no history. A placement waits for the history its own start loads. The sessions already on an engine are looked at one look at a time, the next at the earliest 5 s after the last ended, and a placement waits for a look only during its first 0.5 s and then goes by the last readings: with the gateway's main thread busy, a look at a thousand sessions takes seconds. A look lists the engine's store (one folder a workspace) once and asks for each missing record by its path, because hundreds of opened sessions can wait for their first request with no `messages.jsonl` yet. A new engine's limit is read before the engine is published (`note_engine`), so the starts that waited on its launch are asked too. An engine nobody is on always takes a chat. A session that goes back to the engine still holding it is not asked. An engine that ends this way has its own reason (`process exited (...): the engine's JavaScript heap was full`) and one `outcome=engine_heap_full` line; `note_stderr` looks at each stderr line as it comes, because V8's native frames push the line that says so out of the 20 kept. Off, as on main, the reason is the exit status.

**An engine ceiling by host memory.** The start burst founds an engine for every `START_BURST` starts in flight, but not past `engine_ceiling()` engines of one key and class, launches included: `ENGINE_MEMORY_SHARE` (0.48) of host memory over an engine's one price (`agent_budget_price.ENGINE_COST_MB`, 384 MB), at least four (40 on 32 GiB, about 300 on 247 GiB). An engine with few sessions holds less, about 200 MB, so a full set of them takes about a quarter of the host. At the ceiling a person's start joins the engine, or the launch, holding the fewest sessions; a step or sub-agent that spreads by count joins the engine with the fewest that is not mid-burst; any other start (a worker, a pre-warm), and a step with no such engine, waits for a place, never refused. The ceiling counts engines open to joins (`FabricRuntimeOwnership._engines`): an engine closed to joins (any of the drain cases above) drains outside it, and its close wakes the starts waiting for a place, so while draining engines keep their last leases the live total can be past the ceiling. A 32 GiB Linux host at 2000 chats had founded 115 engines (23.8 GB) and the agents slice's `MemoryMax` killed 33 of them. On a host whose free memory is never read (macOS, `AgentBudget.unread_host`) no founding is charged to a room, so there the ceiling counts the engines of every key and class of the gateway together (`_at_ceiling`); at it a person's start is still never held, and a background start whose key has no engine it could join founds one at the budget's pace below, one a reading, since parked it could wait for good on engines whose holders wait for it (`_floor_past_ceiling`). `founding_room_mb` takes a due reading there too, although it finds no memory: with no claim or wake to take it, the held starts would look at one old reading for good.

**A founding priced on the agent budget's room.** Beside the ceiling, a worker's start founds an engine only while `ENGINE_COST_MB` (384 MB, the price of an engine wherever one is charged: a founding, a session on an engine of its own, the ceiling above; an 8 GB host's respawn founded KAS engines of 347-578 MiB, most near 510 within 15 s, with about two sessions on each that pay 128 MB of their own) fits the agent budget's live room (`AgentBudget.founding_room_mb`: the width less what is held), one room that session claims draw on too, across every key and class. A founding narrows the width (`note_founding`, below the floor if need be) and stays charged for `WARM_SECS`; one that publishes nothing gives its charge back. Past the room a start waits where it waits at the ceiling (the lease table refuses nothing), joining the engine with the fewest when it is a step or sub-agent that spreads by count, and looks again at any place event, an engine's end, or once the next budget reading is due (`reading_due_in`). A person's start is never held and is still charged; while the room is short a key and class with no engine a start could join (none launching, none with a lease free: `_joinable`) founds one, so held starts have an engine to join and starts that already hold slots behind full engines do not keep the room short themselves, but at most one such floor founding host-wide per budget reading, and none while the host is at or below main's danger line (`AgentBudget.floor_lost`, `fabric_engine_capacity.EngineCapacity`: main's own `resource_status.resolve_memory_lines`, so a figure set by hand counts as written and the shipped 2.0 GB follows the host's size; the room reads as none there too; Linux and Windows only, since macOS takes no available reading and keeps its floor) (keys grow with agents, workspaces, models and unique-key starts, so K of them wait about K x 30 s); a message cron run's start (`cron_wake_fabric.running`) may be that one floor founding also when its key has an engine with room, since main starts it at once; a floor founding that fails still spends that reading's; a start of a key with no engine to join, held by that one-floor pacing, founds anyway once held for `RuntimeOwnership.FLOOR_HOLD_READINGS` (40) readings, 40 x `LIMIT_TTL_SECS` = 1,200 s, which the ~31 s reading cadence makes about 1,209-1,240 s (a key that has an engine with room still waits on the room), at most `OVERDUE_FOUNDINGS` (4) of them at one budget reading. The reason is the 1,800 s start-queue cap, not the startup deadline: the held wait is paused queue time (below), and without the bound the 59th no-engine key would pass the cap and be ended. So with more than 40 no-engine keys and the room short, the keys past the fortieth found from about 1,200-1,240 s on, four a reading: founding all at once took the memory whose shortage had held them. About 19 readings remain before the start-queue cap, so some 70 such keys go in time, and the lease table refuses nobody. Every wait in `acquire` for a place (past the room, at the ceiling, on an engine mid-burst, `_wait_for_a_place`) is start-queue time: all three park in `_park`, which notes the wait for the chat's row ([session](session.md), *What a start waits for*) and counts each wait once, on every way out (woken, at its bound, cancelled, raised) and with or without a clock, in the turn's `start_place_wait_ms` (`turn_timing_fabric.place_wait`). A place event on any key wakes every parked start, so the log takes a start's waits summed, once, as it leaves `acquire` (placed, cancelled or raised): from `START_QUEUE_LOG_MIN_MS` (100 ms), one `session_cold_start stage=queue_wait queue=start_place wait_ms=... waits=<parks>` INFO line a start, as main's start permit logs one (`_log_place_waits`); a pre-warm's `wait_for_place_change()`, which no start is queued on, counts nothing. `acquire(clock=...)` takes the start's `on_gate_queued` / `on_gate_acquired` (chat sharing passes the provider's) and pauses the sub-agent start clock across each wait, so a held start is not reaped as `startup_timeout`; a start queued for start permits more than 1,800 s in all (`_START_QUEUE_MAX_SECS`) is still ended by the reaper as `start_queue_saturated` ("Never started: start queues saturated"), and its parent gets that failure. Waiting on a launch in flight is not paused: it is the founder's spawn, bounded by its own handshakes; each founding decision logs one INFO line `founding=<floor|priced|person|held|joined|released_floor|released_priced|released_bound> key=<digest> class=... room_mb=... after_mb=...`, the key only as a sha256 digest of its repr, never a field; a registration lease (keyed by its running runtime) founds nothing; with no free reading or the budget off nothing is held and no founding is recorded. A grant leaves `_held` only through `AgentBudget._pop_held`, which takes its warm charge with it (a top-up placeholder's moves to the claim that took its slot). On an 8 GB host about 20 reset sessions had founded 10 engines (4.7-5.3 GB) against 2,813 MB free above the reserve.

**People and background on their own engines.** A start a person waits on (`cpu_lane.PRIORITY` FOREGROUND, set by the session claim) is placed only on a shared process founded for a person's start, and a background start (a spawn_run worker, a workflow step, a pre-warm) only on one founded for background work (`_Entry.person`, `_Founding.person`, `join_place_free` too). One KAS engine answers every session's start and turn on one node thread, so a person's chat beside 100 starting workers waited 14 s for `session/new` and 13 s for its first event, against 3 s alone. People share their engines as before. The class is the chat's, not the turn's: a chat a person opened in the dashboard (`person_chats_fabric.is_person_chat`: USER origin, no creator, no app) takes a person's engine whatever turn starts it, at that turn's queue order, so a cron notification or a sub-agent completion that wakes a person's hibernated chat does not leave it on a background engine. The lease table asks by session key (`FabricRuntimeOwnership.is_person_chat`, bound to the dashboard's tabs at start), and the claim puts the answer in `cpu_lane.PERSON_PLACEMENT`, which the launch (`launch_fabric.no_person_waits`: the CPU weight and the park hook) and the pre-warm's prediction read too. A cron's own session, a worker an agent opened and an app's tab keep the class of the turn that starts them. A start for the dashboard owner about to type also takes a person's engine while its queue order, budget class and overdraft stay BACKGROUND: their return to a saved chat (`focus_resume`) and the respawn after their own `/clear` (`cpu_lane.PERSON_PLACEMENT`, set by the claim). On a chat no person opened, only the owner's focus and a person's typed `/clear` set it, one start per chat each; an agent's `/clear`, a bulk Resume and a restored queue entry do not. Every claim sets the flag, True or False, as it sets `PRIORITY`, so a task made inside a reopen's claim does not carry it to a later start. A pre-warm predicts its place (`join_place_free`, read before its claim) in the class its claim will place it in: `_eager_spawn` sets its own task's `PRIORITY` and `PERSON_PLACEMENT` from its start priority and `focus_resume` before it asks, so a person's reopen is never admitted as a join it will not make, nor waits for a founding permit it does not need. With the runtime fabric off (`edition_locks.runtime_fabric_on`) chats share only under main's ACP runtime sharing preview, and neither class nor founding acts, every engine takes the one `CPUWeight`, and a person's `/clear` respawn is scheduled as before (no `focus_resume`, `slash_commands._answer_slash_for_harness`); the owner's return to a saved chat keeps the `focus_resume` it always had.

**The table in use.** `runtime_ownership.table()` returns the lease table callers use,
chosen per call. With the runtime fabric off it is `RUNTIME_OWNERSHIP`, main's instance
of main's `RuntimeOwnership`, built at import as on main (pinned by
`test_runtime_ownership_table.py`). With it on it is one
`FabricRuntimeOwnership` per gateway, built on the first call; the switch is frozen at
gateway start, so a gateway uses one of the two for its whole life. Main's table
forgets a dead entry; only the fabric's reaps a dead runtime whose process still runs
and makes the next acquire wait for that reap, that of a session whose close the engine
never answered included.

**Warm spares.** With the runtime fabric on only (main's table has no spare, and with
the switch off `release` takes no `keep_spare`, `close_all` kills none and the kill gate
asks about none). When the last chat leaves a shared KAS process through the
provider's ordinary shutdown (`RuntimeOwnership.release(..., keep_spare=True)`), the
table may keep that process, started and signed in, with no lease
(`runtime_spare.keep`): the next chat with the same key joins it at once. Up to
`runtime_spread.spread_processes()` (`cpus // 4`, whether or not the start-place budget is
on) and at least three (`runtime_spare.LEAST_SPARES`) are kept, so the next burst of chats
joins that many started engines instead of starting each again. Past that number one ends:
one background work used before one a person's chats used, because a person waits for the
next start, and of two alike the one empty longer. Background work's own engine therefore
ends as it empties while a person's engines hold every place. A person's ordinary chat,
conductor and Bot chat have an engine each, which is why three are kept on a computer of
few processors too: the next ordinary chat finds its engine running after all of them and
their workers have ended, in whatever order. One
closed to joins (a process placed alone is), past its age, dead, not placed by sharing or
not KAS is never kept, and on Windows neither is one whose key names its folder
(`runtime_spare._holds_folder`): Windows refuses to delete a running process's current
directory, so a spare would lock the folder of a chat already closed. It is
killed after `runtime_spare.SPARE_IDLE_SECS` (600 s) with nobody on it, so cold idle
still reaches no agent process, and `close_all` kills the spares and keeps no new one
(`runtime_spare.kill_spares`): all at once, waiting for the kill of a spare whose timer
already fired too, and after the session map's last write and the session-end records, so
a caller's shutdown deadline spent on them loses neither. A spare is memory nobody uses, so
while the host is at or below main's danger line (`resource_status.resolve_memory_lines`, as
`fabric_engine_capacity.EngineCapacity.below_line` reads it; never on macOS, which takes no
reading) every spare ends: the host is read as the first spare is kept and then
every `PRESSURE_CHECK_SECS` (5 s) while one is, on a thread, one reading at a time
(`runtime_spare._look_at_memory`), so a last release never waits for it. Above the line they
stay their 600 s. Only a close keeps a spare. A reset whose session is
the last holder of its engine wants a fresh process (an RSS recycle, the circuit
breaker, a slot Reload, an idle-sweep hibernation), so it closes the engine to joins
before its shutdown (`close_to_joins`, when `lease_keys_on_pid` is exactly its own
key): `keep` refuses it, and the release ends it by `runtime.kill`, SIGTERM and then
the grace, before the reset's survivor check runs. Only those table paths, or a joiner
claiming it, end a live spare: the reset's `_pid_is_still_held` and
`authorize_runtime_kill` count it as held (`runtime_spare.spares_on_pid`). That covers
a spare kept by a close, and a reset that saw another holder which then left during
its shutdown. The owner's restart of a Bot whose last engine is now a spare closes that spare to
joins (`shared_with_others`), so the Bot starts on another engine. A SIGKILL of an engine still releasing a session's lease left an empty
lease lock, and the next engine refused that session for 30 s ("This session is loaded
in another program").

**One session key per process.** The allocator starts one session twice at once on
purpose — it carries a race budget, and a person's FOREGROUND claim deliberately
does not join a BACKGROUND start but cold-starts at its own priority — and both
starts resume the SAME persisted session id. On one process that id is a single
slot: the two `session/load` calls share `_load_replay_frames[sid]` and
`_session_queues[sid]`, so the load that reads the counter second finds no
replayed turn, calls `evict_session(sid)`, and removes the winning start's live
native session and its response routing while that start still holds its lease.
So the second start founds its own process, which is also what every start does at
`cap=1`. The exclusion is on the LEASE, not on the session: once the race loser
releases, that chat rejoins the runtime its history is on. Each start still mints
its own lease and is still releasable on its own.

`cap` defaults to `runtime_ownership.CHAT_RUNTIME_CAP`, which is **1**. At that cap
no entry holding a lease has room, so every acquisition spawns and every release
is a last release — byte-for-byte the unshared behaviour, with the claim recorded.

A chat start may pass a larger cap, and that is the one path that does: chat
runtime sharing, on when the `runtime_fabric` feature preview is
(`edition_locks.runtime_fabric_on`, read once at gateway start and frozen for the
process; an LTS build keeps it off), or, with it off, when main's `chat_runtime_sharing`
preview (ACP runtime sharing) is (`chat_runtime_sharing_enabled`). With Runtime Fabric on, that
preview is not read, and a KAS chat shares on
Crew's own engine, the one route every KAS spawn takes (`kas_route.OWN_ENGINE`). `acp.chat_runtime_sharing`
supplies what this module deliberately does not decide. `chat_sharing_ineligible_reason`
says WHICH sessions may share: the preview not turned off, a backend in
`ACP_BACKENDS_CHAT_RUNTIME_SHARING` (asked separately from the subagent
`ACP_BACKENDS_SESSION_SHARING`, because it is the chat teardown this membership
asserts is safe), on KAS an engine `kas_chat_sharing_ready` accepts, no session
environment, no working directory of its own (`session_mounts.confined`: a Crew API
conversation run in its own folder is refused `session_workspace`, with the fabric on as
off, because a shared process was spawned in another folder), persistent memory mode, an
origin in `SHAREABLE_ORIGINS` that the harness was recorded sharing (below; a dashboard
chat, a Bot's chat, a conductor and its workers, a cron run, whose forced end kills only
what the kill gate grants, an app's agent turn, a consolidation lane, or a workflow
step), and for a Bot (crew member) session a member record that can be read.
`ChatRuntimeKey` is the compatibility key they share ON. It carries the session's
trust scope, `(pool, Bot, memory store)`: the pool is the gateway's one sharing pool
(`share_principal_of` answers `POOL_PRINCIPAL` for every session, read once at the
start), the same for the owner and for every teammate Shared Crew admits, so a
teammate's chats share engines the way one person's chats do. A process-level spawn
input that differs still splits the pool (every other field of the key). A session its
edition hides or seals a directory for (`SandboxPolicy.session_masks`, either list) also
carries its session tree (`mask_tree`, main's `share_tree_root_of`): the masks are the
process's, resolved once for its founder, so it shares only inside its own tree, as on
main. That holds for every way onto a process: a live one, a launch in flight and a warm
spare, which the table matches by the same key. The public edition masks nothing, so the
field is empty there. The Bot and
store come from the session's execution record (`member_scope_of`), read for every
session: a chat that is no Bot's still names its store, so off KAS chats on two stores
never share, and an unreadable record is a store no other session names. Every session
on one process can read the process's environment and scratch, so co-tenants can present
one another's stub tokens. On KAS
(`BOT_SHARING_BACKENDS`, `trust_scope_for`) the Bot and store slots are left empty, so
Bots and stores share a process: each `session/new` carries that
session's own agent, MCP array and stub token (its memory stub, App tools and member
dispatch resolve as that session), its own member projection, and its permission
requests route back by `sessionId`; the sandbox was never a boundary between one
operator's Bots (`memory_stores` is a readable leaf, `sandbox_leaves.py`). A
process-level input that differs between Bots (Tool Search, a bound profile's env, a
harness pin) is still keyed and splits the process. Every other harness keeps the Bot
and store in the key, because a mirrored host confirms a member projection against the
process's own member flag. Background work done for one chat (a one-liner or
`background_turn` naming it as `crew_log_session_key`: a title, a summary, its memory
consolidation and the skill candidates that turn extracts) runs on that chat's own
process (`acp.person_background`): `RuntimeOwnership.join_holder_runtime` leases the
runtime the chat holds a lease on, only when the runtime's trust scope is in the pool
`share_principal_of` names for the chat, and only when main's background backend for
the turn is KAS. The task gets one fresh background-agent session with an empty MCP array, which
is destroyed with its record when the task ends, and the lease goes back (the last
holder's release ends the process). The lease counts toward the engine's cap while it is
held, but it is no start in flight and leaves the cap of the engine's last placement: a
background session has no MCP server to connect, which is what `START_BURST` guards. A `background_turn` there first runs the `_bg`
path's after-start tool-free read and rewrite gate, judged for the background agent
(`agent_specs.session_spec_declares_zero_tools`), and destroys the session when it is
not confirmed. Any other case, and any failed start or check, takes the
gateway-wide `_bg` runtime as before; work for no one chat (tips, skill dedupe) stays
there. The fabric table's `FabricRuntimeOwnership.lease_keys_on_runtime` names the
key of each live entry that holds a lease on one runtime object; a mid-session MCP
sign-in reads it to tell an engine every lease of which is in one pool
(`acp.kas_mcp_lazy_sign_in_fabric`, see acp-client.md). On KAS it leaves out the agent, its
spec generation, the model and the effort, which KAS takes per session. On Linux a KAS
key also leaves out the work directory: each session sends its own folder as
`session/new`'s `cwd`, and with the runtime fabric preview on its payload (spec, spec
gates, steering, hooks consent, project MCP holds, sub-agent targets) is built from that
folder (`AcpRuntime._kas_custom_agents`), and its provider reports that folder as
`_work_dir` and `cwd`, so a restart, a new conversation or a run-directory reclaim acts
on it. With the preview off, as on main, a session on a runtime started in another
folder (a sub-agent sharing its parent's process, `agent.session_sharing`) takes its
sub-agent targets, skills, spec gates and the scheduled batch's stale check
(`person_turn_reprojects`) from the runtime's folder, and `_work_dir` is the runtime's;
its `cwd`, and the folder its hooks fire from (`kas_hook_checkout`), stay its own. The
OS sandbox hides the same credential paths whatever the folder, so the pool's
sessions in different folders share one process. On Linux it covers only the paths
that exist at the spawn, and a mask covers what was there then, so the key carries the
credential folders and files the session's tier hides that exist now, each with its
device, file number and creation time (`hidden_credential_paths`, in `sealed_paths` on
every shared harness; `~/.ssh` at the strict tier and the stores the gateway's environment
moves out of the home are among them, one inside the session's own folder named with
that folder as given, since the spawn may leave it to the agent there: that engine serves
that folder only). After a first `docker login` makes `~/.docker`, or
`git credential-store` puts a new file in the place of the hidden one, a new chat starts an
engine that hides it, and the chats already open keep theirs, as each keeps its own
process with sharing off. The one per-folder OS rule, the
read-only seal on the folder's existing project MCP files, is made once at spawn, so the
key carries those files as `sealed_paths` and a folder holding one shares only with
folders whose sealed files are the same. KAS also takes kiro-cli's
`chat.enableCodeIntelligence` and `chat.enableKnowledge` once, at `initialize`, from the
founder's folder, so the key carries the session's own folder's values as `kas_chat_flags`
and a folder that turns one off shares only with folders that do too. Known limit: the founder's
spawn reads its folder's values again instead of taking the keyed ones, so a `cli.json`
edited between placement and spawn starts the process on the other value, and later
sessions whose folders match the key join it. macOS keys the folder: a delegated runtime is
bound to one folder by descriptor, and Seatbelt seals absent names too. Windows keys it as well: an engine shared across
folders ran in its founder's folder and kept it from being deleted, or its Bot from
being removed, until the last chat of every other folder closed. Two folders are two
engines there, and an engine ends with the last chat of its folder. On claude it
leaves out the same fields (`CLAUDE_PER_SESSION_FIELDS`): the spawn reads none of them,
and each session writes its own settings seed and envelope from its own agent and
model, after the spec freshness gate for its own agent (`ClaudeHarness.prepare_session`).
Only a harness whose founder's spec decides the process's tool surface keys the spec
for it (`keys_tool_surface`, KAS), and with the runtime fabric on it keys the list that
spec leads to instead (*Chats share by the Tool Search list their engine is sent*, below).
A Bot worker whose spec is keyed takes a process of its
own, because the Bot's own file, merged into its spec per session, is not a key field.
`chat_runtime_cap`
reads `agent.chat_runtime_sharing_max_sessions` (0 is no cap; clamped to 0..512),
forced back to `CHAT_RUNTIME_CAP` whenever sharing is off. With sharing off the
paragraph above is the shipped behaviour exactly. With the runtime fabric on and no
number stored the cap is `FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS` (64), through
`limits_off.unless_unshared`; main's default is 10, read only under main's ACP runtime
sharing preview, and 1 (`CHAT_RUNTIME_CAP`) without it. That cap is how far one engine's
death reaches. Each chat on the engine with a turn in flight recovers as on a process of
its own, through `acp_recovery._on_process_died`, as on main: the prompt again, verbatim,
when the turn showed no token and no tool call, else the check-first connection-lost
continuation. A session still being built
on the engine when it died sent nothing: the claim starts it once more, on another engine
(`claims_fabric.get_or_create`, on the mark `ChatSharePlacement.abandon` sets), and a
second death reaches the caller as on main. So one death re-sends up to 64 steps at once, where a death
on main without its preview re-sends one. The `spawn_run` sub-agents of those chats run
on the same process (`limits_off.PARENT_PLACES` lifts main's bound of 8 a parent), and so
do the workflow steps a chat places there (up to 8 a chat, `workflows.shared_nodes`); they
hold no lease, so 64 counts leases only, and they die with it too. A person's start and a background start take engines of separate classes
("People and background on their own engines", above), so a worker engine's death does
not reach a person's chat. An engine founded for people's starts still holds up to 64
chats of the gateway's one pool, the owner's and every teammate's alike, so its death
interrupts each of them that has a turn in flight, and each recovers as above. Each
chat has its own connection to a remote MCP server, and so its own `Mcp-Session-Id`
([acp-client](acp-client.md), "A chat has its own connection to every remote
server"), and the OAuth client that connection registered. When the server has forgotten
that client, a mid-session re-sign-in over that connection reuses it and is refused
(seen against a stand-in sign-in server; the link's routing is acp-client.md's
mid-session sign-in), while a chat that joins the engine later registers again, as on
an engine of its own (run on the same stand-in). With the fabric off a chat whose own
engine outlived the server's memory meets the same refusal (read, not run).

Who shares: every caller of the gateway takes the one pool (`share_principal_of`
answers `POOL_PRINCIPAL`), with Shared Crew on or off, and app turns, consolidation
lanes and workflow steps are shareable origins as chats are (`SHAREABLE_ORIGINS`) on a
harness in `ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS`.
Nothing splits the pool by person or by app. A stored
`agent.chat_runtime_sharing_isolate_people` is an unknown key: it loads without an
error, is kept on save as main keeps any unknown key, and nothing reads it.

With Shared Crew's fair admission a start runs in its person's cgroup slice. An engine
other chats may join is launched in the gateway's instance slice instead, whoever founds
it (`chat_share_fabric._in_instance_slice`), so one person's memory ceiling never ends a
neighbour's turn. An engine under a key nothing can match (`_place_alone`) and one started
after a refusal serve one session and keep the person's slice, as on main
([shared-crew](shared-crew.md), "Containment").

**The session verdict.** `fabric_session_verdict` (fabric-only)
holds one placement's facts in `SessionFacts` and answers three questions from them:
`join_refusal` (why the session keeps an engine of its own), `http_replace_scope` (which
MCP entries the HTTP front may replace) and `may_hibernate_early`. It adds to the checks
the callers already make and replaces none of them. The share placement
(`providers.chat_share_fabric`) asks `join_refusal`, and a sub-agent or a workflow step
asks the same question through `child_may_ride` (below). The idle sweep
(`session_hibernate`) asks `may_hibernate_early` and the HTTP front's session setup
(`fabric_runtime_session_setup`) asks `http_replace_scope`.
The share placement reads the facts off the event loop, since an edition's masks may read the
filesystem, keeps them on the provider for that one placement, and reads them again
whenever it reads the other keyed inputs again (an **eligible sharing** chat start,
below). Each fact has one owner. The share
placement owns `masks` and `engine_native`, which decide joining; the HTTP front's
session setup owns `registry_declared` and `org_rule_start`, which decide the HTTP
scope; the idle sweep owns `resumable` (`session_hibernate.resumable`), which
decides early hibernation. An owner that
does not fill its slot leaves it `None`, and no answer changes on it. Today
`facts_at_placement` fills `remote_workspace` and `bound_work_dir`, main's
`session_environment` and `session_workspace` refusals, `hard_limits`
(`dashboard.shared_crew.hard_limits`, read fresh as a launch reads it, an unreadable
config counting as on: `shared_crew_hard_limits`, because hard mode promises each turn
its person's slice and a shared engine runs in the instance slice), and `masks`: masks that cannot be
read refuse (`session_masks_unreadable`: the session starts its own process, where the
spawn's own resolution refuses it as on main), and masks that were read key the tree
(`mask_tree`, above). It fills `engine_native` too: whether the engine starts MCP servers
itself for the session, which refuses (`session_engine_native`). A remote workspace also holds a session to the ordinary idle timeout. The HTTP scope is
`none` under a declared MCP registry, `control_plane` for a chat whose other servers were
handed back to the engine, and `all` otherwise. No fact names a person. Every join refusal code is a metric reason
(`metrics.chat_runtime_share.FABRIC_REFUSAL_REASONS`); `test_fabric_session_verdict.py`
reads the codes from the source, so a code missing there fails.

**Chats share by the Tool Search list their engine is sent**
(`acp/kas_deferral_share_fabric.py`). KAS reads `toolSearch` once per process: a second
`initialize` and a session's own settings change nothing (run on 0.66.179). Its never-defer
list decides only which granted tools are described up front; a session's catalogue holds
its own agent's tools whatever the list says, and a tool left off the list costs a request
to load. So one engine serves several agents when its list *fits* each: it holds every tool
the agent's own engine would be sent, and no other
tool the agent reaches. Reach is the spec's `tools` read by the engine's own matcher, never
a server's name, and takes in every agent the spec's sub-agent tool may start there. An
agent file that cannot be read, or a `*`, reaches everything, so only its own list fits.
A chat is therefore shown the tools its own engine would show it, on every engine it wakes
on and whoever spoke first after a restart: a conductor and an ordinary chat, whose job
tools differ, run on two engines.

- **Groups.** The user's installed agents are split by that rule into groups whose joined
  list fits every member (`groups`), in a fixed order: the default agent first, so that an
  agent that fits its list and another lands with the ordinary chats. An agent that
  fits nobody keeps its own list. Three kinds are never in one group: agents that name the
  `tool_search` loader (their list is their job tools), agents that defer behind the
  engine's own loader (`acp/kas_engine_loader.py`), whose engine hosts no sub-agent, and
  agents whose tools are all up front, which every agent's are with Tool Search turned off.
  The default agent shares with agents that reach none of its job tools, a worker with a
  Bot's worker, and neither with a conductor. An installed app's agent shares with the
  default agent: Kiro Crew gives it the loader (`acp/kas_app_loader.py`) and lists for it
  the default agent's job tools it reaches (`_app_tools`), on whatever engine it runs. An
  agent of another folder (a Bot's, a work
  folder's) takes the first of these lists that fits it, else its own. The groups are made
  again when a
  starting agent's own list or reach is not the one they were made from. That pass
  reads each agent file once and asks what every agent shares (the gate's host rows, the
  settings files, the sub-agent preview) once, and an agent whose inputs did not change
  keeps its last answer. The gateway makes them for dashboard chats in the background once
  it has started (`kas_engine_native.warm_tool_lists`), so the first chat finds them; a
  failure there leaves the pass to that chat. The last four passes are kept, one per
  setting and kind of chat.
- **The key.** Its agent field is empty and its spec field holds the settings the engine is
  sent. A start takes its group's list when an engine with room has it, then the list of
  another running engine with room that fits, then its group's list again, under which the
  lease table founds an engine or has the start wait. Room is the table's own rule
  (`FabricRuntimeOwnership.keys_with_room`), the bound on servers still connecting
  included, so chats of one group opened together spread over engines, and once those have
  connected a later chat goes back to the first. An agent that is installed, edited or
  removed makes another joined list, and engines on the earlier one serve on. A spec that
  mounts no tool, and an app's agent in a required run, which runs without the loader, keep
  their own agent and spec keyed.
- **A conductor another session opened.** Its list also holds `work_report`, the tool it
  hands its result in with (`_report_tool`), so such conductors share an engine with each
  other and not with one a person opened. Who opened a chat is read from its tab
  (`person_chats_fabric.is_dispatched_chat`, asked by session key through the lease table).
  The answer holds for the chat's whole life, a restart and a reopen from history included:
  the service refuses a conversation whose requests open with other tools than it began with.
- **Checked where it is used.** The fit is asked on the spec as it stands before the
  placement, after it, and at the handshake. A founder whose spec moved in between sends its
  own list. An engine sent anything but its key, in either direction, is closed to joins.
- **Children.** A sub-agent or workflow step rides its chat's engine only when the list
  shows it no tool up front that neither its own engine nor its chat's own would
  (`child_outgrows`); a deferring engine still takes none. On the engine of an agent that
  names the loader every one rides: that list is a few job tools, and an engine of the
  child's own costs more.

Pinned by `test_kas_deferral_share.py`, `test_kas_deferral_groups.py` and, for every ordered
pair of the shipped agents, `test_kas_deferral_loader_agents_fabric.py`.

**An engine that starts MCP servers itself.** Crew scopes the servers it sends per chat
(`acp/kas_mcp_session_scope.py`). A server KAS starts from an `mcp.json` file, or from
its mandatory list, carries no scope, and KAS runs one process for every session of an
engine that asks for the same server in the same folder, so two chats on one engine
would drive one browser. `acp.kas_engine_native.engine_native` answers YES when
`ASBX_KIRO_MANDATORY_MCPS` names a server; when the session's agent opts in to
`mcp.json` or its file keeps the earlier behaviour (the `optedIn` and `legacy` fields of
its settings stamp) and Crew cannot declare the servers it reaches there itself (next
paragraph); or when an agent its native sub-agent tool can start does. A target
Crew registers is judged by its own stamp fields. With no `availableAgents` list the
engine's own roster answers: an agent it loads from disk carries no stamp, and the engine
starts the `mcp.json` servers for it whatever its file states, so one such agent on disk
is enough. A listed target Crew would refuse to register counts too. An input that cannot
be read counts as YES; an agent no file defines counts as NO, since its start is refused.
Only KAS is asked: every other harness answers NO and keeps main's seam for its own
servers. A registry-class `mcp.json` entry is no condition of its own, because the engine
does not start it while the opt-in is off. None of the agents Crew ships answers YES.
The spec is read at the admission, and again after the acquisition when the keyed inputs
are (an **eligible sharing** chat start, below); the agent budget charges such a session one
slot, not an engine's weight, because the claim is granted before the agent file is read.

**Crew declares an agent's `mcp.json` servers** (`acp/kas_file_servers_fabric.py`). For an
opted-in or legacy agent the projection puts each file server the agent's `tools` reach in
the agent's own block, through Crew's launcher, and the entry then reads as not opted in.
Each server so gets its session's scope as any declared one does, one process per chat, and
the engine starts none. The tools are the ones the engine's own start gives (compared on
0.66.179): a file server the `tools` do not reach gave the agent none, and a file's
`disabledTools` go into `excludedTools`. An agent that reaches no file server shares with
nothing declared. It is all or nothing: when one reached server is not Crew's to declare the
entry stays as it is and the verdict is YES. Those are a server with a `cwd` or with a
reference in `command`, `args` or `url`; a remote one the header bridge would not carry the
same way, one that signs in among them; a registry entry; one of Crew's app servers; one the
chat's own folder states, which is held until the person approves it there; and any server
when a settings file cannot be read or declares `powers`. The verdict and the projection ask
one rule. An edit of the file reaches the chat at its next session or MCP re-injection.
The declaration is also what keeps the engine from starting the server. The one load that
drops an agent's declarations, the one that parks a re-opened session in the start agent
(`kas_start_agent.parking_load`), names no tool, so it reaches no server.
Pinned by `test_kas_file_servers.py`.

A sub-agent and a workflow step take their parent chat's engine without a placement of
their own. When other chats may be on that engine, `child_may_ride` refuses it when
`engine_native` is YES for the parent or for the child, and the child starts on an engine
of its own, as main's does for every child of a chat on a shared process. Then
`ride_refusal`, which asks it, refuses an engine where web servers hold every place
(`StartLoad.web_places` below): the child's start waits for Kiro Crew's own web servers and
would fail after 180 s. A sub-agent then starts an engine of its own, and a step is placed
like a chat, on an engine with a place. On an engine
that serves the parent's chat alone every child rides, as on main. The run reads the
child's agent file off the event loop before it plans its start
(`turn_session.start_kwargs`, `shared_nodes`); a spawn that is only being priced has not
read it and is priced as sharing, and the start then takes a dedicated start's weight
(`_ensure_dedicated_start_priced`). `spawn_continue` needs no question: a continued run is
a kept run, which never shares. Pinned by `test_kas_engine_native.py`.

**A chat on a shared engine whose agent turns to such servers.** A config change is
applied at the session's next turn ([acp-client](acp-client.md), the MCP re-injection).
On a shared KAS engine that turn first reads `engine_native` again, and only it, off the
event loop and before anything is closed (`acp.engine_native_leave.settle_engine_native`).
NO goes on as main, but for a chat with no live work whose web servers would find no place on
the engine (`lacks_a_web_place`: the count a start is placed by, `StartLoad.web_places` below,
less what the chat itself asks for there). The load connects each of its servers again, so its
turn would wait minutes for Kiro Crew's own; it leaves as the first case below describes, and
the next start finds an engine with room. A chat that has answered nothing on this engine yet
stays: its start was placed by that count, so one turn never leaves twice. A chat loaded again
counts there from the moment its load begins, as a start does (`waits_for_a_web_place(begins=True)`,
`loaded_again`), since KAS lists none of its servers before that load is under way. So of many
chats loaded again in one second, some open another engine also where every server is healthy,
once their remote servers together ask for all 16 places. Two kinds of chat load on an engine
with no place left and wait there for Kiro Crew's own servers: one that must stay
(`_must_stay`: a Slack or Discord chat, or live work) when a config change loads it again, and
one with sub-agents attached whose message is edited and sent again, because its fresh
conversation opens on the process they run on (`swap_conversation`). On YES or an unreadable
answer:

- **No live work: the chat leaves.** The session is closed with its record kept and the
  turn raises `EngineNativeLeave`, an `AcpError` marked `session_unknown` whose
  `session_lost_reason` is `engine_native_leave`. The lost-session recovery
  ([session](session.md)) resets the provider, which returns the lease, and runs the
  turn again; that start reads the same agent file, is refused `session_engine_native`,
  opens an engine of its own and loads the same session id. Nothing swaps the runtime
  inside the provider, so its lease, its shared mark and its hibernation limit are the
  ones a normal start sets. On the dashboard the leave does not spend the turn's one
  lost-session retry.
- **Live work: the change applies in place.** Live work is attached sub-agents,
  background work its harness launched, a KAS background job that runs or whose wake is
  on its way or unread, an armed monitor loop, a remote workspace or an injection on its
  way (`session_hibernate.holds_live_work`, bound to the lease table by
  the dashboard; nobody to ask counts as live work). An MCP server that may keep state is
  not, though it holds a session through the idle sweep: the re-injection's own close and
  load start it again on either engine. Nothing is queued and no turn runs on the old set: main's
  close and load run on the same engine, so a server the change removed or muted is gone
  in that turn, and the servers the engine would start itself are held back
  (`engine_native_deferred`, kept on the engine's harness by session key). While it is
  set `kas_projection.project` stamps the agent and every registered sub-agent
  `optedIn: false` and `legacy: false`, drops the shadows Crew declared for those
  servers, and denies the sub-agent tool each agent the engine loads from disk itself
  (`kas_engine_native.without_engine_servers`). They start at the session's next
  placement, on its own engine. A session whose surface does not re-run a lost turn (a
  workflow step, a consolidation) takes this arm too.
- **The close goes unanswered.** The engine may still hold the session, and KAS refuses
  its prompts from any other engine, so nothing is loaded elsewhere:
  `close_after_unconfirmed_close` closes the engine to joins and records the session, the
  turn is refused with the change still pending, as main refuses one it could not
  compose. A later turn asks for the close again. A new start (a restart whose own close
  went unanswered too) goes back to the same engine although `session_engine_native`
  refuses a shared one: `resolve_chat_share` passes that one refusal when the lease table
  sends the start to an engine that may still hold the session
  (`FabricRuntimeOwnership.resident_engines`, `goes_back`), and the placement reads both
  again before it confirms. The engine's own servers are held back there from before the
  load is projected (`engine_native_leave.hold_back`, the mark above), so the session's
  `engine_native` fact is NO for its sub-agents. A change such a chat meets there while the
  close is still unanswered (its first turn may bring one, `http_rule`'s hand-back) is
  applied in place, so its turns are not refused over and over. Once a close is answered,
  the next start opens an engine of its own. An engine that ended, is full or has another pool key takes
  nobody back, and the refusal stands.

Pinned by `test_engine_native_leave.py`.

`limits_off` names the memory and concurrency limits the fabric lifts:
`memory_gate` (no sub-agent memory floor, lane share or memory-pressure hold),
`task_steps` (no memory-sized cap on a task run's parallel steps; an explicit
`taskrunner.max_parallel_steps` stays), `ledger_items` (a conductor's open-item cap),
`sessions_per_creator` (no `session.max_per_creator` cap on one creator's live
sessions), `live_slots` (the 500 live-session ceiling), `parent_places` (main's bound of
8 sub-agents on their parent's process), `start_places` (below) and `host_memory`
(what a memory reading refuses, defers or sizes: the critical-posture admission,
the pre-warm allowance, the agent budget's macOS reading, whose width there is the
machine's, the recall child) only keep a
host's memory and sharing made them redundant, so they are lifted by default
(`limits_off.OFF_BY_DEFAULT`; the owner's decision, 2026-11-27: one conductor runs 1000 workers
and more, none refused) and
a gateway whose chats do not share keeps them; the agent budget, the cgroup memory
and task ceilings and the host memory guard keep a host up and stay on. Windows keeps
`host_memory` in force (`limits_off.HOST_MEMORY_LIFTS`): past the commit limit any
process's next allocation fails there, the gateway's included. Who may share a process
is not one of them. The start-place budget (`limits_off.START_PLACES`) is
off by default (the owner's decision, 2026-11-26): no chat start waits for a place, and a new
process is still bounded where it is made, by the runtime spawn admission.
With the runtime fabric off, `limits_off`
lifts nothing, as on main, and `unless_unshared` returns the number main reads. What the
fabric adds (the agent budget, the CPU lane, the start burst, the start pause) is no
limit here: it runs only with the fabric on, and nothing lifts it. Main's code asks
whether a limit is lifted in one place, `edition_locks.limit_lifted`, and each limit is
in `DELETED_AT_GRADUATION` or `KEPT_AT_GRADUATION`: whether main's code for it goes once
the fabric is the only path. The default lifts apply only on a gateway whose chats share processes, by positive identity (`limits_off._backend_shares`: `agent.acp_backend` in `chat_runtime_sharing_fabric.SHARING_ON_BY_DEFAULT`, and the placement, `chat_sharing_ineligible_reason`, lets a default worker share: a persistent local dashboard chat with no Bot, on the engine the last KAS start found, none yet counting as sharing; so sharing or the harness switched off, or a cap of one session per process, keeps main's limits, and a structural refusal, `limits_off.STRUCTURAL_REFUSALS`: `agent.mcp_registry_mode` or an engine below the sharing floor, keeps only the count lifts, `limits_off.COUNT_LIFTS`: sessions per creator, live slots, open items, task steps, with the memory guards on, the agent budget pricing each session as an engine of its own; where chats share nothing, `limits_off.unless_unshared` also puts back the counts set before sharing: `session.max_per_creator` 50 and 32 open items per conductor, a number the owner stored winning); a gateway on Kiro CLI, Claude, Codex or any other process-per-session backend keeps main's limits, and so does a session on such a backend that arrives on a gateway whose chats share (a Bot pinned to Claude, `spawn_run backend=codex`, a crewmate pin): each guard it passes judges its own backend (`limits_off.arriving`, set by the session create, fork and revive verbs, the batch dispatch's seat check, the sub-agent spawn gate and its pressure hold, a chat's per-process cap and an engine launch's scope and xdist cap), the lift stays only for a backend in `SHARING_ON_BY_DEFAULT`, and an arrival never adds a lift the gateway does not make. A session the placement refused (`fabric_session_verdict.join_refusal`) keeps main's limits on a sharing backend too, because it runs one engine alone: the start hands its refusal to the process it spawns (`chat_share_fabric.carry_refusal`), so that engine's scope gets main's automatic `MemoryHigh` and its children main's xdist cap, and `turn_class.own_scope` prices a session with a working directory of its own or a remote workspace as an engine. Under Shared Crew's `hard_limits` that is every session, so the gateway itself reads as one whose chats do not share (`_backend_refusal` answers `shared_crew_hard_limits`, from the adopted config): no default lift applies. Main's bound of 8 sub-agents a parent stays lifted for it (`PARENT_PLACES`): they run on the engine it already has, and the ninth would start another. Every such block is synchronous or awaits only a thread hop, and the arrival empties when it ends, so a task, timer or thread copy started inside reads the gateway's answer; with the runtime fabric off it sets nothing. Main's slot counts, read for a Claude Code or Codex arrival on such a gateway, count only the sessions that are main-capped themselves, judged where the create runs them (their own pick, else their Bot's backend or the gateway's: `worker_mcp_selection.counts_against_main`, a lookup that raises counting the session), so a Claude worker is refused at main's 500 live slots and 50 per creator beside any number of KAS sessions; the per-creator count is gated on its own cap's lift, so an owner's stored `session.max_per_creator` counts every session as main does, and lifting `live_slots` alone does not change it. A KAS arrival counts every session and meets neither lifted cap. A limit sized for the whole gateway (the agent budget's width, the pre-warm allowance, the cached critical-posture verdict) reads `limits_off.gateway_lifted`. A default lift of a limit with a setting of its own yields to a value the owner set that differs from today's default: `session.max_per_creator` to one written in `config.json` or `config.local.json` (`limits_off.lifted_unless_set`), and `agent.spawn_min_memory_gb` to the floor the spawn gate prices from (`KiroCrewConfig.load()`, judged by `gate_execution.floor_lifted`; an unreadable config keeps the floor). Every home holds the whole default set it was written with, so a stored default is not a choice. An earlier default a home holds (`session.max_per_creator` 50, `agent.spawn_min_memory_gb` 4.0, `agent.chat_runtime_sharing_max_sessions` 10; a home main wrote stores 50, and it refused a conductor's 51st worker) is retired once at load by its `config.superseded_defaults` row, 10 and 50 at the first load whatever the harness (a broken `config.local.json` or a data home that cannot be written defers it), so on a gateway whose chats share what `config get` shows is what is in effect (where they do not, 64 and 256 are shown while one process a chat and 50 a creator run, as on a fresh home). A number written back afterwards means itself; on a home that never held 10 or 50, a hand edit or approved pending edit of exactly that value is removed at the next load, while `config set` and a Settings save keep it ([config](config.md#auto-adoption-and-the-line-it-does-not-cross)). With the Runtime Fabric off, the default, every default lift is off and main's limits hold; chats share processes only if main's ACP runtime sharing preview is on (`chat_runtime_sharing_enabled` reads both switches), and otherwise run one process per session. `START_BURST` stays on: it makes no
start wait either, it sends the next start to a new engine once 4 are starting on
one. With it off, 100 chats started about 25 at a time on each of 4 engines, one
node thread took 50 s to connect their MCP servers (first token p50 83 s against
69 s), and engines that busy were the ones a stdin stall declared dead.

A dashboard pre-warm (`dashboard/chat_turn/eager_spawn._eager_start_place`) follows
the same rule. `RuntimeOwnership.join_place_free()` answers whether a live shared
process, or a launch in flight, has room at the cap its placement used (where the key holds
the folder, macOS and Windows, only one in the pre-warm's own folder, and everywhere only
one on its own harness); when it does, the pre-warm takes no `_eager_spawn_sem` permit and no place in the pre-warm
population cap (a session on a shared runtime costs no process of its own). A
pre-warm that would found a process waits for one of the two permits at its start
priority instead of being skipped, and goes without one as soon as
`wait_for_place_change()` reports a shared place. A person's own message never
waits there: their turn starts the session, and the queued pre-warm stands down.
The answer is not per key (the dashboard cannot build a runtime key), so a pre-warm
predicted to join that founds after all is bounded only by the spawn admission.

An **eligible sharing** chat start takes its lease in
`providers.chat_share.ChatSharePlacement.place` (with the runtime fabric on,
`providers.chat_share_fabric.ChatSharePlacement.place`, a class that inherits nothing
from main's, so main's class and its resolve step can go without touching it; the
fabric's own sharing names are in `acp.chat_runtime_sharing_fabric`), before the provider exists,
because there the placement decision and the spawn are one act — a decision taken
after the spawn could only register a process that already exists. It hands the
lease to `AcpSessionProvider` as `runtime_lease`, so `acquire_session_lease`
finds one held and returns. Five inputs a running process cannot shed (the agent
spec generation, the account era, the governed sandbox tier, the
SSH_AUTH_SOCK-forwarding consent and, with the runtime fabric on, whether the session has
masks) are keyed before the acquisition and re-read
after it; a mismatch releases and retries on the fresh key, and a joiner also
passes the fork-governance admission the founder passed inside `spawn()`.
With the runtime fabric on, one trip to a worker thread reads the rules that refuse a start
and every keyed input but the account era (`resolve_chat_share`), the facts that keep a chat
off a shared engine last. A start that joins a running
engine within 50 ms of that reading goes by it (`_READING_HOLDS_SECS`, about as long as a
second reading takes) and asks for the account alone and, in a Coder workspace, whether the
engine holds its variables as the owner now allows
(`ssh_auth_sock_consent.coder_env_outdated`, [security](security.md)); what else changes
within them counts from the next start on. Every other start reads everything again after the acquisition: one
that anything held for longer (its own preparation, a place, another start's launch, the end
of its own dead engine, the table's look at the histories, the account's store), one that
launched the engine, and one whose first placement moved. So a setting or an agent's file that
changed while a start was held counts. On codex the key
also holds `agent.codex_external_sandbox`, read and re-read the same way, because Codex is
told at spawn whether to offer the mode. At most
`START_BURST` (4) starts are in flight on one process, a founding included: a KAS
engine opens every session on one node thread, so a burst of chats on one process
waits for each other's starts (16 chats on one engine: first token at 55 s against
29 s with a process each). A start counts from its lease until the provider's
session is up (`RuntimeOwnership.mark_started`, called by the cold start once
`create_session` returns), or `START_BURST_WINDOW_SECS` (600 s) at most, and a
release drops it too. A burst is spread across processes up to `burst_processes()`
(`max(2, cpus // 4)`) of one key and class; past that an arrival waits, up to the window, for
a place to free on one of them (`_wait_for_a_place`: woken by `mark_started`, a
release or a founding's end; it counts only its own class's processes, so a person's
start never waits on background starts) instead of founding one more process per four
arrivals. A later arrival fills them up to the cap.
A start also waits behind few enough MCP servers (`engine_start_load_fabric`): it goes to
an engine where at most `SERVERS_AHEAD` (36) are still connecting.
KAS rebuilds a session's tool list, context estimate and search index on that one
thread each time one of its servers connects, and nothing merges those rebuilds: a
chat with 28 servers of 15 tools kept the thread busy 4 to 5 s, so seven such chats
opened together waited for each other. At about 0.14 s a server, 36 are about 5 s.
Servers that start slowly hold the next chat up longer than that: KAS connects four at a
time for all the sessions of a process, so a chat that joins behind 30 servers of 3 s each
has none of its own tools for 25 s. So a start also passes over an engine where its servers
would wait more than 5 s for a slot, at the speed the ones ahead came up so far
(`StartLoad.queue_secs`). Servers that hang and leave a slot free hold nobody up.
Web (`url`) servers are not in that estimate, because KAS queues them apart. It connects 16
at once for all the sessions of a process (`WEB_SLOTS`), and Kiro Crew's own servers, which
every chat's start waits for, are among them. One that accepts the connection and never
answers keeps its place until KAS gives it up, 300 s later unless its entry names a `timeout`,
and every chat connects each web server itself ([acp-client](acp-client.md), "A chat has its
own connection to every remote server"), so a few chats with a few such servers could hold all
16. A start therefore goes to an engine only while fewer than 16 places are asked for there
(`StartLoad.web_places`):

- by each web server of a start, or of a chat loaded again, whose session is not up yet;
- by each one KAS lists as connecting in a session, however old the session is, because a chat
  has its failed servers tried again; once for a chat and its sub-agents and steps in one
  folder, which use one connection;
- by each of the arriving chat's own that another chat there still waits for, because it may
  hang as well.

So a start finds a place free, and Kiro Crew's own servers pass through it one after another.
Nothing else the chat brings is counted: healthy servers are up in a second or two, and
counting them would open engines for nothing. Chats that start together can therefore take the
last place with servers that hang. Each of them starts and answers all the same, and gets the
servers behind it once KAS gives one up; until then its sub-agents and workflow steps start
elsewhere (`ride_refusal` above). So chats with up to 12 servers, five of them web servers, are
placed by the start burst alone, and two chats with about 30 start on one engine.
The count is the session's: the
servers of its projected spec and the `mcp.json` ones its agent gets beside them
(`kas_file_servers_fabric.reached_servers`), read before the placement. A start's servers count
from its lease until its session's MCP report (`McpSessionReport.still_starting`)
names none of them as starting (the `mcp.json` ones, which that report does not declare,
are named to it), which for a person's chat is after its session is up
(`mark_started`); its last one wakes the starts waiting for a place, and a release
or the engine's end drops them. A server that hangs counts as the one it is, for at most
120 s from its start; the place of a web one counts for as long as KAS lists it. An engine
that connects none takes a chat with any number of servers. Starts of other harnesses are
bounded by the start burst alone, and a KAS start whose servers cannot be read by that and
the web places. The places the engine's other chats ask for (`web_places_beside`) tell a
re-open whether its session must be parked before it is loaded
([acp-client](acp-client.md)). A KAS
key carries no spec, so the spec-decided admission (native sub-agents, a pinned
tool surface) is read again with the keyed inputs, by the same rule as before the
acquisition (`_refuses_native_subagents`): on an engine that routes native sub-agent frames a
chat whose agent starts them still joins. The key
carries the raw `agent.sandbox` value the spawn starts with beside the governed
tier, so a chat recycled for a stricter value founds its own process rather than
rejoining one spawned at a looser raw value with the same governed tier. A field
the key cannot OBSERVE never compares equal to the same absence elsewhere: an
empty era read becomes a token unique to that start, so it founds its own process.
Such a provider carries `shared_runtime=True`, which selects a third teardown arm
(`_shutdown_shared`): it releases, evicts its own session while keeping the resume
record (KAS's `session/close` via
`keep_record_on_teardown`), and kills only the runtime the release hands back.

**A founding `spawn()` holds nothing.** The table's bookkeeping — entries, the
lease index, the last-runtime map, foundings in flight — is only read or written
in stretches with no `await`, which on one event loop is what keeps it consistent
and what keeps a cancellation from landing mid-change; there is no registry lock.
`spawn()` runs outside every such stretch, so a real launch (admission wait,
subprocess, ACP handshake) never makes an unrelated `acquire` or any `release`
wait, and founding starts on different keys overlap. A miss registers a per-key
founding; a same-key arrival waits on it only while the launching runtime will
still have room for it (founder plus waiters below `cap`) and only while its own
session key is not already reserved on that launch, and otherwise founds
concurrently, because waiting would just serialize two launches — or, for a
session key already reserved, buy a launch the arrival may not join and then
leave, which for a foreground claim racing a background start is the exact wait
the allocator's priorities exist to avoid. At `cap=1` nobody ever waits. A waiter
is shielded from the founder's fate: it wakes on success,
failure or cancellation alike and re-picks, founding itself if it must, so a
founder's error is never handed to another session. Every exit from the founder
clears the marker and wakes its waiters; a runtime is published in the same
synchronous stretch in which `spawn()` returns, so no cancellation point lies
between a spawned runtime and its entry.

**A chat's scratch tree is not part of the sharing key.** A resumed chat binds the
scratch tree it was recorded in, and sessions of one scope recorded one directory
per process they ran on, so keying the directory split a tree again after every
restart. Sessions of one trust scope share by `trust_scope` alone; a joiner runs in the
directory the process it joins mounts, and that directory is what it records for
its next restart. A joiner's earlier recorded directory is not mounted. `ChatSharePlacement.place`
holds it for the sweep's grace window before the acquisition, and right after a join adds the
joined process to its owner marker (`_keep_unmounted_scratch`, with a WARNING naming the
session), so it stays on disk while that process runs and is then swept by the ordinary rules.
Unless the owner marker then reads back naming the joined process, the join is given up, and the session
founds its own process, which mounts the directory. The founding records the entry it published, and a woken waiter
takes that entry (when it has room and is alive) before re-picking, so two
restarts of one tree waiting on one launch still land on one process.

On the **chat** registration path a lease means the same thing as registry
membership, which is why it is taken there rather than at provider start:
`session_allocation.SessionAllocationService._get_or_create_impl` calls
`acquire_session_lease` immediately after the session enters `self._sessions`.
Before that line no tenant exists, which is why every earlier cleanup path in
`session_allocation.py` and its `session_allocation_parts/` owners may kill unconditionally.

That equivalence holds for chat and nowhere else, and the difference matters to
anyone reading a lease count as a tenancy count. `acquire_session_lease` is reached
from the chat registration path alone: `open_task_session` registers a session
without one, the task-run path forces `_owns_runtime = False` on the provider it
hands the runtime to, and a companion runtime is spawned bare. So a
**sub-agent-shared** runtime holds no lease, `outstanding_leases` reads 0 for a
perfectly healthy one, and what defends it is a tenancy. A mechanism keyed on
lease absence would end a task run's runtime at the close of its first step.

A **chat-shared** runtime is the other way round: each of its chat sessions holds
its own lease, so `outstanding_leases` reads the number of chats resident on it,
and a sub-agent mid-turn on that process adds a tenancy on top. Both are holders
the gate refuses a kill for, which is why the reset path's "is this process still
in use" question (`session_lifecycle_parts.teardown._pid_is_still_held`) reads both
tables and the live warm spares for a shared chat session, and why the RSS watchdog scales its ceiling by the
leases on a pid (`session_cleanup_spare.rss_limit_for`). A reset of any other chat
asks the same question of the tenancy table alone: a session-sharing sub-agent
bound to or mid-turn on that chat's process keeps it, and its children, alive past the reset's
survivor force-kill, and the debt the reset records hands the process back when
that sub-agent's last tenancy is released.

### Shared chats never wait for each other

A chat must not wait for another chat's turn, so chat sharing is offered only
where the engine itself runs the chats on one process in parallel, and Crew adds
no turn lock of its own.

**kiro-cli is not a chat-sharing backend.** kiro-cli emits some session-control
frames without a `sessionId`: a compaction, a `/clear` and an agent switch are
`session/update` frames for the ONE session whose turn triggered them, but the
frame does not say which. The reader loop delivers such a frame to every session
queue, marked `fanout_no_owner`. Chats sharing a kiro-cli process would have to
take turns for each frame's producer to be unambiguous, so a kiro-cli chat keeps
its own process with the preview on (`backend_not_chat_shareable`).

**KAS** names the session on every `session/update` and keeps its own turn order:
one turn per session (a second prompt to a busy session is steered into its
running turn, since `@kiro/agent` 0.66.91). From 0.66.104 (kiro-agent#3741) turns
of different sessions also run in parallel: only a spec-generation turn waits for
the engine's single model slot. Older engines (0.66.91 in kiro-cli 3.1.0, 0.66.102
in kiro-cli 3.2.1) make every Crew custom-agent turn wait in that slot, so shared
chats there would answer one at a time. `kas_chat_sharing_ready` therefore admits a
KAS start only when the engine its route will run is at or above
`KAS_CHAT_SHARING_MIN_ENGINE` (0.66.117, the engine verified end to end on a
test host, since sharing is on by default; 0.66.104 is the first that
does not queue). That is the default floor with the runtime fabric on; off it is
main's 0.66.104 (`_chat_floor`), which is also what sub-agent sharing reads
through `engine_shares_chats`. A caller that names a floor, such as
`KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE`, keeps it in both positions. On the
bundle route the floor is read against the installed pinned
bundle's install record, on the relay the `@kiro/agent` manifest in kiro-cli's
own extract for the kiro-cli version Crew spawns (`kas/<version>-<sha256>/` through
kiro-cli 3.9, `runtime/<version>-<sha256>/kas/` from 3.10; the oldest of several
wins). The
kiro-cli version alone does not count, and an engine version that cannot be read
(no extract yet, no installed bundle) keeps one process per chat
(`kas_engine_not_shareable`).

**Each harness has its own switch under the preview.** The table is
`agent_sdk.backends_sessions.CHAT_RUNTIME_SHARING_HARNESSES`: one row per harness
that may share chats, with the default of its switch (KAS: on). The switch is
`agent.chat_runtime_sharing_harnesses.<harness>`, shown in Settings > Developer > Feature previews only while a sharing preview is on:
under the ACP runtime sharing row when that preview is on, else under the Runtime Fabric
row when Runtime Fabric is on. A chat may share only when Runtime Fabric is on, or with it
off the ACP runtime sharing preview is on, AND its harness's switch is on AND every rule
above holds; a harness switched off keeps one process per chat
(`harness_switched_off`, checked before the KAS engine is read). Letting another
harness share chats is one row in that table. Both harness refusals
(`backend_not_chat_shareable`, `harness_switched_off`) are logged at INFO while the
preview is unset, since every chat on such a harness meets one, and at WARNING when
the preview was turned on by hand; every other refusal is a WARNING.

**With Runtime Fabric on a harness shares only what was recorded for it.** The recordings
are named sets and one table in `agent_sdk.backends_sessions`, each with what was measured
and on which release; with the fabric off nothing reads them.

- `ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION`: one process keeps two sessions' MCP servers of
  the same name apart. Crew mounts its servers under the same names in every session, each
  with that session's own token. A harness outside it keeps an engine per session,
  `same_name_mcp_unrecorded`. Measured for all five by the Real Adapter Contract lane
  (`test_real_adapter_harness_probe.py`) and, on KAS, `test_kas_subagent_sharing_real.py`.
- `CHAT_SHARING_MIN_VERSIONS`: the oldest release recorded. A harness with no row is
  refused `harness_version_unrecorded`. The release a process runs is known only once it
  answered `initialize`, so it is read then, before the lease table publishes the engine
  (`HarnessAdapter.chat_sharing_version`: `agentInfo.version`, or for DeepSeek Harness,
  whose handshake says 0.0.1 on every release, the version its launch read off disk). An
  engine below the floor, or one that states no release, stays with the session that
  started it and is closed to joins (`harness_below_recorded_floor`, `chat_joinable`), in
  the instance slice it started in. For the next `BELOW_FLOOR_SECS` (10 minutes) that
  harness's starts are refused before they spawn, so they start as main's do; after that
  one start asks again, which is how an upgraded adapter begins to share without a restart.
  KAS has no row: its floor is `KAS_CHAT_SHARING_MIN_ENGINE`, above.
- `ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS`: cron runs, app turns, consolidation lanes and
  workflow steps may share too. A harness outside it shares dashboard chats only, as main
  does, and refuses the others with main's code (`origin_not_dashboard`).

Each code is worked out from what is missing (`unrecorded_reason`), so there is no list of
exceptions: a harness added to `CHAT_RUNTIME_SHARING_HARNESSES` alone shares with the
fabric off and keeps an engine per session with it on until its recordings are added. Off
KAS the sharing key carries the work directory, so two cron jobs share an engine only when
they run in one project folder, and a job in its own folder has an engine of its own.
Pinned by `test_shared_engine_recordings.py`.

codex-acp 2.15.0 starts a session's servers again for each session, but while a neighbour
calls one of them, a start that declares the very same launch waits for it up to the
30-second `mcpStartupAwaitTimeoutMs` cap. With the fabric on each codex request makes its
launches its own (`acp/codex_session_fabric.py`, one more env entry on each stdio server
without a session token), so a start never waits for a neighbour's call; with it off the
array is main's.

A shared goose session's permission request reads which servers that session placed. Main's
marker for such a session cannot answer, so with the fabric off the first tool call that
asks ends the turn with an error; with it on the session is a `FabricGooseSession`
(`acp/goose_session_fabric.py`), which answers as a goose session on its own process does.
It also takes the agent spec's `toolsSettings` shell and write allowlists from the spec its
array was projected from and stamps them on the session's handle, so the gate's
`spec-shell-allowlist` and `spec-write-allowlist` rows refuse the same calls there,
`AUTO_APPROVE` runs included. Those rows judge only a call goose asks about, so with the
fabric on the shared process runs on a goose home Crew builds in its private-state
directory (`build_shared_goose_home`), the one a per-chat goose process gets: no
`permission.yaml`, `summon` (`delegate`) and `extensionmanager` off, the operator's session
store linked in. A process that cannot be given one does not start (no private directory, an
unreadable `config.yaml`, Windows), as a per-chat goose session does not. With the fabric
off the shared process keeps the operator's home, as main's preview does. Pinned by
`test_goose_shared_spec_gate.py`.

The preview also moves KAS onto Crew's own pinned engine by itself
(`kas_route.REASON_SHARING_PREVIEW`), so it works from the Feature previews row
alone, without `agent.kas_bundle`. A stored Kiro CLI pick and the operator's
`KIROCREW_KIRO_BIN` keep their route. The first chat installs the engine and keeps
its own process; later chats share it. An engine that cannot be installed or
started is logged and the spawn continues on the default route, unshared. With the
preview off routing is unchanged.

### Tenancies

A lease is a claim by a party that MAY end the runtime. A tenancy is a claim by a
party that is using a process it may NOT end: a session-sharing sub-agent mid-turn
on its principal's runtime (`acp.session_provider.AcpSessionProvider._claim_shared_turn`
/ `_end_shared_turn`), and the OAuth mint child mid-exchange
(`connections.mint`). At `cap=1` a tenancy is the only way such a party is
represented at all, because an acquisition cannot join an occupied runtime. Above
that cap a chat co-tenant holds a LEASE instead (it may end the process once it is
the last holder), while a sub-agent and the mint child keep their tenancy: neither
may end the process at all.

A claim records two things: `holder`, a label written for the refusal log, and
`session_key`, the auth binding (`RuntimeTenancy.claim(target, holder=...,
session_key=...)`). Session claimers (a sharing sub-agent's turn, a task run) pass
their key; the OAuth mint child passes none and binds nothing. The claim is the
record that binds a sharing sub-agent's `X-Session-Key` to its process: a
sub-agent holds no lease, so without the claim nothing would place its session on
the pid (`tenant_keys_on_pid`, read through `session_keys_bound_to_pid`). So a
sub-agent turn whose claim cannot be recorded does not run: `_claim_shared_turn`
logs a warning and raises `AcpProcessDied`, the answer callers already handle by
getting another runtime, rather than running a turn whose every stub call would be
refused `peer_session_unbound`.

The two tables are separate for a reason a single refcount cannot express: a
tenancy has to outlive the lease. A principal's last release forgets the lease
entry, and that is the exact moment a co-tenant becomes undefended.

The scope of a sub-agent's tenancy is the **turn**, not the object's lifetime. A
turn is the interval in which ending the process destroys work that is never
retried; an idle sub-agent holding a claim for its whole life would pin a runtime
nobody is using.

A sharing `spawn_run` child on a **KAS** parent also holds one claim from its bind
to its provider's shutdown (`AcpSessionProvider.hold_shared_session`, taken in
`_bind_shared_handle`, released at the end of the shutdown through
`_end_shared_turn`). Between its `session/new` and its first prompt (the MCP
readiness wait) no turn defends it, and a parent recycle's kill there ended the
run as a runtime death with no retry. A run is not idle, and every path that binds
the child shuts its provider down, so the claim lasts as long as the run's session
does. When that refused kill leaves the process alive, the parent's own KAS session
is closed there with its record kept (`close_own_session_left_on_process`): KAS
holds a loaded session's lease in the process that loaded it, and the successor
that loads the parent session on a new process would otherwise have every turn
refused (`SessionHeldElsewhereError`) until the children finish.

A self-shield is not a tenancy. Every `AcpRuntime` shields its own pid as it spawns
and drops the shield only once its kill has succeeded, so
`session_pid._PROTECTED_PIDS` is held for the whole life of the very process its
owner is entitled to end. The gate therefore **never** reads it: doing so would
refuse every ordinary teardown and leak the process it declined to signal. A
tenancy is taken by a party that is not the owner, is named, and is released when
that party is done — which is what lets the gate refuse on its behalf without ever
refusing an owner.

### The shape in one picture

```
   session A ──lease──┐                          ┌── RuntimeTenancy ────────────┐
   session B ──lease──┼──► RuntimeOwnership      │ sub-agent turn  ─► claim     │
   session C ──lease──┘    (lease table,         │ OAuth mint      ─► claim     │
                            cap = 1 today)       │ kill owed ──► hand-back      │
                                 │               └──────────────┬───────────────┘
                                 │  placement / last release    │
                                 ▼                              │
                         ┌───────────────┐                      │
                         │ runtime pool  │  one runtime = one process
                         │  AcpRuntime   │  = one cgroup scope kirocrew-rt-<token>
                         └───────┬───────┘                      │
      every kill path            │                              │
   ─────────────────────────────►│◄─────────────────────────────┘
   session teardown              ▼
   dashboard reset-all   authorize_runtime_kill(target, reason=, caller=)
   cron run reaper         1. leases outstanding?  → REFUSED (release first)
   sub-agent reset ladder  2. tenancies outstanding? → REFUSED (debt recorded)
   scope reaper            3. note_runtime_kill: WARNING with caller + reason
   cleanup sweep                 │ allow
   reconciler                    ▼
                          kill seam: identity re-checked, then the signal
                                    │
                                    ▼  death detected once
                          runtime_death.announce ──► every tenant reads ONE record

   reconciler (every cleanup tick): kernel cgroup.procs  vs  the registry
        record with no process ──► retract, notify the holder once
        process with no record ──► count; kill only when all conditions hold
```

## The one kill gate

`authorize_runtime_kill(target, *, reason, caller) -> bool` returns a verdict and
does not kill. Ownership ("does anyone still need this runtime?") and identity
("is this pid still the process I recorded?", `process_identity`) are different
questions, and a caller that owns a careful escalation — a SIGTERM grace before
SIGKILL, a process group proved by a vouching member, a Windows tree pinned by
handle — keeps that escalation and asks the gate once, at the top. Folding them
together would mean re-resolving a process group from a pid at signal time, which
is the identity defect.

False means REFUSED, on either of two grounds, and with the runtime fabric on also for
a live warm spare, which only the table's own paths end (see Warm spares):

- **Leases outstanding.** The caller holds a pid it does not own. A caller that
  legitimately ends this runtime releases its lease first and is then authorized;
  one that signals without releasing is refusing its own teardown. The gate
  therefore depends on every release site releasing first: a gate without them
  would decline every force-kill path and leak the process it declines to signal.
- **Tenancies outstanding.** Somebody who does not own the process is mid-flight
  on it. This refusal is not the caller's mistake — the owner may have released
  correctly — and the remedy is to let the tenant finish.

Both outcomes log at WARNING. The allow path logs through
`note_runtime_kill`, so there is one attribution implementation and the refusal is
the only thing the gate adds:

```
runtime_ownership REFUSED kill pid=<pid> leases=<n> caller=<caller> reason=<reason>:
  the process is still leased, so this caller must release before it signals
runtime_ownership REFUSED kill pid=<pid> tenants=<n> holders=<a,b> caller=<caller> reason=<reason>:
  a party that does not own this process is still using it
```

Two call sites are pinned by test, and the rest hold by convention. That
difference is load-bearing for anyone adding a kill path, so it is stated rather
than blurred:

| Call site | Enforcement |
|---|---|
| `session_pid._sync_kill_provider` — the funnel the session layer's hard-kill sites reach | `test_kill_chokepoint_ratchet.py`'s `ATTRIBUTED_KILL_PATHS`: must call the gate, must pass `reason` and `caller`, must act on the verdict |
| `acp.runtime.AcpRuntime.kill` | same |
| `cron_service.service.run_kill._sigkill_session` (bound as `CronService._sigkill_session`; it passes `caller="cron._sigkill_session"`) | convention |
| `session_cleanup._kill_authorized` | convention |
| `session_scope_reap._stop_and_signal_members` | convention |
| `per_chat_copy.stop_scope` (gatewayd; a per-chat copy's own scope, not a runtime) | convention |
| `subagent_manager.monitoring._reconcile_orphans_impl` | convention |
| `subagent_manager.terminal._sigkill_session_impl` | convention |
| `runtime_reconcile._default_authorize` | convention |
| `runtime_reconcile.RuntimeReconciler.reclaim_untracked` (through the same `_authorize` seam) | convention |

A convention site that drops its gate call is not caught: the primitive call it
still makes stays counted, so `BYPASS_SITES` does not move and the suite stays
green. Adding a site to `ATTRIBUTED_KILL_PATHS` is what promotes it.

The scope reaper (`session_scope_reap._pidfd_signal_owned`) and the group-member
signal (`session_pid_provider_kill._signal_pid_by_identity`) pin the process
through `_process_group_supervisor`'s pidfd calls, which make the raw syscalls on
a Python built without `os.pidfd_open` and `signal.pidfd_send_signal`. Where no
pidfd opens, the scope reaper signals nothing. The group-member signal re-checks
the start id and signals by number only off Linux or where the kernel answers
ENOSYS or EPERM; any other refused open signals nothing.

Releasing before the signal is shared rather than re-implemented:
`process_identity.release_teardown_lease` releases the lease held by the teardown's
OWN subject — matched by the handle's pid and start identity, from the manager's
torn-down table and from the caller's captured pop — and touches no tenancy and no
other session's lease. It is best effort by design: a release that did not happen
costs an honest refusal, while an exception raised out of it would cost a wedged
process its only remaining kill.

The funnel also ends a registration that is not a lease. A provider reaching
`_sync_kill_provider` is being abandoned — its client's `shutdown` will never run —
so the funnel calls the client's own synchronous hand-back for its
`settings.local.json` seed (`AcpClient.release_settings_seed_claim`, resolved by
name so this leaf stays ignorant of the ACP layer). Without it the client's live
claim on that seed outlived the client for the life of the gateway and every later
session on the same work dir read the path as a live sibling's. The hand-back
follows the gate's verdict rather than running ahead of it, because a successor
that adopts the seed re-writes `permissions.defaultMode` on disk, and that must not
happen under a runtime that may still be running:

- **released** when the teardown is authorized and committed, immediately before
  the first signal (ahead of the grace, so a replacement spawn on the same work dir
  finds the slot free when it seeds); when there is no pid at all (a seed is
  written before the spawn publishes one, so the claim belongs to the client
  object and no runtime stands behind it); and when the recorded root is known to
  be gone or recycled (`_root_identity_refuted`: the pid names no process, or a
  live start identity was read and differs from the recorded one);
- **kept** while the gate refuses the kill because a lease or a tenancy still
  holds the runtime, and when the root's identity cannot be read (the pid exists
  but its start identity is unavailable, or none was recorded at spawn). A kept
  claim keeps the successor on the live-sibling rule — it declines its own seed
  rather than re-seeding the file — and is handed back by a later teardown of the
  same runtime or reclaimed as stale once this process exits.

Like the lease release it is best effort and never lets an exception out. Which
registrations it withdraws, and why the durable half, is the seed's own spec
([claude-code-provider.md](claude-code-provider.md) § *Session-scoped Claude
settings*).

### Kill owed, and the hand-back

A refusal on tenancy grounds would otherwise lose the teardown: the owner has
released, nobody will ask again, and the process outlives every record of it. So
the refusal records a **debt** on the claims it refused for
(`RuntimeTenancy.refuse_for_tenants`), and the last tenant out of a runtime that
owes one is handed the runtime back:

```
runtime_tenancy outcome=kill_owed_handback pid=<pid> holder=<holder>: ...
```

The count and the debt are one call, not a read followed by a write, because the
two can straddle the last tenant's departure and leave a debt owed by a process
that has no tenants — to be spent on whichever runtime holds that pid later. The
debt is keyed so it cannot migrate to a process that reuses the pid
(`test_runtime_ownership.py::test_refusal_debt_does_not_migrate_to_a_later_process_reusing_the_pid`).

A verdict is a statement about the past, so an authorized kill also takes a
barrier before it signals: `tenancy_epoch` is read right after the allow and
`commit_runtime_teardown` is called immediately before the first signal. A claim
that lands in between makes the commit fail and the kill is **abandoned**, because
the signal would land on a live turn that is never retried. A commit refused by a
live tenant records the same debt `refuse_for_tenants` does, on every live claim in
the same critical section, so the last tenant to leave is handed the runtime
(`test_runtime_ownership.py::test_a_teardown_refused_by_a_live_tenant_is_handed_back_by_the_last_one`). The provider killer (`_sync_kill_provider`) asks once more with `idle_only=True` when refused (live claims checked and the barrier raised under one lock, epoch not consulted): its provider is already out of every registry, so a refusal on the epoch alone would have no later drain. A tenant on the pid still refuses that second ask (`test_runtime_ownership.py::test_the_provider_killer_commits_once_the_turn_that_came_and_went_has_left`). A claim arriving after
the commit is refused with `RuntimeTeardownCommitted` rather than granted. The
barrier is dropped on every exit from the signal path, including a raise — a pid
left committed is one no tenant can claim for the life of the gateway. The barrier
counts its holders: when two kill paths commit one pid, it stays committed until the
last of them releases, so each granted commit is paired with exactly one release and a
refused commit with none
(`test_runtime_ownership.py::test_overlapping_kill_paths_keep_the_pid_barred_until_the_last_one_is_done`).

### A dead runtime whose process still runs

A stalled stdin write marks a shared runtime dead with its process unreaped. So
does the verdict on a stuck engine.
`RuntimeOwnership._drop_dead` forgets the entry, so no last release hands it back,
and the live engine kept owning its sessions: the next engine that loaded one
refused its prompts ("This session is loaded in another program"). So the drop starts a reap
(`_reap_dead`): `runtime.kill` through the kill gate, asked again each second while a
tenant refuses it, for at most `REAP_BOUND_SECS` (15 s). Every session key that was on
the runtime waits for that reap, and for each other one when two of its runtimes died
together, at the top of its next `acquire` (`_await_reap`), after the dead entry is dropped and before any placement.

### Kill paths outside the runtime gate

**A tree with one owner holds a claim the kernel releases.** A process tree outside the
lease model whose whole lifetime belongs to the process that started it is owned through
a descriptor or handle only that owner holds, so the owner's exit, SIGKILL included,
releases the claim in the kernel and ends the tree; and every member that is signalled
is pinned by a pidfd before its membership is re-read, never named by number. A host
where a member cannot be pinned refuses the tree rather than start one it could only
stop by pid. That is how "no orphan outlives its owner" is enforced there; the helper is
[platform-compat](../common/platform-compat.md)'s row for such a tree.

An app's long-lived sandboxed child (App Kit seam level 29,
[app-kit-platform](app-kit-platform.md) section 40, "Sandboxed child") is not an
agent runtime, so no lease or tenancy covers it and `authorize_runtime_kill` is not
asked, as for the host memory guard's tool trees. It follows the same shape with one
holder: the handle that started it owns it, the claim is a descriptor or a handle only
that owner holds, and the claim's end is the kernel's. On POSIX the child's
process-group supervisor holds the read end of a control pipe whose write end only the
handle has; the handle closing it, or its process exiting, makes the supervisor end its
own group, each member pinned by a pidfd (`_process_group_supervisor._wait_under_control`).
On Windows the child is in a `KILL_ON_JOB_CLOSE` Job whose only handle the handle holds
(`platform_compat.open_kill_on_close_job`). Neither side ever signals by pid, and the
handle exposes none. A host where the supervisor cannot pin a member refuses the child
rather than start one it could only stop by number. The in-process registry
(`apps/sandboxed_child_host.py`) is for every teardown that unloads the app's code
(`hooks_integration.on_app_disable`: the dashboard's, uninstall's and the hook reconciler's)
and the gateway's shutdown, which stop the children with their grace; a start that races a stop is
refused through the app's stop fence, read before the grant and again as it registers;
it is not what keeps them from outliving their owner.

Any other tree with one owner is started the POSIX way, through
`supervised_tree.spawn_supervised`: the supervisor in control mode with
`--reap-survivors`, run as `python -I -S -c` (no site module, so no `.pth` file of the
interpreter's site folders runs in it; on Linux the `python` is `/proc/self/exe`, the
program the starter runs, not `sys.executable`, the path it was started from), a
session of its own, an environment the starter names in full, and the control pipe's
write end handed back to the starter alone; a host
where `can_stop_a_tree()` is False is refused, Windows and macOS included, so such a tree
has no Job path. Two opt-in flags tie the command closer, and neither gives the starter a
signal to send. With `--parent-death-signal` the kernel sends the command SIGKILL when
its supervisor dies, so a supervisor that is itself killed does not leave the command
running; the tie is set in the supervisor's forked child before it execs, and a child
whose parent is no longer the supervisor once the tie is set exits 127 without running
the command. It reaches the command alone, not what the command started, and the kernel
drops it when the command's credentials change, as when it execs a set-user-ID,
set-group-ID or file-capability program: such a command outlives a killed supervisor.
With `--exec-path` the supervisor execs that absolute program while the command keeps its
own `argv[0]`; the options then end with `--`, so a name that starts with `--` is still
the command's. The starter still signals nothing, and these trees add no kill site to the
ratchet below.

Computer Use's private desktop on a Linux gateway is such a starter, beside the App Kit
child: its owner thread (`computer_use/private_desktop.py`) starts Xvfb, the session bus,
the accessibility launcher and each app it opens as separate trees, every one with
`parent_death` and its own folder, and holds each control pipe's write end and a pidfd for
each supervisor and each helper's main process. None of them is an agent runtime, so no
lease or tenancy covers them. A stop closes the pipes and waits each supervisor out for its
grace plus 3 s; one still there marks the desktop stuck, and so does a supervisor that
exited while its group or session still has a process or cannot be read, since parent
death reaches its command alone. No start runs while such a session has members, and its
start folder is kept, and locked, until then, so a second gateway on the same data home
leaves it as well. The owner signals no process and adds no kill site; an in-place restart stops
it first through `pre_exec_stops`, and the gateway exiting closes every pipe in the kernel.

A pod is the opposite case: it must outlive the `kirocrew pod up` that started it, so no
descriptor of its starter can own it. Where a pod is a `systemd --user` unit, launchd agent
or scheduled task, that manager owns it. On a Linux host with no user manager the pod is a
detached process (`pod/detached.py`, [pod README](../../../src/kiro_crew/pod/README.md),
"Linux without systemd"), owned by a run record the starter writes while the child is
still its unreaped child: pid, start id, incarnation and a random run id the child carries
in its exec-time environment. `pod down` signals only the recorded process while its
incarnation matches and its environment carries that run id, through
`platform_compat.signal_pid_pinned`, then the processes carrying the run id through
`terminate_pids_pinned`. No pod process is an agent runtime, so `authorize_runtime_kill` is
not asked, and these calls add no kill site to the ratchet below.

## A death is a process event

`runtime_death.announce` is called ONCE, where the death is detected, and records
what the process was carrying at that instant. Every tenant then reads the same
record instead of re-deriving one, and the question a retry budget or a circuit
breaker asks is `runtime_death.caused_by_this_session(target)` — by handle, never
by pid, because a session that can name a pid can signal it.

One record is what keeps a single process death from costing N resets, N budget
charges and N unrelated accounts of why. A death on a shared runtime takes every
session on the process with it, several of them mid-prompt, and a tenant deciding alone has no way to tell that loss from its own failure.

The record carries two independent readings of co-tenancy, and both are needed.
`leases` is what the lease table holds; `acp_sessions` is how many ACP sessions the
process was actually multiplexing. A sub-agent runs on its parent's runtime and
holds no lease, so the registry alone would call that process single-tenant and
hand the parent the bill. The runtime alone would miss a tenant that has a lease
but has not opened its session yet. The lease reading is also not available on
every path, and the contract says so: on a REAPED death the return code is already
set, so the registry considers the runtime dead and the lease count is 0 whatever
it holds.

Tenants PULL the record rather than being pushed it. A tenant learns of the death
the way it already does — its poisoned session queue raises into whatever turn it
had — and reads the record while handling it. A tenant with no turn in flight has
nothing to recover and re-acquires on its next turn, which drops a dead runtime on
the way past. A sub-agent run parked on a wait cannot: nothing restarts an `AcpRuntime`
under it, so the sub-agent reaper asks that run's own handle each sweep and ends the run
([subagent.md](subagent.md), *Transient Retry (mid-stream 5xx) and dependency waits*).

One layer is pushed the death: `runtime_death.subscribe(listener)` calls the
listener with `(runtime, death)` after each `announce`, once the record is stored.
Its one consumer is the dashboard's Kiro Workflows reconnect
(`dashboard/kas_workflow_triggers`), which acts on a crash (`expected` False)
only, because a workflow run lives in its chat's process and can lose it while
no turn is in flight on it, so no tenant's poisoned queue would report it. With
Runtime Fabric on another one keeps the commands a death cuts ("What a turn is told of
its commands"). A listener runs inside the death path: it schedules its
work and returns, and never awaits there. One that raises is logged and skipped,
and the record stays readable. `subscribe` returns the unsubscribe.

A shared death still has to bound recovery, so it is counted per session
(`note_shared_death` / `clear_shared_deaths`) as the substitute ceiling for the
per-session streak it is exempt from. A substitute ceiling must share the key and
the clearing point of the counter it replaces, or it never trips. A cron agent
run splits that clearing point: the job's streak clears at the gate verdict of a
clean run the engine did not stop early, before the result is delivered, and the
job's own counter (`consecutive_failures`) clears only after the delivery returns
([learn-cron-dashboard](learn-cron-dashboard.md#auto-pause-applies-to-agent-message-crons-too)).
Its contract:

- **Charge sites.** The typed recovery handlers (dashboard chat, task executor,
  cron, the Slack sub-agent path) and, for channel dispatchers that catch a failed
  turn generically, `messaging.dispatch.charge_turn_failure`. Only a process death
  the session did not cause (`caused_by_this_session` false) is exempt; every
  other failure charges the session's own counter.
- **Budget.** The re-queue is bounded by `max(own streak, shared streak)` against
  the same ladder limit, so a shared death never refunds attempts the session
  already spent.
- **Hand-over at the limit.** At the threshold the caller performs the actuator
  the counter stood in for (the same reset the breaker performs) rather than
  charging the session; the streak is cleared after that hand-over returns. A
  session key's streak is also cleared on any landed turn. A cron agent run's
  streak is not: apart from the hand-over, it clears only at the gate verdict of
  a clean run the engine did not stop early, before the delivery. A landed run
  with a call security-blocked while another ran, with no call approved and
  some refused another way, or with a call lost to a refused spec hook, moves
  neither counter, so it leaves the streak as it is. A command or script job
  clears its streak beside `record_success` on its own successful outcomes.
  Nothing refunds a charge.
- **Keys.** A session's own key; a cron job's streak is keyed `cron:<job.id>`.
- **Table bounds.** At most `_SHARED_STREAK_MAX_KEYS` (512) keys, evicting the
  least recently touched; a key longer than 256 characters is stored as a
  `sha256:` digest, never truncated. With the runtime fabric on one engine's death counts
  up to 64 sessions, so a row past the 512th is evicted only an hour after its last death
  (`runtime_recovery_fabric.STREAK_KEEP_SECS`), when no retry ladder still reads it.
- **User-facing strings.** When the shared ceiling is reached the dashboard says
  "The agent process this chat shares kept restarting — please retry." With the fabric on
  the retry row before it says "The agent process this chat shares restarted — retrying…";
  a chat alone on its engine keeps main's "Connection lost" row. A failed sub-agent's
  error names the shared engine to its parent (`subagent_shared_death_fabric`).
- **Sub-agent guard.** A sub-agent whose provider died resets its parent only
  when `caused_by_this_session` is true; on a shared runtime's death the parent
  and its co-tenants are left alone.

**When a shared engine dies, its chats come back on few engines** (fabric on,
`runtime_recovery_fabric`). Every tenant re-queues its turn at once, and placed one by one
each start found the open engines busy with the others' turns: 40 chats came back on 10
engines (4.0 GiB) instead of 3 (1.8 GiB), with the last answer at 60 s either way. So the
chats of one death are one wave:

- The wave opens at most one engine for each `CHATS_PER_ENGINE` (16) of its chats, four for
  a full engine. A chat takes the engine with a free start place that runs the fewest turns,
  past `BUSY_TURNS` too; with none free and the wave's engines open, it waits for a place.
  An engine whose heap has no room for it ("An engine's JavaScript heap"), or whose slow MCP
  servers still connecting would keep it waiting past 10 s, or where web servers asked for 5 s
  ago and more hold every place (`StartLoad.holds_up_a_wave`, looked at every 2 s), is passed
  over and not counted as one of the wave's.
- A chat leaves the wave when it is placed; one whose start failed is still in it. After `WAVE_SECS` (120 s) a chat still in it is
  placed as any other start. A chat an unconfirmed close sends back to its engine goes there
  first.
- A chat that loses its turn to `ALONE_AFTER` (2) shared deaths in a row may be what ends
  them, so its next start gets an engine nothing joins (`starts_alone`), while
  `ENGINE_COST_MB` fits the agent budget's room. The turn that lands clears its streak, and
  so this too.
- A start that waits on another start's launch leaves it after `LAUNCH_WAIT_SECS` (20 s; a
  background start `BACKGROUND_LAUNCH_WAIT_SECS`, 120 s) and opens an engine; the launch goes
  on for its own session and no other start joins it.
- A chat whose Kiro workflow run another chat's new engine claimed is placed on that engine
  ([kas-workflows](kas-workflows.md), "The dashboard").

Every engine death still interrupts all of its up to 64 sessions, and each turn is re-queued
once as described above. Pinned by `test_runtime_recovery_fabric.py` and
`test_shared_engine_texts_fabric.py`.

Pinned by `test_runtime_death_is_a_process_event.py` —
`test_a_shared_runtimes_death_is_nobodys_single_failure`,
`test_co_tenancy_is_read_before_the_dead_flag_flips`,
`test_the_death_is_announced_exactly_once`,
`test_a_tenant_asks_by_handle_never_by_pid`; the subscriber by
`test_runtime_death_subscribe.py` (`test_a_subscriber_hears_each_death_once`,
`test_a_failing_subscriber_breaks_nothing`,
`test_an_unsubscribed_listener_hears_nothing`).

**A root the kernel killed stops nothing on its exit.** Agent scopes run with
`OOMPolicy=continue` once the probe has answered yes
([resource-protection](../../architecture/resource-protection.md)), so a kernel kill of one
tool leaves the engine and its sessions running, and a kill of the root leaves its tree
running too. With the runtime fabric preview on or off, as on main, the root's exit stops
no scope (pinned by `test_scope_oom_earlier_kill.py`). While a session's pid line names a member, the scope reaper does not stop the
scope and `kirocrew doctor` does not list it. Once none does, the reaper judges the scope by its usual
rules ([session.md](session.md#reaping-abandoned-agent-scopes)). Among them, every member
must be this install's, and a member must still be an agent runtime
(`_is_agent_runtime_anchor`) or every member a marked credential helper. `kirocrew doctor`
lists one older than ten minutes that the reaper keeps because no agent runtime is left in
it or a member is not this install's, for the operator to stop
([decision 2026-11-10](../../decisions/2026-11-10-a-runtime-scope-with-no-agent-runtime-left-is-the-operators-to-stop.md)).

### The shell commands of a dead engine

An engine runs each shell command in a session of its own (KAS spawns it
`detached`), so no signal to the root's group reaches it, and once the engine
dies the walk from the root cannot find it either. `acp.tool_commands` closes
that. After a tool frame (below) it records, as
`pid -> start id`, every descendant of the root that leads its own session and
whose parent writes to the root's own stdout, which is the engine's ACP pipe. Only
the engine's own processes are asked for their children: the root, and each process
below it whose stdout is the root's or cannot be read. So a read costs what the
engine itself started, however much runs below its MCP servers or elsewhere on the
host. A workflow runner an MCP server detaches has the server as its parent, and the
server's stdout is its own pipe, so it is never recorded (rule 7 below). A job a
command detached has the command's shell as its parent, so it is not recorded
either. Once a background job says it runs, each command the read finds gets
`oom_score_adj` 1000 with all below it, so the kernel takes the jobs before the engine
([rfc-host-memory-guard](../../request-for-change/rfc-host-memory-guard.md) §4.6). Only
marking reads the processes below a command: when it is marked, and once more in a
follow-up, as one whose fork was under way at the mark took the old score and was not
listed yet. Below a command that refuses the mark (`sudo`) every marking read looks. The
record is written before the marks, so an engine that dies while a command is being
marked still has that command ended.

An observed death (`_retire_tracking_after_exit`), or a kill whose root had
already exited or had to be SIGKILLed, ends each recorded command whose leader is
still the process recorded: SIGTERM, a grace, then SIGKILL to every process group
in the command's session (`timeout` makes one of its own), each member vouched
by the spawn's `KIROCREW_SPAWN_INSTANCE` and pinned by its start id
(`session_pid.signal_orphaned_spawn_group`). The reader, the exit watcher and the
kill share one pass, so a command is signalled once. A command the kill could
not end counts as a survivor, so the tree is not confirmed dead. An engine that
went down on its own SIGTERM ran its own cleanup, so the record is only dropped.
The tree is read at once when a background job says it runs (`_kiro/job/update`, sent
once its command is spawned or moved to the background), and 0.1 s after a `tool_call`
frame or a `tool_call_update` that carries a `status`, with two follow-ups. Not at those
frames themselves: the engine announces a call before it spawns the command, and the read
would slow the answer to that call's permission request. The frames that arrive in the
0.1 s share the read. The reads have a pool of their own (`tool_commands.read_pool`, two
`mc-toolcmds` workers). On `subprocess_executor` they would wait for seconds behind the
clean-up of other dead engines, and on `maintenance_executor` for minutes behind a sweep,
and a command that no read has recorded by the time its own engine dies runs on. A command
spawned and orphaned between two reads is still missed. Linux only, as the vouch is. Pinned
by `test_acp_runtime_tool_commands.py` (#61186). The chat's automatic retry is queued
before this wait, and a Stop pressed during it cancels the retry
([error-handling](../common/error-handling.md)).

### What a turn is told of its commands

With Runtime Fabric on, the prompt that goes on with a cut turn (the chat's own retry, a
Continue, an automatic resume of a chat or a worker, the recovery of a stalled turn) ends with
what Kiro Crew knows of the shell commands that turn left without a result
(`dashboard.cut_commands_fabric.with_cut_turn`); the turn's own message and row do not
change, and a turn with no command open is told nothing.

- **Stopped partway**, and that its later steps *may* never have run, is said when each of
  them ran as its engine's death was announced and its session has no process left as the
  prompt is built: after a crash its processes are signalled one at a time, so a shell can
  reach its next step in between.
- **May still be running, may have been stopped or may have finished** is said of any
  other, and of every one after a gateway restart or on macOS and Windows, where no command
  is recorded.

Both say to find out which steps took effect, and to ask before a second run that the person
ruled out or that could do harm: told only to check the current state, the model ran 24 of
67 cut commands again, and told to ask first, none of 68. The commands are read from the
record above as the death is announced, before it is emptied
(`agent_sdk.cut_commands_fabric.note_death`), and the chat keeps them until a later death
finds the call with a result, so the last of several deaths still tells of the first one's
command. A Task Runner step and a scheduled run start their work again in a new session,
which shows no call of the attempt before, so they are told the second text of any command
of that attempt (`cut_attempt`), except on the direct client, which keeps no record of its
open calls. Not seen: a process that left the command's session (`setsid`, a daemon, a
container, another host); and a command that finished by itself is told as stopped partway
when it did so between the announcement and its signal, or when its result was not delivered
and a background process that another call started is counted for it. Pinned by
`test_cut_commands_fabric.py` and `test_cron_engine_died_before_prompt.py`.

## Reconciliation: the kernel against the registry

Every other sweep in the gateway asks "is this pid one I still need?" and asks it
of a record. `runtime_reconcile.RuntimeReconciler` asks the kernel instead, and
compares both answers in **both** directions, because each direction is a
different leak:

| Direction | What it means | Action |
|---|---|---|
| `owned_dead` | A record names a pid that is gone, or one the kernel gave to an unrelated process. | Retract the record; tell the holder once. The stranger is never signalled. |
| `unowned_alive` | A process runs in this install's own agent slice and no record claims it, and it is not excluded as sandboxed tool work (below). | Count it. Kill only when every condition below holds. |
| `owned_alive` | The healthy population. | Reported as the denominator. |

`unowned_alive` and `owned_dead` are the SLI, published so an operator sees a leak
while it is small; the actions are what makes a non-zero reading temporary rather
than permanent. `test/e2e/process_inventory.py` uses the same three names for the
same reconciliation read from outside the process, so a published reading and an
external inventory describe one host state in one vocabulary.

One qualification on that shared vocabulary: `resource_status.slice_ownership`
publishes `unowned_alive` as every unclaimed slice pid, while the reconciler's own
reading subtracts the tool-marker exclusion. On a host doing long-lived tool work the
two therefore disagree by design, and the larger number is not a fault — it answers
"what is unclaimed", where the reconciler's answers "what this arm can act on".

A recycled pid belongs in `owned_dead` and not in the healthy population, which is
what makes the reading a usable safety number: a record whose pid now names a
stranger is the exact input that turns a sweep signalling by pid into a kill of
somebody else's process.

Mounted on the cleanup tick at
`session_cleanup.SessionCleanup._reconcile_runtimes_hook`, built once and
retained across ticks because the two-pass confirmation IS its state. Two whole-pass
refusals come first, because a half-read pass is the dangerous one: a kernel
reading that cannot be taken, and a registry that cannot be read, each refuse the
entire pass rather than acting on the half that answered. An incomplete active-pid
union does the same.

A refused pass reclaims nothing and publishes no counts, so it surfaces at WARNING
(`SessionCleanup._note_reconcile_refusal`): once per
`RECONCILE_REFUSAL_WARN_INTERVAL_SECS` (3600s) while the same reason persists, at
once when the reason changes, with the exact reason at debug every tick. The first
supported pass after a refusal logs the recovery and re-arms the warning
(`_clear_reconcile_refusal`).

The registry is every record this process can read for the data home, because the
slice is scoped to the data home too: the manager's live-pid union, the MCP backend
pidfile, both tracked pid files across every gateway pid, and the app backend's own
process table. An app backend runs in the slice and is none of the others.
`apps.backend.running_spawned_backend_pids` names the root pid of each backend this
process spawned, while its `Popen` handle says the child is running: a child that has
not been reaped keeps its pid, so the number provably names the backend, and one that
has exited leaves the registry instead of reading as a dead runtime. Where this
gateway's own wrap inserted a forking sandbox launcher -- the Linux namespace
launcher, whose `Popen` root is the launcher parent and whose forked child is the real
server -- that root's direct children are named too, because the handle alone would
leave the server (a sibling in the same slice) claimed by nothing. The table is
in-process memory, never `app_backends.pids.json`. That file lives in the
agent-writable data home and is only the stale-reap's record, so reading it for
membership would let a written row make any pid owned. The table claims a spawned
backend's root process, plus the launcher's forked server child where the wrap forks:
an adopted backend, the processes a backend forks BELOW that server child, and a
backend another process on this data home spawned are not in it.

### Leaked untracked runtimes: read every pass, reclaimed only on a user confirm

`session_pid`'s report-only arm finds a managed runtime reparented to init with our marker and in neither pid file. For a `claude` argv0 it also needs a runtime flag in argv (`-p`, `--print`, `--output-format` or `--input-format`, `_CLAUDE_RUNTIME_FLAGS`), so a helper the Claude CLI starts for itself, such as `claude __otel-server`, is not reported, counted or offered for reclaim. Every pass copies its current hits into the reading as `leaked_untracked`, `leaked_rss_bytes` (each root counted with its descendants) and `leaked`, Linux only. No scheduled arm acts on them.

`RuntimeReconciler.reclaim_untracked` is the one path that may, and its only caller is the owner-only `POST /api/system/leaked-runtimes/reclaim` with `{"confirm": true}`. A candidate must have been reported by a sweep and be detected again on a complete tracked snapshot. Each condition can only withhold: tracked, protected, leased or claimed; not a managed harness; no spawn marker; younger than the age floor; a `KIROCREW_SPAWN_HOME` that is absent or names another data home (the marker is shared by every install on this uid, and a sibling's runtime is tracked only in its own pid files); a live session leader or group leader other than itself (the session id comes from `platform_compat.read_proc_stat`, so a leader whose name is not UTF-8 still reads as live); no readable `KIROCREW_SPAWN_INSTANCE`; or any live process outside its own tree carrying the same instance. The last one is what keeps a live runtime's descendant safe: the stamps are inherited, so that runtime itself holds the instance. The start identity is re-read before `authorize_runtime_kill` and pinned into `_kill_pid_tree`, under the tenancy barrier, at most `min(session.reconcile_max_kills, DEFAULT_MAX_KILLS)` trees per call. At a budget of `0` every candidate is refused "kill budget spent" and audited `refused`.

### Why an unowned process is counted before it is killed

Absence from the record is evidence that something is unclaimed, not evidence that
it is abandoned. The unowned population on a healthy host is dominated by processes
with perfectly good owners that no *session* record describes: a Playwright
chromium tree owned by a browser panel, `mcp start-server` processes owned by a
stub connection, sandbox shim wrappers owned by a spawn in progress. Killing on
first sight would take a user's live browser out from under them and call it a leak
fixed. Such processes are present on a healthy host at rest and grow under load.

One class leaves the population before any of that, in `_unowned` rather than by a
condition: a pid carrying the `KIROCREW_SANDBOX_TOOL` marker whose argv0 is **not** a
managed harness. The sandbox chokepoint stamps that marker on every tree it spawns, so
a build, an `npx` install or a provisioning run is identified as tool work by
exec-time state a same-uid process cannot forge on another process, rather than by the
argv0 the name test reads. Both conditions are required, because the marker describes
a tree while the argv test is per process: the chokepoint takes harness argv on purpose
(`is_kiro_cli`), and a marked tool tree can spawn a harness, so an orphaned harness can
carry the marker without being tool work and must stay reachable. The exclusion is
therefore exactly the population the argv condition withheld already — the arm's reach
is unchanged, and what it removes is their count in `unowned_alive` on every pass and
the withheld-reason audit rows each would write (a "first pass unowned" row, then a
"not a managed agent process" row, per process identity). It removes no gate allow or
attribution: condition 3 withholds a non-harness pid before the gate is asked, so none
was ever written for one.
It FAILS OPEN, unlike every condition below: an unreadable marker leaves the pid a
candidate, because a sparing that fails closed would widen what escapes the conditions
on doubt.

So a kill needs all of these, and any one missing leaves the process alone and
merely counted (`RuntimeReconciler._why_not_yet`, `_reconcile_unowned`):

1. the per-pass kill budget is not spent — `runtime_reconcile.DEFAULT_MAX_KILLS` is
   the shipped value and `session.reconcile_max_kills` bounds it, with a ceiling
   equal to that default so the setting can only lower the budget and never raise
   it; the budget is re-read on every cleanup tick. At `0` the arm evaluates the
   local conditions (two-pass confirmation, argv, spawn marker, age, unclaimed,
   no live owned spawn instance, unchanged identity), counts each full candidate in `would_kill`, and signals
   nothing. The ownership gate and the teardown barrier are deliberately not
   consulted there, so no kill authorization is logged. A reconciler that is wrong about a whole population is wrong slowly
   enough to be noticed;
2. it was unowned on the PREVIOUS pass too, keyed on pid **and** process identity
   so a recycled pid cannot inherit the confirmation;
3. its argv names a harness this gateway manages
   (`runtime_reconcile.process_is_a_managed_agent`, the kill seam's own recycle
   guard asked here at the decision point). Most of the unowned population carries
   the inherited spawn marker and is not a harness — a Playwright chromium tree, an
   `mcp start-server` broker, a sandbox shim, another install's interpreter — and
   the seam declines every one. A sandbox shim is declined for what it WRAPS, not
   for being a shim: on Linux the namespace launcher is the pid a real agent runtime
   is tracked under, so the gate steps over the launcher and asks its positional
   rules of the wrapped argv (see [session.md](session.md) §Reclaim identity) — a
   launcher around an MCP probe or an app backend still answers "not a harness", and
   one around `kiro-cli` answers that it is. Asked here they are withheld by name; asked only
   inside the seam, each first collects a gate allow and the attribution that allow
   writes. The seam still re-applies it last, because a pid can change hands
   between the two answers;
4. it carries this install's own spawn marker (`KIROCREW_SPAWNED`, via
   `runtime_reconcile.process_is_ours`), so it is ours to end;
5. it is older than `runtime_reconcile.DEFAULT_MIN_AGE_SECS` — the same
   registration window seen from the other side;
6. neither table claims the pid, and an unreadable table counts as claimed;
7. no live owned pid outside its own tree carries its `KIROCREW_SPAWN_INSTANCE`
   (`RuntimeReconciler._instance_held_by_live_owner`, refusal reason "its spawn
   instance belongs to a live recorded runtime"). The stamp is inherited, so a
   `kiro-cli` an agent's shell tool starts carries its parent runtime's instance
   while appearing in no record of its own, and would otherwise be killed while the
   session that started it waits on it. An agent an MCP server starts is the same
   case: the session's `kiro-cli` starts each server with its own environment, so a
   workflow runner the server detaches, and each agent that runner starts, carry the
   runtime's instance even after the server exits and the runner reparents to the
   user manager (`test_runtime_reconcile_mcp_descendants.py`). Only a holder this pass found recorded and
   alive, leased or claimed can shelter a candidate, so a leaked tree cannot shelter
   itself and a tree whose recorded runtime died is still reclaimed. The anchor set
   is rebuilt each pass; until it is, the condition withholds. An unreadable instance
   on the candidate adds no refusal (the confirmed reclaim already refuses such a
   runtime); an unreadable process table, once a holder matches, withholds;
8. its process identity has not changed since classification, re-read in the
   instant before the signal;
9. the gate allows it — asked LAST among the authorities, because the allow path
   writes the kill attribution, so asking earlier would record a kill that never
   happened;
10. the teardown barrier commits, so a tenancy claimed after the verdict abandons
    the kill.

What the kill line records is the seam's own COUNT over the tree it walked, not a
verdict about the root: the seam signals every managed descendant it discovered and
can still withhold the root's signal afterwards, so the log and audit name the
count and the tree rather than claiming the root was killed.

Every kill decision and phase is audited in the SEL with `session_key` `gateway`
and `tool_kind` `process_kill` (`process_identity._audit_kill`):

- sweep decision rows (`audit_kill_decision`) record `allowed` or `refused` per
  pid;
- sweep phase rows (`audit_kill_phase`) record `killed` or `failed` with resources
  `allowed=N killed=M`, written only once the signal's result is known;
- the reconciler records `refused`, `killed`, `failed` and `would_kill`.

`allowed` never means killed: a phase re-judges every candidate, so only a
`killed` row says a signal happened.

Two counting rules keep the SLI honest. A call the kill seam answers by signalling
NOTHING (its own managed-agent check refused) is not a kill: counting it would
spend the whole budget on the same lowest pids every pass, forever, while the
reading reported kills and nothing changed. And a withheld pid is audited on a
CHANGE of reason, not every pass — most of the unowned population is permanently
withheld, and one row per pid per pass would evict the history an operator needs.

The dead direction acts immediately and needs no second pass: forgetting a dead
pid harms nothing and the lease holder learns its runtime died instead of waiting
out a timeout. A single liveness probe saying DEAD is still not enough on its own —
an unsignalable pid is an unknown, not an absence.

Retraction is three-valued (`retracted` / `failed` / `not-mine`) rather than a
bool. A row owned by a concurrent CLI or a predecessor gateway is a real dead
record this pass cannot remove, and a pid known only to the MCP backend pidfile, the
app backend table or the manager's in-memory union has no row in either tracking
file. Folding those
into the same `False` a real failure gets would publish one WARNING per stale pid
per tick for the gateway's life — a steady state reported as a fault.

The same rule sets the level of the two per-pass summaries. The dead-direction
line (`runtime_reconcile owned_dead=... forgotten=...`) is WARNING only when the
pass retracted a record or a retraction it owed failed, and the hook's
`Runtime reconcile: unowned_alive=...` line is WARNING only when the pass killed,
would have killed or retracted something. A reading made only of permanently
withheld unowned pids and `not-mine` records repeats every tick, so both lines
drop to DEBUG; the `kirocrew.session.runtime_reconcile` counter still counts every
pass, with each reading field as a nonzero flag rather than its raw count, because a
raw count as an attribute value opens a new series on nearly every pass.

### A per-chat copy's scope

A server gatewayd keeps one copy per chat runs in a transient scope of its own in
its engine's parent slice (`mcp-gateway-daemon-lifecycle.md`). That scope is not a
runtime's: no lease or tenancy covers it, the runtime gate is not asked, and it is
named `kirocrew-pc-<random>.scope` so no runtime-scope reader (`kirocrew-rt-`)
counts it. gatewayd names the unit when it builds the copy's argv
(`per_chat_copy.wrap_argv_for_copy`), whenever the scope wrap was really added
(an unscoped launch on a host that scopes included); with no scope wrap an argv's
`--scope` and `--` are a server's arguments and the wrap's, reads that name back off the same argv
(`scope_unit_of`), and once the copy's process has exited, however the copy ended
(its chat released it, its engine died, it was idle, gatewayd replaced it), stops
exactly that unit with `systemctl --user stop` (`stop_scope`, the scope
reaper's command and 15 s bound, run as a child process the event loop waits on
rather than on a worker thread, so many copies ending in one sweep hold none of
gatewayd's default executor): everything left in it ends, a browser the
server started in a session of its own included, and the scope is gone. Never a
pid lookup, a name pattern or any other unit. `test_per_chat_copy.py` pins the
naming and the stop.

When gatewayd itself is gone (SIGKILL, a crash, a kernel kill, a restart by the
gateway), the copy's process may be gone too while its browser keeps the scope.
That scope is ended by the reap that already ends a dead generation's backends
(`mcp_gateway/backend_record.py`, "A dead generation's pooled backends are reaped
by whoever finds its record" in `mcp-gateway-daemon-lifecycle.md`): the copy's row
in `<socket>.backends` carries its unit name as a third field, written before
systemd-run makes the scope (`- - <unit>` until the process exists), and the next
gatewayd at boot, holding the socket's singleton lock, or the manager after it
SIGKILLs a wedged daemon, stops each named unit with `stop_scope`. A gatewayd with
the runtime fabric switch off that meets such a record (an on daemon died) stops
the same units with the scope reaper's own `session_scope_reap._systemctl_stop`,
so off loads no fabric module; a unit systemd already collected then shows as not
stopped in the log line. A record with no unit, every record main writes, makes no
stop call and loads no scope module. The unit is the
dead owner's identity: a random name only that gatewayd gave a scope, recorded under
its own socket, so pid reuse cannot redirect it, and for a record nobody else
changed the reap stops no live gatewayd's copy, no engine's scope (`kirocrew-rt-`)
and nothing of another home. A row whose third field is not
`kirocrew-pc-<16 hex>.scope` is skipped and logged; the reap checks the name's shape
only. The record sits in the data home, which a chat's sandbox can write, so a
rewritten row can name any copy-shaped unit of the same user, another home's live
copy included. That gives the writer nothing new: a same-user process can already
stop that user's units and signal those processes itself.
A unit systemd no longer knows counts as stopped: a scope whose last process
ended is collected on its own, so `systemctl --user stop` answers "not loaded"
(exit 5), and `stop_scope` then asks `systemctl --user show -p LoadState` and takes
`not-found` as gone (shown on real systemd for a copy that exits, one SIGKILLed,
one leaving an orphan child, and a name never created). A stop that fails while
the unit is still loaded, or hangs past its bound, keeps its unit on the record for
the next gatewayd's boot reap. Known limit: a live gatewayd does not retry such a
stop, and a unit whose stop fails at a boot reap is logged by name at warning and
not tried again (the reap removes the record). A clean stop (SIGTERM, a restart by the gateway, the sharing switch, an
upgrade) ends the copies' processes in `pool.shutdown_all`, then waits up to
`shutdown_budget.COPY_SCOPE_STOPS_SECS` (5 s, counted in
`TOTAL_SHUTDOWN_BUDGET_SECS`, so the supervisor's grace covers it) in all for their scope stops
(`per_chat_copy.finish_scope_stops`); a unit still live after that is written to
the record as `- - <unit>` instead of the record being removed, so the next
gatewayd's boot reap stops it (`test_per_chat_scope_clean_stop.py` runs the real
`run_gatewayd` ending). Stated limit: when gatewayd dies and no new gatewayd starts and the manager's reap
does not run (the gateway is gone too), the scope lives until the next start of a
gatewayd on that socket. `test_per_chat_scope_reap.py` pins the record and the
reap.

### Platform scope

The kernel side of the unowned direction is Linux-only. It reads
`session_scope_reap.instance_slice_pids`, which enumerates `cgroup.procs` of this
install's per-instance child slice and each transient scope beneath it, those in a
Shared Crew per-principal slice included (`session_scope_reap.agent_scope_dirs`); an
unresolvable slice returns the EMPTY set and the pass then has nothing to compare.
Scoping to the per-instance child slice, not the shared parent, is what stops a
co-resident gateway's process reading here as one of ours with no record.

`session_scope_reap.reap_abandoned_agent_scopes` likewise reports
`supported=False` off Linux, without cgroup-v2 delegation, or with no
per-instance slice directory. The scope naming degrades the same way:
`sandbox.name_scope_unit` returns the argv unchanged wherever
`cgroup_scope_argv` hands back the bare command, and the runtime logs the unit
systemd actually received rather than one re-derived from the token, so a host
with no scope never announces one.

The `owned_dead` direction is portable: it compares records against liveness and
process identity and needs no cgroup.

## Identity: one ladder, and a pid that records its tenants

A pid answers per PROCESS, and one kiro-cli process hosts many ACP sessions, so on
a shared runtime a pid-keyed identity lookup succeeds with whichever session
published last. A wrong name is worse than no name, because the caller cannot tell
it is wrong.

**Client side** — `mcp_caller.resolve_own_identity` is the single ladder every
client-side consumer shares, so the rungs cannot drift between files. Strongest
first: (1) the protected member binding for this process, where an EMPTY string is
a refusal that must never fall through; (2) the signed per-SESSION token on this
process's own element, above the env var because a warm-pool rekey makes the env
stale; (3) `KIROCREW_SESSION_KEY`; (4) the `session_pid_<pid>.txt` mapping, by the
launcher-exported `KIROCREW_HOST_PID` and then by ancestor walk. Rung 4 is the one
that cannot express the tree it reads, so it REFUSES on a shared pid rather than
answering, and every caller that reaches it at all is warned. It never raises: an
identity source that can raise turns a resolvable session into a crashed tool call.

**The mapping** — `session_pid_sig` publishes `session_pid_<pid>.txt` with a
`session_pid_<pid>.sig` MAC sidecar keyed by a subkey of the SEL trust root
with the pid bound into the MAC. The root key is refused to the agent's file
tools and `VISIBLE` to a sandboxed shell, the residual `AGENTS.md` carries.
The `.txt` carries a `tenants=<n>` line and one `tenant=<key>` line per member.

Read it through the mapping readers, not the string ones. `read_session_pid_mapping`
(lenient) and `verify_session_pid_mapping` (MAC-verified) return a
`session_pid_sig.PidMapping` whose `session_key` is non-empty only when the pid
names exactly one session; otherwise `tenants` / `tenant_count` carry what is known
and `refusal` says which kind it is (`REFUSAL_ABSENT`, `REFUSAL_MALFORMED`,
`REFUSAL_RECYCLED`, `REFUSAL_CO_TENANT`). `read_session_pid_txt` and
`verify_session_pid` are the thin `str` views of those two, kept for the historical
callers: they answer `""` for every refusal, so a caller written against them
cannot tell a co-tenanted pid from an absent file — which is the misattribution
this section exists to prevent. The refusal kind matters at the auth boundary
because a recycle is reported only after the signature verifies, so it is the
publisher's attested statement rather than ambiguity about who is calling.

**Server side** — the `.txt` is agent-readable, so membership in the roster is
necessary but never sufficient: a co-tenant can read a sibling's key out of it and
declare it. On a shared pid the caller must additionally present an
`X-Session-Token` that `session_token_sig.verify_session_token` resolves to
exactly the declared key. The full eight-step check —
`socketsec.check_peer_is_self`, the peer pid,
`peer_resolve.resolve_peer_identity(..., signed_only=True)`, the mismatch denial,
the shared-pid token demand, the unverifiable-MAC arm, the live-manager arm, and
the unresolved arm that proceeds under today's semantics — is specified in
[dashboard-token-auth.md](dashboard-token-auth.md) § *Unix-socket transport:
kernel-attested `X-Session-Key` (POSIX)* and is not repeated here.

The sidecar publication contract itself lives in [session.md](session.md) §
*session_pid sidecar contract*. Topology is pinned by
`test_identity_topology.py`.

**Liveness attribution** — `acp.liveness` states per probe whether it survives a
shared process tree, rather than claiming it for the module. The cmdline match keys
shell evidence to this session's in-flight command and attributes. The movement and
socket probes read the WHOLE tree, so a co-tenant's build reads as this session's
progress and a co-tenant's backend connection suppresses this session's wedge
signature — both err toward forbearance, which costs detection latency and no work.
The one reading acted on at once, the model-wait DEAD, is gated on a declared
`tenancy` callable: with co-tenants it degrades to UNKNOWN tagged
`liveness.EVIDENCE_SHARED_TREE`. Where attribution is impossible the verdict
degrades to UNKNOWN, never to a kill.

### A per-chat MCP copy ends with its chat, through gatewayd's reap

A server gatewayd keeps one copy per chat runs, once the chat has called it, as a connection-private backend of gatewayd started from the chat engine's launch ([mcp-gateway-daemon-lifecycle](mcp-gateway-daemon-lifecycle.md), "A per-chat copy starts as the chat's engine starts its children"). It is not a runtime, so no lease, tenancy or `authorize_runtime_kill` call covers it. Its kill path is gatewayd's own:

| Trigger | Path |
|---|---|
| the gateway revokes the session's grant (`http_session.revoke_http_session`) | `http_front_stop.apply_revoke` -> `_drop` -> `http_per_chat.release` |
| the session's engine is gone or its pid recycled (every 30 s) | `http_front_stop.sweep_gone` -> `_drop` -> `http_per_chat.release` |

`release` ends the copy only when no live grant holds its key (a chat and the sub-agents on its process share one copy), and `PerChatCopy.close` closes its daemon connection; `connection._teardown_connection` then hands the backend to the pool's tracked reap (`pool.spawn_shutdown`), the path every connection-private backend takes. A gatewayd restart ends every copy with the daemon (`pool.shutdown_all`, and the next daemon's reap of the backend record for one that died without it): the person loses that copy's state, a browser server's open page included, and the chat's next call after the re-grant starts a fresh copy. `test_http_per_chat_grant.py` pins the release on revoke, on the sweep, and the copy kept while a sub-agent's grant still holds it.

## Sharing: harnesses, sign-in and extension points

These hold with the runtime fabric on. The rules are spelled out above; this section says
what a new harness, server kind, workspace or loading rule has to answer, and what sharing
an engine opens between its sessions.

### Harness parity table

Which harness does what on a shared engine. A cell is membership in the set or table named
beside it (`agent_sdk/backends_sessions.py`, `agent_sdk/backends_mcp.py`), never the
absence of another harness ([harness-parity](harness-parity.md), H6). "Main's" means the
harness keeps what main does there.

| | KAS | codex | claude | goose | deepseek |
|---|---|---|---|---|---|
| Shares chats (`CHAT_RUNTIME_SHARING_HARNESSES`) | default on | switch, off | switch, off | switch, off | switch, off |
| Oldest engine that shares | 0.66.117 (`KAS_CHAT_SHARING_MIN_ENGINE`) | 2.3.0 (`CHAT_SHARING_MIN_VERSIONS`) | 0.94.0 | 1.57.0 | 0.2.0 |
| Two sessions' servers of one name stay apart (`ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION`) | recorded | recorded | recorded | recorded | recorded |
| Cron runs, app turns and workflow steps share too (`ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS`) | yes | yes | yes | yes | yes |
| Crew's servers over the HTTP front (`ACP_BACKENDS_HTTP_CREW_MCP`) | yes | main's | main's | main's | main's |
| Stdio servers named per session, started at first use (`ACP_BACKENDS_SCOPED_LAZY_MCP`) | yes | main's | main's | main's | main's |
| Leaves its engine while idle (`ACP_BACKENDS_IDLE_HIBERNATION`) | yes | main's | main's | main's | main's |
| Emptied engine kept as a spare (`ACP_BACKENDS_WARM_SPARE`) | yes | no | no | no | no |
| Bots share one engine (`ACP_BACKENDS_BOT_SHARED_RUNTIME`) | yes | no | no | no | no |
| Default limit lifts (`SHARING_ON_BY_DEFAULT`) | yes | main's | main's | main's | main's |

Every other harness runs one process per session, as on main. A codex engine takes no new
session once one has left it (`chat_closes_on_departure`).

### Sign-in on a shared engine

- **One store per gateway.** MCP sign-ins live in one vault for the whole gateway
  (`acp/kas_secret_storage.py`), keyed by the server's URL, headers and OAuth config and by
  no person, with the fabric on or off. The last sign-in to a server is the one every
  session uses, a teammate's on a Shared Crew gateway included.
- **One sign-in at a time per engine.** A second one waits for the first and then starts by
  itself; the waiting chat is told which chat holds the card.
- **The card goes to the chat that called.** Each chat has its own connection to a remote
  server, so each chat meets its own 401. Where the engine names no caller (a
  sub-agent called), a chat of the same pool that can draw the card gets it, a teammate's
  possibly ([acp-client](acp-client.md), "KAS MCP OAuth sign-in").
- **A failed sign-in closes the engine to new sessions**, when a live chat was shown its
  link: the engine keeps the client the server may have forgotten, and only a new engine
  registers again. The chats on it stay.

### Extension points

A new kind of thing plugs in where one question is asked, and the answer for a kind nobody
registered is the conservative one.

| Adding | Answer here | With no answer |
|---|---|---|
| an MCP server kind | Is it safe to share: the shareability rule and its per-server switch ([mcp-shareability](mcp-shareability.md)). May the HTTP front replace its entry: `fabric_session_verdict.http_replace_scope` | a person's stdio server follows main's sharing rule; one that is not shared runs once per chat (`acp/kas_mcp_session_scope.py`) |
| a remote workspace | `SessionFacts.remote_workspace`, read by `join_refusal` and `may_hibernate_early` | its session keeps an engine of its own, at a whole engine's price, and is not hibernated early |
| a loading rule (when a server starts, which servers a session gets) | The start: `kas_mcp_lazy.py` behind `ACP_BACKENDS_SCOPED_LAZY_MCP`. The set: `worker_mcp_selection` and its grants, kept on the execution record | the servers the agent's spec gives, started as the harness starts them |
| a harness | A row in `CHAT_RUNTIME_SHARING_HARNESSES`, then its recordings in the sets above | one process per session, with a refusal code that names the missing recording (`unrecorded_reason`) |
| a reason to stay off a shared engine | A field of `SessionFacts` with one owner, and its code in `metrics.chat_runtime_share.FABRIC_REFUSAL_REASONS` | the fact is `None` and changes no answer |

### What bounds automatic work

Where chats share engines the count limits are lifted, so what holds a conductor's workers,
cron runs and workflow steps back is the agent budget: memory, priced per turn and per
engine ([adaptive-concurrency](adaptive-concurrency.md)). A create waits on the create-rate
window and a Bot on its own worker limit; no count cap stands behind them. A conductor that
dispatches 1,000 items gets 1,000 sessions, of which as many run at once as the budget
holds.

### What sessions of one engine can reach

The gateway runs one pool, so these reach across every session it admits, the owner's and a
teammate's alike. On main the same holds inside one session tree. The tool gate is not
among them: it judges each call by its own session's policy and profile.

- **Tokens.** A stub the HTTP front did not take over carries its session token in the
  process environment, which any shell on that engine can read. A session that presents a
  neighbour's token calls gateway routes as that neighbour, with the neighbour's profile,
  its Bot's memory store and the rights of a turn the owner has running.
- **Files.** Each chat has a scratch folder of its own on KAS, so equal names do not
  collide, but the folders, `TMPDIR` and the engine's log are readable by the engine's
  other sessions, and a file on disk is not redacted.
- **Remote sign-ins**, as above.
- **An engine's death, its heap and its one node thread** reach every session on it
  (above). An engine that asks for the sandbox has it for all of them: the others' entries
  go back to the engine once before their next turn
  ([mcp-gateway-daemon-lifecycle](mcp-gateway-daemon-lifecycle.md)).
- **No AWS access for a shared chat.** A process has one bearer and a record could not say
  which chat asked, so the vend is refused, as main refuses it for a shared chat.

## Guards

### Two ratchets

Both are counts of a pattern the refactor is removing. Each may fall in any change,
and a change that lowers one records the new number in the same commit. Neither
rises for a site a change adds, except for an exception a maintainer has accepted
and recorded beside the entry: `BYPASS_SITES` records two, the stdlib-only guest
script `remote_session/workspace_tools.py` and the stdlib-only host pod job
`cloud/host_pod_job.py` (its one group signal in `stop_job` stops a detached job it
started in a session of its own), neither of which can import the gate.

- `test/test_kill_chokepoint_ratchet.py` — `BYPASS_SITES` counts, per module, src sites that
  call a kill primitive without going through the gate. It also pins what a falling
  count has to MEAN: `ATTRIBUTED_KILL_PATHS` must call the gate
  (`test_attributed_kill_paths_consult_the_gate`), pass both `reason` and `caller`
  (`test_the_gate_call_names_a_caller_and_a_reason`), and act on the verdict
  (`test_the_gate_verdict_is_acted_on`) — a count driven to zero by renaming the
  primitives, with nothing logged, would satisfy a bare ceiling and leave the field
  as undiagnosable as before. A positive control
  (`test_the_needles_match_a_known_call_site`) stops an empty scan reading as total
  success.
- `test/test_pid_reader_ratchet.py` — `_BASELINE` counts, per file, src sites that
  read a runtime's pid, by AST rather than grep so reflective reads survive nesting
  and wrapping. A site whose reading genuinely belongs to the module that owns the
  pid carries an owner marker and is counted apart, in the second number of its
  file's entry, so marking a site is a visible act rather than a silent exemption.
  The exact-match test refuses a stale entry in either direction: an entry left
  above the real count leaves room for a future reader to fill silently.

The baseline is an invariant of the tree, not of a branch. The kill-chokepoint
baseline is one total, so whoever merges after someone else re-measures on their
own tree. The pid-reader baseline is one line per file, so two changes to different
files merge with the table right and two changes to one file conflict on its line.

### The leak and chaos gates

`test/e2e/test_process_leak_invariant.py` boots one real gateway on a throwaway
data home, drives several dashboard sessions through a full turn each, closes every
one, and then asks the kernel and the registry what survived. Four populations must
be empty: live pids in the instance's own agent slice that any session created
(with the gateway's own background runtimes as the one documented residue, bounded
by count and identified by the agent they run), managed MCP stub processes,
registry entries naming a process that is gone, and crew-log write handles held by
the gateway.

Two design points carry the gate. It runs a real gateway SUBPROCESS because two of
the four assertions are about the gateway process itself — `/proc/<pid>/fd` is only
the gateway's fd table when the gateway is its own process, and an agent slice is
only this instance's when the instance has its own data home. And the live PEAK is
asserted BEFORE the teardown, because "nothing survived" is also what a run
produces when nothing ever started.

Two switches, for the same reason: `KIROCREW_E2E` lifts the module skip, and
`KIROCREW_E2E_REQUIRE` turns an unmet precondition from a skip into a failure,
because pytest counts a skip as a pass. The nightly job asserts the suite reported
its expected passing count rather than trusting a zero-failure exit.

`test/e2e/test_process_chaos.py` covers the external-death direction: kill a
runtime root from outside and the registry must forget it and the lease holder must
recover.

## Known gaps

- **A process a force-ended session detached stays until its engine ends.** On a shared
  engine a force end stops the process tree of the command the session has running
  ([learn-cron-dashboard](learn-cron-dashboard.md)). A process that left that tree on purpose
  (`nohup … &` after its shell exited, a daemon) is under no session Kiro Crew can name, so
  it waits for the engine's last tenant; the engine takes no new session from the force end
  on. There is no process group or cgroup per chat, because the engine starts the tool
  processes itself. On macOS and Windows the command tree is not signalled either: neither
  can pin a process against pid reuse. The run then says so: its kill failure reads that the
  command could not be read and may still be running.
- **Some of a Windows tree whose root exited is kept, not ended.** The next gateway ends
  the descendants an `AcpRuntime` recorded, by exact identity, but not an `AcpClient` tree,
  a descendant created after the last recorded pass, a token-less row, or a process the
  recorder's walk never reached: the sweeps end none of those ([session](session.md),
  "Reclaim identity").

- **A session token binds only where the tables can speak.** `X-Session-Token` is
  a bearer: a same-uid process that can read `/proc/<pid>/environ` can present a
  neighbour's token. On a shared pid, a declared key is refused
  `peer_session_unbound` unless a lease or a tenancy places it on the nearest
  chain pid (`session_keys_bound_to_pid`, read by
  `token_auth._bound_session_keys_on_chain`). The residual gap is the empty case:
  when neither table speaks about the pid the check changes nothing and the token
  keeps fail-open bearer semantics.
- **The `tenancy` seam in `acp.liveness.LivenessOracle` has no production
  declarer.** All four construction sites take the single-tenant reading, so the
  model-wait DEAD verdict is not degraded on a shared runtime. Wiring it means
  passing a lease-plus-claim count from each site.
- **`providers/base.py` still exposes process-shaped members.** Abort does not use
  them: it takes the opaque `RuntimeAbortTarget` from `runtime_abort_target()`. The remaining members are the bulk of what the pid
  reader ratchet still counts; each needs classifying as a session-level question,
  a runtime handle, or a reading whose owner is the module that holds the pid.
- **Chat sharing follows the runtime fabric, or main's preview with it off.** With the `runtime_fabric`
  preview on, a gateway shares chats of one trust scope on a harness whose switch is on
  (KAS on an engine at the floor). With it off, the `chat_runtime_sharing` preview (ACP runtime sharing)
  works as on main, and with only Runtime Fabric on the per-harness switches sit
  under the Runtime Fabric row. The members
  are KAS (its switch on by default), codex (off by default), claude (off by
  default), goose (off by default; a
  goose Side Chat never shares, because its goose home is the process-wide
  `GOOSE_PATH_ROOT`) and deepseek (off by default; a
  deepseek Side Chat never shares, because its READ_ONLY proof is recorded per
  process). Off KAS only dashboard chats share with the runtime fabric off; with it on,
  cron runs, app turns and workflow steps do too ("Harness parity table", above). kiro-cli is not a member,
  because some of its session-control frames name no session. A shared codex
  process takes no new chat once any chat leaves it and dies with its last chat
  (`chat_closes_on_departure`, read by `RuntimeOwnership.release`): codex's
  `session/close` leaves the departed session's MCP fleet running, so this bounds
  the leftover fleets to cap-1 per process instead of one per chat turnover. goose
  does not set it: its `session/close` drops that session's agent
  (`AgentManager::remove_session_if_loaded`, goose v1.57.0
  `crates/goose/src/execution/manager.rs`), and the agent's stdio MCP servers run
  under rmcp's `TokioChildProcess`, whose drop kills the child (rmcp 3.4.1
  `transport/child_process.rs`, `ChildWithCleanup`), so a departed goose chat
  leaves no MCP server behind.
- **Membership is narrower than the slice it is compared against.** The app
  backend table claims each spawned backend's root process, plus that root's direct
  children where the gateway's wrap inserted a forking sandbox launcher (so the
  launcher's forked server child is covered). An adopted backend
  (one found already listening on its port), the processes a spawned backend forks
  BELOW that server child, and a backend spawned by another process on this data home
  are in no record, so
  when they run in the slice they are unowned on every pass, and what keeps them
  unsignalled is the argv condition rather than an ownership record. A long-lived
  sandboxed subprocess is the other case and answers by identity
  instead: the sandbox chokepoint stamps `KIROCREW_SANDBOX_TOOL` on its whole tree
  and `_unowned` excludes a pid that carries it and is not a managed harness, so
  tool work leaves the candidate population on exec-time evidence rather than on
  its argv0. Both conditions are required because the marker is inherited while the
  argv test is per process: a harness leaked inside a tool tree carries the marker
  without being tool work, and stays a candidate. The excluded population is
  therefore exactly the one the argv condition withheld already — the kill arm's
  reach is the same, and what the exclusion removes is their count in
  `unowned_alive` on every pass and their withheld-reason audit rows. It removes no
  gate allow or kill attribution, because the argv condition withholds them before
  the gate is asked.
