/** Real-browser evidence on the REAL Members page that a crewmate's bubbles
 * fit their content the way the user's bubble does, under Settings → Chat →
 * Content Width: a short reply hugs its text, a narrow table its table; a long
 * paragraph, a wide table and a long code block grow to the content column and
 * stop there; a reply holding a widget (alone or after text), a mermaid or an
 * excalidraw diagram, a streaming diagram placeholder or a discussion card,
 * and the change card, span the column; the
 * typing bubble stays three dots wide. The reply thread has no Content Width
 * clamp, so it keeps a 72ch
 * reading measure: a short reply hugs its text, a long one stops at 72ch, a
 * widget spans the 72ch.
 *
 * Mounts through capture/members-page.html with ?route=/members?member=Radar;
 * the API is route-intercepted, gateway-free. Serves the dev build itself
 * (vite in-process, loopback, ephemeral port). Each frame runs at a wide
 * viewport under two Content Width values (`compact`, the default, and
 * `full`), stored the way Settings stores them (`mc-chat-config`).
 *
 * Frames per theme (dark, light) and width (compact, full):
 *   bubble-width-<theme>-<width>-<tag>.png   the transcript
 *   thread-<theme>-<tag>.png                 the reply thread panel
 *
 * Usage (in website/):
 *   node scripts/capture-crewmate-bubble-width.mjs ../temp-screenshots/crewmate-bubble-width after
 * Exits 1 when a check fails, after writing every frame.
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { routeRadarDm, openRadarDm, makeCheck } from './lib/radar-dm-fixture.mjs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'

const OUT = resolve(process.argv[2] || '../temp-screenshots/crewmate-bubble-width')
const TAG = process.argv[3] || 'after'
mkdirSync(OUT, { recursive: true })
const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 5199, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const BASE = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv, executablePath: chromiumExecutable() })
const state = { failures: 0 }
const check = makeCheck(state)

const now = Date.now()
const LONG = 'Shard 1 went red twice on the nightly. The test takes the crew-log lock on the event loop, so a slow disk stalls every other coroutine behind it, and the watchdog reads the stall as a hang. Builds are all green on every platform, so it is the test and not the code. I filed it with the fix sketched and will pick it up once triage agrees.'
const TABLE = ['| Shard | Status | Duration | Flaky test | Owner | Last green | Notes |', '| --- | --- | --- | --- | --- | --- | --- |',
  ...[1, 2, 3].map(n => `| ${n} | ${n === 1 ? 'Red' : 'Green'} | ${12 + n}m 04s | \`test_spawn_approval_crew_log_${n}\` | Radar | 2026-10-0${n}T07:40Z | Lock taken on the event loop, retried twice before the watchdog read the stall as a hang |`)].join('\n')
const CODE = '```python\nawait asyncio.to_thread(crew_log.acquire, timeout=CREW_LOG_LOCK_TIMEOUT_SECONDS)  # take the lock off the event loop so a slow disk cannot stall the watchdog\n```'
const NARROW_TABLE = '| Retry | Result |\n| --- | --- |\n| 1 | Red |\n| 2 | Passed |'
const WIDGET = '<mcwidget title="Shard durations">\n<div style="padding:8px;font:14px sans-serif">Shard durations chart</div>\n</mcwidget>'
const TEXT_WIDGET = `Here are the runs.\n\n${WIDGET.replace('Shard durations', 'Run durations')}`
const DIAGRAM = '```mermaid\ngraph LR\n  A[Nightly] --> B[Shard 1]\n  B --> C[Watchdog]\n  C --> D[Hang report]\n```'
const AUDIO = '![nightly voice note](/tmp/notes/nightly.wav)'
const SKETCH = '```excalidraw\n' + JSON.stringify({ type: 'excalidraw', version: 2, elements: [
  { type: 'rectangle', x: 0, y: 0, width: 260, height: 90, strokeColor: '#1e1e1e', backgroundColor: 'transparent', strokeWidth: 1, strokeStyle: 'solid', roughness: 1, opacity: 100, seed: 7 },
  { type: 'text', x: 16, y: 32, width: 180, height: 25, text: 'Lock order sketch', strokeColor: '#1e1e1e', fontSize: 20, fontFamily: 1, textAlign: 'left', opacity: 100, seed: 8 },
] }) + '\n```'
// A valid empty WAV, so the player loads instead of falling back to a chip.
const WAV = Buffer.from('UklGRiQAAABXQVZFZm10IBAAAAABAAEARKwAAIhYAQACABAAZGF0YQAAAAA=', 'base64')
const GRILL = `Two ways to fix the lock.\n[GRILL: ${JSON.stringify({ q: 'Which lock fix ships?', must: 'No stalled watchdog', skip: 'Disk speed', who: [{ name: 'Radar', stance: 'thread it' }, { name: 'Scout', stance: 'drop it' }], minutes: 10 })}]`
// The widget's own page: three bars on a see-through page, so the frame reads
// as a chart in either theme.
const WIDGET_PAGE = '<!doctype html><meta name="color-scheme" content="light dark"><body style="margin:0;padding:8px;background:transparent;color:CanvasText;font:13px sans-serif">'
  + [['Shard 1', 13, '#e5484d'], ['Shard 2', 14, '#30a46c'], ['Shard 3', 15, '#30a46c']].map(([l, m, c]) => `<div style="display:flex;align-items:center;gap:8px;margin:6px 0"><span style="width:56px">${l}</span><span style="height:14px;width:${m * 16}px;background:${c};border-radius:3px"></span><span>${m}m</span></div>`).join('')
  + '</body>'
const row = (role, content, mid, sec, meta = {}) => ({ role, content, ts: `2026-10-05T07:${String(40 + sec).padStart(2, '0')}:00Z`, meta: { mid, ...meta } })
const CARD = {
  id: 'card-bw-1', slot_key: 'member-radar', kind: 'setting.change', revision: 1, status: 'pending', risk: 'normal',
  title: 'Shorter replies', reason: 'You asked me to keep my answers short.', editable: [], params: { path: 'chat.verbosity', value: 'brief' },
  changes: [{ label: 'Reply length', before: 'standard', after: 'brief' }],
  plan: { apply: [{ method: 'PATCH', path: '/api/config/kirocrew', body: { path: 'chat.verbosity', value: 'brief' } }], undo: null },
  created_at: now - 60_000, expires_at: now + 3600_000,
}
const THREAD = [
  row('user', `Anything new on the nightly? ${LONG}`, 'u1', 0),
  row('assistant', 'Yes, I can do that.', 'a-short', 1),
  row('assistant', LONG, 'a-long', 2),
  row('assistant', NARROW_TABLE, 'a-narrow-table', 3),
  row('assistant', TABLE, 'a-table', 4),
  row('assistant', CODE, 'a-code', 5),
  row('assistant', WIDGET, 'a-widget', 6),
  row('assistant', TEXT_WIDGET, 'a-text-widget', 7),
  row('assistant', DIAGRAM, 'a-diagram', 8),
  row('assistant', GRILL, 'a-grill', 9),
  row('assistant', AUDIO, 'a-audio', 10),
  row('assistant', SKETCH, 'a-sketch', 11),
  row('user', 'Keep them short from now on.', 'u2', 12),
  row('card', '', 'c1', 13, { card: { surface: 'change', id: CARD.id, slot: 'member-radar', kind: CARD.kind, title: CARD.title, status: 'pending' } }),
  row('assistant', 'Good. And the dispatcher?\n\n[OPTIONS: Check the dispatcher now | Leave it for tomorrow]', 'a-opts', 14),
]
const DETAIL = {
  parent: { mid: 'a-long', role: 'assistant', content: LONG, ts: THREAD[2].ts },
  replies: [
    { id: 'r1', role: 'user', content: 'Which lock?', ts: '2026-10-05T07:50:00Z' },
    { id: 'r2', role: 'assistant', content: 'Ok.', ts: '2026-10-05T07:50:10Z' },
    { id: 'r3', role: 'assistant', content: LONG, ts: '2026-10-05T07:50:12Z' },
    { id: 'r4', role: 'assistant', content: WIDGET, ts: '2026-10-05T07:50:14Z' },
  ],
  in_flight: false,
}
const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

async function open(theme, width) {
  const ctx = await browser.newContext({ viewport: { width: 2560, height: 2000 }, deviceScaleFactor: 1 })
  // Top frame only: the widget's sandboxed frame has no storage to write.
  await ctx.addInitScript(w => { if (window === window.top) localStorage.setItem('mc-chat-config', JSON.stringify({ contentWidth: w })) }, width)
  const page = await ctx.newPage()
  const errors = []; page.on('pageerror', e => errors.push(String(e)))
  await routeRadarDm(page, { thread: THREAD })
  // Registered after the fixture's catch-all, so these answer first.
  await page.route(u => new URL(u).pathname === '/__bw-widget.html', route => route.fulfill({ status: 200, contentType: 'text/html', body: WIDGET_PAGE }))
  await page.route(u => new URL(u).pathname === '/api/file-stream', route => route.fulfill({ status: 200, contentType: 'audio/wav', body: WAV }))
  await page.route(u => /^\/api\/(cards|chat\/threads|sandbox-doc|config\/kirocrew$)/.test(new URL(u).pathname), route => {
    const path = new URL(route.request().url()).pathname
    // Reply threads ship behind `dashboard.crewmate_threads`.
    if (path === '/api/config/kirocrew') return route.fulfill(json({ dashboard: { crewmate_threads: true } }))
    if (path === '/api/cards/pending') return route.fulfill(json({ cards: [CARD] }))
    if (path === '/api/chat/threads') return route.fulfill(json({ threads: { 'a-long': { count: DETAIL.replies.length, last_reply_ts: DETAIL.replies.at(-1).ts, participants: ['user', 'assistant'] } } }))
    if (path === '/api/chat/threads/a-long') return route.fulfill(json(DETAIL))
    if (path === '/api/sandbox-doc') return route.fulfill(json({ url: `${BASE}/__bw-widget.html` }))
    return route.fulfill(json({}))
  })
  await openRadarDm(page, BASE, theme).catch(() => {})
  await page.getByText('Keep them short from now on.').waitFor()
  await page.getByText('Good. And the dispatcher?').waitFor()
  // The capture page seeds Radar's slot as running, so the typing bubble is up.
  await page.locator('[data-testid="crewmate-typing-bubble"][data-shown="true"]').waitFor()
  await page.locator('[data-testid="change-card"]').first().waitFor().catch(() => {})
  // The mermaid diagram draws after a lazy import.
  await page.locator('figure svg').first().waitFor().catch(() => {})
  await page.locator('[data-testid="crewmate-message"] audio').first().waitFor().catch(() => {})
  await page.locator('svg[data-excalidraw-scene]').first().waitFor().catch(() => {})
  return { ctx, page, errors }
}

/** Widths of every surface, plus the content column they sit in. */
const measure = (page) => page.evaluate(() => {
  const w = el => el ? el.getBoundingClientRect().width : -1
  const centreX = el => el ? el.getBoundingClientRect().left + el.getBoundingClientRect().width / 2 : NaN
  const rowOf = text => [...document.querySelectorAll('[data-testid="crewmate-message"]')].find(e => e.textContent.includes(text))
  const bubbleOf = text => rowOf(text)?.querySelector('.message-bubble')
  const anyMate = document.querySelector('[data-testid="crewmate-message"]')
  let col = anyMate
  while (col && !(col.style && /mc-content-width/.test(col.style.maxWidth))) col = col.parentElement
  const cs = col ? getComputedStyle(col) : null
  const colW = col ? col.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) : -1
  const user = [...document.querySelectorAll('.user-bubble')].find(e => e.textContent.includes('Anything new'))
  const card = rowOf('Shorter replies')
  const typing = document.querySelector('[data-testid="crewmate-typing-bubble"] .message-bubble')
  // The highlighted code paints inside a shadow root, so the code bubble is
  // found by its block, and the scroll by any scroller under it.
  const codeB = document.querySelector('[data-testid="crewmate-message"] .code-block')?.closest('.message-bubble')
  const scrolls = root => [...root.querySelectorAll('*')].some(el => (el.scrollWidth > el.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(el).overflowX)) || (el.shadowRoot && scrolls(el.shadowRoot)))
  const longB = bubbleOf('Shard 1 went red')
  const shortB = bubbleOf('Yes, I can do that.')
  const pad = el => el ? parseFloat(getComputedStyle(el).paddingLeft) + parseFloat(getComputedStyle(el).paddingRight) + parseFloat(getComputedStyle(el).borderLeftWidth) + parseFloat(getComputedStyle(el).borderRightWidth) : -1
  const textW = el => { const p = el?.querySelector('p'); if (!p) return -1; const r = document.createRange(); r.selectNodeContents(p); return r.getBoundingClientRect().width }
  const narrowB = bubbleOf('Passed')
  return {
    col: colW, user: w(user), short: w(shortB), shortFit: textW(shortB) + pad(shortB), long: w(longB),
    narrowTable: w(narrowB), narrowTableFit: w(narrowB?.querySelector('table')) + pad(narrowB),
    table: w(bubbleOf('Last green')), code: w(codeB), widget: w(bubbleOf('Shard durations')),
    textWidget: w(bubbleOf('Here are the runs.')),
    diagram: w(bubbleOf('Hang report')), diagramSvg: w(bubbleOf('Hang report')?.querySelector('svg')),
    grill: w(bubbleOf('Two ways to fix the lock.')), grillCard: w(bubbleOf('Two ways to fix the lock.')?.querySelector('[data-testid="grill-card"]')),
    audioPlayer: w(document.querySelector('[data-testid="crewmate-message"] audio')), audio: w(document.querySelector('[data-testid="crewmate-message"] audio')?.closest('.message-bubble')),
    audioFit: w(document.querySelector('[data-testid="crewmate-message"] audio')) + pad(document.querySelector('[data-testid="crewmate-message"] audio')?.closest('.message-bubble')),
    sketch: w(bubbleOf('Lock order sketch')), sketchSvg: w(bubbleOf('Lock order sketch')?.querySelector('svg')),
    sketchCentred: Math.abs(centreX(bubbleOf('Lock order sketch')?.querySelector('svg')) - centreX(bubbleOf('Lock order sketch'))) <= 1.5,
    sketchOwn: w(bubbleOf('Lock order sketch')?.querySelector('svg')) === Number(bubbleOf('Lock order sketch')?.querySelector('svg')?.getAttribute('width')),
    placeholder: w(document.querySelector('[data-testid="crewmate-message"] .animate-pulse')?.closest('.message-bubble')),
    opts: w(bubbleOf('Good. And the dispatcher?')), card: w(card?.firstElementChild), typing: w(typing),
    codeScrolls: !!codeB && scrolls(codeB),
    tableBlock: w(bubbleOf('Last green')?.querySelector('.markdown-table')),
    chips: [...document.querySelectorAll('button')].filter(b => /^(Check the dispatcher now|Leave it for tomorrow)$/.test(b.textContent.trim())).length,
    pane: w(document.querySelector('[data-testid="member-thread-pane"]')),
    longRight: longB ? longB.getBoundingClientRect().right : -1, colRight: col ? col.getBoundingClientRect().right - parseFloat(cs.paddingRight) : -1,
  }
})

