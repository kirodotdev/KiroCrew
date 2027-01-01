/**
 * Screenshots of the live-browser card in each of its states (RFC: live browser
 * in chat, section 5), via the capture/browser-live-card harness. Each scene
 * asserts the card rendered the state it claims before shooting, so a frame
 * can never quietly show a different face.
 *
 * Usage: node scripts/capture-browser-live-card.mjs <viteBase> <outDir>
 */
import { mkdirSync } from 'node:fs'
import { chromium } from 'playwright'

import { chromiumExecutable } from './lib/chromium-executable.mjs'

const base = process.argv[2] || 'http://localhost:5199'
const out = process.argv[3] || '../temp-screenshots/browser-live-card'
mkdirSync(out, { recursive: true })

const SCENES = [
  ['allow', 'waiting_allow', 'dark'], ['live', 'live', 'dark'], ['hover', 'live', 'dark'], ['takeover', 'in_control', 'dark'],
  ['done', 'done', 'dark'], ['lapsed', 'done', 'dark'], ['login', 'login_needed', 'dark'], ['error', 'error', 'dark'],
  ['live', 'live', 'light'], ['takeover', 'in_control', 'light'], ['done', 'done', 'light'], ['lapsed', 'done', 'light'], ['allow', 'waiting_allow', 'light'],
  // A read-only app's chat: the same faces with no control that hands the tab over.
  ['live', 'live', 'dark', 'readonly'], ['hover', 'live', 'dark', 'readonly'], ['done', 'done', 'dark', 'readonly'],
  ['live', 'live', 'light', 'readonly'], ['done', 'done', 'light', 'readonly'], ['login', 'login_needed', 'dark', 'readonly'],
  // The big view (sheet) of a read-only chat's live turn: "Read only" where Take over was.
  ['live', 'live', 'dark', 'readonly', 'sheet'],
  // The big view of a card whose ask ran out, and that ask when it cannot be asked again.
  ['lapsed', 'done', 'dark', '', 'sheet'], ['lapsed', 'done', 'dark', '', 'fail'],
  // The card with its "Read only" hint open.
  ['live', 'live', 'dark', 'readonly', 'hint'],
]

const b = await chromium.launch({ executablePath: chromiumExecutable() })
for (const [scene, state, theme, variant, surface] of SCENES) {
  const p = await (await b.newContext({ viewport: { width: 900, height: 640 }, deviceScaleFactor: 2 })).newPage()
  const problems = []
  p.on('pageerror', e => problems.push(String(e)))
  await p.goto(`${base}/capture/browser-live-card.html?scene=${scene}&theme=${theme}${variant === 'readonly' ? '&readonly=1' : ''}${surface === 'sheet' ? '&sheet=1' : ''}${surface === 'hint' ? '&hint=1' : ''}`, { waitUntil: 'networkidle' })
  await p.locator('html[data-capture-ready="1"]').waitFor({ timeout: 30_000 })
  const card = p.locator('[data-testid="browser-live-card"]')
  await card.waitFor({ timeout: 20_000 })
  const got = await card.getAttribute('data-state')
  if (got !== state) throw new Error(`scene=${scene} rendered state=${got}, expected ${state}`)
  if (surface === 'sheet' && scene === 'lapsed') {
    // The picture and the row under it only: this harness has no gateway, so the replay's
    // reads above and below them fail.
    const picture = await p.locator('[data-testid="browser-live-stage-picture"]').boundingBox()
    const row = await p.locator('[data-testid="browser-live-stage"] [data-testid="quick-ask-lapsed"]').boundingBox()
    const file = `${out}/stage-lapsed.png`
    await p.screenshot({ path: file, clip: { x: 0, y: picture.y, width: 900, height: row.y + row.height - picture.y } })
    console.log(`captured ${file}`)
    await p.context().close()
    continue
  }
  if (surface === 'fail') {
    await p.locator('[data-testid="quick-ask-again"]').click()
    await p.getByText('usage limit').first().waitFor({ timeout: 5_000 })
  }
  if (surface === 'sheet') {
    if (await p.locator('[data-testid="browser-live-stage-take-over"]').count()) throw new Error('sheet still offers Take over')
    if (!(await p.locator('[data-testid="browser-live-read-only"]').count())) throw new Error('sheet shows no Read only')
    const file = `${out}/stage-${scene}-${variant}.png`
    // The header row only: this harness has no gateway, so the sheet's replay reads
    // below it fail with a sign-in notice that is not part of the read-only face.
    await p.mouse.move(0, 400)
    await p.locator('body').evaluate(() => document.activeElement?.blur?.())
    await p.screenshot({ path: file, clip: { x: 0, y: 0, width: 900, height: 48 } })
    console.log(`captured ${file}`)
    await p.context().close()
    continue
  }
  if (scene !== 'allow') {
    // The painter must have drawn: a canvas sized to the frame, not the placeholder.
    const size = await p.locator('[data-testid="browser-live-canvas"]').evaluate(c => [c.width, c.height])
    if (size[0] !== 1280 || size[1] !== 800) throw new Error(`scene=${scene} canvas is ${size}, expected 1280x800`)
  }
  if (problems.length) throw new Error(`scene=${scene} page errors: ${problems.join('; ')}`)
  if (variant === 'readonly' && (await p.locator('[data-testid="browser-live-take-over"], [data-testid="browser-live-open-live"]').count() || await p.getByText('Take over to sign in').count())) {
    throw new Error(`scene=${scene} readonly still offers a take-over control`)
  }
  const file = `${out}/card-${scene}${variant ? `-${variant}` : ''}${surface ? `-${surface}` : ''}${theme === 'light' ? '-light' : ''}.png`
  await p.locator('[data-capture-root]').screenshot({ path: file })
  console.log(`captured ${file}`)
  await p.context().close()
}
await b.close()
