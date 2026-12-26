import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import type { DecisionCard } from '../../api/decisionCards'
import { barReach } from './barSlot'
import { orderCards } from './cardOrder'
import { FLICK, KeySteps, PASS_SHARE, STEP_MS, endGive, keyWay, pullRow, swipeCard, swipeEnds, type SwipeRow } from './cardSwipe'
import { flightAt, flyIcon } from './iconFlight'
import { keepView, rowView } from './rowKeep'
import { RowShift } from './rowShift'
import { TRAY_DEFAULTS, TRAY_SETTINGS_KEY, parseTraySettings, readTraySettings, setTraySettings } from './traySettings'

describe('the icon beside a Bot\'s face', () => {
  // The face's right edge and the space before Search, as Chromium lays them out at each width.
  it.each([[320, 178, 200, null], [360, 198, 240, 4], [390, 213, 270, 10], [430, 233, 310, 10]])('at %ipx a tap stops short of the face', (_width, face, search, reach) => {
    expect(barReach(face, search)).toBe(reach)
  })
})

describe('tray settings', () => {
  afterEach(() => { vi.restoreAllMocks(); localStorage.removeItem(TRAY_SETTINGS_KEY) })

  it.each([null, '', '{', '7', '"left"', 'null', '[]'])('reads %j as the defaults', raw => {
    expect(parseTraySettings(raw)).toEqual(TRAY_DEFAULTS)
  })

  it('keeps each choice it knows, puts the rest at their defaults and drops a place saved before the tray had only one', () => {
    expect(parseTraySettings(JSON.stringify({ position: 'left', minimizeTo: 'moon', expandOnNew: 'yes', newCards: 'last' })))
      .toEqual({ ...TRAY_DEFAULTS, newCards: 'last' })
  })

  it('is read back after a change, and is one object until the next', () => {
    setTraySettings({ minimizeTo: 'corner' })
    expect(readTraySettings()).toEqual({ ...TRAY_DEFAULTS, minimizeTo: 'corner' })
    expect(readTraySettings()).toBe(readTraySettings())
    expect(parseTraySettings(localStorage.getItem(TRAY_SETTINGS_KEY)).minimizeTo).toBe('corner')
  })

  it('holds the choice for the page when the browser keeps nothing', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full') })
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    setTraySettings({ minimizeTo: 'corner' })
    expect(readTraySettings().minimizeTo).toBe('corner')
  })
})

describe('the row order', () => {
  const cards = ['a', 'b', 'c'].map(card_id => ({ card_id }) as DecisionCard)
  const ids = (cs: readonly DecisionCard[]) => cs.map(c => c.card_id).join('')
  it('shows the newest first or last', () => {
    expect(ids(orderCards(cards, 'first', null))).toBe('cba')
    expect(ids(orderCards(cards, 'last', null))).toBe('abc')
  })
  it('keeps the order while a card is open, and a new card goes to the far end', () => {
    expect(ids(orderCards(cards, 'first', ['b', 'a']))).toBe('bac')
    expect(ids(orderCards(cards, 'first', []))).toBe('cba')
  })
})

describe('a swipe let go', () => {
  const pitch = 300
  it('goes on past the line and back before it', () => {
    expect(swipeEnds(-pitch * PASS_SHARE - 1, 0, pitch)).toBe(1)
    expect(swipeEnds(pitch * PASS_SHARE + 1, 0, pitch)).toBe(-1)
    expect(swipeEnds(-pitch * PASS_SHARE + 1, 0, pitch)).toBe(0)
  })
  it('goes on with a flick, and a flick back takes it back', () => {
    expect(swipeEnds(-30, -FLICK, pitch)).toBe(1)
    expect(swipeEnds(-200, FLICK, pitch)).toBe(0)
    expect(swipeEnds(-4, -2, pitch)).toBe(0)
  })
  it('gives less the further it is pulled where no card stands', () => {
    expect(Math.abs(endGive(-100, 390))).toBeLessThan(45)
    expect(endGive(200, 390) / 200).toBeLessThan(endGive(100, 390) / 100)
    expect(endGive(0, 390)).toBe(0)
  })
})

