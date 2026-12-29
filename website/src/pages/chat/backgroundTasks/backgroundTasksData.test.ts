import { describe, expect, it } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'
import type { BackgroundTaskList } from '../../../api/client/backgroundTasks'
import { applyBackgroundTaskMessage, backgroundTasksKey, parseBackgroundTask, parseBackgroundTaskList, refetchAllBackgroundTasks, withTaskUpdate } from './backgroundTasksData'

const SLOT = 'chat-1'

function rec(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'toolu_1', slot: SLOT, backend: 'kas', kind: 'shell', description: 'pytest -q', status: 'running',
    stop_reason: null, started_at: '2026-12-16T10:00:00Z', ended_at: null, duration_ms: null, exit_code: null,
    tool_call_id: 'toolu_1', can_cancel: true, can_read_output: true, updated_at: '2026-12-16T10:00:00Z', ...over,
  }
}

describe('parseBackgroundTask', () => {
  it('reads a whole record', () => {
    const t = parseBackgroundTask(rec())
    expect(t).toMatchObject({ id: 'toolu_1', status: 'running', can_cancel: true, can_read_output: true, tool_call_id: 'toolu_1' })
  })

  it('refuses a record with no id or an unknown status', () => {
    expect(parseBackgroundTask(rec({ id: '' }))).toBeNull()
    expect(parseBackgroundTask(rec({ status: 'exploded' }))).toBeNull()
    expect(parseBackgroundTask('nope')).toBeNull()
  })

  it('offers Stop only on a running record that says it can', () => {
    expect(parseBackgroundTask(rec({ status: 'completed', can_cancel: true }))?.can_cancel).toBe(false)
    expect(parseBackgroundTask(rec({ can_cancel: 'yes' }))?.can_cancel).toBe(false)
  })

  it('keeps a known stop reason and drops an unknown one', () => {
    expect(parseBackgroundTask(rec({ status: 'cancelled', stop_reason: 'memory_watchdog' }))?.stop_reason).toBe('memory_watchdog')
    for (const reason of ['time_limit', 'run_deadline']) {
      expect(parseBackgroundTask(rec({ status: 'cancelled', stop_reason: reason }))?.stop_reason).toBe(reason)
    }
    expect(parseBackgroundTask(rec({ status: 'cancelled', stop_reason: 'gremlins' }))?.stop_reason).toBeNull()
  })
})

describe('parseBackgroundTaskList', () => {
  it('shows nothing and offers nothing while the gateway says off', () => {
    const list = parseBackgroundTaskList({ enabled: false, actions: { cancel: true, move: true, output: true }, tasks: [rec()] }, SLOT)
    expect(list.enabled).toBe(false)
    expect(list.tasks).toEqual([])
    expect(list.actions).toEqual({ cancel: false, move: false, output: false })
  })

  it('reads a body that is not a list as off', () => {
    expect(parseBackgroundTaskList(null, SLOT).enabled).toBe(false)
  })

  it('sorts newest start first and keeps the wake pause', () => {
    const list = parseBackgroundTaskList({
      enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true },
      wake_paused_until: '2026-12-16T11:00:00Z',
      tasks: [rec({ id: 'a', started_at: '2026-12-16T09:00:00Z' }), rec({ id: 'b', started_at: '2026-12-16T10:00:00Z' })],
    }, SLOT)
    expect(list.tasks.map(t => t.id)).toEqual(['b', 'a'])
    expect(list.wake_paused_until).toBe('2026-12-16T11:00:00Z')
  })
})

/** *n* records, the oldest first: each one starts a minute after the one before. */
function recs(n: number, prefix: string, status: string, from = 0): Record<string, unknown>[] {
  return Array.from({ length: n }, (_, i) => {
    const at = new Date(Date.UTC(2026, 11, 16, 0, from + i)).toISOString()
    return rec({ id: `${prefix}${i}`, status, started_at: at, ended_at: status === 'running' ? null : at })
  })
}

