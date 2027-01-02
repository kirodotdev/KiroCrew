import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent, within } from '@testing-library/react'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpApply: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { applyButton, openDetails, renderMcpTab } from './McpTabTestUtils'

const SERVER = {
  name: 'aws-outlook-mcp',
  command: '/x/aws-outlook-mcp',
  status: 'ok',
  tools: ['send'],
  source: 'agent',
  enabled: true,
  disabledTools: [],
  presence: { kirocrew: true, kiroGlobal: true, ccGlobal: false },
}

/** Where the open server is on, once the scopes have loaded. */
async function onIn() {
  const details = await openDetails('aws-outlook-mcp')
  await waitFor(() => expect(mockApi.mcpGlobalScopes).toHaveBeenCalled())
  return within(details)
}

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpServers.mockResolvedValue([SERVER])
  mockApi.mcpApply.mockResolvedValue({ applied: 1 })
})

describe('McpTab — provider scopes from the seam', () => {
  it('shows only the core scopes when no provider scope is configured', async () => {
    mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
    renderMcpTab({ staleTime: Infinity })
    const details = await onIn()
    expect(details.getByRole('switch', { name: 'Kiro CLI and IDE' })).toBeInTheDocument()
    expect(details.getAllByRole('switch')).toHaveLength(2)
    expect(details.queryByRole('switch', { name: /Claude/ })).toBeNull()
  })

  it('re-surfaces a companion scope when the seam contributes one', async () => {
    mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [{ id: 'ccGlobal', label: 'Claude' }] })
    renderMcpTab({ staleTime: Infinity })
    const details = await onIn()
    expect(await details.findByRole('switch', { name: 'Claude' })).toHaveAttribute('aria-checked', 'false')
  })

  it('toggling the companion scope and applying sends its <id>Global presence', async () => {
    mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [{ id: 'ccGlobal', label: 'Claude' }] })
    renderMcpTab({ staleTime: Infinity })

    // ccGlobal starts off (presence.ccGlobal === false) → click to enable.
    fireEvent.click(await (await onIn()).findByRole('switch', { name: 'Claude' }))

    // The staged change surfaces the Apply button; commit it.
    await screen.findByTestId('mcp-staged-bar')
    fireEvent.click(applyButton())

    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalled())
    const changes = mockApi.mcpApply.mock.calls[0][0]
    expect(changes).toHaveLength(1)
    // Core scopes preserved, companion scope enabled.
    expect(changes[0]).toMatchObject({
      name: 'aws-outlook-mcp',
      kirocrew: true,
      kiroGlobal: true,
      ccGlobal: true,
    })
  })
})
