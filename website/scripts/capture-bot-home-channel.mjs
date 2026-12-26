/**
 * Screenshots for a Bot's home channel on the real Bot page
 * (website/capture/members-page.html, gateway-free like
 * capture-bot-messaging-mock.mjs): the Bot messaging Feature Preview is on in
 * the page's storage, and `page.route` serves the Crew API routes from
 * lib/bot-messaging-fixtures.mjs. Each frame asserts its state before writing:
 *   bot-home-<theme>            radar's page, a team chat (the owner and two teammates):
 *                               today's Bot chat bubbles, each left-side run under its
 *                               author's face and name, and under the owner's newest
 *                               post radar's "hasn't replied here" line (light and dark)
 *   bot-home-solo-<theme>       fixer's page, a solo chat: exactly today's Bot chat look
 *   bot-home-wide-team / -solo  the same two (light) in a 2200px window: messages and
 *                               composer keep the Bot chat's content width, centred
 *   bot-home-teammate           Joe's (a teammate's) message under his name
 *   bot-home-working            the live status line over the composer while radar works
 *   bot-home-roster-badge       fixer's roster row badged with its home channel's unread
 *   bot-home-transcript         the header's Working transcript: radar's own chat, read only
 *   bot-home-waiting            radar waits on the reader: the home line says so
 *   bot-home-answer-cards       that line opens the read-only transcript at the cards: a
 *                               tool approval and a question, both answerable, no composer
 *   bot-home-open-failed        the home open answered 500: radar's own chat under one
 *                               plain sentence and Retry
 *   bot-home-ready              the open failed, then Retry opened it: radar's chat stays
 *                               under "radar's messages are ready." and Open
 *   bot-home-own-chat-<theme>   a Dashboard prompt clicked: radar's own chat, editable,
 *                               holding the draft, Back to messages in the header
 *   bot-home-own-chat-phone     the same at 390px: Back beside the panel opener only
 *   bot-home-wide-team-top      the 2200px team stream scrolled to its top: the first
 *                               date clears the header card
 *   bot-home-transcript-top     the Working transcript at its top, the same check
 *   bot-home-kept-draft         the read-only transcript holding an unsent draft (an
 *                               answer handed back): its footer shows the text to copy
 *   bot-home-phone              a 390px window: the stream and its composer
 *   bot-home-phone-scrolled     the same, scrolled a little: rows fade out above the
 *                               header card, none prints through it
 *   bot-home-short-wide / -phone  a two-post stream at rest, 2200px and 390px: the
 *                               first date stamp and row clear the floating header
 *   bot-home-flag-off-before    the Feature Preview off: today's Bot chat, unchanged
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6831 --strictPort   # in another shell
 *   node scripts/capture-bot-home-channel.mjs http://127.0.0.1:6831 ../temp-screenshots/bot-home
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { MEMBERS } from './lib/members-fixtures.mjs'
import { botMessagingFixture } from './lib/bot-messaging-fixtures.mjs'

const BASE = process.argv[2] || 'http://127.0.0.1:6831'
const OUT = process.argv[3] || '../temp-screenshots/bot-home'
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
let failed = false
function check(name, ok, detail) {
  console.log(`${name}: ${ok ? 'OK' : 'MISMATCH'} ${detail}`)
  if (!ok) failed = true
}

const json = (route, body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

/** radar's Bot page. *working*: its turn runs a tool (the store's tool frame). */
async function newPage({ theme = 'dark', flag = true, working = false, viewport = { width: 1600, height: 940 }, member = 'radar', waiting = false, homeFail = false, homeFailOnce = false, draft = '', homeMsgs = null } = {}) {
  const page = await browser.newPage({ viewport, deviceScaleFactor: 1 })
  // The chat's parked draft, as the pane keeps it for this tab.
  if (draft) await page.addInitScript((d) => sessionStorage.setItem('mc-pane-drafts', JSON.stringify({ 'member-radar': { text: d, files: [], pastes: [] } })), draft)
  await page.addInitScript((w) => localStorage.setItem('mc-bots-side-panel-width', String(w)), 400)
  if (flag) await page.addInitScript(() => { localStorage.setItem('mc-preview-bot-messaging', '1') })
  const botMessaging = botMessagingFixture()
  const recent = Math.floor(Date.now() / 1000) - 120
  const members = MEMBERS.map(m => (m.slug === 'radar' ? { ...m, running: working || waiting, last_active_ts: recent } : m.last_active_ts ? { ...m, last_active_ts: recent - 600 } : m))
  await page.route(u => /^\/(api|v1)\//.test(new URL(u).pathname), async route => {
    if ((homeFail || homeFailOnce) && route.request().method() === 'PUT' && /\/bots\/[^/]+\/home$/.test(new URL(route.request().url()).pathname)) {
      homeFailOnce = false
      return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: 'bot messaging host is not running' }) })
    }
    // A short home channel: these posts only.
    if (homeMsgs && route.request().method() === 'GET' && new URL(route.request().url()).pathname.endsWith(`/conversations/home-${member}/messages`)) return json(route, homeMsgs)
    if (await botMessaging(route)) return
    const path = new URL(route.request().url()).pathname
    if (path === '/api/members' || path === '/v1/crew/owner/bots') return json(route, { members, default_agent: 'kirocrew' })
    if (path === '/api/teams') return json(route, { teams: [] })
    if (path === '/api/auth/me') return json(route, { owner_ok: true })
    if (path === '/api/agents') return json(route, { agents: [], default_agent: 'kirocrew' })
    const thread = path.match(/^\/api\/members\/([^/]+)\/thread$/)
    if (thread) {
      const slug = decodeURIComponent(thread[1])
      return json(route, { slot_key: `member-${slug}`, slug, member: slug, created: false })
    }
    if (/^\/api\/members\/[^/]+\/activity$/.test(path)) return json(route, { slug: 'radar', member: 'radar', capped: false, entries: [] })
    if (/^\/api\/chat\/slots\/[^/]+$/.test(path)) {
      return json(route, { key: 'member-radar', title: 'radar', running: working || waiting, messages: waiting ? [
        { role: 'user', content: 'Great. Merged. Bump the version and push.', ts: '2026-12-16T10:40:00Z' },
        { role: 'assistant', content: 'Bumping the version. I need to push the tag.', ts: '2026-12-16T10:40:30Z' },
        { role: 'permission', content: 'Running: git push origin v0.67.0', ts: '2026-12-16T10:40:40Z', meta: {
          approval_id: 'ap-1', mid: 'mid-1', request_id: 'req-1', tool_input: '{"command":"git push origin v0.67.0"}', tool_title: 'Running: git push origin v0.67.0',
          full_command: 'git push origin v0.67.0', base_command: 'git', tool_call_id: 'tc-1', purpose: 'Push the release tag',
        } },
      ] : [
        { role: 'user', content: 'Great. Merged. Bump the version and push.', ts: '2026-12-16T10:40:00Z' },
        { role: 'tool', content: '🔧 git push origin crew/radar/bump-version', ts: '2026-12-16T10:40:20Z', meta: { kind: 'shell' } },
        { role: 'assistant', content: 'Pushed the version bump. Opening the PR now.', ts: '2026-12-16T10:41:05Z' },
      ] })
    }
    const isList = /commands|skills|agents|sessions|files|history|models|artifacts|folders/.test(path)
    return route.fulfill({ status: 200, contentType: 'application/json', body: isList ? '[]' : '{}' })
  })
  await page.goto(`${BASE}/capture/members-page.html?theme=${theme}${working ? '&busy=1' : ''}&route=${encodeURIComponent(`/members?member=${member}`)}`)
  await page.waitForSelector('[data-capture-root]')
  await page.getByTestId('member-main-column').waitFor()
  if (waiting) {
    // The slots frame says the Bot waits on an approval; the question arrives as its card.
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('capture:frame', { detail: { kind: 'question', slot: 'member-radar', text: 'Patch or minor version bump?' } })))
  } else if (working) {
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('capture:frame', { detail: { kind: 'tool-status', slot: 'member-radar', text: 'Pushing the version bump' } })))
  } else {
    // The store seeds radar's slot as running; this frame is its idle page.
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('capture:frame', { detail: { kind: 'idle', slot: 'member-radar' } })))
  }
  return page
}

