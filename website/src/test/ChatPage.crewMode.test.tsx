/**
 * Crew Mode on ChatPage: the switch sits right of the memory chip on a new chat,
 * turns the chat to the existing conductor through the ordinary agent switch, and
 * swaps the empty chat's welcome page for the Crew Mode one. Once pressed, both the
 * memory-mode chip and the Crew Mode chip leave the composer; until the first
 * message the composer's mark turns it off again, after that nothing does. WelcomeView is mocked to nothing, so
 * a Crew Mode page found here comes from ChatPage's own branch.
 */
import { afterEach, beforeAll, beforeEach, describe, it, expect, vi } from 'vitest'
import { render, screen, act, fireEvent, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import chatReducer, { appendMessage, setActiveSlot, setCrewModeSuggestion } from '../store/chatSlice'
import dashboardReducer, { sseStatus, updateSlot } from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { ThemeProvider } from '../hooks/useTheme'
import { store as appStore, type RootState } from '../store'
import { BUSY_SEND_MODE_LS_KEY } from '../components/BusySendButton'
import AppConfirmHost from '../components/AppConfirmHost'

interface VirtuosoMockProps {
  data?: unknown[]
  itemContent: (index: number, item: unknown) => ReactNode
}
vi.mock('react-virtuoso', () => ({ Virtuoso: ({ data, itemContent }: VirtuosoMockProps) => <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div> }))

type Msg = { role: string; content: string; meta?: Record<string, unknown> }
// `running` is the reply state the slot detail read reports; `hold` keeps that read
// pending, so the page stays in its loading state.
const detail = vi.hoisted(() => ({ messages: [] as Msg[], running: false, hold: false }))
const createChatSlot = vi.hoisted(() => vi.fn())
const deleteChatSlot = vi.hoisted(() => vi.fn().mockResolvedValue(undefined))
// An empty name is "use the default": the server stamps the default template.
const chatSlotAgent = vi.hoisted(() => vi.fn(async (_slot: string, agent: string) => ({ agent: agent || 'default', workspace: 'default' })))
const dashboardConfig = vi.hoisted(() => vi.fn().mockResolvedValue({}))
// The worker list read; by default it fails, which the breadcrumb says with a notice.
const crewWorkers = vi.hoisted(() => vi.fn((): Promise<unknown> => Promise.reject(new Error('no worker list'))))
const sendChat = vi.hoisted(() => vi.fn(async () => ({ ok: true, json: async () => ({ ok: true }) })))
// The native (macOS) screenshot; a test keeps it pending to model `screencapture -i`.
const screenshot = vi.hoisted(() => vi.fn())
vi.mock('../api/client', () => ({
  api: {
    createChatSlot,
    deleteChatSlot,
    chatSlotAgent,
    dashboardConfig,
    crewWorkers,
    sendChat,
    screenshot,
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn(() => detail.hold
      ? new Promise(() => {})
      // A copy: the store freezes the rows it was preloaded with.
      : Promise.resolve({ messages: structuredClone(detail.messages), running: detail.running, has_more: false, total: detail.messages.length })),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
  },
  SEARCH_MIN_CHARS: 2,
}))
// The endpointer's auto-submit, captured so a test can fire it as the voice
// hook would; the mic itself stays hidden (`voiceInputSupported: false`).
const voice = vi.hoisted(() => ({ onEndpoint: null as (() => void) | null }))
vi.mock('../hooks/useVoiceInput', () => ({
  useVoiceInput: (_onText: unknown, opts?: { onEndpoint?: () => void }) => {
    voice.onEndpoint = opts?.onEndpoint ?? null
    return { recording: false, transcribing: false, toggle: vi.fn() }
  },
  voiceInputSupported: false,
}))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
// `choices`: the catalog rows, through the same conductor filter the real hook applies.
const agentsState = vi.hoisted(() => ({ defaultAgent: 'default', choices: undefined as Array<{ name: string; selection_kind: string }> | undefined }))
vi.mock('../hooks/useAgents', async () => {
  const { withoutConductors } = await import('../lib/crewMode')
  return { useAgents: () => ({ agents: [], defaultAgent: agentsState.defaultAgent, ...(agentsState.choices ? { choices: withoutConductors(agentsState.choices) } : {}) }) }
})
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }), emitSlotFocused: () => {}, endSplitPaneFocus: () => {} }))
// A test gives one memory switch a sentinel timeout, to fire it by hand.
const switchTimeout = vi.hoisted(() => vi.fn(() => 15_000))
vi.mock('../utils/memorySwitchTimeout', () => ({ memorySwitchTimeoutMs: switchTimeout }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPage from '../pages/ChatPage'
import { api } from '../api/client'
import { setCrewModeCatalog } from '../lib/crewMode'
import { openCrewSession } from '../pages/chat/command-center/CrewWorkerList'
import { __resetPanelTabs, panelStripOf } from '../hooks/usePanelTabs'
// The surface registry is populated by module side effect, and only `App.tsx`
// imports it in production -- so a harness that mounts ChatPage directly starts
// with an EMPTY registry and every surface lookup misses. Import it here for the
// same reason the app does. (The miss degrades safely to the surface-free
// sentence, which is what the unregistered-surface case below asserts.)
import '../surfaces/builtins'
import { turnOffCrewModeAsLts } from './crewModeOff'
import { pressMouse } from './mousePress'
import { isComposerSendHeld, takeComposerArrivals } from '../utils/composerSendHolds'
import { captureMockDefaults } from './mockDefaults'
import { pressSplitChord } from './splitChordPress'

const restoreApiDefaults = captureMockDefaults(api)
beforeEach(restoreApiDefaults)

// ChatPage loads the split view (SessionGridView) lazily. Its first load is a transform
// that can take seconds on a busy runner, so it is done once here; after that a split
// draws its grid a few ticks after the chord.
beforeAll(async () => { await import('../components/SessionGridView') })

type Slot = {
  messages: Msg[]; mode?: string; agent?: string; agentKind?: string; origin?: string; memoryMode?: string; slotKeys?: string[]
  /** Who dispatched this session: set, it is not a root session and has no Overview. */
  createdBy?: string
  instanceId?: string
  /** The Crew Mode root this slot is a worker of. */
  crewRoot?: string
  /** The server's `crew_mode_root` stamp on this slot. */
  crewModeRootStamp?: boolean
  slotRunning?: boolean
  /** The listed slot's `running`, which follows the server. */
  listedRunning?: boolean
  slotLoading?: boolean
  activityOpen?: boolean
  /** The worker's slot row says a tool approval waits. */
  pendingApproval?: boolean
  /** The gateway connection is up (sends are not refused as offline). */
  connected?: boolean
}

function makeStore({ messages, mode = '', agent = 'default', agentKind = '', origin = 'user', memoryMode = 'persistent', slotKeys = ['slot-a'], createdBy, instanceId, crewRoot, crewModeRootStamp, slotRunning = false, listedRunning = false, slotLoading = false, activityOpen = false, pendingApproval = false, connected = false }: Slot) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null,
        ...(connected ? { connected: true } : {}),
        slots: slotKeys.map(key => ({ key, messages: key === 'slot-a' ? messages.length : 0, running: key === 'slot-a' && listedRunning, mode: key === 'slot-a' ? mode : '', agent: key === 'slot-a' ? agent : 'default', agent_kind: key === 'slot-a' ? agentKind : '', origin: key === 'slot-a' ? origin : 'user', memory_mode: key === 'slot-a' ? memoryMode : 'persistent', ...(key === 'slot-a' && createdBy ? { created_by: createdBy } : {}), ...(key === 'slot-a' && instanceId ? { instance_id: instanceId } : {}), ...(key === 'slot-a' && crewRoot ? { crew_root: crewRoot, title: 'Worker B' } : {}), ...(key === 'slot-a' && crewModeRootStamp !== undefined ? { crew_mode_root: crewModeRootStamp } : {}), ...(key === 'root-1' ? { title: 'Sample goal', crew_mode_root: true } : {}), pending_approval: key === 'slot-a' && pendingApproval, waiting_for_input: false, last_activity_ts: undefined })),
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot: 'slot-a', messages,
        slotRunning, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: null,
        unresumableResume: null, lastResumeRequestId: null,
        subagents: {}, toolLog: [], activityOpen, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading,
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

async function renderWith(slot: Slot) {
  detail.messages = slot.messages
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = makeStore(slot)
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter><ChatPage /></MemoryRouter>
            <AppConfirmHost />
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  return store
}

describe('Conductor mode on ChatPage', () => {
  // `useAgents` is mocked here, so seed what its catalog read records in the
  // app: a gateway that runs Crew Mode on the shipped conductor. A test that
  // names another conductor set re-seeds it.
  beforeEach(() => setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor']))
  afterEach(() => { crewWorkers.mockReset(); crewWorkers.mockImplementation(() => Promise.reject(new Error('no worker list'))); agentsState.defaultAgent = 'default'; agentsState.choices = undefined; detail.running = false; detail.hold = false; localStorage.clear(); __resetPanelTabs(); setCrewModeCatalog(undefined, undefined) })

  it('sits right of the memory chip on the welcome state', async () => {
    await renderWith({ messages: [] })
    const row = screen.getByTestId('composer-memory-chip')
    const memory = within(row).getByTestId('memory-mode-chip')
    const crew = within(row).getByTestId('crew-mode-chip')
    expect(crew).toHaveAttribute('aria-pressed', 'false')
    expect(memory.compareDocumentPosition(crew) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.queryByTestId('crew-mode-welcome')).toBeNull()
  })

  it('turns on through the ordinary agent switch to the conductor', async () => {
    const store = await renderWith({ messages: [] })
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    await waitFor(() => expect(store.getState().dashboard.slots[0].agent).toBe('kirocrew-conductor'))
    expect(await screen.findByTestId('crew-mode-welcome')).toBeInTheDocument()
    // The chip stays where it was, pressed: the same chip turns it off again.
    expect(screen.getByTestId('crew-mode-chip')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('memory-mode-chip')).toBeInTheDocument()
  })

  it('switches to the conductor the gateway names, so swapping one config key swaps it', async () => {
    chatSlotAgent.mockClear()
    setCrewModeCatalog('better-conductor', ['kirocrew-conductor'])
    await renderWith({ messages: [] })
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'better-conductor', 'template'))
  })

  it('shows one conductor mode bolt, not a picker, on a conductor chat', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-conductor', agentKind: 'template' })
    expect(screen.getByTestId('crew-mode-composer-chip').textContent).toBe('')
    const mark = screen.getByTestId('crew-mode-composer-chip')
    expect(mark.tagName).toBe('BUTTON')
    // A read-only icon: focusable so its name tip reaches keyboard and touch users.
    expect(mark).toHaveAttribute('aria-label', 'This chat runs in conductor mode')
    expect(mark).not.toHaveAttribute('aria-pressed')
    expect(mark).not.toHaveAttribute('title')
    expect(mark.className).toContain('cursor-default')
    expect(mark.className).not.toMatch(/\bborder\b|rounded|hover:/)
  })

  it('closes the open attach menu when the composer bolt is pressed, as a press anywhere outside it does', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-conductor', agentKind: 'template' })
    const plus = screen.getByRole('button', { name: 'Add files & options' })
    fireEvent.click(plus)
    expect(plus).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('button', { name: 'Upload file' })).toBeInTheDocument()
    // The menu's closer is a bubble-phase document mousedown listener, so a
    // bolt that stopped mousedown at itself would leave the menu open.
    pressMouse(screen.getByTestId('crew-mode-composer-chip'))
    expect(plus).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('button', { name: 'Upload file' })).toBeNull()
  })

  it('shows one bolt on every conductor, the pipeline conductor included', async () => {
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor', 'kirocrew-pipeline-conductor'])
    await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-pipeline-conductor', agentKind: 'template' })
    expect(screen.getByTestId('crew-mode-composer-chip').textContent).toBe('')
  })

  it('keeps the crew badge clear of the stationary sessions toggle', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'do part 2' }], agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a', 'root-1'] })
    expect(screen.getByRole('button', { name: 'Show sessions sidebar' })).toBeInTheDocument()
    expect(screen.getByTestId('crew-worker-header')).toHaveClass('pl-[60px]')
    // The breadcrumb is plain text: no ghost badge, no accent text.
    expect(within(screen.getByTestId('crew-worker-header')).queryByTestId('crew-ghost-badge')).toBeNull()
    expect(screen.getByTestId('crew-worker-header').querySelector('.crew-grad-text')).toBeNull()
  })

  it('opens a worker like a session: the root crumb is the way back, no separate Back button', async () => {
    const store = await renderWith({ messages: [{ role: 'user', content: 'do part 2' }], agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a', 'root-1'] })
    const crumb = screen.getByTestId('crew-worker-breadcrumb')
    expect(crumb).toHaveTextContent('Sample goal')
    expect(crumb).toHaveTextContent('Worker B')
    expect(screen.getByTestId('crew-steer-composer')).toBeInTheDocument()
    // The root crumb is the header's only navigation control; there is no Back button beside it.
    // The session menu trigger after the worker's name is the one other button.
    expect(within(crumb).getAllByRole('button').filter(b => b.getAttribute('aria-haspopup') !== 'menu')).toEqual([within(crumb).getByRole('button', { name: 'Back to Sample goal' })])
    expect(within(crumb).getByRole('button', { name: 'Session options' })).toBeInTheDocument()
    expect(screen.queryByTestId('crew-back-to-conductor')).toBeNull()
    expect(screen.queryByText(/Back to conductor/)).toBeNull()
    await act(async () => { fireEvent.click(within(crumb).getByRole('button', { name: 'Back to Sample goal' })) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('root-1'))
  })

  it("a worker's composer is the conductor's normal composer: no frame, header, hint or agent picker", async () => {
    await renderWith({ messages: [{ role: 'user', content: 'do part 2' }], agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a', 'root-1'] })
    const wrap = screen.getByTestId('crew-steer-composer')
    expect(wrap.className).toBe('')
    expect(document.querySelector('.crew-steer-ring')).toBeNull()
    expect(screen.queryByText(/^Steer · /)).toBeNull()
    expect(screen.queryByText(/Starts a new turn in|Cuts into its current reply/)).toBeNull()
    // No "Steer ·" frame line (this fixture's interrupted turn shows the normal
    // composer's Resume line; an idle worker's box names the worker instead).
    const ph = within(wrap).getByRole('textbox').getAttribute('placeholder') ?? ''
    expect(ph).not.toMatch(/^Steer/)
    expect(ph).toMatch(/^Message |press Resume/)
    // The footer: one bolt, never a switch, no visible text, and no agent picker.
    // Its name and tip say it is a Worker of a conductor mode crew.
    const mark = within(wrap).getByTestId('crew-mode-composer-chip')
    expect(mark.tagName).toBe('BUTTON')
    expect(mark.textContent).toBe('')
    expect(mark).not.toHaveAttribute('aria-pressed')
    expect(mark).toHaveAttribute('aria-label', 'Conductor mode · Worker')
    fireEvent.focus(mark)
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Conductor mode · Worker')
    expect(within(wrap).queryByRole('button', { name: /^Agent: / })).toBeNull()
    expect(within(wrap).queryByText('kirocrew-worker')).toBeNull()
  })

  it('a crew member that runs a conductor (a sub-conductor) keeps the conductor bolt and its name', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'own part 2' }], agent: 'kirocrew-conductor', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a', 'root-1'] })
    const wrap = screen.getByTestId('crew-steer-composer')
    const mark = within(wrap).getByTestId('crew-mode-composer-chip')
    expect(mark).toHaveAttribute('aria-label', 'This chat runs in conductor mode')
    expect(mark.textContent).toBe('')
    expect(within(wrap).queryByRole('button', { name: /^Agent: / })).toBeNull()
  })

  it('keeps the agent picker on a conductor chat that another session opened outside any crew (#39260)', async () => {
    // A Bot's or a plain chat's session_create onto the conductor: the gateway
    // neither locks this chat's agent nor nests the sessions it opens.
    await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-conductor', agentKind: 'template', createdBy: 'slot-parent', crewModeRootStamp: false })
    expect(screen.queryByTestId('crew-mode-composer-chip')).toBeNull()
    expect(screen.getByRole('button', { name: /^Agent: kirocrew-conductor/ })).toBeInTheDocument()
  })

  it('shows a new conductor chat that another session opened outside any crew as a plain chat, not Crew Mode', async () => {
    // session_create opens it empty, so it has no message yet: the composer must
    // not say Crew Mode (pressed chip, welcome) beside the agent picker it offers.
    await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template', createdBy: 'slot-parent', crewModeRootStamp: false })
    expect(screen.getByRole('button', { name: /^Agent: kirocrew-conductor/ })).toBeInTheDocument()
    expect(screen.queryByTestId('crew-mode-welcome')).toBeNull()
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
    expect(screen.queryByTestId('crew-mode-composer-chip')).toBeNull()
    expect(screen.getByTestId('memory-mode-chip')).toBeInTheDocument()
  })

  it('V1: a worker opened from Workers while Split View is on leaves the split and shows the worker', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    const store = await renderWith({ messages: [{ role: 'user', content: 'do part 2' }], agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a', 'root-1'] })
    await act(async () => { openCrewSession(store.dispatch, 'root-1', true) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('root-1'))
    // Split View on the conductor: the grid replaces the single chat.
    await pressSplitChord()
    // Waits for the lazy SessionGridView boundary to render the grid (docs/testing.md).
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Split right' }).length).toBeGreaterThan(0), { timeout: 5000 })
    // The Workers panel's open action.
    await act(async () => { openCrewSession(store.dispatch, 'slot-a', true) })
    await waitFor(() => expect(screen.getByTestId('crew-worker-breadcrumb')).toHaveTextContent('Worker B'))
    expect(screen.getByTestId('crew-steer-composer')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Split right' })).toBeNull()
    dashboardConfig.mockResolvedValue({})
  })

  it('in Split View, the pane holding this new chat turns it on from its own chip, and its Board waits for the split to close', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    try {
      const store = await renderWith({ messages: [] })
      await pressSplitChord()
      const row = await screen.findByTestId('chat-pane-chip-row')
      fireEvent.click(within(row).getByTestId('crew-mode-chip'))
      await waitFor(() => expect(store.getState().dashboard.slots[0].agent).toBe('kirocrew-conductor'))
      await waitFor(() => expect(within(screen.getByTestId('chat-pane-chip-row')).getByTestId('crew-mode-chip')).toHaveAttribute('aria-pressed', 'true'))
      expect(store.getState().chat.activityOpen).toBe(false)
      // Closing the empty pane leaves the split on this chat: its first entry outside it.
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(store.getState().chat.activityOpen).toBe(true))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, the pane holding this new chat switches its memory mode in place, and the main chat follows it with its draft', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    createChatSlot.mockClear()
    createChatSlot.mockResolvedValueOnce({ key: 'slot-b', messages: 0, running: false, memory_mode: 'temporary' })
    deleteChatSlot.mockClear()
    try {
      const store = await renderWith({ messages: [] })
      // The main chat's own draft, which the pane showing this chat opens with.
      fireEvent.change(within(screen.getByTestId('composer-dock')).getByRole('textbox'), { target: { value: 'plan the release' } })
      await pressSplitChord()
      const row = await screen.findByTestId('chat-pane-chip-row')
      fireEvent.click(within(row).getByTestId('memory-mode-chip'))
      fireEvent.click(screen.getByText('Temporary').closest('button')!)
      // Past the lazy import of the switch module, the create and the switch.
      await waitFor(() => expect(deleteChatSlot).toHaveBeenCalledWith('slot-a', undefined), { timeout: 5000 })
      expect(createChatSlot.mock.calls[0][4]).toBe('temporary')
      expect(store.getState().chat.activeSlot).toBe('slot-b')
      // The pane now shows the replacement, whose chip offers the way back.
      await waitFor(() => expect(within(screen.getByTestId('chat-pane-chip-row')).getByTestId('memory-mode-chip')).toHaveTextContent('Temporary — switch to persistent mode'))
      expect(screen.getByRole('button', { name: 'Close cell' })).toBeInTheDocument()
      // Back in the single chat, the draft typed there before the split is on the replacement.
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(within(screen.getByTestId('composer-dock')).getByRole('textbox')).toHaveValue('plan the release'))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a native screenshot still running when the pane switches its memory mode lands in the replacement', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    createChatSlot.mockClear()
    createChatSlot.mockResolvedValueOnce({ key: 'slot-b', messages: 0, running: false, memory_mode: 'temporary' })
    deleteChatSlot.mockClear()
    let finishShot: (result: { path: string }) => void = () => {}
    screenshot.mockImplementationOnce(() => new Promise(resolve => { finishShot = resolve }))
    try {
      const store = await renderWith({ messages: [] })
      // macOS, where the attach menu offers the native `screencapture -i`.
      await act(async () => { store.dispatch(sseStatus({ platform: 'darwin' } as never)) })
      await act(async () => { fireEvent.click(within(screen.getByTestId('composer-dock')).getByTitle('Add files & options')) })
      await act(async () => { fireEvent.click(screen.getByText('Screenshot')) })
      await waitFor(() => expect(screenshot).toHaveBeenCalled())
      await pressSplitChord()
      const row = await screen.findByTestId('chat-pane-chip-row')
      fireEvent.click(within(row).getByTestId('memory-mode-chip'))
      fireEvent.click(screen.getByText('Temporary').closest('button')!)
      await waitFor(() => expect(deleteChatSlot).toHaveBeenCalledWith('slot-a', undefined), { timeout: 5000 })
      await waitFor(() => expect(within(screen.getByTestId('chat-pane-chip-row')).getByTestId('memory-mode-chip')).toHaveTextContent('Temporary — switch to persistent mode'))
      // The capture finishes after its session was replaced and deleted.
      await act(async () => { finishShot({ path: '/shots/pane-switch.png' }) })
      expect(await screen.findByRole('group', { name: '/shots/pane-switch.png' })).toBeInTheDocument()
      expect(takeComposerArrivals('slot-a')).toEqual([])
      expect(isComposerSendHeld('slot-a')).toBe(false)
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, a pane's timed-out memory switch settling after its retry handed over leaves a running native screenshot to the retry's replacement", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    createChatSlot.mockClear()
    createChatSlot
      .mockResolvedValueOnce({ key: 'slot-b', messages: 0, running: false, memory_mode: 'temporary' })
      .mockResolvedValueOnce({ key: 'slot-c', messages: 0, running: false, memory_mode: 'temporary' })
    deleteChatSlot.mockClear()
    let finishShot: (result: { path: string }) => void = () => {}
    screenshot.mockImplementationOnce(() => new Promise(resolve => { finishShot = resolve }))
    // The first switch's timeout is captured and fired by hand once its switch is in flight.
    const TIMEOUT_SENTINEL = 987_654
    switchTimeout.mockReturnValueOnce(TIMEOUT_SENTINEL)
    const realSetTimeout = window.setTimeout
    let fireTimeout: () => void = () => {}
    const timerSpy = vi.spyOn(window, 'setTimeout').mockImplementation(((fn: () => void, ms?: number, ...rest: unknown[]) => {
      if (ms === TIMEOUT_SENTINEL) { fireTimeout = fn; return 0 }
      return realSetTimeout(fn, ms, ...rest)
    }) as typeof window.setTimeout)
    // The first switch's read of its replacement is held until the retry has handed over.
    const detailRead = vi.mocked(api.chatSlotDetail)
    const readDetail = detailRead.getMockImplementation()!
    let releaseSwitch: () => void = () => {}
    const switchHeld = new Promise<void>(resolve => { releaseSwitch = resolve })
    detailRead.mockImplementation((key, ...rest) => key === 'slot-b' ? switchHeld.then(() => readDetail(key, ...rest)) : readDetail(key, ...rest))
    let getState: { mockRestore: () => void } | undefined
    try {
      const store = await renderWith({ messages: [] })
      // The pane's switch reads the app store, as on the page: this test's store, so it sees slot-a active.
      getState = vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
      await act(async () => { store.dispatch(sseStatus({ platform: 'darwin' } as never)) })
      await act(async () => { fireEvent.click(within(screen.getByTestId('composer-dock')).getByTitle('Add files & options')) })
      await act(async () => { fireEvent.click(screen.getByText('Screenshot')) })
      await waitFor(() => expect(screenshot).toHaveBeenCalled())
      await pressSplitChord()
      const paneChip = () => within(screen.getByTestId('chat-pane-chip-row')).getByTestId('memory-mode-chip')
      fireEvent.click(within(await screen.findByTestId('chat-pane-chip-row')).getByTestId('memory-mode-chip'))
      fireEvent.click(within(screen.getByTestId('memory-mode-popover')).getByText('Temporary').closest('button')!)
      // The main chat moves to slot-b at once; the pane still shows slot-a.
      await waitFor(() => expect(store.getState().chat.activeSlot).toBe('slot-b'), { timeout: 5000 })
      await act(async () => { fireTimeout() })
      await waitFor(() => expect(screen.getByTestId('chat-pane-switch-error')).toHaveTextContent('taking too long'))
      // Unlocked, the pane switches again, and this time hands over: slot-a is closed.
      await waitFor(() => expect(paneChip()).not.toBeDisabled())
      fireEvent.click(paneChip())
      fireEvent.click(within(screen.getByTestId('memory-mode-popover')).getByText('Temporary').closest('button')!)
      await waitFor(() => expect(deleteChatSlot).toHaveBeenCalledWith('slot-a', undefined), { timeout: 5000 })
      await waitFor(() => expect(paneChip()).toHaveTextContent('Temporary — switch to persistent mode'))
      // Only now does the first switch settle.
      await act(async () => { releaseSwitch() })
      await waitFor(() => expect(store.getState().chat.slotSwitchRequestId).toBeNull())
      await act(async () => { finishShot({ path: '/shots/pane-retry.png' }) })
      expect(await screen.findByRole('group', { name: '/shots/pane-retry.png' })).toBeInTheDocument()
      expect(takeComposerArrivals('slot-a')).toEqual([])
      expect(isComposerSendHeld('slot-a')).toBe(false)
    } finally {
      timerSpy.mockRestore()
      getState?.mockRestore()
      switchTimeout.mockReset().mockReturnValue(15_000)
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("a running worker's composer keeps the normal placeholder and shows no hint", async () => {
    detail.running = true
    await renderWith({ messages: [{ role: 'user', content: 'do part 2' }], agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a', 'root-1'], listedRunning: true })
    const box = within(screen.getByTestId('crew-steer-composer')).getByRole('textbox')
    // The box names its target and what a send does (UX review round 11); no
    // frame, header or hint around it.
    await waitFor(() => expect(box.getAttribute('placeholder')).toBe('Message Worker B: it reads this before its next step'))
    expect(screen.queryByText(/Cuts into its current reply|Starts a new turn in/)).toBeNull()
  })

  it("a running worker's voice auto-submit steers even with Queue stored", async () => {
    detail.running = true
    localStorage.setItem(`${BUSY_SEND_MODE_LS_KEY}:slot-a`, 'queue')
    sendChat.mockClear()
    const store = await renderWith({
      messages: [{ role: 'user', content: 'do part 2' }],
      agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1',
      slotKeys: ['slot-a', 'root-1'], slotRunning: true, listedRunning: true, connected: true,
    })
    const getState = vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
    try {
      const box = within(screen.getByTestId('crew-steer-composer')).getByRole('textbox')
      fireEvent.change(box, { target: { value: 'dictated words' } })
      expect(voice.onEndpoint).toBeTypeOf('function')
      await act(async () => { voice.onEndpoint?.(); await Promise.resolve() })
      await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
      expect(sendChat.mock.calls[0][0]).toBe('dictated words')
      expect(sendChat.mock.calls[0][5]).toBe(true)
    } finally {
      getState.mockRestore()
    }
  })

  // ── edge review R2: Y1 / X2, Y2 / X5, Y3 ────────────────────────────────────

  const permission = (): Msg => ({ role: 'permission', content: 'Shell', meta: { approval_id: 'rid-1', tool_input: 'printf hi', request_id: 'rid-1' } })

  it("Y1: a worker's own composer offers no approval controls, only where to decide it", async () => {
    const store = await renderWith({ messages: [{ role: 'user', content: 'do part 2' }, permission()], agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a', 'root-1'], pendingApproval: true })
    await waitFor(() => expect(screen.getByTestId('crew-worker-approval-waiting')).toHaveTextContent('Waiting for approval in Sample goal'))
    expect(screen.queryByText('Allow once')).toBeNull()
    expect(screen.queryByText('Trust all tools for this session')).toBeNull()
    expect(screen.queryByRole('button', { name: /^Reject/ })).toBeNull()
    fireEvent.click(screen.getByTestId('crew-worker-open-root'))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('root-1'))
  })

  it('Y1: a plain chat with the same pending approval still offers its own controls', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }, permission()], pendingApproval: true })
    expect(await screen.findByText('Allow once')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-worker-approval-waiting')).toBeNull()
  })

  it('Y2: with its conductor closed the worker composer does not send and offers Open main chat', async () => {
    // No 'root-1' row: the conductor's tab is closed.
    await renderWith({ messages: [{ role: 'user', content: 'do part 2' }], agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a'] })
    const gate = await screen.findByTestId('crew-worker-root-closed')
    expect(gate).toHaveTextContent('Main chat is closed. Open it again to message Worker B.')
    expect(screen.getByTestId('crew-worker-reopen-root')).toHaveTextContent('Open main chat')
    // The breadcrumb carries no reopen control of its own.
    expect(screen.queryByTestId('crew-back-to-conductor')).toBeNull()
    expect(screen.queryByText(/Reopen conductor/)).toBeNull()
    const box = within(screen.getByTestId('crew-steer-composer')).getByRole('textbox')
    expect(box).toHaveAttribute('aria-disabled', 'true')
    expect(box).toHaveAttribute('readonly')
    // R5 V2: the reopen sentence is said once, not again in the header or the box.
    expect(screen.getAllByText(/Main chat is closed|Reopen it to keep steering/)).toHaveLength(1)
    expect(box.getAttribute('placeholder') ?? '').toBe('')
    // R4 H4: only the reopen line, no hint under the box.
    expect(screen.queryByText(/Starts a new turn in|Cuts into its current reply/)).toBeNull()
  })

  it('Y3: a reload under a closed conductor keeps its saved name and the real worker state', async () => {
    crewWorkers.mockResolvedValue({ root: 'root-1', root_closed: true, root_title: 'Toy Flag Review', workers: [{ key: 'slot-a', title: 'Worker B', agent: 'kirocrew-worker', status: 'idle', group: 'done', last_activity: '', ledger_item: 'it_1', created_by: 'root-1' }] })
    await renderWith({ messages: [{ role: 'user', content: 'do part 2' }], agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a'] })
    await waitFor(() => expect(screen.getByTestId('crew-breadcrumb-root')).toHaveTextContent('Toy Flag Review'))
    expect(screen.getByTestId('crew-worker-breadcrumb')).toHaveTextContent('Done')
    expect(screen.getByTestId('crew-worker-root-closed')).toHaveTextContent('Main chat is closed. Open it again to message Worker B.')
  })

  it('a plain chat has no breadcrumb and no steer composer', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    expect(screen.queryByTestId('crew-worker-breadcrumb')).toBeNull()
    expect(screen.queryByTestId('crew-steer-composer')).toBeNull()
  })

  it('keeps the agent picker on a plain chat', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    expect(screen.queryByRole('button', { name: /^Agent: default/ })).toBeInTheDocument()
  })

  it('offers no agent picker on a conductor chat', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-conductor', agentKind: 'template' })
    expect(screen.queryByRole('button', { name: /^Agent: / })).toBeNull()
  })

  it('shows the chip pressed the moment it is pressed, before the switch lands', async () => {
    let land: (v: { agent: string; workspace: string }) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise(r => { land = r }))
    const store = await renderWith({ messages: [] })
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    expect(screen.getByTestId('crew-mode-chip')).toHaveAttribute('aria-pressed', 'true')
    // The memory-mode chip stays, unchanged, directly left of it.
    const memory = screen.getByTestId('memory-mode-chip')
    expect(memory.compareDocumentPosition(screen.getByTestId('crew-mode-chip')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The switch reaches the API a tick later (a lazily loaded helper); land it then.
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    await act(async () => { land({ agent: 'kirocrew-conductor', workspace: 'default' }) })
    await waitFor(() => expect(store.getState().dashboard.slots[0].agent).toBe('kirocrew-conductor'))
    expect(screen.getByTestId('crew-mode-chip')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('memory-mode-chip')).toBeInTheDocument()
  })

  it('holds the composer, draft kept, for the one round-trip of turning on', async () => {
    let land: (v: { agent: string; workspace: string }) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise(r => { land = r }))
    const store = await renderWith({ messages: [] })
    const box = within(screen.getByTestId('composer-dock')).getByRole('textbox')
    fireEvent.change(box, { target: { value: 'plan the release' } })
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    // Locked at once, the reason as placeholder, like a memory-mode switch: a
    // send that reached the server first would run on the agent the chat is
    // leaving and the switch would be refused. The draft stays in the box.
    expect(box).toHaveAttribute('aria-disabled', 'true')
    expect(box).toHaveAttribute('placeholder', 'Turning conductor mode on…')
    expect(box).toHaveValue('plan the release')
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    await act(async () => { land({ agent: 'kirocrew-conductor', workspace: 'default' }) })
    await waitFor(() => expect(store.getState().dashboard.slots[0].agent).toBe('kirocrew-conductor'))
    await waitFor(() => expect(box).not.toHaveAttribute('aria-disabled', 'true'))
    expect(box.getAttribute('placeholder')).not.toBe('Turning conductor mode on…')
    expect(box).toHaveValue('plan the release')
  })

  it('a voice endpoint during the switch sends nothing and keeps the dictated text', async () => {
    let land: (v: { agent: string; workspace: string }) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise(r => { land = r }))
    sendChat.mockClear()
    // Online, so a send that slipped past the hold would really post the text.
    await renderWith({ messages: [], connected: true })
    const box = within(screen.getByTestId('composer-dock')).getByRole('textbox')
    fireEvent.change(box, { target: { value: 'plan the release' } })
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    expect(box).toHaveAttribute('aria-disabled', 'true')
    expect(voice.onEndpoint).toBeTypeOf('function')
    await act(async () => { voice.onEndpoint?.() })
    // Let the switch land: by then a send the endpoint had started would have
    // posted, so a still-empty send log means none was started.
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    await act(async () => { land({ agent: 'kirocrew-conductor', workspace: 'default' }) })
    await waitFor(() => expect(box).not.toHaveAttribute('aria-disabled', 'true'))
    expect(sendChat).not.toHaveBeenCalled()
    expect(box).toHaveValue('plan the release')
  })

  it('holds the composer the same way while turning off, and frees it when the switch is refused', async () => {
    chatSlotAgent.mockClear()
    let refuse: (e: Error) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise((_r, j) => { refuse = j }))
    await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template' })
    const box = within(screen.getByTestId('composer-dock')).getByRole('textbox')
    fireEvent.click(screen.getByRole('button', { name: 'Conductor mode', pressed: true }))
    expect(box).toHaveAttribute('aria-disabled', 'true')
    expect(box).toHaveAttribute('placeholder', 'Turning conductor mode off…')
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'default', 'template'))
    await act(async () => { refuse(new Error('refused')) })
    // The chat never left Crew Mode; the box is back, not held for good.
    await waitFor(() => expect(box).not.toHaveAttribute('aria-disabled', 'true'))
    expect(box.getAttribute('placeholder')).not.toBe('Turning conductor mode off…')
  })

  it('keeps one welcome mounted from the press on, before and after the switch lands', async () => {
    let land: (v: { agent: string; workspace: string }) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise(r => { land = r }))
    const store = await renderWith({ messages: [] })
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    // At once, while the switch is still in flight and the slot record still names
    // the default agent: the Crew Mode page, not the plain welcome.
    const welcome = await screen.findByTestId('crew-mode-welcome')
    expect(store.getState().dashboard.slots[0].agent).toBe('default')
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    await act(async () => { land({ agent: 'kirocrew-conductor', workspace: 'default' }) })
    await waitFor(() => expect(store.getState().dashboard.slots[0].agent).toBe('kirocrew-conductor'))
    // Same element all the way through: one mount, so one entrance.
    expect(screen.getByTestId('crew-mode-welcome')).toBe(welcome)
  })

  it('gives the welcome up once the first message lands', async () => {
    const store = await renderWith({ messages: [] })
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    await screen.findByTestId('crew-mode-welcome')
    await act(async () => {
      store.dispatch(appendMessage({ role: 'user', content: 'plan it', ts: 1 } as unknown as Parameters<typeof appendMessage>[0]))
    })
    await waitFor(() => expect(screen.queryByTestId('crew-mode-welcome')).toBeNull())
  })

  it('brings the chips back when the switch is refused, as the chat never turned on', async () => {
    chatSlotAgent.mockImplementationOnce(async () => { throw new Error('refused') })
    await renderWith({ messages: [] })
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    await waitFor(() => expect(screen.getByTestId('crew-mode-chip')).toBeInTheDocument())
    expect(screen.getByTestId('memory-mode-chip')).toBeInTheDocument()
  })

  it('turns off from the mark before the first message, back to the agent it had', async () => {
    chatSlotAgent.mockClear()
    const store = await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template' })
    const chip = screen.getByRole('button', { name: 'Conductor mode', pressed: true })
    expect(chip).toHaveAttribute('data-testid', 'crew-mode-chip')
    expect(chip).toHaveAttribute('title', 'Conductor mode is on. Click to turn it off before your first message.')
    fireEvent.click(chip)
    // The chip reads off at once and the switch is the ordinary one.
    expect(screen.getByTestId('crew-mode-chip')).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByTestId('memory-mode-chip')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-mode-composer-chip')).toBeNull()
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'default', 'template'))
    await waitFor(() => expect(store.getState().dashboard.slots[0].agent).toBe('default'))
    expect(screen.queryByTestId('crew-mode-welcome')).toBeNull()
  })

  it('offers no chip and no way off once a message is sent', async () => {
    chatSlotAgent.mockClear()
    await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-conductor', agentKind: 'template' })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
    expect(screen.queryByTestId('memory-mode-chip')).toBeNull()
    expect(screen.queryByTestId('crew-mode-note')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Conductor mode' })).toBeNull()
    expect(chatSlotAgent).not.toHaveBeenCalled()
  })

  it('offers no way off while the transcript is still loading, since a sent message may be in it', async () => {
    // A reload of a conductor chat: its rows are not read yet, so whether the first
    // message was sent is unknown. The mark is read-only until they land, as the
    // server would refuse the switch (`crew_mode_locked`) on a chat that has one.
    chatSlotAgent.mockClear()
    detail.hold = true
    await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template', slotLoading: true })
    const mark = screen.getByTestId('crew-mode-composer-chip')
    expect(mark).toHaveAttribute('aria-label', 'This chat runs in conductor mode')
    expect(screen.queryByRole('button', { name: 'Conductor mode', pressed: true })).toBeNull()
    expect(chatSlotAgent).not.toHaveBeenCalled()
  })

  it('has no note while the mode is off and no reply runs', async () => {
    await renderWith({ messages: [] })
    expect(screen.queryByTestId('crew-mode-note')).toBeNull()
    expect(screen.getByTestId('crew-mode-chip')).not.toHaveAttribute('aria-describedby')
  })

  it('is busy, still focusable, with a visible hint while the server reports a reply running', async () => {
    // A new chat's composer is idle (the welcome state needs it), but the listed
    // slot can still report a reply running on the server.
    const store = await renderWith({ messages: [], listedRunning: true })
    expect(store.getState().dashboard.slots[0].running).toBe(true)
    const chip = screen.getByTestId('crew-mode-chip')
    expect(chip).toHaveAttribute('aria-disabled', 'true')
    expect(chip).not.toBeDisabled()
    const note = screen.getByTestId('crew-mode-note')
    expect(note).toHaveTextContent('Available after the reply.')
    expect(chip).toHaveAttribute('aria-describedby', note.id)
    chatSlotAgent.mockClear()
    fireEvent.click(chip)
    expect(chatSlotAgent).not.toHaveBeenCalled()
    expect(screen.getByTestId('crew-mode-chip')).toBeInTheDocument()
  })

  it('is not offered when the agent catalog carries no conductor mode fields (a gateway without it)', async () => {
    setCrewModeCatalog(undefined, undefined)
    await renderWith({ messages: [] })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
  })

  it('is not offered on a remote-instance chat', async () => {
    await renderWith({ messages: [], instanceId: 'peer-1' })
    expect(screen.getByTestId('composer-memory-chip')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
  })

  it('is held back while the chat is still loading', async () => {
    // The detail read stays pending, so the page keeps its loading state: the chip
    // is not drawn alone, to slide across the memory chip arriving beside it.
    detail.hold = true
    await renderWith({ messages: [], slotLoading: true })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
  })

  it('opens the side panel on the Board, and no Dashboard tab, when turned on in a root chat', async () => {
    const store = await renderWith({ messages: [] })
    expect(store.getState().chat.activityOpen).toBe(false)
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    await waitFor(() => expect(store.getState().chat.activityOpen).toBe(true))
    expect(await screen.findByTestId('conductor-mode-crew-panel', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(panelStripOf('slot-a').ids).not.toContain('command-center')
    expect(screen.queryByTestId('command-center-panel')).toBeNull()
  })

  it('turns on in a dispatched chat without opening a board it does not have', async () => {
    chatSlotAgent.mockClear()
    const store = await renderWith({ messages: [], createdBy: 'slot-parent' })
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    expect(await screen.findByTestId('crew-mode-welcome')).toBeInTheDocument()
    expect(store.getState().chat.activityOpen).toBe(false)
    expect(screen.queryByTestId('crew-mode-open-board')).toBeNull()
  })

  it('opens the task board from the welcome page button', async () => {
    const store = await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template' })
    expect(screen.queryByTestId('crew-mode-sample-question')).toBeNull()
    fireEvent.click(screen.getByTestId('crew-mode-open-board'))
    await waitFor(() => expect(store.getState().chat.activityOpen).toBe(true))
  })

  it('is absent mid-chat while the mode is off', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
    expect(screen.queryByTestId('crew-mode-note')).toBeNull()
  })

  it('offers the mid-chat switch in an ongoing plain chat, directly right of the permission button', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    const sw = screen.getByTestId('crew-mode-switch')
    expect(sw).toHaveAttribute('aria-pressed', 'false')
    // The bolt alone: the name is on the button, not in it.
    expect(sw).toHaveAccessibleName('Conductor mode')
    expect(sw.textContent).toBe('')
    const perm = screen.getByRole('button', { name: /^Approval mode:/ })
    expect(perm.nextElementSibling ?? perm.parentElement?.nextElementSibling).toBe(sw)
  })

  it('turns an ongoing plain chat into a conductor mode chat, and the switch goes', async () => {
    chatSlotAgent.mockClear()
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    fireEvent.click(screen.getByTestId('crew-mode-switch'))
    // There is no way back, so it asks first; nothing is sent until confirmed.
    const dialog = await screen.findByRole('dialog', { name: 'Turn on conductor mode for this chat?' })
    expect(dialog).toHaveTextContent("Conductor mode can't be turned off for this chat.")
    expect(chatSlotAgent).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn on conductor mode' }))
    // Gone once confirmed, before the switch lands.
    await waitFor(() => expect(screen.queryByTestId('crew-mode-switch')).toBeNull())
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    await waitFor(() => expect(store.getState().dashboard.slots[0].agent).toBe('kirocrew-conductor'))
    await waitFor(() => expect(store.getState().chat.activityOpen).toBe(true))
    expect(screen.queryByTestId('crew-mode-switch')).toBeNull()
    expect(screen.getByTestId('crew-mode-composer-chip').textContent).toBe('')
    // The Board shows the conductor mode panel before the gateway's root stamp reaches the row.
    expect(await screen.findByTestId('conductor-mode-crew-panel', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.queryByTestId('crew-workers-none')).toBeNull()
  })

  it('keeps the bolt and no picker once a mid-chat switch lands on a row the gateway stamped not-a-root', async () => {
    chatSlotAgent.mockClear()
    // Every listed row carries the stamp; a plain chat's is `false`.
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }], crewModeRootStamp: false })
    fireEvent.click(screen.getByTestId('crew-mode-switch'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Turn on conductor mode' }))
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    await waitFor(() => expect(store.getState().dashboard.slots[0].agent).toBe('kirocrew-conductor'))
    // No new slot frame: the switch's own answer must not leave the stale `false` behind.
    expect(store.getState().dashboard.slots[0].crew_mode_root).toBeUndefined()
    expect(screen.getByTestId('crew-mode-composer-chip')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Agent: / })).toBeNull()
  })

  it('keeps the root stamp a slot frame already wrote before the switch answer lands', async () => {
    chatSlotAgent.mockClear()
    let land: (v: { agent: string; workspace: string }) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise(r => { land = r }))
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }], crewModeRootStamp: false })
    fireEvent.click(screen.getByTestId('crew-mode-switch'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Turn on conductor mode' }))
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    // The gateway pushes the slot frame before it answers the request.
    act(() => { store.dispatch(updateSlot({ key: 'slot-a', agent: 'kirocrew-conductor', agent_kind: 'template', crew_mode_root: true })) })
    await act(async () => { land({ agent: 'kirocrew-conductor', workspace: 'default' }) })
    expect(store.getState().dashboard.slots[0].crew_mode_root).toBe(true)
  })

  it("shows the agent's conductor mode card mid-chat, and its button turns the chat on like the chip", async () => {
    chatSlotAgent.mockClear()
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    act(() => { store.dispatch(setCrewModeSuggestion({ slot: 'slot-a', ts: 1 })) })
    const card = screen.getByTestId('crew-mode-suggestion')
    expect(card).toHaveTextContent('Once turned on, conductor mode stays on for this chat.')
    fireEvent.click(within(card).getByTestId('crew-mode-suggestion-switch'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Turn on conductor mode' }))
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'kirocrew-conductor', 'template'))
    await waitFor(() => expect(screen.queryByTestId('crew-mode-suggestion')).toBeNull())
  })

  it('hides the conductor mode card where the chip is not offered', async () => {
    const store = await renderWith({ messages: [] })
    act(() => { store.dispatch(setCrewModeSuggestion({ slot: 'slot-a' })) })
    expect(screen.queryByTestId('crew-mode-suggestion')).toBeNull()
  })

  it('hides the conductor mode card in a chat with a non-persistent memory mode', async () => {
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }], memoryMode: 'temporary' })
    act(() => { store.dispatch(setCrewModeSuggestion({ slot: 'slot-a' })) })
    expect(screen.queryByTestId('crew-mode-suggestion')).toBeNull()
  })

  it('frees the conductor mode card button once the reply ends', async () => {
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }], listedRunning: true })
    act(() => { store.dispatch(setCrewModeSuggestion({ slot: 'slot-a' })) })
    const button = () => within(screen.getByTestId('crew-mode-suggestion')).getByTestId('crew-mode-suggestion-switch')
    expect(button()).toHaveAttribute('aria-disabled', 'true')
    act(() => { store.dispatch(updateSlot({ key: 'slot-a', running: false })) })
    await waitFor(() => expect(button()).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(button())
    expect(await screen.findByRole('dialog', { name: 'Turn on conductor mode for this chat?' })).toBeInTheDocument()
  })

  it('shows no conductor mode card stored for another chat', async () => {
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }], slotKeys: ['slot-a', 'slot-b'] })
    act(() => { store.dispatch(setCrewModeSuggestion({ slot: 'slot-b' })) })
    expect(screen.queryByTestId('crew-mode-suggestion')).toBeNull()
  })

  it('shows the conductor mode card once the person opens the chat it was sent for', async () => {
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }], slotKeys: ['slot-a', 'slot-b'] })
    act(() => { store.dispatch(setActiveSlot('slot-b')) })
    act(() => { store.dispatch(setCrewModeSuggestion({ slot: 'slot-a' })) })
    expect(screen.queryByTestId('crew-mode-suggestion')).toBeNull()
    act(() => { store.dispatch(setActiveSlot('slot-a')) })
    expect(await screen.findByTestId('crew-mode-suggestion')).toBeInTheDocument()
  })

  it('drops the conductor mode card when another window switches the chat', async () => {
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    act(() => { store.dispatch(setCrewModeSuggestion({ slot: 'slot-a' })) })
    expect(screen.getByTestId('crew-mode-suggestion')).toBeInTheDocument()
    act(() => { store.dispatch(updateSlot({ key: 'slot-a', agent: 'kirocrew-conductor', agent_kind: 'template', crew_mode_root: true })) })
    await waitFor(() => expect(screen.queryByTestId('crew-mode-suggestion')).toBeNull())
  })

  it('keeps the conductor mode card button unavailable while a reply runs', async () => {
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }], listedRunning: true })
    act(() => { store.dispatch(setCrewModeSuggestion({ slot: 'slot-a' })) })
    const button = within(screen.getByTestId('crew-mode-suggestion')).getByTestId('crew-mode-suggestion-switch')
    expect(button).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(button)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('dismisses the conductor mode card without switching the chat', async () => {
    chatSlotAgent.mockClear()
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    act(() => { store.dispatch(setCrewModeSuggestion({ slot: 'slot-a' })) })
    fireEvent.click(screen.getByTestId('crew-mode-suggestion-dismiss'))
    expect(screen.queryByTestId('crew-mode-suggestion')).toBeNull()
    expect(screen.getByTestId('crew-mode-switch')).toBeInTheDocument()
    expect(chatSlotAgent).not.toHaveBeenCalled()
  })

  it('leaves the chat unchanged when the mid-chat confirm is cancelled', async () => {
    chatSlotAgent.mockClear()
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    fireEvent.click(screen.getByTestId('crew-mode-switch'))
    const dialog = await screen.findByRole('dialog', { name: 'Turn on conductor mode for this chat?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(chatSlotAgent).not.toHaveBeenCalled()
    expect(screen.getByTestId('crew-mode-switch')).toBeInTheDocument()
    expect(store.getState().dashboard.slots[0].agent).toBe('default')
  })

  it('leaves the chat a plain chat and puts the panel back when the mid-chat switch is refused', async () => {
    chatSlotAgent.mockImplementationOnce(async () => { throw new Error('refused') })
    const store = await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    fireEvent.click(screen.getByTestId('crew-mode-switch'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Turn on conductor mode' }))
    await waitFor(() => expect(screen.getByTestId('crew-mode-switch')).toBeInTheDocument())
    expect(store.getState().dashboard.slots[0].agent).toBe('default')
    expect(store.getState().chat.activityOpen).toBe(false)
  })

  it('offers no mid-chat switch on a new chat, which keeps its own chip', async () => {
    await renderWith({ messages: [] })
    expect(screen.queryByTestId('crew-mode-switch')).toBeNull()
    expect(screen.getByTestId('crew-mode-chip')).toBeInTheDocument()
  })

  it('offers no mid-chat switch in a conductor mode chat', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-conductor', agentKind: 'template', crewModeRootStamp: true })
    expect(screen.queryByTestId('crew-mode-switch')).toBeNull()
  })

  it('offers no mid-chat switch in a crew member chat', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'do part 2' }], createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a', 'root-1'] })
    expect(screen.queryByTestId('crew-mode-switch')).toBeNull()
  })

  it('is offered on the default template', async () => {
    await renderWith({ messages: [], agent: 'default', agentKind: 'template' })
    expect(screen.getByTestId('crew-mode-chip')).toBeInTheDocument()
  })

  it('is not offered in a crewmate chat, even one named like the default', async () => {
    // A plain session is the default template, never a crewmate: a crewmate's
    // chat keeps that crewmate.
    await renderWith({ messages: [], agent: 'default', agentKind: 'member' })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
  })

  it('is not offered on another agent or on a mode session', async () => {
    await renderWith({ messages: [], agent: 'custom-x' })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
  })

  it('is not offered on a crew member that happens to be named kirocrew-conductor', async () => {
    await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'member' })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
  })

  it('keeps the memory-mode chip, unchanged, directly left of the pressed conductor mode chip', async () => {
    await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template' })
    const row = screen.getByTestId('composer-memory-chip')
    const memory = within(row).getByTestId('memory-mode-chip')
    const chip = within(row).getByTestId('crew-mode-chip')
    expect(memory).toHaveTextContent('Choose memory mode')
    expect(memory).not.toBeDisabled()
    expect(chip).toHaveAttribute('aria-pressed', 'true')
    expect(memory.nextElementSibling).toBe(chip)
  })

  it('keeps a plain chat on its agent when it switches to Incognito', async () => {
    createChatSlot.mockClear()
    createChatSlot.mockResolvedValueOnce({ key: 'slot-b', messages: 0, running: false, memory_mode: 'incognito' })
    await renderWith({ messages: [], agent: 'default', agentKind: 'template' })
    fireEvent.click(screen.getByText('Choose memory mode').closest('button')!)
    fireEvent.click(screen.getByText('Incognito').closest('button')!)
    // The pick crosses ChatPage's lazy `import('./chat/memoryModeSwitch')`.
    await waitFor(() => expect(createChatSlot).toHaveBeenCalled(), { timeout: 5000 })
    expect(createChatSlot.mock.calls[0][1]).toBe('default')
    expect(createChatSlot.mock.calls[0][8]).toBe('template')
  })

  it('is not offered on an Incognito or Temporary chat', async () => {
    await renderWith({ messages: [], memoryMode: 'incognito' })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
  })

  it('is not offered on an app-owned chat', async () => {
    await renderWith({ messages: [], origin: 'app' })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
  })

  it('is not offered when the conductor itself is the default agent', async () => {
    // Off would switch to the default agent, which is the conductor again.
    agentsState.defaultAgent = 'kirocrew-conductor'
    await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template' })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
    // The chat is still in Crew Mode: its welcome with the task board, and no
    // memory-mode switch. The agent picker, after the mark, is the way off.
    expect(screen.getByTestId('crew-mode-welcome')).toBeInTheDocument()
    expect(screen.getByTestId('crew-mode-open-board')).toBeInTheDocument()
    expect(screen.queryByTestId('memory-mode-chip')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Conductor mode', pressed: true })).toBeNull()
    const mark = screen.getByTestId('crew-mode-composer-chip')
    const picker = screen.getByRole('button', { name: /^Agent: kirocrew-conductor/ })
    expect(mark.textContent).toBe('')
    expect(mark.compareDocumentPosition(picker) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  describe('with the conductor itself as the default agent', () => {
    const rows = [
      { name: 'kirocrew-conductor', selection_kind: 'template' },
      { name: 'other-template', selection_kind: 'template' },
      { name: 'helper-bot', selection_kind: 'member' },
    ]
    beforeEach(() => { agentsState.defaultAgent = 'kirocrew-conductor'; agentsState.choices = rows; chatSlotAgent.mockClear() })
    const pickerRows = async () => {
      fireEvent.click(screen.getByRole('button', { name: /^Agent: kirocrew-conductor/ }))
      const list = await screen.findByRole('listbox', { name: 'Agent list' })
      return within(list).getAllByRole('option').map(o => o.textContent ?? '')
    }

    it('keeps the agent picker on a new root, onto the other templates only, and picks in the template namespace', async () => {
      const store = await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template', crewModeRootStamp: true })
      const mark = screen.getByTestId('crew-mode-composer-chip')
      expect(mark.compareDocumentPosition(screen.getByRole('button', { name: /^Agent: kirocrew-conductor/ })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      const options = await pickerRows()
      expect(options.some(t => t.includes('other-template'))).toBe(true)
      expect(options.some(t => t.includes('helper-bot') || t.includes('kirocrew-conductor'))).toBe(false)
      fireEvent.click(screen.getByRole('option', { name: /other-template/ }))
      await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'other-template', 'template'))
      await waitFor(() => expect(store.getState().dashboard.slots[0].agent).toBe('other-template'))
    })

    it('picks the one template drawn when Enter is pressed in a filter a Bot also matches', async () => {
      await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template', crewModeRootStamp: true })
      fireEvent.click(screen.getByRole('button', { name: /^Agent: kirocrew-conductor/ }))
      const input = await screen.findByRole('textbox', { name: 'Filter agents' })
      fireEvent.change(input, { target: { value: 'er' } })
      const list = await screen.findByRole('listbox', { name: 'Agent list' })
      expect(within(list).getAllByRole('option').map(o => o.textContent ?? '')).toEqual([expect.stringContaining('other-template')])
      fireEvent.keyDown(input, { key: 'Enter' })
      await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'other-template', 'template'))
    })

    it('offers no agent picker once the chat has a message, as the gateway locks it', async () => {
      await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-conductor', agentKind: 'template', crewModeRootStamp: true })
      expect(screen.queryByRole('button', { name: /^Agent: / })).toBeNull()
      expect(screen.getByTestId('crew-mode-composer-chip')).toBeInTheDocument()
    })

    it('offers no agent picker while the transcript is still loading, since a sent message may be in it', async () => {
      detail.hold = true
      await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template', crewModeRootStamp: true, slotLoading: true })
      expect(screen.queryByRole('button', { name: /^Agent: / })).toBeNull()
    })
  })

  it('hides the agent picker and offers the chip on a new conductor mode chat when the default agent is no conductor', async () => {
    await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template', crewModeRootStamp: true })
    expect(screen.queryByRole('button', { name: /^Agent: / })).toBeNull()
    expect(screen.getByRole('button', { name: 'Conductor mode', pressed: true })).toHaveAttribute('data-testid', 'crew-mode-chip')
  })

  it('is not offered on a legacy orchestrator-mode session', async () => {
    await renderWith({ messages: [], mode: 'orchestrator' })
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
  })
})

