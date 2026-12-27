import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { waitFor, within } from '@testing-library/react'
import type { McpServer } from '../types'
import { findRow, groupOf, openDetails, reasonOf, renderMcpTab, rowOf, statusIn } from './McpTabTestUtils'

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

// The exact text the backend's direct probe sets when it refuses a server whose
// env holds a `secret://` reference. Only env KEYS are named, never a value.
const REFUSAL =
  'not probed: env API_TOKEN holds a secret:// reference, which is resolved only when the MCP gateway starts the server'

const server = (overrides: Partial<McpServer>): McpServer => ({
  name: 'vault-backed',
  command: 'vault-backed-cmd',
  status: 'ok',
  source: 'agent',
  enabled: true,
  tools: [],
  ...overrides,
})

afterEach(() => {
  vi.useRealTimers()
})

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpProbe.mockReset() // by name: CarriedMockAnswerRatchet cannot read the loop above
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

// The list, the check and its answer are each a mocked call and one more render.
const ROW_WAIT = { timeout: 5000 }
const REASON_ID = 'mcp-not-probed-reason'
const ROUTING_GUIDE = 'How to route this server through the MCP gateway'
const STARTS_WITH_CHAT = 'It starts when a chat starts.'

const details = async () => within(await openDetails('vault-backed'))

describe('McpTab: an outdated row that was not probed', () => {
  it('states the refusal reason in the server\'s details', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'outdated', error: REFUSAL })])
    renderMcpTab()
    const reason = (await details()).getByTestId(REASON_ID)
    expect(reason).toHaveTextContent(REFUSAL)
    expect(reason).toHaveClass('text-warn-text')
    // Prose wraps between words; `break-all` would split them mid-word.
    const prose = within(reason).getByText(REFUSAL)
    expect(prose).toHaveClass('break-words')
    expect(prose).not.toHaveClass('break-all')
    // No probe ran, so nothing failed.
    expect((await details()).queryByTestId('mcp-probe-error')).toBeNull()
  })

  it('links the reason to the guide on routing through the MCP gateway', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'outdated', error: REFUSAL })])
    renderMcpTab()
    const reason = (await details()).getByTestId(REASON_ID)
    const link = within(reason).getByRole('link', { name: ROUTING_GUIDE })
    expect(link).toHaveAttribute(
      'href',
      'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/secrets-env.md#route-the-server-through-the-gateway',
    )
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('reads Not checked and says it starts with a chat, not a failure (#20376)', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'outdated', error: REFUSAL })])
    renderMcpTab()
    const status = statusIn(await findRow('vault-backed'))
    // No probe ran, so nothing failed: no danger tone, and it waits for nobody.
    expect(status).toHaveTextContent(/^Not checked$/)
    expect(status.className).not.toContain('text-danger-text')
    expect(groupOf('vault-backed')).toBe('ready')
    expect(reasonOf('vault-backed')).toBe(STARTS_WITH_CHAT)
  })

  it('is not an aged reading, so opening the page runs no check for it', async () => {
    // A check would repeat the same refusal.
    mockApi.mcpServers.mockResolvedValue([server({ status: 'outdated', error: REFUSAL, probedAt: 1_700_000_000 })])
    renderMcpTab()
    await findRow('vault-backed')
    expect(reasonOf('vault-backed')).not.toMatch(/Last checked/)
    await details()
    expect(mockApi.mcpProbe).not.toHaveBeenCalled()
  })

  it('keeps a cached tool list under the reason', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({ status: 'outdated', error: REFUSAL, tools: ['lookup', 'store'] }),
    ])
    renderMcpTab()
    const open = await details()
    const reason = open.getByTestId(REASON_ID)
    const tools = open.getByTestId('mcp-tools-panel')
    expect(reason.compareDocumentPosition(tools)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    for (const tool of ['lookup', 'store']) expect(within(tools).getByText(tool)).toBeInTheDocument()
  })
})

describe('McpTab: outdated rows without a reason are unchanged', () => {
  it('an aged reading is checked once by itself, says how old it is, and shows no reason line', async () => {
    // Only Date is faked: react-query and the waits need real timers.
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(1_800_000_000 * 1000)
    mockApi.mcpServers.mockResolvedValue([server({ status: 'outdated', error: '', probedAt: 1_800_000_000 - 3600 })])
    let failRound: (e: Error) => void = () => {}
    mockApi.mcpProbe.mockReturnValue(new Promise((_ok, fail) => { failRound = fail }))
    renderMcpTab()
    const row = await findRow('vault-backed')
    await waitFor(() => expect(statusIn(row)).toHaveTextContent(/^Checking…$/), ROW_WAIT)

    // The check could not run, so the old reading stands, with its age.
    failRound(new Error('offline'))
    await waitFor(() => expect(statusIn(row)).toHaveTextContent(/^Not checked$/), ROW_WAIT)
    expect(reasonOf('vault-backed')).toBe('Last checked 1h ago.')
    expect((await details()).queryByTestId(REASON_ID)).toBeNull()
    expect(mockApi.mcpProbe).toHaveBeenCalledTimes(1)
  })

  it('a server stopped after failures says so, with no reason line and no check of its own', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({ status: 'outdated', error: '', probeFailures: 3, probeFailing: true }),
    ])
    renderMcpTab()
    expect(statusIn(await findRow('vault-backed'))).toHaveTextContent(/^Can't start$/)
    expect(groupOf('vault-backed')).toBe('attention')
    const open = await details()
    expect(open.getByTestId('mcp-checks-stopped')).toHaveTextContent(
      'Checks stopped after 3 failures. Reconnect starts them again. Chats can still try it.',
    )
    expect(open.queryByTestId(REASON_ID)).toBeNull()
    expect(mockApi.mcpProbe).not.toHaveBeenCalled()
  })

  it('an error row still renders its error, not the not-probed line', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'error', error: 'timeout after 15s' })])
    renderMcpTab()
    const open = await details()
    expect(open.getByTestId('mcp-probe-error')).toHaveTextContent('timeout after 15s')
    expect(open.queryByTestId(REASON_ID)).toBeNull()
  })
})

describe('McpTab: a secret:// server the gateway already routes', () => {
  it('says it starts with a chat and claims no health', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'routed', error: '' })])
    renderMcpTab()
    const status = statusIn(await findRow('vault-backed'))
    expect(status).toHaveTextContent(/^Not checked$/)
    expect(status).toHaveClass('text-muted')
    expect(status).toHaveAttribute('title', "It can't be checked from here. Chats can still use it.")
    expect(reasonOf('vault-backed')).toBe(STARTS_WITH_CHAT)
    expect(rowOf('vault-backed')).not.toHaveTextContent(/Connected|Can't/)
  })

  it('does not offer the guide on routing through the gateway', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ status: 'routed', error: '' })])
    renderMcpTab()
    const open = await details()
    expect(open.queryByTestId(REASON_ID)).toBeNull()
    expect(open.queryByRole('link', { name: ROUTING_GUIDE })).toBeNull()
  })
})
