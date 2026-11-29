/**
 * Real-browser evidence: focus mode on a touch-only screen at desktop width (a
 * tablet in landscape, 1024x768). The page is the REAL /chat shell from the vite
 * dev server on loopback, with every /api route stubbed (no gateway). Chromium
 * emulates touch (`hasTouch`), which reports `(pointer: coarse)` and
 * `(hover: none)`; the user agent has no `Mobile` token, so the width decides
 * the form and the desktop top bar is drawn.
 *
 * Per theme (dark, light) it records whether the Focus mode toggle is offered,
 * taps it, then taps the top edge and the left edge where the peek strips sit,
 * and checks whether the top bar or the nav rail comes back. Where no toggle is
 * drawn it presses the Alt+Shift+M chord instead and checks the chrome stays.
 * A last pass with a mouse (no touch emulation) is the control: the toggle is
 * offered, hides the chrome, and a hover on the top edge brings the top bar back.
 * The results go to <outDir>/<stage>.json beside the frames.
 *
 * Usage (in website/): node scripts/capture-touch-focus-mode.mjs <outDir> <stage>
 * <stage> names the frames, for example `before-main` or `after-fix`.
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = resolve(process.argv[2] || '../temp-screenshots/touch-focus-mode')
const STAGE = process.argv[3] || 'after-fix'
const VIEWPORT = { width: 1024, height: 768 }
mkdirSync(OUT, { recursive: true })
delete process.env.LD_LIBRARY_PATH

const server = await createServer({ configFile: './vite.config.ts', server: { host: '127.0.0.1', port: 0 }, logLevel: 'warn' })
await server.listen()
const BASE = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '')
const browser = await chromium.launch()

/** Where the chrome is: its transform and whether its box is on screen. */
const chrome = page => page.evaluate(() => {
  const at = el => {
    if (!el) return 'absent'
    const r = el.getBoundingClientRect()
    return { transform: el.style.transform || '', inert: el.hasAttribute('inert'), onScreen: r.bottom > 1 && r.right > 1 && r.top < innerHeight && r.left < innerWidth }
  }
  return {
    header: at(document.querySelector('header.topbar')),
    rail: at(document.querySelector('nav[aria-label="Main navigation"]')),
    focusModeClass: document.body.classList.contains('mc-focus-mode'),
  }
})

const now = Math.floor(Date.now() / 1000)
const SLOTS = [
  { key: 'chat-release-notes', title: 'Draft the release notes', running: false, messages: 2, agent: 'kirocrew', modified: now, last_ts: new Date().toISOString(), folder_id: '', last_message: 'Noted.', source_links: [], source_links_total: 0 },
  { key: 'chat-triage', title: 'Triage the overnight pages', running: false, messages: 5, agent: 'kirocrew', modified: now - 600, last_ts: new Date(Date.now() - 600_000).toISOString(), folder_id: '', last_message: 'Two left.', source_links: [], source_links_total: 0 },
]
const DETAIL = {
  running: false, has_more: false, total: 2, queue: [],
  messages: [
    { role: 'user', content: 'Draft the release notes for this week.', ts: new Date(Date.now() - 60_000).toISOString() },
    { role: 'assistant', content: 'Noted. I will draft them from the merged pull requests.', ts: new Date().toISOString() },
  ],
}
const extra = (path, route) => {
  if (path.startsWith('/api/chat/slots/') && path !== '/api/chat/slots/unrestored') return json(route, DETAIL), true
  // The catch-all guesses `[]`; the gateway answers `{ runs: [] }`.
  if (path === '/api/workflows/runs') return json(route, { runs: [] }), true
  return false
}

/** The /chat shell in a fresh context, settled. */
async function openChat(contextOptions, theme) {
  const ctx = await browser.newContext({ viewport: VIEWPORT, deviceScaleFactor: 1, ...contextOptions })
  const page = await ctx.newPage()
  logPageProblems(page)
  await stubDashboardApi(page, { theme, slots: SLOTS, extra, localStorageEntries: { 'mc-active-slot': SLOTS[0].key, 'mc-privacy-notice-v1': '1', 'mc-onboarded': '1' } })
  await page.goto(`${BASE}/chat`, { waitUntil: 'domcontentloaded' })
  await page.locator('header.topbar').first().waitFor({ state: 'visible', timeout: 60_000 })
  await page.waitForTimeout(1500)
  return { ctx, page }
}

const results = []
for (const theme of ['dark', 'light']) {
  const { ctx, page } = await openChat({ hasTouch: true, isMobile: false }, theme)
  const row = { theme, stage: STAGE }
  row.media = await page.evaluate(() => ({
    coarse: matchMedia('(pointer: coarse)').matches, hoverNone: matchMedia('(hover: none)').matches,
    anyHover: matchMedia('(any-hover: hover)').matches, layoutForm: document.documentElement.dataset.layoutForm,
  }))
  const toggle = page.getByTestId('focus-mode-toggle')
  row.toggleOffered = await toggle.count() > 0
  await page.screenshot({ path: resolve(OUT, `${STAGE}-1-docked-${theme}.png`) })
  if (row.toggleOffered) await toggle.tap()
  else await page.keyboard.press('Alt+Shift+M')
  await page.waitForTimeout(800)
  row.afterTurnOn = await chrome(page)
  await page.screenshot({ path: resolve(OUT, `${STAGE}-2-focus-on-${theme}.png`) })
  // A tap where the peek strips sit: the top edge, then the left edge.
  await page.touchscreen.tap(VIEWPORT.width / 2, 3)
  await page.waitForTimeout(800)
  row.afterTopEdgeTap = await chrome(page)
  await page.touchscreen.tap(3, VIEWPORT.height / 2)
  await page.waitForTimeout(800)
  row.afterLeftEdgeTap = await chrome(page)
  await page.screenshot({ path: resolve(OUT, `${STAGE}-3-after-edge-taps-${theme}.png`) })
  row.strandedNoWayBack = row.afterLeftEdgeTap.header.onScreen === false && row.afterLeftEdgeTap.rail.onScreen === false
  console.log(JSON.stringify(row))
  results.push(row)
  await ctx.close()
}
// Control: the same page with a mouse (no touch emulation) still offers focus
// mode, hides the chrome, and a hover on the top edge brings the top bar back.
{
  const { ctx, page } = await openChat({}, 'dark')
  const row = { theme: 'dark', stage: `${STAGE}-mouse-control` }
  const toggle = page.getByTestId('focus-mode-toggle')
  row.toggleOffered = await toggle.count() > 0
  if (row.toggleOffered) {
    await toggle.click()
    await page.mouse.move(VIEWPORT.width / 2, 300)
    await page.waitForTimeout(800)
    row.afterTurnOn = await chrome(page)
    await page.mouse.move(VIEWPORT.width / 2, 2)
    await page.waitForTimeout(800)
    row.afterTopEdgeHover = await chrome(page)
  }
  console.log(JSON.stringify(row))
  results.push(row)
  await ctx.close()
}
writeFileSync(resolve(OUT, `${STAGE}.json`), JSON.stringify(results, null, 2) + '\n')
await browser.close()
await server.close()
console.log(`wrote ${OUT}`)
