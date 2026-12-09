/**
 * An unsaved edit buffer answers the app shell's leave check.
 *
 * Exits the page does not own — the global sidebar, the command palette, and a
 * popout's forwarded navigation intent — ask `useMayLeaveForNavigation` before
 * they swap the route. A client-side route change never fires `beforeunload`,
 * so without a registered guard those exits discarded the edit silently. The
 * registry needs a synchronous answer, so a dirty buffer refuses and opens the
 * app's async discard dialog instead of `window.confirm`.
 *
 * `ContentRenderer` is mocked to a textarea for the same reason as in
 * ArtifactDetailPage.dirtyDelete.test.tsx: Monaco renders no input under jsdom.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, fireEvent, act, within, renderHook } from '@testing-library/react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { Routes, Route } from 'react-router-dom'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { NavigationLeaveGuardProvider, useMayLeaveForNavigation } from '../components/NavigationLeaveGuard'
import { renderWithProviders } from './helpers'
import { openMore, closeMore } from './artifactMoreMenu'
import { api } from '../api/client'
import { __resetArtifactEditing } from '../utils/artifactEditGuard'
import type { Artifact } from '../types'

vi.mock('../api/client')
vi.mock('../pages/ChatPage', () => ({
  default: () => <div data-testid="chat-page" />,
  PREFILL_STORAGE_KEY: 'kirocrew_prefill',
}))
vi.mock('../components/ContentRenderer', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../components/ContentRenderer')>()),
  ContentRenderer: ({ editing, displayContent, onChange }: {
    editing: boolean; displayContent: string; onChange: (v: string) => void
  }) => editing
    ? <textarea aria-label="editor" defaultValue={displayContent} onChange={e => onChange(e.target.value)} />
    : <div>{displayContent}</div>,
}))

const mkArtifact = (o: Partial<Artifact> = {}): Artifact => ({
  slug: 'cr-queue', name: 'CR Queue', kind: 'markdown', source: 'chat', description: '',
  tags: [], version: 1, created_at: '2026-05-21T22:00:00.000000+00:00',
  updated_at: '2026-05-21T22:30:00.000000+00:00', content: '# v1', ...o,
})

let ask: (resume?: () => void) => boolean = () => true
function ShellProbe() {
  ask = useMayLeaveForNavigation()
  return null
}

function renderPage() {
  return renderWithProviders(
    <NavigationLeaveGuardProvider>
      <ShellProbe />
      <Routes>
        <Route path="/artifacts/:slug" element={<ArtifactDetailPage />} />
      </Routes>
    </NavigationLeaveGuardProvider>,
    { route: '/artifacts/cr-queue' },
  )
}

async function enterEditMode() {
  renderPage()
  await waitFor(() => expect(screen.getByLabelText('Toggle agent chat')).toBeInTheDocument())
  fireEvent.click(screen.getByRole('button', { description: /edit content/i }))
  return screen.findByLabelText('editor')
}

describe('ArtifactDetailPage app-shell leave guard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    __resetArtifactEditing()
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(mkArtifact())
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'cr-queue', versions: [1] })
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'cr-queue', events: [] })
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('refuses a shell exit over a dirty buffer and offers the app discard dialog', async () => {
    const nativeConfirm = vi.spyOn(window, 'confirm')
    const editor = await enterEditMode()
    fireEvent.change(editor, { target: { value: '# unsaved work' } })
    let answer = true
    act(() => { answer = ask() })
    expect(answer).toBe(false)
    expect(nativeConfirm).not.toHaveBeenCalled()
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/discard unsaved changes/i)).toBeInTheDocument()
    // Asking again while the dialog is open still refuses and shows one dialog.
    act(() => { answer = ask() })
    expect(answer).toBe(false)
    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    fireEvent.click(within(dialog).getByRole('button', { name: /discard changes/i }))
    await waitFor(() => expect(screen.queryByLabelText('editor')).toBeNull())
    // The buffer is gone, so the repeated navigation leaves without asking.
    expect(ask()).toBe(true)
  })

  it('finishes the refused navigation once the discard is confirmed', async () => {
    const editor = await enterEditMode()
    fireEvent.change(editor, { target: { value: '# unsaved work' } })
    const resume = vi.fn()
    act(() => { expect(ask(resume)).toBe(false) })
    const dialog = await screen.findByRole('dialog')
    expect(resume).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: /discard changes/i }))
    await waitFor(() => expect(resume).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByLabelText('editor')).toBeNull())
  })

  it('does not resume the navigation when the discard is cancelled', async () => {
    const editor = await enterEditMode()
    fireEvent.change(editor, { target: { value: '# unsaved work' } })
    const resume = vi.fn()
    act(() => { ask(resume) })
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /cancel/i }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(resume).not.toHaveBeenCalled()
  })

  it('renders and dismisses the discard dialog while the page reports a load error', async () => {
    const { queryClient } = renderPage()
    fireEvent.click(await screen.findByRole('button', { description: /edit content/i }))
    fireEvent.change(await screen.findByLabelText('editor'), { target: { value: '# unsaved work' } })
    vi.mocked(api).artifact = vi.fn().mockRejectedValue(new Error('artifact unavailable'))
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['artifact', 'cr-queue'] }) })
    expect(await screen.findByText('artifact unavailable')).toBeInTheDocument()
    act(() => { expect(ask()).toBe(false) })
    const dialog = await screen.findByRole('dialog', { name: /discard unsaved changes/i })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByText('artifact unavailable')).toBeInTheDocument()
  })

  it('keeps the edit when the discard dialog is cancelled', async () => {
    const editor = await enterEditMode()
    fireEvent.change(editor, { target: { value: '# unsaved work' } })
    act(() => { ask() })
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /cancel/i }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect((screen.getByLabelText('editor') as HTMLTextAreaElement).value).toBe('# unsaved work')
    expect(ask()).toBe(false)
  })

  it('lets the shell leave without asking while the buffer is clean', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm')
    await enterEditMode()
    expect(ask()).toBe(true)
    expect(confirmSpy).not.toHaveBeenCalled()
  })

  it('a save still in flight at the discard shows no failure notice afterwards', async () => {
    let failSave: (err: Error) => void = () => {}
    vi.mocked(api).updateArtifact = vi.fn().mockImplementation(
      () => new Promise((_resolve, reject) => { failSave = reject }),
    )
    const editor = await enterEditMode()
    fireEvent.change(editor, { target: { value: '# unsaved work' } })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    await waitFor(() => expect(api.updateArtifact).toHaveBeenCalledTimes(1))
    act(() => { ask() })
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /discard changes/i }))
    await waitFor(() => expect(screen.queryByLabelText('editor')).toBeNull())
    await act(async () => { failSave(new Error('disk is full')) })
    // The write fails after the buffer is gone: nothing is left to save, so
    // the view page must not report a save failure.
    await new Promise(r => setTimeout(r, 0))
    expect(screen.queryByText('disk is full')).toBeNull()
  })
})

describe('ArtifactDetailPage Escape inside the More menu', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    __resetArtifactEditing()
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(mkArtifact())
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'cr-queue', versions: [1] })
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'cr-queue', events: [] })
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('closes the menu and keeps a clean editor open', async () => {
    await enterEditMode()
    openMore()
    await screen.findByRole('menu')
    await closeMore()
    expect(screen.getByLabelText('editor')).toBeInTheDocument()
  })

  it('closes the menu without asking to discard a dirty buffer', async () => {
    const editor = await enterEditMode()
    fireEvent.change(editor, { target: { value: '# unsaved work' } })
    openMore()
    await screen.findByRole('menu')
    await closeMore()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect((screen.getByLabelText('editor') as HTMLTextAreaElement).value).toBe('# unsaved work')
  })

  it('still cancels the edit on an Escape outside the menu', async () => {
    await enterEditMode()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByLabelText('editor')).toBeNull())
  })
})

describe('ArtifactDetailPage Escape through the Escape stack (#25202)', () => {
  const unclaimed = vi.fn()
  const onUnclaimed = (e: KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented) unclaimed() }
  beforeEach(() => {
    vi.clearAllMocks()
    __resetArtifactEditing()
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(mkArtifact())
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'cr-queue', versions: [1] })
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'cr-queue', events: [] })
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
    // A listener that acts only on an unclaimed press, as the notification banner does.
    window.addEventListener('keydown', onUnclaimed)
  })
  afterEach(() => {
    window.removeEventListener('keydown', onUnclaimed)
    document.querySelectorAll('[data-test-dialog]').forEach(el => el.remove())
    vi.restoreAllMocks()
  })

  it('a layer opened over the editor closes first, the next Escape cancels the edit, and neither press goes further', async () => {
    await enterEditMode()
    const closeFlyout = vi.fn()
    const flyout = renderHook(({ open }) => useEscapeLayer(open, closeFlyout, ESCAPE_PRIORITY.flyout), { initialProps: { open: true } })
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(closeFlyout).toHaveBeenCalledTimes(1)
    expect(screen.getByLabelText('editor')).toBeInTheDocument()
    flyout.rerender({ open: false })
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByLabelText('editor')).toBeNull())
    expect(closeFlyout).toHaveBeenCalledTimes(1)
    expect(unclaimed).not.toHaveBeenCalled()
    flyout.unmount()
  })

  it('a press the companion composer takes (cancelling an optimize) keeps the edit', async () => {
    await enterEditMode()
    // The composer's own layer during an optimize: it takes a press aimed at it
    // or at the body, and must be asked before the editor's.
    const cancelOptimize = vi.fn(() => 'take' as const)
    const composer = renderHook(() => useEscapeLayer(true, cancelOptimize, ESCAPE_PRIORITY.composer))
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await new Promise(r => setTimeout(r, 0))
    expect(cancelOptimize).toHaveBeenCalledTimes(1)
    expect(screen.getByLabelText('editor')).toBeInTheDocument()
    composer.unmount()
  })

  it('a press the composer passes on still cancels the edit', async () => {
    await enterEditMode()
    const notMine = vi.fn(() => 'pass' as const)
    const composer = renderHook(() => useEscapeLayer(true, notMine, ESCAPE_PRIORITY.composer))
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByLabelText('editor')).toBeNull())
    expect(notMine).toHaveBeenCalledTimes(1)
    composer.unmount()
  })

  it('an Escape the editor itself claims still cancels the edit', async () => {
    const editor = await enterEditMode()
    // The code editor claims every Escape typed in it (it collapses the selection).
    editor.addEventListener('keydown', e => e.preventDefault())
    fireEvent.keyDown(editor, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByLabelText('editor')).toBeNull())
  })

  it('an Escape stopped on its way keeps the edit', async () => {
    const editor = await enterEditMode()
    editor.addEventListener('keydown', e => e.stopPropagation())
    fireEvent.keyDown(editor, { key: 'Escape' })
    await new Promise(r => setTimeout(r, 0))
    expect(screen.getByLabelText('editor')).toBeInTheDocument()
  })

  it('an Escape from inside a dialog in front of the page is that dialog\'s', async () => {
    await enterEditMode()
    const dialog = document.createElement('div')
    dialog.setAttribute('role', 'dialog')
    dialog.dataset.testDialog = ''
    const button = document.createElement('button')
    dialog.appendChild(button)
    document.body.appendChild(dialog)
    fireEvent.keyDown(button, { key: 'Escape' })
    await new Promise(r => setTimeout(r, 0))
    expect(screen.getByLabelText('editor')).toBeInTheDocument()
    expect(unclaimed).toHaveBeenCalledTimes(1)
  })
})
