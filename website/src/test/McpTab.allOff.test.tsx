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

import { applyButton, chatSwitch, closeMenu, findRow, queryRow, renderMcpTab, stagedBar } from './McpTabTestUtils'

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

const allOff = () => menuItem('mcp-all-off')

/** The changes the one Apply sent, by server name. */
async function applied(): Promise<Record<string, McpApplyChange>> {
  fireEvent.click(applyButton())
  await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(1))
  const changes = mockApi.mcpApply.mock.calls[0][0] as McpApplyChange[]
  return Object.fromEntries(changes.map(c => [c.name, c]))
}

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.mcpApply.mockResolvedValue({ applied: 1 })
  mockApi.kirocrewConfig.mockResolvedValue({})
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  mockApi.mcpGatewayStatus.mockResolvedValue({ enabled: false })
})

describe('McpTab: All off stages every listed Kiro Crew switch off', () => {
  it('stages each live switch off and leaves built-in, shared-disabled, blocked and off rows', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server('weather'),
      server('notes'),
      server('core', { builtin: true }),
      server('figma', { enabled: false, status: 'disabled', disabledIn: 'shared' }),
      server('refused', { policyBlocked: 'Not on the approved list.' }),
      server('fresh-install', off),
    ])
    renderMcpTab()
    await findRow('weather')

    fireEvent.click(allOff())

    expect(allOff()).toHaveAttribute('aria-disabled', 'true')
    await closeMenu()
    expect(chatSwitch('weather')).toHaveAttribute('aria-checked', 'false')
    expect(chatSwitch('notes')).toHaveAttribute('aria-checked', 'false')
    expect(chatSwitch('core')).toHaveAttribute('aria-checked', 'true')
    expect(chatSwitch('fresh-install')).toHaveAttribute('aria-checked', 'false')
    expect(stagedBar()).toHaveTextContent('2 changes not applied yet')
    const sent = await applied()
    expect(Object.keys(sent).sort()).toEqual(['notes', 'weather'])
    expect(sent.weather.kirocrew).toBe(false)
    expect(sent.notes.kirocrew).toBe(false)
  })

  it('stages only the rows the search shows', async () => {
    mockApi.mcpServers.mockResolvedValue([server('weather'), server('weather-alerts'), server('notes')])
    renderMcpTab()
    await findRow('weather')

    fireEvent.change(screen.getByPlaceholderText(/Filter servers or tools/), { target: { value: 'weather' } })
    expect(queryRow('notes')).toBeNull()
    fireEvent.click(allOff())

    expect(stagedBar()).toHaveTextContent('2 changes not applied yet')
    const sent = await applied()
    expect(Object.keys(sent).sort()).toEqual(['weather', 'weather-alerts'])
    expect(Object.values(sent).map(c => c.kirocrew)).toEqual([false, false])
  })

  it('is disabled when every listed switch is already off, and while Apply runs', async () => {
    mockApi.mcpServers.mockResolvedValue([server('weather'), server('notes', off)])
    let finish: (v: { applied: number }) => void = () => {}
    mockApi.mcpApply.mockReturnValue(new Promise(resolve => { finish = resolve }))
    renderMcpTab()
    await findRow('weather')
    expect(allOff()).not.toHaveAttribute('aria-disabled')
    await closeMenu()

    fireEvent.click(chatSwitch('notes'))
    expect(stagedBar()).toHaveTextContent('1 change not applied yet')
    fireEvent.click(applyButton())
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(switchAll()).toBeDisabled())

    finish({ applied: 1 })
    await waitFor(() => expect(stagedBar()).toBeNull())
    await waitFor(() => expect(switchAll()).not.toBeDisabled())
    fireEvent.click(allOff())
    expect(allOff()).toHaveAttribute('aria-disabled', 'true')
  })
})