const near = (a, b) => Math.abs(a - b) <= 1.5
for (const theme of ['dark', 'light']) {
  for (const width of ['compact', 'full']) {
    const { ctx, page, errors } = await open(theme, width)
    const m = await measure(page)
    const L = `[${theme}/${width}/${TAG}]`
    console.log(`${L} widths ${JSON.stringify(m)}`)
    check(`${L} the user's long bubble reaches the content column`, near(m.user, m.col))
    check(`${L} the crewmate's long reply reaches the content column, like the user's`, near(m.long, m.col) && m.longRight <= m.colRight + 1)
    check(`${L} a short reply hugs its text, well short of the column`, near(m.short, m.shortFit) && m.short < m.col - 40)
    check(`${L} a narrow table reply is as wide as its table`, near(m.narrowTable, m.narrowTableFit) && m.narrowTable < m.col - 40)
    check(`${L} a wide table reply reaches the column and no further`, near(m.table, m.col) && m.tableBlock > 0 && m.tableBlock <= m.table)
    check(`${L} a long code block reaches the column and scrolls inside it`, near(m.code, m.col) && m.codeScrolls)
    check(`${L} a widget-only reply spans the column`, near(m.widget, m.col))
    check(`${L} a text and widget reply spans the column`, near(m.textWidget, m.col))
    check(`${L} a diagram-only reply spans the column, the diagram at its own width`, near(m.diagram, m.col) && m.diagramSvg > m.col / 2)
    check(`${L} a reply with a discussion card spans the column, the card with it`, near(m.grill, m.col) && m.grillCard > m.col - 60)
    check(`${L} an audio reply fits its player, at the player's own 28rem (${m.audioPlayer}px)`, near(m.audioPlayer, 448) && near(m.audio, m.audioFit))
    check(`${L} an excalidraw diagram reply spans the column, the diagram at its own width (${m.sketchSvg}px), centred`, near(m.sketch, m.col) && m.sketchOwn && m.sketchCentred)
    check(`${L} the change card spans the column`, near(m.card, m.col))
    check(`${L} the option chips are drawn`, m.chips === 2)
    check(`${L} the typing bubble stays three dots wide (${m.typing}px)`, m.typing > 0 && m.typing < 120)
    check(`${L} no page errors`, errors.length === 0)
    if (errors.length) console.log(errors.join('\n'))
    await page.locator('[data-testid="member-thread-pane"]').screenshot({ path: resolve(OUT, `bubble-width-${theme}-${width}-${TAG}.png`) })
    // A diagram fence still streaming: the reply holds only its placeholder.
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('capture:frame', { detail: { kind: 'chunk', slot: 'member-radar', text: '```excalidraw\n{"type":"excalidraw","elements":[' } })))
    await page.locator('[data-testid="crewmate-message"] .animate-pulse').first().waitFor()
    const p = await measure(page)
    console.log(`${L} streaming placeholder bubble ${p.placeholder}px of ${p.col}px`)
    check(`${L} a reply holding only a streaming diagram placeholder spans the column`, near(p.placeholder, p.col))
    await ctx.close()
  }
  // Reply thread: the crewmate's bubbles in the side panel.
  {
    const { ctx, page, errors } = await open(theme, 'compact')
    await page.locator('[data-testid="thread-footer"]').first().click()
    await page.locator('[data-testid="thread-reply"][data-reply-from="assistant"]').nth(2).waitFor()
    const t = await page.evaluate(() => {
      // 72ch at the bubble's own font: the measure the thread keeps.
      const ch72 = el => { const p = document.createElement('span'); p.style.cssText = 'position:absolute;visibility:hidden;width:72ch'; el.appendChild(p); const v = p.getBoundingClientRect().width; p.remove(); return v }
      const of = (bubble, row) => ({ bubble: bubble.getBoundingClientRect().width, measure: ch72(bubble), row: row.getBoundingClientRect().width, column: bubble.parentElement.getBoundingClientRect().width })
      const left = [...document.querySelectorAll('[data-testid="thread-reply"][data-reply-from="assistant"]')]
      return { replies: left.map(li => of(li.querySelector('.crewmate-bubble'), li)), parent: of(document.querySelector('[data-testid="thread-parent-bubble"]'), document.querySelector('[data-testid="thread-parent"]')) }
    })
    console.log(`[${theme}/thread/${TAG}] widths ${JSON.stringify(t)}`)
    const [short, long, widget] = t.replies
    check(`[${theme}/thread/${TAG}] a short thread reply hugs its text`, short.bubble < 120)
    check(`[${theme}/thread/${TAG}] a long thread reply keeps the 72ch reading measure, short of the panel`, near(long.bubble, long.measure) && long.bubble < long.row - 40)
    check(`[${theme}/thread/${TAG}] a widget thread reply spans its 72ch column`, near(widget.bubble, widget.column) && near(widget.column, widget.measure))
    check(`[${theme}/thread/${TAG}] the quoted crewmate message keeps the same 72ch measure`, near(t.parent.bubble, t.parent.measure) && t.parent.bubble < t.parent.row - 40)
    check(`[${theme}/thread/${TAG}] no page errors`, errors.length === 0)
    await page.locator('[data-testid="thread-panel"]').screenshot({ path: resolve(OUT, `thread-${theme}-${TAG}.png`) })
    await ctx.close()
  }
}
await browser.close()
await server.close()
if (state.failures) { console.error(`${state.failures} check(s) failed`); process.exit(1) }
console.log(`wrote ${OUT}`)
