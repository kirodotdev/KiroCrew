/**
 * #24693: while chats run on KAS, the gateway stamps `kasChatSignIn` on each MCP
 * row whose sign-in a KAS chat does not use, and the row's sign-in control says so,
 * row by row. `chat`: a sign-in made here runs on kiro-cli, whose cache a KAS chat
 * never reads. `again`: a sign-in made here is saved for KAS chats, but the grant the
 * row holds is kiro-cli's only. A row without the key shows no line.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { within } from '@testing-library/react'
import type { McpServer } from '../types'
import { findRow, openDetails, reasonOf, renderMcpTab, rowOf, statusIn } from './McpTabTestUtils'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

const NOTE = "Chats on Kiro Agent don't use a sign-in made here. Sign in from the chat, with its Authorize card."
const AGAIN_NOTE = "Chats on Kiro Agent don't use this sign-in yet. Sign in again to save it for them."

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

const ROWS = [
  userAdded('docs-internal', { authGrantPresent: false }),
  userAdded('wiki-internal', { authGrantPresent: true }),
  userAdded('tickets-internal', { status: 'error', error: 'HTTP 401' }),
]
/** Each row's sign-in control. */
const CONTROLS = [
  ['docs-internal', 'Sign in'],
  ['wiki-internal', 'Sign in again'],
  ['tickets-internal', 'Sign in again'],
] as const

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpServers.mockResolvedValue(ROWS)
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
})

const NOTE_ID = 'mcp-sign-in-kas-chat-note'
// The sign-in control needs the config as well as the list, and a server's
// details can be open before the config is there.
const READY = { timeout: 5000 }

/** Opens a server's details and waits for its sign-in control. */
async function openSignIn(name: string, control: string) {
  const details = within(await openDetails(name))
  expect(await details.findByRole('button', { name: control }, READY)).toBeInTheDocument()
  return details
}

