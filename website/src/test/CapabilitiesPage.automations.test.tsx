/**
 * Customize lists the Automations tab with no switch, last on the rail, and asks
 * for `/api/automations` only when that tab is opened.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { ReactElement } from 'react'

vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => <div /> }))
vi.mock('../pages/HooksPage', () => ({ default: () => <div /> }))
vi.mock('../pages/overview', () => ({ SkillsTab: () => <div />, PromptsTab: () => <div />, SteeringTab: () => <div /> }))
vi.mock('../api/client', async (orig) => {
  const real = await orig<typeof import('../api/client')>()
  return { ...real, api: { ...real.api, skillsPending: vi.fn().mockResolvedValue({ pending: [] }), automations: vi.fn() } }
})

import CapabilitiesPage from '../pages/CapabilitiesPage'
import { api } from '../api/client'

/** The rail, in order. */
const TABS = ['Bots', 'Custom agents', 'Skills', 'MCP Servers', 'Kiro Powers', 'Knowledge', 'Prompts', 'Steering', 'Hooks', 'Workflows', 'Automations']

async function renderPage(): Promise<void> {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const ui: ReactElement = (
    <MemoryRouter initialEntries={['/capabilities?tab=hooks']}>
      <QueryClientProvider client={qc}><CapabilitiesPage /></QueryClientProvider>
    </MemoryRouter>
  )
  render(ui)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Workflows' })).toBeTruthy())
}

describe('CapabilitiesPage Automations tab', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    vi.mocked(api.automations).mockClear()
  })
  afterEach(() => {
    cleanup()
    localStorage.clear()
  })

  it('lists the tab with no switch and asks for nothing until it is opened', async () => {
    await renderPage()
    expect(TABS.filter(name => screen.queryByRole('button', { name }))).toEqual(TABS)
    expect(api.automations).not.toHaveBeenCalled()
  })
})
