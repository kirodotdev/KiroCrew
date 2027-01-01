---
title: A Bot build judges the paths it holds together in one batched gate decision
summary: "Nothing built; it changes no code. Acceptance and a security reviewer are requested from a maintainer. Verified at `651fbaa82cd`: each `validate_file_path` call is one bounded gate decision that sends its own anchor request (`paths_targets._resolved_root_key`), so a warm Bot follow-up build sends 104 resolver round trips with 1 workspace and 124 with 21, one more per workspace root. Proposes a batch for the member root table and `member_essential_context._read`: each path is still decided by today's `validate_file_path`, in order, with its own screens, candidate request, verdict and cooldown prefix, and inside the batch the bounded anchor resolution reuses an earlier decision's answer until a stall is charged; nothing is kept after the call; 89 round trips at both counts. The code lands after [#55727](https://github.com/kirodotdev/KiroCrew/pull/55727) merges or closes."
status: draft
author: jingchaodev
created: 2027-01-01
last-audited: 2027-01-01
audited-at: 651fbaa82cd
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: A Bot build judges the paths it holds together in one batched gate decision

Status: draft. Nothing is built, and this document changes no code. Acceptance is
requested from a maintainer, and so is a security reviewer at the start:
[CONTRIBUTING.md](../../CONTRIBUTING.md) and `.github/CODEOWNERS` name no one for
`security/`, so a maintainer names one (section 14). Code was read and measured at
`651fbaa82cd` (main, 2027-01-01). It lands as its own pull request before any code,
because it changes how a sensitive-path gate decision is made, and the code pull
request lands only after [#55727](https://github.com/kirodotdev/KiroCrew/pull/55727)
merges or closes (section 10).

## 1. Summary

A warm Bot follow-up build judges every path it screens with its own bounded gate
decision, and each decision sends its own anchor request to the resolver child: one
round trip that resolves `$HOME` and every home override again. On main such a build
sends 104 resolver round trips with one workspace and 124 with 21 workspaces, and
each added workspace adds one (section 2.2).

This RFC proposes a batch for the paths a caller holds together. The batch decides
them one at a time, in order, each with today's `validate_file_path`: its screens
first (the Windows UNC trusted-root gate and link screen), then its strict
realpath, its own candidate request when it has one, its own match and its own
verdict. The one change is inside the bounded anchor resolution every decision
makes: a decision in the batch uses the answer an earlier decision of the batch
got, instead of asking the resolver child again, until a stall is charged anywhere.
After a stall every later decision asks for its own anchors, as main's does, so each
path keeps its own verdict and its own cooldown prefix. The scratch root's
resolution, when `KIROCREW_SCRATCH_ROOT` is set, is reused the same way. Nothing is
kept after the call. Every request the batch sends is one main's sequence sends at
the same point, and it sends no other.

Two callers use it: the member root table, for its roots, and
`member_essential_context._read`, for the document and the root it holds together.
From main's per-site counts, a build would then send 89 round trips at both 1 and 21
workspaces, and 160 at both with `KIROCREW_SCRATCH_ROOT` set (section 5.6). The read
floor's checks after the open are not changed here (section 8).

## 2. Motivation

### 2.1 How a path is judged today

`member_essential_roots._managed_root_table` resolves each unique admin and workspace
root through `_comparable_root`, which calls `validate_file_path` once per root. A
document read, `member_essential_context._read`, calls it for the document and again
for its root (`_admitted_root`), then reads through
`hook_runtime/safe_reads.safe_read_file_bytes_nolink`, which calls it a third time
and checks the opened descriptor twice. Each of those is one bounded decision:

1. `screen_file_path` checks that the path is representable, runs the Windows UNC
   trusted-root gate and the Windows link screen, then resolves the path with a
   strict `os.path.realpath` in this process, with no time bound (`_own_realpath`).
   A strict resolution that completes is marked for the gate
   (`paths_targets.caller_canonicalised`).
2. `is_sensitive_path` asks `sensitive_path_refusal`, whose core is
   `_matches_gate_rows`. Its candidate forms (`paths_targets._candidate_forms`) send
   nothing for a marked spelling. An unmarked one (a strict resolution that did not
   complete, a spelling the gate expands, a WSL 8.3 short name) sends one candidate
   request (`paths_resolver._resolved_forms_bounded`), charged to that path's own
   `_stall_prefix`.
3. `_decision_roots` sends one anchor request (`_resolved_root_key`, then
   `_resolve_root_anchors`, one `OP_REALPATH_MANY` request), charged to the logical
   home's prefix. On WSL a second hop lists the Windows profiles.
4. The target sets the decision reads come from the target cache
   (`_home_dir_targets`): the read list, the installed apps' credential mask rows
   when there are any, and the keystone artifact parents. An expired entry is
   rebuilt in one more request (`_rebuild_targets_bounded`). The KAS machine token
   file is resolved too when machine mode is on (`_machine_token_targets`).
5. The candidates are matched against those sets in memory.

So every decision resolves the anchors again, even when the build asks about many
paths at once. This is deliberate for a single path: `security.md` says the roots
"stay fresh for every decision with no cache across decisions". A build that holds
23 roots at once pays 23 anchor requests for them. A Bot created without naming a
workspace gets one of its own (`member_workspace.py`), so each added Bot adds one
root to every Bot's table, and one round trip to every Bot's turn.

### 2.2 What a Bot build sends, measured on main

An in-process harness runs `ContextBuilder.build_message` for a Bot's follow-up turn
(member mode, not a new session), the call a Bot turn hands to the embed pool, after
one warm-up build. It runs under `env -i` with a throwaway `HOME` and data home and
calls no model. It counts on the build thread only, while the build runs:
`paths_resolver._child_request` calls (one `call_op` round trip each) by op code, by
gate stage, and by the product function that asked the gate. The target expiry is
pinned through its own module's bindings, `paths_targets._HOME_TARGETS_TTL_SECS` and
`_HOME_TARGETS_TTL_MAX_SECS`, both set to 3600 s, so the count does not move with
wall time. The synthetic home has one Bot, 13 documents the build reads (a project
`AGENTS.md` and 12 steering files), 20 skills and 10 lessons. "1 workspace" is the
data home's default `workspace` folder alone; "21 workspaces" adds 20 configured
ones, each folder present. Measured on Linux x86_64, 48 cores, load average 20 to
34 from other work on the host (up to 99 in the two `KIROCREW_SCRATCH_ROOT` runs,
used for counts only). Each run made three builds in a row, the 22-workspace check
one, and every build in a run gave the same counts.

| Site (who asked the gate) | 1 workspace | 21 workspaces |
|---|---|---|
| Root table: one decision per unique root (`_comparable_root`) | 5 (3 anchor, 2 candidate) | 25 (23 anchor, 2 candidate) |
| `_read`, before the open: the document and its root | 26 | 26 |
| `safe_read_file_bytes_nolink` in `_read`: its own check before the open, the descriptor check and the within-root check after it | 52 (39 anchor, 13 candidate) | 52 (39 anchor, 13 candidate) |
| Glob walk (`_matches`) | 10 | 10 |
| Template path (`resolve_template_path`) | 3 | 3 |
| Project root (`_admitted_project_root`) | 2 | 2 |
| Project scope (`project_agents._project_scope_denied`) | 6 (3 anchor, 3 candidate) | 6 (3 anchor, 3 candidate) |
| **Total round trips** | **104** | **124** |
| Of them anchor requests (`OP_REALPATH_MANY`) | 86 | 106 |
| Of them candidate requests (`OP_REALPATH_SPELLINGS`) | 18 | 18 |

- With 22 workspaces the same build sends 125: each added workspace root is one more
  decision and one more anchor request.
- The two candidate requests of the root table are its two absent roots (`~/.kirocrew`
  and the default `workspace` folder): their strict realpath does not complete, so
  the gate resolves them itself.
- With the expiry pinned to 0 s instead, every decision also rebuilds the two target
  lists it reads: 276 round trips at 1 workspace and 336 at 21. No shipped setting
  reaches 0 s (the floor is `_HOME_TARGETS_TTL_SECS`, 0.1 s); it bounds the count
  from above.
- With `KIROCREW_SCRATCH_ROOT` set (the operator's relocation of scratch), every
  decision also resolves the scratch root for the scratch-root rule of
  `_path_in_home_dirs`, one more candidate request each: 190 round trips at 1
  workspace and 230 at 21, two more per workspace root. The rows above are for the
  variable unset, as `env -i` leaves it.

### 2.3 What the round trips cost

Each round trip blocks the build thread on a pipe read to the child, which gives up
the GIL. On an idle interpreter that is cheap. With one busy pure-Python thread in
the process, standing in for a busy gateway, it is not:

| Build (3 builds each) | Wall | Build thread CPU | Time in round trips |
|---|---|---|---|
| 1 workspace, idle | 194 to 202 ms | 178 to 180 ms | 26 to 30 ms (104 round trips) |
| 21 workspaces, idle | 330 to 353 ms | 276 to 314 ms | 38 to 49 ms (124) |
| 1 workspace, one busy thread | 15.0 to 24.4 s | 372 to 437 ms | 3.9 to 4.7 s (104) |
| 21 workspaces, one busy thread | 9.2 to 23.9 s | 403 to 506 ms | 2.7 to 4.9 s (124) |

So with one busy thread a round trip costs 22 to 45 ms of the build's wall time,
and the round trips are 19 to 33% of it. The rest is the build's other blocking
calls, which this RFC does not cover. The wall times vary with the host's load;
the counts do not.

## 3. Goals

- The two callers send one anchor request, and one scratch-root request when
  `KIROCREW_SCRATCH_ROOT` is set, for the paths they hold together, instead of one
  per path, until a stall is charged.
- Every path is decided by today's `validate_file_path`, in order, with its own
  screens, its own candidate request and its own cooldown prefix.
- The batch sends a subset of main's requests, in main's order, so it meets no
  cooldown and no load limit sooner than main's sequence.
- Nothing is kept after the call: a second batch resolves the anchors again.
- A budget test fails when a Bot build's round trips grow with its workspaces again.

## 4. Non-goals

- The read floor's checks after the open (`safe_read_file_bytes_nolink`'s descriptor
  and within-root checks, 39 of the 124). They run once per open, pinned to the
  descriptor they check; section 8 names what is left there.
- Any cache across calls, builds or turns, and sharing the anchors across a walk
  (`gate_walk.one_walk`, or the `walk_decision_roots` of #55727).
- The inline gate (`is_sensitive_resolved_path`), its callers, and
  `canonical_gate=True` (section 13, alternative 2).
- Changing the target expiry (`_home_targets_ttl`) or how a stall is charged; the
  batch only counts the charges (section 5.1).
- Every other caller of `validate_file_path` stays as it is.
- The glob walk's per-folder decisions: the walk finds its folders one at a time.
- Numbers on Windows, macOS or WSL: measured on Linux only.

## 5. Design

### 5.1 The batch form of `validate_file_path`

The batch is a scope around consecutive bounded decisions. It adds no list form of
the gate: each caller opens the scope around its own `validate_file_path` calls.
(The scope's name and module are the code pull request's to settle, section 14.) It
supports the default bounded gate only, the one both callers use today. Inside it:

1. **Per path, today's decision, in order.** Each path is decided by
   `validate_file_path(raw)`, unchanged: the empty and representability checks, the
   Windows extended-length fold, the Windows UNC trusted-root gate, `expanduser`,
   the Windows anchoring and link screen, `_own_realpath` and its mark, then the gate
   (`is_sensitive_path`, and on Windows `as_written_refusal`). A path its screens
   decline is `None`, and no request carries it. An unmarked path sends its own
   candidate request, charged to its own `_stall_prefix`, in its place in the order.
2. **The anchors.** Every bounded decision resolves its anchors through
   `paths_targets._resolved_root_key`: `_decision_roots` does, and so does a target
   lookup that is handed no roots (`_home_dir_targets`, which the Windows
   profile-folder check uses). Inside the batch that call returns the anchors an
   earlier decision of the batch got, while no stall has been charged, in any thread,
   since the batch began. Otherwise it sends the anchor request as today, charged to
   the logical home's prefix. Once a stall is charged, the batch keeps no answer, and
   every later call asks as today. On WSL only the anchors are reused: each decision
   still asks `_wsl_windows_profiles` for the `/mnt/c/Users` listing as today, under
   main's freshness rule, as `_decision_roots(inline=True)` does inside
   `gate_walk.one_walk`.
3. **The scratch root.** When `KIROCREW_SCRATCH_ROOT` is set, the scratch-root rule
   of `_path_in_home_dirs` resolves the scratch root's forms in every decision.
   Inside the batch they are kept and reused under the same rule.
4. **The stall count.** `paths_resolver` counts the times it charges a prefix (a new
   or longer cooldown in `_path_resolve_degraded`). The batch notes the count when it
   begins and reuses an answer only while the count is unchanged, so one charged
   stall ends the reuse for the rest of the batch. It reads the count and changes
   nothing in how a stall is charged.
5. **The event loop.** On the event loop the batch keeps nothing, as
   `gate_walk.one_walk` keeps nothing there, so a batch there is one decision per
   path.

So a batch sends the requests main's sequence sends, in its order, minus each anchor
request and scratch-root request that repeats an answer before any stall is charged.
After a stall anywhere, every later decision sends the requests main's sends, and
meets the cooldowns main's meets.

### 5.2 What stays per path

| Decision | Today | With the batch |
|---|---|---|
| Representability, UNC gate, Windows link screen | per path, before any resolution | per path, the same code |
| Strict realpath and its mark | per path | per path |
| Candidate request for an unmarked spelling | per path, its own prefix | per path, its own prefix, in its place |
| Anchor request | one per decision | one per batch until a stall is charged, then one per decision |
| Scratch root request (`KIROCREW_SCRATCH_ROOT` set) | one per decision | one per batch until a stall is charged, then one per decision |
| WSL profile listing (`/mnt/c/Users`) | per decision | per decision |
| Target set lookups and rebuilds | per decision | per decision |
| Gate code that judges the path | `validate_file_path` | `validate_file_path` |
| Windows as-written check | per path | per path |
| Verdict returned | per path | per path |

### 5.3 The two callers

**(b) The root table.** `_managed_root_table` runs its loop over
`dict.fromkeys([*roots, *workspaces])` inside one batch, and each root is decided as
`_comparable_root` decides it today: spelled by `_admitted_root`
(`_share_as_drive(str(root))`), an admitted root keeps its resolved spelling, and a
refused one keeps its lexical `abspath` spelling and is noted as a fallback for the
build scope. With `refuse_unverifiable` the first refused root in table order raises
`_ManagedEssentialSourceError`, with today's message, and the roots after it are not
resolved, as today. The admin overlap (`_admitted_workspaces`), the build scope and
the template fence's own strict table per lookup are unchanged: that fence still reads
its own table, now inside one batch.

**(c) The document read.** `_read` runs its two decisions, the document's
(`validate_file_path`) and its root's (`_admitted_root`), inside one batch.
Everything after is unchanged: the managed-state screen of the admitted spelling, the
containment check, and the read through `safe_read_file_bytes_nolink`, which validates
again, outside the batch, and checks the descriptor it opened. The two decisions are
adjacent in `_read` today, and no file is read between them.

### 5.4 Stalls

The batch adds no request and moves none: every request it sends is one main's
sequence sends at the same point, for the same path, charged to the same prefix.

- **A stall of any request** (a path's candidate request, an anchor request, a target
  rebuild, the scratch root's request) is charged as today, and the path whose
  decision sent it is refused as today. The stall count changes, so every later
  decision asks for its own anchors, as main's does, and meets the same cooldown.
  For example, when an absent `~/.kirocrew` stalls its candidate request under the
  home's prefix, every later root on that prefix is refused, in the batch as in main,
  and `~/.kiro/crew`, decided before it, keeps its verdict. On a home that is a link
  into another prefix the stall charges the resolved home's prefix, and a later
  target rebuild meets it, in the batch as in main.
- **A refusal that charges nothing** (a saturated pool, a load miss inside the probe
  allowance, a clamped wait, a child fault) refuses the path whose request it refused,
  as today. No cooldown opened, so the next decision may still use the batch's answer.
- **Limits.** The batch sends a subset of main's requests, so it reaches the load-arm
  window (`_load_arm_budget_spent`), the event loop's wait allowance and a
  `bounded_judgment` budget no sooner than main's sequence, and no cooldown opens
  sooner.
- **The child-fault streak.** This is the one count the batch meets at another
  request. After `_CHILD_FAULT_WARN_STREAK` (3) child faults in a row,
  `_child_request` resolves in-process, and any child answer resets the count. Below
  it each fault refuses its path. During a run of child faults the batch sends fewer
  requests, so a request main's sequence resolves in-process can be the batch's first
  or second fault and be refused. With faults that come and go, main's extra answers
  reset the count, so the difference can also go the other way.
- **Where a verdict can differ.** Main's sequence sends an anchor request for every
  path, and such a request can fail on its own at that moment: a miss under load, a
  saturated pool, a time budget main's longer sequence spent. Main then refuses that
  path as unverifiable. The batch does not send that request, so it decides the path
  at the anchors it holds, which answered with no stall charged since the batch
  began. It admits there only a path whose own screens, strict realpath, candidate
  request and match all passed; main's refusal was about the resolver at that
  moment, not about the path. The other differences are the fault streak above and
  the window of section 9.

### 5.5 What is not kept

The batch's answers live in the call and end with it, and a context copied inside the
call keeps none of them, as `gate_walk.one_walk` holds. The target cache is main's own,
keyed on the resolved roots, with main's expiry. Two batches, or a batch and a
decision outside it, resolve the anchors each on their own. Neither caller keeps a
verdict longer than it does today: the root table keeps its table for one build scope
(P5a, [#63208](https://github.com/kirodotdev/KiroCrew/pull/63208)), and `_read` uses
its two answers before it opens the file.

### 5.6 What the batch would cut

From the per-site counts of section 2.2 (each batched site sends one anchor request
where main sends one per path; candidate requests stay):

| Site | 1 workspace | 21 workspaces |
|---|---|---|
| Root table | 5 to 3 | 25 to 3 |
| `_read` before the open | 26 to 13 | 26 to 13 |
| **Build total** | **104 to 89** | **124 to 89** |
| Build total, expiry pinned to 0 s | 276 to 261 | 336 to 301 |
| Build total, `KIROCREW_SCRATCH_ROOT` set | 190 to 160 | 230 to 160 |

The total becomes the same at 1 and 21 workspaces while every configured workspace
folder exists; an absent one still sends its own candidate request. With the expiry
pinned to 0 s each decision still rebuilds the two sets it reads, per path, so only
the anchor requests go. At main's measured 22 to 39 ms per round trip with one busy
thread at 21 workspaces, 35 fewer is about 0.8 to 1.4 s of a 9.2 to 23.9 s build.
That figure is arithmetic on section 2.3, not a measurement of the change; the code
pull request measures it.

### 5.7 Files the code pull request changes

- A new owner module in `security/` for the batch: the answers it holds, the rule of
  section 5.1 and the event-loop rule. It goes on top of whichever module owns
  `_decision_roots` after #55727 (section 10).
- `src/kiro_crew/security/paths_targets.py`, or that owner: `_resolved_root_key` asks
  the batch for the anchors first; its WSL profile listing after that is unchanged.
- `src/kiro_crew/security/paths.py`: the scratch-root rule of `_path_in_home_dirs`
  asks the batch for the scratch root's forms. `paths.py` has 1,670 lines, past the
  1,600-line target, so it gains only that call.
- `src/kiro_crew/security/paths_resolver.py`: the stall count, one increment where a
  prefix is charged.
- `src/kiro_crew/hooks.py`: the scope's name, beside `validate_file_path`, for the two
  callers. No list form of the gate is added.
- `src/kiro_crew/member_essential_roots.py`: `_managed_root_table` runs its loop
  inside a batch. `src/kiro_crew/member_essential_context.py`: `_read` runs its two
  decisions inside one.
- Docs (section 7) and tests (section 6).

Both callers keep calling `validate_file_path` inside the batch. So the test stubs
of that name through the `member_essential_context` facade still steer the path they
name (`test_member_essential_context_resource_admission.py`'s
`test_refused_workspace_root_is_never_resolved`,
`test_mapped_drive_project_member_readers.py` and `test_acp_spawn_offload.py`), and
no stub moves. `test_member_essential_context_facade.py` pins that such a stub
reaches `member_essential_roots`, and stays as it is.

## 6. Tests

The code pull request adds these. Counts wrap the narrow seam,
`paths_resolver._child_request`, count by op code on the calling thread only, and pin
the target expiry through `paths_targets`' own bindings (both
`_HOME_TARGETS_TTL_SECS` and `_HOME_TARGETS_TTL_MAX_SECS`) unless a test names
another expiry.

| Test | What it pins |
|---|---|
| Same verdicts | For a mix of paths (a plain file, a missing one, a link into `~/.aws/credentials`, a dangling link, a link loop, a path under a sensitive folder, a publish temp beside a keystone leaf, `~/` and `$VAR` spellings, a relative path, and on Windows a named stream of a protected file such as `.env:x`), `validate_file_path` inside one batch returns for each path, in order, what it returns outside any batch. |
| One anchor request | A batch of N marked paths sends one `OP_REALPATH_MANY` anchor request and no candidate request, on Windows with a held profile-folder root too, and with `KIROCREW_SCRATCH_ROOT` set one scratch-root request more. Each unmarked path sends the candidate requests it sends alone, in its place. |
| A subset of main's requests | With a scripted resolver that answers, misses, stalls, saturates and faults in a set order, the batch's requests are main's sequence for the same paths minus the anchor and scratch-root requests that repeat an answer before the first charged stall, in the same order, and every verdict is main's except where main's own extra anchor request failed or a run of child faults crosses the fault streak at another request. |
| A stall on one root among many | 23 roots, one of them absent, whose candidate request stalls in the filesystem: with its prefix the home's, the resolved home's on a home that is a link, another mount's, or the scratch root's; at the pinned expiry and at the shipped one. Each root's verdict is main's sequence's, and so is each request after the stall: every later decision asks for its own anchors, so on the home's prefix the cooldown refuses that before any round trip, and on another prefix each sends its own anchor request. |
| A stall in another thread | A prefix on another mount that another thread charges during the batch makes every later decision of the batch send its own anchor request, as main's does. |
| A sensitive path inside a batch | A link into a credential store among ordinary paths is `None`; every other path is admitted with its resolved spelling. |
| A UNC path inside a batch (Windows) | A share not on the trusted list is `None`, no request carries it, and no other path's verdict changes; so for a `\\?\UNC\` spelling and a device namespace. |
| The strict table | Under `refuse_unverifiable` the table stops at the first refused root, and the roots after it are not resolved. |
| Nothing kept | Two batches in a row send two anchor requests; a `$HOME` link repointed between them is seen by the second. |
| On the event loop | A batch on the event loop sends one anchor request per path. |
| Windows screens per path | On Windows, the link screen and `as_written_refusal` run once per path, in today's order. |
| WSL profiles per decision | On WSL each decision of a batch asks `_wsl_windows_profiles` as today, so a profile created during the batch reaches the same later decisions as in main's sequence. |
| Bot build budget | A warm Bot follow-up build at 1 and 21 workspaces (every folder present) sends the same number of round trips, with `KIROCREW_SCRATCH_ROOT` unset and set; the root table sends one anchor request per table, and `_read` one per document before the open. The test floor clears `KIROCREW_SCRATCH_ROOT`, so the set case sets it itself. |

The budget test joins `test/scale_budget/` beside
`test_member_build_reads_budget.py`, with the same warm-up build and thread filter.

## 7. Docs the code pull request changes

**`docs/system-specs/modules/security.md`**, under *Sensitive path protection*:

- A new bullet for the batch: it is a scope around consecutive bounded decisions, and
  each path in it is decided by `validate_file_path`, unchanged; inside it the anchors
  of `_resolved_root_key` and the scratch root's forms come from an earlier decision
  of the batch until a stall is charged, in any thread, and from each decision's own
  request after that; the WSL profile listing stays each decision's own; on the event
  loop it keeps nothing; nothing is kept after the call; its two callers.
- In the `caller_canonicalised` bullet, "the anchor request every bounded decision
  sends" becomes "every bounded decision sends, or reuses inside a batch".
- In *One anchor-root resolution per decision*, "`_decision_roots` resolves `$HOME`
  and every override root once for the decision" gains "or reuses its batch's
  answer", and "no cache across decisions" becomes "no cache across decisions outside
  one batch, and none across batches".

**`docs/system-specs/modules/sel.md`**, in the *Transport permission floor* row, one
sentence: a batch writes no row of its own, and each decision in it is today's, so a
row a surface writes for a path carries that decision's own `resolver_branch` and
`stalled_prefix`. No `StallStage` or `StallCause` id is added. Neither caller writes a
SEL row today, and the batch adds none.

**`docs/system-specs/modules/providers.md`**, *Managed-source root checks*: the first
check of a build judges every unique declared root inside one batch, and `_read`
judges the document and its root inside one. The sentence "no authorization is cached
across requests or turns" stays.

## 8. Other round trips in the build, measured and not covered

- **The read floor after the open, 39 per build.** For each document,
  `_opened_file_matches_validated_path` asks `is_sensitive_path` about the opened
  descriptor's kernel path, marked (one anchor request). The within-root check in
  `safe_read_file_bytes_nolink` then reads the kernel path again and asks about it
  unmarked (one anchor and one candidate request). `caller_canonicalised` allows
  marking a kernel path of an open descriptor, and the two checks could share one
  decision. But `safe_read_file_bytes_nolink` has 81 call sites in 64 files, so that
  change is its own pull request with its own review. It would cut about 26 more
  round trips from this build.
- **The glob walk, the template path, the project root and the project scope,** 21
  per build. Each asks about one path at a time.

## 9. Security considerations

- **Each path is decided by today's code.** The batch calls `validate_file_path` for
  every path, so its UNC gate and link screen run before anything resolves it, a
  spelling its screens decline is never resolved, and its strict realpath, candidate
  request, match and verdict are its own. No public gate changes its signature or its
  code: the batch changes only where the bounded anchor resolution gets its answer.
- **Each verdict is per path.** No verdict is derived from another path's.
- **Each prefix is per path.** Every request is charged as today. A charged stall, in
  any thread, ends the reuse for the rest of the batch, so every later decision asks
  for its own anchors and meets the cooldown main's decision meets.
- **No new refusal, bar the fault streak.** The batch sends a subset of main's
  requests, in main's order, so it meets no cooldown and no limit sooner. During a run
  of resolver-child faults a path can be refused as a child fault where main resolves
  it in-process, or the reverse (section 5.4).
- **One difference in the admitting direction.** Where main's own extra anchor
  request for a path fails at that moment (a miss, a saturated pool, a spent time
  budget), main refuses the path as unverifiable, and the batch decides it at the
  anchors it holds. The path's own screens, realpath, candidate request and match all
  ran; only the resolver's answer at that moment differs. A charged stall, the sign
  that a mount stopped answering, ends the reuse for the rest of the batch, so after
  it the batch's requests and verdicts are main's.
- **The window.** Today each decision resolves the anchors and then matches one path.
  Inside a batch a decision may match against anchors an earlier decision of the
  batch resolved. A home or override link, or the scratch root, repointed after that
  answer is not seen by the later decisions of this batch until a stall is charged;
  the next batch, a decision outside it and every decision after a charged stall see
  it. The window runs from that answer to the last match that reuses it, and the
  later paths' own screens, strict realpaths, candidate requests and decisions run in
  it. Neither caller reads a file in it: the root table opens nothing, and `_read`'s
  two decisions come before its read. The same class is the open review finding on
  #55727 for a whole catalog walk, where the walk reads files between the shared
  anchors and its later paths. `gate_walk.one_walk` closes that window for the inline
  gate by looking at the folders again on every use, an in-process look the bounded
  gate cannot make without losing its bound. Open question 5 asks whether the reuse
  should also end after a fixed age.
- **The strict table.** Under `refuse_unverifiable` the table stops at the first
  refused root in table order, as today.
- **Platforms.** Windows keeps its screens and `as_written_refusal` per path, in
  order, and a profile-folder check that resolves the anchors again today uses the
  batch's answer. On WSL each decision still asks for its own `/mnt/c/Users` listing,
  as inside `gate_walk.one_walk`, so a profile created during a batch is seen as main
  sees it; a short-named spelling is still resolved per path (`_keeps_short_name`).
  macOS is unchanged. None of the three was measured here.
- **Audit.** No SEL row changes (section 7).

## 10. Open pull requests and issues on the same files, and the order

- [#55727](https://github.com/kirodotdev/KiroCrew/pull/55727), the maintainer's copy
  of our [#50518](https://github.com/kirodotdev/KiroCrew/pull/50518), moves
  `_decision_roots` from `paths_targets.py` to a new `security/paths_walk_roots.py`
  and adds `walk_decision_roots()`, which shares the roots of inline decisions
  across one walk. It owns that move. This RFC's batch is the bounded gate's
  counterpart for one call, built beside whatever #55727 leaves. The code pull
  request for this RFC lands after #55727 merges or closes, on top of whichever
  module owns `_decision_roots` then.
- [#54079](https://github.com/kirodotdev/KiroCrew/pull/54079) anchors the credential
  floor on Git for Windows' home folder, and
  [#56698](https://github.com/kirodotdev/KiroCrew/pull/56698) fences the file an AWS
  credential variable names. Both change `paths_resolver.py`, `paths_targets.py`,
  `paths.py` and `security.md`. The batch resolves whatever anchors
  `_resolve_root_anchors` resolves, so either can land first.
- [#57289](https://github.com/kirodotdev/KiroCrew/pull/57289) (harness profiles)
  changes `paths_targets.py`, `paths.py` and `security.md`.
- [#54654](https://github.com/kirodotdev/KiroCrew/pull/54654) changes
  `build_v2_essentials` and another section of `providers.md`, and
  [#63496](https://github.com/kirodotdev/KiroCrew/pull/63496) changes
  `context_assembly/member.py` and `member_gates.py`; the code pull request changes
  none of those.
- [#63632](https://github.com/kirodotdev/KiroCrew/pull/63632) edits `security.md`,
  `sel.md` and `providers.md`, and
  [#63603](https://github.com/kirodotdev/KiroCrew/pull/63603),
  [#63589](https://github.com/kirodotdev/KiroCrew/pull/63589) and
  [#63581](https://github.com/kirodotdev/KiroCrew/pull/63581) edit `security.md`.
  None of them touches the sections section 7 changes: *Sensitive path protection*
  in `security.md`, the *Transport permission floor* row in `sel.md`, and
  *Managed-source root checks* in `providers.md`.
- Issues: [#36800](https://github.com/kirodotdev/KiroCrew/issues/36800) moves
  worker-thread callers to the canonical gate (section 13, alternative 2);
  [#55004](https://github.com/kirodotdev/KiroCrew/issues/55004) covers loop freezes
  under many turns, and this RFC caches no governance answer;
  [#40097](https://github.com/kirodotdev/KiroCrew/issues/40097) and
  [#42315](https://github.com/kirodotdev/KiroCrew/issues/42315) are about how a
  stall is classified on Windows, which this RFC does not change.

## 11. Migration plan

Entry for both phases: this RFC is on main as `accepted`, and #55727 has merged or
closed.

**Phase 1: the batch and the root table.** The batch, the stall count, the root
table as its first caller, the `security.md`, `sel.md` and `providers.md` text of
section 7, and the tests of section 6 except the `_read` count. Exit criteria: the
verdict and request-sequence tests pass on Linux, macOS and Windows; the root table
sends one anchor request per table at 1 and 21 workspaces; after a stall the batch's
requests are main's, request for request.

**Phase 2: the document read.** `_read` runs its two decisions inside one batch.
Exit criteria: `_read` sends one anchor request per document before the open, and
the Bot build budget test holds the same count at 1 and 21 workspaces.

Each phase is its own pull request and can be dropped alone: Phase 2 needs Phase 1's
function, and Phase 1 needs nothing from Phase 2.

## 12. Backward compatibility

No configuration key, wire shape or stored data changes. `validate_file_path`, its
other callers and its verdicts are unchanged. The two callers return what they return
today for every path, except where main's sequence refuses a path only because its
own extra anchor request failed at that moment (section 5.4); the batch, which does
not send that request, decides the path. During a run of resolver-child faults a
verdict can also differ either way (section 5.4). The test stubs of section 5.7 keep
working unchanged.

## 13. Alternatives considered

1. **One raw realpath request for all roots** (`paths_resolver._child_batch`, the
   first plan for this row). It removes no anchor request, because
   `validate_file_path` already resolves the path in this process; it would skip the
   UNC screen and the sensitive-path decision that `_comparable_root` keeps; and it
   fails as a unit: it raises for `paths[0]` and charges `paths[0]`'s prefix, so one
   bad root would refuse every root and open the cooldown on the wrong mount.
   Rejected.
2. **The inline gate** (`validate_file_path(..., canonical_gate=True)` inside
   `gate_walk.one_walk()`, the route #36800 proposes for dashboard worker threads).
   Off the event loop it sends no request at all: the anchors and target rebuilds
   run on the build thread, once per walk. Each path's own strict realpath already
   runs in this process with no bound today (`_own_realpath`), so a stuck mount
   under a root or a document already blocks the build. What the inline gate adds is
   the anchors and the target list rebuilds: a stuck mount the build reaches nowhere
   else, such as a harness home on another mount or a credential folder the target
   lists name, would block the build for as long as the mount does, instead of
   refusing within the bound and opening a cooldown. The member start's spec read
   made that trade for the one file it owns (`agent_capabilities._read_spec`). Not
   adopted here; section 14 asks whether a maintainer prefers it.
3. **Resolve every path first, then send one anchor request for the batch.** Every
   path's screens, strict realpath and candidate request would run first, then one
   shared anchor request, then each path's match. That keeps path resolutions out of
   the window, but it moves each candidate request ahead of decisions main makes
   first. A candidate stall then charges a prefix that every later decision meets
   (the logical home's, the resolved home's in a target rebuild, or the scratch
   root's), so the batch would refuse the paths main decides, and admits, before the
   stalled one. A failed shared request would also add one miss to the load-arm count
   before each path's own request. Rejected: the batch sends no request main's
   sequence does not.
4. **Keep the root verdicts across builds or turns.** Fewer requests again, but it
   is the cached grant `member_essential_context` rules out for the template fence,
   and P5a keeps one table per build on purpose. Rejected.
5. **Share the anchors across a whole build** (a bounded form of
   `walk_decision_roots`). It would cut `_read`'s 13 anchor requests too, but the
   window would span the build's document reads, the class of the open finding on
   #55727. Rejected.
6. **Share the looked-up target sets too.** At a short expiry each path's decision
   may rebuild the sets it reads (the 0 s pin: 261 and 301 with this RFC), and one
   lookup per batch would remove those. But the batch would then hold target sets
   beside the target cache, a second copy that can drift from it, and at the shipped
   expiry the cache already serves a batch's later paths. Not adopted.
7. **A longer target expiry.** It changes how often the lists are rebuilt, not the
   anchor requests: the 3600 s pin above already shows 104 and 124. Rejected.
8. **Give each root only its screens and strict realpath.** In the root table a
   root's verdict only picks which spelling it is compared in, and in `_read` the
   document's own decision already refuses a document under a sensitive root. So
   dropping the roots' gate decisions would remove the root table's round trips and
   `_read`'s 13 root decisions: 86 per build at both counts, from the per-site
   counts, with no batch. But a root the gate refuses today would then keep its
   resolved spelling, and the template fence's strict table would no longer raise on
   a root the gate cannot verify. That drops a refusal main makes, which this RFC
   does not do. Not adopted; section 14 asks whether a maintainer prefers it.

## 14. Open questions

1. Who reviews this for security? CONTRIBUTING.md and CODEOWNERS name no one.
2. The name and module of the batch: a new owner module in `security/`, or whichever
   module owns `_decision_roots` after #55727.
3. Should a later pull request adopt the batch at the read floor's two checks after
   the open (section 8), where every reader of `safe_read_file_bytes_nolink` would
   change?
4. Would a maintainer rather take the inline gate (section 13, alternative 2)? Each
   path's strict realpath already runs in this process with no bound today. The
   inline gate would also resolve the anchors and rebuild the target lists on the
   build thread. So a stuck mount the build reaches nowhere else (a harness home on
   another mount, a credential folder the target lists name) would block the build,
   where today the anchor request or the target rebuild refuses within its bound.
5. Should the reuse also end after a fixed age, so no path is matched on anchors older
   than that, at the cost of more anchor requests in a slow batch?
6. Would a maintainer rather drop the roots' gate decisions (section 13, alternative
   8), which gives 86 round trips per build with no batch but drops a refusal main
   makes?
