import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { server } from '../../integration/mocks/server'
import { ThemeProvider } from '../hooks/useTheme'
import { createTestStore } from '../test/helpers'
import { portalApi } from './api'
import { PortalApp } from './PortalApp'
import { seedGatewayReads } from './queryClient'
import { factsLabel, leaseTitle, waitingReason } from './pools/poolModel'
import type { MetricsSnapshot, Pool, RunnerLease, ServerInfo } from './types'

const NOW = 1_800_000_000
const INFO: ServerInfo = {
  api_version: 1, product_name: 'Acme Crews',
  public_url: 'https://crews.example.com', providers: [], dev_login: false, local_login: true,
  setup_required: false,
}
const ADA = { id: 'm1', email: 'ada@example.com', name: 'Ada Lovelace', role: 'admin', status: 'active', provider: 'local', groups: [] }
const BOB = { ...ADA, id: 'm2', name: 'Bob', email: 'bob@example.com', role: 'member' }

const MAC = { arch: 'arm64', os: 'macos', os_version: '15' }

function pool(overrides: Partial<Pool> = {}): Pool {
  return {
    id: 'p-mac', name: 'Mac builders', runners_online: 1, capacity: 2, in_use: 1, free: 1, waiting: 0, held: 1,
    typical_wait_seconds: 12, targets: [{ label: 'arm64 · macOS 15', facts: MAC, runners: 1, free: 1 }],
    hold: { minutes: 60, max_minutes: 480, per_person: 3 }, requires: {}, aux: { enabled: true, per_person: 2 },
    ...overrides,
  }
}

function lease(overrides: Partial<RunnerLease> = {}): RunnerLease {
  return {
    id: 'l-1', kind: 'aux', label: 'Borrowed by a chat 1a2b', pool_id: 'p-mac', pool_name: 'Mac builders',
    runner_id: 'r-1', runner_name: 'mini-1', runner_facts: MAC, state: 'held', detail: '', hold_minutes: 60,
    hold_until: NOW + 1800, requested_at: NOW - 600, started_at: NOW - 590, ended_at: null, end_reason: null,
    parked_until: null, ...overrides,
  }
}

