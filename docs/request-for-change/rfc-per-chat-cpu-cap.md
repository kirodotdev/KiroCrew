---
title: Per-chat CPU cap, and agent ceilings on a system-service gateway with no user manager
status: draft
author: unstablebrainiac (drafted with an agent session)
created: 2026-12-08
last-audited: 2026-12-08
audited-at: b9e7d0ce17
doc-pr: null
implementation-prs: []
tracking-issues: [49042]
supersedes: []
superseded-by: []
---

# RFC: Per-chat CPU cap, and agent ceilings with no user manager

Status: draft. Every code reference below was read at `b9e7d0ce17` (origin/main,
2026-12-08). Code paths without a leading directory are under `src/kiro_crew/`.

This goes RFC-first because it makes two decisions the contributing guide lists as
large: it changes a default (a hard CPU cap on every agent tree, off today), and it
changes the unit file `kirocrew service install` writes on users' machines
(`Delegate=yes`), which moves where the gateway's resource boundary is drawn.

## 1. Problem

One chat can take the whole host. On a 192-core Linux host running the gateway as
the installed system service, one chat's shell commands (12 parallel log queries,
each fanning out into 16 workers, about 1,800 child processes) drove load to 549.
New chats then took 140 s to start, and every other chat on the host slowed with it.

Two gaps let that happen.

1. **No hard CPU cap.** `cgroup_scope_argv` in `sandbox_slice.py` gives each agent
   tree a scope with `CPUWeight=50`. A weight is a share under contention, not a cap:
   a tree with hundreds of runnable processes still gets most of every core, because
   each runnable task competes. `CPUQuota` exists, but only opt-in through
   `resource_limits.max_cpu_percent` (`_cgroup_limits_from_config` in
   `sandbox_cgroup.py`).
2. **No ceilings at all without a user manager.** The scope is a transient
   `systemd-run --user --scope`, which needs the account's systemd user manager.
   `_probe_cgroup_scope` in `sandbox_cgroup.py` answers unavailable when it is not
   running, and then every spawn runs in the gateway's own service cgroup with no
   process, memory or CPU ceiling of its own, behind one SECURITY warning. That is the
   normal state of a system-service install on an account with no login and no linger
   (`loginctl show-user` reports neither). The unit that `render_unit` in
   `service/linux_unit.py` writes sets no `Delegate=`, so the gateway cannot make
   cgroups of its own either.

## 2. Goals

- One chat's process tree cannot take more than a bounded share of the host's CPU, or
  more than its process budget, on both install shapes: a system service with no user
  manager, and the existing user-manager path.
- Other chats keep starting in normal time while one chat is at its cap.
- A chat at its CPU cap is slowed, never killed. A chat past its process cap gets
  `EAGAIN` from `fork()`, as today on the scope path, and is not killed for it.
- Defaults that fit an 8-CPU laptop and a 192-CPU server without tuning, overridable
  in settings.
- No change on macOS or Windows.

## 3. Not goals

- Per-person ceilings under Shared Crew on the new path (follow-up).
- A ceiling for the gateway process itself.
- Older systemd (before 251) on the new path: it marks no delegated cgroup, so the
  gateway cannot tell delegation apart from plain ownership there (section 5).

## 4. Proposal

### 4.1 A default CPU cap

Each agent scope gets `CPUQuota` by default: half the CPUs the gateway may use
(`sched_getaffinity`), and never under one CPU. That is `400%` on an 8-CPU laptop and
`9600%` on 192 CPUs. `resource_limits.max_cpu_percent` overrides it; `0` emits no
`CPUQuota`, for an operator whose builds must use every core. Unset or junk takes the
default. It is emitted only where `CPUWeight` is, that is, where the cpu controller is
delegated.

Why half: a single build on a laptop keeps most of the machine, and on any host at
least half the CPUs stay free for the gateway and every other chat. A cap is applied
per tree, so two chats can together use the whole host; the bound is on any one chat.

### 4.2 Per-spawn groups inside a delegated service cgroup

The installed system unit gains `Delegate=yes`. systemd then hands the service's
cgroup to the service account and marks it with the `user.delegate` and
`trusted.delegate` attributes (systemd 251 and later). The user unit is unchanged.

When `_probe_cgroup_scope` answers unavailable, `cgroup_scope_argv` tries this path
before falling back to no ceiling:

1. At the first spawn, the gateway checks that its own cgroup is a system `.service`
   group carrying the delegate mark. It moves every process in it into a
   `kirocrew-gateway` leaf (a cgroup v2 group can hand controllers to children only
   while it holds no process of its own), enables `cpu`, `memory` and `pids` below it,
   and writes the aggregate `memory.max` and `pids.max` (the values the scope path puts
   on `kirocrew-agents.slice`) on a `kirocrew-agents.slice` child.
