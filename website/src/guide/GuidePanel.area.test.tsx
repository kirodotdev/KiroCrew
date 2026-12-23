/**
 * With an `area` (an app's page area), the whole guide card stays inside it on
 * every side, waiting for its control (the chip) or anchored next to it.
 *
 * happy-dom lays nothing out: the card's height is faked from its content
 * height cut to its `maxHeight`, as a browser would, and its box is read back
 * from the style the panel sets.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { GuidePanel, PANEL_MARGIN, type Box } from './GuideLayer'
import type { GuideRect } from './useGuideStepTracker'

type Viewport = { width: number; height: number }
const DESK: Viewport = { width: 1440, height: 900 }
const PHONE: Viewport = { width: 390, height: 844 }
// The class `bottom-safe-offset-4` with no safe-area inset.
const CLASS_BOTTOM = 16

let contentHeight = 180
const observers: ResizeObserverCallback[] = []

function setViewport({ width, height }: Viewport) {
  Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: width })
  Object.defineProperty(window, 'innerHeight', { writable: true, configurable: true, value: height })
}

/** The cap a browser applies: a plain px value, or the calc with a 0 safe-area inset. */
function cap(maxHeight: string): number {
  if (maxHeight.endsWith('px') && !maxHeight.includes('(')) return parseFloat(maxHeight)
  const inner = /calc\((-?[\d.]+)px/.exec(maxHeight)
  return inner ? Math.max(0, parseFloat(inner[1])) : Infinity
}

beforeEach(() => {
  contentHeight = 180
  observers.length = 0
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
    return this.dataset.testid === 'guide-pill' ? Math.min(contentHeight, cap(this.style.maxHeight)) : 0
  })
  vi.stubGlobal('ResizeObserver', class {
    constructor(cb: ResizeObserverCallback) { observers.push(cb) }
    observe() {}
    unobserve() {}
    disconnect() {}
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  setViewport({ width: 1024, height: 768 })
})

const props = { obstacles: [], reserved: [], label: 'Guide', reduceMotion: true, panelRef: { current: null } }

/** The card's box on screen, read from the style the panel set. */
function cardBox(viewport: Viewport): Box {
  const el = screen.getByTestId('guide-pill')
  const s = el.style
  const height = el.offsetHeight
  const left = parseFloat(s.left)
  const width = parseFloat(s.width)
  if (s.top) {
    const top = parseFloat(s.top)
    return { top, left, bottom: top + height, right: left + width }
  }
  const bottom = viewport.height - (s.bottom ? parseFloat(s.bottom) : CLASS_BOTTOM)
  return { top: bottom - height, left, bottom, right: left + width }
}

function expectInside(box: Box, area: Box, viewport: Viewport, what: string) {
  const room = { top: Math.max(0, area.top), left: Math.max(0, area.left), bottom: Math.min(viewport.height, area.bottom), right: Math.min(viewport.width, area.right) }
  const m = PANEL_MARGIN - 0.5
  const msg = `${what}: card ${JSON.stringify(box)} in ${JSON.stringify(room)}`
  expect(box.top, msg).toBeGreaterThanOrEqual(room.top + m)
  expect(box.left, msg).toBeGreaterThanOrEqual(room.left + m)
  expect(box.bottom, msg).toBeLessThanOrEqual(room.bottom - m)
  expect(box.right, msg).toBeLessThanOrEqual(room.right - m)
}

/** Controls at the area's corners and centre, and one that fills it. */
function targets(a: Box): GuideRect[] {
  const w = Math.min(80, a.right - a.left - 8)
  const h = Math.min(30, a.bottom - a.top - 8)
  return [
    { top: a.top + 4, left: a.left + 4, width: w, height: h },
    { top: (a.top + a.bottom - h) / 2, left: (a.left + a.right - w) / 2, width: w, height: h },
    { top: a.bottom - h - 4, left: a.right - w - 4, width: w, height: h },
    { top: a.top + 4, left: a.left + 4, width: a.right - a.left - 8, height: a.bottom - a.top - 8 },
  ]
}

// A top bar of 48px on a desk, 56px on a phone; a sidebar of 240px.
const SIDEBAR = { top: 48, left: 240, bottom: 900, right: 1440 }
const STATES: [string, Viewport, Box, number][] = [
  ['sidebar open', DESK, SIDEBAR, 180],
  ['sidebar closed', DESK, { ...SIDEBAR, left: 0 }, 180],
  ['terminal at the bottom', DESK, { ...SIDEBAR, bottom: 560 }, 180],
  ['terminal at the right', DESK, { ...SIDEBAR, right: 960 }, 180],
  ['right panel open', DESK, { ...SIDEBAR, right: 1040 }, 180],
  ['a tall card', DESK, { ...SIDEBAR, bottom: 560 }, 3000],
  ['a very small area', DESK, { top: 300, left: 600, bottom: 420, right: 800 }, 200],
  ['phone width', PHONE, { top: 56, left: 0, bottom: 844, right: 390 }, 400],
  ['phone with a terminal under the page', PHONE, { top: 56, left: 0, bottom: 500, right: 390 }, 400],
]

describe('the card stays inside its area', () => {
  it.each(STATES)('%s', (_name, viewport, area, height) => {
    setViewport(viewport)
    contentHeight = height
    const view = render(<GuidePanel rect={null} area={area} {...props}>step</GuidePanel>)
    expectInside(cardBox(viewport), area, viewport, 'waiting')
    for (const [i, rect] of targets(area).entries()) {
      view.rerender(<GuidePanel rect={rect} area={area} {...props}>step</GuidePanel>)
      act(() => { for (const cb of observers) cb([], {} as ResizeObserver) })
      expectInside(cardBox(viewport), area, viewport, `anchored to target ${i}`)
    }
    view.unmount()
  })

  const CHANGES: [string, Viewport, Box, Viewport, Box][] = [
    ['a right panel opens', DESK, SIDEBAR, DESK, { ...SIDEBAR, right: 1040 }],
    ['a terminal is docked under the page', DESK, SIDEBAR, DESK, { ...SIDEBAR, bottom: 560 }],
    ['the sidebar collapses', DESK, SIDEBAR, DESK, { ...SIDEBAR, left: 0 }],
    ['the window gets smaller', DESK, SIDEBAR, { width: 1024, height: 600 }, { top: 48, left: 240, bottom: 600, right: 1024 }],
  ]

  it.each(CHANGES)('%s while the card shows', (_name, before, areaBefore, after, areaAfter) => {
    contentHeight = 700
    for (const anchored of [false, true]) {
      setViewport(before)
      const at = (a: Box) => (anchored ? targets(a)[1] : null)
      const view = render(<GuidePanel rect={at(areaBefore)} area={areaBefore} {...props}>step</GuidePanel>)
      expectInside(cardBox(before), areaBefore, before, `before, ${anchored ? 'anchored' : 'waiting'}`)
      act(() => {
        setViewport(after)
        window.dispatchEvent(new Event('resize'))
      })
      view.rerender(<GuidePanel rect={at(areaAfter)} area={areaAfter} {...props}>step</GuidePanel>)
      // The card changed size, so the browser reports it and the panel measures again.
      act(() => { for (const cb of observers) cb([], {} as ResizeObserver) })
      expectInside(cardBox(after), areaAfter, after, `after, ${anchored ? 'anchored' : 'waiting'}`)
      view.unmount()
    }
  })
})
