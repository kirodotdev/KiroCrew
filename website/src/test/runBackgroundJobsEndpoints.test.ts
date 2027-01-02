import { describe, expect, it, onTestFinished, vi } from 'vitest'
import type { ClientTransport } from '../api/client/transport'
import { withDeadline, type DeadlineOptions } from '../lib/withDeadline'
import { createRunBackgroundJobsEndpoints, RUN_JOB_STOP_DEADLINE_MS, RUN_JOBS_READ_DEADLINE_MS } from '../api/client/runBackgroundJobs'

/** A transport whose deadline helper records how it was called and runs the real one. */
function fakeTransport(send: (url: string, init?: RequestInit) => Promise<Response> = async () => new Response('{}')) {
  const calls: Array<{ ms: number; endpoint: string; outer: AbortSignal | undefined }> = []
  const t = {
    get: vi.fn(async () => new Response('{}')),
    jfetch: vi.fn(send),
    jAccepted: vi.fn(async () => ({ ok: 'accepted' })),
    jRunBackgroundJobs: vi.fn(async () => ({ ok: 'list' })),
    sessionKeyHeader: { 'X-Session-Key': 'dashboard:ui' },
    withJournaledDeadline: <T,>(ms: number, outer: AbortSignal | undefined, endpoint: string, attempt: (s: AbortSignal) => Promise<T>, options?: DeadlineOptions) => {
      calls.push({ ms, endpoint, outer })
      return withDeadline(ms, outer, attempt, options)
    },
  }
  return { t, calls, transport: t as unknown as ClientTransport }
}

