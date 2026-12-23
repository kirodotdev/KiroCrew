import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { server } from '../../../integration/mocks/server'
import { ThemeProvider } from '../../hooks/useTheme'
import { createTestStore } from '../../test/helpers'
import { portalApi } from '../api'
import { CloudSandboxes } from './CloudSandboxes'
import type { Pool, PoolCloud, PoolCloudAnswer } from '../types'

const NOW = 1_800_000_000
const ADMIN = { id: 'm1', email: 'ada@example.com', name: 'Ada', role: 'admin', status: 'active', provider: 'local', groups: [] }
const POOL = {
  id: 'p-1', name: 'Sandboxes', runners_online: 0, capacity: 0, in_use: 0, free: 0, waiting: 0, held: 0,
  typical_wait_seconds: null, targets: [], hold: { minutes: 60, max_minutes: 480, per_person: 3 }, requires: {},
  aux: { enabled: true, per_person: 2 },
  settings: { autoscale: { min: 0, max: 4, spare: 0, slots_per_runner: 1 } },
} as unknown as Pool

const SAVED: PoolCloud = {
  provider: 'e2b', template: 'kirocrew-runner', api_url: 'https://api.e2b.app', sandbox_domain: '', connect_to: '',
  cpu_count: 0, memory_mb: 0, max_lifetime_minutes: 60, suspend_days: 3, suspend_per_person: 3, snapshot_days: 14, enabled: true, key_set: true, key_hint: '…1234',
  updated_at: NOW,
  status: {
    checked_at: NOW, error: null, running: 1, booting: 0, wanted: 1, suspended: 2, started: 2, stopped: 1,
    recent_stops: [{ sandbox: 'sbx1', reason: 'lease_ended', at: NOW - 60 }],
  },
}

function answer(cloud: PoolCloud | null): PoolCloudAnswer {
  return { cloud }
}

function renderCloud(onEdit: () => void = () => {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <Provider store={createTestStore()}>
        <ThemeProvider>
          <MemoryRouter>
            <CloudSandboxes pool={POOL} onEdit={onEdit} />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

describe('a pool\'s cloud sandboxes', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW * 1000)
    portalApi.rememberCsrf('')
    server.use(http.get('*/api/v1/me', () => HttpResponse.json({ ...ADMIN, csrf: 'c1' })))
  })
  afterEach(() => { vi.useRealTimers() })

  it('names the service, its key by its last characters, what runs and what is suspended', async () => {
    server.use(http.get('*/api/v1/admin/pools/p-1/cloud', () => HttpResponse.json(answer({ ...SAVED, api_url: 'http://api.space.example.test:8080' }))))
    const onEdit = vi.fn()
    renderCloud(onEdit)
    const summary = await screen.findByTestId('pool-cloud-summary')
    expect(summary).toHaveTextContent('api.space.example.test:8080')
    expect(summary).toHaveTextContent('Key …1234')
    expect(summary).toHaveTextContent('2 suspended')
    expect(screen.getByTestId('pool-cloud-stops')).toHaveTextContent('lease ended')
    fireEvent.click(screen.getByTestId('pool-cloud-edit'))
    expect(onEdit).toHaveBeenCalledOnce()
  })

  it('switches it off with every other setting as it was, and no key', async () => {
    let sent: Record<string, unknown> | null = null
    const space: PoolCloud = { ...SAVED, api_url: 'http://api.space.example.test:8080', sandbox_domain: 'space.example.test:8090', connect_to: '127.0.0.1' }
    server.use(
      http.get('*/api/v1/admin/pools/p-1/cloud', () => HttpResponse.json(answer(space))),
      http.put('*/api/v1/admin/pools/p-1/cloud', async ({ request }) => {
        sent = await request.json() as Record<string, unknown>
        return HttpResponse.json(answer({ ...space, enabled: false }))
      }),
    )
    renderCloud()
    fireEvent.click(await screen.findByRole('switch', { name: 'Start sandboxes on demand' }))
    await waitFor(() => expect(sent).not.toBeNull())
    const { key_set: _set, key_hint: _hint, updated_at: _at, status: _status, ...settings } = space
    expect(sent).toEqual({ ...settings, enabled: false })
  })

  it('confirms a removal in place', async () => {
    let removed = false
    server.use(
      http.get('*/api/v1/admin/pools/p-1/cloud', () => HttpResponse.json(answer(removed ? null : SAVED))),
      http.delete('*/api/v1/admin/pools/p-1/cloud', () => { removed = true; return new HttpResponse(null, { status: 204 }) }),
    )
    renderCloud()
    fireEvent.click(await screen.findByTestId('pool-cloud-remove'))
    fireEvent.click(screen.getByTestId('pool-cloud-remove-yes'))
    await waitFor(() => expect(removed).toBe(true))
    await waitFor(() => expect(screen.queryByTestId('pool-cloud-card')).toBeNull())
  })
})
