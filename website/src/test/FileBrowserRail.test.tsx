/**
 * The chat side panel's file-browser rail.
 *
 * Pins the parts of the rail that no other suite owns: the All/Changed segment
 * (whose mode is MODULE-level session state, so it must survive a remount), the
 * always-open search field feeding the tree's search session, the Name/Content
 * toggle and the content-search results list, the refresh escape hatch, and the
 * grip's clamp + persistence. The Pierre tree is replaced by a probe that echoes
 * the props it was handed, so "what the rail tells the tree" is assertable
 * without loading the trees runtime, and `/api/file-grep` is stubbed so the
 * results list is asserted against a known payload rather than a live walk.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  render, screen, waitFor, fireEvent, within, cleanup, renderHook, act,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider, focusManager } from '@tanstack/react-query'
import { refocusWindow } from './focusBarrier'
import type { ReactNode } from 'react'
import { consumeChatHandoff, recordError } from '../utils/errorReport'

const H = vi.hoisted(() => ({
  OPENED: '/repo/src/a.ts',
  api: {
    projectTree: vi.fn(),
    projectGitStatus: vi.fn(),
    fileSearch: vi.fn(),
    uploadToDirectory: vi.fn(),
  },
  fileGrep: vi.fn(),
}))

vi.mock('../api/client', () => ({ api: H.api }))

vi.mock('../api/fileGrep', () => ({ fileGrep: H.fileGrep }))

vi.mock('../pierre/tree', () => ({
  TreeSkeleton: () => null,
  PierreWorkspaceTree: (p: {
    mode?: string
    projectDir: string
    searchQuery?: string | null
    selectedPath?: string | null
    onFileOpen?: (abs: string) => void
    onOpenFolder?: (folder: string) => void
    reveal?: { path: string; nonce: number } | null
    active?: boolean
    onUploadRequest?: (absDir: string) => void
    onNewFileRequest?: (absDir: string) => void
  }) => (
    <>
      {/* Stands in for the limit row under a cut folder: present only when
          the rail hands the tree an opener, as the real row's action is. */}
      {p.onOpenFolder && (
        <button data-testid="tree-open-folder" onClick={() => p.onOpenFolder?.('big/cut')}>
          open folder
        </button>
      )}
      <button
        data-testid="tree"
        data-mode={p.mode}
        data-dir={p.projectDir}
        data-query={p.searchQuery ?? ''}
        data-selected={p.selectedPath ?? ''}
        data-reveal={p.reveal?.path ?? ''}
        data-active={String(p.active)}
        onClick={() => p.onFileOpen?.(H.OPENED)}
      >
        tree
      </button>
      {/* Stands in for a directory row's "Upload files…" context-menu action:
          PierreWorkspaceTreeImpl.test.tsx pins that click wired to this same
          callback, so this probe only needs to pin that FileBrowserRail
          forwards it and reacts correctly when it fires. */}
      <button
        data-testid="upload-request"
        onClick={() => p.onUploadRequest?.(`${p.projectDir}/target-dir`)}
      >
        upload-request
      </button>
      {/* Stands in for a row's "New file…" action, pinned to this callback in
          PierreWorkspaceTreeImpl.contextMenu.test.tsx. */}
      <button
        data-testid="new-file-request"
        onClick={() => p.onNewFileRequest?.(`${p.projectDir}/drafts`)}
      >
        new-file-request
      </button>
    </>
  ),
}))

import FileBrowserRail, { useTreeState, CONTENT_DEBOUNCE_MS, NAME_SEARCH_DEBOUNCE_MS } from '../pages/chat/FileBrowserRail'
import { ApiError } from '../api/apiError'

const RAIL_W_KEY = 'mc-files-rail-w'
const DIR = '/repo'

function newClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } })
}

function mount(props: { onFileOpen?: (p: string, d: boolean) => void; selectedPath?: string | null; projectDir?: string; active?: boolean; onOpenFolder?: (abs: string) => void } = {}) {
  const qc = newClient()
  const onFileOpen = props.onFileOpen ?? vi.fn()
  const ui = (active: boolean | undefined) => (
    <QueryClientProvider client={qc}>
      <FileBrowserRail projectDir={props.projectDir ?? DIR} onFileOpen={onFileOpen} selectedPath={props.selectedPath} active={active} onOpenFolder={props.onOpenFolder} />
    </QueryClientProvider>
  )
  const utils = render(ui(props.active))
  return { qc, onFileOpen, ...utils, setActive: (active: boolean) => utils.rerender(ui(active)) }
}

const rail = () => screen.getByRole('separator').nextElementSibling as HTMLElement
const tree = () => screen.getByTestId('tree')

afterEach(() => {
  vi.useRealTimers()
  focusManager.setFocused(undefined)
})

beforeEach(() => {
  localStorage.clear()
  H.api.projectTree.mockReset().mockResolvedValue({ root: DIR, paths: [], repo: true })
  H.api.projectGitStatus.mockReset().mockResolvedValue({ repo: true, files: [] })
  H.api.fileSearch.mockReset().mockResolvedValue({ results: [], root: DIR })
  H.fileGrep.mockReset().mockResolvedValue({
    results: [], truncated: false, engine: 'rg', skipped_docs: 0, root: DIR,
  })
  // Three pieces of the rail's state are MODULE-level so that in-place tab
  // navigation (which remounts the rail) keeps them — which also means a prior
  // test's toggle or typed filter survives into this one. Drive all three back
  // to their defaults on one mount, search MODE first: the field's label is
  // mode-dependent, so the filter cannot be found until Name is showing again.
  mount()
  fireEvent.click(screen.getByLabelText('Search file names'))
  fireEvent.click(screen.getByLabelText('All files'))
  fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: '' } })
  cleanup()
  H.api.projectTree.mockClear()
  H.api.projectGitStatus.mockClear()
  H.fileGrep.mockClear()
})

describe('FileBrowserRail mode segment', () => {
  it('starts in All files mode and runs the tree in all mode', () => {
    mount()
    expect(screen.getByLabelText('All files')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('Changed')).toHaveAttribute('aria-pressed', 'false')
    expect(tree()).toHaveAttribute('data-mode', 'all')
    expect(tree()).toHaveAttribute('data-dir', DIR)
  })

  it('switches the tree to changed mode', () => {
    mount()
    fireEvent.click(screen.getByLabelText('Changed'))
    expect(screen.getByLabelText('Changed')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('All files')).toHaveAttribute('aria-pressed', 'false')
    expect(tree()).toHaveAttribute('data-mode', 'changed')
  })

  it('keeps Changed mode across a remount', () => {
    mount()
    fireEvent.click(screen.getByLabelText('Changed'))
    cleanup()
    mount()
    expect(screen.getByLabelText('Changed')).toHaveAttribute('aria-pressed', 'true')
    expect(tree()).toHaveAttribute('data-mode', 'changed')
  })

  it('badges the Changed segment with the working-tree file count', async () => {
    H.api.projectGitStatus.mockResolvedValue({
      repo: true,
      files: [
        { path: 'a.ts', status: 'M', staged: false },
        { path: 'b.ts', status: 'M', staged: false },
        { path: 'c.ts', status: '?', staged: false },
      ],
    })
    mount()
    expect(await within(screen.getByLabelText('Changed')).findByText('3')).toBeInTheDocument()
  })

  it('reads nothing while kept mounted but inactive, not even on a window focus', async () => {
    const { qc } = mount({ active: false })
    expect(await screen.findByLabelText('Changed')).toBeInTheDocument()
    await refocusWindow(qc)
    expect(H.api.projectTree).not.toHaveBeenCalled()
    expect(H.api.projectGitStatus).not.toHaveBeenCalled()
  })

  it('reads the tree and the status once it becomes active', async () => {
    const { setActive } = mount({ active: false })
    setActive(true)
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalledWith(DIR))
    await waitFor(() => expect(H.api.projectGitStatus).toHaveBeenCalledWith(DIR))
  })

  it('hands its own visibility to the tree, so the tree pauses its polls with it', async () => {
    mount({ active: false })
    expect((await screen.findByTestId('tree')).dataset.active).toBe('false')
    cleanup()
    mount()
    expect((await screen.findByTestId('tree')).dataset.active).toBe('true')
  })

  it('omits the badge when the working tree is clean', async () => {
    mount()
    await waitFor(() => expect(H.api.projectGitStatus).toHaveBeenCalledWith(DIR))
    expect(within(screen.getByLabelText('Changed')).queryByText('0')).toBeNull()
  })

  // The listing is capped server-side at 500 and the response says so. Read as a
  // total it is a wrong number, not a rounded one: a repo with 900 changed files
  // reported "500". These two pin the floor marker in both directions, so the
  // badge cannot go back to stating the cap as the count.
  it('reads the badge as a floor when the status listing was capped', async () => {
    H.api.projectGitStatus.mockResolvedValue({
      repo: true,
      truncated: true,
      files: Array.from({ length: 500 }, (_, i) => ({ path: `f${i}.ts`, status: 'M', staged: false })),
    })
    mount()
    const badge = await screen.findByTestId('file-browser-rail-changed-count')
    expect(badge).toHaveTextContent('500+')
    // The qualifier has to reach a non-hovering reader too, or `500+` is the
    // only explanation of itself.
    expect(screen.getByLabelText('Changed').getAttribute('title')).toContain('500+ uncommitted')
  })

  it('leaves the badge a bare total when the listing was complete', async () => {
    H.api.projectGitStatus.mockResolvedValue({
      repo: true,
      truncated: false,
      files: [
        { path: 'a.ts', status: 'M', staged: false },
        { path: 'b.ts', status: 'M', staged: false },
      ],
    })
    mount()
    const badge = await screen.findByTestId('file-browser-rail-changed-count')
    expect(badge).toHaveTextContent('2')
    expect(badge.textContent).not.toContain('+')
    expect(screen.getByLabelText('Changed').getAttribute('title')).toContain('2 uncommitted')
  })
})

