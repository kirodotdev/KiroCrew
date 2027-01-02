/**
 * A `/workflow-run` typed in the chat starts one run per command, however
 * often Send or Enter is pressed before the launch answers: the composer keeps
 * the command while it launches, so the presses after the first must do
 * nothing. A refused launch keeps the command for one more Send, and an
 * ordinary message's send is unchanged.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, act, waitFor, fireEvent } from '@testing-library/react'
import type { RootState } from '../store'
import { store as appStore } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { setActiveSlot, startServerTurn, switchSlot } from '../store/chatSlice'
import dashboardReducer, { sseSlots } from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { resetSendRaceForTests } from '../api/sendRace'
import { resetSendRevisionSeedForTests } from '../hooks/sharedCrew/sendRevisionSeed'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
const sendChat = vi.fn()
const RECIPE = { name: 'review', source: '/work/.kiro/workflows/review.workflow.json', inputs: [{ name: 'pr', type: 'string' }], validationError: null, launchable: true }
vi.mock('../api/client', async () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    sendChat: (...a: unknown[]) => sendChat(...a),
    sharedCrewSendState: vi.fn().mockResolvedValue(null),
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
    kasRecipes: () => Promise.resolve({ recipes: [RECIPE] }),
    kasState: vi.fn().mockResolvedValue({ runs: [], approvals: [], revision: 0 }),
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
// The launch route is the launcher's own tests; here only how many launches the presses make matters.
vi.mock('../components/workflows/kas/launchKasWorkflow', async importOriginal => ({
  ...(await importOriginal<typeof import('../components/workflows/kas/launchKasWorkflow')>()),
  launchKasWorkflow: vi.fn(),
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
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
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { launchKasWorkflow } from '../components/workflows/kas/launchKasWorkflow'
import { KAS_ENGINE_KEY } from '../components/workflows/kas/useKasWorkflows'

const COMMAND = '/workflow-run review pr=1'
const launch = vi.mocked(launchKasWorkflow)

function makeStore() {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true, slotsLoaded: true,
        slots: ['slot-a', 'slot-b'].map(key => ({ key, messages: 0, running: false, mode: '', project: '/work', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })),
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot: 'slot-a', messages: [],
        slotRunning: false, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: '',
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading: false, slotRun: {},
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

let pageStore: ReturnType<typeof makeStore>

async function renderPage(): Promise<HTMLTextAreaElement> {
  const store = makeStore()
  pageStore = store
  vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter initialEntries={['/chat?sid=slot-a']}><ChatPage /></MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  await waitFor(() => expect(screen.getByLabelText('Message input')).toBeTruthy())
  return screen.getByLabelText('Message input') as HTMLTextAreaElement
}

const pressSend = async () => { await act(async () => { fireEvent.click(screen.getByRole('button', { name: /^send/i })) }) }
const pressEnter = (input: HTMLTextAreaElement) => async () => { await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) }) }

/** A launch that answers when the test says so. */
function heldLaunch(): () => void {
  let answer!: () => void
  launch.mockReturnValueOnce(new Promise(r => { answer = () => r({ slot: 'slot-a', workflowId: 'wf_1' }) }))
  return answer
}

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  sendChat.mockReset()
  sendChat.mockResolvedValue({ ok: true, status: 200, json: () => Promise.resolve({ ok: true }) })
  launch.mockReset()
  vi.mocked(api.chatSlotDetail).mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 } as never)
  resetSendRaceForTests()
  resetSendRevisionSeedForTests()
  queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
})
afterEach(() => {
  queryClient.removeQueries({ queryKey: KAS_ENGINE_KEY })
  vi.restoreAllMocks()
})

describe('pressing Send more than once on one /workflow-run', { timeout: 20_000 }, () => {
  it.each([
    ['Send then Send', 'send'],
    ['Send then Enter', 'enter'],
  ])('%s before the launch answers starts one run, and the command clears once it starts', async (_case, second) => {
    // Given: Kiro Workflows on, an idle chat in /work, and a launch that has not answered yet
    const answer = heldLaunch()
    const input = await renderPage()
    fireEvent.change(input, { target: { value: COMMAND } })
    // When: the person presses Send, then Send or Enter again, and the launch then answers
    await pressSend()
    await waitFor(() => expect(launch).toHaveBeenCalledTimes(1))
    await (second === 'send' ? pressSend : pressEnter(input))()
    await act(async () => { answer() })
    // Then: one run was launched, nothing went to the model, and the command left the composer
    await waitFor(() => expect(input.value).toBe(''))
    expect(launch).toHaveBeenCalledTimes(1)
    expect(sendChat).not.toHaveBeenCalled()
  })

  it('after a refused launch keeps the command, and one more Send launches once', async () => {
    // Given: Kiro Workflows on, an idle chat in /work, and a first launch the gateway refuses
    launch.mockRejectedValueOnce(new Error('launch refused'))
    const input = await renderPage()
    fireEvent.change(input, { target: { value: COMMAND } })
    await pressSend()
    expect(await screen.findByText("Couldn't start the run")).toBeTruthy()
    expect(input.value).toBe(COMMAND)
    // When: the person presses Send once more and that launch answers
    launch.mockResolvedValueOnce({ slot: 'slot-a', workflowId: 'wf_1' })
    await pressSend()
    // Then: exactly one more launch went out and the command left the composer
    await waitFor(() => expect(input.value).toBe(''))
    expect(launch).toHaveBeenCalledTimes(2)
    expect(sendChat).not.toHaveBeenCalled()
  })
})

