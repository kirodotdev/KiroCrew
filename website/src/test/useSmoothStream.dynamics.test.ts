/**
 * useSmoothStream dynamics: the constant-latency controller.
 *
 * The reveal aims to trail the live edge by ~LAG_SECS of text (rate = backlog /
 * lag, slew-limited). These tests drive the rAF loop with a manual, deterministic
 * frame pump and pin the two properties the redesign exists for:
 *
 *  1. NO STARVATION: during a short gap in the incoming stream (shorter than the
 *     standing lag) the reveal keeps flowing instead of freezing at the live
 *     edge. A design that reveals straight to the edge freezes, then surges on
 *     the next burst — the freeze→surge cycle users perceive as "text showing
 *     up in chunks".
 *
 *  2. NO SNAPPING: a large single burst mounts over multiple frames as a smooth
 *     ramp (slew-limited rate), never as one giant frame delta.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useSmoothStream } from '../hooks/useSmoothStream'
import { holdStreamingFlushes, releaseStreamingFlushes } from '../lib/streamHold'

// ---- Manual rAF pump ----
let rafQueue: Map<number, FrameRequestCallback>
let rafId: number
let now: number

beforeEach(() => {
  rafQueue = new Map()
  rafId = 0
  now = 0
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    rafQueue.set(++rafId, cb)
    return rafId
  })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { rafQueue.delete(id) })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

/** Advance one frame (16ms by default): run every queued rAF callback at the new timestamp. */
function frame(ms = 16) {
  now += ms
  const cbs = [...rafQueue.values()]
  rafQueue.clear()
  act(() => { cbs.forEach(cb => cb(now)) })
}

const CHARS_PER_FRAME = 4 // ~250 cps steady feed

