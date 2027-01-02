/**
 * Split View drafts on ChatPage: the pane that shows a chat opens with the chat
 * page's unsent draft (text, staged files, collapsed pastes), keeps the page's
 * saved copy current while it is open, and hands the draft back when the split
 * closes. The harness is a copy of ChatPage.crewMode.test.tsx's.
 */
import { afterEach, beforeAll, beforeEach, describe, it, expect, vi } from 'vitest'
import { render, screen, act, cleanup, fireEvent, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import chatReducer, { createSlot, stageToMainComposer, switchSlot } from '../store/chatSlice'
import dashboardReducer, { sseStatus } from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { ThemeProvider } from '../hooks/useTheme'
import { store as appStore, type RootState } from '../store'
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
    // The history a recovered send is checked against; a test that needs one gives it.
    chatSlotPage: vi.fn(),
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
import { __resetPanelTabs } from '../hooks/usePanelTabs'
// The surface registry is populated by module side effect, and only `App.tsx`
// imports it in production -- so a harness that mounts ChatPage directly starts
// with an EMPTY registry and every surface lookup misses. Import it here for the
// same reason the app does.
import '../surfaces/builtins'
import { DRAFTS_KEY, loadDrafts, saveDrafts, setDraft } from '../utils/chatDrafts'
import { loadFileDrafts, saveFileDrafts, setFileDraft } from '../utils/chatFileDrafts'
import { saveFileTokenDrafts } from '../utils/chatFileTokenDrafts'
import { PASTE_DRAFTS_KEY, loadPasteDrafts } from '../utils/chatPasteDrafts'
import { loadSendRecoveries, parkSendRecovery } from '../utils/sendRecoveryStore'
import { keepInComposer } from '../utils/composerRestore'
import { PANE_DRAFTS_KEY, readPaneDraft, writePaneDraft, __resetPaneDraftsForTests } from '../utils/chatPaneDrafts'
import { PANE_DICTATION_SCOPE, isDictated, markDictated } from '../chat-core/composer/dictationProvenance'
import { isExternalPrefill, markExternalPrefill } from '../utils/externalPrefill'
import { writePrefill } from '../utils/navIntent'
import { captureMockDefaults } from './mockDefaults'
import { pressSplitChord } from './splitChordPress'

const restoreApiDefaults = captureMockDefaults(api)

// ChatPage loads the split view (SessionGridView) lazily. Its first load is a transform
// that can take seconds on a busy runner, so it is done once here; after that a split
// draws its panes a few ticks after the chord.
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

describe('Split View drafts on ChatPage', () => {
  // As in ChatPage.crewMode.test.tsx: a gateway that runs Crew Mode on the shipped conductor.
  beforeEach(() => {
    restoreApiDefaults()
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor'])
    // Each case sets the answers it needs; none reaches the next case.
    dashboardConfig.mockResolvedValue({})
    chatSlotAgent.mockReset()
    createChatSlot.mockReset()
    screenshot.mockReset()
    sendChat.mockReset()
  })
  afterEach(() => { crewWorkers.mockReset(); crewWorkers.mockImplementation(() => Promise.reject(new Error('no worker list'))); vi.mocked(api.chatSlotPage).mockReset(); agentsState.defaultAgent = 'default'; agentsState.choices = undefined; detail.running = false; detail.hold = false; localStorage.clear(); __resetPanelTabs(); setCrewModeCatalog(undefined, undefined) })

  it('in Split View, the pane holding this chat opens with its unsent draft, keeps the saved copy current, and closing the split leaves it in the page once', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    try {
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox') as HTMLTextAreaElement
      // A typed draft and a 60-line paste, which the composer collapses to a chip.
      fireEvent.change(pageBox(), { target: { value: 'teh recieve ' } })
      const lines = Array.from({ length: 60 }, (_, i) => `line ${i + 1}`).join('\n')
      await act(async () => { fireEvent.paste(pageBox(), { clipboardData: { types: ['text/plain'], items: [], files: [], getData: () => lines } }) })
      const draft = pageBox().value
      expect(draft).toMatch(/^teh recieve [\s\S]*\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 60 lines \]/)
      await pressSplitChord()
      // The left pane shows this chat with the same draft, ready to send.
      const pane = await waitFor(() => {
        const el = document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')
        if (!el) throw new Error('no pane for slot-a yet')
        return el
      // Waits for the lazy SessionGridView boundary to render the pane.
      }, { timeout: 5000 })
      const paneBox = () => within(pane).getByRole('textbox') as HTMLTextAreaElement
      await waitFor(() => expect(paneBox()).toHaveValue(draft))
      expect(within(pane).getAllByLabelText('Send')[0]).toBeEnabled()
      // The page's saved copy, the one a closed tab or a crash keeps, still holds the draft and follows the pane.
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe(draft))
      fireEvent.change(paneBox(), { target: { value: `${draft} and more` } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe(`${draft} and more`), { timeout: 3000 })
      // A palette prompt goes in front of the page's copy; the pane's next keep shows it there, and the draft once.
      const withPrompt = `@review\n\n${draft} and more!`
      act(() => { keepInComposer('slot-a', '@review', 'first') })
      fireEvent.change(paneBox(), { target: { value: `${draft} and more!` } })
      await waitFor(() => expect(paneBox()).toHaveValue(withPrompt), { timeout: 3000 })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe(withPrompt), { timeout: 3000 })
      // Closing the empty cell beside it leaves the split: the page composer has the draft, once.
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue(withPrompt))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, the pane's memory switch hands its replacement the draft it holds once, with a palette prompt the page put in front", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    createChatSlot.mockClear()
    createChatSlot.mockResolvedValueOnce({ key: 'slot-b', messages: 0, running: false, memory_mode: 'temporary' })
    deleteChatSlot.mockClear()
    try {
      await renderWith({ messages: [] })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      const paneBox = (slot: string) => within(document.querySelector<HTMLElement>(`[data-split-slot="${slot}"]`)!).getByRole('textbox')
      fireEvent.change(pageBox(), { target: { value: 'plan the release' } })
      await pressSplitChord()
      await waitFor(() => expect(paneBox('slot-a')).toHaveValue('plan the release'))
      // The pane's words reach the page's saved copy, so no keep is pending when that copy gains a prompt in front.
      fireEvent.change(paneBox('slot-a'), { target: { value: 'plan the release today' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('plan the release today'), { timeout: 3000 })
      act(() => { keepInComposer('slot-a', '@review', 'first') })
      fireEvent.click(within(screen.getByTestId('chat-pane-chip-row')).getByTestId('memory-mode-chip'))
      fireEvent.click(screen.getByText('Temporary').closest('button')!)
      await waitFor(() => expect(deleteChatSlot).toHaveBeenCalledWith('slot-a', undefined), { timeout: 5000 })
      const once = '@review\n\nplan the release today'
      await waitFor(() => expect(paneBox('slot-b')).toHaveValue(once))
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue(once))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a palette prompt the page puts in front of an empty draft stays in front of what the pane types next', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue(''))
      // The lent draft is empty, so the prompt's place cannot be read from where it sits in the page's copy.
      act(() => { keepInComposer('slot-a', '@review', 'first') })
      fireEvent.change(paneBox(), { target: { value: 'fix it' } })
      await waitFor(() => expect(paneBox()).toHaveValue('@review\n\nfix it'), { timeout: 3000 })
      expect(loadDrafts()['slot-a']).toBe('@review\n\nfix it')
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a picked file whose chip the pane removed stays removed while the pane keeps typing', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    // A file picked through the page's @ picker: its mention, its chip, and the alias between them.
    const file = '/repo/src/main.ts'
    const text = 'look at @/repo/src/main.ts'
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', text); saveDrafts(drafts)
    const files = loadFileDrafts(); setFileDraft(files, 'slot-a', [file]); saveFileDrafts(files)
    saveFileTokenDrafts({ 'slot-a': { [file]: ['@/repo/src/main.ts'] } })
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      const pane = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!)
      await waitFor(() => expect(pane().getByRole('textbox')).toHaveValue(text))
      // A borrowed chip's remove leaves its mention in the text.
      fireEvent.click(pane().getByLabelText('Remove'))
      await waitFor(() => expect(loadFileDrafts()['slot-a'] ?? []).toEqual([]), { timeout: 3000 })
      // The page's chip reconciliation runs on the first of these keeps; the second would carry a revived chip back.
      fireEvent.change(pane().getByRole('textbox'), { target: { value: `${text} please` } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe(`${text} please`), { timeout: 3000 })
      fireEvent.change(pane().getByRole('textbox'), { target: { value: `${text} please now` } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe(`${text} please now`), { timeout: 3000 })
      expect(loadFileDrafts()['slot-a'] ?? []).toEqual([])
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a file the page unstaged before the pane opened still comes back when its mention is typed again', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    // The page took the mention out, so the chip went; the alias stays for the mention typed again.
    const file = '/repo/src/main.ts'
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', 'look at this'); saveDrafts(drafts)
    saveFileTokenDrafts({ 'slot-a': { [file]: ['@/repo/src/main.ts'] } })
    try {
      await renderWith({ messages: [] })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue('look at this'))
      fireEvent.change(paneBox(), { target: { value: 'look at this file' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('look at this file'), { timeout: 3000 })
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('look at this file'))
      fireEvent.change(pageBox(), { target: { value: 'look at this file @/repo/src/main.ts' } })
      await waitFor(() => expect(loadFileDrafts()['slot-a']).toEqual([file]), { timeout: 3000 })
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a command that runs after the split closed leaves the page composer and its saved copy', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    let land: (v: { agent: string; workspace: string }) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise(r => { land = r }))
    try {
      await renderWith({ messages: [] })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue(''))
      await act(async () => {
        fireEvent.change(paneBox(), { target: { value: '/agent reviewer' } })
        fireEvent.keyDown(paneBox(), { key: 'Enter', code: 'Enter' })
      })
      await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'reviewer', 'template', { announce: true }))
      // The command stays in the composer while it runs, so closing the split hands it to the page.
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('/agent reviewer'))
      await act(async () => { land({ agent: 'reviewer', workspace: 'default' }) })
      // Once it has run, Enter in the page must not run it again.
      await waitFor(() => expect(pageBox()).toHaveValue(''))
      expect(loadDrafts()['slot-a'] ?? '').toBe('')
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, a command that runs after the split closed leaves the pane's park too while the page's drafts are refused", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    let land: (v: { agent: string; workspace: string }) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise(r => { land = r }))
    const write = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === DRAFTS_KEY) throw new DOMException('quota', 'QuotaExceededError')
      write.call(this, key, value)
    })
    try {
      await renderWith({ messages: [] })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue(''))
      await act(async () => {
        fireEvent.change(paneBox(), { target: { value: '/agent reviewer' } })
        fireEvent.keyDown(paneBox(), { key: 'Enter', code: 'Enter' })
      })
      await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'reviewer', 'template', { announce: true }))
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('/agent reviewer'))
      // The page could not store the hand-back, so the pane's store parked it as well.
      expect(readPaneDraft('slot-a').text).toBe('/agent reviewer')
      await act(async () => { land({ agent: 'reviewer', workspace: 'default' }) })
      await waitFor(() => expect(pageBox()).toHaveValue(''))
      expect(readPaneDraft('slot-a').text).toBe('')
    } finally {
      refuse.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, a command the pane ran while the page kept its draft leaves the page's own draft", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', '/agent reviewer'); saveDrafts(drafts)
    let land: (v: { agent: string; workspace: string }) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise(r => { land = r }))
    try {
      const store = await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      await waitFor(() => expect(pageBox()).toHaveValue('/agent reviewer'))
      // The page lends nothing while a quote is staged: the pane's composer is its own.
      fireEvent.click(screen.getAllByTestId('quote-message')[0])
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue(''))
      await act(async () => {
        fireEvent.change(paneBox(), { target: { value: '/agent reviewer' } })
        fireEvent.keyDown(paneBox(), { key: 'Enter', code: 'Enter' })
      })
      await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('slot-a', 'reviewer', 'template', { announce: true }))
      // Edited while the command runs, the pane's park is no longer the command.
      fireEvent.change(paneBox(), { target: { value: '/agent reviewer now' } })
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(document.querySelector('[data-split-slot="slot-a"]')).toBeNull())
      await act(async () => { land({ agent: 'reviewer', workspace: 'default' }) })
      // The switch is in the store; the command's clean-up runs in the same chain before this wait returns.
      await waitFor(() => expect(store.getState().dashboard.slots.find(s => s.key === 'slot-a')?.agent).toBe('reviewer'))
      // The page's draft was never lent, so the same words typed there are not the command's.
      expect(pageBox()).toHaveValue('/agent reviewer')
      expect(loadDrafts()['slot-a']).toBe('/agent reviewer')
      expect(readPaneDraft('slot-a').text).toBe('/agent reviewer now')
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a send refused after its pane closed comes back in the page composer with its files and pastes, once', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    // A file picked through the page's @ picker: its mention, its chip, and the alias between them.
    const file = '/repo/src/main.ts'
    const text = 'look at @/repo/src/main.ts'
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', text); saveDrafts(drafts)
    const files = loadFileDrafts(); setFileDraft(files, 'slot-a', [file]); saveFileDrafts(files)
    saveFileTokenDrafts({ 'slot-a': { [file]: ['@/repo/src/main.ts'] } })
    // The pane's send stays in flight until the server refuses it below.
    let refuseSend: () => void = () => {}
    sendChat.mockClear()
    sendChat.mockImplementationOnce(() => new Promise(r => { refuseSend = () => r({ ok: false, status: 409, json: async () => ({ error: 'busy' }) } as never) }))
    try {
      await renderWith({ messages: [], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox') as HTMLTextAreaElement
      await waitFor(() => expect(pageBox()).toHaveValue(text))
      fireEvent.change(pageBox(), { target: { value: `${text} ` } })
      const lines = Array.from({ length: 60 }, (_, i) => `line ${i + 1}`).join('\n')
      await act(async () => { fireEvent.paste(pageBox(), { clipboardData: { types: ['text/plain'], items: [], files: [], getData: () => lines } }) })
      const draft = pageBox().value
      expect(draft).toMatch(/^look at @\/repo\/src\/main\.ts [\s\S]*\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 60 lines \]/)
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox') as HTMLTextAreaElement
      await waitFor(() => expect(paneBox()).toHaveValue(draft))
      await act(async () => { fireEvent.keyDown(paneBox(), { key: 'Enter', code: 'Enter' }) })
      await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(paneBox()).toHaveValue(''))
      // Closing the empty cell beside it hands the emptied draft back while the send is in flight.
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(document.querySelector('[data-split-slot="slot-a"]')).toBeNull())
      await waitFor(() => expect(pageBox()).toHaveValue(''))
      // Refused: the text, its paste and its file come back to the page, the draft's home again, not to the pane's store.
      await act(async () => { refuseSend() })
      const sent = draft.trim()
      await waitFor(() => expect(pageBox()).toHaveValue(sent))
      expect(within(screen.getByTestId('composer-dock')).getByRole('group', { name: file })).toBeInTheDocument()
      expect(loadFileDrafts()['slot-a']).toEqual([file])
      expect(loadPasteDrafts()['slot-a']?.map(b => b.content)).toEqual([lines])
      expect(readPaneDraft('slot-a')).toMatchObject({ text: '', files: [] })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe(pageBox().value), { timeout: 3000 })
      // The next pane shows it once.
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue(sent))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a send refused after its pane closed while the browser refuses the paste store leaves no chip without its paste in the saved draft', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    const file = '/repo/src/main.ts'
    const text = 'look at @/repo/src/main.ts'
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', text); saveDrafts(drafts)
    const files = loadFileDrafts(); setFileDraft(files, 'slot-a', [file]); saveFileDrafts(files)
    saveFileTokenDrafts({ 'slot-a': { [file]: ['@/repo/src/main.ts'] } })
    let refuseSend: () => void = () => {}
    sendChat.mockClear()
    sendChat.mockImplementationOnce(() => new Promise(r => { refuseSend = () => r({ ok: false, status: 409, json: async () => ({ error: 'busy' }) } as never) }))
    let refuse: { mockRestore: () => void } | undefined
    try {
      await renderWith({ messages: [], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox') as HTMLTextAreaElement
      await waitFor(() => expect(pageBox()).toHaveValue(text))
      fireEvent.change(pageBox(), { target: { value: `${text} ` } })
      const lines = Array.from({ length: 60 }, (_, i) => `line ${i + 1}`).join('\n')
      await act(async () => { fireEvent.paste(pageBox(), { clipboardData: { types: ['text/plain'], items: [], files: [], getData: () => lines } }) })
      const draft = pageBox().value
      expect(draft).toMatch(/^look at @\/repo\/src\/main\.ts [\s\S]*\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 60 lines \]/)
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox') as HTMLTextAreaElement
      await waitFor(() => expect(paneBox()).toHaveValue(draft))
      await act(async () => { fireEvent.keyDown(paneBox(), { key: 'Enter', code: 'Enter' }) })
      await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(paneBox()).toHaveValue(''))
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(document.querySelector('[data-split-slot="slot-a"]')).toBeNull())
      await waitFor(() => expect(pageBox()).toHaveValue(''))
      // Storage full for the paste blocks only: the page's text and file stores still take writes.
      const write = Storage.prototype.setItem
      refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
        if (key === PASTE_DRAFTS_KEY) throw new DOMException('quota', 'QuotaExceededError')
        write.call(this, key, value)
      })
      await act(async () => { refuseSend() })
      // The page could not store the block, so the whole payload parks in the pane's store instead.
      const sent = draft.trim()
      await waitFor(() => expect(readPaneDraft('slot-a').text).toBe(sent))
      expect(readPaneDraft('slot-a').pastes.map(b => b.content)).toEqual([lines])
      expect(readPaneDraft('slot-a').files).toEqual([file])
      // A reload would show the saved text's token as a chip with nothing behind it.
      expect(loadDrafts()['slot-a'] ?? '').not.toMatch(/\[ Paste #/)
      expect(pageBox()).toHaveValue('')
    } finally {
      refuse?.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, a pane draft the page could not store at pagehide comes back after the reload, once", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    // What the page's saved copy last held; no later write of the page's text drafts lands.
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', 'plan the release'); saveDrafts(drafts)
    const write = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === DRAFTS_KEY) throw new DOMException('quota', 'QuotaExceededError')
      write.call(this, key, value)
    })
    const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('plan the release'))
      // A replacement, not an extension: the saved copy the reloaded page lends is the one it replaces.
      fireEvent.change(paneBox(), { target: { value: 'ship the hotfix' } })
      act(() => { window.dispatchEvent(new Event('pagehide')) })
      expect(readPaneDraft('slot-a').text).toBe('ship the hotfix')
      // The reload: this tab's memory is gone, sessionStorage stays.
      const parked = sessionStorage.getItem(PANE_DRAFTS_KEY)
      cleanup()
      __resetPaneDraftsForTests()
      if (parked !== null) sessionStorage.setItem(PANE_DRAFTS_KEY, parked)
      await renderWith({ messages: [] })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('ship the hotfix'))
    } finally {
      refuse.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a recovered send handed back into the pane retires its record once the saved copy holds its text', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    // An unconfirmed pane send an earlier page load left behind, which the server's history does not hold.
    parkSendRecovery('slot-a', { sendId: 'p-1', surface: 'pane', sent: { text: 'recovered words', files: [], pastes: [] } })
    vi.mocked(api.chatSlotPage).mockResolvedValue({ messages: [], has_more: false } as never)
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue('recovered words'))
      // A record left beside the saved copy would hand the text back a second time after a crash.
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('recovered words'), { timeout: 3000 })
      expect(loadSendRecoveries('slot-a')).toEqual([])
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, closing the split while the browser refuses the page's drafts keeps the recovered send's record", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    parkSendRecovery('slot-a', { sendId: 'p-1', surface: 'pane', sent: { text: 'recovered words', files: [], pastes: [] } })
    vi.mocked(api.chatSlotPage).mockResolvedValue({ messages: [], has_more: false } as never)
    // Storage full past what can be reclaimed: no write of the page's text drafts lands.
    const write = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === DRAFTS_KEY) throw new DOMException('quota', 'QuotaExceededError')
      write.call(this, key, value)
    })
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue('recovered words'))
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(within(screen.getByTestId('composer-dock')).getByRole('textbox')).toHaveValue('recovered words'))
      // The page's copy is in memory only: the record stays, and the pane's store parks the text for a reload.
      expect(loadSendRecoveries('slot-a').map(r => r.sendId)).toEqual(['p-1'])
      expect(readPaneDraft('slot-a')).toMatchObject({ text: 'recovered words', applied: ['p-1'] })
      // The next pane takes the page's copy and keeps the record's id, so the next park still has it.
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('recovered words'))
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(within(screen.getByTestId('composer-dock')).getByRole('textbox')).toHaveValue('recovered words'))
      expect(readPaneDraft('slot-a')).toMatchObject({ text: 'recovered words', applied: ['p-1'] })
      // A pane the page lends nothing (a link's text is in the page) takes the park with the id, as
      // without Split View: its close parks both again, and the record retires as that park is stored.
      markExternalPrefill('slot-a')
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('recovered words'))
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(within(screen.getByTestId('composer-dock')).getByRole('textbox')).toHaveValue('recovered words'))
      expect(readPaneDraft('slot-a')).toMatchObject({ text: 'recovered words', applied: ['p-1'] })
      expect(loadSendRecoveries('slot-a')).toEqual([])
    } finally {
      refuse.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, leaving the chat page while the browser refuses its drafts keeps the pane's draft for the next visit, once", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    // What the page's saved copy last held; no later write of the page's text drafts lands.
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', 'plan the release'); saveDrafts(drafts)
    const write = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === DRAFTS_KEY) throw new DOMException('quota', 'QuotaExceededError')
      write.call(this, key, value)
    })
    const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('plan the release'))
      // A replacement, not an extension: the saved copy the next page lends is the one it replaces.
      fireEvent.change(paneBox(), { target: { value: 'ship the hotfix' } })
      // Away from Chat in the same tab: the page's in-memory copy goes with it.
      cleanup()
      expect(readPaneDraft('slot-a').text).toBe('ship the hotfix')
      await renderWith({ messages: [] })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('ship the hotfix'))
    } finally {
      refuse.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, closing the pane while the browser refuses the page's drafts keeps its draft for a reload, once", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    // What the page's saved copy last held; no later write of the page's text drafts lands.
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', 'plan the release'); saveDrafts(drafts)
    const write = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === DRAFTS_KEY) throw new DOMException('quota', 'QuotaExceededError')
      write.call(this, key, value)
    })
    const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
    const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('plan the release'))
      fireEvent.change(paneBox(), { target: { value: 'plan the release today' } })
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('plan the release today'))
      expect(readPaneDraft('slot-a').text).toBe('plan the release today')
      // While the page stays, its copy is the newer one: the next pane shows it alone.
      fireEvent.change(pageBox(), { target: { value: 'plan the release today, then tag it' } })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('plan the release today, then tag it'))
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('plan the release today, then tag it'))
      // The reload: this tab's memory is gone, sessionStorage stays.
      const parked = sessionStorage.getItem(PANE_DRAFTS_KEY)
      cleanup()
      __resetPaneDraftsForTests()
      if (parked !== null) sessionStorage.setItem(PANE_DRAFTS_KEY, parked)
      await renderWith({ messages: [] })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('plan the release today, then tag it'))
    } finally {
      refuse.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, a draft replaced in the pane while the browser refuses the page's drafts comes back alone after a reload", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    // What the page's saved copy last held; no later write of the page's text drafts lands.
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', 'plan the release'); saveDrafts(drafts)
    const write = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === DRAFTS_KEY) throw new DOMException('quota', 'QuotaExceededError')
      write.call(this, key, value)
    })
    const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
    const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
    // The reload: this tab's memory is gone, sessionStorage stays; `between` runs while no page is up.
    const reload = async (between = () => {}) => {
      const parked = sessionStorage.getItem(PANE_DRAFTS_KEY)
      cleanup()
      between()
      __resetPaneDraftsForTests()
      if (parked !== null) sessionStorage.setItem(PANE_DRAFTS_KEY, parked)
      await renderWith({ messages: [] })
    }
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('plan the release'))
      // The replacement carries a 60-line paste, collapsed to a chip whose block the page's paste store keeps.
      fireEvent.change(paneBox(), { target: { value: 'ship the hotfix ' } })
      const lines = Array.from({ length: 60 }, (_, i) => `line ${i + 1}`).join('\n')
      await act(async () => { fireEvent.paste(paneBox(), { clipboardData: { types: ['text/plain'], items: [], files: [], getData: () => lines } }) })
      const replaced = (paneBox() as HTMLTextAreaElement).value
      expect(replaced).toMatch(/^ship the hotfix [\s\S]*\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 60 lines \]/)
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue(replaced))
      // The reloaded page lends the saved text the pane replaced, its paste block pruned: the park comes back in its place.
      await reload()
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue(replaced))
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue(replaced))
      // A saved copy that changed after the park is not the one it replaced: both stay.
      await reload(() => {
        refuse.mockRestore()
        const saved = loadDrafts(); setDraft(saved, 'slot-a', 'tag the build'); saveDrafts(saved)
      })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue(`${replaced}\n\ntag the build`))
    } finally {
      refuse.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a pane opened while a quote is staged in the page keeps the draft the browser refused', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    const write = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === DRAFTS_KEY) throw new DOMException('quota', 'QuotaExceededError')
      write.call(this, key, value)
    })
    const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
    const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
    try {
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue(''))
      fireEvent.change(paneBox(), { target: { value: 'ship the hotfix' } })
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('ship the hotfix'))
      // The page lends nothing while a quote is staged: the pane takes its park, as without Split View.
      fireEvent.click(screen.getAllByTestId('quote-message')[0])
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('ship the hotfix'))
      // Typed at its end, the park grows from the page's copy, which the page still holds.
      fireEvent.change(paneBox(), { target: { value: 'ship the hotfix now' } })
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('ship the hotfix'))
      expect(readPaneDraft('slot-a').text).toBe('ship the hotfix now')
      // With the quote removed the page lends that copy again: the park takes its place, once.
      fireEvent.click(within(screen.getByTestId('composer-dock')).getByTestId('quote-card-remove'))
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('ship the hotfix now'))
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('ship the hotfix now'))
      expect(readPaneDraft('slot-a').text).toBe('ship the hotfix now')
      // The reload: this tab's memory is gone, sessionStorage stays.
      const parked = sessionStorage.getItem(PANE_DRAFTS_KEY)
      cleanup()
      __resetPaneDraftsForTests()
      if (parked !== null) sessionStorage.setItem(PANE_DRAFTS_KEY, parked)
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('ship the hotfix now'))
    } finally {
      refuse.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, a pane's own park that holds the page's draft inside it keeps both", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', 'yes'); saveDrafts(drafts)
    const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
    const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
    const both = "yesterday's logs\n\nyes"
    try {
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      await waitFor(() => expect(pageBox()).toHaveValue('yes'))
      // The page lends nothing while a quote is staged: what the pane types parks as its own.
      fireEvent.click(screen.getAllByTestId('quote-message')[0])
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue(''))
      fireEvent.change(paneBox(), { target: { value: "yesterday's logs" } })
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(document.querySelector('[data-split-slot="slot-a"]')).toBeNull())
      expect(pageBox()).toHaveValue('yes')
      expect(readPaneDraft('slot-a').text).toBe("yesterday's logs")
      // With the quote removed the page lends "yes": a park that only contains it is not that draft.
      fireEvent.click(within(screen.getByTestId('composer-dock')).getByTestId('quote-card-remove'))
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue(both))
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe(both), { timeout: 3000 })
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue(both))
      // A park an older build left at pagehide names no saved text: both stay too.
      fireEvent.change(pageBox(), { target: { value: 'yes' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('yes'), { timeout: 3000 })
      writePaneDraft('slot-a', { text: "yesterday's logs", files: [], pastes: [] })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue(both))
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe(both), { timeout: 3000 })
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, closing the pane while the browser refuses the page's drafts and the pane's store leaves the next pane the page's newer copy", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    // Neither store's writes land: only the pane store's in-memory copy holds the park.
    const write = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === DRAFTS_KEY || key === PANE_DRAFTS_KEY) throw new DOMException('quota', 'QuotaExceededError')
      write.call(this, key, value)
    })
    const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
    const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue(''))
      fireEvent.change(paneBox(), { target: { value: 'plan the release today' } })
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('plan the release today'))
      fireEvent.change(pageBox(), { target: { value: 'plan the release today, then tag it' } })
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('plan the release today, then tag it'))
    } finally {
      refuse.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, text the page adds after a pane draft ending in a line break shows in the pane once', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    try {
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      fireEvent.change(pageBox(), { target: { value: 'notes' } })
      await pressSplitChord()
      const pane = await waitFor(() => {
        const el = document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')
        if (!el) throw new Error('no pane for slot-a yet')
        return el
      // Waits for the lazy SessionGridView boundary to render the pane.
      }, { timeout: 5000 })
      const paneBox = () => within(pane).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue('notes'))
      fireEvent.change(paneBox(), { target: { value: 'notes, more\n  ' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('notes, more\n  '), { timeout: 3000 })
      // Adding after the draft trims its line break and indent from the page's copy.
      act(() => { keepInComposer('slot-a', 'from the page') })
      fireEvent.change(paneBox(), { target: { value: 'notes, more\n  - a' } })
      await waitFor(() => expect(paneBox()).toHaveValue('notes, more\n  - a\n\nfrom the page'), { timeout: 3000 })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('notes, more\n  - a\n\nfrom the page'), { timeout: 3000 })
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, the page declines a widget's text, which no composer in view would show", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    try {
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      fireEvent.change(pageBox(), { target: { value: 'fix' } })
      await pressSplitChord()
      const pane = await waitFor(() => {
        const el = document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')
        if (!el) throw new Error('no pane for slot-a yet')
        return el
      // Waits for the lazy SessionGridView boundary to render the pane.
      }, { timeout: 5000 })
      const paneBox = () => within(pane).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue('fix'))
      fireEvent.change(paneBox(), { target: { value: 'fix the ' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('fix the '), { timeout: 3000 })
      act(() => {
        expect(window.dispatchEvent(new CustomEvent('mc-widget-send', { cancelable: true, detail: { text: '[UI] approve' } }))).toBe(true)
      })
      fireEvent.change(paneBox(), { target: { value: 'fix the bug' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('fix the bug'), { timeout: 3000 })
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('fix the bug'))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, a widget's text in the page's composer stays with the page", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    try {
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      fireEvent.change(pageBox(), { target: { value: 'fix the bug' } })
      act(() => { window.dispatchEvent(new CustomEvent('mc-widget-send', { detail: { text: '[UI] approve' } })) })
      await waitFor(() => expect(pageBox()).toHaveValue('fix the bug\n[UI] approve'))
      await pressSplitChord()
      const pane = await waitFor(() => {
        const el = document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')
        if (!el) throw new Error('no pane for slot-a yet')
        return el
      // Waits for the lazy SessionGridView boundary to render the pane.
      }, { timeout: 5000 })
      expect(within(pane).getByRole('textbox')).toHaveValue('')
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('fix the bug\n[UI] approve'))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, text a link put in the composer stays with the page', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    try {
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      fireEvent.change(pageBox(), { target: { value: 'run the linked plan' } })
      markExternalPrefill('slot-a')
      await pressSplitChord()
      const pane = await waitFor(() => {
        const el = document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')
        if (!el) throw new Error('no pane for slot-a yet')
        return el
      // Waits for the lazy SessionGridView boundary to render the pane.
      }, { timeout: 5000 })
      // The pane's send does not ask to review text a link chose.
      expect(within(pane).getByRole('textbox')).toHaveValue('')
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('run the linked plan'))
      expect(isExternalPrefill('slot-a')).toBe(true)
      // Emptying the page composer ends the mark, as without Split View.
      fireEvent.change(pageBox(), { target: { value: '' } })
      await waitFor(() => expect(isExternalPrefill('slot-a')).toBe(false))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, text a link puts in the page while the pane holds the chat is saved but kept out of the pane', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    try {
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      fireEvent.change(pageBox(), { target: { value: 'pane words' } })
      await pressSplitChord()
      const pane = await waitFor(() => {
        const el = document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')
        if (!el) throw new Error('no pane for slot-a yet')
        return el
      // Waits for the lazy SessionGridView boundary to render the pane.
      }, { timeout: 5000 })
      const paneBox = () => within(pane).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue('pane words'))
      markExternalPrefill('slot-a')
      act(() => { keepInComposer('slot-a', 'from the link') })
      // A line break and an indent the merge trims from the saved copy.
      fireEvent.change(paneBox(), { target: { value: 'pane words, more\n  ' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('pane words, more\n\nfrom the link'), { timeout: 3000 })
      // The pane's send does not ask to review it, so the pane never shows it.
      expect(paneBox()).toHaveValue('pane words, more\n  ')
      fireEvent.change(paneBox(), { target: { value: 'pane words, more\n  - a' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('pane words, more\n  - a\n\nfrom the link'), { timeout: 3000 })
      // A palette prompt the page puts in front meanwhile joins the held text.
      act(() => { keepInComposer('slot-a', '@review', 'first') })
      fireEvent.change(paneBox(), { target: { value: 'pane words, more\n  - a!' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('@review\n\npane words, more\n  - a!\n\nfrom the link'), { timeout: 3000 })
      expect(paneBox()).toHaveValue('pane words, more\n  - a!')
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('@review\n\npane words, more\n  - a!\n\nfrom the link'))
      expect(isExternalPrefill('slot-a')).toBe(true)
      fireEvent.change(pageBox(), { target: { value: '' } })
      await waitFor(() => expect(isExternalPrefill('slot-a')).toBe(false))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, a new chat the page creates while the pane holds the draft leaves the pane's words in their chat", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    createChatSlot.mockClear()
    let resolveCreate!: (slot: { key: string; messages: number; running: boolean; memory_mode: string }) => void
    createChatSlot.mockReturnValueOnce(new Promise(r => { resolveCreate = r }))
    try {
      const store = await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      fireEvent.change(pageBox(), { target: { value: 'plan' } })
      await pressSplitChord()
      const pane = await waitFor(() => {
        const el = document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')
        if (!el) throw new Error('no pane for slot-a yet')
        return el
      // Waits for the lazy SessionGridView boundary to render the pane.
      }, { timeout: 5000 })
      const paneBox = () => within(pane).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue('plan'))
      let created!: Promise<unknown>
      act(() => { created = store.dispatch(createSlot(undefined)) })
      fireEvent.change(paneBox(), { target: { value: 'plan today' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('plan today'), { timeout: 3000 })
      // The create activates the new chat and leaves Split View.
      await act(async () => { resolveCreate({ key: 'slot-b', messages: 0, running: false, memory_mode: 'temporary' }); await created })
      await waitFor(() => expect(store.getState().chat.activeSlot).toBe('slot-b'))
      await waitFor(() => expect(document.querySelector('[data-split-slot="slot-a"]')).toBeNull())
      // The pane typed its words for slot-a: they stay there once, and the new chat opens empty.
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('plan today'))
      expect(pageBox()).toHaveValue('')
      expect(loadDrafts()['slot-b'] ?? '').toBe('')
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('in Split View, a draft with a whole-message quote staged stays with the page', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    try {
      await renderWith({ messages: [{ role: 'user', content: 'first test message' }], connected: true })
      const pageBox = () => within(screen.getByTestId('composer-dock')).getByRole('textbox')
      fireEvent.change(pageBox(), { target: { value: 'why this?' } })
      fireEvent.click(screen.getAllByTestId('quote-message')[0])
      await pressSplitChord()
      const pane = await waitFor(() => {
        const el = document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')
        if (!el) throw new Error('no pane for slot-a yet')
        return el
      // Waits for the lazy SessionGridView boundary to render the pane.
      }, { timeout: 5000 })
      // A send from the pane would leave the quote staged for the page's next message.
      expect(within(pane).getByRole('textbox')).toHaveValue('')
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(pageBox()).toHaveValue('why this?'))
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it("in Split View, a dictated draft keeps its dictation record in the pane, and the page's follows the pane's back", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    const drafts = loadDrafts(); setDraft(drafts, 'slot-a', 'plan the release'); saveDrafts(drafts)
    markDictated('slot-a')
    try {
      await renderWith({ messages: [] })
      await pressSplitChord()
      const paneBox = () => within(document.querySelector<HTMLElement>('[data-split-slot="slot-a"]')!).getByRole('textbox')
      await waitFor(() => expect(paneBox()).toHaveValue('plan the release'))
      // A pane send reads the pane's record: without it the dictated words go out with no note.
      expect(isDictated('slot-a', PANE_DICTATION_SCOPE)).toBe(true)
      // Closing the split takes the words back to the page, and their record with them:
      // a message typed in a pane showing this chat later is not marked.
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => {
        expect(document.querySelector('[data-split-slot="slot-a"]')).toBeNull()
        expect(within(screen.getByTestId('composer-dock')).getByRole('textbox')).toHaveValue('plan the release')
      })
      expect(isDictated('slot-a', PANE_DICTATION_SCOPE)).toBe(false)
      expect(isDictated('slot-a')).toBe(true)
      // Split again: the lend marks the pane from the page's record.
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('plan the release'))
      expect(isDictated('slot-a', PANE_DICTATION_SCOPE)).toBe(true)
      // Emptied and typed again in the pane: the page's copy holds typed words only, unmarked.
      fireEvent.change(paneBox(), { target: { value: '' } })
      fireEvent.change(paneBox(), { target: { value: 'typed words' } })
      await waitFor(() => expect(loadDrafts()['slot-a']).toBe('typed words'), { timeout: 3000 })
      expect(isDictated('slot-a')).toBe(false)
      // A pane record left behind (a reload while a dictated draft was lent) is dropped by the next loan.
      fireEvent.click(screen.getByRole('button', { name: 'Close cell' }))
      await waitFor(() => expect(document.querySelector('[data-split-slot="slot-a"]')).toBeNull())
      markDictated('slot-a', PANE_DICTATION_SCOPE)
      await pressSplitChord()
      await waitFor(() => expect(paneBox()).toHaveValue('typed words'))
      expect(isDictated('slot-a', PANE_DICTATION_SCOPE)).toBe(false)
    } finally {
      dashboardConfig.mockResolvedValue({})
    }
  })

  it('a collapsed message box opens for each text handed to its chat, also when it was collapsed again in between', async () => {
    const store = await renderWith({ messages: [], connected: true })
    const dock = () => within(screen.getByTestId('composer-dock'))
    // The bar tells collapsed from open: the box's exit animation never ends in this DOM.
    const handOverCollapsed = (text: string) => {
      fireEvent.click(dock().getByTitle('Add files & options'))
      fireEvent.click(screen.getByTestId('composer-collapse-row'))
      expect(screen.getByTestId('composer-collapsed-bar')).toBeInTheDocument()
      act(() => { store.dispatch(stageToMainComposer({ slot: 'slot-a', text })) })
      expect(screen.queryByTestId('composer-collapsed-bar')).toBeNull()
    }
    fireEvent.change(dock().getByRole('textbox'), { target: { value: 'typed' } })
    handOverCollapsed('first artifact')
    expect(dock().getByRole('textbox')).toHaveValue('typed\n\nfirst artifact')
    handOverCollapsed('second artifact')
    expect(dock().getByRole('textbox')).toHaveValue('typed\n\nfirst artifact\n\nsecond artifact')
  })

  it('leaving Split View for a chat that text was handed to shows it in the message box, though that was collapsed', async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    localStorage.setItem('mc-composer-collapsed', '1')
    const store = await renderWith({ messages: [], slotKeys: ['slot-a', 'slot-b'], connected: true })
    await pressSplitChord()
    // The pane stands behind the config read and the lazy grid.
    await waitFor(() => expect(document.querySelector('[data-split-slot="slot-a"]')).not.toBeNull(), { timeout: 5000 })
    writePrefill('slot-b', 'typed\n\nartifact')
    await act(async () => { await store.dispatch(switchSlot({ key: 'slot-b', leaveSplit: true })) })
    await waitFor(() => expect(within(screen.getByTestId('composer-dock')).getByRole('textbox')).toHaveValue('typed\n\nartifact'))
    expect(document.querySelector('[data-split-slot]')).toBeNull()
  })

  it("in Split View, a native screenshot finishing while the pane's memory switch moves the main chat lands in the replacement", async () => {
    dashboardConfig.mockResolvedValue({ session_grid: true })
    createChatSlot.mockClear()
    createChatSlot.mockResolvedValueOnce({ key: 'slot-b', messages: 0, running: false, memory_mode: 'temporary' })
    deleteChatSlot.mockClear()
    let finishShot: (result: { path: string }) => void = () => {}
    screenshot.mockImplementationOnce(() => new Promise(resolve => { finishShot = resolve }))
    // The switch's read of its replacement is held until the capture has finished.
    const detailRead = vi.mocked(api.chatSlotDetail)
    const readDetail = detailRead.getMockImplementation()!
    let releaseSwitch: () => void = () => {}
    const switchHeld = new Promise<void>(resolve => { releaseSwitch = resolve })
    detailRead.mockImplementation((key, ...rest) => key === 'slot-b' ? switchHeld.then(() => readDetail(key, ...rest)) : readDetail(key, ...rest))
    let getState: { mockRestore: () => void } | undefined
    try {
      const store = await renderWith({ messages: [] })
      getState = vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
      await act(async () => { store.dispatch(sseStatus({ platform: 'darwin' } as never)) })
      await act(async () => { fireEvent.click(within(screen.getByTestId('composer-dock')).getByTitle('Add files & options')) })
      await act(async () => { fireEvent.click(screen.getByText('Screenshot')) })
      await waitFor(() => expect(screenshot).toHaveBeenCalled())
      await pressSplitChord()
      fireEvent.click(within(await screen.findByTestId('chat-pane-chip-row')).getByTestId('memory-mode-chip'))
      fireEvent.click(within(screen.getByTestId('memory-mode-popover')).getByText('Temporary').closest('button')!)
      // The main chat moves to slot-b while the pane still shows slot-a; the capture lands in the pane then.
      await waitFor(() => expect(store.getState().chat.activeSlot).toBe('slot-b'), { timeout: 5000 })
      await act(async () => { finishShot({ path: '/shots/pane-held.png' }) })
      await act(async () => { releaseSwitch() })
      await waitFor(() => expect(deleteChatSlot).toHaveBeenCalledWith('slot-a', undefined), { timeout: 5000 })
      const replacement = await waitFor(() => {
        const el = document.querySelector<HTMLElement>('[data-split-slot="slot-b"]')
        if (!el) throw new Error('no pane for slot-b yet')
        return el
      })
      expect(await within(replacement).findByRole('group', { name: '/shots/pane-held.png' })).toBeInTheDocument()
    } finally {
      getState?.mockRestore()
      dashboardConfig.mockResolvedValue({})
    }
  })
})
