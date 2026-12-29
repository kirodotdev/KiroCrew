/**
 * How the computer use live card fits its place in the chat, via the
 * capture/computer-use-live-card harness: the card in the upper of two stacked panes
 * while the lower one's prompt is pinned, the card a person comes back to in the middle
 * of a turn, the footer's line in a 320 px window in English and German, and the heights
 * the frame takes as the row under the card grows and shrinks, with the card's layout
 * spring on.
 *
 * Usage: node scripts/capture-computer-use-live-card-fit.mjs <viteBase> <outDir> [label]
 *
 * The images are `fit-<label>-<scene>-light.png` (label `after` by default). Under
 * `after` each scene asserts what it shows; any other label only shoots and prints, for
 * an earlier tree.
 */
import { mkdirSync } from 'node:fs'
import { chromium } from 'playwright'

import { chromiumExecutable } from './lib/chromium-executable.mjs'

const base = process.argv[2] || 'http://localhost:5199'
const out = process.argv[3] || '../temp-screenshots/computer-use-live-card'
const label = process.argv[4] || 'after'
const check = (ok, what) => {
  if (ok) return
  if (label === 'after') throw new Error(what)
  console.log(`not held on ${label}: ${what}`)
}
mkdirSync(out, { recursive: true })

const b = await chromium.launch({ executablePath: chromiumExecutable() })
async function open(scene, { width = 1100, height = 800, reducedMotion = 'no-preference', scale = 2, lang = 'en' } = {}) {
  const p = await (await b.newContext({ viewport: { width, height }, deviceScaleFactor: scale, reducedMotion })).newPage()
  p.on('pageerror', e => { throw e })
  await p.goto(`${base}/capture/computer-use-live-card.html?scene=${scene}&theme=light&lang=${lang}`, { waitUntil: 'networkidle' })
  await p.locator('html[data-capture-ready="1"]').waitFor({ timeout: 30_000 })
  return p
}
async function shoot(p, scene) {
  const file = `${out}/fit-${label}-${scene}-light.png`
  await p.screenshot({ path: file })
  console.log(`captured ${file}`)
}

try {
  const stacked = await open('stacked', { height: 1300 })
  // Follow the turn's tail in the upper pane, as the chat does, and let the fit settle.
  const place = await stacked.evaluate(async () => {
    const scroller = document.querySelector('[data-testid="capture-scroller-upper"]')
    for (let i = 0; i < 60; i += 1) {
      scroller.scrollTop = scroller.scrollHeight
      await new Promise(done => requestAnimationFrame(done))
    }
    const pane = document.querySelector('[data-testid="capture-pane-upper"]')
    return {
      frameHeight: document.querySelector('[data-testid="cu-live-frame-box"]').offsetHeight,
      headTop: document.querySelector('[data-testid="cu-live-head"]').style.top,
      ownOverlay: pane.querySelector('[data-transcript-top-overlay]').offsetHeight,
    }
  })
  console.log(`stacked: ${JSON.stringify(place)}`)
  check(place.headTop === `${place.ownOverlay}px`, `the header stops at ${place.headTop}, not at its own pane's ${place.ownOverlay}px`)
  check(place.frameHeight > 200, `the frame is ${place.frameHeight}px tall`)
  await shoot(stacked, 'stacked')

  const away = await open('away', { height: 760 })
  const shown = await away.locator('[data-testid="cu-live-relayed"]').count()
  console.log(`away: ${shown ? "this turn's screenshot" : 'no picture'}`)
  check(shown === 1, 'the card shows no picture after the person comes back')
  await shoot(away, 'away')

  for (const lang of ['en', 'de']) {
    const p = await open('off', { width: 320, height: 700, lang })
    const line = await p.locator('[data-testid="cu-live-status"]').evaluate(el => ({ text: el.textContent, shown: el.clientWidth, needs: el.scrollWidth }))
    console.log(`footer at 320 px, ${lang}: ${JSON.stringify(line)}`)
    check(line.shown >= line.needs, `the ${lang} footer shows ${line.shown} of its ${line.needs} px at 320 px`)
    await p.context().close()
  }

  // The distinct frame heights, and the settled one, as the row under the card changes.
  for (const follow of [false, true]) {
    const runs = {}
    for (const motion of ['no-preference', 'reduce']) {
      const p = await open('refit', { reducedMotion: motion, scale: 1 })
      runs[motion] = await p.evaluate(async follow => {
        const scroller = document.querySelector('[data-testid="capture-scroller"]')
        const box = document.querySelector('[data-testid="cu-live-frame-box"]')
        const row = document.querySelector('[data-testid="capture-row"]')
        const run = async height => {
          if (height !== null) row.style.height = `${height}px`
          const heights = new Set()
          for (let i = 0; i < 150; i += 1) {
            if (follow) scroller.scrollTop = scroller.scrollHeight
            await new Promise(done => requestAnimationFrame(done))
            heights.add(box.offsetHeight)
          }
          return { distinct: heights.size, settled: box.offsetHeight }
        }
        await run(null)
        return { grow: await run(150), shrink: await run(40) }
      }, follow)
      await p.context().close()
    }
    console.log(`refit follow=${follow}: ${JSON.stringify(runs)}`)
    for (const step of ['grow', 'shrink']) {
      const spring = runs['no-preference'][step]
      check(spring.settled === runs.reduce[step].settled, `${step}, follow=${follow}: settled at ${spring.settled}, not ${runs.reduce[step].settled}`)
      check(spring.distinct <= 2, `${step}, follow=${follow}: ${spring.distinct} heights`)
    }
  }
} finally {
  await b.close()
}
