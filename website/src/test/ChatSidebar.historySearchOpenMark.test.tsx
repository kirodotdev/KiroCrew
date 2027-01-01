/**
 * Test: an Older Sessions search hit that a tab here has open says so, and goes to it.
 *
 * The plain Older Sessions list leaves open sessions out, but its search does not, so
 * without a cue an open hit reads as an older session, and a Slack-started chat the
 * session-list setting hides has no other row that shows it is open. A local hit whose
 * transcript a live slot here reads, and that the chat page can show, says "Open" where
 * a row shows its date, and activating it switches to that tab as a Sessions row does
 * (`openHitSlot`). The cue reads the dashboard's live slots, so it follows a tab that
 * opens or closes after the search answered. A hit with no such tab here shows its date,
 * previews on a click and resumes from its row's Resume control as it does without the
 * cue, whatever the server's `open` mark says, and a
 * crew's hit is never marked open. A hit finds its tab by the transcript the slot
 * reads, under any stem that transcript can occupy, never by the slot's name alone.
 *
 * Mock scaffolding mirrors ChatSidebar.historySearchOrder.test.tsx.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createConnectedTestStore } from './helpers'
import { pressMouse } from './mousePress'
import { ThemeProvider } from '../hooks/useTheme'

const { sessionsSearchMock, resumeChatSlotMock, sessionPreviewMock } = vi.hoisted(() => ({
  sessionsSearchMock: vi.fn(),
  resumeChatSlotMock: vi.fn(),
  sessionPreviewMock: vi.fn(),
}))

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      ...Object.fromEntries(
        [
          'sessions', 'chatSlots', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot',
          'deleteSession', 'agentDetail', 'spawnList', 'fetchHistory', 'renameSlot', 'forkSession',
        ].map(k => [k, vi.fn().mockResolvedValue({})]),
      ),
      chatFolders: vi.fn().mockResolvedValue([]),
      // The history page `fetchHistory` reads once a resume succeeds.
      sessions: vi.fn().mockResolvedValue({ sessions: [], has_more: false }),
      sessionsSearch: sessionsSearchMock,
      resumeChatSlot: resumeChatSlotMock,
      sessionPreview: sessionPreviewMock,
    },
  }
})

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }) as unknown as typeof fetch

import ChatSidebar from '../pages/ChatSidebar'
import { sseSlotPatch, sseSlots } from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import type { ChatSlot, ChatHistoryItem } from '../types'
import type { RootState } from '../store'
import { fmtRelativeTime } from '../pages/chat/sessionOrder'

const QUERY = 'release'
// The instant the tests that check a row's date pin the clock to (`vi.setSystemTime`),
// so the row and the expectation read the same time.
const PINNED_NOW = new Date('2026-12-01T12:00:00Z')
// A Slack-started session's hit while it is closed, and while it is live (the server marks it open).
const SLACK_HIT_CLOSED = { key: 'slack_1785.12', title: 'Release checklist thread', modified: 3_000_000 }
const OPEN_HIT = { ...SLACK_HIT_CLOSED, open: true }
// A dashboard session that is open and pinned in the Sessions list.
const PINNED_HIT = { key: 'dashboard_chat-7', title: 'Release plan pinned', modified: 2_500_000, open: true }
const CLOSED_HIT = { key: 'dashboard_chat-old', title: 'Release notes draft', modified: 2_000_000 }
// A connected crew's session.
const CREW_HIT = { key: 'dashboard_chat-peer', title: 'Release on the build crew', modified: 1_000_000, open: true, instance_id: 'crew-1', instance_name: 'build' }

const slot = (key: string, title: string, extra: Partial<ChatSlot> = {}): ChatSlot => ({
  key, title, messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z', ...extra,
} as ChatSlot)

const histItem = (key: string, title: string): ChatHistoryItem => ({
  key, title, last_ts: '2026-01-01T00:00:00Z',
} as unknown as ChatHistoryItem)

const BASE_SLOTS = [slot('s1', 'Session 1'), slot('chat-7', 'Release plan pinned', { pinned: true, history_key: 'dashboard:chat-7' })]
// The live Slack-started chat behind OPEN_HIT, which the session-list setting hides.
const HIDDEN_SLOT = slot(OPEN_HIT.key, OPEN_HIT.title, { slack_list_hidden: true, history_key: 'slack:1785.12' })
// A crew's slot in this dashboard's store (`peer_id`) that reads the same transcript.
const PEER_SLOT = slot('peer-release', 'Release checklist on a crew', { peer_id: 'crew-1', history_key: 'slack:1785.12' })
// A local chat that reads a transcript named like the crew's hit.
const CREW_NAMESAKE_SLOT = slot('chat-peer', 'Local chat named like the crew one', { history_key: 'dashboard:chat-peer' })
// A resume round trip's file for chat-7, which the server folds back onto chat-7's own.
const STACKED_HIT = { key: 'dashboard_dashboard_chat-7', title: 'Release plan, resumed', modified: 2_400_000, open: true }
// A key outside ASCII, whose stem keeps letters in any script, as the server's
// `[\w\-.]` fold does. Slot names are ASCII today (`_ascii_slot_key`), so this pins
// the fold rather than a name a slot can take now.
const UNICODE_SLOT = slot('chat-ü', 'Release für alle', { history_key: 'dashboard:chat-ü' })
const UNICODE_HIT = { key: 'dashboard_chat-ü', title: UNICODE_SLOT.title, modified: 2_300_000, open: true }
// A live Slack thread from before the channel namespace, whose transcript keeps the
// bare `<ts>` stem (`transcript_stems`).
const LEGACY_SLOT = slot('slack_1785.34', 'Release thread from before the rename', { history_key: 'slack:1785.34' })
const LEGACY_HIT = { key: '1785.34', title: LEGACY_SLOT.title, modified: 2_200_000, open: true }
// A slot from an older payload, which reports only the session it is linked to.
const LINKED_SLOT = slot('chat-linked', 'Release linked chat', { linked_session_key: 'dashboard:release-linked' })
const LINKED_HIT = { key: 'dashboard_release-linked', title: 'Release linked session', modified: 2_100_000, open: true }
// A dashboard chat named like the Slack chat's stem, which reads a transcript of its own.
const NAMESAKE_SLOT = slot(OPEN_HIT.key, 'Release namesake chat', { history_key: `dashboard:${OPEN_HIT.key}` })
// A workflow run's live slot, which the chat page cannot show, linked to a session.
const WORKFLOW_SLOT = slot('workflow-run-7', 'Release workflow', { mode: 'workflow', linked_session_key: 'dashboard:release-run-session' })
const WORKFLOW_HIT = { key: 'dashboard_release-run-session', title: 'Release run session', modified: 2_600_000, open: true }

/** Renders the sidebar over *slots*, with *storeOnly* rows in the store's slot list beside
 *  them. `change` dispatches a store action and renders the sidebar again over *next*, the
 *  rows its page would then pass (the current ones when omitted). */