describe('run background-job endpoints', () => {
  it('bounds a list read, body included, and parses it without journaling owner_only', async () => {
    const { t, calls, transport } = fakeTransport()
    const outer = new AbortController().signal
    await createRunBackgroundJobsEndpoints(transport).runBackgroundJobs.runBackgroundJobs('spawn', 'ab12', outer)
    expect(calls).toEqual([{ ms: RUN_JOBS_READ_DEADLINE_MS, endpoint: '/api/spawn/ab12/background-jobs', outer }])
    expect(t.jRunBackgroundJobs).toHaveBeenCalledTimes(1)
  })

  it('sends a Stop once, with a signal, and reads its receipt as one', async () => {
    const { t, transport } = fakeTransport()
    await createRunBackgroundJobsEndpoints(transport).runBackgroundJobs.runBackgroundJobStop('cron', 'nightly', 'j1')
    expect(RUN_JOB_STOP_DEADLINE_MS).toBeGreaterThan(75_000)
    expect(t.jfetch).toHaveBeenCalledTimes(1)
    const [url, init] = t.jfetch.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/crons/nightly/background-jobs/j1/stop')
    expect(init.method).toBe('POST')
    expect(init.signal).toBeInstanceOf(AbortSignal)
    expect(t.jAccepted).toHaveBeenCalledTimes(1)
  })

  it('aborts a Stop whose answer never comes at the deadline, and journals it once', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const errorReport = await import('../utils/errorReport')
    errorReport.__resetErrorJournalForTests()
    let aborted = false
    const { transport } = fakeTransport((_url, init) => new Promise((_res, rej) => {
      init?.signal?.addEventListener('abort', () => { aborted = true; rej(init.signal?.reason) })
    }))
    let caught: unknown = null
    void createRunBackgroundJobsEndpoints(transport).runBackgroundJobs.runBackgroundJobStop('spawn', 'ab12', 'j1')
      .then(() => {}, (e: unknown) => { caught = e })
    await vi.advanceTimersByTimeAsync(RUN_JOB_STOP_DEADLINE_MS + 10)
    expect(aborted).toBe(true)
    expect((caught as Error).name).toBe('TimeoutError')
    expect(errorReport.attachedReport(caught)).toMatchObject({ endpoint: '/api/spawn/ab12/background-jobs/j1/stop', method: 'POST', code: 'timeout' })
    expect(errorReport.recentErrors()).toHaveLength(1)
  })

  it('journals each lost Stop receipt on its own Stop, never another job\'s', async () => {
    const { AcceptedBodyUnreadable } = await import('../api/apiError')
    const errorReport = await import('../utils/errorReport')
    errorReport.__resetErrorJournalForTests()
    const { t, transport } = fakeTransport(async () => new Response('{', { status: 202 }))
    t.jAccepted.mockImplementation(async () => { throw new AcceptedBodyUnreadable(new Error('cut')) })
    const ep = createRunBackgroundJobsEndpoints(transport).runBackgroundJobs
    const first = await ep.runBackgroundJobStop('cron', 'nightly', 'j1').then(() => null, (e: unknown) => e)
    const second = await ep.runBackgroundJobStop('cron', 'nightly', 'j2').then(() => null, (e: unknown) => e)
    expect((first as Error).name).toBe('AcceptedBodyUnreadable')
    expect(errorReport.attachedReport(first)).toMatchObject({ endpoint: '/api/crons/nightly/background-jobs/j1/stop', status: 202, method: 'POST' })
    expect(errorReport.attachedReport(second)).toMatchObject({ endpoint: '/api/crons/nightly/background-jobs/j2/stop', status: 202, method: 'POST' })
    expect(errorReport.recentErrors()).toHaveLength(2)
  })

  it('journals a receipt the deadline cut once, with the 202 its headers gave', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { AcceptedBodyUnreadable } = await import('../api/apiError')
    const errorReport = await import('../utils/errorReport')
    errorReport.__resetErrorJournalForTests()
    const { t, transport } = fakeTransport(async () => new Response('{}', { status: 202 }))
    // The body read never ends until the deadline's abort.
    t.jAccepted.mockImplementationOnce(() => new Promise((_res, rej) => setTimeout(() => rej(new AcceptedBodyUnreadable(new Error('aborted'))), RUN_JOB_STOP_DEADLINE_MS + 5)))
    let caught: unknown = null
    void createRunBackgroundJobsEndpoints(transport).runBackgroundJobs.runBackgroundJobStop('spawn', 'ab12', 'j1')
      .then(() => {}, (e: unknown) => { caught = e })
    await vi.advanceTimersByTimeAsync(RUN_JOB_STOP_DEADLINE_MS + 10)
    expect((caught as Error).name).toBe('TimeoutError')
    expect(errorReport.attachedReport(caught)).toMatchObject({ status: 202, method: 'POST', code: 'timeout' })
    expect(errorReport.recentErrors()).toHaveLength(1)
  })

  it('keeps a refused Stop and a refused read as refusals when the deadline cuts their body', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { ApiError } = await import('../api/apiError')
    const { t, transport } = fakeTransport(async () => new Response('{', { status: 409 }))
    // The status arrived; the body read ends only when the deadline's abort cuts it.
    const refusal = (ms: number) => () => new Promise<never>((_res, rej) => setTimeout(() => rej(new ApiError(409, 'Conflict')), ms + 5))
    t.jAccepted.mockImplementationOnce(refusal(RUN_JOB_STOP_DEADLINE_MS))
    t.jRunBackgroundJobs.mockImplementationOnce(refusal(RUN_JOBS_READ_DEADLINE_MS))
    const ep = createRunBackgroundJobsEndpoints(transport).runBackgroundJobs
    let stopped: unknown = null
    let read: unknown = null
    void ep.runBackgroundJobStop('spawn', 'ab12', 'j1').then(() => {}, (e: unknown) => { stopped = e })
    void ep.runBackgroundJobs('spawn', 'ab12').then(() => {}, (e: unknown) => { read = e })
    await vi.advanceTimersByTimeAsync(RUN_JOB_STOP_DEADLINE_MS + 10)
    expect(stopped).toBeInstanceOf(ApiError)
    expect((stopped as InstanceType<typeof ApiError>).status).toBe(409)
    expect(read).toBeInstanceOf(ApiError)
  })

  it('carries the refusal header on a list read whose body the deadline cut, unjournaled', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers(); vi.unstubAllGlobals() })
    const { api } = await import('../api/client')
    const errorReport = await import('../utils/errorReport')
    // The headers arrive; the body never does, until the deadline's abort.
    const stalled = (headers: Record<string, string>) => vi.fn(async (_url: unknown, init?: RequestInit) => new Response(new ReadableStream({
      start(c) { init?.signal?.addEventListener('abort', () => c.error(new Error('aborted'))) },
    }), { status: 403, headers }))
    const read = async (headers: Record<string, string>) => {
      errorReport.__resetErrorJournalForTests()
      vi.stubGlobal('fetch', stalled(headers))
      let caught: unknown = null
      void api.runBackgroundJobs('spawn', 'ab12').then(() => {}, (e: unknown) => { caught = e })
      await vi.advanceTimersByTimeAsync(RUN_JOBS_READ_DEADLINE_MS + 10)
      return { caught, journaled: errorReport.recentErrors().length }
    }
    expect(await read({ 'X-Crew-Refusal': 'owner_only' })).toMatchObject({ caught: { name: 'ApiError', status: 403, refusal: 'owner_only' }, journaled: 0 })
    expect(await read({})).toMatchObject({ caught: { name: 'ApiError', status: 403, refusal: '' }, journaled: 1 })
  })

  it('times out a refusal whose body the deadline cut, unless the bound keeps refusals', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { ApiError } = await import('../api/apiError')
    const refused = () => new Promise<never>((_res, rej) => setTimeout(() => rej(new ApiError(503, 'Service Unavailable')), 105))
    let plain: unknown = null
    let kept: unknown = null
    void withDeadline(100, undefined, refused).then(() => {}, (e: unknown) => { plain = e })
    void withDeadline(100, undefined, refused, { keepRefusal: true }).then(() => {}, (e: unknown) => { kept = e })
    await vi.advanceTimersByTimeAsync(110)
    // Other bounded reads still name the timeout: their notices explain it.
    expect((plain as Error).name).toBe('TimeoutError')
    expect(kept).toBeInstanceOf(ApiError)
  })
})
