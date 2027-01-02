# Why the gate floor looks the way it does

Maintainer-facing rationale for `profiles/kirocrew.json` `setup[]` and `gates[]`. The loop does
not need to read this to run — `SKILL.md` Phase 2 carries the rules it executes.
Read this when **adding, changing or removing setup or a gate**, because every entry below
is shaped by a failure that cost review rounds, and the shapes are not obvious.

**Where a Kiro Crew gate lives.** The profile's `gates[]` holds a Python version check and
`scripts/pre_push_gate.py`. The checks themselves are in `scripts/gate_map.json`, one entry
per CI step, and `references/pre-push-gate.md` describes the fields. Below, "the floor" is
that map. It is one list on purpose: the profile once had its own 77 commands beside the
map. They ran one after the other for 51 minutes, and the two lists had drifted apart.

The two lists have different contracts:

- **`setup[]` provisions prerequisites once per worktree.** It may add to a
  per-user, version-scoped tool cache. Failure means the environment is not
  ready; it is not a verdict on the diff.
- **`gates[]`, and the map behind it, contain pure checks run on every review iteration.** A gate must
  not provision prerequisites. Failure means the diff is not ready.

Every command in either list must still satisfy three constraints:

1. **No privilege.** A command that needs root either blocks on a password prompt or
   changes the machine.
2. **No replacing anything the developer relies on.** Adding to a per-user tool
   cache is fine — it is additive, idempotent and version-scoped, which is what
   both the Playwright browser download and `uv tool run` do. *Replacing* a tool
   they already have is not: `pip install "cfn-lint==1.22.3"` satisfies
   constraint 1 and still downgrades their copy. The line is additive-vs-
   destructive, not inside-vs-outside the worktree.
3. **CI's exact version.** A different version diverges from CI in *both*
   directions — newer reports findings CI will not, older misses findings CI will.

Provisioning that satisfies all three belongs in `setup[]`; checks belong in the
map. Provisioning that cannot satisfy them (the Playwright **system
libraries**, which need root) belongs to documented one-time host setup instead.


## Every gate before every push

Deferring tests to CI defers the full suites, never a gate: `gates[]` (lint, types,
static ratchets, commit subjects, frontend build, related tests) and every check in
`references/phase-2-gates.md` that applies must exit 0 on the exact head before
EVERY push, so CI gets no red a local run could show. A gate whose inputs the diff does
not touch is not run: it cannot fail for that diff. In a profile other than Kiro
Crew's, a gate that runs a whole test suite (an auto-detected `python -m pytest -q`)
is a full suite and stays CI's. A gate whose tool is missing is reported by name, not
skipped silently. Only a user who forbids every local pytest run in so many words
turns off the pytest gates; name them as not run in the report.

## Copy the whole CI step, not the half that looks like the check

A workflow step is often two commands: the detector's own self-test, then the
scan. CI runs `check_brand_name.py --test` before the scan and `docs_lint.py
--test` before `docs_lint.py`. A PR that *changes a detector* fails the self-test
while the scan stays clean, so a floor carrying only the scan passes locally and
fails after push. Both self-tests sit ahead of their scans in their map entries.

Note that "CI" here means both workflows. The cheapest blocking gates — every job
under `jobs:` in `.github/workflows/fast-gate.yml` (read the file for the current
list; a count copied here goes stale) — run there, not in `ci.yml`, so
`ci.yml` gaining a blocking scan is no longer the only way the floor can fall
behind. What the split costs is described under "Scan by every shape a step can
take" below.

## Derive a ratchet; never transcribe it

`npx eslint src/ --max-warnings <n>` is not interchangeable with the repo's own
`npm run lint` (`eslint src --ext .ts,.tsx`), which carries no warning ceiling —
the convenient one passes locally while CI fails on a new warning.

But a baseline number copied out of the workflow is a countdown, not a gate: the
next ratchet there turns the copy into a silent false green. So an entry that carries
one also carries the CI text that holds it, as `ci.text`: eslint's is
`npx eslint src/ --max-warnings 0`. `test/test_gate_map_covers_ci.py` fails when the
workflow no longer has that text, so a new ceiling in CI fails a test in the pull
request that sets it.

