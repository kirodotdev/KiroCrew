import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import { AlertCircle, CheckCircle, CircleDashed, CircleSlash, Clock, LoaderCircle, Square } from 'lucide-react'
import chatReducer, { setActiveSlot } from '../../../store/chatSlice'

vi.mock('../../../api/client', () => ({
  api: {
    backgroundTaskCancel: vi.fn(),
    backgroundTaskMove: vi.fn(),
  },
}))

import { api } from '../../../api/client'
import type { BackgroundTask } from '../../../api/client/backgroundTasks'
import { MoveToBackgroundBtn, ToolJobLine, taskPillIcon } from './ToolJobState'
import { clearTaskFocus, focusTaskOutput, useTaskFocus } from './taskFocus'

const SLOT = 'chat-1'

function task(over: Partial<BackgroundTask> = {}): BackgroundTask {
  return {
    id: 'toolu_1', slot: SLOT, backend: 'kas', kind: 'shell', description: 'pytest', status: 'running',
    stop_reason: null, started_at: '2026-12-16T10:07:00Z', ended_at: null, duration_ms: null, exit_code: null,
    tool_call_id: 'toolu_1', can_cancel: true, can_read_output: true, updated_at: '', ...over,
  } as BackgroundTask
}

function mount(ui: React.ReactElement) {
  const store = configureStore({ reducer: { chat: chatReducer } })
  store.dispatch(setActiveSlot(SLOT))
  return Object.assign(render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { mutations: { retry: false } } })}>
      <Provider store={store}>{ui}</Provider>
    </QueryClientProvider>,
  ), { store })
}

const flush = () => act(async () => { await Promise.resolve() })

beforeEach(() => {
  vi.mocked(api.backgroundTaskCancel).mockReset()
  vi.mocked(api.backgroundTaskMove).mockReset()
  clearTaskFocus(SLOT)
})

describe('taskPillIcon', () => {
  it.each([
    [task(), LoaderCircle],
    [task({ status: 'completed', exit_code: 0 }), CheckCircle],
    [task({ status: 'failed', exit_code: 1 }), AlertCircle],
    [task({ status: 'timed_out' }), Clock],
    [task({ status: 'cancelled' }), Square],
    [task({ status: 'stopped' }), Square],
    [task({ status: 'lost' as BackgroundTask['status'] }), CircleSlash],
    [task({ backend: 'claude', can_cancel: false, can_read_output: false }), CircleDashed],
  ])('%#: picks the icon for the task state', (t, icon) => {
    expect(taskPillIcon(t).Icon).toBe(icon)
  })
})

describe('ToolJobLine', () => {
  it('opens the side panel on the task output', () => {
    const { store } = mount(<ToolJobLine slot={SLOT} task={task()} />)
    fireEvent.click(screen.getByTestId('tool-job-output'))
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it('stops the task, and shows a dismissable notice when the stop fails', async () => {
    vi.mocked(api.backgroundTaskCancel).mockRejectedValue(new Error('HTTP 500'))
    mount(<ToolJobLine slot={SLOT} task={task()} />)
    fireEvent.click(screen.getByTestId('background-task-stop'))
    const notice = await screen.findByTestId('tool-job-stop-error')
    // Its own row, not beside Output and Stop.
    expect(screen.getByTestId('tool-job-line').contains(notice)).toBe(false)
    expect(api.backgroundTaskCancel).toHaveBeenCalledWith(SLOT, 'toolu_1')
  })

  it('hides Output and Stop when the record does not offer them', () => {
    mount(<ToolJobLine slot={SLOT} task={task({ status: 'cancelled', stop_reason: 'memory_watchdog', can_cancel: false, can_read_output: false })} />)
    expect(screen.queryByTestId('tool-job-output')).toBeNull()
    expect(screen.queryByTestId('background-task-stop')).toBeNull()
    expect(screen.getByTestId('tool-job-cause')).toBeTruthy()
  })

  it.each([
    ['time_limit', 'Stopped at the 2-hour limit'],
    ['run_deadline', 'Stopped because its run ended or reached a limit'],
  ] as const)('says a %s stop was not the person', (stop_reason, label) => {
    mount(<ToolJobLine slot={SLOT} task={task({ status: 'cancelled', stop_reason, can_cancel: false, can_read_output: false })} />)
    expect(screen.getByTestId('tool-job-cause').textContent).toContain(label)
  })
})

describe('MoveToBackgroundBtn', () => {
  it('keeps the button after a moved answer and sends the call id', async () => {
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'moved', task_id: 'toolu_1' })
    mount(<MoveToBackgroundBtn slot={SLOT} toolCallId="toolu_1" />)
    fireEvent.click(screen.getByTestId('tool-move-bg-btn'))
    await flush()
    expect(api.backgroundTaskMove).toHaveBeenCalledWith(SLOT, 'toolu_1')
    expect(screen.queryByTestId('tool-move-bg-outcome')).toBeNull()
  })

  it('says the call already ended', async () => {
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'ended' })
    mount(<MoveToBackgroundBtn slot={SLOT} toolCallId="toolu_1" />)
    fireEvent.click(screen.getByTestId('tool-move-bg-btn'))
    await flush()
    expect(screen.getByTestId('tool-move-bg-outcome')).toBeTruthy()
    expect(screen.queryByTestId('tool-move-bg-btn')).toBeNull()
  })

  it('shows a move_failed answer as a notice that brings the button back', async () => {
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'move_failed' })
    mount(<MoveToBackgroundBtn slot={SLOT} toolCallId="toolu_1" />)
    fireEvent.click(screen.getByTestId('tool-move-bg-btn'))
    await flush()
    expect(screen.getByTestId('tool-move-bg-error')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(screen.getByTestId('tool-move-bg-btn')).toBeTruthy()
  })

  it('shows a failed request as a notice', async () => {
    vi.mocked(api.backgroundTaskMove).mockRejectedValue(new Error('HTTP 502'))
    mount(<MoveToBackgroundBtn slot={SLOT} toolCallId="toolu_1" />)
    fireEvent.click(screen.getByTestId('tool-move-bg-btn'))
    expect(await screen.findByTestId('tool-move-bg-error')).toBeTruthy()
    // The notice takes the row alone; dismissing it brings Move back.
    expect(screen.queryByTestId('tool-move-bg-btn')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(await screen.findByTestId('tool-move-bg-btn')).toBeTruthy()
  })
})

describe('taskFocus', () => {
  function Probe() {
    const f = useTaskFocus(SLOT)
    return <span data-testid="focus">{f ?? 'none'}</span>
  }

  it('publishes the focused task per chat and clears it', () => {
    render(<Probe />)
    expect(screen.getByTestId('focus').textContent).toBe('none')
    act(() => { focusTaskOutput(SLOT, 'toolu_1') })
    expect(screen.getByTestId('focus').textContent).toBe('toolu_1')
    act(() => { focusTaskOutput('chat-2', 'toolu_9') })
    expect(screen.getByTestId('focus').textContent).toBe('toolu_1')
    act(() => { clearTaskFocus(SLOT) })
    expect(screen.getByTestId('focus').textContent).toBe('none')
  })
})
