/**
 * A restart card more than one chat asked for: each chat's rows under the chat they
 * came from (its title, opening it; "This chat" where the card is read), each chat's
 * reason beside its own rows only, a line beside each other chat that its rows stay
 * if this chat declines, an Apply that names every chat it answers for, and a Decline
 * that takes only the declining chat's lines off the card while the others' card goes
 * on. Each chat's reason is labelled with whoever asked there: the Bot whose chat it
 * is, else the product name. A chat the press would cut is named by its title. The line of work the
 * press would cut sits just above the buttons, after the rows.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import '../api/client'
import { cardsApi, cardsQueryKey, storeCard, type Card } from '../api/cards'
import type { MemberRosterRow } from '../api/client'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import { i18nT } from '../i18n/t'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { store as reduxStore } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'
import ChangeCard from './ChangeCard'
import { CARD_AUTHOR_DEFAULT, CardAuthorContext } from './cardAuthor'

const NOW = Date.UTC(2026, 0, 15, 12)

const RESTART_ROW = { field: 'restart', label: 'Restart', after: 'Kiro Crew restarts once; each chat picks up where it left off' }

function joinedCard(over: Partial<Card> = {}): Card {
  return {
    id: 'r1',
    slot_key: 'chat-1',
    kind: 'restart.gateway',
    revision: 2,
    status: 'pending',
    risk: 'normal',
    widen: false,
    title: 'Apply 2 changes and restart Kiro Crew',
    reason: '',
    changes: [
      { label: 'Response verbosity', before: 'standard', after: 'brief', asked_in: 'chat-1' },
      { label: 'Reply style', before: 'fancy', after: 'plain', asked_in: 'chat-2' },
      RESTART_ROW,
    ],
    editable: [],
    params: {
      changes: [{ path: 'chat.verbosity', value: 'brief' }, { path: 'chat.style', value: 'plain' }],
      asked_by: ['chat-1', 'chat-2'],
      asking: { 'chat-1': '', 'chat-2': '' },
      reasons: { 'chat-1': 'shorter answers please', 'chat-2': 'for the demo' },
    },
    error: null,
    plan: { apply: [{ method: 'POST', path: '/api/restart', body: { force: true } }], undo: null },
    created_at: NOW / 1000,
    expires_at: NOW + 3_600_000,
    ...over,
  }
}

/** The card once chat-1 declined its own lines: chat-2's lines go on alone. */
const afterChat1Declined = (): Card => joinedCard({
  revision: 3,
  slot_key: 'chat-2',
  title: 'Change Reply style, then restart Kiro Crew',
  reason: 'for the demo',
  changes: [{ label: 'Reply style', before: 'fancy', after: 'plain', asked_in: 'chat-2' }, RESTART_ROW],
  params: {
    changes: [{ path: 'chat.style', value: 'plain' }],
    asked_by: ['chat-2'],
    asking: { 'chat-2': '' },
    reasons: { 'chat-2': 'for the demo' },
  },
})

/** The Bots and their chats, as the roster read returns them. */
const bot = (name: string, slotKey: string): MemberRosterRow =>
  ({ name, slug: name.toLowerCase(), slot_key: slotKey, running: false, display_name: name }) as MemberRosterRow

function renderCard(
  card: Card,
  slot: string,
  store: (c: Card | null) => void = () => {},
  { roster = [], author }: { roster?: MemberRosterRow[]; author?: string } = {},
) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData([...sharedCrewKeys.viewer, 'owner-ok'], true)
  qc.setQueryData(MEMBERS_ROSTER_QUERY_KEY, roster)
  const body = <ChangeCard card={card} store={store} refresh={() => {}} remove={() => {}} slot={slot} />
  render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          {author ? <CardAuthorContext.Provider value={author}>{body}</CardAuthorContext.Provider> : body}
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

