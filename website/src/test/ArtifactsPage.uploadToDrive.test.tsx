import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Routes, Route } from 'react-router-dom'
import ArtifactsPage from '../pages/ArtifactsPage'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import type { Artifact, ArtifactPublication, PublishProviderDescriptor } from '../types'
import { findMoreItem, openMore } from './artifactMoreMenu'

vi.mock('../api/client')
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
vi.mock('../pages/ChatPage', () => ({ default: () => <div />, PREFILL_STORAGE_KEY: 'kirocrew_prefill' }))

/**
 * Each library entry offers a one-click upload to the user's own store: the
 * destination a publish with no chosen provider goes to, when that destination
 * keeps the copy behind a sign-in. A second upload is a new version of the same
 * copy, and the copy's link shows once it exists.
 */

const VIEW_URL = 'https://files.example.com/artifact/art-1'

const mk = (overrides: Partial<Artifact> = {}): Artifact => ({
  slug: 'launch-notes',
  name: 'Launch Notes',
  kind: 'markdown',
  source: 'chat',
  pinned: false,
  description: '',
  content: '# Notes',
  tags: [],
  version: 1,
  created_at: '2026-11-01T10:00:00.000000+00:00',
  updated_at: '2026-11-01T10:00:00.000000+00:00',
  ...overrides,
})

const mkPub = (overrides: Partial<ArtifactPublication> = {}): ArtifactPublication => ({
  artifact_id: 'art-1',
  view_url: VIEW_URL,
  provider: 'drive',
  visibility: 'PRIVATE',
  shared_with: [],
  auto_sync: true,
  last_synced_kirocrew_version: 1,
  version_map: {},
  published_at: '2026-11-01T10:05:00Z',
  published_by: 'me',
  last_error: '',
  notice: '',
  ...overrides,
})

const mkProvider = (name: string, overrides: Partial<PublishProviderDescriptor> = {}): PublishProviderDescriptor => ({
  name,
  display_name: name === 'drive' ? 'My Drive' : 'Other Site',
  capabilities: ['content_versions', 'sharing'],
  kind_support: 'native',
  capable: true,
  available: true,
  public_reachable: false,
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
  // No listing, so the page draws no remote section beside the library.
  discovery_model: { list_mine: false, list_shared_with_me: false, list_public: false, full_text_search: false, pull_by_id: false },
  ...overrides,
})

/** `'omit'` leaves `default_provider` out of the answer, as an older gateway does. */
function seed(artifact: Artifact, providers: PublishProviderDescriptor[], defaultProvider: string | null = 'drive') {
  const m = vi.mocked(api)
  m.artifacts = vi.fn().mockResolvedValue({ artifacts: [artifact] })
  m.artifact = vi.fn().mockResolvedValue(artifact)
  m.artifactFolders = vi.fn().mockResolvedValue({ folders: [] })
  m.artifactSessionDocs = vi.fn().mockResolvedValue({ docs: [] })
  m.themeBoot = vi.fn().mockResolvedValue({})
  m.publishProviders = vi.fn().mockResolvedValue({ providers: [] })
  m.getArtifactPublishProviders = vi.fn().mockResolvedValue({
    providers, kind: artifact.kind, ...(defaultProvider === 'omit' ? {} : { default_provider: defaultProvider }),
  })
  m.publishArtifactToCoreProvider = vi.fn()
  m.overwriteRemote = vi.fn()
  m.upstreamStatus = vi.fn().mockResolvedValue({ upstream_ahead: false })
  return m
}

const LIBRARY_MS = { timeout: 5000 }

