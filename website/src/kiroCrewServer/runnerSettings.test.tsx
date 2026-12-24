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
import type { Pool, Runner, ServerInfo } from './types'

const NOW = 1_800_000_000
const INFO: ServerInfo = {
  api_version: 1, product_name: 'Acme Crews',
  public_url: 'https://crews.example.com', providers: [], dev_login: false, local_login: true,
  setup_required: false,
}
const PLACEHOLDERS = { registration: '<REGISTRATION_TOKEN>', enrollment: '<ENROLLMENT_TOKEN>', scale: '<SCALE_TOKEN>' }
function templates(pool = 'p-REPLACE-WITH-POOL-ID') {
  return {
    placeholders: PLACEHOLDERS,
    targets: [
      { id: 'static-docker', kind: 'static', platform: 'docker', tool: 'docker', tokens: ['registration'], files: [],
        command: "docker run -d --name kirocrew-runner kirocrew-runner --token '<REGISTRATION_TOKEN>'" },
      { id: 'static-compose', kind: 'static', platform: 'docker', tool: 'compose', tokens: ['registration'],
        command: 'RUNNER_TOKEN=<REGISTRATION_TOKEN> docker compose up -d', files: [{ path: 'compose.yaml', content: 'services:\n  runner: {}\n' }] },
      { id: 'pool-ecs-cloudformation', kind: 'pool', platform: 'ecs', tool: 'cloudformation', tokens: ['enrollment', 'scale'],
        command: 'aws cloudformation deploy EnrollmentToken=<ENROLLMENT_TOKEN> ScaleToken=<SCALE_TOKEN>',
        files: [{ path: 'runner-pool.yaml', content: `PoolId: ${pool}\n` }] },
      { id: 'pool-eks-helm', kind: 'pool', platform: 'kubernetes', tool: 'helm', tokens: ['enrollment', 'scale'],
        command: 'helm install r ./kirocrew-runner-pool --set enrollmentToken=<ENROLLMENT_TOKEN> --set scaleToken=<SCALE_TOKEN>',
        files: [{ path: 'kirocrew-runner-pool/Chart.yaml', content: 'name: x\n' }, { path: 'kirocrew-runner-pool/values.yaml', content: `poolId: ${pool}\n` }] },
    ],
  }
}
const ADA = { id: 'm1', email: 'ada@example.com', name: 'Ada Lovelace', role: 'admin', status: 'active', provider: 'local', groups: [] }

function runner(overrides: Partial<Runner> = {}): Runner {
  return {
    id: 'r-1', name: 'this-pc', labels: [], capacity: 2, status: 'active', info: {}, created_at: NOW - 9000,
    last_seen_at: NOW - 5, load: 1, online: true, pool_id: 'p-static', pool_name: 'Static runners',
    facts: { arch: 'x86_64', os: 'linux', cpu: 8, memory_gb: 32 }, draining: false, ephemeral: false, settings: {},
    isolations: { supported: ['container', 'container_nested'], offered: ['container'], chosen: false, nested: 'podman' },
    recommended_capacity: 7, leases: [], ...overrides,
  }
}

