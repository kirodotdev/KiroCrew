# Frontend testing

Three automated test layers cover the dashboard. Component stories are a separate
visual review surface. Pick the cheapest surface that can actually observe the thing
you changed.

| Surface | Runner | Environment | Lives in |
|---|---|---|---|
| Unit and integration | vitest | `happy-dom`, network mocked by MSW | `integration/**/*.test.{ts,tsx}`, `src/**/*.test.{ts,tsx}` |
| Browser end-to-end | Playwright | real Chromium against a real gateway | `playwright/*.spec.ts` |
| Desktop shell | node:test | Node, no DOM | `electron/test/`, `electron/mochi/test/` |
| Component stories | Storybook | real Chromium, no gateway, every shipped theme | `src/**/*.stories.tsx`, config in `.storybook/` |

## Commands

```bash
npx vitest run <files>    # the specs you name: what to run while you work
npm run test              # CI's job: the full website suite + test:electron, jscpd first
npm run test:website      # CI's job: vitest run --coverage over every spec
npm run test:integration  # vitest run integration/   (the MSW suite only)
npm run test:watch        # vitest, watch mode
npm run test:electron     # the Electron node:test suite
npx playwright install chromium  # one-time E2E browser setup
npm run test:playwright   # playwright test --headed --workers=1
npm run test:playwright:headless
npm run storybook         # component stories on http://127.0.0.1:6006 (loopback only)
npm run build-storybook   # static build into storybook-static/ (gitignored)
npx tsc -p tsconfig.app.json   # the real type check
```

