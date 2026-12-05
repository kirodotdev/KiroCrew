/**
 * Screenshot evidence for "one Windows file is one side-panel tab" (#47640).
 *
 * On a Windows gateway a chat chip names a file `C:\Users\dev\project\src\app.ts`
 * and git names it `C:/Users/dev/project/src/app.ts`. File tabs used to be keyed
 * by that exact text, so a user who opened the file from both kept two tabs of
 * one file, each with its own buffer. The frame shows the side panel restored
 * from such a strip: before the fix its tab row shows two `app.ts` tabs, after
 * it one.
 *
 * Runs the REAL built SPA (website/dist) behind the shared loopback static
 * server with every /api/** call answered from fixtures: no gateway, no
 * dashboard token. The two tabs are seeded through the tab store's own
 * localStorage bucket, as the panel stored them before the fix.
 *
 * Usage: node scripts/capture-47640-one-tab-per-windows-file.mjs [outDir] [frameName]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

import { serveDist } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/one-tab-per-windows-file'
const NAME = process.argv[3] || 'side-panel.png'
const ACTIVE = 'windows-one-tab'
const CHIP = 'C:\\Users\\dev\\project\\src\\app.ts'
const GIT = 'C:/Users/dev/project/src/app.ts'
const BODY = "export const greeting = 'hello'\n"

mkdirSync(OUT, { recursive: true })

const now = Math.floor(Date.now() / 1000)

const SLOTS = [{
  key: ACTIVE,
  title: 'Edit app.ts',
  running: false,
  messages: 2,
  agent: 'kirocrew',
  memory_mode: 'persistent',
  modified: now,
  last_ts: '2026-12-05T08:00:00Z',
  folder_id: '',
  last_message: 'Opened it in the side panel.',
  source_links: [],
  source_links_total: 0,
}]

const detail = {
  running: false,
  has_more: false,
  total: 2,
  queue: [],
  messages: [
    { role: 'user', ts: now - 40, content: 'Open app.ts.' },
    { role: 'assistant', ts: now - 30, content: 'Opened it in the side panel.' },
  ],
}

async function routes(path, route) {
  if (path === '/api/chat/slots') { await json(route, SLOTS); return true }
  if (path.startsWith('/api/chat/slots/')) { await json(route, detail); return true }
  if (path === '/api/file-read') {
    await route.fulfill({ status: 200, headers: { 'content-type': 'text/plain; charset=utf-8', 'x-file-binary': 'false' }, body: BODY })
    return true
  }
  if (path === '/api/file-watch') { await route.abort(); return true }
  if (path === '/api/file-diff') { await json(route, { diff: '', original: BODY, status: 'clean' }); return true }
  return false
}

async function main() {
  const { srv, base } = await serveDist()
  const browser = await chromium.launch()
  try {
    const context = await browser.newContext({ viewport: { width: 1500, height: 950 }, deviceScaleFactor: 2 })
    const page = await context.newPage()
    logPageProblems(page)
    await stubDashboardApi(page, {
      theme: 'dark',
      slots: SLOTS,
      extra: routes,
      localStorageEntries: {
        'mc-lang': 'en',
        'mc-active-slot': ACTIVE,
        'mc-privacy-notice-v1': '1',
        'mc-sidebar-pinned': 'true',
        [`mc-panel-tabs:${ACTIVE}`]: JSON.stringify({
          activeId: `file:${GIT}`,
          tabs: [
            { id: `file:${CHIP}`, kind: 'file', title: 'app.ts', path: CHIP },
            { id: `file:${GIT}`, kind: 'file', title: 'app.ts', path: GIT },
          ],
        }),
        [`mc-activity-open:${ACTIVE}`]: 'true',
      },
    })
    await page.goto(base + '/chat', { waitUntil: 'domcontentloaded' })
    const strip = page.locator('.side-panel-strip').first()
    await strip.waitFor({ state: 'visible', timeout: 30000 })
    await strip.getByText('app.ts', { exact: true }).first().waitFor({ state: 'visible', timeout: 30000 })
    const tabs = await strip.getByText('app.ts', { exact: true }).count()
    console.log('app.ts tabs in the strip:', tabs)
    const box = await strip.boundingBox()
    if (!box) throw new Error('side panel strip not found')
    const x = Math.max(0, box.x - 4)
    const out = join(OUT, NAME)
    // The tab row is the evidence: one `app.ts` tab or two.
    await page.screenshot({ path: out, clip: { x, y: 0, width: Math.min(1500 - x, box.width + 8), height: box.y + box.height + 8 } })
    console.log('wrote', out)
    await context.close()
  } finally {
    await browser.close()
    srv.close()
  }
}

await main()
