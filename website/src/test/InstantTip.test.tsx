import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useState } from 'react'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { InstantTip, useInstantTip, OPEN_DELAY_MS, TOUCH_REPLAY_WINDOW_MS, scrollMovesAnchor } from '../components/InstantTip'
import { pressMouse } from './mousePress'

/** Minimal consumer: one anchor button + the shared bubble. */
function Harness() {
  const { tip, tipHandlers, tipId } = useInstantTip()
  return (
    <>
      <button type="button" {...tipHandlers}>anchor</button>
      <InstantTip tip={tip} tipId={tipId}>bubble content</InstantTip>
    </>
  )
}

/** An anchor that ends its row: the bubble opens back over the row. */
function EndHarness({ within = false }: { within?: boolean } = {}) {
  const { tip, tipHandlers, tipId } = useInstantTip({ align: 'end' })
  return (
    <div data-testid="row" {...(within ? { 'data-tip-within': '' } : {})}>
      <button type="button" {...tipHandlers}>anchor</button>
      <InstantTip tip={tip} tipId={tipId} arrow>bubble content</InstantTip>
    </div>
  )
}

/** Same consumer inside a [data-tip-boundary] wrapper, anchor NOT in the first
 *  row: the bubble must lift to the boundary's top, not the anchor's. */
function BoundaryHarness() {
  const { tip, tipHandlers, tipId } = useInstantTip()
  return (
    <div data-tip-boundary data-testid="boundary">
      <button type="button" {...tipHandlers}>anchor</button>
      <InstantTip tip={tip} tipId={tipId}>bubble content</InstantTip>
    </div>
  )
}

/** A consumer whose anchor sits at the top of the viewport (the top bar), so
 *  the bubble opens under it instead. */
function BelowHarness() {
  const { tip, tipHandlers, tipId } = useInstantTip({ placement: 'below' })
  return (
    <>
      <button type="button" {...tipHandlers}>anchor</button>
      <InstantTip tip={tip} tipId={tipId}>bubble content</InstantTip>
    </>
  )
}

/** One anchor whose placement can be switched, so both placements are read
 *  from the SAME rects: `above` from the first line fragment, `below` from the
 *  bounding box. */
function PlacementHarness({ placement }: { placement: 'above' | 'below' }) {
  const { tip, tipHandlers, tipId } = useInstantTip({ placement })
  return (
    <>
      <button type="button" {...tipHandlers}>anchor</button>
      <InstantTip tip={tip} tipId={tipId}>bubble content</InstantTip>
    </>
  )
}

/** Two inline anchors in running text (`placement: 'flow'`) inside a flow
 *  container — a [data-tip-flow] element, the attribute the markdown renderer
 *  sets on its per-message root: one on the container's first line, one lower
 *  down. The first opens above (off its own message), the second below. */
function FlowHarness() {
  const a = useInstantTip({ placement: 'flow' })
  const b = useInstantTip({ placement: 'flow' })
  return (
    <div data-tip-flow="" data-testid="flow">
      <p>first line <button type="button" {...a.tipHandlers}>anchor A</button></p>
      <p>a later line <button type="button" {...b.tipHandlers}>anchor B</button></p>
      <InstantTip tip={a.tip} tipId={a.tipId}>bubble A</InstantTip>
      <InstantTip tip={b.tip} tipId={b.tipId}>bubble B</InstantTip>
    </div>
  )
}

/** Three anchors on three lines of one flow container: the first line, a line
 *  between, and the LAST line. Above, below, above. */
function ThreeLineHarness() {
  const a = useInstantTip({ placement: 'flow' })
  const b = useInstantTip({ placement: 'flow' })
  const c = useInstantTip({ placement: 'flow' })
  return (
    <div data-tip-flow="" data-testid="flow">
      <p>first line <button type="button" {...a.tipHandlers}>anchor A</button></p>
      <p>a line between <button type="button" {...b.tipHandlers}>anchor B</button></p>
      <p>the last line <button type="button" {...c.tipHandlers}>anchor C</button> ends it</p>
      <InstantTip tip={a.tip} tipId={a.tipId}>bubble A</InstantTip>
      <InstantTip tip={b.tip} tipId={b.tipId}>bubble B</InstantTip>
      <InstantTip tip={c.tip} tipId={c.tipId}>bubble C</InstantTip>
    </div>
  )
}

/** A flow container holding a NESTED `data-tip-flow` element around one anchor:
 *  the shape raw HTML produces, since the renderer's sanitizer lets every
 *  `data-*` attribute through, so a message can carry the hook's own attribute
 *  on one of its own elements. */
function NestedHarness() {
  const b = useInstantTip({ placement: 'flow' })
  return (
    <div data-tip-flow="" data-testid="flow">
      <p>first line of the message</p>
      <div data-tip-flow="" data-testid="inner">
        <p>inner first line <button type="button" {...b.tipHandlers}>anchor B</button></p>
        <p>inner last line</p>
      </div>
      <p>the message goes on below</p>
      <InstantTip tip={b.tip} tipId={b.tipId}>bubble B</InstantTip>
    </div>
  )
}

/** A flow container inside a host that clips it (a card capped with `max-h`
 *  and `overflow-hidden`): the reader sees the clip's box, not the container's. */
function ClippedHarness() {
  const a = useInstantTip({ placement: 'flow' })
  const b = useInstantTip({ placement: 'flow' })
  return (
    <div style={{ overflowY: 'hidden' }} data-testid="clip">
      <div data-tip-flow="" data-testid="flow">
        <p>first line</p>
        <p>a visible line <button type="button" {...a.tipHandlers}>anchor A</button></p>
        <p>the last visible line <button type="button" {...b.tipHandlers}>anchor B</button></p>
        <p>clipped away</p>
        <InstantTip tip={a.tip} tipId={a.tipId}>bubble A</InstantTip>
        <InstantTip tip={b.tip} tipId={b.tipId}>bubble B</InstantTip>
      </div>
    </div>
  )
}

/** A `flow` anchor with no [data-tip-flow] ancestor: nothing to measure the
 *  first line against, so it opens above like the default. */
function FlowOrphanHarness() {
  const { tip, tipHandlers, tipId } = useInstantTip({ placement: 'flow' })
  return (
    <>
      <button type="button" {...tipHandlers}>anchor</button>
      <InstantTip tip={tip} tipId={tipId}>bubble content</InstantTip>
    </>
  )
}

/** A consumer that can HOLD the bubble — the shape a copy chip has while its
 *  "Copied!" flash runs. `hold` is a counter: 0 is no hold, and every press's
 *  outcome is a new value, the way a copy chip hands over its attempt number.
 *  "outcome" bumps it (a new outcome), "idle" clears it (the flash ended), and
 *  "act" arms the anchor the way a press does. */
function HoldHarness({ openOnTouchRelease = false }: { openOnTouchRelease?: boolean } = {}) {
  const [hold, setHold] = useState(0)
  const { tip, tipHandlers, tipId, arm } = useInstantTip({ hold, openOnTouchRelease })
  return (
    <>
      <button type="button" {...tipHandlers} onMouseDown={e => arm(e.currentTarget)}>anchor</button>
      <button type="button" onClick={() => setHold(h => (h ? 0 : 1))}>toggle hold</button>
      <button type="button" onClick={() => setHold(h => h + 1)}>outcome</button>
      <button type="button" onClick={() => setHold(0)}>idle</button>
      <InstantTip tip={tip} tipId={tipId}>{hold ? 'held content' : 'bubble content'}</InstantTip>
    </>
  )
}

