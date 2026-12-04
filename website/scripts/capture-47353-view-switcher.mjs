/**
 * Evidence harness for #47353: the Artifacts Gallery/Table switcher on desktop.
 *
 * Runs a built SPA (DIST, default website/dist) behind the gateway-free fixture
 * server, opens /artifacts in Gallery view at 1500x900, and samples the switcher
 * every animation frame for 3s. Reports how many times it changed form
 * (full radios vs dropdown button) and writes one screenshot plus a video.
 *
 * Usage: DIST=<dist dir> node scripts/capture-47353-view-switcher.mjs <outDir> <prefix>
 */
import { chromium } from 'playwright'
import { mkdirSync, renameSync, readdirSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/47353'
const PREFIX = process.argv[3] || 'after'
const DIST = process.env.DIST || DEFAULT_DIST
mkdirSync(OUT, { recursive: true })

const artifact = (slug, name) => ({
  slug, name, kind: 'markdown', source: 'chat', description: '', tags: [],
  version: 1, pinned: true, sweepable: false,
  created_at: '2026-11-01T10:00:00+00:00', updated_at: '2026-11-01T10:00:00+00:00',
})
const ARTIFACTS = [artifact('release-notes', 'Release notes'), artifact('design-sketch', 'Design sketch')]

const extra = async (path, route) => {
  if (path === '/api/artifacts') return json(route, { artifacts: ARTIFACTS, output_cap: 200 }), true
  if (path === '/api/artifact-folders') return json(route, { folders: [] }), true
  if (path === '/api/artifacts/session-docs') return json(route, { docs: [] }), true
  const m = /^\/api\/artifacts\/([^/]+)$/.exec(path)
  if (m) return json(route, { ...ARTIFACTS.find(a => a.slug === decodeURIComponent(m[1])), content: '# Notes\n' }), true
  return false
}

async function main() {
  const { srv, base } = await serveDist(DIST)
  const executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
  const browser = await chromium.launch(executablePath ? { executablePath } : {})
  const videoDir = join(OUT, `.video-${PREFIX}`)
  const context = await browser.newContext({
    viewport: { width: 1500, height: 900 },
    recordVideo: { dir: videoDir, size: { width: 1500, height: 900 } },
  })
  const page = await context.newPage()
  await stubDashboardApi(page, { extra, preserveStorage: true, localStorageEntries: { 'mc-artifacts-view': 'grid' } })
  logPageProblems(page)

  await page.goto(base + '/artifacts', { waitUntil: 'domcontentloaded' })
  await page.getByRole('heading', { name: /^home$/i }).waitFor()
  await page.waitForTimeout(Number(process.env.SETTLE ?? 1500))

  const result = await page.evaluate(() => new Promise(done => {
    const header = [...document.querySelectorAll('h3')].find(h => /^home$/i.test(h.textContent.trim())).parentElement
    const form = () => {
      const group = header.querySelector('[role="radiogroup"]')
      if (group && group.querySelectorAll('[role="radio"]').length === 2) return 'radios'
      if (header.querySelector('button[aria-expanded]')) return 'dropdown'
      return 'none'
    }
    const width = () => {
      const el = header.querySelector('[role="radiogroup"]') || header.querySelector('button[aria-expanded]')?.parentElement
      return el?.parentElement ? Math.round(el.parentElement.clientWidth * 10) / 10 : null
    }
    let last = form()
    const forms = { [last]: 1 }
    const trace = [`${last}@${width()}`]
    let changes = 0
    const end = performance.now() + 3000
    const tick = () => {
      const f = form()
      if (f !== last) { changes++; forms[f] = (forms[f] || 0) + 1; last = f; trace.push(`${f}@${width()}`) }
      if (performance.now() < end) requestAnimationFrame(tick)
      else done({ changes, forms, final: last, finalParentWidth: width(), trace: trace.slice(0, 12) })
    }
    requestAnimationFrame(tick)
  }))
  console.log(`${PREFIX}: form changes in 3s = ${result.changes}; forms seen = ${JSON.stringify(result.forms)}; final = ${result.final}; parent width = ${result.finalParentWidth}; trace = ${result.trace.join(' -> ')}`)

  await page.screenshot({ path: `${OUT}/${PREFIX}-artifacts-header.png`, clip: { x: 0, y: 0, width: 1500, height: 420 } })
  await context.close()
  const webm = readdirSync(videoDir).find(f => f.endsWith('.webm'))
  if (webm) renameSync(join(videoDir, webm), `${OUT}/${PREFIX}-artifacts-header.webm`)
  rmSync(videoDir, { recursive: true, force: true })
  await browser.close()
  srv.close()
}

main().catch(err => { console.error(err); process.exit(1) })
