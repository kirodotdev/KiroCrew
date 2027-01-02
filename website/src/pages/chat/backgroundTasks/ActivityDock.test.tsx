import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider, onlineManager } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import chatReducer, { openActivityPanel, setActiveSlot, sseSubagentSpawn } from '../../../store/chatSlice'
import dashboardReducer from '../../../store/dashboardSlice'
import notificationsReducer from '../../../store/notificationsSlice'

vi.mock('../../../api/client', () => ({
  api: {
    backgroundTasks: vi.fn(),
    backgroundTaskCancel: vi.fn().mockResolvedValue({ results: [] }),
    backgroundTaskCancelAll: vi.fn().mockResolvedValue({ results: [] }),
    backgroundTaskOutput: vi.fn().mockResolvedValue({ status: 'running', lines: ['line 1'], gap: null }),
    stopChatSlot: vi.fn().mockResolvedValue({}),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    spawnDelete: vi.fn().mockResolvedValue({}),
    spawnStopAll: vi.fn().mockResolvedValue({}),
  },
}))

import { api } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import { sanitizeLlmOutput } from '../../../utils/sanitize'
import ActivityDock from './ActivityDock'
import BackgroundTasksPanel from './BackgroundTasksPanel'
import { applyBackgroundTaskMessage, clearWakeTurn, refetchAllBackgroundTasks, useBackgroundTaskForToolCall, useBackgroundTasks, useLiveWakeTurn } from './backgroundTasksData'
import { focusTaskOutput } from './taskFocus'
import { readIndexCss } from '../../../test/indexCssSource'

const SLOT = 'chat-1'
const NOW = new Date('2026-12-16T10:10:00Z')

function rec(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'toolu_1', slot: SLOT, backend: 'kas', kind: 'shell', description: 'pytest test/ -n 8', status: 'running',
    stop_reason: null, started_at: '2026-12-16T10:07:00Z', ended_at: null, duration_ms: null, exit_code: null,
    tool_call_id: 'toolu_1', can_cancel: true, can_read_output: true, updated_at: '', ...over,
  }
}

function list(tasks: Record<string, unknown>[], over: Record<string, unknown> = {}) {
  return { slot: SLOT, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, tasks, wake_paused_until: null, ...over }
}

function mount(ui: React.ReactElement, withSubagent = false, client = new QueryClient(), chatPatch: Partial<ReturnType<typeof chatReducer>> = {}) {
  // The active chat's own state (`messages`, `slotRunning`) sits outside `slotRun`.
  const chat = { ...chatReducer(undefined, setActiveSlot(SLOT)), ...chatPatch }
  const store = configureStore({ reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer }, preloadedState: { chat } })
  if (withSubagent) store.dispatch(sseSubagentSpawn({ slot: SLOT, id: 'sess-sub', task: 'review the wake path', agent: 'kirocrew', label: 'review' }))
  return Object.assign(render(
    <QueryClientProvider client={client}>
      <Provider store={store}>{ui}</Provider>
    </QueryClientProvider>,
  ), { store })
}

const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0) })

/** The announced wake turn's reason, with the list read that fills it. */
function WakeProbe() {
  useBackgroundTasks(SLOT)
  const live = useLiveWakeTurn(SLOT)
  return <span data-testid="wake-probe">{live?.origin.reason ?? 'none'}</span>
}

/** What a tool row reads: the cached task for its call, with no read of its own. */
function ToolJobProbe() {
  const { task } = useBackgroundTaskForToolCall(SLOT, 'toolu_1')
  return <span data-testid="tool-job-probe">{task?.status ?? 'none'}</span>
}

