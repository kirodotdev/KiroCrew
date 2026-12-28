/**
 * How often the Remote Crews list (`useRelayViewerCrews`) is read, counted over 30
 * simulated minutes per state. Every read is a control-plane call through the
 * gateway, so the list is read often only while a person is looking at it, backs off
 * while it has nothing to show or its read fails, and starts over when something
 * changes: a Crew listed, a sign-in change, the switcher opened. (Opening a Crew from
 * Settings counts as looking too: SharedCrewsCards.test.)
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { QueryClientProvider, focusManager, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, type RelayCrewEntry } from '../api/client'
import { RELAY_VIEWER_CREWS_KEY, useRelayViewerCrews } from '../hooks/useRelayViewerCrews'
import { renderHookWithProviders } from './helpers'

const SECOND = 1_000
const MINUTE = 60_000

const crew = (over: Partial<RelayCrewEntry> = {}): RelayCrewEntry => ({
  endpointId: 'ep-1',
  name: 'Build box',
  crewType: 'PERSONAL',
  presence: 'CONNECTED',
  relayConnectionStatus: 'CONNECTED',
  crewUrl: 'https://ep-1.relay.example',
  ...over,
})
const offline = crew({ endpointId: 'ep-2', name: 'Off box', relayConnectionStatus: 'DISCONNECTED' })

const answer = (crews: RelayCrewEntry[]) => async () => ({ crews })
const failing = (status: number, code: string) => async () => {
  throw new ApiError(status, 'refused', JSON.stringify({ error: 'refused', code }))
}
const serverFailure = failing(502, 'SERVICE_ERROR')
const signedOut = failing(409, 'SIGNED_OUT')

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.useRealTimers()
  focusManager.setFocused(undefined)
})

/** Mount the hook on a fake clock and let its first read answer. */
async function mountList(read: () => Promise<{ crews: RelayCrewEntry[] }>) {
  vi.useFakeTimers()
  const spy = vi.spyOn(api, 'relayViewerCrews').mockImplementation(read)
  const { result } = renderHookWithProviders(() => ({ list: useRelayViewerCrews(), queryClient: useQueryClient() }))
  const pass = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }
  await pass(0)
  expect(spy).toHaveBeenCalledTimes(1)
  return { spy, result, pass, reads: () => spy.mock.calls.length }
}

