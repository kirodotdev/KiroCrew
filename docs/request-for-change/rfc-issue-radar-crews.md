---
title: Issue Radar Crews — autonomous issue workers with a public claim ledger
summary: "The crew ledger and its agent surface are on main. Verified at `80bd0a81f`: `apps/builtins/issue_radar/backend/crew_routes.py` serves the crew API behind a per-slot identity gate and a crew-conflict guard, and `apps/builtins/issue_radar/backend/agent_tools.py` registers `issue_radar_crew_read` / `issue_radar_crew_record` as the only credentialed read and write paths. `crew_brief.md` and `crew_ledger_spec.md` beside the backend are the companion specs for that surface. This audit did not re-classify every later phase of the RFC, so check the document before treating the whole design as shipped Re-audited 2026-11-14 against `1d08e941b3`: `issue_radar_crew_read` / `issue_radar_crew_record` are declared in the app's `app.json` `agentTools` block and served by `apps/builtins/issue_radar/backend/agent_tools.py` ([#33156](https://github.com/kirodotdev/KiroCrew/pull/33156)); [#33542](https://github.com/kirodotdev/KiroCrew/pull/33542) deleted `mcp_tools/apps.py`."
status: partial
revision: v1
author: kirocrew agent session, directed by diwm
created: 2026-08-08
last-audited: 2026-11-20
audited-at: 0c5d8bd5f3
doc-pr: 2300
implementation-prs: [2300]
tracking-issues: []
supersedes: []
superseded-by: []
---
# RFC: Issue Radar Crews — autonomous issue workers with a public claim ledger

