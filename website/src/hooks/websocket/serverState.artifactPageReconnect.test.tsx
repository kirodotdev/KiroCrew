/**
 * An open artifact page after a reconnect.
 *
 * `artifact_update` is a one-shot frame. The page reads the artifact, its version
 * list, its event log and its comments with no polling (the global default is
 * staleTime Infinity), so a write that landed while the socket was down is never
 * shown unless the reconnect re-reads those keys.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, act } from '@testing-library/react'
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Routes, Route } from 'react-router-dom'
import ArtifactDetailPage from '../../pages/ArtifactDetailPage'
import { renderWithProviders } from '../../test/helpers'
import { api } from '../../api/client'
import { refreshServerStateAfterReconnect } from './serverState'
import { setArtifactEditing } from '../../utils/artifactEditGuard'
import type { Artifact, ArtifactComment } from '../../types'

vi.mock('../../api/client')
vi.mock('../../pages/ChatPage', () => ({
  default: () => <div data-testid="chat-page" />,
  PREFILL_STORAGE_KEY: 'kirocrew_prefill',
}))

const mk = (over: Partial<Artifact> = {}): Artifact => ({
  slug: 'plan',
  name: 'Plan v1',
  kind: 'widget',
  source: 'chat',
  description: 'first draft',
  tags: [],
  version: 1,
  created_at: '2026-05-21T22:00:00.000000+00:00',
  updated_at: '2026-05-21T22:30:00.000000+00:00',
  content: '<div>body</div>',
  ...over,
})

const comment: ArtifactComment = {
  id: 'c1',
  origin: 'local',
  scope: 'private',
  author: 'agent',
  is_agent: true,
  body: 'added during the drop',
  thread_id: 'c1',
  status: 'open',
  sync_state: 'local',
  created_at: '2026-05-21T22:40:00.000000+00:00',
}

/** A library card: it shares the page's ['artifact', slug] key but reads no
 *  version list. */
function LibraryCard({ slug }: { slug: string }) {
  const { data } = useQuery<Artifact>({ queryKey: ['artifact', slug], queryFn: () => api.artifact(slug), staleTime: 60_000 })
  return <div>{data ? `card ${data.slug}` : 'card loading'}</div>
}

function renderPage(extra?: ReactNode) {
  return renderWithProviders(
    <>
      <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>
      {extra}
    </>,
    { route: '/artifacts/plan', queryDefaults: { staleTime: Infinity } },
  )
}

const calls = (fn: unknown) => vi.mocked(fn as (...a: unknown[]) => unknown).mock.calls

describe('open artifact page across a dropped socket', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:http://localhost:6776/test')
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    vi.mocked(api.sandboxDocUrl).mockResolvedValue({ url: '/sandbox-doc/test/tok' })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'plan', events: [] })
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'plan', versions: [1] })
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('shows the artifact an agent rewrote while the socket was down', async () => {
    vi.mocked(api).artifact = vi.fn().mockResolvedValueOnce(mk()).mockResolvedValue(mk({ name: 'Plan v2', version: 2, description: 'second draft' }))
    const { queryClient } = renderPage()
    await waitFor(() => expect(screen.getByText('Plan v1')).toBeInTheDocument())
    await waitFor(() => expect(calls(api.artifactVersions).length).toBeGreaterThan(0))
    const reads = calls(api.artifact).length
    const versionReads = calls(api.artifactVersions).length

    // The socket drops and comes back; the `artifact_update` frame was never delivered.
    act(() => { refreshServerStateAfterReconnect(queryClient) })

    await waitFor(() => expect(screen.getByText('Plan v2')).toBeInTheDocument())
    expect(calls(api.artifact).length).toBe(reads + 1)
    await waitFor(() => expect(calls(api.artifactVersions).length).toBe(versionReads + 1))
  })

  it('leaves the content of an artifact with an unsaved edit buffer alone', async () => {
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(mk())
    const { queryClient } = renderPage()
    await waitFor(() => expect(screen.getByText('Plan v1')).toBeInTheDocument())
    await waitFor(() => expect(calls(api.artifactComments).length).toBeGreaterThan(0))
    setArtifactEditing('plan', true)
    try {
      const reads = calls(api.artifact).length
      const comments = calls(api.artifactComments).length
      act(() => { refreshServerStateAfterReconnect(queryClient) })
      // Comments carry no edit buffer, so they still refresh; by then the content
      // query has been passed over in the same call.
      await waitFor(() => expect(calls(api.artifactComments).length).toBe(comments + 1))
      expect(calls(api.artifact).length).toBe(reads)
    } finally {
      setArtifactEditing('plan', false)
    }
  })

  it('re-reads a comment added while the socket was down', async () => {
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(mk())
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValueOnce({ comments: [] }).mockResolvedValue({ comments: [comment] })
    const { queryClient } = renderPage()
    await waitFor(() => expect(screen.getByText('Plan v1')).toBeInTheDocument())
    await waitFor(() => expect(calls(api.artifactComments).length).toBeGreaterThan(0))
    act(() => { refreshServerStateAfterReconnect(queryClient) })
    await waitFor(() => expect(
      queryClient.getQueryData<{ comments: ArtifactComment[] }>(['artifact-comments', 'plan'])?.comments.map(c => c.body),
    ).toEqual(['added during the drop']))
  })

  it('does not re-download a library card that shares the key but has no page open', async () => {
    vi.mocked(api).artifact = vi.fn().mockImplementation(async (slug: string) => mk({ slug }))
    const { queryClient } = renderPage(<LibraryCard slug="card" />)
    await waitFor(() => expect(screen.getByText('Plan v1')).toBeInTheDocument())
    await waitFor(() => expect(screen.getByText('card card')).toBeInTheDocument())
    await waitFor(() => expect(calls(api.artifactVersions).length).toBeGreaterThan(0))
    const cardReads = () => calls(api.artifact).filter(([s]) => s === 'card').length
    const pageReads = () => calls(api.artifact).filter(([s]) => s === 'plan').length
    const cardBefore = cardReads()
    const pageBefore = pageReads()
    act(() => { refreshServerStateAfterReconnect(queryClient) })
    // The page's own re-read is the signal that the reconnect pass ran.
    await waitFor(() => expect(pageReads()).toBe(pageBefore + 1))
    expect(cardReads()).toBe(cardBefore)
  })
})
