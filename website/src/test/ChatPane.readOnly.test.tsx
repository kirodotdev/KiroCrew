import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, fireEvent, waitFor, act, within } from '@testing-library/react'
import { afterEach } from 'vitest'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

/* ChatPane's opt-in `readOnly` (a Bot's Working transcript): no composer, held
 * queue, starters or Resume, and a press on any control left in the pane writes
 * nothing to the chat. The pending question card and the tool approval card
 * stay and answer the waiting turn as today, with no chat message. Without the
 * prop the same pane keeps every one of them, so no existing host changes. */

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))

/** Writes the pane made: a write method of the API, or any request that is
 *  not a GET. A readOnly pane must make none. */
const writes = vi.hoisted(() => [] as string[])
vi.mock('../api/client', async () => {
  const { ApiError: RealApiError } = await vi.importActual<typeof import('../api/apiError')>('../api/apiError')
  const write = (name: string) => vi.fn((..._a: unknown[]) => {
    writes.push(name)
    return Promise.resolve({ ok: true, slot: 'x', json: () => Promise.resolve({ ok: true }) })
  })
  return {
    api: {
      chatSlots: vi.fn().mockResolvedValue([]),
      chatSlotDetail: vi.fn(() => Promise.resolve((globalThis as { __detail?: unknown }).__detail)),
      chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
      models: vi.fn().mockResolvedValue([]),
      agents: vi.fn().mockResolvedValue([]),
      agentDetail: vi.fn().mockResolvedValue({}),
      workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
      spawnList: vi.fn().mockResolvedValue({ agents: [] }),
      fileSearch: vi.fn().mockResolvedValue({ root: '/repo', results: [] }),
      screenshot: vi.fn().mockResolvedValue({ path: null }),
      // Every write the pane's controls reach.
      sendChat: write('sendChat'),
      continueSlot: write('continueSlot'),
      uploadFiles: write('uploadFiles'),
      cancelQueued: write('cancelQueued'),
      cancelAllQueued: write('cancelAllQueued'),
      interruptQueued: write('interruptQueued'),
      editQueued: write('editQueued'),
      reorderQueued: write('reorderQueued'),
      submitQuestionAnswer: write('submitQuestionAnswer'),
      dismissQuestion: write('dismissQuestion'),
      stopChat: write('stopChat'),
      // The answers to a waiting turn, which readOnly keeps.
      answerQuestion: write('answerQuestion'),
      approveChatSlot: write('approveChatSlot'),
      decideApproval: write('decideApproval'),
    },
    ApiError: RealApiError,
    SEARCH_MIN_CHARS: 2,
  }
})
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Kiro Crew', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
// Each rendered text says whether its code blocks read as a record (no Run).
vi.mock('../components/MarkdownRenderer', async () => {
  const { useContext } = await import('react')
  const { ReadOnlyCodeCtx } = await import('../components/markdown/contexts')
  function Md({ content }: { content: string }) {
    return <span data-read-only-code={String(useContext(ReadOnlyCodeCtx))}>{content}</span>
  }
  return { default: Md }
})
// The move-to-background chord: which slot the pane hands it (null: none).
const moveShortcut = vi.hoisted(() => ({ slots: [] as (string | null)[] }))
vi.mock('../pages/chat/backgroundTasks/moveAllToBackground', async (orig) => ({
  ...(await orig<typeof import('../pages/chat/backgroundTasks/moveAllToBackground')>()),
  useMoveToBackgroundShortcut: (slot: string | null) => { moveShortcut.slots.push(slot) },
}))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import CrewComposer from '../pages/members/CrewComposer'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import { COMPOSE_SEND_EVENT, type ComposeSendDetail } from '../components/chat/GrillCard'
import { readPaneDraft, writePaneDraft } from '../utils/chatPaneDrafts'
import { formatToken } from '../utils/pasteTokens'

let SLOT = 'member-radar-ro-0'
let seq = 0
type Row = { role: string; content: string; ts: string; cls?: string; meta?: Record<string, unknown> }
const row = (n: number, role: string, content: string, extra: Partial<Row> = {}): Row => ({
  role, content, ts: `2026-12-21T09:00:${String(n).padStart(2, '0')}Z`, cls: '', ...extra,
})
const THROTTLED = 'Bedrock is throttling requests. Try: (1) wait a few seconds and retry, or (2) switch to a different model in the picker (e.g. sonnet).'
const QUESTIONS = [{ question: 'Which color?', header: 'COLOR', options: [{ label: 'Teal' }, { label: 'Amber' }] }]
const STARTERS = ['Summarize my inbox']

