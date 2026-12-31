/**
 * Screenshots + assertions for the "Where you left off" row: the session
 * summary's newest live intent, drawn as one row at the end of a chat the
 * person returns to, with a Dismiss link after it.
 *
 * Runs the REAL built SPA (website/dist, or the build named by the second
 * argument) with every /api/** call answered from fixtures: no gateway, no
 * token, no model. Three chats: one whose summary is current, one with no
 * summary yet, and one whose summary read fails. Per theme it opens the first
 * chat (no visit on record: the row, with its goal and progress), switches to
 * the second (no row), back to the first seconds later (no row), then returns
 * to the first as if 31 minutes had passed (the row), and comes back to it from
 * another page 31 minutes later (the row). There it presses Dismiss while the
 * browser refuses the save (the row stays, with the save error), then again
 * (the row goes), returns 31 minutes later (no row), and returns once a newer
 * summary exists (the row). Last it opens the third chat (the read-failed
 * notice) and reopens it seconds later (nothing). One more pass with session
 * summaries off opens all three (no row, no notice, no leave time kept). It
 * exits non-zero when a frame does not show that. The label only names the files.
 *
 * Usage: node scripts/capture-where-you-left-off.mjs [outDir] [distDir] [label]
 */
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { openTranscriptHarness } from './lib/transcript-harness.mjs'
import { json } from './lib/boot-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/where-you-left-off'
const DIST = process.argv[3] || undefined
const LABEL = process.argv[4] || 'after'
const PROJECT = '/home/user/workspace/shop-web'
const WITH = 'chat-login-redirect'
const WITHOUT = 'chat-onboarding-copy'
const FAILING = 'chat-release-notes'
// The row's per-chat keys, as `pages/chat/whereYouLeftOff.ts` writes them.
const LEFT_AT_KEY = `mc-left-off-at:${WITH}`
const DISMISSED_KEY_PREFIX = 'mc-left-off-dismissed:'
const AWAY_PLUS_ONE_MINUTE_MS = 31 * 60_000
mkdirSync(OUT, { recursive: true })

const now = Date.now() / 1000
const slotRow = (key, title, last, messages) => ({
  key, title, running: false, last_message: last, messages, agent: 'kirocrew', memory_mode: 'persistent',
  project: PROJECT, modified: Math.floor(now) - 3600, source_links: [], source_links_total: 0,
})
const transcripts = {
  [WITH]: [
    { role: 'user', ts: now - 7200, content: 'Signing in from /checkout sends people back to the home page. Fix the redirect.' },
    { role: 'assistant', ts: now - 7080, content: 'The sign-in handler dropped the `next` parameter when the session cookie was refreshed. I keep it now and pass it through the callback.' },
    // Enough earlier work that the transcript scrolls: the row must still land in view.
    ...Array.from({ length: 8 }, (_, i) => [
      { role: 'user', ts: now - 7000 + i * 100, content: `Check redirect case ${i + 1} as well.` },
      { role: 'assistant', ts: now - 6990 + i * 100, content: `Case ${i + 1} returns to its page.\n\n- the callback keeps the path\n- the cookie refresh keeps the query string\n- the test for it passes` },
    ]).flat(),
    { role: 'user', ts: now - 6000, content: 'Run the auth tests before you push.' },
    { role: 'assistant', ts: now - 5880, content: 'The auth tests pass: 48 passed, 0 failed. The fix is committed on `fix/login-redirect`; I have not pushed it.' },
  ],
  [WITHOUT]: [
    { role: 'user', ts: now - 3000, content: 'Give me three opening lines for the onboarding screen.' },
    { role: 'assistant', ts: now - 2950, content: '1. Welcome in. Let us set up your shop.\n2. Three steps and you are selling.\n3. Your store, ready in minutes.' },
  ],
  [FAILING]: [
    { role: 'user', ts: now - 2400, content: 'Draft the release notes for 2.4.' },
    { role: 'assistant', ts: now - 2300, content: 'The draft lists the redirect fix and the new export button, ready for your review.' },
  ],
}
const slots = [
  slotRow(WITH, 'Fix the login redirect loop', transcripts[WITH].at(-1).content, transcripts[WITH].length),
  slotRow(WITHOUT, 'Sketch the onboarding copy', transcripts[WITHOUT].at(-1).content, transcripts[WITHOUT].length),
  slotRow(FAILING, 'Draft the release notes', transcripts[FAILING].at(-1).content, transcripts[FAILING].length),
]
const detail = key => ({ key, running: false, has_more: false, total: transcripts[key].length, queue: [], project: PROJECT, messages: transcripts[key] })

