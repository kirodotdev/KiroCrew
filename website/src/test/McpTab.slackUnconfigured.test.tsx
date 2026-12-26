/**
 * Slack's Connections card needs a client saved under Settings → Connections.
 * Until one is, the gateway marks a `slack` row `connectionUnconfigured` and the
 * card leaves it alone: the row keeps the chat guidance, where the client the
 * user wrote in the entry signs in, instead of a Sign in that could only fail.
 * A marked row whose chat sign-in cannot start (`connectionNeedsApp`) names the
 * missing OAuth app instead. Once the record exists the card claims the row again:
 * the list leaves it to Connections, and only a link that names it opens it here.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import type { McpServer } from '../types'
import { findRow, openDetails, queryRow, reasonOf, renderMcpTab, statusIn } from './McpTabTestUtils'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
  connectionsMint: vi.fn(),
  connectionsMintServer: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

const slackRow = (overrides: Partial<McpServer>): McpServer => ({
  name: 'slack',
  command: '',
  url: 'https://mcp.slack.com/mcp',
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
  mockApi.connectionsMint.mockReset() // by name: CarriedMockAnswerRatchet cannot read the loop above
  mockApi.connectionsMintServer.mockReset()
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kiro' } })
  mockApi.acpBackends.mockResolvedValue({ backends: [], kiro_selection_runs_on_kas: false })
})

// The words about a sign-in need the config as well as the list.
const READY = { timeout: 5000 }
const CREW_SETTING = 'Open Kiro Crew sign-in setting'
const CARD = 'Open the Slack connection card'

/** The details of a row the card owns: the list leaves it out, so a link opens it. */
async function openLinked() {
  renderMcpTab({ entry: '/?highlight=slack' })
  return within(await screen.findByRole('complementary', { name: 'Details of slack' }, READY))
}

const noMint = () => {
  expect(mockApi.connectionsMint).not.toHaveBeenCalled()
  expect(mockApi.connectionsMintServer).not.toHaveBeenCalled()
}

