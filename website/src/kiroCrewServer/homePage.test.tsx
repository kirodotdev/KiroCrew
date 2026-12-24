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
import type { ApiToken, Pool, RunnerLease, ServerInfo, SharedFolder } from './types'

const NOW = 1_800_000_000
const INFO: ServerInfo = {
  api_version: 1, product_name: 'Acme Crews',
  public_url: 'https://crews.example.com', providers: [], dev_login: false, local_login: true,
  setup_required: false,
}
const ADA = { id: 'm1', email: 'ada@example.com', name: 'Ada Lovelace', role: 'admin', status: 'active', provider: 'local', groups: [] }
const BOB = { ...ADA, id: 'm2', name: 'Bob', email: 'bob@example.com', role: 'member' }

const DESKTOP: ApiToken = { id: 't-1', name: 'Kiro Crew on bob-pc', created_at: NOW - 86_400, expires_at: null, last_used_at: NOW - 60, source: 'connect', platform: 'windows' }
const SCRIPT: ApiToken = { id: 't-2', name: 'ci', created_at: NOW - 86_400, expires_at: null, last_used_at: null, source: 'key', platform: null }

const POOL: Pool = {
  id: 'p-1', name: 'Linux builders', runners_online: 2, capacity: 4, in_use: 1, free: 3, waiting: 0, held: 0,
  typical_wait_seconds: 5, targets: [{ label: 'x86_64 · Linux', facts: { arch: 'x86_64', os: 'linux' }, runners: 2, free: 3 }],
  hold: { minutes: 60, max_minutes: 480, per_person: 3 }, requires: {},
}

const FOLDER_LEASE: RunnerLease = {
  id: 'l-9', kind: 'workspace', label: 'Folder fd-1', pool_id: 'p-1', pool_name: 'Linux builders', runner_id: 'r-1',
  runner_name: 'box-1', runner_facts: { arch: 'x86_64', os: 'linux' }, state: 'active', detail: '', hold_minutes: 60,
  hold_until: null, requested_at: NOW - 600, started_at: NOW - 590, ended_at: null, end_reason: null, parked_until: null,
}

const FOLDER: SharedFolder = {
  id: 'fd-1', kind: 'folder', name: 'payments-api', owner: { id: 'm2', name: 'Bob' }, mine: true, pool_name: 'Linux builders',
  lease_id: 'l-9', lease_state: 'active', runner_name: 'box-1', updated_at: NOW - 60,
}