const intent = (title, progress, state, range) => ({
  title, initial_intent: '', progress, next_steps: [], ranges: [range],
  status: state === 'done' ? 'completed' : 'active', verified: state === 'done' ? true : null,
  state, last_touched_turn: range[1], origin_turn: null,
})
const WRITTEN_AT = now - 5860
const summaries = {
  [WITH]: {
    enabled: true, stale: false, constraints: [], generated_at: WRITTEN_AT, user_turns: 10, last_activity: null, generate_state: 'ready',
    intents: [
      intent('Find why sign-in drops the return path', ['The cookie refresh dropped the `next` parameter.'], 'done', [1, 1]),
      intent('Fix the login redirect loop', ['Sign-in returns to the page it started from.', 'The auth tests pass; the fix is committed but not pushed.'], 'in-progress', [1, 10]),
    ],
  },
  [WITHOUT]: { enabled: true, stale: false, intents: [], constraints: [], generated_at: null, user_turns: 1, last_activity: null, generate_state: 'too_few_turns' },
}
// The row's text: the live intent touched last, its title and progress lines, then the Dismiss link.
const RECAP = 'Where you left off: Fix the login redirect loop. Sign-in returns to the page it started from. The auth tests pass; the fix is committed but not pushed.'
const ROW_TEXT = `${RECAP} Dismiss`
const FAILED_TEXT = 'Could not load where you left off.'
const SAVE_REFUSED_TEXT = 'Not saved: the browser\'s storage is full. Free some space and try again.'

const h = await openTranscriptHarness({ slot: WITH, project: PROJECT, slots, detail: detail(WITH), dist: DIST })
// The row reads `session_summary.enabled` from the shared config read, which the boot fixtures answer with `{}`.
let summariesOn = true
let summaryReads = 0
await h.page.route(/\/api\/config\/kirocrew(\?|$)/, route => json(route, { session_summary: { enabled: summariesOn } }))
const slotPath = /^\/api\/chat\/slots\/([^/]+)(\/summary)?$/
await h.page.route(/\/api\/chat\/slots\/[^/?]+(\/summary)?(\?|$)/, async route => {
  const match = slotPath.exec(new URL(route.request().url()).pathname)
  const key = match ? decodeURIComponent(match[1]) : ''
  if (!(key in transcripts)) return route.fallback()
  if (match[2]) summaryReads += 1
  if (match[2] && key === FAILING) return json(route, { error: 'internal error' }, 500)
  // With summaries off, the gateway answers the read with `enabled: false`.
  return json(route, match[2] ? { ...summaries[key], enabled: summariesOn } : detail(key))
})

// The Bots dock reads its roster from the Crew API owner route first, then from /api/members.
await h.page.route('**/v1/crew/owner/bots', route => json(route, { members: [] }))
await h.page.route(/\/api\/members(\?|$)/, route => json(route, { members: [], default_agent: 'kirocrew' }))

const page = h.page
const row = page.getByTestId('where-you-left-off')
const failedRow = page.getByTestId('where-you-left-off-failed')
const dismissLink = page.getByTestId('where-you-left-off-dismiss')
const WITH_LAST_LINE = 'The auth tests pass: 48 passed'
let failed = false

/** Whether the row shows on the chat now open: bounded, because a build without it never draws one. */
async function rowShown(lastLine) {
  await page.getByText(lastLine, { exact: false }).first().waitFor({ timeout: 20000 })
  const shown = await row.first().waitFor({ state: 'visible', timeout: 6000 }).then(() => true, () => false)
  return { shown, count: await row.count(), text: shown ? (await row.first().innerText()).replace(/\s+/g, ' ').trim() : '' }
}

