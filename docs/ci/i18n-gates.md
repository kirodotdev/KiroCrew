# The i18n gate chain

The dashboard ships in thirteen languages. This doc covers the **gates**: what runs,
what can fail a PR, what only reports, and the rule that governs relaxing a
ratchet. The authoring rules (how to add a catalog key, the `src/i18n/format.ts`
seam, the glossary) live in the frontend docs under `website/`.

Run the static and catalog chain locally before pushing (the Vitest-only guards
and browser render gate run separately, as shown below):

```bash
cd website && npm run i18n:check
```

## Where each gate runs in CI

| CI job | Step | What it runs |
|---|---|---|
| `frontend-ratchets` | Check i18n extraction, key references and plurals | `npm run i18n:check` (the runner below). This job is off `lint-gate`'s path, so an i18n failure reds the pull request without skipping the heavy matrix |
| `frontend-test` | Unit tests | `npx vitest run --coverage`, sharded across a matrix with each shard's coverage merged by `frontend-coverage-merge`; it includes the diff-scoped `localeFormatting.test.ts` gates and the catalog duplicate-key guard `duplicateKeys.test.ts` (see below) |
| `i18n-render` | Render every surface under en-XA, head vs base | `npm run i18n:render` (`scripts/check-i18n-render.mjs --build`) |

The render gate is its own job (`i18n Render Gate (en-XA, head vs base)`), on the
default-size Linux runner, path-filtered like `frontend-lint` and
`frontend-ratchets` (skipped on a
backend-only diff). It needs no gateway, no token and no backend: it serves the
build over loopback and answers every `/api/**` call from fixtures, and the
Chromium it installs is the same exact-version cached download the `e2e` job
makes. It is not a lane of the `e2e` job because it cannot share that job's CPU:
two DEV builds plus a Chromium render of every surface for two trees is about
13 minutes on a hosted 4-vCPU runner (the runner a fork PR gets), and run
alongside the 330-spec Playwright suite it pushed the suite past its 1020 s
ceiling on 27% of fork-PR runs, against 2.5% on the fleet's large instance.

## `npm run i18n:check` is a RUNNER, not an `&&` chain

`scripts/i18n-check.mjs` spawns the scripts named in
`scripts/lib/i18n-gate-table.mjs`, keeps every byte of their output, then reports
every check they contain in one table.

An `&&` chain short-circuits. With this many checks that means a PR only ever learns
about its **first** failure, fixes it, pushes, waits for another full frontend-ratchets
round, and discovers the next — one round per check, over independent
measurements of the same tree. The runner reports all of them once, and folds each
script's raw output into its own collapsed CI group so nothing is lost.

Two structural properties of the runner:

- **The verdict is a pure function over plain data**, in
  `scripts/lib/i18n-gate-table.mjs` (`resolveRows` + `verdict`), not inline in the
  runner. That is so the exit code is unit-testable rather than discovered in CI.
  The pinned invariant is: **a non-zero child always fails the run**, whatever the
  rows say. Row states exist for ATTRIBUTION (telling the author which check to
  look at), never for deciding whether the step passes. The first version decided
  by "some row is FAIL" and exited 0 while a script had crashed, because every row
  it owned had been classified as an unknown.
- **A script that cannot run is exit 2, not a finding.** A spawn error, a signal
  kill, or a stdout-buffer overflow means the table would be built from truncated
  text a regex might read as a pass, so the runner bails out instead. The same goes
  for a script still running after five minutes (`SCRIPT_TIMEOUT_MS` in
  `scripts/lib/i18n-run-script.mjs`; the slowest takes about a minute): it is killed
  and its `FATAL` line names it, so a hung script ends the step within minutes
  instead of holding it silent until the job's 20-minute cap.
  Symmetrically, a script that exits 0 while printing nothing a row recognises is
  `MISSING` and **fails** the step: a check that quietly stopped measuring is the
  defect the runner exists to remove.

