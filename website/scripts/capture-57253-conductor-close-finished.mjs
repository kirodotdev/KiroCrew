/**
 * Screenshot harness for #57253: the close dialog of a conductor chat whose
 * three open workers have all finished, and of one where a worker still runs.
 *
 * Serves the REAL built SPA (website/dist) and answers /api/** from the shared
 * stub map. The slot list holds a conductor mode root and three workers stamped
 * with it; `GET .../close-preview` answers the three as the close's selection.
 * The harness clicks the conductor row's close button and shoots the dialog:
 *   finished  none of the three is running anything
 *   running   the second worker is still working on a reply
 *
 * Usage: node scripts/capture-57253-conductor-close-finished.mjs [outDir] [prefix]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { serveDist } from './lib/serve-dist.mjs'
import { json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/57253-conductor-close-finished'
const PREFIX = process.argv[3] || 'after'

const COND = 'dashboard:release-notes'
const WORKERS = ['dashboard:draft-changes', 'dashboard:check-links', 'dashboard:proofread']
const slot = (key, title, patch = {}) => ({ key, title, messages: 4, running: false, ...patch })

function slotsFor(scene) {
  return [
    slot(COND, 'Release notes', { crew_mode_root: true }),
    slot(WORKERS[0], 'Draft the changes list', { crew_root: COND }),
    slot(WORKERS[1], 'Check every link', { crew_root: COND, running: scene === 'running' }),
    slot(WORKERS[2], 'Proofread the draft', { crew_root: COND }),
  ]
}

mkdirSync(OUT, { recursive: true })

async function main() {
  if (!process.env.SKIP_BUILD) {
    console.log('building dist (SKIP_BUILD=1 to reuse)…')
    execFileSync('npm', ['run', 'build'], { stdio: 'inherit', shell: process.platform === 'win32' })
  }

  const { srv, base } = await serveDist()
  const browser = await chromium.launch({ executablePath: chromiumExecutable() })
  let failed = 0

  for (const scene of ['finished', 'running']) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 })
    const page = await context.newPage()
    logPageProblems(page)
    await stubDashboardApi(page, {
      slots: slotsFor(scene),
      theme: 'dark',
      localStorageEntries: { 'mc-onboarded': '1', 'mc-lang': 'en' },
      // `return json(...), true` -- the comma marks the request handled.
      extra: async (path, route) => {
        if (path === '/api/theme/boot') return json(route, { mode: 'dark', theme: '' }), true
        if (path.endsWith('/close-preview')) {
          return json(route, { workers: WORKERS.length, worker_keys: WORKERS, workers_busy: scene === 'running' }), true
        }
        if (path.startsWith('/api/chat/slots/')) {
          return json(route, { running: false, has_more: false, total: 0, queue: [], messages: [] }), true
        }
        return false
      },
    })
    const out = `${OUT}/${PREFIX}-${scene}.png`
    try {
      await page.goto(`${base}/chat`, { waitUntil: 'domcontentloaded' })
      const row = page.getByText('Release notes', { exact: true }).first()
      await row.waitFor({ state: 'visible', timeout: 15000 })
      await row.hover()
      const rowBox = row.locator('xpath=ancestor::*[.//button[@aria-label][contains(@aria-label, "Close")]][1]')
      await rowBox.getByRole('button', { name: /^Close/ }).first().click()
      const dialog = page.getByRole('dialog', { name: 'Close this session and its 3 workers?' })
      await dialog.waitFor({ state: 'visible', timeout: 10000 })
      await page.waitForTimeout(300)
      await page.screenshot({ path: out })
      console.log('wrote', out)
    } catch (e) {
      failed++
      console.error(`FAIL ${out}: ${e}`)
    }
    await context.close()
  }

  await browser.close()
  srv.close()
  process.exit(failed ? 1 : 0)
}

main().catch(err => { console.error(err); process.exit(1) })
