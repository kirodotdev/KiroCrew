// A link that names one MCP server (`?mcp-server=<name>`; `/mcp?highlight=<name>`, which lands on
// Customize → MCP Servers with the query kept) opens the list on that server:
// its row is marked and scrolled into view, its details open, and the param is
// dropped. The api module is the only outside seam; every call resolves a fixed
// answer.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate } from 'react-router-dom'
import type { McpServer } from '../types'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbeOne: vi.fn(),
  mcpProbe: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { useSettingHighlight } from '../hooks/useSettingHighlight'
import { findRow, listedServers, renderMcpTab, statusIn } from './McpTabTestUtils'

const server = (name: string, overrides: Partial<McpServer> = {}): McpServer => ({
  name, command: `${name}-cmd`, status: 'ok', source: 'kirocrew', enabled: true, tools: [`${name}_search`], probedAt: 1_700_000_000, ...overrides,
})

function Search() {
  return <output data-testid="search">{useLocation().search}</output>
}

// A second link followed while the page is open.
function FollowLink() {
  const navigate = useNavigate()
  return <button type="button" onClick={() => navigate('/capabilities?tab=mcp-servers&mcp-server=nope')}>follow</button>
}

const renderAt = (search: string, qc?: QueryClient) =>
  renderMcpTab({ entry: `/capabilities${search}`, qc, beside: <><Search /><FollowLink /></> })

const marked = () => screen.queryAllByTestId('mcp-server-row').filter(row => row.dataset.highlighted === 'true')
const openServer = () => screen.queryByRole('complementary')

