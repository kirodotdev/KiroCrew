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

/** The cached views a publication change makes stale (see `invalidatePublicationViews`). */
const PUBLICATION_VIEWS = [
  ['artifact', 'test-doc'],
  ['artifacts'],
  ['upstream-status', 'test-doc'],
  ['artifact-comments', 'test-doc'],
  ['artifact-by-source-path'],
  ['remote-artifacts'],
]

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

  it('names the confirmed publication on the DELETE, so a stale confirm cannot remove a newer copy', async () => {
    mockFetch(fetchSpy, () => new Response(JSON.stringify({ slug: 'test-doc', publication: null }), { status: 200 }))
    render(<PublishHub artifact={artifact(publication({ published_at: '2026-12-01T00:00:00+00:00' }))} />, { wrapper })
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(deletes(fetchSpy)).toHaveLength(1))
    const query = new URL(deletes(fetchSpy)[0], 'http://x').searchParams
    expect(query.get('publication_id')).toBe('abc123')
    expect(query.get('published_at')).toBe('2026-12-01T00:00:00+00:00')
  })

  it('keeps Unpublish when destination discovery finds nothing', async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'DELETE') return new Response(JSON.stringify({ slug: 'test-doc', publication: null }), { status: 200 })
      if (String(input).includes('publish-providers')) return new Response(JSON.stringify({ providers: [] }), { status: 200 })
      return new Response('{}', { status: 200 })
    })
    render(<PublishHub artifact={artifact(publication())} />, { wrapper })
    expect(await screen.findByText(/no publish providers available/i)).toBeTruthy()
    // No listing names the destination, so the card falls back to its id.
    expect(await screen.findByText('Published to markbin')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(deletes(fetchSpy)).toHaveLength(1))
  })

  it('holds destination selection while the withdrawal is pending', async () => {
    let settle: (r: Response) => void = () => {}
    mockFetch(fetchSpy, () => new Promise<Response>(res => { settle = res }) as unknown as Response)
    render(<PublishHub artifact={artifact(publication())} />, { wrapper })
    const row = (await screen.findByText('MarkBin')).closest('button') as HTMLButtonElement
    expect(row.disabled).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(deletes(fetchSpy)).toHaveLength(1))
    await waitFor(() => expect(row.disabled).toBe(true))
    fireEvent.click(row)
    // Still on the list: the click did not open the destination's publish step.
    expect(await screen.findByText('Published to MarkBin')).toBeTruthy()
    settle(new Response(JSON.stringify({ slug: 'test-doc', publication: null }), { status: 200 }))
    await waitFor(() => expect(screen.queryByText('Published to MarkBin')).toBeNull())
    await waitFor(() => expect((screen.getByText('MarkBin').closest('button') as HTMLButtonElement).disabled).toBe(false))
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
    expect(await screen.findByText('Published to MarkBin')).toBeTruthy()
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
    // The reason comes with a next step that claims nothing about the remote copy: a
    // refusal can follow a partial delete.
    expect(await screen.findByText('Check that MarkBin is reachable, then try again.')).toBeTruthy()
    expect(screen.queryByText(/nothing was removed|still published/i)).toBeNull()
    expect(await screen.findByText('Published to MarkBin')).toBeTruthy()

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

  it('keeps a pending withdrawal and its refusal across closing and reopening the panel', async () => {
    let settle: (r: Response) => void = () => {}
    mockFetch(fetchSpy, () => new Promise<Response>(res => { settle = res }) as unknown as Response)
    // One app-level client, as in the dashboard: only the panel unmounts.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const Host = ({ open }: { open: boolean }) => (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{open ? <PublishHub artifact={artifact(publication())} /> : null}</MemoryRouter>
      </QueryClientProvider>
    )
    const { rerender } = render(<Host open />)
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(deletes(fetchSpy)).toHaveLength(1))

    rerender(<Host open={false} />)
    rerender(<Host open />)
    // Reopened mid-DELETE: still pending, so no second withdrawal and no publish can start.
    expect(await screen.findByRole('button', { name: /unpublishing/i })).toBeTruthy()
    expect(((await screen.findByText('MarkBin')).closest('button') as HTMLButtonElement).disabled).toBe(true)

    rerender(<Host open={false} />)
    settle(new Response(JSON.stringify({ error: 'destination is not reachable' }), { status: 503 }))
    await waitFor(() => expect(qc.getMutationCache().getAll().at(-1)?.state.status).toBe('error'))
    rerender(<Host open />)
    expect(await screen.findByText(/destination is not reachable/)).toBeTruthy()
    expect(await screen.findByText('Check that MarkBin is reachable, then try again.')).toBeTruthy()
    expect(deletes(fetchSpy)).toHaveLength(1)
  })

  it('gives no destination step when the DELETE never reached the gateway', async () => {
    mockFetch(fetchSpy, () => { throw new TypeError('Failed to fetch') })
    render(<PublishHub artifact={artifact(publication())} />, { wrapper })
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    expect(await screen.findByText('Unpublish failed')).toBeTruthy()
    expect(screen.queryByText(/is reachable, then try again/)).toBeNull()
  })

  it('drops an open publish preview when the withdrawal succeeds', async () => {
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
    render(<PublishHub artifact={artifact(publication({ visibility: 'PRIVATE' }))} />, { wrapper })
    fireEvent.click(await screen.findByText('MarkBin'))
    // A re-publish keeps the PRIVATE visibility, so no choice is offered; open its preview.
    expect(screen.queryByRole('radio', { name: /private/i })).toBeNull()
    fireEvent.click(await screen.findByRole('button', { name: /^publish$/i }))
    expect(await screen.findByRole('button', { name: /save privately|confirm/i })).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /^unpublish$/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(deletes(fetchSpy)).toHaveLength(1))
    // The preview built for the withdrawn copy is gone; a first publish's choice is back.
    expect(await screen.findByRole('radio', { name: /private/i })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /save privately|confirm/i })).toBeNull()
  })

  it('keeps Unpublish on screen when a publish elsewhere is refused with "unpublish first"', async () => {
    const ephy = { ...coreDescriptor, name: 'ephy', display_name: 'Ephy' }
    const REFUSED = 'This artifact is published to markbin. Unpublish it first to publish elsewhere.'
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'DELETE') return new Response(JSON.stringify({ slug: 'test-doc', publication: null }), { status: 200 })
      if (init?.method === 'POST' && url.includes('/api/artifacts/test-doc/publish')) {
        return new Response(JSON.stringify({ error: REFUSED }), { status: 409 })
      }
      if (url.includes('/api/artifacts/publish-providers')) {
        return new Response(JSON.stringify({ providers: [coreDescriptor, ephy], kind: 'markdown' }), { status: 200 })
      }
      if (url.includes('/api/publish-providers')) return new Response(JSON.stringify({ providers: [] }), { status: 200 })
      return new Response('{}', { status: 200 })
    })
    render(<PublishHub artifact={artifact(publication())} />, { wrapper })
    fireEvent.click(await screen.findByText('Ephy'))
    fireEvent.click(await screen.findByRole('button', { name: /^publish$/i }))
    fireEvent.click(await screen.findByRole('button', { name: /confirm/i }))
    // A public destination asks for the exposure acknowledgment first.
    const ack = screen.queryByRole('dialog')
    if (ack) fireEvent.click(within(ack).getAllByRole('button').at(-1) as HTMLElement)
    expect(await screen.findByText(new RegExp(REFUSED.slice(0, 30)))).toBeTruthy()
    expect(screen.getByRole('button', { name: /^unpublish$/i })).toBeTruthy()

    // Following the instruction clears it: the refusal no longer applies.
    fireEvent.click(screen.getByRole('button', { name: /^unpublish$/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(deletes(fetchSpy)).toHaveLength(1))
    await waitFor(() => expect(screen.queryByText(new RegExp(REFUSED.slice(0, 30)))).toBeNull())
  })

  it('drops an open publish preview when a 409 shows the publication changed', async () => {
    const sharing = {
      ...coreDescriptor,
      capabilities: ['sharing'],
      sharing_model: { supports_private: true, supports_shared: false, supports_public: true },
    }
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'DELETE') {
        return new Response(JSON.stringify({ error: 'artifact test-doc is not published' }), { status: 409 })
      }
      if (url.includes('/api/artifacts/publish-providers')) {
        return new Response(JSON.stringify({ providers: [sharing], kind: 'markdown' }), { status: 200 })
      }
      if (url.includes('/api/publish-providers')) return new Response(JSON.stringify({ providers: [] }), { status: 200 })
      return new Response('{}', { status: 200 })
    })
    const { rerender } = render(<PublishHub artifact={artifact(publication({ visibility: 'PRIVATE' }))} />, { wrapper })
    fireEvent.click(await screen.findByText('MarkBin'))
    fireEvent.click(await screen.findByRole('button', { name: /^publish$/i }))
    expect(await screen.findByRole('button', { name: /save privately|confirm/i })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /^unpublish$/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    expect(await screen.findByText(/is not published/)).toBeTruthy()
    // The refetch finds the copy already withdrawn by another tab.
    rerender(<PublishHub artifact={artifact(null)} />)
    expect(await screen.findByRole('radio', { name: /private/i })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /save privately|confirm/i })).toBeNull()
  })

  it('refetches the artifact after a core publish, so a reopened panel offers Unpublish', async () => {
    const privateCore = {
      ...coreDescriptor,
      capabilities: ['sharing'],
      sharing_model: { supports_private: true, supports_shared: false, supports_public: true },
    }
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'POST' && url.includes('/api/artifacts/test-doc/publish')) {
        return new Response(JSON.stringify({ slug: 'test-doc', publication: publication({ visibility: 'PRIVATE' }) }), { status: 200 })
      }
      if (url.includes('/api/artifacts/publish-providers')) {
        return new Response(JSON.stringify({ providers: [privateCore], kind: 'markdown' }), { status: 200 })
      }
      if (url.includes('/api/publish-providers')) return new Response(JSON.stringify({ providers: [] }), { status: 200 })
      return new Response('{}', { status: 200 })
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter><PublishHub artifact={artifact(null)} /></MemoryRouter>
      </QueryClientProvider>,
    )
    fireEvent.click(await screen.findByText('MarkBin'))
    fireEvent.click(await screen.findByRole('radio', { name: /private/i }))
    fireEvent.click(await screen.findByRole('button', { name: /^publish$/i }))
    fireEvent.click(await screen.findByRole('button', { name: /save privately/i }))
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['artifact', 'test-doc'] }))
    for (const key of PUBLICATION_VIEWS) expect(invalidate).toHaveBeenCalledWith({ queryKey: key })
  })

  it('refreshes every view of the publication after an Unpublish', async () => {
    mockFetch(fetchSpy, () => new Response(JSON.stringify({ slug: 'test-doc', publication: null }), { status: 200 }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter><PublishHub artifact={artifact(publication())} /></MemoryRouter>
      </QueryClientProvider>,
    )
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['upstream-status', 'test-doc'] }))
    for (const key of PUBLICATION_VIEWS) expect(invalidate).toHaveBeenCalledWith({ queryKey: key })
  })

  it('drops a cached withdrawal refusal once the artifact is published again', async () => {
    const privateCore = {
      ...coreDescriptor,
      capabilities: ['sharing'],
      sharing_model: { supports_private: true, supports_shared: false, supports_public: true },
    }
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'DELETE') {
        return new Response(JSON.stringify({ error: 'artifact test-doc is not published' }), { status: 409 })
      }
      if (init?.method === 'POST' && url.includes('/api/artifacts/test-doc/publish')) {
        return new Response(JSON.stringify({ slug: 'test-doc', publication: publication({ artifact_id: 'new1', visibility: 'PRIVATE' }) }), { status: 200 })
      }
      if (url.includes('/api/artifacts/publish-providers')) {
        return new Response(JSON.stringify({ providers: [privateCore], kind: 'markdown' }), { status: 200 })
      }
      if (url.includes('/api/publish-providers')) return new Response(JSON.stringify({ providers: [] }), { status: 200 })
      return new Response('{}', { status: 200 })
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const Host = ({ open, art }: { open: boolean; art: Artifact }) => (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{open ? <PublishHub artifact={art} /> : null}</MemoryRouter>
      </QueryClientProvider>
    )
    const { rerender } = render(<Host open art={artifact(publication())} />)
    // A stale confirm: another tab already withdrew the copy.
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    expect(await screen.findByText(/is not published/)).toBeTruthy()
    // The refetch shows it unpublished; publish a new copy from the same panel.
    rerender(<Host open art={artifact(null)} />)
    fireEvent.click(await screen.findByText('MarkBin'))
    fireEvent.click(await screen.findByRole('radio', { name: /private/i }))
    fireEvent.click(await screen.findByRole('button', { name: /^publish$/i }))
    fireEvent.click(await screen.findByRole('button', { name: /save privately/i }))
    await waitFor(() => expect(qc.getMutationCache().findAll({ mutationKey: ['artifact-unpublish', 'test-doc'] })).toHaveLength(0))
    // Reopened on the new publication: the old refusal is not shown beside it.
    rerender(<Host open={false} art={artifact(publication({ artifact_id: 'new1', visibility: 'PRIVATE' }))} />)
    rerender(<Host open art={artifact(publication({ artifact_id: 'new1', visibility: 'PRIVATE' }))} />)
    expect(await screen.findByRole('button', { name: /^unpublish$/i })).toBeTruthy()
    expect(screen.queryByText(/is not published/)).toBeNull()
  })

  it('keeps a newer pending withdrawal when a late publish response lands', async () => {
    const privateCore = {
      ...coreDescriptor,
      capabilities: ['sharing'],
      sharing_model: { supports_private: true, supports_shared: false, supports_public: true },
    }
    let finishPublish: (r: Response) => void = () => {}
    let finishDelete: (r: Response) => void = () => {}
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'DELETE') return new Promise<Response>(res => { finishDelete = res })
      if (init?.method === 'POST' && url.includes('/api/artifacts/test-doc/publish')) {
        return new Promise<Response>(res => { finishPublish = res })
      }
      if (url.includes('/api/artifacts/publish-providers')) {
        return new Response(JSON.stringify({ providers: [privateCore], kind: 'markdown' }), { status: 200 })
      }
      if (url.includes('/api/publish-providers')) return new Response(JSON.stringify({ providers: [] }), { status: 200 })
      return new Response('{}', { status: 200 })
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const art = artifact(publication({ visibility: 'PRIVATE' }))
    const Host = ({ open }: { open: boolean }) => (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{open ? <PublishHub artifact={art} /> : null}</MemoryRouter>
      </QueryClientProvider>
    )
    const { rerender } = render(<Host open />)
    // Start an update of the private publication, then close the panel mid-request.
    fireEvent.click(await screen.findByText('MarkBin'))
    fireEvent.click(await screen.findByRole('button', { name: /^publish$/i }))
    fireEvent.click(await screen.findByRole('button', { name: /save privately|confirm/i }))
    await waitFor(() => expect(fetchSpy.mock.calls.some(c => (c[1] as RequestInit | undefined)?.method === 'POST')).toBe(true))
    rerender(<Host open={false} />)
    // Reopened: the new panel starts a withdrawal.
    rerender(<Host open />)
    fireEvent.click(await screen.findByRole('button', { name: /^unpublish$/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    expect(await screen.findByRole('button', { name: /unpublishing/i })).toBeTruthy()

    // The old panel's publish response arrives now.
    // The DELETE is still held, so only the publish handler can refresh the artifact:
    // that call proves the handler (and its withdrawal cleanup) has run.
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    finishPublish(new Response(JSON.stringify({ slug: 'test-doc', publication: publication({ visibility: 'PRIVATE' }) }), { status: 200 }))
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['artifact', 'test-doc'] }))
    expect(qc.getMutationCache().findAll({ mutationKey: ['artifact-unpublish', 'test-doc'] })).toHaveLength(1)
    expect(screen.getByRole('button', { name: /unpublishing/i })).toBeTruthy()

    finishDelete(new Response(JSON.stringify({ error: 'destination is not reachable' }), { status: 503 }))
    expect(await screen.findByText(/destination is not reachable/)).toBeTruthy()
  })

  it('refreshes the remote viewer of the withdrawn copy', async () => {
    mockFetch(fetchSpy, () => new Response(JSON.stringify({ slug: 'test-doc', publication: null }), { status: 200 }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter><PublishHub artifact={artifact(publication())} /></MemoryRouter>
      </QueryClientProvider>,
    )
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['remote-artifact', 'markbin', 'abc123'] }))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['remote-artifact-comments', 'markbin', 'abc123'] })
  })

  it('settles the withdrawal when the DELETE answers, not when the refetches finish', async () => {
    mockFetch(fetchSpy, () => new Response(JSON.stringify({ error: 'destination is not reachable' }), { status: 503 }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    // A refetch that never finishes, as a rate-limited read being retried does.
    vi.spyOn(qc, 'invalidateQueries').mockImplementation(() => new Promise<void>(() => {}))
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter><PublishHub artifact={artifact(publication())} /></MemoryRouter>
      </QueryClientProvider>,
    )
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    expect(await screen.findByText(/destination is not reachable/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /unpublishing/i })).toBeNull()
    expect(qc.getMutationCache().findAll({ mutationKey: ['artifact-unpublish', 'test-doc'] }).at(-1)?.state.status).toBe('error')
  })

  it('shows an expired publication\'s date once', async () => {
    mockFetch(fetchSpy, () => new Response('{}', { status: 200 }))
    render(<PublishHub artifact={artifact(publication({ expired: true, expires_at: '2026-01-01T00:00:00Z' }))} />, { wrapper })
    expect(await screen.findByRole('button', { name: /^remove expired copy$/i })).toBeTruthy()
    expect(screen.getAllByText(/expired on/i)).toHaveLength(1)
    // The warning that a new link is created stays.
    expect(screen.getByText(/publishing again creates a new link/i)).toBeTruthy()
  })

  it('shows a pending or refused withdrawal when a reopened panel lands on the expired destination', async () => {
    let settle: (r: Response) => void = () => {}
    mockFetch(fetchSpy, () => new Promise<Response>(res => { settle = res }) as unknown as Response)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const expired = artifact(publication({ expired: true, expires_at: '2026-01-01T00:00:00Z' }))
    const Host = ({ open }: { open: boolean }) => (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{open ? <PublishHub artifact={expired} /> : null}</MemoryRouter>
      </QueryClientProvider>
    )
    const { rerender } = render(<Host open />)
    fireEvent.click(await screen.findByRole('button', { name: /back/i }))
    fireEvent.click(await screen.findByRole('button', { name: /^remove expired copy$/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^remove expired copy$/i }))
    await waitFor(() => expect(deletes(fetchSpy)).toHaveLength(1))

    // Reopened: the panel preselects MarkBin again, and no Back is pressed.
    rerender(<Host open={false} />)
    rerender(<Host open />)
    expect(await screen.findByRole('button', { name: /back/i })).toBeTruthy()
    expect(screen.getByRole('button', { name: /unpublishing/i })).toBeTruthy()

    rerender(<Host open={false} />)
    settle(new Response(JSON.stringify({ error: 'destination is not reachable' }), { status: 503 }))
    await waitFor(() => expect(qc.getMutationCache().getAll().at(-1)?.state.status).toBe('error'))
    rerender(<Host open />)
    expect(await screen.findByRole('button', { name: /back/i })).toBeTruthy()
    expect(await screen.findByText(/destination is not reachable/)).toBeTruthy()
    expect(await screen.findByText('Check that MarkBin is reachable, then try again.')).toBeTruthy()
  })

  it('keeps the refusal on screen when the refetch finds no publication', async () => {
    mockFetch(fetchSpy, () => new Response(
      JSON.stringify({ error: 'artifact test-doc is not published' }), { status: 409 },
    ))
    const { rerender } = render(<PublishHub artifact={artifact(publication())} />, { wrapper })
    fireEvent.click(await screen.findByRole('button', { name: /unpublish/i }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^unpublish$/i }))
    expect(await screen.findByText(/is not published/)).toBeTruthy()
    // No destination was contacted, so no reachability step: the reason says what to do.
    expect(screen.queryByText(/is reachable, then try again/)).toBeNull()
    // Another tab withdrew it: the refetched artifact has no publication.
    rerender(<PublishHub artifact={artifact(null)} />)
    expect(screen.queryByTestId('publish-hub-publication')).toBeNull()
    expect(screen.getByText(/is not published/)).toBeTruthy()
  })

  it('keeps an expired card reachable when its own destination is not listed', async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/artifacts/publish-providers')) {
        return new Response(JSON.stringify({
          providers: [{ ...coreDescriptor, name: 'ephy', display_name: 'Ephy' }], kind: 'markdown',
        }), { status: 200 })
      }
      if (url.includes('/api/publish-providers')) return new Response(JSON.stringify({ providers: [] }), { status: 200 })
      return new Response('{}', { status: 200 })
    })
    render(<PublishHub artifact={artifact(publication({ expired: true, expires_at: '2026-01-01T00:00:00Z' }))} />, { wrapper })
    // The panel preselects MarkBin, which no listing returned: the list and the card show.
    expect(await screen.findByText('Ephy')).toBeTruthy()
    expect(screen.getByTestId('publish-hub-publication')).toBeTruthy()
    expect(screen.getByRole('button', { name: /^remove expired copy$/i })).toBeTruthy()
  })

  it('offers Unpublish on an expired publication, whose record still blocks a switch', async () => {
    mockFetch(fetchSpy, () => new Response('{}', { status: 200 }))
    render(<PublishHub artifact={artifact(publication({ expired: true, expires_at: '2026-01-01T00:00:00Z' }))} />, { wrapper })
    // An expired publication opens the panel on its own destination; Back reaches the list.
    fireEvent.click(await screen.findByRole('button', { name: /back/i }))
    // The copy is already gone, so the button says it removes the expired copy, and the
    // dialog calls the action by the same name.
    expect(screen.queryByRole('button', { name: /^unpublish$/i })).toBeNull()
    fireEvent.click(await screen.findByRole('button', { name: /^remove expired copy$/i }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('button', { name: /^remove expired copy$/i })).toBeTruthy()
    expect(dialog.textContent).toContain('Remove the expired copy?')
    // The copy is gone, so the question names the destination rather than a dead link.
    expect(dialog.textContent).not.toContain(LINK)
    expect(dialog.textContent).toContain('MarkBin')
  })
})
