import { assert, describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import userEvent from '@testing-library/user-event'
import { startLaundry as tryStartLaundry, runTweenList, type LaundryText } from './engine'
import { GHOST_MARK, foldLayers, area, type Layer } from './geometry'
import engineSource from './engine.ts?raw'
import geometrySource from './geometry.ts?raw'
import waitGameSource from './WaitGame.tsx?raw'

// A frame queue the test drives by hand, and a clock it moves, so nothing waits on real time.
let queue: FrameRequestCallback[] = []
let clock = 1000
function frames(n = 40, step = 20) {
  for (let i = 0; i < n && queue.length; i++) {
    clock += step
    const run = queue
    queue = []
    for (const cb of run) cb(clock)
  }
}
function stubMotion(reduce: boolean) {
  const motion = Object.assign(new EventTarget(), { matches: reduce, media: '(prefers-reduced-motion: reduce)' })
  vi.stubGlobal('matchMedia', (q: string) => q === motion.media ? motion : Object.assign(new EventTarget(), { matches: false, media: q }))
  return (matches: boolean) => {
    motion.matches = matches
    motion.dispatchEvent(Object.assign(new Event('change'), { matches }))
  }
}

const TEXT: LaundryText = {
  folded: n => `F${n}`, item_basket: 'BASKET', item_table: 'TABLE', item_part_folded: 'PART', item_folded: 'FOLDED',
  placed_table: 'p-table', placed_basket: 'p-basket', placed_pile: 'p-pile', fold_done: 'done', fold_step: 'step',
  fold_first: 'first', table_full: 'full', picked_up: 'up', put_back: 'back', over_basket: 'o-b', over_table: 'o-t',
  over_pile: 'o-p', pile: 'PILE', ghost: 'GHOST', pile_full: 'pile-full', started_over: 'again',
}

function startLaundry(...args: Parameters<typeof tryStartLaundry>) {
  const handle = tryStartLaundry(...args)
  assert.isNotNull(handle)
  return handle
}

function mount() {
  const root = document.createElement('div')
  const part = (tag: string, cls?: string) => { const el = document.createElement(tag); if (cls) el.className = cls; return el }
  root.append(part('canvas'), part('div', 'laundry-keys'), ...['count', 'hud', 'hint', 'toast', 'caption', 'live'].map(c => part('p', `laundry-${c}`)))
  document.body.appendChild(root)
  return root
}

/** Seeded random (mulberry32), so each run plays the same game. */
function seeded(seed: number) {
  let a = seed >>> 0
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296 }
}

function press(b: Element, key: string, repeat = false) { b.dispatchEvent(new KeyboardEvent('keydown', { key, repeat, bubbles: true, cancelable: true })); frames(5) }
function button(root: HTMLElement, ...labels: string[]) {
  return [...root.querySelectorAll('.laundry-keys button')].find(b => labels.includes(b.getAttribute('aria-label') || ''))
}
/** Under reduced motion every move lands at once: basket -> table, fold, pick up, over the pile, drop. */
function stackOne(root: HTMLElement) {
  press(button(root, 'BASKET')!, 'Enter')
  for (let i = 0; i < 4; i++) { const t = button(root, 'TABLE', 'PART'); if (!t) break; press(t, 'Enter') }
  const f = button(root, 'FOLDED')!
  press(f, ' ')
  press(f, ' ')
  frames(20, 50)
}

beforeEach(() => {
  queue = []
  clock = 1000
  vi.spyOn(performance, 'now').mockImplementation(() => clock)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { queue.push(cb); return queue.length })
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  document.body.replaceChildren()
})

describe('laundry engine', () => {
  it('returns null when the canvas has no 2D context', () => {
    const root = mount()
    vi.spyOn(root.querySelector('canvas')!, 'getContext').mockReturnValue(null)
    expect(tryStartLaundry(root, { text: () => TEXT })).toBeNull()
  })

  it('ignores repeated Space but lets repeated arrows move a held item', () => {
    stubMotion(true)
    const root = mount()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    try {
      const b = button(root, 'BASKET')!
      press(b, ' ', true) // a held key arrives on the newly focused item
      press(b, ' ')
      press(b, ' ', true)
      expect(b).toHaveAttribute('aria-label', 'BASKET')
      press(b, 'ArrowLeft', true) // from over the table to over the basket
      press(b, ' ')
      expect(b).toHaveAttribute('aria-label', 'BASKET')
      press(b, ' '); press(b, ' ')
      expect(b).toHaveAttribute('aria-label', 'TABLE')
    } finally { h.stop() }
  })

  it.each(['ctrlKey', 'metaKey', 'altKey'] as const)('leaves %s+Left to the host while holding a garment', modifier => {
    stubMotion(true)
    const root = mount()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    const host = vi.fn((e: KeyboardEvent) => e.defaultPrevented)
    try {
      const item = root.querySelector<HTMLButtonElement>('.laundry-keys button')!
      item.focus()
      press(item, ' ') // held over the table
      document.addEventListener('keydown', host, { once: true })
      item.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', [modifier]: true, bubbles: true, cancelable: true }))
      expect.soft(host).toHaveReturnedWith(false)
      press(item, ' ')
      expect(item).toHaveAttribute('aria-label', 'TABLE')
    } finally { document.removeEventListener('keydown', host); h.stop() }
  })

  it('accepts a browse-mode click immediately after Tab moves focus', async () => {
    clock = 100
    stubMotion(true)
    const root = mount()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    try {
      const [first, next] = root.querySelectorAll<HTMLButtonElement>('.laundry-keys button')
      first.focus()
      await userEvent.setup().tab()
      expect(next).toHaveFocus()
      next.click()
      expect(next).toHaveAttribute('aria-label', 'TABLE')
    } finally { h.stop() }
  })

  it('requests no frames once an idle scene has drawn under reduced motion', () => {
    stubMotion(true)
    const h = startLaundry(mount(), { text: () => TEXT, random: seeded(1) })
    frames()
    expect(queue).toHaveLength(0)
    h.stop()
  })

  it('keeps a frame loop for the idle bob when motion is allowed', () => {
    stubMotion(false)
    const h = startLaundry(mount(), { text: () => TEXT, random: seeded(1) })
    frames()
    expect(queue).toHaveLength(1)
    h.stop()
  })

  it('draws with the new ink on the next frame after forced colors change and removes the listener on stop', () => {
    const forced = Object.assign(new EventTarget(), { media: '(forced-colors: active)', matches: false })
    const add = vi.spyOn(forced, 'addEventListener'), remove = vi.spyOn(forced, 'removeEventListener')
    vi.stubGlobal('matchMedia', (q: string) => q === forced.media ? forced : Object.assign(new EventTarget(), { media: q, matches: false }))
    const root = mount(), cv = root.querySelector('canvas')!, ctx = cv.getContext('2d')!
    vi.spyOn(cv, 'getContext').mockReturnValue(ctx)
    const draws: { ink: typeof ctx.fillStyle; at: number }[] = []
    ctx.fillText = () => { draws.push({ ink: ctx.fillStyle, at: clock }) }
    root.style.color = 'rgb(10, 20, 30)'
    const h = startLaundry(root, { text: () => TEXT, random: seeded(1) })
    try {
      frames(1)
      expect(draws[0].ink).toBe(root.style.color)
      draws.length = 0
      root.style.color = 'rgb(240, 230, 220)'
      forced.matches = true
      forced.dispatchEvent(Object.assign(new Event('change'), { matches: true }))
      const nextFrame = clock + 20
      frames(4) // Includes an ordinary idle draw even if the change did not request one.
      expect(draws[0].ink).toBe(root.style.color)
      expect(draws[0].at).toBe(nextFrame)
    } finally { h.stop() }
    expect(add).toHaveBeenCalledTimes(1)
    expect(remove).toHaveBeenCalledWith('change', add.mock.calls[0][1])
  })

  it('repaints with the new palette on window focus while forced colors stay active', () => {
    vi.stubGlobal('matchMedia', (media: string) => Object.assign(new EventTarget(), { media, matches: media === '(forced-colors: active)' }))
    const root = mount(), cv = root.querySelector('canvas')!, ctx = cv.getContext('2d')!
    vi.spyOn(cv, 'getContext').mockReturnValue(ctx)
    const draws: { ink: typeof ctx.fillStyle; at: number }[] = []
    ctx.fillText = () => { draws.push({ ink: ctx.fillStyle, at: clock }) }
    const palette = document.createElement('style')
    palette.textContent = 'body > div { color: rgb(10, 20, 30) }'
    root.append(palette)
    const h = startLaundry(root, { text: () => TEXT, random: seeded(1) })
    try {
      frames(1)
      expect(draws[0].ink).toBe('rgb(10, 20, 30)')
      draws.length = 0
      palette.textContent = 'body > div { color: rgb(240, 230, 220) }'
      const ink = getComputedStyle(root).color
      expect(ink).toBe('rgb(240, 230, 220)')
      window.dispatchEvent(new FocusEvent('focus'))
      const nextFrame = clock + 20
      frames(4) // Allow an idle draw to expose stale ink even if focus did not request a repaint.
      expect(draws[0].ink).toBe(ink)
      expect(draws[0].at).toBe(nextFrame)
    } finally { h.stop() }
  })

  it('stop() cancels the frame and removes every window listener it added', () => {
    stubMotion(false)
    const add = vi.spyOn(window, 'addEventListener')
    const remove = vi.spyOn(window, 'removeEventListener')
    const root = mount()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(2) })
    frames(3)
    h.stop()
    const added = add.mock.calls.map(c => c[1])
    expect(added.length).toBeGreaterThan(0)
    for (const fn of added) expect(remove.mock.calls.some(c => c[1] === fn)).toBe(true)
    expect(window.cancelAnimationFrame).toHaveBeenCalled()
    expect(root.querySelectorAll('.laundry-keys button')).toHaveLength(0)
  })

  it('folds, stacks and counts by keyboard, and the first ghost comes on the first or second stack', () => {
    stubMotion(true)
    for (const seed of [3, 4, 5, 6, 7, 8]) {
      let ghosts = 0
      const root = mount()
      const text = () => ({ ...TEXT, get ghost() { ghosts++; return 'GHOST' } })
      const h = startLaundry(root, { text, random: seeded(seed) })
      frames()
      stackOne(root)
      expect(root.querySelector('.laundry-count')?.textContent).toBe('F2')
      // The count is its own visible text, not a drawn stack beside a bare number.
      expect(root.querySelector('.laundry-count')?.children).toHaveLength(0)
      stackOne(root)
      expect(root.querySelector('.laundry-count')?.textContent).toBe('F3')
      expect(ghosts).toBeGreaterThanOrEqual(1)
      h.stop()
      root.remove()
    }
  })

  it('R on the game starts over, even when the host stops keys from bubbling past it', () => {
    stubMotion(true)
    const host = document.createElement('div')
    host.addEventListener('keydown', e => e.stopPropagation())
    const root = mount()
    host.append(root)
    document.body.append(host)
    let again = 0
    const h = startLaundry(root, { text: () => ({ ...TEXT, get started_over() { again++; return 'again' } }), random: seeded(11) })
    frames()
    stackOne(root)
    press(button(root, 'BASKET')!, 'r')
    expect(again).toBe(1)
    expect(root.querySelector('.laundry-count')?.textContent).toBe('F1') // back to the seeded sheet alone
    h.stop()
  })

  it('a small embed still picks an item up from a tap just outside its drawing', () => {
    stubMotion(true)
    const root = mount()
    // A card about 224 x 200 px, as on a 320 px phone: the scene draws at about a quarter scale.
    root.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, width: 224, height: 200, right: 224, bottom: 200, toJSON: () => ({}) })
    const canvas = root.querySelector('canvas')!
    canvas.getBoundingClientRect = root.getBoundingClientRect
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    const btn = button(root, 'BASKET') as HTMLElement
    const left = parseFloat(btn.style.transform.match(/translate\(([-\d.]+)px/)![1]), top = parseFloat(btn.style.transform.match(/,([-\d.]+)px\)/)![1])
    const w = parseFloat(btn.style.width), hh = parseFloat(btn.style.height)
    // 6 px outside the item's box on the left, level with its middle: still picks it up.
    const at = { clientX: left - 6, clientY: top + hh / 2, pointerId: 1, pointerType: 'touch', button: 0, bubbles: true, cancelable: true }
    canvas.dispatchEvent(new PointerEvent('pointerdown', at))
    canvas.dispatchEvent(new PointerEvent('pointerup', at))
    frames()
    expect(button(root, 'TABLE')).toBeTruthy()
    expect(w).toBeGreaterThan(0)
    h.stop()
  })

  it('a screen reader\'s plain click folds an item and then puts it on the pile', () => {
    stubMotion(true)
    const root = mount()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(13) })
    frames()
    const click = (b: Element) => { b.dispatchEvent(new MouseEvent('click', { detail: 0, bubbles: true })); frames(5) }
    clock += 1000 // no key pressed in the last 300 ms
    click(button(root, 'BASKET')!)
    for (let i = 0; i < 4; i++) { const t = button(root, 'TABLE', 'PART'); if (!t) break; click(t) }
    click(button(root, 'FOLDED')!)
    expect(root.querySelector('.laundry-count')?.textContent).toBe('F2')
    h.stop()
  })

  it('makes no request and touches no storage while it plays', () => {
    stubMotion(true)
    const fetchSpy = vi.fn()
    vi.stubGlobal('fetch', fetchSpy)
    const open = vi.spyOn(XMLHttpRequest.prototype, 'open')
    const ws = vi.fn()
    vi.stubGlobal('WebSocket', ws)
    const setItem = vi.spyOn(Storage.prototype, 'setItem')
    const root = mount()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(9) })
    frames()
    stackOne(root)
    h.restart()
    frames()
    h.stop()
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(open).not.toHaveBeenCalled()
    expect(ws).not.toHaveBeenCalled()
    expect(setItem).not.toHaveBeenCalled()
    // And none of the game's modules names a network or storage API, or a URL other than the SVG namespace.
    for (const src of [engineSource, geometrySource, waitGameSource]) {
      expect(src).not.toMatch(/\bfetch\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|localStorage|sessionStorage|indexedDB|import\(/)
      expect(src.replace(/http:\/\/www\.w3\.org\/2000\/svg/g, '')).not.toMatch(/https?:\/\//)
    }
  })
})

