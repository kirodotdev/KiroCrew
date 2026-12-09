/**
 * Screenshot harness for "sent message attachments should use the same card
 * as the composer tray" (issue #49109).
 *
 * Runs the REAL built SPA behind the shared loopback static server with every
 * /api/** call answered from fixtures: no gateway, no token. The chat opens
 * with one user row that carries a .md and a .pptx on `meta.files`, the way a
 * send writes it.
 *
 * Frames (per theme): `<name>-<theme>.png`, the full chat page. Run it on a
 * main build for `before` and on this branch's build for `after`; pass the
 * dist to serve as the third argument.
 *
 * Usage (in website/): node scripts/capture-49109-sent-attachment-card.mjs <before|after> [outDir] [dist]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const NAME = process.argv[2] === 'before' ? 'before' : 'after'
const OUT = resolve(process.argv[3] || '../temp-screenshots/49109-sent-attachment-card')
const DIST = process.argv[4] ? resolve(process.argv[4]) : DEFAULT_DIST
mkdirSync(OUT, { recursive: true })
const ACTIVE = 'sent-files'
const FILES = ['/home/user/uploads/GA2-Q2-DJI-talk-notes.md', '/home/user/uploads/GA2-Q2-DJI-slides-v2.pptx']

const now = Math.floor(Date.now() / 1000)
const SLOTS = [{
  key: ACTIVE, title: 'Deck review', running: false, messages: 2, agent: 'kirocrew',
  memory_mode: 'persistent', modified: now, last_ts: '2026-12-08T19:00:00Z', folder_id: '',
  last_message: 'Yes, those are the two files.', source_links: [], source_links_total: 0,
}]
const DETAIL = {
  running: false, has_more: false, total: 2, queue: [],
  messages: [
    { role: 'user', ts: now - 40, content: 'Are these the two files?', meta: { files: FILES, sendId: 's-1' } },
    { role: 'assistant', ts: now - 30, content: 'Yes, those are the two files.' },
  ],
}

let failures = 0
const check = (label, ok) => { console.log(`${ok ? 'PASS' : 'FAIL'} ${label}`); if (!ok) failures++ }

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch()
try {
  for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 2 })
    const page = await context.newPage()
    const errors = []
    page.on('pageerror', e => errors.push(String(e)))
    logPageProblems(page)
    await stubDashboardApi(page, {
      theme,
      slots: SLOTS,
      extra: async (path, route) => {
        if (path.startsWith('/api/chat/slots/')) { await json(route, DETAIL); return true }
        return false
      },
      localStorageEntries: { 'mc-lang': 'en', 'mc-active-slot': ACTIVE, 'mc-privacy-notice-v1': '1' },
    })
    await page.goto(base + '/chat', { waitUntil: 'domcontentloaded' })
    await page.getByText('those are the two files', { exact: false }).last().waitFor({ timeout: 30000 })
    await page.waitForTimeout(800)
    const bubble = page.locator('.msg-content').first()
    const clips = await bubble.locator('svg.lucide-paperclip').count()
    const text = await bubble.innerText()
    const dialogs = await page.getByRole('dialog').count()
    const cardY = (await bubble.locator(NAME === 'before' ? 'svg.lucide-paperclip' : '[data-sent-attach-card]').first().boundingBox()).y
    const textY = (await bubble.getByText('Are these the two files?').boundingBox()).y
    check(`[${theme}/${NAME}] files ${cardY < textY ? 'above' : 'below'} the text`, NAME === 'before' ? cardY > textY : cardY < textY)
    check(`[${theme}/${NAME}] paperclips: ${clips}`, NAME === 'before' ? clips === 2 : clips === 0)
    check(`[${theme}/${NAME}] type labels shown`, NAME === 'before' || (/\bMD\b/.test(text) && /\bPPTX\b/.test(text)))
    check(`[${theme}/${NAME}] no dialog over the page: ${dialogs}`, dialogs === 0)
    check(`[${theme}/${NAME}] no page errors`, errors.length === 0)
    await page.screenshot({ path: resolve(OUT, `${NAME}-${theme}.png`) })
    await bubble.screenshot({ path: resolve(OUT, `${NAME}-${theme}-bubble.png`) })
    await context.close()
  }
} finally {
  await browser.close()
  srv.close()
}
if (failures) { console.error(`${failures} check(s) failed`); process.exit(1) }
console.log(`wrote ${OUT}`)
