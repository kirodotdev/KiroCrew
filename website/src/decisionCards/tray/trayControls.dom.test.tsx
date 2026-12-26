/** The tray's settings, its icon in the top bar, and going from an open card to the next. */
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

const get = vi.fn((_url: string) => Promise.resolve(new Response('{}')))
const post = vi.fn((_url: string, _body?: object) => Promise.resolve(new Response('{}')))
vi.mock('../../api/apiTransport', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/apiTransport')>()),
  apiTransport: { get: (url: string) => get(url), getWithSignal: (url: string) => get(url), post: (url: string, body?: object) => post(url, body), j: (r: Response) => r.json() },
}))
vi.mock('../../hooks/usePreviewFlag', () => ({ usePreviewFlag: () => true }))
vi.mock('../../hooks/usePreviewFlagServerSync', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/usePreviewFlagServerSync')>()),
  whenPreviewFlagSaved: () => Promise.resolve(),
}))
vi.mock('../../hooks/useReducedMotion', () => ({ useReducedMotion: () => true }))

import DecisionTray from './DecisionTray'
import { DecisionBarSlot } from './barSlot'
import { TrayBarIcon } from './TrayBarIcon'
import { TRAY_SETTINGS_KEY, readTraySettings, type TraySettings } from './traySettings'
import { applyDecisionCardsFrame, type DecisionCard } from '../../api/decisionCards'
import * as focusMode from '../../hooks/useFocusMode'
import { i18next } from '../../i18n/all'
import { store } from '../../store'
import { TrayCard, type TrayCardProps } from './TrayCard'
import { RowMotion } from './rowMotion'
import { RowShift } from './rowShift'
import { WAIT_POLL_MS } from './constants'

const MIN_KEY = 'kirocrew.decisionTray.minimized'

const card = (n: number): DecisionCard => ({
  card_id: String(n).repeat(32), open_id: `open-${n}`, slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'choose',
  title: `Card ${n}`, subtitle: 'Why.', answers: [{ id: 'a', label: 'Use A', send: 'A' }, { id: 'b', label: 'Use B', send: 'B' }],
  has_later: false,
})
const body = (cards: DecisionCard[], seq: number) => ({ epoch: 1, seq, cards })

/** A window *width* wide, to every rule that asks for a widest. */
function phone(width = 390) {
  vi.stubGlobal('matchMedia', (q: string) => ({ matches: width <= Number(/max-width: (\d+)px/.exec(q)?.[1] ?? -1), media: q, addEventListener: () => {}, removeEventListener: () => {} }))
}

const toggle = () => document.querySelector<HTMLElement>('[data-testid=decision-bar-icon], [data-testid=decision-tray-pill]')

/** A page with the tray, its row *open*: a computer's starts put away, so its icon is pressed. */
async function mount({ cards = [card(1), card(2), card(3)], settings = {}, slot, open = true, page }: { cards?: DecisionCard[]; settings?: Partial<TraySettings>; slot?: 'focus' | 'phone'; open?: boolean; page?: ReactNode } = {}) {
  localStorage.setItem(TRAY_SETTINGS_KEY, JSON.stringify(settings))
  get.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(body(cards, 1)))))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={store}><QueryClientProvider client={qc}><MemoryRouter>
      <header>{slot && <DecisionBarSlot place={slot} />}</header>
      <main>{page}</main>
      <DecisionTray />
    </MemoryRouter></QueryClientProvider></Provider>,
  )
  if (cards.length) await waitFor(() => expect(screen.getByTestId('decision-tray')).toBeInTheDocument())
  else await waitFor(() => expect(qc.isFetching()).toBe(0))
  const put = toggle()
  if (open && put) fireEvent.click(put)
  return qc
}

/** A chat's input box as `ChatInput` marks it. */
const Chat = ({ draft = false }: { draft?: boolean }) => <div className="input-area" data-composer-draft={draft ? '' : undefined}><textarea data-composer-input="" aria-label="Message" /></div>

const titles = () => screen.getAllByRole('article').map(a => a.getAttribute('aria-label'))
const openTitle = () => document.querySelector('[data-testid=decision-card][data-stage=open]')?.getAttribute('aria-label') ?? null
const openCard = (title: string) => fireEvent.click(screen.getByRole('button', { name: title }))
const minimize = () => fireEvent.click(screen.getByRole('button', { name: 'Minimize decisions' }))
const settingsPanel = () => {
  fireEvent.click(screen.getByRole('button', { name: 'Decision settings' }))
  return within(screen.getByTestId('decision-settings-panel'))
}

