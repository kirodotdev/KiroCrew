/**
 * Real-browser evidence for #60983: a sidebar action whose request throws shows
 * its own translated line with a next step, never the exception text.
 *
 * Runs the REAL built SPA (website/dist) behind the shared loopback static
 * server with every /api/** read answered from fixtures. Each scene's write is
 * aborted at the network layer, so the call throws a fetch `TypeError` the way
 * a dropped connection does. Scenes, each in dark and light:
 *
 *   folder-cleanup  header ⋮ → Clean up empty folders… → Delete
 *   session-cleanup header ⋮ → Clean up sessions → Archive 1 session
 *   bulk-switch     header ⋮ → Switch all to model… → Auto → Switch 1 session
 *   lane-seed       header ⋮ → Switch to board view (the lane writes throw)
 *
 * Asserted per frame: the translated line shows, and no fetch error text does.
 *
 * Usage: node scripts/capture-60983-thrown-request-text.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

import { serveDist } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/60983-thrown-request-text'
mkdirSync(OUT, { recursive: true })
const now = Math.floor(Date.now() / 1000)
const old = '2026-01-01T00:00:00Z'

const FOLDERS = [{ id: 'f-empty', name: 'old-experiments', parent_id: null }]
const SLOTS = [
  { key: 'chat-a', title: 'Ship the compaction fix', running: false, messages: 4, agent: 'kirocrew', modified: now, last_ts: new Date().toISOString(), folder_id: '', model: 'claude' },
  { key: 'chat-b', title: 'Retire the legacy importer', running: false, messages: 2, agent: 'kirocrew', modified: now - 90 * 86400, last_ts: old, created: old, folder_id: '', model: 'claude' },
]
const CHECK = []
const check = (label, ok) => { CHECK.push([label, ok]); console.log(`${label} => ${ok ? 'OK' : 'FAIL'}`) }

const extra = async (path, route) => {
  const method = route.request().method()
  const body = method === 'POST' ? (route.request().postDataJSON() ?? {}) : {}
  if (path === '/api/chat/folders/cleanup') {
    if (body.dry_run) return await json(route, { ids: ['f-empty'], archived: {} }), true
    return await route.abort('connectionreset'), true
  }
  if (path === '/api/chat/slots/cleanup') {
    if (body.dry_run) return await json(route, { ok: true, archived: 0, keys: ['chat-b'], failed: [], dry_run: true, count: 1 }), true
    return await route.abort('connectionreset'), true
  }
  if (path === '/api/chat/slots/model' && method === 'POST') return await route.abort('connectionreset'), true
  if (path === '/api/chat/tag-columns' && method === 'POST') return await route.abort('connectionreset'), true
  if (path === '/api/models') return await json(route, [{ model_name: 'auto', description: 'Default' }, { model_name: 'claude-sonnet-5', display_name: 'Sonnet 5', description: '' }]), true
  if (path === '/api/chat/tag-columns') return await json(route, []), true
  if (path.startsWith('/api/chat/slots/') && method === 'GET') return await json(route, { running: false, has_more: false, total: 0, queue: [], messages: [] }), true
  return false
}

async function openMenu(page, item) {
  await page.getByLabel('More options').first().click()
  await page.getByText(item, { exact: true }).first().click()
}

const SCENES = [
  {
    name: 'folder-cleanup', testId: 'folder-cleanup-error',
    line: 'Could not finish the cleanup. Check the connection to the gateway, then try again.',
    run: async page => {
      await openMenu(page, 'Clean up empty folders…')
      await page.getByTestId('folder-cleanup-confirm').click()
    },
    frame: page => page.getByRole('dialog'),
  },
  {
    name: 'session-cleanup', testId: 'cleanup-error',
    line: 'Could not archive the sessions. Check the connection to the gateway, then try again.',
    run: async page => {
      await openMenu(page, 'Clean up sessions')
      await page.getByRole('button', { name: /^Archive 1 session$/ }).click()
    },
    frame: page => page.locator('aside, nav').first(),
  },
  {
    name: 'bulk-switch', testId: 'bulk-model-error',
    line: 'Could not switch the sessions. Check the connection to the gateway, then try again.',
    run: async page => {
      await openMenu(page, 'Switch all to model…')
      await page.getByRole('option', { name: /auto/i }).first().click()
      await page.getByRole('button', { name: /^Switch \d+ sessions?$/ }).click()
    },
    frame: page => page.locator('aside, nav').first(),
  },
  {
    name: 'lane-seed', testId: 'lane-seed-error',
    line: 'Check the connection to the gateway, then press Try again.',
    run: async page => { await openMenu(page, 'Switch to board view') },
    frame: page => page.locator('aside, nav').first(),
  },
]

async function capture(browser, base, scene, theme) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  logPageProblems(page)
  await stubDashboardApi(page, {
    theme, folders: FOLDERS, slots: SLOTS, extra,
    localStorageEntries: { 'mc-lang': 'en', 'mc-active-slot': 'chat-a', 'mc-privacy-notice-v1': '1', 'mc-sidebar-pinned': 'true' },
  })
  await page.goto(base + '/chat', { waitUntil: 'domcontentloaded' })
  await page.getByText('Ship the compaction fix', { exact: true }).first().waitFor({ state: 'visible', timeout: 30000 })
  await scene.run(page)
  const notice = page.getByTestId(scene.testId)
  await notice.waitFor({ state: 'visible', timeout: 20000 })
  const text = await notice.innerText()
  check(`[${scene.name}-${theme}] translated line shows`, text.includes(scene.line))
  check(`[${scene.name}-${theme}] no fetch error text`, !/fetch|network|ERR_|connection reset/i.test(text.replace(scene.line, '')))
  await page.mouse.move(1270, 790)
  await page.waitForTimeout(400)
  const out = join(OUT, `${scene.name}-${theme}.png`)
  await page.screenshot({ path: out })
  console.log('wrote', out)
  await context.close()
}

const { srv, base } = await serveDist()
const browser = await chromium.launch()
try {
  for (const scene of SCENES) for (const theme of ['light', 'dark']) await capture(browser, base, scene, theme)
} finally {
  await browser.close()
  srv.close()
}
const failed = CHECK.filter(([, ok]) => !ok).length
console.log(`${CHECK.length - failed} of ${CHECK.length} checks passed`)
process.exit(failed ? 1 : 0)
