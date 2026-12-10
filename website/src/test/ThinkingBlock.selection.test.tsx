/**
 * A reader's text selection inside the expanded reasoning block survives the
 * stream, and the block does not scroll under a held selection.
 *
 * The body's text is one text node. Writing a longer string to a text node's
 * data replaces all of it, which moves every range boundary inside the node to
 * offset 0, so a selection collapsed on the next chunk. The block now appends
 * the new tail to the node, which leaves ranges where they are. While the
 * reader holds a selection inside the body the follow effect also leaves
 * `scrollTop` alone, so the selected text does not slide away under the pointer.
 *
 * The test DOM has no layout, so the geometry is stubbed and scrollTop is backed by a
 * real value the component can read back. It also leaves live ranges alone
 * when character data changes, which a browser does not, so the file applies
 * the DOM standard's "replace data" range steps through `liveRangeShim`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import ThinkingBlock from '../pages/chat/ThinkingBlock'
import { RowDisclosureProvider } from '../pages/chat/rowDisclosure'
import { installRangeShim, removeRangeShim, select } from './liveRangeShim'

const CONTENT_H = 1000
const VIEWPORT_H = 360
const BOTTOM = CONTENT_H - VIEWPORT_H

const T0 = 'alpha beta gamma delta'
const T1 = `${T0} epsilon zeta eta`
const T2 = `${T1} theta iota kappa`

const body = () => screen.getByTestId('thinking-body')
const textNode = () => {
  const node = body().firstChild?.firstChild
  if (!node || node.nodeType !== Node.TEXT_NODE) throw new Error('body has no text node')
  return node as Text
}

const settle = () => act(() => { vi.advanceTimersByTime(1000) })

describe.each([['smooth'], ['immediate']])('ThinkingBlock selection (%s stream)', (mode) => {
  let scrollTop = 0
  let writes: number[] = []

  const mount = (content: string, key = 'row-1') => (
    <RowDisclosureProvider resetKey="s1">
      <ThinkingBlock content={content} disclosureKey={key} />
    </RowDisclosureProvider>
  )

  beforeEach(() => {
    vi.useFakeTimers()
    localStorage.setItem('mc-chat-config', JSON.stringify({ reasoningStartsExpanded: true, streamMode: mode }))
    installRangeShim()
    // A settled trace opened at its end: the follow latch starts armed.
    scrollTop = BOTTOM
    writes = []
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(CONTENT_H)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(VIEWPORT_H)
    Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
      configurable: true,
      get: () => scrollTop,
      set(v: number) { scrollTop = v; writes.push(v) },
    })
  })

  afterEach(() => {
    removeRangeShim()
    Reflect.deleteProperty(HTMLElement.prototype, 'scrollTop')
    vi.restoreAllMocks()
    vi.useRealTimers()
    localStorage.clear()
  })

  it('keeps a range over a word in the middle of the text through two growths', () => {
    const { rerender } = render(mount(T0))
    const range = select(textNode(), 6, 10)
    expect(range.toString()).toBe('beta')

    rerender(mount(T1)); settle()
    expect(body().textContent).toBe(T1)
    expect(window.getSelection()!.toString()).toBe('beta')
    expect(range.startOffset).toBe(6)
    expect(range.endOffset).toBe(10)

    rerender(mount(T2)); settle()
    expect(body().textContent).toBe(T2)
    expect(window.getSelection()!.toString()).toBe('beta')
    expect(range.startOffset).toBe(6)
    expect(range.endOffset).toBe(10)
  })

  it('keeps the end of a range that ends at the current end of the text', () => {
    const { rerender } = render(mount(T0))
    const range = select(textNode(), 17, T0.length)
    expect(range.toString()).toBe('delta')

    rerender(mount(T1)); settle()

    expect(body().textContent).toBe(T1)
    expect(range.endOffset).toBe(T0.length)
    expect(range.toString()).toBe('delta')
  })

  it('shows a rewrite whole', () => {
    const { rerender } = render(mount(T1))
    select(textNode(), 6, 10)

    rerender(mount('a different thought entirely')); settle()

    expect(body().textContent).toBe('a different thought entirely')
  })

  it('shows exactly the content with nothing selected, across growth, collapse and remount', () => {
    const { rerender, unmount } = render(mount(T0))
    expect(body().textContent).toBe(T0)

    rerender(mount(T1)); settle()
    expect(body().textContent).toBe(T1)
    rerender(mount(T2)); settle()
    expect(body().textContent).toBe(T2)

    // The toggle is the button that carries aria-expanded.
    fireEvent.click(screen.getByRole('button', { expanded: true }))    // collapse
    fireEvent.click(screen.getByRole('button', { expanded: false }))   // expand
    settle()
    expect(body().textContent).toBe(T2)

    unmount()
    render(mount(T2))
    expect(body().textContent).toBe(T2)
  })

  it('leaves scrollTop alone while a selection is held, then pins again once it collapses', () => {
    const { rerender } = render(mount('first'))
    rerender(mount(T0))
    settle()
    expect(writes).toContain(CONTENT_H)          // following the end
    select(textNode(), 6, 10)
    writes = []
    scrollTop = 300

    rerender(mount(T1))
    if (mode === 'smooth') settle()
    expect(writes).toEqual([])
    expect(scrollTop).toBe(300)

    window.getSelection()!.removeAllRanges()
    rerender(mount(T2))
    if (mode === 'smooth') settle()
    expect(writes).toContain(CONTENT_H)
  })

  it('does not re-arm a reader who scrolled up before selecting', () => {
    const { rerender } = render(mount('first'))
    rerender(mount(T0))
    settle()
    scrollTop = BOTTOM - 5
    fireEvent.scroll(body())
    select(textNode(), 6, 10)
    writes = []

    rerender(mount(T1))
    if (mode === 'smooth') settle()
    window.getSelection()!.removeAllRanges()
    rerender(mount(T2))
    if (mode === 'smooth') settle()

    expect(writes).toEqual([])
  })

  it('stays where the reader is when the stream goes quiet under a held selection', () => {
    const { rerender } = render(mount('first'))
    rerender(mount(T0))
    settle()
    select(textNode(), 6, 10)
    writes = []
    scrollTop = 300                               // text arrived below while the pin was paused

    rerender(mount(T1))
    if (mode === 'smooth') settle()
    act(() => { vi.advanceTimersByTime(2000) })   // quiet: the latch reads a reader away from the end
    window.getSelection()!.removeAllRanges()
    rerender(mount(T2))
    if (mode === 'smooth') settle()

    expect(writes).toEqual([])
    expect(scrollTop).toBe(300)
  })

  it('still follows when the selection lies outside the body', () => {
    const outside = document.createElement('p')
    outside.textContent = 'elsewhere on the page'
    document.body.appendChild(outside)
    try {
      const { rerender } = render(mount('first'))
      rerender(mount(T0))
      settle()
      select(outside.firstChild!, 0, 9)
      writes = []

      rerender(mount(T1))
      if (mode === 'smooth') settle()

      expect(writes).toContain(CONTENT_H)
    } finally {
      outside.remove()
    }
  })
})
