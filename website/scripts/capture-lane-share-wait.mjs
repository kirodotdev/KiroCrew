/**
 * Frames of a start the per-lane memory share holds: the queued chip and the
 * chat sidebar row while it waits, then a wave where it reached the max wait
 * beside a start the memory floor held, on the chat's run card and in the
 * Subagents panel.
 *
 * Asserts before writing each file. With `--gate main` (what the gate sent
 * before it named the share) the chip and the share-held members read as low
 * memory; otherwise the chip says "waiting for their turn" and names no memory
 * in each of its three tails, the card and the panel give each member the
 * reason it ended with (one share-held member, then two), and the sidebar row
 * reads "Others go first" in full at the sidebar's narrowest and default widths.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6824 --strictPort   # in another shell
 *   node scripts/capture-lane-share-wait.mjs <baseUrl> <outDir> [--gate main]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const BASE = process.argv[2] || 'http://127.0.0.1:6824'
const OUT = process.argv[3] || '../temp-screenshots/lane-share-wait'
const gateMain = process.argv.includes('--gate') && process.argv[process.argv.indexOf('--gate') + 1] === 'main'
const query = gateMain ? '&gate=main' : ''
// The memory-wait harness, with the share hold's fixtures.
const HARNESS = `${BASE}/capture/memory-wait-never-started.html?wave=lane-share`
const label = gateMain ? 'before' : 'after'
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch({ executablePath: chromiumExecutable() })
const page = await browser.newPage({ viewport: { width: 444, height: 900 }, deviceScaleFactor: 2 })
let failed = false

const check = (name, ok, detail) => {
  console.log(`${name}: ${ok ? 'OK' : 'MISMATCH'} ${JSON.stringify(detail)}`)
  if (!ok) failed = true
  return ok
}

// The chip's three tails: the 30-minute bound, no bound in the frame (an older
// gateway), and no time limit (`agent.subagent_queue_max_wait_secs` = 0).
const SHARE_CHIP = 'waiting for their turn — subagents in another lane are waiting to start and this lane already runs its share'
const FLOOR_CHIP = 'waiting to start — not enough free memory; free up memory to continue'
const CHIPS = [
  { name: 'chip', bound: '', tail: '; they never start if it stays held for 30 minutes', mainTail: '; they never start if memory stays short for 30 minutes' },
  { name: 'chip-no-bound', bound: '&bound=none', tail: '', mainTail: '' },
  { name: 'chip-no-limit', bound: '&bound=0', tail: '; they wait with no time limit', mainTail: '; they wait with no time limit' },
]
// The run card and the panel: one or two members the share held, beside one the floor held.
const ENDED = [
  { name: 'ended', shared: 1 },
  { name: 'ended-many', shared: 2 },
]
// The sidebar at its narrowest (`SIDEBAR_MIN`, website/src/pages/chat/sidebarWidth.ts)
// and at its default width (no stored width), one viewport wide enough for each.
const SIDEBAR_MIN = 180
const SIDEBAR_DEFAULT = 260
const SIDEBARS = [
  { name: 'sidebar-narrow', viewport: 460, width: SIDEBAR_MIN },
  { name: 'sidebar-default', viewport: 900, width: SIDEBAR_DEFAULT },
]

for (const theme of ['dark', 'light']) {
  for (const { name, bound, tail, mainTail } of CHIPS) {
    await page.goto(`${HARNESS}&scene=chip${bound}&theme=${theme}${query}`)
    const banner = page.getByTestId('subagent-queued-banner')
    await banner.waitFor()
    const chip = (await banner.innerText()).replace(/\s+/g, ' ').trim()
    const chipOk = gateMain
      ? chip === `2 ${FLOOR_CHIP}${mainTail}`
      : chip === `2 ${SHARE_CHIP}${tail}` && !/memory/.test(chip)
    if (check(`${label} ${theme} ${name}`, chipOk, chip)) {
      await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${label}-${name}-${theme}.png` })
    }
  }

  for (const { name, shared } of ENDED) {
    await page.goto(`${HARNESS}&scene=ended&shared=${shared}&theme=${theme}${query}`)
    await page.getByTestId('subagent-run-card').waitFor()
    // Expand each panel card so its notice shows.
    const headers = page.locator('[data-capture-panel] [role="button"][aria-expanded="false"]')
    for (let i = (await headers.count()) - 1; i >= 0; i--) await headers.nth(i).click()
    await page.waitForTimeout(300)
    const notes = await page.getByTestId('subagent-card-never-started-reason').allInnerTexts()
    const panel = await page.locator('[data-capture-panel]').innerText()
    // The `_one` and `_other` plural forms of the share's note.
    const shareNote = shared === 1
      ? '1 never started — waiting for its turn'
      : `${shared} never started — waiting for their turn`
    const endedOk = gateMain
      ? notes.length === 1 && notes[0].includes(`${shared + 1} never started — not enough memory freed up in time`)
      : notes.length === 2
        && notes[0].includes(shareNote)
        && notes[1].includes('1 never started — not enough memory freed up in time')
        && panel.includes('Never started')
        && !/\bError\b/.test(panel)
        && panel.split('Waited too long for its turn').length - 1 === shared
        && panel.includes('Not enough memory freed up in time; free up memory, then use “Retry failed”')
    if (check(`${label} ${theme} ${name}`, endedOk, { notes })) {
      await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${label}-${name}-${theme}.png` })
    }
  }

  // The chat sidebar: the share-held chat's row above a floor-held chat's row.
  for (const { name, viewport, width } of SIDEBARS) {
    const sidebar = await browser.newPage({ viewport: { width: viewport, height: 420 }, deviceScaleFactor: 2 })
    await stubDashboardApi(sidebar, { theme, preserveStorage: true })
    // The dev server's own modules (`/src/api/*.ts`) match the stub's `**/api/**`:
    // registered last, this route wins and sends them to the server.
    await sidebar.route(/\/src\//, route => route.continue())
    await sidebar.goto(`${BASE}/capture/lane-share-sidebar.html?theme=${theme}${query}`)
    await sidebar.locator('[data-session-row="chat-floor"]').waitFor()
    await sidebar.waitForTimeout(800)
    const root = await sidebar.locator('[role="region"]:has([data-session-row])').first().boundingBox()
    const badges = await sidebar.getByTestId('session-subagents-waiting').allInnerTexts()
    // The label shown in full, not cut: its text box is no wider than its row allows.
    const cut = await sidebar.getByTestId('session-subagents-waiting').first().evaluate(el => {
      const span = el.querySelector('.truncate') ?? el
      return span.scrollWidth > span.clientWidth
    })
    const sidebarOk = Math.round(root?.width ?? 0) === width && (gateMain
      ? badges.length === 2 && badges.every(text => text.includes('Waiting for free RAM'))
      : badges.length === 2 && badges[0].includes('Others go first') && !cut && badges[1].includes('Waiting for free RAM'))
    if (check(`${label} ${theme} ${name}`, sidebarOk, { width: root?.width, badges, cut })) {
      await sidebar.screenshot({ path: `${OUT}/${label}-${name}-${theme}.png`, clip: { x: 0, y: 0, width: 460, height: 420 } })
    }
    await sidebar.close()
  }
}

await browser.close()
process.exit(failed ? 1 : 0)