describe('FileBrowserRail search field', () => {
  it('feeds the typed query to the tree and clears it from the X button', () => {
    mount()
    expect(screen.queryByLabelText('Close search')).toBeNull()
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'rail' } })
    expect(tree()).toHaveAttribute('data-query', 'rail')
    fireEvent.click(screen.getByLabelText('Close search'))
    expect(tree()).toHaveAttribute('data-query', '')
    expect(screen.queryByLabelText('Close search')).toBeNull()
  })

  it('clears the query on Escape', () => {
    mount()
    const input = screen.getByLabelText('Filter files…')
    fireEvent.change(input, { target: { value: 'rail' } })
    fireEvent.keyDown(input, { key: 'Escape' })
    expect(input).toHaveValue('')
    expect(tree()).toHaveAttribute('data-query', '')
  })

  it('leaves the query alone on any other key', () => {
    mount()
    const input = screen.getByLabelText('Filter files…')
    fireEvent.change(input, { target: { value: 'rail' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(input).toHaveValue('rail')
  })

  it('keeps the typed query across a remount of the same project directory', () => {
    // In-place tab navigation (opening a file focuses its tab) remounts the
    // rail; the filter survives through the module-level session map, the
    // same way the All/Changed mode does.
    mount()
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'rail' } })
    cleanup()
    mount()
    expect(screen.getByLabelText('Filter files…')).toHaveValue('rail')
    expect(tree()).toHaveAttribute('data-query', 'rail')
  })

  it('rehydrates the query when the mounted rail switches project directory', () => {
    // An in-place projectDir change (switching chat slots) must not carry the
    // previous project's filter into the new one — the seed read happens only
    // on first mount, so the rail rehydrates from the session map on change.
    const qc = newClient()
    const view = render(
      <QueryClientProvider client={qc}>
        <FileBrowserRail projectDir={DIR} onFileOpen={vi.fn()} />
      </QueryClientProvider>,
    )
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'rail' } })
    view.rerender(
      <QueryClientProvider client={qc}>
        <FileBrowserRail projectDir="/elsewhere-switched" onFileOpen={vi.fn()} />
      </QueryClientProvider>,
    )
    expect(screen.getByLabelText('Filter files…')).toHaveValue('')
    expect(tree()).toHaveAttribute('data-query', '')

    // And switching back restores the first project's filter from the map.
    view.rerender(
      <QueryClientProvider client={qc}>
        <FileBrowserRail projectDir={DIR} onFileOpen={vi.fn()} />
      </QueryClientProvider>,
    )
    expect(screen.getByLabelText('Filter files…')).toHaveValue('rail')
  })

  it('starts a different project directory with an empty query', () => {
    mount()
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'rail' } })
    cleanup()
    mount({ projectDir: '/elsewhere' })
    expect(screen.getByLabelText('Filter files…')).toHaveValue('')
    expect(tree()).toHaveAttribute('data-query', '')
  })
})

describe('FileBrowserRail file opens', () => {
  it('opens a plain file in All mode and keeps the query', () => {
    // Deliberate contract: opening a file keeps the filter, so a second file
    // can be opened from the same filtered result without re-typing it.
    const onFileOpen = vi.fn()
    mount({ onFileOpen })
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'a.ts' } })
    fireEvent.click(tree())
    expect(onFileOpen).toHaveBeenCalledWith(H.OPENED, false)
    expect(tree()).toHaveAttribute('data-query', 'a.ts')
  })

  it('opens in diff mode from Changed mode', () => {
    const onFileOpen = vi.fn()
    mount({ onFileOpen })
    fireEvent.click(screen.getByLabelText('Changed'))
    fireEvent.click(tree())
    expect(onFileOpen).toHaveBeenCalledWith(H.OPENED, true)
  })

  it('echoes the host selection into the tree', () => {
    mount({ selectedPath: '/repo/src/b.ts' })
    expect(tree()).toHaveAttribute('data-selected', '/repo/src/b.ts')
  })

  it('passes an empty selection when no file is open', () => {
    mount()
    expect(tree()).toHaveAttribute('data-selected', '')
  })
})

function fileTransfer(name = 'a.txt'): DataTransfer {
  const file = new File(['x'], name, { type: 'text/plain' })
  return {
    types: ['Files'],
    items: [{ kind: 'file', type: file.type, getAsFile: () => file }],
    files: [file],
    dropEffect: 'none',
  } as unknown as DataTransfer
}

