/**
 * DevFleetPage: the expanded worktree detail is read again each time a row is
 * opened. It was fetched once per page load and kept for good, so a failed read
 * stuck as an error, and Remove kept offering and sending the untracked-file
 * list from the first open after the files had changed (the server then refuses
 * with "re-check the file list and retry" and nothing on the page re-checks).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { screen, waitFor, fireEvent, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'

import DevFleetPage, { __resetDevFleetNoticesForTests } from './DevFleetPage'

type Body = Record<string, unknown> | unknown[] | null
type RouteHandler = (u: string, opts?: RequestInit) => Response | Promise<Response> | null

const res = (body: Body, status = 200) => new Response(JSON.stringify(body), { status })

function installFetch(fleet: Body, handler?: RouteHandler) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation((url, opts) => {
    const u = typeof url === 'string' ? url : url instanceof URL ? url.toString() : (url as Request).url
    const custom = handler?.(u, opts as RequestInit | undefined)
    if (custom) return Promise.resolve(custom)
    if (u.includes('/fleet')) return Promise.resolve(res(fleet))
    if (u.includes('/disk')) return Promise.resolve(res({ total_mb: 51200 }))
    return Promise.resolve(res({}))
  })
}

// One pinned clock: the row's age and the page's "now" read the same instant.
const NOW_SEC = Math.floor(new Date('2026-06-01T12:00:00Z').getTime() / 1000)

const MAIN_ROW = { name: 'main', is_main: true, running: false, has_dist: true, behind: 0, branch: 'main', is_live: true }
const ROW = {
  name: 'wt-a', is_main: false, running: false, has_dist: true, behind: 0,
  branch: 'feat/a', path: '/w/wt-a', last_updated_at: NOW_SEC,
}
const fleet = { base_branch: 'main', worktrees: [MAIN_ROW, ROW] }

const untrackedOnly = (paths: string[]) => ({
  branch: 'feat/a', own_commits: 1, real_dirty: true,
  dirty_tracked: false, dirty_untracked: paths.length, dirty_untracked_paths: paths,
})

beforeEach(() => {
  vi.restoreAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(NOW_SEC * 1000)
  __resetDevFleetNoticesForTests()
})
afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
})

function openRow() {
  fireEvent.click(screen.getByLabelText('Expand'))
}
function closeRow() {
  fireEvent.click(screen.getByLabelText('Collapse'))
}

describe('DevFleetPage worktree detail is re-read on each open', () => {
  it('sends the untracked files that are on disk now, not the list from the first open', async () => {
    let onDisk = ['a.py']
    let reads = 0
    const removeBodies: string[] = []
    installFetch(fleet, (u, opts) => {
      if (u.includes('/worktree/remove')) { removeBodies.push(String(opts?.body)); return res({ ok: true }) }
      if (u.includes('/worktree?name=')) { reads += 1; return res(untrackedOnly(onDisk)) }
      return null
    })
    renderWithProviders(<DevFleetPage />, { route: '/dev-fleet' })
    await waitFor(() => expect(screen.getByText('wt-a')).toBeInTheDocument(), { timeout: 4000 })

    openRow()
    await waitFor(() => expect(screen.getByText('Remove')).toBeInTheDocument(), { timeout: 4000 })
    // A session writes another scratch file while the row is closed.
    closeRow()
    onDisk = ['a.py', 'b.py']
    openRow()
    // The second read went out and answered: Remove is enabled again.
    await waitFor(() => expect(reads).toBe(2))
    await waitFor(() => expect(screen.getByRole('button', { name: /Remove/ })).toBeEnabled(), { timeout: 4000 })
    fireEvent.click(screen.getByRole('button', { name: /Remove/ }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/a\.py, b\.py/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete anyway' }))
    await waitFor(() => expect(screen.getByText('Removed wt-a')).toBeInTheDocument())
    expect(JSON.parse(removeBodies[0]).discard_untracked_paths).toEqual(['a.py', 'b.py'])
  })

  it('shows the detail after a failed read once the row is opened again', async () => {
    let fail = true
    installFetch(fleet, (u) => {
      if (u.includes('/worktree?name=')) {
        return fail ? res({ error: 'git busy' }, 503) : res({ branch: 'feat/a', own_commits: 0, real_dirty: false })
      }
      return null
    })
    renderWithProviders(<DevFleetPage />, { route: '/dev-fleet' })
    await waitFor(() => expect(screen.getByText('wt-a')).toBeInTheDocument(), { timeout: 4000 })

    openRow()
    await waitFor(() => expect(screen.getByTestId('worktree-detail-error-wt-a')).toBeInTheDocument(), { timeout: 4000 })
    fail = false
    closeRow()
    openRow()
    await waitFor(() => expect(screen.getByText('Remove')).toBeInTheDocument(), { timeout: 4000 })
    expect(screen.queryByTestId('worktree-detail-error-wt-a')).toBeNull()
  })

  it('keeps showing the last detail while the new read is in flight (no empty flash)', async () => {
    let gate: (() => void) | null = null
    let calls = 0
    installFetch(fleet, (u) => {
      if (u.includes('/worktree?name=')) {
        calls += 1
        if (calls === 1) return res({ branch: 'feat/a', own_commits: 0, real_dirty: false, disk_mb: 512 })
        return new Promise<Response>((resolve) => { gate = () => resolve(res({ branch: 'feat/a', own_commits: 0, real_dirty: false, disk_mb: 640 })) })
      }
      return null
    })
    renderWithProviders(<DevFleetPage />, { route: '/dev-fleet' })
    await waitFor(() => expect(screen.getByText('wt-a')).toBeInTheDocument(), { timeout: 4000 })
    openRow()
    await waitFor(() => expect(screen.getByText(/Disk:\s*512\s*MB/)).toBeInTheDocument(), { timeout: 4000 })
    closeRow()
    openRow()
    await waitFor(() => expect(calls).toBe(2))
    // The second read has not answered: the first answer is still on screen,
    // with no loading skeleton beside it.
    expect(screen.getByText(/Disk:\s*512\s*MB/)).toBeInTheDocument()
    expect(document.querySelector('[data-slot="skeleton"]')).toBeNull()
    // Remove would send the last answer's file list, so it waits for the new one.
    expect(screen.getByRole('button', { name: /Remove/ })).toBeDisabled()
    gate!()
    await waitFor(() => expect(screen.getByText(/Disk:\s*640\s*MB/)).toBeInTheDocument(), { timeout: 4000 })
    expect(screen.getByRole('button', { name: /Remove/ })).toBeEnabled()
  })
})
