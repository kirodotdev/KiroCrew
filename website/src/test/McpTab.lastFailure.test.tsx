import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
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

// jsdom lays nothing out, so these pin the structure: the error is outside the
// columns, in a full-width row pinned to the card's own width, with no `break-all`.
describe('McpTab: an error stays readable in a narrow table', () => {
  function expectFullWidth(text: HTMLElement) {
    const line = within(screen.getByRole('group', { name: 'vault-backed' }))
    expect(line.getByText(text.textContent!)).toBe(text)
    expect(text).not.toHaveClass('break-all')
    expect(screen.getByTestId('mcp-row-errors')).toHaveClass('sticky', 'left-0', 'w-[100cqw]')
    expect(text.closest('td')).toHaveAttribute('colspan', '6')
    expect(text.closest('tr')!.previousElementSibling).toBe(rowOf('vault-backed'))
  }

  it('the probe error, with its hand-off', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'error', error: 'timeout' })])
    renderTab()
    const notice = await screen.findByTestId('mcp-probe-error', undefined, ROW_WAIT)
    expectFullWidth(within(notice).getByText('timeout'))
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
  })

  it('the saved error', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({ status: 'unknown', probeFailures: 1, lastError: 'timeout', lastFailedAt: NOW_S - 120, lastErrorHint: '' }),
    ])
    renderTab()
    const notice = await screen.findByTestId('mcp-last-failure-error', undefined, ROW_WAIT)
    expectFullWidth(within(notice).getByText('timeout'))
  })

  it.each(['check-failed', 'sealed'] as const)('the %s temp refusal', async cause => {
    mockApi.mcpServers.mockResolvedValue([
      server({ tempRefusals: [{ key: 'TMPDIR', path: '/data/run/t', cause }] }),
    ])
    renderTab()
    const note = await screen.findByText(/Declared TMPDIR=\/data\/run\/t was ignored/, undefined, ROW_WAIT)
    expect(note).not.toHaveClass('break-all')
    expect(note.closest('td')).toHaveAttribute('colspan', '6')
  })

  it('a server with no failure has no error row', async () => {
    mockApi.mcpServers.mockResolvedValue([server({})])
    renderTab()
    await screen.findByText('vault-backed', { selector: 'code' }, ROW_WAIT)
    expect(screen.queryByTestId('mcp-row-errors')).toBeNull()
  })

  it('no two elements share an id when one server\'s name extends another\'s', async () => {
    mockApi.mcpServers.mockResolvedValue(['docs', 'docs-name', 'docs-toggle'].map(name => server({ name, tools: ['read'], lastError: 'timeout' })))
    renderTab()
    for (const toggle of await screen.findAllByRole('button', { name: /1 tool/ }, ROW_WAIT)) fireEvent.click(toggle)
    expect(screen.getAllByTestId('mcp-tools-panel')).toHaveLength(3)
    expect(screen.getByRole('group', { name: 'docs' })).toHaveAttribute('data-testid', 'mcp-row-errors')
    const ids = [...document.querySelectorAll('tbody [id]')].map(el => el.id)
    expect(ids).toEqual([...new Set(ids)])
  })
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
    expect(within(rowOf('vault-backed').closest('tbody')!).getByTestId('mcp-last-failure')).toBe(failure)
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

  const failedBefore: Partial<McpServer> = {
    error: '', probeFailures: 3, probeFailing: true, lastError: 'timeout', lastFailedAt: NOW_S - 120, lastErrorHint: '',
  }

  it.each([
    ['a Test', { status: 'error', error: 'timeout' }],
    ['a pass that skipped it', { status: 'outdated' }],
    ['a gateway start', { status: 'unknown' }],
    ['a skipped pass, when the failure carried a challenge', { status: 'outdated', authChallenge: true, lastError: 'HTTP 400' }],
  ])('a quarantined server reads Error after %s', async (_after, overrides) => {
    mockApi.mcpServers.mockResolvedValue([server({ ...failedBefore, ...overrides })])
    renderTab()
    await screen.findByText('vault-backed', { selector: 'code' }, ROW_WAIT)
    const row = within(rowOf('vault-backed'))
    const badge = row.getByText('Error')
    expect(badge).toHaveClass('text-danger-text')
    expect(within(badge.parentElement!).queryByRole('button', { name: 'More information' })).toBeNull()
    expect(row.getByText('Quarantined')).toBeInTheDocument()
    expect(screen.getByText('vault-backed', { selector: 'span' })).toHaveClass('text-danger-text')
  })

  it.each<[string, Partial<McpServer>]>([
    ['that failed once', { probeFailures: 1, probeFailing: false }],
    ['that answered since its last failure', { answeredSinceFailure: true }],
    ['whose record has no error text', { lastError: '' }],
  ])('a skipped server %s stays Outdated', async (_case, overrides) => {
    mockApi.mcpServers.mockResolvedValue([server({ ...failedBefore, status: 'outdated', ...overrides })])
    renderTab()
    await screen.findByText('vault-backed', { selector: 'code' }, ROW_WAIT)
    expect(within(rowOf('vault-backed')).getByText('Outdated')).toHaveClass('text-warn-text')
    expect(screen.getByText('vault-backed', { selector: 'span' })).toHaveClass('text-warn-text')
  })

  it('sorts a skipped quarantined server with the errors', async () => {
    onTestFinished(() => localStorage.removeItem('sort:mcp-overview'))
    mockApi.mcpServers.mockResolvedValue([
      server({ name: 'a-online' }),
      server({ ...failedBefore, name: 'b-skipped', status: 'outdated' }),
    ])
    renderTab()
    await screen.findByText('a-online', { selector: 'code' }, ROW_WAIT)
    fireEvent.click(screen.getByRole('button', { name: /^Status/ }))
    expect(rowOf('b-skipped').compareDocumentPosition(rowOf('a-online'))).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })

  it('shows nothing on a server with no failure on record', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'ok' })])
    renderTab()
    await screen.findByText('vault-backed', { selector: 'code' }, ROW_WAIT)
    expect(screen.queryByTestId('mcp-last-failure')).toBeNull()
  })
})