## Reproduce what CI PROVISIONS, not only what CI runs

A job installs things before its steps, and a gate lifted out of the step list
inherits none of it — so it fails on the missing prerequisite instead of on a real
finding. That is a spurious red, and it costs a round to diagnose.

The render-time i18n check is the case in point: the script imports `playwright`
and calls `chromium.launch()`, and CI installs the browser in a preceding step of
the same job — which is *why* the check lives in that job at all. The npm script
alone dies with a browser-launch error on any fresh worktree, whose documented setup
is `npm ci` alone. (That check is CI's only: it takes 9 minutes and 3.5 GB. The
browser stays in `setup[]` for the E2E run and the screenshots.)

So: when adding a gate, read its whole **job**, not just its step.

## Provision only what needs no privilege

CI provisions that browser with `--with-deps`. Copying the flag into the floor
would be wrong: on a non-root Linux box Playwright turns `--with-deps` into
`sudo -- sh -c 'apt-get update && apt-get install …'` (falling back to `su root`
when `sudo` is absent). A review gate would then either block on a password
prompt or silently change the machine's system packages. CI can use it because CI
*is* root in a disposable container; a workstation is neither.

The profile's `setup[]` therefore installs the **browser binary** only — no
privilege required — and a genuinely missing system library surfaces at launch
with Playwright's own message naming the exact `apt-get install` line. The
**system libraries** are per-machine and privileged, so they belong to documented
one-time host setup: on a fresh Linux host run
`sudo npx playwright install --with-deps chromium` once, alongside `npm ci`.

## A package with its own lockfile needs its own install

The `electron-tests` gate runs what `npm test` runs in `website/electron`,
which locks its own dependencies in `website/electron/package-lock.json`, and its
specs `require("electron")`. `npm ci` in `website/` does not install that folder.
CI's Electron jobs run `npm ci` there before `npm test`, so a floor carrying only
the npm script fails every fresh worktree with `Cannot find module 'electron'`.

`setup[]` therefore runs that install, from the lockfile and with CI's
`ELECTRON_SKIP_BINARY_DOWNLOAD=1`, but only when `website/electron` has no
`node_modules` yet. `npm ci` deletes an existing `node_modules` first, and a
developer's own install there is something they rely on (constraint 2), so it is
left alone.

A gate run without `setup[]` (by hand, or by a runner that reads only `gates[]`) does
not install anything either, since gates are pure checks. Instead the suite's
preload, `website/electron/test/_preload.cjs`, exits 2 before any spec loads when a
package `website/electron/package.json` declares is missing, and names the install.

## For a pinned external tool, run it ephemerally rather than installing it

`uv tool run --from "cfn-lint==1.22.3" cfn-lint …` fetches CI's exact version,
needs no root, and leaves whatever the developer already has installed untouched.
Semgrep runs the same way.
Both obvious alternatives fail one of the three constraints:

| form | what goes wrong |
|---|---|
| bare `cfn-lint …` | exits **127** on a fresh checkout — the `dev` dependency group does not carry it, CI installs it in its own step — so it blocks every PR |
| `pip install "cfn-lint==1.22.3"` first | privilege-free, but **downgrades** the developer's own copy as a side effect of a review gate |

## Prefer the workflow's command over the package's convenience script

They are not always the same check, and the difference is usually invisible from
the script name. The `Bundle Size Gate` is the live example: `npm run build`
deliberately writes no `dist/bundle-report.json`, so CI runs
`npm run gen:ui:auto` (the auto stamp manifest the build reads), then
`vite build --mode analyze`, and only then `scripts/check-bundle-size.mjs`.
Reproduce the gate with `npm run build` alone and the checker exits 2 on a missing
report — a floor entry built from the convenience script would be enforced in
appearance only, which is strictly worse than a missing gate because nobody goes
looking for it.