The full suite takes tens of CPU minutes and gigabytes of memory, so CI runs it. The
[gate before you commit](../../AGENTS.md#the-gate-before-you-commit) runs the specs related
to your diff, the type check, eslint and the bundle budgets.

One trap worth knowing before you trust a green run:

- **`npm test` is wider than it looks.** It runs the Electron suite as well as the
  website suite, and the `pretest` hook runs a jscpd duplication check first, so
  `npm test` can fail on copy-paste before a single test executes.
- **One vitest spec needs Python.** `src/test/releasesFixtures.feedNotes.test.ts`
  runs `scripts/feed_release_notes.py`, so `python3` (or `PYTHON=<interpreter>`)
  must be on PATH.

## Choosing a layer

Reach for **vitest + MSW** by default: it is the fastest loop, and mocking at the
network boundary lets a test drive real components through real state. Use it for
component behavior, hooks, reducers, rendering, and anything you can assert from the
DOM.

Reach for **Playwright** only when the thing under test cannot exist without a real
browser and a real backend: navigation across routes, WebSocket lifecycle, iframe
and cross-origin behavior, file downloads, or a flow whose bug only appears once
real latency is involved. Every Playwright spec costs orders of magnitude more wall
clock than a vitest test, so a spec that could have been a vitest test is a
regression in suite speed.

Reach for the **Electron suite** for main-process code: window and menu wiring,
remote-host token resolution, and the launcher.

Reach for a **story** when the question is how a shared primitive LOOKS or behaves
in isolation — a variant matrix, a controlled component driven by hand, a Framer
Motion transition, or the same component under all shipped themes. Stories run in
a real browser with the real `src/index.css`, so they show what `happy-dom` cannot
(layout, animation, token resolution); the `theme` toolbar entry paints
`data-theme` + `data-mode` exactly as `applyTheme` in `useTheme.tsx` does, one
entry per theme × mode. They are not a test layer on their own yet: nothing in CI
renders them, so a story is a review surface and a place to reproduce a visual
bug, not proof of anything. A story file is development-only — it is excluded from
coverage, jscpd, and the hardcoded-string gate the same way a test file is, and
the production bundle never imports it.

Stories live in `src/stories/`, one file per component, rather than beside
`ui.tsx`, because that file is a barrel of two dozen primitives and one story file
per barrel would collide on title. A shared primitive's story is titled
`'Primitives/<Name>'`; the other stories group by surface (`Chat/`, `App Store/`,
`AppSdk/`, `Evidence/`). Seven primitives have a story; the rest do not, and
nothing requires one yet. Whether
every shared primitive must carry a story is decided by the change that makes CI
render them — a requirement the tree does not meet has no gate behind it, so it is
not stated here until it can be enforced.

## MSW mocking

The vitest run loads `integration/setup.ts`, which installs the MSW server from
`integration/mocks/server.ts`. Handlers there define the gateway's HTTP surface, so
a component under test talks to a realistic API without a gateway running.

When a test fails with an unhandled request, the fix is almost always a missing
handler rather than a change to the component: add the endpoint to the mock server.

## What a `setupFiles` entry costs

`isolate: true` clears each worker's module registry between files, so vitest
re-fetches `integration/setup.ts` and its whole module graph **once per test
FILE**, and there are thousands of test files. The total can exceed the cost of
running the tests.
Reaching all 14 locale catalogs from it cost more in setup than the whole suite
spent running tests; owning them elsewhere is where the numbers below come from.

Measured back to back on one host at `maxWorkers: 3`, same `node_modules`, both
runs green:

| | all 14 in the setup graph | English only |
|---|---|---|
| wall | 1166.5s | **822.2s** (1.42x, -29.5%) |
| setup | 1363.5s | **371.6s** (3.67x less) |
| tests | 873.5s | 817.8s |
| setup as a share of the tests phase | 1.56x | 0.45x |

Quote the ratio rather than the wall clock: the absolute number moves with
`maxWorkers` and host load, and an earlier pair on a quieter host read 17m06s ->
11m30s for the same change.

**The cost is the per-module round trip, not the bytes.** Parsing all 14 catalogs
measures 32 ms and compiling them 1.5 ms, against ~690 ms per file of measured
saving — what is expensive is 14 vite-node module fetches crossing the fork IPC
channel, repeated per file. So the lever is always *fewer modules in the graph*;
making the same modules cheaper to parse buys nothing, which is why Vite's
`json.stringify` (on by default above 10 KB) does not help. Count modules, not
kilobytes, when you judge a setup import.

The test path is also heavier than the production bundle: `en-XA.json` is a
multi-MiB generated catalog, regenerated on every English edit, and DEV-only, and `import.meta.env.DEV` is true under vitest, so it loads here and
is dropped from a release build.

That is why `src/i18n/index.ts` imports **English only** (a small fraction of the
authored catalog bytes), `src/i18n/catalogs.ts` owns every catalog import, and
`src/i18n/all.ts` is the entry that registers them all. The browser boots through
`src/i18n/lazy.ts` instead, which fetches one non-English catalog on demand. Three
rules hold that split in place:

- **No non-English catalog import in `src/i18n/index.ts`** — that is the module
  `integration/setup.ts` and ~600 components import.
- **No all-catalogs import in `integration/setup.ts`**: neither `src/i18n/all` nor
  `src/i18n/catalogs`, and not transitively through a helper it pulls in.
- **A page entry point imports `initI18n` from `src/i18n/lazy` or `src/i18n/all`**,
  never from `src/i18n/index`. Both export the same signature so `tsc` accepts either, but
  through the English-only module the dashboard renders English to a user who
  picked Japanese: i18next falls back, nothing throws, no key renders raw.

`src/test/i18nAllLanguagesEntry.test.ts` gates all three by scanning the static
import graph, because none of them changes a test result on its own.

A test that needs a language other than English imports `src/i18n/all`; a test that
audits the whole catalog set imports `CATALOGS` from `src/i18n/catalogs`. Either way
a single file pays the load. `t()` is synchronous on every path: the lazy entry
registers a catalog before anything renders in its language.

Weigh anything else you put in the setup graph the same way: multiply it by the
file count first.

## Playwright: how it actually runs

The config is `playwright.config.ts`. The full table of its choices — including
`locale: 'en-US'`, which is a real dependency (most specs assert English prose,
the harness storage state carries no `mc-lang`, so a `zh-*` runner renders the
zh-CN catalog and fails them) — is in
[../../docs/ci/e2e-gate.md](../../docs/ci/e2e-gate.md#the-gateway-must-already-be-running-webserver-is-not-configured).

The one thing to know locally: **Playwright starts nothing.** `webServer` is
`undefined`, so a gateway must already be listening on `baseURL`
(`http://localhost:5476` unless `PLAYWRIGHT_BASE_URL` overrides it), or every spec
fails on connection refused.

**In CI these specs run through the backend gate, not through npm.**
`python setup.py test_e2e` boots a real gateway wired to a packaged fake ACP
backend and shells this suite against it, entirely offline. That is the harness to
match when you are debugging a CI-only failure. Offline includes the app store:
the harness gateway runs with `KIROCREW_SKIP_APP_STORE_FETCH=1`, so Discover
renders the bundled seed, not the live catalog, and a spec's verdict never waits
on the CDN. A gateway you start by hand for a local run does not set it.

## Render benchmark

`npm run bench:render` builds the SPA with react-dom/profiling into
`node_modules/.cache/kc-perf/dist` and runs `scripts/bench-render.mjs` against it,
gateway-free. Four scenarios replay seeded websocket traffic into a 222-session
sidebar for 30 s each: `idle`, `s1x1` and `s1x5` (1 or 5 background slots running
agentic turns) and `s2` (the open chat streams a long answer). For each one it
reports React commits, component renders, store dispatches and `useAppSelector`
calls over 3 runs, and fails when one is more than 15% over its budget in
`perf-budgets.json`. Commits and renders are checked on the lowest run, since
timing can split one commit into two and a single extra commit high in the tree
re-renders hundreds of components; dispatches and selector calls on the median.
A run with more commits than the lowest prints which commit roots and
components the extra ones came from.

Counts, not milliseconds, are gated: a scenario sends the same frames every run,
so a count moves when render behaviour does. A PR that adds renders on purpose
raises the budget and says why; a PR that removes them lowers it. To see why a
component renders, pass `--why Name,Other`: the JSON report then lists each
render's cause (mount, a changed hook or selector, a context, which props
changed and whether only their identity did, or a parent re-render). Run one
scenario with `node scripts/bench-render.mjs --scenario s2 --runs 1` after the
first build; `--viewport mobile --cpu 4` approximates a phone.

The benchmark hooks into the store through `window.__kcPerfMw` (a middleware
that counts dispatches) and `window.__kcSelWrap` (a wrapper around every
`useAppSelector` selector), read in `src/store/index.ts`. Only the profiling
build defines `VITE_KC_PERF`, so other builds drop both seams.

CI runs the same command in the `bench-render` job when a diff touches
`website/src/**` or the benchmark's own files, on the `kirocrew-linux-4-core`
runner the budgets were measured on, and uploads the JSON report as the
`bench-render-report` artifact. The job is report-only for now
(`continue-on-error`): an overrun reddens its own check but blocks no merge.
Take new budgets from that report's per-run
counts, not from a local run. Commits and renders depend on the host: a slower
one batches more frames per commit and counts fewer, a faster one counts more.
So the pre-push gate leaves the benchmark to CI. To compare two local runs, pass
`--fail-on dispatches,selectorCalls`: those two follow the frames sent, so they mean the
same on any host, and commits and renders are printed as report only. A counter listed in a scenario's
`report` array varies between runs on the runner by more than the tolerance; it
is printed but never fails the job. Today that is `s1x5` selector calls, which
follow how the five streams' frames batch into dispatches, and `s2` dispatches and
selector calls.

### Typing benchmark

`node scripts/bench-typing.mjs` times keystrokes in the composer while the open
chat streams the `s2` answer, on the same profiling build and seeded world. By
default it types eight keys a second under a 4x CDP CPU throttle, which stands
in for a phone or a laptop on battery saver. The Event Timing API times each
key. `p50`, `p75` and `p95` are the time from the key press to the next paint,
and `delayP75` and `delayP95` are the time the key waited for the main thread.
`scriptMs`, `layoutMs`, `styleMs` and `taskMs` are the main thread's busy time
over the window. A `taskMs` close to the window's length means that the thread
is saturated. `--stream off` times typing alone, `--burst 10` sends the stream
in one-second bursts as a slow link does, `--editor rich` uses the
inline-markdown editor, and `--probe --why ChatInput` adds render counts. The
probe's commit walk slows the page, so take timings without it. The script
gates nothing, because timings depend on the host. Compare a base and a head
on one host with the same flags.

## CI gates

- **jscpd** duplication check: copy-pasted code fails the build.
- Coverage is emitted as cobertura XML from `test:website`.
- `npx tsc -p tsconfig.app.json` and eslint run as their own blocking steps.
- Coverage runs cap fork workers (`maxWorkers` in `vite.config.ts`) with a
  3072 MB old-space ceiling per worker. The cap leaves room for the Vitest
  coordinator, coverage maps, happy-dom state, and the operating system on a
  standard hosted runner; without it one fork per core exceeds host RAM and the
  kernel OOM-kills a worker, which surfaces as "Worker exited unexpectedly"
  even though every test passed. CI's `frontend-test` job overrides the cap
  with `--maxWorkers`, sized to its runner: cores minus one, and at most one
  fork per 1.5 GiB of RAM (3 on a hosted runner, 7 on the 8-core fleet).
- **A test file a dead fork never started is run once, on its own, and must
  pass.** With `pool: 'forks'` and `isolate: true` every test file gets a fresh
  Node process. Rarely, on Linux CI, one exits after the pool handed it a file
  but before the file was queued, with no output of its own. The shard
  then shows one unhandled error, `[vitest-pool]: Worker forks emitted error.`
  caused by `Worker exited unexpectedly`, every reported test passes, and the
  lost file is in no count (`1005 passed (1005)` for a 1006-file shard).
  What is known about it, from the Vitest 4.1.12 source:
  - The child process really ended: the error comes from the `ChildProcess`
    `exit` event, which Vitest stops listening to before it stops a worker
    itself. Neither side's RPC has a timeout (both pass `timeout: -1`), and
    Vitest's start and stop timeouts raise different errors.
  - It died before the suite's own code ran. A file enters the counts when its
    worker queues it (`onCollectStart`), and the worker does that before it
    runs `setupFiles` or imports the file.
  - The cause cannot be named yet: Vitest 4.1 drops the exit code and signal,
    and the kernel log cannot rule out a native crash, because Node re-raises
    SIGSEGV from its own handler and the kernel then logs no `segfault at`
    line. Vitest 5 puts the exit code, signal and file in the error.
  - The long pause before the error is printed is not the death. Vitest
    builds the shard's coverage (about 70 s) before it prints the summary and
    errors, on green shards as well.

  The `frontend-test` shard step recovers exactly this case and nothing else.
  `.github/scripts/frontend-lost-files.mjs` runs as an extra reporter and
  writes a run manifest: the files the pool was handed (its own sharding call),
  the files it reported, and each unhandled error's message, which the blob
  does not keep. When the shard fails, `plan` names the lost files only if
  every reported file passed, Vitest judged the run passed apart from its
  unhandled errors, every unhandled error is a worker exit, each exit lost
  exactly one file, at most two were lost, the pool is isolated forks, and no
  coverage threshold is configured. The step runs those files again with the
  shard's own flags (coverage included) into
  `blob-<shard>-<count>.recovery.json`, which joins the merge like any shard
  blob. Only when that run exits 0 does `finalize` check its blob (exactly the
  lost files, all passed, no unhandled error, coverage collected exactly when
  the shard collected it) and then drop the matching worker-exit errors from
  the shard blob; the job prints a warning naming the file. A failed re-run, a
  refused check, a file that started and then lost its worker, or any other
  failure leaves the shard red and the shard blob's errors in place, so
  `--merge-reports` fails on them as well. Two files are never recovered:
  `src/test/useGatewayPlatform.test.ts` and `src/test/useTouchedFiles.test.ts`
  each have a `.tsx` twin that the CLI's substring file filter also runs, so
  `finalize` refuses and the shard stays red. The re-run is the file's first run,
  not a retry, which is why it does not break the rule below. The job warns
  with the file's name; a file lost again and again gets its own `Flaky:` issue.
  `src/test/frontendLostFiles.test.ts` pins every refusal and runs the whole
  loop against the installed Vitest, a fork killed on its file's run request
  included, and checks that `--merge-reports` stays red after a failed re-run
  or without `finalize`. Run it after a Vitest upgrade: the pool error text and
  the blob layout it relies on are private.

Backend-side test determinism and suite-speed rules (they apply to the same CI run)
are in
[../../docs/system-specs/common/testing-conventions.md](../../docs/system-specs/common/testing-conventions.md).
The short version holds here too: never fix a flake with a rerun, a longer timeout,
or a weakened assertion. Poll for the condition you actually care about. (A file a
dead fork never started, above, has not run at all, so running it is not a rerun.)

### Two front-end gates scan the WHOLE tree, so a diff-relevance run misses them

`website/electron/test/port-owner-self-asserted-identity.test.js` requires every call
site of the two port probes, and every use of the port-verdict vocabulary, to be
declared in one of its lists; an unclassifiable site fails rather than passing. The
i18n style tests under `website/src/i18n/style/` scan the whole catalog the same way.

Neither is selected by a test run scoped to your diff, so a new probe call or a new
catalog value passes locally and reds **every open pull request** on the round after
it merges. If your change adds a port verdict, run that electron test explicitly; if
it adds a catalog value, run the style tests with `I18N_BASE_REF` set so their
diff-scoped halves actually evaluate. Registering a site is one line and the failure
message names the list it belongs in.

The general shape of this mistake, and the two other ways a deterministic gate ends
up billing a stranger, are in
[the testing spec](../../docs/system-specs/common/testing-conventions.md) under "A
gate that reds on someone else's pull request".

## Determinism: establish the state you assert on

Reset owned API mocks before reseeding per-test defaults. `vi.clearAllMocks()`
clears call history but preserves queued `mockResolvedValueOnce` and
`mockRejectedValueOnce` responses. If a test stops before consuming one, that
response can override the next test's default implementation. Call `mockReset()`
on those API mocks, then supply the next test's defaults, preserving unrelated
shared setup mocks.

Every CI-only failure this suite has produced so far reduces to one mistake: **the
test asserted against a state it did not establish**, and got away with it locally
because the component happened to be slower than the assertion. Each shard runs three
workers under coverage (`maxWorkers: 3`), so "happened to be" stops holding. Two concrete shapes to
recognize — both have shipped as red shards.

**A mounted element is not a settled state.** `findBy*` proves a node rendered, not
that the async work behind it finished. A component that renders against a fallback
prop mounts *before* the effect that sets the real value, so its query has not even
been issued yet:

```tsx
// WRONG: the editor renders against `mainFile` before the open-main effect sets
// `currentFile`, so the read query is still disabled — `mockClear` clears nothing
// and the mount-time read lands afterwards, credited to the click.
await screen.findByLabelText('editor')
api.readFile.mockClear()
await user.click(fileRow)
expect(api.readFile).not.toHaveBeenCalled()

// RIGHT: wait for the thing the assertion is actually about.
await screen.findByLabelText('editor')
await waitFor(() => expect(api.readFile).toHaveBeenCalled())
api.readFile.mockClear()
```

Put that wait in the file's shared `…Ready()` helper rather than in the one test
that tripped over it: the barrier is wrong for every test using it, and the next
one to notice will be another red shard.

**A default DOM value the component overwrites is not a fixture.** If production
code writes `scrollTop`, `value`, or `open` on a timer or in an effect, a test that
relies on the initial value is racing it — and losing the race is silent, because
the state just reads as "already correct" and the branch under test never runs:

```tsx
// WRONG: the panel re-pins the scroller on 50/150/300ms timers after history
// lands. Once one has fired, this scroll reads as "already at the bottom" and the
// pill never renders — a `findByRole` timeout with no hint why.
fireEvent.scroll(scroller)

// STILL WRONG: a plain write is itself racing the same timers — one that runs
// after it puts the value right back.
scroller.scrollTop = 0
fireEvent.scroll(scroller)

// RIGHT: park it with an own accessor, so every read reports the parked value
// and the component's own writes are swallowed. The setter must exist: a
// getter-only property makes the component's strict-mode write throw instead.
Object.defineProperty(scroller, 'scrollTop', {
  configurable: true, get: () => 500, set: () => {},
})
fireEvent.scroll(scroller)
```

**A click is not a render.** A control backed by an external store
(`useRowDisclosure` and anything else built on `useSyncExternalStore`) subscribes in
a passive effect. When the row arrived through a poll or a `waitFor`, that effect may
still be pending as the test clicks: the store takes the value, nothing is listening
yet, and the DOM catches up only once the subscription runs. A synchronous `getBy*`
straight after the click reads the old DOM:

```tsx
// WRONG: the card committed during `waitFor`, so its store subscription can still
// be pending; under load the toggle's value is stored but not yet rendered.
fireEvent.click(screen.getByTestId('skill-load-card-toggle'))
fireEvent.click(screen.getByRole('button', { name: 'alpha' }))

// RIGHT: wait for the element the click is meant to reveal.
fireEvent.click(screen.getByTestId('skill-load-card-toggle'))
fireEvent.click(await screen.findByRole('button', { name: 'alpha' }))
```

The WRONG shape in `ChatEmbed.cardArtifactOpen.test.tsx` passed alone and failed
70 of 144 runs with 24 copies of the file on 24 workers; the RIGHT one passed 144
of 144 on the same load. On an 8-core Linux host the WRONG shape failed 61 of 96
runs and the RIGHT one 0 of 96. `ChatPane.cardArtifactOpen.test.tsx` drives the same
card and awaits the same way. Rule: after a click, find the element it reveals with `await findBy*`, never
a synchronous `getBy*`.

**Reproduce before you fix.** Both examples above were confirmed by *forcing* the
race locally — an `await new Promise(r => setTimeout(r, 400))` before the assertion,
or a `mockImplementation` that resolves on a timer — which turns a CI-only flake
into a deterministic local failure. Keep the forced delay in place while you verify
the fix, then remove it: a fix that only passes once the delay is gone has not been
shown to fix anything.

**A fresh test store is offline.** `createTestStore()` starts where the real
dashboard boots: `dashboard.connected` is `false` until the SSE stream opens. A
component gated on `useConnected()` therefore renders its offline branch unless the
test connects it, and a regression in its connected path stays green. Name the
branch you test: use `createConnectedTestStore()` for the connected path (it lays
any `dashboard` fields you pass over the reducer's initial state), and plain
`createTestStore()` for the offline one. A gated component worth testing needs
both.

```tsx
// WRONG: the menu is gated on `connected`, so this asserts the dimmed row.
renderWithProviders(<FolderMenu />)

// RIGHT: say which branch the test is about.
renderWithProviders(<FolderMenu />, { store: createConnectedTestStore() })
```

### Rules every test keeps

The cases below are where these rules came from. Each one is a rule for every new or
changed test, and `AUTOSDE.yaml`'s `frontend-tests-are-deterministic` holds review to
them. The SAST job's `semgrep/test-determinism.yaml` refuses a new promise-sleep in the
TypeScript under `src`, `integration` and `playwright`, and a new `waitForTimeout` in
`playwright`; a deliberate one says why with `// nosemgrep: <rule id>`. The backend's `test/test_flake_pattern_ratchet.py` counts per file the
shapes no semgrep rule reads (promise-sleeps in the Electron tests, unpinned `Date`, `isVisible` branches,
elapsed-time upper bounds, unrestored fake timers) and fails a change that raises a
file's count above its count at the change's merge-base; a line that keeps one on
purpose carries `// flake-ok: <reason>` with a reason of ten characters or more. The
ratchet is a local, pre-push gate (the
[Determinism contract](../../docs/system-specs/common/testing-conventions.md#determinism-contract-read-this-first)
says why): run `python -m pytest -n0 test/test_flake_pattern_ratchet.py` before pushing.

- **Time.** A test whose output reads the clock pins it with `vi.setSystemTime(...)`,
  set after the last real-timer wait (with fake timers, see the fake-timer rule below).
  Restore it with `vi.useRealTimers()` where a timed-out test still reaches it: an
  `afterEach` or `onTestFinished`, or a `finally` only when the pinned section awaits
  nothing a fake clock can stall (no `waitFor` or `findBy*`), because a timed-out test
  never reaches its `finally`. Without fake timers `setSystemTime` still mocks `Date`
  for the rest of the file until that call. An Electron `node:test` file pins `Date`
  with `mock.timers.enable({ apis: ['Date'] })` and resets a top-level `mock.timers` the
  same way; a test-context `t.mock.timers` is reset by the runner. A relative age ("3
  minutes ago") is computed from the pinned instant, never from the real `Date.now()`.
- **Locale and zone.** An expectation built with `toLocale*String()` names its locale:
  vitest pins `TZ=UTC` but not the locale, and the Electron suite pins neither, so an
  Electron test names the zone too.
- **Barriers.** No promise-sleep (`await new Promise(r => setTimeout(r, N))`, N > 0) as
  a barrier before an assertion. Wait for the state with `findBy*`, `waitFor` or an
  awaited mock call. The forced delay in *Reproduce before you fix* is a probe, removed
  before the change lands.
- **Randomness.** Stub `Math.random` and `crypto.randomUUID`
  (`vi.spyOn(...).mockReturnValue(...)`) whenever the asserted output depends on them.
- **A `findBy*` on one element does not settle a sibling query** whose content comes
  from a different async source (another query, an effect, a timer or a fetch). Wait
  for every such value the assertion reads, in the file's `…Ready()` helper.
- **An `act()` warning is a finding.** "not wrapped in act(...)" means a state update
  landed after the test's last barrier. Fix the barrier; never add the warning to a
  filter. `integration/setup.ts` counts these warnings per file. A file listed in
  `integration/act-warning-baseline.json` still emits them; there they are kept out of
  the log, and a run of all its tests that emits none prints an
  `[act-warnings] ... emitted none` line so you can remove it from the list. Any other
  file prints its warnings as usual plus an `[act-warnings] <file>: N act() warning(s)`
  line on stderr at its end. `KIROCREW_ACT_STRICT=1` also fails the test that emitted
  it. The list only shrinks: never add a file to quiet a new warning.
- **Each test undoes the fake timers and storage writes it leaves.** `integration/setup.ts`
  undoes them when the test finishes: fake timers the test installed go back to real
  ones, and `localStorage` / `sessionStorage` go back to what the test inherited. A
  `beforeAll` that installs fake timers or seeds storage keeps it for the whole file;
  a test that turns such inherited fake timers OFF leaves them off for the tests after
  it, so restore them yourself.
  `unstubEnvs` resets every `vi.stubEnv` before each test, a `beforeAll` one included,
  so stub env in `beforeEach` or the test. `restoreMocks` does the same for every
  `vi.spyOn` spy, so a spy never carries its calls into the next test: create spies
  in `beforeEach` or the test, never in `beforeAll` or at module level. Globals are
  not restored, so undo your own `vi.stubGlobal`. A test that reads storage an earlier test wrote fails here; the one
  file that still does is listed in `STORAGE_CARRYOVER_FILES` until it is fixed.
- **A test waits for the focus moves it scheduled.** A Radix menu, select or dialog
  hands focus back on a zero-delay timer after it closes, and a menu mock or a
  composer hand-back does it on an animation frame. A test that ends first lets that
  move land in the next test. `integration/setup.ts` runs every pending frame and
  zero-delay timer after each test and fails the test when one it scheduled calls
  `focus()` or `blur()`; a restore that RTL's cleanup caused by unmounting an open
  menu just runs there. After a close, wait for the restored focus with `waitFor`, or
  `await waitForMenuFocusRestore()` from `src/test/focusRestore.ts` when focus goes
  back to the page body.
- **Every mouse press ends.** A `mousedown` with no `mouseup` after it leaves React
  DOM's onSelect plugin believing the mouse is still down, so every later `onSelect`
  in the file is dropped. `integration/setup.ts` fails a test that ends with a press
  open and names the line that fired it. Use `pressMouse(el)` from
  `src/test/mousePress.ts` for a press-and-release, or fire `mouseUp` yourself after
  the gesture, for example at the end of a drag. A release on the window or the
  document, or on an element the press removed, counts: a browser sends it to the
  pressed element.
- **A production check that acts on a measured box is off under test.** happy-dom
  lays nothing out, so every `getBoundingClientRect()` reads 0 x 0, and a check
  that closes what it measures as empty acts in every test, after a delay a loaded
  shard can outlast. The side panel's on-screen check (`useSidePanelHealth`) closed
  the open panel about half a second in, before a lazy tab chunk had mounted.
  `integration/setup.ts` mocks that hook to a no-op for every file; its own spec
  `vi.unmock`s it and sizes each box by hand. A new check of that kind gets the
  same treatment in setup, not a mock per file.
- **Module state starts fresh in every test.** A module that keeps state at module
  level (a cache, a queue, a latch) exports a `__reset…ForTests` seam and registers it
  with `registerModuleStateReset` from `src/lib/moduleStateReset.ts` when it loads.
  `integration/setup.ts` runs every registered reset before each test, so a test that
  needs such state sets it up in its own `beforeEach` or body, never in `beforeAll`.
  `src/lib/moduleStateReset.test.ts` fails when a seam in `src/` is not registered; a
  seam that undoes what the module sets up at load is listed there instead, and only
  the tests that need it call it. A request whose answer writes module state is wrapped
  in `settleInThisTest` before anything is chained on it, so an answer that arrives
  after the next test's reset settles nothing.
- **No absolute time budget under `--coverage`.** Instrumentation multiplies every
  executed line, so `expect(elapsed).toBeLessThan(N)` measures the instrumentation and
  the host. Assert the work (calls, items, frames) instead.
- **Playwright.**
  - Use web-first assertions (`await expect(locator).toBeVisible()`), `expect.poll` for
    backend state and `waitForResponse` for a request; never a `page.waitForTimeout`
    barrier.
  - `locator.isVisible({ timeout })` ignores its timeout and samples once, so never
    branch on it.
  - Keep the count of flaky specs at zero. CI's `retries` let a flaky spec pass its
    retry, and the gate's `MAX_FLAKY_SPECS` ceiling then fails the run naming it: it
    gets fixed, never given more retries ([e2e-gate](../../docs/ci/e2e-gate.md)).
  - Before fixing a spec that passed only on a retry, read its `Received` value and
    name who wrote it. It is usually the page, after the action: a replace navigation
    from a stale render, a read applied after the spec's API write, or a real layout
    miss. A longer wait or a looser assertion hides those. When Received is nothing
    at all on the first assertion after `goto`, check whether the route was still
    loading its lazy chunks; then wait for the first request only that route sends. Worked cases are in
    `docs/system-specs/common/testing-conventions.md` § A Playwright spec that passed
    only on a retry.
  - A spec that changes a slot after `goto('/chat')` and then asserts the page shows
    the change waits for the page's first `GET /api/chat/slots` to finish before the
    change. A row on screen is not that barrier: the socket snapshot renders it
    first. When you add this wait to one test, add it to every test with the same shape,
    in the file and its sibling specs (same section of the testing spec).
  - A phone spec that taps or clicks the top bar's left group (the sessions toggle, the
    chat title) after `goto` first awaits `phoneTopBarSettled` from
    `playwright/helpers/phoneTopBar.ts` together with `goto` in `Promise.all`. The crew
    switcher can still mount at the bar's left end then and move the toggle under the
    tap (same section of the testing spec).
  - A spec cleans up only the ids it created. A global reset races every other spec
    sharing the gateway.

### What five full runs under load found

Five back-to-back `vitest run --coverage` passes on a Windows host that was also
running the backend suite (so every fork was starved) turned up 27 intermittent
cases and one deterministic Windows failure. They fall into eight shapes, and each
one is a rule:

- **A `React.lazy` boundary races the 1000ms default.** `findByTitle('Copy patch')`
  waits for `PierrePatch`'s header, which only exists once the
  `import('./PierreImpl')` chunk resolves and commits; under load that took longer
  than a second in 3 of 5 runs. The same for `PierreWorkspaceTree`'s `@pierre/trees`
  chunk. When the element you query sits behind a dynamic import, pass an explicit
  timeout (`{ timeout: 5000 }`) **and say which lazy boundary it is waiting for** in a
  comment, so the next reader knows the wait is a chunk load and not a guess. Preload the chunk in
  `beforeAll` too, and keep the timeout: see "A first `findBy` on a `React.lazy` chunk" in
  [the testing spec](../../docs/system-specs/common/testing-conventions.md).
- **Expensive engines built per test hit the 15s `testTimeout`.**
  `approvalOneShotDecisionRule.test.ts` constructed a new `ESLint` instance — which
  re-parses `eslint.config.js` and the whole plugin graph — inside `lint()`, for 17
  snippets. Build stateless engines once at module scope.
- **Fake filesystems and source scans must be Windows-neutral.** Two Electron suites
  failed on Windows every run: `crash-collector.test.js` keyed a fake `fs` by
  `path.join(...)` (backslashes) but passed the bare literal `"/reports"` to the code
  under test, so the prefix match read back empty; `window-lifecycle.test.js`
  scanned module source for `"}\n"` and a `core.autocrlf` checkout gave it `"}\r\n"`.
  Build fixture keys with `path.normalize`, and normalise `\r\n` before regex-scanning
  a source file. Run `npm test` on a Windows checkout before calling an Electron test
  done — CI's Electron job is Linux-only, so nothing else will.
- **`mkdtempSync` without an `after()` is a leak on every run.** `petOverlay.test.js`
  created a `cc-pet-test-*` user-data dir per `stubElectron()` call and its
  `restore()` never removed it; `store-rename-migration.test.js` did the same with
  `kc-store-*`. Together they left 64 directories in the real temp dir per run. Track
  every temp dir the file creates and remove them in one top-level `after()` (or in
  the helper's own `restore()`), with `fs.rmSync(dir, { recursive: true, force: true })`.
- **A wait must resolve on something only the settled state can produce.** The topbar
  metrics capsule paints `MEM —` as its *loading* placeholder and again as its
  "no valid reading" glyph, so `findByText(/MEM —/)` resolved on the pre-frame render
  and the synchronous `getByText(/CPU 25%/)` that followed found nothing. Wait for a
  reading only the loaded frame can carry (`CPU 25%`), then read the dash off that
  same frame. The same shape hides behind `findByTestId('share-dialog')` followed by
  `expect(dialog.contains(document.activeElement))`: the focus trap moves focus in a
  passive effect one tick after the commit the query resolved on, so "holds focus" is
  a `waitFor` condition, not a property of the first frame the dialog is in the DOM.
- **A real async chain behind the 1000ms default needs a named ceiling, not a longer
  guess.** The Privacy dialog mounts only after the import chapter's scan query
  resolves, an effect fires its auto-complete mutation and `onSuccess` flips parent
  state; the skills review body sits behind two chained queries (list, then detail
  once the `?review=` latch expands the row); the second error hand-off is not even
  attempted until the first has polled up to 300 x 10ms for its seed. Each is up to
  several seconds of legitimate work that a default `findBy*` / `waitFor` was asserting
  on before the code had reached it. Pass `{ timeout: 5000 }` **and name the chain**
  in a comment — that is what separates a bounded wait from a sleep. To make a wait
  that runs out fail by that name and report how long it really waited, pass
  `namedCeiling('PANE_READY', 5000)` from `src/test/namedCeiling.ts` as the
  options (a `findBy*`'s THIRD argument) instead of copying the helper into a suite. Never add a
  forced delay to production code to "prove" it and leave the probe behind.
- **Fake timers go on after the render settles, and off in `afterEach`.** The
  push-to-talk discard test arms a real 500ms timer on keydown, so under load the
  timer could win the race against the very next keyup. `vi.useFakeTimers()` fixes
  that — but installed *before* `renderAndWaitForInput`, its `waitFor` never advances
  and the test times out, and a timeout skips the `finally` that would have restored
  real timers, so every later test in the file inherits them and hangs the same way
  (15 of 22 red from one edit). Install fake timers after the last real-timer wait,
  and restore them in an `afterEach` that runs whether or not the test threw.
- **A synchronous simulation is CPU time, and a file-wide ceiling does not know
  that.** A test that steps a canvas scene frame by frame through an 1800+-frame
  idle timer, with a full draw per frame, spends ~8s of pure CPU on an idle laptop
  and past 15s the moment the host is shared. Nothing in such tests waits on a timer
  or a promise, so no `waitFor` change helps: give exactly
  those tests an explicit `it(name, { timeout }, fn)` ceiling, say in a comment why
  the work is real and how it is bounded (the frame budgets), and leave the file-wide
  `testTimeout` alone for everything else.

A later audit ran the Electron `node:test` suite five times on Node 22 — the declared
floor (`engines.node >=22.12.0`), while CI runs 24 — and added two rules:

- **A backstop timer the caller awaits must keep the loop alive.**
  `stopGatewayGracefully` raced a never-settling tree kill against
  `setTimeout(...).unref()`. An unref'd timer cannot hold the event loop on its own, so
  the moment nothing else was pending the loop drained and the surrounding
  `Promise.race` never resolved; `node --test` then reported "Promise resolution is
  still pending but the event loop has already resolved" and cancelled every later
  test in the file (26 of 38). It passed on Node 24 only because that runner happened
  to keep something else alive. `unref()` a timer only when the process exiting early
  is the desired outcome — never on a path that is itself awaited.
- **`require("electron")` in a Node test process downloads the binary.** Outside
  Electron, `node_modules/electron/index.js` returns the executable path and, when
  `dist/` is absent, runs `install.js` — a network download and an extract into
  `node_modules`. The `electron` package declares no postinstall, so a fresh `npm ci` leaves `dist/`
  absent and four test files raced the download concurrently ("File exists (os error
  17)"). The `test` script preloads `website/electron/test/_preload.cjs` via
  `node --require`, which sets `ELECTRON_OVERRIDE_DIST_PATH` before any source loads;
  with that variable set `index.js` returns a path without touching the network. A test
  never needs the real binary — if yours seems to, it is testing Electron, not our code.
  The same preload exits 2 before any spec loads when a package `electron/package.json`
  declares is not installed, and names the `npm ci` to run in `website/electron`.

### What a second set of full runs found

Four more `vitest run --coverage` passes two days later, again on a loaded Windows host,
found no deterministic failure and twelve intermittent cases — each red in exactly one
of the four runs. Nine were the "real async chain behind the 1000ms default" shape
above, and got a **named** ceiling next to the helper that owns the wait (`TREE_READY`,
`PANE_READY`, `NOTICE_READY`; the approval ghost's 150ms settle-guard timer; the
`['artifact', slug]` fetch). Two were new shapes, and each one is a rule:

For Testing Library's bound `findBy*` queries, pass a named timeout as the third
argument, for example `screen.findByTestId(id, undefined, PANE_READY)`. The second
argument configures matching and does not change the wait timeout.

- **A wait that resolves on a row from the WRONG query.** The path bar's `complete` mock
  answers every key with the same entry, so the suggestion row first rendered for the
  PRE-debounce key (fetched on focus); 150ms later the debounced draft flipped the query
  key, `data` reset to `undefined`, and the list was EMPTY for a tick until the new fetch
  resolved. A Tab that landed in that tick found no suggestions. `findByText` had proved
  a row existed, not that it was the row the assertion was about. Wait for the debounced
  key's fetch to have been ISSUED (`toHaveBeenCalledWith`), then for its row.
- **A one-shot rejection armed after the edit races the autosave debounce.** The
  notebook test (since moved to the Notes app's repository) edited, then armed the save
  mock's one-shot rejection; under load the debounced
  autosave fired first against the default resolved mock, the buffer
  read clean, and the vault was legitimately forgotten. Arm the outcome BEFORE the action
  that starts the timer, and make it persistent when either of two paths may consume it.

The remaining case was pure CPU (201 real sidebar rows in one synchronous render,
4–18 s across the four runs) and got its own `it(name, { timeout }, fn)` ceiling.

### What eight dashboard suites found

Six more CI reds added two shapes to the ones above:

- **A key sent before the listener exists.** A dialog's Escape handler, a focus
  trap's window `keydown`, or a tab's re-armed listener is installed in a PASSIVE
  effect, which runs after the render a `findBy*` already observed. A key sent in
  that gap reaches no listener, or the previous render's. Wait for a signal the
  install itself produces (focus inside the trap, the stream the same flush opens),
  then send the key.
- **Real time stepped by a copied number.** A test that advances a fake clock past a
  retry, poll or bound uses the component's own exported constant
  (`MISSING_FILE_RETRY_MS`, `RUNTIME_POLL_MS`, `CACHE_WARM_BOUND_MS`), never a literal
  that silently stops matching when the value changes. Every case starts from reset
  mocks and restored window stubs, so a file never passes only in file order.
- **A placeholder row is not a settled search.** `FilePickerMenu` keeps the PREVIOUS
  payload's rows on screen (`placeholderData`) while a re-rooted query is in flight,
  and a row's rendered name is root-independent, so `findByText('main.ts')` resolves
  on the stale rows and a click there relativizes against the OLD root. Waiting for
  the mock to have been CALLED, or for its promise plus a `setTimeout(0)`, is a timing
  barrier, not a state one. The listbox is `aria-busy` exactly while the fetch is in
  flight; wait for the re-rooted call AND for `aria-busy` to clear
  (`ChatPage.dirStaging.test.tsx`).
- **A one-shot init effect is a latch that lags its source.** `SttSettings` seeded
  its editable rows and the custom-model intent from the served config in an effect,
  so the commit that first showed the model select was one frame short of the
  explanation the config implied, and a `getBy` right after `waitFor(select)` read
  `null`. The seed now runs during render (React's set-state-during-render shape, which
  re-renders before committing), and a `<Profiler onRender>` probe pins that the first
  commit with the select already carries the explanation. Derive what a value implies
  in the render that has it; an effect is for work the DOM must exist for.

## Manual procedures

A few flows are deliberately not automated. They are documented rather than
scripted because the cost of automating them exceeds the value, and a deterministic
test already covers the underlying logic.

### Cron notification to chat navigation

The cron timer polls on a fixed interval, so an end-to-end assertion would have to
wait out a real cron fire (tens of seconds per case) for a UI behavior that is
already covered deterministically by
`integration/CronNotificationButtons.integration.test.tsx`. Verify by hand when you
change the notification buttons or the slot-linking logic:

1. Start a gateway and open the dashboard.
2. Add a one-shot cron job that produces output, and wait for it to fire.
3. From the notification, confirm **View last result** opens the result.
4. Repeat with a recurring job and confirm **Go to Chat** resumes the linked
   slot on subsequent fires.
5. Repeat with a non-persistent job and confirm it always offers **View last
   result** rather than a session to continue.
6. Confirm the linked slot still holds its earlier context.
7. Remove the test jobs.
