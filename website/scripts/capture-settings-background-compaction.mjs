/**
 * Screenshot harness for background compaction in Settings -> Chat -> Advanced:
 * the "Compact long chats in the background" switch
 * (`session.background_compaction`), drawn directly below Auto-compact threshold.
 * It saves through PATCH /api/config/kirocrew and reads back from
 * GET /api/config/kirocrew, answered here from one stateful fixture.
 *
 * Runs the REAL built SPA (website/dist) behind `lib/serve-dist.mjs`, answering
 * every other /api/** call from fixtures. No gateway.
 *
 * Shots:
 *  1. Nothing stored: the switch is on, right below Auto-compact threshold.
 *  2. After a click: the harness asserts the PATCH carried false and the switch
 *     reads back off.
 *  3. Settings > Developer > Feature previews no longer lists the row.
 *
 * Usage: node scripts/capture-settings-background-compaction.mjs [outDir]
 */
import { mkdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { json } from './lib/boot-api.mjs'
import { openSettingsPage } from './lib/settings-capture.mjs'

const OUT = process.argv[2] || '../temp-screenshots/settings-background-compaction'
const LOCALES = fileURLToPath(new URL('../src/i18n/locales/', import.meta.url))
const KEY = 'session.background_compaction'

mkdirSync(OUT, { recursive: true })

const chat = JSON.parse(readFileSync(LOCALES + 'en.manual.json', 'utf-8')).pages?.settings?.chatPanel
const LABEL = chat?.background_compaction
if (!LABEL) throw new Error('catalog key missing -- pages.settings.chatPanel.background_compaction renamed?')

const { browser, page, srv, base } = await openSettingsPage({ tab: 'chat' })

await page.route('**/api/models', route => json(route, [{ model_name: 'auto', description: 'Auto' }]))
await page.route('**/api/chat/title-prompt', route => json(route, {
  default_instructions: 'Name the chat by its topic.', max_chars: 500, prompts: [],
}))
const stored = { autocompact_pct: 70 }
const patches = []
await page.route('**/api/config/kirocrew', route => {
  const req = route.request()
  if (req.method() === 'PATCH') {
    const { path, value } = req.postDataJSON()
    patches.push({ path, value })
    if (path === KEY) stored.background_compaction = value
    return json(route, { ok: true })
  }
  return json(route, { session: { ...stored } })
})

await page.goto(`${base}/settings/chat/advanced`, { waitUntil: 'domcontentloaded' })
const toggle = page.getByRole('switch', { name: LABEL })
await toggle.waitFor({ state: 'visible', timeout: 15_000 })
await page.waitForFunction(el => el.getAttribute('aria-disabled') !== 'true', await toggle.elementHandle())
await page.locator('[data-setting-key="session.autocompact_pct"]').scrollIntoViewIfNeeded()
await page.waitForTimeout(400)
if (!(await toggle.isChecked())) throw new Error('expected the switch to be on with nothing stored')
const order = await page.locator('[data-setting-key]').evaluateAll(els => els.map(el => el.getAttribute('data-setting-key')))
if (order[order.indexOf('session.autocompact_pct') + 1] !== KEY) throw new Error(`expected the switch right below Auto-compact, saw ${JSON.stringify(order)}`)
await page.screenshot({ path: join(OUT, '01-chat-advanced-on-by-default.png'), fullPage: false })
console.log('captured 01-chat-advanced-on-by-default.png')

await toggle.click()
await page.waitForFunction(el => el.getAttribute('aria-checked') === 'false', await toggle.elementHandle(), { timeout: 5_000 })
await page.waitForTimeout(600)
const sent = patches.filter(p => p.path === KEY).map(p => p.value)
if (sent.length !== 1 || sent[0] !== false) throw new Error(`expected one PATCH of false, saw ${JSON.stringify(sent)}`)
await page.mouse.move(0, 0)
await page.screenshot({ path: join(OUT, '02-chat-advanced-switched-off.png'), fullPage: false })
console.log('captured 02-chat-advanced-switched-off.png')

await page.goto(`${base}/settings/developer/feature-previews`, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1500)
if (await page.getByText(LABEL, { exact: true }).count()) throw new Error('expected Feature previews to no longer list the row')
await page.screenshot({ path: join(OUT, '03-feature-previews-without-the-row.png'), fullPage: false })
console.log('captured 03-feature-previews-without-the-row.png')

await browser.close()
srv.close()
