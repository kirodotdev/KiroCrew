/**
 * The sidebar row's Fork chat button while a fork is in flight, against the real
 * built SPA with a stubbed API. The fork request is held open until the harness
 * releases it, so the in-flight state can be photographed and timed.
 * Usage: node scripts/capture-fork-pending.mjs [outDir] [--dist <dir>] [--report]
 *   --dist    serve another build (a base build, for a before shot)
 *   --report  print what each check found instead of failing on it
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const args = process.argv.slice(2)
const flag = name => { const i = args.indexOf(name); return i < 0 ? null : args.splice(i, 2)[1] }
const DIST = flag('--dist') || DEFAULT_DIST
const REPORT = args.includes('--report') ? (args.splice(args.indexOf('--report'), 1), true) : false
const OUT = resolve(args[0] || '../temp-screenshots/fork-pending')
mkdirSync(OUT, { recursive: true })

const now = Math.floor(Date.now() / 1000)
const slot = (key, title, ageS) => ({
  key, title, running: false, messages: 12, agent: 'kirocrew', modified: now - ageS,
  last_ts: new Date(Date.now() - ageS * 1000).toISOString(), folder_id: '',
})
const SOURCE = 'chat-7-1790000000'
const SOURCE_TITLE = 'Debug the slow fork on long chats'
const CHILD = 'chat-9-1790000500'
const slots = [
  slot('chat-3-1790000300', 'Review the release notes', 120),
  slot(SOURCE, SOURCE_TITLE, 600),
  slot('chat-5-1790000100', 'Plan the cache follow-ups', 1800),
]

const results = []
let failures = 0
const check = (name, ok, detail = '') => {
  results.push(`${ok ? 'ok  ' : 'FAIL'} ${name}${detail ? ` -- ${detail}` : ''}`)
  if (!ok) failures++
}

/** A fork request the harness answers by hand. */
function heldFork() {
  let release = () => {}
  const released = new Promise(r => { release = r })
  let calls = 0
  const handler = async (path, route) => {
    if (!/^\/api\/chat\/slots\/[^/]+\/fork$/.test(path) || route.request().method() !== 'POST') return false
    calls++
    await released
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ ok: true, key: CHILD, title: `↳ Fork of ${SOURCE_TITLE}`, messages: 12, folder_id: '' }),
    })
    return true
  }
  return { handler, release, calls: () => calls }
}

async function open(browser, { theme = 'dark', video = false, fork }) {
  const ctx = await browser.newContext({
    viewport: { width: 1280, height: 760 },
    ...(video ? { recordVideo: { dir: OUT, size: { width: 1280, height: 760 } } } : {}),
  })
  const page = await ctx.newPage()
  logPageProblems(page)
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  await stubDashboardApi(page, {
    slots, theme,
    localStorageEntries: { 'mc-onboarded': '1', 'mc-lang': 'en', 'mc-session-stale-collapse-ms': '0', 'mc-last-slot': slots[0].key },
    extra: fork.handler,
  })
  await page.goto(`${base}/chat?sid=${slots[0].key}`)
  await page.locator(`[data-session-row="${SOURCE}"]`).waitFor({ timeout: 15_000 })
  await page.waitForTimeout(600)
  return { ctx, page, errors }
}

const row = page => page.locator(`[data-session-row="${SOURCE}"]`)
const forkBtn = page => row(page).locator('[data-ui-location="sessions.row-duplicate"]')
const groupOpacity = page => forkBtn(page).evaluate(el => getComputedStyle(el.parentElement).opacity)

