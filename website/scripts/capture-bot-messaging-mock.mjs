/**
 * Screenshots for bot messaging on the real Bot page
 * (website/capture/members-page.html, gateway-free like
 * capture-members-page.mjs): its Feature Preview is switched on in the page's
 * storage, and `page.route` serves its Crew API routes from
 * lib/bot-messaging-fixtures.mjs. Channels sit in the Bot list above the Bots.
 * Each frame asserts its state before writing:
 *   bot-messaging-open-channel             roster pinned, #launch open over the chat column
 *   bot-messaging-folded-switcher-open     roster folded, #launch open, the switcher
 *                                     (in the channel header) open over it
 *   bot-messaging-autocomplete             @ autocomplete in the composer
 *   bot-messaging-new-channel              New channel dialog
 *   bot-messaging-new-channel-name-taken   New channel with a name in use: the error
 *   bot-messaging-send-failed              a send the server refused: the draft stays
 *   bot-messaging-reaction-picker          a message's React picker open, each reaction named
 *   bot-messaging-preview-off / -on        Settings > Feature previews, the Bot messaging
 *                                     switch off and on (MCP events off in both: one switch)
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6831 --strictPort   # in another shell
 *   node scripts/capture-bot-messaging-mock.mjs http://127.0.0.1:6831 ../temp-screenshots/bot-messaging
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { MEMBERS } from './lib/members-fixtures.mjs'
import { botMessagingFixture } from './lib/bot-messaging-fixtures.mjs'

const BASE = process.argv[2] || 'http://127.0.0.1:6831'
const OUT = process.argv[3] || '../temp-screenshots/bot-messaging'
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
let failed = false
function check(name, ok, detail) {
  console.log(`${name}: ${ok ? 'OK' : 'MISMATCH'} ${detail}`)
  if (!ok) failed = true
}

const json = (route, body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

async function newPage({ panelW } = {}) {
  const page = await browser.newPage({ viewport: { width: 1680, height: 960 }, deviceScaleFactor: 1 })
  if (panelW) await page.addInitScript((w) => localStorage.setItem('mc-bots-side-panel-width', String(w)), panelW)
  // Bot messaging's one Feature Preview: MCP events stays off.
  await page.addInitScript(() => {
    localStorage.setItem('mc-preview-bot-messaging', '1')
  })
  const botMessaging = botMessagingFixture()
  await page.route(u => /^\/(api|v1)\//.test(new URL(u).pathname), async route => {
    if (await botMessaging(route)) return
    const path = new URL(route.request().url()).pathname
    if (path === '/api/members' || path === '/v1/crew/owner/bots') return json(route, { members: MEMBERS, default_agent: 'kirocrew' })
    if (path === '/api/teams') return json(route, { teams: [] })
    // The machine owner's tab: bot messaging shows to no one else.
    if (path === '/api/auth/me') return json(route, { owner_ok: true })
    if (path === '/api/agents') return json(route, { agents: [], default_agent: 'kirocrew' })
    const thread = path.match(/^\/api\/members\/([^/]+)\/thread$/)
    if (thread) {
      const slug = decodeURIComponent(thread[1])
      return json(route, { slot_key: `member-${slug}`, slug, member: slug, created: false })
    }
    if (/^\/api\/members\/[^/]+\/activity$/.test(path)) return json(route, { slug: 'radar', member: 'radar', capped: false, entries: [] })
    if (/^\/api\/chat\/slots\/[^/]+$/.test(path)) {
      return json(route, { key: 'member-radar', title: 'radar', running: false, messages: [
        { role: 'user', content: 'What did you triage tonight?', ts: '2026-12-16T01:00:00Z' },
        { role: 'assistant', content: 'Six new issues: four covered by open PRs, one routed to needs-human, one queued as auto-fixable.', ts: '2026-12-16T01:00:05Z' },
      ] })
    }
    const isList = /commands|skills|agents|sessions|files|history|models|artifacts|folders/.test(path)
    return route.fulfill({ status: 200, contentType: 'application/json', body: isList ? '[]' : '{}' })
  })
  await page.goto(`${BASE}/capture/members-page.html?theme=dark&route=${encodeURIComponent('/members?member=radar')}`)
  await page.waitForSelector('[data-capture-root]')
  await page.getByTestId('member-main-column').waitFor()
  // With the preview on, radar's page shows its home channel, not its chat.
  await page.getByTestId('bot-home-stream').waitFor()
  await page.waitForTimeout(800)
  return page
}

/** The side panel's Dashboard needs a gateway, so show Sessions. The panel is
 *  hidden while a channel is open, so there may be no tab to press. */
