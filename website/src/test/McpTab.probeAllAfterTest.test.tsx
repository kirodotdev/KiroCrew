import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { McpServer } from '../types'

/* A "Probe MCP servers" round reads each server once, early, and answers only
 * when its slowest server has. A Test or Retry server on one server that
 * answers in between is the newer reading of that server, so the late round
 * must not paint its older row back over it. */

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpDiscover: vi.fn(),
  mcpProbe: vi.fn(),
  mcpProbeOne: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../providers', () => ({
  useProvider: () => ({ displayName: 'kiro', labels: { pluginRegistryName: 'Packages' } }),
}))
vi.mock('../components/McpBrowserModal', () => ({ default: () => null }))

import McpTab from '../pages/overview/McpTab'

// Each wait covers one chain: a mocked api call resolving, React Query writing the
// list and the table re-rendering. None of them is timed; the bound only ends a lost run.
const ROW_WAIT = { timeout: 5000 }

const failing: McpServer = {
  name: 'alpha',
  command: 'alpha-cmd',
  status: 'error',
  error: 'connection refused',
  source: 'user',
  enabled: true,
  tools: [],
}
const slow: McpServer = { ...failing, name: 'beta', command: 'beta-cmd', status: 'ok', error: '', tools: ['fetch'] }

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><McpTab /></QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  vi.resetAllMocks()
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.mcpServers.mockResolvedValue([failing, slow])
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
  mockApi.mcpDiscover.mockResolvedValue({ servers: [] })
})

