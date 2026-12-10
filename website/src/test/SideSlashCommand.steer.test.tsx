/**
 * Regression test for /side typed while a turn is running.
 *
 * Slash-command interception lives in send(), but while a turn is running the
 * composer's default Enter action is steer() — which pipes the raw composer
 * text into the running turn without ever consulting interceptSlashCommand.
 * Net effect: `/side` (and `/onboarding`) are steered into the agent as
 * literal text instead of opening the side chat.
 *
 * These tests render the REAL ChatInput inside ChatPage (unlike the other
 * ChatPage suites, which mock it) because the bug is the routing decision
 * between onSend and onSteer — mocking the composer would hide it.
 */
import { describe, it, expect, beforeEach, onTestFinished, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ApiError } from '../api/apiError'
import { queryClient } from '../api/queryClient'
import { KAS_ENGINE_KEY } from '../components/workflows/kas/useKasWorkflows'
import { syncSlotRunningFromServer } from '../store/chatSlice'
import { ThemeProvider } from '../hooks/useTheme'
import { loadDrafts } from '../utils/chatDrafts'
import type { ChatSlot } from '../types'
import type { RootState } from '../store'

const { mockSideOpen, mockSideTurn, mockSendChat, mockChatSlotAgent, mockForkChatSlot } = vi.hoisted(() => ({
  mockSideOpen: vi.fn().mockResolvedValue({ ok: true, open: true, messages: 0, last_run_id: '', created_at: '' }),
  mockSideTurn: vi.fn().mockResolvedValue({ ok: true, run_id: 'r1', messages: 1 }),
  mockSendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true, steered: true }) }),
  mockChatSlotAgent: vi.fn().mockResolvedValue({ ok: true, agent: 'fable', agent_kind: 'template' }),
  mockForkChatSlot: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: new Proxy(
    { sideOpen: mockSideOpen, sideTurn: mockSideTurn, sendChat: mockSendChat, chatSlotAgent: mockChatSlotAgent, forkChatSlot: mockForkChatSlot },
    {
      get: (t, prop) => {
        if (prop in t) return (t as Record<string, unknown>)[prop as string]
        if (prop === 'chatSlotDetail') return vi.fn().mockResolvedValue({ messages: [], has_more: false })
        // List-shaped endpoints: components .map() over these, so `{}` crashes
        // the render tree. slashCommands mirrors the backend list — an empty
        // array would leave the slash menu with zero rows, making Enter a
        // no-op in a way production never is.
        if (prop === 'slashCommands')
          return vi.fn().mockResolvedValue([{ name: '/side' }, { name: '/clear' }])
        if (prop === 'models' || prop === 'workspaces' || prop === 'notifications' || prop === 'pendingQuestions' || prop === 'approvals')
          return vi.fn().mockResolvedValue([])
        return vi.fn().mockResolvedValue({})
      },
    },
  ),
  SEARCH_MIN_CHARS: 2,
}))

// Heavy children that are irrelevant to composer routing — same set the other
// ChatPage suites stub, EXCEPT components/ChatInput which stays real.
vi.mock('react-virtuoso', () => ({ Virtuoso: () => null }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownRenderer', () => ({ default: () => null }))
vi.mock('../components/TypewriterText', () => ({ default: () => null }))
vi.mock('../components/OverlayDrawer', () => ({ default: () => null }))
vi.mock('../components/AgentDropdownList', () => ({ default: () => null }))
vi.mock('../components/ModelDropdownList', () => ({ default: () => null }))
vi.mock('../components/InfoTip', () => ({ default: () => null }))
vi.mock('../components/SegmentedControl', () => ({ default: () => null }))
vi.mock('../components/PendingQuestionCard', () => ({ default: () => null }))
vi.mock('../pages/chat/CollapsibleToolGroup', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../pages/chat/SessionColorPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/SidePanel', () => ({
  default: () => null,
  CHAT_PANE_MIN_W: 480,
  sidePanelFillWidth: () => 480,
}))
vi.mock('../pages/chat', () => ({
  ChatFooter: () => null,
  AssistantMessage: () => null,
  UserMessage: () => null,
  PinnedPrompt: () => null,
  McpInfoButton: () => null,
}))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ contentWidth: 'compact' }),
  CONTENT_WIDTH: { compact: { messages: '900px', input: '916px' }, comfortable: { messages: '84%', input: '85%' }, full: { messages: '92%', input: '93%' } },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }) as unknown as typeof fetch

