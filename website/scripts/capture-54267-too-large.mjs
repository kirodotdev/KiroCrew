/**
 * Screenshot harness for #54267: an artifact the sandbox-doc mint refuses as
 * too large shows a too-large notice with Download, not a Retry.
 *
 * Runs the REAL built SPA (website/dist) behind serveDist with every /api/**
 * call answered from fixtures, and asserts the notice text and buttons before
 * it photographs. Usage: node scripts/capture-54267-too-large.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/54267-too-large'
mkdirSync(OUT, { recursive: true })

const LOCALES = fileURLToPath(new URL('../src/i18n/locales/', import.meta.url))
const en = JSON.parse(readFileSync(LOCALES + 'en.json', 'utf-8'))
const TOO_LARGE = en.components.artifactBody.too_large
const DOWNLOAD = en.pages.artifactDetailPage.download
const RETRY = en.components.artifactBody.retry

const ARTIFACT = {
  slug: 'quarterly-report',
  name: 'Quarterly report',
  kind: 'widget',
  source: 'chat',
  session_title: 'Large report',
  description: 'Fixture artifact for the too-large notice',
  tags: [],
  version: 1,
  pinned: false,
  created_at: '2026-12-16T10:00:00.000000+00:00',
  updated_at: '2026-12-16T11:00:00.000000+00:00',
  content: '<div style="padding:24px;font:14px system-ui"><h2>Quarterly report</h2></div>',
}

const extra = async (path, route) => {
  if (path === '/api/artifacts') return json(route, { artifacts: [ARTIFACT] }), true
  if (path === '/api/artifact-folders') return json(route, { folders: [] }), true
  if (path === '/api/artifacts/session-docs') return json(route, { docs: [] }), true
  if (path === '/api/sandbox-doc') {
    return json(route, { error: 'document too large', code: 'too_large' }, 413), true
  }
  const m = /^\/api\/artifacts\/([^/]+)(\/.*)?$/.exec(path)
  if (!m) return false
  const rest = m[2] || ''
  if (rest === '/versions') return json(route, { slug: ARTIFACT.slug, versions: [1] }), true
  if (rest === '/events') return json(route, { slug: ARTIFACT.slug, events: [] }), true
  if (rest === '/comments') return json(route, { comments: [] }), true
  if (rest === '/upstream-status') return json(route, {}), true
  if (rest === '') return json(route, ARTIFACT), true
  return false
}

async function main() {
  const { srv, base } = await serveDist(DEFAULT_DIST)
  const browser = await chromium.launch()
  const context = await browser.newContext({ viewport: { width: 1500, height: 1100 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  await stubDashboardApi(page, { extra })
  logPageProblems(page)

  await page.goto(base + `/artifacts/${ARTIFACT.slug}`, { waitUntil: 'domcontentloaded' })
  const notice = page.getByText(TOO_LARGE)
  await notice.waitFor({ timeout: 15000 })
  const box = page.locator('div.relative.rounded-xl', { has: notice })
  const downloads = await box.getByRole('button', { name: DOWNLOAD }).count()
  const retries = await box.getByRole('button', { name: RETRY }).count()
  console.log(`ASSERT notice=1 download=${downloads} retry=${retries}`)
  if (downloads !== 1 || retries !== 0) throw new Error('notice does not show Download without Retry')

  await page.screenshot({ path: `${OUT}/after-too-large.png`, clip: { x: 0, y: 0, width: 1500, height: 760 } })
  console.log('wrote', `${OUT}/after-too-large.png`)
  await browser.close()
  srv.close()
}

main().catch(err => { console.error(err); process.exit(1) })
