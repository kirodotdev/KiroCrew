/**
 * Capture the Hooks create form's skill picker when the skill catalog read
 * fails: `/api/skills` answers 500, the form is opened and the Add skill
 * dropdown is open, so the shot shows what a person sees in that state.
 *
 * Gateway-free, like every other harness in this folder: it serves a built SPA
 * and answers `/api/**` from `stub-dashboard-api.mjs`. The optional second
 * argument names another built `dist` to serve, so one script shoots both a
 * base build and this tree's build.
 *
 *   npm run build && node scripts/capture-hook-skills-catalog-error.mjs <outDir> [distDir] [tag]
 */
import { chromium } from '@playwright/test'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { stubDashboardApi, json, logPageProblems } from './lib/stub-dashboard-api.mjs'

const [OUT, DIST = DEFAULT_DIST, TAG = 'head'] = process.argv.slice(2)
if (!OUT) { console.error('usage: capture-hook-skills-catalog-error.mjs <outDir> [distDir] [tag]'); process.exit(2) }

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch()
try {
  for (const scheme of ['dark', 'light']) {
    const ctx = await browser.newContext({
      viewport: { width: 1440, height: 1000 }, colorScheme: scheme, locale: 'en-US',
    })
    const page = await ctx.newPage()
    logPageProblems(page)
    await stubDashboardApi(page, {
      theme: scheme,
      extra: async (path, route) => {
        if (path === '/api/hooks') { await json(route, { hooks: [] }); return true }
        if (path === '/api/skills') { await json(route, { error: 'gateway restarting' }, 500); return true }
        return false
      },
    })
    await page.goto(`${base}/capabilities?tab=hooks`, { waitUntil: 'networkidle' })
    // The shot claims the catalog read failed, so it is taken only after the
    // form's read and its one retry (`retryPolicy` in src/api/queryClient.ts)
    // were both answered with the failure.
    const isFailedRead = r => new URL(r.url()).pathname === '/api/skills' && r.status() === 500
    const firstRead = page.waitForResponse(isFailedRead)
    await page.getByRole('button', { name: '+ New Hook' }).click()
    await firstRead
    await page.waitForResponse(isFailedRead)
    await page.getByRole('button', { name: /Add skill/ }).click()
    await page.getByText('No matching skills').waitFor({ timeout: 20000 })
    const notice = page.getByTestId('hook-skills-catalog-error')
    if (TAG === 'head') await notice.waitFor({ timeout: 20000 })
    else if (await notice.count()) throw new Error('the base build already shows the notice')
    await page.screenshot({ path: `${OUT}/hook-skills-catalog-error-${TAG}-${scheme}.png` })
    await ctx.close()
  }
} finally {
  await browser.close()
  srv.close()
}
console.log('ok')
