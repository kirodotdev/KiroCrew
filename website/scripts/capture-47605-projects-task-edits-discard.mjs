/**
 * Screenshot harness for #47605: unsaved task edits on the Projects page.
 *
 * Runs the REAL built SPA (website/dist) with /api/** answered from fixtures (two
 * planned runs). Frames: 01-edited (an unsaved description), 02-switch (Beta
 * clicked in the rail), 03-cancel (Cancel chosen, when the dialog asked).
 *
 * Usage: node scripts/capture-47605-projects-task-edits-discard.mjs <outDir> [label]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist } from './lib/serve-dist.mjs'
import { json, handleBootRoute } from './lib/boot-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/47605-projects-task-edits-discard'
const LABEL = process.argv[3] || 'after'
const PROJECT = '/home/user/workspace/KiroCrew'
const TYPED = 'Set up the repo, then write down every step so the next run can repeat it.'

mkdirSync(OUT, { recursive: true })

const task = (index, title, description, depends_on) => ({
  index, title, description, status: 'pending', error: '', result: '', attempts: 0, depends_on, requires_approval: false,
})
const run = (task_id, name) => ({
  task_id, name, running: false, status: 'planned',
  tasks: 2, completed: 0, failed: 0, skipped: 0, current_task: 0,
  spec: '', spec_name: name, error: '', tokens_used: 0, replan_count: 0,
  task_details: [task(1, 'Setup', `${name}: prepare the workspace.`, []), task(2, 'Build', `${name}: build and test.`, [1])],
  started_at: 0, finished_at: 0, work_dir: PROJECT, branch_name: '', spec_content: `# ${name}`,
  lessons_learned: [], commits: 0, original_input: name, source: 'text', groups: [[1], [2]],
})

async function main() {
  const { srv, base } = await serveDist()
  const browser = await chromium.launch()
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 })
    const page = await context.newPage()
    await page.routeWebSocket(/\/api\/ws/, () => {})
    await page.route('**/v1/crew/owner/bots', route => json(route, { members: [] }))
    await page.route('**/api/**', route => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/taskrunner') return json(route, { running: false, available: true, runs: [run('run-a', 'Alpha'), run('run-b', 'Beta')] })
      return handleBootRoute(route, path, { project: PROJECT, theme: 'dark' })
    })
    page.on('pageerror', err => console.log('PAGEERROR:', String(err).slice(0, 300)))
    await page.addInitScript(() => {
      localStorage.clear()
      localStorage.setItem('mc-theme', 'dark')
      localStorage.setItem('mc-onboarded', '1')
    })
    const shot = async name => {
      const file = `${OUT}/${LABEL}-${name}.png`
      await page.screenshot({ path: file })
      console.log('wrote', file)
    }
    const box = page.getByLabel('Task description')

    await page.goto(base + '/projects', { waitUntil: 'domcontentloaded' })
    await page.getByRole('button', { name: /Alpha/ }).first().click({ timeout: 20000 })
    await page.getByText('Setup', { exact: true }).first().click({ timeout: 10000 })
    await box.fill(TYPED, { timeout: 10000 })
    await page.waitForTimeout(400)
    await shot('01-edited')

    await page.getByRole('button', { name: /Beta/ }).first().click()
    const dialog = page.getByRole('dialog')
    const asked = await dialog.waitFor({ timeout: 3000 }).then(() => true, () => false)
    await page.waitForTimeout(400)
    await shot('02-switch')
    console.log('asked before switching:', asked)

    if (asked) {
      await dialog.getByRole('button', { name: 'Cancel' }).click()
      await page.waitForTimeout(400)
      console.log('edit kept after Cancel:', (await box.inputValue()) === TYPED)
      await shot('03-cancel')
    }
    await context.close()
  } finally {
    await browser.close()
    srv.close()
  }
}

main().catch(err => { console.error(err); process.exit(1) })
