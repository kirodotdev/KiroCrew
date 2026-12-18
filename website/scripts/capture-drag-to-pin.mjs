/**
 * Capture + regression harness for "drag a session into the pinned rows to pin it".
 *
 * Runs the REAL built SPA (website/dist) behind the shared loopback server with
 * /api/** answered by the shared fixture stub, and drives the drag with real
 * pointer events (dnd-kit's sensors read pointer events, and the collision layer
 * reads the pointer on every move, which is what decides above or below).
 *
 * It asserts, and exits non-zero if any fails:
 *   1. Over an unpinned row the drag preview carries no pin badge.
 *   2. Over the lower half of the last pinned row it carries the badge, and the
 *      row's insertion line sits below that row.
 *   3. Over the upper half of the first pinned row the line moves above it.
 *   4. Releasing there sends the pin, then the pinned order with the session in
 *      that place, and the row is drawn in the pinned band.
 *   5. A pinned session's own reorder drag carries no badge.
 *
 * It writes PNG frames per theme and a WebM recording of the whole gesture.
 *
 * Usage: node scripts/capture-drag-to-pin.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/drag-to-pin'
const VIEW = { width: 1280, height: 760 }

mkdirSync(OUT, { recursive: true })

const now = Math.floor(Date.now() / 1000)
const iso = secsAgo => new Date((now - secsAgo) * 1000).toISOString()
const slot = (key, title, secsAgo, extra = {}) => ({
  key, title, running: false, messages: 6, agent: 'kirocrew', memory_mode: 'persistent',
  folder_id: '', modified: now - secsAgo, created: iso(secsAgo + 3600), last_ts: iso(secsAgo),
  last_message: 'Looks good, ship it.', source_links: [], source_links_total: 0,
  pinned: false, pin_rank: null, pin_rev: 1, ...extra,
})

function freshSlots() {
  return [
    slot('chat-roadmap', 'Q3 roadmap draft', 4000, { pinned: true, pin_rank: 0 }),
    slot('chat-standup', 'Daily standup notes', 9000, { pinned: true, pin_rank: 1 }),
    slot('chat-release', 'Release checklist', 60),
    slot('chat-theme', 'Theme contrast pass', 600),
    slot('chat-flaky', 'Flaky test triage', 1800),
  ]
}

/** Closes the server and the browser on every exit, a failed browser launch or a
 *  capture error included, so a failed run ends instead of leaving the listener open. */
async function main() {
  const { srv, base } = await serveDist()
  let browser
  try {
    browser = await chromium.launch()
    await capture(browser, base)
  } finally {
    await browser?.close()
    srv.close()
  }
}

