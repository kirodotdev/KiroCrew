import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import type { DecisionCard } from '../../api/decisionCards'
import { SIDEBAR_EASE, SIDEBAR_MS } from '../../utils/sidebarMotion'
import { orderCards, rowOf } from './cardOrder'
import { FLICK, KeySteps, PASS_SHARE, STEP_MS, endGive, keyWay, pullRow, swipeCard, swipeEnds, type SwipeRow } from './cardSwipe'
import { flightAt, flyIcon, partsIn, still } from './iconFlight'
import { computerPace, type Pace } from './pace'
import { realCard } from './realCard'
import { keepView, rowView } from './rowKeep'
import { RowShift } from './rowShift'
import { TRAY_DEFAULTS, TRAY_SETTINGS_KEY, parseTraySettings, readTraySettings, setTraySettings } from './traySettings'

/** Puts the elements that *html* writes in *el*. */
const fill = (el: Element, html: string) => el.replaceChildren(document.createRange().createContextualFragment(html))

describe('tray settings', () => {
  afterEach(() => { vi.restoreAllMocks(); localStorage.removeItem(TRAY_SETTINGS_KEY) })

  it.each([null, '', '{', '7', '"left"', 'null', '[]'])('reads %j as the defaults', raw => {
    expect(parseTraySettings(raw)).toEqual(TRAY_DEFAULTS)
  })

  it('keeps a choice it knows and drops what it does not know', () => {
    expect(parseTraySettings(JSON.stringify({ colour: 'red', newCards: 'last' })))
      .toEqual({ newCards: 'last' })
  })

  it('is read back after a change, and is one object until the next', () => {
    setTraySettings({ newCards: 'last' })
    expect(readTraySettings()).toEqual({ newCards: 'last' })
    expect(readTraySettings()).toBe(readTraySettings())
    expect(parseTraySettings(localStorage.getItem(TRAY_SETTINGS_KEY)).newCards).toBe('last')
  })

  it('holds the choice for the page when the browser keeps nothing', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full') })
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    setTraySettings({ newCards: 'last' })
    expect(readTraySettings().newCards).toBe('last')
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
  // Two sent one after the other: with the first gone, the second's own number put it past the next card, which was then never opened.
  it('keeps a card on its way out where it stands, also once another one has gone', () => {
    const of = (s: string) => [...s].map(card_id => ({ card_id }) as DecisionCard), out = (id: string, at: number) => ({ card: of(id)[0], at })
    expect(ids(rowOf(of('ade'), [out('b', 1), out('c', 2)], [...'abcde']))).toBe('abcde')
    expect(ids(rowOf(of('ade'), [out('c', 2)], [...'abcde']))).toBe('acde')
    expect(ids(rowOf(of('de'), [out('c', 2)], [...'cde']))).toBe('cde')
    // One not drawn before goes to the place it is given, and one listed again is not put in twice.
    expect(ids(rowOf(of('ab'), [out('x', 1)], [...'ab']))).toBe('axb')
    expect(ids(rowOf(of('ab'), [out('b', 1)], [...'ab']))).toBe('ab')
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
    const row = { driver: { stepTo: () => 300, grab: vi.fn(() => true), pull: vi.fn(), letGo: vi.fn() }, host: () => ({}), has: () => true, go: vi.fn(), back: vi.fn() }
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
  it('goes at each press at once, spaces a held key, and drops its step once it is stopped', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const k = new KeySteps(), go = vi.fn()
    k.ask(1, go); k.ask(1, go); k.ask(-1, go)
    expect(go.mock.calls).toEqual([[1], [1], [-1]])
    k.ask(1, go, true); k.ask(1, go, true)
    expect(go).toHaveBeenCalledTimes(3)
    vi.advanceTimersByTime(STEP_MS + 1)
    expect(go).toHaveBeenCalledTimes(4)
    k.ask(1, go, true)
    k.stop()
    vi.advanceTimersByTime(STEP_MS * 2)
    expect(go).toHaveBeenCalledTimes(4)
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
    const strip = document.createElement('div'), asked: Record<string, Keyframe[]> = {}, ways: Animation[] = [], times: KeyframeAnimationOptions[] = []
    Object.defineProperty(strip, 'clientWidth', { value: 264 })
    strip.animate = vi.fn()
    for (const [id, left] of Object.entries(at)) {
      const s = document.createElement('div')
      s.dataset.testid = 'decision-card-slot'
      s.dataset.cardId = id
      s.getBoundingClientRect = () => ({ left }) as DOMRect
      s.animate = (k, how) => { asked[id] = k as Keyframe[]; times.push(how as KeyframeAnimationOptions); const a = { cancel: vi.fn() } as unknown as Animation; ways.push(a); return a }
      strip.append(s)
    }
    return { strip, asked, ways, times }
  }
  const tray = document.createElement('div')
  const go = (was: Record<string, number>, now: Record<string, number>, pace?: Pace) => {
    const shift = new RowShift(), row = rowOf(now)
    onTestFinished(() => shift.stop())
    shift.note(tray, rowOf(was).strip)
    shift.run(shift.last, tray, row.strip, null, false, pace)
    return { shift, ...row }
  }

  it('fades in a card that waited further off than the row is wide, and moves the rest', () => {
    const { asked } = go({ a: 0, b: 143, n: 1144 }, { n: 0, a: 143, b: 286 })
    expect(asked.n).toEqual([{ opacity: 0 }, { opacity: 1 }])
    expect(asked.a).toEqual([{ translate: '-143.00px 0' }, { translate: '0 0' }])
  })

  it('on a computer the cards make place, and the new one comes, as the sidebar opens', () => {
    const { times } = go({ a: 0, b: 143 }, { n: 0, a: 143, b: 286 }, computerPace(true))
    expect(times).toHaveLength(3)
    for (const how of times) expect(how).toEqual({ duration: SIDEBAR_MS, easing: `cubic-bezier(${SIDEBAR_EASE.join(', ')})` })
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

describe('a sideways finger on a phone\u2019s open card', () => {
  it('is left to the row over every box in the card that scrolls: each asks for itself', () => {
    const css = readFileSync(join(__dirname, 'tray.css'), 'utf-8').replace(/\/\*[\s\S]*?\*\//g, '')
    const rule = css.split('}').find(r => r.includes('[data-phone-row]') && /touch-action:\s*pan-y\s*;/.test(r)) ?? ''
    // The evidence and the answers (`DecisionCardBody`), and `CuedScrollBox`: the words an answer sends (`SentWords`).
    for (const box of ['[data-card-evidence]', '[data-card-answers]', '[data-cued-scroll]']) expect(rule).toContain(box)
  })
})

describe('a card beside a phone\u2019s open one', () => {
  // The recording of 12-27: Send turned purple on the way and grey once there.
  it('is dimmed as one: no button of it takes another colour for where it stands', () => {
    const css = readFileSync(join(__dirname, 'tray.css'), 'utf-8').replace(/\/\*[\s\S]*?\*\//g, '')
    const sends = css.split('}').filter(r => r.includes('[data-decision-send]'))
    expect(sends.map(r => r.split('{')[1].trim())).toEqual(['transition-property: transform;'])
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
  // The recording of 12-26: the icon's face and number passed over the small cards' words.
  it('carries the faces and the number, once each, from their place in the tray to theirs in the icon', () => {
    const box = (el: HTMLElement, l: number, t: number, w: number, h: number) => { el.getBoundingClientRect = () => new DOMRect(l, t, w, h); return el }
    const end = (b: typeof tray, faces: number[], n: number[]) => {
      const el = box(document.createElement('div'), b.left, b.top, b.width, b.height)
      for (const [k, [x, y, w, h]] of [['faces', faces], ['n', n]] as const) { const e = document.createElement('i'); e.dataset.fly = k; el.append(box(e, b.left + x, b.top + y, w, h)) }
      return el
    }
    const face = end(tray, [16, 40, 28, 28], [51, 43, 14, 22]), pill = end(icon, [4, 4, 20, 20], [28, 3, 22, 22])
    const flight = flyIcon({ face: still(face), icon: still(pill), shadow: '', tray, to: icon, trayParts: partsIn(face), toParts: partsIn(pill), toBar: true, onDone: vi.fn() })
    onTestFinished(() => flight.stop())
    const root = document.querySelector<HTMLElement>('[data-testid="decision-icon-flight"]')!
    const drawn = [...root.querySelectorAll<HTMLElement>('[data-fly]')].filter(e => e.style.visibility !== 'hidden')
    expect(drawn.map(e => e.dataset.fly)).toEqual(['faces', 'n'])
    expect(drawn[0].style.transform).toContain('translate(16.00px, 54.00px)')
    expect(drawn[1].style.transform).toContain('translate(58.00px, 54.00px)')
  })
  it('fades the rest of the tray where it stands by the middle of an open card\u2019s way', () => {
    expect(flightAt(tray, icon, 0, true, true)).toMatchObject({ row: 1, rest: 1 })
    const half = Array.from({ length: 101 }, (_, i) => flightAt(tray, icon, i / 100, true, true)).find(f => f.p >= 0.5)
    expect(half?.rest).toBe(0)
  })
  // The film of 12-27: the card was an empty plate for its first frames, while the cards beside it had their words.
  it.each([true, false])('shows an open card\u2019s words from the first frame of its way to the last (to the bar: %s)', toBar => {
    for (let u = 0.01; u < 1; u += 0.01) {
      const f = flightAt(tray, icon, u, toBar, true)
      expect(f.row).toBeCloseTo(1 - f.p, 6)
      expect(f.row).toBeGreaterThan(0)
    }
  })
  it('draws an open card\u2019s ground once, in the card\u2019s own colour', () => {
    const card = document.createElement('article'), pill = document.createElement('div')
    fill(card, '<div data-card-cover="" style="background-color: rgb(250, 240, 220); border-radius: 20px"></div>')
    document.body.append(card)
    onTestFinished(() => card.remove())
    const cover = card.firstElementChild as HTMLElement, set = vi.spyOn(cover.style, 'setProperty')
    const flight = flyIcon({ face: realCard({ card, rest: tray }), icon: pill, shadow: '', tray, to: icon, toBar: true, onDone: vi.fn() })
    onTestFinished(() => flight.stop())
    expect([...document.querySelector('[data-testid="decision-icon-flight"]')!.children]).toEqual([pill])
    expect(set).toHaveBeenCalledWith('background-color', expect.stringContaining('rgb(250, 240, 220) 100.0%'))
    expect(cover.style.borderRadius).toBe('20px')
  })
  // The film of 12-27: on a dark page a light card's ring stayed light round its darkening ground.
  it.each([true, false])('takes an open card\u2019s ring to the page\u2019s own along with its ground (to the bar: %s)', toBar => {
    vi.useFakeTimers()
    document.documentElement.style.setProperty('--border', '#333344')
    const card = document.createElement('article')
    fill(card, '<div data-card-cover="" style="background-color: rgb(227, 245, 246); --border: #c5dadd;"></div>')
    document.body.append(card)
    onTestFinished(() => { vi.useRealTimers(); document.documentElement.style.removeProperty('--border'); card.remove() })
    const cover = card.firstElementChild as HTMLElement, set = vi.spyOn(cover.style, 'setProperty')
    const flight = flyIcon({ face: realCard({ card, rest: tray }), icon: document.createElement('div'), shadow: '', tray, to: icon, toBar, pace: { ms: 200, ease: [0, 0, 1, 1], curve: u => u }, onDone: vi.fn() })
    onTestFinished(() => flight.stop())
    vi.advanceTimersByTime(96)
    const last = (name: string) => set.mock.calls.filter(c => c[0] === name).at(-1)?.[1] ?? ''
    const share = (v: string) => Number(/ ([\d.]+)%/.exec(v)?.[1])
    expect(last('--border')).toMatch(/^color-mix\(in srgb, #c5dadd [\d.]+%, #333344\)$/)
    expect(share(last('--border'))).toBe(share(last('background-color')))
    expect(share(last('--border'))).toBeGreaterThan(20)
    expect(share(last('--border'))).toBeLessThan(80)
    flight.stop()
    expect(cover.style.getPropertyValue('--border')).toBe('#c5dadd')
  })
  // Its Bot's own drawing stands in a frame, which a copy or another parent would load again: empty all the way.
  it.each([true, false])('flies the open card itself, never moved from its parent, and leaves it as it was (to the bar: %s)', toBar => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const row = document.createElement('div')
    fill(row, '<article id="a" style="top: 5px;"><div data-card-cover="" style="opacity: 1;"></div><div data-card-layer="" style="opacity: var(--leave, 1);"><iframe title="art"></iframe></div><i data-fly="rider"></i></article><article id="b" style="opacity: 0.5;"></article><div id="gear"></div>')
    document.body.append(row)
    onTestFinished(() => row.remove())
    const was = row.innerHTML, frame = row.querySelector('iframe')!, moved = new MutationObserver(() => {}), at = (q: string) => row.querySelector<HTMLElement>(q)!
    moved.observe(row, { childList: true, subtree: true })
    at('#b').getBoundingClientRect = () => new DOMRect(200, 700, 300, 130)
    const back = vi.fn()
    const flight = flyIcon({
      face: realCard({ card: at('#a'), rest: tray, beside: [at('#b')], fades: [at('#gear')] }), icon: document.createElement('div'), shadow: '', tray, to: icon, toBar,
      pace: { ms: 200, ease: [0, 0, 1, 1], curve: u => u }, onDone: () => back(row.innerHTML.replaceAll(' style=""', '')),
    })
    onTestFinished(() => flight.stop())
    vi.advanceTimersByTime(96)
    const share = (q: string) => Number(at(q).style.opacity)
    expect(at('#a').style.visibility).toBe('visible')
    expect(share('[data-card-layer]')).toBeGreaterThan(0.3)
    expect(share('[data-card-layer]')).toBeLessThan(0.7)
    expect([share('#b'), share('#gear')]).toEqual([share('[data-card-layer]'), share('[data-card-layer]')])
    expect(document.querySelectorAll('iframe')).toHaveLength(1)
    vi.advanceTimersByTime(200)
    // Before the tray is told that it is there.
    expect(back).toHaveBeenCalledExactlyOnceWith(was)
    expect(row.querySelector('iframe')).toBe(frame)
    expect(moved.takeRecords()).toEqual([])
  })
  // The film of 12-27: after an answer the pill stood in the bar already, and a second one came down beside it.
  // Then the card only faded beside it. It becomes the pill, as before any answer, and the one that stood there goes first.
  it.each([true, false])('makes an open card the pill, the only one at any time (one stood there already: %s)', stands => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const card = document.createElement('article'), pill = document.createElement('div')
    fill(card, '<i data-fly="rider"></i>')
    fill(pill, '<i data-fly="faces"></i><i data-fly="n"></i>')
    const part = { x: 0, y: 0, size: 20 }, stood = stands ? document.createElement('div') : null
    const flight = flyIcon({ face: realCard({ card, rest: tray }), icon: pill, shadow: '', tray, to: icon, trayParts: { rider: part }, toParts: { faces: part, n: part }, toBar: true, stood, pace: { ms: 200, ease: [0, 0, 1, 1], curve: u => u }, onDone: vi.fn() })
    onTestFinished(() => flight.stop())
    const root = document.querySelector<HTMLElement>('[data-testid="decision-icon-flight"]')!
    const coming = () => [pill, ...root.querySelectorAll<HTMLElement>(':scope > [data-fly=faces], :scope > [data-fly=n]')].map(e => Number(e.style.opacity))
    if (stood) expect(stood.style.opacity).toBe('1.000')
    for (let ms = 16; ms <= 176; ms += 16) {
      vi.advanceTimersByTime(16)
      if (stood) expect(Math.min(Number(stood.style.opacity), Math.max(...coming()))).toBe(0)
    }
    expect(coming().map(Math.round)).toEqual([1, 1, 1])
    vi.advanceTimersByTime(48)
    // The one that stood there is drawn again as the flight goes.
    expect(root.isConnected).toBe(false)
    if (stood) expect(stood.style.opacity).toBe('')
  })
  it('copies no frame: an empty box of its size stands there', () => {
    const card = document.createElement('article'), frame = document.createElement('iframe')
    Object.defineProperties(frame, { offsetWidth: { value: 300 }, offsetHeight: { value: 80 } })
    frame.className = 'art'
    card.append(frame)
    const box = still(card).firstElementChild as HTMLElement
    expect([box.tagName, box.className, box.style.width, box.style.height]).toEqual(['DIV', 'art', '300px', '80px'])
    expect(card.firstElementChild).toBe(frame)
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
