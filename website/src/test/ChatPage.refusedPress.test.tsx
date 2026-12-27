/**
 * Regression test: a server-refused regenerate or switch-variant press renders
 * the refusal above the composer instead of dying in console.warn.
 *
 * Why this is pinned at the ChatPage layer: the two presses live in different
 * shapes — `handleRegenerate` is a memoized callback, the switch-variant handler
 * is built inline inside the message renderer — but both must land their
 * rejection on the ONE shared refused-press surface. A unit test of either
 * handler passes whether or not the surface exists; only the mounted page
 * proves the refusal becomes pixels.
 *
 * The behaviour being defended: these endpoints re-check under the slot lock
 * and refuse for ordinary, user-actionable reasons (a turn already running, a
 * stop in progress, a pending approval, a readiness probe that timed out). The
 * old catch logged to the console, so the button flicked to disabled and
 * straight back with nothing on screen — the user's only theory was "the click
 * did nothing", and the next move was pressing it again.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, act, waitFor, fireEvent, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import chatReducer, { setActiveSlot, setSlotRunning } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import { ApiError } from '../api/apiError'

interface VirtuosoMockProps {
  data?: unknown[]
  itemContent: (index: number, item: unknown) => ReactNode
}
vi.mock('react-virtuoso', () => ({ Virtuoso: ({ data, itemContent }: VirtuosoMockProps) => <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div> }))

/**
 * ChatPage refetches the active slot on mount and the response REPLACES
 * `chat.messages`, so the fetch and the preloaded store must tell the same
 * story or the transcript this test clicks on would be silently blanked.
 */
type Msg = { role: string; content: string; ts?: string; variants?: { content: string; ts?: string }[]; variant_idx?: number; meta?: Record<string, unknown> }
const detail = vi.hoisted(() => ({ messages: [] as Msg[] }))
const regenerateSlot = vi.hoisted(() => vi.fn())
const switchVariant = vi.hoisted(() => vi.fn())
const continueSlot = vi.hoisted(() => vi.fn())
const rewind = vi.hoisted(() => vi.fn())
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn(async () => ({ messages: detail.messages, running: false, has_more: false, total: detail.messages.length })),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    dashboardConfig: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    regenerateSlot: (...a: unknown[]) => regenerateSlot(...a),
    switchVariant: (...a: unknown[]) => switchVariant(...a),
    continueSlot: (...a: unknown[]) => continueSlot(...a),
    rewind: (...a: unknown[]) => rewind(...a),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPage from '../pages/ChatPage'

function makeStore(messages: Msg[], extraSlots: string[] = []) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null,
        slots: ['slot-a', ...extraSlots].map(key => ({ key, messages: messages.length, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })),
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot: 'slot-a', messages,
        slotRunning: false, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: null,
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading: false,
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

/**
 * Ceiling for the refused-press notice. The press awaits the (rejected) slot
 * request, then the notice is committed by a state update that re-renders the
 * WHOLE ChatPage behind it -- a chain that ran past the 1000ms default under load
 * in one of four full runs. A named ceiling, not a longer guess
 * (website/docs/testing.md).
 */
const NOTICE_READY = { timeout: 5000 }

async function renderWith(messages: Msg[], extraSlots: string[] = []) {
  detail.messages = messages
  const store = makeStore(messages, extraSlots)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter><ChatPage /></MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  return store
}

const plainTurn: Msg[] = [
  { role: 'user', content: 'hello' },
  { role: 'assistant', content: 'first answer' },
]

const variantTurn: Msg[] = [
  { role: 'user', content: 'hello' },
  {
    role: 'assistant', content: 'take two',
    variants: [{ content: 'take one' }, { content: 'take two' }],
    variant_idx: 1,
  },
]

/** Nothing came back at all — the shape that offers Continue in the composer. */
const interruptedTurn: Msg[] = [{ role: 'user', content: 'do the thing' }]

beforeEach(() => {
  regenerateSlot.mockReset()
  switchVariant.mockReset()
  continueSlot.mockReset()
  rewind.mockReset()
})