/** The row sits at the end of a transcript long enough to scroll, above the composer: the reader lands on it. */
async function inView(name) {
  const box = await row.first().boundingBox()
  const dock = await page.locator('textarea').first().boundingBox()
  const onScreen = !!box && !!dock && box.y >= 0 && box.y + box.height <= dock.y
  console.log(onScreen ? 'PASS' : 'FAIL', LABEL, `${name} row-above-composer`, JSON.stringify({ row: box, composer: dock }))
  failed ||= !onScreen
}

function check(name, got, expectRow) {
  const ok = expectRow ? got.shown && got.count === 1 && got.text === ROW_TEXT : !got.shown && got.count === 0
  console.log(ok ? 'PASS' : 'FAIL', LABEL, name, JSON.stringify(got))
  failed ||= !ok
}

async function open(key) {
  await page.locator(`[data-session-row$="${key}"]`).first().click()
}

/** From another chat, move the first chat's recorded leave back past the away time. */
async function awayFromWith() {
  await page.evaluate(([key, ms]) => localStorage.setItem(key, String(Date.now() - ms)), [LEFT_AT_KEY, AWAY_PLUS_ONE_MINUTE_MS])
}

/** Navigate in the app, the way its own links do, so the chat page unmounts and mounts again. */
async function goInApp(url) {
  await page.evaluate(u => {
    window.history.pushState({}, '', u)
    window.dispatchEvent(new PopStateEvent('popstate'))
  }, url)
}

async function shot(name) {
  // Off the sidebar row the last click left it on, so no hover toolbar shows in the frame.
  await page.mouse.move(1000, 560)
  await page.screenshot({ path: join(OUT, `${LABEL}-${name}.png`) })
}

