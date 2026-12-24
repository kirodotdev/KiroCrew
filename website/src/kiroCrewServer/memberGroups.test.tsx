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
import type { MemberGroup, ServerInfo } from './types'

const NOW = 1_800_000_000
const INFO: ServerInfo = {
  api_version: 1, product_name: 'Acme Crews',
  public_url: 'https://crews.example.com', providers: [], dev_login: false, local_login: true,
  setup_required: false,
}
const ADA = { id: 'm1', email: 'ada@example.com', name: 'Ada Lovelace', role: 'admin', status: 'active', provider: 'local', groups: [], local_groups: [] }
const BOB = { ...ADA, id: 'm2', name: 'Bob', email: 'bob@example.com', role: 'member', provider: 'okta', groups: ['eng'], local_groups: ['Design'] }
const DESIGN: MemberGroup = { id: 'mg-1', name: 'Design', key: 'local:Design', members: [{ id: 'm2', name: 'Bob', email: 'bob@example.com' }] }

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

describe('groups kept on the server', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW * 1000)
    portalApi.rememberCsrf('')
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ server: INFO })),
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/admin/members', () => HttpResponse.json({ members: [ADA, BOB] })),
    )
  })
  afterEach(() => { vi.useRealTimers() })

  it('lists a group with its people and shows both kinds of group on a member', async () => {
    server.use(http.get('*/api/v1/admin/groups', () => HttpResponse.json({ groups: [DESIGN] })))
    renderPortal('/admin/members')
    const row = await screen.findByTestId('member-group-row')
    expect(row).toHaveTextContent('Design')
    expect(row).toHaveTextContent('People: 1 · Bob')
    const bob = (await screen.findAllByTestId('member-row')).find(r => r.textContent?.includes('Bob'))
    expect(bob).toHaveTextContent('eng, Design')
  })

  it('makes a group from the people an admin ticks', async () => {
    let sent: unknown = null
    let groups: MemberGroup[] = []
    server.use(
      http.get('*/api/v1/admin/groups', () => HttpResponse.json({ groups })),
      http.post('*/api/v1/admin/groups', async ({ request }) => {
        sent = await request.json()
        groups = [{ id: 'mg-2', name: 'Launch', key: 'local:Launch', members: [{ id: 'm2', name: 'Bob', email: 'bob@example.com' }] }]
        return HttpResponse.json({ group: groups[0] }, { status: 201 })
      }),
    )
    renderPortal('/admin/members')
    fireEvent.click(await screen.findByTestId('member-group-add'))
    const dialog = await screen.findByTestId('member-group-dialog')
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: ' Launch ' } })
    const bob = within(dialog).getByText('Bob').closest('label') as HTMLElement
    fireEvent.click(within(bob).getByRole('checkbox'))
    fireEvent.click(screen.getByTestId('member-group-save'))
    await waitFor(() => expect(sent).toEqual({ name: 'Launch', members: ['m2'] }))
    expect(await screen.findByTestId('member-group-row')).toHaveTextContent('Launch')
  })
})
