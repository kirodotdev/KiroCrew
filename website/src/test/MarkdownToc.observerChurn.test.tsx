// @vitest-environment happy-dom
/**
 * What the outline rail costs to keep live, pinned structurally rather than by
 * wall time: how many IntersectionObservers one mount builds, how many it
 * builds when the outline grows, and how many heading scans a burst of DOM
 * mutations inside the scroller costs.
 *
 * The rail watches the whole scroller with a MutationObserver, so a document
 * that commits in pieces — and the comment overlay, which writes into the same
 * subtree — drives it repeatedly. The scan is debounced, and the intersection
 * observer is built once per scroller and has its observed set reconciled, so
 * neither cost grows with the number of commits. The rail's visible behaviour
 * (which tick is lit) is pinned alongside, since that is what the reconcile
 * must not break.
 */
import { useRef } from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import MarkdownOutlineRail from '../components/MarkdownToc'

/** The selector every heading reader in the rail shares. */
const HEADING_SELECTOR = 'h1, h2, h3, h4, h5, h6'

type IoCallback = (entries: IntersectionObserverEntry[]) => void

/** Records constructions and the observed set, and lets a test drive the
 *  callback the way a scroll would. */
class RecordingObserver {
  static built: RecordingObserver[] = []
  observed = new Set<Element>()
  observeCalls: Element[] = []
  unobserveCalls: Element[] = []
  constructor(readonly cb: IoCallback) { RecordingObserver.built.push(this) }
  observe(el: Element) { this.observed.add(el); this.observeCalls.push(el) }
  unobserve(el: Element) { this.observed.delete(el); this.unobserveCalls.push(el) }
  disconnect() { this.observed.clear() }
  /** Report `el` as the one intersecting target. */
  hit(el: Element) { this.cb([{ isIntersecting: true, target: el } as IntersectionObserverEntry]) }
}

class InertObserver { observe() {} unobserve() {} disconnect() {} }

let scans = 0
const realQueryAll = Element.prototype.querySelectorAll

beforeEach(() => {
  scans = 0
  RecordingObserver.built = []
  vi.stubGlobal('IntersectionObserver', RecordingObserver)
  vi.stubGlobal('ResizeObserver', InertObserver)
  // Counted on the prototype: the scans happen during the mount commit, before
  // a test can reach the scroller. Every call is delegated unchanged.
  vi.spyOn(Element.prototype, 'querySelectorAll').mockImplementation(function (
    this: Element,
    selector: string,
  ) {
    if (selector === HEADING_SELECTOR) scans++
    return realQueryAll.call(this, selector) as ReturnType<Element['querySelectorAll']>
  })
})
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

function Doc({ extra = 0 }: { extra?: number }) {
  const ref = useRef<HTMLDivElement>(null)
  return (
    <div style={{ position: 'relative' }}>
      <div ref={ref} data-testid="scroller">
        <h1>Title</h1>
        <h2>Second</h2>
        <h3>Third</h3>
        {Array.from({ length: extra }, (_, i) => <h2 key={i}>{`Appendix ${i}`}</h2>)}
      </div>
      <MarkdownOutlineRail containerRef={ref} />
    </div>
  )
}

/** The rail's collapsed ticks, in document order. */
const ticks = () => Array.from(document.querySelectorAll('nav button[aria-label]'))
  .filter(b => b.closest('[class*="overflow-hidden"]'))

const activeTickLabels = () => ticks()
  .filter(b => (b.firstElementChild as HTMLElement | null)?.style.background === 'var(--accent)')
  .map(b => b.getAttribute('aria-label'))

