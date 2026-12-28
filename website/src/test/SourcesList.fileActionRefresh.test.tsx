/**
 * Retry and Skip on a failed file refresh the source row's own counts.
 *
 * The row's "N failed" link and its "done/total files indexed" figure come
 * from the sources list, which is read once and never again while no sync runs
 * (the app's staleTime is Infinity). Retry and Skip change the file's state on
 * the gateway, so the row has to be read again, or it keeps naming a failure
 * the expanded file list no longer shows.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import SourcesList from '../pages/knowledge/SourcesList'
import * as api from '../pages/knowledge/api'
import { i18nT } from '../i18n/t'
import { namedCeiling } from './namedCeiling'

const FILE_ACTION_CHAIN = () => namedCeiling('FILE_ACTION_CHAIN', 5000)

vi.mock('../pages/knowledge/api', () => ({ knowledgeApi: vi.fn() }))

type FileStatus = 'done' | 'failed' | 'pending' | 'skipped'

// The folder's files as the gateway holds them; the mock answers both reads from it.
let files: Record<string, FileStatus>
let rejectedAction: 'retry' | 'skip' | null

const countOf = (status: FileStatus) => Object.values(files).filter(s => s === status).length

function sourceRow() {
  return {
    id: 's1', name: 'Notes', source_type: 'local_folder', uri: '/srv/u/notes',
    sync_status: 'synced', item_count: countOf('done'), scanning: false,
    spend: {
      files_total: Object.keys(files).length, files_done: countOf('done'), files_failed: countOf('failed'),
      files_skipped: countOf('skipped'), files_pending: countOf('pending'),
      chunks_embedded: countOf('done'), estimated_llm_calls_remaining: 0,
    },
  }
}

function filesAnswer() {
  return {
    files: Object.entries(files).map(([file_path, status]) => ({
      file_path, status, mtime: 0, item_count: status === 'done' ? 1 : 0, error_message: status === 'failed' ? 'bad' : null,
    })),
    total: Object.keys(files).length, done: countOf('done'), failed: countOf('failed'), skipped: countOf('skipped'),
  }
}

function renderList() {
  // The app's own default: a read stays fresh until something invalidates it.
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } })
  vi.mocked(api.knowledgeApi).mockImplementation((async (path: string, opts?: RequestInit) => {
    if (path === '/sources') return [sourceRow()]
    if (path === '/sources/s1/files') return filesAnswer()
    const requestedAction = path === '/sources/s1/files/retry' ? 'retry' : path === '/sources/s1/files/skip' ? 'skip' : null
    if (requestedAction && opts?.method === 'POST') {
      if (rejectedAction === requestedAction) throw new Error(`${requestedAction} endpoint unavailable`)
      const status = requestedAction === 'retry' ? 'pending' : 'skipped'
      files[JSON.parse(String(opts.body)).file_path] = status
      return { status }
    }
    return { ok: true }
  }) as typeof api.knowledgeApi)
  render(
    <QueryClientProvider client={qc}>
      <SourcesList onIngest={() => {}} uploadNamespace="" setUploadNamespace={() => {}} namespaces={[]} ingestionJobs={[]} supportedFormatsDisplay=".md" />
    </QueryClientProvider>,
  )
  return qc
}

const failedLink = (count: number) => i18nT('pages.knowledge.sourcesList.files_failed_count', { count })
const indexedFigure = () => i18nT('pages.knowledge.sourcesList.files_indexed', {
  done: String(countOf('done') + countOf('skipped')), total: String(Object.keys(files).length),
})

beforeEach(() => {
  vi.clearAllMocks()
  rejectedAction = null
  files = {
    '/srv/u/notes/a.md': 'failed',
    '/srv/u/notes/b.md': 'done',
    '/srv/u/notes/c.md': 'done',
    '/srv/u/notes/d.md': 'done',
  }
})

describe('SourcesList row after a file action', () => {
  it('shows a retry failure through ErrorNotice', async () => {
    rejectedAction = 'retry'
    renderList()
    fireEvent.click(await screen.findByRole('button', { name: failedLink(1) }, FILE_ACTION_CHAIN()))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.knowledge.sourcesList.retry') }, FILE_ACTION_CHAIN()))
    const notice = await screen.findByTestId('source-file-retry-error', {}, FILE_ACTION_CHAIN())
    expect(notice).toHaveTextContent('retry endpoint unavailable')
  })

  it('shows a skip failure through ErrorNotice', async () => {
    rejectedAction = 'skip'
    renderList()
    fireEvent.click(await screen.findByRole('button', { name: failedLink(1) }, FILE_ACTION_CHAIN()))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.knowledge.sourcesList.skip') }, FILE_ACTION_CHAIN()))
    const notice = await screen.findByTestId('source-file-skip-error', {}, FILE_ACTION_CHAIN())
    expect(notice).toHaveTextContent('skip endpoint unavailable')
  })

  it.each([
    ['skip', 'pages.knowledge.sourcesList.skip'],
    ['retry', 'pages.knowledge.sourcesList.retry'],
  ])('drops the "failed" link from the row once the file is %s-ed', async (_name, key) => {
    renderList()
    fireEvent.click(await screen.findByRole('button', { name: failedLink(1) }, FILE_ACTION_CHAIN()))
    fireEvent.click(await screen.findByRole('button', { name: i18nT(key) }, FILE_ACTION_CHAIN()))
    // The expanded list has read the new state: the file is no longer failed.
    await waitFor(() => expect(screen.queryByRole('button', { name: i18nT(key) })).toBeNull(), FILE_ACTION_CHAIN())
    // The row itself must follow.
    await waitFor(() => expect(screen.queryByRole('button', { name: failedLink(1) })).toBeNull(), FILE_ACTION_CHAIN())
  })

  it('counts a skipped file in the row\'s "files indexed" figure', async () => {
    renderList()
    expect(await screen.findByText(indexedFigure(), {}, FILE_ACTION_CHAIN())).toBeTruthy()
    fireEvent.click(await screen.findByRole('button', { name: failedLink(1) }, FILE_ACTION_CHAIN()))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.knowledge.sourcesList.skip') }, FILE_ACTION_CHAIN()))
    await waitFor(() => expect(countOf('skipped')).toBe(1), FILE_ACTION_CHAIN())
    expect(await screen.findByText(indexedFigure(), {}, FILE_ACTION_CHAIN())).toBeTruthy()
  })

  it('counts a retried file in the row\'s figure once the watcher indexes it', async () => {
    const qc = renderList()
    const before = indexedFigure()
    fireEvent.click(await screen.findByRole('button', { name: failedLink(1) }, FILE_ACTION_CHAIN()))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.knowledge.sourcesList.retry') }, FILE_ACTION_CHAIN()))
    // Both reads have landed: the file list shows the file pending, the row no failure.
    await waitFor(() => expect(screen.queryByRole('button', { name: i18nT('pages.knowledge.sourcesList.retry') })).toBeNull(), FILE_ACTION_CHAIN())
    await waitFor(() => expect(screen.queryByRole('button', { name: failedLink(1) })).toBeNull(), FILE_ACTION_CHAIN())
    expect(screen.getByText(before)).toBeTruthy()
    // The watcher indexes the pending file; the file list's own poll reads it.
    files['/srv/u/notes/a.md'] = 'done'
    await act(() => qc.invalidateQueries({ queryKey: ['source-files', 's1'] }))
    const after = indexedFigure()
    expect(after).not.toBe(before)
    expect(await screen.findByText(after, {}, FILE_ACTION_CHAIN())).toBeTruthy()
  })

  it('keeps the link for the file still failed when one of two is skipped', async () => {
    files['/srv/u/notes/b.md'] = 'failed'
    renderList()
    fireEvent.click(await screen.findByRole('button', { name: failedLink(2) }, FILE_ACTION_CHAIN()))
    await waitFor(() => expect(screen.getAllByRole('button', { name: i18nT('pages.knowledge.sourcesList.skip') })).toHaveLength(2), FILE_ACTION_CHAIN())
    fireEvent.click(screen.getAllByRole('button', { name: i18nT('pages.knowledge.sourcesList.skip') })[0])
    expect(await screen.findByRole('button', { name: failedLink(1) }, FILE_ACTION_CHAIN())).toBeTruthy()
    expect(screen.queryByRole('button', { name: failedLink(2) })).toBeNull()
  })
})
