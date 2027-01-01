---
title: Idle session pressure recycle — free memory when many small idle chats fill it together
summary: "Accepted 2026-12-30 by maintainer bolichen97 in [the decision on #62907](https://github.com/kirodotdev/KiroCrew/pull/62907#pullrequestreview-6564699685), off by default and opt-in. Nothing built on main; tracks [#62528](https://github.com/kirodotdev/KiroCrew/issues/62528). An opt-in pass that recycles the oldest idle chats, one per pass, when the host memory guard's pressure trigger holds for a minute and the guard found no tool tree to stop; it skips workers bound to an open work-ledger item and leaves held notes on the slot. Verified at `7cce5a961d`."
status: accepted
kind: change
author: rnoack1 (drafted with an agent session)
created: 2026-12-30
last-audited: 2026-12-30
audited-at: 7cce5a961d
doc-pr: 62907
implementation-prs: []
tracking-issues: [62528]
supersedes: []
superseded-by: []
---

# RFC: Idle session pressure recycle

Status: accepted. Maintainer bolichen97 accepted the design as it reads at
`db93ed4d09`, off by default and opt-in, in
[the decision on #62907](https://github.com/kirodotdev/KiroCrew/pull/62907#pullrequestreview-6564699685).
The two open questions are answered under "Decided questions" (§7). Nothing
built yet; tracks [#62528](https://github.com/kirodotdev/KiroCrew/issues/62528).

This RFC **extends** [`rfc-host-memory-guard.md`](rfc-host-memory-guard.md). It does
not replace or edit it. Where the two overlap, that document's decisions stand.

It goes RFC-first, as its own pull request, for two reasons:

1. It adds a new kind of automatic recycle. The layer is off by default, but
   once on, it recycles sessions that no current rule would.
2. `rfc-host-memory-guard.md` §9 lists "any change to the idle RSS recycle" as out
   of scope, and its fast layer "never recycles a session". This RFC adds a
   recycle that the earlier design kept out on purpose.

Code paths without a leading directory are under `src/kiro_crew/`. Every symbol
below was checked by grep at `c988e835ca` (origin/main, 2026-12-30); the symbols
added for §7 were checked at `7cce5a961d`.

## 1. Summary

Crew frees memory today in two ways: it stops the heaviest tool tree under
pressure, and it recycles one idle session that is over a fixed per-session size.
Neither one helps when **many idle sessions, each under the per-session size,
together** fill the agent slice or the host. This RFC adds a third, opt-in layer.
While pressure holds and the memory guard has nothing left to stop, it recycles
idle sessions oldest first, one per pass, until memory drops below a lower mark.

## 2. The gap

| Layer | Where | Acts on | Why it misses this case |
|---|---|---|---|
| Host memory guard | `session_memory_guard.py`, `pressure_reclaim` | the one heaviest tool tree, while `ResourcePressureNotifier.guard_trigger` returns an arm (`critical`, `fall`, `psi` or `psi-cgroup`) | it never recycles a session, and an idle chat has no tool tree to stop |
| Idle RSS recycle | `session_cleanup.py`, `_rss_threshold_check`; `session.watchdog_rss_max_mb`, default `DEFAULT_WATCHDOG_RSS_MAX_MB = 4096` | one idle session over the per-session size | per session only; many sessions under the size are never candidates |
| Conductor guidance | `rfc-host-memory-guard.md` §4 | a conductor may close idle finished chats it dispatched | only chats a conductor owns, and only when a conductor is running |

### Measured case

On one host, 82 idle chats, about 1.7 GB each on average (most of it each session's
own copy of its MCP servers), reached about 139 GB against the agent slice's `memory.high`
of about 138 GB. The slice recorded about 8.3 million `memory.events high` events,
and `memory.pressure full avg10` read about 95: the agent processes spent about 95%
of wall time stalled in reclaim. The gateway still answered `/api/status` in about
13 ms. No session was over the per-session size, and no tool tree was large.

The guard trigger already covers this case. The memory figure that
`resource_status` classifies is the tightest of host `MemAvailable`, a container
limit, and the headroom left under `kirocrew-agents.slice`'s own ceiling
(`subagent_parts/host_memory.py`, `_available_memory_gb`; the ceiling is
`min(memory.high, memory.max)`, see `resource_status_agent_ceiling.py`). With the
slice about 1 GB over `memory.high`, that headroom is below the default
`agent.resource_critical_gb` of 2, so the posture reads critical and
`guard_trigger` returns `critical`. The trigger fires. What is missing is an
action: the guard finds no tree to stop.

### What apps do today

An app can run a host timer that reads the slice's cgroup v2 files and kills the
oldest idle runtimes. That works, but:

- it needs a scheduler outside the gateway, such as `systemd --user`;
- it needs cgroup v2;
- it guesses idleness from process age, because it cannot see turn state;
- it kills processes, so it cannot flush a chat's pending writes first.

The gateway has none of these limits.

## 3. Goals and non-goals

Goals:

- Free memory under pressure from many idle sessions, with no host timer and no
  cgroup v2 requirement.
- Never recycle a session with a turn in flight or starting.
- Never lose a pending write (such as deferred notes) to a recycle.
- Off by default.

Non-goals:

- Any change to the host memory guard's tree stops.
- Any change to the per-session idle RSS recycle or its default.
- Reclaiming runtimes left over while the gateway is down.
- Reducing per-session memory (for example, sharing MCP servers). That is the
  better long-term fix, and this layer is a backstop, not a substitute.

## 4. Design

### 4.1 Trigger

Run on the same notifier sample the host memory guard uses. The layer works in
episodes.

An episode **starts** when all of these hold:

1. `guard_trigger` returns an arm.
2. The memory guard's last pass found no tree to stop.
3. The trigger has held for at least `session.pressure_recycle_hold_secs`
   (default 60 s), so a short spike does nothing.

While an episode runs, each sample may take one pass, even after `guard_trigger`
returns no arm. Condition 2 still applies to each pass: a tree to stop goes to
the guard first.

An episode **ends** once the posture is no longer tight or critical **and** the
stall figure is below `session.pressure_recycle_stop_psi` (default 5). The stall
figure is the host's PSI `full avg10`, or the visible cgroup's stall share where
the memory cgroup is out of view, the same two figures the guard's `psi` and
`psi-cgroup` arms read. The start bar is 10 and the end bar 5, so the layer does
not flip on and off near one bar.

### 4.2 Candidates

A session is a candidate only when:

- it is idle: no turn in flight, starting or queued, and no injection in progress;
- it has been idle for at least `session.pressure_recycle_min_idle_secs`;
- it is not persistent and not a channel session (the same skips as
  `_rss_threshold_check`);
- its recorded pid is provably still its own runtime (the same check as
  `_rss_threshold_check`);
- its harness launched no background work recently (the same check as
  `_rss_threshold_check`);
- it has no attached sub-agent work: `_has_attached_subagents(key)` answers
  false, asked as late as possible before the reset, as `_rss_threshold_check`
  does. A free semaphore only means the parent's own turn ended; sub-agents it
  started keep running on that runtime, and `skip_if_busy` does not see them;
- it is not a worker bound to an open work-ledger item:
  `worker_holds_open_item(key)` (`work_ledger_writes.py`) answers false. That
  check fails closed, so an unreadable binding skips the session (§7 question 2).

### 4.3 Which runtime

The layer picks a runtime, not a session, because resetting one co-tenant of a
shared runtime frees little while the process lives.

- A runtime counts only when every session on it is a candidate.
- Runtimes that host one session come first. Among those, pick the one idle the
  longest; ties go to the larger tree.
- A shared runtime comes after them. Its sessions are reset one per pass, idle
  longest first, so the process exits after the last one. This is the same
  one-reset-per-runtime-per-tick rule `_rss_threshold_check` keeps.

### 4.4 Action

One recycle per pass, through `reset(key, expect_session=..., skip_if_busy=True,
skip_if_injecting=True)`, the same call the idle RSS recycle makes. The pass does
not flush deferred notes. A note held on an idle slot stays on that slot through
the reset, for the normal flush seams to deliver (§7 question 1).

Memory is re-read on the next sample before any further recycle.

### 4.5 Visibility

- One log line per recycle: the session, its idle age, its tree size, the
  posture, and the PSI figure.
- A notice in the owning chat, so its owner knows why the next turn starts fresh.
- A count of pressure recycles in the resource status.

### 4.6 Config

| Key | Default | Meaning |
|---|---|---|
| `session.pressure_recycle` | `false` | turns the layer on |
| `session.pressure_recycle_hold_secs` | `60` | how long pressure must hold first |
| `session.pressure_recycle_min_idle_secs` | `1800` | the idle floor |
| `session.pressure_recycle_stop_psi` | `5` | stall figure below which an episode ends |

## 5. Safety

1. A session with a turn in flight is never recycled: `skip_if_busy` and
   `skip_if_injecting` answer under the reset's own lock.
2. A session with attached sub-agent work is never recycled:
   `_has_attached_subagents(key)` is asked just before the reset (§4.2).
3. No pending note is lost: the hold lives on the slot, not the runtime (§4.4,
   §7 question 1).
4. A worker bound to an open work-ledger item is never recycled (§4.2, §7
   question 2).
5. One recycle per pass, and at most one per runtime per pass, with memory
   re-read in between, bounds the damage of a bad reading.
6. The layer never stops a process directly. A recycle is the same session reset
   a user or the idle RSS recycle already triggers, so it adds no new kill path.

## 6. Rollout

1. This RFC, as its own PR.
2. One implementation PR: the trigger, candidate pick, reset (with no flush of
   deferred notes), log line, chat notice and config keys, with tests for each
   safety rule, including one that a session with attached sub-agent work is
   skipped, one that a worker bound to an open work-ledger item is skipped, one
   that a note held on an idle slot is still held after the reset, and one for
   the episode end bar.
3. After it ships, apps that run their own host timer for this case can drop it.

## 7. Decided questions

Both answers were checked at `7cce5a961d` (origin/main, 2026-12-30).

1. **Can a deferred note still be pending on an idle slot past the floor?** Yes,
   but the reset does not lose it, so §4.4 adds no flush. A note can stay held on
   an idle slot in three ways:
   - a restart restores the hold into an idle slot
     (`_read_deferred_notes`, `dashboard/slot_persistence/metadata_codec.py`), and
     `flush_restored_hold` (`dashboard/slot_buffers.py`) delivers it only when the
     next turn starts;
   - a flush that raises puts the unwritten notes back for the next flush
     (`_flush_held_notes_if_idle`, `dashboard/chat_api/slot_note.py`, and the
     cycle-end flush in `dashboard/chat_turn/queue_cycle.py`);
   - a note still waiting for its durable write stays held with its suffix
     (`AWAITING_DURABLE_WRITE` in `flush_deferred_notes`).

   The hold is `slot._deferred_notes` plus the slot's metadata line. The runtime
   reset (`session_lifecycle_parts/teardown.py`) never reads or clears it. Each
   note is stamped with `effective_session_key(slot)`, which derives from the slot
   key (`dashboard/chat_utils_slots.py`), so the stamp still matches after the
   reset and the flush does not drop the note as rebound. The reset keeps the
   hold, and the same seams that would deliver it without a reset deliver it to
   the fresh session: a ready note at the next turn's start, and one still
   waiting for its durable write, or whose flush raised, at a later flush. A
   flush from the pass would add a new delivery path with no turn to receive the
   note's context.

2. **Should a session a conductor dispatched be left to that conductor?** Yes,
   while its item is open: skip a worker for which `worker_holds_open_item(key)`
   (`work_ledger_writes.py`) answers true (§4.2). The conductor has no recycle or
   reset path of its own (none in `conductor_*.py`, `work_ledger*.py` or the
   work-ledger handlers), so "leave it to the conductor" means "do not recycle
   it", not "hand it over". The same check already keeps a bound worker's tab
   through the idle sweep (`crew_bound_on_disk`, `dashboard/slot_retention.py`),
   and it fails closed, so an unreadable binding also skips. Once the item is
   terminal the worker is an ordinary candidate. The conductor's own session gets
   no special rule: when it is idle past the floor with no attached sub-agent
   work, it is a candidate like any other.
