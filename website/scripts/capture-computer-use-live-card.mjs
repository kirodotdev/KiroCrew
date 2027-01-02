/**
 * Screenshots of the computer use live card in the chat, in each of its faces, via
 * the capture/computer-use-live-card harness. Each scene asserts the card rendered
 * the state it claims before shooting, so a frame can never quietly show a
 * different face. `compare` also asserts the browser card above it is live. `tip` is
 * `waiting-off` with the empty picture's info tip open, and `narrow` is `off` in a
 * 360 px window, where the footer wraps, as are `narrow-another`,
 * `narrow-no-desktop` and `narrow-ended`.
 *
 * Usage: node scripts/capture-computer-use-live-card.mjs <viteBase> <outDir>
 */
import { mkdirSync } from 'node:fs'
import { chromium } from 'playwright'

import { chromiumExecutable } from './lib/chromium-executable.mjs'

const base = process.argv[2] || 'http://localhost:5199'
const out = process.argv[3] || '../temp-screenshots/computer-use-live-card'
mkdirSync(out, { recursive: true })

const SCENES = [
  ['live', 'live', 'dark'], ['live', 'live', 'light'], ['paused', 'paused', 'dark'], ['paused', 'paused', 'light'],
  ['another', 'paused', 'dark'], ['another', 'paused', 'light'], ['stale', 'paused', 'dark'], ['stale', 'paused', 'light'],
  ['off', 'off', 'dark'], ['off', 'off', 'light'], ['relay', 'relay', 'dark'], ['relay', 'relay', 'light'],
  ['waiting', 'waiting', 'dark'], ['waiting', 'waiting', 'light'],
  ['waiting-off', 'off', 'dark'], ['waiting-off', 'off', 'light'], ['busy', 'paused', 'dark'], ['busy', 'paused', 'light'],
  ['ended', 'ended', 'dark'], ['ended', 'ended', 'light'],
  ['tip', 'off', 'light'], ['narrow', 'off', 'light'],
  ...['light', 'dark'].flatMap(theme => [
    ['stopped-off', 'paused', theme], ['back-on', 'relay', theme], ['stopped-disabled', 'paused', theme], ['unsupported', 'paused', theme],
    ['first-shot', 'paused', theme], ['first-denied', 'paused', theme], ['first-check', 'paused', theme], ['first-no-desktop', 'paused', theme],
    ...['screen_locked', 'lock_unreadable', 'observation_withheld', 'no_screen_recording', 'no_desktop_session', 'not_driving', 'stalled', 'not_allowed'].map(r => [`reason-${r}`, 'paused', theme]),
    ['app-screenshots-denied', 'paused', theme], ['full-screen-locked', 'paused', theme], ['narrow-another', 'paused', theme], ['narrow-no-desktop', 'paused', theme], ['narrow-ended', 'ended', theme],
  ]),
  ['expanded', 'live', 'dark'], ['staged', 'live', 'dark'], ['sticky', 'live', 'dark'],
  ['compare', 'live', 'dark'], ['compare', 'live', 'light'],
]
const BUSY_LINE = 'Live view starts when another one ends.'
/** What the empty picture says before the first one, and the info tip beside it. */
const EMPTY_LINE = 'No picture yet.'
const EMPTY_TIP = 'Windows with a password field are never shown.'
/** What it says when no picture can come: no tip stands beside it. */
const NO_PICTURE_LINE = 'No picture.'
const noneComes = scene => ['first-denied', 'first-check', 'first-no-desktop', 'narrow-no-desktop'].includes(scene)
const NO_DESKTOP_LINE = "Live view stopped: can't reach a desktop. Run Kiro Crew in a signed-in desktop, or start a private desktop on Linux."
const ON_LINE = 'Live view is on, waiting to start. This picture is from earlier.'
/** The words beside screenshots denied where no link can open their switch. */
const MAC_APP_LINE = "Allow screenshots in the Mac app's Settings"
/** What the footer of each face that is not live must say of the live view, and nothing
 *  more; null where the picture says it all. */
