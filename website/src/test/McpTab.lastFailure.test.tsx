import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { within } from '@testing-library/react'
import type { McpServer } from '../types'
import { findRow, openDetails, reasonOf, renderMcpTab, rowOf, statusIn } from './McpTabTestUtils'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

const server = (overrides: Partial<McpServer>): McpServer => ({
  name: 'vault-backed',
  command: 'vault-backed-cmd',
  status: 'ok',
  source: 'agent',
  enabled: true,
  tools: [],
  ...overrides,
})

/** The open details of the one listed server. */
const details = async () => within(await openDetails('vault-backed'))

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

// Nothing is laid out here, so these pin the structure: the whole error is in the
// server's details, wrapped between words (no `break-all`), and its row carries
// one short reason instead of the log line.
describe('McpTab: an error stays readable', () => {
  it('the probe error, with its hand-off', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'error', error: 'timeout after 15s' })])
    renderMcpTab()
    await findRow('vault-backed')
    expect(reasonOf('vault-backed')).toBe('Its program stopped before it answered.')
    expect(rowOf('vault-backed')).not.toHaveTextContent('timeout after 15s')

    const notice = within((await details()).getByTestId('mcp-probe-error'))
    const text = notice.getByText('timeout after 15s')
    expect(text).toHaveClass('break-words')
    expect(text).not.toHaveClass('break-all')
    expect(notice.getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
  })

  it('the saved error', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({ status: 'unknown', probeFailures: 1, lastError: 'timeout', lastFailedAt: NOW_S - 120, lastErrorHint: '' }),
    ])
    renderMcpTab()
    const notice = within((await details()).getByTestId('mcp-last-failure-error'))
    expect(notice.getByText('timeout')).not.toHaveClass('break-all')
    expect(notice.getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
  })

  it('dates the last check, also when that one failed', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({ status: 'error', error: 'timeout', probedAt: NOW_S - 7200, lastFailedAt: NOW_S - 120 }),
    ])
    renderMcpTab()
    expect((await details()).getByText('Checked').parentElement).toHaveTextContent('2m ago')
  })

  it.each(['check-failed', 'sealed'] as const)('the %s temp refusal', async cause => {
    mockApi.mcpServers.mockResolvedValue([
      server({ tempRefusals: [{ key: 'TMPDIR', path: '/data/run/t', cause }] }),
    ])
    renderMcpTab()
    const note = (await details()).getByText(/Declared TMPDIR=\/data\/run\/t was ignored/)
    expect(note).not.toHaveClass('break-all')
  })

  it('a server with no failure shows no error', async () => {
    mockApi.mcpServers.mockResolvedValue([server({})])
    renderMcpTab()
    const open = await details()
    expect(open.queryByRole('alert')).toBeNull()
    expect(open.queryByTestId('mcp-probe-error')).toBeNull()
    expect(open.queryByTestId('mcp-last-failure')).toBeNull()
  })

  it('no two elements share an id when one server\'s name extends another\'s', async () => {
    const names = ['docs', 'docs-name', 'docs-toggle']
    mockApi.mcpServers.mockResolvedValue(names.map(name => server({ name, tools: ['read'], lastError: 'timeout' })))
    renderMcpTab()
    for (const name of names) {
      const open = await openDetails(name)
      expect(within(open).getByRole('region', { name: /^Tools/ })).toHaveAttribute('data-testid', 'mcp-tools-panel')
      const ids = [...document.querySelectorAll('[id]')].map(el => el.id)
      expect(ids).toEqual([...new Set(ids)])
    }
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
    renderMcpTab()
    const open = await details()
    expect(open.getByTestId('mcp-last-failure')).toHaveTextContent('Last failed 2m ago')
    expect(open.getByTestId('mcp-last-failure-error')).toHaveTextContent('command not found: npx')
    expect(open.getByTestId('mcp-last-failure-hint')).toHaveTextContent(
      'Install the command, or fix its name or PATH.',
    )
  })

  it('does not say again what the details already say with the probe error', async () => {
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
    renderMcpTab()
    const open = await details()
    expect(open.getByTestId('mcp-last-failure')).toHaveTextContent('Last failed 2m ago')
    expect(open.getByText('The server refused the key.')).toBeInTheDocument()
    expect(open.queryByTestId('mcp-last-failure-error')).toBeNull()
    expect(open.queryByTestId('mcp-last-failure-hint')).toBeNull()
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
    renderMcpTab()
    const open = await details()
    expect(open.getByTestId('mcp-last-failure')).toHaveTextContent('Last failed 2m ago')
    expect(open.queryByTestId('mcp-last-failure-error')).toBeNull()
  })

  it.each([
    ['env_missing' as const, 'Missing required environment variable: API_KEY', 'needs an environment variable it does not have'],
    ['timeout' as const, 'timeout', 'did not answer in time'],
  ])('shows the %s hint', async (hint, error, text) => {
    mockApi.mcpServers.mockResolvedValue([
      server({ status: 'unknown', probeFailures: 1, lastError: error, lastFailedAt: NOW_S - 120, lastErrorHint: hint }),
    ])
    renderMcpTab()
    const open = await details()
    expect(open.getByTestId('mcp-last-failure-hint')).toHaveTextContent(text)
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
    renderMcpTab()
    const open = await details()
    expect(open.getByTestId('mcp-last-failure-error')).toHaveTextContent('boom')
    expect(open.queryByTestId('mcp-last-failure-hint')).toBeNull()
  })

  const failedBefore: Partial<McpServer> = {
    url: 'https://mcp.example.test/mcp', command: '', error: '', probeFailures: 3, probeFailing: true, lastError: 'HTTP 502', lastFailedAt: NOW_S - 120, lastErrorHint: '',
  }

  it.each<[string, Partial<McpServer>]>([
    ['a Reconnect', { status: 'error', error: 'HTTP 502' }],
    ['a pass that skipped it', { status: 'outdated' }],
    ['a gateway start', { status: 'unknown' }],
  ])("a quarantined server reads Can't connect after %s", async (_after, overrides) => {
    mockApi.mcpServers.mockResolvedValue([server({ ...failedBefore, ...overrides })])
    renderMcpTab()
    await findRow('vault-backed')
    expect(statusIn(rowOf('vault-backed'))).toHaveTextContent("Can't connect")
    expect(reasonOf('vault-backed')).toBe('The server answered HTTP 502.')
    expect((await details()).getByTestId('mcp-checks-stopped')).toBeInTheDocument()
  })

  it('a quarantined server that asked for a sign-in since reads Sign in needed', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({ ...failedBefore, status: 'outdated', answeredSinceFailure: true, authChallenge: true, authGrantPresent: false }),
    ])
    renderMcpTab()
    await findRow('vault-backed')
    expect(statusIn(rowOf('vault-backed'))).toHaveTextContent('Sign in needed')
    expect((await details()).getByTestId('mcp-server-sign-in')).toBeInTheDocument()
  })

  it('shows nothing on a server with no failure on record', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'ok' })])
    renderMcpTab()
    expect((await details()).queryByTestId('mcp-last-failure')).toBeNull()
  })
})
