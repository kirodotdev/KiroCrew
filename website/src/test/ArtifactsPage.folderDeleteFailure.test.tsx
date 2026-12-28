import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ComponentType } from 'react'
import ArtifactsPage from '../pages/ArtifactsPage'
import { renderWithProviders, createTestStore } from './helpers'
import { sseConnected } from '../store/dashboardSlice'
import { api } from '../api/client'
import type { ArtifactFolder } from '../types'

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

// The route's 502 for a cascade over a published artifact whose copy will not come down
// (api_artifact_folder_delete); the client raises it with this text.
const PUBLISHED_COPY_REFUSAL =
  'This folder was not deleted: the published copy of q3-report could not be withdrawn, ' +
  'and deleting it would leave a public copy with nothing able to take it down. ' +
  'Restore access to its destination and try again.'

const mkFolder = (id: string, name: string, overrides: Partial<ArtifactFolder> = {}): ArtifactFolder => ({
  id, name, order: 0, parent_id: '', item_count: 0, ...overrides,
})

const m = vi.mocked(api)
let folders: ArtifactFolder[] = []
const unhandled = vi.fn()

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false })))
  folders = []
  m.artifacts = vi.fn(async () => ({ artifacts: [] }))
  m.artifactFolders = vi.fn(async () => ({ folders }))
  m.artifactSessionDocs = vi.fn(async () => ({ docs: [] }))
  m.getArtifactPublishProviders = vi.fn(async () => ({ providers: [], kind: 'widget' }))
  m.publishProviders = vi.fn(async () => ({ providers: [] }))
  m.themeBoot = vi.fn(async () => ({}))
  m.updateArtifactFolder = vi.fn(async () => ({ ok: true }))
  m.deleteArtifactFolder = vi.fn(async (id: string) => {
    folders = folders.filter(f => f.id !== id)
    return { ok: true }
  })
  process.on('unhandledRejection', unhandled)
})
afterEach(() => {
  process.off('unhandledRejection', unhandled)
  vi.unstubAllGlobals()
})

const connectedStore = () => {
  const s = createTestStore()
  s.dispatch(sseConnected())
  return s
}
const folderMenuFor = (name: string) => screen.getByRole('button', { name: `Actions for folder ${name}` })

async function openPage(listed: ArtifactFolder[]) {
  folders = listed
  renderWithProviders(<ArtifactsPage />, { store: connectedStore() })
  await waitFor(() => expect(screen.getByRole('button', { name: `Open folder ${listed[0].name}` })).toBeInTheDocument())
}

/** Waits for the folder list the delete's settle step refetches, then checks the folder is still listed. */
async function expectFolderStillListed(name: string, readsBefore: number) {
  await waitFor(() => expect(m.artifactFolders.mock.calls.length).toBeGreaterThan(readsBefore))
  expect(screen.getByRole('button', { name: `Open folder ${name}` })).toBeInTheDocument()
}

describe('ArtifactsPage: a refused folder write is reported on the page banner', () => {
  it('reports a refused rename (the guarded sibling)', async () => {
    const user = userEvent.setup()
    await openPage([mkFolder('ops', 'Ops')])
    m.updateArtifactFolder.mockRejectedValueOnce(new Error('folder rename refused'))
    await user.click(folderMenuFor('Ops'))
    await user.click(await screen.findByText('Rename'))
    const input = await screen.findByRole('textbox', { name: /folder/i })
    await user.clear(input)
    await user.type(input, 'Runbooks{Enter}')
    expect(await screen.findByText(/folder rename refused/)).toBeInTheDocument()
    expect(unhandled).not.toHaveBeenCalled()
  })

  it('reports a refused delete of an empty folder, which has no dialog', async () => {
    const user = userEvent.setup()
    await openPage([mkFolder('ops', 'Ops', { item_count: 0 })])
    m.deleteArtifactFolder.mockRejectedValueOnce(new Error('folder not found'))
    const readsBefore = m.artifactFolders.mock.calls.length
    await user.click(folderMenuFor('Ops'))
    await user.click(await screen.findByText('Delete…'))
    await waitFor(() => expect(m.deleteArtifactFolder).toHaveBeenCalledWith('ops', false))
    expect(await screen.findByText(/folder not found/)).toBeInTheDocument()
    await expectFolderStillListed('Ops', readsBefore)
    expect(unhandled).not.toHaveBeenCalled()
  })

  it.each([
    ['Delete folder and all contents', true, PUBLISHED_COPY_REFUSAL, /published copy of q3-report could not be withdrawn/],
    ['Delete folder only, keep artifacts', false, 'folder delete failed', /folder delete failed/],
  ])('reports a refused delete confirmed in the dialog: %s', async (choice, deleteContents, refusal, shown) => {
    const user = userEvent.setup()
    await openPage([mkFolder('ops', 'Ops', { item_count: 4 })])
    m.deleteArtifactFolder.mockRejectedValueOnce(new Error(refusal))
    const readsBefore = m.artifactFolders.mock.calls.length
    await user.click(folderMenuFor('Ops'))
    await user.click(await screen.findByText('Delete…'))
    await user.click(await screen.findByText(choice))
    await waitFor(() => expect(m.deleteArtifactFolder).toHaveBeenCalledWith('ops', deleteContents))
    expect(await screen.findByText(shown)).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText(choice)).not.toBeInTheDocument())
    await expectFolderStillListed('Ops', readsBefore)
    expect(unhandled).not.toHaveBeenCalled()
  })

  it('clears the banner when a later delete of the folder succeeds', async () => {
    const user = userEvent.setup()
    await openPage([mkFolder('ops', 'Ops', { item_count: 0 })])
    m.deleteArtifactFolder.mockRejectedValueOnce(new Error('folder delete failed'))
    await user.click(folderMenuFor('Ops'))
    await user.click(await screen.findByText('Delete…'))
    expect(await screen.findByText(/folder delete failed/)).toBeInTheDocument()
    await user.click(folderMenuFor('Ops'))
    await user.click(await screen.findByText('Delete…'))
    await waitFor(() => expect(m.deleteArtifactFolder).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Open folder Ops' })).not.toBeInTheDocument())
    expect(screen.queryByText(/folder delete failed/)).not.toBeInTheDocument()
    expect(unhandled).not.toHaveBeenCalled()
  })

  it('shows no banner when the delete succeeds', async () => {
    const user = userEvent.setup()
    await openPage([mkFolder('ops', 'Ops', { item_count: 0 })])
    await user.click(folderMenuFor('Ops'))
    await user.click(await screen.findByText('Delete…'))
    await waitFor(() => expect(m.deleteArtifactFolder).toHaveBeenCalledWith('ops', false))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Open folder Ops' })).not.toBeInTheDocument())
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(unhandled).not.toHaveBeenCalled()
  })
})
