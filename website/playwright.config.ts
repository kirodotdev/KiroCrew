import { defineConfig, devices } from '@playwright/test'

// Specs that need the WebKit engine (mobile-Safari-only behaviour). They are
// owned by the opt-in `webkit-mobile` project below and IGNORED by `chromium`,
// so the default run never collects them: the E2E gate installs Chromium only
// (`npx playwright install chromium`), its darkening floor counts a skip as a
// failure, and a fork pull request cannot change the workflow to install a
// second engine. Run them locally with PLAYWRIGHT_RUN_WEBKIT=1 after
// `npx playwright install webkit` (on a host Playwright's WebKit does not
// support, the `mcr.microsoft.com/playwright:<version>-noble` image with
// `--network host` reaches a gateway on the host).
const WEBKIT_SPECS = /\.webkit\.spec\.ts$/
const RUN_WEBKIT = process.env.PLAYWRIGHT_RUN_WEBKIT === '1'
const STORAGE_STATE = process.env.PLAYWRIGHT_STORAGE_STATE || 'playwright/.auth/state.json'

export default defineConfig({
  testDir: './playwright',
  // Dedicated gateways isolate artifacts by scenario; the shared suite keeps its default.
  outputDir: process.env.PLAYWRIGHT_RUN_MEMORY_EVIDENCE === '1'
    ? process.env.PLAYWRIGHT_MEMORY_EVIDENCE_OUTPUT_DIR
    : undefined,
  fullyParallel: true, // Enable parallel execution
  forbidOnly: !!process.env.CI,
  // Retries DETECT a flaky spec; they never fix one (docs/ci/e2e-gate.md). A spec
  // that passes only on a retry is reported as flaky, and MAX_FLAKY_SPECS = 0 in
  // test/test_playwright_e2e.py fails the gate naming it: that ceiling is the one
  // place the flaky policy lives.
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined, // Use default workers (parallel) except in CI
  reporter: process.env.CI ? 'html' : 'list', // 'list' shows test names as they run
  // On a GitHub Actions pull request the default diff capture runs `git fetch` before any test
  // (docs/ci/e2e-gate.md).
  captureGitInfo: { diff: false },
  timeout: 30000, // 30 second timeout per test
  // Assertion (expect/poll) timeout stays at Playwright's 5s default globally.
  // Only the load-sensitive session-tags-folders "Folders inside columns (deep)"
  // suite needs headroom under box-CPU contention, and it applies { timeout: 15000 }
  // on its own polls -- keeping the global default tight so a genuine future
  // slowdown in any other spec still surfaces fast instead of silently passing
  // within a 3x window.
  // Gating: by default exclude @needs-agent (chat, fork — need a model/agent
  // turn the credential-less CI gateway lacks). The default run is therefore
  // the credential-less green set. PLAYWRIGHT_RUN_AGENT_SPECS=1 (set
  // by a harness that wires a fake ACP backend) re-includes the @needs-agent
  // specs. @needs-live-agent currently tags nothing: the last holder was the
  // budget-expiry soft-stop, which the fake does model ([[SLOW_NOACK]] withholds
  // the cancel ack), so it moved to @needs-agent. The tag stays wired as the
  // seam for a spec that genuinely needs real model semantics.
  //
  // @memory-evidence tags memory-embedding-evidence.spec.ts, whose every test
  // needs a gateway PREPARED for one state (a missing custom model path, a
  // standing rebuild, an exhausted download). The shared-gateway run must not
  // collect it: against that gateway every test would fail on its own
  // precondition. test/e2e/test_memory_ui_evidence.py boots one gateway per
  // state and opts the spec back in with PLAYWRIGHT_RUN_MEMORY_EVIDENCE=1.
  //
  // @shared-crew tags the two-principal Shared Crew specs: each needs a gateway
  // with two storage states for two DIFFERENT verified principals, which the
  // shared-gateway run cannot provide. A harness that builds them opts the specs
  // back in with PLAYWRIGHT_RUN_SHARED_CREW=1.
  //
  // @kirocrew-server needs a server, a runner and a sandbox service beside its
  // gateway. test/e2e/test_kirocrew_server_ui.py starts them and opts the spec
  // in with PLAYWRIGHT_RUN_KIROCREW_SERVER=1.
  grepInvert: new RegExp(
    [
      '@needs-live-agent',
      ...(process.env.PLAYWRIGHT_RUN_AGENT_SPECS ? [] : ['@needs-agent']),
      ...(process.env.PLAYWRIGHT_RUN_MEMORY_EVIDENCE ? [] : ['@memory-evidence']),
      ...(process.env.PLAYWRIGHT_RUN_SHARED_CREW ? [] : ['@shared-crew']),
      ...(process.env.PLAYWRIGHT_RUN_KIROCREW_SERVER ? [] : ['@kirocrew-server']),
    ].join('|'),
  ),
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5476',
    // Pin the browser locale. Most specs assert English prose, and the app
    // resolves its language from `navigator.languages` when no explicit choice
    // is stored (src/i18n/detect.ts precedence: config `dashboard.language`
    // mirrored to localStorage `mc-lang`, then the browser tags, then `en`).
    // The harness storage state carries no `mc-lang`, so the browser tags
    // decide, and a zh-* runner would render the zh-CN catalog and fail those
    // assertions. Declaring en-US here makes that an explicit dependency
    // instead of an accident of the runner's environment.
    locale: 'en-US',
    // Motion is deliberately NOT suppressed here. The suite must exercise the
    // same animated path a real user gets, and `src/index.css` gives the
    // reduced-motion branch its own `animation-duration: 0.01ms !important`
    // override — pinning the whole suite inside that branch would leave the
    // default path with no coverage at all. Reduced motion is covered by
    // `reduced-motion.spec.ts`, which emulates the media query per test.
    trace: 'on-first-retry',
    video: process.env.PLAYWRIGHT_VIDEO === '1' ? 'on' : 'off',
    navigationTimeout: 10000, // 10 second navigation timeout
    actionTimeout: 10000, // 10 second action timeout
  },

  projects: [
    // Setup project: exchanges PLAYWRIGHT_TOKEN for a session cookie and
    // persists it to .auth/state.json. Keeps raw tokens out of test traces.
    { name: 'setup', testMatch: /auth\.setup\.ts/ },
    {
      name: 'chromium',
      testIgnore: WEBKIT_SPECS,
      use: {
        ...devices['Desktop Chrome'],
        storageState: STORAGE_STATE,
      },
      dependencies: ['setup'],
    },
    // Opt-in. iPhone emulation on Playwright's WebKit (isMobile + touch), the
    // engine the mobile tab-return fix targets. Reuses the same session cookie
    // the setup project persisted -- storage state is engine-independent.
    ...(RUN_WEBKIT
      ? [
          {
            name: 'webkit-mobile',
            testMatch: WEBKIT_SPECS,
            use: {
              ...devices['iPhone 13'],
              storageState: STORAGE_STATE,
            },
            dependencies: ['setup'],
          },
        ]
      : []),
  ],

  // Note: Make sure kirocrew gateway is running on port 5476 before running tests
  // Run: kirocrew gateway
  webServer: undefined,
})