async function panelToSessions(page) {
  const tab = page.getByRole('tab', { name: /Sessions/ }).first()
  if (!(await tab.isVisible().catch(() => false))) return
  await tab.click()
  await page.waitForTimeout(300)
}

async function assertLaunch(page, name) {
  const conv = page.getByTestId('bot-messaging-conversation')
  await conv.waitFor()
  const msgs = await conv.getByTestId('bot-messaging-message').count()
  const reacts = await conv.getByTestId('bot-messaging-reaction').count()
  const mentions = await conv.getByTestId('bot-messaging-mention').count()
  check(`${name} #launch`, msgs >= 5 && reacts >= 2 && mentions >= 2, `msgs=${msgs} reacts=${reacts} mentions=${mentions}`)
  // Details are a drawer behind the header's (i), closed by default.
  check(`${name} drawer closed`, (await page.getByTestId('bot-messaging-info').count()) === 0, 'messages at full width')
  await page.getByTestId('bot-messaging-conversation-header').getByRole('button', { name: /details/i }).click()
  await page.getByTestId('bot-messaging-delivery').locator('summary').click()
  await page.getByTestId('bot-messaging-status').waitFor()
  const info = await page.getByTestId('bot-messaging-info').textContent()
  check(`${name} details`, /Members/.test(info || '') && /Delivery/i.test(info || ''), 'members and delivery shown')
}

/** Close the details drawer again, so a frame after it shows the messages. */
async function closeDetails(page) {
  await page.getByTestId('bot-messaging-info-close').click()
  await page.getByTestId('bot-messaging-info').waitFor({ state: 'detached' })
}

// Roster pinned: #launch opened from the channel rows above the Bots.
{
  const page = await newPage({ panelW: 420 })
  await page.getByTestId('crewmate-switcher').click()
  await page.getByTestId('bot-messaging-switcher-channels').waitFor()
  await page.getByTestId('crewmate-switcher-roster').click()
  await page.getByTestId('bot-messaging-roster-channels').waitFor()
  await page.locator('li [data-testid=bot-messaging-channel-row][data-channel=launch]').click()
  await assertLaunch(page, 'open-channel')
  await panelToSessions(page)
  const rows = await page.locator('li [data-testid=bot-messaging-channel-row]').count()
  const lit = await page.locator('li [data-testid=bot-messaging-channel-row][data-channel=launch][aria-current=true]').count()
  check('open-channel roster rows', rows >= 3 && lit === 1, `channel rows=${rows} launch lit=${lit}`)
  const review = await page.locator('li [data-testid=bot-messaging-channel-row][data-channel=review]').textContent()
  check('open-channel unread', /2/.test(review || ''), `#review row reads "${(review || '').trim()}"`)
  await page.screenshot({ path: `${OUT}/bot-messaging-open-channel.png` })
  // A Bot row closes the channel again and opens its chat.
  await page.getByRole('listitem').filter({ hasText: 'radar' }).getByRole('button').first().click()
  await page.waitForTimeout(400)
  check('open-channel bot row closes it', (await page.getByTestId('bot-messaging-conversation').count()) === 0, 'thread back')
  await page.close()
}