## Working directory is part of the command

`npm --prefix website run <script>` works, because npm runs a *script* with the
prefix as cwd. `npm --prefix website exec -- <binary>` does **not** change cwd, so
a tool resolving config relative to cwd (eslint looking for `eslint.config.js`)
fails with a config-not-found error that looks nothing like a lint failure. For a
bare binary use a subshell — `(cd website && node ./node_modules/eslint/bin/eslint.js …)` — matching the
workflow's own `working-directory:`.

## A bare `npx` can run a package the lockfile never installed

CI runs `npx` only after `npm ci`, so it always finds the locked binary. A local
worktree may have no `node_modules`, and there a bare `npx <name>` downloads the
newest registry package of that name and runs it. For `tsc` that is an unrelated
package called `tsc`, not TypeScript. `npx --no-install` stops the download but
still runs a globally installed binary of that name first. So the map runs
each website tool through its package's own entry point,
`node ./node_modules/<package>/<bin>`, as the bundle-size step already does for
vite. A missing install then fails with `Cannot find module` naming the path.
Run `npm ci` in `website/` before `setup[]`: the Playwright step stops there
when the install is missing.

## An install older than the lockfile fails as if the branch broke it

A worktree reused across rebases keeps the `website/node_modules` it was installed
with. Once main adds or bumps a package, every website gate fails on an import that
install cannot resolve, in files the branch never touched. So the first website gate
is `scripts/check_website_install.py`. It compares the `node_modules/.package-lock.json`
npm wrote with `website/package-lock.json`, package by package and version by version,
and exits 2 naming the difference and `npm ci`. A locked optional package npm skipped
on this platform is not a difference. `scripts/local-gate.py` runs the same check
before it plans any frontend run. The check is a gate, not a setup step, so a runner
that reads only `gates[]` still gets it, and it installs nothing.

## A diff-scoped gate without its base ref is a no-op that always passes

Worse than a missing gate, because it looks enforced. `check_brand_name.py`
reports tree-wide and exits 0 unless `BRAND_BASE_REF` is set; the i18n checks only
compare against a base when `I18N_BASE_REF` is set.

Worse still, an *unresolvable* base fails **open** when nothing checks it. A map entry
names its variable in `base_env`; the runner resolves the merge base once and refuses to
run such a gate without one, instead of letting it report nothing.

**A gate that asks git for the files sees the commit, not your edits.** A scan of
`git diff <base>...HEAD` or of `git ls-files` misses an uncommitted edit or a new file,
so before the commit it is green on exactly the code you just wrote. In a
`--working-tree` run the gates therefore get a copy of the index with every new file
added (`GIT_INDEX_FILE`), and `scripts/ratchet_scope.py` adds the uncommitted paths to
the diff it returns.

When adding any gate: supply its base ref, make an unresolvable base fail closed,
and **prove the gate can FAIL** by running it against a deliberate violation
before trusting a green from it.

## A rule written inside a workflow: run that step, do not copy it

The `Automated Rule Check` rules are greps in a `run:` block of `code-review.yml`, with no
script to call. `scripts/run_workflow_step.py` reads the block out of the workflow and runs
it with CI's shell. It refuses a step that needs a value only a runner has, and a `grep`
without `-P`: a failing grep inside an `if` reads as "nothing found". It runs on Linux only
for that reason.

## Semgrep: two gates, because one needs the network

CI runs the repository's rules and five registry packs in one command. In 76 red
`SAST (Semgrep)` runs from 2026-12-26 to 2026-12-30, the repository's own rules found
63 and the packs 12 (one run had both). So `semgrep` runs the own rules and
`semgrep-registry` the packs, which it downloads on every run. Offline, skip only the
second: `--skip semgrep-registry=no-network`.

## Scan by every shape a step can take

`test/test_prepare_pr_profiles.py` holds `setup[]` and the map to `ci.yml` so that CI gaining
a blocking scan fails a test rather than surfacing as a review round on a later
PR. A check written as a bare binary (`cfn-lint`, `mypy`, `flake8`) is invisible to
a `scripts/`-and-`npm run` scan, so the parity test also enumerates the **tool
names** `ci.yml` invokes and makes each one either a gate or a named exemption.

