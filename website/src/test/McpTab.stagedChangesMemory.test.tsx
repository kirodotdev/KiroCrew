// #25962: opening a chat unmounts Customize, so changes staged on MCP Servers
// but not yet applied must come back when the page mounts again in the same tab.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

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

import McpTab from '../pages/overview/McpTab'
import { applyButton, chatSwitch, findRow, pressScope, renderMcpTab, stagedBar } from './McpTabTestUtils'
import { MCP_STAGED_CHANGES_KEY } from '../hooks/useMcpStagedChangesMemory'
import { McpStagedEditsProvider, useMcpHandoffWouldLoseEdits } from '../pages/connections/mcpStagedEditsContext'

const server = (name: string) => ({
  name,
  command: `/x/${name}`,
  status: 'ok',
  tools: ['send'],
  source: 'kirocrew',
  enabled: true,
  disabledTools: [],
  presence: { kirocrew: true, kiroGlobal: false },
})

const renderTab = () => renderMcpTab({ staleTime: Infinity })
const storedDraft = () => JSON.parse(sessionStorage.getItem(MCP_STAGED_CHANGES_KEY) || '{}')
const store = (draft: object) => sessionStorage.setItem(MCP_STAGED_CHANGES_KEY, JSON.stringify(draft))

beforeEach(() => {
  vi.resetAllMocks()
  mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta')])
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.mcpApply.mockResolvedValue({ applied: 1 })
  mockApi.kirocrewConfig.mockResolvedValue({})
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  mockApi.mcpGatewayStatus.mockResolvedValue({ enabled: false })
})

