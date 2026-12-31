import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { DecisionCardBody } from './DecisionCardBody'
import { SCROLL_MIN } from './CardScroll'
import { phonePace } from './tray/pace'
import { decisionCardsApi, type DecisionCard } from '../api/decisionCards'

const CARD = {
  card_id: 'a'.repeat(32), open_id: 'o', slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'go', title: 'Ship it?', subtitle: '',
  answers: [{ id: 'a', label: 'Ship', send: 'Ship it' }], has_body: false,
  chart: { type: 'checks', rows: [{ name: 'License scan', state: 'bad' }] },
} as unknown as DecisionCard

const body = (evidenceNow: boolean, card = CARD) => (
  <QueryClientProvider client={new QueryClient()}>
    <DecisionCardBody card={card} botName="Ada" titleId="t" evidenceNow={evidenceNow} onAnswer={() => {}} />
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
    act(() => { vi.advanceTimersByTime(phonePace(true).ms - 1) })
    expect(screen.queryByText('License scan')).toBeNull()
    rerender(body(true))
    expect(screen.getByText('License scan')).toBeInTheDocument()
  })

  it('is drawn beside the open card once the motion has ended', () => {
    vi.useFakeTimers()
    render(body(false))
    act(() => { vi.advanceTimersByTime(phonePace(true).ms + 50) })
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
  const show = () => render(body(true, { ...CARD, has_body: true }))
  beforeEach(() => {
    vi.useFakeTimers()
    vi.spyOn(decisionCardsApi, 'page').mockImplementation(() => new Promise((ok, no) => { answer = html => ok({ html }); refuse = no }))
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
    expect(screen.getByRole('button', { name: 'Ship' })).toBeEnabled()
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

describe('DecisionCardBody evidence too tall for the card', () => {
  /** How tall the evidence is, the room its box has, and what the box around both holds beyond its own room. */
  let total: number, room: number, over: number
  let measure: Set<() => void>
  const evidence = () => document.querySelector<HTMLElement>('[data-card-evidence]')!
  const outer = () => document.querySelector<HTMLElement>('[data-card-answers]')!
  /** The edges of *el* that fade, as the box names them and as it is masked. */
  const faded = (el: HTMLElement) => {
    const edges = [el.hasAttribute('data-more-above') && 'top', el.hasAttribute('data-more-below') && 'bottom'].filter(Boolean)
    expect(el.className.includes('mask-image')).toBe(edges.length > 0)
    return edges
  }
  const shades = () => document.querySelectorAll('[data-more-shade]').length
  const fit = () => act(() => { measure.forEach(m => m()) })
  const scrollTo = (top: number) => { evidence().scrollTop = top; fireEvent.scroll(evidence()) }

  beforeEach(() => {
    ;[total, room, over] = [500, 200, 0]
    measure = new Set()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: () => void) { measure.add(cb) }
      observe() {}
      disconnect() { measure.delete(this.cb) }
    })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(() => total)
    const least = (el: Element) => parseFloat((el as HTMLElement).style.minHeight) || 0
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return this === evidence() ? Math.max(room, least(this)) : 400 })
    vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockImplementation(function (this: Element) {
      return this === evidence() ? Math.max(total, room) : 400 + over
    })
  })
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

  /** A card whose answers are picked first, so they stand under its evidence. */
  const PICKED = { ...CARD, answers: ['Ship', 'Hold', 'Drop'].map(label => ({ id: label.toLowerCase(), label, recommended: label === 'Ship' })) } as unknown as DecisionCard

  it('scrolls between the question and the answers, which are outside the box that moves', () => {
    render(body(true, PICKED))
    fit()
    expect(evidence()).toHaveClass('overflow-y-auto', 'overscroll-contain')
    expect(evidence()).toContainElement(screen.getByText('License scan'))
    for (const still of [screen.getByTestId('decision-card-title'), ...screen.getAllByRole('radio'), screen.getByRole('button', { name: 'Ship' })]) expect(evidence()).not.toContainElement(still)
    expect(screen.queryByRole('button', { name: /Show all|More below/ })).toBeNull()
  })

  it('takes along what its one answer does, whose name stands on its button', () => {
    render(body(true, { ...CARD, answers: [{ id: 'a', label: 'Ship', effect: 'Everyone has it today.' }] } as unknown as DecisionCard))
    fit()
    expect(evidence()).toContainElement(screen.getByText('Everyone has it today.'))
    expect(evidence()).not.toContainElement(screen.getByRole('button', { name: 'Ship' }))
  })

  it('fades the edge that hides some of it, and nothing at its end', () => {
    render(body(true))
    fit()
    expect([faded(evidence()), shades()]).toEqual([['bottom'], 1])
    scrollTo(100)
    expect([faded(evidence()), shades()]).toEqual([['top', 'bottom'], 1])
    scrollTo(total - room)
    expect([faded(evidence()), shades()]).toEqual([['top'], 0])
  })

  it('is a stop for the keyboard, named by the question, only while it scrolls', () => {
    render(body(true))
    fit()
    expect(screen.getByRole('region', { name: 'Ship it?' })).toBe(evidence())
    expect(evidence()).toHaveAttribute('tabindex', '0')
    room = total
    fit()
    expect(faded(evidence())).toEqual([])
    expect(evidence()).not.toHaveAttribute('tabindex')
    expect(screen.queryByRole('region')).toBeNull()
  })

  it('scrolls as one with answers that leave it too little room, and by itself again once there is room', () => {
    render(body(true, PICKED))
    ;[room, over] = [40, 70]
    fit()
    expect(evidence().style.minHeight).toBe(`${total}px`)
    expect(faded(outer())).toEqual(['bottom'])
    // A finger over evidence that does not scroll itself moves the box around both. The evidence
    // has its new height now, so it is measured once more, as a browser does.
    fit()
    expect(outer()).toHaveClass('overscroll-contain')
    expect(evidence()).not.toHaveClass('overscroll-contain')
    ;[room, over] = [150, 0]
    fit()
    fit()
    expect(evidence()).toHaveClass('overscroll-contain')
    expect(evidence().style.minHeight).toBe(`${SCROLL_MIN}px`)
    expect(faded(outer())).toEqual([])
  })

  it('keeps its place when the box is fitted again', () => {
    render(body(true))
    fit()
    scrollTo(120)
    room = 160
    fit()
    expect(evidence().scrollTop).toBe(120)
  })
})