describe('a finger on the row of open cards', () => {
  const ev = (type: string, x: number, y = 0, t = 0) => {
    const e = new MouseEvent(type, { clientX: x, clientY: y, bubbles: true, cancelable: true })
    Object.defineProperty(e, 'timeStamp', { value: t })
    return Object.assign(e, { pointerId: 1, isPrimary: true, pointerType: 'touch' }) as unknown as PointerEvent
  }
  const swipe = (stage: string, tag: 'button' | 'p', to: [number, number], moves = 2) => {
    const card = document.createElement('div')
    card.dataset.testid = 'decision-card'
    card.dataset.stage = stage
    const on = card.appendChild(document.createElement(tag))
    document.body.replaceChildren(card)
    const row = { driver: { pitch: 300, grab: vi.fn(() => true), pull: vi.fn(), letGo: vi.fn() }, host: () => ({}), has: () => true, go: vi.fn(), back: vi.fn() }
    on.addEventListener('pointerdown', e => swipeCard(e as PointerEvent, row as unknown as SwipeRow), { once: true })
    const click = vi.fn()
    on.addEventListener('click', click)
    on.dispatchEvent(ev('pointerdown', 300))
    if (moves > 1) on.dispatchEvent(ev('pointermove', 300 + to[0] / 10, to[1] / 10, 16))
    on.dispatchEvent(ev('pointermove', 300 + to[0], to[1], 32))
    on.dispatchEvent(ev('pointerup', 300 + to[0], to[1], 40))
    on.click()
    return { ...row, click }
  }
  afterEach(() => { document.body.replaceChildren() })

  it.each(['open', 'rest'])('takes the row from a card that is %s, and the press it started as goes nowhere', stage => {
    const r = swipe(stage, 'button', [-200, 0])
    expect(r.go).toHaveBeenCalledWith(1)
    expect(r.click).not.toHaveBeenCalled()
  })
  it('goes on with a flick a browser reports in a single move', () => {
    expect(swipe('open', 'p', [-40, 0], 1).go).toHaveBeenCalledWith(1)
  })
  it('leaves an up or down scroll alone', () => {
    const r = swipe('open', 'p', [-20, -200])
    expect(r.driver.grab).not.toHaveBeenCalled()
    expect(r.go).not.toHaveBeenCalled()
  })
})

describe('the arrow keys', () => {
  const key = (k: string, over: object = {}) => keyWay({ key: k, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false, defaultPrevented: false, target: document.body, ...over })
  it('goes left and right, and leaves chords and other keys alone', () => {
    expect([key('ArrowRight'), key('ArrowLeft'), key('ArrowUp'), key('ArrowRight', { altKey: true })]).toEqual([1, -1, 0, 0])
  })
  it('leaves the answers and a text field their own arrows', () => {
    const group = document.createElement('div')
    group.setAttribute('role', 'radiogroup')
    const radio = group.appendChild(document.createElement('button'))
    expect(key('ArrowRight', { target: radio })).toBe(0)
    expect(key('ArrowRight', { target: document.createElement('input') })).toBe(0)
  })
  it('spaces quick presses and drops one once it is stopped', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const k = new KeySteps(), go = vi.fn()
    k.ask(1, go); k.ask(1, go); k.ask(-1, go)
    expect(go.mock.calls).toEqual([[1]])
    vi.advanceTimersByTime(STEP_MS + 1)
    expect(go.mock.calls).toEqual([[1], [-1]])
    k.ask(1, go)
    k.stop()
    vi.advanceTimersByTime(STEP_MS * 2)
    expect(go).toHaveBeenCalledTimes(2)
  })
})