describe('McpTab sign-in on the KAS harness (#24693)', () => {
  it('puts the line under every sign-in control whose sign-in runs on kiro-cli', async () => {
    mockApi.mcpServers.mockResolvedValue(ROWS.map(row => ({ ...row, kasChatSignIn: 'chat' as const })))
    renderMcpTab()

    // The controls are unchanged.
    for (const [name, control] of CONTROLS) {
      expect((await openSignIn(name, control)).getByTestId(NOTE_ID)).toHaveTextContent(NOTE)
    }
  })

  it('shows no line on a row the gateway gives no caveat: its sign-in reaches KAS chats', async () => {
    renderMcpTab()

    for (const [name, control] of CONTROLS) {
      expect((await openSignIn(name, control)).queryByTestId(NOTE_ID)).toBeNull()
    }
  })

  it('words each row by its own caveat', async () => {
    // A grant only kiro-cli's cache holds on a row that signs in on KAS, a row whose
    // entry keeps the kiro-cli mint, and a fresh row whose sign-in reaches KAS chats.
    mockApi.mcpServers.mockResolvedValue([
      userAdded('wiki-internal', { authGrantPresent: true, kasChatSignIn: 'again' }),
      userAdded('tickets-internal', { authGrantPresent: true, headers: { 'X-Tenant': 'a' }, kasChatSignIn: 'chat' }),
      userAdded('docs-internal', { authGrantPresent: false }),
    ])
    renderMcpTab()

    expect((await openSignIn('wiki-internal', 'Sign in again')).getByTestId(NOTE_ID)).toHaveTextContent(AGAIN_NOTE)
    expect((await openSignIn('tickets-internal', 'Sign in again')).getByTestId(NOTE_ID)).toHaveTextContent(NOTE)
    // The fresh row offers Sign in with no line under it.
    expect((await openSignIn('docs-internal', 'Sign in')).queryByTestId(NOTE_ID)).toBeNull()
  })

  it('a Crew-held row reads signed in, with no Sign in again and no KAS line', async () => {
    // dashboard.feature_previews.crew_oauth on KAS: Crew holds the grant and serves KAS chats.
    mockApi.mcpServers.mockResolvedValue([
      userAdded('github', { authGrantPresent: true, authCrewHeld: true }),
      userAdded('docs-internal', { authGrantPresent: false }),
    ])
    renderMcpTab()

    // A control on the other row says the config is in, so an absence here is an answer.
    await openSignIn('docs-internal', 'Sign in')
    const details = await openDetails('github')
    expect(statusIn(details)).toHaveTextContent(/^Signed in$/)
    expect(within(details).queryByRole('button', { name: /Sign in/ })).toBeNull()
    expect(within(details).queryByTestId(NOTE_ID)).toBeNull()
  })

  it('a Crew-held row whose grant the provider refused offers Sign in again (#56245)', async () => {
    mockApi.mcpServers.mockResolvedValue([
      userAdded('github', { authGrantPresent: true, authCrewHeld: true, authGrantRefused: true }),
    ])
    renderMcpTab()

    expect(statusIn(await findRow('github'))).toHaveTextContent(/^Sign in needed$/)
    expect(reasonOf('github')).toBe('Your sign-in expired.')
    expect((await openSignIn('github', 'Sign in again')).queryByTestId(NOTE_ID)).toBeNull()
  })

  it('with the Connections cards off, a sign-in Crew holds can still be renewed from its row (#56537)', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' }, connections_ui: false })
    mockApi.mcpServers.mockResolvedValue([
      userAdded('github', { status: 'ok', authChallenge: undefined, tools: ['search'], authCrewHeld: true, authGrantRefused: true }),
      userAdded('wiki-internal', { status: 'error', error: 'HTTP 429', authChallenge: undefined, authCrewHeld: true, authGrantRefused: true }),
      // A card's own row, which has no card now.
      userAdded('linear', { url: 'https://mcp.linear.app/mcp/readonly', ownerSignIn: false, authGrantPresent: true, authCrewHeld: true, authGrantRefused: true }),
      // A harmless header does not stop Crew from signing in for Slack.
      userAdded('slack', { url: 'https://mcp.slack.com/mcp', ownerSignIn: false, headers: { 'Accept-Language': 'en' }, authGrantPresent: true, authCrewHeld: true, authGrantRefused: true }),
      userAdded('docs-internal', { authGrantPresent: false }),
      // A first sign-in waits for the cards, also where Crew would run it.
      userAdded('tickets-internal', { authGrantPresent: false, authCrewHeld: true }),
    ])
    renderMcpTab()

    for (const name of ['github', 'wiki-internal', 'linear', 'slack']) await openSignIn(name, 'Sign in again')
    for (const name of ['docs-internal', 'tickets-internal']) {
      const other = within(await openDetails(name))
      expect(other.queryByRole('button', { name: /Sign in/ })).toBeNull()
      expect(other.getByRole('link', { name: /chat/i })).toBeInTheDocument()
    }
  })

  it('a connected Crew-held row whose grant the provider refused offers Sign in again (#56245)', async () => {
    // The server admits an anonymous handshake and asks for OAuth only on tool calls.
    mockApi.mcpServers.mockResolvedValue([
      userAdded('github', {
        status: 'ok', authChallenge: undefined, tools: ['search'], authCrewHeld: true, authGrantRefused: true,
      }),
    ])
    renderMcpTab()

    expect(statusIn(await findRow('github'))).toHaveTextContent(/^Sign in needed$/)
    expect(reasonOf('github')).toBe('Your sign-in expired.')
    expect((await openSignIn('github', 'Sign in again')).queryByTestId(NOTE_ID)).toBeNull()
  })

  it('a failing Crew-held row whose grant the provider refused offers Sign in again, owner rows only', async () => {
    // Anonymous initialize passed, anonymous tools/list answered 401: no challenge on the row.
    const failed = { status: 'error', error: 'tools/list: HTTP 401', authChallenge: undefined, authCrewHeld: true }
    mockApi.mcpServers.mockResolvedValue([
      userAdded('github', { ...failed, authGrantRefused: true }),
      userAdded('agent-added', { ...failed, authGrantRefused: true, ownerSignIn: false }),
      userAdded('tickets-internal', failed),
    ])
    renderMcpTab()

    const github = await openSignIn('github', 'Sign in again')
    expect(github.getByTestId('mcp-probe-error')).toHaveTextContent('tools/list: HTTP 401')
    // Crew-held: the sign-in always asks for consent, so the checked-first line is not shown.
    expect(github.queryByText(/Your sign-in is checked first/)).toBeNull()
    for (const name of ['agent-added', 'tickets-internal']) {
      const details = within(await openDetails(name))
      expect(details.getByTestId('mcp-probe-error')).toHaveTextContent('tools/list: HTTP 401')
      expect(details.queryByRole('button', { name: /Sign in/ })).toBeNull()
    }
  })

  it('a refused Crew-held error row with its own headers still offers Sign in again', async () => {
    // A non-credential header (Accept-Language) does not stop the Crew renewal.
    mockApi.mcpServers.mockResolvedValue([
      userAdded('github', {
        status: 'error',
        error: 'tools/list: HTTP 401',
        authChallenge: undefined,
        authCrewHeld: true,
        authGrantRefused: true,
        headers: { 'Accept-Language': 'en' },
      }),
    ])
    renderMcpTab()

    await openSignIn('github', 'Sign in again')
  })

  it('a connected Crew-held row with a working grant still reads Connected', async () => {
    mockApi.mcpServers.mockResolvedValue([
      userAdded('github', { status: 'ok', authChallenge: undefined, tools: ['search'], authCrewHeld: true }),
      userAdded('docs-internal', { authGrantPresent: false }),
    ])
    renderMcpTab()

    await openSignIn('docs-internal', 'Sign in')
    expect(statusIn(rowOf('github'))).toHaveTextContent(/^Connected$/)
    expect(within(await openDetails('github')).queryByRole('button', { name: /Sign in/ })).toBeNull()
  })

  it('a Crew-held row not yet signed in offers Sign in without the KAS line', async () => {
    mockApi.mcpServers.mockResolvedValue([
      userAdded('github', { authGrantPresent: false, authCrewHeld: true }),
    ])
    renderMcpTab()

    expect((await openSignIn('github', 'Sign in')).queryByTestId(NOTE_ID)).toBeNull()
  })
})
