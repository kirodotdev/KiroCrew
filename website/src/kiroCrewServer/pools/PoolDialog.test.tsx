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
import type { Pool, PoolCloud, PoolTokenKind } from '../types'
import { PoolDialog } from './PoolDialog'

const NOW = 1_800_000_000
const POOL = {
  id: 'p-new', name: 'Boxes', runners_online: 0, capacity: 0, in_use: 0, free: 0, waiting: 0, held: 0,
  typical_wait_seconds: null, targets: [], hold: { minutes: 60, max_minutes: 480, per_person: 3 }, requires: {},
  aux: { enabled: true, per_person: 2 },
  settings: {
    everyone: true, labels: [], hold: { minutes: 60, max_minutes: 480, per_person: 3 },
    autoscale: { min: 0, max: 4, spare: 0, slots_per_runner: 1 },
  },
} as unknown as Pool
const CLOUD: PoolCloud = {
  provider: 'e2b', template: 'kirocrew-runner', api_url: 'https://api.e2b.app', sandbox_domain: '', connect_to: '',
  cpu_count: 0, memory_mb: 0, max_lifetime_minutes: 60, suspend_days: 3, suspend_per_person: 3, snapshot_days: 14,
  enabled: true, key_set: true, key_hint: '…1234', updated_at: NOW,
  status: { checked_at: NOW + 1, error: null, running: 0, booting: 0, wanted: 0, suspended: 0, started: 0, stopped: 0, recent_stops: [] },
}

/** A server that records every write, in order, as `METHOD path-tail`. */
function recorder(cloud: PoolCloud | null = null) {
  const calls: { call: string; body: Record<string, unknown> | null }[] = []
  let saved = cloud
  let refuse = false
  const log = async (call: string, request?: Request) => { calls.push({ call, body: request ? await request.json() as Record<string, unknown> : null }) }
  server.use(
    http.get('*/api/v1/me', () => HttpResponse.json({ member: { id: 'm1', email: 'ada@example.com', name: 'Ada', role: 'admin', status: 'active', provider: 'local', groups: [] }, csrf: 'c1' })),
    http.get('*/api/v1/info', () => HttpResponse.json({ server: { api_version: 1, product_name: 'Acme', public_url: 'https://crews.example.com', providers: [], dev_login: false, local_login: true, setup_required: false } })),
    http.get('*/api/v1/admin/deploy-templates', () => HttpResponse.json({
      placeholders: { registration: '<R>', enrollment: '<E>', scale: '<S>' },
      targets: [{
        id: 'sandbox-e2b', kind: 'sandbox', platform: 'e2b', tool: 'e2b', tokens: [], files: [{ path: 'e2b.Dockerfile', content: 'FROM x\n' }],
        command: 'export E2B_API_KEY=... E2B_API_URL=https://api.e2b.app E2B_DOMAIN=e2b.app\npython build_template.py',
      }],
    })),
    http.post('*/api/v1/admin/pools', async ({ request }) => { await log('create', request); return HttpResponse.json({ pool: POOL }, { status: 201 }) }),
    http.patch('*/api/v1/admin/pools/:id', async ({ request }) => { await log('update', request); return HttpResponse.json({ pool: POOL }) }),
    http.delete('*/api/v1/admin/pools/:id', async () => { await log('delete'); return new HttpResponse(null, { status: 204 }) }),
    http.get('*/api/v1/admin/pools/:id/cloud', () => HttpResponse.json({ cloud: saved })),
    http.put('*/api/v1/admin/pools/:id/cloud', async ({ request }) => {
      await log('cloud', request)
      if (refuse) return HttpResponse.json({ error: { code: 'invalid_cloud', message: 'api_url: must be https://' } }, { status: 400 })
      saved = CLOUD
      return HttpResponse.json({ cloud: saved })
    }),
    http.delete('*/api/v1/admin/pools/:id/cloud', async () => { await log('cloud-delete'); saved = null; return new HttpResponse(null, { status: 204 }) }),
    http.post('*/api/v1/admin/compute-groups', async ({ request }) => { await log('group', request); return HttpResponse.json({ group: { id: 'g-1', name: 'Boxes' } }, { status: 201 }) }),
    http.post('*/api/v1/admin/pools/:id/tokens', async ({ request }) => {
      const { kind } = await request.clone().json() as { kind: PoolTokenKind }
      await log(`token-${kind}`, request)
      return HttpResponse.json({
        token: { id: `pt-${kind}`, pool_id: 'p-new', kind, name: '', labels: [], created_at: NOW, expires_at: NOW + 60, revoked_at: null, last_used_at: null, uses: 0, live: true },
        secret: 's', ...(kind === 'enroll' ? { command: 'kirocrew server runner --token s' } : { scale_url: 'https://crews.example.com/scale' }),
      }, { status: 201 })
    }),
  )
  return { calls, names: () => calls.map(c => c.call), body: (call: string) => calls.find(c => c.call === call)?.body, refuse: (on: boolean) => { refuse = on } }
}

