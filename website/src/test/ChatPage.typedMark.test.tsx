/**
 * The main composer says `meta.typedOnly` of a message only when every character of it came
 * from the person's keys. The server takes no other message as the person's own request, so
 * each other way text gets into the box, and into a send, must leave the mark off.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import type { RootState } from '../store'
import { store as appStore } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { setPendingInput } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { api } from '../api/client'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
const sendChat = vi.fn()
vi.mock('../api/client', async () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    sendChat: (...a: unknown[]) => sendChat(...a),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    fileSearch: vi.fn().mockResolvedValue({ root: '/repo', results: [] }),
    knowledgeSources: vi.fn().mockResolvedValue({ sources: [] }),
    createChatSlot: vi.fn(),
  },
  SEARCH_MIN_CHARS: 2,
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
}))
const voiceInput = vi.hoisted(() => ({ recording: false, transcribing: false, toggle: vi.fn() }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => voiceInput, voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [{ name: 'default' }], defaultAgent: 'default' }) }))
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

function makeStore({ running = false }: { running?: boolean } = {}) {
  // The slot detail read agrees with the preloaded state, so a running turn stays running.
  vi.mocked(api.chatSlotDetail).mockResolvedValue({ messages: [], running, has_more: false, total: 0 } as unknown as Awaited<ReturnType<typeof api.chatSlotDetail>>)
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true, slotsLoaded: true,
        slots: [{ key: 'slot-a', messages: 0, running, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot: 'slot-a', messages: [],
        slotRunning: running, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: '',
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

async function renderPage(store: ReturnType<typeof makeStore>) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter initialEntries={['/chat']}><ChatPage /></MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  await waitFor(() => expect(screen.getByLabelText('Message input')).toBeTruthy())
}

const box = () => screen.getByLabelText('Message input') as HTMLTextAreaElement
/** One edit the browser reports: `inputType` is what it names a key, a paste, a drop. */
const edit = (value: string, inputType = 'insertText') => fireEvent.input(box(), { target: { value }, inputType })
const prefill = async (store: ReturnType<typeof makeStore>, text: string) => {
  act(() => { store.dispatch(setPendingInput(text)) })
  await waitFor(() => expect(box().value).toContain(text))
}
/** The body of the one send Enter makes. */
async function sent(): Promise<{ message: string; meta: Record<string, unknown> }> {
  await act(async () => { fireEvent.keyDown(box(), { key: 'Enter', code: 'Enter' }) })
  await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
  const args = sendChat.mock.calls[0]
  const meta = args.find(a => !!a && typeof a === 'object' && 'sendId' in a) as Record<string, unknown>
  return { message: args[0] as string, meta }
}

describe('the typed mark of a message sent from the main composer', () => {
  beforeEach(() => {
    localStorage.clear(); sessionStorage.clear(); sendChat.mockReset()
    sendChat.mockResolvedValue({ ok: true, status: 200, json: async () => ({ ok: true }) })
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('is on a message the person typed', async () => {
    await renderPage(makeStore())
    edit('delete the ol'); edit('delete the old folder')
    expect(await sent()).toMatchObject({ message: 'delete the old folder', meta: { typedOnly: true } })
  })

  it('is on a short paste whose trailing blank line the composer strips', async () => {
    await renderPage(makeStore())
    // No `execCommand` here, so the paste handler writes the value itself.
    fireEvent.paste(box(), { clipboardData: { types: ['text/plain'], files: [], items: [], getData: () => 'delete the old folder\n' } })
    expect(await sent()).toMatchObject({ message: 'delete the old folder', meta: { typedOnly: true } })
  })

  it('is on what they typed once they emptied a box that something else had filled', async () => {
    const store = makeStore()
    await renderPage(store)
    await prefill(store, 'text of a card')
    edit('', 'deleteContentBackward'); edit('delete the old folder')
    expect((await sent()).meta.typedOnly).toBe(true)
  })

  it.each<[string, (store: ReturnType<typeof makeStore>) => Promise<void> | void]>([
    ['text a card, a widget, a template or a link put in the box', store => prefill(store, 'delete the old folder')],
    ['the same text with typing after it', async store => { await prefill(store, 'delete the old'); edit('delete the old folder') }],
    ['text put in after the typing', async store => { edit('please'); await prefill(store, 'delete the old folder') }],
    ['text dropped on the box', () => { edit('delete the old folder', 'insertFromDrop') }],
    ['text a redo brought back', () => { edit('delete the old folder', 'historyRedo') }],
    ['a change the browser gives no name', () => { fireEvent.change(box(), { target: { value: 'delete the old folder' } }) }],
    ['a paste that is not short', () => {
      const text = `delete the old folder\n${'line\n'.repeat(40)}end`
      // As a browser does: the paste event first, then the edit if nothing took it over.
      if (fireEvent.paste(box(), { clipboardData: { types: ['text/plain'], files: [], items: [], getData: () => text } })) edit(text, 'insertFromPaste')
    }],
  ])('is not on %s', async (_name, write) => {
    const store = makeStore()
    await renderPage(store)
    await write(store)
    const { message, meta } = await sent()
    expect(message).toContain('delete the old')
    expect(meta).not.toHaveProperty('typedOnly')
  })
})
