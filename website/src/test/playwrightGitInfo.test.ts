import { expect, it, vi } from 'vitest'

vi.mock('@playwright/test', () => ({
  defineConfig: (config: unknown) => config,
  devices: { 'Desktop Chrome': {} },
}))

// On a GitHub Actions pull request, Playwright's default diff capture fetches the pull
// request's base from origin before the setup project runs. A hung fetch outlived the
// sign-in link the setup opens (docs/ci/e2e-gate.md).
it('fetches no git history before the browser suites run', async () => {
  const { default: config } = await import('../../playwright.config')
  expect(config.captureGitInfo?.diff).toBe(false)
})
