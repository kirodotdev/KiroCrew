/**
 * A Knowledge folder source's scan rows (currently-scanning, recently-done,
 * failed) each show the file's name. The value is the file's gateway path,
 * which on Windows is a native `C:\…` path — a `/`-only split would show it
 * whole — so each row takes the name with `pathBasename` (via
 * `utils/pathBasename`). The retry/skip calls still carry the full path.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { SourceFilesResponse } from './types'

const api = vi.hoisted(() => ({ files: null as SourceFilesResponse | null, skipRefused: false, filesWhileRead: null as SourceFilesResponse | null }))

vi.mock('./api', () => ({
  knowledgeApi: vi.fn(async (path: string) => {
    if (path.endsWith('/files')) return api.files
    if (api.skipRefused && path.endsWith('/files/skip')) {
      // The sweep marked the row `scanning`, so the next listing shows it being read.
      api.files = api.filesWhileRead
      throw Object.assign(new Error('This file is being read now. Try again once the read ends.'), { code: 'file_being_read' })
    }
    return {}
  }),
}))

import { knowledgeApi } from './api'
import { FolderProgress } from './SourcesList'

function filesResponse(file_path: string): SourceFilesResponse {
  return {
    files: [
      { file_path, status: 'scanning', mtime: 0, item_count: 0 },
      { file_path, status: 'done', mtime: 0, item_count: 2 },
      { file_path, status: 'failed', mtime: 0, item_count: 0, error_message: 'bad' },
    ],
    total: 3, done: 1, failed: 1, skipped: 0,
  }
}

const newQueryClient = () => new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })

function renderProgress(queryClient = newQueryClient()) {
  return render(
    <QueryClientProvider client={queryClient}>
      <FolderProgress sourceId="s1" />
    </QueryClientProvider>,
  )
}

describe('FolderProgress scan rows', () => {
  beforeEach(() => { api.files = null })
  afterEach(() => cleanup())

  it('shows the file name, not the whole C:\\ path, on the scanning / done / failed rows', async () => {
    api.files = filesResponse('C:\\notes\\x.md')
    renderProgress()
    // The scanning, done and failed rows all render the same path; the name must
    // appear three times and the full path never.
    await waitFor(() => expect(screen.getAllByText('x.md')).toHaveLength(3))
    expect(screen.queryByText('C:\\notes\\x.md')).toBeNull()
  })

  it('still shows the file name on a POSIX path (existing behaviour unchanged)', async () => {
    api.files = filesResponse('/home/u/notes/x.md')
    renderProgress()
    await waitFor(() => expect(screen.getAllByText('x.md')).toHaveLength(3))
  })

  it('keeps a POSIX name that contains a backslash whole', async () => {
    api.files = filesResponse('/tmp/we\\ird.md')
    renderProgress()
    await waitFor(() => expect(screen.getAllByText('we\\ird.md')).toHaveLength(3))
  })

  it('shows a failed file\'s whole reason in its row, not only in a native title', async () => {
    const error = "Skipping oversized file 'corrupt.pdf' (101.0 MB > knowledge.max_ingest_file_mb=100 MB); raise knowledge.max_ingest_file_mb in config to ingest it"
    api.files = {
      files: [{ file_path: '/kb/corrupt.pdf', status: 'failed', mtime: 0, item_count: 0, error_message: error }],
      total: 1, done: 0, failed: 1, skipped: 0,
    }
    renderProgress()
    // A failed file's reason is an error, so it renders through ErrorNotice, uncut.
    const reason = await screen.findByRole('alert')
    expect(reason.textContent).toBe(error)
    expect(within(reason).getByText(error).className).not.toContain('truncate')
    expect(screen.getByText('corrupt.pdf').hasAttribute('title')).toBe(false)
    // It takes its own line, outside the name's row, so it never narrows the name.
    expect(screen.getByText('corrupt.pdf').parentElement!.contains(reason)).toBe(false)
  })
})

describe('FolderProgress read-file list', () => {
  beforeEach(() => { api.files = null })
  afterEach(() => cleanup())

  const names = ['a.md', 'b.docx', 'c.pdf', 'README', 'copy.md']

  function readFolder(): SourceFilesResponse {
    return {
      files: [
        ...names.slice(0, 4).map(n => ({ file_path: `/kb/${n}`, status: 'done' as const, mtime: 0, item_count: 1 })),
        { file_path: '/kb/copy.md', status: 'deduped', mtime: 0, item_count: 0 },
        { file_path: '/kb/corrupt.pdf', status: 'failed', mtime: 0, item_count: 0, error_message: 'bad' },
      ],
      total: 6, done: 5, failed: 1, skipped: 0,
    }
  }

  it('says how many read files are not shown, and lists every one the header counts on demand', async () => {
    api.files = readFolder()
    renderProgress()
    await screen.findByText('5/6 (83%)')
    for (const n of names.slice(0, 3)) expect(screen.getByText(n)).toBeTruthy()
    expect(screen.queryByText('README')).toBeNull()
    const toggle = screen.getByRole('button', { name: 'Show 2 more' })
    expect(toggle.getAttribute('aria-expanded')).toBe('false')

    fireEvent.click(toggle)
    for (const n of names) expect(screen.getByText(n)).toBeTruthy()
    expect(screen.getByText('corrupt.pdf')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Show less' }))
    expect(screen.queryByText('README')).toBeNull()
  })

  it('shows no toggle when every read file fits', async () => {
    api.files = filesResponse('/kb/x.md')
    renderProgress()
    await waitFor(() => expect(screen.getAllByText('x.md')).toHaveLength(3))
    expect(screen.queryByRole('button', { name: /more|less/i })).toBeNull()
  })
})

describe('FolderProgress after a refused Skip', () => {
  beforeEach(() => { api.files = null; api.skipRefused = true; api.filesWhileRead = null })
  afterEach(() => { api.skipRefused = false; cleanup() })

  it('keeps the notice while the file is read and drops it once the read ends', async () => {
    // Every file settled, so the panel has stopped polling: only the click refetches.
    api.files = {
      files: [
        { file_path: '/kb/a.md', status: 'done', mtime: 0, item_count: 1 },
        { file_path: '/kb/b.md', status: 'failed', mtime: 0, item_count: 0, error_message: 'bad' },
      ],
      total: 2, done: 1, failed: 1, skipped: 0,
    }
    api.filesWhileRead = {
      files: [
        { file_path: '/kb/a.md', status: 'done', mtime: 0, item_count: 1 },
        { file_path: '/kb/b.md', status: 'scanning', mtime: 0, item_count: 0 },
      ],
      total: 2, done: 1, failed: 0, skipped: 0,
    }
    const listed = () => vi.mocked(knowledgeApi).mock.calls.filter(([p]) => p === '/sources/s1/files').length
    const queryClient = newQueryClient()
    renderProgress(queryClient)
    const skip = await screen.findByRole('button', { name: 'Skip' })
    const before = listed()

    fireEvent.click(skip)

    // b.md moves to the being-read line, the spinner beside its name, and the refusal shows.
    await waitFor(() => {
      expect(screen.getByText('b.md').parentElement?.querySelector('.animate-spin')).toBeTruthy()
      expect(screen.getByTestId('source-file-skip-error').textContent).toContain('This file is being read now')
    })
    expect(listed()).toBeGreaterThan(before)

    // The read ends: b.md is read, so the refusal no longer holds.
    api.files = {
      files: [
        { file_path: '/kb/a.md', status: 'done', mtime: 0, item_count: 1 },
        { file_path: '/kb/b.md', status: 'done', mtime: 0, item_count: 1 },
      ],
      total: 2, done: 2, failed: 0, skipped: 0,
    }
    void queryClient.invalidateQueries({ queryKey: ['source-files', 's1'] })

    await waitFor(() => expect(screen.getByText('b.md').parentElement?.querySelector('.text-ok')).toBeTruthy())
    expect(screen.queryByTestId('source-file-skip-error')).toBeNull()
  })
})
