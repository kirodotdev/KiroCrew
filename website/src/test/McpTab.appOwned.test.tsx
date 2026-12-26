import { describe, it, expect, vi, beforeEach } from 'vitest'
import { within } from '@testing-library/react'
import type { McpServer } from '../types'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { chatSwitch, closeMenu, findRow, openDetails, openRowMenu, renderMcpTab, scopeSwitch } from './McpTabTestUtils'

const server = (overrides: Partial<McpServer>): McpServer => ({
  name: 'chorus:chorus',
  command: 'chorus-mcp',
  status: 'ok',
  source: 'agent',
  enabled: true,
  tools: [],
  presence: { kirocrew: true, kiroGlobal: false },
  ...overrides,
})

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

describe("McpTab: an installed app's server", () => {
  // The agent rebuild re-derives the server from the app's manifest, so a removal
  // from here cannot stick: the page names the app instead and keeps the one
  // control that does work, its Kiro Crew switch.
  it('names its app, offers no Remove, and keeps a live Kiro Crew switch', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ app: 'chorus' })])
    renderMcpTab()
    expect(await findRow('chorus:chorus')).toHaveTextContent('From the chorus app')
    expect(chatSwitch('chorus:chorus')).not.toHaveAttribute('aria-disabled')
    const menu = await openRowMenu('chorus:chorus')
    expect(within(menu).getByRole('menuitem', { name: 'Reconnect' })).toBeInTheDocument()
    expect(within(menu).queryByRole('menuitem', { name: 'Remove' })).toBeNull()
    await closeMenu()

    const details = await openDetails('chorus:chorus')
    expect(within(details).getByTestId('mcp-not-removable')).toHaveTextContent(
      'It comes with the chorus app. Remove the app to remove it.',
    )
    expect(within(details).queryByRole('button', { name: 'Remove' })).toBeNull()
    expect(scopeSwitch('kirocrew')).not.toHaveAttribute('aria-disabled')
  })

  it('a colon in the name alone is not app ownership', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ name: 'npm:foo' })])
    renderMcpTab()
    expect(await findRow('npm:foo')).not.toHaveTextContent(/From the .* app/)
    const menu = await openRowMenu('npm:foo')
    expect(within(menu).getByRole('menuitem', { name: 'Remove' })).toBeInTheDocument()
    await closeMenu()

    const details = await openDetails('npm:foo')
    expect(within(details).queryByTestId('mcp-not-removable')).toBeNull()
    expect(within(details).getByRole('button', { name: 'Remove' })).toBeInTheDocument()
  })
})
