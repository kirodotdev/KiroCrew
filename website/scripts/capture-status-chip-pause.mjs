/**
 * Status chips narrowing, hovered, and with Pinned paused, at the default sidebar
 * width; the session list under them, so the pinned band's divider shows; then
 * the filter menu reading "Pause all" with Pinned marked as following the other
 * filters, then "Resume all" with plain "paused". Last, every locale's paused
 * Pinned chip, failing if its label is cut off.
 * Usage: node scripts/<this file> [outDir] [--dist <dir>] [--report]
 *   --dist    serve another build (a base build, for a before shot)
 *   --report  print what each check found instead of failing on it
 */
import { chromium } from 'playwright'
import { mkdirSync, readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const args = process.argv.slice(2)
const flag = name => { const i = args.indexOf(name); return i < 0 ? null : args.splice(i, 2)[1] }
const DIST = flag('--dist') || DEFAULT_DIST
const REPORT = args.includes('--report') ? (args.splice(args.indexOf('--report'), 1), true) : false
const OUT = args[0] || '../temp-screenshots/status-chip-pause'
mkdirSync(OUT, { recursive: true })

const LOCALES = fileURLToPath(new URL('../src/i18n/locales/', import.meta.url))
const catalog = lang => JSON.parse(readFileSync(join(LOCALES, lang === 'en' ? 'en.manual.json' : `${lang}.json`), 'utf-8'))
const EN = catalog('en').pages.chatSidebar
const PINNED_SUFFIX = EN.pinned_paused_suffix
const PAUSED_PINNED_TITLE = EN.paused_pinned_chip_title.replace('{{filter}}', EN.filter_pinned)

const now = Math.floor(Date.now() / 1000)
const slot = (key, title, running, ageS, pinned = false) => ({
  key, title, running, messages: 3, agent: 'kirocrew', modified: now - ageS, pinned,
  last_ts: new Date(Date.now() - ageS * 1000).toISOString(), folder_id: '',
})
const slots = [
  slot('c-pin-run', 'Ship the sidebar fix', true, 30, true),
  slot('c-pin-idle', 'Weekly planning notes', false, 600, true),
  slot('c-run-1', 'Build the release bundle', true, 60),
  slot('c-run-2', 'Deploy to staging', true, 120),
  slot('c-idle-1', 'Review CR feedback', false, 300),
]

const FILTER_BTN = 'button[aria-label^="Sort and filter sessions"]'
// stored = [unread, running, pinned]: '0' off, '1' on, '2' on but paused.
const FRAMES = [
  { name: 'shot-01-all-narrowing', stored: ['0', '1', '1'], list: true },
  { name: 'shot-02-hover-running', stored: ['0', '1', '1'], hover: 'running', expectHint: 'pause' },
  { name: 'shot-03-pinned-paused', stored: ['0', '1', '2'], list: true, expectState: PINNED_SUFFIX, expectTitle: PAUSED_PINNED_TITLE },
  { name: 'shot-04-hover-paused-pinned', stored: ['0', '1', '2'], hover: 'pinned', expectHint: 'resume' },
  { name: 'shot-05-menu-pause-all', stored: ['0', '1', '2'], menu: 'Pause all filters', menuPinned: `· ${PINNED_SUFFIX}` },
  { name: 'shot-06-menu-resume-all', stored: ['0', '2', '2'], menu: 'Resume all filters', menuPinned: '· paused' },
]

const problems = []
const check = (ok, msg) => {
  if (ok) return
  if (!REPORT) throw new Error(msg)
  problems.push(msg)
}

function union(a, b) {
  const x = Math.min(a.x, b.x), y = Math.min(a.y, b.y)
  return { x, y, width: Math.max(a.x + a.width, b.x + b.width) - x, height: Math.max(a.y + a.height, b.y + b.height) - y }
}

async function openSidebar(browser, stored, lang = 'en') {
  const page = await browser.newPage()
  await page.setViewportSize({ width: 1280, height: 800 })
  logPageProblems(page)
  const [unread, running, pinned] = stored
  await stubDashboardApi(page, {
    slots,
    theme: 'dark',
    localStorageEntries: {
      'mc-onboarded': '1',
      'mc-lang': lang,
      'mc-session-stale-collapse-ms': '0',
      'mc-session-unread-only': unread,
      'mc-session-running-only': running,
      'mc-session-pinned-only': pinned,
    },
  })
  await page.goto(`${base}/chat`)
  await page.locator('[data-testid="filter-chip-pinned"]').waitFor({ timeout: 15_000 })
  await page.waitForTimeout(500)
  return page
}

// The chip's label span truncates with an ellipsis; a wider content box than
// its own box means the reader sees "…" instead of the end of the label.
const chipCut = page => page.locator('[data-testid="filter-chip-pinned-toggle"] .truncate')
  .evaluate(el => ({ cut: el.scrollWidth > el.clientWidth, text: el.textContent, width: el.clientWidth, needs: el.scrollWidth }))

let base
async function run() {
  const served = await serveDist(DIST)
  base = served.base
  const browser = await chromium.launch()
  try {
    for (const frame of FRAMES) {
      const page = await openSidebar(browser, frame.stored)
      const pinnedChip = page.locator('[data-testid="filter-chip-pinned"]')
      if (frame.hover) {
        const toggle = page.locator(`[data-testid="filter-chip-${frame.hover}-toggle"]`)
        await toggle.hover()
        await page.waitForTimeout(200)
        const after = await toggle.evaluate(el => { const s = getComputedStyle(el, '::after'); return { display: s.display, content: s.content } })
        check(after.display !== 'none' && after.content.includes(frame.expectHint), `${frame.name}: hover hint not shown ${JSON.stringify(after)}`)
      }
      if (frame.expectState) {
        const state = page.locator('[data-testid="filter-chip-pinned-toggle"] [data-chip-state]')
        check((await state.isVisible()) && (await state.innerText()).includes(frame.expectState), `${frame.name}: paused state reads ${JSON.stringify(await state.innerText())}`)
        const cut = await chipCut(page)
        check(!cut.cut, `${frame.name}: chip label is cut off at ${cut.width}px: ${JSON.stringify(cut.text)}`)
        const title = await page.locator('[data-testid="filter-chip-pinned-toggle"]').getAttribute('title')
        check(title === frame.expectTitle, `${frame.name}: paused chip tooltip reads ${JSON.stringify(title)}`)
        const clearTitle = await page.locator('[data-testid="filter-chip-pinned-clear"]').getAttribute('title')
        check(clearTitle === 'Clear Pinned filter', `${frame.name}: × tooltip reads ${JSON.stringify(clearTitle)}`)
        console.log(`     chip ${JSON.stringify(cut.text)} (${cut.needs}/${cut.width}px, cut=${cut.cut}); tooltip ${JSON.stringify(title)}; × ${JSON.stringify(clearTitle)}`)
      }
      const field = await page.locator('[data-testid="search-field-glass"]').first().boundingBox()
      const row = await pinnedChip.locator('xpath=..').boundingBox()
      let box = union(field, row)
      if (frame.list) {
        // Down to the last session row, so the divider under the pinned band shows.
        const rows = page.locator('[data-session-row]')
        box = union(box, await rows.nth((await rows.count()) - 1).boundingBox())
        const dividers = await page.locator('[data-testid="pinned-session-divider"]').evaluateAll(els => els.map(el => ({
          caption: el.textContent || '',
          // Preflight gives every element a solid 0px border, so count widths, not styles.
          lines: el.textContent ? 0 : [getComputedStyle(el).borderTopWidth, getComputedStyle(el).borderBottomWidth].filter(w => parseFloat(w) > 0).length || 1,
        })))
        console.log(`     dividers ${JSON.stringify(dividers)}`)
        if (frame.expectState) check(dividers.every(d => d.lines === 1), `${frame.name}: a divider under an uncaptioned band is doubled: ${JSON.stringify(dividers)}`)
      }
      if (frame.menu) {
        await page.click(FILTER_BTN)
        const item = page.locator('[data-testid="filter-pause-all"]')
        await item.waitFor({ timeout: 5_000 })
        await page.waitForTimeout(300)
        check((await item.innerText()).includes(frame.menu), `${frame.name}: menu row reads ${JSON.stringify(await item.innerText())}`)
        const pinnedRow = page.getByRole('menuitem').filter({ hasText: /^Pinned/ }).first()
        const pinnedText = (await pinnedRow.innerText()).trim()
        check(pinnedText.endsWith(frame.menuPinned), `${frame.name}: paused Pinned menu row reads ${JSON.stringify(pinnedText)}`)
        box = union(box, await page.locator('[role="menu"]').boundingBox())
      }
      await page.screenshot({
        path: join(OUT, `${frame.name}.png`),
        clip: { x: Math.floor(box.x - 12), y: Math.floor(box.y - 8), width: Math.ceil(box.width + 24), height: Math.ceil(box.height + 16) },
      })
      console.log(`  -> ${frame.name}.png`)
      await page.close()
    }
    // Every catalog, not only English: the chip has the same width in each.
    const langs = readdirSync(LOCALES).filter(f => /^[a-z]{2}(-[A-Z]{2})?\.json$/.test(f) && f !== 'en-XA.json')
      .map(f => f.replace('.json', ''))
    for (const lang of langs) {
      const page = await openSidebar(browser, ['0', '1', '2'], lang)
      const cut = await chipCut(page)
      console.log(`     ${lang}: ${JSON.stringify(cut.text)} (${cut.needs}/${cut.width}px, cut=${cut.cut})`)
      check(!cut.cut, `${lang}: paused Pinned chip label is cut off: ${JSON.stringify(cut.text)}`)
      await page.close()
    }
  } finally {
    await browser.close()
    served.srv.close()
  }
  if (problems.length) console.log(`\n${problems.length} check(s) did not hold:\n  ${problems.join('\n  ')}`)
}

run().catch(err => { console.error(err); process.exit(1) })