describe('Artifacts library: Upload to the default store', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    localStorage.setItem('mc-artifacts-view', 'table')
  })

  it('uploads an unpublished artifact privately, then links the copy', async () => {
    const m = seed(mk(), [mkProvider('other'), mkProvider('drive')])
    m.publishArtifactToCoreProvider.mockImplementation(async () => {
      const published = mk({ publication: mkPub() })
      m.artifacts.mockResolvedValue({ artifacts: [published] })
      return published
    })
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    const upload = await screen.findByRole('button', { name: 'Upload a private copy to My Drive' }, LIBRARY_MS)
    expect(screen.queryByRole('link', { name: 'Open in My Drive' })).toBeNull()
    // On a narrow screen the labelled button gives way to the row's named
    // "More actions" menu, so the name keeps its room and the upload keeps its words.
    expect(upload.closest('[data-upload-wide]')).toHaveClass('hidden', 'sm:inline-flex')
    expect(screen.getByRole('button', { name: 'More actions' }).closest('[data-upload-narrow]')).toHaveClass('sm:hidden')

    upload.focus()
    fireEvent.click(upload)
    await waitFor(() => expect(m.publishArtifactToCoreProvider).toHaveBeenCalledWith('launch-notes', 'drive', 'PRIVATE', []))
    // Still one control on the row: it now opens a menu with a new version of
    // the same copy (not a second copy) and the copy's link.
    const control = await screen.findByRole('button', { name: 'Upload a new version to My Drive' }, LIBRARY_MS)
    // The same text button: it still names the destination, not a bare icon.
    expect(control).toHaveTextContent('My Drive')
    // The keyboard user who pressed it is still on it, not dropped to the page.
    await waitFor(() => expect(control).toHaveFocus())
    fireEvent.pointerDown(control, { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const link = await screen.findByRole('menuitem', { name: 'Open in My Drive' }, LIBRARY_MS)
    expect(link).toHaveAttribute('href', VIEW_URL)
    expect(link).toHaveAttribute('target', '_blank')
    expect(screen.getByRole('menuitem', { name: 'Upload a new version to My Drive' })).toBeInTheDocument()
  })

  it('uploads a new version as content only, leaving the copy\'s sharing to the destination', async () => {
    const m = seed(mk({ publication: mkPub({ visibility: 'SHARED', shared_with: ['teammate'] }) }), [mkProvider('drive')])
    m.overwriteRemote.mockResolvedValue(mk({ publication: mkPub({ visibility: 'SHARED', shared_with: ['teammate'] }) }))
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    const control = await screen.findByRole('button', { name: 'Upload a new version to My Drive' }, LIBRARY_MS)
    fireEvent.pointerDown(control, { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Upload a new version to My Drive' }, LIBRARY_MS))
    await waitFor(() => expect(m.overwriteRemote).toHaveBeenCalledWith('launch-notes'))
    // A re-publish would send the recorded audience back and could restore a
    // reader someone revoked at the destination.
    expect(m.publishArtifactToCoreProvider).not.toHaveBeenCalled()
  })

  it('does not overwrite a copy that has newer changes at the destination', async () => {
    const m = seed(mk({ publication: mkPub() }), [mkProvider('drive')])
    m.upstreamStatus = vi.fn().mockResolvedValue({ upstream_ahead: true })
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    const control = await screen.findByRole('button', { name: 'Upload a new version to My Drive' }, LIBRARY_MS)
    fireEvent.pointerDown(control, { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Upload a new version to My Drive' }, LIBRARY_MS))
    expect(await screen.findByTestId('upload-to-drive-error', {}, LIBRARY_MS)).toHaveTextContent('My Drive has a newer version of this copy.')
    expect(m.overwriteRemote).not.toHaveBeenCalled()
  })

  it('keeps an uploaded Recent output in view on Home as it moves to Recent', async () => {
    // Published elsewhere, so they offer no upload of their own.
    const others = Array.from({ length: 8 }, (_, i) => mk({
      slug: `kept-${i}`, name: `Kept ${i}`, updated_at: `2026-11-0${i + 2}T10:00:00.000000+00:00`, publication: mkPub({ provider: 'other' }),
    }))
    const m = seed(mk({ sweepable: true }), [mkProvider('drive')])
    m.artifacts.mockResolvedValue({ artifacts: [mk({ sweepable: true }), ...others] })
    m.publishArtifactToCoreProvider.mockImplementation(async () => {
      const published = mk({ publication: mkPub() })
      m.artifacts.mockResolvedValue({ artifacts: [published, ...others] })
      return published
    })
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    fireEvent.click(await screen.findByRole('button', { name: 'Upload a private copy to My Drive' }, LIBRARY_MS))
    // Once the list says it is no longer output, eight newer Recent entries
    // would push it past the visible slice by date.
    await screen.findByText('No recent output from your sessions', {}, LIBRARY_MS)
    expect(screen.getByRole('button', { name: 'Upload a new version to My Drive' })).toBeInTheDocument()
  })

  it('drops the hand-off from an upload error while a folder name is being typed', async () => {
    const m = seed(mk(), [mkProvider('drive')])
    m.publishArtifactToCoreProvider.mockResolvedValue({ error: 'provider unavailable' })
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    fireEvent.click(await screen.findByRole('button', { name: 'Upload a private copy to My Drive' }, LIBRARY_MS))
    const notice = await screen.findByTestId('upload-to-drive-error', {}, LIBRARY_MS)
    expect(notice).toHaveTextContent('Ask the agent')
    fireEvent.click(screen.getByRole('button', { name: /New folder/i }))
    await screen.findByLabelText('New folder name', {}, LIBRARY_MS)
    // Leaving for chat now would throw away the unsaved folder name.
    await waitFor(() => expect(screen.getByTestId('upload-to-drive-error')).not.toHaveTextContent('Ask the agent'), LIBRARY_MS)
  })

  it('puts a Home card\'s upload in a named menu, not a bare icon', async () => {
    localStorage.setItem('mc-artifacts-view', 'grid')
    seed(mk(), [mkProvider('drive')])
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    await screen.findByText('Launch Notes', {}, LIBRARY_MS)
    const more = await screen.findByRole('button', { name: 'More actions' }, LIBRARY_MS)
    expect(screen.queryByRole('button', { name: 'Upload a private copy to My Drive' })).toBeNull()
    fireEvent.pointerDown(more, { button: 0, ctrlKey: false, pointerType: 'mouse' })
    expect(await screen.findByRole('menuitem', { name: 'Upload a private copy to My Drive' }, LIBRARY_MS)).toBeInTheDocument()
  })

  it('says why an upload failed, in the destination\'s own words', async () => {
    const m = seed(mk(), [mkProvider('drive')])
    m.publishArtifactToCoreProvider.mockResolvedValue({ error: 'Sign-in is missing or expired. Sign in, then try again.' })
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    fireEvent.click(await screen.findByRole('button', { name: 'Upload a private copy to My Drive' }, LIBRARY_MS))
    const notice = await screen.findByTestId('upload-to-drive-error', {}, LIBRARY_MS)
    expect(notice).toHaveTextContent('Upload to My Drive failed')
    expect(notice).toHaveTextContent('Sign-in is missing or expired. Sign in, then try again.')
    expect(screen.getByRole('button', { name: 'Upload a private copy to My Drive' })).toBeInTheDocument()
  })

  it('treats a new version the destination did not take as a failed upload', async () => {
    const m = seed(mk({ publication: mkPub() }), [mkProvider('drive')])
    // A re-publish whose content push failed answers 200 with the reason on the publication.
    m.overwriteRemote.mockResolvedValue(mk({ publication: mkPub({ last_error: 'The copy changed in My Drive since the last upload.' }) }))
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    const control = await screen.findByRole('button', { name: 'Upload a new version to My Drive' }, LIBRARY_MS)
    fireEvent.pointerDown(control, { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Upload a new version to My Drive' }, LIBRARY_MS))
    expect(await screen.findByTestId('upload-to-drive-error', {}, LIBRARY_MS)).toHaveTextContent('The copy changed in My Drive since the last upload.')
  })

  it('treats a new version that pushed nothing as a failed upload', async () => {
    const m = seed(mk({ publication: mkPub() }), [mkProvider('drive')])
    // overwrite-remote answers 200 with overwritten: false, and leaves last_error alone.
    m.overwriteRemote.mockResolvedValue({ ...mk({ publication: mkPub() }), overwrite_result: { overwritten: false, reason: 'provider unavailable' } })
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    const control = await screen.findByRole('button', { name: 'Upload a new version to My Drive' }, LIBRARY_MS)
    fireEvent.pointerDown(control, { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Upload a new version to My Drive' }, LIBRARY_MS))
    expect(await screen.findByTestId('upload-to-drive-error', {}, LIBRARY_MS)).toHaveTextContent('provider unavailable')
  })

  it('says so when the destination list could not be read again, and Retry reads it again', async () => {
    const m = seed(mk(), [mkProvider('drive')])
    const { queryClient } = renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    expect(await screen.findByRole('button', { name: 'Upload a private copy to My Drive' }, LIBRARY_MS)).toBeInTheDocument()
    m.getArtifactPublishProviders.mockRejectedValue(new Error('gateway unreachable'))
    await queryClient.invalidateQueries({ queryKey: ['publish-providers'] })
    const notice = await screen.findByTestId('upload-targets-error', {}, LIBRARY_MS)
    expect(notice).toHaveTextContent('Could not refresh the upload destinations')
    const calls = m.getArtifactPublishProviders.mock.calls.length
    m.getArtifactPublishProviders.mockResolvedValue({ providers: [mkProvider('drive')], kind: 'markdown', default_provider: 'drive' })
    fireEvent.click(within(notice).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(screen.queryByTestId('upload-targets-error')).toBeNull(), LIBRARY_MS)
    expect(m.getArtifactPublishProviders.mock.calls.length).toBeGreaterThan(calls)
  })

  it('says nothing about uploads where the build offers none, even when the list fails', async () => {
    // No default is registered (the core build): the gateway names no default.
    const m = seed(mk(), [mkProvider('drive')], null)
    const { queryClient } = renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    await waitFor(() => expect(queryClient.getQueryState(['publish-providers', 'markdown'])?.status).toBe('success'), LIBRARY_MS)
    m.getArtifactPublishProviders.mockRejectedValue(new Error('gateway unreachable'))
    await queryClient.invalidateQueries({ queryKey: ['publish-providers'] })
    await waitFor(() => expect(queryClient.getQueryState(['publish-providers', 'markdown'])?.status).toBe('error'), LIBRARY_MS)
    expect(screen.queryByTestId('upload-targets-error')).toBeNull()
    expect(screen.queryByRole('button', { name: /^Upload / })).toBeNull()
    // No destination name and no upload wording anywhere on the page.
    expect(document.body).not.toHaveTextContent('My Drive')
    expect(document.body).not.toHaveTextContent(/upload/i)
  })

  it.each([
    ['the default serves links with no sign-in', [mkProvider('drive', { public_reachable: true })], 'drive', mk()],
    ['an older gateway does not say how far its links reach', [mkProvider('drive', { public_reachable: undefined })], 'drive', mk()],
    ['the gateway names no default', [mkProvider('drive')], null, mk()],
    ['an older gateway omits the default', [mkProvider('drive')], 'omit', mk()],
    ['the default cannot hold this kind', [mkProvider('drive', { capable: false, kind_support: 'unsupported' })], 'drive', mk()],
    ['the artifact is published somewhere else', [mkProvider('drive'), mkProvider('other')], 'drive', mk({ publication: mkPub({ provider: 'other' }) })],
    ['its copy has expired', [mkProvider('drive')], 'drive', mk({ publication: mkPub({ expired: true }) })],
  ] as const)('offers no upload when %s', async (_why, providers, defaultProvider, artifact) => {
    seed(artifact, [...providers], defaultProvider)
    const { queryClient } = renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    await screen.findByText('Launch Notes', {}, LIBRARY_MS)
    // Settled, not just asked: the answer has reached the entry before it is checked.
    await waitFor(() => expect(queryClient.getQueryState(['publish-providers', 'markdown'])?.status).toBe('success'), LIBRARY_MS)
    expect(screen.queryByRole('button', { name: /^Upload .*My Drive$/ })).toBeNull()
  })
})

describe('Artifact viewer: Upload to the default store', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.sandboxDocUrl).mockResolvedValue({ url: '/sandbox-doc/test/tok' })
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'launch-notes', versions: [1] })
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'launch-notes', events: [] })
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
  })

  const opened = async () => {
    const r = renderWithProviders(
      <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>,
      { route: '/artifacts/launch-notes' },
    )
    await screen.findByText('Launch Notes', {}, LIBRARY_MS)
    await waitFor(() => expect(r.queryClient.getQueryState(['publish-providers', 'markdown'])?.status).toBe('success'), LIBRARY_MS)
  }

  it('uploads from the More menu and says where the copy is', async () => {
    const m = seed(mk(), [mkProvider('drive')])
    m.publishArtifactToCoreProvider.mockResolvedValue(mk({ publication: mkPub() }))
    await opened()
    fireEvent.click(await findMoreItem('Upload a private copy to My Drive'))
    await waitFor(() => expect(m.publishArtifactToCoreProvider).toHaveBeenCalledWith('launch-notes', 'drive', 'PRIVATE', []))
    const status = await screen.findByTestId('upload-to-drive-status', {}, LIBRARY_MS)
    await waitFor(() => expect(status).toHaveTextContent('Uploaded to My Drive.'))
    expect(screen.getByRole('link', { name: 'Open in My Drive' })).toHaveAttribute('href', VIEW_URL)
  })

  it('says so when the destination list was never read, rather than dropping the upload', async () => {
    const m = seed(mk(), [mkProvider('drive')])
    m.getArtifactPublishProviders.mockRejectedValue(new Error('gateway unreachable'))
    renderWithProviders(
      <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>,
      { route: '/artifacts/launch-notes' },
    )
    const notice = await screen.findByTestId('upload-targets-error', {}, LIBRARY_MS)
    m.getArtifactPublishProviders.mockResolvedValue({ providers: [mkProvider('drive')], kind: 'markdown', default_provider: 'drive' })
    fireEvent.click(within(notice).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(screen.queryByTestId('upload-targets-error')).toBeNull(), LIBRARY_MS)
    expect(await findMoreItem('Upload a private copy to My Drive')).toBeInTheDocument()
  })

  it('reports a never-read list once, where the sync banner already says so for a published artifact', async () => {
    const m = seed(mk({ publication: mkPub() }), [mkProvider('drive')])
    m.getArtifactPublishProviders.mockRejectedValue(new Error('gateway unreachable'))
    renderWithProviders(
      <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>,
      { route: '/artifacts/launch-notes' },
    )
    expect(await screen.findByText('Sync status unavailable', {}, LIBRARY_MS)).toBeInTheDocument()
    expect(screen.queryByTestId('upload-targets-error')).toBeNull()
  })

  it('refreshes the viewer\'s sync status after a new version, so it stops offering the older remote', async () => {
    const m = seed(mk({ publication: mkPub() }), [mkProvider('drive')])
    m.overwriteRemote.mockResolvedValue(mk({ publication: mkPub() }))
    const r = renderWithProviders(
      <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>,
      { route: '/artifacts/launch-notes' },
    )
    await screen.findByText('Launch Notes', {}, LIBRARY_MS)
    const before = m.upstreamStatus.mock.calls.length
    fireEvent.click(await findMoreItem('Upload a new version to My Drive'))
    await waitFor(() => expect(m.overwriteRemote).toHaveBeenCalledWith('launch-notes'))
    // One read checks the copy before the push; one more re-reads it after,
    // so the banner shows the state the new version left.
    await waitFor(() => expect(m.upstreamStatus.mock.calls.length).toBeGreaterThanOrEqual(before + 2), LIBRARY_MS)
    expect(r.queryClient.getQueryData(['upstream-status', 'launch-notes'])).toEqual({ upstream_ahead: false })
  })

  it('offers a new version and the copy\'s link once the artifact is uploaded', async () => {
    seed(mk({ publication: mkPub() }), [mkProvider('drive')])
    await opened()
    expect(await findMoreItem('Upload a new version to My Drive')).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: 'Open in My Drive' })).toHaveAttribute('href', VIEW_URL)
  })

  it('offers nothing when the default serves links with no sign-in', async () => {
    seed(mk(), [mkProvider('drive', { public_reachable: true })])
    await opened()
    openMore()
    await screen.findByRole('menu', {}, LIBRARY_MS)
    expect(screen.getByRole('menuitem', { name: 'Download' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem', { name: /My Drive/ })).toBeNull()
  })
})