for (const theme of ['dark', 'light']) {
  summaries[WITH].generated_at = WRITTEN_AT
  // A cold load clears storage: this browser has no visit of any chat on record.
  await h.load(theme, { selector: 'textarea', settle: 0 })
  const opened = await rowShown(WITH_LAST_LINE)
  check(`${theme} first-open`, opened, true)
  if (opened.shown) {
    await inView(`${theme} first-open`)
    await row.first().screenshot({ path: join(OUT, `${LABEL}-${theme}-row.png`) })
  }
  await shot(`${theme}-with-summary`)

  await open(WITHOUT)
  check(`${theme} open-without-summary`, await rowShown('Your store, ready in minutes.'), false)
  await shot(`${theme}-without-summary`)

  await open(WITH)
  check(`${theme} quick-reopen`, await rowShown(WITH_LAST_LINE), false)
  await shot(`${theme}-quick-reopen`)

  await open(WITHOUT)
  await rowShown('Your store, ready in minutes.')
  await awayFromWith()
  await open(WITH)
  const away = await rowShown(WITH_LAST_LINE)
  check(`${theme} return-after-31-minutes`, away, true)
  if (away.shown) await inView(`${theme} return-after-31-minutes`)

  // Back from another page 31 minutes later: the chat page reloads the open chat in place as it mounts.
  await goInApp('/notifications')
  await page.locator('textarea[data-composer-input]').first().waitFor({ state: 'detached', timeout: 20000 })
  await awayFromWith()
  await goInApp('/chat')
  check(`${theme} return-from-another-page`, await rowShown(WITH_LAST_LINE), true)

  const canDismiss = (await dismissLink.count()) === 1
  // The browser refuses the dismissal's save: the row stays and says so.
  await page.evaluate(prefix => {
    const realSet = Storage.prototype.setItem
    window.__whereLeftOffRealSet = realSet
    Storage.prototype.setItem = function (key, value) {
      if (String(key).startsWith(prefix)) throw new DOMException('full', 'QuotaExceededError')
      return realSet.call(this, key, value)
    }
  }, DISMISSED_KEY_PREFIX)
  if (canDismiss) await dismissLink.click()
  const refusedShown = await page.getByText(SAVE_REFUSED_TEXT).first().waitFor({ timeout: 6000 }).then(() => true, () => false)
  const refused = { dismissLink: canDismiss, refusedShown, ...(await rowShown(WITH_LAST_LINE)) }
  const refusedOk = canDismiss && refusedShown && refused.count === 1 && refused.text.startsWith(ROW_TEXT)
  console.log(refusedOk ? 'PASS' : 'FAIL', LABEL, `${theme} dismiss-save-refused`, JSON.stringify(refused))
  failed ||= !refusedOk
  if (refusedOk) await row.first().screenshot({ path: join(OUT, `${LABEL}-${theme}-dismiss-refused-row.png`) })
  await shot(`${theme}-dismiss-refused`)
  await page.evaluate(() => { Storage.prototype.setItem = window.__whereLeftOffRealSet })

  if (canDismiss) await dismissLink.click()
  const afterDismiss = { dismissLink: canDismiss, ...(await rowShown(WITH_LAST_LINE)) }
  const dismissedOk = canDismiss && !afterDismiss.shown && afterDismiss.count === 0
  console.log(dismissedOk ? 'PASS' : 'FAIL', LABEL, `${theme} dismissed`, JSON.stringify(afterDismiss))
  failed ||= !dismissedOk
  await shot(`${theme}-dismissed`)

  await open(WITHOUT)
  await rowShown('Your store, ready in minutes.')
  await awayFromWith()
  await open(WITH)
  check(`${theme} return-after-dismiss`, await rowShown(WITH_LAST_LINE), false)

  // A newer summary: written after the chat last left the screen and before the reopen, so a reopen at once shows it.
  await open(WITHOUT)
  await rowShown('Your store, ready in minutes.')
  summaries[WITH].generated_at = Date.now() / 1000
  await open(WITH)
  check(`${theme} newer-summary`, await rowShown(WITH_LAST_LINE), true)

  // The third chat was never on screen in this browser, so this open is a return: its failed read shows the notice.
  await open(FAILING)
  const readFailed = await rowShown('ready for your review')
  const notice = await failedRow.first().waitFor({ state: 'visible', timeout: 6000 }).then(() => true, () => false)
  const noticeText = notice ? (await failedRow.first().innerText()).replace(/\s+/g, ' ').trim() : ''
  const failedOk = !readFailed.shown && readFailed.count === 0 && notice && noticeText.startsWith(FAILED_TEXT) && (await failedRow.count()) === 1
  console.log(failedOk ? 'PASS' : 'FAIL', LABEL, `${theme} read-failed-on-return`, JSON.stringify({ ...readFailed, notice, noticeText }))
  failed ||= !failedOk
  await shot(`${theme}-read-failed`)

  // Reopened seconds later, the same failed read draws nothing.
  await open(WITHOUT)
  await rowShown('Your store, ready in minutes.')
  await open(FAILING)
  const quickFailed = await rowShown('ready for your review')
  const quickNotices = await page.getByText(FAILED_TEXT).count()
  const quickOk = !quickFailed.shown && quickFailed.count === 0 && quickNotices === 0
  console.log(quickOk ? 'PASS' : 'FAIL', LABEL, `${theme} read-failed-quick-reopen`, JSON.stringify({ ...quickFailed, notices: quickNotices }))
  failed ||= !quickOk
}

// Summaries off: no summary read, no row, no failed notice on a first open, and no leave time kept.
summariesOn = false
summaries[WITH].generated_at = WRITTEN_AT
await h.load('dark', { selector: 'textarea', settle: 0 })
summaryReads = 0
const offOpen = await rowShown(WITH_LAST_LINE)
await open(WITHOUT)
await rowShown('Your store, ready in minutes.')
await open(FAILING)
const offFailed = await rowShown('ready for your review')
const offNotices = await page.getByText(FAILED_TEXT).count()
await open(WITHOUT)
await rowShown('Your store, ready in minutes.')
const offKeys = await page.evaluate(() => Object.keys(localStorage).filter(k => k.startsWith('mc-left-off-')))
// No other reader of the summary is open in this scene, so every read counted here is the row's.
const offOk = !offOpen.shown && offOpen.count === 0 && !offFailed.shown && offNotices === 0 && offKeys.length === 0 && summaryReads === 0
console.log(offOk ? 'PASS' : 'FAIL', LABEL, 'summaries-off', JSON.stringify({ open: offOpen, failedRead: offFailed, notices: offNotices, keys: offKeys, summaryReads }))
failed ||= !offOk
await h.close()
process.exit(failed ? 1 : 0)