describe('ActivityDock', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: false })
    vi.setSystemTime(NOW)
    vi.clearAllMocks()
    vi.mocked(api.backgroundTasks).mockReset()
    vi.mocked(api.backgroundTaskCancel).mockReset().mockResolvedValue({ results: [] })
    vi.mocked(api.backgroundTaskCancelAll).mockReset().mockResolvedValue({ results: [] })
    localStorage.clear()
  })
  afterEach(() => {
    vi.useRealTimers()
    localStorage.clear()
    clearWakeTurn(SLOT)
  })

  it('draws nothing of the feature when the gateway answers it is off', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue({ slot: SLOT, enabled: false, actions: {}, tasks: [] })
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />)
    await flush()
    expect(api.backgroundTasks).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('activity-dock')).toBeNull()
  })

  it('shows a new chat task whose first read came before the session existed', async () => {
    // The real sequence: a new chat reads the list before its first turn opens
    // a session, so the gateway answers `enabled: false`; the task's first
    // frame is then the only signal that the chat has background tasks.
    vi.mocked(api.backgroundTasks)
      .mockResolvedValueOnce({ slot: SLOT, enabled: false, backend: null, actions: {}, tasks: [] })
      .mockResolvedValue(list([rec()]))
    const client = new QueryClient()
    mount(<><ActivityDock slot={SLOT} showSubagents showTasks /><ToolJobProbe /></>, false, client)
    await flush()
    expect(screen.queryByTestId('activity-dock')).toBeNull()
    act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec() }) })
    await flush()
    await flush()
    expect(api.backgroundTasks).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('activity-dock')).toBeTruthy()
    expect(screen.getByTestId('background-tasks-running-count').textContent).toContain('1')
    expect(screen.getByTestId('tool-job-probe').textContent).toBe('running')
  })

  it('lists sub-agents and tasks in one pane, a KAS sub-agent job once', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([
      rec(),
      rec({ id: 'sess-sub', kind: 'subagent', description: 'review the wake path', tool_call_id: null }),
      rec({ id: 'toolu_2', description: 'npm run build', status: 'completed', ended_at: '2026-12-16T10:09:00Z', duration_ms: 151000, can_cancel: false }),
      rec({ id: 'toolu_old', description: 'old job', status: 'completed', ended_at: '2026-12-16T09:00:00Z', can_cancel: false }),
    ]))
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, true)
    await flush()
    const dock = screen.getByTestId('activity-dock')
    expect(dock.querySelector('[data-testid="subagent-section"]')).not.toBeNull()
    // Two Stop all buttons in one pane: each names what it stops.
    const chipStop = dock.querySelector('[data-testid="subagent-stop-all"]')
    if (chipStop) expect(chipStop.textContent).not.toBe(screen.getByTestId('background-tasks-stop-all').textContent)
    const rows = screen.getAllByTestId('background-task-row')
    expect(rows.map(r => r.textContent)).toEqual([
      expect.stringContaining('pytest test/ -n 8'),
      expect.stringContaining('npm run build'),
    ])
    expect(screen.getByTestId('background-tasks-running-count').textContent).toContain('1 running')
  })

  it('keeps a failed Stop visible when another Stop succeeds before it settles', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec(), rec({ id: 'toolu_2', tool_call_id: 'toolu_2', description: 'npm run build' })]))
    let failA: (e: Error) => void = () => {}
    vi.mocked(api.backgroundTaskCancel).mockImplementation((_slot: string, id: string) =>
      id === 'toolu_1' ? new Promise((_, reject) => { failA = reject }) : Promise.resolve({ results: [] }))
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />)
    await flush()
    const [stopA, stopB] = screen.getAllByTestId('background-task-stop')
    fireEvent.click(stopA)
    await flush()
    fireEvent.click(stopB)
    await flush()
    await act(async () => { failA(new Error('HTTP 500')); await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByTestId('background-tasks-stop-error')).toBeTruthy()
  })

  it('Stop on a row stops that task; Stop all also stops a turn started for a finished task', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />)
    await flush()
    fireEvent.click(screen.getByTestId('background-task-stop'))
    await flush()
    expect(api.backgroundTaskCancel).toHaveBeenCalledWith(SLOT, 'toolu_1')
    fireEvent.click(screen.getByTestId('background-tasks-stop-all'))
    await flush()
    // Stop all is one cancel-all call, which also stops a task not listed yet.
    expect(api.backgroundTaskCancel).toHaveBeenCalledTimes(1)
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledWith(SLOT, false)
    // No turn runs in this chat, so Stop all stops no turn.
    expect(api.stopChatSlot).not.toHaveBeenCalled()
  })

  it('says when the list could not be read, and Retry reads it again', async () => {
    vi.mocked(api.backgroundTasks).mockRejectedValueOnce(new ApiError(500, 'boom')).mockResolvedValue(list([rec()]))
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />)
    await flush()
    expect(screen.getByTestId('background-tasks-dock-error')).toBeTruthy()
    fireEvent.click(screen.getByTestId('background-tasks-dock-retry'))
    await flush()
    expect(screen.queryByTestId('background-tasks-dock-error')).toBeNull()
    expect(screen.getAllByTestId('background-task-row')).toHaveLength(1)
  })

  it('leaves the failure notice to the side panel while it shows Background tasks', async () => {
    vi.mocked(api.backgroundTasks).mockRejectedValue(new ApiError(500, 'boom'))
    mount(<ActivityDock slot={SLOT} showSubagents showTasks={false} />)
    await flush()
    expect(screen.queryByTestId('background-tasks-dock-error')).toBeNull()
  })

  it('hides the pane while it holds nothing, and shows it for the chip alone', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([]))
    const empty = mount(<ActivityDock slot={SLOT} showSubagents showTasks />)
    await flush()
    expect((empty.container.firstElementChild as HTMLElement).classList.contains('hidden')).toBe(true)
    empty.unmount()
    const withChip = mount(<ActivityDock slot={SLOT} showSubagents showTasks />, true)
    await flush()
    expect(screen.getByTestId('subagent-section')).toBeTruthy()
    expect((withChip.container.firstElementChild as HTMLElement).classList.contains('hidden')).toBe(false)
  })

  it('keeps the sub-agent chip mounted when the first task appears', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([]))
    const client = new QueryClient()
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, true, client)
    await flush()
    const chip = screen.getByTestId('subagent-section')
    act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec() }) })
    await flush()
    expect(screen.getAllByTestId('background-task-row')).toHaveLength(1)
    // The same node: a remount would drop the chip's own notices.
    expect(screen.getByTestId('subagent-section')).toBe(chip)
  })

  it('Stop all also stops the wake turn running in the active chat', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const wake = { role: 'assistant', content: 'Tests failed', cls: '', meta: { origin: { kind: 'agent', reason: 'job_end', task_id: 'toolu_1' } } }
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, false, new QueryClient(), {
      messages: [{ role: 'user', content: 'run the tests', cls: '' }, wake] as never,
      slotRunning: true,
    })
    await flush()
    // The label says the reply stops too.
    expect(screen.getByTestId('background-tasks-stop-all').textContent).toContain('Stop all tasks and the answer')
    fireEvent.click(screen.getByTestId('background-tasks-stop-all'))
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledWith(SLOT, true)
    // The gateway stops the agent's turn itself, never as a second /stop.
    expect(api.stopChatSlot).not.toHaveBeenCalled()
  })

  it('Stop all stops a wake turn announced by background_wake_turn before it has a reply', async () => {
    // The retest sequence: a person's turn starts two jobs and ends; the short
    // job ends and the agent's turn runs a foreground command with no reply
    // segment yet, only reasoning and a tool row.
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([
      rec({ id: 'toolu_keep', tool_call_id: 'toolu_keep', description: 'MARK_KEEP' }),
      rec({ id: 'toolu_20', tool_call_id: 'toolu_20', description: 'sleep 20', status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false }),
    ]))
    const client = new QueryClient()
    const messages = [
      { role: 'user', content: 'start two jobs', cls: '', ts: 't-prompt' },
      // The person's reply, before its footer (`turn_stats`) is stamped.
      { role: 'assistant', content: 'started', cls: '', ts: 't-started' },
      { role: 'thinking', content: 'The 20 second job ended.', cls: '' },
      { role: 'tool', content: 'Run 300-second sleep in foreground', cls: '', meta: { tool_call_id: 'toolu_fg' } },
    ]
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, false, client, { messages: messages as never, slotRunning: true })
    await flush()
    // No reply segment yet, and no announcement: nothing says it is the agent's turn.
    expect(screen.getByTestId('background-tasks-stop-all').textContent).not.toContain('and the answer')
    act(() => { applyBackgroundTaskMessage(client, 'background_wake_turn', { slot: SLOT, task_id: 'toolu_20' }, messages.slice(0, 2) as never) })
    expect(screen.getByTestId('background-tasks-stop-all').textContent).toContain('Stop all tasks and the answer')
    fireEvent.click(screen.getByTestId('background-tasks-stop-all'))
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledWith(SLOT, true)
    expect(api.stopChatSlot).not.toHaveBeenCalled()
    // The turn ends: the announcement no longer counts.
    act(() => { clearWakeTurn(SLOT) })
    expect(screen.getByTestId('background-tasks-stop-all').textContent).not.toContain('and the answer')
  })

  it('does not stop a person\'s turn that took over from a wake turn that ended with no reply', async () => {
    // The wake turn wrote only a tool row and ended; the person's message,
    // parked while it ran, drained into the next turn with no `chat_done`.
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ id: 'toolu_keep', tool_call_id: 'toolu_keep', description: 'MARK_KEEP' })]))
    const client = new QueryClient()
    const before = [
      { role: 'user', content: 'start a job', cls: '', ts: 't1' },
      { role: 'assistant', content: 'started', cls: '', ts: 't2', meta: { turn_stats: { credits: 0.2 } } },
    ]
    const messages = [
      ...before,
      { role: 'tool', content: 'Run a denied command', cls: '', ts: 't3', meta: { tool_call_id: 'toolu_denied' } },
      { role: 'user', content: 'what is the status?', cls: '', ts: 't4', meta: { queuedEntryId: 'q1' } },
      { role: 'tool', content: 'Read the log', cls: '', ts: 't5', meta: { tool_call_id: 'toolu_mine' } },
    ]
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, false, client, { messages: messages as never, slotRunning: true })
    await flush()
    act(() => { applyBackgroundTaskMessage(client, 'background_wake_turn', { slot: SLOT, task_id: 'toolu_1' }, before as never) })
    act(() => { applyBackgroundTaskMessage(client, 'background_wake_turn_end', { slot: SLOT }) })
    expect(screen.getByTestId('background-tasks-stop-all').textContent).not.toContain('and the answer')
    fireEvent.click(screen.getByTestId('background-tasks-stop-all'))
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledWith(SLOT, false)
    expect(api.stopChatSlot).not.toHaveBeenCalled()
  })

  it('reads why the announced turn began once the task list loads after it', async () => {
    const client = new QueryClient()
    // The announcement comes before the chat's task list was read.
    act(() => { applyBackgroundTaskMessage(client, 'background_wake_turn', { slot: SLOT, task_id: 'toolu_1' }, []) })
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(<WakeProbe />, false, client)
    await flush()
    // The task still runs: this is a check-in, not the task's end.
    expect(screen.getByTestId('wake-probe').textContent).toBe('check_in')
  })

  it('keeps a check-in the announcement names, whatever the task list says', async () => {
    const client = new QueryClient()
    // A check-in names no task; the task then ends while the turn still runs.
    act(() => { applyBackgroundTaskMessage(client, 'background_wake_turn', { slot: SLOT, task_id: null, reason: 'check_in' }, []) })
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([
      rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false }),
    ]))
    mount(<WakeProbe />, false, client)
    await flush()
    expect(screen.getByTestId('wake-probe').textContent).toBe('check_in')
  })

  it('drops an announcement on reconnect, when its end message may have been lost', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ id: 'toolu_keep', tool_call_id: 'toolu_keep', description: 'MARK_KEEP' })]))
    const client = new QueryClient()
    const before = [
      { role: 'user', content: 'start a job', cls: '', ts: 't1' },
      { role: 'assistant', content: 'started', cls: '', ts: 't2', meta: { turn_stats: { credits: 0.2 } } },
    ]
    const messages = [
      ...before,
      { role: 'tool', content: 'Run a denied command', cls: '', ts: 't3', meta: { tool_call_id: 'toolu_denied' } },
      { role: 'user', content: 'what is the status?', cls: '', ts: 't4', meta: { queuedEntryId: 'q1' } },
      { role: 'tool', content: 'Read the log', cls: '', ts: 't5', meta: { tool_call_id: 'toolu_mine' } },
    ]
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, false, client, { messages: messages as never, slotRunning: true })
    await flush()
    act(() => { applyBackgroundTaskMessage(client, 'background_wake_turn', { slot: SLOT, task_id: 'toolu_1' }, before as never) })
    // The socket dropped; the end message went with it. The reconnect re-reads.
    act(() => { refetchAllBackgroundTasks(client) })
    await flush()
    expect(screen.getByTestId('background-tasks-stop-all').textContent).not.toContain('and the answer')
  })

  it('offers Stop all for an announced wake turn when no job is left to stop', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([
      rec({ status: 'completed', ended_at: '2026-12-16T10:09:30Z', exit_code: 0, can_cancel: false }),
    ]))
    const client = new QueryClient()
    const messages = [
      { role: 'user', content: 'start a job', cls: '' },
      { role: 'assistant', content: 'started', cls: '', meta: { turn_stats: { credits: 0.2 } } },
      { role: 'tool', content: 'Run 300-second sleep in foreground', cls: '', meta: { tool_call_id: 'toolu_fg' } },
    ]
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, false, client, { messages: messages as never, slotRunning: true })
    await flush()
    expect(screen.queryByTestId('background-tasks-stop-all')).toBeNull()
    act(() => { applyBackgroundTaskMessage(client, 'background_wake_turn', { slot: SLOT, task_id: 'toolu_1' }, messages.slice(0, 2) as never) })
    fireEvent.click(screen.getByTestId('background-tasks-stop-all'))
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledWith(SLOT, true)
    expect(api.stopChatSlot).not.toHaveBeenCalled()
  })

  it('Stop all also stops a cancellable sub-agent job that only the chip lists', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([
      rec(),
      rec({ id: 'sess-sub', kind: 'subagent', description: 'review the wake path', tool_call_id: null }),
    ]))
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, true)
    await flush()
    expect(screen.getAllByTestId('background-task-row')).toHaveLength(1)
    fireEvent.click(screen.getByTestId('background-tasks-stop-all'))
    await flush()
    // One cancel-all: KAS stops every running job, the sub-agent's included.
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
    expect(api.backgroundTaskCancel).not.toHaveBeenCalled()
  })

  it('shows a task whose update arrives before a list was read for a new chat', async () => {
    // A chat opened before the gateway knew its slot: the first read is a 404,
    // which reads as off (no failure notice), not as a failed read.
    vi.mocked(api.backgroundTasks).mockRejectedValueOnce(new ApiError(404, 'slot not found')).mockResolvedValue(list([rec()]))
    const client = new QueryClient()
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, false, client)
    await flush()
    expect(screen.queryAllByTestId('background-task-row')).toHaveLength(0)
    expect(screen.queryByTestId('background-tasks-dock-error')).toBeNull()
    act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec() }) })
    await flush()
    expect(screen.getAllByTestId('background-task-row')).toHaveLength(1)
  })

  it('reads again after a read that was in flight when an update arrived', async () => {
    let answer: (v: unknown) => void = () => {}
    // The first read was answered before the task existed, and lands late.
    vi.mocked(api.backgroundTasks)
      .mockImplementationOnce(() => new Promise(r => { answer = r }))
      .mockResolvedValue(list([rec()]))
    const client = new QueryClient()
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, false, client)
    await flush()
    // Several messages during one read ask for one read after it, not one each.
    act(() => {
      applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec() })
      applyBackgroundTaskMessage(client, 'background_wake_state', { slot: SLOT, wake_paused_until: null })
      applyBackgroundTaskMessage(client, 'background_tasks_reset', { slot: SLOT })
    })
    await act(async () => { answer(list([])); await vi.advanceTimersByTimeAsync(0) })
    await flush()
    expect(api.backgroundTasks).toHaveBeenCalledTimes(2)
    expect(screen.getAllByTestId('background-task-row')).toHaveLength(1)
  })

  it('lets input through the padding beside the bar, and catches it on the bar', async () => {
    // The stylesheet's own rules: they decide what a wheel over the padding reaches.
    const style = document.createElement('style')
    style.textContent = readIndexCss().split('\n').filter(l => l.startsWith('.dock-inert')).join('\n')
    document.head.appendChild(style)
    onTestFinished(() => { style.remove() })
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(<ActivityDock slot={SLOT} showSubagents={false} showTasks />)
    await flush()
    const dock = screen.getByTestId('activity-dock')
    expect(getComputedStyle(dock).pointerEvents).toBe('none')
    expect(getComputedStyle(dock.firstElementChild!).pointerEvents).toBe('auto')
  })

  it('offers no Stop or Output the record does not allow', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ backend: 'claude', can_cancel: false, can_read_output: false })], { actions: { cancel: false, move: false, output: false } }))
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />)
    await flush()
    expect(screen.getByTestId('background-task-row').textContent).toContain('Launched')
    expect(screen.queryByTestId('background-task-stop')).toBeNull()
    expect(screen.queryByTestId('background-task-row-output')).toBeNull()
    expect(screen.queryByTestId('background-tasks-stop-all')).toBeNull()
  })

  it('shows the wake pause', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()], { wake_paused_until: '2026-12-16T11:00:00Z' }))
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />)
    await flush()
    expect(screen.getByTestId('background-wake-paused')).toBeTruthy()
  })
})

