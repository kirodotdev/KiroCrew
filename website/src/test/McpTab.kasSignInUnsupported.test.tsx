/**
 * Crew never sends a remote server's `oauth` block to KAS when it names a client
 * secret or keeps nothing Crew sends (`oauthWithheld`), so that server cannot
 * sign in on the KAS harness. Its row and its details must say so, instead of
 * sending the user to chat for an approval that never comes or offering a Sign
 * in control. A block KAS does receive keeps the normal guidance. The same holds
 * at the url of a provider whose vendor has not admitted Kiro yet.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { waitFor, within } from '@testing-library/react'
import type { McpServer } from '../types'
import { closeDetails, findRow, openDetails, reasonOf, renderMcpTab, rowOf, statusIn } from './McpTabTestUtils'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

const remote = (overrides: Partial<McpServer>): McpServer => ({
  name: 'team-chat',
  command: '',
  url: 'https://team-chat.example.com/mcp',
  status: 'needs_auth',
  source: 'mcp.json',
  enabled: true,
  tools: [],
  authChallenge: true,
  authGrantPresent: false,
  ...overrides,
})

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpProbe.mockReset() // by name: CarriedMockAnswerRatchet cannot read the loop above
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
})

// Whether chats run on KAS comes from the config, and for a Kiro CLI pick from the
// probe too, so the words about a sign-in can land after the list does.
const READY = { timeout: 5000 }
const UNSUPPORTED = 'mcp-sign-in-unsupported'

/** What the row says about a sign-in nobody can finish: a reason, and no Sign in. */
async function expectRowUnavailable(name = 'team-chat') {
  await findRow(name)
  await waitFor(() => expect(reasonOf(name)).toBe("It can't be signed in to from here."), READY)
  expect(within(rowOf(name)).queryByRole('button', { name: 'Sign in' })).toBeNull()
}

const chatLink = (details: HTMLElement) => within(details).queryByRole('link', { name: 'a chat' })

