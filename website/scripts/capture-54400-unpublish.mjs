/**
 * Screenshot harness for #54400: a published artifact's Publish panel offers
 * Unpublish, and the question it asks names the link that stops working.
 *
 * Runs the REAL built SPA (website/dist) behind serveDist with every /api/**
 * call answered from fixtures, and asserts the button and the dialog text
 * before it photographs. A second, expired fixture artifact covers the card with no
 * link, its confirm, and a refused Unpublish: its DELETE is answered 503 so the card
 * stays with the reason shown. Usage: node scripts/capture-54400-unpublish.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/54400-unpublish'
mkdirSync(OUT, { recursive: true })

const LOCALES = fileURLToPath(new URL('../src/i18n/locales/', import.meta.url))
const en = JSON.parse(readFileSync(LOCALES + 'en.manual.json', 'utf-8'))
const generated = JSON.parse(readFileSync(LOCALES + 'en.json', 'utf-8'))
const UNPUBLISH = en.components.publishHub.unpublish
const MORE = generated.pages.artifactDetailPage.more_actions
const PUBLISH = generated.pages.artifactDetailPage.publish
const BACK = generated.components.publishHub.back
const REFUSAL = 'destination is not reachable'

const LINK = 'https://markbin.example/b/q4-report'
const ARTIFACT = {
  slug: 'quarterly-report',
  name: 'Quarterly report',
  kind: 'markdown',
  source: 'chat',
  session_title: 'Quarterly report',
  description: 'Fixture artifact for the Unpublish control',
  tags: [],
  version: 1,
  pinned: false,
  created_at: '2026-12-16T10:00:00.000000+00:00',
  updated_at: '2026-12-16T11:00:00.000000+00:00',
  content: '# Quarterly report\n\nFixture content.',
  publication: {
    artifact_id: 'q4-report',
    view_url: LINK,
    provider: 'markbin',
    visibility: 'PUBLIC',
    shared_with: [],
    auto_sync: false,
    last_synced_kirocrew_version: 1,
    version_map: { 1: 1 },
    published_at: '2026-12-16T11:00:00Z',
    published_by: 'you',
    last_error: '',
    notice: '',
  },
}
const EXPIRED = {
  ...ARTIFACT,
  slug: 'expired-report',
  name: 'Expired report',
  session_title: 'Expired report',
  description: 'Fixture artifact whose publication expired',
  publication: {
    ...ARTIFACT.publication,
    artifact_id: 'old-report',
    view_url: 'https://markbin.example/b/old-report',
    expired: true,
    expires_at: '2026-12-10T00:00:00Z',
  },
}
const BY_SLUG = { [ARTIFACT.slug]: ARTIFACT, [EXPIRED.slug]: EXPIRED }
const PROVIDERS = [
  { name: 'markbin', display_name: 'MarkBin', capabilities: [], kind_support: 'native', capable: true, available: true },
  { name: 'ephy', display_name: 'Ephy', capabilities: [], kind_support: 'native', capable: true, available: true },
]

const extra = async (path, route) => {
  if (path === '/api/artifacts') return json(route, { artifacts: [ARTIFACT, EXPIRED] }), true
  if (path === '/api/artifact-folders') return json(route, { folders: [] }), true
  if (path === '/api/artifacts/session-docs') return json(route, { docs: [] }), true
  if (path === '/api/artifacts/publish-providers') return json(route, { providers: PROVIDERS, kind: 'markdown' }), true
  if (path === '/api/publish-providers') return json(route, { providers: [] }), true
  const m = /^\/api\/artifacts\/([^/]+)(\/.*)?$/.exec(path)
  if (!m || !BY_SLUG[m[1]]) return false
  const rest = m[2] || ''
  // The destination refuses the withdrawal, as an unreachable one does.
  if (rest === '/publish' && route.request().method() === 'DELETE') return json(route, { error: REFUSAL }, 503), true
  if (rest === '/versions') return json(route, { slug: m[1], versions: [1] }), true
  if (rest === '/events') return json(route, { slug: m[1], events: [] }), true
  if (rest === '/comments') return json(route, { comments: [] }), true
  if (rest === '/upstream-status') return json(route, {}), true
  if (rest === '') return json(route, BY_SLUG[m[1]]), true
  return false
}

async function main() {
  const { srv, base } = await serveDist(DEFAULT_DIST)
  const browser = await chromium.launch()
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  await stubDashboardApi(page, { extra })
  logPageProblems(page)

  await page.goto(base + `/artifacts/${ARTIFACT.slug}`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: MORE }).first().click({ timeout: 15000 })
  await page.getByRole('menuitemcheckbox', { name: PUBLISH }).click()
  const button = page.getByRole('button', { name: UNPUBLISH })
  await button.waitFor({ timeout: 15000 })
  console.log(`ASSERT unpublish_buttons=${await button.count()}`)
  await page.screenshot({ path: `${OUT}/after-panel.png` })

  await button.click()
  const dialog = page.getByRole('dialog')
  await dialog.waitFor({ timeout: 5000 })
  const text = await dialog.textContent()
  // The confirm body quotes the link as “<link>”; compare it whole, not as a substring.
  const named = /“([^”]*)”/.exec(text)?.[1]
  const namesLink = named === LINK
  console.log(`ASSERT dialog_names_link=${namesLink}`)
  if (!namesLink) throw new Error('the confirm does not name the link')
  await page.screenshot({ path: `${OUT}/after-confirm.png` })
  console.log('wrote', `${OUT}/after-panel.png`, `${OUT}/after-confirm.png`)
  await page.keyboard.press('Escape')

  // Expired: the panel opens on the publication's own destination; Back reaches the card.
  await page.goto(base + `/artifacts/${EXPIRED.slug}`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: MORE }).first().click({ timeout: 15000 })
  await page.getByRole('menuitemcheckbox', { name: PUBLISH }).click()
  // The shell's history arrow is also named Back, by aria-label only; the panel's has the text.
  await page.getByRole('button').filter({ hasText: new RegExp(`^${BACK}$`) }).click({ timeout: 15000 })
  const card = page.getByTestId('publish-hub-publication')
  await card.waitFor({ timeout: 15000 })
  const cardText = await card.textContent()
  const noLink = !cardText.includes('markbin.example')
  console.log(`ASSERT expired_card_has_no_link=${noLink} expired_heading=${cardText.includes('expired')}`)
  if (!noLink || !cardText.includes('expired')) throw new Error('the expired card is wrong')
  await page.screenshot({ path: `${OUT}/after-expired-panel.png` })

  await card.getByRole('button', { name: UNPUBLISH }).click()
  const expiredDialog = page.getByRole('dialog')
  await expiredDialog.waitFor({ timeout: 5000 })
  const dialogText = await expiredDialog.textContent()
  const namesDestination = !dialogText.includes('markbin.example') && dialogText.includes('MarkBin')
  console.log(`ASSERT expired_dialog_names_destination_not_link=${namesDestination}`)
  if (!namesDestination) throw new Error('the expired confirm is wrong')
  await page.screenshot({ path: `${OUT}/after-expired-confirm.png` })

  await expiredDialog.getByRole('button', { name: UNPUBLISH, exact: true }).click()
  await card.getByText(REFUSAL).waitFor({ timeout: 10000 })
  const kept = await card.getByRole('button', { name: UNPUBLISH }).count()
  console.log(`ASSERT refused_reason_shown=true card_kept_unpublish=${kept}`)
  if (kept !== 1) throw new Error('the refused card lost its publication')
  await page.screenshot({ path: `${OUT}/after-refused.png` })
  console.log('wrote', `${OUT}/after-expired-panel.png`, `${OUT}/after-expired-confirm.png`, `${OUT}/after-refused.png`)
  await browser.close()
  srv.close()
}

main().catch(err => { console.error(err); process.exit(1) })