describe('BackgroundTasksPanel', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: false })
    vi.setSystemTime(NOW)
    vi.clearAllMocks()
    vi.mocked(api.backgroundTasks).mockReset()
    vi.mocked(api.backgroundTaskCancel).mockReset().mockResolvedValue({ results: [] })
    vi.mocked(api.backgroundTaskCancelAll).mockReset().mockResolvedValue({ results: [] })
    localStorage.clear()
  })
  afterEach(() => {
    vi.useRealTimers()
    localStorage.clear()
    clearWakeTurn(SLOT)
  })

  it('groups Running and Ended and names who stopped a task', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([
      rec(),
      rec({ id: 'toolu_3', description: 'cargo build', status: 'cancelled', stop_reason: 'memory_watchdog', ended_at: '2026-12-16T10:08:00Z', can_cancel: false }),
    ]))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    expect(screen.getByTestId('background-tasks-running').textContent).toContain('pytest test/ -n 8')
    expect(screen.getByTestId('background-tasks-ended').textContent).toContain('cargo build')
    expect(screen.getByTestId('background-task-cause').textContent).toContain('too much memory')
  })

  it.each([
    [true, false],
    [false, true],
  ])('Jump to card with coversChat=%s leaves the panel open=%s and focuses the card', async (coversChat, staysOpen) => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const { store } = mount(<BackgroundTasksPanel slot={SLOT} coversChat={coversChat} />, false, new QueryClient(), {
      messages: [{ role: 'tool', content: '', cls: '', meta: { tool_call_id: 'toolu_1' } }] as never,
    })
    store.dispatch(openActivityPanel())
    await flush()
    fireEvent.click(screen.getByTestId('background-task-jump'))
    expect(store.getState().chat.activityOpen).toBe(staysOpen)
    expect(store.getState().chat.focusToolCallId).toBe('toolu_1')
  })

  it('scrolls the task View output named into view, with its output open', async () => {
    const scrolled: Element[] = []
    const spy = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(function (this: Element) { scrolled.push(this) })
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec(), rec({ id: 'toolu_2', tool_call_id: 'toolu_2', description: 'npm run build', started_at: '2026-12-16T10:00:00Z' })]))
    focusTaskOutput(SLOT, 'toolu_2')
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    const cards = screen.getAllByTestId('background-task-card')
    expect(cards).toHaveLength(2)
    expect(scrolled).toEqual([cards[1]])
    await flush()
    expect(cards[1].querySelector('[data-testid="background-task-output"]')).not.toBeNull()
    spy.mockRestore()
  })

  it('offers no Jump to card while the card is outside the loaded history', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    expect(screen.getByTestId('background-task-card')).toBeTruthy()
    expect(screen.queryByTestId('background-task-jump')).toBeNull()
  })

  it('reads the output once more when the task ends, then stops', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const client = new QueryClient()
    mount(<BackgroundTasksPanel slot={SLOT} />, false, client)
    await flush()
    fireEvent.click(screen.getByTestId('background-task-output-toggle'))
    await flush()
    const before = vi.mocked(api.backgroundTaskOutput).mock.calls.length
    act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ status: 'completed', ended_at: '2026-12-16T10:10:00Z', can_cancel: false }) }) })
    await flush()
    expect(vi.mocked(api.backgroundTaskOutput).mock.calls.length).toBe(before + 1)
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(vi.mocked(api.backgroundTaskOutput).mock.calls.length).toBe(before + 1)
  })

  it('says the read failed instead of calling the feature off', async () => {
    vi.mocked(api.backgroundTasks).mockRejectedValue(new Error('HTTP 500'))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    expect(screen.getByTestId('background-tasks-list-error')).toBeTruthy()
    expect(screen.queryByTestId('background-tasks-panel-off')).toBeNull()
  })

  it('reads the output once a second while it is open, and stops when it closes', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    fireEvent.click(screen.getByTestId('background-task-output-toggle'))
    await flush()
    expect(screen.getByTestId('background-task-output').textContent).toContain('line 1')
    await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
    const open = vi.mocked(api.backgroundTaskOutput).mock.calls.length
    expect(open).toBeGreaterThanOrEqual(3)
    fireEvent.click(screen.getByTestId('background-task-output-toggle'))
    await flush()
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(vi.mocked(api.backgroundTaskOutput).mock.calls.length).toBe(open)
  })

  it('X on a focused task card stops it; Shift+X in the panel stops every task once', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec(), rec({ id: 'toolu_2', tool_call_id: 'toolu_2', description: 'npm run build' })]))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    // The keys are named in an info tip, not a line under the heading.
    const hint = screen.getByTestId('background-tasks-keys-hint')
    expect(hint.querySelector('button')?.getAttribute('title')).toBe("X stops the outlined task. Shift+X stops every running background task in this chat, also one not listed yet, and the agent's turn for a background task.")
    const [first] = screen.getAllByTestId('background-task-card')
    fireEvent.keyDown(first, { key: 'x' })
    await flush()
    expect(api.backgroundTaskCancel).toHaveBeenCalledTimes(1)
    expect(api.backgroundTaskCancel).toHaveBeenCalledWith(SLOT, 'toolu_1')
    // X with a modifier is not the panel's key; Shift+X on a card stops all.
    fireEvent.keyDown(first, { key: 'x', ctrlKey: true })
    fireEvent.keyDown(first, { key: 'X', shiftKey: true })
    await flush()
    expect(api.backgroundTaskCancel).toHaveBeenCalledTimes(1)
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
    // It asks for the wake turn even before the panel has seen one start: the
    // gateway stops only a turn the agent started for a job.
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledWith(SLOT, true)
    expect(api.stopChatSlot).not.toHaveBeenCalled()
  })

  it('Shift+X also stops the wake turn running in the chat, and offers nothing with nothing to stop', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const wake = { role: 'assistant', content: 'Tests failed', cls: '', meta: { origin: { kind: 'agent', reason: 'job_end', task_id: 'toolu_1' } } }
    mount(<BackgroundTasksPanel slot={SLOT} />, false, new QueryClient(), {
      messages: [{ role: 'user', content: 'run the tests', cls: '' }, wake] as never,
      slotRunning: true,
    })
    await flush()
    fireEvent.keyDown(screen.getByTestId('background-tasks-panel'), { key: 'X', shiftKey: true })
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledWith(SLOT, true)
    expect(api.stopChatSlot).not.toHaveBeenCalled()
  })

  it('tells a stop the engine did not confirm or answer in time through the stop error notice', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    vi.mocked(api.backgroundTaskCancelAll).mockResolvedValueOnce({ results: [], timed_out: true })
    vi.mocked(api.backgroundTaskCancel).mockResolvedValueOnce({ task_id: 'toolu_1', results: [{ job_id: 'toolu_1', was_running: true, confirmed: false }] })
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    fireEvent.keyDown(screen.getByTestId('background-tasks-panel'), { key: 'X', shiftKey: true })
    await flush()
    expect(screen.getByTestId('background-task-stop-error')).toBeTruthy()
    fireEvent.click(within(screen.getByTestId('background-task-stop-error')).getByRole('button', { name: /dismiss/i }))
    await flush()
    expect(screen.queryByTestId('background-task-stop-error')).toBeNull()
    fireEvent.keyDown(screen.getByTestId('background-task-card'), { key: 'x' })
    await flush()
    expect(screen.getByTestId('background-task-stop-error')).toBeTruthy()
  })

  it('a Shift+X pressed offline is sent at once and fails there, never replayed later', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    vi.mocked(api.backgroundTaskCancelAll).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    act(() => { onlineManager.setOnline(false) })
    try {
      fireEvent.keyDown(screen.getByTestId('background-tasks-panel'), { key: 'X', shiftKey: true })
      await flush()
      expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
      expect(screen.getByTestId('background-task-stop-error')).toBeTruthy()
    } finally {
      act(() => { onlineManager.setOnline(true) })
    }
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
  })

  it('takes a confirmed stop, and one with nothing running, as done', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    vi.mocked(api.backgroundTaskCancelAll).mockResolvedValueOnce({ results: [{ job_id: 'toolu_1', was_running: true, confirmed: true }, { job_id: 'old', was_running: false, confirmed: false }] })
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    fireEvent.keyDown(screen.getByTestId('background-tasks-panel'), { key: 'X', shiftKey: true })
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('background-task-stop-error')).toBeNull()
  })

  it('reads the physical X key on a non-Latin layout, for X and Shift+X', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    // A Cyrillic layout types ч on the X key.
    fireEvent.keyDown(screen.getByTestId('background-task-card'), { key: 'ч', code: 'KeyX' })
    await flush()
    expect(api.backgroundTaskCancel).toHaveBeenCalledWith(SLOT, 'toolu_1')
    fireEvent.keyDown(screen.getByTestId('background-tasks-panel'), { key: 'Ч', code: 'KeyX', shiftKey: true })
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledWith(SLOT, true)
  })

  it('a second X while the first stop is pending sends nothing more', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    vi.mocked(api.backgroundTaskCancel).mockReturnValue(new Promise(() => {}) as never)
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    fireEvent.keyDown(screen.getByTestId('background-task-card'), { key: 'x' })
    await flush()
    fireEvent.keyDown(screen.getByTestId('background-task-card'), { key: 'x' })
    await flush()
    expect(api.backgroundTaskCancel).toHaveBeenCalledTimes(1)
  })

  it('has no stop keys while keyboard shortcuts are turned off', async () => {
    localStorage.setItem('mc-keyboard-shortcuts', '0')
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    expect(screen.queryByTestId('background-tasks-keys-hint')).toBeNull()
    fireEvent.keyDown(screen.getByTestId('background-task-card'), { key: 'x' })
    fireEvent.keyDown(screen.getByTestId('background-tasks-panel'), { key: 'X', shiftKey: true })
    await flush()
    expect(api.backgroundTaskCancel).not.toHaveBeenCalled()
    expect(api.backgroundTaskCancelAll).not.toHaveBeenCalled()
  })

  it.each([
    ['an engine that can stop a job', { cancel: true, move: false, output: false }, '2026-12-16T09:00:00Z'],
    ['a job that just ended, on an engine that cannot', { cancel: false, move: false, output: false }, '2026-12-16T10:08:00Z'],
  ])('Shift+X still stops all once the last job ended: %s', async (_why, actions, ended_at) => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ status: 'completed', ended_at, can_cancel: false })], { actions }))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    fireEvent.keyDown(screen.getByTestId('background-tasks-panel'), { key: 'X', shiftKey: true })
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledWith(SLOT, true)
  })

  it('does not offer Shift+X for a recent job whose outcome is unknown after a restart', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([
      rec({ status: 'outcome_unknown', ended_at: '2026-12-16T10:08:00Z', can_cancel: false }),
    ], { actions: { cancel: false, move: false, output: false } }))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    expect(screen.getByTestId('background-task-card')).toBeInTheDocument()
    expect(screen.getByTestId('background-tasks-panel')).not.toHaveAttribute('aria-keyshortcuts')
    expect(screen.queryByTestId('background-tasks-keys-hint')).toBeNull()
    fireEvent.keyDown(screen.getByTestId('background-tasks-panel'), { key: 'X', shiftKey: true })
    await flush()
    expect(api.backgroundTaskCancelAll).not.toHaveBeenCalled()
  })

  it('keeps focus in the panel when the focused Stop goes with its ended job, and takes it from nowhere else', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec()]))
    const client = new QueryClient()
    mount(<><BackgroundTasksPanel slot={SLOT} /><textarea aria-label="composer" data-testid="composer" /></>, false, client)
    await flush()
    const end = (id: string) => act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ id, tool_call_id: id, status: 'completed', ended_at: '2026-12-16T10:09:59Z', can_cancel: false }) }) })
    act(() => { screen.getByTestId('background-task-stop').focus() })
    end('toolu_1')
    await flush()
    const panel = screen.getByTestId('background-tasks-panel')
    expect(document.activeElement).toBe(panel)
    fireEvent.keyDown(document.activeElement!, { key: 'X', shiftKey: true })
    await flush()
    expect(api.backgroundTaskCancelAll).toHaveBeenCalledTimes(1)
    // The person moved on to the composer: a later end leaves focus there.
    act(() => { applyBackgroundTaskMessage(client, 'background_task_update', { slot: SLOT, task: rec({ id: 'toolu_2', tool_call_id: 'toolu_2' }) }) })
    await flush()
    act(() => { screen.getByTestId('background-task-stop').focus() })
    act(() => { screen.getByTestId('composer').focus() })
    end('toolu_2')
    await flush()
    expect(document.activeElement).toBe(screen.getByTestId('composer'))
  })

  it('has no stop keys when no task can stop', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ status: 'completed', ended_at: '2026-12-16T09:08:00Z', can_cancel: false })], { actions: { cancel: false, move: false, output: false } }))
    mount(<BackgroundTasksPanel slot={SLOT} />)
    await flush()
    expect(screen.queryByTestId('background-tasks-keys-hint')).toBeNull()
    fireEvent.keyDown(screen.getByTestId('background-task-card'), { key: 'x' })
    fireEvent.keyDown(screen.getByTestId('background-tasks-panel'), { key: 'X', shiftKey: true })
    await flush()
    expect(api.backgroundTaskCancel).not.toHaveBeenCalled()
    expect(api.backgroundTaskCancelAll).not.toHaveBeenCalled()
  })
})

