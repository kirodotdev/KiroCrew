/**
 * Screenshot harness for #44940: the Git panel when git refuses the repository
 * because another user owns it (`fatal: detected dubious ownership`).
 *
 * The status, log and branch-diff routes all answer 503 `git_dubious_ownership`,
 * the code worktree creation already uses for that refusal. The frame has to show
 * the changes and the history notices each naming the cause and git's
 * `safe.directory` setting, untitled like an outage, with Retry live and no
 * generic "couldn't read" copy. The branch-changes section is not on screen: the
 * panel mounts it only once the status route has proven a repository.
 *
 * Runs the REAL built SPA (website/dist) behind the shared loopback static server
 * with every /api/** call answered from fixtures: no gateway, no dashboard token,
 * no git.
 *
 * Usage: node scripts/capture-git-dubious-ownership.mjs [outDir]
 */
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { openTranscriptHarness } from './lib/transcript-harness.mjs'
import { json } from './lib/boot-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/git-dubious-ownership-44940'
const SLOT = 'chat-git-dubious-ownership'
const PROJECT = '/srv/shared/demo-service'
mkdirSync(OUT, { recursive: true })
const slots = [{ key: SLOT, title: 'Git panel dubious ownership', running: false, last_message: 'Git refuses the repository; the panel now says why.', messages: 2, agent: 'kirocrew', memory_mode: 'persistent', project: PROJECT, modified: Math.floor(Date.now() / 1000), source_links: [], source_links_total: 0 }]
const detail = { running: false, has_more: false, total: 1, queue: [], project: PROJECT, messages: [
  { role: 'user', ts: Date.now() / 1000 - 60, content: 'The Git panel only says it could not read this repository.' },
  { role: 'assistant', ts: Date.now() / 1000 - 30, content: 'Git refuses it because another user owns the folder. The panel now names that and git\'s safe.directory setting.' } ] }
const h = await openTranscriptHarness({ slot: SLOT, project: PROJECT, slots, detail, viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1 })
await h.page.route(/\/api\/dashboard\/config$/, async route => json(route, { auto_open_git_panel: false }))
const refusal = { error: "git refuses this repository because another user owns it (see git's safe.directory setting)", code: 'git_dubious_ownership' }
await h.page.route(/\/api\/project\/git/, async route => {
  const path = new URL(route.request().url()).pathname
  if (path === '/api/project/git/repos') return json(route, { repos: [{ path: PROJECT, source: 'project' }], omitted: 0, listed: 1, incomplete: false })
  if (['/api/project/git/status','/api/project/git/log','/api/project/git/branch-diff'].includes(path)) return json(route, refusal, 503)
  return json(route, { path: PROJECT, repo: true, repoRoot: PROJECT, branch: 'main' })
})
async function shoot(theme) {
  // `settle: 0`: every value the frame asserts is waited for below by its own
  // signal, never by elapsed time.
  await h.load(theme, { selector: 'textarea', settle: 0 })
  // Seed the side panel open on the Git tab, then reload so the store
  // rehydrates it. Registered AFTER load()'s storage-clearing init script,
  // because init scripts run in registration order on every navigation (the
  // same pattern as capture-git-tab-auto-repos.mjs).
  await h.page.addInitScript(slot => {
    localStorage.setItem('mc-activity-open:' + slot, 'true')
    localStorage.setItem('mc-privacy-notice-v1', '1')
    localStorage.setItem('mc-panel-tabs:' + slot, JSON.stringify({ tabs: [{ id: 'changes', kind: 'changes', title: 'Changes' }, { id: 'git', kind: 'git', title: 'Git' }], activeId: 'git' }))
  }, SLOT)
  await h.page.reload({ waitUntil: 'domcontentloaded' })
  const status = h.page.getByTestId('git-panel-status-error')
  const log = h.page.getByTestId('git-panel-log-error')
  const statusRetry = h.page.getByTestId('git-panel-status-retry')
  const logRetry = h.page.getByTestId('git-panel-log-retry')
  const refresh = h.page.getByRole('button', { name: 'Refresh', exact: true })
  // Each failing route is asked twice (retry: 1) before its notice renders, so
  // wait on the notices and their actions themselves.
  await status.waitFor({ state: 'visible', timeout: 40000 })
  await log.waitFor({ state: 'visible', timeout: 40000 })
  await statusRetry.waitFor({ state: 'visible', timeout: 10000 })
  await logRetry.waitFor({ state: 'visible', timeout: 10000 })
  await refresh.waitFor({ state: 'visible', timeout: 10000 })
  const facts = {
    statusNotices: await status.count(),
    logNotices: await log.count(),
    statusTitles: await status.locator('strong').count(),
    logTitles: await log.locator('strong').count(),
    status: (await status.innerText()).trim(),
    log: (await log.innerText()).trim(),
    statusRetryEnabled: await statusRetry.isEnabled(),
    logRetryEnabled: await logRetry.isEnabled(),
    refreshEnabled: await refresh.isEnabled(),
    branchNotices: await h.page.getByTestId('git-branch-changes-error').count(),
    refusalNotices: await h.page.getByTestId('git-panel-filter-refused').count(),
    genericCopy: await h.page.locator('text=/Couldn.t read the/').count(),
    dialogs: await h.page.locator('[role="dialog"]').count(),
  }
  console.log(theme.toUpperCase(), JSON.stringify(facts))
  const names = /safe\.directory/
  if (
    facts.statusNotices !== 1 || facts.logNotices !== 1
    || facts.statusTitles !== 0 || facts.logTitles !== 0
    || !facts.statusRetryEnabled || !facts.logRetryEnabled || !facts.refreshEnabled
    || facts.branchNotices !== 0 || facts.refusalNotices !== 0 || facts.genericCopy !== 0
    || facts.dialogs !== 0
    || !names.test(facts.status) || !names.test(facts.log)
  ) {
    throw new Error(`frame does not show the dubious-ownership state: ${JSON.stringify(facts)}`)
  }
  await h.page.screenshot({ path: join(OUT, `git-panel-dubious-ownership-${theme}.png`) })
  console.log('SHOT', theme)
}
await shoot('dark')
await shoot('light')
await h.close()
