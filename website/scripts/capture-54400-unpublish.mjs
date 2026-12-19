/**
 * Screenshot harness for #54400: a published artifact's Publish panel offers
 * Unpublish, and the question it asks names the link that stops working.
 *
 * Runs the REAL built SPA (website/dist) behind serveDist with every /api/**
 * call answered from fixtures, and asserts the button and the dialog text
 * before it photographs. Its DELETE is held open for a still of the pending
 * withdrawal, with the destinations disabled. A second, expired fixture artifact covers the card with no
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
const UNPUBLISH_EXPIRED = en.components.publishHub.unpublish_expired
const UNPUBLISHING = en.components.publishHub.unpublishing
const FAILED = en.components.publishHub.unpublish_failed
const NEXT_STEP = en.components.publishHub.unpublish_failed_next_step.replace('{{provider}}', 'MarkBin')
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
const deleteUrls = []
let releaseDelete = () => {}
const deleteHeld = new Promise(resolve => { releaseDelete = resolve })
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
  if (rest === '/publish' && route.request().method() === 'DELETE') {
    deleteUrls.push(route.request().url())
    // The published fixture's withdrawal is held open until the pending still is taken.
    if (m[1] === ARTIFACT.slug) {
      await deleteHeld
      return json(route, { ...ARTIFACT, publication: null }), true
    }
    return json(route, { error: REFUSAL }, 503), true
  }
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

  // Pending: the DELETE is held open, so the panel shows the withdrawal in flight.
  await dialog.getByRole('button', { name: UNPUBLISH, exact: true }).click()
  await page.getByRole('button', { name: UNPUBLISHING }).waitFor({ timeout: 10000 })
  // Detached means the exit animation is over; then wait for the rows themselves.
  await page.getByRole('dialog').waitFor({ state: 'detached', timeout: 10000 })
  const rows = page.getByRole('button').filter({ hasText: /^(MarkBin|Ephy)$/ })
  await rows.nth(1).waitFor({ timeout: 10000 })
  const rowCount = await rows.count()
  let disabledRows = 0
  for (let i = 0; i < rowCount; i++) if (await rows.nth(i).isDisabled()) disabledRows++
  console.log(`ASSERT pending_label_shown=true destination_rows=${rowCount} disabled_rows=${disabledRows}`)
  if (rowCount === 0 || disabledRows !== rowCount) throw new Error('the pending state leaves destinations usable')
  await page.screenshot({ path: `${OUT}/after-pending.png` })
  releaseDelete()
  await page.getByTestId('publish-hub-publication').waitFor({ state: 'detached', timeout: 10000 })
  console.log('wrote', `${OUT}/after-pending.png`)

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

  // The copy is gone, so the button says it removes the expired copy.
  const expiredButton = card.getByRole('button', { name: UNPUBLISH_EXPIRED, exact: true })
  console.log(`ASSERT expired_button_label=${await expiredButton.count() === 1}`)
  if (await expiredButton.count() !== 1) throw new Error('the expired button label is wrong')
  await expiredButton.click()
  const expiredDialog = page.getByRole('dialog')
  await expiredDialog.waitFor({ timeout: 5000 })
  const dialogText = await expiredDialog.textContent()
  const namesDestination = !dialogText.includes('markbin.example') && dialogText.includes('MarkBin')
  const titleMatches = dialogText.includes(en.components.publishHub.unpublish_expired_confirm_title)
  console.log(`ASSERT expired_dialog_names_destination_not_link=${namesDestination} expired_dialog_title_matches=${titleMatches}`)
  if (!namesDestination || !titleMatches) throw new Error('the expired confirm is wrong')
  await page.screenshot({ path: `${OUT}/after-expired-confirm.png` })

  await expiredDialog.getByRole('button', { name: UNPUBLISH_EXPIRED, exact: true }).click()
  // The refusal notice sits above the card, outside it.
  const reason = page.getByText(REFUSAL)
  await reason.waitFor({ timeout: 10000 })
  // Photograph only after the confirm's exit animation has finished.
  await page.getByRole('dialog').waitFor({ state: 'detached', timeout: 10000 })
  // Full frame: the notice (title, reason, next step) and the card together in view.
  // An instant scroll, so the frame is settled once the call returns.
  const failed = page.getByText(FAILED, { exact: true })
  await failed.evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }))
  const kept = await card.getByRole('button', { name: UNPUBLISH_EXPIRED }).count()
  const nextStep = await page.getByText(NEXT_STEP).count()
  const vh = page.viewportSize().height
  const inView = async loc => { const b = await loc.boundingBox(); return !!b && b.y >= 0 && b.y + b.height <= vh }
  const framed = await inView(failed) && await inView(reason) && await inView(page.getByText(NEXT_STEP))
  const pinned = new URL(deleteUrls.at(-1) || 'http://x/').searchParams.get('publication_id') === 'old-report'
  console.log(`ASSERT refused_reason_shown=true next_step_shown=${nextStep === 1} notice_in_frame=${framed} card_kept_unpublish=${kept} dialog_gone=true delete_names_publication=${pinned}`)
  if (kept !== 1 || nextStep !== 1 || !framed || !pinned) throw new Error('the refused card is wrong')
  await page.screenshot({ path: `${OUT}/after-refused.png` })
  console.log('wrote', `${OUT}/after-expired-panel.png`, `${OUT}/after-expired-confirm.png`, `${OUT}/after-refused.png`)
  await browser.close()
  srv.close()
}

main().catch(err => { console.error(err); process.exit(1) })
