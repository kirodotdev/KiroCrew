import { afterEach, describe, it, expect, vi, beforeEach } from 'vitest'
import { captureMockDefaults } from './mockDefaults'
import { useLayoutEffect, type ReactNode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

/* A Split View pane's composer draws the chips the main chat's
 * composer draws for the same session: the project chip (the folder, the
 * branch with its copy button, and the picker it opens, switching THIS pane's
 * session), on a new session the Conductor Mode chip
 * above it (switching THIS pane's session) and, when the host can put another
 * session in the pane's place, the Memory mode chip (replacing THIS pane's
 * session), and, on a conductor mode chat or a crew member, the conductor mode
 * bolt in the agent spot. */

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
const projectGit = vi.hoisted(() => vi.fn().mockResolvedValue({ path: '/work/demo', repo: true, branch: 'feat/pane-chips' }))
const chatSlotProject = vi.hoisted(() => vi.fn(async (_slot: string, path: string) => ({ project: `/real${path}` })))
const chatSlotAgent = vi.hoisted(() => vi.fn(async (_slot: string, agent: string, kind?: string) => ({ agent, agent_kind: kind })))
const chatSlotDetail = vi.hoisted(() => vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }))
const sendChat = vi.hoisted(() => vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }))
const createChatSlot = vi.hoisted(() => vi.fn())
const deleteChatSlot = vi.hoisted(() => vi.fn().mockResolvedValue(undefined))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail,
    sendChat,
    createChatSlot,
    deleteChatSlot,
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    fileSearch: vi.fn().mockResolvedValue({ root: '/repo', results: [] }),
    crewWorkers: vi.fn().mockResolvedValue({ root: 'root-1', workers: [] }),
    projectGit,
    projectAwsProfile: vi.fn().mockResolvedValue({ path: '/work/demo', profile: null, boundDir: null, profiles: [], status: null }),
    chatSlotProject,
    chatSlotAgent,
  },
  SEARCH_MIN_CHARS: 2,
}))
// The picker's own listing is not under test: a stub shows that the chip opens
// it on this pane's folder and hands its pick to this pane's switch.
vi.mock('../components/ProjectPicker', () => ({
  default: ({ open, onSelect, startPath }: { open: boolean; onSelect: (path: string) => void; startPath?: string }) => (
    open ? <div data-testid="project-picker" data-start={startPath}><button onClick={() => onSelect('/work/other')}>pick other</button></div> : null
  ),
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
// Seam on the composer's Voice atom: captures the auto-submit callback (what
// the endpointer fires) and counts `disarmForSend`, over the real hook.
const voiceSeam = vi.hoisted(() => ({ autoSubmit: undefined as (() => void) | undefined, disarmForSend: vi.fn() }))
vi.mock('../chat-core/composer/useComposerVoice', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../chat-core/composer/useComposerVoice')>()
  return {
    ...actual,
    useComposerVoice: (host: Parameters<typeof actual.useComposerVoice>[0]) => {
      useLayoutEffect(() => { voiceSeam.autoSubmit = host.onAutoSubmit })
      const cv = actual.useComposerVoice(host)
      return { ...cv, disarmForSend: () => { voiceSeam.disarmForSend(); cv.disarmForSend() } }
    },
  }
})
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Kiro Crew', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import type { ChatPaneProps } from '../components/ChatPaneProps'
import { resetCrewModeCatalog, setCrewModeCatalog } from '../lib/crewMode'
import { readPaneDraft } from '../utils/chatPaneDrafts'
import { takeSlotUploadFailure } from '../utils/slotUploadFailures'
import { api } from '../api/client'

const row = (key: string, extra: Record<string, unknown> = {}) => ({
  key, messages: 2, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined, ...extra,
})

// The main chat holds another session, so a chip wired to the active slot
// instead of the pane's own would show and switch the wrong one.
function renderPane(paneKey: string, slots: ReturnType<typeof row>[], props: Partial<ChatPaneProps> = {}) {
  const base = chatReducer(undefined, { type: '@@init' })
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      chat: { ...base, activeSlot: 'main', messages: [] } as RootState['chat'],
      dashboard: {
        status: null, connected: true, slots: [row('main', { title: 'Main', project: '/work/main' }), ...slots], slotsLoaded: true,
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={store}><QueryClientProvider client={qc}><ThemeProvider><MemoryRouter>
      <ChatPane slotKey={paneKey} {...props} />
    </MemoryRouter></ThemeProvider></QueryClientProvider></Provider>,
  )
  return store
}

// Each test starts from these mocks' own answers: a cleared mock keeps the answer
// an earlier test set, and the next test would read it.
const restoreApiDefaults = captureMockDefaults({ ...api, projectGit, chatSlotProject, chatSlotAgent })
beforeEach(restoreApiDefaults)

describe('ChatPane composer chips in Split View', () => {
  afterEach(() => {
    resetCrewModeCatalog()
    // The api mocks are shared by every case: clear their call history so a
    // count or an every-call check reads only its own case, in any order.
    vi.clearAllMocks()
  })

  it("draws the project chip with its branch, which copies, and a pick there switches the pane's own session", async () => {
    const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    try {
      const store = renderPane('p1', [row('p1', { title: 'Pane', project: '/work/demo' })])
      const chip = await screen.findByTestId('composer-project-chip')
      expect(chip).toHaveTextContent(/^demo$/)
      // The pane's own folder's branch: the main chat holds '/work/main'.
      const copy = await screen.findByRole('button', { name: 'Copy Git branch feat/pane-chips' })
      expect(projectGit.mock.calls).toEqual([['/work/demo']])
      expect(chip.getAttribute('aria-label')).toMatch(/feat\/pane-chips/)
      fireEvent.click(copy)
      await waitFor(() => expect(writeText).toHaveBeenCalledWith('feat/pane-chips'))
      expect(screen.queryByTestId('project-picker')).toBeNull()
      expect(screen.queryByTestId('crew-mode-composer-chip')).toBeNull()
      fireEvent.click(chip)
      expect(screen.getByTestId('project-picker')).toHaveAttribute('data-start', '/work/demo')
      fireEvent.click(screen.getByRole('button', { name: 'pick other' }))
      await waitFor(() => expect(chatSlotProject).toHaveBeenCalledWith('p1', '/work/other'))
      await waitFor(() => expect(store.getState().dashboard.slots.find(s => s.key === 'p1')?.project).toBe('/real/work/other'))
      expect(screen.queryByTestId('project-picker')).toBeNull()
      expect(store.getState().dashboard.slots.find(s => s.key === 'main')?.project).toBe('/work/main')
    } finally {
      if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard)
      else delete (navigator as { clipboard?: unknown }).clipboard
    }
  })

  it('draws a jj workspace with its change label and no git branch in the tooltip', async () => {
    projectGit.mockResolvedValueOnce({ path: '/work/demo', repo: true, detached: true, head: 'a1b2c3d', jjLabel: 'kmxnxoxp main' })
    renderPane('p1', [row('p1', { title: 'Pane', project: '/work/demo' })])
    const chip = await screen.findByTestId('composer-project-chip')
    await screen.findByText('kmxnxoxp main')
    expect(chip.getAttribute('title')).toBe('Project: /work/demo\nkmxnxoxp main')
  })

  it("offers the Conductor Mode chip on a new session, and it switches the pane's own session on and off", async () => {
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor'])
    const store = renderPane('p1', [row('p1', { title: 'New', agent: '', messages: 0 })])
    const chip = await screen.findByTestId('crew-mode-chip')
    expect(screen.getByTestId('chat-pane-chip-row')).toContainElement(chip)
    expect(chip).toHaveAttribute('aria-pressed', 'false')
    // This host cannot put a replacement session in the pane's place.
    expect(screen.queryByTestId('memory-mode-chip')).toBeNull()
    fireEvent.click(chip)
    await waitFor(() => expect(chatSlotAgent).toHaveBeenCalledWith('p1', 'kirocrew-conductor', 'template'))
    await waitFor(() => expect(screen.getByTestId('crew-mode-chip')).toHaveAttribute('aria-pressed', 'true'))
    // The pressed chip stands for the bolt, as on the main chat; the side panel
    // shows the main chat's session, so the pane's switch opens no Board.
    expect(screen.queryByTestId('crew-mode-composer-chip')).toBeNull()
    expect(store.getState().chat.activityOpen).toBe(false)
    fireEvent.click(screen.getByTestId('crew-mode-chip'))
    await waitFor(() => expect(chatSlotAgent).toHaveBeenLastCalledWith('p1', 'default', 'template'))
    await waitFor(() => expect(screen.getByTestId('crew-mode-chip')).toHaveAttribute('aria-pressed', 'false'))
    expect(chatSlotAgent.mock.calls.every(([slot]) => slot === 'p1')).toBe(true)
    expect(store.getState().dashboard.slots.find(s => s.key === 'main')?.agent).toBeUndefined()
  })

  it("offers the Memory mode chip on a new session when the host can replace it, and the replacement takes the pane's place with its draft", async () => {
    createChatSlot.mockResolvedValueOnce({ key: 'p-next', messages: 0, running: false, memory_mode: 'incognito' })
    deleteChatSlot.mockClear()
    const onReplaceSession = vi.fn()
    const store = renderPane('p3', [row('p3', { title: 'New', messages: 0 })], { onReplaceSession })
    const chipRow = await screen.findByTestId('chat-pane-chip-row')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'keep this draft' } })
    fireEvent.click(within(chipRow).getByTestId('memory-mode-chip'))
    fireEvent.click(screen.getByText('Incognito').closest('button')!)
    // Past the lazy import of the switch module, then the create.
    await waitFor(() => expect(onReplaceSession).toHaveBeenCalledWith('p-next'), { timeout: 5000 })
    expect(createChatSlot).toHaveBeenCalledTimes(1)
    expect(createChatSlot.mock.calls[0][4]).toBe('incognito')
    // The replacement names the chat it replaces, so the agent resolves in its project.
    expect(createChatSlot.mock.calls[0][12]).toBe('p3')
    expect(readPaneDraft('p-next').text).toBe('keep this draft')
    await waitFor(() => expect(deleteChatSlot).toHaveBeenCalledWith('p3', undefined))
    // The main chat shows another session, which stays where it is.
    expect(store.getState().chat.activeSlot).toBe('main')
    expect(store.getState().dashboard.slots.some(s => s.key === 'main')).toBe(true)
  })

  it('an upload carried into the replacement reports its failure there, not to the session the switch deletes', async () => {
    createChatSlot.mockResolvedValueOnce({ key: 'p-up', messages: 0, running: false, memory_mode: 'temporary' })
    let land: (v: { paths: string[]; error?: string }) => void = () => {}
    vi.mocked(api.uploadFiles).mockImplementationOnce(() => new Promise(r => { land = r }))
    const onReplaceSession = vi.fn()
    renderPane('p4', [row('p4', { title: 'New', messages: 0 })], { onReplaceSession })
    const chipRow = await screen.findByTestId('chat-pane-chip-row')
    const box = (await screen.findAllByRole('textbox'))[0]
    await act(async () => {
      fireEvent.paste(box, { clipboardData: { types: ['Files'], items: [{ kind: 'file', type: 'image/png', getAsFile: () => new File(['px'], 'shot.png', { type: 'image/png' }) }], getData: () => '' } })
    })
    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalled())
    fireEvent.click(within(chipRow).getByTestId('memory-mode-chip'))
    fireEvent.click(screen.getByText('Temporary').closest('button')!)
    await waitFor(() => expect(onReplaceSession).toHaveBeenCalledWith('p-up'), { timeout: 5000 })
    await act(async () => { land({ paths: [], error: 'unsupported type' }) })
    // Held for the replacement, where the pane that shows it next takes it into its banner.
    await waitFor(() => expect(takeSlotUploadFailure('p-up')).toContain('unsupported type'))
    expect(takeSlotUploadFailure('p4')).toBe('')
  })

  it('a voice endpoint while the chip switches the session sends nothing and keeps the dictated text', async () => {
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor'])
    let land: (v: { agent: string; agent_kind: string | undefined }) => void = () => {}
    chatSlotAgent.mockImplementationOnce(() => new Promise(r => { land = r }))
    sendChat.mockClear()
    renderPane('p2', [row('p2', { title: 'New', agent: '', messages: 0 })])
    const chip = await screen.findByTestId('crew-mode-chip')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'dictated words' } })
    fireEvent.click(chip)
    await waitFor(() => expect(box).toHaveAttribute('aria-disabled', 'true'))
    await waitFor(() => expect(voiceSeam.autoSubmit).toBeTypeOf('function'))
    voiceSeam.disarmForSend.mockClear()
    await act(async () => { voiceSeam.autoSubmit!() })
    expect(voiceSeam.disarmForSend).toHaveBeenCalledTimes(1)
    // Let the switch land: a send the endpoint had started would have posted by then.
    await act(async () => { land({ agent: 'kirocrew-conductor', agent_kind: 'template' }) })
    await waitFor(() => expect(box).not.toHaveAttribute('aria-disabled', 'true'))
    expect(sendChat).not.toHaveBeenCalled()
    expect(box).toHaveValue('dictated words')
  })

  it('draws the conductor mode bolt in the agent spot of a conductor mode chat with a message, and no chip row', async () => {
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor'])
    chatSlotDetail.mockResolvedValueOnce({ messages: [{ role: 'user', content: 'Plan the launch', ts: '2026-01-01T00:00:00Z' }], running: false, has_more: false, total: 1 })
    renderPane('c1', [row('c1', { title: 'Conductor', agent: 'kirocrew-conductor', agent_kind: 'template', crew_mode_root: true })])
    expect(await screen.findByTestId('crew-mode-composer-chip')).toHaveAttribute('aria-label', 'This chat runs in conductor mode')
    // The row's absence means something only once the transcript has landed.
    expect(await screen.findByText('Plan the launch')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-pane-chip-row')).toBeNull()
  })

  it("names the role on a crew member's bolt", async () => {
    renderPane('w1', [row('root-1', { title: 'Sample goal', crew_mode_root: true }), row('w1', { title: 'Worker B', crew_root: 'root-1', created_by: 'root-1' })])
    expect(await screen.findByTestId('crew-mode-composer-chip')).toHaveAttribute('aria-label', 'Conductor mode · Worker')
  })
})
