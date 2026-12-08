/**
 * Screenshot harness for #48314: a Bot's Explore memory card (Memory, Recovery)
 * listing a group counted past one page.
 *
 * Runs the REAL built SPA (website/dist) behind the shared `serveDist` server
 * and answers every /api/** call from fixtures through the shared
 * `stubDashboardApi` helper. No gateway, no dashboard auth, no kiro-cli.
 *
 * The scene-specific stub is `GET /api/memory/carve`: the `chat` group counts
 * GROUP_SIZE rows and the entries read pages them by `limit` and `offset`, as
 * the route does. The shots show the bottom of the opened group: on a main build
 * the list stops at the first page with nothing more to press; on this change's
 * build Show more is there, and a second shot shows the group read to its end.
 *
 * Usage: node scripts/capture-48314-memory-carve-show-more.mjs [outDir] [prefix]
 * (prefix is `before` on a main build and `after` on this change's build)
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

import { json } from './lib/boot-api.mjs'
import { serveDist } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'
import { crewsApi } from './lib/crews-fixtures.mjs'

const OUT = process.argv[2] || '/tmp/memory-carve-show-more-shots'
const PREFIX = process.argv[3] || 'after'

mkdirSync(OUT, { recursive: true })

const BOT = 'oncall'
const STORE = 'oncall-mem'
const GROUP_SIZE = 72
const CREWS = [
  { name: 'kirocrew', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default' },
  { name: BOT, kiro_agent: 'kirocrew', workspace: 'oncall', memory_store: STORE },
]

const entry = n => ({
  id: `episode:${n}`, kind: 'episode', crew: BOT, surface: 'chat',
  text: `Memory row ${n + 1} of ${GROUP_SIZE}: the pager rotation note written in chat.`,
})

/** Each branch AWAITS `json()` then returns true; a falsy return means "not handled". */
const memoryApi = async (path, route) => {
  const query = new URL(route.request().url()).searchParams
  if (path === '/api/config/kirocrew') {
    await json(route, { memory_stores: { default: {}, [STORE]: { memory_version: 2, owner_member: BOT } } })
    return true
  }
  if (path === '/api/memory/stores') {
    await json(route, {
      stores: [{
        name: STORE, is_default: false, lineage: 'crew', exists: true, memory_version: 2,
        semantic_count: 18, episodic_count: GROUP_SIZE, lessons_count: 0,
        facets_supported: true, backup_count: 0, newest_backup: null,
      }],
      active: 'default',
    })
    return true
  }
  if (path === '/api/memory/carve') {
    if (query.get('count_by')) {
      await json(route, { store: STORE, counts: { chat: GROUP_SIZE } })
      return true
    }
    const offset = Number(query.get('offset') || 0)
    const end = Math.min(GROUP_SIZE, offset + Number(query.get('limit') || 50))
    await json(route, { store: STORE, entries: Array.from({ length: Math.max(end - offset, 0) }, (_, i) => entry(offset + i)) })
    return true
  }
  if (path === '/api/memory/retired') {
    await json(route, { retired: [] })
    return true
  }
  if (path === '/api/memory/backups') {
    await json(route, { backups: [] })
    return true
  }
  return false
}

const { srv, base } = await serveDist()
const browser = await chromium.launch()
try {
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  logPageProblems(page)
  await stubDashboardApi(page, {
    extra: async (path, route) => (await memoryApi(path, route))
      || (await crewsApi({ crews: CREWS, defaultAgent: 'kirocrew' })(path, route)),
    // Pin the locale so the shot does not follow the runner's language.
    localStorageEntries: { 'mc-lang': 'en' },
  })

  await page.goto(base + '/capabilities', { waitUntil: 'domcontentloaded' })
  const main$ = page.locator('#main-content')
  await main$.locator('[data-testid="crew-card"]', { hasText: BOT }).first().click()
  const sheet = page.getByRole('dialog')
  await sheet.locator('[data-testid="next-rail-memory"]').click()
  await sheet.locator('[data-testid="next-memory-tab-recovery"]').click()

  await sheet.getByRole('button', { name: new RegExp(`chat.*${GROUP_SIZE}`) }).click()
  const rows = sheet.locator('table tbody tr', { hasText: 'Memory row' })
  await rows.first().waitFor({ state: 'visible', timeout: 15000 })

  const shoot = async (name) => {
    await rows.last().scrollIntoViewIfNeeded()
    const file = join(OUT, `${PREFIX}-${name}.png`)
    await page.screenshot({ path: file })
    console.log('wrote', file, `(${await rows.count()} rows listed)`)
  }

  await shoot('01-group-opened')
  const more = sheet.getByRole('button', { name: 'Show more' })
  if (await more.count()) {
    await more.click()
    await sheet.getByText(`Memory row ${GROUP_SIZE} of ${GROUP_SIZE}:`, { exact: false }).last().waitFor({ state: 'visible', timeout: 15000 })
    await shoot('02-group-read-to-the-end')
  }
  await context.close()
} finally {
  await browser.close()
  srv.close()
}
