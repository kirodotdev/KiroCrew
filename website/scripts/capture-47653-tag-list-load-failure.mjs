/**
 * Screenshot harness for #47653: the tag picker and the Manage tags list when
 * the tag read fails.
 *
 * Runs the REAL built SPA (website/dist) behind the shared `serveDist` server
 * and answers every /api/** call from fixtures through the shared
 * `stubDashboardApi` helper. No gateway, no dashboard auth, no kiro-cli.
 *
 * The scene-specific stub is one route: `GET /api/chat/tags` answers 503, the
 * answer a person gets while the gateway restarts. The shots are taken after
 * the dashboard's own retry has also failed, so they show what stays on screen.
 *
 * Usage: node scripts/capture-47653-tag-list-load-failure.mjs [outDir] [prefix]
 * (prefix is `before` on a main build and `after` on this change's build)
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

import { json } from './lib/boot-api.mjs'
import { serveDist } from './lib/serve-dist.mjs'
import { stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '/tmp/tag-list-load-failure-shots'
const PREFIX = process.argv[3] || 'after'

mkdirSync(OUT, { recursive: true })

const SLOT = 'chat-1'

const { srv, base } = await serveDist()
const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1500, height: 950 }, deviceScaleFactor: 2 })
const page = await context.newPage()

let tagReads = 0
let onTagRead = () => {}
/** Resolves once the tags route has been asked `n` times in all, or after 10 s. */
const tagReadsReach = (n) => new Promise(resolve => {
  if (tagReads >= n) return resolve()
  const timer = setTimeout(resolve, 10000)
  onTagRead = () => { if (tagReads >= n) { clearTimeout(timer); resolve() } }
})

/** Each branch AWAITS `json()` then returns true; a falsy return means "not handled". */
const extra = async (path, route) => {
  if (path === '/api/chat/tags' && route.request().method() === 'GET') {
    tagReads += 1
    await json(route, { error: 'gateway starting' }, 503)
    onTagRead()
    return true
  }
  return false
}

await stubDashboardApi(page, {
  slots: [{ key: SLOT, messages: 3, running: false, agent: 'kirocrew', mode: '', tags: [], tags_revision: 'rev-1' }],
  extra,
  // Pin the locale: without it the SPA picks one from the environment and the
  // shot comes out in whatever language the runner happens to negotiate.
  localStorageEntries: { 'mc-active-slot': SLOT, 'mc-lang': 'en' },
})
await page.goto(base + '/chat', { waitUntil: 'domcontentloaded' })
await page.locator(`[data-slot-key="${SLOT}"]`).first().waitFor({ state: 'visible', timeout: 15000 })

// The sidebar's own read at page load: the first ask and its one retry.
await tagReadsReach(2)

// The picker: right-click the session row and pick "Tags…".
const before = tagReads
await page.locator(`[data-slot-key="${SLOT}"]`).first().click({ button: 'right' })
await page.getByRole('menuitem', { name: /^tags/i }).first().click()
const dialog = page.getByRole('dialog')
await dialog.waitFor({ state: 'visible', timeout: 5000 })
// The first ask and the dashboard's one retry, both refused.
await tagReadsReach(before + 2)
await page.waitForTimeout(500)
const picker = join(OUT, `${PREFIX}-01-tag-picker.png`)
await dialog.screenshot({ path: picker })
console.log('wrote', picker)
await page.keyboard.press('Escape')

// The Manage tags list: sidebar "More options" menu, then "Manage tags…".
const beforeManage = tagReads
await page.getByRole('button', { name: 'More options' }).first().click()
await page.getByRole('menuitem', { name: /Manage tags/ }).first().click()
const panel = page.getByTestId('manage-tags-panel')
await panel.waitFor({ state: 'visible', timeout: 5000 })
await tagReadsReach(beforeManage + 2)
await page.waitForTimeout(500)
const manage = join(OUT, `${PREFIX}-02-manage-tags.png`)
await panel.screenshot({ path: manage })
console.log('wrote', manage)

await browser.close()
srv.close()
