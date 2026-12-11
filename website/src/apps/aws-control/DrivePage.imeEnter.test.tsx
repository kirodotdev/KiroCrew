/**
 * The Enter that confirms an IME conversion must not commit a half-typed name.
 * Every in-place editor here (the three drive rename rows, the new-folder field and
 * the install name) acts on Enter, so a person converting Japanese, Chinese or
 * Korean text would rename a file, create a folder or save the install name with the
 * unconverted letters. Each case hands the editor an Enter the IME owns, each way a
 * browser sends one, then a plain Enter as the control.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, render, renderHook, act } from '@testing-library/react'
import { DriveFilesGrid, DriveFilesSearchResults, DriveFilesTable } from './DrivePageFilesViews'
import type { DriveFilesPane } from './useDrivePageFiles'
import { useImeGuard } from '../../hooks/useImeGuard'

vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api')
  return {
    ...actual,
    awsControlApi: {
      accounts: vi.fn(),
      reconnectPlan: vi.fn(),
      iamPolicy: vi.fn(),
      drive: vi.fn(),
      driveBootstrapPreview: vi.fn(),
      driveBootstrapConfirm: vi.fn(),
      driveList: vi.fn(),
      driveDownload: vi.fn(),
      drivePreview: vi.fn(),
      driveSearch: vi.fn(),
      driveMove: vi.fn(),
      driveUpload: vi.fn(),
      driveDelete: vi.fn(),
      driveFolderCreate: vi.fn(),
      driveFolderDelete: vi.fn(),
      driveShare: vi.fn(),
      shares: vi.fn(),
      shareForget: vi.fn(),
      costs: vi.fn(),
      library: vi.fn(),
      libraryPush: vi.fn(),
      libraryRemove: vi.fn(),
      backup: vi.fn(),
      backupRun: vi.fn(),
      backupNightly: vi.fn(),
      backupNightlySessions: vi.fn(),
      backupRestore: vi.fn(),
      installLabel: vi.fn(),
    },
  }
})

/* Library cards lazily fetch the full artifact through the shared client. */
vi.mock('../../api/client', () => ({
  api: {
    artifact: vi.fn(),
    awsConsent: vi.fn(),
    grantAwsConsent: vi.fn(),
    revokeAwsConsent: vi.fn(),
  },
}))

import { awsControlApi } from './api'
import {
  INSTALL_ID, renderDrive, stubDrivePresent,
} from '../../test/DrivePageTestUtils'

beforeEach(() => {
  // Reset, not clear: a clear keeps each mock's persistent and queued-once
  // answers, so a case that stubs a list or a write would hand it to whichever
  // case runs next. Every case starts from the same present, empty drive.
  vi.resetAllMocks()
  stubDrivePresent()
  // The grid/list toggle persists per section to localStorage, which outlives a
  // single test. Without this, a test that switches a section's view silently
  // changes what every LATER test in the file renders -- the table controls
  // vanish and the failure points at the wrong test.
  localStorage.clear()
})

const FILE = { key: 'docs/a.txt', size: 12, modified: '2026-01-02T03:04:05Z' }
const HIT = { key: 'docs/b.md', size: 7, modified: '2026-01-02T03:04:05Z' }

/** A pane with one folder and one file, every callback a spy. */
function makePane(over: Record<string, unknown> = {}): DriveFilesPane {
  const mutation = () => ({ isPending: false, isError: false, error: null, variables: undefined, mutate: vi.fn(), reset: vi.fn() })
  const pane = {
    folders: ['docs/sub'],
    files: [FILE],
    setPath: vi.fn(),
    dropProps: () => ({}),
    dropTarget: null,
    confirmFolder: null,
    setConfirmFolder: vi.fn(),
    folderDeleteMut: mutation(),
    handOff: true,
    dragProps: () => ({ draggable: true }),
    highlightProps: () => ({}),
    highlighted: () => false,
    movingKey: null,
    rememberMenuOpener: vi.fn(),
    skipRestoreIfDialog: vi.fn(),
    download: vi.fn(),
    openRename: vi.fn(),
    openShare: vi.fn(),
    openMove: vi.fn(),
    moveBusy: false,
    openConfirmDelete: vi.fn(),
    renaming: null,
    renameValue: '',
    setRenameValue: vi.fn(),
    renameError: '',
    renameMut: mutation(),
    commitRename: vi.fn(),
    closeRename: vi.fn(),
    ime: renderHook(() => useImeGuard()).result.current,
    setPreview: vi.fn(),
    confirmDelete: null,
    setConfirmDelete: vi.fn(),
    deleteFailedFor: () => false,
    deleteMut: mutation(),
    attachScroller: vi.fn(),
    edges: { left: false, right: false },
    debouncedQuery: 'b',
    setQuery: vi.fn(),
    setHighlightKey: vi.fn(),
    searchQ: {
      isLoading: false, isFetching: false, isError: false, isSuccess: true, error: null,
      data: { results: [HIT], capped: false, limit: 100 }, refetch: vi.fn(),
    },
    ...over,
  }
  return pane as unknown as DriveFilesPane
}

