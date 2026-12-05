/**
 * The Repository card on a repository whose default branch is `trunk` (#47526).
 *
 * A fake backend keeps the config the page writes, so a branch pick goes through the
 * real PUT /config, the config refetch and the re-render that follows. The picker runs
 * on its native list (the touch path) so a pick is one change event.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'

vi.mock('../../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))
vi.mock('./lib/agentSession', async (importOriginal) => {
  const mod = await importOriginal<typeof import('./lib/agentSession')>()
  return { ...mod, useAgentSession: () => ({ openSession: vi.fn(), busy: false }) }
})

import { createTestStore } from '../../test/helpers'
import { i18nT } from '../../i18n/t'
import AutoImprovementPage from './AutoImprovementPage'

const API = '/api/apps/auto-improvement'
const BRANCHES = ['origin/trunk', 'trunk', 'origin/feature']
const REFUSAL = 'refusing to start: could not check out main'
// Every wait below sits behind a chain of reads: the picker and Start run render after
// GET /config and then GET /branches settle, and a pick is PUT /config followed by the
// config refetch. The default 1000 ms can expire on a loaded runner.
const CHAIN = { timeout: 5000 }

function installBackend(startResponse: () => Response) {
  let config: Record<string, unknown> = { clone: '/c', target_display: 'o/r', target_url: 'https://github.com/o/r' }
  const puts: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace(API, '')
    const method = init?.method ?? 'GET'
    if (path === '/run' && method === 'POST') return startResponse()
    let body: unknown = {}
    if (path === '/config' && method === 'PUT') {
      const patch = JSON.parse(String(init?.body)) as Record<string, unknown>
      puts.push(patch)
      config = { ...config, ...patch }
      body = { config, rejected: [] }
    } else if (path === '/config') body = config
    else if (path === '/branches') body = { branches: BRANCHES }
    else if (path === '/run') body = { status: 'idle' }
    else if (path === '/findings') body = { findings: [] }
    return new Response(JSON.stringify(body), { status: 200 })
  }))
  return puts
}

function mountPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={createTestStore()}>
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <AutoImprovementPage />
        </QueryClientProvider>
      </MemoryRouter>
    </Provider>,
  )
  return qc
}

const picker = () => screen.queryByRole('combobox', { name: i18nT('autoImprovement.branchLabel') })
const startButton = () => screen.queryByRole('button', { name: i18nT('autoImprovement.runBtn') })

afterEach(() => vi.unstubAllGlobals())

describe('Auto-Improvement base branch', () => {
  it('keeps the picker and Start run after each listed base is picked', async () => {
    const puts = installBackend(() => new Response(JSON.stringify({ status: 'running' }), { status: 200 }))
    const qc = mountPage()
    await waitFor(() => expect(picker()).not.toBeNull(), CHAIN)

    for (const choice of BRANCHES) {
      fireEvent.change(picker() as HTMLElement, { target: { value: choice } })
      await waitFor(() => {
        const config = qc.getQueryData<Record<string, unknown>>(['auto-improvement-config'])
        expect(config?.branch).toBe(choice)
        expect(qc.isFetching()).toBe(0)
      }, CHAIN)
      expect(picker()).not.toBeNull()
      expect(startButton()).not.toBeNull()
    }
    expect(puts).toEqual(BRANCHES.map((branch) => ({ branch })))
  })

  it('shows why a run could not start instead of doing nothing', async () => {
    installBackend(() =>
      new Response(JSON.stringify({ code: 'session_conflict', error: REFUSAL }), { status: 409 }),
    )
    mountPage()
    await waitFor(() => expect(startButton()).not.toBeNull(), CHAIN)
    fireEvent.click(startButton() as HTMLElement)
    expect(await screen.findByRole('alert', {}, CHAIN)).toHaveTextContent(REFUSAL)
    expect(startButton()).not.toBeNull()
  })
})
