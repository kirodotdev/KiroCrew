import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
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
    postWithSignal: (url: string, body: object) => post(url, body),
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
const busySlots = new Set<string>()
vi.mock('../../store/chatSlice', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../store/chatSlice')>()),
  selectComposerBusy: (_s: unknown, slot: string | null) => !!slot && busySlots.has(slot),
}))
const launched: string[] = []
const cancelled: string[] = []
const faded: string[] = []
/** Where the last flight lands, as it reads it now. */
let landing: () => Element | null = () => null
vi.mock('./flightLayer', () => ({
  launchFlight: ({ card, target }: { card: HTMLElement; target: () => Element | null }) => {
    launched.push(card.dataset.cardId ?? '')
    landing = target
    return { cancel: () => { cancelled.push(card.dataset.cardId ?? '') } }
  },
  fadeAway: (card: HTMLElement) => { faded.push(card.dataset.cardId ?? ''); card.style.visibility = 'hidden'; return { cancel: () => {} } },
}))

import DecisionTray from './DecisionTray'
import DecisionTrayMount from './DecisionTrayMount'
import { applyDecisionCardsFrame, type DecisionCard } from '../../api/decisionCards'
import { PREVIEW_DECISION_CARDS } from '../../utils/previewFlags'
import { store } from '../../store'
import { sseSlots } from '../../store/dashboardSlice'
import type { ChatSlot } from '../../types'
import { ASK_AGAIN_MS, DECLINE_OUT_MS, FLIGHT_MS, HOLD_MS, TRAY_LEAVES_AFTER_LANDING_MS, WITHDRAW_MS } from './constants'
import { DockReserve, LAST_WITHDRAW } from './dockReserve'
import { phonePace } from './pace'
import { RowMotion } from './rowMotion'
import { TRAY_SETTINGS_KEY } from './traySettings'
import { rowStands, sendIn } from '../../test/decisionSend'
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
      // Three answers: they are picked first, then sent (`CardActions.test.tsx` has a card with two).
      { id: 'c', label: 'Use C', send: 'Go with C' },
    ],
    ...over,
  }
}

