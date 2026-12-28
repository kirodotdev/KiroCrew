/**
 * The reads the dashboard makes as it opens take their turn at the read gate, and the
 * list of the page a person opened goes out first.
 *
 * `/api/auth/me`, `/api/config/schema` and `/api/terminal/sessions` count at the gate
 * like every other read, so with it full the browser still has a connection for a send.
 * The page's own list does not wait behind the whole lists the shell reads for its badges.
 */
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from './client'
import { FRONT_READ_GATE_WIDTH, READ_GATE_WIDTH, asFrontRead } from './readGate'
import { fetchConfigSchema } from '../components/settingRef/useConfigSchema'
import { __setFeaturePreviewLockKnownForTests } from '../utils/editionLocks'
import { useRefreshScheduler } from '../hooks/useRefreshScheduler'
import { useTerminalRestoreProbe } from '../shell/boot/terminalRestore'
import { useArtifactFolders } from '../hooks/useArtifactFolders'

let sent: string[] = []
let answers: Array<() => void> = []

beforeEach(() => {
  sent = []
  answers = []
  vi.stubGlobal('fetch', vi.fn((url: string) => new Promise<Response>(resolve => {
    sent.push(String(url))
    answers.push(() => resolve(new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } })))
  })))
})
afterEach(() => { vi.unstubAllGlobals() })

/** Every place at the gate held, the one kept for a front read included. */
function fillGate() {
  for (let i = 0; i < READ_GATE_WIDTH; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
  void asFrontRead(() => api.crewWorkers('front').catch(() => undefined))
  expect(sent).toHaveLength(FRONT_READ_GATE_WIDTH)
}
const others = () => sent.filter(url => !url.includes('/crew-workers'))

function mount(hook: () => unknown) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  return renderHook(hook, { wrapper })
}

describe('the reads the dashboard makes as it opens', () => {
  it.each<[string, () => void]>([
    ['/api/config/schema', () => { void fetchConfigSchema().catch(() => undefined) }],
    ['/api/auth/me', () => { mount(() => useRefreshScheduler({})) }],
    ['/api/terminal/sessions', () => { mount(() => useTerminalRestoreProbe()) }],
  ])('%s waits for a place', async (url, read) => {
    fillGate()
    read()
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(FRONT_READ_GATE_WIDTH))
    expect(others()).toEqual([])
    // The front read and one background read end: whatever line the read is in moves.
    answers[READ_GATE_WIDTH]()
    answers[0]()
    await vi.waitFor(() => expect(others()).toEqual([url]))
  })

  it('the config schema takes the front place only while a chat waits for the locks in it', async () => {
    __setFeaturePreviewLockKnownForTests(false)
    for (let i = 0; i < READ_GATE_WIDTH; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
    void fetchConfigSchema().catch(() => undefined)
    await vi.waitFor(() => expect(others()).toEqual(['/api/config/schema']))
    answers[READ_GATE_WIDTH]()
    __setFeaturePreviewLockKnownForTests(true)
    void fetchConfigSchema().catch(() => undefined)
    // The front place is free again, and a front read made now takes it.
    void asFrontRead(() => api.crewWorkers('front').catch(() => undefined))
    await vi.waitFor(() => expect(sent.at(-1)).toContain('front'))
    expect(others()).toEqual(['/api/config/schema'])
    // An ordinary read goes once fewer than the ordinary places are held.
    answers[0]()
    answers[1]()
    await vi.waitFor(() => expect(others()).toEqual(['/api/config/schema', '/api/config/schema']))
  })

  it('a page\'s own read goes ahead of the background reads that were there first', async () => {
    fillGate()
    void api.crewWorkers('waiting').catch(() => undefined)
    mount(() => useArtifactFolders())
    answers[0]()
    await vi.waitFor(() => expect(others()).toEqual(['/api/artifact-folders']))
    expect(sent.at(-1)).toBe('/api/artifact-folders')
  })
})
