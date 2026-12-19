import { describe, it, expect, onTestFinished, vi } from 'vitest'
import { withDeadline } from '../lib/withDeadline'
import { isDeadlineError, retryPolicy } from '../api/queryClient'
import {
  api,
  BROWSE_FILES_TIMEOUT_MS,
  FILE_SEARCH_TIMEOUT_MS,
} from '../api/client'
import { searchErrorCause } from '../lib/searchErrorCause'
import { ApiError } from '../api/apiError'
import { __resetErrorJournalForTests, recentErrors } from '../utils/errorReport'

/** A request that settles ONLY when its signal aborts — a wedged endpoint. */
const neverArrives = (signal: AbortSignal) => new Promise<string>((_res, rej) => {
  if (signal.aborted) return rej(signal.reason)
  signal.addEventListener('abort', () => rej(signal.reason), { once: true })
})

const name = (e: unknown) => (e as Error)?.name

/**
 * Executable form of this module's stated MUST: every bound has to reject with a
 * `TimeoutError`-named `Error`. Asserted on a hand-built rejection, NOT one from `withDeadline`,
 * because the point is to hold every later bound to it — a pin that only exercises this module
 * would still pass while a new bound rejected with a shape none of these three consumers recognise.
 */
describe('the rejection shape every bound must satisfy', () => {
  const conforming = () => Object.assign(new Error('deadline exceeded'), { name: 'TimeoutError' })

  it('is recognised as a deadline, so the notice can name a timeout apart from a failure', () => {
    expect(isDeadlineError(conforming())).toBe(true)
  })

  it('classifies as timed_out, which is the cause every notice added here keys on', () => {
    expect(searchErrorCause(conforming())).toBe('timed_out')
  })

  it('is not retried, so the bound is not silently doubled by a second attempt', () => {
    expect(retryPolicy(0, conforming())).toBe(false)
  })

  describe('a shape that drifts off the contract', () => {
    // Both are plausible rejections for a new bound to reach for.
    const abortShaped = () => new DOMException('aborted', 'AbortError')
    const plainError = () => new Error('deadline exceeded')

    it.each([
      ['an AbortError DOMException', abortShaped],
      ['an Error carrying no TimeoutError name', plainError],
    ])('degrades %s to the generic failed copy and retries it', (_label, make) => {
      expect(isDeadlineError(make())).toBe(false)
      expect(searchErrorCause(make())).toBe('failed')
      expect(retryPolicy(0, make())).toBe(true)
    })
  })
})

/**
 * The listing endpoints answer a path that resolves to a non-directory with a coded 400. A
 * codeless body would fall to `failed` -- the recoverable arm, whose copy offers a Refresh that
 * re-asks the same path and gets the same refusal -- so the code has to take the permanent arm.
 */
describe('searchErrorCause on the listing endpoints\' not_a_directory refusal', () => {
  const refusal = (body: object) => new ApiError(400, 'Not a directory', JSON.stringify(body))

  it('classifies a coded not_a_directory as root_missing, the permanent arm', () => {
    expect(searchErrorCause(refusal({ error: 'Not a directory', code: 'not_a_directory', path: '/x' })))
      .toBe('root_missing')
  })

  it('still degrades the codeless spelling to failed, which is what the code exists to avoid', () => {
    expect(searchErrorCause(refusal({ error: 'Not a directory', path: '/x' }))).toBe('failed')
  })
})

type JournaledRead = [label: string, timeout: number, endpoint: string, call: () => Promise<unknown>]

const journaledReads: JournaledRead[] = [
  ['recent projects', BROWSE_FILES_TIMEOUT_MS, '/api/recent-projects', () => api.recentProjects()],
  ['directory browser', BROWSE_FILES_TIMEOUT_MS, '/api/browse-dirs', () => api.browseDirs('/root')],
  ['drive browser', BROWSE_FILES_TIMEOUT_MS, '/api/browse-dirs', () => api.browseDrives()],
  ['folder panel', BROWSE_FILES_TIMEOUT_MS, '/api/browse-files', () => api.browseFiles('/root')],
  ['project tree', FILE_SEARCH_TIMEOUT_MS, '/api/project/tree', () => api.projectTree('/root')],
  ['file search', FILE_SEARCH_TIMEOUT_MS, '/api/file-search', () => api.fileSearch('needle', '/root')],
]

describe('client deadline journal', () => {
  it.each(journaledReads)('%s journals its endpoint before rejecting', async (_label, timeout, endpoint, call) => {
    vi.useFakeTimers()
    __resetErrorJournalForTests()
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation((_input, init) => (
      new Promise<Response>((_resolve, reject) => {
        const signal = init?.signal
        if (!signal) return reject(new Error('deadline test request had no signal'))
        if (signal.aborted) return reject(signal.reason)
        signal.addEventListener('abort', () => reject(signal.reason), { once: true })
      })
    ))

    try {
      const result = call().then(
        value => ({ value, error: undefined }),
        error => ({ value: undefined, error }),
      )
      await vi.advanceTimersByTimeAsync(timeout)
      const { error } = await result

      expect(error).toMatchObject({ name: 'TimeoutError', message: 'deadline exceeded' })
      expect(fetchMock).toHaveBeenCalledTimes(1)
      expect(recentErrors()).toHaveLength(1)
      expect(recentErrors()[0]).toMatchObject({
        source: 'api',
        message: 'deadline exceeded',
        code: 'timeout',
        endpoint,
      })
    } finally {
      fetchMock.mockRestore()
      __resetErrorJournalForTests()
      vi.useRealTimers()
    }
  })
})

