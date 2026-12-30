/**
 * Top-down layout: the composer's own top gap (the input area's top padding
 * and the 6px spacer or resize handle above the glass) is painted with the
 * page colour while nothing sits above the composer, so rows scrolled up past
 * the dock never show at full contrast between the dock top and the glass
 * (UX review on PR #54098, website/src/components/chat-input/topDownGapFill.ts).
 * A card above the composer turns the fill off, which keeps the queue card's
 * seam as it is, and the bottom layout never paints it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import ChatInput from '../components/ChatInput'
import { topGapFillHeight } from '../components/chat-input/topDownGapFill'
import { TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS } from '../pages/chat/browserLiveClearance'
import { renderWithProviders } from './helpers'

const base = { onChange: vi.fn(), onSend: vi.fn() }
const GAP_BOX_H = 6
const FILL = 'linear-gradient(var(--bg), var(--bg))'

let paneTop = 0
const rect = (top: number, height: number) => ({ top, bottom: top + height, height, left: 0, right: 0, width: 0, x: 0, y: top, toJSON() { return {} } }) as DOMRect

class FakeResizeObserver {
  static all: FakeResizeObserver[] = []
  targets = new Set<Element>()
  constructor(public cb: ResizeObserverCallback) { FakeResizeObserver.all.push(this) }
  observe(t: Element) { this.targets.add(t) }
  unobserve(t: Element) { this.targets.delete(t) }
  disconnect() { this.targets.clear() }
}
const observersOf = (t: Element) => FakeResizeObserver.all.filter(o => o.targets.has(t))
let realResizeObserver: typeof ResizeObserver

beforeEach(() => {
  paneTop = 0
  // jsdom does no layout: the glass sits `paneTop` px under the dock's top
  // edge, the gap box is 6px tall, and every other box is at 0.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const id = this.getAttribute('data-testid')
    if (id === 'composer-dock') return rect(paneTop, 80)
    if (id === 'composer-top-gap' || id === 'composer-resize-handle') return rect(0, GAP_BOX_H)
    return rect(0, 0)
  })
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: false, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
  realResizeObserver = globalThis.ResizeObserver
  FakeResizeObserver.all = []
  globalThis.ResizeObserver = FakeResizeObserver as unknown as typeof ResizeObserver
})

afterEach(() => {
  globalThis.ResizeObserver = realResizeObserver
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function renderComposer({ openBelow, marked }: { openBelow: boolean; marked: boolean }) {
  const dockAttrs = marked ? { [TOP_OVERLAY_ATTR]: TOP_OVERLAY_GROWS } : {}
  const { container } = renderWithProviders(
    <div data-testid="dock" {...dockAttrs}><ChatInput {...base} value="" openBelow={openBelow} /></div>,
  )
  const root = container.querySelector('.input-area') as HTMLElement
  expect(root).not.toBeNull()
  return root
}

describe('ChatInput top-down gap fill', () => {
  it('paints the top gap solid in the top-down dock while nothing sits above the composer', () => {
    paneTop = GAP_BOX_H
    const root = renderComposer({ openBelow: true, marked: true })
    expect(root.style.backgroundImage).toBe(FILL)
    expect(root.style.backgroundSize).toBe(`100% ${GAP_BOX_H}px`)
    expect(root.style.backgroundRepeat).toBe('no-repeat')
    // Layout is unchanged: the same top padding and the same 6px box. Top-down
    // renders the plain spacer in place of the resize handle, and the spacer
    // stays a child of the input area.
    expect(root.className.split(/\s+/)).toContain('pt-1')
    const gap = root.querySelector('[data-testid="composer-top-gap"]') as HTMLElement
    expect(gap.parentElement).toBe(root)
    expect(root.querySelector('[data-testid="composer-resize-handle"]')).toBeNull()
  })

  it('leaves the gap clear when a card above the composer pushes the glass past the gap, so the queue seam is unchanged', () => {
    paneTop = 40
    const root = renderComposer({ openBelow: true, marked: true })
    expect(root.style.backgroundImage).toBe('')
    expect(root.style.backgroundSize).toBe('')
  })

  it('measures again on a resize and drops the fill once a card appears above the composer', () => {
    paneTop = GAP_BOX_H
    const root = renderComposer({ openBelow: true, marked: true })
    expect(root.style.backgroundImage).toBe(FILL)
    const dock = root.closest('[data-testid="dock"]') as HTMLElement
    // One observer watches both the dock and the input area.
    expect(observersOf(dock)).toHaveLength(1)
    expect(observersOf(root)).toContain(observersOf(dock)[0])
    paneTop = 52
    act(() => { for (const o of observersOf(dock)) o.cb([], o as unknown as ResizeObserver) })
    expect(root.style.backgroundImage).toBe('')
  })

  it.each([
    ['without openBelow inside a marked dock', { openBelow: false, marked: true }],
    ['with openBelow outside the top-down dock', { openBelow: true, marked: false }],
    ['in the bottom layout', { openBelow: false, marked: false }],
  ] as const)('never paints the fill %s', (_label, opts) => {
    paneTop = GAP_BOX_H
    const root = renderComposer(opts)
    expect(root.style.backgroundImage).toBe('')
    expect(root.style.backgroundSize).toBe('')
    // The bottom layout never measures: nothing watches the dock.
    expect(observersOf(root.closest('[data-testid="dock"]') as HTMLElement)).toHaveLength(0)
  })
})

describe('topGapFillHeight', () => {
  function tree(padTop: string, withBox = true) {
    const dock = document.createElement('div')
    const root = document.createElement('div')
    root.style.paddingTop = padTop
    const box = document.createElement('div')
    box.setAttribute('data-testid', 'composer-top-gap')
    const pane = document.createElement('div')
    pane.setAttribute('data-testid', 'composer-dock')
    if (withBox) root.appendChild(box)
    root.appendChild(pane)
    dock.appendChild(root)
    // Attached, so getComputedStyle reads the inline padding.
    document.body.appendChild(dock)
    trees.push(dock)
    return { dock, root }
  }
  const trees: HTMLElement[] = []
  afterEach(() => { for (const t of trees.splice(0)) t.remove() })

  it('returns the distance to the glass when it is no more than the padding plus the gap box', () => {
    const { dock, root } = tree('4px')
    paneTop = 4 + GAP_BOX_H
    expect(topGapFillHeight(root, dock)).toBe(10)
  })

  it('returns 0 when anything sits above the composer', () => {
    const { dock, root } = tree('4px')
    paneTop = 4 + GAP_BOX_H + 1
    expect(topGapFillHeight(root, dock)).toBe(0)
  })

  it('returns 0 with no gap box or with the glass at the dock top', () => {
    const noBox = tree('4px', false)
    paneTop = 4
    expect(topGapFillHeight(noBox.root, noBox.dock)).toBe(0)
    const atTop = tree('0px')
    paneTop = 0
    expect(topGapFillHeight(atTop.root, atTop.dock)).toBe(0)
  })
})
