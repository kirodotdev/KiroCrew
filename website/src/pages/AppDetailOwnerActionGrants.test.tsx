/**
 * The "Allowed without asking" card: hidden while the app holds no standing grant, one row
 * per grant saying what it covers, when it ends and how many uses are left, and Revoke
 * ending that grant and reading the list again. It makes no grant.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getOwnerActionGrants: vi.fn(),
  revokeOwnerActionGrant: vi.fn(),
}))
vi.mock('../api/client', () => ({ api }))

import AppDetailOwnerActionGrants from './AppDetailOwnerActionGrants'
import { i18nT } from '../i18n/t'

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

const GRANT = {
  id: 'g_1', app: 'fleet', kind: 'host.attach', scope: { destination: '*.lab.example' },
  uses_left: 3, created_at: 1, expires_at: 1_900_000_000,
}

beforeEach(() => {
  vi.resetAllMocks()
  api.revokeOwnerActionGrant.mockResolvedValue({ ok: true, revoked: 1 })
})

describe('AppDetailOwnerActionGrants', () => {
  it('shows nothing while the app holds no grant', async () => {
    api.getOwnerActionGrants.mockResolvedValue({ grants: [] })
    const { container } = render(wrap(<AppDetailOwnerActionGrants appName="fleet" />))
    await waitFor(() => expect(api.getOwnerActionGrants).toHaveBeenCalledWith('fleet'))
    expect(container.textContent).toBe('')
  })

  it('lists each grant and revokes one', async () => {
    api.getOwnerActionGrants.mockResolvedValueOnce({ grants: [GRANT] }).mockResolvedValue({ grants: [] })
    render(wrap(<AppDetailOwnerActionGrants appName="fleet" />))
    expect(await screen.findByText(i18nT('pages.appDetailPage.owner_grant_attach', { glob: '*.lab.example' }))).toBeInTheDocument()
    expect(screen.getByTestId('owner-action-grants')).toHaveTextContent(i18nT('pages.appDetailPage.owner_grant_uses', { n: '3' }))
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.appDetailPage.owner_grant_revoke') }))
    await waitFor(() => expect(api.revokeOwnerActionGrant).toHaveBeenCalledWith('g_1'))
    await waitFor(() => expect(screen.queryByTestId('owner-action-grants')).toBeNull())
  })

  it('lists a grant of an app that declares no owner actions, and hides only its failed read', async () => {
    api.getOwnerActionGrants.mockResolvedValueOnce({ grants: [GRANT] })
    const { unmount } = render(wrap(<AppDetailOwnerActionGrants appName="fleet" declared={false} />))
    expect(await screen.findByTestId('owner-action-grants')).toBeInTheDocument()
    unmount()
    api.getOwnerActionGrants.mockRejectedValue(new Error('down'))
    const { container } = render(wrap(<AppDetailOwnerActionGrants appName="fleet" declared={false} />))
    await waitFor(() => expect(api.getOwnerActionGrants).toHaveBeenCalledTimes(2))
    expect(container.textContent).toBe('')
  })

  it('hands a failed revoke to the agent from its notice', async () => {
    api.getOwnerActionGrants.mockResolvedValue({ grants: [GRANT] })
    api.revokeOwnerActionGrant.mockRejectedValue(new Error('Revoke unavailable'))
    render(wrap(<AppDetailOwnerActionGrants appName="fleet" />))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.appDetailPage.owner_grant_revoke') }))
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('Revoke unavailable')
    expect(notice).toHaveTextContent(i18nT('components.askAgent.ask_the_agent'))
  })
})
