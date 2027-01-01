/**
 * A Bot's WeCom connection and the WeCom v2 Settings row (#51563): evidence frames.
 *
 *   00-connect-row-<theme>      the Channels group before any connection: Connect WeCom
 *   01-connect-form-<theme>     the Connect WeCom dialog: Bot ID, Secret and senders;
 *                               no conversation list and no owner id (DMs only)
 *   02-running-<theme>          a connected WeCom row with its restart button
 *   03-builtin-same-bot-<theme> held back: the built-in WeCom uses this AI bot
 *   04-taken-over-<theme>       stopped: another program uses the Bot ID; its restart button
 *   13-taken-over-no-host-<theme> the same while no host applies saves: Restart Kiro Crew
 *   07-same-bot-twice-<theme>   held back: another Bot's WeCom connection uses this bot
 *   08-unreachable-<theme>      WeCom has not answered for about a minute; still trying
 *   09-preview-off-row-<theme>  held: this chat app's Feature preview is off, with a link to it
 *   10-wrong-id-error-<theme>   the dialog after a save with an ID WeCom cannot have
 *   11-bots-page-preview-off-<theme> the Channels group with the WeCom v2 preview off
 *   06-credentials-rejected-<theme> WeCom refused the Bot ID or Secret
 *   14-connecting-<theme>       WeCom has not answered this start's sign-in yet
 *   15-inbox-unreadable-<theme> an inbox it kept cannot be read; it tries again
 *   16-bot-id-changed-<theme>   not started: its Bot ID was changed outside the page
 *   12-refused-senders-<theme>  saved hearing nobody: the ids its server refused, each with Add
 *   05-settings-row-<theme>     Feature previews: the WeCom v2 row (MCP events off)
 *
 * Real BotChannelsSection and FeaturePreviewsSection against a stubbed /api
 * (Vite + Playwright).
 *
 * Usage:
 *   cd website && npx vite --host 127.0.0.1 --port 6932 --strictPort   # in another shell
 *   node scripts/capture-bot-channels-wecom.mjs http://127.0.0.1:6932 ../temp-screenshots/wecom-v2
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6932'
const OUT = process.argv[3] || '../temp-screenshots/wecom-v2'
mkdirSync(OUT, { recursive: true })

const ROW = {
  entry: 'wecom-momo', server: 'wecom-momo', channel_type: 'wecom', managed: true, valid: true,
  allow_senders: ['zhangsan'], allow_conversations: [], restart_needed: false,
  has_bot_id: true, has_secret: true, held: '', taken_over: false,
}
const read = (connections) => ({ preview: true, live: true, proves_live: true, channel_types: ['wecom'], connections })

const browser = await chromium.launch()
let failed = false
function check(name, ok) {
  console.log(`${name}: ${ok ? 'OK' : 'MISMATCH'}`)
  if (!ok) failed = true
}

async function botPage(theme, body, extra = '') {
  const page = await browser.newPage({ viewport: { width: 520, height: 900 }, deviceScaleFactor: 1 })
  await page.route(u => new URL(u).pathname.startsWith('/api/'), route => {
    const path = new URL(route.request().url()).pathname
    if (path.startsWith('/api/members/momo/channels') && route.request().method() === 'PUT') {
      // The server's refusal of a WeCom ID with a character it cannot have.
      return route.fulfill({
        status: 400, contentType: 'application/json',
        body: JSON.stringify({ error: 'invalid id', code: 'invalid_allow_senders' }),
      })
    }
    if (path.startsWith('/api/members/momo/channels')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' })
  })
  await page.goto(`${BASE}/capture/bot-channels-wecom.html?theme=${theme}${extra}`)
  return page
}

const shot = async (page, name) => {
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true })
}

for (const theme of ['dark', 'light']) {
  let page = await botPage(theme, read([]))
  await page.getByTestId('bot-channel-connect-wecom').waitFor()
  await shot(page, `00-connect-row-${theme}`)
  await page.getByTestId('bot-channel-connect-wecom').click()
  await page.getByTestId('bot-channel-dialog').waitFor()
  check(`${theme} form: Bot ID`, (await page.getByTestId('bot-channel-bot_id').count()) === 1)
  check(`${theme} form: Secret`, (await page.getByTestId('bot-channel-secret').count()) === 1)
  check(`${theme} form: no conversations`, (await page.getByTestId('bot-channel-allow_conversations').count()) === 0)
  check(`${theme} form: no owner id`, (await page.getByTestId('bot-channel-owner_id').count()) === 0)
  check(`${theme} form: says how to find the ID`, /Leave this empty, save, then message this Bot in WeCom. Your ID shows up on this WeCom row/.test(await page.getByTestId('bot-channel-dialog').textContent()))
  await page.getByTestId('bot-channel-bot_id').fill('aib-1')
  await page.getByTestId('bot-channel-secret').fill('s3cret')
  check(`${theme} form: saves with nobody listed`, await page.getByTestId('bot-channel-save').isEnabled())
  await shot(page, `01-connect-form-${theme}`)
  await page.close()

  page = await botPage(theme, read([ROW]))
  await page.getByTestId('bot-channel-wecom').waitFor()
  check(`${theme} running: restart button`, (await page.getByTestId('bot-channel-restart-wecom').count()) === 1)
  await shot(page, `02-running-${theme}`)
  await page.close()

  page = await botPage(theme, read([{ ...ROW, held: 'builtin_same_bot' }]))
  const held = page.getByTestId('bot-channel-wecom')
  await held.waitFor()
  check(`${theme} held: names the built-in WeCom`, /WeCom in Settings > Messaging Channels already uses this Bot ID/.test(await held.textContent()))
  check(`${theme} held: offers the restart`, (await page.getByTestId('bot-channels-restart').count()) === 1)
  await shot(page, `03-builtin-same-bot-${theme}`)
  await page.close()

  page = await botPage(theme, read([{ ...ROW, held: 'same_bot_twice', held_by: 'Kiki' }]))
  const twice = page.getByTestId('bot-channel-wecom')
  await twice.waitFor()
  check(`${theme} same bot twice: names the other Bot`, /Kiki already uses this Bot ID/.test(await twice.textContent()))
  await shot(page, `07-same-bot-twice-${theme}`)
  await page.close()

  // Held at start for its preview, which is still off now; Slack v2 keeps the group.
  page = await botPage(theme, read([{ ...ROW, held: 'preview_off' }]), '&wecom=off&slack=on')
  const off = page.getByTestId('bot-channel-wecom')
  await off.waitFor()
  check(`${theme} preview off: names Feature Previews`, /in Feature Previews\./.test(await off.textContent()))
  check(`${theme} preview off: links to it`, (await page.getByTestId('bot-channel-wecom-preview-link').count()) === 1)
  await shot(page, `09-preview-off-row-${theme}`)
  await page.close()

  page = await botPage(theme, read([]))
  await page.getByTestId('bot-channel-connect-wecom').click()
  await page.getByTestId('bot-channel-dialog').waitFor()
  await page.getByTestId('bot-channel-bot_id').fill('aib-1')
  await page.getByTestId('bot-channel-secret').fill('s3cret')
  await page.getByTestId('bot-channel-allow_senders').fill('zhang san!')
  await page.getByTestId('bot-channel-save').click()
  const error = page.getByTestId('bot-channel-save-error')
  await error.waitFor()
  check(`${theme} wrong id: names the characters`, /letters, digits/.test(await error.textContent()))
  await shot(page, `10-wrong-id-error-${theme}`)
  await page.close()

  page = await botPage(theme, read([]), '&wecom=off')
  await page.getByTestId('bot-channels-preview-off').waitFor()
  await shot(page, `11-bots-page-preview-off-${theme}`)
  await page.close()

  page = await botPage(theme, read([{ ...ROW, taken_over: true }]))
  const taken = page.getByTestId('bot-channel-wecom')
  await taken.waitFor()
  check(`${theme} taken over: says so`, /another program is using this Bot ID/.test(await taken.textContent()))
  check(`${theme} taken over: offers its restart`, (await page.getByTestId('bot-channel-restart-wecom').count()) === 1)
  await shot(page, `04-taken-over-${theme}`)
  await page.close()

  // No host applies saves (over the Slack relay, say): the restart is Kiro Crew's own.
  page = await botPage(theme, { ...read([{ ...ROW, taken_over: true }]), live: false })
  await page.getByTestId('bot-channel-wecom').waitFor()
  check(`${theme} taken over, no host: offers the restart`, (await page.getByTestId('bot-channels-restart').count()) === 1)
  await shot(page, `13-taken-over-no-host-${theme}`)
  await page.close()

  page = await botPage(theme, read([{ ...ROW, credentials_rejected: true }]))
  const refused = page.getByTestId('bot-channel-wecom')
  await refused.waitFor()
  check(`${theme} credentials: says so`, /refused this Bot ID or Secret\. Open it, check the Bot ID and Secret, then save\./.test(await refused.textContent()))
  await shot(page, `06-credentials-rejected-${theme}`)
  await page.close()

  page = await botPage(theme, read([{ ...ROW, allow_senders: [], refused_senders: [{ id: 'zhangsan', at: Date.now() / 1000 - 120 }, { id: 'wo7Xc2dA9f', at: Date.now() / 1000 - 3 * 3600 }] }]))
  const nobody = page.getByTestId('bot-channel-wecom')
  await nobody.waitFor()
  check(`${theme} nobody: says so`, /hears nobody yet/.test(await nobody.textContent()))
  check(`${theme} nobody: names each refused id`, (await page.getByTestId('bot-channel-wecom-refused').count()) === 2)
  check(`${theme} nobody: says when each wrote`, /ago/.test(await page.getByTestId('bot-channel-wecom-refused').first().textContent()))
  check(`${theme} nobody: offers Add`, (await page.getByTestId('bot-channel-wecom-add-zhangsan').count()) === 1)
  await shot(page, `12-refused-senders-${theme}`)
  await page.close()

  page = await botPage(theme, read([{ ...ROW, connecting: true }]))
  const connecting = page.getByTestId('bot-channel-wecom')
  await connecting.waitFor()
  check(`${theme} connecting: says so`, /Connecting to WeCom\./.test(await connecting.textContent()))
  await shot(page, `14-connecting-${theme}`)
  await page.close()

  page = await botPage(theme, read([{ ...ROW, inbox_unreadable: true }]))
  const unreadable = page.getByTestId('bot-channel-wecom')
  await unreadable.waitFor()
  check(`${theme} inbox unreadable: says so`, /saved messages can't be read/.test(await unreadable.textContent()))
  await shot(page, `15-inbox-unreadable-${theme}`)
  await page.close()

  page = await botPage(theme, read([{ ...ROW, bot_id_changed: true }]))
  const changed = page.getByTestId('bot-channel-wecom')
  await changed.waitFor()
  check(`${theme} bot id changed: says so`, /Bot ID was changed outside this page/.test(await changed.textContent()))
  check(`${theme} bot id changed: offers no restart`, (await page.getByTestId('bot-channel-restart-wecom').count()) === 0)
  await shot(page, `16-bot-id-changed-${theme}`)
  await page.close()

  page = await botPage(theme, read([{ ...ROW, unreachable: true }]))
  const away = page.getByTestId('bot-channel-wecom')
  await away.waitFor()
  check(`${theme} unreachable: says so`, /Can't reach WeCom/.test(await away.textContent()))
  await shot(page, `08-unreachable-${theme}`)
  await page.close()

  page = await browser.newPage({ viewport: { width: 900, height: 1400 }, deviceScaleFactor: 1 })
  await page.route(u => new URL(u).pathname.startsWith('/api/'), route =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }))
  await page.goto(`${BASE}/capture/feature-previews-bot-messaging.html?theme=${theme}`)
  const row = page.getByText('Give each Bot its own WeCom Bot ID and full WeCom tools')
  await row.waitFor()
  await row.scrollIntoViewIfNeeded()
  check(`${theme} settings: needs MCP events`, (await page.getByTestId('wecom-v2-needs-mcp-events').count()) === 1)
  await page.waitForTimeout(400)
  const box = await page.getByTestId('wecom-v2-needs-mcp-events').boundingBox()
  await page.screenshot({
    path: `${OUT}/05-settings-row-${theme}.png`,
    clip: { x: 0, y: Math.max(0, box.y - 160), width: 900, height: 260 },
  })
  await page.close()
}

await browser.close()
if (failed) process.exit(1)
