import { test as setup, expect } from '@playwright/test'

/**
 * Auth setup: exchanges PLAYWRIGHT_TOKEN for a session cookie once, then
 * persists storage state to .auth/state.json. All test projects reuse the
 * saved state so tokens never appear in test-level traces or videos.
 */

// Honour the same override playwright.config.ts reads for `storageState`, so a
// caller can point writer and reader at one non-default path. Without this the
// writer always clobbered the default file, which makes concurrent runs against
// separate ephemeral gateways race: each run's cookies are bound to its own
// port + token, so the last writer wins and the losers see "session expired".
const STATE_PATH = process.env.PLAYWRIGHT_STORAGE_STATE || 'playwright/.auth/state.json'

setup('authenticate', async ({ page }) => {
  const token = process.env.PLAYWRIGHT_TOKEN
  if (!token) {
    // Unauthenticated gateway. Still persist an empty storage state so the
    // `storageState` path in playwright.config.ts always resolves — otherwise
    // every test fails with ENOENT when running without a token.
    await page.context().storageState({ path: STATE_PATH })
    return
  }
  await page.goto(`/?token=${encodeURIComponent(token)}`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForLoadState('load', { timeout: 30000 })
  if (process.env.KIROCREW_E2E_EPHEMERAL === '1') {
    const configResponse = await page.request.get('/api/config/kirocrew')
    expect(configResponse.ok(), await configResponse.text()).toBeTruthy()
    const config = await configResponse.json()
    const backend = config.agent.acp_backend
    expect(typeof backend).toBe('string')
    // The disposable minimal fixture starts with sandbox off. Enable real
    // isolation, then reapply its backend through the owner API: that field's
    // normal refresh rebuilds the factory which captured sandbox at startup.
    // The backend stays the same and no private admission check is bypassed.
    for (const change of [
      { path: 'agent.sandbox', value: 'auto' },
      { path: 'agent.acp_backend', value: backend },
    ]) {
      const response = await page.request.patch('/api/config/kirocrew', { data: change })
      expect(response.ok(), await response.text()).toBeTruthy()
    }
  }
  if (process.env.PLAYWRIGHT_CREW_API_DATA === '1') {
    // The "Load data through the Crew API" preview, for a run of the suite with the
    // switch on (crew-api-data.spec.ts checks which side each read went to). The
    // gateway keeps the switch; the browser cache is set too, so the first reads of
    // every page, sent before the server copy arrives, already go to the Crew API.
    const response = await page.request.patch('/api/config/kirocrew', {
      data: { path: 'dashboard.feature_previews.crew_api_data', value: true },
    })
    expect(response.ok(), await response.text()).toBeTruthy()
    await page.evaluate(() => window.localStorage.setItem('mc-preview-crew-api-data', '1'))
  }
  // Dismiss the first-run theme-onboarding overlay. shell/boot/firstRun.tsx gates the "Choose
  // your look" modal on the `mc-onboarded` localStorage flag; a fresh browser
  // context has no flag, so the modal would overlay the shell and intercept
  // every spec's interactions. Persisting it into storageState here lets all
  // test projects inherit it (the ephemeral gateway port makes a committed
  // state.json localStorage entry useless across runs, so it must be set live).
  await page.evaluate(() => window.localStorage.setItem('mc-onboarded', '1'))
  await page.context().storageState({ path: STATE_PATH })
})