describe('laundry ghost retirement under reduced motion', () => {
  /** A canvas context that counts the ellipses each draw makes: the basket's handles are always two, a ghost's eyes add more. */
  function recordEllipses() {
    const perDraw: number[] = []
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
      get: (_t, p) => (p === 'clearRect' ? () => { perDraw.push(0) } : p === 'ellipse' ? () => { perDraw[perDraw.length - 1]++ } : p === 'measureText' ? () => ({ width: 1 }) : () => {}),
      set: () => true,
    })) as never)
    return perDraw
  }
  /** Like `stackOne`, but each move gets the frames a real animation needs. */
  function playOne(root: HTMLElement) {
    const go = (b: Element | undefined, key: string) => { b!.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })); frames(60, 50) }
    go(button(root, 'BASKET'), 'Enter')
    for (let i = 0; i < 4; i++) { const t = button(root, 'TABLE', 'PART'); if (!t) break; go(t, 'Enter') }
    const f = button(root, 'FOLDED')
    go(f, ' '); go(f, ' ')
  }
  const lastDraw = (perDraw: number[]) => perDraw[perDraw.length - 1]

  it('retires a ghost that is already flying when the system turns reduced motion on', () => {
    let onChange: ((e: { matches: boolean }) => void) | undefined
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: false, media: q, addEventListener: (_t: string, fn: typeof onChange) => { if (q.includes('reduced-motion')) onChange = fn }, removeEventListener: () => {} }))
    const perDraw = recordEllipses()
    let ghosts = 0
    const root = mount()
    const h = startLaundry(root, { text: () => ({ ...TEXT, get ghost() { ghosts++; return 'GHOST' } }), random: seeded(3), forceGhost: true })
    frames(60, 50)
    const bare = lastDraw(perDraw)
    for (let i = 0; i < 4 && !ghosts; i++) playOne(root)
    expect(ghosts).toBeGreaterThanOrEqual(1)
    frames(60, 50) // the cloth drapes and the ghost takes off
    expect(lastDraw(perDraw)).toBeGreaterThan(bare) // the ghost's eyes are on screen
    onChange!({ matches: true })
    frames(80, 50) // the retire timer, the fade, and the idle loop
    expect(lastDraw(perDraw)).toBe(bare)
    expect(queue).toHaveLength(0)
    h.stop()
  })

  it('settles a fold already under way when the system turns reduced motion on', () => {
    let onChange: ((e: { matches: boolean }) => void) | undefined
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: false, media: q, addEventListener: (_t: string, fn: typeof onChange) => { if (q.includes('reduced-motion')) onChange = fn }, removeEventListener: () => {} }))
    recordEllipses()
    const root = mount()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(3) })
    frames(60, 50)
    button(root, 'BASKET')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    frames(12, 50)
    button(root, 'TABLE')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    frames(2, 50) // 100 ms of a 480 ms fold
    expect(button(root, 'TABLE')).toBeDefined()
    onChange!({ matches: true })
    frames(2, 50)
    expect(button(root, 'TABLE')).toBeUndefined() // the fold step finished
    h.stop()
  })

  it('finishes the counter\'s hop when the system turns reduced motion on mid-hop', () => {
    let onChange: ((e: { matches: boolean }) => void) | undefined
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: false, media: q, addEventListener: (_t: string, fn: typeof onChange) => { if (q.includes('reduced-motion')) onChange = fn }, removeEventListener: () => {} }))
    const finish = vi.fn()
    const animate = vi.fn(() => ({ finish }) as unknown as Animation)
    Object.defineProperty(HTMLElement.prototype, 'animate', { value: animate, configurable: true, writable: true })
    try {
      recordEllipses()
      const root = mount()
      const h = startLaundry(root, { text: () => TEXT, random: seeded(3) })
      frames(60, 50)
      // with motion on, each move and fold takes frames to finish
      press(button(root, 'BASKET')!, 'Enter'); frames(20, 50)
      for (let i = 0; i < 6 && !button(root, 'FOLDED'); i++) { const t = button(root, 'TABLE', 'PART'); if (!t) break; press(t, 'Enter'); frames(12, 50) }
      const f = button(root, 'FOLDED')!
      press(f, ' '); press(f, ' '); frames(20, 50)
      expect(animate).toHaveBeenCalled()
      onChange!({ matches: true })
      expect(finish).toHaveBeenCalledTimes(1)
      h.stop()
    } finally { delete (HTMLElement.prototype as { animate?: unknown }).animate }
  })

  it('still retires a ghost born under reduced motion', () => {
    stubMotion(true)
    const perDraw = recordEllipses()
    let ghosts = 0
    const root = mount()
    const h = startLaundry(root, { text: () => ({ ...TEXT, get ghost() { ghosts++; return 'GHOST' } }), random: seeded(3), forceGhost: true })
    frames()
    const bare = lastDraw(perDraw)
    for (let i = 0; i < 4 && !ghosts; i++) stackOne(root)
    expect(ghosts).toBeGreaterThanOrEqual(1)
    frames(80, 50)
    expect(lastDraw(perDraw)).toBe(bare)
    expect(queue).toHaveLength(0)
    h.stop()
  })
})

