import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../../components/NavigationLeaveGuard'
import { ApiError } from '../../api/apiError'

// Defaults live on the mocks, so vi.resetAllMocks() in beforeEach restores them.
const get = vi.fn((_url: string) => Promise.resolve(new Response(JSON.stringify({ epoch: 1, seq: 0, cards: [] }))))
const post = vi.fn((_url: string, _body?: object) => Promise.resolve(new Response('{}')))
const j = vi.fn((r: Response) => r.json())
vi.mock('../../api/apiTransport', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/apiTransport')>()),
  apiTransport: {
    get: (url: string) => get(url),
    getWithSignal: (url: string) => get(url),
    post: (url: string, body?: object) => post(url, body),
    j: (r: Response) => j(r),
  },
}))
const memberThread = vi.fn((_slug: string) => Promise.resolve({ slot_key: 'member-ada', slug: 'ada', member: 'ada' }))
vi.mock('../../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../api/client')>()
  return { ...real, api: { ...real.api, memberThread: (slug: string) => memberThread(slug) } }
})

const flags = new Set<string>()
vi.mock('../../hooks/usePreviewFlag', () => ({ usePreviewFlag: (flag: string) => flags.has(flag) }))
/** The switch's queued save, as `whenPreviewFlagSaved` hands it out. */
const flagSave = { landed: Promise.resolve() }
vi.mock('../../hooks/usePreviewFlagServerSync', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/usePreviewFlagServerSync')>()),
  whenPreviewFlagSaved: () => flagSave.landed,
}))
const motion = { reduced: true }
vi.mock('../../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))
// A phone's top bar with the cards laid out as on a wide page: the tray stands under the page, its row open from the start.
// How a computer's tray comes and goes over the page is in `trayControls.dom.test.tsx`.
vi.mock('../../hooks/useIsMobile', async (importOriginal) => ({ ...(await importOriginal<typeof import('../../hooks/useIsMobile')>()), useIsMobile: () => true }))
const busySlots = new Set<string>()
vi.mock('../../store/chatSlice', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../store/chatSlice')>()),
  selectComposerBusy: (_s: unknown, slot: string | null) => !!slot && busySlots.has(slot),
}))
const launched: string[] = []
const cancelled: string[] = []
vi.mock('./flightLayer', () => ({
  launchFlight: ({ card }: { card: HTMLElement }) => {
    launched.push(card.dataset.cardId ?? '')
    return { cancel: () => { cancelled.push(card.dataset.cardId ?? '') } }
  },
}))

import DecisionTray from './DecisionTray'
import DecisionTrayMount from './DecisionTrayMount'
import { applyDecisionCardsFrame, type DecisionCard } from '../../api/decisionCards'
import { PREVIEW_DECISION_CARDS } from '../../utils/previewFlags'
import { store } from '../../store'
import { sseSlots } from '../../store/dashboardSlice'
import type { ChatSlot } from '../../types'
import { FLIGHT_MS, HOLD_MS, TRAY_LEAVES_AFTER_LANDING_MS, WITHDRAW_MS } from './constants'
import { DockReserve, LAST_WITHDRAW } from './dockReserve'
import { TRAY_SETTINGS_KEY } from './traySettings'
import { BUSY_SEND_MODE_LS_KEY } from '../../components/BusySendButton'

const SLOT = 'member-ada'

function card(over: Partial<DecisionCard> = {}): DecisionCard {
  return {
    card_id: 'a'.repeat(32),
    open_id: 'open-1',
    slot: SLOT,
    owner_kind: 'bot',
    owner_name: 'ada',
    kind: 'choose',
    title: 'Which page?',
    subtitle: 'Both pass the tests.',
    answers: [
      { id: 'a', label: 'Use A', send: 'Go with A' },
      { id: 'b', label: 'Use B', send: 'Go with B', recommended: true },
    ],
    has_later: true,
    later_send: 'Later, please',
    ...over,
  }
}

const second = (over: Partial<DecisionCard> = {}) =>
  card({ card_id: 'c'.repeat(32), title: 'Second card', answers: [{ id: 'x', label: 'Go', send: 'Go' }], has_later: false, ...over })

/** A list body as the gateway sends it, at version *seq* of run 1. */
function body(cards: DecisionCard[], seq: number) {
  return { epoch: 1, seq, cards }
}

function listing(cards: DecisionCard[], seq = 1) {
  get.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(body(cards, seq)))))
}

function refuseWith(code: string, status: number) {
  post.mockImplementation(() => Promise.resolve(new Response('{}', { status })))
  j.mockImplementation(async (r: Response) => {
    if (r.status >= 400) throw new ApiError(r.status, 'refused', JSON.stringify({ code }))
    return r.json()
  })
}

function Where() {
  return <span data-testid="where">{useLocation().pathname + useLocation().search}</span>
}

/** A page on screen with a leave guard: it answers *mayLeave* when a link asks to go. */
function GuardedPage({ mayLeave }: { mayLeave: () => boolean }) {
  useRegisterNavigationLeaveGuard(() => mayLeave())
  return null
}

function mount(mayLeave?: () => boolean) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const r = render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/schedule']}>
          <NavigationLeaveGuardProvider>
            {mayLeave && <GuardedPage mayLeave={mayLeave} />}
            <DecisionTray />
            <Where />
          </NavigationLeaveGuardProvider>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
  return { ...r, qc }
}

/** Open the card called *title* in the tray: the article that then holds its answers. */
async function openCard(title = 'Which page?') {
  fireEvent.click(await screen.findByRole('button', { name: title }))
  return screen.getByRole('article', { name: title })
}

/** The mask the row's content is drawn through: on the row or on the nearest box around it. */
function rowMaskImage(): string {
  for (let el: HTMLElement | null = screen.getByTestId('decision-tray-row'); el; el = el.parentElement) {
    const m = el.style.maskImage || el.style.getPropertyValue('mask-image')
    if (m) return m
  }
  return ''
}
const sentId = (i = 0) => (post.mock.calls[i][1] as { decision: { answer_id: string } }).decision.answer_id
const labels = () => screen.queryAllByRole('article').map(a => a.getAttribute('aria-label'))
const LEFT = HOLD_MS + 200
/** Lets a send that is answered at once settle, under fake timers. */
const settle = () => act(async () => { for (let i = 0; i < 20; i++) await vi.advanceTimersByTimeAsync(0) })
const NOT_SENT = 'Your answer was not sent. Check the connection or wait a moment, then press Send again.'
/** Holds every send open until the test answers it, in the order they went out. */
function holdSends() {
  const out: { ok: () => Promise<void>; fail: () => Promise<void> }[] = []
  post.mockImplementation(() => new Promise<Response>((ok, no) => {
    out.push({
      ok: () => act(async () => { ok(new Response('{}')) }),
      fail: () => act(async () => { no(new TypeError('Failed to fetch')) }),
    })
  }))
  return out
}
const noteOf = (title: string) => within(screen.getByRole('article', { name: title, hidden: true })).queryByTestId('decision-card-note')?.textContent