/** Two anchors, each with its own hook — two chips on one line. Either can
 *  hold (a press's outcome), and A's hold can end (its flash ran out). */
function TwoHarness() {
  const [holdA, setHoldA] = useState(0)
  const [holdB, setHoldB] = useState(0)
  const a = useInstantTip({ hold: holdA })
  const b = useInstantTip({ hold: holdB })
  return (
    <>
      <button type="button" {...a.tipHandlers}>anchor A</button>
      <button type="button" {...b.tipHandlers} onMouseDown={e => b.arm(e.currentTarget)}>anchor B</button>
      <button type="button" onClick={() => setHoldA(1)}>hold A</button>
      <button type="button" onClick={() => setHoldA(0)}>release A</button>
      <button type="button" onClick={() => setHoldB(h => h + 1)}>hold B</button>
      <InstantTip tip={a.tip} tipId={a.tipId}>bubble A</InstantTip>
      <InstantTip tip={b.tip} tipId={b.tipId}>bubble B</InstantTip>
    </>
  )
}

// The gesture semantics live in the shared module, so they are pinned here
// once rather than per consumer. FollowUpBar / ChatInput tests assert only
// their own tooltip CONTENT, via keyboard focus (the synchronous path).
describe('InstantTip', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('shows synchronously on keyboard focus — a tab stop is deliberate', () => {
    render(<Harness />)
    fireEvent.focus(screen.getByRole('button', { name: 'anchor' }))
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it('shows after the hover-intent delay on pointer enter, not immediately', () => {
    render(<Harness />)
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'anchor' }))
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it('paints nothing for a pointer passing through inside the intent window', () => {
    render(<Harness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.mouseEnter(anchor)
    fireEvent.mouseLeave(anchor)
    act(() => { vi.advanceTimersByTime(200) })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('hides on mouse leave', () => {
    render(<Harness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.mouseEnter(anchor)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.mouseLeave(anchor)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a HELD bubble survives the pointer leaving, and closes when the hold ends', () => {
    render(<HoldHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    const toggle = screen.getByRole('button', { name: 'toggle hold' })
    fireEvent.mouseEnter(anchor)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.click(toggle)
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
    fireEvent.mouseLeave(anchor)
    // Still there: the content is an outcome the user must be able to read.
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
    fireEvent.click(toggle)
    // The hold ended with the pointer gone, so the bubble closes on its own.
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a hold that ends under a resting pointer leaves the bubble open', () => {
    render(<HoldHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    const toggle = screen.getByRole('button', { name: 'toggle hold' })
    fireEvent.mouseEnter(anchor)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.click(toggle)
    fireEvent.click(toggle)
    expect(screen.getByRole('tooltip')).toHaveTextContent('bubble content')
  })

  it('a hold that starts while the bubble is closed opens it at the last anchor', () => {
    // A click inside the intent window, or after the pointer already left: the
    // outcome still owes its bubble, at the element the user acted on.
    render(<HoldHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    const toggle = screen.getByRole('button', { name: 'toggle hold' })
    fireEvent.mouseEnter(anchor)
    fireEvent.mouseLeave(anchor)
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.click(toggle)
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
    expect(anchor).toHaveAttribute('aria-describedby', screen.getByRole('tooltip').id)
    fireEvent.click(toggle)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a re-entered pointer cancels the deferred close, so the bubble stays after the hold', () => {
    render(<HoldHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    const toggle = screen.getByRole('button', { name: 'toggle hold' })
    fireEvent.mouseEnter(anchor)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.click(toggle)
    fireEvent.mouseLeave(anchor)
    fireEvent.mouseEnter(anchor)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.click(toggle)
    expect(screen.getByRole('tooltip')).toHaveTextContent('bubble content')
  })

  it('blur closes even a held bubble — a tab stop moved on deliberately', () => {
    render(<HoldHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.focus(anchor)
    fireEvent.click(screen.getByRole('button', { name: 'toggle hold' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
    fireEvent.blur(anchor)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('keyboard focus keeps the bubble open past the hold; the focus a mouse click leaves does not', () => {
    // A tab stop: focus arrived without the pointer, so the user is still here.
    const { unmount } = render(<HoldHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    const toggle = screen.getByRole('button', { name: 'toggle hold' })
    fireEvent.focus(anchor)
    fireEvent.click(toggle)
    fireEvent.click(toggle)
    expect(screen.getByRole('tooltip')).toHaveTextContent('bubble content')
    unmount()

    // A mouse click: the browser focuses the anchor too, then the pointer moves
    // on. That focus must not pin a hint over a chip the user is done with.
    render(<HoldHarness />)
    const anchor2 = screen.getByRole('button', { name: 'anchor' })
    const toggle2 = screen.getByRole('button', { name: 'toggle hold' })
    fireEvent.mouseEnter(anchor2)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.focus(anchor2)
    fireEvent.click(toggle2)
    fireEvent.mouseLeave(anchor2)
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
    fireEvent.click(toggle2)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('Escape closes a held bubble too', () => {
    render(<HoldHarness />)
    fireEvent.focus(screen.getByRole('button', { name: 'anchor' }))
    fireEvent.click(screen.getByRole('button', { name: 'toggle hold' }))
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a hold that starts after Escape or blur dismissed the bubble does not reopen it', () => {
    // Those two are the user moving on deliberately; an outcome that settles
    // afterwards must not bring the bubble back. (A mouse leave is different:
    // the outcome still owes its bubble there, pinned above.)
    const { unmount } = render(<HoldHarness />)
    let anchor = screen.getByRole('button', { name: 'anchor' })
    let toggle = screen.getByRole('button', { name: 'toggle hold' })
    fireEvent.focus(anchor)
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.click(toggle)
    expect(screen.queryByRole('tooltip')).toBeNull()
    // Blur dismisses the same way.
    fireEvent.click(toggle)
    fireEvent.focus(anchor)
    fireEvent.blur(anchor)
    fireEvent.click(toggle)
    expect(screen.queryByRole('tooltip')).toBeNull()
    unmount()

    // A later activation (a hover) re-arms the anchor.
    render(<HoldHarness />)
    anchor = screen.getByRole('button', { name: 'anchor' })
    toggle = screen.getByRole('button', { name: 'toggle hold' })
    fireEvent.focus(anchor)
    fireEvent.blur(anchor)
    fireEvent.mouseEnter(anchor)
    fireEvent.mouseLeave(anchor)
    fireEvent.click(toggle)
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
  })

  it('a press after Escape re-arms the anchor, so ITS outcome opens the bubble', () => {
    // Escape dismissed the hint; the user then pressed again with the pointer
    // still resting on the chip. No enter or focus fires for that press, so the
    // press itself (`arm`) is what tells the hook where the outcome belongs.
    render(<HoldHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.focus(anchor)
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
    pressMouse(anchor)
    fireEvent.click(screen.getByRole('button', { name: 'outcome' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
  })

  it('every new outcome is its own edge: a retry of the same kind reopens a closed bubble', () => {
    // The transcript auto-scrolls during streaming and `scrollMovesAnchor`
    // hides the bubble; the user, pointer still on the chip, presses again and
    // the copy fails AGAIN. Same kind of outcome — it must still show.
    render(<HoldHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    const outcome = screen.getByRole('button', { name: 'outcome' })
    fireEvent.mouseEnter(anchor)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.click(outcome)
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
    fireEvent.scroll(window)
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.click(outcome)
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
  })

  it('one bubble at a time, held ones first: a neighbour\'s hint yields to a held outcome and returns when the hold ends', () => {
    // Each chip owns its own hook; without the registry, "Copied!" on chip A
    // and the hint on chip B paint two portals at once, overlapping on one
    // line. And the held one must WIN: it is the only sign the write landed
    // (or was refused), the hint is a hover cue the user gets again by
    // re-entering — an eviction lost a 3s "Copy failed" ~300ms after the move.
    render(<TwoHarness />)
    const a = screen.getByRole('button', { name: 'anchor A' })
    const b = screen.getByRole('button', { name: 'anchor B' })
    fireEvent.mouseEnter(a)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.click(screen.getByRole('button', { name: 'hold A' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent('bubble A')
    fireEvent.mouseLeave(a)
    fireEvent.mouseEnter(b)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    // Still exactly one bubble, and it is the held one.
    let tips = screen.getAllByRole('tooltip')
    expect(tips).toHaveLength(1)
    expect(tips[0]).toHaveTextContent('bubble A')
    // The hold ends with the pointer resting on B: A closes (the pointer is not
    // on it), and B's hint, which yielded, gets its turn — still one bubble.
    fireEvent.click(screen.getByRole('button', { name: 'release A' }))
    tips = screen.getAllByRole('tooltip')
    expect(tips).toHaveLength(1)
    expect(tips[0]).toHaveTextContent('bubble B')
  })

  it('a hint that yielded does not come back once the pointer has moved on', () => {
    render(<TwoHarness />)
    const a = screen.getByRole('button', { name: 'anchor A' })
    const b = screen.getByRole('button', { name: 'anchor B' })
    fireEvent.mouseEnter(a)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.click(screen.getByRole('button', { name: 'hold A' }))
    fireEvent.mouseLeave(a)
    fireEvent.mouseEnter(b)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.mouseLeave(b)
    fireEvent.click(screen.getByRole('button', { name: 'release A' }))
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a new outcome supersedes a held neighbour: the latest press owns the one bubble', () => {
    // Two outcomes cannot both be read; the press the user just made is the
    // one whose result matters.
    render(<TwoHarness />)
    const a = screen.getByRole('button', { name: 'anchor A' })
    const b = screen.getByRole('button', { name: 'anchor B' })
    fireEvent.mouseEnter(a)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    fireEvent.click(screen.getByRole('button', { name: 'hold A' }))
    fireEvent.mouseLeave(a)
    fireEvent.mouseEnter(b)
    pressMouse(b)
    fireEvent.click(screen.getByRole('button', { name: 'hold B' }))
    const tips = screen.getAllByRole('tooltip')
    expect(tips).toHaveLength(1)
    expect(tips[0]).toHaveTextContent('bubble B')
  })

  it('Escape dismisses while open, without requiring blur', () => {
    render(<Harness />)
    fireEvent.focus(screen.getByRole('button', { name: 'anchor' }))
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a page scroll dismisses — the captured rect is stale once the window moves', () => {
    render(<Harness />)
    fireEvent.focus(screen.getByRole('button', { name: 'anchor' }))
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.scroll(window)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a scroll of a container the anchor sits in dismisses', () => {
    render(<BoundaryHarness />)
    fireEvent.focus(screen.getByRole('button', { name: 'anchor' }))
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    // Scroll events do not bubble; the window listener is capture-phase, and
    // fireEvent dispatches on the target itself just as a real strip would.
    fireEvent.scroll(screen.getByTestId('boundary'))
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a scroll elsewhere in the document leaves the bubble open — the anchor did not move', () => {
    // The transcript re-pinning, a sidebar lane re-sorting, a side panel
    // following its tail: all fire `scroll` on elements the anchor is not in.
    // Without the ancestor check every one of them closes the bubble under a
    // resting pointer.
    const elsewhere = document.createElement('div')
    document.body.appendChild(elsewhere)
    try {
      render(<Harness />)
      fireEvent.focus(screen.getByRole('button', { name: 'anchor' }))
      expect(screen.getByRole('tooltip')).toBeInTheDocument()
      fireEvent.scroll(elsewhere)
      expect(screen.getByRole('tooltip')).toBeInTheDocument()
    } finally {
      elsewhere.remove()
    }
  })

  it('scrollMovesAnchor: window, document and a detached anchor count; an unrelated node does not; no anchor fails closed', () => {
    const anchor = document.createElement('button')
    const parent = document.createElement('div')
    const sibling = document.createElement('div')
    parent.appendChild(anchor)
    document.body.append(parent, sibling)
    try {
      expect(scrollMovesAnchor(window, anchor)).toBe(true)
      expect(scrollMovesAnchor(document, anchor)).toBe(true)
      expect(scrollMovesAnchor(parent, anchor)).toBe(true)
      expect(scrollMovesAnchor(sibling, anchor)).toBe(false)
      expect(scrollMovesAnchor(anchor, anchor)).toBe(false)
      expect(scrollMovesAnchor(sibling, null)).toBe(true)
      // The anchor's element was replaced while the bubble stayed open (a chip
      // changing shape on a pick): nothing contains a detached node, so the
      // ancestor test alone would keep a stranded bubble open on every scroll.
      const detached = document.createElement('button')
      expect(scrollMovesAnchor(parent, detached)).toBe(true)
    } finally {
      parent.remove(); sibling.remove()
    }
  })

  it('blur hides the focus-shown bubble', () => {
    render(<Harness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.focus(anchor)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.blur(anchor)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('links the anchor to the bubble via aria-describedby', () => {
    render(<Harness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.focus(anchor)
    const described = anchor.getAttribute('aria-describedby')
    expect(described).toBeTruthy()
    expect(screen.getByRole('tooltip').id).toBe(described)
  })

  it('clamps the bubble inside the right viewport edge', () => {
    // jsdom has no layout: give every element a measured width for this test.
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, value: 300 })
    Object.defineProperty(window, 'innerWidth', { value: 1024, configurable: true })
    try {
      render(<Harness />)
      const anchor = screen.getByRole('button', { name: 'anchor' })
      // Anchor near the right edge: 1000 + 300 would overflow 1024.
      anchor.getBoundingClientRect = () => ({ top: 200, left: 1000, right: 1010, bottom: 210, width: 10, height: 10, x: 1000, y: 200, toJSON: () => ({}) }) as DOMRect
      fireEvent.focus(anchor)
      const left = parseFloat(screen.getByRole('tooltip').style.left)
      expect(left + 300).toBeLessThanOrEqual(1024 - 8)
      expect(left).toBeGreaterThanOrEqual(8)
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', saved)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
    }
  })

  it('end-aligned, puts the bubble\'s right edge on the anchor\'s and the arrow on its centre', () => {
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, value: 300 })
    Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true })
    try {
      render(<EndHarness />)
      const anchor = screen.getByRole('button', { name: 'anchor' })
      // A 160px button whose right edge is 1100: a start-aligned bubble would run to 1200.
      anchor.getBoundingClientRect = () => ({ top: 400, left: 940, right: 1100, bottom: 430, width: 160, height: 30, x: 940, y: 400, toJSON: () => ({}) }) as DOMRect
      fireEvent.focus(anchor)
      const bubble = screen.getByRole('tooltip')
      expect(parseFloat(bubble.style.left)).toBe(1100 - 300)
      // The arrow (8px, 6px in from its offset) centres on the button: 1020.
      const arrow = screen.getByTestId('instant-tip-arrow')
      expect(800 + parseFloat(arrow.style.left) + 4).toBe(1020)
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', saved)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
    }
  })

  it('end-aligned on a narrow window, still keeps the bubble inside the left edge', () => {
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, value: 374 })
    Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true })
    try {
      render(<EndHarness />)
      const anchor = screen.getByRole('button', { name: 'anchor' })
      anchor.getBoundingClientRect = () => ({ top: 400, left: 200, right: 370, bottom: 430, width: 170, height: 30, x: 200, y: 400, toJSON: () => ({}) }) as DOMRect
      fireEvent.focus(anchor)
      const left = parseFloat(screen.getByRole('tooltip').style.left)
      expect(left).toBeGreaterThanOrEqual(8)
      expect(left + 374).toBeLessThanOrEqual(390 - 8)
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', saved)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
    }
  })

  it('keeps the bubble inside its [data-tip-within] box when the anchor sits at the box\'s left', () => {
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, value: 300 })
    Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true })
    try {
      render(<EndHarness within />)
      const row = screen.getByTestId('row')
      row.style.paddingLeft = '16px'
      row.style.paddingRight = '16px'
      row.getBoundingClientRect = () => ({ top: 380, left: 16, right: 374, bottom: 460, width: 358, height: 80, x: 16, y: 380, toJSON: () => ({}) }) as DOMRect
      const anchor = screen.getByRole('button', { name: 'anchor' })
      // A wrapped button at the row's left: end-aligned alone, the bubble would start at 8.
      anchor.getBoundingClientRect = () => ({ top: 420, left: 32, right: 202, bottom: 450, width: 170, height: 30, x: 32, y: 420, toJSON: () => ({}) }) as DOMRect
      fireEvent.focus(anchor)
      const left = parseFloat(screen.getByRole('tooltip').style.left)
      expect(left).toBe(32)
      expect(left + 300).toBeLessThanOrEqual(374 - 16)
      // Never wider than the box (374 - 16 - (16 + 16) = 326), nor than the
      // consumer's `--tip-cap`: an inline bound must not lift the class cap.
      expect(screen.getByRole('tooltip').style.maxWidth).toBe('min(var(--tip-cap, 100vw), 326px)')
      // A resize can narrow the box under the bubble: it closes.
      act(() => { window.dispatchEvent(new Event('resize')) })
      expect(screen.queryByRole('tooltip')).toBeNull()
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', saved)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
    }
  })

  it('clamps a scrolled-off-screen anchor back to the left viewport edge', () => {
    // A horizontally scrolled strip can hand us a partially visible anchor
    // whose left is already negative; the bubble must come back on-screen.
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, value: 300 })
    Object.defineProperty(window, 'innerWidth', { value: 1024, configurable: true })
    try {
      render(<Harness />)
      const anchor = screen.getByRole('button', { name: 'anchor' })
      anchor.getBoundingClientRect = () => ({ top: 200, left: -40, right: 20, bottom: 210, width: 60, height: 10, x: -40, y: 200, toJSON: () => ({}) }) as DOMRect
      fireEvent.focus(anchor)
      const left = parseFloat(screen.getByRole('tooltip').style.left)
      expect(left).toBeGreaterThanOrEqual(8)
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', saved)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
    }
  })

  it('re-clamps when a held outcome replaces the hint with wider content', () => {
    // The clamp is measured against the bubble's width at show time. A copy
    // chip near the right edge shows a narrow "Click to copy", then its click
    // swaps in the wider "Copy failed" notice: with the bubble already open the
    // hold's edge must re-anchor it so the clamp runs again, or the notice is
    // clipped off-screen exactly when it matters.
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', {
      configurable: true,
      get() { return (this as HTMLElement).textContent?.startsWith('held') ? 300 : 100 },
    })
    Object.defineProperty(window, 'innerWidth', { value: 1024, configurable: true })
    try {
      render(<HoldHarness />)
      const anchor = screen.getByRole('button', { name: 'anchor' })
      // Anchor at 900: the 100px hint fits (900 + 100 <= 1016), the 300px outcome does not.
      anchor.getBoundingClientRect = () => ({ top: 200, left: 900, right: 910, bottom: 210, width: 10, height: 10, x: 900, y: 200, toJSON: () => ({}) }) as DOMRect
      fireEvent.focus(anchor)
      expect(parseFloat(screen.getByRole('tooltip').style.left)).toBe(900)
      fireEvent.click(screen.getByRole('button', { name: 'outcome' }))
      const tip = screen.getByRole('tooltip')
      expect(tip).toHaveTextContent('held content')
      const left = parseFloat(tip.style.left)
      expect(left + 300).toBeLessThanOrEqual(1024 - 8)
      expect(left).toBe(1024 - 8 - 300)
      // ...and back: the hold ends with focus still on the anchor, so the hint
      // shows again — narrower content, measured afresh. The outcome's clamp
      // must not survive into it (a hint stranded 200px left of its chip).
      fireEvent.click(screen.getByRole('button', { name: 'idle' }))
      const hint = screen.getByRole('tooltip')
      expect(hint).toHaveTextContent('bubble content')
      expect(parseFloat(hint.style.left)).toBe(900)
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', saved)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
    }
  })

  describe('above bubbles at the viewport top', () => {
    let bubbleHeight: number
    beforeEach(() => {
      bubbleHeight = 214
      vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(() => bubbleHeight)
      vi.stubGlobal('innerHeight', 800)
    })
    afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

    function anchorAt(top: number) {
      const anchor = screen.getByRole('button', { name: 'anchor' })
      vi.spyOn(anchor, 'getBoundingClientRect').mockReturnValue(new DOMRect(60, top, 160, 20))
      vi.spyOn(anchor, 'getClientRects').mockReturnValue([new DOMRect(120, top, 100, 20)] as unknown as DOMRectList)
      return anchor
    }

    it.each([
      { name: 'flips below when above crosses the top', anchorTop: 100, viewport: 800, side: 'below', top: 128, left: 60 },
      { name: 'stays above when it fits', anchorTop: 300, viewport: 800, side: 'above', top: 292, left: 120 },
      { name: 'stays above at the exact top inset', anchorTop: 230, viewport: 800, side: 'above', top: 222, left: 120 },
      { name: 'clamps below when neither side fits and below has more room', anchorTop: 100, viewport: 320, side: 'below', top: 98, left: 60 },
      { name: 'clamps above when neither side fits and above has more room', anchorTop: 190, viewport: 320, side: 'above', top: 222, left: 120 },
      { name: 'keeps the start visible when taller than the viewport', anchorTop: 50, viewport: 180, side: 'below', top: 8, left: 60 },
    ])('$name', ({ anchorTop, viewport, side, top, left }) => {
      vi.stubGlobal('innerHeight', viewport)
      render(<Harness />)
      fireEvent.focus(anchorAt(anchorTop))
      const tip = screen.getByRole('tooltip')
      expect(tip).toHaveAttribute('data-placement', side)
      expect(tip.classList.contains('-translate-y-full')).toBe(side === 'above')
      expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([top, left])
      const topEdge = parseFloat(tip.style.top) - (side === 'above' ? bubbleHeight : 0)
      expect(topEdge).toBeGreaterThanOrEqual(8)
      if (bubbleHeight <= viewport - 16) expect(topEdge + bubbleHeight).toBeLessThanOrEqual(viewport - 8)
    })

    it('re-fits a taller held outcome and restores above when its shorter hint returns', () => {
      vi.stubGlobal('innerHeight', 400)
      bubbleHeight = 100
      render(<HoldHarness />)
      fireEvent.focus(anchorAt(150))
      expect(screen.getByRole('tooltip')).toHaveAttribute('data-placement', 'above')
      expect(screen.getByRole('tooltip')).toHaveStyle({ top: '142px' })
      bubbleHeight = 214
      fireEvent.click(screen.getByRole('button', { name: 'outcome' }))
      expect(screen.getByRole('tooltip')).toHaveAttribute('data-placement', 'below')
      expect(screen.getByRole('tooltip')).toHaveStyle({ top: '178px' })
      bubbleHeight = 100
      fireEvent.click(screen.getByRole('button', { name: 'idle' }))
      expect(screen.getByRole('tooltip')).toHaveAttribute('data-placement', 'above')
      expect(screen.getByRole('tooltip')).toHaveStyle({ top: '142px' })
    })
  })

  describe('explicit below bubbles at the viewport bottom', () => {
    let saved: PropertyDescriptor | undefined
    let savedHeight: number
    function withBubble(height: number) {
      saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: height })
      savedHeight = window.innerHeight
      Object.defineProperty(window, 'innerHeight', { value: 400, configurable: true })
    }
    afterEach(() => {
      Object.defineProperty(window, 'innerHeight', { value: savedHeight, configurable: true })
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', saved)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetHeight
    })
    function focusAnchorAt(top: number, bottom: number) {
      render(<BelowHarness />)
      const anchor = screen.getByRole('button', { name: 'anchor' })
      anchor.getBoundingClientRect = () => ({ top, left: 60, right: 160, bottom, width: 100, height: bottom - top, x: 60, y: top, toJSON: () => ({}) }) as DOMRect
      fireEvent.focus(anchor)
      return screen.getByRole('tooltip')
    }

    it('opens above when it does not fit under the anchor but fits over it (a row low in a list)', () => {
      // Clamping would push the bubble up over the anchor it explains.
      withBubble(30)
      // Anchor bottom at 380: below wants 388, and 388 + 30 > 392; above wants 352, and 352 - 30 >= 8.
      const tip = focusAnchorAt(360, 380)
      expect(tip).toHaveAttribute('data-placement', 'above')
      expect(tip.classList.contains('-translate-y-full')).toBe(true)
      expect(parseFloat(tip.style.top)).toBe(352)
    })

    it('is clamped to the bottom edge when it fits on neither side (a top-bar anchor)', () => {
      // A top-bar pill has no room above; the bubble ends 8px inside the bottom
      // edge instead of off-screen.
      withBubble(300)
      // Below wants 108, and 108 + 300 > 392; above wants 12, and 12 - 300 < 8.
      const tip = focusAnchorAt(20, 100)
      expect(tip).toHaveAttribute('data-placement', 'below')
      expect(parseFloat(tip.style.top)).toBe(400 - 8 - 300)
    })
  })

  it('lifts above a [data-tip-boundary] ancestor so wrapped rows are never covered', () => {
    render(<BoundaryHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    // Anchor sits in a second wrapped row (top 300); the strip starts at 240.
    anchor.getBoundingClientRect = () => ({ top: 300, left: 60, right: 160, bottom: 328, width: 100, height: 28, x: 60, y: 300, toJSON: () => ({}) }) as DOMRect
    screen.getByTestId('boundary').getBoundingClientRect = () => ({ top: 240, left: 8, right: 900, bottom: 340, width: 892, height: 100, x: 8, y: 240, toJSON: () => ({}) }) as DOMRect
    fireEvent.focus(anchor)
    // Boundary top (240) - 8, not anchor top (300) - 8.
    expect(parseFloat(screen.getByRole('tooltip').style.top)).toBe(232)
  })

  it('keeps the anchor position when no boundary ancestor exists', () => {
    render(<Harness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    anchor.getBoundingClientRect = () => ({ top: 300, left: 60, right: 160, bottom: 328, width: 100, height: 28, x: 60, y: 300, toJSON: () => ({}) }) as DOMRect
    fireEvent.focus(anchor)
    expect(parseFloat(screen.getByRole('tooltip').style.top)).toBe(292)
    // The default is the bubble's BOTTOM edge at `top`: pulled up its own height.
    expect(screen.getByRole('tooltip').className).toMatch(/-translate-y-full/)
    expect(screen.getByRole('tooltip')).toHaveAttribute('data-placement', 'above')
  })

  it('opens under the anchor for placement: below (a top-bar anchor has no room above)', () => {
    render(<BelowHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    anchor.getBoundingClientRect = () => ({ top: 8, left: 60, right: 160, bottom: 36, width: 100, height: 28, x: 60, y: 8, toJSON: () => ({}) }) as DOMRect
    fireEvent.focus(anchor)
    const tip = screen.getByRole('tooltip')
    // Anchor bottom (36) + 8, and the bubble's TOP edge sits there: no translate.
    expect(parseFloat(tip.style.top)).toBe(44)
    expect(tip.className).not.toMatch(/-translate-y-full/)
    expect(tip).toHaveAttribute('data-placement', 'below')
    expect(tip.id).toBe(anchor.getAttribute('aria-describedby'))
  })

  it('anchors to the FIRST line fragment of an inline anchor that wraps', () => {
    // An inline chip broken across two lines: fragment one ends line 1 at the
    // right (left 700), fragment two starts line 2 at the left margin (left 20).
    // The bounding box's top-left (20, 300) is where NO fragment is; the bubble
    // belongs above where the chip starts, (700, 300).
    render(<Harness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    const rect = (top: number, left: number, right: number): DOMRect =>
      ({ top, left, right, bottom: top + 20, width: right - left, height: 20, x: left, y: top, toJSON: () => ({}) }) as DOMRect
    anchor.getBoundingClientRect = () => rect(300, 20, 900)
    anchor.getClientRects = () => [rect(300, 700, 900), rect(324, 20, 300)] as unknown as DOMRectList
    fireEvent.focus(anchor)
    const tip = screen.getByRole('tooltip')
    expect(parseFloat(tip.style.top)).toBe(292)
    expect(parseFloat(tip.style.left)).toBe(700)
  })

  it('both placements read the same anchor: above from the first line fragment, below from the bounding box', () => {
    // The two consumers must not regress each other: the chip rows want the
    // bubble above where a wrapped chip STARTS (its first fragment), the
    // top-bar pill (#13516) wants it under the anchor's box. Same rects, both
    // placements, on one tip.
    const rect = (top: number, left: number, right: number): DOMRect =>
      ({ top, left, right, bottom: top + 20, width: right - left, height: 20, x: left, y: top, toJSON: () => ({}) }) as DOMRect
    const { rerender } = render(<PlacementHarness placement="above" />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    anchor.getBoundingClientRect = () => rect(300, 20, 900)
    anchor.getClientRects = () => [rect(300, 700, 900), rect(324, 20, 300)] as unknown as DOMRectList
    fireEvent.focus(anchor)
    let tip = screen.getByRole('tooltip')
    expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([292, 700])
    expect(tip).toHaveAttribute('data-placement', 'above')
    expect(tip.className).toMatch(/-translate-y-full/)

    fireEvent.blur(anchor)
    expect(screen.queryByRole('tooltip')).toBeNull()
    rerender(<PlacementHarness placement="below" />)
    fireEvent.focus(anchor)
    tip = screen.getByRole('tooltip')
    // Bounding box bottom (320) + 8, at the box's left (20): exactly #13516's
    // shape, untouched by the fragment rule.
    expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([328, 20])
    expect(tip).toHaveAttribute('data-placement', 'below')
    expect(tip.className).not.toMatch(/-translate-y-full/)
  })

  describe('placement: flow — an inline anchor in running text', () => {
    const rect = (top: number, left: number, right: number, height = 20): DOMRect =>
      ({ top, left, right, bottom: top + height, width: right - left, height, x: left, y: top, toJSON: () => ({}) }) as DOMRect
    // jsdom lays nothing out, and has no Range.getClientRects at all: the
    // container's first line is read through a Range over its first text node,
    // so give that Range one rect — the first line runs 100..118.
    const savedRange = Object.getOwnPropertyDescriptor(Range.prototype, 'getClientRects')
    beforeEach(() => {
      Object.defineProperty(Range.prototype, 'getClientRects', { configurable: true, value: () => [rect(100, 20, 90, 18)] })
    })
    afterEach(() => {
      if (savedRange) Object.defineProperty(Range.prototype, 'getClientRects', savedRange)
      else delete (Range.prototype as unknown as Record<string, unknown>).getClientRects
    })

    it('opens above from an anchor on the container\'s first line, below from any lower one', () => {
      // A bubble above a chip on line 3 covers line 2 — the words that lead up
      // to the chip, which the reader is reading. Off the first line, the bubble
      // opens under the chip instead; on the first line "above" is off the
      // message altogether, so it stays.
      render(<FlowHarness />)
      const a = screen.getByRole('button', { name: 'anchor A' })
      const b = screen.getByRole('button', { name: 'anchor B' })
      // A starts inside the first line (top 102 < 118).
      a.getBoundingClientRect = () => rect(102, 100, 180)
      // B is a wrapped chip three lines down: fragment one ends line 4 at the
      // right, fragment two starts line 5 at the margin; the box spans both.
      b.getBoundingClientRect = () => ({ top: 170, left: 20, right: 700, bottom: 214, width: 680, height: 44, x: 20, y: 170, toJSON: () => ({}) }) as DOMRect
      b.getClientRects = () => [rect(170, 600, 700), rect(194, 20, 120)] as unknown as DOMRectList
      fireEvent.focus(a)
      let tip = screen.getByRole('tooltip')
      expect(tip).toHaveAttribute('data-placement', 'above')
      expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([94, 100])
      expect(tip.className).toMatch(/-translate-y-full/)
      fireEvent.blur(a)
      expect(screen.queryByRole('tooltip')).toBeNull()
      fireEvent.focus(b)
      tip = screen.getByRole('tooltip')
      expect(tip).toHaveAttribute('data-placement', 'below')
      // Under the chip's BOX (bottom 214 + 8) at the box's left (20): the tail of
      // a wrapped chip, the same shape #13516's `below` reads.
      expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([222, 20])
      expect(tip.className).not.toMatch(/-translate-y-full/)
    })

    it('clamps a tall first-line bubble inside the viewport without flipping below', () => {
      const savedBubbleHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
      const savedViewportHeight = Object.getOwnPropertyDescriptor(window, 'innerHeight')
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 214 })
      Object.defineProperty(window, 'innerHeight', { configurable: true, value: 800 })
      try {
        render(<FlowHarness />)
        const a = screen.getByRole('button', { name: 'anchor A' })
        // The first-line anchor wants an above bubble at 94; its 214px height
        // would put the top edge at -120 without the measured-height clamp.
        a.getBoundingClientRect = () => rect(102, 100, 180)
        fireEvent.focus(a)
        const tip = screen.getByRole('tooltip')
        expect(tip).toHaveAttribute('data-placement', 'above')
        expect(tip.className).toMatch(/-translate-y-full/)
        const topEdge = parseFloat(tip.style.top) - 214
        expect(topEdge).toBe(8)
      } finally {
        if (savedBubbleHeight) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', savedBubbleHeight)
        else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetHeight
        if (savedViewportHeight) Object.defineProperty(window, 'innerHeight', savedViewportHeight)
        else delete (window as unknown as Record<string, unknown>).innerHeight
      }
    })

    it('clamps a lower-line bubble that flips above inside the viewport', () => {
      const savedBubbleHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
      const savedViewportHeight = Object.getOwnPropertyDescriptor(window, 'innerHeight')
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 80 })
      Object.defineProperty(window, 'innerHeight', { configurable: true, value: 800 })
      Object.defineProperty(Range.prototype, 'getClientRects', {
        configurable: true,
        value: () => [rect(10, 20, 90, 18)],
      })
      try {
        render(<FlowHarness />)
        screen.getByTestId('flow').getBoundingClientRect = () => rect(10, 0, 600, 60)
        const b = screen.getByRole('button', { name: 'anchor B' })
        // This lower-line anchor opens below at 58, but the 80px bubble crosses
        // the flow floor at 70. Its above candidate at 22 would start at -58.
        b.getBoundingClientRect = () => rect(30, 100, 180)
        fireEvent.focus(b)
        const tip = screen.getByRole('tooltip')
        expect(tip).toHaveAttribute('data-placement', 'above')
        expect(tip.className).toMatch(/-translate-y-full/)
        const topEdge = parseFloat(tip.style.top) - 80
        expect(topEdge).toBe(8)
      } finally {
        if (savedBubbleHeight) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', savedBubbleHeight)
        else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetHeight
        if (savedViewportHeight) Object.defineProperty(window, 'innerHeight', savedViewportHeight)
        else delete (window as unknown as Record<string, unknown>).innerHeight
      }
    })

    it('keeps a below bubble inside its flow container, and flips above one that would cross the container\'s bottom (the last line, or one near it)', () => {
      // Below the message's box the bubble would sit on whatever follows the
      // message (in a transcript: the timestamp and action row). The container's
      // box is 100..240; the bubble is 30px tall.
      const savedHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 30 })
      try {
        render(<ThreeLineHarness />)
        screen.getByTestId('flow').getBoundingClientRect = () => rect(100, 0, 600, 140)
        const a = screen.getByRole('button', { name: 'anchor A' })
        const b = screen.getByRole('button', { name: 'anchor B' })
        const c = screen.getByRole('button', { name: 'anchor C' })
        a.getBoundingClientRect = () => rect(102, 100, 180)
        // B: below at 172..202 stays inside the box (bottom 240).
        b.getBoundingClientRect = () => rect(144, 120, 200)
        // C wraps to the last line: its box ends at 240, so below (248..278)
        // would cross the floor; the bubble takes its flip — above the FIRST
        // fragment, where a bubble above a wrapped anchor belongs.
        c.getBoundingClientRect = () => ({ top: 196, left: 20, right: 300, bottom: 240, width: 280, height: 44, x: 20, y: 196, toJSON: () => ({}) }) as DOMRect
        c.getClientRects = () => [rect(196, 240, 300), rect(220, 20, 90)] as unknown as DOMRectList
        fireEvent.focus(a)
        expect(screen.getByRole('tooltip')).toHaveAttribute('data-placement', 'above')
        fireEvent.blur(a)
        fireEvent.focus(b)
        let tip = screen.getByRole('tooltip')
        expect(tip).toHaveAttribute('data-placement', 'below')
        expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([172, 120])
        fireEvent.blur(b)
        fireEvent.focus(c)
        tip = screen.getByRole('tooltip')
        expect(tip).toHaveAttribute('data-placement', 'above')
        expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([188, 240])
        expect(tip.className).toMatch(/-translate-y-full/)
      } finally {
        if (savedHeight) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', savedHeight)
        else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetHeight
      }
    })

    it('in a host that clips the container, the floor is the clip edge: a bubble that would cross it flips above', () => {
      // The bubble is a portal the clip cannot cut, so past the clip's bottom it
      // would open outside the box the reader sees — over a card's meta row or
      // the next item. The container runs 100..400 but the clip ends at 200; the
      // bubble is 30px tall.
      const savedHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 30 })
      try {
        render(<ClippedHarness />)
        screen.getByTestId('clip').getBoundingClientRect = () => rect(100, 0, 600, 100)
        screen.getByTestId('flow').getBoundingClientRect = () => rect(100, 0, 600, 300)
        const a = screen.getByRole('button', { name: 'anchor A' })
        const b = screen.getByRole('button', { name: 'anchor B' })
        // A: below at 158..188 stays inside the clip (bottom 200).
        a.getBoundingClientRect = () => rect(130, 120, 200)
        // B: below at 198..228 would cross the clip edge — above instead, even
        // though the container itself runs on to 400.
        b.getBoundingClientRect = () => rect(170, 140, 220)
        fireEvent.focus(a)
        let tip = screen.getByRole('tooltip')
        expect(tip).toHaveAttribute('data-placement', 'below')
        expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([158, 120])
        fireEvent.blur(a)
        fireEvent.focus(b)
        tip = screen.getByRole('tooltip')
        expect(tip).toHaveAttribute('data-placement', 'above')
        expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([162, 140])
      } finally {
        if (savedHeight) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', savedHeight)
        else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetHeight
      }
    })

    it('binds to the OUTERMOST flow container: a nested data-tip-flow inside the message cannot capture the first line or the floor', () => {
      // The renderer's sanitizer lets every `data-*` attribute through, so a
      // message can carry `<div data-tip-flow>` of its own. Bound to that inner
      // element, an anchor on ITS first line would open above — over the
      // message's words the flow rule exists to spare — and its bottom would
      // pass for the message's. The outer first line runs 100..118, the inner
      // one 150..168; the message's box is 100..400, the inner div's 150..200;
      // the bubble is 30px.
      Object.defineProperty(Range.prototype, 'getClientRects', {
        configurable: true,
        value: function (this: Range) {
          const text = this.startContainer.textContent ?? ''
          return [text.includes('inner') ? rect(150, 20, 90, 18) : rect(100, 20, 90, 18)]
        },
      })
      const savedHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 30 })
      try {
        render(<NestedHarness />)
        screen.getByTestId('flow').getBoundingClientRect = () => rect(100, 0, 600, 300)
        screen.getByTestId('inner').getBoundingClientRect = () => rect(150, 0, 600, 50)
        const b = screen.getByRole('button', { name: 'anchor B' })
        b.getBoundingClientRect = () => rect(152, 140, 220)
        fireEvent.focus(b)
        const tip = screen.getByRole('tooltip')
        // A lower line of the MESSAGE: below, at 180..210 — past the inner div's
        // bottom (200), inside the message (400).
        expect(tip).toHaveAttribute('data-placement', 'below')
        expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([180, 140])
      } finally {
        if (savedHeight) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', savedHeight)
        else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetHeight
      }
    })

    it('goes above after all when below does not fit under a lower-line anchor (the last line of a full-height pane)', () => {
      // Below would open the bubble off the bottom of the viewport; a flow
      // anchor carries its above position and takes it, at its first fragment.
      const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 30 })
      const savedHeight = window.innerHeight
    Object.defineProperty(window, 'innerHeight', { value: 400, configurable: true })
      try {
        render(<FlowHarness />)
        const b = screen.getByRole('button', { name: 'anchor B' })
        // A wrapped chip on the pane's last lines: box bottom 380, so below
        // wants 388 and 388 + 30 > 392; its first fragment starts at (346, 600).
        b.getBoundingClientRect = () => ({ top: 346, left: 20, right: 700, bottom: 380, width: 680, height: 34, x: 20, y: 346, toJSON: () => ({}) }) as DOMRect
        b.getClientRects = () => [rect(346, 600, 700), rect(370, 20, 120)] as unknown as DOMRectList
        fireEvent.focus(b)
        const tip = screen.getByRole('tooltip')
        expect(tip).toHaveAttribute('data-placement', 'above')
        expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([338, 600])
        expect(tip.className).toMatch(/-translate-y-full/)
        // The arrow follows the side the bubble ended up on, not the one it asked for.
        expect(screen.getByTestId('instant-tip-arrow').className).toMatch(/-bottom-/)
      } finally {
        Object.defineProperty(window, 'innerHeight', { value: savedHeight, configurable: true })
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', saved)
        else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetHeight
      }
    })

    it('opens above when the anchor has no [data-tip-flow] ancestor', () => {
      render(<FlowOrphanHarness />)
      const anchor = screen.getByRole('button', { name: 'anchor' })
      anchor.getBoundingClientRect = () => rect(300, 60, 160)
      fireEvent.focus(anchor)
      const tip = screen.getByRole('tooltip')
      expect(tip).toHaveAttribute('data-placement', 'above')
      expect(parseFloat(tip.style.top)).toBe(292)
    })

    it('opens above when the container\'s first line cannot be measured', () => {
      // No layout information (jsdom's own state): the old position, never a
      // guess. Same for a container with no text at all.
      delete (Range.prototype as unknown as Record<string, unknown>).getClientRects
      render(<FlowHarness />)
      const b = screen.getByRole('button', { name: 'anchor B' })
      b.getBoundingClientRect = () => rect(170, 20, 700)
      b.getClientRects = () => [rect(170, 600, 700), rect(194, 20, 120)] as unknown as DOMRectList
      fireEvent.focus(b)
      const tip = screen.getByRole('tooltip')
      expect(tip).toHaveAttribute('data-placement', 'above')
      expect([parseFloat(tip.style.top), parseFloat(tip.style.left)]).toEqual([162, 600])
    })

    it('points an arrow at the anchor from the side that faces it, and keeps it on the anchor when the viewport clamp moves the bubble', () => {
      // Several chips can share a line; without a pointer the reader cannot
      // tell which one a bubble answers.
      const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
      Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, value: 300 })
      Object.defineProperty(window, 'innerWidth', { value: 1024, configurable: true })
      try {
        render(<FlowHarness />)
        const a = screen.getByRole('button', { name: 'anchor A' })
        const b = screen.getByRole('button', { name: 'anchor B' })
        a.getBoundingClientRect = () => rect(102, 100, 180)
        b.getBoundingClientRect = () => rect(170, 900, 980)
        fireEvent.focus(a)
        let arrow = screen.getByTestId('instant-tip-arrow')
        // Above the chip: the arrow hangs off the bubble's bottom edge.
        expect(arrow.className).toMatch(/-bottom-/)
        expect(parseFloat(arrow.style.left)).toBe(6)
        fireEvent.blur(a)
        fireEvent.focus(b)
        const tip = screen.getByRole('tooltip')
        arrow = screen.getByTestId('instant-tip-arrow')
        expect(tip).toHaveAttribute('data-placement', 'below')
        expect(arrow.className).toMatch(/-top-/)
        // 900 + 300 crosses the right edge, so the bubble moves left to 716;
        // the arrow moves the other way and still sits at the anchor's left.
        expect(parseFloat(tip.style.left)).toBe(716)
        expect(parseFloat(tip.style.left) + parseFloat(arrow.style.left)).toBe(900 + 6)
      } finally {
        if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', saved)
        else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
      }
    })

    it('draws no arrow for a block anchor (any other placement)', () => {
      render(<Harness />)
      fireEvent.focus(screen.getByRole('button', { name: 'anchor' }))
      expect(screen.getByRole('tooltip')).toBeInTheDocument()
      expect(screen.queryByTestId('instant-tip-arrow')).toBeNull()
    })
  })
})

