/**
 * Settings → Connections & MCP (#59280): two sub pages behind one tab, the same
 * MCP Servers page Customize shows, and every older link to the tab still
 * opening the card it names, on a desktop and on a phone.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const layout = vi.hoisted(() => ({ mobile: false, width: 1200 }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => layout.mobile }))
vi.mock('../hooks/useContainerWidth', () => ({ useContainerWidth: () => [() => {}, layout.width] }))
vi.mock('../store', () => ({ useAppSelector: () => '1.0.0' }))
vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { ...mod.api, kirocrewConfig: vi.fn(async () => ({})) } }
})
// Each page is its own unit; these probes say which one a link opened.
vi.mock('../pages/connections/ConnectionsPage', () => ({ default: () => <div data-testid="connections-page" /> }))
vi.mock('../pages/McpPage', () => ({
  default: ({ embedded }: { embedded?: boolean }) => <div data-testid="mcp-page">{embedded ? 'embedded' : 'full'}</div>,
}))

// The two pages and the sign-ins section are React.lazy chunks. Loading them with
// this file keeps a test's first findBy (1s by default) from timing an import on
// a busy worker. The imports after vi.mock get the probes.
import '../pages/connections/ConnectionsPage'
import '../pages/McpPage'
import '../pages/settings/McpSignInsSection'
import SettingsPage from '../pages/SettingsPage'
import { settingsRoute } from '../components/commandPalette/settingsRoute'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { scoreSettingEntry } from '../components/commandPalette/settingsSearchCore'

function Where() {
  const { pathname, search } = useLocation()
  return <output data-testid="where">{pathname + search}</output>
}
const where = () => screen.getByTestId('where').textContent

function open(url: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>
        <Where />
        <Routes><Route path="/settings/*" element={<SettingsPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => { layout.mobile = false; layout.width = 1200 })

describe('Settings → Connections & MCP', () => {
  it('sits right after Agent Harness', () => {
    open('/settings/connections')
    const rows = screen.getAllByRole('button').map(row => row.textContent)
    const harness = rows.indexOf('Agent Harness')
    expect(harness).toBeGreaterThanOrEqual(0)
    expect(rows[harness + 1]).toBe('Connections & MCP')
  })

  it('lists Connections and MCP Servers as two pages and opens Connections first', async () => {
    open('/settings/connections')
    const list = screen.getByRole('listbox', { name: 'Connections & MCP' })
    expect(within(list).getAllByRole('option').map(o => o.textContent)).toEqual(['Connections', 'MCP Servers'])
    expect(await screen.findByTestId('connections-page')).toBeInTheDocument()
    expect(screen.queryByTestId('mcp-page')).toBeNull()
  })

  it('shows on MCP Servers the page Customize shows', async () => {
    open('/settings/connections/mcp-servers')
    expect(await screen.findByTestId('mcp-page')).toHaveTextContent('embedded')
    expect(screen.queryByTestId('connections-page')).toBeNull()
  })

  // A phone shows the two-row list for an address naming no page, so an older
  // link has to be sent on to Connections or its card is never drawn.
  it.each([
    ['desktop', false, 1200],
    ['phone', true, 380],
  ])('opens the card an older link names on a %s', async (_name, mobile, width) => {
    layout.mobile = mobile; layout.width = width
    open('/settings/connections?provider=github')
    await waitFor(() => expect(where()).toBe('/settings/connections/connections?provider=github'))
    expect(await screen.findByTestId('connections-page')).toBeInTheDocument()
  })

  it('opens Connections on a phone for an older OAuth app link and the oldest query form', async () => {
    layout.mobile = true; layout.width = 380
    open('/settings?tab=connections&highlight=connections.oauth-client-github')
    await waitFor(() => expect(where()).toMatch(/^\/settings\/connections\/connections/))
    expect(await screen.findByTestId('connections-page')).toBeInTheDocument()
  })

  it('shows the two pages, neither of them open, on a phone', () => {
    layout.mobile = true; layout.width = 380
    open('/settings/connections')
    expect(screen.getAllByRole('listitem').map(row => row.textContent)).toEqual(expect.arrayContaining(['Connections', 'MCP Servers']))
    expect(screen.queryByTestId('connections-page')).toBeNull()
    expect(screen.queryByTestId('mcp-page')).toBeNull()
  })
})

describe('searching for the two pages', () => {
  const best = (query: string) => SETTINGS_REGISTRY
    .map(entry => ({ entry, score: scoreSettingEntry(query, entry)?.score ?? -1 }))
    .filter(hit => hit.score >= 0)
    .sort((a, b) => b.score - a.score)[0]?.entry

  it.each([
    ['mcp', '/settings/connections/mcp-servers'],
    ['mcp servers', '/settings/connections/mcp-servers'],
    ['add server', '/settings/connections/mcp-servers'],
    ['connections', '/settings/connections/connections'],
    ['integrations', '/settings/connections/connections'],
    ['connect github', '/settings/connections/connections'],
  ])('%s opens %s', (query, path) => {
    const entry = best(query)
    expect(entry, query).toBeDefined()
    expect(settingsRoute(entry!).split('?')[0]).toBe(path)
  })
})