// Roster folded: the switcher moves into the open channel's header and still works.
{
  const page = await newPage({ panelW: 420 })
  await panelToSessions(page)
  await page.getByTestId('crewmate-switcher').click()
  await page.getByTestId('bot-messaging-switcher-channels').waitFor()
  await page.locator('[data-testid=bot-messaging-switcher-channels] [data-channel=launch]').click()
  await assertLaunch(page, 'folded')
  await closeDetails(page)
  const inHeader = page.getByTestId('bot-messaging-conversation-header').getByTestId('crewmate-switcher')
  check('folded switcher in channel header', (await inHeader.count()) === 1 && await inHeader.isVisible(), 'visible over the channel')
  await inHeader.click()
  const list = page.getByTestId('bot-messaging-switcher-channels')
  await list.waitFor()
  await page.waitForTimeout(400)
  const selected = await list.locator('[role=option][aria-selected=true] [data-channel=launch]').count()
  const botRows = await page.getByTestId('crewmate-switcher-row').count()
  const botLit = await page.locator('[data-testid=crewmate-switcher-row][data-active]').count()
  check('folded switcher open over channel', selected === 1 && botRows >= 3 && botLit === 0, `launch selected=${selected} bot rows=${botRows} bot lit=${botLit}`)
  await page.screenshot({ path: `${OUT}/bot-messaging-folded-switcher-open.png` })
  // A Bot picked from it closes the channel; the switcher is back in the thread header.
  await page.getByTestId('crewmate-switcher-row').filter({ hasText: 'fixer' }).first().click()
  await page.getByTestId('bot-messaging-conversation').waitFor({ state: 'detached' })
  check('folded bot pick closes channel', (await page.getByTestId('member-thread-header').getByTestId('crewmate-switcher').count()) === 1, 'switcher back in the thread header')
  await page.close()
}

// Composer and New channel, through the same adapter.
{
  const page = await newPage({ panelW: 420 })
  await panelToSessions(page)
  await page.getByTestId('crewmate-switcher').click()
  await page.locator('[data-testid=bot-messaging-switcher-channels] [data-channel=launch]').click()
  await assertLaunch(page, 'composer')
  await closeDetails(page)
  const input = page.getByTestId('bot-messaging-input')
  await input.click()
  await input.pressSequentially('Thanks! @')
  await page.getByTestId('bot-messaging-autocomplete').waitFor()
  const options = await page.getByTestId('bot-messaging-autocomplete').getByRole('button').count()
  check('autocomplete options', options >= 3, `options=${options}`)
  await page.screenshot({ path: `${OUT}/bot-messaging-autocomplete.png` })
  // joe, radar, fixer: two steps down picks the Bot fixer, which then replies.
  await input.press('ArrowDown')
  await input.press('ArrowDown')
  await input.press('Enter')
  await input.pressSequentially('go ahead')
  await input.press('Enter')
  await page.getByText('mock reply from fixer', { exact: false }).first().waitFor({ timeout: 8000 })
  check('bot replies to mention', true, 'reply arrived through the Crew API routes')
  await page.getByTestId('crewmate-switcher').click()
  await page.getByTestId('bot-messaging-switcher-channels').getByTestId('bot-messaging-new-channel').click()
  const dialog = page.getByTestId('bot-messaging-new-dialog')
  await dialog.waitFor()
  await dialog.getByRole('textbox').fill('release-notes')
  await dialog.locator('label', { hasText: 'scribe' }).click()
  await dialog.locator('label', { hasText: 'Joe' }).click()
  await page.waitForTimeout(400)
  const picked = await dialog.locator('input[type=checkbox]:checked').count()
  check('new-channel picks', picked >= 3, `checked=${picked} (you fixed, scribe + Joe picked)`)
  await page.screenshot({ path: `${OUT}/bot-messaging-new-channel.png` })
  await page.getByTestId('bot-messaging-create').click()
  await page.getByTestId('bot-messaging-conversation').getByText('release-notes').first().waitFor()
  check('new channel opens', true, '#release-notes open')
  await page.close()
}

