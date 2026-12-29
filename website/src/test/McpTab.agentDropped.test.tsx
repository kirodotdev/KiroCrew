import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, within } from '@testing-library/react'
import type { McpServer } from '../types'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { findRow, groupOf, openDetails, reasonOf, renderMcpTab, rowOf, statusIn } from './McpTabTestUtils'

const server = (overrides: Partial<McpServer>): McpServer => ({
  name: 'example-server',
  command: 'example-mcp-program',
  status: 'ok',
  source: 'kiro-global',
  enabled: true,
  tools: [],
  ...overrides,
})

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

describe('McpTab: a server the agent rebuild dropped', () => {
  it('says in plain words that the program was not found, and what to do', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({ agentDropped: { command: 'example-mcp-program', reason: 'command_not_found' } }),
    ])
    renderMcpTab()
    const details = await openDetails('example-server')
    const note = within(details).getByTestId('mcp-agent-dropped')
    expect(note).toHaveTextContent(
      "The program 'example-mcp-program' wasn't found on this computer, so your agent can't use this server's tools.",
    )
    expect(note).toHaveTextContent('Install it, then restart open chats at the end of this page. Or edit the setup to give its full path.')
  })

  it('names the missing program on the row too, whatever the probe reported', async () => {
    // The probe answered, but the agent never got the server.
    mockApi.mcpServers.mockResolvedValue([
      server({ status: 'ok', agentDropped: { command: 'example-mcp-program', reason: 'command_not_found' } }),
    ])
    renderMcpTab()
    expect(statusIn(await findRow('example-server'))).toHaveTextContent("Can't start")
    expect(groupOf('example-server')).toBe('attention')
    expect(reasonOf('example-server')).toBe('example-mcp-program is not installed.')
  })

  it('shows no note on a server the agent has', async () => {
    mockApi.mcpServers.mockResolvedValue([server({})])
    renderMcpTab()
    await openDetails('example-server')
    expect(statusIn(rowOf('example-server'))).toHaveTextContent('Connected')
    expect(screen.queryByTestId('mcp-agent-dropped')).toBeNull()
  })
})

describe("McpTab: the user's own entry under a shipped server's name", () => {
  it('says the own entry is not used, which file holds it, and the fix the page can name', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({
        ownEntryUnused: { file: '~/.kiro/settings/mcp.json', command: '/opt/own/example-mcp' },
      }),
    ])
    renderMcpTab()
    const details = await openDetails('example-server')
    const note = within(details).getByTestId('mcp-own-entry-unused')
    expect(note).toHaveTextContent(
      "Your own server under this name in ~/.kiro/settings/mcp.json ('/opt/own/example-mcp') isn't used",
    )
    expect(note).toHaveTextContent('comes with a server of the same name, and your agent gets that one.')
    expect(note).toHaveTextContent('To run yours too, give it a different name in that file.')
    // Turning the shipped server off has no control on this page, so the note does not ask for it.
    expect(note).not.toHaveTextContent('in its place')
  })

  it('shows no note when no own entry is shadowed', async () => {
    mockApi.mcpServers.mockResolvedValue([server({})])
    renderMcpTab()
    await openDetails('example-server')
    expect(screen.queryByTestId('mcp-own-entry-unused')).toBeNull()
  })
})
