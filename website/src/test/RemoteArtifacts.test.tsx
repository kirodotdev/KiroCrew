import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ComponentType } from 'react'
import ArtifactsPage from '../pages/ArtifactsPage'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import type { Artifact, PublishProviderDescriptor, RemoteArtifact } from '../types'

vi.mock('../api/client')

// VirtuosoMasonry virtualizes against real layout, which jsdom lacks — mock it
// to a plain map so card content renders (same shim as ArtifactsPage.test.tsx).
vi.mock('@virtuoso.dev/masonry', () => ({
  VirtuosoMasonry: ({ data, context, ItemContent }: {
    data: unknown[]
    context: unknown
    ItemContent: ComponentType<{ data: unknown; index: number; context: unknown }>
  }) => (
    <div data-testid="masonry">
      {data.map((d, i) => (
        <ItemContent key={i} data={d} index={i} context={context} />
      ))}
    </div>
  ),
}))

const mkArtifact = (slug: string, overrides: Partial<Artifact> = {}): Artifact => ({
  slug,
  name: slug.replace(/-/g, ' '),
  kind: 'widget',
  source: 'chat',
  // The library defaults to the "Starred" view (pinnedOnly), so a fixture must
  // be pinned to render as a card. Mirrors ArtifactsPage.test.tsx's helper.
  pinned: true,
  description: '',
  tags: [],
  version: 1,
  created_at: '2026-05-21T22:00:00.000000+00:00',
  updated_at: '2026-05-21T22:00:00.000000+00:00',
  ...overrides,
})

const mkProvider = (name: string, overrides: Partial<PublishProviderDescriptor> = {}): PublishProviderDescriptor => ({
  name,
  display_name: `${name[0].toUpperCase()}${name.slice(1)} Provider`,
  capabilities: ['content_versions', 'sharing'],
  kind_support: 'native',
  capable: true,
  sharing_model: {
    supports_private: true,
    supports_shared: true,
    supports_public: true,
    principal_kind: 'user',
    supports_roles: false,
    supports_expiration: false,
    programmable: true,
    out_of_band_url: '',
  },
  sync_model: { authority: 'mirror', concurrency: 'token', collab_mode: 'mirror' },
  discovery_model: {
    list_mine: true,
    list_shared_with_me: true,
    list_public: true,
    full_text_search: false,
    pull_by_id: true,
  },
  ...overrides,
})

const mkRemote = (id: string): RemoteArtifact => ({
  external_id: id,
  title: `Remote ${id}`,
  owner: 'someone',
  view_url: `https://remote.example.com/a/${id}`,
  updated_at: '2026-07-01T00:00:00Z',
  snippet: '',
  tags: [],
  local_slug: null,
})

// The gateway's answer for a browse scope the provider does not list.
const scopeUnsupported = (scope?: string) => new ApiError(
  400,
  `companion does not support ${scope} listing`,
  JSON.stringify({ error: `companion does not support ${scope} listing`, code: 'scope_unsupported' }),
)

// A scope fallback is a chain of queries, each settling only after the previous
// answer and the skip effect it triggers; under a loaded coverage runner that
// outlasts the default one-second wait.
const SCOPE_CHAIN_TIMEOUT_MS = 5_000

/** The provider's section opens from its heading; it is closed when the page opens. */
async function openSection(name = 'On Companion Provider') {
  await userEvent.click(await screen.findByRole('button', { name }, { timeout: SCOPE_CHAIN_TIMEOUT_MS }))
}

