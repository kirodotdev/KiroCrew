import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, within } from '@testing-library/react'
import type { McpServer } from '../types'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { chatSwitch, closeMenu, findRow, openDetails, openRowMenu, renderMcpTab, scopeSwitch, stagedBar } from './McpTabTestUtils'

const server = (overrides: Partial<McpServer>): McpServer => ({
  name: 'kirocrew-core',
  command: 'kirocrew',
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

describe('McpTab: a built-in Kiro Crew server', () => {
  it('locks its Kiro Crew switch on, says why, and offers no Remove', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ builtin: true })])
    renderMcpTab()
    expect(await findRow('kirocrew-core')).toHaveTextContent('Built in')
    const sw = chatSwitch('kirocrew-core')
    expect(sw).toHaveAttribute('aria-disabled', 'true')
    expect(sw).toHaveAttribute('aria-checked', 'true')
    // Locked means locked: a press stages nothing.
    fireEvent.click(sw)
    expect(sw).toHaveAttribute('aria-checked', 'true')
    expect(stagedBar()).toBeNull()
    const menu = await openRowMenu('kirocrew-core')
    expect(within(menu).queryByRole('menuitem', { name: 'Remove' })).toBeNull()
    await closeMenu()

    const details = await openDetails('kirocrew-core')
    expect(scopeSwitch('kirocrew')).toHaveAttribute('aria-disabled', 'true')
    expect(scopeSwitch('kirocrew')).toHaveAttribute('aria-checked', 'true')
    expect(scopeSwitch('kirocrew').closest('[title]')?.getAttribute('title')).toMatch(/cannot be turned off/)
    // In words, not only in a tip a keyboard or a finger never reaches.
    expect(within(details).getByTestId('mcp-not-removable')).toHaveTextContent('Kiro Crew needs it, so it stays on.')
    expect(within(details).queryByRole('button', { name: 'Remove' })).toBeNull()
    // Only that switch is locked: sharing it with the Kiro CLI and IDE is a choice.
    expect(scopeSwitch('kiroGlobal')).not.toHaveAttribute('aria-disabled')
  })

  it('keeps a live switch when it is already off, and a staged turn-on can be clicked back', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({ builtin: true, enabled: false, status: 'disabled', disabledIn: 'kirocrew', presence: { kirocrew: false, kiroGlobal: false } }),
    ])
    renderMcpTab()
    await findRow('kirocrew-core')
    expect(chatSwitch('kirocrew-core')).not.toHaveAttribute('aria-disabled')
    expect(chatSwitch('kirocrew-core')).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(chatSwitch('kirocrew-core'))
    expect(chatSwitch('kirocrew-core')).not.toHaveAttribute('aria-disabled')
    expect(chatSwitch('kirocrew-core')).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(chatSwitch('kirocrew-core'))
    expect(chatSwitch('kirocrew-core')).toHaveAttribute('aria-checked', 'false')
    expect(stagedBar()).toBeNull()
  })
})

describe('McpTab: a third-party server', () => {
  it('keeps its live switch and Remove, and is not called built in', async () => {
    mockApi.mcpServers.mockResolvedValue([server({ name: 'weather', builtin: false })])
    renderMcpTab()
    expect(await findRow('weather')).not.toHaveTextContent('Built in')
    expect(chatSwitch('weather')).not.toHaveAttribute('aria-disabled')
    const menu = await openRowMenu('weather')
    expect(within(menu).getByRole('menuitem', { name: 'Remove' })).toBeInTheDocument()
    await closeMenu()

    const details = await openDetails('weather')
    expect(scopeSwitch('kirocrew')).not.toHaveAttribute('aria-disabled')
    expect(scopeSwitch('kirocrew').closest('[title]')).toBeNull()
    expect(within(details).queryByTestId('mcp-not-removable')).toBeNull()
    expect(within(details).getByRole('button', { name: 'Remove' })).toBeInTheDocument()
  })
})