describe('DecisionTray', () => {
  beforeEach(() => {
    flags.clear()
    busySlots.clear()
    flagSave.landed = Promise.resolve()
    launched.length = 0
    cancelled.length = 0
    motion.reduced = true
    vi.resetAllMocks()
    // The row in the gateway's order, which these lists are written in; `trayControls.dom.test.tsx` reads the default one.
    localStorage.setItem(TRAY_SETTINGS_KEY, JSON.stringify({ newCards: 'last' }))
    j.mockImplementation((r: Response) => r.json())
    listing([])
    post.mockImplementation(() => Promise.resolve(new Response('{}')))
    memberThread.mockImplementation(() => Promise.resolve({ slot_key: SLOT, slug: 'ada', member: 'ada' }))
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('draws nothing and reads nothing while the preview is off', () => {
    listing([card()])
    mount()
    expect(screen.queryByTestId('decision-tray-area')).toBeNull()
    expect(get).not.toHaveBeenCalled()
  })

  it('reads the list only once the switch\'s save reached the gateway', async () => {
    let land!: () => void
    flagSave.landed = new Promise<void>(resolve => { land = resolve })
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount()
    await act(async () => { await Promise.resolve() })
    expect(get).not.toHaveBeenCalled()
    await act(async () => { land() })
    expect(await screen.findByRole('button', { name: 'Which page?' })).toBeInTheDocument()
    expect(get).toHaveBeenCalledWith('/api/decision-cards')
  })

  it('draws no tray while no card waits', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    mount()
    await waitFor(() => expect(get).toHaveBeenCalledWith('/api/decision-cards'))
    expect(screen.queryByTestId('decision-tray')).toBeNull()
  })

  it('holds every Bot\'s waiting cards in one row, in the gateway\'s order, with their count', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second({ slot: 'member-bob', owner_name: 'bob', title: 'Bob card' }), second({ card_id: 'd'.repeat(32), slot: 'member-cy', owner_name: 'cy', title: 'Cy card' })])
    mount()
    const region = await screen.findByRole('region', { name: 'Decisions waiting for you' })
    await within(region).findByRole('button', { name: 'Bob card' })
    expect(labels()).toEqual(['Which page?', 'Bob card', 'Cy card'])
    expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('3')
    expect(within(region).getByText('Decisions needed')).toBeInTheDocument()
    // The row's ends fade; no '+N' chip counts what is past them.
    expect(region.textContent).not.toMatch(/\+\d/)
  })

  it('fades the row\'s cut ends through a mask on the row, never a colour laid over it', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    await screen.findByRole('button', { name: 'Which page?' })
    // A colour laid over the row never matches a translucent plate; a mask shows the plate itself.
    expect(screen.queryByTestId('decision-tray-fade-l')).toBeNull()
    expect(screen.queryByTestId('decision-tray-fade-r')).toBeNull()
    expect(rowMaskImage()).toContain('var(--tray-fade-l)')
    expect(rowMaskImage()).toContain('var(--tray-fade-r)')
  })

  it('keeps the row\'s end fades while a card stands open over the row', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    await openCard()
    // The card stands lifted above the row: the ends stay faded under it, never cut hard.
    expect(rowMaskImage()).toContain('var(--tray-fade-l)')
    expect(rowMaskImage()).toContain('var(--tray-fade-r)')
  })

  it('draws its small text at 4.5:1: the count face and Minimize in text-muted, a chosen answer\'s Recommended in text-text', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    const region = await screen.findByRole('region', { name: 'Decisions waiting for you' })
    await within(region).findByText('Decisions needed')
    // muted-strong is 2.2:1 on the dark tray
    for (const el of [screen.getByTestId('decision-tray-count'), screen.getByTestId('decision-tray-minimize')]) {
      expect(el).toHaveClass('text-muted')
      expect(el.className).not.toMatch(/muted-strong/)
    }
    // text-muted is 4.43:1 on a chosen chip's tint in light mode, so the chosen one uses text-text
    const article = await openCard()
    const badge = () => within(article).getByText('Recommended')
    expect(within(article).getByRole('radio', { name: /Use B/ })).toHaveAttribute('aria-checked', 'true')
    expect(badge()).toHaveClass('text-text')
    fireEvent.click(within(article).getByRole('radio', { name: 'Use A' }))
    expect(badge()).toHaveClass('text-muted')
    expect(badge()).not.toHaveClass('text-text')
  })

  it('opens a card in place: its Bot, its question, the answers as one choice, then Ask in chat, Later and Send', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    const article = await openCard()
    expect(within(article).getByText('From ada')).toBeInTheDocument()
    expect(within(article).getByRole('heading', { name: 'Which page?' })).toBeInTheDocument()
    expect(within(article).getAllByText('Both pass the tests.').length).toBeGreaterThan(0)
    const answers = within(article).getByRole('radiogroup', { name: 'Which page?' })
    const radios = within(answers).getAllByRole('radio')
    expect(radios.map(b => b.textContent)).toEqual(['Use A', 'Use BRecommended'])
    expect(radios.map(b => b.getAttribute('aria-checked'))).toEqual(['false', 'true'])
    expect(within(article).getAllByRole('button').map(b => b.textContent)).toEqual(['Ask in chat', 'Later', 'Send'])
    // The count block names the Bot whose card is open.
    expect(within(screen.getByTestId('decision-tray-count')).getByText('In front')).toBeInTheDocument()
  })

  it('dims the page with the card, from clear on its first frame, never all at once', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    motion.reduced = false
    listing([card()])
    mount()
    await openCard()
    const scrim = screen.getByTestId('decision-tray-scrim')
    // The mock's dim comes in on the open's own time from its first frame: the frame that mounts it is clear.
    expect(scrim.style.opacity).not.toBe('')
    expect(Number(scrim.style.opacity)).toBeLessThan(0.5)
  })

  it.each([
    ['with Later: a divider sets Ask in chat apart from the two answers', true, ['Ask in chat'], ['Later', 'Send']],
    ['without Later: no divider, Ask in chat and Send', false, ['Ask in chat'], ['Send']],
  ])('the open card\u2019s actions, %s; no group holds more than two', async (_n, later, ask, answers) => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ has_later: later })])
    mount()
    const article = await openCard()
    const row = article.querySelector<HTMLElement>('[data-decision-actions]')!
    const group = row.querySelector<HTMLElement>('[data-decision-answers]')!
    const names = (els: Element[]) => els.filter(e => e.matches('button, [role=button]')).map(e => e.textContent)
    // The row's own controls (outside the answers group) and the group's.
    expect(names([...row.children].filter(e => e !== group))).toEqual(ask)
    expect(names([...group.children])).toEqual(answers)
    expect(group.querySelector('[data-decision-divider]') != null).toBe(later)
    for (const g of [[...row.children].filter(e => e !== group), [...group.children]]) expect(names(g).length).toBeLessThanOrEqual(2)
    // The two groups never part: the row does not wrap, the answers group does not shrink.
    expect(row.className).not.toMatch(/\bflex-wrap\b/)
    expect(group.className).toMatch(/\bflex-none\b/)
  })

  describe('its mark on the page, which lowers the sessions sidebar under an open card', () => {
    const marked = () => document.documentElement.hasAttribute('data-decision-card-open')
    beforeEach(() => { flags.add(PREVIEW_DECISION_CARDS); listing([card(), second()]) })

    it('is there from the open to the end of the close, across a switch, and at no other time', async () => {
      mount()
      const area = await screen.findByTestId('decision-tray-area')
      await screen.findByRole('button', { name: 'Which page?' })
      expect(marked()).toBe(false)
      expect(area).toHaveClass('z-[41]')
      await openCard()
      expect(marked()).toBe(true)
      expect(area).not.toHaveClass('z-[41]')
      await openCard('Second card')
      expect(marked()).toBe(true)
      fireEvent.keyDown(document, { key: 'Escape' })
      await waitFor(() => expect(marked()).toBe(false))
      expect(area).toHaveClass('z-[41]')
    })

    it('stays while the tray folds away with a card open, until the copy of that card has gone', async () => {
      motion.reduced = false
      mount()
      await openCard()
      const copies = () => document.querySelectorAll('[data-tray-face-out]').length
      fireEvent.click(screen.getByTestId('decision-tray-minimize'))
      expect(copies()).toBeGreaterThan(0)
      expect(marked()).toBe(true)
      await waitFor(() => expect(copies()).toBe(0), { timeout: 3000 })
      await waitFor(() => expect(marked()).toBe(false))
    })

    it('goes with the tray when it unmounts under an open card', async () => {
      const { unmount } = mount()
      await openCard()
      expect(marked()).toBe(true)
      unmount()
      expect(marked()).toBe(false)
    })

    it('goes when the preview is switched off under an open card', async () => {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const page = () => <Provider store={store}><QueryClientProvider client={qc}><MemoryRouter><DecisionTrayMount /></MemoryRouter></QueryClientProvider></Provider>
      const { rerender } = render(page())
      await openCard()
      expect(marked()).toBe(true)
      flags.clear()
      rerender(page())
      expect(marked()).toBe(false)
    })

    it('goes when Ask in chat leaves for another page', async () => {
      mount()
      const article = await openCard()
      expect(marked()).toBe(true)
      fireEvent.click(within(article).getByRole('button', { name: 'Ask in chat' }))
      await waitFor(() => expect(screen.getByTestId('where')).not.toHaveTextContent('/schedule'))
      await waitFor(() => expect(marked()).toBe(false))
    })

    it('goes once the last open card is answered', async () => {
      mount()
      const article = await openCard()
      expect(marked()).toBe(true)
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
      await waitFor(() => expect(marked()).toBe(false), { timeout: LEFT + 2000 })
    })
  })

  it('closes the open card on Escape and gives its place back', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount()
    await openCard()
    expect(screen.getByRole('radiogroup', { name: 'Which page?' })).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('radiogroup')).toBeNull())
    expect(screen.getByRole('button', { name: 'Which page?' })).toHaveAttribute('aria-expanded', 'false')
  })

  it('draws one title per card, fully opaque, at rest, open and after a switch', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    const shown = (title: string) => {
      const a = screen.getByRole('article', { name: title })
      return [...a.querySelectorAll<HTMLElement>('*')].filter(e => e.childElementCount === 0 && e.textContent === title && !e.classList.contains('opacity-0'))
    }
    const one = (title: string) => {
      const t = shown(title)
      expect(t).toHaveLength(1)
      expect(['', '1']).toContain(t[0].style.opacity)
    }
    await screen.findByRole('article', { name: 'Which page?' })
    one('Which page?')
    await openCard()
    one('Which page?')
    one('Second card')
    await openCard('Second card')
    one('Which page?')
    one('Second card')
  })

  it('sends the answer the owner picked, and nothing on the pick alone', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount()
    const article = await openCard()
    fireEvent.click(within(article).getByRole('radio', { name: 'Use A' }))
    expect(post).not.toHaveBeenCalled()
    fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(sentId()).toBe('a')
  })

  it('drops the pick when the card is replaced by a new question under the same id', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    const answers = [{ id: 'x', label: 'Go', send: 'Go' }, { id: 'y', label: 'Stop', send: 'Stop' }]
    listing([card({ answers, has_later: false, created_at: '2030-01-01T00:00:00Z' })])
    const { qc } = mount()
    const article = await openCard()
    fireEvent.click(within(article).getByRole('radio', { name: 'Stop' }))
    expect(within(article).getByRole('button', { name: 'Send' })).toBeEnabled()
    act(() => applyDecisionCardsFrame(qc, body([card({ answers, has_later: false, open_id: 'open-2', created_at: '2030-01-01T00:05:00Z' })], 2)))
    const now = screen.getByTestId('decision-card-open')
    await waitFor(() => expect(within(now).getByRole('radio', { name: 'Stop' })).toHaveAttribute('aria-checked', 'false'))
    expect(within(now).getByRole('button', { name: 'Send' })).toBeDisabled()
    expect(post).not.toHaveBeenCalled()
  })

  it('keeps the pick and what was said when a refused answer\'s card is back under a new open, and sends to that open', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    const created_at = '2030-01-01T00:00:00Z'
    listing([card({ created_at })])
    refuseWith('checkpoint_failed', 503)
    const { qc } = mount()
    const article = await openCard()
    fireEvent.click(within(article).getByRole('radio', { name: 'Use A' }))
    // Another subtitle only to see the list arrive.
    const back = card({ created_at, open_id: 'open-2', subtitle: 'Back again.' })
    fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
    await within(article).findByText(NOT_SENT)
    act(() => applyDecisionCardsFrame(qc, body([back], 3)))
    const now = screen.getByTestId('decision-card-open')
    await within(now).findByText('Back again.')
    expect(within(now).getByRole('radio', { name: 'Use A' })).toHaveAttribute('aria-checked', 'true')
    expect(within(now).getByText(NOT_SENT)).toBeInTheDocument()
    fireEvent.click(within(now).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    expect((post.mock.calls[1][1] as { decision: object }).decision).toMatchObject({ answer_id: 'a', open_id: 'open-2' })
  })

  const unpicked = [{ id: 'x', label: 'Delete', send: 'Delete' }, { id: 'y', label: 'Keep', send: 'Keep' }]

  it('opening a card puts focus on Send, or on its title while no answer is picked', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second({ answers: unpicked })])
    mount()
    const first = await openCard()
    await waitFor(() => expect(document.activeElement).toBe(within(first).getByRole('button', { name: 'Send' })))
    fireEvent.keyDown(document, { key: 'Escape' })
    const other = await openCard('Second card')
    // No focus ring on an answer that is not picked: it could read as chosen.
    const title = within(other).getByRole('heading', { name: 'Second card' })
    await waitFor(() => expect(document.activeElement).toBe(title))
    expect(title).toHaveAttribute('tabindex', '-1')
    expect(within(other).getByRole('radio', { name: 'Delete' })).toHaveAttribute('aria-checked', 'false')
  })

  it('one Tab from the focused title reaches the first answer', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ answers: unpicked, has_later: false })])
    mount()
    const article = await openCard()
    const title = within(article).getByRole('heading', { name: 'Which page?' })
    await waitFor(() => expect(document.activeElement).toBe(title))
    await userEvent.tab()
    expect(document.activeElement).toBe(within(article).getByRole('radio', { name: 'Delete' }))
  })

  it('Escape closes the card while its title holds focus', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ answers: unpicked })])
    mount()
    const article = await openCard()
    const title = within(article).getByRole('heading', { name: 'Which page?' })
    await waitFor(() => expect(document.activeElement).toBe(title))
    fireEvent.keyDown(title, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('radiogroup')).toBeNull())
    expect(screen.getByRole('button', { name: 'Which page?' })).toHaveAttribute('aria-expanded', 'false')
  })

  it('picks nothing for the person when no answer is recommended, and Send waits for a pick', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ answers: [{ id: 'x', label: 'Go', send: 'Go' }, { id: 'y', label: 'Stop', send: 'Stop' }], has_later: false })])
    mount()
    const article = await openCard()
    const radios = within(article).getAllByRole('radio')
    expect(radios.map(b => [b.textContent, b.getAttribute('aria-checked')])).toEqual([['Go', 'false'], ['Stop', 'false']])
    expect(within(article).queryByText('Recommended')).toBeNull()
    const send = within(article).getByRole('button', { name: 'Send' })
    expect(send).toBeDisabled()
    fireEvent.click(radios[1])
    expect(send).toBeEnabled()
    fireEvent.click(send)
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(sentId()).toBe('y')
  })

  it('gives the answer name its own line, apart from the Recommended badge', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount()
    const article = await openCard()
    const radio = within(article).getByRole('radio', { name: /^Use B\s*Recommended$/ })
    const name = within(radio).getByTestId('decision-answer-name')
    expect(name.textContent).toBe('Use B')
    expect(name.contains(within(radio).getByText('Recommended'))).toBe(false)
    expect(radio.className).toContain('flex-col')
    expect(name.className).toContain('line-clamp-2')
  })

  it('still draws and answers a stored card over today\'s limits', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    const long = 'A very long answer name from an older Bot'
    listing([card({ subtitle: 'background '.repeat(60), answers: [{ id: 'z', label: long, send: 'Go with it' }], has_later: false })])
    mount()
    const article = await openCard()
    expect(within(article).getByTestId('decision-answer-name').textContent).toBe(long)
    fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(sentId()).toBe('z')
  })

  it.each([
    ['cards', [card()]],
    ['no card', []],
  ])('says a held list did not refresh when a re-read fails, with %s held', async (_name, held) => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing(held as DecisionCard[])
    const { qc } = mount()
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(qc.getQueryData(['decision-cards'])).toBeDefined())
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    await act(async () => { await qc.invalidateQueries({ queryKey: ['decision-cards'] }) })
    expect(await screen.findByText('Your decision cards could not be refreshed. Reload the page to try again.')).toBeInTheDocument()
    expect(screen.queryAllByRole('article')).toHaveLength((held as DecisionCard[]).length)
    expect(screen.queryByText('Your decision cards could not be loaded. Reload the page to try again.')).toBeNull()
  })

  it('keeps the answers live while the card\'s own Bot is working, and steers as the owner\'s Send would', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    busySlots.add(SLOT)
    mount()
    const article = await openCard()
    expect(within(article).queryByTestId('decision-card-wait')).toBeNull()
    expect(within(article).getByRole('button', { name: 'Later' })).toBeEnabled()
    const send = within(article).getByRole('button', { name: 'Send' })
    expect(send).toBeEnabled()
    fireEvent.click(send)
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(post.mock.calls[0][1]).toMatchObject({ origin: 'decision_card', steer: true })
    // The card flies away as any answered card does.
    await waitFor(() => expect(screen.queryByRole('article', { name: 'Which page?' })).toBeNull(), { timeout: LEFT })
  })

  it('queues the answer when the owner\'s busy Send on that chat queues', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    busySlots.add(SLOT)
    localStorage.setItem(`${BUSY_SEND_MODE_LS_KEY}:${SLOT}`, 'queue')
    onTestFinished(() => localStorage.removeItem(`${BUSY_SEND_MODE_LS_KEY}:${SLOT}`))
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(post.mock.calls[0][1]).not.toHaveProperty('steer')
  })

  it('steers too when only the slot list says the Bot\'s turn runs, for a chat nobody has open', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    act(() => { store.dispatch(sseSlots([{ key: SLOT, messages: 1, running: true } as ChatSlot])) })
    try {
      mount()
      const article = await openCard()
      expect(within(article).queryByTestId('decision-card-wait')).toBeNull()
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
      await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
      expect(post.mock.calls[0][1]).toMatchObject({ steer: true })
    } finally {
      act(() => { store.dispatch(sseSlots([])) })
    }
  })

  it('picks the only answer of a one-answer card, so Send works from the start', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ answers: [{ id: 'run', label: 'Run it', send: 'Run the cleanup now' }], has_later: false })])
    mount()
    const article = await openCard()
    expect(within(article).getByRole('radio', { name: 'Run it' })).toHaveAttribute('aria-checked', 'true')
    const send = within(article).getByRole('button', { name: 'Send' })
    expect(send).toBeEnabled()
    fireEvent.click(send)
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(sentId()).toBe('run')
  })

  it('says the list could not be read instead of looking like no card waits', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    get.mockImplementation(() => Promise.resolve(new Response('{}', { status: 503 })))
    j.mockImplementation(async (r: Response) => {
      if (r.status >= 400) throw new ApiError(r.status, 'unavailable', JSON.stringify({ code: 'store_unavailable' }))
      return r.json()
    })
    mount()
    expect(await screen.findByText('Your decision cards could not be loaded. Reload the page to try again.')).toBeInTheDocument()
    expect(screen.queryByRole('article')).toBeNull()
  })

  it('answers into the card\'s own chat with the card and answer ids, from a page that is not that chat', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(post).toHaveBeenCalledWith('/api/chat?ws=1', {
      slot: SLOT,
      message: '',
      origin: 'decision_card',
      decision: { card_id: 'a'.repeat(32), answer_id: 'b', open_id: 'open-1' },
      meta: { sendId: expect.any(String) },
    }))
    expect(screen.getByTestId('where')).toHaveTextContent('/schedule')
  })

  it('opens the Bot\'s thread and sends once more when the gateway does not hold it yet', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    let n = 0
    post.mockImplementation(() => Promise.resolve(new Response('{}', { status: n++ === 0 ? 403 : 200 })))
    j.mockImplementation(async (r: Response) => {
      if (r.status >= 400) throw new ApiError(r.status, 'refused', JSON.stringify({ code: 'card_target_invalid' }))
      return r.json()
    })
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    expect(memberThread).toHaveBeenCalledWith('ada')
    expect(screen.queryByText('Your answer was not sent. Check the connection or wait a moment, then press Send again.')).toBeNull()
  })

  it('takes the person to the card\'s chat for Ask in chat', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Ask in chat' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/members?member=ada')
    expect(post).not.toHaveBeenCalled()
  })

  it('asks the page on screen before Ask in chat leaves it, and stays when it refuses', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount(() => false)
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Ask in chat' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/schedule')
    expect(screen.getByRole('article', { name: 'Which page?' })).toBeInTheDocument()
  })

  it('sends the later answer id for Later', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Later' }))
    await waitFor(() => expect(post).toHaveBeenCalled())
    expect(sentId()).toBe('later')
  })

  it.each([
    ['decision_card_not_found', 404, 'The Bot withdrew this card, or it expired. Ask the Bot in its chat if you still need it.'],
    ['decision_card_answered', 409, "This card was already answered. Find its answer in the Bot's chat."],
    ['decision_card_answering', 409, 'This card is being answered somewhere else. If that answer does not go out, the card comes back here.'],
  ])('says what happened when the gateway refuses with %s, after the card left', async (code, status, text) => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    refuseWith(code, status)
    mount()
    const press = within(await openCard()).getByRole('button', { name: 'Send' })
    listing([second()])
    fireEvent.click(press)
    expect(await screen.findByText(text)).toBeInTheDocument()
    await waitFor(() => expect(labels()).toEqual(['Second card']))
  })

  it('says Sending at the press, and Sent only once the gateway took the answer', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const sends = holdSends()
    mount()
    const article = await openCard()
    fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
    const busy = await within(article).findByRole('button', { name: 'Sending…' })
    expect(busy).toHaveAttribute('aria-disabled', 'true')
    expect(within(article).getByRole('button', { name: 'Later' })).toBeDisabled()
    // The answer cannot be changed or sent again while it is on its way.
    fireEvent.click(within(article).getByRole('radio', { name: /Use A/ }))
    expect(within(article).getByRole('radio', { name: /Use B/ })).toBeChecked()
    fireEvent.click(busy)
    expect(article).toHaveAttribute('data-stage', 'open')
    expect(screen.queryByTestId('decision-done-face')).toBeNull()
    expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sending…')
    expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('2')
    await sends[0].ok()
    expect(await screen.findByTestId('decision-done-face')).toHaveTextContent('Sent to ada')
    // Going, it never turns back into a card that asks for a press.
    expect(within(article).queryByText('Send')).toBeNull()
    expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sent to ada. 1 still waiting.')
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('leaves a card whose send failed as it was: open, in its place, its pick kept, answerable again', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const sends = holdSends()
    mount()
    const article = await openCard()
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    fireEvent.click(within(article).getByRole('radio', { name: /Use A/ }))
    fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(sends).toHaveLength(1))
    await sends[0].fail()
    // Said once, in the card itself: open, it covers the line over the tray.
    expect(await within(article).findByText(NOT_SENT)).toBeInTheDocument()
    expect(screen.getAllByText(NOT_SENT)).toHaveLength(1)
    expect(labels()).toEqual(['Which page?', 'Second card'])
    expect(article).toHaveAttribute('data-stage', 'open')
    expect(within(article).getByRole('radio', { name: /Use A/ })).toBeChecked()
    expect(screen.queryByTestId('decision-done-face')).toBeNull()
    expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('2')
    fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(sends).toHaveLength(2))
  })

  it('a card closed and opened again keeps the answer that was pressed, on its way and after its send failed', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const sends = holdSends()
    mount()
    const article = await openCard()
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    // Not the recommended one.
    fireEvent.click(within(article).getByRole('radio', { name: /Use A/ }))
    fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(sends).toHaveLength(1))
    await openCard('Second card')
    const again = await openCard()
    expect(within(again).getByRole('radio', { name: /Use A/ })).toBeChecked()
    await openCard('Second card')
    await sends[0].fail()
    const after = await openCard()
    expect(within(after).getByRole('radio', { name: /Use A/ })).toBeChecked()
    fireEvent.click(within(after).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(sends).toHaveLength(2))
    expect(sentId(1)).toBe('a')
  })

  it('says Sending on Later too, when Later was pressed', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    holdSends()
    mount()
    const article = await openCard()
    fireEvent.click(within(article).getByRole('button', { name: 'Later' }))
    expect(await within(article).findByRole('button', { name: 'Sending…' })).toHaveAttribute('title', 'Later, please')
    expect(within(article).getByRole('button', { name: 'Send' })).toBeDisabled()
  })

  it('a second card pressed while the first is on its way says Sending, not Sent, until its own send is in', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const sends = holdSends()
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Send' }))
    const next = await openCard('Second card')
    // The first one closed: its small card says where its answer is.
    expect(noteOf('Which page?')).toBe('Sending…')
    fireEvent.click(within(next).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(sends).toHaveLength(1))
    expect(await within(next).findByRole('button', { name: 'Sending…' })).toBeInTheDocument()
    await sends[0].ok()
    await waitFor(() => expect(sends).toHaveLength(2))
    // Only the first is in.
    expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sent to ada.')
    expect(next).toHaveAttribute('data-stage', 'open')
    expect(screen.queryByTestId('decision-done-face')).toBeNull()
    await sends[1].ok()
    expect(await screen.findByTestId('decision-done-face')).toHaveTextContent('Sent to ada')
  })

  it('two cards whose sends both fail keep their places and their order', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second(), second({ card_id: 'd'.repeat(32), title: 'Third card' })])
    const sends = holdSends()
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Send' }))
    fireEvent.click(within(await openCard('Second card')).getByRole('button', { name: 'Send' }))
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    await waitFor(() => expect(sends).toHaveLength(1))
    const all = ['Which page?', 'Second card', 'Third card']
    await waitFor(() => expect(noteOf('Second card')).toBe('Sending…'))
    expect(noteOf('Which page?')).toBe('Sending…')
    expect(labels()).toEqual(all)
    await sends[0].fail()
    await waitFor(() => expect(sends).toHaveLength(2))
    expect(noteOf('Which page?')).toBeUndefined()
    expect(noteOf('Second card')).toBe('Sending…')
    expect(labels()).toEqual(all)
    await sends[1].fail()
    await waitFor(() => expect(noteOf('Second card')).toBeUndefined())
    expect(labels()).toEqual(all)
  })

  it.each([[false], [true]])('a card closed while its answer was on its way says where it went, then leaves without a flight (reduced motion: %s)', async (reduced) => {
    flags.add(PREVIEW_DECISION_CARDS)
    motion.reduced = reduced
    listing([card(), second()])
    const sends = holdSends()
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(sends).toHaveLength(1))
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Which page?' })).toHaveAccessibleDescription('Sending…'))
    await sends[0].ok()
    await waitFor(() => expect(noteOf('Which page?')).toBe('Sent to ada'))
    expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sent to ada. 1 still waiting.')
    expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('1')
    await waitFor(() => expect(screen.queryByRole('article', { name: 'Which page?', hidden: true })).toBeNull(), { timeout: 3000 })
    expect(launched).toEqual([])
  })

  it.each([
    ['checkpoint_failed', 503, 'Your answer was not sent. Check the connection or wait a moment, then press Send again.'],
    ['card_send_slot_busy', 409, 'Your answer was not sent. Check the connection or wait a moment, then press Send again.'],
  ])('puts the card back with its reason for %s', async (code, status, text) => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    refuseWith(code, status)
    mount()
    const press = within(await openCard()).getByRole('button', { name: 'Send' })
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    fireEvent.click(press)
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByRole('article', { name: 'Which page?' })).toHaveAttribute('data-stage', 'open')
  })

  it('keeps a card gone that a newer frame removed when the send then fails', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()], 5)
    const sends = holdSends()
    const { qc } = mount()
    const press = within(await openCard()).getByRole('button', { name: 'Send' })
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    fireEvent.click(press)
    act(() => applyDecisionCardsFrame(qc, body([], 6)))
    // It stays until its own send says what became of it.
    expect(screen.getByRole('article', { name: 'Which page?' })).toBeInTheDocument()
    await waitFor(() => expect(sends).toHaveLength(1))
    await sends[0].fail()
    await waitFor(() => expect(qc.isFetching({ queryKey: ['decision-cards'] })).toBe(0))
    await waitFor(() => expect(screen.queryByRole('article', { name: 'Which page?' })).toBeNull(), { timeout: LEFT })
  })

  it('sends one answer for a double press, and each card\'s answer on its own, in the order pressed', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const answered: Array<() => void> = []
    post.mockImplementation(() => new Promise<Response>(ok => { answered.push(() => ok(new Response('{}'))) }))
    mount()
    const a = within(await openCard()).getByRole('button', { name: 'Send' })
    fireEvent.click(a)
    fireEvent.click(a)
    const next = await openCard('Second card')
    fireEvent.click(within(next).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(sentId(0)).toBe('b')
    await act(async () => { answered[0]() })
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    expect(sentId(1)).toBe('x')
    expect((post.mock.calls[1][1] as { decision: { card_id: string } }).decision.card_id).toBe('c'.repeat(32))
  })

  it('opens the Bot\'s page on the card as it opens, read ahead of it once, and renders no element its markup, script or widget block names', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ has_body: true })])
    get.mockImplementation((url: string) => Promise.resolve(new Response(JSON.stringify(
      url.includes('/frame')
        ? { html: '<p>Plan <b>B</b></p><script>window.__pwned = 1</script><img src=x onerror="window.__pwned = 2"><iframe src="https://example.com"></iframe>\n\n<mcwidget title="W">\n<p>w</p><script>window.__pwned = 3</script>\n</mcwidget>\n' }
        : body([card({ has_body: true })], 1),
    ))))
    mount()
    // Read as the card arrives, so it opens at its full height.
    await waitFor(() => expect(get.mock.calls.some(c => (c[0] as string).includes('/frame'))).toBe(true))
    await act(async () => { await new Promise(done => setTimeout(done, 0)) })
    const article = await openCard()
    const page = within(article).getByTestId('decision-card-page')
    expect(within(page).getByText(/Plan/)).toBeInTheDocument()
    expect(page.querySelector('script, iframe, img, [onerror]')).toBeNull()
    expect(page.textContent).toContain('window.__pwned = 3')
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
    // Short: nothing is folded, so there is nothing to unfold.
    expect(within(article).queryByRole('button', { name: 'Show all' })).toBeNull()
    // The page asked for is this open's: one the Bot opened again under the id is another.
    expect(get.mock.calls.map(c => c[0]).filter((u: string) => u.includes('/frame'))).toEqual([
      `/api/decision-cards/${'a'.repeat(32)}/frame?open=open-1`,
    ])
  })

  it('draws a card\'s picture with no page to read, and says so when it cannot draw one', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([
      card({ chart: { type: 'checks', rows: [{ name: 'License scan', state: 'bad', note: 'no file' }] } }),
      second({ chart: { type: 'later-kind' } as never }),
    ])
    mount()
    const article = await openCard()
    expect(within(article).getByText('License scan').textContent).toContain('Failed')
    expect(get.mock.calls.some(c => (c[0] as string).includes('/frame'))).toBe(false)
    const other = await openCard('Second card')
    expect(within(other).getByText("Reload the page to see this card's checks and numbers.")).toBeInTheDocument()
    expect(within(other).queryByText(/details could not be loaded/)).toBeNull()
  })

  // One function applies every list update (`applyDecisionCards`): the newest
  // `(epoch, seq)` wins, whichever way it came.
  it.each([
    ['a read that answers after a newer frame', 'read-after-frame'],
    ['a frame older than the read the tab holds', 'frame-after-read'],
  ])('keeps the newer list against %s', async (_name, order) => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing(order === 'frame-after-read' ? [card(), second()] : [card()], 5)
    const late: Array<(r: Response) => void> = []
    const { qc } = mount()
    await screen.findByRole('button', { name: 'Which page?' })
    if (order === 'read-after-frame') {
      get.mockImplementation(() => new Promise<Response>(ok => { late.push(ok) }))
      void qc.invalidateQueries({ queryKey: ['decision-cards'] })
      await waitFor(() => expect(late).toHaveLength(1))
      act(() => applyDecisionCardsFrame(qc, body([card(), second()], 7)))
      await waitFor(() => expect(labels()).toEqual(['Which page?', 'Second card']))
      await act(async () => { late[0](new Response(JSON.stringify(body([card()], 6)))) })
    } else {
      act(() => applyDecisionCardsFrame(qc, body([card()], 4)))
    }
    await waitFor(() => expect(qc.isFetching({ queryKey: ['decision-cards'] })).toBe(0))
    expect(labels()).toEqual(['Which page?', 'Second card'])
  })

  it('takes a newer run of the gateway even at a lower seq', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()], 40)
    const { qc } = mount()
    await screen.findByRole('button', { name: 'Which page?' })
    act(() => applyDecisionCardsFrame(qc, { epoch: 2, seq: 1, cards: [] }))
    await waitFor(() => expect(screen.queryByTestId('decision-tray')).toBeNull())
  })

  it('takes the list a decision_cards_changed frame carries', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    const { qc } = mount()
    await waitFor(() => expect(get).toHaveBeenCalled())
    act(() => applyDecisionCardsFrame(qc, body([card()], 2)))
    expect(await screen.findByRole('button', { name: 'Which page?' })).toBeInTheDocument()
    act(() => applyDecisionCardsFrame(qc, body([], 3)))
    await waitFor(() => expect(screen.queryByTestId('decision-tray')).toBeNull())
  })

  it('draws the line over the tray as wide as the tray, and at full width over the pill', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    const width = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) {
      return this.dataset.testid === 'decision-tray' ? 906 : 0
    })
    onTestFinished(() => { width.mockRestore(); localStorage.removeItem('kirocrew.decisionTray.minimized') })
    listing([card()])
    const { qc } = mount()
    await screen.findByRole('button', { name: 'Which page?' })
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    await act(async () => { await qc.invalidateQueries({ queryKey: ['decision-cards'] }) })
    await screen.findByText(/Your decision cards could not be refreshed/)
    expect(screen.getByTestId('decision-tray-notices').style.width).toBe('906px')
    fireEvent.click(screen.getByRole('button', { name: 'Minimize decisions' }))
    expect(screen.getByTestId('decision-tray-notices').style.width).toBe('')
  })

  it('minimizes in place to a pill with the count, and opens again from it', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Minimize decisions' }))
    const pill = screen.getByRole('button', { name: 'Show decisions (2 waiting)' })
    expect(pill).toHaveTextContent('2')
    expect(screen.queryByRole('article')).toBeNull()
    fireEvent.click(pill)
    expect(await screen.findByRole('button', { name: 'Which page?' })).toBeInTheDocument()
    localStorage.removeItem('kirocrew.decisionTray.minimized')
  })

  it('keeps keyboard focus on the toggle that replaces the one pressed, both ways', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    const min = await screen.findByRole('button', { name: 'Minimize decisions' })
    min.focus()
    fireEvent.click(min)
    const pill = screen.getByRole('button', { name: 'Show decisions (2 waiting)' })
    expect(document.activeElement).toBe(pill)
    fireEvent.click(pill)
    expect(document.activeElement).toBe(await screen.findByRole('button', { name: 'Minimize decisions' }))
    localStorage.removeItem('kirocrew.decisionTray.minimized')
  })

  it('minimized while a card is open, it opens again with that card at rest, its open face gone', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    await openCard()
    fireEvent.click(screen.getByRole('button', { name: 'Minimize decisions' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Show decisions (2 waiting)' }))
    expect(await screen.findByRole('button', { name: 'Which page?' })).toHaveAttribute('aria-expanded', 'false')
    // The close that minimizing cut short leaves no open face behind on the resting card.
    expect(screen.queryByRole('radiogroup')).toBeNull()
    expect(document.querySelector('[data-testid=decision-card-open]')).toBeNull()
    localStorage.removeItem('kirocrew.decisionTray.minimized')
  })

  it.each([
    ['unfolds out of the pill', '1', 'Show decisions (1 waiting)', 46, 140],
    ['folds into the pill', '0', 'Minimize decisions', 140, 46],
  ] as const)('%s over frames, its plate on the room\'s top on every one, never over the page above', async (_n, min0, press, h0, h1) => {
    flags.add(PREVIEW_DECISION_CARDS)
    motion.reduced = false
    localStorage.setItem('kirocrew.decisionTray.minimized', min0)
    // The page's layout, as far as the fold reads it: the pill's box and the tray's, and the room's height.
    const PILL = { w: 66, h: 32 }, TRAY = { w: 308, h: 126 }
    const sizeOf = (el: HTMLElement) => (el.querySelector('[data-testid=decision-tray-pill]') ? PILL : TRAY)
    const ow = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')!
    const oh = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')!
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, get(this: HTMLElement) { return this.dataset.testid === 'decision-tray' ? sizeOf(this).w : 0 } })
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get(this: HTMLElement) { return this.dataset.testid === 'decision-tray' ? sizeOf(this).h : 0 } })
    const observed: { cb: ResizeObserverCallback; el: Element }[] = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: ResizeObserverCallback) {}
      observe(el: Element) { observed.push({ cb: this.cb, el }) }
      unobserve() {}
      disconnect() {}
    })
    try {
      listing([card()])
      mount()
      const toggle = await screen.findByRole('button', { name: press })
      vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
      const room = screen.getByTestId('decision-tray-room'), area = screen.getByTestId('decision-tray-area')
      const resized = (h: number) => act(() => {
        for (const o of observed) if (o.el === room) o.cb([{ borderBoxSize: [{ blockSize: h }] } as unknown as ResizeObserverEntry], {} as ResizeObserver)
      })
      resized(h0)
      fireEvent.click(toggle)
      resized(h1)
      const plate = () => screen.getByTestId('decision-tray').querySelector<HTMLElement>('[data-tray-plate]')!
      const from = h0 === 46 ? PILL : TRAY, to = h1 === 46 ? PILL : TRAY
      // The first frame drawn after the press is the box it folds from: the new size never shows at once.
      expect(parseFloat(plate().style.height)).toBeCloseTo(from.h, 1)
      expect(parseFloat(plate().style.width)).toBeCloseTo(from.w, 1)
      const heights: number[] = []
      for (let i = 0; i < 40 && plate().style.height; i++) {
        // The plate's top is the room's top (the tray stands 14 px over the area's bottom edge): it
        // covers nothing above the room and leaves no room it does not fill.
        const ph = parseFloat(plate().style.height), rh = parseFloat(area.style.height)
        expect(ph + 14).toBeCloseTo(rh, 1)
        heights.push(ph)
        act(() => { vi.advanceTimersByTime(16) })
      }
      expect(heights.length).toBeGreaterThanOrEqual(15)
      for (let i = 1; i < heights.length; i++) expect(Math.abs(heights[i] - heights[i - 1])).toBeLessThan(Math.abs(to.h - from.h) / 5)
      // Once it has folded, the plate is the tray's own box again.
      expect(plate().style.height).toBe('')
    } finally {
      vi.useRealTimers()
      vi.unstubAllGlobals()
      Object.defineProperty(HTMLElement.prototype, 'offsetWidth', ow)
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', oh)
      localStorage.removeItem('kirocrew.decisionTray.minimized')
    }
  })

  it.each([
    ['unfolds out of the pill', '1', 'Show decisions (1 waiting)', 46, 140],
    ['folds into the pill', '0', 'Minimize decisions', 140, 46],
  ] as const)('%s with a face shown in its plate on every frame, the old one fading as the new one comes', async (_n, min0, press, h0, h1) => {
    flags.add(PREVIEW_DECISION_CARDS)
    motion.reduced = false
    localStorage.setItem('kirocrew.decisionTray.minimized', min0)
    const PILL = { w: 66, h: 32 }, TRAY = { w: 308, h: 126 }
    const sizeOf = (el: HTMLElement) => (el.querySelector('[data-testid=decision-tray-pill]') ? PILL : TRAY)
    const ow = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')!
    const oh = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')!
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, get(this: HTMLElement) { return this.dataset.testid === 'decision-tray' ? sizeOf(this).w : 0 } })
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get(this: HTMLElement) { return this.dataset.testid === 'decision-tray' ? sizeOf(this).h : 0 } })
    const observed: { cb: ResizeObserverCallback; el: Element }[] = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: ResizeObserverCallback) {}
      observe(el: Element) { observed.push({ cb: this.cb, el }) }
      unobserve() {}
      disconnect() {}
    })
    try {
      listing([card()])
      mount()
      const toggle = await screen.findByRole('button', { name: press })
      vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
      const room = screen.getByTestId('decision-tray-room')
      const resized = (h: number) => act(() => {
        for (const o of observed) if (o.el === room) o.cb([{ borderBoxSize: [{ blockSize: h }] } as unknown as ResizeObserverEntry], {} as ResizeObserver)
      })
      const tray = () => screen.getByTestId('decision-tray')
      const plate = () => tray().querySelector<HTMLElement>('[data-tray-plate]')!
      // What of a face the plate shows: the most opaque of the face it shows now and the one it leaves.
      const shown = () => Math.max(0, ...[...tray().querySelectorAll<HTMLElement>('[data-tray-face],[data-tray-face-out]')].map(e => (e.style.opacity === '' ? 1 : parseFloat(e.style.opacity))))
      resized(h0)
      const seen = [shown()]
      fireEvent.click(toggle)
      resized(h1)
      for (let i = 0; i < 40 && plate().style.height; i++) {
        seen.push(shown())
        // The face it leaves is a still copy: no second row, pill or toggle anyone can find.
        expect(screen.getAllByRole('button', { name: /Show decisions|Minimize decisions/ })).toHaveLength(1)
        act(() => { vi.advanceTimersByTime(16) })
      }
      seen.push(shown())
      expect(seen.length).toBeGreaterThanOrEqual(15)
      const steps = seen.slice(1).map((o, i) => Math.abs(o - seen[i]))
      const empty = seen.filter(o => o < 0.1).length
      expect({ worstStep: Math.max(...steps) <= 0.35 ? 'ok' : seen.map(o => o.toFixed(2)).join(' '), emptyFrames: empty <= 2 ? 'ok' : empty })
        .toEqual({ worstStep: 'ok', emptyFrames: 'ok' })
      // Once it has folded, nothing of the face it left stays.
      expect(tray().querySelector('[data-tray-face-out]')).toBeNull()
    } finally {
      vi.useRealTimers()
      vi.unstubAllGlobals()
      Object.defineProperty(HTMLElement.prototype, 'offsetWidth', ow)
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', oh)
      localStorage.removeItem('kirocrew.decisionTray.minimized')
    }
  })

  describe('an open face drawn ahead of the press', () => {
    /** The faces in the tray, shown or drawn ahead unseen. */
    const drawn = () => [...document.querySelectorAll('[data-testid=decision-tray] .origin-bottom-left')]

    it('goes with its card, answered or withdrawn', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing([card(), second({ answers: [{ id: 'x', label: 'Go now', send: 'Go' }] })], 1)
      const { qc } = mount()
      await waitFor(() => expect(drawn()).toHaveLength(2), { timeout: 5000 })
      expect(screen.queryAllByTestId('decision-card-open')).toHaveLength(0)
      await act(async () => { applyDecisionCardsFrame(qc, body([card()], 2)) })
      await waitFor(() => expect(screen.queryByText('Go now')).toBeNull(), { timeout: 5000 })
      const article = await openCard()
      listing([], 3)
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
      await waitFor(() => expect(screen.queryByText('Use A')).toBeNull(), { timeout: 5000 })
      expect(drawn()).toEqual([])
    })

    it('names the answers by its own question once a card before it left the row', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      const three = [card(), second(), second({ card_id: 'f'.repeat(32), title: 'Third card' })]
      listing(three, 1)
      const { qc } = mount()
      await waitFor(() => expect(drawn()).toHaveLength(3), { timeout: 5000 })
      await act(async () => { applyDecisionCardsFrame(qc, body(three.slice(1), 2)) })
      await waitFor(() => expect(screen.getAllByTestId('decision-card-slot')).toHaveLength(2), { timeout: WITHDRAW_MS * 10 })
      fireEvent.click(screen.getByRole('button', { name: 'Third card' }))
      const group = within(await screen.findByTestId('decision-card-open')).getByRole('radiogroup')
      expect(group).toHaveAccessibleName('Third card')
      const ids = [...document.querySelectorAll('[data-testid=decision-tray] h3')].map(e => e.id)
      expect(new Set(ids).size).toBe(ids.length)
    })

    it('comes one card at a time, with ten cards waiting', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing(Array.from({ length: 10 }, (_, i) => card({ card_id: String(i).repeat(32), title: `Card ${i}` })))
      mount()
      await screen.findByRole('button', { name: 'Card 9' })
      const seen: number[] = []
      const mo = new MutationObserver(() => { seen.push(drawn().length) })
      mo.observe(screen.getByTestId('decision-tray'), { childList: true, subtree: true })
      await waitFor(() => expect(drawn()).toHaveLength(10), { timeout: 8000 })
      mo.disconnect()
      expect([...new Set(seen)]).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
    }, 15_000)
  })

  describe('a card leaving without an answer from here', () => {
    it('does not fly: it shrinks away, the count drops as it starts, and the tray says it once', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card(), second()], 1)
      const { qc } = mount()
      await screen.findByRole('button', { name: 'Second card' })
      await act(async () => { applyDecisionCardsFrame(qc, body([second()], 2)) })
      expect(await screen.findByText('ada withdrew “Which page?”, or it was answered elsewhere.')).toBeInTheDocument()
      // Still in the row while it goes (hidden from assistive tech), no longer counted,
      // and nothing flies.
      expect(screen.getAllByTestId('decision-card-slot').map(e => e.getAttribute('data-gone'))).toEqual(['true', null])
      expect(labels()).toEqual(['Second card'])
      expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('1')
      expect(screen.queryByTestId('decision-done-face')).toBeNull()
      await waitFor(() => expect(screen.getAllByTestId('decision-card-slot')).toHaveLength(1), { timeout: WITHDRAW_MS * 10 })
      expect(launched).toEqual([])
    })

    it('says an expired card expired', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing([card({ expires_at: '2000-01-01T00:00:00Z' }), second()], 1)
      const { qc } = mount()
      await screen.findByRole('button', { name: 'Second card' })
      await act(async () => { applyDecisionCardsFrame(qc, body([second()], 2)) })
      expect(await screen.findByText('“Which page?” from ada expired.')).toBeInTheDocument()
      await waitFor(() => expect(labels()).toEqual(['Second card']))
    })

    it('closes the open card it took away without flying it, and keeps the 1 on the last card', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card()], 1)
      const { qc } = mount()
      await openCard()
      await act(async () => { applyDecisionCardsFrame(qc, body([], 2)) })
      await screen.findByText('ada withdrew “Which page?”, or it was answered elsewhere.')
      expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('1')
      await waitFor(() => expect(screen.queryByTestId('decision-tray')).toBeNull(), { timeout: WITHDRAW_MS * 10 })
      expect(launched).toEqual([])
      expect(screen.queryByText('All answered')).toBeNull()
    })

    it('starts closing the tray\'s room as its last card starts to leave, on that leave\'s clock', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      const leave = vi.spyOn(DockReserve.prototype, 'leave')
      listing([card()], 1)
      const { qc } = mount()
      await screen.findByRole('button', { name: 'Which page?' })
      await act(async () => { applyDecisionCardsFrame(qc, body([], 2)) })
      const art = within(screen.getByTestId('decision-card-slot')).getByTestId('decision-card')
      await waitFor(() => expect(art.dataset.leaving).toBe('1'), { timeout: WITHDRAW_MS * 10, interval: 5 })
      // The tray is still there, fading with its card: its room is already on its way, not held until it has gone.
      expect(screen.getByTestId('decision-tray')).toBeInTheDocument()
      expect(leave).toHaveBeenCalledWith(expect.any(Number), LAST_WITHDRAW)
      await waitFor(() => expect(screen.queryByTestId('decision-tray')).toBeNull(), { timeout: WITHDRAW_MS * 10 })
      leave.mockRestore()
    })

    it('closes the open card it took away to its small card, collapses it sideways, and it does not come back', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card(), second()], 1)
      const { qc } = mount()
      await openCard()
      await act(async () => { applyDecisionCardsFrame(qc, body([second()], 2)) })
      await screen.findByText('ada withdrew “Which page?”, or it was answered elsewhere.')
      const slot = screen.getAllByTestId('decision-card-slot').find(e => e.getAttribute('data-gone'))!
      const art = within(slot).getByTestId('decision-card')
      expect(art.getAttribute('data-stage')).toBe('rest')
      // Its close lands it in its small card first (its title scales back on the way, as every close's does).
      await waitFor(() => expect(art.style.position).toBe(''), { timeout: WITHDRAW_MS * 10, interval: 5 })
      // Then it leaves sideways: its frame narrows, nothing of it is ever scaled.
      const scaled: string[] = []
      const mo = new MutationObserver(() => { for (const e of [art, ...art.querySelectorAll<HTMLElement>('*')]) if (/scale\(0|scale\(1\.0*[1-9]/.test(e.style.transform) && e.dataset.testid !== 'decision-card-open') scaled.push(e.style.transform) })
      mo.observe(art, { attributes: true, subtree: true, attributeFilter: ['style'] })
      await waitFor(() => expect(art.dataset.leaving).toBe('1'), { timeout: WITHDRAW_MS * 10 })
      await waitFor(() => expect(screen.getAllByTestId('decision-card-slot')).toHaveLength(1), { timeout: WITHDRAW_MS * 10 })
      mo.disconnect()
      expect(scaled).toEqual([])
      await waitFor(() => expect(screen.getAllByTestId('decision-card-slot')).toHaveLength(1), { timeout: WITHDRAW_MS * 10 })
      await act(async () => { applyDecisionCardsFrame(qc, body([second()], 3)) })
      expect(labels()).toEqual(['Second card'])
    })

    it('puts a card back to rest when the list holds it again while it leaves', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card(), second()], 1)
      const { qc } = mount()
      await screen.findByRole('button', { name: 'Second card' })
      await act(async () => { applyDecisionCardsFrame(qc, body([second()], 2)) })
      await screen.findByText('ada withdrew “Which page?”, or it was answered elsewhere.')
      await act(async () => { applyDecisionCardsFrame(qc, body([card(), second()], 3)) })
      await waitFor(() => expect(screen.getAllByTestId('decision-card-slot').map(e => e.getAttribute('data-gone'))).toEqual([null, null]))
      const article = screen.getByRole('article', { name: 'Which page?' })
      expect(article.style.opacity).toBe('')
      expect(article.style.position).toBe('')
      expect(labels()).toEqual(['Which page?', 'Second card'])
    })

    it('hands focus to the card now in its place when a focused card is taken away', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing([card(), second()], 1)
      const { qc } = mount()
      const opener = await screen.findByRole('button', { name: 'Which page?' })
      act(() => { opener.focus() })
      await act(async () => { applyDecisionCardsFrame(qc, body([second()], 2)) })
      await screen.findByText('ada withdrew “Which page?”, or it was answered elsewhere.')
      expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Second card' }))
    })

    it('hands focus on when the open card that held it is taken away, and keeps it there after the close', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card(), second()], 1)
      const { qc } = mount()
      const article = await openCard()
      act(() => { within(article).getAllByRole('radio')[0].focus() })
      expect(article.contains(document.activeElement)).toBe(true)
      await act(async () => { applyDecisionCardsFrame(qc, body([second()], 2)) })
      await screen.findByText('ada withdrew “Which page?”, or it was answered elsewhere.')
      const next = screen.getByRole('button', { name: 'Second card' })
      expect(document.activeElement).toBe(next)
      await waitFor(() => expect(screen.getAllByTestId('decision-card-slot')).toHaveLength(1), { timeout: WITHDRAW_MS * 10 })
      expect(document.activeElement).toBe(next)
    })

    it('leaves focus where it is when the card taken away does not hold it', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing([card(), second()], 1)
      const { qc } = mount()
      const other = await screen.findByRole('button', { name: 'Second card' })
      act(() => { other.focus() })
      await act(async () => { applyDecisionCardsFrame(qc, body([second()], 2)) })
      await screen.findByText('ada withdrew “Which page?”, or it was answered elsewhere.')
      expect(document.activeElement).toBe(other)
    })

    it('keeps the open card open when a card beside it is taken away', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card(), second()], 1)
      const { qc } = mount()
      const article = await openCard()
      await act(async () => { applyDecisionCardsFrame(qc, body([card()], 2)) })
      await waitFor(() => expect(screen.getAllByTestId('decision-card-slot')).toHaveLength(1), { timeout: WITHDRAW_MS * 10 })
      expect(article.getAttribute('data-stage')).toBe('open')
      expect(within(article).getByRole('button', { name: 'Send' })).toBeInTheDocument()
    })
  })

  it('marks only the card drawn at its open size as large, and mounts a neighbour\'s open face unseen', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    // A phone: the cards beside the open one mount their open faces too.
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q.includes('max-width'), media: q, addEventListener: () => {}, removeEventListener: () => {} }))
    onTestFinished(() => { vi.unstubAllGlobals() })
    listing([card(), second(), card({ card_id: 'd'.repeat(32), title: 'Third card' }), card({ card_id: 'e'.repeat(32), title: 'Fourth card' })], 1)
    mount()
    const article = await openCard()
    const other = screen.getByRole('article', { name: 'Second card' })
    expect(within(other).getByTestId('decision-card-open')).toBeInTheDocument()
    expect(article.hasAttribute('data-card-large')).toBe(true)
    expect(other.hasAttribute('data-card-large')).toBe(false)
    // Its open face is not seen over its small one until the row draws it; one two places away,
    // mounted only so a switch can pass it, stays unseen while it rests. The open card's is not hidden.
    expect(within(other).getByTestId('decision-card-open').style.opacity).toBe('0')
    const far = screen.getByRole('article', { name: 'Third card' })
    expect(within(far).getByTestId('decision-card-open').style.opacity).toBe('0')
    await act(async () => { await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))) })
    expect(within(far).getByTestId('decision-card-open').style.opacity).toBe('0')
    expect(within(article).getByTestId('decision-card-open').style.opacity).not.toBe('0')
  })

  it('opens the card pressed once the pill opens the row again, with no card open before it drawn on its first frame', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    motion.reduced = false
    // A phone: an open card stands with the cards beside it drawn large.
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q.includes('max-width'), media: q, addEventListener: () => {}, removeEventListener: () => {} }))
    // jsdom has no Web Animations: the phone row's fade needs only a handle it can cancel.
    const animate = HTMLElement.prototype.animate
    HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation)
    onTestFinished(() => { vi.unstubAllGlobals(); HTMLElement.prototype.animate = animate; localStorage.removeItem('kirocrew.decisionTray.minimized') })
    listing([card(), second(), card({ card_id: 'd'.repeat(32), title: 'Third card' })], 1)
    mount()
    await openCard('Second card')
    // The open settles and the row draws the cards beside it.
    await waitFor(() => expect(screen.getByRole('article', { name: 'Which page?' }).style.position).toBe('absolute'), { timeout: 3000 })
    fireEvent.click(screen.getByRole('button', { name: 'Minimize decisions' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Show decisions (3 waiting)' }))
    await openCard('Which page?')
    for (const name of ['Second card', 'Third card']) expect(screen.getByRole('article', { name }).style.position).not.toBe('absolute')
  })

  it('holds the row\'s scroll while a card is open, so the open card cannot be scrolled out of the tray', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()], 1)
    mount()
    const row = await screen.findByTestId('decision-tray-row')
    expect(row.style.overflowX).toBe('')
    await openCard()
    expect(row.style.overflowX).toBe('hidden')
    // A wheel over it neither scrolls the row nor takes the default away from the open card's body.
    const before = row.scrollLeft
    const wheel = new WheelEvent('wheel', { deltaY: 120, cancelable: true, bubbles: true })
    row.dispatchEvent(wheel)
    expect(wheel.defaultPrevented).toBe(false)
    expect(row.scrollLeft).toBe(before)
  })

  describe('the last card answered here', () => {
    it('lands on a tick and "All answered", says it once, then the tray leaves', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card()])
      mount()
      const article = await openCard()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      listing([])
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
      await settle()
      expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sent to ada.')
      act(() => { vi.advanceTimersByTime(HOLD_MS + FLIGHT_MS) })
      expect(launched).toEqual(['a'.repeat(32)])
      expect(screen.getByTestId('decision-tray-count-done')).toBeInTheDocument()
      expect(screen.getByText('All answered')).toBeInTheDocument()
      expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('All answered.')
      // Never a 0.
      expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('1')
      act(() => { vi.advanceTimersByTime(TRAY_LEAVES_AFTER_LANDING_MS - 1) })
      expect(screen.getByText('All answered')).toBeInTheDocument()
      act(() => { vi.advanceTimersByTime(1) })
      vi.useRealTimers()
      await waitFor(() => expect(screen.queryByTestId('decision-tray')).toBeNull())
    })

    it('under reduced motion simply goes, with no tick', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing([card()])
      mount()
      const article = await openCard()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      listing([])
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
      await settle()
      // No landing to wait for: a screen reader hears it at once.
      expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('All answered.')
      act(() => { vi.advanceTimersByTime(HOLD_MS) })
      expect(screen.queryByTestId('decision-tray-count-done')).toBeNull()
      expect(screen.queryByTestId('decision-tray')).toBeNull()
    })
  })

  describe('leaving', () => {
    it('holds the done face, flies, and drops the count by one only at the landing', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card(), second()])
      mount()
      const article = await openCard()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      listing([second()])
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
      await settle()
      const done = screen.getByTestId('decision-done-face')
      expect(done).toHaveTextContent('Use B')
      expect(done).toHaveTextContent('Sent to ada')
      // Said once, in the tray's own live region; the done face is hidden from assistive tech.
      expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sent to ada. 1 still waiting.')
      expect(done).toHaveAttribute('aria-hidden', 'true')
      expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('2')
      act(() => { vi.advanceTimersByTime(HOLD_MS - 1) })
      expect(launched).toEqual([])
      act(() => { vi.advanceTimersByTime(1) })
      expect(launched).toEqual(['a'.repeat(32)])
      // In the air: the card still counts.
      act(() => { vi.advanceTimersByTime(FLIGHT_MS - 1) })
      expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('2')
      act(() => { vi.advanceTimersByTime(1) })
      expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('1')
      expect(labels()).toEqual(['Second card'])
    })

    it('under reduced motion shows the done face, then the card is gone and the count right, with no flight', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing([card(), second()])
      mount()
      const article = await openCard()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      listing([second()])
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
      await settle()
      expect(screen.getByTestId('decision-done-face')).toBeInTheDocument()
      act(() => { vi.advanceTimersByTime(HOLD_MS) })
      expect(launched).toEqual([])
      expect(labels()).toEqual(['Second card'])
      expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('1')
      // Focus goes to the card now in the answered one's place.
      expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Second card' }))
    })

    it('leaves focus where the owner moved it during the hold, outside the tray', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing([card(), second()])
      mount()
      const article = await openCard()
      const composer = document.createElement('textarea')
      document.body.appendChild(composer)
      try {
        vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
        listing([second()])
        fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
        await settle()
        composer.focus()
        act(() => { vi.advanceTimersByTime(HOLD_MS) })
        expect(labels()).toEqual(['Second card'])
        expect(document.activeElement).toBe(composer)
      } finally {
        composer.remove()
      }
    })

    it('flies a card holding its done face at once when another card opens', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card(), second(), second({ card_id: 'd'.repeat(32), title: 'Third card' })])
      mount()
      const article = await openCard()
      listing([second(), second({ card_id: 'd'.repeat(32), title: 'Third card' })])
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
      await screen.findByTestId('decision-done-face')
      fireEvent.click(screen.getByRole('button', { name: 'Third card' }))
      expect(launched).toEqual(['a'.repeat(32)])
    })
  })

  /** Answers the first card; its queued answer is then cancelled after *ms*, so the gateway lists the card again under a new open. */
  async function answerThenCancel(ms: number, back: Partial<DecisionCard> = {}) {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const { qc } = mount()
    const article = await openCard()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
    await settle()
    await act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    const strip = screen.getByTestId('decision-tray-row')
    const scrolled = vi.fn()
    Object.assign(strip, { scrollTo: scrolled })
    Object.defineProperties(strip, { clientWidth: { value: 300 }, scrollWidth: { value: 900 }, scrollLeft: { get: () => 200, set: () => {} } })
    await act(async () => { applyDecisionCardsFrame(qc, body([card({ open_id: 'open-2', ...back }), second()], 9)); await vi.advanceTimersByTimeAsync(50) })
    return scrolled
  }

  it.each([['while it flies', HOLD_MS + 60], ['during its landing', HOLD_MS + FLIGHT_MS + 100]])('a card back %s stops its effect, and nothing lands', async (_n, ms) => {
    motion.reduced = false
    await answerThenCancel(ms)
    expect(launched).toEqual(['a'.repeat(32)])
    expect(cancelled).toEqual(['a'.repeat(32)])
    await act(async () => { await vi.advanceTimersByTimeAsync(FLIGHT_MS + 500) })
    expect(labels()).toEqual(['Which page?', 'Second card'])
    expect(screen.getByRole('article', { name: 'Which page?' })).toHaveAttribute('data-stage', 'rest')
    expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('2')
  })

  it.each([['while it leaves', HOLD_MS + 60], ['once it has left', HOLD_MS + FLIGHT_MS + 1500]])('a card back %s is scrolled into view', async (_n, ms) => {
    motion.reduced = false
    const scrolled = await answerThenCancel(ms)
    // The row scrolls once the last motion on it has ended, which runs on real frames.
    vi.useRealTimers()
    await waitFor(() => expect(scrolled).toHaveBeenCalledTimes(1))
    expect(scrolled.mock.calls[0][0]).toMatchObject({ behavior: 'smooth' })
  })

  it('with reduced motion a card back goes into view at once', async () => {
    motion.reduced = true
    const scrolled = await answerThenCancel(HOLD_MS + 60)
    vi.useRealTimers()
    await waitFor(() => expect(scrolled).toHaveBeenCalledTimes(1))
    expect(scrolled.mock.calls[0][0]).toMatchObject({ behavior: 'auto' })
  })

  it('a new question under an answered card\'s id does not scroll the row', async () => {
    motion.reduced = false
    const scrolled = await answerThenCancel(HOLD_MS + FLIGHT_MS + 1500, { created_at: '2030-01-01T00:00:00Z' })
    await act(async () => { await vi.advanceTimersByTimeAsync(1500) })
    expect(scrolled).not.toHaveBeenCalled()
  })

  it('a new card does not scroll the row', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([second()])
    const { qc } = mount()
    await screen.findByRole('button', { name: 'Second card' })
    const strip = screen.getByTestId('decision-tray-row'), scrolled = vi.fn()
    Object.assign(strip, { scrollTo: scrolled })
    Object.defineProperties(strip, { clientWidth: { value: 300 }, scrollWidth: { value: 900 }, scrollLeft: { get: () => 200, set: () => {} } })
    await act(async () => { applyDecisionCardsFrame(qc, body([card(), second()], 9)) })
    expect(await screen.findByRole('button', { name: 'Which page?' })).toBeInTheDocument()
    expect(scrolled).not.toHaveBeenCalled()
  })
})
