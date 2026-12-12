/**
 * Screenshot harness for a restored tag permission waiting on the owner.
 *
 * Runs the REAL built SPA (website/dist) behind the shared `serveDist` server
 * and answers every /api/** call from fixtures through `stubDashboardApi`. No
 * gateway, no dashboard auth, no kiro-cli.
 *
 * The one scene-specific fixture is the tag list a restore leaves behind:
 * `GET /api/chat/tags` carries a tag with no grant (`agent_provenanced: false`)
 * and the policy the bundle carried (`agent_carried: "add-only"`), the exact
 * row `chat_tags_vocabulary._project_agent_tag` returns for it. Two shots: the
 * tag manager row with its pending notice, and the confirm dialog naming the
 * carried permission before anything is granted.
 *
 * Usage: node scripts/capture-tag-carried-grant.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

import { json } from './lib/boot-api.mjs'
import { serveDist } from './lib/serve-dist.mjs'
import { stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '/tmp/tag-carried-grant-shots'

mkdirSync(OUT, { recursive: true })

const SLOT = 'chat-1'
const TAGS = [
  { id: '0a1b2c3d4e5f', name: 'Customer', color: '#3b82f6', order: 0, status: false, agent: 'none', agent_provenanced: false, agent_store_degraded: false, agent_carried: 'add-only' },
  { id: 'abcdef012345', name: 'Urgent', color: '#ef4444', order: 1, status: false, agent: 'add-remove', agent_provenanced: true, agent_store_degraded: false, agent_carried: null },
]

const { srv, base } = await serveDist()
const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1500, height: 950 }, deviceScaleFactor: 2 })
const page = await context.newPage()

/** Each branch AWAITS `json()` then returns true; a falsy return means "not handled". */
// Held open so the third shot catches the decline while it is still saving.
let releaseAdopt = () => {}
const adoptHeld = new Promise(resolve => { releaseAdopt = resolve })

const extra = async (path, route) => {
  if (path === '/api/chat/tags' && route.request().method() === 'GET') {
    await json(route, TAGS)
    return true
  }
  if (/^\/api\/chat\/tags\/[^/]+\/adopt$/.test(path) && route.request().method() === 'POST') {
    await adoptHeld
    await json(route, { ...TAGS[0], agent_carried: null, agent_provenanced: true })
    return true
  }
  return false
}

await stubDashboardApi(page, {
  slots: [{ key: SLOT, messages: 3, running: false, agent: 'kirocrew', mode: '', tags: [], tags_revision: 'rev-1' }],
  extra,
  localStorageEntries: { 'mc-active-slot': SLOT, 'mc-lang': 'en' },
})
await page.goto(base + '/chat', { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(2500)

// The sessions list's "More options" menu -> "Manage tags…", the same path a person takes.
await page.locator('[data-ui-location="sessions.list-menu"]').first().click()
await page.getByRole('menuitem', { name: /^Manage tags/ }).first().click()
await page.getByText('Restored from backup: “Agent: add only”.', { exact: false })
  .first().waitFor({ state: 'visible', timeout: 5000 })

const row = join(OUT, 'after-01-carried-grant-row.png')
await page.screenshot({ path: row })
console.log('wrote', row)

await page.getByRole('button', { name: 'Review restored permission' }).first().click()
await page.getByRole('button', { name: 'Allow on this computer' }).first()
  .waitFor({ state: 'visible', timeout: 5000 })
const dialog = join(OUT, 'after-02-carried-grant-confirm.png')
await page.screenshot({ path: dialog })
console.log('wrote', dialog)

// Close the dialog without confirming, then decline: the adopt request is held,
// so the button shows its saving label.
await page.getByRole('button', { name: 'Cancel' }).first().click()
await page.getByRole('button', { name: 'Keep human only' }).first().click()
await page.getByRole('button', { name: 'Keeping human only…' }).first()
  .waitFor({ state: 'visible', timeout: 5000 })
const declining = join(OUT, 'after-03-carried-grant-declining.png')
await page.screenshot({ path: declining })
console.log('wrote', declining)
releaseAdopt()

await browser.close()
srv.close()
