import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { createRef, type MutableRefObject } from 'react'
import { renderWithProviders } from './helpers'
import PerformanceTab from '../pages/system/PerformanceTab'
import type { PlaneState } from '../pages/SystemPage'

globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as typeof ResizeObserver

const BASE = {
  cpu_pct: 40, mem_used_gb: 8, mem_total_gb: 16, mem_free_gb: 8,
  disk_total_gb: 500, disk_free_gb: 250, net_rx_kbs: 10, net_tx_kbs: 5,
  hostname: 'build-host', os: 'linux', python: '3.12.4', cwd: '/srv/crew',
  arch: 'x86_64', cpu_count: 8, load_1m: 1, load_5m: 1, load_15m: 1,
  proc_cpu_pct: 1, proc_mem_mb: 200, thread_count: 10, ip: '10.0.0.5',
  mcp_total: 2,
}

const QUIET = {
  iface: 'eth0', window_s: 10, since_epoch: 1_798_400_000,
  bw_in_delta: 0, bw_in_since_start: 0, bw_out_delta: 0, bw_out_since_start: 0,
  pps_delta: 0, pps_since_start: 0, conntrack_delta: 0, conntrack_since_start: 0,
  linklocal_delta: 0, linklocal_since_start: 0, conntrack_available: 547252,
}

let system: Record<string, unknown> = BASE

vi.mock('../api/client', () => ({
  api: { system: () => Promise.resolve(system) },
}))

function renderNetwork() {
  const ref = createRef<PlaneState>() as MutableRefObject<PlaneState>
  ref.current = { performance: { selected: 'network' } } as unknown as PlaneState
  renderWithProviders(<PerformanceTab planeStateRef={ref} />)
}

