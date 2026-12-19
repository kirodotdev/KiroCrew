import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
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
const motion = { reduced: true }
vi.mock('../../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))
const busySlots = new Set<string>()
vi.mock('../../store/chatSlice', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../store/chatSlice')>()),
  selectComposerBusy: (_s: unknown, slot: string | null) => !!slot && busySlots.has(slot),
}))
const launched: string[] = []
vi.mock('./flightLayer', () => ({
  launchFlight: ({ card }: { card: HTMLElement }) => {
    launched.push(card.dataset.cardId ?? '')
    return { cancel: () => {} }
  },
}))

import DecisionTray from './DecisionTray'
import { applyDecisionCardsFrame, type DecisionCard } from '../../api/decisionCards'
import { PREVIEW_DECISION_CARDS } from '../../utils/previewFlags'
import { store } from '../../store'
import { sseSlots } from '../../store/dashboardSlice'
import type { ChatSlot } from '../../types'
import { FLIGHT_MS, HOLD_MS, TRAY_LEAVES_AFTER_LANDING_MS, WITHDRAW_MS } from './constants'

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

const sentId = (i = 0) => (post.mock.calls[i][1] as { decision: { answer_id: string } }).decision.answer_id
const labels = () => screen.queryAllByRole('article').map(a => a.getAttribute('aria-label'))
const LEFT = HOLD_MS + 200

