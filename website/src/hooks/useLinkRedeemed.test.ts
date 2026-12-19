/**
 * useLinkRedeemed — the wait for a phone to open the code on screen.
 *
 * Pins when the dashboard asks the gateway and when it stops: nothing before a
 * code exists, one read as the code appears and then at a widening interval
 * while it can still be used, and no more once it was used, its click window
 * closed, or the gateway refused. A read that failed in passing is asked again,
 * and coming back to the tab asks once more.
 */
import { createElement, type ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider, focusManager } from '@tanstack/react-query'

const mocks = vi.hoisted(() => ({ mobileLinkStatus: vi.fn() }))
vi.mock('../api/client', () => ({ api: mocks }))

import { LINK_STATUS_POLL_MS, linkStatusPollMs, useLinkRedeemed } from './useLinkRedeemed'

const URL_A = 'https://host.example/?token=aaa.sig'
const URL_B = 'https://host.example/?token=bbb.sig'

/** A rejection shaped like the client's `ApiError` for an HTTP `status`. */
const refusal = (status: number) => Object.assign(new Error(`HTTP ${status}`), { status })

/** Let a read that has started settle and its answer reach the hook. */
const firstRead = () => act(() => vi.advanceTimersByTimeAsync(1))
/** Let one poll interval pass and its read settle. */
const poll = async () => {
  await act(() => vi.advanceTimersByTimeAsync(LINK_STATUS_POLL_MS))
  await firstRead()
}

/** The hook under a query client of its own. */
function mountHook(url: string | undefined, windowSecs = 300) {
  const client = new QueryClient()
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children)
  return renderHook(({ url }) => useLinkRedeemed(url, windowSecs), {
    wrapper,
    initialProps: { url },
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  mocks.mobileLinkStatus.mockReset()
  mocks.mobileLinkStatus.mockResolvedValue({ redeemed: false })
})

afterEach(() => {
  focusManager.setFocused(undefined)
  vi.useRealTimers()
})