describe('laundry drag cancel', () => {
  /** A drag from the basket to the middle of a 224 x 200 card, with Escape pressed inside `host`, then the pointer released. */
  function dragAndEscape(host: HTMLElement, root: HTMLElement, escape = true) {
    const canvas = root.querySelector('canvas')!
    const btn = button(root, 'BASKET') as HTMLElement
    const left = parseFloat(btn.style.transform.match(/translate\(([-\d.]+)px/)![1]), top = parseFloat(btn.style.transform.match(/,([-\d.]+)px\)/)![1])
    const hh = parseFloat(btn.style.height), ww = parseFloat(btn.style.width)
    const at = (x: number, y: number) => ({ clientX: x, clientY: y, pointerId: 1, pointerType: 'mouse', button: 0, bubbles: true, cancelable: true })
    canvas.dispatchEvent(new PointerEvent('pointerdown', at(left + ww / 2, top + hh / 2)))
    canvas.dispatchEvent(new PointerEvent('pointermove', at(left + ww / 2 + 20, top + hh / 2 - 30)))
    canvas.dispatchEvent(new PointerEvent('pointermove', at(112, 100))) // the middle of the card: the table
    if (escape) root.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    canvas.dispatchEvent(new PointerEvent('pointerup', at(112, 100)))
    frames()
    expect(host.contains(root)).toBe(true)
  }
  function mountCard() {
    stubMotion(true)
    const host = document.createElement('div')
    const root = mount()
    host.appendChild(root)
    document.body.appendChild(host)
    root.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, width: 224, height: 200, right: 224, bottom: 200, toJSON: () => ({}) })
    root.querySelector('canvas')!.getBoundingClientRect = root.getBoundingClientRect
    return { host, root }
  }

  it('Escape returns a dragged item to its basket slot even where an ancestor stops key events', () => {
    const { host, root } = mountCard()
    host.addEventListener('keydown', e => e.stopPropagation())
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    dragAndEscape(host, root)
    expect(button(root, 'BASKET')).toBeTruthy()
    expect(button(root, 'TABLE')).toBeFalsy()
    h.stop()
  })

  it('without Escape, the same drag drops the item on the table (the control for the test above)', () => {
    const { host, root } = mountCard()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    dragAndEscape(host, root, false)
    expect(button(root, 'TABLE')).toBeTruthy()
    h.stop()
  })

  // Frames run during the drag here, so the scene has drawn the item in the hand before Escape. The motion-allowed
  // run is the control: its idle bob redraws anyway, so only reduced motion depends on the cancel asking for a frame.
  for (const reduce of [true, false]) {
    it(`redraws a cancelled drag and moves its hit target home once the scene is idle (${reduce ? 'reduced motion' : 'motion allowed, the control'})`, () => {
      const { root } = mountCard()
      stubMotion(reduce)
      let clears = 0
      vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
        get: (_t, p) => (p === 'clearRect' ? () => { clears++ } : p === 'measureText' ? () => ({ width: 1 }) : () => {}),
        set: () => true,
      })) as never)
      const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
      try {
        frames()
        const canvas = root.querySelector('canvas')!, all = [...root.querySelectorAll<HTMLElement>('.laundry-keys button')]
        const centreOf = (b: HTMLElement) => { const m = b.style.transform.match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/)!; return [parseFloat(m[1]) + parseFloat(b.style.width) / 2, parseFloat(m[2]) + parseFloat(b.style.height) / 2] }
        const at = (x: number, y: number) => ({ clientX: x, clientY: y, pointerId: 1, pointerType: 'mouse', button: 0, bubbles: true, cancelable: true })
        const homes = all.map(centreOf), [hx, hy] = centreOf(button(root, 'BASKET') as HTMLElement)
        const grab = new PointerEvent('pointerdown', at(hx, hy))
        canvas.dispatchEvent(grab)
        expect(grab.defaultPrevented).toBe(true)
        canvas.dispatchEvent(new PointerEvent('pointermove', at(hx + 20, hy - 30)))
        frames(3)
        canvas.dispatchEvent(new PointerEvent('pointermove', at(112, 100))) // the middle of the card: the table
        frames(3)
        // the garment in the hand (the topmost one under the press) is drawn, with its focus target, away from home
        const i = all.findIndex((b, k) => Math.hypot(centreOf(b)[0] - homes[k][0], centreOf(b)[1] - homes[k][1]) > 20)
        expect(i).toBeGreaterThanOrEqual(0)
        const btn = all[i], [bx, by] = homes[i], centre = () => centreOf(btn)
        const before = clears
        root.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
        frames()
        canvas.dispatchEvent(new PointerEvent('pointerup', at(112, 100)))
        expect(clears).toBeGreaterThan(before) // the canvas drew the scene again
        expect(Math.hypot(centre()[0] - bx, centre()[1] - by)).toBeLessThan(2) // the focus target is back home
        const press = new PointerEvent('pointerdown', at(bx, by))
        canvas.dispatchEvent(press)
        expect(press.defaultPrevented).toBe(true) // and a press where the item now shows picks it up
        canvas.dispatchEvent(new PointerEvent('pointercancel', at(bx, by)))
      } finally { h.stop() }
    })
  }

  it('stops listening for Escape once disposed', () => {
    const { host, root } = mountCard()
    const add = vi.spyOn(window, 'addEventListener'), remove = vi.spyOn(window, 'removeEventListener')
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    const key = add.mock.calls.filter(c => c[0] === 'keydown')
    expect(key.length).toBeGreaterThan(0)
    h.stop()
    for (const [type, fn, opts] of key) {
      expect(remove.mock.calls.some(c => c[0] === type && c[1] === fn && (typeof c[2] === 'object' ? c[2]?.capture : c[2]) === (typeof opts === 'object' ? opts?.capture : opts))).toBe(true)
    }
    host.remove()
  })
})