describe('McpTab: a slack row and its Connections card', () => {
  it('names the missing OAuth app when no chat could start the sign-in', async () => {
    mockApi.mcpServers.mockResolvedValue([slackRow({ connectionUnconfigured: true, connectionNeedsApp: true })])
    renderMcpTab()

    // Nothing here can sign in, so the row claims no button and points at the step.
    expect(within(await findRow('slack')).queryByRole('button', { name: 'Sign in' })).toBeNull()
    expect(reasonOf('slack')).toBe('Open it to see how to sign in.')
    const details = within(await openDetails('slack'))
    const setUp = await details.findByRole('link', { name: 'Set up Slack' }, READY)
    const href = setUp.getAttribute('href') ?? ''
    expect(href.startsWith('/settings/connections/connections?')).toBe(true)
    expect(href).toContain('highlight=connections.oauth-client-slack')
    expect(details.getByText(/Slack needs its OAuth app before anyone can sign in/)).toBeInTheDocument()
    expect(details.getByText('Sign in needed')).toBeInTheDocument()
    expect(details.queryByRole('link', { name: 'a chat' })).toBeNull()
    expect(details.queryByRole('button', { name: /Sign in/ })).toBeNull()
    noMint()
  })

  it('keeps the chat guidance for an entry with its own client while no OAuth app is saved', async () => {
    mockApi.mcpServers.mockResolvedValue([slackRow({ connectionUnconfigured: true, clientId: 'mine' })])
    renderMcpTab()

    expect(within(await findRow('slack')).queryByRole('button', { name: 'Sign in' })).toBeNull()
    const details = within(await openDetails('slack'))
    expect(await details.findByRole('link', { name: 'a chat' }, READY)).toHaveAttribute('href', '/chat')
    expect(details.getByText('Sign in needed')).toBeInTheDocument()
    expect(details.queryByRole('button', { name: /Sign in/ })).toBeNull()
    expect(details.queryByRole('link', { name: CARD })).toBeNull()
    expect(screen.queryByTestId('mcp-in-connections')).toBeNull()
    noMint()
  })

  it('keeps the in-place Sign in of a slack server the owner added, while no OAuth app is saved', async () => {
    // The gateway reports `ownerSignIn` for the owner's own server as long as the
    // Slack card has neither an app nor a grant, so the row signs in by its name.
    mockApi.mcpServers.mockResolvedValue([slackRow({ connectionUnconfigured: true, ownerSignIn: true })])
    mockApi.connectionsMintServer.mockReturnValue(new Promise(() => {}))
    renderMcpTab()

    const details = within(await openDetails('slack'))
    fireEvent.click(await details.findByRole('button', { name: 'Sign in' }, READY))
    expect(mockApi.connectionsMintServer.mock.calls).toEqual([['slack']])
    expect(mockApi.connectionsMint).not.toHaveBeenCalled()
    expect(screen.queryByTestId('mcp-in-connections')).toBeNull()
    expect(details.queryByRole('link', { name: 'a chat' })).toBeNull()
  })

  it.each([
    { status: 'needs_auth', authGrantPresent: false },
    { status: 'error', error: 'OAuth grant rejected', authGrantPresent: false },
    { status: 'needs_auth', authGrantPresent: true },
    { status: 'needs_auth', authGrantPresent: false, ownerSignIn: true },
  ])('links to Crew sign-in setup without mounting Sign in: %j', async (state) => {
    mockApi.mcpServers.mockResolvedValue([slackRow({ ...state, connectionNeedsCrewSignIn: true })])
    renderMcpTab()

    const details = within(await openDetails('slack'))
    const setUp = await details.findByRole('link', { name: CREW_SETTING }, READY)
    const href = setUp.getAttribute('href') ?? ''
    expect(href.startsWith('/settings/developer/feature-previews')).toBe(true)
    expect(href).toContain('highlight=developer.mcp-sign-in-by-kiro-crew')
    // The help reuses the tip's text: step 2 names and links the Agent Harness tab, no raw tag.
    expect(details.getByText(/Slack signs in through Kiro Crew/).textContent).toBe(
      'Slack signs in through Kiro Crew. To connect it: (1) open the Kiro Crew sign-in setting with the button and make sure it is on, (2) in Settings → Agent Harness, use a supported harness, such as Kiro Agent, Claude or Codex. Open Kiro Crew sign-in setting',
    )
    const harness = details.getByRole('link', { name: 'Settings → Agent Harness' })
    expect(harness.getAttribute('href')).toBe('/settings/agent')
    expect(document.body.textContent).not.toContain('settingsLink')
    expect(details.queryByRole('button', { name: /Sign in/ })).toBeNull()
    expect(details.queryByRole('link', { name: 'a chat' })).toBeNull()
    // A probe error stays on the row, the setup line beside it.
    expect(details.queryByTestId('mcp-probe-error') !== null).toBe(state.status === 'error')
  })

  it('keeps the probe error of a marked row, with the setup line only where a retry would be', async () => {
    mockApi.mcpServers.mockResolvedValue([slackRow({
      status: 'error', error: 'HTTP 401', headers: { Authorization: '***' }, connectionNeedsCrewSignIn: true,
    })])
    renderMcpTab()

    const details = within(await openDetails('slack'))
    expect(details.getByTestId('mcp-probe-error')).toHaveTextContent('HTTP 401')
    expect(details.getByText(/This server wants a browser sign-in\. The saved key can't work\./)).toBeInTheDocument()
    expect(details.queryByRole('link', { name: CREW_SETTING })).toBeNull()
  })

  it('keeps the tools and their rules on a marked row that lists tools', async () => {
    mockApi.mcpServers.mockResolvedValue([slackRow({
      status: 'ok', authGrantPresent: true, tools: ['search', 'post'], connectionNeedsCrewSignIn: true,
    })])
    renderMcpTab()

    const details = within(await openDetails('slack'))
    for (const tool of ['search', 'post']) {
      expect(details.getByRole('combobox', { name: `Rule for ${tool}` })).toBeEnabled()
    }
    expect(details.queryByRole('link', { name: CREW_SETTING })).toBeNull()
  })

  describe.each([
    { url: 'https://MCP.SLACK.COM/mcp', inline: false },
    { url: 'https://mcp.slack.com/mcp/', inline: false },
    { url: 'https://mcp.slack.com/mcp', inline: true },
  ])('configured Slack URL $url', ({ url, inline }) => {
    it.each([
      { status: 'needs_auth', authGrantPresent: false },
      { status: 'error', error: 'OAuth grant rejected', authGrantPresent: false },
      { status: 'needs_auth', authGrantPresent: true },
    ])('offers only a usable sign-in path: %j', async (state) => {
      mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
      mockApi.mcpServers.mockResolvedValue([slackRow({ ...state, url })])
      const details = await openLinked()

      if (inline) {
        expect(await details.findByRole('button', { name: /Sign in/ }, READY)).toBeInTheDocument()
        expect(details.queryByRole('link', { name: CARD })).toBeNull()
      } else {
        const card = await details.findByRole('link', { name: CARD }, READY)
        expect(card.getAttribute('href')).toBe('/settings/connections/connections?highlight=connections.oauth-client-slack')
        expect(details.queryByRole('button', { name: /Sign in/ })).toBeNull()
        expect(details.queryByRole('link', { name: 'a chat' })).toBeNull()
      }
      expect(details.queryByTestId('mcp-probe-error') !== null).toBe(state.status === 'error')
    })
  })

  it.each([
    { status: 'needs_auth', authGrantPresent: false },
    { status: 'needs_auth', authGrantPresent: true },
  ])('starts no sign-in on a row with its own credential header, which the mint refuses: %j', async (state) => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
    mockApi.mcpServers.mockResolvedValue([slackRow({ ...state, headers: { Authorization: '***' } })])
    const details = await openLinked()

    expect(await details.findByRole('link', { name: CARD }, READY)).toBeInTheDocument()
    expect(details.queryByRole('button', { name: /Sign in/ })).toBeNull()
    noMint()
  })

  it('belongs to the card once the OAuth app is saved', async () => {
    mockApi.mcpServers.mockResolvedValue([slackRow({})])
    renderMcpTab()

    const line = await screen.findByTestId('mcp-in-connections', undefined, READY)
    expect(line).toHaveTextContent('Slack is in Connections.')
    expect(within(line).getByRole('link', { name: 'Connections' })).toHaveAttribute('href', '/settings/connections/connections')
    expect(queryRow('slack')).toBeNull()
  })

  it('signs in through the card\'s provider when a link opens the row the card owns', async () => {
    mockApi.mcpServers.mockResolvedValue([slackRow({})])
    mockApi.connectionsMint.mockReturnValue(new Promise(() => {}))
    const details = await openLinked()

    await waitFor(() => expect(statusIn(queryRow('slack')!)).toHaveTextContent('Sign in needed'), READY)
    fireEvent.click(await details.findByRole('button', { name: 'Sign in' }, READY))
    expect(mockApi.connectionsMint.mock.calls).toEqual([['slack']])
    expect(details.queryByRole('link', { name: 'a chat' })).toBeNull()
  })
})