describe('the command a task runs', () => {
  const ENV_JOB = 'gh pr checks 1234 --watch --interval 60'
  const ENV_CMD = [
    'export PATH=$HOME/.local/bin/shim:$HOME/.local/share/fnm/node-versions/v24.24.0/installation/bin:$PATH',
    'export NODE_OPTIONS=--max-old-space-size=8192',
    'export npm_config_cache=$HOME/.cache/npm',
    'export GH_PAGER=cat',
    ENV_JOB,
  ].join(' && ')
  const LOOP_JOB = 'npx playwright test --grep @smoke --retries 0'
  const LOOP_CMD = `cd /srv/build/worktrees/release-candidate-integration-merge/packages/dashboard-website/test/end-to-end/playwright/specs/background-tasks/nightly; for i in $(seq 1 30); do ${LOOP_JOB} && break; sleep 60; done`
  // The gateway sends a task's name as one line cut at 200 characters.
  const cut = (command: string) => command.slice(0, 200)
  const row = (command: string, id = 'toolu_1') => ({ role: 'tool', content: 'Tool: execute_bash', cls: '', meta: { tool_call_id: id, input: JSON.stringify({ command }, null, 2) } })
  const logEntry = (input: string) => ({ type: 'tool', text: 'execute_bash', tool_call_id: 'toolu_1', input })
  // The saved transcript row (a reload) and the live tool log (the turn that ran it).
  const SHAPES = [
    { shape: 'an env-var prefix', command: ENV_CMD, job: ENV_JOB, chat: { messages: [row(ENV_CMD)] } },
    { shape: 'a cd and a loop', command: LOOP_CMD, job: LOOP_JOB, chat: { toolLog: [logEntry(JSON.stringify({ command: LOOP_CMD }, null, 2))] } },
  ]

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: false })
    vi.setSystemTime(NOW)
    vi.clearAllMocks()
    vi.mocked(api.backgroundTasks).mockReset()
    vi.mocked(api.backgroundTaskCancel).mockReset().mockResolvedValue({ results: [] })
    vi.mocked(api.backgroundTaskCancelAll).mockReset().mockResolvedValue({ results: [] })
    localStorage.clear()
  })
  afterEach(() => {
    vi.useRealTimers()
    localStorage.clear()
    clearWakeTurn(SLOT)
  })

  it.each(SHAPES)('the side panel card shows the whole command behind $shape', async ({ command, job, chat }) => {
    expect(cut(command)).not.toContain(job)
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ description: cut(command) })]))
    mount(<BackgroundTasksPanel slot={SLOT} />, false, new QueryClient(), chat as never)
    await flush()
    expect(screen.getByTestId('background-task-command').textContent).toBe(command)
  })

  it.each(SHAPES)('the bar row\'s hover title holds the whole command behind $shape', async ({ command, chat }) => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ description: cut(command) })]))
    mount(<ActivityDock slot={SLOT} showSubagents showTasks />, false, new QueryClient(), chat as never)
    await flush()
    expect(screen.getByTestId('background-task-row-name').getAttribute('title')).toBe(`${cut(command).trim()}\n${command}`)
  })

  it('keeps a written name and shows the command it stands for', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ description: 'Watch the PR checks' })]))
    mount(<><ActivityDock slot={SLOT} showSubagents showTasks /><BackgroundTasksPanel slot={SLOT} /></>, false, new QueryClient(), { messages: [row(ENV_CMD)] } as never)
    await flush()
    const card = screen.getByTestId('background-task-card')
    expect(card.textContent).toContain('Watch the PR checks')
    expect(screen.getByTestId('background-task-command').textContent).toBe(ENV_CMD)
    expect(screen.getByTestId('background-task-row-name').getAttribute('title')).toBe(`Watch the PR checks\n${ENV_CMD}`)
  })

  it('draws a hidden character in the command as its code, in the bar\'s title and the card', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ description: 'Tail the log' })]))
    mount(<><ActivityDock slot={SLOT} showSubagents showTasks /><BackgroundTasksPanel slot={SLOT} /></>, false, new QueryClient(), { messages: [row('tail -f app\u202e.log')] } as never)
    await flush()
    expect(screen.getByTestId('background-task-row-name').getAttribute('title')).toBe('Tail the log\ntail -f app[U+202E].log')
    expect(screen.getByTestId('background-task-command').textContent).toBe('tail -f app[U+202E].log')
  })

  it('masks a credential in the command as the name is masked, in the bar\'s title and the card', async () => {
    // Assembled at run time, so no source line holds a whole credential-shaped literal.
    const token = `${['xox', 'b-'].join('')}1234567890-abcdefghij`
    const masked = sanitizeLlmOutput(`SLACK_TOKEN=${token} ./notify.sh`)
    expect(masked).not.toContain(token)
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ description: 'Notify the channel' })]))
    mount(<><ActivityDock slot={SLOT} showSubagents showTasks /><BackgroundTasksPanel slot={SLOT} /></>, false, new QueryClient(), { messages: [row(`SLACK_TOKEN=${token} ./notify.sh`)] } as never)
    await flush()
    expect(screen.getByTestId('background-task-command').textContent).toBe(masked)
    expect(screen.getByTestId('background-task-row-name').getAttribute('title')).toBe(`Notify the channel\n${masked}`)
  })

  it('reads the saved input when the live copy does not parse, past a newer row with none', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ description: cut(ENV_CMD) })]))
    // A replayed row reuses the call's id and carries no input.
    const replayed = { role: 'tool', content: 'Tool: execute_bash', cls: '', meta: { tool_call_id: 'toolu_1' } }
    mount(<BackgroundTasksPanel slot={SLOT} />, false, new QueryClient(), {
      messages: [row(ENV_CMD), replayed],
      toolLog: [logEntry(JSON.stringify({ command: ENV_CMD }).slice(0, 120))],
    } as never)
    await flush()
    expect(screen.getByTestId('background-task-command').textContent).toBe(ENV_CMD)
  })

  it('reads an earlier saved command past a newer empty input for the same call', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ description: cut(ENV_CMD) })]))
    const approved = { role: 'tool', content: 'Approved: execute_bash', cls: '', meta: { tool_call_id: 'toolu_1', input: '' } }
    mount(<BackgroundTasksPanel slot={SLOT} />, false, new QueryClient(), {
      messages: [row(ENV_CMD), approved],
    } as never)
    await flush()
    expect(screen.getByTestId('background-task-command').textContent).toBe(ENV_CMD)
  })

  it('draws a short command under its own name in the bar\'s title, and in the card\'s box', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ description: 'npm run build' })]))
    mount(<><ActivityDock slot={SLOT} showSubagents showTasks /><BackgroundTasksPanel slot={SLOT} /></>, false, new QueryClient(), { messages: [row('npm run build')] } as never)
    await flush()
    const name = screen.getByTestId('background-task-row-name')
    expect(name.textContent).toBe('npm run build')
    expect(name.getAttribute('title')).toBe('npm run build\nnpm run build')
    expect(screen.getByTestId('background-task-command').textContent).toBe('npm run build')
  })

  it('keeps the name alone as the title when the chat does not hold the call', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list([rec({ description: cut(ENV_CMD) })]))
    mount(<><ActivityDock slot={SLOT} showSubagents showTasks /><BackgroundTasksPanel slot={SLOT} /></>, false, new QueryClient())
    await flush()
    expect(screen.getByTestId('background-task-row-name').getAttribute('title')).toBe(cut(ENV_CMD).trim())
    expect(screen.queryByTestId('background-task-command')).toBeNull()
  })
})