describe('the Remote Crews list, read over 30 minutes', () => {
  it('backs off on an empty list: a minute, doubling, up to 15 minutes', async () => {
    const m = await mountList(answer([]))
    await m.pass(30 * MINUTE)
    // At 0, 1, 3, 7, 15 and 30 minutes.
    expect(m.reads()).toBe(6)
  })

  it('backs off the same way when the read fails (a server or network failure)', async () => {
    const m = await mountList(serverFailure)
    await m.pass(30 * MINUTE)
    expect(m.reads()).toBe(6)
    expect(m.result.current.list).toMatchObject({ hidden: false, failed: true })
  })

  it('reads a list whose Crews are all online once a minute', async () => {
    const m = await mountList(answer([crew()]))
    await m.pass(30 * MINUTE)
    expect(m.reads()).toBe(31)
  })

  it('reads a list with an offline Crew once a minute too while nobody is looking at it', async () => {
    const m = await mountList(answer([crew(), offline]))
    await m.pass(30 * MINUTE)
    expect(m.reads()).toBe(31)
  })

  it('after the switcher opens, reads a list with an offline Crew every 15 s for three minutes, then once a minute', async () => {
    const m = await mountList(answer([crew(), offline]))
    act(() => m.result.current.list.refreshOnOpen())
    await m.pass(30 * MINUTE)
    // The first read, 12 at 15 s up to 3 minutes, then 27 at a minute.
    expect(m.reads()).toBe(40)
  })

  it('after a refusal, reads every 15 minutes, as before', async () => {
    const m = await mountList(signedOut)
    await m.pass(30 * MINUTE)
    expect(m.reads()).toBe(3)
    expect(m.result.current.list.hidden).toBe(true)
  })

  it('a read that lists a Crew starts the pace over at a minute', async () => {
    const m = await mountList(answer([]))
    await m.pass(3 * MINUTE)
    expect(m.reads()).toBe(3)
    m.spy.mockImplementation(answer([crew()]))
    // The next read, due at 7 minutes, lists a Crew; the ones after it come every minute.
    await m.pass(4 * MINUTE)
    expect(m.reads()).toBe(4)
    await m.pass(2 * MINUTE)
    expect(m.reads()).toBe(6)
  })

  it('a sign-in change starts the pace over', async () => {
    const m = await mountList(answer([]))
    await m.pass(7 * MINUTE)
    expect(m.reads()).toBe(4)
    // The sign-in surfaces reset the query; it reads at once, then backs off from a minute again.
    await act(async () => { await m.result.current.queryClient.resetQueries({ queryKey: RELAY_VIEWER_CREWS_KEY }) })
    await m.pass(0)
    expect(m.reads()).toBe(5)
    await m.pass(MINUTE)
    expect(m.reads()).toBe(6)
    await m.pass(MINUTE)
    expect(m.reads()).toBe(6)
    await m.pass(MINUTE)
    expect(m.reads()).toBe(7)
  })

  it('opening the switcher re-reads an empty list and starts the pace over, unless it was read in the last 5 s', async () => {
    const m = await mountList(answer([]))
    await m.pass(7 * MINUTE + 6 * SECOND)
    expect(m.reads()).toBe(4)
    act(() => m.result.current.list.refreshOnOpen())
    await m.pass(0)
    expect(m.reads()).toBe(5)
    await m.pass(2 * SECOND)
    act(() => m.result.current.list.refreshOnOpen())
    await m.pass(0)
    expect(m.reads()).toBe(5)
    await m.pass(MINUTE)
    expect(m.reads()).toBe(6)
  })

  it('a read dropped by a sign-in change mid-flight counts for nothing', async () => {
    const m = await mountList(answer([]))
    await m.pass(MINUTE)
    expect(m.reads()).toBe(2)
    let answerLate = () => {}
    m.spy.mockImplementationOnce(() => new Promise(resolve => { answerLate = () => resolve({ crews: [] }) }))
    await m.pass(2 * MINUTE)
    expect(m.reads()).toBe(3)
    // The sign-in surfaces reset the query while that read is in flight; its late empty answer must not count.
    await act(async () => { await m.result.current.queryClient.resetQueries({ queryKey: RELAY_VIEWER_CREWS_KEY }) })
    answerLate()
    await m.pass(0)
    expect(m.reads()).toBe(4)
    await m.pass(MINUTE)
    expect(m.reads()).toBe(5)
  })

  it('coming back to the window, or mounting another reader, does not re-read a failing list', async () => {
    const m = await mountList(serverFailure)
    await m.pass(MINUTE)
    expect(m.reads()).toBe(2)
    act(() => { focusManager.setFocused(false) })
    act(() => { focusManager.setFocused(true) })
    await m.pass(0)
    expect(m.reads()).toBe(2)
    const client = m.result.current.queryClient
    const second = renderHook(() => useRelayViewerCrews(), {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    })
    await m.pass(0)
    expect(m.reads()).toBe(2)
    expect(second.result.current).toMatchObject({ hidden: false, failed: true })
  })

  it('opening the switcher re-reads after a failed first read too, and the group stays up through that read', async () => {
    const m = await mountList(serverFailure)
    await m.pass(6 * SECOND)
    let settle = () => {}
    m.spy.mockImplementationOnce(() => new Promise((_resolve, reject) => { settle = () => reject(new ApiError(502, 'refused', '{"code":"SERVICE_ERROR"}')) }))
    act(() => m.result.current.list.refreshOnOpen())
    await m.pass(0)
    expect(m.reads()).toBe(2)
    // Hidden here would unmount the switcher's group, which re-reads when it mounts again.
    expect(m.result.current.list).toMatchObject({ hidden: false, failed: true })
    settle()
    await m.pass(0)
    expect(m.result.current.list).toMatchObject({ hidden: false, failed: true })
  })
})