function renderPane(rows: Row[], { readOnly, focused, parkQuoteOnUnmount }: { readOnly?: boolean; focused?: boolean; parkQuoteOnUnmount?: boolean } = {}) {
  ;(globalThis as { __detail?: unknown }).__detail = { messages: rows, running: false, has_more: false, total: rows.length }
  const chat = chatReducer(undefined, { type: '@@init' })
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      chat: { ...chat, pendingQuestions: { [SLOT]: { slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS } } },
      dashboard: {
        status: null, connected: true,
        slots: [{ key: SLOT, messages: rows.length, running: false, mode: 'member', pending_approval: rows.some(r => r.role === 'permission'), waiting_for_input: false, last_activity_ts: undefined }],
        slotsLoaded: true,
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatPane
              slotKey={SLOT}
              frameless
              agentLocked
              composerInput={CrewComposer}
              crewmate={{ name: 'Radar', starters: STARTERS }}
              focused={focused}
              parkQuoteOnUnmount={parkQuoteOnUnmount}
              {...(readOnly ? { readOnly: true, readOnlyFooter: <div data-testid="ro-footer">read only</div> } : {})}
            />
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>,
  )
}

/** What answers a waiting turn: allowed in readOnly, as today. */
const ANSWERS = new Set(['answerQuestion', 'approveChatSlot', 'decideApproval'])
const PERMISSION = row(5, 'permission', 'Running: ls /tmp', { meta: {
  approval_id: 'ap-1', mid: 'mid-1', request_id: 'req-1', tool_input: '{"command":"ls /tmp"}', tool_title: 'Running: ls /tmp',
  full_command: 'ls /tmp', base_command: 'ls', tool_call_id: 'tc-1',
} })
const ERRORED = [row(0, 'user', 'Check the build'), row(1, 'assistant', 'On it.'), row(2, 'user', 'Status?'), row(3, 'error', THROTTLED, { cls: 'msg msg-err' })]
const HELD = row(4, 'queued', 'Then deploy', { cls: 'msg msg-queued', meta: { queueId: 'q-1', held: true } })

beforeEach(() => {
  writes.length = 0
  SLOT = `member-radar-ro-${++seq}`
  // Any request the pane sends itself: a non-GET one is a write.
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const method = (init?.method ?? (input instanceof Request ? input.method : 'GET')).toUpperCase()
    if (method !== 'GET') writes.push(`${method} ${String(input instanceof Request ? input.url : input)}`)
    return Promise.resolve(new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }))
  }))
})

afterEach(() => { vi.unstubAllGlobals() })

/** Press every control in the pane: click, Enter and Space on each. */
async function pressEverything(root: HTMLElement) {
  const controls = Array.from(root.querySelectorAll<HTMLElement>('button, [role="button"], [role="menuitem"], [role="option"], input, textarea'))
  for (const el of controls) {
    await act(async () => {
      fireEvent.pointerDown(el)
      fireEvent.click(el)
      fireEvent.keyDown(el, { key: 'Enter' })
      fireEvent.keyDown(el, { key: ' ' })
    })
  }
  return controls.length
}

