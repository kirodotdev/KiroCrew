/**
 * Screenshots: the Background tasks bar once every task ended, collapsed, in a
 * Bot's chat on the Members page. `--expect=before` asserts no Hide on the
 * header line, `after` asserts it is there, that Tab reaches it, that Enter
 * hides the bar, and frames the expanded bar too.
 *
 * Usage (two shells, from website/):
 *   npx vite --host 127.0.0.1 --port 6835 --strictPort
 *   node scripts/capture-dock-close.mjs http://127.0.0.1:6835 ../temp-screenshots/dock-close --expect=after
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { routeMembersApi } from './lib/members-fixtures.mjs'

const positional = process.argv.slice(2).filter(a => !a.startsWith('--'))
const BASE = positional[0] || 'http://127.0.0.1:6835'
const OUT = positional[1] || '../temp-screenshots/dock-close'
const EXPECT = (process.argv.find(a => a.startsWith('--expect=')) || '--expect=after').slice('--expect='.length)
const THEME = (process.argv.find(a => a.startsWith('--theme=')) || '--theme=dark').slice('--theme='.length)
mkdirSync(OUT, { recursive: true })

const SLOT = 'member-radar'
const THREAD = [
  { role: 'user', content: 'Find the Slack secret JSON key names in the KiroTunnels source.', ts: new Date(Date.now() - 240_000).toISOString() },
  { role: 'assistant', content: 'Done: the keys are `bot_token` and `app_token`.', ts: new Date(Date.now() - 60_000).toISOString() },
]
const ended = new Date(Date.now() - 60_000).toISOString()
const TASKS = {
  slot: SLOT, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, wake_paused_until: null,
  tasks: [{
    id: 'toolu_1', slot: SLOT, backend: 'kas', kind: 'subagent', description: 'Find Slack secret JSON key names in KiroTunnels source', status: 'completed',
    stop_reason: null, started_at: new Date(Date.now() - 200_000).toISOString(), ended_at: ended, duration_ms: 140_000, exit_code: 0,
    tool_call_id: 'toolu_1', can_cancel: false, can_read_output: true, updated_at: ended,
  }],
}

let failed = false
function check(name, ok, detail) {
  console.log(`${name}: ${ok ? 'OK' : 'MISMATCH'} ${detail}`)
  if (!ok) failed = true
}

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1280, height: 820 }, deviceScaleFactor: 1 })
await page.addInitScript(() => localStorage.setItem('mc.backgroundTasksDock.collapsed', '1'))
await routeMembersApi(page, { key: SLOT, title: 'radar', running: false, messages: THREAD })
// Registered last, so it answers first.
await page.route(u => new URL(u).pathname.endsWith('/background-tasks'), route => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(TASKS) }))
await page.goto(`${BASE}/capture/members-page.html?theme=${THEME}&route=%2Fmembers%3Fmember%3Dradar`)
await page.waitForSelector('[data-capture-root]')
await page.getByTestId('background-tasks-section').waitFor({ timeout: 15_000 })
await page.waitForTimeout(600)
const inHeader = () => page.getByTestId('background-tasks-toggle').locator('xpath=..').getByTestId('background-tasks-hide').count()
const shown = await inHeader()
check(`01-collapsed (${EXPECT})`, EXPECT === 'before' ? shown === 0 : shown === 1, `hideInHeader=${shown}`)
await page.screenshot({ path: `${OUT}/01-collapsed-${EXPECT}-${THEME}.png` })
if (EXPECT === 'after') {
  await page.getByTestId('background-tasks-toggle').click()
  await page.waitForTimeout(500)
  const hides = await page.getByTestId('background-tasks-hide').count()
  check('04-expanded', hides === 1 && await inHeader() === 1, `hides=${hides}`)
  await page.screenshot({ path: `${OUT}/04-expanded-${THEME}.png` })
  await page.getByTestId('background-tasks-toggle').click()
  await page.waitForTimeout(500)
  // Reach it with Tab from the title, so the keyboard focus ring shows.
  await page.getByTestId('background-tasks-toggle').focus()
  await page.keyboard.press('Tab')
  check('02-focused', await page.evaluate(() => document.activeElement?.getAttribute('data-testid')) === 'background-tasks-hide', 'Tab reaches Hide')
  await page.waitForTimeout(200)
  await page.screenshot({ path: `${OUT}/02-focused-${THEME}.png` })
  await page.keyboard.press('Enter')
  await page.waitForTimeout(600)
  const left = await page.getByTestId('background-tasks-section').count()
  check('03-closed', left === 0, `section=${left}`)
  await page.screenshot({ path: `${OUT}/03-closed-${THEME}.png` })
}
await browser.close()
if (failed) { console.error('CAPTURE FAILED'); process.exit(1) }
console.log('all frames verified')
