// Typing benchmark: how long a keystroke in the composer takes while the open
// chat streams a reply. It uses the same gateway-free world as bench-render.mjs
// (the React profiling build served by serve-dist, /api/** stubbed, the
// dashboard websocket mocked). While the s2 prose answer streams, the script
// types into the composer at a person's pace, under a CDP CPU throttle that
// stands in for a phone or a laptop on battery saver.
//
// Each key is timed with the Event Timing API. An entry's `duration` runs from
// the key's hardware timestamp to the next paint after its handlers ran, and
// `processingStart - startTime` is the input delay, the time the key waited for
// the main thread. Chromium reports only entries of 16 ms or more, so a key
// with no entry counts as 0 in the percentiles.
//
// Timings, not counts: unlike bench-render.mjs this script gates nothing,
// because the numbers depend on the host. Compare a base and a head on the same
// host and flags.
//
// Usage (from website/, after `npm run bench:render:build`):
//   node scripts/bench-typing.mjs                      # 4x CPU, a reply streams
//   node scripts/bench-typing.mjs --runs 3 --cpu 6
//   node scripts/bench-typing.mjs --stream off         # typing alone
//   node scripts/bench-typing.mjs --probe --why ChatInput
//
// Flags: --cpu N (CDP throttle, default 4)  --runs N (default 1)
//   --ticks N (100 ms stream ticks, default 150)  --cps N (keys a second, default 8)
//   --stream on|off  --burst N (send the stream in bursts of N ticks, a slow link)
//   --editor plain|rich (rich = the inline-markdown editor)  --reveal smooth|immediate
//   --probe (count renders; its commit walk slows the page, so timings rise)
//   --why A,B (with --probe)  --cpuprofile FILE  --viewport desktop|mobile  --out DIR
import { chromium, devices } from 'playwright'
import { existsSync, mkdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { serveDist } from './lib/serve-dist.mjs'
import { json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'
import { PROFILING_DIST } from './lib/profiling-dist.mjs'
import { renderProbe } from './lib/render-probe.mjs'
import { median } from './lib/bench-stats.mjs'
import { ACTIVE_STREAM, buildWorld, doneFrame, proseAnswer } from './lib/perf-fixture.mjs'

const args = {}
process.argv.slice(2).forEach((a, i, arr) => {
  if (a.startsWith('--')) args[a.slice(2)] = arr[i + 1] && !arr[i + 1].startsWith('--') ? arr[i + 1] : true
})
const CPU = Number(args.cpu || 4)
const RUNS = Number(args.runs || 1)
const TICKS = Number(args.ticks || 150)
const CPS = Number(args.cps ?? 8)
const STREAM = args.stream !== 'off'
const BURST = Math.max(1, Number(args.burst || 1))
const PROBE = args.probe === true
const WHY = args.why && args.why !== true ? String(args.why).split(',') : []
const VIEWPORT = args.viewport || 'desktop'
const OUT = resolve(args.out || join(process.env.KIROCREW_SCRATCH || '/tmp', 'bench-typing'))
const SETTLE_MS = Number(process.env.SETTLE_MS || 3000)
// The chat config the page boots with (pages/chat/ChatSettings.tsx).
const CHAT_CONFIG = { inlineMarkdown: args.editor === 'rich', streamMode: args.reveal === 'immediate' ? 'immediate' : 'smooth' }
const TEXT = 'the quick brown fox jumps over the lazy dog while the reply keeps streaming '
const METRICS = ['ScriptDuration', 'LayoutDuration', 'RecalcStyleDuration', 'TaskDuration']

if (!existsSync(join(PROFILING_DIST, 'index.html'))) {
  console.error(`No profiling build at ${PROFILING_DIST}.\nBuild it first: npm run bench:render:build`)
  process.exit(2)
}
mkdirSync(OUT, { recursive: true })

/** Value at fraction `p` of an ascending list, or 0 for an empty one. */
const pct = (sorted, p) => (sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(p * sorted.length))] : 0)
const sleepUntil = (t) => new Promise((r) => setTimeout(r, Math.max(0, t - Date.now())))

