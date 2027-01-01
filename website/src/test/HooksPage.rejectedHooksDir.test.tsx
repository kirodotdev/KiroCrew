/**
 * `agent.kiro_hooks_dir` names a folder the gateway does not read hooks from. The
 * provider-hooks card says so, with the reason, and a rescan reads it again.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { RejectedHooksDir } from '../providers/types'

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'members') return vi.fn(async () => ({ members: [] }))
      if (prop === 'hooks') return vi.fn(async () => ({ hooks: [] }))
      return vi.fn().mockResolvedValue({})
    },
  }),
}))

let rejected: RejectedHooksDir | null = null
let down = false
const read = <T,>(value: T) => down ? Promise.reject(new Error('gateway down')) : Promise.resolve(value)

vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'acp',
    capabilities: { hooks: true },
    labels: { hooksSection: 'Provider hooks', configFile: '~/.kiro/agents/kirocrew.json' },
    fetchProviderHooks: () => read({}),
    fetchRejectedHooksDir: () => read(rejected),
    rescanProviderHooks: () => Promise.resolve(true),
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

const dir = (over: Partial<RejectedHooksDir>): RejectedHooksDir => ({
  path: '~/work/../hooks', code: 'parent_segment', reason: 'English reason', readFrom: '/home/me/.kiro/hooks', ...over,
})

beforeEach(() => { rejected = null; down = false })

describe('Provider hooks: a hooks folder the gateway does not use', () => {
  it('names the folder and the fix for a path with "..", until a rescan finds it used', async () => {
    rejected = dir({})
    renderPage()
    const notice = await screen.findByTestId('hooks-folder-not-used')
    expect(notice).toHaveTextContent('Hooks folder not used: ~/work/../hooks')
    expect(notice).toHaveTextContent('Remove ".." from agent.kiro_hooks_dir with kirocrew config edit')
    expect(notice).toHaveTextContent('/home/me/.kiro/hooks')

    rejected = null
    fireEvent.click(screen.getByRole('button', { name: 'Rescan hooks folder' }))
    await waitFor(() => expect(screen.queryByTestId('hooks-folder-not-used')).not.toBeInTheDocument())
  })

  it('is read again by Retry after a failed read', async () => {
    rejected = dir({})
    down = true
    renderPage()
    const retry = await screen.findByRole('button', { name: 'Retry' })
    down = false
    fireEvent.click(retry)
    expect(await screen.findByTestId('hooks-folder-not-used')).toBeInTheDocument()
  })

  it("shows the gateway's reason for any other refusal", async () => {
    rejected = dir({ path: '/srv/hooks', code: 'other', reason: 'it resolves outside /home/me' })
    renderPage()
    expect(await screen.findByTestId('hooks-folder-not-used')).toHaveTextContent('Reason: it resolves outside /home/me')
  })

  it('shows nothing when the folder is used', async () => {
    renderPage()
    await screen.findByText('No Provider hooks configured')
    expect(screen.queryByTestId('hooks-folder-not-used')).not.toBeInTheDocument()
  })
})
