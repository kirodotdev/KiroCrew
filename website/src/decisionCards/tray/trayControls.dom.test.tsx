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
  apiTransport: { get: (url: string) => get(url), getWithSignal: (url: string) => get(url), post: (url: string, body?: object) => post(url, body), postWithSignal: (url: string, body: object) => post(url, body), j: (r: Response) => r.json() },
}))
// No test here is about the Bots' faces, so their roster stays unread (`BotFace.test.tsx` has those).
vi.mock('../../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../api/client')>()
  return { ...real, api: { ...real.api, members: () => new Promise(() => {}) } }
})
vi.mock('../../hooks/usePreviewFlag',() => ({ usePreviewFlag: () => true }))
vi.mock('../../hooks/usePreviewFlagServerSync', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/usePreviewFlagServerSync')>()),
  whenPreviewFlagSaved: () => Promise.resolve(),
}))
const motion = { reduced: true }
vi.mock('../../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))

// It draws on a canvas, which jsdom has none of.
vi.mock('./flightLayer', () => ({ launchFlight: () => ({ cancel: () => {} }) }))

import DecisionTray from './DecisionTray'
import { DecisionBarSlot } from './barSlot'
import { TrayBarIcon } from './TrayBarIcon'
import { TRAY_SETTINGS_KEY, readTraySettings, setTraySettings, type TraySettings } from './traySettings'
import { PAGE_STILL_MS, TRAY_OPENED_KEY, comingOf, noteOpened, notOpenedYet } from './arrival'
import { applyDecisionCardsFrame, type DecisionCard } from '../../api/decisionCards'
import { i18next } from '../../i18n/all'
import { store } from '../../store'
import { RowMotion } from './rowMotion'
import { RowShift } from './rowShift'
import { PAGE_DIM_SLOT_ID } from './pageDimSlot'
import { TrayStand } from './trayStand'
import { PILL_H, WAIT_POLL_MS } from './constants'
import { TOPBAR_BOX_H } from '../../utils/topbarBox'
import { rowStands } from '../../test/decisionSend'

const card = (n: number): DecisionCard => ({
  card_id: String(n).repeat(32), open_id: `open-${n}`, slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'choose',
  title: `Card ${n}`, subtitle: 'Why.', answers: [{ id: 'a', label: 'Use A', send: 'A' }, { id: 'b', label: 'Use B', send: 'B' }, { id: 'c', label: 'Use C', send: 'C' }],
})
const FACES = ['ada', 'ben', 'cy'].map(n => ({ seed: n, name: n }))
const body = (cards: DecisionCard[], seq: number) => ({ epoch: 1, seq, cards })

/** A window *width* wide, to every rule that asks for a widest. */
function phone(width = 390) {
  vi.stubGlobal('matchMedia', (q: string) => ({ matches: width <= Number(/max-width: (\d+)px/.exec(q)?.[1] ?? -1), media: q, addEventListener: () => {}, removeEventListener: () => {} }))
}

/** A tablet: a computer's tray, its open cards side by side as a phone's. */
const tablet = () => phone(800)

const toggle = () => document.querySelector<HTMLElement>('[data-testid=decision-bar-icon]')

/**
 * A page with the tray, its row *open*: it starts put away, so its icon is pressed. On a phone and a tablet that
 * opens the first card, so a tablet's row of small cards ('row') comes as it does there, with a card that is new.
 */
async function mount({ cards = [card(1), card(2), card(3)], settings = {}, slot, open = true, page }: { cards?: DecisionCard[]; settings?: Partial<TraySettings>; slot?: 'focus' | 'phone'; open?: boolean | 'row'; page?: ReactNode } = {}) {
  localStorage.setItem(TRAY_SETTINGS_KEY, JSON.stringify(settings))
  get.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(open === 'row' ? body(cards.slice(0, -1), 0) : body(cards, 1)))))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={store}><QueryClientProvider client={qc}><MemoryRouter>
      <div id={PAGE_DIM_SLOT_ID} data-testid="page-dim-slot" />
      <header>{slot && <DecisionBarSlot place={slot} />}</header>
      <main>{page}</main>
      <DecisionTray />
    </MemoryRouter></QueryClientProvider></Provider>,
  )
  if (cards.length > (open === 'row' ? 1 : 0)) await waitFor(() => expect(screen.getByTestId('decision-tray')).toBeInTheDocument())
  else await waitFor(() => expect(qc.isFetching()).toBe(0))
  if (open === 'row') {
    act(() => applyDecisionCardsFrame(qc, body(cards, 1)))
    if (vi.isFakeTimers()) await act(async () => { vi.advanceTimersByTime(5) })
    await vi.waitFor(() => expect(screen.getAllByRole('article')).toHaveLength(cards.length))
    return qc
  }
  const put = toggle()
  if (open && put) fireEvent.click(put)
  return qc
}

/** A chat's input box as `ChatInput` marks it. */
const Chat = ({ draft = false }: { draft?: boolean }) => <div className="input-area" data-composer-draft={draft ? '' : undefined}><textarea data-composer-input="" aria-label="Message" /></div>

/** A dialog of the page's own, over it. */
const showDialog = () => { const d = document.createElement('div'); d.setAttribute('role', 'dialog'); d.id = 'over'; document.body.append(d) }
const hideDialog = () => document.getElementById('over')?.remove()

const titles = () => screen.getAllByRole('article').map(a => a.getAttribute('aria-label'))
const openTitle = () => document.querySelector('[data-testid=decision-card][data-stage=open]')?.getAttribute('aria-label') ?? null
/** A phone's first card stands open already. */
const openCard = (title: string) => { if (openTitle() !== title) fireEvent.click(screen.getByRole('button', { name: title })) }
const minimize = () => fireEvent.click(screen.getByRole('button', { name: 'Minimize decisions' }))
const settingsPanel = () => {
  fireEvent.click(screen.getByRole('button', { name: 'Decision settings' }))
  return within(screen.getByTestId('decision-settings-panel'))
}