function renderSidebar(slots: ChatSlot[] = BASE_SLOTS, storeOnly: ChatSlot[] = [], opts: { onSelectSlot?: (key: string) => void } = {}) {
  const history = [histItem('dashboard_chat-gone', 'Placeholder older session')]
  const store = createConnectedTestStore({
    dashboard: {
      status: { platform: 'darwin' },
      slots: [...slots, ...storeOnly], slotsLoaded: true,
    } as unknown as RootState['dashboard'],
    chat: {
      ...chatReducer(undefined, { type: '@@INIT' }),
      activeSlot: 's1', history, historyHasMore: false, historyOffset: history.length,
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tree = (current: ChatSlot[]) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={current}
              activeSlot={'s1'}
              unreadSlots={[]}
              history={history}
              historyHasMore={false}
              defaultAgent={'default'}
              installedAgents={[]}
              onSelectSlot={opts.onSelectSlot}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  let current = slots
  const { rerender } = render(tree(current))
  const change = (action: Parameters<typeof store.dispatch>[0], next: ChatSlot[] = current) => {
    act(() => { void store.dispatch(action) })
    current = next
    rerender(tree(current))
  }
  return { store, change }
}

function openPaneAndSearch(query: string) {
  fireEvent.click(screen.getByRole('button', { name: /^older sessions$/i }))
  fireEvent.change(screen.getByPlaceholderText(/search older sessions/i), { target: { value: query } })
}

/** The Older Sessions pane, which must be open. */
function historyPane(): HTMLElement {
  const pane = document.getElementById('history-pane')
  if (!pane) throw new Error('the Older Sessions pane is closed')
  return pane
}

/** The Older Sessions row whose title line reads *title*. */
function historyRow(title: string): HTMLElement {
  const row = within(historyPane()).getByText(title).closest('[role="button"]')
  if (!(row instanceof HTMLElement)) throw new Error(`no row titled "${title}"`)
  return row
}

/** Clicks the Resume control of the Older Sessions row titled *title*. A click on the
 *  row itself previews a hit with no tab here, so a resume goes through this control. */
function resumeRow(title: string) {
  fireEvent.click(within(historyRow(title)).getByRole('button', { name: 'Resume session' }))
}

/** Waits for the Older Sessions row titled *title*, whatever other list shows that title too. */
async function paneRow(title: string): Promise<HTMLElement> {
  await waitFor(() => historyRow(title))
  return historyRow(title)
}

describe('ChatSidebar – an Older Sessions search hit that a tab here has open says so', () => {
  beforeEach(() => {
    sessionsSearchMock.mockReset()
    sessionsSearchMock.mockResolvedValue({ sessions: [OPEN_HIT, PINNED_HIT, CLOSED_HIT, CREW_HIT] })
    resumeChatSlotMock.mockReset()
    resumeChatSlotMock.mockResolvedValue({ ok: false })
    sessionPreviewMock.mockReset()
    sessionPreviewMock.mockImplementation((key: string) => Promise.resolve({
      key, title: CLOSED_HIT.title, has_more: false, messages: [{ role: 'user', content: 'older question' }],
    }))
    localStorage.clear()
  })
  afterEach(() => { vi.useRealTimers() })

  it('labels each hit a tab here has open, a Slack chat the list hides included, and leaves a closed hit unlabelled', async () => {
    vi.setSystemTime(PINNED_NOW)
    renderSidebar([...BASE_SLOTS, HIDDEN_SLOT])
    openPaneAndSearch(QUERY)
    await waitFor(() => expect(sessionsSearchMock).toHaveBeenCalledWith(QUERY))
    await paneRow(OPEN_HIT.title)

    expect(within(historyRow(OPEN_HIT.title)).getByTestId('history-search-open').textContent).toBe('Open')
    expect(within(historyRow(PINNED_HIT.title)).getByTestId('history-search-open').textContent).toBe('Open')
    expect(within(historyRow(CLOSED_HIT.title)).queryByTestId('history-search-open')).toBeNull()
    // The label is part of the row's accessible name, so a screen reader hears it too.
    expect(historyRow(OPEN_HIT.title)).toHaveAccessibleName(/\bOpen\b/)
    expect(historyRow(CLOSED_HIT.title)).not.toHaveAccessibleName(/\bOpen\b/)
    // It stands where a row shows its date: an open hit shows no date, a closed one does.
    expect(historyRow(OPEN_HIT.title).textContent).not.toContain(fmtRelativeTime(OPEN_HIT.modified))
    expect(historyRow(CLOSED_HIT.title).textContent).toContain(fmtRelativeTime(CLOSED_HIT.modified))
  })

  it('switches to an open hit\'s tab as a Sessions row does, with no resume', async () => {
    const onSelectSlot = vi.fn()
    const { store } = renderSidebar([...BASE_SLOTS, HIDDEN_SLOT], [], { onSelectSlot })
    openPaneAndSearch(QUERY)
    await paneRow(OPEN_HIT.title)

    // A Slack-started chat's tab is named by its transcript's stem.
    pressMouse(historyRow(OPEN_HIT.title))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(HIDDEN_SLOT.key))
    expect(onSelectSlot).toHaveBeenLastCalledWith(HIDDEN_SLOT.key)
    // A dashboard chat's tab, by the transcript key its slot reports.
    pressMouse(historyRow(PINNED_HIT.title))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-7'))
    expect(onSelectSlot).toHaveBeenLastCalledWith('chat-7')
    expect(resumeChatSlotMock).not.toHaveBeenCalled()
  })

  it('sends an open hit\'s Resume control to its tab as a row click does, with no resume', async () => {
    const onSelectSlot = vi.fn()
    const { store } = renderSidebar([...BASE_SLOTS, HIDDEN_SLOT], [], { onSelectSlot })
    openPaneAndSearch(QUERY)
    await paneRow(OPEN_HIT.title)

    resumeRow(OPEN_HIT.title)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(HIDDEN_SLOT.key))
    expect(onSelectSlot).toHaveBeenLastCalledWith(HIDDEN_SLOT.key)
    expect(resumeChatSlotMock).not.toHaveBeenCalled()
    expect(sessionPreviewMock).not.toHaveBeenCalled()
  })

  it('finds an open hit\'s tab by the transcript its slot reads, not by the slot\'s name', async () => {
    sessionsSearchMock.mockResolvedValue({ sessions: [OPEN_HIT, STACKED_HIT, UNICODE_HIT, LINKED_HIT, LEGACY_HIT] })
    const onSelectSlot = vi.fn()
    const { store } = renderSidebar([...BASE_SLOTS, NAMESAKE_SLOT, UNICODE_SLOT, LINKED_SLOT, LEGACY_SLOT], [], { onSelectSlot })
    openPaneAndSearch(QUERY)
    await paneRow(LEGACY_HIT.title)

    // A stacked prefix, which the server folds onto the transcript's own stem.
    pressMouse(historyRow(STACKED_HIT.title))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-7'))
    // A name outside ASCII, which the transcript's stem keeps.
    pressMouse(historyRow(UNICODE_HIT.title))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(UNICODE_SLOT.key))
    pressMouse(historyRow(LINKED_HIT.title))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(LINKED_SLOT.key))
    // A Slack thread's bare `<ts>` stem.
    pressMouse(historyRow(LEGACY_HIT.title))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(LEGACY_SLOT.key))
    expect(resumeChatSlotMock).not.toHaveBeenCalled()
    // The chat named like the Slack chat's stem reads its own transcript, so the hit is
    // not open here: it shows no label and resumes, and which tab the resume answers
    // with is the server's rule, which this mock leaves out.
    expect(within(historyRow(OPEN_HIT.title)).queryByTestId('history-search-open')).toBeNull()
    // A click previews it, so it does not switch to the chat that only shares its name.
    pressMouse(historyRow(OPEN_HIT.title))
    await waitFor(() => expect(sessionPreviewMock).toHaveBeenCalledWith(OPEN_HIT.key, expect.any(AbortSignal)))
    expect(onSelectSlot).not.toHaveBeenCalledWith(NAMESAKE_SLOT.key)
    expect(store.getState().chat.activeSlot).toBe(LEGACY_SLOT.key)
    resumeRow(OPEN_HIT.title)
    await waitFor(() => expect(resumeChatSlotMock).toHaveBeenCalledWith(OPEN_HIT.key, OPEN_HIT.title))
    expect(onSelectSlot).not.toHaveBeenCalledWith(NAMESAKE_SLOT.key)
    expect(store.getState().chat.activeSlot).toBe(LEGACY_SLOT.key)
  })

  it('shows its date and resumes a hit with no tab here, whatever the server marks', async () => {
    vi.setSystemTime(PINNED_NOW)
    sessionsSearchMock.mockResolvedValue({ sessions: [OPEN_HIT, WORKFLOW_HIT, CLOSED_HIT] })
    const { store } = renderSidebar(BASE_SLOTS, [WORKFLOW_SLOT, PEER_SLOT])
    openPaneAndSearch(QUERY)
    await paneRow(CLOSED_HIT.title)

    // The Slack chat's only slot here is a crew's, and the chat page cannot show a
    // run's slot, so both hits read as a closed hit does.
    for (const hit of [OPEN_HIT, WORKFLOW_HIT, CLOSED_HIT]) {
      expect(within(historyRow(hit.title)).queryByTestId('history-search-open')).toBeNull()
      expect(historyRow(hit.title).textContent).toContain(fmtRelativeTime(hit.modified))
    }
    resumeRow(CLOSED_HIT.title)
    await waitFor(() => expect(resumeChatSlotMock).toHaveBeenCalledWith(CLOSED_HIT.key, CLOSED_HIT.title))
    resumeRow(WORKFLOW_HIT.title)
    await waitFor(() => expect(resumeChatSlotMock).toHaveBeenCalledWith(WORKFLOW_HIT.key, WORKFLOW_HIT.title))
    // The server answers the Slack hit's resume with the open session.
    resumeChatSlotMock.mockResolvedValueOnce({ ok: true, key: OPEN_HIT.key, mode: '', surface: '', messages: [], next_before: 0, has_more: false, total: 0 })
    resumeRow(OPEN_HIT.title)
    await waitFor(() => expect(resumeChatSlotMock).toHaveBeenCalledWith(OPEN_HIT.key, OPEN_HIT.title))
    expect(resumeChatSlotMock).toHaveBeenCalledTimes(3)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(OPEN_HIT.key))
  })

  it('previews a hit with no tab here on a click, with no resume and no tab switch', async () => {
    const onSelectSlot = vi.fn()
    const { store } = renderSidebar([...BASE_SLOTS, HIDDEN_SLOT], [], { onSelectSlot })
    openPaneAndSearch(QUERY)
    await paneRow(CLOSED_HIT.title)

    pressMouse(historyRow(CLOSED_HIT.title))
    await waitFor(() => expect(sessionPreviewMock).toHaveBeenCalledWith(CLOSED_HIT.key, expect.any(AbortSignal)))
    expect(await screen.findByRole('dialog', { name: `Preview of ${CLOSED_HIT.title}` })).toBeTruthy()
    expect(resumeChatSlotMock).not.toHaveBeenCalled()
    expect(onSelectSlot).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe('s1')
  })

  it('never marks a crew\'s hit open, even where a tab here reads a transcript of that name', async () => {
    sessionsSearchMock.mockResolvedValue({ sessions: [CREW_HIT, PINNED_HIT] })
    renderSidebar([...BASE_SLOTS, CREW_NAMESAKE_SLOT])
    openPaneAndSearch(QUERY)
    await paneRow(CREW_HIT.title)

    expect(within(historyRow(CREW_HIT.title)).queryByTestId('history-search-open')).toBeNull()
    expect(historyRow(CREW_HIT.title)).not.toHaveAccessibleName(/\bOpen\b/)
    // A local hit with a tab here still says so.
    expect(within(historyRow(PINNED_HIT.title)).getByTestId('history-search-open').textContent).toBe('Open')
  })

  it('follows a tab that closes after the search answered, though the answer still marks it open', async () => {
    sessionsSearchMock.mockResolvedValue({ sessions: [OPEN_HIT] })
    const { change } = renderSidebar([...BASE_SLOTS, HIDDEN_SLOT])
    openPaneAndSearch(QUERY)
    await within(await paneRow(OPEN_HIT.title)).findByTestId('history-search-open')

    change(sseSlotPatch({ removed: [HIDDEN_SLOT.key] }), BASE_SLOTS)
    await waitFor(() => expect(within(historyRow(OPEN_HIT.title)).queryByTestId('history-search-open')).toBeNull())
    // With no tab here, its Resume control resumes it.
    resumeRow(OPEN_HIT.title)
    await waitFor(() => expect(resumeChatSlotMock).toHaveBeenCalledWith(OPEN_HIT.key, OPEN_HIT.title))
  })

  it('labels a hit once a tab here starts reading its transcript, though the answer marks it closed', async () => {
    sessionsSearchMock.mockResolvedValue({ sessions: [SLACK_HIT_CLOSED] })
    const { change } = renderSidebar()
    openPaneAndSearch(QUERY)
    expect(within(await paneRow(SLACK_HIT_CLOSED.title)).queryByTestId('history-search-open')).toBeNull()

    change(sseSlots([...BASE_SLOTS, HIDDEN_SLOT]), [...BASE_SLOTS, HIDDEN_SLOT])
    expect((await within(historyRow(SLACK_HIT_CLOSED.title)).findByTestId('history-search-open')).textContent).toBe('Open')
  })

  it('shows no open label and resumes as before once the search box is cleared', async () => {
    // A live slot reads the plain list's row too, which only a search hit's cue looks for.
    renderSidebar([...BASE_SLOTS, HIDDEN_SLOT], [slot('chat-gone', 'Live chat-gone', { history_key: 'dashboard:chat-gone' })])
    openPaneAndSearch(QUERY)
    await paneRow(OPEN_HIT.title)
    expect(within(historyPane()).getAllByTestId('history-search-open')).toHaveLength(2)

    fireEvent.change(screen.getByPlaceholderText(/search older sessions/i), { target: { value: '' } })
    await paneRow('Placeholder older session')
    expect(within(historyPane()).queryByText(OPEN_HIT.title)).toBeNull()
    expect(screen.queryByTestId('history-search-open')).toBeNull()
    resumeRow('Placeholder older session')
    await waitFor(() => expect(resumeChatSlotMock).toHaveBeenCalledWith('dashboard_chat-gone', 'Placeholder older session'))
  })
})