/** The roster pinned beside the page, so its rows (and their badges) show. */
async function pinRoster(page) {
  // At this width the switcher chip pins the roster column straight away.
  await page.getByTestId('crewmate-switcher').click()
  await page.getByTestId('member-roster-hide').waitFor()
  await page.waitForTimeout(400)
}

async function panelToSessions(page) {
  // The Dashboard tab needs a gateway; Sessions shows the panel as it is.
  const tab = page.getByTestId('side-panel-leading-tab-crew-sessions')
  await tab.waitFor()
  await tab.click()
  await page.waitForTimeout(300)
  check('side panel on Sessions', (await tab.getAttribute('aria-selected')) === 'true', 'Sessions tab selected')
}

async function assertStream(page, name) {
  const stream = page.getByTestId('bot-home-stream')
  await stream.waitFor()
  await stream.getByText('Bump the version and push.').waitFor()
  const rows = await stream.locator('[data-msg-id]').count()
  const bot = await stream.getByTestId('crewmate-message').count()
  const authors = await stream.getByTestId('bot-home-author').count()
  const header = await page.getByTestId('member-thread-header').count()
  const chat = await page.getByTestId('member-thread-pane').getByText('Pushed the version bump').count()
  // Today's Bot chat bubbles; a team chat names each left-side run's author.
  check(`${name} stream`, rows === 9 && bot === 4 && authors >= 4 && header === 1 && chat === 0, `rows=${rows} bot bubbles=${bot} author lines=${authors} header=${header} old chat rows=${chat}`)
}