That test reads both `ci.yml` and `fast-gate.yml` (comment lines stripped), so a
NEW blocking gate added to either workflow fails it until the floor carries the
gate or names it exempt. A gate added to any OTHER blocking workflow is outside the
scan: extend the scan to that file in the same change.

Strip comment-only lines before any such scan. `ci.yml` names commands in prose as
well as running them — the Type check step's comment explains why it spells out
`npx tsc -p tsconfig.app.json` instead of going through a script — so a naive grep for
`npm run <script>` "finds" scripts no step invokes, the same trap as reading a
ratchet number out of a comment.

## A test gate runs the RELATED set; the full suite is CI's

The test gate (`related-tests`) is the most expensive entry on the floor: without a limit
its set can be the whole backend suite and the whole frontend suite. CI
shards both — the backend suite in the `backend-test` and `backend-test-windows`
matrices, the frontend suite in `frontend-test`, each split by its job's own
`SHARD_COUNT` in `.github/workflows/ci.yml` (read the file for the current split;
a count copied here goes stale) — and runs them on `refs/pull/<N>/merge`
regardless, so paying for them serially on a workstation, once per iteration of
the inner loop, buys a signal CI produces anyway — and with `-n auto` it did
so with one xdist worker per core, starving every other session on a shared box.

**The backend tests come from CI's record.** `scripts/local-gate.py` takes the newest
record of what each test uses from `test-map.yml`, keeps it in the clone and runs the tests
the diff can affect, of most files only a few
(`docs/ci/ci-and-reviews.md`, *Running only the tests a pull request can affect*). With no
record to be had (no `gh` sign-in, no network, one older than three days), on macOS or with
`--no-record` it says so and runs the related set below. The frontend always does.

`scripts/run_scoped_tests.py` never escalates to a full suite on its
own. For the surface it is asked about it runs the union of: test files in the
diff; `test_<module>.py` / `test_<module>_*.py` (vitest: `<Stem>.*.test.ts`) for
each changed module; test files that textually reference a changed file (a vitest
spec reaches a changed Python file only through its path, never its bare name);
backend test files that reference a facade offering names from a changed module (an import
flake8 keeps although unused or one listed in `__all__`, an owner-keyed name table
such as `_EXPORTS_BY_OWNER`, or a mirror or compose facade over it) and name one of
them; and,
when the OTHER surface changed, the cross-surface set `ci-surface-tests.py`
computes for CI (its `--summary` flag prints the current size). From the backend
union it then subtracts the `test/` files this platform does not collect
(`test/windows-collect-ignore.txt` on Windows, `test/macos-collect-ignore.txt` on
macOS), read through the same `platform_collect_ignore_helpers` the conftest hook
uses: every related target is an explicit pytest path, and an explicit path
bypasses `pytest_ignore_collect`, so without the subtraction a suite the list
keeps off the platform would run -- and fail -- whenever a change touched,
name-matched or referenced it. Two outcomes, and
neither is "everything":

| condition | verdict |
|---|---|
| base ref absent or unresolvable; diff or selector unreadable; a selected target could pass for an option | **exit 2** — fail closed, run nothing |
| anything else — including a `scripts/` change, a diff touching both surfaces, a broad-impact file, or a large related set | `related: N test file(s) (full suite deferred to CI)` |
| `local-gate.py --full` passed explicitly by a human | both surfaces' full suites, with bounded workers (`run_scoped_tests.py` itself has no full mode) |

**The set is cut at a CPU budget.** "Related" is not "small": `security.py` or
`session.py` is related to thousands of files, and the median pull request's set was 212
CPU minutes. `scripts/local-gate.py`, which the gate calls, orders the set by how likely
each test is to fail and keeps 20 CPU minutes of it
(`scripts/run_scoped_tests_budget.py`; testing-conventions, *Running the suite*, has the
order and what it catches). `run_scoped_tests.py --surface` keeps the same budget.