The `--check` flag on the two codemods is deliberately not `--dry-run`: dry-run
reports and exits 0, which would make the step decorative. An unrecognised flag
makes `i18n-codemod.mjs` refuse to run rather than fall through to its
destructive conversion path. `i18n-plural-codemod.mjs` reads only `--check` and
does not reject other flags; that gap is tracked. CI always passes `--check`, so
the gate itself is unaffected.

## The table

The rows are the checks declared in `scripts/lib/i18n-gate-table.mjs`, which is the
one place that decides both the table and the exit code — a number written here
instead would drift the moment a check is added. The split is by the only question an
author
has: **is this mine to fix?** A `diff`-scoped finding is on a line this branch
wrote or in a file it touched. A `repo`-scoped finding is a whole-repo measurement
the branch may simply have inherited.

| Check | Scope | Enforcement | Catches |
|---|---|---|---|
| `[added-lines]` | diff | zero tolerance | a user-visible literal on a line THIS BRANCH WROTE |
| `[vs-base]` | diff | zero tolerance | a file you touched holds more untranslated strings than at the base |
| `[unit-added-lines]` | diff | zero tolerance | a number+unit literal on a line this branch wrote. Runs as a script, not a vitest test: it parses the whole in-scope tree with the TypeScript compiler, so its cost scales with the repo and it outgrew the suite's per-test budget under coverage instrumentation |
| `[unit-vs-base]` | diff | zero tolerance | a file you touched gained number+unit literals relative to the base |
| `[source-strings]` | diff | zero tolerance | badly shaped copy among only the English keys your branch adds |
| `[changed-values]` | diff | zero tolerance | catalog QA over every value the branch added or changed, all languages |
| `[changed-passthrough]` | diff | zero tolerance | a catalog value the branch added or changed that still reads as English. Separate from `changed-values` although one script hosts both: "you left this in English" and "your quotes do not pair" are different work, and one shared count would mean two things |
| `[key-refs]` | repo | hard zero | a `t('key')` naming a key that does not exist |
| `[plurals]` | repo | hard zero | an i18nT-adjacent plural suffix concatenated outside the translation call |
| `[plurals-hardcoded]` | repo | ceiling — fails on growth | the same plural glue with NO `i18nT` in it — template-literal glue, JSX-text glue, string concatenation, or a whole-word ternary |
| `[pseudolocale]` | repo | hard zero | `en-XA.json` stale relative to its generator |
| `[dnt]` | repo | hard zero | a do-not-translate term respelt in a shipped catalog |
| `[manifest-sync]` | repo | hard zero | a built-in `app.json` string and its `en.json` value stopped matching |
| `[unit-ceiling]` | repo | report only | the un-migrated number+unit backlog against its stored baseline |
| `[dynamic-keys]` | repo | report only | a call site whose key cannot be resolved statically |
| `[extractable]` | repo | report only | a literal in markup the codemod could have extracted |
| `[untranslated]` | repo | report only | per-file ceilings over the frozen untranslated debt |
| `[allcaps]` | repo | report only | untranslated strings inside ALL-CAPS module constants |
| `[untranslated-passthrough]` | repo | report only | the per-locale backfill worklist of catalog values still reading as English. Deliberately carries NO ceiling, unlike every other report-only row: `changed-passthrough` already refuses growth where it is introduced, so a stored total would buy nothing and add a file to update and a way for two branches to conflict over a count |

### Only three kinds of check can fail the step

1. **A diff-scoped one.** A finding on a line you wrote is yours and there is no
   number to raise.
2. **A whole-repo HARD ZERO.** A hard zero has no ceiling to inherit, so a new one
   is always somebody's diff. `[key-refs]` is necessarily whole-repo: a reference
   and its catalog entry are edited independently, so a catalog-only rename dangles
   references in files the PR never opens. It also needs no base ref, so it cannot
   skip itself. The user-visible symptom it prevents is a raw dotted key rendered
   into the UI, because a missing key is returned as its own fallback.
