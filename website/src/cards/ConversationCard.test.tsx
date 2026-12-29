/**
 * Change cards, drawn in the conversation at the row the agent proposed them in:
 * every kind has a fixed renderer, the widen gate, the secret value reaching
 * only `/api/secrets`, plan steps sent in order with the card headers, the
 * result line's undo and focus, an expired card disabled, the browser never
 * claiming success on its own, and a row whose card the store no longer holds
 * drawing its own recorded outcome.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MEMBER_GOALS_QUERY_PREFIX, MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { store as reduxStore } from '../store'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import '../api/client'
import { i18nT } from '../i18n/t'
import { applyCardUpdate, cardsQueryKey, CARD_KINDS, type Card, type CardChange } from '../api/cards'
import { CARD_REGISTRY } from './cardRegistry'
import { fillBody } from './runPlan'
import ConversationCard, { CardRecordLine, readCardRef } from './ConversationCard'
import { cardsRereadMs } from './useChangeCards'
import { answerWindow, STOPPED_LINE_GRACE_MS } from './ChangeCard'
import type { ChatMessage } from '../types'
import { CardAuthorContext, cardProposer } from './cardAuthor'
import { mergeRenderers, resolveRenderer } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { invalidateRefreshQueries } from '../hooks/useWebSocket'
import { toolMeta } from '../components/crew/toolMeta'

const L = (k: string, v?: Record<string, unknown>) => i18nT(`components.changeCards.${k}`, v)
const SLOT = 'slot-A'
/** The frozen wall clock every test runs at (noon UTC, so "tomorrow" is a day out in every zone). */
const NOW = Date.UTC(2026, 0, 15, 12)
const SECRET = 'sk-live-THE-VALUE-123'
/** The proposer label waits on two reads in a row: the card store, then the
 *  roster the live card enables. Each wait on it names this bound. */
const ROSTER_CHAIN = { timeout: 5_000 }

const card = (over: Partial<Card> = {}): Card => ({
  id: 'c1',
  slot_key: SLOT,
  kind: 'setting.change',
  revision: 1,
  status: 'pending',
  risk: 'normal',
  title: 'Shorter replies',
  changes: [{ label: 'Reply length', before: 'standard', after: 'brief' }],
  editable: [],
  params: { path: 'chat.verbosity', value: 'brief' },
  plan: {
    apply: [{ method: 'PATCH', path: '/api/config/kirocrew', body: { path: 'chat.verbosity', value: 'brief' } }],
    undo: [{ method: 'PATCH', path: '/api/config/kirocrew', body: { path: 'chat.verbosity', value: 'standard' } }],
  },
  created_at: 1_700_000_000,
  expires_at: NOW + 3_600_000,
  ...over,
})

type Call = { method: string; url: string; body: string; headers: Record<string, string> }
let calls: Call[]
let pending: Card[]
let fetchSpy: ReturnType<typeof vi.spyOn>
let qc: QueryClient

/** The transcript row the gateway writes for a proposed card. */
const row = (c: Pick<Card, 'id' | 'kind' | 'title' | 'status'> & { slot_key?: string }, over: Record<string, unknown> = {}): ChatMessage => ({
  role: 'card',
  content: c.title,
  cls: 'msg msg-card',
  ts: '2026-10-03T10:00:00Z',
  meta: { mid: `m-${c.id}`, card: { surface: 'change', id: c.id, slot: c.slot_key ?? SLOT, kind: c.kind, title: c.title, status: c.status, ...over } },
})

/** One conversation row per card the store serves, as the transcript holds them. */
function renderCards(rows: ChatMessage[] = pending.map(c => row(c)), queries: { staleTime?: number } = {}, client?: QueryClient) {
  qc = client ?? new QueryClient({ defaultOptions: { queries: { retry: false, ...queries } } })
  return render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          {rows.map(m => <ConversationCard key={String(m.meta?.mid)} message={m} slot={SLOT} />)}
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

/** Every request the page made, captured at the fetch boundary. */
function recordFetches() {
  const real = globalThis.fetch
  fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    const headers: Record<string, string> = {}
    new Headers(init?.headers).forEach((v, k) => { headers[k.toLowerCase()] = v })
    calls.push({ method: (init?.method ?? 'GET').toUpperCase(), url, body: typeof init?.body === 'string' ? init.body : '', headers })
    return real(input, init)
  })
}

const stepCalls = () => calls.filter(c => c.headers['x-card-id'])

beforeEach(() => {
  // One frozen clock for every test: the card reads Date for its expiry and run time.
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  calls = []
  pending = []
  server.use(
    http.get('/api/cards/pending', () => HttpResponse.json({ cards: pending })),
    http.post('/api/cards/:id/preview', async ({ request, params }) => {
      const body = (await request.json()) as { params: Record<string, unknown> }
      const prev = pending.find(c => c.id === params.id) as Card
      const next = { ...prev, revision: prev.revision + 1, params: body.params }
      pending = [next]
      return HttpResponse.json({ card: next })
    }),
    http.post('/api/cards/:id/cancel', ({ params }) => {
      const next = { ...(pending.find(c => c.id === params.id) as Card), status: 'cancelled' as const }
      pending = [next]
      return HttpResponse.json({ card: next })
    }),
    http.patch('/api/config/kirocrew', () => HttpResponse.json({ ok: true })),
    http.post('/api/agents', () => HttpResponse.json({ ok: true })),
    http.post('/api/crons', () => HttpResponse.json({ ok: true, id: 'job1' })),
    http.post('/api/secrets', () => HttpResponse.json({ ok: true })),
  )
  recordFetches()
})

afterEach(() => {
  fetchSpy.mockRestore()
  vi.useRealTimers()
})

describe('card registry', () => {
  it('has a fixed renderer and wording for every contract kind', () => {
    expect(Object.keys(CARD_REGISTRY).sort()).toEqual([...CARD_KINDS].sort())
    for (const kind of CARD_KINDS) {
      const spec = CARD_REGISTRY[kind]
      expect(spec.Body, kind).toBeTypeOf('function')
      for (const label of [spec.label(), spec.primary()]) {
        expect(label, kind).not.toMatch(/^components\.changeCards\./)
        expect(label.length, kind).toBeGreaterThan(0)
      }
    }
  })

  it('renders every kind as a card with its own primary action', async () => {
    pending = CARD_KINDS.map((kind, i) => card({ id: `k${i}`, kind, created_at: 1_700_000_000 + i }))
    renderCards()
    await waitFor(() => expect(screen.getAllByTestId('change-card')).toHaveLength(CARD_KINDS.length))
    for (const kind of CARD_KINDS) expect(screen.getAllByText(CARD_REGISTRY[kind].primary(pending.find(c => c.kind === kind))).length).toBeGreaterThan(0)
  })

  it('fills only the declared fields, from the user or an earlier step response', () => {
    const step = {
      method: 'POST', path: '/api/crons',
      body: { name: 'radar', member_id: '{{step0.member_id}}', note: '{{user:value}}', keep: '{{user:value}}' },
      fill: [{ field: 'member_id', source: 'step' as const, step: 0, key: 'member_id' }, { field: 'note', source: 'user' as const }],
    }
    expect(fillBody(step, { value: SECRET, note: 'typed' }, [{ member_id: 'm-7', other: 'x' }]))
      .toEqual({ name: 'radar', member_id: 'm-7', note: 'typed', keep: '{{user:value}}' })
    const plain = { method: 'POST', path: '/api/agents', body: { a: 1 } }
    expect(fillBody(plain, { value: SECRET }, [])).toBe(plain.body)
  })
})

describe('card layout', () => {
  const INSET = /(^|\s)(?:[a-z0-9@[\]:-]*:)?-?(?:p[xlrse]|m[xlrse])-/

  it('names the mate that proposed it, and Kiro Crew outside a mate chat', async () => {
    pending = [card({ reason: 'You asked for shorter replies.' })]
    const rows = pending.map(c => row(c))
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = render(
      <Provider store={reduxStore}>
        <QueryClientProvider client={qc}>
          <MemoryRouter>
            <CardAuthorContext.Provider value="Pebble">
              {rows.map(m => <ConversationCard key={String(m.meta?.mid)} message={m} slot={SLOT} />)}
            </CardAuthorContext.Provider>
          </MemoryRouter>
        </QueryClientProvider>
      </Provider>,
    )
    expect(await view.findByText(L('reason_label', { name: 'Pebble' }))).toBeInTheDocument()
    view.unmount()
    renderCards()
    expect(await screen.findByText(L('reason_label', { name: 'Kiro Crew' }))).toBeInTheDocument()
  })

  it('puts every block of a card on one left edge: no child adds its own inset', async () => {
    pending = [card({ risk: 'widen', reason: 'You asked for shorter replies.', changes: [{ label: 'Hidden models', add: [], remove: ['m-1'] }] })]
    renderCards()
    const body = await screen.findByTestId('change-card-body')
    const footer = screen.getByTestId('change-card-footer')
    // The body and the footer are siblings with the same inset; the footer's
    // divider is its own top border, so it spans the full card width.
    expect(body.parentElement).toBe(footer.parentElement)
    expect(body.className).toMatch(/(^|\s)px-4(\s|$)/)
    expect(footer.className).toMatch(/(^|\s)px-4(\s|$)/)
    expect(footer.className).toContain('border-t')
    const blocks = [
      screen.getByTestId('change-card-header'),
      screen.getByRole('heading', { level: 3 }),
      screen.getByTestId('change-card-rows'),
      screen.getByTestId('change-card-reason'),
      ...screen.getAllByTestId('change-card-rows').flatMap(r => Array.from(r.querySelectorAll<HTMLElement>('[data-card-row]'))),
    ]
    for (const el of blocks) {
      expect(el.parentElement === body || el.closest('[data-testid="change-card-rows"]')).toBeTruthy()
      expect(el.className, el.outerHTML.slice(0, 80)).not.toMatch(INSET)
    }
    // The risk callout is the one boxed block: its BOX starts on the same edge
    // (no margin of its own), and the widen acknowledgment sits inside it.
    const risk = screen.getByTestId('change-card-risk')
    expect(risk.parentElement).toBe(body)
    expect(risk.className).not.toMatch(/(^|\s)-?m[xlrse]-/)
    expect(risk.contains(screen.getByTestId('change-card-widen-ack'))).toBe(true)
    // The reason is plain text on the card, not a boxed inset.
    expect(screen.getByTestId('change-card-reason').className).not.toMatch(/bg-|rounded/)
  })

  it('adds no horizontal margin at the conversation row: the row is the message column', async () => {
    pending = [card()]
    renderCards()
    const root = await screen.findByTestId('conversation-card')
    expect(root.className).not.toMatch(INSET)
    expect(root.contains(await screen.findByTestId('change-card'))).toBe(true)
  })
})

