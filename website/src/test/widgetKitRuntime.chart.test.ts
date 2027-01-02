import { afterEach, describe, expect, it, vi } from 'vitest'
import { WIDGET_KIT_ASSETS } from '../lib/widgetKitAssets'

// Evaluate the frame's runtime against Plot-shaped SVG, without a network or timer.
const DIM = 'rgb(1, 2, 3)'
const TEXT = 'rgb(9, 9, 9)'
const SERIES = 'rgb(20, 80, 120)'
type ChartHandle = { update: (spec?: object) => void }
type KitWindow = Window & { KC?: { chart: (el: Element, spec: object) => ChartHandle }; Plot?: unknown }

function plotSvg(): SVGSVGElement {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  for (const [label, paint, child, text] of [
    ['y-axis tick', 'stroke', 'path', ''],
    ['y-axis tick label', 'fill', 'text', '10%'],
    ['y-axis label', 'fill', 'text', 'rate'],
    ['y-grid', 'stroke', 'line', ''],
    ['text', 'fill', 'text', '41'],
  ]) {
    const group = document.createElementNS(svg.namespaceURI, 'g')
    group.setAttribute('aria-label', label)
    group.setAttribute(paint, 'currentColor')
    const mark = document.createElementNS(svg.namespaceURI, child)
    mark.textContent = text
    group.append(mark)
    svg.append(group)
  }
  return svg
}

function setup(edit: (svg: SVGSVGElement) => void = () => {}) {
  vi.stubGlobal('getComputedStyle', (el: HTMLElement) => ({ color: el.style.color === 'var(--dim)' ? DIM : TEXT, fontFamily: 'sans-serif' }))
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const plot = vi.fn(() => {
    const svg = plotSvg()
    edit(svg)
    return svg
  })
  const w = window as KitWindow
  w.Plot = { plot }
  const root = document.createElement('div')
  root.className = 'kc'
  const el = document.createElement('div')
  el.className = 'chart'
  root.append(el)
  document.body.replaceChildren(root)
  // Unrelated tooltip/tab/range listeners must not leak into another test.
  vi.spyOn(document, 'addEventListener').mockImplementation(() => {})
  new Function(WIDGET_KIT_ASSETS.runtime)()
  const axis = (label: string) => el.querySelector<SVGGElement>(`[aria-label="${label}"]`)!
  return { el, plot, axis, chart: (spec: object = {}) => w.KC!.chart(el, spec) }
}

describe('widget kit chart theme', () => {
  afterEach(() => {
    const w = window as KitWindow
    delete w.KC
    delete w.Plot
    document.body.replaceChildren()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('dims default ticks but keeps labels on the readable plot text colour', () => {
    const { chart, axis, plot } = setup()
    chart({ marks: [] })
    expect(plot).toHaveBeenCalledWith(expect.objectContaining({ style: expect.objectContaining({ color: TEXT }) }))
    expect(axis('y-axis tick').getAttribute('stroke')).toBe(DIM)
    for (const label of ['y-axis tick label', 'y-axis label', 'text']) {
      expect(axis(label).getAttribute('fill')).toBe('currentColor')
    }
  })

  it.each([null, 'inherit', 'currentColor'])('themes inherited tick stroke %s', paint => {
    const { chart, axis } = setup(svg => {
      const tick = svg.querySelector('[aria-label="y-axis tick"]')!
      if (paint === null) tick.removeAttribute('stroke')
      else tick.setAttribute('stroke', paint)
    })
    chart()
    expect(axis('y-axis tick').getAttribute('stroke')).toBe(DIM)
  })

  it('preserves explicit axis strokes and fills on the first draw and update', () => {
    const { chart, axis } = setup(svg => {
      svg.querySelector('[aria-label="y-axis tick"]')!.setAttribute('stroke', SERIES)
      for (const label of ['y-axis tick label', 'y-axis label']) {
        svg.querySelector(`[aria-label="${label}"]`)!.setAttribute('fill', SERIES)
      }
    })
    const handle = chart()
    for (let draw = 0; draw < 2; draw++) {
      expect(axis('y-axis tick').getAttribute('stroke')).toBe(SERIES)
      expect(axis('y-axis tick label').getAttribute('fill')).toBe(SERIES)
      expect(axis('y-axis label').getAttribute('fill')).toBe(SERIES)
      if (draw === 0) handle.update({ marks: [] })
    }
  })

  it.each(['stroke', 'color'] as const)('preserves explicit axis inline %s', property => {
    const { chart, axis } = setup(svg => {
      svg.querySelector<SVGGElement>('[aria-label="y-axis tick"]')!.style[property] = SERIES
      svg.querySelector<SVGGElement>('[aria-label="y-axis tick label"]')!.style.fill = SERIES
    })
    chart()
    expect(axis('y-axis tick').style[property]).toBe(SERIES)
    expect(axis('y-axis tick').getAttribute('stroke')).toBe('currentColor')
    expect(axis('y-axis tick label').style.fill).toBe(SERIES)
  })

  it('dims an inline currentColor tick stroke', () => {
    const { chart, axis } = setup(svg => {
      svg.querySelector<SVGGElement>('[aria-label="y-axis tick"]')!.style.stroke = 'currentColor'
    })
    chart()
    expect(axis('y-axis tick').style.stroke).toBe(DIM)
  })

  it.each([{ color: SERIES }, `color: ${SERIES}`])('preserves caller plot colour %j', style => {
    const { chart, axis } = setup()
    chart({ style })
    expect(axis('y-axis tick').getAttribute('stroke')).toBe('currentColor')
    expect(axis('y-axis tick label').getAttribute('fill')).toBe('currentColor')
  })
})
