---
title: Session-keyed scratch, a $KIROCREW_SCRATCH that lasts as long as the chat
status: draft
author: Pearcekieser
created: 2026-10-28
last-audited: 2026-11-20
audited-at: 0c5d8bd5f3
doc-pr: 25411
implementation-prs: [30062]
tracking-issues: [15979]
supersedes: []
superseded-by: []
---

# RFC: Session-keyed scratch, a $KIROCREW_SCRATCH that lasts as long as the chat

The system prompt tells every agent to keep clones, probe scripts, build logs
and PR drafts in `$KIROCREW_SCRATCH`. The directory behind that name lives as
long as the processes that mounted it. A dashboard chat lives longer than its
processes: a gateway restart, a resume after a backend error, or an idle reap
followed by a revive all give the chat a new process. Before Phase 1 of this
RFC, that process got a new, empty directory, and the hourly sweep later
deleted the old one under the process rule that "Current state" describes.
Since Phase 1 merged in #30062, that process can rejoin the chat's existing
tree. The "Current state" bullet that states when Phase 1 rejoins gives the
conditions.

This RFC proposes that the scratch tree belongs to the session key instead.
A new process for a known session rejoins the session's tree. The sweep stops
asking whether the owner processes are alive while the session is open, and
starts its clock when the session is closed. `$KIROCREW_SCRATCH` then names the
same directory for the whole life of the chat, which is the durable
per-session directory agents have been missing.

