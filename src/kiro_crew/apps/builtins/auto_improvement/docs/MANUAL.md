# Auto-Improvement — user manual

An opt-in built-in app that finds and fixes real defects in a GitHub or GitLab
repository, then opens them as **draft pull or merge requests** for you to review.

Its central idea: **measure before you change, and never let the agent grade its own
work.** The agent proposes; deterministic Python decides. That is why a run can honestly
report "I found nothing" — and why a fix that reaches you has already been proved.

---

## 1. Before you start

You need:

* **`git`**, plus the CLI for your repository's host: an authenticated **`gh`**
  (`gh auth login`) for GitHub, or an authenticated **`glab`** (`glab auth login`) for
  GitLab. An unauthenticated CLI only fails at the moment a PR or MR is drafted, which is
  the worst time to discover it — so the app checks the one your repository needs up
  front and refuses to start.
* **A GitHub or GitLab repository with a Python test suite.** The suite is the app's
  measuring instrument, so this is a hard requirement, not a nicety.
* **`ruff`** (optional). Improves defect discovery; the app degrades cleanly without it.

The app is **disabled by default** (`defaultEnabled: false`). Enable it from the Apps
page, then open **Auto-Improve** in the left nav.

Enabling the app also creates two Crew Members: **auto-improvement-scout** and
**auto-improvement-engineer**. Open Crew Members to edit their permanent rules,
talk to either member, or inspect its private memory. Each has its own memory;
the Scout's candidate report is the handoff to the Engineer.

The Run button coordinates their work. The Scout investigates; the Engineer
implements candidates in isolated worktrees; the app's deterministic tests and
measurements decide acceptance. Each assignment has a fresh conversation,
listed in member activity and chat history. The run feed identifies its member;
open that member's activity to inspect the assignment conversation.
Member identity, rules and memory survive the next run.
Disabling the app stops the run and retains both members and their history.
Changing a member's app template, or losing its private store, prevents
subsequent runs until that member is repaired. A deleted member does not: the next
run or gateway start creates that role afresh, and the deleted member's memory stays
with its old identity. Disable the app to keep it from creating its members.

Before starting an assignment, the app checks that working directory's
`.kiro/agents` files. A project agent named `auto-improvement-scout` or
`auto-improvement-engineer` would replace the app's governed template, so the
assignment refuses to start. The refusal identifies the conflicting file:
rename or remove that project agent before retrying. Unreadable or invalid agent
specs also require repair before a run; a different filename or a symlink does
not bypass the check. JSON and Markdown specs are checked, with JSON taking
precedence over a same-stem Markdown file. Parent directories are not scanned.

Unattended assignments retain the app's credential-isolation prerequisite.
The gateway's effective sandbox must be `strict`, selected through the
`sandbox.min_level` governance floor, or the operator must make the existing
explicit `acceptUnsandboxedAgentRisk` decision. The `cc` profile leaves SSH and
GitHub CLI credentials readable and requires the same explicit risk acknowledgement
as `auto` and `standard`. Setting `agent.sandbox` to an unsupported value is not a
substitute. Kiro reports credits rather than USD; use cycle and time limits to bound
these runs, since the app does not convert credits to dollars.

### Recover a missing or changed member

Stop the run and wait until it finishes stopping before repairing either role.
If only the template changed and the recorded member and private store are intact,
open **Crew Members → Edit member → Agent template**. Restore
`auto-improvement-scout` for the Scout or `auto-improvement-engineer` for the
Engineer. This keeps the member's identity, rules, memory and history.

If the recorded member was deleted, or `config.json` lost its record, there is
nothing to repair. The next run or gateway start creates that role afresh, as on
the first enable: a new member with default rules and empty private memory. It logs
one line naming the role, and the other role keeps its identity. To keep the old
member's memory instead, restore its record from a backup of `config.json` before
then.

If the recorded member is still in `config.json` but its private store is missing,
restore the store from backup to retain its memory, or explicitly create a fresh
replacement:

1. Disable Auto-Improvement, then stop the gateway before editing files.
2. Use that gateway's data home: its `KIROCREW_HOME`, normally `~/.kiro/crew`.
   Keep backup copies of `config.json` and
   `apps/auto-improvement/data/crew.json` there before changing either.
   The latter holds both role mappings for the app, across all repositories.
3. If the broken role's canonical name (`auto-improvement-scout` or
   `auto-improvement-engineer`) is occupied, rename that key under `agents` in
   `config.json` to an unused name. Preserve the entire member record, including
   `member_id`, `memory_store` and `source`. If its store declaration exists,
   update `memory_stores[<store>].owner_member` to the new label; keep
   `owner_member_id` and the store key unchanged. Leave existing directories intact.