describe('McpTab: a probe round that answers after a Test', () => {
  it('keeps the tested row instead of the round\'s older reading of it', async () => {
    // The round has read alpha (still failing) and waits on slow server beta.
    let finishRound: (rows: McpServer[]) => void = () => {}
    mockApi.mcpProbe.mockReturnValue(new Promise<McpServer[]>(resolve => { finishRound = resolve }))
    mockApi.mcpProbeOne.mockResolvedValue({ ...failing, status: 'ok', error: '', tools: ['search'], probedAt: 1700000100 })

    renderTab()
    const alphaRow = (await screen.findByText('alpha', { selector: 'code' }, ROW_WAIT)).closest('tbody')!
    expect(within(alphaRow).getByText('connection refused')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Probe MCP servers' }))
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalled(), ROW_WAIT)

    // The person fixed alpha and tests it while the round still runs: it passes.
    fireEvent.click(within(alphaRow).getByRole('button', { name: 'Test' }))
    await waitFor(() => expect(within(alphaRow).queryByText('connection refused')).toBeNull(), ROW_WAIT)

    // The round now answers with the reading it took before the Test.
    finishRound([failing, { ...slow, tools: ['fetch', 'post'] }])
    // beta's new tool list is the round's answer reaching the page.
    const betaRow = (await screen.findByText('beta', { selector: 'code' }, ROW_WAIT)).closest('tbody')!
    await within(betaRow).findByText('2 tools', {}, ROW_WAIT)

    // alpha still shows the Test's newer reading.
    const alphaAfter = screen.getByText('alpha', { selector: 'code' }).closest('tbody')!
    expect(within(alphaAfter).queryByText('connection refused')).toBeNull()
  })

  it('keeps the row a Retry server released while the round ran', async () => {
    const quarantined: McpServer = { ...failing, status: 'outdated', error: '', probeFailures: 3, probeFailing: true }
    mockApi.mcpServers.mockResolvedValue([quarantined, slow])
    let finishRound: (rows: McpServer[]) => void = () => {}
    mockApi.mcpProbe.mockReturnValue(new Promise<McpServer[]>(resolve => { finishRound = resolve }))
    mockApi.mcpResetProbeFailures.mockResolvedValue({ ok: true, name: 'alpha', released: true })
    const released: McpServer = { ...failing, status: 'ok', error: '', tools: ['search'] }
    mockApi.mcpProbeOne.mockResolvedValue(released)

    renderTab()
    const retry = await screen.findByRole('button', { name: /Retry server/ }, ROW_WAIT)
    fireEvent.click(screen.getByRole('button', { name: 'Probe MCP servers' }))
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalled(), ROW_WAIT)

    // Retry server releases alpha and its probe passes; the gateway's list now says so
    // too. Its refetch is marked by beta's second tool, so it has landed before the round.
    mockApi.mcpServers.mockResolvedValue([released, { ...slow, tools: ['fetch', 'list'] }])
    fireEvent.click(retry)
    const betaRow = (await screen.findByText('beta', { selector: 'code' }, ROW_WAIT)).closest('tbody')!
    await within(betaRow).findByText('2 tools', {}, ROW_WAIT)
    expect(screen.queryByText('Quarantined')).toBeNull()

    // The round answers with the quarantined reading it took before the release;
    // beta's third tool marks the round's answer reaching the page.
    finishRound([quarantined, { ...slow, tools: ['fetch', 'list', 'post'] }])
    await within(betaRow).findByText('3 tools', {}, ROW_WAIT)
    expect(screen.queryByText('Quarantined')).toBeNull()
  })

  it('keeps a Retry server row whose clear was still running when the round started', async () => {
    const quarantined: McpServer = { ...failing, status: 'outdated', error: '', probeFailures: 3, probeFailing: true }
    mockApi.mcpServers.mockResolvedValue([quarantined, slow])
    let finishClear: () => void = () => {}
    mockApi.mcpResetProbeFailures.mockReturnValue(new Promise(resolve => { finishClear = () => resolve({ ok: true, name: 'alpha', released: true }) }))
    let finishRound: (rows: McpServer[]) => void = () => {}
    mockApi.mcpProbe.mockReturnValue(new Promise<McpServer[]>(resolve => { finishRound = resolve }))
    const released: McpServer = { ...failing, status: 'ok', error: '', tools: ['search'] }
    mockApi.mcpProbeOne.mockResolvedValue(released)

    renderTab()
    fireEvent.click(await screen.findByRole('button', { name: /Retry server/ }, ROW_WAIT))
    await waitFor(() => expect(mockApi.mcpResetProbeFailures).toHaveBeenCalled(), ROW_WAIT)
    fireEvent.click(screen.getByRole('button', { name: 'Probe MCP servers' }))
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalled(), ROW_WAIT)

    // The clear answers after the round started, so the one-server probe runs during it.
    mockApi.mcpServers.mockResolvedValue([released, { ...slow, tools: ['fetch', 'list'] }])
    finishClear()
    const betaRow = (await screen.findByText('beta', { selector: 'code' }, ROW_WAIT)).closest('tbody')!
    await within(betaRow).findByText('2 tools', {}, ROW_WAIT)
    expect(screen.queryByText('Quarantined')).toBeNull()

    finishRound([quarantined, { ...slow, tools: ['fetch', 'list', 'post'] }])
    await within(betaRow).findByText('3 tools', {}, ROW_WAIT)
    expect(screen.queryByText('Quarantined')).toBeNull()
  })

  it('takes the round\'s row when no Test answered during it', async () => {
    let finishRound: (rows: McpServer[]) => void = () => {}
    mockApi.mcpProbe.mockReturnValue(new Promise<McpServer[]>(resolve => { finishRound = resolve }))
    mockApi.mcpServers.mockResolvedValue([{ ...failing, status: 'ok', error: '' }, slow])

    renderTab()
    await screen.findByText('alpha', { selector: 'code' }, ROW_WAIT)
    fireEvent.click(screen.getByRole('button', { name: 'Probe MCP servers' }))
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalled(), ROW_WAIT)
    finishRound([failing, slow])

    const alphaRow = (await screen.findByText('alpha', { selector: 'code' }, ROW_WAIT)).closest('tbody')!
    expect(await within(alphaRow).findByText('connection refused', {}, ROW_WAIT)).toBeTruthy()
  })

  it('takes the round\'s row for a server tested before the round started', async () => {
    mockApi.mcpProbeOne.mockResolvedValue({ ...failing, status: 'ok', error: '' })
    let finishRound: (rows: McpServer[]) => void = () => {}
    mockApi.mcpProbe.mockReturnValue(new Promise<McpServer[]>(resolve => { finishRound = resolve }))

    renderTab()
    const alphaRow = (await screen.findByText('alpha', { selector: 'code' }, ROW_WAIT)).closest('tbody')!
    fireEvent.click(within(alphaRow).getByRole('button', { name: 'Test' }))
    await waitFor(() => expect(within(alphaRow).queryByText('connection refused')).toBeNull(), ROW_WAIT)
    await waitFor(() => expect(within(alphaRow).getByRole('button', { name: 'Test' })).toBeEnabled(), ROW_WAIT)

    fireEvent.click(screen.getByRole('button', { name: 'Probe MCP servers' }))
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalled(), ROW_WAIT)
    finishRound([failing, slow])

    const after = (await screen.findByText('alpha', { selector: 'code' }, ROW_WAIT)).closest('tbody')!
    expect(await within(after).findByText('connection refused', {}, ROW_WAIT)).toBeTruthy()
  })

  it('takes the round\'s row for a server whose Test started before the round and answered during it', async () => {
    // A local server's Test holds the same-process lock, so the round reads it after the Test.
    let finishTest: (row: McpServer) => void = () => {}
    mockApi.mcpProbeOne.mockReturnValue(new Promise<McpServer>(resolve => { finishTest = resolve }))
    let finishRound: (rows: McpServer[]) => void = () => {}
    mockApi.mcpProbe.mockReturnValue(new Promise<McpServer[]>(resolve => { finishRound = resolve }))

    renderTab()
    const alphaRow = (await screen.findByText('alpha', { selector: 'code' }, ROW_WAIT)).closest('tbody')!
    fireEvent.click(within(alphaRow).getByRole('button', { name: 'Test' }))
    await waitFor(() => expect(mockApi.mcpProbeOne).toHaveBeenCalled(), ROW_WAIT)
    fireEvent.click(screen.getByRole('button', { name: 'Probe MCP servers' }))
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalled(), ROW_WAIT)

    finishTest({ ...failing, status: 'ok', error: '' })
    await waitFor(() => expect(within(alphaRow).queryByText('connection refused')).toBeNull(), ROW_WAIT)

    finishRound([failing, slow])
    expect(await within(alphaRow).findByText('connection refused', {}, ROW_WAIT)).toBeTruthy()
  })
})
