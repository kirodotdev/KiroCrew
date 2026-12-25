import { useState, type ComponentProps } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { DecisionCardBody } from './DecisionCardBody'
import { OPEN_MS } from './tray/constants'
import { decisionCardsApi, type DecisionCard } from '../api/decisionCards'

const CARD = {
  card_id: 'a'.repeat(32), open_id: 'o', slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'go', title: 'Ship it?', subtitle: '',
  answers: [{ id: 'a', label: 'Ship', send: 'Ship it' }], has_body: false, has_later: false,
  chart: { type: 'checks', rows: [{ name: 'License scan', state: 'bad' }] },
} as unknown as DecisionCard

/** The tray card's part: it holds whether all the evidence shows. */
function Body(props: Omit<ComponentProps<typeof DecisionCardBody>, 'all' | 'onAll'>) {
  const [all, setAll] = useState(false)
  return <DecisionCardBody {...props} all={all} onAll={setAll} />
}

const body = (evidenceNow: boolean, card = CARD) => (
  <QueryClientProvider client={new QueryClient()}>
    <Body card={card} botName="Ada" titleId="t" evidenceNow={evidenceNow} onAnswer={() => {}} onAsk={() => {}} />
  </QueryClientProvider>
)

describe('DecisionCardBody evidence', () => {
  afterEach(() => { vi.useRealTimers() })

  it('is drawn with the card that opens', () => {
    render(body(true))
    expect(screen.getByText('License scan')).toBeInTheDocument()
  })

  it('waits for the open motion on a card mounted beside the open one, and is there at once when that card opens', () => {
    vi.useFakeTimers()
    const { rerender } = render(body(false))
    act(() => { vi.advanceTimersByTime(OPEN_MS - 1) })
    expect(screen.queryByText('License scan')).toBeNull()
    rerender(body(true))
    expect(screen.getByText('License scan')).toBeInTheDocument()
  })

  it('is drawn beside the open card once the motion has ended', () => {
    vi.useFakeTimers()
    render(body(false))
    act(() => { vi.advanceTimersByTime(OPEN_MS + 50) })
    expect(screen.getByText('License scan')).toBeInTheDocument()
  })
})

describe('DecisionCardBody while its details are still being read', () => {
  let answer: (html: string) => void
  let refuse: (e: Error) => void
  const LOADING = 'Loading details…'
  const line = () => screen.queryByText(LOADING)
  const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
  const arrive = async (html: string) => { await act(async () => { answer(html) }); await pass(1) }
  const show = (evidenceNow = true) => render(
    <QueryClientProvider client={new QueryClient()}>
      <Body card={{ ...CARD, has_body: true }} botName="Ada" titleId="t" evidenceNow={evidenceNow} onAnswer={() => {}} onAsk={() => {}} />
    </QueryClientProvider>,
  )
  beforeEach(() => {
    vi.useFakeTimers()
    vi.spyOn(decisionCardsApi, 'page').mockImplementation(() => new Promise((ok, no) => { answer = ok; refuse = no }))
  })
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

  it('says so on the line that is already there, a picture shown or not, with Send live', async () => {
    show()
    await pass(1000)
    expect(line()).toBeInTheDocument()
    // On the line that names the Bot, so the card is as tall with it as without.
    expect(line()!.parentElement).toContainElement(screen.getByText('From Ada'))
    expect(line()).toHaveAttribute('role', 'status')
    expect(screen.getByText('License scan')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled()
    await arrive('<p>Why now</p>')
    await pass(1)
    expect(screen.getByText('Why now')).toBeInTheDocument()
    expect(line()).toBeNull()
  })

  it('never flashes: a quick read shows no line, and a shown line stays long enough to read', async () => {
    show()
    await pass(250)
    await arrive('<p>Why now</p>')
    await pass(2000)
    expect(line()).toBeNull()
  })

  it('keeps a line that has just come for a moment after the details arrive', async () => {
    show()
    await pass(310)
    expect(line()).toBeInTheDocument()
    await arrive('<p>Why now</p>')
    await pass(200)
    expect(screen.getByText('Why now')).toBeInTheDocument()
    expect(line()).toBeInTheDocument()
    await pass(400)
    expect(line()).toBeNull()
  })

  it('gives way to the reason when the read fails', async () => {
    show()
    await pass(1000)
    await act(async () => { refuse(new Error('x')) })
    await pass(1)
    expect(line()).toBeNull()
    expect(screen.getByText(/could not be loaded/)).toBeInTheDocument()
  })
})

describe('DecisionCardBody evidence that scrolls once unfolded', () => {
  const TOTAL = 500
  let room = 200
  let measure: (() => void)[] = []
  const scroller = () => screen.getByTestId('decision-card-page').parentElement as HTMLElement
  /** The edges that fade, as the box names them and as it is masked. */
  const faded = () => {
    const el = scroller(), edges = [el.hasAttribute('data-more-above') && 'top', el.hasAttribute('data-more-below') && 'bottom'].filter(Boolean)
    expect(el.className.includes('mask-image')).toBe(edges.length > 0)
    return edges
  }
  const scrollTo = (top: number) => { scroller().scrollTop = top; fireEvent.scroll(scroller()) }

  beforeEach(() => {
    room = 200
    measure = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(cb: () => void) { measure.push(cb) }
      observe() {}
      disconnect() {}
    })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(TOTAL)
    vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockImplementation(() => Math.max(TOTAL, room))
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(() => room)
    render(body(true))
    act(() => { measure.forEach(m => m()) })
    expect(faded()).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Show all' }))
    act(() => { measure.forEach(m => m()) })
  })
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

  it('fades the edge that hides some of it, and not the bottom one at its end', () => {
    expect(faded()).toEqual(['bottom'])
    scrollTo(100)
    expect(faded()).toEqual(['top', 'bottom'])
    scrollTo(TOTAL - room)
    expect(faded()).toEqual(['top'])
    fireEvent.click(screen.getByRole('button', { name: 'Show less' }))
    expect(faded()).toEqual([])
  })

  it('fades neither edge when all of it fits', () => {
    expect(faded()).toEqual(['bottom'])
    room = TOTAL
    act(() => { measure.forEach(m => m()) })
    expect(faded()).toEqual([])
    expect(screen.getByRole('button', { name: 'More below' })).toHaveClass('invisible')
  })

  it('draws that button once the card has grown, not after a fixed time', () => {
    const cue = screen.getByRole('button', { name: 'More below' })
    expect(scroller()).toHaveClass('peer')
    expect(cue.parentElement).toHaveClass('peer-data-[growing]:hidden')
    // Its fade starts as it is drawn: a delay would start counting before the card has grown.
    expect(cue.className).toMatch(/animate-\[ft-fade_\d+ms_both\]/)
  })

  it('has a button that scrolls one page down, and none at the end', () => {
    const by = vi.fn((o: ScrollToOptions) => scrollTo(scroller().scrollTop + (o.top ?? 0)))
    scroller().scrollBy = by as unknown as typeof Element.prototype.scrollBy
    const down = () => screen.getByRole('button', { name: 'More below' })
    down().focus()
    fireEvent.click(down())
    expect(by).toHaveBeenLastCalledWith({ top: room * 0.8, behavior: 'smooth' })
    expect(down()).toHaveFocus()
    expect(down()).not.toHaveClass('invisible')
    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    fireEvent.click(down())
    expect(by).toHaveBeenLastCalledWith({ top: room * 0.8, behavior: 'auto' })
    // At the end it hides, and the keyboard's focus goes on to the next control.
    expect(scroller().scrollTop).toBeGreaterThanOrEqual(TOTAL - room)
    expect(down()).toHaveClass('invisible')
    expect(screen.getByRole('button', { name: 'Show less' })).toHaveFocus()
  })
})

