/**
 * Where the computer use live card's header stops, and what it covers, in each chat that
 * draws the card, on the real app with every API call answered from fixtures: a
 * crewmate's chat on the Members page, the chat page, and a split view's pane with and
 * without its pinned prompt. A running turn holds a 4:3 screenshot tall enough for the
 * height cap to bite. Each host is read twice: while the chat follows the turn's tail,
 * and, with a long reply under the card, scrolled until the card's top is past the
 * host's own header. Then a reply streams under the card, a paragraph at a time, on the
 * chat page, in a crewmate's chat, in a split pane, in a short pane (two stacked) and in
 * a 360 px card, and the frame's height is read at each. Last, the chat scrolls the card
 * away in steps, and its header, frame and footer are read at each.
 *
 * Usage: node scripts/capture-computer-use-live-card-hosts.mjs <viteBase> <outDir> [label]
 *
 * The images are `hosts-<label>-<host>-light.png` (label `after` by default), and
 * `hosts-<label>-floor-light.png`: the card scrolled back to under that long reply, and
 * `hosts-<label>-<host>-away-<n>-light.png`: that card on its way out. Under
 * `after` each reading is asserted; any other label only shoots and prints, for an
 * earlier tree.
 */
import { mkdirSync } from 'node:fs'
import { chromium } from 'playwright'

import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { MEMBERS } from './lib/members-fixtures.mjs'
import { stubSplitPanes } from './lib/split-pane-fixture.mjs'
import { json } from './lib/stub-dashboard-api.mjs'

const base = process.argv[2] || 'http://localhost:5199'
const out = process.argv[3] || '../temp-screenshots/computer-use-live-card'
const label = process.argv[4] || 'after'
mkdirSync(out, { recursive: true })

const CHAT = 'chat-notes'
const OTHER = 'chat-calendar'
const MEMBER = 'member-radar'
const at = second => new Date(Date.UTC(2026, 11, 20, 9, 0, second)).toISOString()
const said = (role, content, second) => ({ role, content, ts: at(second), meta: { mid: `m-${second}` } })
const call = (id, tool, second) => ({ role: 'tool', content: `🔧 ${tool}`, ts: at(second), meta: { mid: `m-${second}`, tool_call_id: id, tool_name: tool } })
const EARLIER = Array.from({ length: 6 }, (_, i) => [
  said('user', `What is on my calendar on day ${i + 1}?`, i * 2),
  said('assistant', 'Two meetings: a design review at 9:30 and the team sync at 11:00.\n\nBoth are in the main room.', i * 2 + 1),
]).flat()
const TURN = [
  ...EARLIER,
  said('user', 'Open TextEdit and write up the notes from this morning', 20),
  call('cu-1', 'computer_get_state', 21),
  call('cu-2', 'computer_type_text', 22),
]
/** The same turn with text under the card, long enough to scroll the card past the header. */
const LONG_TURN = [...TURN, said('assistant', Array.from({ length: 40 }, (_, i) => `Line ${i + 1} of the notes is in place.`).join('\n\n'), 23)]
const slot = (key, title, running) => ({ key, title, running, messages: 3, agent: 'kirocrew', created: at(0), last_ts: at(22), folder_id: '', model: '', mode: '' })
const panes = dir => ({ type: 'split', id: 'sp-1', dir, sizes: [0.5, 0.5], children: [{ type: 'leaf', id: 'lf-1', kind: 'session', slot: CHAT }, { type: 'leaf', id: 'lf-2', kind: 'session', slot: OTHER }] })

/** Each host: its page, the chat whose card it shows, its layout, and whether it pins prompts. */
const HOSTS = [
  { name: 'members', path: '/members?member=radar', key: MEMBER },
  { name: 'chat', path: `/chat/${CHAT}`, key: CHAT },
  { name: 'split', path: `/chat/${CHAT}`, key: CHAT, split: 'col' },
  { name: 'split-unpinned', path: `/chat/${CHAT}`, key: CHAT, split: 'col', pin: false },
]
const STACKED = { name: 'stacked', path: `/chat/${CHAT}`, key: CHAT, split: 'row' }
const NARROW = { name: 'narrow', path: `/chat/${CHAT}`, key: CHAT, width: 392 }