function renderPortal(route = '/') {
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

function serve({ member = BOB, tokens = [] as ApiToken[], leases = [] as RunnerLease[], folders = null as SharedFolder[] | null } = {}) {
  server.use(
    http.get('*/api/v1/me', () => HttpResponse.json({ member, csrf: 'c' })),
    http.get('*/api/v1/compute', () => HttpResponse.json({ choices: [POOL] })),
    http.get('*/api/v1/leases', () => HttpResponse.json({ leases })),
    http.get('*/api/v1/me/tokens', () => HttpResponse.json({ tokens })),
    http.get('*/api/v1/folders', () => (folders === null
      ? HttpResponse.json({ error: { code: 'not_found', message: '' } }, { status: 404 })
      : HttpResponse.json({ folders }))),
  )
}

describe('the portal home page', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW * 1000)
    portalApi.rememberCsrf('')
    server.use(http.get('*/api/v1/info', () => HttpResponse.json({ server: INFO })))
  })
  afterEach(() => { vi.useRealTimers() })

  it('asks a person with no connected desktop to connect one, with this server\'s address', async () => {
    serve({ tokens: [SCRIPT] })
    const view = renderPortal()
    const panel = await screen.findByTestId('home-connect')
    expect(panel).toHaveTextContent('Connect your desktop')
    expect(panel).toHaveTextContent('In Settings › Session Environments › Kiro Crew Server, choose Connect a server')
    expect(within(panel).getByTestId('connect-preview')).toHaveTextContent('https://crews.example.com')
    expect(screen.getByTestId('address-chip')).toHaveTextContent('crews.example.com')
    // A token made by hand is not a desktop.
    expect(screen.queryByTestId('home-desktops')).toBeNull()
    view.unmount()
  })

  it('lists connected desktops instead, and disconnects one after asking', async () => {
    let revoked = ''
    serve({ tokens: [DESKTOP, SCRIPT] })
    server.use(http.delete('*/api/v1/me/tokens/:id', ({ params }) => {
      revoked = String(params.id)
      return new HttpResponse(null, { status: 204 })
    }))
    const view = renderPortal()
    const row = await screen.findByTestId('desktop-row')
    expect(row).toHaveTextContent('Kiro Crew on bob-pc')
    expect(row).toHaveTextContent('Windows')
    expect(screen.getAllByTestId('desktop-row')).toHaveLength(1)
    expect(screen.queryByTestId('home-connect')).toBeNull()
    fireEvent.click(within(row).getByTestId('desktop-disconnect'))
    fireEvent.click(await screen.findByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(revoked).toBe('t-1'))
    // Connect another brings the steps back, and they can be put away.
    fireEvent.click(screen.getByTestId('connect-another'))
    expect(await screen.findByTestId('home-connect')).toBeVisible()
    view.unmount()
  })

  it('leaves shared folders out on a server without them, and names a folder\'s runner by the folder', async () => {
    serve({ tokens: [DESKTOP], leases: [FOLDER_LEASE] })
    const view = renderPortal()
    expect(await screen.findByTestId('lease-row')).toHaveTextContent('Folder fd-1')
    expect(screen.queryByTestId('home-folders')).toBeNull()
    view.unmount()

    serve({ tokens: [DESKTOP], leases: [FOLDER_LEASE], folders: [FOLDER] })
    const again = renderPortal()
    expect(await screen.findByTestId('folder-row')).toHaveTextContent('payments-api')
    expect(screen.getByTestId('folder-row')).toHaveTextContent('Yours · Linux builders · In use')
    await waitFor(() => expect(screen.getByTestId('lease-row')).toHaveTextContent('payments-api'))
    expect(screen.queryByTestId('home-sessions')).toBeNull()
    again.unmount()
  })

  it('lists a shared session apart from shared folders, on Running for you too', async () => {
    const lease = { ...FOLDER_LEASE, id: 'l-8', label: 'Session Plan the launch' }
    const session: SharedFolder = { ...FOLDER, id: 'fd-2', kind: 'session', name: 'Plan the launch', lease_id: 'l-8' }
    serve({ tokens: [DESKTOP], leases: [lease], folders: [FOLDER, session] })
    const view = renderPortal()
    const sessions = await screen.findByTestId('home-sessions')
    expect(sessions).toHaveTextContent('Shared sessions')
    expect(sessions).toHaveTextContent('Plan the launch')
    expect(sessions).not.toHaveTextContent('payments-api')
    const folders = screen.getByTestId('home-folders')
    expect(folders).toHaveTextContent('Shared folders')
    expect(folders).not.toHaveTextContent('Plan the launch')
    expect(within(await screen.findByTestId('lease-row')).getByTestId('shared-session-icon')).toBeInTheDocument()
    view.unmount()
  })

  it('says once that nothing is shared', async () => {
    serve({ tokens: [DESKTOP], folders: [] })
    const view = renderPortal()
    expect(await screen.findByTestId('nothing-shared')).toHaveTextContent('Nothing is shared yet.')
    expect(screen.queryByTestId('home-sessions')).toBeNull()
    expect(screen.queryByTestId('home-folders')).toBeNull()
    view.unmount()
  })

  it('shows the machines a person can use as one strip', async () => {
    serve({ tokens: [DESKTOP] })
    const view = renderPortal()
    const cell = await screen.findByTestId('pool-cell')
    expect(cell).toHaveTextContent('Linux builders')
    expect(within(cell).getByTestId('pool-free')).toHaveTextContent('3')
    expect(within(cell).queryByTestId('pool-wait')).toBeNull()
    view.unmount()
  })

  it('gives an administrator one line on the server, and a member none', async () => {
    serve({ member: ADA, tokens: [DESKTOP] })
    server.use(
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [{ ...POOL, static: true, waiting: 2 }] })),
      http.get('*/api/v1/admin/members', () => HttpResponse.json({ members: [ADA, BOB, { ...BOB, id: 'm3', status: 'disabled' }] })),
      http.get('*/api/v1/admin/runners', () => HttpResponse.json({ runners: [] })),
      http.get('*/api/v1/setup', () => HttpResponse.json({ setup: {} })),
    )
    const view = renderPortal()
    const line = await screen.findByTestId('home-server-line')
    await waitFor(() => expect(within(line).getByTestId('server-runners')).toHaveTextContent('2'))
    expect(within(line).getByTestId('server-waiting')).toHaveTextContent('2')
    await waitFor(() => expect(within(line).getByTestId('server-members')).toHaveTextContent('2'))
    view.unmount()

    serve({ tokens: [DESKTOP] })
    const member = renderPortal()
    await screen.findByTestId('home-page')
    expect(screen.queryByTestId('home-server-line')).toBeNull()
    member.unmount()
  })
})