function pool(overrides: Partial<Pool> = {}): Pool {
  return {
    id: 'p-mac', name: 'Mac builders', runners_online: 0, capacity: 0, in_use: 0, free: 0, waiting: 0, held: 0,
    typical_wait_seconds: null, targets: [], hold: { minutes: 60, max_minutes: 480, per_person: 3 }, requires: {},
    aux: { enabled: true, per_person: 2 }, runners: [], ...overrides,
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

describe('runner settings in the portal', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW * 1000)
    portalApi.rememberCsrf('')
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ server: INFO })),
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/admin/deploy-templates', ({ request }) =>
        HttpResponse.json(templates(new URL(request.url).searchParams.get('pool') || undefined))),
    )
  })
  afterEach(() => { vi.useRealTimers() })

  it('lists static runners above the pools, without the static pool as a pool', async () => {
    server.use(
      http.get('*/api/v1/admin/runners', () => HttpResponse.json({ runners: [runner(), runner({ id: 'r-2', name: 'mini-1', pool_id: 'p-mac' })] })),
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [pool({ id: 'p-static', name: 'Static runners', static: true }), pool()] })),
      http.get('*/api/v1/admin/pools/:id/tokens', () => HttpResponse.json({ tokens: [] })),
    )
    const view = renderPortal('/admin/runners')
    const statics = await screen.findByTestId('static-runners')
    expect(within(statics).getAllByTestId('runner-row')).toHaveLength(1)
    expect(statics).toHaveTextContent('this-pc')
    expect(statics).toHaveTextContent('Container')
    const panels = await screen.findAllByTestId('pool-panel')
    expect(panels).toHaveLength(1)
    expect(panels[0]).toHaveTextContent('Mac builders')
    // Adding runners is its own view: the templates are not under the lists.
    expect(screen.queryByTestId('deploy-pool')).toBeNull()
    fireEvent.click(screen.getByRole('radio', { name: 'Add runners' }))
    // The pool templates name the chosen pool.
    expect(await within(await screen.findByTestId('deploy-pool')).findByTestId('deploy-file')).toHaveTextContent('PoolId: p-mac')
    expect(screen.queryByTestId('static-runners')).toBeNull()
    // Pools live on this page now: the rail has no Pools entry.
    expect(document.querySelector('[data-onboarding-nav="pools"]')).toBeNull()
    view.unmount()
  })

  it('fills a minted registration token into the static runner examples', async () => {
    let body: unknown = null
    server.use(
      http.get('*/api/v1/admin/runners', () => HttpResponse.json({ runners: [] })),
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [] })),
      http.post('*/api/v1/admin/runners/registration-tokens', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json({
          token: 'pcreg_x', command: 'kirocrew server runner --server https://crews.example.com --token pcreg_x',
          docker_command: 'docker run -d --name kirocrew-runner kirocrew-runner --token pcreg_x', expires_at: NOW + 3600,
        }, { status: 201 })
      }),
    )
    const view = renderPortal('/admin/runners?view=deploy')
    const panel = await screen.findByTestId('register-runner')
    expect(await within(panel).findByTestId('deploy-command')).toHaveTextContent("--token '<REGISTRATION_TOKEN>'")
    // Labels are set on the runner after it registers, never here.
    expect(within(panel).queryByLabelText('Labels')).toBeNull()
    fireEvent.click(within(panel).getByTestId('create-registration'))
    await waitFor(() => expect(within(panel).getByTestId('deploy-command')).toHaveTextContent("--token 'pcreg_x'"))
    expect(body).toEqual({})
    fireEvent.click(within(panel).getByRole('radio', { name: 'Docker Compose' }))
    expect(within(panel).getByTestId('deploy-command')).toHaveTextContent('RUNNER_TOKEN=pcreg_x docker compose up -d')
    expect(within(panel).getByTestId('deploy-file')).toHaveTextContent('services:')
    view.unmount()
  })

  it('mints a pool\'s enrollment and scale tokens into its Helm install command', async () => {
    const kinds: string[] = []
    server.use(
      http.get('*/api/v1/admin/runners', () => HttpResponse.json({ runners: [] })),
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [pool({ id: 'p-static', name: 'Static runners', static: true }), pool()] })),
      http.get('*/api/v1/admin/pools/:id/tokens', () => HttpResponse.json({ tokens: [] })),
      http.post('*/api/v1/admin/pools/:id/tokens', async ({ request }) => {
        const { kind } = await request.json() as { kind: string }
        kinds.push(kind)
        return HttpResponse.json({
          secret: kind === 'enroll' ? 'pcs_pool_e' : 'pcs_scale_s',
          token: { id: `t-${kind}`, pool_id: 'p-mac', kind, name: '', labels: [], created_at: NOW, expires_at: NOW + 86400, revoked_at: null, last_used_at: null, uses: 0, live: true },
        }, { status: 201 })
      }),
    )
    const view = renderPortal('/admin/runners?view=deploy')
    const panel = await screen.findByTestId('deploy-pool')
    fireEvent.click(within(panel).getByRole('radio', { name: 'Kubernetes' }))
    expect(await within(panel).findByTestId('deploy-command')).toHaveTextContent('helm install')
    expect(within(panel).getByTestId('deploy-download-all')).toBeInTheDocument()
    fireEvent.click(within(panel).getByTestId('deploy-create-tokens'))
    await waitFor(() => expect(within(panel).getByTestId('deploy-command')).toHaveTextContent('enrollmentToken=pcs_pool_e --set scaleToken=pcs_scale_s'))
    expect(kinds).toEqual(['enroll', 'scale'])
    view.unmount()
  })

  it('labels a runner after it registered, beside the tags its facts give it', async () => {
    let change: unknown = null
    server.use(
      http.get('*/api/v1/admin/runners', () => HttpResponse.json({ runners: [runner({ id: 'r-2', name: 'mini-1', labels: ['team=ios'] })] })),
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [] })),
      http.get('*/api/v1/admin/runners/:id', () => HttpResponse.json({ runner: runner({ tags: ['os=linux', 'arch=x86_64'], pool_labels: ['signing'] }) })),
      http.patch('*/api/v1/admin/runners/:id', async ({ request }) => {
        change = await request.json()
        return HttpResponse.json({ runner: runner({ labels: ['team=ios', 'xcode'] }) })
      }),
    )
    const view = renderPortal('/admin/runners/r-1')
    const settings = await screen.findByTestId('runner-settings')
    const editor = within(settings).getByTestId('label-editor')
    expect(within(editor).getAllByTestId('runner-tag').map(t => t.textContent)).toEqual(['os=linux', 'arch=x86_64'])
    expect(within(editor).getByTestId('pool-label')).toHaveTextContent('signing')
    // A label claiming what the facts decide is refused.
    fireEvent.change(within(editor).getByLabelText('Labels'), { target: { value: 'os=macos' } })
    expect(within(editor).getByTestId('label-add')).toBeDisabled()
    fireEvent.change(within(editor).getByLabelText('Labels'), { target: { value: 'Xcode' } })
    fireEvent.click(within(editor).getByTestId('label-add'))
    // Labels used on other runners are one click away.
    fireEvent.click(await within(editor).findByRole('button', { name: 'team=ios' }))
    fireEvent.click(within(settings).getByTestId('runner-save'))
    await waitFor(() => expect(change).toEqual({ labels: ['team=ios', 'xcode'] }))
    view.unmount()
  })

  it('opens a runner, takes the recommended slots and offers it for nested containers', async () => {
    let change: unknown = null
    server.use(
      http.get('*/api/v1/admin/runners/:id', () => HttpResponse.json({ runner: runner() })),
      http.patch('*/api/v1/admin/runners/:id', async ({ request }) => {
        change = await request.json()
        return HttpResponse.json({ runner: runner({ capacity: 7, isolations: { supported: ['container', 'container_nested'], offered: ['container', 'container_nested'], chosen: true, nested: 'podman' } }) })
      }),
    )
    const view = renderPortal('/admin/runners/r-1')
    const settings = await screen.findByTestId('runner-settings')
    expect(screen.getByTestId('runner-page')).toHaveTextContent('this-pc')
    fireEvent.click(within(settings).getByTestId('runner-use-recommended'))
    expect(screen.getByLabelText('Slots')).toHaveValue(7)
    const isolations = within(settings).getByTestId('runner-isolations')
    // Process is not something this runner's agent can run.
    expect(within(isolations).getByRole('switch', { name: /Process/ })).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(within(isolations).getByRole('switch', { name: /Container with Docker/ }))
    fireEvent.click(within(settings).getByTestId('runner-save'))
    await waitFor(() => expect(change).toEqual({ capacity: 7, isolations: ['container', 'container_nested'] }))
    view.unmount()
  })
})