describe('a finger on the count', () => {
  const ev = (type: string, x: number, t = 0) => {
    const e = new MouseEvent(type, { clientX: x, clientY: 0 })
    Object.defineProperty(e, 'timeStamp', { value: t })
    return Object.assign(e, { pointerId: 1, isPrimary: true, pointerType: 'touch' }) as unknown as PointerEvent
  }
  it.each([['pointerup', 40, 400], ['pointerup', 400, 100], ['pointercancel', 40, 100]] as const)('goes on past the card it is over only when let go moving (%s at %i ms)', (type, t, to) => {
    const strip = document.createElement('div')
    for (const [k, value] of [['scrollWidth', 1000], ['clientWidth', 300]] as const) Object.defineProperty(strip, k, { value })
    for (const at of [0, 100]) {
      const slot = strip.appendChild(document.createElement('div'))
      slot.dataset.testid = 'decision-card-slot'
      Object.defineProperty(slot, 'offsetLeft', { value: at })
    }
    pullRow(ev('pointerdown', 300), strip, true)
    window.dispatchEvent(ev('pointermove', 200, 100 / 3))
    window.dispatchEvent(ev(type, 200, t))
    expect(strip.scrollLeft).toBe(to)
  })
  it('keeps the row loose under a second pull while the first one\u2019s row still glides', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const strip = document.createElement('div')
    for (const [k, value] of [['scrollWidth', 2000], ['clientWidth', 300]] as const) Object.defineProperty(strip, k, { value })
    strip.scrollTo = vi.fn()
    strip.style.scrollSnapType = 'x mandatory'
    const pull = () => { pullRow(ev('pointerdown', 300), strip, false); window.dispatchEvent(ev('pointermove', 200)) }
    pull()
    window.dispatchEvent(ev('pointerup', 200))
    vi.advanceTimersByTime(300)
    pull()
    strip.dispatchEvent(new Event('scrollend'))
    vi.advanceTimersByTime(1000)
    expect(strip.style.scrollSnapType).toBe('none')
    window.dispatchEvent(ev('pointerup', 200))
    vi.advanceTimersByTime(1000)
    expect(strip.style.scrollSnapType).toBe('x mandatory')
  })
})

describe('the row as a card comes', () => {
  /** A row of 100 px cards with a gap of 10, scrolled to *left*. */
  const rowOf = (left: number, ...ids: string[]) => {
    const strip = document.createElement('div')
    ids.forEach((id, i) => {
      const s = document.createElement('div')
      s.dataset.testid = 'decision-card-slot'
      s.dataset.cardId = id
      Object.defineProperty(s, 'offsetLeft', { value: 8 + i * 110 })
      Object.defineProperty(s, 'offsetWidth', { value: 100 })
      strip.append(s)
    })
    strip.scrollLeft = left
    return strip
  }
  it.each([
    ['stays at its start', 0, ['a', 'b', 'c'], 110, ['n', 'a', 'b', 'c'], 0],
    ['keeps the cards in view where they are', 220, ['a', 'b', 'c'], 0, ['n', 'a', 'b', 'c'], 330],
    ['follows the first card in view, not one before it', 110, ['a', 'b', 'c'], 110, ['b', 'c', 'a'], 0],
    ['keeps the rest in place as the first card in view goes', 110, ['a', 'b', 'c'], 110, ['n', 'a', 'c'], 110],
    ['keeps the cards in view as one goes from its far end to its start', 110, ['a', 'b', 'c', 'n'], 110, ['n', 'a', 'b', 'c'], 220],
    ['does not move for a card at its far end', 110, ['a', 'b'], 110, ['a', 'b', 'n'], 110],
  ])('%s', (_what, was, before, snapped, after, to) => {
    const next = rowOf(snapped, ...after)
    keepView(rowView(rowOf(was, ...before)), next)
    expect(next.scrollLeft).toBe(to)
  })
  // Held off after a card that only left, the row would jump to its snap a third of a second later.
  it.each([
    ['one left', ['a', 'b', 'c'], ['a', 'c'], false],
    ['one came', ['a', 'b', 'c'], ['n', 'a', 'b', 'c'], true],
    ['their order changed', ['a', 'b', 'c'], ['c', 'b', 'a'], true],
  ])('stops snapping while the cards travel, and only then: %s', (_what, before, after, held) => {
    const next = rowOf(110, ...after)
    keepView(rowView(rowOf(110, ...before)), next)
    expect(next.hasAttribute('data-loose')).toBe(held)
  })
})

