import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it } from 'vitest'
import { server } from '../../integration/mocks/server'
import { ThemeProvider } from '../hooks/useTheme'
import { createTestStore } from '../test/helpers'
import { portalApi } from './api'
import { PortalApp } from './PortalApp'
import { SIGN_IN_MARKED_DONE_KEY } from './pages/SetupChecklist'
import { seedGatewayReads } from './queryClient'
import type { ServerInfo } from './types'

const INFO: ServerInfo = {
  api_version: 1, product_name: 'Acme Crews',
  public_url: 'https://crews.example.com', providers: [{ id: 'okta', name: 'Okta' }],
  dev_login: false, local_login: true, setup_required: false,
}
const ADA = { id: 'm1', email: 'ada@example.com', name: 'Ada Lovelace', role: 'admin', status: 'active', provider: 'local', groups: [] }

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

describe('the portal', () => {
  beforeEach(() => {
    portalApi.rememberCsrf('')
    server.use(http.get('*/api/v1/info', () => HttpResponse.json({ server: INFO })))
  })

  it('paints no organization colour, even from a server that still sends one', async () => {
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ server: { ...INFO, accent_color: '#1a7f37' } })),
      http.get('*/api/v1/me', () => HttpResponse.json({ error: { code: 'unauthorized', message: '' } }, { status: 401 })),
    )
    const view = renderPortal('/')
    expect(await screen.findByRole('button', { name: 'Continue with Okta' })).toBeVisible()
    expect(document.documentElement.style.getPropertyValue('--accent')).toBe('')
    view.unmount()
  })

  it('shows sign-in with each provider and the password form to a visitor', async () => {
    server.use(http.get('*/api/v1/me', () => HttpResponse.json({ error: { code: 'unauthorized', message: '' } }, { status: 401 })))
    const view = renderPortal('/')
    expect(await screen.findByRole('button', { name: 'Continue with Okta' })).toBeVisible()
    expect(document.querySelector('input[type="password"]')).not.toBeNull()
    view.unmount()
  })

  it('shows first-boot setup while the server has no administrator', async () => {
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ server: { ...INFO, setup_required: true } })),
      http.get('*/api/v1/setup', () => HttpResponse.json({ setup: { required: true, code_required: true, password_min_length: 12 } })),
    )
    const view = renderPortal('/')
    expect(await screen.findByText('Setup code')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Create administrator' })).toBeVisible()
    view.unmount()
  })




  it('greets a set-password link by the person\'s name, not their username', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ error: { code: 'unauthorized', message: '' } }, { status: 401 })),
      http.post('*/auth/password/link', () => HttpResponse.json({ username: 'sam', name: 'Sam Rivera', email: 'sam@acme.example' })),
    )
    const view = renderPortal('/set-password#token=t-1')
    expect(await screen.findByText('Hi, Sam Rivera')).toBeVisible()
    expect(screen.queryByText('Hi, sam')).toBeNull()
    view.unmount()
  })

  it('lands a member on Home, inside the shell', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: { ...ADA, role: 'member' }, csrf: 'c' })),
      http.get('*/api/v1/compute', () => HttpResponse.json({ choices: [] })),
      http.get('*/api/v1/leases', () => HttpResponse.json({ leases: [] })),
      http.get('*/api/v1/me/tokens', () => HttpResponse.json({ tokens: [] })),
      http.get('*/api/v1/me/harness-sign-ins', () => HttpResponse.json({ harnesses: [], suggested: {} })),
      http.get('*/api/v1/folders', () => HttpResponse.json({ error: { code: 'not_found', message: '' } }, { status: 404 })),
    )
    const view = renderPortal('/')
    expect(await screen.findByTestId('home-page')).toBeVisible()
    expect(screen.queryByTestId('setup-checklist')).toBeNull()
    view.unmount()
  })

  it('walks a new administrator to the next setup step instead of saying all set', async () => {
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ server: { ...INFO, providers: [] } })),
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/compute', () => HttpResponse.json({ choices: [] })),
      http.get('*/api/v1/leases', () => HttpResponse.json({ leases: [] })),
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [] })),
      http.get('*/api/v1/admin/members', () => HttpResponse.json({ members: [ADA] })),
    )
    const view = renderPortal('/')
    const card = await screen.findByTestId('setup-checklist')
    expect(card).toHaveTextContent('0 of 3 steps done')
    expect(screen.getByTestId('setup-step-sign-in')).toHaveAttribute('data-done', 'false')
    expect(screen.getByTestId('setup-step-pool')).toHaveAttribute('data-done', 'false')
    expect(screen.getByTestId('setup-step-runner')).toHaveAttribute('data-done', 'false')
    expect(screen.getByTestId('setup-go-sign-in')).toHaveTextContent('Set up sign-in')
    expect(screen.getByText('Administration')).toBeVisible()
    expect(screen.queryByText("You're all set")).toBeNull()
    view.unmount()
  })

  it('ticks the sign-in step once the server has a second member', async () => {
    const SAM = { ...ADA, id: 'm2', email: 'sam@example.com', name: 'Sam Rivera', role: 'member' }
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ server: { ...INFO, providers: [] } })),
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/compute', () => HttpResponse.json({ choices: [] })),
      http.get('*/api/v1/leases', () => HttpResponse.json({ leases: [] })),
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [] })),
      http.get('*/api/v1/admin/members', () => HttpResponse.json({ members: [ADA, SAM] })),
    )
    const view = renderPortal('/')
    expect(await screen.findByTestId('setup-checklist')).toHaveTextContent('1 of 3 steps done')
    expect(screen.getByTestId('setup-step-sign-in')).toHaveAttribute('data-done', 'true')
    expect(screen.queryByTestId('setup-mark-done-sign-in')).toBeNull()
    view.unmount()
  })

  it('lets an administrator mark the sign-in step done, and remembers it', async () => {
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ server: { ...INFO, providers: [] } })),
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/compute', () => HttpResponse.json({ choices: [] })),
      http.get('*/api/v1/leases', () => HttpResponse.json({ leases: [] })),
      http.get('*/api/v1/admin/pools', () => HttpResponse.json({ pools: [] })),
      http.get('*/api/v1/admin/members', () => HttpResponse.json({ members: [ADA] })),
    )
    try {
      const view = renderPortal('/')
      expect(await screen.findByTestId('setup-checklist')).toHaveTextContent('0 of 3 steps done')
      expect(screen.queryByTestId('setup-mark-done-pool')).toBeNull()
      fireEvent.click(screen.getByTestId('setup-mark-done-sign-in'))
      await waitFor(() => expect(screen.getByTestId('setup-step-sign-in')).toHaveAttribute('data-done', 'true'))
      expect(screen.getByTestId('setup-checklist')).toHaveTextContent('1 of 3 steps done')
      view.unmount()

      const again = renderPortal('/')
      expect(await screen.findByTestId('setup-checklist')).toHaveTextContent('1 of 3 steps done')
      again.unmount()
    } finally {
      localStorage.removeItem(SIGN_IN_MARKED_DONE_KEY)
    }
  })

  it('lists only API tokens on the Keys page', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/me/tokens', () => HttpResponse.json({ tokens: [] })),
    )
    const view = renderPortal('/keys')
    expect(await screen.findByTestId('new-token')).toBeVisible()
    expect(screen.queryByPlaceholderText('Paste your Kiro API key')).toBeNull()
    view.unmount()
  })


  it('reads the audit log as sentences with names, filtered by who and what', async () => {
    const seen: string[] = []
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/admin/members', () => HttpResponse.json({ members: [ADA] })),
      http.get('*/api/v1/admin/audit', ({ request }) => {
        seen.push(new URL(request.url).search)
        return HttpResponse.json({
          entries: [{ id: 1, at: 1_700_000_000, actor: 'm1', actor_label: 'Ada Lovelace', action: 'pool.create', target: 'p1', detail: null }],
          next_cursor: null,
          labels: { p1: 'Build farm' },
        })
      }),
    )
    const view = renderPortal('/admin/audit')
    const row = await screen.findByTestId('audit-row')
    expect(row).toHaveTextContent('Ada Lovelace created a runner pool · Build farm')
    expect(seen[0]).not.toContain('actor=')
    view.unmount()
  })

  it('hides the administration pages from a member', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: { ...ADA, role: 'member' }, csrf: 'c' })),
    )
    const view = renderPortal('/admin/members')
    expect(await screen.findByText('Nothing here')).toBeVisible()
    expect(screen.queryByText('Administration')).toBeNull()
    expect(screen.queryByText('Members')).toBeNull()
    view.unmount()
  })

})
