import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { ApiError } from './apiError'
import { pendingRefresh, RENEWAL_WAIT_MS, sessionRotations, type RefreshResult } from './refreshOnce'
import { readAfterRenewal, readQueryAfterRenewal } from './readAfterRenewal'

vi.mock('./refreshOnce', async importOriginal => ({
  ...(await importOriginal<typeof import('./refreshOnce')>()),
  pendingRefresh: vi.fn(),
  sessionRotations: vi.fn(),
}))

const renewal = vi.mocked(pendingRefresh)
const rotations = vi.mocked(sessionRotations)

// What the gateway answers once the dashboard sign-in has run out.
const signInRefused = () => new ApiError(403, 'Token required', '', true)
const renewed = (ok: boolean): RefreshResult => ({ ok, status: ok ? 200 : 401, body: null })

// Waiting for a renewal still running, through the real client, is covered where
// the reads use it: App.shell.mobileConnect.test.tsx, milestones.test.tsx and
// App.firstRunSignedOut.test.tsx.
describe('readAfterRenewal', () => {
  let rotated = 0
  beforeEach(() => {
    rotated = 0
    renewal.mockReset().mockReturnValue(null)
    rotations.mockReset().mockImplementation(() => rotated)
  })

  it('reads once more at once when a renewal has already rotated the session', async () => {
    const read = vi.fn<() => Promise<string>>()
      .mockImplementationOnce(() => { rotated++; return Promise.reject(signInRefused()) })
      .mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).resolves.toBe('ok')
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('reads once more at once when the session already rotated, without waiting on a later renewal', async () => {
    // A refusal from before that rotation answered late and started a second
    // renewal, which stalls: waiting on it would hold a read the renewed session can answer.
    renewal.mockReturnValue(new Promise<RefreshResult>(() => {}))
    const read = vi.fn<() => Promise<string>>()
      .mockImplementationOnce(() => { rotated++; return Promise.reject(signInRefused()) })
      .mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).resolves.toBe('ok')
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('reads once more after the renewal still running rotates the session', async () => {
    renewal.mockReturnValue(Promise.resolve(renewed(true)).then(r => { rotated++; return r }))
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(signInRefused()).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).resolves.toBe('ok')
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('does not read again when the renewal failed', async () => {
    renewal.mockReturnValue(Promise.resolve(renewed(false)))
    const refusal = signInRefused()
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(refusal).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).rejects.toBe(refusal)
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('does not read again when no renewal rotated the session since it went out, as while the banner is up', async () => {
    // With the banner up the client starts no renewal: a second read would carry
    // the same refused sign-in and add one more denial to the gateway's audit log.
    const refusal = signInRefused()
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(refusal).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).rejects.toBe(refusal)
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('hands the refusal back when the renewal has no answer within RENEWAL_WAIT_MS', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    renewal.mockReturnValue(new Promise<RefreshResult>(() => {}))
    const refusal = signInRefused()
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(refusal).mockResolvedValue('ok')
    const outcome = readAfterRenewal(read)
    const settled = vi.fn()
    outcome.then(settled, settled)
    await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS - 1)
    expect(settled).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    await expect(outcome).rejects.toBe(refusal)
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('stops waiting for the renewal when its reader gives up, and is not sent again', async () => {
    let answer: (result: RefreshResult) => void = () => {}
    renewal.mockReturnValue(new Promise<RefreshResult>(resolve => { answer = resolve }))
    const refusal = signInRefused()
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(refusal).mockResolvedValue('ok')
    const reader = new AbortController()
    const onLateRenewal = vi.fn()
    const outcome = readAfterRenewal(read, { signal: reader.signal, onLateRenewal })
    await Promise.resolve()
    reader.abort()
    await expect(outcome).rejects.toBe(refusal)
    rotated++
    answer(renewed(true))
    await Promise.resolve()
    expect(read).toHaveBeenCalledTimes(1)
    expect(onLateRenewal).not.toHaveBeenCalled()
  })

  it.each([
    ['once when the renewal it stopped waiting on rotates the session later', true, 1],
    ['not at all when that renewal fails later', false, 0],
  ])('calls onLateRenewal %s', async (_name, ok, calls) => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    let answer: (result: RefreshResult) => void = () => {}
    renewal.mockReturnValue(new Promise<RefreshResult>(resolve => { answer = resolve }))
    const onLateRenewal = vi.fn()
    const refusal = signInRefused()
    const outcome = readAfterRenewal(vi.fn<() => Promise<string>>().mockRejectedValue(refusal), { onLateRenewal })
    const settled = expect(outcome).rejects.toBe(refusal)
    await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS)
    await settled
    expect(onLateRenewal).not.toHaveBeenCalled()
    answer(renewed(ok))
    await vi.advanceTimersByTimeAsync(0)
    expect(onLateRenewal).toHaveBeenCalledTimes(calls)
  })

  it('does not call onLateRenewal for a renewal that answered within the wait', async () => {
    renewal.mockReturnValue(Promise.resolve(renewed(true)).then(r => { rotated++; return r }))
    const onLateRenewal = vi.fn()
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(signInRefused()).mockResolvedValue('ok')
    await expect(readAfterRenewal(read, { onLateRenewal })).resolves.toBe('ok')
    expect(onLateRenewal).not.toHaveBeenCalled()
  })

  it('does not count a rotation from before the read went out', async () => {
    rotated = 3
    const refusal = signInRefused()
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(refusal).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).rejects.toBe(refusal)
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('tries one more time only, so a sign-in that stays refused ends as a failed read', async () => {
    const read = vi.fn<() => Promise<string>>().mockImplementation(() => {
      rotated++
      return Promise.reject(signInRefused())
    })
    await expect(readAfterRenewal(read)).rejects.toBeInstanceOf(ApiError)
    expect(read).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['a gateway error', () => new Error('502')],
    ['a proxy sign-in page, which no renewal clears', () => new ApiError(403, 'sign in', '', true, true)],
  ])('does not read again after %s', async (_name, failure) => {
    rotated = 1
    const error = failure()
    const read = vi.fn<() => Promise<string>>().mockImplementationOnce(() => { rotated++; return Promise.reject(error) }).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).rejects.toBe(error)
    expect(read).toHaveBeenCalledTimes(1)
    expect(renewal).not.toHaveBeenCalled()
  })
})

describe('readQueryAfterRenewal', () => {
  let rotated = 0
  // Each refusal starts a renewal of its own, which answers when the test says.
  let answers: Array<(ok: boolean) => void> = []
  beforeEach(() => {
    rotated = 0
    answers = []
    rotations.mockReset().mockImplementation(() => rotated)
    renewal.mockReset().mockImplementation(() => new Promise<RefreshResult>(resolve => {
      answers.push(ok => {
        if (ok) rotated++
        resolve(renewed(ok))
      })
    }))
  })

  it('reads a failed query once after a late renewal until a read of it answers, so late renewals do not keep it going', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    // A proxy that drops the access cookie and passes the refresh cookie on:
    // every read is refused, every renewal rotates, and each answers after the wait.
    const read = vi.fn<() => Promise<string>>().mockRejectedValue(signInRefused())
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const observer = new QueryObserver(client, { queryKey: ['late'], queryFn: context => readQueryAfterRenewal(context, read) })
    onTestFinished(observer.subscribe(() => {}))
    const lateRenewal = async (index: number) => {
      await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS)
      expect(client.getQueryState(['late'])?.status).toBe('error')
      answers[index](true)
      await vi.advanceTimersByTimeAsync(0)
    }

    await lateRenewal(0)
    // The late renewal reads the query once more, and the gateway refuses it again.
    expect(read).toHaveBeenCalledTimes(2)
    await lateRenewal(1)
    // That read's own renewal answers late too: the late read is spent.
    expect(read).toHaveBeenCalledTimes(2)
    expect(answers).toHaveLength(2)

    // A read that answers gives the query its late read back.
    read.mockResolvedValueOnce('ok')
    await observer.refetch()
    expect(client.getQueryState(['late'])?.status).toBe('success')
    void observer.refetch()
    await lateRenewal(2)
    expect(read).toHaveBeenCalledTimes(5)
  })
})
