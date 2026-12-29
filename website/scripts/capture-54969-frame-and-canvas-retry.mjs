/**
 * Screenshots for #54969 (a frame whose alive answer lands just past the
 * deadline) and #54970 (Try Again on a canvas card whose drawing failed to
 * load), on the REAL built SPA with every /api/** call answered
 * from fixtures: no gateway, no token. `canvas`: one canvas card whose drawing
 * chunk fails, pressed on Try Again with a real mouse. `frame`: an html artifact
 * busy for 4.5 s after each load, 1 s mints; text typed at 30 s, shown at 60 s.
 *
 * Usage (in website/): node scripts/capture-54969-frame-and-canvas-retry.mjs <before|after> [outDir] [dist]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const NAME = process.argv[2] === 'before' ? 'before' : 'after'
const OUT = resolve(process.argv[3] || '../temp-screenshots/54969-frame-and-canvas-retry')
const DIST = process.argv[4] ? resolve(process.argv[4]) : DEFAULT_DIST
mkdirSync(OUT, { recursive: true })

const STAMP = '2026-12-01T00:00:00.000Z'
const artifact = (slug, name, kind, content) => ({ slug, name, kind, content, version: 1, updated_at: STAMP,
  created_at: STAMP, tags: [], description: '', source: 'manual', pinned: false })
const CANVAS = artifact('board', 'Board', 'canvas', '{"nodes":[],"edges":[]}')
// Busy for 4.5 s right after `load`, so its answer to the host's ping comes late.
const LATE = '<input id="note" placeholder="Type here" style="font-size:16px;padding:6px">'
  + '<script>addEventListener("load",function(){setTimeout(function(){var t=Date.now()+4500;while(Date.now()<t){}},0)})</script>'
const PAGE = artifact('late', 'Late answer', 'html', LATE)

let failures = 0
const check = (label, ok) => { console.log(`${ok ? 'PASS' : 'FAIL'} ${label}`); if (!ok) failures++ }

async function open(browser, url, extra, before = async () => {}) {
  // No service worker, so the page's own fetches meet the routes below.
  const context = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 2, serviceWorkers: 'block' })
  const page = await context.newPage()
  logPageProblems(page)
  await stubDashboardApi(page, { theme: 'light', extra, localStorageEntries: { 'mc-lang': 'en', 'mc-privacy-notice-v1': '1' } })
  await before(page)
  await page.goto(url, { waitUntil: 'domcontentloaded' })
  return { context, page }
}

const { srv, base } = await serveDist(DIST)
// Full Chromium with sandboxed frames isolated, as on desktop Chrome: the frame
// gets its own renderer, so its busy thread does not hold up the host's timers.
const browser = await chromium.launch({ channel: 'chromium', args: ['--site-per-process', '--enable-features=IsolateSandboxedIframes'] })
try {
  {
    const { context, page } = await open(browser, `${base}/artifacts`, async (path, route) => {
      if (path === '/api/artifacts') return json(route, { artifacts: [CANVAS] }), true
      if (path === '/api/artifacts/session-docs') return json(route, { docs: [] }), true
      if (path === `/api/artifacts/${CANVAS.slug}`) return json(route, CANVAS), true
      return false
    }, page => page.route(/\/assets\/CanvasThumb-[^/]*\.js/, route => route.abort()))
    const tryAgain = page.getByRole('button', { name: 'Try Again' }).first()
    await tryAgain.waitFor({ timeout: 30_000 })
    const box = await tryAgain.boundingBox()
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
    await page.waitForTimeout(1500)
    const where = new URL(page.url()).pathname
    check(`[${NAME}] Try Again left the page at ${where}`, NAME === 'before' ? where !== '/artifacts' : where === '/artifacts')
    await page.screenshot({ path: resolve(OUT, `${NAME}-canvas.png`) })
    await context.close()
  }
  {
    const docs = new Map()
    let mints = 0
    const { context, page } = await open(browser, `${base}/artifacts/${PAGE.slug}`, async (path, route) => {
      if (path === '/api/sandbox-doc') {
        mints += 1
        const id = String(mints)
        docs.set(id, route.request().postDataJSON().html)
        await new Promise(r => setTimeout(r, 1000))
        return json(route, { url: `/sandbox-doc/${id}` }), true
      }
      if (path === `/api/artifacts/${PAGE.slug}`) return json(route, PAGE), true
      return false
    // The document itself takes a network round trip too.
    }, page => page.route('**/sandbox-doc/*', async route => {
      await new Promise(r => setTimeout(r, 300))
      await route.fulfill({ status: 200, contentType: 'text/html', body: docs.get(new URL(route.request().url()).pathname.split('/').pop()) ?? '' })
    }))
    await page.waitForTimeout(30_000)
    const note = page.frameLocator('iframe').first().locator('#note')
    await note.fill('my unsaved note')
    const atType = mints
    await page.waitForTimeout(30_000)
    const kept = await note.inputValue({ timeout: 10_000 }).catch(() => '')
    console.log(`[${NAME}] mints: ${atType} after 30 s, ${mints} after 60 s; note "${kept}"`)
    check(`[${NAME}] mints after the text was typed: ${mints - atType}`, NAME === 'before' ? mints > atType : mints === atType)
    check(`[${NAME}] typed text ${kept ? 'kept' : 'lost'}`, NAME === 'before' ? kept === '' : kept === 'my unsaved note')
    await page.evaluate(([n, t]) => {
      const tag = Object.assign(document.createElement('div'), { textContent: `document mints in 60 s: ${n} (typed at 30 s; field now: "${t}")` })
      tag.style.cssText = 'position:fixed;right:12px;bottom:12px;z-index:99999;padding:6px 10px;background:#111;color:#fff;font:13px sans-serif'
      document.body.append(tag)
    }, [mints, kept])
    await page.screenshot({ path: resolve(OUT, `${NAME}-frame.png`) })
    await context.close()
  }
} finally {
  await browser.close()
  srv.close()
}
process.exit(failures ? 1 : 0)