const before = (a: Node, b: Node) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue(null)
  reduxStore.dispatch(sseSlots([{ key: 'chat-1', title: 'Tidy replies', messages: 1, running: false } as ChatSlot, { key: 'chat-2', title: 'Plan the demo', messages: 1, running: false } as ChatSlot]))
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('the rows of a restart card two chats asked for', () => {
  it('sit under the chat each came from, with that chat’s reason beside its own rows only', () => {
    renderCard(joinedCard(), 'chat-1')
    const asked = screen.getAllByTestId('change-card-asked-in')
    expect(asked.map(r => r.textContent)).toEqual([
      `${i18nT('components.changeCards.asked_in_label')}${i18nT('components.changeCards.asked_in_this_chat')}`,
      `${i18nT('components.changeCards.asked_in_label')}Plan the demo${i18nT('components.changeCards.asked_in_stays')}`,
    ])
    const reasons = screen.getAllByTestId('change-card-chat-reason')
    expect(reasons.map(r => r.querySelector('p')?.textContent)).toEqual(['shorter answers please', 'for the demo'])
    // The card's own reason row stays off: no one reason speaks for both chats.
    expect(screen.queryByTestId('change-card-reason')).toBeNull()
    const verbosity = screen.getByText('Response verbosity')
    const style = screen.getByText('Reply style')
    const restart = screen.getByText(RESTART_ROW.after)
    expect(before(asked[0], reasons[0]) && before(reasons[0], verbosity) && before(verbosity, asked[1])).toBe(true)
    expect(before(asked[1], reasons[1]) && before(reasons[1], style) && before(style, restart)).toBe(true)
  })

  it('labels each chat’s reason with the Bot that asked there, for two Bots', () => {
    // As the conversation draws it: the card's proposer, the first chat's Bot, is the author.
    renderCard(joinedCard(), 'chat-2', undefined, { roster: [bot('Scout', 'chat-1'), bot('Pebble', 'chat-2')], author: 'Scout' })
    const labels = screen.getAllByTestId('change-card-chat-reason').map(r => r.firstElementChild?.textContent)
    expect(labels).toEqual([
      i18nT('components.changeCards.reason_label', { name: 'Scout' }),
      i18nT('components.changeCards.reason_label', { name: 'Pebble' }),
    ])
  })

  it('labels a chat no Bot owns with the product name, not the Bot that asked first', () => {
    renderCard(joinedCard(), 'chat-2', undefined, { roster: [bot('Scout', 'chat-1')], author: 'Scout' })
    const labels = screen.getAllByTestId('change-card-chat-reason').map(r => r.firstElementChild?.textContent)
    expect(labels).toEqual([
      i18nT('components.changeCards.reason_label', { name: 'Scout' }),
      i18nT('components.changeCards.reason_label', { name: CARD_AUTHOR_DEFAULT }),
    ])
  })

  it('says beside each other chat that its rows stay on the card if this chat declines', () => {
    renderCard(joinedCard(), 'chat-2')
    const stays = screen.getAllByTestId('change-card-asked-in-stays')
    expect(stays).toHaveLength(1)
    expect(stays[0].textContent).toBe(i18nT('components.changeCards.asked_in_stays'))
    expect(screen.getAllByTestId('change-card-asked-in')[0].contains(stays[0])).toBe(true)
  })

  it('says nothing stays where a Decline cancels the whole card: a chat the card does not list', () => {
    renderCard(joinedCard(), 'chat-3')
    expect(screen.getAllByTestId('change-card-asked-in')).toHaveLength(2)
    expect(screen.queryByTestId('change-card-asked-in-stays')).toBeNull()
    expect(screen.getByTestId('change-card-cancel').textContent).toBe(i18nT('components.changeCards.cancel'))
  })

  it('names on Apply every chat one press answers for', () => {
    renderCard(joinedCard(), 'chat-1')
    expect(screen.getByTestId('change-card-apply').textContent).toContain(i18nT('components.changeCards.primary_restart_both'))
  })

  it('names all the chats on Apply once more than two asked', () => {
    const three = joinedCard()
    three.params = { ...three.params, asking: { 'chat-1': '', 'chat-2': '', 'chat-3': '' } }
    renderCard(three, 'chat-1')
    expect(screen.getByTestId('change-card-apply').textContent).toContain(i18nT('components.changeCards.primary_restart_all'))
  })

  it('links the other chat by its title, and names one it cannot find only as another chat', () => {
    renderCard(joinedCard(), 'chat-1')
    expect(screen.getByTestId('change-card-asked-in-link').textContent).toBe('Plan the demo')
    renderCard(joinedCard({ changes: [{ label: 'Reply style', after: 'plain', asked_in: 'chat-9' }, RESTART_ROW], params: { ...joinedCard().params, asking: { 'chat-1': '', 'chat-9': '' } } }), 'chat-1')
    expect(screen.getAllByTestId('change-card-asked-in').at(-1)?.textContent).toContain(i18nT('components.changeCards.asked_in_other_chat'))
  })

  it('draws one chat’s card as any card, its one reason in the card’s reason row', () => {
    renderCard(afterChat1Declined(), 'chat-2')
    expect(screen.queryByTestId('change-card-asked-in')).toBeNull()
    expect(screen.getByTestId('change-card-reason').textContent).toContain('for the demo')
    expect(screen.getByTestId('change-card-cancel').textContent).toBe(i18nT('components.changeCards.cancel'))
    expect(screen.getByTestId('change-card-apply').textContent).toContain(i18nT('components.changeCards.primary_restart_gateway'))
  })
})

