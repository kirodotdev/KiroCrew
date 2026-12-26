/**
 * A read that failed leaves its list unknown, not empty. No block on the Hooks page
 * says "none" for a list it could not read: not with its failure notice open, and not
 * after the person closed it. Retry stays reachable either way.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'

let hooksFail = false
let kiroFail: 'none' | 'provider' | 'unsent' = 'none'

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      // The Bots roster the page names bots from.
      if (prop === 'members') return vi.fn(async () => ({ members: [] }))
      if (prop === 'hooks') {
        return vi.fn(async () => {
          if (hooksFail) throw new Error('gateway unreachable')
          return { hooks: [] }
        })
      }
      return vi.fn().mockResolvedValue({})
    },
  }),
}))

vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'acp',
    capabilities: { hooks: true },
    labels: { hooksSection: 'Provider hooks', configFile: '~/.kiro/agents/kirocrew.json' },
    fetchProviderHooks: async () => {
      if (kiroFail === 'provider') throw new Error('provider read failed')
      return {}
    },
    fetchUnsentProviderHooks: async () => {
      if (kiroFail === 'unsent') throw new Error('unsent read failed')
      return []
    },
  }),
}))

import HooksPage from '../pages/HooksPage'

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const noneConfigured = () => i18nT('pages.hooksPage.none_configured', { section: 'Provider hooks' })
const dismiss = () => i18nT('app.dismiss')
const retry = () => i18nT('pages.hooksPage.retry')

beforeEach(() => {
  hooksFail = false
  kiroFail = 'none'
})

describe('hooks page — a failed read is not an empty list', () => {
  it('the hooks list: no "No hooks yet" and no counts, before and after the notice closes', async () => {
    hooksFail = true
    renderPage()
    await screen.findByTestId('hooks-error')
    expect(screen.queryByText(i18nT('pages.hooksPage.no_hooks_yet'))).toBeNull()
    expect(screen.queryByText(i18nT('pages.hooksPage.total'))).toBeNull()
    fireEvent.click(screen.getAllByRole('button', { name: dismiss() })[0])
    await waitFor(() => expect(screen.queryByTestId('hooks-error')).toBeNull())
    expect(screen.queryByText(i18nT('pages.hooksPage.no_hooks_yet'))).toBeNull()
    expect(screen.getAllByRole('button', { name: retry() }).length).toBeGreaterThan(0)
  })

  it('the provider hooks: no "none configured", before and after the notice closes', async () => {
    kiroFail = 'provider'
    renderPage()
    await screen.findByText(i18nT('pages.hooksPage.failed_to_load', { section: 'Provider hooks' }))
    expect(screen.queryByText(noneConfigured())).toBeNull()
    fireEvent.click(screen.getAllByRole('button', { name: dismiss() })[0])
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
    expect(screen.queryByText(noneConfigured())).toBeNull()
    expect(screen.getByRole('button', { name: retry() })).toBeTruthy()
  })

  it('the unsent hooks: no "none configured", before and after the notice closes', async () => {
    kiroFail = 'unsent'
    renderPage()
    await screen.findByText(i18nT('pages.hooksPage.failed_to_load_unsent'))
    expect(screen.queryByText(noneConfigured())).toBeNull()
    fireEvent.click(screen.getAllByRole('button', { name: dismiss() })[0])
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
    expect(screen.queryByText(noneConfigured())).toBeNull()
    expect(screen.getByRole('button', { name: retry() })).toBeTruthy()
  })

  it('a list that read fine still says it is empty', async () => {
    renderPage()
    expect(await screen.findByText(i18nT('pages.hooksPage.no_hooks_yet'))).toBeTruthy()
    expect(await screen.findByText(noneConfigured())).toBeTruthy()
  })
})
