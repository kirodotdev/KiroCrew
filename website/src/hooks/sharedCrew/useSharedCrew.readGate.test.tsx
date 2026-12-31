/**
 * A page that remembers no chat opens its first one only once the Shared Crew
 * capabilities and the mode have answered (pages/chat/sharedCrewLanding), and its
 * composer appears with that chat. In the ordinary line both waited behind about
 * thirty boot reads, so a few slow ones kept the composer away for seconds.
 */
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '../../api/client'
import { READ_GATE_WIDTH, __resetReadGateForTests } from '../../api/readGate'
import { resetSendRaceForTests } from '../../api/sendRace'
import { baseRevisionForPress } from './sendRevisionSeed'
import { useSessionSendState, useSharedCrewCapabilities, useSharedCrewMode } from './useSharedCrew'

let calls: Array<{ url: string; answer: (body: unknown) => Promise<void> }> = []

beforeEach(() => {
  calls = []
  __resetReadGateForTests()
  resetSendRaceForTests()
  vi.stubGlobal('fetch', vi.fn((url: string) => new Promise<Response>(resolve => {
    calls.push({ url: String(url), answer: async body => act(async () => { resolve(new Response(JSON.stringify(body), { status: 200 })) }) })
  })))
})
afterEach(() => { vi.unstubAllGlobals() })

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
)

it.each([
  ['the capabilities', () => useSharedCrewCapabilities(), '/api/shared-crew/capabilities'],
  ['the mode', () => useSharedCrewMode(), '/api/shared-crew/mode'],
  // A send pressed before this answer waits for it, so in line order the first message
  // after a page load left only once fifteen or so other reads had been answered.
  ["the open session's send revision", () => useSessionSendState('s'), '/api/shared-crew/send-state?session_key=s'],
])('%s go ahead of the reads already waiting', async (_name, hook, path) => {
  for (let i = 0; i < READ_GATE_WIDTH + 3; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
  await vi.waitFor(() => expect(calls).toHaveLength(READ_GATE_WIDTH))
  renderHook(hook, { wrapper })
  await act(async () => {})
  // The gate may keep a place for front reads; without one, the next place that frees is theirs.
  if (calls.length === READ_GATE_WIDTH) await calls[0].answer({ workers: [] })
  await vi.waitFor(() => expect(calls).toHaveLength(READ_GATE_WIDTH + 1))
  expect(calls[READ_GATE_WIDTH].url).toBe(path)
})

it('a send that has to ask for the revision asks ahead of the reads already waiting', async () => {
  for (let i = 0; i < READ_GATE_WIDTH + 3; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
  await vi.waitFor(() => expect(calls).toHaveLength(READ_GATE_WIDTH))
  const base = baseRevisionForPress('s', undefined, { client: new QueryClient() })
  await vi.waitFor(() => expect(calls).toHaveLength(READ_GATE_WIDTH + 1))
  expect(calls[READ_GATE_WIDTH].url).toBe('/api/shared-crew/send-state?session_key=s')
  await calls[READ_GATE_WIDTH].answer({ schema_version: 1, session_key: 's', revision: 4, last: null })
  expect(await base).toBe(4)
})
