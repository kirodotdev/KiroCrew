import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'
import { Routes, Route, useSearchParams } from 'react-router-dom'
import SessionsPage, { recencyGroup } from '../pages/SessionsPage'
import { renderWithProviders, createTestStore } from './helpers'
import type { ChatSlot, ChatTag } from '../types'

// The real ChatPage activates the session named by ?sid= (the path slug is
// decorative), so the stub surfaces that param for assertions.
function ChatStub() {
  const [sp] = useSearchParams()
  return <span data-testid="chat-sid">{sp.get('sid') ?? ''}</span>
}

// The page reads the tag vocabulary through the api client; stub it so tests
// control which tags exist and which carry the status flag.
const chatTags = vi.fn<[], Promise<ChatTag[]>>()
// The saved sidebar sort, which decides how the Pinned group is ordered.
const kirocrewConfig = vi.fn<[], Promise<unknown>>()
vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      chatTags: (...a: unknown[]) => chatTags(...(a as [])),
      kirocrewConfig: (...a: unknown[]) => kirocrewConfig(...(a as [])),
    },
  }
})

const NOW = new Date(2026, 7, 28, 15, 0, 0).getTime() // local Aug 28 2026 15:00

function slot(key: string, title: string, tsMs: number, extra: Partial<ChatSlot> = {}): ChatSlot {
  // No `surface`: the default (empty) surface is the ordinary chat surface per
  // isChatPageSurface.
  return {
    key, title, messages: 1, running: false,
    last_ts: new Date(tsMs).toISOString(), ...extra,
  } as ChatSlot
}

function storeWith(slots: ChatSlot[], unread: string[] = []) {
  const store = createTestStore()
  const state = store.getState()
  return createTestStore({
    ...state,
    // Seeded slots represent a store that has already received its first SSE
    // frame; slotsLoaded:true is what distinguishes "loaded, and empty" from
    // "still loading" (the skeleton branch is tested separately).
    dashboard: { ...state.dashboard, connected: true, slots, unreadSlots: unread, slotsLoaded: true },
  })
}

function renderPage(slots: ChatSlot[], unread: string[] = []) {
  const store = storeWith(slots, unread)
  return renderWithProviders(
    <Routes>
      <Route path="/sessions" element={<SessionsPage />} />
      <Route
        path="/chat/:slug?"
        element={
          <div data-testid="chat-target">
            <ChatStub />
          </div>
        }
      />
    </Routes>,
    { store, route: '/sessions' },
  )
}

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] })
  chatTags.mockResolvedValue([])
  kirocrewConfig.mockResolvedValue({})
})

describe('recencyGroup', () => {
  it('buckets by local calendar day, not rolling 24h windows', () => {
    const now = new Date(2026, 7, 28, 0, 30).getTime() // 00:30 local
    // 1h ago is 23:30 YESTERDAY by calendar even though within 24h.
    expect(recencyGroup(now - 3600_000, now)).toBe('yesterday')
    expect(recencyGroup(now - 60_000, now)).toBe('today')
    expect(recencyGroup(now - 3 * 86400_000, now)).toBe('earlier')
  })

  it('is DST-safe: yesterday start comes from Date day arithmetic', () => {
    // Nov 1 2026, the day US DST falls back (25h day). 2026-11-02 12:00 local:
    const now = new Date(2026, 10, 2, 12, 0).getTime()
    const yesterdayNoon = new Date(2026, 10, 1, 12, 0).getTime()
    expect(recencyGroup(yesterdayNoon, now)).toBe('yesterday')
  })
})

describe('pre-load skeleton', () => {
  it('shows skeleton rows (not the first-run empty state) before the first slots frame lands', async () => {
    // slotsLoaded:false with zero slots is the ambiguous cold-open frame: a
    // bookmark opened on a phone before SSE delivers. Must NOT flash the
    // "No sessions" empty state + create CTA at a user who has sessions.
    const base = createTestStore().getState()
    const store = createTestStore({
      ...base,
      dashboard: { ...base.dashboard, slots: [], unreadSlots: [], slotsLoaded: false },
    })
    renderWithProviders(
      <Routes>
        <Route path="/sessions" element={<SessionsPage />} />
      </Routes>,
      { store, route: '/sessions' },
    )
    expect(await screen.findByTestId('sessions-loading')).toBeInTheDocument()
    expect(screen.queryByTestId('empty-state')).toBeNull()
  })
})

