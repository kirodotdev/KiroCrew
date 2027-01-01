import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { sseToolActivity } from '../../store/chatSlice'
import { relayPaneClosed, relayPaneOpened } from '../../store/instancesSlice'

/* The move-to-background chord in a Bot's own thread. Its pane is not split
 * view's focused pane and its Crew composer has no stop key, so the page answers
 * the chord for the thread, on the terms of its dictation key: while nothing
 * covers the chat. Same api mock shape as MembersPage.copyDoor.test.tsx, plus the
 * thread's background task reads. */
vi.mock('../../api/client', () => ({
  api: {
    members: vi.fn(),
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
    teams: { list: vi.fn(() => Promise.resolve({ teams: [] })) },
    memberThread: vi.fn((slug: string) =>
      Promise.resolve({ slot_key: 'member-' + slug, slug, member: slug, created: true }),
    ),
    memberActivity: vi.fn(() => Promise.resolve({ slug: '', member: '', capped: false, entries: [] })),
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
    webhooks: vi.fn(() => Promise.resolve({ tokens: [] })),
    defaultAgent: vi.fn(() => Promise.resolve({ default_agent: '' })),
    autonudgeList: vi.fn(() => Promise.resolve({ enabled: true, loops: [] })),
    autonudgeForSlot: vi.fn(() => Promise.resolve({ enabled: true, loop: null })),
    monitorForSlot: vi.fn(() => Promise.resolve({ enabled: true, monitor: null })),
    kirocrewAgents: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'kirocrew' })),
    memberProjections: vi.fn(() => Promise.resolve({ asOfSeq: 0, values: {} })),
    memberBriefing: vi.fn(() => Promise.resolve({ slug: '', member: '', supported: true, text: '', updated_ts: null, redacted: false, truncated: false })),
    crewBoard: vi.fn(() => Promise.reject(Object.assign(new Error('no_ledger'), { status: 404 }))),
    crewWorkers: vi.fn(() => Promise.resolve({ workers: [] })),
    // The thread runs on an engine that can move a call.
    backgroundTasks: vi.fn((slot: string) => Promise.resolve({
      slot, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, tasks: [], wake_paused_until: null,
    })),
    backgroundTaskMove: vi.fn(() => Promise.resolve({ outcome: 'moved', task_id: 'j' })),
  },
}))

vi.mock('../../components/ChatPane', () => ({
  default: ({ slotKey }: { slotKey: string }) => <div data-testid="chat-pane-stub">{slotKey}</div>,
}))

import { api } from '../../api/client'
import { useKeyboardShortcuts } from '../../hooks/useKeyboardShortcuts'
import { moveToBackgroundAnswered } from '../../lib/moveToBackgroundShortcut'
import MembersPage from './MembersPage'

const THREAD_OPEN_TIMEOUT_MS = 5000

function row(name: string) {
  return {
    name, slug: name, slot_key: `member-${name}`, running: false, kiro_agent: name,
    workspace: 'default', memory_store: 'default', model: '', source: 'kirocrew', starred: false,
  }
}

/** The page under the app's real keyboard handler. */
function Page() {
  useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() })
  return <MembersPage />
}

const press = () => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'B', code: 'KeyB', altKey: true, shiftKey: true, cancelable: true, bubbles: true }))

/** Open alpha's thread with a shell call running in it. */
async function openThread() {
  vi.mocked(api.members).mockResolvedValue({ members: [row('alpha')] } as never)
  const view = renderWithProviders(<Page />, { route: '/members?member=alpha' })
  // The members list loads, the page opens alpha's thread, then the pane gets its slot.
  await waitFor(() => expect(screen.getByTestId('chat-pane-stub').textContent).toBe('member-alpha'), { timeout: THREAD_OPEN_TIMEOUT_MS })
  act(() => {
    view.store.dispatch(sseToolActivity({ slot: 'member-alpha', tool: 'Running: sleep 300', kind: 'execute', purpose: '', input_preview: 'sleep 300', tool_call_id: 'tc_sleep', is_shell: true }))
  })
  // The thread's slot reads its task list, then the hook registers the chord's answer.
  await waitFor(() => expect(moveToBackgroundAnswered()).toBe(true), { timeout: THREAD_OPEN_TIMEOUT_MS })
  return view
}

beforeEach(() => {
  // Reset, not clear: an answer one test sets never reaches the next.
  vi.resetAllMocks()
  localStorage.clear()
})

describe('MembersPage: the move-to-background chord in a Bot thread', () => {
  it('moves the thread\'s running shell call and says so', async () => {
    const { store } = await openThread()
    await act(async () => { press() })
    expect(vi.mocked(api.backgroundTaskMove).mock.calls).toEqual([['member-alpha', 'tc_sleep']])
    await waitFor(() => expect(store.getState().chat.agentSwitchNotice).toEqual({ message: 'Running tasks moved to the background.' }))
  })

  it('does not answer on a thread whose reopen was refused', async () => {
    await openThread()
    vi.mocked(api.memberThread).mockRejectedValue(new Error('member_slot_conflict'))
    fireEvent.click(screen.getByRole('button', { name: /alpha/i, current: true }))
    await screen.findByTestId('member-thread-error')
    await waitFor(() => expect(moveToBackgroundAnswered()).toBe(false))
  })

  it('does not answer while a remote Crew covers the chat, and answers again once it closes', async () => {
    const { store } = await openThread()
    act(() => { store.dispatch(relayPaneOpened({ id: 'r1', name: 'Team One' })) })
    await waitFor(() => expect(moveToBackgroundAnswered()).toBe(false))
    act(() => { store.dispatch(relayPaneClosed('r1')) })
    await waitFor(() => expect(moveToBackgroundAnswered()).toBe(true))
  })
})