describe('ArtifactsPage remote-browse gating', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api).artifacts = vi.fn().mockResolvedValue({ artifacts: [mkArtifact('local-a')] })
  })

  it('renders NO remote section when the provider registry is empty (public edition)', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({ providers: [], kind: 'widget' })
    const browse = vi.fn()
    vi.mocked(api).browseRemoteArtifacts = browse
    renderWithProviders(<ArtifactsPage />)
    await waitFor(() => expect(screen.getByText('local a')).toBeInTheDocument())
    // Zero remote pixels AND zero remote requests.
    expect(screen.queryByText(/^On /)).not.toBeInTheDocument()
    expect(browse).not.toHaveBeenCalled()
  })

  it('renders a browse section per registered discovery-capable provider', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion')],
      kind: 'widget',
    })
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockResolvedValue({ artifacts: [mkRemote('ext-1')] })
    renderWithProviders(<ArtifactsPage />)
    await openSection()
    expect(screen.getByText('Remote ext-1')).toBeInTheDocument()
    // The browse call was routed by provider name, not a hardcoded vendor.
    expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenCalledWith('companion', { scope: 'mine' })
  })

  it('shows the section closed under its heading until the heading opens it', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion')],
      kind: 'widget',
    })
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockResolvedValue({ artifacts: [mkRemote('ext-1')] })
    renderWithProviders(<ArtifactsPage />)
    // The heading waits on the provider-list read, then the section's browse read.
    const heading = await screen.findByRole('button', { name: 'On Companion Provider' }, { timeout: SCOPE_CHAIN_TIMEOUT_MS })
    expect(heading).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Remote ext-1')).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/Filter Companion Provider artifacts/i)).not.toBeInTheDocument()

    await userEvent.click(heading)
    expect(heading).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('Remote ext-1')).toBeInTheDocument()

    await userEvent.click(heading)
    expect(heading).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Remote ext-1')).not.toBeInTheDocument()
  })

  it('renders NO section for a discovery-capable provider whose tooling is absent', async () => {
    // available: false means the provider's tooling is not installed here, so
    // every browse it could make fails. Its only possible rendering is an error
    // card, and nothing inside the section installs anything.
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion', { available: false })],
      kind: 'widget',
    })
    const browse = vi.fn()
    vi.mocked(api).browseRemoteArtifacts = browse
    renderWithProviders(<ArtifactsPage />)
    await waitFor(() => expect(screen.getByText('local a')).toBeInTheDocument())
    expect(screen.queryByText('On Companion Provider')).not.toBeInTheDocument()
    expect(browse).not.toHaveBeenCalled()
  })

  it('renders the section for an installed provider (available: true)', async () => {
    // The filter must key on the explicit false, not on truthiness: an
    // available provider is exactly the case the section exists for.
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion', { available: true })],
      kind: 'widget',
    })
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockResolvedValue({ artifacts: [mkRemote('ext-9')] })
    renderWithProviders(<ArtifactsPage />)
    await openSection()
    expect(screen.getByText('Remote ext-9')).toBeInTheDocument()
  })

  it('dedups rows that already exist locally (local_slug set)', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion')],
      kind: 'widget',
    })
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockResolvedValue({
      artifacts: [{ ...mkRemote('ext-1'), local_slug: 'local-a' }, mkRemote('ext-2')],
    })
    renderWithProviders(<ArtifactsPage />)
    await openSection()
    await waitFor(() => expect(screen.getByText('Remote ext-2')).toBeInTheDocument())
    expect(screen.queryByText('Remote ext-1')).not.toBeInTheDocument()
  })

  it('keeps a remote browse failure bounded and actionable', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion')],
      kind: 'widget',
    })
    let rejectBrowse!: (error: Error) => void
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockReturnValue(
      new Promise((_resolve, reject) => { rejectBrowse = reject }),
    )
    renderWithProviders(<ArtifactsPage />)
    await waitFor(() => expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenCalledTimes(1))
    await act(async () => { rejectBrowse(new Error('remote down')) })

    const notice = await screen.findByTestId('remote-browse-error-companion')
    const row = notice.parentElement
    expect(screen.getByText('local a')).toBeInTheDocument()
    expect(notice).toHaveTextContent('Companion Provider')
    expect(notice).toHaveTextContent('remote down')
    expect(notice.querySelector('.line-clamp-2')).toBeInTheDocument()
    expect(row?.className).toContain('max-w-lg')
    // The clamped tail rides ErrorNotice's own truncation affordance, on the
    // message span -- not a row-level `title` that also fires over Retry.
    expect(row).not.toHaveAttribute('title')
    expect(notice.querySelector('.line-clamp-2')).toHaveAttribute('title', 'remote down')
    expect(screen.queryByText('On Companion Provider')).not.toBeInTheDocument()

    await userEvent.click(within(row as HTMLElement).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenCalledTimes(2))
  })

  it('skips a scope the provider answers scope_unsupported for and lists the next one', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion')],
      kind: 'widget',
    })
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockImplementation(async (_p, opts) => {
      if (opts?.scope === 'mine') throw scopeUnsupported('mine')
      return { artifacts: [mkRemote(`ext-${opts?.scope}`)] }
    })
    renderWithProviders(<ArtifactsPage />)
    // Chain: providers query -> `mine` browse answers scope_unsupported -> the
    // skip effect -> `shared` browse resolves and renders its row.
    await openSection()
    await waitFor(
      () => expect(screen.getByText('Remote ext-shared')).toBeInTheDocument(),
      { timeout: SCOPE_CHAIN_TIMEOUT_MS },
    )
    expect(screen.getByText('On Companion Provider')).toBeInTheDocument()
    expect(screen.queryByTestId('remote-browse-error-companion')).not.toBeInTheDocument()
    expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenNthCalledWith(1, 'companion', { scope: 'mine' })
    expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenNthCalledWith(2, 'companion', { scope: 'shared' })
    expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenCalledTimes(2)
  })

  it('renders NO section and NO error when every advertised scope is unsupported', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion', {
        discovery_model: {
          list_mine: true, list_shared_with_me: false, list_public: true,
          full_text_search: false, pull_by_id: true,
        },
      })],
      kind: 'widget',
    })
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockImplementation(async (_p, opts) => {
      throw scopeUnsupported(opts?.scope)
    })
    const { queryClient } = renderWithProviders(<ArtifactsPage />)
    // Positive signal before the absence checks: the section has moved past its
    // last advertised scope, so it read both answers and has nothing left to ask.
    // Chain: providers query -> `mine` browse -> skip effect -> `public` browse
    // -> skip effect -> the disabled query for "no scope left".
    await waitFor(() => expect(queryClient.getQueryCache().find({
      queryKey: ['remote-artifacts', 'companion', ['scope', undefined]], exact: true,
    })).toBeDefined(), { timeout: SCOPE_CHAIN_TIMEOUT_MS })
    expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenNthCalledWith(1, 'companion', { scope: 'mine' })
    expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenNthCalledWith(2, 'companion', { scope: 'public' })
    expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenCalledTimes(2)
    expect(await screen.findByText('local a')).toBeInTheDocument()
    expect(screen.queryByText('On Companion Provider')).not.toBeInTheDocument()
    expect(screen.queryByTestId('remote-browse-error-companion')).not.toBeInTheDocument()
  })

  it('full-text search keeps the filter input focused and mounted across keystrokes', async () => {
    // full_text_search=true routes each keystroke through the /browse?q= query
    // (its own query key). keepPreviousData must keep the section mounted so
    // the SearchInput retains focus mid-word instead of unmounting per char.
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion', {
        discovery_model: {
          list_mine: true, list_shared_with_me: false, list_public: false,
          full_text_search: true, pull_by_id: true,
        },
      })],
      kind: 'widget',
    })
    let call = 0
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockImplementation(async () => {
      call += 1
      return { artifacts: [mkRemote(`ext-${call}`)] }
    })
    renderWithProviders(<ArtifactsPage />)
    await openSection()

    const input = screen.getByPlaceholderText(/Filter Companion Provider artifacts/i) as HTMLInputElement
    input.focus()
    expect(document.activeElement).toBe(input)
    await userEvent.type(input, 'dash')
    // The input survived every keystroke (never unmounted) and kept focus.
    expect(document.activeElement).toBe(input)
    expect(input.value).toBe('dash')
  })

  it('paginates: a next_page_token surfaces Load more, which fetches the next page', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion')],
      kind: 'widget',
    })
    // Page 1 hands out a next_page_token; page 2 is terminal (no token). Without
    // the pageToken wiring the second page would be unreachable.
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockImplementation(async (_p, opts) => {
      if (opts?.pageToken === 'tok-2') {
        return { artifacts: [mkRemote('ext-2')], next_page_token: null }
      }
      return { artifacts: [mkRemote('ext-1')], next_page_token: 'tok-2' }
    })
    renderWithProviders(<ArtifactsPage />)
    await openSection()
    await waitFor(() => expect(screen.getByText('Remote ext-1')).toBeInTheDocument())
    // Page 2 is not fetched until the user asks for it.
    expect(screen.queryByText('Remote ext-2')).not.toBeInTheDocument()

    // The control carries a stable accessible name (aria-label) so it is
    // identifiable even in its loading state where it renders only a spinner.
    const loadMore = screen.getByRole('button', { name: /load more companion provider artifacts/i })
    await userEvent.click(loadMore)
    await waitFor(() => expect(screen.getByText('Remote ext-2')).toBeInTheDocument())
    // Both pages now show, and the token was forwarded to the provider.
    expect(screen.getByText('Remote ext-1')).toBeInTheDocument()
    expect(vi.mocked(api).browseRemoteArtifacts).toHaveBeenCalledWith('companion', {
      scope: 'mine',
      pageToken: 'tok-2',
    })
    // Terminal page dropped the token → no more Load more.
    expect(screen.queryByRole('button', { name: /load more/i })).not.toBeInTheDocument()
  })

  it('keeps keyboard focus on Load more while a page loads, and ignores a second press', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion')],
      kind: 'widget',
    })
    // Page 2 is held open, then hands out another token, so the button stays
    // mounted across the load and the focus it held can be checked after.
    let releasePage2!: () => void
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockImplementation((_p, opts) => {
      if (opts?.pageToken === 'tok-2') {
        return new Promise(resolve => {
          releasePage2 = () => resolve({ artifacts: [mkRemote('ext-2')], next_page_token: 'tok-3' })
        })
      }
      return Promise.resolve({ artifacts: [mkRemote('ext-1')], next_page_token: 'tok-2' })
    })
    renderWithProviders(<ArtifactsPage />)
    await openSection()
    await waitFor(() => expect(screen.getByText('Remote ext-1')).toBeInTheDocument())

    const loadMore = screen.getByRole('button', { name: /load more companion provider artifacts/i })
    loadMore.focus()
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(loadMore).toHaveAttribute('aria-disabled', 'true'))
    // `aria-disabled`, not `disabled`: a disabled button leaves the tab order
    // and drops a keyboard user's focus to the page while the page loads.
    expect(loadMore).not.toBeDisabled()
    expect(loadMore).toHaveFocus()
    const calls = vi.mocked(api).browseRemoteArtifacts.mock.calls.length
    await userEvent.keyboard('{Enter}')
    expect(vi.mocked(api).browseRemoteArtifacts.mock.calls.length).toBe(calls)

    await act(async () => { releasePage2() })
    await waitFor(() => expect(screen.getByText('Remote ext-2')).toBeInTheDocument())
    expect(loadMore).not.toHaveAttribute('aria-disabled')
    expect(loadMore).toHaveFocus()
  })

  it('names the Load more button for the page load while it is busy, then restores the name', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi.fn().mockResolvedValue({
      providers: [mkProvider('companion')],
      kind: 'widget',
    })
    // Hold page 2 open so the in-flight state is observable without a timer.
    let finishPage2: (value: { artifacts: RemoteArtifact[]; next_page_token: string | null }) => void = () => {}
    const page2 = new Promise<{ artifacts: RemoteArtifact[]; next_page_token: string | null }>((resolve) => {
      finishPage2 = resolve
    })
    vi.mocked(api).browseRemoteArtifacts = vi.fn().mockImplementation(async (_p, opts) => {
      if (opts?.pageToken === 'tok-2') return page2
      return { artifacts: [mkRemote('ext-1')], next_page_token: 'tok-2' }
    })
    renderWithProviders(<ArtifactsPage />)
    await openSection()
    await waitFor(() => expect(screen.getByText('Remote ext-1')).toBeInTheDocument())

    await userEvent.click(screen.getByRole('button', { name: /^load more companion provider artifacts$/i }))

    // The busy button says why it is unavailable, instead of keeping the idle
    // name a screen reader reads as an unavailable "Load more".
    const loading = await screen.findByRole('button', { name: /^loading more companion provider artifacts/i })
    expect(loading).toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByRole('button', { name: /^load more companion provider artifacts$/i })).not.toBeInTheDocument()

    await act(async () => { finishPage2({ artifacts: [mkRemote('ext-2')], next_page_token: 'tok-3' }) })

    // Settled with another page available: the idle name returns on an available button.
    const idle = await screen.findByRole('button', { name: /^load more companion provider artifacts$/i })
    expect(idle).not.toHaveAttribute('aria-disabled')
    expect(screen.queryByRole('button', { name: /^loading more/i })).not.toBeInTheDocument()
  })
})
