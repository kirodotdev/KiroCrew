import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [{ role: 'assistant', content: 'hi', cls: '' }], running: false, has_more: false, total: 1 }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    createChatSlot: vi.fn().mockResolvedValue({ key: 'new-slot', title: 'new-slot', messages: 0, running: false }),
    setSlotColor: vi.fn().mockResolvedValue({ ok: true }),
    setSlotFolder: vi.fn().mockResolvedValue({ ok: true }),
    chatSlotProject: vi.fn().mockResolvedValue({ ok: true }),
    fileSearch: vi.fn().mockResolvedValue({
      root: '/repo',
      results: [
        { path: '/repo/src/widgets', name: 'widgets', size: 0, mtime: 1_700_000_000, kind: 'dir' },
        { path: '/repo/src/main.ts', name: 'main.ts', size: 10, mtime: 1_700_000_000, kind: 'file' },
      ],
    }),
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
// Minimal SidePanel stand-in driving handleAddToContext's FILE branch (the
// tree's "Add to chat" action) for two files whose rels are `report` and
// `report,` -- both legal names, the shorter a consumable prefix of the longer.
vi.mock('../pages/chat/SidePanel', () => ({
  CHAT_PANE_MIN_W: 320,
  sidePanelFillWidth: () => undefined,
  default: () => null,
}))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPage from '../pages/ChatPage'
import { api } from '../api/client'
import { loadPromptStash } from '../utils/promptStash'
import { stubFileKinds } from './fileKindsStub'
import { pressMouse } from './mousePress'

function makeStore(
  activeSlot: string,
  slots: { key: string; project?: string }[],
  messages: { role: string; content: string; cls: string }[] = [{ role: 'assistant', content: 'hi', cls: '' }],
) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true, slots: slots.map(s => ({ key: s.key, project: s.project, messages: 1, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })),
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot, messages,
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

async function renderPage(store: ReturnType<typeof makeStore>) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  let result!: ReturnType<typeof render>
  await act(async () => {
    result = render(
      <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter><ChatPage /></MemoryRouter>
        </ThemeProvider>
      </Provider>
      </QueryClientProvider>,
    )
  })
  await waitFor(() => expect(screen.getByLabelText('Message input')).toBeTruthy())
  return result
}

/** Type an @-token and pick main.ts from the file picker. Returns the textarea. */
async function pickFile() {
  const ta = screen.getByLabelText('Message input') as HTMLTextAreaElement
  fireEvent.change(ta, { target: { value: '@mai' } })
  const row = await screen.findByText('main.ts', undefined, { timeout: 3000 })
  pressMouse(row)
  await waitFor(() => expect(ta.value).toContain('@src/main.ts'))
  await screen.findByLabelText('Remove')
  return ta
}

const PICKED = '/repo/src/main.ts'

const pressStash = (el: Element) => {
  const init = { key: 's', code: 'KeyS', ctrlKey: true }
  fireEvent.keyDown(el, init)
  fireEvent.keyUp(el, init)
}

/** Pick main.ts with `@`, finish the sentence, stash it, then restore it. */
async function stashAndRestorePicked(ta: HTMLTextAreaElement) {
  fireEvent.change(ta, { target: { value: ta.value + 'explain' } })
  await act(async () => { pressStash(ta) })
  await waitFor(() => expect(ta.value).toBe(''))
  expect(screen.queryByLabelText('Remove')).not.toBeInTheDocument()
  expect(loadPromptStash('slot-a').map(e => [e.text, e.files])).toEqual([['@src/main.ts explain', [PICKED]]])
  await act(async () => { pressStash(ta) })
  await waitFor(() => expect(ta.value).toBe('@src/main.ts explain'))
}

async function send(ta: HTMLTextAreaElement) {
  await act(async () => { fireEvent.keyDown(ta, { key: 'Enter' }) })
  await waitFor(() => expect(api.sendChat).toHaveBeenCalled())
  return vi.mocked(api.sendChat).mock.calls.at(-1)![0] as string
}

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  vi.mocked(api.sendChat).mockClear()
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ChatPage prompt stash with a picked file', { timeout: 15_000 }, () => {
  it('does not re-stage a picked file the restore left out once its mention is back', async () => {
    const probe = stubFileKinds({ [PICKED]: 'missing' })
    const store = makeStore('slot-a', [{ key: 'slot-a', project: '/repo' }])
    await renderPage(store)
    const ta = await pickFile()
    await stashAndRestorePicked(ta)
    expect(probe).toHaveBeenCalledTimes(1)
    expect(probe).toHaveBeenCalledWith([PICKED])
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Stashed draft restored without main.ts, which can no longer be found.')
    // The restored text, with its `@mention`, is committed and edited again:
    // the reconciliation sees the mention and must still not bring the chip back.
    fireEvent.change(ta, { target: { value: ta.value + ' please' } })
    await act(async () => {})
    expect(screen.queryByLabelText('Remove')).not.toBeInTheDocument()
    const llm = await send(ta)
    expect(llm).toContain('@src/main.ts explain please')
    expect(llm).not.toContain('[attached_file')
  })

  it('brings a kept picked file back as a chip whose remove still strips its mention', async () => {
    stubFileKinds()
    const store = makeStore('slot-a', [{ key: 'slot-a', project: '/repo' }])
    await renderPage(store)
    const ta = await pickFile()
    await stashAndRestorePicked(ta)
    await screen.findByLabelText('Remove')
    expect(screen.getByRole('group', { name: PICKED })).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Remove'))
    await waitFor(() => expect(ta.value).not.toContain('@src/main.ts'))
    expect(screen.queryByLabelText('Remove')).not.toBeInTheDocument()
  })
})
