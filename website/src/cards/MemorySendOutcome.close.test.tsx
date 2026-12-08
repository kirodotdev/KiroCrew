/**
 * Every notice under an applied send card's Details can be closed (Ray, 12-05):
 * a closed notice stays closed when Details is closed and opened again, which
 * reads the job again, and comes back only for a new failure. Reading again is
 * still how the person retries after closing.
 */
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { Card } from '../api/cards'

const jobs = vi.hoisted(() => ({ list: [] as Record<string, unknown>[] }))
vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { ...mod.api, memoryCopyJobs: vi.fn(async () => ({ jobs: jobs.list, epoch: 'e1' })) } }
})

import { api } from '../api/client'
import { MemorySendOutcome, resetClosedSendNotices } from './MemorySendOutcome'

// A reset drops the one-shot failures a test queued, so none reaches the next test.
beforeEach(() => {
  vi.mocked(api.memoryCopyJobs).mockReset().mockImplementation(async () => ({ jobs: jobs.list, epoch: 'e1' }))
})

afterEach(() => {
  cleanup()
  resetClosedSendNotices()
})

const card = {
  id: 'cc-close', slot_key: 'slot-A', kind: 'memory.send', revision: 2, status: 'applied', risk: 'normal',
  title: 'Send 4 memories to Headless Crew', changes: [],
  scope: { members: ['Headless Crew'], count: 1, only_this_member: true }, editable: [],
  params: { to: 'headless-crew', items: [] },
  plan: { apply: [], undo: [{ method: 'POST', path: '/api/memory/copy-jobs/undo', body: { store: 'member-hc', job_id: 'j1', run: 1, epoch: 'e1' } }] },
  created_at: 1_700_000_000, expires_at: 4_000_000_000_000,
} as unknown as Card

const job = (over: Record<string, unknown> = {}) => ({
  job_id: 'j1', run: 1, target_store: 'member-hc', source_store: 'member-slack', phase: 'done', state: 'done', reason: null,
  copied: 2, existing: 0, kept_own: 0, deleted: 0, failed: 0, ...over,
})

/** One opening of Details: a fresh mount, which reads the job again. */
const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } })
function open(qc = client()) {
  return render(<QueryClientProvider client={qc}><MemorySendOutcome card={card} /></QueryClientProvider>)
}
const closeIt = (testId: string) =>
  fireEvent.click(within(screen.getByTestId(testId)).getByRole('button', { name: 'Dismiss' }))

describe('closing a send outcome notice', () => {
  it('failed rows: closed stays closed on a re-open, and more failed rows show it again', async () => {
    jobs.list = [job({ failed: 1 })]
    const first = open()
    await screen.findByTestId('change-card-send-failed')
    closeIt('change-card-send-failed')
    expect(screen.queryByTestId('change-card-send-failed')).toBeNull()
    first.unmount()
    open()
    await screen.findByTestId('change-card-send-outcome')
    await waitFor(() => expect(api.memoryCopyJobs).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('change-card-send-failed')).toBeNull()
    cleanup()
    jobs.list = [job({ failed: 3 })]
    open()
    expect((await screen.findByTestId('change-card-send-failed')).textContent).toContain('3')
  })

  it('a stop reason: closed stays closed on a re-open', async () => {
    jobs.list = [job({ phase: 'ended', state: 'ended', reason: 'restored' })]
    const first = open()
    await screen.findByTestId('change-card-send-stopped')
    closeIt('change-card-send-stopped')
    expect(screen.queryByTestId('change-card-send-stopped')).toBeNull()
    first.unmount()
    open()
    await screen.findByTestId('change-card-send-outcome')
    expect(screen.queryByTestId('change-card-send-stopped')).toBeNull()
  })

  it('a failed read: closed stays closed while reads fail, re-opening still reads again, and it comes back after a read worked', async () => {
    vi.mocked(api.memoryCopyJobs).mockRejectedValueOnce(new Error('offline'))
    const first = open()
    await screen.findByTestId('change-card-send-read-error')
    closeIt('change-card-send-read-error')
    expect(screen.queryByTestId('change-card-send-read-error')).toBeNull()
    first.unmount()
    // The retry: opening Details again reads again, and that read fails too.
    vi.mocked(api.memoryCopyJobs).mockRejectedValueOnce(new Error('offline'))
    const second = open()
    await waitFor(() => expect(api.memoryCopyJobs).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('change-card-send-read-error')).toBeNull()
    second.unmount()
    jobs.list = [job()]
    const third = open()
    await screen.findByTestId('change-card-send-outcome')
    third.unmount()
    vi.mocked(api.memoryCopyJobs).mockRejectedValueOnce(new Error('offline'))
    open()
    await screen.findByTestId('change-card-send-read-error')
  })
})