import ChatPage from '../pages/ChatPage'

const SLOT = 'chat-1'

const runningSlot = (key: string): ChatSlot => ({
  key, title: key, messages: 1, running: true, mode: '', created: '', last_ts: '',
  pending_approval: false, waiting_for_input: false, last_activity_ts: undefined,
})

function renderRunningChatPage() {
  const store = createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots: [runningSlot(SLOT)], approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: SLOT,
      messages: [{ role: 'user', content: 'long running task', cls: 'msg msg-u' }],
      slotRunning: true, slotStopping: false, slotState: 'running',
      slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      lastChunkSeq: undefined, history: [], historyHasMore: false, historyOffset: 0,
      pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
      subagents: {}, toolLog: [], activityOpen: true, activityTab: 'tools', slotActivity: {}, slotHistory: [],
      slotMessages: {}, slotLoading: false,
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/chat']}>
            <ChatPage />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  // Slot hydration on mount runs clearSlotState, which wipes slotRunning; in
  // production recurring WS slot updates re-sync it. Hydration is async here
  // (mocked chatSlotDetail), so tests re-dispatch the sync until the composer
  // reflects the running state — see armRunning().
  return store
}

/** Re-sync running=true until the composer shows the steer split button.
 *  The button needs pending text, so call AFTER typing into the input. */
async function armRunning(store: ReturnType<typeof createTestStore>) {
  await waitFor(() => {
    act(() => {
      store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: true, stopping: false }))
    })
    expect(screen.getByTestId('busy-send-button')).toHaveAttribute('aria-label', 'Steer')
  })
}

beforeEach(() => {
  localStorage.clear()
  vi.clearAllMocks()
})

