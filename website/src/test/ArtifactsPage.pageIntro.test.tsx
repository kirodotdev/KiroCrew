/** The page guide of Artifacts. What a guide does on any page is pinned on Schedule and Discover (`*.pageIntro.test.tsx`). */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Link, Route, Routes, useLocation } from 'react-router-dom'
import { createConnectedTestStore, renderHookWithProviders, renderWithProviders } from './helpers'
import ArtifactsPage, { VIRTUALIZE_AT } from '../pages/ArtifactsPage'
import { usePageIntro } from '../hooks/usePageIntro'
import { DURABLE_PREF_KEYS } from '../lib/uiPrefsKeys'
import { PREVIEW_FIRST_RUN_CARDS } from '../utils/previewFlags'

// Every viewer here is a teammate of a Shared Crew.
const mocks = vi.hoisted(() => ({ phone: false, artifacts: vi.fn(), artifactFolders: vi.fn(), createArtifactFolder: vi.fn(), createChatSlot: vi.fn(), viewerOwnerOk: async () => false, viewerOwnerOnlyActions: async () => [] }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, { get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue({ docs: [], providers: [], messages: [] })) }),
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => mocks.phone }))
vi.mock('@virtuoso.dev/masonry', () => ({ VirtuosoMasonry: () => null }))

const guide = () => screen.queryByRole('region', { name: 'New here? What artifacts are' })
const press = (name: string) => fireEvent.click(within(guide()!).getByRole('button', { name }))
const Where = () => <span data-testid="where">{useLocation().pathname}</span>

async function visit() {
  const view = renderWithProviders(<>
    <Routes><Route path="/artifacts" element={<ArtifactsPage />} /><Route path="*" element={<Link to="/artifacts">back</Link>} /></Routes>
    <Link to="/library">away</Link><Where />
  </>, { store: createConnectedTestStore(), route: '/artifacts' })
  await screen.findByTestId('page-title')
  await act(async () => {})
  return view
}
async function typeFolderName() {
  fireEvent.click(screen.getByRole('button', { name: 'New folder' }))
  const field = await screen.findByRole('textbox', { name: 'New folder name' })
  fireEvent.change(field, { target: { value: 'Reports' } })
  return field
}
const create = async () => { const field = await typeFolderName(); act(() => field.blur()) }
const rename = async () => {
  fireEvent.keyDown(await screen.findByRole('button', { name: 'Actions for folder Ops' }), { key: 'Enter' })
  fireEvent.click(await screen.findByRole('menuitem', { name: /Rename/ }))
  const field = await screen.findByLabelText('Rename folder')
  fireEvent.change(field, { target: { value: 'Runbooks' } })
  act(() => field.blur())
}
const star = async () => fireEvent.click((await screen.findAllByRole('button', { name: 'Star to keep' }))[0])

beforeEach(() => {
  mocks.phone = false
  window.history.replaceState(null, '', '/artifacts')
  localStorage.setItem(PREVIEW_FIRST_RUN_CARDS, '1')
  mocks.artifacts.mockResolvedValue({ artifacts: [] })
  mocks.artifactFolders.mockResolvedValue({ folders: [] })
  mocks.createArtifactFolder.mockReset().mockResolvedValue({ id: 'f1', name: 'Reports' })
  mocks.createChatSlot.mockResolvedValue({ key: 'new-chat', title: 'New chat' })
})
afterEach(() => { localStorage.clear(); sessionStorage.clear(); vi.clearAllMocks(); window.history.replaceState(null, '', '/') })

