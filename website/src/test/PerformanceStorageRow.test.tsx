import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createRef, type MutableRefObject } from 'react'
import { renderWithProviders } from './helpers'
import PerformanceTab from '../pages/system/PerformanceTab'
import type { PlaneState } from '../pages/SystemPage'
import { fmtBytes } from '../i18n/format'
import type { SessionInventoryList, SessionStorageBatch, SessionStorageReport } from '../types'

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as typeof ResizeObserver

const SYSTEM = {
  cpu_pct: 10, mem_used_gb: 8, mem_total_gb: 16, mem_free_gb: 8, disk_total_gb: 500, disk_free_gb: 250,
  net_rx_kbs: 10, net_tx_kbs: 5, hostname: 'test', os: 'linux', python: '3.12', cwd: '/tmp', arch: 'x86_64',
  cpu_count: 8, load_1m: 1, load_5m: 1, load_15m: 1, proc_cpu_pct: 1, proc_mem_mb: 200, thread_count: 10,
  ip: '127.0.0.1', mcp_total: 2,
}

const ROWS = [
  { uid: 'dashboard_chat-70', title: 'Refactor the ACP adapter', origin: 'dashboard · chat-70', bytes: 3_810_000_000, mtime: 1752480000, active: false, live: false, background: false },
  { uid: 'dashboard_chat-52', title: 'Sydney property platform', origin: 'dashboard · chat-52', bytes: 536_000_000, mtime: 1751500000, active: false, live: false, background: false },
]

/** The gateway's store. The screen's actions change it the way the real routes do. */
const store = { sessions: 0, total: 0, reclaimable: 0, trashed: [] as string[], batches: [] as SessionStorageBatch[] }
/** How many times the Disk row's report was read. */
let reportReads = 0

function report(): SessionStorageReport {
  reportReads += 1
  return {
    total_bytes: store.total, total_sessions: store.sessions,
    active_sessions: 0, active_bytes: 0,
    reclaimable_sessions: store.sessions, reclaimable_bytes: store.reclaimable,
    reclaim_blocked_reason: '', buckets: [],
    trash: { bytes: 0, still_on_disk: true, instant: true, batches: store.batches },
  }
}

function inventory(): SessionInventoryList {
  return {
    total_bytes: store.total, total_sessions: store.sessions, reclaimable_bytes: store.reclaimable,
    reclaim_blocked_reason: '',
    sessions: ROWS.filter(r => !store.trashed.includes(r.uid)),
    background: { sessions: 0, bytes: 0, listed: 0 },
    age_options: [],
    trash: { bytes: 0, still_on_disk: true, instant: true, batches: store.batches },
  }
}

vi.mock('../api/client', () => ({
  api: {
    system: () => Promise.resolve(SYSTEM),
    sessionStorage: () => Promise.resolve(report()),
    sessionInventory: () => Promise.resolve(inventory()),
    sessionInventoryDetail: () => Promise.resolve(null),
    sessionInventoryTrash: (uids: string[]) => {
      const bytes = ROWS.filter(r => uids.includes(r.uid)).reduce((n, r) => n + r.bytes, 0)
      store.sessions -= uids.length
      store.total -= bytes
      store.reclaimable -= bytes
      store.trashed.push(...uids)
      return Promise.resolve({ sessions: uids.length, bytes, batch_id: 'b2', refused: [] })
    },
    sessionStorageRestore: (batchId: string) => {
      const batch = store.batches.find(b => b.batch_id === batchId)!
      store.sessions += batch.sessions
      store.total += batch.bytes
      store.reclaimable += batch.bytes
      store.batches = store.batches.filter(b => b !== batch)
      return Promise.resolve({ restored: batch.sessions })
    },
    sessionStorageEmptyStatus: () => Promise.resolve({ job: null }),
  },
}))

/** The row's own text: its count and reclaimable line, then the store's total. */
function rowText(sessions: number, reclaimable: number, total: number): string {
  return `${sessions} sessions · ${fmtBytes(reclaimable)} reclaimable${fmtBytes(total)}`
}

/** Mounts the Disk pane and opens Session storage from its row. */
async function openStorageFromDisk() {
  const ref = createRef<PlaneState>() as MutableRefObject<PlaneState>
  ref.current = { performance: { selected: 'disk', history: [], lastSampleAt: 0 } }
  renderWithProviders(<PerformanceTab planeStateRef={ref} />)
  const row = await screen.findByRole('button', { name: /Session storage/ })
  await waitFor(() => expect(row.textContent).toContain(rowText(612, 24_100_000_000, 27_400_000_000)))
  await userEvent.click(row)
}

async function backToDisk() {
  await userEvent.click(screen.getByRole('button', { name: 'System · Performance › Disk' }))
  return screen.findByRole('button', { name: /Session storage/ })
}

// The row keeps its report for 60 s, so without a re-read after an action in the
// screen it opens, "Back to Disk" shows the store as it was before the action.
describe('Disk pane storage row after an action in Session storage', () => {
  beforeEach(() => {
    Object.assign(store, { sessions: 612, total: 27_400_000_000, reclaimable: 24_100_000_000, trashed: [], batches: [] })
    reportReads = 0
  })

  it('shows the store after a move to trash, not before it', async () => {
    await openStorageFromDisk()
    await screen.findByText('Refactor the ACP adapter')
    const boxes = screen.getAllByRole('checkbox')
    await userEvent.click(boxes[0])
    await userEvent.click(boxes[1])
    await userEvent.click(screen.getByRole('button', { name: 'Move to Trash' }))
    // The screen re-reads its own list after the move, so the rows leaving it
    // prove the action finished before Back is pressed.
    await waitFor(() => expect(screen.queryByText('Refactor the ACP adapter')).toBeNull())

    const row = await backToDisk()
    await waitFor(() => expect(row.textContent).toContain(rowText(610, 19_754_000_000, 23_054_000_000)))
    expect(reportReads).toBe(2)
  })

  it('shows the store after a restore, not before it', async () => {
    store.batches = [{ batch_id: 'b1', created_at: 1752480000, reason: 'manual', sessions: 3, bytes: 1_920_000_000 }]
    await openStorageFromDisk()
    await userEvent.click(await screen.findByRole('button', { name: 'Restore' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Restore' })).toBeNull())

    const row = await backToDisk()
    await waitFor(() => expect(row.textContent).toContain(rowText(615, 26_020_000_000, 29_320_000_000)))
    expect(reportReads).toBe(2)
  })

  it('keeps the cached report when the person only looked', async () => {
    await openStorageFromDisk()
    await screen.findByText('Refactor the ACP adapter')

    const row = await backToDisk()
    // The row is back with its cached report and its mount has run: no action
    // was taken, so the route that walks both stores is not asked again.
    expect(row.textContent).toContain(rowText(612, 24_100_000_000, 27_400_000_000))
    expect(reportReads).toBe(1)
  })
})