describe('DecisionTray', () => {
  beforeEach(() => {
    flags.clear()
    busySlots.clear()
    launched.length = 0
    motion.reduced = true
    vi.resetAllMocks()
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
    listing([card({ answers, has_later: false })])
    const { qc } = mount()
    const article = await openCard()
    fireEvent.click(within(article).getByRole('radio', { name: 'Stop' }))
    expect(within(article).getByRole('button', { name: 'Send' })).toBeEnabled()
    act(() => applyDecisionCardsFrame(qc, body([card({ answers, has_later: false, open_id: 'open-2' })], 2)))
    const now = screen.getByTestId('decision-card-open')
    await waitFor(() => expect(within(now).getByRole('radio', { name: 'Stop' })).toHaveAttribute('aria-checked', 'false'))
    expect(within(now).getByRole('button', { name: 'Send' })).toBeDisabled()
    expect(post).not.toHaveBeenCalled()
  })

  it('opening a card puts focus on Send, or on the first answer while Send waits for a pick', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second({ answers: [{ id: 'x', label: 'Go', send: 'Go' }, { id: 'y', label: 'Stop', send: 'Stop' }] })])
    mount()
    const first = await openCard()
    await waitFor(() => expect(document.activeElement).toBe(within(first).getByRole('button', { name: 'Send' })))
    fireEvent.keyDown(document, { key: 'Escape' })
    const other = await openCard('Second card')
    await waitFor(() => expect(document.activeElement).toBe(within(other).getByRole('radio', { name: 'Go' })))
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
  ])('says a held list may be out of date when a re-read fails, with %s held', async (_name, held) => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing(held as DecisionCard[])
    const { qc } = mount()
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(qc.getQueryData(['decision-cards'])).toBeDefined())
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    await act(async () => { await qc.invalidateQueries({ queryKey: ['decision-cards'] }) })
    expect(await screen.findByText('This list may be out of date. Reload the page to see the latest cards.')).toBeInTheDocument()
    expect(screen.queryAllByRole('article')).toHaveLength((held as DecisionCard[]).length)
    expect(screen.queryByText('Your decision cards could not be loaded. Reload the page to try again.')).toBeNull()
  })

  it('waits with a line while the card\'s own Bot is working, instead of offering a press the gateway refuses', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second({ slot: 'member-bob', owner_name: 'bob', title: 'Bob card' })])
    busySlots.add(SLOT)
    mount()
    const article = await openCard()
    expect(within(article).getByTestId('decision-card-wait')).toHaveTextContent('You can answer when the Bot finishes its reply.')
    expect(within(article).getByRole('button', { name: 'Send' })).toBeDisabled()
    expect(within(article).getByRole('button', { name: 'Later' })).toBeDisabled()
    fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
    expect(post).not.toHaveBeenCalled()
    // Another Bot's card is not held up by Ada's turn.
    fireEvent.keyDown(document, { key: 'Escape' })
    const bob = await openCard('Bob card')
    expect(within(bob).queryByTestId('decision-card-wait')).toBeNull()
    expect(within(bob).getByRole('button', { name: 'Send' })).toBeEnabled()
  })

  it('waits too when only the slot list says the Bot\'s turn runs, for a chat nobody has open', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    act(() => { store.dispatch(sseSlots([{ key: SLOT, messages: 1, running: true } as ChatSlot])) })
    try {
      mount()
      const article = await openCard()
      expect(within(article).getByTestId('decision-card-wait')).toHaveTextContent('You can answer when the Bot finishes its reply.')
      expect(within(article).getByRole('button', { name: 'Send' })).toBeDisabled()
    } finally {
      act(() => { store.dispatch(sseSlots([])) })
    }
  })

  it('says the answer is on its way while it is, so another card is not locked without a reason', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    post.mockImplementation(() => new Promise<Response>(() => {}))
    mount()
    fireEvent.click(within(await openCard()).getByRole('button', { name: 'Send' }))
    const next = await openCard('Second card')
    expect(within(next).getByTestId('decision-card-wait')).toHaveTextContent('Your answer is on its way.')
    expect(within(next).getByRole('button', { name: 'Send' })).toBeDisabled()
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
    expect(screen.queryByText('Your answer did not reach the Bot. Check the connection, then press Send again.')).toBeNull()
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
    ['decision_card_answering', 409, "This card was already answered. Find its answer in the Bot's chat."],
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

  it('shows the done face at once and puts the card back with a line when the send fails', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    let fail: (e: unknown) => void = () => {}
    post.mockImplementation(() => new Promise<Response>((_ok, no) => { fail = no }))
    mount()
    const press = within(await openCard()).getByRole('button', { name: 'Send' })
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    fireEvent.click(press)
    expect(await screen.findByTestId('decision-done-face')).toHaveTextContent('Use B')
    await act(async () => { fail(new TypeError('Failed to fetch')) })
    expect(await screen.findByText('Your answer did not reach the Bot. Check the connection, then press Send again.')).toBeInTheDocument()
    expect(labels()).toEqual(['Which page?', 'Second card'])
    expect(screen.queryByTestId('decision-done-face')).toBeNull()
    expect(screen.getByTestId('decision-tray-count-n')).toHaveTextContent('2')
  })

  it.each([
    ['checkpoint_failed', 503, 'Your answer did not reach the Bot. Check the connection, then press Send again.'],
    ['card_send_slot_busy', 409, 'The Bot is still working in its chat. Wait for its reply, then press Send again.'],
    ['card_send_pending_decision', 409, 'The Bot is waiting on an approval or a question in its chat. Answer that first, then press Send again.'],
    ['card_send_rate_limited', 429, 'Too many answers went out in a short time. Wait a moment, then press Send again.'],
  ])('puts the card back with its reason for %s', async (code, status, text) => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()])
    refuseWith(code, status)
    mount()
    const press = within(await openCard()).getByRole('button', { name: 'Send' })
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    fireEvent.click(press)
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: 'Which page?' })).toBeInTheDocument()
  })

  it('keeps a card gone that a newer frame removed when the send then fails', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card()], 5)
    let fail: (e: unknown) => void = () => {}
    post.mockImplementation(() => new Promise<Response>((_ok, no) => { fail = no }))
    const { qc } = mount()
    const press = within(await openCard()).getByRole('button', { name: 'Send' })
    get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    fireEvent.click(press)
    act(() => applyDecisionCardsFrame(qc, body([], 6)))
    await act(async () => { fail(new TypeError('Failed to fetch')) })
    await waitFor(() => expect(qc.isFetching({ queryKey: ['decision-cards'] })).toBe(0))
    await waitFor(() => expect(screen.queryByRole('article', { name: 'Which page?' })).toBeNull(), { timeout: LEFT })
  })

  it('sends one answer for a double press', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card(), second()])
    post.mockImplementation(() => new Promise<Response>(() => {}))
    mount()
    const a = within(await openCard()).getByRole('button', { name: 'Send' })
    fireEvent.click(a)
    fireEvent.click(a)
    const next = await openCard('Second card')
    fireEvent.click(within(next).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  })

  it('opens the Bot\'s page inside the card, closed at first, and renders no element its markup, script or widget block names', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    listing([card({ has_body: true })])
    get.mockImplementation((url: string) => Promise.resolve(new Response(JSON.stringify(
      url.includes('/frame')
        ? { html: '<p>Plan <b>B</b></p><script>window.__pwned = 1</script><img src=x onerror="window.__pwned = 2"><iframe src="https://example.com"></iframe>\n\n<mcwidget title="W">\n<p>w</p><script>window.__pwned = 3</script>\n</mcwidget>\n' }
        : body([card({ has_body: true })], 1),
    ))))
    mount()
    const article = await openCard()
    const toggle = within(article).getByRole('button', { name: 'Show details' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('decision-card-page')).toBeNull()
    fireEvent.click(toggle)
    const page = await screen.findByTestId('decision-card-page')
    expect(await within(page).findByText(/Plan/)).toBeInTheDocument()
    expect(page.querySelector('script, iframe, img, [onerror]')).toBeNull()
    expect(page.textContent).toContain('window.__pwned = 3')
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
    expect(within(article).getByRole('button', { name: 'Hide details' })).toHaveAttribute('aria-expanded', 'true')
    // The page asked for is this open's: one the Bot opened again under the id is another.
    expect(get.mock.calls.map(c => c[0]).filter((u: string) => u.includes('/frame'))).toEqual([
      `/api/decision-cards/${'a'.repeat(32)}/frame?open=open-1`,
    ])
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

    it('stops the flight and the closing slot when the answer is refused after take-off', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      motion.reduced = false
      listing([card(), second()])
      let fail: (e: unknown) => void = () => {}
      post.mockImplementation(() => new Promise<Response>((_ok, no) => { fail = no }))
      mount()
      const article = await openCard()
      get.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
      await waitFor(() => expect(launched).toEqual(['a'.repeat(32)]), { timeout: HOLD_MS * 4 })
      await act(async () => { fail(new TypeError('Failed to fetch')) })
      expect(await screen.findByText('Your answer did not reach the Bot. Check the connection, then press Send again.')).toBeInTheDocument()
      const slot = screen.getAllByTestId('decision-card-slot')[0]
      expect(slot).toHaveAttribute('data-card-id', 'a'.repeat(32))
      // Back at its resting width, not the width the stopped slide had reached.
      expect(slot.style.width).toBe('164px')
      expect(screen.getByRole('button', { name: 'Which page?' })).toBeInTheDocument()
      // Its small face shows again: the open motion left it hidden.
      expect(within(slot).getByTestId('decision-card-small').style.opacity).toBe('')
    })

    it('under reduced motion shows the done face, then the card is gone and the count right, with no flight', async () => {
      flags.add(PREVIEW_DECISION_CARDS)
      listing([card(), second()])
      mount()
      const article = await openCard()
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      listing([second()])
      fireEvent.click(within(article).getByRole('button', { name: 'Send' }))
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
      fireEvent.click(screen.getByRole('button', { name: 'Third card' }))
      expect(launched).toEqual(['a'.repeat(32)])
    })
  })
})