describe('McpTab — staged changes survive leaving the page (#25962)', () => {
  it('clears the page\'s staged-edits flag when the list unmounts', async () => {
    function Flag() {
      return <div data-testid="staged-flag">{String(useMcpHandoffWouldLoseEdits())}</div>
    }
    function Page({ showList }: { showList: boolean }) {
      return <McpStagedEditsProvider>{showList && <McpTab />}<Flag /></McpStagedEditsProvider>
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tree = (showList: boolean) => (
      <MemoryRouter><QueryClientProvider client={qc}><Page showList={showList} /></QueryClientProvider></MemoryRouter>
    )
    const view = render(tree(true))
    await findRow('alpha')
    fireEvent.click(chatSwitch('alpha'))
    await waitFor(() => expect(screen.getByTestId('staged-flag')).toHaveTextContent('true'))
    view.rerender(tree(false))
    await waitFor(() => expect(screen.getByTestId('staged-flag')).toHaveTextContent('false'))
  })

  it('keeps only the change that no file took when the others were saved', async () => {
    store({ pending: { alpha: { scopes: { kiroGlobal: true } }, beta: { scopes: { kiroGlobal: true } } }, pendingTools: { beta: { send: false } } })
    renderTab()
    await findRow('alpha')
    expect(stagedBar()).toHaveTextContent('2 changes not applied yet')
    mockApi.mcpApply.mockRejectedValueOnce(new Error('Not saved for alpha'))
    mockApi.mcpServers.mockResolvedValue([server('alpha'), { ...server('beta'), disabledTools: ['send'], presence: { kirocrew: true, kiroGlobal: true } }])
    fireEvent.click(applyButton())
    await waitFor(() => expect(stagedBar()).toHaveTextContent('1 change not applied yet'))
    expect(screen.getByTestId('mcp-apply-error')).toHaveTextContent('Not saved for alpha')
    expect(storedDraft()).toEqual({ pending: { alpha: { scopes: { kiroGlobal: true } } }, pendingTools: {} })
  })

  it('brings a staged scope toggle back after an unmount and applies it', async () => {
    const first = renderTab()
    await pressScope('alpha', 'kiroGlobal')
    expect(await screen.findByTestId('mcp-staged-bar')).toBeInTheDocument()
    first.unmount()

    renderTab()
    await screen.findByTestId('mcp-staged-bar')
    fireEvent.click(applyButton())
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalled())
    expect(mockApi.mcpApply.mock.calls[0][0]).toEqual([
      expect.objectContaining({ name: 'alpha', kirocrew: true, kiroGlobal: true }),
    ])
  })

  it('brings a staged switch back on its row, and Discard clears the stored copy', async () => {
    const first = renderTab()
    await findRow('beta')
    fireEvent.click(chatSwitch('beta'))
    expect(chatSwitch('beta')).toHaveAttribute('aria-checked', 'false')
    first.unmount()

    const second = renderTab()
    await findRow('beta')
    expect(chatSwitch('beta')).toHaveAttribute('aria-checked', 'false')
    expect(stagedBar()).toHaveTextContent('1 change not applied yet')
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
    await waitFor(() => expect(stagedBar()).toBeNull())
    expect(chatSwitch('beta')).toHaveAttribute('aria-checked', 'true')
    second.unmount()

    renderTab()
    await findRow('beta')
    expect(chatSwitch('beta')).toHaveAttribute('aria-checked', 'true')
    expect(stagedBar()).toBeNull()
  })

  it('does not bring back changes an Apply finished writing after the page unmounted', async () => {
    let finish: (v: { applied: number }) => void = () => {}
    mockApi.mcpApply.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const first = renderTab()
    await pressScope('alpha', 'kiroGlobal')
    fireEvent.click(applyButton())
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalled())
    first.unmount()
    finish({ applied: 1 })
    await waitFor(() => expect(storedDraft()).toEqual({}))

    renderTab()
    await findRow('alpha')
    expect(stagedBar()).toBeNull()
  })

  it('keeps a change staged on a later visit when an earlier Apply finishes', async () => {
    let finish: (v: { applied: number }) => void = () => {}
    mockApi.mcpApply.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const first = renderTab()
    const settled = vi.spyOn(first.qc, 'invalidateQueries')
    await pressScope('alpha', 'kiroGlobal')
    fireEvent.click(applyButton())
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalled())
    first.unmount()

    // Back while the Apply is still running: turn beta off, leave again.
    const second = renderTab()
    await findRow('beta')
    fireEvent.click(chatSwitch('beta'))
    expect(chatSwitch('beta')).toHaveAttribute('aria-checked', 'false')
    second.unmount()
    finish({ applied: 1 })
    // The first mount's success handler has run once it invalidates the list.
    await waitFor(() => expect(settled).toHaveBeenCalled())

    // The Apply wrote alpha's Kiro global scope, so the list now carries it.
    mockApi.mcpServers.mockResolvedValue([
      { ...server('alpha'), presence: { kirocrew: true, kiroGlobal: true } },
      server('beta'),
    ])
    renderTab()
    await findRow('beta')
    expect(chatSwitch('beta')).toHaveAttribute('aria-checked', 'false')
    await waitFor(() => expect(storedDraft().pending).toEqual({ beta: { scopes: { kirocrew: false } } }))
  })

  it('drops restored entries the saved config already matches or whose server is gone', async () => {
    store({
      pending: { gone: { scopes: { kirocrew: false } }, alpha: { scopes: { kiroGlobal: false } } },
      pendingTools: { beta: { send: true }, gone: { send: false } },
    })
    renderTab()
    await findRow('alpha')
    await waitFor(() => expect(storedDraft()).toEqual({ pending: {}, pendingTools: {} }))
    expect(stagedBar()).toBeNull()
  })

  it('never resubmits an uninstall an older page staged, and keeps what is staged beside it', async () => {
    // Remove asks and acts at once now, so a stored uninstall is one nobody has
    // confirmed on this page.
    store({
      pending: { alpha: { uninstall: true }, beta: { scopes: { kirocrew: false } } },
      pendingTools: {},
    })
    renderTab()
    await findRow('alpha')
    await waitFor(() => expect(storedDraft().pending).toEqual({ beta: { scopes: { kirocrew: false } } }))
    expect(stagedBar()).toHaveTextContent('1 change not applied yet')
    fireEvent.click(applyButton())
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalled())
    expect(mockApi.mcpApply.mock.calls[0][0]).toEqual([{ name: 'beta', kirocrew: false, kiroGlobal: false }])
  })

  it('drops a restored turn-off of a built-in server, keeping its other scope change', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...server('alpha'), builtin: true }, { ...server('beta'), builtin: true }])
    store({
      pending: { alpha: { scopes: { kirocrew: false, kiroGlobal: true } }, beta: { uninstall: true } },
      pendingTools: {},
    })
    renderTab()
    await findRow('alpha')
    await waitFor(() => expect(storedDraft().pending).toEqual({ alpha: { scopes: { kiroGlobal: true } } }))
  })

  it('opens with nothing staged when the stored value is unreadable', async () => {
    sessionStorage.setItem(MCP_STAGED_CHANGES_KEY, '{not json')
    renderTab()
    await findRow('alpha')
    expect(stagedBar()).toBeNull()
  })
})