4. In the working `crew.json`, remove only the broken role's property:
   `discovery` for Scout or `implementation` for Engineer. Keep valid JSON and
   retain the healthy role's exact ID, even if that member has been renamed.
5. Restart the gateway and re-enable Auto-Improvement. The missing role receives
   a fresh identity and empty private memory; the healthy role keeps its identity,
   name, rules, memory and history.

Neither replacement transfers old memory or manual documents. Existing store files,
member documents and transcripts remain associated with the old identity; missing
data is not recreated. Old sessions do not become sessions of the replacement.
While the old store's record is kept, it reserves the old ID, so the replacement
gets a new one.

### Is my repository a good target?

The gate runs your suite several times per candidate (build → lint → collect → RED twice
→ GREEN → suite-stays-green). Suite runtime is therefore the dominant cost.

| Suite | Verdict |
|---|---|
| Under ~2 min | Ideal. |
| 2–10 min | Workable; expect fewer candidates per hour. |
| Very large monorepo | Narrow the blast radius with `editAllowlist` (§7) so the gate runs only the relevant tests. Without that the whole-suite steps can exceed their timeout, which the app must read as "regressed". |
| No tests | Not a target. There is nothing to measure and nothing to prove a fix against. |

---

## 2. Connect a repository

1. Paste an `https://github.com/<owner>/<repo>` or `https://gitlab.com/<group>/<project>`
   URL and click **Connect**. A self-hosted GitLab URL works once its host is listed in
   the `dashboard.gitlab_hosts` allowlist and resolves to a public address. A host that
   resolves to a private (RFC 1918), loopback, link-local or other reserved address is
   refused even when it is listed.
2. Pick a **base branch**. The picker shows branches that the remote still lists and
   the scratch clone can check out, with the remote default first when available.
   If the remote query fails, the picker uses the clone's branch list.

The app clones into its own scratch directory and immediately **disables push** on that
clone (both the fetch and push URLs are neutralized). It then re-checks this before every
run and refuses to start if the check does not hold.

When `gh` or `glab` is set to use SSH (its `git_protocol` is `ssh`), the clone goes over
SSH. If SSH refuses every key or cannot verify the host key, the app tries the HTTPS
address of the same repository once. When both fail, the error names each transport and
what it said.

Two refusals you may hit, both deliberate:

* **An unsupported-host refusal** — the host list is an allowlist, not a denylist.
  `github.com` and `gitlab.com` are built in; a self-hosted GitLab instance counts only
  once its host is added to the `dashboard.gitlab_hosts` config.
* **"Existing clone … has origin X, which does not match Y — refusing to reuse it"** —
  usually because `gh` or `glab` switched between HTTPS and SSH. Delete or move the old
  scratch clone and reconnect. The app will not silently reuse a clone it cannot vouch
  for.

Changing repositories clears `branch` and `scopeDiffBase`, because a branch belongs to the
repository it came from.

---

## 3. Calibrate the ruler (do this first)

A run takes the **bug track** by default; it needs no ruler (see the end of this
section). The **perf track** runs only when `config.json` sets `track` to `"perf"` by
hand — `track` is not settable through the config API or the UI. For a perf run, click
**Calibrate** before your first run.

Calibration measures your suite repeatedly to learn two things:

* **A baseline** — how long the suite takes.
* **A noise band** — how much that number moves on its own, computed as
  `max(2σ, floor)`.

The noise band is what makes a performance claim meaningful: a change is only a "win" if
it beats the band, not just the last measurement. It then runs a **canary** — a change
whose direction is known — to check the ruler can actually detect a win.

If the canary does not clear the band, the perf run **halts**: the ruler was not proven on
this target, and a "win" measured by an unproven ruler is exactly the unmeasured change this
app exists to refuse. The bug track is unaffected — it skips ruler pre-flight entirely,
because its RED→GREEN regression gate is the verdict and it has no noise band.

> A repository whose suite runs in about the time its own collection takes cannot prove a
> perf win this way. Use the app for the bug track only, or set `canaryAdvisory` to
> warn-and-continue if you accept that the resulting perf numbers come from an instrument
> that was never proven on this repo. A custom `benchmarkCommand` (set by editing
> `config.json`; the config API does not accept it) is never canary-certified, so with the
> default strict canary a perf run that uses it halts; it is usable only together with
> `canaryAdvisory: true`.

---

## 4. Run a loop

Click **Run**. Each cycle:

1. **Discover** — the agent reads your code and names candidate defects, pinned to
   file, line, and symbol.
2. **Propose** — candidates are authored in isolated git worktrees, one per candidate.
3. **Gate** — build/import, no new lint findings, the reproducing test collects, then it
   must **fail on your unmodified code (twice, to catch flakes)**, **pass with the fix**,
   and **leave the rest of the suite green**.