describe('useSmoothStream constant-latency dynamics', () => {
  it('keeps revealing through a short inter-burst gap (no freeze at the live edge)', () => {
    let content = ''
    const { result, rerender } = renderHook(
      ({ c, s }) => useSmoothStream(c, s, true, 1),
      { initialProps: { c: content, s: true } },
    )

    // Steady feed for 60 frames (~1s) to reach equilibrium: standing backlog of
    // ~LAG_SECS worth of text, reveal rate tracking the input rate. 250 cps is
    // deliberately low: a design with a fixed reveal ceiling (~400 cps)
    // converges onto the live edge and freezes during gaps (this test fails
    // there); the controller instead holds a standing lag.
    for (let i = 0; i < 60; i++) {
      content += 'x'.repeat(CHARS_PER_FRAME)
      rerender({ c: content, s: true })
      frame()
    }
    const atEquilibrium = result.current.length
    expect(atEquilibrium).toBeGreaterThan(0)
    // The controller trails the live edge — there must be a standing backlog.
    expect(atEquilibrium).toBeLessThan(content.length)

    // GAP: the model goes quiet for 10 frames (~160ms, well under the ~400ms
    // standing lag). The reveal must keep advancing in every re-render window
    // (two 16ms frames: the hook re-renders at most ~30 times a second).
    const lens: number[] = [atEquilibrium]
    for (let i = 0; i < 5; i++) {
      frame() // no new content
      frame()
      lens.push(result.current.length)
    }
    for (let i = 1; i < lens.length; i++) {
      expect(lens[i]).toBeGreaterThan(lens[i - 1])
    }
  })

  it('re-renders at most ~30 times a second on a 120 Hz display, and still finishes', () => {
    // Each re-render is a full commit of the message (markdown re-parse, layout,
    // paint), so one on every animation frame keeps the main thread busy most
    // of the time a reply streams, and a 120 Hz display doubles the frames.
    let content = ''
    const { result, rerender } = renderHook(
      ({ c, s }) => useSmoothStream(c, s, true, 1),
      { initialProps: { c: content, s: true } },
    )
    let changes = 0
    let prev = 0
    for (let i = 0; i < 125; i++) { // 125 frames of 8ms = 1s
      content += 'xx' // 250 cps
      rerender({ c: content, s: true })
      frame(8)
      if (result.current.length !== prev) { changes++; prev = result.current.length }
    }
    expect(changes).toBeGreaterThan(20) // still a flowing reveal
    expect(changes).toBeLessThanOrEqual(31)
    rerender({ c: content, s: false })
    for (let i = 0; i < 400 && result.current.length < content.length; i++) frame(8)
    expect(result.current).toBe(content)
  })

  it('re-renders at most ~10 times a second while the stream is held, without falling behind', () => {
    // Typing in the composer holds the stream (lib/streamHold.ts). A key waits
    // behind a reveal commit that is already running, so the reveal steps less
    // often while held. The rate controller is unchanged, so the text trails
    // the live edge by at most one held step more than it does unheld.
    const clock = vi.spyOn(performance, 'now').mockReturnValue(10_000)
    const feed = (held: boolean) => {
      releaseStreamingFlushes()
      let content = ''
      const { result, rerender, unmount } = renderHook(
        ({ c, s }) => useSmoothStream(c, s, true, 1),
        { initialProps: { c: content, s: true } },
      )
      let changes = 0
      let prev = 0
      for (let i = 0; i < 125; i++) { // 125 frames of 8ms = 1s
        if (held) holdStreamingFlushes(250) // a key every 8 ms keeps the hold up
        content += 'xx' // 250 cps
        rerender({ c: content, s: true })
        frame(8)
        if (result.current.length !== prev) { changes++; prev = result.current.length }
      }
      const backlog = content.length - result.current.length
      releaseStreamingFlushes()
      rerender({ c: content, s: false })
      for (let i = 0; i < 400 && result.current.length < content.length; i++) frame(8)
      const finished = result.current === content
      unmount()
      return { changes, backlog, finished }
    }
    try {
      const free = feed(false)
      const held = feed(true)
      expect(free.changes).toBeGreaterThan(20)
      expect(held.changes).toBeGreaterThan(5) // still a flowing reveal
      expect(held.changes).toBeLessThanOrEqual(11)
      // One held step is 100 ms, 25 characters at 250 cps.
      expect(held.backlog - free.backlog).toBeLessThanOrEqual(25)
      expect(held.finished).toBe(true)
    } finally {
      releaseStreamingFlushes()
      clock.mockRestore()
    }
  })

  it('tracks a fast model with bounded, non-growing lag (no runaway backlog)', () => {
    // 500 cps is above a fixed 400 cps reveal ceiling at speed 1 — a hook with
    // that ceiling falls behind at ~100 chars/sec forever. The controller has
    // no ceiling: the rate tracks any input rate and the lag settles at
    // ~LAG_SECS worth of text.
    const fast = 8 // chars per 16ms frame ≈ 500 cps
    let content = ''
    const { result, rerender } = renderHook(
      ({ c, s }) => useSmoothStream(c, s, true, 1),
      { initialProps: { c: content, s: true } },
    )
    let backlogAt2s = 0
    for (let i = 0; i < 250; i++) {
      content += 'x'.repeat(fast)
      rerender({ c: content, s: true })
      frame()
      if (i === 124) backlogAt2s = content.length - result.current.length
    }
    const backlogAt4s = content.length - result.current.length
    // Lag must have settled (not kept growing) and stay near the design target
    // (~0.4s × 500 cps = 200 chars).
    expect(backlogAt4s).toBeLessThan(320)
    expect(backlogAt4s - backlogAt2s).toBeLessThan(60)
  })

  it('ramps a large burst over multiple frames instead of snapping it in', () => {
    let content = ''
    const { result, rerender } = renderHook(
      ({ c, s }) => useSmoothStream(c, s, true, 1),
      { initialProps: { c: content, s: true } },
    )

    // Reach equilibrium on a modest feed.
    for (let i = 0; i < 40; i++) {
      content += 'x'.repeat(CHARS_PER_FRAME)
      rerender({ c: content, s: true })
      frame()
    }

    // One paste-like burst: 600 chars in a single delta.
    const before = result.current.length
    content += 'y'.repeat(600)
    rerender({ c: content, s: true })
    frame()
    const firstDelta = result.current.length - before
    // The slew-limited rate cannot jump: the first frame after the burst must
    // mount only a small slice of it, not the whole block.
    expect(firstDelta).toBeLessThan(120)

    // And the burst must still drain in bounded time (~2s of frames).
    for (let i = 0; i < 125 && result.current.length < content.length - 50; i++) frame()
    expect(result.current.length).toBeGreaterThan(content.length - 60)
  })

  it('caps the reveal speed on a fat cold-start first chunk (no perceptual blur)', () => {
    // A large FIRST chunk (typical after a long thinking/tool phase) would
    // demand backlog/lag = thousands of cps with no ceiling — smooth in the
    // math, a blur to the eye. MAX_CPS bounds the cascade: 600 cps ≈ 10
    // chars/frame at 60fps (a 1000-char burst is under the bounded-drain
    // escape threshold, so the hard ceiling is what applies).
    const { result, rerender } = renderHook(
      ({ c, s }) => useSmoothStream(c, s, true, 1),
      { initialProps: { c: '', s: true } },
    )
    const burst = 'x'.repeat(1000)
    rerender({ c: burst, s: true })

    // Measured per 32ms window (two frames), since the hook re-renders at most
    // ~30 times a second.
    let prev = result.current.length
    let maxWindowDelta = 0
    for (let i = 0; i < 20; i++) {
      frame()
      frame()
      maxWindowDelta = Math.max(maxWindowDelta, result.current.length - prev)
      prev = result.current.length
    }
    // ~20 chars per 32ms ceiling (+ integration slack). Without the cap this
    // reaches 60+ chars per window within the slew window.
    expect(maxWindowDelta).toBeLessThanOrEqual(26)
    // And it is still making brisk progress — the cap is a ceiling, not a crawl.
    expect(result.current.length).toBeGreaterThan(200)
  })

  it('drains the residue smoothly after streaming ends — never snaps it in', () => {
    let content = ''
    const { result, rerender } = renderHook(
      ({ c, s }) => useSmoothStream(c, s, true, 1),
      { initialProps: { c: content, s: true } },
    )
    for (let i = 0; i < 30; i++) {
      content += 'x'.repeat(CHARS_PER_FRAME)
      rerender({ c: content, s: true })
      frame()
    }
    // Stream ends with a standing backlog still unrevealed (the ~LAG_SECS
    // cushion is the controller's design, so this residue ALWAYS exists).
    const atEnd = result.current.length
    expect(atEnd).toBeLessThan(content.length)
    rerender({ c: content, s: false })
    // The streaming→false commit itself must not snap (this discriminates
    // against the unguarded grow-while-not-streaming effect, which pinned to
    // full length the moment the prop flipped).
    expect(result.current.length).toBe(atEnd)

    // The residue drains over MULTIPLE frames, each revealing a bounded slice…
    let prev = atEnd
    let maxFrameDelta = 0
    let framesToDrain = 0
    for (let i = 0; i < 200 && result.current.length < content.length; i++) {
      frame()
      maxFrameDelta = Math.max(maxFrameDelta, result.current.length - prev)
      prev = result.current.length
      framesToDrain++
    }
    // …ending complete, having taken several frames (not one), with no
    // single-frame block dump.
    expect(result.current).toBe(content)
    expect(framesToDrain).toBeGreaterThan(3)
    expect(maxFrameDelta).toBeLessThan(60)
  })

  it('still snaps a variant switch on an idle, fully-drained message', () => {
    let content = ''
    const { result, rerender } = renderHook(
      ({ c, s }) => useSmoothStream(c, s, true, 1),
      { initialProps: { c: content, s: true } },
    )
    for (let i = 0; i < 20; i++) {
      content += 'x'.repeat(CHARS_PER_FRAME)
      rerender({ c: content, s: true })
      frame()
    }
    rerender({ c: content, s: false })
    for (let i = 0; i < 200 && result.current.length < content.length; i++) frame()
    expect(result.current).toBe(content) // fully drained → idle semantics restored

    // Variant switch on the idle message: render instantly, no animation.
    const variant = 'a completely different regenerated answer'
    rerender({ c: variant, s: false })
    expect(result.current).toBe(variant)
  })

  it('wakes the parked loop when streaming resumes, so the reveal never freezes', () => {
    // A liveness flag derived from content growth can drop for one render and
    // come back. The loop parks while it is down; without a wake-up the next
    // text never reveals, and the snap path stands aside because the message
    // is mid-stream again -- the trace sticks at its first words.
    let content = 'To count'
    const { result, rerender } = renderHook(
      ({ c, s }) => useSmoothStream(c, s, true, 1),
      { initialProps: { c: '', s: true } },
    )
    rerender({ c: content, s: true })
    for (let i = 0; i < 100 && result.current.length < content.length; i++) frame()
    expect(result.current).toBe(content)

    rerender({ c: content, s: false })
    frame()
    expect(rafQueue.size).toBe(0) // parked

    content += ' the four-digit numbers with digits summing to twelve'
    rerender({ c: content, s: true })
    for (let i = 0; i < 200 && result.current.length < content.length; i++) frame()
    expect(result.current).toBe(content)
  })
})
