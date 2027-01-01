import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SIDEBAR_MS } from '../../utils/sidebarMotion'
import { BURST_MS, DECLINE_OUT_MS, FLIGHT_MS } from './constants'
import { computerPace } from './pace'

// The count's pop is framer-motion's: here it is over at once.
vi.mock('framer-motion', async (importOriginal) => ({
  ...(await importOriginal<typeof import('framer-motion')>()),
  animate: () => Object.assign(Promise.resolve(), { stop: () => {} }),
}))

const { fadeAway, launchFlight } = await import('./flightLayer')

/** A way the browser would run by itself, held: the test says how far it is. */
interface Way { el: Element; frames: Keyframe[]; currentTime: number; duration: number; effect: { setKeyframes: (f: Keyframe[]) => void } }
const ways: Way[] = []
const FRAME = 16
/** The next frame, with every way *u* of its time on. */
const at = (u: number) => {
  for (const w of ways) w.currentTime = u * w.duration
  vi.advanceTimersByTime(FRAME)
}

const palette = {
  main: [240, 80, 80], neighbour: [200, 120, 60], contrast: [20, 20, 20],
  highlight: [255, 220, 120], countFg: [10, 10, 10], glint: [255, 255, 255],
} as const

/** A 2D context that takes every call, so the drawing code runs in jsdom. */
function fakeContext(): CanvasRenderingContext2D {
  const calls: string[] = []
  return new Proxy({ calls } as unknown as CanvasRenderingContext2D, {
    get: (target, key) => {
      if (key === 'calls') return calls
      if (key === 'createRadialGradient') return () => ({ addColorStop: () => {} })
      if (key in target) return (target as unknown as Record<string | symbol, unknown>)[key]
      return (..._args: unknown[]) => { calls.push(String(key)) }
    },
    set: (target, key, value) => { (target as unknown as Record<string | symbol, unknown>)[key] = value; return true },
  })
}

function place(el: HTMLElement, left: number, top: number) {
  el.getBoundingClientRect = () => ({ left, top, width: 200, height: 80, right: left + 200, bottom: top + 80, x: left, y: top, toJSON: () => ({}) })
}
const layerNow = () => document.querySelector<HTMLElement>('[data-testid="decision-flight"]')
const cardNow = () => document.querySelector<HTMLElement>('[data-testid="decision-flight-card"]')