2. Each spawn is prefixed by a small exec shim, run from a source string captured at
   import like the existing post-exec shim. It makes
   `kirocrew-agents.slice/<unit>` (the unit name the scope would have had), writes the
   same limits the scope carries (`pids.max`, `memory.max`, `memory.high`,
   `memory.swap.max`, `cpu.weight`, `cpu.max`), joins it and execs the command. The pid
   is kept, as with `systemd-run --scope`, and any write failure fails the spawn.
3. Groups whose processes are gone are removed on a later spawn. systemd removes the
   whole subtree when the service stops.

Scope admission finds the unit name in `/proc/<pid>/cgroup` as it does for a systemd
scope, and the path keeps the `kirocrew-agents.slice` component that the confinement
check reads.

### 4.3 Install

`render_unit` writes `Delegate=yes` for the system unit. An existing install picks it
up on the next `kirocrew service install`; until then it behaves as today. Nothing is
migrated and no file format changes.

## 5. Alternatives

| Option | Works without root at runtime | Survives gateway restart | Cleanup on chat end | Installer change |
|---|---|---|---|---|
| A. `Delegate=yes` and the gateway's own cgroups (proposed) | Yes: systemd chowns the subtree to the service account | Yes: setup runs again on the first spawn; a stop removes the subtree | Empty groups swept on a later spawn; all of it at service stop | One unit line |
| B. Scopes from the system manager (`systemd-run --scope` on the system bus) | No: transient units on the system bus need root or a polkit rule | Yes | systemd collects the scope | A polkit rule granting the account `org.freedesktop.systemd1.manage-units`, which reaches every system unit |
| C. Turn linger on so the user manager always runs | Needs `loginctl enable-linger` once (polkit `set-self-linger`, often refused on managed hosts) | Yes | systemd collects the scope | Already attempted at install since #35169; does not help where it is refused or turned off, and the scopes die with the manager at logout when it is off (#47035) |
| D. `RLIMIT_CPU` / `RLIMIT_NPROC` / nice only | Yes | Yes | Nothing to clean | None |

D does not bound a fan-out: `RLIMIT_CPU` counts one process's seconds and kills it,
`RLIMIT_NPROC` is per account and would refuse the gateway's own spawns, and nice does
not stop hundreds of runnable tasks from taking every core. B grants far more than the
problem needs. C stays the right answer for the user-manager path and remains in place;
A covers the hosts where C is not available.

Delegation proof: write access or ownership is not used, because the user manager owns
every cgroup under it (terminal and app scopes) and the spawn groups belong to the same
account. A process started inside one of those would otherwise take it over.

## 6. Risks and limits

- A chat at its CPU cap runs at most half the host. A build that used every core now
  takes longer unless the operator raises or turns off `max_cpu_percent`.
- On the new path, an agent runs as the service account and can rewrite its own
  group's limits or write the gateway leaf's `cgroup.kill`, as it can already rewrite
  its scope on the user-manager path or `kill -9` the gateway. No capability is added.
- The new path skips the Shared Crew per-person slices and the slice `MemoryHigh`
  reconcile; the orphan reaper does not read these groups. A tree left by an
  in-process restart stays until the service stops.
- systemd before 251: no mark, no new path; the behaviour stays as today.

## 7. Evidence

A local build of this design was run in a systemd 252 container bounded to 8 CPUs,
with the stand-in gateway as a system unit and no user manager, against main as the
control. A chat ran 200 busy loops; a second chat then timed a cold start three times.

| | main, today's unit | proposal, `Delegate=yes` | proposal, user manager (linger) | main, user manager |
|---|---|---|---|---|
| CPUs the 200-loop chat used | 8.0 | 4.0 | 4.0 | 7.99 |
| Second chat start while loaded | 7.99 / 8.56 / 8.15 s | 0.37 / 0.29 / 0.33 s | 0.32 / 0.21 / 0.22 s | 0.57 / 0.32 / 0.36 s |
| 200 forks under a 64-task cap | 200 started | 63 started, 137 refused, chat alive | 63 started, chat alive | 63 started, chat alive |

## 8. Plan

One implementation PR: the default in `_cgroup_limits_from_config`, the fallback in
`cgroup_scope_argv`, the exec shim, the `Delegate=yes` line in `render_unit`, docs in
`docs/architecture/resource-protection.md`, and tests on a fake cgroup tree. It opens
after this document is accepted.
