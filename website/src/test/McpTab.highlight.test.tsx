// A link that names one MCP server (`/mcp?highlight=<name>`, which lands on
// Customize → MCP Servers with the query kept) opens the list on that server's
// row: the row is marked and scrolled into view, and the param is dropped. The
// api module is the only outside seam; every call resolves a fixed answer.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom'
import type { McpServer } from '../types'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpDiscover: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

vi.mock('../providers', () => ({
  useProvider: () => ({ displayName: 'kiro', labels: { pluginRegistryName: 'Packages' } }),
}))

vi.mock('../components/McpBrowserModal', () => ({
  default: () => null,
}))

import McpTab from '../pages/overview/McpTab'

const server = (name: string): McpServer => ({
  name, command: `${name}-cmd`, status: 'ok', source: 'kirocrew', enabled: true, tools: [`${name}_search`],
})

function Search() {
  return <output data-testid="search">{useLocation().search}</output>
}

// A second link followed while the page is open.
function FollowLink() {
  const navigate = useNavigate()
  return <button type="button" onClick={() => navigate('/capabilities?tab=mcp-servers&highlight=nope')}>follow</button>
}

function renderAt(search: string, qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <MemoryRouter initialEntries={[`/capabilities${search}`]}>
      <QueryClientProvider client={qc}><McpTab /><Search /><FollowLink /></QueryClientProvider>
    </MemoryRouter>,
  )
}

const row = async (name: string) => (await screen.findByText(name, { selector: 'code' })).closest('tr')!
const marked = () => Array.from(document.querySelectorAll('tr[data-highlighted="true"]'))

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta'), server('gamma')])
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

describe('McpTab ?highlight=<server name>', () => {
  it('marks the named row, scrolls it into view and drops the param', async () => {
    const scroll = vi.spyOn(Element.prototype, 'scrollIntoView')
    renderAt('?tab=mcp-servers&highlight=beta')
    const beta = await row('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    expect(marked()).toEqual([beta])
    await waitFor(() => expect(scroll.mock.contexts).toContain(beta))
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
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
    await row('alpha')
    expect(screen.getByTestId('search')).toHaveTextContent('highlight=beta')
    land([server('alpha'), server('beta'), server('gamma')])
    const beta = await row('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
  })

  it('clears a saved filter that hides the named row', async () => {
    sessionStorage.setItem('kirocrew:mcp-servers-list-view', JSON.stringify({ q: 'alp', open: [] }))
    renderAt('?highlight=beta')
    const beta = await row('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    expect(screen.getByPlaceholderText('Filter servers or tools…')).toHaveValue('')
  })

  it('marks nothing for a name the list does not have, and drops the param', async () => {
    const scroll = vi.spyOn(Element.prototype, 'scrollIntoView')
    renderAt('?tab=mcp-servers&highlight=nope')
    await row('alpha')
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
    expect(marked()).toEqual([])
    expect(scroll.mock.contexts.filter(el => el instanceof HTMLTableRowElement)).toEqual([])
  })

  it('a later link to a name the list does not have clears the earlier mark', async () => {
    renderAt('?tab=mcp-servers&highlight=beta')
    const beta = await row('beta')
    await waitFor(() => expect(beta).toHaveAttribute('data-highlighted', 'true'))
    fireEvent.click(screen.getByRole('button', { name: 'follow' }))
    await waitFor(() => expect(marked()).toEqual([]))
    await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent(/^\?tab=mcp-servers$/))
  })
})