3. **A whole-repo CEILING that fails only on growth.** `[plurals-hardcoded]` is the
   one check of this kind, and it exists because the class it counts cannot be a
   hard zero (the frozen sites need manual conversion, so a hard zero would have
   failed on arrival and been disabled) and was invisible to the gate entirely —
   the hard-zero tier keys on an adjacent `i18nT` call, so a fully hardcoded
   literal reported zero to it and the class regrew silently. The detector
   (`website/scripts/lib/hardcoded-plural.mjs`) covers four spellings of the
   defect, each in all three comparison forms (`> 1`, `!== 1`, inverted `=== 1`),
   whitespace- and quote-tolerant:

   - **template-literal glue** — `` `${n} noun${n > 1 ? 's' : ''}` ``
   - **JSX-text glue** — `{n} noun{n > 1 ? 's' : ''}` with no `i18nT`
   - **string concatenation** — `'noun' + (n > 1 ? 's' : '')`
   - **whole-word ternary** — `n === 1 ? 'line' : 'lines'`, where the plural arm
     must be the `s`-suffixed (or `y`→`ies`) form of the singular arm, so a
     ternary choosing two unrelated words never counts as a plural pair

   Spellings it does NOT cover, named so a miss is triaged as a known gap rather
   than a malfunction: a JSX-text match never crosses a tag boundary
   (`<b>{n}</b> noun{…}` is unseen), the concat and template spellings require
   the noun to be literal text (glue onto a variable or a call result is
   unseen), a whole-word pair with irregular morphology
   (`'child' : 'children'`) or multi-word arms is unseen, and any expression
   containing braces defeats the lexical patterns. The ceiling is
   pinned at `HARDCODED_CEILING` in `website/scripts/i18n-plural-codemod.mjs` and
   ratchets DOWN as sites are converted. What keeps it out of the stored-total
   trap below: it is pinned at the frozen debt's worst point, so main crosses it
   only when a PR adds a site — unlike the `[untranslated]`/`[allcaps]` totals,
   which move whenever any counted file changes. Lowering the constant after a
   conversion is suggested on every run but optional, for the same recorded
   reason as `[extractable]`'s `--baseline`: forcing every improving branch to
   edit one shared line makes it a merge conflict between all of them. The cost
   of that choice is bounded and accepted — a site re-added inside unclaimed
   slack rides free until the constant is tightened. A failure prints every site
   with `file:line`, so a red always names lines an author can check against
   their own diff.

Everything else is **report only**. A stored whole-repo total is written by
whichever branch measured it last, so another branch can push it past its number
without touching your files, and then the failure names no diff anyone can fix.
That is not theoretical: a main-branch count sat above its own freshly-set ceiling
within minutes, and every open PR inherited the red. The worst case failed when a
file **improved**, so fixing something broke CI until a new count was committed to
a file every branch shares.

The numbers are still measured and still printed on every run, because they are
how the remediation gets planned. They just do not gate.

## Diff-scoped gates need a base commit

The diff-scoped checks read the branch against a base ref, supplied as
`I18N_BASE_REF`:

- On a pull request it is `github.event.pull_request.base.sha`, the commit the
  **merge ref** was computed against. NOT `origin/<base.ref>`: the branch tip is a
  moving target measured at step time while the checked-out tree is a snapshot from
  job start, so anything that lands on main in between appears only on the base
  side and is charged to every PR running in that window. `base.sha` makes the two
  sides consistent by construction.
- On a merge group it is `github.event.merge_group.base_sha`, the commit the
  queued group was built on.
- On a push to main it is `github.event.before`, the commit the push replaced, so
  a merge that only breaks in combination with another merge is still charged to a
  diff.

`actions/checkout` fetches depth 1, so the base is not present and a `git show`
against it would fail. `.github/scripts/resolve-i18n-base.sh` fetches exactly that
one ref, and the three call sites `|| exit 1` on it. It fetches at depth 1 only when
the checkout is already shallow, so a full clone (a local run, or a `fetch-depth: 0`
job such as `frontend-ratchets`) and the worktrees sharing it keep their full history.
On a `pull_request` run whose checkout is GitHub's test merge commit (its second
parent is the PR head), the script measures from that commit's first parent instead
of the `pull_request.base.sha` it was handed. A re-run keeps the event's base while
the merge commit is built on the current base branch, and with no merge-base at
depth 1 the gates would otherwise charge every base-branch change in between to the
PR.
The local form measures from the merge-base, as the local gate does:
`I18N_BASE_REF="$(.github/scripts/resolve-i18n-base.sh "$(git merge-base HEAD origin/main)")"`.