Status: partial — core no longer ships the Issue Radar copy: the app runs from
[KiroCrewCaptain/kirocrew-app-issue-radar](https://github.com/KiroCrewCaptain/kirocrew-app-issue-radar)
(its `backend/` holds `crew_runtime.py`, `agent_tools.py`, `crew_brief.md` and
`crew_ledger_spec.md`), so the core paths below name the deleted copy. The crew
ledger and its agent surface were implemented in
`src/kiro_crew/apps/builtins/issue_radar/backend/crew_runtime.py`,
`src/kiro_crew/apps/builtins/issue_radar/backend/crew_store.py`,
`src/kiro_crew/apps/builtins/issue_radar/backend/crew_routes.py`, and the Issue
Radar Crews UI under `website/src/apps/issue-radar/`; the two agent ledger tools
are declared in the app's `app.json` `agentTools` block and served by
`src/kiro_crew/apps/builtins/issue_radar/backend/agent_tools.py` (moved out of
the core `mcp_tools/apps.py` by #33156). The §15 client surface
(`update_issue_comment` and `create_pull_request` in `github_client_writes.py`,
`POST /issue/comment` in `crew_routes.py`) and the Phase 3 auto-merge path
(`may_arm_auto_merge` in `crew_runtime_prompt.py`) are on main; no crew-level
semaphore (§14, Phase 4) is. The body below remains the historical
design record and differs from the shipped implementation where later safety
work superseded a mechanism (for example, a scoped `SafetyOverride` replaces
`slot._trust`).

**Disambiguation.** "Crews" already names two other things in this repository: the
agent-template roster at `/capabilities` → Crews (`website/src/pages/KiroCrewAgentsPage.tsx`),
and "Crew Mode" in `rfc-orchestrator-chat-sessions.md`. This RFC's crews are
neither. A crew here is a long-lived worker session that works one repository's
open issues. The name is kept because it is the one the feature will be called;
its i18n keys live under `apps.issueRadar.views.crews.*` so nothing collides.

---

## 1. Summary

A **crew** is a named, avatared worker that continuously watches one repository's
open issues. It picks up work inside a label scope, investigates, replies to
requesters, implements fixes, opens pull requests, drives them to green, resolves
merge conflicts, and waits for merge. When the next step is a judgement that is
not its own, it does not wait for one: it says what it found and what decision it
thinks somebody has to make, in a comment on the issue, labels the issue with a
configurable label, records the pass, releases its claim and moves to the next
issue.

A crew is implemented as a dashboard chat session plus a scheduler. Coordination
between crews — including crews belonging to other people — runs through a single
public comment on each issue, edited in place, plus a `crew:` label as a cheap
index.

Two surfaces are added to the Issue Radar app — a **per-crew page** and a
**create/edit dialog** — plus a protocol card on the app's existing Settings page.
They mount as a fourth `MainView`, so the app's existing three-column shell
carries them unchanged. There is deliberately no human inbox: nothing queues for a
human, so there would be nothing for one to show.

Two companion documents carry the detail this one deliberately does not repeat
(both now in the app repository's `backend/`):

- `src/kiro_crew/apps/builtins/issue_radar/backend/crew_brief.md` — the crew's
  behavioural contract, delivered to the model verbatim.
- `src/kiro_crew/apps/builtins/issue_radar/backend/crew_ledger_spec.md` — record
  schemas, the phase enum, the event log, and the two MCP tools.

## 2. Why, and the honest ceiling

The value case is not "fix issues faster". It is that a maintainer's issue tracker
accumulates work that is individually small and collectively unbounded, and that a
worker which reads an issue, recognises it as already fixed, and says so is doing
real work.

The ceiling is measured, not assumed. An audit of 40 of the 50 most recent
Kiro Crew issues found:

- **3 of 40 (7.5%)** were cleanly implementable without a human decision.
- **15 of 40 (37.5%)** were duplicates of work already fixed or already in an open
  PR.
- Of the 3 implementable candidates, 2 named the wrong root cause in the issue
  text.

Two consequences shape the whole design. First, **deduplication is the highest-value
step**, not implementation — so it is a mandatory part of investigation, performed
before any claim is made. Second, **"skipped — duplicate of #2240, already fixed on
main" is a successful turn**, and the UI must present it that way, or a crew told to
keep working will manufacture work.

Throughput is measured in hours per issue, not minutes. A full implement-to-merged
cycle in this repository routinely takes 4–8 CI rounds across several hours. The
per-crew page therefore shows *phase and next step*, not a velocity number.

## 3. What a crew is at runtime

| Element | Mechanism |
|---|---|
| Identity | a crew record under `repos/<owner>/<repo>/crews/<id>.json` |
| Execution | one dashboard `_ChatSlot`, key `crew-<id>` |
| Behaviour | `crew_brief.md`, injected into the conversation (§9) |
| Memory across turns | the ledger, not the transcript (§10) |
| Clock | the Issue Radar watcher (§4) |
| Backstop clock | AutoNudge, only when the watcher has nothing and the crew stalled |
| Authorisation | per-slot trust, re-established every cycle |
| Workspace | one git worktree per issue |

The closest existing precedent is Research Lab (`auto-research`), which runs from
its own repository (`backend/campaign/agent_mode.py` in
[kirocrew-app-auto-research](https://github.com/KiroCrewCaptain/kirocrew-app-auto-research)): an app-owned
dashboard slot, an autonudge loop, per-slot trust, a STOP sentinel, and a TTL
watchdog. That launch sequence is the one to copy.

A crew is scoped to **one repository**. Issue Radar is repo-first — you select a
repo, then create crews inside it — so there is no repo field on the crew.
Crew names are unique per repository.

## 4. Scheduling: the watcher is the clock

A crew should always have something to do. While one issue waits on CI, it should
advance another. That is a scheduling property, not an agent property, and it is
worth stating plainly what cannot be done:

**A turn cannot be made not to end.** The turn ends when the model stops emitting
tool calls, and `agent.chat_turn_timeout_secs` caps it (range
`CHAT_TURN_TIMEOUT_MIN`–`CHAT_TURN_TIMEOUT_MAX` in `config/sections_limits.py`, clamped
against the ACP prompt timeout by `prompt_timeout_for_ceiling` in `acp/client_timeouts.py`). A crew working three issues across six
hours is therefore many turns, and something must start each one.

That something is the **Issue Radar watcher**, extended into the crew scheduler.
It is the only always-on loop in the app: `watch.py:_watch_loop` runs on
`app.on_startup` at `POLL_INTERVAL_SEC = 60`. Everything else in the app —
including the probe-coalescing and staleness machinery in `routes.py`
(`_PROBE_COALESCE_SEC`, `LIST_POLL_MAX_STALENESS_SEC`) — is driven by HTTP
requests from the frontend, so **with no tab open, none of it runs and none of its
caches are fresh**. A crew cannot trust them.

The watcher gains a zero-LLM sweep over every crew's open work items, comparing
the six unblock signals (§6). When a signal changes, it wakes the owning crew.
Two gates must be treated differently from today's behaviour:

- `is_app_enabled(APP_NAME)` is kept — app disabled means crews stop.
- the per-repo `notify_on_new_issue` gate is **not** inherited. That is a
  notification preference, not a fetch switch.

AutoNudge remains armed as the backstop for the case the watcher cannot see: the
crew simply stopped. Its state is persisted (`~/.kiro/crew/autonudge.json`), it
re-arms its timers on gateway start (`AutoNudgeService.start` in `autonudge.py`),
and its fire path rehydrates a non-resident slot before giving up.

## 5. The turn contract

Every turn, in this order:

1. **Read the ledger.** Paused or retired → stop.
2. **Reconcile.** Check unblock signals on every open work item. Where a worktree
   has uncommitted changes, run `git status` and reconcile against the ledger — the
   previous turn may have been cut off by the 2-hour ceiling or a restart, and the
   files on disk are ahead of what was recorded.
3. **Advance** the single most advanceable item, in priority order: an item that
   was being edited → a merge conflict → CI turned red → new review comments →
   approved/mergeable → the requester replied → CI turned green.
4. **Pick up new work** only if nothing above is advanceable and the crew is under
   its open-item limit.
5. **Write the ledger.** Always, including turns where nothing moved. Also at any
   checkpoint inside a turn that precedes something long.

The ledger write is a hard step, not an instruction to be followed when
convenient: it is the only thing that survives compaction, the turn ceiling, and a
gateway restart.

## 6. Unblock signals

| Signal | Source |
|---|---|
| requester replied | issue timeline, comments after the crew's own |
| CI state changed | PR check-runs + commit statuses |
| approved / changes requested | PR reviews |
| merge conflict appeared | PR `mergeable` / `mergeable_state` |
| PR merged | PR state |
| post-merge comment | PR timeline after the merge commit |

All six, or an item stalls silently.

## 7. Claim protocol

The tool is for a maintainer working their own repository, so a public comment is
an acceptable coordination substrate. It is also the only one available: every
GitHub write goes out as the operator's own `gh` identity — there is no per-crew
GitHub identity, no PAT, no App (module docstring of
`apps/builtins/issue_radar/backend/github_client.py`) — so crews cannot be
told apart by author, and attribution must live in the comment body.

**Claim on commit, not on look.** Investigation leaves no trace and is free;
a claim is a public comment. A crew reads, deduplicates and decides first, and only
then claims. This is what keeps the 37.5% duplicate rate from producing a comment
on every duplicate.

**One comment per crew per issue, edited in place.** Never a second comment.
GitHub does not notify subscribers on an edit, so progress edits are silent where
new comments would not be. Edit only on real progress.

```
👻 **Whirlpool** is on this · Kiro Crew Issue Radar
implementing · PR #2271 · CI round 3 · updated 20:44 UTC

<details><summary>progress</summary>

- `18:02` claimed — read the issue and the 4 call sites
- `18:14` confirmed not a duplicate — #2240 is a different code path
- `20:44` CI round 3 — 41/47 green, 6 reds inherited from main

</details>

<!-- kirocrew-crew v=1 id=c_7f3a phase=implementing pr=2271 updated=2026-08-08T20:44:12Z -->
```

Two visible lines, history folded. The HTML comment is the machine payload, and
`id` is the crew id rather than the name — a crew may be renamed and must still
recognise its own claim.

**The format carries a version, because it is a public wire format.** Everything the
marker expresses — the phase vocabulary, which phases age toward the TTL, the
comment-id tie-break, the three `crew:` label names — is parsed by crews belonging to
*other people*, running a build of this app the local operator neither controls nor
can upgrade. Without `v` that is a one-way door: no later change can be made
compatibly and there is no channel through which to warn anyone. So `v=1` ships from
the first release, and the rule for meeting an unknown one is **treat the claim as
valid and live** — skip the issue, do not claim it, do not touch the comment, and
never take it over. The two errors are not symmetric: reading an unknown marker as
"not a claim" puts two crews on one issue, which no later step can undo, while
reading it as a claim costs one candidate out of an unbounded backlog. That is the
same asymmetry the label index already rests on. Within a version, keys may be added
and unknown keys MUST be ignored; anything that changes an existing key's meaning,
the phase vocabulary, the TTL basis, the tie-break or the label names needs a new
`v`. Full rule in `crew_ledger_spec.md`.

**The timestamp is written by the crew, in the body.** Not read from GitHub's
`updated_at`, because that field moves on *any* edit — including a human fixing a
typo in the crew's comment, which would silently renew a dead claim.

**Tie-break.** Two crews in the same label scope can both finish investigating and
claim within seconds. After posting, a crew re-reads the comments; if another
crew's marker carries a lower comment id, it yields — editing its own comment to
say so rather than deleting it, because the yield is useful history — and picks
again. Markers in a terminal phase (`resolved`, `skipped`, `yielded`, `handed-back`,
`preempted`) are excluded from the ranking: a claim comment is edited rather than
deleted, so a finished one is normally *older* than the live claim that replaced it
and a caller taking the oldest marker unfiltered would pick the dead one every time.

**TTL is phase-aware.** A claim ages only in the phases where the crew is supposed
to be acting: `claimed`, `investigating`, `implementing`. `awaiting-ci`,
`addressing-review` and `awaiting-merge` are exempt —
an open PR is stronger evidence of a live claim than any
heartbeat, and a crew waiting three days for a review makes no progress to record.
Default TTL 48 hours. The exemption is conditional on the artifact that justifies
it: a waiting-phase marker naming no PR, or naming one closed without the issue
being resolved, has nothing standing in for a heartbeat and ages as though it were
active.

**Labels as a cheap index, not as authority.** `_ISSUE_JQ` already projects
`labels`, `body` and the comment **count** for every open issue
(`_ISSUE_JQ` in `github_client_repo_reads.py`), so one list call answers both "is this in my scope" and
"is anyone on it". `comments == 0` means definitively unclaimed with no timeline
read at all. The asymmetry that makes divergence safe:

- label present → skip, no verification. A false skip only costs a different issue.
- label absent → still read the comments before claiming. A lost label cannot
  cause duplicate work.

Three labels, created on first use via `create_label`: `crew: in progress`,
`crew: needs decision`, `crew: awaiting reply`. No completion label — the issue is
closed by the PR's `Fixes #N` and the PR link is already in the timeline.

**Crews do not apply taxonomy labels.** `.github/workflows/issue-triage.yml`
labels every issue on `issues: opened`, from an allowlist-by-construction, and it
only ever adds. So the crew's writable label set is exactly the `crew: ` prefix —
which is also the entire label allowlist the backend has to enforce.

**Release on a human-needed judgement.** A crew never holds an issue waiting for a
person. The moment it concludes the next step is a decision or an investigation
that is not its own, it comments with what it found and what decision is needed,
applies the repo's configurable needs-human label, records the pass in the shared
skip index with scope `needs-decision` or `needs-investigation`, removes its
`crew:` label and edits its claim comment to a terminal phase. There is no window
to expire, because nothing is held. The comment is the deliverable: a private
block has become a public question, which is worth more to the human than a queue
entry and costs the fleet nothing.

**Dead-crew takeover closes the protocol's worst failure mode.** Hand-back is a
live crew releasing its own claim, and it is the only release path a crew can be
asked to perform. A crew that simply *dies* mid-claim performs none: its label and
its comment persist, every other crew skips the issue on the label alone, and the
TTL expires against nobody. Without an actor the TTL is decoration and one crashed
process removes an issue from every crew's queue permanently.

The actor is the next crew that would otherwise have skipped the issue — there is
no sweeper, and none can be assumed, because the other participants are crews on
other people's machines. It is the one carved exception to "never edit another
crew's comment", and it is deliberately narrow: the successor may remove the stale
`crew:` label, **append** a takeover note, and set that marker's `phase` to
`preempted`. Nothing existing is rewritten or deleted, so the record stays
auditable and exactly one marker on the issue reads as a live claim afterwards.

The bar is evidence, not arithmetic, because `claim_ttl_hours` is a
**per-installation** setting that the comment protocol does not communicate: a crew
elsewhere may run a shorter TTL and think a live claim expired. So a takeover
additionally requires that the issue has had **no activity of any kind** since the
claimed timestamp — no comment, no cross-referenced commit or PR, no label change —
and a compare-and-set immediately before the write, re-reading `updated` and
aborting if it moved. Work a crew did but did not record still proves it is alive;
the timestamp cannot see that and the issue's timeline can. A crew that later finds
`phase=preempted` on its own comment accepts it rather than contesting it. Full
conditions in `crew_ledger_spec.md`.

## 8. Work isolation

**One worktree per issue**, created at claim, path recorded in the work item.
Branch `crew/<name>/issue-<n>`.

**At most one item in an editing phase per crew**, enforced by the store rather
than asked for in the brief. Editing means a worktree with uncommitted changes.
Two of them is how a fix for one issue gets committed onto another issue's branch,
across a `cd` the crew has forgotten about, and it is close to undetectable
afterwards.

Cost is real: a worktree of this repository measures **1.3 GB, of which 763 MB is
`website/node_modules`**. Two mitigations, both required:

- Install frontend dependencies **only when the diff touches `website/`**. Most
  issues are backend-only. Never share or symlink `node_modules` between
  worktrees — a rebase that moves `package-lock.json` leaves the crew testing
  against a toolchain it does not have, and the resulting red looks exactly like
  inherited breakage.
- Delete on `resolved` — not on green (a conflict may still arrive) and not on
  merge (post-merge comments may still arrive). A TTL sweep catches abandoned ones.

Concurrent git operations against the same repository (`fetch`, `worktree add`)
can contend on locks under `.git`. Retry with backoff, and distinguish retryable
contention (`cannot lock ref`, `index.lock exists`) from failures that will never
succeed on retry (`non-fast-forward`, a real conflict).

## 9. Behaviour delivery and its cost

The brief is **injected into the conversation by the backend**, so it works with
whatever agent the user picked. No agent spec is shipped for crews, and nothing
has to be pasted anywhere.

**Injection is a presence check, not a schedule.** The backend scans
`slot.messages` for the sentinel `<!-- kirocrew-crew-brief v1 -->`, requiring the
carrying message to be at least as long as the brief so that a compaction summary
quoting the sentinel is not a false hit. On a miss, inject. One rule covers session
start, post-compaction, gateway restart, and any future truncation mechanism, with
no detection heuristic to get wrong.

The cost model matters because it is not intuitive. Measured against this machine's
own usage shards (3,241 records over 10 days):

| Fact | Value |
|---|---|
| marginal credits per 1k of context, `claude-opus-5` | **0.154** (n=1,416, context < 250k) |
| `context_window` reported for `claude-opus-5` | **1,000,000** (n=2,271) |
| brief size | ~6.4k tokens |
| a busy real session today | 79 turns, 1,005 credits, 12.7/turn |

Anything appended to `slot.messages` **accumulates**: a nudge is appended as a user
message (`state_parts/chat_slot.py`, `enqueue_or_run_prompt`), and so is a tool result
(`dashboard/chat_turn/tool_results.py`). A brief re-sent on all ~80 turns of a day is therefore
present ~80 times, costing about 0.5·N² ≈ **3,200 credits/day/crew** — three times
the entire real session above. Reading it from a file each turn is worse still: the
tool result accumulates identically *and* costs an extra full-context round-trip.
The 1M window means compaction does not rescue this early.

The presence check reduces that to a handful of injections a day, ~1 credit each.
The quadratic term is what the argument turns on, so the brief growing does not
change the conclusion — it widens the gap between the two strategies.

A **compressed Never block** (~80 tokens) rides in every nudge alongside the
volatile snapshot. The injected brief is a *user* message, not a system prompt, and
carries less authority for it; keeping the hard prohibitions adjacent to the
instruction is the cheap way to buy that back.

Per-crew `model` overrides whatever the chosen agent pins, since
`get_or_create_slot` takes `model=`.

## 10. Storage

Full schemas in `crew_ledger_spec.md`. The shape, and the three things that are
easy to get wrong:

**The ledger is working memory, not a report.** It must carry enough to resume
cold — worktree, branch, base SHA, what was tried and rejected and why, and a
`next` field holding a resumable *intent* ("add the Windows branch to
`_safe_chmod`, the regression test already fails") rather than a status
("implementing").

**The phase enum drives three classifications that do not coincide.** TTL-active is
three phases; counting against `max_open` is every non-terminal phase *except*
editing is `implementing` plus `addressing-review` with uncommitted
changes. One boolean cannot express this.

**Event text becomes public.** The event log feeds both the crew page's work log
and the `<details>` list inside the public claim comment, so the stricter side
governs: no absolute paths, no host names, nothing about the machine. Worktree
paths live in the work item's own fields, which stay local. Redact on the way in,
as `issue_radar_record_investigation` already does.

The agent write path is **two narrowly-allowlisted routes** — one read, one that
upserts work-item state and appends one event together, so a phase cannot change
without a logged reason. The allowlist entry must be the **full path**, never the
`/api/apps/issue-radar` prefix: prefix-matching there would also admit the app's
GitHub write routes to anything holding the internal secret
(`_MIXED_INTERNAL_API_PATHS` in `dashboard/server_internal_paths.py`).

## 11. UI

Crews is a fourth `MainView`, not a dashboard tab. Dashboard tabs render full-width
with no list column (`Workspace.tsx`), while `issues` and `pulls` render
`list column + ResizeHandle + main` — which is the shape this feature needs.

```
COLUMN 1 (nav only)   COLUMN 2 (list)        COLUMN 3
CREWS            3    ▸ Andromeda    ●    the selected crew's page:
  Crews               ▸ Whirlpool    ●    stats, open work, recent events
FILTERS               ▸ Pinwheel     ●
PULL REQUESTS
SETTINGS                                    (protocol settings live on the
                                             app's Settings page)
```

This mirrors the Settings section's existing general-page-plus-per-item structure.
State indicators live on the column-2 rows, as they do in `IssueList`; column 1
stays navigation. Filter chips (All / Working / Needs you / Paused) sit in the
column-2 header. Give the crew list its own width key rather than reusing
`LIST_WIDTH_KEY`, or crew and issue column widths move together.

There is no human inbox, and that is the point: a crew never queues work for a
person, so there is nothing for an inbox to hold. A judgement that is not the
crew's becomes a comment on the issue and a labelled, indexed pass — visible where
the issue already is, to anyone who looks at the repository, rather than only
inside this app. The repo-wide protocol settings, including which label marks an
issue as needing a human, live on the app's existing Settings page.

Registration is two files: `lib/types.ts` (`MainView`, `ExpandedSection`) and the
`Workspace.tsx` branch.

Evidence: attached to the PR description as GitHub `user-attachments` (see the PR
template's Screenshots section) — the crew list, the crew page,
the create dialog and the protocol settings in both themes, plus a recording
walking the flow end to end. Captured from the real built SPA by
`website/scripts/capture-crews.mjs` and `record-crews.mjs`, which share their
fixtures via `scripts/lib/issue-radar-crews-fixtures.mjs`.

## 12. Identity

**Avatars are Kiro ghosts.** The 24×28 body bitmap (`KIRO_GHOST_PIXELS`) and an
8-entry outfit table that differentiates ghosts by hat, glasses and cape rather
than body colour (`OUTFITS`) live in
`website/src/apps/issue-radar/components/crew-ghost-sprite.gen.mjs`, a hand-run
program that bakes them into the sprite sheet `crew-ghost-sprite.png` beside it.
`components/CrewGhost.tsx` shows one cell of that sheet as a plain `<img>`. The
outfit is selected by a djb2 hash of the avatar seed (`djb2` in `CrewGhost.tsx`),
so a crew's look stays stable.

DiceBear `pixel-art` (`components/CrewAvatar.tsx`) is deliberately *not* reused:
it is already the visual language of the agent-template roster, and a crew must not
look like an agent definition. Ghost art is also brand-correct, which matters,
because `AUTOSDE.yaml`'s `use-lucide-icons` rule blocks new inline
`<svg viewBox>` in any `.tsx` file including tests. The baked png meets that
rule's brand-mark exception (an asset, a full-colour `<img>`, the Kiro mark).

`avatar_seed` is stored **separately from `name`**, so renaming a crew keeps its
face. An explicit `avatar_variant` pins one outfit.

**Names are galaxies**, 24 of them, no two sharing their first two letters so a log
line is unambiguous at a glance:

```
Andromeda  Bode      Butterfly  Carina     Cigar      Cocoon
Draco      Fireworks Fornax     Grus       Hoag       Leo
Mayall     Medusa    Pinwheel   Porpoise   Sculptor   Sombrero
Spindle    Tadpole   Triangulum Tucana     Ursa       Whirlpool
```

Allocation excludes every name ever used, **including retired crews** — a retired
crew's work log and its check-in comments still carry its name, and reuse would
make an old comment look like a live claim. Exhaustion degrades to `<Galaxy> II`,
which is also astronomically correct. Uniqueness is enforced server-side on create
(409), not merely by the suggestion chips: the name field is free text.

## 13. What bounds a crew

All crews run allow-all-tools and unattended. What that means, and what is left:

**Still enforced in code.** The PreToolUse hook path fires independently of
`allowedTools` (the PreToolUse paths in `dashboard/chat_turn/tool_rows.py` and `tool_approval.py` — `allowedTools` skips *approval*, not the
hook), so Kiro Crew's own policy still hard-refuses destructive commands,
force-pushes to protected branches, and credential-file reads. Branch protection
keeps crews off `main`. Every PR needs human approval before merge, so nothing
lands unreviewed. `_repo_can_write` fails closed on permission checks
(`routes.py`). The `crew: ` label prefix is enforceable server-side at the
label route. The one-editing-item rule is enforced by the store.

**Asked for, not enforced.** Not modifying the gate configs that judge a crew's own
PR (`.github/`, `AUTOSDE.yaml`, `.woke.yml`, `.jscpd.json`). A `pull_request` run
on a same-repo branch executes the workflow from the PR head, so a PR that raises
`--max-warnings` makes its own lint failure disappear and the mechanical gate goes
green. What catches it is the four AI review gates reading the diff, plus the human
approval every PR needs. The rule lives in the brief's Never list — and, because
that list rides in every nudge, it is now the most-repeated rule in the design
rather than the least.

**Inherited from the chosen agent.** Whatever MCP servers it carries. An unattended
crew on an agent with credential-adjacent servers has that reach.

## 14. Phase 0 — runtime gaps that must close first

These are not hardening; without them the feature does not work.

**Approval parks for two hours.** As measured for this RFC, the dashboard turn
path did not use `request_approval` and hardcoded its own 7200s wait, then denied;
the 180s background variant (`DashboardState._BACKGROUND_APPROVAL_TIMEOUT_SECS`)
was only reachable from the Slack gateway. A crew that tripped one untrusted tool
held its slot for two hours and then failed, silently. The shipped runner bounds
the wait by `DashboardState.approval_timeout_for` (the 180s window for an
unattended slot) and `tool_approval_timeout_secs()`.

Fix: set `slot._trust = True` per crew, and re-establish it every cycle from a
crew watchdog. `_trust` is **not persisted** — `auto_research` re-sets it each
watchdog cycle for exactly this reason (`auto_research/campaign/watchdog.py`, `_watchdog_loop`: "restart-durable;
bounded above"). A process-wide yolo toggle is not a substitute: it dies with the
process while autonudge survives it, so the first turn after a restart walks into
the 7200s wait. A crew that finds itself unauthorised must report and pass rather than
wait.

**Nothing caps concurrency.** As measured for this RFC, chat slots and
concurrent turns were uncapped; the nearest analogue, terminal sessions, caps at
12 (`_MAX_SESSIONS` in `dashboard/handlers/terminal_session.py`). The cold-start ceiling is
`new_cold_start_semaphore` in `session_allocation.py` — a `PrioritySemaphore` of
4 background permits plus 1 foreground reserve — and host memory. Unattended
app-owned turns are capped by `DashboardState.MAX_BACKGROUND_TURNS`. Add a
crew-level semaphore — `code_review_sage`'s `Semaphore(max)` plus a ceiling is
the pattern.

**Idle cleanup kills loops permanently.** `/api/chat/slots/cleanup`
(`api_chat_slots_cleanup` in `dashboard/chat_api/slot_lifecycle.py`, 3-day default) marks an idle slot `closed`. The autonudge
fire path rehydrates without `adopt_closed=True`, so it cannot reach a closed slot
and **removes the loop** — terminally. Pin crew slots, and pass `adopt_closed=True`
on that rehydrate.

## 15. Missing GitHub client surface

| Needed | Status |
|---|---|
| `update_issue_comment` → `PATCH /repos/{o}/{r}/issues/comments/{id}` | **missing.** The only PATCHes are on `issues/{n}` and `pulls/{n}`, both state-only |
| `id` and `updated_at` on normalized comment rows | **missing.** `_normalize_timeline_event` keeps only `kind`/`actor`/`created_at`/`body`, so the comment cannot be addressed for an edit |
| `create_pull_request` | **missing** from this client. A parallel implementation exists in `auto_improvement/profiles/github_repo/pr_recipe.py` |
| `/issue/comment` HTTP route | **missing.** `add_issue_comment` exists in `github_client_writes.py`; only `/pull/comment` is routed |
| everything else (list, timeline, labels, checks, reviews, merge, auto-merge, rerun) | present — 12 write functions |

The marker's `v` needs one more read-side change. `_parse_crew_marker` already
tolerates an unrecognised key — it reads named keys only — so a `v=1` marker parses
today without breaking, but the version is dropped rather than reported, and a
caller that cannot see it cannot apply the compatibility rule. So the parsed payload
must carry `version` (absent → `1`), and the selection path must skip an issue whose
marker names a version it does not know instead of treating it as unclaimed. The
parse is the safe half; the decision is the half that matters.

Empirically unverified, worth one real test before relying on it: whether editing a
comment bumps the *issue's* `updated_at` (which would make every heartbeat visible
to the change probe), and whether GitHub disables an armed auto-merge when a branch
becomes conflicted. The design re-arms auto-merge unconditionally after resolving a
conflict, which is idempotent and costs nothing if it was still armed.

## 16. Implementation phases

**Phase 0 — guardrails.** §14, three independent changes. No crew yet.

**Phase 1 — client surface.** §15's four missing pieces. Independently testable.

**Phase 2 — one crew, vertical slice.** Crew record + work item + event log with a
schema stamp from the first release (Issue Radar's "schema mismatch → refetch from
GitHub" strategy does not transfer: a crew record has no upstream). One worker,
one repo, claim → investigate → dedup → reply, stopping short of implementation.
This is where the claim protocol and the tie-break get exercised for real.

**Phase 3 — implementation and PR.** Worktree lifecycle, commit identity and
trailer, `Fixes #N`, CI-to-green, review rounds, merge conflicts, auto-merge.

**Phase 4 — N crews and the UI.** The crew semaphore, label-scoped routing, Your
Desk, the crew page, the create/edit dialog, notifications.

## 17. Open items

- **`max_open` is the only cap on concurrent worktrees now that nothing is held for
  a human.** A crew releases an issue the moment it needs a judgement it cannot
  make, so the old escalation queue — and the per-crew cap and 3-day window that
  bounded it — are gone. Whether `max_open` alone is the right bound is a question
  for the first real run, not a design decision.
- **The brief's phase playbooks are all always-present.** Splitting the ~6.4k into
  a small always-on core plus files read on entering a phase would cut the flat
  cost to ~10 credits/day and put the i18n rules in front of the model at the
  moment they matter. Not adopted; the flat cost is affordable and the indirection
  has its own failure mode (a crew that skips the "read this first" step acts on
  incomplete rules). The takeover rules make this worth revisiting if the brief
  keeps growing — they are read on one turn in many, and a crew that has never met
  a dead claim pays for them on every turn.
- **Requiring the crew to declare any gate-config change in the PR body** would
  convert §13's residual risk from silent to declared. Cheap; not yet in the brief.

## Appendix — measured facts

Everything quantitative in this document, and where it came from. Values are
as measured when this RFC was written; the cited symbol is the live source.

| Fact | Value | Source |
|---|---|---|
| Auto-fixable share of recent issues | 3/40 (7.5%) | 10-agent audit of 40 of the 50 latest issues |
| Duplicate share | 15/40 (37.5%) | same |
| Marginal credits per 1k context, opus-5 | 0.154 | regression over `~/.kiro/crew/usage/tokens/*.jsonl`, n=1,416 |
| `context_window`, opus-5 | 1,000,000 | same shards, n=2,271 |
| Busiest real session, 2026-08-08 | 79 turns / 1,005 credits | same shards |
| Brief size | 25,781 chars ≈ 6.4k tokens | `crew_brief.md` |
| Worktree size | 1.3 GB (763 MB `node_modules`) | `du -sh` on a real worktree |
| Watcher interval | 60s | `POLL_INTERVAL_SEC` in `watch.py` |
| Turn ceiling | 7200s | `CHAT_TURN_TIMEOUT` in `constants.py`, `dashboard/turn_dispatch.py` |
| Dashboard approval wait | 7200s, hardcoded | `DashboardState.approval_timeout_for` |
| Background approval wait (unreachable here) | 180s | `DashboardState._BACKGROUND_APPROVAL_TIMEOUT_SECS` |
| Agent cold-start concurrency | 4 + 1 foreground reserve | `new_cold_start_semaphore` in `session_allocation.py` |
| Terminal session cap (contrast) | 12 | `_MAX_SESSIONS` in `handlers/terminal_session.py` |
| Idle cleanup threshold | 3 days | `api_chat_slots_cleanup` |
| `auto_research` trust TTL | 24h | `auto_research/campaign/watchdog.py` |
| Repository labels | 34 total; `crew: ` is the crew-writable set | `gh label list` |