describe('laundry scene chrome', () => {
  function recorder() {
    const texts: string[] = [], transforms: number[][] = []
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
      get: (_t, p) => (p === 'fillText' ? (t: string) => { texts.push(t) } : p === 'setTransform' ? (...a: number[]) => { transforms.push(a) } : p === 'measureText' ? () => ({ width: 1 }) : () => {}),
      set: () => true,
    })) as never)
    return { texts, transforms }
  }
  function card(width = 224, height = 200) {
    stubMotion(true)
    const root = mount()
    root.getBoundingClientRect = () => new DOMRect(0, 0, width, height)
    root.querySelector('canvas')!.getBoundingClientRect = root.getBoundingClientRect
    return root
  }

  it('names the pile on the canvas, so "drag to the pile" has a target a person recognises', () => {
    const { texts } = recorder()
    const h = startLaundry(card(), { text: () => TEXT, random: seeded(12) })
    frames()
    expect(texts).toContain('PILE')
    h.stop()
  })

  it('draws the Pile word on the tabletop beside the stack, not under the table', () => {
    const texts: { t: string; x: number; y: number }[] = [], transforms: number[][] = []
    let font = ''
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
      get: (_t, p) => (p === 'fillText' ? (t: string, x: number, y: number) => { texts.push({ t, x, y }) } : p === 'setTransform' ? (...a: number[]) => { transforms.push(a) } : p === 'measureText' ? (t: string) => ({ width: t.length * 0.6 * parseFloat(font) }) : p === 'font' ? font : () => {}),
      set: (_t, p, v) => { if (p === 'font') font = v; return true },
    })) as never)
    const root = card()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    const lab = texts.filter(x => x.t === 'PILE').pop()!
    const sc = transforms.filter(t => t[0] !== 1).pop()![3]
    const portrait = root.dataset.layout === 'portrait'
    const top = portrait ? 390 : 300, px = portrait ? 326 : 800 // the layout's tabletop and pile centre (engine.ts LAND / PORT)
    const size = Math.max(14, 11 / sc), w = 'PILE'.length * 0.6 * size
    expect(lab.y + size).toBeLessThanOrEqual(top) // the word's bottom is on or above the tabletop
    // beside the stack, clear of the pile's 62-unit target, or (no room beside it) over the stack inside that target:
    // never across its edge onto the table, where a drop meant for the table would land on the pile
    const d = Math.abs(lab.x - px)
    expect(d - w / 2 >= 62 || d + w / 2 <= 62).toBe(true)
    h.stop()
  })

  // At the font floor a word drawn above the stack can extend past the pile column.
  function narrowWide(word = 'STAPELSTAPEL', width = 470, height = 400) {
    const texts: { t: string; x: number; y: number; size: number; w: number }[] = [], transforms: number[][] = []
    const rect = vi.fn<(x: number, y: number, w: number, h: number) => void>()
    let font = ''
    const measureText = (t: string) => ({ width: t.length * 0.6 * parseFloat(font) })
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
      get: (_t, p) => {
        if (p === 'fillText') return (t: string, x: number, y: number) => texts.push({ t, x, y, size: parseFloat(font), w: measureText(t).width })
        if (p === 'setTransform') return (...a: number[]) => transforms.push(a)
        if (p === 'measureText') return measureText
        if (p === 'rect') return rect
        return p === 'font' ? font : () => {}
      },
      set: (_t, p, v) => { if (p === 'font') font = v; return true },
    })) as never)
    const root = card(width, height)
    let firsts = 0
    const h = startLaundry(root, { text: () => ({ ...TEXT, pile: word, get fold_first() { firsts++; return 'first' } }), random: seeded(12) })
    frames()
    const lab = texts.filter(x => x.t === word).pop()!
    const [, , , sc, ox, oy] = transforms.filter(t => t[0] !== 1).pop()!
    const dragTo = (b: HTMLElement, wx: number, wy: number) => {
      const [bx, by] = centre(b), tx = ox + wx * sc, ty = oy + wy * sc
      pointer(root, 'pointerdown', bx, by)
      expect(root.querySelector('canvas')!.hasPointerCapture(1)).toBe(true)
      pointer(root, 'pointermove', bx + 10, by - 10)
      pointer(root, 'pointermove', tx, ty)
      expect(root.querySelector('canvas')!.style.cursor).toBe('grabbing')
      rect.mockClear()
      frames(1)
      // The preview outlines the folded garment's landing spot, centred on the pile.
      const preview = rect.mock.calls.some(([x, , w]) => Math.abs(x + w / 2 - lab.x) < 0.01)
      pointer(root, 'pointerup', tx, ty)
      frames(20, 50)
      return preview
    }
    return { root, h, lab, size: lab.size, w: lab.w, dragTo, sceneX: (clientX: number) => (clientX - ox) / sc, firsts: () => firsts }
  }
  it.each([{ clientX: 159, pile: true }, { clientX: 161, pile: false }])('clips the captured Стопка drop to the canvas at client x=$clientX', ({ clientX, pile }) => {
    const { root, h, lab, dragTo, sceneX } = narrowWide('Стопка', 160, 200)
    try {
      const x = sceneX(clientX)
      expect(lab.x).toBe(800) // above the landscape stack
      expect(x - lab.x).toBeGreaterThan(62)
      expect(x - lab.x).toBeLessThan(lab.w / 2) // both points lie in the uncut word
      const item = button(root, 'BASKET') as HTMLElement
      press(item, 'Enter')
      for (let i = 0; i < 4 && item.getAttribute('aria-label') !== 'FOLDED'; i++) press(item, 'Enter')
      expect(item).toHaveAttribute('aria-label', 'FOLDED')
      expect(root.querySelector('.laundry-count')).toHaveTextContent('F1')
      const preview = dragTo(item, x, lab.y + lab.size / 2)
      expect.soft(preview, 'pile outline on pointermove').toBe(pile)
      expect(root.querySelector('.laundry-count')).toHaveTextContent(pile ? 'F2' : 'F1')
      if (!pile) expect(button(root, 'FOLDED')).toBe(item)
    } finally { h.stop() }
  })
  it('counts a drop on the overhanging end of the above-stack German word as pile', () => {
    const { root, h, lab, size, w, dragTo, firsts } = narrowWide()
    try {
      expect(w / 2 - 4).toBeGreaterThan(62)
      expect(Math.abs(lab.x - 800)).toBeLessThan(1) // placed above the stack
      dragTo(button(root, 'BASKET') as HTMLElement, lab.x + w / 2 - 4, lab.y + size / 2)
      expect(firsts()).toBeGreaterThan(0) // the pile rejects the unfolded item
      expect(button(root, 'TABLE')).toBeTruthy()
    } finally { h.stop() }
  })
  it('keeps a drop just below the overhanging end of the above-stack German word on the table', () => {
    const { root, h, lab, size, w, dragTo, firsts } = narrowWide()
    try {
      dragTo(button(root, 'BASKET') as HTMLElement, lab.x + w / 2 - 4, lab.y + size + 1)
      expect(firsts()).toBe(0)
      expect(button(root, 'TABLE')).toBeTruthy()
    } finally { h.stop() }
  })
  it.each([
    { point: 'on the last letter', zone: 'pile' },
    { point: 'just past the last letter', zone: 'table' },
  ])('previews and drops a folded garment $point of Стопка as $zone', ({ zone }) => {
    const word = 'Стопка', { root, h, lab, size, w, dragTo } = narrowWide(word, 224, 200)
    try {
      expect(lab.x).toBe(800) // above the landscape stack
      const pile = zone === 'pile'
      const x = lab.x + w / 2 + (pile ? -w / word.length / 2 : 1)
      expect(x - lab.x).toBeGreaterThan(62) // even the centre of the last letter is outside the column
      const item = button(root, 'BASKET') as HTMLElement
      press(item, 'Enter')
      for (let i = 0; i < 4 && item.getAttribute('aria-label') !== 'FOLDED'; i++) press(item, 'Enter')
      expect(item).toHaveAttribute('aria-label', 'FOLDED')
      expect(root.querySelector('.laundry-count')).toHaveTextContent('F1')
      const preview = dragTo(item, x, lab.y + size / 2)
      expect.soft(preview, 'pile outline on pointermove').toBe(pile)
      expect(root.querySelector('.laundry-count')).toHaveTextContent(pile ? 'F2' : 'F1')
      if (!pile) expect(button(root, 'FOLDED')).toBe(item)
    } finally { h.stop() }
  })
  it('still counts a drop on the middle of an above-the-stack Pile word as a drop on the pile', () => {
    const { root, h, lab, size, dragTo, firsts } = narrowWide()
    dragTo(button(root, 'BASKET') as HTMLElement, lab.x, lab.y + size / 2)
    expect(firsts()).toBeGreaterThan(0) // the pile turned the unfolded item away ("Fold it first." said and shown): a pile drop
    h.stop()
  })

  it('keeps the Pile word off the table in a scene too narrow for it beside the stack', () => {
    const texts: { t: string; x: number; y: number }[] = [], transforms: number[][] = []
    let font = ''
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
      get: (_t, p) => (p === 'fillText' ? (t: string, x: number, y: number) => { texts.push({ t, x, y }) } : p === 'setTransform' ? (...a: number[]) => { transforms.push(a) } : p === 'measureText' ? (t: string) => ({ width: t.length * 0.6 * parseFloat(font) }) : p === 'font' ? font : () => {}),
      set: (_t, p, v) => { if (p === 'font') font = v; return true },
    })) as never)
    stubMotion(true)
    const root = mount()
    // a pane whose width, not its height, sets the scale: the scene fills it edge to edge, so nothing is right of the pile
    root.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, width: 470, height: 400, right: 470, bottom: 400, toJSON: () => ({}) })
    root.querySelector('canvas')!.getBoundingClientRect = root.getBoundingClientRect
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    const lab = texts.filter(x => x.t === 'PILE').pop()!
    const sc = transforms.filter(t => t[0] !== 1).pop()![3]
    const size = Math.max(14, 11 / sc), w = 'PILE'.length * 0.6 * size
    expect(root.dataset.layout).toBe('landscape')
    expect(Math.abs(lab.x - 800) + w / 2).toBeLessThanOrEqual(62) // over the stack, inside the pile's own target
    h.stop()
  })

  it('counts a drop on the Pile word as a drop on the pile', () => {
    const texts: { t: string; x: number; y: number }[] = [], transforms: number[][] = []
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
      get: (_t, p) => (p === 'fillText' ? (t: string, x: number, y: number) => { texts.push({ t, x, y }) } : p === 'setTransform' ? (...a: number[]) => { transforms.push(a) } : p === 'measureText' ? () => ({ width: 1 }) : () => {}),
      set: () => true,
    })) as never)
    const root = card()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    press(button(root, 'BASKET')!, 'Enter')
    for (let i = 0; i < 4 && !button(root, 'FOLDED'); i++) { const t = button(root, 'TABLE', 'PART'); if (!t) break; press(t, 'Enter') }
    frames(20, 50)
    const f = button(root, 'FOLDED') as HTMLElement
    expect(f).toBeTruthy()
    const [, , , sc, ox, oy] = transforms.filter(t => t[0] !== 1).pop()!
    const lab = texts.filter(x => x.t === 'PILE').pop()!
    const at = (x: number, y: number) => ({ clientX: x, clientY: y, pointerId: 1, pointerType: 'mouse', button: 0, bubbles: true, cancelable: true })
    const m = f.style.transform.match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/)!
    const fx = parseFloat(m[1]) + parseFloat(f.style.width) / 2, fy = parseFloat(m[2]) + parseFloat(f.style.height) / 2
    const cv = root.querySelector('canvas')!
    cv.dispatchEvent(new PointerEvent('pointerdown', at(fx, fy)))
    cv.dispatchEvent(new PointerEvent('pointermove', at(fx + 10, fy - 10)))
    const lx = ox + lab.x * sc, ly = oy + (lab.y + Math.max(14, 11 / sc) / 2) * sc // textBaseline is top: the word's middle
    cv.dispatchEvent(new PointerEvent('pointermove', at(lx, ly)))
    cv.dispatchEvent(new PointerEvent('pointerup', at(lx, ly)))
    frames(20, 50)
    expect(root.querySelector('.laundry-count')!.textContent).toBe('F2') // the seeded sheet and this one
    h.stop()
  })

  it('counts a drop on the outer glyph of a full-width Pile word as a drop on the pile', () => {
    const texts: { t: string; x: number; y: number }[] = [], transforms: number[][] = []
    let font = ''
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
      // a full-width face: every glyph advances 1em, as CJK glyphs do
      get: (_t, p) => (p === 'fillText' ? (t: string, x: number, y: number) => { texts.push({ t, x, y }) } : p === 'setTransform' ? (...a: number[]) => { transforms.push(a) } : p === 'measureText' ? (t: string) => ({ width: [...t].length * parseFloat(font) }) : p === 'font' ? font : () => {}),
      set: (_t, p, v) => { if (p === 'font') font = v; return true },
    })) as never)
    const root = card()
    const h = startLaundry(root, { text: () => ({ ...TEXT, pile: '衣服堆' }), random: seeded(12) })
    frames()
    press(button(root, 'BASKET')!, 'Enter')
    for (let i = 0; i < 4 && !button(root, 'FOLDED'); i++) { const t = button(root, 'TABLE', 'PART'); if (!t) break; press(t, 'Enter') }
    frames(20, 50)
    const f = button(root, 'FOLDED') as HTMLElement
    expect(f).toBeTruthy()
    const [, , , sc, ox, oy] = transforms.filter(t => t[0] !== 1).pop()!
    const lab = texts.filter(x => x.t === '衣服堆').pop()!
    const size = Math.max(14, 11 / sc)
    const at = (x: number, y: number) => ({ clientX: x, clientY: y, pointerId: 1, pointerType: 'mouse', button: 0, bubbles: true, cancelable: true })
    const m = f.style.transform.match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/)!
    const fx = parseFloat(m[1]) + parseFloat(f.style.width) / 2, fy = parseFloat(m[2]) + parseFloat(f.style.height) / 2
    const cv = root.querySelector('canvas')!
    cv.dispatchEvent(new PointerEvent('pointerdown', at(fx, fy)))
    cv.dispatchEvent(new PointerEvent('pointermove', at(fx + 10, fy - 10)))
    // the middle of the last glyph: 1.25em right of centre, inside the 3em word
    const lx = ox + (lab.x + 1.25 * size) * sc, ly = oy + (lab.y + size / 2) * sc
    cv.dispatchEvent(new PointerEvent('pointermove', at(lx, ly)))
    cv.dispatchEvent(new PointerEvent('pointerup', at(lx, ly)))
    frames(20, 50)
    expect(root.querySelector('.laundry-count')!.textContent).toBe('F2') // the seeded sheet and this one
    h.stop()
  })

  it('rewrites its counter and item labels in the new language when asked (a language switch)', () => {
    let text: LaundryText = TEXT
    const root = card()
    const h = startLaundry(root, { text: () => text, random: seeded(12) })
    frames()
    stackOne(root)
    expect(root.querySelector('.laundry-count')!.textContent).toBe('F2')
    text = { ...TEXT, folded: n => `S${n}`, item_basket: 'KORB' }
    h.retext()
    expect(root.querySelector('.laundry-count')!.textContent).toBe('S2')
    expect(button(root, 'KORB')).toBeTruthy()
    expect(button(root, 'BASKET')).toBeUndefined()
    h.stop()
  })

  it('consumes the Escape that cancels a drag, so a host\'s own Escape handler never sees it', () => {
    const root = card()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    const hostEscape = vi.fn()
    window.addEventListener('keydown', hostEscape)
    try {
      const b = button(root, 'BASKET') as HTMLElement
      const m = b.style.transform.match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/)!
      const x = parseFloat(m[1]) + parseFloat(b.style.width) / 2, y = parseFloat(m[2]) + parseFloat(b.style.height) / 2
      const at = (cx: number, cy: number) => ({ clientX: cx, clientY: cy, pointerId: 1, pointerType: 'mouse', button: 0, bubbles: true, cancelable: true })
      const cv = root.querySelector('canvas')!
      cv.dispatchEvent(new PointerEvent('pointerdown', at(x, y)))
      cv.dispatchEvent(new PointerEvent('pointermove', at(x + 30, y - 30)))
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
      expect(hostEscape).not.toHaveBeenCalled()
      frames(20, 50)
      expect(button(root, 'BASKET')).toBeTruthy() // the item went back
      // no drag: Escape is the host's
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
      expect(hostEscape).toHaveBeenCalledTimes(1)
    } finally { window.removeEventListener('keydown', hostEscape); h.stop() }
  })

  it('consumes the Escape that puts back a keyboard-held item, so a host\'s own Escape handler never sees it', async () => {
    const root = card()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    const hostEscape = vi.fn()
    try {
      const b = button(root, 'BASKET') as HTMLElement
      press(b, ' ') // pick it up by keyboard
      await vi.waitFor(() => expect(root.querySelector('.laundry-live')!.textContent).toBe('up o-t'))
      window.addEventListener('keydown', hostEscape)
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
      expect(hostEscape).not.toHaveBeenCalled()
      await vi.waitFor(() => expect(root.querySelector('.laundry-live')!.textContent).toBe('back')) // and it went home
      expect(button(root, 'BASKET')).toBeTruthy()
      // no hold: Escape is the host's
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
      expect(hostEscape).toHaveBeenCalledTimes(1)
    } finally { window.removeEventListener('keydown', hostEscape); h.stop() }
  })

  it('lays the scene out again under a taller counter row after a language switch', () => {
    const transforms: number[][] = []
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
      get: (_t, p) => (p === 'setTransform' ? (...a: number[]) => { transforms.push(a) } : p === 'measureText' ? () => ({ width: 1 }) : () => {}),
      set: () => true,
    })) as never)
    const root = card()
    const hud = root.querySelector('.laundry-hud') as HTMLElement
    let hudPx = 20
    Object.defineProperty(hud, 'offsetHeight', { get: () => hudPx, configurable: true })
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    const before = transforms.filter(t => t[0] !== 1).pop()!
    hudPx = 60 // the counter and button wrapped onto two rows in the new language
    h.retext()
    frames()
    const after = transforms.filter(t => t[0] !== 1).pop()!
    expect(after[5]).toBeGreaterThan(before[5]) // the scene starts lower, under the taller row
    expect(after[3]).toBeLessThan(before[3]) // and is drawn smaller to fit what is left
    h.stop()
  })

  // The basket holds five: a replacement drops in 450 ms after an item leaves it, so a return after that must not make six.
  const basketButtons = (root: HTMLElement) => [...root.querySelectorAll('.laundry-keys button')].filter(b => b.getAttribute('aria-label') === 'BASKET') as HTMLElement[]
  // a basket slot is a fixed x (five, about 10 px apart in this card); the button's box centres on its item
  const uniqueSpots = (bs: HTMLElement[]) => new Set(bs.map(b => {
    const m = b.style.transform.match(/translate\(([-\d.]+)px/)!
    return Math.round((parseFloat(m[1]) + parseFloat(b.style.width) / 2) / 4)
  })).size
  function returnByKeyboard(root: HTMLElement) {
    const t = button(root, 'TABLE')!
    press(t, ' ') // picked up, aimed at the next spot
    press(t, 'ArrowLeft'); press(t, 'ArrowLeft') // back to the basket
    press(t, ' ')
  }
  function centre(el: HTMLElement): [number, number] {
    const m = el.style.transform.match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/)!
    return [Number(m[1]) + parseFloat(el.style.width) / 2, Number(m[2]) + parseFloat(el.style.height) / 2]
  }
  function pointer(root: HTMLElement, type: string, clientX: number, clientY: number, pointerType = 'mouse') {
    const event = new PointerEvent(type, { pointerId: 1, pointerType, button: 0, clientX, clientY, bubbles: true, cancelable: true })
    root.querySelector('canvas')!.dispatchEvent(event)
    return event
  }
  function returnByPointer(root: HTMLElement) {
    const [tx, ty] = centre(button(root, 'TABLE') as HTMLElement), [bx, by] = centre(basketButtons(root)[0])
    pointer(root, 'pointerdown', tx, ty)
    pointer(root, 'pointermove', tx - 20, ty)
    pointer(root, 'pointermove', bx, by)
    pointer(root, 'pointerup', bx, by)
    frames(10, 50)
  }

  it.each([
    ['touch', 128, 78, 'exposed towel within sheet slack', 'towel'],
    ['mouse', 128, 78, 'exposed towel within sheet slack', 'towel'],
    ['touch', 142, 78, 'both outlines', 'sheet'],
    ['touch', 116, 78, 'only towel slack', 'towel'],
    ['touch', 142, 90, 'both slacks below the garments', 'sheet'],
  ] as const)('%s at (%i, %i) on %s folds the %s', (kind, x, y, _where, expected) => {
    const root = card(224, 200)
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    try {
      frames()
      const towel = root.querySelector<HTMLElement>('button[data-type="towel"]')!
      const sheet = root.querySelector<HTMLElement>('button[data-type="sheet"]')!
      press(towel, 'Enter')
      pointer(root, 'pointerdown', ...centre(sheet)) // pick the sheet from the top of the basket
      pointer(root, 'pointermove', 160, 78)
      pointer(root, 'pointerup', 160, 78)
      frames()
      expect(sheet).toHaveAttribute('aria-label', 'TABLE')
      // At y=78 the towel spans about x=121..151 and the sheet x=133..185. Both hems sit at y=86.
      pointer(root, 'pointerdown', x, y, kind)
      pointer(root, 'pointerup', x, y, kind)
      frames()
      expect(button(root, 'PART')).toHaveAttribute('data-type', expected)
    } finally { h.stop() }
  })

  function dragFromCentre(root: HTMLElement, item: HTMLElement, x: number, y: number) {
    pointer(root, 'pointerdown', ...centre(item))
    pointer(root, 'pointermove', x, y)
    pointer(root, 'pointerup', x, y)
  }
  function placeSheetOverTowel(root: HTMLElement, rotated: boolean, dropY = 78) {
    frames()
    press(root.querySelector('button[data-type="towel"]')!, 'Enter')
    if (rotated) frames(15, 30) // let the towel land before dragging the sheet over it
    const sheet = root.querySelector<HTMLElement>('button[data-type="sheet"]')!
    dragFromCentre(root, sheet, rotated ? 148 : 160, dropY)
    if (rotated) frames(1, 8); else frames()
  }

  it.each([82, 94])('folds the sheet when tapping its stroke directly or with slack at (133, %i) CSS px', y => {
    const root = card(224, 200), h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
    try {
      placeSheetOverTowel(root, false)
      // (133, 82) is on the sheet's left stroke over the towel. From y=94 only the upward sample reaches it.
      pointer(root, 'pointerdown', 133, y, 'touch')
      pointer(root, 'pointerup', 133, y, 'touch')
      frames()
      expect(button(root, 'PART')).toHaveAttribute('data-type', 'sheet')
    } finally { h.stop() }
  })

  // Left-edge points and outward unit normals in canvas CSS pixels. The rotated sample is
  // halfway along a drawn edge, eight milliseconds into the sheet's move onto the table.
  describe.each([
    { pose: 'straight', edge: [535 * 224 / 900, 78], normal: [-1, 0] },
    { pose: 'rotated', edge: [137.74193, 72.05650], normal: [-0.844475, -0.535594] },
  ])('$pose sheet over towel', ({ pose, edge, normal }) => {
    it.each([
      [0.6, 'sheet'],         // within the outer half of the 1.25 CSS px stroke
      [0.625 + 0.5, 'towel'], // half a CSS pixel beyond the paint, still inside the towel
    ] as const)('tapping %s CSS px outside the left edge folds the %s', (distance, expected) => {
      const rotated = pose === 'rotated', root = card(224, 200)
      stubMotion(!rotated)
      const h = startLaundry(root, { text: () => TEXT, random: () => rotated ? 0.9 : 0.5 })
      try {
        placeSheetOverTowel(root, rotated)
        const x = edge[0] + normal[0] * distance, y = edge[1] + normal[1] * distance
        pointer(root, 'pointerdown', x, y)
        pointer(root, 'pointerup', x, y)
        frames()
        expect(button(root, 'PART')).toHaveAttribute('data-type', expected)
      } finally { h.stop() }
    })
  })

  it.each([
    [0.42, 'towel'], // within the raw corner's stroke radius, beyond the rounded stroke
    [0.24, 'sheet'], // just inside the round stroke, still outside the fill
  ] as const)('tapping %s CSS px left and below the sheet corner folds the %s', (offset, expected) => {
    const root = card(), h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
    try {
      placeSheetOverTowel(root, false)
      const scale = 224 / 900, x = 535 * scale - offset, y = 12 + 299 * scale + offset
      pointer(root, 'pointerdown', x, y)
      pointer(root, 'pointerup', x, y)
      frames()
      expect(button(root, 'PART')).toHaveAttribute('data-type', expected)
    } finally { h.stop() }
  })

  it('taps through the rotated sheet corner at the first control point', () => {
    const root = card()
    stubMotion(false)
    const h = startLaundry(root, { text: () => TEXT, random: () => 0.9 })
    try {
      placeSheetOverTowel(root, true, 82)
      // At 8 ms, 0.6 CSS px outward from the first control is 0.735 px from the curve (stroke radius 0.625).
      pointer(root, 'pointerdown', 138.91446, 70.03947)
      pointer(root, 'pointerup', 138.91446, 70.03947)
      frames()
      expect(button(root, 'PART')).toHaveAttribute('data-type', 'towel')
    } finally { h.stop() }
  })

  function foldSheetOverTowel(root: HTMLElement) {
    frames()
    const towel = root.querySelector<HTMLElement>('button[data-type="towel"]')!
    const sheet = root.querySelector<HTMLElement>('button[data-type="sheet"]')!
    press(towel, 'Enter')
    dragFromCentre(root, towel, 527.5, 277)
    frames()
    dragFromCentre(root, sheet, 450, 277)
    frames()
    press(sheet, 'Enter') // the first fold exposes a long, undensified crease on the right
    expect(centre(sheet)).toEqual([415, 251])
    return { sheet, towel }
  }

  it.each([
    [0.695, 'sheet'], [0.8, 'towel'],
  ] as const)('tapping %s CSS px outside the sparse sheet curve folds the %s', (offset, expected) => {
    const root = card(900, 600), h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
    try {
      const { sheet, towel } = foldSheetOverTowel(root)
      // On the stationary layer's quadratic (485,251), (485,311), (484,311),
      // t=15/16 gives this point and outward unit normal (4,1)/sqrt(17).
      const x = 484.12109375 + offset * 4 / Math.sqrt(17), y = 310.765625 + offset / Math.sqrt(17)
      pointer(root, 'pointerdown', x, y)
      pointer(root, 'pointerup', x, y)
      frames()
      expect(towel).toHaveAttribute('aria-label', expected === 'sheet' ? 'TABLE' : 'PART')
      press(sheet, 'Enter') // a third fold finishes the sheet only if the tap gave it its second
      expect(sheet).toHaveAttribute('aria-label', expected === 'sheet' ? 'FOLDED' : 'PART')
    } finally { h.stop() }
  })

  it('picks the sparse sheet stroke after the card grows with the same folded layers', () => {
    const root = card(900, 600), h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
    try {
      const { sheet } = foldSheetOverTowel(root)
      const rect = vi.spyOn(root, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 225, 150))
      h.retext(); frames()
      pointer(root, 'pointermove', ...centre(sheet)) // warm the hit outline at quarter scale
      rect.mockRestore()
      h.retext(); frames()
      const [cx, cy] = centre(sheet)
      // At t=25/28 this tap is 0.743 CSS px from the curve, but 0.755 px from the quarter-scale chords.
      const x = cx + 69.93874, y = cy + 59.41344
      pointer(root, 'pointerdown', x, y)
      pointer(root, 'pointerup', x, y)
      press(sheet, 'Enter')
      expect(sheet).toHaveAttribute('aria-label', 'FOLDED')
    } finally { h.stop() }
  })

  it.each([0, 12])('picks the towel %s CSS px below a point inside the sparse sheet control polygon', below => {
    const root = card(900, 600), h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
    try {
      const { towel } = foldSheetOverTowel(root)
      // The two layers meet at (485, 311); this point lies inside both control polygons,
      // outside both quadratic strokes, and inside the towel. Tap it directly or sample it with finger slack.
      pointer(root, 'pointerdown', 484.98, 310.98 + below)
      pointer(root, 'pointerup', 484.98, 310.98 + below)
      frames()
      expect(towel).toHaveAttribute('aria-label', 'PART')
    } finally { h.stop() }
  })

  it.each([
    ['landscape', 122, 340, 'upward slack reaches the sheet above the hidden towel', 'sheet'],
    ['landscape', 112, 321, 'the towel is exposed above the rim', 'towel'],
    ['landscape', 122, 345, 'all samples are behind the face', undefined],
    ['landscape', 122, 343.5, 'the upward sample is on the outer rim stroke', undefined],
    ['portrait', 107, 532, 'upward slack reaches the sheet above the hidden towel', 'sheet'],
  ] as const)('%s basket tap at world (%s, %s): %s', (layout, x, y, _where, expected) => {
    const root = layout === 'landscape' ? card(900, 600) : card(400, 800)
    const h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
    try {
      frames()
      expect(root.dataset.layout).toBe(layout)
      // Both cards draw at 1x, with the canvas world starting 12 CSS px below the HUD.
      pointer(root, 'pointerdown', x, y + 12)
      pointer(root, 'pointerup', x, y + 12)
      frames()
      expect(button(root, 'TABLE')?.getAttribute('data-type')).toBe(expected)
    } finally { h.stop() }
  })

  it('picks a returning sheet just outside the sloping basket side', () => {
    const root = card(900, 600)
    stubMotion(false)
    const h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
    try {
      frames(1)
      const sheet = root.querySelector<HTMLElement>('button[data-type="sheet"]')!
      dragFromCentre(root, sheet, 99, 400 + 12)
      frames(1, 1) // Back in the basket, the sheet straddles its left side at world x=61.6.
      pointer(root, 'pointerdown', 59, 400 + 12)
      pointer(root, 'pointerup', 59, 400 + 12)
      frames()
      expect(sheet).toHaveAttribute('aria-label', 'TABLE')
    } finally { h.stop() }
  })

  it('can fold a towel drawn in front of the basket face on its way to the table', () => {
    const root = card(900, 600)
    stubMotion(false)
    const h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
    try {
      frames(1)
      const towel = root.querySelector<HTMLButtonElement>('button[data-type="towel"]')!
      towel.click()
      frames(1, 1) // The table-zone towel is still over the basket, but now painted in front.
      pointer(root, 'pointerdown', 132, 345 + 12)
      pointer(root, 'pointerup', 132, 345 + 12)
      frames()
      expect(towel).toHaveAttribute('aria-label', 'PART')
    } finally { h.stop() }
  })

  it('picks the concave bend in the basket sock above the rim before considering sheet slack', () => {
    const root = card(900, 600), h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
    try {
      frames()
      // At the turn from ankle to foot, the curved outline lies within the 0.75 px stroke radius.
      pointer(root, 'pointerdown', 208.036, 340.601)
      pointer(root, 'pointerup', 208.036, 340.601)
      frames()
      expect(button(root, 'TABLE')).toHaveAttribute('data-type', 'sock')
    } finally { h.stop() }
  })

  describe('switching to reduced motion', () => {
    it('lands the last reset refill in its basket slot', () => {
      const root = card(900, 600), setReduced = stubMotion(true)
      // Identical garments on reset, so the original slot is the landing position without the idle bob.
      const h = startLaundry(root, { text: () => TEXT, random: () => 0.5 })
      try {
        frames()
        const restY = centre(basketButtons(root)[4])[1]
        setReduced(false)
        h.restart()
        frames(1, 300) // four of the five staggered drops have started
        setReduced(true)
        frames(1, 20)
        const last = basketButtons(root)[4]
        expect(centre(last)[1]).toBeLessThan(0)
        frames(2, 40) // the last drop at 360 ms and the frame requested by its tween
        expect(queue).toHaveLength(0)
        expect(centre(last)[1]).toBeCloseTo(restY)
      } finally { h.stop() }
    })

    it('returns a nudged folded garment to its rest position', () => {
      const root = card(900, 600), setReduced = stubMotion(false)
      const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
      try {
        const towel = root.querySelector<HTMLElement>('button[data-type="towel"]')!
        for (let i = 0; i < 4; i++) { // to the table, then three folds; let the basket refill finish too
          press(towel, 'Enter'); frames(2, 700)
        }
        expect(towel).toHaveAttribute('aria-label', 'FOLDED')
        const restX = centre(towel)[0]
        towel.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
        frames(1, 50) // inside the 110 ms outbound leg
        expect(centre(towel)[0]).toBeGreaterThan(restX + 1)
        setReduced(true)
        frames(2) // finish the outbound leg, then its return
        expect(queue).toHaveLength(0)
        expect(centre(towel)[0]).toBeCloseTo(restX)
      } finally { h.stop() }
    })
  })

  describe('folded garment nudge', () => {
    afterEach(() => { vi.useRealTimers() })
    for (const reduce of [false, true]) {
      it.each(['held Enter', 'two canvas clicks'] as const)(`returns to rest after %s (reduced motion: ${reduce})`, input => {
        vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
        const root = card(900, 600)
        stubMotion(reduce)
        const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
        try {
          const item = basketButtons(root)[0]
          item.focus()
          press(item, 'Enter') // basket to table
          frames(2, 600)
          for (let i = 0; i < 4 && item.getAttribute('aria-label') !== 'FOLDED'; i++) {
            press(item, 'Enter'); frames(1, 600)
          }
          expect(item).toHaveAttribute('aria-label', 'FOLDED')
          const [restX, y] = centre(item), live = root.querySelector('.laundry-live')!
          const keyboard = input === 'held Enter', interval = keyboard ? 30 : 50
          for (let i = 0; i < (keyboard ? 33 : 2); i++) {
            if (keyboard) item.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', repeat: i > 0, bubbles: true, cancelable: true }))
            else {
              expect(pointer(root, 'pointerdown', restX, y).defaultPrevented).toBe(true)
              pointer(root, 'pointerup', restX, y)
            }
            expect(live).toBeEmptyDOMElement()
            frames(1, interval); vi.advanceTimersByTime(interval)
            expect(live).toHaveTextContent(TEXT.fold_done)
            const x = centre(item)[0]
            if (reduce) expect(x).toBe(restX)
            else if (i === 0) expect(x).toBeGreaterThan(restX + 1)
          }
          if (keyboard) item.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }))
          frames(3, 300); vi.advanceTimersByTime(900)
          expect(centre(item)[0]).toBe(restX)
        } finally { h.stop() }
      })
    }
  })

  it('refills the basket while another garment is pressed but has not moved', () => {
    const root = card()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    try {
      frames()
      press(basketButtons(root)[0], 'Enter')
      expect(basketButtons(root)).toHaveLength(4)
      const [x, y] = centre(basketButtons(root)[0])
      expect(pointer(root, 'pointerdown', x, y).defaultPrevented).toBe(true)
      frames(12, 50) // past the refill deadline, without a pointermove
      expect(basketButtons(root)).toHaveLength(5)
    } finally { h.stop() }
  })

  it('uses the release position and grab offset without a final pointermove', () => {
    const root = card(900, 600)
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    try {
      frames()
      const sheet = root.querySelector<HTMLElement>('button[data-type="sheet"]')!
      press(sheet, 'Enter') // the only garment on the table
      const [x, y] = centre(sheet), offset = 45, releaseX = 660
      expect(pointer(root, 'pointerdown', x + offset, y).defaultPrevented).toBe(true)
      pointer(root, 'pointermove', 470, y)
      pointer(root, 'pointerup', releaseX, y)
      frames()
      // The table snaps to free spots. The sheet's centre belongs near the pointer minus its grab offset.
      expect(Math.abs(centre(sheet)[0] - (releaseX - offset))).toBeLessThan(10)
    } finally { h.stop() }
  })
  // The second garment's spot must count the first at the spot it is moving to, not where it is mid-flight. Pressed
  // inside the first one's 260 ms move, with motion allowed, both must end where they end when the first has landed.
  it('puts a garment sent to the table while the first is still moving where it goes once the first has landed', () => {
    // a button's box is its garment's drawn box, in pixels: its left and right edges are where the garment sits
    const span = (b: HTMLElement) => { const l = parseFloat(b.style.transform.match(/translate\(([-\d.]+)px/)![1]); return [l, l + parseFloat(b.style.width)].map(v => Math.round(v)) }
    function play(seed: number, settle: number) {
      const root = card(900, 600)
      stubMotion(false) // the bug lives in the move; reduced motion lands each garment at once
      const h = startLaundry(root, { text: () => TEXT, random: seeded(seed) })
      try {
        frames()
        const [a, b] = basketButtons(root)
        press(a, 'Enter') // five 20 ms frames: the first garment is still on its way to the table
        frames(settle, 50)
        press(b, 'Enter')
        frames(30, 50)
        return { seed, labels: [a, b].map(x => x.getAttribute('aria-label')), first: span(a), second: span(b) }
      } finally { h.stop(); root.remove() }
    }
    for (const seed of SEEDS) {
      const landed = play(seed, 30)
      expect(landed.labels).toEqual(['TABLE', 'TABLE'])
      expect.soft(play(seed, 0)).toEqual(landed)
    }
  })
  for (const [how, back] of [['pointer', returnByPointer], ['keyboard', returnByKeyboard]] as const) {
    it(`keeps five items on five spots when one is returned (${how}) after its replacement dropped in, even ten times over`, () => {
      const root = card()
      const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
      frames()
      for (let round = 0; round < 10; round++) {
        if (!button(root, 'TABLE')) { press(basketButtons(root)[0], 'Enter'); frames(30, 50) } // to the table; the replacement drops in
        expect(basketButtons(root)).toHaveLength(5)
        back(root)
        frames(30, 50)
        const bs = basketButtons(root)
        expect(bs).toHaveLength(5) // still five focus buttons in the basket
        expect(uniqueSpots(bs)).toBe(5) // on five different spots
        expect(button(root, 'TABLE')).toBeTruthy() // the returned item went to the table instead
      }
      h.stop()
    })
  }

  // An item in the hand keeps its basket slot: a replacement that drops in meanwhile must not take it, or a cancel puts
  // two items on one spot. Several seeds, so the newcomer's pick among the free slots lands on the held one.
  const SEEDS = [1, 2, 3, 4, 5, 6, 7, 8]
  const cancels: [string, (root: HTMLElement, held: HTMLElement) => void][] = [
    ['Escape', (_r, held) => press(held, 'Escape')],
    ['blur (Tab away)', (_r, held) => { held.dispatchEvent(new FocusEvent('blur')); frames(5) }],
  ]
  for (const [name, cancel] of cancels) {
    it(`keeps a held basket item's slot for it through a replacement drop-in, cancelled by ${name}`, () => {
      for (const seed of SEEDS) {
        const root = card()
        const h = startLaundry(root, { text: () => TEXT, random: seeded(seed) })
        frames()
        press(basketButtons(root)[0], 'Enter') // to the table: a replacement is queued for 450 ms on
        const held = basketButtons(root)[0]
        held.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true })) // picked up before it fires
        frames(30, 50) // the replacement drops in
        cancel(root, held)
        frames(30, 50)
        const bs = basketButtons(root)
        expect(bs).toHaveLength(5)
        expect(uniqueSpots(bs)).toBe(5)
        h.stop(); root.remove()
      }
    })
  }
  it('returns an item to the table, without looping, when both the basket and the table are full', () => {
    const root = card()
    let fulls = 0
    const h = startLaundry(root, { text: () => ({ ...TEXT, get table_full() { fulls++; return 'full' } }), random: seeded(12) })
    frames()
    for (let i = 0; i < 12 && !fulls; i++) { press(basketButtons(root)[0], 'Enter'); frames(30, 50) }
    expect(fulls).toBeGreaterThan(0) // the table is full
    frames(30, 50)
    expect(basketButtons(root)).toHaveLength(5)
    const onTable = root.querySelectorAll('.laundry-keys button[aria-label="TABLE"]').length
    fulls = 0
    returnByKeyboard(root) // a full basket refuses it, and the full table takes it back without bouncing it again
    frames(30, 50)
    expect(basketButtons(root)).toHaveLength(5)
    expect(root.querySelectorAll('.laundry-keys button[aria-label="TABLE"]')).toHaveLength(onTable)
    expect(fulls).toBe(0) // no table-full round trip: one call, no recursion
    h.stop()
  })

  it('reallocates the canvas when the display scale changes with no resize, even with no frame running', () => {
    const resolution: { q: string; fn: () => void }[] = []
    vi.stubGlobal('matchMedia', (q: string) => ({
      matches: q.includes('reduced-motion'), media: q, // reduced motion: an idle scene runs no frames
      addEventListener: (_t: string, fn: () => void) => { if (q.includes('resolution')) resolution.push({ q, fn }) },
      removeEventListener: (_t: string, fn: () => void) => { const k = resolution.findIndex(r => r.fn === fn && r.q === q); if (k >= 0) resolution.splice(k, 1) },
    }))
    const root = mount()
    root.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, width: 224, height: 200, right: 224, bottom: 200, toJSON: () => ({}) })
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    const cv = root.querySelector('canvas')!
    const w1 = cv.width
    const was = window.devicePixelRatio
    Object.defineProperty(window, 'devicePixelRatio', { value: (was || 1) * 2, configurable: true })
    try {
      expect(resolution).toHaveLength(1)
      resolution[0].fn() // the window moved to a screen at twice the scale: the old ratio's query stops matching
      expect(cv.width).toBe(w1 * 2) // no frame ran
      expect(resolution[0].q).toContain(`${(was || 1) * 2}dppx`) // and it now watches the new ratio
    } finally { Object.defineProperty(window, 'devicePixelRatio', { value: was, configurable: true }); h.stop() }
    expect(resolution).toHaveLength(0) // stop() removed it
  })

  it('drops a dragged item where it is released, even when the release comes before the next frame', () => {
    const transforms: number[][] = []
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => new Proxy({}, {
      get: (_t, p) => (p === 'setTransform' ? (...a: number[]) => { transforms.push(a) } : p === 'measureText' ? () => ({ width: 1 }) : () => {}),
      set: () => true,
    })) as never)
    const root = card()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(12) })
    frames()
    const at = (x: number, y: number) => ({ clientX: x, clientY: y, pointerId: 1, pointerType: 'mouse', button: 0, bubbles: true, cancelable: true })
    const centre = (b: Element) => { const el = b as HTMLElement, m = el.style.transform.match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/)!; return [parseFloat(m[1]) + parseFloat(el.style.width) / 2, parseFloat(m[2]) + parseFloat(el.style.height) / 2] }
    const b = button(root, 'BASKET')!
    const [bx, by] = centre(b)
    const [, , , sc, ox, oy] = transforms.filter(t => t[0] !== 1).pop()!
    const portrait = root.dataset.layout === 'portrait'
    // two spots over the table, far apart: the drag is drawn at the first, then released at the second in the same frame
    const sx = (wx: number) => ox + wx * sc, sy = oy + ((portrait ? 390 : 300) - 60) * sc
    const first = portrait ? 60 : 380, second = portrait ? 230 : 690
    const cv = root.querySelector('canvas')!
    cv.dispatchEvent(new PointerEvent('pointerdown', at(bx, by)))
    cv.dispatchEvent(new PointerEvent('pointermove', at(sx(first), sy)))
    frames(3, 20)
    cv.dispatchEvent(new PointerEvent('pointermove', at(sx(second), sy)))
    cv.dispatchEvent(new PointerEvent('pointerup', at(sx(second), sy)))
    frames(40, 50)
    const placed = button(root, 'TABLE')!
    const [px] = centre(placed)
    expect(Math.abs(px - sx(second))).toBeLessThan(Math.abs(px - sx(first)))
    h.stop()
  })

  it('anchors the scene just under the counter row, not centred in the pane', () => {
    const { transforms } = recorder()
    const h = startLaundry(card(), { text: () => TEXT, random: seeded(12) })
    frames()
    // setTransform(dpr*s, 0, 0, dpr*s, dpr*ox, dpr*oy): the last call is the scene's. The counter row is 0 px tall in jsdom, so 12 px of margin.
    const scene = transforms.filter(t => t[0] !== 1).pop()!
    expect(scene[5]).toBe(12)
    h.stop()
  })
})