describe('FileBrowserRail New file…', () => {
  it('creates the named file in that directory and opens it, keeping the dialog open on a name that exists', async () => {
    H.api.uploadToDirectory.mockReset()
      .mockResolvedValueOnce({ ok: false, status: 409, code: 'name_collision', error: 'exists' })
      .mockResolvedValueOnce({ ok: true, path: `${DIR}/drafts/notes.md`, name: 'notes.md' })
    const { onFileOpen } = mount()
    fireEvent.click(screen.getByTestId('new-file-request'))
    const dialog = await screen.findByRole('dialog', { name: 'New file in drafts' })
    const name = within(dialog).getByLabelText('File name')

    fireEvent.change(name, { target: { value: 'note.md' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))
    expect(await within(dialog).findByTestId('new-file-error'))
      .toHaveTextContent('“note.md” already exists in this folder. Choose another name.')
    expect(onFileOpen).not.toHaveBeenCalled()
    // Create stays off for the refused name, so it never reads as "replace".
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeDisabled()

    fireEvent.change(name, { target: { value: 'notes.md' } })
    expect(within(dialog).queryByTestId('new-file-error')).toBeNull()
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeEnabled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(onFileOpen).toHaveBeenCalledWith(`${DIR}/drafts/notes.md`, false, { line: 1 }))
    expect(H.api.uploadToDirectory.mock.calls.map(([dir, file]) => [dir, (file as File).name])).toEqual([
      [`${DIR}/drafts`, 'note.md'],
      [`${DIR}/drafts`, 'notes.md'],
    ])
    // The upload refuses an empty body, so the new file holds one empty line.
    expect(await (H.api.uploadToDirectory.mock.calls[1][1] as File).text()).toBe('\n')
    // The file opens before the dialog's unmount is committed, so wait for it.
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('keeps Create on after a failure the same name may pass on a retry', async () => {
    H.api.uploadToDirectory.mockReset()
      .mockResolvedValueOnce({ ok: false, status: 500, code: 'internal', error: 'boom' })
    mount()
    fireEvent.click(screen.getByTestId('new-file-request'))
    const dialog = await screen.findByRole('dialog', { name: 'New file in drafts' })

    fireEvent.change(within(dialog).getByLabelText('File name'), { target: { value: 'notes.md' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))

    await within(dialog).findByTestId('new-file-error')
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeEnabled()
  })

  it('keeps Create on after a transport failure', async () => {
    H.api.uploadToDirectory.mockReset().mockRejectedValueOnce(new Error('Failed to fetch'))
    mount()
    fireEvent.click(screen.getByTestId('new-file-request'))
    const dialog = await screen.findByRole('dialog', { name: 'New file in drafts' })

    fireEvent.change(within(dialog).getByLabelText('File name'), { target: { value: 'notes.md' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))

    await within(dialog).findByTestId('new-file-error')
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeEnabled()
  })

  it('keeps Create off after an invalid filename refusal until the name changes', async () => {
    H.api.uploadToDirectory.mockReset()
      .mockResolvedValueOnce({ ok: false, status: 400, code: 'invalid_filename', error: 'invalid filename' })
    mount()
    fireEvent.click(screen.getByTestId('new-file-request'))
    const dialog = await screen.findByRole('dialog', { name: 'New file in drafts' })
    const name = within(dialog).getByLabelText('File name')

    fireEvent.change(name, { target: { value: 'a:b.md' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))

    expect(await within(dialog).findByTestId('new-file-error')).toHaveTextContent('invalid filename')
    // The server refuses the same name the same way on every try.
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeDisabled()

    fireEvent.change(name, { target: { value: 'a-b.md' } })
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeEnabled()
  })

  it('refuses a byte-backed filename without uploading it', async () => {
    H.api.uploadToDirectory.mockReset()
      .mockResolvedValue({ ok: true, path: `${DIR}/drafts/icon.svg`, name: 'icon.svg' })
    mount()
    fireEvent.click(screen.getByTestId('new-file-request'))
    const dialog = await screen.findByRole('dialog', { name: 'New file in drafts' })

    fireEvent.change(within(dialog).getByLabelText('File name'), { target: { value: 'icon.svg' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))

    expect(await within(dialog).findByTestId('new-file-error')).toHaveTextContent(
      'Can\'t create “icon.svg”: use a name ending in a supported text extension, such as .md, .txt or .py.',
    )
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeDisabled()
    expect(H.api.uploadToDirectory).not.toHaveBeenCalled()
  })

  it('names a refused type in words rather than echoing the upload error', async () => {
    H.api.uploadToDirectory.mockReset()
      .mockResolvedValueOnce({ ok: false, status: 400, code: 'unsupported_file_type', error: 'Unsupported file type: ' })
    mount()
    fireEvent.click(screen.getByTestId('new-file-request'))
    const dialog = await screen.findByRole('dialog', { name: 'New file in drafts' })

    fireEvent.change(within(dialog).getByLabelText('File name'), { target: { value: 'Makefile' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))

    expect(await within(dialog).findByTestId('new-file-error')).toHaveTextContent(
      'Can\'t create “Makefile”: use a name ending in a supported text extension, such as .md, .txt or .py.',
    )
  })
})

describe('FileBrowserRail upload', () => {
  beforeEach(() => {
    H.api.uploadToDirectory.mockReset().mockResolvedValue({ ok: true, path: `${DIR}/a.txt`, name: 'a.txt' })
  })

  const railEl = () => rail()

  it('shows the drop overlay naming the project root for an OS file drag over the rail', () => {
    mount()
    fireEvent.dragEnter(railEl(), { dataTransfer: fileTransfer() })
    expect(screen.getByText('Drop to upload into repo')).toBeInTheDocument()
  })

  it('uploads a pane-wide drop (no specific row) into the tree root', async () => {
    mount()
    fireEvent.drop(railEl(), { dataTransfer: fileTransfer() })

    await waitFor(() => expect(H.api.uploadToDirectory).toHaveBeenCalledWith(DIR, expect.any(File)))
  })

  it('uploads a drop released over a folder row or a file row into the tree root', async () => {
    // The overlay hides the tree, so the row under the pointer must not pick
    // the destination. These rows carry the attributes @pierre/trees renders.
    mount()
    const folderRow = document.createElement('div')
    folderRow.setAttribute('data-item-path', 'src/')
    folderRow.setAttribute('data-item-type', 'folder')
    const fileRow = document.createElement('div')
    fileRow.setAttribute('data-item-path', 'src/a.ts')
    fileRow.setAttribute('data-item-type', 'file')
    fileRow.setAttribute('data-item-parent-path', 'src/')
    tree().append(folderRow, fileRow)

    fireEvent.drop(folderRow, { dataTransfer: fileTransfer('one.txt') })
    fireEvent.drop(fileRow, { dataTransfer: fileTransfer('two.txt') })

    await waitFor(() => expect(H.api.uploadToDirectory).toHaveBeenCalledTimes(2))
    expect(H.api.uploadToDirectory.mock.calls.map(([dir, file]) => [dir, (file as File).name])).toEqual([
      [DIR, 'one.txt'],
      [DIR, 'two.txt'],
    ])
  })

  it('forwards onUploadRequest to the tree and uploads the picker selection into that directory', async () => {
    mount()
    fireEvent.click(screen.getByTestId('upload-request'))
    const input = screen.getByLabelText('Upload files…') as HTMLInputElement
    const file = new File(['y'], 'picked.txt', { type: 'text/plain' })

    fireEvent.change(input, { target: { files: [file] } })

    await waitFor(() => expect(H.api.uploadToDirectory).toHaveBeenCalledWith(`${DIR}/target-dir`, file))
  })

  it('shows an upload failure inline and lets it be dismissed', async () => {
    H.api.uploadToDirectory.mockResolvedValue({ ok: false, status: 400, code: 'unsupported_file_type', error: 'Unsupported file type: .exe' })
    mount()

    fireEvent.drop(railEl(), { dataTransfer: fileTransfer('a.exe') })

    const notice = await screen.findByTestId('file-browser-rail-upload-error')
    expect(notice).toHaveTextContent('Unsupported file type: .exe')

    fireEvent.click(within(notice).getByLabelText('Dismiss'))
    expect(screen.queryByTestId('file-browser-rail-upload-error')).toBeNull()
  })

  it('shows a polite uploading status while a drop uploads, then a dismissible success line', async () => {
    let resolveUpload: (value: unknown) => void = () => {}
    H.api.uploadToDirectory.mockReturnValueOnce(new Promise((resolve) => { resolveUpload = resolve }))
    mount()

    fireEvent.drop(railEl(), { dataTransfer: fileTransfer('report.md') })

    const status = await screen.findByTestId('file-browser-rail-upload-progress')
    expect(status).toHaveAttribute('role', 'status')
    expect(status).toHaveTextContent('Uploading report.md…')

    resolveUpload({ ok: true, path: `${DIR}/report.md`, name: 'report.md' })
    const done = await screen.findByTestId('file-browser-rail-upload-success')
    expect(done).toHaveAttribute('role', 'status')
    expect(done).toHaveTextContent('Uploaded report.md to repo.')
    expect(screen.queryByTestId('file-browser-rail-upload-progress')).toBeNull()

    fireEvent.click(within(done).getByLabelText('Dismiss'))
    expect(screen.queryByTestId('file-browser-rail-upload-success')).toBeNull()
  })

  it('does not send a second drop of a file that is still uploading', async () => {
    let resolveUpload: (value: unknown) => void = () => {}
    H.api.uploadToDirectory.mockReturnValueOnce(new Promise((resolve) => { resolveUpload = resolve }))
    mount()

    fireEvent.drop(railEl(), { dataTransfer: fileTransfer('report.md') })
    await screen.findByTestId('file-browser-rail-upload-progress')
    fireEvent.drop(railEl(), { dataTransfer: fileTransfer('report.md') })

    expect(H.api.uploadToDirectory).toHaveBeenCalledTimes(1)
    resolveUpload({ ok: true, path: `${DIR}/report.md`, name: 'report.md' })
    await screen.findByTestId('file-browser-rail-upload-success')
    expect(H.api.uploadToDirectory).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('file-browser-rail-upload-error')).toBeNull()
  })
})

describe('FileBrowserRail hidden files toggle', () => {
  it('starts off, persists a flip and refetches both Files listings', async () => {
    const { qc } = mount()
    const toggle = screen.getByLabelText('Show hidden files')
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalledTimes(1))
    const spy = vi.spyOn(qc, 'invalidateQueries')

    expect(toggle).toHaveAttribute('title', 'Show hidden files, including dot-files that .gitignore hides')

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    expect(toggle).toHaveAttribute('title', 'Hide hidden files')
    expect(localStorage.getItem('mc-files-show-hidden')).toBe('1')
    expect(spy.mock.calls.map(c => (c[0] as { queryKey: unknown[] }).queryKey)).toEqual([
      ['project-tree'],
      ['browse-files'],
    ])
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalledTimes(2))

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(localStorage.getItem('mc-files-show-hidden')).toBe('0')
  })

  it('remembers the choice across a remount and does not refetch on mount', async () => {
    localStorage.setItem('mc-files-show-hidden', '1')
    const { qc } = mount()
    const spy = vi.spyOn(qc, 'invalidateQueries')
    expect(screen.getByLabelText('Show hidden files')).toHaveAttribute('aria-pressed', 'true')
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalledTimes(1))
    expect(spy).not.toHaveBeenCalled()
  })
})

describe('FileBrowserRail refresh', () => {
  it('hands the agent the journaled server report, not the translated sentence', async () => {
    // The notice shows a composed line ("Couldn't load the file tree — Refresh to retry"), which is
    // NOT the journal key. The API layer journals the failure under the error's own message with
    // the endpoint, status and backend code; the hand-off has to carry those, or the agent starts
    // from a sentence that names nothing. Pinned on the PAYLOAD rather than on which lookup ran:
    // the notice now reads the error's own pinned report first and the journal second, and either
    // route has to land here.
    recordError({
      source: 'api',
      message: 'boom',
      status: 500,
      code: 'tree_walk_failed',
      endpoint: '/api/project/tree',
    })
    H.api.projectTree.mockRejectedValue(new ApiError(500, 'boom'))
    const { qc } = mount()
    await waitFor(() =>
      expect(qc.getQueryState(['project-tree', DIR])?.status).toBe('error'))
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent("Couldn't load the file tree — Refresh to retry")

    fireEvent.click(within(notice).getByRole('button', { name: /ask the agent/i }))
    const prompt = consumeChatHandoff()
    expect(prompt).toContain('/api/project/tree')
    expect(prompt).toContain('500')
    expect(prompt).toContain('tree_walk_failed')
    expect(prompt).not.toContain("Couldn't load the file tree")
  })

  it('leaves the tree notice to the header Refresh, with no adjacent button', async () => {
    // The rail Retry only ever called the header Refresh above it, which stays mounted and
    // enabled beside the notice, so it was one action spelled twice.
    const timeout = Object.assign(new Error('deadline exceeded'), { name: 'TimeoutError' })
    H.api.projectTree.mockRejectedValue(timeout)
    const { qc } = mount()
    await waitFor(() =>
      expect(qc.getQueryState(['project-tree', DIR])?.status).toBe('error'))
    expect(await screen.findByText('Loading the file tree timed out. A git repository or a smaller folder loads faster — Refresh to retry')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Retry/ })).not.toBeInTheDocument()

    const refresh = screen.getByLabelText('Refresh')
    expect(refresh).toBeEnabled()
    const spy = vi.spyOn(qc, 'refetchQueries')
    fireEvent.click(refresh)
    expect(spy.mock.calls.map(c => (c[0] as { queryKey: unknown[] }).queryKey)).toEqual([
      ['project-tree', DIR],
      ['git-status', DIR],
      // Content results are cached, so the escape hatch has to reach them too:
      // a refresh that left a stale hit list beside a fresh tree would present
      // two different answers to one query.
      ['file-grep', DIR],
    ])
    await waitFor(() => expect(refresh).not.toHaveAttribute('aria-disabled'))
  })

  it('refetches both polling queries and locks the button until they land', async () => {
    const { qc } = mount()
    const releases: Array<() => void> = []
    const spy = vi
      .spyOn(qc, 'refetchQueries')
      .mockImplementation((() =>
        new Promise<void>(res => { releases.push(res) })) as typeof qc.refetchQueries)

    const btn = screen.getByLabelText('Refresh')
    fireEvent.click(btn)

    expect(spy.mock.calls.map(c => (c[0] as { queryKey: unknown[] }).queryKey)).toEqual([
      ['project-tree', DIR],
      ['git-status', DIR],
      // Content results are cached, so the escape hatch has to reach them too:
      // a refresh that left a stale hit list beside a fresh tree would present
      // two different answers to one query.
      ['file-grep', DIR],
    ])
    await waitFor(() => expect(btn).toHaveAttribute('aria-disabled', 'true'))
    expect(btn.querySelector('svg')?.getAttribute('class')).toContain('animate-spin')

    releases.forEach(r => r())
    await waitFor(() => expect(btn).not.toHaveAttribute('aria-disabled'))
    expect(btn.querySelector('svg')?.getAttribute('class')).not.toContain('animate-spin')
  })

  it('keeps Refresh in the tab order while its refresh is in flight', async () => {
    // The tree notice names this button as the remedy for a failing read, so a keyboard user
    // presses it exactly when the wait is longest. `disabled` leaves the tab order mid-press
    // and drops focus to <body> for the whole bounded wait; inertness is `aria-disabled` plus
    // the in-handler guard, the way FolderPanel's header Refresh and WorkspacePicker's Retry
    // already spell it.
    const { qc } = mount()
    const releases: Array<() => void> = []
    vi.spyOn(qc, 'refetchQueries').mockImplementation((() =>
      new Promise<void>(res => { releases.push(res) })) as typeof qc.refetchQueries)

    const btn = screen.getByLabelText('Refresh')
    btn.focus()
    expect(btn).toHaveFocus()
    fireEvent.click(btn)

    await waitFor(() => expect(btn).toHaveAttribute('aria-disabled', 'true'))
    expect(btn).not.toBeDisabled()
    expect(btn).toHaveFocus()
    // Still a tab stop: tabbing away and back mid-flight lands on it again, which a
    // `disabled` control refuses.
    btn.blur()
    expect(btn).not.toHaveFocus()
    btn.focus()
    expect(btn).toHaveFocus()

    releases.forEach(r => r())
    await waitFor(() => expect(btn).not.toHaveAttribute('aria-disabled'))
    expect(btn).not.toBeDisabled()
    expect(btn).toHaveFocus()
  })

  it('names Refresh for the refresh in flight while it is inert, then restores it', async () => {
    // An `aria-disabled` "Refresh" reads as unavailable with no reason; while the
    // refetch runs its name and tooltip say it is busy instead.
    const { qc } = mount()
    const releases: Array<() => void> = []
    vi.spyOn(qc, 'refetchQueries').mockImplementation((() =>
      new Promise<void>(res => { releases.push(res) })) as typeof qc.refetchQueries)

    const btn = screen.getByRole('button', { name: 'Refresh' })
    fireEvent.click(btn)

    await waitFor(() => expect(btn).toHaveAttribute('aria-disabled', 'true'))
    expect(btn).toHaveAccessibleName('Refreshing…')
    expect(btn).toHaveAttribute('title', 'Refreshing…')
    expect(screen.queryByRole('button', { name: 'Refresh' })).toBeNull()

    releases.forEach(r => r())
    await waitFor(() => expect(btn).not.toHaveAttribute('aria-disabled'))
    expect(btn).toHaveAccessibleName('Refresh')
    expect(btn).toHaveAttribute('title', 'Refresh')
  })

  it('ignores a second press while a refresh is in flight, and takes the next one after it lands', async () => {
    // Without `disabled` the press reaches the handler, so the handler has to refuse it: a
    // restart would cancel the round trip under way and let the first press's `finally`
    // clear the flag under the second's work. The guard is on the press's own bracket, so
    // it lifts with the settle -- a press after that starts a fresh round.
    const { qc } = mount()
    const releases: Array<() => void> = []
    const spy = vi
      .spyOn(qc, 'refetchQueries')
      .mockImplementation((() =>
        new Promise<void>(res => { releases.push(res) })) as typeof qc.refetchQueries)

    const btn = screen.getByLabelText('Refresh')
    fireEvent.click(btn)
    await waitFor(() => expect(btn).toHaveAttribute('aria-disabled', 'true'))
    expect(spy).toHaveBeenCalledTimes(3)

    // The 20ms window runs on a fake clock installed after the last real-timer wait.
    vi.useFakeTimers()
    fireEvent.click(btn)
    fireEvent.click(btn)
    await act(async () => { await vi.advanceTimersByTimeAsync(20) })
    vi.useRealTimers()
    expect(spy).toHaveBeenCalledTimes(3)

    releases.splice(0).forEach(r => r())
    await waitFor(() => expect(btn).not.toHaveAttribute('aria-disabled'))

    fireEvent.click(btn)
    expect(spy).toHaveBeenCalledTimes(6)
    releases.splice(0).forEach(r => r())
    await waitFor(() => expect(btn).not.toHaveAttribute('aria-disabled'))
  })
})

describe('FileBrowserRail resize grip', () => {
  it('grows leftward, clamps to both bounds, and persists the release width', () => {
    mount()
    const grip = screen.getByRole('separator')
    expect(grip).toHaveAttribute('aria-orientation', 'vertical')
    // First run has nothing stored, so the rail opens at its own minimum —
    // never below it, which would snap wider on the first drag.
    expect(rail().style.width).toBe('300px')

    fireEvent.pointerDown(grip, { clientX: 500, clientY: 0, pointerId: 1 })
    expect(document.body.style.cursor).toBe('col-resize')
    expect(document.body.style.userSelect).toBe('none')

    // The grip sits on the rail's LEFT edge, so a leftward drag grows it.
    fireEvent.pointerMove(grip, { clientX: 400, clientY: 0, pointerId: 1 })
    expect(rail().style.width).toBe('400px')

    fireEvent.pointerMove(grip, { clientX: 900, clientY: 0, pointerId: 1 })
    expect(rail().style.width).toBe('300px')

    fireEvent.pointerMove(grip, { clientX: 100, clientY: 0, pointerId: 1 })
    expect(rail().style.width).toBe('520px')

    fireEvent.pointerUp(grip, { clientX: 100, clientY: 0, pointerId: 1 })
    expect(document.body.style.cursor).toBe('')
    expect(document.body.style.userSelect).toBe('')
    expect(localStorage.getItem(RAIL_W_KEY)).toBe('520')
  })

  it('restores the body styles when unmounted mid-drag', () => {
    const { unmount } = mount()
    fireEvent.pointerDown(screen.getByRole('separator'), { clientX: 500, clientY: 0, pointerId: 1 })
    expect(document.body.style.cursor).toBe('col-resize')
    unmount()
    expect(document.body.style.cursor).toBe('')
    expect(document.body.style.userSelect).toBe('')
  })

  it.each([
    ['9999', '520px'],
    ['10', '300px'],
    ['360', '360px'],
    ['not-a-number', '300px'],
  ])('seeds the width from a stored %s as %s', (stored, expected) => {
    localStorage.setItem(RAIL_W_KEY, stored)
    mount()
    expect(rail().style.width).toBe(expected)
  })
})

  it.each([
    ['a deadline', 'TimeoutError', 'Loading the file tree timed out. A git repository or a smaller folder loads faster'],
    ['any other failure', 'Error', "Couldn't load the file tree"],
  ])('names the TREE, and Refresh as its remedy, when the bounded tree read fails with %s', async (_label, name, copy) => {
    // Without this the rejected read painted an empty tree, which a reader takes as
    // "this project has no files" rather than as a gateway that never answered.
    H.api.projectTree.mockReset().mockRejectedValue(
      Object.assign(new Error('boom'), { name }))
    mount()

    // One failed ['project-tree'] read, named the same way on every surface that shows it --
    // INCLUDING the remedy: the rail only mounts while the failure is recoverable, and its
    // header Refresh refetches this key, so the suffix FolderPanel's sibling arm carries is
    // as truthful here. Without it the icon-only Refresh above was the undiscoverable fix.
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(`${copy} — Refresh to retry`)
    expect(alert).not.toHaveTextContent(/Folder listing/)
  })

describe('FileBrowserRail tree notice by mode', () => {
  const TREE_NOTICE = 'Loading the file tree timed out. A git repository or a smaller folder loads faster — Refresh to retry'
  const treeFailed = (qc: QueryClient) =>
    waitFor(() => expect(qc.getQueryState(['project-tree', DIR])?.status).toBe('error'))

  it('stays silent in Changed mode, whose list the status read populates, and returns with All', async () => {
    // Changed mode lists ['git-status'], not ['project-tree'] (PierreWorkspaceTreeImpl:
    // `ready = mode === 'changed' ? status != null : tree != null`), so a failed tree
    // read there painted a persistent failure banner above a fully populated list --
    // the same mismatch the status notice above it is already gated against.
    H.api.projectTree.mockRejectedValue(Object.assign(new Error('boom'), { name: 'TimeoutError' }))
    H.api.projectGitStatus.mockResolvedValue({
      repo: true,
      files: [{ path: 'a.ts', status: 'M', staged: false }, { path: 'b.ts', status: 'M', staged: false }],
    })
    const { qc } = mount()
    fireEvent.click(screen.getByLabelText('Changed'))
    await treeFailed(qc)
    // The Changed list has its payload: the badge counts it.
    expect(await screen.findByTestId('file-browser-rail-changed-count')).toHaveTextContent('2')
    expect(tree()).toHaveAttribute('data-mode', 'changed')
    expect(screen.queryByText(TREE_NOTICE)).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()

    // Back in the tree-backed mode the same failure IS the body's failure, so it shows.
    fireEvent.click(screen.getByLabelText('All files'))
    expect(await screen.findByText(TREE_NOTICE)).toBeInTheDocument()
  })

  it('stays silent in Content mode, whose body is the grep results, not the tree', async () => {
    H.api.projectTree.mockRejectedValue(Object.assign(new Error('boom'), { name: 'TimeoutError' }))
    const { qc } = mount()
    await treeFailed(qc)
    expect(await screen.findByText(TREE_NOTICE)).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Search file contents'))
    await waitFor(() => expect(screen.queryByText(TREE_NOTICE)).toBeNull())
    fireEvent.click(screen.getByLabelText('Search file names'))
    expect(await screen.findByText(TREE_NOTICE)).toBeInTheDocument()
  })

  it('shows the Refresh label while the notice names it, and only then', async () => {
    // The notice says "Refresh to retry"; the control it names was a bare icon, so the
    // reader scanned for a word that was not rendered. Same reveal FolderPanel's header
    // Refresh makes while its notices name it.
    H.api.projectTree.mockRejectedValue(Object.assign(new Error('boom'), { name: 'TimeoutError' }))
    const { qc } = mount()
    await treeFailed(qc)
    await screen.findByText(TREE_NOTICE)
    const refresh = screen.getByLabelText('Refresh')
    expect(within(refresh).getByText('Refresh')).toBeInTheDocument()

    // Where the notice is not shown, nothing names the control, so the label goes too.
    fireEvent.click(screen.getByLabelText('Changed'))
    await waitFor(() => expect(screen.queryByText(TREE_NOTICE)).toBeNull())
    expect(within(screen.getByLabelText('Refresh')).queryByText('Refresh')).toBeNull()
  })

  it('keeps the header Refresh a bare icon while the tree read succeeds', async () => {
    const { qc } = mount()
    await waitFor(() => expect(qc.getQueryState(['project-tree', DIR])?.status).toBe('success'))
    expect(within(screen.getByLabelText('Refresh')).queryByText('Refresh')).toBeNull()
  })

  it('renders no tree body under the notice, and brings it back once the read recovers', async () => {
    // The tree's own loading skeleton kept shimmering under a notice that said the read
    // had failed: two claims about one read. While the notice speaks for the body, the
    // body is empty; the header Refresh refetches the same key, and a success restores it.
    H.api.projectTree.mockRejectedValue(Object.assign(new Error('boom'), { name: 'TimeoutError' }))
    const { qc } = mount()
    await treeFailed(qc)
    expect(await screen.findByText(TREE_NOTICE)).toBeInTheDocument()
    expect(screen.queryByTestId('tree')).toBeNull()

    H.api.projectTree.mockResolvedValue({ root: DIR, paths: ['a.ts'], repo: true })
    fireEvent.click(screen.getByLabelText('Refresh'))
    await waitFor(() => expect(qc.getQueryState(['project-tree', DIR])?.status).toBe('success'))
    expect(screen.queryByText(TREE_NOTICE)).toBeNull()
    expect(tree()).toHaveAttribute('data-mode', 'all')
  })

  it('keeps the loaded tree under the notice when a later refetch fails', async () => {
    // react-query keeps the last listing through a failed refetch (a poll, a window focus,
    // the header Refresh), so `isError && data` is a real state of this rail. Dropping the
    // body there swapped the list the user was browsing for nothing on ONE failed poll,
    // until a Refresh succeeded; the rows stay usable under the notice instead, the way the
    // folder tab's search keeps its last rows on the same failure.
    const { qc } = mount()
    await waitFor(() => expect(qc.getQueryState(['project-tree', DIR])?.status).toBe('success'))
    expect(tree()).toHaveAttribute('data-mode', 'all')
    expect(screen.queryByText(TREE_NOTICE)).toBeNull()

    H.api.projectTree.mockRejectedValue(Object.assign(new Error('deadline exceeded'), { name: 'TimeoutError' }))
    await qc.refetchQueries({ queryKey: ['project-tree', DIR] })
    await treeFailed(qc)
    // The failed refetch left the earlier listing in place -- that is the state under test.
    expect(qc.getQueryData(['project-tree', DIR])).toEqual({ root: DIR, paths: [], repo: true })

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(TREE_NOTICE)
    expect(tree()).toHaveAttribute('data-mode', 'all')
    // The notice sits above the rows it speaks for, not in place of them.
    expect(alert.compareDocumentPosition(tree()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(screen.getByLabelText('Refresh')).getByText('Refresh')).toBeInTheDocument()

    // A Refresh that recovers clears the notice and leaves the tree where it was.
    H.api.projectTree.mockResolvedValue({ root: DIR, paths: ['a.ts'], repo: true })
    fireEvent.click(screen.getByLabelText('Refresh'))
    await waitFor(() => expect(qc.getQueryState(['project-tree', DIR])?.status).toBe('success'))
    expect(screen.queryByText(TREE_NOTICE)).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(tree()).toHaveAttribute('data-mode', 'all')
    expect(within(screen.getByLabelText('Refresh')).queryByText('Refresh')).toBeNull()
  })
})

describe('FileBrowserRail tree notice by cause', () => {
  const wrapper = (qc: QueryClient) => ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  )

  it('reports no-dir without probing when there is no project directory', () => {
    const { result } = renderHook(() => useTreeState(null), { wrapper: wrapper(newClient()) })
    expect(result.current).toBe('no-dir')
    expect(H.api.projectTree).not.toHaveBeenCalled()
  })

  it.each([
    ['a deadline', Object.assign(new Error('slow'), { name: 'TimeoutError' }),
      'Loading the file tree timed out. A git repository or a smaller folder loads faster', true],
    ['a codeless failure', new Error('boom'), "Couldn't load the file tree", true],
    ['a refusal', new ApiError(403, 'no', JSON.stringify({ code: 'access_denied' })),
      'No access to this folder', false],
    ['a missing root', new ApiError(403, 'no', JSON.stringify({ code: 'unknown_project_dir' })),
      'Folder not found', false],
  ])('renders %s in the rail with only its truthful remedy', async (_label, err, copy, retryable) => {
    H.api.projectTree.mockRejectedValue(err)
    const { qc } = mount()
    await waitFor(() =>
      expect(qc.getQueryState(['project-tree', DIR])?.status).toBe('error'))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(copy)
    const refresh = screen.getByLabelText('Refresh')
    if (retryable) {
      expect(alert).toHaveTextContent(`${copy} — Refresh to retry`)
      expect(within(refresh).getByText('Refresh')).toBeInTheDocument()
    } else {
      expect(alert).not.toHaveTextContent('Refresh to retry')
      expect(within(refresh).queryByText('Refresh')).toBeNull()
    }
    // With no earlier data, the notice speaks for the failed body; no loading
    // skeleton or empty tree renders beneath it.
    expect(screen.queryByTestId('tree')).toBeNull()
  })
})

/** A payload with one text hit and one document hit — the two row shapes. */
const GREP_PAYLOAD = {
  results: [
    { file: '/repo/src/a.ts', line: 12, preview: 'const NEEDLE = 1' },
    { file: '/repo/docs/spec.pptx', line: 0, preview: 'the needle roadmap', label: 'slide 7' },
  ],
  truncated: false,
  engine: 'rg' as const,
  skipped_docs: 0,
  root: DIR,
}

/** Switch to Content mode and type *query*, then wait for the debounced fetch. */
async function searchContents(query: string) {
  fireEvent.click(screen.getByLabelText('Search file contents'))
  fireEvent.change(screen.getByLabelText('Search in files…'), { target: { value: query } })
  await waitFor(() => expect(H.fileGrep).toHaveBeenCalled())
}

describe('FileBrowserRail positionless hits', () => {
  it('shows no tag for a hit with no location, rather than a line that does not exist', async () => {
    H.fileGrep.mockResolvedValue({
      ...GREP_PAYLOAD,
      results: [{ file: '/repo/docs/spec.docx', line: 0, preview: 'the needle decision', label: null }],
    })
    mount()
    await searchContents('needle')
    const row = await screen.findByText('docs/spec.docx')
    // A document hit carries line 0, so a `:line` fallback would render `:0`.
    expect(row.parentElement?.textContent).not.toContain(':0')
  })

  it('still explains that a document opens from the start when no hit carries a tag', async () => {
    H.fileGrep.mockResolvedValue({
      ...GREP_PAYLOAD,
      results: [{ file: '/repo/docs/spec.docx', line: 0, preview: 'the needle decision', label: null }],
    })
    mount()
    await searchContents('needle')
    // Gating the note on a TAG existing dropped it for a Word-only result, which is
    // the result that most needs telling where the file opens.
    expect(await screen.findByTestId('file-grep-doc-note')).toBeInTheDocument()
  })
})

describe('FileBrowserRail Windows hit labels (#27823)', () => {
  it('shows a native Windows hit relative to the root, without a leading backslash', async () => {
    H.fileGrep.mockResolvedValue({
      ...GREP_PAYLOAD,
      root: 'C:\\proj',
      results: [{ file: 'C:\\proj\\src\\a.ts', line: 3, preview: 'the needle here', label: null }],
    })
    mount()
    await searchContents('needle')
    expect(await screen.findByText('src\\a.ts')).toBeInTheDocument()
  })
})

describe('HighlightedPreview case folding', () => {
  it('marks the right characters when lowercasing changes length', async () => {
    // `İ`.toLowerCase() is TWO characters (`i` + U+0307), so an index into a
    // whole-string toLowerCase() does not address the original text and the mark
    // slides. Turkish is the common case; the bug is any length-changing fold.
    H.fileGrep.mockResolvedValue({
      ...GREP_PAYLOAD,
      results: [{ file: '/repo/src/tr.ts', line: 3, preview: 'İstanbul needle here', label: null }],
    })
    mount()
    await searchContents('needle')
    const mark = await waitFor(() => {
      const el = document.querySelector('mark')
      expect(el).not.toBeNull()
      return el as HTMLElement
    })
    expect(mark.textContent).toBe('needle')
  })
})

describe('FileBrowserRail tree-mode segment', () => {
  it('hides All/Changed in Content mode, because it scopes a tree that is not there', async () => {
    mount()
    // Present in Name mode, where it has a tree to scope.
    expect(screen.getByRole('group', { name: 'File list mode' })).toBeInTheDocument()

    await searchContents('needle')
    // Gone in Content mode. Left rendered it kept its highlight while the content
    // results ignore it -- the rail would claim a scope it does not apply -- and
    // clicking it did nothing a reader could see.
    expect(screen.queryByRole('group', { name: 'File list mode' })).toBeNull()

    // And it comes back with the tree rather than being dropped for the session.
    fireEvent.click(screen.getByLabelText('Search file names'))
    expect(screen.getByRole('group', { name: 'File list mode' })).toBeInTheDocument()
  })

  it('keeps a Changed selection to return to, rather than silently resetting it', async () => {
    mount()
    fireEvent.click(screen.getByLabelText('Changed'))
    expect(screen.getByLabelText('Changed')).toHaveAttribute('aria-pressed', 'true')
    await searchContents('needle')
    fireEvent.click(screen.getByLabelText('Search file names'))
    // Hiding the control must not decide for the user what its value becomes.
    expect(screen.getByLabelText('Changed')).toHaveAttribute('aria-pressed', 'true')
  })

  it('keeps the previous hits on screen while a refined query is in flight', async () => {
    H.fileGrep.mockResolvedValue({
      ...GREP_PAYLOAD,
      results: [{ file: '/repo/src/first.ts', line: 3, preview: 'needle one', label: null }],
    })
    mount()
    await searchContents('needle')
    await screen.findByText('src/first.ts')

    // A refined query changes the query key. Without placeholderData the list
    // blanked to "Searching..." for the debounce plus up to the whole 2s budget,
    // so typing cleared the answer instead of narrowing it.
    let release: (v: unknown) => void = () => {}
    H.fileGrep.mockImplementation(() => new Promise(r => { release = r }))
    fireEvent.change(screen.getByLabelText('Search in files…'), { target: { value: 'needles' } })
    await waitFor(() => expect(H.fileGrep).toHaveBeenCalledTimes(2))
    expect(screen.getByText('src/first.ts')).toBeInTheDocument()

    release({ ...GREP_PAYLOAD, results: [] })
  })

  it('drops the previous project\'s hits when the project changes', async () => {
    // The other side of placeholderData. The query key carries projectDir, so
    // keeping the previous answer across EVERY key change also keeps it across a
    // project switch -- and each row opens by absolute path, so those rows stay
    // clickable and open a file from the project the user has just left.
    // Narrowing a query is worth smoothing; a different project's answer is not
    // an approximation of this one.
    H.fileGrep.mockResolvedValue({
      ...GREP_PAYLOAD,
      results: [{ file: '/repo/src/first.ts', line: 3, preview: 'needle one', label: null }],
    })
    const { qc, rerender } = mount()
    await searchContents('needle')
    await screen.findByText('src/first.ts')

    // The next project's answer is still in flight, which is exactly the window
    // the placeholder used to fill with the old project's rows.
    let release: (v: unknown) => void = () => {}
    H.fileGrep.mockImplementation(() => new Promise(r => { release = r }))
    rerender(
      <QueryClientProvider client={qc}>
        <FileBrowserRail projectDir="/other-repo" onFileOpen={vi.fn()} selectedPath={null} />
      </QueryClientProvider>,
    )

    await waitFor(() => expect(H.fileGrep).toHaveBeenCalledWith('/other-repo', 'needle'))
    expect(screen.queryByText('src/first.ts')).not.toBeInTheDocument()

    release({ ...GREP_PAYLOAD, results: [] })
  })
})

describe('FileBrowserRail search-mode toggle', () => {
  it('starts on Name, where the query filters the tree and no content search runs', () => {
    mount()
    expect(screen.getByLabelText('Search file names')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('Search file contents')).toHaveAttribute('aria-pressed', 'false')
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'needle' } })
    expect(tree()).toHaveAttribute('data-query', 'needle')
    expect(H.fileGrep).not.toHaveBeenCalled()
  })

  it('replaces the tree with content results in Content mode', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    mount()
    await searchContents('needle')
    // The tree is not merely hidden: the rail has one body, and a stale tree
    // beside a hit list would leave two competing answers to one query.
    await waitFor(() => expect(screen.queryByTestId('tree')).toBeNull())
  })

  it('runs no content search while inactive: neither a settling debounce nor a window focus', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    const { qc, setActive } = mount()
    await searchContents('needle')
    expect(H.fileGrep).toHaveBeenCalledTimes(1)
    // A refinement typed just before the tab is left settles while hidden: the
    // debounce is run past on a fake clock, installed after the render settled.
    vi.useFakeTimers()
    fireEvent.change(screen.getByLabelText('Search in files…'), { target: { value: 'needles' } })
    setActive(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(CONTENT_DEBOUNCE_MS + 1) })
    vi.useRealTimers()
    await refocusWindow(qc)
    expect(H.fileGrep).toHaveBeenCalledTimes(1)
    setActive(true)
    await waitFor(() => expect(H.fileGrep).toHaveBeenLastCalledWith(DIR, 'needles'))
  })

  it('keeps Content mode across a remount', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    mount()
    fireEvent.click(screen.getByLabelText('Search file contents'))
    cleanup()
    mount()
    expect(screen.getByLabelText('Search file contents')).toHaveAttribute('aria-pressed', 'true')
  })

  it('asks for nothing below the two-character floor', async () => {
    mount()
    fireEvent.click(screen.getByLabelText('Search file contents'))
    // The debounce is run past on a fake clock, installed after the render settled.
    vi.useFakeTimers()
    fireEvent.change(screen.getByLabelText('Search in files…'), { target: { value: 'n' } })
    // The hint stands in for the results list, so an empty rail never reads as
    // "searched and found nothing".
    expect(screen.getByText(/at least two characters/i)).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(CONTENT_DEBOUNCE_MS + 1) })
    expect(H.fileGrep).not.toHaveBeenCalled()
  })

  it('debounces to ONE request for a burst of keystrokes', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    mount()
    fireEvent.click(screen.getByLabelText('Search file contents'))
    const field = screen.getByLabelText('Search in files…')
    for (const value of ['ne', 'nee', 'need', 'needl', 'needle']) {
      fireEvent.change(field, { target: { value } })
    }
    await waitFor(() => expect(H.fileGrep).toHaveBeenCalledTimes(1))
    expect(H.fileGrep.mock.calls[0][0]).toBe(DIR)
    expect(H.fileGrep.mock.calls[0][1]).toBe('needle')
  })
})