describe('the answered card\'s flight', () => {
  let ctx: CanvasRenderingContext2D
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
    ctx = fakeContext()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => ctx as never)
    Element.prototype.animate = function (this: Element, frames: Keyframe[], o: KeyframeAnimationOptions) {
      const w: Way = { el: this, frames, currentTime: 0, duration: Number(o.duration), effect: { setKeyframes: f => { w.frames = f } } }
      ways.push(w)
      return w as unknown as Animation
    } as never
  })
  afterEach(() => {
    delete (Element.prototype as { animate?: unknown }).animate
    ways.length = 0
    vi.useRealTimers()
    vi.restoreAllMocks()
    document.body.replaceChildren()
  })

  function launch(late: boolean, onDone = vi.fn(), behind?: () => Element | null) {
    const card = document.createElement('div')
    card.id = 'card-1'
    card.dataset.testid = 'tray-card'
    const inner = document.createElement('span')
    inner.id = 'inner'
    inner.textContent = 'Which page?'
    const cover = document.createElement('div')
    cover.dataset.cardCover = ''
    cover.style.clipPath = 'inset(0px round 14px)'
    card.append(inner, cover)
    place(card, 300, 600)
    const count = document.createElement('span')
    place(count, 40, 20)
    document.body.append(card, count)
    const handle = launchFlight({ card, target: () => count, palette, late, behind, onDone })
    return { card, count, handle, onDone }
  }

  it.each([false, true])('flies an inert copy over the page, lands, and cleans up (late=%s)', (late) => {
    const { card, onDone } = launch(late)
    const layer = layerNow()!
    expect(layer.getAttribute('aria-hidden')).toBe('true')
    expect(card.style.visibility).toBe('hidden')
    const copy = cardNow()!.firstElementChild as HTMLElement
    expect(copy.inert).toBe(true)
    expect(copy.querySelector('[id]')).toBeNull()
    expect(copy.hasAttribute('data-testid')).toBe(false)
    // The row cut the lifted card's own ring and shadow; its flying copy draws them again.
    expect((copy.querySelector('[data-card-cover]') as HTMLElement).style.clipPath).toBe('')
    expect((card.querySelector('[data-card-cover]') as HTMLElement).style.clipPath).not.toBe('')

    for (const u of [0, 0.2, 0.5, 0.8]) at(u)
    expect((ctx as unknown as { calls: string[] }).calls).toContain('stroke')
    expect(cardNow()).not.toBeNull()

    at(1)
    // Landed: the card's copy is gone and the burst draws.
    expect(cardNow()).toBeNull()
    vi.advanceTimersByTime(BURST_MS / 2)
    expect((ctx as unknown as { calls: string[] }).calls).toContain('arc')
    expect(onDone).not.toHaveBeenCalled()
    vi.advanceTimersByTime(BURST_MS)
    expect(layerNow()).toBeNull()
    expect(onDone).toHaveBeenCalledTimes(1)
  })

  it('gives the browser the whole way at the take-off, so a busy page does not hold the card up', () => {
    launch(false)
    const [way] = ways
    expect(way.el).toBe(cardNow())
    expect(way.duration).toBe(FLIGHT_MS)
    expect(way.frames[0]).toEqual({ transform: 'translate(0.00px, 0.00px) rotate(0.00deg) scale(1.0000)', opacity: 1 })
    // From the card's middle (400, 640) to the count's (140, 60).
    expect(way.frames.at(-1)!.transform).toMatch(/^translate\(-260\.00px, -580\.00px\)/)
    expect(way.frames.at(-1)!.opacity).toBe(0)
    const first = way.frames
    for (const u of [0.1, 0.4, 0.9]) at(u)
    // Nothing of the card is written frame by frame, and a count that stands still leaves the way as it was.
    expect(cardNow()!.style.transform).toBe('')
    expect(way.frames).toBe(first)
  })

  it('goes to where the count is by then when the tray moves it', () => {
    const { count } = launch(true)
    at(0.2)
    place(count, 230, 20)
    at(0.3)
    expect(ways[0].frames.at(-1)!.transform).toMatch(/^translate\(-70\.00px, -580\.00px\)/)
  })

  it('draws on no more of the window than the trail passes, and at the landing the fireworks', () => {
    vi.stubGlobal('innerWidth', 1440)
    vi.stubGlobal('innerHeight', 900)
    launch(false)
    const cv = layerNow()!.querySelector('canvas')!
    const box = () => { const [l, t, w, h] = [cv.style.left, cv.style.top, cv.style.width, cv.style.height].map(parseFloat); return { l, t, r: l + w, b: t + h, w, h } }
    const trail = box()
    expect(trail.w * trail.h).toBeLessThan(0.35 * 1440 * 900)
    // The card's middle and the count's are both on it.
    expect(trail.l).toBeLessThan(140)
    expect(trail.r).toBeGreaterThan(400)
    expect(trail.t).toBeLessThan(60)
    expect(trail.b).toBeGreaterThan(640)
    at(1)
    const land = box()
    expect(land).toMatchObject({ l: 0, t: 0 })
    expect(land.r).toBeGreaterThanOrEqual(140 + 145)
    expect(land.b).toBeGreaterThanOrEqual(60 + 232)
    vi.unstubAllGlobals()
  })

  it('draws its trail and stars behind the card that opens next, wherever that is by then, and the landing over all', () => {
    const next = document.createElement('article')
    launch(false, vi.fn(), () => next)
    const calls = (ctx as unknown as { calls: string[] }).calls, rect = vi.fn()
    ;(ctx as unknown as { rect: unknown }).rect = rect
    /** What is drawn in a frame, with and without the next card cut out. */
    const drawn = (frame: () => void) => {
      calls.length = 0
      frame()
      const from = calls.indexOf('clip'), to = calls.indexOf('restore')
      return { cut: from < 0 ? [] : calls.slice(from, to), free: from < 0 ? calls : [...calls.slice(0, from), ...calls.slice(to)] }
    }
    for (const left of [180, 40]) {
      place(next, left, 500)
      const f = drawn(() => at(0.5))
      expect(rect).toHaveBeenLastCalledWith(left - 1, 499, 202, 82)
      expect(f.cut).toContain('stroke')
      expect(f.cut).toContain('fill')
      expect(f.free).not.toContain('stroke')
      expect(f.free).not.toContain('fill')
    }
    at(1)
    const f = drawn(() => vi.advanceTimersByTime(FRAME))
    expect(f.cut).toContain('fill')
    expect(f.cut).not.toContain('arc')
    expect(f.free).toContain('arc')
  })

  // The film of 12-27: WebKit showed the landing's first frames at twice their place, on the right of the page.
  it('draws in memory, so WebKit puts each frame where it was drawn', () => {
    launch(false)
    expect(HTMLCanvasElement.prototype.getContext).toHaveBeenCalledWith('2d', { willReadFrequently: true })
  })

  it('on a computer a card left unanswered goes as the row closes its place, as the sidebar does', () => {
    const card = document.createElement('div')
    place(card, 300, 600)
    document.body.append(card)
    fadeAway(card, undefined, computerPace(false))
    expect(ways[0].duration).toBe(SIDEBAR_MS)
    expect(1 - (1 - Number(/scale\(([\d.]+)/.exec(String(ways[0].frames[4].transform))![1])) / 0.1).toBeCloseTo(1 - computerPace(false).curve(0.1), 2)
  })

  it('a card left unanswered shrinks and fades where it stands, with nothing drawn and no landing', () => {
    const card = document.createElement('div'), words = document.createElement('div'), onDone = vi.fn()
    words.dataset.cardLayer = ''
    card.append(words)
    place(card, 300, 600)
    // An open card: it stands over the page, so its words go before its frame does.
    Object.defineProperty(card, 'offsetHeight', { value: 400 })
    document.body.append(card)
    fadeAway(card, onDone)
    const [frame, text] = ways
    expect(card.style.visibility).toBe('hidden')
    expect(layerNow()!.querySelector('canvas')).toBeNull()
    expect(frame.el).toBe(cardNow())
    expect(cardNow()!.style.left).toBe('300px')
    expect(frame.duration).toBe(DECLINE_OUT_MS)
    expect(frame.frames[0]).toEqual({ transform: 'scale(1.0000)', opacity: 1 })
    expect(frame.frames.at(-1)).toEqual({ transform: 'scale(0.9000)', opacity: 0 })
    expect(text.el).toBe(cardNow()!.querySelector('[data-card-layer]'))
    const gone = text.frames.findIndex(f => f.opacity === 0)
    expect(gone).toBeGreaterThan(0)
    expect(frame.frames[gone - 1].opacity).toBe(1)
    at(0.9)
    expect(layerNow()).not.toBeNull()
    at(1)
    expect(layerNow()).toBeNull()
    expect(ways).toHaveLength(2)
    expect(onDone).toHaveBeenCalledTimes(1)
  })

  it('a cancel mid-flight removes the layer once and never lands', () => {
    const { handle, onDone } = launch(false)
    at(0.4)
    handle.cancel()
    handle.cancel()
    expect(layerNow()).toBeNull()
    const calls = (ctx as unknown as { calls: string[] }).calls
    calls.length = 0
    at(1)
    vi.advanceTimersByTime(BURST_MS)
    // Nothing is drawn after a cancel.
    expect(calls).toEqual([])
    expect(onDone).toHaveBeenCalledTimes(1)
  })
})