describe('a Decline on a restart card two chats asked for', () => {
  it('is worded for this chat’s changes, sends the chat it was pressed in, and keeps the card it returns', async () => {
    const bodies: unknown[] = []
    server.use(http.post('/api/cards/r1/cancel', async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json({ card: afterChat1Declined() })
    }))
    const stored: (Card | null)[] = []
    renderCard(joinedCard(), 'chat-1', c => stored.push(c))
    const decline = screen.getByTestId('change-card-cancel')
    expect(decline.textContent).toBe(i18nT('components.changeCards.decline_restart_own'))
    fireEvent.click(decline)
    await waitFor(() => expect(stored).toHaveLength(1))
    expect(bodies).toEqual([{ revision: 2, slot: 'chat-1' }])
    expect(stored[0]?.revision).toBe(3)
  })

  it('sends no chat from a card one chat asked for, which a Decline cancels whole', async () => {
    const bodies: unknown[] = []
    server.use(http.post('/api/cards/r1/cancel', async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json({ card: { ...afterChat1Declined(), status: 'cancelled' } })
    }))
    renderCard(afterChat1Declined(), 'chat-2')
    fireEvent.click(screen.getByTestId('change-card-cancel'))
    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies).toEqual([{ revision: 3 }])
  })
})

describe('the cached lists once one chat declined its lines', () => {
  it('read declined, with only its own lines, in that chat, and revised in the chat it goes on in', () => {
    const qc = new QueryClient()
    qc.setQueryData(cardsQueryKey('chat-1'), [joinedCard()])
    qc.setQueryData(cardsQueryKey('chat-2'), [joinedCard()])
    qc.setQueryData(cardsQueryKey('chat-3'), [])
    storeCard(qc, afterChat1Declined())
    const mine = qc.getQueryData<Card[]>(cardsQueryKey('chat-1'))?.[0]
    expect(mine).toMatchObject({ status: 'cancelled', revision: 3 })
    expect(mine?.changes.map(c => c.label)).toEqual(['Response verbosity', 'Restart'])
    expect(mine?.params.changes).toEqual([{ path: 'chat.verbosity', value: 'brief' }])
    const theirs = qc.getQueryData<Card[]>(cardsQueryKey('chat-2'))?.[0]
    expect(theirs).toMatchObject({ status: 'pending', revision: 3, title: 'Change Reply style, then restart Kiro Crew' })
    expect(qc.getQueryData<Card[]>(cardsQueryKey('chat-3'))).toEqual([])
  })
})

describe('the work a restart card’s press would cut', () => {
  it('is read after the rows, just above the buttons, in body text', async () => {
    vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue({
      busy: 1, quietRemainingSecs: 0, holders: [{ kind: 'cron', name: 'nightly digest', sinceSecs: 30, count: 1 }], holdersMore: 0,
    })
    renderCard(joinedCard(), 'chat-1')
    const line = await screen.findByTestId('change-card-restart-running')
    expect(line.textContent).toContain('nightly digest')
    expect(before(screen.getByText(RESTART_ROW.after), line)).toBe(true)
    expect(before(line, screen.getByTestId('change-card-apply'))).toBe(true)
    expect(line.className).toContain('text-text')
    expect(line.className).not.toContain('text-muted')
  })

  it('names a chat by its title, not its slot key', async () => {
    vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue({
      busy: 1, quietRemainingSecs: 0, holders: [{ kind: 'turn', name: 'chat-2', sinceSecs: 30, count: 1 }], holdersMore: 0,
    })
    renderCard(joinedCard(), 'chat-1')
    const line = await screen.findByTestId('change-card-restart-running')
    expect(line.textContent).toContain('Plan the demo')
    expect(line.textContent).not.toContain('chat-2')
  })

  it('keeps a scheduled job’s own name, even one that matches a chat’s key', async () => {
    vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue({
      busy: 1, quietRemainingSecs: 0, holders: [{ kind: 'script', name: 'chat-2', sinceSecs: 30, count: 1 }], holdersMore: 0,
    })
    renderCard(joinedCard(), 'chat-1')
    const line = await screen.findByTestId('change-card-restart-running')
    expect(line.textContent).toContain('chat-2')
    expect(line.textContent).not.toContain('Plan the demo')
  })
})