describe('refused presses render the notice above the composer', () => {
  const repliesWithStableRowIds: Array<[string, Msg[]]> = [
    ['a second press after the re-run settled', [
      { role: 'user', content: 'hello' },
      { role: 'assistant', content: 'take two', meta: { mid: 'row-settled' }, variants: [{ content: 'take one' }, { content: 'take two' }], variant_idx: 1 },
    ]],
    ['a press after switching away and back', [
      { role: 'user', content: 'hello' },
      { role: 'assistant', content: 'take one', meta: { mid: 'row-switched' }, variants: [{ content: 'take one', ts: 't1' }, { content: 'take two', ts: 't2' }], variant_idx: 0 },
    ]],
    ['a press on the streamed reply before the next row fetch', [
      { role: 'user', content: 'hello' },
      { role: 'assistant', content: 'streamed answer', meta: { mid: 'row-streamed' } },
    ]],
  ]

  it.each(repliesWithStableRowIds)('%s sends the server row id', async (_name, rows) => {
    regenerateSlot.mockResolvedValue({ ok: true })
    await renderWith(rows)

    fireEvent.click(screen.getByRole('button', { name: 'Regenerate response' }))

    const expected = (rows[1].meta as { mid: string }).mid
    await waitFor(() => expect(regenerateSlot).toHaveBeenCalledWith('slot-a', expected))
  })

  it('a row without an id regenerates without one', async () => {
    regenerateSlot.mockResolvedValue({ ok: true })
    await renderWith(plainTurn)

    fireEvent.click(screen.getByRole('button', { name: 'Regenerate response' }))

    await waitFor(() => expect(regenerateSlot).toHaveBeenCalledWith('slot-a'))
  })

  it('translates a moved-reply refusal instead of showing the server language', async () => {
    regenerateSlot.mockRejectedValue(new ApiError(
      409,
      'server wording',
      JSON.stringify({ error: 'server wording', code: 'reply_moved' }),
    ))
    await renderWith([{ role: 'user', content: 'hello' }, { role: 'assistant', content: 'answer', meta: { mid: 'row-a' } }])

    fireEvent.click(screen.getByRole('button', { name: 'Regenerate response' }))

    const notice = await screen.findByTestId('refused-press-error', {}, NOTICE_READY)
    expect(notice.textContent).toContain('The chat and this page disagree about which reply is the newest. Check for a new reply or load earlier messages, then press Regenerate again.')
    expect(notice.textContent).not.toContain('server wording')
  })

  it('a refused regenerate shows the server reason with the per-action title', async () => {
    regenerateSlot.mockRejectedValue(new Error('A turn is already running'))
    await renderWith(plainTurn)

    fireEvent.click(screen.getByRole('button', { name: 'Regenerate response' }))

    const notice = await screen.findByTestId('refused-press-error', {}, NOTICE_READY)
    expect(notice.textContent).toContain("Couldn't regenerate")
    expect(notice.textContent).toContain('A turn is already running')
    // Theme overlays and the guide panel keep clear of it, as of the composer.
    expect(notice).toHaveAttribute('data-guide-keep-clear')
  })

  it('draws the notice on the dock glass, with no box of its own', async () => {
    regenerateSlot.mockRejectedValue(new Error('A turn is already running'))
    await renderWith(plainTurn)

    fireEvent.click(screen.getByRole('button', { name: 'Regenerate response' }))

    // The dock floats over the transcript, and a translucent tint lets the
    // text scrolled under it show through the notice.
    const alert = within(await screen.findByTestId('refused-press-error', {}, NOTICE_READY)).getByRole('alert')
    expect(alert.parentElement).toHaveClass('liquid-glass', 'glass-thick', 'glass-danger')
    expect(alert.className).not.toMatch(/\bbg-danger-subtle\b/)
  })

  it('a refused switch-variant shows the server reason, and dismiss clears it', async () => {
    switchVariant.mockRejectedValue(new Error('stop in progress'))
    await renderWith(variantTurn)

    fireEvent.click(screen.getByRole('button', { name: 'Previous version' }))

    const notice = await screen.findByTestId('refused-press-error', {}, NOTICE_READY)
    expect(notice.textContent).toContain("Couldn't switch version")
    expect(notice.textContent).toContain('stop in progress')
    expect(switchVariant).toHaveBeenCalledWith('slot-a', 0)

    fireEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(screen.queryByTestId('refused-press-error')).toBeNull())
  })

  it('a refused continue shows the server reason with its own title', async () => {
    // Continue is the third press on this surface. It is refused by the same
    // slot-lock re-check as the other two (sub-agents still delivering, a queued
    // message, a pending approval), and before this it was the loudest silent
    // failure of the three: the button sits on the error card of a turn that
    // already failed, so "nothing happened" reads as the recovery itself being
    // broken.
    continueSlot.mockRejectedValue(new Error('sub-agents are running'))
    await renderWith(interruptedTurn)

    fireEvent.click(screen.getByTestId('composer-continue'))

    const notice = await screen.findByTestId('refused-press-error', {}, NOTICE_READY)
    expect(notice.textContent).toContain("Couldn't continue")
    expect(notice.textContent).toContain('sub-agents are running')
  })

  it('a turn taking over retires the refusal', async () => {
    regenerateSlot.mockRejectedValue(new Error('pending approval'))
    const store = await renderWith(plainTurn)

    fireEvent.click(screen.getByRole('button', { name: 'Regenerate response' }))
    await screen.findByTestId('refused-press-error', {}, NOTICE_READY)

    // The turn starting is the success signal for whatever the slot was busy
    // with — the old reason would now describe a state that passed.
    await act(async () => { store.dispatch(setSlotRunning(true)) })
    await waitFor(() => expect(screen.queryByTestId('refused-press-error')).toBeNull())
  })
})