// A name already in use, then a send the server refuses.
{
  const page = await newPage({ panelW: 420 })
  await panelToSessions(page)
  await page.getByTestId('crewmate-switcher').click()
  await page.getByTestId('bot-messaging-switcher-channels').getByTestId('bot-messaging-new-channel').click()
  const dialog = page.getByTestId('bot-messaging-new-dialog')
  await dialog.waitFor()
  await dialog.getByRole('textbox').fill('launch')
  await page.getByTestId('bot-messaging-create').click()
  const nameError = page.getByTestId('bot-messaging-create-error')
  await nameError.waitFor()
  check('new-channel name taken', /./.test((await nameError.textContent()) || ''), `"${(await nameError.textContent() || '').trim()}"`)
  await page.screenshot({ path: `${OUT}/bot-messaging-new-channel-name-taken.png` })
  await page.keyboard.press('Escape')
  await page.waitForTimeout(300)
  if (await dialog.count()) await page.getByRole('button', { name: /cancel/i }).click()
  await page.getByTestId('crewmate-switcher').click()
  await page.locator('[data-testid=bot-messaging-switcher-channels] [data-channel=launch]').click()
  await page.getByTestId('bot-messaging-conversation').waitFor()
  // Registered last, so it answers before the fixture: the server refuses the post.
  await page.route(u => /\/v1\/crew\/bot-messaging\/conversations\/[^/]+\/messages$/.test(new URL(u).pathname), async route => {
    if (route.request().method() !== 'POST') return route.fallback()
    return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: { code: 'internal_error' } }) })
  })
  const input = page.getByTestId('bot-messaging-input')
  await input.click()
  await input.pressSequentially('Ship it at noon?')
  await input.press('Enter')
  const sendError = page.getByTestId('bot-messaging-send-error')
  await sendError.waitFor()
  const kept = await input.evaluate(el => el.value ?? el.textContent)
  check('send failed, draft kept', /Not sent/.test((await sendError.textContent()) || '') && /Ship it at noon\?/.test(kept || ''), `"${(await sendError.textContent() || '').trim()}" box="${kept}"`)
  await page.screenshot({ path: `${OUT}/bot-messaging-send-failed.png` })
  // The hover bar's one labelled picker, open over the last message.
  const last = page.getByTestId('bot-messaging-message').last()
  await last.hover()
  await last.getByTestId('bot-messaging-message-actions').getByRole('button', { name: 'React' }).click()
  const picker = page.getByRole('menu')
  await picker.waitFor()
  const named = await picker.getByRole('menuitem').allTextContents()
  check('reaction picker', named.length === 3 && named.every(n => /React with/.test(n)), named.join(' | '))
  await picker.getByRole('menuitem').first().waitFor({ state: 'visible' })
  await page.waitForTimeout(400) // the menu's open animation
  await page.screenshot({ path: `${OUT}/bot-messaging-reaction-picker.png` })
  await page.keyboard.press('Escape')
  await page.close()
}

// Settings > Feature previews: Bot messaging is one switch, with MCP events off.
for (const on of [false, true]) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 })
  await page.route(u => /^\/(api|v1)\//.test(new URL(u).pathname), async route => {
    const path = new URL(route.request().url()).pathname
    if (/config/.test(path)) return json(route, { dashboard: { feature_previews: on ? { bot_messaging: true } : {} } })
    if (path === '/api/status') return json(route, { slack_v2_configured: false, mcp_events_at_start: false, bot_messaging_at_start: false })
    if (path === '/api/auth/me') return json(route, { owner_ok: true })
    return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' })
  })
  await page.goto(`${BASE}/capture/feature-previews-bot-messaging.html?theme=dark`)
  const bm = page.getByRole('switch', { name: 'Bot messaging' })
  await bm.waitFor()
  if (on) await bm.click()
  await page.waitForTimeout(500)
  const checked = await bm.getAttribute('aria-checked')
  const disabled = await bm.getAttribute('aria-disabled')
  const events = await page.getByRole('switch', { name: 'MCP events' }).getAttribute('aria-checked')
  check(`preview ${on ? 'on' : 'off'}`, checked === String(on) && disabled !== 'true' && events === 'false', `bot messaging=${checked} disabled=${disabled} mcp events=${events}`)
  await bm.scrollIntoViewIfNeeded()
  await page.screenshot({ path: `${OUT}/bot-messaging-preview-${on ? 'on' : 'off'}.png` })
  await page.close()
}

await browser.close()
if (failed) { console.error('FAILED'); process.exit(1) }
