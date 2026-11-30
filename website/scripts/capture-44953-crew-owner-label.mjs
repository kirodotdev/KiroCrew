/** Real-browser evidence on capture/crew-owner-label.html: on a Crew whose
 * host is known only by its machine name, a teammate reads the owner as
 * "Crew owner" on the message byline, the session row's creator byline and
 * participant chips, and the Sessions "Started by" section of the Sort and
 * filter menu, with the machine name kept as hover detail.
 *
 * Serves the dev build itself (vite in-process, loopback, ephemeral port). The
 * sidebar is the real ChatSidebar facade; the menu is opened by its button.
 *
 * Frames per theme (dark, light), page-scoped:
 *   crew-owner-label-<after|before>-<theme>.png          sidebar rows and transcript
 *   crew-owner-label-<after|before>-<theme>-menu.png     the Sort and filter menu open
 *
 * Usage (in website/):
 *   node scripts/capture-44953-crew-owner-label.mjs ../temp-screenshots/44953 [--before]
 * `--before` seeds a mode body without `owner_ids`, which is what a gateway
 * answered before the field existed, and checks that every surface then shows
 * the stamped host name.
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const OUT = resolve(process.argv[2] || '../temp-screenshots/44953')
const BEFORE = process.argv.includes('--before')
mkdirSync(OUT, { recursive: true })
const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 5199, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const BASE = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
const check = (label, ok) => {
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${label}`)
  if (!ok) failures++
}
const HOST = 'ip-172-31-4-9.ec2.internal'
const OWNER_ID = 'p_' + 'a'.repeat(32)
const variant = BEFORE ? 'before' : 'after'
const owner = BEFORE ? HOST : 'Crew owner'

for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 1100, height: 1000 }, deviceScaleFactor: 2 })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  await page.goto(`${BASE}/capture/crew-owner-label.html?theme=${theme}${BEFORE ? '&before=1' : ''}`, { waitUntil: 'networkidle' })
  await page.waitForSelector('[data-capture-transcript] [data-testid="message-byline"]', { timeout: 60000 })
  await page.waitForSelector('[data-testid="session-creator-byline"]', { timeout: 60000 })
  // Every read, its one retry included, has settled before a frame is judged
  // or taken: a notice for a failed read appears only after that retry.
  const settled = async () => page.waitForFunction(() => window.__captureIdle?.() === true, null, { timeout: 60000 })
  // An ErrorNotice is role=alert, or role=status when its impact is partial or
  // minor; the frames are proven free of both, not assumed. An empty live
  // region (a screen-reader announcer with nothing to say) is not a notice.
  const noNotice = async label => {
    await settled()
    const notices = (await page.locator('[role="alert"], [role="status"]').allInnerTexts()).filter(t => t.trim())
    check(`[${theme}] no error notice in the ${label} frame`, notices.length === 0)
    if (notices.length) console.log(JSON.stringify(notices))
  }

  const bylines = await page.locator('[data-capture-transcript] [data-testid="message-byline"]').allInnerTexts()
  const creators = page.locator('[data-testid="session-creator-byline"]')
  // The visible label is the last aria-hidden span; the sr-only sentence sits beside it.
  const creatorTexts = await creators.locator('span[aria-hidden]:last-child').allInnerTexts()
  const creatorTitles = await creators.evaluateAll(els => els.map(el => el.getAttribute('title')))
  const chips = page.locator('[data-testid="session-participants"] [role="img"]')
  const chipLabels = await chips.evaluateAll(els => els.map(el => el.getAttribute('aria-label')))
  const chipTitles = await chips.evaluateAll(els => els.map(el => el.getAttribute('title')))
  console.log(theme, variant, JSON.stringify({ bylines, creatorTexts, creatorTitles, chipLabels, chipTitles }))

  check(`[${theme}] byline names the owner "${owner}" once per run, then Cy`, bylines.join('|') === `${owner}|Cy Park`)
  check(`[${theme}] the owner's two session rows read "${owner}"`, creatorTexts.filter(t => t.trim() === owner).length === 2)
  check(`[${theme}] a participant chip for the owner is named "${owner}"`, chipLabels.includes(owner))
  if (!BEFORE) {
    check(`[${theme}] the machine name stays as hover detail`,
      creatorTitles.includes(`Created by Crew owner (${HOST})`) && chipTitles.includes(`Crew owner (${HOST})`))
  }
  await noNotice('rows')
  await page.screenshot({ path: resolve(OUT, `crew-owner-label-${variant}-${theme}.png`) })

  await page.getByRole('button', { name: 'Sort and filter sessions' }).click()
  await page.waitForSelector(`[data-testid="creator-filter-name-${OWNER_ID}"]`, { timeout: 60000 })
  await page.locator(`[data-testid="creator-filter-name-${OWNER_ID}"]`).scrollIntoViewIfNeeded()
  const rows = await page.locator('[data-testid^="creator-filter-name-"]').allInnerTexts()
  console.log(theme, variant, JSON.stringify({ startedBy: rows }))
  check(`[${theme}] Started by lists the owner as "${BEFORE ? `${HOST} (Crew owner)` : owner}"`, rows.includes(BEFORE ? `${HOST} (Crew owner)` : owner))
  check(`[${theme}] the owner is one Started by row, whatever id they wrote under`,
    rows.filter(t => t.includes(BEFORE ? HOST : 'Crew owner')).length === (BEFORE ? 2 : 1))
  check(`[${theme}] no page errors`, errors.length === 0)
  if (errors.length) console.log(errors.join('\n'))
  await noNotice('menu')
  await page.screenshot({ path: resolve(OUT, `crew-owner-label-${variant}-${theme}-menu.png`) })
  await ctx.close()
}
await browser.close()
await server.close()
if (failures) {
  console.error(`${failures} check(s) failed`)
  process.exit(1)
}