describe('Performance › Network: EC2 network limits', () => {
  beforeEach(() => {
    system = BASE
  })

  it('shows nothing extra on a host without ENA counters', async () => {
    renderNetwork()
    // The IP shows in the subtitle and the stats grid; either means the frame rendered.
    await waitFor(() => expect(screen.getAllByText('10.0.0.5').length).toBeGreaterThan(0), { timeout: 8000 })
    expect(screen.queryByTestId('net-limits')).toBeNull()
  })

  it('lists every limit at 0, uncoloured, when nothing moved', async () => {
    system = { ...BASE, net_limits: QUIET }
    renderNetwork()
    await waitFor(() => expect(screen.getByTestId('net-limits')).toBeTruthy(), { timeout: 8000 })
    const headers = [...screen.getByTestId('net-limits').querySelectorAll('thead th')].map((h) => h.textContent)
    expect(headers[0]).toBe('Last 10 s')
    // "Since <first reading's time>", not "since the gateway started": the
    // baseline is the first metrics request, which is all the probe can know.
    expect(headers[1]).toMatch(/^Since \S.*\d/)
    expect(screen.getByText('EC2 network limits (eth0)')).toBeTruthy()
    for (const label of ['Inbound bandwidth', 'Outbound bandwidth', 'Packets per second', 'Tracked connections', 'Metadata / DNS / NTP']) {
      expect(screen.getByText(label)).toBeTruthy()
    }
    for (const key of ['bw_in', 'bw_out', 'pps', 'conntrack', 'linklocal']) {
      const cells = [...screen.getByTestId(`net-limit-${key}`).querySelectorAll('td')]
      expect(cells.map((c) => c.textContent)).toEqual(['0', '0'])
      for (const cell of cells) expect(cell.className).not.toMatch(/text-(danger|warn)/)
    }
    expect(screen.getByText('Connections available')).toBeTruthy()
  })

  it('marks the limit hit over the interval the server measured', async () => {
    system = { ...BASE, net_limits: { ...QUIET, pps_delta: 42, pps_since_start: 120 } }
    renderNetwork()
    await waitFor(() => expect(screen.getByTestId('net-limit-pps')).toBeTruthy(), { timeout: 8000 })
    expect(screen.getByTestId('net-limit-pps').querySelector('th')?.textContent).toBe('Packets per second')
    const cells = screen.getByTestId('net-limit-pps').querySelectorAll('td')
    expect([...cells].map((c) => c.textContent)).toEqual(['42', '120'])
    expect(cells[0].className).toContain('whitespace-nowrap')
    expect(cells[0].className).toContain('text-danger')
    expect(cells[1].className).toContain('text-warn')
    // Large counters stay one value per cell, one line.
    expect(screen.getByTestId('net-limits').querySelector('table')).toBeTruthy()
  })

  it('after a polling gap the column names the longer interval', async () => {
    // Only the topbar polled for a minute: the reading compares against a
    // sample 60 s old, so the column must not claim the last 10 s.
    system = { ...BASE, net_limits: { ...QUIET, window_s: 60, pps_delta: 42, pps_since_start: 42 } }
    renderNetwork()
    await waitFor(() => expect(screen.getByTestId('net-limits')).toBeTruthy(), { timeout: 8000 })
    const headers = [...screen.getByTestId('net-limits').querySelectorAll('thead th')].map((h) => h.textContent)
    expect(headers[0]).toBe('Last 60 s')
  })

  it('shows the date of a first reading that was not today', async () => {
    // Only Date is faked, so waitFor's own timers still run.
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-06-15T12:00:00'))
    onTestFinished(() => vi.useRealTimers())
    const now = Date.now()
    system = { ...BASE, net_limits: { ...QUIET, since_epoch: (now - 2 * 86_400_000) / 1000 } }
    renderNetwork()
    await waitFor(() => expect(screen.getByTestId('net-limits')).toBeTruthy(), { timeout: 8000 })
    const twoDaysAgo = new Date(now - 2 * 86_400_000)
    const headers = [...screen.getByTestId('net-limits').querySelectorAll('thead th')].map((h) => h.textContent ?? '')
    expect(headers[1]).toContain(String(twoDaysAgo.getDate()))
    expect(headers[1]).toContain(String(twoDaysAgo.getFullYear()))

    system = { ...BASE, net_limits: { ...QUIET, since_epoch: now / 1000 } }
    renderNetwork()
    await waitFor(() => expect(screen.getAllByTestId('net-limits').length).toBe(2), { timeout: 8000 })
    const today = [...screen.getAllByTestId('net-limits')[1].querySelectorAll('thead th')].map((h) => h.textContent ?? '')
    expect(today[1]).not.toContain(String(new Date(now).getFullYear()))
  })

  it('keeps the table inside the panel on a narrow pane', async () => {
    system = { ...BASE, net_limits: { ...QUIET, pps_delta: 1_234_567, pps_since_start: 987_654_321 } }
    renderNetwork()
    await waitFor(() => expect(screen.getByTestId('net-limits-table')).toBeTruthy(), { timeout: 8000 })
    // Overflow scrolls inside the table's own box instead of leaving the panel;
    // labels and headers may wrap, the numbers do not.
    expect(screen.getByTestId('net-limits-table').className).toContain('overflow-x-auto')
    const row = screen.getByTestId('net-limit-pps')
    expect(row.querySelector('th')?.className).toContain('break-words')
    expect(row.querySelector('th')?.className).not.toContain('whitespace-nowrap')
    for (const th of screen.getByTestId('net-limits').querySelectorAll('thead th')) {
      expect(th.className).not.toContain('whitespace-nowrap')
    }
  })

  it('shows a multi-gigabit upload in MB/s, not a seven-digit kB/s', async () => {
    // 1,490,128 KiB/s is about 12.2 Gbit/s, what an m7i.2xlarge bursts to.
    system = { ...BASE, net_rx_kbs: 15, net_tx_kbs: 1_490_128, net_limits: QUIET }
    renderNetwork()
    await waitFor(() => expect(screen.getByText('Upload')).toBeTruthy(), { timeout: 8000 })
    const upload = screen.getByText('Upload').nextElementSibling?.textContent ?? ''
    expect(upload).toMatch(/MB\/s/)
    expect(upload.replace(/\D/g, '')).toBe('15259') // 1,525.9 MB/s
    expect(screen.getByText('Download').nextElementSibling?.textContent).toMatch(/kB\/s/)
  })

  it('marks only the total once the current sample is clean', async () => {
    system = { ...BASE, net_limits: { ...QUIET, bw_out_since_start: 7 } }
    renderNetwork()
    await waitFor(() => expect(screen.getByTestId('net-limit-bw_out')).toBeTruthy(), { timeout: 8000 })
    const cells = screen.getByTestId('net-limit-bw_out').querySelectorAll('td')
    expect([...cells].map((c) => c.textContent)).toEqual(['0', '7'])
    expect(cells[0].className).not.toMatch(/text-(danger|warn)/)
    expect(cells[1].className).toContain('text-warn')
  })
})