describe('withDeadline', () => {
  it('rejects with TimeoutError when the attempt never settles on its own', async () => {
    // A pending promise becomes a settled rejection, which is what a
    // "has this settled?" gate needs to move on.
    await expect(withDeadline(20, undefined, neverArrives)).rejects.toSatisfy(
      e => name(e) === 'TimeoutError')
  })

  it('rejects with TimeoutError when the attempt ignores its signal', async () => {
    // A step after the fetch (an auth refusal awaiting the shared refresh) never sees the abort.
    await expect(withDeadline(20, undefined, () => new Promise<never>(() => {}))).rejects.toSatisfy(
      e => name(e) === 'TimeoutError')
  })

  it('resolves untouched when the attempt beats the deadline', async () => {
    await expect(withDeadline(5_000, undefined, () => Promise.resolve('ok'))).resolves.toBe('ok')
  })

  it('passes the attempt a signal that is live, not pre-aborted', async () => {
    let seen: AbortSignal | undefined
    await withDeadline(5_000, undefined, s => { seen = s; return Promise.resolve(1) })
    expect(seen).toBeInstanceOf(AbortSignal)
    expect(seen!.aborted).toBe(false)
  })

  it('propagates the outer signal, so unmount/cancel still aborts the request', async () => {
    const ac = new AbortController()
    const p = withDeadline(5_000, ac.signal, neverArrives)
    ac.abort(new DOMException('unmounted', 'AbortError'))
    await expect(p).rejects.toSatisfy(e => name(e) === 'AbortError')
  })

  it('honours an outer signal that was ALREADY aborted before the call', async () => {
    // A listener added after the fact never fires, so without the up-front
    // check this would sit out the full deadline on an abandoned request.
    const ac = new AbortController()
    ac.abort(new DOMException('gone', 'AbortError'))
    await expect(withDeadline(5_000, ac.signal, neverArrives)).rejects.toSatisfy(
      e => name(e) === 'AbortError')
  })

  it('clears the deadline timer once the attempt resolves', async () => {
    // `AbortSignal.timeout` cannot: it exposes no handle, so a 15s timer
    // outlives every successful call (measured: +10s on a teardown drain).
    const clear = vi.spyOn(globalThis, 'clearTimeout')
    await withDeadline(5_000, undefined, () => Promise.resolve('ok'))
    expect(clear).toHaveBeenCalled()
    clear.mockRestore()
  })

  it('clears the deadline timer when the attempt REJECTS', async () => {
    const clear = vi.spyOn(globalThis, 'clearTimeout')
    await expect(withDeadline(5_000, undefined, () => Promise.reject(new Error('boom'))))
      .rejects.toThrow('boom')
    expect(clear).toHaveBeenCalled()
    clear.mockRestore()
  })

  it('clears the deadline timer when the attempt throws SYNCHRONOUSLY', () => {
    // A sync throw skips the promise `finally`, so it leaks a timer without
    // its own cleanup path.
    const clear = vi.spyOn(globalThis, 'clearTimeout')
    expect(() => withDeadline(5_000, undefined, () => { throw new Error('sync') }))
      .toThrow('sync')
    expect(clear).toHaveBeenCalled()
    clear.mockRestore()
  })

  it('rejects with TimeoutError when the attempt answers its abort with a plain AbortError', async () => {
    // Chromium aborting a body read that has started drops the reason.
    const dropsReason = (signal: AbortSignal) => new Promise<string>((_res, rej) => {
      signal.addEventListener('abort', () => rej(new DOMException('The user aborted a request.', 'AbortError')), { once: true })
    })
    await expect(withDeadline(20, undefined, dropsReason)).rejects.toSatisfy(
      e => name(e) === 'TimeoutError')
  })

  it('keeps an outer cancel an AbortError when the attempt only settles after the deadline', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const ac = new AbortController()
    let settle!: () => void
    const late = () => new Promise<string>((_res, rej) => { settle = () => rej(new DOMException('aborted', 'AbortError')) })
    const p = withDeadline(1_000, ac.signal, late)
    const outcome = p.then(() => 'resolved', (e: unknown) => name(e))
    ac.abort(new DOMException('switched', 'AbortError'))
    await vi.advanceTimersByTimeAsync(2_000)
    settle()
    expect(await outcome).toBe('AbortError')
  })

  it('keeps an outer cancel an AbortError when the attempt drops the reason', async () => {
    const ac = new AbortController()
    const dropsReason = (signal: AbortSignal) => new Promise<string>((_res, rej) => {
      signal.addEventListener('abort', () => rej(new DOMException('The user aborted a request.', 'AbortError')), { once: true })
    })
    const p = withDeadline(5_000, ac.signal, dropsReason)
    ac.abort(new DOMException('switched', 'AbortError'))
    await expect(p).rejects.toSatisfy(e => name(e) === 'AbortError')
  })

  it('detaches its abort listener from the outer signal once settled', async () => {
    // A react-query signal outlives one fetch, so a listener left attached
    // keeps this controller reachable for the query's whole life.
    const ac = new AbortController()
    const remove = vi.spyOn(ac.signal, 'removeEventListener')
    await withDeadline(5_000, ac.signal, () => Promise.resolve('ok'))
    expect(remove).toHaveBeenCalledWith('abort', expect.any(Function))
    remove.mockRestore()
  })
})