describe('FileBrowserRail content results', () => {
  it('shortens each path against the searched root and marks the match', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    mount()
    await searchContents('needle')
    expect(await screen.findByText('src/a.ts')).toBeInTheDocument()
    expect(screen.getByText('docs/spec.pptx')).toBeInTheDocument()
    // The file's own casing survives: the run is located case-insensitively but
    // sliced out of the original text.
    expect(rail().querySelector('mark')?.textContent).toBe('NEEDLE')
  })

  it('shows :line for a text hit and the location badge for a document hit', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    mount()
    await searchContents('needle')
    expect(await screen.findByText(':12')).toBeInTheDocument()
    // A .pptx has no line to open at, so the row names the slide instead.
    expect(screen.getByText('slide 7')).toBeInTheDocument()
  })

  it('explains a document hit in the visible note, never in a hover-only tooltip', async () => {
    // A hover-only title would restate the visible note plus the tag beside it, and
    // gating one on the tag existing leaves a .docx hit -- the one row with no
    // location to name -- with neither. One always-visible explanation beats a hover
    // absent from the row that needs it most, so no row carries a title.
    H.fileGrep.mockResolvedValue({
      ...GREP_PAYLOAD,
      results: [
        { file: '/repo/docs/deck.pptx', line: 0, preview: 'the needle plan', label: 'slide 7' },
        { file: '/repo/docs/spec.docx', line: 0, preview: 'the needle decision', label: null },
      ],
    })
    mount()
    await searchContents('needle')
    await screen.findByText('slide 7')
    const titled = Array.from(rail().querySelectorAll('[title]')).map(n => n.getAttribute('title'))
    expect(titled.some(t => (t ?? '').includes('Opening shows the document'))).toBe(false)
    // ... and the visible note is still there to carry the explanation.
    expect(screen.getByTestId('file-grep-doc-note')).toBeInTheDocument()
  })

  it('opens a text hit at its line', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    const onFileOpen = vi.fn()
    mount({ onFileOpen })
    await searchContents('needle')
    fireEvent.click(await screen.findByText('src/a.ts'))
    expect(onFileOpen).toHaveBeenCalledWith('/repo/src/a.ts', false, { line: 12 })
  })

  it('opens a document hit without a line to reveal', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    const onFileOpen = vi.fn()
    mount({ onFileOpen })
    await searchContents('needle')
    fireEvent.click(await screen.findByText('docs/spec.pptx'))
    // Line 0 is not a line: asking the panel to reveal it would scroll to a
    // position the file does not have.
    expect(onFileOpen).toHaveBeenCalledWith('/repo/docs/spec.pptx', false, undefined)
  })

  it('reports the count, and keeps the engine name out of the line', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    mount()
    await searchContents('needle')
    const status = await waitFor(() => {
      const el = screen.getByTestId('file-grep-status')
      expect(el.textContent).toMatch(/2 result/i)
      return el
    })
    // An engine name in the visible line reads as a FILTER -- "python" as "the
    // search was narrowed to Python files", i.e. a deliberately incomplete list.
    // So the name appears nowhere, and the fast path carries no tooltip either:
    // ripgrep is the expectation, and a gloss on the normal case is noise.
    expect(status.textContent).not.toContain('rg')
    expect(status).not.toHaveAttribute('title')
  })

  it('names the unit, because every engine returns one row per file', async () => {
    // "8 results" beside eight single-line rows leaves it open whether a result is
    // a file or one spot inside a file, and under the second reading the list looks
    // like it is hiding the other matches in each file. Every engine returns at
    // most one row per file, so the row says so.
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    mount()
    await searchContents('needle')
    const status = await screen.findByTestId('file-grep-status')
    await waitFor(() => expect(status.textContent).toMatch(/one row per file/i))
  })

  it('does not describe a list it has not got', async () => {
    // Nothing found is not "one row per file"; the empty state speaks for itself.
    H.fileGrep.mockResolvedValue({ ...GREP_PAYLOAD, results: [] })
    mount()
    await searchContents('needle')
    await screen.findByText('No results')
    expect(screen.getByTestId('file-grep-status').textContent).not.toMatch(/one row per file/i)
  })

  it('says the list is partial rather than presenting it as complete', async () => {
    H.fileGrep.mockResolvedValue({ ...GREP_PAYLOAD, truncated: true, engine: 'python' })
    mount()
    await searchContents('needle')
    const status = await waitFor(() => {
      const el = screen.getByTestId('file-grep-status')
      // The sentence below the row is the ONE warning for a partial list; a
      // second word for the same state here read as a second problem.
      expect(el.textContent).toMatch(/one row per file/i)
      // The count and the per-file unit, and nothing else.
      expect(el.textContent?.split(' · ')).toHaveLength(2)
      return el
    })
    // The remedy is visible and keyboard-readable. The slow path DOES explain
    // itself, but by consequence rather than by name: "python" told the user
    // nothing they could act on, where "no ripgrep, slower scan" does.
    expect(await screen.findByText(/Some matches may be missing from this list/i)).toBeVisible()
    expect(screen.getAllByText(/Some matches may be missing from this list/i)).toHaveLength(1)
    expect(status).toHaveAttribute('title', expect.stringMatching(/slower/i))
    expect(status.getAttribute('title')).not.toContain('python')
  })

  it('names BOTH modes in words, whichever is active', async () => {
    mount()
    // An icon pair was misread; an icon pair with only the active word was
    // still misread. Two plain words on their own row: nothing left to guess,
    // and the search field keeps its full width for the query.
    expect(screen.getByLabelText('Search file names')).toHaveTextContent('Name')
    expect(screen.getByLabelText('Search file contents')).toHaveTextContent('Content')
    fireEvent.click(screen.getByLabelText('Search file contents'))
    expect(screen.getByLabelText('Search file names')).toHaveTextContent('Name')
    expect(screen.getByLabelText('Search file contents')).toHaveTextContent('Content')
    // The toggle sits OUTSIDE the search field, on its own row.
    const field = screen.getByLabelText('Search in files…').parentElement as HTMLElement
    expect(within(field).queryByLabelText('Search file names')).toBeNull()
  })

  it('says visibly, once, that document hits open from the start', async () => {
    H.fileGrep.mockResolvedValue(GREP_PAYLOAD)
    mount()
    await searchContents('needle')
    // A `slide 7` badge reads as a jump target the click cannot honour. The
    // correction is visible text above the list -- not a hover tooltip, which
    // has no affordance and no keyboard path.
    await screen.findByText('slide 7')
    expect(screen.getByTestId('file-grep-doc-note')).toHaveTextContent(/opens at the start/)
  })

  it('opens a document hit from the start, not at a line', async () => {
    H.fileGrep.mockResolvedValue({
      ...GREP_PAYLOAD,
      results: [{ file: '/repo/docs/spec.pptx', line: 0, preview: 'needle on slide three', label: 'slide 3' }],
    })
    const onFileOpen = vi.fn()
    mount({ onFileOpen })
    await searchContents('needle')
    fireEvent.click(await screen.findByText('docs/spec.pptx'))
    // Jumping a hit to its slide is out of scope, so `slide 3` is a label and
    // nothing more: the reveal slot stays a LINE, one meaning per channel. A
    // document hit's line is 0, so no target is passed and the file opens.
    expect(onFileOpen).toHaveBeenCalledWith('/repo/docs/spec.pptx', false, undefined)
    // The badge still needs the note, because it still reads as a jump target.
    expect(screen.getByTestId('file-grep-doc-note')).toHaveTextContent(
      /opens at the start/,
    )
  })

  it('names the documents the budget did not reach', async () => {
    H.fileGrep.mockResolvedValue({ ...GREP_PAYLOAD, skipped_docs: 4 })
    mount()
    await searchContents('needle')
    await waitFor(() =>
      expect(screen.getByTestId('file-grep-status').textContent)
        .toContain('4 or more documents not searched'))
  })

  it('reads correctly for a single skipped document', async () => {
    H.fileGrep.mockResolvedValue({ ...GREP_PAYLOAD, skipped_docs: 1 })
    mount()
    await searchContents('needle')
    // "1 or more documents" is deliberately accepted. The count is a FLOOR, so
    // stating it as one is what makes it honest -- a bare "1 document" invites the
    // reader to reconcile it against the rows, which is the confusion this
    // wording exists to end. No ICU plural is introduced: one phrasing that reads
    // for every count beats plural forms nobody here can verify in twelve
    // languages.
    await waitFor(() =>
      expect(screen.getByTestId('file-grep-status').textContent)
        .toContain('1 or more documents not searched'))
  })

  it('reports an empty answer as no matches, not as an empty rail', async () => {
    H.fileGrep.mockResolvedValue({ ...GREP_PAYLOAD, results: [] })
    mount()
    await searchContents('needle')
    expect(await screen.findByText('No results')).toBeInTheDocument()
  })

  it('says the search failed instead of showing zero results', async () => {
    H.fileGrep.mockRejectedValue(Object.assign(new Error('nope'), { status: 403 }))
    mount()
    await searchContents('needle')
    // A refused root and an empty tree are different facts, and the second is
    // the one a user would act on by editing their query.
    const notice = await screen.findByTestId('file-grep-error')
    // Not "Content search failed": that reuses the toggle's own word as the
    // subject, so it reads as "the Content button is broken".
    expect(notice).toHaveTextContent("Couldn't search file contents")
    // Through ErrorNotice, not a hand-written red line: that is the one surface
    // carrying the agent hand-off for an error the user cannot fix by retyping.
    expect(notice).toHaveAttribute('role', 'alert')
    expect(screen.getByTestId('file-grep-status')).not.toHaveTextContent('failed')
  })

  it('offers the agent hand-off on a failure, and no result rows', async () => {
    H.fileGrep.mockRejectedValue(Object.assign(new Error('nope'), { status: 503 }))
    mount()
    await searchContents('needle')
    await screen.findByTestId('file-grep-error')
    // An exhausted probe pool is the agent's problem, not the user's, so the
    // list stays empty rather than showing a stale hit set beside the error.
    expect(screen.queryByText('src/a.ts')).toBeNull()
    expect(screen.queryByText('No results')).toBeNull()
  })

  it('hands the agent the journaled report, not the generic sentence', async () => {
    // The notice shows a human line ("Couldn't search file contents"), which is
    // NOT the journal key. The API layer journals the failure under the error's
    // own message with the endpoint, status and backend code; the hand-off has
    // to carry those, or the agent starts from a sentence that names nothing.
    recordError({
      source: 'api',
      message: 'nope',
      status: 403,
      code: 'sensitive_path',
      endpoint: '/api/file-grep',
    })
    H.fileGrep.mockRejectedValue(Object.assign(new Error('nope'), { status: 403 }))
    mount()
    await searchContents('needle')
    const notice = await screen.findByTestId('file-grep-error')
    fireEvent.click(within(notice).getByRole('button', { name: /ask the agent/i }))
    const prompt = consumeChatHandoff()
    expect(prompt).toContain('/api/file-grep')
    expect(prompt).toContain('403')
    expect(prompt).toContain('sensitive_path')
  })
})


