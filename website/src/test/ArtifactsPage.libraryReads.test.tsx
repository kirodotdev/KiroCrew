import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { waitFor, cleanup, act, fireEvent, screen, within } from '@testing-library/react'
import ArtifactsPage from '../pages/ArtifactsPage'
import type { QueryClient } from '@tanstack/react-query'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'

vi.mock('../api/client')
vi.mock('@virtuoso.dev/masonry', () => ({ VirtuosoMasonry: () => <div data-testid="masonry" /> }))

const KINDS = ['markdown', 'html', 'text', 'widget']
const library = (n: number) =>
  Array.from({ length: n }, (_, i) => ({
    slug: `a-${i}`, name: `Artifact ${i}`, kind: KINDS[i % KINDS.length], tags: [`t${i % 5}`],
    version: 3, pinned: i % 2 === 0, updated_at: '2026-12-01T00:00:00Z', created_at: '2026-12-01T00:00:00Z',
  }))

function mockApi(n: number) {
  const list = library(n)
  const m = vi.mocked(api)
  m.artifacts = vi.fn().mockResolvedValue({ artifacts: list, output_cap: 50 })
  m.artifact = vi.fn().mockImplementation(async (slug: string) => ({ ...list[0], slug, content: '# x' }))
  m.artifactSessionDocs = vi.fn().mockResolvedValue({ docs: [] })
  m.sandboxDocUrl = vi.fn().mockResolvedValue({ url: 'about:blank' })
  m.artifactFolders = vi.fn().mockResolvedValue({ folders: [] })
  m.publishProviders = vi.fn().mockResolvedValue({ providers: [] })
  m.getArtifactPublishProviders = vi.fn().mockResolvedValue({ providers: [], kind: 'widget' })
  m.themeBoot = vi.fn().mockResolvedValue({})
  return m
}

const listCalls = (m: ReturnType<typeof mockApi>) => m.artifacts.mock.calls.map((c) => JSON.stringify(c[0] ?? {}))

// Every library query the page mounts with has answered: a second read would
// have been issued in the same render as the first, so it is in the count now.
async function settled(m: ReturnType<typeof mockApi>, queryClient: QueryClient) {
  await waitFor(() => expect(m.artifacts).toHaveBeenCalled())
  await waitFor(() => expect(queryClient.isFetching({ queryKey: ['artifacts'] })).toBe(0))
}

describe('Artifacts page: library reads per open and per refetch', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.setItem('mc-artifacts-view', 'grid')
  })
  afterEach(cleanup)

  it.each([20, 100, 500])('an open with no filter reads a library of %i once', async (n) => {
    const m = mockApi(n)
    // staleTime Infinity is the dashboard's own default (api/queryClient.ts).
    const { queryClient } = renderWithProviders(<ArtifactsPage />, { queryDefaults: { staleTime: Infinity } })
    await settled(m, queryClient)
    const calls = listCalls(m)
    expect(
      calls.length,
      `GET /api/artifacts sent ${calls.length} times (${calls.join(' ')}) to open the page on a library of ${n} with no filter; the list and the tag options read the same library`,
    ).toBe(1)
  })

  it.each([20, 100, 500])('an artifact change while the page is open re-reads a library of %i once', async (n) => {
    const m = mockApi(n)
    const { queryClient } = renderWithProviders(<ArtifactsPage />, { queryDefaults: { staleTime: Infinity } })
    await settled(m, queryClient)
    const before = m.artifacts.mock.calls.length
    // What an `artifact_update` frame does (hooks/websocket/serverState.ts);
    // the returned promise resolves once every active match has refetched.
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['artifacts'] }) })
    const calls = listCalls(m).slice(before)
    expect(
      calls.length,
      `one artifact change re-sent GET /api/artifacts ${calls.length} times (${calls.join(' ')}) on a library of ${n} with no filter; one request answers both readers`,
    ).toBe(1)
  })

  it('Retry after a failed read re-reads the library once with no filter', async () => {
    const m = mockApi(20)
    m.artifacts.mockRejectedValueOnce(new Error('gateway restarting'))
    const { queryClient } = renderWithProviders(<ArtifactsPage />, { queryDefaults: { staleTime: Infinity } })
    await settled(m, queryClient)
    const before = m.artifacts.mock.calls.length
    fireEvent.click(within(await screen.findByTestId('artifacts-error-state')).getByRole('button'))
    await waitFor(() => expect(screen.queryByTestId('artifacts-error-state')).toBeNull())
    await waitFor(() => expect(queryClient.isFetching({ queryKey: ['artifacts'] })).toBe(0))
    const calls = listCalls(m).slice(before)
    expect(calls.length, `Retry re-sent GET /api/artifacts ${calls.length} times (${calls.join(' ')})`).toBe(1)
  })

  it('a chat-scoped list still reads the whole library for the tag options', async () => {
    const m = mockApi(20)
    const { queryClient } = renderWithProviders(<ArtifactsPage />, { route: '/artifacts?touched_by=chat-1', queryDefaults: { staleTime: Infinity } })
    await settled(m, queryClient)
    expect(listCalls(m).sort()).toEqual(['{"touchedBy":"chat-1"}', '{}'])
  })
})