describe('ChatSidebar – the closed session a Resume is opening', () => {
  beforeEach(() => {
    sessionsSearchMock.mockReset()
    resumeChatSlotMock.mockReset()
    localStorage.clear()
  })

  it('is the marked row until the answer, and the chat being left is again when the open fails', async () => {
    let refuse!: (e: unknown) => void
    resumeChatSlotMock.mockReturnValue(new Promise((_resolve, reject) => { refuse = reject }))
    renderSidebar()
    fireEvent.click(screen.getByRole('button', { name: /^older sessions$/i }))
    const picked = await paneRow('Placeholder older session')
    const marked = () => [...document.querySelectorAll<HTMLElement>('[aria-current="true"]')].map(el => el.title || el.dataset.slotKey || el.closest<HTMLElement>('[data-slot-key]')?.dataset.slotKey)
    const leftOnly = marked()
    expect(leftOnly).toHaveLength(1)
    expect(picked).not.toHaveClass('list-selected')

    // A row click only previews, so the open goes through the row's Resume control.
    resumeRow('Placeholder older session')
    await waitFor(() => expect(marked()).toEqual(['Placeholder older session']))
    expect(historyRow('Placeholder older session')).toHaveClass('list-selected')

    await act(async () => { refuse(new Error('gone')) })
    await waitFor(() => expect(marked()).toEqual(leftOnly))
  })
})
