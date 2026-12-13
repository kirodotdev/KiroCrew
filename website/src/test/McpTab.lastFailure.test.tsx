import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { McpServer } from '../types'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpDiscover: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../providers', () => ({
  useProvider: () => ({ displayName: 'kiro', labels: { pluginRegistryName: 'Packages' } }),
}))
// The modal fires its own queries and has its own suite; not under test here.
vi.mock('../components/McpBrowserModal', () => ({ default: () => null }))

import McpTab from '../pages/overview/McpTab'

// Every row assertion waits on the same chain: the mocked `api.mcpServers`
// promise resolves, react-query settles the query, and the table renders the
// row. The tooltip waits add one click-driven render on top of that. A named
// budget keeps the wait explicit rather than leaning on the library default.
const ROW_WAIT = { timeout: 5000 }

const server = (overrides: Partial<McpServer>): McpServer => ({
  name: 'vault-backed',
  command: 'vault-backed-cmd',
  status: 'ok',
  source: 'agent',
  enabled: true,
  tools: [],
  ...overrides,
})

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // MemoryRouter because the sign-in guidance renders a <Link>, which throws
  // without a router context.
  return render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><McpTab /></QueryClientProvider>
    </MemoryRouter>,
  )
}

function rowOf(name: string): HTMLElement {
  const row = screen.getByText(name, { selector: 'code' }).closest('tr')
  if (!row) throw new Error(`no table row for ${name}`)
  return row
}

// The age a row prints is measured against this pinned clock, so "2m ago" cannot
// drift with the host's. Only Date is faked: react-query and the waits need real timers.
const NOW_S = 1_800_000_000

afterEach(() => {
  vi.useRealTimers()
})

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW_S * 1000)
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

describe('McpTab: the last failure of a server', () => {
  it('shows when a failed server last failed, what it said, and a hint', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({
        status: 'unknown',
        probeFailures: 1,
        probeFailing: false,
        lastError: 'command not found: npx',
        lastFailedAt: NOW_S - 120,
        lastErrorHint: 'command_not_found',
      }),
    ])
    renderTab()
    const failure = await screen.findByTestId('mcp-last-failure', undefined, ROW_WAIT)
    expect(within(rowOf('vault-backed')).getByTestId('mcp-last-failure')).toBe(failure)
    expect(failure).toHaveTextContent('Last failed 2m ago')
    expect(screen.getByTestId('mcp-last-failure-error')).toHaveTextContent('command not found: npx')
    expect(screen.getByTestId('mcp-last-failure-hint')).toHaveTextContent(
      'Install the command or fix its name or PATH, then test it again.',
    )
  })

  it('does not repeat the error the row already shows as its probe error', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({
        status: 'error',
        error: 'HTTP 401',
        probeFailures: 1,
        probeFailing: false,
        lastError: 'HTTP 401',
        lastFailedAt: NOW_S - 120,
        lastErrorHint: 'auth_rejected',
      }),
    ])
    renderTab()
    const failure = await screen.findByTestId('mcp-last-failure', undefined, ROW_WAIT)
    expect(failure).toHaveTextContent('Last failed 2m ago')
    expect(screen.queryByTestId('mcp-last-failure-error')).toBeNull()
    expect(screen.getByTestId('mcp-last-failure-hint')).toHaveTextContent('refused the credentials')
  })

  it('does not repeat a long probe error whose saved copy is cut short', async () => {
    const long = `sandbox unavailable: ${'x'.repeat(600)}`
    mockApi.mcpServers.mockResolvedValue([
      server({
        status: 'error',
        error: long,
        probeFailures: 1,
        lastError: long.slice(0, 400),
        lastFailedAt: NOW_S - 120,
        lastErrorHint: '',
      }),
    ])
    renderTab()
    const failure = await screen.findByTestId('mcp-last-failure', undefined, ROW_WAIT)
    expect(failure).toHaveTextContent('Last failed 2m ago')
    expect(screen.queryByTestId('mcp-last-failure-error')).toBeNull()
  })

  it.each([
    ['env_missing' as const, 'Missing required environment variable: API_KEY', 'needs an environment variable it does not have'],
    ['timeout' as const, 'timeout', 'did not answer in time'],
  ])('shows the %s hint', async (hint, error, text) => {
    mockApi.mcpServers.mockResolvedValue([
      server({ status: 'unknown', probeFailures: 1, lastError: error, lastFailedAt: NOW_S - 120, lastErrorHint: hint }),
    ])
    renderTab()
    await screen.findByTestId('mcp-last-failure', undefined, ROW_WAIT)
    expect(screen.getByTestId('mcp-last-failure-hint')).toHaveTextContent(text)
  })

  it('shows no hint line for an error with no known shape', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({
        status: 'unknown',
        probeFailures: 1,
        lastError: 'boom',
        lastFailedAt: NOW_S - 120,
        lastErrorHint: '',
      }),
    ])
    renderTab()
    await screen.findByTestId('mcp-last-failure', undefined, ROW_WAIT)
    expect(screen.getByTestId('mcp-last-failure-error')).toHaveTextContent('boom')
    expect(screen.queryByTestId('mcp-last-failure-hint')).toBeNull()
  })

  it('shows nothing on a server with no failure on record', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'ok' })])
    renderTab()
    await screen.findByText('vault-backed', { selector: 'code' }, ROW_WAIT)
    expect(screen.queryByTestId('mcp-last-failure')).toBeNull()
  })
})