describe('ChatPane readOnly', () => {
  it('draws no composer, held queue, starters or Resume, only its footer', async () => {
    const view = renderPane([...ERRORED, HELD], { readOnly: true })
    await view.findByTestId('error-card')
    expect(view.getByTestId('ro-footer')).toBeInTheDocument()
    expect(view.container.querySelectorAll('textarea')).toHaveLength(0)
    expect(view.queryByTestId('composer-continue')).toBeNull()
    expect(view.queryByTestId('error-card-continue')).toBeNull()
    // The held entry waits in the queue stack only outside readOnly.
    expect(view.queryByText('Then deploy')).toBeNull()
  })

  it('an empty chat offers no conversation starter', async () => {
    // A row the read paints proves the page loaded; it is a held queue entry,
    // so the transcript itself is still empty and starters would stand.
    // The question card draws once the page has loaded: the positive signal.
    const view = renderPane([], { readOnly: true })
    await view.findByText('Which color?')
    await waitFor(() => expect(api.chatSlotDetail).toHaveBeenCalled())
    expect(view.queryByRole('group', { name: 'Conversation starters' })).toBeNull()
  })

  it('no press on any control left in the pane writes to the chat', async () => {
    const view = renderPane([...ERRORED, HELD, PERMISSION], { readOnly: true })
    await view.findByTestId('approval-title')
    const pressed = await pressEverything(view.container)
    expect(pressed).toBeGreaterThan(0)
    expect(writes.filter(w => !ANSWERS.has(w))).toEqual([])
  })

  it('keeps the tool approval card, and Allow once answers the turn with no chat message', async () => {
    const view = renderPane([...ERRORED, PERMISSION], { readOnly: true })
    expect(await view.findByTestId('approval-title')).toBeInTheDocument()
    fireEvent.click(view.getByRole('button', { name: 'Allow once' }))
    await waitFor(() => expect(writes.some(w => w === 'approveChatSlot' || w === 'decideApproval')).toBe(true))
    expect(writes).not.toContain('sendChat')
  })

  it('keeps the question card, and its answer resolves the wait with no chat message', async () => {
    const view = renderPane(ERRORED, { readOnly: true })
    await view.findByText('Which color?')
    fireEvent.click(view.getByText('Teal'))
    const submit = view.getAllByRole('button').find(b => /submit|send|answer/i.test(b.textContent ?? ''))
    expect(submit).toBeTruthy()
    fireEvent.click(submit!)
    await waitFor(() => expect(writes).toContain('answerQuestion'))
    expect(writes).not.toContain('sendChat')
  })
})

describe('ChatPane readOnly, move to background', () => {
  it('a focused read-only pane registers no move-to-background chord', async () => {
    moveShortcut.slots = []
    const view = renderPane(ERRORED, { readOnly: true, focused: true })
    await view.findByTestId('error-card')
    expect(moveShortcut.slots.length).toBeGreaterThan(0)
    expect(moveShortcut.slots.every(s => s === null)).toBe(true)
  })

  it('the same focused pane without readOnly registers its slot', async () => {
    moveShortcut.slots = []
    const view = renderPane(ERRORED, { focused: true })
    await view.findByTestId('error-card')
    expect(moveShortcut.slots).toContain(SLOT)
  })
})

describe('ChatPane readOnly, code blocks', () => {
  it('reads every message\'s code as a record: Copy, no Run in terminal', async () => {
    const view = renderPane(ERRORED, { readOnly: true })
    const reply = await view.findByText('On it.')
    expect(reply).toHaveAttribute('data-read-only-code', 'true')
  })

  it('leaves code runnable without readOnly', async () => {
    const view = renderPane(ERRORED)
    const reply = await view.findByText('On it.')
    expect(reply).toHaveAttribute('data-read-only-code', 'false')
  })
})