const FOOTER = {
  'stopped-off': 'Live view stopped: turned off in Settings', 'stopped-disabled': 'Live view stopped: Computer Use off',
  'reason-screen_locked': 'Live view paused: screen locked', 'reason-lock_unreadable': "Live view paused: can't check the screen lock", 'reason-observation_withheld': 'Live view stopped: screenshots denied', 'app-screenshots-denied': 'Live view stopped: screenshots denied',
  'reason-no_screen_recording': null, 'first-check': null,
  'reason-no_desktop_session': NO_DESKTOP_LINE, 'reason-not_driving': 'Live view paused: window not in use',
  'reason-stalled': 'Live view paused: capture too slow', 'reason-not_allowed': 'Live view stopped: Computer Use not allowed here',
  'first-denied': 'Live view stopped: screenshots denied', 'first-no-desktop': NO_DESKTOP_LINE, 'narrow-no-desktop': NO_DESKTOP_LINE, live: 'Live view, read-only',
  unsupported: 'Live view not available here', 'first-shot': "Live view waits for the agent's first screenshot",
   narrow: 'Live view is off', tip: 'Live view is off', off: 'Live view is off', relay: null, 'back-on': ON_LINE, stale: null, waiting: 'Read-only', 'waiting-off': 'Live view is off' }
/** The faces before the first picture. */
const isWaiting = scene => scene.startsWith('waiting') || scene === 'tip' || scene.startsWith('first-') || scene === 'narrow-no-desktop'
/** The scenes that show another scene's page. */
const PAGE_OF = { staged: 'expanded', tip: 'waiting-off', narrow: 'off', 'narrow-another': 'another', 'narrow-ended': 'ended', 'narrow-no-desktop': 'first-no-desktop', 'full-screen-locked': 'reason-screen_locked&expand=1', 'app-screenshots-denied': 'reason-observation_withheld&app=1', 'first-denied': 'first-denied&app=1' }
/** The faces whose footer gives the time of the picture it keeps. */
const TIMED = new Set([
  'reason-screen_locked', 'reason-lock_unreadable', 'reason-observation_withheld', 'app-screenshots-denied', 'reason-no_screen_recording', 'reason-no_desktop_session', 'reason-not_driving', 'reason-stalled', 'reason-not_allowed',
  'off', 'narrow', 'relay', 'back-on', 'stale', 'stopped-off', 'stopped-disabled', 'unsupported'])
/** The header names the window's app alone, or the agent's window when no picture names one. */
const APP = scene => (isWaiting(scene) || scene === 'busy' ? "Agent's window" : 'TextEdit')
const ROW = '/settings/computer-use?highlight='
/** Each link's words and the Settings row it opens; every other scene shows none. */
const LIVE_LINK = ['Turn on in Settings', `${ROW}computer-use.live-view-of-the-agent-s-window`]
const LINK = {
  'stopped-disabled': ['Turn on Computer Use in Settings', `${ROW}computer-use.enable-computer-use`],
  'first-denied': ['Allow screenshots in Settings', `${ROW}key%3Adesktop-agent-screenshots`],
  'app-screenshots-denied': ['Allow screenshots in Settings', `${ROW}key%3Adesktop-agent-screenshots`],
  'reason-no_screen_recording': ['Allow Screen Recording in Settings', `${ROW}key%3Acomputer-use-status`],
  'first-check': ['Run check in Settings', `${ROW}key%3Acomputer-use-status`],
}
/** The line over a frame whose stream waits for another held window. */
const ANOTHER_LINE = 'Live view paused: another window is busy. Resumes by itself.'