describe('laundry tween loop', () => {
  const tw = (o: Record<string, number>, to: number, dur: number, done?: () => void) => ({ o, from: { x: o.x }, to: { x: to }, t0: 0, dur, ease: (t: number) => t, done })
  it('steps every tween in the frame, even when a finished tween\'s callback cancels an earlier one', () => {
    const early = { x: 0 }, a = { x: 0 }, b = { x: 0 }
    const list = [tw(early, 100, 1000), tw(a, 10, 100, () => { list.splice(0, 1) /* what a done callback's tween() does to an earlier tween on the same key */ }), tw(b, 10, 100)]
    runTweenList(list, 100)
    expect(a.x).toBe(10)
    expect(b.x).toBe(10) // not left for the next frame
    expect(list).toHaveLength(0)
  })

  it('runs a finished tween\'s callback after the frame\'s stepping, in order', () => {
    const calls: string[] = []
    const list = [tw({ x: 0 }, 1, 10, () => calls.push('first')), tw({ x: 0 }, 1, 10, () => calls.push('second'))]
    runTweenList(list, 10)
    expect(calls).toEqual(['first', 'second'])
  })
})

describe('laundry counter', () => {
  // The pile starts on a folded sheet: the count agrees with what the pile shows from the first frame.
  it('starts the count at the folded sheet already on the pile, and counts on from there', () => {
    stubMotion(true)
    const root = mount()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(3) })
    frames()
    expect(root.querySelector('.laundry-count')!.textContent).toBe('F1')
    stackOne(root)
    expect(root.querySelector('.laundry-count')!.textContent).toBe('F2')
    h.stop()
  })
})

