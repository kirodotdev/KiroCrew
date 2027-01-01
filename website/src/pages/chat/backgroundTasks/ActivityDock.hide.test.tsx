import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider, onlineManager } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import chatReducer, { openActivityPanel, setActiveSlot } from '../../../store/chatSlice'
import dashboardReducer from '../../../store/dashboardSlice'
import notificationsReducer from '../../../store/notificationsSlice'

vi.mock('../../../api/client', () => ({
  api: {
    backgroundTasks: vi.fn(),
    backgroundTaskCancel: vi.fn().mockResolvedValue({ results: [] }),
    backgroundTaskCancelAll: vi.fn().mockResolvedValue({ results: [] }),
    stopChatSlot: vi.fn().mockResolvedValue({}),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
  },
}))

import { api } from '../../../api/client'
import { __resetFocusMode, setFocusModeEnabled } from '../../../hooks/useFocusMode'
import ActivityDock from './ActivityDock'
import BackgroundTasksPanel from './BackgroundTasksPanel'
import { applyBackgroundTaskMessage, clearWakeTurn } from './backgroundTasksData'
import { dockHiddenKey } from './dockHidden'

const SLOT = 'chat-1'
const OTHER = 'chat-2'

function rec(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'toolu_1', slot: SLOT, backend: 'kas', kind: 'shell', description: 'Run a 90-second job', status: 'running',
    stop_reason: null, started_at: '2026-12-16T10:07:00Z', ended_at: null, duration_ms: null, exit_code: null,
    tool_call_id: 'toolu_1', can_cancel: true, can_read_output: true, updated_at: '', ...over,
  }
}

function list(tasks: Record<string, unknown>[], slot = SLOT) {
  return { slot, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, tasks, wake_paused_until: null }
}

function mount(slot: string, client = new QueryClient(), messages: unknown[] = [], showTasks = true, withPanel = false) {
  const chat = { ...chatReducer(undefined, setActiveSlot(slot)), messages: messages as never }
  const store = configureStore({ reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer }, preloadedState: { chat } })
  const ui = (s: string, showTasks = true) => (
    <QueryClientProvider client={client}>
      <Provider store={store}><ActivityDock slot={s} showSubagents showTasks={showTasks} />{withPanel && <BackgroundTasksPanel slot={s} />}</Provider>
    </QueryClientProvider>
  )
  const r = render(ui(slot, showTasks))
  return { ...r, client, store, switchTo: (s: string, showTasks = true) => r.rerender(ui(s, showTasks)) }
}

const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0) })
const section = () => screen.queryByTestId('background-tasks-section')

