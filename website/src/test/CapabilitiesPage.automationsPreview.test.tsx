/**
 * The Automations preview adds one tab to Customize and nothing else. Off, the
 * rail lists exactly the tabs it lists on main and the page never asks for
 * `/api/automations`; on, the only change in the markup is the one tab button.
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
import { PREVIEW_AUTOMATIONS } from '../utils/previewFlags'

/** The rail on main, in order. */
const MAIN_TABS = ['Bots', 'Custom agents', 'Skills', 'MCP Servers', 'Kiro Powers', 'Knowledge', 'Prompts', 'Steering', 'Hooks', 'Workflows']

/** *html* with React's `useId` values numbered by first use, so two renders compare equal. */
function stableIds(html: string): string {
  const seen = new Map<string, string>()
  return html.replace(/:r[0-9a-z]+:/g, id => {
    if (!seen.has(id)) seen.set(id, `:id${seen.size}:`)
    return seen.get(id)!
  })
}

async function renderPage(): Promise<HTMLElement> {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const ui: ReactElement = (
    <MemoryRouter initialEntries={['/capabilities?tab=hooks']}>
      <QueryClientProvider client={qc}><CapabilitiesPage /></QueryClientProvider>
    </MemoryRouter>
  )
  const { container } = render(ui)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Workflows' })).toBeTruthy())
  return container
}

const railLabels = () => MAIN_TABS.concat('Automations').filter(name => screen.queryByRole('button', { name }))

describe('CapabilitiesPage with the Automations preview', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    vi.mocked(api.automations).mockClear()
  })
  afterEach(() => {
    cleanup()
    localStorage.clear()
  })

  it('off, lists exactly the tabs main lists and never asks for automations', async () => {
    await renderPage()
    expect(railLabels()).toEqual(MAIN_TABS)
    expect(api.automations).not.toHaveBeenCalled()
  })

  it('on, adds the Automations tab and changes nothing else', async () => {
    const off = stableIds((await renderPage()).innerHTML)
    cleanup()
    localStorage.setItem(PREVIEW_AUTOMATIONS, '1')
    const on = await renderPage()
    expect(railLabels()).toEqual([...MAIN_TABS, 'Automations'])
    screen.getByRole('button', { name: 'Automations' }).remove()
    expect(stableIds(on.innerHTML)).toBe(off)
    expect(api.automations).not.toHaveBeenCalled()
  })
})