**A gate that cannot run must fail, not pass.** `check-source-strings.mjs` skips
itself and exits 0 when the base ref is unreadable, so a failed fetch would otherwise sail
past the step with a printed "OK: skipped" while the new-key gate is silently
disabled for the whole PR. An unavailable base ref is a CI problem to fix, not a
reason to stop checking. The render scanner and the diff-scoped vitest gates exit
non-zero on an unresolvable configured ref for the same reason.

A bare local run normally has no `I18N_BASE_REF`, and the table says so
(`NOT RUN: no base commit supplied`) rather than accusing the diff-scoped checks
of having stopped measuring. `scripts/local-gate.py` sets it to the merge-base with
its `--base` when the caller has not, because the `[changed-values]` style tests
skip themselves green without it and a local gate run would otherwise pass a
catalog value CI then fails.

## Why a separate ESLint invocation

`eslint.i18n.config.js` is a deliberately separate ESLint run with
`--no-inline-config`, so an i18n finding cannot be silenced with an inline comment.
`eslint.i18n.strict.config.js` is the config the diff-scoped gates use;
`check-i18n-strings.mjs` drives it as a second invocation.

Keeping it separate also keeps the budgets meaningful. `no-literal-string` at
`mode: 'all'` reports thousands of findings, and folding those into
`frontend-lint`'s general `--max-warnings` budget would make an i18n regression
indistinguishable from a new `no-explicit-any`.

Do not treat a green chain as proof of coverage. `eslint.i18n.config.js` names its
own false-negative classes inline, beside the shape regexes that cause them:
single-word copy (`'saved'`, `'done'`), prose containing a hyphen or a digit
(`'read-only mode'`, `'2 items'`), a bare Tailwind-utility pair with no hyphen, and
snake_case copy. A shape that excludes Tailwind class strings cannot also catch
those. `mode: 'all'` is used rather than a narrower mode for the same reason: a
narrower mode does not report fewer false positives, it reports fewer findings of
every kind.

## The ratchet rule

**A ratchet may only be upward-only if a DIFF-SCOPED gate covers the same
defect.**

A frozen count says "this much debt is tolerated". It cannot tell "one fixed" from
"one fixed and one broken". So a count is allowed to stop failing on improvement
only when something else fails on the regression regardless of the count, and that
something has to be anchored to the diff, because a gate anchored to a committed
number can always be re-snapshotted past.

Two corollaries:

- **Never re-snapshot a ledger just because your change improved it.** Leaving it
  alone is correct and it keeps the file from conflicting with every other branch
  in flight.
- **Keep a relaxed ceiling tight against its live count.** Upward-only means an
  improving branch never has to edit the number, so tightening costs one line once,
  and each relaxed gate reports its own decrease so drift shows up in CI output
  instead of being discovered later. Slack in a ceiling is slack a merge-conflict
  resolution can spend.

**The goal for every number on either list is zero.** That is what makes an
upward-only ceiling a convergence rather than a loosening: at 0 there is nothing
left to decrease, so "only an increase fails" IS the strict gate, and the ledger
can be deleted.

Why this rule exists rather than full bidirectional ratchets: each number lives in
a single generated ledger, so demanding that every improving branch re-snapshot it
made the ledger conflict between branches whose source edits were disjoint, and
made every merge to main invalidate the number in every other open branch. It also
did not achieve what it looked like, because the bypass was one `--update` flag: a
commit shipped a new app with 113 untranslated strings while moving the total
upward, green, under the fully bidirectional gate. That same commit fails
`[added-lines]` today, so moving enforcement to the diff was a net tightening.

