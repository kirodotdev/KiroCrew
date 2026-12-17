import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { PublishHub } from '../components/PublishHub'
import type { Artifact, ArtifactPublication } from '../types'

/**
 * #54400: a published artifact had no way out in the dashboard. A publish to another
 * destination is refused while the publication exists, and `api.unpublishArtifact` had no
 * caller. The panel now offers Unpublish, asks first, and the question names the link that
 * stops working.
 */

function wrapper({ children }: { children: React.ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

const LINK = 'https://markbin.example/b/abc123'

const publication = (over: Partial<ArtifactPublication> = {}): ArtifactPublication => ({
  artifact_id: 'abc123',
  view_url: LINK,
  provider: 'markbin',
  visibility: 'PUBLIC',
  shared_with: [],
  auto_sync: false,
  last_synced_kirocrew_version: 1,
  version_map: {},
  published_at: '',
  published_by: '',
  last_error: '',
  notice: '',
  ...over,
})

const artifact = (pub: ArtifactPublication | null): Artifact => ({
  slug: 'test-doc',
  name: 'Test Doc',
  kind: 'markdown',
  description: '',
  content: '',
  version: 1,
  created_at: '',
  updated_at: '',
  tags: [],
  publication: pub,
})

const coreDescriptor = {
  name: 'markbin',
  display_name: 'MarkBin',
  capabilities: [],
  kind_support: 'native',
  capable: true,
  available: true,
}

const deletes = (spy: ReturnType<typeof vi.spyOn>) =>
  spy.mock.calls.filter(c => (c[1] as RequestInit | undefined)?.method === 'DELETE').map(c => String(c[0]))

function mockFetch(spy: ReturnType<typeof vi.spyOn>, unpublish: () => Response) {
  spy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (init?.method === 'DELETE' && url.includes('/api/artifacts/test-doc/publish')) return unpublish()
    if (url.includes('/api/artifacts/publish-providers')) {
      return new Response(JSON.stringify({ providers: [coreDescriptor], kind: 'markdown' }), { status: 200 })
    }
    if (url.includes('/api/publish-providers')) {
      return new Response(JSON.stringify({ providers: [] }), { status: 200 })
    }
    return new Response('{}', { status: 200 })
  })
}