describe('MarkdownOutlineRail observer cost', () => {
  it('builds one IntersectionObserver per mount and observes every heading once', async () => {
    render(<Doc />)
    await waitFor(() => expect(RecordingObserver.built[0]?.observed.size).toBe(3))
    expect(RecordingObserver.built).toHaveLength(1)
    const io = RecordingObserver.built[0]
    expect(io.observeCalls).toHaveLength(3)
    expect(io.unobserveCalls).toHaveLength(0)
  })

  it('keeps that observer when the outline grows, observing only the new headings', async () => {
    const { rerender } = render(<Doc />)
    await waitFor(() => expect(RecordingObserver.built[0]?.observed.size).toBe(3))
    const io = RecordingObserver.built[0]
    const first = io.observeCalls.slice()

    rerender(<Doc extra={2} />)
    await waitFor(() => expect(io.observed.size).toBe(5))

    // No second observer: the outline change reconciled the observed set.
    expect(RecordingObserver.built).toHaveLength(1)
    // The three headings already watched were not re-observed, and nothing was
    // dropped.
    expect(io.observeCalls.slice(0, 3)).toEqual(first)
    expect(io.observeCalls).toHaveLength(5)
    expect(io.unobserveCalls).toHaveLength(0)
  })

  it('unobserves a heading the outline loses', async () => {
    const { rerender } = render(<Doc extra={2} />)
    await waitFor(() => expect(RecordingObserver.built[0]?.observed.size).toBe(5))
    const io = RecordingObserver.built[0]

    rerender(<Doc />)
    await waitFor(() => expect(io.observed.size).toBe(3))

    expect(RecordingObserver.built).toHaveLength(1)
    expect(io.unobserveCalls).toHaveLength(2)
  })

  it('scans the headings once for a settled burst of mutations', async () => {
    render(<Doc />)
    await waitFor(() => expect(RecordingObserver.built[0]?.observed.size).toBe(3))
    const scroller = screen.getByTestId('scroller')
    const settled = scans

    // Twelve separate commits inside the scroller, the shape a large document
    // renders in. None of them changes the outline, so the only scan the rail
    // owes is the debounced extract that finds the outline unchanged.
    for (let i = 0; i < 12; i++) {
      const p = document.createElement('p')
      p.textContent = `para ${i}`
      scroller.appendChild(p)
      await Promise.resolve()
    }

    await waitFor(() => expect(scans).toBe(settled + 1))
    // The burst neither rebuilt the observer nor re-observed anything.
    expect(RecordingObserver.built).toHaveLength(1)
    expect(RecordingObserver.built[0].observeCalls).toHaveLength(3)
  })

  it('lights the tick of the heading the observer reports, after a reconcile', async () => {
    const { rerender } = render(<Doc />)
    await waitFor(() => expect(RecordingObserver.built[0]?.observed.size).toBe(3))
    const io = RecordingObserver.built[0]
    expect(activeTickLabels()).toEqual(['Title'])

    rerender(<Doc extra={2} />)
    await waitFor(() => expect(io.observed.size).toBe(5))

    // A heading the reconcile added, reported by the one live observer: the
    // index the callback reads comes from the reconciled map, not from walking
    // the heading list, so the rail must still light the right tick.
    // Queried inside the scroller: the flyout mirrors each heading's text.
    const heading = (text: string) =>
      Array.from(screen.getByTestId('scroller').children).find(el => el.textContent === text)!

    io.hit(heading('Appendix 1'))
    await waitFor(() => expect(activeTickLabels()).toEqual(['Appendix 1']))

    io.hit(heading('Second'))
    await waitFor(() => expect(activeTickLabels()).toEqual(['Second']))
  })
})

describe('MarkdownOutlineRail outline content', () => {
  it('updates the outline when the content changes', async () => {
    const { rerender } = render(<Doc />)
    await waitFor(() => expect(ticks()).toHaveLength(3))
    rerender(<Doc extra={2} />)
    await waitFor(() => expect(ticks().map(b => b.getAttribute('aria-label')))
      .toEqual(['Title', 'Second', 'Third', 'Appendix 0', 'Appendix 1']))
  })

  it('picks up a heading appended outside React, after the debounce window', async () => {
    render(<Doc />)
    await waitFor(() => expect(ticks()).toHaveLength(3))
    const late = document.createElement('h2')
    late.textContent = 'Late'
    screen.getByTestId('scroller').appendChild(late)
    await waitFor(() => expect(ticks().map(b => b.getAttribute('aria-label')))
      .toEqual(['Title', 'Second', 'Third', 'Late']))
  })
})