/** A consumer with a click action, like every real anchor (a chip, a copy
 *  button): the tap must reach it on the first try. */
function ClickHarness({ onClick }: { onClick: () => void }) {
  const { tip, tipHandlers, tipId } = useInstantTip()
  return (
    <>
      <button type="button" onClick={onClick} {...tipHandlers}>anchor</button>
      <InstantTip tip={tip} tipId={tipId}>bubble content</InstantTip>
    </>
  )
}

/** An anchor with no click action (`openOnTap`): the bubble is all it shows. */
function TapOpensHarness() {
  const { tip, tipHandlers, tipId } = useInstantTip({ openOnTap: true })
  return (
    <>
      <button type="button" {...tipHandlers}>anchor</button>
      <InstantTip tip={tip} tipId={tipId}>bubble content</InstantTip>
    </>
  )
}

/** An anchor that opens on the touch release itself (`openOnTouchRelease`). */
function ReleaseOpensHarness() {
  const { tip, tipHandlers, tipId } = useInstantTip({ openOnTouchRelease: true })
  return (
    <>
      <button type="button" {...tipHandlers}>anchor</button>
      <InstantTip tip={tip} tipId={tipId}>bubble content</InstantTip>
    </>
  )
}

/** The events a browser sends for one finger tap, in order: the touch
 *  pointer's own events, then the mouse events it replays once the finger
 *  lifts (mousedown moves focus), then the click. */
