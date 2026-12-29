/**
 * Removing an artifact from the library refreshes its folder's count.
 *
 * A folder card's "N artifacts", the delete-folder dialog's "contains N" and
 * the empty-folder fast delete all read `item_count` from `['artifact-folders']`
 * (`GET /api/artifact-folders`, counted live on the server). The dashboard's
 * query client keeps that answer forever (staleTime Infinity), so an artifact
 * delete that does not invalidate it leaves every count on its old value until
 * the page is reloaded. Folder moves and folder deletes already invalidate it
 * through `useInvalidateArtifactFolders`; the artifact delete must too.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ComponentType } from 'react'
import ArtifactsPage from '../pages/ArtifactsPage'
import { renderWithProviders, createTestStore } from './helpers'
import { confirmAction } from './confirmAction'
import { sseConnected } from '../store/dashboardSlice'
import { api } from '../api/client'
import type { Artifact, ArtifactFolder } from '../types'

vi.mock('../api/client')
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => true }))
vi.mock('@virtuoso.dev/masonry', () => ({
  VirtuosoMasonry: ({ data, context, ItemContent }: {
    data: unknown[]
    context: unknown
    ItemContent: ComponentType<{ data: unknown; index: number; context: unknown }>
  }) => (
    <div data-testid="masonry">
      {data.map((d, i) => <ItemContent key={i} data={d} index={i} context={context} />)}
    </div>
  ),
}))

const mkArtifact = (slug: string, overrides: Partial<Artifact> = {}): Artifact => ({
  slug,
  name: slug.replace(/-/g, ' '),
  kind: 'widget',
  source: 'chat',
  pinned: true,
  description: '',
  tags: [],
  version: 1,
  created_at: '2026-05-21T22:00:00.000000+00:00',
  updated_at: '2026-05-21T22:00:00.000000+00:00',
  ...overrides,
})

const m = vi.mocked(api)
// The server's state: the folder's count is computed from the live artifacts.
let live: Artifact[] = []
const folderList = (): { folders: ArtifactFolder[] } => ({
  folders: [{ id: 'ops', name: 'Ops', order: 0, parent_id: '', item_count: live.filter(a => a.folder_id === 'ops').length }],
})

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false })))
  live = [mkArtifact('q3-report', { folder_id: 'ops' }), mkArtifact('q4-plan', { folder_id: 'ops' })]
  m.artifacts = vi.fn(async () => ({ artifacts: [...live] }))
  m.artifactFolders = vi.fn(async () => folderList())
  m.artifactSessionDocs = vi.fn(async () => ({ docs: [] }))
  m.getArtifactPublishProviders = vi.fn(async () => ({ providers: [], kind: 'widget' }))
  m.publishProviders = vi.fn(async () => ({ providers: [] }))
  m.themeBoot = vi.fn(async () => ({}))
  m.deleteArtifact = vi.fn(async (slug: string) => {
    live = live.filter(a => a.slug !== slug)
    return { ok: true }
  })
  m.deleteArtifactFolder = vi.fn(async () => ({ ok: true }))
})
afterEach(() => {
  vi.unstubAllGlobals()
})

function renderPage() {
  const store = createTestStore()
  store.dispatch(sseConnected())
  // The dashboard's own default (api/queryClient.ts newQueryClient): an answer stays fresh.
  return renderWithProviders(<ArtifactsPage />, { store, queryDefaults: { staleTime: Infinity } })
}

async function removeFromFolder(slugs: string[]) {
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: 'Open folder Ops' }))
  for (const slug of slugs) {
    await screen.findByText(slug.replace(/-/g, ' '))
    const before = m.deleteArtifact.mock.calls.length
    await user.click(screen.getAllByLabelText('Remove from artifacts library')[0])
    await confirmAction('Remove from library')
    await waitFor(() => expect(m.deleteArtifact.mock.calls.length).toBe(before + 1))
    await waitFor(() => expect(screen.queryByText(slug.replace(/-/g, ' '))).not.toBeInTheDocument())
  }
  await user.click(screen.getByRole('button', { name: 'All Artifacts' }))
  return user
}

describe('ArtifactsPage: removing an artifact refreshes its folder count', () => {
  it('the folder card counts the artifacts left after one is removed', async () => {
    renderPage()
    expect(await screen.findByText('2 artifacts')).toBeInTheDocument()
    await removeFromFolder(['q3-report'])
    expect(await screen.findByText('1 artifact')).toBeInTheDocument()
    expect(screen.queryByText('2 artifacts')).not.toBeInTheDocument()
  })

  it('a folder emptied by removals deletes at once, with no "contains" dialog', async () => {
    renderPage()
    expect(await screen.findByText('2 artifacts')).toBeInTheDocument()
    const user = await removeFromFolder(['q3-report', 'q4-plan'])
    expect(await screen.findByText('0 artifacts')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Actions for folder Ops' }))
    await user.click(await screen.findByText('Delete…'))
    await waitFor(() => expect(m.deleteArtifactFolder).toHaveBeenCalledWith('ops', false))
    expect(screen.queryByText('Delete folder only, keep artifacts')).not.toBeInTheDocument()
  })
})