/** Every keyboard Event Timing entry from page start, kept on the window. */
function keyTimingProbe() {
  window.__keyEvents = []
  new PerformanceObserver((list) => {
    for (const e of list.getEntries()) {
      if (e.interactionId) window.__keyEvents.push({ start: e.startTime, duration: e.duration, delay: e.processingStart - e.startTime, id: e.interactionId })
    }
  }).observe({ type: 'event', durationThreshold: 16, buffered: true })
}

async function runOnce(browser, base) {
  const world = buildWorld()
  const ctxOpts = VIEWPORT === 'mobile'
    ? { ...devices['iPhone 13'], viewport: { width: 390, height: 844 } }
    : { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 }
  delete ctxOpts.defaultBrowserType
  const ctx = await browser.newContext(ctxOpts)
  if (PROBE) await ctx.addInitScript(renderProbe, { why: WHY })
  await ctx.addInitScript((cfg) => localStorage.setItem('mc-chat-config', JSON.stringify(cfg)), CHAT_CONFIG)
  await ctx.addInitScript(keyTimingProbe)
  const page = await ctx.newPage()
  logPageProblems(page)
  const problems = []
  page.on('pageerror', (err) => problems.push(`pageerror: ${String(err).slice(0, 200)}`))
  let ws = null
  await stubDashboardApi(page, {
    slots: world.slots,
    folders: world.folders,
    onWebSocket: (route) => { ws = route },
    extra: async (path, route) => {
      const m = path.match(/^\/api\/chat\/slots\/([^/]+)$/)
      if (m && route.request().method() === 'GET') { await json(route, world.detail(decodeURIComponent(m[1]))); return true }
      if (path === '/api/apps') { await json(route, world.apps); return true }
      return false
    },
  })
  const cdp = await ctx.newCDPSession(page)
  await cdp.send('Performance.enable')
  const metrics = async () => Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map((m) => [m.name, m.value]))
  await page.goto(`${base}/chat?sid=${ACTIVE_STREAM}`, { waitUntil: 'load' })
  await page.waitForFunction(() => {
    const s = window.__kcStore?.getState()
    return s && s.dashboard.slots.length > 0 && s.chat.messages.length > 0 && s.dashboard.status != null
  }, null, { timeout: 30000 })
  if (!ws) throw new Error('the dashboard never opened its websocket')
  // The client reconnects a socket that is quiet for 20 s, so the status frame
  // keeps the gateway's 5 s cadence (see bench-render.mjs).
  let uptime = 120
  const status = () => ws.send(JSON.stringify({ type: 'dashboard', data: { sessions: world.slots.length, crons: 0, lessons: 0, uptime: (uptime += 5), version: '0.5.0' } }))
  status()
  await page.waitForTimeout(SETTLE_MS)
  const input = page.locator('[data-composer-input]').first()
  await input.click()

  if (CPU > 1) await cdp.send('Emulation.setCPUThrottlingRate', { rate: CPU })
  if (args.cpuprofile) { await cdp.send('Profiler.enable'); await cdp.send('Profiler.setSamplingInterval', { interval: 200 }); await cdp.send('Profiler.start') }
  const m0 = await metrics()
  const t0Page = await page.evaluate(() => { if (window.__perf) window.__perf.counting = true; return performance.now() })
  let clock = Date.now()
  const plan = proseAnswer(ACTIVE_STREAM, () => (clock += 100))
  const t0 = Date.now()
  // Both loops are paced from the wall clock, so a late tick or key does not
  // push every later one back.
  const held = []
  const streamLoop = (async () => {
    for (let i = 0; i < TICKS; i++) {
      if (i % 50 === 0) status()
      if (STREAM) held.push(...plan.next().value)
      if ((i + 1) % BURST === 0 || i === TICKS - 1) for (const f of held.splice(0)) ws.send(f)
      await sleepUntil(t0 + (i + 1) * 100)
    }
  })()
  let typed = 0
  const typeLoop = (async () => {
    const end = t0 + TICKS * 100 - 500
    for (let k = 0; CPS > 0 && Date.now() < end; k++) {
      const ch = TEXT[k % TEXT.length]
      await page.keyboard.press(ch === ' ' ? 'Space' : ch)
      typed++
      await sleepUntil(t0 + ((k + 1) * 1000) / CPS)
    }
  })()
  await Promise.all([streamLoop, typeLoop])
  const t1Page = await page.evaluate(() => performance.now())
  const m1 = await metrics()
  if (args.cpuprofile) writeFileSync(resolve(String(args.cpuprofile)), JSON.stringify((await cdp.send('Profiler.stop')).profile))
  if (CPU > 1) await cdp.send('Emulation.setCPUThrottlingRate', { rate: 1 })
  await page.waitForTimeout(1000)
  const measured = await page.evaluate(() => {
    const P = window.__perf
    if (P) P.counting = false
    const n = (c) => P?.comp[c]?.n ?? 0
    return {
      keyEvents: window.__keyEvents,
      probe: P ? { commits: P.commits, renders: P.renders, chatInput: n('ChatInput'), assistant: n('AssistantMessage'), why: P.why } : null,
    }
  })
  const chars = await input.evaluate((el) => (el.value ?? el.textContent ?? '').length)
  if (STREAM) ws.send(doneFrame(ACTIVE_STREAM))
  await ctx.close()
  if (problems.length) throw new Error(`the page reported ${problems.length} error(s), first: ${problems[0]}`)
  if (chars < typed * 0.9) throw new Error(`typed ${typed} keys but the composer holds ${chars} characters`)

  // One interaction per key, timed by its slowest entry. Keydown and keyup
  // carry the key's interactionId; keypress, beforeinput and input carry none
  // and run in the keydown's task, which its entry already covers.
  const byId = new Map()
  for (const e of measured.keyEvents) {
    if (e.start < t0Page || e.start > t1Page) continue
    const cur = byId.get(e.id)
    if (!cur || e.duration > cur.duration) byId.set(e.id, e)
  }
  const fast = Array(Math.max(0, typed - byId.size)).fill(0)
  const durations = [...[...byId.values()].map((e) => e.duration), ...fast].sort((a, b) => a - b)
  const delays = [...[...byId.values()].map((e) => e.delay), ...fast].sort((a, b) => a - b)
  // Main-thread time over the window, by kind. Under a throttle these are
  // throttled milliseconds: TaskMs near the window's length is a saturated thread.
  const busy = (k) => Math.round(((m1[k] ?? 0) - (m0[k] ?? 0)) * 1000)
  const res = {
    typed,
    p50: pct(durations, 0.5), p75: pct(durations, 0.75), p95: pct(durations, 0.95), max: durations[durations.length - 1] ?? 0,
    over50: durations.filter((d) => d > 50).length, over100: durations.filter((d) => d > 100).length,
    delayP75: Math.round(pct(delays, 0.75)), delayP95: Math.round(pct(delays, 0.95)),
    scriptMs: busy(METRICS[0]), layoutMs: busy(METRICS[1]), styleMs: busy(METRICS[2]), taskMs: busy(METRICS[3]),
  }
  if (measured.probe) {
    const p = measured.probe
    Object.assign(res, { commits: p.commits, renders: p.renders, chatInputPerKey: +(p.chatInput / Math.max(1, typed)).toFixed(2), assistantRenders: p.assistant })
  }
  return { res, why: measured.probe?.why ?? null }
}

const { srv, base } = await serveDist(PROFILING_DIST)
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined })
const runs = []
const whys = []
try {
  for (let r = 1; r <= RUNS; r++) {
    const { res, why } = await runOnce(browser, base)
    runs.push(res)
    whys.push(why)
    console.log(`[r${r}] ${Object.entries(res).map(([k, v]) => `${k}=${v}`).join(' ')}`)
  }
} finally {
  await browser.close()
  srv.close()
}
const med = Object.fromEntries(Object.keys(runs[0]).map((k) => [k, median(runs.map((x) => x[k]))]))
const report = { viewport: VIEWPORT, cpu: CPU, ticks: TICKS, cps: CPS, stream: STREAM, burst: BURST, chatConfig: CHAT_CONFIG, chromium: browser.version(), runs, median: med, why: whys }
writeFileSync(join(OUT, 'bench-typing.json'), JSON.stringify(report, null, 2))
console.log(`\nmedian over ${RUNS} run(s): ${Object.entries(med).map(([k, v]) => `${k}=${v}`).join(' ')}`)
console.log(`report: ${join(OUT, 'bench-typing.json')}`)