/**
 * Each way an editor receives an Enter the IME owns: a keydown flagged
 * `isComposing`, one with keyCode 229, and an unflagged Enter inside a
 * composition plus the one WebKit sends just after `compositionend`. The last
 * two cases then end the composition for good, by leaving the field or by
 * waiting out the post-composition window in it, so the control Enter that
 * follows is the reader's own in every case.
 */
/** Past the hook's post-composition window (50 ms, not exported), as the
 *  hook's own tests wait it out. */
const PAST_POST_COMPOSITION_MS = 60

const composeAndCommit = (el: HTMLElement) => {
  fireEvent.compositionStart(el)
  fireEvent.keyDown(el, { key: 'Enter' })
  fireEvent.compositionEnd(el, { data: '日本' })
  fireEvent.keyDown(el, { key: 'Enter' })
}

const COMPOSING: ReadonlyArray<readonly [string, (el: HTMLElement) => void]> = [
  ['isComposing', (el) => { fireEvent.keyDown(el, { key: 'Enter', isComposing: true }) }],
  ['keyCode 229', (el) => { fireEvent.keyDown(el, { key: 'Enter', keyCode: 229 }) }],
  ['composition events, then blur', (el) => {
    composeAndCommit(el)
    fireEvent.blur(el)
  }],
  ['composition events, then the window passes', (el) => {
    vi.useFakeTimers()
    try {
      composeAndCommit(el)
      vi.advanceTimersByTime(PAST_POST_COMPOSITION_MS)
    } finally {
      vi.useRealTimers()
    }
  }],
]

describe('a composing Enter in the drive rename editors', () => {
  it.each(COMPOSING)('does not commit the tile rename (%s)', (_name, compose) => {
    const pane = makePane({ renaming: FILE.key, renameValue: 'a.txt' })
    render(<DriveFilesGrid pane={pane} />)
    const input = screen.getByTestId('drive-grid-rename-input')
    compose(input)
    expect(pane.commitRename).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(pane.commitRename).toHaveBeenCalledWith(FILE.key)
  })

  it.each(COMPOSING)('does not commit the row rename (%s)', (_name, compose) => {
    const pane = makePane({ renaming: FILE.key, renameValue: 'a.txt' })
    render(<DriveFilesTable pane={pane} />)
    const input = screen.getByTestId('drive-rename-input')
    compose(input)
    expect(pane.commitRename).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(pane.commitRename).toHaveBeenCalledWith(FILE.key)
  })

  it.each(COMPOSING)('does not commit a search hit rename (%s)', (_name, compose) => {
    const pane = makePane({ renaming: HIT.key, renameValue: 'b.md' })
    render(<DriveFilesSearchResults pane={pane} />)
    const input = screen.getByTestId('drive-rename-input')
    compose(input)
    expect(pane.commitRename).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(pane.commitRename).toHaveBeenCalledWith(HIT.key)
  })
})

/** A react-query mutation starts its request a microtask after `mutate`, so a
 *  composing key's write is only visible once the queue has drained. */
const settle = () => act(async () => { await Promise.resolve() })

describe('a composing Enter in the folder-name and install-name fields', () => {
  it.each(COMPOSING)('does not create the folder (%s)', async (_name, compose) => {
    vi.mocked(awsControlApi.driveList).mockResolvedValue({ files: [], folders: [] })
    vi.mocked(awsControlApi.driveFolderCreate).mockResolvedValue({ created: 'x/' } as never)
    await renderDrive('drive')
    fireEvent.click(await screen.findByTestId('drive-folder-toggle'))
    const field = await screen.findByTestId('drive-folder-name')
    fireEvent.change(field, { target: { value: 'nihon' } })
    compose(field)
    await settle()
    expect(awsControlApi.driveFolderCreate).not.toHaveBeenCalled()
    fireEvent.keyDown(field, { key: 'Enter' })
    await waitFor(() => expect(awsControlApi.driveFolderCreate).toHaveBeenCalledTimes(1))
  })

  it.each(COMPOSING)('does not save the install name (%s)', async (_name, compose) => {
    vi.mocked(awsControlApi.backup).mockResolvedValue({
      nightly: false,
      runs: {},
      install: { id: INSTALL_ID, label: 'This Mac' },
      remote: { snapshot: [], sessions: [], installs: [], others: 0, truncated: false, max: 8 },
    } as never)
    vi.mocked(awsControlApi.installLabel).mockResolvedValue({
      install: { id: INSTALL_ID, label: 'Typed name' },
    })
    await renderDrive('backup')
    fireEvent.click(await screen.findByTestId('backup-install-rename'))
    const input = await screen.findByTestId('backup-install-name')
    fireEvent.change(input, { target: { value: 'Typed name' } })
    compose(input)
    await settle()
    expect(awsControlApi.installLabel).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(awsControlApi.installLabel).toHaveBeenCalledWith('Typed name'))
  })
})