4. **Keep** — only a real transition is accepted.
5. **Draft a PR or MR** (or commit — §6).

A run ends on any of: the cycle cap, the time budget, the cost ceiling (only on a
backend that reports USD cost — on Kiro, which reports credits, it never trips, so
`maxHours` and `maxCycles` are the real bounds), **quiescence**
(3 consecutive cycles with no keep — "this region is mined out"), or **Stop**. Stop lands
between candidates, not mid-measurement, so it can take up to one gate cycle.

The activity feed shows the agent's own reasoning as it works. When a candidate is
rejected, that feed plus the finding's detail panel is where the "why" lives.

---

## 5. Read the findings

Click any finding to expand its evidence:

* **Defect** — what is wrong, in one sentence.
* **Hypothesis** — the concrete input and the wrong output.
* **Gate** — which stages passed (RED / GREEN / STAYGREEN / build / lint).
* **Reproducing test**, **diff**, **base commit**, **fingerprint**.

### What the statuses mean

| Status | Meaning | Retries? |
|---|---|---|
| `seen` | Discovered, not yet attempted. Usually the run ended first. | yes |
| `no_defect` | The agent investigated and found nothing real. **This is a success, not a failure** — an honest "no" beats an invented fix. | after 24 h |
| `failed_gate` | Did not build, added a lint finding, or its test would not collect. | sticky |
| `failed_verify` | The fix broke something else, or could not be proved. The anti-regression guard did its job. | after 24 h |
| `discarded_noise` | A perf change that did not beat the noise band. | sticky |
| `duplicate` | Same fingerprint already resolved; not re-filed. | — |
| `error` | A harness failure, not a verdict on the code. | after 24 h |
| `filed` | A draft PR or MR exists. **Review it.** | — |
| `committed` | Pushed to your branch (autocommit mode). Click **View commit**. | — |

Findings are keyed by a **content fingerprint** and scoped per repository *and* branch, so
switching either gives you a separate set, and the same defect is never filed twice.

`Forget` makes a finding retryable; `Purge` also removes its artifacts.

---

## 6. Draft PRs/MRs vs autocommit

**Draft PR / MR (default).** A verified fix is pushed to a generated
`auto-improvement/<kind>-<fingerprint>` branch and opened as a **draft** — a GitHub draft
PR or a GitLab draft MR. The app never marks it ready, never merges, and never enables
auto-merge or merge-when-pipeline-succeeds — those stay yours.

**Autocommit** (`directCommit`). A verified fix is committed straight to your base branch.
Use it on a feature branch you own. Guards that still apply:

* A **non-overridable protected-branch denylist** (`main`, `master`, `develop`,  <!-- wokeignore:rule=master -->
  `release/*`, …). A hand-edited config cannot widen it.
* If the branch moved while the run was working, the push is retried once after a rebase.
  A conflict aborts, and it never force-pushes — losing a race is a signal, not something
  to overwrite.

`autoPublish` (off by default) will mark a *fully green* draft ready-for-review. It never
merges. The gate is strict: open draft, verdict exactly READY, zero failing checks **and
at least one check actually run**, no unresolved comments.

---

## 7. Settings that matter

| Key | Default | Why you would change it |
|---|---|---|
| `maxCycles` | 25 | Deliberately generous. Let **time** and quiescence end a run — a low cycle cap leaves discovered findings at `seen`, never tried. |
| `maxHours` | 2.0 | The real bound on a run. |
| `maxCostUsd` | 5.0 | Ceiling on agent spend, counted only from backends that report USD cost; it never trips on Kiro (credits). |
| `quiesceAfter` | 3 | No-keep cycles before declaring the region mined out. |
| `editAllowlist` | *(whole repo)* | **The blast-radius control.** Glob-confine edits to a subtree. Also focuses discovery *and* the gate's suite on that region — the single most useful setting on a large repo. |
| `directCommit` | off | Autocommit instead of draft PRs (§6). |
| `proposerWide` / `proposerDeep` | 1 / 1 | Candidates authored per cycle. Each is a real agent call. |
| `scopeDiffBase` | unset | Restrict attention to what a branch changed. |
| `canaryAdvisory` | off | A failed canary halts a perf run. On downgrades it to a warning — accepting perf numbers from an unproven ruler. |
| `autoPublish` | off | Mark a fully green draft ready for review (§6). |
| `watcherAutoStart` | off | Let the app start watchers for filed PRs whose checks went red (§8). |
| `watcherAcceptEgressRisk` | off | Acknowledge a watcher's residual network-egress risk; no watcher runs without it (§8). |
| `acceptUnsandboxedAgentRisk` | off | The explicit risk decision for unattended assignments outside a `strict` sandbox (§1). |
| `candidateAdmissionCommand` | unset | Ask your own evidence checker before any candidate is kept (below). |