beforeEach(() => {
  vi.resetAllMocks()
  mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta'), server('gamma')])
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

describe('McpTab ?highlight=<server name>', () => {
  it('marks the named row, scrolls it into view, opens its details and drops the param', async () => {
    const scroll = vi.spyOn(Element.prototype, 'scrollIntoView')
    renderAt('?tab=mcp-servers&highlight=beta')
    const beta = await findRow('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    expect(marked()).toEqual([beta])
    await waitFor(() => expect(scroll.mock.contexts).toContain(beta))
    expect(await screen.findByRole('complementary', { name: 'Details of beta' })).toHaveTextContent('beta_search')
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
    // It has a reading, so opening it starts no check.
    expect(mockApi.mcpProbeOne).not.toHaveBeenCalled()
  })

  it('checks a named server that has no reading yet, so its row says what came of adding it', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta', { status: 'unknown', probedAt: 0, tools: [] })])
    mockApi.mcpProbeOne.mockResolvedValue(server('beta', { status: 'error', error: 'exited with code 1' }))
    renderAt('?highlight=beta')
    await waitFor(() => expect(mockApi.mcpProbeOne).toHaveBeenCalledExactlyOnceWith('beta'))
    await waitFor(async () => expect(statusIn(await findRow('beta'))).toHaveTextContent("Can't start"))
  })

  // Removed and added again with another key: the gateway still holds the reading, and
  // the stop after three failures, of the server that had the name before.
  it.each([
    ['whose old reading was good', {}, false],
    ['whose checks had stopped', { probeFailing: true, probeFailures: 3 }, true],
  ] as const)('checks a server added again under a name %s', async (_case, left, stopped) => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta', { status: 'outdated', ...left })])
    mockApi.mcpProbe.mockResolvedValue([])
    mockApi.mcpResetProbeFailures.mockResolvedValue({ ok: true })
    mockApi.mcpProbeOne.mockResolvedValue(server('beta'))
    renderAt('?highlight=beta')
    await waitFor(() => expect(mockApi.mcpProbeOne).toHaveBeenCalledExactlyOnceWith('beta'))
    expect(mockApi.mcpResetProbeFailures.mock.calls).toEqual(stopped ? [['beta']] : [])
  })

  // On a real gateway the page links to the server it just added while the list on
  // screen is still the one from before: the name is not on it yet.
  it('waits for the list that has a server added a moment ago, then opens and checks it', async () => {
    mockApi.mcpProbeOne.mockResolvedValue(server('nope'))
    renderAt('?tab=mcp-servers')
    await findRow('beta')
    mockApi.mcpServers.mockResolvedValue([server('alpha'), server('nope', { status: 'unknown', probedAt: 0, tools: [] })])
    fireEvent.click(screen.getByRole('button', { name: 'follow' }))
    const added = await findRow('nope')
    await waitFor(() => expect(added).toHaveAttribute('data-highlighted', 'true'))
    await waitFor(() => expect(mockApi.mcpProbeOne).toHaveBeenCalledExactlyOnceWith('nope'))
    expect(within(openServer()!).getByRole('heading', { name: 'nope' })).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
  })

  // Settings reads `?highlight=` itself and takes it off the address, so the page's own
  // link has a name of its own there.
  it('opens the named server inside Settings, whose own highlight reads the address too', async () => {
    const InSettings = () => { useSettingHighlight(true); return <Search /> }
    renderMcpTab({ entry: '/settings/connections/mcp-servers?mcp-server=beta', beside: <InSettings /> })
    const beta = await findRow('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    expect(await screen.findByRole('complementary', { name: 'Details of beta' })).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('search')).toBeEmptyDOMElement())
  })

  it('leaves a setting link in Settings to Settings', async () => {
    renderMcpTab({ entry: '/settings/connections/mcp-servers?highlight=beta', beside: <Search /> })
    await findRow('beta')
    expect(marked()).toEqual([])
    expect(screen.getByTestId('search')).toHaveTextContent('?highlight=beta')
  })

  it('starts no check on a named server that is off', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server('alpha'),
      server('beta', { status: 'disabled', enabled: false, disabledIn: 'kirocrew', probedAt: 0, tools: [] }),
    ])
    renderAt('?tab=mcp-servers&highlight=beta')
    const beta = await findRow('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
    expect(mockApi.mcpProbeOne).not.toHaveBeenCalled()
  })

  it('waits for a cached list to be read again before it decides', async () => {
    // The dashboard's own policy: a list never goes stale on its own, and a
    // refresh frame for an unmounted page only marks it stale. Here the cache
    // predates a Bot adding beta.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    qc.setQueryData(['mcp-servers'], [server('alpha'), server('gamma')])
    await qc.invalidateQueries({ queryKey: ['mcp-servers'] })
    let land!: (list: McpServer[]) => void
    mockApi.mcpServers.mockReturnValue(new Promise<McpServer[]>(resolve => { land = resolve }))
    renderAt('?tab=mcp-servers&highlight=beta', qc)
    await findRow('alpha')
    expect(screen.getByTestId('search')).toHaveTextContent('highlight=beta')
    land([server('alpha'), server('beta'), server('gamma')])
    const beta = await findRow('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
  })

  it('clears a saved filter that hides the named row', async () => {
    sessionStorage.setItem('kirocrew:mcp-servers-list-view', JSON.stringify({ q: 'alp', open: null }))
    renderAt('?highlight=beta')
    const beta = await findRow('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    expect(screen.getByPlaceholderText('Filter servers or tools…')).toHaveValue('')
    expect(listedServers()).toEqual(['alpha', 'beta', 'gamma'])
  })

  it('marks and opens nothing for a name the list does not have, and drops the param', async () => {
    const scroll = vi.spyOn(Element.prototype, 'scrollIntoView')
    renderAt('?tab=mcp-servers&highlight=nope')
    await findRow('alpha')
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
    expect(marked()).toEqual([])
    expect(openServer()).toBeNull()
    const rows = screen.getAllByTestId('mcp-server-row')
    expect(scroll.mock.contexts.filter(el => rows.includes(el as HTMLElement))).toEqual([])
  })

  it('a later link to a name the list does not have clears the earlier mark', async () => {
    renderAt('?tab=mcp-servers&highlight=beta')
    const beta = await findRow('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    fireEvent.click(screen.getByRole('button', { name: 'follow' }))
    await waitFor(() => expect(marked()).toEqual([]))
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
    // Only the mark goes: what the reader opened stays open.
    expect(within(openServer()!).getByRole('heading', { name: 'beta' })).toBeInTheDocument()
  })
})