describe('/side while a turn is running', () => {
  it('Enter routes to steer while running (precondition for the bypass)', async () => {
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input')
    fireEvent.change(input, { target: { value: 'plain steer text' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    // The steer is the same `/api/chat` POST as a send, flagged `steer`
    // (6th argument), through the chat-core transport; `meta.sendId` is the
    // client-minted correlation id the steer path stamps on its optimistic
    // bubble (#6075) — pin its shape, not its random value. There is no
    // bespoke steer helper; the flag is the whole difference.
    await waitFor(() => expect(mockSendChat).toHaveBeenCalled())
    const call = mockSendChat.mock.calls[0]
    expect(call[0]).toBe('plain steer text')
    expect(call[1]).toBe(SLOT)
    expect((call[4] as { sendId?: string }).sendId).toMatch(/^s-/)
    expect(call[5]).toBe(true)
  })

  it('/side opens the side chat instead of being steered into the turn', async () => {
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input')
    fireEvent.change(input, { target: { value: '/side' } })
    await armRunning(store)
    // Bare "/side" keeps the slash menu open, so the first Enter is the menu
    // selection (autocompletes to "/side ") and the second Enter fires the
    // composer — same two-Enter sequence a real user produces.
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect((input as HTMLTextAreaElement).value).toBe('/side '))
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockSideOpen).toHaveBeenCalledWith(SLOT))
    expect(mockSendChat).not.toHaveBeenCalled()
    expect(store.getState().chat.activityTab).toBe('side')
  })

  it('/side <message> forwards the body to sideTurn, not to steer', async () => {
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input')
    fireEvent.change(input, { target: { value: '/side what is this error about' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockSideTurn).toHaveBeenCalledWith(SLOT, 'what is this error about', undefined))
  })

  it('/agent <name> goes to the agent selector, not into the running turn', async () => {
    // The selector refuses mid-turn (409 turn_in_flight, with its own notice);
    // steering the words into the turn would hand them to kiro-cli, where the
    // skill projection refuses `/agent` outright.
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input')
    fireEvent.change(input, { target: { value: '/agent fable' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockChatSlotAgent).toHaveBeenCalledWith(SLOT, 'fable', 'template', { announce: true }))
    expect(mockSendChat).not.toHaveBeenCalled()
  })

  // Idle composer: hydration clears the fixture's running flag, so without
  // armRunning() Enter takes send(), which awaits the switch before clearing.
  async function idleComposer() {
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input') as HTMLTextAreaElement
    await waitFor(() => expect(screen.queryByTestId('busy-send-button')).toBeNull())
    return { store, input }
  }

  it('a committed /agent switch clears the command it took', async () => {
    const { input } = await idleComposer()
    fireEvent.change(input, { target: { value: '/agent fable' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockChatSlotAgent).toHaveBeenCalled())
    await waitFor(() => expect(input.value).toBe(''))
  })

  it('text typed while the /agent switch is in flight survives its success', async () => {
    let commit!: (v: unknown) => void
    mockChatSlotAgent.mockImplementationOnce(() => new Promise(r => { commit = r }))
    const { store, input } = await idleComposer()
    fireEvent.change(input, { target: { value: '/agent fable' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockChatSlotAgent).toHaveBeenCalled())
    fireEvent.change(input, { target: { value: 'the next question' } })
    await act(async () => { commit({ ok: true, agent: 'fable', agent_kind: 'template' }) })
    await waitFor(() => expect(store.getState().dashboard.slots.find(s => s.key === SLOT)?.agent).toBe('fable'))
    expect(input.value).toBe('the next question')
    expect(mockSendChat).not.toHaveBeenCalled()
  })

  // A refused switch reports on the composer's notice, above the kept draft,
  // not on the shell toast that times out.
  it('a refused /agent switch shows its reason on the composer notice', async () => {
    mockChatSlotAgent.mockRejectedValueOnce(new Error('the selected agent choice is not available'))
    const { store, input } = await idleComposer()
    fireEvent.change(input, { target: { value: '/agent fabel' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    const notice = await screen.findByTestId('refused-press-error')
    expect(notice).toHaveTextContent("Couldn't switch agent")
    expect(notice).toHaveTextContent('the selected agent choice is not available')
    expect(input.value).toBe('/agent fabel')
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    expect(mockSendChat).not.toHaveBeenCalled()
  })

  it('a /agent switch refused during a running turn shows the same notice', async () => {
    mockChatSlotAgent.mockRejectedValueOnce(new Error('a turn is in flight here'))
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input') as HTMLTextAreaElement
    fireEvent.change(input, { target: { value: '/agent fable' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    const notice = await screen.findByTestId('refused-press-error')
    expect(notice).toHaveTextContent("Couldn't switch agent")
    expect(notice).toHaveTextContent('a turn is in flight here')
    await waitFor(() => expect(input.value).toBe('/agent fable'))
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
  })

  it('/fork <prompt> forks and sends the prompt into the fork, not into the running turn', async () => {
    mockForkChatSlot.mockResolvedValue({ ok: true, key: 'chat-fork-busy', title: 'chat-fork-busy', messages: 1 })
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input')
    fireEvent.change(input, { target: { value: '/fork try the other branch' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockSendChat).toHaveBeenCalled())
    expect(mockForkChatSlot).toHaveBeenCalledWith(SLOT, undefined, undefined, undefined, undefined)
    expect(mockSendChat).toHaveBeenCalledTimes(1)
    expect(mockSendChat.mock.calls[0][0]).toBe('try the other branch')
    expect(mockSendChat.mock.calls[0][1]).toBe('chat-fork-busy')
  })

  it('keeps a /fork refused after the page was left in its session draft', async () => {
    let refuse!: () => void
    mockForkChatSlot.mockImplementationOnce(() => new Promise((_, rej) => { refuse = () => rej(new ApiError(409, '409: slot cap reached')) }))
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input')
    fireEvent.change(input, { target: { value: '/fork try the other branch' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockForkChatSlot).toHaveBeenCalled())
    cleanup()
    await act(async () => { refuse() })
    await waitFor(() => expect(loadDrafts()[SLOT]).toBe('/fork try the other branch'))
  })

  it('/btw <message> rides the same interception — side turn, not steer', async () => {
    // The alias must stay in lockstep with /side in isInterceptedSlashCommand,
    // or a running turn would swallow "/btw ..." as steer text.
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input')
    fireEvent.change(input, { target: { value: '/btw what is this error about' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockSideTurn).toHaveBeenCalledWith(SLOT, 'what is this error about', undefined))
    expect(mockSendChat).not.toHaveBeenCalled()
  })

  it('restores the composer text when the side turn is rejected', async () => {
    mockSideTurn.mockRejectedValueOnce(new ApiError(409, '409: side turn already in flight'))
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input')
    fireEvent.change(input, { target: { value: '/side my precious question' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    // Cleared optimistically, then restored once the rejection lands.
    await waitFor(() => expect((input as HTMLTextAreaElement).value).toBe('/side my precious question'))
  })

  it('merges the rejected question below text typed while the rejection was in flight', async () => {
    let rejectTurn: (e: Error) => void = () => {}
    mockSideTurn.mockImplementationOnce(
      () => new Promise((_, rej) => { rejectTurn = rej }),
    )
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input')
    fireEvent.change(input, { target: { value: '/side my question' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockSideTurn).toHaveBeenCalled())
    // User starts typing something new before the 409 lands.
    fireEvent.change(input, { target: { value: 'fresh thought' } })
    act(() => rejectTurn(new ApiError(409, '409: side turn already in flight')))
    // mergeIntoDraft contract: new typing survives on top, the recovered
    // question appends after a paragraph break — nothing is lost.
    await waitFor(() =>
      expect((input as HTMLTextAreaElement).value).toBe('fresh thought\n\n/side my question'),
    )
  })
})

describe('the composer notice after a /workflow-* command goes through', () => {
  /** Kiro Workflows on for the composer's intercept (the engine probe's answer). */
  function kasWorkflowsOn() {
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    onTestFinished(() => queryClient.removeQueries({ queryKey: KAS_ENGINE_KEY }))
  }

  it('takes down the refusal an earlier command left, from an idle composer', async () => {
    // Given: Kiro Workflows on, and a /workflow-resume refused because the chat has no live run
    kasWorkflowsOn()
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input') as HTMLTextAreaElement
    await waitFor(() => expect(screen.queryByTestId('busy-send-button')).toBeNull())
    fireEvent.change(input, { target: { value: '/workflow-resume ' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(await screen.findByTestId('refused-press-error')).toHaveTextContent('Workflow request failed')
    // When: the person sends /workflow-status, which goes through
    fireEvent.change(input, { target: { value: '/workflow-status ' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(store.getState().chat.activityTab).toBe('workflows'))
    // Then: the refusal no longer stands above the composer
    await waitFor(() => expect(screen.queryByTestId('refused-press-error')).toBeNull())
  })

  it('takes down the refusal an earlier command left, during a running turn', async () => {
    // Given: Kiro Workflows on, a running turn, and a /workflow-resume refused during it
    kasWorkflowsOn()
    const store = renderRunningChatPage()
    const input = await screen.findByLabelText('Message input') as HTMLTextAreaElement
    fireEvent.change(input, { target: { value: '/workflow-resume ' } })
    await armRunning(store)
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(await screen.findByTestId('refused-press-error')).toHaveTextContent('Workflow request failed')
    await waitFor(() => expect(input.value).toBe('/workflow-resume'))
    fireEvent.change(input, { target: { value: '/workflow-status ' } })
    await armRunning(store)
    expect(screen.getByTestId('refused-press-error')).toBeInTheDocument()
    // When: the person sends /workflow-status, which goes through
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(store.getState().chat.activityTab).toBe('workflows'))
    // Then: the refusal no longer stands above the composer
    await waitFor(() => expect(screen.queryByTestId('refused-press-error')).toBeNull())
    expect(mockSendChat).not.toHaveBeenCalled()
  })
})
