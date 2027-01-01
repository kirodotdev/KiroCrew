import { afterEach, describe, expect, it, vi } from 'vitest'
import { WIDGET_KIT_ASSETS } from '../lib/widgetKitAssets'

afterEach(() => { vi.useRealTimers() })

type Options = { width?: number; style?: string | Record<string, string>; color?: { range?: string[] }; marginLeft?: number }
type Spec = Options | (() => Options)
interface Kit {
  bind: (root: Element, fn: (values: Record<string, unknown>) => void) => { values: () => Record<string, unknown> }
  chart: (el: Element, spec: Spec) => { update: (spec: Spec) => void }
}

function setup(html: string) {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  Object.defineProperty(doc, 'readyState', { value: 'complete' })
  const plot = vi.fn(() => doc.createElement('svg'))
  const win = { KC: undefined as Kit | undefined, Plot: { plot }, matchMedia: () => ({ matches: false }) }
  const observers: Observer[] = []
  class Observer {
    disconnect = vi.fn()
    observe = vi.fn()
    constructor(public callback: () => void) { observers.push(this) }
  }
  const interval = vi.fn()
  new Function('document', 'window', 'ResizeObserver', 'getComputedStyle', 'innerWidth', 'setInterval', WIDGET_KIT_ASSETS.runtime)(
    doc, win, Observer, getComputedStyle, 800, interval,
  )
  const el = <T extends Element = HTMLElement>(selector: string) => {
    const found = doc.querySelector<T>(selector)
    if (!found) throw new Error('Missing fixture: ' + selector)
    return found
  }
  return { doc, el, kit: win.KC!, plot, observers, interval }
}

function emit(el: Element, type: string) {
  el.dispatchEvent(new Event(type, { bubbles: true }))
}

describe('widget kit controls', () => {
  it('reads only checked radios, every selected option, and scalar single selects', () => {
    const { kit, el } = setup('<form class="kc"><input type="radio" name="plan" value="basic" checked><input type="radio" name="plan" value="pro"><select name="filters" multiple><option selected>a</option><option selected>b</option><option>c</option></select><select name="single"><option selected>x</option></select></form>')
    const callback = vi.fn()
    const bound = kit.bind(el('form'), callback)
    expect(bound.values()).toEqual({ plan: 'basic', filters: ['a', 'b'], single: 'x' })
    el<HTMLInputElement>('[value="basic"]').checked = false
    el<HTMLInputElement>('[value="pro"]').checked = true
    emit(el('[value="pro"]'), 'change')
    expect(callback).toHaveBeenLastCalledWith({ plan: 'pro', filters: ['a', 'b'], single: 'x' })
    el<HTMLInputElement>('[value="pro"]').checked = false
    expect(bound.values()).not.toHaveProperty('plan')
  })

  it.each(['', ' data-format="Plan: {}"', ' data-format="int"'])('leaves missing radio outputs empty (%s)', format => {
    const { kit, el } = setup('<form class="kc"><input type="radio" name="plan" value="0"><output data-out="plan"' + format + '>stale</output></form>')
    const callback = vi.fn()
    const bound = kit.bind(el('form'), callback)
    expect(bound.values()).not.toHaveProperty('plan')
    expect(callback).toHaveBeenLastCalledWith({})
    expect(el('output').textContent).toBe('')

    el<HTMLInputElement>('input').checked = true
    emit(el('input'), 'change')
    expect(el('output').textContent).toBe(format.includes('{}') ? 'Plan: 0' : '0')
    expect(callback).toHaveBeenLastCalledWith({ plan: '0' })

    el<HTMLInputElement>('input').checked = false
    emit(el('input'), 'change')
    expect(bound.values()).not.toHaveProperty('plan')
    expect(callback).toHaveBeenLastCalledWith({})
    expect(el('output').textContent).toBe('')
  })

  it.each(['checkbox', 'radio', 'range', 'number', 'text', 'select', 'textarea'])('updates once for an input/change pair on %s', type => {
    const field = type === 'select' ? '<select name="v"><option>a</option></select>' : type === 'textarea' ? '<textarea name="v"></textarea>' : '<input name="v" type="' + type + '">'
    const { kit, el } = setup('<form class="kc">' + field + '</form>')
    const callback = vi.fn()
    kit.bind(el('form'), callback)
    callback.mockClear()
    emit(el('[name]'), 'input')
    emit(el('[name]'), 'change')
    expect(callback).toHaveBeenCalledTimes(1)
  })

  it('refreshes values, outputs and range fills after the owning form resets', () => {
    vi.useFakeTimers()
    const { kit, el } = setup('<form><div class="kc"><input type="range" name="v" min="0" max="100" value="25"><output data-out="v"></output></div></form>')
    const callback = vi.fn()
    kit.bind(el('.kc'), callback)
    el<HTMLInputElement>('input').value = '80'
    emit(el('input'), 'input')
    callback.mockClear()
    el<HTMLFormElement>('form').reset()
    vi.runOnlyPendingTimers()
    expect(callback).toHaveBeenCalledExactlyOnceWith({ v: 25 })
    expect(el('output').textContent).toBe('25')
    expect(el('input').style.getPropertyValue('--fill')).toBe('25%')
  })

  it('does not refresh a cancelled reset', () => {
    vi.useFakeTimers()
    const { kit, el } = setup('<form class="kc"><input name="v" value="default"></form>')
    const callback = vi.fn()
    kit.bind(el('form'), callback)
    el('form').addEventListener('reset', event => event.preventDefault())
    callback.mockClear()
    el<HTMLFormElement>('form').reset()
    vi.runOnlyPendingTimers()
    expect(callback).not.toHaveBeenCalled()
  })

  it('waits past the reset event microtask checkpoint before reading defaults', async () => {
    vi.useFakeTimers()
    const { kit, el } = setup('<form class="kc"><input name="v" value="default"></form>')
    const callback = vi.fn()
    kit.bind(el('form'), callback)
    el<HTMLInputElement>('input').value = 'edited'
    callback.mockClear()
    emit(el('form'), 'reset')
    await Promise.resolve() // Native event callbacks can checkpoint before the reset default action.
    expect(callback).not.toHaveBeenCalled()
    el<HTMLInputElement>('input').value = 'default'
    vi.runOnlyPendingTimers()
    expect(callback).toHaveBeenCalledExactlyOnceWith({ v: 'default' })
  })

  it('does not fill ranges outside a kit root, even when explicitly bound', () => {
    const { kit, el } = setup('<div class="kc"><input id="inside" type="range" value="25"></div><form><input id="outside" name="v" type="range" value="75"></form>')
    kit.bind(el('form'), vi.fn())
    emit(el('#outside'), 'input')
    expect(el('#outside').style.getPropertyValue('--fill')).toBe('')
    expect(el('#inside').style.getPropertyValue('--fill')).toBe('25%')
    el<HTMLInputElement>('#inside').value = '40'
    emit(el('#inside'), 'input')
    expect(el('#inside').style.getPropertyValue('--fill')).toBe('40%')
  })
})