describe('ActivityDock hide', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: false })
    vi.setSystemTime(new Date('2026-12-16T10:10:00Z'))
    vi.mocked(api.backgroundTasks).mockReset()
    vi.mocked(api.backgroundTaskCancel).mockReset().mockResolvedValue({ results: [] })
    vi.mocked(api.backgroundTaskCancelAll).mockReset().mockResolvedValue({ results: [] })
    localStorage.clear()
  })
  afterEach(() => {
    vi.useRealTimers()
    localStorage.clear()
    clearWakeTurn(SLOT)
    __resetFocusMode()
  })

  it('hides the bar for this chat and stops no task', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const { container } = mount(SLOT)
    await flush()
    const hide = screen.getByTestId('background-tasks-hide')
    expect(hide.getAttribute('aria-label')).toBe('Hide the background tasks bar')
    expect(hide.getAttribute('title')).toContain('stay in the side panel')
    // Named in words, not a bare icon: it reads as hiding, not stopping.
    expect(hide.textContent).toContain('Hide')
    fireEvent.click(hide)
    await flush()
    expect(section()).toBeNull()
    // The pane holds nothing else, so it hides too.
    expect((container.firstElementChild as HTMLElement).classList.contains('hidden')).toBe(true)
    expect(api.backgroundTaskCancel).not.toHaveBeenCalled()
    expect(JSON.parse(localStorage.getItem(dockHiddenKey(SLOT))!)).toEqual(['toolu_1'])
  })

  it('keeps the header row to two buttons and puts Hide on the rows\' own line', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(SLOT)
    await flush()
    const header = screen.getByTestId('background-tasks-toggle').parentElement as HTMLElement
    // The title disclosure and Stop all, nothing else.
    expect(header.querySelectorAll('button')).toHaveLength(2)
    expect(header.contains(screen.getByTestId('background-tasks-stop-all'))).toBe(true)
    expect(header.contains(screen.getByTestId('background-tasks-hide'))).toBe(false)
    // Its own line holds All tasks and Hide.
    expect(screen.getByTestId('background-tasks-hide').parentElement!.querySelectorAll('button')).toHaveLength(2)
  })

  it('puts Hide in the header as its icon once nothing is left to stop, so a collapsed bar of ended tasks can be put away', async () => {
    localStorage.setItem('mc.backgroundTasksDock.collapsed', '1')
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false })]))
    mount(SLOT)
    await flush()
    expect(screen.getByTestId('background-tasks-collapsed-line')).toBeTruthy()
    const header = screen.getByTestId('background-tasks-toggle').parentElement as HTMLElement
    const hide = screen.getByTestId('background-tasks-hide')
    // The title disclosure and Hide, nothing else; one Hide in the whole bar.
    expect(header.querySelectorAll('button')).toHaveLength(2)
    expect(header.contains(hide)).toBe(true)
    expect(screen.getAllByTestId('background-tasks-hide')).toHaveLength(1)
    // Its icon alone (the owner's call), still named for screen readers and on hover.
    expect(hide.textContent).toBe('')
    expect(hide.querySelector('svg')).not.toBeNull()
    expect(hide.getAttribute('aria-label')).toBe('Hide the background tasks bar')
    expect(hide.getAttribute('title')).toContain('stay in the side panel')
    fireEvent.click(hide)
    await flush()
    expect(section()).toBeNull()
    expect(api.backgroundTaskCancel).not.toHaveBeenCalled()
    expect(api.backgroundTaskCancelAll).not.toHaveBeenCalled()
    expect(JSON.parse(localStorage.getItem(dockHiddenKey(SLOT))!)).toEqual(['toolu_1'])
  })

  it('expanded with every task ended, keeps All tasks on the rows\' line and Hide in the header only', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false })]))
    mount(SLOT)
    await flush()
    const header = screen.getByTestId('background-tasks-toggle').parentElement as HTMLElement
    expect(screen.getAllByTestId('background-tasks-hide')).toHaveLength(1)
    expect(header.contains(screen.getByTestId('background-tasks-hide'))).toBe(true)
    expect(header.contains(screen.getByTestId('background-tasks-all'))).toBe(false)
  })

  it('keeps Hide off the header while a task runs that cannot be stopped', async () => {
    // A Claude shell task: running, no cancel, so no Stop all either.
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ can_cancel: false })]))
    mount(SLOT)
    await flush()
    const header = screen.getByTestId('background-tasks-toggle').parentElement as HTMLElement
    expect(screen.queryByTestId('background-tasks-stop-all')).toBeNull()
    expect(header.contains(screen.getByTestId('background-tasks-hide'))).toBe(false)
  })

  it('keeps focus on Hide when the last task ends and Hide moves to the header', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const { client } = mount(SLOT)
    await flush()
    act(() => { screen.getByTestId('background-tasks-hide').focus() })
    act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false }) }) })
    await flush()
    const header = screen.getByTestId('background-tasks-toggle').parentElement as HTMLElement
    const hide = screen.getByTestId('background-tasks-hide')
    expect(header.contains(hide)).toBe(true)
    expect(document.activeElement).toBe(hide)
  })

  it('does not take focus when Hide moves while it did not hold it', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const { client } = mount(SLOT)
    await flush()
    act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false }) }) })
    await flush()
    expect(document.activeElement).toBe(document.body)
  })

  it('does not take focus from the composer when the bar comes back after Hide', async () => {
    const done = rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false })
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([done]))
    const { client } = mount(SLOT)
    await flush()
    const composer = document.body.appendChild(document.createElement('textarea'))
    try {
      const hide = screen.getByTestId('background-tasks-hide')
      act(() => { hide.focus() })
      fireEvent.click(hide)
      await flush()
      expect(section()).toBeNull()
      act(() => { composer.focus() })
      // A new task brings the bar back with Hide under the rows; it then ends.
      act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ id: 'toolu_2', tool_call_id: 'toolu_2', can_cancel: false }) }) })
      await flush()
      expect(section()).not.toBeNull()
      act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ id: 'toolu_2', tool_call_id: 'toolu_2', status: 'completed', ended_at: '2026-12-16T10:09:50Z', exit_code: 0, can_cancel: false }) }) })
      await flush()
      expect(document.activeElement).toBe(composer)
    } finally {
      composer.remove()
    }
  })

  it('does not take focus from the composer when a collapsed bar loses its Hide and gets it back', async () => {
    localStorage.setItem('mc.backgroundTasksDock.collapsed', '1')
    const done = rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false })
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([done]))
    const { client } = mount(SLOT)
    await flush()
    const composer = document.body.appendChild(document.createElement('textarea'))
    try {
      act(() => { screen.getByTestId('background-tasks-hide').focus() })
      // A new task starts: the collapsed bar draws no Hide at all.
      act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ id: 'toolu_2', tool_call_id: 'toolu_2', can_cancel: false }) }) })
      await flush()
      expect(screen.queryByTestId('background-tasks-hide')).toBeNull()
      act(() => { composer.focus() })
      act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ id: 'toolu_2', tool_call_id: 'toolu_2', status: 'completed', ended_at: '2026-12-16T10:09:50Z', exit_code: 0, can_cancel: false }) }) })
      await flush()
      expect(screen.getByTestId('background-tasks-hide')).toBeTruthy()
      expect(document.activeElement).toBe(composer)
    } finally {
      composer.remove()
    }
  })

  it('Show in chat in the side panel undoes Hide, and shows only while the bar is hidden', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const { store } = mount(SLOT, new QueryClient(), [], true, true)
    await flush()
    act(() => { store.dispatch(openActivityPanel()) })
    expect(screen.queryByTestId('background-tasks-show-in-chat')).toBeNull()
    fireEvent.click(screen.getByTestId('background-tasks-hide'))
    await flush()
    expect(section()).toBeNull()
    const show = screen.getByTestId('background-tasks-show-in-chat')
    expect(show.textContent).toContain('Show in chat')
    fireEvent.click(show)
    await flush()
    expect(section()).not.toBeNull()
    expect(localStorage.getItem(dockHiddenKey(SLOT))).toBeNull()
    expect(screen.queryByTestId('background-tasks-show-in-chat')).toBeNull()
    // The panel closes, so the composer shows the bar at once.
    expect(store.getState().chat.activityOpen).toBe(false)
  })

  it('Show in chat also closes the host\'s own panel, which the store does not reach', async () => {
    localStorage.setItem(dockHiddenKey(SLOT), JSON.stringify(['toolu_1']))
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const onClose = vi.fn()
    const client = new QueryClient()
    const store = configureStore({ reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer }, preloadedState: { chat: chatReducer(undefined, setActiveSlot(SLOT)) } })
    render(<QueryClientProvider client={client}><Provider store={store}><BackgroundTasksPanel slot={SLOT} onClose={onClose} /></Provider></QueryClientProvider>)
    await flush()
    act(() => { store.dispatch(openActivityPanel()) })
    fireEvent.click(screen.getByTestId('background-tasks-show-in-chat'))
    expect(onClose).toHaveBeenCalledTimes(1)
    // The host's close alone: the chat page's own close toggles the store's flag,
    // so closing it here as well would reopen the panel.
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it('offers no Show in chat on a page whose chat draws no bar', async () => {
    localStorage.setItem(dockHiddenKey(SLOT), JSON.stringify(['toolu_1']))
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const store = configureStore({ reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer }, preloadedState: { chat: chatReducer(undefined, setActiveSlot(SLOT)) } })
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><BackgroundTasksPanel slot={SLOT} hasBar={false} /></Provider></QueryClientProvider>)
    await flush()
    expect(screen.getByTestId('background-task-card')).toBeTruthy()
    expect(screen.queryByTestId('background-tasks-show-in-chat')).toBeNull()
  })

  it('offers no Show in chat in Focus mode, where it could not bring the bar back, and offers it again after', async () => {
    localStorage.setItem(dockHiddenKey(SLOT), JSON.stringify(['toolu_1']))
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(SLOT, new QueryClient(), [], true, true)
    await flush()
    expect(screen.getByTestId('background-tasks-show-in-chat')).toBeTruthy()
    act(() => { setFocusModeEnabled(true) })
    expect(screen.queryByTestId('background-tasks-show-in-chat')).toBeNull()
    act(() => { setFocusModeEnabled(false) })
    expect(screen.getByTestId('background-tasks-show-in-chat')).toBeTruthy()
  })

  it('offers no Show in chat when the bar would list no task once shown', async () => {
    localStorage.setItem(dockHiddenKey(SLOT), JSON.stringify(['toolu_1']))
    // Ended over ten minutes ago: the bar would come back empty.
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ status: 'completed', ended_at: '2026-12-16T09:50:00Z', exit_code: 0, can_cancel: false })]))
    mount(SLOT, new QueryClient(), [], true, true)
    await flush()
    expect(screen.getByTestId('background-tasks-panel')).toBeTruthy()
    expect(screen.queryByTestId('background-tasks-show-in-chat')).toBeNull()
  })

  it('offers Retry in the side panel when a refresh fails while the bar is hidden', async () => {
    localStorage.setItem(dockHiddenKey(SLOT), JSON.stringify(['toolu_1']))
    vi.mocked(api.backgroundTasks).mockResolvedValueOnce(list([rec()])).mockRejectedValueOnce(new Error('HTTP 500')).mockResolvedValue(list([rec()]))
    const { client } = mount(SLOT, new QueryClient(), [], true, true)
    await flush()
    await act(async () => { await client.refetchQueries(); await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByTestId('background-tasks-refresh-error')).toBeTruthy()
    fireEvent.click(screen.getByTestId('background-tasks-refresh-retry'))
    await flush()
    expect(screen.queryByTestId('background-tasks-refresh-error')).toBeNull()
  })

  it('shows the bar again when another tab clears the hidden state', async () => {
    localStorage.setItem(dockHiddenKey(SLOT), JSON.stringify(['toolu_1']))
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(SLOT)
    await flush()
    expect(section()).toBeNull()
    localStorage.removeItem(dockHiddenKey(SLOT))
    act(() => { window.dispatchEvent(new StorageEvent('storage', { key: dockHiddenKey(SLOT) })) })
    await flush()
    expect(section()).not.toBeNull()
  })

  it('keeps the bar shown when the hidden state cannot be saved', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(SLOT)
    await flush()
    const full = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError') })
    try {
      fireEvent.click(screen.getByTestId('background-tasks-hide'))
      await flush()
    } finally {
      full.mockRestore()
    }
    expect(section()).not.toBeNull()
  })

  it('stays hidden after a reload, for that chat only', async () => {
    vi.mocked(api.backgroundTasks).mockImplementation(async (slot: string) => list([rec({ slot })], slot))
    const first = mount(SLOT)
    await flush()
    fireEvent.click(screen.getByTestId('background-tasks-hide'))
    await flush()
    first.unmount()
    // A reload: a new mount reads the saved state.
    const again = mount(SLOT)
    await flush()
    expect(section()).toBeNull()
    // Another chat keeps its bar.
    again.switchTo(OTHER)
    await flush()
    expect(section()).not.toBeNull()
    again.switchTo(SLOT)
    await flush()
    expect(section()).toBeNull()
  })

  it('comes back when a new task starts, and stays shown', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const { client } = mount(SLOT)
    await flush()
    fireEvent.click(screen.getByTestId('background-tasks-hide'))
    await flush()
    expect(section()).toBeNull()
    act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ id: 'toolu_2', tool_call_id: 'toolu_2', description: 'second job' }) }) })
    await flush()
    expect(section()).not.toBeNull()
    expect(localStorage.getItem(dockHiddenKey(SLOT))).toBeNull()
  })

  it('stays hidden when a task only finishes', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const { client } = mount(SLOT)
    await flush()
    fireEvent.click(screen.getByTestId('background-tasks-hide'))
    await flush()
    act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false }) }) })
    await flush()
    expect(section()).toBeNull()
    expect(localStorage.getItem(dockHiddenKey(SLOT))).not.toBeNull()
  })

  it('comes back when a task waits for approval', async () => {
    localStorage.setItem(dockHiddenKey(SLOT), JSON.stringify(['toolu_1']))
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false })]))
    const wake = { role: 'assistant', content: 'The job ended', cls: '', meta: { origin: { kind: 'agent', reason: 'job_end', task_id: 'toolu_1' } } }
    const card = { role: 'permission', content: '', cls: '', meta: { tool_call_id: 'call-9' } }
    mount(SLOT, new QueryClient(), [{ role: 'user', content: 'run it', cls: '' }, wake, card])
    await flush()
    expect(section()).not.toBeNull()
    expect(screen.getByTestId('background-tasks-approval-link')).toBeTruthy()
    // No hide while the approval waits.
    expect(screen.queryByTestId('background-tasks-hide')).toBeNull()
    expect(localStorage.getItem(dockHiddenKey(SLOT))).toBeNull()
  })

  it('an approval that waits while the side panel lists the tasks clears the hidden state', async () => {
    localStorage.setItem(dockHiddenKey(SLOT), JSON.stringify(['toolu_1']))
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false })]))
    const wake = { role: 'assistant', content: 'The job ended', cls: '', meta: { origin: { kind: 'agent', reason: 'job_end', task_id: 'toolu_1' } } }
    const card = { role: 'permission', content: '', cls: '', meta: { tool_call_id: 'call-9' } }
    // The side panel shows Background tasks: the dock draws no task of its own.
    mount(SLOT, new QueryClient(), [{ role: 'user', content: 'run it', cls: '' }, wake, card], false)
    await flush()
    expect(section()).toBeNull()
    expect(localStorage.getItem(dockHiddenKey(SLOT))).toBeNull()
  })

  it('takes the wake-pause notice with it, leaving no pane above the composer', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue({ ...list([rec()]), wake_paused_until: '2026-12-16T11:00:00Z' })
    const { container } = mount(SLOT)
    await flush()
    expect(screen.getByTestId('activity-dock')).toBeTruthy()
    fireEvent.click(screen.getByTestId('background-tasks-hide'))
    await flush()
    expect(screen.queryByTestId('activity-dock')).toBeNull()
    expect((container.firstElementChild as HTMLElement).classList.contains('hidden')).toBe(true)
  })

  it.each([
    ['the bar is hidden', () => fireEvent.click(screen.getByTestId('background-tasks-hide'))],
    ['Focus mode turns on', () => act(() => { setFocusModeEnabled(true) })],
  ])('still tells a Stop failed when %s while it was in flight', async (_why, putAway) => {
    let fail!: (e: Error) => void
    vi.mocked(api.backgroundTaskCancel).mockReturnValueOnce(new Promise((_, reject) => { fail = reject }) as never)
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(SLOT)
    await flush()
    fireEvent.click(screen.getByTestId('background-task-stop'))
    await flush()
    putAway()
    await flush()
    expect(section()).toBeNull()
    await act(async () => { fail(new Error('HTTP 502')); await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByTestId('background-tasks-stop-error')).toBeTruthy()
    expect(screen.getByTestId('activity-dock')).toBeTruthy()
  })

  it('keeps each chat\'s Stop failure when the other chat\'s Stop fails too', async () => {
    const fails: ((e: Error) => void)[] = []
    const failing = () => new Promise((_, reject) => { fails.push(reject) }) as never
    // Stop all is one cancel-all call; a row's Stop is one task's cancel.
    vi.mocked(api.backgroundTaskCancelAll).mockImplementation(failing)
    vi.mocked(api.backgroundTaskCancel).mockImplementation(failing)
    vi.mocked(api.backgroundTasks).mockImplementation(async (slot: string) => list([rec({ slot })], slot))
    const { switchTo } = mount(SLOT)
    await flush()
    fireEvent.click(screen.getByTestId('background-tasks-stop-all'))
    await flush()
    switchTo(OTHER)
    await flush()
    fireEvent.click(screen.getByTestId('background-task-stop'))
    await flush()
    await act(async () => { fails[0](new Error('HTTP 502')); await vi.advanceTimersByTimeAsync(0) })
    await act(async () => { fails[1](new Error('HTTP 502')); await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByTestId('background-tasks-stop-error')).toBeTruthy()
    switchTo(SLOT)
    await flush()
    expect(screen.getByTestId('background-tasks-stop-error')).toBeTruthy()
  })

  it('a Stop all pressed offline is sent at once, never held to replay after the reconnect', async () => {
    // `all: true` replayed later would also stop a task that started after the press.
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    vi.mocked(api.backgroundTaskCancelAll).mockRejectedValue(new TypeError('Failed to fetch'))
    const { switchTo } = mount(SLOT)
    await flush()
    act(() => { onlineManager.setOnline(false) })
    try {
      fireEvent.click(screen.getByTestId('background-tasks-stop-all'))
      await flush()
      expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
      expect(screen.getByTestId('background-tasks-stop-error')).toBeTruthy()
      switchTo(SLOT, false)
      await flush()
    } finally {
      act(() => { onlineManager.setOnline(true) })
    }
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
  })

  it('is hidden in Focus mode, and shows again when Focus mode ends', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(SLOT)
    await flush()
    expect(section()).not.toBeNull()
    act(() => { setFocusModeEnabled(true) })
    expect(section()).toBeNull()
    act(() => { setFocusModeEnabled(false) })
    expect(section()).not.toBeNull()
    expect(localStorage.getItem(dockHiddenKey(SLOT))).toBeNull()
  })
})