describe('shared change card layout', () => {
  it('puts the expiry in the header row beside the kind, not alone under the title', async () => {
    pending = [card({ kind: 'crewmate.goal', title: 'Add a goal for Pebble' })]
    renderCards()
    const expires = await screen.findByTestId('change-card-expires')
    const header = screen.getByTestId('change-card-header')
    expect(expires.parentElement).toBe(header)
    expect(header.contains(screen.getByTestId('change-card-kind'))).toBe(true)
    // The title is below the header row and holds no clock of its own.
    const heading = screen.getByRole('heading', { level: 3 })
    expect(header.contains(heading)).toBe(false)
    expect(heading.parentElement).toBe(screen.getByTestId('change-card-body'))
    // Muted small text, pushed right only once the card is wide enough.
    expect(header.className).toMatch(/text-\[12px\]/)
    expect(header.className).toContain('text-muted')
    expect(header.className).toContain('flex-wrap')
    expect(expires.className).toContain('@min-[480px]:ml-auto')
    // The clock names what runs out (the chance to answer), in one short line.
    expect(expires.textContent).toBe('Answer within 1h')
  })

  it('words the answer window as one truncated narrow unit', () => {
    expect(answerWindow(22 * 3_600_000 + 59 * 60_000)).toBe('22h')
    expect(answerWindow(2 * 86_400_000 + 5 * 3_600_000)).toBe('2d')
    expect(answerWindow(45 * 60_000 + 30_000)).toBe('45m')
    expect(answerWindow(20_000)).toBe('1m')
  })

  it('draws the reason as one more label | value row of the same grid as the change rows', async () => {
    pending = [card({ reason: 'You asked for shorter replies.' })]
    renderCards()
    const reason = await screen.findByTestId('change-card-reason')
    const rows = screen.getByTestId('change-card-rows')
    expect(reason.parentElement).toBe(rows)
    expect(reason.hasAttribute('data-card-row')).toBe(true)
    const changeRow = within(rows).getByTestId('change-card-value').closest('[data-card-row]') as HTMLElement
    expect(reason.className).toBe(changeRow.className)
    const [label, value] = Array.from(reason.children) as HTMLElement[]
    expect(label.textContent).toBe(L('reason_label', { name: 'Kiro Crew' }))
    expect(label.className).toBe((changeRow.children[0] as HTMLElement).className)
    expect(value.textContent).toBe('You asked for shorter replies.')
  })

  it('shows an add without "(empty) →" on the card itself', async () => {
    pending = [card({ kind: 'crewmate.goal', title: 'Add a goal for Pebble', changes: [{ field: 'goal', label: 'Goal 1', number: 1, before: null, after: 'Ship the beta' }] })]
    renderCards()
    const value = await screen.findByTestId('change-card-value')
    expect(value.textContent).toBe('Ship the beta')
  })

  it("labels the reason with the crewmate that proposed the card, read from the card's slot", async () => {
    server.use(http.get('*/v1/crew/owner/bots', () => HttpResponse.json({ members: [
      { name: 'scout-agent', slug: 'scout', slot_key: SLOT, running: false, display_name: 'Scout' },
      { name: 'pebble', slug: 'pebble', slot_key: 'slot-other', running: false },
    ] })))
    pending = [card({ kind: 'crewmate.goal', title: 'Add a goal for "Scout"', reason: 'You asked for it.' })]
    renderCards()
    // Not inside any crewmate chat: the proposer still comes from the card.
    expect(await screen.findByText(L('reason_label', { name: 'Scout' }), {}, ROSTER_CHAIN)).toBeInTheDocument()
    expect(screen.queryByText(L('reason_label', { name: 'Kiro Crew' }))).toBeNull()
  })

  it('names the first Bot as the roster shows it, never by its key, when it has no display name', async () => {
    server.use(http.get('*/v1/crew/owner/bots', () => HttpResponse.json({ members: [
      { name: 'mate', slug: 'mate', slot_key: SLOT, running: false },
    ] })))
    pending = [card({
      kind: 'crewmate.check_ins',
      title: 'Set the check-ins for “Bot”',
      reason: 'You asked for a daily nudge.',
      changes: [{ field: 'daily', label: 'Daily Goal Reminder', before: false, after: true }],
      params: { member: 'mate', daily: true },
    })]
    renderCards()
    const shown = i18nT('components.assistantWelcome.default_name')
    expect(await screen.findByText(L('reason_label', { name: shown }), {}, ROSTER_CHAIN)).toBeInTheDocument()
    expect(screen.queryByText(L('reason_label', { name: 'mate' }))).toBeNull()
  })

  it('keeps a typed secret when the proposer resolves after the card is drawn', async () => {
    let release!: () => void
    const gate = new Promise<void>(r => { release = r })
    server.use(http.get('*/v1/crew/owner/bots', async () => {
      await gate
      return HttpResponse.json({ members: [{ name: 'scout', slug: 'scout', slot_key: SLOT, running: false, display_name: 'Scout' }] })
    }))
    pending = [card({
      kind: 'secret.save',
      title: 'Save GITHUB_TOKEN',
      reason: 'You asked me to store it.',
      editable: ['value'],
      params: { name: 'GITHUB_TOKEN' },
      plan: {
        apply: [{ method: 'POST', path: '/api/secrets', body: { name: 'GITHUB_TOKEN', value: '{{user:value}}' }, fill: [{ field: 'value', source: 'user' }] }],
        undo: [{ method: 'DELETE', path: '/api/secrets/GITHUB_TOKEN' }],
      },
    })]
    renderCards()
    const input = await screen.findByTestId('change-card-input-value') as HTMLInputElement
    expect(screen.getByText(L('reason_label', { name: 'Kiro Crew' }))).toBeInTheDocument()
    fireEvent.change(input, { target: { value: SECRET } })
    release()
    expect(await screen.findByText(L('reason_label', { name: 'Scout' }), {}, ROSTER_CHAIN)).toBeInTheDocument()
    // The same input element, still holding what was typed: nothing remounted.
    expect(screen.getByTestId('change-card-input-value')).toBe(input)
    expect(input.value).toBe(SECRET)
  })

  it('says so beside the card when the crewmate list cannot be read, and keeps the card', async () => {
    server.use(http.get('*/v1/crew/owner/bots', () => HttpResponse.json({ error: 'roster down' }, { status: 500 })))
    pending = [card({ reason: 'You asked for shorter replies.' })]
    renderCards()
    expect(await screen.findByTestId('change-card-roster-error', {}, ROSTER_CHAIN)).toBeInTheDocument()
    expect(screen.getByTestId('change-card-apply')).toBeInTheDocument()
    expect(screen.getByText(L('reason_label', { name: 'Kiro Crew' }))).toBeInTheDocument()
  })

  // A re-read of a roster that never loaded clears `error` while it runs (the
  // failed read re-reads every 30s): the notice and its text hold through it.
  it('keeps the crewmate list notice up while the failed list re-reads', async () => {
    let hang = false
    let reads = 0
    server.use(http.get('*/v1/crew/owner/bots', async () => {
      reads += 1
      if (hang) await new Promise<never>(() => {})
      return HttpResponse.json({ error: 'roster down' }, { status: 500 })
    }))
    pending = [card({ reason: 'You asked for shorter replies.' })]
    renderCards()
    const notice = await screen.findByTestId('change-card-roster-error', {}, ROSTER_CHAIN)
    const text = notice.textContent
    hang = true
    const before = reads
    void qc.refetchQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
    await waitFor(() => expect(reads).toBe(before + 1))
    expect(qc.getQueryState(MEMBERS_ROSTER_QUERY_KEY)?.fetchStatus).toBe('fetching')
    expect(screen.getByTestId('change-card-roster-error').textContent).toBe(text)
  })

  it('keeps the product name for a card the main assistant proposed, and while the roster is unknown', async () => {
    server.use(http.get('*/v1/crew/owner/bots', () => HttpResponse.json({ members: [
      { name: 'scout', slug: 'scout', slot_key: 'member-scout', running: false, display_name: 'Scout' },
    ] })))
    pending = [card({ reason: 'You asked for shorter replies.' })]
    renderCards()
    expect(await screen.findByText(L('reason_label', { name: 'Kiro Crew' }))).toBeInTheDocument()
    await waitFor(() => expect(qc.getQueryData(MEMBERS_ROSTER_QUERY_KEY)).toBeTruthy(), ROSTER_CHAIN)
    expect(screen.getByText(L('reason_label', { name: 'Kiro Crew' }))).toBeInTheDocument()
    expect(cardProposer(SLOT, undefined)).toBeNull()
    expect(cardProposer('', [])).toBeNull()
  })

  it('hides Affects when it names only the member the title already names', async () => {
    pending = [card({ kind: 'crewmate.goal', title: 'Add a goal for "Scout"', scope: { count: 1, members: ['Scout'], only_this_member: true } })]
    renderCards()
    await screen.findByTestId('change-card-rows')
    expect(screen.queryByText(L('scope_label'))).toBeNull()
    expect(screen.queryByText('Scout')).toBeNull()
  })

  it('keeps Affects when it reaches anyone the title does not name', async () => {
    for (const scope of [
      { count: 1, members: ['Scout'] },
      { count: 2, members: ['Scout', 'Pebble'] },
      { count: 1, members: ['Pebble'], only_this_member: true },
      { count: 3, members: ['Scout'] },
    ]) {
      pending = [card({ kind: 'crewmate.goal', title: 'Add a goal for "Scout"', scope })]
      const view = renderCards()
      await screen.findByTestId('change-card-rows')
      expect(screen.getByText(L('scope_label'))).toBeTruthy()
      view.unmount()
    }
  })

  it('labels the generic decline as a bare verb, the same shape as the accept button', async () => {
    pending = [card({ kind: 'crewmate.goal', title: 'Add a goal for Pebble' })]
    renderCards()
    const decline = await screen.findByTestId('change-card-cancel')
    expect(decline.textContent).toBe(L('cancel'))
    expect(L('cancel')).toBe('Decline')
    expect(screen.getByTestId('change-card-apply').textContent).toBe(L('primary_crewmate_goal'))
  })

  // A muted, borderless label beside the filled accept button reads as
  // disabled, so the footer's decline and dismiss are the shared secondary
  // Btn as it is drawn, with only the 44px height added.
  it('draws the decline and the dismiss as the shared secondary button, not muted', async () => {
    pending = [card({ id: 'k1' }), card({ id: 'k2', expires_at: NOW - 1000 })]
    renderCards()
    const buttons = [await screen.findByTestId('change-card-cancel'), await screen.findByTestId('change-card-dismiss')]
    for (const button of buttons) {
      const classes = button.className.split(/\s+/)
      expect(classes).not.toContain('text-muted')
      expect(classes).toEqual(expect.arrayContaining(['text-text', 'border-border']))
    }
  })
})

