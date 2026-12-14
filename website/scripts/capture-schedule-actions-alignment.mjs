/**
 * Evidence harness for the Schedule table's Actions column alignment.
 *
 * Serves a built SPA (website/dist by default, or --dist <dir>) and answers every
 * /api/** call from fixtures. Jobs in the three row states that change the first
 * action button's label (Run, Run disabled, Cancel) sit in and out of a folder.
 * It prints the left x of each row's Delete button and the right x of each
 * overflow trigger, job rows and folder row alike, so the frame and the numbers
 * come from the same render.
 *
 * Usage: node scripts/capture-schedule-actions-alignment.mjs [outDir] [--dist <dir>]
 *        [--prefix <name>] [--expect aligned]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist } from './lib/serve-dist.mjs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const argv = process.argv.slice(2)
const opt = (name) => (argv.includes(name) ? argv[argv.indexOf(name) + 1] : undefined)
const valueAfterFlag = new Set(['--dist', '--prefix', '--expect'].filter(f => argv.includes(f)).map(f => argv.indexOf(f) + 1))
const OUT = argv.find((a, i) => !a.startsWith('--') && !valueAfterFlag.has(i)) || '../temp-screenshots/schedule-actions-alignment'
const PREFIX = opt('--prefix') || 'after'
const expectAligned = opt('--expect') === 'aligned'
mkdirSync(OUT, { recursive: true })

const now = Math.floor(Date.now() / 1000)
const job = (id, name, extra) => ({
  id, name, schedule: 'every 1h', message: `Run ${name}.`, enabled: true, agent: 'kirocrew',
  last_status: 'ok', last_run_ts: now - 3600, next_run_ts: now + 3000, ...extra,
})
const JOBS = [
  job('a1', 'Morning digest', {}),
  job('b2', 'Feed poller', { is_running: true }),
  job('c3', 'Weekly report', { enabled: false, next_run_ts: null }),
  job('d4', 'Folder job (idle)', { folder_id: 'f1' }),
  job('e5', 'Folder job (running)', { folder_id: 'f1', is_running: true }),
]
const FOLDERS = [{ id: 'f1', name: 'Daily', order: 0 }]

const { srv, base } = await serveDist(opt('--dist'))
const browser = await chromium.launch({ executablePath: chromiumExecutable() })
let failed = false
try {
  for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: { width: 1500, height: 640 }, deviceScaleFactor: 1 })
    const page = await context.newPage()
    logPageProblems(page)
    await stubDashboardApi(page, {
      theme,
      extra: async (path, route) => {
        if (path === '/api/crons') { await json(route, { jobs: JOBS }); return true }
        if (path === '/api/cron-folders') { await json(route, FOLDERS); return true }
        if (path === '/api/crons/history') { await json(route, { runs: [] }); return true }
        if (path === '/api/agents') { await json(route, { agents: [{ name: 'kirocrew' }], default_agent: 'kirocrew' }); return true }
        if (path === '/api/models') { await json(route, []); return true }
        if (path === '/api/members') { await json(route, { members: [] }); return true }
        return false
      },
    })
    await page.goto(base + '/schedule', { waitUntil: 'domcontentloaded' })
    await page.getByRole('table').waitFor({ timeout: 60000 })
    await page.getByText('Folder job (running)').first().waitFor()
    await page.evaluate(() => document.fonts.ready)
    await page.waitForTimeout(400)

    const m = await page.evaluate(() => {
      const rows = [...document.querySelectorAll('tbody tr')]
      const out = { jobs: [], folders: [] }
      for (const tr of rows) {
        const buttons = [...tr.querySelectorAll('button')]
        if (!buttons.length) continue
        const label = (b) => (b.textContent || b.getAttribute('aria-label') || '').trim()
        const del = buttons.find(b => /^(delete|confirm)/i.test(label(b)))
        const last = buttons[buttons.length - 1]
        const r = (el) => el.getBoundingClientRect()
        if (del) out.jobs.push({ row: tr.textContent.slice(0, 24), deleteLeft: Math.round(r(del).left * 10) / 10, triggerRight: Math.round(r(last).right * 10) / 10, triggerW: Math.round(r(last).width * 10) / 10, gap: Math.round((r(last).left - r(del).right) * 10) / 10 })
        else if (tr.querySelector('td[colspan]')) out.folders.push({ triggerRight: Math.round(r(last).right * 10) / 10, triggerW: Math.round(r(last).width * 10) / 10 })
      }
      return out
    })
    const deleteXs = new Set(m.jobs.map(j => j.deleteLeft))
    const rights = new Set([...m.jobs, ...m.folders].map(j => j.triggerRight))
    const widths = new Set([...m.jobs, ...m.folders].map(j => j.triggerW))
    const gaps = m.jobs.map(j => j.gap)
    const aligned = deleteXs.size === 1 && rights.size === 1 && widths.size === 1 && Math.min(...gaps) >= 2
    console.log(`${theme}: Delete left x = ${[...deleteXs].join(', ')} | overflow trigger right x = ${[...rights].join(', ')} | trigger widths = ${[...widths].join(', ')} | Delete-to-menu gap = ${[...new Set(gaps)].join(', ')} | ${aligned ? 'ALIGNED' : 'MISALIGNED'}`)
    console.log(JSON.stringify(m))
    if (expectAligned && !aligned) failed = true
    await page.screenshot({ path: `${OUT}/${PREFIX}-${theme}.png` })
    console.log(`wrote ${OUT}/${PREFIX}-${theme}.png`)
    await context.close()
  }
} finally {
  await browser.close()
  srv.close()
}
process.exit(failed ? 1 : 0)
