/**
 * The terminal tabs restored from storage are ruled on once per page, by the gateway's
 * answer. A page that opens while its gateway is still starting has that read kept back
 * (`api/readGate`), for longer than the probe's own deadline on a slow start, and still
 * rules on the answer.
 *
 * Time moves only by fake timers.
 */
import type { ReactNode } from 'react'
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beginFirstScreen, gatewayStarting, noteSocketSettled } from '../lib/firstScreen'

const ruled = vi.hoisted(() => ({ on: [] as unknown[] }))
vi.mock('../hooks/useBottomTerminal', async importOriginal => ({
  ...(await importOriginal<typeof import('../hooks/useBottomTerminal')>()),
  reconcileRestoredTabs: (payload: unknown) => { ruled.on.push(payload); return [] },
}))

import { useTerminalRestoreProbe } from '../shell/boot/terminalRestore'
import { isTerminalEnabled, setTerminalEnabledFlag } from '../utils/terminalRegistry'

type W = Window & { __mcShortList?: Promise<Response> }
const page = window as W

beforeEach(() => {
  vi.useFakeTimers()
  ruled.on = []
  window.history.replaceState(null, '', '/chat')
  page.__mcShortList = Promise.resolve(new Response('{}', { headers: { 'X-Crew-Start': '1' } }))
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  delete page.__mcShortList
  window.history.replaceState(null, '', '/')
  setTerminalEnabledFlag(false)
})

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

it('is ruled on by the answer, however long the start takes', async () => {
  const answer = { enabled: false, sessions: [] }
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(answer)))
  vi.stubGlobal('fetch', fetchMock)
  beginFirstScreen()
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  expect(gatewayStarting()).toBe(true)

  renderHook(() => useTerminalRestoreProbe(), { wrapper })
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
  expect([fetchMock.mock.calls.length, ruled.on]).toEqual([0, []])
  expect(isTerminalEnabled()).toBe(true)

  // The gateway is whole: it takes the page's socket.
  await act(async () => { noteSocketSettled(); await vi.advanceTimersByTimeAsync(0) })
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  expect(ruled.on).toEqual([answer])
  expect(isTerminalEnabled()).toBe(false)
})
