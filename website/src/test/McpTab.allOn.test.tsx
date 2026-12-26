import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, fireEvent, waitFor } from '@testing-library/react'
import type { McpServer, McpApplyChange } from '../types'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpApply: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
  mcpGatewayStatus: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi, ApiError: class ApiError extends Error {} }))

import { applyButton, chatSwitch, closeMenu, findRow, renderMcpTab, stagedBar } from './McpTabTestUtils'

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

const switchAll = () => screen.getByTestId('mcp-switch-all')

/** A Switch all menu item, opening the menu first when it is closed. Radix opens a
 *  dropdown on a primary-button pointerdown, as in AllTabsMenu.test.tsx. */
const menuItem = (id: string): HTMLElement => {
  if (!screen.queryByTestId(id)) {
    act(() => { fireEvent.pointerDown(switchAll(), { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
  }
  return screen.getByTestId(id)
}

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
    renderMcpTab()
    await findRow('weather')

    expect(allOn()).toHaveTextContent(/^All on$/)
    expect(screen.getByTestId('mcp-all-on-note')).not.toHaveTextContent('Nothing here for All on to turn back on.')
    fireEvent.click(allOn())

    expect(allOn()).toHaveAttribute('aria-disabled', 'true')
    await closeMenu()
    expect(chatSwitch('weather')).toHaveAttribute('aria-checked', 'true')
    expect(chatSwitch('core')).toHaveAttribute('aria-checked', 'true')
    expect(chatSwitch('notes:notes')).toHaveAttribute('aria-checked', 'true')
    expect(chatSwitch('fresh-install')).toHaveAttribute('aria-checked', 'false')
    expect(stagedBar()).toHaveTextContent('3 changes not applied yet')
    fireEvent.click(applyButton())
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(1))
    const sent = mockApi.mcpApply.mock.calls[0][0] as McpApplyChange[]
    expect(Object.fromEntries(sent.map(c => [c.name, c.kirocrew]))).toEqual({
      weather: true, core: true, 'notes:notes': true,
    })
  })

  it('undoes an All off that is not applied yet', async () => {
    mockApi.mcpServers.mockResolvedValue([server('weather'), server('notes'), server('fresh-install', off)])
    renderMcpTab()
    await findRow('weather')
    expect(allOn()).toHaveAttribute('aria-disabled', 'true')

    fireEvent.click(menuItem('mcp-all-off'))
    expect(stagedBar()).toHaveTextContent('2 changes not applied yet')
    fireEvent.click(allOn())

    expect(stagedBar()).toBeNull()
    expect(allOn()).toHaveAttribute('aria-disabled', 'true')
    await closeMenu()
    expect(chatSwitch('weather')).toHaveAttribute('aria-checked', 'true')
    expect(chatSwitch('fresh-install')).toHaveAttribute('aria-checked', 'false')
  })

  it('keeps the All on label and says in the menu what it turns back on, and that there is nothing here for it to, when neither item would stage anything', async () => {
    // A built-in that is on and a server switched off before the record existed.
    mockApi.mcpServers.mockResolvedValue([server('core', { builtin: true }), server('weather', off)])
    renderMcpTab()
    await findRow('weather')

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