let failed = false
const check = (ok, what) => {
  if (ok) return
  console.log(`not held on ${label}: ${what}`)
  if (label === 'after') failed = true
}

/** Read, in px from the scroller's top edge, where the card and what floats over it sit. */
const read = (page, past) => page.evaluate(async past => {
  const frames = async n => { for (let i = 0; i < n; i += 1) await new Promise(done => requestAnimationFrame(done)) }
  const one = id => document.querySelector(`[data-testid="${id}"]`)
  const card = one('computer-use-live-card')
  const scroller = card.closest('.chat-container')
  const pane = card.closest('[data-chat-pane]') ?? document
  for (let i = 0; i < 90; i += 1) { if (!past) scroller.scrollTop = scroller.scrollHeight; await frames(1) }
  const top = scroller.getBoundingClientRect().top
  const host = () => Math.max(0, ...[...pane.querySelectorAll('[data-transcript-top-overlay],[data-testid="pinned-prompt"]'), one('member-thread-header')]
    .filter(el => el && el.getBoundingClientRect().height > 0).map(el => el.getBoundingClientRect().bottom - top))
  if (past) {
    scroller.scrollTop += card.getBoundingClientRect().top - top - host() + past
    scroller.dispatchEvent(new Event('scroll'))
    await frames(60)
  }
  const edge = (el, side) => (el ? Math.round((el.getBoundingClientRect()[side] - top) * 10) / 10 : null)
  return {
    padding: parseFloat(getComputedStyle(scroller).paddingTop),
    view: scroller.clientHeight,
    memberHeader: edge(one('member-thread-header'), 'bottom'),
    pinned: edge(pane.querySelector('[data-testid="pinned-prompt"]'), 'bottom'),
    host: Math.round(host() * 10) / 10,
    card: edge(card, 'top'),
    head: edge(one('cu-live-head'), 'top'),
    headBottom: edge(one('cu-live-head'), 'bottom'),
    frame: edge(one('cu-live-frame-box'), 'top'),
    frameHeight: one('cu-live-frame-box').offsetHeight,
  }
}, past)

/** The frame's size and what lies under the card, once the page has settled. */
const size = (page, follow) => page.evaluate(async follow => {
  const scroller = document.querySelector('.chat-container')
  for (let i = 0; i < 12; i += 1) {
    if (follow) scroller.scrollTop = scroller.scrollHeight
    await new Promise(done => requestAnimationFrame(done))
  }
  const card = document.querySelector('[data-testid="computer-use-live-card"]')
  if (!card) return null
  const box = document.querySelector('[data-testid="cu-live-frame-box"]')
  // From the card's row: the card's own rect can be on its way to its new place.
  const bottom = card.parentElement.getBoundingClientRect().bottom - scroller.getBoundingClientRect().top + scroller.scrollTop
  return { below: Math.round(scroller.scrollHeight - bottom), width: box.offsetWidth, height: box.offsetHeight, up: Math.round(scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop) }
}, follow)

/** Scroll until the card's top is *past* px above the header's stop, settle, and read it. */
const scrollAway = (page, past) => page.evaluate(async past => {
  const one = id => document.querySelector(`[data-testid="${id}"]`)
  const scroller = document.querySelector('.chat-container')
  const top = scroller.getBoundingClientRect().top
  for (let i = 0; i < 90; i += 1) {
    const row = one('computer-use-live-card')?.parentElement
    const stop = parseFloat(getComputedStyle(scroller).paddingTop) + (parseFloat(one('cu-live-head')?.style.top) || 0)
    // Up through the transcript's window until the card's row is in it.
    scroller.scrollTop += row ? row.getBoundingClientRect().top - top - stop + past : -200
    scroller.dispatchEvent(new Event('scroll'))
    await new Promise(done => requestAnimationFrame(done))
  }
  const card = one('computer-use-live-card')
  if (!card) return null
  const edge = (el, side) => Math.round(el.getBoundingClientRect()[side] - top)
  return {
    card: edge(card, 'top'), head: edge(one('cu-live-head'), 'top'), headBottom: edge(one('cu-live-head'), 'bottom'),
    frame: edge(one('cu-live-frame-box'), 'top'), height: one('cu-live-frame-box').offsetHeight,
    foot: edge((one('cu-live-status') ?? one('cu-live-time')).parentElement, 'top'), end: edge(card, 'bottom'),
  }
}, past)
async function shoot(page, name) {
  const file = `${out}/hosts-${label}-${name}-light.png`
  await page.screenshot({ path: file })
  console.log(`captured ${file}`)
}