A few ratchets stay **exact in both directions** because no diff-scoped check can
replace an AST-counted site: improving one of those requires lowering its number in
the same change. Being exact, they break on unrelated drift in main, so expect to
re-measure when you rebase. If you add a diff-scoped gate covering one of them, it
may be relaxed.

### The rule covers an inline ceiling too, not just the generated ledger

A `toBeLessThanOrEqual(N)` written straight into a style test is the same shape as a
ledger entry and is bound by the same rule: it needs a diff-scoped companion over the
same defect. Without one it is strictly worse than the ledger, because nothing
re-snapshots it, so the violations pile up silently until the count crosses — and the
run that finally reds is some unrelated branch's, whose own diff contains nothing to
fix.

`bnStyle.test.ts`'s numerals ceiling was exactly that, and it collected the bill:
two values carrying Bengali digits landed in separate PRs, the second crossed the
ceiling of 8, and the next CI round took **every open pull request's Frontend Tests
shard red at once**, naming a key none of their authors had touched. The register
check (§5) in the same file already had the right shape, so the fix was to give the
numerals rule the same one: the values the branch itself wrote are held at zero and the
failure names the key and its owner. Once the inherited values were converted, the
ceiling itself went to zero, so the catalog-wide check now fails on any Bengali digit.

So when you add or relax an inline ceiling, add the `[changed-values]` half in the
same change. A ceiling with no diff-scoped companion is not a lenient gate, it is a
gate that bills a stranger.

## The render-time gate: what a source scan structurally cannot see

Every check above reads **source** (an ESLint pass over `src`) or **catalog JSON**.
Three defect classes are invisible to all of them, by construction and not by
oversight:

| Defect | Why the static checks miss it |
|---|---|
| a string that was never extracted | it is ordinary TypeScript; a template literal assembling a duration reads as arithmetic |
| a sentence assembled from several keys | it is several *correct* translation calls; only the rendered line shows the seam |
| English in `title` / `aria-label` / `placeholder` | attribute text never enters the text flow, so nothing that walks prose sees it |

`npm run i18n:render` renders the real built SPA under the **`en-XA` pseudolocale**,
where the generator has already guaranteed the two properties the whole check rests
on: every catalog value is wrapped in `[` … `]`, and every ASCII letter outside a
preserved region is accented. So inside one inline run, a `]…[` seam **is** a
surviving concatenation, and plain Latin **is** text that never reached a catalog.

An explicit `group`, `tablist`, `radiogroup` or `toolbar` ends its parent's inline
run. Its contents are still scanned independently, including hardcoded labels,
attributes and multiple catalog units inside one control. Ungrouped inline-flex
content does not receive this boundary. Use these roles for actual control groups;
they do not exempt text from translation checks.

A `hidden` element is not page text. As a child it ends the run; nested inside an
inline child, such as a `HoverTip` description copy, it is left out of that child's
text, so two controls' hints never read as one spliced sentence. Such a copy, listed
by its control's `aria-describedby`, is how an in-page hint stands in for a `title`
inside the desktop window's drag band ([desktop-app](../build/desktop-app.md)), so
it is treated as one: the attribute pass grades its words, and the layout check
counts a clipped label inside that control as reachable in full.

Locale-formatted machine timestamps may use a semantic `<time dateTime="...">`
with `data-i18n-opaque` around only the formatted value. Keep surrounding labels
in the catalog and keep active-locale formatting. Memory record fixture keys,
like other visible fixture values, use digit-shaped identifiers.

Eight things to know before touching it:

1. **It builds its own bundle with `NODE_ENV=development`.** `en-XA` is DEV-only in
   three independent places, all keyed on `import.meta.env.DEV`. `vite build --mode
   development` is not enough, because Vite derives DEV from `NODE_ENV`, not from
   `--mode`. Get this wrong and the gate does not fail: it renders English and
   passes. `assertPseudoActive()` exists so that can never be silent. It checks
   every surface, because each is a fresh page load and the app renders English
   when the catalog chunk outlasts `CATALOG_LOAD_TIMEOUT_MS`: such a surface loads
   once more, and a second English render is exit 2. Before it builds a tree it
   runs that tree's own `gen-ui-index.mjs` into the `.cache` the build reads, so
   each bundle carries the auto stamps of the text it compiles. A manifest left by
   an earlier `npm run build` describes the text as it was then, and the stamp
   plugin fails a build on any stamped file edited since.
