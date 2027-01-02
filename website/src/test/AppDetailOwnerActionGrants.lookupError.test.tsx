import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import AppDetailOwnerActionGrants from '../pages/AppDetailOwnerActionGrants'

afterEach(() => { vi.restoreAllMocks() })

it.each([false, true])('shows a failed grant read (cached grant: %s)', async cached => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  if (cached) {
    client.setQueryData(['owner-action-grants', 'fleet'], { grants: [{
      id: 'g_1', app: 'fleet', kind: 'host.attach', scope: { destination: '*.lab' },
      created_at: 1, expires_at: 1_900_000_000, uses_left: null,
    }] })
  }
  vi.spyOn(api, 'getOwnerActionGrants').mockRejectedValue(new Error('Grant lookup unavailable'))
  render(<QueryClientProvider client={client}><AppDetailOwnerActionGrants appName="fleet" /></QueryClientProvider>)

  const notice = await screen.findByRole(cached ? 'status' : 'alert')
  expect(notice).toHaveTextContent('Grant lookup unavailable')
  expect(notice).toHaveTextContent(i18nT('pages.appDetailPage.owner_grants_failed'))
  const revoke = screen.queryByRole('button', { name: i18nT('pages.appDetailPage.owner_grant_revoke') })
  if (cached) expect(revoke).toBeEnabled()
  else expect(revoke).not.toBeInTheDocument()
})