describe('useLinkRedeemed', () => {
  it('asks nothing while there is no code', async () => {
    const { result } = mountHook(undefined)
    await poll()
    expect(result.current.redeemed).toBe(false)
    expect(mocks.mobileLinkStatus).not.toHaveBeenCalled()
  })

  it('asks nothing for a URL that carries no token', async () => {
    mountHook('https://host.example/')
    await poll()
    expect(mocks.mobileLinkStatus).not.toHaveBeenCalled()
  })

  it('polls with the link token and turns true once it was used, then stops', async () => {
    const { result } = mountHook(URL_A)
    await firstRead()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledWith('aaa.sig')
    expect(result.current.redeemed).toBe(false)

    mocks.mobileLinkStatus.mockResolvedValue({ redeemed: true })
    await poll()
    expect(result.current.redeemed).toBe(true)

    const calls = mocks.mobileLinkStatus.mock.calls.length
    await poll()
    await poll()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(calls)
  })

  it('stops asking once the click window has closed', async () => {
    mountHook(URL_A, 5)
    await firstRead()
    for (let i = 0; i < 10; i++) await poll()
    // 5s window at one read per 2s: reads at 0s, 2s, 4s and 6s, then no more.
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(4)
  })

  it.each([404, 401, 403])('stops asking once the gateway refuses with %i', async status => {
    mocks.mobileLinkStatus.mockRejectedValue(refusal(status))
    const { result } = mountHook(URL_A)
    await firstRead()
    for (let i = 0; i < 4; i++) await poll()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(1)
    expect(result.current.redeemed).toBe(false)
  })

  it('stops asking, and says why, when a proxy wants an interactive sign-in', async () => {
    const challenge = Object.assign(refusal(403), { authRequired: true, edgeChallenge: true })
    mocks.mobileLinkStatus.mockRejectedValue(challenge)
    const { result } = mountHook(URL_A)
    await firstRead()
    for (let i = 0; i < 4; i++) await poll()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(1)
    expect(result.current).toEqual({ redeemed: false, error: challenge })
  })

  it('stops asking when a later read is refused, not only the first', async () => {
    const { result } = mountHook(URL_A)
    await firstRead()
    mocks.mobileLinkStatus.mockRejectedValue(refusal(404))
    await poll()
    const calls = mocks.mobileLinkStatus.mock.calls.length
    for (let i = 0; i < 4; i++) await poll()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(calls)
    expect(result.current.redeemed).toBe(false)
  })

  it.each([
    ['a dropped connection', new TypeError('Failed to fetch')],
    ['a gateway restart', refusal(502)],
    ['an edge throttle', refusal(429)],
    ['a session renewal', Object.assign(refusal(403), { authRequired: true })],
  ])('keeps asking after %s and still sees the sign-in', async (_what, failure) => {
    mocks.mobileLinkStatus.mockRejectedValueOnce(failure)
    const { result } = mountHook(URL_A)
    await firstRead()
    expect(result.current.redeemed).toBe(false)

    await poll()
    mocks.mobileLinkStatus.mockRejectedValueOnce(failure)
    await poll()
    mocks.mobileLinkStatus.mockResolvedValue({ redeemed: true })
    await poll()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(4)
    expect(result.current.redeemed).toBe(true)
  })

  it.each([
    ['a gateway fault', refusal(500)],
    ['a dropped connection', new TypeError('Failed to fetch')],
    ['an expired session', refusal(401)],
  ])('hands %s to the surface, and takes it back once a read succeeds', async (_what, failure) => {
    mocks.mobileLinkStatus.mockRejectedValueOnce(failure)
    const { result } = mountHook(URL_A)
    await firstRead()
    expect(result.current).toEqual({ redeemed: false, error: failure })

    if ((failure as { status?: number }).status === 401) return // final: nothing is asked again
    await poll()
    expect(result.current).toEqual({ redeemed: false, error: null })
  })

  it.each([
    ['a link this session did not lend', refusal(404)],
    ['a session renewal', Object.assign(refusal(403), { authRequired: true })],
  ])('keeps %s to itself', async (_what, failure) => {
    mocks.mobileLinkStatus.mockRejectedValueOnce(failure)
    const { result } = mountHook(URL_A)
    await firstRead()
    expect(result.current).toEqual({ redeemed: false, error: null })
  })

  it('reports no failure once the code was used, even if a later read fails', async () => {
    mocks.mobileLinkStatus.mockResolvedValue({ redeemed: true })
    const { result } = mountHook(URL_A, 1)
    await firstRead()
    mocks.mobileLinkStatus.mockRejectedValue(refusal(500))
    await act(() => vi.advanceTimersByTimeAsync(1500))
    focusManager.setFocused(false)
    focusManager.setFocused(true)
    await firstRead()
    expect(result.current).toEqual({ redeemed: true, error: null })
  })

  it('a failed first read does not restart the click window', async () => {
    mocks.mobileLinkStatus.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    mountHook(URL_A, 5)
    await firstRead()
    for (let i = 0; i < 10; i++) await poll()
    // The same reads at 0s, 2s, 4s and 6s as when the first one succeeds.
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(4)
  })

  it('asks less often the longer the code stays up', async () => {
    expect(linkStatusPollMs(0)).toBe(2000)
    expect(linkStatusPollMs(29_999)).toBe(2000)
    expect(linkStatusPollMs(30_000)).toBe(5000)
    expect(linkStatusPollMs(119_999)).toBe(5000)
    expect(linkStatusPollMs(120_000)).toBe(10_000)

    mountHook(URL_A, 300)
    await firstRead()
    const readsIn = async (ms: number) => {
      const before = mocks.mobileLinkStatus.mock.calls.length
      await act(() => vi.advanceTimersByTimeAsync(ms))
      return mocks.mobileLinkStatus.mock.calls.length - before
    }
    expect(await readsIn(30_000)).toBe(15)
    expect(await readsIn(90_000)).toBe(18)
    expect(await readsIn(180_000)).toBe(18)
    // 52 reads with the first, and none once the five minutes are up.
    expect(await readsIn(60_000)).toBe(0)
  })

  it('asks once more on coming back to the tab after the click window', async () => {
    const { result } = mountHook(URL_A, 5)
    await firstRead()
    for (let i = 0; i < 10; i++) await poll()
    const calls = mocks.mobileLinkStatus.mock.calls.length

    mocks.mobileLinkStatus.mockResolvedValue({ redeemed: true })
    act(() => focusManager.setFocused(false))
    act(() => focusManager.setFocused(true))
    await firstRead()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(calls + 1)
    expect(result.current.redeemed).toBe(true)

    // Answered: coming back again asks nothing.
    act(() => focusManager.setFocused(false))
    act(() => focusManager.setFocused(true))
    await firstRead()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(calls + 1)
  })

  it('coming back to the tab asks nothing after a refusal', async () => {
    mocks.mobileLinkStatus.mockRejectedValue(refusal(404))
    mountHook(URL_A)
    await firstRead()
    act(() => focusManager.setFocused(false))
    act(() => focusManager.setFocused(true))
    await firstRead()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(1)
  })

  it('a new code starts unused in the same render, and only it is asked about', async () => {
    mocks.mobileLinkStatus.mockResolvedValue({ redeemed: true })
    const { result, rerender } = mountHook(URL_A)
    await firstRead()
    expect(result.current.redeemed).toBe(true)

    mocks.mobileLinkStatus.mockReset()
    mocks.mobileLinkStatus.mockResolvedValue({ redeemed: false })
    rerender({ url: URL_B })
    expect(result.current.redeemed).toBe(false)
    await firstRead()
    await poll()
    await poll()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(3)
    expect(mocks.mobileLinkStatus.mock.calls.every(([token]) => token === 'bbb.sig')).toBe(true)
    expect(result.current.redeemed).toBe(false)
  })

  it("a late answer for the last code does not mark the new one used", async () => {
    let answerA: (v: { redeemed: boolean }) => void = () => {}
    mocks.mobileLinkStatus.mockImplementation((token: string) =>
      token === 'aaa.sig'
        ? new Promise(resolve => { answerA = resolve })
        : Promise.resolve({ redeemed: false }),
    )
    const { result, rerender } = mountHook(URL_A)
    await firstRead()
    rerender({ url: URL_B })
    await firstRead()
    await act(async () => { answerA({ redeemed: true }) })
    await firstRead()
    expect(result.current.redeemed).toBe(false)
  })

  it('stops asking when the surface showing the code goes away', async () => {
    const { unmount } = mountHook(URL_A)
    await firstRead()
    unmount()
    const calls = mocks.mobileLinkStatus.mock.calls.length
    await poll()
    expect(mocks.mobileLinkStatus).toHaveBeenCalledTimes(calls)
  })
})