describe('widget kit charts', () => {
  it('disconnects the previous observer and prevents stale draws after re-charting', () => {
    const { kit, el, plot, observers } = setup('<div class="kc"><div id="chart"></div></div>')
    const container = el('#chart')
    let width = 600
    Object.defineProperty(container, 'clientWidth', { get: () => width })
    const previous = kit.chart(container, { marginLeft: 10 })
    kit.chart(container, { marginLeft: 20 })
    expect(observers).toHaveLength(2)
    expect(observers[0].disconnect).toHaveBeenCalledOnce()
    expect(observers[1].observe).toHaveBeenCalledExactlyOnceWith(container)
    plot.mockClear()
    width = 320
    observers[0].callback()
    previous.update({ marginLeft: 99 })
    observers[1].callback()
    expect(plot).toHaveBeenCalledTimes(1)
    expect(plot).toHaveBeenLastCalledWith(expect.objectContaining({ width: 320, marginLeft: 20 }))
  })

  it.each([false, true])('copies resolved options before applying defaults (factory: %s)', factory => {
    const { kit, el, plot, observers } = setup('<div class="kc"><div id="chart"></div></div>')
    let width = 600
    Object.defineProperty(el('#chart'), 'clientWidth', { get: () => width })
    const options = Object.freeze({ style: Object.freeze({ color: 'red' }), color: Object.freeze({ range: ['blue'] }) })
    kit.chart(el('#chart'), factory ? () => options : options)
    width = 320
    observers[0].callback()
    expect(plot).toHaveBeenLastCalledWith(expect.objectContaining({ width: 320, style: expect.objectContaining({ color: 'red' }) }))
    expect(options).toEqual({ style: { color: 'red' }, color: { range: ['blue'] } })
  })

  it('allows a new chart after a factory fails before installing its observer', () => {
    const { kit, el, plot, observers } = setup('<div class="kc"><div id="chart"></div></div>')
    expect(() => kit.chart(el('#chart'), () => { throw new Error('Invalid plot') })).toThrow('Invalid plot')
    kit.chart(el('#chart'), { marginLeft: 20 })
    expect(observers).toHaveLength(1)
    expect(plot).toHaveBeenCalledOnce()
  })

  it.each(['factory', 'plot'])('keeps the displayed chart responsive when its replacement %s throws', failure => {
    const { kit, el, plot, observers } = setup('<div class="kc"><div id="chart"></div></div>')
    const container = el('#chart')
    let width = 600
    Object.defineProperty(container, 'clientWidth', { get: () => width })
    const previous = kit.chart(container, { marginLeft: 10 })
    const displayed = container.firstChild
    const fail = () => { throw new Error('Invalid replacement') }
    if (failure === 'plot') plot.mockImplementationOnce(fail)
    expect(() => kit.chart(container, failure === 'factory' ? fail : { marginLeft: 20 })).toThrow('Invalid replacement')
    expect(container.firstChild).toBe(displayed)
    expect(observers).toHaveLength(1)
    expect(observers[0].disconnect).not.toHaveBeenCalled()

    plot.mockClear()
    width = 320
    observers[0].callback()
    expect(plot).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ width: 320, marginLeft: 10 }))
    previous.update({ marginLeft: 15 })
    expect(plot).toHaveBeenLastCalledWith(expect.objectContaining({ width: 320, marginLeft: 15 }))
  })

  it('preserves string-valued Plot styles', () => {
    const { kit, el, plot } = setup('<div class="kc"><div id="chart"></div></div>')
    kit.chart(el('#chart'), { style: 'color: red; font-size: 18px' })
    expect(plot).toHaveBeenCalledWith(expect.objectContaining({ style: 'color: red; font-size: 18px' }))
  })
})