Workers: the gate runs `-n auto` and caps it by setting
`PYTEST_XDIST_AUTO_NUM_WORKERS` to `min(max(cpu_count // 3, 2), 12)` in the
subprocess environment (a tighter cap already in the environment is kept). An
explicit `-n <N>` would bypass the root `xdist_budget.py` hook's live free-memory
clamp (it still claims the flock slots shared between concurrent runs); going
through xdist's own knob keeps those and adds the gate's cap on top. A human who
wants the machine saturated runs a bare `python -m pytest` and gets the budget's
default.
`scripts/local-gate.py` is the same selection for both surfaces in one command.
Its `--tree-scans` flag adds a pre-push tier: when the diff touches anything outside
`website/`, every backend test that scans a whole tree (a ratchet or import-boundary
guard, found by `run_scoped_tests.tree_scan_targets` from how the test reads the
tree) is selected too, inside the same CPU budget, because such a guard fails on files it
never names. Some of those guards read the whole checkout or the test trees, not only `src/`, so a test-only
diff can fail one as a source change can. A change under `test/` also runs the
gates CI's leaf-test lane runs beside a test edit (`leaf_test_scope.gates_for`, the
list `leaf_test_scope.py --gates` prints for a leaf diff). It costs minutes, so run
it before a push rather than on every inner-loop pass. The floor's test
gate passes the flag, because the floor is
the run before a push: a guard it skips fails the branch in CI after every gate
passed, as `test_channel_turn_structure.py`'s pinned interface does on a new
import into the gateway facade.
For a change under `website/` the same flag adds every frontend spec that lists a
directory (node's fs directory readers, a glob, `import.meta.glob`, or a `website/`
module that uses one, found by `run_scoped_tests.frontend_tree_scan_targets`). Such a spec
reads files it never names: `settingsConfigKey.test.ts` holds every `.tsx` under
`website/src` to a baseline and imports none of them, so a panel-only diff never
selects it.
`scripts/leaf_test_scope.py` is unchanged in contract: CI consumes its verdict to
skip the matrix, so it must stay SOUND and its escalations still mean "CI runs
the full suite" — which is exactly where the full suite belongs.

`scripts/local-gate.py` does not rerun a command that already passed on the same tree.
It keeps one proof per command under `<git-dir>/local-gate-proofs/`, keyed by the tree
(HEAD plus staged, unstaged and untracked edits; `.gitignore`d files are outside it), the
argv, the working directory, a digest of the whole command environment and the tools
behind the argv (this interpreter and every package installed in it; for npm and npx also
the node they resolve to and the lockfile npm wrote for `node_modules`), and it reports
`reused, not run`. A command whose tools cannot be named always runs. A proof lasts an
hour, a failure is never kept, and a pass is kept only when the tree did not move while
the command ran. `--no-reuse` runs everything, which is the move after changing something
no package list or lockfile names (a built `dist/`, a hand edit under `node_modules`).

**The surface split is transcribed from `ci.yml`'s `changes` job, buckets and veto
alike, because that job is the authority for the question.** Its three buckets are
`frontend: website/**`, `meta: .github/** scripts/**`, and `backend: **` minus the
other two, and it disables BOTH reductions whenever `meta` is touched. An earlier
revision folded `meta` into `backend`, which is invisible until it bites:
`.github/scripts/frontend-blob-reconcile.mjs` is asserted on by
`website/src/test/frontendBlobReconcile.wireFormat.test.ts`, so a reduced frontend
run dropped that spec, and `scripts/` and `docs/` are read by several i18n and
settings specs too. Meta paths belong to neither surface and can be read from
both. Note the corollary for CI: this runner lives under `scripts/`, so a change
to it puts CI's matrix on its full, un-narrowed path. Locally it just means the
related set on both surfaces, like any other meta diff.

### Why the within-surface scan is back, and what it is NOT claiming