describe('ChatPage in a build without conductor mode (LTS)', () => {
  // The gateway still runs conductor mode; the dashboard offers none.
  beforeEach(() => {
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor'])
    turnOffCrewModeAsLts()
  })
  afterEach(() => { localStorage.clear(); setCrewModeCatalog(undefined, undefined) })

  it('offers no mid-chat conductor mode switch in an ongoing chat', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }] })
    expect(screen.queryByTestId('crew-mode-switch')).toBeNull()
  })

  it('offers no conductor mode chip and no conductor mode welcome on a new chat', async () => {
    await renderWith({ messages: [] })
    expect(screen.getByTestId('memory-mode-chip')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-mode-chip')).toBeNull()
    expect(screen.queryByTestId('crew-mode-welcome')).toBeNull()
  })

  it('shows a conductor mode root with no conductor mode mark and no agent switch, since the gateway keeps it on its conductor', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-conductor', agentKind: 'template', crewModeRootStamp: true })
    expect(screen.queryByTestId('crew-mode-composer-chip')).toBeNull()
    // The gateway refuses every switch of a root (`crew_mode_locked`), so none is offered.
    expect(screen.queryByRole('button', { name: /^Agent: / })).toBeNull()
  })

  it('keeps the agent picker on a conductor chat with a message that is no conductor mode root (Incognito)', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'hello' }], agent: 'kirocrew-conductor', agentKind: 'template', memoryMode: 'incognito' })
    expect(screen.queryByRole('button', { name: /^Agent: kirocrew-conductor/ })).toBeInTheDocument()
  })

  it('still offers the agent picker on a conductor chat with no message yet', async () => {
    await renderWith({ messages: [], agent: 'kirocrew-conductor', agentKind: 'template' })
    expect(screen.queryByTestId('crew-mode-composer-chip')).toBeNull()
    expect(screen.queryByRole('button', { name: /^Agent: kirocrew-conductor/ })).toBeInTheDocument()
  })

  it('opens a crew member as an ordinary chat: no breadcrumb, no steer composer', async () => {
    await renderWith({ messages: [{ role: 'user', content: 'do part 2' }], agent: 'kirocrew-worker', agentKind: 'template', createdBy: 'root-1', crewRoot: 'root-1', slotKeys: ['slot-a', 'root-1'] })
    expect(screen.queryByTestId('crew-worker-header')).toBeNull()
    expect(screen.queryByTestId('crew-steer-composer')).toBeNull()
  })
})