const browser = await chromium.launch({ executablePath: chromiumExecutable() })
/** The host's page with *rows* as the chat's transcript and the screenshot in its card. */
async function open(host, rows) {
  const page = await (await browser.newContext({ viewport: { width: host.width ?? 1440, height: 900 }, deviceScaleFactor: 1, reducedMotion: 'reduce' })).newPage()
  page.on('pageerror', e => { console.log(`page error: ${e}`); failed = true })
  page.socket = null
  const answers = {
    '/api/members': { members: MEMBERS, default_agent: 'kirocrew' },
    '/api/members/radar/thread': { slot_key: MEMBER, slug: 'radar', member: 'radar', created: false },
    '/api/members/radar/activity': { slug: 'radar', member: 'radar', capped: false, entries: [] },
    '/api/teams': { teams: [] },
    '/api/crons': { jobs: [] },
    '/api/webhooks': { tokens: [] },
    '/api/computer-use/live/visibility': { ok: false, code: 'live_off' },
    [`/api/chat/slots/${host.key}`]: { key: host.key, running: true, messages: rows, has_more: false, total: rows.length },
  }
  await stubSplitPanes(page, {
    theme: 'light',
    onWebSocket: ws => { page.socket = ws },
    slots: [slot(CHAT, 'Notes from this morning', true), slot(OTHER, 'Calendar', false), slot(MEMBER, 'radar', true)],
    transcripts: { [OTHER]: EARLIER },
    layout: host.split ? { [CHAT]: panes(host.split) } : {},
    localStorageEntries: { 'mc-lang': 'en', 'mc-members-panel-open': '0', 'mc-chat-config': JSON.stringify({ pinLastPrompt: host.pin !== false }) },
    extra: async (path, route) => {
      const body = answers[path]
      if (body === undefined) return false
      await json(route, body, body.code === 'live_off' ? 403 : 200)
      return true
    },
  })
  await page.goto(`${base}${host.path}`, { waitUntil: 'domcontentloaded' })
  const card = page.locator('[data-testid="computer-use-live-card"]')
  await page.locator('.chat-container').first().waitFor({ timeout: 60_000 })
  // The transcript keeps only the rows near the view: go up until the card's is in.
  for (let i = 0; i < 80 && !(await card.count()); i += 1) {
    await page.locator('.chat-container').first().evaluate(el => { el.scrollTop -= 200; el.dispatchEvent(new Event('scroll')) })
    await page.waitForTimeout(100)
  }
  await card.waitFor({ timeout: 10_000 })
  // The relayed screenshot, as the socket hands it to the page: a 4:3 window.
  await page.evaluate(key => {
    const c = Object.assign(document.createElement('canvas'), { width: 1024, height: 768 })
    const g = c.getContext('2d')
    const box = (fill, ...at) => { g.fillStyle = fill; g.fillRect(...at) }
    box('#ffffff', 0, 0, 1024, 768)
    box('#dfe3ea', 0, 0, 1024, 48)
    g.fillStyle = '#1d1d1f'
    g.font = '600 22px sans-serif'
    g.fillText('Notes.txt', 460, 32)
    g.font = '24px sans-serif'
    ;['Notes from this morning', '- Show the desktop view as a card in the chat', '- One shell for the browser card and the desktop card'].forEach((line, i) => g.fillText(line, 48, 110 + i * 46))
    const data = c.toDataURL('image/jpeg', 0.8).split(',')[1]
    window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data, format: 'jpeg', width: 1024, height: 768, session_key: key, app: 'TextEdit', ts: Date.now() / 1000 } }))
  }, host.key)
  await page.locator('[data-testid="cu-live-relayed"]').waitFor({ timeout: 10_000 })
  return page
}

