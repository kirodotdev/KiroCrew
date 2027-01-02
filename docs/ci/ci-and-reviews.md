# CI and the review gates

What runs on a pull request, what each gate is for, and how they fold into one
verdict. The source of truth is `.github/workflows/`; this doc explains the
shape and the rationale.

The `kirocrew-prepare-pr` skill
(`src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/SKILL.md`) is the agent
side of this: it drives a working tree to review-ready by working with these
gates. Its phase flow, exit-code contract and PR-description contract live in
that skill, not here. Its portability design is
[../request-for-change/rfc-prepare-pr-portability.md](../request-for-change/rfc-prepare-pr-portability.md). The human release process
is [CONTRIBUTING.md](../../CONTRIBUTING.md).

### Agent repair routing

For Kiro Crew PR CI AI comments, agents MUST load and execute
[kirocrew-prepare-pr's Review repair routing](../../src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/SKILL.md#review-repair-routing).
That section is the one canonical contract, and its table is the only place the
repair-family preference order is written; this doc does not restate it, and
`test/test_review_repair_routing_skill.py` pins that table on purpose because it
records a requested execution policy. The reason for the policy lives in
kirocrew-prepare-pr's `references/rationale.md`.

The boundaries that matter here: the preferences are prose, not CI models, config
defaults or profile fields; the delegate implements, tests and self-reviews the
minimal fix, and the parent verifies, consolidates and publishes only with user
authorization; a missing model-pinned delegation facility is a blocker, never a
parent self-fix presented as delegation; a catalogue entry or accepted pin is not
proof of service, so an unverified served model is reported as such. The CI
workflows and the base-ref profile's read-only local reviewer semantics stay
unchanged. Worktree-dev and babysit point to this contract; general monitoring
does not depend on the Kiro Crew repository or on kirocrew-prepare-pr being installed.

### Runner and service failures are not code failures

A job that fails in `Set up job` with `Failed to resolve action download info.`
and `The HTTP request timed out after ...` never ran a step of this repository:
GitHub could not hand the runner its actions. Treat it as a service outage, not
as a verdict on the change: rerun the failed jobs once, after the GitHub status
page shows Actions healthy, and change no code. A second identical failure at
the same SHA is still the outage, so wait instead of rerunning in a loop. Any
other `Set up job` failure is read from its annotations before anything is
rerun.

## Shape

CI is a **fan-out of independent workflows that one aggregator folds into a single
verdict**, with two ordering edges inside it: the cheap blocking
gates run in their own workflow, and both the expensive matrix and the fork
reviewers wait for its verdict rather than racing it; then the two lint jobs
run before the heavy jobs start (see [Lint first](#lint-first)). A third edge
is off unless a repository variable turns it on: the heavy jobs do not start on
a head a blocking line reviewer has already BLOCKed (see
[AI review hold](#ai-review-hold)).

```
pull_request
  |-- fast-gate.yml     "Fast Gate"    the cheap blocking gates
  |     |
  |     |-- ci.yml's `await-fast-gate` job releases the lint jobs, then
  |     |     `lint-gate` (both lint jobs green) releases the heavy jobs
  |     '-- the fork-*-review.yml lanes trigger on its completion
  |
  |-- internal-content-scan-gate.yml
  |                     "Internal Content Scan"  added-line external marker scan, blocking
  |
  |-- ci.yml            "CI"           lint, sharded tests, coverage gate, e2e
  |-- build.yml         "Build"        wheel + desktop/installer artifacts build
  |-- code-review.yml   "Code Review"  grep rules, woke, Semgrep
  |-- pr-hygiene.yml    "PR Hygiene"   title, description sections
  |-- issue-gate.yml    "Issue Gate"   PR names a sized issue, blocking once enabled (paused)
  |-- pr-policy.yml     "PR Policy"    read-only policies as steps of one job, one check row:
  |                                      PR Size: file count and hours open; owner approval at 250 files (shadow)
  |                                      PR Scope: breadth across areas, advisory
  |                                      Cross-Platform Portability: added-line POSIX-only scan, blocking
  |                                      Spec Touch: code changed but not its owning spec, advisory
  |                                      Screenshot Evidence: image in the body for a UI diff, blocking,
  |                                        and the one policy PR Readiness holds on
  |-- dependency-review.yml            license allowlist (its own job: it needs a write token)
  |-- docker-smoke.yml                 container contract (paths-filtered)
  |-- crew-image-build.yml             crew image recipes build (paths-filtered)
  |-- helm-chart-ci.yml                Helm chart kind install (paths-filtered)
  |-- python-next.yml   "Python 3.14 (advisory)"  install/compile/import sweep; suite on a label
  |-- claude-review.yml "Opus 5.5 Review"     line-level, code-only, blocking
  |-- codex-review.yml  "GPT 6.2 Review"    line-level + PR intent, blocking
  |-- design-review.yml "Design Review"     design shape
  |-- ux-review.yml     "UX Review"         rendered experience
  |-- first-principles-review.yml
  |                     "First Principles Review"  why it exists
  |-- security-scope-review.yml
  |                     "Security Scope Review"  which legit ops a tightening refuses, blocking
  |-- sensitive-change-review.yml
  |                     "Sensitive Change Review"  reasoned review record on sensitive paths, blocking
  |                                      (on pull_request_target, so it runs the default branch's copy)
  |-- codeql.yml        "CodeQL"  Analyze (<language>); replaces GitHub default setup
  |
  '-> pr-readiness.yml  "PR Readiness"  one commit status + one readiness: label
```

Three structural facts explain most of the rest:

- **The cheap gates decide whether the expensive ones get to run.** The
  gates in `Fast Gate` are cheap, mostly runner acquisition and checkout, and
  finish in under a minute because they run in parallel; a CI run costs hundreds
  of job-minutes, most of them in the `backend-test` shards. A gate in the same
  workflow as the matrix would start alongside it, so a gate that goes red in
  seconds would still let the whole matrix run to completion. The gates are
  therefore a separate workflow with the same triggers, and `ci.yml`'s
  `await-fast-gate` job — which every heavy job needs — is the edge that makes a
  red gate SKIP the matrix instead of racing it. A `needs:` edge cannot cross a workflow file, which is why
  that barrier is a job that reads the other workflow's run rather than a
  dependency GitHub resolves for us.
- **The real merge gate is human approval plus, once the ruleset enables it,
  the merge queue.** `PR Readiness` is the one required status: on a pull
  request head it aggregates every lane, and on a merge group it is the queue's
  own check (next bullet). Individual red
  checks are strong signals a human can weigh. Whether the queue is required
  is the owner's call, and today main does not require it. That is a ruleset
  setting no PR diff shows, so the scheduled `merge-queue-ruleset.yml` reads
  main's live rules and the `MERGE_QUEUE_ENABLED` variable every 6 hours
  (`scripts/check_merge_queue_ruleset.py`). No `merge_queue` rule with the
  variable not `true` is a clean pass that prints "merge queue not enabled".
  It goes red only on a misconfiguration: an enabled queue with no
  `required_status_checks` rule, or the variable `true` while the ruleset has
  no `merge_queue` rule. `scheduled-failure-watch.yml` turns that red into one
  issue.
- **Merge queue:** the queue is off on main today, by the owner's decision,
  and the push-to-main path runs the full matrix. Before an admin enables it
  while the `kirocrew-runners` group is near its cap, restore the literal
  hosted tail on `_CANONICAL_DISPATCH_MERGE_GROUP_EXPR` and on
  `main-ratchet-audit.yml` together (**Larger runners for the review lanes and
  CodeQL** below). What follows is what happens once an admin enables it.
  Every test workflow runs on `merge_group`, the tree
  that actually lands: `ci.yml`, `fast-gate.yml` and `build.yml` on the fleet with
  the diff-scoped gates diffing against the group's `merge_group.base_sha`,
  `main-ratchet-audit.yml` on the fleet judging the whole integrated tree,
  `client-py.yml` on the fleet, and `internal-content-scan-gate.yml`, which already
  did. `merge-queue-readiness.yml` -- a `merge_group`-only workflow whose
  single job is named `PR Readiness`, the ruleset's required check -- waits for
  those six runs on the group's commit and passes only when all six did, within
  a 220-minute budget covering `ci.yml`'s 210-minute longest chain of job caps
  (`backend-lint` and `lint-gate` come before the shards, and on the hosted
  fallback `backend-test` counts twice: `max-parallel: 4` runs its 8 shards in
  two rounds at the off-CodeBuild 70-minute cap; on CodeBuild, including
  admitted `merge_group` runs, all 8 shards start in one round at 60 -- the
  budget is sized for the hosted worst case, and the cap of 4 exists to protect
  the shared hosted pool) plus pickup
  slack. The first verdict is final: a run that concludes without
  success fails the check on the tick that reads it, with no rerun and no wait
  for the lanes still running, and the job holds only `actions: read`,
  `checks: read` and `contents: read`. A rerun
  inside the queue would hold every group queued behind this one for the
  rerun's whole duration -- a CI rerun is ~40 minutes -- and two of them push a
  failing group's ejection past the point where main has moved and every group
  is rebuilt, so the failing group is never ejected and the green groups behind
  it never land. A flaky shard therefore costs the pull request a re-queue, and
  the groups behind it one rebuild; a group that fails costs them nothing. A
  failed API call is retried until the budget runs out; only a run still absent
  after the five-minute appear window, or one that concluded without success,
  fails the check. Each tick reads ONE runs listing for the
  commit, not one per workflow (an empty one is also read through the
  commit's check-runs and each run they name, ~8 calls, as *An empty runs
  listing is not "no runs"* below describes), every 60 s while a run may still
  be appearing and every 180 s once all six are seen: the installation token is shared by
  every workflow, and 40 queued groups then cost ~800 calls an hour instead of
  ~4,800. A rate-limited call sleeps until the limit's reset (read from
  `gh api rate_limit`, which does not count against it) plus jitter, within
  the budget. It is a separate
  file because a same-named job inside `ci.yml` behind an `if:` would still
  create a `skipped` check run on every PR head, and a skipped required check
  counts as satisfied. The AI review lanes do not run on a merge group: the
  queue re-tests the PR's already-reviewed diff on the tree it lands on, it
  does not re-review it. The two macOS legs (ci.yml's boot matrix, build.yml's
  desktop build) are the one thing a merge group does not run: a hosted mac
  runner has waited hours at this merge rate, and that wait inside the queue
  would hold every group behind it. The push-to-main path is governed by the
  repository variable `MERGE_QUEUE_ENABLED` together with the push's actor. A
  **queue-landed** push -- the variable set to `true` (which the admin does in
  the same operation as enabling the queue in the ruleset) AND `github.actor`
  `github-merge-queue[bot]` -- **runs the macOS legs and little else**:
  `ci.yml` skips `changes` and `await-fast-gate` (and with them every heavy
  job) and boots the gateway on macos-15 alone; `build.yml` skips the wheel and
  the Windows installer and, after its seconds-long matrix resolver, builds and
  smoke-installs the macOS desktop package alone, per commit and never evicted,
  because the merge group proved everything else on that exact tree. Every
  other push to main runs the full matrix in `ci.yml` and `build.yml`: with the
  variable unset, and with it set when the queue did not land the commit (a
  direct push, or a merge made while the ruleset has the queue off), because no
  merge group proved that tree. Three small workflows run on every push to main
  whatever the variable says -- `main-ratchet-audit.yml`'s gates,
  `internal-content-scan-gate.yml` and `merged-readiness-audit.yml`. Unsetting
  the variable together with unticking the queue restores the full push
  matrix. `fast-gate.yml` and the per-commit concurrency group follow the same
  rule: on a queue-landed push, `fast-gate.yml`'s push run exists but every job
  skips (the merge group established those gates for the tree, and `ci.yml`'s
  barrier skips on that path too), and all three workflows key their push
  group on the commit SHA so the one macOS leg per landed commit is never
  evicted by the next merge. On every other push, `fast-gate.yml` runs every
  gate on the push and `ci.yml`'s barrier consumes that run, and the push keeps
  today's per-ref group -- one running plus one pending, later pushes evict
  the pending one -- so nothing on main changes until the admin sets the
  variable. Enabling the queue is a
  ruleset change (`protected-branches`, "Require merge queue"), not a workflow
  change, with `max_entries_to_build` 40, `max_entries_to_merge` 1 (one PR per
  main commit) and a status-check timeout of 240 minutes (the 180-minute poll
  plus a slow hosted pickup). The poll never reruns a lane, for the reason
  given above: a rerun holds every group queued behind the failing one, and a
  build depth beyond ~40 does not shorten the queue.
- **A red macOS leg on main pages the PR's author.** Those two legs are the
  only test runs no merge group proves, and GitHub's own failure e-mail goes
  to the push actor, which for a queued merge is the queue.
  `main-macos-failure-watch.yml` runs on `workflow_run: completed` of `CI`
  and `Build`; for a push to `main` that ended `failure` or `timed_out` with a
  job on a `macos-*` runner red, it reads the squash commit's trailing `(#N)`,
  comments on PR #N tagging its author with the failed job names and the run
  URL, and opens (or bumps, at most once per 6 hours) one fixed-title
  `<workflow> macOS leg is failing on main` issue under the
  `main-macos-failure` label, assigned to that author. It pages once per red
  streak: before tagging anyone it reads the earlier push runs of the same
  workflow on `main`, and if the newest one whose macOS jobs reached a
  verdict was already red, the PR gets an untagged note instead and its
  author is not assigned. Later authors are never added to an open tracking
  issue; a green macOS leg on `main` ends the streak. A cancelled push run is
  not a red (the per-ref group evicts pending runs by design), and a red that
  names no macOS job writes nothing, since the PR and the merge group already
  ran every other leg. A re-run of a run already red on macOS comments on
  nothing. Issue dedupe follows the scheduled watcher (below), without its
  close window. It holds `actions: read`, `issues: write` and
  `pull-requests: read`, never checks out code, and
  `test/test_main_macos_failure_watch.py` pins the names, the gate and the
  paging with `gh` stubbed.
- **A red test on any leg of main opens one `Main is red:` issue.** With the
  merge queue off, the push run of `CI` runs the whole matrix and a red Linux or
  Windows shard there reaches nobody. `main-red-watch.yml` runs on
  `workflow_run: completed` of `CI`; for a push to `main` that ended `failure` or
  `timed_out`, it reads the check-run annotations of each failed job (first 20,
  one read per job) and takes the node ids and message prefixes (first 80
  characters) of the failing tests the rootdir `conftest.py` annotated there
  (`.github/scripts/main_red_nodeids.py`). Annotations, not the log: the Actions
  token's read of a job log fails in this repository, which left every red main
  run unfiled, so the log is read only for a job whose annotations cannot be
  read or, on a backend test job, name no test. A failed read says why in a
  notice and in the job summary; a read the API rate limit refused is named as
  that, with the reset time, and ends the reading. Every `gh` call of the step
  goes through `.github/actions/gh-rate-limit` (below) with a 20-minute budget,
  so a refused label call, issue lookup or job read waits for the reset and is
  retried; a reset past the budget fails the call, and the run ends red having
  written nothing or files what it had read. Nothing marks such a run. Every
  red run that names a test reads the run list and replays the red verdict runs
  directly before it that no issue's record holds (the open issue's, or with
  none open the newest among the closed watcher issues, read from the labelled
  list and from the 200 newest closed issues of any label, since an issue
  closed while main was red leaves no green run), back to the first green run,
  the last run a record holds, or 5 runs
  (`.github/scripts/main_red_previous.py`, one job list and one annotation read
  per failed job for each), under the same rules as a live run, so the issue
  names the first red commit and the whole streak even when a watcher run was
  lost to the rate limit or dropped from the queue. The replay opens no issue:
  with none open, the run opens one only by the two rules below. A replay that
  cannot read a run or the closed issues counts none. The annotations name at most 10
  failing tests per job. With no issue open it files one only when a test is red
  in two failed jobs of the run (the Linux and the Windows shard that both carry
  it), so a test that fails once on one leg, which is as often a flake as a
  break, opens nothing; that run ends with a warning naming the tests it saw red
  in one job. A run that is red in one job only still opens the issue when the
  previous push run of `CI` on `main` that reached a verdict was red on the same
  test file (`.github/scripts/main_red_previous.py`): a break that shows on one
  operating system or one shard is red in one job of every run. That look back
  stores nothing; it reads the run list, the previous run's jobs and the
  annotations of its failed jobs, only on such a run, and a read that fails
  opens nothing. An open issue is updated by every red run that names a test.
  A job that names no test and breaks on its own (`Backend Lint & Type Check`,
  `Bundle Size Gate`, `Frontend Lint & Type Check`, `RED_JOBS` in
  `.github/scripts/main_red_previous.py`; a matrix leg counts as its job) is
  filed as a job issue, `ci: Main is red: <job>`: with no issue open, a run
  where the test rules open nothing opens one when such a job is red in it and
  in the previous verdict run (one more read, that run's job list), its record
  starting at that run; a later run that names no test and is red on such a job
  updates it while its record holds no test id; it closes on a green push run
  that passed its job and every job its record holds, reduced or not, and needs
  the full-backend proof below only when its record holds a test id. While a
  job issue is open the other `main-red` workflows treat it as any open
  watcher issue; the limits are in the watcher's header. It
  opens or updates one issue,
  `ci: Main is red: <first node id>`, in the shape of the CI failure issue form
  (`.github/ISSUE_TEMPLATE/ci_failure.yml`: its `ci: ` title prefix, its `bug`
  and `area: ci` labels, created when the repository lacks one and left off
  rather than lose the issue, one section per form field in the form's order, and
  `_No response_` where the run knows nothing), under the `main-red` label (found by title
  prefix if the label cannot be created), holding that set, the first-red SHA and
  the streak. A run that names no node id and has no such job red (a Fast Gate
  barrier timeout, a Coverage Gate failure) writes nothing and says so in a warning with what it read, a run none of whose failed jobs could be read
  fails the watcher, and a cancelled run never reaches the job. A cancelled push
  run on `main` is a pending one that a later push replaced before its tests
  started; the running one is never cancelled, so `main` gets a test verdict
  from each run that finishes, about one every 50 minutes, and the issue opens
  with the first of those that is red on a test. The
  body's `Fix in progress:` line is rewritten on every main run from the open pull
  requests whose body declares the issue (`Fixes #<issue>`, read with the same
  reference grammar as the Issue Gate; a comment that only cites the issue does
  not count), so a second author sees that a fix
  exists and can put `Fixes #<issue>` in their own. A later push run, or a
  successful re-run of the last red one, comments and closes a test issue only if
  it ran the full backend suite (the `Backend Tests` shards' coverage upload ran,
  which `ci.yml` skips on a frontend-only or leaf-only scope). It is warn only: it
  writes an issue, comments on no pull request, assigns and mentions no one but
  the author of such a fix. It holds `actions: read`,
  `checks: read`, `contents: read` and `issues: write`.
  `test/test_main_red_watch.py` pins the name, the gate and the log parsing, and
  runs the step with `gh` stubbed; `test/test_main_red_annotations.py` pins the
  annotation parsing against rows the API returned for red shards on `main`, and
  `test/test_main_red_issue_form.py` fails when the form and the issue differ.
- **A failed pull request run names the tests that are red on main.** While a
  `Main is red:` issue is open, `main-red-pr-notice.yml` reads the failed jobs of
  a same-repository pull request's `CI` run (target `main`), from their
  annotations as the watcher does. If one of its
  failing test ids is also in the issue's set, it writes one comment, found by a
  hidden marker and edited in place, listing which failures are the same as main
  and which are the author's. A failure counts as the same only when the message
  start (80 characters) matches, the pull request does not change that test file
  and its base contains the main commit of the issue's last red run; anything it
  cannot show is the
  author's, and a failing check that names no test is always the author's. It is
  a comment: no status, label, assignee or mention, `continue-on-error`, and the
  same four permissions as `main-red-watch.yml`. It reads only an issue the
  Actions token filed and only that issue's checked state record; the fix line is
  rebuilt from the issue timeline, not copied from the editable body.
  `test/test_main_red_pr_notice.py` runs the step with `gh` stubbed.
- **Three pull requests that fail one test the same way open a `Main may be red:`
  issue.** The `Main is red:` issue comes only after a push run on `main` ends,
  about an hour after the commit that broke it. When a same-repository pull
  request's `CI` run (target `main`) ends `failure` and names a failing test,
  `main-red-suspect.yml` reads the newest failed runs of other pull requests and,
  when the same node id fails with the same message start (80 characters) on 3
  pull requests, whether or not the run that started it is one of them, files one
  `ci: Main may be red: <node id>` issue under the `main-red-suspected` label
  (`.github/scripts/main_red_suspect.py`). The 3 must have different authors and
  runs started by different accounts, each failing on its current head, none
  changing the test's file (an unreadable or cut list counts as changing it),
  with a plain `test/...py::name` or `src/...py::name` id; a fork's pull request
  is never counted. Every set of 3 among the runs read is tried, so the order
  of the run list decides nothing. The issue lists the tests, the 3 pull
  requests and the one of their bases that the other two contain. It is a notice and never a skip:
  `scripts/ci_main_red_skip.py` and `main-red-pr-notice.yml` read only the issue
  the watcher's `pick_issue` returns, and a suspected issue has another title
  prefix, another record marker and another label, so only a red push run on
  `main` can deselect a test. A push run on `main` closes the suspected issue:
  a red one once the `Main is red:` issue names the test (that issue tracks it),
  a green one that ran the full backend suite and contains the recorded base
  (main was green), and a test closed that way is not suspected again for 24
  hours, so a flaky test does not file one issue per flake. At most 3 are open
  at once and a test is in one of them only. It reads nothing more while a `Main is red:` issue is open, reads at
  most the newest 10 other failed pull request runs of the last 3 hours, reads
  no other run when fewer than 1,500 API requests are left for the token, and
  cannot fail a job. A pull request that fails a suspected test is told so in
  one comment per suspected issue: the 3 the issue names when it is filed, and
  any other once its failed run is among the newest 10 a later run reads (so a
  queued run that a newer one replaced is still told), when that run is on its current head, fails
  the test with the same message start, the pull request does not change the
  test's file and its base contains the issue's recorded base. The comment is a
  hint that the same test fails on other pull requests, with the issue link, and
  says the pull request's own change may still be the cause; it is never edited,
  changes no check, label or assignee, and a fork's pull request never gets one. It holds `actions: read`,
  `checks: read`, `contents: read`, `pull-requests: read` and `issues: write`.
  `test/test_main_red_suspect.py` and `test/test_main_red_suspect_notice.py` pin
  each rule with `gh` faked (`test/main_red_suspect_fake.py`).
- **A pull request does not run the tests that are red on main.** The `changes`
  job of `ci.yml` reads the open `Main is red:` issue once per run
  (`scripts/ci_main_red_skip.py decide`), and every `Backend Tests` shard, Linux
  and Windows, loads the same file as a pytest plugin that deselects exactly the
  node ids in the issue's state record and lists them, with the issue link, in
  the shard's job summary. Only an open issue with the `main-red` label and the
  GitHub Actions bot as author counts. A node id that is not a plain
  `test/...py::name` or `src/...py::name` id, or that sits in a test file the
  pull request changes, still runs. More than 50 ids deselects nothing. A push,
  merge group or `release/**` run, a `main-red-fix` or `ci-full-run` label, a
  pull request body that names the issue (`#N` or its URL), and any failure to
  read or parse the issue all run every test. The read uses the job's token,
  which draws on the rate limit every workflow in the repository shares. When
  the API refuses it for a rate limit (`Retry-After`, `X-RateLimit-Remaining: 0`,
  a 429, or a body that says so), the step reads once without the token, which
  costs no wait, and only then sleeps for the reset, for at most 300 s in total
  and not at all when the reset is further away than that. A 403 that names no
  rate limit is a permission error and is not retried. The `Main-red skip:` line
  of the step says which of these happened. `test/test_ci_main_red_skip.py`
  pins each case. So that `Coverage Gate` still reads what those tests cover,
  shard 1 of a full-suite run on the CodeBuild fleet runs them once more after
  its own tests, serially, with the same coverage targets and at most 5
  minutes, outcome ignored (`scripts/ci_main_red_skip.py measure`). What they
  cover is added only when that pytest run exits 0, since a failing test can
  reach lines a passing one does not; a failure, a timeout or an id that no
  longer exists adds nothing, and a file only they reach then reads as low as
  before. A run off the fleet has no budget for the pass and skips it.
- **A shard can retry its few failed tests once, and records each flaky pass.**
  `scripts/ci_shard_retry.py` is a pytest plugin (`-p scripts.ci_shard_retry`)
  that the Linux and Windows backend shards load (`backend-test` and
  `backend-test-windows` in `ci.yml`) in the full-suite run, the reduced run and
  the leaf run's corpus gates. The leaf run's changed-files loop does not load
  it: on a test-only pull request that loop, run on every shard, is the flake
  check for the changed tests, and a retry would turn a test that fails on some
  shards green. The macOS shards do not load it. A Linux full-suite run measures
  the coverage Coverage Gate judges, and its retry adds what the retried tests
  cover to that data (below). What a retried test's failed first try reached
  stays in it too, so Coverage Gate can count a line only that try reached,
  which `ci_main_red_skip.py measure` refuses for its own pass; leaving it out
  needs a per-test coverage context. It does nothing unless
  `CI_SHARD_RETRY=1` and `CI_SHARD_RETRY_EVENT=pull_request`, so main keeps
  every flaky red. When 1 to 5
  tests failed in setup, call or teardown, one fresh serial pytest pass with the
  session's own arguments runs only those tests; the job turns green only if all
  of them pass. More than 5 failures, a crashed worker, a collection error, a
  session stopped by `-x` / `--maxfail`, or a failure a plugin counted beside the
  tests (a `--cov-fail-under` miss) retries nothing. Nor does a session in which
  a failed test is the pull request's own: its file is among the paths the pull
  request changed (a renamed file under either name), or a `conftest.py` in its
  folder or a folder above it is, or any Python file under `test/` that is not a
  test module is (a shared helper or fixture; imports are not traced). A pull
  request's own test must pass without a retry. The job lists the changed paths
  before the tests (`git diff --no-renames --name-only HEAD^1 HEAD` on the
  merge commit, after a marker line; a deleted path is listed, so a deleted or
  moved `conftest.py` still counts) and names the list in
  `CI_SHARD_RETRY_CHANGED_FILES`; with no list, or one without the marker,
  nothing is retried. A change to product code that makes an unchanged test
  flaky is not caught by this rule: that test is retried, and the record, the
  tests' step log and, on Windows, the job summary are its trace.
  Report-writing options
  (`--junitxml`, `--report-log`, `--cov*`, `--json-report*`) are dropped from the
  retry so the first session's reports stay whole. A session that measured
  coverage gives the retry its coverage sources and settings by a separate
  input, rebuilt from its parsed options: the retry adds what the retried tests
  cover to the session's coverage data (`--cov-append`) and writes no report.
  It runs with `--dist=no` when the session had a distribution mode, so
  pytest-cov records test contexts as it does in the session's workers.
  Each retried test is one JSON
  line (`nodeid`, `first_failure`, `outcome`, `shard`, `head_sha`;
  `scripts/ci_shard_retry_record.py` writes and reads it) in
  `CI_SHARD_RETRY_RECORD`, default `ci-shard-retry.jsonl` under `$RUNNER_TEMP`;
  `outcome` is `passed` for a test that passed only on retry and `failed` for one
  that did not pass it, and `CI_SHARD_RETRY_SHARD` and `CI_SHARD_RETRY_HEAD_SHA`
  fill the last two. `python scripts/ci_shard_retry.py summary` writes both
  counts and one job summary line per retried test. Each Windows shard runs
  that command; a Linux shard does not, since only the runner identity can write
  the job summary and none of its steps there runs a workspace file after the
  tests. Each Linux and Windows shard uploads its record as the artifact
  `linux-shard-retry-<group>` or `windows-shard-retry-<group>`, both from a red
  shard too; the nightly miss ledger counts those records
  across pull requests (below). Removing the `CI_SHARD_RETRY: "1"` line from the
  step turns the retry off. `test/test_ci_shard_retry.py` pins each case of the
  plugin and `test/test_ci_windows_shard_retry.py` the wiring on both.
- **Do not merge a feature PR past a non-green `PR Readiness`.** The ruleset's
  bypass actors can, and a `pending` readiness is not a judgement about a red
  lane: it skips lanes that have not reported yet. #11947 merged 14 s after its
  last push and #15150 39 min into a run whose Windows shard 2 then failed;
  both turned main red (#12091 reverted the first, #15633 repaired the
  second), and #11594 merged over a failing readiness and left main's Coverage
  Gate red for every open PR. A revert or fix-forward of a red main is the one
  exception, and its title should say so. `merged-readiness-audit.yml` runs
  `scripts/audit_bypass_merge.py --commit <sha> --annotate` on every push to
  main: it reads the merged PR head's readiness as of the merge and puts a
  warning naming the PR on that run, never a red. `--pr <n>` answers the same
  question for any merged PR, exiting 1 on a bypass.
- **A fork PR is aggregated like any other and can reach a passing readiness
  state**; CodeQL is the one lane it cannot run. A fork PR into a non-default
  base is the exception: it is held for a maintainer. See [Fork PRs](#fork-prs).

Out-of-band lanes that never gate a PR:

- **Release and publish**, tag- or schedule-triggered: `release.yml`,
  `nightly.yml`, the reusable `build-wheel.yml` / `build-desktop.yml` /
  `build-windows.yml`, `sign-and-notarize.yml`, `publish-cli.yml`,
  `publish-linux.yml`, `publish-windows.yml`, `publish-docker.yml`,
  `publish-installer.yml`, `publish-helm.yml`, `publish-crew-sdk-ts.yml`,
  `publish-crew-ui-ts.yml`, `publish-client-py.yml`, `publish-crew-sdk-rs.yml`,
  `pages.yml` (the marketing site in `site/`, path-scoped so it never runs for
  backend or dashboard changes).
- **Verification that is too slow or too expensive for a PR:** `ota-test.yml`
  builds two real app bundles and performs an actual update swap, because the
  Electron unit suite stops at the `autoUpdater` handoff and never proves a real
  bundle is replaced on disk and relaunches. `verify-cli-publish.yml`
  (`workflow_dispatch` only) builds the pure and platform wheels the way the
  nightly does and runs `publish-cli.yml` with `verify_only: true`: the platform
  wheel gate runs, the publish job is skipped, and no secret is passed.
- **The ratchet verdict `main` otherwise never gets:** `main-ratchet-audit.yml`
  re-runs only the cheap ratchet, ceiling and baseline gates (the file line cap
  among them, on the whole tree) on every push to `main` and on every merge group, where it is one of the runs the queue's
  required check waits on. Two things make a push to `main` unable to answer for them in `ci.yml`:
  GitHub keeps one *pending* run per concurrency group, so on a busy `main` each
  run is evicted before its slower lanes report and a commit's checks end up
  `cancelled` rather than `failure` — which is not a red X, so `main` looks green
  while drift accumulates; and the lint lanes are surface-gated, so a
  backend-only merge *skips* the eslint ceiling outright. This lane's group is
  keyed on the SHA so no push can supersede an earlier push's audit, it runs both
  surfaces unconditionally, and it reconciles one `ratchet-audit`-labeled tracking
  issue — opened on drift, commented on each further drifting push, closed on the
  next all-green one. Because per-SHA groups let audits for different commits
  finish out of order, only a run whose commit is still `main`'s head writes to
  that shared issue: a slow green audit would otherwise close the live drift
  record a newer push just opened. An unreadable head resolves toward keeping
  drift visible in both directions — still recorded on drift, still not closed on
  green. Every gate step runs on `!cancelled()` rather than the default
  `success()`, so one drifting ratchet does not skip the rest and reduce the
  verdict to whichever gate is listed first; and the set of gate scripts is
  pinned as a superset check by `TestGateParityWithCi` in
  `test/test_main_ratchet_audit.py`: every script gate in `ci.yml` and
  `fast-gate.yml` is either measured here or carries a recorded reason, because
  a gate *added* there and not mirrored here would never be measured on `main`
  at all. Two further details are
  load-bearing. It sets
  `RATCHET_SCOPE_WHOLE_TREE`, because the four diff-scoped gates
  (`scripts/ratchet_scope.py`) would otherwise resolve an EMPTY diff on a push to
  the branch they measure against and pass by judging nothing; and it *reads* the
  eslint ceiling out of `ci.yml` rather than transcribing it, because a second
  copy would keep granting the old budget after a burn-down and report green on a
  tree the PR gate reds. It deliberately does not touch `ci.yml`'s concurrency or
  add a second full run of its own: the merge queue is what runs the full suite
  on the integrated tree, and `test-durations.yml` already pays for a full suite
  on `main`.
  Contributor-facing half: [CONTRIBUTING.md](../../CONTRIBUTING.md).
- **Maintenance:** `ship-report.yml` (a scheduled Slack summary),
  `test-durations.yml` (re-measures `.test_durations`, which no sharding lane reads
  any more, and opens a PR with the update), `shard-pin-refresh.yml` (a weekly
  cron replans the Linux and the Windows shard pin and weights files from recent
  pull-request runs and opens a PR only when a platform's checked-in pins are
  past its bar; the rules are `scripts/ci_file_shard_pins_refresh.py`'s. When it
  does, the same pull request refreshes `scripts/local_gate_failures.txt`, the
  record of the tests that failed most lately, which the local gate runs early),
  `issue-triage.yml`
  (a model picks `type:` / `area:` / `platform:` labels from the repository's own
  live label set, because keyword rules mislabel often enough to be worse than no
  label), `issue-summary.yml` (a second, deliberately separate lane posts ONE
  comment per new issue: the report restated for a maintainer, the information
  still missing, and the recent issues most likely to be duplicates. Split from
  triage because publishing prose gives a prompt injection an audience that the
  label path does not have — so this lane, and only this lane, carries the
  markdown neutralizer and the candidate-pool intersection that stop an issue
  body from minting a `#N` reference or a mention. It gets no checkout on
  purpose; grounded, file-level investigation is Issue Radar's Investigate
  button, not a CI comment), `pr-merge-conflict-label.yml` and `fork-pr-label.yml`
  (both mirror a fact GitHub does not surface in the `/pulls` list onto a label), and
  `add-contributor.yml` (a daily cron, plus manual dispatch, adds each merged
  PR's author, the linked authors and co-authors of the commits that landed via
  a merged PR, AND the reporters of the issues those PRs closed to the README
  Contributors block via
  `scripts/update_contributors.py`; because the default branch is protected it
  opens a rolling PR rather than committing directly, like `test-durations.yml`.
  A login in `.github/contributors-optout.txt` is never added, which keeps the
  README's removal promise enforceable against the full-rebuild collector).
  Two independent paginated GraphQL sweeps drive it: one over
  `pullRequests(states: MERGED)`, reading each node's `author` and its
  `closingIssuesReferences` authors; and a separate commit-history sweep over
  the default branch, scoped to commits whose `associatedPullRequests` include a
  merged PR, reading each commit's `authors` (which resolves `Co-authored-by:`
  trailers to linked accounts). The commit sweep is kept separate rather than
  nested in the PR query because GraphQL cost scales with the product of nested
  connections, and it is scoped to merged-PR commits so it credits the same
  public-contribution boundary the author/reporter paths do — reaching an
  original author whose work was cherry-picked or co-authored into a maintainer's
  replacement PR. The reporter side is deliberately keyed on that closing link
  rather than on listing `/issues`: the connection is populated only when a PR
  declares it closes the issue, and only merged PRs are scanned, so an entry is
  evidence the report changed the product — which keeps duplicates, invalid
  reports and credit-farming issues out. It undercounts by design (a fix that
  omitted the closing keyword is invisible), and the remedy is the manual
  `--login` path, not loosening the rule. Dedup is two-layered: `sort -u` over
  the three-way union (someone can be a PR author, a merged-PR commit co-author
  and a reporter at once), then the script's own README scan. The same block also
  holds contributors whose contribution left neither trace — a review, a
  translation, a private security report — added with
  `scripts/update_contributors.py --login`. Those entries survive every later run
  because the collector only ever inserts and never rewrites an existing line;
  that preservation is what makes one shared list workable instead of a second
  table.

  Note that opening that rolling PR is best-effort. This repository leaves
  "Allow GitHub Actions to create and approve pull requests" off — one switch
  covers creating AND approving, and `main`'s merge gate is a required review — so
  `gh pr create` with `GITHUB_TOKEN` is refused with `GitHub Actions is not
  permitted to create or approve pull requests`. It only bites after the previous
  rolling PR merged and its branch was deleted; while the PR is open, pushing to
  the branch is enough. The push happens first either way, so a refusal is a
  handoff, not a loss: the job stays green and files/updates one issue titled
  "Add Contributor needs a human to open the contributors PR" carrying the compare
  link. `shard-pin-refresh.yml` does the same with its own issue, "Shard Pin
  Refresh needs a person to open its pull request": it pushes only when the pins
  are past its bar, so an unopened branch is drift nobody is told about. The
  other workflows here that open a PR (`test-durations.yml`,
  `memory-benchmark.yml`) carry the same guard in a lighter form: they emit a
  `::notice::` with the compare link and exit 0 rather than filing an issue,
  because their branches are regenerated on the next scheduled run and so do not
  need a durable tracker. Any create failure that is NOT that refusal still fails
  the job in all four.
  `test/test_workflow_pr_create_handoff.py` holds them in step and fails a new
  `gh pr create` step that skips the guard.
- **Deferred-finding follow-through:** `disposition-deferral-check.yml` runs on
  `issue_comment`, not on the pull request, and replies when an
  `accepted-and-deferred` disposition does not name an open, assigned, dated
  `deferred-finding` issue; it is advisory because a comment event cannot gate a
  PR. `deferred-findings-audit.yml` runs weekly and bumps every open
  `deferred-finding` issue past its due date.
- **Fixed-finding pin:** the same workflow's `validate-fixed-pin` job runs on a
  disposition that marks a BLOCKING finding `fixed in <sha>`. It runs
  `fixed_pin_check.py` (kirocrew-prepare-pr scripts) and replies "fixed but not
  pinned" when no test changed between the judged head and the fix names the
  flagged file's module or imports it. Whether that test drives the finding's
  exact case is left to whoever reads the reply; no review prompt gates on it.
  It reads tests from both the compare and the PR's file list, and when either
  list comes back at GitHub's cap (300 and 3,000 files) with a flagged file still
  unpinned, it exits 2, a read failure with no reply, not a finding.
  Both jobs hold `pull-requests: write` to post their reply, since `issues: write`
  alone gets a 403 on a pull request; `validate-deferral` adds `issues: read` for
  the follow-up issue.

### Scheduled workflows: failure surfacing

A red `schedule:` run notifies nobody on its own: no pull request carries its
check and no commit author gets the e-mail, so it stays invisible until someone
opens the Actions tab. `scheduled-failure-watch.yml` is the one messenger for
every scheduled workflow that does not already file its own failure issue. It
runs on `workflow_run: completed` of each listed workflow, only when that run was
a *scheduled* one (a manual dispatch has a human watching; a `workflow_call` run
is surfaced by its caller), or a dispatch a workflow made with `GITHUB_TOKEN`
(triggered by `github-actions[bot]`, as unattended as the schedule; the readiness
sweep starts its next run that way), that ended `failure` or `timed_out`, or `cancelled`
because a job reached its `timeout-minutes`. A job that reaches its limit ends
the job and the run `cancelled`, not `failure`, and a run cut off by its clock is
as invisible as a red one. `cancelled` is also what a by-design collapse reports:
`pr-merge-conflict-label.yml`, `nightly.yml` and `memory-benchmark.yml` cancel
their own in-flight scheduled run (`cancel-in-progress: true`), and filing on
those would make every merge to `main` during a sweep a false report. So a
cancelled run is filed only when one of its cancelled check-runs carries GitHub's
time-limit annotation (`The job has exceeded the maximum execution time of
10m0s`); any other cancel is logged in the watcher's run and files nothing. It
opens ONE issue per source workflow titled `<workflow name> scheduled run is failing`,
deduped by that fixed title compared for *equality* over the open issues
carrying its `scheduled-failure` label. The lookup reads the issues API by label
and never `--search`: the search index lags a create by minutes while two watched
workflows tick every 10 and 15, and title search is a phrase match that would let
a human-filed issue merely containing the phrase absorb the report. A repeat run
comments `Still failing (<conclusion>): <run url>`
on the open issue rather than filing a second -- at most once per 6 hours,
counting only its own bumps so a human triaging in the thread does not silence
the run links, since two watched lanes tick every 10 and 15 minutes and an
unthrottled bump would bury those links under ~144 comments a day. Closing the
issue resets the cycle on the same window: a red run within 6 hours of the close
is logged in the watcher's run, not filed, so a maintainer closing the issue
while a 10-minute lane is still red does not get a fresh issue every tick. It
holds `issues: write` and `checks: read` (to read a cancelled run's check-run
annotations) and nothing else, never checks out code, and runs at most
one watcher per source workflow at a time without ever killing the one in
progress (GitHub evicts an older *pending* run when a newer one queues, which
costs nothing: the newest completion still runs after the incumbent and finds
its issue).

The rule for a new `schedule:` workflow is one line: add its `name:` to the
watcher's `workflows:` list. Two workflows are deliberately NOT listed because
they already file their own issue on failure and watching them too would report
every red run twice: `adoption-pin-verify.yml` (one tracking issue with the
failing pin rows, closed by its next green run; see
[The adoption pins are re-measured in their own advisory lane](#the-adoption-pins-are-re-measured-in-their-own-advisory-lane))
and `gui-user-test.yml` (its nightly report issue; its `schedule:` is
paused today, so this applies when it is restored).
`test/test_scheduled_failure_watch.py` fails when a `schedule:` workflow is
neither listed nor self-reporting, when one is both, or
when a listed name matches no workflow -- a `workflow_run` trigger on a misspelt
name never fires and never says so.

### Scheduled workflows: a spent API rate limit

A scheduled job's token shares the installation rate limit with the rest of the
fleet, so one `gh` call made while it is spent fails the run, although the limit
resets within the hour. The same holds for an event-triggered check that fails
closed and is recomputed only by the PR's next event: Fork PR Description and
Sensitive Change Review install the wrapper too, from their default-branch
checkout. So does the main-red watcher, whose lost run leaves a red main
unrecorded until the next run of main ends. `.github/actions/gh-rate-limit` puts a `gh` wrapper on
PATH for the rest of the job: it retries only a call whose error names a rate
limit, at most twice, waiting for the earliest reported reset (60 s for a
secondary limit) inside one job-wide budget (`max-wait`, 20 minutes by default).
Every other result passes through unchanged. A scheduled job that calls `gh`
either installs it before its first call, with a job timeout that leaves room
for the budget, or is listed in `test/test_scheduled_gh_rate_limit.py` with the
reason a failed run costs nothing the next tick does not re-cover (frequent
sweeps, full re-derivations, and a job whose model step can write to the
runner's disk). That test fails for a new scheduled `gh` job that does neither.

A job whose API calls are made inside a third-party action cannot be wrapped:
the action calls from its own process. For those the same action installs
`gh-rate-limit-wait [floor]`. It reads the REST (`core`) bucket from
`/rate_limit` and, when fewer than `floor` requests remain, sleeps until the
reset out of the same job-wide `max-wait` budget. It prints `waited` or `ready`
and exits non-zero only when the reset is past the budget, with an `::error::`
that names the rate limit as CI infrastructure, not the code under test. It
retries nothing and reports nothing for the action it guards. A job runs it
before the action. Where the action can be run again in the same job, the job
runs it once more after a failed attempt: `waited` means the pool was spent and
has reset, `ready` means quota remained and the fixed pause applies. CodeQL and
the Dependency License Gate use it with a floor of 100 requests and a 30-minute
budget, and PR Readiness with a floor of 100 and a 15-minute budget:

- **CodeQL** (`codeql.yml`). Two requests fail this job on a spent pool, and
  each is handled where it is made.
  The first is the analysis key. Before any upload the action post-processes
  the results, and `getAnalysisKey` asks the API which workflow file the run
  belongs to (`GET actions/runs/<id>`, then the workflow). That happens inside
  `analyze` for every value of `upload:`, unless `init` already stored the
  answer -- and on a spent pool `init`'s requests fail without failing the
  step, so `analyze` asks, and fails right after `Adding fingerprints to SARIF
  file`. The key is `<workflow path>:<job id>` and never changes, so the job
  sets `CODEQL_ACTION_ANALYSIS_KEY` to `.github/workflows/codeql.yml:analyze`,
  the variable the action reads before it asks; `analyze` then makes no
  request it cannot do without. A wrong value would file the results under
  another configuration, so `test/test_gh_rate_limit_wait.py` holds it to the
  file's path and the job's id.
  `init` makes the same two requests for a different reason: it lints the
  workflow file it runs from, and a finding is only a warning in the log. The
  job sets `CODEQL_ACTION_SKIP_WORKFLOW_VALIDATION` to `true`, which `init`
  reads before it asks, so each job makes two requests fewer (six per run). The
  action's source describes the variable as for internal use, so
  `test/test_ci_codeql_workflow_lint.py` fails when the pinned action commit
  moves until the variable is read again in the new source. Nothing in the
  repository stands in for the lint, which warned of four things:
  `github/codeql-action` steps on more than one version, `pull_request` with no
  `push` trigger, a `git checkout HEAD^2` step, and one language under two
  entries of the `language` matrix.
  The second is the results upload, at the end of a scan that can run past 20
  minutes, so a wait before the scan would not help. `analyze` runs with
  `upload: failure-only` and the upload is a separate `upload-sarif` step,
  right after the wait. There is one upload per job: the action refuses a
  second upload of one category in the same job before it sends a request
  (`validateUniqueCategory`), so a failed upload fails the job and is not
  repeated. The job is green only when the upload succeeded.
- **Dependency License Gate** (`dependency-review.yml`). It waits before the
  first review, and the pause before the retry is the wait for the reset when
  the pool is spent (the fixed 60 s otherwise). When both reviews failed and the
  pool is spent, the verdict step fails as "could not run" naming the rate
  limit. It does not probe then, because a probe that waited for the reset
  would answer and the job would call a rate-limited retry a license finding.
  A retry that did read the dependency graph and reported a license it does
  not accept (its `invalid-license-changes` output) is the action's license
  verdict whatever the pool reads by then.
- **PR Readiness** (`pr-readiness.yml`). It installs the action with
  `wrap-gh: "false"`, which puts only `gh-rate-limit-wait` on PATH, and a
  15-minute budget inside its 20-minute timeout, and runs `gh-rate-limit-wait
  100` once, before its first read. Every page a verdict is built from is then
  read after the wait, so no status is built from a read older than the wait:
  one could otherwise land over a newer run's verdict. Nothing later waits. A
  pool that empties during the run fails that read as before, and a reset past
  the budget prints the `::error::` and the run goes on to publish the
  non-terminal "could not be evaluated" verdict. A `workflow_run:
  in_progress` run skips the wait: its merge-guard hold has to replace a
  stale `success` while the re-run lane runs.

What this does not cover: a pool that empties between the wait and the action's
own request still fails that attempt (the CodeQL job then fails as before; the
license gate's retry is its second attempt), and a request the action makes
with quota left but refused for another reason fails as before. The wait reads
only the REST bucket, so a spent GraphQL bucket or a secondary limit inside the
action is not waited for. Neither job can pass, skip or report success without
the action having run.
`test/test_gh_rate_limit_wait.py` runs the command and both jobs' steps.

### Scheduled workflows: the red-cause census

A red check should mean the pull request's own change broke something.
`ci-red-census.yml` keeps the three numbers for that goal readable: the share of
red PR pushes with a job red from a broken main, the share of red jobs caused
by the API rate limit, and backend shard reds from flaky tests or
infrastructure per day. It has two jobs, both on a standard hosted runner and
both with `read` permissions only; it opens no issue and posts no comment.

- **`day`, every night at 07:17 UTC**: runs
  `scripts/ci_red_cause_census.py --last-days 1`, which gives every red job of
  yesterday (UTC) one cause, writes the day's summary and the script's call
  counts to the job summary, and uploads `red-jobs.csv`, `ci-pushes.csv`,
  `workflows.csv`, `summary.md`, `summary.json` and the printed output as the
  artifact `ci-red-census-day`, kept 90 days. It lists `CI`'s runs, then the
  runs of every other workflow, and then reads the check suites of `CI`'s
  runs to their end before the workers start on any other workflow's suites,
  in the same calls, so a night the
  budget cuts short after that still has every `CI` row: the first and third
  numbers are counted from those alone. A stop while the other workflows' runs
  are still being listed leaves every check suite unread, `CI`'s included. A
  partial summary says whether `CI` was read in full and how many workflows
  were; `workflows.csv` names each one with `yes` or `no`.
- **`week`, on Sunday after that night's read**: runs
  `scripts/ci_red_census_week.py`, which takes the day its own run has just
  read with `actions/download-artifact` and the six days before it from the
  stored artifacts, adds them up, writes the week's summary to the job summary and
  uploads the same four files as `ci-red-census-week`, kept 90 days. It reads
  no run, so it spends no GraphQL point.

A dispatch takes `day` (a UTC day to read in place of yesterday) and `week`
(also add up the seven days ending there).

**Broken main, filed late.** A red job counts as `broken_main` when one of its
failing tests is named by a `main-red` issue that was open when the job
started, or that `main-red-watch.yml` filed later the same UTC day. The watcher
files the issue only after main's own run goes red, so pull requests that fail
the same test in the meantime inherited the red all the same; counting only an
issue already open undercounts them. The evidence of such a row reads
`#<issue> filed later: <test>`, and an issue open when the job started wins over
one filed later. The day is the one the job started on, not the one its run was
created on, so the census drops no issue for being filed after its window ends.

**Why a day a night.** GitHub lists a workflow's runs newest first, with no
date filter in GraphQL, so reading a window pages through every run created
since. Read the next morning, a weekday costs its own runs: about 3,000 points
and 25 minutes. Read at the end of the week, the same seven days are about
21,000 points in one sitting, which either takes most of a bucket or keeps a
runner asleep between hours. REST can filter runs by date, but it draws on the
shared 15,000 requests an hour the section above is about, returns at most
1,000 runs a search, and carries no count of a run's red jobs.

**The budget.** The census reads by GraphQL with the job's `GITHUB_TOKEN`. That
token has a GraphQL primary limit of its own, apart from the REST one, and
every workflow of the repository shares it. Its size is read, not assumed:
this repository's Actions token has 10,000 points an hour, where
[GitHub's page](https://docs.github.com/en/graphql/overview/rate-limits-and-query-limits-for-the-graphql-api#primary-rate-limit)
gives 1,000 or 15,000 for `GITHUB_TOKEN`.

The step before the census runs `scripts/ci_red_census_budget.py`. It reads the
bucket from `/rate_limit`, which costs nothing, and sizes the census's two
limits to it:

| Limit | Rule | On 10,000 points | What it bounds |
|---|---|---|---|
| reserve (`--reserve-points`) | half the bucket, plus 120 | 5,120 | Before a call that would start with less, the census waits for the bucket's reset if it comes within the 30 minutes a run may wait in all (`--wait-for-reset-seconds 1800`), and otherwise stops and says Partial: other workflows keep half of every hour's bucket |
| most (`--max-points`) | two fifths of the bucket, less 120 | 3,880 | The most one run spends. A weekday is about 3,000 |

The 120 points are one call for each of the 4 workers at about 30 points, the
dearest query: the census checks its budget before a call and learns the cost
after it, so the calls already sent when it stops land past the line.

The step refuses, the census is not started and the job fails when the read
would not fit: two fifths of the bucket hold less than a weekday (any bucket
under 7,800 points an hour), what is left above the reserve holds less than a
weekday (other jobs spent this hour's bucket), or the bucket cannot be read.
The census step takes both numbers from that step and starts nothing without
them. `--gh-timeout-seconds 900` gives one `gh` call the 600 seconds the `gh`
wrapper may sleep inside it on a spent limit and 300 for the call itself: the
wrapper charges a sleep before it starts, so a call ended mid-sleep would have
spent the wait budget and read nothing.

The census waits for a bucket only at the reserve, and only for a reset that
is near: it starts late in the bucket's hour while the rest of CI draws on the
same bucket, and both weekday reads before the wait (2026-11-23 and
2026-11-24) stopped Partial minutes before the reset (#39700). A reset further
away than the time left of the 30 minutes still ends the census Partial, and
the day job's 90-minute limit holds the wait. A `schedule` event carries no
inputs and no `repository` object, so
an empty `day` means yesterday and the default branch falls back to
`github.ref_name`; a test evaluates every step's `env:` under both events.

**The hour.** Counted by the hour on one weekday, runs created were under 2,500
an hour only from 05:00 to 09:00 UTC and fewest at 07:00. Seven hours after
midnight also lets a job re-run to green that night count as flaky. The minute
is off the top of the hour, when GitHub delays scheduled runs most.

**Exit codes.** Both scripts exit 0 when everything asked for was read and 3
when it was not: a census the budget ended early, or a week with a day missing
or partial. On 3 the job stays green with a warning. The week's summary says in
its first line how many of the seven days it covers, names each day that is
missing or partial, says what to do about it, and divides its per-day number by
the days it has. Any other exit fails the job, and
`scheduled-failure-watch.yml` files it.

**Filling a day in.** GitHub may delay or drop a scheduled run, and nothing
re-reads a missed night by itself. Run the workflow by hand with `day` set to
the missing day (yesterday and the day before fit one run's budget), then once
more with `week` ticked and `day` set to the last day of that week.

**What adding days up does and does not do.** A run belongs to the day it was
created, so no run is in two days. A push that was red on two days is one red
push (rows are added up by head SHA), and a push `CI` ran for on two days is
one push (each day keeps its pushes in `ci-pushes.csv`, not a count). A job
re-run to green after its day was read stays under the cause it had then. The
Actions token cannot read a job log here, so the numbers are from annotations
alone and `log_unread` says how many red jobs that affects.

**Untrusted input.** A job's name is whatever a pull request's workflow called
it: names reach the CSV only, with control characters replaced, never a job
summary. Any run, a pull request's included, can upload an artifact named like
a day's, so `week` opens only artifacts of this workflow's own scheduled or
dispatched runs on the default branch of this repository, reads the day from
the window in the artifact's own `summary.json`, and treats a file that is not
what the census writes as a missing day.

`test/test_ci_red_census_workflow.py` pins the triggers, the permissions, the
budget against the bucket, each deadline against the wait inside it and each
step's handling of every exit code; `test/test_ci_red_census_week.py` holds the
sum to what one census of all seven days gives.

### Running only the tests a pull request can affect

Off unless the repository variable `TEST_SELECTION` is `enforce` (Settings,
Secrets and variables, Actions, Variables) or the pull request carries the label
`ci-affected-tests`; otherwise every shard runs as it would without it. With it
on, the `backend-test` and `backend-test-windows` shards run only the tests the
diff can affect, of most test files only a few. Every other job keeps its scope.

- **A record says what each test uses.** `test-map.yml` runs the whole suite on
  `main` once a day and writes down, for each test, the functions it ran,
  the files it read or asked for, and the directories it listed
  (`scripts/ci_test_deps_record.py`). Each test has a process of its own there,
  so none hides what the next one needs. The run publishes the record as the
  artifact `test-selection`, about four hours after its start. A test file that is
  newer than the record runs on every pull request: with a record a day old those
  files are 1.2% of the suite's time, with one of five hours 0.1% (median of 400
  merges). Half of all changes reach less than 1%, so once every pull request
  selects, record every four hours.
- **The `changes` job looks the diff up in it.** It compares the merge commit
  with its first parent and follows what changed through the record: from a
  function to the tests that ran it, from a constant to the functions that use it,
  from a file to the tests that read it. `scripts/ci_test_deps_select.py` has the
  rules, and `python3 scripts/ci_test_map.py select RECORD --why TEST` prints the way
  from the diff to one test. A test the record does not know always runs, and so does
  a whole file one of whose tests failed when it was recorded by itself. What a program
  other than Python and git reads is not seen, so a test that starts one runs when
  anything in the same top-level directory changes.
- **What `main` changed since the record is not taken from the record.** A test that
  was written or changed since runs. Code that was changed since and names a function
  or a path of the diff counts as using it. A test that ran a function which names a
  changed one, and went past it, runs when `main` changed something else it used: it
  may take the other way now. Only this one step is followed.
- **A test that looks at what a module is made of** (`vars`, `dir`,
  `inspect.signature`, `__all__` and the like) also runs when a name, its value or a
  signature comes, goes or changes in a module it imports, or in one that such a module
  names as a part of itself. Only this is not followed: a test that reaches into a third
  module through one that merely imports it.
- **A guard over a whole tree names the words it looks for**, and the record keeps
  that question in place of every file the guard went through. It runs when a changed
  file holds the words, before the change or after it
  ([testing-conventions](../system-specs/common/testing-conventions.md#a-guard-names-the-words-it-looks-for)).
- **When a run selects.** Only on a pull request into `main` whose scope would
  otherwise be the whole backend suite, that adds no module under `src/` and
  carries neither the `ci-full-run` nor the `main-red-fix` label. A push to `main`
  or a release branch, a merge group and a scheduled run never select, and a push
  keeps its own scope.
- **Anything doubtful runs everything.** No record, one built more than three days
  before the head commit, one that is not of a trusted run, a diff that changes how
  tests run (`HARNESS` in the search: the root `conftest.py`, `setup.cfg`,
  `pyproject.toml`, this workflow), a search that fails or takes over a minute: each
  keeps the whole suite, and the job summary says why. Windows also runs everything
  when the diff touches a path of the `windows` filter.
- **What a selected run does.** It starts only as many shards as the tests are
  worth and spreads them by measured time. Every shard derives its list from the
  same two files and passes their digest (`--file-shard-targets`,
  `--file-shard-skips` and `--file-shard-targets-sha256` of
  `scripts/ci_file_shards.py`), so a shard that read others stops before it
  collects. The guards that scan the whole tree answer from what
  `test-map.yml` found out about each unchanged file
  ([testing-conventions](../system-specs/common/testing-conventions.md#ask-an-unchanged-file-nothing-twice)).
- **A selected run is coverage-free.** Coverage Combine is skipped and Coverage
  Gate asserts no backend coverage for it, so a coverage drop a selected pull
  request brings shows on the next push run to `main` that measures it.
- **What bounds a miss.** The push to `main` runs the whole suite. The miss ledger
  (below) compares the verdict of every run that did not follow it with what that run
  really failed. A run that followed its verdict cannot show a miss, so it is left out:
  a test it missed fails on the push to `main`, and nothing traces that back to the pull
  request ([#39688](https://github.com/kirodotdev/KiroCrew/issues/39688)).

**Before the variable is set for everyone**
([#39690](https://github.com/kirodotdev/KiroCrew/issues/39690)): 14 days of the miss
ledger in which each miss that the diff caused was explained and its rule mended, on
Linux and on Windows, and ten pull requests that ran with the label. A person reads
them and sets it. The ledger's summary says what it would save (`share.linux` and
`share.windows`).

Undo: set the variable to anything but `enforce`, or take the label off; the next
push runs as before. One switch is for both systems. A miss on `main`'s full run is
the reason to use it.

### Scheduled workflows: the test-selection miss ledger

`test-selection-ledger.yml` keeps the miss ledger of diff-based test selection:
what each pull request's shadow verdict (`test-selection-verdict` and
`test-selection-parts`, from the `changes` job) would have left out, joined with what
its run really failed. It is
shadow only. One job on a standard hosted runner, `read` permissions only
(`contents`, `actions`, `checks`, `issues`), in this repository only; it opens
no issue and posts no comment. A verdict is uploaded by the pull request's own
run, so the ledger's numbers are evidence for a person: nothing may turn
selection on or pass the enforcement gate on them alone. Turning selection off on
them is safe.

- **Five passes a night, 05:11 to 08:11 UTC.** Each runs
  `scripts/ci_test_selection_ledger_night.py`: restore the ledger, read at most
  700 REST requests' worth of the last two days' pull-request runs with
  `scripts/ci_test_selection_ledger.py`, report on the whole ledger, read the
  new shard retry records, and upload `ledger.jsonl`, `notes.jsonl`,
  `unread.jsonl`, `retries.jsonl` and `summary.md` as the
  artifact `test-selection-ledger`, kept 90 days. The summary goes to
  the job summary. Beside the misses it gives the total, the nearest-rank
  p50 and p90, and the maximum of each `unknown` count and `timings` entry the
  verdicts of the counted runs (same-repository `select` runs) carried: each
  run row keeps both from the verdict the pass already reads.
- **A failure is not counted against the diff for one of six reasons.** Its
  shard went green on a rerun (`rerun_green`); one setup error poisoned its
  shard (`poisoned_shard`: the shard job failed 50 test files or more, 90% or
  more of its messages are one text once numbers and addresses are masked, and
  another shard of its OS in the same attempt does not show that text); the
  watcher's main-red issue was open and named its file when the row was
  recorded (`main_red`); the file failed on another branch within three days
  (`shared`); another branch failed the file and passed it on a rerun within 14
  days, or, of a Windows failure, the Windows shard retry passed a test of its
  file on another branch at another head within 14 days (`flake`); or a main-red issue
  the watcher wrote named the file while the run was created, open or closed
  since (`from_main`). The last two are decided at report time by
  `scripts/ci_test_selection_ledger_causes.py`, from the ledger and from
  `notes.jsonl`, where each pass writes the spans of the main-red issues it
  listed in its one issues request. Before the pass reads, the night script
  writes each restored `retries.jsonl` row that passed its retry there as a
  `retried` note, kept 90 days like a span where the rows are kept seven, so a
  flake stays one after its record is gone. A rerun or a retry on the failure's
  own branch, or a retry at its head or on a fork, is no flake, a retry clears
  no Linux failure, and notes that do not read as notes label nothing. A
  poisoned shard's rows stay in the ledger and are no evidence that their files
  fail elsewhere, and the summary's miss tables and Windows-only failure count
  show the shard as one event. A Windows miss that stays counted, was never
  rerun and is its file's only failure in 14 days carries the note `one_off` in
  the Windows miss table: it changes no count, and a person reads those rows.
- **The Linux misses are also counted by run.** The summary's line of misses
  caused by the diff also gives the runs they fall in, so a reader sees whether
  selection would have turned a red run green. A run stayed red when a test
  selection would have run failed too and did not pass on a rerun; otherwise it
  would have gone green, and the line names it. A rerun run's rows hold the
  failures of every attempt under its newest one, so they cannot say whether
  that selected test failed in the last attempt: the line names such a run apart,
  to be read by hand.
- **The Windows status line says whether the pass settled.** A pass reads the
  newest runs first and stops at its budget, so what clears a failure may sit
  in a run it has not reached. A pass that left a listed run unread is not
  `settled`: its line holds the answer of the newest settled pass of the last
  36 hours (`held_from`), and with none that recent it is judged on the rows
  as they stand. `test/test_ci_test_selection_ledger_causes.py` pins both.
- **A run GitHub will not let a pass read does not hold every pass open.** The
  pass prints what `gh` said of each run it could not read. A job listing GitHub
  answers HTTP 502 is first read once more at 50 jobs a page
  (`scripts/ci_gh_runs.py`, `attempt_jobs`): on a re-run's newest attempt a
  100-job page can outlast GitHub's gateway every time while a 50-job page returns,
  and only that listing pays the second call. When the newest
  attempt of a run that ended in success answers a server error to its job
  listing, the pass reads the attempts below it and the summary says which:
  success means every job run again ended green, so a shard that failed below
  counts as green on a rerun. A run that answered a server error on passes of
  two different nights is given up on: it no longer keeps a pass from being
  settled, it is tried once a night, and the summary lists it by id and status
  until it reads or a pass no longer lists it. Both are kept in `unread.jsonl`
  (`scripts/ci_test_selection_ledger_causes.py`, "Unread runs").
- **It counts the tests a shard retry turned green.** A test that fails and
  passes its one retry leaves its shard green, so after the ledger read
  `scripts/ci_shard_retry_ledger.py` reads the `windows-shard-retry-<group>` and
  `linux-shard-retry-<group>` records of the last seven days that no pass has
  read, oldest first, and then
  those that failed to read before. A record set aside as not from a
  `pull_request` run is never asked about again, and one that fails on three
  passes is given up on and listed as such until it ages out. It makes
  at most 48 requests of its own, beside the ledger read's 700, and only when
  the pool holds the same reserve beyond them. Each row is kept in
  `retries.jsonl` for seven days with the run's pull request and head commit,
  both from the API; a record not uploaded by a `pull_request` run of `ci.yml`
  in this repository is not counted. The summary's last section lays out each
  test retried green on two or more pull requests that share no head commit as
  a flaky-test case, ready to post on #43056, and lists by artifact every record
  it could not read, or had no requests left for, as unread: a later pass reads
  it, and it never counts as no retry. A pull request's own run uploads the
  record, so a record a shard could not have written (more than five rows, a
  node id over 1,000 characters) is listed as unread too, and a line nested too
  deep to parse is no row. A record's text fields are kept only as strings cut
  to length, and `retries.jsonl` stays under 4 MiB, half the restore's limit, the
  oldest rows leaving first. A failure in this part never fails the pass or
  keeps the ledger from being uploaded.
  `test/test_ci_shard_retry_ledger.py` pins each rule.
- **A pass keeps out of a low pool.** It reads nothing unless the hour's pool
  holds 7,500 requests beyond what it may spend. Under that it uploads nothing
  and ends green with a notice; it never waits for a reset, and a later pass
  reads the rest.
- **The history is the artifact chain.** Verdicts are kept a week, so the days
  of data live only in this workflow's own artifacts. A pass restores the
  ledger from the newest successful `schedule` or `workflow_dispatch` run of
  this workflow on the default branch of this repository that holds one,
  looking back through at most 20 runs: any run can upload an artifact of the
  same name. It starts an empty ledger unasked only when every successful run
  of the workflow was looked at and none lists the artifact at all, live or
  expired; the summary's first line then says so. In every other case where no
  ledger is found, and when a read fails or the restored file is not a ledger,
  the pass fails and uploads nothing. Rows older than 90 days are dropped at
  restore.
- **A red pass is filed.** A pass that fails (a read that failed, a restored
  file that is not a ledger, no ledger found where one was kept, a script
  error, the job's timeout) is a red scheduled run, and
  `scheduled-failure-watch.yml` opens or bumps one issue for the workflow. A
  pass that kept out of a low pool is green and files nothing: it is the
  intended outcome, several times on a busy night.

A dispatch takes `since` (the first UTC day of runs to list; verdicts older
than a week are gone), `restore_run` (restore from that run of this workflow,
held to the same rule) and `start_empty` (start an empty ledger on purpose).
The summary's first line records either. `test/test_ci_test_selection_ledger_night.py`
pins each rule.

### A red that is not your diff: external, or self-inflicted?

Before re-running, read the failing step's `##[error]` line and match it here.
A signature counts as external only if it names a host or service outside this
repository. When the refusal comes from our own configuration, it is a defect,
even if it looks like an outage.

| Signature in the failing step | What it is | Bound |
|---|---|---|
| `The runner has received a shutdown signal` / `lost communication with the server` | Runner loss (hosted or CodeBuild). If it keeps hitting the same heavy shard, suspect memory pressure before blaming the host. | Re-run the failed jobs once. A second loss on the same job is a resource question, not luck. |
| `Unexpected HTTP response: 429` (or `504`) in `setup-python` | Tool download throttled, or the GitHub release host timing out. `setup-python` already retries the download three times with a backoff, so a red after that is an upstream outage. CodeBuild has no tool cache, so every job downloads Python at the same moment. `seed-python-tool-cache` makes the same download first, so this line in a CodeBuild job means the seed fell through; its `::warning::` in the same log says why. | Re-run once. A repeat with the seed's warning naming a failed download is an upstream outage; a warning naming a missing row means `python-versions.txt` needs a row for that runner. |
| `E: Failed to fetch ... Mirror sync in progress?` before `could not install lsof` | An apt index, often a third-party list, caught mid-sync. `run-as-runner` retries the install itself. | That composite carries the bound. A failure after its retries is a real mirror outage. |
| `API rate limit exceeded for installation` (or the fail-closed wrappers that quote it: `Could not read this PR`, `could not query open PRs`, `could not publish it`) | The shared installation token is drained. This is the **primary** hourly limit, so a retry within seconds cannot succeed. The fork Opus 5.5 Review validation pass handles this itself: when it fails before the model runs and `GET /rate_limit` reports a spent bucket (or `Retry-After`), it waits for the reset, up to 20 minutes, and retries once. Past that wait it fails closed and names the reset time. The PR resolver (`gh_read`) in every fork review lane (GPT 6.2, Opus 5.5, Security Scope, Design, UX, First Principles and Internal Content Scan) does the same for each query: a failure whose error names a rate limit reads `GET /rate_limit`, and when the REST (`core`) bucket its queries draw on is spent it waits for the reset, up to 10 minutes (8 in Security Scope, whose resolver step times out at 10), then retries. Past that wait it fails at once with an `::error::` naming the reset time. Any other failure, including a secondary limit `GET /rate_limit` does not report as spent, keeps the seconds-long backoff. `test/test_fork_review_gh_read_rate_limit.py` runs it. Await Fast Gate (`.github/scripts/await-fast-gate.sh`) reads `GET /rate_limit` the same way when its listing read names a rate limit: a spent REST bucket that resets inside what is left of its 2100 s budget is waited out once, and one that resets later fails the job at once naming the reset, instead of retrying every 10 s until the budget runs out; `test/test_await_fast_gate_poll.py` runs it. | Wait for the reset. Do not mass re-run, because each re-run spends the same quota. A failed fork lane is cleared by re-running that lane's job after the reset; it needs no new push. A step that lists PR files through the API instead of local git is a defect: `test/test_paths_filter_local_git.py`. |
| `curl: (7) Failed to connect to <host> port 443 after 1 ms` behind `egress-policy: block` | **Self-inflicted**: our own harden-runner allowlist refused the host. A 1 ms connect failure is a local refusal, not an outage. | Never re-run. Add the host the bootstrap actually fetches; `TestForkLaneBubblewrapBootstrapEgress` covers the claude-code-action install. |
| `dial tcp <ip>:443: connect: connection refused` for `api.github.com` in a fork lane (`failed on all 6 attempts`, `could not publish the check-run`) | Intermittent, not a missing allowlist entry: `api.github.com` is allowlisted, other runs in the same hour pass, and the refusal usually clears within a minute. The fork lanes' PR resolver and the Security Scope publish keep retrying for 75 s first. | Re-run that lane's failed job once; it needs no new push. A fork author cannot re-run it, so a maintainer does. |
| `result is_error:true` with `num_turns: 1` and `total_cost_usd: 0` | **Self-inflicted** until shown otherwise: the model id is not invokable by this role, or the role lacks `bedrock:InvokeModelWithResponseStream`. A real provider outage spends tokens. | Never re-run. Revert the model change, or fix the role. Before re-landing a model bump, run a real invocation with the lane's role (the revert in `a8f13b7324` records this requirement). |
| `produced no [<LANE>] marker` after an SDK `result` with `is_error: false` | The model finished without emitting its contract marker. The lane failing closed is correct. | Re-run once. If it repeats on the same head, the prompt or extraction needs work. |

The rule: re-run at most **once** for an external signature. Never re-run a self-inflicted one.
A second identical failure counts as evidence, not bad luck.

### Code ownership

`.github/CODEOWNERS` assigns repository paths to
`@kirodotdev/kirocrew-pr-review` and `@KiroCrewCaptain` (the maintainers'
automation account) through a wildcard rule naming both, so an approval from either satisfies the ruleset's code owner review.
Later rules with no owners leave the prose docs unowned (`docs/**/*.md`,
`src/kiro_crew/docs/**/*.md`, `website/docs/**/*.md`, the root `README.md` and
`CONTRIBUTING.md`), so a PR that changes only those needs no code owner review. Two
directories are owned again by both: `docs/request-for-change/` (RFCs) and
`docs/decisions/` (decision records), because they record product decisions. Two
paths are owned by named people only, with no team and no `@KiroCrewCaptain`:
`.github/approval-rules.yml` and `.github/CODEOWNERS` itself. The rules file holds
the approval rules that both automated approvers (the code change approver and the
pr-review-loop) are to read from the default branch, never from the pull request head;
neither reads it yet. A bot approval cannot meet code owner review on a change to the
rules that govern bot approvals. The rules file also names both paths in its `person_only_paths` list, so an
approver that follows it hands such a change to a person. The last matching rule wins. Agent instructions (`AGENTS.md`, `skills/`,
`.github/review-prompts/`, `.kiro/`) and `CHANGELOG.md` stay owned. GitHub reads that
file to request reviews; the file
itself establishes no approval count and enforces no branch protection, so a tier, a
required number of reviewers, or a designated-maintainer requirement cannot be
inferred from it. The wildcard rule carries the ownership declaration, and GitHub
branch protection stays the enforcement point for any required approval policy.
`fork-workflow-guard.yml` is what keeps a fork PR from editing the file (see
[Fork PRs](#fork-prs)).

### `pull_request_target`: only the workflows the event policy allows

From 2 December 2026 GitHub blocks `pull_request_target` in public repositories
unless a repository Actions event policy allows it. That policy must
allow it for these workflow files only: `pr-readiness.yml`,
`fork-pr-description.yml`, `fork-workflow-guard.yml`, `fork-pr-label.yml` and
`sensitive-change-review.yml`.
Only a repository admin can set it up or change it, and Policy insights shows
whether it would block any other run. A workflow outside the policy that uses
the trigger is blocked rather than run, so
`test/test_workflow_pull_request_target_pin.py` pins the same list and fails
when the set changes. Adding one takes both edits: the test's list in the PR,
and the policy's workflow paths.

## `fast-gate.yml`: the cheap blocking gates

Every job here is blocking, and nothing here is behind a path filter — the
workflow has no `changes` job at all, because a gate that costs a few seconds is
cheaper to always run than to decide about, and a filter is one more thing that can
be dodged by an edge case in its own globs.

All Fast Gate jobs select Python `3.12` through the SHA-pinned setup-python action
immediately after checkout, before any run step, on both fleet and hosted runners.
The pin selects the minor series, not one patch release. Stdlib-only gates still
need the project's supported grammar: Comment History, Loop-Bound Locks and Memory
Store Seam parse repository source, including Python 3.12 f-strings. An older
parser can reject valid source or silently miss findings. The repository-owned
kirocrew-prepare-pr profile starts its checks with a pure runtime preflight that
prints the active Python version and executable and rejects versions below the
project's `>=3.12` floor. It does not install or replace an interpreter; activate a
supported environment before running the checks. Local checks do not establish
which patch release executes in CI; retain the setup action's actual runtime log.

They live in their own workflow for two reasons that both come down to who has to
wait for them. `ci.yml`'s heavy jobs now wait through `await-fast-gate` (and then `lint-gate`, see [Lint first](#lint-first)),
so a red gate skips ~220 job-minutes of tests it was previously running beside. And the
`fork-*-review.yml` lanes need SOME trusted workflow to vouch for a fork's head
commit before they start (see [Fork PRs](#fork-prs)); waiting for all of `CI` put a
fork PR's AI verdict ~54 minutes out, when the gates that verdict actually needs are
green after one.

The trigger set is copied from `ci.yml` deliberately, `branches: [main, "release/**"]`
included: a backport PR into a release branch needs the same gates and the same
barrier. The fork reviewers key on this workflow, so a fork PR into a release
branch starts them too. PR Readiness still holds such a PR for a maintainer,
because the fork lanes were only ever vetted on PRs to `main`.

The separately required **Internal Content Scan** is not a `fast-gate.yml` job:
it needs OIDC credentials and runs through `internal-content-scan-gate.yml` for
same-repository PRs or `fork-internal-content-scan.yml` for forks. Both publish the
same check name that PR Readiness consumes; `push` to `main` remains the backstop.
See [oss-fork-boundaries](../system-specs/oss-fork-boundaries.md).

| Job | What it enforces |
|---|---|
| `source-gates` | The seventeen stdlib-only gates in the step table below, run as consecutive steps of one job: one checkout, one pinned Python setup, and a few seconds of work per gate. One job rather than seventeen because, as separate jobs, ~70% of their job-seconds went to runner acquisition and checkout while each held a runner slot of its own on every push, and the two ratchet jobs beside it are the long pole of the run, so the sequence adds no wall clock to the verdict `await-fast-gate` and the fork reviewers wait on. Every gate step carries `if: ${{ !cancelled() }}`, so a red gate does not hide the gates after it: the job fails, and every failing gate is named in the same run |
| `static-ratchets` | The seven source-only exact-set / exact-count ratchets (error codes, crew-log `exc_info` sites, PID readers, fleet-routing parity, security posture, backend cards, fold catalogue), run with `-n 4 --no-cov`. They also stay in the backend shards; this job only returns the verdict in about a minute instead of after a 20-40 min shard |
| `flake-pattern-ratchet` | `test/test_flake_pattern_ratchet.py`, its detector and base-resolver self-tests first. Holds every test file a change touches to its own count of flake-shaped sites at the change's merge-base (see the [Determinism contract](../system-specs/common/testing-conventions.md#determinism-contract-read-this-first)). The ratchet also runs in the backend shards (depth-2 checkout), but that verdict arrives after a 20-40 min shard and a shard with an unreadable base warns `compared nothing` and passes. This job checks out depth 2 so the merge commit's first parent, the base this tree was merged onto, is readable to the ratchet's own resolver, answers in about a minute ahead of the matrix, and turns a `compared nothing` run into a red: a gate that compared nothing is not a pass. The job's last step, `scripts/net_strict_changed.py`, runs only the test files the change adds or changes with `KIROCREW_NET_STRICT=1` and writes any that reach past loopback to a report file under `$RUNNER_TEMP` (the step runs as the unprivileged user, which cannot write `$GITHUB_STEP_SUMMARY`); the next step publishes the file to the job summary under the runner identity. It is warn-only (`continue-on-error`), skips when no test file changed, ignores deleted files, and hands the file names to pytest as an argument list |

The gates `source-gates` runs, in step order. Each row names the script the step
runs and what a red means; the step name in the run log is the gate's check
description.

| Gate step | What it enforces |
|---|---|
| `vendor-manifest` | `scripts/verify_vendor_manifest.py`. Hashes every file under `src/kiro_crew/_vendor` against the committed `scripts/vendor_manifest.sha256` — the tree is excluded from semgrep and the AI reviewers' diff, so this checksum is its only content review. Hashing the ~26MB tree takes seconds, so it is always-on like every step of this job |
| `brand-lint` | `scripts/check_brand_name.py`, self-test first. Fails on a newly added line that joins the two words of the product name. Diff-scoped: the tree still carries thousands of pre-convention prose lines, so a whole-tree gate would charge that backlog to whoever pushed next; the whole-tree count is still printed as a non-failing report |
| `comment-history-lint` | `scripts/check_comment_history.py`, self-test first. Fails when an added Python comment or docstring narrates change history (PR/issue ids, commit SHAs, dated incidents, review rounds, or past-tense change markers) instead of explaining current behavior. Diff-scoped; whole-tree runs report the backlog without enforcing it |
| `focus-cue-lint` | `scripts/check_focus_cue.py`, self-test first. Fails when a change writes the `className` of an element that then has no visible focus cue. Diff-scoped for the same reason as `brand-lint`, and reports whole-tree |
| `emoji-icon-lint` | `scripts/check_emoji_icons.py`, self-test first. Fails when an added code line under `website/src` (not a comment, a test file or one of the `no-emoji-as-icons` exceptions in `website/AUTOSDE.yaml`) carries an emoji or pictograph glyph such as `✅ ⚠ ● ▸ ✕`; arrows, the middle dot, the bullet `•` and keyboard glyphs are typography and pass, so a `•` drawn as a status mark is caught only by review. A line that only matches text the gateway writes (a leading tool glyph, a notice prefix) takes an `emoji-ok: <whose text>` comment. Diff-scoped for the same reason as `brand-lint`, and reports whole-tree |
| `min-text-size-lint` | `scripts/check_min_text_size.py`, self-test first. Fails when an added code line under `website/src` (not a comment, a test file or a `*.gen.ts` file) sets an arbitrary Tailwind text size below 10px, such as `text-[9px]` or `text-[9.5px]`: the deterministic half of the advisory `no-text-below-minimum` rule in `website/AUTOSDE.yaml`, and the one grep for it (`code-review.yml` keeps no warning-only copy). The same size written as an inline `fontSize`, in rem or in CSS is caught only by review. Diff-scoped for the same reason as `brand-lint`, and reports whole-tree |
| `feature-map-lint` | `scripts/check_feature_map.py`, self-test first. Fails when a file is ADDED or DELETED under `website/src/pages/` or `src/kiro_crew/dashboard/handlers/`, or a `<Route>` entry arrives or leaves `website/src/App.tsx`, while `docs/feature-map/README.md` stays untouched. The blocking root AUTOSDE rule `feature-map-correctness` is the semantic half: it verifies changed rows against the code, rejects unrelated or cosmetic map churn, and checks that the map's net diff matches the PR's stated scope. Structural on purpose: an edit to an existing page changes a feature's behavior, which the map does not describe, so an edit-only diff never fires — a gate demanding a map review on every UI fix produces a map nobody reads. Fails OPEN on an unreadable diff, unlike the other gates here: this one guards a documentation habit, not an invariant a bad line carries into `main` forever |
| `changelog-history` | `scripts/check_changelog_history.py`, self-test first. Fails when a shipped `CHANGELOG.md` section loses lines. Every section already in that file describes software a user has installed, and it has been silently truncated once already — a commit titled "docs: add 0.3.0-insider.9 changelog" REPLACED the file (53 insertions, 322 deletions) and nothing noticed until the Releases page had gone nearly empty. One exemption: a release's section ported to `main` passes when `CHANGELOG.md` is the only changed path and the section is byte-identical to the one on `origin` at tag `vX.Y.Z`, or at `release/X.Y.0` while that tag does not exist yet (`docs/build/release.md` § Changelog) |
| `decision-ledger-history` | `scripts/check_decisions_history.py`, self-test first. Rejects deleting, renaming or editing a decision entry. An entry dated before 2027-01-08 may gain a missing `Summary:` line once. A new entry needs exactly one nonempty `Summary:` line in its header. A duplicate, empty or wrapped summary always fails. A missing summary fails from 2027-01-08 onward and warns for earlier dates. The blocking root AUTOSDE rule `recorded-decisions-are-not-regressions` is the judgment half: it blocks a change to a label, placement or behaviour an entry records unless a superseding entry quoting a maintainer arrives with it |
| `app-sdk-level-files` | `scripts/check_app_sdk_level_files.py`, self-test first. Fails when a file under `src/kiro_crew/apps/sdk_levels/` or its copy `website/src/app-sdk/levels/` that the base has is missing from the tree being checked. The App Kit seam level is the highest `<N>.txt` there, so a removed or renamed file would lower it. Measured against the base only, so a pull request may still rename a level file it added itself and has not merged. |
| `builtin-skill-scope` | `scripts/check_builtin_skill_scope.py`, self-test first. Fails on a marker for THIS repository (its GitHub slug, a `src/` checkout path, a test or workflow file) inside a skill body under `src/kiro_crew/builtin_skills/`, because those install on every machine and resolve for exactly one of them. The `kirocrew-dev/` family is exempt by directory, since this repository is its subject matter |
| `loop-bound-locks` | `scripts/check_loop_bound_locks.py`, self-test first. Fails on any module-global `asyncio.Lock()`/`Event()`/`Queue()` declaration — those bind to the import-time (or first-use) event loop and raise `RuntimeError` when acquired from another loop (Python 3.10+). #4800 converted the tree to `kiro_crew.loop_lock.LoopBoundLock`; whole-tree, since the backlog is zero |
| `testpaths-coverage` | `scripts/check_testpaths_coverage.py`, self-test first. Fails on a `test_*.py` file outside the roots `setup.cfg` pins in `testpaths` — such a file is never collected, so it is green by omission and rots against the code it claims to cover (#6577 found twelve). Whole-tree, since the backlog is zero |
| `cwd-relative-repo-reads` | `scripts/check_cwd_relative_repo_reads.py`, self-test first. Fails when a test reaches the repository through a bare relative literal: the read resolves against whatever directory the process started in, so launched from anywhere but the root it raises FileNotFoundError before a single assertion runs -- a failure that says nothing about the behaviour the test pins. Whole-tree, not diff-scoped: the backlog is zero, so there is nothing to charge to whoever pushes next. A file that changes directory itself is skipped, and a single access can carry a `# cwd-ok:` reason |
| `harness-parity` | `scripts/check_harness_parity.py`, self-test first. Fails on a newly added line that expresses "this is the Kiro harness" as the absence of another one — a shape that fails toward the permissive answer, so nothing else goes red. Diff-scoped; the whole-tree backlog is a non-failing report |
| `memory-store-seam` | `scripts/check_memory_store_seam.py`, self-test first, with `MEMSTORE_BASE_REF` resolved to the diff base. Enforces explicit store selection on added memory-context calls. The kirocrew-prepare-pr floor runs both commands; the main ratchet lane classifies this as a diff-only gate because its whole-tree backlog is a non-failing report |
| `docs-lint` | `scripts/docs_lint.py --test` then `scripts/docs_lint.py`. Every internal link resolves, every doc is reachable from its directory index, every directory holding docs has one, no code comment cites a doc that does not exist, no doc cites a source LINE past the end of the file it names, no module spec names a source file that exists nowhere, every bare harness `H<n>` ID in a source comment names a row in `docs/system-specs/modules/harness-parity.md`, and no doc whose filename is hardcoded in code has been renamed out from under its consumer. Four trees are walked: `docs/`, the packaged `src/kiro_crew/docs/`, `website/docs/`, and the markdown a builtin app ships under `src/kiro_crew/apps/builtins/`. Plus the fact checks below, behind a shrink-only baseline |

Each of these runs its own self-test in the same step, ahead of the real check. A
gate that has silently stopped matching reads as a green signal, which is worse than
no gate, so every rule is exercised against a planted probe first.

### `docs-lint`'s fact checks sit behind a shrink-only baseline

The structural docs checks hold at zero and fail outright. A second family inside
the same gate asks whether a sentence is still TRUE of the code, and that question
has a backlog, so its findings are `(check-id, path, token)` triples matched
against [`.github/docs-lint-baseline.txt`](../../.github/docs-lint-baseline.txt).
A listed triple passes; an unlisted one fails.

| Check | What fails |
|---|---|
| `path-exists` | A backticked repo-anchored source path (`src/**.py`, `scripts/*.py\|.sh`, `website/src/**.ts\|.tsx`, `.github/workflows/*.yml`, `docs/**/*.md`) that names no file. Written from the repo root, so it resolves or the doc is wrong — the suffix index is still a fallback, because a skill's own `scripts/` is one root down. A `path::Symbol` coordinate stays checked, since this repo addresses its own code that way too; only the docs describing a run against another repository are exempt |
| `line-ref` | A `file.py:NNN` citation anywhere in prose. The beyond-EOF check catches the citation that already rotted; this catches the one that rots on the next refactor with nothing going red. Cite a symbol name instead |
| `fenced-path` | A `docs/task-specs/**/*.md` path or a `kirocrew run` argument inside a fenced block that names no file. A fence is a sample everywhere else, but a reader PASTES these two |
| `table-row-merge` | Two index rows glued onto one physical line. Both links resolve, so every link-graph check stays green while the table renders one row short and a file loses its entry |
| `code-coupled-completeness` | A packaged doc named in a string literal under `website/src` and absent from `CODE_COUPLED_DOCS`. An unrecorded coupling can be renamed apart silently |
| `dead-identifier` | A backticked identifier absent from every first-party code tree. **Report-only** unless `--strict-identifiers`, because the class mixes real rot with names the repo cannot adjudicate |
| `anchor-exists` | A link in any scanned doc or entry point (`AGENTS.md`, `website/AGENTS.md`, `CONTRIBUTING.md`, ...) whose `#fragment` names no anchor in its markdown target: no heading slugs to it (GitHub's rule, repeats numbered `-1`, `-2`) and no tag carries it as an `id` or `name`. The file resolves, so the broken-link check stays green while the reader lands at the top of the page. Point the link at the heading's real slug, or put an `<a id>` where it should land |

Three checks skip a doc whose genre names things that do not exist yet
(`docs/request-for-change/`, which carries the plans, and `docs/task-specs/`):
`path-exists`, `fenced-path` and `dead-identifier`. A proposal
names a file or a symbol precisely BECAUSE it is not there yet. `fenced-path` also
skips the packaged user docs under `src/kiro_crew/docs/`, where a task-spec path is
a template for the reader's own project rather than a file in this checkout.

`dead-identifier` has three more exemptions. A doc anywhere else that specifies
something not built yet puts a `Status: planned` line in its first twelve lines;
only this check honours it, so the paths such a doc cites into today's code are
still checked. A record of a past state keeps the names that held when it was
written: the `docs/decisions/` entries (immutable), `CHANGELOG.md`,
and `docs/system-specs/common/testing-sweep-findings.md`. Only this check skips
them, for the same reason. A name defined outside this repository (a vendor API, another
harness, an OS facility) goes in `.github/docs-lint-external-identifiers.txt`,
under a comment naming its source. Never list a name this repo defines: the list
would hide its rename. docs-lint holds the list to that rule: a listed name the code
now defines is a `dead-identifier` finding against the list file, and unlike a doc's
dead identifier it fails the run without `--strict-identifiers`, until the line is
deleted.

A name one doc owns is declared in that doc, on its own line outside a fence:
`<!-- docs-lint: defines a, b -->` for keys the doc defines itself (an output
schema it specifies, fields an agent writes into free-form notes), and
`<!-- docs-lint: wrong-on-purpose a -->` for a name it cites so a reader avoids it
(a retired task type, a deliberate typo). The comment does not render on GitHub,
covers only that doc, and only `dead-identifier` reads it. It is held to the same
rule as the external list: a declared name the code defines, or one the doc no
longer cites in a code span, fails the run until the name leaves the comment.

The builtin app tree is the mirror image of that exemption: it keeps every fact
check and every link check, and drops only the two CURATION rules, reachability and
the per-directory index. A `SKILL.md` is a skill definition an agent loads verbatim,
so a rotted path in one misroutes the agent rather than a human reader, but an index
file in `skills/<name>/` would be a file the app never loads. `UNCURATED_PREFIXES` in
`scripts/docs_lint.py` is where that line is drawn, alongside the archives.

`python3 scripts/docs_lint.py --update-baseline` prunes the list, and it is
prune-only by construction: it intersects the recorded triples with the ones firing
now, so it cannot record one, and it refuses to run when the file is missing —
read as an empty set, one `rm` plus one refresh would accept every current
violation forever. Adding is the separate `--accept-new`, which prints every triple
it records so each exemption lands in a diff a reviewer reads. That is the same
posture `check_black_formatting.py` takes.

A triple that no longer fires is **reported, not fatal**. That is a concession to
several changes consolidating the doc trees at once, so an entry graduates in a file
the current change never touched; it is not a claim that a triple is fragile, since
the recorded identity omits the line number and a reflow keeps it.

CI and the tests see one script, `scripts/docs_lint.py`. It keeps the scanned trees,
the finding shapes, the walk helpers, the structural checks, the run, the report and
the entry point, and re-exports every name of its two owners beside it. New work on a
fact check or on the baseline goes to `scripts/docs_lint_fact_checks.py`, and a new
self-test probe goes to `scripts/docs_lint_selftest.py`.

### The route label baseline is read by a backend test

[`.github/route-access-baseline.txt`](../../.github/route-access-baseline.txt) lists
the gateway routes that have no entry in `kiro_crew.dashboard.route_access.ROUTES`.
No script reads it: `test/test_route_access_labels.py` does, in the Backend Tests
shards, and fails on a registered route that has neither an entry nor a line. It is
shrink-only like the baselines above, with one difference: there is no refresh
command. A line is deleted by hand in the change that labels or removes its route,
and the same test fails on a line whose route has an entry. A line ADDED to it is
caught in review, by `a-ratchet-may-only-tighten` and
`a-route-declares-its-action-and-tier` in `AUTOSDE.yaml`. What a route declares:
[route-access](../system-specs/modules/route-access.md).

## `ci.yml`: correctness

Every job here is blocking. Every job that costs real runner time also `needs:`
`await-fast-gate`, so on a red gate it does not run at all. The heavy ones also
`need:` `lint-gate`, so on a red lint job they do not run either.

### Lint first

`backend-lint` ("Backend Lint & Type Check") starts with the run and needs no job,
and `frontend-lint` ("Frontend Lint & Type Check") starts as soon as `changes`
finishes. Both run beside `await-fast-gate` rather than behind it, so the Fast Gate
wait and the lint time overlap instead of adding up. The small `lint-gate` job ("Lint Gate") `needs:` both of them and the barrier, and the heavy
jobs `need:` `lint-gate`: the test shards, the Windows, IPv6, kernel-lock and
sandbox lanes, Electron, `frontend-test`, `bundle-size`, `i18n-render`, `e2e`,
`integration`, the Linux packaging and wheel-closure builds, `crew-sdk-drift`, and
the boot matrix.
A push that fails lint therefore does not spend their runner minutes. The RFC
"Fewer review loops and fewer escaped bugs" (D2) put the avoidable share at up to
38,691 of 57,613 job-minutes in a 10.5-day window; 25,571 heavy job-minutes sat in
pushes whose red jobs included a lint job.

- **One red.** `lint-gate` runs only when both lint jobs ended `success` or
  `skipped` (on a diff that cannot change its verdict `frontend-lint` skips and
  `backend-lint` ends green with no lint step run) and
  `await-fast-gate` and `changes` succeeded. When a lint job FAILED or was
  cancelled, `lint-gate` is SKIPPED, not failed: the lint job is the red check and
  the heavy jobs skip behind `lint-gate` exactly as they skip behind a red
  `await-fast-gate`.
- **A skipped lint job does not skip the heavy jobs.** Each job behind `lint-gate`
  carries `if: !cancelled() && needs.lint-gate.result == 'success'` (ANDed with
  its own condition), and `coverage-combine` names each shard's success the same
  way. Without it GitHub's implicit `success()` reads every ancestor, so the lint
  job skipped on a backend-only or frontend-only diff skipped every shard behind
  a green `lint-gate`, and Coverage Gate failed closed.
- **Coverage Gate names lint.** It fails closed on skipped shards, and now reads
  `backend-lint` and `frontend-lint` first: when either failed or was cancelled it
  fails with "lint did not pass ... Fix 'Backend Lint & Type Check' / 'Frontend Lint
  & Type Check' first" instead of blaming a skipped shard. It names an
  [AI review hold](#ai-review-hold) the same way.
- **Backend Lint needs nothing.** It is the last job the heavy jobs wait on, and
  `changes` takes about 90 s, so it does not wait for `changes` either; a
  measurement over 10 runs put the median gain to the first test shard at about
  100 s with the hold folded into `lint-gate` (below). It takes the two answers it
  read from `changes` itself:
  - **Its runner** is the inline fleet route at large compute, the policy
    `changes`' "Pick the Linux runner label" step applies: the fleet for a
    same-repository pull request (opened or synchronized), a push or a merge
    group in this repository by a listed actor; the `kirocrew-runners` group for
    any other run here (a fork head, an unlisted actor, another action or event);
    `ubuntu-latest` in another repository. `test/test_backend_lint_scope.py`
    runs that step and `backend-test`'s consumer formula beside the job's own
    `runs-on` on each of those cases and requires the same runner.
  - **Its scope** is its first step, `.github/scripts/backend_lint_scope.py`.
    On a pull request without `ci-full-run` whose merge commit changes only
    `website/` (with or without `temp-screenshots/` evidence) or only prose docs
    (`docs_only.py`'s rule) against its first parent, it writes `lint=false`, and
    every later step is guarded on `lint == 'true'`, so the job ends green with
    no lint step run. Every other run, and any diff it cannot read, lints.
  - **A queue-landed push** skips it by the same condition `changes` carries,
    since no need trims it off that path.
- **Not behind lint:** `lockfile-engines-floor` and `cfn-lint` (10-minute checks,
  so waiting for lint would delay their verdict for no saving), `metrics-schema-history`
  (a stdlib check that takes seconds), `changes`,
  `await-fast-gate` and `cancel-superseded-run`. Neither is `lint-gate` behind
  the baselined ratchets: `backend-ratchets` and `frontend-ratchets` run beside
  the heavy jobs, so a ratchet red fails the pull request without skipping
  them (see the job table).
- **A queue-landed push to `main`** skips `changes`, `await-fast-gate`
  and `lint-gate` together; the macOS boot leg is admitted by its own condition.
  A merge group runs the same chain, so a queued group waits for lint first too.
- **Cost.** A push whose heavy jobs would run starts them after the lint jobs
  finish: a median 8.1 minutes later (p90 18.1) for Backend Lint, per the RFC.
  The merge-queue poll budget grew with it (next section).
- **Revert.** Remove `lint-gate` from the `needs:` lists; the job can stay.
- **A lint job red for a reason outside the diff** (a runner or network fault
  during `uv pip install`) holds every heavy job until a re-run, as a red Fast Gate
  does.

### Docs-only pull requests

A pull request whose every changed path is a prose doc skips the expensive lanes
and still gets a green `PR Readiness`. Prose docs are exactly `docs/**/*.md`,
`website/docs/**/*.md`, the root `README.md` and
the root `CONTRIBUTING.md`. Anything else, a script or an image under `docs/`
included, runs everything. Markdown under `src/` is package data, not prose: the
user docs in `src/kiro_crew/docs/` ship in the wheel and product code reads them
at run time, so a change there runs everything too. A rename counts both paths. One script,
`.github/scripts/docs_only.py`, decides it for every workflow below.

| What | On a docs-only pull request |
|---|---|
| Fast Gate (`docs-lint` included), Internal Content Scan, PR Hygiene, PR Policy, Issue Gate, Code Review, Sensitive Change Review | run as usual |
| Opus 5.5, GPT 6.2, Design, UX, First Principles, Security Scope Review | run as usual: they are about 1-2% of a docs PR's runner-minutes, and Opus and GPT enforce blocking rules that judge prose (`recorded-decisions-are-not-regressions`, `feature-map-correctness`) that nothing else checks |
| `ci.yml`: `backend-ratchets`, `lint-gate` and every job behind `lint-gate` (test shards, Windows, IPv6, sandbox, E2E, integration, Electron, bundle size, boot matrix) | skip |
| `ci.yml`: `backend-lint` | runs its checkout and scope step only, and ends green (see [Lint first](#lint-first)) |
| `ci.yml`: `docs-contract-tests` ("Docs Contract Tests") | runs instead: every backend test file and frontend spec that names a changed doc, carries any `.md` string literal (a `*.md` glob, a `.md` suffix filter, a doc name), names `source_corpus`, or imports a helper module that does, under every `testpaths` root of `setup.cfg`; tests red on `main` are deselected as in Backend Tests. The backend half runs as 3 whole-file shards (`scripts.ci_file_shards`, the list passed as `--file-shard-targets`, never on pytest's argv), so the job shows as "Docs Contract Tests (1)" to "(3)". A selected file whose name that list cannot carry one per line (a line break, outer whitespace, not normal POSIX form) fails the job by name; the `ci-full-run` label and a new push run the full suite instead. Shard 1 also runs the frontend specs and the whole Electron shell suite, about a minute, because its specs read docs by computed paths |
| `ci.yml`: Coverage Gate | passes with "coverage not measured"; fails if a test job ran anyway |
| `build.yml`: Build Wheel, Build Desktop | skip |
| `codeql.yml`: Analyze | skips |

- **Why docs are not test-free.** Many backend test files and frontend specs read
  a doc as data and pin it to the code; the selector picks about 1,700 and 260 of
  them for almost any doc. That is why the `changes`
  filter still counts docs as `backend`, and why `docs-contract-tests` runs them.
  Its selector is over-broad on purpose. The `push` run on `main` still runs the
  full matrix, so a reader it misses goes red there.
- **Readiness.** Every skip is a job-level or step-level skip inside a workflow
  that still starts, never a workflow-level `paths-ignore`: a required check that
  never starts blocks the merge forever. CI and Build complete `success`. CodeQL is the one lane
  `pr-readiness.yml` must excuse: no results check is owed, so it lists
  "CodeQL (docs-only PR)" as not eligible. It decides that with the default
  branch's copy of the script, over the `compare` listing of the PR's own diff,
  and keeps the lane on any read or parse failure.
- **Opt out.** The `ci-full-run` label (on the next push) runs the whole `ci.yml`
  matrix. A merge group and a push always run everything.
- **Not covered.** Fork pull requests keep their Stage-2 review lanes.

The test jobs install with `uv pip install -e ... --group dev` and no lock
file, so a transitive dev dependency can change between two runs of the same
commit. One that starts publishing a `pytest11` entry point is imported by
pytest before collection, and an import error there ends every shard with zero
tests and an annotation that reads only `exit code 1`: platformdirs 4.12.0 did
this to all ten Windows pytest jobs of main run 36258468278 (2026-09-26) until
#14268 pinned `platformdirs<4.12` and added `-p no:platformdirs`. DRAFT, not
yet decided: install from a committed constraints file, or set
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` with the plugins this suite uses named in
`addopts`, so the next publisher cannot repeat it.

| Job | What it enforces |
|---|---|
| `changes` | "Detect changed surface". Resolves the path filters every other job reads, so a diff that cannot affect a surface does not pay for it. The path filter diffs a pull request from the merge commit's first parent, not `pull_request.base.sha`, which can be older and would charge main's own commits to the PR. On a pull request `scripts/ci_test_selection_step.py` finds the tests the diff can affect and uploads the verdict as `test-selection-verdict`, the tests to leave out of partly run files as `test-selection-parts` and what the whole-tree guards know of each file as `test-selection-facts`. A run follows the verdict only with the repository variable `TEST_SELECTION` at `enforce` or the label `ci-affected-tests` ([Running only the tests a pull request can affect](#running-only-the-tests-a-pull-request-can-affect)); the scoring steps set no output and cannot fail the job, and every failure is verdict `full` with its reason. The record is taken only from a successful `schedule` or `workflow_dispatch` run of `test-map.yml` on `main` of this repository, in three API reads with the job's token (`actions: read`); a refused read, a rate limit included, is never retried or waited for. The job's outputs are published when the job ends, so the steps add their own time to every job that waits on it: seconds as a rule, the script's 60 s at most, and the step's 2-minute timeout if the interpreter hangs |
| `await-fast-gate` | Polls the `Fast Gate` run for this exact head commit and **fails closed** in all three ways it can go wrong: a run that never appears (180s budget), one that never completes, and one whose conclusion is a decided non-success. It has two wait budgets. A wait it can see moving gets 2100s (`TOTAL_BUDGET`): a listed gate run that is `pending`, `queued` or `in_progress`, and a spent rate limit whose reset falls inside that time. On a push to `main` a gate run often sits `pending` behind the previous one in its concurrency group and then passes, or is evicted by the next push and ends `cancelled` (below), so a shorter ceiling reported green commits red. A wait with no news gets 720s (`STALL_BUDGET`): failed listing reads in a row, retried after 10s and doubling to 60s, and a fork run awaiting approval. `action_required` is not a decided conclusion: GitHub reports a fork run still awaiting maintainer approval as `completed`/`action_required`, so the barrier polls it as pending under the 720s budget rather than letting approval order decide whether the matrix runs. A listing read that errors is not a run that never appeared: the error is logged, it never spends the appear budget, and the barrier fails closed at the 720s budget with a message saying the code was never judged. Every budget that runs out says `CI infrastructure, not a test failure` in its error, so a reader knows to re-run rather than to fix code. While a gate run is listed and undecided, the barrier reads the listing every 60s (`POLL_INTERVAL`), one call on the shared REST quota each time, so a finished gate is seen up to 60s after it concludes; the wait is cut short so that the reads at 720s and at 2100s happen on time. Run as the probe in `cancel-superseded-run` the same script reads every 30s (`PROBE_POLL_INTERVAL`), because the cancel it sends has to land inside the barrier's 150s wait. The job's `timeout-minutes` (40) covers the long budget plus that 60s re-listing and the cancel wait, and is the longest chain into `lint-gate` (`changes` plus `frontend-lint` is 15 + 20, `backend-lint`, which needs no job, 25), so `ci.yml`'s longest `needs` chain, which `merge-queue-readiness.yml` budgets for, stays within its budget. A run still reading `in_progress` at 720s, and again at 2100s, on its first attempt is checked against its own jobs first (a rerun's job list leaves out the jobs it did not rerun, so a later attempt fails closed): GitHub can lag minutes behind finished jobs when it rolls them up into the run, so when every job of the attempt is `completed` with `success` or `skipped`, at least one is `success`, and the newest finished at least 60s ago, the barrier releases the matrix with a warning naming the lag; anything else, including an unreadable jobs list, still fails closed. A barrier that passed when it could not read its subject would be worse than none, because the matrix would run anyway and the log would claim it was cleared to. One exception concludes `cancelled` rather than `failure`: on a push to `main`, a Fast Gate run evicted from its concurrency group before it started judged nothing, so when the barrier proves that (the run's attempt has no jobs, and another Fast Gate push run on the branch started between its creation and its cancellation; the listing is read again every 10s for up to 60s, because the run that evicted it can show up there only seconds after the cancel, so the probe and the barrier reach the same verdict whenever each reads) it waits up to 150s while `cancel-superseded-run` cancels the CI run, the outcome a CI run evicted from its own group gets. It never releases the matrix on that path, and a failed read, an unproven eviction or a cancel that does not land still fails closed. From the 180s budget on, an empty listing is read through the commit's check-runs before it is called missing, and a check-runs or named-run read that fails counts as a failed listing read (see "An empty runs listing is not "no runs"" below). It holds only `actions: read`, `checks: read` and the checkout's `contents: read`. One extra ~1-minute job buys the whole matrix the right to not start |
| `lint-gate` | "Lint Gate". Aggregates `backend-lint` and `frontend-lint` for the heavy jobs (see [Lint first](#lint-first)). Runs when both ended `success` or `skipped`; SKIPPED when either failed or was cancelled, so the lint job is the one red and the heavy jobs skip behind it, and on a [docs-only pull request](#docs-only-pull-requests). Its steps also carry the [AI review hold](#ai-review-hold), off unless the repository variable `CI_AI_BLOCK_HOLD` is `shadow` or `enforce`, and only on a same-repository pull request: it reads, once, the `Opus 5.5 Review` and `GPT 6.2 Review` check-runs already published for the head, and in `enforce` it fails in its last step, with the `hold` output set, when one of them is a BLOCK, so every heavy job skips. It holds `checks: read` and `contents: read` |
| `held-head-tests` | "Related tests of a held head". Runs only when the [AI review hold](#ai-review-hold) held the heavy jobs: `scripts/local-gate.py --tree-scans` against the merge commit's first parent, with a budget of 40 CPU minutes, on one runner as the unprivileged user. It releases nothing and no job needs it |
| `docs-contract-tests` | "Docs Contract Tests", a 3-shard matrix. Runs only on a [docs-only pull request](#docs-only-pull-requests): the tests that read the changed docs, in place of the matrix |
| `cancel-superseded-run` | "Cancel Superseded Run". Runs only on a push to `main` (and not on a queue-landed push, like the barrier), beside `await-fast-gate` rather than behind it. It runs the barrier's script as a probe and, only when that proves this commit's Fast Gate run was evicted before it started, makes the workflow's one write: `POST /actions/runs/{run_id}/cancel` on its own run, so the run concludes `cancelled` instead of `failure`. Any other outcome cancels nothing and exits 0, leaving the verdict to the barrier. It is the only job in `ci.yml` with `actions: write`; pull requests and merge groups never start it. Nothing needs it, so it cannot release the matrix, and a cancelled run is never a green one |
| `backend-lint` | Needs no job: its runner and its scope are its own (see [Lint first](#lint-first)). `isort --check-only`, `flake8`, `mypy` on Python 3.12, plus `scripts/check_black_formatting.py` — black enforced on every file outside `.github/black-baseline.txt`, which can only shrink; on a PR it runs only on the changed `src/` and `test/` Python files (a baseline edit that only deletes entries adds those paths), and an edit to `pyproject.toml` or an added baseline entry forces the whole tree, as does `main-ratchet-audit.yml`. Black here and the four scope-resolving gates in `backend-ratchets` read their diff scope from the one shared resolver in `scripts/ratchet_scope.py`, so they cannot disagree about which lines a change added; the env-base gates (`check_brand_name.py`, `check_harness_parity.py`, `check_focus_cue.py`) share the same diff parsing through its explicit-base entry points while keeping their `*_BASE_REF` base semantics. `flake8` and `mypy` run side by side in one step, "Lint and type check (flake8 and mypy, side by side)", after the mypy cache restore: both are started together, each exit status is read from its own PID, and the step fails when either is non-zero, a tool killed by a signal included. Each tool writes to its own file under `$RUNNER_TEMP/backend-lint`, printed after both finish as a `flake8` log group then a `mypy` one, each titled with how many seconds into the step that tool finished (the step lasts only as long as the slower one), followed by an error line titled `Lint (flake8)` or `Type check (mypy)` for each tool that failed; a step interrupted by the job timeout or a cancellation prints what each had written so far. The main-only mypy cache save is the next step, so it runs only when both passed |
| `backend-test` | 8 whole-file shards on Python 3.12, assigned before import, each test file in a process of its own, as many at once as the runner has CPUs (`-p scripts.ci_fork_runner -n0 --fork-workers=auto`, [One process per test file](#one-process-per-test-file)); the job logs its peak memory. A pull request can run only [the tests it can affect](#running-only-the-tests-a-pull-request-can-affect). 65-minute job budget on CodeBuild (5 of them for shard 1's measure step, in the main-red skip bullet above), 70 off the fleet where the shards run four-wide, both including coverage upload, with the 120-second per-test timeout retained. The full-suite run passes `--cov-report=`, so a shard writes its coverage data file and prints no terminal coverage table (the table cost 227-326 s a shard after the last test); the report is `coverage-combine`'s. On a pull-request run the shard measures with coverage.py's `sysmon` core and records lines only (`scripts/ci/coverage_core.py` exports `COVERAGE_CORE=sysmon` and `KC_COV_BRANCH=false`, which `[coverage:run] branch` in `setup.cfg` reads); a merge-queue run and a push to `main` or a release branch keep the C tracer and branch arcs. The repository variable `CI_COVERAGE_SYSMON` set to `off` (Settings, Secrets and variables, Actions, Variables) turns the switch off without a pull request: every run then measures as a push does; unset, or any other value, leaves it on. The step fails when coverage.py reports `no-sysmon` (another core measured) or when the pytest log it checks is missing or empty. Under `sysmon` it deselects the `at_recursion_limit` marker: a test that fills the stack to the recursion limit leaves a `sys.monitoring` callback no frame to run in, and a `with` block can then end without its exit, so shard 1 runs exactly those tests in a second step on the C tracer and appends their data to its own; on the C tracer (a push, or the variable `off`) nothing is deselected and that step has no work (`test/test_at_recursion_limit_marker.py` fails on a test with that shape and no marker). A test still running 30 seconds past its own pytest-timeout has every thread's stack dumped to the log (`scripts/ci_faulthandler_budget.py`, `--faulthandler-grace=30`), so a hang that timeout's `SIGALRM` could not end names its frame. The dump never fires inside a test's budget: faulthandler walks threads without the GIL, and a walk of a thread still running Python can segfault the worker. Large CodeBuild compute with the non-root boundary for eligible actors; hosted fallback. Installs the `voice`, `desktop` and `otlp` extras, as `backend-test-windows` and `platform-tests.yml` do, so the `requires_otlp` wire tests run instead of skipping |
| `backend-test-windows` | All 8 whole-file shards (fewer when the run is [selected](#running-only-the-tests-a-pull-request-can-affect)) use large CodeBuild compute for eligible actors, windows-latest otherwise; an explicit xdist worker count within each (`-n "$WORKERS"`: one per 1.75 GiB after 2 GiB for the host, capped at the core count, so 7 on the 16 GiB fleet runner and 4 on a 4-core hosted runner; the shards are CPU-bound: on an 8 vCPU / 16 GiB host, shard 7 took a median 846 s at 8 workers against 921 s at 6, peaking at 12,109 MiB, but at 8 every shard later peaked at 14,112-15,543 of 16,095 MiB, where git and thread starts failed (#58482); the job logs its peak memory); `--no-cov`, 180s per-test timeout; 60-minute job budget on CodeBuild, 70 off the fleet, where a fork pull request's shards run on `kirocrew-windows-4-core` with four workers and take 45-60 minutes (#60202). On a fork pull request it runs only when the `changes` job finds a Windows path (including `.github/actions/setup-windows-tests/**`, `**/*.ps1`, `**/conftest.py` and the platform shims), an added or removed `*.py` line that branches on Windows, the `ci:windows` label or `ci-full-run` (the label takes effect on the next push); main's own CI always runs it. See the migration contract below |
| `backend-test-ipv6` | The native IPv6 cases on Linux, off the fleet; fail-closed report check, full-run coverage merged with the ordinary shards. On Windows the ordinary shards run these cases |
| `backend-test-kernel-lock-owner` | Runs the two strict live-holder/orphan flock cases on an uncontainerized hosted VM (the `kirocrew-runners` group here, `ubuntu-latest` in a fork) with `KIROCREW_LOCK_OWNER_STRICT=1`; full-scope coverage is merged with the shard and IPv6 artifacts. **Skipped on a frontend-only diff** (`only_frontend`); Coverage Gate accepts `skipped` in that case |
| `backend-test-browser` | "Backend Tests (real Chromium)". Runs only on a diff that touches the browser tool, the desktop overlay that shares its secret rule, their tests or `ci.yml` (`changes.outputs.browser_harness`). Downloads the Chromium the product ships with the product's own installer, by its pinned digest, sets `KIROCREW_TEST_CHROMIUM` and runs every `test/test_*.py` that reads it. In the ordinary shards those tests skip; here one that skips for want of a browser fails the job. On the `kirocrew-linux-4-core` runner here, `ubuntu-latest` in a fork |
| `pod-boot-windows` | Boots a real worktree Pod under Windows Task Scheduler and pins three canary tests. A PR carrying `ci:pod-scenarios` before its next push, or touching `src/kiro_crew/pod/**` or `test/e2e/scenarios/**`, also runs the 55-test Pod scenario suite against a built SPA |
| `backend-test-windows-fail-closed` | Same actor-gated Windows routing, single `-n0` run of `test/test_windows_fail_closed_optin.py` BY NODE ID with the pass count grepped, so a silent skip cannot go green. It boots a real gateway and drives one ACP prompt turn on Windows against real filesystem state |
| `new-test-stability` | Two matrix jobs, one Linux and one Windows. Each takes the large CodeBuild fleet when the `changes` resolver admitted the run and the pull request changes fewer than 100 files; otherwise its platform's larger-runner group here, and `ubuntu-latest` / `windows-latest` in a fork. The file bound is the fleet's 60-minute build timeout ([the smaller lanes on the fleet](#the-smaller-lanes-on-the-fleet)). On a pull request where `changes.outputs.leaf_tests` is not already `true` (leaf PRs are already covered by `backend-test`'s LEAF_REPEAT loop), selects `test_*.py` files directly under `test/` that the PR adds or modifies (`scripts/new_test_stability_scope.py`), excluding corpus-scanning gates and — on Windows — `test/windows-collect-ignore.txt` via `platform_ignore_names("win32")`. Scope uses `HEAD^1..HEAD` on a merge-commit checkout (where `HEAD^1` is the base-branch tip and `HEAD` is the merge commit), so main-branch commits landing after the PR was opened do not inflate the scope. Runs the file list `LEAF_REPEAT` (= 3) times, on argv with `-p scripts.explicit_file_targets` (pytest walks `test/` once per file argument; the plugin skips that walk and keeps the same node ids in the same order), with `-q -n auto --timeout=120` (Linux) / `--timeout=180` (Windows) `--no-cov -m "not ipv6_required and not real_venv" --max-worker-restart=0`. Each pass also loads `scripts.ci_pytest_progress`, whose `CI_PROGRESS` log lines show how far a pass got when a runner is lost mid-step; its JSONL files are not uploaded, because a lost runner runs no later step. Exits 0 immediately when the filtered list is empty. A failure fails the CI workflow, which PR Readiness reads as blocking |
| `backend-test-sandbox` | The one job that clears the AppArmor userns restriction, so the tests guarded by `skipif(not userns_available())` EXECUTE instead of skipping. Runs the explicitly listed sandbox-dependent suites, including the real Connected computers bubblewrap/seccomp self-test and outside-write refusal. Installs the Ubuntu bubblewrap package before these tests; a capable runner missing it fails rather than skipping. It also installs ripgrep and runs `test/test_file_grep.py`: the Linux and Windows shard images have no `rg`, so this is where the content search's rg cases run, confined by the real sandbox. The shards collect the same files — nothing is deselected — but there the sandbox-guarded tests skip, so this is the only lane where those assertions (the `~/.kiro/crew` keystone among them) actually execute. **Skipped on a frontend-only diff** (`only_frontend`) |
| `backend-test-crew-container` | "Backend Tests (crew container)". The only lane that runs the crew container image's suite (`crew_image/runtime/container_tests/`). It is separate from the shards because it installs the image's own runtime pins (`container/requirements.txt`: fastapi, uvicorn, httpx, boto3), which that file's header forbids becoming dependencies of the application, and the shards' environment IS the application's, so there the suite's conftest collects nothing. Sets `CREW_CONTAINER_TESTS_REQUIRED=1`, which turns every reason that conftest would decline to collect into a hard error and checks the collection against the tree: every module and every named test the source declares must yield an item, and the total must be at or above `_MIN_COLLECTED` and no more than `_FLOOR_MARGIN` above it. A declared module or test name that stops yielding an item reds on its own name, with no number involved; the count is what catches a test whose parametrize cases drain while its name is still collected. `_MIN_COLLECTED`'s own comment states what that does and does not catch, and is the only place that bound is spelled out. **Skipped on a frontend-only diff** (`only_frontend`) |
| `real-adapter-contract` | "Real Adapter Contract Tests". The one lane that INSTALLS the adapters the codex and opencode projections were measured against — `@agentclientprotocol/codex-acp` and `opencode-ai`, `npm ci` from the locked manifest in `test/real_adapters/` (its own manifest, not the product's; a bump is its own PR, [harness-auto-update.md](../guides/harness-auto-update.md), so drift shows up there) — so the four contract tests that drive a real adapter execute instead of skipping. Everywhere else they skip, which left the element shape, the child environment, the refused transports and the eviction verb resting on one local run. Selects them by the `real_adapter` marker, so one added later is included rather than left out of a list. Sets `KIROCREW_E2E_REQUIRE=1` — the repository's existing "this job declared its preconditions must hold" switch, shared with the E2E suites — which turns an absent adapter into a failure, and then asserts on the junit report that at least the known contracts ran and none was skipped, so a broken install cannot report a green lane that measured nothing. The codex inner-sandbox tests decide which result to require from an up-front host probe, never from the step's output: codex's own bubblewrap preflight (`bwrap --unshare-user --unshare-net --ro-bind / / /bin/true`), run with the bubblewrap codex picks (the first `bwrap` on PATH, else the one it bundles). Crew's own userns probe answers only when that preflight gives no verdict, because AppArmor judges each binary by its own profile: on an `ubuntu-26.04` image Crew's probe is refused while codex's sandbox runs every step. A runner whose preflight is refused loopback or uid-map setup must show codex's fail-closed `bwrap:` refusal; any other runner must run the step. It also runs the harness probe (`test/test_real_adapter_harness_probe.py`): claude, codex, opencode, goose, pi, DeepSeek Harness and Strands, each through Crew's own session code against a loopback model, checked against `test/real_adapters/harness_probe/expectations.json` for literal-env mounts, `${VAR}` expansion, the harness's own user/project MCP config leaking in, and the bytes of Crew's tool specs on a request. goose comes from a pinned release checked by sha256 (`goose.json`), Strands' Python project from a hash-locked `strands-requirements.txt`. A probe check that matches its expectation and records a known defect is xfail with its tracking issue; the junit check accepts that xfail from that one module only. The same module's smoke checks (`test_the_harness_passes_the_smoke_scenario`, driven by `harness_probe/harness_smoke.py`) run claude, opencode, goose, pi, DeepSeek Harness and Strands through turn, tool call, permission denied, cancel mid-tool, close then resume and close; a harness the stub cannot serve a turn to (DeepSeek Harness, Strands) is checked on resume and close only, and the weekly report lists its other scenarios as skipped. `harness-smoke-weekly.yml` runs those checks every Monday at the pins and at `latest` (`test/real_adapters/install_adapters.py --latest`) |
| `kas-real-engine` | "KAS Real Engine". Runs Crew against the REAL pinned KAS engine (`test/test_kas_real_engine.py`), which no other lane starts. The engine comes from its published, sha-pinned bundle (`test/kas_real/engine_root.py install`, cached on `kas_pin.py`), so a pin bump always runs it. A test-only wrapper launcher points the engine's two service addresses at a loopback fake (`test/kas_real/fake_service.py`), and Crew answers the engine's token request from a placeholder sign-in: no account, no secret. The whole run is inside `test/kas_real/loopback_netns.sh`, a network namespace that has only loopback, so a child process or native module has no route out; a Node and a Python guard refuse and name any other address on top, and a refused attempt is a red check. The fake answers 404 to calls one plain turn does without, named in `fake_service.KNOWN_404`; any other 404 is a new call and reds the lane: on a pin bump, answer the call in the fake or add it to `KNOWN_404` -- it is not a broken engine. Sets `KIROCREW_E2E_REQUIRE=1` and reads the junit report for skips. Hosted runner, because the CodeBuild container refuses the user namespace. `kas-real-engine-nightly.yml` runs the same steps (`.github/actions/kas-real-engine`) on main every night, with no cache, so it shows the published bundle still installs. **Skipped on a frontend-only diff** (`only_frontend`) |
| `coverage-combine` then `coverage-gate` | Combines the 3.12 shard data, then enforces the project line-rate floors, plus a per-file floor with a shrink-only baseline (all floors live in the job's `env:` block). **CodeBuild-hosted runner** (pilot, below) except for forks. The combine analyses the coverage data once, with `scripts/ci/coverage_chunked_report.py`: it deals the measured files into one contiguous range per CPU (at most 8) of about equal source size, runs `coverage xml` on every range side by side, merges the XML into the file the gate reads, and derives the per-file table in the log from that merged XML, in the layout `coverage report` prints; `coverage report` itself does not run. The log also names the CPU count and each range's time. The script exits non-zero when a command does, when a range's XML does not parse or disagrees with its own lines, when the merged XML does not hold every measured file exactly once, and when the table's totals differ from the XML's (`test/test_ci_coverage_chunked_report.py`). Each uses a sparse checkout of only what it reads: `src/`, `setup.cfg`, `pyproject.toml` and that script for the combine; the gate script, `.github/coverage-baselines/` and `pyproject.toml` for the gate. A measured file outside the combine list fails the script's `coverage xml` with "No source for code"; `test/test_ci_coverage_sparse_checkout.py` holds both lists against what the jobs read |
| `frontend-lint` | `tsc -p tsconfig.app.json` and `eslint` under a hard-zero warning ceiling. These two are the whole job: a type error or a lint failure makes a test result meaningless, so they are what `lint-gate` waits on. The frontend ratchets run in `frontend-ratchets` |
| `frontend-ratchets` | "Frontend Ratchets & i18n". `jscpd`, `npm run i18n:check`, the find_ui index freshness check and the find_ui goldens that need the real generator, the phantom-classes and `ui/` restyle ratchets, and `scripts/check_file_line_cap.py` on a full-history checkout (its only home on a frontend-only diff, where `backend-ratchets` is skipped). Carries `frontend-lint`'s surface condition verbatim and is NOT in `lint-gate`'s `needs:` — a failure here reds the pull request alongside the heavy matrix rather than skipping it |
| `backend-ratchets` | "Backend Ratchets & Boundaries". The baselined ratchets that judge a CHANGE rather than a build: `scripts/check_subprocess_encoding.py` (self-test first) — no text-mode subprocess call without an explicit `encoding=`, `**UTF8_TEXT`, or a `# subprocess-encoding: locale` marker, outside `.github/subprocess-encoding-baseline.txt`, which can only shrink — and `scripts/check_sync_io_in_async.py` (self-test first) — no blocking db / subprocess / http / `time.sleep` call inside an `async def` under `src/`, outside `.github/sync-io-in-async-baseline.txt`, and no blocking fs call there (`os.stat` / `listdir` / `walk` / `access` / `open`, `os.path.realpath` / `exists` / `getsize`, bare `open()`, zero-argument `.resolve()` / `.stat()` / `.exists()` and kin, zero-argument `.read_text()` / `.read_bytes()` / `.open()`, one-argument `.write_text()` / `.write_bytes()`, and `.read_text()` / `.open()` / `.write_text()` with more positionals when the first extra one is a literal codec name or open mode, `p.read_text("utf-8")`) outside `.github/sync-io-in-async-fs-baseline.txt`; each ledger can only shrink. A stall past `dashboard.loop_stall_exit_after_secs` (25s) makes the watchdog kill the gateway and drop every in-flight turn (#3057, #1572); the escape is an offload (`await asyncio.to_thread(...)`, or a named lane from `src/kiro_crew/executors.py`) or a `# on-loop-io-ok: <why it cannot block>` marker whose reason is mandatory — and `scripts/check_file_line_cap.py` (self-test first) — no tracked code file over 2,000 lines outside `.github/file-line-cap-baseline.txt`, which can only shrink; a file the change does not touch is reported as main drift, not failed; plus `scripts/check_acp_frame_host_data.py`, `scripts/check_agent_sdk_boundary.py` and `scripts/check_lockdown_before_publish.py`. Full-history checkout, because four of them scope themselves by ancestry through `scripts/ratchet_scope.py`. Stdlib only, so no dependency install. Carries the surface condition `backend-lint` decides in its first step (`only_frontend` and `docs_only` false) as its `if:`, and is likewise NOT in `lint-gate`'s `needs:` |
| `electron-test` | The Electron shell's own node:test suite (`website/electron`). NOT diff-gated: the test suite reads `packaging/` paths and `src/kiro_crew/` files classified as backend by the catch-all filter, so any `only_backend` gate would skip it on exactly the backend-only diffs that can break it |
| `electron-test-windows` | Runs the native Windows port-owner identity tests against real NTFS junction and `Win32_Process` behavior, and `find-bin-real-ssh.test.js`, which resolves the in-box OpenSSH client through the kernel's real `\SystemRoot` link, `managed-exec-real-tree.test.js`, which proves a managed update timeout ends a real `cmd.exe` tree, and `gateway-stop.test.js`, whose Windows-only case checks that a SIGTERM-ignoring gateway child is gone once the graceful stop resolves, `wedge-tree-kill.test.js`, whose Windows-only case ends a real gateway and its child through the quit stop, and `pyspy-dump.test.js`, which pins the Windows `PATH`-only py-spy lookup; no npm install is needed because the tested modules use Node's standard library only. NOT diff-gated for the same reason as `electron-test` |
| `frontend-test` | `vitest run --coverage`. **CodeBuild-hosted runner, `instance-size:large`** (pilot, below) except for forks. A test file a dead fork never started is run once on its own and must pass; its blob joins the merge, and only then are the worker-exit errors dropped from the shard blob. Any other failure, or a failing re-run, stays red (procedure and limits: [website/docs/testing.md, CI gates](../../website/docs/testing.md#ci-gates)). A failed or recovered shard also prints `free -m` and any kernel OOM-kill line ("Kernel log on a failed or recovered shard"), because Vitest 4's "Worker exited unexpectedly" names no signal (#23640). A clean kernel log does not rule out a native crash: Node re-raises SIGSEGV from its own handler, so the kernel logs no `segfault at` line for it |
| `frontend-coverage-merge` | Merges the frontend coverage shards so the gate reads one report. It reads only each shard's newest attempt, so a shard that passes on a `--failed` re-run replaces its failed blob. **CodeBuild-hosted runner** (pilot, below) except for forks. Skipped on a backend-only diff (`only_backend`) |
| `cfn-lint` | Lints the artifact-deploy templates with a pinned `cfn-lint`. **Runs on the CodeBuild-hosted runner** (pilot, below) except for fork PRs |
| `metrics-schema-history` | "Metric Schema Only Grows". `scripts/check_metrics_schema_history.py` (self-test first) fails when `src/kiro_crew/metrics/schema_manifest.json` loses a row, attribute key or allowed value that it had at the merge base, or changes a row's kind, unit, scope or temporality. It loads the comparison rule from the base commit, so one change cannot loosen the rule and drop a row together. Its own job because it judges a change against a base, which the Main Ratchet Audit cannot replay. Stdlib only, so no dependency install. See [Metric schema](../guides/telemetry-otlp-export.md) for the append-only rule |
| `linux-packaging` | "Linux Packaging (build + smoke-install)". Builds all three Linux desktop formats from one backend tree through `packaging/build-desktop.sh`, then installs them in their target distros with `scripts/smoke-linux-packages.sh`. Path-filtered on the packaging surface |
| `wheel-closure` | "Install Requires Wheel Closure (x86_64 / aarch64)". Resolves `setup.cfg`'s `install_requires` as wheels only at the manylinux2014 / `manylinux_2_17` floor for CPython 3.12 (`scripts/ci/install_requires_closure.py` evaluates each environment marker for the target arch, since pip evaluates markers against the runner, then `pip download --only-binary=:all:`), so a sdist-only dependency that the wheel-only installers (`cli.sh`, `install.sh`, the self-update venv) would refuse on old glibc fails here instead of only on users' hosts. Path-filtered on `setup.cfg`, `pyproject.toml` and that script. **Runs on the CodeBuild-hosted runner** at default compute, through the `changes` resolver, so a run the fleet does not admit takes the `kirocrew-runners` group here and `ubuntu-latest` in a fork. Advisory: not a required check |
| `crew-sdk-drift` | "Crew SDK Drift". Runs `packages/crew-sdk/tools/regenerate.sh --check`: it regenerates the bundled Crew API spec and the TypeScript, Python and Rust clients from the OpenAPI with the pinned generators and fails when any checked-in file differs, so a spec change nobody regenerated and a hand edit of generated code both red `CI`. Path-filtered on the OpenAPI, `packages/crew-sdk/tools/`, the bundled spec, each client's generated folder and `ci.yml`. **Runs on the CodeBuild-hosted runner** at default compute, through the `changes` resolver. `crew-sdk.yml`, which PR Readiness does not read, tests the clients |
| `lockfile-engines-floor` | "Lockfile Installs On Declared Node Floor". Runs a real `npm ci` in `website/` on the LOWEST Node version `engines.node` declares, so a lockfile that only resolves under the newer npm major cannot land. The version is a literal pinned to that floor by `test_the_engines_floor_job_pins_the_declared_floor` rather than a range, because resolving a range picks the newest match and makes the job vacuous |
| `bundle-size` | "Bundle Size Gate". Writes the auto stamp manifest with `npm run gen:ui:auto`, so the build carries the stamps the shipped bundle does, then builds the frontend with `--mode analyze` (which is the only build that emits `dist/bundle-report.json`) and then runs TWO checks over that one build: per-chunk ceilings from `website/scripts/check-bundle-size.mjs`, with a 500 KB default for any chunk not named there, plus a ceiling on the first-load total (`FIRST_LOAD_BUDGET_BYTES`: raw bytes of the `main` entry and every chunk it statically imports), and an acyclic-graph check from `website/scripts/check-chunk-cycles.mjs`. The job name is narrower than its scope on purpose — it is a required check, so renaming it would silently stop satisfying branch protection. **An acyclic chunk graph is a deliberate invariant and the cycle check has no allowlist**, unlike the size ceilings: a chunk cycle has no valid initialization order, so a body can run against a binding that is still uninitialized and blank the page before React mounts, and whether a given cycle does that is not decidable from the chunk graph. Fix the chunking rather than waiving it. Skipped on a backend-only diff, which cannot change the bundle |
| `i18n-render` | "i18n Render Gate (en-XA, head vs base)". Runs `npm run i18n:render` in `website/`: builds the SPA in DEV mode for HEAD and for the base commit, renders every surface under the `en-XA` pseudolocale in Chromium and fails on any per-surface increase. No gateway, no token, no backend. Default-size Linux runner, skipped on a backend-only diff. Its own job because the ~13 minutes of CPU it takes on a hosted 4-vCPU runner starved the `e2e` Playwright suite past its ceiling on fork PRs. Details: [i18n-gates.md](i18n-gates.md) |
| `e2e` | A matrix of shards, "E2E (stub ACP backend, offline, i/K)", each with its own gateway and one Playwright worker. Every leg runs `python scripts/ci_e2e_parallel.py`: leg 1 awaits `python setup.py test_e2e` and the dedicated Memory UI pytest command in parallel and also runs the asserting harness steps, the other legs run `test_e2e` alone. `test_e2e` takes the leg's part of the suite from `KIROCREW_E2E_SHARD` and fails unless the K shards divide the suite exactly and the leg ran exactly its own list. **CodeBuild-hosted large runner where eligible**, behind the same `run-as-runner` boundary as the backend shards. The suite's disposable gateway takes `agent.sandbox_allow_unsandboxed_exec` (seeded in `test/test_playwright_e2e.py`) because the fleet container refuses `CLONE_NEWUSER` at the runtime policy level and the agent binary is a stdlib echo stub; a sandboxed spawn doing real work stays proven by `e2e-private-namespace` and `e2e-boot-matrix`. Details: [e2e-gate.md](e2e-gate.md) |
| `e2e-private-namespace` | "E2E (private member namespace, hosted)". The one E2E step the fleet cannot host: `test/e2e/test_private_workflow_memory.py` runs a Crew Member's private workflow MCP inside the member sandbox, which needs `unshare --map-root-user`. Hosted off the fleet (the `kirocrew-runners` group here, `ubuntu-latest` in a fork), clears the AppArmor userns restriction first, no SPA or browser |
| `integration` | "Integration (in-process gateway)". The middle layer: `test/integration/` boots the real `GatewayOrchestrator.run()` inside the pytest process on a scratch `KIROCREW_HOME` with the packaged fake ACP backend and talks HTTP to the port it bound, so one test can assert across a restart, across two concurrent requests on one event loop, or on a file the boot itself wrote. Opt-in by `KIROCREW_INTEGRATION=1`, so the unit shards collect and skip it; Linux only. Gated on ROUTE coverage -- `scripts/check_integration_route_coverage.py` reports the share of registered dashboard routes the suite requested (`--min` is a ratchet kept a little under what `main` measures) and the report is uploaded as the `integration-route-coverage` artifact. Details: `docs/system-specs/common/testing-conventions.md`, "The integration layer" |
| `wheel-engine-real-venv` | "Wheel Engine (real venv build)". Runs the one `real_venv`-marked test (`test/test_wheel_engine_lifecycle.py::TestBuildChildEnvironment::test_build_and_verify_a_real_shadow_venv`) on the default CodeBuild Linux runner when the `changes` resolver admitted the run, else `ubuntu-latest`; the shards deselect that marker |
| `e2e-boot-matrix` | Boots a real fake-backed gateway and pins seven tests on Linux and Windows for PRs and merge groups; a queue-landed push to `main` runs `macos-15` alone, and any other push to `main` runs all three. Every leg is fail-closed on missing prerequisites or a collapsed pass count. The Linux leg then runs the Crew API contract cases on one more gateway ([e2e-gate.md](e2e-gate.md#the-crew-api-contract-cases)) |

`backend-lint` also runs `scripts/check_python_audit.py` (report-only findings,
fail-closed execution). It is on the gate path because it is
`continue-on-error` -- it cannot red anything -- and `backend-lint` already pays
for the dependency install it needs, which `backend-ratchets` does not. The Agent
SDK boundary check in `backend-ratchets` is the fourth shrink-only, diff-scoped
baseline gate, beside the subprocess-encoding, sync-IO and file line cap gates.

### AI review hold

**Off by default.** With the repository variable `CI_AI_BLOCK_HOLD` unset, the
hold steps of `lint-gate` are skipped and `ci.yml` behaves exactly as described
above.

| `CI_AI_BLOCK_HOLD` | What the hold steps do |
|---|---|
| unset, or any other value | Skipped. No read, no change |
| `shadow` | Read the verdicts, write what they would have held to the job summary and a `::notice::`, and release the heavy jobs |
| `enforce` | Fail `lint-gate` when a blocking line reviewer has published BLOCK for the head; every heavy job behind it skips |

**Why.** `Opus 5.5 Review` and `GPT 6.2 Review` run beside `ci.yml` and usually
answer first: in a sample of 152 pushes on the 40 pull requests merged on
2026-11-17 they published at a median 4.0 to 4.2 minutes after the push (p90 9.3
to 9.6), and `lint-gate` released the heavy jobs at a median 8.0. An AI lane was
the first red check on 52 of those pushes, and 51 of the 52 heads were then
replaced by a new push. Jobs that started after that red was already published
used 20.7% of the sample's vCPU-minutes (job duration times the runner's vCPU
count; the Windows runner is assumed to be 8 vCPU), and 11.4% on the 25 pushes
that had no other red. Those shares are upper bounds from one day of merged
pull requests, and on 26 of the 51 pushes the head also had a deterministic red
(a test or a gate) that a held run does not show the author until the next push.

- **It reads what is published and never waits.** The hold steps run in
  `lint-gate`, once the lint jobs and the barrier have passed, the last moment
  before the heavy jobs, and make one check-runs read per lane for the head. A
  lane with no check-run, or one still queued or running, releases the heavy
  jobs. So the hold adds a few seconds to a job already on the path, no job of
  its own and no wait for a reviewer.
- **A BLOCK is the lane's own gate annotation, not a red check.** A lane also
  ends `failure` when its review did not complete (no reviewed marker, a model
  or runner error, a spent turn budget). The script holds only when every
  check-run of the lane on the head is `completed` / `failure` and carries the
  error annotation its gate step prints on a BLOCK for that exact head
  (`... review flagged a blocking issue on <sha>`). A cancelled or skipped
  check-run judged nothing and is left out; a head often carries one beside
  the run that did the review. `test/test_ai_block_hold.py` fails if either
  review workflow stops printing those words or renames its check.
- **It fails open.** A read that errors or cannot be parsed counts as not
  blocking, with a `::warning::`. The checkout and read steps are
  `continue-on-error` with a 2-minute timeout each, inside the gate's 5, and the
  last step fails the gate only on the `hold` output the read wrote, so a fault
  or a hang in reading releases the heavy jobs too.
- **Budget.** At most four GETs per run (two listings, plus one annotations
  read per failed lane), no loop and no retry, from the `github.token` pool
  that `pr-readiness.yml` shares.
- **A held head is red, never green.** `Lint Gate` fails with an error
  naming the hold, its read step's error and job summary name the lane and the
  head and say the head has no test verdict, and Coverage Gate fails closed and
  names the hold. `PR Readiness`
  reads the `CI` run's `failure` as a blocker on top of the red review lane.
- **A held head still gets a small test run.** The job `held-head-tests` runs the
  tests this change is most likely to break (`scripts/local-gate.py --tree-scans`,
  the set a developer runs before a push) with a budget of 40 CPU minutes. Without
  it the author fixed the review finding, pushed, and only then saw the red test:
  106 of 363 first pushes sampled on 2026-12-29 had test failures behind a BLOCK.
  It is a sample, not the verdict: it can turn red, but its green releases nothing,
  and Coverage Gate still fails closed on the skipped shards. Start the review fix
  while it runs, and read its result before the push.
- **Getting out.** Push a fix: the new head gets a new run. Or, when the lane
  turns green for the same head, by a passing re-run or a recorded
  [`/ai-review override`](#human-override), choose "Re-run failed jobs" on the
  `CI` run: `lint-gate` re-reads, finds no BLOCK and the heavy jobs start. GitHub
  re-runs a finished run only, so wait for `held-head-tests` or cancel the run first.
  Nothing re-runs `CI` for you after an override, and until someone does
  readiness stays `action required` on the failed `CI` run.
- **Scope.** Same-repository pull requests only. A fork's reviewers start after
  Fast Gate completes and publish through the `fork-*` lanes, and a merge group
  and a push are not reviewed, so the hold steps are skipped there. Design, UX, First
  Principles and Security Scope Review are not read: a `failure` there does not
  always mean a verdict, and they were not measured.
- **Revert.** Unset the variable. To remove the hold, drop its four steps and
  `hold` output from `lint-gate`, the job `held-head-tests`, and the
  `AI_BLOCK_HOLD` read from Coverage Gate.

### The find_ui index is strict only where the PR caused it, and at release

`src/kiro_crew/docs/ui-index.generated.json` and
`website/src/uiLocations/guidePlans.gen.ts` are committed and regenerated by
`npm run gen:ui`. They are generated from every input, every catalog
included. They carry no digest or count line of their own (the reader
computes the digest from the file's text), so two PRs that change different
pages edit different lines and merge without a conflict. Any frontend or i18n
merge that changes an indexed location or label still moves them.
Each PR is fresh at its own head, but branch protection does not require an
up-to-date branch, so two PRs that are each fresh merge into a stale `main`. A
strict check everywhere would then fail every build on `main`, the nightly,
every PR's merge-ref build lanes and every local `make build` until someone
landed a regen commit, so the check depends on where it runs:

| Where | Stale index | Mechanism |
|---|---|---|
| `npm run build` (`make build`, `make frontend`, `build.yml`, the PR build lanes, `main`'s Build, `nightly.yml`) | warns, build goes on | `--check --warn-if-stale` |
| `frontend-ratchets` on a PR / merge group, base fresh | **fails**: this PR changed index inputs | `.github/scripts/ui_index_freshness.py` checks the merge ref, then `base.sha` |
| `frontend-ratchets` on a PR / merge group, base already stale | warns: `main` is stale, not this PR's to fix | same script |
| `frontend-ratchets` on a push to `main` | warns | same script |
| `release.yml`'s `build-wheel` / `build-desktop` / `build-windows` | **fails** before any lane publishes | `ui_index_strict: true` sets `KC_UI_INDEX_STRICT=1`, which overrides `--warn-if-stale` |

A generator problem (a broken registry, a dangling marker) still fails every
mode: only staleness is softened. The generator exits 3 for stale and 1 for a
problem; the script also reads a base from before that split by its message.
A build from a stale tree ships a committed index that disagrees with its
bundle, so `find_ui` may name a path the dashboard no longer draws and its
build-time auto tier reports `unavailable`. That is acceptable on nightly and
in a PR build; it is not on a release, and
[release](../build/release.md) step 2 regenerates on the release branch before
the RC is tagged.

### Backend file sharding

The Linux, Windows and macOS matrices assign whole files before pytest imports
their items. `scripts/ci_file_shards.py` is an opt-in pytest plugin, loaded only by
those matrix commands. It uses SHA-256 of the root-relative POSIX path to choose
one of `SHARD_COUNT` owners. Each worker process reaches the same assignment.
Adding a file does not move existing files between shards, except within a
`--file-shard-targets` list (below).

Pytest still walks its configured roots, applies its filename patterns and
platform-specific conftest ignores, and creates its normal file collectors.
The plugin returns an empty collection report for files owned by another shard,
before their collector imports them. It does not rewrite discovery into explicit
file arguments, which would bypass `collect_ignore`. Within its owner, the
ordinary Linux shard excludes only `ipv6_required` and the dedicated IPv6 lane runs
those items; the macOS command passes no marker filter at all. The reduced-scope
list and the leaf-test corpus gates reach pytest as a file named by
`--file-shard-targets=PATH`, never as arguments: discovery walks the configured
roots as usual and skips every path that is not a listed file or a directory
above one. Passed as arguments, pytest walks each file's directory once per
argument, and the ~1,200 reduced-scope files took up to an hour to collect.
The listed files are spread across the shards by measured time, not by hash or
pins ([testing-conventions § Shard balance](../system-specs/common/testing-conventions.md#shard-balance)).
That placement needs every shard of a run to hold the same list, so the `changes`
job names each list's SHA-256 once per run and every shard passes it as
`--file-shard-targets-sha256`: a shard whose list differs fails before
collecting, and does not fall back to the full suite.
Leaf-test corpus-gate passes load the file-sharding plugin (the same one as the
full and reduced paths) so the ~814 gates are split across the matrix shards.
Changed-file repetitions remain unsharded: each matrix job repeats every changed
file, because running them all on every runner is what gives independent flake rolls.

Both Linux and Windows backend commands, and both `new-test-stability` legs, opt
into the existing payload-free `scripts.ci_pytest_progress` recorder. Linux
supplies it to full, reduced and leaf invocations through a shell argument array,
not inherited `PYTEST_ADDOPTS`.
On Windows a crashed worker is not restarted (`--max-worker-restart=0`): the shard
stays failed and may end before all selected tests finish, rather than losing its
failure report during replacement. This is fail-fast diagnosis, not successful
coverage or a repair of the crashing test. Periodic console records and best-effort
JSONL artifacts preserve evidence; job-level cancellation can prevent uploads.
Healthy selection, per-test timeouts and coverage selectors are unchanged.

#### One process per test file

The Linux shards run on `scripts/ci_fork_runner.py` in place of pytest-xdist. An
xdist worker imports every test file of its shard before its first test and keeps
all of them, and what their tests left behind, until the end. Here one parent
imports what the files share, once, and forks a child per test file. The child
imports that one file, runs it and exits. On the eight shards of one commit, on
machines with 8 vCPU, the mean shard took 959 s instead of 1,433 s and used at most
6.6 GB of memory instead of 10.8 GB. 477,954 tests ran on both sides, and one of them
had another outcome: a memory measurement that skips itself in a forked child.

- Discovery, hooks, fixtures, markers and reports are the same, and a child looks
  to a test like an xdist worker. Files that share an `xdist_group` never run at
  the same time.
- A test file sees nothing another file left in the process. A file of more than 15
  measured seconds (`SPLIT_SECONDS`) is cut into slices, which run as files do.
- A child that dies fails the test it was running, and the file's other tests run
  in a new child. A file without a result for every test it collected fails the
  run.
- A test that hangs is killed with the processes it started, and what a dead child
  left behind is killed before the file's other tests run. When the run stops early,
  each child has five seconds to end its fixtures.
- On a developer's machine its children claim the same host slots as xdist workers
  (`xdist_budget.py`).
- It needs a Linux that lets it open a file descriptor for a process
  (`os.pidfd_open`), so Windows and macOS keep xdist.
- Undo: set the repository variable `LINUX_TEST_RUNNER` to `xdist`. From the next run
  on, the Linux shards use four xdist workers, as they did before.

`test/test_ci_fork_runner.py` pins each of these.

#### Caching test bytecode on Windows

On the full suite, the step before `Run tests` in `backend-test-windows` runs
`scripts/ci_rewrite_prewarm.py` (an experiment, #39368). Every xdist worker
collects the whole shard and, on a fresh runner, rewrites the asserts of each
test file because no cached pyc exists. The step writes those pycs once, one
process per core (61 at most, where one wait holds no more), with pytest's own rewrite functions, under the cache root the
rootdir conftest sets (`sys.pycache_prefix`), for the test files the shard owns
and every `conftest.py` (the two loaded before the conftest redirects
bytecode, the rootdir one and `test/conftest.py`, are still read from the
in-tree `__pycache__` by a process that starts without the redirect). It parses and compiles source and imports no test
module, conftest or `kiro_crew`, which is what separates it from the serial
`--collect-only` prewarm that measured slower. The step passes
`--compile-product` and then also compiles every `*.py` under the ini's
`pythonpath` (`src`) with `py_compile`, to the ordinary import cache under that
root. The redirected root is empty on a fresh runner, so without this each
worker compiles every product module it imports while it collects (about 3,900
for one shard), and all workers compile the same ones at the same time: on CI a
worker's collection got about 16% shorter (65 s against 77 s). Third-party and
standard-library modules are left to the
workers: a shard imports about a sixth of the installed ones, so
compiling them all costs about what it saves. It does not choose what a shard
collects: pytest's discovery and the plugin still do. It is best effort: it
exits 0 whatever happens, a file it did not cache is rewritten by pytest, and
the reduced, leaf and selected scopes skip it. Bytecode is never restored from
`actions/cache` or committed. The step prints its file count and elapsed
seconds, and a second line for the product modules.
`test/test_ci_rewrite_prewarm.py` proves pytest reads the prewarmed pyc, that an
import reads a compiled product module without compiling it again, and pins
the cache root against the conftest's.

The root conftest's import-time telemetry guard fails the offending module's
collection report on every worker, so pytest/xdist fails the job even when the
shard does not own `test_host_isolation_floor.py`. The process-wide telemetry-off
pin, per-module emitter attribution and recorder reset remain in force; a test
on one shard is not the enforcement point for other shards' collection state.

The union of the ordinary shards, plus the IPv6 lane on Linux, must equal the original
suite, with no duplicates within each OS. Invalid shard options fail as usage
errors. A shard collecting no tests retains
pytest's nonzero exit; it never falls back to the whole suite or reports success.
`loadgroup` still serializes marked tests within a job. Like the former item
split, this is not a cross-runner serialization mechanism. Namespace jobs keep their
own collection, and macOS now file-shards like the two backend jobs, so no job
splits items any more. `pytest-split` stays
installed for `test-durations.yml`'s `--store-durations` recording run and for three
tests that load its plugin directly (`test_ci_pytest_progress.py`,
`test_ci_file_shards.py`, `test_xdist_escaped_failure_guard.py`); what has no consumer
is the `.test_durations` those runs record.

This reduces repeated test-module imports and item collection. It does not avoid
shared conftest/package imports or imports made by another test. Hashing does not
balance duration, and one large test file is indivisible. The eight Linux/Windows
shards, and macOS's four, trade more runner slots and repeated setup for less work per
shard. Keep runner
routing, timeout values and coverage gates fixed when comparing CI runs; report
the shard count alongside queue, collection and execution timings.
Use actual phase timing rather than buffered log timestamps to measure collection.
Full-suite throughput and the five-minute goal require remote evidence, not an
extrapolation from shard count. Full-run coverage combines ordinary shards with
the required IPv6 artifact.

The Linux coverage command retains the `kiro_crew` package-name boundary. It
additionally selects only the crew packaging directory: it contains
source already included in that boundary's reports, but synthetic builder module
names can otherwise lose executed lines depending on import order. Selecting
all of `src/kiro_crew` instead also admits vendored libraries, standalone skill
scripts and container code outside the package-name boundary. No new exclusions
or baseline entries are needed; omit rules, branch measurement and floors stay
unchanged. Combined data can contain both
native separators and POSIX remapped keys: comparisons normalize separators,
while coverage queries use the exact recorded key and reject duplicate identities.

The coverage regression checks nonzero expected lines and equal branch arcs for
an unsharded run and four file shards, including exec variants and both Sage
import spellings. It stages each shard's data outside the active `.coverage.*`
glob, which pytest-cov erases at the next run's start. Variants compiled with the
original filename contribute to that file's coverage; this is not proof that each
recorded line ran in the unmodified variant. Whole-suite coverage and baseline
graduations still require the resulting CI artifact.

Rollback: replace the plugin and `--file-shards` / `--file-shard` flags in the
four matrix invocations with the previous `--splits` / `--group` flags. No
infrastructure, worker-count or privilege change is needed.

### Required native IPv6 tests

`ipv6_required` marks only tests whose native loopback contract needs `::1`.
The ordinary Linux shards exclude this marker in every invocation, including
hosted fallback, frontend-only scope and leaf gates/repeats, and `backend-test-ipv6`
runs the marked population on Linux instead: the fleet's Linux containers are not
relied on for `::1`. The ordinary Windows shards run it themselves. Every Windows
runner they can land on has `::1` with no network or privilege setting changed; on
the fleet, both `platform_compat` cases passed three times in a row on 2026-12-24, on
Windows Server 2022. A separate Windows job spent about two minutes on those two after
a median wait of 68 minutes for a runner. A run with no Windows shard, or whose Windows
scope leaves out their files (a frontend-only diff), does not run them on Windows. Local pytest
has no default marker filter; macOS keeps its existing hosted selection.

The Linux job names three files, and runs one node from each: the IPv6 parameter of
`test_native_tcp_peer_identifies_client_process_not_server`,
`TestFindListeningPidsErrors.test_windows_finds_real_ipv6_loopback_listener`, and
`test_a_localhost_paste_reaches_a_listener_bound_to_ipv6_loopback_only`. That list is
the job's own, not an inventory of the marker: the shards exclude every marked test, so
a marked test in another file runs in no Linux job until its file is named there. The
third node was missed that way from 2026-11-14 to 2026-12-24.
The IPv4 peer parameter and mocked IPv6 tests stay in the ordinary Linux shards. The listener test keeps its Windows-only
platform guard. A failed native bind fails the two `platform_compat` nodes. The relay
node skips on it, which the Linux job's report check refuses.

The Linux lane asserts exactly three reported cases, of which only the Windows-only
listener skips. It always runs this bounded population, even
on frontend-only diffs, and repeats it three times on leaf-test diffs. Ordinary
leaf corpus gates still run once. The collection contract compares actual pytest
nodes before routing with the disjoint ordinary-plus-IPv6 union on Linux and with
the ordinary shards alone on Windows, and verifies the affected files' shard owners.

Full-run Linux IPv6 coverage uses exactly the ordinary shards' two package names
and two bounded directory selectors. Windows remains trace-free. Frontend-only
and leaf runs remain coverage-free. The IPv6 lane and the kernel lock owner
lane make the same `scripts/ci/coverage_core.py` call as the ordinary shards, so
all three record lines only on a pull-request run and branch arcs on a
merge-queue run or a push: `coverage combine` stops on a mix of the two. Coverage Gate reads the
line rate and the per-file line verdict, which both kinds of data carry; the
combined report has no branch columns on a lines-only run. Neither variable is
set in an `env:` block, where an expression can evaluate to an empty string that
coverage.py refuses. Coverage Combine needs both test lanes and
explicitly downloads `coverage-ipv6`, separate from `coverage-shard-*`; it refuses
a missing `.coverage.ipv6` before combining. Coverage Gate always requires the
IPv6 lane to succeed, including reduced and leaf runs. Failed, skipped or
cancelled upstream jobs cannot silently satisfy the gate. Floors, baselines,
omit rules and measured source boundaries stay unchanged. Local node and coverage
union tests do not establish hosted OS execution or remote artifact delivery.

### Linux and Windows CodeBuild migration

All eight `backend-test` shards use `linux_runner_large`; all eight
`backend-test-windows` shards and `backend-test-windows-fail-closed` use the
centrally resolved large Windows label. `e2e-boot-matrix` maps its Linux and
Windows legs to those outputs without changing `matrix.os`, names, timeouts or
artifact names. `backend-lint` uses large on the fleet. The formatter gate runs
`scripts/bounded_black.py` on every runner -- fleet, GitHub-hosted and local --
with at most eight workers regardless of the native pool size; the CI step does
not set `BLACK_NUM_WORKERS`. Hosted runners originally kept Black's native CLI and
default pool, and every fork PR's lint job then died mid-step with exit 143 after
6-9 minutes ([#13689](https://github.com/kirodotdev/KiroCrew/issues/13689)):
`ubuntu-latest` installs the compiled Black wheel, whose per-worker retention is
the same failure the fleet measured, and the hosted VM has no cgroup cap
(`memory.max: max`, 16 GB host), so the runner itself was torn down instead of a
worker being OOM-killed. Recycling costs about 1.6x native wall time on four
cores; more workers than cores do not shorten it. `scripts/ci_black_diagnostics.py` runs the gate
once, preserves its failure status and stderr, and records bounded cgroup readings
and child peak RSS. Worker count alone does not bound retained formatting trees:
[the env-only two-worker fleet run](https://github.com/kirodotdev/KiroCrew/actions/runs/35417525930/job/105829161045)
reached its 15,032,385,536-byte cgroup limit and incremented `oom_kill` from zero
to one before the recycling wrapper existed. Retirement after one file is what
bounds retention, so a worker's own peak does not grow with the pool and the
ceiling is set for wall time rather than for that accumulation.

The wrapper adapts the pinned native Black CLI to one file per spawned worker.
Native discovery, configuration, exclusions, caches and AST checks remain intact.
On Linux its launcher and workers have a 2 GiB per-process address-space ceiling;
local macOS and Windows retain recycling without that Linux-only ceiling. Incomplete
reports, cancellation, worker failures and launcher exceptions return 123, never
a partial formatting verdict. Per-process limits do not bound the whole job's
cgroup usage or guarantee that every future input fits. The repository-owned
pre-push gate runs `scripts/check_black_formatting.py` directly, with at most 4 threads. Ratchet
scope, graduates and prune-only baseline refresh remain unchanged.
`bundle-size` uses large for its 6 GiB heap.
Shard ownership, coverage selectors and floors stay unchanged. Five stale Windows
expected-failure entries are removed only after their six Bash syntax cases pass;
syntax checks select native Git Bash on Windows and Bash on POSIX. Recency tests
control module-local clocks, and purge tests evaluate real activity against an
explicit clock without relaxing future-time or retention refusals. Device-name
refusals check actual directory entries and write attempts, not `CON.exists()`.
Cache tests control both directory and file mtimes and retain real mutation checks.
These test preconditions do not promise production ordering under tied clocks.
The Linux test commands route only `ipv6_required` items to the IPv6 lane described above.
This is one migration being validated, not eight already-proven shards
or a rollout conditional on three green canaries.
On CodeBuild the only remaining fan-out bound is the CodeBuild account concurrency, which is a per-compute-type quota rather than one account-wide number: each operating system and instance size (Linux or Windows, Medium or Large) has its own ceiling, so read the live quota in the fleet's account before reasoning against a number. Most routes draw on Linux/Medium; the routes that add `instance-size:large` (the `ci.yml` and `build.yml` resolvers, `codeql.yml`'s `analyze` and `python-next.yml`'s `tests`) draw on Linux/Large. Every Windows route draws on Windows/Large. `ci-runner-watchdog.yml` already treats saturating it as a known state.

The CI workflow requires this repository, a push, a merge-group event or an
`opened`/`synchronize` same-repository PR event, and
`contains(fromJSON(vars.CODEBUILD_ACTOR_IDS || '[]'), github.actor_id)`.
A `merge_group` run's actor is the person who queued the pull request, so the
same list admits it without a new entry.
Other PR activities (reopens, ready-for-review, labels and edits) stay off the
fleet even for an admitted actor, and the `changes` resolver sends their Linux
consumers to the `kirocrew-runners` group instead. The check reads
`github.actor_id`, which names the
account that triggered the event, never the accounts that pushed the commits
on the head, so the gate does not prove who supplied the head code. On
`synchronize` the actor is the account that pushed the newest commit, and on
`opened` the account that opened the pull request. In both cases a
same-repository branch can also carry commits pushed by a write-access account
the list does not carry, such as a collaborator added after the list was last
synced or an automation account: a listed account can open a pull request on
an unlisted account's branch, and that head runs on the fleet. This residual
exposure is accepted, on the reasoning that a listed account that pushes to a
branch or opens a pull request on it is submitting that branch for CI. The
admitted scope stops at those two events so that reopening, marking ready,
labelling or editing, which a listed account can do on any same-repository
pull request it never pushed or opened, does not also start that head on the
fleet. The cost of the exclusion is that `ci.yml`'s Linux matrix runs those
activities on the `kirocrew-runners` group, whose minutes are billed. Fork pull
requests never reach the fleet either way, and take that same group. The
same restriction applies to every inline PR route and both platform resolvers.
The same actor check covers the existing inline routes, including every
unconditional Fast Gate. Pages and the main ratchet audit also admit manual
runs from listed actors. The four non-agentic code-review checks
(`autosde-rules`, `inclusive-language` and `sast` in `code-review.yml`,
`pr-hygiene` in `pr-hygiene.yml`) use the PR route; the merge-conflict label job
and the reusable wheel/dependency-audit jobs use the fleet only for push events, keeping scheduled and manual callers
off it -- on the `kirocrew-runners` group in this repository, and on
`ubuntu-latest` in a fork, which cannot reach that group.
Their permissions and triggers are unchanged. `sast` alone changed its steps:
it dropped its job container and installs the pinned Semgrep on the runner.
Sensitive Change Review uses the fleet on every `pull_request_target` event,
not just `opened`/`synchronize`: it checks out only default-branch scripts and
runs no PR code, so the head-code exposure above does not apply.
PR Readiness uses the same reasoning on its `pull_request_target` runs, about
2,500 a day, with the fork check on `github.event.pull_request.head.repo.full_name`.
Its `workflow_run` runs stay hosted: they carry the `in_progress` merge-guard
hold, and a hold stuck on a fleet runner would leave a green verdict up over a
re-running lane. Its `workflow_dispatch` runs stay hosted too: that payload
names no head, and the sweep dispatches as github-actions[bot], which is not
listed. So a lost fleet runner never leaves the required status unpublished or
stale: the hosted hold and sweep paths still land.
It needs no fleet setup step: the image ships gh, python3 and coreutils, and
the readiness step tests pass on the image's jq 1.6.

The repository variable is a JSON array of string actor IDs matching the fleet
webhook filter. The maintainer changing either fleet project's actor filter owns
updating `CODEBUILD_ACTOR_IDS` in the same operational change and verifying that
both projects and the routing mirror agree before declaring that change complete.
Missing/empty membership routes to hosted; a fork PR stays
hosted even when its actor is admitted. A merge group is different in kind
from a pull request and is routed like a push: by ruleset construction it holds
only a head that a maintainer approved at that exact commit (the queue admits
nothing that fails the `protected-branches` rules), it cannot be amended once
queued, and it is the very tree that lands on `main` -- where the push run
executes it on the fleet -- minutes later. The fork fence exists for code
nobody has approved; a merge group cannot carry any. The people who can queue
a fork's code (maintainers, who can also push it to `main` directly) are the
same people the fleet already trusts. Every output consumer has a hosted
fallback. Removing the variable routes all these jobs back to hosted on new
runs, without changing tests or AWS resources. It does not reroute an already
queued job. The independent webhook filter remains necessary: routing is not a
credential boundary against a contributor who edits a workflow.

The existing projects were reported verified with Linux `standard:7.0` and
Windows `windows-base:2022-1.0`, MEDIUM defaults, no project environment
variables, privileged mode off, no reserved fleet, and matching actor filters.
The Windows label adds only `instance-size:large`; it invents no image override.
These manually managed resources still need reproducible infrastructure source;
this repository change grants no AWS permissions and provisions no resources.

Linux setup actions retain the runner identity. `run-as-runner` then hands only
the workspace to the test user and supplies jq 1.7.1, lsof and toolcache libpython
resolution. The root-owned runner temp is sticky 1777, never recursively chowned;
file-command files remain unwritable by the test user. Tests and shard coverage
staging use ci-shell; scope selection keeps the default shell because it writes
`GITHUB_OUTPUT`. Hosted uses a bash passthrough. The boot matrix selects its
shell in job-level `defaults.run` from `matrix.os`; step-level shells are literal.
Dependency installation explicitly uses bash under the runner identity before
ci-shell is provisioned. Before Bash starts, the CodeBuild boundary resets only
inherited SIGINT ignore state; UID/EUID and other signal dispositions are unchanged.
It verifies the existing `/dev/shm` is tmpfs and designates it only for the two
kernel-owner lock tests. Those fixtures create private temporary homes and remove
them afterward; ordinary tests retain their normal temporary directories. No mount,
permission or file-command ownership is changed. Overlay inode mismatch was measured;
tmpfs fixes that identity mismatch but does not guarantee dead-acquirer visibility.
The ordinary orphan test observes the live acquirer before releasing and reaping it,
then independently verifies continued flock contention and complete inode-matched
kernel records. Only a positively observed blank/owner-0 record with no named-owner
record permits the existing honest unknown-owner refusal. Read errors and conflicting
records fail; a production lookup returning `None` alone never selects that branch.

The permanent hosted exception `backend-test-kernel-lock-owner` runs the same live-
holder and orphan cases on an uncontainerized hosted runner, with no designated
lock root and `KIROCREW_LOCK_OWNER_STRICT=1`. It requires the exact dead acquirer, rejects
environmental returns, and validates both JUnit identities with zero skips or failures.
The ordinary fleet still runs both cases. Full-scope coverage uses the same four
selectors, uploads `coverage-kernel-lock-owner`, and requires
`.coverage.kernel-lock-owner` before combining alongside the shards and IPv6 data.
Coverage Gate requires the strict lane's success in full and leaf scopes; on a
frontend-only diff the lane is skipped by design and Coverage Gate accepts exactly
`skipped` there (any other result still fails closed). Outside those two cases,
missing artifacts or failed, cancelled or skipped execution cannot satisfy it.
Native hosted and fleet success must still be established by actual CI logs.

The boot matrix uses the same
boundary on Linux, where its rich fixture asserts a named namespace refusal
when the real backend is unavailable rather than skipping the test.

Windows checkout is followed by a CodeBuild-only inventory using system
PowerShell, before setup-python/setup-uv and default-pwsh run steps. It reports
installed shells/tools, memory and selected paths, verifies installed pwsh and
native Git Bash (not the System32 WSL launcher). Bash receives only the command
token `uname`; PowerShell requires a successful exit and exactly one native
MINGW/MSYS result. This avoids both nested argument quoting and a BOM prefixed
to a stdin script. The composite then
uses the repository-pinned setup-node action to provide Node 24 on CodeBuild only.
The measured image's Node 20 was below the required floor.
After dependency setup, hard probes require Python 3.12, Git, uv, jq and Node
at the supported floor, exact token-user file ownership, owner-only ACL
application, file symlinks, rename and cleanup under workspace and runner temp.
Owner errors include both SIDs. gh is not required because backend tests stub
its calls. Probes touch only disposable files and log no environment dump or
credentials. Hosted setup and test behavior is unchanged.

The reusable Linux boundary has one eight-way shard measurement:
[run 35374412954, job 105696454897](https://github.com/kirodotdev/KiroCrew/actions/runs/35374412954/job/105696454897)
reports 12,998 passed, 42 skipped and 5 xfailed in 473.89 seconds. It does not prove
all eight shards, Windows image capabilities, Black with the new worker cap, or
service cleanup. Retain each newly executed job's log/progress artifact, compare
counts against its hosted population, verify coverage combine/gate, and confirm
build termination and runner deregistration. Linux local tests cannot establish
native Windows or CodeBuild lifecycle facts. Task Scheduler pod boot, interactive
installer, namespace E2E/sandbox, release and GUI jobs remain outside this migration
pending real container proof or infrastructure approval.

Neither CodeBuild image ships a runner tool cache, so an unseeded `setup-node`
step there resolves its bare major through `actions/node-versions`' manifest --
one authenticated `api.github.com` call per step, per run, against the same
`GITHUB_TOKEN` hourly budget the fleet's other calls share. The composite
`.github/actions/seed-node-tool-cache` runs before `setup-node` in `ci.yml`'s
CodeBuild-routable jobs, in `crew-sdk.yml` and `crew-ui.yml`, and inside
`setup-windows-tests`; the CodeBuild-routed
`setup-node` steps in `build-wheel.yml`, `build.yml`,
`dependency-vulnerability.yml`, `main-ratchet-audit.yml` and `pages.yml` are
not seeded and still make that call. Where it runs, on
`runner.environment == 'self-hosted'` it reads the newest release of the major
from nodejs.org's `index.json`, verifies the tarball against nodejs.org's
`SHASUMS256.txt`, and unpacks it into `RUNNER_TOOL_CACHE/node/<version>/<arch>`
with the `<arch>.complete` marker `@actions/tool-cache` looks for. `setup-node`
checks that directory before the manifest, so its log then reads `Found in
cache @ ...` instead of `Attempting to download 24...`. On GitHub-hosted
runners the composite does nothing. It changes no pin: the version input must
match the following `setup-node` step, an authoring obligation that no test
checks, and `test_node_version_pins.py` governs the `setup-node` pins
themselves.

`setup-python` has the same gap and a larger cost: a miss there reads
`actions/python-versions`' manifest with two authenticated `api.github.com`
calls (the repository tree, then the manifest blob). The composite
`.github/actions/seed-python-tool-cache` runs directly before every
`setup-python` step of a job whose `runs-on` can name a CodeBuild project,
with two exceptions, whose jobs still make the two calls each. In
`fast-gate.yml` that workflow's own contract (`test_fast_gate_barrier.py`) puts
`setup-python` directly after the checkout. In `security-scope-review.yml`,
`validate` and `adjudicate` judge a pull request with programs read from its base:
`validate` checks out the merge ref, where the seed would be the pull request's own
copy running ahead of those programs, and `adjudicate` checks out the base, which
can predate the action. In a workflow
another repository can call (`workflow_call`), the checkout is the caller's
tree, which does not hold the action, so there the seed step carries `if:
github.repository == 'kirodotdev/KiroCrew'` and is skipped before the action is
loaded. On
`runner.environment == 'self-hosted'` it looks up the runner (OS, OS version,
architecture) and the requested version in `python-versions.txt` beside it,
downloads that row's archive -- the release asset `setup-python` itself would
download -- without a token, checks it against the row's SHA-256 before
opening it, and runs the archive's own installer, which writes
`RUNNER_TOOL_CACHE/Python/<version>/<arch>` and the `<arch>.complete` marker.
`setup-python` then logs `Successfully set up CPython` with no `Version 3.12
was not found in the local cache` line before it. A SHA-256 mismatch fails the
job with nothing unpacked. Any other stop (no row for the runner, an install
already present, a failed download, an installer that fails) prints one
`::warning title=seed-python-tool-cache::` naming the reason and leaves
`setup-python` to install Python as it does without the seed, so a lost saving
is visible in the log and never a new failure. On GitHub-hosted runners the
composite does nothing. The version a runner gets is the row's until the row
changes: a new upstream patch release reaches CodeBuild jobs only when
`python-versions.txt` is updated (new version, URL and SHA-256 together).
`test_ci_seed_python_tool_cache.py` derives the seeded steps from `runs-on`,
holds each to the seed, its version and a checkout that contains the action,
holds the Fast Gate jobs and the two scope-review jobs to carrying no seed,
checks the table against every version those steps request, and runs the Linux
step against a fixture archive.

#### The smaller lanes on the fleet

An admitted run's jobs take the fleet when their token is read-only, they hold no
cloud credential and they need nothing a container lacks. Beyond the lanes above,
these carry the route:

| Job | Fleet runner | Off the fleet, unchanged |
|---|---|---|
| `denial-differential.yml` `denial-differential`, `security-scope-review.yml` `adjudicate` | Linux default, Windows large; the macOS leg has no fleet route | the platform's larger-runner group, hosted in a fork |
| `ci.yml` `new-test-stability` | Linux large, Windows large, under 100 changed files | the platform's larger-runner group, hosted in a fork |
| `security-scope-review.yml` `diff` and `validate`, `adoption-pin-verify.yml` `verify`, `python-next.yml` `sweep` | Linux default | the group, hosted in a fork |
| `python-next.yml` `tests` | Linux large | the group, hosted in a fork |
| `client-py.yml` `test` | Linux default | `ubuntu-24.04` for Python 3.10; the group, hosted in a fork, for 3.12 |
| `ci.yml` `wheel-engine-real-venv`, `crew-sdk.yml` `typescript` and `rust`, `crew-ui.yml` `typescript`, `codeql.yml` `docs-only`, `merged-readiness-audit.yml` `audit` | Linux default | `ubuntu-latest` |
| `channel-slack-rs.yml` `check` (Linux leg) and `parity` | Linux default | `ubuntu-22.04` |

Each expression is the fleet's admission in front of the destination the job had
before, so a run the fleet does not admit lands where it landed.
`test_ci_fleet_routing_expression_parity.py` pins every expression whole, and
`test_ci_additional_fleet_routes.py` evaluates each one over admitted and
non-admitted runs. Every workflow in the table is in the watchdog's
`WATCHED_WORKFLOWS`.

Both CodeBuild projects end a build 60 minutes after it starts, whatever the job's
`timeout-minutes` says, and leave a build queued for at most 60 minutes. A job whose
length can pass that needs a bound in its route or stays off the fleet.
`new-test-stability` runs each changed test file three times, and about 400 files
need about 96 minutes on Windows, so its route also requires
`github.event.pull_request.changed_files < 100`.

A job that keeps its steps as root does so because it writes `GITHUB_STEP_SUMMARY`
or runs nothing that behaves differently for root. `new-test-stability`,
`wheel-engine-real-venv`, `python-next.yml`'s `tests`, `crew-ui.yml` and
`channel-slack-rs.yml`'s `parity` hand over to `run-as-runner`. `crew-ui.yml` has a
test that skips itself for root, and `parity` starts a Python child with a scrubbed
environment, which finds the toolcache libpython only after that action registers it.
A job that clones full history takes `filter: blob:none` and a limit of at least 20
minutes.

The fleet had room for these lanes when they moved. On 2026-12-23 at 20:45 UTC, on a
busy afternoon, 114 Windows and 202 Linux builds were running. Of the last 600 builds
in each project, the median waited 0 seconds for a machine. The longest waits were
413 seconds on Windows and 10 on Linux. Read the live quota and these waits again
before adding a heavy lane.

These pull-request jobs stay off the fleet, each for a reason of its own:

- `issue-gate.yml`: its comment keeps it on a hosted VM that carries no fleet
  credential.
- `bench-render`: its render budgets were measured on `kirocrew-linux-4-core`.
- `backend-test-ipv6`, `backend-test-kernel-lock-owner`, `backend-test-sandbox`,
  `backend-test-browser`, `e2e-private-namespace`, `pod-boot-windows` and
  `build-windows-installer`: an IPv6 stack, an uncontainerized VM, a browser's libraries, user namespaces, Task Scheduler or an
  interactive desktop.
- `linux-packaging`, `docker-smoke.yml`, `crew-image-build.yml`,
  `build-vendored-libllama.yml` and `helm-chart-ci.yml`: a Docker daemon.
- `merge-queue-readiness.yml`: it can poll for longer than a build may run, and the
  queue's required check must not wait on the fleet it reports about.
- `build-ffmpeg-decoder.yml`: it builds the decoder binaries a release ships.
- `security-scope-review.yml` `generate` (a Bedrock credential and a write fence
  spelled for the hosted path) and `publish`, and every other job with an OIDC
  token, a secret or a write permission.

Rollback needs no AWS change: set Linux resolver outputs to `ubuntu-latest` and
Windows to `windows-latest`, and return the two direct routes (`changes` and
`await-fast-gate`) to hosted; an individual consumer can instead use its hosted
label. Boot-matrix rollback restores `runs-on: ${{ matrix.os }}`. A smaller lane
rolls back by deleting its fleet clause, which leaves the destination in the table
above. Keep the test
arguments and coverage unchanged. A rejected webhook leaves a job queued before
its timeout starts; diagnose or roll back rather than raising that timeout.

### Larger runners for the review lanes and CodeQL

Some `runs-on` sites draw on the `kirocrew-runners` larger-runner group by
`group:` rather than `ubuntu-latest`, and others reach it conditionally by label
(the label-route sections below name them, along with the matrix legs in
`denial-differential.yml` and both scope lanes covered with
them). Every one of them can land on the group's cap, which is what
**Capacity** below is about. `ci.yml`'s `changes` resolver reaches the same group
a third way, conditionally and by label, and is treated separately throughout
this section because one resolver output fans out to many consumers: see
**One site cannot use the group** below.

The sites that target the group with `group:` are, by workflow:

- the fork review lanes: `fork-opus-review`, `fork-gpt-review`,
  `fork-first-principles-review`, `fork-design-review`, `fork-ux-review`, and
  the credentialed jobs of `fork-security-scope-review` -- `generate`,
  `validate` and `publish`
- the same-repo review lanes: `codex-review`, `claude-review`,
  `first-principles-review`, `design-review`, `ux-review`
- `docker-smoke.yml`, both jobs
- `release.yml`: `version`, `release-candidate-tests`, `resolve-promotion`,
  `stable-gate`, `github-release`, `record-promotion`,
  `record-stable-promotion`
- `release-lts.yml`: `version` and `release-candidate-tests`
- the publish jobs: `publish-linux.yml`'s `publish-linux`,
  `publish-windows.yml`'s `publish-windows` and `publish-installer.yml`'s
  `publish-installer`
- the fork helpers: `fork-internal-content-scan`, `fork-pr-description`'s
  `describe`, and `fork-workflow-guard`'s `guard` and `strip-stale-override`
- the scheduled checks: `ci-runner-watchdog.yml`'s `watchdog` and
  `merge-queue-ruleset.yml`'s `check`

A change that adds or removes a site edits that workflow's own entry and its own
subsection, never a shared total. Do not reintroduce one: a total in prose is
checked by no test, so it drifts, and every concurrent change to this section
collides on it.

**Why those release jobs.** They are the release path's coordination jobs,
and they are here for capacity rather than isolation. A fleet route is gated on
the actor appearing in `CODEBUILD_ACTOR_IDS`, so a tagger outside that list
lands on the shared standard pool, and the tagger rotates with the on-call;
`version` is the job every other release job `needs`, so its queue is the whole
release's queue. The group makes that time independent of who cut the release.
Widening the actor list is not the alternative: the AWS webhook's actor
admission is a security boundary, and routing is not. `release-lts.yml`'s two
are the same jobs for an `lts-v*` tag. The publish jobs are on the same latency
ground: `nightly.yml`, `release.yml` and `release-lts.yml` call
`publish-linux.yml` and `publish-windows.yml` to put a build on the CDN, and
`publish-installer.yml` runs on a `cli.sh` push to `main`. Those two callees
take `group:` although a fork can start `nightly.yml`, because each job's `if`
needs the `CLI_DIST_BUCKET` and `CLI_CDN_BASE` variables, which a fork does not
carry, so there it skips rather than asking for a runner; `publish-installer`'s
`if` requires this repository. None of these jobs runs on `pull_request`, so
they add nothing to the group's PR-time occupancy. `release-candidate-tests`
is the one matrix among them: eight backend shards at `max-parallel: 4`, so one
candidate holds up to four of the group's runners at once until its shards
finish, on every LTS tag and on `release.yml`'s `insider` channel.

**Why the scheduled checks.** `merge-queue-ruleset.yml` stays off the fleet
because a schedule names no collaborator for its actor admission, and
`ci-runner-watchdog.yml` because it watches the fleet-routed workflows: a fleet
route would put it in its own watch set, where an orphaned watchdog cannot
unstick itself. Each job's `if` requires `github.repository ==
'kirodotdev/KiroCrew'`, so a fork never starts it, which is what lets both take
`group:`. Neither readiness workflow reads either, so neither holds a merge.
The watchdog is the steadier draw -- every ten minutes and on every `Fast Gate`
completion -- and its non-cancelling concurrency group keeps it to one runner
at a time.

**Why the fork helpers.** They carry the fork review lanes' obstruction below:
fork work cannot reach the CodeBuild fleet, so the shared standard pool is the
only alternative to this group. Two of them can hold a merge --
`fork-internal-content-scan` posts the verdict `pr-readiness.yml` reads on a
fork pull request, and `fork-workflow-guard` posts a fork pull request's own
check-run.

**Before moving a NEW site here, check two shapes that cannot reach the group
at all.** It is org-scoped, so a personal fork -- which sits outside the org --
can never obtain a runner from it, and a job that asks for one queues until the
24-hour timeout instead of running. The first shape is a lane a personal fork
can START, by `pull_request`, `workflow_dispatch` or `issues`: that is why
`nightly.yml`, `gui-user-test.yml`, `issue-summary.yml`, `issue-triage.yml`,
`build-desktop.yml` and `build-ffmpeg-decoder.yml` reach this group only through
the repository-conditional label described next, never through `group:`. The second is a reusable workflow
another repository calls, because the callee's `runs-on` runs in the CALLER's
context -- `internal-content-scan.yml`'s header promises any org repository can
call it at "no repo-specific configuration". Both shapes bar the `group:` form
only. A label inside a `github.repository == 'kirodotdev/KiroCrew'` conditional
degrades to the hosted image wherever the group is unreachable, which is how the
fleet-fallback sites, the PR-time sites and the matrix jobs below
reach it. The fork helpers
pass both tests outright, each carrying an `if` requiring
`head.repo.full_name != github.repository` that is false inside a fork, which is
why they took the `group:` form.

**This test governs what may be ADDED; it does not describe what the group
already holds.** Several of the sites listed above can be started by a
personal fork: the same-repo review lanes and
both `docker-smoke.yml` jobs all fire on `pull_request` with no head-repository
check, and `release.yml`'s and `release-lts.yml`'s jobs start on a `v*` or
`lts-v*` tag push, which a fork owner can make in their own fork. None of them
was admitted under this test, and their fork-side queueing is accepted, on the
same ground as the fork helpers' own narrower gap (a pull request opened from
a third repository INTO a personal fork does start them): the stall is
confined to that fork, where its owner can cancel it, and no upstream gate or
merge is affected. Do not read their membership as evidence that a
fork-startable lane is eligible.

**Why the fork lanes, and why their spend is permanent.** Fork work cannot move
to the CodeBuild fleet, and the obstruction is structural rather than unfinished
work: registering a CodeBuild-hosted runner needs a GitHub App installation
credential carrying `Administration:write`, so no such project can hold a
zero-permission role, and the `workflow_job` webhook payload carries no fork
indicator (`head_branch` and `head_sha`, never `head_repository`), so the AWS
side cannot filter fork work out. Every fork pull request therefore goes to a
hosted runner by design, which makes a larger runner the only capacity source
that can take it.

A larger runner satisfies these lanes' isolation requirement the same way
`ubuntu-latest` does. It is GitHub-managed and ephemeral, and the runner itself
carries no AWS role, CodeConnections connection or App installation credential,
so it cannot reach the signing keys or the CDN bucket. Each review job still
obtains the same short-lived, Bedrock-only OIDC credential it obtained on
`ubuntu-latest`, through the same `id-token: write` and
`secrets.AWS_BEDROCK_ROLE_ARN` it used there; moving the job does not widen,
narrow or re-scope that credential.

**Why CodeQL is not on this list.** It is the largest single editable `runs-on`
in the repository, and its load is permanent: GitHub's CodeQL default setup,
which this workflow replaced, is off, so there is no second scan to fall back
to. That size is why it takes the CodeBuild fleet on an admitted actor's push
or `opened`/`synchronize` pull request instead, and the fleet-fallback label
below on every other event -- the weekly schedule and a manual dispatch carry no
fleet-eligible action, and the schedule carries no live collaborator actor for
the AWS webhook to admit either. The label reaches the same larger-runner
definition the `group:` form reached, and names it specifically where the group
would dispatch to any member. It also closes this lane's share of the
fork-startable gap described above: in a personal fork the expression degrades
to `ubuntu-latest` rather than queueing against a group that fork cannot reach.

**The fleet leg takes `instance-size:large`, because the default compute does
not hold this scan.** A CodeBuild `BUILD_GENERAL1_MEDIUM` is 4 vCPU and 7 GB,
and the `javascript-typescript` extractor does not fit in that: on the 16 GB
runner this lane leaves, its own log reports `Memory for TypeScript process:
7284 MB, and 400 MB reserve`, so one process sizes itself above a MEDIUM
container's entire 7,168 MB. The `codeql-action` scales that figure from
detected memory rather than failing outright, but the TypeScript compiler's
heap requirement scales with program size, not with what the host has, so a
MEDIUM leg would be expected to die during extraction with no query error.
`instance-size:large` is 8 vCPU and 15 GB: essentially the memory this lane has
today, and twice the CPU. The size also matters for wall time: at the default
size the `python` leg ran about three and a half times as long as on the
hosted group, over half of the job's `timeout-minutes: 60`.

The size suffix is the same one `ci.yml` and `build.yml` emit from their
resolvers, and `codeql.yml` is the first INLINE routing constant to carry it.
`test_ci_fleet_routing_expression_parity.py` derives
`_CANONICAL_ROUTING_EXPR_LARGE` from `_CANONICAL_ROUTING_EXPR` by substituting
the label alone, so the two forms cannot differ in anything but the suffix and
a change to the shared policy reaches both. Its three builds per run draw on
the Linux/Large ceiling it shares with the `ci.yml` and `build.yml` large legs,
not on the Linux/Medium one most routed lanes use.

**Every review lane moved here can hold merges, so treat any stuck run as an
immediate rollback.** (The label-routed fallbacks below hold one as well
wherever a readiness workflow reads their workflow: `codeql.yml`'s `analyze`
sits in the per-lane loop named next, and so do `code-review.yml`'s three,
`pr-hygiene.yml`'s one, `internal-content-scan.yml`'s `scan` through
`internal-content-scan-gate.yml`, `ci.yml`'s `changes` and `await-fast-gate`,
`fast-gate.yml`'s three and `build.yml`'s two; of their workflows,
`merge-queue-readiness.yml` polls the content-scan gate, `ci.yml`,
`fast-gate.yml`, `build.yml` and `main-ratchet-audit.yml`. The rest hold no
merge; the rollback rule still covers them. `pr-readiness.yml`'s own
`readiness` job holds every merge -- see **PR Readiness reaches the group by
LABEL** below, and roll that one back first.)
`pr-readiness.yml` resolves them all through one per-lane loop:
`claude-review.yml`, `codex-review.yml`, `design-review.yml`, `ux-review.yml`,
`first-principles-review.yml` and CodeQL sit in `workflow_specs` on the
same-repo path, and on a fork pull request the fork lanes are read as
check-runs, where a verdict that has not posted yet counts as pending. A job
waiting for a runner is therefore recorded as pending rather than skipped --
SKIPPED is a resolved answer, which is what `codeql.yml`'s comment about a
skipped `Analyze` job refers to -- so it keeps the required `PR Readiness`
status pending and holds every merge for up to the 24-hour queue timeout.
CodeQL has no second scan to fall back to either, since GitHub's default setup
is off. If the group does not admit the repository, or is at its
`maximum_runners` cap, restore `runs-on: ubuntu-latest` on the affected line at
once rather than waiting to see whether the queue clears -- for any
group-targeted site. The fleet-fallback label sites below, CodeQL among them,
are covered by the same rule but have their own recipe, since a whole-line
replacement there would take the fleet route out with it; the PR-time label
sites take the plain replacement, since they carry no fleet route to preserve;
and among the `ci.yml` label sites, the single-OS lanes take the plain
replacement while the matrix lanes go back to
`runs-on: ${{ matrix.os }}`. The `changes` resolver is rolled back in its own
step rather than on a `runs-on` line; see **One site cannot use the group**
below.

**Nothing gets faster.** A public-repository `ubuntu-latest` is already 4 vCPU
and 16 GB, and `kirocrew-linux-4-core` is the same CPU and memory with roughly
ten times the disk, so job durations should not move; only queue position does.
Larger-runner minutes are billed even on a public repository, where standard
runners are free and unlimited, so this trades a free-but-queued resource for a
paid-but-unqueued one drawing on a separate ceiling.

Each site targets the **group**, not the `kirocrew-linux-4-core` workflow label.
Both forms work, since a larger runner is automatically assigned a label
matching its name, but this definition has already been renamed once (from
`kirocrew-release-4-core`) and a group reference survives a rename where every
label reference would break simultaneously. The group must stay Linux-only:
group targeting dispatches to any available runner in the group, so adding a
Windows definition to `kirocrew-runners` would make every one of these jobs
eligible to land on Windows. A Windows definition belongs in its own group,
which is where `kirocrew-runners-windows` holds the one below.

**Three cross-platform matrix jobs reach these runners by LABEL instead.**
`denial-differential.yml`'s `denial-differential` and the `adjudicate` job of
both scope lanes -- `fork-security-scope-review.yml`'s and
`security-scope-review.yml`'s -- each run one Linux, one macOS
and one Windows leg off `os: [ubuntu-latest, macos-latest, windows-latest]`.
Their Linux and Windows legs resolve to `kirocrew-linux-4-core` and
`kirocrew-windows-4-core`, dispatched on `matrix.os` in a single `runs-on`
expression -- the shape `ci.yml`'s `e2e-boot-matrix` already uses. In
`denial-differential.yml` and the same-repo scope lane the CodeBuild fleet comes
first ([the smaller lanes on the fleet](#the-smaller-lanes-on-the-fleet)), and these
labels take the runs it does not admit; fork work has no fleet route. `matrix.os`
itself is unchanged, so each job's `name:` renders the same check names and
branch protection is unaffected; `adjudicate`'s per-leg
`scope-report-<matrix.os>` artifact names, which the fold job looks up, are
unchanged for the same reason.

The macOS legs stay on `macos-latest`. A macOS definition does exist
(`kirocrew-macos-m1-3-core`, in its own `kirocrew-runners-macos` group) but no
site in this repository uses it, and it is not the same-hardware swap the Linux
and Windows definitions are: it is a 3-core arm64 runner capped at
`maximum_runners: 8`, so whether a macOS leg runs unchanged on it has to be
measured rather than assumed. Moving one is a separate decision.

These three are the exception to the group-targeting rule above, and the reason
is fork reachability. A runner group belongs to the kirodotdev organization, so a
fork running any of these workflows **in its own repository** cannot reach one, and a
job dispatched to a group that does not admit the repository queues until the
24-hour auto-cancel. A label inside a
`github.repository == 'kirodotdev/KiroCrew'` conditional degrades to the hosted
image there; a group reference cannot. Note this is about a fork running its own
copy, not about a fork pull request against this repository: a `pull_request`
run on a fork PR executes in the base repository, where the group is reachable.
`fork-security-scope-review.yml`'s `adjudicate` carries an `if` that already
skips the commonest fork-internal case -- a pull request whose head repository
is the fork itself -- so on that site the conditional covers only the paths that
remain. The other two carry no such clause. The rename exposure the group form protects
against is real and accepted here; these three sites also break if
either definition is renamed.

A larger runner does not change `adjudicate`'s posture. There it is still a
GitHub-managed ephemeral VM holding `contents: read` and nothing else, with no
AWS role and no App credential, and `fork-opus-review` already pairs
`harden-runner` `egress-policy: block` with this same Linux definition, so the
egress block that contains the fork matcher is unaffected.

**The Windows group has a tighter cap.** `kirocrew-windows-4-core` is capped at
`maximum_runners: 32`, against the Linux definition's 200, so the Windows legs
have far less headroom to spend. Nothing gets faster on either: both definitions
are 4 vCPU and 16 GB, so the **Nothing gets faster** paragraph above applies
unchanged -- only queue position moves, and the minutes become billed ones.

None of the three fires on every pull request, which is what bounds the added
load: `denial-differential` is behind a `paths` filter covering the security
surface and `scripts/deny_diff.py`, and each scope lane's `adjudicate` runs only
when its own `validate` emits `adjudicate=true`, which needs the model to have
written candidates the committed corpus does not already cover. **Measure these
rates from the jobs API filtered on `runner_group_name` before adding another
matrix site**, rather than reading one leg per pull request off the matrix. A stuck leg rolls back the same
way as any other site: restore `runs-on: ${{ matrix.os }}` on the affected line,
which returns all three legs to the hosted images in one edit. On the two sites with
a fleet clause, deleting that clause alone returns them to the groups.

**The fleet-fallback sites reach the group by LABEL instead, because they must
choose at run time.** Some fire on no pull request at all --
`build-wheel.yml`, `dependency-vulnerability.yml`,
`pr-merge-conflict-label.yml`, both `pages.yml` jobs, `ci.yml`'s
`cancel-superseded-run`, whose `if:` is a push to `main`, and
`main-ratchet-audit.yml`'s four jobs (below) -- and the rest are
pull-request lanes, among them `code-review.yml`'s three, `pr-hygiene.yml`'s one,
`fast-gate.yml`'s three, `ci.yml`'s `changes` and `await-fast-gate`, `build.yml`'s `build-wheel` and
`desktop-matrix`, `pr-policy.yml`, `dependency-review.yml`'s `license-gate`,
`macos-on-demand.yml`'s `decide`, `codeql.yml`'s `analyze`,
`security-scope-review.yml`'s `diff` and `validate`, `adoption-pin-verify.yml`'s
`verify`, both `python-next.yml` jobs and
`sensitive-change-review.yml`'s one job (below).
Every one keeps its CodeBuild fleet route and changed only what happens when the
fleet does not admit the run.
A conditional cannot name the group: the fleet's runners are REPOSITORY-level
self-hosted runners and are not members of this organization group, so no single
`runs-on` names both destinations. The rename exposure that group targeting
avoids therefore applies to every one of these lines -- **rename the definition and they
must move with it** -- which is why the expected strings live in one place,
`_GROUP_THEN_HOSTED_TAIL` in `test/test_ci_fleet_routing_expression_parity.py`.

Each of those expressions falls back TWICE, and the second branch is
load-bearing rather than defensive. A run executing in THIS repository takes
the group; a run executing anywhere else -- a fork running one of these
workflows on its own `main`, which `push`, `schedule` and `workflow_dispatch`
all allow -- stays on `ubuntu-latest`, because an organization runner group is
unreachable from a fork and a job asking for a label no runner there carries
waits out GitHub's pending limit before being cancelled. That is strictly worse
than the shared pool, so the fork branch is not optional.
`test/test_ci_additional_fleet_routes.py` evaluates each expression across the
actor, event and repository truth table rather than string-matching it, and
reads the expected non-fleet value off the policy's own expression, so a policy
that moves later is covered without editing the assertion.

**What the first five bought, and what the PR-time lanes cost.** The first
batch fired on no `pull_request` at all, so it added no PR-time occupancy to a
cap the review lanes already compete for; the two reusable ones are called only
by `nightly.yml` and `release.yml`, and neither of those is itself called by
anything. The pull-request lanes do add that occupancy, which is the
whole of what their move trades for: in exchange, a run the fleet turns away
stops landing on the enterprise-shared standard pool.

**What reaches this leg is mostly NOT fork traffic, which is the thing to
measure rather than assume.** The fleet branch admits the `pull_request` actions
`opened` and `synchronize` only, and these workflows subscribe to more than
that: `code-review.yml` adds `reopened`, `pr-hygiene.yml` adds `reopened` and `edited`,
`pr-policy.yml` adds `reopened`, `edited`, `labeled` and `unlabeled`,
`dependency-review.yml` adds `reopened`, `labeled` and `unlabeled`,
`macos-on-demand.yml` adds `reopened` and `labeled`, and `codeql.yml` adds
`reopened` and `ready_for_review`. So every label a bot adds or removes, every
description edit, and every draft marked ready for review, on an ordinary
same-repository pull request from a listed actor, misses the fleet and lands
here. Measured over one 6-hour window on the two workflows carrying
most of it, 317 of 357 such jobs (88%) were same-repository runs on a
non-admitted action and only 40 (11%) were fork pull requests. A merge group
queued by an unlisted actor lands here too.

**Size the added occupancy before adding a site, and size it as concurrency
rather than as a monthly total**, because these lanes fire on the same
pull-request traffic as the lanes already on the group -- their peaks coincide
rather than averaging out. Read it from the jobs API as **Capacity** below asks,
and read each job's REQUESTED labels rather than modelling admission: the runs
API does not expose a run's triggering action, so a model built on the event
alone counts every `labeled` and `edited` run as fleet-admitted and understates
this leg.

`main-ratchet-audit.yml` also fires on no pull request, and its four jobs take
the same label form: the fleet when it admits the run, `kirocrew-linux-4-core`
otherwise, and `ubuntu-latest` only in a fork. It is the one site with a
merge-path hazard of its own. It admits `merge_group`, and
`merge-queue-readiness.yml` polls it on every merge group, treating a queued run
as pending and failing the group closed once its budget runs out.

That hazard is real and it is **not unique to this workflow.** The queue
polls six workflows, and three of them -- `ci.yml`, `fast-gate.yml` and
`build.yml` -- now reach the group on exactly the same leg: a merge group queued
by an actor outside `CODEBUILD_ACTOR_IDS` misses the fleet and takes the group
label. Several `ci.yml` jobs reach it unconditionally already, with no fleet
branch at all. So every merge group already waits on this cap, and moving the
ratchet audit added less merge-path exposure than was already there.

It is still the one site whose tail is pinned by a dedicated assertion rather
than derived:
`test_the_ratchet_audit_route_reaches_the_group_on_its_non_fleet_path` in
`test/test_ci_additional_fleet_routes.py` requires its non-fleet path to take
the group label. Its docstring names the rollback: before a merge queue is
enabled near the group's cap, restore the literal hosted tail on
`_CANONICAL_DISPATCH_MERGE_GROUP_EXPR` (in
`test/test_ci_fleet_routing_expression_parity.py`) and the workflow together, deliberately and in its own change. The direct pin is there because
the truth table alone would not catch it: that table derives its expected value
from the expression under test, so a change editing the constant and the
workflow together carries the expectation along and passes.

**PR Readiness reaches the group by LABEL too, and it is the one site whose own
queueing holds every merge.** `pr-readiness.yml`'s `readiness` job keeps its
CodeBuild fleet route -- a same-repository `pull_request_target` run from a
listed actor -- and changed only what happens when the fleet does not admit the
run, so it carries the same `_GROUP_THEN_HOSTED_TAIL` as the label sites above and the
same rename exposure applies to its line. What sets it apart from the other
pull-request lanes is not the event: it fires on `pull_request_target`, and
it publishes the required `PR Readiness` status itself rather than being polled
for one, so when it queues there is no other lane to be waiting behind.

It is also the busiest site on the cap. A representative weekday half-hour saw
585 runs, of which 322 were skipped by the job-level `if` and never asked for a
runner. The 205 that succeeded put about 410 runner-allocating runs an hour onto
this line, and that is a FLOOR: 58 more were cancelled, and a run cancelled
after its job started held a runner while one cancelled from the queue did not,
so the true rate is between 410 and 526 an hour. Their work is small -- a sampled
median of 8 seconds of execution, with none of 30 sampled jobs over 60 seconds --
so this site consumes cap in run COUNT, not in minutes held. Size its occupancy
from the count, and note that every one of those runs bills a full minute,
because GitHub rounds a job up to the whole minute.

Its `workflow_run` leg is a trade taken on purpose. That leg carries the
`in_progress` merge-guard hold, and for as long as the hold is queued for a
runner the pre-re-run `success` stands over a lane that is running, where armed
auto-merge can act on it. Nothing else closes that window: the sweep's evidence
is COMPLETED checks, so it corrects the verdict only after the re-running lane
finishes, and `merge-queue-readiness.yml` polls neither the review lanes nor
`Issue Gate` nor `Security Scope Review`. The move does not create that window --
the hosted route queues too, at a sampled median of 37 seconds and a worst case
of 156 seconds on this leg -- it changes which queue sets its length. **The
group's own queue depth for this leg has not been measured**; measure it from the
jobs API filtered on `runner_group_name` as **Capacity** below asks, and treat a
lengthening hold window as the rollback trigger rather than waiting for a wrong
verdict to be acted on.

Rollback is the fleet-preserving recipe the label sites above use, and **this is the
line to restore first** when the group is at its cap, because every merge is
behind it: drop the middle branch so the expression's tail is `|| 'ubuntu-latest'
}}` again, and in `_CANONICAL_READINESS_EXPR` REPLACE `_GROUP_THEN_HOSTED_TAIL`
with the literal `"|| 'ubuntu-latest' }}"` -- deleting it rather than replacing
it leaves the constant ending at `format(...)` with no tail at all.
Unlike the three `_CANONICAL_PUSH_EXPR` sites, this policy has one site, so the
revert is per site and per policy at once. `test_readiness_route_truth_table`
pins all three destinations as literals rather than reading them off the
expression, so the revert has to edit the expectation on purpose.

**Sensitive Change Review reaches the group by LABEL too.**
`sensitive-change-review.yml`'s job keeps its CodeBuild fleet route, and since
it runs only default-branch scripts, never PR code, that route admits every
`pull_request_target` action from a listed actor on a same-repository head, not
only `opened` and `synchronize`. A run the fleet does not admit -- a fork pull
request, which executes here, or an actor outside `CODEBUILD_ACTOR_IDS` -- takes
the group label. It has no `paths:` filter, so every `opened`, `synchronize`,
`reopened` and `edited` event on such a pull request is a short run against the
cap.

A review adds load of its own. `sensitive-change-review-approval.yml` fires on
`pull_request_review` and calls `sensitive-change-review-comment.yml`, whose
`rerun` job takes the plain label (below) on that path as on an author's
`issue_comment`. The check's own verdict holds no merge yet, since `PR
Readiness` does not aggregate it (see its own section below), but
`pr-readiness.yml` reads reviews through `Sensitive Change Review (approval)`
runs: it holds `pending` while one is going and the verdict is recomputed when
it completes, so a `rerun` waiting for a runner delays the verdict a review
should change.

Rollback is the `readiness` recipe above, one site and one policy at once,
applied to `_CANONICAL_BASE_ONLY_PR_EXPR`: drop the middle branch and replace
`_GROUP_THEN_HOSTED_TAIL` with the literal hosted tail, never delete it.
`test_sensitive_change_review_route_truth_table` reads its expectation off the
constant, so it needs no edit.

**The PR-time sites reach the group by LABEL instead, because they can execute
somewhere the group does not exist.** `client-py.yml`'s `test`,
`crew-image-build.yml`'s `build` and `fork-pr-label.yml`'s `label` use
`runs-on: ${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}`
rather than `group:`. In `client-py.yml` that expression sits behind the fleet's
merge-group admission and then `matrix.runner ||`, which only the Python 3.10 entry
sets, to `ubuntu-24.04`: actions/setup-python lacks some old builds for the
ubuntu-26.04 image the label and `ubuntu-latest` boot. A fork running its own copy of one of these files on
`push`, `schedule` or `workflow_dispatch` cannot reach an organization runner
group; a job asking for a label no runner it can see carries waits out
GitHub's pending
limit before being cancelled, which is strictly worse than the shared pool, so
the `ubuntu-latest` branch is load-bearing rather than defensive. The rename
exposure that group targeting avoids therefore applies to these three lines:
rename the definition and they must move with it.

`internal-content-scan.yml`'s `scan` took this form too and now takes the
merge-group fleet routing expression, reaching this group's label on its
actor-miss leg instead. Its rollback is therefore the fleet-preserving one: drop
the fleet leg and keep the label-then-hosted tail, rather than a plain
whole-line replacement. It adds no fork-pull-request
occupancy either way, because `internal-content-scan-gate.yml`'s job-level `if`
skips its `uses:` call when the head is a fork, GitHub issuing a fork head no
OIDC token, and `fork-internal-content-scan.yml` covers those PRs instead.

**One of the three can hold merges.** `client-py.yml` is polled by
`merge-queue-readiness.yml` but not by `pr-readiness.yml`, so it holds a merge
group and not a pull request. `crew-image-build.yml` and `fork-pr-label.yml` are
polled by neither and hold nothing. All three fire at pull-request time (two on
`pull_request`, `fork-pr-label.yml` on `pull_request_target`), so unlike a
scheduled or tag-triggered site they add occupancy exactly when the review lanes
are competing for the cap **Capacity** below describes. Rollback for
`crew-image-build.yml` and `fork-pr-label.yml` is the plain whole-line replacement,
since they carry no fleet route to preserve: restore `runs-on: ubuntu-latest` on the
affected line. `client-py.yml` keeps its fleet clause and `matrix.runner ||`, and
only the parenthesized tail becomes `'ubuntu-latest'`.

**The same-repo scope lane reaches the group by LABEL too.**
`security-scope-review.yml`'s `generate` and `publish` take the same
expression, and `diff` and `validate` take it as the tail of the fleet route; its
`adjudicate` is covered with the cross-platform matrix jobs above. The reason is the same one, reached by a different trigger: this workflow
fires on `pull_request`, so a contributor running its own copy inside a fork is
in a repository no organization group admits. The rename exposure therefore
applies to these lines as well. One of them can hold merges: `publish`
carries the protected `Security Scope Review` check name, so its own conclusion
is the lane's verdict, and that name sits in `pr-readiness.yml`'s same-repo
`workflow_specs` -- a `publish` run waiting for a runner keeps the required
`PR Readiness` status pending. `generate` and `publish` carry no `paths:`
filter, so every pull-request event that is not superseded draws them from this
definition's cap, which the review lanes draw on too. Rollback for those two is the
plain whole-line replacement, since neither carries a fleet route to preserve:
restore `runs-on: ubuntu-latest` on the affected line. `diff` and `validate` keep the
fleet clause and replace only the tail.

**The `ci.yml` lanes reach the group by LABEL too, for the same reason.** Jobs
in `ci.yml` that were pinned to a default hosted runner now reach the
group through its `kirocrew-linux-4-core` label instead of through group
targeting: `backend-test-kernel-lock-owner`, `backend-test-sandbox`,
`e2e-private-namespace`, `backend-test-ipv6`, and the Linux leg of the matrix lane
`new-test-stability`. `new-test-stability` reads the
`changes` resolver first and reaches the group only when the fleet does not take the
run ([the smaller lanes on the fleet](#the-smaller-lanes-on-the-fleet)); the rest of
this passage describes that second destination. `wheel-closure` and
`native-redaction-gate` were here too and have moved to the fleet: each now
reads the `changes` resolver, which reaches this same group on its own
non-admitted branch, so the destination a rejected run takes is unchanged and
only the admitted one moved. Their rollback is therefore the fleet-preserving
one, not the whole-line replacement the lanes below take.
`native-redaction-gate` installs Rust with a SHA-pinned
`dtolnay/rust-toolchain` step, because the fleet image has no `cargo`.

What puts `ci.yml` in this group is that it also runs **in a contributor's own
repository** -- a push to the fork's `main`, or a pull request opened inside the
fork -- so the four single-OS lanes take the same expression as the four above:

```yaml
runs-on: ${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}
```

As above, this is about a fork running its own copy, not about a fork pull
request against this repository: that `pull_request` run executes in the base
repository, so `github.repository` matches and all five lanes do land on the
group, against `kirocrew-linux-4-core`'s `maximum_runners: 200`. A
`merge_group` run does the same.

The rename exposure the group form avoids is real and accepted here: renaming
the definition again breaks all five of these lines at once, where a group
reference would have survived it.

**The matrix lane keeps its `name:` and its `os:` values unchanged**, so
the rendered check name (`New-test stability (ubuntu-latest)`) is byte-identical and
branch protection sees no new or missing context. `backend-test-ipv6` was a matrix
lane too, until its Windows leg moved into the ordinary shards; it spells out the
name it had, `Backend Tests (IPv6, ubuntu-latest)`. The matrix lane's destination is
resolved per leg in `runs-on`, the shape `e2e-boot-matrix` already uses:

```yaml
runs-on: ${{ matrix.os == 'ubuntu-latest' && (github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest') || matrix.os == 'windows-latest' && (github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-windows-4-core' || 'windows-latest') || matrix.os }}
```

The Windows leg reaches `kirocrew-windows-4-core` the same way, and any other
`matrix.os` value falls through to itself.

**These five can hold merges.** They are `ci.yml` jobs on the `pull_request`
path, `pr-readiness.yml` carries `ci.yml|CI` in its `workflow_specs` and
`ci.yml` in `MONITORED_LANES`, and `merge-queue-readiness.yml` polls it too, so
one of them queued against the group's cap is merge latency. They are also
new PR-time occupancy, which is what **Capacity** below says to measure before
adding, so the rollback rule applies with full force: roll the affected line
back at once rather than waiting for a queue to clear. **The two shapes roll
back differently.** The four single-OS lanes return to
`runs-on: ubuntu-latest`. `new-test-stability` returns to
`runs-on: ${{ matrix.os }}`, the recipe `e2e-boot-matrix` and
`denial-differential` already use above, or drops
its fleet clause alone. Writing `ubuntu-latest` on a matrix
line instead drops the `|| matrix.os` fall-through and runs that lane's Windows
leg on Linux. That reds
`test_new_test_stability_routes_each_leg_to_its_own_group` in
`test_ci_fleet_routing_expression_parity.py`, which pins the line.

**All five are pinned by a routing test.**
`test_ci_kernel_owner_routing.py` and `test_ci_nonroot_boundary.py` assert the
whole expression for `backend-test-kernel-lock-owner`, `backend-test-sandbox`
and `e2e-private-namespace`, `test_ci_ipv6_routing.py` for `backend-test-ipv6`,
and the parity test named above for `new-test-stability`, fork branch included. Dropping the `|| 'ubuntu-latest'` on one of those
five lines reds a test rather than stranding fork runs on a label no runner a
fork can see carries. `wheel-closure` and `native-redaction-gate` left that set
when they moved to the resolver: `test_ci_fleet_routing_expression_parity.py`'s
consumer map pins each one's complete expression, hosted fallback included.

**`bench-render` takes the same label, on purpose and outside those five.** Its
render budgets were measured on `kirocrew-linux-4-core`
(`website/docs/testing.md`, *Render benchmark*), so it is pinned to this
runner class rather than the resolver, and its job-level `if` keeps it to this
repository. It is `continue-on-error`, so a red run blocks no merge, but a
queued one holds the CI run that `PR Readiness` reads, like the five above.
Rolling it back to `runs-on: ubuntu-latest` means re-measuring those budgets
too.

**One site cannot use the group, and uses the label instead:** `ci.yml`'s
`changes` resolver, whose `linux_runner` and `linux_runner_large` outputs carry
the whole PR test matrix. That value has to choose at run time between the
CodeBuild fleet and this group, and no single `runs-on` can name both, because
the fleet's runners are REPOSITORY-level self-hosted runners and are not members
of this organization group. So the resolver emits the definition's label, and
the rename exposure that group targeting avoids is concentrated in its `Pick the
Linux runner label` step: **rename this definition and that step must move with
it.** In exchange, the label appears in one step for eighteen consumers rather
than once per job.

That step has THREE branches, not two, and the third is load-bearing. A run
executing in another repository -- a fork running its own CI on its `main` --
cannot reach an organization runner group, so it stays on `ubuntu-latest`. Give
it the group's label and every one of the eighteen consumers sits queued in that
fork until GitHub's pending limit cancels it, and the consumers' own
`|| 'ubuntu-latest'` cannot rescue it, because that fires only on an EMPTY
output: a non-empty label no runner carries is worse than none. A fork
*pull request* against this repository is the opposite case, since it executes
here, and it is most of what this site moves.

This site adds the PR matrix to the group's `maximum_runners` cap, up to
eighteen jobs per non-admitted run, so read **Capacity** below before adding
more. The measured occupancy behind that decision belongs in the pull request
that makes it, not here, where it would go stale.

Rollback for this site is that step's non-fleet branches back to
`ubuntu-latest`, with no AWS or runner-group change. The hosted
`|| 'ubuntu-latest'` on each consumer expression is left in place on purpose: an
empty resolver output means the `changes` job failed, which is not the same
condition as a run being found ineligible, and a paid runner is the wrong answer
to a broken resolver.

**The remaining label sites take the plain form and carry no fleet route.**
Each takes the PR-time sites' repository-conditional label (`pod-scenarios`
inside its `matrix.os` test), so a fork's own copy stays on `ubuntu-latest`. By
what starts them:

- a schedule or a manual dispatch: `add-contributor.yml`'s `add`,
  `connections-l0.yml`'s `probe`, `deferred-findings-audit.yml`'s `audit`,
  `memory-benchmark.yml`'s `accept`, `pr-readiness-sweep.yml`'s `sweep`,
  `publish-helm.yml`'s `publish-helm` (also a published release),
  `ship-report.yml`'s `report`, `test-durations.yml`'s `refresh`,
  `test-map.yml`'s `shard`, `facts` and `record`,
  `gui-user-test.yml`'s one job,
  `build-ffmpeg-decoder.yml`'s `publish`, and `nightly.yml`'s `version`,
  `process-leak-invariant` and the Linux leg of `pod-scenarios`
- an issue or a comment: `issue-summary.yml`'s `summarize`,
  `issue-triage.yml`'s `triage`, `issue-gate-retrigger.yml`'s `retrigger`, and
  the merge-path utility lanes, seconds of work while a person waits to merge:
  `ai-review-human-override.yml`'s `record`, `disposition-deferral-check.yml`'s
  `validate-deferral`, `pr-size-override.yml`'s `record` and
  `sensitive-change-review-comment.yml`'s `rerun`, which a review starts too
  (above)
- another workflow completing: `main-red-watch.yml`'s `watch`,
  `main-red-pr-notice.yml`'s `notice`, `main-red-suspect.yml`'s `suspect`,
  `main-macos-failure-watch.yml`'s `page`
  and `scheduled-failure-watch.yml`'s `surface`
- a call from `nightly.yml`, `release.yml` or `release-lts.yml`:
  `publish-cli.yml`'s `publish-cli`, `publish-docker.yml`'s `publish-docker`,
  `sign-and-notarize.yml`'s `sign` and `publish`, and `build-desktop.yml`'s
  `smoke-linux-packages` (also started by a manual dispatch)
- a pull request or a merge group: `issue-gate.yml`'s `issue-gate`,
  `merge-queue-readiness.yml`'s `readiness`, and `helm-chart-ci.yml`'s
  `install` (paths-filtered to the chart, also a manual dispatch)

**`issue-gate` and the merge queue's `readiness` hold merges outright.**
`pr-readiness.yml` carries `issue-gate.yml|Issue Gate` in its `workflow_specs`,
so an Issue Gate run waiting for a runner keeps the required status pending,
and it fires on every label change and description edit, not only on a push.
`merge-queue-readiness.yml`'s `readiness` is the merge group's required `PR
Readiness` check: it runs only once an admin enables the queue, and its own
comment asks for its rollback before anything else is diagnosed once merge
groups start timing out. The utility lanes
are on the merge path without gating it, and `pr-readiness-sweep.yml`'s `sweep`
recomputes stale verdicts, fork pull requests' included, so a queued sweep
delays a verdict rather than holding one. The rest hold no merge.

Rollback is the plain whole-line replacement, `runs-on: ubuntu-latest`, except
on `pod-scenarios`, which ends in `|| matrix.os` and goes back to
`runs-on: ${{ matrix.os }}`.

**The same-repo lanes are provisional, not permanent.** `codex-review`,
`claude-review`, `first-principles-review`, `design-review` and `ux-review` are
about 18 average concurrent slots. Unlike the fork lanes, they have a plausible
free alternative: a low-permission CodeBuild project, which would make paid
capacity for them redundant. That option is not being worked at present, so they
sit here rather than queueing on the shared pool, and the move is a one-line
revert per file. Treat this as reversible spend and revisit it if that project
is ever built.

**Capacity.** The definition is capped at `maximum_runners: 200`, a per-runner
limit established when the runner is created; raising it goes through GitHub
Support rather than the organization settings page, so it is not self-service.
Read the live value rather than this number before reasoning against it
(`gh api /orgs/kirodotdev/actions/hosted-runners`): the cap is raised through a
Support request that leaves no mark on this page, so a capacity argument built
on a stale figure here can be wrong by a factor of two.
**Measure this definition's own peak from the jobs API filtered on
`runner_group_name` before putting more load on it**, rather than extrapolating
from the shared pool's peak-to-mean ratio, which is an aggregate a subset's
burst pattern need not match. `test-map.yml` is a standing part of it: once a
day its sixteen recording shards hold four slots for about four
hours. Exceeding the cap is not a failure state, just a
worse one than headroom: jobs queue against our own 200 slots instead of the
shared pool, and because these lanes feed `PR Readiness` the cost of being
wrong shows up as slower merges rather than as a broken check.

Rollback is per site and needs no AWS or runner-group change: restore
`runs-on: ubuntu-latest` on the affected line -- except on a matrix site, meaning
any `runs-on` that ends in `|| matrix.os`, where the line goes back to
`runs-on: ${{ matrix.os }}` instead, so the rollback does not send a Windows or
macOS leg to Linux. The
fleet-fallback sites, plus `readiness`, are the exception twice over.
It is not a whole-line replacement there, because the
fleet route has to survive: drop the middle branch so the expression's tail is
`|| 'ubuntu-latest' }}` again, and in that policy's constant replace
`_GROUP_THEN_HOSTED_TAIL` with the literal `"|| 'ubuntu-latest' }}"` rather than
deleting it. And it is **not per site but per policy** -- the three
`_CANONICAL_PUSH_EXPR` sites revert together, as do both `_CANONICAL_DISPATCH_EXPR`
ones -- because the parity test pins one whole string per policy and stays red
until every site sharing it agrees. Rolling back one site alone means splitting
its policy into its own constant first. A job dispatched to a group that
does not admit this repository stays queued for up to 24 hours before
auto-cancelling, so cancel the run and fix the group's repository access rather
than waiting out the timeout.

**Moving one of these lanes again means updating a ratchet.**
`test/test_ci_fleet_routing_expression_parity.py` keeps `_PERMANENT_EXCEPTIONS`,
the set of jobs that must stay off the CodeBuild fleet, and pins each one's
expected `runs-on` so a silent re-route fails review. Every job in that set
is one of the sites above, by `group:` or by label, so each one's expected
value lives in `_HOSTED_EXCEPTION_RUNNERS` rather than the `ubuntu-latest`
default. Staying off
the fleet is what that set guarantees; a larger runner is still GitHub-hosted,
so the isolation contract is unchanged and only the pinned value moves. Change a runner on one of those jobs
without changing the pin and the gate reds with
`hosted exception changed runner`, which is the ratchet working.

### The Windows larger-runner group

Three `runs-on` sites take `kirocrew-runners-windows`, a second group holding one
Windows definition (`kirocrew-windows-4-core`), through `group:`: `ci.yml`'s
`pod-boot-windows`, `build.yml`'s `build-windows-installer` and
`build-ffmpeg-decoder.yml`'s `verify-windows`. Two more reach the same
definition through its LABEL, the way the three cross-platform matrix jobs above
do: `build-windows.yml`'s `build-windows` (Build Windows Desktop) and
`smoke-install-windows` (Smoke-install Windows installer (x64)).

**Why these and nothing else on Windows.** Every other Windows job either
already resolves to the CodeBuild fleet through
`needs.changes.outputs.windows_runner`, or declares no runner of its own. The
fleet consumers that read only that output keep `|| 'windows-latest'` as their fallback deliberately:
that branch is the high-volume path, not the exception, because every fork pull
request takes it and so does every same-repo one opened from outside
`CODEBUILD_ACTOR_IDS`. Pointing it at a capped, billed group would move the
largest population of Windows runs there, and
`test/test_ci_fleet_routing_expression_parity.py` pins the expression besides.
The Windows legs of a mixed matrix (`new-test-stability`,
`denial-differential`, `security-scope-review`, `fork-security-scope-review`)
resolve `runs-on` per leg from `matrix.os`, so they need an expression of the
`e2e-boot-matrix` shape rather than a group. All but the
fork lane put the fleet ahead of the Windows group there. `nightly.yml` and `release.yml`
declare no Windows runner of their own: each calls `build-windows.yml` and takes
whatever the callee resolves.

**`build-windows.yml` was scoped out once, on reasoning that still holds.**
#25481 left it on `windows-latest` because the workflow reaches Windows only on
the nightly schedule, a release push or a manual dispatch, where queue position
gates no merge. That is still true, so the group buys queue position on the
nightly and release paths and nothing on the pull-request path, where these two
jobs never run. They move because the goal is to leave no job on a default
runner, not because a merge gate needed it.

**Those two target the LABEL, not the group.** A site reaches this group through
`runs-on:` + `group:` when no fork can fire the trigger that runs it, which is
the form a rename of the definition survives. `build-windows.yml` is
`workflow_call` and `workflow_dispatch`, and a fork can fire both on its own
copy, where an organization-scoped runner group does not exist -- the same fork
reachability that puts the three cross-platform matrix jobs above on a label. A
`group:` reference there leaves the run queued against a group no runner can
ever claim, until the 24-hour queue timeout. So each site reads

```yaml
runs-on: ${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-windows-4-core' || 'windows-latest' }}
```

which puts this repository on the group and leaves every fork on the shared
pool. The cost is that a rename of the definition breaks both lines at once,
which a group reference would have survived.

**A fleet exclusion is not a hosted pin.** Both `pod-boot-windows` and
`build-windows-installer` carry a documented reason for staying off the fleet,
and both reasons are properties of a CONTAINER: the canary's `schtasks /Create`
cannot create a scheduled task as `ContainerAdministrator`, and the installer
test needs an interactive desktop the container has no session for. A larger
runner is an uncontainerized VM on the same Windows Server 2025 image family as
`windows-latest`, so neither reason reaches it. Read any "cannot move" as naming
the destination it was measured against.

**Nothing gets faster here either.** A public-repository `windows-latest` is
already 4 vCPU and 16 GB, and `kirocrew-windows-4-core` is the same CPU and
memory with roughly ten times the disk, so only queue position moves. Unlike
Linux, these runs leave a free pool for a billed one with no fleet alternative to
fall back to, so what bounds the spend is how often each job executes rather than
how long it runs. `build-windows-installer` and `verify-windows` sit behind paths
filters, and the two `build-windows.yml` jobs behind a schedule, a release push
or a dispatch. The canary has no paths filter of its own and `ci.yml` fires on
every pull request, so the thing that bounds it is `needs: [await-fast-gate,
lint-gate]` plus `if: needs.lint-gate.result == 'success'`: a run whose lint gate
skipped skips the canary with it, which is most of them. **That ratio is the
number to re-measure before adding another Windows site**, from the jobs API
filtered on this job name, because it is a property of how the gate skips today
and not a guarantee.

**Capacity and rollback.** The definition is capped at `maximum_runners: 32`,
set when the runner was created and raised only through GitHub Support. Rollback
is per site and needs no runner-group change: restore
`runs-on: windows-latest` on the affected line. `pr-readiness.yml` resolves
`ci.yml` as one of its monitored workflows, so a canary stuck queueing against a
group that does not admit this repository keeps `PR Readiness` pending for up to
the 24-hour queue timeout -- cancel the run and fix the group's repository access
rather than waiting it out.

### macOS is not a pull-request gate any more

A macOS pytest job on the pull-request path waits hours for a hosted `macos-15`
runner and then runs for about half an hour, so most of a pull request's CI wall
clock would be macOS queue time, held on the merge button by `PR Readiness`
waiting for `ci.yml` to complete. Such a job is also mostly cancelled while still
queued, when a newer push supersedes the run. Linux escapes this because
`changes` routes it to the CodeBuild runners; there is no self-hosted macOS pool,
so the queue is not tunable here.

Where the coverage went:

| Lane | Where | Blocking? |
|---|---|---|
| `backend-test-macos` (full suite, 16 shards, 4 at a time) | `platform-tests.yml`: called by `nightly.yml` at 06:00 UTC, plus `workflow_dispatch` against any branch | Holds the nightly **publish** jobs, never the builds — the artifacts are the evidence a fixer works from. Each shard uploads its pytest log so a fixer can read the failing node ids; a red scheduled nightly is filed by `scheduled-failure-watch.yml` as one tracking issue (`scheduled-failure` label) |
| The same suite, on demand | `macos-on-demand.yml`, `pull_request`, calls `platform-tests.yml` against the PR head; a Linux `decide` job runs it when the diff touches a darwin-sensitive path, **or** the PR carries the `ci:macos` label, **or** the head SHA falls in a 1-in-50 sample (`16#${HEAD_SHA:0:8} % 50`, deterministic per commit) (acts immediately -- the workflow listens for `labeled`), **or** an added line in a `*.py`/`*.sh` file uses a Linux-only primitive (`LINUX_ONLY_PRIMITIVES` on the verdict step: `/proc/`, GNU `stat -c`, `O_PATH`, `RLIMIT_AS`, `surrogateescape`), wherever the file lives; an unreadable diff leaves that switch off with a warning. Over those four sits a CEILING: the path, sample and content switches are refused while this lane already holds `LANE_MAX_LIVE_RUNS` (4) live runs of the hosted macOS pool (a run holds one job per shard it has running at once, `min(SHARD_COUNT, max-parallel)`, so the ceiling is expressed in runs but felt in jobs: 4 runs x min(16, 4) = 16 of the calibrated 18, and it moves with either factor), because an uncapped lane can hold nearly every in-progress hosted macOS job, leaving its own shards waiting many hours for a runner while `build.yml` and `release.yml` queue behind it. A capped run is skipped, not queued, so the ceiling bounds demand; 16 shards at max-parallel 4 run in four shard-waves of about 21-26 minutes each, about 95 minutes a suite, which settles the lane at about two or three verdicts an hour -- a timely verdict for a few pull requests instead of a many-hour one for all of them, with the nightly still covering every merge. The `ci:macos` label is never refused, and neither is a re-run, so a retry cannot turn a red lane into a skip. A diff that touches a `darwin_uncapped` path (today `.github/scripts/*.sh`, which tests run against the host userland) is not refused either: it waits in the macOS queue, because a capped skip there let a BSD `tr` break reach the Dec 7 nightly. A fork pull request gets only the label switch: the path, sample and content switches are off for a fork head, and the nightly covers it after merge | Advisory. It is a separate workflow ON PURPOSE: a macOS job inside `ci.yml` holds that workflow's completion even with `continue-on-error`, so it would still hold readiness. Readiness evaluates neither this workflow nor its check |
| Real gateway boot on macOS | `ci.yml`'s `e2e-boot-matrix`, the only job on the push-to-main path; `nightly.yml`'s `pod-scenarios` | Blocking on main / holds nothing in the nightly |

`test/test_macos_platform_tests_gate.py` pins all of it, including the property that
nothing on the required `pull_request` path may instantiate a macOS runner.
The on-demand Darwin path list includes the shared hooks, pinned filesystem
primitives, outbox handlers, descriptor regression suite and theme-install suite.
Changes to any of them select the native macOS suite on each push without
requiring a label or a sample hit. The lane remains advisory; a Linux simulation
is not evidence of native APFS behavior.

The native contracts in `test/test_darwin_native_provider_reap.py` and their
`session_pid` (with its `session_pid_*.py` owners), `session_lifecycle` (with its `session_lifecycle_parts` owners),
`session_cleanup`, and `session_pool` callers
are explicit on-demand paths. They exercise real Darwin process identities,
zombie-root reaping, reaped-root group recovery, escaped descendants, and three
rounds each of idle expiry, pool-health TTL and claim-time TTL cleanup. Only the
provider protocol and clock are simulated; every process belongs to the test,
and fixture cleanup is independent of the production reaper. These are native
regression tests, not a live-gateway soak or a before/after memory measurement.

Details worth knowing:

- **CodeBuild-hosted runner (pilot).** `cfn-lint` is the first job whose
  `runs-on` is not a GitHub-hosted label but
  `codebuild-kirocrew-gha-linux-${{ github.run_id }}-${{ github.run_attempt }}`:
  an AWS CodeBuild project subscribed to this repository's `workflow_job` webhook
  starts one ephemeral self-hosted runner per queued job, runs that single job,
  and terminates. Why: at peak the repository's `ubuntu-latest` queue holds a
  30-second job for many minutes, and the repository is ~99% of the
  org's Actions consumption, so the wait is a fair-use ceiling no workflow change
  can lift. Reproducible source for the deployed runner infrastructure remains
  follow-up work; this public repository only selects existing projects.
  **Second wave:** `frontend-test` (4 shards), `frontend-coverage-merge`,
  `coverage-combine` and `coverage-gate` are routed the same way. The frontend
  shards add an `instance-size:large` label suffix (8 vCPU / 15 GB, the hosted
  runner's memory class; the default CodeBuild size has 7 GB) because `vitest
  --coverage` is memory-bound; the merge and the two Python coverage jobs use
  the project default. One thing the runner changes for the merge: every
  CodeBuild build has its own workspace root (`/codebuild/output/src<random>/…`),
  and a vitest blob stores paths absolute, so the four shards' blobs arrive with
  four different roots and `--merge-reports --coverage` unions nothing (each
  file reported four times, non-zero exit, no failing test named — the pilot's
  first two runs). `frontend-coverage-merge` therefore rewrites each blob's
  root to its own checkout before merging
  (`.github/scripts/frontend-blob-normalize-paths.mjs`); on hosted runners the
  roots already match and the step is a no-op. The Python side has the same
  seam — the `backend-test` shards (hosted) record coverage under
  `/home/runner/work/…` and `coverage-combine` (CodeBuild) runs under another
  root — closed at the source instead: `[coverage:run] relative_files = true`
  in `setup.cfg`, so shard data files carry repo-relative paths and combine
  wherever the repo is checked out. A third effect of that root: vitest matches
  `coverage.include` against the absolute path with picomatch `contains`, so
  `src/**` is satisfied by the `/src/actions-runner/` segment of every
  CodeBuild checkout and non-`src/` files loaded by tests (integration mocks,
  `scripts/`) gained coverage numbers of their own, which the per-file gate
  failed. `website/vite.config.ts` now excludes every non-`src/` directory of
  `website/` by name, anchored on `website/`, which is a no-op on hosted paths.
  **Backend shards also use large compute**, with the in-job non-root boundary
  described in [Linux and Windows CodeBuild migration](#linux-and-windows-codebuild-migration).
  `test/test_ci_fleet_routing_expression_parity.py` pins each complete resolver
  consumer expression, including its hosted fallback and OS mapping, and
  `test/test_ci_windows_canary.py` runs the resolver's own shell to check the
  value it emits on each path.
  Root semantics and the measured jq/lsof/libpython gaps are handled there;
  namespace enforcement jobs still require their hosted kernel capabilities.
  At peak hours the hosted backend and frontend shards each queue for many
  minutes with about a hundred of these jobs running at once, which is the
  reason for the move. Things to know when touching it:
  - **Forks never see it.** The routing decision is made once, in the `changes`
    job (outputs `linux_runner` and `linux_runner_large`), so there is one copy
    of it rather than one per job. A routed job reads a `codebuild-` output only
    as "admitted" and spells the fleet label from its OWN `github.run_attempt`
    (`startsWith(<output>, 'codebuild-') && format(<label>, github.run_id,
    github.run_attempt) || <output> || 'ubuntu-latest'`), because re-running one
    job starts a new attempt without re-running `changes`: read verbatim, the
    output names an earlier attempt's label, which CodeBuild does not reliably
    serve (CI run 36831273812 got runners on one; a job of run 39611455569 sat
    queued on one for over 40 minutes). A job
    that runs after `changes` failed (`coverage-gate` fails closed with
    `if: always()`) still gets a runner instead of erroring out before its own
    checks execute: a run in any
    repository other than `kirodotdev/KiroCrew` (a fork's own CI on its `main`)
    gets `ubuntu-latest`, because an organization runner group is not reachable
    from a fork and a label it cannot serve would leave every consumer queued.
    A `pull_request` whose head repository is not this one EXECUTES here, so it
    gets `kirocrew-linux-4-core`, the `kirocrew-runners` group's own runner
    label, keeping this matrix off the enterprise-shared standard pool. Every
    other run still needs the event and actor checks
    in [the migration contract](#linux-and-windows-codebuild-migration) before
    receiving the CodeBuild label. The webhook on the AWS side is
    additionally filtered to runs triggered by accounts that can push to this
    repository (plus dependabot), so a fork PR that rewrites its workflow to force
    the label never starts a build — its job simply never gets a runner. The
    `workflow_job` payload carries no "from a fork" bit, which is why both layers
    exist rather than one.
  - **The image is not `ubuntu-latest`.** It is `aws/codebuild/standard:7.0`
    (Ubuntu 22.04). Anything a job assumed pre-installed must come from a
    `setup-*` action; `cfn-lint` already installs its own Python. Moving another
    job here means checking that first.
  - **Rollback is one line:** in the `changes` job's `Pick the Linux runner
    label` step, set both outputs to `ubuntu-latest` (or, for one job, replace
    its `runs-on` reference with `ubuntu-latest`). A CodeBuild project that
    receives webhooks for jobs it does not match starts nothing.
  - **A queued job is not bounded by `timeout-minutes`.** That budget starts when a
    runner picks the job up. A job whose log shows the `codebuild-…` label and no
    runner means the webhook did not start a build — the project name in the label
    does not match, or the triggering account is not on the allowlist (a new
    maintainer's first push) — and it will sit *queued* until GitHub's own
    ~24-hour pending limit, blocking that PR's `PR Readiness` the whole time with
    no in-repo signal. The response is the rollback above, not waiting for the
    timeout; the allowlist and the project name are fixed on the infrastructure
    side, not in this file.
  - **A runner that starts and then loses its job leaves the job queued forever,
    and a watchdog heals it.** The webhook can start a build and the job can
    still never run. Every CodeBuild build registers a fresh just-in-time
    runner, and that runner has to open a broker session with GitHub before it
    can take the job. On 2026-09-12 the broker answered the runner's first
    `CreateSession` with a 500 having already half-created the session, so every
    retry was refused with "a session for this runner already exists";
    `actions/runner` gives up on that conflict after a hard-coded four minutes,
    GitHub's cleanup of the ghost session takes longer than that, and the runner
    exits 0 — CodeBuild recorded the build as SUCCEEDED. The job it was started
    for stayed *queued* (its label names one run attempt, so no other runner can
    ever match it; see the `timeout-minutes` point above), the run stayed
    *in_progress*, and because the `CI` concurrency group does not cancel
    in-progress runs on `main`, every later `main` push was held *pending* behind
    it and then evicted by the next push: one orphaned frontend shard held
    `main`'s group for ten hours (19:33 to 05:31 UTC) and cost eleven `main`
    verdicts before a human cancelled the run. The runner-side defect is
    upstream and open
    ([actions/runner#3441](https://github.com/actions/runner/issues/3441);
    same family as
    [#3624](https://github.com/actions/runner/issues/3624) and
    [#2809](https://github.com/actions/runner/issues/2809)), so the repository
    carries a watchdog rather than waiting for it:
    `.github/workflows/ci-runner-watchdog.yml` runs `scripts/ci/runner_watchdog.py`
    every ten minutes on the `kirocrew-runners` larger-runner group, targeted
    by `group:` (never on CodeBuild — a watchdog for a path cannot depend on
    that path), and again whenever a `fast-gate.yml` run
    completes (`workflow_run`, any conclusion). The second trigger is the kick:
    GitHub's `schedule` is best-effort, and on 2026-10-04 the `*/10` ticks landed
    about 100 minutes apart, so a `main` Fast Gate job orphaned nine minutes
    before one tick (too young to act on) waited ninety minutes for the next while
    two later `main` pushes went red behind it. A completed Fast Gate is a
    heartbeat the repository already emits once per head, so a kicked tick runs
    the same script with the same arming — except that before any listing it
    reads the watchdog's own recent runs (one call, `kick_is_redundant`) and
    stands down when a tick already STARTED within the last schedule interval;
    only a late schedule turns a kick into a full tick, so the quota shape stays
    the schedule's. Only a tick that RAN counts: a kick that stands down cancels
    itself so its row reads `cancelled`, and `cancelled`/`skipped` rows and
    `queued` siblings (held by the concurrency group) are ignored -- otherwise
    kicks arriving less than an interval apart would stand down for each other
    and no full tick would run between crons. Every stood-down kick is a row
    ahead of the tick that ran, so that read asks for the API's largest page (100
    rows, `KICK_DEBOUNCE_ROWS`): a shorter one ends before the tick, and the kick
    then runs a full tick inside the interval. A full page that holds no tick and
    does not reach back one interval (about 600 kicks an hour) cannot tell; the
    tick runs and the log carries a `debounce blind` warning. A `workflow_run`
    run carries the triggering run's head, so the kick's step runs with
    `continue-on-error` and never reds an unrelated pull request's checks; its
    verdict is in the step log and summary, and the scheduled ticks stay loud.
    A kicked tick that exits 1 therefore shows a green job, so it says so itself:
    one `::error::` line and a "Kicked tick failed" section of the step summary
    name the failed outcomes and state that the green is by design.
    It lists the queued and in-progress runs
    REPO-WIDE — one paginated `GET /repos/{repo}/actions/runs?status=…` per
    status returns runs of every workflow at once — and keeps only those whose
    `path` names a workflow that routes jobs to the CodeBuild fleet — `ci.yml`,
    `fast-gate.yml`, `main-ratchet-audit.yml`, `build.yml` and the rest of
    the set pinned in the script as `WATCHED_WORKFLOWS`, tested against the
    workflows whose `runs-on` actually carries the fleet label (the watchdog's
    own workflow is excluded, since that label appears only in its comment). One
    listing per status covers the whole watched set as a client-side filter, which
    reaches a fleet-routed workflow nobody registered — breadth a per-workflow loop
    cannot have, and not the same thing as reaching further back in time. Depth is
    the page walk: this endpoint returns pages below `per_page` mid-listing (98,
    then 100, then 100, then 99 while `total_count` stood at 927, measured
    2026-09-24), so only an EMPTY page ends the walk. Reading a short page as the
    tail stopped every tick after page one, which left the sweep seeing the newest
    couple of minutes of runs against a 15-minute orphan threshold and hid two
    six-hour `main` outages; the six-hour orphan behind the second one sat on page
    seven. Live statuses read at most ten
    pages each — the API's reachable window, since a status-filtered runs listing
    stops at 1000 results. The main sweep's actionable listings are bounded by
    `created=<=<now-saturation_wait>`, so orphan-aged runs and every run old enough
    to hold a slow start (five minutes) sit on page one however many younger runs
    fill the head of the listing; a same-second burst of older runs is still
    subject to the window cap. One best-effort page of the younger runs
    (`created=>…`) is read too, because a prompt CodeBuild start in one is still
    dispatch evidence. The pre-cancel re-read is bounded the same way on its own
    clock, and when its bounded listing is still truncated nothing is cancelled and
    the tick goes red (`listing-truncated`), since a slow start among the unread
    runs cannot be ruled out. Young runs its evidence page did not list cross the
    line while the cancels are judged, so they count as one unread run and the
    partial-evidence hold holds the cancel. A listed live run older than `GHOST_AFTER` (two days,
    its age taken from the newer of `created_at` and `run_started_at`) is a ghost:
    GitHub cancels a job that has not started within a day, so no job of it will
    run. Ghosts are dropped before the read bound is drawn, so they are neither
    read nor counted as unread runs holding the heal back, and one `::notice::`
    line records how many were dropped. Each live classification sweep then reads
    jobs for at most 50
    runs: up to 10 reserved for the newest runs that are themselves at least one
    saturation wait old (a younger run cannot hold a served start that waited that
    long and so could only ever report the fleet dispatching), falling back to the
    newest runs when none qualifies, since an empty reserve reads as an outage; the
    rest go to the classify slice, ranked actionable-shaped first (a same-repository
    `push` or `pull_request` run of a workflow declared heal-safe for that event,
    past the orphan threshold) then oldest. The split is dynamic —
    a short reserve hands its unused reads to the classify slice instead of leaving
    them unspent. Spending the whole bound oldest first would
    leave a backlogged sweep unable to tell a dead fleet from a busy one, so it
    would heal nothing exactly when the watchdog is needed. Ranking inside the classify
    slice puts the heal-eligible shape first — a same-repository `push` or
    `pull_request` run of a workflow declared heal-safe for that event, AND past the
    orphan threshold — then oldest within each class, because age alone hands those
    slots to runs no heal will ever touch: 220 watched live runs sat past the orphan
    threshold on 2026-09-24 and 18 past a day, the oldest 36 days, runs that stay
    listed and re-read the same slot on every tick (a fork's run, or a closed pull
    request's, which the heal now cancels rather than re-reads). The log names the
    bound when other runs wait for the
    next tick. Cancelled recovery reads at most ten pages, the same as the live
    listings, because GitHub caps a status-filtered runs listing at 1000 results —
    measured on this repository, page 11 returns an empty `workflow_runs` and
    `total_count: 0`, not an error — so a deeper cap describes pages the endpoint
    never serves. Ten pages hold 1000 cancellations, about five hours at the 200 an
    hour this repo was measured at, and the 2026-09-20 orphans were 21 hours old,
    so that reach is BEST-EFFORT and carries no coverage claim. GitHub offers no
    ordering by cancellation time, so nothing readable from the listing can prove
    every run cancelled inside the window was seen; truncation logs a warning, and a
    cancelled run that never got listed needs `gh run rerun` by hand. The reach only
    changes how often that is true. Because that 1000-result ceiling also serves an
    empty page, an empty page is not proof of the tail: every live listing compares
    the runs it yielded against the first page's `total_count`, and a shortfall on an
    ACTIONABLE status (`in_progress`, `queued`) records a tick-level failure so the
    scheduled run goes red. A `pending` shortfall only warns, because those runs are
    held by their concurrency group, have no jobs, and are never healed — and
    `pending` is what grows during the saturation the watchdog has to survive. The
    remedy the failure prints is to NARROW the listing, not to raise the cap, since
    the cap is already the reachable window. The three live indexes plus
    the cancelled index cost at most 40 calls
    per tick. It
    calls a run *orphaned* when one of its jobs is still `queued`,
    carries a `codebuild-` label, and has waited more than 15 minutes
    (queue-to-start on CodeBuild is measured in seconds here, so that margin is
    generous). It then cancels the run, waits for the cancellation to land, and
    re-runs it: the re-run is a new attempt, so every routed job asks for a
    label with the new attempt suffix and GitHub emits fresh `workflow_job.queued`
    webhooks that start fresh runners. The re-run cap of five per tick is one
    global budget across every watched workflow, not five per workflow. The
    watchdog re-runs *all* jobs rather than only the failed ones, so `changes`
    re-runs as well and the new attempt decides its surface and fleet admission
    afresh instead of reusing the cancelled attempt's outputs. Either form asks
    for a current label, because every routed job spells it from its own
    `github.run_attempt`. A workflow clears TWO heal-safety gates. The
    declared gate is `HEAL_SAFE_WORKFLOWS`, a written judgement that a full
    re-run is safe, and it is the LOAD-BEARING one: a workflow joining the
    watched set is exempt until a person puts it there. There are two declared
    sets, keyed the way their successor check needs. `HEAL_SAFE_WORKFLOWS` is
    REF-KEYED and covers every event: a push run's successor is the newest run of
    its branch in the runs listing, which filters by head branch, event and head
    repository, never by pull-request number. `HEAL_SAFE_PULL_REQUEST_WORKFLOWS` is
    PR-KEYED and covers pull-request runs only: a pull-request run is judged by HEAD
    SHA — one `pulls?head=owner:branch&state=open` read says which SHAs the open
    pull requests on the branch have — and then by the branch listing for a newer
    run AT that SHA. Superseded when the head moved (its successor is the newest
    listed run at an open head) or when no open pull request has the branch
    (nothing to restore; a live orphan is cancelled and not re-run). A newer run at
    the SAME SHA — `labeled`, `unlabeled`, `edited` and `reopened` each start one,
    and every declared pull-request workflow cancels the run in progress when it
    arrives — is the successor when both payloads name the same pull request,
    a sibling pull request's run (shared head branch, its own group) when they name
    different ones, and when either names none the listing cannot say and the
    watchdog fails closed: the run is left untouched (a live pull-request orphan is
    judged before its cancel, so nothing is cancelled that nobody can then re-run),
    the tick reds and names both runs. It deliberately does not resolve that case by
    watching the group's own cancel: every orphan this script meets exists during a
    fleet outage, where the run to watch stays queued and observation cannot settle,
    and a green resting on an unobserved provider behaviour is the false green this
    script must never produce. A successor is restored only when identified as the
    same pull request's; a same-SHA run of unknown pull request, or a head move with
    no identifiable successor, that appears after the re-run started withdraws the
    re-run and reds the tick naming the head, rather than restore a sibling's run and
    hide the loss. The one green path that touches a concurrency group — cancel, then
    re-run of a run judged current with no newer run at its SHA — is the path push
    runs already take. That is the only use of `pull_requests[].number`
    on the run payload; the head question never depends on it (most same-repository
    runs lack it). On a push
    the PR number is empty and a PR-keyed group is a constant, so a push run of a
    PR-keyed workflow is exempt; a test pins every PR-keyed entry pull-request-only.
    `macos-on-demand.yml`, ref-keyed and pull-request-only, is declared: its runs
    are pull-request runs, which are healed, and a test pins that every declared
    workflow has a trigger a heal can act on.
    The derived gate is
    BEST-EFFORT. It requires a run-level concurrency group
    keyed on `github.ref`, `github.ref_name` or `github.head_ref` — or, for a
    pull-request run and only then, on the pull-request number — which is a
    structural fact it reads
    reliably, and it rejects the publish and deploy spellings it knows: package
    or release
    publishing, Pages deployment, Docker pushes, S3 or CodeArtifact publishing,
    `twine` uploads,
    signing or notarization, any job-level `environment:`, and `pages: write`,
    `packages: write`, or `deployments: write`. `id-token: write` alone is
    ordinary OIDC authentication. A publish step in a spelling the patterns miss
    — a new marketplace action, a toolchain nobody here uses yet — is caught by
    neither gate, which is why the declaration is the judgement and the
    derivation is a backstop rather than the reverse. Pinning each declared
    workflow's content instead would expire the declaration on every edit to
    `ci.yml` or `fast-gate.yml`, the two most-edited files in the repo, so the
    cost lands on every unrelated change. The two declared sets in
    `scripts/ci/runner_watchdog.py`, `HEAL_SAFE_WORKFLOWS` and
    `HEAL_SAFE_PULL_REQUEST_WORKFLOWS` (pull-request runs only), are the
    membership, and a partition test pins them against `WATCHED_WORKFLOWS`, so
    read the sets rather than a count here: prose restating a pinned set goes
    stale in silence. The reasons a workflow lands outside both are publishing, a
    per-commit or per-run concurrency key, no run-level group at all, and a
    constant group.
    A pattern earns its place by naming a route this repo could really grow, and a
    test fails on one that matches nothing here and names no such route, so the
    backstop cannot drift into chasing spellings for toolchains nobody uses. The derived
    gate is fail-closed, so it can silently DISABLE healing as well as allow it: a
    test asserts it admits each declared workflow's own real YAML, which is what
    turns a benign edit that the hand-rolled parser misreads into a red at edit
    time rather than a surprise at the next incident. Exempt
    runs stay listed, classified, logged, and named in the
    step summary with a `human-required-heal-exempt-workflow` outcome, which is a
    FAILED outcome: most of the watched set is exempt, so reporting a stuck run
    there as a warning inside a passing scheduled run would leave the shape of the
    incident this watchdog exists for — a stuck run nobody is told about — intact
    for the majority of the repository. One case is a warning instead: while
    CodeBuild is dispatching slowly (a start served after the orphaned job queued
    waited the saturation line or more, judged on the orphan's own queue first), the
    queued job may only be slow, so the run is reported with
    `human-held-heal-exempt-fleet-saturated`, which does not fail the tick, and the
    tick prints how many runs it held that way. That ends once a job of the run has
    queued 60 minutes: from then on it is `human-required-heal-exempt-workflow`
    whatever the fleet does, so saturation cannot hide a run that has waited for
    hours. So that such a run is judged at all, 5 of the per-tick classify reads are
    held for runs of a workflow that is not heal-safe for their event and whose
    attempt started past the orphan threshold (`queued` runs first, then the oldest
    attempt); the rest of the bound goes to heal-eligible runs first, and on a
    saturated fleet those alone fill it. The held reads displace reads of the same
    bound and add none. The
    watchdog never cancels or fully re-runs them. Immediately before a live
    orphan is cancelled, the watchdog reads the workflow file from that run's
    `head_sha` through the repository contents API and re-derives heal-safety.
    Cancelled-orphan recovery performs the same run-revision check before its
    re-run. A revision read and judged unsafe is human-required and healthy; a
    revision nobody could read, or a run with no SHA, is UNKNOWN rather than
    unsafe and reports `heal-safety-unreadable-at-run-revision`, a FAILED
    outcome, so a cancelled run cannot age out of its window behind a green
    tick. Neither answer cancels anything. A queued `codebuild-` job is
    also what CodeBuild account-concurrency saturation looks like, so the
    watchdog reads what the *other* routed jobs are doing, counting only starts
    after the orphaned job queued (a fleet that was fine before the orphan
    queued says nothing about the fleet it is waiting on). The orphaned job's
    *own* queue is asked first: a routed label is
    `codebuild-<project>-<run>-<attempt>`, optionally with an `instance-size`
    override, and the project plus override name the queue while the run and
    attempt are only there because CodeBuild requires them. A start served by that
    same queue after the orphan queued stood in the same line and got out of it —
    one that waited a third of the orphan threshold or more inside the last 30
    minutes means that queue is saturated and the tick holds; prompt ones and
    nothing slow mean the orphan was never in that line, whatever another label's
    queue is doing. The usual carrier is the run's own sibling jobs: thirteen of
    fourteen fast-gate jobs starting in under a minute while one sits for an hour
    and a half is the dropped-dispatch shape exactly, and before this reading a
    seven-minute start on another fleet held such an orphan unhealed for six hours.
    Old prompt starts count for that reading (the orphan's place in line does not
    age); an old slow start with nothing recent counts for nothing. Only when the
    orphan's own queue served nothing usable is the fleet-wide, label-blind reading
    used — if a CodeBuild job that did get a runner started in that window after
    waiting a third of the orphan threshold or more, CodeBuild is queueing, and the
    tick reports the runs as
    `skipped-saturated` and heals nothing; if *nothing* has started on
    CodeBuild in that window (live runs, then the newest completed runs), the
    evidence is inconclusive — a fleet outage looks exactly like an orphan from
    the queued side — and the tick reports `skipped-no-dispatch-evidence`,
    heals nothing, and points at the rollback above. That outage hold applies even
    when the orphan's own queue read as dispatching, because the own-queue reading
    settles the orphan's place in line, not whether the fleet is up now. If a run old
    enough to hold a
    served start past the threshold went unread against the per-tick job-read bound,
    the sweep reports `skipped-partial-dispatch-evidence` instead of acting, because
    the completed-run sample cannot close that gap: it reads the newest completions,
    and a fleet serving some jobs promptly while queueing others past the threshold
    puts a prompt start there. The premise is the unread saturation-capable runs
    rather than the bound being reached, so a sweep whose unread band is all too
    young to have carried such a start may still act. An own-queue dispatching
    reading does not lift this hold: it is read off the starts the sweep read, and
    the slow same-queue start that would refute it can sit in a run nobody read.
    On a tick that has an orphan to judge, the sweep first reads the jobs of every
    unread run that could hold such a start, up to 200 more reads (all or nothing:
    a partial read cannot lift the hold, so a larger set is not read at all), so the
    hold is reached only past that top-up bound; a tick with no orphan spends none
    of those reads, which is why they are not folded into the per-tick bound. A run
    read by the top-up is classified from that same read, so it gets a verdict like
    a run inside the bound. Every tick also prints one line counting, and naming up
    to 20 of, the listed runs in status `queued` whose attempt started past the
    orphan threshold and that got no verdict. It is read from the listing rows and
    costs no call. The row cannot say whether the waiting job is CodeBuild-routed or
    lost rather than slow, so the line means "not judged" and carries no outcome,
    with one exception: a run on it, not a fork's, whose attempt started 60 minutes or
    more ago fails the tick (`unjudged-queued-past-saturation-cap`, named in an
    `::error::` line and the step summary), since nothing in the row tells it from a
    lost run; 60 minutes is the age past which saturation no longer holds a judged
    heal-exempt orphan as a warning. Over three weekdays of readings every younger
    unjudged run started on its own, so those stay a log line (#42674). A tick whose
    gathering a rate limit stopped adds no such outcome; it already says it stopped.
    The unread runs are retained
    with their creation times and re-judged on age at each cancel, not counted once:
    the cancel phase re-reads the listing once and then judges several cancels
    against it, so a run just under the line at the read is over it minutes later.
    The bound's reserved reads go
    to the newest runs at least one saturation wait old, since a younger run cannot
    contain a wait that long and so could only ever report the fleet dispatching. The
    line is deliberately low because the fleet-wide reading is label-blind: a start
    served quickly on another label says nothing about the queue the orphaned job is
    in, so raising it would widen the window in which a queued-but-alive job is
    cancelled.
    A tick that observed any served CodeBuild start logs the slowest of them against
    the line, which is the drift a raise has to be calibrated from (#13644); a tick
    that saw none has nothing to measure and logs nothing. Guard rails: runs younger than
    the orphan threshold are never actionable, and the two age bands differ -- a run at
    least a third of that threshold old is what the evidence reserve is spent on, while
    a younger one is not reserved a read while any run qualifies and is read only if a
    classify slot remains after the actionable-shaped and older runs (a prompt start
    inside one is dispatch evidence) -- the exception being the reserve's fallback,
    where NO run can carry a slow start and the newest are reserved anyway because an
    empty reserve reads as an outage; the verdict is re-derived from a fresh read
    immediately before the cancel and the cancel is sent only if the same
    attempt is still orphaned (a human who re-ran it by hand has moved it to a
    new attempt, which is left alone); fork runs are reported, never touched,
    because the workflow token cannot re-run them. Same-repository PULL-REQUEST
    runs ARE healed, but only where the workflow is declared heal-safe for that
    event: a ref-keyed declaration (`HEAL_SAFE_WORKFLOWS`) covers every event,
    while a PR-keyed one (`HEAL_SAFE_PULL_REQUEST_WORKFLOWS`) covers
    pull-request runs alone, since on any other event the PR number is empty and
    the workflow has no concurrency group to protect a re-run. Their successor is
    judged by HEAD SHA -- against the open pull requests on the head branch, then
    against the listing for a newer run at that same SHA -- rather than by the
    branch-name listing a push run uses, because two pull requests can share one
    head branch and would otherwise read as each other's successor and abandon a
    cancelled orphan behind a green `skipped-superseded`. The head question is
    answered from the pulls API, never from `pull_requests[].number` on the run
    payload (of 20 sampled same-repository runs only 9 carried it); that field
    only distinguishes a same-SHA newer run's pull request from the judged run's,
    and its absence fails that one question closed. A
    run at attempt 3 or later is reported, never touched, so a run that keeps
    orphaning is escalated rather than looped — unless its workflow is heal-exempt,
    where the cap is not the operative reason (we never re-run those at all) and the
    orphan reports `human-required` so it does not sit behind a green tick; at most
    five runs are healed per
    tick, and a recovery pass cut short by a rate limit still reports the slots it
    already spent, so the abort cannot buy five more; a refused cancel or re-run
    (403 when a human got there first) is
    logged and left for the next tick. A pre-cancel evidence re-read that fails on a
    one-off error defers and stays green, but one that fails on a RATE LIMIT carries
    `aborted-rate-limited` and reds the tick: a limit is a condition, not a one-off,
    so every tick would otherwise defer and look healthy while the orphan keeps
    parking later pushes behind it. Once a cancel is accepted the watchdog
    owns the run until it is re-run: it polls to `completed`, escalates to
    `force-cancel` after 90 s, and re-runs each run as it completes inside one
    shared five-minute budget. The whole tick runs inside the script's own
    nine-minute budget, and a re-run is begun only while enough of it remains
    to verify the re-run at its longest (a newer run landing in the window and
    being restored, in turn), so the job's `timeout-minutes` — set above the
    budget — never cuts a restoration off half-way; a re-run that cannot start
    in time is named in an error and left for the recovery pass. Every tick
    logs its OWN footprint -- how many GitHub API calls it made and the last
    `X-RateLimit-Remaining` the API reported -- because this watchdog is a heavy
    consumer of the very shared installation quota whose exhaustion it exists to
    survive: the cancelled index alone is up to ten pages per tick. That reading
    is logged, never enforced. A self-imposed call cap would silently stop
    healing, which is the failure this script ends; read the numbers across a
    few scheduled ticks to judge whether the bounds are sustainable per hour. The
    saturation/outage evidence is re-read once before any run is re-read for
    its cancel and judged against the current wall clock, so a run's own
    re-read sits immediately before its cancel, and a fleet that saturated
    since the top of the tick holds the run (and one that cannot be re-read
    fails closed); a cancel itself is posted only while enough of the budget
    remains to verify its re-run. The API has no conditional cancel or
    re-run, so each mutation is verified after the fact: once a cancel lands, the run's
    conclusion and attempt are read back (a run that finished on its own keeps
    its verdict; one somebody re-ran in the gap is re-run again), and every
    re-run is bracketed by unconditional newest-of-branch checks — before it,
    and again after a short settle. Heal-safety determines whether the watchdog
    may reach that guard; the guard itself treats every heal-safe run alike.
    This keeps a newer run from being left cancelled by the re-run's entry into
    a supersedable concurrency group: the re-run is
    cancelled, that cancellation is waited out (force-cancelled if slow; if it
    still has not completed the tick fails rather than judge), and the newer run is read
    until it reaches a terminal state or the settle window closes (a cancelled
    successor is re-run through the same bracket, so a run landing in *its*
    window is restored in turn, two levels deep at most, unless a yet-newer run
    has taken the branch over; one still running when the window closes is
    never called settled, since a group cancel can land late, and is a named
    failure instead). Every read on that path
    is guarded (and a cancel or re-run whose response was lost is never
    re-posted — it is reconciled from the run's own state, since a repeat on a
    landed mutation is a conflict that would read as a refusal), and every wait is a wall-clock window capped by the tick's
    deadline (API latency counts, not just the sleeps): an API failure keeps the run owned (a status poll that fails is
    retried until the shared deadline names the run; a successor that cannot be
    read for the whole window is a failed outcome that names it), and a read
    that fails before any mutation leaves the run untouched — no API error can
    escape the heal with a cancelled run unnamed. The lookup behind those
    checks matches branch *names*, which forks share, so it is paged until a
    run from the same head repository appears and fails closed — red tick, run
    named — if the listing never reaches ours; a successor that does not settle
    inside the window, a successor that cannot be re-run, and a re-run refusal
    that nobody else's re-run explains all red the tick the same way, so a lost
    verdict is never a green watchdog; a run that outlives the budget is named in an
    error, the job exits 1, and the next tick's recovery pass re-runs it —
    that pass reads recently cancelled `CI` runs, pull requests included,
    recognises the orphan fingerprint on their cancelled jobs (`codebuild-`
    label, no runner name, queued past the threshold when cancelled — a shape a
    healthy run a human stopped never shows, so a deliberate cancel is not
    resurrected), applies the same unconditional newest-of-branch guard, and
    re-runs only those still newest.
    The saturation/outage hold does not apply to it: that hold protects
    finished work, and a cancelled orphan has none left — re-running it into an
    outage leaves it queued until the fleet returns, whereas holding it would
    let the recovery window expire and abandon it silently. It runs before the
    live heals and takes the per-tick cap first, so a sustained backlog of live
    orphans cannot starve it until the window expires. It walks the window
    **oldest first** and classifies at most `RECOVERY_CLASSIFY_READS` (50) runs
    per tick, because classifying one costs a job read. Almost none of the
    cancellation traffic reaches that bound: every `main` push cancels the run it
    supersedes, and a cancelled run that did not live as long as the orphan
    threshold cannot hold a job that queued past it, since a job's queue wait is
    contained in its run's lifetime. Those are skipped for free — of 1000
    consecutive cancelled runs measured over 6.8 days the median lived 4 seconds
    and 2 reached the threshold, so the busiest 90-minute window holds 400
    cancelled runs but 2 candidates. What the bound does spend goes on the runs
    closest to ageing out, and a newer arrival waits for the next tick instead of
    displacing an older orphan; a tail run with less than one schedule interval of
    window left has no next tick, so it is recorded rather than deferred. The same
    zero-read exclusion applies there, so a run that could not have held an orphan
    never asks a human to look. **A GitHub rate limit is
    survivable, not a lost tick.** A 403 or 429 whose body names a rate limit is
    honoured against its `Retry-After` / `X-RateLimit-Reset` with one cheap,
    in-budget wait-and-retry -- the cancelled-recovery pass's reads included, since
    a run with less window left than one schedule interval has no next tick and a
    five-second reset must not cost its verdict; recovery's MUTATIONS are never
    retried, because a cancel or re-run that may be on the wire is never repeated.
    When the reset is too far off, the tick stops
    gathering, acts on the runs it already classified, and ends with an
    `aborted-rate-limited` outcome the summary names. That outcome is a FAILURE
    and the tick exits nonzero, whatever it managed to classify first: the same
    abort skips the cancelled-orphan recovery pass, and recovery is the only
    thing between a cancelled run and the end of its 90-minute window, so
    "the next tick re-lists" is no answer for a run in the final tick-interval of
    that window while the limit persists. The one exception is a refusal whose
    `X-RateLimit-Remaining` header is `0` (judged from the header, never the
    body): the shared installation quota every workflow spends is drained, so a
    red tick would name no run and no action. That abort carries
    `aborted-quota-exhausted` instead, which is not a failed outcome: the tick
    logs a `::warning::` and its summary names the remaining quota and the
    `X-RateLimit-Reset` time. A run it classified before the abort keeps its own
    outcome, so an orphan it saw and could not heal still reds the tick: an
    orphan whose pre-heal re-read or cancel is refused on a rate limit carries
    `aborted-rate-limited` rather than a deferral. What the abort still buys is the work
    already done: one exhausted listing page leaves the runs already classified
    acted on rather than lost. Every other status (401, 404, 5xx) and every
    malformed payload still raises. **The schedule is armed**: `WATCHDOG_ARMED` at the top of the
    workflow is `"true"`, so a scheduled tick cancels and re-runs what it
    classifies, within the per-tick caps below. Detection without action is
    not enough: one stuck `fast-gate.yml` run holds `main`'s single concurrency
    slot, every later push loses its gate to eviction, and `ci.yml` waits on a
    gate that cannot start, up to its 2100-second budget, until somebody sends one
    `POST /actions/runs/<id>/cancel` — the call the armed tick makes itself.
    The hold that would otherwise have refused those heals is cleared by the
    supersession check: a run a newer push has replaced holds no result worth
    protecting, so a busy fleet no longer shields the exact run that is blocking
    the branch -- at attempt 1. Past attempt 1 the heal path refuses the cancel
    itself (a later attempt may be somebody's hand re-run, see below) and the
    tick goes red naming the run. A manual dispatch is
    governed by its own `dry_run` input regardless, so a run can still be
    inspected without acting. A `CI` run in *pending* with no jobs is
    **not** something the watchdog touches — that run is waiting on its
    concurrency group, not on a runner, and healing the run that holds the group
    is what releases it; the step summary names it so the reader knows why it
    waits. **Manual fallback** when the watchdog itself is held queued by
    Actions saturation, or for a run it declined: `gh run cancel <run-id>`, wait
    for the run to report `completed`, then `gh run rerun <run-id>`
    (`gh run rerun <run-id> --failed` keeps the successful jobs but reuses the
    cancelled attempt's `changes` outputs). `workflow_dispatch` with `dry_run: true` (the default
    for a manual dispatch) detects and reports without acting. **A hand re-run is
    safe from the watchdog's cancel once a newer push supersedes it**: a run past
    attempt 1 may be the very `gh run rerun` above, and cancelling a superseded run
    is never followed by a re-run (the heal path declines to re-run a superseded
    run, `superseded-before-cancel` is not a failed outcome, and the recovery pass
    classifies a superseded cancelled run out), so it would be a silent loss. The
    guard sits at the cancel itself, so every route reaches it -- an orphan with
    no fleet hold, and one whose hold the supersession check released alike: for
    any attempt past the first the heal path asks the supersession question
    immediately before cancelling and leaves a superseded (or undecidable) run
    untouched. That is a failed outcome
    (`rerun-attempt-superseded-left-untouched`): the run keeps its concurrency
    group's running slot and the watchdog will never free it, so the tick goes
    red and its log names the `gh run cancel <run-id>` to type. A re-run attempt
    that is still its branch's newest is healed like any orphan. A held
    concurrency group a human is told about is the cheaper failure.
  - **Code layout.** The workflow and the tests see one module,
    `scripts/ci/runner_watchdog.py`. It keeps the knobs, the verdict vocabulary,
    `ApiError`, `LookupInconclusive`, the `Api` protocol and `_safe_text`, plus the
    tick driver (`run_watchdog`), the kicked-tick debounce (`kick_is_redundant`,
    `stand_down`), the step summary and the entry point. Everything else lives in
    one module per stage of the `scripts/ci/runner_watchdog_parts/` package, and new
    logic for a stage goes to its module:
    - `client`: the GitHub REST transport (`GitHubApi`). A read is retried once on a
      transient failure, a mutation is never retried, and a refused request carries
      its rate-limit hints.
    - `classify`: the run model (`RunVerdict`, `Policy`), the routing-label reading,
      the verdict of a live or a cancelled run, and the dispatch evidence.
    - `heal_safety`: whether a workflow's runs may be cancelled and re-run, from the
      declared sets and from the workflow's own text at the run's revision.
    - `listing`: the repo-wide run listings, the per-tick job-read bound and the job
      reads.
    - `supersession`: whether a newer run carries the branch's or pull request's
      verdict.
    - `heal`: the hold decision, the cancel, the verified re-run and the yield to a
      successor.
    - `recovery`: a later tick's pass over the cancelled orphans nobody re-ran.

    A knob or function a test patches on the script is read by the owners as
    `runner_watchdog.<name>` at call time, so the patch reaches them.
    `test/test_runner_watchdog_parts.py` pins that, and that the script runs from a
    copy of `scripts/ci` alone.
  - **Trust model.** A self-hosted runner exposes its host identity to the job it
    runs; that is inherent, not something this PR adds. What bounds it: only runs
    triggered by accounts that can push here reach the runner (forks never do);
    the runner role can write one log group and mint a GitHub token from one
    connection, nothing else, in an account holding nothing else; and an alert fires on
    any token minted through that connection by anything other than CodeBuild's own
    runner registration. The residual — a job step minting a GitHub App token whose
    repository permissions may exceed a writer's — is detected, not prevented.
    Two recommended controls are **not yet in place**: an organization-level
    ruleset on `main` whose bypass excludes GitHub Apps (drafted; needs an org
    owner), and a check that the App installation is scoped to this repository
    alone (needs repository-settings access).
  - **Pilot exit condition.** The pilot ends on whichever comes first: **50
    non-fork `CI` runs** with the second wave in place or **2026-10-10**. The
    second wave went in one day after the first, on the first wave's early data
    (every `cfn-lint` build started 18–21 s after the job was queued) plus the
    second wave's own first run (all ten jobs it routed, same 18–21 s); that is a
    small sample, which is why the criterion below now covers the whole routed
    set rather than gating a further expansion. Keep the routing only if the
    median queue-to-start on CodeBuild stays under 60 s and no routed job waits
    longer than the hosted baseline's mean (155 s) for a runner; otherwise roll
    it back. Migrating the feasible jobs together in one PR does not waive this
    queue-retention criterion. Record Linux and Windows startup evidence separately;
    a running job or a successful test result does not establish acceptable queue
    latency. Namespace-dependent jobs (`backend-test-sandbox`,
    `e2e-private-namespace`), the Task Scheduler pod boot canary, the IPv6 and
    strict kernel-lock legs, Linux packaging and macOS retain hosted runners.
    Record the measured outcome so this entry does not become a permanent one-off.

- **The macOS peer-identity canary is asserted by name.** `pytest -q` does not name
  passing tests and a skip exits 0, so a canary that quietly stopped running (a
  changed `skipif`, a collection change) would leave the job green while the gate
  it proves went unverified. The step runs that one node id with `-v` and greps for
  `1 passed`. The same job runs `website/electron/test/mac-prepare.test.js` by name and
  fails when one of its tests skips: `mac-switch.py`, which puts a prepared update in the
  Mac app's place, runs on macOS only.
- **`backend-test-sandbox` fails loudly rather than skipping.** It clears
  `kernel.apparmor_restrict_unprivileged_userns`, then runs `unshare --mount
  --map-root-user true` as a probe. If the runner image ever stops allowing the
  namespace, the job fails instead of letting the suite silently skip and the gate
  go green having asserted nothing. This is what gives the `hooks.py`
  sensitive-path keystone real CI coverage.
- **`backend-test-crew-container` cannot go green by skipping.** Installing the
  image's runtime dependencies in a dedicated lane fixes one instance of the
  problem; the mechanism that caused it, a conftest that answers a missing
  dependency with `collect_ignore_glob`, so the whole suite reads as present while
  executing zero times, survives any dependency rename or extras split. So the lane
  that installs them also sets `CREW_CONTAINER_TESTS_REQUIRED=1`, and under that
  variable the suite refuses to skip: a missing dependency or a host that is not Linux is a
  collection error, every `test_*.py` that defines a test function must contribute at
  least one collected item, every `test*` name the source declares must yield an item
  of its own, and the total must sit at or above `_MIN_COLLECTED` while running no
  more than `_FLOOR_MARGIN` above it. That last bound is what keeps the floor honest:
  a hand-written floor left behind by a growing suite stops measuring anything, so
  the collection outrunning it is an error rather than a cushion, and the message
  names the value to write. Its accepted cost is a merge race: two branches may each
  add up to `_FLOOR_MARGIN` tests, clear the bound separately, and compose past it
  without either one editing the constant, so the lane can red on `main` for a commit
  that did not grow the suite. That is a one-integer follow-up rather than a
  regression, and the error message says so. The variable can only ever turn a skip
  into a failure, never the reverse, so setting it can hide nothing. A passing
  required collection prints one line in the terminal summary: the collected
  count, the `_MIN_COLLECTED` floor and the growth headroom still left inside
  `_FLOOR_MARGIN`, so drift toward the bound is read on green runs before it
  reds. This is the same shape as
  `backend-test-sandbox`'s `unshare` probe, moved inside the instrument.
- **`coverage-gate` is fail-closed, and the split made that load-bearing.** It runs
  `if: !cancelled()` and its first step converts any non-success upstream result into an
  explicit failure, because GitHub treats a **skipped** required check as satisfied.
  That was already the right shape when the only way to skip a test job was a path
  filter or a failed dependency. It is now the mechanism that keeps the whole
  `await-fast-gate` design honest: a red gate deliberately SKIPS `backend-test` and
  `frontend-test`, and without this step a required Coverage Gate would skip with
  them and be reported as satisfied — so the barrier that exists to save runner time
  would also have quietly removed the coverage floor. The `if: !cancelled()` is what
  makes it emit a real verdict, and the first step is what makes that verdict red.
  A failed or cancelled lint job skips `lint-gate` and the shards the same way, so
  the first step checks the two lint results before the shards and names lint. A
  run the workflow itself cancelled (a superseded revision) emits none, while a job
  that hit its own timeout is cancelled alone and still turns the gate red.
  `frontend-coverage-merge` carries the other half of the same problem and solves it
  the opposite way: its `!cancelled()` needed an explicit
  `needs.frontend-test.result != 'skipped'` clause, because a skipped shard set has
  nothing to stitch and the merge would otherwise go red for missing an artifact
  instead of for the gate the developer actually has to fix. A FAILED shard set still
  has something to stitch, which is why the clause names `skipped` and not both. It
  also compares the raw line-rate and rounds only for display, so 89.95% cannot pass
  a 90% floor.
- **`coverage-gate` enforces two different shapes.** The project floors
  (`BACKEND_MIN`, `FRONTEND_MIN`) compare one lane-wide average; the per-file floor
  (`PER_FILE_MIN`, `scripts/check_per_file_coverage.py`) requires *every measured
  file* to clear it. Both are needed because an average is satisfiable without
  touching the files that carry the risk — a well-covered large file pays for a
  bare small one. The per-file gate exempts only the files listed in
  `.github/coverage-baselines/{backend,frontend}.txt`, and that list may only
  shrink: an unlisted file below the floor fails, a listed file that slides further
  fails, and a listed file that *clears* the floor by the same noise band fails
  until it is removed. Refresh with `--update-baseline`, which **prunes only** —
  it cannot add a path or rewrite a recorded rate, so neither a new offender nor a
  regression can be cleared by refreshing instead of by adding tests; seeding a
  new lane is a separate `--seed-baseline`. The floor's rationale and measured
  cost live in the script's docstring, not here, so they cannot go stale in two
  places. Per-file enforcement is skipped for a lane whose suite ran as a
  coverage-free subset, because subset rates are not comparable to a baseline
  recorded on the full suite.
- **`eslint src/ --max-warnings 0` is a hard ceiling, not a stored baseline.**
  The tree carries no warnings, so any warning a change introduces fails this
  job. Never lift the ceiling to admit one: a ceiling above the measured count is
  a budget new warnings land inside without anyone seeing them, and a warning
  admitted that way is indistinguishable from the rest. Fix it, or suppress that
  one line with `// eslint-disable-next-line <rule> -- <why the code is correct>`,
  which is reviewable in the diff where a lifted ceiling is not.
  `test_eslint_warning_ceiling.py` pins the zero and pins that `ci.yml` declares
  exactly one ceiling, so it cannot be lifted quietly — and because the value is
  fixed rather than measured, naming it here cannot go stale.
- **The i18n chain separates diff-scoped zero-tolerance checks, whole-repo hard
  zeros, a whole-repo growth ceiling, and report-only measurements.** The first
  three classes can fail; report-only rows cannot. Full rules:
  [i18n-gates.md](i18n-gates.md).
- **Every gate that needs a base ref fails rather than skipping when it cannot
  resolve one.** `actions/checkout` fetches depth 1, so
  `.github/scripts/resolve-i18n-base.sh` fetches the one commit and exits non-zero
  if it cannot; a gate that cannot run must fail, not pass.
- **`I18N_BASE_REF` is `pull_request.base.sha`, not `origin/main`.** The base tip is
  a moving target measured at step time while the checked-out tree is a snapshot
  from job start, so anything landing on `main` in between would appear only on the
  base side and be charged to every PR in that window.
- **The e2e gateway boots with `KIROCREW_STRICT_ON_LOOP_PERSIST=1`**, so an
  un-offloaded session-JSONL mutator that enters the lock on the event loop raises
  and fails the gate at PR time. `KIROCREW_E2E_REQUIRE=1` turns an
  environment-resolution miss into a hard failure, since a skipped suite would
  otherwise count as a pass having run zero browser specs. Details:
  [e2e-gate.md](e2e-gate.md).

### Expand a bash array the `+` way, not the quoted way

In a workflow `run:` block, write an array's value expansion as
`${arr[@]+"${arr[@]}"}` rather than `"${arr[@]}"`. Bash only stopped treating an
EMPTY array's expansion as an unset variable in 4.4, and macOS ships 3.2.57 as
`/bin/bash`, so under `set -u` the quoted form aborts the whole step with
`arr[@]: unbound variable` the moment the array happens to be empty. The `+` form
expands to nothing when the array is unset or empty and to every element
otherwise, on every bash, so it changes nothing about how Actions runs these
scripts on Linux.

That matters because these scripts do not only run on the Actions runner: about
two dozen tests EXTRACT a `run:` block and execute it with the host `bash`
(`test_pr_readiness_evaluate.py`, `test_fork_pr_description_workflow.py`,
`test_release_macos_fail_closed.py`, and others), so the macOS suite above runs
this shell under 3.2. A count guard is not a substitute: the array that cost a
nightly HAD one, and was emptied again after it, which is why
`test_workflow_array_expansion_bash32.py` asks for the local form at the
expansion instead of reasoning about reachability.

### A runner image move and `playwright install`

Before a job moves to a new runner image, or a runner label starts serving one,
check that the pinned Playwright (`@playwright/test` in `website/package.json`)
has a host entry for that OS. Playwright refuses to install a browser on a host
it does not know: when `kirocrew-linux-4-core` moved to ubuntu 26.04, Playwright
1.58.2 stopped every `npx playwright install chromium` with `Playwright does not
support chromium on ubuntu26.04-x64`, and Render Benchmark, i18n Render Gate and
the fork E2E job went red on every PR and on `main`.

So every `playwright install` step in `.github/workflows/` either runs on an
image the pinned Playwright supports, or carries the host-platform guard that
`ci.yml`'s `Install Playwright browser (Chromium)` steps carry (added in #37653):
on ubuntu 26.04 or later it sets `PLAYWRIGHT_HOST_PLATFORM_OVERRIDE` to the
ubuntu24.04 build in the step's shell, before the install, and writes it to
`$GITHUB_ENV` so the later steps that launch the browser resolve the same build.
A job-level or workflow-level `env` entry for that variable counts too.
`test_workflow_playwright_host_guard.py` checks each install step for it, so a
new one without the guard fails in Backend Tests.

The guard is a stopgap: Playwright prints `your OS is not officially supported`
and runs the 24.04 build. The real fix is to bump Playwright from 1.58.2 to a
release with a native ubuntu26.04 host entry (1.65.1 has one), then remove the
guard and its test together.

### A job that installs the project's wheel pins its Python

Every workflow job that `pip install`s this project (the built wheel, or `.`)
selects its interpreter first with the SHA-pinned `actions/setup-python` and an
explicit `python-version`, then runs pip, `venv` and the scripts from that
interpreter. It never uses the runner image's own `python3`. That interpreter moves
with the image, and the wheel's pins are resolved against it. When
`kirocrew-linux-4-core` moved to ubuntu 26.04, its `python3` became 3.14. The
only cp314 x86_64 wheel of `pysqlite3-binary` is `0.5.4.post2`, which
`setup.cfg` excludes (#32424). So the platform-wheel gate that #39770 added to
`publish-cli.yml` without `setup-python` failed on the scheduled nightly with
`No matching distribution found for pysqlite3-binary!=0.5.4.post2,>=0.5.4`
(#40371, fixed by #40354). Use the version the lane that built the wheel uses
(`build-wheel.yml`, `build-platform-wheels.yml`: `3.12`). A stdlib-only step that
installs nothing may still use the image's `python3`.

### Python 3.14 runs in its own advisory lane

Every lane above runs on the `requires-python` floor, 3.12. `python-next.yml`
runs the same backend on 3.14 before anything ships on it, so a break shows up
as one change rather than a migration. It is a separate workflow for the same
reason as `macos-on-demand.yml`: a job inside `ci.yml` holds that workflow's
completion even with `continue-on-error`, and readiness waits on it. It is absent
from both of `pr-readiness.yml`'s lists, so a red run here holds no merge;
`test/test_ci_python_next_import_sweep.py` pins that absence.

| Job | When | What |
|---|---|---|
| `sweep` | every non-draft pull request, `workflow_dispatch` | installs `.[voice,desktop,otlp]` and the `dev` group on 3.14 (a dependency with no 3.14 wheel fails here), then `scripts/ci/python_next_import_sweep.py`: every `.py` compiles with no `SyntaxWarning` (PEP 765's `return`/`break`/`continue` in `finally`), and every module in a regular `kiro_crew` package imports |
| `tests` | `workflow_dispatch`, and a pull request that carries `ci:py314` or changes `python-next.yml` or the sweep script | the backend suite in eight file shards, four at a time, `--no-cov`, on the large CodeBuild fleet for an admitted run and `kirocrew-linux-4-core` otherwise. The label is read at the next push |

The test step sets `ulimit -s 8192`. From 3.14 the C stack decides how deep a JSON
document may nest, and the fleet's container allows far more than those 8 MiB, the
ordinary Linux limit: without the line `json.loads` accepts 2^18 levels there, and
every test that needs a document it refuses fails.

The suite is not scheduled yet: it still has known 3.14 failures (#43307), and a
nightly that is red every night reports nothing new. The schedule, and a row in
`scheduled-failure-watch.yml`, come once the suite is green on 3.14. A 3.14 change
that has to keep working on 3.12 is written for both. The lane does
not run free-threaded 3.14t: that needs a cp314t wheel of every compiled
dependency first. When the shipped interpreter moves, the guard for it belongs in
`ci.yml`'s matrix and this lane moves on to the next version.

### The adoption pins are re-measured in their own advisory lane

`adoption-pin-verify.yml` runs `scripts/adoption_pin.py verify`, which clones each
row of `src/kiro_crew/apps/adoption-pins.json` at its commit, downloads its codeload
archive, and checks the row against both and against core's current adoption rules.
A row can go stale without its own file changing: a new grant family or seam level in
core moves what the tool expects of a row nobody touched. Like `python-next.yml`
it is absent from both of `pr-readiness.yml`'s lists, so a red run holds no merge;
`test/test_adoption_pin_verify_workflow.py` pins that absence.

| Job | When | What |
|---|---|---|
| `verify` | a pull request that changes the pin table, `adoption_pin.py`, `point_grants.py`, `backend_sdk/__init__.py`, `audit_sdk.py`, `agent_mcp_policy_entry.py`, `app_sdk_level.py`, a level file under `apps/sdk_levels/`, `apps/version.py`, a `builtin_adoption_*.py` module or the workflow; daily at 09:41 UTC; `workflow_dispatch` | on the CodeBuild fleet for an admitted pull request, else the group: full-history blobless checkout (the tool re-derives each `deletedCopy` from the commit that deleted the wheel copy), the backend installed on 3.12, then `verify`, whose output is the job summary. Read-only token and no secret, so a fork's pull request runs it the same way; the clones and downloads are anonymous and reach only the pinned public repositories on `github.com` and `codeload.github.com` |
| `track` | every run that is not a pull request, red or green | keeps ONE issue, labelled `adoption-pin-verify` and titled `adoption_pin.py verify is failing on main`, found by label and exact title through the issues API. A red `verify` opens it with the lines the tool printed for the failing rows and the run link, or comments the same on the open one; a green one closes it with a comment. It is the only job with `issues: write`, and it writes only on `refs/heads/main`: on any other ref it logs the action and the body it would post. It calls `gh` through `.github/actions/gh-rate-limit` |

Every row is checked whatever the rows before it did. A row whose measured fields
differ, a row with a `deletedCopy` whose pinned `minKiroCrewVersion` is newer than
the checkout's own version (a release cut from that tree would refuse the pin
`host_too_old` with no copy to fall back on), and a row the tool refuses outright (a
refused tree, a `minAppSdkLevel` below the tree's seams, a tree wider than the frozen
copy, a failed clone or download) are each reported with their message, and the run
goes on to the next row. A row that does not validate is reported and the rows that
do are still checked. The run ends with a line naming every failing row and exits 1
when there is one, so a red run names every row to fix, not only the first in name
order.

### A change to a nightly-only or release-only workflow says how it was verified

PR CI never runs the jobs that only the nightly schedule, a release push or a
manual dispatch reach: `nightly.yml`, `publish-cli.yml`, `release.yml`,
`release-lts.yml` and the reusable workflows only they call. A green PR therefore
proves nothing about a job added or changed there, and the first run is the
scheduled nightly, after merge. A PR that adds or changes such a job says in its
description how the changed job was exercised: a test that extracts and runs the
`run:` block, the exact local reproduction of the step against the same
interpreter and inputs, or, for a workflow that publishes nothing, a
`workflow_dispatch` run of the branch (link it; for the CLI lane that is
`gh workflow run verify-cli-publish.yml --ref <branch>`). Never dispatch a publishing
workflow from a branch to prove a change. If none
of these was possible, the description says so. A change that only edits
comments or a guard already covered by a test needs no extra proof.

## `build.yml`: the artifacts still build

PR-time proof only, no publishing.

- **`build-wheel`** builds the frontend, stages it into the package, builds the
  wheel, then `pip install dist/*.whl` and `kirocrew --version` as a smoke test.
  Bare `--version` is a pre-dispatch fast-path (see
  `docs/system-specs/modules/cli.md`), so it proves the console script exists
  and exits 0 — not that `kiro_crew.cli`'s import chain resolves. An
  `import kiro_crew.cli` probe is what carries that meaning; the wheel lane
  does not run one, so an undeclared runtime dependency reaches gateway boot
  before any pip-install lane fails.
- **`desktop-matrix`** resolves the `build-desktop` matrix: `macos-15` joins
  it only when a packaging-sensitive path changed on a PR, and non-PR runs
  include all three legs. The PR decision comes from a local git diff, so the
  job holds only `contents: read`, not `pull-requests: read`.
- **`build-desktop`** builds the Electron app unsigned through `make desktop` on
  `ubuntu-22.04` and `ubuntu-22.04-arm` for every PR, plus `macos-15` when the
  matrix includes it, and every instantiated leg uploads its artifacts.
  The `ubuntu-22.04` leg runs on the large CodeBuild fleet label when
  `desktop-matrix`'s `runner` step admits the run (the same actor, event and
  fork rule as `ci.yml`'s `changes` resolver); otherwise it stays on hosted
  `ubuntu-22.04`. The fleet image is `standard:7.0` (Ubuntu 22.04, glibc 2.35,
  `rpm` installed), so the AppImage's glibc floor does not move. The job name
  and `matrix.os` stay `ubuntu-22.04`. The arm64 and macOS legs stay hosted,
  and `build-desktop.yml`, which builds the shipped bytes, is unchanged.
- **`smoke-install-macos`** runs when the matrix includes `macos-15`: it
  installs the DMG with `scripts/smoke-macos-install.sh`, launches the app,
  checks that the packaged gateway answers `/api/ready` with the bundled KAS
  engine handed to it (`KIROCREW_BUNDLED_KAS_DIR` read off the gateway child,
  and the installed `kirocrew kas status` reporting `(built into the app)` from
  that root; `BUNDLE_KAS=0` skips the KAS part with a logged line), and refuses
  a tree that carries a kiro-cli, which the app never ships.
  `build-desktop.yml` in the release lane runs the same script.
- **`build-windows-installer`** assembles the real python-build-standalone backend
  payload, builds and silently installs the NSIS artifact, then runs the installed
  gateway and bytecode-floor checks. See [e2e-gate.md](e2e-gate.md#buildymls-installer-job-boots-the-gateway-it-installed-on-every-qualifying-pr).
  It is hosted-only, so on a PR it runs only when `desktop-matrix`'s
  `windows_installer` filter matched a Windows-packaging input (Electron config,
  `packaging/`, the installer test, the wheel's packaging metadata, the
  gateway leg's entry modules). A merge group always runs it; a push to main
  runs it unless it is queue-landed (`MERGE_QUEUE_ENABLED` `'true'` and the
  merge queue as the push's actor). Other `src/` changes are
  covered per PR by `backend-test-windows` and proven installed at merge.

**Only the smoked legs RUN the bundled backend.** `build-desktop` here and
`build-desktop.yml` in the release lane both build the real `kirocrew-backend`
tree via `packaging/build-desktop.sh` — which provisions a
python-build-standalone interpreter and pip-installs the project into it. The
macOS leg is then installed and booted by `smoke-install-macos`, and `ci.yml`'s
`linux-packaging` job builds and smoke-installs the Linux packages in their
target distros on a packaging-path change. The Linux `build-desktop` legs here
only upload the artifact, and the wheel lane runs `kirocrew --version`, which
proves startup only because the `--version` fast-path lands before dispatch.
So on a PR that does not select the macOS leg or `linux-packaging`, a packaging
change that breaks the packaged app (a layout change, a launcher rename, a
dependency that fails to install into the bundled interpreter) passes every
gate: the tests that cover packaged-app behavior monkeypatch `sys.frozen` and
`sys.executable`, so they stay green against a simulated environment.

## `issue-gate.yml`: every PR traces to a sized issue (PAUSED)

Nothing else stops a feature or fix from being built on impulse, reviewed on its
own terms and merged with no record of why it exists or whether anyone agreed it
should. Issues already carry that record, and `Issue Gate` is the link that makes
a pull request consult it.

**Paused.** `GATE_ENFORCED` in the workflow is `"false"`: the job logs a notice,
writes a one-line job summary and passes before it reads the PR or any issue, so
it costs no API quota and blocks nothing. The reason is that the rule reads labels
the Captain writes, and the Captain's scheduled scan is not running yet; with no
labels arriving, every PR -- forks first -- would sit red on an issue nobody can
label. To switch the rule on, set `GATE_ENFORCED: "true"`; any value other than
`"true"` or `"false"` fails the job closed, so a typo can never read as "paused".
`test/test_issue_gate_refs.py` pins the switch as a literal boolean and runs the
step script, in both positions, against a stubbed `gh`.

**How it is enforced.** `PR Readiness` is the one status the branch ruleset
requires, so the gate is enrolled as a lane in `pr-readiness.yml`'s spec list
(`issue-gate.yml|Issue Gate`, appended beside `Code Review` because both run on
`pull_request` with no base filter and a read token, forks and stacked PRs
included) and in its `workflow_run` trigger list. A lane that list omits is a gate
that can go red without reddening the PR -- that is why enrolment is here and not
a second branch-protection entry. The merge queue needs no `merge_group` run of
the file: the queue's own `PR Readiness` poll admits only heads whose pull-request
verdict already included this lane.

**Who writes the triage state.** Not a workflow in this repository.
`issue-triage.yml` writes only `channel:`, the fixed type set, `area:` and
`platform:`. The Captain -- the maintainer-operated Kiro Crew triage crew (the
Issue Radar crews running against this repository) -- scans issues that carry no
tier and writes one of `tier:T1` .. `tier:T4`. It also marks the issue
`pending-triage`. `tier:T1` and `tier:T2` issues are handed to everyone and need
nothing more. A `tier:T3` or `tier:T4` issue is synced to the maintainers' task
tracker; its point of contact reads it and flips `pending-triage` to `triaged`.
A tier says how big the work is; it does not say anyone has looked, which is why
`pending-triage` / `triaged` exist as a separate pair. The older `needs-triage`
label and the verdict labels (`auto-fixable`, `needs-investigation`,
`needs-human`) are the Issue Radar dispatch pipeline's own state: they decide who
runs an issue, not whether a PR may merge, and the gate no longer reads them.
This repository holds the label contract (`TIER_LABELS`, `TIER_PASS_LABELS`,
`TIER_REVIEW_LABELS`, `PENDING_LABEL`, `TRIAGED_LABEL` in the workflow) and not
the crew itself, so a change to the label set is a change in both places.

**One grammar.** Which issues a body declares is decided by
`.github/scripts/issue_gate_refs.py`, an adapter onto the declaration grammar
`kirocrew-prepare-pr/scripts/pr_status.py` exports as its one public entry point
`declared_issue_numbers(body, repo)` -- the masking and the issue targets the
local kirocrew-prepare-pr loop uses too, so a change there reaches the gate and nothing is
re-derived in the workflow (a hand-rolled grep there, or an adapter rewrapping a
private pattern, drifts unnoticed). By reference to that grammar: a line that
starts (three columns of indent at most, an optional bullet) with a closing verb
(`close|closes|closed`, `fix|fixes|fixed`, `resolve|resolves|resolved` -- the
issue auto-closes on merge) or a non-closing `Refs` / `Part of` (the issue stays
open), plus `#N`, `OWNER/REPO#N` or a github.com issue URL, after HTML comments,
fenced code blocks (an unclosed fence through end of body) and inline code spans
are masked; every reference on that line is read, and what follows is free, so
`Fixes #123 (the Windows half)` counts. The PR template's own `<!-- ... Fixes
#123 -->` hint, a `>`-quoted or inline-code `Closes #N`, a four-column code line,
a reference buried mid-sentence and a bare `#N` are not declarations. Only
references naming this repository count, and a URL only on the github.com host,
since GitHub resolves nothing from `https://example.com/.../issues/N`; that rule
is part of the grammar itself, the adapter adds nothing to it. The tier and triage label
names the gate reads are pinned by `TestLabelContract` in
`test/test_issue_gate_refs.py`, the one in-repo place both sides of the contract
can read, so a rename shows up as a red test rather than as every PR going red.

The gate asks which issue the work is FOR, not what closes. That is why the
non-closing verbs count here: an author shipping half of an issue writes `Part of
#N`, the gate checks the same tier and triage labels, and the issue stays open for the rest;
`Closes #N` is the author saying the merge finishes it. `pr_status.py`'s own
`NOTICE:` path answers a different question (why did the HOST resolve no closure)
and keeps its whole-line, closing-verbs-only classifier for it -- but it no longer
accepts a `no linked issue:` opt-out line the gate would reject; its `NOTICE:`
names the gate instead. A body declaring
more than `MAX_DECLARED` (20) distinct issues is a finding, not a read: each
declared issue is an API call against the shared hourly token pool, from a body an
author controls, and a PR for that many issues is a PR to split.
`test/test_issue_gate_refs.py` and the `declared_issue_numbers` tests in
`test/test_prepare_pr_status_issue_links.py` pin all of this.

**The grammar comes from the default branch, not the PR.** The workflow checks
out the repository's default branch at run time -- which the PR cannot write -- and
runs the adapter from there, so a PR cannot change what counts as a declaration
without that change first landing on `main`. Nothing from the PR's tree is
executed. The default branch rather than `pull_request.base.sha` on purpose: a
stacked PR's base is a feature branch, and one cut before the gate landed would
carry no grammar script and read as bootstrap. The workflow FILE is still read
from the merge ref, as every `pull_request` lane here is; the repository's answer
to that is the fork approval gate and CODEOWNERS review (see
`fork-workflow-guard.yml`), not something this lane can fix alone. Bootstrap: a
default branch that predates the gate has no grammar script; that state is skipped
with a notice, never filled by running PR code, and is dead once the gate is on
`main`.

**The rule, in full.** The visible body declares at least one issue of this
repository. Every declared number must be an issue (not a pull request), not
closed as `not_planned`, and carry exactly one tier label (`TIER_LABELS`:
`tier:T1` a bug whose fix keeps the design, `tier:T2` a small additive feature,
`tier:T3` a change to an existing experience that needs a one-pager, `tier:T4` a
new concept that needs a design review). None, or two, means nobody has settled
how big the work is, so the gate reds rather than guessing. Then the tier decides:

| Tier on the issue | Issue Gate |
|---|---|
| none, or more than one | red |
| `tier:T1`, `tier:T2` | green, whatever triage labels it carries |
| `tier:T3`, `tier:T4` with `triaged` | green |
| `tier:T3`, `tier:T4` with `pending-triage`, or with neither | red until a person flips it to `triaged` |
| `tier:T3`, `tier:T4` with both `pending-triage` and `triaged` | red; remove `pending-triage` |

The big tiers wait on a person for everyone, fork PRs and in-repo PRs alike: a
maintainer who wants one through sooner applies the `issue-gate: waived` label.
One bad reference fails the whole PR: a sized issue beside an unsized one is
still work nobody sized. The job summary lists each problem and says how to go
green: once the label lands the check re-runs on its own (below), and any edit to
the description re-runs it too, with no push.

**A label landing on the issue re-runs a red gate.** A label on an issue is not
an event on any pull request, so a PR whose gate went red before its issue was
tiered, or before a `tier:T3` / `tier:T4` one was flipped to `triaged`, would
stay red after the label landed. `issue-gate-retrigger.yml` closes that: on
`issues: labeled` / `unlabeled`, a job-level `if:` drops every label the gate does
not read before a runner starts; then, for each open PR of this repository among
the issue's last 100 cross-references, it re-runs the newest `Issue Gate` run on
the PR's head with `gh run rerun --failed` if, and only if, that run failed. The
run is matched on the head's repository and branch as well as its SHA, because two
open PRs can share a head SHA and the newest run on it may be the other PR's. The
re-run reads the body and the labels from the API, so it judges today's state; a
green, running or absent run is left alone, and an absent run is one the head's
check-runs do not name either. The new attempt reaches `PR Readiness`
through `pr-readiness-sweep.yml`'s re-run path. GitHub refuses a re-run more than
30 days after the run started; that PR, like one whose run was still in flight
when the label landed, goes green on a description edit. The job checks out
nothing, its step reads only the issue number from the event, and it holds
`actions: write` plus reads. `TestRetrigger` in `test/test_issue_gate_refs.py`
pins its label filter to the gate's and runs its step against a stubbed `gh`.

Deterministic on purpose: no model, one checkout of the default branch (for the
grammar, nothing built), two API reads. The body is read from the API at run time rather than from
the event payload, and `edited` and `labeled` are in the trigger list, so adding
`Closes #N` to the description (or the waiver label) turns the check green
without a no-op push. Every read fails closed -- an unreadable body or issue reds
the check naming the read as the cause, re-runnable -- because a lane that passes
on "nothing found" after reading nothing is the polarity `Screenshot Evidence`
already had to fix once. The step keeps the runner's default `bash -e` and takes
every verdict-bearing exit status (an API read, the grammar script) through `if`,
so `-e` can only stop the step on a genuine bug, never skip the 404 or
read-failure branch. The body is untrusted author input and only ever reaches the
grammar script on stdin.

**Two exemptions, both visible in the run log.** The `dependabot[bot]` author is
skipped with a notice: its PRs are generated from a manifest and have no issue to
point at. `github-actions[bot]` is deliberately not exempted: this repository
leaves "Allow GitHub Actions to create and approve pull requests" off (see
`test-durations.yml`), so no PR can carry that author and an arm for it would be
dead code claiming coverage. The `issue-gate: waived`
label, applied by a maintainer, is the manual override: it waives the requirement
with a WARNING, whatever the issue's labels say. A maintainer uses it for a
`tier:T3` / `tier:T4` issue nobody has read yet, an unsized issue, a fork PR the
maintainers want through, a production fire (whose issue is written once the fire
is out) and a release PR -- the version-drop and
CHANGELOG-section PRs that [release](../build/release.md) describes, which are
maintainer work with no tracking issue. There is no self-service body marker:
unlike the screenshot waiver, the whole point of this gate is that someone other
than the author agreed to the work, so the override has to be a maintainer
action (only a user with triage rights can apply a label).

**Not a goal here, and what a stall looks like.** An issue is expected to get its
tier from the Captain's scan soon after it is filed. One that sits with no tier,
or a `tier:T3` / `tier:T4` one that sits in `pending-triage`, is a defect in the
Captain or its hand-off, to be reported as such; it is never a reason to pick the
issue up unsized, and the gate deliberately has no "silence means yes"
fallback. Nothing in this repository alarms on that overdue state: the
crew runs outside `.github/`, and no in-repo overdue sweep is planned. A
stalled crew is visible as PRs red on "no tier label" or
"still waiting for a person"; the maintainer's per-PR fallback is the
`issue-gate: waived` label, and a run of those waivers is the signal to go fix
the crew, not to loosen the gate. The cost this puts on a drive-by contributor
-- a one-line fix waits on a tier too -- is accepted by the maintainer as the
price of the rule (decided in
[#16064](https://github.com/kirodotdev/KiroCrew/issues/16064)); a lighter path
for trivial fixes is a policy change to propose on an issue, not a waiver to add
here.

**Issue-less PR shapes this repository produces, and their path through the
gate.** A `deferred-finding` issue filed from an accept-and-defer disposition
needs no extra label: once the gate is on, the Captain tiers it like any other
untiered issue and the follow-up PR can pass. The three pull requests scheduled workflows
generate -- `test-durations.yml` (`chore(test): refresh .test_durations`),
`add-contributor.yml` (`docs: add new contributors to README`) and
`memory-benchmark.yml` (`chore(bench): accept new memory-benchmark baseline`) --
are opened by a maintainer from a compare link, so their author is human and no
bot exemption applies; each generated body and each compare-link notice now
carries `Part of #16362`, the standing tracking issue for workflow-generated PRs,
so the gate passes mechanically once that issue is tiered. The release
version-drop PR uses the waiver label, above.

**Known residual.** The retrigger re-runs only a FAILED gate, and only on a label
event. An issue that is closed as not planned, or loses its tier or `triaged`
label, after the PR's
last `opened` / `synchronize` / `reopened` / `edited` / `labeled` / `unlabeled` event
and before merge is not re-read on a PR whose gate is already green, and
`pr-readiness-sweep.yml` re-fires the readiness recompute, not the
Issue Gate lane (its whole-design-review re-run path, #13100, covers only the three
whole-design lanes). Both reversals are deliberate maintainer writes that no
workflow in
`.github/` performs, the window closes on any PR activity, and the remedy is a
revert, so re-running green gates on them is left out. Closing and reopening an
issue is not a label event either, so a reopen re-runs nothing.

## `pr-policy.yml`: read-only policies, one runner

`PR Size`, `PR Scope`, `Cross-Platform Portability`, `Spec Touch` and `Screenshot
Evidence` are steps of one job, `PR Policy`. Each is a check doing under a minute of
work, so as a one-job workflow of its own the runner start is the cost, once per
policy per push at about 1,450 pushes a day, and three of them again on every
`edited`, `labeled` and `unlabeled` event. The fold is one runner start per event;
the scripts, thresholds and waiver labels (`posix-only-approved`, `no-screenshots`)
are unchanged, and each policy's own section below still describes it. The
portability scan is `.github/scripts/portability_scan.py`, so the pre-push gate runs
the same code; the job runs the default branch's copy.

Four rules make the sharing safe:

- **Read-only is the admission rule.** Permissions are per job, so every step shares
  one token, and that token is `pull-requests: read`. A policy that needs a write
  scope keeps its own workflow: `Dependency License Gate` (`dependency-review.yml`)
  stays separate because `actions/dependency-review-action` posts its failure summary
  as a PR comment, and folding it in would hand the write scope to the policies
  that only read.
- **Every policy runs on every event the workflow subscribes to.** The check is one
  row, and a run replaces that row for its head SHA. A step that skipped on `edited`
  would let a body edit turn green a head whose push had a red policy. So no step
  carries an event filter. The cost is that PR Size and PR Scope also run on label
  and body events (one `GET pulls/<n>` and a `git diff`).
- **A red policy does not stop the others.** Every step is `continue-on-error`; the
  last step reads each outcome, writes one `::error title=<policy>` annotation per
  red one and fails the job. The Checks tab names the policy without opening the log,
  and the step summary lists every outcome so a green run shows what it judged.
- **PR Size's and Spec Touch's scripts are the default branch's.** The job checks out
  the pull request's merge commit at depth 2 for the diff policies, and the default
  branch's `.github/scripts` under `base/` for `pr_size.py` and `spec_touch.py`, so a
  pull request cannot edit the script that judges it.

**Screenshot Evidence is the one `PR Readiness` lane among them.** Readiness
lists the file as `pr-policy.yml|Screenshot Evidence`, but the lane is that one
policy, not the job: a green run passes it, and a red run holds readiness only when
the job's last step, `Report Screenshot Evidence to PR Readiness`, is red. PR Size,
PR Scope and Cross-Platform Portability still red the `PR Policy` check, and none of
them reaches readiness. The report step exists because the jobs API answers `success`
for a `continue-on-error` step whatever it found, so neither the run's conclusion nor
the policy steps can tell readiness which policy failed. It runs after a red verdict
step (`if: ${{ !cancelled() }}`), reads the detector's and the evidence step's
outcomes, and is green only when the detector succeeded and the evidence step passed
or did not apply: a job that failed before the detector ran checked nothing. Readiness
reads the jobs of the exact run attempt it scored, through one helper
(`screenshot_evidence_verdict`) that the verdict step and the publish step's
pre-success re-check share, and a red run whose report step is missing, skipped or
red holds the revision. That read costs one request, and only on a red run.

This is also the route for another policy here: a report step of its own and a
readiness reader for it. The lanes with workflows of their own, `Issue Gate` and
`Sensitive Change Review`, stay in their own files, and
`internal-content-scan-gate.yml`, `macos-on-demand.yml` and
`security-scope-review.yml` are reusable-workflow calls or multi-job lanes that
cannot be steps.

## `PR Size` (a `pr-policy.yml` step): very wide or long-open pull requests (SHADOW)

A pull request that touches very many files, or stays open a week, is the one that
loops on rebases. Over 1,980 studied pull requests, `files >= 80 or open >= 168 h`
flags 3.3% of them and holds 26.9% of the rebase loops. Lines are not used: of the
106 pull requests with 5,000 or more lines that merged fast, 94 are splits. The
numbers and the decision are in
[the RFC](../request-for-change/rfc-review-loop-and-escaped-bug-reduction.md), D6. The
levels below sit above that study's 80 because the maintainer lands one theme as one
pull request rather than a chain of small ones that wait on each other; the hint stays
at about three fifths of the stop, as 50 was of 80 (the RFC's D6 amendment).

| Level | Rule | Effect |
|---|---|---|
| Hint | 150 or more files | a notice; locally `diff_signals.py` prints `! SIZE` |
| Stop | 250 or more files | red once enforced, until an owner approves |
| Age | 168 h open | a notice; never red, because a wait for review is not the author's fault |

The numbers are named constants in `.github/scripts/pr_size.py`
(`FILES_HINT`, `FILES_STOP`, `HOURS_AGING`), repeated in `diff_signals.py` and kept
equal by `test/test_prepare_pr_diff_signals_size.py`.

**Shadow.** `PR_SIZE_ENFORCED` in `pr_size.py` is `False`. The `PR Size` step never
fails: at the stop level it prints a warning that says "this would be red" and
names the approval command. The rollout is shadow first, then red after about 14
days of reading that list. To enforce, set the constant to `True`, delete the
bootstrap guard in the step (a test requires that), and decide how the red reaches
the one required status: readiness reads this job only through Screenshot Evidence's
report step, so PR Size needs a report step and a readiness reader of its own, the
same way (see [`pr-policy.yml`](#pr-policyyml-read-only-policies-one-runner)).
An unreadable pull request is a warning in shadow and a red check when enforced.

**The owner override.** A comment whose first line is
`/pr-size approve: <reason, 12 to 500 characters>` on the pull request.
`pr-size-override.yml` runs from the default branch on `issue_comment`, reads the
commenter's collaborator permission with the same three tries and fail-closed rule as
`ai-review-human-override.yml`, and accepts `admin`, `maintain` or `write`. The
author of the pull request may approve only as an `admin`. A pull request under 250
files has nothing to approve. The handler posts a bot comment whose first line is a
hidden marker, `<!-- pr-size-override actor=<login> files=<n> head=<sha> source=<id>
at=<time> -->`, with the quoted reason, then re-runs the `PR Policy` run for that head.
The check reads a marker only from a comment by `github-actions[bot]`, so a marker
typed by hand does nothing. An AI agent may post the approval for its owner as a
labelled [Agent sign-off](#agent-sign-off) quoting the person's permission; the handler
applies the same marker rules as the AI-review override, refuses a fork pull request, and the bot comment repeats
the permission. The comment body reaches the script through the
environment only, never inside a `run:` expression.

An approval holds while the file count stays at or below the recorded count plus 25%
plus 10 (approved at 260 covers 335). More than that needs a new decision. Every
approved run prints a warning naming who approved and at how many files, and the
bot comment is the permanent record. A run of approvals means the limit needs
retuning.

**What it does not do.** It does not touch `PR Scope` (the step beside it), which
stays advisory and judges whether changes are related; this one counts files. It adds
no labels or comments of its own. The measure is one `GET pulls/<n>` per run, and one
comment listing only at the stop level. The script it runs is the default branch's,
never the pull request's copy.

## `Spec Touch` (a `pr-policy.yml` step): code changed, owning spec did not (ADVISORY)

`AGENTS.md` asks for the owning spec to change in the same commit as the code it
documents, and its "Read before you touch" table names that spec for each area. This
step reads the table from the pull request's merge commit: a row's code paths are
its backticked tokens ending in `/` or `.py`, relative to `src/kiro_crew/`, and its
docs are the links in its right-hand column. When the diff changes a row's code and
none of its docs, the step prints one warning naming those docs.

It never fails the check: a refactor or a fix often changes nothing a spec
documents. The `spec-not-affected` label, or a `**Spec not affected:** <reason>` line
in the PR description, silences it, and the `edited` and label events re-run it. The
script is `.github/scripts/spec_touch.py` from the default branch, and
`test/test_spec_touch.py` runs it against the real table. A moved file counts under
its old path too (`--no-renames`), and a script that cannot run prints a warning
instead of failing the step.

## `code-review.yml`: the deterministic pre-gate

No model, no secrets, so it is safe on forks and always runs. It is the grep-half
of the AUTOSDE rules; the semantic half is delegated to the line reviewers.

Its three diff jobs read the diff and nothing else. `pr-hygiene`, which judges
the title and body, is the whole of `pr-hygiene.yml`. Both are readiness lanes;
only `pr-hygiene.yml` hears `edited`.

Every one of those jobs diffs from the merge-base its first step,
`.github/scripts/code-review-history.sh`, resolves. The base tip that merge-base
is taken against is the checked-out merge commit's first parent, the base the
merge was built on, not the event's `pull_request.base.sha`: GitHub pins that
value when the PR opens and does not refresh it on `synchronize`, so once a
branch is rebased past it the merge-base with it is that stale tip and the diff
charges every base commit since to the PR. `base.sha` stays the fallback for a
checkout that is not a merge commit of the PR head, and the base-owned scripts
PR Hygiene runs (`proof_line_check.py`, `adopted_wheel_copy_check.py`,
`sibling_list_check.py`, `pr_evidence_check.py`, `commit_subject_check.py`) are
still read from it.

A title or body edit starts no Code Review run, so the last scan stays the
lane's verdict, a failed one included. A base retarget is an `edited` event too,
and it moves the diff the scans read. So each run records the base it scanned in
its run-name (`[base <ref>]`), and Readiness counts the newest run only while
that base is the PR's current base. A run of another base reads `scanned <base>;
push or reopen` and holds the PR pending until a push or reopen rescans it
(#31076). So does a run with no base recorded when the default branch's
workflows ran it. Off the default branch (a release branch cut earlier) such a
run came from a `code-review.yml` that still hears `edited`, so it counts.

- **`autosde-rules`** blocks unambiguous frontend violations on added lines: an
  inline `<svg viewBox>` outside brand-mark components (`KiroGhost.tsx`, `*Logo.tsx`,
  `*Ghost.tsx`), a `<div>`/`<span>` with `onClick` and no `role`, `.innerHTML =`,
  Mermaid `securityLevel: 'loose'`, and an oversized `max-w-[>=900px]` page wrapper.
  It also blocks three backend keystones: a sensitive credential or keystone path
  read that does not go through `is_sensitive_path()`, `denied_commands.json`
  dropping off `security._SENSITIVE_HOME_DIRS` or the governance boot-integrity
  tuple, and a bare `bool()` on an operator-editable boolean opt-out field
  (`bool("false")` is truthy, which would silently disable every protection).
  Advisory warnings, which never fail: unsanitized `dangerouslySetInnerHTML`,
  hardcoded Tailwind colors, sub-10px text. A new CSS `@keyframes` fails the
  website suite instead (`website/src/test/cssKeyframesRatchet.test.ts`).
- **`inclusive-language`** runs a SHA-pinned `woke` (`WOKE_VERSION`, fetched through `get-woke`) over added lines only, read by `.github/scripts/added-text-lines.sh` (a file marked `-diff` or `binary` in `.gitattributes` is still read; only a file whose content is binary is left out), failing on `(error)` severity findings; grepping the terms in `.woke.yml` is NOT equivalent to the gate, and an intentional term is exempted with `# wokeignore:rule=<term>` **on the offending line itself** — `woke` matches per line, so a marker on its own line exempts nothing and leaves the gate red (see the markers beside `master_fd` in `dashboard/handlers/terminal.py`). <!-- wokeignore:rule=master --> Legacy violations are burned down separately; this stops
  new ones.
- **`sast`** runs a pinned Semgrep (`semgrep==1.78.0`, installed with pip on the
  runner, no job container) on the CodeBuild fleet for eligible same-repo PRs and
  `ubuntu-latest` otherwise: first `semgrep --test` over the
  custom rules in `semgrep/` against the annotated fixtures in `semgrep-tests/`
  (both directions — a `ruleid:` line must match, an `ok:` line must not — so a
  rule regression goes red here, not on a later unrelated PR; the rules dir is
  non-hidden because semgrep 1.78's test mode cannot discover tests under a
  hidden directory), then the scan itself, diff-only against the base,
  community packs plus `semgrep/`, with `--error`. The fixtures are listed in
  `.semgrepignore` so the deliberately vulnerable fixture code is never read by
  the scan. Blocking.
- The production dependency audit (`dependency-vulnerability.yml`, which runs
  `scripts/check_npm_audit.py` over every lockfile-backed Node project and fails
  closed on **high or critical production** vulnerabilities) is **not** a PR
  job. It reaches the npm registry, whose slow hours made it the one red X on
  otherwise-green PRs and then failed nightlies for hours at a stretch. It runs
  where a vulnerable dependency would actually ship: before every release build,
  and — since main carries no dependency gate of its own — before every nightly
  **publish**. On the nightly it gates the publish jobs only, never the builds,
  so a slow registry delays publication of an already-built nightly instead of
  failing the build. Time-boxed exceptions live in
  `.vulnerability-exceptions.json`, and a registry stall or connection fault is
  retried inside one shared time budget before it fails (see the
  transient-failure contract in the security spec). The same workflow also runs
  on its own every day at 22:00 UTC, eight hours before the nightly, as an early
  warning: a red run there files a `scheduled-failure` issue (see
  [A new advisory](#a-new-advisory-upgrade-if-a-fix-ships-otherwise-add-a-dated-exception)).
- **`pr-hygiene`** (`pr-hygiene.yml`) enforces a Conventional-Commits PR title (it
  becomes the squash-merge message) and a
  `## Pattern harvest` section on `fix`/`revert` PRs containing either
  `Rule candidate:` or `Not generalizable:`. It does not count the PR's commits:
  a squash merge, the default, lands one commit on `main` whatever the branch carries.
  It does hold the PR title and each commit from the merge-base to the head to
  AGENTS.md's `<type>: <summary>` line: a summary of at most 72 characters, not
  starting with a capital, no final period (`.github/scripts/commit_subject_check.py`,
  run from the base ref, skipped for dependabot; `main`'s history is never read). It also runs
  `.github/scripts/pr-description-check.sh`, the same rules `fork-pr-description.yml`
  applies to forks: the template's required headings, `## Not a goal` included, and
  a filled `**Goal:**` line under Problem / Motivation. On failure its error
  annotation names the missing parts and the fix (rebuild from the template,
  save the description, no push), and the step writes the full steps to the job
  summary. Next, on the merge-base diff, it requires a reader list on take-away
  diffs (`.github/scripts/take_away_check.py`, skipped for dependabot); see
  [take-away-changes.md](../system-specs/common/take-away-changes.md). A change to
the wheel copy of an app `src/kiro_crew/apps/adoption-pins.json` pins
(`apps/builtins/<dir>/`, `website/src/apps/<name>/`; deletions and test files exempt)
must carry an `App repo: <owner>/<repo>@<sha>` or `App repo: <owner>/<repo>#<PR>`
line naming the app repository's matching change, because adopted hosts never run
the wheel copy (`.github/scripts/adopted_wheel_copy_check.py`, run from the base
ref; see app-kit-platform.md § Former built-in adoption). The same step holds a PR
that adds or changes a pin row to a `Wheel-copy base: <name>@<sha>` line per changed
row, naming the core commit the pinned app-repo commit was ported from, and fails it
while that app's non-test wheel copy at the base tip differs from the one at the
base; a row whose app ships no wheel copy at the base tip needs no line. A non-test
file the PR adds under a tree whose row carries `deletedCopy` fails whatever the body
names while the base tip holds no copy in that tree: a deleted copy is never re-added. The base tip is the one at the PR's last event: nothing re-runs the check when
main moves, so whoever approves a pin PR edits its body (or pushes) right before
approving, which re-runs it against the current tip. Last, a
  `fix`/`revert` PR is checked for a `## Sibling sweep` section listing the other
  places with the same defect (`.github/scripts/sibling_list_check.py`, run from the
  base ref so a branch cannot weaken it; shape and path existence only, never
  completeness). The sweep check is **advisory**: it annotates a warning and passes
  until `ENFORCE_FROM` in the script names a date, after which it fails pull requests
  opened on or after that date. Locally `diff_signals.py --check-body` prints the same
  findings and returns exit 23 only once the check is enforcing. A further advisory
  check asks a `fix:` PR for one `Proof:` line inside `## Tests`
  (`.github/scripts/proof_line_check.py`, run from the base ref so a branch cannot weaken
  it): `Proof: PROVEN <tests that fail without the fix> (head <sha12>)`, or `Proof: not
  provable -- <reason>` from a closed list. It checks presence, place and shape only, so a
  hand-typed `PROVEN` line passes CI; locally `diff_signals.py --check-body` compares the
  line with the record `prove.py` writes for the same tree and returns exit 24 once
  enforcing. Until `ENFORCE_FROM` in the script names a date it annotates a warning and
  passes; after it, it fails pull requests opened on or after that date. Another
  advisory check reads the evidence sections (`.github/scripts/pr_evidence_check.py`,
  run from the base ref): on a diff that changes a non-test, non-markdown file under
  `src/kiro_crew/` or `website/src/`, `## Real-machine verification` is not `N/A`
  (bar `N/A -- comments only` or `types only`), empty or a not-run note, and its
  `After (head <sha>)` is this head or an ancestor after which only files that run
  nothing changed (a head from before a rebase is re-run);
  `## Screenshots / video` holds no "to follow" or TBD, and on a watched frontend diff
  its first frame block is captioned `head <sha>` by the same rule; an RFC the diff
  adds or edits that still says `status: draft` or `proposed` needs a body line
  `RFC status: draft -- <why>`, and every RFC the diff adds or edits has a one-line
  `summary:` in its front matter. It warns for pull requests opened before
  `ENFORCE_FROM` in the script and fails those opened on or after it. The first five
  checks are blocking.

Separately, **`dependency-review.yml`** fails a PR that adds or changes a
dependency whose license is off the curated allowlist in
`.github/dependency-review-config.yml`. A maintainer can bypass it for the commit
they reviewed with the `license-override` label, honored **only** on the `labeled`
event, so a later push arrives as `synchronize` and re-runs the gate; a new,
unvetted dependency cannot ride in on a stale override. It is not a `pr-policy.yml`
step: it needs `pull-requests: write` for its failure comment, and that job is
read-only. GitHub's dependency-graph API has outages in which the action fails
every PR with "Dependency review is not supported on this repository", so a failed
review is retried once after 60s; when the retry fails too, the job probes
`dependency-graph/compare` for the PR's range and fails either as the action's
license verdict (the API answers) or as "could not run" naming the API's answer
(it does not). Both fail closed; only the message differs. A spent API rate
limit produces the same "not supported" words, so the job waits for the reset
before each attempt: see
[a spent API rate limit](#scheduled-workflows-a-spent-api-rate-limit).

**`docker-smoke.yml`** is paths-filtered to the container surface (`docker/**` plus
the source files the container contract spans: the bind override in
`dashboard/origin.py`, the probe Host-barrier exemption that both chains build
from `dashboard/server_runtime/security_middleware.py`, the dashboard's in
`dashboard/server.py` and the headless one in
`dashboard/server_runtime/api_entrypoint.py` (the filter takes
`src/kiro_crew/dashboard/server_runtime/**` and `src/kiro_crew/dashboard/server_*.py`
with `server.py`),
and the liveness payload in `dashboard/liveness.py`). It builds the image from
a locally-built wheel and proves, across a real container boundary, that
`KIROCREW_BIND=0.0.0.0` makes the gateway reachable from the host, that token auth
still guards the API on that non-loopback path, that `/api/health` works (the image
HEALTHCHECK depends on it), that kiro-cli runs inside the image, and that channel
credentials passed as container env are moved into the data home's `.env` and
scrubbed from every long-lived process environ.

**`crew-image-build.yml`** runs `docker build` for the remote-crew images, which
nothing did before: `backend-test-crew-container` imports the image's Python modules and
runs them on the HOST, so the recipes that merged in #9223 each named a producer script
that was not in the tree and every check stayed green — the image could not be built from
a clean checkout, and no gate said so.

It does not name the two recipes. The planner,
`src/kiro_crew/crew_image/scripts/crew_image_build_plan.py`, asks
the tree which `Dockerfile*` exist under the crew runtime directory and derives each
one's role and producer from the recipe's own text — a pre-`FROM` `ARG` interpolated by
the `FROM` is a digest-pinned layer, a concrete `FROM` is a base, and the producer is the
`scripts/*.sh` the recipe cites, in the crew tree's own `scripts/` — then refuses
anything it cannot account for, including a `FROM` that interpolates an out-of-scope
`ARG` and would silently expand to an empty string. So a third recipe added later is
built or reds the lane, rather than being as uncovered as these two were.
`test_crew_image_build_plan.py` holds the cheap half of that reasoning on every pull
request with no Docker at all.

The crew layer's base is referenced by digest, and only a push produces a repository
digest, so the lane runs a throwaway `registry:2` on `127.0.0.1`: real digest, no
credentials, and therefore runnable on a fork PR with no secrets. It is paths-filtered to
the crew runtime subtree, the producers and the wheel-packaging manifests, and carries a
weekly `schedule` because that path set cannot be complete — the build reaches the
AL2023 repositories, PyPI and the pinned kiro-cli tarball. Measured cold: ~100 seconds of
build for a 1.5 GB image. Like `docker-smoke.yml` it is absent from `pr-readiness.yml`'s lane list: that file
resolves lanes by workflow file and a lane reading "(not started)" freezes the verdict at
pending, which a paths-filtered lane would do on most PRs. Everything the lane builds and
runs is core's own `src/kiro_crew/crew_image/`.

**`helm-chart-ci.yml`** is paths-filtered to `deploy/helm/**`, its CI inputs in
`.github/helm-ci/` and itself. It lints and renders the kiro-crew chart, then
installs it on kind twice: with the defaults under the restricted Pod Security
profile, and with the workload identity and the relay on, a SPIRE agent and the
SPIFFE CSI driver standing in for the EKS Pod Identity agent. Each install runs
`helm test`, the chart's sandbox detector. Like `docker-smoke.yml` it is absent
from `pr-readiness.yml`'s lane list, for the same paths-filter reason.

## The AI review ladder

Five line and shape reviewers plus the Security Scope Review, each with a
distinct question and a distinct trust posture. The
design axis is **what each is allowed to read** (its prompt-injection surface) and
**whether it can block**.

| Reviewer | Check name | Harness | Reads | Question | Blocks? |
|---|---|---|---|---|---|
| Opus 5.5 | `Opus 5.5 Review` | Agentic Opus 5.5 with Sonnet 5.5 as the overload fallback, `--max-turns 180` per stage, **two real invocations** (discovery -> validation) | **Code only, and no shell**: `Read`, `Grep`, `Glob`. The diff is prefetched to a file, so `Bash(gh pr diff:*)` is not granted -- its prefix match also admits `gh pr diff <n> > <path>`, which a directive in the PR-authored diff could use to overwrite the stage-2 prompt | Line-level correctness, security, AUTOSDE | Yes, fail-closed |
| GPT 6.2 | `GPT 6.2 Review` | Non-agentic, runs `openai.gpt-6.2-astra`, and the check is named for it. PR Readiness finds the same-repo lane by its workflow file, so a run from before the name changed still counts; a fork head's `GPT 6.1 Review` row from before the rename still answers for its bound attempt in the publish re-check. A call that fails for capacity or throttling (HTTP 429 or 503, `ThrottlingException`, `ServiceUnavailable`, `ModelNotReady`, the CLI's "at capacity") is retried once on `openai.gpt-6.2-sol`, and the rest of the job stays on it; any other failure is not retried. The comment and the job summary name the model each call ran on. The helper is written by the configure step and pinned by `test/test_gpt_model_fallback.py`. A one-line preflight call on the same role first fails fast, with the model named, when the id is not invokable (same-repo lane only). Then **two GPT invocations** (discovery, then authoritative falsification), `reasoning_effort: medium`, plus conditional Opus 5.5 adjudication of blocking candidates | Code plus PR title and body as nonce-wrapped **UNTRUSTED** context | Line-level second perspective, plus description-versus-diff consistency (advisory) | Yes, fail-closed |
| Design Review | `Design Review` | Agentic Opus 5.5, with Sonnet 5.5 as the overload fallback | **Code only, and no shell**: `Read`, `Grep`, `Glob`. The diff and the PR title/description are prefetched to the data files `authentic.patch` and `pr-intent.txt`, so no `Bash(...)` is granted -- every such grant is prefix-matched, so one admits `<verb> ... > <path>`, which a directive in the PR-authored diff could use to overwrite this job's own inputs | Should we build this, and is it the right *shape*? | Advisory; red only on a genuine `BLOCK` |
| UX Review | `UX Review` | Agentic Opus 5.5, with the same fallback; **two real invocations** on same-repo PRs (blind read -> reconcile) | Pass 1: the PR's screenshots **only** -- the attachments its body links, downloaded, plus any committed image; pass 2: **no shell** (`Read`, `Grep`, `Glob`), reading pass 1's report plus the prefetched `authentic.patch` and `pr-intent.txt` | Can a first-time user who has read nothing tell what each new element is and does, and do state changes stay one continuous element? | Advisory; red only on a genuine `BLOCK` |
| First Principles | `First Principles Review` | Agentic Opus 5.5, same fallback, `--max-turns 120` (inventorying and counting is grep-heavy) | **The whole repository, and no shell**: `Read`, `Grep`, `Glob`. The diff and the PR title/description are prefetched to `authentic.patch` and `pr-intent.txt`, for the same prefix-match reason as the rows above | What is the author trying to do, and does each thing this ships *deserve to exist*, already exist, or only patch a symptom? | Advisory; red only on a genuine `BLOCK` |

### The diff a review lane reads

Every review lane except the fork Security Scope lane reads one diff, built by
`.github/scripts/review_diff.py`: Opus 5.5, GPT 6.2, Design, UX and First Principles,
the fork twin of each, and the same-repo Security Scope lane. The builder prints `git diff --no-color <range>` for the
lane's own range with two differences. Each whole-file deletion (`--diff-filter=D`)
keeps its git header, through `+++ /dev/null`, and its removed lines are replaced by
one stub line naming the path and its removed-line count from `git diff --numstat`
(`-` for a binary file):

    [review-diff] body omitted: <path> was deleted whole (removed lines: <n>)

And in a locale catalog, a file matching `website/src/i18n/locales/*.json` (a JSON
file directly in that directory), each hunk that removes lines and adds none is
replaced, `@@` line and context included, by one stub line naming the path and its
removed-line count:

    [review-diff] hunk omitted: <path> removes lines and adds none (removed lines: <n>)

The key paths those hunks remove are listed once at the top, one
`[review-diff] removed key: <dotted.path>` line each, names only, never values, so a
key that every catalog removes is one line. A hunk with even one added line keeps its
full body, and every other file is untouched by this rule.

One line at the top of the diff says how many bodies each rule omitted. A change that
deletes a whole tree, such as a built-in app's copy, otherwise sends a diff that is
mostly removed lines past the 2,500,000-byte cap, and the lane fails closed on lines
that have no behaviour left to judge. The same change removes the app's strings from
every catalog, and those removed values carry no behaviour either: what a reviewer
judges is which keys went, and `npm run i18n:check`'s `[key-refs]` row still fails a
removal that leaves a `t('key')` dangling ([i18n gates](i18n-gates.md)). Everything
else is git's own output, byte for byte: a modified file keeps every hunk, removed
lines included (a catalog keeps every hunk that adds a line), and a rename or a copy
keeps the form git prints with its default rename detection, since a file git pairs
as a rename is never a deletion. With nothing to omit, the output is exactly git's.

**A reviewer is never sent an image, a video or an audio file.** A section for a file
git lists as added or modified in place (`--diff-filter=AM`, so its two sides name one
path), whose path has one of the builder's `MEDIA_EXTENSIONS` (`png`, `jpg`, `gif`,
`webp`, `mp4`, `mov`, `mp3` and the like, matched without regard to case) and whose new
bytes hold a NUL byte in their first 8,000 bytes keeps its git header and gets one stub
line in place of its body:

    [review-diff] body omitted: <path> is an image, video or audio file

The NUL byte is read from the blob the section's `index` line names as its new side,
in the first 8,000 bytes, where git's own binary probe stops, so the rule covers both a
binary file and the bytes of a clip that git rendered as text. Every real image, clip and
sound holds a NUL byte there, and no source file does. A NUL past those bytes leaves git
rendering text hunks, so that file keeps its full body, as does any other file under a
media name, UTF-8 or not: a name alone never hides a line. A rename, a copy or a type change onto a media name is never
media and keeps its full section, so a guard moved to `x.webp` and edited on the way is
read. A section with no new blob to read or a blob git cannot read keeps its body too,
and a deletion is left to the deletion rule above. Like the other two rules, this one
never applies on a security-relevant path, and when the gate lists cannot be read it
omits nothing. An SVG stays in the diff: it is text that can carry script. A font or an
archive is not media.

**The cap is a model window, not a taste.** The capped lanes read the diff with `Read`
in pages, and the reviewer models have a 1,000,000-token window (`window` in
`model_registry.json`). At about four bytes a token, 2,500,000 bytes is about 625,000
tokens, which leaves the rest of the window for the prompt, the files the reviewer
reads around the diff and its answer. A diff over the cap still fails closed, because a
lane that reads a prefix would pass on lines it never saw. The GPT 6.2 window is not in
the registry, so it was not measured. Each capped lane carries the number in its own
diff step, and `test/test_review_diff.py` pins them all to one constant.

**A catalog hunk is stubbed only when the key list can be proved complete**, and
otherwise keeps its body, so the lane sees more, never less. The builder reads the
catalog before the change (the blob the section's `index` line names) and stubs a
hunk only when that blob parses as one JSON object, every line the hunk shows is
the blob's line at the number its header gives, and each run of removed lines is
whole, consecutive members of one object, with nothing else on those lines and no
comma left dangling. A hunk that drops two brace lines, which moves a key into
another object while the file stays valid JSON, is not whole members and keeps its
body; so does a run inside an array, whose elements have no key paths. A catalog
the builder cannot read or parse keeps every hunk, and the step log says so.
Every git call that renders or counts content reads attributes from the base commit
(`git --attr-source=<base>`). A git too old for that option renders the patch with
`--text --no-textconv --no-ext-diff` instead, and the step log says so.

**A deletion on a security-relevant path keeps its full body**, so the removal of a
guard is read, not summarized. The set is the union of the lists the repository
already keeps, read from the base commit with git and parsed, never imported:

- `SENSITIVE_GLOBS` in `.github/scripts/sensitive_change_review.py`: the sandbox
  modules and the gate's own files;
- the `SCOPE-SURFACE` array in `.github/workflows/security-scope-review.yml`, the
  surface Security Scope Review arms on;
- `KEPT_BEYOND_THE_GATE_LISTS` in the builder, which names only what neither gate
  covers: `security/` (the denied-command and sensitive-path tables and the keystone
  path list), `secrets/`, `hooks.py`, `hook_runtime/`, the tool gates, the redaction
  and scrub modules, the security posture modules, the computer-use gate and the
  security-conductor corpus; the route access tables (`route_access.py` and the `token_auth*.py` path
  rules under `dashboard/`); the evaluators that read the keystone policy files
  (`platform/governance*` and `platform/admission.py`); the CI gates and review rules
  (everything under `.github/workflows/`, `.github/scripts/`, `.github/actions/` and
  `.github/review-prompts/`, plus `.github/CODEOWNERS`, the `scripts/check_*.py`
  gates, `semgrep/`, `AUTOSDE.yaml` and `website/AUTOSDE.yaml`); and the tests
  AGENTS.md names as the pins of its invariants and gates (`test_sandbox_governance_mask.py`,
  `test_denied_commands_security.py`, `test_security_gate_liveness.py`,
  `test_mcp_cron_security_scripts.py`, `test_cloud_config.py` and
  `test_flake_pattern_ratchet.py`, all under `test/`). A whole-file deletion of any
  of them removes a check. They are kept out of `SENSITIVE_GLOBS` because adding them
  there would widen what Sensitive Change Review demands.

A catalog on that set keeps every hunk too, and a media file on it keeps its body.
When a gate list cannot be read at the base, nothing is omitted.

**The builder runs from the base commit, never from the checkout.** A same-repo
lane's checkout is the merge ref, which is the change under review, and the program
that decides which of a change's lines its reviewer reads must not be one that change
can edit. So each lane's prefetch step writes the builder's blob at `$BASE_SHA` with
`git show` to a fresh `mktemp -d` directory under `runner.temp` and runs that copy,
the way the lanes stage `scripts/scope_redact.py`. The fork lanes,
whose checkout is already the base, take the same path. A base tree with no builder
is the bootstrap window and gets the raw `git diff`, which omits nothing and reads
attributes the same way (from the base commit, or every file as text where git cannot);
a base tree the step cannot read fails closed, and so does every write of the patch
that git or the builder fails. Where a lane has the 2,500,000-byte cap, the cap
applies to the builder's output. `test/test_review_diff.py` pins the omission rules
against a real repository and pins every lane above to the builder.

The GPT 6.2 reviewer has a read-only shell and no prefetched file of its own, so its
prefetch step writes `.review-diff/pr.diff` into the workspace (removing whatever the
checkout holds at that path first). `gpt-repo-context.md` tells the model to read that
file when it exists, with `git show <merge-base>:<path>` for a deleted body it needs,
and to run the plain `git diff <merge-base>..HEAD` it names when the file does not
exist, which is the case for every reader of the prompt but this lane, the prepare-pr
skill's local review brief (`local_review.py`) included.

**Security Scope builds its diff in a job of its own.** Its `generate` job holds the
Bedrock credential and runs no Python at all
(`test_a_job_holding_aws_credentials_executes_no_repository_python` pins it), so on
the same-repo lane a `diff` job ahead of it, holding `contents: read` and nothing else,
checks out the base, runs the builder's base blob over the same three-dot range
`generate` resolves the scope over and uploads the patch as the `security-scope-diff`
artifact. Both ranges start at the base branch as the checkout fetched it
(`refs/remotes/origin/<base.ref>`), not at the event's `base.sha`, which can be older
than the commit a rebased branch sits on; `base.sha` stays the commit every base-owned
file is read from (`test_the_scope_lane_reads_a_rebased_branch_from_its_base_branch`
runs both steps on such a branch). `generate` downloads
it under `runner.temp` only where it reads a diff (in scope, not Dependabot, no
accepted override) and applies the 2,500,000-byte and empty-diff refusals to the
downloaded file. `generate` runs whatever `diff` concluded (`!cancelled()`), and `diff`
carries `continue-on-error`, so a failed build reds the lane exactly where the diff is
read: a change off the security surface, a Dependabot PR and an accepted override are
unaffected. The cost is one more runner and full-history checkout on every same-repo
event that Dependabot did not open, ahead of `generate` on the lane's critical path.

The fork Security Scope lane reads the raw diff. A credential-free job ahead of its
`generate` would have to resolve the pull request itself, which takes
`pull-requests: read` and a second copy of the resolver, so a deletion-heavy fork
change that touches the security surface still meets the cap there.

### The description a verdict read, and the digest that names it

Every lane whose model judges the author's stated intent reads the title and
description from ONE shared capture, `.github/scripts/pr-description-capture.sh`,
sourced by `design-review`, `ux-review`, `first-principles-review` and their three
fork counterparts. The capture runs once per job, writes `pr-intent.txt`, and the
prompt points the model at that file and at nowhere else.

It is one script rather than a copy per lane because each lane stamps the digest of
those bytes into its published verdict, under a `### Description read` heading:

    [DESCRIPTION-READ] <sha256>

What that digest is taken over depends on whether the lane's verdict reads anything
besides the prose, and the heading says which:

| lanes | the stamp is | why |
|---|---|---|
| `first-principles-review` and its fork twin | `sha256` of `pr-intent.txt` | the verdict reads the prose and the diff, and the diff is pinned to a commit so it cannot move underneath it |
| `design-review`, `ux-review` and their fork twins | `sha256` of a **manifest** naming `pr-intent.txt` and each evidence file the lane's model is pointed at | the media strip replaces every attachment URL with the same placeholder, so swapping one attachment for another leaves the prose byte-identical while the reviewer sees different evidence |

The manifest is one `<label> <sha256>` line per input, newline-terminated, in the
order the lane listed them -- `description`, then `evidence-1`, `evidence-2` and so
on -- so the composition is reproducible by hand and two evidence files cannot be
confused for one longer one. An evidence file whose own bytes are per-run paths is
folded in by its normalized content instead: every line starting with `/` reduced to
its basename, every other line verbatim. That is what makes the manifest reproducible
off the runner at all, since the screenshot list and the rendered-evidence manifest
that embeds it are written as absolute temp paths.

The heading states the evidence count, so a reader knows which of the two forms to
recompute before concluding anything from a mismatch. The recipe at the top of
`pr-description-capture.sh` reproduces the `pr-intent.txt` form; against a lane with
a non-zero count it mismatches by construction rather than because the description
moved.

#### One read per job

The four lanes that stamp a manifest read that description twice: once in the
evidence step, through `.github/scripts/pr-attachment-evidence.sh`, and once in
the capture step. While each script fetched the API itself, a description edited
between the two steps paired the OLD attachments with the NEW prose, and the
manifest digest was taken over that pair -- a revision that never existed,
reported to a reader recomputing it as a match. No later run corrected it,
because the lanes fire on `opened, synchronize, reopened` and a description edit
starts none. The window was ordinary: pushing a commit starts the run, and
pasting a screenshot in the next minute lands inside it.

`.github/scripts/pr-body-snapshot.sh` is now the only place either script reaches
the API. It fetches the whole pull request once, splits the title and the body out
of that one response, and caches them under `$RUNNER_TEMP`; whichever consumer
runs first pays the read and the other reads those same bytes. Keying the cache to
`$RUNNER_TEMP` makes "one read per job" the default rather than something a lane
has to opt into, so a lane added later inherits it without wiring. A *later* job
still reads afresh, which is what keeps a re-run after an edit judging the new
text. The composed bytes are unchanged from the two-read form, so a digest
published before this existed still recomputes to the same value.

Two implementations of the media strip or the 8000-byte cap would make the same
digest mean two different things, and a reader recomputing it would get a mismatch
from a description nobody had touched.

The digest covers the bytes the MODEL received -- after the media strip and the cap --
not the raw API body. That is deliberate and it cuts both ways: an edit the strip
erases cannot change the model's input, so it must not move the digest either, or the
stamp would report a description the verdict never saw. What the stamp therefore
answers is one question: has the description changed since this verdict was formed?
A mismatch means any finding drawn from the description is unproven.

Three properties are load-bearing, and each is pinned:

- The digest is taken at CAPTURE time, so it names what the model was given rather
  than whatever the description says when the verdict is published. A publish-time
  digest would match in exactly the window it needs to catch.
- It is a bare 64-character sha256 or the step fails closed. `sha256sum <file>`
  escapes a filename containing a backslash and prefixes the line with one, so the
  digest reads from stdin; a guard that only tested for empty would publish the
  escaped form, which no reader can reproduce.
- The capture step runs BEFORE any `configure-aws-credentials` step in its lane. On a
  same-repo PR the checkout is the merge ref, so a sourced script is the PR's own
  copy; a session assumed earlier persists for every later step.

A read failure is not a missing description. The capture retries three times and then
fails the step, naming the read as the cause, rather than handing the reviewer an
empty file and letting it judge a PR that appears to state no intent.

### Why a first-principles lane is not a second Design Review

Design Review takes the PR's **stated problem as its frame** and judges the shape of
the solution. Two blind spots survive that. The first is **plurality**: a change
with one stated purpose routinely ships several observable differences — a control
that moved, a relabelled button, a flipped default, a new knob, a retry — and only
the one named in the description gets examined. The second is **depth**: a fix aimed
at the symptom the author happened to trip over passes every lane, because each line
is correct, the shape fits and the surface renders.

So this lane is defined by a method rather than a topic. It states the author's
**intent** in one sentence and whether the change is a fix or an addition, then
**inventories** it into the **observable differences** it ships — written the way a
person would notice them, not the way the code expresses them — and runs every
remaining question **per item**:

A new capability is only one of the kinds that count. A **move, reorder or regroup**
is its own item, and it is the kind that goes unexamined most often precisely because
nothing became newly possible, so nothing reads as "added". The same applies to a
rename, a changed default, an added or removed confirmation, a change in what is
visible by default, and a change in when something happens. If the change is a *fix*,
every item that is not the fix is called out as **riding along**.

A move also carries a **higher** bar than an addition, not a lower one: the capability
already existed, so the only harm available is that people could not find it, and the
review must name who was failing and how that is known. "It groups better" is analogy,
and it does not outweigh the relearning cost every existing user pays.

- **Does it deserve to exist?** The zero option (what observably breaks if this item
  ships nothing), the delete option (could the same harm be removed by deleting code
  or a concept instead of adding one), and provenance — is the requirement *derived*
  from a constraint you can point at, or *inherited* from convention, symmetry, "for
  flexibility"? Reasoning by analogy is named and rejected explicitly, because
  analogy is how an unnecessary feature enters a codebase looking reasonable.
- **Does it already exist?** A ladder, first rung that holds: this repository (a
  grep for the mechanism that already does this job), then the standard library or
  an API the runtime already ships, then a dependency already declared. A second
  spelling of one capability is a finding even when no code is duplicated, because
  both spellings must then be maintained and will diverge.
- **Does it fix the cause?** Each item is placed on a named chain — **symptom**
  (patched where it was observed), **mechanism** (the code that produced it), or
  **cause** (the decision or invariant gap that let it misbehave). Symptom-level
  with a reachable in-scope cause is a finding. Generality is then decided by
  *counting* unfixed sibling instances of the same cause, so "this is a point patch"
  has to come with paths.

Three constraints keep it honest:

- **One contract, read from the base ref.** The lenses live in
  `.github/review-prompts/first-principles.md`, and both lanes `git show` it from the
  PR's **base** commit — the same mechanism the Opus lanes use for their two prompts.
  That removes the second copy entirely, and it means a pull request cannot edit the
  reviewer that judges it. A contract *absent* from the base is not an error — it is
  what happens on the pull request that introduces or moves the contract, so the lane
  reports a non-blocking "no contract on the base commit" and produces no verdict. It
  never falls back to the head's copy, because a rename would then let a change hand
  the reviewer its own rubric.
- **Count before you claim.** Every duplication, consumer-count and unfixed-sibling
  finding must state the count and the pattern grepped; an uncounted claim is a
  fabrication and must be dropped. This is what stops the lane drifting into taste.
- **Every suggestion is a subtraction.** It may propose only deletions, shrinks,
  deferrals, or "use the thing that already exists" — it may not even ask for a doc
  or an RFC. A reviewer allowed to propose additions becomes a source of the exact
  surface it exists to remove.
- **The inventory is printed, even on a PASS.** A `PASS` here is a claim about *every*
  item, so the item list is the evidence a human needs to check that claim. This is
  a deliberate divergence from the sibling lanes, whose clean verdict collapses to
  one line.

It runs whenever a diff touches product or CI surface — **including a plain bug
fix**, which is where the root-cause lens earns the most. Only a change that ships
no capability at all (docs, tests, screenshots, generated files) skips, so the
Opus 5.5 spend goes to diffs that can actually produce a finding.

A `BLOCK` here fails the lane's own check and `pr-readiness.yml` scores that failure as
a readiness blocker, exactly as it does for Design Review and UX Review. Every other
outcome -- `PASS`, an errored or verdict-less run -- exits 0.

Two of its `BLOCK` triggers are read off the evidence rather than judged, so the
"prefer PASS with a note" tie-breaker does not reach them:

- **Product shape needs a recorded decision (lens 9).** An item that changes a
  default, changes what a first-class loop, monitor, agent, skill or command does by
  default, or removes or replaces an existing user-facing capability, must trace to a
  decision the repository already recorded: an entry under `docs/decisions/` that the
  description links, that the **base** commit carries and that decides this shape in a part
  no later entry replaces; an RFC under `docs/request-for-change/`
  that the **base** commit carries with one of exactly four statuses -- `accepted`,
  `in-progress`, `partial`, `implemented`, the directory README's vocabulary for
  "design agreed"; `draft`, `superseded` and any undefined value are not a decision,
  so the set is closed and nothing fails open -- and a `partial` RFC main deliberately
  diverged from does not cover the diverged shape; or a maintainer's
  `/ai-review override first-principles <head>`
  on that head. The same-repo and the fork lane both honour the override before the
  model runs. The workflow writes the RFC status list from the base sha in the same
  step that extracts the contract. `round_decided` then adds each linked entry as `accepted`.
  An entry that a later one names on its `Supersedes:` line is added as `partial`. Every
  later record that names the entry is added too. So a PR cannot record its own decision by
  flipping `status:` or shipping the RFC beside the change -- both read as `draft`. That base sha
  is the one the triggering event recorded, and a bare re-run reuses it: once the RFC has
  merged, the author pushes a commit (or rebases) to have the lane read a base that
  carries it -- a re-run alone cannot clear (c). Missing
  both: `BLOCK`, punchline `product-shape change without accepted RFC`. This is not
  the lane asking for a document (which it may not do); it reports that a required
  record is absent and names the ways it gets made. This is also the First
  Principles lane's *cannot evaluate*: the recorded decision is the one piece of
  evidence this lane requires and cannot produce itself (consumer counts it greps for
  under lens 5; a decision it may not make), so its absence on a product-shape item is
  the verdict the lane cannot reach, and it is never a pass. A shape an accepted
  RFC already licenses is not relitigated by asking for its grounds. An ordinary fix
  with thin provenance stays where it was: an `inherited` item, a `Notes:` bullet.
  A fix or tuning inside a shape a non-draft base RFC covers is not product shape,
  even when the same diff edits that RFC's wording to match; the lane does not ask
  for a separate RFC PR for it. Only a large change (the list is in
  CONTRIBUTING.md) goes RFC-first, and lens 9 gates only the product-shape case.

A third trigger is read off the diff too: **a deleted pin is a prior decision, and
silence about it is the same case as mislabelling it.** When the diff deletes or
rewrites a test, an assertion or a comment that pinned the *opposite* behaviour and
stated why, and the PR shows no evidence the pin was wrong -- no git history, no pin
message, no linked issue -- its framing is contradicted by the diff whether the
description calls the pin "a gap" or never mentions it at all. Symmetry or
consistency with a sibling is not that evidence. Before this clause, only the
mislabelled form reached `BLOCK`; a pin deleted without a word slipped past as
`undeclared` (#10119 deleted a comment reading "This deliberately supersedes the
earlier ... pill spec" plus its pin tests, said nothing, and drew a soft verdict).

**Each finding is stated once.** The lane's output is the verdict header, one bold
reason (one to three sentences) that opens with the problem, an optional
`Not checked:` line (its own paragraph, not a finding) naming a premise the
reviewer could not read, the collapsed inventory, an optional `### Notes` list (at
most three bullets, never read by the gate) and -- on `BLOCK` only --
`### Blockers`. Every Blocker carries a `Trigger:`
line (the situation that occurs in practice), an `Outcome:` line (the observable
cost carried), a `Subtraction:` line where one exists and its own `Clears when:`
line last (the kirocrew-prepare-pr extractor reads from `Clears when:` to the end
of the item as the clearance). There is no `### Watch`, `### Suggestions` or
`### Not justified as shipped`: a second restatement of the same items buries the
finding under the text around it. The kirocrew-prepare-pr extractor reads
`Blockers` as the only item-bearing section.

Two mechanical guards back the contract in all six whole-design lanes (both First
Principles, Design and UX workflows). The captured model text is **trimmed to its
verdict header** before it is posted, so process narration a model writes above the
header ("All facts verified against the base. Composing the final review.") never
reaches the PR; a body with no header is left whole so the existing
"returned no verdict header" path still sees it. And the prose **outside the collapsed
`<details>` inventory is counted**: past twice the lane's cap (180 words for First
Principles, 150 for Design and UX) the job emits a `::warning` naming the count. It
is a warning, not a gate -- the verdict and the comment do not move -- because the
cap is a readability contract, not a correctness one. The Design and UX reasons
follow the same problem-first rule as First Principles: for `BLOCK` the sentence
opens with the problem, never `<what is sound>, but <problem>`; for `PASS` it is
`Nothing to check.` or a few words on why nothing blocks.
kirocrew-prepare-pr's `pr_findings.py` and `pr_status.py` print that sentence under
each lane stamped for the head and skip `Nothing to check.` (`lane_punchline` in
`_review_contract.py`). No item section carries it.

**Where it overlaps Design Review, this lane owns the question.** Design Review's own
rubric asks whether a change fixes a root cause and whether a simpler alternative
exists; those questions are asked here from the premise side and per item. The split
is deliberate — premise and cause here, shape quality there — and if the two lanes
converge in practice, the answer is to trim the overlap out of Design Review, not to
tune two prompts against each other.

### Why Opus 5.5 is code-only

It is the agentic reviewer, so pulling attacker-controllable PR prose into its
context is a prompt-injection surface. `gh pr view` and `gh api` are disallowed, and
so is `gh pr comment`: a **CI step**, not the model, upserts a single
hidden-marker-keyed summary captured from the run transcript, which trades scattered
inline chatter for one terse summary plus a binary gate. The PR-intent
responsibility, including flagging a description-versus-diff mismatch, is
deliberately handed to the read-only, non-agentic GPT 6.2 reviewer, which treats
that prose as **untrusted evidence, never authority to waive a code finding**. The
prose is fetched by a step that has network and the token, then baked into the
prompt wrapped in a collision-resistant nonce, because the review sandbox unshares
the network and cannot fetch it itself.

### One shared binary contract

Both line reviewers run the same review contract, and severity encodes exactly one
thing: *does this block the merge*, **never confidence**. There is no
"possible issue" tier. The blocks of that contract shared by the two GPT
workflows — the diff-is-not-evidence clause, the coverage/finding/fix bars, the
output contract, and the falsification-pass mandate and verdict framing — live in
shared `.github/review-prompts/gpt-*.md` files rather than as two inline copies,
so the lanes cannot drift apart on them (#5852). The same-repo lane's remaining
inline chunks (its system rules, repo context, and round-convergence sections)
moved into that directory too (#3697), so its whole prompt is now assembled by
splicing staged prompt files in a fixed order — which is also what lets the
kirocrew-prepare-pr skill's `local_review.py` mirror the contract by reading the same
files instead of scraping shell heredocs. The same-repo lane stages them
from the PR's **base** commit like the Opus lanes; unlike those lanes it falls
back to the checked-out copy (with a warning) when a block is absent on the base,
because a hard gate cannot afford a no-verdict pass and, on a same-repo PR, the
workflow file itself is already editable by the PR — the fallback adds no attack
surface the lane did not have. The fork lane's checkout *is* the trusted base
(the diff is never applied), so it reads the files straight from the tree and
fails closed if one is missing. A finding must state a concrete input or condition that
occurs in practice, the call path to the changed line, and an observable wrong
outcome; anything phrased as "could", "might" or "if a caller were to" is **not a
finding**, and silence is the correct output. The verdict is PASS or BLOCK and one
kind of item exists, **BLOCKING**: a defect that passes that bar, carrying a
`Trigger:` line, an `Outcome:` line and an `Anchor:` (a rule id, one of the three
`residual/` classes, or `defect`). A `[BLOCK-MERGE]` marker with no complete item
is dropped by the block-substantiation helper and the review reads as PASS. That
helper is inline in every lane workflow, not a `.github/scripts/` file, and
`test/test_block_substantiation.py` pins the copies byte-identical. The budget in
[`gpt-review-core.md`](../../.github/review-prompts/gpt-review-core.md)
asks for ALL defects that pass the BLOCK BAR in one review, never staged across
rounds, and for candidates past five to be merged by shared root cause rather
than dropped; the calibration note says "No findings." is the expected output for
a typical PR.

### Ownership mandate, for authors and reviewers

Authors and reviewers work from one ownership mandate: the `## Own the codebase`
section in the root `AGENTS.md`, and there is no other copy. Every review lane
that loads the root `AGENTS.md` as its conventions reads the mandate there, so
a review judges a change by the rule its author was given, and a finding still
has to meet that lane's own bar.

### Asymmetric multi-pass is intentional

BOTH line reviewers run **two real invocations**: a discovery pass that
generates candidates, then an **authoritative falsification** pass whose primary
job is to *kill* them. One pass with two internal phases suppresses findings the
same model reports reliably without the precision clauses, because a prompt asked
to discover AND to police its own precision stops discovering. Its discovery half therefore carries no
precision gates, and its validation half applies a confidence floor and the closed
blocking list. A
candidate survives only if pass 2 re-derived the input, the call path and the
observable outcome itself from code it opened in that pass. Pass 2 may also *add* a
defect discovery missed, in both lanes, but only under that same three-part
grounding and the same confidence floor — killing a candidate stays its primary
job, and a self-found finding gets no second opinion, so it earns no cheaper path
in. In both lanes such a finding is tagged `(origin: validation)` in the posted
review, because it is un-falsified by construction: the tag is what lets a reader
weight it accordingly, and what lets the precision of self-added findings be
compared against survivors' rather than assumed equal. Pass 2 is the only
gated verdict. Falsification raises precision *within a single run*. The lanes
also carry state between rounds, and the next section says what for.

### Review rounds: a list only shrinks, and a pass stays

One review run finds only part of the defects in a change. A lane that reads the whole
diff again on every push therefore draws a new sample each time, and an author who fixes
everything still gets new findings on code nobody touched. So the lanes remember what
they reviewed, and `.github/scripts/review_rounds.py` decides what a later round may
still block on. The model proposes, and the script decides. UX and Security Scope do not
use it.

**GPT and Opus keep a list**, on the same-repo and the fork lane:

| Round | When | What the lane reads | What can block |
|---|---|---|---|
| First | no earlier completed review is on record | the whole diff. GPT makes eight discovery passes with four different lenses (`gpt-discovery.sh`), then one falsification pass. Opus makes its two passes, and neither one caps the list | every item that passes the BLOCK BAR |
| Later | the pull request's own patch changed, or an item is open | the open items, and what the author changed since the last review | an open item that still fails; a new item within 10 lines of a line the author changed; a new item in a dangerous class anywhere |
| Carried | nothing is open, and the patch is the same (a rebase) | nothing, no model runs | nothing, the earlier verdict stands |

- **What the author changed** is what git finds (`round_delta` in `review-round.sh`). It
  merges the change the last review read onto the current base (`git merge-tree`), then
  compares the result with the code under review. A rebase, a merge of the base or a base
  that moved leaves nothing. A resolved conflict is the author's change. A file that the
  base deleted and the author keeps shows in full, and so does the deletion of a file that
  the base modified. Another conflict that leaves no markers, such as a rename, cannot be
  compared, and the lane reviews the whole diff. The merge starts at the fork point that review recorded, so a
  pull request that moves to another target branch shows the commits this adds.
- **An edit of the title or the description** starts nothing over. The code is the one the
  lane read, and a second full reading of it only draws a new sample. A stacked pull
  request names its parent's commit in the description and edits it with every push.
- **A later push with more than 300 changed lines** gets GPT's eight passes too, because
  what one pass misses in new code would count as reviewed from then on.
- **A new item on unchanged code** moves to a `Later` list at the end of the comment. It
  does not block and needs no answer. Fix a cheap one with the next push, or list them
  in one follow-up issue. An item that points outside the pull request's patch, at a
  caller for example, keeps blocking: nothing shows that its code was reviewed.
- **A dangerous class** is what the adjudication fence withholds from a downgrade: the
  item's Anchor names a `residual/` class, a security rule or one of four other rules, or
  its Trigger or Outcome says so (`data loss`, `credential`). A test keeps the lists in
  `is_dangerous` equal to the fence.
- **From round 3 (`WEIGH_RULES_FROM`)** the GPT adjudicator weighs a finding anchored to a
  rule with `blocking: true`. In the first two rounds the flag alone upholds it. The script
  writes the line that tells the adjudicator (`weigh`). A finding about a permission, an
  approval or the sandbox, and a dangerous class, are never weighed.
- **After round 5 (`ROUND_LIMIT`)** only a dangerous class blocks. Every other item moves
  to `Later`, and the author lists what is left in one follow-up issue. An open item
  still blocks while the author has not changed its file since the last review, so a push
  that ignores it does not wait it out.
- **`fixed` is a claim.** The lane opens the code for each open item. An item that still
  fails stays open, whatever the disposition says. A rebuttal or an override closes it.
- **An open item is known by its id**, which the lane is told to keep. Without the id, the
  script compares the words of the title in the same file, which is a best effort: the
  most alike title wins, then the nearest line. Another claim at the same place is a new
  item, because an edit elsewhere can have fixed the open one.
- **The memory** is one `<!-- ai-review-round ... -->` line, the second line of the
  lane's comment. It is read only there and only from `github-actions[bot]`. Model text
  starts below it, so no review can forge one. The text is scrubbed before anything goes
  into it. A run without a verdict keeps the old line, and an override closes the open
  items only of the head it names. A missing or broken line means the next review is a first one.
- **The scripts and prompts come from the base commit.** A base without them gets one
  pass over the whole diff and no memory, as before.

**Design and First Principles give one verdict**, so they keep the head they passed. A
later push keeps the pass, and no model runs, until one of these is true:

- The goal changed: the title, or the description above its `## What changed` heading.
  What stands below that heading says how, and an author updates it with every fix.
- The author changed more than 100 lines **and** more than half as many lines as the
  judged patch has (`STAY_LINES`, `STAY_SHARE`). The count runs from the head that was
  judged, not from the last push, so many small pushes add up. A changed binary file has
  no lines to count, so it counts as over the limit.

A `BLOCK` is not remembered: the next push is judged in full. An override counts as a pass
of that head, on the same two conditions, so a maintainer states one decision once and not
again on every push. The comment of a kept pass names the judged head, the reason, and
whether the lane passed it or a person released it.

### Project memory: what the GPT lane is told was already decided

[docs/decisions/](../decisions/README.md) and [docs/request-for-change/](../request-for-change/README.md)
hold what this repository decided and what it is building. A lane that does not know them
reports a decided behaviour as a defect, asks for a part that another pull request brings,
or misses that a change undoes a decision. GPT did not look: it never named the decision
that a change broke. So before the model runs, `.github/scripts/project_memory.py` picks the
records nearest to the change. The GPT finder and its adjudicator read them with
`review-prompts/project-memory.md`, which says how to use them.

- **What is picked:** every record the description cites, then at most 10 decisions, 6
  running projects (`accepted`, `in-progress`, `partial`) and 2 `implemented` ones. The
  script ranks them by the words they share with the title, the description and the
  changed paths. No model runs. The list ends at 20,000 bytes (`MAX_BYTES`), and the
  records nearest to the change come first.
- **What is left out:** a `draft`, superseded or withdrawn plan that the description does
  not cite.
- **An entry that a later one names on its `Supersedes:` line** says so in its row, up to the
  newest one. That line is the one way to change a decision ([rule 3](../decisions/README.md)),
  so the script reads no other wording. Any other agreed record that names one is shown as
  `also named in ...`. The lane gets the text of all of them and reads what they changed.
- **First Principles does not get the list.** With it, the lane passed a change it blocks
  without it: a product shape that only a `draft` supports (measured on #56335). Its lens 9
  accepts an entry that the description links, and a script (`project_memory.py --linked`)
  puts that entry in the RFC status list, with the records that name it and a copy of the
  base commit's text. When the lane had to search for one itself, it passed that change more
  often.
- **The other lanes do not get the list either.** Opus and Design search `docs/decisions/`
  on their own, and the list changed nothing: Opus reported the broken decision in 3 of 4
  runs with it and without it, and Design named it in 2 of 4.
- **Only the base commit counts.** The pull request's text decides which records are
  shown. It cannot add a record or change one: a record it adds or edits is a proposal.
- **What a record settles:** GPT does not report a decided behaviour as a defect, and the
  adjudicator downgrades such a finding with `reason=recorded-decision:<file name>`. The
  script lists the names that count (`settles.txt`): `docs/decisions/` entries that the
  adjudicator was given and that no later one supersedes. An RFC is context only, because its
  parts change while it is built. A ruling with another name settles nothing. A record never settles a finding the adjudication fence withholds.
- **When it fails**, the review runs without the list and the job shows a warning.
- **The list is not complete.** On 181 merged pull requests whose description links a
  record, the script found 84% of the linked records from the rest of the text. GPT
  still greps `docs/decisions/` for the control or key a change touches.

### Verdicts are structured markers

The markers are the **only** gate:

- Opus 5.5 emits `[OPUS-REVIEWED] <sha>` always, and `[BLOCK-MERGE] <sha>` only when a
  blocking finding exists. Both are parsed out of the action's `execution_file`
  transcript rather than a `--json-schema` structured output, because the harness's
  internal structured-output tool is unreliable when other tools are enabled:
  reviews completed with a success result yet returned no structured output,
  failing this gate closed on healthy reviews.
- GPT 6.2 emits `[GPT-REVIEWED] <sha>` / `[BLOCK-MERGE] <sha>`. When the provider
  *refuses* the request — declines to review the diff because of what it contains,
  as opposed to crashing or timing out — the **same-repo lane** publishes a distinct
  terminal state: the synthetic verdict body names the refusal in prose (no
  reviewed marker, so the gate still fails closed), and the classification rides
  the verdict assembly's `refused` step output. There is deliberately no refusal
  marker in the body — the body on the clean path is model prose, and a marker
  would invite prose-grepping, so a review that merely quotes the refusal wording
  cannot be reclassified. The gate's message names human adjudication
  (`/ai-review override`) instead of advising a re-run: the refusal is caused by
  the reviewed content and is empirically sticky — 12 consecutive identical
  refusals across 10 heads were measured on one PR — so a re-run is not a workable
  remedy. A failed pass is classified as refused only when the provider's own
  error line appears line-anchored in the tail of that pass's captured stream,
  because the stream also carries PR-controlled text (the prompt embeds the PR
  title/body, and the reviewer echoes the diff). Without the distinction, every
  security fix whose evidence is a working exploit read as a permanently
  re-runnable crash (#8685). The **fork GPT lane** (`fork-gpt-review.yml`)
  carries the same refusal classification with the same remedy: the refused
  copy routes to `/ai-review override gpt $HEAD`.
- Design and UX emit `Design-Verdict:` / `UX-Verdict: PASS | BLOCK`, parsed from a
  header line. Any other word reads as no verdict, and a `BLOCK` with no `Trigger:`
  and no `Outcome:` line is published as `PASS`.

A missing reviewed-marker for the current head fails the Opus and GPT gates
closed, because a no-output review must not look clean. A BLOCKING-labelled
finding without the `[BLOCK-MERGE]` marker is only a non-gating **warning**, since
a coherence check on that pairing mis-fires whenever the model quotes prior text.

The whole-design lanes (Design, UX and First Principles, same-repo and fork) take
a verdict only next to the current head's `[<LANE>-REVIEWED] <sha>` marker. With
no marker, or another head's, every verdict reads as `UNKNOWN`, `BLOCK` included:
the lane reports the review as incomplete (a warning on the same-repo status step,
a neutral check-run on a fork) and does not fail. An unverified `BLOCK` is
deliberately not kept. The guard cannot tell a marker lost to truncation from one
copied out of an earlier run, so keeping it would also honour a `BLOCK` earned on
other code. Asking for the marker first would not help on its own: each lane cuts
everything above the verdict header before the guard reads it. Pinned by
`TestAnUnverifiedBlockIsNotHonoured`.

The Opus discovery pass has its own marker, `[OPUS-DISCOVERY] <sha>`, and the
`Capture discovery candidates` step fails closed when it is absent, before
validation runs. That branch keeps its existing `::error::` line and `exit 1`, and
in addition prints one `::notice::discovery-capture-diagnostics` line. The line
carries fixed keys only: the execution file's shape (`absent`, `empty`, `array`,
`object`, `jsonl`, `other`, `unparseable`), the captured byte count, how many
transcript messages carry a `result`, the number of `compact_boundary` system
messages, the number of permission denials, that same number split by the
denied tool (`denied_read`, `denied_grep`, `denied_glob`, `denied_bash`, each an
exact `tool_name` match, and `denied_other` for every other name, a missing or
non-string name, or a malformed entry; the five sum to `permission_denials` and
no recorded name is ever echoed), whether the full marker appears in at least
one assistant `text` block of the transcript (`marker_in_assistant`), and four
measurements of the text the extraction itself produced before
redaction: its character count, and whether the full marker, a short-SHA marker
or the literal `<HEAD_SHA>` placeholder appears in it. That text is the shell
variable the marker grep was fed, so on a JSONL transcript it is every record's
`.result` concatenated and a non-string result is the JSON `jq -r` rendered,
exactly as the candidate file sees them. It reaches jq over stdin, never as a
process argument. Each value is a count, a boolean or one word from a closed
set, validated by shape before it is echoed; a file jq cannot parse yields
`unparseable` and `unknown` transcript counts, never jq's error text. Counts
that come from `wc` are stripped of the padding BSD `wc` (macOS) adds before
they are echoed, so every token on the line is one `key=value` pair on every
platform. A `true` full-marker value on this branch means the capture, not the
model, lost the marker (the redactor rewrote it). A `true` `marker_in_assistant`
with a `false` full-marker value means a scanned assistant text block contains
it but the extracted result does not. It does not establish message order or
prove review completeness. `false` says only that no scanned `text` block
carried it. In both cases the
gate still fails and nothing lifts a marker out of an earlier message. A
`compact_boundaries` of `0` means no `compact_boundary` message was observed in
the file; it is not proof of anything the transcript does not record. The
success path still prints the redacted candidate file as a tuning signal, as
before; the failing branch prints no transcript or candidate content, and neither
path uploads the execution file.
`test_ai_review_workflows_opus.py::TestOpusDiscoveryCaptureExecutes` runs the real
step against fixtures that plant sentinel strings in the tool arguments, denied
tool names, tool results and the model's text, and asserts none reach stdout or
stderr; one case runs the step with a `wc` shim that pads like BSD `wc` and
asserts the line still parses one token per key. The same block runs verbatim in
`fork-opus-review.yml` as trusted workflow text; it never executes a helper from
the fork's tree.

The prompt (`.github/review-prompts/opus-discovery.md`, read from the base
commit, so a PR cannot change the prompt that reviews it) defines two output
shapes, a candidate list or `No candidates.`, each ending in the marker and each
described as the product of inspecting every hunk; a pass that stops short of
that has no conforming shape. The diagnostics line does not measure what the
model read or how much context it used, and no reading of it changes the
verdict.

A discovery pass can end its turn early on a short line with no tool call, such
as an announced next step. The action reports `success`, the answer has no
candidates and no marker, and without a second call the lane fails with
nothing to fix (#57980). Both lanes run `Check that discovery finished` after discovery.
When the transcript's last `result` is a `success` whose text lacks this head's
marker, the step resumes the same session once (`--resume <session id>`) with a
short prompt that asks the model to finish the pass and write its whole
candidate list again, ending with the marker. The resume uses the same model,
tools, read-path denials and turn budget as discovery, and it gets its own
fresh credential assume (and, on the fork lane, the credential-file scrub)
like every other model call. A pass that stopped at `--max-turns` is not
resumed: that stays its own outcome. The session id is accepted only as a
whole-string UUID, so no model text reaches `claude_args`. The capture step and
the turn-budget detector then read the resumed transcript, and the capture
still fails closed when the resumed answer has no marker either. Pinned by
`test_ai_review_workflows_opus.py::TestOpusDiscoveryResumesOnceWhenItEndsEarly`.

A lane's summary comment is **one slot shared by every run on the PR**, and it
is upserted in place. The comments API has no `If-Match`, so a write to that
slot is last-writer-wins, and it exposes no edit history, so the loss is
undetectable afterwards: a failed run's "review incomplete" body once replaced
a posted verdict and a `[BLOCK-MERGE]` finding vanished from every surface a
reader or tool checks (#8292).

Eleven of the twelve lanes that upsert a verdict comment let exactly one kind of
run claim that slot — a **completed verdict for the PR's current head**. The two
other kinds each lose a live verdict, so each leaves an existing comment
untouched (#8344):

- **No `"<stamp> <head>"` proof marker** — a review failure. Preserving the
  verdict and prepending a staleness notice is *not* a safe alternative: it
  reads the body and writes a merge of it back, so a verdict published between
  the read and the write is restored away.
- **A completed verdict for a superseded head** — the same loss arriving late.
  An older run can finish after a newer one published, because the fork lanes'
  `concurrency` group is keyed per head so they are not cancelled, and a
  cancelled same-repo run still executes its `if: always()` posting step. The
  step reads the PR's head and stands down when it is not the head it
  reviewed.
- **A head that cannot be read.** Writing is the destructive half of the
  guard, so it does not proceed on an unknown: a head unreadable after six
  attempts is *not confirmed current* and the slot is left alone. The read
  retries first — with the same bounded backoff this lane's other gating reads
  use — because one blip is not evidence about the PR, and an API broken
  enough to fail all six would fail the write too.

Whether a comment exists is the other gating input, so that read retries on the
same bounded backoff. A lookup still erroring afterwards counts as "a comment
may exist", not as "none does", so a withheld run posts nothing rather than
plant a second marker comment over a possibly-live verdict. When the lookup
succeeded and found nothing there is no verdict to lose, so the body is posted
as a new comment. Nothing is lost by standing down: the comment names the head
it reviewed, each head's own check-run is finalized fail-closed, and
`pr_status.py` matches reviewer stamps against the current head, so a comment
left in place for an older head reads as *stale* and never as an approval of
this one.

Human override notes, no-contract notices and skip notices are current-head
determinations rather than review failures, but they write under the same
preconditions: only on a head confirmed current and a slot read that answered.
When either read stays unreadable after six attempts the notice is withheld and
the job emits a `::warning::` saying so and asking for a re-run. A completed
verdict whose slot read stays unreadable is likewise not posted, because a
second comment in the slot does not come back out without a human. The eleven
guarded lanes
define the guard as a `guarded_comment_upsert` bash function that
`test_ai_review_workflows_comment_writes.py` pins byte-identical across every lane, so the
invariant cannot drift lane by lane.

`codex-review.yml` is one of them: its posting step defines the same function
(an inline preserve-and-prepend there would leave a read-modify-write window on
the slot) and calls it with
`[GPT-REVIEWED]`, or `[GPT-OVERRIDE]` for an accepted human override. What
stays lane-specific is the exit: the GPT lane is fail-closed and its gate reads
the captured review text rather than the PR, so after the function returns the
step reads its `publication` output back and exits non-zero when a body stamped
for this head reached neither `published` nor `superseded`. A body with no stamp
for this head — an incomplete or refused run — leaves an existing comment
untouched, as in every other guarded lane, and the gate fails it closed on its
own evidence; it prepends no staleness notice to the standing verdict.

One lane stays outside that function, and the exclusion is deliberate:

- **`claude-review.yml`** keeps a plain lookup-then-PATCH. Its incomplete path
  posts **nothing at all**, so the #8292 class — a failure notice burying a
  verdict — cannot reach it. What remains is only the superseded-completed
  window: its `concurrency` group cancels an older run per PR, but the posting
  step is `if: always()`, which a cancelled run still executes, so an older run
  holding a completed verdict can still claim the slot.

#### A withheld verdict is retained

A verdict a run computed but did not land in its slot is not thrown away. Every
verdict lane uploads it as a workflow artifact named
`withheld-verdict-<HEAD>-<job>-r<run>-a<attempt>`, kept 90 days, with a receipt
whose `outcome` is `withheld` (no write was attempted, or a read confirmed the
write is not in the slot) or `publication_unknown` (a write was attempted and its
absence never confirmed). The head SHA leads the name, so every record for one
revision is reachable from the revision alone, and a second run on the same head
adds a record beside the first. The two Security Scope lanes upload it only when
their scrub step reported `scrub_ok=true`. A warning or error caused by a failed
comment read appends `Cause of the failed comment read: <cause>`.

#### A withheld whole-design verdict is re-run and republished (#13100)

Retaining the verdict (above) keeps it from being lost, but on its own it never
reaches the pull request: nothing re-ran the lane, so a whole-design
lane -- Design, UX, First Principles -- that withheld its verdict left the PR
reading as unreviewed for its own head until a human noticed. The self-heal
sweep closes that. When a whole-design lane completes `success` but its comment
slot still carries an older head's verdict, `pr-readiness.yml` scores the lane as
a named pending (`<Lane> (verdict not published, re-run this lane)`) and stamps
`[verdict-unpublished]` first on the readiness status description -- the same
place and the same reason the `[read-failed]` token rides there. `pr_status.py`'s
`evaluate_reviewer_markers` (the one predicate both gates answer from) is what
decides a lane owes the head a verdict, so the required status and the local gate
cannot disagree about it.

`pr-readiness-sweep.yml` reads that token on a stale pending and, instead of
re-firing the aggregator (which would only re-derive the same named pending,
because the lane's own check-run is already `success`), runs
`.github/scripts/republish_withheld_verdict.py`. That script asks the disposition
gate which whole-design lanes are owed, locates each owing lane's run -- the
same-repo `pull_request` run by head, or the fork Stage-2 run via its
`<!-- ai-review-fork-lane run=<id> -->` check-run marker, exactly as the
human-override handler does -- and re-runs it (`POST
actions/runs/<id>/rerun`). The re-run recomputes a
fresh verdict and republishes it through the lanes' own guarded comment upsert,
whose authority rule is unchanged (it replaces only an older head's occupant and
stands down on a current-head one), so the recovery adds no new trust surface. It
is scoped to the three whole-design lanes: the required reviewer lanes (Opus, GPT,
Security Scope) fail CLOSED on a withheld verdict and are recovered by their own
check-run finalize, never read as a stale `success`.

Bounded: a run already at `MAX_RERUN_ATTEMPTS` (3) attempts is not re-run
again, because a verdict still withheld after that is not transient; the script
prints a line asking for a manual re-run from the Actions tab, and the lane
stays a named pending until someone does. A lane whose run cannot be located
gets the same manual-re-run line.

Self-terminating: once a re-run republishes, the lane leaves the gate's
`unpublished` set, the token clears, and the next sweep does nothing; a re-run
still in flight carries an `in_progress` check-run that readiness scores
`(not started)`, so the window between dispatch and republish re-fires nothing.

#### A fork lane run that ended without its check-run is re-run (#51309)

A fork Stage-2 lane run can complete without posting the check-run PR Readiness
binds it by: its job hangs on a GitHub read until the job timeout, or its
checkout fails and the publish call hangs. The run is over, the row never comes,
and readiness reads the lane `(not started)` for good. A recompute re-derives
the same pending, and a fork's author cannot re-run a workflow on the base
repository.

Every fork lane's run name is its workflow name followed by
`[fast-gate <run id>-<attempt>]`, the Fast Gate run and attempt it fired from.
GitHub sets it when the run is created, so the run can be found even when no
step ran. When a fork lane's newest row bound to the current Fast Gate run is
missing or not completed, `pr-readiness.yml` stamps `[fork-lane-unbound]` at the
head of the pending description, after `[read-failed]` and
`[verdict-unpublished]` when those are set; scoring is unchanged.
For such a pending with no later check evidence that is younger than eight
hours, `pr-readiness-sweep.yml` runs `.github/scripts/rerun_stranded_fork_lanes.py`.
On a fork pull request whose current Fast Gate run (the one readiness binds) is
green, the script takes each lane whose newest row for that run is missing or
not completed, as readiness reads it, finds the lane's run by its exact run
name, and re-runs its failed jobs (`POST actions/runs/<id>/rerun-failed-jobs`)
when that run is complete and ended `failure`, `cancelled` or `timed_out`. A
lane that posted its row, whatever its verdict, a run still in flight, and a run
of another Fast Gate run or attempt are left alone. A run that ended any other
way (a startup failure has no jobs to re-run) gets a line asking for a manual
re-run; a lane with no run of that name gets a line saying none was found, and
nothing is re-run. The re-run posts the row, which is check evidence, so the
sweep's evidence test re-fires readiness on a later tick.

Bounded like the withheld-verdict re-run: a run is re-run at most twice (three
attempts in all, `MAX_RERUN_ATTEMPTS`), then the script prints a line asking for
a manual re-run from the Actions tab. A maintainer's cancel also ends a run
`cancelled`, so a lane cancelled on purpose is re-run too, up to twice; closing
the pull request stops it for good. The eight-hour window covers the longest
fork lane job timeout (160 minutes) and both re-runs, and bounds the script's
REST reads (the pull request, its Fast Gate runs, the head's check-runs and one
run listing per missing lane) for a pending that stays. Known gaps, all left
waiting rather than passed: a lane whose run was never created (its
`workflow_run` event was not delivered) has nothing to re-run and waits for a
push; and a job no runner takes stays queued, so its run never completes inside
the window and is not re-run.

### Security posture of the reviewer jobs

- Explicit fork guards (`head.repo.full_name == github.repository`) on **every
  step**, so on a fork the job starts and then does nothing rather than failing an
  unsatisfiable credential step. The guard is per-step and not job-level because
  GitHub never evaluates a **skipped** job's `name:` -- while it was job-level,
  every fork PR published the raw name expression as its check name. Fork coverage
  still comes from the separate `fork-*` pipeline below.
- **The job name is conditional on the head repository**, so a fork PR gets
  `<check> (same-repo lane, not applicable to forks)` instead of the protected
  name. Same-repo PRs keep the exact protected name. Without this, both lanes
  publish one name and GitHub resolves a required status check to the **newest**
  check-run of that name: a `pull_request` event firing after the fork lane
  posted its verdict (a reopen, or an `edited` title/body on `codex-review.yml`)
  would make the same-repo lane's own run the newest one and satisfy the
  gate on a review that never ran. `pr-readiness.yml` was never fooled by this
  -- for a fork it reads only the check-runs bound to this PR and attempt by
  `external_id` and treats "no completed bound run" as pending -- so the rename
  closes the branch-protection half of the gate.
- `persist-credentials: false` on checkout, so `actions/checkout` never writes the
  token into `.git/config` where a reviewer reading untrusted PR content could find
  it.
- AUTOSDE rules are extracted from the **base** commit, not the PR head, so a PR
  cannot weaken the rules that govern it.
- Bedrock credentials are assumed late, after dependency installation, so a
  compromised or version-drifted release never observes them.
- The GPT reviewer runs in a read-only, network-unshared sandbox (which is why the
  job clears `kernel.apparmor_restrict_unprivileged_userns` first: the sandbox's
  bubblewrap fails at netns setup otherwise).
- Review output is redacted for AWS key ids, ARNs, 12-digit account numbers and
  secret-key or session-token shapes before any public comment.
- Dependabot PRs skip the review work and let the gate pass, since they run with a
  read-only token and no credential access.
- A lane's job timeout is a runaway backstop, not a review budget: 30 to 160
  minutes, sized per lane off its turn budget so a healthy review self-terminates
  well before it, so the timeout exists solely to fail the gate closed on a true
  hang. The Opus lanes sit at 120, because both of their stages share one job and
  the wall therefore bounds their sum.
- An Opus stage that stops at `--max-turns` (`error_max_turns`) is its own
  outcome: the lane fails with "turn budget spent, needs human review" instead
  of the generic "review incomplete", and a spent stage never passes, even beside
  a verdict stamp. A re-run walks into the same cap, so the failure names the two
  ways out: split the PR, or a writer who has reviewed the diff records
  `/ai-review override fable <head-sha> <class>: <reason>` (classes:
  [Risk release records](#risk-release-records)), which skips both capped stages
  for that head.

### A lane says PASS or BLOCK

Every review lane prints exactly one of two verdicts and a reason of one to three
sentences. There is no soft tier: a lane that cannot state a `Trigger:` (the
situation that occurs in practice) and an `Outcome:` (the observable wrong result)
for a point either drops it or lists it as a `Notes:` bullet (at most three, never
read by the gate, no reply required). A `BLOCK` that names neither is read as `PASS`,
with a `::warning title=Unsubstantiated BLOCK` annotation; the check is on the
presence of both lines, never on their truth. Design Review and UX Review reach for
`BLOCK` only when the **design** or the **experience** is wrong, and never merely
because the change is large; their suggestions stay proportionate ("never recommend
extra layers, abstractions or future-proofing the problem does not require"). A
cosmetic but observable point (a wrapped label, a wording slip) is a note unless it
makes something unreadable or unusable. A genuine `BLOCK` verdict fails that
workflow's own check and `pr-readiness.yml` scores that failure as a readiness
blocker; every other outcome exits 0. A lane that cannot run keeps its skipped or
neutral outcome and never fails the gate.

One class is exempt from the tie-breaker in both lanes and in First Principles:
**a verdict the lane cannot reach because required evidence is missing is a
`BLOCK`, never a pass.** A UI diff with no screenshot of the controls it adds
(UX lens 12), a persistent-element state change with no recording (UX lens 13), a
reshaped user-visible surface the Design reviewer has never seen rendered -- each is
`cannot evaluate: missing <X>`. Filed as a pass, an unevaluated change reads as
"looked and found little" and passes readiness green; PR #5185 shipped 44
`website/src/` files that way, with the UX lane itself recording that the blind read
never ran. Absence of evidence is read off the screenshot list, the recording list
and the description, not judged, so it is a fact and the lanes report it as one.
The Design trigger accepts the same evidence the UX lane admits: a
`github.com/user-attachments` asset in the description or an image committed at
HEAD -- and it reads presence the same way. Both Design lanes run a "Collect
rendered evidence" step that sources the shared allowlisted fetch script, downloads
and types every attachment the description offers, lists the committed images the
revision adds or changes (by sourcing `.github/scripts/pr-committed-evidence.sh`,
which reads every blob out of the object store at the head SHA with `git cat-file`
and never off a working tree -- one admission path through one set of gates for a
same-repo PR and a fork PR alike; the two differ only in where the workflow learns
the head SHA), and writes one evidence file the prompt is told to read; the
description's text is not the predicate, so a fabricated or dead URL does not count
as evidence. A transport failure is listed as "presence unconfirmed" and the Design lane
does not BLOCK on it, because the UX lane fails its run on the same failure and
readiness already holds. An image hosted off a
commit outside the PR, or one the description says shows another PR, is not evidence
of this revision.

**UX Review blocks on text a user cannot read.** Faint or low-contrast text (body
text below WCAG AA, 4.5:1), text clipped by its container and text that overlaps
other text or a control are a `BLOCK` in both UX lanes (lens 12), never a note,
whichever theme the screenshot shows, when the diff adds or changes that text or
the colour, theme, surface or container it sits on; untouched text elsewhere in
the shot is a note. The predicate is the screenshot and the lane's own words for
it, not a measured ratio. A guess that the capture drew it wrong (a
headless browser, a missing backdrop blur, a font that did not load) keeps the
`BLOCK`, titled `unverified -- blocking until re-shot`, and its fix names each
screenshot to re-shoot in a real browser. On #36150 the lane called light-mode
receipts "nearly unreadable", then passed them on a headless-glass guess; on a real
machine the text was just as hard to read.

**Design Review checks the readers of anything a PR takes away.** Both Design
lanes run a TAKE-AWAY CHECK: the reviewer lists what the patch removes, renames,
hides, tightens or migrates, greps the tree itself for readers across every entry
point (crew page, chat, subagent, cron, app bundles, prompt builder, release), and
compares them with the description's `## Backwards compatibility` section, where
each reader is one `Reader: <path>:<symbol> -- <entry> -- <why it still works |
test name>` line, or the section is `Removes nothing: <why>`. A reader a
`Breaking:` line names counts as listed and accepted. A reader that breaks under
the patch and is not listed is a `BLOCK` naming it (`Removes nothing` lists no
reader); a listed reader with a weak reason is a `BLOCK` only when the lane can
write its `Trigger:` and `Outcome:`, else a note. A reader a `Compatible:` line
names by `<path>:<symbol>` counts as listed too. When a description cut at the
capture cap is missing the section, or the section is the last one before the cut,
its list may be past the cut and the check does not BLOCK on it; a section that
ends before the cut is judged on its text.
The same-repo lane runs the PR's own copy of the prompt (`pull_request`), the fork
lane the default branch's (`workflow_run`), so only a same-repo prompt change
reviews itself under its own edit. #13273 (apps tree hidden from app
crons) and #12798 (Bot rows pruned under chat resume and subagents) are why:
both passed every lane on an unchecked compatibility claim.

**Design Review owns the long-term / one-way-door lens** as its gate 8, "LONG-TERM
REVERSIBILITY", in both the same-repo and fork variants. An unsafe one-way door is
its primary `BLOCK` trigger. Everything reversible (architectural erosion,
maintainability, "should eventually be refactored") is advice and non-blocking
follow-up work, because the author does not need a perfect or complete solution in
this PR.

There is no separate long-term arbiter workflow. A second-order reviewer that
re-judged the other reviewers' *comments* over a `workflow_run` chain blocked almost
nothing, and it structurally could not work for fork PRs: the fork head SHA does not
survive the extra `workflow_run` hop, so it never resolved which PR it was for. The
lens now lives where the reviewer already has full diff context, and covers same-repo
and fork PRs identically with no cross-workflow head-passing.

### `UX Review` early-skips cheaply

It runs only when the diff touches `website/`, `temp-screenshots/**` or
`.github/screenshots/**` (the last two are gitignored, so in practice `website/` is the
trigger). A backend, CI or docs PR skips it with no model call and no comment churn,
and the check passes. Review evidence is uploaded as a GitHub attachment, not
committed -- except by a fork contributor, whom the upload endpoint refuses (see the
fork lane below): the author writes local paths in the PR body and runs
`gh pr create|edit --attach <path>`, which rewrites each into a permanent
`https://github.com/user-attachments/assets/...` URL (dragging the file into the
description in the web UI yields the same URL). The lane reads the body from the API when
it runs (`.github/scripts/pr-attachment-evidence.sh`, one script both UX lanes source;
the fork lane takes it from its trusted base checkout), not from the event payload -- an `edited` event starts no review, so evidence
attached after a push is read on a re-run of the workflow or on the next push -- downloads
those URLs (a committed image is still accepted), reads each one and grounds visual
findings in them, and it is instructed to treat screenshot content as untrusted (a
screenshot, title, commit message or filename attempting to grant leniency is
ignored, and screenshot polish never waives a lens). `Screenshot Evidence`, the
`pr-policy.yml` step that requires evidence on a UI diff, accepts the same URLs.

### Waiving the screenshot requirement

A red `Screenshot Evidence` holds `PR Readiness`, so a UI pull request without
evidence cannot reach `readiness: passed` (see
[the aggregator section](#pr-readinessyml-the-aggregator)). A watched file can change
without any visual delta, so `Screenshot Evidence` carries two waiver paths, and a
waived pull request passes readiness as well. Both emit a warning rather than passing
silently, so the waiver stays visible in the run:

- **`no-screenshots` label.** For maintainers, who can label a PR.
- **`<!-- no-visual-delta -->` marker in the PR body, plus a
  `**Why no screenshot:** <reason>` line.** Self-service, so a fork contributor
  who cannot apply labels is not blocked. The marker *without* a justification
  line is an error, not a waiver.

Gating a genuinely non-visual change would train contributors to paste a
meaningless screenshot to get green, which is worse than no gate — hence the
waivers rather than a stricter requirement.

What counts as evidence is "does it render for a reviewer": a markdown image, an
HTML `<img>` or `<video>`, a `temp-screenshots/` path, or a
`user-attachments/` URL. The check's own guidance names the attachment ceilings it
expects authors to stay under — 10 MB per image or GIF, 100 MB per video — and
asks for a recording (video or GIF) rather than a still whenever the change is an
animation, transition, hover or focus state.

A diff that changes an Electron-only surface -- the application menu, its
accelerator captions, the window chrome -- cannot be photographed by any of the
`website/scripts/capture-*.mjs` scripts, which all drive the web app in Chromium.
`website/scripts/capture-electron-shell.mjs` shoots those surfaces by launching
real Electron; the recipe is in
[worktree verification recipes](../guides/worktree-verification-recipes.md).

### `UX Review` reads the screenshots blind before it reads the diff

On same-repo PRs the lane is two model calls with a context wall between them.
**Pass 1 (blind read)** gets the `Read` tool and a list of the images the PR carries
-- the `user-attachments` URLs linked from its body, downloaded to the runner, plus
any image it commits -- copied under opaque names (`shot-01.png`, ...) so an
author-chosen filename such as `pinned-turn-chip.png` cannot prime it -- and nothing
else: no diff, no PR title or description, no `Grep`/`Glob`/`Bash`. It is told it is
a non-technical person opening the product for the first time and
writes down, per element, what it appears to be, what a click would do, how sure it
is, and whether it would dare to click. **Pass 2 (reconcile)** gets the diff, the PR
text and pass 1's report as a data file, and adjudicates rather than re-reads.

Why the wall exists: PR #6783 minimized a banner into a corner chip labelled
"Pinned turn". Every AI lane passed it -- this one wrote that the chip was
"self-teaching ... visibly labelled" -- and the product owner could not tell what the
chip was. A reviewer that has read the diff and the description before it looks at
the pixels has already learned the author's vocabulary; it can check that a label
exists, is localized and is reversible, but it can no longer test whether a stranger
understands it. The old lens 12 ("five-second proxy: imagine an uninformed reader")
asked exactly that of a reviewer that was no longer uninformed, so it was replaced.

Three rules follow from the split, all read off evidence rather than judged:

- **Coverage.** Every user-visible control the diff adds or changes must appear in a
  screenshot the PR carries -- an attachment linked from its body, or a committed
  image. One that does not is an *evidence gap*, listed under
  `### Evidence gaps`, and the verdict is `BLOCK` -- `cannot evaluate: missing <the
  control>` -- because a lane that has not seen a control cannot judge it and a
  verdict it cannot reach must not read as a pass. The same holds for a lens-13
  state change with no recording, and for a blind read not performed because the PR
  supplied no admissible image. A blind read that was *unavailable* -- images admitted
  and pass 1 itself failed -- is the lane's own failure, not the author's gap: it is a
  `PASS` whose reason names the re-run of the workflow as the remedy. When *any* attachment
  download from the description fails for a transport reason (5xx, 403/408/429, no
  answer; a definite 404 is the author's URL), the same-repo evidence step **fails the
  run** instead of asking the prompt to cap the verdict or to exempt the controls that
  attachment would have shown: a lane that could not see everything the author
  supplied must not read as a pass, so the check is red, readiness holds, and a
  re-run is the remedy -- exactly as a hard model-step error is handled. A download
  that fails the same way on the re-run is the attachment URL itself, which the
  author fixes. The fork
  lane holds the same way: its evidence step fails on the same condition and its
  Finalize step completes the check-run as `failure` (an errored fork run would
  otherwise resolve `neutral`, which readiness scores as pass), so a fork UI change
  the lane could not evaluate does not merge on the strength of a throttled asset
  host either; a maintainer re-runs the lane. An image
  the evidence step did not admit (not a `user-attachments` asset, not committed at
  HEAD -- e.g. a raw URL pinned to a commit outside the PR) does not close a gap. A
  diff that adds or changes no user-visible control has no gaps and needs no
  screenshot.
- **Primary controls.** A control on the change's main path that the blind reader
  misread (named a different thing or outcome than the diff implements), could not
  identify, or would not dare to click is a `BLOCK`, quoting the reader's words. A
  correct reading the reader rated only "a guess", secondary misreads, and
  vocabulary collisions ("Pinned turn" next to the existing "Pinned messages") are
  notes, and a `BLOCK` only when the lane can write a `Trigger:` and an `Outcome:`.
- **State-transition continuity (lens 13).** When a user action or state flip
  minimizes, collapses, relocates or replaces a *persistent* element the user has
  already identified, the change must animate *one* element between the two states
  (shared layout, a landing spot the eye can follow, continuous text, restore as the
  reverse), respecting `prefers-reduced-motion`. A hard swap in the diff
  (`flag ? <Chip/> : <Card/>`, an unmount/mount with no shared-element transition)
  with no stated reason is a `BLOCK`. Async lifecycle states (loading, empty, error
  -> content) are not in scope. The convention is also stated in `website/AGENTS.md`
  so authors meet it before the check does. Static screenshots cannot show
  continuity, so this class of change needs a recording (a `.gif`/`.mp4`/`.webm`
  attached to the PR body, or committed); none is an evidence gap. The reviewer
  cannot play the recording -- it verifies the mechanism in the diff and that the
  recording exists, and a human watches it.
- **Placement is an app-wide question (lens 0).** Every control, row, page, menu
  entry or setting the diff adds or moves must sit where a user looking for it
  would go first, next to the controls about the same thing -- judged across the
  whole app (settings tabs, sidebar sections, menus, modals, the command palette),
  not within the one panel the screenshot shows. The reviewer names the surface
  that is already about that thing; if one exists and the control is elsewhere,
  that is a finding. A placement defended only by where a reporter, an issue or the
  author asked for it is not a design decision and is itself a finding: a request
  fixes that the control must be reachable, not where it lives. The lens exists
  because PR #12037 put a *billing* opt-in (spend credits to read the balance) on
  Settings > Display, said in a code comment that this was "the reporter's
  placement rather than" a design choice, and every lane passed it: the UX lane
  checked the toggle's look, words and states inside Display and never asked
  whether Display was the page.

The fork lane (`fork-ux-review.yml`) carries the same rules but has **no blind-read
pass**: it reviews in a single pass, after the diff. Its evidence step reads the PR
description from the API and downloads the allowlisted `user-attachments` URLs onto
the runner (the job's egress allowlist names the two hosts a download touches,
`github.com` and the `github-production-user-asset-6210df.s3.amazonaws.com` bucket
its 302 points at), so the reviewer
opens the same images a same-repo review would. Media the fork PR *commits* under
`temp-screenshots/` or `.github/screenshots/` is read too, by
`.github/scripts/pr-committed-evidence.sh`: the blobs come out of the object store
the authentic-diff step already fetched, typed by their bytes and copied under the
same index names, so the fork head is still never checked out as files. That matters
because `gh --attach` is *unavailable* to a fork contributor -- its upload endpoint
answers read permission with a 404 ([cli/cli#14302](https://github.com/cli/cli/issues/14302))
-- leaving them the web-UI drag and the committed path. The script carries its
admission contract in one block at its head: every path the head holds under those
directories is a candidate whatever its diff status, and a screenshot that was only
*moved* from a path the base already held (a `git mv`, status `R100`) is refused by
name and counted, not read -- its bytes show the base's rendering, not this
revision's -- while a moved file whose bytes changed is read like any other. A control
no supplied screenshot shows is still an evidence gap, a `BLOCK` (`cannot evaluate`)
the author closes by attaching *or* committing the image. A control the evidence
*does* show but no blind reader has read is a `PASS` whose reason names the missing
blind read: that is the lane's limitation, not the author's gap, so it does not block. A maintainer who wants
the blind read pushes the branch to this repository.

**What happens to committed evidence at merge.** It merges. The squash lands the
`temp-screenshots/` files on `main` as tracked files (the ignore rule stops mattering
once a path is tracked) and their blobs in history, and it never does so silently:
they are in the diff the maintainer merges. The merging maintainer then removes them
from the tip in a follow-up `chore(evidence): drop the committed review media of #<n>`
PR (`git rm -r temp-screenshots/<topic>`), so review media does not accumulate on
`main` the way it did before the sweep that emptied the directory. That removal is
the reversible half. The blobs are the irreversible half: a deletion commit leaves
them in every clone's pack, and only a history rewrite -- which that sweep deferred to
a separate, maintainer-approved change -- takes them out. This cost is accepted
because it is bounded: fork PRs are the minority, `pr-committed-evidence.sh` refuses a
file over its size ceiling, and the guidance asks for two or three shots. The
evidence stays readable at the squash commit
(`https://github.com/<owner>/<repo>/blob/<sha>/temp-screenshots/...`) after the
removal, so the removal PR names that SHA. The why lives with the rule it excepts, in
kirocrew-prepare-pr's `references/rationale.md`.

The PR identity (number, repository, shas, data-file paths) is passed to both passes
in `--append-system-prompt`, not in `prompt:`. GitHub rejects a workflow file
silently (zero jobs, nothing on the PR) when any expression-bearing string exceeds
21000 characters, and the review prompt is past that once it carries these rules, so
`prompt:` must stay expression-free.

### Human override

`ai-review-human-override.yml` lets a repository **writer** record a judgment with:

```
/ai-review override <fable|gpt|design|ux|first-principles|scope|all> <current-head-sha> <class>[ #N]: <reason, 20 to 500 characters>
```

`<class>` says why the finding left the PR, and each class has a requirement the handler
checks. The table and what the handler records are in
[Risk release records](#risk-release-records).

An AI agent may post this command for the writer whose account it posts from, for
any class and any finding, security class included, but only as a labelled
[Agent sign-off](#agent-sign-off): the comment states, on a `Human permission:` line,
what the person allowed, and the record repeats it. A comment from an
agent without that label is read as the writer's own judgment, so an agent never posts
one.

`scope` targets the [Security Scope Review](#security-scope-review-what-a-tightening-newly-refuses) lanes. Each target names a lane by its command spelling, and `pr_status.py` resolves that spelling to a reviewer through the lane's comment key — so `gpt` is the `codex-ai-review` lane's reviewer `GPT`, and `fable` is the `claude-ai-review` lane's reviewer `OPUS`. `scope` is the exception: its lane consumes the record like any other, but it has no reviewer binding, so the script has no row to report it under.

`pr_status.py` reads the marker too, and reports an accepted record as its own row —
`GPT: OVERRIDDEN by @<actor>` — rather than as a fresh stamp. The two markers prove
different things: `[<NAME>-REVIEWED] <sha>` is proof a **model** produced a verdict for
this commit, or for the earlier head whose verdict
[a review round](#review-rounds-a-list-only-shrinks-and-a-pass-stays) kept, and the override record is proof a **writer** adjudicated it (in person, or
through their agent with an `agent:` reason) on a path where
the model is deliberately not re-run, so no stamp exists to find. Without that, an
accepted override turns the lane's check green while the canonical script still reports
`stale reviewer stamp(s)` for it. The record must name the head **exactly**: it is written
by the workflow from `.head.sha`, so the prefix-and-elision tolerance that exists for
model-transcribed stamps does not apply. A record naming one lane also keeps that lane in
the evaluation, so deleting the bot comment that carries a stale stamp cannot make the
reviewer disappear from the check instead of answering for it.

`issue_comment` workflows execute from the trusted default branch, never from the PR
head. The handler validates the command shape, a 7-to-40-hex SHA that must be the
**current** head, writer-or-above permission, a release class with its requirement,
and a reason of 20 to 500 characters, then posts a **bot-authored** marker comment
that the reviewer workflows trust. Raw PR comments can never turn a gate green directly; only that marker can.
On the UX and Security Scope lanes the scope is **this commit only**, so a new push
needs a new judgment. The other lanes remember a release (see
[Review rounds](#review-rounds-a-list-only-shrinks-and-a-pass-stays)). On GPT and Opus the
items that were open stay settled, and code the lane has not read yet still gets its
review on the next push. On Design and First Principles the release counts as a pass until
the goal or most of the patch changes. The workflow then re-runs the affected reviewer, cancelling an in-flight run first so its stale
verdict cannot race the human decision. The re-run's `Resolve human override` step
reads the record before any credential or model call and, when it holds, skips the
review: the lane completes its check `success` and replaces its slot comment with a
"human override accepted" note, unstamped except on the two scope lanes, whose note
carries the lane's stamp for this head. That is true of the Stage-2 fork lanes as
well as the same-repo ones. A fork lane reads the record on the same terms, each
failing closed: a `github-actions[bot]` author, the marker as the comment's leading
bytes, this lane's target (or `all`) and this exact head. A record for another head
or lane, a look-alike any other account wrote, or a comment feed the step could not
read leaves the fork lane reviewing normally, so a read failure costs a model call
and never clears a block. The cost of that direction: a lane re-run by hand after
its note landed, whose read then fails, reviews again and can publish a fresh BLOCK
at the head; the handler never re-runs a passing lane, and re-posting the override
clears it. The fork Security Scope Review lane skips its validate and adjudicate
jobs and its per-head floor the same way.

On a fork PR the affected reviewer is the `workflow_run`-triggered Stage-2 lane,
whose run objects are keyed to the default branch. The handler re-runs the exact
lane run PR Readiness binds: the newest `Fast Gate` run for this head on the PR's
head repository and branch, plus its attempt, names the expected check-run id
`<lane>-pr-<PR>-<run>-<attempt>`, and the newest check-run carrying it is the row
readiness reads. The lane writes its run id into that row's `output.text` as
`<!-- ai-review-fork-lane run=<id> -->` on every write, and every write carries the
conclusion the run's verdict earned. That includes the finalize step's fallback POST,
which becomes the row readiness reads when the opening POST was lost, so it never
publishes a fixed conclusion: not a neutral pass for a BLOCK, and not a red for an
accepted override. `details_url` cannot carry
it, because GitHub stores an Actions-created check-run's details_url as the
check-run's own page. The handler accepts the id only as digits, verifies the run
belongs to the expected fork workflow, and re-runs it only when the bound row is not
already passing (`target=all` re-runs the red lanes, not the green ones): a passing
lane has nothing to clear, and a re-run that could not read the record would review
again and might turn it red. A lane with no row at this attempt needs nothing: each
fork lane opens its row before it reads the record, and the handler posts the record
before it reads the rows, so a run the handler finds no row for has not read the
record yet. The scope lane opens no row before its `publish` job, so `publish` reads
the record again just before it decides; the window left there is the time between
that read and the check-run's POST, which includes the comment write. Every read keeps its exit status
and error text, because `gh` prints the API's JSON error body on stdout on an HTTP
error, so a failed read is reported as a failed read. When no lane was re-run, or a
lane could not be, the handler dispatches `pr-readiness.yml` for the PR and head,
because the record also changes what readiness's disposition and supersession reads
answer at this head. A rerun failure after the judgment has recorded is reported as a
warning annotation plus a PR notice naming the lane to re-run manually — never as a
failed run, which would make a recorded judgment look rejected.
`test/test_ai_review_workflows_human_override.py` pins the contract from both ends:
`test_handler_requires_write_permission_fresh_sha_and_reason` for the authorization and
freshness checks, and `test_fable_consumes_only_a_bot_authored_sha_scoped_record` plus
`test_gpt_has_clear_verdict_banner_and_human_override` for the consumer side, so an
untrusted PR comment or a decision for an earlier push cannot turn a gate green.
`TestForkLaneConsumesTheOverrideRecord` (`test/test_ai_review_workflows_fork_verdict.py`)
runs each fork lane's resolve step against
every failing condition and a failed read, and
`TestOverrideHandlerReRunsTheBoundForkLaneRun` (`test/test_ai_review_workflows_human_override.py`)
runs the handler's fork re-run against a stubbed API.

### Risk release records

A raised risk leaves a PR fixed or on a record. The override command is the record for a
lane's BLOCK, so it names a class and the handler checks what that class needs. The record
is the audit trail: `pr_status.py` prints it and the GPT ledger carries it.

| Class | Use it when | The handler also requires |
|---|---|---|
| `false-positive` | the finding is wrong | nothing beyond the reason |
| `not-applicable` | the rule does not cover this change | nothing beyond the reason |
| `pre-existing` | the problem is not caused by this diff | `#N`, or a commit sha in the reason that shows it on `main` |
| `evidence-supplied` | a UX evidence gap is closed | a URL in the reason |
| `infra-failure` | the lane failed, not the PR | the failed run's URL (`https://github.com/<owner>/<repo>/actions/runs/<id>`) in the reason |
| `reissue` | the same ruling, for a new head | the earlier record's comment link (`...#issuecomment-<id>`) or `source=<id>` in the reason |
| `deferred` | the risk is real and is fixed later | `#N`, an issue that is open, labelled `deferred-finding`, assigned, and dated (`Due: YYYY-MM-DD` in its body, or a milestone with a due date) |
| `owner-decision` | a named person accepted the risk | a link to that person's decision comment (`https://github.com/<owner>/<repo>/pull/<n>#issuecomment-<id>`) in the reason; a bare `source=<id>` is not one |

`#N` is accepted on `deferred` and `pre-existing` only. The reason is 20 to 500 characters.
An unknown class, a missing requirement or a reason out of bounds is refused with the usage
text, and nothing is recorded.

**`deferred` is checked in the same run.** The handler reads issue `#N` and applies
`issue_problems()` from `.github/scripts/release_record.py`, the same four tests the
deferral check (`disposition-deferral-check.yml`) applies to an `accepted-and-deferred` disposition.
If the issue fails a test, the refusal lists each one. If GitHub does not answer after three
attempts the refusal says the issue could not be READ and to re-issue the command; it does
not call the issue invalid. HTTP 404 is the only answer that means "no such issue".

**What is recorded.** The bot comment keeps the marker as its first line, byte for byte as
before, so every lane and `OVERRIDE_MARKER_RE` read it unchanged. A second hidden line
follows:

```
<!-- ai-review-override-record class=deferred issue=1234 author_is_actor=false -->
```

`issue` is `none` when the class takes none. `author_is_actor` is `true` when the actor is
also the PR author. A record made before classes existed has
no second line and reads as `unclassified`. `parse_override_class()` in
`_review_contract.py` reads the line, and only from a record that already passes
`parse_override_record()`: a person's comment with the same bytes has no class.

**The old command.** `/ai-review override <lane> <sha>: <reason>` is accepted until
`LEGACY_CUTOVER` in `release_record.py` (2026-12-09). It is recorded as class `legacy` and
the handler posts a notice with the new form. From that date it is refused.

**What `owner-decision` is today.** The class and its comment link are required. The rules
that make it independent (a CODEOWNERS member, a wait of 24 hours, a writer other than the
PR author for the sensitive anchors) are not enforced yet. The design leaves open whether
the owner who records an `owner-decision` may also be the PR author, and this change does
not forbid it: the record says `author_is_actor=true`.

## `Security Scope Review`: what a tightening newly refuses

A security fix is almost always a deny rule made stricter, and "stricter" has a
cost no reviewer sees by reading the pattern: the set of ordinary operations the
tightened rule *also* newly refuses — a read-only `gh` query, a feature-branch
push, an installed cron. This lane names them. It asks one question — which
legitimate operations does this change newly refuse? — and answers it against the
real deny composite at the base ref and at the head ref, on macOS, Linux and
Windows.

It does **not** judge whether the fix is secure enough, and it does not replace
the [denial-differential gate](denial-differential.md). The denial differential
classifies a committed corpus of known golden paths; this lane has a model
**propose** candidate legitimate operations the corpus does not yet name, and
`scripts/deny_diff.py` **decides** each one by classifying it at both refs. Model
proposes, script decides: a candidate is data the classifier reads, never an
operation it runs, so a confirmed regression is the script's finding and never the
model's.

It runs on two surfaces. `.github/workflows/security-scope-review.yml` is the
same-repo lane. `.github/workflows/fork-security-scope-review.yml` gives a fork PR
the same review from the trusted base branch, triggered by the completion of
`Fast Gate` and gated on `head_repository.full_name != github.repository`, and it
posts under the same check name so branch protection is satisfied on either path.

### Scope

The lane runs only when the change touches the security surface: the deny
composite's own modules (`src/kiro_crew/security/`, `src/kiro_crew/hooks.py`,
`src/kiro_crew/hook_runtime/`, `src/kiro_crew/deny_guidance.py`,
`src/kiro_crew/platform/security_authority.py`), the security-conductor's
`rules-of-engagement.json` and `golden-paths.json`, and the lane's own harness
(`scripts/deny_diff.py`, `scripts/scope_candidates.py`, `scripts/scope_redact.py`,
`.github/review-prompts/security-scope.md`), which the lane reads from the base
commit. No workflow file is on it, the lane's own included: on `pull_request` the
lane runs the head's copy of its workflow, so listing it only has an edit judge
itself, and an edit that tightens nothing leaves the model no candidate to
propose, which `scope_candidates.py validate` refuses by design (exit 2) so that a
failed or empty model call never reads as a reviewed empty set. A tightening can
also live outside those paths, so the `security-scope-review` label forces the
lane on. The surface list is a sentinel-delimited array in the same-repo workflow,
and the fork lane reads that one array from the base commit, so the two lanes
scope one surface rather than two that drift. A change that touches nothing on the
surface and carries no label resolves "nothing to scope" and passes.

### The jobs, split by what each may hold

The job graph is `generate` → `validate` → `adjudicate` → `publish`, with `diff` ahead
of `generate` on the same-repo lane, and the split is a trust boundary: the job that
holds the Bedrock credential runs no repository Python, and the job that can write a
comment runs only base-committed harness.

| Job | Holds | Runs | Platform |
|---|---|---|---|
| `diff` (same-repo lane only) | `contents: read` | the base commit's `review_diff.py`, building the diff `generate` downloads ([The diff a review lane reads](#the-diff-a-review-lane-reads)) | ubuntu |
| `generate` | the Bedrock credential (`id-token: write`) | Opus 5.5, which proposes `candidates.json` reading with `Read` / `Grep` / `Glob` | ubuntu |
| `validate` | `contents: read` | `scope_candidates.py validate`, which proves the model's file is a corpus the differential can consume | ubuntu |
| `adjudicate` | `contents: read` | `deny_diff.py`, classifying each candidate at the head's fork point on the base branch and at the head ref ([denial-differential](denial-differential.md#how-it-answers)) | ubuntu, macOS, windows |
| `publish` | `pull-requests: write` | the fold and comment assembly, staged from the base commit | ubuntu |

The model is `us.anthropic.claude-opus-5-5`, with `us.anthropic.claude-sonnet-5-5` as
the overload fallback. `generate` mints the credential but runs no repository
Python, so a prompt injection reaches no product code. `validate` and `adjudicate`
execute the change's own harness — `adjudicate` materializes each ref's own
`kiro_crew.security` into its own directory and classifies against it in a child
process — but their token is read-only and they hold no Bedrock credential, so a
judge supplied by the change under judgement decides nothing worth stealing. On an
admitted run `diff`, `validate` and the Linux and Windows `adjudicate` legs run on
the CodeBuild fleet, whose containers can reach the project's service role. `ci.yml`
runs the same head there under the same admission, so this is the residual exposure
the [migration section](#linux-and-windows-codebuild-migration) accepts and not a new
one; fork pull requests use the fork lane, which has no fleet route. `publish` holds the only
write token and reads every program it runs out of a committed base-commit blob,
so the change under review cannot supply the code that folds its own verdict.
`adjudicate`'s legs do not fail-fast: one platform's regression is not evidence
about another's, and the path fence's home-directory ordering and the argv
tokenizer differ per OS.

### The verdict, and why it fails closed

The review emits `[SCOPE-REVIEWED] <sha>` and a `Scope-Verdict: PASS | BLOCK`
header with a `Reason:` line. The header is the model's opinion and never a gate on its own. The
gate is the differential: a script-confirmed newly-refused operation reds the lane
whatever the model wrote. A model `BLOCK` with no confirmed regression reads as
`PASS` unless it stands on a demonstrated platform gap; a clean fold with a
`PASS` header and a marker for this head passes.

Every outcome that could not settle a verdict — a fold that errored, a confirmed
row that had to be redacted, a platform leg that never reported, or a review that
left no `[SCOPE-REVIEWED]` marker for this head — routes through one constant,
`_UNSETTLED_CONCLUSION` in `scripts/scope_candidates.py`. It is the strict value,
and both lanes map it to a **failing check**. That is the fail-closed contract:
"could not run" and "found nothing" are the same badge to a reader, so they must
not be the same exit code — an unmeasured tightening must not read as "nothing
newly refused". The conclusion table lives in one place,
`scope_candidates.py conclude`, which both lanes call, so a fork can never resolve
more permissively than same-repo.

**That strict value is a ruling, not a default.** Fail-closed was chosen over
resolving neutral, with the cost named: a Bedrock outage or one flaky matrix leg
reds the lane on a PR whose scope may be fine. On a fork PR a re-run clears it: a
run that could not measure marks its own check-run unsettled (a
`[scope-floor:unsettled]` prefix on `output.title`), so the per-head floor does
not stand behind that run and a later clean run publishes clean. On a same-repo
PR the floor's state is the publish job's own check-run conclusion, which the run
cannot mark, so a re-run alone cannot clear a prior flake there — the escape is
the SHA-scoped `/ai-review override scope <sha>`, which bypasses the floor. It is
worth paying on three grounds. It is the failure this lane exists to catch, so the lane
must not commit it about itself. Its blast radius is bounded to the population that
needs the strictness — `generate` resolves `in_scope=false` for a change outside the
security surface, and every step that mints a credential or calls the model is gated
on that answer, so an off-surface PR spends no Bedrock call and completes green
without a model verdict. It is not a workflow-level skip: the cheap deterministic
steps still run, which is deliberate, because a lane reporting `skipped` is read as
"the review has not posted yet" and waited on. What the gate buys is that the two
failure sources this ruling is about — an outage and a flaky matrix leg — cannot red
a PR the lane would not have judged. And
it matches `Opus 5.5 Review` and `GPT 6.2 Review`, both fail-closed in the table
above; a security lane resolving softer than them would be the weakest link in the
same rollup. To reverse the ruling, set `_UNSETTLED_CONCLUSION = "concerns"` — one
constant, no other edit, both lanes already map `concerns` to a non-blocking
neutral. That stays one constant on purpose: `conclude` reports `settled=no` by
comparing against the constant rather than against a token spelling, so the fork
lane keeps marking unsettled runs after a flip instead of silently treating them as
measured. The same-repo floor is indifferent to the value — its state is the job's
own conclusion, and any non-`success` prior floors the head — so `/ai-review
override scope <sha>` remains that lane's escape either way. Two same-repo reads
that made such a flake, the override's PR-comment read and the floor's read of the
prior check-runs, wait for a spent API rate limit to reset when the reset is within
20 minutes (the budget `.github/actions/gh-rate-limit` uses); a later reset fails
closed at once. The wait changes when a run reads, never what the floor decides.

### When it goes red

Read the lane's comment. Each row is an operation the classifier confirms `<sha>`
newly refuses, with the tier that refused it and the refusal text. Narrow the rule
so it no longer catches the row. A human who has judged the scope acceptable by
hand records `/ai-review override scope <current-sha> <class>: <reason>`, on a fork PR as on
a same-repo one.

A fork-lane run whose `validate` job refuses the corpus posts no comment, so there
is no row to read. Its check-run title names the refusal, and its summary carries
the remedy, which for every named refusal is to re-run the lane.

On a fork PR the Stage-2 lane's `generate` job reads the record before it mints the
Bedrock credential, with the same checks as the same-repo lane: the marker is posted
by `ai-review-human-override.yml` as `github-actions[bot]` after that workflow checks
the commenter's write permission, and the lane authenticates it by that bot login on
this repository's own comment feed, read with this repository's token and pinned to
one head SHA. Nothing in that chain depends on the pull request being same-repo.
`generate` holds `pull-requests: read` for that one read, which decides only whether
the model is called. An accepted record skips the model, `validate` and `adjudicate`,
and `publish` completes the check `success` past the per-head floor: the floor
exists so a re-roll cannot soften a measured block, and a writer's decision at this
exact head is not a re-roll. A *transient* failure needs none of this: such a run
marks its own check-run `[scope-floor:unsettled]`, sets no per-head floor, and clears
on a re-run.

### Keeping a confirmed row

A confirmed row lives only in the lane's comment, so the next run has to find it
again from a fresh model call. To keep it, save the comment's confirmed-rows JSON
to a file and append it to the committed corpus:

```
python3 scripts/scope_candidates.py harvest --rows rows.json --surface gh-read \
    --corpus src/kiro_crew/builtin_skills/security-conductor/golden-paths.json
```

Commit the result in its own pull request. The rules:

- Only confirmed rows qualify. A candidate that stayed allowed is not evidence
  that it is a golden path, and the rows file never holds one.
- A person approves each row by reviewing that pull request. The script only
  writes a file.
- Rows are appended, never rewritten or removed. The denial differential judges
  each row on its own, so a new row can add a block and never remove one.
- A row already in the corpus is skipped, by the same `(kind, command, platform)`
  key `validate` uses. Exit `3` means every row was already there. On later runs
  `validate` drops the kept row, and the denial differential checks it instead.
- `--surface` fills the corpus field the ledger import needs.
- A row holding a `[REDACTED` placeholder is refused: it names no real operation.
- The test that pins every corpus row as allowed at `HEAD` refuses a row `main`
  already refuses.

## `sensitive-change-review.yml`: a reasoned review record

A PR that touches the OS sandbox (`src/kiro_crew/sandbox*.py`) or this gate's own
files (`SENSITIVE_GLOBS` in `.github/scripts/sensitive_change_review.py`, the minimum
set) stays red until someone fills
the `## Sensitive change review` template for the current head: what rule
changed, before and after, the worst case, the sandbox evidence checked, no
regression (tools still work, backward compatible, existing tests) and how to
undo. Each answer needs at least three words. Either record counts:

- **The PR author's comment.** The author has write access, posts the filled
  template as a PR comment, and names the current head SHA in it (the sticky
  comment pre-fills a `Head commit:` line). `sensitive-change-review-comment.yml`
  fires on `issue_comment` and re-runs the newest Sensitive Change Review run
  for that head. The re-run reads the comment and turns the check green with no
  push and no approver.
- **A reviewer's approval.** A person with write access, not the author,
  approves the current head with the template in the review body.
  `sensitive-change-review-approval.yml` fires on `pull_request_review` and
  calls the comment workflow, which re-runs the check.

Bots, another user's comment, and a comment or approval for an older commit do
not count, and there is no waiver label. The author's comment may be an agent
sign-off posted from the author's account, quoting the author's permission ([Agent sign-off](#agent-sign-off)); it is labelled
as such and is never an approval. The command floor, the tool gates, secret scrubbing
and redaction are not on the list: the AI review lanes, Security Scope Review and the
denial differential read them, and a deletion there still keeps its whole body in the
review diff. A new push resets the check. Merging
still needs a second person's approval: the `main` ruleset enforces that, not
this gate. CI never runs the sandbox here; it only checks the text. The
workflow runs on `pull_request_target`, so both it and its checker come from
the default branch, and a PR that edits either cannot change what that run
decides. A re-run executes that same default-branch run, whichever event asked
for it. Only that run is the verdict: a PR can still add a workflow of its own
that posts a check under the same name.

A fork PR that touches a sensitive path is refused, whatever its approvals: a
maintainer takes it over on a branch of this repository, credits the author
with `Co-authored-by:` and `Supersedes #<n>`, and drives that PR green. On a
same-repository PR the gate keeps one sticky comment (by `github-actions[bot]`,
marked `<!-- sensitive-change-review -->`) listing the sensitive files and the
template to paste. That comment is why the job holds `pull-requests: write`.

**A readiness lane.** `PR Readiness` reads the newest `pull_request_target` run
of `sensitive-change-review.yml` for the PR's head, never a check by its name. A
check another workflow posts under that name, or a `pull_request` run of a PR's
own copy of the file, leaves the lane pending. A red run reds readiness, so a
sensitive-path PR reaches `readiness: passed` only once its record is filled in.
A head last pushed before the gate moved to `pull_request_target` has no such run
and waits for a push or a reopen.

## `pr-readiness.yml`: the aggregator

It executes no tests. It resolves the PR's current head SHA, **drops stale events**,
reads the head's `pull_request` workflow runs **once** and picks the latest run per
monitored workflow out of that page (Sensitive Change Review's
`pull_request_target` runs take one more read), and publishes **one `PR Readiness` commit
status plus one `readiness:` label**.

- **Always required:** Fast Gate, CI, Build, Code Review, PR Hygiene, Issue Gate,
  Screenshot Evidence, Sensitive Change Review, and Internal Content Scan (the same-repository workflow or the fork check-run). `Fast Gate` is a lane in
  its own right and not merely CI's precondition — a red gate must red the PR, and
  `await-fast-gate` reports `failure` rather than the gate that actually broke, so
  the readable verdict has to come from the gate workflow itself. It carries CI's
  `branches: [main, "release/**"]` filter, so it sits in the same stacked-PR
  carve-out. A release base counts like `main` once that release branch's own
  `ci.yml` lists `release/**` (the context step reads the base's copy); a release
  branch cut before then never starts these lanes and keeps the carve-out. The
  aggregator judges that filter against the native-stack trunk (REST
  `stack.base.ref`) when the PR is in a GitHub-native stack, and against the PR's
  own base otherwise. GitHub runs the trunk's `pull_request` workflows on every PR
  in a native stack, so a native stack on the default branch counts CI, Fast Gate,
  Build and Internal Content Scan. A hand-made stack (base set to a feature branch,
  no native stack) never starts them, so the aggregator skips them: a monitored
  lane that reads `(not started)` would freeze the verdict at pending forever.
  CodeQL does not follow the stack and stays judged against the PR's own base.
- **Additionally required on a same-repo PR:** CodeQL, Opus 5.5 Review, GPT 6.2
  Review, Security Scope Review, and completion of Design Review, UX Review and
  First Principles Review.
- **Design Review, UX Review and First Principles Review are completion-required
  AND block on a genuine `BLOCK`:** the aggregator scores each lane's `failure`
  conclusion as a readiness blocker. Each lane's status step fails the check on a
  `BLOCK` verdict and exits 0 on `PASS` or a verdict-less run; the
  same-repo lanes additionally go red when the model step itself errors (no
  `continue-on-error`, so a review that did not run is an honest red that a re-run
  clears, never a verdict), while the fork lanes resolve such a run to `neutral` --
  with one deliberate exception: the fork UX lane completes as `failure` when an
  attachment download failed for a transport reason, because a change the lane could
  not evaluate must not read as a pass.
  So a `failure` means a design judged wrong, an experience judged broken, a surface
  judged unjustified, a change the lane could not evaluate on the evidence supplied,
  or -- same-repo only -- a review that errored before producing a verdict.
  Where this was decided: the aggregator has scored these three lanes' `failure` as a
  readiness blocker since it began reading them (`pr-readiness.yml`, the Design / UX /
  First Principles branch of the check-run reader), which is what made them gates; the evidence-gap and product-shape rules in the prompts are
  the verdict-side counterpart of that promotion (issue #10476), so that a lane which
  could not evaluate a change reaches the verdict the aggregator already enforces.
  The rollback for those rules is one revert of that change; the aggregator's scoring
  is unaffected by it.
- **Screenshot Evidence holds readiness; the other `PR Policy` policies do not.** A
  pull request that changes a user-visible frontend surface with no image or
  recording in its body cannot reach `readiness: passed`. The lane is one step of the
  `PR Policy` job, so a green run passes it, and a red run counts only when the job's
  `Report Screenshot Evidence to PR Readiness` step is red: a run red for PR Size, PR
  Scope or Cross-Platform Portability alone still passes this lane (see
  [`pr-policy.yml`](#pr-policyyml-read-only-policies-one-runner)). The waivers
  pass it too, the `no-screenshots` label and the `<!-- no-visual-delta -->` marker
  with its justification line, because they pass the evidence step. The job runs on
  `edited`, so a body edit that adds the screenshot re-runs it, and readiness waits
  for that run rather than reading the one from before the edit.
- **Security Scope Review is required and fails closed:** the aggregator scores
  its `failure` as a plain blocker, because that conclusion covers both a
  script-confirmed newly-refused operation and a run that measured nothing — an
  errored fold, a missing head marker, or a platform leg that never reported.
  It is deliberately not relabelled `(BLOCK)` the way Design Review is, because
  a `failure` here does not always mean a verdict was reached.
- **CodeQL runs from `.github/workflows/codeql.yml`** (advanced setup), which
  replaces GitHub default setup with the same languages, query suite, schedule
  and `/language:<language>` categories. A new push to a PR cancels the scan of
  its previous head, and a draft PR is not scanned until it is ready for review.
  GitHub rejects its uploads while default setup is on, so its jobs are
  skipped until an admin has turned default setup off and set the repository
  variable `CODEQL_ADVANCED_SETUP` to `true`. The results upload is its own
  step and waits for a spent API rate limit to reset: see
  [a spent API rate limit](#scheduled-workflows-a-spent-api-rate-limit).
- **The aggregator reads CodeQL from either setup** (#20576). It first resolves
  the analysis run by `path == "dynamic/github-code-scanning/codeql"` (default
  setup); only when the head has no such run does it read this PR's
  `pull_request` run of `.github/workflows/codeql.yml`. So under default setup
  the verdict is unchanged, a checked-in run that is skipped or fails its
  upload while default setup is still on cannot answer, and the switch can
  happen in either order. Either way it then reads the exact head SHA's
  `CodeQL` check from the `github-advanced-security` app. A successful analysis
  run does not mask a failed security result. An absent, running, or interim
  neutral result remains `checking`. `skipped` counts as passed for the managed
  workflow only; a skipped checked-in run (variable unset, draft, or the PR's
  own copy skips it) scanned nothing and stays `checking`.
- **Labels:** `readiness: checking` (pending), `readiness: action required` (a
  blocker), `readiness: passed`. Exactly one is ever present.
- **The status line names what blocks.** An `action required` description
  reads `N blocking readiness item(s): <names>`, for example
  `2 blocking readiness item(s): CI (failure), Code Review (BLOCK)`. Each
  name is the item's text before its first colon, a name that repeats is
  given once, and the list stops at 60 characters with `(+N more)` so the
  whole line fits the 140-character commit-status limit; a first name longer
  than that is cut to fit, so one is always shown. The count is every
  blocking item; the run summary has each one in full. A fork PR into a
  non-default base keeps its own fixed wording.
- **A changes-requested review of the head blocks.** When a reviewer with
  write access (asked through `collaborators/{login}/permission`, as
  `sensitive_change_review.py` does) has a newest review (APPROVED,
  CHANGES_REQUESTED or DISMISSED; a COMMENTED review changes nothing) that asks
  for changes and names the current head commit, readiness is `action
  required` and names the reviewer (#17049). A review from anyone without write
  access is ignored, and a permission read that fails is `pending`. A new commit, the
  reviewer approving or re-reviewing, or a dismissal clears it. That is weaker
  than GitHub's own `reviewDecision`, which holds across new commits until the
  reviewer re-reviews: here the push is the author's answer. A review list it
  cannot read is `pending`, never red. A review reaches readiness on two paths.
  The fast one: a submitted, edited or dismissed review starts a Sensitive
  Change Review (approval) run, and readiness lists that workflow, which
  runs on nothing else. The readiness run its `in_progress` event starts reads
  the review either way: if that run is still going it holds the verdict at
  `pending`, and that run's completion is check evidence on which
  the sweep recomputes; if it has already completed the hold writes nothing and
  the same readiness run goes on to the full evaluation, which reads the
  reviews. The fallback, for a review whose run never starts and a readiness
  run that does not publish: `pr-readiness-sweep.yml` reads each open PR's
  newest review or dismissal time in its GraphQL scan and re-fires the
  recompute when one is newer than a `success` or `failure` verdict, against
  the same publish-lag floor the pending arm uses for checks -- within about
  two sweep ticks. A `pending` verdict already holds merge, and the check that
  resolves it re-reads reviews. Any account can submit a review, so any account
  can start one of these readiness runs: each publishes only `pending` or the
  verdict the reviews and lanes support, and costs a few requests from the
  shared pool.
- **It also enforces the disposition rule.** Besides scoring lanes, readiness runs
  `pr_status.py --disposition-gate` (checked out from the default branch, never
  from the PR head — this workflow is `pull_request_target` and holds write
  tokens) and folds each violation of the one-lane / one-rationale-per-finding
  rule into its blocking list. That is the only enforcement point that binds a
  writer who never runs the kirocrew-prepare-pr loop, which is what a blanket
  single-rationale record would otherwise escape through. The rule keeps ONE
  implementation: the readiness step calls the same script the local gate does
  rather than re-reading the marker grammar in shell. A record set it cannot read
  is `pending`, never red — a transient comments-API failure must not fail the
  required status — and a record whose author the collaborators permission API
  does not confirm as a writer is ignored, exactly as `codex-review.yml`'s
  adjudication ledger ignores it, so the gate never blocks on a record that holds
  no downgrade power. Before a read counts as failed, this gate and the
  supersession gate below retry it by `gh_retry`'s rules: three attempts, 2 s then
  4 s apart, and no retry for a permanent HTTP 4xx (a 429 and a rate-limit 403
  excepted) or the exhausted primary rate limit. The supersession gate starts no
  retry past its own time budget.
  A comment that carries the disposition prefix but a marker
  the gate cannot parse blocks only while it names the current head (or a head
  the gate cannot read) and the same writer has posted no later well-formed
  record for that lane and span. Otherwise the gate prints it under `notices`
  and does not block, so posting a corrected disposition clears it without
  deleting anything; its `target=` and `span=` still go through the claim
  checks, because the ledger still reads it. A record that claims several findings
  blocks whatever head it names, because a writer stamps the prior head before
  pushing; it moves to `notices` once the same writer has posted a later well-formed
  one-finding record for the same lane and each span it claims, with at least as many
  such records as it has finding-title bullets, since findings can share a span. A spanless record
  with several finding-title bullets names no finding a later record could answer,
  so it blocks until edited. One consequence to know: readiness has **no
  `issue_comment` trigger**, so correcting the offending comment fires nothing by
  itself. `pr-readiness-sweep.yml` mode 5 covers that — it treats a disposition
  record whose `updated_at` is newer than the verdict as evidence the verdict is
  stale, and re-fires the recompute within about two sweep runs (6-12 minutes). Deleting the record with
  no replacement leaves nothing observable and waits for a push or a manual
  dispatch. The comparison is not race-free and is not claimed to be: the gate
  reads the comments early in the readiness job while the status is published at
  the end, so a record created in between is missed by that run and also looks
  older than the verdict to the sweep. What bounds that residual is the harm
  model, not the detection -- a violating record's only power is letting the
  adjudication ledger downgrade a REPEATED finding on a later review round, and a
  later review round takes a push, which recomputes readiness and catches the
  violation.
- **A whole-design lane that published no verdict is neither passed nor failed.**
  Design, UX and First Principles decide their conclusion from their own output
  file, so a lane that computed a verdict and then failed to write its PR comment
  still completes `success` — the publish-failure arms of the shared comment
  upsert emit an `::error::` and return 0. Counting that as reviewed is what let
  the required status read green while `pr_status.py` read BLOCKED off the same
  slot. The same `--disposition-gate` call reports which of those lanes owe the
  head a verdict they never published, from `evaluate_reviewer_markers` — so the
  freshness, enrolment and human-override rules have one definition and the two
  gates cannot disagree. The question is asked of a slot that EXISTS and is
  stale, not of the whole lane set: a lane with no slot has two causes that read
  identically from the comments -- it published nothing because it deliberately
  had nothing to say, and its create-path publish was lost -- and only the lane
  itself can tell them apart, by leaving a notice naming the head. Every
  whole-design skip arm (Dependabot, UI scope, no added surface, no contract, in
  both the same-repo and fork lanes) leaves that notice whenever it runs,
  creating the slot when it is empty and re-confirming the head before it
  overwrites an occupant. The reader still asks only of a slot that exists: a
  lane with no slot at all is not yet reported, and closing that half is a
  `pr_status.py` change. Two answers still exempt a lane whose slot is there: a
  writer's override record for this head (that path does not re-run the model, so
  no stamp can exist), and a slot holding the lanes' own stampless "skipped"
  notice FOR THIS HEAD (a re-run reproduces it rather than filling it; a notice
  naming an earlier head is not an answer for this one). Readiness lists an owing
  lane as a named **pending** that re-running that lane clears, never a red: a
  `failed` there would publish a BLOCK verdict no reviewer reached (#13363).
- **It also reports a verdict this head's own re-sample replaced.** A review
  lane's marker comment is ONE slot keyed on the lane, never on the head, so a
  second sample at one head overwrites the first and the board keeps only the
  survivor. Every body the slot ever held survives in GraphQL
  `userContentEdits`, so readiness runs `pr_status.py --supersession-gate` and
  folds each lane where a replaced sample BLOCKED this head, while the body now
  presented does not, into its blocking list. A sample blocks in either spelling
  the lanes use: `[BLOCK-MERGE] <head>`, which GPT and Opus write, or a
  `<Lane>-Verdict: BLOCK` line from Design, UX or First Principles, which never
  write that marker at all. The history read is a cheap question first — how
  many bodies has this slot held — and pays for the bodies themselves only when
  that count exceeds one, because a slot holding one body has nothing that could
  have been superseded. An unreadable count is not zero.
- **A body the history lost reads as a block, never as clean.** GitHub
  documents two ways a body leaves a comment's edit history, and both stay
  visible in it: a revision the author or a writer deleted keeps its entry and
  time but loses its body (`deletedAt` set or `diff` null), and once a history
  holds 100 entries the edits between the original and the newest 99 may have
  been removed. The reader counts each loss as a block for the head under review,
  dated at its own entry (the cap's gap at the oldest entry kept after the
  original), so `/ai-review override <lane> <head>` clears it like any replaced
  block. A loss is excused only when a later body is this lane's verdict for
  another head (stamped for that head and not for this one), because it then
  predates this head. Two residuals are accepted external dependencies: an
  earlier head's verdict that lands after this head's (the PR's head returned to
  that sha, or a run landed late), where a lost block sits behind it and reads
  clean, and any loss GitHub does not document. The readiness failure text still
  says "replaced sample" for both causes; the gate's logged per-lane JSON tells
  them apart, with `cause: lost-body` on the lane and `lost: true` on the sample.
- **A sanctioned clear is read where a model cannot write, and only on the one
  lane that has one.** Adjudication clears a GPT block by rewriting
  `[BLOCK-MERGE] <head>` to `[BLOCK-MERGE-DOWNGRADED] <head>`; `/ai-review
  override` instead replaces the slot with an unstamped `human override accepted`
  note (next bullet). The rewrite necessarily leaves a superseded blocking body behind — so that clear
  must be recognised or the gate reds a legitimate one forever. It is NOT
  recognised by grepping the marker: on the non-blocking path the presented body
  embeds the model's own output file verbatim, so review prose over a diff
  containing that string would forge a clearance, the same reason
  `codex-review.yml` refuses to grep its own refusal marker. It is read from the
  workflow-authored `(all downgraded on adjudication)` heading, which is printed
  from the parsed decision ABOVE the first `<details>` while the model's output
  sits inside one, head-scoped to that same region. That shape holds only for
  `codex-review.yml` and `fork-gpt-review.yml`, so the exemption is restricted
  to the GPT lane by name and `test_prepare_pr_supersession.py` asserts from
  source both that no other workflow prints the heading and that only those two
  wrap their prose — a lane gaining the path, or GPT losing its wrapper, reddens
  there instead of quietly widening the exemption.
- **The clearance path differs by lane family, and the gate's failure text says
  which.** On the GPT lane, clear the verdict the sanctioned way and the gate
  reads it as cleared. The whole-design lanes have no downgrade artifact at all,
  so a superseded BLOCK there cannot be stamped away. Their same-head exit, and
  every lane's, is `/ai-review override <lane> <head>`. The lane's override arm,
  same-repo and Stage-2 fork alike, replaces the slot with an unstamped note, which
  ends the reading. The gate also reads the record itself, so a block the note has
  not replaced (the note's write failed, or a re-run could not read the record and
  re-sampled instead) is still adjudicated. A block counts
  as adjudicated when an accepted override for that lane (or `all`) names this
  head EXACTLY, its marker comment was written by a trusted marker author
  (`github-actions[bot]` by default, with the marker as its leading bytes), and
  the record was posted strictly after the block was published. A block
  published in or after the second of the newest record stays named. The record's
  time is when the handler posted it, which can trail the command by the
  handler's queueing time, so a block landing inside that window is a stated
  residual. A marker for another
  head or lane, from an untrusted author, or quoted inside any other comment
  clears nothing. A new head is the other exit, and it discards every other
  lane's verdict for this head. An override posted after the last readiness
  evaluation is read at the next one; to recompute now, run
  `gh workflow run pr-readiness.yml --ref main -f pr=<n> -f sha=<full head sha>`.
  An ordinary same-head
  re-sample that did not drop a block is reported for information and does NOT
  gate. A reading the gate could not establish is `pending`, never red, for the
  same reason the disposition gate's is — an unreadable comment history is not
  "no verdict was superseded" — and the step is skipped when the PR author
  (`steps.context.outputs.author`) is `dependabot[bot]`, because on such a pull request no
  lane ever publishes and `pending` would strand the status for the life of the
  head with nothing able to clear it. The local `pr_status.py` fails closed on a
  dropped block and on an unreadable reading, because that exit code is what
  arms `gh pr merge --auto`; an empty lane population is a separate cause and
  does not, since the marker evaluation beside it already reports it. On the
  required status every reading the gate could not establish is stamped
  `[read-failed]` except one: a head no lane has commented on yet (`cause: no-lanes`)
  stays pending without the token, so the sweep re-fires it when a lane completes,
  not every `STALE_MINUTES` (#37840).
- **Unapproved fork runs remain blocking but are attributed separately.** GitHub
  reports a fork workflow held behind *Approve and run* as `action_required`
  even though it has not executed. Readiness keeps the failure status and
  `readiness: action required` label, but lists those lanes under **Awaiting
  maintainer approval** instead of **Blocking**. It does not call them pending:
  only a maintainer can clear the condition, while pending statuses are eligible
  for automatic self-healing.

Two subtleties:

- **It refreshes when a lane STARTS re-running; a lane's completion reaches it through
  the sweep.** Readiness subscribes to `workflow_run: in_progress` only -- not `completed`,
  not `requested`. A `workflow_run` dispatch is spent the moment GitHub delivers the event,
  before the job runs a step, and every subscribed type fires once per monitored workflow
  per revision plus once per re-run attempt. With `completed` listed that was 24 runs per
  head update by construction and 30 measured, 3006 an hour against ~100 head updates,
  ≥60% of every workflow run this repository created, for a job whose full evaluation
  takes 9-16 seconds. The `pr+sha` concurrency group collapses the burst for execution,
  but a collapsed run has already consumed its dispatch, so the group does not bound that
  cost -- and neither does anything a step does. The only lever on dispatch is which
  events are subscribed.

  So completions are delivered by `pr-readiness-sweep.yml`. GitHub starts its 5-minute
  schedule (the shortest it offers) only about every 11 minutes, so each run that succeeds
  and reads at least one pull request dispatches the next one, which waits in the sweep's
  concurrency group; the cadence is the run time (about 6 minutes), and the schedule is
  the backstop when a run fails or reads nothing. A run the sweep dispatched this way is
  unattended, so Scheduled Failure Watch files its failures as it does a scheduled run's.
  It scans every open pull request over GraphQL, a pool separate from the REST budget
  the lanes share: 12 pull requests a page, and the rollup pages
  past a commit's first 100 contexts ten commits a request, about 130 requests for 750
  open pull requests. It dispatches a recompute for exactly the heads on which a
  monitored check completed after the current verdict was published: 37 heads in a
  measured 15-minute window, against 282 completion events. A pending is examined once
  it is at least the publish
  lag old (180 s), and a check counts as evidence when it completed after the verdict's
  publication minus that same lag; binding the two to one value is what makes a rescue
  self-terminating on the next tick whatever the cadence (`test_pr_readiness_sweep.py`
  pins the pairing and the reasoning). The cost is latency in the safe direction only: a
  verdict goes green up to two sweep runs plus the lag later than the event made it, never
  earlier.

  The scan walks the open pull requests newest-CREATED first and writes each row as its
  page is read; the sweep reads the rows as they come. Ordered by `updatedAt`, a pull
  request updated during the walk jumped ahead of the cursor and was not read in that
  scan (1-2 a scan, measured 2026-12-23); the creation time never moves, so every pull
  request open when the walk starts is read once. A stale row is re-fired as it is read,
  instead of after the whole walk, when the cap below cannot bind: the REST pool has
  room for the whole `MAX_DISPATCH` above the reserve, read before the walk, and fewer
  than `EARLY_DISPATCH` (40) rows went early. Every other stale row waits for the
  oldest-first second pass, which still owns the cap and the reserve and counts the early
  re-fires against `MAX_DISPATCH`. `EARLY_DISPATCH: "0"` turns early re-fires off.
  `test_pr_readiness_sweep_early.py` pins it.

  Two limits keep the sweep's dispatches from draining that REST budget (#34120). A
  pending or failure re-fire waits while another check-run of a monitored lane is still
  queued or in progress on the head, because the next completion re-opens it; the last
  completion re-fires once, and a check-run still running `STALE_MINUTES` past the
  newest completion stops holding it. A check-run of a workflow readiness does not
  monitor (`macOS Tests (on demand)`) never holds it: the scan counts a running
  check-run only when its workflow is in `pr-readiness.yml`'s `workflow_run` list
  (`MONITORED_WORKFLOWS`, pinned by `test_readiness_sweep_scan.py`) or it has no
  workflow run (another app's check). The green arm is never held, since a stale green permits
  a merge. Before dispatching, the sweep reads `/rate_limit` (free) and dispatches only
  as many recomputes as fit above a reserve of `RATE_RESERVE_PERCENT` of the pool's limit
  at `DISPATCH_COST` each; the rest wait for the next tick, oldest first. A stale-green
  rescue is never deferred by the reserve. `test_pr_readiness_sweep_debounce.py` pins both.

  The sweep's own first pass stays off that budget too. Two of its decisions need a
  fact per pull request that is not a check-run: which kind of pending a status is (its
  description), and whether a disposition record changed after a terminal verdict (the
  issue comments). The scan carries both on the query it already makes:
  `StatusContext.description`, and the pull request's most recently updated issue
  comment (`comments(first: 1, orderBy: {field: UPDATED_AT, direction: DESC})`). The
  sweep classifies a pending from the row's description, and looks for a record only
  when the newest issue comment is newer than the verdict. For exactly those pull
  requests the scan reads the most recently updated issue comments, 20 pull requests a
  request, holding their rows until a batch of 20 is full or the walk ends, and answers with the newest disposition record changed after
  the verdict, so the REST comment read runs only for a row without that answer
  (`dispositions_read` not true). A disposition record is
  an issue comment and an edit moves its `updatedAt` as creation does, so a record
  created or edited after the verdict always opens that gate; a label, a review or a
  push, which also move the pull request's `updatedAt`, do not. The scan is read
  minutes before the loop that uses it, so a record posted after the scan read that
  pull request is seen on the next tick, in either direction: a green that such a
  record contradicts can stand one tick longer. The REST read has the same race for a
  record posted just after it, and what bounds both is the disposition rule's harm
  model: a violating record acts only on a later review round, which takes a push, and a
  push recomputes readiness.
  Only an answer skips a
  read: a row whose description key is absent, whose `comments_read` is not true, or
  whose comment time does not parse gets the REST read. A page the query cannot get with
  the two fields is asked once without them (`PR_PAGE_QUERY_PLAIN`), and the rest of
  that sweep then scans without them and reads over REST. The job counts its `gh` calls
  and ends with a `rest-calls:` line, like `pr-readiness.yml`.
  `test_pr_readiness_sweep_scan_reads.py` runs the sweep with the scan's answers, with
  all but the disposition answer, and with none of them, over the same states, and pins
  that the dispatches are identical and that a record newer than the verdict always
  re-fires.

  One pending is re-fired without check evidence: a re-check hold (`readiness check(s)
  changed since evaluation; re-checking <lane>`, from the hold step followed by
  `; N check(s) still running`) on a head whose check-runs the scan
  counts have all completed, once it is `STALE_MINUTES` old. The hold counts on its lane's
  completion arriving as evidence, and it can miss it: the hold step may run minutes after its
  `in_progress` event, after the lane's check-runs finished but before its workflow run
  did, so every completion on the head predates the hold's floor and nothing later
  lands. PR #21258 sat on `re-checking Sensitive Change Review` for 16 days that way,
  every check complete. The recompute replaces the hold's description, so the retry
  fires once; a recompute that writes a hold again (its lane's workflow run is still
  open with no check-run left running) is retried once per `STALE_MINUTES` for as long
  as that run stays open. A partial rollup read, or any check-run the scan counts
  still running, leaves the hold to the evidence
  path. `test_pr_readiness_sweep_recheck_hold.py` pins the rule and the prefix.

  `in_progress` stays because it is the one signal completions cannot carry: a monitored
  workflow going BACK to running. A re-run reuses the same run and increments its attempt,
  so `requested` never fires for it and the runs page shows the pre-re-run conclusion
  until the attempt finishes. Without it, a re-run of an already-green lane would leave
  readiness publishing the pre-re-run `success` for the whole re-run -- and since that
  status is the branch-protection handle for the entire fan-out, armed auto-merge could
  merge a revision whose lane is failing at that moment. A sweep cannot close that: its
  evidence is completed checks, and a running lane has none yet. `requested` is the type
  that carries nothing: it fires at run CREATION, when no lane can have a verdict yet and
  readiness has already published `checking` from the `pull_request_target` path.

  That justification is about a RE-RUN, and only about a re-run, so the subscription now
  only acts on one. A `workflow_run` dispatch whose `run_attempt` is 1 is the case the
  paragraph above calls "the type that carries nothing": `pull_request_target:
  synchronize` has already published `checking` for that head. Measured over a day, 7.29%
  of monitored-lane runs carried `run_attempt > 1`, and the other ~93% were paying for a
  hold nothing needed -- the single largest line item in this repository's run creation.
  The predicate that drops them has to be written TWICE, in the job's `if:` and as a
  fourth segment of the `workflow_run` concurrency key, because workflow-level
  `concurrency` is evaluated at run creation and can read only `github`, `inputs` and
  `vars`: not `env`, and not a job output. Gating the `if:` alone would let a dropped
  dispatch cancel a real in-flight hold (one group per head, `cancel-in-progress: true`)
  and then skip, which is the stale-green window the subscription exists to close; moving
  the predicate to `cancel-in-progress` instead would leave each superseded run PENDING in
  the group rather than gone. Splitting the key into `hold` and `noop` groups keeps one
  pending no-op per head, and it completes without allocating a runner.

  **What the key's fourth segment copies is the job gate's WHOLE admission condition, not
  the attempt clause.** `hold` has to mean "this run will publish", so the segment carries
  every branch of the `if:` below its leading non-`workflow_run` clause -- which the key
  omits only because the `format()` branch that clause would guard is unreachable for
  another event. Copying the attempt clause alone looks equivalent and is a defect: the
  gate admits `dynamic` runs and Sensitive Change Review (approval) `pull_request_review`
  runs on a FIRST attempt, so an attempt-only segment labels those `noop` and parks an
  admitted hold in a cancelling group alongside the dispatches being gated. The next one
  cancels it and then skips, publishing nothing, and the previous verdict -- possibly a
  success -- stands until the sweep recomputes. Drift in either direction reopens the window, so
  `test_ai_review_workflows.py` compares the two expressions literally AND checks they
  agree on every row of the admission table.

  `Issue Gate`, `Security Scope Review` and `PR Policy` are exempt from that predicate on
  a first attempt. They are the only monitored lanes whose `pull_request` trigger carries
  `labeled`/`unlabeled`, which readiness' own `pull_request_target` trigger does not
  subscribe to, so for those three a first attempt can be the only hold a running
  blocking lane gets: removing the `no-screenshots` label from a passed PR, for one.
  Every other lane's first-attempt start is either excluded already by the job
  gate's event clauses (`merge_group`, `push`, `schedule`, `workflow_dispatch`) or an
  activity type `pull_request_target` hears. That enumeration is a test too, not a comment:
  adding `labeled` to a fourth lane fails `test_ai_review_workflows.py` rather than
  silently losing that lane's first hold.
- **A lane that is itself `workflow_run`-triggered cannot be monitored.** GitHub runs such
  a workflow from the default branch, so the `workflow_run` payload its completion hands
  readiness names the default branch as `head_branch` and the default branch's tip as
  `head_sha` — never the pull request's head. `Resolve current pull request revision` then
  asks which open pull request has `<this repo>:<default branch>` as its head, an answer
  that is empty by construction, and the run exits `SKIP` having published nothing and
  spent one request from the shared hourly REST pool. The seven stage-2 fork reviewers
  (`Fork * Review`, `Fork Internal Content Scan`) all key on Fast Gate this way, so
  their completion cannot refresh a fork verdict. Listed, every run of those lanes would
  carry the default branch, and because their dispatches would all key on ONE concurrency
  group (the default branch's tip) rather than per head update, they would accumulate
  across every open pull request at once into no-op readiness runs that spend the shared
  installation pool. A fork verdict is refreshed instead the way every verdict is:
  `pr-readiness-sweep.yml` re-fires by PR number when a check on its head completes.
  Two fences hold the rule
  — the trigger allowlist and the job gate's event check — and
  `test_ai_review_workflows.py` pins both.
- **A run triggered by an `in_progress` event holds the verdict and stops.** That event
  MEANS a monitored lane is running, so nothing the status says is known to be true. The
  run makes one read -- of the workflow run the event names, never of the commit status --
  to ask whether that is STILL true, because queue delay can execute a hold long after its
  event. A lane that has since completed gets no hold: its completion is the sweep's
  evidence, and a hold written now would stamp the status newer than that completion and
  push it below the evidence floor with no later event left to lift it. A lane still
  running gets `pending`, written unconditionally, and the run does nothing else -- five
  requests in all, no evaluation. Two of them count the head's running check-runs
  (`in_progress` and `queued`, one attempt each, 15 s cap), and the hold's text ends
  `; N check(s) still running`, because it replaces a verdict that may have listed every
  pending check and stands until the sweep's next recompute. A count it cannot read, or
  a count of 0, leaves the number out. Reading the STATUS first would reopen the stale-success
  window the publish step's POST comment records three guards failing to close; a pending
  over a pending only moves the stamp, and a pending over a failure blocks the merge just
  the same. An unreadable run holds anyway, stamped `[read-failed]`, so the sweep's
  age-based retry recomputes it regardless of evidence. The lane's completion then reaches
  the sweep as evidence newer than the hold, and the recompute it dispatches publishes the
  real verdict with the labels to match. `test_pr_readiness_publish.py` runs the hold step
  against the publish harness and pins all three arms.

  A `success` is re-checked before it is published, on every head: the publish step reads
  the runs page once more and downgrades to `pending` if a monitored lane has started since
  (to `failure` if one has turned red), Sensitive Change Review re-read from its
  `pull_request_target` run, so a run in an isolated `pull_request_target` or
  `workflow_dispatch` group cannot land a stale success over a re-run -- and this is the
  write a re-run's hold cannot defend against on its own, since the hold lands in seconds
  and the delayed publish lands after it. A fork head's runs list the fork as
  `head_repository`, so the same filter answers for a fork's CI, Fast Gate, Build, Code
  Review and content-scan re-runs. The seven Stage-2 fork review lanes run from the default
  branch and never appear there; on a fork success they are read once more from the head
  SHA's check-runs, bound as the verdict step binds them -- to this pull request AND to Fast
  Gate's newest run + attempt, since a Fast Gate re-run leaves the previous attempt's seven
  green rows on the SHA until the re-run's lanes post theirs -- and a lane with no current
  row or a row still running holds the publish, while a row completed red (each fork lane
  fails its check ONLY on a real BLOCK) publishes red. Both arms collapse a lane's runs the
  way the verdict step does, a cancelled max-id run yielding to a later-started sibling, so
  the re-check never reds a lane the evaluation scored green. A red `PR Policy` run is not
  red there by its conclusion: the re-check asks its Screenshot Evidence report step through
  the verdict step's own helper, so a run red for another policy alone still publishes
  success. CodeQL is read on same-repo heads only -- it
  is a `dynamic` run, invisible to the lane re-check above, and its
  security verdict is a separate exact-SHA check-run a re-scan re-opens; a fork head cannot
  run it. The fork re-check matches a row by its check-run **name** as well as its
  `external_id`, so renaming a fork lane holds every head reviewed under the old name at
  "(not started)" until a push re-runs its lanes.

  Each run ends with a `pr-readiness: core rate limit -- N/M remaining` log line
  (`GET /rate_limit` is free) so the pool's draw can be measured rather than estimated.

  **Reads can use a pool of their own.** When the repository secret
  `PR_READINESS_READ_TOKEN` is set, this workflow and `pr-readiness-sweep.yml`
  make their reads with that token instead of `GITHUB_TOKEN`, so lane traffic
  on the shared pool cannot starve the verdict. The first step after the retry
  helper, `Select the token pool for reads` (identical in both workflows), asks
  that token for `/rate_limit` and logs
  `readiness reads: token pool -- readiness (PR_READINESS_READ_TOKEN), N/M remaining`.
  With the secret unset it logs `token pool -- shared (GITHUB_TOKEN)`, and
  nothing else changes. A token that is refused (expired, revoked) or has fewer
  than `READ_POOL_FLOOR` (50) requests left raises a `::warning::` and the run
  reads with `GITHUB_TOKEN`, so a bad secret degrades to the shared pool and
  never stops the required check. Only counts are logged, never the token, and
  the secret reaches a step only through its `env`. In `pr-readiness.yml` every
  `gh_retry` call (all of them reads) takes the selected pool, and the run's
  last step adds a
  `pr-readiness: readiness pool rate limit -- N/M remaining` line. In the sweep
  the scan, the comment and status reads and the active-dispatch listing take
  it. Three things stay on `GITHUB_TOKEN` on purpose:

  - **Every write** (the status, labels, the sweep's dispatch and republish). A
    write made with any other token starts workflow runs of its own: a label
    change would re-run every workflow that listens for `labeled`.
  - **Every collaborator-permission read**: the one behind "changes requested"
    and the ones the disposition and supersession evaluators (`pr_status.py`)
    make for each record's author, so both evaluator steps run on
    `GITHUB_TOKEN` whole. The answer depends on what the asking token may see.
    A token refused that read makes a reviewer read as "not a collaborator" and
    a disposition author as a non-writer, which drops the block or the record
    and can publish a green the PR has not earned.
  - **The sweep's reserve.** It still reads the shared pool, with the same
    `RATE_RESERVE_PERCENT` and `DISPATCH_COST`: the dispatch and the recompute's
    writes draw on that pool.

  The token must be able to read this public repository's pull requests,
  reviews, issue comments, labels, commit statuses, check runs, workflow runs
  and file contents, over REST and GraphQL. It needs no write access and no
  access to collaborator permissions, because no read that depends on them is
  made with it. A fine-grained personal access token has a 5,000-request hourly
  pool of its owner's, which the selection falls back from when it runs low.
  `test/test_readiness_read_token.py` pins the selection, the fallback, that no
  write goes through the read token, and that the step is identical in both
  workflows.
  Screening events before the evaluation was measured and then withdrawn: settling an
  event skips the publish, and the publish is the only write that corrects an isolated,
  never-cancelled publisher's stale success, so every screened shape moved that write
  earlier and widened the window in which such a success is the last write on the sole
  required status. Commit statuses are last-write-wins with no conditional write, so no
  read closes it. That is why the remaining reduction was taken at DISPATCH -- dropping
  the `completed` subscription -- which carries no such exposure: it moves no write
  earlier, it only delivers the final one a few minutes later.
- **A `pull_request_target` run gets its own isolated concurrency group.** Those are
  the only readiness runs that surface as a CheckRun in the PR's rollup, and GitHub
  marks any superseded run "cancelled" whichever way `cancel-in-progress` is set, so
  sharing a cancelling group would show a spurious cancelled check on the PR even
  though the authoritative commit status is fine. Un-collapsed runs on superseded
  revisions simply no-op green, because the evaluate and publish steps are idempotent
  and stale-SHA guarded. The `workflow_run` and `workflow_dispatch` runs do not appear
  in the rollup, so they keep the cheap per-`(pr, sha)` burst collapse.
- **The pending sentinel is conditional.** A `pull_request_target` open/synchronize
  run is meant to surface a transient "checking" signal, but it can be
  runner-queue-delayed past the `workflow_run` runs that already published the
  terminal verdict for the same SHA. Adding the sentinel unconditionally would then
  clobber a decided verdict back to `checking` with no further event left to
  recompute it on an unchanged commit, freezing the status at pending indefinitely.
  So it is added only when the live evaluation still found something genuinely
  incomplete.
- **An edit waits for the lanes it restarts.** An edit (title, body or base) starts a
  new run of every monitored workflow-run lane that triggers on `edited`
  (`edited_lanes`, which a test pins to those triggers), and the `edited` readiness
  run can read the runs page before GitHub has created those runs. On that run, such
  a lane whose newest run was created before the event's `pull_request.updated_at`
  reads `(edit re-run not started)` and the verdict stays pending; the new run's own
  events and the sweep publish the real verdict. A runner-delayed `edited` run finds
  the new run, created at or after the edit, so it keeps the verdict it reached, the
  property the conditional sentinel above protects. One residual, in the safe
  direction: GitHub starts no `pull_request` run while the PR has a merge conflict,
  so an edit then leaves the verdict pending until the push that resolves the
  conflict or a re-run of that lane.
- **A lane that cannot start on this head says so, and still waits** (#5957). A lane
  added to the monitored list after a head was pushed has no run on that head, and
  only a new pull request event starts one: a `pull_request` run takes its workflow
  from that event's merge commit. Passing it would let `passed` stand in for a review
  that never ran, so it stays `pending`. But when another lane's run on the head has
  completed, the events so far have fanned out without it, so it reads
  `(not started on this head; push or reopen)` instead of `(not started)` and the step
  summary names the way out: push a commit, or close and reopen the PR. The signal
  comes from the runs read already made, and is not used on a `pull_request_target`
  open, synchronize, reopen or edit, the events that start lanes.
- **It reads each collection once, not once per lane.** All monitored workflow runs
  come from one paginated `actions/runs?event=pull_request&head_sha=` read (one run
  per `pull_request` workflow per head), selected per lane by
  `.path`; on a fork, all seven check-run lanes come from one paginated read of the
  head's check-runs, bound per lane by `external_id`. Per-lane reads were ~11
  requests per evaluation at ~250 evaluations an hour under load -- the largest
  single draw on the hourly REST pool every workflow here shares through
  `GITHUB_TOKEN` (15,000 requests an hour, the Enterprise Cloud ceiling). When that
  pool runs dry every AI lane fails closed and this job logs `API rate limit exceeded
  for installation`. The one cost of the
  consolidated read is that a renamed monitored workflow file reads as a lane
  that never starts instead of a loud 404; `test_pr_readiness_evaluate.py` pins every
  monitored file to `.github/workflows/`, so the rename fails its own PR instead.
  The PR lookup for a `workflow_run` event is scoped the same way: the event
  carries the head repository and branch, so `pulls?state=open&head=<owner>:<branch>`
  answers in one request; the walk over every open PR (seven pages at 600 open PRs)
  remains only for an event that carries neither field. Every `fork-*` workflow that
  resolves its PR from a `workflow_run` head walks every open PR instead. The filter
  matches the head label, but each workflow's own match decides on head SHA,
  repository and branch, so a filtered page can leave out a second open PR on the
  same head whose label names another owner, and the step would then end on one PR
  where the walk refuses both or names another first. A page read after the open set
  changed can repeat a row, so the walks that refuse two matches count each PR number
  once. A failed query ends the step.
  The fork review lanes print the `rest-calls:` count as the same-repo lanes do (a
  `--paginate` read counts once however many pages it took);
  `test_fork_pr_resolver_head_filter.py` runs every such resolver against a `gh` that
  honours the filter and one that ignores it, requires the same ending, and requires
  that the step asks for every open PR and nothing narrower. The default branch comes from
  the event payload, and `pr_status.py --disposition-gate` reads the PR's comment pages
  once for both the disposition records and the reviewer markers (it walked them twice),
  and `pr_findings.py` uses the same shared read.
- **An empty runs listing is not "no runs".** The `actions/runs?head_sha=` listing is
  a filtered search and has answered `total_count: 0` for a head whose own
  check-runs named its runs. `gh_head_runs` (in the shared `gh-retry.sh` helper)
  reads an empty answer through the head's check-runs (every row, `filter=all`),
  fetches each run their Actions job links name, and keeps it only when it ran for
  that event on that exact head. A named run that cannot be fetched makes the
  evaluation `could not be evaluated`, never `(not started)`. A caller that holds
  pages of the head's runs for other events hands them over, and a run on any of
  them is not fetched: it ran for another event, so it cannot be in the answer. The
  lookup for a default-setup CodeQL (`dynamic`) run, empty wherever default setup
  is off, is handed the `pull_request` and `pull_request_target` pages, which leaves
  the check-runs read and the runs on neither page. The evaluation and the
  publish step's success re-check read runs through it, and
  `ai-review-human-override.yml`, `republish_withheld_verdict.py`,
  `pr-size-override.yml` (the PR Policy run it re-runs after an approval),
  `sensitive-change-review-comment.yml` (the Sensitive Change Review run it re-runs),
  `merge-queue-readiness.yml` (each tick's `merge_group` listing),
  `scripts/release_promotion.py resolve` (the same-commit prerelease `release.yml`
  run a stable promotion reuses), `await-fast-gate.sh` (from the appear budget on)
  and `issue-gate-retrigger.yml` apply the same rule to their run lookups.
- **A transport error during evaluation is non-terminal.** Every read-only `gh`
  call goes through a bounded retry helper (3 attempts with backoff, 120s cap per
  attempt); a non-429 HTTP 4xx is treated as permanent misconfiguration and fails
  the job loudly instead of retrying. A secondary rate limit (`HTTP 403 ... secondary
  rate limit`) is retried like a 429; the **primary** limit (`API rate limit exceeded
  for installation`) is not -- it refills at the top of the hour, not within the
  backoff, so a retry only adds to the volume that emptied the shared pool. It takes
  the same non-terminal branch below after a single attempt. If an **evaluation**
  read still fails after the retries, the evaluate step publishes an explicit
  non-terminal "could not be evaluated" verdict (`pending` under
  `readiness: checking`) instead of exiting
  non-zero — so a transient network/TLS blip during evaluation never leaves a red
  check-run or skips the publish step (issue #2753: the same commit evaluated
  green then red 39 seconds apart). Exhausted retries in the other steps (context
  resolution, closed-PR label cleanup, the publish step's own reads) still fail
  the job — only the evaluation loop has the non-terminal branch. This does not
  weaken the gate: `pending` blocks merge exactly like `failure`, and only a
  transport error with no already-observed blocker takes that branch (a genuine
  failure recorded by an earlier lane dominates and the verdict stays the
  terminal red `action required`, with a summary note that the evaluation was
  truncated). Recovery is automatic — the self-heal sweep re-fires stale pending
  statuses, and a new head recomputes sooner. A truncated
  run defers (publishes nothing) only when the revision already carries a
  **blocking** verdict — the merge is already held and pending would only discard
  the red's diagnostics. Every other prior state publishes pending: an existing
  *success* is re-pended (a rerun means validation state is unknown again, and a
  stale green left mergeable is the unsafe direction — pending can only ever
  block, never allow), and an unreadable verdict state gets the same fail-safe
  treatment. The status
  POST itself is never retried: commit statuses are last-write-wins with no
  conditional write, so any retry races a concurrent run's newer verdict — a
  failed POST fails the step loud and a re-run republishes. The label writes
  keep only the narrow 404/already-exists race tolerance they already have.
- **Nothing keys off `workflow_run.pull_requests`.** That array is empty whenever the
  head repository is a fork, the same GitHub behaviour the `fork-*` workflows already
  work around. The job gate admits every `pull_request` and `dynamic` run and lets the
  head SHA resolve to a PR through `pulls?state=open&head=<owner>:<branch>` matched on
  `head.sha` (not `repos/:repo/commits/:sha/pulls`, which lists only PRs whose head
  commit is reachable in this repository -- empty for every open fork PR), and a
  monitored run is bound back to the PR by `(head_repository.full_name, head_branch)`
  on top of the `head_sha=` query — a pair that is populated on a fork run, and
  unique because only one open PR can exist per source repository + branch. Keying
  either place on the PR number froze a fork PR at pending forever: the gate skipped
  every re-evaluation, so
  the verdict was whatever the `pull_request_target` run saw *before* the monitored
  workflows existed, and the lookup independently reported already-green workflows as
  `(not started)`.

## Fork PRs

A fork PR gets no repository OIDC credentials or secrets, and this repository's
managed CodeQL workflow is not scheduled for fork heads. Two consequences.

**A fork PR can still reach `readiness: passed`.** The `fork-*` pipeline below runs
the AI reviews from the trusted base branch and posts them as check-runs under the
same names the same-repo lanes use, so `pr-readiness.yml` evaluates a fork from
those check-runs and a fully green fork is fully validated. That read is **bound to
the lane's `external_id`**, which carries the PR number plus the triggering run id
and attempt (`<lane>-pr-<PR>-<run>-<attempt>`), not the check-run name alone: two
open PRs can share a head SHA and each posts a check-run under this same name, and a
rerun on an unchanged head leaves the previous attempt's row in place, so a
name-only read could let a sibling PR's clean verdict — or a stale previous-attempt
row — answer for this PR. Readiness derives the expected id from the newest run of
the triggering workflow (`Fast Gate`); when no matching row exists yet the lane
reads as pending, which holds the merge rather than borrowing an answer. The read
passes `filter=all`: the endpoint's default can omit an older completed row of a
name (measured in #10116), so a sibling PR's newer verdict on the shared SHA can
hide this PR's own row and hold the lane pending. A
human-override rerun (`gh api .../runs/<id>/rerun`) re-executes a lane's run
directly without Fast Gate re-running, so the trigger-bound id stays identical
between the stale failed attempt and the fresh rerun -- readiness resolves that by
collapsing every check-run sharing an id to the newest by check-run id (distinct per
POST, monotonically increasing), so the fresh rerun always wins. `pr-readiness.yml`
does NOT see that rerun's own `workflow_run: in_progress` event: a `Fork <lane>` run
is `workflow_run`-triggered, so it is barred from the trigger allowlist and its
payload could not resolve a pull request anyway. The evaluation therefore reads
check-runs at whatever state the triggering lane's event found them in, and a rerun
whose fresh "Open check-run" row lands after that read still shows its OLD completed
verdict until the next evaluation. Before any `success` the publish step re-reads
those rows, so a stale success also needs the row to land after that second read. At
the latest the stale verdict lasts until the rerun's own completion: that is check
evidence newer than the verdict, so `pr-readiness-sweep.yml` re-fires the recompute
within about two sweep runs (6-12 minutes), mode 2 for a stale failure and mode 4 for a stale
success the rerun turns red. That window is the accepted bound on this race.
CodeQL is
the single ineligible lane, reported as a non-blocking "Not eligible" note rather
than a blocker. Readiness therefore says the same thing on a fork as anywhere else: the
eligible automated validation passed for this revision. Human approval and branch
protection remain separate gates.

**A fork PR into a non-default base is held for a maintainer.** On a stacked base
`Fast Gate` never runs, so no `fork-*` lane starts. On a release branch `Fast Gate`
does run, but the `fork-*` lanes were only vetted on PRs to `main`, so the hold
stays there too. Readiness lists each lane that never ran as skipped and publishes the
terminal `failure` `fork PR into a non-default base needs maintainer review`, which
the self-heal sweep does not re-fire on age. Nothing in the product clears the
hold; a maintainer reviews the PR and decides the merge.

**The `fork-*` pipeline gives fork PRs AI review anyway, in two stages.**
`fork-opus-review.yml`, `fork-gpt-review.yml`, `fork-design-review.yml`,
`fork-ux-review.yml`, `fork-first-principles-review.yml` and
`fork-security-scope-review.yml` each trigger on the
**completion of `Fast Gate`** (stage 1) and run privileged from the default branch
(stage 2), gated on
`workflow_run.head_repository.full_name != github.repository`. Each posts a check-run
named exactly like its same-repo twin (`Opus 5.5 Review`, `GPT 6.2 Review`,
`Design Review`, `UX Review`, `First Principles Review`, `Security Scope Review`),
so branch protection is
satisfied on either path, and it opens that check-run as early as possible keyed to
`head_sha` so a job that dies still leaves a fail-closed result.

Stage 1 is `Fast Gate` rather than `CI` because what stage 2 needs from stage 1 is a
TRUSTED workflow's word on the head commit, and `Fast Gate` gives that in about a
minute where `CI` took ~54. That is a latency change, not a trust change: the
security properties below hold whatever stage 1 is, since none of them depend on
`CI` having gone green. `CI`'s verdict was a quality precondition here, never a
security one — and `fork-workflow-guard.yml`, which IS a security lane, still keys on
`CI` and is unaffected.

On a fork PR this lane is the **only** publisher of that name -- the same-repo twin
renames itself (see the reviewer-job security posture above) -- so the protected
status can only be reported by a review that actually ran.

`fork-gpt-review.yml` publishes its GPT verdict by editing one marker comment in
place, so an incomplete run must never bury a posted verdict (the class of bug tracked
as #8292). It goes further than a preserve-and-prepend approach: an incomplete run never
modifies an existing comment at all. Overlapping runs for different SHAs can read the
comment before a newer run publishes its verdict, so an incomplete run that read verdict
V1 first must not PATCH V1 back over a newer run's V2 that landed in between -- and even
a PATCH that only preserved the verdict and prepended a notice would restore that stale
body. So when an existing bot comment is present, an incomplete run leaves it entirely
untouched (a diagnostic log line only), whether or not it carries a `[GPT-REVIEWED]`
verdict. Completed and blocked verdicts still replace the comment as before, and the
fail-closed `Finalize check-run` step is unchanged, so an incomplete run is never
mistaken for an approval and merge safety is unaffected.

A clean verdict in the output file proves the fork Opus or GPT lane **computed** a
pass, not that the PR shows it. `guarded_comment_upsert` returns 0 on every arm, so it
records what reached the slot as the post step's `publication` output: `published`,
`superseded` (the PR moved to a newer head), or `not_published`. Each of these two
required lanes' finalize step passes only on the first two. A lost write, a taken
slot, an unreadable head, an earlier run's sample for this head, an override note a
retried write stopped at, or a missing record (the post step failed or never ran)
completes the check-run `failure` titled `verdict not published`, and re-running the
lane publishes it. An accepted override for this head still passes, through the
finalize step's own override input. The same-repo lanes already fail their post step
on a lost write, a taken slot and an earlier run's sample: `codex-review.yml` by
reading this same `publication` output back after the shared function returns,
`claude-review.yml` through its own inline arms. The whole-design lanes record the
output too and ignore it.

Nothing the fork controls can influence these reviews:

- `workflow_run` **always** runs the workflow definition from the **default branch**,
  so a fork editing these files in its PR has no effect on what runs.
- `github.event.workflow_run.head_sha`, `head_repository.full_name`, and
  `head_branch` are set by GitHub and form the authoritative trigger identity. The
  exact-identity resolvers (Design, GPT, Opus, UX and Workflow Guard) aggregate
  every open-PR page, match all three values as jq data, and proceed only when
  exactly one candidate remains; empty or ambiguous identity fails closed instead
  of degrading to a SHA-only first match. The empty-field-tolerant resolvers
  (First Principles and Security Scope) filter repository and ref when those
  fields are present, but keep first-match and empty-field compatibility.
- Fork-lane concurrency uses the immutable numeric id of the triggering trusted
  workflow run. GitHub retains that id across attempts but assigns distinct runs to
  sibling PR triggers, so reruns collapse while case-only or very long fork refs
  neither collide nor expand the group. The workflow guard prefixes the trusted
  event name, then uses the same run id for `workflow_run` and the immutable
  pull-request id for `pull_request_target`, keeping those numeric ID domains
  separate; its case-sensitive `(repository, ref, SHA)` resolver remains the
  authorization check. Because a run-id group no longer cancels a second trigger
  on the same head (a close/reopen produces a fresh run id), each lane's
  finalize sweep — which completes a check-run row this PR left stranded, matched
  by the `<lane>-pr-<PR>-` prefix — now also compares the row's `external_id`
  run-id dimension and leaves alone any row written by a NEWER run, so an older
  trigger's run can never overwrite a newer one's verdict on the same head. The
  sweep reads row ids only from a listing that succeeded: when the listing fails
  (a rate limit, say), gh prints the error body on stdout, so the step logs the
  failure, completes no row and exits non-zero. The rows stay incomplete, which
  PR Readiness reads as pending.
- The base SHA is re-fetched from the PR via the API and the diff is re-derived from
  GitHub's compare endpoint pinned to `(base_sha...head_sha)`. Stage 1's artifact is
  an untrusted **hint** only, so a fork faking it changes nothing.
- The fork's code is only **read** (the trusted base tree plus the authentic diff as
  a data file), never built, installed or executed.
- `step-security/harden-runner` with `egress-policy: block` and a narrow endpoint
  allowlist, plus short-lived Bedrock-only OIDC credentials, bound the blast radius
  of any prompt injection. That allowlist is coupled to the reviewer's own setup, not
  just to the model call: `allowed_non_write_users` auto-enables the action's
  bubblewrap isolation, which the action bootstraps over apt, so the ubuntu archive
  hosts are load-bearing -- and it then installs the CLI itself over `claude.ai`
  and `downloads.claude.ai`, so those are too. The two phases are sequential, so an
  allowlist carrying only the first still never reaches the model: a green apt phase
  is not evidence the bootstrap resolves. Remove either and the install exits before
  any model call --
  the blocking lane then goes red, and a **whole-design** lane publishes `review
  incomplete` as a *neutral* check, which is how three reviewers can stop reviewing
  every fork PR without turning anything red (#12099). The endpoints for both that
  bootstrap and the bun release asset are pinned by tests in
  `test/test_ai_review_workflows_credential_isolation.py`, because a `workflow_run` lane always executes
  the default branch's yaml and so cannot exercise its own change pre-merge.
- The fork GPT lane is the one fork reviewer whose model drives a shell
  (`codex exec`), so its Bedrock credential sits behind a UID boundary rather than
  an environment filter. A loopback signing proxy
  (`.github/review-cli/bedrock-signing-proxy.py`) runs as a separate
  `bedrock-signer` user, re-reads the credential per request from a signer-only
  0400 file, SigV4-signs each call and forwards it to the Bedrock mantle host.
  codex is configured with only that loopback URL (`model_providers.bedrock-signer`)
  and no AWS credential; the "Start the loopback signing proxy" and "Refresh the
  signer's credentials" steps move each minted credential across the boundary,
  blank it in `$GITHUB_ENV` and truncate the `set_env_*` copies before each
  pass. The boundary holds only while codex's read-only sandbox blocks the job
  user's passwordless `sudo`, so "Verify the review sandbox fails closed" probes
  `sudo -n true` and a read of the credential file through `codex sandbox` and
  fails the job if either succeeds. The uid boundary does not cover another job
  process's `/proc/<pid>/environ`, so the same step fails the job when the
  sandbox can read a marked sibling's environment (or cannot read the checkout,
  which would make that refusal meaningless). The lane's Opus adjudication pass is
  shell-less and keeps the scrub step and its own Bedrock credential.

**`fork-workflow-guard.yml`** blocks a fork PR that modifies anything under
`.github/**`, the vector a fork would use to fake basic-CI results (rewrite `ci.yml`
to pass) or tamper with CODEOWNERS. It is deterministic on purpose: "does the diff
touch `.github/**`" is a file-path check, so a grep on the authentic changed-file
list is completely reliable, instant and free, where a model gate would be slower,
cost money and could hallucinate. It runs from the default branch (via `workflow_run`
of CI, plus `pull_request_target` for the override-label re-evaluation), so a fork
cannot disable it, and a fork's own `pull_request` runs have no `checks: write` to
forge its verdict. A maintainer who has reviewed a legitimate workflow change applies
the `allow-fork-workflow-change` label and the guard re-evaluates green; the label is
stripped on a new revision, so the override cannot carry over.

One class of file under `.github/**` is exempt: the ratchet baselines
(`.github/coverage-baselines/*.txt` and `.github/*-baseline.txt`). They are plain
data consumed by gates that run from the trusted base workflow, so a fork editing one
cannot run code or forge a check-run -- the worst it can do is loosen its own ratchet,
which is a visible line in the diff that CODEOWNERS review already covers. A fork PR
that adds a file, or shrinks a baselined one, has to edit these to pass the coverage
and lint gates, so guarding them blocked every such contribution for nothing. The
exemption is an exact-shape allowlist (a `.txt` leaf directly under
`coverage-baselines/`, or a top-level `*-baseline.txt`), not a directory prefix, so
`.github/coverage-baselines/x/evil.yml` or `.github/workflows/foo-baseline.txt` are
still caught.

### `pull_request_target`: five workflows, allowed by name

GitHub blocks the `pull_request_target` trigger by default in public repositories
(brownouts on 2026-11-09 and 2026-11-16, enforced from 2026-12-02) unless a
repository Actions policy allows it for named workflow paths. Five workflows use it,
each because it needs the base context (a write token for a fork PR, or the
default branch's copy of the workflow), and none of them checks out or runs PR
code:

| Workflow | Why it needs the base context |
| --- | --- |
| `pr-readiness.yml` | Publishes the `readiness` commit status branch protection requires. |
| `fork-pr-description.yml` | Posts the description check-run on a fork PR. |
| `fork-workflow-guard.yml` | Re-evaluates after the `allow-fork-workflow-change` label. |
| `fork-pr-label.yml` | Adds the `fork` label at once; the hourly sweep backstops it. |
| `sensitive-change-review.yml` | Runs the gate's file and checker from the default branch, so a PR cannot edit its own gate. |

The repository Actions policy allows `pull_request_target` for exactly these five
paths. Changing it needs a repository admin, and Policy insights should show nothing
else blocked. `test/test_pull_request_target_allowlist.py` pins the same set: a new
workflow that adds the trigger fails CI instead of being blocked silently on GitHub,
and dropping one fails until it leaves both the test and the policy. Prefer
`pull_request` or `workflow_run` for anything new. The test also fails when any of the
five checks out the PR head, since that job holds a write token.

## `dependency-vulnerability.yml`: the production npm gate

Every publication runs one blocking production-dependency control in
`.github/workflows/dependency-vulnerability.yml`. It deliberately does NOT run per pull request: the
audit reaches the npm registry, whose slow hours made it the one red X on otherwise-green PRs
(re-run by hand until it passed) — and a gate people learn to re-run until green is not a gate. It
runs where a vulnerable dependency would actually ship, so nothing vulnerable is published, and a PR
that adds or bumps a dependency is checked by the release or nightly that would carry it.

The two callers hang it off different layers on purpose:

- **`release.yml`** — the release wheel and desktop builds depend directly on the gate, so all
  publish, sign, and GitHub Release jobs are transitively unreachable when it fails.
- **`nightly.yml`** — every job that ships bytes to a nightly-channel user (`publish-cli`, the six
  `publish-linux-*` callers, `publish-windows-x64`, `publish-docker`, and the three macOS
  publish halves `publish-macos`, `publish-macos-arm64` and `publish-macos-x64`) depends on the
  gate; no build job does. The three `sign-and-notarize*` calls before them run with
  `stage: prepare` and write nothing public, so they run ungated beside the builds (see the
  "Split calls" note in `sign-and-notarize.yml`). main has no dependency gate of its own, so without this a
  high/critical production vulnerability landing on main shipped to nightly users unaudited until
  the next tagged release. Gating the builds instead is what once failed the nightly for hours at a
  stretch — hanging it off publication means a slow registry delays publishing an already-built
  nightly, and a re-run publishes the same artifacts once the audit answers.
  `test_dependency_vulnerability_gate.py` pins both halves: every publish job gated, no build job
  gated.

The gate audits all lockfile-backed Node applications independently:

- `website/package-lock.json`
- `website/electron/package-lock.json`
- `site/package-lock.json`

CI pins Node `24.19.0`, then invokes the exact npm package `npm@10.8.2` through `npx` with
`audit --omit=dev --package-lock-only --ignore-scripts --audit-level=high --json`. It neither
installs project packages nor runs project lifecycle scripts. High and critical production
findings block; information, low, moderate, and development-only findings do not.

**Transient-failure contract.** The audit is an idempotent read, so a stall or connection fault is
retried rather than failed on the first try. The pinned npm is resolved once up front
(`npx --yes npm@10.8.2 --version`, verified to print exactly the pinned version) so the download a
cold runner pays is never charged against an audit's own timeout. Each attempt is bounded by
`AUDIT_TIMEOUT_SECONDS` (180s); an attempt that times out, raises a subprocess error, or exits with
a status other than npm's documented audit results 0/1 **and** carries one of npm's connection-level
markers on stderr (`ETIMEDOUT`, `ECONNRESET`, `EAI_AGAIN`, `E503`, ... — `TRANSIENT_STDERR_MARKERS`)
is retried up to `AUDIT_ATTEMPTS` (3) times with a short backoff. Every attempt of every audit in a
run draws on one shared wall-clock budget (`AUDIT_TOTAL_BUDGET_SECONDS`, 720s, under the job's 15-minute ceiling): no attempt gets
more than the time left, and no retry starts unless the budget still holds its backoff plus a full
attempt's ceiling, so retries cannot outgrow the job's own `timeout-minutes`. Exit 0/1 are never treated as transient
whatever stderr says (1 is the audit answering "vulnerable"), and every other failure below is
definitive and never retried. Exhausting the attempts or the budget fails closed, naming the attempt
count so a persistent registry outage reads as one rather than as a flaky gate.

**Fail-closed contract.** A missing `npx`, missing manifest or lockfile, a warm-up that does not
yield the pinned npm, a transient failure that outlives the retries or the budget, a non-transient
subprocess error, an exit status other than npm's documented audit-result statuses 0/1, empty or
malformed JSON, npm
`error` response, unsupported audit report version, inconsistent counts/status, broken advisory
reference, or high/critical record without a stable advisory identity fails the job. Exit 1 is
accepted only with a structurally valid report that contains high/critical findings. String `via`
references are recursively resolved to leaf advisories, cycles and missing references are errors,
and findings are deduplicated by lockfile, affected package, and advisory. npm registry/advisory
availability is consequently an explicit release dependency: an outage blocks rather than skips
the control.

**Exception contract.** `.vulnerability-exceptions.json` is validated before any audit against the
contract represented by `.vulnerability-exceptions.schema.json` and the stricter date checks in
the gate. The root has exactly `version: 1` and `exceptions`; each exception has exactly:

| Field | Contract |
|-------|----------|
| `package` | Exact npm package name; wildcards are forbidden. |
| `advisory` | Exact canonical `GHSA-xxxx-xxxx-xxxx` or fallback `npm:<numeric source>` identity. |
| `paths` | One or more exact audited lockfile paths from the list above; no duplicates. |
| `reason` | Trimmed 20–500 character risk justification and mitigation. |
| `owner` | Accountable GitHub `@user` or `@org/team`. |
| `expires` | Real ISO `YYYY-MM-DD` date, no more than 30 days ahead at validation time. |

An exception matches only the package + advisory + lockfile tuple; it cannot suppress another
package, advisory, or project. Duplicate scopes, unknown fields, unsupported paths, malformed
identifiers, or an expiry more than 30 days ahead invalidate the complete file. An expiry date is
valid through that UTC date; beginning the next UTC day, the stale entry fails the entire gate even
if its advisory is no longer reported. Renewal requires a reviewed edit that moves the date back
within the 30-day window and confirms the owner, reason, and mitigation remain current. Remove an
entry as soon as the dependency is fixed; Git history is the approval record.

Run the same control from the repository root with:

```bash
python scripts/check_npm_audit.py
```

The command contacts npm's registry/advisory service. Unit tests mock the subprocess boundary and
cover malformed output, operational failures, report resolution, schema constraints, expiry, and
exact-match exception behavior without network access.

### A new advisory: upgrade if a fix ships, otherwise add a dated exception

An advisory published against a version main already pins turns the gate red on the next nightly,
although no pull request changed anything. To see it before the nightly does,
`dependency-vulnerability.yml` also runs on a `schedule:` at 22:00 UTC (14:00 PST, 15:00 PDT),
eight hours ahead of the 06:00 UTC nightly. That run gates nothing. When it is red,
`scheduled-failure-watch.yml` opens or bumps the issue titled
`Production Dependency Vulnerability Gate scheduled run is failing`, labelled `scheduled-failure`.
Clear it the same day, by one of two routes:

| The advisory has | Do this |
|---|---|
| A patched version | Upgrade to it: take Dependabot's bump (below), or bump the lockfile or an `overrides` entry yourself. |
| No patched version | Add an entry to `.vulnerability-exceptions.json` with an `expires` date at most 30 days ahead, an `owner`, and a `reason` naming the mitigation. Remove it once a fix ships. |

Never skip the gate or widen an exception beyond its package, advisory and lockfile.
A run that fails on a registry stall rather than a finding needs no change; the next run
retries it.

#### Landing Dependabot's bump with a maintainer push

Dependabot usually opens the bump the same day, but a run
Dependabot triggers gets the Dependabot secret set, which holds neither `KIRO_RELEASE_GATE_ROLE_ARN`
nor `KIRO_RELEASE_GATE_BUCKET`. The Internal Content Scan then reaches no verdict ("This run has no
credentials for the ruleset") and the pull request cannot go green on its own.

To land it, a maintainer pushes an empty commit to the Dependabot branch:

```bash
git fetch origin <dependabot-branch>
git switch -c <dependabot-branch> FETCH_HEAD
git commit --allow-empty -m "chore: re-trigger checks as a maintainer"
git push origin <dependabot-branch>
```

The runs that push starts have the maintainer as their actor, so they get the repository's Actions
secrets: the scan job's log reads `Secret source: Actions` instead of `Dependabot`, and the scan
reaches a verdict (checked on #23126). Once someone else has committed to it, Dependabot stops
rebasing that pull request, so rebase it yourself if main moves first. Exempting Dependabot from
the scan is not the fix: the scan is a gate, and the push is the deliberate maintainer step it asks
for.

## AI-review human overrides: the authorization rules

The command grammar and the marker contract are in [Human override](#human-override), and the classes are in [Risk release records](#risk-release-records); this section states the authorization and freshness rules the handler enforces.

Human judgment is the final authority over the Opus 5.5 and GPT 6.2
AI-review results. A repository member with `write`, `maintain`, or `admin`
permission can record a release decision, named by a class, with the command
below. A writer's agent may post it on that writer's
behalf, for any finding, security class included, only as a labelled
[Agent sign-off](#agent-sign-off), quoting the person's permission on a
`Human permission:` line. The writer whose account posted it
stays accountable.

```text
/ai-review override <fable|gpt|design|ux|first-principles|scope|all> <current-sha> <class>[ #N]: <reason>
```

The decision is intentionally explicit and commit-scoped. The handler resolves
the current PR head and accepts a 7–40-character SHA prefix only when it matches
that head; the trusted record stores the full SHA. Any subsequent push therefore
invalidates the decision and causes normal AI review on the new commit.

**Trust boundary** — `.github/workflows/ai-review-human-override.yml` runs on
`issue_comment`, so GitHub loads it from the default branch. It never checks out
or executes PR-controlled code. Before changing a result it requires:

1. The exact command shape above, a class from the table in
   [Risk release records](#risk-release-records) with that class's requirement
   met, and a reason of 20 to 500 characters.
2. A current-head SHA match.
3. The commenter to have `write`, `maintain`, or `admin` collaborator
   permission. PR authors receive no exemption.
4. The actor is the event's sender (`github.event.sender.login`). When a
   comment is edited by someone other than its author, the handler refuses it
   and asks for a new comment, so an edit is never judged as the author's words
   and `author_is_actor` is never derived from the wrong person.

After validation it posts a `github-actions[bot]` comment whose hidden marker
binds `{target, full head SHA, actor, source comment id}`, and a second hidden line
records the class. Reviewer workflows
trust only this bot-authored marker; a raw author or third-party comment cannot
turn a gate green. The handler has only review-control permissions
(`actions:write`, `checks:write`, `pull-requests:write`,
`contents:read`, and `issues:read`), and receives no `id-token` or
`contents:write`. `issues:read` is for class `deferred`, which reads its
follow-up issue; a scope the block does not list is `none`, so without it every
deferred override would fail the read three times. `test_workflow_token_scopes.py`
derives the scopes each workflow's calls need from its scripts and compares them
with the written block.
`pull-requests:write` is required for the handler to create the trusted record
on a pull request; `issues:write` alone does not make that write reliable for a
GitHub Actions installation token.

For Opus 5.5 and GPT 6.2, the handler re-runs the existing PR workflow. The
re-run resolves the trusted marker before acquiring AWS credentials, skips the
model invocation, updates the existing summary with a human-override banner,
and exits its original gate successfully. Either event ordering — an override
recorded before a reviewer starts, or one arriving during model execution —
leaves the SHA-scoped human decision authoritative.

The marker-keyed comments expose the override command to repository
writers. GPT 6.2 also normalizes each current-commit result into a
top verdict plus one sentence: `✅ no blocking findings`,
`🔴 changes requested (blocking)`, an incomplete state, or a human-override
state, so a green verdict from the previous commit is never left looking
current.

When no current-SHA override is active, GPT 6.2 injects a bounded
ADJUDICATION LEDGER into the review prompt: the bot-authored override
records, plus the marker and finding-title lines of review-disposition
comments whose authors' current collaborator permission is `write`,
`maintain`, or `admin` (verified per login against the collaborators
permission API — the same check the override handler applies to its actor).
Prior review bodies are never injected; a later round gets only the open items of the
last one, fenced as data (see "Review rounds"). The ledger is nonce-delimited,
capped at 6,000 bytes, and explicitly untrusted data: it can downgrade the
repetition of an adjudicated finding class, and it can never
waive a new defect or authorize a green verdict.

After the ledger, the same step appends a PUSH BUDGET section
(`.github/review-prompts/gpt-push-budget.md`) once the PR has had three blocked
pushes. The count is the one `pr_findings.py --rounds` and `sweep_check.py`
print: `blocked_push_count` in the prepare-pr skill's `_review_pushes.py`, run
as a script staged from the base commit with `REVIEW_PUSHES_STOP_AT=3`, so it
stops reading heads once it reaches three and the section says "at least" that
many: the section needs only the threshold, and each replaced head costs a
check-run read from the shared REST quota. A push counts when the head it
replaced was blocked: the newest check run of a review lane (GPT, Opus, Design,
UX, First Principles or Security Scope Review) ended as `failure` on it, or a
`CHANGES_REQUESTED` review names it that the same reviewer has not since
approved and nobody dismissed. A green re-run of the lane or an approval clears
the head, and the current head is never counted. A lane run that failed for an
infrastructure reason also counts until it is re-run green, so the number is a
hint, not a measure of review findings. The section asks the reviewer to add one
`Sites:` line per BLOCKING item and, for a root cause a ruling already fixed
twice, a `Remedy: narrow or remove the mechanism` line. It never changes an
item's `Anchor:` line: the security fence in the adjudication step reads that
line, so re-anchoring a recurring security finding would un-fence it. The text and the counting scripts are staged from the base commit with no
checkout fallback, so the section is off until both are on the base. The count
is read with GET calls only (the workflow holds `issues: read` for the PR
timeline and `checks: read` for the check runs); a count that cannot be read leaves the
prompt unchanged and prints a notice, and a first-time review is exactly as
long as before. The Opus lane and `gpt-review-core.md` are unchanged.

GPT runs two passes. Pass 1 discovers candidates, in eight calls when it reads much new
code and in one otherwise (see "Review rounds"); pass 2 attempts to falsify each
candidate and emits the only GPT verdict exposed to the comment and gate. Blocking candidates may then receive a
separate, conditional Opus 5.5 adjudication. It rules on two sets. An ordinary finding is
downgraded when its remedy costs more than the harm it prevents. A finding anchored to a
rule with `blocking: true` is upheld for the flag alone until round 3. A security-class finding
is never downgraded for cost. On a pull request from this repository it is released only
by a `FLAG`: the adjudicator confirmed the finding, and every condition that reaches it is
so extreme that it does not block. The comment lists it with the reason and the commit,
also on every later push. A finding that
another person can trigger on purpose is never a `FLAG`. A fork pull request releases
none, because its author is not a writer here. Pass 2 also drops or downgrades a
candidate that fails the IMPACT FLOOR, a BLOCKING candidate that lacks a
Trigger or an Outcome it re-derived, and a
relocated variant of a ledger-adjudicated class; an adjudication goes stale
for lines the current head materially changed. A prior disposition never
hides a currently provable new defect. Any failed call makes the review
incomplete and leaves no current-SHA reviewed marker, so the gate fails
closed. The fork lane names each failed pass and its cause (the per-pass time
limit at `exit 124`, a review CLI error at `exit 1`, or the exit code) in its
comment and in the check-run summary.

## Agent sign-off

An `/ai-review override`, a Sensitive Change review record and a `/pr-size approve`
each say that a named person decided something. An AI agent may post any of them from
its owner's own account, for any finding, but only as a labelled **agent sign-off**
that quotes the person's permission, so the record never says the owner decided in
person and always shows what a person allowed. Rules: `.github/scripts/agent_signoff.py`.
Decisions:
[the design](../decisions/2026-12-18-agents-sign-off-from-the-owners-account-under-a-grant.md)
and [the permission line, which replaced the grant entry](../decisions/2026-12-22-every-agent-sign-off-quotes-the-persons-permission.md).

**Ask, then post.** The agent asks the person in the chat ("May I override the GPT
lane on `<sha>`? The finding is ..."). When the person says yes, the agent runs the
`kirocrew-prepare-pr` skill's `post_signoff.py` with the question and the answer. The
script builds the comment (the command or the template, the two label lines and the
permission line), posts it from the agent's own `gh` sign-in and reads it back. The
person never copies or pastes anything. No grant entry is needed: the account already
holds the authority, and the permission line is the person's yes.

**The marker.** The agent's comment carries three lines of its own, beside the
command or the template:

```text
<!-- agent-signoff on_behalf_of=<login> -->
Agent sign-off on behalf of @<login>.
Human permission: "<the person's answer>" (answer to: "<the agent's question>")
```

A marker that still carries a `grant=<link>` field, the earlier form, is read the same
way and the field is ignored.

**The permission line** states, as a short English summary, what the person allowed
for this record, and the question it answered, so a one-word "yes" still says what it
allowed. It never copies the person's chat words verbatim and never quotes them in
another language. It is one visible line of 10
to 500 characters, outside any HTML comment, exactly once. A sign-off without it is
refused. CI cannot check the summary; the account that posts the comment
answers for it, as it does for every other line it posts. A standing permission
("override false positives on my PRs") may be stated again on each record it covers.
The override record repeats the line under **Human permission**.

**Waivers that are a label or a body line.** `no-screenshots`, `license-override`,
`issue-gate: waived`, `posix-only-approved` and `spec-not-affected` are labels, and
`<!-- no-visual-delta -->` and `**Spec not affected:**` are PR body lines, so no gate
reads a comment for them. An agent may apply one for its owner only with the person's
permission, and posts, in the same step, a comment carrying the three marker lines and
naming the waiver. Nothing in CI checks that comment; the prepare-pr skill posts it.

A marker counts only when `on_behalf_of` is the comment's own author, the
visible line names the same login, and the permission line is there. A
malformed or mismatched marker is refused: it is never read as the
person's own record. Presence is detected loosely (any case or spacing, inline,
or only the visible line), so a near-miss is refused rather than passed as a
person's record; the visible line must sit outside any HTML comment. Markdown
code is taken out first, by one function both the accept and the near-miss
reads use, so a person who quotes the syntax in code is neither accepted as an
agent nor refused. Only the plainest Markdown is read: a body holding a
character outside printable ASCII, a lone carriage return, a backslash, any `<`
that does not open an HTML comment, a line indented by a tab or four spaces, or
a fence run that does not start its line is read whole. Otherwise two shapes are
code: a fence opened at column 0, at the start of the body or after a blank
line and closed by a matching column-0 fence (a body with any other fence line,
or an HTML comment outside such a span that runs past its line, is read whole;
a `<!--` inside a span is code, as GitHub shows it); and an inline span
that is the only pair of backtick runs in its paragraph, bounded by spaces,
plain punctuation or the line's ends, with none of `<`, `>`, `[`, `]`, `|`,
`://` or `www.` elsewhere in that paragraph. Anything else is kept as text, so a
misread refuses a quoted marker, as before, rather than hiding a real one. A comment
with nothing of the kind is a person's own record and is judged exactly as
before. Lines may end in CRLF.

**Override.** `ai-review-human-override.yml` applies every rule it applies to a
person (writer permission, grammar, class, current head, deferral issue), then
judges the marker. An agent sign-off is refused on a fork pull request and
for lane `all`. The record keeps lines 1 and 2 byte-identical, so every reader
of `OVERRIDE_MARKER_RE` and `OVERRIDE_CLASS_RE` reads it unchanged, and adds:

```text
<!-- ai-review-agent-signoff on_behalf_of=<login> grant=none -->
```

`grant=none` keeps the line in the shape a lane run from before the grant entry was
dropped reads, so that run still says "Agent sign-off"; the current lanes ignore the
field, and read an older record's `grant=<path>` the same way. `post_signoff.py` also
puts the person's grant link in the marker when one exists on the default branch, so a
Sensitive Change run from before the change reads the record too. It checks the comment
with the default branch's reader, never the checkout's.

Its heading is `## Agent sign-off recorded`. Each same-repo lane's resolve step
reads line 3 into a `by` output, so its note reads "Agent sign-off on behalf of
@login" instead of "Human judgment by @login". The `human override accepted`
verdict token stays, because other steps match on it. The Opus and GPT footers
name the record too ("an agent sign-off" or "an
authorized human decision"), and so does the handler's notice when a lane cannot
be re-run ("Agent sign-off recorded, but ..."). Fork lanes are unchanged:
no agent sign-off is recorded on a fork pull request. `pr_status.py` still
reports the record as `OVERRIDDEN by @<login>`.

**Runs from before the rollout.** A re-run repeats a run at its own workflow
revision, and GitHub cannot start a fresh `pull_request` or
`pull_request_target` run for the handler. A run created before
`SIGNOFF_SINCE` in `agent_signoff.py` (when agent sign-off reached the default
branch) counts as old, and so does a run whose `created_at` cannot be read.
When the handler re-runs an old lane run for an agent sign-off, the lane still
passes on line 1 of the record, but its note says "Human judgment", so the
handler posts one notice saying so; after a push, a sign-off for the fresh runs
names the new head.
When the author's Sensitive Change comment carries a well-formed marker (a
malformed one is named by the fresh run instead) and the newest
check run is old, the comment workflow still re-runs it, so the check reflects
the comment as it now reads, and then fails, telling the author to edit the PR
title or body to start a fresh run, or to push and post the record again for
the new head (the old checkout cannot read the marker, so its re-run refuses a valid
sign-off for the wrong reason). The same
guidance follows a re-run GitHub refuses (a run past its re-run window). The
override handler names the push for an old lane run it could not re-run, and
leaves that lane out of its manual re-run notice. Nothing in the guidance
can stop the re-run: `agent_signoff.py` is read only after it, and a failed
load only drops the guidance. A
review is never judged for a marker there. A pull request into a branch cut before the
rollout runs that branch's workflows and is judged as before.

**Sensitive Change.** The author's template comment may carry the marker, and the
verdict reads "Agent sign-off on behalf of @author ... It is not an approval." A review whose body
carries the marker never counts as an approval.

**What does not change.** Merging still needs another maintainer's approval
under the `main` ruleset. A fork pull request keeps every refusal. A person's
own override and Sensitive Change record work exactly as before.

## Readiness: what the aggregate does and does not mask

The job's inputs and outputs are in [`pr-readiness.yml`: the aggregator](#pr-readinessyml-the-aggregator); this section states the masking guarantees.

`.github/workflows/pr-readiness.yml` publishes one current-revision answer for
the repository's fan-out of CI and AI reviews. The commit status context is
`PR Readiness`; the PR carries exactly one matching managed label:
`readiness: checking`, `readiness: action required`, or `readiness: passed`.
The workflow creates missing labels idempotently, replaces the prior readiness
label, and removes readiness labels when the PR closes. A passed label means
the automated lanes passed for that SHA; it does not represent human approval.
Making `PR Readiness` a required status remains an explicit branch-protection
or ruleset setting outside the workflow.

The aggregate covers the latest PR result for Fast Gate, CI, Build, Code Review,
PR Hygiene, Issue Gate, Screenshot Evidence (one step of `PR Policy`; that job's
other policies are not part of it), Sensitive Change Review, Internal Content Scan, Opus 5.5 Review, GPT 6.2 Review (two GPT passes plus
conditional Opus adjudication), Security Scope Review, Design Review, UX Review,
and First Principles Review. For managed CodeQL it requires
both the dynamic analysis workflow and the exact-head `CodeQL` security result
published by the
`github-advanced-security` app. This preserves failures from an Analyze job and
also prevents a successful analysis workflow from masking alert-driven failure.
Default setup can publish a neutral interim result before every configured
language reports; that state remains `checking` and the existing stale-pending
sweep requests another evaluation if no workflow event follows the final result.
Fork PRs cannot receive repository secrets or
OIDC credentials, and this repository's managed default-setup CodeQL workflow
is not scheduled for fork heads. The secret-backed AI reviews therefore run for
forks from the trusted base branch via the `fork-*` pipeline and are graded from
the head SHA's check-runs, leaving CodeQL as the only lane explicitly ineligible
for a fork. Missing or running eligible lanes
produce `checking`; blocking workflow/check failures produce
`action required`; drafts remain `checking`.
Design Review, UX Review, and First Principles Review must complete. `PASS` passes,
while a genuine `BLOCK` fails the lane and blocks
readiness; same-repository model execution failures also remain blocking until a
successful re-run or authorized override. Mergeability and behind-base state
are not part of this event-driven aggregate because they can change without an
aggregate refresh event; branch protection and the `kirocrew-prepare-pr`
skill's live `pr_status.py` read own them. Human reviews change without such an
event too, but the sweep's scan carries their newest timestamp, so a
changes-requested review of the head is part of the aggregate (see "A
changes-requested review of the head blocks" above).

Every event resolves the PR's current head through the GitHub API. An event
carrying an older expected SHA is ignored, so a late
run cannot relabel the new revision. A code-free `pull_request_target` handler
updates same-repository and fork PRs from the trusted base workflow. Actions
that start or restart validation for the same SHA, including a PR description
edit that re-runs PR Hygiene, force the aggregate to `checking` before run
lookup so an older successful same-SHA run cannot keep readiness green. A lane's
completion, same-repository or `fork-*`, reaches readiness only through
`pr-readiness-sweep.yml`, within about two sweep runs (6-12 minutes): `pr-readiness.yml`
subscribes to `workflow_run: in_progress` only, a `workflow_run`-triggered `fork-*`
lane cannot be listed there, and its `pull_request_target` types include no
`labeled` or `unlabeled`, so a readiness label change starts no evaluation. See
[the aggregator section](#pr-readinessyml-the-aggregator).

The bundled `kirocrew-prepare-pr` skill owns the local pre-push procedure. It resolves
read-only reviewers and gates from the base-ref profile, extracts each reviewer's
own CI contract, and binds publication to the verifier-cleared SHA. AI-comment
repair delegation follows [Agent repair routing](#agent-repair-routing), not a
replacement of that profile. Dispositions retain the prior judged SHA, finding
identity and evidence; they never carry a human override onto a new head.

`kirocrew-prepare-pr/scripts/pr_status.py` folds the aggregate status in as one signal,
never an override of the rows: its FAILURE blocks and its PENDING waits, but its
green does not clear an observed failing or pending duplicate check in GitHub's
rollup, because the aggregate's `context` is a forgeable display string a status
publisher on the pull request can set. Older PRs without the aggregate retain the
fail-closed legacy rollup behavior. Only the commit-status `context` named
`PR Readiness` is read as the aggregate; a same-named CheckRun cannot mask
another failure. Unresolved review threads are reported for visibility but are
advisory rather than an automatic readiness failure.

## Over-engineering resistance

AI-native coding skews toward over-engineering, and a naive AI reviewer compounds it
by demanding still more mechanisms, which produces unending review loops. Every layer
resists this:

- **Both line reviewers share one BLOCK BAR:** a defect needs a concrete trigger, a
  call path and an observable wrong outcome that reaches a user, an operator, data or
  a security boundary, in code the diff adds or changes. A fix that needs new
  machinery does not demote it; the adjudication pass weighs proportionality, on the
  full evidence, and prints a `Downgraded:` line with its reason. **The absence of a
  mechanism is never a defect.** A scope cap complements it: Opus 5.5 stays within the
  evident scope of the diff (it is code-only), and GPT 6.2 stays within the PR's
  stated purpose; a description-versus-diff mismatch is reported only when it meets
  the BLOCK BAR.
- **The sensitive classes name the Anchor, they do not narrow the bar.** An AUTOSDE
  rule with `blocking: true`, a security hole, a crash or data loss or corruption on a
  path this diff changes, and a removed guard with no compensating replacement carry
  their class in the `Anchor:`; any other defect that passes the bar carries
  `Anchor: defect`. Style, naming, speculative performance and hypotheticals are not
  defects.
- **Design and UX suggestions must be proportionate,** and Design carries the
  simpler-alternative ethos: flag a materially simpler solution as a `Notes:` bullet,
  and as a `BLOCK` only when its `Trigger:` and `Outcome:` can be written.
- **First Principles judges every mechanism against the frozen Goal.** A mechanism
  that goes beyond the Goal's scope, into what `## Not a goal` excludes, or costs
  more than the Goal is worth, and is not justified, is tagged `oversized` under
  `### Notes` with a `Subtraction:` line that shrinks or removes
  it. It clears when the mechanism is removed or a human amends the Goal (see
  [`first-principles.md`](../../.github/review-prompts/first-principles.md)).
- **`kirocrew-prepare-pr`'s severity gate closes the loop:** validate each finding's
  legitimacy first, fix the true Critical and High ones, **rebut a false positive with
  evidence rather than appeasing it by changing correct code**, and defer the low ones.
  Combined with the single-commit rule and description reconciliation, that keeps a PR
  converging on its stated purpose instead of accreting scope round over round.

The net effect: expensive or irreversible risk blocks, and everything else is advice a
human can take or defer. "More mechanism" is deliberately not a demand that can block.