describe('ChatPane readOnly, cards that post', () => {
  it('refuses a card\'s compose-send (a Grill card, the MCP sign-in notice): nothing goes out', async () => {
    const view = renderPane(ERRORED, { readOnly: true })
    await view.findByTestId('error-card')
    const onOutcome = vi.fn()
    const detail: ComposeSendDetail = { text: 'Start', slot: SLOT, result: null, onOutcome }
    await act(async () => { window.dispatchEvent(new CustomEvent(COMPOSE_SEND_EVENT, { detail })) })
    expect(onOutcome).toHaveBeenCalledWith('refused')
    expect(writes).not.toContain('sendChat')
  })

  it('a file dropped on the pane uploads nothing, shows no overlay, and is not opened by the browser', async () => {
    const view = renderPane(ERRORED, { readOnly: true })
    await view.findByTestId('error-card')
    const root = view.container.querySelector('[data-chat-scope]') as HTMLElement
    const file = new File(['x'], 'notes.txt', { type: 'text/plain' })
    const dataTransfer = { files: [file], items: [{ kind: 'file', type: 'text/plain', getAsFile: () => file }], types: ['Files'] }
    fireEvent.dragEnter(root, { dataTransfer })
    const over = fireEvent.dragOver(root, { dataTransfer })
    expect(view.queryByTestId('chat-drop-overlay')).toBeNull()
    const dropped = fireEvent.drop(root, { dataTransfer })
    // preventDefault ran: fireEvent returns false once the default is cancelled.
    expect(over).toBe(false)
    expect(dropped).toBe(false)
    await act(async () => {})
    expect(writes).not.toContain('uploadFiles')
  })

  it('keeps an answer whose wait had ended on screen, there being no composer', async () => {
    vi.spyOn(api, 'answerQuestion').mockRejectedValueOnce(new ApiError(404, 'gone', ''))
    const view = renderPane(ERRORED, { readOnly: true })
    await view.findByText('Which color?')
    fireEvent.click(view.getByText('Teal'))
    const submit = view.getAllByRole('button').find(b => /submit|send|answer/i.test(b.textContent ?? ''))
    fireEvent.click(submit!)
    const kept = await view.findByTestId('chat-pane-read-only-kept-answer')
    expect(kept).toHaveTextContent('Teal')
    // An unsent draft, not a failure: announced politely, never as an alert.
    expect(kept.closest('[role="alert"]')).toBeNull()
    expect(kept).toHaveAttribute('role', 'status')
    expect(writes).not.toContain('sendChat')
    // Back to messages unmounts the pane; the answer is still there on return.
    view.unmount()
    const again = renderPane(ERRORED, { readOnly: true })
    expect(await again.findByTestId('chat-pane-read-only-kept-answer')).toHaveTextContent('Teal')
    fireEvent.click(within(again.getByTestId('chat-pane-read-only-kept-answer')).getByRole('button'))
    expect(again.queryByTestId('chat-pane-read-only-kept-answer')).toBeNull()
  })

  it('shows a kept draft\'s collapsed paste as the pasted text, not its token', async () => {
    const block = { id: 'p-ro-1', seq: 1, lines: 3, content: 'line one\nline two\nline three' }
    writePaneDraft(SLOT, { text: `see ${formatToken(block)}`, files: [], pastes: [block] })
    const view = renderPane(ERRORED, { readOnly: true })
    const kept = await view.findByTestId('chat-pane-read-only-kept-answer')
    expect(kept).toHaveTextContent('line one line two line three')
    expect(kept.textContent).not.toContain('Paste #1')
  })

  it('lists a kept draft\'s attached files, which no composer here shows', async () => {
    writePaneDraft(SLOT, { text: '', files: ['/w/shot.png'], pastes: [] })
    const view = renderPane(ERRORED, { readOnly: true })
    expect(await view.findByTestId('chat-pane-read-only-kept-answer')).toHaveTextContent('/w/shot.png')
  })
})

describe('ChatPane parkQuoteOnUnmount (the Bot page\'s fallback chat, swapped out by Retry or Ask the agent)', () => {
  async function stageQuoteThenUnmount(parkQuoteOnUnmount?: boolean) {
    writePaneDraft(SLOT, { text: '', files: [], pastes: [] })
    const view = renderPane(ERRORED, { parkQuoteOnUnmount })
    await view.findByText('On it.')
    fireEvent.click(view.getAllByTestId('quote-message')[0])
    await waitFor(() => expect(view.container.textContent).toContain('On it.'))
    view.unmount()
    return readPaneDraft(SLOT).text
  }

  it('parks a staged quote with the slot\'s draft as quoted text', async () => {
    expect(await stageQuoteThenUnmount(true)).toMatch(/^> /)
  })

  it('leaves every other pane as today: the stage goes with the pane', async () => {
    expect(await stageQuoteThenUnmount()).toBe('')
  })
})

describe('ChatPane without readOnly (every existing host)', () => {
  it('keeps its composer and question card, and Resume still writes', async () => {
    const view = renderPane(ERRORED)
    await view.findByTestId('error-card')
    expect(view.container.querySelectorAll('textarea').length).toBeGreaterThan(0)
    expect(view.queryByTestId('ro-footer')).toBeNull()
    expect(view.getByText('Which color?')).toBeInTheDocument()
    fireEvent.click(await view.findByTestId('error-card-continue'))
    await waitFor(() => expect(writes).toContain('continueSlot'))
  })

  it('keeps its held queue entry', async () => {
    const view = renderPane([...ERRORED, HELD])
    expect(await view.findByText('Then deploy')).toBeInTheDocument()
  })

  it('an empty chat still offers its conversation starters', async () => {
    const view = renderPane([])
    expect(await view.findByRole('group', { name: 'Conversation starters' })).toBeInTheDocument()
  })
})
