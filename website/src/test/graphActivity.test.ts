import { describe, expect, it, vi } from 'vitest'
import { ACTIVITY_GLSL } from '../../scripts/cosmos-graph-activity.mjs'
import { byCluster, spread, lightAt, lightEnd, flashAt, afterglow, SPREAD_MS, STRIKE_MS, FADE_MS, TOTAL_MS } from '../pages/overview/memoryGraph/graphActivity'
import { ActivityRunner, STEP_MARKS, type RunnerDeps } from '../pages/overview/memoryGraph/graphActivityRunner'
import { SEARCH_PULSE_MS, SEARCH_RISE_MS, SEARCH_SPREAD_MS } from '../pages/overview/memoryGraph/graphSearchLight'
const items = [{ id: 'a', x: 0, y: 0, cluster: 0 }, { id: 'b', x: 1, y: 0, cluster: 0 }, { id: 'c', x: 2, y: 0, cluster: 0 }, { id: 'd', x: 3, y: 0, cluster: 1 }]
const input = { hit: 0, now: 0, items, members: byCluster(items) }
describe('one outward activation, flashed then faded together', () => {
  it('overshoots once and has exactly two weaker brightness re-strikes', () => {
    expect(flashAt(-1)).toBe(0)
    expect(flashAt(20)).toBeGreaterThan(0.95)
    expect(flashAt(40)).toBeGreaterThan(1.08)
    expect(flashAt(60)).toBe(1)
    expect(flashAt(100)).toBe(0.22)
    expect(flashAt(140)).toBeCloseTo(0.72)
    expect(flashAt(200)).toBe(0.18)
    expect(flashAt(240)).toBeCloseTo(0.5)
    expect(flashAt(320)).toBeCloseTo(0.25)
    expect(flashAt(3320)).toBe(0)
    expect([SPREAD_MS, STRIKE_MS, FADE_MS, TOTAL_MS]).toEqual([200, 320, 3000, 3520])
  })
  it('shares a fast radial spread and three-second exponential afterglow', () => {
    const result = spread(input), lights = [...result.lights.values()]
    expect([...result.lights.keys()]).toEqual([0, 1, 2])
    expect(lights.map(l => l.at)).toEqual([0, 60, 120])
    expect(lightAt(lights[0], 0)).toBeCloseTo(0.999)
    expect(lightAt(lights[0], -1)).toBe(0)
    expect(lightAt(lights[1], 40)).toBe(0)
    expect(lightAt(lights[1], 100)).toBeGreaterThan(0)
    expect(lightAt(lights[2], 100)).toBe(0)
    expect(lights.map(l => lightAt(l, 200))).toEqual([0.999, 0.999, 0.999])
    for (const dt of [0, 200, 500, 1000, 1500, 2400, 3000]) {
      const values = lights.map(l => lightAt(l, 520 + dt))
      expect(values[0]).toBeCloseTo(0.999 * afterglow(dt / 3000))
      expect(values[1]).toBeCloseTo(values[0]); expect(values[2]).toBeCloseTo(values[0])
    }
    expect(afterglow(0.5)).toBeCloseTo(0.2227)
    expect(new Set(lights.map(lightEnd))).toEqual(new Set([3520]))
    expect(result.end).toBe(3520)
  })
  it('keeps the immediate seed compact', () => {
    const dense = Array.from({ length: 100 }, (_, i) => ({ x: i, y: 0, cluster: 0 }))
    const result = spread({ hit: 0, now: 0, items: dense, members: byCluster(dense) })
    expect([...result.lights.values()].filter(l => l.instant)).toHaveLength(5)
    expect([...result.lights.values()].filter(l => lightAt(l, 0) > 0)).toHaveLength(5)
  })
  it('lights every mark of each cluster a session start names, as a recall does', () => {
    let tick: FrameRequestCallback = () => {}
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { tick = cb; return 1 })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const upload = vi.fn()
    const store = [...items, { id: 'e', x: 4, y: 0, cluster: 1 }, { id: 'f', x: 9, y: 9, cluster: 2 }]
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: vi.fn() }),
      shown: () => ({ items: store }),
      dark: () => false, movedAt: () => -1000, now: () => 0,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      runner.push({ store: '', kind: 'session_start', ids: ['a', 'c', 'd'], ts: 0 })
      tick(0)
      const lit = [...upload.mock.calls[0][0]].map((at, i) => at >= 0 ? store[i].id : null).filter(Boolean)
      expect(lit).toEqual(['a', 'b', 'c', 'd', 'e'])
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('lights a topic from the first id it draws when a kind filter hides the one named before it', () => {
    let tick: FrameRequestCallback = () => {}
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { tick = cb; return 1 })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const upload = vi.fn()
    // The Facts pill is on: the read's lesson in cluster 0 is not drawn, its fact `b` is.
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: vi.fn() }),
      shown: () => ({ items }),
      dark: () => false, movedAt: () => -1000, now: () => 0,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      runner.push({ store: '', kind: 'recall', ids: ['hidden-lesson', 'c', 'b'], ts: 0 })
      tick(0)
      const at = [...upload.mock.calls[0][0]]
      expect(at.map((t, i) => t >= 0 ? items[i].id : null).filter(Boolean)).toEqual(['a', 'b', 'c'])
      // The first drawn id, `c`, is the origin: it lights first, and `a` (farthest) last.
      expect(at[2]).toBe(0)
      expect(at[1]).toBeGreaterThan(at[2])
      expect(at[0]).toBeGreaterThan(at[1])
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('lights every cluster of a read that names more ids than the old twenty in its first step', () => {
    let tick: FrameRequestCallback = () => {}
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { tick = cb; return 1 })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const upload = vi.fn()
    // 48 ids over 21 clusters of 10 marks each, the shape of a measured session start.
    const store = Array.from({ length: 210 }, (_, i) => ({ id: `m${i}`, x: i, y: 0, cluster: Math.floor(i / 10) }))
    const ids = Array.from({ length: 48 }, (_, i) => `m${(i % 21) * 10 + Math.floor(i / 21)}`)
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: vi.fn() }),
      shown: () => ({ items: store }),
      dark: () => false, movedAt: () => -1000, now: () => 0,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      runner.push({ store: '', kind: 'session_start', ids, ts: 0 })
      runner.push({ store: '', kind: 'recall', ids: ['m0', 'm1'], ts: 0 })
      // One waiting origin per cluster, from both reads.
      expect((runner as unknown as { queue: { size: number } }).queue.size).toBe(21)
      tick(0)
      expect(upload).toHaveBeenCalledTimes(1)
      expect([...upload.mock.calls[0][0]].filter(at => at >= 0)).toHaveLength(210)
      expect((runner as unknown as { queue: { size: number } }).queue.size).toBe(0)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('starts a read over every cluster of a large store over a few steps, dropping none', () => {
    let tick: FrameRequestCallback = () => {}
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { tick = cb; return 1 })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const upload = vi.fn()
    const store = Array.from({ length: 30000 }, (_, i) => ({ id: `m${i}`, x: i % 100, y: 0, cluster: Math.floor(i / 1000) }))
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: vi.fn() }),
      shown: () => ({ items: store }),
      dark: () => false, movedAt: () => -1000, now: () => 0,
    } as unknown as RunnerDeps)
    const lit = (call: number) => [...upload.mock.calls[call][0]].filter(at => at >= 0).length
    try {
      runner.setRunning(true)
      runner.push({ store: '', kind: 'session_start', ids: Array.from({ length: 30 }, (_, c) => `m${c * 1000}`), ts: 0 })
      tick(0)
      expect(lit(0)).toBe(STEP_MARKS)
      for (let i = 0; i < 10 && (runner as unknown as { queue: { size: number } }).queue.size; i++) tick(16 * (i + 1))
      expect(lit(upload.mock.calls.length - 1)).toBe(30000)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('uploads once for 23k points and requests only one draw per active step', () => {
    let now = 0, tick: FrameRequestCallback = () => {}
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { tick = cb; return 1 })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const upload = vi.fn(), render = vi.fn()
    const store = [...items, ...Array.from({ length: 23006 }, (_, i) => ({ id: `other${i}`, x: i, y: 10, cluster: 1 }))]
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: render }),
      shown: () => ({ items: store }),
      dark: () => false, movedAt: () => -1000, now: () => now,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      runner.push({ store: '', kind: 'recall', ids: ['a', 'b'], ts: 0 })
      tick(0)
      expect(upload).toHaveBeenCalledTimes(1)
      expect(upload.mock.calls[0][0]).toHaveLength(23010)
      expect([...upload.mock.calls[0][0]].slice(0, 4)).toEqual([0, 60, 120, -1])
      for (now = 20; now <= 3300; now += 20) { const before = render.mock.calls.length; tick(now); expect(render.mock.calls.length - before).toBe(1) }
      expect(upload).toHaveBeenCalledTimes(1)
      runner.push({ store: '', kind: 'recall', ids: ['a'], ts: 4 })
      now = 3320; tick(now)
      expect(upload).toHaveBeenCalledTimes(2)
      expect(upload.mock.calls[1][0][0]).toBe(3320)
      runner.setRunning(false)
      expect(runner.uniforms.light[2]).toBe(0)
      const stopped = render.mock.calls.length
      now = 3340; tick(now)
      expect(render).toHaveBeenCalledTimes(stopped)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('asks for no frame while nothing is lit, and stops asking once the last light has faded', () => {
    let now = 0
    const frames: FrameRequestCallback[] = []
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { frames.push(cb); return frames.length })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const upload = vi.fn(), render = vi.fn()
    const store = Array.from({ length: 23010 }, (_, i) => ({ id: `m${i}`, x: i, y: 0, cluster: i % 200 }))
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: render }),
      shown: () => ({ items: store }),
      dark: () => false, movedAt: () => -1000, now: () => now,
    } as unknown as RunnerDeps)
    const runFrames = () => { const due = frames.splice(0); for (const cb of due) cb(now) }
    try {
      // An idle graph does not move: no frame, no draw, no upload.
      runner.setRunning(true)
      expect(frames).toHaveLength(0)
      expect(runner.uniforms.clock[2]).toBe(0)
      // A recall lights marks: cosmos.gl draws every frame until they fade.
      runner.push({ store: '', kind: 'recall', ids: ['m5'], ts: 0 })
      runFrames()
      expect(upload).toHaveBeenCalledTimes(1)
      for (let i = 0; i < 400 && frames.length; i++) { now += 16; runFrames() }
      expect(frames).toHaveLength(0)
      const draws = render.mock.calls.length
      expect(draws).toBeGreaterThan(1)
      now += 5000; runFrames()
      expect(render).toHaveBeenCalledTimes(draws)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('remaps retained lights by memory id without restarting arrival or hold, then clears on reset', () => {
    let now = 0, tick: FrameRequestCallback = () => {}
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { tick = cb; return 1 })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const upload = vi.fn(), render = vi.fn()
    let shown = items
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: render }),
      shown: () => ({ items: shown }),
      dark: () => false, movedAt: () => -1000, now: () => now,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      runner.push({ store: '', kind: 'recall', ids: ['a'], ts: 0 })
      tick(now)
      const [at, hold] = upload.mock.calls[0]
      now = 300
      shown = [items[2], items[3], items[1]]
      runner.remap(items)
      expect([...upload.mock.calls[1][0]]).toEqual([at[2], -1, at[1]])
      expect([...upload.mock.calls[1][1]]).toEqual([hold[2], 0, hold[1]])
      tick(now)
      expect(upload).toHaveBeenCalledTimes(2)
      // Newly received hits use the new indices too.
      runner.push({ store: '', kind: 'session_start', ids: ['d'], ts: 1 })
      now = 400; tick(now)
      expect(upload.mock.calls[2][0][1]).toBe(400)
      runner.reset()
      expect([...upload.mock.calls[3][0]]).toEqual([-1, -1, -1])
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('ends a search that was leaving when the runner stops, instead of keeping it lit', () => {
    let now = 0
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => 1)
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const upload = vi.fn()
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: vi.fn() }),
      shown: () => ({ items }),
      dark: () => false, movedAt: () => -1000, now: () => now,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      runner.setSearch([{ id: 'b', cluster: 0, score: 1 }])
      now = 2000
      // Cleared, then the tab hides during the exit.
      runner.setSearch(null)
      runner.setRunning(false)
      expect(runner.searching).toBe(false)
      expect(runner.uniforms.search[1]).toBe(0)
      expect([...upload.mock.lastCall![0]]).toEqual([-1, -1, -1, -1])
      // A search still held when the runner stops shows its end state.
      runner.setRunning(true)
      runner.setSearch([{ id: 'b', cluster: 0, score: 1 }])
      runner.setRunning(false)
      expect(runner.searching).toBe(true)
      expect(runner.uniforms.search[1]).toBe(2)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('keeps a lit search as it is when the same answer comes back, and plans a new one for new hits', () => {
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => 1)
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    let now = 0
    const uploads: number[][] = []
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: (at: Float32Array) => { uploads.push([...at]) }, requestRender: vi.fn() }),
      shown: () => ({ items }),
      dark: () => false, movedAt: () => -1000, now: () => now,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      runner.setSearch([{ id: 'b', cluster: 0, score: 1 }, { id: 'd', cluster: 1, score: 0.5 }])
      const started = runner.uniforms.search[0]
      const lit = uploads.at(-1)
      now = 5000
      // A re-run after a placement answers the same: nothing starts over.
      runner.setSearch([{ id: 'b', cluster: 0, score: 1 }, { id: 'd', cluster: 1, score: 0.5 }])
      expect(runner.uniforms.search[0]).toBe(started)
      expect(uploads.at(-1)).toEqual(lit)
      // Another answer is planned again.
      runner.setSearch([{ id: 'b', cluster: 0, score: 1 }])
      expect(runner.uniforms.search[0]).toBe(5000)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('sends a lit search again once the canvas holds the marks of a new drawn set', () => {
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => 1)
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    // The canvas takes buffers only for the point count it holds, as cosmos.gl does.
    let points = items.length
    const accepted: number[][] = []
    const upload = vi.fn((at: Float32Array) => { if (at.length === points) accepted.push([...at]) })
    let shown: { items: unknown[] } = { items }
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: vi.fn() }),
      shown: () => shown,
      dark: () => false, movedAt: () => -1000, now: () => 0,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      runner.setSearch([{ id: 'd', cluster: 1, score: 1 }])
      expect(accepted.at(-1)![3]).toBeGreaterThanOrEqual(0)
      // Zoomed in: the drawn set becomes two memories before the canvas has their points.
      shown = { items: [items[2], items[3]] }
      runner.reset()
      points = 2
      runner.refit()
      // The hit lights at its new index; the other memory does not.
      expect(accepted.at(-1)).toHaveLength(2)
      expect(accepted.at(-1)![0]).toBe(-1)
      expect(accepted.at(-1)![1]).toBeGreaterThanOrEqual(0)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('draws the points once more after the last hit pulse ends, then asks for no frame', () => {
    let now = 0
    const frames: FrameRequestCallback[] = []
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { frames.push(cb); return frames.length })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const draws: number[] = []
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: () => true, requestRender: () => { draws.push(now) } }),
      shown: () => ({ items }),
      dark: () => false, movedAt: () => -1000, now: () => now,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      // Two hits: the second arrives at the end of the spread and pulses last.
      runner.setSearch([{ id: 'a', cluster: 0, score: 1 }, { id: 'b', cluster: 0, score: 0.5 }])
      while (now < 3000) { now += 16; for (const cb of frames.splice(0)) cb(now) }
      const pulseEnd = SEARCH_SPREAD_MS + SEARCH_RISE_MS / 2 + SEARCH_PULSE_MS
      expect(Math.max(...draws)).toBeGreaterThanOrEqual(pulseEnd)
      expect(Math.max(...draws)).toBeLessThan(pulseEnd + 2 * 16)
      // A held search is still: once it has settled no frame is left asked for.
      expect(frames).toHaveLength(0)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('sends a lit search again a frame later when the canvas refuses it before its new points land', () => {
    const frames: FrameRequestCallback[] = []
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { frames.push(cb); return frames.length })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    // cosmos.gl's count moves to the new marks only at its next draw.
    let landed = false
    const accepted: number[][] = []
    const upload = vi.fn((at: Float32Array) => { if (!landed) return false; accepted.push([...at]); return true })
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: upload, requestRender: vi.fn() }),
      shown: () => ({ items }),
      dark: () => false, movedAt: () => -1000, now: () => 0,
    } as unknown as RunnerDeps)
    try {
      runner.setSearch([{ id: 'c', cluster: 0, score: 1 }])
      expect(accepted).toHaveLength(0)
      landed = true
      for (const cb of frames.splice(0)) cb(16)
      expect(accepted).toHaveLength(1)
      expect(accepted[0][2]).toBeGreaterThanOrEqual(0)
      expect(accepted[0][0]).toBe(-1)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('lights no recall while a search holds', () => {
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => 1)
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: () => true, requestRender: vi.fn() }),
      shown: () => ({ items }),
      dark: () => false, movedAt: () => -1000, now: () => 0,
    } as unknown as RunnerDeps)
    try {
      runner.setRunning(true)
      runner.setSearch([{ id: 'a', cluster: 0, score: 1 }])
      runner.push({ store: '', kind: 'recall', ids: ['b'], ts: 1 })
      expect(runner.searching).toBe(true)
      expect((runner as unknown as { queue: { size: number } }).queue.size).toBe(0)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('drops a pushed id that is not in the drawn picture, such as a forgotten memory', () => {
    const now = 0
    const frames: FrameRequestCallback[] = []
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { frames.push(cb); return frames.length })
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    const runner = new ActivityRunner({
      graph: () => ({ setPointActivity: () => true, requestRender: vi.fn() }),
      shown: () => ({ items }),
      dark: () => false, movedAt: () => -1000, now: () => now,
    } as unknown as RunnerDeps)
    const runFrames = () => { const due = frames.splice(0); for (const cb of due) cb(now) }
    try {
      runner.setRunning(true)
      runner.push({ store: '', kind: 'recall', ids: ['gone'], ts: 0 })
      const lights = () => (runner as unknown as { lights: Map<number, unknown> }).lights
      runFrames()
      expect(lights().size).toBe(0)
      // A drawn id in the same kind of event still lights.
      runner.push({ store: '', kind: 'recall', ids: ['a'], ts: 1 })
      runFrames()
      expect(lights().size).toBeGreaterThan(0)
    } finally { runner.dispose(); raf.mockRestore(); cancel.mockRestore() }
  })
  it('retains hue, overshoot and exponential decay without overlay geometry', () => {
    expect(ACTIVITY_GLSL).toContain('age - riseMs - hold')
    expect(ACTIVITY_GLSL).toContain('imageSize < 0.0 ? step(0.0, age)')
    expect(ACTIVITY_GLSL).toContain('float lightness = (high + low) * 0.5')
    expect(ACTIVITY_GLSL).toContain('vec3(lightness) + chroma * (hue - 0.5)')
    expect(ACTIVITY_GLSL).toContain('(exp(-2.5 * fade) - exp(-2.5)) / (1.0 - exp(-2.5))')
    expect(ACTIVITY_GLSL).toContain('2.70158 * p * p * p + 1.70158 * p * p')
    expect(ACTIVITY_GLSL).toContain('0.36 * sizeFlash')
    expect(ACTIVITY_GLSL).not.toContain('wave')
    expect(ACTIVITY_GLSL).not.toContain('kcBloom')
  })
})