describe('SessionsPage', () => {
  it('renders sessions under recency group headings, newest first', async () => {
    renderPage([
      slot('s-old', 'Old thing', NOW - 5 * 86400_000),
      slot('s-today', 'Fresh thing', NOW - 3600_000),
      slot('s-yday', 'Middle thing', new Date(2026, 7, 27, 12).getTime()),
    ])
    expect(await screen.findByText('Today')).toBeInTheDocument()
    expect(screen.getByText('Yesterday')).toBeInTheDocument()
    expect(screen.getByText('Earlier')).toBeInTheDocument()
    const rows = screen.getAllByTestId(/sessions-row-/)
    expect(rows.map(r => r.getAttribute('data-testid'))).toEqual([
      'sessions-row-s-today', 'sessions-row-s-yday', 'sessions-row-s-old',
    ])
  })

  it('omits empty groups', async () => {
    renderPage([slot('s1', 'Only today', NOW - 60_000)])
    expect(await screen.findByText('Today')).toBeInTheDocument()
    expect(screen.queryByText('Yesterday')).toBeNull()
    expect(screen.queryByText('Earlier')).toBeNull()
  })

  it('navigates to the full chat UX with ?sid=<key> on row click', async () => {
    renderPage([slot('s1', 'A session', NOW - 60_000)])
    fireEvent.click(await screen.findByTestId('sessions-row-s1'))
    expect(screen.getByTestId('chat-target')).toBeInTheDocument()
    // ChatPage activates the session from ?sid= — a key in the path slug is
    // ignored and would silently reopen the last-used session instead.
    expect(screen.getByTestId('chat-sid')).toHaveTextContent('s1')
  })

  it('labels an untitled session "Untitled session", never its key, and still opens the key (#20875)', async () => {
    renderPage([
      slot('chat-9-1785440411', '', NOW - 60_000),
      slot('chat-8-1785440400', 'chat-8-1785440400', NOW - 120_000),
      slot('s-named', 'Named work', NOW - 180_000),
    ])
    const untitled = await screen.findByTestId('sessions-row-chat-9-1785440411')
    expect(untitled).toHaveTextContent('Untitled session')
    expect(untitled.textContent).not.toContain('chat-9-1785440411')
    const keyTitled = screen.getByTestId('sessions-row-chat-8-1785440400')
    expect(keyTitled).toHaveTextContent('Untitled session')
    expect(keyTitled.textContent).not.toContain('chat-8-1785440400')
    expect(screen.getByTestId('sessions-row-s-named')).toHaveTextContent('Named work')

    fireEvent.click(untitled)
    expect(screen.getByTestId('chat-sid')).toHaveTextContent('chat-9-1785440411')
  })

  it('never auto-selects or auto-creates: empty store renders empty state, no slot created', async () => {
    const { store } = renderPage([])
    expect(await screen.findByTestId('empty-state')).toBeInTheDocument()
    expect(store.getState().chat.activeSlot).toBeNull()
    expect(store.getState().dashboard.slots).toHaveLength(0)
  })

  it('filters by search query', async () => {
    renderPage([
      slot('s1', 'Alpha work', NOW - 60_000),
      slot('s2', 'Beta work', NOW - 120_000),
    ])
    fireEvent.change(await screen.findByTestId('sessions-search'), { target: { value: 'alpha' } })
    expect(screen.getByTestId('sessions-row-s1')).toBeInTheDocument()
    expect(screen.queryByTestId('sessions-row-s2')).toBeNull()
  })

  it('shows FilteredEmpty (not the first-run empty state) when a filter hides all sessions, and Clear restores them', async () => {
    renderPage([slot('s1', 'Alpha work', NOW - 60_000)])
    fireEvent.change(await screen.findByTestId('sessions-search'), { target: { value: 'zzz-no-match' } })
    expect(screen.getByTestId('filtered-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('empty-state')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /clear/i }))
    expect(screen.getByTestId('sessions-row-s1')).toBeInTheDocument()
  })

  it('renders the page header title and marks the active chip as the checked radio', async () => {
    renderPage([slot('s1', 'A session', NOW - 60_000)], ['s1'])
    expect(await screen.findByTestId('page-title')).toHaveTextContent('All sessions')
    const unreadChip = screen.getByTestId('sessions-chip-unread')
    expect(unreadChip).toHaveAttribute('role', 'radio')
    expect(unreadChip).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(unreadChip)
    expect(unreadChip).toHaveAttribute('aria-checked', 'true')
  })

  it('Unread chip filters to unread sessions and toggles back to All', async () => {
    renderPage(
      [slot('s1', 'Read', NOW - 60_000), slot('s2', 'Unread', NOW - 120_000)],
      ['s2'],
    )
    expect(await screen.findByTestId('sessions-unread-s2')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('sessions-chip-unread'))
    expect(screen.queryByTestId('sessions-row-s1')).toBeNull()
    expect(screen.getByTestId('sessions-row-s2')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('sessions-chip-unread'))
    expect(screen.getByTestId('sessions-row-s1')).toBeInTheDocument()
  })

  it('counts only visible unread sessions in the chip badge, ignoring orphaned unread keys', async () => {
    // 'ghost' is in unreadSlots but has no visible slot (deleted / non-chat
    // surface); the badge must match the rows the Unread chip reveals.
    renderPage(
      [slot('s1', 'Read', NOW - 60_000), slot('s2', 'Unread', NOW - 120_000)],
      ['s2', 'ghost'],
    )
    const unreadChip = await screen.findByTestId('sessions-chip-unread')
    expect(unreadChip).toHaveTextContent(/^Unread\s*1$/)
  })

  it('echoes the active chip label (not empty quotes) when a chip-only filter hides all sessions', async () => {
    // Unread chip active with zero unread visible cannot happen via clicks
    // (the chip shows no rows only when every unread key is orphaned), so
    // reach it through search+chip: type a query, clear it via the chip path.
    renderPage([slot('s1', 'Read', NOW - 60_000)], ['ghost'])
    fireEvent.click(await screen.findByTestId('sessions-chip-unread'))
    const empty = screen.getByTestId('filtered-empty')
    expect(empty).toHaveTextContent('Unread')
    expect(empty).not.toHaveTextContent('""')
    expect(empty).not.toHaveTextContent('“”')
  })

  it('offers a New session action inside the first-run empty state', async () => {
    renderPage([])
    expect(await screen.findByTestId('sessions-empty-new')).toBeInTheDocument()
  })

  it('offers chips only for status tags in use and filters by them', async () => {
    chatTags.mockResolvedValue([
      { id: 'review', name: 'Review', color: '#a78bfa', order: 1, status: true },
      { id: 'done', name: 'Done', color: '#00d492', order: 2, status: true },  // not in use
      { id: 'proj', name: 'proj', color: '#888888', order: 3 },                // not a status tag
    ])
    renderPage([
      // slot.tags carries tag IDs, mirroring the backend registry.
      slot('s1', 'In review', NOW - 60_000, { tags: ['review', 'proj'] }),
      slot('s2', 'Plain', NOW - 120_000),
    ])
    expect(await screen.findByTestId('sessions-chip-tag-review')).toBeInTheDocument()
    expect(screen.queryByTestId('sessions-chip-tag-done')).toBeNull()
    expect(screen.queryByTestId('sessions-chip-tag-proj')).toBeNull()
    // The chip shows the display NAME, resolved from the id.
    expect(screen.getByTestId('sessions-chip-tag-review')).toHaveTextContent('Review')
    fireEvent.click(screen.getByTestId('sessions-chip-tag-review'))
    expect(screen.getByTestId('sessions-row-s1')).toBeInTheDocument()
    expect(screen.queryByTestId('sessions-row-s2')).toBeNull()
  })

  it('a search bypasses the Unread chip, and clearing the search resumes it (#14886)', async () => {
    // Same rule as the sidebar: a query is a request for a specific session, so
    // an active chip pauses instead of intersecting with it.
    renderPage(
      [slot('s1', 'Read alpha', NOW - 60_000), slot('s2', 'Unread', NOW - 120_000)],
      ['s2'],
    )
    await screen.findByTestId('sessions-row-s1')
    const search = screen.getByTestId('sessions-search')
    // A search with no narrowing chip pauses nothing, so no caption.
    fireEvent.change(search, { target: { value: 'alpha' } })
    expect(screen.queryByTestId('filters-paused-caption')).toBeNull()
    fireEvent.change(search, { target: { value: '' } })
    fireEvent.click(screen.getByTestId('sessions-chip-unread'))
    expect(screen.queryByTestId('sessions-row-s1')).toBeNull()
    // A chip with an empty search box is not paused either.
    expect(screen.queryByTestId('filters-paused-caption')).toBeNull()
    fireEvent.change(search, { target: { value: 'alpha' } })
    expect(screen.getByTestId('sessions-row-s1')).toBeInTheDocument()
    // The search still narrows on its own terms.
    expect(screen.queryByTestId('sessions-row-s2')).toBeNull()
    // The chip stays on, paused: dimmed, with the paused text as tooltip and description.
    const chip = screen.getByTestId('sessions-chip-unread')
    expect(chip).toHaveAttribute('aria-checked', 'true')
    // The sidebar's paused look (dashed border, dimmed).
    expect(chip.className.split(/\s+/)).toContain('border-dashed')
    // The hover text also tells a mouse user that a click clears the chip.
    expect(chip).toHaveAttribute('title', 'Paused while searching · Clear Unread filter')
    expect(chip).toHaveAccessibleDescription('Paused while searching')
    // The reason is on screen, not only in the tooltip.
    expect(screen.getByTestId('filters-paused-caption')).toHaveTextContent('Paused while searching')
    fireEvent.change(search, { target: { value: '' } })
    expect(screen.queryByTestId('filters-paused-caption')).toBeNull()
    expect(screen.queryByTestId('sessions-row-s1')).toBeNull()
    expect(screen.getByTestId('sessions-row-s2')).toBeInTheDocument()
    expect(chip.className.split(/\s+/)).not.toContain('border-dashed')
    expect(chip).not.toHaveAttribute('title')
  })

  it('a search bypasses an active tag chip (#14886)', async () => {
    chatTags.mockResolvedValue([
      { id: 'review', name: 'Review', color: '#a78bfa', order: 1, status: true },
    ])
    renderPage([
      slot('s1', 'In review', NOW - 60_000, { tags: ['review'] }),
      slot('s2', 'Plain beta', NOW - 120_000),
    ])
    fireEvent.click(await screen.findByTestId('sessions-chip-tag-review'))
    expect(screen.queryByTestId('sessions-row-s2')).toBeNull()
    fireEvent.change(screen.getByTestId('sessions-search'), { target: { value: 'beta' } })
    expect(screen.getByTestId('sessions-row-s2')).toBeInTheDocument()
    expect(screen.queryByTestId('sessions-row-s1')).toBeNull()
    expect(screen.getByTestId('sessions-chip-tag-review')).toHaveAttribute('title', 'Paused while searching · Clear Review filter')
    expect(screen.getByTestId('filters-paused-caption')).toHaveTextContent('Paused while searching')
    // The All chip is not a narrowing and never reads as paused.
    expect(screen.getByRole('radio', { name: 'All' })).not.toHaveAttribute('title')
  })

  it('excludes non-chat surfaces (app worker slots)', async () => {
    renderPage([
      slot('s1', 'Chat one', NOW - 60_000),
      slot('s-app', 'App worker', NOW - 60_000, { surface: 'dashboard' }),
    ])
    expect(await screen.findByTestId('sessions-row-s1')).toBeInTheDocument()
    expect(screen.queryByTestId('sessions-row-s-app')).toBeNull()
  })

  it('creates a slot and navigates to it from the New session button', async () => {
    vi.useRealTimers()
    const fetchMock = vi.spyOn(global, 'fetch').mockImplementation(async () =>
      new Response(JSON.stringify({ key: 's-new', messages: 0, running: false }), {
        status: 200, headers: { 'Content-Type': 'application/json' },
      }),
    )
    try {
      renderPage([])
      fireEvent.click(await screen.findByTestId('sessions-new'))
      await waitFor(() => expect(screen.getByTestId('chat-target')).toBeInTheDocument())
    } finally {
      fetchMock.mockRestore()
    }
  })

  it('renders an in-page ErrorNotice when session creation fails, dismissible', async () => {
    vi.useRealTimers()
    const fetchMock = vi.spyOn(global, 'fetch').mockImplementation(async () =>
      new Response('slot pool exhausted', { status: 500 }),
    )
    try {
      renderPage([])
      fireEvent.click(await screen.findByTestId('sessions-new'))
      // The failure must be visible IN the page, not only as a notification
      // (errors-use-error-notice). The page holds no draft, so askAgent is on.
      const notice = await screen.findByTestId('sessions-create-error')
      expect(notice).toBeInTheDocument()
      // unwrap() throws a SERIALIZED plain object, not an Error: the message
      // must come through errMessage(), never render as '[object Object]'.
      expect(notice.textContent).not.toContain('[object Object]')
      // Dismiss clears the notice; the page is usable again.
      fireEvent.click(within(screen.getByTestId('sessions-create-error')).getByRole('button', { name: 'Dismiss' }))
      await waitFor(() => expect(screen.queryByTestId('sessions-create-error')).toBeNull())
    } finally {
      fetchMock.mockRestore()
    }
  })

  it('renders an in-page ErrorNotice when the tags query fails; rows still render', async () => {
    vi.useRealTimers()
    chatTags.mockRejectedValue(new Error('tags backend down'))
    renderPage([slot('s1', 'Still here', NOW - 60_000)])
    expect(await screen.findByTestId('sessions-tags-error')).toBeInTheDocument()
    // Tags failing only degrades the chip row: the session list itself stays up.
    expect(screen.getByTestId('sessions-row-s1')).toBeInTheDocument()
  })

  it('surfaces a pinned session in a Pinned group above the recency groups', async () => {
    // Pinning is a reachability promise (pinnedSessionOrder.ts): a pinned
    // session the user parked weeks ago must stay findable above Today.
    renderPage([
      slot('s-old-pinned', 'Parked but pinned', NOW - 30 * 24 * 3_600_000, { pinned: true }),
      slot('s-today', 'Fresh unpinned', NOW - 60_000),
    ])
    const sections = await screen.findAllByRole('region')
    expect(sections[0]).toHaveAccessibleName('Pinned')
    expect(within(sections[0]).getByTestId('sessions-row-s-old-pinned')).toBeInTheDocument()
    // The pinned session does NOT also appear in a recency bucket.
    expect(screen.getAllByTestId('sessions-row-s-old-pinned')).toHaveLength(1)
    expect(within(sections[1]).getByTestId('sessions-row-s-today')).toBeInTheDocument()
  })

  it('orders the Pinned group newest first under the default sort, whatever pin_rank says', async () => {
    renderPage([
      slot('s-a', 'Pinned, touched recently', NOW - 60_000, { pinned: true, pin_rank: 1 }),
      slot('s-b', 'Pinned, ranked first by hand', NOW - 3_600_000, { pinned: true, pin_rank: 0 }),
    ])
    const sections = await screen.findAllByRole('region')
    const rows = within(sections[0]).getAllByTestId(/sessions-row-/)
    expect(rows[0]).toHaveAttribute('data-testid', 'sessions-row-s-a')
    expect(rows[1]).toHaveAttribute('data-testid', 'sessions-row-s-b')
  })

  it('orders the Pinned group by the stored pin order under the Manual sort', async () => {
    // Under Manual the sidebar draws pins in the gateway's pinned order (pin_rank).
    kirocrewConfig.mockResolvedValue({ dashboard: { session_sort: 'manual' } })
    renderPage([
      slot('s-a', 'Pinned, touched recently', NOW - 60_000, { pinned: true, pin_rank: 1 }),
      slot('s-b', 'Pinned, ranked first by hand', NOW - 3_600_000, { pinned: true, pin_rank: 0 }),
    ])
    const sections = await screen.findAllByRole('region')
    // Recency alone would put s-a first; the manual order says s-b.
    await waitFor(() => {
      const rows = within(sections[0]).getAllByTestId(/sessions-row-/)
      expect(rows[0]).toHaveAttribute('data-testid', 'sessions-row-s-b')
      expect(rows[1]).toHaveAttribute('data-testid', 'sessions-row-s-a')
    })
  })
})
