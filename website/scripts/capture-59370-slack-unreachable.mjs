/**
 * A Bot's Slack row while its server cannot reach Slack (#59370): evidence frames.
 *
 *   01-running-<theme>       a running Slack connection the gateway reads as fine
 *   02-unreachable-<theme>   its server has gone a minute without Slack's answer
 *
 * Real BotChannelsSection (the relay harness page, which renders it with the Slack
 * v2 previews on) against a stubbed /api (Vite + Playwright).
 *
 * Usage:
 *   cd website && npx vite --host 127.0.0.1 --port 6933 --strictPort   # in another shell
 *   node scripts/capture-59370-slack-unreachable.mjs http://127.0.0.1:6933 ../temp-screenshots/59370
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6933'
const OUT = process.argv[3] || '../temp-screenshots/59370'
mkdirSync(OUT, { recursive: true })

const ROW = {
  entry: 'slack-momo', server: 'slack-momo', channel_type: 'slack', managed: true, valid: true,
  allow_senders: ['W0177LYHHB9'], allow_conversations: [], restart_needed: false,
  has_bot_token: true, has_app_token: true, needs_tokens: false,
}
const read = (row) => ({ preview: true, live: true, channel_types: ['slack'], slack_transport: 'socket', connections: [row] })

const browser = await chromium.launch()
for (const theme of ['dark', 'light']) {
  for (const [name, row] of [['01-running', ROW], ['02-unreachable', { ...ROW, unreachable: true }]]) {
    const page = await browser.newPage({ viewport: { width: 520, height: 420 }, deviceScaleFactor: 1 })
    await page.route(u => new URL(u).pathname.startsWith('/api/'), route => {
      const body = new URL(route.request().url()).pathname.startsWith('/api/members/momo/channels') ? read(row) : {}
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
    })
    await page.goto(`${BASE}/capture/bot-channels-relay.html?theme=${theme}`)
    const shown = page.getByTestId('bot-channel-slack')
    await shown.waitFor()
    console.log(`${name}-${theme}: ${(await shown.textContent()).trim()}`)
    await page.screenshot({ path: `${OUT}/${name}-${theme}.png` })
    await page.close()
  }
}
await browser.close()
