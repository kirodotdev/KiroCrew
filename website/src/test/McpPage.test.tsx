/** The MCP Servers page as a whole: its views, adding a server, and the restart that brings it to open chats. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { api } from '../api/client'
import McpPage from '../pages/McpPage'
import type { McpServer } from '../types'

vi.mock('../api/client', () => ({
  api: {
    mcpServers: vi.fn(), mcpProbe: vi.fn(), mcpProbeOne: vi.fn(), mcpCustomAdd: vi.fn(), mcpApply: vi.fn(), restartSessions: vi.fn(),
    mcpSources: vi.fn(), mcpDiscover: vi.fn(), kirocrewConfig: vi.fn(),
  },
}))
vi.mock('../hooks/useConnectionsUi', () => ({ useConnectionsUiEnabled: () => true }))
vi.mock('../pages/settings/McpManagement', () => ({ McpManagement: () => <div data-testid="sharing" /> }))
const mocked = vi.mocked(api)

const server = (name: string, over: Partial<McpServer> = {}): McpServer => ({
  name, command: 'npx', args: ['-y', name], status: 'ok', enabled: true, tools: [], probedAt: 1_790_000_000,
  kirocrewManaged: true, presence: { kirocrew: true, kiroGlobal: false }, ...over,
} as McpServer)
const Where = () => { const l = useLocation(); return <output data-testid="where">{l.pathname + l.search}</output> }

function show(route = '/mcp') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[route]}><McpPage /><Where /></MemoryRouter></QueryClientProvider>)
}
const where = () => screen.getByTestId('where').textContent
const pickAdd = async (item: string) => {
  await userEvent.click(screen.getByRole('button', { name: 'Add' }))
  await userEvent.click(await screen.findByRole('menuitem', { name: item }))
}

beforeEach(() => {
  vi.resetAllMocks()
  sessionStorage.clear()
  mocked.mcpServers.mockResolvedValue([server('notes')])
  mocked.mcpProbe.mockResolvedValue([])
  mocked.mcpSources.mockResolvedValue({ sources: [] })
  mocked.mcpDiscover.mockResolvedValue({ results: [], provider_outcomes: [] } as never)
  mocked.kirocrewConfig.mockResolvedValue({})
  mocked.mcpProbeOne.mockResolvedValue({ name: 'notes', status: 'ok' } as never)
  mocked.mcpCustomAdd.mockResolvedValue({ ok: true } as never)
  mocked.restartSessions.mockResolvedValue({ ok: true } as never)
})

describe('the MCP Servers page', () => {
  it('goes from the Add menu to Browse, and back to a plain address', async () => {
    show()
    await screen.findByTestId('mcp-server-row')
    await pickAdd('Find a server')
    expect(where()).toBe('/mcp?view=browse')
    expect(await screen.findByLabelText('Search servers')).toBeVisible()
    await userEvent.click(screen.getByRole('tab', { name: 'Installed' }))
    expect(where()).toBe('/mcp')
  })

  it.each([['browse', 'Browse'], ['sharing', 'Sharing'], ['nonsense', 'Installed']])('opens ?view=%s on %s', async (view, tab) => {
    show(`/mcp?view=${view}`)
    expect(screen.getByRole('tab', { name: tab })).toHaveAttribute('aria-selected', 'true')
  })

  it('adds a server, checks it, opens its details, and offers the restart open chats need', async () => {
    show('/mcp?view=browse')
    await pickAdd('Add your own')
    const dialog = within(await screen.findByRole('dialog'))
    await userEvent.click(dialog.getByLabelText('Paste a web address, a command or JSON'))
    await userEvent.paste('npx -y weather')
    mocked.mcpServers.mockResolvedValue([server('notes'), server('weather')])
    await userEvent.click(dialog.getByRole('button', { name: 'Add and check' }))

    const details = await screen.findByTestId('mcp-server-detail')
    expect(details.closest('aside')).toHaveAccessibleName('Details of weather')
    expect(screen.getByRole('tab', { name: 'Installed' })).toHaveAttribute('aria-selected', 'true')
    const bar = within(await screen.findByTestId('mcp-restart-bar'))
    expect(bar.getByText('Saved. New chats have it. Open chats get it after a restart.')).toBeVisible()
    await userEvent.click(bar.getByRole('button', { name: /Restart/ }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /Restart/ }))
    await waitFor(() => expect(screen.queryByTestId('mcp-restart-bar')).toBeNull())
    expect(mocked.restartSessions).toHaveBeenCalledTimes(1)
  })

  it('returns focus to Add when the dialog closes', async () => {
    show()
    await pickAdd('Add your own')
    await screen.findByRole('dialog')
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Add' })).toHaveFocus())
  })

  it('shows one Apply at a time: the restart line steps aside for staged switches', async () => {
    show()
    const row = within(await screen.findByTestId('mcp-server-row'))
    expect(screen.getByText('Changed a config file yourself? Restart open chats to use it.')).toBeVisible()
    await userEvent.click(row.getByRole('switch', { name: 'Use notes in chats' }))
    expect(screen.getByTestId('mcp-staged-bar')).toBeVisible()
    expect(screen.queryByText('Changed a config file yourself? Restart open chats to use it.')).toBeNull()
  })

  it('says nothing of a restart while switches wait for Apply, and says it again after', async () => {
    mocked.mcpApply.mockResolvedValue({ ok: true, applied: 1 } as never)
    show()
    await screen.findByTestId('mcp-server-row')
    await pickAdd('Add your own')
    const dialog = within(await screen.findByRole('dialog'))
    await userEvent.click(dialog.getByLabelText('Paste a web address, a command or JSON'))
    await userEvent.paste('npx -y weather')
    await userEvent.click(dialog.getByRole('button', { name: 'Add and check' }))
    await screen.findByTestId('mcp-restart-bar')

    await userEvent.click(within(screen.getByTestId('mcp-server-row')).getByRole('switch', { name: 'Use notes in chats' }))
    expect(screen.getByTestId('mcp-staged-bar')).toBeVisible()
    expect(screen.queryByTestId('mcp-restart-bar')).toBeNull()
    expect(screen.queryByRole('button', { name: /Restart/ })).toBeNull()

    await userEvent.click(screen.getByRole('button', { name: /^Apply/ }))
    expect(await screen.findByTestId('mcp-restart-bar')).toBeVisible()
    expect(screen.queryByTestId('mcp-staged-bar')).toBeNull()
  })

  it("says in a server's details that a Bot needs it added on its own page", async () => {
    show()
    await userEvent.click(await screen.findByRole('button', { name: 'Details of notes' }))
    expect(within(screen.getByTestId('mcp-server-detail')).getByText("Add it on each Bot's page.")).toBeVisible()
  })
})