describe('the row\'s cards on their way', () => {
  /** A row 264 px wide with cards at the page's *at*; what each is asked to animate is kept. */
  const rowOf = (at: Record<string, number>) => {
    const strip = document.createElement('div'), asked: Record<string, Keyframe[]> = {}, ways: Animation[] = []
    Object.defineProperty(strip, 'clientWidth', { value: 264 })
    strip.animate = vi.fn()
    for (const [id, left] of Object.entries(at)) {
      const s = document.createElement('div')
      s.dataset.testid = 'decision-card-slot'
      s.dataset.cardId = id
      s.getBoundingClientRect = () => ({ left }) as DOMRect
      s.animate = k => { asked[id] = k as Keyframe[]; const a = { cancel: vi.fn() } as unknown as Animation; ways.push(a); return a }
      strip.append(s)
    }
    return { strip, asked, ways }
  }
  const tray = document.createElement('div')
  const go = (was: Record<string, number>, now: Record<string, number>) => {
    const shift = new RowShift(), row = rowOf(now)
    onTestFinished(() => shift.stop())
    shift.note(tray, rowOf(was).strip)
    shift.run(shift.last, tray, row.strip, null, false)
    return { shift, ...row }
  }

  it('fades in a card that waited further off than the row is wide, and moves the rest', () => {
    const { asked } = go({ a: 0, b: 143, n: 1144 }, { n: 0, a: 143, b: 286 })
    expect(asked.n).toEqual([{ opacity: 0 }, { opacity: 1 }])
    expect(asked.a).toEqual([{ translate: '-143.00px 0' }, { translate: '0 0' }])
  })

  it('tells of every frame until the last card is in its place, then once of the rest', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { shift, ways } = go({ a: 0, b: 143 }, { b: 0, a: 143 }), rest = shift.onRest = vi.fn(), step = shift.onStep = vi.fn()
    ways[0].onfinish?.({} as AnimationPlaybackEvent)
    vi.advanceTimersByTime(40)
    expect([step.mock.calls.length > 1, rest.mock.calls.length]).toEqual([true, 0])
    ways[1].onfinish?.({} as AnimationPlaybackEvent)
    step.mockClear()
    vi.advanceTimersByTime(40)
    expect([step.mock.calls.length, rest.mock.calls.length]).toEqual([0, 1])
  })

  it('puts every card in its place when stopped, and tells nothing', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { shift, ways } = go({ a: 0, b: 143 }, { b: 0, a: 143 }), rest = shift.onRest = vi.fn(), step = shift.onStep = vi.fn()
    shift.stop()
    for (const a of ways) { expect(a.cancel).toHaveBeenCalledOnce(); a.onfinish?.({} as AnimationPlaybackEvent) }
    vi.advanceTimersByTime(40)
    expect([step.mock.calls.length, rest.mock.calls.length]).toEqual([0, 0])
  })
})

describe('the flight to the top bar', () => {
  const tray = { left: 8, top: 700, width: 374, height: 130 }, icon = { left: 300, top: 8, width: 28, height: 28 }
  it('starts on the one and ends on the other, either way', () => {
    expect(flightAt(tray, icon, 0, true).box).toEqual(tray)
    expect(flightAt(tray, icon, 1, true).box).toEqual(icon)
    expect(flightAt(tray, icon, 0, false).box).toEqual(icon)
    expect(flightAt(tray, icon, 1, false).box).toEqual(tray)
  })
  it('never shows an empty plate: the row or the icon reads on every frame', () => {
    for (let u = 0; u <= 1; u += 0.02) {
      for (const toBar of [true, false]) {
        const f = flightAt(tray, icon, u, toBar)
        expect(Math.max(f.row, f.icon)).toBeGreaterThan(0.45)
      }
    }
  })
  it('keeps the tray\u2019s ring and drop shadow on its plate, whole at the tray\u2019s end', () => {
    const shadow = 'rgb(1, 2, 3) 0px 0px 0px 1px, rgba(0, 0, 0, 0.12) 0px 8px 24px 0px'
    const flight = flyIcon({ face: document.createElement('div'), icon: document.createElement('div'), shadow, tray, to: icon, toBar: true, onDone: vi.fn() })
    onTestFinished(() => flight.stop())
    const plate = document.querySelector<HTMLElement>('[data-testid="decision-icon-flight"]')?.firstElementChild as HTMLElement
    expect(plate.style.boxShadow).toBe(shadow)
    expect(Number(plate.style.opacity)).toBe(1)
  })
})
