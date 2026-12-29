// An edit made on the MCP Servers list while an Apply is still running must stay staged
// when that Apply finishes; only the draft the Apply submitted is cleared.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent, within } from '@testing-library/react'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpApply: vi.fn(),
  mcpToolGrants: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
  mcpGatewayStatus: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi, ApiError: class ApiError extends Error {} }))

import { applyButton, chooseToolRule, openDetails, pressScope, renderMcpTab, scopeSwitch, stagedBar } from './McpTabTestUtils'
import { MCP_STAGED_CHANGES_KEY } from '../hooks/useMcpStagedChangesMemory'

const server = (name: string, presence = { kirocrew: true, kiroGlobal: false }) => ({
  name,
  command: `/x/${name}`,
  status: 'ok',
  tools: ['send'],
  source: 'kirocrew',
  enabled: true,
  disabledTools: [],
  presence,
})

const renderTab = () => renderMcpTab({ staleTime: Infinity })
const storedDraft = () => JSON.parse(sessionStorage.getItem(MCP_STAGED_CHANGES_KEY) || '{}')

/** Turns one tool of a server on ("ask") or off, in its details. */
async function setTool(name: string, rule: 'ask' | 'off') {
  await openDetails(name)
  chooseToolRule('send', rule)
}

// Presses Apply and holds the request open; returns the finisher.
async function holdApply() {
  let finish: (v: { applied: number }) => void = () => {}
  mockApi.mcpApply.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await screen.findByTestId('mcp-staged-bar')
  fireEvent.click(applyButton())
  await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(1))
  return (v: { applied: number }) => finish(v)
}

// Starts an Apply of alpha's Kiro global scope and holds it open; returns the finisher.
async function startHeldApply() {
  await pressScope('alpha', 'kiroGlobal')
  return holdApply()
}

// Once the first Apply has settled and the list reloaded, presses Apply again and
// returns what that second Apply sent.
async function applyAgain() {
  await waitFor(() => expect(mockApi.mcpServers.mock.calls.length).toBeGreaterThan(1))
  await waitFor(() => expect(applyButton()).toBeEnabled())
  fireEvent.click(applyButton())
  await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(2))
  return mockApi.mcpApply.mock.calls[1][0]
}

// The list the server reports once the first Apply has written alpha's Kiro global scope.
const listAfterFirstApply = () => [
  server('alpha', { kirocrew: true, kiroGlobal: true }),
  server('beta'),
]

