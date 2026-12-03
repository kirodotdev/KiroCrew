/**
 * While chats run on a harness that does not use this page's MCP sign-in
 * (not Kiro CLI, and not Kiro Agent, whose rows keep their own line), the gateway
 * stamps `harnessSignInUnused` on each row that asked for OAuth and whose sign-in
 * Kiro Crew does not hold. The row's sign-in control then says, in both the
 * sign-in-required and the signed-in states, that chats on that harness do not
 * use it, naming the harness. Where the harness reaches MCP sign-in by Kiro Crew
 * (`crewSignIn`), the line also says turning it on gives those chats one that
 * works, and links to that setting. A row without the key shows no line.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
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
vi.mock('../components/McpBrowserModal', () => ({ default: () => null }))

import McpTab from '../pages/overview/McpTab'

const NOTE = "Chats on Claude Code don't use this sign-in."
const CREW_NOTE = "Chats on Claude Code don't use this sign-in. Turning on MCP sign-in by Kiro Crew gives them one that works."
const LINK = 'Open Kiro Crew sign-in setting'

const userAdded = (name: string, overrides: Partial<McpServer>): McpServer => ({
  name,
  command: '',
  url: `https://${name}.example.com/mcp`,
  status: 'needs_auth',
  source: 'mcp.json',
  enabled: true,
  tools: [],
  authChallenge: true,
  ownerSignIn: true,
  ...overrides,
})

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><McpTab /></QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' } })
})

const NOTE_ID = 'mcp-sign-in-harness-note'
const notes = () => screen.queryAllByTestId(NOTE_ID)
const rowFor = (name: string) => {
  const row = screen.getAllByRole('row').find(r => r.textContent?.includes(name))
  if (!row) throw new Error(`no row for ${name}`)
  return row
}

describe('McpTab sign-in rows on a harness that does not use them', () => {
  it('says so with the setting link in both the sign-in-required and signed-in states', async () => {
    const note = { backend: 'claude', crewSignIn: true }
    mockApi.mcpServers.mockResolvedValue([
      userAdded('required-server', { authGrantPresent: false, harnessSignInUnused: note }),
      userAdded('signed-server', { authGrantPresent: true, harnessSignInUnused: note }),
    ])
    renderTab()

    await waitFor(() => expect(notes()).toHaveLength(2))
    for (const name of ['required-server', 'signed-server']) {
      const line = within(rowFor(name)).getByTestId(NOTE_ID)
      expect(line).toHaveTextContent(CREW_NOTE)
      const link = within(line).getByRole('link', { name: LINK })
      expect(link.getAttribute('href')).toContain('feature-previews')
      expect(link.getAttribute('href')).toContain('developer.mcp-sign-in-by-kiro-crew')
    }
    // The controls are unchanged, and the line never says the chat has no tools.
    expect(within(rowFor('required-server')).getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
    expect(within(rowFor('signed-server')).getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
    for (const line of notes()) expect(line.textContent).not.toMatch(/tool/i)
  })

  it('says it without the link when the harness cannot reach the Kiro Crew sign-in', async () => {
    const note = { backend: 'claude', crewSignIn: false }
    mockApi.mcpServers.mockResolvedValue([
      userAdded('required-server', { authGrantPresent: false, harnessSignInUnused: note }),
      userAdded('signed-server', { authGrantPresent: true, harnessSignInUnused: note }),
    ])
    renderTab()

    await waitFor(() => expect(notes()).toHaveLength(2))
    for (const line of notes()) {
      expect(line).toHaveTextContent(NOTE)
      expect(line).not.toHaveTextContent(CREW_NOTE)
      expect(within(line).queryByRole('link')).toBeNull()
    }
  })

  it('shows no line on a row without the field', async () => {
    mockApi.mcpServers.mockResolvedValue([
      userAdded('required-server', { authGrantPresent: false }),
      userAdded('signed-server', { authGrantPresent: true }),
    ])
    renderTab()

    await waitFor(() => expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
    expect(notes()).toHaveLength(0)
  })
})
