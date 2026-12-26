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
import { within } from '@testing-library/react'
import type { McpServer } from '../types'
import { openDetails, renderMcpTab } from './McpTabTestUtils'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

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

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' } })
})

const NOTE_ID = 'mcp-sign-in-harness-note'
// The sign-in control needs the config as well as the list, and a server's
// details can be open before the config is there.
const READY = { timeout: 5000 }

describe('McpTab sign-in on a harness that does not use it', () => {
  it.each([
    ['required-server', false, 'Sign in'],
    ['signed-server', true, 'Sign in again'],
  ])('says so with the setting link beside the control of %s', async (name, authGrantPresent, control) => {
    mockApi.mcpServers.mockResolvedValue([
      userAdded(name, { authGrantPresent, harnessSignInUnused: { backend: 'claude', crewSignIn: true } }),
    ])
    renderMcpTab()

    const details = within(await openDetails(name))
    const line = await details.findByTestId(NOTE_ID, undefined, READY)
    expect(line).toHaveTextContent(CREW_NOTE)
    const link = within(line).getByRole('link', { name: LINK })
    expect(link.getAttribute('href')).toContain('feature-previews')
    expect(link.getAttribute('href')).toContain('developer.mcp-sign-in-by-kiro-crew')
    // The control is unchanged, and the line never says the chat has no tools.
    expect(details.getByRole('button', { name: control })).toBeInTheDocument()
    expect(line.textContent).not.toMatch(/tool/i)
  })

  it.each([
    ['required-server', false],
    ['signed-server', true],
  ])('says it without the link when the harness cannot reach the Kiro Crew sign-in: %s', async (name, authGrantPresent) => {
    mockApi.mcpServers.mockResolvedValue([
      userAdded(name, { authGrantPresent, harnessSignInUnused: { backend: 'claude', crewSignIn: false } }),
    ])
    renderMcpTab()

    const line = await within(await openDetails(name)).findByTestId(NOTE_ID, undefined, READY)
    expect(line).toHaveTextContent(NOTE)
    expect(line).not.toHaveTextContent(CREW_NOTE)
    expect(within(line).queryByRole('link')).toBeNull()
  })

  it.each([
    ['required-server', false, 'Sign in'],
    ['signed-server', true, 'Sign in again'],
  ])('shows no line on a row without the field: %s', async (name, authGrantPresent, control) => {
    mockApi.mcpServers.mockResolvedValue([userAdded(name, { authGrantPresent })])
    renderMcpTab()

    const details = within(await openDetails(name))
    expect(await details.findByRole('button', { name: control }, READY)).toBeInTheDocument()
    expect(details.queryByTestId(NOTE_ID)).toBeNull()
  })
})
