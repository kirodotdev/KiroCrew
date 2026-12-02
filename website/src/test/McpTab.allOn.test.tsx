import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { McpServer, McpApplyChange } from '../types'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpApply: vi.fn(),
  mcpProbe: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
  mcpGatewayStatus: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi, ApiError: class ApiError extends Error {} }))
vi.mock('../providers', () => ({
  useProvider: () => ({ displayName: 'kiro', labels: { pluginRegistryName: 'Packages' } }),
}))
// The modal fires its own queries and has its own suite; not under test here.
vi.mock('../components/McpBrowserModal', () => ({ default: () => null }))

import McpTab from '../pages/overview/McpTab'

const ROW_WAIT = { timeout: 5000 }

const server = (name: string, overrides: Partial<McpServer> = {}): McpServer => ({
  name,
  command: `/x/${name}`,
  status: 'ok',
  source: 'kirocrew',
  enabled: true,
  tools: [],
  presence: { kirocrew: true, kiroGlobal: false },
  ...overrides,
})

/** Off in Kiro Crew's own store: what a registry install or custom add starts as. */
const off = { enabled: false, status: 'disabled', disabledIn: 'kirocrew', presence: { kirocrew: false, kiroGlobal: false } } as const

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><McpTab /></QueryClientProvider>
    </MemoryRouter>,
  )
}

const switchOf = (name: string): HTMLElement => {
  const sw = screen.getByText(name, { selector: 'code' }).closest('tr')?.querySelector<HTMLElement>('[data-scope="kirocrew"]')
  if (!sw) throw new Error(`no Kiro Crew switch on ${name}`)
  return sw
}

const switchAll = () => screen.getByTestId('mcp-switch-all')

/** A Switch all menu item, opening the menu first when it is closed. Radix opens a
 *  dropdown on a primary-button pointerdown, as in AllTabsMenu.test.tsx. */
const menuItem = (id: string): HTMLElement => {
  if (!screen.queryByTestId(id)) {
    act(() => { fireEvent.pointerDown(switchAll(), { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
  }
  return screen.getByTestId(id)
}
// The open menu hides the rest of the page from role queries, so close it first.
const closeMenu = () => act(() => { fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' }) })

const allOn = () => menuItem('mcp-all-on')

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.mcpApply.mockResolvedValue({ applied: 1 })
  mockApi.kirocrewConfig.mockResolvedValue({})
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  mockApi.mcpGatewayStatus.mockResolvedValue({ enabled: false })
})

describe('McpTab: All on stages back on only servers that need no confirming', () => {
  it('turns on servers switched off while running, built-in and app servers, and leaves fresh installs off', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server('weather', { ...off, switchedOffWhileOn: true }),
      server('fresh-install', off),
      server('core', { ...off, builtin: true }),
      server('notes:notes', { ...off, app: 'notes' }),
      server('figma', { enabled: false, status: 'disabled', disabledIn: 'shared' }),
      server('live'),
    ])
    renderTab()
    await screen.findByText('weather', { selector: 'code' }, ROW_WAIT)

    expect(allOn()).toHaveTextContent(/^All on$/)
    expect(screen.getByTestId('mcp-all-on-note')).not.toHaveTextContent('Nothing here for All on to turn back on.')
    fireEvent.click(allOn())

    expect(switchOf('weather')).toHaveAttribute('aria-checked', 'true')
    expect(switchOf('core')).toHaveAttribute('aria-checked', 'true')
    expect(switchOf('notes:notes')).toHaveAttribute('aria-checked', 'true')
    expect(switchOf('fresh-install')).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText(/3 pending changes/)).toBeInTheDocument()
    expect(allOn()).toHaveAttribute('aria-disabled', 'true')
    closeMenu()
    fireEvent.click(screen.getByRole('button', { name: /Apply/ }))
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(1))
    const sent = mockApi.mcpApply.mock.calls[0][0] as McpApplyChange[]
    expect(Object.fromEntries(sent.map(c => [c.name, c.kirocrew]))).toEqual({
      weather: true, core: true, 'notes:notes': true,
    })
  })

  it('undoes an All off that is not applied yet', async () => {
    mockApi.mcpServers.mockResolvedValue([server('weather'), server('notes'), server('fresh-install', off)])
    renderTab()
    await screen.findByText('weather', { selector: 'code' }, ROW_WAIT)
    expect(allOn()).toHaveAttribute('aria-disabled', 'true')

    fireEvent.click(menuItem('mcp-all-off'))
    expect(screen.getByText(/2 pending changes/)).toBeInTheDocument()
    fireEvent.click(allOn())

    expect(screen.queryByText(/pending change/)).toBeNull()
    expect(switchOf('weather')).toHaveAttribute('aria-checked', 'true')
    expect(switchOf('fresh-install')).toHaveAttribute('aria-checked', 'false')
    expect(allOn()).toHaveAttribute('aria-disabled', 'true')
  })

  it('keeps the All on label and says in the menu what it turns back on, and that there is nothing here for it to, when neither item would stage anything', async () => {
    // A built-in that is on and a server switched off before the record existed.
    mockApi.mcpServers.mockResolvedValue([server('core', { builtin: true }), server('weather', off)])
    renderTab()
    await screen.findByText('weather', { selector: 'code' }, ROW_WAIT)

    expect(switchAll()).not.toBeDisabled()
    expect(allOn()).toHaveAttribute('aria-disabled', 'true')
    expect(allOn()).toHaveTextContent(/^All on$/)
    expect(menuItem('mcp-all-off')).toHaveAttribute('aria-disabled', 'true')
    const note = screen.getByTestId('mcp-all-on-note')
    expect(note).toBeVisible()
    expect(note).toHaveTextContent(
      "Turns back on servers you switched off here, and undoes an All off you haven't applied yet. New installs stay off.",
    )
    expect(note).toHaveTextContent('Nothing here for All on to turn back on.')
  })
})