describe('the page guide of Artifacts', () => {
  it('is the first thing under the header, also for a teammate, and not there with the preview off', async () => {
    const { unmount } = await visit()
    expect(guide()!.parentElement!.previousElementSibling).toBeNull()
    unmount()
    localStorage.removeItem(PREVIEW_FIRST_RUN_CARDS)
    await visit()
    expect(guide()).toBeNull()
  })

  it('closes on Artifacts alone, and the focus goes to the content', async () => {
    await visit()
    const content = guide()!.parentElement!.parentElement
    press('Close this guide')
    expect(content).toHaveFocus()
    expect(content).toHaveAttribute('tabindex', '-1') // without it a browser would drop the focus
    expect(DURABLE_PREF_KEYS).toContain('kirocrew:page-intro-dismissed:artifacts')
    const shows = (page: 'schedule' | 'artifacts' | 'discover') => renderHookWithProviders(() => usePageIntro(page)).result.current.shown
    expect([shows('schedule'), shows('artifacts'), shows('discover')]).toEqual([true, false, true])
  })

  it('opens a new chat with the message in its box, and saves an open folder name', async () => {
    await visit()
    const field = await typeFolderName()
    act(() => field.blur()) // as a press on the button does
    press('Make one in chat')
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/chat'))
    expect(mocks.createArtifactFolder).toHaveBeenCalledWith(expect.objectContaining({ name: 'Reports' }))
    const stored = Array.from({ length: sessionStorage.length }, (_, i) => sessionStorage.getItem(sessionStorage.key(i)!))
    expect(stored.join()).toContain('Write a one-page summary of this project')
  })

  it.each(['a folder name was opened', 'the page was left and opened again', 'the address changed'])('keeps the user where they are when %s meanwhile', async meanwhile => {
    let created = (_: { key: string; title: string }) => {}
    mocks.createChatSlot.mockImplementation(() => new Promise(resolve => { created = resolve }))
    const { store } = await visit()
    press('Make one in chat')
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    if (meanwhile === 'a folder name was opened') await typeFolderName()
    else if (meanwhile === 'the address changed') window.history.replaceState(null, '', '/library') // the page follows a moment later
    else for (const name of ['away', 'back']) fireEvent.click(await screen.findByRole('link', { name }))
    await act(async () => created({ key: 'new-chat', title: 'New chat' }))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-chat'))
    expect(screen.getByTestId('where')).toHaveTextContent('/artifacts')
  })

  it('keeps the user on the page when the folder is refused, and a second press opens the chat', async () => {
    mocks.createArtifactFolder.mockRejectedValue(new Error('Folders are nested too deep'))
    const { store } = await visit()
    const field = await typeFolderName()
    act(() => field.blur()) // as a press on the button does
    press('Make one in chat')
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-chat'))
    expect(await screen.findByText(/Folders are nested too deep/)).toBeInTheDocument()
    expect(screen.getByTestId('where')).toHaveTextContent('/artifacts')
    await waitFor(() => expect(within(guide()!).getByRole('button', { name: 'Make one in chat' })).not.toHaveAttribute('aria-busy'))
    press('Make one in chat')
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/chat'))
  })

  it('stays busy when a filter reloads the list meanwhile, so one press makes one chat', async () => {
    mocks.createChatSlot.mockImplementation(() => new Promise(() => {}))
    await visit()
    press('Make one in chat')
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    let listed = (_: { artifacts: never[] }) => {}
    mocks.artifacts.mockImplementation(() => new Promise(resolve => { listed = resolve }))
    fireEvent.click(screen.getByRole('combobox', { name: 'Filter by kind' }))
    fireEvent.click(await screen.findByRole('option', { name: 'kind: markdown' }))
    await waitFor(() => expect(guide()).toBeNull())
    await act(async () => listed({ artifacts: [] }))
    await waitFor(() => expect(guide()).not.toBeNull())
    expect(within(guide()!).getByRole('button', { name: 'Make one in chat' })).toHaveAttribute('aria-busy', 'true')
    press('Make one in chat')
    await act(async () => {})
    expect(mocks.createChatSlot).toHaveBeenCalledTimes(1)
  })

  it.each([['latest', 0, 1], ['earlier', 1, 0]])('waits for every save of a folder, and stays for one press when the %s is refused', async (_, saved, refused) => {
    const saves: { in: (v: unknown) => void; refused: (e: Error) => void }[] = []
    mocks.createArtifactFolder.mockImplementation(() => new Promise((resolve, reject) => { saves.push({ in: resolve, refused: reject }) }))
    const { store } = await visit()
    for (let n = 0; n < 2; n++) {
      const field = await typeFolderName()
      act(() => field.blur()) // as a press on the button does
    }
    press('Make one in chat')
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-chat'))
    await act(async () => saves[saved].in({ id: 'f1' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/artifacts')
    await act(async () => saves[refused].refused(new Error('Nested too deep')))
    expect(await screen.findByText(/Nested too deep/)).toBeInTheDocument()
    expect(screen.getByTestId('where')).toHaveTextContent('/artifacts')
    await waitFor(() => expect(within(guide()!).getByRole('button', { name: 'Make one in chat' })).not.toHaveAttribute('aria-busy'))
    press('Make one in chat')
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/chat'))
  })

  it.each([['rename', '/chat'], ['new folder', '/artifacts']])('after a refused %s, then a rename that is in, a press leads to %s', async (first, page) => {
    mocks.artifactFolders.mockResolvedValue({ folders: [{ id: 'ops', name: 'Ops', order: 0, parent_id: '' }] })
    const update = vi.fn().mockResolvedValue({})
    Object.assign(mocks, { updateArtifactFolder: update })
    const { store } = await visit()
    const [save, again] = first === 'rename' ? [update, rename] : [mocks.createArtifactFolder, create]
    save.mockRejectedValueOnce(new Error('Refused'))
    await again()
    expect(await screen.findByText(/Refused/)).toBeInTheDocument()
    update.mockClear()
    await rename()
    await waitFor(() => expect(update).toHaveBeenCalled())
    press('Make one in chat')
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-chat'))
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent(page))
  })

  it('says why the user stays before an older error, until the folder is saved', async () => {
    mocks.artifacts.mockResolvedValue({ artifacts: [{ slug: 'demo', name: 'Demo', kind: 'markdown', version: 1, tags: [], source: 'chat', updated_at: '2026-01-01T00:00:00Z' }] })
    Object.assign(mocks, { setArtifactPinned: vi.fn().mockRejectedValue(new Error('No star')) })
    mocks.createArtifactFolder.mockRejectedValueOnce(new Error('Too deep'))
    await visit()
    await star()
    expect(await screen.findByText(/No star/)).toBeInTheDocument()
    await create()
    press('Make one in chat')
    expect(await screen.findByText(/Too deep/)).toBeInTheDocument()
    await create()
    expect(await screen.findByText(/No star/)).toBeInTheDocument()
  })

  it('still says why the user stays when an older error goes or another folder is renamed, and then says each newer error', async () => {
    mocks.artifacts.mockResolvedValue({ artifacts: [{ slug: 'demo', name: 'Demo', kind: 'markdown', version: 1, tags: [], source: 'chat', updated_at: '2026-01-01T00:00:00Z' }] })
    mocks.artifactFolders.mockResolvedValue({ folders: [{ id: 'ops', name: 'Ops', order: 0, parent_id: '' }] })
    const pin = vi.fn().mockRejectedValue(new Error('No star'))
    const update = vi.fn().mockRejectedValue(new Error('Name taken'))
    Object.assign(mocks, { setArtifactPinned: pin, updateArtifactFolder: update })
    let refuse = (_: Error) => {}
    mocks.createArtifactFolder.mockImplementationOnce(() => new Promise((_, reject) => { refuse = reject }))
    await visit()
    await rename()
    expect(await screen.findByText(/Name taken/)).toBeInTheDocument()
    await star()
    expect(await screen.findByText(/No star/)).toBeInTheDocument()
    await create()
    await create()
    press('Make one in chat')
    await act(async () => refuse(new Error('Too deep'))) // the earlier save: its mutation knows the later one alone
    expect(await screen.findByText(/Too deep/)).toBeInTheDocument()
    pin.mockResolvedValue({})
    await star()
    await waitFor(() => expect(pin).toHaveBeenCalledTimes(2))
    await act(async () => {})
    expect(screen.getByText(/Too deep/)).toBeInTheDocument()
    update.mockResolvedValue({})
    await rename()
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
    await act(async () => {})
    expect(screen.getByText(/Too deep/)).toBeInTheDocument()
    pin.mockRejectedValue(new Error('No star again'))
    await star()
    expect(await screen.findByText(/No star again/)).toBeInTheDocument()
    update.mockRejectedValue(new Error('Name taken again')) // the banner's own order has the star first
    await rename()
    expect(await screen.findByText(/Name taken again/)).toBeInTheDocument()
  })

  it('says the later of two refusals, and the earlier once the later is mended', async () => {
    mocks.artifactFolders.mockResolvedValue({ folders: [{ id: 'ops', name: 'Ops', order: 0, parent_id: '' }] })
    const update = vi.fn().mockRejectedValue(new Error('Name taken'))
    Object.assign(mocks, { updateArtifactFolder: update })
    let refuse = (_: Error) => {}
    mocks.createArtifactFolder.mockImplementationOnce(() => new Promise((_, reject) => { refuse = reject }))
    const { store } = await visit()
    await create()
    await create()
    await act(async () => refuse(new Error('Too deep')))
    await rename()
    expect(await screen.findByText(/Name taken/)).toBeInTheDocument()
    press('Make one in chat')
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-chat'))
    await waitFor(() => expect(within(guide()!).getByRole('button', { name: 'Make one in chat' })).not.toHaveAttribute('aria-busy'))
    expect(screen.getByText(/Name taken/)).toBeInTheDocument()
    update.mockResolvedValue({})
    await rename()
    expect(await screen.findByText(/Too deep/)).toBeInTheDocument()
  })

  it('lets a phone scroll the page while it shows, and the gallery alone after', async () => {
    mocks.phone = true
    localStorage.setItem('mc-artifacts-view', 'grid')
    mocks.artifacts.mockResolvedValue({ artifacts: Array.from({ length: VIRTUALIZE_AT }, (_, i) => ({ slug: `demo-${i}`, name: `Demo ${i}`, kind: 'markdown', version: 1, tags: [], source: 'chat', description: '', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z' })) })
    await visit()
    expect(screen.getByTestId('artifacts-scroll-host')).toHaveClass('overflow-y-auto')
    press('Close this guide')
    expect(screen.getByTestId('artifacts-scroll-host')).toHaveClass('overflow-hidden')
  })
})
