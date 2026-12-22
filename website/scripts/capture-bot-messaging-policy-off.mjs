/**
 * Screenshots for bot messaging under a channels policy that keeps it off, on the
 * real Bot page (website/capture/members-page.html, gateway-free like
 * capture-bot-messaging-mock.mjs), with the roster at its narrowest (200 px).
 * Each frame asserts its state before writing; light and dark:
 *   policy-roster-<theme>         every bot messaging route refused by the policy:
 *                                 the Channels notice in the pinned roster
 *   policy-new-click-<theme>      the same, after a click on the Channels +
 *   new-channel-empty-<theme>     New channel with no Bots and no other people
 *   new-channel-failed-<theme>    New channel whose Bot list failed to load
 *   new-channel-loaded-<theme>    New channel with Bots and people to pick
 *   new-channel-loading-<theme>   New channel while the people list is still out
 *   new-channel-policy-dialog-<theme>  New channel opened before the channel list's
 *                                 policy refusal arrived: the notice, Create off
 * It also samples the policy notice every 100 ms for 6 s and prints whether it
 * ever left the screen (a flicker), and how many channel list reads went out.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6831 --strictPort   # in another shell
 *   node scripts/capture-bot-messaging-policy-off.mjs http://127.0.0.1:6831 ../temp-screenshots/bot-messaging-policy after
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { MEMBERS } from './lib/members-fixtures.mjs'
import { botMessagingFixture } from './lib/bot-messaging-fixtures.mjs'

const BASE = process.argv[2] || 'http://127.0.0.1:6831'
const OUT = process.argv[3] || '../temp-screenshots/bot-messaging-policy'
const PREFIX = process.argv[4] || 'after'
mkdirSync(OUT, { recursive: true })

/** The gateway's words (channel_host.bot_messaging.POLICY_REFUSED), in the Crew API error shape. */
const POLICY = 'bot messaging is turned off by the channels policy'
const refusal = message => ({
  status: 503,
  contentType: 'application/json',
  body: JSON.stringify({ error: { type: 'server_error', code: 'instance_unavailable', message, param: null, request_id: 'req_capture' } }),
})

const browser = await chromium.launch()
let failed = false
function check(name, ok, detail) {
  console.log(`${name}: ${ok ? 'OK' : 'MISMATCH'} ${detail}`)
  if (!ok) failed = true
}

const json = (route, body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

/** The Bot page with the roster pinned at 200 px. *scene* picks what the bot
 *  messaging routes answer: `policy` refuses them all, `failed` refuses the Bot
 *  list as a start still under way, `empty` has no Bots, `loaded` is the seeded fixture. */
async function newPage(theme, scene, counter) {
  const page = await browser.newPage({ viewport: { width: 1680, height: 900 }, deviceScaleFactor: 2 })
  await page.addInitScript(() => {
    localStorage.setItem('mc-preview-bot-messaging', '1')
    localStorage.setItem('mc-members-roster-width', '200')
  })
  const botMessaging = botMessagingFixture()
  await page.route(u => /^\/(api|v1)\//.test(new URL(u).pathname), async route => {
    const path = new URL(route.request().url()).pathname
    if (path.startsWith('/v1/crew/bot-messaging/')) {
      if (path.endsWith('/conversations')) counter.lists += 1
      if (scene === 'policy') return route.fulfill(refusal(POLICY))
      if (scene === 'failed' && path.endsWith('/users')) return route.fulfill(refusal('bot messaging is starting'))
      if (scene === 'empty' && path.endsWith('/users')) return json(route, { me: 'zezhen', users: { zezhen: { name: 'Zezhen', kind: 'person' } } })
      if (scene === 'empty' && path.endsWith('/conversations')) return json(route, [])
      // The people list never answers: its pickers stay loading.
      if ((scene === 'loading' || scene === 'policy-dialog') && path.endsWith('/users')) return new Promise(() => {})
      // The channel list is refused only after the dialog is open.
      if (scene === 'policy-dialog' && path.endsWith('/conversations')) {
        await new Promise(r => setTimeout(r, 4000))
        return route.fulfill(refusal(POLICY))
      }
    }
    if (await botMessaging(route)) return
    if (path === '/api/members' || path === '/v1/crew/owner/bots') return json(route, { members: MEMBERS, default_agent: 'kirocrew' })
    if (path === '/api/teams') return json(route, { teams: [] })
    if (path === '/api/auth/me') return json(route, { owner_ok: true })
    if (path === '/api/agents') return json(route, { agents: [], default_agent: 'kirocrew' })
    const thread = path.match(/^\/api\/members\/([^/]+)\/thread$/)
    if (thread) {
      const slug = decodeURIComponent(thread[1])
      return json(route, { slot_key: `member-${slug}`, slug, member: slug, created: false })
    }
    if (/^\/api\/members\/[^/]+\/activity$/.test(path)) return json(route, { slug: 'radar', member: 'radar', capped: false, entries: [] })
    if (/^\/api\/chat\/slots\/[^/]+$/.test(path)) return json(route, { key: 'member-radar', title: 'radar', running: false, messages: [] })
    const isList = /commands|skills|agents|sessions|files|history|models|artifacts|folders/.test(path)
    return route.fulfill({ status: 200, contentType: 'application/json', body: isList ? '[]' : '{}' })
  })
  await page.goto(`${BASE}/capture/members-page.html?theme=${theme}&route=${encodeURIComponent('/members?member=radar')}`)
  await page.waitForSelector('[data-capture-root]')
  await page.getByTestId('member-main-column').waitFor()
  // The roster starts folded at this width: the switcher opens it beside the thread.
  await page.waitForTimeout(800)
  if (!(await page.getByTestId('member-roster').isVisible())) await page.getByTestId('crewmate-switcher').click()
  await page.getByTestId('bot-messaging-roster-channels').waitFor()
  if (scene !== 'policy-dialog') await page.waitForTimeout(800)
  return page
}

