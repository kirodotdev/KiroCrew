/**
 * Screenshot harness for the Registries card when its list read fails (#47651).
 *
 * Runs the REAL built SPA behind the shared `serveDist` server and answers every
 * /api/** call from fixtures through `stubDashboardApi`. No gateway, no dashboard
 * auth, no kiro-cli.
 *
 * `GET /api/apps/registries` answers 500. The card must not say "No external
 * registries": it says the list could not be read, offers Retry, and the add
 * form's Add button stays disabled.
 *
 * Usage: node scripts/capture-47651-registry-read-failed.mjs [outDir] [--dist=path] [--name=file.png]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

import { json } from './lib/boot-api.mjs'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const args = process.argv.slice(2)
const flag = (name, fallback) => {
  const hit = args.find(a => a.startsWith(`--${name}=`))
  return hit ? hit.slice(name.length + 3) : fallback
}
const OUT = args.find(a => !a.startsWith('--')) || '../temp-screenshots/47651'
const DIST = flag('dist', DEFAULT_DIST)
const NAME = flag('name', 'registry-read-failed.png')
mkdirSync(OUT, { recursive: true })

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch()
const context = await browser.newContext({
  viewport: { width: 1400, height: 1000 }, deviceScaleFactor: 2, serviceWorkers: 'block',
})
const page = await context.newPage()

const extra = async (path, route) => {
  if (path === '/api/apps/registries') {
    if (route.request().method() === 'GET') {
      await json(route, { error: 'Internal Server Error' }, 500)
      return true
    }
    throw new Error(`unexpected ${route.request().method()} ${path}`)
  }
  if (path === '/api/apps/registry') {
    await json(route, { apps: [], serverPlatform: { os: 'linux', arch: 'x86_64' } })
    return true
  }
  return false
}

await stubDashboardApi(page, { extra })
page.on('pageerror', err => console.log('PAGEERROR:', (err.stack || String(err)).slice(0, 600)))

await page.goto(`${base}/apps`, { waitUntil: 'domcontentloaded' })
await page.getByRole('button', { name: 'Manage app sources' }).first().click({ timeout: 15000 })
const card = page.getByText('External Registries').first()
await card.waitFor({ timeout: 15000 })
await page.getByText(/No external registries|Couldn't load your registries/).first().waitFor({ timeout: 15000 })
await page.getByRole('button', { name: 'Add Registry' }).first().click()
await page.getByPlaceholder(/app-registry/).fill('https://github.com/org/app-registry')

const loadFailedShown = await page.getByText("Couldn't load your registries.").count() > 0
const retryShown = await page.getByRole('button', { name: 'Retry' }).count() > 0
const addDisabled = await page.getByRole('button', { name: 'Add Registry' }).last().isDisabled()
console.log(`load-failed notice: ${loadFailedShown}, retry: ${retryShown}, add disabled: ${addDisabled}`)

const box = await card.evaluate(el => {
  let node = el
  while (node.parentElement && node.getBoundingClientRect().height < 200) node = node.parentElement
  const r = node.getBoundingClientRect()
  return { x: Math.max(0, r.x - 8), y: Math.max(0, r.y - 8), width: r.width + 16, height: r.height + 16 }
})
await page.screenshot({ path: `${OUT}/${NAME}`, clip: box })
console.log(`wrote ${OUT}/${NAME}`)

await context.close()
await browser.close()
srv.close()