describe('the per-chat bound', () => {
  // The oldest running jobs start before every ended one, so a plain newest-first
  // cut at 100 is what would drop them.
  const running = recs(3, 'run-', 'running')
  const ended = recs(102, 'done-', 'completed', 10)

  it('keeps every running KAS job and only the newest ended ones', () => {
    const list = parseBackgroundTaskList({ enabled: true, actions: {}, tasks: [...running, ...ended] }, SLOT)
    const ids = list.tasks.map(t => t.id)
    expect(ids.filter(id => id.startsWith('run-'))).toEqual(['run-2', 'run-1', 'run-0'])
    // The running jobs take their room from the bound, as at the gateway.
    expect(ids.filter(id => id.startsWith('done-'))).toHaveLength(97)
    expect(ids).not.toContain('done-4')
    expect(ids).toContain('done-5')
    expect(ids[0]).toBe('done-101') // still newest start first
    expect(list.tasks.find(t => t.id === 'run-0')?.can_cancel).toBe(true)
  })

  it('keeps more running KAS jobs than the bound', () => {
    const list = parseBackgroundTaskList({ enabled: true, actions: {}, tasks: recs(105, 'run-', 'running') }, SLOT)
    expect(list.tasks).toHaveLength(105)
  })

  it('keeps the oldest running task through a live update', () => {
    const list = parseBackgroundTaskList({ enabled: true, actions: {}, tasks: [...running, ...ended.slice(0, 97)] }, SLOT)
    expect(list.tasks).toHaveLength(100)
    const newer = parseBackgroundTask(rec({ id: 'done-new', status: 'completed', started_at: '2026-12-17T00:00:00Z' }))!
    const next = withTaskUpdate(list, newer)
    expect(next?.tasks[0].id).toBe('done-new')
    expect(next?.tasks.map(t => t.id)).toContain('run-0')
    // As the gateway does, the oldest ended record makes room for the new one.
    expect(next?.tasks).toHaveLength(100)
    expect(next?.tasks.map(t => t.id)).not.toContain('done-0')
  })

  it('drops the oldest ended record when a new running KAS job joins a full list', () => {
    const list = parseBackgroundTaskList({ enabled: true, backend: 'kas', actions: {}, tasks: ended.slice(0, 100) }, SLOT)
    const started = parseBackgroundTask(rec({ id: 'run-new', started_at: '2026-12-17T00:00:00Z' }))!
    const next = withTaskUpdate(list, started)
    expect(next?.tasks).toHaveLength(100)
    expect(next?.tasks[0].id).toBe('run-new')
    expect(next?.tasks.map(t => t.id)).not.toContain('done-0')
  })

  it('bounds running records of a backend whose running rows the gateway drops', () => {
    const launched = recs(101, 'claude-', 'running').map(r => ({ ...r, backend: 'claude' }))
    const list = parseBackgroundTaskList({ enabled: true, backend: 'claude', actions: {}, tasks: launched }, SLOT)
    expect(list.tasks).toHaveLength(100)
    expect(list.tasks.map(t => t.id)).not.toContain('claude-0')
  })
})

describe('live updates', () => {
  const base = (): BackgroundTaskList => parseBackgroundTaskList({ enabled: true, actions: {}, tasks: [rec()] }, SLOT)

  it('replaces a record by id', () => {
    const next = withTaskUpdate(base(), parseBackgroundTask(rec({ status: 'failed', ended_at: '2026-12-16T10:05:00Z' }))!)
    expect(next?.tasks).toHaveLength(1)
    expect(next?.tasks[0].status).toBe('failed')
  })

  it('leaves an absent or disabled list as it is', () => {
    const t = parseBackgroundTask(rec())!
    expect(withTaskUpdate(undefined, t)).toBeUndefined()
    const off = parseBackgroundTaskList({ enabled: false }, SLOT)
    expect(withTaskUpdate(off, t)).toBe(off)
  })

  it('folds the three socket messages into the cache, and only those', () => {
    const qc = new QueryClient()
    qc.setQueryData(backgroundTasksKey(SLOT), base())
    expect(applyBackgroundTaskMessage(qc, 'background_task_update', { slot: SLOT, task: rec({ id: 'toolu_2', started_at: '2026-12-16T10:01:00Z' }) })).toBe(true)
    expect(qc.getQueryData<BackgroundTaskList>(backgroundTasksKey(SLOT))?.tasks.map(t => t.id)).toEqual(['toolu_2', 'toolu_1'])
    expect(applyBackgroundTaskMessage(qc, 'background_wake_state', { slot: SLOT, wake_paused_until: '2026-12-16T12:00:00Z' })).toBe(true)
    expect(qc.getQueryData<BackgroundTaskList>(backgroundTasksKey(SLOT))?.wake_paused_until).toBe('2026-12-16T12:00:00Z')
    expect(applyBackgroundTaskMessage(qc, 'tool_call', { slot: SLOT })).toBe(false)
  })
})

describe('the reconnect refresh', () => {
  it('reads each list again after a read that was in flight when the socket opened', async () => {
    const qc = new QueryClient()
    let calls = 0
    let answerFirst: (v: BackgroundTaskList) => void = () => {}
    const observer = new QueryObserver(qc, {
      queryKey: backgroundTasksKey(SLOT),
      queryFn: () => {
        calls += 1
        if (calls === 1) return new Promise<BackgroundTaskList>(r => { answerFirst = r })
        return Promise.resolve(parseBackgroundTaskList({ enabled: true, actions: {}, tasks: [rec({ status: 'completed', ended_at: '2026-12-16T10:05:00Z' })] }, SLOT))
      },
      staleTime: Infinity,
      retry: false,
    })
    const stop = observer.subscribe(() => {})
    await Promise.resolve()
    expect(calls).toBe(1)
    refetchAllBackgroundTasks(qc)
    // The read from before the gap lands with the task still running.
    answerFirst(parseBackgroundTaskList({ enabled: true, actions: {}, tasks: [rec()] }, SLOT))
    await new Promise(r => setTimeout(r, 0))
    await new Promise(r => setTimeout(r, 0))
    expect(calls).toBe(2)
    expect(qc.getQueryData<BackgroundTaskList>(backgroundTasksKey(SLOT))?.tasks[0].status).toBe('completed')
    stop()
  })
})
