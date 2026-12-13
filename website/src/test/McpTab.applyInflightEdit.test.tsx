// An edit made on the MCP Servers list while an Apply is still running must stay staged
// when that Apply finishes; only the draft the Apply submitted is cleared.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpApply: vi.fn(),
  mcpProbe: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
  mcpGatewayStatus: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi, ApiError: class ApiError extends Error {} }))
vi.mock('../providers', () => ({
  useProvider: () => ({ displayName: 'kiro', labels: { pluginRegistryName: 'Packages' } }),
}))
vi.mock('../components/McpBrowserModal', () => ({ default: () => null }))

import McpTab from '../pages/overview/McpTab'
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

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><McpTab /></QueryClientProvider>
    </MemoryRouter>,
  )
}

const row = (name: string) => screen.getByText(name, { selector: 'code' }).closest('tr')!
const kiroSwitch = async (name: string) =>
  within(await waitFor(() => row(name))).findByRole('switch', { name: /Kiro:/ })
const kirocrewSwitch = async (name: string) =>
  within(await waitFor(() => row(name))).findByRole('switch', { name: /Kiro Crew:/ })

// Starts an Apply of alpha's Kiro global scope and holds it open; returns the finisher.
async function startHeldApply() {
  let finish: (v: { applied: number }) => void = () => {}
  mockApi.mcpApply.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  fireEvent.click(await kiroSwitch('alpha'))
  fireEvent.click(await screen.findByRole('button', { name: /^Apply/ }))
  await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(1))
  return (v: { applied: number }) => finish(v)
}

// Once the first Apply has settled and the list reloaded, presses Apply again and
// returns what that second Apply sent.
async function applyAgain() {
  await waitFor(() => expect(mockApi.mcpServers.mock.calls.length).toBeGreaterThan(1))
  await waitFor(() => expect(screen.getByRole('button', { name: /^Apply/ })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: /^Apply/ }))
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
  mockApi.kirocrewConfig.mockResolvedValue({})
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  mockApi.mcpGatewayStatus.mockResolvedValue({ enabled: false })
})

describe('McpTab — an edit made while an Apply runs stays staged', () => {
  it('keeps another server\'s scope toggle staged, and sends it on the next Apply', async () => {
    renderTab()
    const finish = await startHeldApply()
    fireEvent.click(await kiroSwitch('beta'))

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'beta', kirocrew: true, kiroGlobal: true }),
    ])
  })

  it('keeps another server\'s staged uninstall, also after a reload', async () => {
    const first = renderTab()
    const finish = await startHeldApply()
    fireEvent.click(await within(await waitFor(() => row('beta'))).findByRole('button', { name: 'Uninstall' }))
    expect(await within(row('beta')).findByRole('button', { name: 'Undo' })).toBeInTheDocument()

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    await waitFor(() => expect(mockApi.mcpServers.mock.calls.length).toBeGreaterThan(1))
    expect(await within(row('beta')).findByRole('button', { name: 'Undo' })).toBeInTheDocument()
    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem(MCP_STAGED_CHANGES_KEY) || '{}').pending).toEqual({ beta: { uninstall: true } }),
    )

    first.unmount()
    renderTab()
    expect(await within(await waitFor(() => row('beta'))).findByRole('button', { name: 'Undo' })).toBeInTheDocument()
  })

  it('keeps a second scope toggled on the same server, and drops the scope the Apply wrote', async () => {
    renderTab()
    const finish = await startHeldApply()
    fireEvent.click(await kirocrewSwitch('alpha'))

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem(MCP_STAGED_CHANGES_KEY) || '{}').pending).toEqual({ alpha: { scopes: { kirocrew: false } } }),
    )
    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'alpha', kirocrew: false, kiroGlobal: true }),
    ])
  })

  it('builds an Apply pressed before the list reloads on what the first Apply wrote', async () => {
    renderTab()
    const finish = await startHeldApply()
    fireEvent.click(await kirocrewSwitch('alpha'))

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
    fireEvent.click(await kiroSwitch('alpha'))

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'alpha', kirocrew: true, kiroGlobal: false }),
    ])
  })

  it('keeps a tool turned back while the Apply runs, so the next Apply undoes what it wrote', async () => {
    renderTab()
    let finish: (v: { applied: number }) => void = () => {}
    mockApi.mcpApply.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    fireEvent.click(within(await waitFor(() => row('beta'))).getByRole('button', { name: /1 tool/ }))
    const send = () => within(row('beta').nextElementSibling as HTMLElement).findByRole('button', { name: 'send' })
    fireEvent.click(await send())
    // A scope in the same Apply, so the list it folds into really changes.
    fireEvent.click(await kiroSwitch('alpha'))
    fireEvent.click(await screen.findByRole('button', { name: /^Apply/ }))
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(1))
    fireEvent.click(await send())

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
    fireEvent.click(within(row('beta')).getByRole('button', { name: /1 tool/ }))
    fireEvent.click(await within(row('beta').nextElementSibling as HTMLElement).findByRole('button', { name: 'send' }))

    mockApi.mcpServers.mockResolvedValue(listAfterFirstApply())
    finish({ applied: 1 })

    expect(await applyAgain()).toEqual([
      expect.objectContaining({ name: 'beta', toolOverrides: { send: false } }),
    ])
  })

  it('keeps the whole draft staged when the Apply fails', async () => {
    renderTab()
    let fail: (e: Error) => void = () => {}
    mockApi.mcpApply.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
    fireEvent.click(await kiroSwitch('alpha'))
    fireEvent.click(await screen.findByRole('button', { name: /^Apply/ }))
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledTimes(1))
    fireEvent.click(await kiroSwitch('beta'))
    fail(new Error('write failed'))

    await waitFor(() => expect(screen.getByRole('button', { name: /^Apply/ })).toBeEnabled())
    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem(MCP_STAGED_CHANGES_KEY) || '{}').pending).toEqual({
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
    await waitFor(() => expect(screen.queryByRole('button', { name: /Discard/ })).toBeNull())
    await waitFor(() => expect(JSON.parse(sessionStorage.getItem(MCP_STAGED_CHANGES_KEY) || '{}')).toEqual({ pending: {}, pendingTools: {} }))
  })
})