2. **A crashed surface is exit 2, not findings.** A wrong-shaped fixture makes the
   error boundary replace the panel with its own English message, and a naive scan
   would report that as untranslated copy. Any uncaught page error aborts the run.
3. **DNT integrity runs only in real locales.** The pseudolocale accents
   do-not-translate terms too, so asserting them under `en-XA` would report every
   one as mangled. Catalog-value comparison (`[dnt]` in the chain above) covers all
   shipped locales instead, at no render cost.
4. **`[vs-base]` decides the run; the debt record decides only when there is no
   base.** The gate renders the BASE commit with the same scanner and fails on any
   per-surface increase, reading no committed number, so there is nothing to
   re-snapshot and nothing to absorb a regression with. `src/i18n/render-baseline.json`
   is a debt record, printed above and below reality alike. It decides a run in
   exactly one case: a run with no base commit, where it is all that is left and the
   alternative is exiting 0 having checked nothing. `scripts/lib/render-verdict.mjs`'s
   `totalIsFallback` is that flag, and it is deliberately NOT set by the three
   opt-outs (`--no-vs-base`, `--surface`/`--locale`, `--update`), which asked for a
   report and keep getting one.
5. **Fixture values are digit-shaped, except where the fixture IS the subject.**
   Anything word-shaped in the fixture overrides renders into the page and is
   indistinguishable from untranslated product copy, so boot payloads use
   `'0001'`-style placeholders. The deliberate exception is app-manifest metadata
   (`displayName`, `description`, `highlights[]`, `tags[]`), which the App Store
   components interpolate raw: bare Latin at those nodes is the finding, and a digit
   placeholder would render the surface while hiding the defect it exists to show.
   Read those numbers as a fixed structural probe, not as the size of the debt,
   because the scanner counts per word.
6. **Fetched content must be ready before it is measured.** The App Details
   surface waits for its fixture description to mount before its existing settle
   interval. The shell alone exceeds the generic text-volume check while the
   manifest requests are pending; comparing that loading state with the populated
   body would report different findings for identical code. A missing readiness
   marker fails the run instead of silently measuring less content.
7. **A new query-param panel has no old panel to measure.** A surface may declare
   its required `sourceFile`, relative to `website/`. If both the source file and
   the surface registration are absent from the exported base, the base sweep
   omits that panel and its findings are compared against zero. HEAD still renders
   it and must satisfy `readyText`; a missing declared HEAD source fails the run.
   Newly registered panels whose implementation already existed remain measured
   on the base. This prevents waiting for member-memory content on an older
   overview page that keeps the query URL but cannot render that panel.
8. **A merged page is measured against the pages it replaced.** A surface may
   declare `baseUrls` in `website/scripts/lib/i18n-surfaces.mjs`. The base sweep
   then renders each listed URL instead of the surface's own, and sums the
   findings under the surface's id, so both the per-surface count and the list of
   added findings compare the new page with its old pages. HEAD still renders
   only `url`. Without it the base is measured at the new address, which on the
   base draws some other page, and debt that only moved reads as added.
   `expandBaseUrls()` refuses a URL counted for two surfaces, and the run exits 2
   when a listed URL redirects on the base. Assign each old page to the one
   surface that took most of its content, and leave a surface unmapped when no
   old page belongs to it. Unmapped is the stricter choice.

Known limits of the render gate, named rather than papered over:

- **A PR whose base is neither `main` nor a release branch never runs `ci.yml`
  at all** unless it is in a GitHub-native stack, because `pull_request:
  branches: [main, "release/**"]` filters on the base branch (on a native stack,
  the stack's trunk). A hand-made stacked PR (base set to another branch, no
  native stack) gets no render gate until it is retargeted.