describe('DecisionCardBody folded evidence that loses room after it was fitted', () => {
  const LINE = 20
  const ROW = 40
  const TIMELINE = { ...CARD, chart: { type: 'timeline', rows: ['Backup', 'Report', 'Index', 'Clean-up'].map(name => ({ name, from: '23:00', to: '23:30' })) } } as unknown as DecisionCard
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); Reflect.deleteProperty(Range.prototype, 'getClientRects') })

  /** The card with *total* px of evidence, and how it stands once its evidence box is *h* tall. */
  const show = (total: number, card = CARD) => {
    let room = total
    const measure = new Set<() => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: () => void) { measure.add(cb) }
      observe() {}
      disconnect() { measure.delete(this.cb) }
    })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(total)
    vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(total)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(() => room)
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      if (this.matches('[data-check]')) return { top: 0, bottom: 0, height: 0 } as DOMRect
      if (!this.matches('[data-whole]')) return { top: 0, bottom: total, height: total } as DOMRect
      const top = [...document.querySelectorAll('[data-whole]')].indexOf(this) * ROW
      return { top, bottom: top + ROW, height: ROW } as DOMRect
    })
    Range.prototype.getClientRects = () => Array.from({ length: total / LINE }, (_, i) => ({ top: i * LINE, bottom: (i + 1) * LINE })) as unknown as DOMRectList
    render(body(true, card))
    const scroller = screen.getByTestId('decision-card-page').parentElement as HTMLElement
    return {
      scroller,
      at: (h: number) => {
        room = h
        act(() => { measure.forEach(m => m()) })
        return h - (parseFloat(/inset\(0(?:px)? 0(?:px)? ([\d.]+)px/.exec(scroller.style.clipPath)?.[1] ?? '0'))
      },
    }
  }

  it('shows whole lines only at every height, and all it had once the room is back', () => {
    const { scroller, at } = show(500)
    expect(screen.getByRole('button', { name: 'Show all' })).toBeVisible()
    expect(scroller).toHaveClass('overflow-y-hidden')
    for (let h = 220; h >= 0; h -= 7) {
      const drawn = at(h)
      expect(drawn % LINE).toBe(0)
      expect(h - drawn).toBeLessThan(LINE)
    }
    expect(at(220)).toBe(220)
    // Unfolded it scrolls, with its own edge.
    fireEvent.click(screen.getByRole('button', { name: 'Show all' }))
    at(133)
    expect(scroller.style.clipPath).toBe('')
    expect(scroller).toHaveClass('overflow-y-auto')
  })

  it('shows the rows of a timeline that fit, not none of it', () => {
    const { at } = show(500, TIMELINE)
    // Rows of 40, two lines of text each: a row the fold cuts through goes, the ones over it stay.
    expect(at(150)).toBe(120)
    expect(at(130)).toBe(120)
    expect(at(96)).toBe(80)
  })

  it('scrolls and fades its edge when it was short enough to stand unfolded', () => {
    const { scroller, at } = show(200)
    expect(screen.queryByRole('button', { name: 'Show all' })).toBeNull()
    expect(scroller).not.toHaveAttribute('data-more-below')
    at(133)
    expect(scroller).toHaveClass('overflow-y-auto')
    expect(scroller).toHaveAttribute('data-more-below')
  })
})
