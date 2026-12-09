/**
 * A base-branch pick or the autocommit toggle that PUT /config refuses while a run is live.
 *
 * The backend answers 409 `run_in_progress` and keeps the stored config. The Repository card
 * must then show the stored branch and say why, not keep the rejected pick on screen. The
 * picker runs on its native list (the touch path) so a pick is one change event.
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
const BRANCHES = ['origin/main', 'origin/feature', 'origin/release']
const REFUSAL = 'a run is in progress: changing config would move the run\'s workspace.'
const CHAIN = { timeout: 5000 }

// 'lost': the backend stores the write, then the response never arrives.
type Refusal = { status: number; body: unknown } | 'network' | 'lost'

function installBackend(refusal: Refusal) {
  const config: Record<string, unknown> = {
    clone: '/c',
    target_display: 'o/r',
    target_url: 'https://github.com/o/r',
    branch: 'origin/main',
  }
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace(API, '')
    const method = init?.method ?? 'GET'
    if (path === '/config' && method === 'PUT') {
      if (refusal === 'lost') Object.assign(config, JSON.parse(String(init?.body)))
      if (refusal === 'network' || refusal === 'lost') throw new TypeError('Failed to fetch')
      return new Response(JSON.stringify(refusal.body), { status: refusal.status })
    }
    let body: unknown = {}
    if (path === '/config') body = config
    else if (path === '/branches') body = { branches: BRANCHES }
    else if (path === '/run') body = { status: 'running', cycle: 1, kept: 0, drafted: 0 }
    else if (path === '/findings') body = { findings: [] }
    return new Response(JSON.stringify(body), { status: 200 })
  }))
}

// Two picks in flight: the first PUT is held until `failFirst()` rejects it; every later
// PUT is stored and answered at once.
function installRacingBackend() {
  const config: Record<string, unknown> = {
    clone: '/c',
    target_display: 'o/r',
    target_url: 'https://github.com/o/r',
    branch: 'origin/main',
  }
  let failFirst: () => void = () => {}
  const firstHeld = new Promise<never>((_, reject) => {
    failFirst = () => reject(new TypeError('Failed to fetch'))
  })
  let puts = 0
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace(API, '')
    const method = init?.method ?? 'GET'
    if (path === '/config' && method === 'PUT') {
      puts += 1
      if (puts === 1) return firstHeld
      Object.assign(config, JSON.parse(String(init?.body)))
      return new Response(JSON.stringify({ config, rejected: [] }), { status: 200 })
    }
    let body: unknown = {}
    if (path === '/config') body = config
    else if (path === '/branches') body = { branches: BRANCHES }
    else if (path === '/run') body = { status: 'idle' }
    else if (path === '/findings') body = { findings: [] }
    return new Response(JSON.stringify(body), { status: 200 })
  }))
  return { failFirst, stored: () => config.branch }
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

const picker = () =>
  screen.queryByRole('combobox', { name: i18nT('autoImprovement.branchLabel') }) as HTMLSelectElement | null
const autocommit = () =>
  screen.queryByRole('checkbox', { name: i18nT('autoImprovement.autocommitLabel') }) as HTMLInputElement | null

afterEach(() => vi.unstubAllGlobals())

describe('Auto-Improvement refused config write', () => {
  it('puts the stored branch back and shows the reason when the pick is refused with a 409', async () => {
    installBackend({ status: 409, body: { code: 'run_in_progress', error: REFUSAL } })
    const qc = mountPage()
    await waitFor(() => expect(picker()?.value).toBe('origin/main'), CHAIN)

    fireEvent.change(picker() as HTMLElement, { target: { value: 'origin/feature' } })

    expect(await screen.findByRole('alert', {}, CHAIN)).toHaveTextContent(REFUSAL)
    await waitFor(() => expect(qc.isFetching()).toBe(0), CHAIN)
    expect(picker()?.value).toBe('origin/main')
  })

  it('puts the stored branch back when the write fails outright', async () => {
    installBackend('network')
    const qc = mountPage()
    await waitFor(() => expect(picker()?.value).toBe('origin/main'), CHAIN)

    fireEvent.change(picker() as HTMLElement, { target: { value: 'origin/feature' } })

    expect(await screen.findByRole('alert', {}, CHAIN)).toBeInTheDocument()
    await waitFor(() => expect(qc.isFetching()).toBe(0), CHAIN)
    expect(picker()?.value).toBe('origin/main')
  })

  it('shows the stored branch when a failed write was applied after all', async () => {
    installBackend('lost')
    const qc = mountPage()
    await waitFor(() => expect(picker()?.value).toBe('origin/main'), CHAIN)

    fireEvent.change(picker() as HTMLElement, { target: { value: 'origin/feature' } })

    expect(await screen.findByRole('alert', {}, CHAIN)).toBeInTheDocument()
    await waitFor(() => expect(qc.isFetching()).toBe(0), CHAIN)
    await waitFor(() => expect(picker()?.value).toBe('origin/feature'), CHAIN)
  })

  it('keeps a newer saved branch when an older pick fails after it', async () => {
    const backend = installRacingBackend()
    const qc = mountPage()
    await waitFor(() => expect(picker()?.value).toBe('origin/main'), CHAIN)

    fireEvent.change(picker() as HTMLElement, { target: { value: 'origin/feature' } })
    fireEvent.change(picker() as HTMLElement, { target: { value: 'origin/release' } })
    await waitFor(() => {
      expect(qc.getQueryData<Record<string, unknown>>(['auto-improvement-config'])?.branch).toBe('origin/release')
      expect(qc.isFetching()).toBe(0)
    }, CHAIN)

    expect(qc.isMutating()).toBe(1)
    backend.failFirst()

    await waitFor(() => {
      expect(qc.isMutating()).toBe(0)
      expect(qc.isFetching()).toBe(0)
    }, CHAIN)
    expect(backend.stored()).toBe('origin/release')
    expect(picker()?.value).toBe('origin/release')
  })

  it('shows the reason when the autocommit toggle is refused', async () => {
    installBackend({ status: 409, body: { code: 'run_in_progress', error: REFUSAL } })
    mountPage()
    await waitFor(() => expect(autocommit()).not.toBeNull(), CHAIN)

    fireEvent.click(autocommit() as HTMLElement)

    expect(await screen.findByRole('alert', {}, CHAIN)).toHaveTextContent(REFUSAL)
    expect(autocommit()?.checked).toBe(false)
  })
})
