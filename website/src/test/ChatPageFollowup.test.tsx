/**
 * ChatPage-level orchestration for the follow-up card's spawn actions.
 *
 * The card component and the reducers are covered in FollowUpCard.test.tsx; what
 * is only reachable from the page is the ORDER and the failure handling of the
 * multi-step handoff: create the worktree (in a git repository), open a
 * session, scope it to the new directory, send it the prompt, and only then
 * activate it — with the session deleted again if scoping fails, so a retry
 * cannot accumulate wrongly-scoped sessions.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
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
    // A gateway without the Shared Crew routes: every read answers "not here".
    sharedCrewCapabilities: vi.fn().mockResolvedValue(null),
    sharedCrewMode: vi.fn().mockResolvedValue(null),
    sharedCrewPeople: vi.fn().mockResolvedValue(null),
    sharedCrewViewer: vi.fn().mockResolvedValue(null),
    sharedCrewSendState: vi.fn().mockResolvedValue(null),
    sharedCrewTypingLease: vi.fn().mockResolvedValue(null),
    sharedCrewPresence: vi.fn().mockResolvedValue(null),
    sharedCrewDecisions: vi.fn().mockResolvedValue(null),
    // The composer's project pill reads the project's AWS profile binding.
    projectAwsProfile: vi.fn().mockResolvedValue({ path: '/repo', profile: null, boundDir: null, profiles: [], status: null }),
    // Both slots: the created one must be listed or `switchSlot` cannot activate it.
    chatSlots: vi.fn().mockResolvedValue([
      { key: 'chat-1', messages: 1, running: false, mode: '', project: '/repo' },
      { key: 'chat-2', messages: 0, running: false, mode: '', project: '/repo-wt-limits' },
    ]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    // The pane's unrestored-tabs notice reads this on arrival. Unmocked, the read
    // FAILS and the notice says so -- correctly, but it is a second `role="alert"`
    // in a file that asks for the only one.
    chatSlotsUnrestored: vi.fn().mockResolvedValue({ reported: true, count: 0 }),
    // The composer dock reads the chat's background tasks; unmocked, that read fails
    // and adds another `role="alert"`, as above.
    backgroundTasks: vi.fn().mockResolvedValue({ enabled: false, actions: {}, tasks: [] }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    dashboardConfig: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    createChatSlot: vi.fn().mockResolvedValue({ key: 'chat-2', title: 'chat-2', messages: 0, running: false }),
    deleteChatSlot: vi.fn().mockResolvedValue({ ok: true }),
    // A refused one-click send discards its still-empty session.
    discardChatSlot: vi.fn().mockResolvedValue({ ok: true }),
    setSlotColor: vi.fn().mockResolvedValue({ ok: true }),
    setSlotFolder: vi.fn().mockResolvedValue({ ok: true }),
    chatSlotProject: vi.fn().mockResolvedValue({ ok: true }),
    createWorktree: vi.fn().mockResolvedValue({ ok: true, path: '/repo-wt-limits', branch: 'followup/add-rate-limits' }),
    // The sidebar's folder and board-column reads now report a failure through
    // an ErrorNotice (with a Retry button); an absent mock reads as a failure,
    // so answer them so the notice does not compete with the assertions below.
    chatFolders: vi.fn().mockResolvedValue([]),
    tagColumns: vi.fn().mockResolvedValue([]),
    // Same for the settings read behind the sidebar's folder order: unanswered,
    // it fails and the sidebar renders a second `role="alert"` beside the
    // worktree-failure notice the assertions below look up by role.
    kirocrewConfig: vi.fn().mockResolvedValue({}),
    agentResolvedModel: vi.fn().mockResolvedValue({ pinned: false }),
    // The composer's environment chip reads this on mount; unanswered, it
    // fails and renders another `role="alert"`.
    chatSlotEnvironment: vi.fn().mockResolvedValue({ profiles: [] }),
    // The composer's git probe, which decides between the worktree route and
    // the plain new-chat route on the card.
    projectGit: vi.fn().mockResolvedValue({ repo: true, branch: 'main' }),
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
import { api } from '../api/client'

const ITEM = {
  title: 'Add rate limits',
  description: 'The upload endpoint is unbounded.',
  prompt: 'Add a token-bucket limiter to POST /api/upload.',
}

function makeStore(originFolderId?: string) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: 'chat-1', messages: 1, running: false, mode: '', project: '/repo', folder_id: originFolderId, pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot: 'chat-1', messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        slotRunning: false, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: null,
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading: false,
        followups: { 'chat-1': { items: [ITEM], ts: 100 } },
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

async function renderPage(store: ReturnType<typeof makeStore>) {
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
  await waitFor(() => expect(screen.getByText('Add rate limits')).toBeTruthy())
}

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  vi.clearAllMocks()
  ;(api.createWorktree as ReturnType<typeof vi.fn>).mockResolvedValue({ ok: true, path: '/repo-wt-limits', branch: 'followup/add-rate-limits' })
  ;(api.createChatSlot as ReturnType<typeof vi.fn>).mockResolvedValue({ key: 'chat-2', title: 'chat-2', messages: 0, running: false })
  ;(api.chatSlotProject as ReturnType<typeof vi.fn>).mockResolvedValue({ ok: true })
  ;(api.projectGit as ReturnType<typeof vi.fn>).mockResolvedValue({ repo: true, branch: 'main' })
})

describe('ChatPage follow-up worktree orchestration', () => {
  const composer = () => screen.getByLabelText('Message input') as HTMLTextAreaElement

  const sendCalls = () => (api.sendChat as ReturnType<typeof vi.fn>).mock.calls.map(c => [c[0], c[1]])
  /** Settings, "Send follow-ups with one click". Off by default; the dock reads
   *  it when it mounts, so this runs before renderPage. */
  const oneClickSend = () => localStorage.setItem('mc-followup-start-sends', '1')

  it('by default, creates the worktree, scopes the new session, then puts the prompt in its message box', async () => {
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /start in a separate copy/i }))
    // Worktree BEFORE session: a git refusal must not leave an empty session.
    await waitFor(() => expect(api.createWorktree).toHaveBeenCalledWith('/repo', 'followup/add-rate-limits'))
    await waitFor(() => expect(api.chatSlotProject).toHaveBeenCalledWith('chat-2', '/repo-wt-limits'))
    expect((api.createWorktree as ReturnType<typeof vi.fn>).mock.invocationCallOrder[0])
      .toBeLessThan((api.createChatSlot as ReturnType<typeof vi.fn>).mock.invocationCallOrder[0])
    // The prompt lands in the NEW session's composer: seeded into the prefill
    // channel before the switch, then applied (and cleared) by the slot-restore
    // effect when that slot activates. Nothing is sent.
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-2'))
    await waitFor(() => expect(composer().value).toBe(ITEM.prompt))
    expect(sessionStorage.getItem('kirocrew_prefill')).toBeNull()
    expect(api.sendChat).not.toHaveBeenCalled()
  })

  it('keeps pre-filling for a stored value other than the exact on marker', async () => {
    // Only '1' is on. A truthy look-alike, or the field a chat-config blob (and
    // so the agent-writable uiPrefs backup) could carry, must not turn it on.
    localStorage.setItem('mc-followup-start-sends', 'true')
    localStorage.setItem('mc-chat-config', JSON.stringify({ followupStartSends: true }))
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /start in a separate copy/i }))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-2'))
    await waitFor(() => expect(composer().value).toBe(ITEM.prompt))
    expect(api.sendChat).not.toHaveBeenCalled()
  })

  it('with one-click send on, creates the worktree, scopes the new session, then sends it the prompt and stays put', async () => {
    oneClickSend()
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /run in a separate copy/i }))
    // Worktree BEFORE session: a git refusal must not leave an empty session.
    await waitFor(() => expect(api.createWorktree).toHaveBeenCalledWith('/repo', 'followup/add-rate-limits'))
    await waitFor(() => expect(api.chatSlotProject).toHaveBeenCalledWith('chat-2', '/repo-wt-limits'))
    expect((api.createWorktree as ReturnType<typeof vi.fn>).mock.invocationCallOrder[0])
      .toBeLessThan((api.createChatSlot as ReturnType<typeof vi.fn>).mock.invocationCallOrder[0])
    // The prompt is SENT to the new session, once, and lands in no composer.
    await waitFor(() => expect(sendCalls()).toEqual([[ITEM.prompt, 'chat-2']]))
    // The person did not type the prompt, so it goes out as context: `launchOrigin`
    // is `api.sendChat`'s last argument.
    expect((api.sendChat as ReturnType<typeof vi.fn>).mock.calls[0][9]).toBe('software')
    await waitFor(() => expect(store.getState().chat.followups['chat-1']).toBeUndefined())
    expect(composer().value).toBe('')
    expect(sessionStorage.getItem('kirocrew_prefill')).toBeNull()
    // It runs in the background: the user is still on the origin, which keeps
    // its own transcript, and the notice offers the new session.
    expect(store.getState().chat.activeSlot).toBe('chat-1')
    expect((api.chatSlotDetail as ReturnType<typeof vi.fn>).mock.calls.some(c => c[0] === 'chat-2')).toBe(false)
    expect(store.getState().chat.agentSwitchNotice).toEqual({
      message: 'The follow-up is running in a new session on the copy at /repo-wt-limits.',
      openSlot: 'chat-2',
    })
  })

  it('a double-click on Start sends the prompt once', async () => {
    oneClickSend()
    const store = makeStore()
    await renderPage(store)
    const start = screen.getByRole('button', { name: /run in a separate copy/i })
    // Both clicks land before React re-renders the busy state.
    fireEvent.click(start)
    fireEvent.click(start)
    await waitFor(() => expect(store.getState().chat.agentSwitchNotice?.openSlot).toBe('chat-2'))
    expect(store.getState().chat.activeSlot).toBe('chat-1')
    expect(api.createWorktree).toHaveBeenCalledTimes(1)
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    expect(sendCalls()).toEqual([[ITEM.prompt, 'chat-2']])
  })

  it('shows a refused send on the card item and keeps the card', async () => {
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ ok: false, status: 403, json: () => Promise.resolve({ ok: false, error: 'session expired' }) })
    oneClickSend()
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /run in a separate copy/i }))
    await waitFor(() => expect(screen.getByTestId('follow-up-error-0')).toHaveTextContent(/prompt was not sent/i))
    // The empty session goes through the server's discard, which closes it only
    // while it is still empty, never through a plain close.
    expect(api.discardChatSlot).toHaveBeenCalledWith('chat-2')
    expect(api.deleteChatSlot).not.toHaveBeenCalled()
    // One report, on the card: no page notice telling the user to copy and resend by hand.
    expect(screen.queryByText(/Message not sent/)).not.toBeInTheDocument()
    expect(store.getState().chat.activeSlot).toBe('chat-1')
    expect(store.getState().chat.followups['chat-1']).toBeDefined()
    // Nothing pre-filled anywhere: the origin composer stays empty.
    expect(composer().value).toBe('')
    expect(sessionStorage.getItem('kirocrew_prefill')).toBeNull()
  })

  it('inherits the spawning session folder so the worktree session is filed with it (#6347)', async () => {
    // Populate the spawning session's folder on the INPUT so the assertion is
    // not vacuous: chat-1 is filed under 'folder-proj', and the worktree the
    // button opens must be created with that same folder. createChatSlot's
    // folder_id is positional arg index 8
    // (name, agent, model, mode, memory_mode, title, artifact, folder_id, instance_id).
    const store = makeStore('folder-proj')
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /start in a separate copy/i }))
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalled())
    // Locate by stable identity (the create call), not by the value asserted.
    const call = (api.createChatSlot as ReturnType<typeof vi.fn>).mock.calls[0]
    expect(call[7]).toBe('folder-proj')
  })

  it('files the worktree session top-level when the spawning session is unfiled (#6347 fallback)', async () => {
    // Complement of the case above: chat-1 has no folder in the base store, so
    // the new session must NOT be handed a folder — today's top-level behaviour.
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /start in a separate copy/i }))
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalled())
    const call = (api.createChatSlot as ReturnType<typeof vi.fn>).mock.calls[0]
    expect(call[7]).toBeUndefined()
  })

  it('does not activate the new session until scoping has completed', async () => {
    // The new session must not activate until scoping completes: activating
    // immediately would take the composer live while chatSlotProject is still
    // pending, and a turn sent in that window would run in the DEFAULT
    // directory, not the worktree.
    let releaseScope: (() => void) | undefined
    ;(api.chatSlotProject as ReturnType<typeof vi.fn>).mockImplementation(
      () => new Promise<void>(res => { releaseScope = () => res() }),
    )
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /start in a separate copy/i }))
    await waitFor(() => expect(api.chatSlotProject).toHaveBeenCalled())
    // Scoping is still in flight: the ORIGIN session is still active AND the new
    // slot is not published yet, so it cannot be selected from the sidebar and
    // sent to while its CWD is still the default checkout.
    expect(store.getState().chat.activeSlot).toBe('chat-1')
    expect(store.getState().dashboard.slots.map(s => s.key)).not.toContain('chat-2')
    releaseScope?.()
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-2'))
  })

  it('deletes the session it just made when scoping fails, and keeps the card', async () => {
    ;(api.chatSlotProject as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('nope'))
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /start in a separate copy/i }))
    await waitFor(() => expect(api.deleteChatSlot).toHaveBeenCalledWith('chat-2', undefined))
    // The failed session was never published, so no unscoped slot is left behind.
    expect(store.getState().dashboard.slots.map(s => s.key)).not.toContain('chat-2')
    // Nothing sent and nothing pre-filled, and the suggestion survives for a retry.
    expect(api.sendChat).not.toHaveBeenCalled()
    expect(composer().value).toBe('')
    expect(store.getState().chat.followups['chat-1']).toBeDefined()
  })

  it('surfaces a worktree failure without creating a session', async () => {
    ;(api.createWorktree as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('Branch already exists: followup/limits'))
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /start in a separate copy/i }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/Branch already exists/i))
    expect(api.createChatSlot).not.toHaveBeenCalled()
    expect(composer().value).toBe('')
    expect(store.getState().chat.followups['chat-1']).toBeDefined()
  })

  it('in a project that is not a git repo, opens a new chat in the same project and folder without git', async () => {
    ;(api.projectGit as ReturnType<typeof vi.fn>).mockResolvedValue({ repo: false })
    const store = makeStore('folder-proj')
    await renderPage(store)
    fireEvent.click(await screen.findByRole('button', { name: /start in new chat/i }))
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalled())
    // Same folder as the spawning session (positional folder_id, index 7) and
    // the same project directory, scoped before the slot is published.
    expect((api.createChatSlot as ReturnType<typeof vi.fn>).mock.calls[0][7]).toBe('folder-proj')
    await waitFor(() => expect(api.chatSlotProject).toHaveBeenCalledWith('chat-2', '/repo'))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-2'))
    await waitFor(() => expect(composer().value).toBe(ITEM.prompt))
    expect(api.sendChat).not.toHaveBeenCalled()
    expect(api.createWorktree).not.toHaveBeenCalled()
  })

  it('with one-click send on, in a project that is not a git repo, sends the prompt to the new chat', async () => {
    ;(api.projectGit as ReturnType<typeof vi.fn>).mockResolvedValue({ repo: false })
    oneClickSend()
    const store = makeStore('folder-proj')
    await renderPage(store)
    fireEvent.click(await screen.findByRole('button', { name: /run in new chat/i }))
    await waitFor(() => expect(api.chatSlotProject).toHaveBeenCalledWith('chat-2', '/repo'))
    await waitFor(() => expect(store.getState().chat.agentSwitchNotice?.openSlot).toBe('chat-2'))
    expect(store.getState().chat.activeSlot).toBe('chat-1')
    expect(sendCalls()).toEqual([[ITEM.prompt, 'chat-2']])
    expect(composer().value).toBe('')
    expect(api.createWorktree).not.toHaveBeenCalled()
  })

  it('in a project that is not a git repo, keeps the card with an inline error when the chat cannot be opened', async () => {
    ;(api.projectGit as ReturnType<typeof vi.fn>).mockResolvedValue({ repo: false })
    ;(api.chatSlotProject as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('nope'))
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(await screen.findByRole('button', { name: /start in new chat/i }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/the new chat could not be opened/i))
    // createSlot removed the session it could not scope, so nothing is left
    // behind, the origin composer is untouched and the suggestion survives.
    expect(api.deleteChatSlot).toHaveBeenCalledWith('chat-2', undefined)
    expect(store.getState().dashboard.slots.map(s => s.key)).not.toContain('chat-2')
    expect(store.getState().chat.activeSlot).toBe('chat-1')
    expect(composer().value).toBe('')
    expect(store.getState().chat.followups['chat-1']).toBeDefined()
    expect(api.createWorktree).not.toHaveBeenCalled()
    expect(api.sendChat).not.toHaveBeenCalled()
  })

  it('"Add to this session" prefills without touching git', async () => {
    const store = makeStore()
    await renderPage(store)
    fireEvent.click(screen.getByRole('button', { name: /add to this session/i }))
    await waitFor(() => expect(composer().value).toBe(ITEM.prompt))
    expect(api.createWorktree).not.toHaveBeenCalled()
    expect(store.getState().chat.followups['chat-1']).toBeUndefined()
    // Pre-fill only: Add never sends.
    expect(api.sendChat).not.toHaveBeenCalled()
  })

  it('appends to an unsent draft instead of destroying it', async () => {
    // The pending-input path replaces AND persists the draft, so a plain set
    // would discard whatever the user was mid-way through typing.
    const store = makeStore()
    await renderPage(store)
    fireEvent.change(composer(), { target: { value: 'half-written thought' } })
    fireEvent.click(screen.getByRole('button', { name: /add to this session/i }))
    await waitFor(() => expect(composer().value).toContain(ITEM.prompt))
    expect(composer().value).toBe(`half-written thought\n\n${ITEM.prompt}`)
  })

  it('a redaction card pre-fill appends to an unsent draft instead of destroying it', async () => {
    const store = makeStore()
    await renderPage(store)
    fireEvent.change(composer(), { target: { value: 'half-written thought' } })
    act(() => {
      window.dispatchEvent(new CustomEvent('mc:prefill-composer', { detail: { text: 'Please rotate the key.' } }))
    })
    await waitFor(() => expect(composer().value).toContain('Please rotate the key.'))
    expect(composer().value).toBe('half-written thought\n\nPlease rotate the key.')
  })
})