for (const theme of ['light', 'dark']) {
  const page = await newPage({ theme })
  await pinRoster(page)
  await panelToSessions(page)
  await assertStream(page, `home-${theme}`)
  // Idle: no status line; the header's switch is the one way to the transcript.
  const idleLine = await page.getByTestId('bot-home-status-line').count()
  check(`home-${theme} idle`, idleLine === 0, `status lines=${idleLine}`)
  // The newest post is the owner's and radar is idle: one quiet line under it.
  const unanswered = await page.getByTestId('bot-home-unanswered').count()
  check(`home-${theme} unanswered`, unanswered === 1, `unanswered lines=${unanswered}`)
  await page.waitForTimeout(500)
  await page.screenshot({ path: `${OUT}/bot-home-${theme}.png` })

  if (theme === 'dark') {
    // A teammate's message, under his own name and face.
    const joe = page.getByTestId('bot-home-stream').getByTestId('bot-home-teammate').filter({ hasText: 'bump the version too' })
    const who = await joe.getByTestId('bot-home-author').textContent()
    check('teammate author', /Joe/.test(who || ''), `author="${who}"`)
    await joe.hover()
    const box = await page.getByTestId('bot-messaging-messages').boundingBox()
    await page.screenshot({ path: `${OUT}/bot-home-teammate.png`, clip: { x: box.x, y: box.y, width: box.width, height: box.height } })

    const fixer = page.locator('li').filter({ hasText: 'fixer' }).getByTestId(/home-unread$/).first()
    const badge = (await fixer.textContent().catch(() => '')) || ''
    check('roster badge', badge.trim() === '2', `fixer badge="${badge.trim()}"`)
    const roster = await page.getByTestId('member-roster').first().boundingBox().catch(() => null)
    await page.screenshot({ path: `${OUT}/bot-home-roster-badge.png`, ...(roster ? { clip: { x: 0, y: 0, width: roster.x + roster.width + 8, height: 520 } } : {}) })

    await page.getByTestId('bot-home-transcript-toggle').click()
    await page.getByTestId('bot-home-transcript-bar').waitFor()
    await page.getByText('Pushed the version bump').first().waitFor()
    const composer = await page.getByTestId('member-thread-pane').locator('textarea:not([data-testid="bot-messaging-input"])').count()
    // The Bot's own chat draws no composer; the footer is the home channel's box.
    const reply = await page.getByTestId('bot-home-transcript-bar').getByTestId('bot-messaging-input').count()
    check('transcript read only', composer === 0 && reply === 1, `chat textareas=${composer} home reply box=${reply}`)
    await page.waitForTimeout(400)
    await page.screenshot({ path: `${OUT}/bot-home-transcript.png` })
    // The header's switch is the one way back.
    await page.getByTestId('bot-home-transcript-toggle').click()
    await page.getByTestId('bot-home-stream').waitFor()
    check('transcript back', true, 'home stream again')
  }
  await page.close()
}

// A wide window: the Bot chat's content width holds, messages and composer alike.
for (const member of ['radar', 'fixer']) {
  const page = await newPage({ theme: 'light', member, viewport: { width: 2200, height: 1000 } })
  await pinRoster(page)
  await panelToSessions(page)
  const rows = page.getByTestId('bot-home-rows')
  await rows.waitFor()
  await page.waitForTimeout(400)
  const pane = await page.getByTestId('bot-messaging-messages').boundingBox()
  const box = await rows.boundingBox()
  const composer = await page.getByTestId('bot-home-composer-column').boundingBox()
  const capped = !!pane && !!box && !!composer && box.width < pane.width - 200 && Math.abs(composer.width - box.width) < 80
    && Math.abs((box.x + box.width / 2) - (pane.x + pane.width / 2)) < 20
  check(`wide-${member}`, capped, `pane=${pane?.width} rows=${box?.width} composer=${composer?.width}`)
  await page.screenshot({ path: `${OUT}/bot-home-wide-${member === 'radar' ? 'team' : 'solo'}.png` })
  await page.close()
}

