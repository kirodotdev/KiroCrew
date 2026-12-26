import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// framer-motion's animate, held: a number animation hands the test its onUpdate and
// settles only when the test says so; an element animation (the count's pop) settles
// at once.
type Run = { onUpdate?: (v: number) => void; settle: () => void; stopped: boolean }
const runs: Run[] = []
vi.mock('framer-motion', () => ({
  animate: (_from: unknown, _to: unknown, opts?: { onUpdate?: (v: number) => void }) => {
    let settle = () => {}
    const p = new Promise<void>(r => { settle = r }) as Promise<void> & { stop: () => void }
    const run: Run = { onUpdate: opts?.onUpdate, settle, stopped: false }
    p.stop = () => { run.stopped = true }
    if (typeof _from !== 'number') settle()
    runs.push(run)
    return p
  },
}))

const { launchFlight } = await import('./flightLayer')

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

/** Let the settled animation's `then` handlers run (microtasks only, no timer). */
const settled = async () => { for (let i = 0; i < 4; i++) await Promise.resolve() }

function place(el: HTMLElement, left: number, top: number) {
  el.getBoundingClientRect = () => ({ left, top, width: 200, height: 80, right: left + 200, bottom: top + 80, x: left, y: top, toJSON: () => ({}) })
}

describe('the answered card\'s flight', () => {
  let ctx: CanvasRenderingContext2D
  beforeEach(() => {
    ctx = fakeContext()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => ctx as never)
  })
  afterEach(() => {
    runs.length = 0
    vi.restoreAllMocks()
    document.body.replaceChildren()
  })

  function launch(late: boolean, onDone = vi.fn()) {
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
    const handle = launchFlight({ card, target: () => count, palette, late, onDone })
    return { card, count, handle, onDone }
  }

  it.each([false, true])('flies an inert copy over the page, lands, and cleans up (late=%s)', async (late) => {
    const { card, onDone } = launch(late)
    const layer = document.querySelector('[data-testid="decision-flight"]') as HTMLElement
    expect(layer.getAttribute('aria-hidden')).toBe('true')
    expect(card.style.visibility).toBe('hidden')
    const copy = layer.querySelector('[data-testid="decision-flight-card"]')!.firstElementChild as HTMLElement
    expect(copy.inert).toBe(true)
    expect(copy.querySelector('[id]')).toBeNull()
    expect(copy.hasAttribute('data-testid')).toBe(false)
    // The row cut the lifted card's own ring and shadow; its flying copy draws them again.
    expect((copy.querySelector('[data-card-cover]') as HTMLElement).style.clipPath).toBe('')
    expect((card.querySelector('[data-card-cover]') as HTMLElement).style.clipPath).not.toBe('')

    const flight = runs[0]
    for (const u of [0, 0.2, 0.5, 0.8, 1]) flight.onUpdate!(u)
    const wrap = layer.querySelector('[data-testid="decision-flight-card"]') as HTMLElement
    expect(wrap.style.transform).toMatch(/^translate\(/)
    expect((ctx as unknown as { calls: string[] }).calls).toContain('stroke')

    flight.settle()
    await settled()
    // Landed: the card's copy is gone, the count popped, and the burst draws.
    expect(layer.querySelector('[data-testid="decision-flight-card"]')).toBeNull()
    const burst = runs[runs.length - 1]
    for (const b of [0, 0.1, 0.3, 0.6, 1]) burst.onUpdate!(b)
    expect((ctx as unknown as { calls: string[] }).calls).toContain('arc')
    expect(onDone).not.toHaveBeenCalled()
    burst.settle()
    await settled()
    expect(document.querySelector('[data-testid="decision-flight"]')).toBeNull()
    expect(onDone).toHaveBeenCalledTimes(1)
  })

  it('a cancel mid-flight removes the layer once and never lands', async () => {
    const { handle, onDone } = launch(false)
    runs[0].onUpdate!(0.4)
    handle.cancel()
    handle.cancel()
    expect(runs[0].stopped).toBe(true)
    expect(document.querySelector('[data-testid="decision-flight"]')).toBeNull()
    runs[0].settle()
    await settled()
    // The settle after a cancel starts no burst.
    expect(runs).toHaveLength(1)
    expect(onDone).toHaveBeenCalledTimes(1)
  })
})
