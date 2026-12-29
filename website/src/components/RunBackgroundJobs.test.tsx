import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, focusManager, onlineManager } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import type { BackgroundTask } from '../api/client/backgroundTasks'
import RunBackgroundJobs from './RunBackgroundJobs'
import { ApiError } from '../api/apiError'
import { isRelayedPane } from '../lib/basePath'
import { i18nT } from '../i18n/t'
import { CALLER_CHANGED_EVENT } from '../api/callerChannel'

const L = (key: string, vars?: Record<string, unknown>) => i18nT(`components.runBackgroundJobs.${key}`, vars)

vi.mock('../lib/basePath', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../lib/basePath')>()
  return { ...mod, isRelayedPane: vi.fn(() => false) }
})
vi.mock('../api/client', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { runBackgroundJobs: vi.fn(), runBackgroundJobStop: vi.fn() } }
})

const job = (over: Partial<BackgroundTask>): BackgroundTask => ({
  id: 'j1', slot: '', backend: 'kas', kind: 'shell', description: 'npm test', status: 'running', stop_reason: null,
  started_at: null, ended_at: null, duration_ms: null, exit_code: null, tool_call_id: null,
  can_cancel: true, can_read_output: false, updated_at: '2026-12-20T00:00:00Z', ...over,
})

const list = vi.mocked(api.runBackgroundJobs)
const stop = vi.mocked(api.runBackgroundJobStop)