describe('laundry pile under the chrome', () => {
  // The keyboard hint sits under the counter row while an item has keyboard focus: the pile is put away before it
  // could reach that line too, not only the counter row.
  function stacksUntilPutAway(hintOn: boolean) {
    stubMotion(true)
    const root = mount()
    root.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, width: 900, height: 600, right: 900, bottom: 600, toJSON: () => ({}) })
    root.querySelector('canvas')!.getBoundingClientRect = root.getBoundingClientRect
    const box = (bottom: number) => () => ({ x: 0, y: 0, left: 0, top: 0, width: 100, height: bottom, right: 100, bottom, toJSON: () => ({}) })
    ;(root.querySelector('.laundry-hud') as HTMLElement).getBoundingClientRect = box(20)
    const hint = root.querySelector('.laundry-hint') as HTMLElement
    hint.getBoundingClientRect = box(260) // a tall hint line, well into the scene
    let full = 0
    const h = startLaundry(root, { text: () => ({ ...TEXT, get pile_full() { full++; return 'pile-full' } }), random: seeded(3) })
    frames()
    let n = 0
    for (; n < 12 && !full; n++) { if (hintOn) hint.classList.add('laundry-on'); else hint.classList.remove('laundry-on'); stackOne(root) }
    h.stop()
    return n
  }
  it('puts the pile away before it reaches the keyboard hint while that shows, not only the counter row', () => {
    const off = stacksUntilPutAway(false), on = stacksUntilPutAway(true)
    expect(on).toBeLessThan(off)
  })
})