[#15979](https://github.com/kirodotdev/KiroCrew/issues/15979) reports the
resume case and [#15980](https://github.com/kirodotdev/KiroCrew/pull/15980)
built a rejoin for it. Triage parked both because the change alters the
documented scratch lifecycle and asked for a one-pager first. This is that
document. First measured against main at `c6789799df`, re-audited at
`0c5d8bd5f3`. The Phase 0 probe ran on 2026-11-02 at `62c27336b1`; its
verdicts are under "Phase 0 verdicts" in the migration plan.

Phase 1, the rejoin, is on main. On 2026-11-05 a maintainer decided to build
it before this document leaves `draft`
([#15979](https://github.com/kirodotdev/KiroCrew/issues/15979#issuecomment-6647199622),
[#30062](https://github.com/kirodotdev/KiroCrew/pull/30062#issuecomment-6650226059)),
and [#30062](https://github.com/kirodotdev/KiroCrew/pull/30062), which
continues #15980, merged it on 2026-11-14 as `684bc6215f`. The same decision
answered open question 3: a reset starts a new tree. The status stays
`draft`, which is a maintainer decision. Phases 2 and 3 are not built, and
Phase 2 waits on open questions 1 and 2.

## Summary

| | Today | Proposed |
|---|---|---|
| What a tree belongs to | the processes that mount it (`.owner` pids); since Phase 1 a key also records the tree it last used, for rejoin only | a session key, recorded host-side |
| New process that resumes the same conversation (gateway restart, backend exit, idle reap) | the chat's existing tree, same path, when the Phase 1 lookup finds and accepts it, else a new empty tree ("Current state" has the conditions) | the chat's existing tree, same path |
| Reset that starts a fresh conversation on the same tab | new empty tree | new empty tree, unchanged |
| Reclaim starts | a tree becomes eligible once every owner process group is dead and nothing in it changed for 1 h; "Current state" lists what still keeps it | when the session is closed, plus a retention window |
| Detached (`setsid`) job writing into scratch | on Linux, usually holds the tree while it runs, through a best-effort live-user check; elsewhere only while it keeps writing ("Current state" has the detail) | held while the session is open |
| Sessions with no close event (crons, incognito, `_bg`, warm spares, channel threads with no dashboard slot) | process rule | process rule, unchanged |
| Where a reclaimed tree goes | quarantine if it holds git, else deleted | the same, unchanged |

## Motivation

### Current state

- `allocate_scratch` makes `<data home>/scratch/<label>-<token8>` per spawned
  process and `record_owner` writes the child's pid to `.owner`
  (`src/kiro_crew/agent_scratch.py`).
- A process spawned on behalf of an existing session tree gets that tree as a
  second sandbox window, and `KIROCREW_SCRATCH` names it
  (`shared_scratch_window` and `scratch_env` in `agent_scratch.py`).
  That covers a dedicated subagent, a companion runtime, a recycled runtime's
  successor and a respawn on the same provider object
  (`_start_kiro_runtime_impl` in `providers/acp_runtime_start.py` reads
  `work_scratch_dir` off the previous client and later off the live runtime).
- Before Phase 1 the tree was NOT carried when a new provider was built for
  the same session key. A resume (`resume_sid` read from `_session_map` in
  `_get_or_create_impl`, `session_allocation_parts/get_or_create.py`) builds a
  new provider, and nothing told it which tree the key had. Since #30062,
  `get_or_create` binds every non-stateless session's tree to its key before
  it publishes the SID, in memory and as a row in `<scratch root>/.trees.json`
  (`agent_scratch_trees.record_tree`). A persistent-memory resume asks
  `recorded_tree` for the key's tree and passes it as `shared_scratch`. That
  lookup answers from the in-memory binding while the gateway runs, and from
  the row after a restart. This bullet is the one place this document states
  when Phase 1 rejoins. The rest of the document refers here.
  The resume rejoins when the lookup finds a tree that is still a plain
  directory under the root and the ownership check in
  `_recorded_tree_of_own_session_tree` accepts it. Otherwise it gets a fresh
  tree. The check refuses, among other cases, a tree whose recorded owners
  it cannot place in one session tree. When the index write fails,
  `_record_scratch_tree` (`session_allocation_parts/scratch_ownership.py`)
  decides per case. A tree that other keys share needs a fallback owner
  marker inside it, or the allocation fails. A sole owner usually goes on
  with the binding in memory only, so after a restart its resume may start a
  fresh tree, or rejoin an earlier tree whose row could not be removed
  either, after a reset the pre-reset one. The code and its warnings are the
  authority for these failure paths, and this document does not list them
  further. A reset clears the conversation and writes no row. The next turn
  starts a fresh conversation, which does not read the row, starts its own
  tree and records it, so from then on the row names the new tree. Rows
  record a tree only. They carry no session state, and the sweep does not
  read them.
- The only reclaimer is the gateway's hourly maintenance loop
  (`_run_agent_scratch_sweep` in `slack/gateway_runtime/process_entry.py`,
  which calls `sweep_dead_scratch`). It deletes a tree when every pid in
  `.owner` names a dead process group and nothing in the tree changed for
  `_UNOWNED_GRACE_SECONDS` (3600 s), so the hour makes a tree eligible rather
  than deciding it. On Linux the sweep still keeps an eligible tree while a
  live process outside those groups names a path in it through its
  environment, working directory or an open file
  (`agent_scratch_users.scratch_users`), and logs a warning each pass that
  keeps it. That check is best effort and Linux only. Elsewhere
  `scratch_users` reports no users, so a detached job keeps a tree only by
  writing into it. This bullet is the one place this document states the
  process rule. The rest of the document refers here. A tree holding a git
  repository is moved
  into `.quarantine` for 14 days instead (`QUARANTINE_TTL_SECONDS`).
- The subagent spec states the current contract on purpose: the tree is
  reclaimed once the gateway and its runtimes are gone, "and a gateway restart
  starts a fresh one" (`docs/system-specs/modules/subagent.md`, the shared
  scratch window section).
- The prompt tells agents the same thing from the other side: scratch is
  "reclaimed automatically once the session's processes are gone", and "state
  that must outlive your session's processes belongs in NEITHER" (the
  `$KIROCREW_SCRATCH` rule in `src/kiro_crew/config/prompt.md`). It names no
  place that does qualify.
- The durable `work/` root exists for state that must outlive a process, but
  it is masked from every sandboxed process and refused to the agent's file
  tools by design (`work_root.py` module docstring;
  `security/paths_lists.py`, the `"work"` entry).

### The problem

One operator's host recorded 22 incidents between 2026-09-01 and 2026-10-25
where a scratch tree was reclaimed or replaced while its chat still needed it.
They are listed in the acceptance table below. Every one has the same shape:
the chat continued, the process that owned the tree did not.

The fixes that landed in that window each narrowed one path:
[#12782](https://github.com/kirodotdev/KiroCrew/pull/12782) shared the tree with
subagents and recycled runtimes,
[#19897](https://github.com/kirodotdev/KiroCrew/pull/19897) quarantines trees
that hold git, and [#13290](https://github.com/kirodotdev/KiroCrew/pull/13290)
added `work/`, which agents cannot reach. None of them changes what a
restarted or resumed chat sees, and incidents of that kind continue through
2026-10-25. Quarantine saves clones but not logs, issue and PR bodies,
screenshots or a detached job's output, which is most of what was lost.

The workaround agents adopted is to write somewhere the sweep does not look:
a home-directory path or `/tmp`. #13290's own commit message names this ("with
nowhere sanctioned to go, such a job reaches for the system temp dir"). Those
paths are never cleaned, and on the same host `/tmp` ran out of inodes on
2026-10-28.

## Goals

1. A new process for a session that already has a tree mounts that tree, at
   the same path, whatever replaced the old process: gateway restart, resume
   after a backend error, a new process after the runtime idle reaper ended
   the old one while the tab stayed open, a turn interrupted and restarted.
   (The `slot_retention` auto-close is different: it archives the tab, and
   Goal 3 covers it.)
2. While a session is open, its tree is never reclaimed, whether or not any
   owner process is alive.
3. Reclaim starts when the session closes and runs after a retention window,
   so a chat revived from History inside the window finds its files.
4. Agents keep using `$KIROCREW_SCRATCH` as they do now. It becomes the
   durable per-session directory; no new variable and no new root.
5. A session can mount only its own tree. The record that ties a key to a
   tree cannot be written by any agent.

## Non-goals

- Handing files to another session, a cron, the operator or a pod. That stays
  the job of the outbox, `workspace/briefs` and `work/`.
- Keeping processes alive. A detached job killed by a process-group teardown
  stays killed; this RFC only keeps the directory it was writing to.
- Changing what quarantine keeps
  ([rfc-quarantine-unsaved-work-only.md](rfc-quarantine-unsaved-work-only.md)).
- Moving pytest test homes out of `/tmp`, or giving agents a sanctioned way to
  delete what they made. Both are separate changes.
- Making the scratch root configurable
  ([#11708](https://github.com/kirodotdev/KiroCrew/issues/11708)).

## Design

### The rule

A tree that a session key claims is kept while that session is open, and for
`SESSION_RETENTION_SECONDS` after it closes. A tree no session claims follows
today's process rule. Everything downstream of "this tree may be reclaimed"
(quarantine, the regenerable strip, expiry) is unchanged.

### The session index

Phase 1 shipped this index as `<scratch root>/.trees.json`
(`src/kiro_crew/agent_scratch_trees.py`), with one tree basename per session
key and no state. Phase 2 adds the `state` and `closed_at` fields below to
the same file rather than adding a second one. The rest of this section is
the Phase 2 target.

The gateway keeps one host-side file, `<scratch root>/.trees.json`, that
maps a session key to a tree basename plus a state:

```json
{"version": 1,
 "rows": {"dashboard:chat-12-1793000000": {"tree": "runtime-811554e9",
                                           "state": "open",
                                           "closed_at": null}}}
```

- Only gateway code writes it, off the event loop, as a temp file renamed
  into place, under an index lock of its own. Apart from the sweep's claim
  step (see Reclaim), it does not use `_SWEEP_LOCK`,
  which `agent_scratch.py` documents as held only across lstat, utime and the
  rmtree and never across marker I/O: index writes at session start, close,
  revive or delete must not wait behind the sweep deleting a large tree.
- Every row is keyed by one spelling: the provider's session key, the same
  string `get_or_create` resolves. Close, revive, delete and start each map
  the name they hold (slot name, history key, `effective_session_key`) to that
  key before they touch a row, so a revive published under a different slot
  name still finds its row.
- It lives in the scratch root, which the sandbox masks as a whole, so no
  spawned process can reach it. It is also added to the crew-home sensitive
  leaves in `security/paths_lists.py`, because the `scratch` leaf is
  deliberately reachable by the agent's file tools and the index must not be.
  #15980 made the same two choices for its `.trees.json`, and #30062 shipped
  them (`security/paths_lists.py` and `sandbox_leaves.py` both list
  `scratch/.trees.json`).
- It is not kept in `session_map.json`. `security.md` documents that file as
  agent-writable, so a row there could be repointed at another session's tree.
- A row names a basename only, validated on every read as a plain directory
  directly under the scratch root, never a link, the same checks
  `shared_scratch_window` already makes.
- Reads are bounded and refuse links, like the `.owner` marker. A missing,
  unreadable or garbled index means "no session claims any tree". The sweep
  then falls back to today's process rule, which is the current behaviour and
  never deletes a tree with a live owner.
- Rows whose tree is gone are pruned on write.

### Which keys get a row

A row is written when a session's first process starts on a key that has a
close event, which on main means a dashboard slot. A channel conversation
with no slot (a Slack or Discord thread on its own) has no close event, so under the rule above its tree would never be
reclaimed; it stays on the process rule until such an event exists. Keys that
`get_or_create` already classifies as stateless (`background_key`,
`heartbeat_key`, `stateless_keys`, `stateless_prefixes`), incognito and
temporary sessions, script crons, and warm-pool spares that no session has
taken get no row and keep the process rule. A dedicated subagent or companion
runtime already joins its parent's tree through the existing window and adds
its pid to `.owner`; it gets no row of its own, because its tree is the
parent's.

Phase 1 already writes a row, for rejoin only, for every key `get_or_create`
does not classify as stateless. Under Phase 2 a row changes the sweep rule
only once it carries a state, which only a key with a close event gets; every
other row keeps the process rule.

### Rejoin

Wherever a provider is built for a key that has an `open` row, the gateway
passes the row's tree as `shared_scratch`. The existing window logic validates
it, refreshes its mtime and falls back to the process's own directory if the
tree is gone. That is one call site in `get_or_create` for the resume and
revive paths, which #30062 added, plus the restart path on the provider
object, which already existed. A rejoin that falls back writes the new tree
into the row, so the next process joins the directory this one actually has.
Phase 1 rejoins on a persistent-memory resume (`resume_sid` set) and reads
any row the key has, since rows carry no state until Phase 2.

A resume already skips the warm pool (`pool_decision = "bypass_resume"` in
`_get_or_create_impl`) and every root provider builds its own `AcpRuntime` in
`_start_kiro_runtime_impl`, so passing the tree adds no new cold start.

### Reclaim

The hourly sweep reads the index once per pass, then, for each tree:

1. Claimed by an `open` row: keep. No pid check, no idle check.
2. Claimed by a `closed` row with `closed_at` less than
   `SESSION_RETENTION_SECONDS` ago: keep.
3. Claimed by a `closed` row past the window, or by a `deleted` row: the
   tree is reclaimed in two steps, so a revive racing the sweep never loses
   it.
   - The full idle walk (`_tree_newest_mtime`) runs first, with no lock
     held, as the sweep does today.
   - The claim step runs under the index lock, then `_SWEEP_LOCK`, in that
     order. Nothing takes them in the other order. It re-reads the row from
     disk. If the row is no longer an expired `closed` or a `deleted` row,
     because a revive set it back to `open`, the tree is kept and the pass
     moves on. Otherwise it re-checks only the tree root's mtime, as the
     sweep's final look does today, renames the tree into `.reclaiming`, a
     holding directory under the scratch root that is distinct from
     `.quarantine`, and drops the row. Both locks are released. The claim
     step is the one index write made while `_SWEEP_LOCK` is held, and it
     does no walk or delete there.
   - The reclaim step then takes every entry in `.reclaiming` through
     today's path (quarantine if it holds git, else delete), skipping the pid
     check. It runs outside both locks, so a large delete never blocks a
     session start, close or revive. It drains the whole holding directory
     on every pass, so a tree left there by a crash between the two steps, a
     failed quarantine or a partial delete is retried on the next pass rather
     than leaked. The sweep's scan of the root skips `.reclaiming` the way it
     skips `.quarantine`.

   A revive takes the index lock to set its row back to `open`. If the claim
   step already dropped the row, the revive finds no row and starts a new
   tree, as any session whose tree was reclaimed does. A revive therefore
   either keeps its tree or comes after the claim step, never in between.
4. Not claimed: today's rule, unchanged.

The row's state changes at three existing points:

- Archiving a slot sets `closed` and stamps `closed_at`. On main two paths
  archive: `close_slot` in `dashboard/chat_api/slot_lifecycle.py` (the tab's
  close button, `session_close`, and the automatic close in
  `dashboard/slot_retention.py`), and `api_chat_slots_cleanup` in the same
  file, which archives in its own loop without calling `close_slot`. The state
  change goes in one archive step both paths call, so a later archive path
  cannot skip it.
- A revive from History sets `open` again and clears `closed_at`.
- History deletion (`dashboard/handlers/sessions_parts/delete_claim.py`) sets
  `deleted`.

A reset that starts a fresh conversation on the same tab (`reset_conversation`
or `/clear`) leads to a new tree. The reset writes no row. The next turn
starts the fresh conversation in a new tree, and the key's row names that
tree from then on. A maintainer ruled this on 2026-11-05, keeping #15980's
choice over this document's earlier proposal that a reset keep its tree, and
Phase 1 ships it: a fresh conversation on a reused key, a provider switch
included, starts its own tree (`docs/system-specs/modules/subagent.md`, "A
resumed conversation rejoins its tree"). The sweep does not read rows, so the
tree the reset leaves stays under the process rule in "Current state". That
rule's hour counts from the last write, not from the reset, so a tree that
was already idle can go at the first sweep after the reset. A file in
`$KIROCREW_SCRATCH` is therefore not meant to carry across a reset, and
"Current state" names the index-failure case in which a restart can bring
the pre-reset tree back. The reset tool's
description asks the agent to write down what carries forward first, in "a
file, a ticket, a memory". Phase 3's guidance says that a scratch file is not
such a place.

A forked session (`session_fork`) gets its own tree. Copying a tree is out of
scope, and sharing one would let two open sessions write the same files.

### Per-process temp stays per process

Today a root's first process uses one directory for both `TMPDIR` and
`$KIROCREW_SCRATCH`. Under this design that directory would keep every pytest
basetemp and `mktemp` file the first process ever made, for the life of the
chat. The root's first process therefore gets two directories: its own
process directory for `TMPDIR`, the kiro-cli log and temp files, swept by the
process rule as now; and the session tree for `$KIROCREW_SCRATCH`. Later
processes already get exactly this split. The session tree carries an
`.owner` marker like any other tree, and every process that mounts it adds
its pid through the existing `adopt_owner` path. Without the index the sweep
then judges the session tree by today's process rule. An unowned tree would
be kept forever instead, because the sweep never deletes a tree whose marker
is missing.

### Prompt and spec text

When the design ships, the `$KIROCREW_SCRATCH` rule in `config/prompt.md` changes from
"reclaimed automatically once the session's processes are gone" to say that
`$KIROCREW_SCRATCH` lasts as long as this chat and is reclaimed
`SESSION_RETENTION_SECONDS` after the chat closes. The subagent spec sentence
"a gateway restart starts a fresh one" changes in the same PR. Phase 1 changed
neither text. That spec sentence no longer holds for a resumed conversation,
which rejoins its tree after a restart under the conditions in "Current
state".

## Acceptance cases

The incidents come from one host's session transcripts, memory store and
briefs (2026-09-01 to 2026-10-25). Session keys and internal project names are
left out. "Cause" is what the session recorded at the time.

| # | Date | Lost or broken | Cause recorded | Case |
|---|---|---|---|---|
| 1 | 09-01 | One-shot installer driver | Scratch "rotated at midnight" | A6 |
| 2 | 09-08 | Review-comment script | Interrupted turn, new scratch | A2 |
| 3 | 09-10 | Test-run definitions and launch state; runs relaunched | Runtime changed, old tree reclaimed | A1 |
| 4 | 09-22 | Detached deploy process died; its log unreadable | 180-minute tool-call ceiling, tree reclaimed | A4 |
| 5 | 09-22 | PR body draft | Runtime reclaim | A1 |
| 6 | 09-22 | Review description stored as a scratch path; file gone | Reclaim after the fix subagent exited | A5 |
| 7 | 09-22 | Subagents could not read briefs; old review checkout gone | Sandbox mask plus reclaim | A5 |
| 8 | 09-22 | Review workspace, pulled again elsewhere | Reclaim | A3 |
| 9 | ~09-24 | Survey clone; second clone made in `/tmp` | Tree reclaimed while the survey ran | A4 |
| 10 | 09-30 | Scratch copy of a PR comment | Reclaim | A3 |
| 11 | 10-07 | Pre-deploy backup | "Deleted when the session ends" | A3 |
| 12 | 10-09 | `tsc` and `vitest` logs | Reclaim between wakes | A3 |
| 13 | 10-09 | Detached frontend shard logs, issue body | Wiped at turn end | A7 |
| 14 | 10-12 | Earlier process's test recording | Reclaim | A3 |
| 15 | 10-13 | Test log, issue and PR bodies | Runtime replaced at a restart | A1 |
| 16 | 10-13 | Issue body | Same restart | A1 |
| 17 | 10-14 | Clone and notes | Interrupted turn, "scratch dir was reset" | A2 |
| 18 | 10-18 | Detached gate runner killed before writing results | Resume with new scratch, old deleted | A2, A4 |
| 19 | 10-18 | Gate logs and shards, two sessions | Resume | A2 |
| 20 | 10-23 | Gate results; 61 gates rerun | Resume from sleep | A2 |
| 21 | 10-25 | Resolver chain halted mid-rebase | Scratch path changed between tool calls | A2 |
| 22 | 10-25 | CI shard log unreadable | Scratch changed after resume | A2 |

Each case is a test someone can run, on a pod or in the suite. Each one writes
a file to `$KIROCREW_SCRATCH` in a dashboard session, records the path, causes
the event, then checks on the next turn that `$KIROCREW_SCRATCH` prints the
same path and the file is there.

- A1 Gateway restart. Stop and start the gateway between two turns. Covers
  rows 3, 5, 15 and 16.
- A2 New provider on the same key. Force a transient backend reset, and,
  separately, a resume after an interrupted turn. Includes a reset in the
  middle of a turn: two tool calls on either side of it see the same path.
  Covers rows 2, 17 to 22.
- A3 No process for over an hour while the session is open. Let the runtime
  idle reaper end the session's process with the tab still open, wait past one sweep plus `_UNOWNED_GRACE_SECONDS`, send a
  message. Covers rows 8, 10 to 12 and 14.
- A4 Detached job. Start a `setsid` job that writes into scratch, end every
  owner process group, let the sweep run. The tree and the job's output are
  still there. Covers rows 4, 9 and 18.
- A5 Subagent after the parent's process changed. Stage a brief, restart the
  parent's process (A1 or A2), spawn a dedicated subagent, read the brief from
  it. Then let the subagent exit and read back a file it wrote. Covers rows 6
  and 7.
- A6 Runtime recycle. Recycle the runtime for age. Already covered by #12782;
  kept as a regression test because row 1 predates it.
- A7 Turn end. Row 13's cause is not explained by any reclaim path on main,
  which never runs at turn end. Phase 0 reproduces it or records that it was a
  different event; the case is a regression test either way.
- A8 Close and revive. Close the tab, revive it inside the window: same path,
  file present. Repeat with the revive published under a different slot name.
  Repeat with the session archived by the bulk cleanup route and by the
  `slot_retention` auto-close: each sets the row to `closed`. Close, advance
  the clock past the window, sweep: a tree without git is deleted, a tree
  with git is quarantined. A revive that lands after the sweep's first read
  of the index but before the claim step keeps the row and the tree; a test
  holds the sweep between the two steps to force that order.
- A9 History deletion. Delete the closed session from History; the next sweep
  hands the tree to the reclaim path regardless of the window.
- A10 Reset. Run `reset_conversation` on the slot, then send a new turn. The
  turn starts a new tree. After that turn the key's row names the new tree,
  and a later resume does not rejoin the old one. The row is checked only
  after the new turn, because the reset itself writes no row. The old tree
  stays under the process rule. This is Phase 1 behaviour with a writable
  `.trees.json`. "Current state" names the index-failure case in which a
  restart can rejoin the old tree.
- A11 Isolation. From inside a sandboxed session, the file tools and the shell
  cannot read or write `.trees.json`. A row hand-written to name another
  tree, or a link, or a path outside the root, is refused and the session
  starts on its own tree.
- A12 Unkeyed sessions. A script cron, an incognito chat, the `_bg` session
  and a channel thread with no dashboard slot are reclaimed by the process
  rule exactly as today. With the index file removed, a session tree is
  reclaimed by the process rule too, and is not kept forever.

## Migration plan

Each phase is one PR and can stop after any phase.

**Phase 0, probe (no code change).** Run A1, A2, A3 and A7 on a pod at main
and record which fail and why in this document. Measure the scratch root's
size and tree count on a long-running host, which sizes the retention window.
Exit: each of A1, A2, A3 and A7 has a recorded verdict and the reason for it.

### Phase 0 verdicts

Recorded 2026-11-02 on a pod at main `62c27336b1`, Linux namespace sandbox,
the default `kas` backend. One dashboard chat ran six turns. After the first
turn a marker file was written into the tree the chat's process had, standing
in for staged work, and again after each event. The tree, its `.owner` pids
and their liveness were read from the pod's scratch root between turns. The
conversation id in `session_map.json` stayed `sess_f15998d7` throughout, so
every new process below resumed the same conversation.

| Case | Event | Tree before | Tree after | Verdict |
|---|---|---|---|---|
| A7 | Second turn, same process | `256b5d76` | `256b5d76` | Pass. A turn end changes nothing. |
| A2 | `SIGKILL` of the agent's process group, then a turn | `256b5d76` | `e4fddf03` | Fail. New empty tree; the old one keeps a dead owner. |
| A1 | Pod restart with data kept, then a turn | `e4fddf03` | `01719c81` | Fail. No process is spawned until the turn, and that process gets a new tree. |
| A3 | `session.timeout_secs` 60, process reaped after about 100 s, then a turn | `01719c81` | `a5580fc5` | Fail. New tree. A sixth turn made no new tree, and its only running agent process owned `a5580fc5`. |

Then `sweep_dead_scratch(now=+2 h)` ran against the pod's data home. It
deleted four dead trees, including all three that held a marker file. None
went to quarantine, because none held a git repository. The live tree
`a5580fc5` was kept.

What this settles:

- A1, A2 and A3 lose staged work on main, by the mechanism this RFC
  describes. The Phase 1 rejoin addresses the new path in all three. For A3,
  keeping the old tree through the hour when no process runs is Phase 2's
  part.
- A7 passes: a turn end on its own does not change the tree. Incident 13's
  "wiped at turn end" was most likely one of the other three events between
  turns; the probe cannot show which. A7 stays as a regression test.
- Open question 4 is answered for A3. The idle-reaped chat came back on the
  same conversation id, so its next process is a resume of the same session
  and the Phase 1 rejoin covers it.
- After the reap, another process with tree `9107aa16` started before any
  turn, and it was gone from the sandbox's process list by the sixth turn.
  Its environment could not be read, so it is unidentified. A warm-pool
  refill fits: a resume never takes a warm spare (`bypass_resume`), and
  "Which keys get a row" leaves spares on the process rule.

Not measured: the scratch root's size and tree count on a long-running host.
The agent sandbox masks the live scratch root and exposes only the agent's
own tree, so an agent cannot count it. The operator can, from a terminal:
`du -sh ~/.kiro/crew/scratch` and `ls ~/.kiro/crew/scratch | wc -l`. Open
question 1 waits on that number.

**Phase 1, rejoin. Built.** [#30062](https://github.com/kirodotdev/KiroCrew/pull/30062),
which continues #15980, merged it on 2026-11-14 as `684bc6215f`: the index,
written before a non-stateless session publishes its SID and read on a
persistent-memory resume, plus the sensitive-leaf and sandbox-leaf entries. A
reset starts a new tree, as ruled. Its exit is A1, A2, A5 and A11 passing,
A10 holding and A12 unchanged. The unit tests in
`test/test_subagent_scratch_tree_index.py` cover a resume handed its recorded
tree and a fresh conversation starting its own. On #15979 a contributor
reported an end-to-end restart run, the A1 shape, passing on #30062's head.
No A case was re-run end to end for this document.

**Phase 2, reclaim by session state.** Blocked on open questions 1 and 2.
Close, revive and delete update the row; the sweep applies the rule above;
the root's first process gets a separate `TMPDIR` directory. The prompt and
subagent-spec text change here. Exit: A3, A4, A8 and A9 pass; A10 and A12 are
unchanged; a process's temp directory stays under the process rule in
"Current state".

**Phase 3, guidance.** Point the skills and docs that tell agents to keep
durable work outside scratch back at `$KIROCREW_SCRATCH`, say where the
retention window is set, and say that a file in `$KIROCREW_SCRATCH` does not
carry across a reset. Exit: no skill shipped in this repository tells an
agent to put per-session work under `/tmp` or a home-directory path.

## Backward compatibility

- No index on disk means today's behaviour, so a downgrade or an unreadable
  index loses nothing that today's sweep would keep.
- Trees allocated before Phase 1 have no row and age out under the process
  rule.
- The visible change is that `$KIROCREW_SCRATCH` stays the same across a
  restart or resume, though not across a reset, and that trees for open
  sessions stay on disk longer.

## Security considerations

- The index is the only new input that decides which directory a sandbox
  mounts. Only the gateway writes it, it sits under the sandbox mask, it is a
  sensitive leaf for the file tools, and every row is re-validated as a plain
  directory under the root before it is mounted.
- One tree is mounted only for one session key and the processes that already
  join it through the existing window (its subagents and companions). A fork
  gets a new tree.
- Session-keyed retention means more data stays on disk for longer. It stays
  under the data home at mode 0700, as today.

## Disk use

An open chat now keeps its tree for its whole life. A chat that is pinned and
never closed keeps it indefinitely. The existing regenerable strip
(`node_modules`, virtual environments, caches, pytest basetemps) runs only
when a git-holding tree moves into quarantine, which under this design is
after the retention window. Until then those directories stay in full. Phase 0's measurement decides whether open sessions also
need an idle bound (open question 2). Disk reporting for the scratch root
belongs with `kirocrew doctor`, not here.

## Alternatives considered

- **A longer grace window for dead-owner trees.** Simple, but the new process
  still gets a new path, so A1, A2 and A5 still fail; it only delays the
  deletion.
- **Store the tree in `session_map.json`.** Rejected: agent-writable, so one
  session could point its next resume at another session's tree.
- **Give agents a window into `work/`.** Rejected by `work_root`'s own design:
  its keys are guessable by construction, and no environment variable may name
  it.
- **Mount the session directory at a fixed path inside the sandbox.** Works
  with Linux bind mounts only; the macOS and Windows sandboxes have no
  equivalent, and the per-tree window already gives a stable path.
- **Keep telling agents to write durable work elsewhere.** This is what the
  incidents produced. Those paths are host-specific, never cleaned, and one of
  them is `/tmp`.

## Open questions

1. `SESSION_RETENTION_SECONDS`. Proposed: 7 days, the same idle window as
   `work_root.IDLE_GRACE_SECONDS`. A chat revived from History after the
   window starts a new tree. Asked of a maintainer on
   [#15979](https://github.com/kirodotdev/KiroCrew/issues/15979#issuecomment-6827180894)
   on 2026-11-12, with question 2; not ruled yet.
2. Should an open session whose tree has had no write and no live owner for
   N days be treated as closed? Proposed: no bound in Phase 2, revisit with
   Phase 0's numbers.
3. Answered on 2026-11-05 by a maintainer: a reset that starts a fresh
   conversation starts a new tree, as #15980 chose. Phase 1 ships it; see the
   reset paragraph under Reclaim and A10.
4. Does a revive after an idle reap always go through the `resume_sid` path,
   or can it reach a fresh provider without one? Answered by Phase 0 for the
   idle reaper: the chat came back on the same conversation id. Whether every
   other path that ends a process (for example a recycle on a backend other
   than `kas`) also keeps the id is unverified.