describe('FileBrowserRail past the tree row cap', () => {
  const truncatedTree = { root: DIR, paths: ['a.txt'], directories: ['big'], repo: false, truncated: true, truncatedDirectories: ['big'] }

  it('opens a cut folder in a folder tab, as an absolute path, from its limit row', async () => {
    H.api.projectTree.mockResolvedValue(truncatedTree)
    const onOpenFolder = vi.fn()
    mount({ onOpenFolder })
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalled())
    fireEvent.click(await screen.findByTestId('tree-open-folder'))
    expect(onOpenFolder).toHaveBeenCalledWith(`${DIR}/big/cut`)
    // Opening the tab starts no search of its own in the rail.
    expect(H.api.fileSearch).not.toHaveBeenCalled()
  })

  it('offers no folder-tab action when the host cannot open one', async () => {
    H.api.projectTree.mockResolvedValue(truncatedTree)
    mount()
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalled())
    expect(screen.queryByTestId('tree-open-folder')).toBeNull()
  })

  it('keeps a whole tree on the local filter', async () => {
    mount()
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'late' } })
    await waitFor(() => expect(tree().dataset.query).toBe('late'))
    // The search results are never mounted for a whole tree, so no search can be sent.
    expect(screen.queryByTestId('rail-name-search')).toBeNull()
    expect(H.api.fileSearch).not.toHaveBeenCalled()
  })

  it('sends the filter to the filename search and reveals a folder hit', async () => {
    H.api.projectTree.mockResolvedValue(truncatedTree)
    H.api.fileSearch.mockResolvedValue({
      root: DIR,
      results: [
        { path: `${DIR}/big/late`, name: 'late', size: 0, mtime: 0, kind: 'dir' },
        { path: `${DIR}/big/late/x.ts`, name: 'x.ts', size: 0, mtime: 0, kind: 'file' },
      ],
    })
    const { onFileOpen } = mount()
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalled())
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'late' } })
    await waitFor(() => expect(H.api.fileSearch).toHaveBeenCalledWith('late', DIR, expect.anything(), undefined, 50))
    const results = await screen.findByTestId('rail-name-search')
    fireEvent.click(await within(results).findByText('big/late/x.ts'))
    expect(onFileOpen).toHaveBeenCalledWith(`${DIR}/big/late/x.ts`, false)
    fireEvent.click(within(results).getByText('big/late'))
    await waitFor(() => expect(tree().dataset.reveal).toBe('big/late'))
    expect((screen.getByLabelText('Filter files…') as HTMLInputElement).value).toBe('')
  })

  it('sends no filename search while inactive: neither a settling debounce nor a window focus', async () => {
    H.api.projectTree.mockResolvedValue(truncatedTree)
    const { qc, setActive } = mount()
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalled())
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'late' } })
    await waitFor(() => expect(H.api.fileSearch).toHaveBeenCalledTimes(1))
    vi.useFakeTimers()
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'later' } })
    setActive(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(NAME_SEARCH_DEBOUNCE_MS + 1) })
    vi.useRealTimers()
    await refocusWindow(qc)
    expect(H.api.fileSearch).toHaveBeenCalledTimes(1)
    setActive(true)
    await waitFor(() => expect(H.api.fileSearch).toHaveBeenLastCalledWith('later', DIR, expect.anything(), undefined, 50))
  })

  it('adds the rows the cut tree already holds that the search missed', async () => {
    H.api.projectTree.mockResolvedValue({ ...truncatedTree, paths: ['a.txt', 'big/late-note.md'] })
    H.api.fileSearch.mockResolvedValue({ root: DIR, results: [] })
    mount()
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalled())
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'late' } })
    const results = await screen.findByTestId('rail-name-search')
    expect(await within(results).findByText('big/late-note.md')).toBeInTheDocument()
  })

  it('keeps the cut tree\'s own matches when the search fails', async () => {
    H.api.projectTree.mockResolvedValue({ ...truncatedTree, paths: ['a.txt', 'big/late-note.md'] })
    H.api.fileSearch.mockRejectedValue(new Error('forbidden'))
    mount()
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalled())
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'late' } })
    const results = await screen.findByTestId('rail-name-search')
    expect(await within(results).findByText('big/late-note.md')).toBeInTheDocument()
    expect(await within(results).findByTestId('rail-name-search-error')).toBeInTheDocument()
  })

  it('reveals a folder hit from a Windows gateway', async () => {
    const WIN = 'C:\\proj'
    H.api.projectTree.mockResolvedValue({ ...truncatedTree, root: 'C:/proj' })
    H.api.fileSearch.mockResolvedValue({ root: WIN, results: [{ path: `${WIN}\\big\\late`, name: 'late', size: 0, mtime: 0, kind: 'dir' }] })
    mount({ projectDir: 'C:/proj' })
    await waitFor(() => expect(H.api.projectTree).toHaveBeenCalled())
    fireEvent.change(screen.getByLabelText('Filter files…'), { target: { value: 'late' } })
    const results = await screen.findByTestId('rail-name-search')
    fireEvent.click(await within(results).findByText('big/late'))
    await waitFor(() => expect(tree().dataset.reveal).toBe('big/late'))
  })

})
