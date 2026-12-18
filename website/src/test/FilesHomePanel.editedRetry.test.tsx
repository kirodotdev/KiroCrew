/* The Files tab's Edited view polls the files the session edited. When one poll fails (a gateway
 * restart, a dropped link, a read past its deadline), the failure must not outlive the blip: a failed
 * read is read again on the slow cadence every other standing read notice uses (`refetchWhileFailed`),
 * as the chat beside the panel catches up once the gateway is back. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const H = vi.hoisted(() => ({
  api: {
    projectTree: vi.fn(),
    projectGitStatus: vi.fn(),
    revealPath: vi.fn(),
    sessionFiles: vi.fn(),
    sessionFileDiff: vi.fn(),
  },
}))

vi.mock('../api/client', () => ({ api: H.api, ApiError: class ApiError extends Error {} }))
vi.mock('../hooks/useBranding', () => ({
  useBranding: () => ({ botName: 'Test', avatar: '', directLocal: false, desktopLauncher: false }),
}))
vi.mock('../pierre/tree', () => ({
  TreeSkeleton: () => null,
  PierreWorkspaceTree: () => <div data-testid="tree">tree</div>,
}))

import FilesHomePanel, { __resetFilesViewForTests } from '../pages/chat/FilesHomePanel'
import { SESSION_FILES_POLL_MS as POLL_MS } from '../pages/chat/SessionFilesList'
import { refetchWhileFailed } from '../api/queryClient'

/** The re-read cadence of a failed read, from the shared rule itself. */
const failedCadence = refetchWhileFailed({ state: { status: 'error', error: new TypeError('Failed to fetch') } })
if (typeof failedCadence !== 'number') throw new Error('refetchWhileFailed must re-read a failed network read')
const FAILED_MS = failedCadence

const DIR = '/srv/u/proj'
const edited = (n: number) => ({
  files: Array.from({ length: n }, (_, i) => ({ path: `${DIR}/f${i}.ts`, ts: '2026-01-01T00:00:00Z', exists: true })),
  truncated: false,
})

let qc: QueryClient | null = null

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  __resetFilesViewForTests()
  H.api.projectTree.mockReset().mockResolvedValue({ root: DIR, paths: [], repo: false })
  H.api.projectGitStatus.mockReset().mockResolvedValue({ files: [] })
  H.api.sessionFiles.mockReset()
})

afterEach(() => {
  qc?.clear()
  qc = null
  vi.clearAllTimers()
  vi.useRealTimers()
})

function mount() {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <FilesHomePanel projectDir={DIR} slot="s1" onFileOpen={vi.fn()} />
    </QueryClientProvider>,
  )
}

describe('FilesHomePanel Edited view after a failed poll', () => {
  it('reads again by itself and drops the failure notice once the gateway answers', async () => {
    H.api.sessionFiles.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    mount()
    expect(await screen.findByTestId('session-files-error')).toBeInTheDocument()

    H.api.sessionFiles.mockResolvedValue(edited(1))
    await act(async () => { await vi.advanceTimersByTimeAsync(FAILED_MS + POLL_MS) })
    expect(screen.queryByTestId('session-files-error')).toBeNull()
    expect(await screen.findAllByTestId('session-file-row')).toHaveLength(1)
  })

  // A re-read of a list that never loaded clears `error` and returns to
  // pending while it runs: the notice holds through it, not the loading line.
  it('keeps the failure notice up while the failed list re-reads', async () => {
    H.api.sessionFiles.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    mount()
    expect(await screen.findByTestId('session-files-error')).toBeInTheDocument()

    H.api.sessionFiles.mockImplementation(() => new Promise<never>(() => {}))
    const calls = H.api.sessionFiles.mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(FAILED_MS + POLL_MS / 10) })
    expect(H.api.sessionFiles.mock.calls.length).toBe(calls + 1)
    expect(qc?.getQueryState(['session-files', 's1'])?.fetchStatus).toBe('fetching')
    expect(screen.getByTestId('session-files-error')).toBeInTheDocument()
  })

  it('moves the Edited count in Browse again after a failed poll', async () => {
    H.api.sessionFiles.mockResolvedValueOnce(edited(1))
    mount()
    fireEvent.click(await screen.findByTestId('files-view-browse'))
    expect((await screen.findByTestId('files-view-edited')).textContent).toContain('1')

    H.api.sessionFiles.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS + POLL_MS / 10) })
    H.api.sessionFiles.mockResolvedValue(edited(3))
    await act(async () => { await vi.advanceTimersByTimeAsync(FAILED_MS + POLL_MS) })
    expect(screen.getByTestId('files-view-edited').textContent).toContain('3')
  })

  it('keeps polling at the 5 s cadence while the reads succeed', async () => {
    H.api.sessionFiles.mockResolvedValue(edited(0))
    mount()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    const before = H.api.sessionFiles.mock.calls.length
    // Two and a half poll periods: exactly two polls, with half a period of slack either side.
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 2 + POLL_MS / 2) })
    expect(H.api.sessionFiles.mock.calls.length - before).toBe(2)
  })

  it('does not ask again after an owner-only refusal', async () => {
    H.api.sessionFiles.mockRejectedValue(Object.assign(new Error('owner only'), { status: 403, body: '{"code":"owner_only"}' }))
    mount()
    expect(await screen.findByTestId('session-files-error')).toBeInTheDocument()
    const before = H.api.sessionFiles.mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(FAILED_MS * 2 + POLL_MS) })
    expect(H.api.sessionFiles.mock.calls.length).toBe(before)
  })
})