- **`main` verdicts are sampled, not per-commit, on a push the merge queue did
  not land** (`MERGE_QUEUE_ENABLED` not `'true'`, or a push by anyone but
  `github-merge-queue[bot]`). The concurrency group permits one pending run and
  GitHub evicts it when a newer one queues, so a commit whose run was evicted has
  its delta fall between two `github.event.before` boundaries and is never
  diffed. With the merge
  queue on, each merge group is diffed against its own `base_sha` before it lands.
- **Truncation measurement is not fully deterministic.** It compares a measured
  truncation ratio against a budget, so a label within roughly 10% of its budget can
  flip between runs as font metrics settle. Re-run before chasing a `[vs-base]`
  failure on that signature alone, and if a label is genuinely near its budget,
  widen the container rather than the budget.
- **`[vs-base]` is blind to dependency drift by construction.** The base bundle
  symlinks HEAD's `node_modules` rather than installing the base's, so a lockfile
  bump is measured with the new dependency set on both sides.

## The one uncovered population

`[dynamic-keys]`. The other three report-only demotions handed their population to
`[added-lines]`, which counts untranslated *literals*. A dynamic site (a
translation call whose key is a variable) has no literal to count, so
`[added-lines]` cannot see it, and `[key-refs]` is static-only by construction:
the whole point of the dynamic ledger is that those sites are the ones it cannot
verify. The only residual cover is the render gate's `[vs-base]` under `en-XA`, and
only for surfaces its harness actually mounts. Closing it needs a base-ref-anchored
per-file dynamic-site diff, the same shape as `[vs-base]`.

## Backend prose the UI matches: `backendPhrases.json`

Some backend text is not copy the UI renders but a phrase it must match
verbatim, such as the opening words of a backend error. Such phrases live in
`website/src/lib/backendPhrases.json`, and the TypeScript reads them from there.
A literal in a `.ts`/`.tsx` file would be counted by `[added-lines]` as
untranslated user copy; the JSON file is outside that scan. The queued-reason
`NEVER_STARTED_PREFIX` in
[../system-specs/modules/subagent.md](../system-specs/modules/subagent.md) is the
worked example.

## Catalog duplicate keys (`duplicateKeys.test.ts`)

Runs in `frontend-test`, outside the `i18n:check` runner above, because it is a
plain vitest assertion over the catalog files rather than a diff-scoped gate.

The same job also runs `src/i18n/destructiveConfirm.test.ts`, which is the
convention detector for quoted operands on destructive confirms: every
`confirm` key that interpolates a placeholder is swept in and must quote its
operand, unless it has an explicit key exemption or interpolates only names in
`EXEMPT_CONFIRM_PLACEHOLDER_NAMES`. A brand-new confirm with a bare `{{name}}`
fails that test with no edit to the test; the hand list
`QUOTED_OPERAND_CONFIRM_KEYS` holds only prompts whose key names the sweep
cannot match.

It fails on any key defined **twice inside one object** in any
`src/i18n/locales/*.json`. Every catalog on disk is covered, so adding a language
needs no edit.

Why it exists: `ja.json` once carried eleven such keys in
`components.kiroPrerequisiteGate`. `JSON.parse` keeps the LAST occurrence, so the
earlier value was dead weight no reader ever saw — and the file could not be
safely round-tripped, because any tool that reserialised it silently DROPPED the
shadowed translations. That is exactly how they were eventually removed: as an
incidental side effect of an unrelated feature PR, with eleven Japanese strings
changing value inside a diff nobody was reviewing for translation content.

Two properties make it work, and both are asserted directly in the same file:

- It scans **raw text**, not `JSON.parse` output. Parsing collapses duplicates
  before any reviver runs, so a parse-based check passes on a broken catalog.
- It compares keys by their **decoded** value, because `"n\u0061me"` and
  `"name"` are the same key per ECMA-404. A byte-wise comparison would call them
  distinct and wave a real duplicate through.

