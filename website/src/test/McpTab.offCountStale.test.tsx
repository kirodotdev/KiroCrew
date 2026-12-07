import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpApply: vi.fn(),
  mcpProbe: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../providers', () => ({
  useProvider: () => ({ displayName: 'ACP', labels: { pluginRegistryName: 'Packages' } }),
}))
// McpBrowserModal fires its own queries; not under test here.
vi.mock('../components/McpBrowserModal', () => ({ default: () => null }))

import McpTab from '../pages/overview/McpTab'

// A server that lists two tools. Its config still turns off two tools that the
// server removed after the user turned them off (`old_a`, `old_b`).
const SERVER = {
  name: 'notes-mcp',
  command: '/x/notes-mcp',
  status: 'ok',
  tools: ['read_file', 'write_file'],
  source: 'agent',
  enabled: true,
  disabledTools: ['old_a', 'old_b'],
  presence: { kirocrew: true, kiroGlobal: true },
}

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  return render(<QueryClientProvider client={qc}><McpTab /></QueryClientProvider>)
}

// The server row's collapsed `N tools` button, once the row has rendered.
const toolsToggle = () => screen.findByRole('button', { name: /2 tools/ })

beforeEach(() => {
  Object.values(mockApi).forEach(m => 'mockReset' in m && m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
})

describe('McpTab — off count on the collapsed tool list', () => {
  it('shows no off count when the off tools were removed from the server', async () => {
    mockApi.mcpServers.mockResolvedValue([SERVER])
    renderTab()
    expect(await toolsToggle()).not.toHaveTextContent('off)')
  })

  it('counts a listed off tool and skips a removed one', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...SERVER, disabledTools: ['write_file', 'old_a'] }])
    renderTab()
    expect(await toolsToggle()).toHaveTextContent('(1 off)')
  })

  it('counts the listed tools a glob entry turns off', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...SERVER, disabledTools: ['read_*'] }])
    renderTab()
    expect(await toolsToggle()).toHaveTextContent('(1 off)')
  })

  it('still renders the row when disabledTools is not a list', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...SERVER, disabledTools: true }])
    renderTab()
    expect(await toolsToggle()).not.toHaveTextContent('off)')
  })
})