// radar waits on the reader: the home line says so, and opens the read-only
// transcript at the approval and question cards, both answerable.
{
  const page = await newPage({ waiting: true })
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('capture:frame', { detail: { kind: 'waiting', slot: 'member-radar' } })))
  await pinRoster(page)
  await panelToSessions(page)
  const needs = page.getByTestId('bot-home-needs-you')
  await needs.waitFor()
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/bot-home-waiting.png` })
  await needs.click()
  await page.getByTestId('bot-home-transcript-bar').waitFor()
  await page.getByText('Patch or minor version bump?').waitFor()
  await page.getByTestId('approval-title').waitFor()
  const composer = await page.getByTestId('member-thread-pane').locator('textarea:not([data-testid="bot-messaging-input"])').count()
  const allow = await page.getByRole('button', { name: 'Allow once' }).isEnabled()
  const patch = await page.getByRole('button', { name: /Patch/ }).first().isEnabled()
  const focused = await page.evaluate(() => !!document.activeElement?.closest('[data-answer-cards]'))
  check('answer cards', composer === 0 && allow && patch && focused, `textareas=${composer} allow=${allow} question=${patch} focus in cards=${focused}`)
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/bot-home-answer-cards.png` })
  await page.close()
}

// fixer: one person in its home, so it reads exactly as today's Bot chat.
for (const theme of ['light', 'dark']) {
  const page = await newPage({ theme, member: 'fixer' })
  await pinRoster(page)
  await panelToSessions(page)
  const stream = page.getByTestId('bot-home-stream')
  await stream.getByText('Thanks, reviewing now.').waitFor()
  const bubbles = await stream.getByTestId('crewmate-message').count()
  const authors = await stream.getByTestId('bot-home-author').count()
  const mine = await stream.locator('[data-role="user"]').count()
  check(`solo-${theme}`, bubbles === 3 && authors === 0 && mine === 2, `bot bubbles=${bubbles} author lines=${authors} own bubbles=${mine}`)
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/bot-home-solo-${theme}.png` })
  await page.close()
}

// radar works: the identity pill's own reading, as one line over the composer.
{
  const page = await newPage({ working: true })
  await pinRoster(page)
  await panelToSessions(page)
  await assertStream(page, 'working')
  const line = page.getByTestId('bot-home-status-line')
  await line.waitFor()
  const text = (await line.textContent()) || ''
  check('status line', /Pushing the version bump/.test(text) && !/Working transcript/.test(text), `"${text.trim()}"`)
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/bot-home-working.png` })
  await page.close()
}

// The home open failed (not a 404): radar's own chat under one plain sentence and Retry.
{
  const page = await newPage({ homeFail: true })
  await pinRoster(page)
  await panelToSessions(page)
  await page.getByTestId('bot-home-open-failed').waitFor()
  await page.getByTestId('member-thread-pane').getByText('Pushed the version bump').first().waitFor()
  const retry = await page.getByTestId('bot-home-open-retry').count()
  const stream = await page.getByTestId('bot-home-stream').count()
  const said = ((await page.getByTestId('bot-home-open-failed').textContent()) || '').replace('Retry', '').trim()
  check('open failed', retry === 1 && stream === 0 && said.startsWith("Couldn't open radar's messages. Showing its working transcript instead."), `retry=${retry} home stream=${stream} notice="${said}"`)
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/bot-home-open-failed.png` })
  await page.close()
}

// The transcript holds an unsent draft (an answer handed back): the footer shows it.
{
  const page = await newPage({ draft: 'Patch bump, then push the tag.' })
  await pinRoster(page)
  await panelToSessions(page)
  await page.getByTestId('bot-home-transcript-toggle').click()
  await page.getByTestId('bot-home-transcript-bar').waitFor()
  const kept = page.getByTestId('chat-pane-read-only-kept-answer')
  await kept.waitFor()
  const text = (await kept.textContent()) || ''
  const composer = await page.getByTestId('member-thread-pane').locator('textarea:not([data-testid="bot-messaging-input"])').count()
  check('kept draft', /Patch bump, then push the tag\./.test(text) && composer === 0, `"${text.trim()}" textareas=${composer}`)
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/bot-home-kept-draft.png` })
  await page.close()
}