describe('change card', () => {
  it('re-reads the mate roster once a mate card has run, so the sidebar count moves', async () => {
    pending = [card({
      kind: 'crewmate.create',
      plan: { apply: [{ method: 'POST', path: '/api/agents', body: { name: 'radar' } }], undo: null },
    })]
    renderCards()
    const spy = vi.spyOn(qc, 'invalidateQueries')
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    await waitFor(() => expect(spy.mock.calls.some(([f]) =>
      JSON.stringify((f as { queryKey?: unknown })?.queryKey) === JSON.stringify(MEMBERS_ROSTER_QUERY_KEY))).toBe(true))
  })

  it('re-reads the Goals record once a milestones card has run, so an open Goals tab updates', async () => {
    pending = [card({
      kind: 'crewmate.key_results',
      plan: { apply: [{ method: 'PUT', path: '/api/members/scout/goals/key-results', body: { member: 'scout', items: [] } }], undo: null },
    })]
    renderCards()
    const spy = vi.spyOn(qc, 'invalidateQueries')
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    await waitFor(() => expect(spy.mock.calls.some(([f]) =>
      JSON.stringify((f as { queryKey?: unknown })?.queryKey) === JSON.stringify(MEMBER_GOALS_QUERY_PREFIX))).toBe(true))
  })

  it('sends the plan steps in order with the card headers and waits for the gateway verdict', async () => {
    pending = [card({
      kind: 'crewmate.create',
      revision: 3,
      plan: {
        apply: [
          { method: 'POST', path: '/api/agents', body: { name: 'radar' } },
          { method: 'POST', path: '/api/crons', body: { name: 'radar', cron_expr: '0 9 * * 1-5' } },
        ],
        undo: null,
      },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    await waitFor(() => expect(stepCalls()).toHaveLength(2))
    const [a, b] = stepCalls()
    expect([a.method, a.url, JSON.parse(a.body)]).toEqual(['POST', '/api/agents', { name: 'radar' }])
    expect([b.method, b.url]).toEqual(['POST', '/api/crons'])
    expect(a.headers).toMatchObject({ 'x-card-id': 'c1', 'x-card-revision': '3', 'x-card-op': 'apply', 'x-card-step': '0' })
    expect(b.headers).toMatchObject({ 'x-card-op': 'apply', 'x-card-step': '1' })
    // Nothing local marks it done: still the full card until the gateway says so.
    await waitFor(() => expect(screen.getByTestId('change-card-apply')).toBeTruthy())
    expect(screen.queryByTestId('change-card-result')).toBeNull()
    act(() => applyCardUpdate(qc, { ...pending[0], status: 'applied', result: { summary: 'Created radar' } }))
    // The applied line is the dashboard's, never the gateway's English summary.
    expect(await screen.findByText(L('result_applied', { title: 'Shorter replies' }))).toBeTruthy()
    expect(screen.queryByText('Created radar')).toBeNull()
  })

  it('stops at the first refused step', async () => {
    server.use(http.post('/api/agents', () => HttpResponse.json({ error: 'name taken' }, { status: 409 })))
    pending = [card({
      kind: 'crewmate.create',
      plan: { apply: [{ method: 'POST', path: '/api/agents', body: {} }, { method: 'POST', path: '/api/crons', body: {} }], undo: null },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    await waitFor(() => expect(screen.getByTestId('change-card-error').textContent).toBeTruthy())
    expect(stepCalls().map(c => c.url)).toEqual(['/api/agents'])
  })

  it.each([
    ['bot_deleted', 'refusal_hook_bot_deleted'],
    ['folder_moved', 'refusal_hook_folder_moved'],
  ])('leaves one control after a %s refusal, and a way to ask for a new card', async (code, key) => {
    server.use(
      http.post('/api/hooks', () => HttpResponse.json({ error: 'gone', code }, { status: 409 })),
      http.post('/api/cards/:id/cancel', () => HttpResponse.json({ card: { ...pending[0], status: 'cancelled' } })),
      http.post('/api/cards/:id/dismiss', () => HttpResponse.json({ ok: true })),
    )
    pending = [card({ kind: 'hook.create', plan: { apply: [{ method: 'POST', path: '/api/hooks', body: {} }], undo: null } })]
    reduxStore.dispatch({ type: 'chat/stageToMainComposer', payload: null })
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    const notice = () => screen.getByTestId('change-card-error')
    await waitFor(() => expect(notice().textContent).toContain(L(key)))
    // No press, no Decline: the line's ✕ is the card's one control.
    expect(screen.queryByTestId('change-card-apply')).toBeNull()
    expect(screen.queryByTestId('change-card-cancel')).toBeNull()
    expect(screen.queryByTestId('change-card-dismiss')).toBeNull()
    expect(screen.queryByTestId('change-card-footer')).toBeNull()
    // The way forward stages a request in this chat's box and sends nothing.
    fireEvent.click(within(notice()).getByRole('button', { name: L('ask_new_card') }))
    expect(reduxStore.getState().chat.mainComposerAppend).toEqual({ slot: SLOT, text: L('ask_new_card_prompt') })
    fireEvent.click(within(notice()).getByRole('button', { name: L('dismiss_card') }))
    await waitFor(() => expect(calls.map(c => c.url)).toContain('/api/cards/c1/dismiss'))
  })

  it('names the bot to ask, and the folder that moved, when the card knows them', async () => {
    server.use(http.post('/api/hooks', () => HttpResponse.json({ error: 'moved', code: 'folder_moved' }, { status: 409 })))
    pending = [card({
      kind: 'hook.create',
      editable: ['scope_bot', 'scope_folder'],
      params: { offer_bot: 'm-1', offer_folder: '/work/repo', scope_bot: '', scope_folder: '/work/repo' },
      changes: [{ field: 'hook_scope_offer', label: 'Runs in', bot: 'm-1', bot_name: 'Ray Bot', folder: '/work/repo', after: { bot: '', folder: '/work/repo' } } as never],
      plan: { apply: [{ method: 'POST', path: '/api/hooks', body: {} }], undo: null },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    const notice = () => screen.getByTestId('change-card-error')
    await waitFor(() => expect(notice().textContent).toContain(L('refusal_hook_folder_moved_named', { folder: '/work/repo' })))
    expect(within(notice()).getByRole('button', { name: L('ask_bot_new_card', { name: 'Ray Bot' }) })).toBeTruthy()
    // No tick can lead to a press any more.
    for (const id of ['change-card-hook-scope-bot', 'change-card-hook-scope-folder', 'change-card-hook-scope-all']) {
      expect((screen.getByTestId(id) as HTMLInputElement).disabled, id).toBe(true)
    }
  })

  it('keeps Create after a refusal a retry can clear, and shows the next failure again', async () => {
    server.use(http.post('/api/hooks', () => HttpResponse.json({ error: 'busy', code: 'card_busy' }, { status: 409 })))
    pending = [card({ kind: 'hook.create', plan: { apply: [{ method: 'POST', path: '/api/hooks', body: {} }], undo: null } })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    const error = () => screen.queryByTestId('change-card-error')?.textContent ?? ''
    await waitFor(() => expect(error()).toContain(L('refusal_card_busy')))
    fireEvent.click(within(screen.getByTestId('change-card-error')).getByRole('button'))
    expect(error()).toBe('')
    await waitFor(() => expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByTestId('change-card-apply'))
    await waitFor(() => expect(error()).toContain(L('refusal_card_busy')))
  })

  it('names the deleted bot when the card knows it', async () => {
    server.use(http.post('/api/hooks', () => HttpResponse.json({ error: 'gone', code: 'bot_deleted' }, { status: 409 })))
    pending = [card({
      kind: 'hook.create',
      changes: [{ field: 'hook_scope_offer', label: 'Runs in', bot: 'm-1', bot_name: 'Release Helper', folder: '', after: { bot: 'm-1', folder: '' } } as unknown as CardChange],
      plan: { apply: [{ method: 'POST', path: '/api/hooks', body: {} }], undo: null },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    await waitFor(() => expect(screen.getByTestId('change-card-error').textContent).toContain(i18nT('components.changeCards.refusal_hook_bot_deleted_named', { name: 'Release Helper' })))
    // The deleted bot is never named as the one to ask.
    const notice = screen.getByTestId('change-card-error')
    expect(within(notice).getByRole('button', { name: L('ask_new_card') })).toBeTruthy()
    expect(notice.textContent).not.toContain(L('ask_bot_new_card', { name: 'Release Helper' }))
    // The card's one control says what it does where a pointer user reads it.
    expect(within(notice).getByRole('button', { name: L('dismiss_card') }).textContent).toBe(L('dismiss_card'))
  })

  it('reads what a hook does above the warning, and keeps the other rows below it', async () => {
    pending = [card({
      kind: 'hook.create',
      risk: 'code_exec',
      changes: [
        { field: 'hook_matcher', label: 'Runs before', after: 'execute_bash' },
        { field: 'hook_does', label: 'Does', after: 'Stops git checkout in /work/repo' },
        { field: 'hook_effect', label: 'When it matches', after: 'can_stop' },
        { field: 'hook_command', label: 'Command', after: 'exit 0' },
      ],
      plan: { apply: [{ method: 'POST', path: '/api/hooks', body: {} }], undo: null },
    })]
    renderCards()
    const lead = await screen.findByTestId('change-card-lead')
    // The bot's words, then the system's: what happens when the hook matches.
    const said = lead.textContent ?? ''
    const effect = L('hook_effect_can_stop', { runs_before: L('field_hook_matcher') })
    expect(said.indexOf('Stops git checkout')).toBeLessThan(said.indexOf(effect))
    expect(said).toContain(L('field_hook_effect'))
    // It names the card's own Runs before row, never "the call" or "matches".
    expect(effect).toContain(L('field_hook_matcher'))
    expect(effect).not.toMatch(/\bcall\b|\bmatch/i)
    expect(screen.getByTestId('change-card-risk').textContent).not.toMatch(/\bcall\b|\bmatch/i)
    const risk = screen.getByTestId('change-card-risk')
    const rows = screen.getByTestId('change-card-rows')
    expect(lead.textContent).toContain('Stops git checkout in /work/repo')
    expect(lead.compareDocumentPosition(risk) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(risk.compareDocumentPosition(rows) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(rows.textContent).not.toContain('Stops git checkout')
    expect(rows.textContent).toContain(toolMeta('execute_bash').label)
    // The warning names where the hook is turned off, as a link to the Hooks page.
    expect(within(risk).getByTestId('change-card-hooks-link').getAttribute('href')).toBe('/hooks')
  })

  it('links a created hook\'s result line to the Hooks page', async () => {
    pending = [card({
      kind: 'hook.create',
      risk: 'code_exec',
      status: 'applied',
      changes: [{ field: 'hook_command', label: 'Command', after: 'exit 0' }],
      plan: { apply: [{ method: 'POST', path: '/api/hooks', body: {} }], undo: null },
    })]
    renderCards()
    const link = await screen.findByTestId('change-card-result-link')
    expect(link.getAttribute('href')).toBe('/hooks')
    expect(link.textContent).toBe(i18nT('pages.hooksPage.hooks'))
  })

  it('shows a refused tick again after the person closed the same refusal', async () => {
    server.use(http.post('/api/cards/:id/preview', () => HttpResponse.json({ error: 'busy', code: 'card_busy' }, { status: 409 })))
    pending = [card({
      kind: 'hook.create',
      editable: ['scope_bot', 'scope_folder'],
      params: { offer_bot: 'm-1', offer_folder: '/work/repo', scope_bot: 'm-1', scope_folder: '' },
      changes: [{ field: 'hook_scope_offer', label: 'Runs in', bot: 'm-1', bot_name: 'Ray Bot', folder: '/work/repo', after: { bot: 'm-1', folder: '' } } as never],
      plan: { apply: [{ method: 'POST', path: '/api/hooks', body: {} }], undo: null },
    })]
    renderCards()
    const error = () => screen.queryByTestId('change-card-error')?.textContent ?? ''
    fireEvent.click(await screen.findByTestId('change-card-hook-scope-folder'))
    await waitFor(() => expect(error()).toContain(L('refusal_card_busy')))
    fireEvent.click(within(screen.getByTestId('change-card-error')).getByRole('button'))
    expect(error()).toBe('')
    fireEvent.click(screen.getByTestId('change-card-hook-scope-folder'))
    await waitFor(() => expect(error()).toContain(L('refusal_card_busy')))
  })

  it('dismisses a card whose re-preview found the bot deleted, from its one control', async () => {
    server.use(
      http.post('/api/cards/:id/preview', () => HttpResponse.json({ error: 'the bot on the card was deleted', code: 'bot_deleted' }, { status: 400 })),
      http.post('/api/cards/:id/cancel', () => HttpResponse.json({ card: { ...pending[0], status: 'cancelled' } })),
      http.post('/api/cards/:id/dismiss', () => HttpResponse.json({ ok: true })),
    )
    pending = [card({
      kind: 'hook.create',
      editable: ['scope_bot', 'scope_folder'],
      params: { offer_bot: 'm-1', offer_folder: '/work/repo', scope_bot: 'm-1', scope_folder: '' },
      changes: [{ field: 'hook_scope_offer', label: 'Runs in', bot: 'm-1', bot_name: 'Ray Bot', folder: '/work/repo', after: { bot: 'm-1', folder: '' } } as never],
      plan: { apply: [{ method: 'POST', path: '/api/hooks', body: {} }], undo: null },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-hook-scope-folder'))
    const notice = () => screen.getByTestId('change-card-error')
    await waitFor(() => expect(notice().textContent).toContain(L('refusal_hook_bot_deleted_named', { name: 'Ray Bot' })))
    expect(screen.queryByTestId('change-card-cancel')).toBeNull()
    fireEvent.click(within(notice()).getByRole('button', { name: L('dismiss_card') }))
    // A pending card is declined, then dismissed.
    await waitFor(() => expect(calls.map(c => c.url)).toEqual(expect.arrayContaining(['/api/cards/c1/cancel', '/api/cards/c1/dismiss'])))
  })

  it('fills a later step from the earlier step response', async () => {
    server.use(http.post('/api/agents', () => HttpResponse.json({ ok: true, member_id: 'm-42', name: 'radar' })))
    pending = [card({
      kind: 'crewmate.create',
      plan: {
        apply: [
          { method: 'POST', path: '/api/agents', body: { name: 'radar' } },
          { method: 'POST', path: '/api/crons', body: { name: 'radar', member_id: '{{step0.member_id}}' }, fill: [{ field: 'member_id', source: 'step', step: 0, key: 'member_id' }] },
        ],
        undo: null,
      },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    await waitFor(() => expect(stepCalls()).toHaveLength(2))
    expect(JSON.parse(stepCalls()[1].body)).toEqual({ name: 'radar', member_id: 'm-42' })
  })

  it('resends a repeat step with the card headers until the gateway stops waiting', async () => {
    let polls = 0
    const waiting = { status: 'applying' as const, progress: { op: 'apply' as const, done: 1, total: 2, waiting: true } }
    server.use(
      http.post('/api/connections/mint', () => HttpResponse.json({ ok: true, state: 'minting' })),
      http.get('/api/connections/mint', () => {
        polls += 1
        if (polls >= 2) pending = [{ ...pending[0], status: 'applied', progress: null, result: { summary: 'Connected github' } }]
        return HttpResponse.json({ slug: 'github', state: polls >= 2 ? 'granted' : 'waiting', oauth_url: 'https://example.test/auth' })
      }),
    )
    pending = [card({
      kind: 'connection.connect',
      plan: {
        apply: [
          { method: 'POST', path: '/api/connections/mint', body: { slug: 'github' } },
          { method: 'GET', path: '/api/connections/mint?slug=github', body: null, repeat: true },
        ],
        undo: null,
      },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    act(() => applyCardUpdate(qc, { ...pending[0], ...waiting }))
    pending = [{ ...pending[0], ...waiting }]
    await waitFor(() => expect(stepCalls().filter(c => c.url.startsWith('/api/connections/mint?')).length).toBe(2), { timeout: 5000 })
    const reads = stepCalls().filter(c => c.method === 'GET')
    for (const r of reads) expect(r.headers).toMatchObject({ 'x-card-op': 'apply', 'x-card-step': '1', 'x-card-id': 'c1' })
    expect(await screen.findByText(L('result_applied', { title: 'Shorter replies' }))).toBeTruthy()
    // No separate, un-headered poll of the mint route.
    expect(calls.filter(c => c.url.startsWith('/api/connections/mint') && !c.headers['x-card-id'])).toHaveLength(0)
  })

  const ASK = i18nT('components.askAgent.ask_the_agent')
  const connectFailed = (code: string) => card({
    kind: 'connection.connect',
    status: 'failed',
    params: { slug: 'gmail' },
    error: { code, message: 'not completed', step: 1, op: 'apply' },
    plan: { apply: [{ method: 'POST', path: '/api/connections/mint', body: { slug: 'gmail' } }], undo: null },
  })
  // A no-sign-in card waits on a chain of two reads: /api/cards/pending mounts
  // the card, and only then does the card read /api/connections/status. Every
  // wait that spans both gets this ceiling instead of Testing Library's 1 s.
  const CARD_THEN_STATUS_MS = 5000
  const ROW_KEY = ['connections-status', 'crew-sign-in-row', 'gmail']
  const KAS = 'Gmail did not ask for a sign-in, so nothing was connected. Turn on MCP sign-in by Kiro Crew to connect it.'
  const OTHER = "Gmail did not ask for a sign-in, so nothing was connected. Connecting again won't change that here."
  const RECORDED = 'not completed'
  const gmail = (over: Record<string, unknown>) => ({ slug: 'gmail', status: 'not_connected', grantPresent: false, ...over })

  // One row per state the status feed can give a failed no-sign-in Connect.
  it.each([
    { name: 'read loading', feed: 'loading', line: null, link: false, retry: true },
    { name: 'read failed', feed: 'failed', line: RECORDED, link: false, retry: true },
    { name: 'provider missing from the feed', feed: [], line: RECORDED, link: false, retry: false },
    { name: 'connected since', feed: [gmail({ status: 'connected', grantPresent: true })], line: RECORDED, link: false, retry: false },
    { name: 'connected since, Crew holds it', feed: [gmail({ status: 'connected', grantPresent: true, crewHeld: true })], line: RECORDED, link: false, retry: false },
    { name: 'mint refused: sign-in off', feed: [gmail({ crewMintRefused: 'sign_in_off', needsCrewSignIn: true })], line: OTHER, link: false, retry: false },
    { name: 'mint refused: not owned', feed: [gmail({ crewMintRefused: 'not_owned', crewSignInNotOwned: true })], line: OTHER, link: false, retry: false },
    { name: 'no OAuth client', feed: [gmail({ needsClientConfig: true })], line: OTHER, link: false, retry: false },
    { name: 'no OAuth client, Crew holds it', feed: [gmail({ needsClientConfig: true, crewHeld: true })], line: OTHER, link: false, retry: false },
    { name: 'Crew holds it', feed: [gmail({ crewHeld: true })], line: RECORDED, link: false, retry: true },
    { name: 'switch offered', feed: [gmail({ backendLacksOauth: true, crewSignInOffered: true })], line: KAS, link: true, retry: false },
    { name: 'backend lacks oauth', feed: [gmail({ backendLacksOauth: true })], line: OTHER, link: false, retry: false },
    { name: 'backend lacks oauth, grant unreadable', feed: [gmail({ backendLacksOauth: true, grantIndeterminate: true })], line: OTHER, link: false, retry: false },
    { name: 'no flag', feed: [gmail({})], line: OTHER, link: false, retry: false },
  ] as const)('a failed no-sign-in Connect card: $name', async ({ feed, line, link, retry }) => {
    let statusReads = 0
    let release: (() => void) | undefined
    server.use(http.get('/api/connections/status', async () => {
      statusReads += 1
      if (feed === 'failed') return HttpResponse.json({ detail: 'status feed down' }, { status: 503 })
      if (feed === 'loading') await new Promise<void>(resolve => { release = resolve })
      return HttpResponse.json({ schema_version: 1, connections: feed === 'loading' ? [] : feed })
    }))
    pending = [connectFailed('mint_no_sign_in_request')]
    renderCards()
    try {
      await waitFor(() => expect(statusReads).toBeGreaterThan(0), { timeout: CARD_THEN_STATUS_MS })
      if (feed !== 'loading') {
        await waitFor(() => expect(qc.getQueryState(ROW_KEY)?.status).not.toBe('pending'), { timeout: CARD_THEN_STATUS_MS })
      }
      const notice = () => screen.queryByTestId('change-card-error')
      if (line === null) {
        expect(notice()).toBeNull()
      } else {
        await waitFor(() => expect(notice()?.textContent).toContain(line), { timeout: CARD_THEN_STATUS_MS })
        expect(screen.getAllByTestId('change-card-error')).toHaveLength(1)
        if (line !== OTHER) expect(notice()?.textContent).not.toContain('Connecting again')
      }
      if (link) {
        // The shared link the MCP tab draws: same target, same text, same look.
        const a = within(screen.getByTestId('change-card-crew-sign-in-link')).getByRole('link', { name: i18nT('pages.connectionsPage.open_crew_sign_in_setting') })
        expect(a.getAttribute('href')).toContain('developer.mcp-sign-in-by-kiro-crew')
        expect(a.className).toContain('underline')
      } else {
        expect(screen.queryByTestId('change-card-crew-sign-in-link')).toBeNull()
      }
      if (retry) expect(screen.getByTestId('change-card-apply').textContent).toContain(L('retry'))
      else expect(screen.queryByTestId('change-card-apply')).toBeNull()
      expect(screen.getByTestId('change-card-dismiss')).toBeTruthy()
      if (line !== null) {
        // The hand-off drafts the notice in this chat's own box.
        reduxStore.dispatch({ type: 'chat/stageToMainComposer', payload: null })
        fireEvent.click(within(screen.getByTestId('change-card-error')).getByRole('button', { name: ASK }))
        const staged = reduxStore.getState().chat.mainComposerAppend
        expect(staged?.slot).toBe(SLOT)
        if (feed === 'failed') {
          expect(staged?.text).toContain('/api/connections/status')
          expect(staged?.text).toContain('HTTP 503')
        } else {
          expect(staged?.text).toContain(line)
        }
      }
    } finally {
      release?.()
    }
  })

  it('keeps a failed status read\'s notice and its report while the read re-reads', async () => {
    let fail = true
    let release: (() => void) | undefined
    server.use(http.get('/api/connections/status', async () => {
      if (fail) return HttpResponse.json({ detail: 'status feed down' }, { status: 503 })
      await new Promise<void>(resolve => { release = resolve })
      return HttpResponse.json({ schema_version: 1, connections: [] })
    }))
    pending = [connectFailed('mint_no_sign_in_request')]
    renderCards()
    try {
      await waitFor(() => expect(screen.getByTestId('change-card-error').textContent).toContain(RECORDED), { timeout: CARD_THEN_STATUS_MS })
      // The next read hangs, as the 30 s re-read of a failed read does while it runs.
      fail = false
      act(() => { void qc.refetchQueries({ queryKey: ROW_KEY }) })
      await waitFor(() => expect(release).toBeDefined())
      await act(async () => {})
      expect(qc.getQueryState(ROW_KEY)?.status).toBe('pending')
      expect(screen.getByTestId('change-card-error').textContent).toContain(RECORDED)
      reduxStore.dispatch({ type: 'chat/stageToMainComposer', payload: null })
      fireEvent.click(within(screen.getByTestId('change-card-error')).getByRole('button', { name: ASK }))
      expect(reduxStore.getState().chat.mainComposerAppend?.text).toContain('HTTP 503')
    } finally {
      release?.()
    }
  })

  it('holds Connect on a card shown again while its failed status read re-reads', async () => {
    let fail = true
    let release: (() => void) | undefined
    server.use(http.get('/api/connections/status', async () => {
      if (fail) return HttpResponse.json({ detail: 'status feed down' }, { status: 503 })
      await new Promise<void>(resolve => { release = resolve })
      return HttpResponse.json({ schema_version: 1, connections: [gmail({})] })
    }))
    pending = [card({
      kind: 'connection.connect',
      params: { slug: 'gmail' },
      plan: { apply: [{ method: 'POST', path: '/api/connections/mint', body: { slug: 'gmail' } }], undo: null },
    })]
    const first = renderCards()
    try {
      await waitFor(() => expect(qc.getQueryState(ROW_KEY)?.status).toBe('error'), { timeout: CARD_THEN_STATUS_MS })
      const client = qc
      first.unmount()
      // Shown again, the card's read re-reads at once and hangs: it never saw the error.
      fail = false
      renderCards(undefined, {}, client)
      await waitFor(() => expect(release).toBeDefined())
      await act(async () => {})
      expect(qc.getQueryState(ROW_KEY)?.status).toBe('pending')
      expect(qc.getQueryState(ROW_KEY)?.errorUpdateCount).toBeGreaterThan(0)
      expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(true)
      release?.()
      await waitFor(() => expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(false), { timeout: CARD_THEN_STATUS_MS })
    } finally {
      release?.()
    }
  })

  // Row 8 (switch offered) turns into row 7 (Crew holds it) once the switch is on elsewhere.
  const offeredThenHeld = () => {
    let feed = [gmail({ backendLacksOauth: true, crewSignInOffered: true })]
    let statusReads = 0
    server.use(http.get('/api/connections/status', () => {
      statusReads += 1
      return HttpResponse.json({ schema_version: 1, connections: feed })
    }))
    return { reads: () => statusReads, turnOn: () => { feed = [gmail({ crewHeld: true })] } }
  }
  const expectRow7 = async () => {
    await waitFor(() => expect(screen.getByTestId('change-card-apply').textContent).toContain(L('retry')), { timeout: CARD_THEN_STATUS_MS })
    expect(screen.getByTestId('change-card-error').textContent).toContain(RECORDED)
    expect(screen.queryByTestId('change-card-crew-sign-in-link')).toBeNull()
  }

  it('reads the status row again when the card shows again, under the app\'s endless staleTime', async () => {
    const status = offeredThenHeld()
    pending = [connectFailed('mint_no_sign_in_request')]
    const first = renderCards(undefined, { staleTime: Infinity })
    await screen.findByTestId('change-card-crew-sign-in-link', undefined, { timeout: CARD_THEN_STATUS_MS })
    expect(screen.queryByTestId('change-card-apply')).toBeNull()
    const client = qc
    first.unmount()
    status.turnOn()
    renderCards(undefined, {}, client)
    await expectRow7()
    expect(status.reads()).toBe(2)
  })

  it('follows the config refresh frame while the card stays shown', async () => {
    const status = offeredThenHeld()
    pending = [connectFailed('mint_no_sign_in_request')]
    renderCards(undefined, { staleTime: Infinity })
    await screen.findByTestId('change-card-crew-sign-in-link', undefined, { timeout: CARD_THEN_STATUS_MS })
    status.turnOn()
    act(() => { invalidateRefreshQueries(qc, ['config']) })
    await expectRow7()
  })

  it('moves focus to Dismiss when the status row takes Try again away under it', async () => {
    let release: (() => void) | undefined
    let asked = false
    server.use(http.get('/api/connections/status', async () => {
      asked = true
      await new Promise<void>(resolve => { release = resolve })
      return HttpResponse.json({ schema_version: 1, connections: [gmail({})] })
    }))
    pending = [connectFailed('mint_no_sign_in_request')]
    renderCards()
    try {
      await waitFor(() => expect(asked).toBe(true), { timeout: CARD_THEN_STATUS_MS })
      const apply = screen.getByTestId('change-card-apply')
      act(() => { apply.focus() })
      await waitFor(() => expect(release).toBeDefined())
      release?.()
      await waitFor(() => expect(screen.queryByTestId('change-card-apply')).toBeNull(), { timeout: CARD_THEN_STATUS_MS })
      expect(document.activeElement).toBe(screen.getByTestId('change-card-dismiss'))
    } finally {
      release?.()
    }
  })

  it.each(['authorization_not_completed', 'mint_timeouterror'])('keeps the recorded text on a failed Connect card with code %s', async code => {
    pending = [connectFailed(code)]
    renderCards()
    await waitFor(() => expect(screen.getByTestId('change-card-error').textContent).toContain('not completed'))
    expect(screen.queryByTestId('change-card-crew-sign-in-link')).toBeNull()
    // The generic line keeps no hand-off.
    expect(within(screen.getByTestId('change-card-error')).queryByRole('button', { name: ASK })).toBeNull()
    expect(screen.getByTestId('change-card-apply').textContent).toContain(L('retry'))
  })

  it('shows the error when the card cannot be re-read between polls, and frees the button', async () => {
    let failReads = false
    server.use(
      http.post('/api/connections/mint', () => HttpResponse.json({ ok: true, state: 'minting' })),
      http.get('/api/connections/mint', () => {
        failReads = true
        return HttpResponse.json({ slug: 'github', state: 'granted' })
      }),
      http.get('/api/cards/pending', () => (failReads
        ? HttpResponse.json({ error: 'store unreadable', code: 'read_failed' }, { status: 500 })
        : HttpResponse.json({ cards: pending }))),
    )
    pending = [card({
      kind: 'connection.connect',
      plan: {
        apply: [
          { method: 'POST', path: '/api/connections/mint', body: { slug: 'github' } },
          { method: 'GET', path: '/api/connections/mint?slug=github', body: null, repeat: true },
        ],
        undo: null,
      },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    await waitFor(() => expect(screen.getByTestId('change-card-error')).toBeTruthy())
    expect(stepCalls().map(c => c.method)).toEqual(['POST', 'GET'])
    await waitFor(() => expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(false))
  })

  it('stops on a replayed apply and shows the recorded card', async () => {
    server.use(http.post('/api/agents', () => {
      pending = [{ ...pending[0], status: 'applied', result: { summary: 'Already created radar' } }]
      return HttpResponse.json({ ok: true, card_replay: true, card: pending[0] })
    }))
    pending = [card({
      kind: 'crewmate.create',
      plan: { apply: [{ method: 'POST', path: '/api/agents', body: {} }, { method: 'POST', path: '/api/crons', body: {} }], undo: null },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    expect(await screen.findByText(L('result_applied', { title: 'Shorter replies' }))).toBeTruthy()
    expect(stepCalls().map(c => c.url)).toEqual(['/api/agents'])
  })

  it('maps a refusal code to its message and offers a refreshed preview', async () => {
    server.use(http.patch('/api/config/kirocrew', () => HttpResponse.json({ error: 'raw', code: 'changed_since_preview' }, { status: 409 })))
    pending = [card()]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-apply'))
    await waitFor(() => expect(screen.getByTestId('change-card-error').textContent).toContain(L('refusal_changed_since_preview')))
    fireEvent.click(screen.getByTestId('change-card-refresh'))
    await waitFor(() => expect(calls.filter(c => c.url.endsWith('/preview'))).toHaveLength(1))
    expect(JSON.parse(calls.find(c => c.url.endsWith('/preview'))!.body)).toEqual({ params: pending[0].params, revision: 1 })
  })

  it('an undo refused because the thing changed offers no Refresh, which could not make it valid again', async () => {
    const { wantsRefresh } = await import('./refusals')
    expect(wantsRefresh('changed_since_apply')).toBe(false)
    expect(wantsRefresh('changed_since_preview')).toBe(true)
    expect(L('refusal_changed_since_apply')).not.toMatch(/Refresh/)
  })

  it('keeps a widening card disabled until the risk is acknowledged', async () => {
    pending = [card({ kind: 'trust.app', risk: 'widen' })]
    renderCards()
    const apply = await screen.findByTestId('change-card-apply') as HTMLButtonElement
    expect(screen.getByTestId('change-card-risk').textContent).toContain(L('risk_widen'))
    expect(apply.disabled).toBe(true)
    fireEvent.click(apply)
    expect(stepCalls()).toHaveLength(0)
    fireEvent.click(screen.getByTestId('change-card-widen-ack'))
    expect(apply.disabled).toBe(false)
    // A new revision (a re-preview) asks again.
    act(() => applyCardUpdate(qc, { ...pending[0], revision: 2 }))
    await waitFor(() => expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(true))
  })

  it('shows the risk bar for code-running kinds without a checkbox gate', async () => {
    pending = [card({ kind: 'mcp.install', risk: 'code_exec' })]
    renderCards()
    expect((await screen.findByTestId('change-card-risk')).textContent).toContain(L('risk_code_exec'))
    expect(screen.queryByTestId('change-card-widen-ack')).toBeNull()
    expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(false)
  })

  it('names the attached machine, not this one, in an attach card\'s code warning', async () => {
    pending = [card({ kind: 'owner.action', risk: 'code_exec', params: { kind: 'host.attach', facts: { name: 'builder@lab-1', user: 'builder', notice_id: 'attach_notice' } } })]
    renderCards()
    const risk = (await screen.findByTestId('change-card-risk')).textContent
    expect(risk).toBe(L('risk_code_exec_on', { machine: 'builder@lab-1' }))
    expect(risk).toContain('builder@lab-1')
    expect(risk).not.toContain(L('risk_code_exec'))
  })

  it('names the servers an import card would run without asking in its widen warning', async () => {
    pending = [card({ kind: 'crewmate.import', risk: 'widen', changes: [{ field: 'template_auto_approve', label: 'Runs without asking', after: [{ name: 'github', host: 'api.github.com' }] }] })]
    renderCards()
    await screen.findByTestId('change-card-widen-ack')
    expect(screen.getByTestId('change-card-risk').textContent).toContain(L('risk_widen_import', { servers: 'github' }))
  })

  it('says beside an import press what it does and how to take it back, and names the decline', async () => {
    pending = [card({ kind: 'crewmate.import', risk: 'code_exec', params: { name: 'Q' } })]
    renderCards()
    expect((await screen.findByTestId('change-card-press-note')).textContent).toBe(L('note_crewmate_import'))
    // Read beside the code_exec warning, before any code.
    expect(within(screen.getByTestId('change-card-risk')).getByTestId('change-card-press-note')).toBeTruthy()
    // The title is rebuilt in the reader's language, not the gateway's English.
    expect(screen.getByRole('heading', { name: L('title_crewmate_import', { name: 'Q' }) })).toBeTruthy()
    expect(screen.getByTestId('change-card-cancel').textContent).toBe(L('decline_crewmate_import'))
  })

  it('names the decline on a workflow save card, where nothing exists yet to change', async () => {
    pending = [card({ kind: 'workflow.save', risk: 'code_exec', params: { source: 'X = 1', name: 'Q' } })]
    renderCards()
    expect((await screen.findByTestId('change-card-cancel')).textContent).toBe(L('decline_workflow_save'))
  })

  it('keeps the generic decline and no press note on other kinds', async () => {
    pending = [card()]
    renderCards()
    expect((await screen.findByTestId('change-card-cancel')).textContent).toBe(L('cancel'))
    expect(screen.queryByTestId('change-card-press-note')).toBeNull()
  })

  it('still gates on the acknowledgement when a code_exec card also carries the widen flag', async () => {
    // A capabilities card that BOTH launches a server and expands auto-approval
    // reads risk: code_exec (the worst label) yet carries widen separately, so
    // the "runs without asking" acknowledgement is still required.
    pending = [card({ kind: 'crewmate.capabilities', risk: 'code_exec', widen: true })]
    renderCards()
    const apply = await screen.findByTestId('change-card-apply') as HTMLButtonElement
    // The badge is the code_exec message (the worst label wins).
    expect(screen.getByTestId('change-card-risk').textContent).toContain(L('risk_code_exec'))
    // But the acknowledgement checkbox is present and gates Apply.
    const ack = screen.getByTestId('change-card-widen-ack') as HTMLInputElement
    expect(apply.disabled).toBe(true)
    fireEvent.click(ack)
    expect(apply.disabled).toBe(false)
    // A re-preview (new revision) asks for the acknowledgement again.
    act(() => applyCardUpdate(qc, { ...pending[0], revision: 2 }))
    await waitFor(() => expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(true))
  })

  it('sends the typed secret only to /api/secrets and clears it afterwards', async () => {
    pending = [card({
      kind: 'secret.save',
      title: 'Save GITHUB_TOKEN',
      editable: ['value'],
      params: { name: 'GITHUB_TOKEN' },
      plan: {
        apply: [{ method: 'POST', path: '/api/secrets', body: { name: 'GITHUB_TOKEN', value: '{{user:value}}' }, fill: [{ field: 'value', source: 'user' }] }],
        undo: [{ method: 'DELETE', path: '/api/secrets/GITHUB_TOKEN' }],
      },
    })]
    renderCards()
    const apply = await screen.findByTestId('change-card-apply') as HTMLButtonElement
    expect(apply.disabled).toBe(true)
    const input = screen.getByTestId('change-card-input-value') as HTMLInputElement
    expect(input.type).toBe('password')
    fireEvent.change(input, { target: { value: SECRET } })
    fireEvent.click(apply)
    await waitFor(() => expect(stepCalls()).toHaveLength(1))
    await waitFor(() => expect(calls.some(c => c.url.startsWith('/api/cards/pending') && calls.indexOf(c) > 0)).toBe(true))
    const carrying = calls.filter(c => c.body.includes(SECRET) || c.url.includes(SECRET) || Object.values(c.headers).some(v => v.includes(SECRET)))
    expect(carrying.map(c => [c.method, c.url])).toEqual([['POST', '/api/secrets']])
    expect(JSON.parse(carrying[0].body)).toEqual({ name: 'GITHUB_TOKEN', value: SECRET })
    await waitFor(() => expect((screen.getByTestId('change-card-input-value') as HTMLInputElement).value).toBe(''))
    expect(JSON.stringify(qc.getQueryData(cardsQueryKey(SLOT)))).not.toContain(SECRET)
  })

  it('offers no free-text Edit: a value is changed by asking Mate for a new card', async () => {
    pending = [card({ kind: 'setting.change', editable: ['value'], params: { path: 'agent.fallback_model', value: 'x' } })]
    renderCards()
    await screen.findByTestId('change-card-apply')
    expect(screen.queryByTestId('change-card-edit')).toBeNull()
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('continues an apply a reload interrupted, from the step the gateway expects', async () => {
    pending = [card({
      kind: 'crewmate.create',
      title: 'Create bot Scout',
      status: 'applying',
      params: { name: 'Scout', goal: 'g', schedule: { cron_expr: '0 9 * * *' } },
      plan: {
        apply: [
          { method: 'POST', path: '/api/agents', body: { name: 'Scout' } },
          { method: 'POST', path: '/api/crons', body: { member_id: '', cron_expr: '0 9 * * *' }, fill: [{ field: 'member_id', source: 'step', step: 0, key: 'member_id' }] },
        ],
        undo: null,
      },
      progress: { op: 'apply', done: 1, total: 2 },
      resume: { step: 1, responses: [{ member_id: 'm-7', name: 'scout' }] },
    })]
    // Cached before the first commit, so the card's stop timer runs on a clock
    // only this test moves; the file's Date-only clock is back before the press.
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'], now: NOW })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(cardsQueryKey(SLOT), pending)
    renderCards(undefined, {}, client)
    const go = screen.getByTestId('change-card-apply') as HTMLButtonElement
    // Between two steps of another view's apply the card looks the same, so it reads
    // as applying first (its line and its button), and as stopped only once that lasts.
    const line = screen.getByTestId('change-card-status')
    expect(line.textContent).toBe(L('status_applying_step', { done: 2, total: 2 }))
    expect([go.textContent === L('continue_apply'), go.disabled]).toEqual([false, true])
    await act(async () => { await vi.advanceTimersByTimeAsync(STOPPED_LINE_GRACE_MS) })
    expect(line.textContent).toBe(L('status_stopped_step', { step: 2, total: 2 }))
    expect([go.textContent, go.disabled]).toEqual([L('continue_apply'), false])
    vi.useFakeTimers({ toFake: ['Date'], now: NOW + STOPPED_LINE_GRACE_MS })
    fireEvent.click(go)
    await waitFor(() => expect(stepCalls()).toHaveLength(1))
    const sent = stepCalls()[0]
    expect([sent.method, sent.url, sent.headers['x-card-step']]).toEqual(['POST', '/api/crons', '1'])
    expect(JSON.parse(sent.body)).toEqual({ member_id: 'm-7', cron_expr: '0 9 * * *' })
  })

  it('offers Continue on a card left waiting on an approval poll', async () => {
    pending = [card({
      kind: 'connection.connect',
      title: 'Connect GitHub',
      status: 'applying',
      params: { slug: 'github' },
      plan: {
        apply: [
          { method: 'POST', path: '/api/agents', body: {} },
          { method: 'POST', path: '/api/crons', body: {}, repeat: true },
        ],
        undo: null,
      },
      progress: { op: 'apply', done: 1, total: 2, waiting: true },
      resume: { step: 1, responses: [{}] },
    })]
    renderCards()
    const go = await screen.findByTestId('change-card-apply') as HTMLButtonElement
    expect(go.textContent).toBe(L('continue_apply'))
    expect(go.disabled).toBe(false)
  })

  it('keeps Continue steady on a card waiting for a sign-in while a poll request runs', async () => {
    const waiting = card({
      kind: 'connection.connect',
      title: 'Connect GitHub',
      status: 'applying',
      params: { slug: 'github' },
      plan: {
        apply: [
          { method: 'POST', path: '/api/connections/mint', body: { slug: 'github' } },
          { method: 'GET', path: '/api/connections/mint?slug=github', repeat: true },
        ],
        undo: null,
      },
      progress: { op: 'apply', done: 1, total: 2, waiting: true },
      resume: { step: 1, responses: [{}] },
    })
    pending = [{ ...waiting, step_running: true }]
    renderCards()
    const go = await screen.findByTestId('change-card-apply') as HTMLButtonElement
    expect([go.textContent, go.disabled]).toEqual([L('continue_apply'), false])
    // The poll's request ends: the card reads the same, so it never flickers.
    act(() => applyCardUpdate(qc, waiting))
    const after = screen.getByTestId('change-card-apply') as HTMLButtonElement
    expect([after.textContent, after.disabled]).toEqual([L('continue_apply'), false])
  })

  it('offers no Continue while the gateway still runs a step, and shows the result when it ends', async () => {
    const midStep = card({
      kind: 'crewmate.create',
      title: 'Create bot Scout',
      status: 'applying',
      params: { name: 'Scout', goal: 'g', schedule: { cron_expr: '0 9 * * *' } },
      plan: {
        apply: [
          { method: 'POST', path: '/api/agents', body: { name: 'Scout' } },
          { method: 'POST', path: '/api/crons', body: { member_id: '', cron_expr: '0 9 * * *' }, fill: [{ field: 'member_id', source: 'step', step: 0, key: 'member_id' }] },
        ],
        undo: null,
      },
      progress: { op: 'apply', done: 1, total: 2 },
      resume: { step: 1, responses: [{ member_id: 'm-7', name: 'scout' }] },
      step_running: true,
    })
    pending = [midStep]
    renderCards()
    const go = await screen.findByTestId('change-card-apply') as HTMLButtonElement
    expect(go.textContent).not.toBe(L('continue_apply'))
    expect(go.disabled).toBe(true)
    expect(screen.getByTestId('change-card-status').textContent).toBe(L('status_applying_step', { done: 2, total: 2 }))
    // The step's end reaches this view as the gateway's card_update frame.
    const { resume: _resume, step_running: _running, ...ended } = midStep
    act(() => applyCardUpdate(qc, { ...ended, status: 'applied', progress: null, result: { summary: 'Done' } }))
    expect(await screen.findByTestId('change-card-result')).toBeTruthy()
    expect(screen.queryByTestId('change-card-error')).toBeNull()
    expect(stepCalls()).toEqual([])
  })

  it('offers no Undo while the gateway still runs an Undo step', async () => {
    pending = [card({
      kind: 'crewmate.create',
      title: 'Create bot Scout',
      status: 'applied',
      params: { name: 'Scout', goal: 'g', schedule: { cron_expr: '0 9 * * *' } },
      plan: {
        apply: [{ method: 'POST', path: '/api/agents', body: { name: 'Scout' } }],
        undo: [
          { method: 'DELETE', path: '/api/crons/job1' },
          { method: 'DELETE', path: '/api/agents/scout' },
        ],
      },
      progress: { op: 'undo', done: 1, total: 2 },
      undo_resume: { step: 1, responses: [{}] },
      step_running: true,
    })]
    renderCards()
    const undo = await screen.findByTestId('change-card-undo') as HTMLButtonElement
    expect(undo.disabled).toBe(true)
    expect(screen.getByText(L('status_undoing'))).toBeTruthy()
  })

  it('continues an Undo that stopped between its steps', async () => {
    server.use(http.delete('/api/agents/:name', () => HttpResponse.json({ ok: true })))
    pending = [card({
      kind: 'crewmate.create',
      title: 'Create bot Scout',
      status: 'applied',
      params: { name: 'Scout', goal: 'g', schedule: { cron_expr: '0 9 * * *' } },
      plan: {
        apply: [{ method: 'POST', path: '/api/agents', body: { name: 'Scout' } }],
        undo: [
          { method: 'DELETE', path: '/api/crons/job1' },
          { method: 'DELETE', path: '/api/agents/scout' },
        ],
      },
      undo_resume: { step: 1, responses: [{}] },
    })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-undo'))
    await waitFor(() => expect(stepCalls()).toHaveLength(1))
    const sent = stepCalls()[0]
    expect([sent.method, sent.url, sent.headers['x-card-op'], sent.headers['x-card-step']]).toEqual(['DELETE', '/api/agents/scout', 'undo', '1'])
  })

  it('keeps a closed undo error closed after the card refetches', async () => {
    pending = [card({ status: 'applied', error: { code: 'changed_since_apply', message: 'changed', op: 'undo' } })]
    renderCards()
    const notice = await screen.findByTestId('change-card-undo-error')
    fireEvent.click(within(notice).getByRole('button'))
    await waitFor(() => expect(screen.queryByTestId('change-card-undo-error')).toBeNull())
  })

  it('disables an expired card and says how to get a new one', async () => {
    pending = [card({ expires_at: NOW - 1000 })]
    renderCards()
    expect(await screen.findByTestId('change-card-expired')).toBeTruthy()
    expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.queryByTestId('change-card-cancel')).toBeNull()
  })

  it('cancels through the gateway and shows the muted result line', async () => {
    pending = [card()]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-cancel'))
    expect(await screen.findByText(L('result_cancelled', { title: 'Shorter replies' }))).toBeTruthy()
    expect(screen.queryByTestId('change-card-undo')).toBeNull()
  })
})

describe('result line', () => {
  it('takes focus when the card the user acted on collapses into it', async () => {
    pending = [card()]
    renderCards()
    const apply = await screen.findByTestId('change-card-apply')
    apply.focus()
    fireEvent.click(apply)
    await waitFor(() => expect(stepCalls()).toHaveLength(1))
    act(() => applyCardUpdate(qc, { ...pending[0], status: 'applied', result: { summary: 'Replies are brief now' } }))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('change-card-result')))
  })

  it('undoes through the undo plan with undo headers', async () => {
    pending = [card({ status: 'applied', result: { summary: 'Replies are brief now' } })]
    renderCards()
    fireEvent.click(await screen.findByTestId('change-card-undo'))
    await waitFor(() => expect(stepCalls()).toHaveLength(1))
    const [u] = stepCalls()
    expect([u.method, u.url, JSON.parse(u.body)]).toEqual(['PATCH', '/api/config/kirocrew', { path: 'chat.verbosity', value: 'standard' }])
    expect(u.headers).toMatchObject({ 'x-card-op': 'undo', 'x-card-step': '0' })
  })

  it('names the undo for what it does and says when undo is unavailable', async () => {
    pending = [
      card({ id: 'a', kind: 'secret.save', status: 'applied', undo_label: 'delete_secret', created_at: 1 }),
      card({ id: 'b', kind: 'secret.save', status: 'applied', plan: { apply: [], undo: null }, undo_unavailable_reason: 'overwrites_existing', created_at: 2 }),
    ]
    renderCards()
    // Each finished card is its own one-line row, at its own place: no stack.
    expect(await screen.findAllByTestId('change-card-result')).toHaveLength(2)
    expect((await screen.findByTestId('change-card-undo')).textContent).toBe(L('undo_delete_secret'))
    expect(screen.getByTestId('change-card-undo-unavailable').textContent).toBe(L('undo_unavailable_overwrites'))
  })

  it('says a gateway restart is needed only when the applied record says so', async () => {
    const caps = { kind: 'crewmate.capabilities', status: 'applied' as const, title: 'Give Scout tiny', params: { member: 'Scout' } }
    pending = [
      card({ ...caps, id: 'a', gateway_restart_required: true, created_at: 1 }),
      card({ ...caps, id: 'b', created_at: 2 }),
    ]
    renderCards()
    const [waits, served] = await screen.findAllByTestId('change-card-result-body')
    expect(within(waits).getByTestId('change-card-restart-required').textContent).toBe(L('gateway_restart_required'))
    expect(within(served).queryByTestId('change-card-restart-required')).toBeNull()
  })

  it('reads an undone card as restored, with no undo', async () => {
    pending = [card({ status: 'undone' })]
    renderCards()
    expect(await screen.findByText(L('result_undone', { title: 'Shorter replies' }))).toBeTruthy()
    expect(screen.queryByTestId('change-card-undo')).toBeNull()
  })
})

describe('one-shot schedule', () => {
  const LA = 'America/Los_Angeles'
  // Exactly a day out is tomorrow in every zone, so the assertion holds on any host clock.
  const tomorrow = () => Math.floor(NOW / 1000) + 86_400
  const once = (over: Partial<Card> = {}) => card({
    kind: 'schedule.create',
    title: 'Call the vet',
    once: true,
    timezone: LA,
    next_run_at: tomorrow(),
    params: { name: 'call-vet', at: 'tomorrow 9am', timezone: LA, once: true },
    changes: [{ field: 'name', label: 'Name', after: 'call-vet' }],
    editable: ['at'],
    ...over,
  })

  it('says it runs once, with the date, and no recurrence or next run', async () => {
    pending = [once()]
    renderCards()
    const row = await screen.findByTestId('change-card-once')
    expect(row.textContent).toMatch(/^Tomorrow, .+ · .+ P[DS]T$/)
    expect(screen.getByText(L('schedule_once'))).toBeTruthy()
    expect(screen.queryByText(L('schedule_next_run'))).toBeNull()
    expect(screen.queryByText(L('field_cron_expr'))).toBeNull()
  })

  it('names the `at` row "Runs once" and drops a cron row', async () => {
    pending = [once({
      changes: [
        { field: 'at', label: 'at', after: new Date(tomorrow() * 1000).toISOString() },
        { field: 'cron_expr', label: 'cron', after: '0 9 * * 1-5' },
      ],
    })]
    renderCards()
    await screen.findByTestId('change-card')
    expect(screen.getByText(L('schedule_once'))).toBeTruthy()
    expect(screen.getAllByTestId('change-card-value').map(v => v.textContent)).toEqual([expect.stringMatching(/^Tomorrow, /)])
    expect(screen.queryByTestId('change-card-once')).toBeNull()
    expect(screen.queryByText(L('field_cron_expr'))).toBeNull()
  })

  it('collapses to a result line that says the schedule is created and when it runs', async () => {
    pending = [once({ status: 'applied', result: { summary: 'Done: Call the vet' } })]
    renderCards()
    const line = await screen.findByText(/call-vet/)
    expect(line.textContent).toMatch(/^Schedule created: call-vet · runs once, tomorrow, .+ · .+ P[DS]T$/)
  })

  it('names its button for a reminder and counts down to the run time', async () => {
    pending = [once({ next_run_at: Math.floor(NOW / 1000) + 150 })]
    renderCards()
    const apply = await screen.findByTestId('change-card-apply')
    expect(apply.textContent).toBe(L('primary_schedule_once'))
    expect(screen.getByTestId('change-card-due').textContent).toMatch(/2 minutes/)
    expect(screen.queryByTestId('change-card-expires')).toBeNull()
  })

  it('rounds the due line to the nearest unit from an hour up', async () => {
    pending = [once({ next_run_at: Math.floor(NOW / 1000) + 2 * 86_400 + 23 * 3600 })]
    renderCards()
    expect((await screen.findByTestId('change-card-due')).textContent).toMatch(/in 3 days/)
  })

  it('takes the button away the moment the run time passes, says so aloud, and keeps focus on the card', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: NOW })
    try {
      // 2s ahead: well inside one clock tick, so only the exact deadline timer can catch it.
      const at = NOW + 2_000
      pending = [once({ next_run_at: at / 1000 })]
      renderCards()
      const apply = await screen.findByTestId('change-card-apply')
      act(() => apply.focus())
      await act(async () => { vi.advanceTimersByTime(2_100) })
      expect(screen.queryByTestId('change-card-apply')).toBeNull()
      const status = screen.getByTestId('change-card-status')
      expect(status.textContent).toBe(L('time_passed', { name: 'Kiro Crew' }))
      expect(status.getAttribute('aria-live')).toBe('polite')
      expect(document.activeElement).toBe(screen.getByTestId('change-card-cancel'))
    } finally {
      vi.useRealTimers()
    }
  })

  it('re-reads the clock at the press, so a just-passed reminder sends nothing', async () => {
    const at = NOW + 60_000
    pending = [once({ next_run_at: at / 1000 })]
    renderCards()
    const apply = await screen.findByTestId('change-card-apply')
    vi.setSystemTime(at + 1)
    calls = []
    await act(async () => { fireEvent.click(apply) })
    expect(calls.filter(c => c.method !== 'GET')).toEqual([])
    expect(screen.queryByTestId('change-card-apply')).toBeNull()
  })

  it('keeps "Create schedule" on a recurring schedule', async () => {
    pending = [card({ kind: 'schedule.create', params: { cron_expr: '0 9 * * *' } })]
    renderCards()
    expect((await screen.findByTestId('change-card-apply')).textContent).toBe(L('primary_schedule_create'))
  })

  it('leaves a recurring schedule on its next run', async () => {
    pending = [card({ kind: 'schedule.create', timezone: LA, next_run_at: tomorrow(), params: { cron_expr: '0 9 * * *' } })]
    renderCards()
    expect(await screen.findByText(L('schedule_next_run'))).toBeTruthy()
    expect(screen.queryByTestId('change-card-once')).toBeNull()
  })

  it('shows a changed time zone once, in its change row', async () => {
    pending = [card({
      kind: 'schedule.update', timezone: LA, next_run_at: tomorrow(),
      params: { job_id: 'job-1', cron_expr: '30 8 * * 1-5', timezone: LA },
      changes: [{ field: 'timezone', label: 'Time zone', before: 'UTC', after: LA }],
    })]
    renderCards()
    await screen.findByText(L('schedule_next_run'))
    expect(screen.getAllByText(LA)).toHaveLength(1)
  })

  it('keeps the time zone row when the change leaves the zone alone', async () => {
    pending = [card({ kind: 'schedule.create', timezone: LA, next_run_at: tomorrow(), params: { cron_expr: '0 9 * * *', timezone: LA } })]
    renderCards()
    expect(await screen.findByText(L('schedule_timezone'))).toBeTruthy()
    expect(screen.getByText(LA)).toBeTruthy()
  })
})

describe('a card in the conversation', () => {
  it('draws a card a repeated proposal showed again live only at its newest row', async () => {
    pending = [card()]
    const first = row(card())
    const again = { ...first, meta: { ...first.meta, mid: 'm-c1-again' } }
    const rows = [first, again]
    const entries = mergeRenderers(createTranscriptRenderers({ slot: SLOT }))
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <Provider store={reduxStore}>
        <QueryClientProvider client={qc}>
          <MemoryRouter>
            {rows.map((m, index) => (
              <div key={String(m.meta?.mid)}>
                {resolveRenderer(m, entries)?.render(m, {
                  index, messages: rows, running: false, key: `k${index}`, hideCardOwnedOAuth: false,
                  autoDeniedIds: new Set<string>(), wrapper: c => c, row: c => c,
                })}
              </div>
            ))}
          </MemoryRouter>
        </QueryClientProvider>
      </Provider>,
    )
    const [earlier, newest] = screen.getAllByTestId('conversation-card')
    expect(await within(newest).findByTestId('change-card-apply')).toBeTruthy()
    const line = within(earlier).getByTestId('change-card-record')
    expect(line.getAttribute('data-card-status')).toBe('moved')
    expect(line.textContent).toBe('Shown again below: Shorter replies')
    expect(within(earlier).queryByRole('button')).toBeNull()
    expect(screen.getAllByTestId('change-card-apply')).toHaveLength(1)
  })

  it('turns into its result line IN PLACE when the gateway reports it applied', async () => {
    pending = [card()]
    renderCards()
    const host = await screen.findByTestId('conversation-card')
    expect(host.contains(await screen.findByTestId('change-card-apply'))).toBe(true)
    act(() => applyCardUpdate(qc, { ...pending[0], status: 'applied', result: { summary: 'x' } }))
    const line = await screen.findByTestId('change-card-result')
    // Same conversation row: the card did not move to another place on the page.
    expect(screen.getByTestId('conversation-card')).toBe(host)
    expect(host.contains(line)).toBe(true)
    expect(screen.queryByTestId('change-card-apply')).toBeNull()
  })

  it('draws a finished card the store no longer holds from its own row, with no actions', async () => {
    pending = []
    renderCards([row(card({ status: 'applied' }))])
    const line = await screen.findByTestId('change-card-record')
    expect(line.getAttribute('data-card-status')).toBe('applied')
    expect(line.textContent).toBe(L('result_applied', { title: 'Shorter replies' }))
    expect(screen.queryByTestId('change-card-apply')).toBeNull()
    expect(screen.queryByTestId('change-card-undo')).toBeNull()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('reads a proposal the store forgot as expired, once the store has answered', async () => {
    pending = []
    renderCards([row(card({ status: 'pending' }))])
    const line = await screen.findByTestId('change-card-record')
    expect(line.getAttribute('data-card-status')).toBe('expired')
    expect(line.textContent).toBe(L('result_expired', { title: 'Shorter replies' }))
  })

  it('says the card read failed instead of calling an unfinished proposal expired', async () => {
    server.use(http.get('/api/cards/pending', () => HttpResponse.json({ error: 'card store unavailable', code: 'x' }, { status: 500 })))
    renderCards([row(card({ status: 'pending' }))])
    const notice = await screen.findByTestId('change-card-read-error')
    expect(notice.textContent).toContain('card store unavailable')
    expect(screen.queryByTestId('change-card-record')).toBeNull()
    // No hand-off: the row sits beside the composer's unsent draft.
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('keeps a finished record line beside the read failure', async () => {
    server.use(http.get('/api/cards/pending', () => HttpResponse.json({ error: 'card store unavailable', code: 'x' }, { status: 500 })))
    renderCards([row(card({ status: 'applied' }))])
    expect(await screen.findByTestId('change-card-read-error')).toBeTruthy()
    expect(screen.getByTestId('change-card-record').getAttribute('data-card-status')).toBe('applied')
  })

  it('never flashes an unfinished proposal as expired while a failed read is re-read', async () => {
    let settle = () => {}
    server.use(
      http.get('/api/cards/pending', () => HttpResponse.json({ error: 'card store unavailable', code: 'x' }, { status: 500 }), { once: true }),
      http.get('/api/cards/pending', () => new Promise<Response>(resolve => { settle = () => resolve(HttpResponse.json({ cards: [card()] })) })),
    )
    renderCards([row(card({ status: 'pending' }))])
    await screen.findByTestId('change-card-read-error')
    void qc.refetchQueries({ queryKey: cardsQueryKey(SLOT) })
    await waitFor(() => expect(screen.queryByTestId('change-card-read-error')).toBeNull())
    expect(screen.queryByTestId('change-card-record')).toBeNull()
    settle()
    expect(await screen.findByTestId('change-card')).toBeTruthy()
    expect(screen.queryByTestId('change-card-record')).toBeNull()
  })

  it('never flashes a live proposal as expired while the store is still answering', async () => {
    pending = [card()]
    renderCards()
    // First paint, before the card read resolves: nothing rather than a wrong verdict.
    expect(screen.queryByTestId('change-card-record')).toBeNull()
    expect(await screen.findByTestId('change-card')).toBeTruthy()
    expect(screen.queryByTestId('change-card-record')).toBeNull()
  })

  it('never draws another slot\'s live card from a row that names it', async () => {
    // The transcript is agent-writable: a row in this chat naming a card of
    // another conversation draws only its own text, never that card's controls.
    pending = [card({ slot_key: 'slot-B' })]
    renderCards([row(card())])
    expect(await screen.findByTestId('change-card-record')).toBeTruthy()
    expect(screen.queryByTestId('change-card')).toBeNull()
    expect(stepCalls()).toHaveLength(0)
  })

  it('draws only the record line for a row that claims another slot', async () => {
    pending = [card()]
    renderCards([row(card(), { slot: 'slot-B' })])
    expect(await screen.findByTestId('change-card-record')).toBeTruthy()
    expect(screen.queryByTestId('change-card')).toBeNull()
  })

  it('gives a finished result line no close control: it is the record of the change', async () => {
    pending = [card({ status: 'applied', result: { summary: 'x' } })]
    renderCards()
    await screen.findByTestId('change-card-result')
    expect(screen.queryByRole('button', { name: L('dismiss') })).toBeNull()
  })

  it('reads only a well-formed reference off a card row', () => {
    const base = row(card())
    expect(readCardRef(base)).toMatchObject({ surface: 'change', id: 'c1', slot: SLOT, status: 'pending' })
    expect(readCardRef({ ...base, role: 'assistant' })).toBeNull()
    expect(readCardRef({ ...base, meta: { card: { surface: 'other', id: 'c1' } } })).toBeNull()
    expect(readCardRef({ ...base, meta: { card: { surface: 'change' } } })).toBeNull()
    expect(readCardRef({ ...base, meta: { card: 'c1' } })).toBeNull()
  })
})

describe('card re-read', () => {
  it('reads a finished card again while its step still runs, and stops once the step ends', () => {
    expect(cardsRereadMs([card({ status: 'applied', step_running: true })])).toBe(60_000)
    expect(cardsRereadMs([card({ status: 'applied' })])).toBe(false)
    expect(cardsRereadMs([card({ status: 'pending' })])).toBe(60_000)
  })
})

describe('the record of a card the store no longer holds', () => {
  it('keeps the gateway summary of an outcome nobody knows', () => {
    const summary = 'The owner said yes, but whether it was done is not known, so check it: Restart the gateway'
    const ref = readCardRef(row({ id: 'gone', kind: 'owner.action', title: 'Restart the gateway', status: 'partial' }, { summary }))
    expect(ref?.summary).toBe(summary)
    render(<CardRecordLine card={ref!} />)
    expect(screen.getByTestId('change-card-record').textContent).toBe(summary)
  })

  it('words a partial record with no summary as before', () => {
    const ref = readCardRef(row({ id: 'gone', kind: 'owner.action', title: 'Restart', status: 'partial' }))
    render(<CardRecordLine card={ref!} />)
    expect(screen.getByTestId('change-card-record').textContent).toBe('Partly done: Restart')
  })
})