function tap(el: HTMLElement) {
  fireEvent.pointerEnter(el, { pointerType: 'touch' })
  fireEvent.pointerDown(el, { pointerType: 'touch' })
  fireEvent.pointerUp(el, { pointerType: 'touch' })
  fireEvent.mouseEnter(el)
  fireEvent.mouseDown(el)
  fireEvent.focus(el)
  fireEvent.mouseUp(el)
  fireEvent.click(el)
}

// iOS Safari drops the click of a tap whose replayed mouseover makes new
// content appear, so a hint mounted from mouseenter cost every InstantTip
// anchor a second tap. The gate reads the tap's own pointer events.
describe('InstantTip on touch', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('a touch tap runs the anchor\'s click and never mounts the bubble', () => {
    const onClick = vi.fn()
    render(<ClickHarness onClick={onClick} />)
    tap(screen.getByRole('button', { name: 'anchor' }))
    expect(onClick).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS * 5) })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a mouse on a touch device still hovers: pointerType mouse opens after the delay', () => {
    render(<Harness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.pointerEnter(anchor, { pointerType: 'mouse' })
    fireEvent.mouseEnter(anchor)
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it('a mouse arriving right after a tap on the same anchor hovers normally', () => {
    render(<Harness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    tap(anchor)
    fireEvent.blur(anchor)
    fireEvent.mouseLeave(anchor)
    fireEvent.pointerEnter(anchor, { pointerType: 'mouse' })
    fireEvent.mouseEnter(anchor)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it('keyboard focus after the tap has settled still shows synchronously', () => {
    render(<Harness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    tap(anchor)
    fireEvent.blur(anchor)
    act(() => { vi.advanceTimersByTime(TOUCH_REPLAY_WINDOW_MS) })
    fireEvent.focus(anchor)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it('openOnTap: an anchor with no click action opens its bubble on a tap', () => {
    render(<TapOpensHarness />)
    tap(screen.getByRole('button', { name: 'anchor' }))
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it('openOnTap: the touch release opens nothing; the replayed focus opens it, before the click', () => {
    render(<TapOpensHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.pointerEnter(anchor, { pointerType: 'touch' })
    fireEvent.pointerDown(anchor, { pointerType: 'touch' })
    fireEvent.pointerUp(anchor, { pointerType: 'touch' })
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.mouseEnter(anchor)
    pressMouse(anchor)
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.focus(anchor)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it('openOnTouchRelease: the first touch pointerup opens without focus or mouse replay', () => {
    render(<ReleaseOpensHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.pointerDown(anchor, { pointerType: 'touch' })
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.pointerUp(anchor, { pointerType: 'touch' })
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    expect(document.activeElement).not.toBe(anchor)
  })

  it('openOnTouchRelease: a mouse pointerup opens nothing, and a mouse still hovers', () => {
    render(<ReleaseOpensHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.pointerEnter(anchor, { pointerType: 'mouse' })
    fireEvent.pointerDown(anchor, { pointerType: 'mouse' })
    fireEvent.pointerUp(anchor, { pointerType: 'mouse' })
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.mouseEnter(anchor)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it.each([false, true])('openOnTouchRelease: after scroll a retap reopens with focused=%s and no new focus event', focused => {
    render(<ReleaseOpensHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    fireEvent.pointerDown(anchor, { pointerType: 'touch' })
    fireEvent.pointerUp(anchor, { pointerType: 'touch' })
    if (focused) act(() => anchor.focus())
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.scroll(window)
    expect(screen.queryByRole('tooltip')).toBeNull()
    // Replayed enter/focus must not reopen a dismissed hint or arm a timer.
    fireEvent.mouseEnter(anchor)
    fireEvent.focus(anchor)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.pointerDown(anchor, { pointerType: 'touch' })
    fireEvent.pointerUp(anchor, { pointerType: 'touch' })
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    expect(document.activeElement === anchor).toBe(focused)
  })

  it('openOnTouchRelease: Escape closes the hint', () => {
    render(<ReleaseOpensHarness />)
    tap(screen.getByRole('button', { name: 'anchor' }))
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('openOnTouchRelease: an outside pointerdown closes in capture phase without moving focus', () => {
    render(<ReleaseOpensHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    const child = document.createElement('span')
    anchor.append(child)
    tap(anchor)
    fireEvent.pointerDown(child, { pointerType: 'touch' })
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    const outside = document.createElement('div')
    outside.addEventListener('pointerdown', e => e.stopPropagation())
    document.body.append(outside)
    try {
      fireEvent.pointerDown(outside, { pointerType: 'touch' })
      expect(screen.queryByRole('tooltip')).toBeNull()
    } finally { outside.remove() }
  })

  it('openOnTap: an outside pointerdown leaves the hint to its own blur, as before', () => {
    render(<TapOpensHarness />)
    tap(screen.getByRole('button', { name: 'anchor' }))
    fireEvent.pointerDown(document.body, { pointerType: 'touch' })
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it.each([false, true])('an outside pointerdown does not dismiss a held outcome with openOnTouchRelease=%s', openOnTouchRelease => {
    render(<HoldHarness openOnTouchRelease={openOnTouchRelease} />)
    tap(screen.getByRole('button', { name: 'anchor' }))
    fireEvent.click(screen.getByRole('button', { name: 'outcome' }))
    fireEvent.pointerDown(document.body, { pointerType: 'touch' })
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
  })

  it('openOnTouchRelease: a tap survives the browser replay mouseleave until focus leaves', () => {
    render(<ReleaseOpensHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    tap(anchor)
    fireEvent.mouseLeave(anchor)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.blur(anchor)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('an outcome the tap produced still opens its held bubble at the tapped anchor', () => {
    // The copy chip: the tap copies, and "Copied!" is the only sign it did.
    render(<HoldHarness />)
    const anchor = screen.getByRole('button', { name: 'anchor' })
    tap(anchor)
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'outcome' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent('held content')
  })
})
