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
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
  connectionsMintServer: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../providers', () => ({
  useProvider: () => ({ displayName: 'kiro', labels: { pluginRegistryName: 'Packages' } }),
}))
vi.mock('../components/McpBrowserModal', () => ({ default: () => null }))

import McpTab from '../pages/overview/McpTab'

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

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><McpTab /></QueryClientProvider>
    </MemoryRouter>,
  )
}

const rowFor = (name: string) => {
  const row = screen.getAllByRole('row').find(r => r.textContent?.includes(name))
  if (!row) throw new Error(`no row for ${name}`)
  return row
}

const HINT_ID = 'mcp-signed-in-no-row-sign-in'

// The sign-in controls and the hint need two queries, the server list and the
// config: the row can be there before the config is. On a loaded worker the two
// can take longer than Testing Library's default second.
const ROW_WAIT = { timeout: 5000 }

beforeEach(() => {
  localStorage.clear() // the table saves its sort
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.connectionsMintServer.mockReset() // by name: CarriedMockAnswerRatchet cannot read the loop above
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
})

describe('McpTab row of a server with a saved sign-in', () => {
  it('offers Sign in again on a server the owner added from this page', async () => {
    mockApi.mcpServers.mockResolvedValue([heldGrant('notes-internal', { ownerSignIn: true })])
    renderTab()
    await waitFor(() => expect(rowFor('notes-internal')).toBeTruthy(), ROW_WAIT)
    const row = within(rowFor('notes-internal'))
    expect(await row.findByRole('button', { name: 'Sign in again' }, ROW_WAIT)).toBeEnabled()
    expect(row.queryByTestId(HINT_ID)).toBeNull()
  })

  it.each([
    ['a held grant', true, 'Sign in again'],
    ['no grant', false, 'Sign in'],
  ])('shows a failed sign-in on the full-width line and keeps Try again in the row (%s)', async (_case, authGrantPresent, label) => {
    mockApi.mcpServers.mockResolvedValue([heldGrant('notes-internal', { ownerSignIn: true, authGrantPresent })])
    mockApi.connectionsMintServer.mockRejectedValueOnce(new Error('boom')).mockReturnValue(new Promise(() => {}))
    renderTab()
    fireEvent.click(await screen.findByRole('button', { name: label }, ROW_WAIT))

    const line = screen.getByTestId('mcp-row-errors')
    expect(await within(line).findByRole('alert', undefined, ROW_WAIT)).toHaveTextContent(/Could not start the sign-in/)
    expect(within(line).getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    expect(line.closest('td')).toHaveAttribute('colspan', '6')

    // The control kept its state: it retries from the row, and the error goes.
    const serverRow = screen.getByText('notes-internal', { selector: 'code' }).closest('tr')!
    fireEvent.click(within(serverRow).getByRole('button', { name: 'Try again' }))
    expect(mockApi.connectionsMintServer).toHaveBeenCalledTimes(2)
    expect(line.querySelector('[data-error-slot]')).toBeEmptyDOMElement()
  })

  it('keeps a failed sign-in under its own server when another server\'s name ends in -sign-in-error', async () => {
    mockApi.mcpServers.mockResolvedValue([
      heldGrant('docs', { ownerSignIn: true, authGrantPresent: false }),
      heldGrant('docs-sign-in-error', { status: 'ok', authChallenge: false, tools: ['search'] }),
    ])
    mockApi.connectionsMintServer.mockRejectedValue(new Error('boom'))
    renderTab()
    // Put the other server's open tool list above `docs`, then mount `docs` again.
    fireEvent.click(await screen.findByRole('button', { name: /^Name/ }, ROW_WAIT))
    const filter = screen.getByPlaceholderText('Filter servers or tools…')
    fireEvent.change(filter, { target: { value: 'docs-sign-in-error' } })
    fireEvent.click(screen.getByRole('button', { name: /1 tool/ }))
    expect(screen.getByTestId('mcp-tools-panel')).toBeInTheDocument()
    fireEvent.change(filter, { target: { value: '' } })
    fireEvent.click(await screen.findByRole('button', { name: 'Sign in' }, ROW_WAIT))

    const error = await screen.findByText(/Could not start the sign-in/, undefined, ROW_WAIT)
    const docs = screen.getByText('docs', { selector: 'code' }).closest('tbody')!
    expect(screen.getByTestId('mcp-tools-panel').compareDocumentPosition(docs)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    expect(docs).toContainElement(error)
  })

  it('gives a failed OAuth server one sign-in control, on the full-width line with its failure', async () => {
    mockApi.mcpServers.mockResolvedValue([
      heldGrant('notes-internal', { ownerSignIn: true, status: 'error', error: 'HTTP 401', authGrantPresent: false }),
    ])
    mockApi.connectionsMintServer.mockRejectedValue(new Error('boom'))
    renderTab()
    const line = within(await screen.findByTestId('mcp-row-errors', undefined, ROW_WAIT))
    const signIn = await line.findByRole('button', { name: 'Sign in again' }, ROW_WAIT)
    expect(screen.getAllByRole('button', { name: /^Sign in/ })).toEqual([signIn])

    fireEvent.click(signIn)
    expect(await line.findByText(/Could not start the sign-in/, undefined, ROW_WAIT)).toBeInTheDocument()
    expect(line.getByTestId('mcp-probe-error')).toHaveTextContent('HTTP 401')
  })

  it('says how to sign in on a server this page cannot sign in to', async () => {
    mockApi.mcpServers.mockResolvedValue([heldGrant('notes-internal', { ownerSignIn: false })])
    renderTab()
    await waitFor(() => expect(rowFor('notes-internal')).toBeTruthy(), ROW_WAIT)
    const row = within(rowFor('notes-internal'))
    const hint = await row.findByTestId(HINT_ID, undefined, ROW_WAIT)
    expect(row.queryByRole('button', { name: 'Sign in again' })).toBeNull()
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
      heldGrant('notes-internal', { ownerSignIn: false, status: 'ok', tools: [{ name: 'search', description: '' }] as McpServer['tools'] }),
    ])
    renderTab()
    await waitFor(() => expect(rowFor('notes-internal')).toBeTruthy(), ROW_WAIT)
    expect(within(rowFor('notes-internal')).queryByTestId(HINT_ID)).toBeNull()
  })
})