describe('RunBackgroundJobs', () => {
  beforeEach(() => {
    list.mockReset(); stop.mockReset()
    vi.mocked(isRelayedPane).mockReset().mockReturnValue(false)
  })
  // A test that times out mid-await skips its own `finally`: the clock goes back here too.
  afterEach(() => { vi.useRealTimers() })

  it('lists a run\'s jobs and stops only the one pressed', async () => {
    list.mockResolvedValue({ enabled: true, jobs: [job({}), job({ id: 'j0', description: 'lint', status: 'completed', can_cancel: false })] })
    stop.mockResolvedValue({ task_id: 'j1', confirmed: true })
    render(<RunBackgroundJobs source="cron" id="nightly" askAgent={false} />)
    await screen.findByTestId('run-background-jobs')
    expect(list).toHaveBeenCalledWith('cron', 'nightly', expect.any(AbortSignal))
    expect(screen.getAllByTestId('run-background-job')).toHaveLength(2)
    // Only the running job offers Stop.
    const buttons = screen.getAllByTestId('background-task-stop')
    expect(buttons).toHaveLength(1)
    fireEvent.click(buttons[0])
    await waitFor(() => expect(stop).toHaveBeenCalledWith('cron', 'nightly', 'j1'))
  })

  it('shows nothing while the gateway says off or the run has no job', async () => {
    list.mockResolvedValue({ enabled: false, jobs: [job({})] })
    const { container, rerender } = render(<RunBackgroundJobs source="spawn" id="ab12" askAgent={false} />)
    await waitFor(() => expect(list).toHaveBeenCalled())
    expect(container.innerHTML).toBe('')
    list.mockResolvedValue({ enabled: true, jobs: [] })
    rerender(<RunBackgroundJobs source="spawn" id="cd34" askAgent={false} />)
    await waitFor(() => expect(list).toHaveBeenCalledWith('spawn', 'cd34', expect.any(AbortSignal)))
    expect(container.innerHTML).toBe('')
  })

  it('says so when a stop fails', async () => {
    list.mockResolvedValue({ enabled: true, jobs: [job({})] })
    stop.mockRejectedValue(new Error('403'))
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent={false} />)
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    expect(await screen.findByTestId('run-background-jobs-stop-error')).toBeTruthy()
  })

  it('says so when a read fails, and clears it when a read lands', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      list.mockRejectedValueOnce(new Error('502')).mockResolvedValue({ enabled: true, jobs: [job({})] })
      render(<RunBackgroundJobs source="cron" id="nightly" askAgent={false} />)
      expect(await screen.findByTestId('run-background-jobs-read-error')).toBeTruthy()
      await vi.advanceTimersByTimeAsync(4100)
      await screen.findByTestId('run-background-job')
      expect(screen.queryByTestId('run-background-jobs-read-error')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('says the engine has not confirmed a stop it did not confirm', async () => {
    list.mockResolvedValue({ enabled: true, jobs: [job({})] })
    stop.mockResolvedValue({ task_id: 'j1', confirmed: false })
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent={false} />)
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    expect(await screen.findByTestId('run-background-jobs-stop-unconfirmed')).toBeTruthy()
    expect(screen.queryByTestId('run-background-jobs-stop-error')).toBeNull()
  })

  it.each([false, true])('keeps what a stop left after the job ends (unchecked: %s)', async (unchecked) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    list.mockResolvedValue({ enabled: true, jobs: [job({})] })
    stop.mockResolvedValue({
      task_id: 'j1', confirmed: false,
      ...(unchecked ? { left_unchecked: true } : {
        left_running: [{ pid: 42, cmd: 'sleep' }, { pid: 43, cmd: '' }], left_running_total: 5,
      }),
    })
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent={false} />)
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    const expected = unchecked ? L('stop_left_unchecked') : L('stop_left_running', { processes: '42 (sleep), 43, +3' })
    expect((await screen.findByTestId('run-background-jobs-stop-left')).textContent).toBe(expected)
    await waitFor(() => expect(screen.queryByTestId('background-task-stop')).toBeNull())
    expect(screen.queryByTestId('run-background-jobs-stop-unconfirmed')).toBeNull()
    list.mockResolvedValue({ enabled: true, jobs: [job({ status: 'cancelled', stop_reason: 'user', can_cancel: false })] })
    await vi.advanceTimersByTimeAsync(4100)
    await waitFor(() => expect(screen.queryByTestId('background-task-stop')).toBeNull())
    expect(screen.getByTestId('run-background-jobs-stop-left').textContent).toBe(expected)
    expect(screen.queryByTestId('run-background-jobs-stop-unconfirmed')).toBeNull()
  })

  it('keeps each pending Stop busy until its own answer lands', async () => {
    list.mockResolvedValue({ enabled: true, jobs: [job({}), job({ id: 'j2', description: 'build' })] })
    const answers: Record<string, (v: { confirmed: boolean }) => void> = {}
    stop.mockImplementation((_s, _i, taskId) => new Promise(res => { answers[taskId] = res }))
    render(<RunBackgroundJobs source="cron" id="nightly" askAgent={false} />)
    await screen.findAllByTestId('run-background-job')
    const [first, second] = screen.getAllByTestId('background-task-stop')
    fireEvent.click(first)
    fireEvent.click(second)
    await waitFor(() => expect(stop).toHaveBeenCalledTimes(2))
    // The second job's answer frees only the second job's button.
    answers.j2({ confirmed: false })
    await waitFor(() => expect(screen.getAllByTestId('background-task-stop')[1].getAttribute('aria-busy')).toBeNull())
    expect(screen.getAllByTestId('background-task-stop')[0].getAttribute('aria-busy')).toBe('true')
    answers.j1({ confirmed: false })
    await waitFor(() => expect(screen.getAllByTestId('background-task-stop')[0].getAttribute('aria-busy')).toBeNull())
  })

  it('offers the agent hand-off on a failure only where the host allows it', async () => {
    list.mockRejectedValue(new Error('502'))
    const { unmount } = render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
    const shown = await screen.findByTestId('run-background-jobs-read-error')
    expect(shown.textContent).toMatch(/ask the agent/i)
    unmount()
    render(<RunBackgroundJobs source="cron" id="nightly" askAgent={false} />)
    const held = await screen.findByTestId('run-background-jobs-read-error')
    expect(held.textContent).not.toMatch(/ask the agent/i)
  })

  it('clears the unconfirmed notice once a read shows the job no longer runs', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      list.mockResolvedValue({ enabled: true, jobs: [job({})] })
      stop.mockResolvedValue({ task_id: 'j1', confirmed: false })
      render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
      fireEvent.click(await screen.findByTestId('background-task-stop'))
      expect(await screen.findByTestId('run-background-jobs-stop-unconfirmed')).toBeTruthy()
      list.mockResolvedValue({ enabled: true, jobs: [job({ status: 'cancelled', stop_reason: 'user', can_cancel: false })] })
      await vi.advanceTimersByTimeAsync(4100)
      await waitFor(() => expect(screen.queryByTestId('run-background-jobs-stop-unconfirmed')).toBeNull())
      expect(screen.getByTestId('run-background-job-cause').textContent).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it('drops a Stop\'s earlier not-confirmed notice when it is pressed again', async () => {
    list.mockResolvedValue({ enabled: true, jobs: [job({})] })
    stop.mockResolvedValueOnce({ task_id: 'j1', confirmed: false }).mockRejectedValueOnce(new Error('409'))
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent={false} />)
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    expect(await screen.findByTestId('run-background-jobs-stop-unconfirmed')).toBeTruthy()
    fireEvent.click(screen.getByTestId('background-task-stop'))
    expect(await screen.findByTestId('run-background-jobs-stop-error')).toBeTruthy()
    expect(screen.queryByTestId('run-background-jobs-stop-unconfirmed')).toBeNull()
  })

  it('keeps one job\'s Stop failure when another job is stopped, and names each', async () => {
    list.mockResolvedValue({ enabled: true, jobs: [job({}), job({ id: 'j2', description: 'build' })] })
    stop.mockImplementation((_s, _i, taskId) => taskId === 'j1' ? Promise.reject(new Error('502')) : Promise.resolve({ task_id: 'j2', confirmed: true }))
    render(<RunBackgroundJobs source="cron" id="nightly" askAgent={false} />)
    await screen.findAllByTestId('run-background-job')
    expect(screen.getByTestId('run-background-jobs-scope').textContent).toBe(L('scope_note'))
    const [first, second] = screen.getAllByTestId('background-task-stop')
    fireEvent.click(first)
    const failed = await screen.findByTestId('run-background-jobs-stop-error')
    expect(failed.textContent).toContain(L('stop_failed_named', { name: 'npm test' }))
    fireEvent.click(second)
    await waitFor(() => expect(stop).toHaveBeenCalledWith('cron', 'nightly', 'j2'))
    // The first job's failure is still there after the second job's Stop.
    expect(screen.getAllByTestId('run-background-jobs-stop-error')).toHaveLength(1)
    expect(screen.getByTestId('run-background-jobs-stop-error').textContent).toContain('npm test')
  })

  it('shows a not-confirmed Stop on its own row', async () => {
    list.mockResolvedValue({ enabled: true, jobs: [job({}), job({ id: 'j2', description: 'build' })] })
    stop.mockImplementation((_s, _i, taskId) => Promise.resolve({ task_id: taskId, confirmed: taskId === 'j1' }))
    render(<RunBackgroundJobs source="cron" id="nightly" askAgent={false} />)
    await screen.findAllByTestId('run-background-job')
    fireEvent.click(screen.getAllByTestId('background-task-stop')[1])
    const note = await screen.findByTestId('run-background-jobs-stop-unconfirmed')
    expect(note.closest('[data-testid="run-background-job"]')?.textContent).toContain('build')
  })

  it('holds a confirmed Stop off until a later read shows the job', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    list.mockResolvedValue({ enabled: true, jobs: [job({})] })
    stop.mockResolvedValue({ task_id: 'j1', confirmed: true })
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    await waitFor(() => expect(screen.queryByTestId('background-task-stop')).toBeNull())
    // The read after the answer settles the row; a job still running offers Stop again.
    await vi.advanceTimersByTimeAsync(4100)
    expect(await screen.findByTestId('background-task-stop')).toBeTruthy()
    expect(stop).toHaveBeenCalledTimes(1)
  })

  it('says nothing of a late not-confirmed answer once the job has ended', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    list.mockResolvedValue({ enabled: true, jobs: [job({})] })
    let answer: (v: { confirmed: boolean }) => void = () => {}
    stop.mockImplementation(() => new Promise(res => { answer = res }))
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    list.mockResolvedValue({ enabled: true, jobs: [job({ status: 'completed', can_cancel: false })] })
    await vi.advanceTimersByTimeAsync(4100)
    await waitFor(() => expect(screen.getByTestId('background-task-status').textContent).not.toMatch(/running/i))
    answer({ confirmed: false })
    await waitFor(() => expect(stop).toHaveBeenCalled())
    await vi.advanceTimersByTimeAsync(10)
    expect(screen.queryByTestId('run-background-jobs-stop-unconfirmed')).toBeNull()
  })

  it('shows nothing and asks no more when only the run\'s owner may read it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    list.mockRejectedValue(new ApiError(403, 'owner only', JSON.stringify({ error: 'x', code: 'owner_only' })))
    // Under a provider, as in the app: it mounts the client, which hears focus and reconnect.
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
    const { container } = render(<QueryClientProvider client={client}><RunBackgroundJobs source="spawn" id="ab12" askAgent /></QueryClientProvider>)
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    await vi.advanceTimersByTimeAsync(10_000)
    expect(list).toHaveBeenCalledTimes(1)
    expect(container.innerHTML).toBe('')
    // Neither a return to the tab nor a reconnect asks again.
    act(() => { focusManager.setFocused(false); focusManager.setFocused(true) })
    act(() => { onlineManager.setOnline(false); onlineManager.setOnline(true) })
    await vi.advanceTimersByTimeAsync(100)
    focusManager.setFocused(undefined)
    expect(list).toHaveBeenCalledTimes(1)
  })

  it.each(['TimeoutError', 'AcceptedBodyUnreadable'])('says a Stop ending in %s left the outcome unknown, and keeps its Stop', async (name) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    list.mockResolvedValue({ enabled: true, jobs: [job({})] })
    stop.mockRejectedValue(Object.assign(new Error('x'), { name }))
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    const notice = await screen.findByTestId('run-background-jobs-stop-error')
    expect(notice.textContent).toContain(L('stop_unknown_named', { name: 'npm test' }))
    expect(screen.getByTestId('background-task-stop').getAttribute('aria-busy')).toBeNull()
    // The read that shows the job ended clears it.
    list.mockResolvedValue({ enabled: true, jobs: [job({ status: 'cancelled', stop_reason: 'user', can_cancel: false })] })
    await vi.advanceTimersByTimeAsync(4100)
    await waitFor(() => expect(screen.queryByTestId('run-background-jobs-stop-error')).toBeNull())
  })

  it('is read-only in a relayed pane', async () => {
    vi.mocked(isRelayedPane).mockReturnValue(true)
    try {
      list.mockResolvedValue({ enabled: true, jobs: [job({})] })
      render(<RunBackgroundJobs source="cron" id="nightly" askAgent={false} />)
      await screen.findByTestId('run-background-job')
      expect(screen.queryByTestId('background-task-stop')).toBeNull()
      expect(screen.queryByTestId('run-background-jobs-scope')).toBeNull()
    } finally {
      vi.mocked(isRelayedPane).mockReturnValue(false)
    }
  })

  it('hides jobs an earlier read showed once a read is refused as owner-only', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    list.mockResolvedValueOnce({ enabled: true, jobs: [job({})] })
      .mockRejectedValue(new ApiError(403, 'owner only', JSON.stringify({ error: 'x', code: 'owner_only' })))
    const { container } = render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
    await screen.findByTestId('run-background-job')
    await vi.advanceTimersByTimeAsync(4100)
    await waitFor(() => expect(container.innerHTML).toBe(''))
  })

  it('asks again after the caller changes, and lists the jobs once the owner is let in', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    list.mockRejectedValueOnce(new ApiError(403, 'owner only', JSON.stringify({ error: 'x', code: 'owner_only' })))
      .mockResolvedValue({ enabled: true, jobs: [job({})] })
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    await vi.advanceTimersByTimeAsync(10_000)
    expect(list).toHaveBeenCalledTimes(1)
    // A sign-in, here or in another tab, may make this browser the run's owner.
    act(() => { window.dispatchEvent(new Event(CALLER_CHANGED_EVENT)) })
    expect(await screen.findByTestId('run-background-job')).toBeTruthy()
    expect(list).toHaveBeenCalledTimes(2)
  })

  it('tells no late unknown Stop outcome beside a job a read already shows ended', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    list.mockResolvedValue({ enabled: true, jobs: [job({})] })
    let fail: (e: unknown) => void = () => {}
    stop.mockImplementation(() => new Promise((_res, rej) => { fail = rej }))
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    list.mockResolvedValue({ enabled: true, jobs: [job({ status: 'cancelled', stop_reason: 'user', can_cancel: false })] })
    await vi.advanceTimersByTimeAsync(4100)
    await waitFor(() => expect(screen.getByTestId('background-task-status').textContent).not.toMatch(/running/i))
    // The Stop's receipt times out only after that read.
    await act(async () => { fail(Object.assign(new Error('deadline exceeded'), { name: 'TimeoutError' })) })
    expect(screen.queryByTestId('run-background-jobs-stop-error')).toBeNull()
  })
})