describe('PublishHub — unpublish a published artifact (#54400)', () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    fetchSpy = vi.spyOn(globalThis, 'fetch')
  })

  it('offers no Unpublish for an artifact that is not published', async () => {
    mockFetch(fetchSpy, () => new Response('{}', { status: 200 }))
    render(<PublishHub artifact={artifact(null)} />, { wrapper })
    expect(await screen.findByText('MarkBin')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /unpublish/i })).toBeNull()
  })

  it('asks first, names the link, and unpublishes only on confirm', async () => {
    mockFetch(fetchSpy, () => new Response(JSON.stringify({ slug: 'test-doc', publication: null }), { status: 200 }))
    render(<PublishHub artifact={artifact(publication())} />, { wrapper })
    expect(await screen.findByText('Published to MarkBin')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /unpublish/i }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain(LINK)
    expect(deletes(fetchSpy)).toEqual([])

    fireEvent.click(within(dialog).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(deletes(fetchSpy)).toHaveLength(1))
    expect(deletes(fetchSpy)[0]).toContain('/api/artifacts/test-doc/publish')
    await waitFor(() => expect(screen.queryByText('Published to MarkBin')).toBeNull())
  })

  it('keeps other artifacts and later publications visible after unpublishing', async () => {
    mockFetch(fetchSpy, () => new Response(JSON.stringify({ slug: 'test-doc', publication: null }), { status: 200 }))
    const first = artifact(publication())
    const { rerender } = render(<PublishHub artifact={first} />, { wrapper })
    expect(await screen.findByText('Published to MarkBin')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /unpublish/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(screen.queryByText('Published to MarkBin')).toBeNull())
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    const second = { ...artifact(publication({ artifact_id: 'def456' })), slug: 'other-doc' }
    rerender(<PublishHub artifact={second} />)
    expect(await screen.findByText('Published to MarkBin')).toBeTruthy()
    expect(screen.getByRole('button', { name: /^unpublish$/i })).toBeTruthy()

    // The old record stays hidden, but a new publication of the same artifact does not.
    rerender(<PublishHub artifact={first} />)
    expect(screen.queryByText('Published to MarkBin')).toBeNull()
    rerender(<PublishHub artifact={artifact(publication({ artifact_id: 'new123' }))} />)
    expect(await screen.findByText('Published to MarkBin')).toBeTruthy()
    expect(screen.getByRole('button', { name: /^unpublish$/i })).toBeTruthy()
  })

  it('sends nothing when the question is cancelled', async () => {
    mockFetch(fetchSpy, () => new Response('{}', { status: 200 }))
    render(<PublishHub artifact={artifact(publication())} />, { wrapper })
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /cancel/i }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(deletes(fetchSpy)).toEqual([])
    expect(screen.getByText('Published to MarkBin')).toBeTruthy()
  })

  it('keeps the publication and shows why when the destination refuses', async () => {
    mockFetch(fetchSpy, () => new Response(
      JSON.stringify({ error: 'destination is not reachable' }), { status: 503 },
    ))
    const { rerender } = render(<PublishHub artifact={artifact(publication())} />, { wrapper })
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /^unpublish$/i }))
    expect(await screen.findByText(/destination is not reachable/)).toBeTruthy()
    expect(screen.getByText('Published to MarkBin')).toBeTruthy()

    rerender(<PublishHub artifact={{ ...artifact(publication({ artifact_id: 'def456' })), slug: 'other-doc' }} />)
    expect(await screen.findByText('Published to MarkBin')).toBeTruthy()
    expect(screen.queryByText(/destination is not reachable/)).toBeNull()
  })

  it('offers the visibility choice again on a publish after Unpublish', async () => {
    const sharing = {
      ...coreDescriptor,
      capabilities: ['sharing'],
      sharing_model: { supports_private: true, supports_shared: false, supports_public: true },
    }
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'DELETE') return new Response(JSON.stringify({ slug: 'test-doc', publication: null }), { status: 200 })
      if (url.includes('/api/artifacts/publish-providers')) {
        return new Response(JSON.stringify({ providers: [sharing], kind: 'markdown' }), { status: 200 })
      }
      if (url.includes('/api/publish-providers')) return new Response(JSON.stringify({ providers: [] }), { status: 200 })
      return new Response('{}', { status: 200 })
    })
    // The prop keeps the old publication, as it does until the artifact refetch lands.
    render(<PublishHub artifact={artifact(publication({ visibility: 'PRIVATE' }))} />, { wrapper })
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(screen.queryByText('Published to MarkBin')).toBeNull())

    fireEvent.click(await screen.findByText('MarkBin'))
    // A first publish's choice, not the withdrawn copy's PRIVATE carried over.
    expect(await screen.findByRole('radio', { name: /private/i })).toBeTruthy()
    expect(screen.getByRole('radio', { name: /public/i })).toBeTruthy()
  })

  it('offers Unpublish on an expired publication, whose record still blocks a switch', async () => {
    mockFetch(fetchSpy, () => new Response('{}', { status: 200 }))
    render(<PublishHub artifact={artifact(publication({ expired: true, expires_at: '2026-01-01T00:00:00Z' }))} />, { wrapper })
    // An expired publication opens the panel on its own destination; Back reaches the list.
    fireEvent.click(await screen.findByRole('button', { name: /back/i }))
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    const dialog = await screen.findByRole('dialog')
    // The copy is gone, so the question names the destination rather than a dead link.
    expect(dialog.textContent).not.toContain(LINK)
    expect(dialog.textContent).toContain('MarkBin')
  })
})
