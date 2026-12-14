/**
 * Screenshot harness for #33210: sentences glued from catalog pieces around a
 * styled name.
 *
 * Shoots the surface where the old catalog pieces read in English word order
 * around the styled words in Japanese:
 *
 *  1. `devfleet`: the Dev Fleet how-to paragraph (bold Pull + Build, Pod, Rebase,
 *     Prune).
 *
 * The other two (an Issue Radar issue and pull request whose timeline holds a
 * title change) left with that app's page for its own repository.
 *
 * Runs the REAL built SPA behind the shared loopback static server with every
 * /api/** call answered from fixtures.
 *
 * Usage: npm run build && node scripts/capture-33210-styled-name-sentences.mjs <outDir> <before|after> [distDir] [lang]
 *   Run `before` against a build of origin/main (pass its dist as distDir).
 */
import { chromium } from 'playwright'
import { mkdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/33210-styled-name-sentences'
const LABEL = process.argv[3] === 'before' ? 'before' : 'after'
const DIST = process.argv[4] || DEFAULT_DIST
const LANG = process.argv[5] || 'ja'
mkdirSync(OUT, { recursive: true })

// The catalog of the build being shot, so a `before` run reads origin/main's keys.
const catalog = JSON.parse(readFileSync(join(DIST, '..', 'src', 'i18n', 'locales', `${LANG}.json`), 'utf8'))
const tr = key => key.split('.').reduce((node, part) => node?.[part], catalog)

const now = Math.floor(Date.now() / 1000)
const FLEET = {
  base_branch: 'main', gateway_service_active: true, manual_restart: 'kirocrew restart',
  live_state_known: true, staged_target: null, staged_cancel_available: false,
  worktrees: [
    { name: 'main', is_main: true, is_live: true, is_staged: false, running: false, has_dist: true, behind: 0, branch: 'main', path: '/w/main', last_updated_at: now - 900 },
    { name: 'kirocrew-wt-widgets', is_main: false, is_live: false, is_staged: false, running: true, port: 7780, health: 200, has_dist: true, behind: 2, branch: 'feat/widgets', path: '/w/kirocrew-wt-widgets', last_updated_at: now - 3600 },
  ],
}

const extra = async (path, route) => {
  if (path === '/api/members') return json(route, { members: [], default_agent: 'kirocrew' }), true
  if (path === '/api/apps') {
    return json(route, [
      { name: 'dev-fleet', displayName: 'Dev Fleet', enabled: true, builtin: true, version: '0.1.0', ui: { pages: [{ route: '/dev-fleet', label: 'Dev Fleet', icon: 'Server' }] } },
    ]), true
  }
  if (path === '/apps/dev-fleet/api/fleet') return json(route, FLEET), true
  if (path === '/apps/dev-fleet/api/disk') return json(route, { total_mb: 2048 }), true
  if (path.startsWith('/apps/dev-fleet/api/')) return json(route, {}), true
  return false
}

let failures = 0
const fail = msg => { console.error(`FAIL: ${msg}`); failures++ }

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch()

const open = async (url, theme) => {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  const localStorageEntries = { 'mc-lang': LANG, 'mc-privacy-notice-v1': '1', 'mc-onboarded': '1' }
  await stubDashboardApi(page, { extra, theme, localStorageEntries })
  logPageProblems(page)
  await page.goto(`${base}${url}`, { waitUntil: 'domcontentloaded' })
  return { context, page }
}

/** Check the page shows the new whole sentence (after) or still the old fragment (before). */
const expectText = async (page, name, probe) => {
  const text = (await page.locator('body').innerText()).replaceAll('\n', ' ')
  if (!probe || !text.includes(probe)) fail(`${name}: expected ${JSON.stringify(probe)} on the page`)
}
const firstPlain = value => value.split('<')[0].replace(/\s+/g, ' ').trim()

for (const theme of ['light', 'dark']) {
  // 1. Dev Fleet how-to paragraph
  {
    const { context, page } = await open('/dev-fleet', theme)
    await page.getByText('kirocrew-wt-widgets').first().waitFor({ timeout: 30000 }).catch(() => fail('devfleet: rows did not render'))
    await page.waitForTimeout(800)
    const how = LABEL === 'after'
      ? firstPlain(tr('pages.devFleetPage.row_actions_how_to'))
      : firstPlain(tr('pages.devFleetPage.each_row_below_is_a_git_worktree_discovered_from'))
    await expectText(page, 'devfleet', how)
    await page.screenshot({ path: `${OUT}/01-devfleet-${LANG}-${LABEL}-${theme}.png`, clip: { x: 0, y: 0, width: 1280, height: 420 } })
    console.log(`wrote 01-devfleet-${LANG}-${LABEL}-${theme}.png`)
    await context.close()
  }
}

await browser.close()
srv.close()
if (failures) { console.error(`${failures} assertion(s) failed`); process.exit(1) }
console.log('OK')
