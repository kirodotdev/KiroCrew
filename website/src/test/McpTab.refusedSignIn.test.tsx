/**
 * The MCP Servers row of a remote OAuth server whose saved sign-in stopped
 * working. The page's probe carries no token, so such a server answers it with
 * its OAuth challenge and the row reads `needs_auth` with a held grant: the same
 * shape as a working sign-in. The chat's "waiting for a sign-in" notice links
 * here, so the row has to offer a way in:
 *
 * - a server the owner added from this page (`ownerSignIn`) offers Sign in again;
 * - a server added any other way, which the gateway does not sign in to from
 *   here, says in words how to sign in.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import type { McpServer } from '../types'
import { findRow, openDetails, renderMcpTab } from './McpTabTestUtils'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
  connectionsMintServer: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

/** What the gateway's probe reports for a remote OAuth server it holds a saved
 *  sign-in for: the tokenless probe is answered with the server's challenge. */
const heldGrant = (name: string, overrides: Partial<McpServer>): McpServer => ({
  name,
  command: '',
  url: `https://${name}.example.com/mcp`,
  status: 'needs_auth',
  source: 'mcp.json',
  enabled: true,
  tools: [],
  authChallenge: true,
  authGrantPresent: true,
  ...overrides,
})

const HINT_ID = 'mcp-signed-in-no-row-sign-in'

// The sign-in controls need two queries, the server list and the config: the
// row can be there before the config is. On a loaded worker the two can take
// longer than Testing Library's default second.
const READY = { timeout: 5000 }

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.connectionsMintServer.mockReset() // by name: CarriedMockAnswerRatchet cannot read the loop above
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
})

describe('McpTab: a server with a saved sign-in', () => {
  it('offers Sign in again on a server the owner added from this page', async () => {
    mockApi.mcpServers.mockResolvedValue([heldGrant('notes-internal', { ownerSignIn: true })])
    renderMcpTab()
    const details = within(await openDetails('notes-internal'))
    expect(await details.findByRole('button', { name: 'Sign in again' }, READY)).toBeEnabled()
    expect(details.queryByTestId(HINT_ID)).toBeNull()
  })

  it.each([
    // The row of a sign-in still needed has its own Sign in, which opens the
    // details and starts at once; a held grant is renewed from the details.
    ['a held grant', true, async () => within(await openDetails('notes-internal')).findByRole('button', { name: 'Sign in again' }, READY)],
    ['no grant', false, async () => within(await findRow('notes-internal')).getByRole('button', { name: 'Sign in' })],
  ])('shows a failed sign-in in the details, with its hand-off and Sign in again (%s)', async (_case, authGrantPresent, findSignIn) => {
    mockApi.mcpServers.mockResolvedValue([heldGrant('notes-internal', { ownerSignIn: true, authGrantPresent })])
    mockApi.connectionsMintServer.mockRejectedValueOnce(new Error('boom')).mockReturnValue(new Promise(() => {}))
    renderMcpTab()
    fireEvent.click(await findSignIn())

    const details = within(await screen.findByTestId('mcp-server-detail', undefined, READY))
    expect(await details.findByRole('alert', undefined, READY)).toHaveTextContent(/Could not start the sign-in/)
    expect(details.getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    expect(mockApi.connectionsMintServer.mock.calls).toEqual([['notes-internal']])

    // The control kept its state: it retries in place, and the error goes.
    fireEvent.click(details.getByRole('button', { name: 'Sign in again' }))
    expect(mockApi.connectionsMintServer).toHaveBeenCalledTimes(2)
    expect(details.queryByRole('alert')).toBeNull()
  })

  it('shows a failed sign-in only in the details of its own server', async () => {
    mockApi.mcpServers.mockResolvedValue([
      heldGrant('docs', { ownerSignIn: true, authGrantPresent: false }),
      heldGrant('docs-sign-in-error', { ownerSignIn: true, authGrantPresent: false }),
    ])
    mockApi.connectionsMintServer.mockRejectedValue(new Error('boom'))
    renderMcpTab()
    const docs = within(await openDetails('docs'))
    fireEvent.click(await docs.findByRole('button', { name: 'Sign in' }, READY))
    expect(await docs.findByText(/Could not start the sign-in/, undefined, READY)).toBeInTheDocument()

    // The other server's details start clean, and so does its control.
    const other = within(await openDetails('docs-sign-in-error'))
    expect(await other.findByRole('button', { name: 'Sign in' }, READY)).toBeInTheDocument()
    expect(other.queryByRole('alert')).toBeNull()
    expect(mockApi.connectionsMintServer.mock.calls).toEqual([['docs']])

    // Back in the first one, what went wrong is still said.
    expect(await within(await openDetails('docs')).findByRole('alert')).toHaveTextContent(/Could not start the sign-in/)
  })

  it('gives a failed OAuth server one sign-in control, beside its failure', async () => {
    mockApi.mcpServers.mockResolvedValue([
      heldGrant('notes-internal', { ownerSignIn: true, status: 'error', error: 'HTTP 401', authGrantPresent: false }),
    ])
    mockApi.connectionsMintServer.mockRejectedValue(new Error('boom'))
    renderMcpTab()
    const details = within(await openDetails('notes-internal'))
    const signIn = await details.findByRole('button', { name: 'Sign in again' }, READY)
    expect(screen.getAllByRole('button', { name: /^Sign in/ })).toEqual([signIn])

    fireEvent.click(signIn)
    expect(await details.findByText(/Could not start the sign-in/, undefined, READY)).toBeInTheDocument()
    expect(details.getByTestId('mcp-probe-error')).toHaveTextContent('HTTP 401')
  })

  it('says how to sign in on a server this page cannot sign in to', async () => {
    mockApi.mcpServers.mockResolvedValue([
      heldGrant('notes-internal', { ownerSignIn: false }),
      heldGrant('owner-added', { ownerSignIn: true }),
    ])
    renderMcpTab()
    // The other server's control says the config is in, so an absence is an answer.
    await within(await openDetails('owner-added')).findByRole('button', { name: 'Sign in again' }, READY)
    const details = within(await openDetails('notes-internal'))
    const hint = details.getByTestId(HINT_ID)
    expect(details.queryByRole('button', { name: /Sign in/ })).toBeNull()
    // The probe carries no token, so a working server shows no tools here too:
    // the line opens with Signed in, and the chat sign-in is the step after a
    // failed tool call, never a reinstall.
    expect(hint.textContent).toMatch(/^Signed in\. This page can't list this server's tools; calling one in chat is the real check\./)
    expect(hint.textContent).toContain('If a tool fails, send a chat message that names notes-internal, such as "Sign in to notes-internal".')
    expect(hint.textContent).not.toMatch(/uninstall|Add Custom|stopped working/i)
    // Catalog copy, never the key.
    expect(hint.textContent).not.toMatch(/signed_in_no_row_sign_in/)
  })

  it('keeps the tools list, not the hint, on a server whose tools the page can list', async () => {
    mockApi.mcpServers.mockResolvedValue([
      heldGrant('notes-internal', { ownerSignIn: false, status: 'ok', tools: ['search'] }),
    ])
    renderMcpTab()
    const details = within(await openDetails('notes-internal'))
    await waitFor(() => expect(mockApi.kirocrewConfig).toHaveBeenCalled(), READY)
    expect(within(details.getByTestId('mcp-tools-panel')).getByText('search')).toBeInTheDocument()
    expect(details.queryByTestId(HINT_ID)).toBeNull()
  })
})