async function capture(browser, base) {
  const results = []
  const record = (name, pass, note = '') => {
    results.push({ name, pass, note })
    console.log(`${pass ? 'PASS' : 'FAIL'}  ${name}${note ? ` — ${note}` : ''}`)
  }

  for (const theme of ['dark', 'light']) {
    const slots = freshSlots()
    const pins = []
    const orders = []
    let rev = 1
    const extra = (path, route) => {
      const method = route.request().method()
      const pinMatch = /^\/api\/chat\/slots\/([^/]+)\/pin$/.exec(path)
      if (pinMatch && method === 'PATCH') {
        const key = decodeURIComponent(pinMatch[1])
        const body = route.request().postDataJSON?.() ?? {}
        pins.push({ key, pinned: body.pinned })
        const row = slots.find(s => s.key === key)
        if (row) row.pinned = !!body.pinned
        return json(route, { ok: true, pinned: !!body.pinned, changed: true }), true
      }
      if (path === '/api/chat/pinned-order' && method === 'POST') {
        const body = route.request().postDataJSON?.() ?? {}
        orders.push(body.keys)
        rev += 1
        ;(body.keys ?? []).forEach((key, i) => {
          const row = slots.find(s => s.key === key)
          if (row) { row.pin_rank = i; row.pin_rev = rev }
        })
        return json(route, { ok: true, order: body.keys, rev }), true
      }
      if (path.startsWith('/api/chat/slots/')) {
        return json(route, { running: false, has_more: false, total: 0, queue: [], messages: [] }), true
      }
      return false
    }

    const context = await browser.newContext({
      viewport: VIEW, deviceScaleFactor: 2,
      recordVideo: { dir: `${OUT}/video-${theme}`, size: VIEW },
    })
    const page = await context.newPage()
    logPageProblems(page)
    await stubDashboardApi(page, { slots, theme, extra, localStorageEntries: { 'mc-session-stale-collapse-ms': '0' } })
    await page.goto(base + '/', { waitUntil: 'domcontentloaded' })
    await page.locator('[data-slot-key="chat-flaky"]').first().waitFor()
    await page.waitForTimeout(1200)

    const rowBox = async key => {
      const box = await page.locator(`[data-slot-key="${key}"]`).first().boundingBox()
      if (!box) throw new Error(`row not found: ${key}`)
      return box
    }
    const badgeShown = async () => (await page.getByTestId('session-drag-pin-badge').count()) > 0
    const linePlace = async () => {
      const line = page.getByTestId('pinned-session-insertion')
      return (await line.count()) ? line.first().getAttribute('data-pin-place') : null
    }
    /** The sidebar rows plus the ghost, so a frame shows the gesture and its cue. */
    const sidebarShot = async name => {
      const first = await rowBox('chat-roadmap')
      const last = await rowBox('chat-flaky')
      const ghost = page.getByTestId('session-drag-ghost')
      const g = (await ghost.count()) ? await ghost.first().boundingBox() : null
      const x0 = Math.max(0, Math.min(first.x, g?.x ?? first.x) - 16)
      const y0 = Math.max(0, Math.min(first.y, g?.y ?? first.y) - 40)
      const x1 = Math.max(first.x + first.width, g ? g.x + g.width : 0) + 24
      const y1 = Math.max(last.y + last.height, g ? g.y + g.height : 0) + 24
      await page.screenshot({ path: `${OUT}/${name}.png`, clip: { x: x0, y: y0, width: x1 - x0, height: y1 - y0 } })
      console.log('wrote', `${OUT}/${name}.png`)
    }
    /** Glide the held pointer to (x, y) in steps, as a hand would. */
    const glide = async (from, to, steps = 14) => {
      for (let i = 1; i <= steps; i++) {
        await page.mouse.move(from.x + ((to.x - from.x) * i) / steps, from.y + ((to.y - from.y) * i) / steps)
        await page.waitForTimeout(30)
      }
      await page.waitForTimeout(350)
    }

    // ── The joining drag: Flaky test triage, up into the pinned band. ──────────
    await sidebarShot(`01-at-rest-${theme}`)
    const src = await rowBox('chat-flaky')
    const start = { x: src.x + src.width / 2, y: src.y + src.height / 2 }
    await page.mouse.move(start.x, start.y)
    await page.mouse.down()
    await page.mouse.move(start.x + 6, start.y - 6, { steps: 4 })
    await page.waitForTimeout(150)

    const unpinned = await rowBox('chat-release')
    const overUnpinned = { x: start.x, y: unpinned.y + unpinned.height / 2 }
    await glide(start, overUnpinned)
    record(`${theme}: over an unpinned row the preview carries no pin badge`, !(await badgeShown()))
    await sidebarShot(`02-over-unpinned-${theme}`)

    const lastPinned = await rowBox('chat-standup')
    const lowerHalf = { x: start.x, y: lastPinned.y + lastPinned.height * 0.75 }
    await glide(overUnpinned, lowerHalf, 8)
    record(`${theme}: over the last pinned row the preview carries the pin badge`, await badgeShown())
    // The preview steps aside so the row it lands beside, and its line, stay readable.
    const ghostBox = await page.getByTestId('session-drag-ghost').first().boundingBox()
    const covers = !!ghostBox && ghostBox.x < lastPinned.x + lastPinned.width && ghostBox.x + ghostBox.width > lastPinned.x
      && ghostBox.y < lastPinned.y + lastPinned.height && ghostBox.y + ghostBox.height > lastPinned.y
    record(`${theme}: the preview does not cover the pinned row it is over`, !covers, JSON.stringify(ghostBox))
    const below = await linePlace()
    record(`${theme}: the lower half puts the line below that row`, below === 'after', `place=${below}`)
    await sidebarShot(`03-will-pin-below-${theme}`)
    await page.screenshot({ path: `${OUT}/03-will-pin-below-${theme}-full.png` })

    const firstPinned = await rowBox('chat-roadmap')
    const upperHalf = { x: start.x, y: firstPinned.y + firstPinned.height * 0.25 }
    await glide(lowerHalf, upperHalf, 10)
    const above = await linePlace()
    record(`${theme}: the upper half of the first pinned row puts the line above it`, above === 'before', `place=${above}`)
    record(`${theme}: the badge stays while the pointer is over the pinned rows`, await badgeShown())
    await sidebarShot(`04-will-pin-above-${theme}`)

    // Back down to the lower half of the last pinned row, then release.
    await glide(upperHalf, lowerHalf, 10)
    await page.mouse.up()
    await page.waitForTimeout(1200)
    record(`${theme}: the drop sends the pin`, pins.length === 1 && pins[0].key === 'chat-flaky' && pins[0].pinned === true,
      JSON.stringify(pins))
    const lastOrder = orders.at(-1) ?? []
    record(`${theme}: the order seats the session below the last pinned row`,
      JSON.stringify(lastOrder) === JSON.stringify(['chat-roadmap', 'chat-standup', 'chat-flaky']), JSON.stringify(orders))
    const inBand = await page.evaluate(() => {
      const row = document.querySelector('[data-slot-key="chat-flaky"]')
      const divider = document.querySelector('[data-testid="pinned-session-divider"]')
      return !!row && !!divider && !!(row.compareDocumentPosition(divider) & Node.DOCUMENT_POSITION_FOLLOWING)
    })
    record(`${theme}: the row is drawn in the pinned band`, inBand)
    await sidebarShot(`05-pinned-${theme}`)
    await page.screenshot({ path: `${OUT}/05-pinned-${theme}-full.png` })

    // ── A pinned session's own reorder drag: no badge. ────────────────────────
    const pinnedSrc = await rowBox('chat-roadmap')
    const pStart = { x: pinnedSrc.x + pinnedSrc.width / 2, y: pinnedSrc.y + pinnedSrc.height / 2 }
    await page.mouse.move(pStart.x, pStart.y)
    await page.mouse.down()
    await page.mouse.move(pStart.x + 6, pStart.y + 6, { steps: 4 })
    await page.waitForTimeout(150)
    const target = await rowBox('chat-standup')
    await glide(pStart, { x: pStart.x, y: target.y + target.height * 0.75 }, 8)
    record(`${theme}: a pinned session's reorder carries no pin badge`, !(await badgeShown()))
    await page.keyboard.press('Escape')
    await page.mouse.up()
    await page.waitForTimeout(300)

    await page.close()
    await context.close()
  }

  const failed = results.filter(r => !r.pass)
  console.log(`\n--- ${results.length - failed.length}/${results.length} assertions passed ---`)
  if (failed.length) {
    for (const f of failed) console.log(`FAILED: ${f.name} — ${f.note}`)
    process.exitCode = 1
  }
}

main().catch(e => { console.error(e); process.exitCode = 1 })