try {
  for (const host of HOSTS) {
    const page = await open(host, TURN)
    const tail = await read(page, 0)
    console.log(`${host.name}, tail: ${JSON.stringify(tail)}`)
    check(tail.headBottom <= tail.frame + 1, `${host.name}: following the tail, the header covers ${tail.headBottom - tail.frame} px of the picture`)
    check(tail.head >= tail.host - 1, `${host.name}: following the tail, the header is ${tail.host - tail.head} px under the host's own`)
    await shoot(page, host.name)
    await page.context().close()
    const scrolled = await open(host, LONG_TURN)
    const past = await read(scrolled, 160)
    console.log(`${host.name}, past: ${JSON.stringify(past)}`)
    check(past.card < past.host - 100, `${host.name}: the card did not scroll past the header`)
    // With nothing the hook can measure over the transcript, the scroller's padding is the stop.
    const stop = Math.max(past.pinned ?? 0, host.name === 'chat' ? past.host : past.padding)
    check(Math.abs(past.head - stop) <= 1, `${host.name}: the header stops at ${past.head}, not at ${stop}`)
    await scrolled.context().close()
  }
  for (const host of [...HOSTS.filter(h => h.pin !== false), STACKED, NARROW]) {
    for (const follow of [true, false]) {
      const page = await open(host, TURN)
      const name = `${host.name}, a reply streams, ${follow ? 'following the tail' : 'scrolled up a little'}`
      if (!follow) {
        await page.locator('.chat-container').first().hover()
        await page.mouse.wheel(0, -60)
        await page.waitForTimeout(200)
      }
      const steps = [await size(page, follow)]
      for (let i = 0; i < 30; i += 1) {
        page.socket.send(JSON.stringify({ type: 'chat_chunk', data: { slot: host.key, seq: i + 1, content: `Line ${i + 1} of the notes is in place.\n\n` } }))
        steps.push(await size(page, follow))
      }
      // A card far above the tail leaves the transcript's window.
      const heights = steps.filter(s => s !== null)
      console.log(`${name}: ${heights.map(s => `${s.below}:${s.width}x${s.height}`).join(' ')}`)
      const lowest = Math.min(...heights.map(s => s.height))
      const highest = Math.max(...heights.map(s => s.height))
      console.log(`${name}: lowest ${heights.find(s => s.height === lowest).width}x${lowest}, highest ${highest}`)
      check(follow || heights.at(-1).up > 60, `${name}: the page followed the tail`)
      check(heights.at(-1).below > heights[0].below + 200, `${name}: no reply came in under the card`)
      check(heights.every((s, i) => i === 0 || s.below < heights[i - 1].below || s.height <= heights[i - 1].height), `${name}: the frame grew as its room shrank`)
      // Between its two bounds the frame takes all the room there is: a row it has not seen yet shows here.
      const taken = heights.filter(s => s.height > lowest && s.height < highest).map(s => s.height + s.below)
      check(!taken.length || Math.max(...taken) - Math.min(...taken) <= 2, `${name}: the frame lags the rows under it by up to ${Math.max(...taken) - Math.min(...taken)} px`)
      check(lowest >= 160, `${name}: the frame went below its floor`)
      if (follow) {
        const away = []
        for (const past of [-400, -300, -200, -90, 0, 60, 120, 180, 240, 300, 360, 420]) {
          const at = await scrollAway(page, past)
          if (!at) break
          away.push(at)
          if (past === -90 && host.name === 'chat') await shoot(page, 'floor')
          if (past === 60 || past === 240) await shoot(page, `${host.name}-away-${past}`)
        }
        console.log(`${name}, then scrolled away: ${away.map(a => JSON.stringify(a)).join(' ')}`)
        // A pane's prompt that is pushed out moves the overlay, and with it the cap, by a pixel or two.
        check(away.every(a => Math.abs(a.height - away[0].height) <= 2), `${name}: the frame changed size as the card scrolled away`)
        check(away.every(a => a.head >= a.card - 1 && a.headBottom <= a.foot + 1), `${name}: the header left its card or covered the footer`)
      }
      await page.context().close()
    }
  }
} finally {
  await browser.close()
}
if (failed) process.exit(1)