describe('the tray\'s controls', () => {
  beforeEach(() => { get.mockReset(); post.mockReset(); post.mockImplementation(() => Promise.resolve(new Response('{}'))) })
  afterEach(() => { vi.unstubAllGlobals(); localStorage.removeItem(TRAY_SETTINGS_KEY); localStorage.removeItem(MIN_KEY) })

  it('keeps room for as many cards when it is measured while it unfolds, drawn smaller than it is', async () => {
    let scale = 1
    const isBox = (e: Element) => e.querySelector(':scope > [data-testid=decision-tray-row]') !== null
    const wide = (e: Element) => e.getAttribute('data-testid') === 'decision-tray-area' ? 1000 : e.hasAttribute('data-align') ? 906 : isBox(e) ? 730 : 0
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) { return wide(this) })
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) { return new DOMRect(0, 0, wide(this) * (isBox(this) ? scale : 1), 100) })
    onTestFinished(() => { vi.restoreAllMocks() })
    await mount({ cards: [1, 2, 3, 4, 5, 6, 7, 8, 9].map(card) })
    const box = screen.getByTestId('decision-tray-row').parentElement!
    const cap = box.style.maxWidth
    expect(parseFloat(cap)).toBeGreaterThan(600)
    scale = 0.3
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(box.style.maxWidth).toBe(cap)
  })

  it('shows the newest card first, or last when its settings say so', async () => {
    await mount()
    expect(titles()).toEqual(['Card 3', 'Card 2', 'Card 1'])
    fireEvent.click(settingsPanel().getByRole('radio', { name: 'Last' }))
    expect(titles()).toEqual(['Card 1', 'Card 2', 'Card 3'])
  })

  it('offers a phone the top bar and whether a new card opens the tray, and a computer the corner and no such choice', async () => {
    phone()
    await mount({ slot: 'phone' })
    const panel = settingsPanel()
    expect(panel.getByRole('radio', { name: 'Top bar' })).toBeChecked()
    expect(panel.getByRole('radio', { name: 'Where it is' })).toBeInTheDocument()
    expect(panel.getByText('Open when a new card comes')).toBeInTheDocument()
    cleanup()
    vi.unstubAllGlobals()
    await mount({ slot: 'focus' })
    const wide = settingsPanel()
    expect(wide.getAllByRole('radio').map(r => r.getAttribute('aria-label'))).toEqual(['Bottom right corner', 'Beside the Focus mode button', 'First', 'Last'])
    expect(wide.queryByText('Open when a new card comes')).toBeNull()
  })

  it('goes to a phone\'s top bar also where the cards are laid out as on a wide page', async () => {
    phone(600)
    await mount({ slot: 'phone' })
    const panel = settingsPanel()
    expect(panel.getByRole('radio', { name: 'Top bar' })).toBeChecked()
    minimize()
    expect(screen.getByTestId('decision-bar-icon')).toBeInTheDocument()
  })

  it('marks no place to minimize to when the page does not offer the saved one, and saves the one picked', async () => {
    vi.spyOn(focusMode, 'useFocusModeOffered').mockReturnValue(false)
    onTestFinished(() => { vi.restoreAllMocks() })
    await mount({ settings: { minimizeTo: 'focus' } })
    const corner = settingsPanel().getByRole('radio', { name: 'Bottom right corner' })
    expect(corner).not.toBeChecked()
    fireEvent.click(corner)
    expect(readTraySettings().minimizeTo).toBe('corner')
    expect(corner).toBeChecked()
  })

  it.each([['focus', false], ['phone', true]] as const)('minimizes to an icon in the top bar (%s) that says how many wait, and opens the row again', async (slot, narrow) => {
    if (narrow) phone()
    const qc = await mount({ slot, page: <Chat draft /> })
    await waitFor(() => expect(screen.queryByTestId('decision-bar-group')).toBeNull())
    minimize()
    const icon = screen.getByRole('button', { name: 'Decisions waiting for you: 3' })
    expect(screen.getByTestId('decision-bar-line')).toBeInTheDocument()
    expect(screen.getByTestId('decision-tray').style.display).toBe('none')
    act(() => applyDecisionCardsFrame(qc, body([card(1), card(2), card(3), card(4)], 2)))
    await waitFor(() => expect(icon).toHaveAccessibleName('Decisions waiting for you: 4'))
    fireEvent.click(icon)
    expect(titles()).toHaveLength(4)
    expect(openTitle()).toBeNull()
    await waitFor(() => expect(screen.queryByTestId('decision-bar-group')).toBeNull())
  })

  it.each([[false, '0'], [true, '1']])('keeps the line beside the icon unseen until the tray is nearly there (reduced motion: %s)', (reduced, opacity) => {
    const slot = document.body.appendChild(document.createElement('span'))
    onTestFinished(() => slot.remove())
    render(<TrayBarIcon slot={slot} shown count={3} reduced={reduced} coming onOpen={() => {}} />)
    expect(screen.getByTestId('decision-bar-line').style.opacity).toBe(opacity)
  })

  /** A bar whose icon takes 36px with 6px between things, and the icon in it. */
  function barWithIcon(place: 'focus' | 'phone', reduced: boolean) {
    const bar = document.body.appendChild(document.createElement('header')), slot = document.createElement('span')
    bar.style.columnGap = '6px'
    bar.append(slot)
    slot.dataset.place = place
    Object.defineProperty(slot, 'offsetWidth', { configurable: true, value: 36 })
    onTestFinished(() => bar.remove())
    const icon = (shown: boolean) => <TrayBarIcon slot={slot} shown={shown} count={3} reduced={reduced} coming={shown} onOpen={() => {}} />
    const view = render(icon(true))
    return { show: (on: boolean) => view.rerender(icon(on)), margin: () => parseFloat(slot.style.marginLeft || '0') }
  }

  it('takes the icon\'s room from the search box bit by bit, and gives it back from where it is', async () => {
    const { show, margin } = barWithIcon('focus', false)
    // Its first frame moves nothing: the icon's own width is pulled back.
    expect(margin()).toBe(-42)
    await waitFor(() => expect(margin()).toBeGreaterThan(-30))
    const at = margin()
    show(false)
    expect(margin()).toBe(at)
    await waitFor(() => expect(margin()).toBeLessThan(at))
    show(true)
    await waitFor(() => expect(margin()).toBe(0))
  })

  it.each([['focus', true], ['phone', false]] as const)('gives the icon its room at once with reduced motion, and on a phone (%s)', (place, reduced) => {
    expect(barWithIcon(place, reduced).margin()).toBe(0)
  })

  // The icon leaves the page once every motion of its own is over: one it has no use for keeps a phone's title cut for longer.
  it.each([['focus', true], ['phone', false]] as const)('moves room only in a bar that has it to give (%s: %s)', (place, moves) => {
    barWithIcon(place, false)
    expect(screen.getByTestId('decision-bar-group').style.getPropertyValue('--bar-room') !== '').toBe(moves)
  })

  it('keeps the icon in the bar while the page it was on goes after the one that came', async () => {
    await mount({ open: false })
    const page = (key: string) => <DecisionBarSlot key={key} place="focus" />
    const first = render(page('a')), next = render(page('b'))
    first.unmount()
    await waitFor(() => expect(next.container).toContainElement(screen.getByTestId('decision-bar-icon')))
    next.unmount()
    expect(screen.queryByTestId('decision-bar-icon')).toBeNull()
  })

  const pressScrim = () => { const s = screen.getByTestId('decision-tray-scrim'); fireEvent.pointerDown(s, { pointerType: 'mouse' }); fireEvent.click(s) }
  it.each([
    ['Escape', () => fireEvent.keyDown(document.activeElement!, { key: 'Escape' })],
    ['a press on the dimmed page', pressScrim],
  ] as const)('closes only its settings with %s, and keeps the open card and its pick', async (_, close) => {
    phone()
    await mount({ slot: 'phone' })
    openCard('Card 2')
    // A phone has the open faces of the cards beside it ready too.
    const pick = () => within(screen.getByRole('article', { name: 'Card 2' })).getByRole('radio', { name: /Use B/ })
    fireEvent.click(pick())
    const panel = settingsPanel().getByRole('radio', { name: 'Top bar' }).closest('[data-tray-panel]')
    await waitFor(() => expect(panel).toContainElement(document.activeElement as HTMLElement))
    // The panel listens for a press outside it from the next task on.
    await waitFor(() => { close(); expect(screen.queryByTestId('decision-settings-panel')).toBeNull() })
    expect(openTitle()).toBe('Card 2')
    expect(pick()).toHaveAttribute('aria-checked', 'true')
    pressScrim()
    expect(openTitle()).toBeNull()
  })

  it.each([[true, 'left right'], [false, null]])('keeps a page\'s side drawers from a finger that moves a phone\'s cards (phone: %s)', async (narrow, owns) => {
    if (narrow) phone()
    await mount()
    const tray = document.querySelector('[data-align]')!, count = screen.getByTestId('decision-tray-count')
    expect(tray).not.toHaveAttribute('data-owns-swipe')
    // All its cards fit: a finger on the count has nothing to move.
    expect(count).not.toHaveAttribute('data-owns-swipe')
    Object.defineProperty(screen.getByTestId('decision-tray-row'), 'scrollWidth', { configurable: true, value: 900 })
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(count.getAttribute('data-owns-swipe')).toBe(owns)
    openCard('Card 2')
    expect(tray.getAttribute('data-owns-swipe')).toBe(owns)
  })

  it('writes its numbers in the digits of the language', async () => {
    await i18next.changeLanguage('bn')
    onTestFinished(async () => { cleanup(); await i18next.changeLanguage('en') })
    const slot = document.body.appendChild(document.createElement('span'))
    onTestFinished(() => slot.remove())
    const icon = (count: number) => <TrayBarIcon slot={slot} shown count={count} reduced coming={false} onOpen={() => {}} />
    const { rerender } = render(icon(12))
    expect(screen.getByTestId('decision-bar-count')).toHaveTextContent('১২')
    expect(screen.getByTestId('decision-bar-icon').getAttribute('aria-label')).toContain('১২')
    rerender(icon(120))
    expect(screen.getByTestId('decision-bar-count')).toHaveTextContent('৯৯+')
  })

  // A sideways finger is the row's on the open card and the one a swipe goes to, and the browser's nowhere it need not be.
  it('leaves a phone\'s sideways finger to the row on the cards beside the open one, and on none at rest', async () => {
    phone()
    await mount({ cards: [1, 2, 3, 4, 5].map(card), settings: { newCards: 'last' } })
    const free = () => screen.getAllByRole('article').filter(a => a.classList.contains('touch-pan-y')).map(a => a.getAttribute('aria-label'))
    expect(free()).toEqual([])
    openCard('Card 3')
    expect(free()).toEqual(['Card 2', 'Card 4'])
  })

  it('fades in what takes the tray\u2019s place with reduced motion', async () => {
    const animate = vi.fn()
    Object.defineProperty(HTMLElement.prototype, 'animate', { configurable: true, value: animate })
    onTestFinished(() => { delete (HTMLElement.prototype as { animate?: unknown }).animate })
    await mount()
    animate.mockClear()
    minimize()
    expect(animate).toHaveBeenCalledWith([{ opacity: 0 }, { opacity: 1 }], 150)
  })

  it.each([['whose top bar has no place for it', undefined], ['where that is its setting', 'focus']] as const)('minimizes to the corner, clear of the input box, on a page %s', async (_, slot) => {
    await mount({ settings: { minimizeTo: slot ? 'corner' : 'focus' }, slot })
    minimize()
    expect(screen.getByTestId('decision-tray-pill').closest('[data-align]')).toHaveAttribute('data-align', '1')
    expect(screen.getByTestId('decision-tray').style.display).toBe('')
  })

  it.each([[true, 0], [false, 1]] as const)('on a phone a new card opens the minimized tray only when asked to (%s)', async (expandOnNew, icons) => {
    phone()
    localStorage.setItem(MIN_KEY, '1')
    const qc = await mount({ settings: { expandOnNew }, slot: 'phone', open: false })
    // The cards already waiting when the page loads are not news.
    expect(screen.getByTestId('decision-bar-icon')).toBeInTheDocument()
    act(() => applyDecisionCardsFrame(qc, body([card(1), card(2), card(3), card(4)], 2)))
    // The new card is in the list either way: in the row it opened, or in the icon's count.
    if (expandOnNew) await waitFor(() => expect(screen.queryAllByTestId('decision-card')).toHaveLength(4))
    else await waitFor(() => expect(screen.getByTestId('decision-bar-icon')).toHaveAccessibleName('Decisions waiting for you: 4'))
    await waitFor(() => expect(screen.queryAllByTestId('decision-bar-icon')).toHaveLength(icons))
    expect(screen.queryAllByTestId('decision-card')).toHaveLength(expandOnNew ? 4 : 0)
  })

  it('goes to the card beside with an arrow key, says which one, stops at the end and sends nothing', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'], shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    await mount({ settings: { newCards: 'last' } })
    openCard('Card 2')
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    expect(openTitle()).toBe('Card 3')
    expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Card 3 of 3')
    // Past the gap between two presses, so the second one is taken and finds no card there.
    await act(async () => { vi.advanceTimersByTime(1000) })
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    await act(async () => { vi.advanceTimersByTime(1000) })
    expect(openTitle()).toBe('Card 3')
    expect(post).not.toHaveBeenCalled()
  })

  it('under the page, keeps an answer picked and not sent from card to card, until no card is open', async () => {
    phone(600)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'], shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    await mount({ settings: { newCards: 'last' } })
    const pick = () => within(screen.getByTestId('decision-card-open')).getByRole('radio', { name: /Use B/ })
    openCard('Card 1')
    fireEvent.click(pick())
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    expect(openTitle()).toBe('Card 2')
    expect(pick()).toHaveAttribute('aria-checked', 'false')
    await act(async () => { vi.advanceTimersByTime(1000) })
    fireEvent.keyDown(document.body, { key: 'ArrowLeft' })
    expect(openTitle()).toBe('Card 1')
    expect(pick()).toHaveAttribute('aria-checked', 'true')
    fireEvent.keyDown(document.body, { key: 'Escape' })
    openCard('Card 1')
    expect(pick()).toHaveAttribute('aria-checked', 'false')
    expect(post).not.toHaveBeenCalled()
  })

  it('draws a card anew once the tray let its pick go, also one whose open face stayed mounted', async () => {
    const picks = new Map<string, string>(), none = () => {}
    const props: TrayCardProps = {
      card: card(1), botName: 'Ada', smallW: 96, stage: 'rest', showLarge: true, raised: false, openW: 300, room: 400, roomAll: 400, titleId: 't', done: null,
      picks, reduced: true, parts: none, onOpen: none, onAnswer: none, onAsk: none,
    }
    const qc = new QueryClient()
    const view = (p: Partial<TrayCardProps>) => <QueryClientProvider client={qc}><TrayCard {...props} {...p} /></QueryClientProvider>
    const { rerender } = render(view({ stage: 'open', raised: true }))
    const chosen = () => document.querySelector('[role=radio][aria-checked=true]')?.textContent ?? null
    fireEvent.click(screen.getByRole('radio', { name: /Use B/ }))
    // Another card is open: the pick stays.
    rerender(view({}))
    expect(chosen()).toContain('Use B')
    picks.clear()
    rerender(view({ rowAtRest: true }))
    expect(chosen()).toBeNull()
  })

  /** A push that adds a fourth card: the gateway lists it last. */
  const come = async (qc: QueryClient) => {
    act(() => applyDecisionCardsFrame(qc, body([card(1), card(2), card(3), card(4)], 2)))
    // With the clock held, the list is handed on by its own timer of 0 ms.
    if (vi.isFakeTimers()) await act(async () => { vi.advanceTimersByTime(5) })
    await vi.waitFor(() => expect(titles()).toHaveLength(4))
  }
  const row = () => screen.getByTestId('decision-tray-row')

  it('puts a new card first with the row at its start, and brings the row back there', async () => {
    const qc = await mount({ settings: { newCards: 'first' } })
    const strip = row(), content = strip.firstElementChild as HTMLElement
    let left = 0
    Object.defineProperty(strip, 'scrollLeft', { configurable: true, get: () => left, set: (v: number) => { left = v } })
    // What the browser's snap does as the new card is laid out before the one it holds on to.
    const insert = content.insertBefore.bind(content)
    vi.spyOn(content, 'insertBefore').mockImplementation((a, b) => { left = 115; return insert(a, b) })
    onTestFinished(() => { vi.restoreAllMocks() })
    await come(qc)
    expect(titles()[0]).toBe('Card 4')
    expect(left).toBe(0)
  })

  it('holds the row\'s order under a hand, and lets the new card in once the hand is off', async () => {
    const qc = await mount({ settings: { newCards: 'first' } })
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    // jsdom's pointer events carry no id of their own.
    const press = (on: EventTarget, type: string) => act(() => { on.dispatchEvent(Object.assign(new MouseEvent(type, { bubbles: true }), { pointerId: 7, isPrimary: true, pointerType: 'touch' })) })
    press(row(), 'pointerdown')
    await come(qc)
    await act(async () => { vi.advanceTimersByTime(1000) })
    expect(titles()).toEqual(['Card 3', 'Card 2', 'Card 1', 'Card 4'])
    press(window, 'pointerup')
    await act(async () => { vi.advanceTimersByTime(200) })
    expect(titles()).toEqual(['Card 4', 'Card 3', 'Card 2', 'Card 1'])
  })

  it('holds the row\'s order under a finger that lies still after it scrolled the row', async () => {
    const qc = await mount({ settings: { newCards: 'first' } })
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const strip = row()
    const send = (on: EventTarget, type: string) => act(() => { on.dispatchEvent(Object.assign(new MouseEvent(type, { bubbles: true }), { pointerId: 7, isPrimary: true, pointerType: 'touch' })) })
    send(strip, 'pointerdown')
    // The browser takes the finger over to scroll the row: its pointer events end here, its touch does not.
    send(strip, 'pointercancel')
    await act(async () => { vi.advanceTimersByTime(1000) })
    await come(qc)
    expect(titles().at(-1)).toBe('Card 4')
    act(() => { strip.dispatchEvent(new Event('touchend', { bubbles: true })) })
    await act(async () => { vi.advanceTimersByTime(200) })
    expect(titles()[0]).toBe('Card 4')
  })

  it.each<[string, () => void]>([
    ['the window loses focus', () => { window.dispatchEvent(new Event('blur')) }],
    ['the page is hidden', () => {
      vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
      document.dispatchEvent(new Event('visibilitychange'))
    }],
    ['the page is left', () => { window.dispatchEvent(new Event('pagehide')) }],
    ['a new first finger comes down elsewhere', () => {
      document.body.dispatchEvent(Object.assign(new MouseEvent('pointerdown', { bubbles: true }), { pointerId: 8, isPrimary: true, pointerType: 'touch' }))
    }],
  ])('lets the new card in after a scroll whose finger was never told to be off, once %s', async (_, happens) => {
    phone(600)
    const qc = await mount({ settings: { newCards: 'first' } })
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers(); vi.restoreAllMocks() })
    const strip = row()
    for (const type of ['pointerdown', 'pointercancel']) {
      act(() => { strip.dispatchEvent(Object.assign(new MouseEvent(type, { bubbles: true }), { pointerId: 7, isPrimary: true, pointerType: 'touch' })) })
    }
    // Focus that moves inside the page is not the window's: the hand is still on.
    act(() => { strip.dispatchEvent(new Event('blur')) })
    await come(qc)
    await act(async () => { vi.advanceTimersByTime(1000) })
    expect(titles().at(-1)).toBe('Card 4')
    act(happens)
    await act(async () => { vi.advanceTimersByTime(200) })
    expect(titles()[0]).toBe('Card 4')
  })

  it.each([['a right click', { button: 2 }], ['a Mac\'s Ctrl click', { button: 0, ctrlKey: true }]])('does not take %s, whose release the browser\'s menu may keep, for a hand on the row', async (_, how) => {
    const qc = await mount({ settings: { newCards: 'first' } })
    act(() => { row().dispatchEvent(Object.assign(new MouseEvent('pointerdown', { bubbles: true, ...how }), { pointerId: 1, isPrimary: true, pointerType: 'mouse' })) })
    await come(qc)
    expect(titles()[0]).toBe('Card 4')
  })

  it('puts cards still on their way in their places before a card opens', async () => {
    await mount()
    const stop = vi.spyOn(RowShift.prototype, 'stop'), go = vi.spyOn(RowMotion.prototype, 'go')
    onTestFinished(() => { vi.restoreAllMocks() })
    openCard('Card 2')
    expect(go).toHaveBeenCalled()
    expect(stop.mock.invocationCallOrder[0]).toBeLessThan(go.mock.invocationCallOrder[0])
  })

  it('holds the row\'s order while it scrolls', async () => {
    const qc = await mount({ settings: { newCards: 'first' } })
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    fireEvent.scroll(row())
    await come(qc)
    expect(titles().at(-1)).toBe('Card 4')
    await act(async () => { vi.advanceTimersByTime(200) })
    expect(titles()[0]).toBe('Card 4')
  })

  it('lets a card that came under an open one in only after the close has run', async () => {
    const qc = await mount({ settings: { newCards: 'first' } })
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    openCard('Card 3')
    await come(qc)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(titles().at(-1)).toBe('Card 4')
    await act(async () => { vi.advanceTimersByTime(1000) })
    expect(titles()[0]).toBe('Card 4')
  })

  describe('over a computer\'s page', () => {
    const out = () => screen.queryAllByTestId('decision-card').length > 0
    const count = () => screen.queryByTestId('decision-bar-icon')?.getAttribute('aria-label') ?? null
    const box = () => screen.getByRole('textbox', { name: 'Message' })
    /** The gateway's list is now these cards, and the tray has read it. */
    const list = async (qc: QueryClient, seq: number, ...ns: number[]) => {
      act(() => applyDecisionCardsFrame(qc, body(ns.map(card), seq)))
      await act(async () => { await vi.advanceTimersByTimeAsync(20) })
    }
    const wait = (ms = WAIT_POLL_MS * 4) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    /** As a hand does: the press, then the cursor in it. */
    const press = (el: Element) => { fireEvent.pointerDown(el); act(() => { if (el instanceof HTMLElement && el.matches('textarea, button')) el.focus(); else (document.activeElement as HTMLElement | null)?.blur() }) }
    const start = async (o: Parameters<typeof mount>[0] = {}) => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      onTestFinished(() => { vi.useRealTimers() })
      return mount({ slot: 'focus', open: false, page: <><Chat /><p>The page</p></>, ...o })
    }

    it('starts put away, with only the icon and its count, whatever was kept and however long the cards wait', async () => {
      localStorage.setItem(MIN_KEY, '0')
      await start({ settings: { expandOnNew: true, position: 'left' } as Partial<TraySettings> })
      await wait()
      expect(count()).toBe('Decisions waiting for you: 3')
      expect(out()).toBe(false)
      expect(screen.getByTestId('decision-tray').style.display).toBe('none')
    })

    it('comes up by itself with a new card, over the page and with the focus left where it was', async () => {
      const qc = await start()
      // The page put the cursor there: nobody pressed or typed.
      act(() => box().focus())
      await list(qc, 2, 1, 2, 3, 4)
      expect(titles()).toHaveLength(4)
      expect(box()).toHaveFocus()
      expect(screen.getByTestId('decision-tray-area')).toHaveClass('fixed', 'bottom-0')
      expect(screen.getByTestId('decision-tray').querySelector('[data-align]')).toHaveAttribute('data-align', '0.5')
    })

    it('comes up with the first card of all', async () => {
      const qc = await start({ cards: [] })
      await wait()
      await list(qc, 2, 1)
      expect(titles()).toEqual(['Card 1'])
    })

    it.each<[string, () => void, () => void]>([
      ['the box was pressed', () => press(box()), () => press(screen.getByText('The page'))],
      ['the box was typed in', () => { act(() => box().focus()); fireEvent.input(box(), { target: { value: 'H' } }) }, () => act(() => box().blur())],
      ['its draft waits', () => box().parentElement!.setAttribute('data-composer-draft', ''), () => box().parentElement!.removeAttribute('data-composer-draft')],
    ])('only counts a new card while %s, and comes up for it once after', async (_, use, leave) => {
      const qc = await start()
      use()
      await list(qc, 2, 1, 2, 3, 4)
      await wait()
      expect(out()).toBe(false)
      expect(count()).toBe('Decisions waiting for you: 4')
      leave()
      await wait()
      expect(titles()).toHaveLength(4)
      minimize()
      await wait()
      expect(out()).toBe(false)
    })

    it('does not come up for a card that left while the box was in use', async () => {
      const qc = await start()
      press(box())
      await list(qc, 2, 1, 2, 3, 4)
      await list(qc, 3, 1, 2, 3)
      press(screen.getByText('The page'))
      await wait()
      expect(out()).toBe(false)
    })

    it('does not come up for a card the owner has had the tray open for since', async () => {
      const qc = await start()
      box().parentElement!.setAttribute('data-composer-draft', '')
      await list(qc, 2, 1, 2, 3, 4)
      // Both before the page is drawn again, as within the icon's flight.
      act(() => { toggle()!.click() })
      press(screen.getByText('The page'))
      box().parentElement!.removeAttribute('data-composer-draft')
      await wait()
      expect(out()).toBe(false)
    })

    it('does not come up on a window made narrow for a card it kept', async () => {
      localStorage.setItem(MIN_KEY, '1')
      const heard = new Set<() => void>()
      let width = 1280
      vi.stubGlobal('matchMedia', (q: string) => ({
        get matches() { return width <= Number(/max-width: (\d+)px/.exec(q)?.[1] ?? -1) }, media: q,
        addEventListener: (_: string, f: () => void) => heard.add(f), removeEventListener: (_: string, f: () => void) => heard.delete(f),
      }))
      const qc = await start()
      press(box())
      await list(qc, 2, 1, 2, 3, 4)
      width = 390
      act(() => { for (const f of [...heard]) f() })
      await wait()
      expect(screen.getByTestId('decision-tray-area')).not.toHaveClass('fixed')
      expect(out()).toBe(false)
      expect(localStorage.getItem(MIN_KEY)).toBe('1')
    })

    it('is put away by a press in a frame on the page, not by a frame that takes the focus itself', async () => {
      await start({ open: true, page: <iframe title="Preview" /> })
      const frame = screen.getByTitle('Preview')
      const under = vi.spyOn(frame, 'matches').mockImplementation(() => false)
      act(() => { frame.focus(); window.dispatchEvent(new Event('blur')) })
      expect(out()).toBe(true)
      under.mockImplementation(q => q === ':hover')
      act(() => { window.dispatchEvent(new Event('blur')) })
      expect(out()).toBe(false)
    })

    it('stays for a press in a dialog that stands over it', async () => {
      await start({ open: true, page: <div role="dialog" aria-modal="true"><button type="button">Stay</button></div> })
      press(screen.getByText('Stay'))
      expect(out()).toBe(true)
    })

    it('does not come up again for a card it came up for, and does for the next', async () => {
      const qc = await start()
      await list(qc, 2, 1, 2, 3, 4)
      minimize()
      await list(qc, 3, 1, 2, 3, 4)
      await wait()
      expect(out()).toBe(false)
      await list(qc, 4, 1, 2, 3, 4, 5)
      expect(titles()).toHaveLength(5)
    })

    it.each<[string, () => void]>([
      ['Minimize', minimize],
      ['Escape', () => { fireEvent.keyDown(document.body, { key: 'Escape' }) }],
      ['a press outside it', () => press(screen.getByText('The page'))],
      ['typing in the chat it may cover', () => { act(() => box().focus()); fireEvent.input(box(), { target: { value: 'H' } }) }],
    ])('opens from its icon at any time and is put away by %s', async (_, away) => {
      await start()
      press(box())
      fireEvent.click(toggle()!)
      expect(titles()).toHaveLength(3)
      press(screen.getByTestId('decision-tray-count'))
      press(settingsPanel().getByText('Minimize to'))
      fireEvent.keyDown(screen.getByTestId('decision-settings-panel'), { key: 'Escape' })
      expect(out()).toBe(true)
      away()
      await wait()
      expect(out()).toBe(false)
      expect(count()).toBe('Decisions waiting for you: 3')
    })

    it('a press outside an open card puts the tray away and keeps the answer picked and not sent', async () => {
      await start({ open: true })
      const picked = () => within(screen.getByTestId('decision-card-open')).getByRole('radio', { name: /Use B/ })
      openCard('Card 1')
      fireEvent.click(picked())
      press(screen.getByTestId('decision-tray-scrim'))
      await wait()
      expect(out()).toBe(false)
      fireEvent.click(toggle()!)
      openCard('Card 1')
      expect(picked()).toHaveAttribute('aria-checked', 'true')
      expect(post).not.toHaveBeenCalled()
    })

    it('Escape closes the open card first, then puts the tray away', async () => {
      await start({ open: true })
      openCard('Card 1')
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(openTitle()).toBeNull()
      expect(out()).toBe(true)
      await wait()
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(out()).toBe(false)
    })

    it('goes with the last answer, and is put away for the card after it', async () => {
      const qc = await start({ cards: [card(1)], open: true })
      openCard('Card 1')
      const open = within(screen.getByTestId('decision-card-open'))
      fireEvent.click(open.getByRole('radio', { name: /Use B/ }))
      fireEvent.click(open.getByRole('button', { name: 'Send' }))
      await wait()
      await list(qc, 2)
      await wait(3000)
      expect(screen.queryByTestId('decision-tray')).toBeNull()
      press(box())
      await list(qc, 3, 2)
      await wait()
      expect(count()).toBe('Decisions waiting for you: 1')
      expect(out()).toBe(false)
    })
  })
})