function renderDialog(pool: Pool | null = null) {
  const onClose = vi.fn()
  const onSaved = vi.fn()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <Provider store={createTestStore()}>
        <ThemeProvider>
          <MemoryRouter><PoolDialog open pool={pool} onClose={onClose} onSaved={onSaved} /></MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { onClose, onSaved }
}

const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
const pick = (name: string) => fireEvent.click(screen.getByRole('radio', { name }))

describe('the pool dialog', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW * 1000)
    portalApi.rememberCsrf('')
  })
  afterEach(() => { vi.useRealTimers() })

  it('makes an E2B pool whole: the pool, its service and its entry for chats, then says it connected', async () => {
    const api = recorder()
    const { onSaved } = renderDialog()
    type('Name', 'Boxes')
    pick('E2B compatible')
    expect(screen.getByTestId('pool-save')).toBeDisabled()
    type('API key', 'e2b_secret_1234')
    type('Template', 'kirocrew-runner')
    fireEvent.click(screen.getByTestId('pool-save'))
    expect(await screen.findByTestId('pool-connection-ok')).toHaveTextContent('Everyone can now pick “Boxes” in “Run this chat on”')
    expect(api.names()).toEqual(['create', 'cloud', 'group'])
    expect(api.body('create')).toMatchObject({ name: 'Boxes', settings: { autoscale: { min: 0, max: 4 } } })
    expect(api.body('cloud')).toMatchObject({ provider: 'e2b', template: 'kirocrew-runner', api_key: 'e2b_secret_1234', api_url: 'https://api.e2b.app', enabled: true })
    expect(api.body('group')).toMatchObject({ name: 'Boxes', all_pools: false, pools: ['p-new'], split: false, everyone: true })
    fireEvent.click(screen.getByTestId('pool-done'))
    expect(onSaved).toHaveBeenCalledOnce()
  })

  it('takes a SPACE by its address, and puts that address into the build command', async () => {
    const api = recorder()
    renderDialog()
    type('Name', 'Boxes')
    pick('E2B compatible')
    expect(screen.queryByLabelText('Connect to')).toBeNull()
    type('API key', 'e2b_secret_1234')
    type('Template', 'kirocrew-runner')
    type('API address', 'http://api.space.corp.test:8080')
    type('Connect to', '127.0.0.1')
    const command = await screen.findByTestId('deploy-command')
    expect(command.textContent).toBe('export E2B_API_KEY=... E2B_API_URL=http://api.space.corp.test:8080 E2B_DOMAIN=space.corp.test\npython build_template.py')
    fireEvent.click(screen.getByRole('switch', { name: 'Let everyone pick it in “Run this chat on”' }))
    fireEvent.click(screen.getByTestId('pool-save'))
    expect(await screen.findByTestId('pool-connection-ok')).toBeInTheDocument()
    expect(api.names()).toEqual(['create', 'cloud'])
    expect(api.body('cloud')).toMatchObject({ provider: 'e2b', api_url: 'http://api.space.corp.test:8080', connect_to: '127.0.0.1' })
  })

  it('goes on from the pool it made when the service is refused, and discards it on Cancel', async () => {
    const api = recorder()
    api.refuse(true)
    const { onClose } = renderDialog()
    type('Name', 'Boxes')
    pick('E2B compatible')
    type('API key', 'e2b_secret_1234')
    type('Template', 'kirocrew-runner')
    fireEvent.click(screen.getByTestId('pool-save'))
    expect(await screen.findByText(/must be https/)).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('pool-save'))
    await waitFor(() => expect(api.names()).toEqual(['create', 'cloud', 'update', 'cloud']))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(api.names()).toContain('delete'))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('shows the enroll command for machines of one\'s own, and the scale address too for an autoscaler', async () => {
    const api = recorder()
    renderDialog()
    type('Name', 'Boxes')
    pick('An autoscaler')
    fireEvent.click(screen.getByTestId('pool-save'))
    expect(await screen.findByTestId('runner-cli-command')).toHaveTextContent('kirocrew server runner')
    expect(screen.getByText('https://crews.example.com/scale')).toBeInTheDocument()
    expect(api.names()).toEqual(['create', 'token-enroll', 'token-scale'])
  })

  it('opens an E2B pool on its settings, keeps its key, and warns before its sandboxes go', async () => {
    const api = recorder(CLOUD)
    const { onSaved } = renderDialog(POOL)
    expect(await screen.findByLabelText('Template')).toHaveValue('kirocrew-runner')
    expect(screen.getByRole('radio', { name: 'E2B compatible' })).toBeChecked()
    type('Template', 'other')
    fireEvent.click(screen.getByTestId('pool-save'))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.body('cloud')).toMatchObject({ template: 'other' })
    expect(api.body('cloud')).not.toHaveProperty('api_key')
    pick('Your own machines')
    expect(screen.getByTestId('pool-source-warning')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('pool-save'))
    await waitFor(() => expect(api.names()).toEqual(['update', 'cloud', 'update', 'cloud-delete']))
  })
})