describe('a launch refused after the person opened another chat', { timeout: 20_000 }, () => {
  it.each([
    ['', false],
    [', though that chat is in the middle of a turn', true],
  ])('is not shown over that chat, and is shown when they come back to the one that sent it%s', async (_case, midTurn) => {
    // Given: a launch from slot-a that has not answered
    let refuse!: () => void
    launch.mockReturnValueOnce(new Promise((_, reject) => { refuse = () => reject(new Error('launch refused')) }))
    const input = await renderPage()
    fireEvent.change(input, { target: { value: COMMAND } })
    await pressSend()
    await waitFor(() => expect(launch).toHaveBeenCalledTimes(1))
    // When: the person opens slot-b, and the gateway then refuses slot-a's launch
    await act(async () => { pageStore.dispatch(setActiveSlot('slot-b')) })
    await act(async () => { refuse() })
    // Then: slot-b's composer holds neither the refusal nor the command
    expect(screen.queryByText("Couldn't start the run")).toBeNull()
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('')
    // When: they go back to slot-a
    vi.mocked(api.chatSlotDetail).mockResolvedValue({ messages: [], running: midTurn, has_more: false, total: 0 } as never)
    if (midTurn) {
      pageStore.dispatch(sseSlots(pageStore.getState().dashboard.slots.map(s => ({ ...s, running: s.key === 'slot-a' }))))
      pageStore.dispatch(startServerTurn({ slot: 'slot-a', epoch: 0 }))
    }
    await act(async () => { await pageStore.dispatch(switchSlot('slot-a')) })
    expect(pageStore.getState().chat.slotRunning).toBe(midTurn)
    // Then: the refusal is there with the command it is about
    expect(await screen.findByText("Couldn't start the run")).toBeTruthy()
    await waitFor(() => expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe(COMMAND))
    expect(sendChat).not.toHaveBeenCalled()
  })
})

describe('a launch that starts its run after the person opened another chat', { timeout: 20_000 }, () => {
  it.each([
    ['while that chat is still open', false],
    ['once they are back', true],
  ])('takes its command out of the chat that sent it, %s', async (_when, backFirst) => {
    // Given: a launch from slot-a that has not answered, and slot-b opened meanwhile
    const answer = heldLaunch()
    const input = await renderPage()
    fireEvent.change(input, { target: { value: COMMAND } })
    await pressSend()
    await waitFor(() => expect(launch).toHaveBeenCalledTimes(1))
    const open = (slot: string) => act(async () => { pageStore.dispatch(setActiveSlot(slot)) })
    const typed = () => (screen.getByLabelText('Message input') as HTMLTextAreaElement).value
    await open('slot-b')
    expect(typed()).toBe('')
    // When: the launch answers before or after they go back to slot-a
    if (backFirst) {
      await open('slot-a')
      expect(typed()).toBe(COMMAND)
      await act(async () => { answer() })
    } else {
      await act(async () => { answer() })
      await open('slot-a')
    }
    // Then: the command is gone, so one more Send cannot start a second run
    await waitFor(() => expect(typed()).toBe(''))
    expect(sendChat).not.toHaveBeenCalled()
  })
})

describe('pressing Send twice on an ordinary message', { timeout: 20_000 }, () => {
  it('sends it once, as before', async () => {
    // Given: an idle chat and an ordinary message in the composer
    const input = await renderPage()
    fireEvent.change(input, { target: { value: 'run the report' } })
    // When: the person presses Send, then Enter
    await pressSend()
    await pressEnter(input)()
    // Then: the message went to the chat once and no workflow launched
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
    expect(sendChat.mock.calls[0][0]).toBe('run the report')
    expect(launch).not.toHaveBeenCalled()
  })
})