// The open failed, then Retry opened the channel: the chat stays, one line says
// the channel is ready, and only Open swaps it.
{
  const page = await newPage({ homeFailOnce: true })
  await panelToSessions(page)
  await page.getByTestId('bot-home-open-retry').click()
  await page.getByTestId('bot-home-ready').waitFor()
  const stream = await page.getByTestId('bot-home-stream').count()
  const said = ((await page.getByTestId('bot-home-ready').textContent()) || '').replace('Open', '').trim()
  check('ready line', stream === 0 && said === "radar's messages are ready.", `home stream=${stream} line="${said}"`)
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/bot-home-ready.png` })
  await page.getByTestId('bot-home-ready-open').click()
  await page.getByTestId('bot-home-stream').waitFor()
  check('ready open', true, 'Open shows the home stream')
  await page.close()
}

// A Dashboard prompt clicked on radar's page: the page shows radar's own chat,
// editable, with the draft in its composer and the way back to messages.
for (const [theme, viewport, tag] of [['light', undefined, 'light'], ['dark', undefined, 'dark'], ['dark', { width: 390, height: 844 }, 'phone']]) {
  const page = await newPage({ theme, ...(viewport ? { viewport } : {}) })
  await page.getByTestId('bot-home-stream').getByText('Bump the version and push.').waitFor()
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('capture:frame', { detail: { kind: 'dashboard-prompt', slot: 'member-radar', text: 'Summarize this week\'s open PRs' } })))
  await page.getByTestId('bot-home-own-chat-back').waitFor()
  const stream = await page.getByTestId('bot-home-stream').count()
  const box = page.getByTestId('member-thread-pane').locator('textarea').first()
  await box.waitFor()
  const draft = await box.inputValue()
  // Two controls at most in the header's right-hand group (max-two-buttons-per-row).
  const controls = await page.getByTestId('member-thread-header-trail').locator('button:visible').count()
  check(`own chat ${tag}`, stream === 0 && draft.includes('Summarize this week') && controls <= 2, `home stream=${stream} header controls=${controls} draft="${draft}"`)
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/bot-home-own-chat-${tag}.png` })
  await page.getByTestId('bot-home-own-chat-back').click()
  await page.getByTestId('bot-home-stream').waitFor()
  check(`own chat back ${tag}`, true, 'home stream again')
  await page.close()
}

// The frames a review read as clipped, at rest: the long team stream at
// 2200px, light, scrolled to its top, and the Working transcript at its top.
{
  const page = await newPage({ theme: 'light', viewport: { width: 2200, height: 1000 } })
  await page.getByTestId('bot-home-stream').getByText('Bump the version and push.').waitFor()
  await page.getByTestId('bot-messaging-messages').evaluate(el => { el.scrollTop = 0 })
  await page.waitForTimeout(300)
  const card = await page.getByTestId('member-identity-pill').first().boundingBox()
  const first = await page.getByTestId('bot-home-rows').locator(':scope > *').first().boundingBox()
  const bottom = card ? Math.round(card.y + card.height) : 0
  check('long stream top', !!first && first.y >= bottom, `card bottom=${bottom} first row top=${first && Math.round(first.y)}`)
  await page.screenshot({ path: `${OUT}/bot-home-wide-team-top.png` })
  await page.getByTestId('bot-home-transcript-toggle').click()
  await page.getByTestId('bot-home-transcript-bar').waitFor()
  await page.getByText('Pushed the version bump').first().waitFor()
  const scroller = page.getByTestId('member-thread-pane').locator('[data-testid="message-list-scroller"], [data-virtuoso-scroller]').first()
  if (await scroller.count()) await scroller.evaluate(el => { el.scrollTop = 0 })
  await page.waitForTimeout(300)
  const date = await page.getByTestId('member-thread-pane').getByText(/Dec 16/).first().boundingBox()
  check('transcript top', !!date && date.y >= bottom, `card bottom=${bottom} first date top=${date && Math.round(date.y)}`)
  await page.screenshot({ path: `${OUT}/bot-home-transcript-top.png` })
  await page.close()
}

