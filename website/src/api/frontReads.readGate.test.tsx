/**
 * A bounded read a person waits on goes ahead of the background re-reads at the
 * read gate: a picker or panel listing, a typed file search, the `/` and `$`
 * menus' lists, the Abilities pane. Before this it waited behind them, and with
 * four slow ones out its deadline ran out while it was still in the browser,
 * never sent. A panel that re-reads on its own (the project tree, a chat's
 * edited files, an App Kit page's file tree) fronts a read only until one has
 * landed; its poll keeps the ordinary line.
 *
 * The line is forced full by holding a read open in every place; time moves only by fake
 * timers. Nothing waits on real time.
 */
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from './client'
import { FRONT_READ_GATE_WIDTH, READ_GATE_WIDTH, __resetReadGateForTests, asFrontRead } from './readGate'
import { BROWSE_FILES_TIMEOUT_MS } from './client/files'
import { crewCapabilitiesApi, crewWorkerKitApi } from './crewCapabilities'
import { SESSION_FILES_POLL_MS, useSessionFiles } from '../pages/chat/SessionFilesList'
import { useTreeQuery } from '../pages/chat/FileBrowserRail'
import { FileTree } from '../app-sdk/index'
import { AppIdentityProvider } from '../app-sdk/identity'

interface Call { url: string; answer: (r: Response) => void }
let calls: Call[] = []
let answered = new Set<Call>()

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
const isWorkerList = (c: Call) => c.url.includes('/crew-workers')

beforeEach(() => {
  calls = []
  answered = new Set()
  __resetReadGateForTests()
  vi.useFakeTimers()
  // Like fetch(): an aborted request rejects with the signal's reason.
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => new Promise<Response>((answer, fail) => {
    calls.push({ url: String(url), answer })
    init?.signal?.addEventListener('abort', () => fail(init.signal?.reason), { once: true })
  })))
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

/** Every place held by a slow background read, the one kept for a front read
 *  included, and `queued` more waiting behind them. */
function fillGate(queued: number) {
  const lists = Array.from({ length: READ_GATE_WIDTH + queued }, (_, i) => api.crewWorkers(`root-${i}`).catch(() => undefined))
  void asFrontRead(() => api.crewWorkers('front').catch(() => undefined))
  expect(calls.length).toBe(FRONT_READ_GATE_WIDTH)
  return lists
}

/** After *after* ms (by default inside the shortest of these deadlines, 10 s),
 *  the oldest background read still out answers, and its place passes on. */
async function freeOnePlace(after = BROWSE_FILES_TIMEOUT_MS - 1_000) {
  await vi.advanceTimersByTimeAsync(after)
  const oldest = calls.find(c => isWorkerList(c) && !answered.has(c))
  if (!oldest) throw new Error('no background read is out')
  answered.add(oldest)
  oldest.answer(json({ workers: [] }))
  await vi.advanceTimersByTimeAsync(0)
}

const personReads: Array<[string, () => Promise<unknown>, string]> = [
  ['the recent projects', () => api.recentProjects(), '/api/recent-projects'],
  ['the favourite projects', () => api.favoriteProjects(), '/api/favorite-projects'],
  ['a folder listing', () => api.browseDirs('/work'), '/api/browse-dirs?path='],
  ['the drive listing', () => api.browseDrives(), '/api/browse-dirs?drives=1'],
  ['the folder panel', () => api.browseFiles('/work'), '/api/browse-files'],
  ['an edited file\'s change', () => api.sessionFileDiff('A', '/work/a.ts'), '/api/project/session-file-diff'],
  ['a file search', () => api.fileSearch('a', '/work'), '/api/file-search'],
  ['the slash commands', () => api.slashCommands(), '/api/slash-commands'],
  ['the skills', () => api.skills(), '/api/skills'],
  ['a Bot\'s abilities', () => crewCapabilitiesApi.get('bot'), '/api/agents/bot/capabilities'],
  ['a Bot\'s worker kit', () => crewWorkerKitApi.get('bot'), '/api/agents/bot/worker-kit'],
]

describe('reads a person waits on, at the read gate', () => {
  it.each(personReads)('%s goes out ahead of the queued background reads and lands', async (_name, read, path) => {
    fillGate(2)
    const asked = read()

    await freeOnePlace()
    const sent = calls.filter(c => !isWorkerList(c))
    expect(sent.map(c => c.url)).toEqual([expect.stringContaining(path)])
    sent[0].answer(json({}))
    await expect(asked).resolves.toBeDefined()
  })

  it('the edited files list fronts its first read; its poll keeps the ordinary line', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    fillGate(3)
    const { unmount } = renderHook(() => useSessionFiles('A', true), { wrapper })
    await vi.advanceTimersByTimeAsync(0)

    await freeOnePlace()
    const first = calls.filter(c => c.url.includes('/api/project/session-files'))
    expect(first).toHaveLength(1)
    first[0].answer(json({ files: [], truncated: false }))
    await vi.advanceTimersByTimeAsync(0)
    expect(client.getQueryData(['session-files', 'A'])).toEqual({ files: [], truncated: false })

    // The poll waits behind the background reads queued before it.
    await vi.advanceTimersByTimeAsync(SESSION_FILES_POLL_MS)
    await freeOnePlace(0)
    expect(calls.filter(c => c.url.includes('/api/project/session-files'))).toHaveLength(1)
    unmount()
  })

  it('the project tree fronts its first read; its later reads keep the ordinary line', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    fillGate(3)
    const { unmount } = renderHook(() => useTreeQuery('/work'), { wrapper })
    await vi.advanceTimersByTimeAsync(0)

    await freeOnePlace()
    const first = calls.filter(c => c.url.includes('/api/project/tree'))
    expect(first).toHaveLength(1)
    first[0].answer(json({ files: [] }))
    await vi.advanceTimersByTimeAsync(0)
    expect(client.getQueryData(['project-tree', '/work'])).toEqual({ files: [] })

    void client.refetchQueries({ queryKey: ['project-tree', '/work'] })
    await freeOnePlace(0)
    expect(calls.filter(c => c.url.includes('/api/project/tree'))).toHaveLength(1)
    unmount()
  })

  it('a builtin App Kit page\'s file tree fronts its first read', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    fillGate(3)
    const { unmount } = render(
      <QueryClientProvider client={client}>
        <AppIdentityProvider appId="files-app" origin="builtin"><FileTree projectDir="/work" /></AppIdentityProvider>
      </QueryClientProvider>,
    )
    await vi.advanceTimersByTimeAsync(0)

    await freeOnePlace()
    expect(calls.filter(c => !isWorkerList(c)).map(c => c.url)).toEqual([expect.stringContaining('/api/project/tree')])
    unmount()
  })
})