let base
async function run() {
  const served = await serveDist(DIST)
  base = served.base
  const browser = await chromium.launch()
  try {
    for (const theme of ['dark', 'light']) {
      const fork = heldFork()
      const { ctx, page, errors } = await open(browser, { theme, video: theme === 'dark', fork })
      await row(page).hover()
      await page.waitForTimeout(250)
      if (theme === 'dark') await page.screenshot({ path: resolve(OUT, `fork-01-hover-${theme}.png`) })
      check(`[${theme}] resting label`, (await forkBtn(page).getAttribute('aria-label')) === 'Fork chat')
      const clickedAt = Date.now()
      await forkBtn(page).click()
      await page.waitForTimeout(150)
      // Move off the row, as a reader does after a click: the hover actions
      // would fade out and take any feedback with them.
      await page.mouse.move(900, 400)
      await page.waitForTimeout(600)
      check(`[${theme}] one fork request in flight`, fork.calls() === 1, `calls=${fork.calls()}`)
      const label = await forkBtn(page).getAttribute('aria-label')
      const busy = await forkBtn(page).getAttribute('aria-busy')
      const spinning = await forkBtn(page).locator('svg.animate-spin').count()
      const opacity = await groupOpacity(page)
      check(`[${theme}] in-flight label reads Forking…`, label === 'Forking…', `label=${label}`)
      check(`[${theme}] in-flight button is aria-busy`, busy === 'true', `aria-busy=${busy}`)
      check(`[${theme}] in-flight icon spins`, spinning === 1, `spinners=${spinning}`)
      check(`[${theme}] actions stay visible with the pointer off the row`, opacity === '1', `opacity=${opacity}`)
      await page.screenshot({ path: resolve(OUT, `fork-02-in-flight-${theme}.png`) })
      await page.waitForTimeout(theme === 'dark' ? 1400 : 0)
      fork.release()
      await page.locator(`[data-session-row="${CHILD}"]`).waitFor({ timeout: 10_000 })
      await page.waitForTimeout(700)
      check(`[${theme}] the fork opened`, page.url().includes(CHILD), page.url())
      check(`[${theme}] label returns to Fork chat`, (await forkBtn(page).getAttribute('aria-label')) === 'Fork chat')
      check(`[${theme}] no busy marker after settle`, (await forkBtn(page).getAttribute('aria-busy')) === null)
      if (theme === 'dark') await page.screenshot({ path: resolve(OUT, `fork-03-opened-${theme}.png`) })
      check(`[${theme}] no page errors`, errors.length === 0, errors.join(' | '))
      results.push(`     [${theme}] click to release: ${Date.now() - clickedAt} ms`)
      await ctx.close()
    }
    // Phone: the row shows only its ⋮ menu, and Fork chat is a menu item.
    {
      const fork = heldFork()
      const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true })
      const page = await ctx.newPage()
      logPageProblems(page)
      await stubDashboardApi(page, {
        slots, theme: 'dark', extra: fork.handler,
        localStorageEntries: { 'mc-onboarded': '1', 'mc-lang': 'en', 'mc-session-stale-collapse-ms': '0', 'mc-sidebar-pinned': 'true' },
      })
      await page.goto(`${base}/chat?sid=${slots[0].key}`)
      await page.getByRole('button', { name: 'Toggle sessions' }).click({ timeout: 20_000 })
      const trigger = row(page).getByRole('button', { name: 'More options' })
      await trigger.waitFor({ timeout: 20_000 })
      await page.waitForTimeout(800)
      await trigger.click()
      await page.getByRole('menuitem', { name: 'Fork chat' }).click()
      await page.waitForTimeout(700)
      const spinning = await trigger.locator('svg.animate-spin').count()
      check('[phone] the row ⋮ spins while the fork runs', spinning === 1, `spinners=${spinning}`)
      const describedBy = async () => trigger.evaluate(el => {
        const id = el.getAttribute('aria-describedby')
        return id ? document.getElementById(id)?.textContent ?? '(missing)' : null
      })
      const busyNote = await describedBy()
      const busy = await trigger.getAttribute('aria-busy')
      check('[phone] the ⋮ is described as Forking… while the fork runs', busyNote === 'Forking…', `description=${busyNote}`)
      check('[phone] the ⋮ is aria-busy while the fork runs', busy === 'true', `aria-busy=${busy}`)
      await page.screenshot({ path: resolve(OUT, 'fork-04-in-flight-phone.png') })
      fork.release()
      await page.waitForURL(u => u.toString().includes(CHILD), { timeout: 10_000 })
      // Opening the fork closes the phone drawer; once it has slid shut, reopen
      // it to see the row again.
      await page.waitForTimeout(1200)
      if (!(await trigger.isVisible())) await page.getByRole('button', { name: 'Toggle sessions' }).click()
      await trigger.waitFor({ timeout: 10_000 })
      await page.waitForTimeout(600)
      check('[phone] the ⋮ is back after the fork settles', (await trigger.locator('svg.animate-spin').count()) === 0 && (await trigger.locator('svg').count()) === 1)
      const restNote = await describedBy()
      check('[phone] the ⋮ has no fork description or busy marker after settle', restNote === null && (await trigger.getAttribute('aria-busy')) === null, `description=${restNote}`)
      await ctx.close()
    }
  } finally {
    await browser.close()
    served.srv.close()
  }
}

await run()
console.log(results.join('\n'))
console.log(failures ? `${failures} check(s) FAILED` : 'all checks OK')
process.exit(failures && !REPORT ? 1 : 0)
