/* MembersPage: a Bot's running background tasks outside its chat: the count under
 * the Bot's name, the count on the side panel's Sessions chip, the rows in the
 * Sessions list, and a Stop that failed after the list was closed. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { resetSidePanelCase } from '../../test/MembersPageSidePanelSetup'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { sseConnected, sseSlots } from '../../store/dashboardSlice'
import { api } from '../../api/client'
import type { BackgroundTask } from '../../api/client/backgroundTasks'
import { PANE_READY, PANEL_OPEN_KEY, renderPage, rosterRow, row } from '../../test/MembersPageTestUtils'
import { backgroundTasksKey } from '../chat/backgroundTasks/backgroundTasksData'

const SLOT = 'member-oncall'
const CHIP = 'side-panel-leading-tab-crew-sessions'

function task(id: string, over: Partial<BackgroundTask> = {}): BackgroundTask {
  return {
    id, slot: SLOT, backend: 'kas', kind: 'shell', description: `Task ${id}`, status: 'running', stop_reason: null,
    started_at: '2026-12-20T19:00:00Z', ended_at: null, duration_ms: null, exit_code: null, tool_call_id: null,
    can_cancel: true, can_read_output: true, updated_at: '', ...over,
  }
}

const list = (tasks: BackgroundTask[]) => ({
  slot: SLOT, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, tasks, wake_paused_until: null,
})

/** Open the Bot's thread with *tasks* in its list. */
async function openBot(tasks: BackgroundTask[], others: ReturnType<typeof row>[] = []) {
  vi.mocked(api.backgroundTasks).mockResolvedValue(list(tasks))
  const view = await renderPage([row({ bound: true, slot_key: SLOT }), ...others])
  fireEvent.click(await rosterRow('oncall'))
  await screen.findByTestId('chat-pane-stub', undefined, PANE_READY)
  return view
}

const pill = () => screen.getByTestId('member-pill-activity').textContent

beforeEach(() => {
  resetSidePanelCase()
  Object.assign(api, { backgroundTasks: vi.fn(), backgroundTaskCancel: vi.fn(() => Promise.resolve({ ok: true })) })
  // A case may refuse the thread open; `renderPage` sets each case's own answer.
  vi.mocked(api.memberThread).mockReset()
})

describe('MembersPage: a Bot\'s running background tasks', () => {
  it('the line under the name counts them while the Bot rests, and the Bot\'s own turn wins', async () => {
    const { store } = await openBot([task('a'), task('b'), task('c', { status: 'completed', ended_at: '2026-12-20T19:01:00Z', can_cancel: false })])
    await waitFor(() => expect(pill()).toBe('2 tasks running'))
    act(() => { store.dispatch(sseSlots([{ key: SLOT, mode: 'member', running: true, messages: 1 }] as never)) })
    expect(pill()).toBe('Working')
  })

  it('the Sessions chip counts running sessions and tasks, and a session waiting on the person wins', async () => {
    const { store } = await openBot([task('a'), task('b')])
    const thread = { key: SLOT, mode: 'member', running: false, messages: 1 }
    const worker = { key: 'chat-w1', mode: '', running: true, messages: 1, mate_root: SLOT }
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseSlots([thread, worker] as never)) })
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Sessions' })).toHaveAccessibleDescription('3 running'))
    expect(screen.getByTestId(CHIP)).toHaveAccessibleName('Sessions')
    act(() => { store.dispatch(sseSlots([thread, { ...worker, pending_approval: true }] as never)) })
    expect(screen.getByTestId(`${CHIP}-badge`).textContent).toBe('1')
    expect(screen.getByTestId(CHIP)).toHaveAccessibleDescription('1')
  })

  it('lists them with Stop, and withholds both on a thread whose reopen was refused', async () => {
    await openBot([task('a')])
    fireEvent.click(await screen.findByTestId(CHIP))
    expect(await screen.findByTestId('bot-task-row')).toHaveTextContent('Task a')
    vi.mocked(api.memberThread).mockRejectedValue(new Error('member_slot_conflict'))
    fireEvent.click(await rosterRow('oncall'))
    await screen.findByTestId('member-thread-error', undefined, PANE_READY)
    expect(screen.queryByTestId('bot-task-row')).toBeNull()
  })

  it('says a Stop that failed after the Profile card closed above the chat', async () => {
    localStorage.setItem(PANEL_OPEN_KEY, '0')
    await openBot([task('a')])
    let answer: (v: unknown) => void = () => {}
    Object.assign(api, { backgroundTaskCancel: vi.fn(() => new Promise(r => { answer = r })) })
    fireEvent.click(await screen.findByTestId('member-identity-pill'))
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    await waitFor(() => expect(api.backgroundTaskCancel).toHaveBeenCalledWith(SLOT, 'a'))
    fireEvent.click(screen.getByTestId('crew-profile-close'))
    await waitFor(() => expect(screen.queryByTestId('bot-task-row')).toBeNull())
    await act(async () => { answer({ timed_out: true }) })
    expect(await screen.findByTestId('member-panel-action-error')).toHaveTextContent('Couldn\'t stop "Task a"')
  })

  it.each(['profile', 'panel'] as const)('drops a late Stop failure after switching Bots from the %s', async host => {
    if (host === 'profile') localStorage.setItem(PANEL_OPEN_KEY, '0')
    const { queryClient } = await openBot([task('a')], [row({ name: 'scout', slug: 'scout', bound: true, slot_key: 'member-scout' })])
    let answer: (v: unknown) => void = () => {}
    Object.assign(api, { backgroundTaskCancel: vi.fn(() => new Promise(r => { answer = r })) })
    fireEvent.click(await screen.findByTestId(host === 'profile' ? 'member-identity-pill' : CHIP))
    fireEvent.click(await screen.findByRole('button', { name: 'Stop Task a' }))
    await waitFor(() => expect(api.backgroundTaskCancel).toHaveBeenCalledWith(SLOT, 'a'))
    fireEvent.click(await rosterRow('scout'))
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-scout'), PANE_READY)
    await act(async () => { answer({ timed_out: true }) })
    // An absent notice is meaningful only after the Stop request has settled.
    await waitFor(() => expect(queryClient.isMutating()).toBe(0))
    expect(screen.queryByTestId('member-panel-action-error')).toBeNull()
  })

  it('a task that ends leaves the list and the counts', async () => {
    const { queryClient } = await openBot([task('a')]) as unknown as { queryClient: import('@tanstack/react-query').QueryClient }
    fireEvent.click(await screen.findByTestId(CHIP))
    await screen.findByTestId('bot-task-row')
    act(() => { queryClient.setQueryData(backgroundTasksKey(SLOT), list([task('a', { status: 'completed', ended_at: '2026-12-20T19:01:00Z', can_cancel: false })])) })
    await waitFor(() => expect(screen.queryByTestId('bot-task-row')).toBeNull())
    expect(screen.queryByTestId(`${CHIP}-badge`)).toBeNull()
  })
})
