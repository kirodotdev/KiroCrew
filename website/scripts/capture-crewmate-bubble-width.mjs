/** Real-browser evidence on the REAL Members page that a crewmate's bubbles
 * fit their content the way the user's bubble does, under Settings → Chat →
 * Content Width: a short reply hugs its text, a narrow table its table, a
 * finished warm brief its card; a long paragraph, a wide table and a long code
 * block grow to the content column and stop there; a reply holding a widget
 * (alone or after text), a mermaid or an excalidraw diagram, a streaming
 * diagram placeholder, a discussion card or a warm brief's waiting cards, and
 * the change card, span the column; the typing bubble stays three dots wide.
 * The reply thread has no Content Width clamp, so it keeps a 72ch reading
 * measure: a short reply hugs its text, a long one stops at 72ch, a widget
 * spans the 72ch. A second scene holds loads back: a PlantUML diagram and a
 * link preview span the column before and after they load, and so does an
 * inline SVG with no width of its own; a short KaTeX reply, a reply with a
 * 16px-high icon and an SVG nested in one with its own width still fit their
 * content.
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
const WAITING_BRIEF = { status: 'needs_you', headline: 'Two things wait on you.', waiting: [{ title: 'Review #4211', ask: 'Approve or ask for changes' }, { title: 'Pick the lock fix', ask: 'Thread it or drop it' }], waiting_total: 2 }
const FINISHED_BRIEF = { status: 'done', headline: 'All three shards are green again.', lines: [{ text: 'Shard 1 passed twice in a row after the lock fix.', facts: [] }], done: ['Moved the lock off the event loop', 'Re-ran the nightly'], next: ['Watch tonight’s run'] }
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
  row('assistant', WAITING_BRIEF.headline, 'a-brief-waiting', 12, { kind: 'warm_task_brief_result', brief: WAITING_BRIEF }),
  row('assistant', FINISHED_BRIEF.headline, 'a-brief-finished', 13, { kind: 'warm_task_brief_result', brief: FINISHED_BRIEF }),
  row('user', 'Keep them short from now on.', 'u2', 14),
  row('card', '', 'c1', 15, { card: { surface: 'change', id: CARD.id, slot: 'member-radar', kind: CARD.kind, title: CARD.title, status: 'pending' } }),
  row('assistant', 'Good. And the dispatcher?\n\n[OPTIONS: Check the dispatcher now | Leave it for tomorrow]', 'a-opts', 16),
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
const LOADS = [
  ['plantuml', '```plantuml\n@startuml\nA -> B: lock\n@enduml\n```'],
  ['link', 'https://example.com/nightly-report'],
  ['svg-viewbox', '<svg viewBox="0 0 600 120"><rect width="600" height="120" fill="currentColor" opacity="0.2"/><text x="12" y="64">Shard timeline</text></svg>'],
  ['svg-percent', '<svg viewBox="0 0 600 120" width="100%"><rect width="600" height="120" fill="currentColor" opacity="0.2"/><text x="12" y="64">Run timeline</text></svg>'],
  ['katex', 'Strike it: \\(\\cancel{x}\\)'],
  ['svg-icon', 'Saved <svg height="16" viewBox="0 0 16 16"><circle cx="8" cy="8" r="7" fill="currentColor"/></svg> the report.'],
  ['svg-nested', '<svg width="200" height="80" viewBox="0 0 200 80"><svg viewBox="0 0 100 40"><rect width="100" height="40" fill="currentColor" opacity="0.3"/></svg><text x="8" y="60">Nested chart</text></svg>'],
].flatMap(([k, content], i) => [row('user', `Show me ${k}.`, `vu${i}`, 2 * i), row('assistant', content, `va-${k}`, 2 * i + 1)])
const LOAD_ROW = ['plantuml', 'link', 'svg-viewbox', 'svg-percent', 'katex', 'svg-icon', 'svg-nested']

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
    waitingBrief: w(bubbleOf('Two things wait on you.')),
    waitingAsksOneLine: [...(bubbleOf('Two things wait on you.')?.querySelectorAll('.wb-wait-card-ask') || [])].map(a => a.getBoundingClientRect().height <= parseFloat(getComputedStyle(a).lineHeight) + 1).join(),
    finishedBrief: w(bubbleOf('All three shards are green again.')), finishedBriefFit: w(bubbleOf('All three shards are green again.')?.querySelector('[data-testid="warm-brief-card"]')) + pad(bubbleOf('All three shards are green again.')),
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
    check(`${L} a warm brief with two waiting cards spans the column, each card's ask on one line`, near(m.waitingBrief, m.col) && m.waitingAsksOneLine === 'true,true')
    check(`${L} a finished warm brief fits its card (${m.finishedBrief}px)`, near(m.finishedBrief, m.finishedBriefFit) && m.finishedBrief < m.col - 40)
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
  // Loads, at the default Content Width.
  {
    const ctx = await browser.newContext({ viewport: { width: 2560, height: 2000 }, deviceScaleFactor: 1 })
    const page = await ctx.newPage()
    const errors = []; page.on('pageerror', e => errors.push(String(e)))
    const gate = () => { let open; const shut = new Promise(r => { open = r }); return { shut, open } }
    const plantuml = gate(), linkMeta = gate()
    await routeRadarDm(page, { thread: [...LOADS, row('user', 'Good. And the dispatcher?', 'vu-end', 17)] })
    await page.route(u => new URL(u).pathname === '/api/dashboard/config', route => route.fulfill(json({ link_previews: true })))
    await page.route(u => new URL(u).pathname === '/api/plantuml/svg', async route => { await plantuml.shut; route.fulfill(json({ svg: '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="120"><rect width="320" height="120" fill="#888"/></svg>' })) })
    await page.route(u => new URL(u).pathname === '/api/link-meta', async route => { await linkMeta.shut; route.fulfill(json({ url: 'https://example.com/nightly-report', title: 'Nightly report: shard 1 red twice', description: 'The crew-log lock is taken on the event loop.', domain: 'example.com' })) })
    await openRadarDm(page, BASE, theme).catch(() => {})
    await page.locator('.katex svg').first().waitFor()
    const rowAt = k => page.locator('[data-testid="crewmate-message"]').nth(LOAD_ROW.indexOf(k))
    const views = () => page.evaluate(keys => {
      const rows = [...document.querySelectorAll('[data-testid="crewmate-message"]')]
      let col = rows[0]
      while (col && !(col.style && /mc-content-width/.test(col.style.maxWidth))) col = col.parentElement
      const cs = getComputedStyle(col)
      const out = { col: col.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) }
      keys.forEach((k, i) => {
        const b = rows[i]?.querySelector('.message-bubble')
        out[k] = b ? b.getBoundingClientRect().width : -1
        out[`${k}Svg`] = b?.querySelector('svg:not(.lucide)') ? b.querySelector('svg:not(.lucide)').getBoundingClientRect().width : -1
        const bs = b ? getComputedStyle(b) : null
        const inset = bs ? parseFloat(bs.paddingLeft) + parseFloat(bs.paddingRight) + parseFloat(bs.borderLeftWidth) + parseFloat(bs.borderRightWidth) : 0
        const p = b?.querySelector('p')
        const text = p ? (() => { const r = document.createRange(); r.selectNodeContents(p); return r.getBoundingClientRect().width })() : -1
        out[`${k}Fit`] = (p ? text : out[`${k}Svg`]) + inset
      })
      return out
    }, LOAD_ROW)
    // Read once the widths stop moving: a reply settles a frame or two after mount.
    const settled = async () => {
      let last = await views()
      for (let i = 0; i < 20; i++) {
        await page.waitForTimeout(150)
        const next = await views()
        if (JSON.stringify(next) === JSON.stringify(last)) return next
        last = next
      }
      return last
    }
    const L = `[${theme}/loads/${TAG}]`
    const before = await settled()
    plantuml.open(); linkMeta.open()
    await rowAt('plantuml').locator('[data-testid="plantuml-enlarge"]').waitFor()
    await rowAt('link').locator('[data-unfurl-url]').waitFor()
    const loaded = await views()
    console.log(`${L} widths ${JSON.stringify({ before, loaded })}`)
    check(`${L} a PlantUML reply spans the column before and after the picture lands`, near(before.plantuml, before.col) && near(loaded.plantuml, before.col))
    check(`${L} a link reply spans the column while its preview loads and once the card lands`, near(before.link, before.col) && near(loaded.link, before.col))
    check(`${L} an inline svg with only a viewBox spans the column, drawn across it`, near(before['svg-viewbox'], before.col) && before['svg-viewboxSvg'] > before.col / 2)
    check(`${L} an inline svg with a percentage width spans the column, drawn across it`, near(before['svg-percent'], before.col) && before['svg-percentSvg'] > before.col / 2)
    check(`${L} a short reply with a KaTeX cancel stroke fits its text (${before.katex}px)`, before.katexSvg > 0 && near(before.katex, before.katexFit) && before.katex < before.col - 40)
    check(`${L} a short reply with a 16px-high viewBox icon fits its text (${before['svg-icon']}px)`, before['svg-iconSvg'] > 0 && near(before['svg-icon'], before['svg-iconFit']) && before['svg-icon'] < before.col - 40)
    check(`${L} a nested svg reply fits the outer svg's own ${before['svg-nestedSvg']}px`, near(before['svg-nestedSvg'], 200) && near(before['svg-nested'], before['svg-nestedFit']))
    check(`${L} no page errors`, errors.length === 0)
    await ctx.close()
  }
}
await browser.close()
await server.close()
if (state.failures) { console.error(`${state.failures} check(s) failed`); process.exit(1) }
console.log(`wrote ${OUT}`)