The UI sets the repository, branch and a few run controls; most keys in this table are
set through `PUT /api/apps/auto-improvement/config`. Some keys are deliberately **not**
settable through the config API — `clone` and
`target_url` decide which repository the agent is turned loose on, so they move only
through Connect. Rejected keys are echoed back rather than silently dropped.

### Your own check before a keep

`candidateAdmissionCommand` is not settable through the config API; write it into the
app's `config.json` as an argv list whose first element is an absolute path, for example
`["/opt/checks/admit", "--strict"]`. A value of any other shape stops the run from
starting, and so does any value on Windows, where the checker is not supported. When it
is set, both tracks ask the checker before a candidate is committed:

- The checker gets one JSON object on stdin: a fresh `request_id`, `base_sha`, `branch`,
  `candidate_id`, `patch_sha256`, `profile_id`, `track`, `metric` and `direction`.
- It admits the candidate only by exiting 0 and printing a JSON object (64 KiB at most)
  whose `request_sha256` is the SHA-256 of the exact request bytes it read and whose
  `status` is `"admitted"`. Other keys are ignored.
- Anything else refuses the keep: another status, a wrong or missing digest, a non-zero
  exit, no answer within 60 seconds, or a clone that is not clean. The checker vouches for
  the candidate's diff alone, so the clone must have no uncommitted changes before the
  check and the same `HEAD`, branch and files after it, whatever the checker answered. The
  candidate is recorded as `failed_verify` and is not committed; the log names the reason.
- A check that left unsafe git settings in the clone stops the run, and the clone is set
  aside and not reused. A check that changed the clone otherwise has the branch and tracked
  files put back (if that fails, the run stops and the clone is quarantined). An untracked
  file in the clone, whoever left
  it, refuses every later keep, in this run and the next, until you remove it; `git status`
  in the clone shows it.

The checker runs in the same `strict` sandbox as the target repository's tests, from its
own directory, with credential directories, credential environment variables and
`~/.kiro/crew` hidden. It runs in its own process group, and when the check ends, by an
answer or at the 60-second limit, that whole group is stopped before the clone is
checked: a process the checker left running is stopped with it unless it left the
group. Install it outside `~/.kiro/crew`, and give it evidence it can read without
credentials. It can only add a refusal: every built-in gate still runs.

---

## 8. Troubleshooting

**"the clone's push is not disabled — re-run repository setup."** The safety invariant
failed. Reconnect the repository.

**The run refuses to start with an authentication error.** The up-front CLI check failed
for the host your repository lives on. GitHub repositories need an authenticated `gh`
(`gh auth login`); GitLab repositories need an authenticated `glab` (`glab auth login`,
or `glab auth login --hostname <host>` for a self-hosted instance).

**Every candidate fails `failed_gate: test_invalid`.** Its reproducing test would not
collect. Most often the test depends on something only the *fix* introduces (a new import,
for example), so on your unmodified code it errors instead of failing cleanly — which
cannot prove the bug is real.

**Every candidate fails `failed_verify: suite is NOT green but reported no identifiable
failing test.`** The suite did not finish — usually a timeout on a very large repo. Narrow
`editAllowlist`.

**Nothing is ever kept, and findings sit at `seen`.** The run is ending before it can
attempt them. Raise `maxHours`; `maxCycles` is already generous.

**Discovery returns nothing repeatedly.** The region may genuinely be clean — the app
deduplicates by fingerprint, so a subtree it has already worked gets quieter over time.
Point `editAllowlist` somewhere new.

**A PR's or MR's CI goes red after the run finished.** Re-driving it is opt-in. Automatic
promotion of a watcher for a filed PR or MR whose checks went red needs
`watcherAutoStart: true` (default off), and no watcher runner is built at all until
`watcherAcceptEgressRisk: true` (default off) acknowledges its network-egress risk — a
manually started watcher needs that consent too. Once enabled, watchers are bounded by a
concurrency cap; over-cap findings are deferred, never dropped.

---

## 9. What it will not do

Stated plainly, because these are guarantees:

* Never pushes to a protected branch.
* Never merges, marks a PR or MR ready (unless you enable `autoPublish`), or enables
  auto-merge or merge-when-pipeline-succeeds.
* Never edits your tests to make a metric look better — the tests are the measuring
  instrument, and a candidate that deletes tests is rejected by name.
* Never reports an estimate as a measurement.
* Never keeps a fix on the agent's word. Every accepted change passed a deterministic
  gate, and a perf win is independently reproduced before a PR or MR is drafted.

---

## See also

* [`../../../../../../docs/system-specs/modules/auto-improvement.md`](../../../../../../docs/system-specs/modules/auto-improvement.md)
  — how it works internally (routes, storage, safety controls) and how it is verified.
