import { describe, it, expect, vi, beforeEach } from 'vitest'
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

  it('says no throttling and lists every limit at 0 when nothing moved', async () => {
    system = { ...BASE, net_limits: QUIET }
    renderNetwork()
    await waitFor(() => {
      // "since <first reading's time>", not "since the gateway started": the
      // baseline is the first metrics request, which is all the probe can know.
      expect(screen.getByTestId('net-limits-status').textContent).toMatch(/^No throttling since \S.*\d.*\.$/)
    }, { timeout: 8000 })
    const headers = [...screen.getByTestId('net-limits').querySelectorAll('thead th')].map((h) => h.textContent)
    expect(headers[1]).toBe('Last 10 s')
    expect(headers[2]).toMatch(/^Since \S*\d/)
    expect(screen.getByText('EC2 network limits (eth0)')).toBeTruthy()
    for (const label of ['Inbound bandwidth', 'Outbound bandwidth', 'Packets per second', 'Tracked connections', 'Metadata / DNS / NTP']) {
      expect(screen.getByText(label)).toBeTruthy()
    }
    expect(screen.getByText('Connections available')).toBeTruthy()
  })

  it('names the limit being hit right now', async () => {
    system = { ...BASE, net_limits: { ...QUIET, pps_delta: 42, pps_since_start: 120 } }
    renderNetwork()
    await waitFor(() => {
      const status = screen.getByTestId('net-limits-status')
      expect(status.textContent).toContain('Throttling now')
      expect(status.textContent).toContain('Packets per second')
      expect(status.className).toContain('text-danger')
    }, { timeout: 8000 })
    const cells = screen.getByTestId('net-limit-pps').querySelectorAll('td')
    expect([...cells].map((c) => c.textContent)).toEqual(['42', '120'])
    expect(cells[0].className).toContain('whitespace-nowrap')
    expect(cells[0].className).toContain('text-danger')
    // Large counters stay one value per cell, one line.
    expect(screen.getByTestId('net-limits').querySelector('table')).toBeTruthy()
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

  it('reports earlier throttling once the current sample is clean', async () => {
    system = { ...BASE, net_limits: { ...QUIET, bw_out_since_start: 7 } }
    renderNetwork()
    await waitFor(() => {
      const status = screen.getByTestId('net-limits-status')
      expect(status.textContent).toContain('Throttled earlier')
      expect(status.textContent).toContain('Outbound bandwidth')
      expect(status.className).toContain('text-warn')
    }, { timeout: 8000 })
  })
})