describe('widget kit tabs and steppers', () => {
  it('initializes tabs on the kit root and ignores nested selected tabs', () => {
    const { el } = setup('<div class="kc" data-tabs><section data-tabs><button data-tab="inner" aria-selected="true"></button><div data-panel="inner"></div></section><button id="first" data-tab="a"></button><button id="second" data-tab="b"></button><div data-panel="a"></div><div data-panel="b"></div></div>')
    expect(el('#first').getAttribute('aria-selected')).toBe('true')
    expect(el('[data-panel="a"]').hidden).toBe(false)
    expect(el('[data-panel="b"]').hidden).toBe(true)
    emit(el('#second'), 'click')
    expect(el('[data-panel="a"]').hidden).toBe(true)
    expect(el('[data-panel="b"]').hidden).toBe(false)
    expect(el('[data-panel="inner"]').hidden).toBe(false)
  })

  it('initializes a stepper on the kit root', () => {
    const { el } = setup('<div class="kc" data-stepper><div data-step id="one"></div><div data-step id="two"></div><button data-prev></button><button data-next></button><span data-step-label></span></div>')
    expect(el('#two').hidden).toBe(true)
    expect(el<HTMLButtonElement>('[data-prev]').disabled).toBe(true)
    emit(el('[data-next]'), 'click')
    expect(el('#one').hidden).toBe(true)
    expect(el('#two').hidden).toBe(false)
    expect(el('[data-step-label]').textContent).toBe('2 / 2')
  })

  it('leaves empty steppers inert without autoplay or a misleading label', () => {
    const { el, interval } = setup('<div class="kc" data-stepper data-autoplay><button data-prev></button><button data-next></button><button data-goto="0"></button><button data-play aria-pressed="true"></button><span data-step-label>stale</span></div>')
    for (const selector of ['[data-prev]', '[data-next]', '[data-goto]', '[data-play]']) expect(el<HTMLButtonElement>(selector).disabled).toBe(true)
    expect(el('[data-step-label]').textContent).toBe('')
    expect(el('[data-play]').getAttribute('aria-pressed')).toBe('false')
    expect(interval).not.toHaveBeenCalled()
  })
})

describe('widget kit tooltips', () => {
  it('shows on focus, preserves other descriptions, and dismisses on blur or Escape', () => {
    const { doc, el } = setup('<div class="kc"><span id="existing">Help</span><button data-tooltip="Details" aria-describedby="existing"></button></div>')
    emit(el('button'), 'focusin')
    const tip = el('[role="tooltip"]')
    expect(tip.textContent).toBe('Details')
    expect(tip.hidden).toBe(false)
    expect(el('button').getAttribute('aria-describedby')).toBe('existing ' + tip.id)
    expect(doc.getElementById(tip.id)).toBe(tip)
    emit(el('button'), 'focusout')
    expect(tip.hidden).toBe(true)
    expect(el('button').getAttribute('aria-describedby')).toBe('existing')
    emit(el('button'), 'focusin')
    el('button').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    expect(tip.hidden).toBe(true)
    expect(el('button').getAttribute('aria-describedby')).toBe('existing')
  })

  it('shows on hover only for triggers within a kit root', () => {
    const { doc, el } = setup('<div class="kc"><button id="inside" data-tooltip="Kit"></button></div><button id="outside" data-tooltip="Other"></button>')
    emit(el('#outside'), 'pointerover')
    expect(doc.querySelector('[role="tooltip"]')).toBeNull()
    emit(el('#inside'), 'pointerover')
    expect(el('[role="tooltip"]').hidden).toBe(false)
    expect(el('[role="tooltip"]').parentElement).toBe(el('.kc'))
    emit(el('#inside'), 'pointerout')
    expect(el('[role="tooltip"]').hidden).toBe(true)
    expect(el('#inside').hasAttribute('aria-describedby')).toBe(false)
  })
})