const b = await chromium.launch({ executablePath: chromiumExecutable() })
try {
  for (const [scene, state, theme] of SCENES) {
    // Tall enough for `compare` to hold both cards on screen, since a card off screen does not watch.
    const height = scene === 'compare' ? 1400 : 760
    const p = await (await b.newContext({ viewport: { width: scene.startsWith('narrow') ? 360 : 1100, height }, deviceScaleFactor: 2 })).newPage()
    const problems = []
    p.on('pageerror', e => problems.push(String(e)))
    // `staged` is the expanded scene with the sheet hidden, to show the card's line behind it.
    const page = PAGE_OF[scene] ?? scene
    await p.goto(`${base}/capture/computer-use-live-card.html?scene=${page}&theme=${theme}`, { waitUntil: 'networkidle' })
    await p.locator('html[data-capture-ready="1"]').waitFor({ timeout: 30_000 })
    const card = p.locator('[data-testid="computer-use-live-card"]')
    const got = await card.getAttribute('data-state')
    if (got !== state) throw new Error(`scene=${scene} rendered state=${got}, expected ${state}`)
    if ((scene === 'expanded' || scene === 'staged') && (await card.getAttribute('data-expanded')) !== 'true') throw new Error(`scene=${scene} is not expanded`)
    if (scene === 'staged') {
      const line = await p.locator('[data-testid="cu-live-staged"]').innerText()
      if (!line.includes('Showing full screen')) throw new Error(`scene=staged line is ${line}`)
      // Hide the sheet and its blurred overlay (the sibling just before it), only for this still.
      await p.evaluate(() => {
        const sheet = document.querySelector('[data-testid="cu-live-sheet"]')
        const overlay = sheet.previousElementSibling
        if (overlay && getComputedStyle(overlay).position === 'fixed') overlay.style.display = 'none'
        sheet.style.display = 'none'
      })
    }
    if (scene in FOOTER) {
      const status = p.locator('[data-testid="cu-live-status"]')
      const footer = (await status.count()) ? await status.innerText() : null
      if (footer !== FOOTER[scene]) throw new Error(`scene=${scene} footer says ${footer}`)
      const link = p.locator('[data-testid="cu-live-settings"]')
      const want = LINK[scene] ?? (state === 'off' || scene === 'stopped-off' ? LIVE_LINK : null)
      const says = (await link.count()) ? [await link.innerText(), await link.getAttribute('href')] : null
      if (String(says) !== String(want)) throw new Error(`scene=${scene} link is ${says}, expected ${want}`)
      const where = p.locator('[data-testid="cu-live-where"]')
      const place = (await where.count()) ? await where.innerText() : null
      if (place !== (scene === 'reason-observation_withheld' ? MAC_APP_LINE : null)) throw new Error(`scene=${scene} names the place as ${place}`)
      // A face with no picture shows the empty state and names no screenshot.
      const relayed = await p.locator('[data-testid="cu-live-relayed"]').count()
      if (isWaiting(scene) && (relayed || !(await p.locator('[data-testid="cu-live-empty"]').count()))) {
        throw new Error(`scene=${scene} shows a picture`)
      }
      if (isWaiting(scene) && (await p.locator('[data-testid="cu-live-empty"]').innerText()).trim() !== (noneComes(scene) ? NO_PICTURE_LINE : EMPTY_LINE)) {
        throw new Error(`scene=${scene} empty picture says ${await p.locator('[data-testid="cu-live-empty"]').innerText()}`)
      }
      if (isWaiting(scene)) {
        const tip = p.locator('[data-testid="cu-live-empty"] button[aria-label="More information"]')
        if (noneComes(scene) ? await tip.count() : (await tip.count()) !== 1 || (await tip.getAttribute('title')) !== EMPTY_TIP) throw new Error(`scene=${scene} password tip is wrong`)
      }
      const time = await p.locator('[data-testid="cu-live-time"]').count()
      if (time !== (TIMED.has(scene) ? 1 : 0)) throw new Error(`scene=${scene} shows ${time} picture times`)
      if (TIMED.has(scene) && !(await p.locator('[data-testid="cu-live-time"]').innerText()).startsWith(scene === 'reason-no_screen_recording' ? 'Last picture ' : scene === 'stale' || scene.startsWith('stopped') || scene.startsWith('reason-') || scene.startsWith('app-') ? 'Last live picture ' : "Agent's screenshot ")) {
        throw new Error(`scene=${scene} time reads ${await p.locator('[data-testid="cu-live-time"]').innerText()}`)
      }
      if (scene === 'stale') {
        // The kept live frame, not a relayed screenshot, and no live badge over it.
        const canvasClass = await p.locator('[data-testid="cu-live-canvas"]').getAttribute('class')
        if (/\bhidden\b/.test(canvasClass ?? '') || relayed) throw new Error('scene=stale does not show the kept live frame')
        if (await p.locator('[data-testid="cu-live-badge"]').count()) throw new Error('scene=stale still shows the live badge')
      }
      if (/relayed/i.test(await card.innerText())) throw new Error(`scene=${scene} names a relayed screenshot`)
    }
    if (scene === 'full-screen-locked') {
      const sheet = await p.locator('[data-testid="cu-live-sheet"]').innerText()
      if (!sheet.includes('Live view paused: screen locked')) throw new Error(`scene=${scene} sheet says ${sheet}`)
    }
    if (scene === 'tip') {
      await p.locator('[data-testid="cu-live-empty"] button[aria-label="More information"]').hover()
      await p.getByText(EMPTY_TIP, { exact: true }).last().waitFor({ state: 'visible', timeout: 5_000 })
    }
    if (scene === 'narrow') {
      const tops = await p.evaluate(() => ['cu-live-status', 'cu-live-settings', 'cu-live-time']
        .map(id => document.querySelector(`[data-testid="${id}"]`).getBoundingClientRect().top))
      if (new Set(tops.map(Math.round)).size < 2) throw new Error(`scene=narrow footer is on one line: ${tops}`)
    }
    if (scene.startsWith('narrow')) {
      // Nothing the footer or the done row says leaves the card or is cut.
      const cut = await p.evaluate(() => {
        const edge = document.querySelector('[data-testid="computer-use-live-card"]').getBoundingClientRect().right
        return ['cu-live-status', 'cu-live-settings', 'cu-live-where', 'cu-live-time', 'cu-live-done-meta'].map(id => document.querySelector(`[data-testid="${id}"]`))
          .filter(el => el && (el.getBoundingClientRect().right > edge || el.scrollWidth > el.offsetWidth + 1)).map(el => el.textContent)
      })
      if (cut.length) throw new Error(`scene=${scene} cuts ${cut.join(' | ')}`)
    }
    if (scene === 'busy') {
      const empty = await p.locator('[data-testid="cu-live-empty"]').innerText()
      if (!empty.includes(BUSY_LINE)) throw new Error(`scene=busy empty face says ${empty}`)
      if (await p.locator('[data-testid="cu-live-status"]').count()) throw new Error('scene=busy has a caption line too')
      if (await p.getByText(/No picture yet/).count()) throw new Error('scene=busy still says no picture yet')
      if (await p.locator('[data-testid="cu-live-empty"] button').count()) throw new Error('scene=busy shows a tip beside its line')
    }
    if (scene === 'another' || scene === 'narrow-another') {
      const footer = await p.locator('[data-testid="cu-live-status"]').innerText()
      if (footer !== ANOTHER_LINE) throw new Error(`scene=another footer says ${footer}`)
      if (await p.locator('[data-testid="cu-live-badge"]').count()) throw new Error('scene=another still shows the live badge')
    }
    if (scene === 'sticky') {
      // Scroll the card's top 220 px past the overlay's bottom, then read where the header sits.
      const where = await p.evaluate(() => {
        const scroller = document.querySelector('[data-testid="capture-scroller"]')
        const overlay = document.querySelector('[data-transcript-top-overlay]')
        const cardEl = document.querySelector('[data-testid="computer-use-live-card"]')
        scroller.scrollTop += cardEl.getBoundingClientRect().top - overlay.getBoundingClientRect().bottom + 220
        return new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => {
          const head = document.querySelector('[data-testid="cu-live-head"]').getBoundingClientRect()
          done({ cardTop: cardEl.getBoundingClientRect().top, overlayBottom: overlay.getBoundingClientRect().bottom, headTop: head.top })
        })))
      })
      console.log(`sticky: ${JSON.stringify(where)}`)
      if (!(where.cardTop < where.overlayBottom - 200)) throw new Error('scene=sticky did not scroll the card past the overlay')
      if (Math.abs(where.headTop - where.overlayBottom) > 1) throw new Error('scene=sticky header is not under the overlay')
    }
    if (scene === 'compare') {
      const browser = await p.locator('[data-testid="browser-live-card"]').getAttribute('data-state')
      if (browser !== 'live') throw new Error(`scene=compare browser card state=${browser}`)
    }
    const app = (await p.locator('[data-testid="cu-live-app"]').first().textContent())?.trim()
    if (app !== APP(scene)) throw new Error(`scene=${scene} header names ${app}`)
    if (problems.length) throw new Error(`scene=${scene} page errors: ${problems.join('; ')}`)
    const file = `${out}/after-${scene}-${theme}.png`
    await p.screenshot({ path: file })
    console.log(`captured ${file}`)
    await p.context().close()
  }
  // One short recording: the stream, Expand and back, the end of the turn, View full screen and back.
  const ctx = await b.newContext({ viewport: { width: 1100, height: 760 }, deviceScaleFactor: 1, recordVideo: { dir: out, size: { width: 1100, height: 760 } } })
  const p = await ctx.newPage()
  await p.goto(`${base}/capture/computer-use-live-card.html?scene=record&theme=dark`, { waitUntil: 'networkidle' })
  await p.locator('html[data-capture-ready="1"]').waitFor({ timeout: 30_000 })
  const rest = ms => p.waitForTimeout(ms)
  await rest(2500)
  await p.locator('[data-testid="cu-live-expand"]').click()
  await p.locator('[data-testid="cu-live-sheet"]').waitFor()
  await rest(2500)
  await p.keyboard.press('Escape')
  await rest(1500)
  await p.evaluate(() => window.__capFinish())
  await p.locator('[data-testid="computer-use-live-card"][data-state="ended"]').waitFor()
  await rest(1500)
  await p.locator('[data-testid="cu-live-expand"]').click()
  await p.locator('[data-testid="cu-live-sheet"]').waitFor()
  await rest(2000)
  await p.keyboard.press('Escape')
  await rest(1200)
  const video = p.video()
  await ctx.close()
  console.log(`recorded ${await video.path()}`)
} finally {
  await b.close()
}