describe('laundry hint and layout', () => {
  // The how-to line no longer goes away after the first stack: it is the one hint line until the keyboard hint takes
  // its place (laundry.css), so a pointer player never sees neither.
  it('leaves the how-to line in place across the first stack', () => {
    stubMotion(true)
    const root = mount()
    const h = startLaundry(root, { text: () => TEXT, random: seeded(3) })
    frames()
    const before = root.className
    stackOne(root)
    expect(root.className).toBe(before)
    h.stop()
  })

  it('keeps the basket beside the table on a phone-width pane, and stacks it only when the pane is much taller than wide', () => {
    stubMotion(true)
    const layoutAt = (w: number, h: number) => {
      const root = mount()
      root.getBoundingClientRect = () => ({ width: w, height: h, left: 0, top: 0, right: w, bottom: h, x: 0, y: 0, toJSON: () => ({}) })
      const g = startLaundry(root, { text: () => TEXT, random: seeded(2) })
      frames()
      const out = root.dataset.layout
      g.stop()
      return out
    }
    expect(layoutAt(272, 358)).toBe('landscape')
    expect(layoutAt(240, 480)).toBe('portrait')
  })
})

describe('laundry geometry', () => {
  it('reads the ghost from the product mark: one body outline and two eyes on its right side', () => {
    expect(GHOST_MARK.body.length).toBeGreaterThan(50)
    // Two eyes, left then right: the ghost faces right, so the second eye sits further right.
    const [left, right] = GHOST_MARK.eyes
    expect(right[0]).toBeGreaterThan(left[0])
    for (const [x, y, rx, ry] of GHOST_MARK.eyes) {
      expect(x).toBeGreaterThan(0.5)
      expect(y).toBeGreaterThan(0.2)
      expect(y).toBeLessThan(0.6)
      expect(rx).toBeGreaterThan(0)
      expect(ry).toBeGreaterThan(rx)
    }
  })

  it('a fold turns the flap over the crease and keeps the area', () => {
    const towel: Layer[] = [{ pts: [[-60, -35], [60, -35], [60, 35], [-60, 35]], lines: [] }]
    const { stat, flap } = foldLayers(towel, { ax: 0, at: 20, dir: 1 }, -1)
    expect(area(stat[0].pts) + area(flap[0].pts)).toBeCloseTo(120 * 70)
    expect(Math.max(...flap[0].pts.map(p => p[0]))).toBeLessThanOrEqual(20)
  })
})
