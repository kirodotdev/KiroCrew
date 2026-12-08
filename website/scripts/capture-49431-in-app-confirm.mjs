/**
 * Screenshot harness for the in-app confirm the Prompts and Custom agents panes
 * raise before a discard or a delete.
 *
 * Runs the REAL built SPA (website/dist) behind the shared in-process static
 * server and answers every /api/** call from fixtures via Playwright route
 * interception: gateway-free, no kiro-cli, no dashboard auth.
 *
 * Four frames: a prompt's Delete, a prompt editor's Cancel over a dirty edit,
 * a custom agent's Delete from the More actions menu, and a custom agent's
 * Discard over a dirty draft.
 *
 * SELF-CHECKS (throw = no stale frame): each frame is an in-app dialog with
 * today's wording, and no native dialog opened during the run.
 *
 * Usage: node scripts/capture-49431-in-app-confirm.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/49431-in-app-confirm'
mkdirSync(OUT, { recursive: true })

const PROMPT = {
  name: 'release-notes', fullName: 'release-notes', description: 'Draft release notes',
  path: '/work/prompts/release-notes.md', package: '', source: 'global',
}
const PROMPT_BODY = '---\ndescription: Draft release notes\n---\n\nSummarize the merged changes since the last tag.'

const TEMPLATE = {
  name: 'reviewer', filename: 'reviewer.json', description: 'Careful reviewer', model: '',
  skills: [], mcp_servers: [], package: '', source: 'user', read_only: null, used_by: [],
  default_eligible: true, private_to: '',
}

const { srv, base } = await serveDist()
const browser = await chromium.launch()
let nativeDialogs = 0

async function openPage(path) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, baseURL: base })
  const page = await ctx.newPage()
  logPageProblems(page)
  page.on('dialog', d => { nativeDialogs += 1; void d.dismiss() })
  await stubDashboardApi(page, {
    extra: async (p, route) => {
      if (p === '/api/prompts') { await json(route, [PROMPT]); return true }
      if (p.startsWith('/api/prompts/')) { await json(route, { content: PROMPT_BODY, redacted: false, hash: 'a'.repeat(64) }); return true }
      if (p === '/api/agents/templates') { await json(route, { templates: [TEMPLATE], agents_folder: '/work/agents' }); return true }
      if (p.startsWith('/api/agents/detail/')) {
        await json(route, { name: 'reviewer', description: 'Careful reviewer', prompt: 'Review every diff line by line.', tools: [], allowedTools: [], skills: [] })
        return true
      }
      return false
    },
  })
  await page.goto(path, { waitUntil: 'domcontentloaded' })
  return { ctx, page }
}

/** Wait for the in-app confirm, check its text, and save the frame. */
async function shoot(page, text, file) {
  const dialog = page.getByRole('dialog').filter({ hasText: text })
  await dialog.waitFor({ state: 'visible', timeout: 10000 })
  // Settled once the dialog and every ancestor are fully opaque and unscaled.
  await dialog.evaluate(el => new Promise(resolve => {
    const settled = () => {
      for (let n = el; n; n = n.parentElement) {
        const cs = getComputedStyle(n)
        if (cs.opacity !== '1' || (cs.transform !== 'none' && !cs.transform.startsWith('matrix(1, 0, 0, 1'))) return false
      }
      return true
    }
    const tick = () => (settled() ? resolve() : requestAnimationFrame(tick))
    tick()
  }))
  await page.screenshot({ path: `${OUT}/${file}` })
  console.log(`wrote ${OUT}/${file}`)
}

try {
  {
    const { ctx, page } = await openPage('/capabilities?tab=prompts')
    const pane = page.getByTestId('side-panel-pane')
    await pane.getByRole('option', { name: /release-notes/ }).click()
    await pane.getByRole('button', { name: 'Delete', exact: true }).click()
    await shoot(page, 'Delete prompt “release-notes”? This removes the file.', 'prompts-delete.png')
    await page.getByRole('dialog').getByRole('button', { name: 'Cancel' }).click()
    await pane.getByRole('button', { name: 'Edit', exact: true }).click()
    await page.getByPlaceholder(/markdown the agent receives/).fill('An edit not saved yet.')
    await pane.getByRole('button', { name: 'Cancel', exact: true }).click()
    await shoot(page, 'Discard unsaved changes?', 'prompts-discard.png')
    await ctx.close()
  }
  {
    const { ctx, page } = await openPage('/capabilities?tab=templates')
    const pane = page.getByTestId('side-panel-pane')
    const prompt = pane.getByRole('textbox', { name: 'Prompt' })
    await prompt.waitFor({ state: 'visible', timeout: 15000 })
    await pane.getByRole('button', { name: /more actions/i }).click()
    await page.getByRole('menuitem', { name: 'Delete' }).click()
    await shoot(page, 'only its file is removed from “/work/agents”', 'templates-delete.png')
    await page.getByRole('dialog').getByRole('button', { name: 'Cancel' }).click()
    await prompt.fill('Review every diff line by line, then summarize.')
    await pane.getByRole('button', { name: 'Discard', exact: true }).click()
    await shoot(page, 'Discard unsaved changes?', 'templates-discard.png')
    await ctx.close()
  }
  if (nativeDialogs) throw new Error(`${nativeDialogs} native dialog(s) opened`)
} finally {
  await browser.close()
  srv.close()
}