async function rosterShot(page, name) {
  await page.getByTestId('member-roster').screenshot({ path: `${OUT}/${PREFIX}-${name}.png` })
}

async function openNew(page) {
  // force: an aria-disabled + is still clickable for a person; Playwright waits for it otherwise.
  await page.getByTestId('bot-messaging-roster-channels').getByTestId('bot-messaging-new-channel').click({ force: true })
  await page.waitForTimeout(500)
}

for (const theme of ['dark', 'light']) {
  // Policy refusal in the roster, and how steady it stays across polls.
  {
    const counter = { lists: 0 }
    const page = await newPage(theme, 'policy', counter)
    const notice = page.getByTestId('bot-messaging-roster-error')
    await notice.waitFor()
    const width = await page.getByTestId('member-roster').evaluate(el => el.getBoundingClientRect().width)
    check(`${theme} roster width`, Math.round(width) === 200, `${Math.round(width)} px`)
    await rosterShot(page, `policy-roster-${theme}`)
    if (theme === 'dark') {
      const before = counter.lists
      let seen = ''
      for (let i = 0; i < 60; i++) {
        await page.waitForTimeout(100)
        seen += (await notice.count()) ? '1' : '0'
      }
      console.log(`${PREFIX} flicker samples (1 shown, 0 gone): ${seen}`)
      console.log(`${PREFIX} channel list reads in those 6 s: ${counter.lists - before}`)
    }
    // A click on the Channels +: does it open a dialog that cannot work?
    await openNew(page)
    const dialogs = await page.getByTestId('bot-messaging-new-dialog').count()
    console.log(`${PREFIX} ${theme} + click opened a dialog: ${dialogs > 0}`)
    if (dialogs) await page.screenshot({ path: `${OUT}/${PREFIX}-policy-new-click-${theme}.png` })
    else await rosterShot(page, `policy-new-click-${theme}`)
    await page.close()
  }
  for (const scene of ['empty', 'failed', 'loaded', 'loading', 'policy-dialog']) {
    const page = await newPage(theme, scene, { lists: 0 })
    await openNew(page)
    const dialog = page.getByTestId('bot-messaging-new-dialog')
    await dialog.waitFor()
    await dialog.getByRole('textbox').fill('test channel')
    if (scene === 'policy-dialog') await page.getByTestId('bot-messaging-new-users-error').waitFor({ timeout: 15000 })
    await page.waitForTimeout(300)
    const text = (await dialog.textContent()) || ''
    const want = { loading: /Loading/, 'policy-dialog': /turned off by your channels policy/ }[scene] ?? /Add bots|Could not load/
    check(`${theme} ${scene} dialog`, want.test(text), JSON.stringify(text.slice(0, 160)))
    if (scene === 'policy-dialog') check(`${theme} policy Create off`, await page.getByTestId('bot-messaging-create').isDisabled(), 'Create disabled')
    await page.screenshot({ path: `${OUT}/${PREFIX}-new-channel-${scene}-${theme}.png` })
    await page.close()
  }
}

await browser.close()
if (failed) { console.error('FAILED'); process.exit(1) }