// A phone: the stream and its composer fill the pane.
{
  const page = await newPage({ viewport: { width: 390, height: 844 } })
  await page.getByTestId('bot-home-stream').getByText('Bump the version and push.').waitFor()
  await page.getByTestId('bot-messaging-messages').evaluate(el => { el.scrollTop = el.scrollHeight })
  const stream = await page.getByTestId('bot-home-stream').boundingBox()
  check('phone', !!stream && stream.width >= 380, `stream ${stream?.width}px`)
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/bot-home-phone.png` })
  await page.close()
}

// The fade under the floating header reaches below its card, narrow and wide,
// light and dark, at the top, scrolled a little and scrolled far.
for (const [name, viewport, theme] of [['phone-dark', { width: 390, height: 844 }, 'dark'], ['phone-light', { width: 390, height: 844 }, 'light'], ['wide-dark', { width: 2200, height: 1000 }, 'dark'], ['wide-light', { width: 2200, height: 1000 }, 'light']]) {
  const page = await newPage({ viewport, theme })
  await page.getByTestId('bot-home-stream').getByText('Bump the version and push.').waitFor()
  const pane = page.getByTestId('bot-messaging-messages')
  const card = await page.getByTestId('member-identity-pill').first().boundingBox()
  const fade = await page.getByTestId('bot-home-top-fade').boundingBox()
  const cardBottom = card ? card.y + card.height : 0
  check(`fade ${name}`, !!fade && fade.y + fade.height > cardBottom, `card bottom=${Math.round(cardBottom)} fade bottom=${fade && Math.round(fade.y + fade.height)}`)
  for (const [where, to] of [['top', 0], ['a little', 'little'], ['far', 'far']]) {
    await pane.evaluate((el, t) => { el.scrollTop = t === 'far' ? el.scrollHeight : t === 'little' ? 60 : 0 }, to)
    await page.waitForTimeout(150)
    if (to === 0) {
      const first = await page.getByTestId('bot-home-rows').locator(':scope > *').first().boundingBox()
      check(`first row ${name}`, !!first && first.y >= cardBottom, `first row top=${first && Math.round(first.y)}`)
    }
    if (name === 'phone-dark' && where === 'a little') await page.screenshot({ path: `${OUT}/bot-home-phone-scrolled.png` })
  }
  await page.close()
}

// A short stream (two posts, shorter than the window) at rest, wide and on a
// phone: the first date stamp and row sit fully below the floating header.
for (const [frame, viewport] of [['bot-home-short-wide', { width: 2200, height: 1000 }], ['bot-home-short-phone', { width: 390, height: 844 }]]) {
  const DAY = Date.UTC(2026, 11, 16)
  const page = await newPage({ theme: 'light', viewport, homeMsgs: [
    { id: 1, by: 'zezhen', ts: DAY + 10 * 3_600_000, text: 'Can you fix the flaky login test?', reacts: {} },
    { id: 2, by: 'radar', ts: DAY + 10 * 3_600_000 + 60_000, text: 'On it. I will post here when it is fixed.', reacts: {} },
  ] })
  await page.getByTestId('bot-home-stream').getByText('On it. I will post here').waitFor()
  await page.waitForTimeout(400)
  const header = await page.getByTestId('member-identity-pill').first().boundingBox()
  const first = await page.getByTestId('bot-home-rows').locator(':scope > *').first().boundingBox()
  const scroll = await page.getByTestId('bot-messaging-messages').evaluate(el => el.scrollTop)
  check(frame, !!header && !!first && first.y >= header.y + header.height && scroll === 0, `header bottom=${header && Math.round(header.y + header.height)} first row top=${first && Math.round(first.y)} scrollTop=${scroll}`)
  await page.screenshot({ path: `${OUT}/${frame}.png` })
  await page.close()
}

// Before: the Feature Preview off, today's Bot chat, no request to bot messaging.
{
  const page = await newPage({ flag: false })
  let asked = 0
  page.on('request', r => { if (r.url().includes('/v1/crew/bot-messaging/')) asked += 1 })
  await pinRoster(page)
  await panelToSessions(page)
  await page.getByTestId('member-thread-pane').getByText('Pushed the version bump').first().waitFor()
  await page.waitForTimeout(600)
  const stream = await page.getByTestId('bot-home-stream').count()
  const toggle = await page.getByTestId('bot-home-transcript-toggle').count()
  check('flag off', stream === 0 && toggle === 0 && asked === 0, `home stream=${stream} toggle=${toggle} bot messaging requests=${asked}`)
  await page.screenshot({ path: `${OUT}/bot-home-flag-off-before.png` })
  await page.close()
}

await browser.close()
if (failed) { console.error('FAILED'); process.exit(1) }
