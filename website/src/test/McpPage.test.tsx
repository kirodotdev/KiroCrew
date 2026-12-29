/** The MCP Servers page as a whole: its views, adding a server, and the restart that brings it to open chats. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Link, MemoryRouter, useLocation } from 'react-router-dom'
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
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[route]}><McpPage /><Where /><Link to="/mcp?mcp-server=notes">To notes</Link></MemoryRouter></QueryClientProvider>)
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
  it.each(['/mcp', '/mcp?view=browse'])('says on %s, before a change, that running calls in other chats can fail', async route => {
    show(route)
    const note = await screen.findByText(/calls to shared servers can fail/)
    expect(note).toBeVisible()
    expect(screen.getByRole('button', { name: 'Add' })).toHaveAccessibleDescription(note.textContent!)
  })

  it('leaves the line out of Sharing, whose switches have their own', async () => {
    show('/mcp?view=sharing')
    expect(await screen.findByTestId('sharing')).toBeVisible()
    expect(screen.queryByText(/calls to shared servers can fail/)).toBeNull()
    expect(screen.getByRole('button', { name: 'Add' })).not.toHaveAccessibleDescription()
  })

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
    expect(bar.getByText('Saved. New chats have it. An open chat may need a restart to get it.')).toBeVisible()
    await userEvent.click(bar.getByRole('button', { name: /Restart/ }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /Restart/ }))
    await waitFor(() => expect(screen.queryByTestId('mcp-restart-bar')).toBeNull())
    expect(mocked.restartSessions).toHaveBeenCalledTimes(1)
    expect(screen.getByText('Sessions restarted — config applied.')).toBeVisible()
  })

  it('checks every server of one paste by itself, not only the one it opens', async () => {
    show()
    await screen.findByTestId('mcp-server-row')
    await pickAdd('Add your own')
    const dialog = within(await screen.findByRole('dialog'))
    await userEvent.click(dialog.getByLabelText('Paste a web address, a command or JSON'))
    await userEvent.paste('{"mcpServers":{"weather":{"command":"npx"},"tides":{"command":"npx"}}}')
    const unread = { status: 'not_probed', probedAt: undefined } as Partial<McpServer>
    // tides never answers: weather does not wait for it.
    mocked.mcpProbeOne.mockImplementation((name: string) => name === 'tides' ? new Promise(() => {}) : Promise.resolve(server(name)))
    mocked.mcpServers.mockResolvedValue([server('notes'), server('weather', unread), server('tides', unread)])
    await userEvent.click(dialog.getByRole('button', { name: /^Add/ }))

    await waitFor(() => expect(mocked.mcpProbeOne.mock.calls.map(([name]) => name)).toEqual(['weather', 'tides']))
    expect(mocked.mcpProbe).not.toHaveBeenCalled()
    expect((await screen.findByTestId('mcp-server-detail')).closest('aside')).toHaveAccessibleName('Details of weather')

    // A link to another server is about that server only, also while tides is still checked.
    await userEvent.click(screen.getByRole('link', { name: 'To notes' }))
    await waitFor(() => expect(screen.getByTestId('mcp-server-detail').closest('aside')).toHaveAccessibleName('Details of notes'))
    expect(mocked.mcpProbeOne).toHaveBeenCalledTimes(2)
  })

  it('reads the list again after a restart, so a program installed since is no longer missing', async () => {
    mocked.mcpServers.mockResolvedValue([server('notes', { agentDropped: { command: 'npx', reason: 'command_not_found' } })])
    show()
    expect(await screen.findByText('npx is not installed.')).toBeVisible()
    mocked.mcpServers.mockResolvedValue([server('notes')])
    await userEvent.click(screen.getByRole('button', { name: /Restart/ }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /Restart/ }))
    await waitFor(() => expect(screen.queryByText('npx is not installed.')).toBeNull())
  })

  it('offers no restart for a server added switched off, for no chat is to get it', async () => {
    show()
    await screen.findByTestId('mcp-server-row')
    await pickAdd('Add your own')
    const dialog = within(await screen.findByRole('dialog'))
    await userEvent.click(dialog.getByLabelText('Paste a web address, a command or JSON'))
    await userEvent.paste('npx -y weather')
    await userEvent.click(dialog.getByRole('switch', { name: 'Kiro Crew' }))
    mocked.mcpServers.mockResolvedValue([server('notes'), server('weather', { enabled: false })])
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    expect((await screen.findByTestId('mcp-server-detail')).closest('aside')).toHaveAccessibleName('Details of weather')
    expect(screen.queryByTestId('mcp-restart-bar')).toBeNull()
  })

  it('says on Installed that the agent did not get the server, and "Saved" only once it did', async () => {
    mocked.mcpCustomAdd.mockResolvedValueOnce({ ok: true, agent_spec_rewritten: false } as never)
    const add = async (command: string) => {
      await pickAdd('Add your own')
      const dialog = within(await screen.findByRole('dialog'))
      await userEvent.click(dialog.getByLabelText('Paste a web address, a command or JSON'))
      await userEvent.paste(command)
      await userEvent.click(dialog.getByRole('button', { name: 'Add and check' }))
      return dialog
    }
    show()
    await screen.findByTestId('mcp-server-row')
    const dialog = await add('npx -y weather')
    await dialog.findByText(/could not update the agent config/)
    await userEvent.click(dialog.getAllByRole('button', { name: 'Close' }).at(-1)!)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.getByText(/could not update the agent config/)).toBeVisible()
    expect(screen.queryByTestId('mcp-restart-bar')).toBeNull()

    await add('npx -y tides')
    expect(await screen.findByTestId('mcp-restart-bar')).toBeVisible()
    expect(screen.queryByText(/could not update the agent config/)).toBeNull()
  })

  it('takes back the warning about the agent config when a restart has written it', async () => {
    mocked.mcpApply.mockResolvedValueOnce({ ok: true, applied: 1, results: [], rebuild: { ok: false } } as never)
    show()
    await userEvent.click(await screen.findByRole('switch', { name: /notes/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }))
    expect(await screen.findByText(/could not update the agent config/)).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: /Restart/ }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /Restart/ }))
    await waitFor(() => expect(screen.queryByText(/could not update the agent config/)).toBeNull())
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

  it('says that the Kiro Crew switch is for every chat, whichever agent harness runs it', async () => {
    show()
    await userEvent.click(await screen.findByRole('button', { name: 'Details of notes' }))
    const place = within(screen.getByTestId('mcp-server-detail')).getByText('On in')
    expect(within(place).getByRole('button')).toHaveAttribute(
      'title',
      'The Kiro Crew switch is for every chat here, on any agent harness, such as Claude Code or Codex.',
    )
  })
})