const second = (over: Partial<DecisionCard> = {}) =>
  card({ card_id: 'c'.repeat(32), title: 'Second card', answers: [{ id: 'x', label: 'Go', send: 'Go' }], ...over })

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

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const r = render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/schedule']}>
          <DecisionTray />
          <Where />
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
const NOT_SENT = 'Your answer was not accepted. Reload the page, then try again.'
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
  // The tray starts put away, and these tests are about its row: its pill is pressed once, as soon as it is there.
  // How the tray comes and goes is in `trayControls.dom.test.tsx`.
  let pressPill: MutationObserver
  beforeEach(() => {
    pressPill = new MutationObserver(() => {
      const pill = screen.queryByTestId('decision-bar-icon')
      if (!pill) return
      pressPill.disconnect()
      fireEvent.click(pill)
    })
    pressPill.observe(document.body, { childList: true, subtree: true })
  })
  afterEach(() => {
    pressPill.disconnect()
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

  it('draws its small text at 4.5:1: the count face and Minimize in text-muted', async () => {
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
  })

  it('opens a card in place: its Bot, its question, the answers as one choice, then Type a reply and Send', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    const article = await openCard()
    expect(within(article).getByText('From ada')).toBeInTheDocument()
    expect(within(article).getByRole('heading', { name: 'Which page?' })).toBeInTheDocument()
    expect(within(article).getAllByText('Both pass the tests.').length).toBeGreaterThan(0)
    const answers = within(article).getByRole('radiogroup', { name: 'Which page?' })
    const radios = within(answers).getAllByRole('radio')
    expect(radios.map(b => b.textContent)).toEqual(['Use A', 'Use BRecommended', 'Use C'])
    expect(radios.map(b => b.getAttribute('aria-checked'))).toEqual(['false', 'true', 'false'])
    expect(within(article).getAllByRole('button').map(b => b.textContent)).toEqual(['Type a reply', 'Use B'])
    // The count block names the Bot whose card is open.
    expect(within(screen.getByTestId('decision-tray-count')).getByText('Viewing')).toBeInTheDocument()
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

  const two = () => card().answers.slice(0, 2)
  it.each<[string, Partial<DecisionCard>, string[]]>([
    ['three answers', {}, ['Use B']],
    ['two answers', { answers: two() }, ['Use A', 'Use B']],
  ])('the open card\u2019s actions with %s: Type a reply, and what sends', async (_n, over, answers) => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(over)])
    mount()
    const article = await openCard()
    const row = article.querySelector<HTMLElement>('[data-decision-actions]')!
    const group = row.querySelector<HTMLElement>('[data-decision-answers]')!
    const names = (el: Element) => [...el.querySelectorAll('button, [role=button]')].map(e => e.textContent)
    // The two groups never part: with no room side by side, one stands over the other.
    expect([...row.children]).toHaveLength(2)
    expect(names(row.children[0])).toEqual(['Type a reply'])
    expect(names(group)).toEqual(answers)
    expect(row).toHaveClass('flex-wrap')
    // What sends says all of its words.
    expect(group.innerHTML).not.toMatch(/truncate|line-clamp/)
  })

  it('sends at one press on a card with two answers', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ answers: two() })])
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Use A' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(sentId()).toBe('a')
  })

  it('takes no answer from a card that still opens', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    motion.reduced = false
    listing([card({ answers: two() })])
    mount()
    const article = await openCard()
    const b = within(article).getByRole('button', { name: 'Use A' })
    fireEvent.pointerDown(b)
    fireEvent.click(b, { detail: 1 })
    expect(article).toHaveAttribute('data-stage', 'open')
    expect(post).not.toHaveBeenCalled()
  })

  it('sends one answer at two quick taps, on one button or on both', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ answers: two() })])
    mount()
    const article = await openCard()
    // A phone's browser counts each tap as a first click.
    for (const name of ['Use A', 'Use B', 'Use A']) {
      const b = within(article).queryByText(name, { selector: 'button' })
      if (!b) continue
      fireEvent.pointerDown(b)
      fireEvent.click(b, { detail: 1 })
    }
    await waitFor(() => expect(post).toHaveBeenCalled())
    expect(post).toHaveBeenCalledTimes(1)
    expect(sentId()).toBe('a')
  })

  it('goes when the preview is switched off under an open card', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const page = () => <Provider store={store}><QueryClientProvider client={qc}><MemoryRouter><DecisionTrayMount /></MemoryRouter></QueryClientProvider></Provider>
    const { rerender } = render(page())
    await openCard()
    flags.clear()
    rerender(page())
    await waitFor(() => expect(screen.queryByTestId('decision-tray-area')).toBeNull())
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
    fireEvent.click(sendIn(article))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(sentId()).toBe('a')
  })

  it('drops the pick when the card is replaced by a new question under the same id', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    const answers = [{ id: 'x', label: 'Go', send: 'Go' }, { id: 'y', label: 'Stop', send: 'Stop' }, { id: 'z', label: 'Wait', send: 'Wait' }]
    listing([card({ answers, created_at: '2030-01-01T00:00:00Z' })])
    const { qc } = mount()
    const article = await openCard()
    fireEvent.click(within(article).getByRole('radio', { name: 'Stop' }))
    expect(sendIn(article)).toBeEnabled()
    act(() => applyDecisionCardsFrame(qc, body([card({ answers, open_id: 'open-2', created_at: '2030-01-01T00:05:00Z' })], 2)))
    const now = screen.getByTestId('decision-card-open')
    await waitFor(() => expect(within(now).getByRole('radio', { name: 'Stop' })).toHaveAttribute('aria-checked', 'false'))
    expect(sendIn(now)).toBeDisabled()
    expect(post).not.toHaveBeenCalled()
  })

  it('keeps the pick and what was said when a refused answer\'s card is back under a new open, and sends to that open', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    const created_at = '2030-01-01T00:00:00Z'
    listing([card({ created_at })])
    refuseWith('card_send_slot_busy', 409)
    const { qc } = mount()
    let article = await openCard()
    fireEvent.click(within(article).getByRole('radio', { name: 'Use A' }))
    // Another subtitle only to see the list arrive.
    const back = card({ created_at, open_id: 'open-2', subtitle: 'Back again.' })
    fireEvent.click(sendIn(article))
    await screen.findByText(NOT_SENT)
    article = await openCard()
    within(article).getByText(NOT_SENT)
    act(() => applyDecisionCardsFrame(qc, body([back], 3)))
    const now = screen.getByTestId('decision-card-open')
    await within(now).findByText('Back again.')
    expect(within(now).getByRole('radio', { name: 'Use A' })).toHaveAttribute('aria-checked', 'true')
    expect(within(now).getByText(NOT_SENT)).toBeInTheDocument()
    fireEvent.click(sendIn(now))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    expect((post.mock.calls[1][1] as { decision: object }).decision).toMatchObject({ answer_id: 'a', open_id: 'open-2' })
  })

  const unpicked = [{ id: 'x', label: 'Delete', send: 'Delete' }, { id: 'y', label: 'Keep', send: 'Keep' }, { id: 'z', label: 'Move', send: 'Move' }]

  it('opening a card puts focus on Send, or on its title while no answer is picked', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second({ answers: unpicked })])
    mount()
    const first = await openCard()
    await waitFor(() => expect(document.activeElement).toBe(sendIn(first)))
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
    listing([card({ answers: unpicked })])
    mount()
    const article = await openCard()
    const title = within(article).getByRole('heading', { name: 'Which page?' })
    await waitFor(() => expect(document.activeElement).toBe(title))
    await userEvent.tab()
    expect(document.activeElement).toBe(within(article).getByRole('radio', { name: 'Delete' }))
  })

  it('leaves Escape to a menu open over the card', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount()
    await openCard()
    const menu = document.body.appendChild(document.createElement('div'))
    menu.setAttribute('role', 'menu')
    // fireEvent returns false for a press the tray took.
    expect(fireEvent.keyDown(menu, { key: 'Escape' })).toBe(true)
    expect(screen.getByRole('radiogroup', { name: 'Which page?' })).toBeInTheDocument()
    menu.remove()
    expect(fireEvent.keyDown(document, { key: 'Escape' })).toBe(false)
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
    listing([card({ answers: [{ id: 'x', label: 'Go', send: 'Go' }, { id: 'y', label: 'Stop', send: 'Stop' }, { id: 'z', label: 'Wait', send: 'Wait' }] })])
    mount()
    const article = await openCard()
    const radios = within(article).getAllByRole('radio')
    expect(radios.map(b => [b.textContent, b.getAttribute('aria-checked')])).toEqual([['Go', 'false'], ['Stop', 'false'], ['Wait', 'false']])
    expect(within(article).queryByText('Recommended')).toBeNull()
    const send = sendIn(article)
    expect(send).toBeDisabled()
    fireEvent.click(radios[1])
    expect(send).toBeEnabled()
    fireEvent.click(send)
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(sentId()).toBe('y')
  })

  it('never lets the Recommended badge squeeze an answer\'s name: it goes under it when there is no room beside it', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    mount()
    const article = await openCard()
    const radio = within(article).getByRole('radio', { name: /^Use B\s*Recommended$/ })
    const name = within(radio).getByTestId('decision-answer-name')
    expect(name.textContent).toBe('Use B')
    expect(name.contains(within(radio).getByText('Recommended'))).toBe(false)
    expect(name.closest('.flex-wrap')).toContainElement(within(radio).getByText('Recommended'))
    expect(name.className).toContain('max-w-full')
    // All of its name shows: what is seen is what is sent.
    expect(name.className).not.toMatch(/truncate|line-clamp/)
  })

  it('still draws and answers a stored card over the limits', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    const long = 'A very long answer name, over the limit'
    listing([card({ subtitle: 'background '.repeat(60), answers: [{ id: 'z', label: long, send: 'Go with it' }] })])
    mount()
    const article = await openCard()
    expect(within(article).getByRole('button', { name: long })).toBeEnabled()
    fireEvent.click(sendIn(article))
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
    const send = sendIn(article)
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
    fireEvent.click(sendIn(await openCard()))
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
      fireEvent.click(sendIn(article))
      await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
      expect(post.mock.calls[0][1]).toMatchObject({ steer: true })
    } finally {
      act(() => { store.dispatch(sseSlots([])) })
    }
  })

  it('picks the only answer of a one-answer card, so Send works from the start', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ answers: [{ id: 'run', label: 'Run it', send: 'Run the cleanup now' }] })])
    mount()
    const article = await openCard()
    expect(within(article).queryByRole('radio')).toBeNull()
    const send = within(article).getByRole('button', { name: 'Run it' })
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
    fireEvent.click(sendIn(await openCard()))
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
    fireEvent.click(sendIn(await openCard()))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    expect(memberThread).toHaveBeenCalledWith('ada')
    expect(screen.queryByText(NOT_SENT)).toBeNull()
  })

  it.each([
    ['decision_card_not_found', 404],
    ['decision_card_answered', 409],
  ])('says nothing and brings nothing back when the card is over (%s)', async (code, status) => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    refuseWith(code, status)
    mount()
    const press = sendIn(await openCard())
    listing([second()], 2)
    fireEvent.click(press)
    await waitFor(() => expect(labels()).toEqual(['Second card']))
    await waitFor(() => expect(get.mock.calls.length).toBeGreaterThan(1))
    expect(screen.queryByRole('alert')).toBeNull()
    expect(labels()).toEqual(['Second card'])
  })

  it.each(['command_refused', 'command_over'])('says an answer a Bot called %s was sent, as any other', async id => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ answers: [{ id, label: 'Go', send: 'Go' }] }), second()])
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Go' }))
    const face = await screen.findByTestId('decision-done-face')
    expect(face).toHaveTextContent('Sent to ada')
    expect(within(face).getByTestId('decision-done-tick')).toBeInTheDocument()
    expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sent to ada')
    await waitFor(() => expect(sentId()).toBe(id))
  })

  it('is on its way in the press\'s own frame, and the count with it, whatever the gateway does', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const sends = holdSends()
    const { qc } = mount()
    const article = await openCard()
    fireEvent.click(sendIn(article))
    expect(screen.getByTestId('decision-done-face')).toHaveTextContent('Sent to ada')
    expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('1')
    expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sent to ada. 1 still waiting.')
    await waitFor(() => expect(sends).toHaveLength(1))
    expect(sentId()).toBe('b')
    // A list the gateway made before it took the answer does not bring the card back.
    act(() => applyDecisionCardsFrame(qc, body([card(), second()], 2)))
    await waitFor(() => expect(labels()).toEqual(['Second card']))
    await sends[0].ok()
    act(() => applyDecisionCardsFrame(qc, body([card(), second()], 3)))
    expect(labels()).toEqual(['Second card'])
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('keeps an answered card away while the connection is down, with nothing said', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const sends = holdSends()
    mount()
    fireEvent.click(sendIn(await openCard()))
    await waitFor(() => expect(sends).toHaveLength(1))
    await sends[0].fail()
    await waitFor(() => expect(labels()).toEqual(['Second card']))
    expect(screen.queryByRole('alert')).toBeNull()
    act(() => { window.dispatchEvent(new Event('online')) })
    await waitFor(() => expect(sends).toHaveLength(2))
    expect(sentId(1)).toBe('b')
  })

  it('brings back a card whose answer the gateway will not take, in its place, with its pick and what to do', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    refuseWith('card_send_slot_busy', 409)
    mount()
    const article = await openCard()
    // Not the recommended one.
    fireEvent.click(within(article).getByRole('radio', { name: /Use A/ }))
    fireEvent.click(sendIn(article))
    expect(await screen.findByText(NOT_SENT)).toBeInTheDocument()
    expect(labels()).toEqual(['Which page?', 'Second card'])
    await waitFor(() => expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('2'))
    // Beside another open card it names its own, and a press on it leaves that one open.
    await openCard('Second card')
    const said = screen.getByTestId('decision-tray-notices')
    expect(said).toHaveTextContent('Which page?')
    const close = within(said).getByRole('button')
    fireEvent.pointerDown(close)
    expect(screen.getByTestId('decision-card-open')).toHaveTextContent('Second card')
    // With the focus on its close button, an arrow still goes to the card beside the open one.
    act(() => close.focus())
    fireEvent.keyDown(close, { key: 'ArrowLeft' })
    const again = screen.getByRole('article', { name: 'Which page?' })
    // Said once, in the card itself.
    expect(within(again).getByText(NOT_SENT)).toBeInTheDocument()
    expect(screen.getAllByText(NOT_SENT)).toHaveLength(1)
    expect(within(again).getByRole('radio', { name: /Use A/ })).toBeChecked()
    fireEvent.click(sendIn(again))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    expect(sentId(1)).toBe('a')
  })

  it('shows only its small face, title in full, when its answer is turned down as its question fades on a wide page', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    motion.reduced = false
    listing([card(), second()])
    mount()
    const article = await openCard()
    let refuse = () => {}
    post.mockImplementation(() => new Promise<Response>(ok => { refuse = () => ok(new Response('{}', { status: 409 })) }))
    j.mockImplementation(async (r: Response) => { if (r.status >= 400) throw new ApiError(r.status, 'refused', '{"code":"card_send_slot_busy"}'); return r.json() })
    // It takes no answer while it still opens.
    await waitFor(() => { fireEvent.click(sendIn(article)); expect(article).toHaveAttribute('data-stage', 'done') })
    const face = article.querySelector<HTMLElement>('[data-open-face]')!
    const title = article.querySelector<HTMLElement>('[data-shared-title]')!
    await waitFor(() => { expect(Number(face.style.opacity)).toBeLessThan(1); expect(post).toHaveBeenCalled() }, { interval: 5 })
    await act(async () => refuse())
    await waitFor(() => expect(article).toHaveAttribute('data-stage', 'rest'))
    expect(face.isConnected ? Number(face.style.opacity) : 0).toBe(0)
    expect(Number(title.style.opacity || 1)).toBe(1)
  })

  it('sends one answer for a double press, and the next card\'s without waiting for the first', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    const sends = holdSends()
    mount()
    const a = sendIn(await openCard())
    fireEvent.click(a)
    fireEvent.click(a)
    fireEvent.click(sendIn(await openCard('Second card')))
    await waitFor(() => expect(sends).toHaveLength(2))
    expect([sentId(0), sentId(1)]).toEqual(['b', 'x'])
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

  it('draws the line over the tray as wide as the tray, and at a width of its own once the tray is minimized', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    const width = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) {
      return this.dataset.testid === 'decision-tray' ? 906 : 0
    })
    onTestFinished(() => { width.mockRestore() })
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

  it('minimizes to a pill with the count, and opens again from it', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Minimize decisions' }))
    const pill = screen.getByRole('button', { name: 'Decisions waiting for you: 2' })
    expect(pill).toHaveTextContent('2')
    expect(screen.queryByRole('article')).toBeNull()
    fireEvent.click(pill)
    expect(await screen.findByRole('button', { name: 'Which page?' })).toBeInTheDocument()
  })

  it('keeps keyboard focus on the toggle that replaces the one pressed, both ways', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    const min = await screen.findByRole('button', { name: 'Minimize decisions' })
    min.focus()
    fireEvent.click(min)
    const pill = screen.getByRole('button', { name: 'Decisions waiting for you: 2' })
    expect(document.activeElement).toBe(pill)
    fireEvent.click(pill)
    expect(document.activeElement).toBe(await screen.findByRole('button', { name: 'Minimize decisions' }))
  })

  it('minimized while a card is open, it opens again with that card at rest, its open face gone', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    mount()
    await openCard()
    fireEvent.click(screen.getByRole('button', { name: 'Minimize decisions' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Decisions waiting for you: 2' }))
    expect(await screen.findByRole('button', { name: 'Which page?' })).toHaveAttribute('aria-expanded', 'false')
    // The close that minimizing cut short leaves no open face behind on the resting card.
    expect(screen.queryByRole('radiogroup')).toBeNull()
    expect(document.querySelector('[data-testid=decision-card-open]')).toBeNull()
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
      fireEvent.click(sendIn(article))
      await waitFor(() => expect(screen.queryByText('Use A')).toBeNull(), { timeout: 5000 })
      expect(drawn()).toEqual([])
    })

    it('names the answers by its own question once a card before it left the row', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      const three = [card(), second(), card({ card_id: 'f'.repeat(32), title: 'Third card' })]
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

    it('comes back in full for a card that arrives just as its last one has gone', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card()], 1)
      const { qc } = mount()
      await screen.findByRole('button', { name: 'Which page?' })
      const box = document.querySelector<HTMLElement>('[data-tray-box]')!
      const tray = screen.getByTestId('decision-tray')
      let faded: string | null = null
      // The new card comes on the first frame of the tray's own exit: its last card has gone by then.
      const mo = new MutationObserver(() => {
        if (faded !== null || Number(tray.style.opacity || 1) >= 1) return
        faded = box.style.opacity
        applyDecisionCardsFrame(qc, body([second()], 3))
      })
      await waitFor(() => expect(Number(tray.style.opacity || 1)).toBe(1))
      mo.observe(tray, { attributes: true, attributeFilter: ['style'] })
      await act(async () => { applyDecisionCardsFrame(qc, body([], 2)) })
      await waitFor(() => expect(faded).toBe('0.000'), { timeout: WITHDRAW_MS * 10 })
      await screen.findByRole('button', { name: 'Second card' })
      expect(document.querySelector('[data-tray-box]')).toBe(box)
      await waitFor(() => expect(box.style.opacity).toBe(''))
      mo.disconnect()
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
      expect(sendIn(article)).toBeInTheDocument()
    })
  })

  it('marks only the card drawn at its open size as large, and mounts a neighbour\'s open face unseen', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    // A phone: the cards beside the open one mount their open faces too, and its screen shows one on each side.
    vi.stubGlobal('innerWidth', 390)
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q.includes('max-width'), media: q, addEventListener: () => {}, removeEventListener: () => {} }))
    onTestFinished(() => { vi.unstubAllGlobals() })
    listing([card(), second(), card({ card_id: 'd'.repeat(32), title: 'Third card' }), card({ card_id: 'e'.repeat(32), title: 'Fourth card' })], 1)
    mount()
    // The pill opens the first card with the tray.
    const article = await screen.findByRole('article', { name: 'Which page?' })
    await waitFor(() => expect(article).toHaveAttribute('data-stage', 'open'))
    const other = screen.getByRole('article', { name: 'Second card' })
    expect(within(other).getByTestId('decision-card-open')).toBeInTheDocument()
    expect(article.hasAttribute('data-card-large')).toBe(true)
    expect(other.hasAttribute('data-card-large')).toBe(false)
    // The row draws it beside the open card in the frame it is laid out in; one two places away,
    // mounted only so a switch can pass it, stays unseen while it rests. The open card's is not hidden.
    expect(other.style.position).toBe('absolute')
    const far = screen.getByRole('article', { name: 'Third card' })
    expect(within(far).getByTestId('decision-card-open').style.opacity).toBe('0')
    await act(async () => { await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))) })
    expect(within(far).getByTestId('decision-card-open').style.opacity).toBe('0')
    expect(within(article).getByTestId('decision-card-open').style.opacity).not.toBe('0')
  })

  it('goes from a phone\'s pill straight to the first card, and back into it, with no small card drawn between and none left over', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    motion.reduced = false
    // A phone: an open card stands with the cards beside it drawn large.
    vi.stubGlobal('innerWidth', 390)
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q.includes('max-width'), media: q, addEventListener: () => {}, removeEventListener: () => {} }))
    // jsdom has no Web Animations: the phone row's fade needs only a handle it can cancel.
    const animate = HTMLElement.prototype.animate
    HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation)
    onTestFinished(() => { vi.unstubAllGlobals(); HTMLElement.prototype.animate = animate })
    listing([card(), second(), card({ card_id: 'd'.repeat(32), title: 'Third card' })], 1)
    mount()
    const at = (name: string) => screen.getByTestId('decision-tray').querySelector<HTMLElement>(`article[aria-label="${name}"]`)!
    const flown = () => screen.queryByTestId('decision-icon-flight')
    // In the press's own frame the card is laid out open, and what flies is that card, in its row: the tray round it is not drawn.
    await waitFor(() => expect(flown()).toBeInTheDocument())
    expect(at('Which page?')).toHaveAttribute('data-stage', 'open')
    expect(document.querySelectorAll('article[aria-label="Which page?"]')).toHaveLength(1)
    expect(at('Which page?').style.visibility).toBe('visible')
    expect(screen.getByTestId('decision-tray').style.visibility).toBe('hidden')
    await waitFor(() => expect(flown()).toBeNull(), { timeout: 3000 })
    // Then the card has the focus, and the row draws the one beside it.
    expect(at('Which page?')).toContainElement(document.activeElement as HTMLElement)
    expect(at('Second card').style.position).toBe('absolute')
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    expect(at('Second card')).toHaveAttribute('data-stage', 'open')
    const scrim = screen.getByTestId('decision-tray-scrim')
    fireEvent.pointerDown(scrim)
    expect(flown()).toBeInTheDocument()
    expect(at('Second card').style.visibility).toBe('visible')
    // The same finger's click comes to the scrim as it fades out: the card on its way stays the open one until it lands.
    expect(scrim).toBeInTheDocument()
    fireEvent.click(scrim)
    expect(at('Second card')).toHaveAttribute('data-stage', 'open')
    expect(screen.getByTestId('decision-tray').style.visibility).toBe('hidden')
    fireEvent.click(await screen.findByRole('button', { name: 'Decisions waiting for you: 3' }))
    await waitFor(() => expect(at('Which page?')).toHaveAttribute('data-stage', 'open'))
    expect(at('Second card')).toHaveAttribute('data-stage', 'rest')
    // One a switch had drawn before is not drawn on the row that comes again.
    expect(at('Third card').style.position).not.toBe('absolute')
  })

  describe('answers given from a phone\'s pill', () => {
    const third = card({ card_id: 'd'.repeat(32), title: 'Third card' })
    const opened = () => document.querySelector('article[data-stage=open]')?.getAttribute('aria-label') ?? null
    const pill = () => screen.queryByTestId('decision-pill-count')
    const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    const sendOpen = async () => {
      await rowStands()
      fireEvent.click(sendIn(document.querySelector<HTMLElement>('article[data-stage=open]')!))
      await settle()
    }
    /** *cards* wait, and the pill has opened the first of them. */
    async function fromPill(cards: DecisionCard[]) {
      flags.add(PREVIEW_DECISION_CARDS)
      vi.stubGlobal('innerWidth', 390)
      vi.stubGlobal('matchMedia', (q: string) => ({ matches: q.includes('max-width'), media: q, addEventListener: () => {}, removeEventListener: () => {} }))
      const animate = HTMLElement.prototype.animate
      HTMLElement.prototype.animate = vi.fn(() => ({ cancel: () => {}, effect: null }) as unknown as Animation)
      onTestFinished(() => { vi.useRealTimers(); vi.unstubAllGlobals(); HTMLElement.prototype.animate = animate })
      listing(cards)
      const r = mount()
      await waitFor(() => expect(opened()).toBe(cards[0].title))
      await waitFor(() => expect(screen.queryByTestId('decision-icon-flight')).toBeNull(), { timeout: 3000 })
      await waitFor(() => expect(pill()).toBeNull())
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      return r
    }

    it('makes room for the line about a refused answer at the pace it opened with, as no keyboard is on its way', async () => {
      motion.reduced = false
      const stretch = vi.spyOn(RowMotion.prototype, 'stretch')
      vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.testid === 'decision-card-open' ? 500 : 0 })
      vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
        return DOMRect.fromRect({ width: 390, height: this.dataset.testid === 'decision-tray-notices' ? 330 : 700 })
      })
      onTestFinished(() => { vi.restoreAllMocks() })
      let refuse = () => {}
      post.mockImplementation(() => new Promise<Response>(ok => { refuse = () => ok(new Response('{}', { status: 409 })) }))
      j.mockImplementation(async (r: Response) => { if (r.status >= 400) throw new ApiError(r.status, 'refused', '{"code":"card_send_slot_busy"}'); return r.json() })
      await fromPill([card(), second(), third])
      await sendOpen()
      await tick(HOLD_MS + FLIGHT_MS)
      expect(opened()).toBe('Second card')
      await rowStands()
      stretch.mockClear()
      await act(async () => refuse())
      await settle()
      expect(screen.getByTestId('decision-tray-notices')).toBeInTheDocument()
      expect(stretch.mock.calls.map(c => c[3])).toEqual([phonePace(true)])
    })

    it('goes on to the next card as the answered one takes off for the pill, which counts it as it lands', async () => {
      motion.reduced = false
      const pickable = (c: DecisionCard) => ({ ...c, answers: c.answers.map(a => ({ ...a, recommended: true })).slice(0, 1) })
      const cards = [card(), pickable(second()), third]
      await fromPill(cards)
      listing(cards.slice(1), 2)
      await sendOpen()
      // Its done face holds; the pill is there for it, with the card still counted.
      expect(screen.getByRole('article', { name: 'Which page?' })).toHaveAttribute('data-stage', 'done')
      expect(pill()).toHaveTextContent('3')
      await tick(HOLD_MS - 1)
      expect(launched).toEqual([])
      await tick(1)
      expect(launched).toEqual([card().card_id])
      expect(landing()).toBe(pill())
      // The next one can be answered while the first is in the air.
      expect(opened()).toBe('Second card')
      expect(pill()).toHaveTextContent('3')
      expect(screen.getByTestId('decision-tray')).not.toHaveAttribute('data-minimized')
      await tick(FLIGHT_MS)
      expect(pill()).toHaveTextContent('2')
      expect(labels()).not.toContain('Which page?')
      listing([third], 3)
      await sendOpen()
      await tick(HOLD_MS)
      expect(opened()).toBe('Third card')
      expect(post).toHaveBeenCalledTimes(2)
    })

    it('goes back to the card before it from the last of the row', async () => {
      motion.reduced = false
      await fromPill([card(), third])
      fireEvent.keyDown(document.body, { key: 'ArrowRight' })
      expect(opened()).toBe('Third card')
      listing([card()], 2)
      await sendOpen()
      await tick(HOLD_MS)
      expect(opened()).toBe('Which page?')
    })

    it('puts the tray away with the last card, which lands on the pill as a tick', async () => {
      motion.reduced = false
      await fromPill([card()])
      listing([], 2)
      await sendOpen()
      await tick(HOLD_MS)
      expect(launched).toEqual([card().card_id])
      expect(screen.getByTestId('decision-tray')).toHaveAttribute('data-minimized')
      expect(landing()).toBe(pill())
      expect(pill()).toHaveTextContent('1')
      await tick(FLIGHT_MS)
      expect(within(pill()!).getByTestId('decision-pill-done')).toBeInTheDocument()
      await tick(TRAY_LEAVES_AFTER_LANDING_MS)
      vi.useRealTimers()
      await waitFor(() => expect(pill()).toBeNull())
    })

    it('goes on with reduced motion too, with nothing in the air', async () => {
      await fromPill([card(), third])
      listing([third], 2)
      await sendOpen()
      await tick(HOLD_MS)
      expect(launched).toEqual([])
      expect(opened()).toBe('Third card')
      expect(labels()).toEqual(['Third card'])
      expect(screen.getByRole('article', { name: 'Third card' }).style.transform).not.toContain('scale')
    })

    it('goes where a key asks when that comes before the answered card takes off', async () => {
      motion.reduced = false
      await fromPill([card(), third, second()])
      fireEvent.keyDown(document.body, { key: 'ArrowRight' })
      listing([card(), second()], 2)
      await sendOpen()
      fireEvent.keyDown(document.body, { key: 'ArrowLeft' })
      // A key soon after another goes at once (`KeySteps`), before the card would take off by itself.
      await tick(0)
      expect(launched).toEqual([third.card_id])
      await tick(HOLD_MS + FLIGHT_MS)
      expect(opened()).toBe('Which page?')
    })

    it.each([
      ['card_send_slot_busy', 409, false],
      ['card_target_invalid', 403, false],
      ['card_target_invalid', 403, true],
    ])('keeps the card open, its title and question back in full, when its answer is turned down before it takes off (%s %i, reduced motion: %s)', async (code, status, reduced) => {
      motion.reduced = reduced
      await fromPill([card(), third])
      refuseWith(code, status)
      await sendOpen()
      await tick(HOLD_MS + FLIGHT_MS)
      expect(launched).toEqual([])
      expect(opened()).toBe('Which page?')
      const face = within(screen.getByRole('article', { name: 'Which page?' })).getByTestId('decision-card-open')
      expect(Number(face.style.opacity || 1)).toBe(1)
      const title = screen.getByRole('article', { name: 'Which page?' }).querySelector<HTMLElement>('[data-shared-title]')!
      expect(Number(title.style.opacity || 1)).toBe(1)
      expect(within(face).getByText(NOT_SENT)).toBeInTheDocument()
    })

    it.each([['settings', 'Decision settings', 'settings'], ['clock', 'Recently answered', 'recent']])('has the %s under the open card, off the card and out of the row that slides', async (_, name, id) => {
      await fromPill([card(), third])
      vi.useRealTimers()
      const gear = screen.getByRole('button', { name })
      expect(gear).toHaveAttribute('data-testid', `decision-card-${id}`)
      expect(gear.closest('article, [data-testid=decision-tray-row]')).toBeNull()
      fireEvent.click(gear)
      expect(await screen.findByTestId(`decision-${id}-panel`)).toBeInTheDocument()
      // A press beside the panel closes only the panel.
      fireEvent.pointerDown(screen.getByTestId('decision-tray-scrim'))
      expect(opened()).toBe('Which page?')
    })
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
      await rowStands()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      listing([])
      fireEvent.click(sendIn(article))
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
      fireEvent.click(sendIn(article))
      await settle()
      // No landing to wait for: a screen reader hears it at once.
      expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('All answered.')
      act(() => { vi.advanceTimersByTime(HOLD_MS) })
      expect(screen.queryByTestId('decision-tray-count-done')).toBeNull()
      expect(screen.queryByTestId('decision-tray')).toBeNull()
    })
  })

  describe('a card the owner will not answer', () => {
    const bin = () => screen.getByTestId('decision-card-decline')
    /** The bin pressed twice, as a hand does. */
    const decline = async () => {
      fireEvent.click(bin())
      act(() => { vi.advanceTimersByTime(ASK_AGAIN_MS) })
      fireEvent.click(bin())
      await settle()
    }

    it.each([[true], [false]])('goes with a grey bin and no tick, never flies, and the tray goes with the last one (reduced motion: %s)', async reduced => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = reduced
      faded.length = 0
      listing([card()])
      mount()
      await openCard()
      await rowStands()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
      listing([])
      await decline()
      expect(sentId()).toBe('_declined')
      expect(screen.getByTestId('decision-done-bin')).toBeInTheDocument()
      // The red line stays on the card and leaves with it.
      expect(screen.getByTestId('decision-card-asked')).toHaveClass('border-danger')
      expect(screen.queryByTestId('decision-done-tick')).toBeNull()
      expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sent to ada.')
      act(() => { vi.advanceTimersByTime(HOLD_MS) })
      // The tray is on its way out from here: a card that waits for nothing keeps no count standing.
      expect(launched).toEqual([])
      expect(faded).toEqual(reduced ? [] : ['a'.repeat(32)])
      expect(screen.queryByText('All answered')).toBeNull()
      expect(screen.queryByTestId('decision-tray-count-done')).toBeNull()
      vi.useRealTimers()
      await waitFor(() => expect(screen.queryByTestId('decision-tray')).toBeNull())
    })

    it('stands in the row again when the gateway refuses it as the tray goes with it', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card()])
      mount()
      await openCard()
      await rowStands()
      let refuse = () => {}
      post.mockImplementation(() => new Promise<Response>(ok => { refuse = () => ok(new Response('{}', { status: 409 })) }))
      j.mockImplementation(async (r: Response) => { if (r.status >= 400) throw new ApiError(r.status, 'refused', '{"code":"card_send_slot_busy"}'); return r.json() })
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
      onTestFinished(() => { vi.useRealTimers() })
      await decline()
      act(() => { vi.advanceTimersByTime(HOLD_MS) })
      const leaving = document.querySelector<HTMLElement>(`article[data-card-id="${'a'.repeat(32)}"]`)
      expect(leaving?.style.visibility).toBe('hidden')
      await act(async () => refuse())
      await settle()
      const back = document.querySelector<HTMLElement>(`article[data-card-id="${'a'.repeat(32)}"]`)
      expect(back?.style.visibility).toBe('')
    })

    it('shows a new question under its id that comes as the tray goes with it', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card({ created_at: '2030-01-01T00:00:00Z' })])
      const { qc } = mount()
      await openCard()
      await rowStands()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
      onTestFinished(() => { vi.useRealTimers() })
      listing([], 2)
      await decline()
      act(() => { vi.advanceTimersByTime(HOLD_MS) })
      const at = `article[data-card-id="${'a'.repeat(32)}"]`
      expect(document.querySelector<HTMLElement>(at)?.style.visibility).toBe('hidden')
      act(() => applyDecisionCardsFrame(qc, body([card({ open_id: 'open-2', created_at: '2030-01-01T00:05:00Z' })], 3)))
      await settle()
      expect(document.querySelector<HTMLElement>(at)?.style.visibility).toBe('')
    })

    it('leaves the other cards, one fewer in the count', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing([card(), second()])
      mount()
      await openCard()
      await rowStands()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
      onTestFinished(() => { vi.useRealTimers() })
      listing([second()], 2)
      await decline()
      expect(post).toHaveBeenCalledTimes(1)
      expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('1')
      act(() => { vi.advanceTimersByTime(HOLD_MS + DECLINE_OUT_MS) })
      expect(labels()).toEqual(['Second card'])
    })
  })

  describe('leaving', () => {
    it('drops the count at the press, shows the done face for its entrance, then flies and lands', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card(), second()])
      mount()
      const article = await openCard()
      await rowStands()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      listing([second()])
      fireEvent.click(sendIn(article))
      await settle()
      const done = screen.getByTestId('decision-done-face')
      expect(done).toHaveTextContent('Use B')
      expect(done).toHaveTextContent('Sent to ada')
      // Said once, in the tray's own live region; the done face is hidden from assistive tech.
      expect(screen.getByTestId('decision-tray-said')).toHaveTextContent('Sent to ada. 1 still waiting.')
      expect(done).toHaveAttribute('aria-hidden', 'true')
      expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('1')
      act(() => { vi.advanceTimersByTime(HOLD_MS - 1) })
      expect(launched).toEqual([])
      act(() => { vi.advanceTimersByTime(1) })
      expect(launched).toEqual(['a'.repeat(32)])
      act(() => { vi.advanceTimersByTime(FLIGHT_MS) })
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
      fireEvent.click(sendIn(article))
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
        fireEvent.click(sendIn(article))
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
      await rowStands()
      listing([second(), second({ card_id: 'd'.repeat(32), title: 'Third card' })])
      fireEvent.click(sendIn(article))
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
    await rowStands()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    fireEvent.click(sendIn(article))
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