describe('McpTab: a sign-in the KAS harness cannot do', () => {
  it.each([
    ['not signed in, chat guidance', {}],
    ['not signed in, owner sign-in', { ownerSignIn: true }],
  ])('says sign-in is unavailable, with no step that cannot finish: %s', async (_label, extra) => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
    mockApi.mcpServers.mockResolvedValue([remote({ oauthWithheld: true, ...extra })])
    renderMcpTab()

    await expectRowUnavailable()
    const details = await openDetails('team-chat')
    expect(within(details).getByTestId(UNSUPPORTED)).toHaveTextContent(
      "This server can't sign in with the Kiro Agent engine yet.",
    )
    // A Kiro CLI pick runs on KAS where kiro-cli offers v3, so no harness link either.
    expect(within(details).queryByRole('link')).toBeNull()
    expect(within(details).queryByRole('button', { name: /Sign in/ })).toBeNull()
  })

  it('says the same when a Kiro CLI sign-in is already held', async () => {
    // The grant is kiro-cli's; a KAS chat never uses it, so "Signed in" would mislead.
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
    mockApi.mcpServers.mockResolvedValue([
      remote({ oauthWithheld: true, ownerSignIn: true, authGrantPresent: true }),
    ])
    renderMcpTab()

    const details = await openDetails('team-chat')
    expect(await within(details).findByTestId(UNSUPPORTED, undefined, READY)).toBeInTheDocument()
    expect(within(details).queryByRole('button', { name: /Sign in/ })).toBeNull()
    expect(statusIn(details)).not.toHaveTextContent('Signed in')
    await closeDetails()
    await expectRowUnavailable()
  })

  it.each([
    ['not signed in', false],
    ['a Kiro CLI sign-in held', true],
  ])('names the vendor for a hand-added server at a url it has not admitted Kiro to: %s', async (_label, held) => {
    // Canva refuses the engine's client whatever the entry is named, so
    // a chat would lead nowhere.
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
    mockApi.mcpServers.mockResolvedValue([
      remote({ name: 'canva-official', url: 'https://mcp.canva.com/mcp', authGrantPresent: held }),
    ])
    renderMcpTab()

    const details = await openDetails('canva-official')
    expect(await within(details).findByTestId(UNSUPPORTED, undefined, READY)).toHaveTextContent(
      'Canva accepts sign-ins only from apps it has approved.',
    )
    expect(chatLink(details)).toBeNull()
    expect(statusIn(details)).not.toHaveTextContent('Signed in')
    await closeDetails()
    await expectRowUnavailable('canva-official')
  })

  it.each([
    ['at that url for an entry with its own client', { name: 'canva-official', url: 'https://mcp.canva.com/mcp', clientId: '123.456' }],
    ["at Figma's url, which admits the engine's client", { name: 'figma-remote', url: 'https://mcp.figma.com/mcp' }],
    ['for a server without its own client', {}],
    ['for a public client block KAS receives', { clientId: '123.456' }],
  ])('keeps the chat guidance %s', async (_label, extra) => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
    const server = remote(extra)
    mockApi.mcpServers.mockResolvedValue([server, remote({ name: 'withheld', oauthWithheld: true })])
    renderMcpTab()

    // The withheld row says so only once the KAS config has loaded.
    await expectRowUnavailable('withheld')
    expect(statusIn(rowOf(server.name))).toHaveTextContent(/^Sign in needed$/)
    expect(reasonOf(server.name)).toBe('Open it to see how to sign in.')
    const details = await openDetails(server.name)
    expect(chatLink(details)).toHaveAttribute('href', '/chat')
    expect(within(details).queryByTestId(UNSUPPORTED)).toBeNull()
  })

  it('leaves an aged reading as it is: a new check is not a sign-in step', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
    const aged = remote({ oauthWithheld: true, status: 'outdated', authChallenge: undefined })
    mockApi.mcpServers.mockResolvedValue([aged, remote({ name: 'withheld', oauthWithheld: true })])
    mockApi.mcpProbe.mockRejectedValue(new Error('offline'))
    renderMcpTab()

    await expectRowUnavailable('withheld')
    await waitFor(() => expect(statusIn(rowOf('team-chat'))).toHaveTextContent(/^Not checked$/), READY)
    expect(mockApi.mcpProbe).toHaveBeenCalledTimes(1)
    const details = await openDetails('team-chat')
    expect(within(details).queryByTestId(UNSUPPORTED)).toBeNull()
    expect(within(details).getByRole('button', { name: 'Reconnect' })).toBeEnabled()
  })

  it('replaces Sign in again on a failed row', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
    mockApi.mcpServers.mockResolvedValue([
      remote({ oauthWithheld: true, ownerSignIn: true, status: 'error', error: 'HTTP 401' }),
    ])
    renderMcpTab()

    const details = await openDetails('team-chat')
    expect(await within(details).findByTestId(UNSUPPORTED, undefined, READY)).toBeInTheDocument()
    expect(within(details).queryByRole('button', { name: /Sign in/ })).toBeNull()
    // The probe failure itself renders through the shared error notice.
    expect(within(details).getByTestId('mcp-probe-error')).toHaveTextContent('HTTP 401')
  })

  it('keeps the chat guidance on the Kiro CLI harness', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kiro' } })
    mockApi.acpBackends.mockResolvedValue({ backends: [], kiro_selection_runs_on_kas: false })
    mockApi.mcpServers.mockResolvedValue([remote({ oauthWithheld: true })])
    const { qc } = renderMcpTab()

    const details = await openDetails('team-chat')
    await waitFor(() => expect(qc.getQueryState(['acpBackends'])?.status).toBe('success'), READY)
    expect(chatLink(details)).toBeInTheDocument()
    expect(within(details).queryByTestId(UNSUPPORTED)).toBeNull()
  })

  it('says sign-in is unavailable when a Kiro CLI pick runs on KAS', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kiro' } })
    mockApi.acpBackends.mockResolvedValue({ backends: [], kiro_selection_runs_on_kas: true })
    mockApi.mcpServers.mockResolvedValue([remote({ oauthWithheld: true })])
    renderMcpTab()

    await expectRowUnavailable()
    const details = await openDetails('team-chat')
    expect(within(details).getByTestId(UNSUPPORTED)).toBeInTheDocument()
    expect(chatLink(details)).toBeNull()
  })

  it('ignores a cached KAS probe once the config selects another harness', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    mockApi.acpBackends.mockResolvedValue({ backends: [], kiro_selection_runs_on_kas: true })
    mockApi.mcpServers.mockResolvedValue([remote({ oauthWithheld: true })])
    const { qc } = renderMcpTab()

    const row = await findRow('team-chat')
    await waitFor(() => {
      for (const key of ['kirocrewConfig', 'acpBackends']) expect(qc.getQueryState([key])?.status).toBe('success')
    }, READY)
    expect(statusIn(row)).toHaveTextContent(/^Sign in needed$/)
    expect(reasonOf('team-chat')).toBe('Open it to see how to sign in.')
    expect(within(await openDetails('team-chat')).queryByTestId(UNSUPPORTED)).toBeNull()
  })
})