/** A settled turn whose user row carries the ts edit-and-resend rewinds to. */
const editableTurn: Msg[] = [
  { role: 'user', content: 'original question', ts: '2026-05-21T16:00:00Z' },
  { role: 'assistant', content: 'first answer', ts: '2026-05-21T16:00:01Z' },
]

function editAndResend(text: string) {
  fireEvent.click(screen.getByTestId('edit-message'))
  const editor = screen.getByLabelText('Edit message')
  fireEvent.change(editor, { target: { value: text } })
  fireEvent.keyDown(editor, { key: 'Enter', shiftKey: false })
}

describe('a refused edit-and-resend shows why and restores the transcript', () => {
  const refusals: [string, unknown, string][] = [
    [
      'the 503 sign-in wall',
      new ApiError(503, 'Kiro CLI setup or sign-in is required before starting a session.', JSON.stringify({ code: 'kiro_prerequisite_required' })),
      'Kiro CLI setup or sign-in is required',
    ],
    ['a 409 running slot', new ApiError(409, 'slot is running'), 'slot is running'],
    ['a network failure', new TypeError('Failed to fetch'), 'Failed to fetch'],
  ]

  it.each(refusals)('%s', async (_name, err, reason) => {
    rewind.mockRejectedValue(err)
    const store = await renderWith(editableTurn)

    editAndResend('edited question')

    const notice = await screen.findByTestId('refused-press-error', NOTICE_READY)
    expect(notice.textContent).toContain("Couldn't edit and resend")
    expect(notice.textContent).toContain(reason)
    expect(rewind).toHaveBeenCalledWith('slot-a', '2026-05-21T16:00:00Z', 'edited question', undefined)
    // The rollback still restores the pre-edit rows.
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['original question', 'first answer'])
  })

  it('a refusal that lands after a slot switch shows no notice on the new slot', async () => {
    let reject: (e: unknown) => void = () => {}
    rewind.mockImplementation(() => new Promise((_resolve, rej) => { reject = rej }))
    const store = await renderWith(editableTurn, ['slot-b'])

    editAndResend('edited question')
    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    await act(async () => { store.dispatch(setActiveSlot('slot-b')) })
    await act(async () => { reject(new ApiError(409, 'slot is running')) })

    expect(store.getState().chat.activeSlot).toBe('slot-b')
    expect(screen.queryByTestId('refused-press-error')).toBeNull()
  })

  it('a successful rewind keeps the edit and shows no notice', async () => {
    rewind.mockResolvedValue({ ok: true, at_message_index: 0 })
    const store = await renderWith(editableTurn)

    editAndResend('edited question')

    await waitFor(() => expect(rewind).toHaveBeenCalledWith('slot-a', '2026-05-21T16:00:00Z', 'edited question', undefined))
    await act(async () => { await Promise.resolve() })
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['edited question'])
    expect(screen.queryByTestId('refused-press-error')).toBeNull()
  })
})