Running only the tests that reference what the diff touched was implemented,
reviewed six times, and removed. Nine findings came back, all real, and all one
impossibility: **a text scan cannot enumerate the ways a test can reach a
module.** The spellings found were absolute import, relative import
(`from .store import ...`), barrel re-export, in-package fixture, global vitest
setup, data-file read, cross-surface parity comparison, and documentation
contract. Nothing suggested that list was finished, and doing it soundly still
needs a real import graph (a Python AST pass and a TS resolver that follows
barrel re-exports).

What changed is not the scan's soundness but what rides on it. The removed
revision used the scan to decide which tests were SAFE TO SKIP, and a miss meant
a skipped test. This revision uses it only to decide which tests are worth
running FIRST, locally, with CI's full run on the merge ref behind it — a miss
costs one CI round trip and nothing else. That is an acceptable price for taking
an hour of a shared machine out of every iteration, and it is why every
"fall back to the full suite here" remedy from the earlier review is gone: there
is no full-suite fallback to fall back to.

The measured traps from that attempt are recorded because they are not obvious and
any future import-graph work will meet the same ones:

| trap | what went wrong |
|---|---|
| matching a module by its **bare stem** | `session` and `config` occur in nearly every test file's prose, so a one-file diff selected 621 of ~700 test files — the full suite wearing a smaller number |
| matching a broad-impact marker as a **bare substring** | `clone_setup.py` contains `setup.py`, so an ordinary module was escalated as packaging config. Markers now match on file NAME (exact, or a prefix for `tsconfig*`/`vite.config*`/`requirements*`) or on a path prefix |
| matching a data file by its **bare basename** | `kirocrew-prepare-pr/profiles/kirocrew.json` selected 38 test files that all mention `kirocrew.json` meaning Kiro Crew's own config file in a different directory |
| matching a barrel module by its stem | `store/index.ts` has **128** real consumers, while **235** specs merely contain the word `index` — simultaneously too wide and missing the right ones |
| classifying a file by **location** instead of role | `src/kiro_crew/apps/builtins` is a source tree AND a configured testpath, so "inside a root" was read as "is a test", making production modules look like helpers |
| assuming an extension makes a file **inert** | `.md` under `docs/` is prose, but `test/test_build_target_parity.py` reads `docs/`, and `.md` under `src/` is packaged skill content with contract tests. Nothing is classified inert now |
| mixing **path spaces** | `vitest` runs with `cwd=website` and needs `src/…`, while a repo-wide scan answers `website/src/…`. Handing the runner the latter fails the gate with a file-not-found that looks nothing like a test failure |
| adding `--` to **both** runners | correct for pytest; for vitest, `run -- <paths>` silently stops filtering and runs the WHOLE suite (measured: 1,474 files / 22,939 tests) while the gate still reported a narrow scope |
| keeping only the **new** side of a rename | hid the old path's disappearance, so a rename with a stale importer looked like an ordinary edit. `--no-renames` reports both endpoints |

### Rules this section leaves behind

**Roots and paths are read, never transcribed, and every hardcoded path is
asserted to exist.** The broad-impact path prefixes once had no such assertion,
and one of them — `website/src/test/setup` —
resolved to nothing at all, so the real vitest setup graph (`integration/setup.ts`
per `vite.config.ts`, plus the global MSW handlers in `integration/mocks/server.ts`
that every integration spec inherits without naming) was never treated as
broad-impact. That gap survived four review rounds because a dead path is
indistinguishable from a working one. The self-test now walks the whole tuple.

**Reuse CI's selector rather than inventing a second answer.** The cross-surface
set comes from `scripts/ci-surface-tests.py`, the same script and the same
post-processing `ci.yml` uses (strip `website/`, drop the `electron/` lane, which
runs under `node --test`). A skip would have been unsafe — a frontend-only change
can break a backend test that reads a frontend module — and a locally-invented
selector would be one more thing that can silently disagree with CI.

