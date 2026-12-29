/**
 * A Bot's Slack connection over the Kiro relay (#56347): evidence frames.
 *
 *   01-relay-empty-<theme>      relay create dialog: no token fields, no create-app
 *                               link, the relay channel hint, Save off
 *   02-relay-filled-<theme>     the same with a channel id typed: Save on
 *   03-relay-dm-only-<theme>    only a DM id typed: Save stays off
 *   04-relay-refused-<theme>    the gateway's relay_needs_channel refusal line
 *   05-socket-row-<theme>       a token-less entry on Socket Mode: "needs tokens",
 *                               no Restart button
 *   06-socket-edit-<theme>      its edit dialog asks for both tokens
 *
 * Real BotChannelsSection against a stubbed /api (Vite + Playwright).
 *
 * Usage:
 *   cd website && npx vite --host 127.0.0.1 --port 6931 --strictPort   # in another shell
 *   node scripts/capture-bot-channels-relay.mjs http://127.0.0.1:6931 ../temp-screenshots/bot-channels-relay
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6931'
const OUT = process.argv[3] || '../temp-screenshots/bot-channels-relay'
mkdirSync(OUT, { recursive: true })

const OWNER = 'W0177LYHHB9'
const EMPTY = { preview: true, channel_types: ['slack'], connections: [], slack_transport: 'relay' }
const BARE = {
  preview: true, channel_types: ['slack'], slack_transport: 'socket',
  connections: [{
    server: 'slack-momo', channel_type: 'slack', managed: true, valid: true,
    allow_senders: [OWNER], allow_conversations: ['C0MOMO'], restart_needed: true,
    has_bot_token: false, has_app_token: false, needs_tokens: true,
  }],
}

const browser = await chromium.launch()
let failed = false
function check(name, ok, detail = '') {
  console.log(`${name}: ${ok ? 'OK' : 'MISMATCH'} ${detail}`)
  if (!ok) failed = true
}

async function newPage(theme, read, refuse = false) {
  const page = await browser.newPage({ viewport: { width: 1000, height: 900 }, deviceScaleFactor: 1 })
  await page.route(u => new URL(u).pathname.startsWith('/api/'), route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/members/momo/channels/slack' && refuse) {
      return route.fulfill({
        status: 409, contentType: 'application/json',
        body: JSON.stringify({ code: 'relay_needs_channel', error: 'over the relay a Bot needs at least one channel id' }),
      })
    }
    if (path.startsWith('/api/members/momo/channels')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(read) })
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' })
  })
  await page.goto(`${BASE}/capture/bot-channels-relay.html?theme=${theme}`)
  return page
}

// Let the dialog's open animation settle before each frame.
const shot = async (page, name) => {
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/${name}.png` })
}

for (const theme of ['dark', 'light']) {
  // Relay create dialog.
  let page = await newPage(theme, EMPTY)
  await page.getByTestId('bot-channel-connect-slack').click()
  const dialog = page.getByTestId('bot-channel-dialog')
  await dialog.waitFor()
  const save = page.getByTestId('bot-channel-save')
  check(`${theme} relay: no token field`, (await page.getByTestId('bot-channel-bot_token').count()) === 0)
  check(`${theme} relay: no create-app link`, (await page.getByTestId('bot-channel-create-app').count()) === 0)
  check(`${theme} relay: Save off empty`, await save.isDisabled())
  await shot(page, `01-relay-empty-${theme}`)
  await page.getByTestId('bot-channel-allow_senders').fill(OWNER)
  await page.getByTestId('bot-channel-allow_conversations').fill('D0DM')
  check(`${theme} relay: Save off DM only`, await save.isDisabled())
  await shot(page, `03-relay-dm-only-${theme}`)
  await page.getByTestId('bot-channel-allow_conversations').fill('C0MOMO')
  check(`${theme} relay: Save on with a channel`, await save.isEnabled())
  await shot(page, `02-relay-filled-${theme}`)
  await page.close()

  // The gateway's refusal, e.g. a kept list that holds only a DM.
  page = await newPage(theme, EMPTY, true)
  await page.getByTestId('bot-channel-connect-slack').click()
  await page.getByTestId('bot-channel-allow_senders').fill(OWNER)
  await page.getByTestId('bot-channel-allow_conversations').fill('C0MOMO')
  await page.getByTestId('bot-channel-save').click()
  await page.getByTestId('bot-channel-save-error').waitFor()
  await shot(page, `04-relay-refused-${theme}`)
  await page.close()

  // Token-less entry on Socket Mode.
  page = await newPage(theme, BARE)
  const row = page.getByTestId('bot-channel-slack')
  await row.waitFor()
  check(`${theme} socket: needs tokens`, /token/i.test(await row.textContent()))
  check(`${theme} socket: no Restart`, (await page.getByTestId('bot-channels-restart').count()) === 0)
  await shot(page, `05-socket-row-${theme}`)
  await row.click()
  await page.getByTestId('bot-channel-dialog').waitFor()
  check(`${theme} socket: asks for the bot token`, (await page.getByTestId('bot-channel-bot_token').count()) === 1)
  await shot(page, `06-socket-edit-${theme}`)
  await page.close()
}

await browser.close()
if (failed) process.exit(1)