beforeEach(() => {
  sessionStorage.clear()
  vi.resetAllMocks()
  mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta')])
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.mcpApply.mockResolvedValue({ applied: 1 })
  mockApi.mcpToolGrants.mockResolvedValue({ grants: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  mockApi.mcpGatewayStatus.mockResolvedValue({ enabled: false })
})

describe('McpTab — an edit made while an Apply runs stays staged', () => {
  it('keeps another server\'s scope toggle staged, and sends it on the next Apply', async () => {
    renderTab()
    const finish = await startHeldApply()
    await pressScope('beta', 'kiroGlobal')

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'beta', kirocrew: true, kiroGlobal: true }),
    ])
  })

  it('keeps another server\'s scope toggle staged also after a reload', async () => {
    const first = renderTab()
    const finish = await startHeldApply()
    await pressScope('beta', 'kirocrew')

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    await waitFor(() => expect(mockApi.mcpServers.mock.calls.length).toBeGreaterThan(1))
    await waitFor(() => expect(storedDraft().pending).toEqual({ beta: { scopes: { kirocrew: false } } }))
    expect(stagedBar()).toHaveTextContent('1 change not applied yet')

    first.unmount()
    renderTab()
    await openDetails('beta')
    expect(scopeSwitch('kirocrew')).toHaveAttribute('aria-checked', 'false')
    expect(stagedBar()).toHaveTextContent('1 change not applied yet')
  })

  it('keeps a second scope toggled on the same server, and drops the scope the Apply wrote', async () => {
    renderTab()
    const finish = await startHeldApply()
    fireEvent.click(scopeSwitch('kirocrew'))

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    await waitFor(() => expect(storedDraft().pending).toEqual({ alpha: { scopes: { kirocrew: false } } }))
    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'alpha', kirocrew: false, kiroGlobal: true }),
    ])
  })

  it('builds an Apply pressed before the list reloads on what the first Apply wrote', async () => {
    renderTab()
    const finish = await startHeldApply()
    fireEvent.click(scopeSwitch('kirocrew'))

    let reload: (list: ReturnType<typeof listAfterFirstApply>) => void = () => {}
    mockApi.mcpServers.mockImplementation(() => new Promise(resolve => { reload = resolve }))
    finish({ applied: 1 })

    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'alpha', kirocrew: false, kiroGlobal: true }),
    ])
    reload(listAfterFirstApply())
  })

  it('keeps a switch turned back while the Apply runs, so the next Apply undoes what it wrote', async () => {
    renderTab()
    const finish = await startHeldApply()
    fireEvent.click(scopeSwitch('kiroGlobal'))

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'alpha', kirocrew: true, kiroGlobal: false }),
    ])
  })

  it('keeps a tool turned back while the Apply runs, so the next Apply undoes what it wrote', async () => {
    renderTab()
    await setTool('beta', 'off')
    // A scope in the same Apply, so the list it folds into really changes.
    await pressScope('alpha', 'kiroGlobal')
    const finish = await holdApply()
    await setTool('beta', 'ask')

    let reload: (list: unknown[]) => void = () => {}
    mockApi.mcpServers.mockImplementation(() => new Promise(resolve => { reload = resolve }))
    finish({ applied: 1 })

    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'beta', toolOverrides: { send: true } }),
    ])
    reload([server('alpha', { kirocrew: true, kiroGlobal: true }), { ...server('beta'), disabledTools: ['send'] }])
  })

  it('keeps a tool toggled on another server, and sends it on the next Apply', async () => {
    renderTab()
    const finish = await startHeldApply()
    await setTool('beta', 'off')

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'beta', toolOverrides: { send: false } }),
    ])
  })

  it('keeps the whole draft staged when the Apply fails, and says what failed', async () => {
    renderTab()
    let fail: (e: Error) => void = () => {}
    mockApi.mcpApply.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
    await pressScope('alpha', 'kiroGlobal')
    fireEvent.click(applyButton())
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(1))
    await pressScope('beta', 'kiroGlobal')
    const scroll = vi.spyOn(Element.prototype, 'scrollIntoView')
    fail(new Error('write failed'))

    const error = await screen.findByTestId('mcp-apply-error')
    expect(error).toHaveTextContent('write failed')
    // Apply is at the bottom of the window; the list can be long.
    expect(scroll.mock.contexts.some(el => (el as Element).contains(error))).toBe(true)
    await waitFor(() => expect(applyButton()).toBeEnabled())
    await waitFor(() =>
      expect(storedDraft().pending).toEqual({
        alpha: { scopes: { kiroGlobal: true } },
        beta: { scopes: { kiroGlobal: true } },
      }),
    )
  })

  it('still clears everything when nothing was staged during the Apply', async () => {
    renderTab()
    const finish = await startHeldApply()
    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })
    await waitFor(() => expect(stagedBar()).toBeNull())
    await waitFor(() => expect(storedDraft()).toEqual({ pending: {}, pendingTools: {} }))
  })

  it('offers no Remove while an Apply runs, so the two never write the config at once', async () => {
    renderTab()
    const finish = await startHeldApply()
    const remove = () => within(screen.getByTestId('mcp-server-detail')).getByRole('button', { name: 'Remove' })
    expect(remove()).toBeDisabled()
    finish({ applied: 1 })
    await waitFor(() => expect(remove()).toBeEnabled())
  })
})