**Targets are validated before they reach argv.** They come from a selector's
stdout, so a file committed as `--config=evil.ini` would otherwise arrive as an
OPTION. There is no shell (argv is a list, never `shell=True`), so this is
argument injection rather than command injection, but a test runner's own flags are
quite enough to do damage. `validated_targets()` requires a plain relative path
resolving to a real file inside the runner's root.

**Narrowing un-bundles what `npm --prefix website test` ran for free.** That
script is `pretest` (jscpd) + `test:website` (vitest) + `test:electron`; the
cross-surface path runs only vitest, so **jscpd and the Electron specs are
their own map entries**. Without them they would disappear from the floor as a
side effect of a speed change.

## Cheap checks CI runs outside the full suites

Three floor entries run tests or a `.github/scripts/` check although the floor
defers the full suites, because each answers in about a minute and each was a
red that reached CI after a local gate passed:

- **Fast Gate's source-only ratchets** (`test_security_posture.py` and the others
  in its `Run the source-only ratchets` step). They read source text and ASTs, and
  the related-test runner selects them only when a diff names their subject.
  `test_prepare_pr_profiles.py` reads the file list from `fast-gate.yml`, so the
  floor cannot lag CI. It runs `-n auto` under a cap of 4 workers (`threads`) for
  the reason under *Workers* above.
- **The flake-pattern ratchet.** It resolves its own merge-base from `upstream`
  or `origin`, so a fork compares with the right base. Its `compared nothing`
  warning is an error here, as Fast Gate makes it red.
- **PR Hygiene's commit-subject check** over the commits since the merge-base,
  with the head commit's subject as `PR_TITLE`. Like CI, it runs the base tip's
  copy of the checker, so a branch that edits the checker is held to the old
  rule. The PR title is that subject, so the local run checks the text CI checks.

## A partial check beside a scan no workstation can run

CI's `Internal Content Scan` judges a change's added lines against a ruleset kept
outside this repository and fetched with credentials only CI holds
(`docs/system-specs/oss-fork-boundaries.md`), so no floor entry reproduces it. The
floor carries `scripts/check_home_folder_names.py` beside it, which refuses one shape
on the lines a change adds: a home folder named after a person, under `/home`,
`/Users` or a drive's `\Users`, its name two or more capitalised words. It is
**partial**, and every verdict it prints says so: its pass is not a prediction of the
scan's verdict, which stays CI's. A one-word home folder name, this repository's usual
placeholder in tests, passes: refusing it would stop many ordinary test changes over a
path no reader mistakes for a person's.

## Checks with no local entry point

Deliberately absent from the floor, because nothing local reproduces it: the `Internal
Content Scan`, which the home-folder check above sits beside without copying. It is named
here so its absence is a decision on the record rather than an omission. The checks CI runs from a script but no workstation
should (the render-time i18n and bench runs, the vulnerability databases) are the map's
`ci_only` entries, each with its reason.

`check_per_file_coverage.py` is a partial member of this class. Its **self-test**
is a floor gate, because the gate's own decision logic is exactly what a local
run can falsify. Its **enforcement** form is not, and cannot be: it reads the
Cobertura report that `coverage-combine` produces by merging the 3.12 shards, so
reproducing it locally means running the full backend suite under coverage and
the whole vitest suite with `--coverage` — minutes of work to re-derive a number
the PR's own CI run publishes for free. A per-file regression therefore surfaces
in Phase 3's server poll rather than Phase 2's local gate. That is an accepted
asymmetry: the failure names the offending file and its rate, so triage costs one
read, not a bisect.

## Lint Gate and Coverage Gate reds from the AI Review Hold

`ci.yml`'s `Lint Gate` fails when any AI review lane published BLOCK on the head
(`ai-block-hold.sh`), and `Coverage Gate` needs `Lint Gate`. One AI BLOCK then shows
as three reds. `pr_status.py` marks those two rows `fail: AI Review Hold` when no lint
job failed. No gate in this floor can catch them: clear the AI lane instead.

On such a head `Related tests of a held head` runs this floor's test gate with a budget
of 40 CPU minutes. A red there is a real test failure: fix it in the same push.
