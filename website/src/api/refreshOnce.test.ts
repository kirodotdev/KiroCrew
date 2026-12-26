/**
 * The shared renewal counts only the exchanges that rotated the session, and runs
 * until it settles however long that takes: a rotation the gateway committed must
 * still install its cookies, and a late 401 must still reach the scheduler. A read
 * that waits on it (`waitForRefresh`) waits a bounded time instead.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { pendingRefresh, refreshOnce, RENEWAL_WAIT_MS, sessionRotations, waitForRefresh } from './refreshOnce'

const never = <T>() => new Promise<T>(() => {})
const answer = (status: number, json: () => Promise<unknown> = async () => ({})) =>
  ({ ok: status >= 200 && status < 300, status, json } as unknown as Response)

describe('refreshOnce', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  beforeEach(() => {
    vi.useFakeTimers()
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    vi.spyOn(console, 'info').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
  })
  afterEach(() => {
    fetchMock.mockReset()
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('keeps a slow exchange in flight, unaborted, until its late answer rotates the session', async () => {
    let respond: (r: Response) => void = () => {}
    fetchMock.mockImplementation(() => new Promise<Response>(resolve => { respond = resolve }))
    const before = sessionRotations()
    const renewal = refreshOnce()

    await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS * 3)
    expect(pendingRefresh()).toBe(renewal)
    const init = fetchMock.mock.calls[0][1] as RequestInit
    expect(init.signal).toBeUndefined()

    respond(answer(200, async () => ({ session_exp: 1 })))
    await expect(renewal).resolves.toEqual({ ok: true, status: 200, body: { session_exp: 1 } })
    expect(sessionRotations()).toBe(before + 1)
    expect(pendingRefresh()).toBeNull()
  })

  it('hands a late refusal body to its caller, so the scheduler still sees a revoked chain', async () => {
    let body: (v: unknown) => void = () => {}
    fetchMock.mockResolvedValue(answer(401, () => new Promise(resolve => { body = resolve })))
    const renewal = refreshOnce()
    await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS * 3)
    body({ error: 'refresh_chain_revoked' })
    await expect(renewal).resolves.toEqual({ ok: false, status: 401, body: { error: 'refresh_chain_revoked' } })
  })

  it('counts a rotation once, and a refused or failed exchange not at all', async () => {
    const before = sessionRotations()
    fetchMock.mockResolvedValueOnce(answer(200, async () => ({ session_exp: 1 })))
    await expect(refreshOnce()).resolves.toEqual({ ok: true, status: 200, body: { session_exp: 1 } })
    expect(sessionRotations()).toBe(before + 1)

    for (const status of [401, 429, 503]) {
      fetchMock.mockResolvedValueOnce(answer(status))
      await refreshOnce()
    }
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await expect(refreshOnce()).resolves.toEqual({ ok: false, status: 0, body: null })
    expect(sessionRotations()).toBe(before + 1)
  })
})

describe('waitForRefresh', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('answers null once the renewal has not answered within RENEWAL_WAIT_MS', async () => {
    const waited = vi.fn()
    void waitForRefresh(never()).then(waited)
    await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS - 1)
    expect(waited).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(waited).toHaveBeenCalledWith(null)
  })

  it('answers the renewal that settles first, and leaves no timer behind', async () => {
    const result = { ok: true, status: 200, body: null }
    await expect(waitForRefresh(Promise.resolve(result))).resolves.toBe(result)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('holds one handler on a stalled renewal however many waits on it time out', async () => {
    const stalled = never<{ ok: boolean; status: number; body: unknown }>()
    const handlers = vi.spyOn(stalled, 'then')
    for (let attempt = 0; attempt < 5; attempt++) {
      const waited = waitForRefresh(stalled, () => {})
      await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS)
      await expect(waited).resolves.toBeNull()
    }
    expect(handlers).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('runs a late recovery once per key, after the timed-out renewal rotates the session', async () => {
    let answer: (result: { ok: boolean; status: number; body: unknown }) => void = () => {}
    const renewal = new Promise<{ ok: boolean; status: number; body: unknown }>(resolve => { answer = resolve })
    const query = vi.fn()
    const other = vi.fn()
    for (let attempt = 0; attempt < 3; attempt++) {
      void waitForRefresh(renewal, query, 'query')
      await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS)
    }
    void waitForRefresh(renewal, other)
    await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS)
    expect(query).not.toHaveBeenCalled()

    answer({ ok: true, status: 200, body: null })
    await vi.advanceTimersByTimeAsync(0)
    expect(query).toHaveBeenCalledTimes(1)
    expect(other).toHaveBeenCalledTimes(1)
  })

  it('runs no late recovery when the renewal fails, nor for a wait it answered in time', async () => {
    let answer: (result: { ok: boolean; status: number; body: unknown }) => void = () => {}
    const renewal = new Promise<{ ok: boolean; status: number; body: unknown }>(resolve => { answer = resolve })
    const recover = vi.fn()
    void waitForRefresh(renewal, recover)
    await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS)
    answer({ ok: false, status: 401, body: null })
    await vi.advanceTimersByTimeAsync(0)
    expect(recover).not.toHaveBeenCalled()

    const inTime = vi.fn()
    await expect(waitForRefresh(Promise.resolve({ ok: true, status: 200, body: null }), inTime)).resolves.toMatchObject({ ok: true })
    expect(inTime).not.toHaveBeenCalled()
  })
})