describe('the tray\'s controls', () => {
  beforeEach(() => { get.mockReset(); post.mockReset(); post.mockImplementation(() => Promise.resolve(new Response('{}'))) })
  afterEach(() => { hideDialog(); delete (document as { hidden?: boolean }).hidden; vi.unstubAllGlobals(); localStorage.removeItem(TRAY_SETTINGS_KEY); localStorage.removeItem(TRAY_OPENED_KEY); localStorage.removeItem('mc-keyboard-size'); motion.reduced = true })

  it('keeps room for as many cards when it is measured while it unfolds, drawn smaller than it is', async () => {
    let scale = 1
    const isBox = (e: Element) => e.querySelector(':scope > [data-testid=decision-tray-row]') !== null
    const wide = (e: Element) => e.getAttribute('data-testid') === 'decision-tray-area' ? 1000 : e.hasAttribute('data-tray-box') ? 906 : isBox(e) ? 730 : 0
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

  it('lays the open faces out ahead of a press at the width they open at, so the press does not do it again', async () => {
    tablet()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(300)
    onTestFinished(() => { vi.useRealTimers(); vi.restoreAllMocks() })
    await mount({ open: 'row' })
    await act(async () => { vi.advanceTimersByTime(4000) })
    const widths = () => [...document.querySelectorAll<HTMLElement>('[data-open-face]')].map(e => parseFloat(e.style.width))
    const ahead = widths()
    expect(ahead).toHaveLength(3)
    openCard('Card 1')
    expect(openTitle()).toBe('Card 1')
    expect(ahead).toEqual(widths())
  })

  it('draws the drawings two places from an open card while it stands, so none changes its card after a switch to it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    await mount({ cards: [1, 2, 3, 4, 5, 6].map(n => ({ ...card(n), drawn: true })) })
    const faces = () => [...document.querySelectorAll('[data-open-face]')].map(e => e.closest('article')?.getAttribute('aria-label'))
    openCard('Card 5')
    await act(async () => { vi.advanceTimersByTime(300) })
    // The row may still be moving.
    expect(faces()).not.toContain('Card 3')
    await act(async () => { vi.advanceTimersByTime(1500) })
    expect(faces()).toEqual(['Card 6', 'Card 5', 'Card 4', 'Card 3'])
    expect(openTitle()).toBe('Card 5')
  })

  it('shows the newest card first, or last when its settings say so', async () => {
    await mount()
    expect(titles()).toEqual(['Card 3', 'Card 2', 'Card 1'])
    fireEvent.click(settingsPanel().getByRole('radio', { name: 'Last' }))
    expect(titles()).toEqual(['Card 1', 'Card 2', 'Card 3'])
  })

  it('asks only which end a new card takes, and keeps the one picked', async () => {
    await mount({ slot: 'focus' })
    const panel = settingsPanel()
    expect(panel.getAllByRole('radio').map(r => r.getAttribute('aria-label'))).toEqual(['First', 'Last'])
    fireEvent.click(panel.getByRole('radio', { name: 'Last' }))
    expect(readTraySettings()).toEqual({ newCards: 'last' })
  })

  it('goes to a phone\'s top bar also on a phone that shows the page smaller', async () => {
    phone(668)
    await mount({ slot: 'phone' })
    // Its cards are laid out as a phone's.
    expect(document.querySelector('[data-tray-box]')).toHaveAttribute('data-phone-row')
    minimize()
    expect(document.querySelector('header')).toContainElement(screen.getByTestId('decision-bar-icon'))
  })

  it.each([['focus', false], ['phone', true]] as const)('minimizes to an icon in the top bar (%s) that says how many wait, and opens the row again', async (slot, narrow) => {
    if (narrow) phone()
    const qc = await mount({ slot, page: <Chat draft /> })
    await waitFor(() => expect(screen.queryByTestId('decision-bar-group')).toBeNull())
    if (narrow) fireEvent.keyDown(document.body, { key: 'Escape' })
    else minimize()
    const icon = screen.getByRole('button', { name: 'Decisions waiting for you: 3' })
    expect(screen.getByTestId('decision-bar-line')).toBeInTheDocument()
    expect(screen.getByTestId('decision-tray').style.display).toBe('none')
    act(() => applyDecisionCardsFrame(qc, body([card(1), card(2), card(3), card(4)], 2)))
    await waitFor(() => expect(icon).toHaveAccessibleName('Decisions waiting for you: 4'))
    fireEvent.click(icon)
    expect(titles()).toHaveLength(4)
    // A phone goes straight to its first card.
    expect(openTitle()).toBe(narrow ? titles()[0] : null)
    await waitFor(() => expect(screen.queryByTestId('decision-bar-group')).toBeNull())
  })

  it.each([[false, '0'], [true, '1']])('keeps the line beside the icon unseen until the tray is nearly there (reduced motion: %s)', (reduced, opacity) => {
    const slot = document.body.appendChild(document.createElement('span'))
    onTestFinished(() => slot.remove())
    render(<TrayBarIcon slot={slot} shown count={3} faces={FACES} countFg="" reduced={reduced} coming onOpen={() => {}} />)
    expect(screen.getByTestId('decision-bar-line').style.opacity).toBe(opacity)
  })

  it.each([[false, 1], [true, 0]])('grows the pill a little once, as the tray lands in it (reduced motion: %s)', (reduced, times) => {
    const slot = document.body.appendChild(document.createElement('span'))
    onTestFinished(() => slot.remove())
    const icon = (coming: boolean) => <TrayBarIcon slot={slot} shown count={3} faces={FACES} countFg="" reduced={reduced} coming={coming} onOpen={() => {}} />
    const { rerender } = render(icon(true)), grow = vi.fn()
    slot.querySelector<HTMLElement>('[data-bar-pill]')!.animate = grow
    rerender(icon(true))
    expect(grow).not.toHaveBeenCalled()
    rerender(icon(false))
    rerender(icon(false))
    expect(grow).toHaveBeenCalledTimes(times)
  })

  it('does not grow the pill again for an old nudge as the tray sets off for it', () => {
    const slot = document.body.appendChild(document.createElement('span'))
    onTestFinished(() => slot.remove())
    const icon = (coming: boolean) => <TrayBarIcon slot={slot} shown count={3} faces={FACES} countFg="" reduced={false} coming={coming} nudge={1} onOpen={() => {}} />
    const { rerender } = render(icon(false)), grow = vi.fn()
    slot.querySelector<HTMLElement>('[data-bar-pill]')!.animate = grow
    rerender(icon(true))
    expect(grow).not.toHaveBeenCalled()
    rerender(icon(false))
    expect(grow).toHaveBeenCalledOnce()
  })

  it.each([['focus', TOPBAR_BOX_H], ['phone', PILL_H], ['phone-page', PILL_H]])('is as tall as the search box beside it on a wide page, and keeps its size for a finger (%s)', (place, height) => {
    const slot = document.body.appendChild(document.createElement('span'))
    slot.dataset.place = place
    onTestFinished(() => slot.remove())
    render(<TrayBarIcon slot={slot} shown count={3} faces={FACES} countFg="" reduced coming={false} onOpen={() => {}} />)
    const pill = slot.querySelector<HTMLElement>('[data-bar-pill]')!
    expect([screen.getByTestId('decision-bar-icon').style.height, pill.style.height]).toEqual([`${height}px`, `${height}px`])
    // Its line is inside that height beside the box, and nothing in it is cut.
    expect(pill.querySelector('[class*="inset_0_0_0_1px"]') !== null).toBe(place === 'focus')
    expect(parseFloat(screen.getByTestId('decision-pill-count').style.height)).toBeLessThan(height - 4)
  })

  /** A bar whose icon takes 36px with 6px between things, and the icon in it. */
  function barWithIcon(place: 'focus' | 'phone', reduced: boolean) {
    const bar = document.body.appendChild(document.createElement('header')), slot = document.createElement('span')
    bar.style.columnGap = '6px'
    bar.append(slot)
    slot.dataset.place = place
    Object.defineProperty(slot, 'offsetWidth', { configurable: true, value: 36 })
    onTestFinished(() => bar.remove())
    const icon = (shown: boolean) => <TrayBarIcon slot={slot} shown={shown} count={3} faces={FACES} countFg="" reduced={reduced} coming={shown} onOpen={() => {}} />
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
    // With no bar left it hangs in the page's own place.
    next.unmount()
    expect(screen.getByTestId('decision-bar-icon').closest('[data-testid=decision-bar-slot]')).toHaveAttribute('data-place', 'page')
  })

  const pressScrim = (pointerType: 'mouse' | 'touch') => () => {
    const s = screen.getByTestId('decision-tray-scrim')
    fireEvent.pointerDown(s, { pointerType })
    fireEvent.click(s)
  }
  const escape = () => fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
  it.each([
    ['Escape on a computer', 'focus', escape, pressScrim('mouse')],
    ['the mouse on the dimmed page on a computer', 'focus', pressScrim('mouse'), pressScrim('mouse')],
    ['a finger on the dimmed page on a computer', 'focus', pressScrim('touch'), pressScrim('touch')],
  ] as const)('closes only its settings with %s; the next press beside the card closes it, and one more puts the tray away, its pick kept', async (_, slot, close, again) => {
    await mount({ slot })
    openCard('Card 2')
    const pick = () => within(screen.getByRole('article', { name: 'Card 2' })).getByRole('radio', { name: /Use B/ })
    fireEvent.click(pick())
    const panel = settingsPanel().getByRole('radio', { name: 'First' }).closest('[data-tray-panel]')
    await waitFor(() => expect(panel).toContainElement(document.activeElement as HTMLElement))
    // The panel listens for a press outside it from the next task on.
    await waitFor(() => { close(); expect(screen.queryByTestId('decision-settings-panel')).toBeNull() })
    expect(openTitle()).toBe('Card 2')
    expect(pick()).toHaveAttribute('aria-checked', 'true')
    again()
    expect(openTitle()).toBeNull()
    expect(screen.queryAllByRole('article').length).toBeGreaterThan(0)
    fireEvent.pointerDown(document.body)
    expect(screen.queryAllByRole('article')).toHaveLength(0)
    fireEvent.click(toggle()!)
    openCard('Card 2')
    expect(pick()).toHaveAttribute('aria-checked', 'true')
    expect(post).not.toHaveBeenCalled()
  })

  it('holds the row still for a close on a computer: no snap moves it before the close has read it', async () => {
    const snaps: string[] = [], go = RowMotion.prototype.go
    vi.spyOn(RowMotion.prototype, 'go').mockImplementation(function (this: RowMotion, ...a) { snaps.push(screen.getByTestId('decision-tray-row').style.scrollSnapType); return go.apply(this, a) })
    onTestFinished(() => { vi.restoreAllMocks() })
    await mount({ slot: 'focus' })
    openCard('Card 2')
    escape()
    expect(openTitle()).toBeNull()
    expect(snaps).toEqual(['none', 'none'])
  })

  it('takes a phone\'s tray away under an open card, and dims the cards beside it with no Send lit', async () => {
    phone()
    await mount({ slot: 'phone' })
    openCard('Card 2')
    const plate = document.querySelector<HTMLElement>('[data-tray-plate]')!
    expect(plate.style.visibility).toBe('hidden')
    const beside = screen.getByRole('article', { name: 'Card 1' }), veil = (e: HTMLElement) => within(e).getByTestId('decision-card-dim').style.opacity
    expect(beside).toHaveAttribute('data-card-beside')
    // The row alone says how far each is dimmed: nothing of it has a time of its own.
    expect(veil(beside)).toBe('var(--beside, 0)')
    expect(within(beside).getByTestId('decision-card-dim').className).not.toContain('transition')
    expect(screen.getByRole('article', { name: 'Card 2' })).not.toHaveAttribute('data-card-beside')
    // On the row's next frame: its clock still ran from the open before.
    const far = () => ['Card 1', 'Card 2'].map(name => screen.getByRole('article', { name }).style.getPropertyValue('--beside'))
    await waitFor(() => expect(far()).toEqual(['1.000', '']))
    // A press where its Send is drawn is the card's own: it goes to that card and sends nothing.
    expect(within(beside).getByTestId('decision-card-open').inert).toBe(true)
    openCard('Card 1')
    expect(openTitle()).toBe('Card 1')
    expect(post).not.toHaveBeenCalled()
  })

  it.each([[true, 'left right'], [false, null]])('keeps a page\'s side drawers from a finger that moves a tablet\'s cards, and from no other (tablet: %s)', async (narrow, owns) => {
    if (narrow) tablet()
    await mount({ open: narrow ? 'row' : true })
    // What `useDrawerSwipe` asks of the place a finger comes down on.
    const owner = (el: Element) => el.closest('[data-owns-swipe]')?.getAttribute('data-owns-swipe') ?? null
    const count = screen.getByTestId('decision-tray-count')
    expect(owner(screen.getByRole('article', { name: 'Card 2' }))).toBeNull()
    // All its cards fit: a finger on the count has nothing to move.
    expect(count).not.toHaveAttribute('data-owns-swipe')
    Object.defineProperty(screen.getByTestId('decision-tray-row'), 'scrollWidth', { configurable: true, value: 900 })
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(count.getAttribute('data-owns-swipe')).toBe(owns)
    await act(async () => { openCard('Card 2') })
    expect(owner(screen.getByRole('article', { name: 'Card 2' }))).toBe(owns)
    // The tray's bare edge moves no card: a finger there may pull the drawer.
    expect(owner(document.querySelector('[data-tray-face]')!)).toBeNull()
  })

  it('writes its numbers in the digits of the language', async () => {
    await i18next.changeLanguage('bn')
    onTestFinished(async () => { cleanup(); await i18next.changeLanguage('en') })
    const slot = document.body.appendChild(document.createElement('span'))
    onTestFinished(() => slot.remove())
    const icon = (count: number) => <TrayBarIcon slot={slot} shown count={count} faces={FACES} countFg="" reduced coming={false} onOpen={() => {}} />
    const { rerender } = render(icon(12))
    expect(screen.getByTestId('decision-pill-count')).toHaveTextContent('১২')
    expect(screen.getByTestId('decision-bar-icon').getAttribute('aria-label')).toContain('১২')
    rerender(icon(120))
    expect(screen.getByTestId('decision-pill-count')).toHaveTextContent('৯৯+')
  })

  it('writes the pill, the count beside the row and what is read out in the digits of the language', async () => {
    await i18next.changeLanguage('bn')
    onTestFinished(async () => { cleanup(); await i18next.changeLanguage('en') })
    await mount({ settings: { newCards: 'last' }, open: false })
    const pill = screen.getByTestId('decision-bar-icon')
    expect(pill).toHaveTextContent('৩')
    expect(pill.getAttribute('aria-label')).toContain('৩')
    fireEvent.click(pill)
    expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('৩')
    openCard('Card 1')
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    const said = screen.getByTestId('decision-tray-said')
    expect(said).toHaveTextContent(i18next.t('decisionCards.tray_card_of', { n: '২', total: '৩' }))
    const open = within(screen.getByTestId('decision-card-open'))
    fireEvent.click(open.getByRole('radio', { name: /Use B/ }))
    fireEvent.click(open.getByRole('button', { name: 'Use B' }))
    await waitFor(() => expect(said).toHaveTextContent(i18next.t('decisionCards.said_left', { name: 'ada', n: '২' })))
  })

  // A sideways finger is the row's on the open card and the one a swipe goes to, and the browser's nowhere it need not be.
  it('leaves a sideways finger to the row on the cards beside the open one, and on none at rest', async () => {
    tablet()
    await mount({ cards: [1, 2, 3, 4, 5].map(card), settings: { newCards: 'last' }, open: 'row' })
    const free = () => screen.getAllByRole('article').filter(a => a.classList.contains('touch-pan-y')).map(a => a.getAttribute('aria-label'))
    expect(free()).toEqual([])
    openCard('Card 3')
    // Two on each side: a phone on its side shows the second one too.
    expect(free()).toEqual(['Card 1', 'Card 2', 'Card 4', 'Card 5'])
  })

  /** The Bots page's phone bar, *width* px wide with the Bot's name chip in its middle, and what else the page puts there. Each face takes 20px of the pill, its count 36. */
  describe('the pill in a phone\'s Bots page', () => {
    function bar(width: number, { covered = false, pinned }: { covered?: boolean; pinned?: number } = {}) {
      const at = (e: Element) => (e.getAttribute('data-at') ?? '0,0,0,0').split(',').map(Number)
      vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
        const [l, t, w, h] = at(this)
        // A pill still in the bar widens its cell to the left, as the browser lays it out.
        const inBar = this.hasAttribute('data-cell') && !this.querySelector('[data-hung]') ? 50 : 0
        return new DOMRect(l - inBar, t, w + inBar, h)
      })
      vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) {
        return this.dataset.testid === 'decision-bar-icon' ? 36 + 20 * shownFaces() : 0
      })
      onTestFinished(() => { vi.restoreAllMocks() })
      const page = (slot: HTMLElement | null) => (
        <>
          <header className="topbar" data-at={`0,0,${width},44`}>
            <div data-bar-hangs="" data-at={`${width / 2 - 50},40,100,24`}>Ada</div>
            <div data-cell="" data-at={`${width / 2},0,${width / 2},44`}><DecisionBarSlot place="phone-page" covered={covered} /></div>
          </header>
          {pinned !== undefined && <div data-testid="pinned-prompt" data-at={`0,44,${width},${pinned - 44}`} />}
          <TrayBarIcon slot={slot} shown count={9} faces={FACES} countFg="" reduced coming={false} onOpen={() => {}} />
        </>
      )
      const view = render(page(null)), slot = screen.getByTestId('decision-bar-slot')
      view.rerender(page(slot))
      return slot
    }
    const shownFaces = () => [...document.querySelectorAll<HTMLElement>('[data-pill-faces] > * > *')].filter(f => f.style.display !== 'none').length

    it.each([360, 668, 844])('hangs under the Bot\'s name with all its faces at %ipx', width => {
      const slot = bar(width)
      expect(slot).toHaveAttribute('data-hung')
      expect(shownFaces()).toBe(3)
      // Its middle on the name's, 6px under it (64), both from the cell it is placed in, which starts there.
      expect(slot.style.left).toBe('-48px')
      expect(slot.style.top).toBe('70px')
    })

    it('hangs under a pinned prompt that has the place under the bar', () => {
      expect(bar(360, { pinned: 110 }).style.top).toBe('116px')
    })

    it('says when a sheet has the place it hangs in', () => {
      expect(bar(360, { covered: true })).toHaveAttribute('data-covered')
      cleanup()
      expect(bar(360)).not.toHaveAttribute('data-covered')
    })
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

  /** A page 1024 by 768 whose top bar has no place for the pill (a computer's layout on a touch screen). Each face takes 20px of the pill, its count 36. */
  describe('the pill on a page whose top bar has no place for it', () => {
    const at = (l: number, t: number, w: number, h: number) => ({ 'data-at': `${l},${t},${w},${h}` })
    beforeEach(() => {
      vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) { const [l, t, w, h] = (this.getAttribute('data-at') ?? (this.getAttribute('data-testid') === 'decision-tray-notices' ? '352,52,320,40' : '0,0,0,0')).split(',').map(Number); return new DOMRect(l, t, w, h) })
      vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.testid === 'decision-bar-icon' || this.dataset.place === 'page' ? 96 : 0 })
    })
    afterEach(() => { vi.restoreAllMocks() })
    const bar = <div className="topbar" {...at(0, 0, 1024, 42)} />
    const box = <div className="input-area" {...at(80, 700, 900, 60)}><textarea aria-label="Message" /></div>
    const name = <div data-bar-hangs="" {...at(450, 98, 136, 44)}>Ada</div>
    const row = <div data-transcript-top-overlay="" {...at(300, 42, 700, 44)}>A chat</div>
    const heading = <div data-testid="page-header" {...at(74, 50, 950, 60)}>Schedule</div>
    const slot = () => screen.getByTestId('decision-bar-icon').closest<HTMLElement>('[data-testid=decision-bar-slot]')!
    const place = () => ({ left: slot().style.left, top: slot().style.top })

    it.each<[string, ReactNode, { left: string; top: string }]>([
      ['the Bot\'s name', <>{bar}{name}{box}</>, { left: '470.0px', top: '148.0px' }],
      ['a chat\'s title', <>{bar}{row}{box}</>, { left: '602.0px', top: '92.0px' }],
      ['a page\'s title', <>{bar}{heading}</>, { left: '501.0px', top: '116.0px' }],
      ['the top bar beside a page\'s title with a field under it', <>{bar}{heading}<input aria-label="Filter" {...at(90, 112, 700, 34)} /></>, { left: '501.0px', top: '48.0px' }],
      ['a page\'s title with a field under it and a button beside it', <>{bar}{heading}<input aria-label="Filter" {...at(90, 112, 700, 34)} /><button type="button" {...at(480, 50, 200, 34)}>List</button></>, { left: '501.0px', top: '116.0px' }],
      ['the top bar, with no title',<>{bar}{box}</>, { left: '464.0px', top: '48.0px' }],
      ['the top bar, once the title has scrolled away', <>{bar}<div data-testid="page-header" {...at(74, -90, 950, 60)} /></>, { left: '501.0px', top: '48.0px' }],
      ['a pinned prompt under the title', <>{bar}{name}<div data-testid="pinned-prompt" {...at(300, 42, 700, 120)} />{box}</>, { left: '470.0px', top: '168.0px' }],
    ])('hangs under %s, in the middle, with all its faces', async (_, page, want) => {
      await mount({ page, open: false })
      expect(slot()).toHaveAttribute('data-place', 'page')
      expect(place()).toEqual({ left: want.left.replace('.0', ''), top: want.top.replace('.0', '') })
      fireEvent.click(toggle()!)
      expect(titles()).toHaveLength(3)
      minimize()
      expect(place()).toEqual({ left: want.left.replace('.0', ''), top: want.top.replace('.0', '') })
    })

    it('hangs at the window\'s top where the page has no bar and no title', async () => {
      await mount({ page: box, open: false })
      // jsdom reads no `env()`, so the place is read from what the pill keeps of it.
      expect(slot().dataset.hung).toBe('6.0')
    })

    it('goes under the title of a page that comes after it', async () => {
      await mount({ page: bar, open: false })
      expect(place().top).toBe('48px')
      const late = document.querySelector('main')!.appendChild(document.createElement('div'))
      onTestFinished(() => late.remove())
      late.setAttribute('data-at', '450,98,136,44')
      act(() => { late.setAttribute('data-bar-hangs', ''); late.appendChild(document.createElement('span')) })
      await waitFor(() => expect(place().top).toBe('148px'))
    })

    it('hangs under what the tray itself has to say', async () => {
      const qc = await mount({ page: <>{bar}{box}</>, open: false })
      get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
      await act(async () => { await qc.invalidateQueries({ queryKey: ['decision-cards'] }) })
      await waitFor(() => expect(place().top).toBe('98px'))
      // Over the page's top, not its input box.
      expect(screen.getByTestId('decision-tray-area').style.bottom).toBe('')
    })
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

  it.each([[true], [false]])('keeps an answer picked and not sent from card to card, and once its card is closed (phone: %s)', async narrow => {
    if (narrow) phone()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'], shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    await mount({ settings: { newCards: 'last' } })
    const pick = () => within(screen.getByRole('article', { name: openTitle()! })).getByRole('radio', { name: /Use B/ })
    await act(async () => { openCard('Card 1') })
    fireEvent.click(pick())
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    expect(openTitle()).toBe('Card 2')
    expect(pick()).toHaveAttribute('aria-checked', 'false')
    await act(async () => { vi.advanceTimersByTime(1000) })
    fireEvent.keyDown(document.body, { key: 'ArrowLeft' })
    expect(openTitle()).toBe('Card 1')
    expect(pick()).toHaveAttribute('aria-checked', 'true')
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await act(async () => { vi.advanceTimersByTime(1000) })
    if (narrow) fireEvent.click(toggle()!)
    await act(async () => { openCard('Card 1') })
    expect(pick()).toHaveAttribute('aria-checked', 'true')
    expect(post).not.toHaveBeenCalled()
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
    tablet()
    const qc = await mount({ settings: { newCards: 'first' }, open: 'row' })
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
    // A press elsewhere puts the tray away too: it comes back with the card in its place.
    if (toggle()) fireEvent.click(toggle()!)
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

  /** A key pressed where the focus is, with the click a browser makes of it on a button or a link. */
  const pressKey = (key: string) => {
    const at = document.activeElement!, native = at.matches(key === 'Enter' ? 'button, a[href]' : 'button')
    const goes = fireEvent.keyDown(at, { key })
    if (goes && native && key === 'Enter') fireEvent.click(at)
    if (fireEvent.keyUp(at, { key }) && goes && native && key === ' ') fireEvent.click(at)
  }

  describe.each(['phone', 'tablet', 'computer'] as const)('a key pressed after a card came up by itself (%s)', on => {
    it.each(['Enter', ' '].flatMap(key => ['page', 'icon'].flatMap(from => [true, false].map(reduced => ({ key, from, reduced })))))('answers and declines nothing: $key, the focus on the $from before, reduced motion $reduced', async ({ key, from, reduced }) => {
      motion.reduced = reduced
      if (on === 'phone') phone()
      if (on === 'tablet') tablet()
      vi.useFakeTimers({ shouldAdvanceTime: true })
      onTestFinished(() => { vi.useRealTimers() })
      const run = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
      const told = (n: number) => ({ ...card(n), answers: card(n).answers.map((a, i) => ({ ...a, recommended: i === 0 })) })
      const qc = await mount({ slot: on === 'phone' ? 'phone' : 'focus', open: false, cards: [told(1), told(2)], settings: { autoOpen: true } })
      await run(1000)
      if (from === 'icon') act(() => toggle()!.focus())
      act(() => applyDecisionCardsFrame(qc, body([1, 2, 3].map(told), 2)))
      // One step each: read, asked for by the poll, and landed.
      for (const ms of [20, 1000, 1000]) await run(ms)
      expect(screen.getAllByRole('article')).toHaveLength(3)
      const opened = openTitle(), at = (document.activeElement as HTMLElement).dataset.testid
      pressKey(key)
      await run(1000)
      expect(post).not.toHaveBeenCalled()
      expect(document.querySelector('[data-testid=decision-card-decline][data-asked]')).toBeNull()
      expect(opened).toBe(on === 'phone' ? 'Card 3' : null)
      expect(at).toBe(on === 'phone' ? 'decision-card-title' : from === 'icon' ? 'decision-tray-minimize' : undefined)
    })
  })

  describe.each(['computer', 'tablet'] as const)('over the page (%s)', on => {
    const slot = 'focus'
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
      if (on === 'tablet') tablet()
      vi.useFakeTimers({ shouldAdvanceTime: true })
      onTestFinished(() => { vi.useRealTimers() })
      return mount({ slot, open: false, page: <><Chat /><p>The page</p></>, ...o })
    }

    it('starts put away, with only the icon and its count, however long the cards wait', async () => {
      await start()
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
      expect(screen.getByTestId('decision-tray-area')).toHaveClass('fixed', 'z-[64]')
      expect(screen.getByTestId('decision-tray-area').style.top).toBe('')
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
      ['a dialog is open', showDialog, hideDialog],
      ['a native dialog is open', () => { const d = document.createElement('dialog'); d.open = true; d.id = 'over'; document.body.append(d) }, hideDialog],
      ['another tab is in front', () => { Object.defineProperty(document, 'hidden', { configurable: true, value: true }) }, () => { delete (document as { hidden?: boolean }).hidden }],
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

    it('comes up beside a message that carries a dialog\'s marks', async () => {
      const qc = await start({ page: <><Chat /><div data-guide-untrusted=""><p data-picture-viewer="" role="dialog">Hi</p></div></> })
      await list(qc, 2, 1, 2, 3, 4)
      expect(titles()).toHaveLength(4)
    })

    it('tells the other tabs of the cards of its first list once the owner opens the tray', async () => {
      motion.reduced = false
      await start()
      const unseen = () => notOpenedYet([1, 2, 3].map(n => comingOf(card(n)))).size
      expect(unseen()).toBe(3)
      // Still on its way out of the icon.
      fireEvent.click(toggle()!)
      expect(unseen()).toBe(0)
    })

    it('tells the other tabs of a card that came to the open tray behind another tab, with the next one', async () => {
      const qc = await start({ open: true })
      Object.defineProperty(document, 'hidden', { configurable: true, value: true })
      await list(qc, 2, 1, 2, 3, 4)
      const unseen = () => notOpenedYet([comingOf(card(4))]).size
      expect(unseen()).toBe(1)
      delete (document as { hidden?: boolean }).hidden
      await list(qc, 3, 1, 2, 3, 4, 5)
      expect(unseen()).toBe(0)
    })

    it('only counts and says a new card with its setting off, and comes up for the next once that is on', async () => {
      const qc = await start({ settings: { autoOpen: false } })
      await list(qc, 2, 1, 2, 3, 4)
      await wait()
      expect([out(), count()]).toEqual([false, 'Decisions waiting for you: 4'])
      expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Decisions waiting for you: 4')
      act(() => setTraySettings({ autoOpen: true }))
      await wait()
      expect(out()).toBe(false)
      await list(qc, 3, 1, 2, 3, 4, 5)
      expect(titles()).toHaveLength(5)
    })

    it('does not come up again for the same cards after a reload, or after the gateway came back', async () => {
      const qc = await start()
      await list(qc, 2, 1, 2, 3, 4)
      minimize()
      act(() => applyDecisionCardsFrame(qc, { ...body([1, 2, 3, 4].map(card), 1), epoch: 2 }))
      await wait()
      expect(out()).toBe(false)
      cleanup()
      await mount({ slot, open: false, cards: [1, 2, 3, 4].map(card), page: <Chat /> })
      await wait()
      expect([out(), count()]).toEqual([false, 'Decisions waiting for you: 4'])
    })

    it('does not come up for a card another tab opened for while this one waited, and tells the others of its own', async () => {
      const qc = await start()
      press(box())
      await list(qc, 2, 1, 2, 3, 4)
      noteOpened([comingOf(card(4))])
      press(screen.getByText('The page'))
      await wait()
      expect(out()).toBe(false)
      await list(qc, 3, 1, 2, 3, 4, 5)
      expect(titles()).toHaveLength(5)
      expect([...notOpenedYet([4, 5, 6].map(n => comingOf(card(n))))]).toEqual([comingOf(card(6))])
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
      // A tablet's icon opens the first card: the first press makes that one small.
      if (on === 'tablet') press(screen.getByText('The page'))
      box().parentElement!.removeAttribute('data-composer-draft')
      await wait()
      expect(out()).toBe(false)
    })

    it.each([['draft'], ['setting off'], ['nothing']])('a card that comes as the last one fades out comes up or stays in the bar like any other (in its way: %s)', async way => {
      const draft = way === 'draft', stays = way !== 'nothing'
      motion.reduced = false
      if (on === 'tablet') tablet()
      // The page's own clock is held; the fade runs on the browser's frames, so the card below comes during it.
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'], shouldAdvanceTime: true })
      onTestFinished(() => { vi.useRealTimers() })
      // A tablet's row of small cards: from the pill, the last answer goes straight back into the pill.
      const qc = await mount({ slot, cards: [card(1)], open: on === 'tablet' ? 'row' : true, page: <Chat /> })
      await waitFor(() => openCard('Card 1'), { timeout: 3000 })
      const open = within(screen.getByTestId('decision-card-open'))
      // A tablet's card is not drawn before its flight from the icon has landed.
      fireEvent.click(await open.findByRole('radio', { name: /Use B/ }, { timeout: 3000 }))
      await rowStands()
      fireEvent.click(open.getByRole('button', { name: 'Use B' }))
      if (draft) box().parentElement!.setAttribute('data-composer-draft', '')
      if (way === 'setting off') act(() => setTraySettings({ autoOpen: false }))
      // Its answer lands, the tick shows and goes: from here the tray only fades.
      const tick = () => screen.queryByTestId('decision-tray-count-done')
      const until = async (there: boolean) => { for (let i = 0; i < 500 && (tick() !== null) !== there; i++) await wait(16) }
      await until(true)
      expect(tick()).toBeInTheDocument()
      await until(false)
      expect(screen.getByTestId('decision-tray')).not.toHaveAttribute('data-minimized')
      await list(qc, 3, 2)
      await wait(1000)
      expect(out()).toBe(!stays)
      if (stays) expect(count()).toBe('Decisions waiting for you: 1')
    })

    it('is put away by a press in a frame on the page, not by a frame that takes the focus itself', async () => {
      await start({ open: true, page: <iframe title="Preview" /> })
      const frame = screen.getByTitle('Preview')
      const under = vi.spyOn(frame, 'matches').mockImplementation(() => false)
      act(() => { frame.focus(); window.dispatchEvent(new Event('blur')) })
      expect(out()).toBe(true)
      under.mockImplementation(q => q === ':hover')
      if (openTitle()) act(() => { window.dispatchEvent(new Event('blur')) })
      expect([openTitle(), out()]).toEqual([null, true])
      act(() => { window.dispatchEvent(new Event('blur')) })
      expect(out()).toBe(false)
    })

    it('stays for a press in a dialog that stands over it, and for one on the page the dialog dims', async () => {
      await start({ open: true, page: <div data-testid="backdrop"><div role="dialog" aria-modal="true"><button type="button">Stay</button></div></div> })
      press(screen.getByText('Stay'))
      expect(out()).toBe(true)
      press(screen.getByTestId('backdrop'))
      expect(out()).toBe(true)
    })

    it('stays for a press in the viewer that shows a card\'s picture large', async () => {
      await start({ open: true, page: <div data-picture-viewer=""><button type="button">Close</button></div> })
      press(screen.getByText('Close'))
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
    ])('opens at any time and is put away by %s', async (_, away) => {
      await start({ open: on === 'tablet' ? 'row' : false })
      if (on === 'computer') {
        press(box())
        fireEvent.click(toggle()!)
      }
      expect(titles()).toHaveLength(3)
      press(screen.getByTestId('decision-tray-count'))
      press(settingsPanel().getByText('New cards'))
      fireEvent.keyDown(screen.getByTestId('decision-settings-panel'), { key: 'Escape' })
      expect(out()).toBe(true)
      away()
      await wait()
      expect(out()).toBe(false)
      expect(count()).toBe('Decisions waiting for you: 3')
    })

    it('a press outside an open card makes it small again, and the next puts the tray away; the answer picked and not sent is kept', async () => {
      await start({ open: true })
      const picked = () => within(screen.getByRole('article', { name: 'Card 1' })).getByRole('radio', { name: /Use B/ })
      openCard('Card 1')
      fireEvent.click(picked())
      const beside = screen.getByTestId('decision-tray-scrim')
      press(beside)
      // The click of that same press closes nothing more.
      fireEvent.click(beside)
      await wait()
      expect(openTitle()).toBeNull()
      expect(out()).toBe(true)
      press(screen.getByText('The page'))
      await wait()
      expect(out()).toBe(false)
      fireEvent.click(toggle()!)
      openCard('Card 1')
      expect(picked()).toHaveAttribute('aria-checked', 'true')
      expect(post).not.toHaveBeenCalled()
    })

    it('a press on the open card\'s own title makes it small again, and one beside the title does not', async () => {
      await start({ open: true })
      openCard('Card 1')
      const own = document.querySelector('[data-stage=open] [data-testid=decision-card-title]')!
      fireEvent.click(own.parentElement!)
      expect(openTitle()).not.toBeNull()
      fireEvent.click(own)
      expect(openTitle()).toBeNull()
      expect(out()).toBe(true)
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

    it('Escape while it still flies out of the icon turns it round, a tablet\'s open card with it', async () => {
      motion.reduced = false
      await start({ open: true })
      expect(openTitle()).toBe(on === 'tablet' ? 'Card 3' : null)
      fireEvent.keyDown(document.body, { key: 'Escape' })
      await wait()
      expect(out()).toBe(false)
      expect(count()).toBe('Decisions waiting for you: 3')
    })

    it('goes with the last answer, and is put away for the card after it', async () => {
      const qc = await start({ cards: [card(1)], open: true })
      openCard('Card 1')
      const open = within(screen.getByTestId('decision-card-open'))
      fireEvent.click(open.getByRole('radio', { name: /Use B/ }))
      fireEvent.click(open.getByRole('button', { name: 'Use B' }))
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

  describe('a phone, which has no tray', () => {
    const count = () => toggle()?.getAttribute('aria-label') ?? null
    const waits = (n: number) => `Decisions waiting for you: ${n}`
    const box = () => screen.getByRole('textbox', { name: 'Message' })
    const said = () => screen.getByTestId('decision-tray-said').textContent
    const run = (ms = 1000) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    const list = async (qc: QueryClient, seq: number, ...ns: number[]) => {
      act(() => applyDecisionCardsFrame(qc, body(ns.map(card), seq)))
      await run(20)
    }
    const small = () => screen.queryAllByTestId('decision-card').filter(c => c.dataset.stage === 'rest' && openTitle() === null)
    const send = async () => {
      await run() // an answer counts only on a card that stands
      const open = within(document.querySelector<HTMLElement>('[data-testid=decision-card][data-stage=open]')!)
      fireEvent.click(open.getByRole('radio', { name: /Use B/ }))
      fireEvent.click(open.getByRole('button', { name: 'Use B' }))
      await run()
    }
    const start = async (o: Parameters<typeof mount>[0] = {}) => {
      phone()
      vi.stubGlobal('visualViewport', Object.assign(new EventTarget(), { height: window.innerHeight, offsetTop: 0, scale: 1 }))
      vi.useFakeTimers({ shouldAdvanceTime: true })
      onTestFinished(() => { vi.useRealTimers() })
      return mount({ slot: 'phone', open: false, page: <><Chat /><p>The page</p></>, ...o })
    }
    /** What the pill is asked to animate. */
    const pillMoves = () => {
      const seen = vi.fn()
      Object.defineProperty(HTMLElement.prototype, 'animate', { configurable: true, value(this: HTMLElement, k: Keyframe[]) { if (this.closest('[data-testid=decision-bar-icon]') && JSON.stringify(k).includes('scale')) seen(); return { cancel: () => {}, effect: null, finished: Promise.resolve() } } })
      onTestFinished(() => { delete (HTMLElement.prototype as { animate?: unknown }).animate })
      return seen
    }

    it.each([['put away', false], ['open', true]])('keeps the buttons at the card\'s right edge on a phone folded with the tray %s', async (_, open) => {
      vi.stubGlobal('innerWidth', 581)
      const qc = await start()
      if (open) fireEvent.click(toggle()!)
      vi.stubGlobal('innerWidth', 359)
      // Put away, the tray does not hear of it. Open, it may be drawn again before it does, and then never hears.
      if (open) await list(qc, 2, 1, 2, 3, 4)
      else { act(() => { window.dispatchEvent(new Event('resize')) }); fireEvent.click(toggle()!) }
      await run()
      const line = document.querySelector<HTMLElement>('[data-card-gear=phone]')!
      // The clock, the bin, Minimize and the settings.
      expect(within(line).getAllByRole('button')).toHaveLength(4)
      // From the middle of the window to its right edge, less the margin beside the card.
      expect(parseFloat(line.style.right.replace('calc(50% - ', ''))).toBeCloseTo(359 / 2 - 359 * 0.07, 1)
    })

    it.each([['the first card of all', [], [1]], ['one more card', [1, 2, 3], [1, 2, 3, 4]]] as const)('shows %s on the pill alone, which moves a little; the focus stays and it is said once', async (_, was, now) => {
      motion.reduced = false
      const moved = pillMoves(), qc = await start({ cards: was.map(card) })
      act(() => box().focus())
      await run()
      moved.mockClear()
      await list(qc, 2, ...now)
      await run()
      expect(count()).toBe(waits(now.length))
      expect(screen.queryAllByTestId('decision-card')).toHaveLength(0)
      expect(moved).toHaveBeenCalledOnce()
      expect(box()).toHaveFocus()
      expect(said()).toBe(waits(now.length))
      // The same list again is not news.
      await list(qc, 3, ...now)
      await run()
      expect(moved).toHaveBeenCalledOnce()
    })

    it('does not move the pill with reduced motion', async () => {
      const moved = pillMoves(), qc = await start()
      await list(qc, 2, 1, 2, 3, 4)
      await run()
      expect(count()).toBe(waits(4))
      expect(moved).not.toHaveBeenCalled()
    })

    it('brings nothing up for a card that came while the owner typed, then or once they are done', async () => {
      const qc = await start()
      fireEvent.pointerDown(box())
      act(() => box().focus())
      fireEvent.input(box(), { target: { value: 'H' } })
      box().parentElement!.setAttribute('data-composer-draft', '')
      await list(qc, 2, 1, 2, 3, 4)
      expect(box()).toHaveFocus()
      act(() => box().blur())
      box().parentElement!.removeAttribute('data-composer-draft')
      await run(WAIT_POLL_MS * 8)
      expect(count()).toBe(waits(4))
      expect(screen.queryAllByTestId('decision-card')).toHaveLength(0)
    })

    // The newest card is the row's last here, so the first one would be another.
    const auto = { settings: { newCards: 'last', autoOpen: true } } as const
    /** As iOS tells of it: it covers the window's bottom. */
    const keyboard = (h: number) => act(() => { const v = window.visualViewport!; Object.assign(v, { height: window.innerHeight - h }); v.dispatchEvent(new Event('resize')) })

    it('opens a new card itself with the setting on, once', async () => {
      const qc = await start(auto)
      await run()
      expect(openTitle()).toBeNull()
      await list(qc, 2, 1, 2, 3, 4)
      await run()
      expect(openTitle()).toBe('Card 4')
      minimize()
      await list(qc, 3, 1, 2, 3, 4)
      await run()
      expect([openTitle(), count()]).toEqual([null, waits(4)])
      await list(qc, 4, 1, 2, 3, 4, 5)
      await run()
      expect(openTitle()).toBe('Card 5')
    })

    it.each([[true], [false]])('puts the focus on the title of a card that opens itself, and on Send of one the pill opens (reduced motion: %s)', async reduced => {
      motion.reduced = reduced
      const told = { ...card(4), answers: card(4).answers.map((a, i) => ({ ...a, recommended: i === 0 })) }
      const qc = await start({ settings: { newCards: 'first', autoOpen: true } })
      await run()
      expect(document.body).toHaveFocus()
      act(() => applyDecisionCardsFrame(qc, body([card(1), card(2), card(3), told], 2)))
      await run(20)
      await run()
      await run()
      expect(openTitle()).toBe('Card 4')
      const face = () => within(screen.getByRole('article', { name: 'Card 4' }))
      expect(face().getByRole('heading', { name: 'Card 4' })).toHaveFocus()
      // The same card, opened by hand.
      minimize()
      await run()
      expect(openTitle()).toBeNull()
      fireEvent.click(toggle()!)
      await run()
      expect(openTitle()).toBe('Card 4')
      expect(face().getByRole('button', { name: 'Use A' })).toHaveFocus()
      pressKey('Enter')
      await run()
      expect(post).toHaveBeenCalledOnce()
    })

    it('opens the first card of all with the setting on', async () => {
      const qc = await start({ ...auto, cards: [] })
      await list(qc, 2, 1)
      await run()
      expect(openTitle()).toBe('Card 1')
    })

    const line = document.createElement('p')
    const touch = (type: string, on: number, at: Element = document.body) => { fireEvent(at, Object.assign(new Event(type, { bubbles: true }), { touches: Array(on).fill({}) })) }
    it.each<[string, () => void, () => void, boolean]>([
      ['a draft waits', () => box().parentElement!.setAttribute('data-composer-draft', ''), () => box().parentElement!.removeAttribute('data-composer-draft'), false],
      ['a dialog is open', showDialog, hideDialog, false],
      ['a field has the cursor', () => act(() => box().focus()), () => act(() => box().blur()), true],
      ['a frame has the focus', () => act(() => screen.getByTitle('Widget').focus()), () => act(() => screen.getByTitle('Widget').blur()), false],
      ['a finger is on the page',() => touch('touchstart', 1), () => touch('touchend', 0), true],
      ['a finger is on a line that has left the page', () => { document.body.append(line); touch('touchstart', 1, line); line.remove() }, () => touch('touchend', 0, line), true],
      ['the keyboard is up', () => keyboard(300), () => keyboard(0), true],
    ])('with the setting on waits while %s, then opens the card', async (_, hold, leave, settles) => {
      const qc = await start({ ...auto, page: <><Chat /><iframe title="Widget" /></> })
      hold()
      await list(qc, 2, 1, 2, 3, 4)
      await run(PAGE_STILL_MS * 3)
      expect([openTitle(), count()]).toEqual([null, waits(4)])
      leave()
      // The keyboard goes, and a tap lands, a moment after the page is told.
      await run(PAGE_STILL_MS - 100)
      if (settles) expect(openTitle()).toBeNull()
      await run()
      expect(openTitle()).toBe('Card 4')
    })

    it.each<[string, () => void]>([
      ['Minimize', minimize],
      ['Escape', () => { fireEvent.keyDown(document.body, { key: 'Escape' }) }],
      ['a press beside it', () => { fireEvent.pointerDown(screen.getByTestId('decision-tray-scrim')) }],
    ])('opens its first card from the pill, and goes back to the pill with %s', async (_, away) => {
      await start({ open: true })
      expect(openTitle()).toBe('Card 3')
      await run()
      away()
      await run()
      expect(screen.queryAllByTestId('decision-card')).toHaveLength(0)
      expect(count()).toBe(waits(3))
      expect(post).not.toHaveBeenCalled()
    })

    it('stays open, and where it is, under a finger that pulls it down', async () => {
      await start({ open: true })
      await run()
      const on = document.querySelector('[data-testid=decision-card][data-stage=open]')!, box = screen.getByTestId('decision-tray')
      for (const [touch, pointer, y] of [['touchstart', 'pointerdown', 300], ['touchmove', 'pointermove', 330], ['touchmove', 'pointermove', 600], ['touchend', 'pointerup', 600]] as const) {
        const t = Object.assign(new Event(touch, { bubbles: true, cancelable: true }), { touches: touch === 'touchend' ? [] : [{ clientX: 200, clientY: y }] })
        const p = Object.assign(new MouseEvent(pointer, { clientX: 200, clientY: y, bubbles: true, cancelable: true }), { pointerId: 1, isPrimary: true, pointerType: 'touch' })
        act(() => { on.dispatchEvent(p); on.dispatchEvent(t) })
        // The browser keeps the finger, for the card's own scroll.
        expect(t.defaultPrevented).toBe(false)
        expect(box.style.translate || '').toBe('')
      }
      await run()
      expect(openTitle()).toBe('Card 3')
    })

    it('goes on to the next card with an answer, and the pill goes with the last', async () => {
      const qc = await start({ cards: [card(1), card(2)], open: true })
      expect(openTitle()).toBe('Card 2')
      await send()
      expect(openTitle()).toBe('Card 1')
      await list(qc, 2, 1)
      expect(small()).toHaveLength(0)
      await send()
      await list(qc, 3)
      await run(3000)
      expect(toggle()).toBeNull()
      expect(screen.queryAllByTestId('decision-card')).toHaveLength(0)
      expect(post).toHaveBeenCalledTimes(2)
    })

    it('goes back to the pill when its open card is withdrawn, never by a row of small cards', async () => {
      const qc = await start({ open: true })
      await list(qc, 2, 1, 2)
      expect(small()).toHaveLength(0)
      await run()
      expect(screen.queryAllByTestId('decision-card')).toHaveLength(0)
      expect(count()).toBe(waits(2))
    })

    it.each([['no card open', false], ['a card open', true]] as const)('keeps its card, and no row, as it turns across 768 px with %s', async (_, open) => {
      let width = 390
      const heard = new Map<string, Set<() => void>>()
      vi.stubGlobal('matchMedia', (q: string) => {
        const on = heard.get(q) ?? new Set()
        heard.set(q, on)
        return { get matches() { return width <= Number(/max-width: (\d+)px/.exec(q)?.[1] ?? -1) }, media: q, addEventListener: (_t: string, f: () => void) => on.add(f), removeEventListener: (_t: string, f: () => void) => on.delete(f) }
      })
      vi.useFakeTimers({ shouldAdvanceTime: true })
      onTestFinished(() => { vi.useRealTimers() })
      await mount({ open, page: <Chat /> })
      const turn = async (to: number) => { width = to; act(() => { for (const s of heard.values()) for (const f of s) f(); window.dispatchEvent(new Event('resize')) }); await run() }
      const was = openTitle()
      expect(was).toBe(open ? 'Card 3' : null)
      for (const to of [844, 390]) {
        await turn(to)
        expect(openTitle()).toBe(was)
        expect(small()).toHaveLength(0)
      }
      // A row of small cards a wider page shows goes as the page becomes a phone's.
      await turn(1280)
      if (open) fireEvent.keyDown(document.body, { key: 'Escape' })
      else fireEvent.click(toggle()!)
      await run()
      expect(small()).toHaveLength(3)
      await turn(390)
      expect(screen.queryAllByTestId('decision-card')).toHaveLength(0)
      expect(count()).toBe(waits(3))
    })
  })

  describe('a finger on a phone\'s pill', () => {
    const TALL = 844, KB = 336
    const tray = () => screen.getByTestId('decision-tray'), area = () => screen.getByTestId('decision-tray-area')
    const place = () => { const p = vi.spyOn(TrayStand.prototype, 'place'); return () => p.mock.contexts.at(-1) as TrayStand }
    const field = () => screen.getByRole('textbox', { name: 'Message' })
    const run = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    let view: EventTarget & { height: number; offsetTop: number; scale: number }
    let tall: number
    beforeEach(async () => {
      phone()
      motion.reduced = false
      tall = TALL
      view = Object.assign(new EventTarget(), { height: TALL, offsetTop: 0, scale: 1 })
      vi.stubGlobal('innerWidth', 390)
      vi.stubGlobal('visualViewport', view)
      const was = Object.getOwnPropertyDescriptor(window, 'innerHeight')!
      Object.defineProperty(window, 'innerHeight', { configurable: true, get: () => tall })
      vi.useFakeTimers({ shouldAdvanceTime: true })
      onTestFinished(() => { vi.useRealTimers(); vi.restoreAllMocks(); Object.defineProperty(window, 'innerHeight', was) })
      await mount({ slot: 'phone', open: false, page: <Chat /> })
    })
    /** What the page is told of a keyboard: iOS covers the window's bottom and may scroll it, Android makes the window itself shorter. */
    const KEYBOARD = {
      iPhone: (up: boolean) => { view.height = TALL - (up ? KB : 0); view.offsetTop = 0; view.dispatchEvent(new Event('resize')) },
      Android: (up: boolean) => { view.height = tall = TALL - (up ? KB : 0); window.dispatchEvent(new Event('resize')); view.dispatchEvent(new Event('resize')) },
    }

    it('lays the tray out unseen as it comes down, and sets it off as it lifts', async () => {
      const go = vi.spyOn(RowMotion.prototype, 'go')
      fireEvent.pointerDown(toggle()!)
      expect(openTitle()).toBe('Card 3')
      expect(tray().style.visibility).toBe('hidden')
      expect(screen.queryByTestId('decision-tray-scrim')).toBeNull()
      expect(toggle()!.style.visibility).toBe('')
      const laid = go.mock.calls.length
      fireEvent.pointerUp(window)
      fireEvent.click(toggle()!)
      expect(screen.getByTestId('decision-tray-scrim')).toBeInTheDocument()
      expect(screen.getByTestId('decision-icon-flight')).toBeInTheDocument()
      // Nothing is left to lay out once it lifts.
      expect(go).toHaveBeenCalledTimes(laid)
      await run(1000)
      expect(tray().style.visibility).toBe('')
      expect(openTitle()).toBe('Card 3')
      expect(screen.queryByTestId('decision-icon-flight')).toBeNull()
    })

    it('keeps the card a Bot drew in laid out in the pill, and opens and closes that same one', async () => {
      const drawn = () => document.querySelector(`[data-card-id="${card(3).card_id}"] [data-open-face]`)
      expect(drawn()).toBeNull()
      cleanup()
      await mount({ slot: 'phone', open: false, cards: [card(1), card(2), { ...card(3), drawn: true }] })
      await run(3000)
      const first = drawn()
      expect(first).not.toBeNull()
      expect([tray().style.display, tray().style.visibility, tray().style.position]).toEqual(['', 'hidden', 'fixed'])
      // None of it is there for a finger, a key or a screen reader.
      expect(screen.queryAllByRole('article')).toHaveLength(0)
      for (let i = 0; i < 2; i++) {
        fireEvent.pointerDown(toggle()!)
        fireEvent.click(toggle()!)
        expect(openTitle()).toBe('Card 3')
        expect(drawn()).toBe(first)
        await run(1000)
        expect(tray().style.visibility).toBe('')
        fireEvent.click(screen.getByTestId('decision-card-minimize'))
        // It is the open card until it is in the pill, and takes no second word to go there.
        expect(openTitle()).toBe('Card 3')
        fireEvent.keyDown(document.body, { key: 'Escape' })
        fireEvent.keyDown(document.body, { key: 'ArrowRight' })
        expect(openTitle()).toBe('Card 3')
        await run(1000)
        expect(openTitle()).toBeNull()
        expect(tray()).toHaveAttribute('data-minimized')
        expect(drawn()).toBe(first)
      }
    })

    it.each([
      ['is taken by a scroll',() => { fireEvent.pointerCancel(window) }],
      ['lifts somewhere else', () => { fireEvent.pointerUp(window) }],
    ])('leaves everything as it was when it %s', async (_, ends) => {
      fireEvent.pointerDown(toggle()!)
      ends()
      await run(350)
      expect(screen.queryAllByRole('article')).toHaveLength(0)
      expect(tray().style.display).toBe('none')
      expect(toggle()).toHaveAccessibleName('Decisions waiting for you: 3')
      // And the next one opens as ever.
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      await run(1000)
      expect(openTitle()).toBe('Card 3')
    })

    it.each(['iPhone', 'Android'] as const)('opens at one press with the keyboard of an %s up, to where the card stands once that has gone', async kind => {
      act(() => field().focus())
      act(() => KEYBOARD[kind](true))
      const go = vi.spyOn(RowMotion.prototype, 'go'), stretch = vi.spyOn(RowMotion.prototype, 'stretch'), stand = place()
      fireEvent.pointerDown(toggle()!)
      // The browser takes the focus off the box before the click.
      act(() => field().blur())
      fireEvent.click(toggle()!)
      expect(openTitle()).toBe('Card 3')
      // The keyboard is taken as gone from here on, whatever the page has been told.
      expect(stand().going).toBe(true)
      const moves = go.mock.calls.length
      await run(200)
      act(() => KEYBOARD[kind](false))
      await run(1500)
      expect(openTitle()).toBe('Card 3')
      expect(stand().going).toBe(false)
      expect(area().style.translate).toBe('')
      // No second motion for the keyboard: the first one went to the right place.
      expect(go).toHaveBeenCalledTimes(moves)
      expect(stretch).not.toHaveBeenCalled()
    })

    it.each(['iPhone', 'Android'] as const)('stands with its open card each time the keyboard of an %s comes and goes under a reply', async kind => {
      // The page as a browser lays it out: the area stands on what the keyboard leaves, and is drawn on its way there.
      vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
        const way = Number(/^0px (.+)px$/.exec(this.closest<HTMLElement>('[data-testid=decision-tray-area]')?.style.translate ?? '')?.[1] ?? 0)
        return new DOMRect(0, view.height + way - 100, 390, 100)
      })
      // A clock that goes on while a frame is worked on, as a real one does and a held one does not.
      const held = performance.now.bind(performance)
      let ran = 0
      vi.spyOn(performance, 'now').mockImplementation(() => held() + (ran += 0.5))
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      await run(1500)
      fireEvent.click(within(screen.getByRole('article', { name: 'Card 3' })).getByRole('button', { name: 'Type a reply' }))
      for (let i = 0; i < 8; i++) {
        act(() => KEYBOARD[kind](i % 2 === 0))
        expect(openTitle()).toBe('Card 3')
        await run(i % 3 ? 900 : 60)
        expect(openTitle()).toBe('Card 3')
      }
    })

    it.each([0, 4, 8, 12])('sets its card off with the keyboard, before the phone has laid the page out for it, and keeps it where it is when that is called back, tapped %i ms into a frame', async into => {
      // Only `run` moves this clock: one that runs on by itself has a busy computer lay the page out late, and the card goes by that.
      vi.setTimerTickMode('manual')
      vi.stubGlobal('CSS', { supports: () => true })
      vi.stubGlobal('screen', { width: 390, height: TALL + 84 })
      Object.assign(view, { width: 390 })
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 390: { height: KB, lead: 107 } }))
      const seen: ResizeObserverCallback[] = []
      vi.stubGlobal('ResizeObserver', class { constructor(private cb: ResizeObserverCallback) {} observe(el: Element) { if (el.matches('[data-testid=decision-tray-scrim]')) seen.push(this.cb) } unobserve() {} disconnect() {} })
      const shift = () => Number(/^0px (.+)px$/.exec(document.querySelector<HTMLElement>('[data-testid=decision-tray-area]')?.style.translate ?? '')?.[1] ?? 0)
      /** What the area leaves free under it for a keyboard the page has yet to be laid out for. */
      const stands = () => Number(/max\((\d+)px/.exec(document.querySelector('[data-testid=decision-tray-area]')?.getAttribute('style') ?? '')?.[1] ?? 0)
      vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
        return new DOMRect(0, tall - stands() + shift() - 100, 390, 100)
      })
      /** How far the card stands over the page's bottom, and how far the keyboard does *ms* after it set off. */
      const over = () => TALL - tall + stands() - shift()
      const keyboard = (ms: number) => KB - (KB + 64) * (1 + 0.0235 * ms) * Math.exp(-0.0235 * ms)
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      await run(1500 + into)
      fireEvent.click(within(screen.getByRole('article', { name: 'Card 3' })).getByRole('button', { name: 'Type a reply' }))
      const at = performance.now() + 107 + 8
      await run(107)
      expect(over()).toBe(0)
      await run(8 + 50)
      // It is on its way, and the page's own layout, a frame later than most, changes nothing in that.
      expect(over()).toBeGreaterThan(0)
      Object.defineProperty(screen.getByTestId('decision-tray-scrim'), 'clientHeight', { get: () => tall })
      tall = TALL - KB
      act(() => seen.at(-1)!([], {} as ResizeObserver))
      for (let i = 0; i < 20; i++) {
        // Where the keyboard was in the last frame, or up to 10 ms before that.
        const ms = performance.now() - at
        expect(over()).toBeLessThanOrEqual(Math.max(0, keyboard(ms)) + 0.1)
        expect(over()).toBeGreaterThanOrEqual(Math.max(0, keyboard(ms - 17 - 10)) - 0.1)
        await run(1000 / 60)
      }
      await run(400)
      expect(over()).toBe(KB)
      // Put away with its Done key, and the reply tapped again before the card is down.
      const relay = (h: number) => { tall = h; act(() => seen.at(-1)!([], {} as ResizeObserver)) }
      const reply = document.activeElement as HTMLElement
      act(() => reply.blur())
      await run(66)
      relay(TALL)
      // It has stayed until now, and goes after the keyboard fast from here. Tapped on the first frame that is part of the way.
      expect(over()).toBeCloseTo(KB, 1)
      while (over() > KB - 60) await run(1000 / 60)
      const seenAt = over()
      expect(seenAt).toBeGreaterThan(20)
      act(() => reply.focus())
      for (let ms = 0; ms < 107 + 35; ms += 1000 / 60) {
        await run(1000 / 60)
        // Until the keyboard is on its way again, and then up with it.
        if (ms < 80) expect(over()).toBeCloseTo(seenAt, 1)
        else expect(over()).toBeGreaterThanOrEqual(seenAt - 0.1)
      }
      const again = performance.now() - 35
      relay(TALL - KB)
      let was = over()
      for (let i = 0; i < 24; i++) {
        await run(1000 / 60)
        expect(over()).toBeGreaterThanOrEqual(Math.max(was, keyboard(performance.now() - again - 20)) - 0.1)
        expect(over() - was).toBeLessThan(53 * 2)
        was = over()
      }
      await run(400)
      expect(over()).toBe(KB)
    })

    it('keeps the top of a tall card on the page when its reply is tapped again as the keyboard leaves, and turns its height from where it is drawn', async () => {
      // Only `run` moves this clock.
      vi.setTimerTickMode('manual')
      vi.stubGlobal('CSS', { supports: () => true })
      vi.stubGlobal('screen', { width: 390, height: TALL + 84 })
      Object.assign(view, { width: 390 })
      const seen: ResizeObserverCallback[] = []
      vi.stubGlobal('ResizeObserver', class { constructor(private cb: ResizeObserverCallback) {} observe(el: Element) { if (el.matches('[data-testid=decision-tray-scrim]')) seen.push(this.cb) } unobserve() {} disconnect() {} })
      const area = () => document.querySelector<HTMLElement>('[data-testid=decision-tray-area]')
      const stands = () => Number(/max\((\d+)px/.exec(area()?.getAttribute('style') ?? '')?.[1] ?? 0)
      const over = () => TALL - tall + stands() - Number(/^0px (.+)px$/.exec(area()?.style.translate ?? '')?.[1] ?? 0)
      vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, TALL - over() - 100, 390, 100))
      // What it has to show is taller than any room.
      vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.hasAttribute('data-open-face') ? parseFloat(this.style.maxHeight) || 2000 : 100 })
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      await run(1500)
      const open = screen.getByRole('article', { name: 'Card 3' })
      const height = () => parseFloat(open.style.height)
      Object.defineProperty(screen.getByTestId('decision-tray-scrim'), 'clientHeight', { get: () => tall })
      const relay = (h: number) => { tall = h; act(() => seen.at(-1)!([], {} as ResizeObserver)) }
      const full = height()
      fireEvent.click(within(open).getByRole('button', { name: 'Type a reply' }))
      const reply = document.activeElement as HTMLElement
      await run(142)
      relay(TALL - KB)
      await run(900)
      const small = height(), highest = Math.max(full, KB + small) + 0.5
      expect(over()).toBe(KB)
      expect(small).toBeLessThan(full - 60)
      /** Every frame of *ms*: its top stays on the page, and its height goes one way only. */
      const goes = async (ms: number, way: 1 | -1, past = 0) => {
        for (let at = 0, was = height(); at < ms; at += 1000 / 60) {
          await run(1000 / 60)
          expect(over() + height()).toBeLessThanOrEqual(highest + past)
          expect((height() - was) * way).toBeGreaterThanOrEqual(-0.1)
          was = height()
        }
      }
      // Down with its Done key, and tapped again with the card part of the way to its full height.
      act(() => reply.blur())
      await run(66)
      relay(TALL)
      await goes(33, 1)
      expect(height()).toBeGreaterThan(small + 20)
      expect(height()).toBeLessThan(full - 1)
      act(() => reply.focus())
      await run(142)
      relay(TALL - KB)
      await goes(60, -1)
      // And Done again while it still gets smaller.
      expect(height()).toBeGreaterThan(small + 5)
      act(() => reply.blur())
      // It and what it stands on are as far on their ways in every frame, the first one too.
      const left: number[] = []
      for (let i = 0; i < 6; i++) {
        await run(1000 / 60)
        left.push((full - height()) / over())
      }
      left.forEach(share => expect(share).toBeCloseTo(left[5], 2))
      relay(TALL)
      // Turned while it still went up, it goes a little past its place first and comes back to it.
      await goes(900, 1, 2)
      expect([over(), height()]).toEqual([0, full])
    })

    it.each([
      ['in time', { told: 142 }, 107],
      ['later than any keyboard', { told: 400 }, 107],
      ['late by a busy page', { told: 180, stuck: 100 }, 107],
      ['after a press that brought none', { seen: null, told: 1200 }, null],
    ] as const)('keeps a time for the chat\'s next keyboard only as the chat does: told %s', async (_, { told, stuck = 0, seen: known = { height: KB, lead: 107 } }: { told: number; stuck?: number; seen?: { height: number; lead: number } | null }, lead) => {
      // Only `run` moves this clock.
      vi.setTimerTickMode('manual')
      vi.stubGlobal('CSS', { supports: () => true })
      vi.stubGlobal('screen', { width: 390, height: TALL + 84 })
      Object.assign(view, { width: 390 })
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 390: known }))
      const kept = () => JSON.parse(localStorage.getItem('mc-keyboard-size')!)[390]
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      await run(1500)
      fireEvent.click(within(screen.getByRole('article', { name: 'Card 3' })).getByRole('button', { name: 'Type a reply' }))
      await run(told - stuck)
      // A busy page draws no frame, and its clock goes on.
      if (stuck) { const held = performance.now.bind(performance); vi.spyOn(performance, 'now').mockImplementation(() => held() + stuck) }
      act(() => KEYBOARD.iPhone(true))
      await run(900)
      if (lead === null) expect(kept()).toBeNull()
      else expect(Math.abs(kept().lead - lead)).toBeLessThanOrEqual(told === 142 ? 8 : 0)
    })

    it.each([
      ['grows on its way up', [100, 300]],
      ['is told lower on its way out', [300, 150]],
    ] as const)('keeps the tallest the keyboard has been for the next tap, and the time it kept first, when it %s', async (_, [first, then]) => {
      // Only `run` moves this clock.
      vi.setTimerTickMode('manual')
      vi.stubGlobal('CSS', { supports: () => true })
      vi.stubGlobal('screen', { width: 390, height: TALL + 84 })
      Object.assign(view, { width: 390 })
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 390: { height: KB, lead: 107 } }))
      const kept = () => JSON.parse(localStorage.getItem('mc-keyboard-size')!)[390]
      const covers = (h: number) => act(() => { view.height = TALL - h; view.dispatchEvent(new Event('resize')) })
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      await run(1500)
      fireEvent.click(within(screen.getByRole('article', { name: 'Card 3' })).getByRole('button', { name: 'Type a reply' }))
      await run(142)
      covers(first)
      await run(100)
      const { lead } = kept()
      covers(then)
      await run(900)
      expect(kept()).toEqual({ height: 300, lead })
    })

    it.each([
      ['an Android phone with reduced motion', () => { vi.stubGlobal('CSS', { supports: () => false }); motion.reduced = true }],
      ['a page pinched larger', () => { vi.stubGlobal('CSS', { supports: () => true }); vi.stubGlobal('screen', { width: 390, height: TALL + 84 }); view.scale = 2 }],
    ])('waits for no keyboard on %s', async (_, set) => {
      Object.assign(view, { width: 390 })
      const known = { height: KB, lead: 107 }
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 390: known }))
      set()
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      await run(1500)
      fireEvent.click(within(screen.getByRole('article', { name: 'Card 3' })).getByRole('button', { name: 'Type a reply' }))
      // None comes: one that was waited for would be kept as none from here on.
      await run(1000)
      expect(JSON.parse(localStorage.getItem('mc-keyboard-size')!)[390]).toEqual(known)
    })

    it('gives a card in one step what it grows by on its way with a keyboard the page is told of twice', async () => {
      // Only `run` moves this clock.
      vi.setTimerTickMode('manual')
      vi.stubGlobal('CSS', { supports: () => true })
      vi.stubGlobal('screen', { width: 390, height: TALL + 84 })
      Object.assign(view, { width: 390 })
      const seen: ResizeObserverCallback[] = []
      vi.stubGlobal('ResizeObserver', class { constructor(private cb: ResizeObserverCallback) {} observe(el: Element) { if (el.matches('[data-testid=decision-tray-scrim]')) seen.push(this.cb) } unobserve() {} disconnect() {} })
      const at = () => document.querySelector<HTMLElement>('[data-testid=decision-tray-area]')
      const stands = () => Number(/max\((\d+)px/.exec(at()?.getAttribute('style') ?? '')?.[1] ?? 0)
      const over = () => TALL - tall + stands() - Number(/^0px (.+)px$/.exec(at()?.style.translate ?? '')?.[1] ?? 0)
      vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, TALL - over() - 100, 390, 100))
      let has = 500
      vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.hasAttribute('data-open-face') ? Math.min(has, parseFloat(this.style.maxHeight) || 2000) : 100 })
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      await run(1500)
      const open = screen.getByRole('article', { name: 'Card 3' })
      const height = () => parseFloat(open.style.height)
      Object.defineProperty(screen.getByTestId('decision-tray-scrim'), 'clientHeight', { get: () => tall })
      const relay = (h: number) => { tall = h; act(() => seen.at(-1)!([], {} as ResizeObserver)) }
      const full = height()
      fireEvent.click(within(open).getByRole('button', { name: 'Type a reply' }))
      const reply = document.activeElement as HTMLElement
      await run(142)
      relay(TALL - KB)
      await run(50)
      act(() => KEYBOARD.iPhone(true))
      await run(900)
      expect(height()).toBeLessThan(full - 60)
      act(() => reply.blur())
      await run(66)
      relay(TALL)
      await run(33)
      // The page is told of the same keyboard once more, by what is seen of it, and the card has more to show from here on.
      act(() => KEYBOARD.iPhone(false))
      has += 30
      const heights: number[] = []
      for (let i = 0; i < 50; i++) {
        await run(1000 / 60)
        heights.push(height())
      }
      // With the keyboard to the height it had, and from there to its own in one step.
      expect(heights[0]).toBeLessThan(full - 1)
      expect(heights.filter(h => h > full && h < full + 30)).toEqual([])
      expect(heights.at(-1)).toBe(full + 30)
    })

    it('dims the ground behind the keyboard as far as the page in every frame', async () => {
      const layer = () => screen.queryByTestId('decision-tray-dim')
      const ground = () => document.body.hasAttribute('data-page-dim') ? parseFloat(document.body.style.getPropertyValue('--page-dim') || '100') / 100 : 0
      /** Each frame of *ms*: how far the ground is dimmed, as far as the page is. */
      const frames = async (ms: number) => {
        const seen: number[] = []
        for (let at = 0; at < ms; at += 1000 / 60) {
          await run(1000 / 60)
          seen.push(ground())
          expect(ground()).toBeCloseTo(layer() ? Number(getComputedStyle(layer()!).opacity) : 0, 5)
        }
        return seen
      }
      const between = (seen: number[]) => seen.filter(v => v > 0.01 && v < 0.99).length
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      expect(ground()).toBe(0)
      const comes = await frames(1000)
      expect(between(comes)).toBeGreaterThan(4)
      expect(comes.at(-1)).toBe(1)
      const close = () => { fireEvent.pointerDown(screen.getByTestId('decision-tray-scrim')); fireEvent.click(screen.getByTestId('decision-tray-scrim')) }
      close()
      const goes = await frames(1500)
      expect(between(goes)).toBeGreaterThan(4)
      expect(goes.at(-1)).toBe(0)
      expect([layer(), document.body.hasAttribute('data-page-dim'), document.body.style.getPropertyValue('--page-dim')]).toEqual([null, false, ''])
    })

    it('dims the page in the page itself, not on the window that ends above a keyboard', async () => {
      const dim = () => screen.queryByTestId('decision-tray-dim'), ground = () => document.body.hasAttribute('data-page-dim')
      expect([dim(), ground()]).toEqual([null, false])
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      for (const up of [true, false, true]) {
        await run(1500)
        expect(screen.getByTestId('page-dim-slot')).toContainElement(dim())
        expect(dim()!.className).toMatch(/\babsolute inset-0\b/)
        // The line under the cards goes down with it, so no edge of either stands above the keyboard.
        expect(dim()).toContainElement(screen.getByTestId('decision-tray-foot'))
        // Once, not twice.
        expect(screen.getByTestId('decision-tray-scrim')).toBeEmptyDOMElement()
        expect(ground()).toBe(true)
        act(() => KEYBOARD.iPhone(up))
      }
      act(() => KEYBOARD.iPhone(false))
      await run(900)
      fireEvent.pointerDown(screen.getByTestId('decision-tray-scrim'))
      fireEvent.click(screen.getByTestId('decision-tray-scrim'))
      await run(2000)
      expect([dim(), ground()]).toEqual([null, false])
    })

    it.each([['iPhone', 5], ['Android', 0]] as const)('ends its keys where what is seen ends on the keyboard of an %s', async (kind, sinks) => {
      vi.stubGlobal('CSS', { supports: () => kind === 'iPhone' })
      fireEvent.pointerDown(toggle()!)
      fireEvent.click(toggle()!)
      await run(1500)
      const ends = () => { const [, all, under] = /calc\((\d+)px - max\((\d+)px/.exec(area().getAttribute('style')!)!; return Number(all) - Number(under) }
      expect(ends()).toBe(TALL)
      fireEvent.click(within(screen.getByRole('article', { name: 'Card 3' })).getByRole('button', { name: 'Type a reply' }))
      act(() => KEYBOARD[kind](true))
      await run(1500)
      expect(ends()).toBe(TALL - KB + sinks)
      act(() => (document.activeElement as HTMLElement).blur())
      act(() => KEYBOARD[kind](false))
      await run(1500)
      expect(ends()).toBe(TALL)
    })

    it('stands on the keyboard again when the owner types on', async () => {
      act(() => field().focus())
      act(() => KEYBOARD.iPhone(true))
      const stand = place()
      fireEvent.pointerDown(toggle()!)
      act(() => field().blur())
      fireEvent.click(toggle()!)
      await run(100)
      expect(stand().going).toBe(true)
      act(() => field().focus())
      expect(stand().going).toBe(false)
    })
  })
})