function renderPortal(route: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  seedGatewayReads(client)
  return render(
    <QueryClientProvider client={client}>
      <Provider store={createTestStore()}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[route]}>
            <PortalApp />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

describe('runner pools in the portal', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW * 1000)
    portalApi.rememberCsrf('')
    server.use(http.get('*/api/v1/info', () => HttpResponse.json({ server: INFO })))
  })
  afterEach(() => { vi.useRealTimers() })

  it('reads facts the way the server labels a pool target', () => {
    expect(factsLabel(MAC)).toBe('arm64 · macOS 15')
    expect(factsLabel({ arch: 'x86_64', os: 'linux', gpu: 2 })).toBe('x86_64 · Linux · GPU: 2')
    expect(factsLabel(null)).toBe('')
  })

  it('names a lease by its label, or by its kind when it has none a person can read', () => {
    expect(leaseTitle({ kind: 'workspace', label: 'Session Plan the launch' })).toBe('Session Plan the launch')
    expect(leaseTitle({ kind: 'workspace', label: '' })).toBe('Chat workspace')
    expect(leaseTitle({ kind: 'aux', label: 'Borrowed by a chat 33f2f27104.0a1b2c3d' })).toBe('Borrowed runner')
  })

  it('says why a lease waits, by pool name, and keeps any other detail as it came', () => {
    const names = new Map([['p-mac', 'Mac minis'], ['p-linux', 'Linux builders']])
    expect(waitingReason('p-mac: full, p-linux: person_cap', names))
      .toBe("Mac minis is full. You're using your share of Linux builders.")
    expect(waitingReason('p-gone: spill', names)).toBe('p-gone is busy.')
    expect(waitingReason('the runner went away', names)).toBe('the runner went away')
  })

  it('shows a member the machines they can borrow and resumes a kept runner', async () => {
    let resumed = ''
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: BOB, csrf: 'c' })),
      http.get('*/api/v1/compute', () => HttpResponse.json({ choices: [pool()] })),
      http.get('*/api/v1/leases', () => HttpResponse.json({ leases: [lease()] })),
      http.post('*/api/v1/leases/:id/resume', ({ params }) => {
        resumed = String(params.id)
        return HttpResponse.json({ lease: lease({ state: 'active' }) })
      }),
    )
    const view = renderPortal('/')
    expect(await screen.findByTestId('pool-cell')).toHaveTextContent('Mac builders')
    expect(screen.getByTestId('pool-target')).toHaveTextContent('arm64 · macOS 15')
    const row = await screen.findByTestId('lease-row')
    expect(row).toHaveTextContent('Borrowed by a chat 1a2b')
    expect(within(row).getByTestId('lease-state')).toHaveTextContent('Kept')
    expect(row).toHaveTextContent('Mac builders · arm64 · macOS 15 · mini-1')
    // Members see Home in the rail, never the admin pages.
    expect(document.querySelector('[data-onboarding-nav="home"]')).not.toBeNull()
    expect(document.querySelector('[data-onboarding-nav="pools"]')).toBeNull()
    fireEvent.click(within(row).getByTestId('lease-resume'))
    await waitFor(() => expect(resumed).toBe('l-1'))
    view.unmount()
  })

  it('says so when a member holds no runner', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: BOB, csrf: 'c' })),
      http.get('*/api/v1/compute', () => HttpResponse.json({ choices: [pool({ targets: [], free: 0, runners_online: 0 })] })),
      http.get('*/api/v1/leases', () => HttpResponse.json({ leases: [] })),
    )
    const view = renderPortal('/')
    expect(await screen.findByTestId('no-leases')).toBeVisible()
    expect(await screen.findByText('No runners online.')).toBeVisible()
    view.unmount()
  })

  it('lists pools for an administrator with runners, demand and tokens, and drains a runner', async () => {
    let drained = ''
    let patched: unknown = null
    const admin = pool({
      settings: {
        isolation: 'container', strategy: 'least_loaded', spill_at: 100, requires: {},
        hold: { minutes: 60, max_minutes: 480, per_person: 3 }, idle_minutes: 30, per_person: 0,
        autoscale: { min: 1, max: 8, spare: 1, slots_per_runner: 2 }, snapshots: { enabled: false, retention_days: 14 },
        aux: { enabled: true, per_person: 2 }, everyone: true,
      },
      runners: [{
        id: 'r-1', name: 'mini-1', labels: [], capacity: 2, status: 'active', info: {}, created_at: NOW - 9000,
        last_seen_at: NOW - 5, load: 1, online: true, pool_id: 'p-mac', facts: MAC, draining: false,
        ephemeral: false, rotated_at: null,
      }],
      demand: { active: 0, held: 1, waiting: 0, online_runners: 1, desired_slots: 2, desired_runners: 1, protected_runners: ['r-1'] },
    })
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [admin] })),
      http.get('*/api/v1/admin/runners', () => HttpResponse.json({ runners: [] })),
      http.get('*/api/v1/admin/pools/:id/tokens', () => HttpResponse.json({ tokens: [{
        id: 'pt-1', pool_id: 'p-mac', kind: 'enroll', name: 'Mac minis', labels: [], created_at: NOW - 100,
        expires_at: NOW + 86400, revoked_at: null, last_used_at: null, uses: 1, live: true,
      }] })),
      http.post('*/api/v1/admin/runners/:id/drain', ({ params }) => {
        drained = String(params.id)
        return new HttpResponse(null, { status: 204 })
      }),
      http.patch('*/api/v1/admin/pools/:id', async ({ request }) => {
        patched = await request.json()
        return HttpResponse.json({ pool: admin })
      }),
    )
    const view = renderPortal('/admin/runners#pools')
    // `#pools` lands on the Runners page, whose pools sit below its static runners.
    expect(await screen.findByTestId('runners-page')).toBeVisible()
    const panel = await screen.findByTestId('pool-panel')
    expect(panel).toHaveTextContent('Autoscaled 1–8')
    expect(within(panel).getByTestId('pool-runner')).toHaveTextContent('mini-1')
    expect(await within(panel).findByTestId('pool-token')).toHaveTextContent('Mac minis')
    fireEvent.click(within(panel).getByTestId('pool-runner-drain'))
    await waitFor(() => expect(drained).toBe('r-1'))
    // What a lease's end does on its runner is switched in place: both on by default.
    const cleanup = within(panel).getByTestId('pool-cleanup')
    const retire = within(cleanup).getByRole('switch', { name: 'Replace the runner with a fresh one' })
    expect(within(cleanup).getByRole('switch', { name: 'Purge its containers and volumes' })).toBeChecked()
    expect(retire).toBeChecked()
    fireEvent.click(retire)
    await waitFor(() => expect(patched).toMatchObject({ settings: { cleanup: { purge: true, retire_runners: false } } }))
    view.unmount()
  })

  it('offers the desktops pool no way to add runners or delete it', async () => {
    const desktops = pool({ id: 'p-desk', name: 'Desktops', desktop: true, runners: [], settings: {
      isolation: 'process', strategy: 'least_loaded', spill_at: 100, requires: {},
      hold: { minutes: 60, max_minutes: 480, per_person: 3 }, idle_minutes: 30, per_person: 0,
      autoscale: { min: 0, max: 0, spare: 0, slots_per_runner: 2 }, snapshots: { enabled: false, retention_days: 14 },
      aux: { enabled: true, per_person: 2 }, everyone: true,
    } })
    const linux = { ...desktops, id: 'p-linux', name: 'Linux builders', desktop: false }
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [desktops, linux] })),
      http.get('*/api/v1/admin/runners', () => HttpResponse.json({ runners: [] })),
      http.get('*/api/v1/admin/pools/:id/tokens', () => HttpResponse.json({ tokens: [] })),
    )
    const view = renderPortal('/admin/runners')
    const panels = await screen.findAllByTestId('pool-panel')
    const desk = panels.find(p => within(p).queryByText('Desktops'))!
    const other = panels.find(p => within(p).queryByText('Linux builders'))!
    expect(within(desk).queryByTestId('pool-add-runners')).toBeNull()
    expect(within(desk).queryByTestId('pool-delete')).toBeNull()
    expect(within(other).getByTestId('pool-add-runners')).toBeInTheDocument()
    expect(within(other).getByTestId('pool-delete')).toBeInTheDocument()
    view.unmount()
  })

  it('shows waits per pool and the failure counters on Monitoring', async () => {
    const metrics: MetricsSnapshot = {
      pools: [{
        id: 'p-mac', name: 'Mac builders', leases: { waiting: 2 }, waiting: 2, oldest_wait_seconds: 95,
        runners: { online: 1, busy: 1, draining: 0, offline: 1 }, capacity_slots: 2, used_slots: 2,
        desired_runners: 2, wait_p50_seconds: 4, wait_p95_seconds: 40, waits_last_hour: 9,
      }],
      snapshot_stored_bytes: 2048,
      counters: [
        { name: 'pcs_runners_lost_total', pool_id: 'p-mac', label: '', value: 3 },
        { name: 'pcs_lease_wait_seconds_bucket', pool_id: 'p-mac', label: '1', value: 7 },
      ],
      at: NOW,
    }
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/metrics', () => HttpResponse.json({ metrics })),
      http.get('*/api/v1/admin/metrics-tokens', () => HttpResponse.json({ tokens: [] })),
    )
    const view = renderPortal('/admin/monitoring')
    const row = await screen.findByTestId('metrics-pool')
    expect(row).toHaveTextContent('Mac builders')
    expect(row).toHaveTextContent('1 of 2 online')
    const counters = screen.getByTestId('metrics-counters')
    expect(counters).toHaveTextContent('Runners lost3')
    // Histogram rows are for scrapers, not a counter tile.
    expect(counters).not.toHaveTextContent('bucket')
    expect(await screen.findByText(/\/metrics refuses every request/)).toBeVisible()
    view.unmount()
  })
})
