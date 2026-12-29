import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpToolGrants: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { openDetails, renderMcpTab, toolRule } from './McpTabTestUtils'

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

const toolsPanel = async () => within(await openDetails('notes-mcp')).getByTestId('mcp-tools-panel')

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.mcpToolGrants.mockResolvedValue({ grants: [] })
})

describe('McpTab — a tool the server removed after it was turned off', () => {
  it('is neither listed nor counted', async () => {
    mockApi.mcpServers.mockResolvedValue([SERVER])
    renderMcpTab({ staleTime: Infinity })
    const panel = await toolsPanel()
    expect(within(panel).getByRole('heading', { name: 'Tools 2' })).toBeInTheDocument()
    expect(within(panel).getAllByRole('combobox')).toHaveLength(2)
    expect(within(panel).queryByText('old_a')).toBeNull()
    await waitFor(() => expect(toolRule('read_file')).toHaveValue('ask'))
    expect(toolRule('write_file')).toHaveValue('ask')
  })

  it('leaves a tool the server still lists reading Off', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...SERVER, disabledTools: ['write_file', 'old_a'] }])
    renderMcpTab({ staleTime: Infinity })
    await toolsPanel()
    expect(toolRule('write_file')).toHaveValue('off')
    await waitFor(() => expect(toolRule('read_file')).toHaveValue('ask'))
    expect(screen.queryByText('old_a')).toBeNull()
  })
})
